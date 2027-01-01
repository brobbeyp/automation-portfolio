"""Checks for long spoken turns. Run with python -B -m unittest test_long_turns.

Needs no websockets, tkinter or sounddevice: it drives VoiceSession directly with stand-ins.
"""

import asyncio
import base64
import contextlib
import json
import queue
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import audio
from voice import LONG_TRANSCRIPTION_TIMEOUT, OPEN_TURN_TIMEOUT, TRANSCRIPTION_TIMEOUT, VoiceSession


class FakeClock:
    """A monotonic clock the test moves by hand, so no test waits for seconds."""

    def __init__(self, now=1000.0):
        self.now = now

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def fake_audio():
    """A stand-in for the audio library: an always-ready stream and named devices."""
    class PortAudioError(Exception):
        pass

    def open_stream(device, **options):
        return SimpleNamespace(start=lambda: None, close=lambda: None, active=True)

    def query_devices(index, kind):
        return {"name": "Default mic" if index is None else f"Mic {index}"}

    return SimpleNamespace(RawInputStream=open_stream, PortAudioError=PortAudioError, query_devices=query_devices)


def event_socket(*events):
    """A socket that yields these events, then ends."""
    async def messages():
        for event in events:
            yield json.dumps(event)

    return messages()


def fake_websockets():
    """Stub websockets.exceptions so VoiceSession.speak can run without the websockets package."""
    class WebSocketException(Exception):
        pass

    class ConnectionClosed(WebSocketException):
        pass

    class InvalidHandshake(WebSocketException):
        pass

    exceptions = SimpleNamespace(
        ConnectionClosed=ConnectionClosed,
        WebSocketException=WebSocketException,
        InvalidHandshake=InvalidHandshake,
    )
    return {"websockets": SimpleNamespace(exceptions=exceptions), "websockets.exceptions": exceptions}


def speech_socket(*events):
    """A stand-in ElevenLabs socket that accepts sends and yields the given events."""
    class Socket:
        def __init__(self):
            self.send = AsyncMock()

        def __aiter__(self):
            return event_socket(*events)

    return Socket()


@contextlib.asynccontextmanager
async def fake_connect(socket):
    yield socket


class LongTurnTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = queue.SimpleQueue()
        self.commands = queue.SimpleQueue()
        self.stop = threading.Event()
        self.session = VoiceSession({"input": None}, self.events, self.stop, self.commands, lambda: "test")

    def drain(self):
        shown = []
        while not self.events.empty():
            shown.append(self.events.get_nowait())
        return shown

    async def receive(self, *events, send=None):
        """Feed events to the session. The socket ending is not a lost connection here."""
        self.stop.set()
        await self.session.receive(event_socket(*events), AsyncMock() if send is None else send)
        self.stop.clear()

    async def run_controls(self, send, seconds=0.1):
        task = asyncio.create_task(self.session.controls(send, fake_audio(), None))
        try:
            await asyncio.sleep(seconds)
        finally:
            self.stop.set()
            await task

    def sent_kinds(self, send):
        return [call.args[0] for call in send.await_args_list]

    async def test_turn_open_over_thirty_seconds_is_left_alone(self):
        """A turn that has not reached the limit is not committed, cleared or forgotten."""
        clock = FakeClock()
        with patch("voice.time", clock):
            await self.receive({"type": "input_audio_buffer.speech_started", "item_id": "long"})
            deadline = self.session.pending_turns["long"][1]
            self.assertGreater(deadline - clock.monotonic(), 30)  # The old limit would already have passed
            clock.advance(50)
            self.session.microphone.capture(b"\x00\x00")  # The microphone is still hearing the user
            send = AsyncMock()
            await self.run_controls(send)
        send.assert_not_awaited()
        self.assertEqual(self.session.speech_item, "long")
        self.assertTrue(self.session.listening)
        self.assertEqual(self.session.pending_turns["long"], (False, deadline))

    async def test_turn_at_its_limit_is_committed_and_answered(self):
        """At the limit the speech is committed, kept pending, and answered when its words arrive."""
        clock = FakeClock()
        send = AsyncMock()
        with patch("voice.time", clock):
            await self.receive({"type": "input_audio_buffer.speech_started", "item_id": "long"})
            clock.advance(OPEN_TURN_TIMEOUT)
            self.session.microphone.capture(b"\x00\x00")
            task = asyncio.create_task(self.session.controls(send, fake_audio(), None))
            try:
                async with asyncio.timeout(1):
                    while not send.await_count:
                        await asyncio.sleep(0.01)
                send.assert_awaited_once_with("input_audio_buffer.commit")
                self.assertEqual(self.sent_kinds(send), ["input_audio_buffer.commit"])
                self.assertIsNone(self.session.speech_item)
                self.assertFalse(self.session.listening)
                self.assertEqual(self.session.committed_item, "long")
                self.assertEqual(self.session.pending_turns["long"],
                                 (False, clock.monotonic() + LONG_TRANSCRIPTION_TIMEOUT))
                self.assertIsNotNone(self.session.user_stopped)
            finally:
                self.stop.set()
                await task
            await self.receive({"type": "conversation.item.input_audio_transcription.completed",
                                "item_id": "long", "transcript": "Hello there"}, send=send)
        self.assertEqual(self.sent_kinds(send), ["input_audio_buffer.commit", "response.create"])
        shown = self.drain()
        self.assertIn(("said", "Hello there"), shown)
        self.assertIn(("status", "Thinking"), shown)

    async def test_committed_turn_as_noise_is_deleted_and_playback_resumes(self):
        """Noise is still deleted, and a paused reply resumes from the exact place it stopped."""
        clock = FakeClock()
        send = AsyncMock()
        self.session.playback.buffer.extend(b"abcd")
        with patch("voice.time", clock):
            await self.receive({"type": "input_audio_buffer.speech_started", "item_id": "long"})
            clock.advance(OPEN_TURN_TIMEOUT)
            self.session.microphone.capture(b"\x00\x00")
            task = asyncio.create_task(self.session.controls(send, fake_audio(), None))
            try:
                async with asyncio.timeout(1):
                    while not send.await_count:
                        await asyncio.sleep(0.01)
                send.assert_awaited_once_with("input_audio_buffer.commit")
                self.assertTrue(self.session.playback.paused)  # The turn waits for its transcript
            finally:
                self.stop.set()
                await task
            await self.receive({"type": "conversation.item.input_audio_transcription.completed",
                                "item_id": "long", "transcript": "[noise]"}, send=send)
        self.assertEqual(self.sent_kinds(send), ["input_audio_buffer.commit", "conversation.item.delete"])
        self.assertNotIn("long", self.session.pending_turns)
        self.assertFalse(self.session.playback.paused)
        self.assertEqual(self.session.playback.read(4), b"abcd")
        self.assertNotIn(("said", "[noise]"), self.drain())

    async def test_committed_event_moves_only_the_committed_turn(self):
        """A commit this app sent can rename its turn; an ordinary turn's commit changes nothing."""
        session = self.session
        session.committed_item = "old"
        session.pending_turns = {"earlier": (False, None), "old": (True, 1234.5)}
        session.spoken_order = ["earlier", "old"]
        await self.receive({"type": "input_audio_buffer.committed", "item_id": "new"})
        self.assertEqual(session.pending_turns, {"earlier": (False, None), "new": (True, 1234.5)})
        self.assertEqual(session.spoken_order, ["earlier", "new"])
        self.assertIsNone(session.committed_item)
        # Waiting stops after the first event, so a later ordinary commit moves nothing
        await self.receive({"type": "input_audio_buffer.committed", "item_id": "again"})
        self.assertEqual(session.pending_turns, {"earlier": (False, None), "new": (True, 1234.5)})
        self.assertEqual(session.spoken_order, ["earlier", "new"])
        # A reset also stops the waiting, and drops the turn it was for
        session.committed_item = "old"
        session.speech_item = "old"
        session.pending_turns = {"old": (True, 1234.5)}
        session.spoken_order = ["old"]
        session.reset_microphone_turn()
        self.assertIsNone(session.committed_item)
        self.assertEqual(session.pending_turns, {})
        await self.receive({"type": "input_audio_buffer.committed", "item_id": "new"})
        self.assertEqual(session.pending_turns, {})
        self.assertEqual(session.spoken_order, ["old"])  # The ignored event moved nothing

    async def test_empty_commit_shows_no_problem_but_other_errors_do(self):
        """An empty buffer stops waiting without showing a problem, and the turn ends by its deadline."""
        clock = FakeClock()
        self.session.committed_item = "empty"
        self.session.pending_turns["empty"] = (False, clock.monotonic() + LONG_TRANSCRIPTION_TIMEOUT)
        self.session.spoken_order = ["empty"]
        with patch("voice.time", clock):
            await self.receive({"type": "error", "error": {"code": "input_audio_buffer_commit_empty"}})
            self.assertEqual(self.drain(), [])
            self.assertIsNone(self.session.committed_item)
            self.assertIn("empty", self.session.pending_turns)
            clock.advance(LONG_TRANSCRIPTION_TIMEOUT)
            self.session.microphone.capture(b"\x00\x00")
            send = AsyncMock()
            task = asyncio.create_task(self.session.controls(send, fake_audio(), None))
            try:
                async with asyncio.timeout(1):
                    while "empty" in self.session.pending_turns:
                        await asyncio.sleep(0.01)
            finally:
                self.stop.set()
                await task
            self.stop.clear()
        self.assertNotIn("empty", self.session.pending_turns)
        self.assertEqual(self.sent_kinds(send), ["response.create"])
        self.drain()
        self.stop.set()
        await self.session.receive(event_socket({"type": "error", "error": {"code": "server_error"}}), AsyncMock())
        shown = [value for name, value in self.drain() if name == "status"]
        self.assertEqual(shown, ["OpenAI reported a voice session error."])

    async def test_long_turn_waits_longer_for_its_transcript(self):
        """A turn over 30 seconds gets the long transcript deadline; a shorter one the short one."""
        for lasted, expected in ((31, LONG_TRANSCRIPTION_TIMEOUT), (1, TRANSCRIPTION_TIMEOUT)):
            with self.subTest(lasted=lasted):
                clock = FakeClock()
                session = VoiceSession({"input": None}, queue.SimpleQueue(), threading.Event(),
                                       queue.SimpleQueue(), lambda: "test")
                with patch("voice.time", clock):
                    session.stop.set()
                    await session.receive(
                        event_socket({"type": "input_audio_buffer.speech_started", "item_id": "turn"}), AsyncMock(),
                    )
                    clock.advance(lasted)
                    session.stop.set()
                    await session.receive(
                        event_socket({"type": "input_audio_buffer.speech_stopped", "item_id": "turn"}), AsyncMock(),
                    )
                _, deadline = session.pending_turns["turn"]
                self.assertEqual(deadline, session.user_stopped + expected)

    async def test_paused_playback_outlasts_the_playback_limits(self):
        """A pause can last five minutes, so paused time does not count toward the 65-second limits."""
        session = self.session
        clock = FakeClock()
        audio_event = {"audio": base64.b64encode(b"\x00\x00").decode()}
        session.playback.buffer.extend(bytes(audio.RATE * 2))  # Full: nothing more fits
        session.playback.set_paused(True)
        with patch("audio.time", clock), patch("speech.time", clock), patch("asyncio.sleep", new=clock_sleep(clock)):
            receiving = asyncio.create_task(session.speech.receive_speech(
                event_socket(audio_event, {"is_final": True}), session.playback.generation, None, "voice-id",
            ))
            await asyncio.sleep(0)  # receive_speech waits in playback.write for room in the full buffer
            clock.advance(300)  # Five minutes of pause
            await asyncio.sleep(0)
            self.assertFalse(receiving.done())
            session.playback.set_paused(False)
            session.playback.read(audio.RATE * 2)  # The speakers drain, making room
            await asyncio.wait_for(receiving, 5)
        # speak's drain wait also ignores paused time
        session.playback.buffer.clear()
        session.config["eleven_key"] = "test-key"
        self.drain()
        text = asyncio.Queue()
        text.put_nowait("Hello")
        text.put_nowait(None)
        reply_audio = {"audio": base64.b64encode(b"abcd").decode()}
        session.playback.set_paused(True)
        connect = MagicMock(return_value=fake_connect(speech_socket(reply_audio, {"is_final": True})))
        with (patch.dict("sys.modules", fake_websockets()),
              patch("speech.connect_without_redirects", connect),
              patch("audio.time", clock), patch("speech.time", clock), patch("asyncio.sleep", new=clock_sleep(clock))):
            speaking = asyncio.create_task(session.speak(text, "voice-id", session.playback.generation, None))
            while not session.playback.pending(session.playback.generation):
                await asyncio.sleep(0)
            for _ in range(5):
                await asyncio.sleep(0)  # Let TaskGroup finish and speak enter wait_unpaused
            clock.advance(300)  # Five more minutes of pause
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertFalse(speaking.done())  # Paused time did not count toward the limit
            session.playback.set_paused(False)
            session.playback.read(4)  # The speakers drain, so nothing is pending any more
            await asyncio.wait_for(speaking, 5)
        connect.assert_called_once()
        shown = self.drain()
        self.assertIn(("phase", "ready"), shown)
        self.assertNotIn("problem", [value for name, value in shown if name == "phase"])

    async def test_stuck_playback_still_times_out(self):
        """Playback stuck for 65 seconds while not paused still fails, as it does now."""
        session = self.session
        clock = FakeClock()
        audio_event = {"audio": base64.b64encode(b"\x00\x00").decode()}
        session.playback.buffer.extend(bytes(audio.RATE * 2))
        start = clock.monotonic()
        with patch("audio.time", clock), patch("speech.time", clock), patch("asyncio.sleep", new=clock_sleep(clock)):
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(session.speech.receive_speech(
                    event_socket(audio_event, {"is_final": True}), session.playback.generation, None, "voice-id",
                ), 5)
        self.assertTrue(65 <= clock.monotonic() - start < 70)
        session.playback.buffer.clear()
        session.config["eleven_key"] = "test-key"
        self.drain()
        text = asyncio.Queue()
        text.put_nowait("Hello")
        text.put_nowait(None)
        reply_audio = {"audio": base64.b64encode(b"abcd").decode()}
        connect = MagicMock(return_value=fake_connect(speech_socket(reply_audio, {"is_final": True})))
        with (patch.dict("sys.modules", fake_websockets()),
              patch("speech.connect_without_redirects", connect),
              patch("audio.time", clock), patch("speech.time", clock), patch("asyncio.sleep", new=clock_sleep(clock))):
            await asyncio.wait_for(session.speak(text, "voice-id", session.playback.generation, None), 5)
        connect.assert_called_once()
        shown = self.drain()
        self.assertIn(("phase", "problem"), shown)
        self.assertIn(("status", "ElevenLabs speech failed (timed out). The reply is available as text."), shown)


def clock_sleep(clock):
    """An asyncio.sleep that moves the fake clock, so a limit runs out without real waiting."""
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        clock.advance(seconds)
        await real_sleep(0)

    return sleep


if __name__ == "__main__":
    unittest.main()
