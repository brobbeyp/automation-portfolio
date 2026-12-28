"""The new window: a page from web/ in a desktop window (pywebview and WebView2). It serves no web pages.

One engine thread makes every engine call. The page asks for what changed, and Python never pushes script into it,
so closing can't deadlock. No answer ever holds a key, and none holds conversation text while that is hidden.
"""

import base64
import functools
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
from uuid import uuid4
import winreg

import agent_voice
from diagnostics import LOG, LOG_PATH, log_exception
from engine import AGENT_POLL, CLOSE_TIMEOUT, DOUBLE_CLICK, KEYS, PREVIEW_LIMIT, Engine
from settings import APP_DATA


PAGE = Path(__file__).resolve().parent / "web" / "index.html"
CHOICE = APP_DATA / "window.json"  # Whether the conversation is shown, and nothing else
POLL = 0.03  # Seconds between looks at what the engine's threads reported
WAIT = 1  # Longest, in seconds, that a call for changes waits for one
START_LIMIT = 30  # Seconds for the page to ask for its first changes, or else the classic window opens
TEXT_LIMIT = 1000  # Longest key, voice ID or device name taken from the page
BACKGROUND = "#0f1318"  # As --bg-base in style.css, so nothing flashes white while the page loads
# WebView2's registry entries: the runtime, and its beta, developer and canary channels
WEBVIEW2 = ("{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}", "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",
            "{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}", "{65C35B14-6C1D-4122-AC46-7148CC9D6497}")
# The engine's state the page gets. "reply" and "memory_note" are left out: only the classic window uses them.
ENGINE_FIELDS = frozenset((
    "status phase settings_status mic_status speaker_status meter voice voice_choice voice_options voice_note "
    "memory_changes memory_warnings spoken_voice model speech_model mic_name speaker_name agent_name agent_on "
    "talk_label start_enabled stop_enabled interrupt_enabled replay_enabled talk_enabled reconnect_enabled "
    "refresh_enabled input_options input_selected output_options output_selected device_notice keys saved_keys "
    "openai_test eleven_test unsent unsent_reason mic_lost speaker_lost preview preview_note").split())
NOT_REMEMBERED = "That choice could not be saved, so it won't be remembered."


class StartFailed(Exception):
    """The new window never showed its page. Its engine has stopped, so another window may open."""


