"""Sends what is said to one Herdr agent: records it, turns it into text through OpenAI, and types it with hc.

The words and the audio stay in memory. Only durations, outcomes and status codes are logged.
"""

import contextlib
import http.client
import io
import json
import os
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from uuid import uuid4
import wave

import agent_voice
from audio import BLOCK, RATE, device_label, resolve_device
from diagnostics import LOG, failure_details, log_exception
from net import bounded_read, open_without_redirects
from voice import NOISE_CAPTIONS


TRANSCRIPTION_URL = "https://api.openai.com/v1/audio/transcriptions"
TRANSCRIPTION_MODEL = "gpt-4o-mini-transcribe"
TRANSCRIPTION_TIMEOUT = 60  # Seconds without progress
TRANSCRIPTION_LIMIT = 1_000_000  # Bytes
RECORDING_LIMIT = 300  # Seconds
STALL_LIMIT = 2  # Seconds without microphone frames before it counts as failed
SHORTEST = 0.3  # Seconds; anything less is an accidental click
QUIETEST = 0.005  # Peak level, of 1; below it only the microphone's own noise was recorded
READING_TIMEOUT = 3  # Longest to wait for a cut reading to close its audio device
SEND_TIMEOUT = 75  # Seconds; hc itself holds a message up to 60 for an unfinished draft
READY = frozenset({"idle", "working", "done", "error"})  # Statuses from hc ls that a message can be sent in
COMMAND_MARKS = "/!#@$ "  # Agents treat a message starting with one of these as a command

# What the window says. {} is the agent's name.
NOTHING_HEARD = "Nothing was heard, so nothing was sent."
LIMIT_REACHED = "The 5 minute limit was reached, so your words were not sent. They are in the text box to copy."
TURNED_OFF = "The agent's voice was turned off, so your words were not sent. They are in the text box to copy."
SWITCHED = "The voice was switched to another agent, so your words were not sent. They are in the text box to copy."
BLOCKED = "{} is waiting for a permission or an answer, so your words were not sent. They are in the text box to copy."
GONE = "{} is no longer running, so your words were not sent. They are in the text box to copy."
NOT_CONFIRMED = "Herdr could not confirm that {} is ready, so your words were not sent. They are in the text box to copy."
UNCLEAR = "Your words may or may not have reached {}. Look at its pane before sending them again."
NOT_SUBMITTED = "Your words were typed for {} but may not have been submitted. Look at its pane."
SENT = "Sent to {}. Waiting for its reply…"
OUTCOMES = {LIMIT_REACHED: "recording limit", TURNED_OFF: "voice off", SWITCHED: "voice switched", BLOCKED: "blocked",
            GONE: "agent gone", NOT_CONFIRMED: "not confirmed", UNCLEAR: "unclear", NOT_SUBMITTED: "not submitted",
            SENT: "sent"}  # For the log


class TalkProblem(RuntimeError):
    """There are no words to send. The message is safe to display."""


