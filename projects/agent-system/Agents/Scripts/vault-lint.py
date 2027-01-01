"""Zero-token read-only vault and worktree hygiene linter.

Checks:
1. Broken [[wikilinks]] across active Markdown notes.
2. Active notes missing YAML frontmatter or tags (in 00 Inbox, 02 Projects,
   03 Areas, 04 Resources; optional --include-daily).
3. Leftover Code/*-wt/* build worktrees (branch, clean/dirty state, last commit date).

Standard library only. Strictly read-only: never edits or deletes anything.
Zero LLM tokens.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT_DEFAULT = Path(__file__).resolve().parents[2]
EXCLUDED_TOP_DIRS = {
    ".agents",
    ".claude",
    ".claudian",
    ".codex",
    ".git",
    ".obsidian",
    "Code",
}
ACTIVE_NOTE_DIRS = ("00 Inbox", "02 Projects", "03 Areas", "04 Resources")
SKIP_LINT_DIRS = EXCLUDED_TOP_DIRS | {"05 Archive", "Agents", "Attachments", "Templates"}
SKIP_SUBTREES = (
    "03 Areas/Career/Code",
    "04 Resources/ChatGPT",
)
VENDOR_DIR_NAMES = {"node_modules", ".venv", "venv", "site-packages", "transcription_lib"}
NON_NOTE_FILENAMES = {"agents.md", "claude.md", "skill.md", "license.md", "readme.md"}

FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
INLINE_CODE_RE = re.compile(r"`[^`]*`")
WIKILINK_RE = re.compile(r"!?\[\[([^\[\]|]+?)(?:\|[^\[\]]*)?\]\]")
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", flags=re.S)


def build_target_index(root: Path) -> tuple[set[str], set[str]]:
    """Index all valid link targets (basenames/stems and relative paths, case-insensitive)."""
    stems: set[str] = set()
    rel_paths: set[str] = set()

    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        if rel_dir == Path("."):
            dirnames[:] = [d for d in dirnames if d not in EXCLUDED_TOP_DIRS and not d.startswith(".")]
        else:
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]

        for fname in filenames:
            p = Path(dirpath) / fname
            rel = p.relative_to(root).as_posix()
            rel_low = rel.lower()
            rel_paths.add(rel_low)
            stems.add(fname.lower())
            if fname.lower().endswith(".md"):
                rel_paths.add(rel_low[:-3])
                stems.add(p.stem.lower())

    # Also allow links to Code/<repo>/... markdown files (e.g., [[Code/Tutor/AGENTS]])
    code_dir = root / "Code"
    if code_dir.is_dir():
        for repo in code_dir.iterdir():
            if not repo.is_dir() or repo.name.endswith("-wt"):
                continue
            for md in repo.glob("*.md"):
                rel = md.relative_to(root).as_posix().lower()
                rel_paths.add(rel)
                rel_paths.add(rel[:-3])
                stems.add(md.stem.lower())

    return stems, rel_paths


def _is_skipped_rel(rel: str) -> bool:
    for prefix in SKIP_SUBTREES:
        if rel == prefix or rel.startswith(prefix + "/"):
            return True
    parts = rel.split("/")
    return any(p in VENDOR_DIR_NAMES or p.endswith(".dist-info") for p in parts)


def iter_active_notes(root: Path, include_daily: bool = False) -> list[Path]:
    notes: list[Path] = []
    skip = set(SKIP_LINT_DIRS)
    if not include_daily:
        skip.add("01 Daily")

    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        rel_dir_posix = "" if rel_dir == Path(".") else rel_dir.as_posix()
        if rel_dir == Path("."):
            dirnames[:] = sorted(d for d in dirnames if d not in skip and not d.startswith("."))
        else:
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".")
                and d not in VENDOR_DIR_NAMES
                and not d.endswith(".dist-info")
                and not _is_skipped_rel(f"{rel_dir_posix}/{d}")
            )
        for fname in sorted(filenames):
            if not fname.lower().endswith(".md"):
                continue
            path = Path(dirpath) / fname
            rel = path.relative_to(root).as_posix()
            if _is_skipped_rel(rel):
                continue
            notes.append(path)
    return notes


def _direct_path_exists(root: Path, target: str) -> bool:
    """Resolve an explicit workspace-relative link target such as Code/Tutor/foo.py."""
    clean = target.replace("\\", "/").strip("/")
    if not clean or ".." in Path(clean).parts:
        return False
    cand = root / clean
    if cand.is_file():
        return True
    if not clean.lower().endswith(".md") and (root / f"{clean}.md").is_file():
        return True
    return False


def check_broken_links(root: Path, include_daily: bool = False) -> list[dict]:
    stems, rel_paths = build_target_index(root)
    broken: list[dict] = []

    for path in iter_active_notes(root, include_daily=include_daily):
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue

        rel = path.relative_to(root).as_posix()
        in_fence = False
        for idx, line in enumerate(text.splitlines(), start=1):
            if FENCE_RE.match(line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            scrubbed = INLINE_CODE_RE.sub(" ", line)
            for m in WIKILINK_RE.finditer(scrubbed):
                raw_target = m.group(1).strip()
                target = raw_target.split("#", 1)[0].strip()
                if not target:
                    continue  # Bare [[#Heading]] or empty [[ ]]
                # Skip obvious template placeholders like {{title}}
                if "{{" in target and "}}" in target:
                    continue
                norm = target.replace("\\", "/").strip("/").lower()
                norm_no_md = norm[:-3] if norm.endswith(".md") else norm
                if "/" in norm:
                    ok = norm in rel_paths or norm_no_md in rel_paths or _direct_path_exists(root, target)
                else:
                    ok = norm in stems or norm_no_md in stems or norm in rel_paths
                if not ok:
                    broken.append({"path": rel, "line": idx, "target": raw_target})

    return broken


def check_frontmatter(root: Path, include_daily: bool = False) -> list[dict]:
    """Flag active notes missing YAML frontmatter or tags."""
    issues: list[dict] = []
    folders = list(ACTIVE_NOTE_DIRS) + (["01 Daily"] if include_daily else [])

    for folder_name in folders:
        folder = root / folder_name
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*.md")):
            rel = path.relative_to(root).as_posix()
            if any(part.startswith(".") for part in path.relative_to(root).parts):
                continue
            if _is_skipped_rel(rel) or path.name == "Daily Notes.md" or path.name.lower() in NON_NOTE_FILENAMES:
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            m = FRONTMATTER_RE.match(text)
            if not m:
                issues.append({"path": rel, "issue": "missing-frontmatter"})
                continue
            fm_block = m.group(1)
            if not re.search(r"(?m)^tags\s*:", fm_block):
                issues.append({"path": rel, "issue": "missing-tags"})

    return issues


def _git_output(cwd: Path, args: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def inspect_worktrees(root: Path) -> list[dict]:
    """List leftover Code/*-wt/* build worktrees with git branch, cleanliness, and last commit date."""
    code_dir = root / "Code"
    if not code_dir.is_dir():
        return []
    found: list[dict] = []
    for wt_parent in sorted(code_dir.glob("*-wt")):
        if not wt_parent.is_dir():
            continue
        for wt in sorted(wt_parent.iterdir()):
            if not wt.is_dir():
                continue
            branch = _git_output(wt, ["branch", "--show-current"]) or "(detached/unknown)"
            status = _git_output(wt, ["status", "--porcelain"])
            last_commit = _git_output(wt, ["log", "-1", "--format=%cs"]) or "unknown"
            dirty_count = len([ln for ln in (status or "").splitlines() if ln.strip()])
            found.append(
                {
                    "path": wt.relative_to(root).as_posix(),
                    "branch": branch,
                    "dirty": dirty_count > 0,
                    "dirty_files": dirty_count,
                    "last_commit": last_commit,
                }
            )
    return found


def run_lint(root: Path, include_daily: bool = False, check_worktrees: bool = True) -> dict:
    broken_links = check_broken_links(root, include_daily=include_daily)
    frontmatter_issues = check_frontmatter(root, include_daily=include_daily)
    worktrees = inspect_worktrees(root) if check_worktrees else []
    return {
        "broken_links": broken_links,
        "frontmatter_issues": frontmatter_issues,
        "worktrees": worktrees,
        "summary": {
            "broken_links": len(broken_links),
            "frontmatter_issues": len(frontmatter_issues),
            "worktrees": len(worktrees),
            "dirty_worktrees": sum(1 for w in worktrees if w["dirty"]),
        },
    }


def format_report(report: dict) -> str:
    s = report["summary"]
    out = ["Workspace Vault Lint (read-only) — 0 tokens", ""]

    out.append(f"Broken [[wikilinks]] ({s['broken_links']}):")
    if report["broken_links"]:
        for item in report["broken_links"]:
            out.append(f"  - {item['path']}:{item['line']} -> [[{item['target']}]]")
    else:
        out.append("  - None")

    out.append("")
    out.append(f"Frontmatter / tags issues ({s['frontmatter_issues']}):")
    if report["frontmatter_issues"]:
        for item in report["frontmatter_issues"]:
            out.append(f"  - {item['path']} ({item['issue']})")
    else:
        out.append("  - None")

    out.append("")
    out.append(f"Build worktrees in Code/*-wt ({s['worktrees']}, {s['dirty_worktrees']} dirty):")
    if report["worktrees"]:
        for wt in report["worktrees"]:
            state = f"dirty ({wt['dirty_files']})" if wt["dirty"] else "clean"
            out.append(f"  - {wt['path']} [{wt['branch']}] — {state}, last commit {wt['last_commit']}")
    else:
        out.append("  - None")

    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-token read-only Workspace vault & worktree linter.")
    parser.add_argument("--root", type=Path, default=ROOT_DEFAULT, help="Workspace root directory")
    parser.add_argument("--include-daily", action="store_true", help="Also lint 01 Daily/ notes")
    parser.add_argument("--no-worktrees", action="store_true", help="Skip Code/*-wt inspection")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output structured JSON")
    parser.add_argument("--strict", action="store_true", help="Exit 2 if broken wikilinks are found")
    args = parser.parse_args(argv)

    report = run_lint(
        args.root.resolve(),
        include_daily=args.include_daily,
        check_worktrees=not args.no_worktrees,
    )
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_report(report))

    if args.strict and report["summary"]["broken_links"] > 0:
        return 2
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
