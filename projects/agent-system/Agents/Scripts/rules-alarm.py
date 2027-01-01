"""Tell Peter when a rules file changed.

Claude Code runs this after every shell command and file edit (PostToolUse hooks in
~/.claude/settings.json). Antigravity runs it before every model call, so also after every
tool call (PreInvocation in .agents/hooks.json, with --harness antigravity). Antigravity's
own PostToolUse hooks cannot show a message.

It compares the rules files with how they looked last time. Both tools share that record,
so each change is reported once, by whichever tool notices it first. It cannot block or
undo a change. Edits made with Claude Code's Edit or Write tools are not reported, because
Claude Code already asked Peter about those.

A reported change may be Peter's own, for example made in Obsidian.
Standard library only. State and a log of alarms are kept in ~/.claude/rules-alarm/.
"""

import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

HOME = Path(os.environ.get("RULES_ALARM_HOME") or Path.home())  # Tests use a pretend home
WORKSPACE = HOME / "Documents/Workspace"
STATE = HOME / ".claude/rules-alarm/state.json"
LOG = HOME / ".claude/rules-alarm/alarms.log"
NAMES = ("AGENTS.md", "CLAUDE.md")
ANTIGRAVITY = sys.argv[1:] == ["--harness", "antigravity"]


def rules_files():
    files = [WORKSPACE / name for name in NAMES]
    files += [WORKSPACE / ".gitignore", WORKSPACE / ".codex/config.toml", WORKSPACE / ".agents/hooks.json"]
    # Scripts that run by themselves
    files += (WORKSPACE / "Agents/Scripts" / name for name in ("rules-alarm.py", "run-orchestrator.ps1", "speak.ps1"))
    files += (WORKSPACE / "Agents/Rules").glob("*.md")
    files += (WORKSPACE / ".codex/rules").glob("*.rules")
    for folder in (".agents/agents", ".claude/agents"):
        files += (WORKSPACE / folder).glob("*.md")
    # Build folders (*-wt) hold copies that come and go
    files += (repo / name for repo in (WORKSPACE / "Code").glob("*") if not repo.name.endswith("-wt")
              for name in NAMES)
    for folder in (WORKSPACE / ".claude", HOME / ".claude"):
        files += (folder / name for name in ("settings.json", "settings.local.json"))
    return files


def fingerprint(path):
    data = path.read_bytes()
    if path.name in ("settings.json", "settings.local.json"):
        # Claude Code saves things like the theme here itself, so watch only what controls agents
        try:
            settings = json.loads(data)
            watched = {key: settings.get(key) for key in ("permissions", "hooks", "disableAllHooks")}
            data = json.dumps(watched, sort_keys=True).encode()
        except (ValueError, AttributeError):
            pass  # Broken JSON: compare the whole file
    return hashlib.sha256(data).hexdigest()


def look():
    found = {}
    for path in rules_files():
        try:
            found[path.as_posix()] = fingerprint(path)
        except FileNotFoundError:
            pass
    return found


def approved_path(call):
    """The file an Edit or Write call changed, in the form used by look()."""
    if call.get("tool_name") not in ("Edit", "Write"):
        return None
    path = (call.get("tool_input") or {}).get("file_path")
    return os.path.normcase(os.path.abspath(path)) if path else None


def tell(for_peter, for_agent=None):
    """Print the message in the form the running tool accepts."""
    if ANTIGRAVITY:
        # Strict format: any other key makes Antigravity drop the whole message
        step = {"systemMessage": for_agent or for_peter, "metadata": {"user_markdown": for_peter}}
        print(json.dumps({"injectSteps": [{"systemMessage": step}]}))
        return
    message = {"systemMessage": for_peter}
    if for_agent:
        message["hookSpecificOutput"] = {"hookEventName": "PostToolUse", "additionalContext": for_agent}
    print(json.dumps(message))


def main(call):
    now = look()
    try:
        before = json.loads(STATE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        before = None
    if now == before:
        return False

    STATE.parent.mkdir(parents=True, exist_ok=True)
    draft = STATE.with_name(f"state-{os.getpid()}.tmp")
    draft.write_text(json.dumps(now, indent=1), encoding="utf-8")
    draft.replace(STATE)
    if before is None:
        return False  # First run: nothing to compare with

    approved = approved_path(call)
    changes = []
    for path in sorted(before.keys() | now.keys()):
        if before.get(path) != now.get(path) and os.path.normcase(os.path.abspath(path)) != approved:
            kind = "new" if path not in before else "deleted" if path not in now else "changed"
            changes.append(f"{path} ({kind})")
    if not changes:
        return False

    listed = "; ".join(changes)
    session = call.get("session_id") or call.get("conversationId") or "?"
    with LOG.open("a", encoding="utf-8") as log:
        log.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {listed} [session {session}]\n")
    tell(f"RULES FILE CHANGED: {listed}. If this wasn't you, ask to see the difference before going on.",
         f"Rules files changed since the last check: {listed}. Peter, another session or a command "
         "may have done it. Tell Peter in your next message, and do not change them back unless he asks.")
    return True


if __name__ == "__main__":
    call, told = {}, False
    try:
        call = json.loads(sys.stdin.buffer.read() or b"{}")
        told = main(call)
    except Exception as error:  # A broken alarm must say so, not fail silently
        # Antigravity checks many times a turn: complain only at the start of one
        if not (ANTIGRAVITY and call.get("invocationNum")):
            tell(f"The rules file alarm is not working: {type(error).__name__}: {error}")
            told = True
    if ANTIGRAVITY and not told:
        print("{}")  # Antigravity expects JSON every time
