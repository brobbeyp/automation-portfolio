"""Offline agent voice checks. Run with python -B -m unittest test_agent_voice."""

import base64
import ctypes
import gc
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from uuid import uuid4

import agent_voice
import app as app_module
from classic import App
import engine as engine_module
from memory import MemoryStore
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve


HERE = Path(__file__).resolve().parent
POWERSHELL = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"


def find_hook():
    """Return the speak.ps1 to test: a given one, or this repo's. Never an older one, which uses the network."""
    path = Path(os.getenv("WORKSPACE_VOICE_HOOK") or HERE / "herdr/speak.ps1")
    return path if path.is_file() and "WORKSPACE_VOICE_MUTEX" in path.read_text(encoding="utf-8") else None


HOOK = find_hook()


class AgentVoiceTest(unittest.TestCase):
    """Uses a temporary folder and a mutex name of its own, never the real ones."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.local = Path(folder.name)
        self.folder = self.local / "WorkspaceVoice/agent-voice"
        self.folder.mkdir(parents=True)
        self.mutex = rf"Local\WorkspaceVoiceTest-{uuid4().hex}"
        self.environment = {**os.environ, "LOCALAPPDATA": str(self.local), "WORKSPACE_VOICE_MUTEX": self.mutex}
        for change in (patch("agent_voice.FOLDER", self.folder), patch("agent_voice.MUTEX", self.mutex),
                       patch("agent_voice.start_app"), patch("agent_voice.list_terminals", side_effect=OSError),
                       patch("agent_voice.show_window")):  # It would find the real app's window
            change.start()
            self.addCleanup(change.stop)

    def reply(self, text, terminal="t4", age=0):
        path = self.folder / f"reply-{uuid4().hex}.json"
        path.write_text(json.dumps({"terminal": terminal, "text": text}), encoding="utf-8")
        os.utime(path, ns=(time.time_ns() - age * 10**9,) * 2)
        return path

    def replies(self):
        return list(self.folder.glob("reply-*"))

    def press(self, button, terminal="t4", age=0.0):
        """Leave a press as Herdr would, whether or not the agent is on."""
        agent_voice.write(self.folder / f"press-{uuid4().hex}.json",
                          {"terminal": terminal, "button": button, "time": time.time() - age})

    def presses(self):
        return list(self.folder.glob("press-*"))

    def controls(self):
        """Return the names of the call buttons that Herdr shows as working, or None without the file.
        Talk and Send are checked in test_talk."""
        try:
            controls = json.loads((self.folder / "controls.json").read_bytes())
        except FileNotFoundError:
            return None
        self.assertEqual(list(controls), ["start", "stop", "interrupt", "replay", "talk", "send"])
        self.assertIs(controls["send"], False)
        return [name for name, enabled in controls.items() if enabled is True and name != "talk"]


class SpeechTextTests(unittest.TestCase):
    def check(self, markdown, expected):
        self.assertEqual(agent_voice.speech_text(markdown), expected)

    def test_code_tables_and_addresses_are_dropped(self):
        self.check("Before\n\n```python\nprint('no')\n```\n\nAfter", "Before. After.")
        self.check("Before\n~~~~\n```\n~~~\nno\n~~~~\nAfter", "Before. After.")
        self.check("- Step\n  ```\n  no\n  ```\n- Next", "Step. Next.")
        self.check("Unclosed\n```\nno", "Unclosed.")
        self.check("Costs:\n\n| A | B |\n|---|:-:|\n| 1 | 2 |\n\nDone", "Costs: Done.")
        self.check("A | B\n--- | ---\n1 | 2\n\nDone", "Done.")
        self.check("See [the guide](https://example.com/a_(b)) or https://example.com/x_y_z.", "See the guide or.")
        self.check("Go to <https://example.com> (www.example.com/a) now", "Go to now.")
        self.check("[a][1] and ![chart](c.png)\n\n[1]: https://example.com", "a and chart.")
        self.check("In [[Current Focus]] and [[Life Dashboard|the dashboard]]", "In Current Focus and the dashboard.")

    def test_marks_are_removed_and_code_words_kept(self):
        self.check("**Bold *both* words**, _soft_, ~~old~~ and `__init__`", "Bold both words, soft, old and __init__.")
        self.check("Keep snake_case_name and 2 * 3 * 4", "Keep snake_case_name and 2 * 3 * 4.")
        self.check(r"A literal \*star\* and `a*b*c`", "A literal *star* and a*b*c.")
        self.check("Uses ```one line``` here", "Uses one line here.")

    def test_headings_and_bullets_end_as_sentences(self):
        self.check("## Result ##\nIt works\nas planned\n---\n- first,\n- [x] second!\n  still second\n1. third\n> quoted",
                   "Result. It works as planned. first. second! still second. 1. third quoted.")
        self.check("**Title:**\n* “Yes.”", "Title: “Yes.”")

    def test_nothing_left_is_empty(self):
        for text in ("", "```\ncode\n```", "https://example.com", "---\n\n| a |\n|---|\n| b |", "**  **"):
            self.assertEqual(agent_voice.speech_text(text), "", text)

    def test_long_text_is_read_in_full(self):
        lines = [f"Item {number} on this long list costs {number}." for number in range(500)]
        self.check("\n".join(f"- {line}" for line in lines), " ".join(lines))
        self.check(" ".join(lines), " ".join(lines))

    def test_awkward_text_is_quick(self):
        started = time.monotonic()
        for awkward in ("*" * 50000, "`" * 50000, "[" * 50000, "_a" * 25000, " " * 50000 + "x", "|-" * 25000,
                        "# " + "a " * 25000, "(" * 50000):
            agent_voice.speech_text(awkward)
        self.assertLess(time.monotonic() - started, 5)

    def test_pieces_do_not_end_at_abbreviations(self):
        for text in ("Ask Dr. Smith. ", "See No. 5. ", "Use tools, e.g. this. ", "Ask (Mrs. Lee). ", "One vs. two. "):
            self.assertEqual(list(agent_voice.speech_pieces(text)), [text], text)

    def test_pieces_are_short_and_keep_every_word(self):
        text = "Ask Dr. Smith. Then wait! " + "word " * 100 + "end."
        pieces = list(agent_voice.speech_pieces(text))
        self.assertEqual(pieces[:2], ["Ask Dr. Smith. ", "Then wait! "])
        self.assertEqual("".join(pieces), text + " ")
        self.assertLessEqual(max(map(len, pieces)), 151)


class SelectionTests(AgentVoiceTest):
    def test_on_switch_and_off(self):
        self.reply("old")
        self.assertEqual(agent_voice.main(["toggle", "t4", "José’s  “lead”\n"]), 0)
        self.assertEqual(agent_voice.read_agent(), {"terminal": "t4", "name": "José’s “lead”"})
        self.assertEqual(self.replies(), [])
        agent_voice.start_app.assert_called_once()
        running = patch("agent_voice.app_running", return_value=True)
        running.start()
        self.addCleanup(running.stop)
        self.assertEqual(agent_voice.main(["toggle", "t1b", ""]), 0)
        self.assertEqual(agent_voice.read_agent(), {"terminal": "t1b", "name": "t1b"})
        self.assertFalse(agent_voice.turn_off("t4"))
        self.assertIsNotNone(agent_voice.read_agent())
        self.press("start")
        agent_voice.publish_controls({"start": True})
        agent_voice.turn_on("t5", "")
        self.assertEqual([path.name for path in self.folder.iterdir()], ["agent.json"])
        self.press("start", "t5")
        self.reply("old")
        agent_voice.publish_controls({"start": True})
        self.assertEqual(agent_voice.main(["toggle", "t5", ""]), 0)
        self.assertEqual(list(self.folder.iterdir()), [])
        agent_voice.start_app.assert_called_once()

    def test_first_click_after_a_crash_turns_on(self):
        agent_voice.turn_on("t4", "Lead")  # Left behind: no app is running
        self.assertEqual(agent_voice.main(["toggle", "t4", "Lead"]), 0)
        self.assertEqual(agent_voice.read_agent()["terminal"], "t4")
        self.assertEqual(agent_voice.start_app.call_count, 2)

    def test_bad_requests_change_nothing(self):
        with patch("sys.stderr"):
            for arguments in (["toggle", "vps/t7", "x"], ["toggle", "../t4", "x"], ["toggle", "t4\n", "x"],
                              ["toggle", "t4"], [], ["what"], ["what", "t4", "x"]):
                self.assertEqual(agent_voice.main(arguments), 1, arguments)
        self.assertEqual(list(self.folder.iterdir()), [])
        agent_voice.start_app.assert_not_called()

    def test_failed_start_turns_off_again(self):
        agent_voice.start_app.side_effect = FileNotFoundError
        with patch("sys.stderr"):
            self.assertEqual(agent_voice.main(["toggle", "t4", "Lead"]), 1)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_damaged_agent_file_is_off(self):
        for text in ("", "[]", '{"terminal": 4, "name": "x"}', '{"terminal": "t4"}', '{"terminal": "vps/t4", "name": ""}'):
            (self.folder / "agent.json").write_text(text)
            self.assertIsNone(agent_voice.read_agent(), text)

    def test_change_waits_for_a_reader(self):
        agent_voice.turn_on("t4", "Lead")
        reader = open(self.folder / "agent.json")
        threading.Timer(0.1, reader.close).start()
        agent_voice.turn_on("t5", "Other")
        self.assertEqual(agent_voice.read_agent()["terminal"], "t5")

    def test_newest_reply_is_taken_and_all_are_deleted(self):
        self.reply("older", age=2)
        self.reply("newest", age=1)
        self.reply("other", terminal="t5")
        for damaged in (b"{", b"\xff\xfe", b"[]", b'{"terminal": "t4", "text": 5}'):
            (self.folder / f"reply-{uuid4().hex}.json").write_bytes(damaged)
        partial = self.folder / "reply-1.tmp"
        partial.write_text("{")
        self.assertEqual(agent_voice.take_replies("t4"), "newest")
        self.assertEqual(self.replies(), [partial])
        self.assertIsNone(agent_voice.take_replies("t4"))
        self.reply("while off")
        self.assertIsNone(agent_voice.take_replies(None))
        self.assertEqual(self.replies(), [partial])

    def test_reply_that_cannot_be_deleted_yet_is_read_once_later(self):
        path = self.reply("busy")
        with open(path):
            self.assertIsNone(agent_voice.take_replies("t4"))
        self.assertEqual(agent_voice.take_replies("t4"), "busy")

    def test_agent_check_needs_a_clear_answer(self):
        def answer(**changes):
            return json.dumps({"terminals": [{"address": "t4", "agent": "claude-code", "state": "live", **changes}]}).encode()

        for output, gone in ((answer(), False), (answer(agent="pwsh.exe"), True), (answer(state="exited"), True),
                             (answer(address="t5"), True), (b"", False), (b"[]", False), (b'{"terminals": null}', False)):
            with patch("agent_voice.list_terminals", return_value=output):
                self.assertEqual(agent_voice.agent_gone("t4"), gone, output)
        for agent in ("claude-code", "antigravity", "codex", "gemini", "gemini-cli"):
            for state, gone in (("live", False), ("exited", True), (None, True)):
                with patch("agent_voice.list_terminals", return_value=answer(agent=agent, state=state)):
                    self.assertEqual(agent_voice.agent_gone("t4"), gone, (agent, state))
        for agent in ("pwsh.exe", "opencode", "", None):
            with patch("agent_voice.list_terminals", return_value=answer(agent=agent)):
                self.assertTrue(agent_voice.agent_gone("t4"), agent)
        with patch("agent_voice.list_terminals", return_value=b'{"terminals": [{"address": "t4"}]}'):
            self.assertTrue(agent_voice.agent_gone("t4"))
        for error in (OSError, subprocess.TimeoutExpired("hc", 8), subprocess.CalledProcessError(1, "hc")):
            with patch("agent_voice.list_terminals", side_effect=error):
                self.assertFalse(agent_voice.agent_gone("t4"))


class ProgramTests(unittest.TestCase):
    """Which hc.exe and Notepad are started. The current folder is often a downloaded repo, so never from there."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.current = self.root / "repo"
        self.put("repo", "hc.exe", "hc.cmd", "hc.bat")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.current)
        change = patch.dict(os.environ, {"PATH": "", "LOCALAPPDATA": str(self.root / "local")})
        change.start()
        self.addCleanup(change.stop)
        # Claude Code sets this in its own shells, and it hides the problem
        os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)

    def put(self, folder, *names):
        (self.root / folder).mkdir(parents=True, exist_ok=True)
        for name in names:
            (self.root / folder / name).write_bytes(b"")
        return self.root / folder

    def path(self, *entries):
        os.environ["PATH"] = os.pathsep.join(map(str, entries))

    def test_a_program_in_the_current_folder_is_never_chosen(self):
        for entries in ((), ("",), (".",), ("", ".", self.root / "nowhere")):
            self.path(*entries)
            with self.subTest(entries=entries), self.assertRaises(FileNotFoundError):
                agent_voice.hc_program()
        found = self.put("tools", "hc.exe") / "hc.exe"
        self.path("", ".", self.root / "tools")
        self.assertEqual(agent_voice.hc_program(), str(found))
        installed = self.put("local/Programs/herdr-core", "hc.exe") / "hc.exe"
        self.assertEqual(agent_voice.hc_program(), str(installed))  # Before any on PATH
        self.path()
        self.assertEqual(agent_voice.hc_program(), str(installed))

    def test_relative_entries_and_batch_files_are_skipped(self):
        self.put("repo/bin", "hc.exe")
        batch = self.put("batch", "hc.cmd", "hc.bat", "hc")
        (self.root / "folder/hc.exe").mkdir(parents=True)  # Not a file
        entries = ["bin", r".\bin", "..\\repo", self.current.drive + "bin", str(self.current)[2:], batch, self.root / "folder"]
        self.path(*entries)
        with self.assertRaises(FileNotFoundError):
            agent_voice.hc_program()
        found = self.put("with spaces", "hc.exe") / "hc.exe"
        self.path(*entries, f'"{found.parent}"')
        self.assertEqual(agent_voice.hc_program(), str(found))

    def test_without_a_usable_local_folder_only_path_is_searched(self):
        self.put("repo/Programs/herdr-core", "hc.exe")
        for local in (None, "", ".", "repo"):
            os.environ.pop("LOCALAPPDATA", None)
            if local is not None:
                os.environ["LOCALAPPDATA"] = local
            with self.subTest(local=local), self.assertRaises(FileNotFoundError):
                agent_voice.hc_program()

    def test_no_hc_is_no_clear_answer(self):
        with patch("agent_voice.subprocess.run") as run:
            self.assertFalse(agent_voice.agent_gone("t4"))
        run.assert_not_called()

    def test_notepad_is_the_one_in_the_windows_folder(self):
        with patch.dict(os.environ, {"SystemRoot": str(self.root)}):
            self.assertEqual(agent_voice.notepad_program(), str(self.root / "System32" / "notepad.exe"))
        for root in (None, "", ".", "Windows"):
            with self.subTest(root=root), patch.dict(os.environ):
                os.environ.pop("SystemRoot", None)
                if root is not None:
                    os.environ["SystemRoot"] = root
                with self.assertRaises(FileNotFoundError):
                    agent_voice.notepad_program()


