"""Offline checks of the new window's Python side, without a window. Run with python -B -m unittest test_window."""

import base64
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_engine  # Before anything else: it removes the real keys from the environment
import agent_voice
import app as app_module
import engine as engine_module
from engine import Engine
import window


SPEAKERS = test_engine.SPEAKERS
METHODS = ["changes", "choose_voice", "clear", "interrupt", "list_microphones", "open_log", "open_memory", "press",
           "preview", "preview_failed", "preview_play", "preview_sample", "reconnect_microphone", "refresh_voices",
           "replay", "save", "show_conversation", "stop_preview", "talk", "test_key"]
UNTOUCHED = {"openai": None, "eleven": None, "voice": "one", "input": "Windows default", "output": "Windows default"}


class WindowTest(test_engine.EngineTest):
    """A Host with a real engine thread, the temporary files and local services of the engine tests."""

    def setUp(self):
        super().setUp()
        self.choice = self.local / "window.json"
        self.show_window = Mock()
        for change in (patch("agent_voice.show_window", self.show_window),
                       patch("sounddevice.query_devices", return_value=test_engine.DEVICES),
                       patch("sounddevice.query_hostapis", return_value={"name": "MME"}),
                       patch("sounddevice.RawInputStream", side_effect=AssertionError("microphone opened")),
                       patch("talk.subprocess.Popen", side_effect=AssertionError("program started")),
                       patch("window.subprocess.Popen", side_effect=AssertionError("program started")),
                       patch("window.os.startfile", side_effect=AssertionError("file opened"))):
            change.start()
            self.addCleanup(change.stop)
        self.answers = []  # Everything the page was told

    def host(self, saved=test_engine.SAVED, windows=False, load=True, make=None, wait=True):
        if saved is not None:
            test_engine.settings.save_settings(saved, self.path)
        if windows:
            os.environ.update(test_engine.WINDOWS)
        self.engines = []

        def engine(**options):
            if make is not None:
                make()
            made = Engine(test_engine.DEVICES, [{"name": "MME"}], **options)
            self.engines.append(made)
            return made

        host = window.Host(engine, choice=self.choice)
        self.destroyed = threading.Event()

        def destroy():  # As pywebview does: closing by code asks on_closing too
            if host.on_closing():
                self.destroyed.set()

        host.start(destroy)
        self.addCleanup(host.stop)
        if wait:
            self.until(lambda: host.fields.get("preview_enabled") or host.gone)
        if load:
            self.ask(host)
        return host

    def until(self, condition, timeout=5):
        deadline = time.monotonic() + timeout
        while not condition():
            self.assertLess(time.monotonic(), deadline, self.log.getvalue())
            time.sleep(0.005)

    def ask(self, host, since=None):
        answer = host.api.changes(since)
        self.answers.append(json.dumps(answer, ensure_ascii=False))
        return answer

    def state(self, host):
        return self.ask(host)["state"]

    def on_engine(self, host, function):
        """Run function(engine) on the engine thread and wait for what it returns."""
        done = threading.Event()
        result = []
        host.actions.put(lambda engine: (result.append(function(engine)), done.set()))
        self.assertTrue(done.wait(5))
        return result[0]

    def settle(self, host):
        """Wait for every action queued so far, and the events behind them."""
        self.on_engine(host, lambda engine: engine.poll())

    def event(self, host, *events):
        self.on_engine(host, lambda engine: [engine.events.put(event) for event in events] and engine.poll())

    def assert_private(self):
        told = "".join(self.answers) + self.log.getvalue()
        for secret in test_engine.SECRETS:
            self.assertNotIn(secret, told)


