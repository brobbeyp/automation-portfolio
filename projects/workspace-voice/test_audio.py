"""Checks for Microphone and microphone queue clearing. Run with python -B -m unittest test_audio.

Needs no websockets, tkinter or sounddevice: it drives Microphone and VoiceSession.controls
directly with stand-ins.
"""

import asyncio
import queue
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from audio import Microphone
from voice import VoiceSession


class FakeClock:
    """A monotonic clock the test moves by hand, so no test waits for seconds."""

    def __init__(self, now=1000.0):
        self.now = now

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeStream:
    """A stand-in RawInputStream that records finished_callback and lets a test control active."""

    def __init__(self, active=True):
        self.finished_callback = None
        self._active = active
        self.active_error = None
        self.closed = False

    @property
    def active(self):
        if self.active_error is not None:
            raise self.active_error
        return self._active

    @active.setter
    def active(self, value):
        self._active = value

    def start(self):
        pass

    def close(self):
        self.closed = True


def fake_audio(streams=None):
    """A stand-in for sounddevice whose RawInputStream records each stream's finished_callback."""
    class PortAudioError(Exception):
        pass

    opened = []
    queued = iter(streams) if streams is not None else None

    def open_stream(device, **options):
        stream = next(queued, None) if queued is not None else None
        if stream is None:
            stream = FakeStream()
        stream.finished_callback = options.get("finished_callback")
        opened.append(stream)
        return stream

    def query_devices(index, kind):
        return {"name": "Default mic" if index is None else f"Mic {index}"}

    return SimpleNamespace(
        RawInputStream=open_stream,
        PortAudioError=PortAudioError,
        query_devices=query_devices,
        opened=opened,
    )


class MicrophoneTests(unittest.TestCase):
    def test_late_finished_callback_from_closed_stream_does_not_stop_new_stream(self):
        clock = FakeClock()
        sd = fake_audio()
        mic = Microphone({"input": None}, threading.Event(), lambda name, value=None: None)
        with patch("audio.time", clock):
            mic.open(sd, lambda *args: None)
            mic.close(sd)
            mic.open(sd, lambda *args: None)
            first, second = sd.opened
            first.finished_callback()
            self.assertIsNone(mic.failure(sd))
            second.finished_callback()
            self.assertEqual(mic.failure(sd), "stream stopped")

    def test_failure_reports_stall_stop_precedence_and_portaudio_error(self):
        clock = FakeClock()
        sd = fake_audio()
        mic = Microphone({"input": None}, threading.Event(), lambda name, value=None: None)
        with patch("audio.time", clock):
            mic.open(sd, lambda *args: None)
            clock.advance(2.0)
            self.assertIsNone(mic.failure(sd))
            clock.advance(0.01)
            self.assertEqual(mic.failure(sd), "capture stalled")
            mic.capture(b"\x00\x00")
            self.assertIsNone(mic.failure(sd))
            clock.advance(2.01)
            self.assertEqual(mic.failure(sd), "capture stalled")
            sd.opened[0].finished_callback()
            self.assertEqual(mic.failure(sd), "stream stopped")

            mic.close(sd)
            mic.open(sd, lambda *args: None)
            sd.opened[1].active_error = sd.PortAudioError("device lost")
            self.assertEqual(mic.failure(sd), "stream stopped")


class ControlsQueueTests(unittest.IsolatedAsyncioTestCase):
    async def check_queue_cleared_before_buffer_clear(self, sd, command=None):
        events = queue.SimpleQueue()
        commands = queue.SimpleQueue()
        stop = threading.Event()
        session = VoiceSession({"input": None}, events, stop, commands, lambda: "test")
        session.microphone.queue.put_nowait(b"\x01\x02")
        if command is not None:
            commands.put(command)

        cleared_before_send = []

        async def send(kind, **payload):
            if kind == "input_audio_buffer.clear":
                cleared_before_send.append(session.microphone.queue.empty())
                stop.set()

        await asyncio.wait_for(session.controls(send, sd, lambda *args: None), 1)
        self.assertEqual(cleared_before_send, [True])
        return session

    async def test_switching_microphone_drops_leftover_audio_before_clearing_buffer(self):
        session = await self.check_queue_cleared_before_buffer_clear(fake_audio(), command=("microphone", 4))
        self.assertEqual(session.config["input"], 4)

    async def test_stopped_microphone_drops_leftover_audio_before_clearing_buffer(self):
        await self.check_queue_cleared_before_buffer_clear(fake_audio([FakeStream(active=False)]))


if __name__ == "__main__":
    unittest.main()
