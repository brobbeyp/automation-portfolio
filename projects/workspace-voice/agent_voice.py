"""Reads one Herdr agent's replies aloud: which agent is on, its waiting replies, and the text to speak.

Command line, used by the buttons in Herdr:
    agent_voice.py toggle <terminal> <name>
    agent_voice.py press <start|stop|interrupt|replay|talk|send> <terminal> [<when clicked, in milliseconds since 1970>]
"""

import contextlib
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap
import time
from uuid import uuid4

from settings import APP_DATA, LAB, NAME, VENV


FOLDER = APP_DATA / "agent-voice"
APP = Path(__file__).resolve().with_name("app.py")
KEEP_AGENT = "--keep-agent"  # Tells the app that it was opened for the agent in agent.json
MUTEX = os.getenv("WORKSPACE_VOICE_MUTEX", r"Local\WorkspaceVoice-Lab" if LAB else r"Local\WorkspaceVoice")  # speak.ps1 looks for the same name (normal app only)
TERMINAL = re.compile(r"t[0-9a-z]{1,15}")  # Terminals on other machines look like "vps/t7"
LOCK_TIMEOUT = 5000  # Milliseconds
SUPPORTED_AGENTS = frozenset({"claude-code", "antigravity", "codex", "gemini", "gemini-cli"})  # Names from hc ls
BUTTONS = ("start", "stop", "interrupt", "replay", "talk", "send")
PRESS_LIMIT = 5  # Seconds a press in Herdr stays good, so the microphone never turns on late
MARKS_LIMIT = 2000  # Characters of a paragraph searched for marks at once; keeps odd text from freezing the window
PIECE_LIMIT = 150  # Characters; keeps the audio for one under 1 MiB, the largest message the connection accepts

kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel.CreateMutexW.restype = wintypes.HANDLE
kernel.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel.OpenMutexW.restype = wintypes.HANDLE
kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel.WaitForSingleObject.restype = wintypes.DWORD
kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
kernel.CloseHandle.argtypes = [wintypes.HANDLE]
SYNCHRONIZE = 0x100000
OWNED = (0x0, 0x80)  # Signaled, or abandoned by a program that crashed

app_mutex = None  # Held while this program is the running app


# One window

def own_mutex(name, timeout=0):
    """Take a named mutex for this thread. Returns its handle, or None if another program keeps it."""
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if kernel.WaitForSingleObject(handle, timeout) in OWNED:
        return handle
    kernel.CloseHandle(handle)
    return None


def free_mutex(handle):
    kernel.ReleaseMutex(handle)
    kernel.CloseHandle(handle)


@contextlib.contextmanager
def state_lock():
    """Keep opening, closing, on and off from overlapping. A stuck holder only delays the others.
    The thread holding it can take it again."""
    handle = own_mutex(MUTEX + "-state", LOCK_TIMEOUT)
    try:
        yield
    finally:
        if handle:
            free_mutex(handle)


def app_running():
    # Owning the mutex is what counts: the hook opens it for a moment to see whether it exists
    handle = kernel.OpenMutexW(SYNCHRONIZE, False, MUTEX)
    if not handle:
        return False
    if kernel.WaitForSingleObject(handle, 0) in OWNED:
        free_mutex(handle)
        return False
    kernel.CloseHandle(handle)
    return True


def open_app(keep_agent):
    """Become the one running app, starting off unless opened for an agent. Returns False if one is already open."""
    global app_mutex
    with state_lock():
        app_mutex = own_mutex(MUTEX)
        if app_mutex is None:
            return False
        if not keep_agent:
            clear()
        return True


def close_app():
    global app_mutex
    with state_lock():
        clear()
        if app_mutex is not None:
            free_mutex(app_mutex)
            app_mutex = None


def is_app_window(title, class_name):
    """Whether a window with these is the app's: the classic one is Tk's, the new one is WinForms'."""
    return title == NAME and (class_name == "TkTopLevel" or class_name.startswith("WindowsForms10."))