class ApiTests(WindowTest):
    def test_only_the_intended_calls_are_public(self):
        api = window.Api(window.Host(Mock(), choice=self.choice))
        self.assertEqual([name for name in dir(api) if not name.startswith("_")], METHODS)
        for name in METHODS:
            self.assertTrue(callable(getattr(api, name)))

    def test_bad_arguments_do_nothing(self):
        host = self.host()
        before = self.path.read_bytes()
        queued = []
        host.queue = queued.append
        junk = (None, True, 1.5, "", "x" * 2000, [], {}, ["a"], {"a": 1}, b"bytes")
        for name in METHODS:
            if name in ("changes", "clear", "interrupt", "list_microphones", "open_log", "open_memory",
                        "refresh_voices", "replay", "stop_preview", "talk"):
                for value in junk:
                    self.assertIsNone(getattr(host.api, name)(value) if name != "changes" else None)
        self.assertEqual(queued, [])  # They take no argument, so one is refused
        for value in junk:
            host.api.press(value)
            host.api.show_conversation(value if value is not True else 1, 1)
            host.api.show_conversation(False, value)
            self.assertIsNone(host.api.save(value))
            self.assertIsNone(host.api.save({**UNTOUCHED, "voice": value}) if value != "" else None)
            host.api.test_key(value, "typed-secret")
            host.api.preview(value if value != "" else 1, None, SPEAKERS)
            host.api.preview_sample(value)
            host.api.preview_play(value, "AAAA")
            host.api.preview_failed(value)
            host.api.reconnect_microphone(value, "Windows default")
            host.api.reconnect_microphone(1, value if value != "" else 1)
        for value in (True, 1.5, -1, "x" * 2000, [], {}):
            host.api.test_key("openai", value)
            self.assertIsNone(host.api.save({**UNTOUCHED, "openai": value}))
        self.assertIsNone(host.api.save({**UNTOUCHED, "extra": "x"}))
        for data in ("", "not base64!", "AAA", base64.b64encode(b"x").decode(), "A" * 2_000_000):
            host.api.preview_play(1, data)
        for click in (0, -1):
            host.api.show_conversation(False, click)
        host.api.press("start", "more")
        self.assertEqual(queued, [])
        self.assertFalse(self.choice.exists())
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_device_or_voice_must_be_in_the_list(self):
        host = self.host()
        self.until(lambda: host.fields["refresh_enabled"][1])
        before = self.path.read_bytes()
        host.api.choose_voice("elsewhere")
        request = host.api.save({**UNTOUCHED, "output": "Other speakers"})
        self.settle(host)
        self.assertEqual(self.state(host)["saved"], {"number": request, "ok": False})
        self.assertEqual(self.path.read_bytes(), before)
        host.api.save({**UNTOUCHED, "output": SPEAKERS})
        self.settle(host)
        self.assertEqual(self.on_disk()["output"], ["USB speakers", "MME"])


class EngineThreadTests(WindowTest):
    def test_actions_run_in_order_on_one_thread_and_a_failing_one_is_logged(self):
        host = self.host()
        ran = []

        def action(number):
            def run(engine):
                ran.append((number, threading.get_ident()))
                if number == 1:
                    raise RuntimeError("typed-secret")
            return run

        for number in range(20):
            host.queue(action(number))
        self.settle(host)
        self.assertEqual([number for number, _ in ran], list(range(20)))
        self.assertEqual({thread for _, thread in ran}, {host.thread.ident})
        self.assertIn("RuntimeError", self.log.getvalue())
        self.assertTrue(host.thread.is_alive())
        self.assert_private()

    def test_nothing_is_taken_before_the_page_has_loaded(self):
        with patch("agent_voice.read_agent") as read_agent:
            read_agent.return_value = None
            host = self.host(load=False)
            host.api.press("start")
            host.api.clear()
            time.sleep(0.3)
            read_agent.assert_not_called()  # So Herdr can't press Start either
            self.assertIsNone(self.engines[0].worker)
            self.assertTrue(host.actions.empty())
            self.ask(host)
            self.until(lambda: read_agent.called)

    def test_a_page_that_never_loads_closes_the_window(self):
        with patch("window.START_LIMIT", 0.1):
            host = self.host(load=False)
            self.assertTrue(self.destroyed.wait(5))
        self.assertTrue(host.timed_out)

    def test_an_ended_thread_is_told_and_the_window_can_still_close(self):
        host = self.host()
        self.assertIs(host.on_closing(), False)
        self.assertTrue(self.destroyed.wait(5))
        with patch("window.Host.serve", side_effect=KeyboardInterrupt):
            host = self.host()
            host.thread.join(5)
        answer = self.ask(host)
        self.assertTrue(answer["gone"])
        self.assertIs(host.on_closing(), True)
        self.assertFalse(self.destroyed.is_set())  # The page stays to say so
        self.assertTrue(self.engines[0].stop.is_set())  # The engine was still closed


