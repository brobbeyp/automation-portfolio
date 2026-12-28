"""Offline checks of talking to an agent. Run with python -B -m unittest test_talk."""

import contextlib
import email
import http.server
import io
import json
import logging
import os
import queue
import subprocess
import threading
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error
import wave

# Before anything can read it: no test may ever use the real key
os.environ.pop("OPENAI_API_KEY", None)
os.environ.pop("ELEVEN_LABS_API_KEY", None)

import agent_voice
from classic import App
from engine import DOUBLE_CLICK
import talk
import test_agent_voice
import test_engine


LOUD = (b"\x00\x20" + b"\x00\xe0") * 240  # 20 ms at a quarter of full volume
QUIET = b"\x10\x00" * 480
NO_ANSWER = object()  # hc does not answer


def http_error(status):
    return urllib.error.HTTPError("https://example.com", status, "Private reason", {}, io.BytesIO(b"Private details"))


class Answer(io.BytesIO):
    """What OpenAI sends back."""


def answer(text):
    return Answer(json.dumps({"text": text, "usage": {}}).encode())


class TalkWindowTest(test_agent_voice.WindowTests):
    """The real window with a fake microphone, OpenAI and hc."""

    def setUp(self):
        self.frame = LOUD
        self.microphones = []
        self.transcriptions = []  # What was sent to OpenAI
        self.answers = []  # Text or an error for each request; "Hello there." when it runs out
        self.answering = threading.Event()  # Lets OpenAI answer
        self.answering.set()
        self.sends = []  # The arguments and options of each hc send
        self.send_result = 0, {"started": True, "status": "working", "turn": 2}
        self.sending = threading.Event()  # Lets hc finish
        self.sending.set()
        self.listing = threading.Event()  # Lets hc ls answer
        self.listing.set()
        self.closing = threading.Event()  # Lets the microphone close
        self.closing.set()
        self.locked = []  # Whether nobody could switch agents, at the start of each hc send
        self.status = "idle"
        self.program = "claude-code"
        self.log = io.StringIO()
        handler = logging.StreamHandler(self.log)
        logger = logging.getLogger("workspace_voice")
        level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        self.addCleanup(logger.setLevel, level)
        self.addCleanup(logger.removeHandler, handler)
        super().setUp()
        self.addCleanup(self.let_go)
        test = self

        def microphone(**options):
            stream = SimpleNamespace(active=True, closed=False, frames=True, options=options)

            def record():
                while not stream.closed:
                    if stream.frames:
                        options["callback"](test.frame, 480, None, None)
                    time.sleep(0.002)  # Faster than real time

            def close():
                test.closing.wait(10)
                stream.closed = True
                thread.join()

            thread = threading.Thread(target=record, daemon=True)
            stream.start, stream.close = thread.start, close
            test.microphones.append(stream)
            return stream

        def urlopen(request, timeout):
            test.transcriptions.append((request, request.data.read()))
            result = test.answers.pop(0) if test.answers else "Hello there."
            test.answering.wait(10)
            if isinstance(result, Exception):
                raise result
            return result if isinstance(result, Answer) else answer(result)

        def popen(arguments, **options):
            test.sends.append((arguments, options))
            other = threading.Thread(target=lambda: test.locked.append(not test.lock_is_free()))
            other.start()  # The thread holding the lock could take it again
            other.join()
            code, output = test.send_result
            if isinstance(code, Exception) and not isinstance(code, subprocess.TimeoutExpired):
                raise code
            program = SimpleNamespace(returncode=code, killed=False)

            def communicate(timeout):
                test.assertEqual(timeout, 75)
                if isinstance(code, Exception):
                    raise code
                test.sending.wait(10)
                return (output if isinstance(output, bytes) else json.dumps(output).encode()), None

            program.communicate = communicate
            program.kill = lambda: setattr(program, "killed", True)
            test.process = program
            return program

        def terminals(environment=None):
            test.listing.wait(10)
            if test.status is NO_ANSWER:
                raise subprocess.TimeoutExpired("hc", 8)
            found = {"address": "t4", "agent": test.program, "state": "live", "status": test.status}
            if test.status is None:
                del found["status"]
            return json.dumps({"terminals": [found, {**found, "address": "t5", "status": "idle"}]}).encode()

        for change in (patch("engine.DOUBLE_CLICK", 0),  # So a test can talk again at once
                       patch("sounddevice.RawInputStream", side_effect=microphone), patch("talk.open_without_redirects", urlopen),
                       patch("talk.subprocess.Popen", popen), patch("agent_voice.list_terminals", terminals),
                       patch("agent_voice.hc_program", lambda: "hc.exe"),
                       patch.dict(os.environ, {"HC_TERMINAL": "t9", "hc_session": "x", "OTHER": "kept"})):
            change.start()
            self.addCleanup(change.stop)

    def lock_is_free(self):
        handle = agent_voice.own_mutex(agent_voice.MUTEX + "-state")
        if handle:
            agent_voice.free_mutex(handle)
        return bool(handle)

    def let_go(self):
        for event in (self.answering, self.sending, self.listing, self.closing):
            event.set()

    def close(self):
        """Every test also checks that the microphone is off and nothing private was logged."""
        self.let_go()
        message = self.app.engine.talk
        if message is not None:
            message.cancel()
            message.thread.join(3)
        super().close()
        self.assertTrue(all(stream.closed for stream in self.microphones))
        for private in ("Hello", "there", "Private", "Bearer"):
            self.assertNotIn(private, self.log.getvalue())

    def start_talking(self, seconds=0.5):
        """Click Talk and speak for some recorded time."""
        count = len(self.microphones)
        self.app.talk_button.invoke()
        self.wait(lambda: len(self.microphones) > count and "Listening" in self.app.status.get()
                  and self.app.engine.talk.seconds() >= seconds)
        return self.app.engine.talk

    def say(self):
        """Talk and send, and wait until it is over."""
        self.start_talking()
        self.app.talk_button.invoke()
        self.over()

    def over(self):
        self.wait(lambda: self.app.engine.talk is None)

    def talk_buttons(self):
        """The states of Start, Stop, Interrupt, Replay and Talk, and what Talk says."""
        app = self.app
        return "".join("x" if button.instate(["disabled"]) else "o" for button in (
            app.start_button, app.stop_button, app.cut_button, app.replay_button, app.talk_button)), app.talk_button["text"]

    def herdr(self):
        """Which of Talk and Send work in Herdr."""
        controls = json.loads((self.folder / "controls.json").read_bytes())
        return [name for name in ("talk", "send") if controls[name]]


