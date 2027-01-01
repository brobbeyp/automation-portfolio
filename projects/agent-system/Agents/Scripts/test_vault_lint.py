"""Unit tests for Agents/Scripts/vault-lint.py."""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).resolve().parent / "vault-lint.py"
SPEC = importlib.util.spec_from_file_location("vault_lint", SCRIPT_PATH)
assert SPEC and SPEC.loader
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def write_file(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")


class TestVaultLint(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_file(
            self.root,
            "03 Areas/Personal/Target Note.md",
            "---\ntype: note\ntags:\n  - test\n---\n# Target\n",
        )
        write_file(
            self.root,
            "05 Archive/Old Snapshot.md",
            "# Old Snapshot\n",
        )
        write_file(
            self.root,
            "04 Resources/Books/photo.jpg",
            "binary",
        )
        write_file(
            self.root,
            "Code/Tutor/projects/demo/PROGRESS.md",
            "# Progress\n",
        )
        write_file(
            self.root,
            "Code/Tutor/review.py",
            "print('ok')\n",
        )
        write_file(
            self.root,
            "00 Inbox/Good Note.md",
            """---
type: note
tags:
  - inbox
---
Links: [[Target Note]], [[Old Snapshot|Archive]], [[04 Resources/Books/photo.jpg|Pic]], [[#Local Heading]], [[Code/Tutor/projects/demo/PROGRESS#Checkpoint]], [[Code/Tutor/review.py]].
Ignored inline code: `[[Not A Real Link]]`.
```
[[Fenced Fake Link]]
```
""",
        )
        write_file(
            self.root,
            "00 Inbox/Bad Note.md",
            "# Missing frontmatter\nBroken link: [[Does Not Exist]]\n",
        )
        write_file(
            self.root,
            "02 Projects/No Tags.md",
            "---\ntype: project\n---\n# No tags\n",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_detects_broken_links_and_frontmatter_issues(self) -> None:
        report = MOD.run_lint(self.root, check_worktrees=False)
        self.assertEqual(report["summary"]["broken_links"], 1)
        self.assertEqual(report["broken_links"][0]["target"], "Does Not Exist")
        self.assertEqual(report["broken_links"][0]["path"], "00 Inbox/Bad Note.md")

        issues = {i["path"]: i["issue"] for i in report["frontmatter_issues"]}
        self.assertEqual(issues["00 Inbox/Bad Note.md"], "missing-frontmatter")
        self.assertEqual(issues["02 Projects/No Tags.md"], "missing-tags")
        self.assertNotIn("00 Inbox/Good Note.md", issues)
        self.assertNotIn("05 Archive/Old Snapshot.md", issues)

    def test_strict_exit_code_and_json_output(self) -> None:
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            code = MOD.main(["--root", str(self.root), "--no-worktrees", "--strict", "--json"])
        self.assertEqual(code, 2)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["summary"]["broken_links"], 1)


if __name__ == "__main__":
    unittest.main()