class StartupTests(WindowTest):
    """What the page is told, and closing, while the engine is still starting or could not start."""

    def slow(self):
        """Something for make that holds the engine's start until it is released."""
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        return lambda: self.release.wait(10)

    def test_a_page_that_asks_early_gets_no_state_until_all_of_it_is_there(self):
        host = self.host({"openai_key": "saved-openai-key"}, make=self.slow(), load=False, wait=False)
        real = host.set

        def set_slowly(name, value):
            time.sleep(0.002)
            real(name, value)

        host.set = set_slowly
        started = time.monotonic()
        self.assertEqual(self.ask(host), {"starting": True, "gone": False, "closed": False})
        self.assertGreater(time.monotonic() - started, 0.8)  # It waits, rather than have the page ask nonstop
        self.release.set()
        answer = self.ask(host)
        while answer.get("starting"):
            answer = self.ask(host)
        self.assertTrue(answer["full"])
        self.assertEqual(set(answer["state"]),
                         window.ENGINE_FIELDS | {"chat_note", "setup", "preview_enabled", "has_unsent"})
        self.assertIs(answer["state"]["setup"], True)
        self.assert_private()

    def test_an_engine_that_cannot_start_is_said_at_once(self):
        def fail():
            release.wait(10)
            raise RuntimeError("typed-secret")

        release = threading.Event()
        host = self.host(make=fail, load=False, wait=False)
        threading.Timer(0.2, release.set).start()
        started = time.monotonic()
        self.assertEqual(self.ask(host), {"starting": True, "gone": True, "closed": False})
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertIs(host.on_closing(), True)
        self.assertFalse(self.destroyed.is_set())  # The page stays to say so
        self.assertIn("RuntimeError", self.log.getvalue())
        self.assert_private()

    def test_the_window_closes_while_the_engine_is_still_starting(self):
        host = self.host(make=self.slow(), load=False, wait=False)
        told = []
        waiting = threading.Thread(target=lambda: told.append(self.ask(host)), daemon=True)
        waiting.start()
        self.until(lambda: host.calls)
        self.assertIs(host.on_closing(), False)  # Held until the waiting call is answered
        self.assertTrue(self.destroyed.wait(3))
        self.assertFalse(waiting.is_alive())
        self.assertEqual(told, [{"starting": True, "gone": False, "closed": True}])
        self.assertEqual(self.engines, [])
        self.release.set()
        self.assertTrue(host.stop())
        self.assertTrue(self.engines[0].stop.is_set())  # An engine that came later was closed too

    def test_an_overtaken_click_saves_nothing(self):
        host = self.host()
        host.api.show_conversation(False, 2)
        with patch("window.save_choice", side_effect=OSError):
            self.assertEqual(host.api.show_conversation(True, 1), {"chat": 2, "shown": False})
        self.assertEqual(self.state(host)["chat_note"], "")

    def test_the_start_limit_also_counts_while_the_engine_starts_or_has_failed(self):
        def fail():
            raise RuntimeError

        for make in (self.slow(), fail):
            with patch("window.START_LIMIT", 0.1):
                host = self.host(make=make, load=False, wait=False)
                self.assertTrue(self.destroyed.wait(3))
            self.assertTrue(host.timed_out)

    def test_a_slow_engine_is_not_taken_for_a_page_that_did_not_load(self):
        with patch("window.START_LIMIT", 0.1), patch("window.WAIT", 0.05):
            host = self.host(make=self.slow(), wait=False)
            self.assertFalse(self.destroyed.wait(0.4))
            self.release.set()
            self.until(lambda: "state" in self.ask(host))
        self.assertFalse(host.timed_out)

    def test_an_engine_that_ends_while_closing_does_not_hold_the_window(self):
        host = self.host()

        def end(engine):
            self.assertIs(host.on_closing(), False)
            raise KeyboardInterrupt

        host.actions.put(end)
        self.assertTrue(self.destroyed.wait(5))
        self.assertTrue(host.gone)


