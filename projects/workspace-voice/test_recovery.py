"""Offline recovery checks. Run with python -B -m unittest test_recovery."""

import asyncio
import base64
import contextlib
import gc
import io
import json
import os
from pathlib import Path
import queue
import tempfile
import threading
import tkinter as tk
import unittest
import urllib.error
from urllib.parse import parse_qs, urlsplit
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import settings
import speech
from audio import RATE, device_label, resolve_device
from classic import App
from engine import Engine, label_voices
from memory import MEMORY_TOOLS, MemoryStore
from speech import SPEECH_MODEL, SpeechStreamError, VoiceListError, list_voices
from voice import INSTRUCTIONS, ConversationDisconnected, VoiceSession, conversation_model
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.events = queue.SimpleQueue()
        self.commands = queue.SimpleQueue()
        self.stop = threading.Event()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = MemoryStore(Path(folder.name) / "memories.md")
        self.session = VoiceSession(
            {"input": None, "memory": self.store}, self.events, self.stop, self.commands, lambda: "test",
        )

    async def test_failed_speech_leaves_completed_text_available_to_replay(self):
        self.session.response_id = "reply"
        self.session.reply_parts = ["Complete ", "reply."]
        self.session.text = asyncio.Queue()
        self.session.playback.cut()
        await self.session.finish_response({"id": "reply", "status": "completed"}, AsyncMock())
        self.assertEqual(self.events.get_nowait(), ("reply_complete", None))

        async def speak(text, voice, generation, user_stopped):
            self.assertEqual(await text.get(), "Complete reply.")
            self.assertIsNone(await text.get())
            self.stop.set()

        self.session.speak = AsyncMock(side_effect=speak)
        self.commands.put(("replay", None))
        await asyncio.wait_for(self.session.controls(AsyncMock(), fake_audio(), None), 1)
        self.session.speak.assert_awaited_once()

    async def test_open_input_failure_allows_new_microphone_on_same_connection(self):
        send = AsyncMock()
        self.commands.put(("microphone", 4))
        task = asyncio.create_task(self.session.controls(send, fake_audio(fail_default=True), None))
        try:
            await asyncio.sleep(0.05)
            self.assertEqual([self.events.get_nowait() for _ in range(4)], [
                ("device", ("input", "Windows default (Default mic)")), ("microphone", False),
                ("device", ("input", "Mic 4")), ("microphone", None),
            ])
            self.assertEqual(self.session.config["input"], 4)
            send.assert_awaited_once_with("input_audio_buffer.clear")
        finally:
            self.stop.set()
            await task

    async def test_stopped_input_reopens_automatically(self):
        adapter = fake_audio()
        first = adapter.RawInputStream(None)
        first.active = False
        recovered = adapter.RawInputStream(None)
        with patch.object(adapter, "RawInputStream", side_effect=[first, recovered]) as open_stream:
            with patch("audio.MIC_RETRY_SECONDS", 0):
                task = asyncio.create_task(self.session.controls(AsyncMock(), adapter, None))
                try:
                    await asyncio.sleep(0.05)
                    self.assertEqual([self.events.get_nowait() for _ in range(5)], [
                        ("device", ("input", "Windows default (Default mic)")), ("microphone", None),
                        ("microphone", False),
                        ("device", ("input", "Windows default (Default mic)")), ("microphone", None),
                    ])
                    self.assertEqual(open_stream.call_count, 2)
                    self.session.microphone.capture(b"\x00\x00")
                    self.assertEqual(self.events.get_nowait(), ("microphone", True))
                finally:
                    self.stop.set()
                    await task

    async def test_closed_conversation_is_classified_as_disconnected(self):
        async def socket():
            yield json.dumps({"type": "ignored"})

        with self.assertRaises(ConversationDisconnected):
            await self.session.receive(socket(), AsyncMock())

    async def test_false_interruption_resumes_exact_buffer(self):
        self.session.playback.buffer.extend(b"abcd")
        self.session.playback.set_paused(True)
        self.session.pending_turns["noise"] = (True, None)
        self.assertEqual(self.session.playback.read(4), bytes(4))
        send = AsyncMock()
        await self.session.resolve_turn("noise", "[cough]", send)
        send.assert_awaited_once_with("conversation.item.delete", item_id="noise")
        self.assertEqual(self.session.playback.read(4), b"abcd")

    async def test_short_correction_discards_audio_and_requests_new_reply(self):
        self.session.response_id = "old"
        self.session.playback.buffer.extend(b"abcd")
        self.session.playback.set_paused(True)
        self.session.pending_turns["correction"] = (True, None)
        send = AsyncMock()
        await self.session.resolve_turn("correction", "Wait.", send)
        await self.session.finish_response({"id": "old", "status": "cancelled"}, send)
        await self.session.resume_turn(send)
        self.assertEqual(self.session.playback.read(4), bytes(4))
        self.assertEqual([call.args[0] for call in send.await_args_list], [
            "response.cancel", "response.create",
        ])
        self.assertIn("Do not assume", send.await_args.kwargs["response"]["instructions"])

    async def test_transcription_timeout_falls_back_to_audio(self):
        self.session.pending_turns["speech"] = (False, None)
        send = AsyncMock()
        await self.session.resolve_turn("speech", None, send)
        send.assert_awaited_once_with("response.create", event_id="reply-1")

    async def test_missing_speech_stop_releases_paused_playback(self):
        self.session.speech_item = "unfinished"
        self.session.listening = True
        self.session.pending_turns["unfinished"] = (True, 0)
        self.session.playback.buffer.extend(b"abcd")
        self.session.playback.set_paused(True)
        send = AsyncMock()
        task = asyncio.create_task(self.session.controls(send, fake_audio(), None))
        try:
            async with asyncio.timeout(1):
                while not send.await_count:
                    await asyncio.sleep(0.01)
            # The turn reached its limit and was committed, not deleted; it waits for its transcript
            send.assert_awaited_once_with("input_audio_buffer.commit")
            self.assertFalse(self.session.listening)
            self.assertIn("unfinished", self.session.pending_turns)
            self.assertTrue(self.session.playback.paused)
            # Once the committed turn resolves as noise, playback resumes from where it stopped
            await self.session.resolve_turn("unfinished", "[noise]", send)
            self.assertEqual([call.args[0] for call in send.await_args_list],
                             ["input_audio_buffer.commit", "conversation.item.delete"])
            self.assertFalse(self.session.playback.paused)
            self.assertEqual(self.session.playback.read(4), b"abcd")
        finally:
            self.stop.set()
            await task

    async def test_speaker_reopens_and_waits_for_render_callback(self):
        stopped = SimpleNamespace(start=lambda: None, close=lambda: None, active=False)
        self.session.config["output"] = None

        def reopen(**options):
            return SimpleNamespace(
                start=lambda: options["callback"](bytearray(2), 1, None, None),
                close=lambda: None,
                active=True,
            )

        adapter = fake_audio()
        initial_streams = iter([stopped])

        def output(**options):
            return next(initial_streams, None) or reopen(**options)

        adapter.RawOutputStream = output
        with patch("audio.MIC_RETRY_SECONDS", 0):
            task = asyncio.create_task(self.session.speakers.monitor(adapter, lambda *args: None))
            try:
                async with asyncio.timeout(1):
                    while self.events.qsize() < 4:
                        await asyncio.sleep(0.01)
                device = ("device", ("output", "Windows default (Default mic)"))
                self.assertEqual([self.events.get_nowait() for _ in range(4)], [
                    device, ("speaker", False), device, ("speaker", True),
                ])
            finally:
                self.stop.set()
                await task

    async def test_call_starts_receives_turn_and_releases_devices_on_stop(self):
        opened = []
        closed = []
        sent = []
        payloads = []
        self.store.path.write_text("- 2026-01-02: Sam plays the cello.\n", encoding="utf-8")
        self.session.config.update(output=None, model="test", openai_key="fake")

        def stream(name, callback, **options):
            opened.append(name)

            def start():
                if name == "input":
                    callback(b"\0\0", 1, None, None)
                else:
                    callback(bytearray(2), 1, None, None)

            return SimpleNamespace(start=start, close=lambda: closed.append(name), active=True)

        async def provider_events():
            yield json.dumps({"type": "input_audio_buffer.speech_started", "item_id": "turn"})
            yield json.dumps({"type": "input_audio_buffer.speech_stopped", "item_id": "turn"})
            yield json.dumps({"type": "conversation.item.input_audio_transcription.completed",
                              "item_id": "turn", "transcript": "Hello"})
            await asyncio.Future()

        class Connection:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            def __aiter__(self):
                return provider_events()

            async def recv(self):
                return '{"type":"session.updated"}'

            async def send(self, payload):
                sent.append(json.loads(payload)["type"])
                payloads.append(json.loads(payload))

        with (
            patch("sounddevice.RawInputStream", side_effect=lambda **options: stream("input", **options)),
            patch("sounddevice.RawOutputStream", side_effect=lambda **options: stream("output", **options)),
            patch("websockets.asyncio.client.connect", return_value=Connection()),
        ):
            task = asyncio.create_task(self.session.run())
            try:
                async with asyncio.timeout(1):
                    while "input_audio_buffer.append" not in sent or len(opened) < 2:
                        await asyncio.sleep(0.01)
                self.assertIn("session.update", sent)
                self.assertIn("response.create", sent)
                session = next(item["session"] for item in payloads if item["type"] == "session.update")
                self.assertEqual(session["tools"], MEMORY_TOOLS)
                self.assertTrue(session["instructions"].startswith(INSTRUCTIONS))
                self.assertIn("2026-01-02: Sam plays the cello.", session["instructions"])
            finally:
                self.stop.set()
                await asyncio.wait_for(task, 1)
        self.assertCountEqual(closed, ["input", "output"])