def find_window(user):
    """Return the app's visible or minimized top-level window, or None."""
    found = []
    enum_function = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [enum_function, wintypes.LPARAM]
    user.IsWindowVisible.argtypes = [wintypes.HWND]  # Also true while it is minimized
    for function in (user.GetWindowTextW, user.GetClassNameW):
        function.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

    def look(window, parameter):
        title, class_name = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(256)
        if user.IsWindowVisible(window):
            user.GetWindowTextW(window, title, len(title))
            user.GetClassNameW(window, class_name, len(class_name))
            if is_app_window(title.value, class_name.value):
                found.append(window)
        return not found  # Carry on until there is one

    user.EnumWindows(enum_function(look), 0)
    return found[0] if found else None


def show_window(timeout=5):
    """Bring the open window forward, waiting for it if it is still starting."""
    user = ctypes.WinDLL("user32")
    for function in (user.IsIconic, user.SetForegroundWindow):
        function.argtypes = [wintypes.HWND]
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    deadline = time.monotonic() + timeout
    while not (window := find_window(user)):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    if user.IsIconic(window):
        user.ShowWindow(window, 9)  # SW_RESTORE
    user.SetForegroundWindow(window)
    return True


def let_app_come_forward():
    """Herdr is in front, so Windows would otherwise refuse to let the app show its window."""
    ctypes.WinDLL("user32").AllowSetForegroundWindow(wintypes.DWORD(-1))  # Any program


# Which agent is on, and its replies

def patiently(change):
    """Retry a file change that fails because another program is reading the file at that moment."""
    for _ in range(20):
        try:
            return change()
        except PermissionError:
            time.sleep(0.02)
    return change()


def write(path, data):
    """Write JSON so that nobody reads half of it."""
    pending = path.with_name(f"{path.stem}-{uuid4().hex}.tmp")
    try:
        pending.write_text(json.dumps(data), encoding="utf-8")
        patiently(lambda: pending.replace(path))
    finally:
        pending.unlink(missing_ok=True)


def take(pattern):
    """Delete waiting files and return what the readable ones held, oldest first."""
    waiting = []
    for path in FOLDER.glob(pattern):
        with contextlib.suppress(OSError):
            waiting.append((path.stat().st_mtime_ns, path))
    taken = []
    for _, path in sorted(waiting):
        try:
            data = path.read_bytes()
            path.unlink()  # Before use, so one that can't be deleted yet is never used twice
        except OSError:
            continue
        with contextlib.suppress(ValueError):
            taken.append(json.loads(data))
    return taken


def clear():
    """Turn off and drop waiting replies and presses."""
    for path in [FOLDER / "agent.json", FOLDER / "controls.json", *FOLDER.glob("*.tmp"), *FOLDER.glob("reply-*"),
                 *FOLDER.glob("press-*")]:
        with contextlib.suppress(OSError):
            patiently(lambda: path.unlink(missing_ok=True))


def read_agent():
    """Return the agent that is on as {"terminal", "name"}, or None. Raises OSError if it can't be read now."""
    try:
        agent = json.loads((FOLDER / "agent.json").read_bytes())
        if TERMINAL.fullmatch(agent["terminal"]) and isinstance(agent["name"], str):
            return {"terminal": agent["terminal"], "name": agent["name"]}
    except (FileNotFoundError, KeyError, TypeError, ValueError):
        pass
    return None


def turn_on(terminal, name):
    """Choose the agent to read, opening the app if needed."""
    if not TERMINAL.fullmatch(terminal):
        raise ValueError("Not a terminal on this computer")
    name = " ".join(name.split())[:80] or terminal
    with state_lock():
        clear()
        FOLDER.mkdir(parents=True, exist_ok=True)
        write(FOLDER / "agent.json", {"terminal": terminal, "name": name})
        if not app_running():
            try:
                start_app()
            except OSError:
                clear()
                raise


