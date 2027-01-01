"""Offline checks of the engine without its window. Run with python -B -m unittest test_engine."""

import asyncio
import http.client
import http.server
import io
import json
import logging
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from types import SimpleNamespace
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

# Before anything can read it: no test may ever use the real key
os.environ.pop("OPENAI_API_KEY", None)
os.environ.pop("ELEVEN_LABS_API_KEY", None)

import engine
from engine import Engine
import memory
from memory import MemoryStore, describe_memory, run_memory_tool
import net
import settings
import speech
import voice
from voice import VoiceSession


HERE = Path(__file__).resolve().parent
SAVED = {"openai_key": "saved-openai-key", "eleven_key": "saved-eleven-key", "voice": "one"}
WINDOWS = {"OPENAI_API_KEY": "windows-openai-key", "ELEVEN_LABS_API_KEY": "windows-eleven-key"}
SECRETS = (*(SAVED[name] for name in ("openai_key", "eleven_key")), *WINDOWS.values(), "typed-secret")


class Service(http.server.BaseHTTPRequestHandler):
    """Stands in for OpenAI and ElevenLabs on this computer."""

    def do_GET(self):
        self.server.requests.append((self.path, self.headers))
        status, headers = self.server.answer
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        if status == 200:
            self.wfile.write(b'{"data": [], "voices": [{"voice_id": "one", "name": "Ann"}], "has_more": false}')
        else:
            self.wfile.write(b'{"detail": "typed-secret"}')  # Must never be shown or logged

    def log_message(self, *arguments):
        pass


def serve(test, answer=(200, {})):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Service)
    server.answer = answer
    server.requests = []
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server