class PressTests(AgentVoiceTest):
    def test_press_needs_a_running_app_and_the_agent_that_is_on(self):
        agent_voice.turn_on("t4", "Lead")
        with patch("sys.stderr"):
            self.assertEqual(agent_voice.main(["press", "start", "t4"]), 1)  # The app isn't running
            with patch("agent_voice.app_running", return_value=True):
                for arguments in (["press", "start", "t5"], ["press", "close", "t4"], ["press", "start"], ["press"]):
                    self.assertEqual(agent_voice.main(arguments), 1, arguments)
                self.assertEqual(self.presses(), [])
                self.assertEqual(agent_voice.main(["press", "start", "t4"]), 0)
                self.assertEqual(agent_voice.take_presses("t4"), ["start"])
                agent_voice.turn_off()
                self.assertEqual(agent_voice.main(["press", "start", "t4"]), 1)
        self.assertEqual(self.presses(), [])

    def test_stop_press_works_from_any_terminal_or_when_off(self):
        agent_voice.turn_on("t4", "Lead")
        with patch("sys.stderr"):
            self.assertEqual(agent_voice.main(["press", "stop", "t4"]), 1)  # The app isn't running
            with self.assertRaises(ValueError):
                agent_voice.press("stop", None)
            with patch("agent_voice.app_running", return_value=True):
                for bad in ("vps/t7", "../t4", "t4\n", ""):
                    self.assertEqual(agent_voice.main(["press", "stop", bad]), 1, bad)
                    self.assertEqual(agent_voice.main(["press", "start", bad]), 1, bad)
                for button in ("start", "interrupt", "replay", "talk", "send"):
                    self.assertEqual(agent_voice.main(["press", button, "t5"]), 1, button)
                self.assertEqual(agent_voice.main(["press", "stop", "t5"]), 0)
                self.assertEqual(agent_voice.take_presses("t4"), [])  # Default allow_stop=False discards wrong terminal
                self.assertEqual(agent_voice.main(["press", "stop", "t5"]), 0)
                self.assertEqual(agent_voice.take_presses("t4", allow_stop=True), ["stop"])
                agent_voice.turn_off()
                for button in ("start", "interrupt", "replay", "talk", "send"):
                    self.assertEqual(agent_voice.main(["press", button, "t4"]), 1, button)
                with self.assertRaises(ValueError):
                    agent_voice.press("start", None)
                self.assertEqual(agent_voice.main(["press", "stop", "t5"]), 0)
                self.assertEqual(agent_voice.take_presses(None), [])  # Default allow_stop=False discards all
                self.assertEqual(agent_voice.main(["press", "stop", "t5"]), 0)
                self.assertEqual(agent_voice.take_presses(None, allow_stop=True), ["stop"])
                agent_voice.press("stop", None)
                self.assertEqual(agent_voice.take_presses(None, allow_stop=True), ["stop"])
        self.press("stop", terminal="t5", age=6)
        self.press("stop", terminal="t5", age=-60)
        (self.folder / f"press-{uuid4().hex}.json").write_text('{"button": "stop", "terminal": "t5", "time": NaN}')
        self.assertEqual(agent_voice.take_presses(None, allow_stop=True), [])
        self.assertEqual(self.presses(), [])

    def test_press_when_app_is_not_running_removes_stale_controls(self):
        controls = self.folder / "controls.json"
        agent_voice.publish_controls({"stop": True})
        self.assertTrue(controls.exists())
        with patch("sys.stderr"):
            self.assertEqual(agent_voice.main(["press", "stop", "t4"]), 1)
        self.assertFalse(controls.exists())
        agent_voice.turn_on("t4", "Lead")
        agent_voice.publish_controls({"start": True, "stop": True})
        with patch("sys.stderr"):
            self.assertEqual(agent_voice.main(["press", "start", "t4"]), 1)
        self.assertFalse(controls.exists())
        self.assertEqual(agent_voice.read_agent()["terminal"], "t4")

    def test_a_press_counts_from_the_click_not_from_when_it_was_written(self):
        agent_voice.turn_on("t4", "Lead")

        def slow():
            clock.return_value += 6  # Such as a wait for the lock
            return True

        with patch("agent_voice.time.time", return_value=1000.0) as clock, patch("agent_voice.app_running", slow):
            agent_voice.press("start", "t4")
            self.assertEqual(agent_voice.take_presses("t4"), [])

    def test_a_slow_start_of_the_command_counts_too(self):
        agent_voice.turn_on("t4", "Lead")
        with patch("agent_voice.app_running", return_value=True), patch("sys.stderr"):
            for age, taken in ((0, ["start"]), (6, [])):
                clicked = str(int((time.time() - age) * 1000))
                self.assertEqual(agent_voice.main(["press", "start", "t4", clicked]), 0)
                self.assertEqual(agent_voice.take_presses("t4"), taken)
            self.assertEqual(agent_voice.main(["press", "start", "t4", "soon"]), 1)
            self.assertEqual(self.presses(), [])

    def test_presses_are_taken_once_in_the_order_pressed(self):
        for button, age in (("replay", 1), ("start", 3), ("stop", 2), ("interrupt", 4.5)):
            self.press(button, age=age)
        self.assertEqual(agent_voice.take_presses("t4"), ["interrupt", "start", "stop", "replay"])
        self.assertEqual((self.presses(), agent_voice.take_presses("t4")), ([], []))
        for button, age in (("talk", 1), ("talk", 5.5), ("send", 60), ("send", 90), ("send", -60)):
            self.press(button, age=age)
        self.assertEqual(agent_voice.take_presses("t4", time.time() - 70), ["send", "talk"])
        for age in (90, 60, 3):
            self.press("interrupt", age=age)
        self.assertEqual(agent_voice.take_presses("t4", time.time() - 70), ["interrupt", "interrupt"])
        self.press("interrupt", age=3)  # Pressed just before the app started recording
        self.press("interrupt", age=60)
        self.assertEqual(agent_voice.take_presses("t4", time.time() - 1), ["interrupt"])
        self.press("interrupt", age=5.5)
        self.assertEqual(agent_voice.take_presses("t4"), [])  # Not recording
        self.press("send")
        self.assertEqual(agent_voice.take_presses("t4"), [])  # Not recording
        self.press("start")
        path, = self.presses()
        with open(path):  # It can't be deleted yet
            self.assertEqual(agent_voice.take_presses("t4"), [])
        self.assertEqual(agent_voice.take_presses("t4"), ["start"])


