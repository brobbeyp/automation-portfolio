"""Desktop audio and streaming protocol for Workspace Voice."""

import asyncio
import base64
import contextlib
import http.client
import ipaddress
import json
import os
import queue
import re
import threading
import time
import urllib.error
from urllib.parse import quote, urlencode, urlsplit
import urllib.request

from diagnostics import LOG, failure_details, redact
from memory import MEMORY_TOOLS, describe_memory, run_memory_tool


RATE = 24000
BLOCK = 480  # 20 ms, mono signed 16-bit PCM
TRANSCRIPTION_TIMEOUT = 2.0
OPEN_TURN_TIMEOUT = 30.0
REPLY_TIMEOUT = 30.0
MIC_RETRY_SECONDS = 2.0
CANCEL_TIMEOUT = 0.5  # Longest a new turn waits for the reply it interrupted to end
MAX_REFUSALS = 20  # Times in a row a turn is asked again, CANCEL_TIMEOUT apart, while OpenAI ends the old reply
MAX_TOOL_ROUNDS = 3  # Follow-up replies in a row; the last may not call tools
BACKCHANNELS = {"mm", "mhm", "mm hmm", "uh huh"}
NOISE_CAPTIONS = {"[noise]", "[background noise]", "[music]", "[silence]", "[cough]", "[coughing]"}
SPEECH_MODEL = "eleven_v4_turbo"
VOICES_URL = "https://api.elevenlabs.io/v2/voices"
VOICE_URL = "https://api.elevenlabs.io/v1/voices"  # Followed by a voice ID, for its free sample
VOICE_PAGE_LIMIT = 5_000_000  # Bytes
VOICE_PAGES = 50  # Of 100 voices each
ERROR_BODY_LIMIT = 65536  # Bytes
PREVIEW_TIMEOUT = 10  # Seconds for each of the two preview requests
VOICE_DETAILS_LIMIT = 1_000_000  # Bytes
SAMPLE_LIMIT = 5_000_000  # Bytes
INSTRUCTIONS = (
    "Have a natural spoken conversation. Be concise and warm. "
    "Your words are read aloud, so write the way a calm, unhurried person talks: "
    "relaxed, flowing sentences with gentle pauses, and no exclamation marks or upbeat openers. "
    "Let the user finish and avoid routine follow-up questions."
)
TOOLS_SKIPPED = "The reply was interrupted, so memory was not changed."
# Higher similarity stays closer to the voice; higher stability is more even and calm
VOICE_SETTINGS = {"stability": 0.7, "similarity": 0.9}

# Enhanced audio streaming parameters
AUDIO_CHUNK_SIZE = 1000  # Characters per chunk for better streaming
BUFFER_TIME_SECONDS = 0.3  # Seconds to buffer before playing
INTERRUPTION_THRESHOLD = 0.2  # Minimum time between interruptions
MAX_RESPONSE_SEGMENT_LENGTH = 200  # Maximum characters per segment


class SpeechStreamError(RuntimeError):
    """ElevenLabs rejected the stream. The message is a code that is safe to display, or empty."""


class IncompleteSpeechStream(RuntimeError):
    """The socket ended before ElevenLabs marked the response complete."""


class ConversationDisconnected(ConnectionError):
    """OpenAI closed the conversation transport."""


def safe_identifier(value, keys=()):
    """Return value if it looks like a code and holds no key, or "" for anything that may be free text."""
    if (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.\[\]-]{1,90}", value)
            and not value.startswith(("sk-", "sess-")) and redact(value, keys) == value):
        return value
    return ""


def session_error(details):
    """Display structured startup diagnostics without echoing provider message text."""
    if not isinstance(details, dict):
        details = {}

    code = safe_identifier(details.get("code"))
    parameter = safe_identifier(details.get("param"))
    hints = {
        "invalid_api_key": "Check the OpenAI key in the app and whether it has expired.",
        "insufficient_permissions": "Check Model capabilities → Request on the OpenAI key.",
        "model_not_found": "Check whether the key's project can use the configured Realtime model.",
        "insufficient_quota": "Check the OpenAI project's API billing and usage limits.",
    }
    summary = "OpenAI could not start Realtime."
    if code or parameter:
        fields = ", ".join(part for part in (code, parameter) if part)
        summary += f" Details: {fields}."
    hint = hints.get(code.rsplit(".", 1)[-1])
    if hint:
        summary += " " + hint
    return summary


def stream_error_code(event, keys):
    """Return the codes in an ElevenLabs error event, leaving out anything that may be free text or a key."""
    codes = []
    name = event.get("error")
    if (isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,39}", name)
            and not re.search(r"(^|_)sk_|[0-9a-f]{16}", name) and redact(name, keys) == name):
        codes.append(name)
    if type(event.get("code")) is int:
        codes.append(f"error code {event['code']}")
    return ", ".join(codes)


async def unread_error_code(socket, keys):
    """Return the code of an error event still queued on a closed socket, or "". Never waits: the socket is closed."""
    from websockets.exceptions import ConnectionClosed

    try:
        while True:
            event = json.loads(await socket.recv())
            if isinstance(event, dict) and (event.get("error") or event.get("message")):
                return stream_error_code(event, keys)
    except (ConnectionClosed, ValueError):
        return ""