class EngineTest(unittest.TestCase):
    """The engine with a temporary settings file and folders, and a local stand-in for both services."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.local = Path(folder.name)
        self.path = self.local / "settings.dat"
        self.service = serve(self)
        self.opened = Mock()
        self.forward = Mock()
        self.log = io.StringIO()
        handler = logging.StreamHandler(self.log)
        logger = logging.getLogger("workspace_voice")
        level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        self.addCleanup(logger.setLevel, level)
        self.addCleanup(logger.removeHandler, handler)
        (self.local / "agent-voice").mkdir()
        for change in (
            patch("engine.load_settings", lambda: settings.load_settings(self.path)),
            patch("engine.save_settings", lambda values: settings.save_settings(values, self.path)),
            patch("engine.MemoryStore", lambda: MemoryStore(self.local / "memories.md")),
            patch("engine.OPENAI_MODELS_URL", f"{self.service.url}/v1/models"),
            patch("speech.VOICES_URL", f"{self.service.url}/voices"),
            patch("agent_voice.FOLDER", self.local / "agent-voice"),
            patch("agent_voice.list_terminals", side_effect=OSError),
            patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}),
        ):
            change.start()
            self.addCleanup(change.stop)
        for name in (*WINDOWS, "WORKSPACE_VOICE_OPENAI_MODEL"):
            os.environ.pop(name, None)

    def engine(self, saved=SAVED, windows=False, **options):
        if saved is not None:
            settings.save_settings(saved, self.path)
        if windows:
            os.environ.update(WINDOWS)
        return Engine([], [], open_settings=self.opened, bring_forward=self.forward, **options)

    def wait(self, app, condition, timeout=5):
        deadline = time.monotonic() + timeout
        while not condition():
            self.assertLess(time.monotonic(), deadline, app.state)
            app.poll()
            time.sleep(0.005)

    def on_disk(self):
        return settings.load_settings(self.path)

    def assert_private(self, app):
        shown = json.dumps(app.snapshot(), ensure_ascii=False) + self.log.getvalue()
        for secret in SECRETS:
            self.assertNotIn(secret, shown)


class WithoutAWindowTests(EngineTest):
    def test_engine_works_where_tkinter_cannot_be_imported(self):
        program = textwrap.dedent("""
            import sys
            sys.modules["tkinter"] = None  # Importing it now fails
            import engine
            engine.load_settings = lambda: {}
            app = engine.Engine([], [])
            app.start()
            app.poll()
            print(app.snapshot()["settings_status"])
        """)
        environment = {**os.environ, "LOCALAPPDATA": str(self.local)}
        result = subprocess.run([sys.executable, "-B", "-c", program], cwd=HERE, env=environment, capture_output=True,
                                text=True, timeout=30, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.stdout.strip(), "Enter both API keys and click Save settings.")

    def test_snapshot_is_plain_data_without_keys(self):
        app = self.engine(windows=True)
        snapshot = app.snapshot()
        self.assertEqual(json.loads(json.dumps(snapshot)), snapshot)
        self.assertEqual(snapshot["keys"]["openai"],
                         {"set": True, "source": "windows", "note": "Using the key set in Windows"})
        for name in ("input_options", "output_options", "input_selected", "output_selected", "device_notice"):
            self.assertIn(name, snapshot)
        self.assert_private(app)
        snapshot["voice_options"].append("changed")
        self.assertEqual(app.state["voice_options"], [{"id": "one", "label": "one"}])

    def test_unavailable_device_and_log_are_told(self):
        app = self.engine({**SAVED, "input": ["USB mic", "MME"]})
        snapshot = app.snapshot()
        self.assertEqual(snapshot["input_selected"], "USB mic · MME (unavailable)")
        self.assertEqual(snapshot["input_options"], ["Windows default", "USB mic · MME (unavailable)"])
        self.assertIn("unavailable", snapshot["device_notice"])
        app.log_unavailable()
        self.assertEqual(app.state["settings_status"], "Could not write the local diagnostic log.")

    def test_saving_clears_the_device_notice_only_once_no_device_is_unavailable(self):
        app = self.engine({**SAVED, "input": ["USB mic", "MME"], "output": ["USB speakers", "MME"]})
        notice = app.snapshot()["device_notice"]
        microphone, speakers = "USB mic · MME (unavailable)", "USB speakers · MME (unavailable)"
        for selected, expected in (((microphone, "Windows default"), notice),
                                   (("Windows default", speakers), notice),
                                   (("Windows default", "Windows default"), "")):
            with self.subTest(selected=selected):
                self.assertTrue(app.save("", "", "one", *selected))
                self.assertEqual(app.snapshot()["device_notice"], expected)

    def test_changes_are_reported_as_they_happen(self):
        app = self.engine()
        changes = []
        app.changed = lambda name, value: changes.append((name, value))
        app.events.put(("reply_start", None))
        app.events.put(("text", "Hello "))
        app.events.put(("text", "there."))
        app.poll()
        self.assertEqual(changes, [("replay_enabled", False), ("reply", ""),
                                   ("reply_append", "Hello "), ("reply_append", "there.")])
        self.assertEqual(app.snapshot()["reply"], "Hello there.")


class KeyTests(EngineTest):
    def test_which_key_is_in_use(self):
        for confirmed in (None, False, True):
            for saved in ("", " saved "):
                for windows in (None, "", "  ", " windows "):
                    with self.subTest(confirmed=confirmed, saved=saved, windows=windows):
                        stored = {"openai_key": saved, "eleven_key": saved}
                        if confirmed is not None:
                            stored["keys_confirmed"] = confirmed
                        for name in WINDOWS:
                            os.environ.pop(name, None)
                            if windows is not None:
                                os.environ[name] = windows
                        app = self.engine(stored)
                        found = [("saved", saved.strip()), ("windows", (windows or "").strip())]
                        if not confirmed:
                            found.reverse()
                        source, key = next(((source, key) for source, key in found if key), (None, ""))
                        for service in ("openai", "eleven"):
                            self.assertEqual(app.key(service), key)
                            self.assertEqual(app.state["keys"][service]["source"], source)
                            self.assertIs(app.state["keys"][service]["set"], source is not None)
                        notes = {"saved": "Using the key saved here", "windows": "Using the key set in Windows",
                                 None: "No key yet"}
                        self.assertEqual(app.state["keys"]["openai"]["note"], notes[source])

    def save(self, app, openai, eleven):
        return app.save(openai, eleven, "one", "Windows default", "Windows default")

    def test_save_never_copies_a_windows_key(self):
        app = self.engine({"voice": "one"}, windows=True)
        for openai, eleven in (("windows-openai-key", "windows-eleven-key"),
                               (" windows-openai-key\n", "\twindows-eleven-key "), ("", "  ")):
            self.assertTrue(self.save(app, openai, eleven))
            self.assertEqual((self.on_disk()["openai_key"], self.on_disk()["eleven_key"]), ("", ""))
            self.assertIs(self.on_disk()["keys_confirmed"], True)
            self.assertEqual(app.key("openai"), "windows-openai-key")
            self.assertEqual(app.state["keys"]["eleven"]["source"], "windows")

    def test_after_save_a_saved_key_beats_the_windows_one(self):
        app = self.engine(windows=True)
        self.assertEqual(app.key("openai"), "windows-openai-key")  # An old saved key doesn't take over
        self.assertTrue(self.save(app, " typed-secret ", "windows-eleven-key"))
        self.assertEqual(self.on_disk()["openai_key"], "typed-secret")
        self.assertEqual(app.key("openai"), "typed-secret")
        self.assertEqual(app.state["keys"]["openai"]["note"], "Using the key saved here")
        self.assertEqual(self.engine(None).key("openai"), "typed-secret")

    def test_failed_save_keeps_the_previous_keys(self):
        app = self.engine()
        with patch("engine.save_settings", side_effect=OSError):
            self.assertFalse(self.save(app, "typed-secret", ""))
        self.assertEqual(app.key("openai"), "saved-openai-key")

    def test_voice_picker_keeps_the_marker_and_keys(self):
        for stored in (SAVED, {**SAVED, "keys_confirmed": True}, {**SAVED, "keys_confirmed": False}):
            app = self.engine(stored, windows=True)
            app.voices = {"one": "Ann", "two": "Bob"}
            app.choose_voice("two")
            self.assertEqual(self.on_disk(), {**stored, "voice": "two"})

    def test_a_marker_must_be_true_or_false(self):
        for marker in (True, False):
            settings.save_settings({"keys_confirmed": marker}, self.path)
            self.assertIs(self.on_disk()["keys_confirmed"], marker)
        for marker in (1, 0, "true", None):
            settings.save_settings({"keys_confirmed": marker}, self.path)
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                self.on_disk()

    def test_every_use_gets_the_same_key(self):
        app = self.engine({**SAVED, "keys_confirmed": True}, windows=True)
        app.agent = {"terminal": "t4", "name": "Lead"}
        with patch("engine.Talk") as talk:
            talk.return_value = Mock(phase="recording")
            app.start_talk()
        self.assertEqual(talk.call_args.args[1], "saved-openai-key")
        app.talk = None
        app.waiting = "Hello."
        with patch("engine.Reading") as reading:
            app.read_next()
        config = reading.call_args.args[1]
        self.assertEqual((config["openai_key"], config["eleven_key"]), ("saved-openai-key", "saved-eleven-key"))
        app.reading = None
        app.show(start_enabled=True)
        configs = []
        app.run = configs.append
        app.start()
        app.worker.join(3)
        self.assertEqual((configs[0]["openai_key"], configs[0]["eleven_key"]), ("saved-openai-key", "saved-eleven-key"))
        app.load_voices()
        self.wait(app, lambda: app.state["refresh_enabled"])
        self.assertEqual(self.service.requests[-1][1]["xi-api-key"], "saved-eleven-key")


class VoiceListTests(EngineTest):
    def test_snapshot_alone_is_enough_to_pick_a_voice(self):
        app = self.engine()
        snapshot = app.snapshot()
        self.assertEqual((snapshot["voice_choice"], snapshot["voice_options"]), ("one", [{"id": "one", "label": "one"}]))
        changes = {}
        app.changed = changes.__setitem__
        app.voices_loaded(app.voice_request, [("one", "Ann"), ("two", "Bob")], None)
        snapshot = app.snapshot()
        self.assertEqual(snapshot["voice_options"], [{"id": "one", "label": "Ann"}, {"id": "two", "label": "Bob"}])
        self.assertEqual(changes["voice_options"], snapshot["voice_options"])
        app.choose_voice(snapshot["voice_options"][1]["id"])
        self.assertEqual((self.on_disk()["voice"], app.snapshot()["voice_choice"]), ("two", "Bob"))

    def test_a_blank_voice_is_ignored_and_a_voice_is_trimmed(self):
        app = self.engine()
        app.voices = {"one": "Ann", "two": "Bob"}
        before = self.path.read_bytes()
        changes = []
        app.changed = lambda name, value: changes.append(name)
        for value in (None, 7, b"two", ["two"], "", "  \t\n"):
            with self.subTest(value=value):
                changes.clear()
                app.choose_voice(value)
                self.assertEqual((app.current_voice(), self.path.read_bytes()), ("one", before))
                self.assertIn("voice_options", changes)
        app.choose_voice(" two\n")
        self.assertEqual((app.current_voice(), self.on_disk()["voice"]), ("two", "two"))

    def test_a_new_key_loads_even_while_a_list_is_on_its_way(self):
        app = self.engine()
        with patch("engine.threading.Thread") as thread:
            app.load_voices()
            app.refresh_voices()  # The user's Refresh waits
            self.assertEqual((thread.call_count, app.voice_request), (1, 1))
            app.save("", "typed-secret", "one", "Windows default", "Windows default")
            self.assertEqual((thread.call_count, app.voice_request), (2, 2))
        app.voices_loaded(1, [("old", "Old")], None)
        self.assertIsNone(app.voices)
        self.assertFalse(app.state["refresh_enabled"])


class GuardTests(EngineTest):
    AGENT = {"terminal": "t4", "name": "Lead"}

    def test_actions_refuse_while_their_buttons_are_off(self):
        app = self.engine()
        app.stop_call()
        app.interrupt()
        app.agent_reply = "Hello."
        app.replay()
        app.send_talk()
        app.start_talk()
        app.press_talk()
        self.assertIsNone(app.microphone_token())
        self.assertEqual((app.state["status"], app.stop.is_set(), app.waiting, app.talk, app.reading),
                         ("Ready to start", False, None, None, None))
        self.assertTrue(app.commands.empty())
        app.show(start_enabled=False)
        app.start()
        self.assertIsNone(app.worker)

    def test_actions_refuse_while_closing(self):
        app = self.engine()
        app.agent, app.agent_reply = self.AGENT, "Hello."
        app.worker, app.talk = None, None
        app.show(stop_enabled=True, interrupt_enabled=True, replay_enabled=True, reconnect_enabled=True)
        app.close_by = time.monotonic() + 3
        with patch("engine.Talk", side_effect=AssertionError("talked")), patch("engine.threading.Thread") as thread:
            app.start()
            app.start_talk()
            app.replay()
            app.test_keys("typed-secret", "typed-secret")
            thread.assert_not_called()
        app.worker = Mock()
        app.talk = Mock(phase="recording")
        app.stop_call()
        app.interrupt()
        app.send_talk()
        app.reconnect_microphone(app.call_number, None)
        app.talk.finish.assert_not_called()
        self.assertEqual((app.stop.is_set(), app.commands.empty(), app.waiting), (False, True, None))

    def test_a_microphone_is_reconnected_only_in_the_call_it_was_chosen_for(self):
        app = self.engine()
        app.run = lambda config: None
        app.start()
        app.events.put(("microphone", True))
        app.poll()
        token = app.microphone_token()
        app.reconnect_microphone(token, None)
        self.assertEqual(app.commands.get_nowait(), ("microphone", None))
        app.events.put(("ended", None))
        app.poll()
        app.start()
        app.reconnect_microphone(token, None)
        self.assertTrue(app.commands.empty())

    def test_presses_from_herdr_obey_the_buttons_and_a_missing_key_opens_settings(self):
        app = self.engine()
        for button in ("stop", "interrupt", "replay", "send"):
            app.press_from_herdr(button)
        self.assertTrue(app.commands.empty())
        self.opened.assert_not_called()
        app.saved["eleven_key"] = ""
        app.press_from_herdr("start")
        self.opened.assert_called_once_with()
        self.forward.assert_called_once_with()
        self.assertIsNone(app.worker)


class KeyCheckTests(EngineTest):
    def check(self, app, openai="typed-secret", eleven="typed-secret"):
        app.test_keys(openai, eleven)
        self.wait(app, lambda: "Testing" not in app.state["openai_test"] + app.state["eleven_test"])
        return app.state["openai_test"], app.state["eleven_test"]

    def test_working_keys_go_only_in_their_header_and_are_not_saved(self):
        app = self.engine()
        before = self.path.read_bytes()
        self.assertEqual(self.check(app, " typed-secret\n", "typed-secret "),
                         ("OpenAI: The key works.", "ElevenLabs: The key works."))
        headers = {path.split("?")[0]: headers for path, headers in self.service.requests}
        self.assertEqual(headers["/v1/models"]["Authorization"], "Bearer typed-secret")
        self.assertIsNone(headers["/v1/models"]["xi-api-key"])
        self.assertEqual(headers["/voices"]["xi-api-key"], "typed-secret")
        self.assertIsNone(headers["/voices"]["Authorization"])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(app.key("openai"), "saved-openai-key")
        self.assert_private(app)

    def test_each_refusal(self):
        app = self.engine()
        for status, openai, eleven in (
            (401, "OpenAI: The key was refused.", "did not accept"),
            (403, "OpenAI: The key is accepted, but it can't list models, which restricted keys often can't. "
                  "Start a call to be sure.", "did not accept"),
            (500, "OpenAI: Unexpected answer (HTTP 500). Try again later.", "HTTP 500"),
        ):
            self.service.answer = status, {}
            results = self.check(app)
            self.assertEqual(results[0], openai)
            self.assertIn(eleven, results[1])
            self.assertIn(f"http={status}", self.log.getvalue())
        self.assert_private(app)

    def test_a_redirect_is_not_followed(self):
        elsewhere = serve(self)
        app = self.engine()
        for status in (301, 302, 303, 307, 308):
            self.service.answer = status, {"Location": f"{elsewhere.url}/taken"}
            self.assertEqual(self.check(app), (f"OpenAI: Unexpected answer (HTTP {status}). Try again later.",
                                               f"ElevenLabs: Unexpected answer (HTTP {status}). Try again later."))
        self.assertEqual(elsewhere.requests, [])
        self.assert_private(app)

    def test_network_failure(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
        app = self.engine()
        with (patch("engine.OPENAI_MODELS_URL", f"http://127.0.0.1:{port}/"),
              patch("speech.VOICES_URL", f"http://127.0.0.1:{port}/")):
            openai, eleven = self.check(app)
        self.assertEqual(openai, "OpenAI: Could not be reached. Check the network and try again.")
        self.assertRegex(eleven, "Could not reach ElevenLabs|too long")
        self.assert_private(app)

    def test_an_unexpected_error_shows_and_logs_nothing_from_it(self):
        app = self.engine()
        with (patch("engine.urllib.request.build_opener", side_effect=RuntimeError("typed-secret")),
              patch("engine.list_voices", side_effect=RuntimeError("typed-secret"))):
            self.assertEqual(self.check(app), ("OpenAI: The key could not be tested.",
                                               "ElevenLabs: The key could not be tested."))
        self.assertIn("RuntimeError", self.log.getvalue())
        self.assert_private(app)

    def test_empty_and_malformed_keys_send_nothing(self):
        app = self.engine()
        with patch("engine.threading.Thread") as thread:
            app.test_keys("  ", "")
            self.assertEqual((app.state["openai_test"], app.state["eleven_test"]),
                             ("OpenAI: No key entered.", "ElevenLabs: No key entered."))
            for key in ("typed\nsecret", "typed-secret•"):
                app.test_keys(key, key)
                self.assertEqual((app.state["openai_test"], app.state["eleven_test"]),
                                 ("OpenAI: The key contains invalid characters.",
                                  "ElevenLabs: The key contains invalid characters."))
            thread.assert_not_called()
        self.assertEqual(self.service.requests, [])
        self.assert_private(app)

    def test_an_older_result_is_ignored(self):
        app = self.engine()
        with patch("engine.threading.Thread"):
            app.test_keys("typed-secret", "typed-secret")
            app.test_keys("typed-secret", "")
        app.events.put(("key_test", (1, "openai", "Old")))
        app.events.put(("key_test", (1, "eleven", "Old")))
        app.poll()
        self.assertEqual((app.state["openai_test"], app.state["eleven_test"]),
                         ("OpenAI: Testing…", "ElevenLabs: No key entered."))
        app.events.put(("key_test", (2, "openai", "New")))
        app.poll()
        self.assertEqual(app.state["openai_test"], "OpenAI: New")


class PhaseTests(EngineTest):
    AGENT = {"terminal": "t4", "name": "Lead"}

    def post(self, app, *events):
        for event in events:
            app.events.put(event)
        app.poll()
        return app.state["phase"]

    def test_a_call_names_its_phase(self):
        app = self.engine()
        self.assertEqual(app.state["phase"], "ready")
        app.run = lambda config: None
        app.start()
        self.assertEqual(app.state["phase"], "connecting")
        for phase in ("connecting", "listening", "thinking", "speaking", "problem", "reconnecting"):
            self.assertEqual(self.post(app, ("phase", phase)), phase)
        self.assertEqual(self.post(app, ("phase", "ready")), "listening")  # "Ready" during a call
        self.assertEqual(self.post(app, ("reconnecting", None)), "reconnecting")
        app.stop_call()
        self.assertEqual(app.state["phase"], "stopping")
        self.assertEqual(self.post(app, ("phase", "listening")), "stopping")  # Said just before it stopped
        self.assertEqual(self.post(app, ("ended", None)), "ready")

    def test_a_call_that_fails_is_a_problem_until_the_next_phase(self):
        for failure in (RuntimeError("broken"), OSError("broken"), ValueError("broken")):
            with self.subTest(failure=failure):
                app = self.engine()
                with patch("engine.VoiceSession.run", side_effect=failure), \
                        patch("engine.should_reconnect", return_value=False):
                    app.start()
                    self.wait(app, lambda: app.worker is None)
                self.assertEqual(app.state["phase"], "problem")
                app.run = lambda config: None
                app.start()
                self.assertEqual(app.state["phase"], "connecting")
                self.assertEqual(self.post(app, ("ended", None)), "ready")

    def test_a_message_names_its_phase(self):
        app = self.engine()
        app.agent = self.AGENT
        with patch("engine.Talk") as talk:
            talk.return_value = Mock(phase="recording", terminal="t4")
            talk.return_value.name = "Lead"
            app.start_talk()
            talk = app.talk
            self.assertEqual(app.state["phase"], "connecting")
            self.assertEqual(self.post(app, ("talk", (talk, ("listening", None)))), "recording")
            talk.finish.side_effect = lambda: setattr(talk, "phase", "writing")
            app.send_talk()
            self.assertEqual(app.state["phase"], "sending")
            self.assertEqual(self.post(app, ("talk", (talk, ("closed", None)))), "sending")
            self.assertEqual(self.post(app, ("talk", (talk, ("sending", None)))), "sending")
            self.assertEqual(self.post(app, ("talk", (talk, ("ended", ("Sent.", "Hi", True))))), "ready")
            app.talk_ended = float("-inf")
            talk.phase = "recording"
            app.start_talk()
            self.assertEqual(self.post(app, ("talk", (app.talk, ("ended", ("Not sent.", "Hi", False))))), "problem")
            app.start_talk()
            app.interrupt()
            self.assertEqual(app.state["phase"], "ready")  # Canceling is no failure

    def test_a_reading_names_its_phase(self):
        app = self.engine()
        app.waiting = "Hello."
        with patch("engine.Reading") as reading:
            reading.return_value = Mock(stop=threading.Event())
            app.read_next()
            current = app.reading
            self.assertEqual(app.state["phase"], "thinking")
            self.assertEqual(self.post(app, ("reading", (current, ("phase", "speaking")))), "speaking")
            self.assertEqual(self.post(app, ("reading", (current, ("phase", "ready")))), "ready")
            self.assertEqual(self.post(app, ("reading", (current, ("ended", None)))), "ready")
            for phase in ("problem", "speaking"):
                app.waiting = "Again."
                app.read_next()
                events = [("reading", (app.reading, ("phase", phase))), ("reading", (app.reading, ("ended", None)))]
                self.assertEqual(self.post(app, *events), "problem" if phase == "problem" else "ready")

    def test_saving_leaves_the_phase_alone_while_something_is_on(self):
        app = self.engine()
        arguments = ("", "", "one", "Windows default", "Windows default")
        for name, value in (("worker", Mock()), ("talk", Mock()), ("reading", Mock(stop=threading.Event()))):
            with self.subTest(name=name):
                setattr(app, name, value)
                app.show(status="Busy", phase="speaking")
                self.assertTrue(app.save(*arguments))
                self.assertEqual((app.state["status"], app.state["phase"]), ("Busy", "speaking"))
                setattr(app, name, None)
        self.assertTrue(app.save(*arguments))
        self.assertEqual((app.state["status"], app.state["phase"]), ("Settings saved", "ready"))

    def test_the_session_reports_a_phase_beside_each_status(self):
        events = queue.SimpleQueue()
        session = VoiceSession({}, events, threading.Event(), queue.SimpleQueue(), lambda: "one")
        session.report("thinking", "Thinking")
        self.assertEqual([events.get_nowait(), events.get_nowait()], [("status", "Thinking"), ("phase", "thinking")])


class ConversationTests(EngineTest):
    def post(self, app, *events):
        for event in events:
            app.events.put(event)
        app.poll()

    def said(self, app):
        return [(entry["who"], entry["text"]) for entry in app.conversation]

    def test_words_are_passed_on_once_in_the_order_spoken_before_the_reply(self):
        events = queue.SimpleQueue()
        session = VoiceSession({}, events, threading.Event(), queue.SimpleQueue(), lambda: "one")
        sent = []

        async def send(kind, **payload):
            sent.append(kind)
            if kind == "response.create":
                events.put(("asked", None))

        async def talk():
            for item in ("first", "noise", "second", "third"):
                session.spoken_order.append(item)
                session.pending_turns[item] = (False, None)
            await session.resolve_turn("second", "  Two  ", send)  # Transcribed before the turn before it
            self.assertTrue(events.empty())
            await session.resolve_turn("first", "One", send)
            await session.resolve_turn("noise", "[cough]", send)
            await session.resolve_turn("third", None, send)  # Answered without a transcript
            await session.resolve_turn("third", "Late", send)

        asyncio.run(talk())
        passed = []
        while not events.empty():
            passed.append(events.get_nowait())
        passed = [event for event in passed if event[0] in ("said", "asked")]
        self.assertEqual(passed, [("said", "One"), ("said", "Two"), ("said", None), ("asked", None)])

    def test_the_conversation_keeps_who_said_what_in_order(self):
        app = self.engine()
        changes = []
        app.conversation_changed = changes.append
        app.run = lambda config: None
        app.start()
        self.assertEqual(self.said(app), [])  # Nothing above the first call to divide it from
        self.post(app, ("said", "Question"), ("reply_start", None), ("text", "An "), ("text", "answer."),
                  ("said", None), ("reply_start", None), ("text", "Sorry?"), ("ended", None))
        self.assertEqual(self.said(app), [("you", "Question"), ("assistant", "An answer."),
                                          ("you", "(words not available)"), ("assistant", "Sorry?")])
        numbers = [entry["number"] for entry in app.conversation]
        self.assertEqual(numbers, sorted(set(numbers)))
        self.assertIs(changes[2], app.conversation[1])  # The same entry, grown in place
        app.start()
        self.assertEqual(self.said(app)[-1], ("divider", "New call"))
        self.post(app, ("ended", None))
        app.start()
        self.assertEqual([entry["who"] for entry in app.conversation].count("divider"), 1)

    def test_agent_replies_and_sent_messages_are_added_and_replay_adds_nothing(self):
        app = self.engine()
        app.agent = {"terminal": "t4", "name": "Lead"}
        with patch("engine.Reading") as reading:
            reading.return_value = Mock(stop=threading.Event())
            app.waiting = "Done."
            app.read_next()
            app.reading = None
            app.show(replay_enabled=True)
            app.replay()
            self.assertEqual(self.said(app), [("agent", "Done.")])
            app.reading = None
        for words, sent in (("Kept", False), ("Please test", True)):
            app.talk = Mock(phase="writing", terminal="t4")
            app.talk.name = "Lead"
            self.post(app, ("talk", (app.talk, ("ended", ("Status.", words, sent)))))
        self.assertEqual(self.said(app), [("agent", "Done."), ("you", "Please test")])
        self.assertEqual([entry["name"] for entry in app.conversation], ["Lead", "Lead"])

    def test_unsent_words_are_state_until_cleared(self):
        app = self.engine()
        app.talk = Mock(phase="writing", terminal="t4")
        self.post(app, ("talk", (app.talk, ("ended", ("Not sent.", "Kept words", False)))))
        self.assertEqual((app.state["unsent"], app.state["unsent_reason"]), ("Kept words", "Not sent."))
        self.assertEqual(self.said(app), [])
        app.clear_conversation()
        self.assertEqual((app.unsent, app.state["unsent"], app.state["unsent_reason"]), ("", "", ""))

    def test_only_the_last_entries_are_kept_and_clear_empties_them(self):
        app = self.engine()
        for number in range(engine.CONVERSATION_LIMIT + 5):
            app.add_entry("you", str(number))
        self.assertEqual(len(app.conversation), 200)
        self.assertEqual(app.conversation[0]["text"], "5")
        changes = []
        app.conversation_changed = changes.append
        self.post(app, ("reply_start", None), ("text", "Half "))
        app.clear_conversation()
        self.assertEqual((app.conversation, changes[-1]), ([], None))
        self.post(app, ("text", "the rest."))
        self.assertEqual(self.said(app), [("assistant", "the rest.")])

    def test_nothing_said_is_logged_or_written(self):
        app = self.engine()
        app.run = lambda config: None
        before = sorted(path.name for path in self.local.rglob("*"))
        app.start()
        self.post(app, ("said", "private-words"), ("reply_start", None), ("text", "private-reply"), ("ended", None))
        app.clear_conversation()
        self.assertNotIn("private-", self.log.getvalue())
        self.assertEqual(sorted(path.name for path in self.local.rglob("*")), before)


class MemoryNoticeTests(EngineTest):
    """These run memory.py's own messages, so a change to how one starts fails here."""

    def warnings_of(self, note):
        app = self.engine()
        app.events.put(("memory", note))
        app.poll()
        self.assertEqual(app.state["memory_note"], note)  # The classic window still shows it all
        return app.state["memory_changes"], app.state["memory_warnings"]

    def test_every_warning_and_failure_is_shown_in_full(self):
        store = MemoryStore(self.local / "memories.md")
        notices = []

        def tool(name, **arguments):
            worked, notice, _ = run_memory_tool(store, name, json.dumps(arguments))
            self.assertFalse(worked)
            notices.append(notice)

        tool("save_memory", fact="x" * 400)
        tool("save_memory", fact="...")
        tool("save_memory", fact="damaged \ud800")
        tool("save_memory", fact="The password is hunter2")
        tool("forget_memory", reference="nothing")
        tool("save_memory")
        with patch.object(MemoryStore, "write", return_value=False):
            tool("save_memory", fact="A fact")
        with patch.object(Path, "write_bytes", side_effect=OSError):
            tool("save_memory", fact="A fact")
        with patch("memory.MEMORY_LIMIT", 1):
            tool("save_memory", fact="A fact")
        for content, limit in ((b"- A fact\n", 1), (b"- A fact\n", 10), (b"\0", 8000), (b"\xff", 8000)):
            store.path.write_bytes(content)
            with patch("memory.MEMORY_LIMIT", limit):
                notices.append(describe_memory(store)[1])
        notices.append(voice.TOOLS_SKIPPED)
        self.assertEqual(len(set(notices)), len(notices))
        for notice in notices:
            with self.subTest(notice=notice):
                self.assertTrue(notice)
                self.assertEqual(self.warnings_of(notice), ("", notice))

    def test_changes_and_unknown_lines_are_changes(self):
        store = MemoryStore(self.local / "memories.md")
        saved = run_memory_tool(store, "save_memory", json.dumps({"fact": "That is 1 characters"}))
        updated = run_memory_tool(store, "update_memory", json.dumps(
            {"reference": saved[2]["reference"], "fact": "Memory is full of cellos"}))
        forgotten = run_memory_tool(store, "forget_memory", json.dumps({"reference": updated[2]["reference"]}))
        for notice in (saved[1], updated[1], forgotten[1], "Something new about Sam."):
            with self.subTest(notice=notice):
                self.assertEqual(self.warnings_of(notice), (notice, ""))
        note = f"{saved[1]}\n{voice.TOOLS_SKIPPED}"
        self.assertEqual(self.warnings_of(note), (saved[1], voice.TOOLS_SKIPPED))