# The inherited tests would only run again
for name in dir(test_agent_voice.WindowTests):
    if name.startswith("test_"):
        setattr(TalkWindowTest, name, None)


class SendingTests(TalkWindowTest):
    def test_a_slow_send_explains_the_wait_and_then_says_sent(self):
        self.sending.clear()
        self.start_talking()
        with patch("engine.SLOW_SEND", 0.3):
            self.app.talk_button.invoke()
            self.wait(lambda: self.app.status.get() == "Sending to Lead…")
            self.wait(lambda: self.app.status.get() == "Still sending. If you have unfinished text in Lead's box, "
                                                       "send or clear it.")
            self.assertEqual(self.app.engine.state["phase"], "sending")
            self.sending.set()
            self.over()
        self.assertEqual(self.app.status.get(), "Sent to Lead. Waiting for its reply…")
        self.assertEqual(len(self.sends), 1)

    def test_words_reach_the_agent_once(self):
        self.app.engine.saved["input"] = None
        self.start_talking()
        self.assertEqual(self.app.status.get(), "Listening to you for Lead. Click Send when you are done.")
        self.assertEqual(self.app.mic_status.get(), "Mic active")
        self.wait(lambda: self.app.meter["value"] == 0.25)
        self.answering.clear()
        self.app.talk_button.invoke()
        self.wait(lambda: self.transcriptions)
        self.assertTrue(self.microphones[0].closed)  # Before OpenAI answers
        self.wait(lambda: self.app.mic_status.get() == "Mic idle")
        self.assertEqual((self.app.meter["value"], self.app.status.get()), (0, "Turning your words into text…"))
        self.answering.set()
        self.over()
        (arguments, options), = self.sends
        self.assertEqual(arguments, ["hc.exe", "send", "--", "t4", "Hello there."])
        self.assertEqual([name for name in options["env"] if name.upper().startswith("HC_")], [])
        self.assertEqual(options["env"]["OTHER"], "kept")
        self.assertEqual(self.locked, [True])
        self.assertTrue(self.lock_is_free())
        self.assertEqual(self.shown(), "You: Hello there.")
        self.assertEqual(self.app.status.get(), "Sent to Lead. Waiting for its reply…")
        options = self.microphones[0].options
        self.assertEqual([options[name] for name in ("device", "samplerate", "channels", "dtype")], [None, 24000, 1, "int16"])
        self.assertEqual(len(self.transcriptions), 1)
        self.say()
        self.assertEqual(len(self.sends), 2)

    def test_the_saved_microphone_is_used(self):
        self.app.engine.saved["input"] = ["USB mic", "MME"]
        devices = [{"name": "Other", "hostapi": 0, "max_input_channels": 1},
                   {"name": "USB mic", "hostapi": 0, "max_input_channels": 1}]
        with patch("sounddevice.query_devices", lambda: devices), patch("sounddevice.query_hostapis", lambda: [{"name": "MME"}]):
            self.start_talking()
            self.assertEqual(self.app.mic_name.get(), "USB mic")
            self.assertEqual(self.microphones[0].options["device"], 1)
            devices.pop()
            self.app.engine.interrupt()
            self.over()
            self.app.talk_button.invoke()
            self.over()
        self.assertIn("microphone could not be used", self.app.status.get())
        self.assertEqual((len(self.microphones), self.transcriptions, self.sends), (1, [], []))

    def test_blocked_unknown_and_ended_agents_get_nothing(self):
        for status, program, reason in (
            ("blocked", "claude-code", "waiting for a permission or an answer"), (None, "claude-code", "could not confirm"),
            ("new", "claude-code", "could not confirm"), (["idle"], "claude-code", "could not confirm"),
            (NO_ANSWER, "claude-code", "could not confirm"), ("idle", "pwsh.exe", "no longer running"),
        ):
            self.status, self.program = status, program
            self.say()
            self.assertIn(reason, self.app.status.get())
            self.assertIn("Lead", self.app.status.get())
            self.assertIn("in the text box", self.app.status.get())
            self.assertEqual(self.shown(), "Hello there.")
        self.assertEqual(self.sends, [])

    def test_hc_results_are_told_apart_and_never_sent_again(self):
        started = {"started": True}
        for number, (result, reason) in enumerate((
            ((3, b""), "no longer running"), ((9, b""), "waiting for a permission or an answer"),
            ((11, b""), "no longer running"), ((10, b""), "may or may not"), ((1, started), "may or may not"),
            ((subprocess.TimeoutExpired("hc", 75), b""), "may or may not"), ((FileNotFoundError(), b""), "could not confirm"),
            ((0, {"started": False}), "may not have been submitted"), ((0, b""), "may not have been submitted"),
            ((0, {"started": "yes"}), "may not have been submitted"), ((0, []), "may not have been submitted"),
        ), 1):
            self.send_result = result
            self.say()
            self.assertIn(reason, self.app.status.get(), result)
            self.assertNotIn("Sent", self.app.status.get())
            self.assertEqual(self.shown(), "Hello there.")
            self.assertEqual(len(self.sends), number)
            if isinstance(result[0], subprocess.TimeoutExpired):
                self.assertTrue(self.process.killed)

    def test_a_working_agent_queues_the_message(self):
        self.status = "working"
        self.send_result = 0, {"started": False, "status": "working"}
        self.say()
        self.assertEqual(self.app.status.get(), "Sent to Lead. Waiting for its reply…")
        self.assertEqual(self.shown(), "You: Hello there.")

    def test_an_unexpected_error_is_not_called_sent(self):
        self.send_result = 0, {"started": True}
        with patch("talk.send_outcome", side_effect=RuntimeError("Private")):
            self.say()
        self.assertIn("may or may not", self.app.status.get())
        self.assertEqual(self.shown(), "Hello there.")
        with patch("talk.check_agent", side_effect=RuntimeError("Private")):
            self.say()
        self.assertIn("nothing was sent", self.app.status.get())
        self.assertEqual(len(self.sends), 1)