def turn_off(terminal=None):
    """Turn off, or only if this terminal is still the one that is on. Returns whether it did."""
    with state_lock():
        if terminal is not None and (patiently(read_agent) or {}).get("terminal") != terminal:
            return False
        patiently(lambda: (FOLDER / "agent.json").unlink(missing_ok=True))
        clear()
        return True


def toggle(terminal, name):
    """Turn this agent off if it is being read now, or else on. The button in Herdr can show an older state."""
    let_app_come_forward()  # It does when turned off during a call
    with state_lock():
        if not (app_running() and turn_off(terminal)):
            turn_on(terminal, name)


def take_replies(terminal):
    """Delete every waiting reply and return the newest text from this terminal, or None."""
    newest = None
    for reply in take("reply-*.json"):
        with contextlib.suppress(KeyError, TypeError):
            if reply["terminal"] == terminal and isinstance(reply["text"], str):
                newest = reply["text"]
    return newest


# The app's call buttons, shown in Herdr

def press(button, terminal, clicked=None):
    """Ask the running app to press one of its buttons, if this terminal is the one that is on (or Stop)."""
    pressed = time.time() if clicked is None else float(clicked) / 1000  # Before any wait for the lock
    if button not in BUTTONS:
        raise ValueError("Not a button")
    if terminal is not None and (not isinstance(terminal, str) or not TERMINAL.fullmatch(terminal)):
        raise ValueError("Not a terminal on this computer")
    with state_lock():
        if not app_running():
            with contextlib.suppress(OSError):
                patiently(lambda: (FOLDER / "controls.json").unlink(missing_ok=True))
            raise ValueError("Workspace Voice is not running")
        if button != "stop" and (terminal is None or (patiently(read_agent) or {}).get("terminal") != terminal):
            raise ValueError("Workspace Voice is not on for this terminal")
        if button in ("start", "talk"):
            let_app_come_forward()  # It does when a key is missing
        FOLDER.mkdir(parents=True, exist_ok=True)
        write(FOLDER / f"press-{uuid4().hex}.json", {"terminal": terminal, "button": button, "time": pressed})


def take_presses(terminal, recording_since=None, allow_stop=False):
    """Delete every waiting press and return this terminal's recent ones in order. None only deletes them
    (unless allow_stop is true, which still accepts recent Stop presses).

    recording_since is when the recording that is on started. The microphone stays on until Send or Interrupt,
    so while recording those are good at any age if they were pressed after it started.
    """
    now = time.time()
    presses = []
    for waiting in take("press-*.json"):
        with contextlib.suppress(KeyError, TypeError):
            # One from the future is as suspect as an old one: the clock was changed. A second allows for its steps.
            button, age = waiting["button"], now - waiting["time"]
            if allow_stop and button == "stop" and -1 <= age <= PRESS_LIMIT:
                presses.append((waiting["time"], button))
                continue
            ends_recording = (button in ("send", "interrupt") and recording_since is not None
                              and waiting["time"] >= recording_since)
            if (terminal is not None and waiting["terminal"] == terminal and button in BUTTONS and age >= -1
                    and (ends_recording or button != "send" and age <= PRESS_LIMIT)):
                presses.append((waiting["time"], button))
    return [button for _, button in sorted(presses)]


def publish_controls(controls):
    """Tell Herdr which buttons can be pressed, or None when off."""
    path = FOLDER / "controls.json"
    if controls is None:
        path.unlink(missing_ok=True)
        return
    # Compared with the file itself, because turning on or off in Herdr removes it
    with contextlib.suppress(FileNotFoundError):
        if path.read_bytes() == json.dumps(controls).encode():
            return
    FOLDER.mkdir(parents=True, exist_ok=True)
    write(path, controls)


# Starting the app

def app_command():
    """Return the command and environment that open the app, with the same Python as its launcher."""
    python = VENV / "Scripts/pythonw.exe"
    if not python.is_file():
        raise FileNotFoundError("Workspace Voice is not set up yet. See Setup in README.md.")
    return [str(python), "-B", str(APP), KEEP_AGENT], dict(os.environ)