class OneKeyTests(EngineTest):
    def test_testing_one_service_leaves_the_other(self):
        app = self.engine()
        app.test_keys("typed-secret")
        self.wait(app, lambda: app.state["openai_test"] == "OpenAI: The key works.")
        self.assertEqual(app.state["eleven_test"], "")
        self.assertEqual([path for path, _ in self.service.requests], ["/v1/models"])
        app.test_keys(eleven_key="typed-secret")
        self.wait(app, lambda: app.state["eleven_test"] == "ElevenLabs: The key works.")
        self.assertEqual(app.state["openai_test"], "OpenAI: The key works.")

    def test_an_old_result_is_ignored_for_its_own_service_only(self):
        app = self.engine()
        with patch("engine.threading.Thread"):
            app.test_keys("typed-secret", "typed-secret")
            app.test_keys("typed-secret")
        app.events.put(("key_test", (1, "openai", "Old")))
        app.events.put(("key_test", (1, "eleven", "Current")))
        app.poll()
        self.assertEqual((app.state["openai_test"], app.state["eleven_test"]),
                         ("OpenAI: Testing…", "ElevenLabs: Current"))

    def test_the_key_after_save(self):
        app = self.engine({**SAVED, "keys_confirmed": True}, windows=True)
        for typed, expected in ((None, "saved-openai-key"), ("", "windows-openai-key"), ("  ", "windows-openai-key"),
                                (" typed-secret ", "typed-secret")):
            self.assertEqual(app.key_after_save("openai", typed), expected)
        os.environ.pop("OPENAI_API_KEY")
        self.assertEqual(app.key_after_save("openai", ""), "")
        self.assertEqual(app.state["saved_keys"], {"openai": True, "eleven": True})