class CancelTests(TalkWindowTest):
    def test_cancel_while_recording(self):
        self.start_talking()
        self.app.cut_button.invoke()
        self.assertEqual(self.app.status.get(), "Canceled. Nothing was sent.")
        self.over()
        self.settle(0.2)
        self.assertEqual((self.transcriptions, self.sends, self.shown()), ([], [], ""))
        self.assertEqual(self.app.status.get(), "Canceled. Nothing was sent.")

    def test_talk_waits_until_the_canceled_microphone_is_off(self):
        self.closing.clear()
        self.start_talking()
        self.app.cut_button.invoke()
        self.settle(0.2)
        self.assertEqual(self.talk_buttons(), ("xxxxx", "Talk to agent"))
        self.app.engine.start_talk()
        self.app.engine.start()
        self.settle(0.1)
        self.assertEqual((len(self.microphones), self.app.engine.worker), (1, None))
        self.closing.set()
        self.over()
        self.assertEqual(self.talk_buttons(), ("oxxxo", "Talk to agent"))

    def test_a_late_result_never_affects_a_newer_message(self):
        self.answers = ["Hello old.", "Hello new."]
        self.answering.clear()
        old = self.start_talking()
        self.app.talk_button.invoke()
        self.wait(lambda: self.transcriptions)
        self.app.cut_button.invoke()
        self.assertIsNone(self.app.engine.talk)  # The microphone is off already
        self.assertEqual(self.app.status.get(), "Canceled. Nothing was sent.")
        new = self.start_talking()
        self.answering.set()
        old.thread.join(3)
        self.settle(0.2)
        self.assertIs(self.app.engine.talk, new)
        self.assertIn("Listening", self.app.status.get())
        self.assertEqual((self.sends, self.shown(), self.microphones[1].closed), ([], "", False))
        self.app.talk_button.invoke()
        self.over()
        self.assertEqual([arguments[-1] for arguments, _ in self.sends], ["Hello new."])

    def test_cancel_while_the_agent_is_checked(self):
        self.listing.clear()
        message = self.start_talking()
        self.app.talk_button.invoke()
        self.wait(lambda: self.transcriptions)
        self.settle(0.2)
        self.app.engine.interrupt()
        self.listing.set()
        message.thread.join(3)
        self.settle(0.1)
        self.assertEqual((self.sends, self.shown()), ([], ""))

    def test_a_send_that_started_cannot_be_canceled(self):
        self.sending.clear()
        self.start_talking()
        self.app.talk_button.invoke()
        self.wait(lambda: self.app.status.get() == "Sending to Lead…")
        self.assertEqual(self.talk_buttons(), ("xxxxx", "Talk to agent"))
        self.app.engine.interrupt()
        self.assertEqual(self.app.status.get(), "Sending to Lead…")
        self.sending.set()
        self.over()
        self.assertIn("Sent to Lead", self.app.status.get())

    def test_interrupt_from_herdr_cancels(self):
        self.start_talking()
        self.press("interrupt")
        self.over()
        self.assertEqual((self.transcriptions, self.app.status.get()), ([], "Canceled. Nothing was sent."))