class ChangeTests(WindowTest):
    def test_changes_since_a_number_and_the_full_state(self):
        host = self.host()
        self.until(lambda: host.fields["refresh_enabled"][1])
        first = self.ask(host)
        self.assertTrue(first["full"])
        self.assertTrue(first["state"]["setup"] is False)
        self.assertEqual(set(first["state"]) - window.ENGINE_FIELDS,
                         {"chat_note", "setup", "preview_enabled", "has_unsent"})
        self.assertNotIn("reply", first["state"])
        self.assertNotIn("memory_note", first["state"])
        self.event(host, ("meter", 0.1), ("meter", 0.5))
        answer = self.ask(host, first["number"])
        self.assertEqual((answer["full"], answer["state"]), (False, {"meter": 0.5}))  # Meter changes are merged
        for unknown in (answer["number"] + 100, -1, "3", True):
            self.assertTrue(self.ask(host, unknown)["full"])
        self.on_engine(host, Engine.clear_conversation)
        self.assertTrue(self.ask(host, answer["number"])["full"])  # Too old: something was removed

    def test_a_call_waits_for_a_change(self):
        host = self.host()
        self.until(lambda: host.fields["refresh_enabled"][1])
        number = self.ask(host)["number"]
        started = time.monotonic()
        self.assertEqual(self.ask(host, number)["state"], {})
        self.assertGreater(time.monotonic() - started, 0.8)
        threading.Timer(0.2, lambda: host.set("meter", 0.9)).start()
        started = time.monotonic()
        self.assertEqual(self.ask(host, number)["state"], {"meter": 0.9})
        self.assertLess(time.monotonic() - started, 0.8)

    def test_entries_arrive_grow_and_drop_off(self):
        host = self.host()
        self.event(host, ("said", "Hello"), ("reply_start", None), ("text", "Hi "))
        answer = self.ask(host)
        self.assertEqual([(entry["who"], entry["text"]) for entry in answer["entries"]],
                         [("you", "Hello"), ("assistant", "Hi ")])
        self.event(host, ("text", "there."))
        later = self.ask(host, answer["number"])
        self.assertEqual([entry["text"] for entry in later["entries"]], ["Hi there."])
        self.on_engine(host, lambda engine: [engine.add_entry("you", "x") for _ in range(200)])
        last = self.ask(host, later["number"])
        self.assertEqual((last["first"], len(last["entries"])), (3, 200))
        self.on_engine(host, Engine.clear_conversation)
        cleared = self.ask(host, last["number"])
        self.assertEqual((cleared["full"], cleared["entries"], cleared["first"]), (True, [], 203))


class KeyTests(WindowTest):
    def test_untouched_typed_and_removed_keys(self):
        host = self.host({**test_engine.SAVED, "keys_confirmed": True}, windows=True)

        def save(**fields):
            request = host.api.save({**UNTOUCHED, **fields})
            self.settle(host)
            self.assertEqual(self.state(host)["saved"], {"number": request, "ok": True})
            return self.on_disk()["openai_key"], self.on_disk()["eleven_key"]

        self.assertEqual(save(), ("saved-openai-key", "saved-eleven-key"))
        self.assertEqual(save(openai=" typed-secret "), ("typed-secret", "saved-eleven-key"))
        self.assertEqual(save(openai=""), ("", "saved-eleven-key"))
        self.assertEqual(self.engines[0].key("openai"), "windows-openai-key")
        self.assertEqual(save(eleven=""), ("", ""))  # The Windows key is never copied into the file
        self.assertEqual(save(), ("", ""))
        state = self.ask(host)["state"]
        self.assertEqual(state["keys"]["openai"]["source"], "windows")
        self.assertEqual(state["saved_keys"], {"openai": False, "eleven": False})
        self.assert_private()

    def test_testing_each_case(self):
        host = self.host()
        seen = self.service.requests

        def test(value):
            del seen[:]
            host.api.test_key("openai", value)
            self.settle(host)
            self.until(lambda: not host.fields["openai_test"][1].endswith("Testing…")
                       and host.fields["openai_test"][1] != "")
            self.settle(host)
            sent = [headers["Authorization"] for path, headers in seen if path == "/v1/models"]
            return host.fields["openai_test"][1], sent

        self.assertEqual(test(None), ("OpenAI: The key works.", ["Bearer saved-openai-key"]))
        self.assertEqual(test("typed-secret"), ("OpenAI: The key works.", ["Bearer typed-secret"]))
        self.assertEqual(test(""), ("OpenAI: No key entered.", []))
        os.environ.update(test_engine.WINDOWS)
        host.api.test_key("openai", "")
        self.until(lambda: any(headers["Authorization"] == "Bearer windows-openai-key" for _, headers in seen))
        self.assertEqual(host.fields["eleven_test"][1], "")
        self.ask(host)
        self.assert_private()

    def test_preview_reads_the_key_in_use_after_save_and_never_shows_it(self):
        speakers = test_engine.Speakers(self)
        host = self.host()
        asked = []

        def sample(key, voice_id):
            asked.append(key)
            return b"mp3-bytes"

        with patch("engine.preview_sample", sample):
            for value in (None, "typed-secret"):
                host.api.preview("one", value, SPEAKERS)
                self.until(lambda: host.fields["preview"][1]["stage"] == "sample")
                number = host.fields["preview"][1]["number"]
                self.assertEqual(base64.b64decode(host.api.preview_sample(number)), b"mp3-bytes")
                self.assertIsNone(host.api.preview_sample(number + 1))
                self.assertNotIn("mp3", json.dumps(self.ask(host)))
                host.api.preview_play(number, base64.b64encode(b"\1\0" * 960).decode())
                self.until(lambda: host.fields["preview"][1]["stage"] == "idle")
                self.assertIsNone(host.api.preview_sample(number))
            self.assertEqual(asked, ["saved-eleven-key", "typed-secret"])
            self.assertEqual(bytes(speakers.streams[-1].played), b"\1\0" * 960)
            host.api.preview("one", "", SPEAKERS)
            self.until(lambda: host.fields["preview_note"][1] == "No key entered.")
        self.ask(host)
        self.assert_private()

    def test_a_typed_key_is_not_logged_even_when_saving_it_fails(self):
        host = self.host()
        for failure in (OSError("typed-secret"), RuntimeError("typed-secret")):
            with patch("engine.save_settings", side_effect=failure):
                request = host.api.save({**UNTOUCHED, "openai": "typed-secret"})
                self.settle(host)
            self.assertEqual(self.state(host)["saved"], {"number": request, "ok": False})
        with patch.object(host, "save", side_effect=RuntimeError("typed-secret")):
            self.assertIsNone(host.api.save({**UNTOUCHED, "openai": "typed-secret"}))
        self.assertIn("RuntimeError", self.log.getvalue())
        self.assert_private()

    def test_setup_is_wanted_while_a_key_is_missing(self):
        self.assertIs(self.state(self.host({"openai_key": "saved-openai-key"}))["setup"], True)
        host = self.host({})
        host.api.press("start")
        self.settle(host)
        state = self.state(host)
        self.assertEqual((state["settings_wanted"], state["settings_status"]),
                         (1, "Enter both API keys and click Save settings."))