@contextlib.asynccontextmanager
async def redirecting_server():
    """A local server that redirects to a second one. Yields its port and the connections the second one got."""
    reached = []

    async def target(reader, writer):
        reached.append(writer.get_extra_info("peername"))
        writer.close()

    async with await asyncio.start_server(target, "127.0.0.1", 0) as elsewhere:
        def redirect(connection, request):
            response = connection.respond(302, "")
            response.headers["Location"] = f"ws://127.0.0.1:{elsewhere.sockets[0].getsockname()[1]}"
            return response

        async with serve(None, "127.0.0.1", 0, process_request=redirect) as server:
            yield server.sockets[0].getsockname()[1], reached


class SpeechFailureTests(unittest.IsolatedAsyncioTestCase):
    """The real speech code and websockets library against a stand-in for ElevenLabs on this computer."""

    KEY = "abc123key"

    def setUp(self):
        self.events = queue.SimpleQueue()
        self.session = VoiceSession({"eleven_key": self.KEY, "openai_key": "openai_key_1"}, self.events,
                                    threading.Event(), queue.SimpleQueue(), lambda: "test")

    async def speak(self, text=None):
        """Speak one short reply, or the text in this queue, and return the statuses shown."""
        if text is None:
            text = asyncio.Queue()
            text.put_nowait("Private words.")
            text.put_nowait(None)
        await asyncio.wait_for(self.session.speak(text, "test", self.session.playback.generation, None), 5)
        shown = []
        while not self.events.empty():
            name, value = self.events.get_nowait()
            if name == "status":
                shown.append(value)
        return shown

    async def speak_to(self, reply, process_request=None, text=None):
        """Speak to a local server that calls reply(socket) once it has the whole text, or the first of a text queue."""
        async def handler(socket):
            async for message in socket:
                if ("close_socket" if text is None else "inputs") in json.loads(message):
                    await reply(socket)
                    return

        async with serve(handler, "127.0.0.1", 0, process_request=process_request) as server:
            port = server.sockets[0].getsockname()[1]
            with patch("websockets.asyncio.client.connect",
                       lambda url, **options: connect(f"ws://127.0.0.1:{port}", proxy=None, **options)):
                return await self.speak(text)

    async def speak_failing(self, error):
        """Speak when connecting raises this error."""
        with patch("websockets.asyncio.client.connect") as opened:
            opened.return_value.__aenter__ = AsyncMock(side_effect=error)
            return await self.speak()

    def failed(self, detail):
        return [f"ElevenLabs speech failed ({detail}). The reply is available as text."]

    async def test_rejected_connection_shows_http_status(self):
        shown = await self.speak_to(None, lambda connection, request: connection.respond(401, "Private reason"))
        self.assertEqual(shown, self.failed("HTTP 401"))

    async def test_redirect_is_refused_and_nothing_reaches_its_target(self):
        async with redirecting_server() as (port, reached):
            with patch("websockets.asyncio.client.connect",
                       lambda url, **options: connect(f"ws://127.0.0.1:{port}", proxy=None, **options)):
                self.assertEqual(await self.speak(), self.failed("HTTP 302"))
        self.assertEqual(reached, [])

    async def test_closed_socket_shows_close_code_and_cuts_playback(self):
        async def reply(socket):
            await socket.send(json.dumps({"audio": "AAAAAA=="}))
            await socket.close(1008, "Private reason")

        shown = await self.speak_to(reply)
        self.assertTrue(shown[0].startswith("Speaking"))
        self.assertEqual(shown[1:], self.failed("close code 1008"))
        self.assertFalse(self.session.playback.buffer)

    async def test_dropped_connection_has_no_close_code(self):
        async def reply(socket):
            socket.transport.abort()

        self.assertEqual(await self.speak_to(reply), self.failed("connection lost"))

    async def test_stream_that_ends_before_the_final_event(self):
        async def reply(socket):
            await socket.close()

        self.assertEqual(await self.speak_to(reply), self.failed("stream ended early"))

    async def test_error_event_shows_only_safe_codes(self):
        for event, detail in (
            ({"error": "quota_exceeded", "code": 1008, "message": "Private"}, "quota_exceeded, error code 1008"),
            ({"error": "quota_exceeded"}, "quota_exceeded"),
            ({"message": "Private", "code": 1011}, "error code 1011"),
            ({"message": "Private", "code": "Private"}, "stream error"),
            ({"error": "Private words.", "code": 1008}, "error code 1008"),
            ({"error": {"private": "words"}}, "stream error"),
            ({"error": "quota_exceeded\n"}, "stream error"),
            ({"error": "a" * 41}, "stream error"),
            ({"error": f"bad_{self.KEY}"}, "stream error"),
            ({"error": "bad_openai_key_1"}, "stream error"),
            ({"error": "sk_another_key"}, "stream error"),
            ({"error": "bad_0123456789abcdef"}, "stream error"),
        ):
            async def reply(socket):
                await socket.send(json.dumps(event))

            with self.subTest(event=event):
                self.assertEqual(await self.speak_to(reply), self.failed(detail))

    async def test_an_error_events_text_is_not_logged(self):
        async def reply(socket):
            await socket.send(json.dumps({"error": f"Marker phrase {self.KEY}", "message": f"Marker phrase {self.KEY}",
                                          "code": 1008}))

        with self.assertLogs("workspace_voice") as log:
            self.assertEqual(await self.speak_to(reply), self.failed("error code 1008"))
        logged = " ".join(log.output)
        self.assertIn("error code 1008", logged)
        self.assertNotIn("Marker", logged)
        self.assertNotIn(self.KEY, logged)

    async def test_a_close_reason_is_not_logged(self):
        async def reply(socket):
            await socket.close(1008, f"Marker phrase {self.KEY}")

        with self.assertLogs("workspace_voice") as log:
            self.assertEqual(await self.speak_to(reply), self.failed("close code 1008"))
        logged = " ".join(log.output)
        self.assertIn("close=1008", logged)
        self.assertNotIn("Marker", logged)
        self.assertNotIn(self.KEY, logged)

    async def test_error_event_behind_unplayed_audio_is_found_when_sending_fails(self):
        phrase = "Private words that are long enough to send. "
        audio = {"audio": base64.b64encode(bytes(RATE * 2 * 4)).decode()}  # 4 s, more than playback holds
        for last, close_code, detail in (
            ({"error": "quota_exceeded", "code": 1008}, 1008, "quota_exceeded, error code 1008"),
            ({"error": "quota_exceeded", "code": 1008}, 1000, "quota_exceeded, error code 1008"),
            ({"error": "Private words."}, 1008, "close code 1008"),
            (["Private"], 1008, "close code 1008"),
            (audio, 1008, "close code 1008"),
        ):
            text = asyncio.Queue()
            text.put_nowait(phrase)

            async def reply(socket):
                for event in (audio, audio, last):
                    await socket.send(json.dumps(event))
                await socket.close(close_code)
                text.put_nowait(phrase)

            with self.subTest(last=str(last)[:40], close_code=close_code):
                # Nothing plays the audio here, so waiting for it would time out
                self.assertEqual(await self.speak_to(reply, text=text), self.failed(detail))
                self.assertFalse(self.session.playback.buffer)

    async def test_connection_dropped_during_the_opening_handshake(self):
        async def drop(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.close()

        async with await asyncio.start_server(drop, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            with patch("websockets.asyncio.client.connect",
                       lambda url, **options: connect(f"ws://127.0.0.1:{port}", proxy=None, **options)):
                self.assertEqual(await self.speak(), self.failed("connection failed"))

    async def test_failures_without_a_code_are_described(self):
        for error, detail in (
            (TimeoutError("Private"), "timed out"),
            (ConnectionRefusedError("Private"), "network error"),
            (ExceptionGroup("Private", [ValueError("Private")]), "unknown error"),
        ):
            with self.subTest(error=error):
                self.assertEqual(await self.speak_failing(error), self.failed(detail))

    async def test_most_useful_detail_is_found_in_nested_groups(self):
        code = SpeechStreamError("quota_exceeded")
        error = ExceptionGroup("Private", [ValueError("Private"), ExceptionGroup("Private", [TimeoutError(), code])])
        self.assertEqual(await self.speak_failing(error), self.failed("quota_exceeded"))

    async def test_interrupted_reply_shows_no_failure(self):
        async def reply(socket):
            self.session.playback.cut()
            await socket.close(1008)

        self.assertEqual(await self.speak_to(reply), [])


class OpenAILogTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_codes_that_are_no_text_or_key_are_logged(self):
        keys = {"openai_key": "openai_key_1", "eleven_key": "abc123key"}
        for value, shown in (("server_error", "server_error"), ("Marker phrase", ""), ("bad_abc123key", ""),
                             ("openai_key_1", ""), ("sk-another", ""), ({"Marker": 1}, ""), (None, "")):
            session = VoiceSession(keys, queue.SimpleQueue(), threading.Event(), queue.SimpleQueue(), lambda: "test")
            session.stop.set()  # So the end of the messages is not a lost connection
            error = {"type": value, "code": value, "message": "Marker phrase"}

            async def messages():
                yield json.dumps({"type": "error", "error": error})

            session.requests = {"reply-1": True}
            with self.subTest(value=value), self.assertLogs("workspace_voice") as log:
                await session.reply_refused({**error, "event_id": "reply-1"}, AsyncMock())
                await session.receive(messages(), AsyncMock())
            self.assertEqual([line.partition("OpenAI ")[2] for line in log.output], [
                f"refused a reply (type={shown} code={shown})", f"sent a session error (type={shown} code={shown})"])


def fake_audio(fail_default=False):
    class PortAudioError(Exception):
        pass

    def open_stream(device, **options):
        if device is None and fail_default:
            raise PortAudioError()
        return SimpleNamespace(start=lambda: None, close=lambda: None, active=True)

    def query_devices(index, kind):
        return {"name": "Default mic" if index is None else f"Mic {index}"}

    return SimpleNamespace(RawInputStream=open_stream, PortAudioError=PortAudioError, query_devices=query_devices)


class CallRedirectTests(unittest.IsolatedAsyncioTestCase):
    async def test_redirect_is_refused_and_nothing_reaches_its_target(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        app = SimpleNamespace(stop=threading.Event(), events=queue.SimpleQueue(), commands=queue.SimpleQueue(),
                              current_voice=lambda: "test")
        config = {"model": "test", "openai_key": "fake", "memory": MemoryStore(Path(folder.name) / "memories.md")}
        async with redirecting_server() as (port, reached):
            with patch("websockets.asyncio.client.connect",
                       lambda url, **options: connect(f"ws://127.0.0.1:{port}", proxy=None, **options)):
                await asyncio.wait_for(asyncio.to_thread(Engine.run, app, config), 15)
        shown = []
        while not app.events.empty():
            shown.append(app.events.get_nowait())
        self.assertEqual(reached, [])
        self.assertEqual(shown[-2:], [
            ("status", "OpenAI refused the connection (HTTP 302). Check your API credentials and model access."),
            ("ended", None),
        ])


class ReconnectTests(unittest.TestCase):
    def test_selected_microphone_can_return_at_a_different_index(self):
        adapter = SimpleNamespace(
            query_hostapis=lambda: [{"name": "WASAPI"}],
            query_devices=lambda: [
                {"name": "Other", "hostapi": 0, "max_input_channels": 1},
                {"name": "USB mic", "hostapi": 0, "max_input_channels": 1},
            ],
        )
        self.assertEqual(resolve_device(adapter, 0, ["USB mic", "WASAPI"], "input"), 1)

    def test_transient_disconnect_retries_once_and_preserves_completed_reply(self):
        app = SimpleNamespace(
            stop=threading.Event(), events=queue.SimpleQueue(),
            commands=queue.SimpleQueue(), current_voice=lambda: "test",
        )
        attempts = []

        class Session:
            def __init__(self, config, *args):
                attempts.append(dict(config))
                self.completed_reply = "Keep this reply."

            async def run(self):
                raise ConversationDisconnected()

        with patch("engine.VoiceSession", Session):
            Engine.run(app, {})

        self.assertEqual(attempts, [
            {}, {"completed_reply": "Keep this reply.", "reconnected": True},
        ])
        self.assertEqual(app.events.get_nowait(), ("reconnecting", None))
        self.assertEqual(app.events.get_nowait()[0], "status")
        self.assertEqual(app.events.get_nowait(), ("ended", None))


def pages(*replies):
    """Fake urlopen that answers each request in turn and records them."""
    requests = []
    remaining = iter(replies)

    def open_url(request, timeout):
        requests.append(request)
        reply = next(remaining)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(reply if isinstance(reply, bytes) else json.dumps(reply).encode())

    return open_url, requests


def refusal(code, body=b""):
    return urllib.error.HTTPError("https://example.invalid", code, "refused", {}, io.BytesIO(body))


class VoiceListTests(unittest.TestCase):
    def test_every_page_is_read_and_repeats_are_dropped(self):
        open_url, requests = pages(
            {"voices": [{"voice_id": "b", "name": "zoe"}, {"voice_id": "a", "name": "Adam"}],
             "has_more": True, "next_page_token": "next"},
            {"voices": [{"voice_id": "a", "name": "Adam"}, {"voice_id": "c", "name": None}],
             "has_more": False, "next_page_token": None},
        )
        self.assertEqual(list_voices("fake-key", open_url), [("a", "Adam"), ("c", "c"), ("b", "zoe")])
        queries = [parse_qs(urlsplit(request.full_url).query) for request in requests]
        self.assertNotIn("next_page_token", queries[0])
        self.assertEqual(queries[1]["next_page_token"], ["next"])
        for request in requests:
            self.assertEqual(request.unredirected_hdrs, {"Xi-api-key": "fake-key"})
            self.assertNotIn("fake-key", request.full_url)

    def test_paging_that_does_not_advance_stops_with_an_error(self):
        page = {"voices": [], "has_more": True, "next_page_token": "same"}
        open_url, requests = pages(page, page, page)
        with self.assertRaises(VoiceListError):
            list_voices("fake-key", open_url)
        self.assertEqual(len(requests), 2)

    def test_empty_account_is_an_empty_list(self):
        self.assertEqual(list_voices("k", pages({"voices": [], "has_more": False})[0]), [])

    def test_failures_become_short_messages(self):
        missing = json.dumps({"detail": {"status": "missing_permissions"}}).encode()
        for failure, expected in (
            (refusal(401, missing), "needs the Voices"),
            (refusal(401), "did not accept the key"),
            (refusal(500, b"not json"), "HTTP 500"),
            (TimeoutError(), "too long"),
            (urllib.error.URLError(TimeoutError()), "too long"),
            (urllib.error.URLError(OSError()), "Could not reach"),
            (b"not json", "could not read"),
            ([], "could not read"),
        ):
            with self.subTest(failure=failure), self.assertRaisesRegex(VoiceListError, expected):
                list_voices("fake-key", pages(failure)[0])

    def test_missing_or_malformed_key_sends_nothing(self):
        for key in ("", "bad\nkey", "\u2022\u2022"):
            open_url, requests = pages()
            with self.subTest(key=key), self.assertRaises(VoiceListError):
                list_voices(key, open_url)
            self.assertEqual(requests, [])

    def test_an_oversized_page_is_refused_without_reading_it_all(self):
        page = io.BytesIO(b" " * (3 * speech.VOICE_PAGE_LIMIT))
        read = []
        page.close = lambda: read.append(page.tell())
        with self.assertRaisesRegex(VoiceListError, "could not read"):
            list_voices("fake-key", lambda request, timeout: page)
        self.assertLessEqual(read[0], speech.VOICE_PAGE_LIMIT + 65536)

    def test_endless_paging_stops(self):
        endless = [{"voices": [], "has_more": True, "next_page_token": str(number)} for number in range(60)]
        open_url, requests = pages(*endless)
        with self.assertRaisesRegex(VoiceListError, "could not read"):
            list_voices("fake-key", open_url)
        self.assertEqual(len(requests), 50)
        endless[49]["has_more"] = False
        self.assertEqual(list_voices("fake-key", pages(*endless)[0]), [])

    def test_a_voice_id_that_is_not_text_is_unreadable(self):
        for voice_id in (7, None, ["a"]):
            page = {"voices": [{"voice_id": voice_id, "name": "Ann"}], "has_more": False}
            with self.subTest(voice_id=voice_id), self.assertRaisesRegex(VoiceListError, "could not read"):
                list_voices("fake-key", pages(page)[0])

    def test_only_a_refused_keys_answer_is_read_and_only_its_start(self):
        for status, expected, limit in ((401, "did not accept", 65536), (403, "did not accept", 65536),
                                        (302, "HTTP 302", 0), (500, "HTTP 500", 0)):
            body = io.BytesIO(b" " * 200_000)
            read = []
            body.close = lambda: read.append(body.tell())
            error = urllib.error.HTTPError("https://example.invalid", status, "refused", {}, body)
            with self.subTest(status=status), self.assertRaisesRegex(VoiceListError, expected):
                list_voices("fake-key", pages(error)[0])
            self.assertEqual(read[0], limit)

    def test_repeated_names_get_distinct_labels(self):
        self.assertEqual(label_voices({"abcdefgh": "Sam", "zyxwvuts": "sam", "one": "Ann"}), {
            "Sam \u00b7 abcdef": "abcdefgh", "sam \u00b7 zyxwvu": "zyxwvuts", "Ann": "one",
        })


class CallTabTests(unittest.TestCase):
    """The real window with a temporary settings file, faked devices and no network."""

    SAVED = {"openai_key": "disk-openai", "eleven_key": "disk-eleven", "voice": "one",
             "input": ["USB mic", "MME"], "output": None}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "settings.dat"
        settings.save_settings(self.SAVED, self.path)
        self.lister = lambda key: [("one", "Ann"), ("two", "Bob")]
        self.keys = []

        def lister(key):
            self.keys.append(key)
            return self.lister(key)

        for change in (
            patch("engine.load_settings", lambda: settings.load_settings(self.path)),
            patch("engine.save_settings", lambda values: settings.save_settings(values, self.path)),
            patch("engine.list_voices", lister),
            patch("engine.MemoryStore", lambda: MemoryStore(Path(folder.name) / "memories.md")),
            patch.dict(os.environ),
        ):
            change.start()
            self.addCleanup(change.stop)
        for name in ("OPENAI_API_KEY", "ELEVEN_LABS_API_KEY", "WORKSPACE_VOICE_OPENAI_MODEL"):
            os.environ.pop(name, None)

    def open_app(self, wait=True):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(gc.collect)  # Tk stops Python if a later test's thread frees this window's objects
        self.addCleanup(root.destroy)
        devices = [{"name": "USB mic", "hostapi": 0, "max_input_channels": 1, "max_output_channels": 0}]
        app = App(root, devices, [{"name": "MME"}], {"output": "Windows default (Headset)"})
        if wait:
            self.deliver(app)
        return app

    def deliver(self, app):
        """Wait for the background list and hand it to the window."""
        event = app.engine.events.get(timeout=2)
        self.assertEqual(event[0], "voices")
        app.engine.events.put(event)
        app.poll()

    def pick(self, app, label):
        app.fill_voice_picker()
        app.voice_choice.set(label)
        app.choose_voice()

    def on_disk(self):
        return settings.load_settings(self.path)

    def test_window_shows_what_is_in_use(self):
        app = self.open_app()
        self.assertEqual(app.voice_choice.get(), "Ann")
        app.fill_voice_picker()
        self.assertEqual(app.voice_picker["values"], ("Ann", "Bob"))
        self.assertEqual(app.model.get(), conversation_model())
        self.assertEqual(app.speech_model.get(), SPEECH_MODEL)
        self.assertEqual(app.mic_name.get(), "USB mic")
        self.assertEqual(app.speaker_name.get(), "Windows default (Headset)")
        self.assertEqual(self.keys, ["disk-eleven"])
        self.assertEqual(self.on_disk(), self.SAVED)

    def test_picking_a_voice_saves_only_the_voice(self):
        os.environ.update(OPENAI_API_KEY="env-openai", ELEVEN_LABS_API_KEY="env-eleven")
        app = self.open_app()
        app.openai_key.set("half-edited")
        app.eleven_key.set("half-edited")
        app.output.set("Windows default")
        app.input.set("Windows default")
        self.pick(app, "Bob")
        self.assertEqual(self.on_disk(), {**self.SAVED, "voice": "two"})
        self.assertEqual(app.engine.current_voice(), "two")
        self.assertEqual(app.voice.get(), "two")
        self.assertEqual(self.keys, ["env-eleven"])
        self.assertEqual(self.open_app().voice_choice.get(), "Bob")

    def test_environment_keys_are_not_written_when_nothing_was_saved(self):
        self.path.unlink()
        os.environ.update(OPENAI_API_KEY="env-openai", ELEVEN_LABS_API_KEY="env-eleven")
        self.pick(self.open_app(), "Bob")
        self.assertEqual(self.on_disk(), {"voice": "two"})

    def test_failed_save_keeps_the_previous_voice(self):
        app = self.open_app()
        with patch("engine.save_settings", side_effect=OSError):
            self.pick(app, "Bob")
        self.assertEqual((app.engine.current_voice(), app.voice_choice.get(), app.voice.get()), ("one", "Ann", "one"))
        self.assertIn("Could not save", app.voice_note.get())

    def test_unreadable_settings_are_not_overwritten(self):
        app = self.open_app()
        self.path.write_bytes(b"damaged")
        self.pick(app, "Bob")
        self.assertEqual(self.path.read_bytes(), b"damaged")
        self.assertEqual(app.engine.current_voice(), "one")

    def test_saved_voice_missing_from_list_stays_in_use(self):
        self.lister = lambda key: [("two", "Bob")]
        app = self.open_app()
        self.assertEqual(app.voice_choice.get(), "one (not in your voice list)")
        self.assertEqual(app.engine.current_voice(), "one")
        self.assertEqual(self.on_disk(), self.SAVED)

    def test_list_failure_and_empty_list_keep_the_voice(self):
        def fail(key):
            raise VoiceListError("Offline.")

        for lister, expected in ((fail, "Offline."), (lambda key: [], "no voices")):
            with self.subTest(expected=expected):
                self.lister = lister
                app = self.open_app()
                self.assertIn(expected, app.voice_note.get())
                self.assertEqual((app.engine.current_voice(), app.voice_choice.get()), ("one", "one"))
                self.assertEqual(str(app.refresh_button["state"]), "normal")
                self.assertEqual(self.on_disk(), self.SAVED)

    def test_outdated_list_is_ignored(self):
        app = self.open_app()
        app.engine.voices_loaded(app.engine.voice_request - 1, [("old", "Old")], None)
        self.assertEqual(app.engine.voices, {"one": "Ann", "two": "Bob"})

    def test_settings_field_updates_dropdown_and_only_a_new_key_reloads(self):
        app = self.open_app()
        app.voice.set("two")
        app.apply_settings()
        self.assertEqual(app.voice_choice.get(), "Bob")
        self.assertEqual(self.keys, ["disk-eleven"])
        app.eleven_key.set("new-key")
        app.apply_settings()
        self.deliver(app)
        self.assertEqual(self.keys, ["disk-eleven", "new-key"])

    def test_call_shows_live_devices_until_it_ends(self):
        app = self.open_app()
        with patch("engine.threading.Thread"):
            app.engine.start()
        app.input.set("Windows default")
        app.apply_settings()
        self.assertEqual(app.mic_name.get(), "USB mic")
        app.engine.events.put(("device", ("input", "Other mic")))
        app.engine.events.put(("spoken_voice", "two"))
        app.poll()
        self.assertEqual(app.mic_name.get(), "Other mic")
        self.assertEqual(app.spoken_voice.get(), "Last audio voice: Bob")
        app.engine.events.put(("ended", None))
        app.poll()
        self.assertEqual(app.mic_name.get(), "Windows default")

    def test_click_on_list_opened_before_voices_load(self):
        self.check_open_dropdown(refresh=False, action="click")

    def test_return_on_list_opened_before_voices_load(self):
        self.check_open_dropdown(refresh=False, action="Return")

    def test_tab_on_list_opened_before_voices_load(self):
        self.check_open_dropdown(refresh=False, action="Tab")

    def test_click_on_list_opened_before_refresh_finishes(self):
        self.check_open_dropdown(refresh=True, action="click")

    def test_return_on_list_opened_before_refresh_finishes(self):
        self.check_open_dropdown(refresh=True, action="Return")

    def test_tab_on_list_opened_before_refresh_finishes(self):
        self.check_open_dropdown(refresh=True, action="Tab")

    def check_open_dropdown(self, refresh, action):
        """Real Tk events on an open dropdown must select the row that was shown, not its new position."""
        full = [("two", "Bob"), ("one", "Sam"), ("three", "Zoe")]
        added = [("new", "Aaron"), *full]
        arrive = threading.Event()
        self.addCleanup(arrive.set)

        def held_back(key):
            arrive.wait(5)
            return added if refresh else full

        self.lister = (lambda key: full) if refresh else held_back
        app = self.open_app(wait=refresh)
        if refresh:
            self.lister = held_back
            app.engine.load_voices()
        root = app.root
        root.geometry("+6000+6000")
        root.deiconify()
        root.update()
        popup = root.tk.eval(f"ttk::combobox::PopdownWindow {app.voice_picker}")
        rows = popup + ".f.l"
        root.tk.eval(f"ttk::combobox::Post {app.voice_picker}")
        root.update()
        shown = root.tk.eval(f"{rows} get 0")
        self.assertEqual(shown, "Bob" if refresh else "one")
        arrive.set()
        self.deliver(app)
        self.assertEqual(len(app.engine.voices), 4 if refresh else 3)
        self.assertEqual(root.tk.eval(f"{rows} get 0"), shown)
        selections = []
        app.voice_picker.bind("<<ComboboxSelected>>", selections.append, add="+")
        if action == "click":
            x, y, *_ = map(int, root.tk.eval(f"{rows} bbox 0").split())
            for event in ("<Motion>", "<ButtonPress-1>", "<ButtonRelease-1>"):
                root.tk.eval(f"event generate {rows} {event} -x {x + 3} -y {y + 3}")
        else:
            root.tk.eval(f"focus -force {rows}")
            root.update_idletasks()
            if refresh:
                root.tk.eval(f"event generate {rows} <Up>")
            root.tk.eval(f"event generate {rows} <{action}>")
        root.update()
        self.assertEqual(len(selections), 1)
        expected = "two" if refresh else "one"
        self.assertEqual((app.engine.current_voice(), self.on_disk()["voice"]), (expected, expected))
        self.assertEqual(app.voice_choice.get(), "Bob" if refresh else "Sam")
        # Opening it again offers the up-to-date list
        root.tk.eval(f"ttk::combobox::Post {app.voice_picker}")
        self.assertEqual(root.tk.eval(f"{rows} size"), "4" if refresh else "3")
        root.tk.eval(f"ttk::combobox::Unpost {app.voice_picker}")

    def test_memory_notice_and_open_memory(self):
        app = self.open_app()
        app.engine.events.put(("memory", "Remembered: Sam plays the cello."))
        app.poll()
        self.assertEqual(app.memory_note.get(), "Remembered: Sam plays the cello.")
        with patch("classic.subprocess.Popen") as opened:
            app.open_memory()
            app.engine.memory.path.write_text("- edited by hand\n", encoding="utf-8")
            app.open_memory()
        notepad = str(Path(os.environ["SystemRoot"]) / "System32" / "notepad.exe")
        opened.assert_called_with([notepad, str(app.engine.memory.path)])
        self.assertEqual(app.engine.memory.path.read_text(encoding="utf-8"), "- edited by hand\n")

    def test_unavailable_device_is_marked_until_it_returns(self):
        devices = []
        adapter = fake_audio()
        adapter.query_hostapis = lambda: [{"name": "MME"}]
        adapter.query_devices = lambda: devices
        self.assertEqual(device_label(adapter, None, ["USB mic", "MME"], "input"), "USB mic (unavailable)")
        devices.append({"name": "USB mic", "hostapi": 0, "max_input_channels": 1})
        self.assertEqual(device_label(adapter, None, ["USB mic", "MME"], "input"), "USB mic")

    def test_device_label_survives_having_no_default_device(self):
        adapter = fake_audio()
        with patch.object(adapter, "query_devices", side_effect=adapter.PortAudioError):
            self.assertEqual(device_label(adapter, None, None, "input"), "Windows default")