class Talk:
    """One message to an agent, in its own thread. Its events reach the window as ("talk", (self, event)).

    phase is "recording", "writing" (becoming text), "sending" or "over". It only moves forward, and only under
    the lock, so a message that was canceled is never sent, and one that is being sent can't be canceled.
    """

    def __init__(self, agent, key, microphone, events, reading=None):
        self.terminal = agent["terminal"]
        self.name = agent["name"]
        self.key = key
        self.microphone = microphone  # As saved in Settings, or None for the Windows default
        self.events = events
        self.reading = reading  # The thread of a cut reading, which may still be closing its audio device
        self.started = time.time()  # Compared with when Send was clicked in Herdr
        self.lock = threading.Lock()
        self.phase = "recording"
        self.held = None  # Why the words may only be shown, once that is so
        self.wake = threading.Event()  # Set when the recording has to end
        self.microphone_off = threading.Event()
        self.audio = []
        self.peak = 0.0
        self.last_frames = 0.0
        self.last_meter = 0.0
        self.receiving = False
        self.thread = threading.Thread(target=self.run, daemon=True)

    # Called by the window

    def finish(self):
        """End the recording and send it."""
        with self.lock:
            if self.phase == "recording":
                self.phase = "writing"
                self.wake.set()

    def cancel(self):
        """Discard the message. Returns False if it is already being sent or over."""
        with self.lock:
            if self.phase not in ("recording", "writing"):
                return False
            self.phase = "over"
            self.wake.set()
            return True

    def hold(self, why):
        """Only show the words once they are known. Does nothing if they are already being sent."""
        with self.lock:
            self.held = self.held or why

    # The thread

    def put(self, name, value=None):
        self.events.put(("talk", (self, (name, value))))

    def run(self):
        result = None
        words = ""
        try:
            try:
                self.record()
            finally:
                self.microphone_off.set()
                self.put("closed")
            if self.phase == "writing":
                words = self.listen_back()
                outcome = self.send(words)
                LOG.info("Talk ended: %s", OUTCOMES.get(outcome, "canceled"))
                if outcome is not None:
                    result = outcome.format(self.name), words, outcome == SENT
        except TalkProblem as problem:
            LOG.info("Talk ended without words")
            result = str(problem), "", False
        except Exception as error:
            log_exception("Talk", error)
            unsent = self.phase != "sending"
            result = "Something went wrong, so nothing was sent." if unsent else UNCLEAR.format(self.name), words, False
        finally:
            self.audio.clear()
            with self.lock:
                if self.phase == "over":  # Canceled, and the window already says why
                    result = None
                self.phase = "over"
            self.put("ended", result)

    def record(self):
        """Record until told to stop. The microphone is off when this returns or raises."""
        import sounddevice as sd

        if self.reading is not None:  # So two threads don't open and close audio devices at once
            deadline = time.monotonic() + READING_TIMEOUT
            while self.reading.is_alive() and time.monotonic() < deadline and not self.wake.is_set():
                self.reading.join(0.05)
        if self.wake.is_set():
            return
        lost = threading.Event()
        stream = None
        try:
            self.put("device", ("input", device_label(sd, None, self.microphone, "input")))
            stream = sd.RawInputStream(
                device=resolve_device(sd, None, self.microphone, "input"), samplerate=RATE, channels=1, dtype="int16",
                blocksize=BLOCK, callback=self.capture, finished_callback=lost.set,
            )
            self.put("microphone", None)  # Before the first frames say that it is active
            stream.start()
            started = self.last_frames = time.monotonic()
            LOG.info("Talk recording started")
            self.put("listening")
            while not self.wake.wait(0.02):
                now = time.monotonic()
                if lost.is_set() or not stream.active or now - self.last_frames > STALL_LIMIT:
                    LOG.warning("Talk microphone stopped")
                    raise TalkProblem("The microphone stopped working, so nothing was sent.")
                if now - started >= RECORDING_LIMIT:
                    self.hold(LIMIT_REACHED)
                    self.finish()
        except TalkProblem:
            raise
        except Exception as error:  # Whatever a sound driver raises
            LOG.warning("Talk microphone failed: %s", failure_details(error))
            raise TalkProblem("The microphone could not be used, so nothing was sent. Check it in Settings.") from error
        finally:
            if stream is not None:
                with contextlib.suppress(sd.PortAudioError):
                    stream.close()
                LOG.info("Talk recording ended after %.1f s", self.seconds())

    def capture(self, indata, frames, timing, status):
        if self.wake.is_set():
            return
        data = bytes(indata)
        samples = memoryview(data).cast("h")
        peak = max(max(samples, default=0), -min(samples, default=0)) / 32768
        self.audio.append(data)
        self.peak = max(self.peak, peak)
        self.last_frames = time.monotonic()
        if not self.receiving:
            self.receiving = True
            self.put("microphone", True)
        if self.last_frames - self.last_meter >= 0.1:
            self.last_meter = self.last_frames
            self.put("meter", peak)

    def seconds(self):
        return sum(map(len, self.audio)) / (RATE * 2)

    def listen_back(self):
        """Return the words in the recording."""
        if self.seconds() < SHORTEST or self.peak < QUIETEST:
            raise TalkProblem(NOTHING_HEARD)
        words = clean_words(transcribe(self.key, wav(b"".join(self.audio)), lambda: self.phase == "writing"))
        if not words:
            raise TalkProblem(NOTHING_HEARD)
        return words

    def send(self, words):
        """Type the words into the agent, once, if it is still the one that is on and can take them.

        Returns what the window says about it, or None if the message was canceled.
        """
        if self.held:
            return self.held
        problem, status = check_agent(self.terminal)
        if problem:
            return self.held or problem
        # Nobody can switch agents in Herdr between this look and the start of the send
        with agent_voice.state_lock():
            try:
                agent = agent_voice.patiently(agent_voice.read_agent)
            except OSError:
                return NOT_CONFIRMED
            if agent is None:
                self.hold(TURNED_OFF)
            elif agent["terminal"] != self.terminal:
                self.hold(SWITCHED)
            with self.lock:
                if self.phase != "writing":
                    return None
                if self.held:
                    return self.held
                self.phase = "sending"
            self.put("sending")
            try:
                program = start_send(self.terminal, words)
            except OSError as error:
                LOG.warning("Talk could not start hc: %s", failure_details(error))
                return NOT_CONFIRMED
        return send_outcome(program, status)


# Text