class ClosingTests(WindowTest):
    def test_the_window_is_held_until_the_call_has_ended_and_a_second_click_changes_nothing(self):
        host = self.host()
        release = threading.Event()
        self.addCleanup(release.set)

        def run(engine):
            def call(config):
                release.wait(10)
                engine.events.put(("ended", None))

            engine.run = call
            engine.start()

        self.on_engine(host, run)
        self.assertIs(host.on_closing(), False)
        engine = self.engines[0]
        self.until(lambda: engine.close_by is not None)
        close_by = engine.close_by
        self.assertIs(host.on_closing(), False)
        time.sleep(0.3)
        self.assertFalse(self.destroyed.is_set())
        self.assertTrue(engine.stop.is_set())
        self.assertEqual(engine.close_by, close_by)
        self.assertEqual(self.state(host)["phase"], "stopping")
        host.api.press("start")  # Nothing is taken while closing
        release.set()
        self.assertTrue(self.destroyed.wait(5))
        self.assertIsNone(engine.worker)
        self.assertTrue(self.ask(host)["closed"])
        self.assertIs(host.on_closing(), True)
        self.assertTrue(host.stop())

    def test_the_window_waits_for_calls_being_answered(self):
        host = self.host()
        number = self.ask(host)["number"]
        waiting = threading.Thread(target=self.ask, args=(host, number), daemon=True)
        waiting.start()
        host.on_closing()
        self.assertTrue(self.destroyed.wait(5))
        self.assertFalse(waiting.is_alive())


class MainButtonTests(WindowTest):
    def test_a_second_click_does_not_do_the_opposite(self):
        host = self.host()
        engine = self.engines[0]
        start, stop, send = Mock(), Mock(), Mock()
        engine.start, engine.stop_call, engine.send_talk = start, stop, send
        engine.talk_ended = time.monotonic()
        host.api.press("start")  # The second click of a Send
        self.settle(host)
        start.assert_not_called()
        engine.talk_ended = float("-inf")
        host.api.press("start")
        self.settle(host)
        start.assert_called_once_with()
        engine.started_at = time.monotonic()
        host.api.press("end")
        self.settle(host)
        stop.assert_not_called()
        engine.started_at -= engine_module.DOUBLE_CLICK
        host.api.press("end")
        host.api.press("send")
        self.settle(host)
        stop.assert_called_once_with()
        send.assert_called_once_with()