class Answer(io.BytesIO):
    def read(self, *arguments):
        raise AssertionError("read without a limit")


class PreviewRequestTests(EngineTest):
    SAMPLE = "https://storage.example.com/sample.mp3"

    def opener(self, details=None, sample=b"mp3-bytes"):
        self.requests = []
        details = json.dumps({"preview_url": self.SAMPLE}).encode() if details is None else details

        def open_url(request, timeout):
            self.requests.append((request, timeout))
            answer = details if len(self.requests) == 1 else sample
            if isinstance(answer, Exception):
                raise answer
            return Answer(answer)

        return open_url

    def problem(self, **options):
        with self.assertRaises(speech.PreviewProblem) as raised:
            speech.preview_sample("typed-secret", "one", open_url=self.opener(**options))
        self.assertNotIn("typed-secret", str(raised.exception))
        return str(raised.exception)

    def test_the_key_goes_to_elevenlabs_only_as_an_unredirected_header(self):
        with patch("speech.VOICE_URL", "https://api.elevenlabs.io/v1/voices"):
            sample = speech.preview_sample("typed-secret", "a/b?c #", open_url=self.opener())
        self.assertEqual(sample, b"mp3-bytes")
        (details, timeout), (download, _) = self.requests
        self.assertEqual(details.full_url, "https://api.elevenlabs.io/v1/voices/a%2Fb%3Fc%20%23")
        self.assertEqual(details.unredirected_hdrs, {"Xi-api-key": "typed-secret"})
        self.assertEqual((details.headers, timeout), ({}, 10))
        self.assertEqual(download.full_url, self.SAMPLE)
        self.assertEqual((download.headers, download.unredirected_hdrs), ({}, {}))

    def test_bad_answers_are_said_plainly(self):
        self.assertIn("no sample", self.problem(details=b"{}"))
        self.assertIn("no sample", self.problem(details=b'{"preview_url": null}'))
        for details in (b"not json", b"[]", b'{"preview_url": 7}'):
            self.assertIn("could not be read", self.problem(details=details))
        self.assertIn("too large", self.problem(details=b" " * (speech.VOICE_DETAILS_LIMIT + 1)))
        self.assertIn("too large", self.problem(sample=b"x" * (speech.SAMPLE_LIMIT + 1)))
        for error in (OSError(), TimeoutError(), http.client.IncompleteRead(b"")):
            self.assertIn("Check the network", self.problem(details=error))
            self.assertIn("Check the network", self.problem(sample=error))
        for status, part in ((401, "did not accept the key"), (404, "does not know"), (500, "HTTP 500")):
            error = urllib.error.HTTPError("u", status, "typed-secret", {}, io.BytesIO(b"typed-secret"))
            self.assertIn(part, self.problem(details=error))

    def test_only_a_public_https_address_is_downloaded_from(self):
        for address in ("http://storage.example.com/a", "file:///c:/a", "https://127.0.0.1/a", "https://[::1]/a",
                        "https://10.0.0.1/a", "https://2130706433/a", "https://127.1/a", "https://0x7f.0x1/a",
                        "https://localhost/a", "https://a.localhost/a", "https://localhost./a", "https://intranet/a",
                        "https://storage.example.com:8443/a", "https://user@storage.example.com/a", "https:///a",
                        "https://storage.example.com:bad/a"):
            with self.subTest(address=address):
                self.assertIn("could not be read", self.problem(details=json.dumps({"preview_url": address}).encode()))
                self.assertEqual(len(self.requests), 1)
        self.assertTrue(speech.sample_address_allowed("https://storage.googleapis.com:443/a.mp3?x=1"))

    def test_a_real_answer_is_read_up_to_its_limit(self):
        opener = urllib.request.build_opener(net.NoRedirects).open
        request = urllib.request.Request(f"{self.service.url}/anything")
        body = speech.read_limited(opener, request, 1000)
        self.assertTrue(body.startswith(b'{"data"'))
        with self.assertRaises(speech.PreviewProblem):
            speech.read_limited(opener, request, len(body) - 1)

    def test_a_redirect_is_not_followed(self):
        elsewhere = serve(self)
        for status in (301, 302, 307, 308):
            self.service.answer = status, {"Location": f"{elsewhere.url}/taken"}
            with patch("speech.VOICE_URL", f"{self.service.url}/v1/voices"):
                with self.assertRaises(speech.PreviewProblem):
                    speech.preview_sample("typed-secret", "one")
        self.assertEqual(elsewhere.requests, [])
        self.assertIsNone(net.NoRedirects().redirect_request(None, None, 302, "", {}, "https://elsewhere"))


