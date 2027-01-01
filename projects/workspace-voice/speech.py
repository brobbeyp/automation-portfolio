"""The ElevenLabs speech side: voice lists, previews, and the streaming reply voice."""

import asyncio
import base64
import contextlib
import http.client
import ipaddress
import json
import re
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode, urlsplit

from diagnostics import LOG, failure_details, redact
from net import AnswerTooLarge, bounded_read, connect_without_redirects, open_without_redirects, saved_keys


SPEECH_MODEL = "eleven_v4_turbo"
VOICES_URL = "https://api.elevenlabs.io/v2/voices"
VOICE_URL = "https://api.elevenlabs.io/v1/voices"  # Followed by a voice ID, for its free sample
VOICE_PAGE_LIMIT = 5_000_000  # Bytes
VOICE_PAGES = 50  # Of 100 voices each
ERROR_BODY_LIMIT = 65536  # Bytes
PREVIEW_TIMEOUT = 10  # Seconds for each of the two preview requests
VOICE_DETAILS_LIMIT = 1_000_000  # Bytes
SAMPLE_LIMIT = 5_000_000  # Bytes
# Higher similarity stays closer to the voice; higher stability is more even and calm
VOICE_SETTINGS = {"stability": 0.7, "similarity": 0.9}


class SpeechStreamError(RuntimeError):
    """ElevenLabs rejected the stream. The message is a code that is safe to display, or empty."""


class IncompleteSpeechStream(RuntimeError):
    """The socket ended before ElevenLabs marked the response complete."""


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


class Speech:
    """Streams one reply's words to ElevenLabs and queues the audio for playback."""

    def __init__(self, config, playback, emit, report, replying):
        self.config = config
        self.playback = playback
        self.emit = emit
        self.report = report
        self.replying = replying

    async def wait_unpaused(self, predicate, limit):
        """Wait while predicate() holds, counting only time when playback is not paused, up to limit seconds."""
        elapsed = 0.0
        last = time.monotonic()
        while predicate():
            await asyncio.sleep(0.02)
            now = time.monotonic()
            if not self.playback.paused:
                elapsed += now - last
            last = now
            if elapsed >= limit:
                raise TimeoutError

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
                        unread_code = await unread_error_code(socket, saved_keys(self.config))
                    raise
                await self.wait_unpaused(lambda: self.playback.pending(generation), 65)
                if generation == self.playback.generation and not self.replying():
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
                    code = stream_error_code(event, saved_keys(self.config))  # Never its text, which can quote the reply
                    LOG.warning("ElevenLabs reported a stream error: %s", code or "no code")
                    raise SpeechStreamError(code)
                if event.get("audio"):
                    audio = base64.b64decode(event["audio"])
                    if stats is not None:
                        stats["bytes"] += len(audio)
                    if not await self.playback.write(generation, audio, 65):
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