class ChoiceTests(WindowTest):
    def test_missing_remembered_and_unreadable(self):
        self.assertIs(window.load_choice(self.choice), True)
        for shown in (False, True):
            window.save_choice(self.choice, shown)
            self.assertIs(window.load_choice(self.choice), shown)
            self.assertEqual(json.loads(self.choice.read_bytes()), {"show_conversation": shown})
        self.assertEqual(list(self.local.glob("*.tmp")), [])
        for content in ("", "true", "[]", "{}", '{"show_conversation": 1}', '{"show_conversation": "true"}',
                        '{"show_conversation": true, "other": 1}', '{"show_conversation": null}', "{", "\xff" * 3):
            self.choice.write_text(content, encoding="latin-1")
            with self.subTest(content=content):
                self.assertIs(window.load_choice(self.choice), False)
        self.choice.unlink()
        self.choice.mkdir()
        self.assertIs(window.load_choice(self.choice), False)

    def test_the_choice_is_kept_for_the_next_window(self):
        host = self.host()
        self.assertIs(self.ask(host)["shown"], True)
        self.assertEqual(host.api.show_conversation(False, 1), {"chat": 1, "shown": False})
        self.assertIs(self.ask(self.host())["shown"], False)

    def test_an_unsaved_choice_still_applies_and_says_so(self):
        host = self.host()
        with patch("window.save_choice", side_effect=OSError):
            host.api.show_conversation(False, 1)
        answer = self.ask(host)
        self.assertFalse(answer["shown"])
        self.assertIn("won't be remembered", answer["state"]["chat_note"])
        host.api.show_conversation(True, 2)
        self.assertEqual(self.state(host)["chat_note"], "")

    def test_an_overtaken_click_changes_nothing(self):
        host = self.host()
        self.assertEqual(host.api.show_conversation(False, 3), {"chat": 3, "shown": False})
        self.assertEqual(host.api.show_conversation(True, 2), {"chat": 3, "shown": False})
        self.assertIs(self.ask(host)["shown"], False)
        self.assertIs(window.load_choice(self.choice), False)
        self.assertEqual(host.api.show_conversation(False, 3), {"chat": 3, "shown": False})  # Asked again

    def test_hiding_does_not_wait_for_an_earlier_choice_to_be_saved(self):
        host = self.host()
        saving, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        real = window.save_choice

        def slowly(path, shown):
            if not saving.is_set():
                saving.set()
                release.wait(10)
            real(path, shown)

        with patch("window.save_choice", slowly):
            clicks = [threading.Thread(target=host.api.show_conversation, args=click, daemon=True)
                      for click in ((True, 1), (False, 2))]
            clicks[0].start()
            self.assertTrue(saving.wait(5))
            clicks[1].start()
            self.until(lambda: host.chat == 2)
            answer = self.ask(host)
            self.assertEqual((answer["chat"], answer["shown"]), (2, False))
            release.set()
            for click in clicks:
                click.join(5)
        self.assertIs(window.load_choice(self.choice), False)

    def test_any_failure_to_save_the_choice_is_said(self):
        host = self.host()
        with patch("window.save_choice", side_effect=RuntimeError):
            self.assertEqual(host.api.show_conversation(False, 1), {"chat": 1, "shown": False})
        self.assertIn("won't be remembered", self.state(host)["chat_note"])


class HiddenTests(WindowTest):
    PRIVATE = "private-words"

    def arrive(self, host, tag):
        """Everything that can quote what was said."""
        def arrive(engine):
            for event in (("said", f"{self.PRIVATE} said {tag}"), ("reply_start", None),
                          ("text", f"{self.PRIVATE} reply {tag}"), ("memory", f"Remembered: {self.PRIVATE} {tag}")):
                engine.events.put(event)
            engine.poll()
            engine.agent = {"terminal": "t4", "name": "Lead"}
            engine.talk = Mock(phase="writing", terminal="t4")
            engine.talk_event("ended", ("Not sent.", f"{self.PRIVATE} unsent {tag}", False))
            engine.waiting = f"{self.PRIVATE} agent {tag}"
            with patch("engine.Reading"):
                engine.read_next()
            engine.reading = engine.agent = None

        with patch("agent_voice.read_agent", side_effect=OSError):  # So the pretend agent stays
            self.on_engine(host, arrive)

    def test_no_text_in_any_answer_while_hidden_and_all_of_it_when_shown(self):
        host = self.host()
        self.arrive(host, "before")
        self.assertIn(self.PRIVATE, json.dumps(self.ask(host)))
        number = self.ask(host)["number"]
        host.api.show_conversation(False, 1)
        del self.answers[:]
        for since in (None, number, 0):
            answer = self.ask(host, since)
            self.assertEqual((answer["shown"], answer["entries"]), (False, []))
        self.assertEqual((answer["state"]["unsent"], answer["state"]["has_unsent"], answer["state"]["memory_changes"]),
                         ("", True, "Memory changed."))
        self.arrive(host, "during")
        answer = self.ask(host, answer["number"])
        self.ask(host)
        self.assertNotIn(self.PRIVATE, "".join(self.answers))
        self.assertIsNone(host.api.show_conversation("yes", 2))
        self.event(host, ("memory", "Memory is 90% full. Click Open memory to trim it."))
        self.assertEqual(self.state(host)["memory_warnings"], "Memory is 90% full. Click Open memory to trim it.")
        self.assertNotIn(self.PRIVATE, "".join(self.answers))
        self.event(host, ("memory", f"Remembered: {self.PRIVATE} last"))
        host.api.show_conversation(True, 2)
        shown = json.dumps(self.ask(host))
        for words in ("said before", "reply before", "agent before", "said during", "reply during", "agent during",
                      "unsent during"):
            self.assertIn(f"{self.PRIVATE} {words}", shown)
        self.assertIn(f"Remembered: {self.PRIVATE} last", shown)
        self.assertNotIn(self.PRIVATE, self.log.getvalue())

    def test_a_waiting_call_gets_no_text_once_hidden(self):
        host = self.host()
        self.until(lambda: host.fields["refresh_enabled"][1])
        number = self.ask(host)["number"]
        threading.Timer(0.2, lambda: host.api.show_conversation(False, 1)).start()
        self.ask(host, number)
        self.arrive(host, "after")
        self.ask(host, number)
        self.assertNotIn(self.PRIVATE, self.answers[-1] + self.answers[-2])