def start_app():
    command, environment = app_command()
    options = dict(env=environment, cwd=APP.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, close_fds=True)
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        # Herdr may end everything in the job it ran this command in
        subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
    except PermissionError:  # The job doesn't allow leaving it
        subprocess.Popen(command, creationflags=flags, **options)


# Checking on the agent

HC_FAILURES = (OSError, subprocess.SubprocessError, AttributeError, KeyError, TypeError, ValueError)  # No clear answer


def hc_program():
    """Return the installed hc.exe, or the first on PATH. Raises FileNotFoundError without one.

    Windows would look in the current folder first, often a downloaded repo, so only full paths are used.
    A .cmd or .bat is never used, because it would read the spoken words as more commands.
    """
    local = os.environ.get("LOCALAPPDATA", "")
    folders = [Path(local) / "Programs/herdr-core"] if Path(local).is_absolute() else []
    folders += [Path(entry.strip('"')) for entry in os.environ.get("PATH", "").split(os.pathsep)]
    for folder in folders:
        program = folder / "hc.exe"
        if folder.is_absolute() and program.is_file():
            return str(program)
    raise FileNotFoundError("hc.exe was not found")


def notepad_program():
    """Return Notepad's full path, so that one in the current folder is never started instead."""
    windows = Path(os.environ.get("SystemRoot", ""))
    if not windows.is_absolute():
        raise FileNotFoundError("The Windows folder was not found")
    return str(windows / "System32/notepad.exe")


def list_terminals(environment=None):
    """Return what hc ls prints."""
    return subprocess.run([hc_program(), "ls"], stdin=subprocess.DEVNULL, capture_output=True, timeout=8, check=True,
                          env=environment, creationflags=subprocess.CREATE_NO_WINDOW).stdout


def find_agent(terminal, environment=None):
    """Return what Herdr says about the supported agent in this terminal, or None if none is running there.

    Blocks, so call it off the main thread. Raises one of HC_FAILURES without a clear answer.
    """
    terminals = {item["address"]: item for item in json.loads(list_terminals(environment))["terminals"]}
    found = terminals.get(terminal)
    if found is None or found.get("agent") not in SUPPORTED_AGENTS or found.get("state") != "live":
        return None
    return found


def agent_gone(terminal):
    """True only if Herdr answers and the terminal no longer runs a supported agent.

    Blocks, so call it off the main thread.
    """
    try:
        return find_agent(terminal) is None
    except HC_FAILURES:
        return False


# Text to speak

FENCE = re.compile(r"\s*(?:>\s?)*(?:[-*+]\s+|\d+[.)]\s+)?(`{3,}(?=[^`]*$)|~{3,})")
TABLE_RULE = re.compile(r"\s*(?:\|\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?|:?-+:?\s*(?:\|\s*:?-+:?\s*)+\|?)\s*")
RULE = re.compile(r"\s*(?:([-*_])(?:\s*\1){2,}|=+|-+)\s*")
REFERENCE_LINK = re.compile(r"\s*\[[^\]]+\]:\s*\S+.*")
HEADING = re.compile(r"\s*#{1,6}\s+(.*?)(?:\s+#+)?\s*")
BULLET = re.compile(r"\s*(?:[-*+]|(\d+)[.)])\s+(?:\[[ xX]\]\s+)?(.*)")
TARGET = r"\((?:[^()]|\([^()]*\))*\)"
WEB_ADDRESS = re.compile(r"<?\b(?:https?://|www\.)[^\s<>]*[^\s<>.,;:!?)\]'\"*]>?", re.IGNORECASE)
ABBREVIATIONS = ("Dr", "Mr", "Mrs", "Ms", "Prof", "St", "No", "vs", "approx", r"[Ee]\.g", r"[Ii]\.e")
SENTENCE_END = re.compile("".join(rf"(?<!\b{word}(?=\.))" for word in ABBREVIATIONS) + r"[.!?…][\"')\]”’]*(?=\s|$)")