class SingleInstanceTests(AgentVoiceTest):
    HOLD = """
        import sys, agent_voice
        print(agent_voice.open_app(keep_agent="keep" in sys.argv), flush=True)
        sys.stdin.read()
    """

    def test_simultaneous_launches_give_one_app(self):
        started = [subprocess.Popen([sys._base_executable, "-B", "-c", textwrap.dedent(self.HOLD)], cwd=HERE, env=self.environment,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(4)]
        try:
            answers = [process.stdout.readline().strip() for process in started]
            self.assertEqual(sorted(answers), ["False", "False", "False", "True"])
            self.assertTrue(agent_voice.app_running())
            self.assertFalse(agent_voice.open_app(keep_agent=True))
            agent_voice.toggle("t4", "Lead")
            self.assertEqual(agent_voice.read_agent()["terminal"], "t4")
            agent_voice.toggle("t4", "Lead")
            self.assertIsNone(agent_voice.read_agent())
            agent_voice.turn_on("t4", "Lead")
            agent_voice.start_app.assert_not_called()
            self.assertEqual(agent_voice.main(["press", "start", "t4"]), 0)
            # A crashed app must not block the next one, which starts off
            started[answers.index("True")].kill()
            started[answers.index("True")].wait()
            self.assertFalse(agent_voice.app_running())
            self.assertTrue(agent_voice.open_app(keep_agent=False))
            self.assertEqual(list(self.folder.iterdir()), [])
        finally:
            agent_voice.close_app()
            for process in started:
                process.communicate()

    def test_only_an_app_opened_for_an_agent_keeps_it(self):
        agent_voice.turn_on("t4", "Lead")
        self.assertTrue(agent_voice.open_app(keep_agent=True))
        self.assertEqual(agent_voice.read_agent()["terminal"], "t4")
        agent_voice.close_app()
        self.assertIsNone(agent_voice.read_agent())
        self.assertFalse(agent_voice.app_running())

    def test_second_launch_shows_the_first_window(self):
        with (patch("agent_voice.open_app", return_value=False) as opened, patch("agent_voice.show_window") as shown,
              patch("app.open_window") as window, patch("sys.argv", ["app.py", agent_voice.KEEP_AGENT])):
            app_module.main()
        opened.assert_called_once_with(keep_agent=True)
        shown.assert_called_once()
        window.assert_not_called()

    def test_runtime_matches_the_launcher(self):
        with patch("agent_voice.VENV", self.local / "venv"), self.assertRaises(FileNotFoundError):
            agent_voice.app_command()
        self.assertIn(r"%LOCALAPPDATA%\WorkspaceVoice\venv\Scripts\pythonw.exe",
                      (HERE / "Open Workspace Voice.cmd").read_text(encoding="utf-8"))
        python = self.local / "venv/Scripts/pythonw.exe"
        python.parent.mkdir(parents=True)
        python.touch()
        with patch("agent_voice.VENV", self.local / "venv"):
            self.assertEqual(agent_voice.app_command()[0][0], str(python))

    def test_app_survives_the_end_of_the_program_that_started_it(self):
        """Turns an agent on in a job that ends everything in it, as Herdr may, with a stand-in for the app."""
        done = self.local / "done.txt"
        stand_in = self.local / "app.py"
        stand_in.write_text(f"import sys, time; time.sleep(1.5); open({str(done)!r}, 'w').write(' '.join(sys.argv[1:]))")
        kernel = ctypes.WinDLL("kernel32")
        kernel.CreateJobObjectW.restype = ctypes.c_void_p
        job = ctypes.c_void_p(kernel.CreateJobObjectW(None, None))
        limits = (ctypes.c_uint32 * 36)()  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION; LimitFlags follows two 64-bit times
        limits[4] = 0x2000 | 0x800  # Kill on close, breakaway allowed
        self.assertTrue(kernel.SetInformationJobObject(job, 9, limits, ctypes.sizeof(limits)))
        parent = subprocess.Popen([sys.executable, "-B", "-c", textwrap.dedent("""
            import sys, time, agent_voice
            from pathlib import Path
            sys.stdin.readline()
            agent_voice.app_command = lambda: ([sys.executable, "-B", sys.argv[1], agent_voice.KEEP_AGENT], None)
            print(agent_voice.main(["toggle", "t4", "Lead"]), flush=True)
            time.sleep(30)
        """), str(stand_in)], cwd=HERE, env=self.environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.assertTrue(kernel.AssignProcessToJobObject(job, ctypes.c_void_p(int(parent._handle))))
        parent.stdin.write("\n")
        parent.stdin.flush()
        self.assertEqual(parent.stdout.readline().strip(), "0")
        kernel.CloseHandle(job)
        parent.communicate(timeout=5)
        self.assertFalse(done.exists())
        deadline = time.monotonic() + 8
        while not (done.exists() and done.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(done.read_text(), agent_voice.KEEP_AGENT)


class WindowTests(AgentVoiceTest):
    """The real window with faked devices and speech, no saved files and no network."""

    def setUp(self):
        super().setUp()
        self.spoken = []
        self.release = threading.Event()  # Lets readings finish
        self.failure = None
        self.speakers = True
        self.stuck = False
        self.streams = []
        test = self

        async def speak(session, text, voice, generation, user_stopped):
            test.spoken.append((await text.get(), voice))
            session.emit("status", "Speaking")
            if test.failure:
                raise test.failure
            if test.stuck:  # Nothing else in the reading's thread runs, so it can't be cut
                test.release.wait(10)
            while not test.release.is_set():
                await engine_module.asyncio.sleep(0.01)
            session.emit("status", "Ready")

        def output(**options):
            if not test.speakers:
                raise ValueError("No speakers")
            stream = SimpleNamespace(active=True, closed=False)

            def play():
                while not stream.closed:
                    options["callback"](bytearray(960), 480, None, None)
                    time.sleep(0.01)

            def close():
                stream.closed = True
                thread.join()

            thread = threading.Thread(target=play, daemon=True)
            stream.start = thread.start
            stream.close = close
            test.streams.append(stream)
            return stream

        for change in (
            patch("engine.load_settings", lambda: {"openai_key": "o", "eleven_key": "e", "voice": "one"}),
            patch("engine.save_settings"), patch("engine.list_voices", lambda key: [("one", "Ann")]),
            patch("engine.MemoryStore", lambda: MemoryStore(self.local / "memories.md")),
            patch("engine.VoiceSession.speak", speak), patch("engine.SPEAKER_TAIL", 0),
            patch("sounddevice.RawOutputStream", output), patch("sounddevice.query_devices", lambda *a: {"name": "Fake"}),
            patch("sounddevice.RawInputStream", side_effect=AssertionError("microphone opened")),
            patch("websockets.asyncio.client.connect", side_effect=AssertionError("network used")),
            patch("urllib.request.urlopen", side_effect=AssertionError("network used")),
            patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("network used")),
            patch("talk.subprocess.Popen", side_effect=AssertionError("program started")),  # Such as the real hc
            patch.dict(os.environ),
        ):
            change.start()
            self.addCleanup(change.stop)
        for name in ("OPENAI_API_KEY", "ELEVEN_LABS_API_KEY"):
            os.environ.pop(name, None)
        self.root = tk.Tk()
        self.root.withdraw()
        self.problems = []
        self.root.report_callback_exception = lambda kind, error, trace: self.problems.append(repr(error))
        self.addCleanup(self.close)
        self.app = App(self.root, [], [], {})
        agent_voice.turn_on("t4", "Lead")
        self.app.watch_agent()

    def close(self):
        self.release.set()
        if self.app.engine.reading:
            self.app.engine.reading.cut()
            self.app.engine.reading.thread.join(3)
        try:
            self.root.destroy()
        except tk.TclError:
            pass  # The test closed it
        del self.app, self.root
        gc.collect()  # Tk objects freed by a later test's thread would stall it
        self.assertEqual(self.problems, [])

    def wait(self, condition, timeout=4):
        deadline = time.monotonic() + timeout
        while not condition():
            self.assertLess(time.monotonic(), deadline, f"spoken={self.spoken} status={self.app.status.get()}")
            self.root.update()
            time.sleep(0.005)

    def settle(self, seconds=0.5):
        end = time.monotonic() + seconds
        self.wait(lambda: time.monotonic() >= end)

    def read(self, text):
        self.reply(text)
        self.wait(lambda: self.spoken and self.spoken[-1][0] == text + " ")

    def shown(self):
        return self.app.reply.get("1.0", "end-1c")

    def buttons(self):
        return [str(button["state"]) for button in (self.app.start_button, self.app.cut_button, self.app.replay_button)]

    def test_reply_is_read_with_the_chosen_voice_and_can_be_replayed(self):
        self.assertEqual(self.app.agent_name.get(), "Lead (t4)")
        self.reply("**Hello** there")
        self.wait(lambda: self.spoken)
        self.assertEqual(self.spoken, [("Hello there. ", "one")])
        self.assertEqual(self.shown(), "**Hello** there")
        self.assertEqual(self.buttons(), ["normal", "normal", "disabled"])
        self.assertEqual(self.replies(), [])
        self.release.set()
        self.wait(lambda: self.app.engine.reading is None)
        self.assertEqual(self.app.status.get(), "Ready")
        self.assertTrue(all(stream.closed for stream in self.streams))
        self.assertEqual(self.buttons(), ["normal", "disabled", "normal"])
        self.app.engine.replay()
        self.wait(lambda: len(self.spoken) == 2 and self.app.engine.reading is None)
        self.assertEqual(self.spoken[1], self.spoken[0])

    def test_only_the_newest_waiting_reply_follows_the_current_one(self):
        self.read("One.")
        for text in ("Two.", "Three."):
            self.reply(text)
            self.wait(lambda: self.app.engine.waiting == text)
        self.assertEqual(len(self.spoken), 1)
        self.assertEqual(self.shown(), "One.")
        self.release.set()
        self.wait(lambda: len(self.spoken) == 2 and self.app.engine.reading is None)
        self.assertEqual(self.spoken[1][0], "Three. ")

    def test_interrupt_stops_the_reading(self):
        self.read("One.")
        reading = self.app.engine.reading
        playback = reading.session.playback
        playback.buffer.extend(b"\1" * 96000)
        self.app.engine.interrupt()
        self.assertTrue(reading.stop.is_set())
        self.assertFalse(playback.pending(playback.generation))  # Silent at once, not when the thread ends
        reading.put(("status", "Speaking"))
        self.assertEqual(self.app.status.get(), "Ready")
        self.wait(lambda: self.app.engine.reading is None)
        self.assertEqual(self.app.status.get(), "Ready")
        self.assertEqual(self.buttons(), ["normal", "disabled", "normal"])
        self.assertEqual(len(self.spoken), 1)

    def test_switching_and_turning_off_stop_the_reading_and_drop_waiting_replies(self):
        self.read("One.")
        self.reply("Two.")
        self.wait(lambda: self.app.engine.waiting)
        agent_voice.turn_on("t5", "Other")
        self.reply("Late from the first agent.")
        self.wait(lambda: self.app.agent_name.get() == "Other (t5)" and self.app.engine.reading is None)
        self.reply("From five.", terminal="t5")
        self.wait(lambda: len(self.spoken) == 2)
        self.assertEqual(self.spoken[1][0], "From five. ")
        agent_voice.turn_off()
        self.wait(lambda: self.app.agent_name.get() == "Off" and self.app.engine.reading is None)
        self.reply("While off.", terminal="t5")
        self.wait(lambda: not self.replies())
        self.settle(0.1)
        self.assertEqual(len(self.spoken), 2)

    def test_replies_are_held_during_a_call_and_start_cuts_a_reading(self):
        self.read("One.")
        reading = self.app.engine.reading
        calls = []

        def run(config):
            calls.append((reading.stop.is_set(), reading.thread.is_alive()))
            self.app.engine.stop.wait(5)
            self.app.engine.events.put(("ended", None))

        self.app.engine.run = run
        self.app.engine.start()
        self.wait(lambda: calls)
        self.assertEqual(calls, [(True, False)])
        for text in ("Two.", "Three."):
            self.reply(text)
            self.wait(lambda: self.app.engine.waiting == text)
        self.settle(0.2)
        self.assertEqual(len(self.spoken), 1)
        self.assertEqual(self.buttons(), ["disabled", "normal", "disabled"])
        self.app.engine.stop_call()
        self.wait(lambda: len(self.spoken) == 2)
        self.assertEqual(self.spoken[1][0], "Three. ")
        self.app.engine.start()
        self.wait(lambda: len(calls) == 2)
        self.app.engine.stop_call()
        self.wait(lambda: self.app.engine.worker is None and self.app.engine.reading is None)
        self.assertEqual(self.buttons(), ["normal", "disabled", "normal"])

    def test_problems_leave_the_text_and_a_working_app(self):
        self.app.engine.saved["eleven_key"] = ""
        self.reply("No key.")
        self.wait(lambda: self.shown() == "No key.")
        self.assertIn("Add an ElevenLabs key", self.app.status.get())
        self.app.engine.saved["eleven_key"] = "e"
        self.reply("```\ncode\n```")
        self.wait(lambda: "code" in self.shown())
        self.assertIn("nothing to read", self.app.status.get())
        self.speakers = False
        self.reply("No speakers.")
        self.wait(lambda: self.shown() == "No speakers." and self.app.engine.reading is None)
        self.assertIn("speakers are unavailable", self.app.status.get())
        self.assertEqual(self.spoken, [])
        self.speakers = True
        self.failure = RuntimeError("Private words")
        with self.assertLogs("workspace_voice") as log:
            self.reply("Private words.")
            self.wait(lambda: self.shown() == "Private words." and self.app.engine.reading is None)
        self.assertNotIn("Private", " ".join(log.output))
        self.assertIn("could not be read aloud", self.app.status.get())
        self.failure = None
        self.release.set()
        self.read("Works again.")

    def test_agent_that_ended_is_turned_off_and_no_answer_is_not(self):
        with patch("engine.AGENT_CHECK", 0):
            self.app.engine.next_check = 0
            self.settle()
            self.assertEqual(self.app.agent_name.get(), "Lead (t4)")
            with patch("agent_voice.list_terminals", return_value=b'{"terminals": []}'):
                self.wait(lambda: self.app.agent_name.get() == "Off")
        self.assertIsNone(agent_voice.read_agent())

    def fake_calls(self):
        """Replace calls with ones that only wait for Stop. Returns the list that each one is added to."""
        calls = []

        def run(config):
            calls.append(config)
            self.app.engine.stop.wait(5)
            self.app.engine.events.put(("ended", None))

        self.app.engine.run = run
        return calls

    def test_turning_off_during_a_call_shows_the_window(self):
        self.fake_calls()
        path = self.folder / "controls.json"
        self.press("start")
        self.wait(lambda: self.app.engine.worker is not None)
        agent_voice.show_window.assert_not_called()
        agent_voice.turn_off()
        self.wait(lambda: self.app.engine.agent is None)
        agent_voice.show_window.assert_called_once_with(0)
        self.assertIn("still on", self.app.status.get())
        self.assertIsNotNone(self.app.engine.worker)
        self.wait(lambda: path.exists() and json.loads(path.read_bytes()) == {"stop": True})
        self.app.engine.stop_call()
        self.wait(lambda: self.app.engine.worker is None and not path.exists())
        agent_voice.turn_on("t4", "Lead")
        self.wait(lambda: self.app.engine.agent is not None)
        agent_voice.turn_off()
        self.wait(lambda: self.app.engine.agent is None)
        agent_voice.show_window.assert_called_once()

    def test_turning_off_while_call_is_stopping_does_not_show_window(self):
        finish = threading.Event()
        self.addCleanup(finish.set)

        def run(config):
            finish.wait(5)
            self.app.engine.events.put(("ended", None))

        self.app.engine.run = run
        self.press("start")
        self.wait(lambda: self.app.engine.worker is not None)
        self.app.engine.stop_call()
        self.assertEqual(self.app.status.get(), "Stopping…")
        agent_voice.turn_off()
        self.wait(lambda: self.app.engine.agent is None)
        agent_voice.show_window.assert_not_called()
        self.assertEqual(self.app.status.get(), "Stopping…")
        finish.set()
        self.wait(lambda: self.app.engine.worker is None)
        self.assertEqual(self.app.status.get(), "Call ended")

        agent_voice.turn_on("t4", "Lead")
        self.wait(lambda: self.app.engine.agent == {"terminal": "t4", "name": "Lead"})
        finish.clear()
        self.press("start")
        self.wait(lambda: self.app.engine.worker is not None)
        agent_voice.turn_on("t5", "Other")
        self.wait(lambda: self.app.engine.agent == {"terminal": "t5", "name": "Other"})
        self.assertTrue(self.app.engine.stop.is_set())
        agent_voice.turn_off()
        self.wait(lambda: self.app.engine.agent is None)
        agent_voice.show_window.assert_not_called()
        self.assertEqual(self.app.status.get(), "Stopping…")
        finish.set()
        self.wait(lambda: self.app.engine.worker is None)
        self.assertEqual(self.app.status.get(), "Call ended")

    def test_switching_agent_during_a_call_stops_the_call_and_reads_new_agent(self):
        self.fake_calls()
        self.press("start")
        self.wait(lambda: self.app.engine.worker is not None)
        agent_voice.turn_on("t5", "Other")
        self.wait(lambda: self.app.engine.agent == {"terminal": "t5", "name": "Other"}
                  and self.app.engine.worker is None)
        agent_voice.show_window.assert_not_called()
        self.assertTrue(self.app.engine.state["talk_enabled"])
        self.assertTrue(self.app.engine.state["start_enabled"])
        self.wait(lambda: self.controls() == ["start"]
                  and json.loads((self.folder / "controls.json").read_bytes())["talk"] is True)
        self.reply("From five.", terminal="t5")
        self.wait(lambda: self.spoken == [("From five. ", "one")])

    def test_engaging_agent_during_standalone_call_stops_the_call(self):
        path = self.folder / "controls.json"
        agent_voice.turn_off()
        self.wait(lambda: self.app.engine.agent is None)
        self.fake_calls()
        self.app.engine.start()
        self.wait(lambda: self.app.engine.worker is not None)
        self.wait(lambda: path.exists() and json.loads(path.read_bytes()) == {"stop": True})
        agent_voice.turn_on("t5", "Other")
        self.wait(lambda: self.app.engine.agent == {"terminal": "t5", "name": "Other"}
                  and self.app.engine.worker is None)
        agent_voice.show_window.assert_not_called()
        self.assertTrue(self.app.engine.state["talk_enabled"])
        self.assertTrue(self.app.engine.state["start_enabled"])

    def test_stop_press_from_herdr_ends_call_even_from_another_pane_or_when_off(self):
        self.fake_calls()
        path = self.folder / "controls.json"
        self.press("start")
        self.wait(lambda: self.app.engine.worker is not None)
        with patch("agent_voice.app_running", return_value=True):
            agent_voice.press("stop", "t5")
            self.wait(lambda: self.app.engine.worker is None)
            self.press("start")
            self.wait(lambda: self.app.engine.worker is not None)
            agent_voice.turn_off()
            self.wait(lambda: self.app.engine.agent is None
                      and path.exists() and json.loads(path.read_bytes()) == {"stop": True})
            self.press("stop", terminal="t5", age=6)
            self.press("stop", terminal="t5", age=-60)
            self.wait(lambda: not self.presses())
            self.settle(0.2)
            self.assertIsNotNone(self.app.engine.worker)
            agent_voice.press("stop", "t5")
            self.wait(lambda: self.app.engine.worker is None and not path.exists())

    def test_presses_in_herdr_reach_their_buttons(self):
        calls = self.fake_calls()
        self.wait(lambda: self.controls() == ["start"])
        self.press("stop")  # Disabled, so these do nothing
        self.press("interrupt")
        self.press("replay")
        self.wait(lambda: not self.presses())
        self.assertEqual(self.app.status.get(), "Ready to start")
        self.press("start")
        self.wait(lambda: calls and self.controls() == ["stop", "interrupt"])
        self.press("start")
        self.press("interrupt")
        self.wait(lambda: not self.presses())
        self.assertEqual(self.app.engine.commands.get_nowait(), ("interrupt", None))
        self.press("stop")
        self.wait(lambda: self.app.engine.worker is None and self.controls() == ["start"])
        self.settle(0.3)
        self.assertEqual(len(calls), 1)
        self.read("One.")
        self.wait(lambda: self.controls() == ["start", "interrupt"])
        self.press("interrupt")
        self.wait(lambda: self.app.engine.reading is None and self.controls() == ["start", "replay"])
        self.press("replay")
        self.wait(lambda: len(self.spoken) == 2 and self.controls() == ["start", "interrupt"])
        agent_voice.show_window.assert_not_called()

    def test_presses_that_waited_together_leave_no_second_call(self):
        calls = self.fake_calls()
        for button, age in (("start", 1), ("stop", 2), ("start", 3), ("start", 4)):
            self.press(button, age=age)
        self.wait(lambda: calls and self.app.engine.worker is None)
        self.settle(0.3)
        self.assertEqual((len(calls), self.presses()), (1, []))

    def test_start_is_dropped_when_late_or_not_from_this_agent(self):
        calls = self.fake_calls()
        self.press("start", age=5.5)
        self.press("start", age=-60)
        self.press("start", terminal="t5")
        self.press("start", terminal=None)
        self.press("Start")
        now = time.time()
        for damaged in ("", "{", "[]", "null", '"start"', '{"button": "start", "terminal": "t4"}',
                        '{"button": "start", "terminal": "t4", "time": "now"}',
                        '{"button": "start", "terminal": "t4", "time": NaN}',
                        f'{{"button": ["start"], "terminal": "t4", "time": {now}}}', f'{{"button": "start", "time": {now}}}'):
            (self.folder / f"press-{uuid4().hex}.json").write_text(damaged)
        partial = self.folder / "press-1.tmp"
        partial.write_text(json.dumps({"button": "start", "terminal": "t4", "time": now}))
        self.wait(lambda: self.presses() == [partial])
        self.settle(0.3)
        self.assertEqual(calls, [])

    def test_start_is_dropped_at_startup_and_when_switching_or_off(self):
        calls = self.fake_calls()
        started = []
        window = tk.Toplevel(self.root)
        window.withdraw()
        app = App(window, [], [], {})
        app.engine.run = started.append
        self.press("start")  # From before the window was ready
        app.watch_agent()
        self.assertEqual((app.engine.agent["terminal"], app.engine.worker, started, self.presses()), ("t4", None, [], []))
        window.destroy()
        agent_voice.turn_on("t5", "Other")
        self.press("start", "t5")  # Before the app saw the switch
        self.wait(lambda: self.app.engine.agent["terminal"] == "t5")
        self.assertEqual(self.presses(), [])
        agent_voice.turn_off()
        self.press("start", "t5")
        self.wait(lambda: self.app.engine.agent is None and not self.presses())
        self.press("start", "t5")
        self.press("start", None)
        self.wait(lambda: not self.presses())
        self.settle(0.3)
        self.assertEqual(calls, [])

    def test_start_is_dropped_while_closing(self):
        calls = self.fake_calls()
        self.stuck = True
        self.read("One.")
        with patch("engine.CLOSE_TIMEOUT", 0.6):
            self.press("start")
            self.closing_time()
        self.assertEqual((calls, self.app.engine.worker, self.presses()), ([], None, []))

    def test_start_without_a_key_shows_the_window(self):
        calls = self.fake_calls()
        self.app.engine.saved["openai_key"] = ""
        self.press("start")
        self.wait(lambda: agent_voice.show_window.called)
        agent_voice.show_window.assert_called_once_with(0)
        self.assertEqual(self.app.tabs.select(), str(self.app.settings_tab))
        self.assertIn("Enter both API keys", self.app.settings_status.get())
        self.assertEqual((calls, self.app.engine.worker, self.controls()), ([], None, ["start"]))

    def test_controls_are_written_on_change_and_again_after_a_switch(self):
        path = self.folder / "controls.json"
        self.wait(lambda: self.controls() == ["start"])
        written = path.stat().st_mtime_ns
        self.settle()
        self.assertEqual(path.stat().st_mtime_ns, written)
        agent_voice.turn_off()
        agent_voice.turn_on("t4", "Lead")  # Too quick for the app to see
        self.assertIsNone(self.controls())
        self.wait(lambda: self.controls() == ["start"])
        agent_voice.turn_on("t5", "Other")
        self.assertIsNone(self.controls())
        self.wait(lambda: self.controls() == ["start"])
        agent_voice.turn_off()
        path.write_text("{}")  # The app was writing it at that moment
        self.wait(lambda: not path.exists())
        with patch("agent_voice.write", side_effect=PermissionError):
            agent_voice.publish_controls(None)
            (self.folder / "agent.json").write_text('{"terminal": "t4", "name": "Lead"}')
            self.wait(lambda: self.app.engine.agent)
            self.settle(0.3)
        self.wait(lambda: self.controls() == ["start"])

    def closing_time(self):
        """Close the window and return how long it stayed open."""
        started = time.monotonic()
        self.app.close()
        while time.monotonic() - started < 3:
            self.root.update()
            try:
                self.root.winfo_exists()
            except tk.TclError:
                return time.monotonic() - started
            time.sleep(0.01)
        self.fail("The window did not close")

    def test_closing_cuts_the_reading_and_starts_no_other(self):
        self.read("One.")
        self.reply("Two.")
        self.wait(lambda: self.app.engine.waiting)
        reading = self.app.engine.reading
        with patch("engine.CLOSE_TIMEOUT", 10):
            self.closing_time()
        reading.thread.join(1)
        self.assertFalse(reading.thread.is_alive())
        self.assertEqual((len(self.spoken), self.app.engine.waiting), (1, "Two."))

    def test_window_closes_even_if_the_reading_is_stuck(self):
        self.stuck = True
        self.read("One.")
        with patch("engine.CLOSE_TIMEOUT", 0.3):
            self.assertGreaterEqual(self.closing_time(), 0.3)
        self.assertTrue(self.app.engine.reading.thread.is_alive())


class MainTests(unittest.TestCase):
    def test_window_follows_the_agent_and_closing_it_turns_off(self):
        steps = Mock()
        with (patch("agent_voice.open_app", return_value=True), patch("agent_voice.close_app", steps.close_app),
              patch("classic.App", return_value=Mock(watch_agent=steps.watch_agent)),
              patch("classic.tk.Tk", return_value=Mock(mainloop=steps.mainloop)),
              patch("app.configure_logging", return_value=False), patch("app.install_hooks"), patch("app.device_label"),
              patch("sounddevice.query_devices"), patch("sounddevice.query_hostapis"),
              patch("sys.argv", ["app.py", "--classic"])):
            app_module.main()
            self.assertEqual(steps.mock_calls, [call.watch_agent(), call.mainloop(), call.close_app()])
            steps.reset_mock()
            steps.mainloop.side_effect = RuntimeError
            with self.assertRaises(RuntimeError):
                app_module.main()
            self.assertEqual(steps.mock_calls[-1], call.close_app())


class SpeechTests(unittest.IsolatedAsyncioTestCase):
    async def test_reading_uses_only_elevenlabs_and_plays_everything(self):
        """The real speech code against a stand-in for ElevenLabs on this computer."""
        received = []
        played = bytearray()
        spoken = "Hello there. " + "This is one more sentence to read. " * 10 + "word " * 60 + "end."
        audio = bytearray()

        async def handler(socket):
            async for message in socket:
                received.append(json.loads(message))
                if "inputs" in received[-1]:  # Audio at 15 characters a second, in one message for each one received
                    size = len(received[-1]["inputs"][0]["text"]) * 3200
                    block = (bytes(range(1, 241)) * (size // 240 + 1))[:size]
                    audio.extend(block)
                    await socket.send(json.dumps({"audio": base64.b64encode(block).decode()}))
                if "close_socket" in received[-1]:
                    await socket.send(json.dumps({"is_final": True}))

        def output(callback, **options):
            stream = SimpleNamespace(active=True, start=lambda: threading.Thread(target=play, daemon=True).start())
            stream.close = lambda: setattr(stream, "active", False)

            def play():
                while stream.active:
                    block = bytearray(48000)  # Faster than real speakers
                    callback(block, 24000, None, None)
                    played.extend(block.rstrip(b"\0"))
                    time.sleep(0.005)

            return stream

        events = queue.SimpleQueue()
        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            with (patch("sounddevice.RawOutputStream", output), patch("sounddevice.query_devices", lambda *a: {"name": "Fake"}),
                  patch("websockets.asyncio.client.connect",
                        lambda url, **options: connect(f"ws://127.0.0.1:{port}", proxy=None, **options))):
                reading = engine_module.Reading(spoken, {"eleven_key": "e", "output": None, "input": None}, events,
                                             lambda: "one")
                reading.thread.start()
                await engine_module.asyncio.to_thread(reading.thread.join, 8)
        self.assertFalse(reading.thread.is_alive())
        inputs = [message["inputs"][0] for message in received if "inputs" in message]
        self.assertEqual("".join(item["text"] for item in inputs), spoken + " ")
        self.assertEqual({item["voice_id"] for item in inputs}, {"one"})
        self.assertGreater(len(audio) * 4 / 3, 2**20)  # As one message this would be refused
        self.assertEqual(played, audio)
        shown = []
        while not events.empty():
            shown.append(events.get_nowait()[1][1])
        self.assertIn(("status", "Ready"), shown)
        self.assertEqual(shown[-1], ("ended", None))


class PrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_server_text_is_never_logged(self):
        async def server():
            yield json.dumps({"error": "bad_input", "message": "Private words", "code": 1008})

        session = engine_module.VoiceSession({}, queue.SimpleQueue(), threading.Event(), queue.SimpleQueue(),
                                             lambda: "one")
        with self.assertLogs("workspace_voice") as log, self.assertRaises(RuntimeError):
            await session.speech.receive_speech(server(), 0, None, "one")
        self.assertIn("bad_input, error code 1008", " ".join(log.output))
        self.assertNotIn("Private", " ".join(log.output))


@unittest.skipUnless(HOOK, "No current speak.ps1. Set WORKSPACE_VOICE_HOOK to its path.")
class HookTests(AgentVoiceTest):
    TEXT = "Café – “curly” it’s 日本 <b> & \\path\\\nline two"

    ALLOW = b'{"decision":"allow"}'

    def hook_environment(self):
        return {name: value for name, value in self.environment.items()
                if name not in ("HC_TERMINAL_ID", "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDECODE")}

    def hook_command(self, agent=None):
        command = [str(POWERSHELL), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HOOK)]
        return command + (["-Agent", agent] if agent else [])

    def run_hook(self, terminal="t4", data=None, attended=None, agent=None, output=b"", inside_claude=False):
        environment = self.hook_environment()
        if inside_claude:
            environment["CLAUDECODE"] = "1"
        if attended:
            environment["CLAUDE_CODE_SESSION_ATTENDED"] = attended
        if terminal:
            environment["HC_TERMINAL_ID"] = terminal
        if data is None:
            data = json.dumps({"hook_event_name": "Stop", "last_assistant_message": self.TEXT}, ensure_ascii=False).encode()
        elif isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False).encode()
        result = subprocess.run(self.hook_command(agent),
                                input=data, capture_output=True, env=environment, timeout=20,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, output, b""))

    def start(self):
        agent_voice.turn_on("t4", "Lead")
        self.assertTrue(agent_voice.open_app(keep_agent=True))
        self.addCleanup(agent_voice.close_app)

    def spoken(self, **options):
        """Run the hook and return the text it left for the app, or None."""
        self.run_hook(**options)
        paths = self.replies()
        if not paths:
            return None
        path, = paths
        reply = json.loads(path.read_text(encoding="utf-8"))  # A BOM fails
        path.unlink()
        self.assertEqual(reply, {"terminal": "t4", "text": reply["text"]})
        return reply["text"]

    def step(self, index, content, kind="PLANNER_RESPONSE", **changes):
        source = "USER_EXPLICIT" if kind == "USER_INPUT" else "MODEL"
        return {"step_index": index, "source": source, "type": kind, "status": "DONE", "content": content, **changes}

    def transcript(self, *steps, name="transcript.jsonl"):
        """Write a transcript. A step given as text is written as it is."""
        folder = self.local / "logs é [1]"  # Brackets are wildcards to some PowerShell commands
        folder.mkdir(exist_ok=True)
        lines = [step if isinstance(step, str) else json.dumps(step, ensure_ascii=False) for step in steps]
        path = folder / name
        path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        return path

    def antigravity(self, path, agent="antigravity", **changes):
        data = {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "transcriptPath": str(path), **changes}
        return self.spoken(data=data, agent=agent, output=self.ALLOW)

    def test_reply_reaches_the_app_exactly(self):
        self.assertTrue(HOOK.read_bytes().isascii())
        agent_voice.turn_on("t4", "José")
        self.assertTrue(agent_voice.open_app(keep_agent=True))
        self.addCleanup(agent_voice.close_app)
        self.run_hook()
        path, = self.replies()
        self.assertRegex(path.name, r"^reply-[0-9a-f]{32}\.json$")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"terminal": "t4", "text": self.TEXT})  # A BOM fails
        self.assertEqual(agent_voice.take_replies("t4"), self.TEXT)
        self.run_hook(attended="1")
        self.assertEqual(agent_voice.take_replies("t4"), self.TEXT)

    def test_silent_cases_write_nothing(self):
        def silent(**options):
            self.run_hook(**options)
            self.assertEqual(self.replies(), [], options)

        agent_voice.turn_on("t4", "Lead")
        silent()  # The app isn't running
        self.assertTrue(agent_voice.open_app(keep_agent=True))
        self.addCleanup(agent_voice.close_app)
        silent(terminal=None)
        silent(terminal="t5")
        silent(attended="0")  # A "claude -p" run by the agent
        for data in (b"", b"not json", b"{}", b'{"last_assistant_message": null}', b'{"last_assistant_message": "  "}'):
            silent(data=data)
        agent_voice.turn_off()
        silent()

    def test_codex_reply(self):
        self.start()
        data = {"hook_event_name": "Stop", "transcript_path": "x", "last_assistant_message": self.TEXT}
        self.assertEqual(self.spoken(data=data, agent="codex"), self.TEXT)
        self.assertIsNone(self.spoken(data={**data, "last_assistant_message": None}, agent="codex"))
        # The given agent wins over what the input looks like
        data.update(hookEventName="Stop", transcriptPath="x", prompt_response="Not this")
        self.assertEqual(self.spoken(data=data, agent="codex"), self.TEXT)

    def test_agents_run_by_claude_code_are_not_read(self):
        self.start()
        path = self.transcript(self.step(0, "Hi", "USER_INPUT"), self.step(1, "Reply"))
        antigravity = {"hookEventName": "Stop", "transcriptPath": str(path)}
        gemini = {"hook_event_name": "AfterAgent", "prompt_response": "Reply"}
        for agent, output, data in (("codex", b"", None), ("antigravity", self.ALLOW, antigravity),
                                    (None, self.ALLOW, antigravity), ("gemini", b"{}", gemini), (None, b"{}", gemini)):
            options = {"agent": agent, "output": output, "data": data}
            self.assertIsNone(self.spoken(inside_claude=True, attended="1", **options), options)
            self.assertIsNotNone(self.spoken(**options), options)
        for agent in (None, "claude"):  # Claude Code itself
            self.assertEqual(self.spoken(inside_claude=True, attended="1", agent=agent), self.TEXT)

    def test_long_input_is_taken_even_when_nothing_is_read(self):
        for agent, output in ((None, b""), ("codex", b""), ("antigravity", self.ALLOW), ("gemini", b"{}")):
            with subprocess.Popen(self.hook_command(agent), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=self.hook_environment(),
                                  creationflags=subprocess.CREATE_NO_WINDOW) as process:
                process.stdin.write(b"x" * 1_000_000)  # Raises if the hook ends first; subprocess.run would hide that
                process.stdin.close()
                self.assertEqual((process.stdout.read(), process.stderr.read()), (output, b""), agent)
            self.assertEqual(process.returncode, 0)

    def test_input_left_open_does_not_hang_a_silent_hook(self):
        with subprocess.Popen(self.hook_command("gemini"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env=self.hook_environment(), creationflags=subprocess.CREATE_NO_WINDOW) as process:
            self.addCleanup(process.kill)
            self.assertEqual(process.wait(timeout=20), 0)
            self.assertEqual(process.stdout.read(), b"{}")

    def test_gemini_reply(self):
        self.start()
        data = {"hook_event_name": "AfterAgent", "prompt": "Hi", "prompt_response": self.TEXT}
        for agent in ("gemini", None):  # Recognized by its input too
            self.assertEqual(self.spoken(data=data, agent=agent, output=b"{}"), self.TEXT)

    def test_antigravity_reply(self):
        self.start()
        path = self.transcript(self.step(0, "Hi", "USER_INPUT"), self.step(1, "Looking", tool_calls=[{"name": "x"}]),
                               self.step(2, "a file", "GENERIC"), self.step(3, self.TEXT), "{damaged",
                               self.step(4, "half", status="RUNNING"), self.step(5, "not mine", source="SYSTEM"),
                               self.step(6, "  "), self.step(7, "output", "GENERIC"), "")
        for agent in ("antigravity", None):
            self.assertEqual(self.antigravity(path, agent), self.TEXT)
        for reason in ("USER_CANCELED", "ERROR"):
            self.assertIsNone(self.antigravity(path, terminationReason=reason))

    def test_antigravity_never_repeats_an_earlier_turn(self):
        self.start()
        path = self.transcript(self.step(0, "Hi", "USER_INPUT"), self.step(1, "Old reply"),
                               self.step(2, "Next", "USER_INPUT"), self.step(3, None, tool_calls=[{"name": "x"}]))
        self.assertIsNone(self.antigravity(path))
        # PowerShell can't read keys that differ only in case
        unreadable = self.step(2, "Next", "USER_INPUT", args={"Path": 1, "path": 2})
        old = self.step(0, "Hi", "USER_INPUT"), self.step(1, "Old reply")
        self.assertIsNone(self.antigravity(self.transcript(*old, unreadable)))
        self.assertEqual(self.antigravity(self.transcript(*old, unreadable, self.step(3, "New"))), "New")
        # Text that only quotes such a line ends nothing
        quoted = '{damaged "content": ' + json.dumps('{"type":"USER_INPUT"}')
        self.assertEqual(self.antigravity(self.transcript(*old, quoted)), "Old reply")

    def test_antigravity_shortened_reply_is_read_in_full(self):
        self.start()
        user, full = self.step(0, "Hi", "USER_INPUT"), "transcript_full.jsonl"
        short = self.step(5, "Short", truncated_fields=["content"])
        path = self.transcript(user, short)
        self.assertEqual(self.antigravity(path), "Short")  # No full transcript
        self.transcript(user, self.step(3, "Other"), self.step(5, self.TEXT), self.step(6, "Later"), name=full)
        self.assertEqual(self.antigravity(path), self.TEXT)
        self.transcript(user, self.step(3, "Other"), name=full)  # The same line, but another step
        self.assertEqual(self.antigravity(path), "Short")
        self.transcript(user, self.step(None, self.TEXT), name=full)
        self.assertEqual(self.antigravity(path), self.TEXT)
        self.transcript(user, self.step(5, self.TEXT), name=full)
        self.transcript(user, self.step(5, "Short", truncated_fields=["tool_calls"]))
        self.assertEqual(self.antigravity(path), "Short")  # Only something else was shortened

    def test_silent_cases_still_answer_antigravity_and_gemini(self):
        path = self.transcript(self.step(0, "Hi", "USER_INPUT"), self.step(1, "Reply"))
        cases = (("antigravity", self.ALLOW, {"hookEventName": "Stop", "transcriptPath": str(path)}),
                 ("gemini", b"{}", {"hook_event_name": "AfterAgent", "prompt_response": "Reply"}))

        def silent(**options):
            for agent, output, data in cases:
                self.assertIsNone(self.spoken(**{"agent": agent, "output": output, "data": data, **options}), options)

        silent()  # Voice off
        agent_voice.turn_on("t4", "Lead")
        silent()  # The app isn't running
        self.start()
        silent(terminal=None)
        silent(terminal="t5")
        silent(attended="0")
        for data in (b"", b"not json", b"{}"):
            silent(data=data)
        self.assertIsNone(self.antigravity(path.with_name("missing.jsonl")))
        self.assertIsNone(self.antigravity(self.transcript("{damaged", "not json", "[]", "null", "7", name="bad.jsonl")))
        self.assertIsNone(self.antigravity(self.transcript(self.step(1, "Reply"), name="no-user.jsonl")))
        self.assertIsNone(self.spoken(agent="gemini", output=b"{}", data={"prompt_response": "  "}))


if __name__ == "__main__":
    unittest.main()