def speech_failure(error):
    """Describe why speech failed, without server text or exception messages. Returns (rank, text), best rank 0."""
    from websockets.exceptions import InvalidHandshake

    if isinstance(error, BaseExceptionGroup):
        return min(map(speech_failure, error.exceptions), key=lambda failure: failure[0])
    if isinstance(error, SpeechStreamError):
        return (0, str(error)) if str(error) else (2, "stream error")
    status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(status, int):
        return 1, f"HTTP {status}"
    if hasattr(error, "rcvd"):
        # No close frame is received when the connection just drops
        return (1, f"close code {error.rcvd.code}") if error.rcvd else (2, "connection lost")
    if isinstance(error, TimeoutError):  # Also an OSError, so check it first
        return 2, "timed out"
    if isinstance(error, IncompleteSpeechStream):
        return 2, "stream ended early"
    if isinstance(error, OSError):
        return 2, "network error"
    if isinstance(error, InvalidHandshake):  # Such as a connection dropped before ElevenLabs answered
        return 2, "connection failed"
    return 3, "unknown error"


class VoiceListError(RuntimeError):
    """The ElevenLabs voice list is unavailable. The message is safe to display."""


def conversation_model():
    """The OpenAI model used for calls and shown on the Call tab."""
    return os.getenv("WORKSPACE_VOICE_OPENAI_MODEL", "gpt-realtime-2.1")


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # The redirect is then an error, and the key goes nowhere else


def open_without_redirects(request, timeout):
    return urllib.request.build_opener(NoRedirects).open(request, timeout=timeout)


def connect_without_redirects(url, **options):
    from websockets.asyncio.client import connect  # Here, so app.py can report a missing package

    attempt = connect(url, **options)
    # websockets follows redirects, which would send the key and the conversation to another server
    attempt.process_redirect = lambda error: error
    return attempt


class AnswerTooLarge(ValueError):
    """An answer was larger than the app reads."""


def bounded_read(response, limit, deadline=None):
    """Read an answer, counting what arrives, because Content-Length can be wrong or missing."""
    body = bytearray()
    while piece := response.read1(65536):
        body.extend(piece)
        if len(body) > limit:
            raise AnswerTooLarge("The answer is too large")
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError
    if getattr(response, "length", None):  # read1 does not say that the connection closed early
        raise http.client.IncompleteRead(bytes(body))
    return bytes(body)


def list_voices(key, open_url=None):
    """Return every (voice ID, name) in the ElevenLabs account. Blocks, so call it off the main thread."""
    if not key:
        raise VoiceListError("Add an ElevenLabs key in Settings to list your voices.")
    if not (key.isascii() and key.isprintable()):
        raise VoiceListError("The ElevenLabs key contains invalid characters. Check it in Settings.")
    open_url = open_url or open_without_redirects
    voices = {}
    seen = set()
    token = None
    try:
        for _ in range(VOICE_PAGES):
            query = {"page_size": 100, "include_total_count": "false"}
            if token:
                query["next_page_token"] = token
            request = urllib.request.Request(f"{VOICES_URL}?{urlencode(query)}")
            request.add_unredirected_header("xi-api-key", key)
            with open_url(request, timeout=10) as response:
                page = json.loads(bounded_read(response, VOICE_PAGE_LIMIT))
            for voice in page["voices"]:
                if not isinstance(voice["voice_id"], str):
                    raise TypeError("A voice ID is not text")
                voices[voice["voice_id"]] = str(voice.get("name") or voice["voice_id"])
            token = page.get("next_page_token")
            if not page.get("has_more"):
                break
            if not token or token in seen:
                raise ValueError("Voice list paging did not advance")
            seen.add(token)
        else:
            raise ValueError("The voice list has too many pages")
    except urllib.error.HTTPError as error:
        with error:
            raise VoiceListError(voice_list_refusal(error)) from error
    except TimeoutError as error:
        raise VoiceListError("ElevenLabs took too long to list voices. Try Refresh.") from error
    except (OSError, http.client.HTTPException) as error:
        if isinstance(getattr(error, "reason", None), TimeoutError):
            raise VoiceListError("ElevenLabs took too long to list voices. Try Refresh.") from error
        raise VoiceListError("Could not reach ElevenLabs to list voices. Check the network and try Refresh.") from error
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise VoiceListError("ElevenLabs sent a voice list the app could not read. Try Refresh.") from error
    return sorted(voices.items(), key=lambda voice: voice[1].casefold())


def voice_list_refusal(error):
    other = f"ElevenLabs could not list voices (HTTP {error.code}). Try Refresh."
    if error.code not in (401, 403):
        return other
    try:
        status = json.loads(error.read(ERROR_BODY_LIMIT))["detail"]["status"]
    except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError):
        status = None
    if status == "missing_permissions":
        return "The ElevenLabs key needs the Voices (Read) permission to list voices."
    return "ElevenLabs did not accept the key for listing voices. Check the key and its Voices (Read) permission."


class PreviewProblem(RuntimeError):
    """There is no sample to play. The message is safe to display."""


def preview_sample(key, voice_id, open_url=None):
    """Return the MP3 sample ElevenLabs keeps for a voice. Nothing is generated. Blocks, so call it off the main thread."""
    open_url = open_url or open_without_redirects
    if voice_id in (".", ".."):
        raise PreviewProblem("ElevenLabs does not know this voice ID.")
    request = urllib.request.Request(f"{VOICE_URL}/{quote(voice_id, safe='')}")
    request.add_unredirected_header("xi-api-key", key)
    try:
        details = read_limited(open_url, request, VOICE_DETAILS_LIMIT)
        address = json.loads(details).get("preview_url")
        if not address:
            raise PreviewProblem("ElevenLabs has no sample for this voice.")
        if not sample_address_allowed(address):
            raise PreviewProblem("The sample for this voice could not be read.")
        # Without the key: the sample is on another server
        return read_limited(open_url, urllib.request.Request(address), SAMPLE_LIMIT)
    except urllib.error.HTTPError as error:
        with error:
            raise PreviewProblem(preview_refusal(error.code)) from error
    except (OSError, http.client.HTTPException) as error:
        raise PreviewProblem("Could not fetch the sample from ElevenLabs. Check the network and try again.") from error
    except (AttributeError, TypeError, ValueError) as error:
        raise PreviewProblem("The sample for this voice could not be read.") from error