def webview2_installed():
    for root, path in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"),
                       (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
                       (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\EdgeUpdate\Clients")):
        for product in WEBVIEW2:
            try:
                with winreg.OpenKey(root, rf"{path}\{product}") as key:
                    version = winreg.QueryValueEx(key, "pv")[0]
            except OSError:
                continue
            if version and version != "0.0.0.0":
                return True
    return False


def available():
    """Whether the new window can open here."""
    try:
        import webview
    except Exception as error:  # Also a broken .NET bridge, not only a missing package
        LOG.info("The new window is unavailable: %s", type(error).__name__)
        return False
    return webview2_installed()


def load_choice(path):
    """Whether to show the conversation: yes without a file, and no for one that isn't exactly a choice."""
    try:
        choice = json.loads(path.read_bytes())
    except FileNotFoundError:
        return True
    except (OSError, ValueError, RecursionError):
        return False
    return (isinstance(choice, dict) and list(choice) == ["show_conversation"]
            and choice["show_conversation"] is True)


def save_choice(path, shown):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(f"{uuid4().hex}.tmp")
    try:
        pending.write_text(json.dumps({"show_conversation": shown}), encoding="utf-8")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def is_text(value):
    return isinstance(value, str) and len(value) <= TEXT_LIMIT


def is_number(value):
    return type(value) is int  # Not True or False


def is_key_field(value):
    """A key field: None if untouched, "" to remove the saved key, or the typed text."""
    return value is None or is_text(value)


def bridge(method):
    """A call from the page. Its errors are logged by type only, as a message could quote what was typed."""
    @functools.wraps(method)
    def call(self, *arguments):
        with self._host.busy:
            self._host.calls += 1
        try:
            return method(self, *arguments)
        except Exception as error:
            LOG.warning("Page call %s failed: %s", method.__name__, type(error).__name__)
            return None
        finally:
            with self._host.busy:
                self._host.calls -= 1
    return call


class Api:
    """What the page can call. pywebview exposes every public attribute, so all but the calls start with "_".

    Every argument is checked here, and anything unexpected does nothing.
    """

    def __init__(self, host):
        self._host = host

    @bridge
    def changes(self, since):
        return self._host.changes(since)

    @bridge
    def press(self, intent):
        """The main button, saying what it meant, so that a second click can't do something else."""
        if intent in ("start", "end", "send"):
            self._host.queue(lambda engine: self._host.press(engine, intent))

    @bridge
    def talk(self):
        self._host.queue(lambda engine: engine.press_talk() if engine.talk is None else None)

    @bridge
    def interrupt(self):
        self._host.queue(Engine.interrupt)

    @bridge
    def replay(self):
        self._host.queue(Engine.replay)

    @bridge
    def refresh_voices(self):
        self._host.queue(Engine.refresh_voices)

    @bridge
    def clear(self):
        self._host.queue(Engine.clear_conversation)

    @bridge
    def choose_voice(self, voice_id):
        def choose(engine):
            if voice_id in [option["id"] for option in engine.state["voice_options"]]:
                engine.choose_voice(voice_id)

        if is_text(voice_id):
            self._host.queue(choose)

    @bridge
    def show_conversation(self, shown, click):
        """The page numbers its clicks from 1, as two calls can arrive in either order."""
        if type(shown) is bool and is_number(click) and click > 0:
            return self._host.show_conversation(shown, click)

    @bridge
    def save(self, fields):
        """Save the Settings. Returns a number; the state's "saved" reports how that save went."""
        names = {"openai", "eleven", "voice", "input", "output"}
        if not (isinstance(fields, dict) and set(fields) == names
                and is_key_field(fields["openai"]) and is_key_field(fields["eleven"])
                and all(is_text(fields[name]) for name in ("voice", "input", "output"))):
            return None
        return self._host.save(dict(fields))

    @bridge
    def test_key(self, service, value):
        def test(engine):
            key = engine.key_after_save(service, value)
            engine.test_keys(**{f"{service}_key": key})

        if service in KEYS and is_key_field(value):
            self._host.queue(test)

    @bridge
    def preview(self, voice_id, eleven, output):
        def preview(engine):
            engine.preview(voice_id, engine.key_after_save("eleven", eleven), output)

        if is_text(voice_id) and is_key_field(eleven) and is_text(output):
            self._host.queue(preview)

    @bridge
    def stop_preview(self):
        self._host.queue(Engine.stop_preview)

    @bridge
    def preview_sample(self, number):
        """The MP3 to decode, in base64."""
        if is_number(number):
            return self._host.sample(number)

    @bridge
    def preview_play(self, number, data):
        """The decoded sample: mono 24 kHz 16-bit, in base64."""
        if not (is_number(number) and isinstance(data, str) and len(data) <= (PREVIEW_LIMIT + 2) // 3 * 4):
            return
        samples = base64.b64decode(data, validate=True)
        if samples and len(samples) % 2 == 0 and len(samples) <= PREVIEW_LIMIT:
            self._host.queue(lambda engine: engine.preview_play(number, samples))

    @bridge
    def preview_failed(self, number):
        if is_number(number):
            self._host.queue(lambda engine: engine.preview_failed(number))

    @bridge
    def list_microphones(self):
        self._host.queue(self._host.list_microphones)

    @bridge
    def reconnect_microphone(self, request, label):
        if is_number(request) and is_text(label):
            self._host.queue(lambda engine: self._host.reconnect(engine, request, label))

    @bridge
    def open_log(self):
        self._host.queue(self._host.open_log)

    @bridge
    def open_memory(self):
        self._host.queue(self._host.open_memory)


class Host:
    """Runs the engine in its own thread and keeps what the page may see, each part with the number of its change."""

    def __init__(self, make_engine, logging_available=True, choice=None):
        self.make_engine = make_engine
        self.logging_available = logging_available
        self.choice = choice or CHOICE
        self.api = Api(self)
        self.actions = queue.SimpleQueue()
        self.view = threading.Condition()  # Guards what the page may see
        self.fields = {}  # Name to (change number, value)
        self.entries = {}  # Entry number to (change number, entry)
        self.first = 1  # The oldest entry still kept
        self.version = 0
        self.floor = 0  # An older number than this gets the full state
        self.shown = load_choice(self.choice)
        self.chat = 0  # The page's newest click on that choice, so it can drop an answer from before one
        self.choosing = threading.Lock()
        self.ready = False  # The engine has started, and all of its state is here
        self.gone = False  # The engine thread ended without being asked to
        self.closed = False
        self.busy = threading.Lock()
        self.calls = 0  # Calls from the page now being answered
        self.loaded = threading.Event()  # The page has asked for its first changes
        self.closing = threading.Event()
        self.timed_out = False
        self.window_gone = False  # The GUI loop has ended, or never started
        self.destroying = False
        self.may_close = False  # The app itself is closing the window now
        self.saves = 0
        self.settings_wanted = 0
        self.microphones = (0, None, {})  # Request number, call token and label to device
        self.mp3 = (0, b"")
        self.destroy = lambda: None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.set("chat_note", "")

    def start(self, destroy):
        """Start the engine thread. destroy closes the window once the engine is done."""
        self.destroy = destroy
        self.thread.start()
        threading.Thread(target=self.watch_start, daemon=True).start()

    def stop(self):
        """End the engine thread once the window is gone, turning the microphone off. False if it is still running."""
        self.window_gone = True  # Destroying a window that never appeared would block
        self.closing.set()
        if self.thread.ident is not None:
            self.thread.join(CLOSE_TIMEOUT + 3)
        return not self.thread.is_alive()

    def on_closing(self):
        """The window's X. Returns False to hold the window while the engine stops."""
        with self.view:
            if self.may_close or self.closed or self.gone or not self.thread.is_alive():
                return True
            self.closing.set()
            self.view.notify_all()
        return False

    def watch_start(self):
        """Until the page and the engine are both there, close the window if its page doesn't load in time,
        or if asked to: an engine that is still starting has nothing to stop yet."""
        start_by = time.monotonic() + START_LIMIT
        while not (self.loaded.is_set() and (self.ready or self.gone)):
            if not self.loaded.is_set() and time.monotonic() >= start_by and not self.closing.is_set():
                LOG.warning("The page did not load")
                self.timed_out = True
                self.closing.set()
            if self.closing.is_set():
                if not self.window_gone and (self.gone or not self.ready):
                    self.close_window()
                return
            time.sleep(POLL)

    # What the page sees

    def set(self, name, value):
        value = json.loads(json.dumps(value))  # A copy, which the engine can't change later
        with self.view:
            if name in self.fields and self.fields[name][1] == value:
                return
            self.version += 1
            self.fields[name] = self.version, value
            self.view.notify_all()

    def start_over(self):
        """Make the next answers full ones, so the page drops what is gone. Call with self.view held."""
        self.version += 1
        self.floor = self.version
        self.view.notify_all()

    def changes(self, since):
        """What changed after the change with this number, waiting a moment for something to.

        Before the engine is ready there is no state to tell, only that it is starting or has ended."""
        self.loaded.set()
        with self.view:
            if not self.ready:
                self.view.wait_for(lambda: self.ready or self.gone or self.closing.is_set(), WAIT)
            if not self.ready:
                return {"starting": True, "gone": self.gone, "closed": self.closing.is_set()}
            if is_number(since) and self.floor <= since == self.version and not (self.closed or self.gone):
                self.view.wait(WAIT)
            full = not (is_number(since) and self.floor <= since <= self.version)
            state = {name: value for name, (number, value) in self.fields.items() if full or number > since}
            if "unsent" in state:
                state["has_unsent"] = bool(state["unsent"])
            entries = []
            if self.shown:
                entries = [entry for _, (number, entry) in sorted(self.entries.items()) if full or number > since]
            else:
                if "unsent" in state:
                    state["unsent"] = ""
                if state.get("memory_changes"):
                    state["memory_changes"] = "Memory changed."
            return {"number": self.version, "full": full, "chat": self.chat, "shown": self.shown, "state": state,
                    "entries": entries, "first": self.first, "gone": self.gone, "closed": self.closed}

    def show_conversation(self, shown, click):
        with self.view:  # At once, even while an earlier choice is still being saved
            if click < self.chat:
                return {"chat": self.chat, "shown": self.shown}
            if click > self.chat:
                self.chat, self.shown = click, shown
                self.start_over()
        with self.choosing:  # Each call saves the newest choice, so the file ends up with it
            with self.view:
                newest = self.shown
            try:
                save_choice(self.choice, newest)
            except Exception as error:
                LOG.warning("The conversation choice could not be saved: %s", type(error).__name__)
                self.set("chat_note", NOT_REMEMBERED)
            else:
                self.set("chat_note", "")
        with self.view:
            return {"chat": self.chat, "shown": self.shown}

    def entry_changed(self, engine, entry):
        first = engine.conversation[0]["number"] if engine.conversation else engine.entry_number + 1
        with self.view:
            self.first = first
            for number in [number for number in self.entries if number < first]:
                del self.entries[number]
            if entry is None:
                self.start_over()
                return
            self.version += 1
            self.entries[entry["number"]] = self.version, dict(entry)
            self.view.notify_all()

    def sample(self, number):
        wanted, mp3 = self.mp3
        return base64.b64encode(mp3).decode("ascii") if wanted == number and mp3 else None

    # Actions from the page

    def queue(self, action):
        """Have the engine thread call action(engine). Nothing is taken before the page has loaded."""
        if self.loaded.is_set() and not self.closing.is_set():
            self.actions.put(action)

    def press(self, engine, intent):
        now = time.monotonic()
        if intent == "start" and now - engine.talk_ended >= DOUBLE_CLICK:
            engine.start()
        elif intent == "end" and now - engine.started_at >= DOUBLE_CLICK:
            engine.stop_call()
        elif intent == "send":
            engine.send_talk()

    def save(self, fields):
        with self.busy:
            self.saves += 1
            request = self.saves

        def save(engine):
            ok = False
            try:
                if fields["input"] in engine.inputs and fields["output"] in engine.outputs:
                    ok = engine.save(engine.key_after_save("openai", fields["openai"]),
                                     engine.key_after_save("eleven", fields["eleven"]),
                                     fields["voice"], fields["input"], fields["output"])
            finally:
                self.set("saved", {"number": request, "ok": ok})

        self.queue(save)
        return request

    def list_microphones(self, engine):
        import sounddevice as sd

        request = self.microphones[0] + 1
        token = engine.microphone_token()
        options, problem = {}, ""
        if token is None:
            problem = "The microphone can only be reconnected during a call."
        else:
            options["Windows default"] = None
            try:
                for index, device in enumerate(sd.query_devices()):
                    if device["max_input_channels"]:
                        host = sd.query_hostapis(device["hostapi"])["name"]
                        options[f"{device['name']} ({index})"] = (index, [device["name"], host])
            except sd.PortAudioError:
                LOG.warning("Microphone enumeration failed during recovery")
                problem = "The microphones could not be listed. You can still try the Windows default."
        self.microphones = request, token, options
        self.set("microphones", {"request": request, "labels": list(options), "problem": problem})

    def reconnect(self, engine, request, label):
        current, token, options = self.microphones
        if request == current and label in options:
            engine.reconnect_microphone(token, options[label])

    def message(self, text):
        number = self.fields.get("message", (0, {"number": 0}))[1]["number"]
        self.set("message", {"number": number + 1, "text": text})

    def open_log(self, engine):
        try:
            os.startfile(LOG_PATH)
        except OSError:
            self.message("The local diagnostic log is unavailable.")

    def open_memory(self, engine):
        try:
            engine.memory.create()
            subprocess.Popen([agent_voice.notepad_program(), str(engine.memory.path)])
        except OSError:
            self.message("The memory file could not be opened.")

    # The engine thread

    def want_settings(self):
        self.settings_wanted += 1
        self.set("settings_wanted", self.settings_wanted)

    def attempt(self, context, function, *arguments):
        """Call function, and log rather than end the thread if it fails. Returns what it returns, or None."""
        try:
            return function(*arguments)
        except Exception as error:
            log_exception(context, error)
            return None

    def adopt(self, engine):
        """Follow the engine's changes and copy what it holds so far."""
        def changed(name, value):
            if name == "preview" and value["stage"] == "sample":
                self.mp3 = value["number"], engine.sample(value["number"])  # Before the page hears of it
            elif name == "preview":
                self.mp3 = 0, b""
            if name in ENGINE_FIELDS:
                self.set(name, value)

        engine.changed = changed
        engine.conversation_changed = lambda entry: self.entry_changed(engine, entry)
        with self.view:  # So no answer holds half of it
            for name, value in engine.state.items():
                changed(name, value)
            self.set("setup", not (engine.key("openai") and engine.key("eleven")))
            self.set("preview_enabled", engine.can_preview())
            self.ready = True
            self.view.notify_all()

    def run(self):
        engine = None
        done = False
        try:
            engine = self.make_engine(open_settings=self.want_settings,
                                      bring_forward=lambda: agent_voice.show_window(0))
            self.adopt(engine)
            if not self.logging_available:
                self.attempt("Window action", engine.log_unavailable)
            self.attempt("Window action", engine.load_voices)
            self.serve(engine)
            done = True
        except BaseException as error:
            log_exception("Engine thread", error)
        finally:
            if engine is not None and not done:  # The microphone must still go off
                deadline = time.monotonic() + CLOSE_TIMEOUT
                while not self.attempt("Window close", engine.close) and time.monotonic() < deadline:
                    self.attempt("Window action", engine.poll)
                    time.sleep(POLL)
            with self.view:
                self.closed = done
                self.gone = not done
                self.start_over()
        if (done or self.closing.is_set()) and not self.window_gone:
            self.close_window()

    def serve(self, engine):
        """Run actions in order and look after the engine, until it has closed."""
        next_poll = next_watch = 0.0
        close_by = None
        while True:
            try:
                action = self.actions.get(timeout=max(0, next_poll - time.monotonic()))
            except queue.Empty:
                pass
            else:
                if not self.closing.is_set():
                    self.attempt("Window action", action, engine)
                    self.attempt("Window action", self.set, "preview_enabled", engine.can_preview())
            now = time.monotonic()
            if now < next_poll:
                continue
            next_poll = now + POLL
            self.attempt("Window action", engine.poll)
            if self.closing.is_set():
                close_by = close_by or now + CLOSE_TIMEOUT + 1
                # The deadline is for a close that keeps failing
                if self.attempt("Window close", engine.close) or now >= close_by:
                    return
            # Herdr's presses are actions too, so they wait for the page
            if self.loaded.is_set() and now >= next_watch:
                next_watch = now + AGENT_POLL / 1000
                self.attempt("Window action", engine.watch_agent)
            self.attempt("Window action", self.set, "preview_enabled", engine.can_preview())

    def close_window(self):
        """Close the window once the calls being answered are, as an answer to a closed window never returns."""
        with self.view:
            if self.destroying:
                return
            self.destroying = True
        deadline = time.monotonic() + 2
        while self.calls and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.2)  # For the last answers to reach the page
        self.may_close = True
        self.attempt("Window close", self.destroy)


def run(devices, host_apis, default_devices, logging_available):
    """Show the new window and return once it is closed. Raises StartFailed if its page never showed."""
    host = Host(lambda **options: Engine(devices, host_apis, default_devices, **options), logging_available)
    failure = None
    try:
        import webview

        view = webview.create_window("Workspace Voice", PAGE.as_uri(), js_api=host.api, width=900, height=700,
                                     min_size=(420, 560), background_color=BACKGROUND, text_select=True)
        view.events.closing += host.on_closing
        host.start(view.destroy)
        webview.start(gui="edgechromium", http_server=False, debug=False, private_mode=True)
    except Exception as error:
        failure = error
    finally:
        stopped = host.stop()  # Before the classic window could start a second engine
    if not stopped:
        LOG.warning("The engine did not stop, so no other window is opened")
    elif failure is not None and not host.loaded.is_set():
        raise StartFailed from failure
    elif host.timed_out:
        raise StartFailed
    if failure is not None:
        log_exception("New window", failure)