class AgentChangeTests(TalkWindowTest):
    CHANGES = (("turned off", lambda: agent_voice.turn_off()), ("switched", lambda: agent_voice.turn_on("t5", "Other")))

    def test_while_recording(self):
        for reason, change in self.CHANGES:
            agent_voice.turn_on("t4", "Lead")
            self.wait(lambda: self.app.engine.agent and self.app.engine.agent["terminal"] == "t4")
            self.start_talking()
            change()
            self.over()
            self.assertIn(reason, self.app.status.get())
            self.assertIn("nothing was sent", self.app.status.get())
        self.assertEqual((self.transcriptions, self.sends), ([], []))

    def test_agent_that_ended_while_recording(self):
        self.start_talking()
        with patch("engine.AGENT_CHECK", 0):
            self.program = "pwsh.exe"
            self.app.engine.next_check = 0
            self.over()
        self.assertEqual(self.app.status.get(), "The agent is no longer running, so nothing was sent.")
        self.assertEqual((self.transcriptions, self.sends), ([], []))

    def test_the_reason_is_right_when_the_window_sees_it_go_off_first(self):
        self.start_talking()
        self.program = "pwsh.exe"
        self.app.engine.check_agent("t4")  # Its event waits while the window looks at the agent
        self.app.watch_agent()
        self.assertEqual(self.app.status.get(), "The agent is no longer running, so nothing was sent.")
        self.over()
        self.settle(0.1)
        self.assertEqual(self.app.status.get(), "The agent is no longer running, so nothing was sent.")
        self.program = "claude-code"  # The next one is turned off by hand
        agent_voice.turn_on("t4", "Lead")
        self.wait(lambda: self.app.engine.agent)
        self.start_talking()
        agent_voice.turn_off()
        self.over()
        self.assertIn("turned off", self.app.status.get())

    def test_a_late_check_keeps_the_reason(self):
        self.start_talking()
        self.program = "pwsh.exe"
        self.app.engine.check_agent("t4")
        self.app.watch_agent()
        self.over()
        self.app.engine.events.put(("agent_checked", True))  # As when it arrives after the message has ended
        self.settle(0.1)
        self.assertEqual(self.app.status.get(), "The agent is no longer running, so nothing was sent.")

    def test_while_becoming_text(self):
        for reason, change in self.CHANGES:
            agent_voice.turn_on("t4", "Lead")
            self.wait(lambda: self.app.engine.agent and self.app.engine.agent["terminal"] == "t4")
            self.answering.clear()
            count = len(self.transcriptions)
            self.start_talking()
            self.app.talk_button.invoke()
            self.wait(lambda: len(self.transcriptions) > count)
            change()
            self.wait(lambda: (self.app.engine.agent or {}).get("terminal") != "t4")
            agent_voice.turn_on("t4", "Lead")  # Back again doesn't bring the message back
            self.wait(lambda: self.app.engine.agent and self.app.engine.agent["terminal"] == "t4")
            self.answering.set()
            self.over()
            self.assertIn(reason, self.app.status.get())
            self.assertEqual(self.shown(), "Hello there.")
        self.assertEqual(self.sends, [])

    def test_just_before_sending(self):
        for reason, change in self.CHANGES:
            agent_voice.turn_on("t4", "Lead")
            self.wait(lambda: self.app.engine.agent and self.app.engine.agent["terminal"] == "t4")
            # The window can't see this change in time
            with patch("talk.check_agent", side_effect=lambda terminal, change=change: (change(), (None, "idle"))[1]):
                self.say()
            self.assertIn(reason, self.app.status.get())
            self.assertEqual(self.shown(), "Hello there.")
        with patch("talk.check_agent", return_value=(None, "idle")):
            agent_voice.turn_on("t4", "Lead")
            self.wait(lambda: self.app.engine.agent and self.app.engine.agent["terminal"] == "t4")
            self.start_talking()
            with patch("agent_voice.patiently", side_effect=PermissionError):
                self.app.talk_button.invoke()
                self.app.engine.talk.thread.join(3)
            self.over()
        self.assertIn("could not confirm", self.app.status.get())
        self.assertEqual(self.sends, [])