class VoiceListRequestTests(EngineTest):
    def test_a_redirect_is_refused_and_the_key_goes_nowhere_else(self):
        elsewhere = serve(self)
        for status in (301, 302, 303, 307, 308):
            self.service.answer = status, {"Location": f"{elsewhere.url}/taken"}
            with self.subTest(status=status), self.assertRaisesRegex(speech.VoiceListError, f"HTTP {status}"):
                speech.list_voices("typed-secret")
        self.assertEqual(elsewhere.requests, [])
        self.assertEqual(len(self.service.requests), 5)


class Speakers:
    """Stands in for sounddevice's output stream and records what is played."""

    def __init__(self, test):
        self.streams = []
        self.failure = None
        self.hold = threading.Event()
        self.hold.set()
        speakers = self

        class Stream:
            def __init__(self, **options):
                self.options, self.played, self.calls = options, bytearray(), []
                speakers.streams.append(self)

            def start(self):
                self.calls.append("start")

            def write(self, data):
                speakers.hold.wait(5)
                if speakers.failure:
                    raise speakers.failure
                self.played.extend(data)

            def stop(self):
                self.calls.append("stop")

            def abort(self):
                self.calls.append("abort")

            def close(self):
                self.calls.append("close")

        for change in (patch("sounddevice.RawOutputStream", Stream),
                       patch("sounddevice.query_devices", return_value=DEVICES),
                       patch("sounddevice.query_hostapis", return_value=[{"name": "MME"}])):
            change.start()
            test.addCleanup(change.stop)