def speech_text(markdown):
    """Turn a Markdown reply into text to read aloud, or "" if nothing in it can be read."""
    parts = []
    for block in text_blocks(markdown):
        text = " ".join(map(plain_text, textwrap.wrap(block, MARKS_LIMIT, break_on_hyphens=False)))
        if not any(character.isalnum() for character in text):
            continue
        if not re.search(r"[.!?:…][\"')\]”’]*$", text):
            text = text.rstrip(",;") + "."
        parts.append(text)
    return " ".join(parts)


def speech_pieces(text):
    """Split text to speak into sentences, and long ones between words, each ending in a space."""
    start = 0
    for end in [*(match.end() for match in SENTENCE_END.finditer(text)), len(text)]:
        for piece in textwrap.wrap(text[start:end].strip(), PIECE_LIMIT, break_on_hyphens=False):
            yield piece + " "
        start = end


def text_blocks(markdown):
    """Yield each heading, list item and paragraph on one line, without code blocks or tables."""
    lines = markdown.splitlines()
    block = []
    fence = None
    table = False
    for index, line in enumerate(lines):
        if fence:
            closing = line.strip().lstrip("> ")
            if len(closing) >= len(fence) and not closing.strip(fence[0]):
                fence = None
            continue
        opening = FENCE.match(line)
        line = re.sub(r"^\s*(?:>\s?)+", "", line)
        table = "|" in line and (table or line.lstrip().startswith("|") and line.rstrip().endswith("|")
                                 or index + 1 < len(lines) and "|" in lines[index + 1]
                                 and TABLE_RULE.fullmatch(lines[index + 1].lstrip("> ")) is not None)
        heading = HEADING.fullmatch(line)
        bullet = BULLET.fullmatch(line)
        skipped = (opening or table or not line.strip() or RULE.fullmatch(line) or REFERENCE_LINK.fullmatch(line))
        if block and (skipped or heading or bullet):
            yield " ".join(block)
            block = []
        if opening:
            fence = opening[1]
        elif skipped:
            continue
        elif heading:
            yield heading[1]
        elif bullet:
            block = [f"{bullet[1]}. {bullet[2]}" if bullet[1] else bullet[2]]
        else:
            block.append(line.strip())
    if block:
        yield " ".join(block)


def plain_text(text):
    """Remove Markdown marks and web addresses, keeping the text of links and inline code."""
    text = text.replace("\0", "")
    kept = []

    def keep(match):
        kept.append(match[match.lastindex].strip())
        return f"\0{len(kept) - 1}\0"

    text = re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)|\\([!-/:-@\[-`{-~])", keep, text)
    text = re.sub(r"!?\[([^\[\]]*)\](?:" + TARGET + r"|\[[^\[\]]*\])", r"\1", text)
    text = re.sub(r"\[\[(?:[^\[\]|]*\|)?([^\[\]|]+)\]\]", r"\1", text)
    text = WEB_ADDRESS.sub("", text)
    for _ in range(2):  # Again for marks inside marks
        text = re.sub(r"(\*{1,3}|~~)(?=\S)(.+?)(?<=\S)\1", r"\2", text)
        text = re.sub(r"(?<!\w)(_{1,3})(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", text)
    text = re.sub("\0(\\d+)\0", lambda match: kept[int(match[1])], text)
    text = WEB_ADDRESS.sub("", text)
    text = re.sub(r"\(\s*\)|<\s*>", "", text)
    text = re.sub(r"\s+([.,;:!?])(?=\s|$)", r"\1", text)
    return " ".join(text.split())


def main(arguments):
    try:
        if len(arguments) == 3 and arguments[0] == "toggle":
            toggle(*arguments[1:])
        elif len(arguments) in (3, 4) and arguments[0] == "press":
            press(*arguments[1:])
        else:
            raise ValueError("Use: agent_voice.py toggle <terminal> <name>, or press <button> <terminal> [<clicked>]")
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