class RecordingTests(TalkWindowTest):
    def test_nothing_heard_sends_nothing(self):
        self.start_talking(0.02)
        self.microphones[0].frames = False
        self.settle(0.05)
        self.app.engine.talk.audio[:] = [LOUD] * 14  # 0.28 s
        self.app.talk_button.invoke()
        self.over()
        self.assertEqual((self.app.status.get(), self.transcriptions), (talk.NOTHING_HEARD, []))

    def test_silence_sends_nothing(self):
        self.frame = QUIET
        self.say()
        self.assertEqual((self.app.status.get(), self.transcriptions), (talk.NOTHING_HEARD, []))

    def test_noise_and_empty_text_send_nothing(self):
        for text in ("", "  \n", "[Noise]", " [silence] ", "...", "/ !", "\x1b\x07"):
            self.answers = [text]
            self.say()
            self.assertEqual((self.app.status.get(), self.sends), (talk.NOTHING_HEARD, []), text)

    def test_the_limit_shows_the_words_without_sending(self):
        with patch("talk.RECORDING_LIMIT", 0.3):
            self.app.engine.start_talk()
            self.over()
        self.assertTrue(self.microphones[0].closed)
        self.assertIn("5 minute limit", self.app.status.get())
        self.assertEqual((self.shown(), self.sends), ("Hello there.", []))
        self.assertEqual(talk.RECORDING_LIMIT, 300)

    def test_microphone_failures_discard_the_recording(self):
        def stop(stream):
            stream.active = False

        for fail in (stop, lambda stream: stream.options["finished_callback"](),
                     lambda stream: setattr(stream, "frames", False)):
            self.start_talking()
            with patch("talk.STALL_LIMIT", 0.2):
                fail(self.microphones[-1])
                self.over()
            self.assertIn("microphone stopped working", self.app.status.get())
            self.assertTrue(self.microphones[-1].closed)
        self.assertEqual((self.transcriptions, self.sends), ([], []))
        self.assertEqual(self.talk_buttons(), ("oxxxo", "Talk to agent"))

    def test_any_error_while_opening_the_microphone_is_explained(self):
        def fail(*arguments, **options):
            raise RuntimeError("Private")

        broken = SimpleNamespace(active=True, start=fail, close=lambda: None)
        for change in (patch("talk.device_label", fail), patch("talk.resolve_device", fail),
                       patch("sounddevice.RawInputStream", fail), patch("sounddevice.RawInputStream", lambda **o: broken)):
            with change:
                self.app.engine.start_talk()
                self.over()
            self.assertEqual(self.app.status.get(), "The microphone could not be used, so nothing was sent. Check it in Settings.")
        self.assertEqual((self.microphones, self.transcriptions), ([], []))

    def test_a_double_click_on_send_does_not_start_another(self):
        self.assertEqual(DOUBLE_CLICK, 0.5)
        self.frame = QUIET  # So that it is over at once
        with patch("engine.DOUBLE_CLICK", DOUBLE_CLICK):
            self.start_talking()
            self.app.talk_button.invoke()
            self.over()
            self.app.talk_button.invoke()
            self.assertIsNone(self.app.engine.talk)
            self.app.engine.start_talk()  # From Herdr, where Send is separate
            self.assertIsNotNone(self.app.engine.talk)
            self.app.engine.interrupt()
            self.over()
            self.settle(0.6)
            self.app.talk_button.invoke()
            self.assertIsNotNone(self.app.engine.talk)

    def test_a_reading_is_cut_before_the_microphone_opens(self):
        self.read("One.")
        reading = self.app.engine.reading
        opened = []
        original = talk.resolve_device
        with patch("talk.resolve_device", lambda *a: opened.append(reading.thread.is_alive()) or original(*a)):
            self.start_talking()
        self.assertTrue(reading.stop.is_set())
        self.assertEqual(opened, [False])

    def test_cancel_before_the_microphone_opens(self):
        self.stuck = True
        self.read("One.")
        self.app.engine.start_talk()
        self.app.engine.interrupt()
        self.over()
        self.assertEqual(self.microphones, [])

    def test_talk_does_nothing_while_the_window_closes(self):
        self.assertTrue(self.app.engine.can_talk())
        self.app.engine.close_by = time.monotonic() + 3
        self.app.engine.start_talk()
        self.assertIsNone(self.app.engine.talk)
        self.assertIs(self.app.engine.button_states()["talk"], False)

    def test_closing_the_window(self):
        message = self.start_talking()
        self.reply("Two.")
        self.wait(lambda: self.app.engine.waiting)
        self.closing_time()
        self.assertTrue(self.microphones[0].closed)
        message.thread.join(3)
        self.assertEqual((self.transcriptions, self.sends, self.spoken), ([], [], []))

    def test_closing_the_window_while_becoming_text(self):
        self.answering.clear()
        message = self.start_talking()
        self.app.talk_button.invoke()
        self.wait(lambda: self.transcriptions)
        self.assertLess(self.closing_time(), 1)  # Doesn't wait for the network
        self.answering.set()
        message.thread.join(3)
        self.assertEqual(self.sends, [])