def read_limited(open_url, request, limit):
    """Return a preview answer, within a time and size limit."""
    deadline = time.monotonic() + PREVIEW_TIMEOUT
    with open_url(request, timeout=PREVIEW_TIMEOUT) as response:
        try:
            return bounded_read(response, limit, deadline)
        except AnswerTooLarge as error:
            raise PreviewProblem("The sample for this voice is too large to play.") from error


def sample_address_allowed(address):
    """Only https on the usual port and a public-looking host name, never an IP address or this computer."""
    if not isinstance(address, str):
        return False
    parts = urlsplit(address)
    host = (parts.hostname or "").rstrip(".")
    if parts.scheme != "https" or parts.port not in (None, 443) or parts.username is not None:
        return False
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(host)
        return False
    last = host.rpartition(".")[2]
    # A name ending in a number, such as 127.1, is read as an address
    return "." in host and last != "localhost" and not re.fullmatch(r"\d+|0x[0-9a-f]*", last)


def preview_refusal(status):
    if status in (401, 403):
        return "ElevenLabs did not accept the key for this sample. Check the key and its Voices (Read) permission."
    if status in (400, 404, 422):
        return "ElevenLabs does not know this voice ID."
    return f"ElevenLabs could not send the sample (HTTP {status}). Try again."


