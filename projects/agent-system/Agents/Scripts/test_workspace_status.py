"""Unit tests for Agents/Scripts/workspace-status.py."""

from __future__ import annotations

from datetime import date
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).resolve().parent / "workspace-status.py"
SPEC = importlib.util.spec_from_file_location("workspace_status", SCRIPT_PATH)
assert SPEC and SPEC.loader
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def write_note(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


class TestWorkspaceStatus(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_note(
            self.root,
            "03 Areas/Personal/Life Dashboard.md",
            "---\nupdated: 2026-12-27\n---\n# Life Dashboard\n\nUpdated December 27, 2026.\n",
        )
        write_note(
            self.root,
            "Current Focus.md",
            "---\nupdated: 2026-12-25\n---\n# Current Focus\n",
        )
        write_note(
            self.root,
            "00 Inbox/Idea note.md",
            "---\ntype: note\nstatus: todo\ncreated: 2026-12-28\n---\n# Idea\n",
        )
        write_note(
            self.root,
            "00 Inbox/Current briefing.md",
            "---\ntype: note\n---\n# Current briefing\n",
        )
        write_note(
            self.root,
            "Agents/Logs/Build reviews.md",
            """# Build reviews

| Date | Build | Tier | Builder | Reviewer (model, effort) | Minutes | Findings H/M/L | Real / rejected | Spec check | Limit hit |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-27 | Model split | Risky | Sonnet, medium | agy, high | 2.5 | 1/2/3 | 4 / 2 | ok | Gemini 17% to 15% |
| 2026-12-28 | Small fix | Normal | Haiku, low | claude, medium | 1.5 | 0/1/0 | 1 / 0 | skipped | None |
""",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_build_status_and_reviews_aggregation(self) -> None:
        data = MOD.build_status(self.root, date(2026, 12, 28))
        self.assertEqual(data["freshness"]["life_dashboard_days_old"], 1)
        self.assertEqual(data["freshness"]["current_focus_days_old"], 3)
        self.assertEqual(data["freshness"]["newer_notes_since_dashboard"], ["Idea note"])
        self.assertEqual([n["name"] for n in data["inbox"]], ["Idea note"])

        br = data["build_reviews"]
        self.assertTrue(br["exists"])
        self.assertEqual(br["count"], 2)
        self.assertEqual(br["avg_minutes"], 2.0)
        self.assertEqual(br["findings_hml"], {"high": 1, "medium": 3, "low": 3})
        self.assertEqual(br["real_vs_rejected"], {"real": 5, "rejected": 2})
        self.assertEqual(len(br["limit_notes"]), 1)

    def test_cli_json_and_text(self) -> None:
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            code = MOD.main(["--root", str(self.root), "--today", "2026-12-28", "--json"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["build_reviews"]["count"], 2)

        buf2 = io.StringIO()
        with patch("sys.stdout", buf2):
            code2 = MOD.main(["--root", str(self.root), "--today", "2026-12-28"])
        self.assertEqual(code2, 0)
        self.assertIn("Build reviews log (2 builds)", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
