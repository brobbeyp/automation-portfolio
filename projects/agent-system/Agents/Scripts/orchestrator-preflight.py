"""Zero-token pre-flight scanner and deterministic briefing generator.

Runs before Claude in Agents/Scripts/run-orchestrator.ps1 (and manually via
--print) so empty-queue mornings cost zero LLM tokens and open-queue mornings
skip vault-wide grepping.

Standard library only. Reads vault notes; only writes 00 Inbox/Current briefing.md
when --write-briefing is passed without --dry-run.

Exit codes:
    0   No open agent tasks (zero-token path)
    10  Open agent tasks found (invoke LLM with pre-extracted queue)
    1   Unexpected runtime or I/O error
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


ROOT_DEFAULT = Path(__file__).resolve().parents[2]
LIFE_DASHBOARD = "03 Areas/Personal/Life Dashboard.md"
CURRENT_FOCUS = "Current Focus.md"
CURRENT_BRIEFING = "00 Inbox/Current briefing.md"

EXCLUDED_TOP_DIRS = {
    ".agents",
    ".claude",
    ".claudian",
    ".codex",
    ".git",
    ".obsidian",
    "05 Archive",
    "Agents",
    "Attachments",
    "Code",
    "Templates",
}
EXCLUDED_ROOT_FILES = {"AGENTS.md", "CLAUDE.md", "Start Here.md"}

MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
MONTH_NAMES = {v: k.capitalize() for k, v in MONTHS.items()}
MONTH_PATTERN = "|".join(MONTHS.keys())

ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
LONG_DATE_RE = re.compile(
    rf"\b({MONTH_PATTERN})\s+(\d{{1,2}})(?:,\s*(\d{{4}}))?\b",
    re.IGNORECASE,
)
FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
CHECKBOX_RE = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s*(.*)$")
AGENT_TAG_RE = re.compile(r"(?<![\w#/\[])#agent\b", re.IGNORECASE)
INLINE_CODE_RE = re.compile(r"`[^`]*`")
WIKILINK_RE = re.compile(r"\[\[[^\]]*\]\]")
QUOTED_RE = re.compile(r'"[^"\n]*"|\u201c[^\u201d\n]*\u201d')
PERSISTENT_REMINDER_RE = re.compile(
    r"\b(?:keep reminding|remind(?:ed)?\s+.*\buntil\b|until\s+(?:it'?s|this\s+is)\s+(?:checked|done))\b",
    re.IGNORECASE,
)
REMINDER_ASK_RE = re.compile(
    r"\bremind\s+me\s+in\s+the\s+(?:daily\s+)?briefing\b",
    re.IGNORECASE,
)
ANY_REMIND_RE = re.compile(r"\bremind\b", re.IGNORECASE)
RESOLVED_RE = re.compile(
    r"\b(?:closed|cancelled|canceled|resolved|no follow-up|done)\b",
    re.IGNORECASE,
)


def ny_today() -> date:
    """Return today's date in America/New_York, falling back to local date."""
    try:
        return datetime.now(ZoneInfo("America/New_York")).date()
    except ZoneInfoNotFoundError:
        return date.today()


def parse_iso_date(text: str | None) -> date | None:
    if not text:
        return None
    m = ISO_DATE_RE.search(text)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Parse simple scalar YAML frontmatter keys and return (fields, body)."""
    m = re.match(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", text, flags=re.S)
    if not m:
        return {}, text
    fields: dict[str, str] = {}
    for line in m.group(1).splitlines():
        kv = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if kv:
            key = kv.group(1).strip().lower()
            val = kv.group(2).strip().strip('"').strip("'")
            fields[key] = val
    return fields, text[m.end():]


def parse_dates_in_text(text: str, ref_year: int) -> list[date]:
    """Return all valid dates found in text (ISO and 'Month D[, YYYY]')."""
    found: list[date] = []
    for m in ISO_DATE_RE.finditer(text):
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if d not in found:
                found.append(d)
        except ValueError:
            pass
    for m in LONG_DATE_RE.finditer(text):
        month = MONTHS[m.group(1).lower()]
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else ref_year
        try:
            d = date(year, month, day)
            if d not in found:
                found.append(d)
        except ValueError:
            pass
    return found


def format_long_date(d: date) -> str:
    return f"{MONTH_NAMES[d.month]} {d.day}, {d.year}"


def format_day_date(d: date) -> str:
    return f"{d.strftime('%A')}, {MONTH_NAMES[d.month]} {d.day}, {d.year}"


def format_short_date(d: date) -> str:
    return f"{d.strftime('%A')}, {MONTH_NAMES[d.month]} {d.day}"


def iter_vault_notes(root: Path) -> list[Path]:
    """Yield markdown notes eligible for #agent scanning."""
    notes: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        if rel_dir == Path("."):
            dirnames[:] = sorted(
                d for d in dirnames if d not in EXCLUDED_TOP_DIRS and not d.startswith(".")
            )
        else:
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))

        for fname in sorted(filenames):
            if not fname.lower().endswith(".md"):
                continue
            path = Path(dirpath) / fname
            rel = path.relative_to(root).as_posix()
            if rel in EXCLUDED_ROOT_FILES or rel == CURRENT_BRIEFING:
                continue
            notes.append(path)
    return notes