class MicrophoneTests(WindowTest):
    MICROPHONE = [{"name": "USB mic", "hostapi": 0, "max_input_channels": 1, "max_output_channels": 0}]

    def listed(self, host, request):
        self.until(lambda: host.fields.get("microphones", (0, {"request": 0}))[1]["request"] == request)
        return host.fields["microphones"][1]

    def test_only_a_listed_microphone_of_the_newest_list_is_used(self):
        host = self.host()
        host.api.list_microphones()
        self.assertIn("only be reconnected during a call", self.listed(host, 1)["problem"])
        engine = self.engines[0]
        engine.microphone_token = lambda: 7
        reconnect = engine.reconnect_microphone = Mock()

        def devices(*index):
            return self.MICROPHONE

        with patch("sounddevice.query_devices", devices):
            host.api.list_microphones()
            listed = self.listed(host, 2)
        self.assertEqual(listed, {"request": 2, "labels": ["Windows default", "USB mic (0)"], "problem": ""})
        host.api.reconnect_microphone(1, "USB mic (0)")
        host.api.reconnect_microphone(2, "Another mic")
        self.settle(host)
        reconnect.assert_not_called()
        host.api.reconnect_microphone(2, "USB mic (0)")
        host.api.reconnect_microphone(2, "Windows default")
        self.settle(host)
        self.assertEqual([item.args for item in reconnect.call_args_list], [(7, (0, ["USB mic", "MME"])), (7, None)])

    def test_a_failed_listing_is_said(self):
        import sounddevice

        host = self.host()
        self.engines[0].microphone_token = lambda: 1
        with patch("sounddevice.query_devices", side_effect=sounddevice.PortAudioError):
            host.api.list_microphones()
            self.assertIn("could not be listed", self.listed(host, 1)["problem"])

    def test_memory_is_opened_in_notepad_by_its_full_path(self):
        host = self.host()
        with patch("window.subprocess.Popen") as opened:
            host.api.open_memory()
            self.settle(host)
        program, file = opened.call_args.args[0]
        self.assertEqual(program, str(Path(os.environ["SystemRoot"]) / "System32" / "notepad.exe"))
        self.assertTrue(Path(program).is_absolute())
        self.assertEqual(file, str(self.local / "memories.md"))

    def test_a_file_that_cannot_be_opened_is_said(self):
        host = self.host()
        with patch("window.os.startfile", side_effect=OSError):
            host.api.open_log()
            self.settle(host)
        self.assertEqual(self.state(host)["message"], {"number": 1, "text": "The local diagnostic log is unavailable."})
        with patch("window.subprocess.Popen", side_effect=OSError):
            host.api.open_memory()
            self.settle(host)
        self.assertEqual(self.state(host)["message"], {"number": 2, "text": "The memory file could not be opened."})


class Events(list):
    def __iadd__(self, handler):
        self.append(handler)
        return self