def wav(audio):
    file = io.BytesIO()
    with wave.open(file, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(RATE)
        output.writeframes(audio)
    return file.getvalue()


def transcription_request(key, recording):
    boundary = uuid4().hex
    fields = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
                     for name, value in (("model", TRANSCRIPTION_MODEL), ("response_format", "json")))
    body = (f'{fields}--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n").encode() + recording + f"\r\n--{boundary}--\r\n".encode()
    # A file object is sent in small parts, so the timeout is for each part and not for the whole upload
    request = urllib.request.Request(TRANSCRIPTION_URL, data=io.BytesIO(body), method="POST", headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}", "Content-Length": str(len(body))})
    request.add_unredirected_header("Authorization", "Bearer " + key)
    return request


def transcribe(key, recording, wanted):
    """Return the text of a WAV recording. Tries again once, if still wanted, when the network or OpenAI's server fails."""
    if not (key.isascii() and key.isprintable()):
        raise TalkProblem("The OpenAI key contains invalid characters, so nothing was sent. Check it in Settings.")
    for _ in range(2):
        try:
            request = transcription_request(key, recording)
            with open_without_redirects(request, timeout=TRANSCRIPTION_TIMEOUT) as response:
                text = json.loads(bounded_read(response, TRANSCRIPTION_LIMIT))["text"]
            if not isinstance(text, str):
                raise TypeError("The text is not a string")
            return text
        except urllib.error.HTTPError as error:
            error.close()
            LOG.warning("Transcription refused: http=%s", error.code)
            problem = refusal(error.code)
            again = error.code >= 500
        except (OSError, http.client.HTTPException) as error:
            LOG.warning("Transcription failed: %s", failure_details(error))
            problem = "OpenAI could not be reached, so nothing was sent. Check the network and try again."
            again = True
        except (KeyError, TypeError, ValueError) as error:
            LOG.warning("Transcription unreadable: %s", failure_details(error))
            problem = "OpenAI sent an answer the app could not read, so nothing was sent. Try again."
            again = False
        if not again or not wanted():
            break
    raise TalkProblem(problem)


def refusal(status):
    if status in (401, 403):
        return "OpenAI refused the key, so nothing was sent. Check the OpenAI key in Settings and its permissions."
    if status == 429:
        return "OpenAI got too many requests, so nothing was sent. Wait a moment, or check the account's usage limits."
    return f"OpenAI could not turn your words into text (HTTP {status}), so nothing was sent. Try again."


def clean_words(text):
    """Return the words on one line, safe to type into an agent, or "" if nothing was said."""
    text = " ".join(text.split())
    # Control and invisible characters could reach the terminal as keys, or hide a command mark
    text = "".join(character for character in text if not unicodedata.category(character).startswith("C"))
    text = " ".join(text.split()).lstrip(COMMAND_MARKS)
    if text.casefold() in NOISE_CAPTIONS or not any(character.isalnum() for character in text):
        return ""
    return text


# Herdr

def hc_environment():
    """The environment without Herdr's own variables, which would mark the message as from another agent."""
    return {name: value for name, value in os.environ.items() if not name.upper().startswith("HC_")}


def check_agent(terminal):
    """Return why nothing may be sent to this terminal now, or None, and the agent's status."""
    try:
        # Asked the same way as it is sent, so that both mean the same terminal
        agent = agent_voice.find_agent(terminal, hc_environment())
        status = agent and agent.get("status")
        if agent is None:
            return GONE, None
        if status == "blocked":
            return BLOCKED, status
        return None if status in READY else NOT_CONFIRMED, status
    except agent_voice.HC_FAILURES as error:
        LOG.warning("Talk agent check failed: %s", failure_details(error))
        return NOT_CONFIRMED, None


def start_send(terminal, words):
    # Never with --force: without it, hc refuses to type while the agent waits for a permission or an answer
    return subprocess.Popen([agent_voice.hc_program(), "send", "--", terminal, words], env=hc_environment(),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)


def send_outcome(program, status):
    """Wait for hc and return what the window says. status is the agent's from just before."""
    try:
        output, _ = program.communicate(timeout=SEND_TIMEOUT)
    except subprocess.TimeoutExpired:
        program.kill()  # So it can't send much later
        LOG.warning("Talk send timed out")
        return UNCLEAR
    code = program.returncode
    if code != 0:
        LOG.warning("Talk send failed: exit code %s", code)
        return {3: GONE, 9: BLOCKED, 11: GONE}.get(code, UNCLEAR)
    try:
        started = json.loads(output)["started"] is True
    except (KeyError, TypeError, ValueError):
        started = False
    # A working agent queues the message. Otherwise it can be left in the input box, such as while the agent starts.
    return SENT if started or status == "working" else NOT_SUBMITTED