DEVICES = [{"name": "USB speakers", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2}]
SPEAKERS = "USB speakers · MME (0)"


class PreviewTests(EngineTest):
    SAMPLES = bytes(range(200)) * 24

    def setUp(self):
        super().setUp()
        self.speakers = Speakers(self)
        self.asked = []

        def sample(key, voice_id):
            self.asked.append((key, voice_id))
            return b"mp3-bytes"

        change = patch("engine.preview_sample", side_effect=sample)
        self.sample = change.start()
        self.addCleanup(change.stop)

    def app(self, saved=SAVED):
        settings.save_settings(saved, self.path)
        app = Engine(DEVICES, [{"name": "MME"}], open_settings=self.opened, bring_forward=self.forward)
        self.addCleanup(app.stop_preview)
        return app

    def fetched(self, app, label=SPEAKERS, voice_id="one", key="typed-secret"):
        app.preview(voice_id, key, label)
        self.wait(app, lambda: app.state["preview"]["stage"] != "loading")
        return app.state["preview"]["number"]

    def idle(self, app):
        self.wait(app, lambda: app.state["preview"]["stage"] == "idle")
        return app.state["preview_note"]

    def test_a_preview_plays_on_the_chosen_and_the_default_device(self):
        app = self.app()
        for label, device in ((SPEAKERS, 0), ("Windows default", None)):
            with self.subTest(label=label):
                number = self.fetched(app, label)
                self.assertEqual(app.state["preview"]["stage"], "sample")
                self.assertEqual(app.sample(number), b"mp3-bytes")
                self.assertEqual(app.sample(number - 1), b"")
                app.preview_play(number, self.SAMPLES)
                self.assertEqual(app.state["preview"]["stage"], "playing")
                self.assertEqual(self.idle(app), "")
                stream = self.speakers.streams[-1]
                self.assertEqual((stream.options["device"], stream.options["samplerate"]), (device, 24000))
                self.assertEqual(bytes(stream.played), self.SAMPLES)
                self.assertEqual(stream.calls, ["start", "stop", "close"])
        self.assertEqual(self.asked[0], ("typed-secret", "one"))
        self.assertEqual(app.sample(number), b"")
        self.assert_private(app)
        self.assertNotIn("mp3-bytes", json.dumps(app.snapshot()) + self.log.getvalue())

    def test_an_unavailable_or_failing_device_is_said_and_no_other_is_used(self):
        app = self.app({**SAVED, "output": ["Old speakers", "MME"]})
        number = self.fetched(app, "Old speakers · MME (unavailable)")
        app.preview_play(number, self.SAMPLES)
        self.assertIn("unavailable or failed", self.idle(app))
        self.assertEqual(self.speakers.streams, [])
        self.speakers.failure = OSError("broken")
        app.preview_play(self.fetched(app), self.SAMPLES)
        self.assertIn("unavailable or failed", self.idle(app))
        self.assertEqual(len(self.speakers.streams), 1)

    def test_bad_samples_keys_and_voices(self):
        app = self.app()
        for samples in (b"", b"x", bytes(engine.PREVIEW_LIMIT + 2)):
            app.preview_play(self.fetched(app), samples)
            self.assertEqual(self.idle(app), "The sample could not be read.")
        self.assertEqual(self.speakers.streams, [])
        app.preview_failed(self.fetched(app))
        self.assertEqual(self.idle(app), "The sample could not be read.")
        self.sample.reset_mock()
        for voice_id, key, note in (("", "typed-secret", "Choose a voice to preview."), ("one", "", "No key entered."),
                                    ("one", "typed\nsecret", "The key contains invalid characters.")):
            app.preview(voice_id, key, SPEAKERS)
            self.assertEqual(self.idle(app), note)
        app.preview("one", "typed-secret", "Not a device")
        self.sample.assert_not_called()

    def test_a_failed_request_shows_and_logs_nothing_from_it(self):
        app = self.app()
        for failure, note in ((speech.PreviewProblem("No sample."), "No sample."),
                              (RuntimeError("typed-secret"), "The sample could not be fetched.")):
            self.sample.side_effect = failure
            self.fetched(app)
            self.assertEqual(self.idle(app), note)
        self.assert_private(app)

    def test_stopping_and_older_previews(self):
        app = self.app()
        number = self.fetched(app)
        app.stop_preview()
        app.preview_play(number, self.SAMPLES)
        app.events.put(("preview", (number, "sample", (b"late", ""))))
        app.poll()
        self.assertEqual((app.state["preview"]["stage"], self.speakers.streams), ("idle", []))
        self.speakers.hold.clear()
        app.preview_play(self.fetched(app), self.SAMPLES)
        first = app.player
        app.preview_play(self.fetched(app), self.SAMPLES)  # A second preview stops the first
        self.assertTrue(first.stop.is_set())
        self.assertIs(app.player.previous, first.thread)
        time.sleep(0.05)
        self.assertEqual(len(self.speakers.streams), 1)  # The second waits for the first to close its stream
        self.speakers.hold.set()
        self.idle(app)
        self.assertEqual(self.speakers.streams[0].calls, ["start", "abort", "close"])
        self.assertEqual(bytes(self.speakers.streams[1].played), self.SAMPLES)

    def playing(self, app):
        self.speakers.hold.clear()
        app.preview_play(self.fetched(app), self.SAMPLES)
        return app.player

    def test_a_call_a_message_or_a_reading_stops_it_and_waits_for_it(self):
        app = self.app()
        player = self.playing(app)
        configs = []
        app.run = configs.append
        with patch.object(Engine, "run_after", autospec=True) as run_after:
            app.start()
            app.worker.join(3)
        self.assertTrue(player.stop.is_set())
        self.assertIs(run_after.call_args.args[1], player.thread)
        app.preview("one", "typed-secret", SPEAKERS)
        self.assertEqual(app.state["preview"]["stage"], "idle")  # Not during a call
        self.speakers.hold.set()
        player.thread.join(3)
        app.worker = None
        app.show(start_enabled=True)
        player = self.playing(app)
        app.agent = {"terminal": "t4", "name": "Lead"}
        with patch("engine.Talk") as talk:
            talk.return_value = Mock(phase="recording")
            app.start_talk()
        self.assertIs(talk.call_args.args[4], player.thread)
        self.assertTrue(player.stop.is_set())
        self.speakers.hold.set()
        player.thread.join(3)
        app.talk = None
        player = self.playing(app)
        with patch("engine.Reading") as reading:
            app.waiting = "Hello."
            app.read_next()
        self.assertIs(reading.call_args.args[4], player.thread)
        self.assertTrue(player.stop.is_set())
        self.speakers.hold.set()

    def test_closing_stops_it_and_waits_for_its_stream(self):
        app = self.app()
        player = self.playing(app)
        self.assertFalse(app.close())
        self.assertTrue(player.stop.is_set())
        self.speakers.hold.set()
        self.wait(app, app.close)
        self.assertEqual(self.speakers.streams[0].calls[-1], "close")