def strip_non_tag_spans(line: str) -> str:
    """Remove inline code, wikilinks, and double-quoted examples before matching #agent."""
    cleaned = INLINE_CODE_RE.sub(" ", line)
    cleaned = WIKILINK_RE.sub(" ", cleaned)
    cleaned = QUOTED_RE.sub(" ", cleaned)
    return cleaned


def is_expired_reminder(text: str, note_date: date | None, today: date) -> bool:
    """Return True if a #agent reminder's target date is in the past and not persistent."""
    if not ANY_REMIND_RE.search(text):
        return False
    if PERSISTENT_REMINDER_RE.search(text):
        return False

    ref_year = note_date.year if note_date else today.year
    explicit_dates = parse_dates_in_text(text, ref_year)
    if explicit_dates:
        return max(explicit_dates) < today

    if note_date is None:
        return False
    lower = text.lower()
    if "tomorrow" in lower:
        return (note_date + timedelta(days=1)) < today
    if "this weekend" in lower:
        return (note_date + timedelta(days=6)) < today
    if "today" in lower or "tonight" in lower:
        return note_date < today
    return note_date < today


def collect_queue(root: Path, today: date) -> list[dict]:
    """Collect open #agent tasks and Agent Task notes (type: agent-task, status: todo)."""
    tasks: list[dict] = []

    # 1. Agent Task notes in 00 Inbox/
    inbox = root / "00 Inbox"
    if inbox.is_dir():
        for path in sorted(inbox.glob("*.md")):
            if path.name == Path(CURRENT_BRIEFING).name:
                continue
            try:
                raw = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            fm, body = parse_frontmatter(raw)
            if fm.get("type", "").lower() == "agent-task" and fm.get("status", "").lower() == "todo":
                title = path.stem
                m_h1 = re.search(r"^#\s+(.+)$", body, flags=re.M)
                if m_h1:
                    title = m_h1.group(1).strip()
                tasks.append(
                    {
                        "kind": "agent-task-note",
                        "path": path.relative_to(root).as_posix(),
                        "line": 1,
                        "title": title,
                        "text": title,
                    }
                )

    # 2. Inline #agent requests (unchecked checkboxes or actionable prose)
    for path in iter_vault_notes(root):
        try:
            raw = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        fm, _ = parse_frontmatter(raw)
        if fm.get("type", "").lower() == "agent-task":
            continue  # Already handled via frontmatter status

        note_date = parse_iso_date(path.name) or parse_iso_date(fm.get("created"))
        rel = path.relative_to(root).as_posix()
        in_fence = False
        in_frontmatter = False
        lines = raw.splitlines()
        for idx, line in enumerate(lines, start=1):
            if idx == 1 and line.strip() == "---":
                in_frontmatter = True
                continue
            if in_frontmatter:
                if line.strip() == "---":
                    in_frontmatter = False
                continue
            if FENCE_RE.match(line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            if line.lstrip().startswith((">", "|")):
                continue  # Skip blockquotes and table examples/docs

            scrubbed = strip_non_tag_spans(line)
            if not AGENT_TAG_RE.search(scrubbed):
                continue

            cb = CHECKBOX_RE.match(line)
            if cb:
                state, body_text = cb.group(1), cb.group(2).strip()
                if state.lower() == "x":
                    continue
                content_without_tag = AGENT_TAG_RE.sub("", body_text).strip(" :-–—\t")
                if not content_without_tag:
                    continue  # Empty placeholder like "- [ ] #agent"
                if is_expired_reminder(content_without_tag, note_date, today):
                    continue
                tasks.append(
                    {
                        "kind": "task-line",
                        "path": rel,
                        "line": idx,
                        "text": content_without_tag,
                    }
                )
            else:
                # Prose #agent line
                tag_match = AGENT_TAG_RE.search(scrubbed)
                assert tag_match is not None
                after_tag = scrubbed[tag_match.end():].strip(" :-–—\t")
                full_without_tag = AGENT_TAG_RE.sub("", line).strip(" -*+:\t")
                if not full_without_tag:
                    continue
                if RESOLVED_RE.search(full_without_tag):
                    continue
                check_text = after_tag or full_without_tag
                if is_expired_reminder(check_text, note_date, today):
                    continue
                tasks.append(
                    {
                        "kind": "prose",
                        "path": rel,
                        "line": idx,
                        "text": check_text,
                    }
                )

    return tasks


def read_dashboard_updated(root: Path) -> date | None:
    """Read the Updated date from Life Dashboard.md preamble or frontmatter."""
    path = root / LIFE_DASHBOARD
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8-sig")
    fm, body = parse_frontmatter(text)

    # Prefer explicit "Updated Month D, YYYY" line in preamble (matches Orchestrator.md)
    preamble = body.split("\n## ", 1)[0]
    m = re.search(rf"\bUpdated\s+({MONTH_PATTERN})\s+(\d{{1,2}}),\s*(\d{{4}})\b", preamble, re.IGNORECASE)
    if m:
        try:
            return date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
        except ValueError:
            pass
    return parse_iso_date(fm.get("updated"))


def note_effective_date(path: Path, today: date) -> date | None:
    """Return a note's date (filename or frontmatter created), ignoring future dates."""
    candidates: list[date] = []
    fn_date = parse_iso_date(path.name)
    if fn_date and fn_date <= today:
        candidates.append(fn_date)
    try:
        head = path.read_text(encoding="utf-8-sig")[:1500]
        fm, _ = parse_frontmatter(head)
        cr_date = parse_iso_date(fm.get("created"))
        if cr_date and cr_date <= today:
            candidates.append(cr_date)
    except (OSError, UnicodeDecodeError):
        pass
    return max(candidates) if candidates else None


def check_staleness(root: Path, today: date) -> dict:
    """Implement the Orchestrator.md staleness check."""
    updated = read_dashboard_updated(root)
    if updated is None:
        return {"stale": False, "dashboard_updated": None, "newer_notes": [], "message": None}

    newer: list[tuple[date, str]] = []
    for folder_name in ("01 Daily", "00 Inbox"):
        folder = root / folder_name
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.md")):
            rel = path.relative_to(root).as_posix()
            if rel == CURRENT_BRIEFING or path.name == "Daily Notes.md":
                continue
            d = note_effective_date(path, today)
            if d and d > updated:
                newer.append((d, path.stem))

    newer.sort(key=lambda item: (item[0], item[1]))
    newer_names = [name for _, name in newer]
    days_old = (today - updated).days

    message = None
    if newer_names:
        links = ", ".join(f"[[{name}]]" for name in newer_names)
        message = f"Workspace sync? Newer notes since {MONTH_NAMES[updated.month]} {updated.day}: {links}."
    elif days_old >= 7:
        message = f"Workspace sync? [[Life Dashboard]] was last updated {format_long_date(updated)} ({days_old} days ago)."

    return {
        "stale": bool(message),
        "dashboard_updated": updated.isoformat(),
        "days_old": days_old,
        "newer_notes": newer_names,
        "message": message,
    }


def _clean_summary(text: str, max_len: int = 160) -> str:
    """Shorten a task/reminder line cleanly while keeping wikilinks intact."""
    # Remove trailing "(asked Month D)" parentheticals and duplicate reminder boilerplate
    cleaned = re.sub(r"\s*\(asked [^)]+\)\.?$", "", text).strip()
    cleaned = re.sub(
        r"\s*Remind me in the daily briefing[^.]*\.?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    # Strip leading date prefix like "By Wednesday, December 30, 2026, " or "Friday, January 1, 2027 — "
    cleaned = re.sub(
        rf"^(?:By\s+|Around\s+)?(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+)?"
        rf"(?:{MONTH_PATTERN})\s+\d{{1,2}}(?:,\s*\d{{4}})?(?:,\s*|\s*[—–-]\s*)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    if len(cleaned) <= max_len:
        return cleaned
    # Prefer ending cleanly at a sentence boundary when text is long
    first_sentence = re.match(r"^(.{30,}?[.!?])(?:\s|$)", cleaned)
    if first_sentence and len(first_sentence.group(1)) <= max_len:
        return first_sentence.group(1).strip()
    cut = cleaned[: max_len - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    # Avoid cutting inside an unclosed [[wikilink]]
    if cut.count("[[") > cut.count("]]"):
        cut = cut[: cut.rfind("[[")].rstrip(" ,;:-")
    return cut + "…"


def _primary_date_for_item(text: str, today: date) -> date | None:
    """Pick the primary due/reminder date from a dashboard line."""
    # Strip "(asked ...)" and "(added ...)" before scanning dates so ask-dates aren't treated as due dates
    stripped = re.sub(r"\((?:asked|added|as of|started|decided|updated)[^)]*\)", "", text, flags=re.IGNORECASE)
    explicit_dates = parse_dates_in_text(stripped, today.year)

    # If there's a "Remind me in the daily briefing on <Date>", prefer that date
    m_rem = re.search(
        rf"remind me in the (?:daily )?briefing on ({MONTH_PATTERN})\s+(\d{{1,2}})(?:,\s*(\d{{4}}))?",
        text,
        re.IGNORECASE,
    )
    if m_rem:
        month = MONTHS[m_rem.group(1).lower()]
        day = int(m_rem.group(2))
        if m_rem.group(3):
            year = int(m_rem.group(3))
        else:
            # Prefer an explicit year already attached to this same month/day on the line
            matching = [d for d in explicit_dates if d.month == month and d.day == day]
            if matching:
                return matching[0]
            year = today.year
        try:
            d = date(year, month, day)
            # Handle Dec <-> Jan year rollover when year omitted
            if not m_rem.group(3):
                if (today - d).days > 180:
                    d = date(year + 1, month, day)
                elif (d - today).days > 180:
                    d = date(year - 1, month, day)
            return d
        except ValueError:
            pass

    return explicit_dates[0] if explicit_dates else None


def collect_reminders(root: Path, today: date) -> dict[str, list[dict]]:
    """Collect dated reminders and upcoming 7-day items from Life Dashboard and Current Focus."""
    week_items: list[dict] = []
    attention_items: list[dict] = []
    seen_summaries: set[str] = set()

    dash_path = root / LIFE_DASHBOARD
    if dash_path.is_file():
        for idx, line in enumerate(dash_path.read_text(encoding="utf-8-sig").splitlines(), start=1):
            cb = CHECKBOX_RE.match(line)
            if not cb or cb.group(1).lower() == "x":
                continue
            body = cb.group(2).strip()
            target = _primary_date_for_item(body, today)
            if target is None:
                continue

            delta = (target - today).days
            is_asked_reminder = bool(REMINDER_ASK_RE.search(body))
            is_persistent = bool(PERSISTENT_REMINDER_RE.search(body))
            summary = _clean_summary(body)
            key = summary.lower()[:60]
            if key in seen_summaries:
                continue

            entry = {
                "date": target.isoformat(),
                "delta_days": delta,
                "label": format_short_date(target) if delta != 0 else "Today",
                "is_reminder": is_asked_reminder,
                "persistent": is_persistent,
                "summary": summary,
                "source": f"{LIFE_DASHBOARD}:{idx}",
            }

            if is_asked_reminder:
                if delta == 0 or (delta < 0 and is_persistent):
                    attention_items.append(entry)
                    seen_summaries.add(key)
                elif 1 <= delta <= 7:
                    week_items.append(entry)
                    seen_summaries.add(key)
            else:
                if 0 <= delta <= 7:
                    week_items.append(entry)
                    seen_summaries.add(key)

    # Also check Current Focus for dated financial checkpoint within 0-7 days
    focus_path = root / CURRENT_FOCUS
    if focus_path.is_file():
        for idx, line in enumerate(focus_path.read_text(encoding="utf-8-sig").splitlines(), start=1):
            if not line.lstrip().startswith("- "):
                continue
            if "savings" not in line.lower() and "checkpoint" not in line.lower():
                continue
            body = line.lstrip()[2:].strip()
            target = _primary_date_for_item(body, today)
            if target is None:
                continue
            delta = (target - today).days
            if 0 <= delta <= 7:
                summary = _clean_summary(body)
                key = summary.lower()[:60]
                if key not in seen_summaries:
                    week_items.append(
                        {
                            "date": target.isoformat(),
                            "delta_days": delta,
                            "label": format_short_date(target) if delta != 0 else "Today",
                            "is_reminder": False,
                            "persistent": False,
                            "summary": summary,
                            "source": f"{CURRENT_FOCUS}:{idx}",
                        }
                    )
                    seen_summaries.add(key)

    week_items.sort(key=lambda item: (item["date"], not item["is_reminder"]))
    attention_items.sort(key=lambda item: (item["date"], not item["is_reminder"]))
    return {"week_at_a_glance": week_items, "needs_attention": attention_items}


def check_vault_lint(root: Path) -> dict:
    """Run sibling vault-lint.py silently; return a calm one-line summary only if issues exist."""
    lint_path = Path(__file__).resolve().parent / "vault-lint.py"
    if not lint_path.is_file():
        return {"ok": True, "broken_links": 0, "frontmatter_issues": 0, "dirty_worktrees": 0, "message": None}
    try:
        spec = importlib.util.spec_from_file_location("vault_lint", lint_path)
        if not spec or not spec.loader:
            return {"ok": True, "broken_links": 0, "frontmatter_issues": 0, "dirty_worktrees": 0, "message": None}
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        result = mod.run_lint(root, include_daily=False, check_worktrees=True)
    except Exception:
        return {"ok": True, "broken_links": 0, "frontmatter_issues": 0, "dirty_worktrees": 0, "message": None}

    summary = result["summary"]
    broken = summary["broken_links"]
    fm = summary["frontmatter_issues"]
    dirty = summary["dirty_worktrees"]

    parts: list[str] = []
    if broken:
        parts.append(f"{broken} broken [[wikilink]]" + ("s" if broken != 1 else ""))
    if fm:
        parts.append(f"{fm} frontmatter/tag issue" + ("s" if fm != 1 else ""))
    if dirty:
        parts.append(f"{dirty} dirty worktree" + ("s" if dirty != 1 else ""))

    message = (
        f"Vault lint: {', '.join(parts)} — run `python Agents/Scripts/vault-lint.py` for details."
        if parts
        else None
    )
    return {
        "ok": not parts,
        "broken_links": broken,
        "frontmatter_issues": fm,
        "dirty_worktrees": dirty,
        "message": message,
    }


def _existing_created_date(briefing_path: Path, today: date) -> str:
    if briefing_path.is_file():
        try:
            fm, _ = parse_frontmatter(briefing_path.read_text(encoding="utf-8-sig"))
            if fm.get("created"):
                return fm["created"]
        except (OSError, UnicodeDecodeError):
            pass
    return today.isoformat()


def render_briefing(root: Path, today: date, report: dict) -> str:
    """Render a <= 30-line deterministic Current briefing.md."""
    briefing_path = root / CURRENT_BRIEFING
    created = _existing_created_date(briefing_path, today)

    week_bullets: list[str] = []
    for item in report["reminders"]["week_at_a_glance"]:
        suffix = " (reminder you asked for)" if item["is_reminder"] else ""
        week_bullets.append(f"- **{item['label']}{suffix}:** {item['summary']}")
    if not week_bullets:
        week_bullets.append("- No dated reminders or milestones in the next 7 days.")

    attention_bullets: list[str] = []
    for item in report["reminders"]["needs_attention"]:
        suffix = " (reminder you asked for)" if item["is_reminder"] else ""
        prefix = "Today" if item["delta_days"] == 0 else f"Overdue ({item['label']})"
        attention_bullets.append(f"- **{prefix}{suffix}:** {item['summary']}")
    if report["staleness"]["message"]:
        attention_bullets.append(f"- {report['staleness']['message']}")
    if report.get("lint", {}).get("message"):
        attention_bullets.append(f"- {report['lint']['message']}")
    if not attention_bullets:
        attention_bullets.append("- Nothing urgent or due today.")

    # Enforce Orchestrator.md <= 30-line cap (fixed template uses 22 lines -> 8 bullet slots)
    max_bullets = 8
    while len(week_bullets) + len(attention_bullets) > max_bullets:
        if len(week_bullets) > 3:
            week_bullets.pop()
        elif len(attention_bullets) > 3:
            attention_bullets.pop()
        else:
            break

    lines = [
        "---",
        "type: note",
        "status: todo",
        f"created: {created}",
        f"updated: {today.isoformat()}",
        "tags:",
        "  - agents",
        "  - planning",
        "---",
        "# Current briefing",
        "",
        f"{format_day_date(today)} (scheduled run — zero-token)",
        "",
        "## Week at a glance",
        "",
        *week_bullets,
        "",
        "## Needs attention",
        "",
        *attention_bullets,
        "",
        "## Agent tasks",
        "",
        "- No open agent tasks; nothing failed.",
    ]
    return "\n".join(lines[:30]) + "\n"


def build_report(root: Path, today: date) -> dict:
    tasks = collect_queue(root, today)
    staleness = check_staleness(root, today)
    reminders = collect_reminders(root, today)
    lint = check_vault_lint(root)
    report = {
        "today": today.isoformat(),
        "has_tasks": len(tasks) > 0,
        "task_count": len(tasks),
        "tasks": tasks,
        "reminders": reminders,
        "staleness": staleness,
        "lint": lint,
    }
    if not report["has_tasks"]:
        rendered = render_briefing(root, today, report)
        briefing_path = root / CURRENT_BRIEFING
        existing = briefing_path.read_text(encoding="utf-8-sig") if briefing_path.is_file() else ""
        report["briefing_changed"] = rendered != existing
    else:
        report["briefing_changed"] = None
    return report


def format_print_summary(report: dict) -> str:
    """Human-readable compact terminal summary for --print."""
    out = [f"Workspace Pre-Flight ({report['today']}) — 0 tokens"]
    out.append(f"Open agent tasks: {report['task_count']}")
    for t in report["tasks"]:
        out.append(f"  - [{t['kind']}] {t['path']}:{t['line']} -> {t['text']}")

    out.append("")
    out.append("Needs attention:")
    att = report["reminders"]["needs_attention"]
    if att:
        for item in att:
            prefix = "Today" if item["delta_days"] == 0 else f"Overdue ({item['label']})"
            out.append(f"  - {prefix}: {item['summary']}")
    if report["staleness"]["message"]:
        out.append(f"  - {report['staleness']['message']}")
    if report.get("lint", {}).get("message"):
        out.append(f"  - {report['lint']['message']}")
    if not att and not report["staleness"]["message"] and not report.get("lint", {}).get("message"):
        out.append("  - Nothing urgent or due today.")

    out.append("")
    out.append("Week at a glance (next 7 days):")
    week = report["reminders"]["week_at_a_glance"]
    if week:
        for item in week:
            tag = " [reminder]" if item["is_reminder"] else ""
            out.append(f"  - {item['label']}{tag}: {item['summary']}")
    else:
        out.append("  - No dated items in the next 7 days.")
    return "\n".join(out)


def write_briefing_atomic(root: Path, content: str) -> bool:
    """Write 00 Inbox/Current briefing.md atomically if changed. Returns True if written."""
    target = root / CURRENT_BRIEFING
    existing = target.read_text(encoding="utf-8-sig") if target.is_file() else ""
    if existing == content:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp, target)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Zero-token pre-flight check and briefing generator for the Workspace orchestrator."
    )
    parser.add_argument("--root", type=Path, default=ROOT_DEFAULT, help="Workspace root directory")
    parser.add_argument("--today", type=str, default=None, help="Override today's date (YYYY-MM-DD)")
    parser.add_argument("--check", action="store_true", help="Output pre-flight JSON report")
    parser.add_argument("--write-briefing", action="store_true", help="Write deterministic Current briefing.md when queue is empty")
    parser.add_argument("--print", dest="print_mode", action="store_true", help="Print a human-readable summary")
    parser.add_argument("--dry-run", action="store_true", help="Do not write any files")
    parser.add_argument("--out", type=Path, default=None, help="Write --check JSON to this path")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    today = parse_iso_date(args.today) if args.today else ny_today()
    if today is None:
        print(f"Error: invalid --today date: {args.today}", file=sys.stderr)
        return 1

    # Default to --print if no mode flag was specified
    if not (args.check or args.write_briefing or args.print_mode):
        args.print_mode = True

    report = build_report(root, today)

    if args.check:
        payload = json.dumps(report, indent=2)
        if args.out and not args.dry_run:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(payload + "\n", encoding="utf-8", newline="\n")
        else:
            print(payload)

    if args.print_mode:
        print(format_print_summary(report))

    if args.write_briefing:
        if report["has_tasks"]:
            print("Open agent tasks exist; skipping zero-token briefing write.", file=sys.stderr)
            return 10
        content = render_briefing(root, today, report)
        if args.dry_run:
            print(content, end="")
        else:
            changed = write_briefing_atomic(root, content)
            print("Updated 00 Inbox/Current briefing.md (zero-token)." if changed else "00 Inbox/Current briefing.md unchanged (zero-token).")

    return 10 if report["has_tasks"] else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"Error: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