class WithTheAppTests(TalkWindowTest):
    def test_replies_wait_until_it_is_over(self):
        for finish, words in ((self.app.talk_button.invoke, None), (self.app.cut_button.invoke, None),
                              (self.app.talk_button.invoke, "Hello there.")):
            if words:
                self.status = "blocked"
            count = len(self.spoken)
            self.start_talking()
            for text in ("One.", "Two."):
                self.reply(text)
                self.wait(lambda: self.app.engine.waiting == text)
            self.settle(0.1)
            self.assertEqual(len(self.spoken), count)
            finish()
            self.wait(lambda: len(self.spoken) > count)
            self.assertEqual(self.spoken[count:], [("Two. ", "one")])
        # Words that weren't sent are still there to copy, and so is the reason
        self.assertIn("waiting for a permission", self.shown())
        self.assertIn("Hello there.\n\nTwo.", self.shown())
        self.app.engine.interrupt()
        self.wait(lambda: self.app.engine.reading is None)
        self.status = "idle"
        self.say()
        self.read("Three.")
        self.assertEqual(self.shown(), "Three.")

    def leave_unsent_words(self):
        self.status = "blocked"
        self.say()
        self.assertEqual(self.app.engine.unsent, "Hello there.")

    def test_a_call_clears_unsent_words(self):
        self.fake_calls()
        self.leave_unsent_words()
        self.app.engine.start()
        self.app.engine.stop_call()
        self.wait(lambda: self.app.engine.worker is None)
        self.read("One.")
        self.assertEqual(self.shown(), "One.")

    def test_unsent_words_do_not_follow_to_another_agent(self):
        self.leave_unsent_words()
        agent_voice.turn_off()
        self.wait(lambda: self.app.engine.agent is None)
        self.assertEqual(self.shown(), "Hello there.")
        agent_voice.turn_on("t4", "Lead")  # The same one
        self.wait(lambda: self.app.engine.agent)
        self.read("One.")
        self.assertIn("Hello there.\n\nOne.", self.shown())
        agent_voice.turn_on("t5", "Other")
        self.wait(lambda: self.app.engine.agent["terminal"] == "t5" and self.app.engine.reading is None)
        self.reply("Two.", terminal="t5")
        self.wait(lambda: "Two." in self.shown())
        self.assertEqual(self.shown(), "Two.")

    def test_a_reason_is_not_kept_for_later_replies(self):
        self.start_talking()
        self.app.engine.interrupt()
        self.over()
        self.read("One.")
        self.assertEqual(self.shown(), "One.")

    def test_button_states(self):
        calls = self.fake_calls()
        self.assertEqual(self.talk_buttons(), ("oxxxo", "Talk to agent"))
        self.read("One.")
        self.assertEqual(self.talk_buttons(), ("oxoxo", "Talk to agent"))
        self.wait(lambda: self.herdr() == ["talk"])
        self.answering.clear()
        self.start_talking()
        self.assertEqual(self.talk_buttons(), ("xxoxo", "Send"))
        self.wait(lambda: self.herdr() == ["send"])
        self.assertEqual(str(self.app.mic_button["state"]), "disabled")
        self.app.engine.start()
        self.app.engine.replay()
        self.app.apply_settings()
        self.assertIn("Listening", self.app.status.get())
        self.assertEqual((calls, self.app.engine.waiting), ([], None))
        self.app.talk_button.invoke()
        self.assertEqual(self.talk_buttons(), ("xxoxx", "Talk to agent"))
        self.wait(lambda: self.herdr() == [])
        self.answering.set()
        self.over()
        self.assertEqual(self.talk_buttons(), ("oxxoo", "Talk to agent"))
        self.app.engine.start()
        self.assertEqual(self.talk_buttons(), ("xooxx", "Talk to agent"))
        self.app.engine.start_talk()
        self.assertIsNone(self.app.engine.talk)
        self.wait(lambda: self.herdr() == [])
        self.app.engine.stop_call()
        self.wait(lambda: self.app.engine.worker is None)
        self.assertEqual(self.talk_buttons(), ("oxxoo", "Talk to agent"))
        agent_voice.turn_off()
        self.wait(lambda: self.app.engine.agent is None)
        self.assertEqual(self.talk_buttons(), ("oxxox", "Talk to agent"))

    def test_talk_without_a_key_opens_settings(self):
        self.app.engine.saved["openai_key"] = ""
        self.press("talk")
        self.wait(lambda: agent_voice.show_window.called)
        self.assertEqual(self.app.tabs.select(), str(self.app.settings_tab))
        self.assertIn("OpenAI API key", self.app.settings_status.get())
        self.assertEqual((self.app.engine.talk, self.microphones), (None, []))

    def test_talk_needs_no_elevenlabs_key(self):
        self.app.engine.saved["eleven_key"] = ""
        self.say()
        self.assertEqual(len(self.sends), 1)

    def test_controls_fit_the_smallest_window(self):
        window = tk.Toplevel(self.root)
        window.withdraw()
        app = App(window, [], [], {})
        scaling = self.root.winfo_fpixels("1i") / 96
        for status in ("Mic idle", "Waiting for mic audio", "Mic disconnected · retrying"):
            app.mic_status.set(status)
            window.update_idletasks()
            # 18 of padding on each side and the border of the tabs
            self.assertLessEqual(app.talk_button.master.winfo_reqwidth() + 40, window.minsize()[0] * max(scaling, 1))
        window.destroy()


