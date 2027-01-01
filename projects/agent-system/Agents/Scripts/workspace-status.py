"""Zero-token Workspace status and weekly-sync prep CLI.

Prints a compact, deterministic digest of:
- Freshness of Life Dashboard.md and Current Focus.md
- Newer 01 Daily/ and 00 Inbox/ notes since last dashboard update
- Open #agent tasks and Agent Task notes
- Needs-attention and next-7-day dated items
- Current 00 Inbox/ inventory (excluding Current briefing.md)
- Aggregated stats from Agents/Logs/Build reviews.md

Standard library only. Read-only. Zero LLM tokens.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import importlib.util
import json
from pathlib import Path
import re
import sys


SCRIPT_DIR = Path(__file__).resolve().parent
PREFLIGHT_PATH = SCRIPT_DIR / "orchestrator-preflight.py"
_SPEC = importlib.util.spec_from_file_location("orchestrator_preflight", PREFLIGHT_PATH)
assert _SPEC and _SPEC.loader
PREFLIGHT = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(PREFLIGHT)

BUILD_REVIEWS = "Agents/Logs/Build reviews.md"


def read_focus_updated(root: Path) -> date | None:
    path = root / PREFLIGHT.CURRENT_FOCUS
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8-sig")
    fm, body = PREFLIGHT.parse_frontmatter(text)
    d = PREFLIGHT.parse_iso_date(fm.get("updated"))
    if d:
        return d
    preamble = body.split("\n## ", 1)[0]
    m = re.search(
        rf"\bUpdated\s+({PREFLIGHT.MONTH_PATTERN})\s+(\d{{1,2}}),\s*(\d{{4}})\b",
        preamble,
        re.IGNORECASE,
    )
    if m:
        try:
            return date(int(m.group(3)), PREFLIGHT.MONTHS[m.group(1).lower()], int(m.group(2)))
        except ValueError:
            pass
    return None


def list_inbox_notes(root: Path, today: date) -> list[dict]:
    inbox = root / "00 Inbox"
    if not inbox.is_dir():
        return []
    items: list[dict] = []
    for path in sorted(inbox.glob("*.md")):
        if path.name == Path(PREFLIGHT.CURRENT_BRIEFING).name:
            continue
        try:
            head = path.read_text(encoding="utf-8-sig")[:1500]
            fm, _ = PREFLIGHT.parse_frontmatter(head)
        except (OSError, UnicodeDecodeError):
            fm = {}
        eff = PREFLIGHT.note_effective_date(path, today)
        items.append(
            {
                "name": path.stem,
                "path": path.relative_to(root).as_posix(),
                "type": fm.get("type", ""),
                "status": fm.get("status", ""),
                "date": eff.isoformat() if eff else None,
            }
        )
    return items


def summarize_build_reviews(root: Path) -> dict:
    """Parse the Markdown table in Agents/Logs/Build reviews.md into summary stats."""
    path = root / BUILD_REVIEWS
    if not path.is_file():
        return {"exists": False, "count": 0}

    rows: list[dict[str, str]] = []
    headers: list[str] | None = None
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if all(re.fullmatch(r"[:\-\s]+", c) for c in cells if c):
            continue
        if headers is None:
            headers = [c.lower() for c in cells]
            continue
        if len(cells) < len(headers):
            cells += [""] * (len(headers) - len(cells))
        rows.append(dict(zip(headers, cells)))

    tiers = Counter()
    builders = Counter()
    reviewers = Counter()
    minutes: list[float] = []
    findings_h = findings_m = findings_l = 0
    real_total = rejected_total = 0
    limit_notes: list[str] = []

    for row in rows:
        tier = row.get("tier", "").strip()
        if tier:
            tiers[tier] += 1
        builder = row.get("builder", "").strip()
        if builder:
            builders[builder] += 1
        reviewer = row.get("reviewer (model, effort)", row.get("reviewer", "")).strip()
        if reviewer:
            reviewers[reviewer] += 1

        m_min = re.search(r"(\d+(?:\.\d+)?)", row.get("minutes", ""))
        if m_min:
            minutes.append(float(m_min.group(1)))

        m_find = re.search(r"(\d+)\s*/\s*(\d+)\s*/\s*(\d+)", row.get("findings h/m/l", ""))
        if m_find:
            findings_h += int(m_find.group(1))
            findings_m += int(m_find.group(2))
            findings_l += int(m_find.group(3))

        m_rr = re.search(r"(\d+)\s*/\s*(\d+)", row.get("real / rejected", ""))
        if m_rr:
            real_total += int(m_rr.group(1))
            rejected_total += int(m_rr.group(2))

        limit = row.get("limit hit", "").strip()
        if limit and limit.lower() != "none":
            limit_notes.append(f"{row.get('date', '?')}: {limit}")

    return {
        "exists": True,
        "count": len(rows),
        "tiers": dict(tiers),
        "builders": dict(builders),
        "reviewers": dict(reviewers),
        "avg_minutes": round(sum(minutes) / len(minutes), 2) if minutes else None,
        "findings_hml": {"high": findings_h, "medium": findings_m, "low": findings_l},
        "real_vs_rejected": {"real": real_total, "rejected": rejected_total},
        "limit_notes": limit_notes,
    }


def build_status(root: Path, today: date) -> dict:
    preflight = PREFLIGHT.build_report(root, today)
    focus_updated = read_focus_updated(root)
    return {
        "today": today.isoformat(),
        "freshness": {
            "life_dashboard_updated": preflight["staleness"]["dashboard_updated"],
            "life_dashboard_days_old": preflight["staleness"].get("days_old"),
            "current_focus_updated": focus_updated.isoformat() if focus_updated else None,
            "current_focus_days_old": (today - focus_updated).days if focus_updated else None,
            "newer_notes_since_dashboard": preflight["staleness"]["newer_notes"],
            "staleness_message": preflight["staleness"]["message"],
        },
        "agent_tasks": preflight["tasks"],
        "reminders": preflight["reminders"],
        "inbox": list_inbox_notes(root, today),
        "build_reviews": summarize_build_reviews(root),
    }


def format_status(data: dict) -> str:
    fr = data["freshness"]
    out = [f"Workspace Status ({data['today']}) — 0 tokens", ""]

    out.append("Freshness:")
    out.append(
        f"  Life Dashboard : {fr['life_dashboard_updated'] or 'missing'}"
        + (f" ({fr['life_dashboard_days_old']}d old)" if fr["life_dashboard_days_old"] is not None else "")
    )
    out.append(
        f"  Current Focus  : {fr['current_focus_updated'] or 'missing'}"
        + (f" ({fr['current_focus_days_old']}d old)" if fr["current_focus_days_old"] is not None else "")
    )
    if fr["newer_notes_since_dashboard"]:
        out.append("  Newer notes    : " + ", ".join(fr["newer_notes_since_dashboard"]))
    else:
        out.append("  Newer notes    : none since last dashboard update")

    out.append("")
    out.append(f"Open agent tasks ({len(data['agent_tasks'])}):")
    if data["agent_tasks"]:
        for t in data["agent_tasks"]:
            out.append(f"  - [{t['kind']}] {t['path']}:{t['line']} -> {t['text']}")
    else:
        out.append("  - None")

    out.append("")
    out.append("Needs attention:")
    att = data["reminders"]["needs_attention"]
    for item in att:
        prefix = "Today" if item["delta_days"] == 0 else f"Overdue ({item['label']})"
        out.append(f"  - {prefix}: {item['summary']}")
    if fr["staleness_message"]:
        out.append(f"  - {fr['staleness_message']}")
    if not att and not fr["staleness_message"]:
        out.append("  - Nothing urgent or due today.")

    out.append("")
    out.append("Next 7 days:")
    week = data["reminders"]["week_at_a_glance"]
    if week:
        for item in week:
            tag = " [reminder]" if item["is_reminder"] else ""
            out.append(f"  - {item['label']}{tag}: {item['summary']}")
    else:
        out.append("  - None")

    out.append("")
    out.append(f"00 Inbox ({len(data['inbox'])} notes, excluding Current briefing):")
    for note in data["inbox"]:
        meta = [p for p in (note["type"], note["status"], note["date"]) if p]
        meta_str = f" ({', '.join(meta)})" if meta else ""
        out.append(f"  - {note['name']}{meta_str}")

    br = data["build_reviews"]
    out.append("")
    if br.get("exists"):
        out.append(f"Build reviews log ({br['count']} builds):")
        if br["count"] > 0:
            hml = br["findings_hml"]
            rr = br["real_vs_rejected"]
            avg = f"{br['avg_minutes']} min" if br["avg_minutes"] is not None else "n/a"
            out.append(f"  Avg review time  : {avg}")
            out.append(f"  Findings H/M/L   : {hml['high']}/{hml['medium']}/{hml['low']} (real/rejected: {rr['real']}/{rr['rejected']})")
            if br["builders"]:
                out.append("  Builders         : " + ", ".join(f"{k} ({v})" for k, v in br["builders"].items()))
            if br["reviewers"]:
                out.append("  Reviewers        : " + ", ".join(f"{k} ({v})" for k, v in br["reviewers"].items()))
            if br["limit_notes"]:
                out.append("  Quota/limit notes:")
                for ln in br["limit_notes"]:
                    out.append(f"    - {ln}")
    else:
        out.append("Build reviews log: not present")

    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-token Workspace status & weekly sync digest.")
    parser.add_argument("--root", type=Path, default=PREFLIGHT.ROOT_DEFAULT, help="Workspace root directory")
    parser.add_argument("--today", type=str, default=None, help="Override today's date (YYYY-MM-DD)")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output structured JSON")
    args = parser.parse_args(argv)

    today = PREFLIGHT.parse_iso_date(args.today) if args.today else PREFLIGHT.ny_today()
    if today is None:
        print(f"Error: invalid --today date: {args.today}", file=sys.stderr)
        return 1

    status = build_status(args.root.resolve(), today)
    if args.as_json:
        print(json.dumps(status, indent=2))
    else:
        print(format_status(status))
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