class WindowKeyTests(EngineTest):
    """The window's key fields, with the real window."""

    def test_fields_start_and_stay_with_the_key_in_use(self):
        import gc
        import tkinter as tk
        from classic import App

        settings.save_settings(SAVED, self.path)
        os.environ.update(WINDOWS)
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(gc.collect)
        self.addCleanup(root.destroy)
        app = App(root, [], [], {})
        app.engine.events.put(app.engine.events.get(timeout=5))  # The voice list
        app.poll()
        self.assertEqual((app.openai_key.get(), app.eleven_key.get()), tuple(WINDOWS.values()))
        self.assertEqual(app.openai_note.get(), "Using the key set in Windows")
        app.openai_key.set("")
        app.eleven_key.set("typed-secret")
        app.apply_settings()
        self.assertEqual((app.openai_key.get(), app.eleven_key.get()), ("windows-openai-key", "typed-secret"))
        self.assertEqual(app.eleven_note.get(), "Using the key saved here")
        app.engine.events.put(app.engine.events.get(timeout=5))  # The list for the new key
        app.poll()
        app.test_keys()
        deadline = time.monotonic() + 5
        while app.test_results.get().count("works") < 2:
            self.assertLess(time.monotonic(), deadline, app.test_results.get())
            root.update()
            time.sleep(0.01)


if __name__ == "__main__":
    unittest.main()