class HerdrPressTests(TalkWindowTest):
    def test_talk_and_send(self):
        self.wait(lambda: self.herdr() == ["talk"])
        self.press("send")
        self.wait(lambda: not self.presses())
        self.assertIsNone(self.app.engine.talk)
        self.press("talk")
        self.wait(lambda: self.app.engine.talk and self.app.engine.talk.seconds() > 0.5 and self.herdr() == ["send"])
        self.press("talk")  # A double click, or an outdated icon
        self.press("start")
        self.wait(lambda: not self.presses())
        self.settle(0.1)
        self.assertEqual((self.app.engine.talk.phase, len(self.microphones)), ("recording", 1))
        agent_voice.show_window.assert_not_called()
        self.press("send")
        self.wait(lambda: self.sends)
        self.over()
        self.press("send")
        self.wait(lambda: not self.presses())
        self.settle(0.1)
        self.assertEqual((len(self.sends), len(self.microphones)), (1, 1))

    def test_old_presses(self):
        self.press("talk", age=5.5)
        self.wait(lambda: not self.presses())
        self.assertIsNone(self.app.engine.talk)
        self.start_talking()
        self.press("send", age=30)  # From an earlier recording
        self.wait(lambda: not self.presses())
        self.assertEqual(self.app.engine.talk.phase, "recording")
        self.app.engine.talk.started -= 60
        self.press("send", age=30)  # Late, but from this one
        self.over()
        self.assertEqual(len(self.sends), 1)
        self.start_talking()
        self.press("interrupt", age=30)
        self.wait(lambda: not self.presses())
        self.assertEqual(self.app.engine.talk.phase, "recording")
        self.app.engine.talk.started -= 60
        self.press("interrupt", age=30)
        self.over()
        self.assertEqual((len(self.sends), self.app.status.get()), (1, "Canceled. Nothing was sent."))

    def test_an_old_interrupt_is_dropped_once_the_microphone_is_off(self):
        self.answering.clear()
        self.start_talking()
        self.app.engine.talk.started -= 60
        self.app.talk_button.invoke()
        self.wait(lambda: self.transcriptions)
        self.press("interrupt", age=30)
        self.wait(lambda: not self.presses())
        self.answering.set()
        self.over()
        self.assertEqual(len(self.sends), 1)

    def test_talk_during_a_call_does_nothing(self):
        self.fake_calls()
        self.app.engine.start()
        self.press("talk")
        self.wait(lambda: not self.presses())
        self.assertIsNone(self.app.engine.talk)
        agent_voice.show_window.assert_not_called()
        self.app.engine.stop_call()
        self.wait(lambda: self.app.engine.worker is None)


class PrivacyTests(TalkWindowTest):
    def test_nothing_private_is_logged_or_written(self):
        written = []
        original = agent_voice.write

        def write(path, data):
            written.append(json.dumps(data))
            original(path, data)

        with patch("agent_voice.write", write):
            for answers, result in (([], (0, {"started": True})), ([], (9, b"Private words")),
                                    ([http_error(500), http_error(400)], None),
                                    ([Answer(b'{"error": "Private"}')], None), ([RuntimeError("Private")], None)):
                self.answers, self.send_result = list(answers), result or self.send_result
                self.say()
                self.assertNotIn("Private", self.app.status.get())
                self.settle(0.25)
        self.assertNotIn("Hello", " ".join(written))
        for path in self.local.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"Hello", path.read_bytes(), path)
                self.assertNotIn(b"RIFF", path.read_bytes(), path)
        log = self.log.getvalue()
        for expected in ("recording started", "recording ended after", "http=500", "exit code 9", "Talk ended: sent"):
            self.assertIn(expected, log)


class TextTests(unittest.TestCase):
    def test_words_are_one_safe_line(self):
        for text, expected in (
            (" Hello\r\n  there,\tagent.\n", "Hello there, agent."), ("a\x1b[31mb\x07\x00c\x7f\x9bd", "a[31mbcd"),
            ("one\u2028two\u0085three", "one two three"), ("\u202e/\u200bclear it", "clear it"),
            ("/clear", "clear"), (" / ! #@$ /compact now", "compact now"), ("Use a/b and #3!", "Use a/b and #3!"),
            ("-- force it", "-- force it"), ("José, ça va?", "José, ça va?"), ("\ud800ok", "ok"),
            ("/[noise]", ""), ("?!", ""), ("[Music]", ""),
        ):
            self.assertEqual(talk.clean_words(text), expected, repr(text))


class AgentCheckTests(unittest.TestCase):
    def test_hc_ls_runs_without_herdr_variables(self):
        output = json.dumps({"terminals": [{"address": "t4", "agent": "codex", "state": "live", "status": "idle"}]})
        with (patch("agent_voice.subprocess.run", return_value=SimpleNamespace(stdout=output)) as run,
              patch("agent_voice.hc_program", lambda: "hc.exe"),
              patch.dict(os.environ, {"HC_TERMINAL": "t9", "hc_session": "x", "OTHER": "kept"})):
            self.assertEqual(talk.check_agent("t4"), (None, "idle"))
        self.assertEqual(run.call_args.args, (["hc.exe", "ls"],))
        environment = run.call_args.kwargs["env"]
        self.assertEqual([name for name in environment if name.upper().startswith("HC_")], [])
        self.assertEqual(environment["OTHER"], "kept")

    def test_without_hc_nothing_is_run_and_nothing_may_be_sent(self):
        with (patch("agent_voice.subprocess.run") as run,
              patch("agent_voice.hc_program", side_effect=FileNotFoundError), patch.object(talk.LOG, "warning")):
            self.assertEqual(talk.check_agent("t4"), (talk.NOT_CONFIRMED, None))
        run.assert_not_called()


