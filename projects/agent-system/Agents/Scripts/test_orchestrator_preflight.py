"""Unit tests for Agents/Scripts/orchestrator-preflight.py."""

from __future__ import annotations

from datetime import date
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).resolve().parent / "orchestrator-preflight.py"
SPEC = importlib.util.spec_from_file_location("orchestrator_preflight", SCRIPT_PATH)
assert SPEC and SPEC.loader
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def write_note(root: Path, rel: str, content: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    return path


class TestOrchestratorPreflight(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_note(
            self.root,
            "03 Areas/Personal/Life Dashboard.md",
            """---
type: note
updated: 2026-12-27
tags:
  - life
---
# Life Dashboard

Updated December 27, 2026.

## Personal and health actions

- [ ] By Wednesday, December 30, 2026, after my paycheck — Update balances in [[Finances]]. Remind me in the daily briefing on December 30, and keep reminding me until this is checked off (asked December 25).
- [ ] Friday, January 1, 2027 — Going to NYC for New Year's.
- [ ] Doctor follow-up appointment on January 22, 2027.
""",
        )
        write_note(
            self.root,
            "03 Areas/Personal/Finances.md",
            "---\ntype: note\ntags:\n  - finances\n---\n# Finances\n",
        )
        write_note(
            self.root,
            "Current Focus.md",
            """---
type: note
updated: 2026-12-27
---
# Current Focus

## Financial direction

- Reach the $1,000 savings checkpoint by December 31, 2026.
""",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_empty_queue_returns_zero_and_builds_under_30_lines(self) -> None:
        write_note(self.root, "01 Daily/2026-12-27.md", "## For agents\n\n- [ ]  #agent\n")
        write_note(self.root, "00 Inbox/Current briefing.md", "- No `#agent` tasks.\n")
        write_note(self.root, "Templates/Agent Task.md", "---\ntype: agent-task\nstatus: todo\n---\n# Template\n")
        write_note(self.root, "05 Archive/Old.md", "- [ ] Do old thing #agent\n")
        write_note(self.root, "AGENTS.md", "Use `#agent` on a task line.\n")
        write_note(self.root, "Start Here.md", '- "Do the #agent tasks"\n')

        report = MOD.build_report(self.root, date(2026, 12, 27))
        self.assertFalse(report["has_tasks"])
        self.assertEqual(report["task_count"], 0)

        briefing = MOD.render_briefing(self.root, date(2026, 12, 27), report)
        lines = briefing.splitlines()
        self.assertLessEqual(len(lines), 30)
        self.assertIn("zero-token", briefing)
        self.assertIn("Wednesday, December 30 (reminder you asked for)", briefing)
        self.assertIn("December 31", briefing)
        self.assertNotIn("January 22", briefing)

    def test_detects_open_task_line_and_agent_task_note(self) -> None:
        write_note(
            self.root,
            "01 Daily/2026-12-27.md",
            """# 2026-12-27
- [x] Already done #agent
- [ ] #agent
- [ ] Summarize my reading list #agent
[[Career evidence#Agentic coding projects]]
""",
        )
        write_note(
            self.root,
            "00 Inbox/Research task.md",
            """---
type: agent-task
status: todo
created: 2026-12-27
---
# Compare local models
""",
        )
        write_note(
            self.root,
            "00 Inbox/Finished task.md",
            """---
type: agent-task
status: done
created: 2026-12-26
---
# Already finished
""",
        )

        report = MOD.build_report(self.root, date(2026, 12, 27))
        self.assertTrue(report["has_tasks"])
        self.assertEqual(report["task_count"], 2)
        kinds = {t["kind"] for t in report["tasks"]}
        self.assertEqual(kinds, {"task-line", "agent-task-note"})

        buf = io.StringIO()
        with patch("sys.stdout", buf):
            code = MOD.main(["--root", str(self.root), "--today", "2026-12-27", "--check"])
        self.assertEqual(code, 10)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["task_count"], 2)

    def test_skips_expired_prose_reminder(self) -> None:
        write_note(
            self.root,
            "01 Daily/2026-11-16.md",
            "- Work day went well. #agent Remind me to post OOF tomorrow\n",
        )
        report = MOD.build_report(self.root, date(2026, 12, 27))
        self.assertFalse(report["has_tasks"])

    def test_persistent_reminder_moves_to_needs_attention_on_and_after_date(self) -> None:
        # On due date (Dec 30)
        r_due = MOD.build_report(self.root, date(2026, 12, 30))
        att_due = r_due["reminders"]["needs_attention"]
        self.assertEqual(len(att_due), 1)
        self.assertEqual(att_due[0]["delta_days"], 0)

        # Past due (Jan 2) -> still in needs_attention because "keep reminding me until checked off"
        r_late = MOD.build_report(self.root, date(2027, 1, 2))
        att_late = r_late["reminders"]["needs_attention"]
        self.assertEqual(len(att_late), 1)
        self.assertLess(att_late[0]["delta_days"], 0)

    def test_staleness_check_ignores_future_dates_and_flags_newer_notes(self) -> None:
        # Future filename date with older created date -> NOT stale
        write_note(
            self.root,
            "00 Inbox/AI event - 2027-01-26.md",
            "---\ncreated: 2026-12-21\n---\n# Event\n",
        )
        st = MOD.check_staleness(self.root, date(2026, 12, 27))
        self.assertFalse(st["stale"])

        # Newer daily note -> stale
        write_note(self.root, "01 Daily/2026-12-28.md", "# Dec 28\n")
        st2 = MOD.check_staleness(self.root, date(2026, 12, 28))
        self.assertTrue(st2["stale"])
        self.assertEqual(st2["newer_notes"], ["2026-12-28"])

        # 7 days old with no newer notes -> stale
        st3 = MOD.check_staleness(self.root, date(2027, 1, 3))
        self.assertTrue(st3["stale"])
        self.assertIn("2026-12-28", st3["newer_notes"])

    def test_write_briefing_is_idempotent_on_same_day(self) -> None:
        with patch("sys.stdout", io.StringIO()):
            code1 = MOD.main(["--root", str(self.root), "--today", "2026-12-27", "--write-briefing"])
        self.assertEqual(code1, 0)
        target = self.root / "00 Inbox/Current briefing.md"
        self.assertTrue(target.is_file())
        first_text = target.read_text(encoding="utf-8")

        report = MOD.build_report(self.root, date(2026, 12, 27))
        self.assertFalse(report["briefing_changed"])
        self.assertFalse(MOD.write_briefing_atomic(self.root, first_text))

    def test_print_mode_outputs_summary_without_writing(self) -> None:
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            code = MOD.main(["--root", str(self.root), "--today", "2026-12-27", "--print"])
        self.assertEqual(code, 0)
        out = buf.getvalue()
        self.assertIn("0 tokens", out)
        self.assertIn("Wednesday, December 30", out)
        self.assertFalse((self.root / "00 Inbox/Current briefing.md").exists())

    def test_vault_lint_silent_when_clean_and_surfaces_when_broken(self) -> None:
        clean_report = MOD.build_report(self.root, date(2026, 12, 27))
        self.assertTrue(clean_report["lint"]["ok"])
        self.assertIsNone(clean_report["lint"]["message"])
        clean_briefing = MOD.render_briefing(self.root, date(2026, 12, 27), clean_report)
        self.assertNotIn("Vault lint:", clean_briefing)

        write_note(
            self.root,
            "00 Inbox/Broken note.md",
            "---\ntype: note\ntags:\n  - inbox\n---\nBroken: [[Missing Target]]\n",
        )
        dirty_report = MOD.build_report(self.root, date(2026, 12, 27))
        self.assertFalse(dirty_report["lint"]["ok"])
        self.assertIn("1 broken [[wikilink]]", dirty_report["lint"]["message"])
        dirty_briefing = MOD.render_briefing(self.root, date(2026, 12, 27), dirty_report)
        self.assertIn("Vault lint: 1 broken [[wikilink]]", dirty_briefing)
        self.assertLessEqual(len(dirty_briefing.splitlines()), 30)


if __name__ == "__main__":
    unittest.main()