class StartingTests(WindowTest):
    """window.run with a stand-in for pywebview."""

    def run_window(self, start):
        view = SimpleNamespace(events=SimpleNamespace(closing=Events()), destroy=Mock())
        webview = SimpleNamespace(create_window=Mock(return_value=view), start=Mock())
        webview.start.side_effect = lambda **options: start(webview.create_window.call_args.kwargs["js_api"])
        with patch.dict(sys.modules, {"webview": webview}), patch("window.CHOICE", self.choice):
            window.run(test_engine.DEVICES, [{"name": "MME"}], {}, True)
        return webview, view

    def test_the_page_is_a_local_file_without_a_server_or_developer_tools(self):
        webview, view = self.run_window(lambda api: api.changes(None))
        title, address = webview.create_window.call_args.args
        self.assertEqual((title, address), ("Workspace Voice", window.PAGE.as_uri()))
        self.assertTrue(address.startswith("file:///"))
        self.assertEqual(webview.start.call_args.kwargs,
                         {"gui": "edgechromium", "http_server": False, "debug": False, "private_mode": True})
        self.assertEqual(len(view.events.closing), 1)

    def test_a_failed_start_stops_the_engine_before_saying_so(self):
        def fail(api):
            raise RuntimeError("no window")

        before = threading.active_count()
        with self.assertRaises(window.StartFailed), patch("window.Host.close_window") as destroy:
            self.run_window(fail)
        destroy.assert_not_called()  # There is no window, and pywebview would wait for one to appear
        self.assertLessEqual(threading.active_count(), before + 2)  # The voice list may still be on its way

        def fail_later(api):
            api.changes(None)
            raise RuntimeError("crashed")

        self.run_window(fail_later)  # It did start, so the classic window does not follow
        self.assertIn("RuntimeError", self.log.getvalue())


class ChoosingTests(unittest.TestCase):
    def open(self, arguments=(), available=True, failure=None):
        with (patch("app.configure_logging", return_value=False), patch("app.install_hooks"),
              patch("app.device_label"), patch("sounddevice.query_devices"), patch("sounddevice.query_hostapis"),
              patch("sys.argv", ["app.py", *arguments]), patch("window.available", return_value=available),
              patch("window.run", side_effect=failure) as new, patch("classic.run") as old):
            app_module.open_window()
        return new.call_count, old.call_count

    def test_which_window_opens(self):
        self.assertEqual(self.open(), (1, 0))
        self.assertEqual(self.open(["--classic"]), (0, 1))
        self.assertEqual(self.open(["--keep-agent", "--classic"]), (0, 1))
        self.assertEqual(self.open(available=False), (0, 1))
        self.assertEqual(self.open(failure=window.StartFailed), (1, 1))

    def test_failed_device_listing_is_said_plainly(self):
        import sounddevice

        with (patch("app.configure_logging", return_value=False), patch("app.install_hooks"),
              patch("sounddevice.query_devices", side_effect=sounddevice.PortAudioError),
              patch("app.show_error") as error, patch("classic.run") as old, patch("window.run") as new):
            app_module.open_window()
        error.assert_called_once_with("Windows audio devices could not be listed.")
        old.assert_not_called()
        new.assert_not_called()

    def test_the_new_window_needs_pywebview_and_webview2(self):
        for module, installed, expected in ((SimpleNamespace(), True, True), (SimpleNamespace(), False, False),
                                            (None, True, False)):
            with patch.dict(sys.modules, {"webview": module}), \
                    patch("window.webview2_installed", return_value=installed):
                self.assertIs(window.available(), expected)


class FindingTests(unittest.TestCase):
    def test_either_window_and_nothing_else(self):
        for title, class_name, expected in (
            ("Workspace Voice", "TkTopLevel", True), ("Workspace Voice", "WindowsForms10.Window.8.app.0.1_r3_ad1", True),
            ("Workspace Voice", "Chrome_WidgetWin_1", False), ("Workspace Voice", "CabinetWClass", False),
            ("Workspace Voice - Notepad", "TkTopLevel", False), ("Other", "WindowsForms10.Window.8", False),
        ):
            self.assertIs(agent_voice.is_app_window(title, class_name), expected, (title, class_name))

    def test_only_a_visible_or_minimized_window_is_found(self):
        windows = {1: ("Workspace Voice", "Chrome_WidgetWin_1", True), 2: ("Workspace Voice", "TkTopLevel", False),
                   3: ("Workspace Voice", "WindowsForms10.Window.8", True), 4: ("Workspace Voice", "TkTopLevel", True)}

        def enum(callback, parameter):
            for handle in windows:
                if not callback(handle, parameter):
                    break

        def text(index):
            def get(handle, buffer, size):
                buffer.value = windows[handle][index]
            return get

        user = SimpleNamespace(EnumWindows=enum, IsWindowVisible=lambda handle: windows[handle][2],
                               GetWindowTextW=text(0), GetClassNameW=text(1))
        self.assertEqual(agent_voice.find_window(user), 3)
        del windows[3], windows[4]
        self.assertIsNone(agent_voice.find_window(user))


if __name__ == "__main__":
    unittest.main()