class MissingHerdrTests(TalkWindowTest):
    def test_without_hc_nothing_is_said_to_be_sent(self):
        with patch("agent_voice.hc_program", side_effect=FileNotFoundError):
            self.say()  # Herdr's answer is faked, so it is the send itself that finds no hc
        self.assertIn("were not sent", self.app.status.get())
        self.assertEqual(self.sends, [])


class TranscribeTests(unittest.TestCase):
    def transcribe(self, *results, wanted=lambda: True, key="key"):
        """Return the text or problem, and how many requests were made."""
        with (patch("talk.open_without_redirects", side_effect=results) as opened,
              patch.object(talk.LOG, "warning") as warned):
            try:
                result = talk.transcribe(key, b"audio", wanted)
            except talk.TalkProblem as problem:
                result = str(problem)
        self.assertNotIn("Private", result + str(warned.mock_calls))
        return result, opened.call_count

    def test_only_network_and_server_failures_are_retried_once(self):
        for failure in (urllib.error.URLError("Private"), TimeoutError("Private"), ConnectionResetError("Private"),
                        http_error(500), http_error(503)):
            self.assertEqual(self.transcribe(failure, answer("Yes.")), ("Yes.", 2))
        result, count = self.transcribe(TimeoutError(), OSError(), answer("No."))
        self.assertEqual(count, 2)
        self.assertIn("could not be reached", result)
        for status, reason in ((401, "refused the key"), (403, "refused the key"), (429, "too many requests"), (400, "HTTP 400")):
            result, count = self.transcribe(http_error(status), answer("No."))
            self.assertEqual(count, 1)
            self.assertIn(reason, result)
        self.assertIn("HTTP 502", self.transcribe(http_error(500), http_error(502))[0])
        for body in (b"Private", b"[]", b"{}", b'{"text": null}'):
            result, count = self.transcribe(Answer(body), answer("No."))
            self.assertEqual(count, 1)
            self.assertIn("could not read", result)

    def test_an_oversized_answer_is_refused_without_reading_it_all(self):
        huge = Answer(b'{"text": "' + b"a" * 3 * talk.TRANSCRIPTION_LIMIT + b'"}')
        read = []
        huge.close = lambda: read.append(huge.tell())
        result, count = self.transcribe(huge, answer("No."))
        self.assertEqual(count, 1)
        self.assertIn("could not read", result)
        self.assertLessEqual(read[0], talk.TRANSCRIPTION_LIMIT + 65536)

    def test_a_redirect_is_refused_and_not_followed(self):
        elsewhere = test_engine.serve(self)
        service = test_engine.serve(self)
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(self.server.status)
                self.send_header("Location", f"{elsewhere.url}/taken")
                self.end_headers()

            def log_message(self, *arguments):
                pass

        service.RequestHandlerClass = Handler
        with (patch("talk.TRANSCRIPTION_URL", service.url),
              patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})):
            for status in (301, 302, 303, 307, 308):
                service.status = status
                with self.subTest(status=status), self.assertRaisesRegex(talk.TalkProblem, f"HTTP {status}"):
                    talk.transcribe("test-key", b"audio", lambda: True)
        self.assertEqual((len(requests), elsewhere.requests), (5, []))

    def test_canceled_is_not_retried_and_a_bad_key_is_not_sent(self):
        self.assertEqual(self.transcribe(TimeoutError(), answer("No."), wanted=lambda: False)[1], 1)
        for key in ("Private\n", "Privaté"):
            result, count = self.transcribe(answer("No."), key=key)
            self.assertEqual(count, 0)
            self.assertIn("invalid characters", result)

    def test_request_is_a_complete_form_with_a_wav_file(self):
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append((self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
                if len(requests) == 1:
                    self.send_error(503)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"text": "Yes."}')

            def log_message(self, *arguments):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with patch("talk.TRANSCRIPTION_URL", f"http://127.0.0.1:{server.server_port}/"):
            self.assertEqual(talk.transcribe("test-key", talk.wav(LOUD * 50), lambda: True), "Yes.")
        self.assertEqual(len(requests), 2)
        for headers, body in requests:  # The second has the same audio
            self.assertEqual(headers["Authorization"], "Bearer test-key")
            form = email.message_from_bytes(b"Content-Type: " + headers["Content-Type"].encode() + b"\r\n\r\n" + body)
            parts = {part.get_param("name", header="Content-Disposition"): part for part in form.get_payload()}
            self.assertEqual(list(parts), ["model", "response_format", "file"])
            self.assertEqual(parts["model"].get_payload(), "gpt-4o-mini-transcribe")
            self.assertEqual(parts["response_format"].get_payload(), "json")
            self.assertEqual(parts["file"].get_filename(), "speech.wav")
            start = body.index(b"RIFF")
            with wave.open(io.BytesIO(body[start:body.rindex(b"\r\n--")])) as audio:
                self.assertEqual((audio.getframerate(), audio.getnchannels(), audio.getsampwidth()), (24000, 1, 2))
                self.assertEqual(audio.readframes(10**6), LOUD * 50)


if __name__ == "__main__":
    unittest.main()
