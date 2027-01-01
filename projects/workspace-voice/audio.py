"""The app's audio: the PCM format, device naming, the playback buffer, the speakers' monitor and the microphone."""

import asyncio
import contextlib
import threading
import time

from diagnostics import LOG, failure_details


RATE = 24000
BLOCK = 480  # 20 ms, mono signed 16-bit PCM
MIC_RETRY_SECONDS = 2.0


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


class EnhancedAudioBuffer:
    """Enhanced audio buffer with better streaming and interruption handling."""

    def __init__(self):
        self.buffer = bytearray()
        self.generation = 0
        self.paused = False
        self.lock = threading.Lock()

    def cut(self):
        """Clear current buffer and start fresh."""
        with self.lock:
            self.generation += 1
            self.buffer.clear()
            self.paused = False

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

    async def write(self, generation, data, limit=None):
        """Write audio data to buffer with better handling. With a limit, wait for room at most that
        many seconds of unpaused time, since a pause can last minutes. Raise TimeoutError when it runs out."""
        view = memoryview(data)
        elapsed = 0.0
        last = time.monotonic()
        while view:
            with self.lock:
                if generation != self.generation:
                    return False
                size = min(len(view), max(0, RATE * 2 - len(self.buffer)))
                self.buffer.extend(view[:size])
                view = view[size:]
            # Outside the lock: if there's still data to write, wait and retry
            if view:
                if limit is not None:
                    now = time.monotonic()
                    if not self.paused:
                        elapsed += now - last
                    last = now
                    if elapsed >= limit:
                        raise TimeoutError
                await asyncio.sleep(0.01)
        return True


class Speakers:
    """Watches the output device and keeps the window told whether it is working."""

    def __init__(self, config, stop, emit):
        self.config = config
        self.stop = stop
        self.emit = emit

    async def monitor(self, sd, callback):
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


class Microphone:
    """The microphone: opens it, queues what it hears, and notices when it stops working."""

    def __init__(self, config, stop, emit):
        self.config = config
        self.stop = stop
        self.emit = emit
        self.queue = asyncio.Queue(maxsize=25)
        self.stream = None
        self.lost = threading.Event()
        self.receiving = False
        self.last_capture = 0.0
        self.last_meter = 0.0
        self.retry_at = 0.0

    def capture(self, data):
        if self.stop.is_set():
            return
        now = time.monotonic()
        self.last_capture = now
        if not self.receiving:
            self.receiving = True
            self.emit("microphone", True)
            LOG.info("First microphone frames received")
        if now - self.last_meter >= 0.1:
            self.last_meter = now
            peak = max((abs(x) for x in memoryview(data).cast("h")), default=0)
            self.emit("meter", peak / 32768)
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(data)

    def open(self, sd, callback):
        lost = self.lost = threading.Event()
        device = self.config["input"]
        identity = self.config.get("input_identity")
        self.emit("device", ("input", device_label(sd, device, identity, "input")))
        try:
            self.stream = sd.RawInputStream(
                device=resolve_device(sd, device, identity, "input"), samplerate=RATE, channels=1, dtype="int16",
                blocksize=BLOCK, callback=callback, finished_callback=lost.set,
            )
            self.stream.start()
            self.last_capture = time.monotonic()
        except (sd.PortAudioError, ValueError) as error:
            self.close(sd)
            self.retry_at = time.monotonic() + MIC_RETRY_SECONDS
            LOG.warning("Microphone open failed: %s", failure_details(error))
        else:
            LOG.info("Microphone stream opened")
            self.emit("microphone", None)
        if self.stream is None:
            self.emit("microphone", False)

    def close(self, sd):
        self.receiving = False
        if self.stream is not None:
            with contextlib.suppress(sd.PortAudioError):
                self.stream.close()
            self.stream = None

    def clear(self):
        while not self.queue.empty():
            self.queue.get_nowait()

    def failure(self, sd):
        try:
            active = self.stream is not None and self.stream.active
        except sd.PortAudioError:
            active = False
        if self.stream is not None and (
            self.lost.is_set() or not active or time.monotonic() - self.last_capture > 2
        ):
            return "stream stopped" if self.lost.is_set() or not active else "capture stalled"
        return None

    def drop(self, sd, reason):
        self.emit("microphone", False)
        LOG.warning("Microphone disconnected: %s", reason)
        self.close(sd)
        self.retry_at = time.monotonic() + MIC_RETRY_SECONDS

    def due(self):
        return self.stream is None and time.monotonic() >= self.retry_at