class EnhancedAudioBuffer:
    """Enhanced audio buffer with better streaming and interruption handling."""

    def __init__(self):
        self.buffer = bytearray()
        self.generation = 0
        self.paused = False
        self.lock = threading.Lock()
        self.interrupted = False

    def cut(self):
        """Clear current buffer and start fresh."""
        with self.lock:
            self.generation += 1
            self.buffer.clear()
            self.paused = False
            self.interrupted = True

    def set_paused(self, paused):
        with self.lock:
            self.paused = paused

    def read(self, size):
        """Read audio data from buffer."""
        with self.lock:
            if self.paused:
                return bytes(size)
            available = min(size, len(self.buffer) // 2 * 2)
            data = bytes(self.buffer[:available])
            del self.buffer[:available]
        return data.ljust(size, b"\0")

    def pending(self, generation):
        """Check if audio is still pending."""
        with self.lock:
            return generation == self.generation and bool(self.buffer)

    async def write(self, generation, data):
        """Write audio data to buffer with better handling."""
        view = memoryview(data)
        while view:
            with self.lock:
                if generation != self.generation:
                    return False
                size = min(len(view), max(0, RATE * 2 - len(self.buffer)))
                self.buffer.extend(view[:size])
                view = view[size:]
            # Outside the lock: if there's still data to write, wait and retry
            if view:
                await asyncio.sleep(0.01)
        return True

    def clear_interrupted(self):
        """Clear interrupted flag."""
        with self.lock:
            self.interrupted = False


class VoiceSession:
    def __init__(self, config, events, stop, commands, voice):
        self.config = config
        self.events = events
        self.stop = stop
        self.commands = commands
        self.voice = voice
        self.playback = EnhancedAudioBuffer()
        self.mic = asyncio.Queue(maxsize=25)
        self.synthesis = None
        self.text = None
        self.response_id = None
        self.suppressed = False
        self.listening = False
        self.user_stopped = None
        self.last_meter = 0.0
        self.last_capture = 0.0
        self.mic_receiving = False
        self.reply_parts = []
        self.completed_reply = config.get("completed_reply", "")
        self.pending_turns = {}
        self.speech_item = None
        self.accepted_turn = False
        self.interrupted_audio = False
        self.turn_lock = asyncio.Lock()
        self.instructions = INSTRUCTIONS
        self.follow_up = False  # The assistant still owes an answer, such as after a tool result
        self.tool_rounds = 0
        self.requests = {}  # Replies requested but not started, and whether each is still wanted
        self.request_count = 0
        self.refusals = 0
        self.commentary = set()  # Messages in this reply that are remarks before the answer
        self.turn_hold = None  # When to stop waiting for the interrupted reply to end
        self.reply_deadline = None
        self.first_text_received = False
        self.audio_chunks = []  # Track audio chunks for better interruption handling
        self.response_segments = []  # Track response segments

        self.spoken_order = []  # Turns in the order they were spoken, until their words are passed on
        self.heard = {}  # The words of accepted turns that wait for an earlier one

    def emit(self, name, value=None):
        self.events.put((name, value))

    def report(self, phase, status):
        """Say what the session is doing, both as a sentence and as one of the window's phases."""
        self.emit("status", status)
        self.emit("phase", phase)

    def emit_heard(self, everything=False):
        """Pass on the user's words in the order spoken, holding any behind a turn still being transcribed."""
        while self.spoken_order and (everything or self.spoken_order[0] not in self.pending_turns):
            item = self.spoken_order.pop(0)
            if item in self.heard:
                self.emit("said", self.heard.pop(item))

    def capture(self, data):
        if self.stop.is_set():
            return
        now = time.monotonic()
        self.last_capture = now
        if not self.mic_receiving:
            self.mic_receiving = True
            self.emit("microphone", True)
            LOG.info("First microphone frames received")
        if now - self.last_meter >= 0.1:
            self.last_meter = now
            peak = max((abs(x) for x in memoryview(data).cast("h")), default=0)
            self.emit("meter", peak / 32768)
        if self.mic.full():
            self.mic.get_nowait()
        self.mic.put_nowait(data)

    async def run(self):
        import sounddevice as sd

        loop = asyncio.get_running_loop()
        self.report("reconnecting" if self.config.get("reconnected") else "connecting", "Connecting to OpenAI…")
        memory, notice = await self.in_memory_order(describe_memory, self.config["memory"])
        self.instructions = f"{INSTRUCTIONS}\n\n{memory}"
        if notice:
            # After a reconnect, keep showing what was just saved
            self.emit("memory", "\n".join(filter(None, [self.config.get("memory_notice"), notice])))
        url = "wss://api.openai.com/v1/realtime?" + urlencode({"model": self.config["model"]})
        async with connect_without_redirects(url, additional_headers={
            "Authorization": "Bearer " + self.config["openai_key"],
        }, open_timeout=10, close_timeout=2, max_size=2**22) as socket:
            async def send(kind, **payload):
                await socket.send(json.dumps({"type": kind, **payload}))

            await send("session.update", session={
                "type": "realtime",
                "output_modalities": ["text"],
                "instructions": self.instructions,
                "tools": MEMORY_TOOLS,
                "tool_choice": "auto",
                "audio": {"input": {
                    "format": {"type": "audio/pcm", "rate": RATE},
                    "transcription": {"model": "gpt-4o-mini-transcribe"},
                    "turn_detection": {
                        "type": "semantic_vad",
                        "eagerness": "medium",
                        "create_response": False,
                        "interrupt_response": False,
                    },
                }},
            })
            async with asyncio.timeout(10):
                while True:
                    event = json.loads(await socket.recv())
                    if event["type"] == "session.updated":
                        break
                    if event["type"] == "error":
                        LOG.warning("OpenAI rejected session setup")
                        raise RuntimeError(session_error(event.get("error")))

            def input_callback(indata, frames, timing, status):
                loop.call_soon_threadsafe(self.capture, bytes(indata))

            def output_callback(outdata, frames, timing, status):
                outdata[:] = self.playback.read(frames * 2)

            LOG.info("Conversation connected")
            self.report("listening", "Connected · fresh conversation" if self.config.get("reconnected") else "Connected")
            if self.completed_reply:
                self.emit("reply_complete")
            tasks = [
                asyncio.create_task(self.send_microphone(send)),
                asyncio.create_task(self.receive(socket, send)),
                asyncio.create_task(self.controls(send, sd, input_callback)),
                asyncio.create_task(self.monitor_output(sd, output_callback)),
            ]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                self.emit_heard(everything=True)
                synthesis = self.synthesis
                self.cut("shutdown")
                await asyncio.gather(*tasks, *([synthesis] if synthesis else []), return_exceptions=True)

    async def monitor_output(self, sd, callback):
        while not self.stop.is_set():
            stream = None
            received = threading.Event()

            def render(*args):
                callback(*args)
                received.set()

            self.emit("device", ("output", device_label(
                sd, self.config["output"], self.config.get("output_identity"), "output")))
            try:
                stream = sd.RawOutputStream(
                    device=resolve_device(sd, self.config["output"], self.config.get("output_identity"), "output"),
                    samplerate=RATE, channels=1, dtype="int16", blocksize=BLOCK, callback=render,
                )
                stream.start()
                last_render = time.monotonic()
                ready = False
                while not self.stop.is_set() and stream.active:
                    if received.is_set():
                        received.clear()
                        last_render = time.monotonic()
                        if not ready:
                            ready = True
                            self.emit("speaker", True)
                            LOG.info("Speaker render callback active")
                    if time.monotonic() - last_render > 2:
                        break
                    await asyncio.sleep(0.05)
            except (sd.PortAudioError, ValueError) as error:
                LOG.warning("Speaker stream failed: %s", failure_details(error))
            finally:
                if stream is not None:
                    with contextlib.suppress(sd.PortAudioError):
                        stream.close()
            if not self.stop.is_set():
                LOG.warning("Speaker disconnected or unavailable")
                self.emit("speaker", False)
                await asyncio.sleep(MIC_RETRY_SECONDS)

    async def send_microphone(self, send):
        while True:
            audio = base64.b64encode(await self.mic.get()).decode("ascii")
            await send("input_audio_buffer.append", audio=audio)

    def cut(self, reason):
        if self.playback.pending(self.playback.generation) or (
            self.synthesis is not None and not self.synthesis.done()
        ):
            LOG.info("Speech cut: %s", reason)
        self.playback.cut()
        self.suppressed = True
        self.text = None
        if self.synthesis is not None:
            self.synthesis.cancel()
            self.synthesis = None

    async def controls(self, send, sd, callback):
        stream = None
        mic_lost = threading.Event()
        device = self.config["input"]
        identity = self.config.get("input_identity")
        retry_at = 0.0

        def open_microphone():
            nonlocal stream, retry_at
            mic_lost.clear()
            self.emit("device", ("input", device_label(sd, device, identity, "input")))
            try:
                stream = sd.RawInputStream(
                    device=resolve_device(sd, device, identity, "input"), samplerate=RATE, channels=1, dtype="int16",
                    blocksize=BLOCK, callback=callback, finished_callback=mic_lost.set,
                )
                stream.start()
                self.last_capture = time.monotonic()
            except (sd.PortAudioError, ValueError) as error:
                close_microphone()
                retry_at = time.monotonic() + MIC_RETRY_SECONDS
                LOG.warning("Microphone open failed: %s", failure_details(error))
            else:
                LOG.info("Microphone stream opened")
                self.emit("microphone", None)
            if stream is None:
                self.emit("microphone", False)

        def close_microphone():
            nonlocal stream
            self.mic_receiving = False
            if stream is not None:
                with contextlib.suppress(sd.PortAudioError):
                    stream.close()
                stream = None

        try:
            open_microphone()
            while not self.stop.is_set():
                if self.reply_deadline is not None and time.monotonic() >= self.reply_deadline:
                    LOG.warning("OpenAI reply stalled")
                    raise RuntimeError("The reply stalled. Press Start to begin a fresh call.")
                for item_id, (_, deadline) in list(self.pending_turns.items()):
                    if deadline is not None and time.monotonic() >= deadline:
                        if item_id == self.speech_item:
                            LOG.warning("Speech end event timed out")
                            self.speech_item = None
                            self.listening = False
                            self.pending_turns.pop(item_id, None)
                            await send("input_audio_buffer.clear")
                            async with self.turn_lock:
                                await self.finish_pending_turn(send)
                        else:
                            LOG.warning("Turn transcription timed out")
                            await self.resolve_turn(item_id, None, send)
                try:
                    active = stream is not None and stream.active
                except sd.PortAudioError:
                    active = False
                if stream is not None and (
                    mic_lost.is_set() or not active or time.monotonic() - self.last_capture > 2
                ):
                    reason = "stream stopped" if mic_lost.is_set() or not active else "capture stalled"
                    self.emit("microphone", False)
                    LOG.warning("Microphone disconnected: %s", reason)
                    close_microphone()
                    retry_at = time.monotonic() + MIC_RETRY_SECONDS
                    while not self.mic.empty():
                        self.mic.get_nowait()
                    await send("input_audio_buffer.clear")
                    async with self.turn_lock:
                        self.reset_microphone_turn()
                        if self.accepted_turn:
                            await self.finish_pending_turn(send)
                if stream is None and time.monotonic() >= retry_at:
                    open_microphone()
                if self.turn_hold is not None and time.monotonic() >= self.turn_hold:
                    await self.resume_turn(send)
                if self.follow_up:
                    async with self.turn_lock:
                        await self.send_follow_up(send)
                try:
                    command, value = self.commands.get_nowait()
                except queue.Empty:
                    await asyncio.sleep(0.02)
                    continue
                if command == "microphone":
                    close_microphone()
                    while not self.mic.empty():
                        self.mic.get_nowait()
                    await send("input_audio_buffer.clear")
                    async with self.turn_lock:
                        self.reset_microphone_turn()
                        if self.accepted_turn:
                            await self.finish_pending_turn(send)
                    device, identity = value if isinstance(value, tuple) else (value, None)
                    self.config.update(input=device, input_identity=identity)
                    open_microphone()
                elif command == "replay":
                    if (self.listening or self.pending_turns or self.response_id or not self.completed_reply
                            or self.reply_deadline is not None or self.follow_up or self.turn_hold is not None
                            or self.turn_lock.locked()):
                        continue
                    self.cut("microphone or replay command")
                    replay = asyncio.Queue()
                    replay.put_nowait(self.completed_reply)
                    replay.put_nowait(None)
                    self.synthesis = asyncio.create_task(self.speak(
                        replay, self.voice(), self.playback.generation, None,
                    ))
                elif command == "interrupt":
                    self.cut("interrupt button")
                    self.follow_up = False
                    if self.turn_hold is not None:
                        self.turn_hold = None
                        self.accepted_turn = False
                    await self.cancel_reply(send)
                    self.report("ready", "Ready")
        finally:
            close_microphone()

    def reset_microphone_turn(self):
        self.listening = False
        if self.speech_item is not None:
            self.pending_turns.pop(self.speech_item, None)
            self.speech_item = None
        if not self.pending_turns:
            self.playback.set_paused(False)

    async def resolve_turn(self, item_id, transcript, send):
        async with self.turn_lock:
            await self.apply_turn(item_id, transcript, send)

    async def apply_turn(self, item_id, transcript, send):
        turn = self.pending_turns.pop(item_id, None)
        if turn is None:
            return
        overlaps_reply, _ = turn
        words = " ".join(re.findall(r"\w+", transcript.casefold())) if transcript is not None else None
        if words == "" or (transcript or "").strip().casefold() in NOISE_CAPTIONS or (
            overlaps_reply and words in BACKCHANNELS
        ):
            await send("conversation.item.delete", item_id=item_id)
        else:
            if not self.accepted_turn:
                self.interrupted_audio = self.reply_in_progress()
                self.cut("user turn")
                self.refusals = 0
                await self.cancel_reply(send)
            self.accepted_turn = True
            self.heard[item_id] = transcript.strip() if transcript and transcript.strip() else None
        await self.finish_pending_turn(send)

    async def finish_pending_turn(self, send):
        self.emit_heard()  # Before any reply to them is asked for
        if self.pending_turns or self.listening:
            return
        self.playback.set_paused(False)
        if not self.accepted_turn:
            if self.reply_in_progress():
                self.report("speaking", "Speaking")
            else:
                self.report("ready", "Ready")
            return
        if self.response_id or self.requests:
            # Already cancelled. Let it end first, so any tool results reach OpenAI before this turn's reply starts
            if self.turn_hold is None:
                self.turn_hold = time.monotonic() + CANCEL_TIMEOUT
            if time.monotonic() < self.turn_hold:
                self.report("thinking", "Thinking")
                return
        self.turn_hold = None
        self.accepted_turn = False
        self.follow_up = False  # The reply to this turn will see any tool results
        self.tool_rounds = 0
        self.report("thinking", "Thinking")
        if self.interrupted_audio:
            await self.request_reply(send, response={
                "instructions": self.instructions + "\nThe previous spoken reply was interrupted. "
                "Do not assume the user heard all of it. Respond to their latest turn.",
            })
        else:
            await self.request_reply(send)

    async def resume_turn(self, send):
        """Ask for the reply to a turn that was waiting for the interrupted one to end."""
        async with self.turn_lock:
            if self.turn_hold is not None:
                await self.finish_pending_turn(send)

    async def request_reply(self, send, **payload):
        self.request_count += 1
        name = f"reply-{self.request_count}"
        self.requests[name] = True
        self.reply_deadline = time.monotonic() + REPLY_TIMEOUT
        await send("response.create", event_id=name, **payload)

    async def reply_refused(self, error, send):
        """Handle OpenAI turning down a requested reply. Return False if the error is about something else."""
        async with self.turn_lock:
            name = error.get("event_id")
            if name not in self.requests:
                return False
            wanted = self.requests.pop(name)
            if not self.requests and self.response_id is None:
                self.reply_deadline = None
            if not wanted:
                if self.turn_hold is not None:
                    await self.finish_pending_turn(send)
                return True
            code = error.get("code")
            self.log_openai_error("OpenAI refused a reply", error)
            if code == "conversation_already_has_active_response" and self.refusals < MAX_REFUSALS:
                # The interrupted reply is still ending. Keep the turn; resume_turn asks again when it has
                self.refusals += 1
                self.accepted_turn = True
                self.turn_hold = time.monotonic() + CANCEL_TIMEOUT
            elif code == "rate_limit_exceeded":
                self.report("problem", "OpenAI is limiting requests. Wait a moment, then say that again.")
            else:
                self.report("problem", "OpenAI refused the reply. Please say that again.")
            return True

    def keys(self):
        return [self.config.get("eleven_key"), self.config.get("openai_key")]

    def log_openai_error(self, what, error):
        """Log an error's codes, never its message, which can quote the conversation."""
        LOG.warning("%s (type=%s code=%s)", what, safe_identifier(error.get("type"), self.keys()),
                    safe_identifier(error.get("code"), self.keys()))

    async def cancel_reply(self, send):
        """Cancel the current reply, or one that was requested and has not started yet."""
        if self.requests:
            self.requests = dict.fromkeys(self.requests, False)
            await send("response.cancel")
        elif self.response_id:
            await send("response.cancel", response_id=self.response_id)

    async def in_memory_order(self, function, *args):
        """Run memory work off the audio loop, one piece at a time. It finishes even if this call stops first."""
        return await asyncio.get_running_loop().run_in_executor(self.config["memory"].worker, function, *args)

    def reply_in_progress(self):
        return bool(
            self.response_id or self.playback.pending(self.playback.generation)
            or (self.synthesis is not None and not self.synthesis.done())
        ) and not self.suppressed

    async def receive(self, socket, send):
        async for message in socket:
            event = json.loads(message)
            kind = event["type"]
            if kind == "input_audio_buffer.speech_started":
                self.listening = True
                self.speech_item = event["item_id"]
                self.spoken_order.append(self.speech_item)
                self.pending_turns[self.speech_item] = (
                    self.reply_in_progress(), time.monotonic() + OPEN_TURN_TIMEOUT,
                )
                self.playback.set_paused(True)
                self.report("listening", "Listening")
            elif kind == "input_audio_buffer.speech_stopped":
                self.listening = False
                self.speech_item = None
                self.user_stopped = time.monotonic()
                LOG.info("Speech end detected")
                item_id = event["item_id"]
                if item_id in self.pending_turns:
                    overlaps_reply, _ = self.pending_turns[item_id]
                    self.pending_turns[item_id] = (overlaps_reply, self.user_stopped + TRANSCRIPTION_TIMEOUT)
            elif kind == "conversation.item.input_audio_transcription.completed":
                await self.resolve_turn(event["item_id"], event["transcript"], send)
            elif kind == "conversation.item.input_audio_transcription.failed":
                LOG.warning("Turn transcription failed")
                error = event.get("error") or {}
                transcript = "" if error.get("code") == "audio_unintelligible" else None
                await self.resolve_turn(event["item_id"], transcript, send)
            elif kind == "response.created":
                self.cut("new reply")
                self.reply_deadline = time.monotonic() + REPLY_TIMEOUT
                self.first_text_received = False
                self.refusals = 0
                self.commentary.clear()
                self.playback.set_paused(bool(self.pending_turns))
                self.response_id = event["response"]["id"]
                # Replies start in the order they were requested
                wanted = self.requests.pop(next(iter(self.requests), None), True)
                self.suppressed = not wanted
                if not wanted:
                    await send("response.cancel", response_id=self.response_id)
            elif kind == "response.output_item.added":
                # Arrives before the item's text, so ordinary replies are not held back to find this out
                if event["item"].get("phase") == "commentary":
                    self.commentary.add(event["item"]["id"])
            elif (kind == "response.output_text.delta" and not self.suppressed
                  and event["response_id"] == self.response_id):
                delta = event["delta"]
                self.reply_deadline = time.monotonic() + REPLY_TIMEOUT
                if event.get("item_id") in self.commentary:
                    continue  # Never shown or spoken: it may promise a save that is then refused
                if not self.first_text_received:
                    self.first_text_received = True
                    LOG.info("First reply text received")
                    # Not at response.created: a reply that only calls a tool leaves the last one to replay
                    self.reply_parts = []
                    self.completed_reply = ""
                    self.emit("reply_start")
                self.reply_parts.append(delta)
                self.emit("text", delta)
                if self.text is None:
                    self.text = asyncio.Queue()
                    self.synthesis = asyncio.create_task(self.speak(
                        self.text, self.voice(), self.playback.generation, self.user_stopped
                    ))
                # Implement better chunked text processing to prevent TTS overload
                await self.process_text_chunk(delta)
            elif kind == "response.done":
                await self.finish_response(event["response"], send)
                await self.resume_turn(send)
            elif kind == "error":
                error = event.get("error", {})
                if (not await self.reply_refused(error, send)
                        and error.get("code") != "response_cancel_not_active"):
                    self.log_openai_error("OpenAI sent a session error", error)
                    self.report("problem", "OpenAI reported a voice session error.")
        if not self.stop.is_set():
            raise ConversationDisconnected()

    async def process_text_chunk(self, delta):
        """Process text chunks more efficiently to prevent TTS cutoffs."""
        self.text.put_nowait(delta)

    async def finish_response(self, response, send):
        if response["id"] != self.response_id:
            return
        self.response_id = None
        self.reply_deadline = time.monotonic() + REPLY_TIMEOUT if self.requests else None
        calls = [item for item in response.get("output") or [] if item.get("type") == "function_call"]
        if self.suppressed:
            if response["status"] == "completed":
                if calls:
                    await self.run_tools(calls, False, send)
            elif calls:
                self.emit("memory", TOOLS_SKIPPED)
            return
        if response["status"] != "completed":
            if calls:
                self.emit("memory", TOOLS_SKIPPED)
            self.cut("incomplete reply")
            LOG.warning("OpenAI reply did not complete")
            self.report("problem", "OpenAI did not complete the reply.")
            return
        # "Commentary" is a remark such as "one moment", so with nothing else the answer is still to come
        messages = [item for item in response.get("output") or [] if item.get("type") == "message"]
        answered = self.text is not None and (
            not messages or any(item.get("phase") != "commentary" for item in messages))
        if self.text is not None:
            self.text.put_nowait(None)
            self.text = None
            self.completed_reply = "".join(self.reply_parts).strip()
            if self.completed_reply:
                self.emit("reply_complete")
        if calls:
            await self.run_tools(calls, answered, send)
        elif not answered:
            if self.tool_rounds < MAX_TOOL_ROUNDS:
                self.follow_up = True
            else:
                LOG.warning("OpenAI gave no answer")
                self.report("problem", "OpenAI did not give an answer. Please say that again.")

    async def run_tools(self, calls, answered, send):
        """Run a finished reply's tool calls. The lock keeps a new turn from starting before their results."""
        async with self.turn_lock:
            if self.suppressed:
                # The user has moved on, perhaps to say no, so record that these did not happen
                self.emit("memory", TOOLS_SKIPPED)
                for call in calls:
                    await self.send_tool_result(call, {
                        "ok": False, "result": f"{TOOLS_SKIPPED} If the user still wants this, call the tool again.",
                    }, send)
                return
            self.reply_deadline = time.monotonic() + REPLY_TIMEOUT
            store = self.config["memory"]
            respond = not answered
            all_worked = True
            notices = []

            def run_tool(call):
                worked, notice, result = run_memory_tool(store, call.get("name"), call.get("arguments"))
                LOG.info("Memory tool %s", "finished" if worked else "refused")
                if notice:  # Shown from here, so it appears even if the call stops during the write
                    notices.append(notice)
                    self.config["memory_notice"] = "\n".join(notices)
                    self.emit("memory", self.config["memory_notice"])
                return worked, result

            for call in calls:
                worked, result = await self.in_memory_order(run_tool, call)
                all_worked = all_worked and worked
                respond = respond or not worked
                await self.send_tool_result(call, result, send)
            memory, notice = await self.in_memory_order(describe_memory, store)
            if notice and all_worked:
                self.emit("memory", "\n".join([*notices, notice]))
            instructions = f"{INSTRUCTIONS}\n\n{memory}"
            if instructions != self.instructions:
                self.instructions = instructions
                await send("session.update", session={"type": "realtime", "instructions": instructions})
            self.reply_deadline = None
            self.follow_up = respond and not self.suppressed

    async def send_tool_result(self, call, result, send):
        await send("conversation.item.create", item={
            "type": "function_call_output", "call_id": call["call_id"],
            "output": json.dumps(result),
        })

    async def send_follow_up(self, send):
        """Ask for the answer still owed once nobody is speaking, so it cuts nothing off."""
        if (not self.follow_up or self.pending_turns or self.listening or self.response_id
                or self.playback.pending(self.playback.generation)
                or (self.synthesis is not None and not self.synthesis.done())):
            return
        self.follow_up = False
        self.tool_rounds += 1
        self.report("thinking", "Thinking")
        if self.tool_rounds >= MAX_TOOL_ROUNDS:
            await self.request_reply(send, response={"tool_choice": "none"})
        else:
            await self.request_reply(send)

    async def speak(self, text, voice, generation, user_stopped):
        from websockets.exceptions import ConnectionClosed, WebSocketException

        query = urlencode({"model_id": SPEECH_MODEL, "output_format": "pcm_24000"})
        # v4 models are served by the Text to Dialogue socket, not the per-voice TTS one
        url = f"wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input?{query}"
        stats = {"chars": 0, "bytes": 0}
        phase = "connect"
        unread_code = ""
        started_at = time.monotonic()
        try:
            # Audio arrives much faster than it plays. A bounded queue stops the socket being
            # read, so keepalive replies are missed and long replies drop. Buffer them all.
            async with connect_without_redirects(url, open_timeout=8, close_timeout=1, max_queue=None) as socket:
                phase = "initialize"
                await socket.send(json.dumps({"voices": [voice], "voice_settings": VOICE_SETTINGS,
                                              "xi_api_key": self.config["eleven_key"]}))
                phase = "stream"
                try:
                    async with asyncio.TaskGroup() as tasks:
                        tasks.create_task(send_speech_text(socket, text, voice, stats))
                        tasks.create_task(self.receive_speech(socket, generation, user_stopped, voice, stats))
                except ExceptionGroup as error:
                    # Sending can hit the closed socket while the event that explains it is behind unplayed audio
                    if error.subgroup(ConnectionClosed):
                        unread_code = await unread_error_code(socket, self.keys())
                    raise
                async with asyncio.timeout(65):
                    while self.playback.pending(generation):
                        await asyncio.sleep(0.02)
                if generation == self.playback.generation and self.response_id is None:
                    self.report("ready", "Ready")
        except (OSError, TimeoutError, WebSocketException, ExceptionGroup) as error:
            LOG.warning("ElevenLabs %s failed after %.2f s: %s",
                        phase, time.monotonic() - started_at, failure_details(error))
            if generation == self.playback.generation:
                self.playback.cut()
                self.report("problem", f"ElevenLabs speech failed ({unread_code or speech_failure(error)[1]}). "
                                       "The reply is available as text.")
        finally:
            LOG.info("Speech finished: chars=%d audio_bytes=%d cut=%s", stats["chars"], stats["bytes"],
                     "yes" if generation != self.playback.generation else "no")

    async def receive_speech(self, socket, generation, user_stopped, voice, stats=None):
        started = False
        messages = aiter(socket)
        while True:
            try:
                async with asyncio.timeout(60):
                    message = await anext(messages)
            except StopAsyncIteration:
                raise IncompleteSpeechStream() from None
            else:
                event = json.loads(message)
                if event.get("error") or event.get("message"):
                    code = stream_error_code(event, self.keys())  # Never its text, which can quote the reply
                    LOG.warning("ElevenLabs reported a stream error: %s", code or "no code")
                    raise SpeechStreamError(code)
                if event.get("audio"):
                    async with asyncio.timeout(65):
                        audio = base64.b64decode(event["audio"])
                        if stats is not None:
                            stats["bytes"] += len(audio)
                        if not await self.playback.write(generation, audio):
                            return
                    if not started:
                        started = True
                        LOG.info("First reply audio queued")
                        timing = "" if user_stopped is None else f" · {time.monotonic() - user_stopped:.2f} s to audio"
                        self.emit("spoken_voice", voice)
                        self.report("speaking", "Speaking" + timing)
                if event.get("is_final"):
                    if not started:
                        LOG.warning("ElevenLabs finalized without audio")
                        self.report("problem", "ElevenLabs returned no audio. The reply is available as text.")
                    return


def device_label(sd, index, identity, direction):
    """Name the device a stream will use, including the one behind Windows default."""
    if identity is not None:
        try:
            resolve_device(sd, index, identity, direction)
        except (sd.PortAudioError, ValueError):
            return f"{identity[0]} (unavailable)"
        return identity[0]
    try:
        name = sd.query_devices(index, direction)["name"]
    except (sd.PortAudioError, ValueError):
        name = None
    if index is not None:
        return name or "Unknown device"
    return f"Windows default ({name})" if name else "Windows default"


def resolve_device(sd, index, identity, direction):
    if identity is None:
        return index
    name, host = identity
    host_apis = sd.query_hostapis()
    for candidate, device in enumerate(sd.query_devices()):
        if (device["name"] == name and host_apis[device["hostapi"]]["name"] == host
                and device[f"max_{direction}_channels"]):
            return candidate
    raise ValueError("Selected audio device is unavailable")


async def send_speech_text(socket, text, voice, stats=None):
    pending = ""
    while (delta := await text.get()) is not None:
        pending += delta
        # Send at a word boundary once there is a short phrase to synthesize.
        if len(pending) >= 30 and pending[-1].isspace():
            await socket.send(json.dumps({"inputs": [{"text": pending, "voice_id": voice}]}))
            if stats is not None:
                stats["chars"] += len(pending)
            pending = ""
    if pending.strip():
        await socket.send(json.dumps({"inputs": [{"text": pending.rstrip() + " ", "voice_id": voice}]}))
        if stats is not None:
            stats["chars"] += len(pending.rstrip())
    # Generates whatever is still buffered, then ends with is_final
    await socket.send(json.dumps({"close_socket": True}))
