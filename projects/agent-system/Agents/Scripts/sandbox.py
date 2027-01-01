"""Sandboxed /build orchestrator running Docker containers inside WSL2 `builds`.

Every build runs inside isolated, hardened Docker containers in the dedicated
WSL2 distro `builds` (which has automount=false and interop=false):
- No Windows folders, no Docker socket, and no API keys ever enter a container.
- Builder and reviewer run on separate internal Docker networks behind
  provider-specific HTTPS CONNECT allowlist proxies.
- Reviewer containers mount `/workspace` read-only (`:ro`).
- Gate/test containers run with `--network=none` and zero credentials.
- Commits leave `builds` through a throwaway `--network=none` container via
  `git bundle` streamed over stdout.
- Container output is truncated and marked untrusted before the lead agent reads it.
- The gate counts tests run, failed and skipped, and says INCOMPLETE when tests are missing.
- `merge` (Peter's approval) first runs any saved Windows checks in a temporary worktree.

Phase 1-3 (OpenCode) supports:
  - Default pair: builder = agy (Antigravity CLI), reviewer = claude (Claude Code)
  - Swapped pair: builder = claude (Claude Code), reviewer = agy (Antigravity CLI)
  - Opt-in local stage (only when Peter explicitly names it): opencode
    (locked strictly to ollama/qwen3-coder:30b, zero internet, narrow HTTP path
    proxy to Windows loopback Ollama via an ephemeral stdio bridge).
  (Codex stays disabled until Peter upgrades to a paid ChatGPT plan.)
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable, NamedTuple
import urllib.request

WSL_DISTRO = "builds"
SANDBOX_ROOT = "/home/builder/sandbox"
BUILDS_DIR = f"{SANDBOX_ROOT}/builds"
OLLAMA_BRIDGE_SCRIPT = f"{SANDBOX_ROOT}/ollama_wsl_bridge.py"
OLLAMA_BRIDGE_SOCK = f"{SANDBOX_ROOT}/ollama-sock/bridge.sock"
OPENCODE_ALLOWED_MODEL = "ollama/qwen3-coder:30b"

IMAGES = {
    "agy": "sandbox-agy:v1",
    "claude": "sandbox-claude:v1",
    "opencode": "sandbox-opencode:v1",
    "test": "sandbox-test:v1",
    "proxy": "sandbox-proxy:v1",
}

NETWORKS = {
    "agy": ("agy_net", "http://agy-proxy:3128"),
    "claude": ("claude_net", "http://claude-proxy:3128"),
}

COMPANY = {
    "agy": "google",
    "claude": "anthropic",
    "codex": "openai",
    "opencode": "local",
}

ENABLED_BUILDERS = ("agy", "claude", "opencode")
ENABLED_REVIEWERS = ("claude", "agy", "opencode")
ENABLED_FIXERS = ("agy", "claude", "opencode")

FORBIDDEN_ENV_KEYS = (
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
)

PROTECTED_PATTERNS = (
    re.compile(r"(^|/)AGENTS\.md$", re.IGNORECASE),
    re.compile(r"(^|/)CLAUDE\.md$", re.IGNORECASE),
    re.compile(r"(^|/)\.gitignore$", re.IGNORECASE),
    re.compile(r"(^|/)\.claude/"),
    re.compile(r"(^|/)\.codex/"),
    re.compile(r"(^|/)\.agents/"),
    re.compile(r"(^|/)Agents/Rules/", re.IGNORECASE),
    re.compile(r"(^|/)settings\.json$", re.IGNORECASE),
    re.compile(r"(^|/)hooks\.json$", re.IGNORECASE),
)

MAX_UNTRUSTED_CHARS = 12_000
MAX_UNTRUSTED_LINES = 200
BUILD_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
AUTH_CACHE_TTL_SECONDS = 4 * 3600
VALID_TIERS = ("normal", "risky")
VALID_EFFORTS = ("low", "medium", "high", "xhigh", "max")

UNKNOWN = "unknown"
MODEL_STAGES = ("build", "fix", "review", "review-spec")
MAX_SKIPPED_NAMES = 20

NEXT_BUILDS_FILE = Path(__file__).resolve().parent.parent / "Logs" / "Next Builds.md"
NEXT_REMIND_DAYS = 7
NEXT_EXPIRE_DAYS = 14
NEXT_MAX_ITEMS = 10


def resolve_effort(
    stage: str,
    tier: str,
    explicit: str | None = None,
    *,
    is_recheck: bool = False,
) -> str:
    """Choose stage- and tier-appropriate reasoning effort when not explicitly set."""
    if explicit is not None:
        return explicit
    norm_tier = tier if tier in VALID_TIERS else "normal"
    if stage in ("build", "fix"):
        return "high" if norm_tier == "risky" else "medium"
    if stage == "review-spec":
        return "high"
    if stage == "review":
        if is_recheck and norm_tier == "normal":
            return "medium"
        return "high"
    return "medium"


def next_stage_log(meta: dict, prefix: str) -> str:
    """Allocate a non-overwriting relative log path (e.g., logs/review-1.log)."""
    pat = re.compile(rf"^logs/{re.escape(prefix)}-(\d+)\.log$")
    max_idx = 0
    for st in meta.get("stages", []):
        m = pat.match(str(st.get("log", "")))
        if m:
            max_idx = max(max_idx, int(m.group(1)))
    return f"logs/{prefix}-{max_idx + 1}.log"


def is_auth_fresh(meta: dict, tool: str, *, ttl_seconds: int = AUTH_CACHE_TTL_SECONDS) -> bool:
    """Return True if `tool` was verified within `ttl_seconds` for this build."""
    ts = (meta.get("auth_verified_at") or {}).get(tool)
    if not ts:
        return False
    try:
        verified = datetime.fromisoformat(ts)
        if verified.tzinfo is None:
            verified = verified.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - verified).total_seconds()
        return 0 <= age < ttl_seconds
    except ValueError:
        return False


def ensure_auth(meta: dict, tool: str, *, force: bool = False) -> bool:
    """Verify auth if not freshly cached in meta. Returns True if a live check ran."""
    if not force and is_auth_fresh(meta, tool):
        return False
    check_subscription_auth(tool)
    meta.setdefault("auth_verified_at", {})[tool] = datetime.now(timezone.utc).isoformat()
    return True


def die(msg: str, code: int = 2) -> None:
    print(f"SANDBOX REFUSED: {msg}", file=sys.stderr)
    sys.exit(code)


def sanitize_task_name(task: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", task.strip()).strip("-.")
    if not cleaned:
        die(f"invalid task name: {task!r}")
    return cleaned[:40]


def validate_build_id(build_id: str) -> str:
    if not BUILD_ID_RE.match(build_id):
        die(f"invalid build id: {build_id!r}")
    return build_id


def validate_pair(builder: str, reviewer: str, fixer: str | None = None) -> None:
    if builder not in ENABLED_BUILDERS:
        die(
            f"builder '{builder}' is not enabled "
            f"(allowed: {', '.join(ENABLED_BUILDERS)}). "
            "No tool may be chosen automatically outside the enabled defaults."
        )
    if reviewer not in ENABLED_REVIEWERS:
        die(
            f"reviewer '{reviewer}' is not enabled "
            f"(allowed: {', '.join(ENABLED_REVIEWERS)})."
        )
    if fixer is not None and fixer not in ENABLED_FIXERS:
        die(
            f"fixer '{fixer}' is not enabled "
            f"(allowed: {', '.join(ENABLED_FIXERS)})."
        )
    if COMPANY[builder] == COMPANY[reviewer]:
        die(
            f"builder '{builder}' and reviewer '{reviewer}' are from the same company "
            f"({COMPANY[builder]}); cross-company review is required."
        )


def validate_opencode_model(model: str | None) -> str:
    if model is None:
        return OPENCODE_ALLOWED_MODEL
    if model != OPENCODE_ALLOWED_MODEL:
        die(
            f"OpenCode model '{model}' refused: only local '{OPENCODE_ALLOWED_MODEL}' "
            "is permitted."
        )
    return model


class OllamaBridge:
    """Ephemeral Windows 127.0.0.1:11434 <-> WSL2 Unix socket bridge for OpenCode stages."""

    HDR = struct.Struct("!BII")
    T_OPEN, T_DATA, T_CLOSE = 1, 2, 3

    def __init__(self, host: str = "127.0.0.1", port: int = 11434):
        self.host = host
        self.port = port
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._write_lock = threading.Lock()
        self._sockets: dict[int, socket.socket] = {}
        self._stop = threading.Event()

    def _send_frame(self, ftype: int, cid: int, data: bytes = b"") -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            return
        with self._write_lock:
            try:
                proc.stdin.write(self.HDR.pack(ftype, cid, len(data)) + data)
                proc.stdin.flush()
            except Exception:
                pass

    def _pump_socket(self, cid: int, sock: socket.socket) -> None:
        try:
            while not self._stop.is_set():
                chunk = sock.recv(32768)
                if not chunk:
                    break
                self._send_frame(self.T_DATA, cid, chunk)
        except Exception:
            pass
        finally:
            self._sockets.pop(cid, None)
            try:
                sock.close()
            except Exception:
                pass
            self._send_frame(self.T_CLOSE, cid)

    def _read_exact(self, stream, n: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < n:
            chunk = stream.read(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _read_loop(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        try:
            while not self._stop.is_set():
                hdr = self._read_exact(proc.stdout, self.HDR.size)
                if hdr is None:
                    break
                ftype, cid, length = self.HDR.unpack(hdr)
                payload = self._read_exact(proc.stdout, length) if length else b""
                if payload is None:
                    break
                if ftype == self.T_OPEN:
                    try:
                        s = socket.create_connection((self.host, self.port), timeout=10)
                        self._sockets[cid] = s
                        threading.Thread(target=self._pump_socket, args=(cid, s), daemon=True).start()
                    except Exception:
                        self._send_frame(self.T_CLOSE, cid)
                elif ftype == self.T_DATA:
                    s = self._sockets.get(cid)
                    if s is not None:
                        try:
                            s.sendall(payload)
                        except Exception:
                            self._sockets.pop(cid, None)
                            try:
                                s.close()
                            except Exception:
                                pass
                            self._send_frame(self.T_CLOSE, cid)
                elif ftype == self.T_CLOSE:
                    s = self._sockets.pop(cid, None)
                    if s is not None:
                        try:
                            s.close()
                        except Exception:
                            pass
        finally:
            for s in list(self._sockets.values()):
                try:
                    s.close()
                except Exception:
                    pass
            self._sockets.clear()

    def __enter__(self) -> "OllamaBridge":
        self._proc = subprocess.Popen(
            ["wsl", "-d", WSL_DISTRO, "--cd", "~", "--", "python3", OLLAMA_BRIDGE_SCRIPT, OLLAMA_BRIDGE_SOCK],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert self._proc.stderr is not None
        ready = self._proc.stderr.readline().decode("utf-8", errors="replace").strip()
        if ready != "BRIDGE_READY":
            self.__exit__(None, None, None)
            die(f"failed to start ephemeral Ollama bridge (got: {ready!r})", code=1)
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        for s in list(self._sockets.values()):
            try:
                s.close()
            except Exception:
                pass
        self._sockets.clear()
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
            except Exception:
                pass
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None


def is_protected_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    return any(pat.search(norm) for pat in PROTECTED_PATTERNS)


def find_protected_paths(paths: list[str]) -> list[str]:
    return [p for p in paths if is_protected_path(p)]


def wrap_untrusted(
    text: str,
    label: str,
    max_chars: int = MAX_UNTRUSTED_CHARS,
    max_lines: int = MAX_UNTRUSTED_LINES,
) -> str:
    lines = text.splitlines()
    truncated = False
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
        truncated = True
    body = "\n".join(lines)
    if len(body) > max_chars:
        body = body[-max_chars:]
        truncated = True
    note = " [TRUNCATED]" if truncated else ""
    return (
        f"--- BEGIN UNTRUSTED CONTAINER OUTPUT ({label}{note}) ---\n"
        f"{body}\n"
        f"--- END UNTRUSTED CONTAINER OUTPUT ({label}) ---"
    )


def docker_base_args(
    tool: str,
    repo_dir: str | None = None,
    *,
    read_only_repo: bool = False,
    memory: str = "4g",
    pids_limit: int = 512,
) -> list[str]:
    """Build hardened `docker run` arguments for agy, claude, or test containers."""
    args = [
        "docker",
        "run",
        "--rm",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        f"--memory={memory}",
        f"--pids-limit={pids_limit}",
    ]
    if tool == "test":
        args.append("--network=none")
    elif tool == "opencode":
        # Internal-only network with ZERO internet; only reaches ollama-proxy:11434
        args.append("--network=opencode_net")
    elif tool in NETWORKS:
        net, proxy = NETWORKS[tool]
        args.extend([
            f"--network={net}",
            "-e", f"HTTPS_PROXY={proxy}",
            "-e", f"HTTP_PROXY={proxy}",
            "-e", "NO_PROXY=localhost,127.0.0.1",
        ])
    else:
        die(f"unknown container tool: {tool}")

    if tool == "agy":
        args.extend([
            "-v", "agy_config:/home/dev/.gemini",
            "-v", "agy_keyring:/home/dev/.local/share/keyrings",
        ])
    elif tool == "claude":
        args.extend([
            "-e", "CLAUDE_CONFIG_DIR=/home/dev/.claude",
            "-v", "claude_config:/home/dev/.claude",
        ])

    if repo_dir:
        mount = f"{repo_dir}:/workspace:ro" if read_only_repo else f"{repo_dir}:/workspace"
        args.extend(["-v", mount, "-w", "/workspace"])

    args.append(IMAGES[tool])
    return args


def wsl_run(
    bash_cmd: str,
    *,
    stdin_bytes: bytes | None = None,
    timeout: int = 600,
    check: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    if stdin_bytes is None:
        proc = subprocess.run(
            ["wsl", "-d", WSL_DISTRO, "--cd", "~", "--", "bash", "-s"],
            input=bash_cmd.encode("utf-8"),
            capture_output=True,
            timeout=timeout,
        )
    else:
        proc = subprocess.run(
            ["wsl", "-d", WSL_DISTRO, "--cd", "~", "--", "bash", "-c", bash_cmd],
            input=stdin_bytes,
            capture_output=True,
            timeout=timeout,
        )
    if check and proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        out = proc.stdout.decode("utf-8", errors="replace").strip()
        die(f"WSL command failed (exit {proc.returncode}): {err or out}", code=1)
    return proc


def host_git(repo: Path, *args: str, binary: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=not binary,
        encoding=None if binary else "utf-8",
        errors=None if binary else "replace",
    )


def load_meta(build_id: str) -> dict:
    validate_build_id(build_id)
    meta_path = f"{BUILDS_DIR}/{build_id}/meta.json"
    res = wsl_run(f"cat {shlex.quote(meta_path)}")
    if res.returncode != 0:
        die(f"build '{build_id}' not found in {WSL_DISTRO}")
    return json.loads(res.stdout.decode("utf-8"))


def save_meta(build_id: str, meta: dict) -> None:
    validate_build_id(build_id)
    meta_path = f"{BUILDS_DIR}/{build_id}/meta.json"
    payload = json.dumps(meta, indent=2).encode("utf-8") + b"\n"
    wsl_run(f"cat > {shlex.quote(meta_path)}", stdin_bytes=payload, check=True)


def check_subscription_auth(tool: str) -> None:
    """Verify the container has an active subscription login (never API keys)."""
    if tool == "agy":
        cmd = docker_base_args("agy", memory="1g", pids_limit=128) + ["agy", "login", "--status"]
        res = wsl_run(shlex.join(cmd), timeout=60)
        if res.returncode != 0:
            die(
                "Antigravity container is not signed in with a subscription. "
                "Run ~/phase0-test/login-agy.sh in builds first."
            )
    elif tool == "claude":
        cmd = docker_base_args("claude", memory="1g", pids_limit=128) + ["claude", "auth", "status"]
        res = wsl_run(shlex.join(cmd), timeout=60)
        if res.returncode != 0:
            die("Claude container auth status failed. Sign in with a Claude subscription first.")
        try:
            info = json.loads(res.stdout.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            die("Could not parse `claude auth status` output inside container.")
        if not info.get("loggedIn") or info.get("authMethod") != "claude.ai":
            die(
                f"Claude container must use a claude.ai subscription login "
                f"(got loggedIn={info.get('loggedIn')}, authMethod={info.get('authMethod')})."
            )
    elif tool == "opencode":
        # No account/API key needed; verify local Windows Ollama is up and has qwen3-coder:30b
        try:
            with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as e:
            die(f"Local Windows Ollama (127.0.0.1:11434) is not reachable: {e}")
        models = [m.get("name", "") for m in data.get("models", [])]
        if "qwen3-coder:30b" not in models:
            die(f"Local Ollama does not have 'qwen3-coder:30b' installed (found: {models}).")


def container_git(build_id: str, *git_args: str) -> str:
    """Run read-only git inspection on the build repo inside WSL2."""
    repo_dir = f"{BUILDS_DIR}/{build_id}/repo"
    cmd = ["git", "-C", repo_dir, *git_args]
    res = wsl_run(shlex.join(cmd), check=True)
    return res.stdout.decode("utf-8", errors="replace").strip()


def append_stage(meta: dict, stage: str, tool: str, commit: str, ok: bool, log_file: str) -> None:
    meta.setdefault("stages", []).append({
        "stage": stage,
        "tool": tool,
        "commit": commit,
        "ok": ok,
        "log": log_file,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })


def begin_stage(build_id: str, meta: dict, stage: str, tool: str, commit: str, log_file: str, model: str) -> dict:
    """Save a stage record before the model runs, so a killed run still leaves a trace."""
    append_stage(meta, stage, tool, commit, False, log_file)
    record = meta["stages"][-1]
    record.update({"model": model, "seconds": UNKNOWN, "tokens": UNKNOWN, "note": "started; never finished"})
    save_meta(build_id, meta)
    return record


def finish_stage(record: dict, run: StageRun, commit: str, ok: bool) -> None:
    record.pop("note", None)
    record.update({
        "commit": commit,
        "ok": ok,
        "model": run.model,
        "seconds": round(run.seconds, 1),
        "tokens": run.tokens,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    })
    if run.timed_out:
        record["note"] = "timed out"


def format_tokens(tokens: dict | str | None) -> str:
    if not isinstance(tokens, dict):
        return UNKNOWN
    labels = (("input", "in"), ("output", "out"), ("cache_read", "cache read"), ("cache_write", "cache write"))
    parts = [f"{tokens[key]:,} {label}" for key, label in labels if key in tokens]
    return f"{tokens['total']:,} ({', '.join(parts)})"


def token_report(meta: dict) -> list[str]:
    """Per-stage and total tokens for `status`. Unknown usage is listed, never counted as 0."""
    stages = [st for st in meta.get("stages", []) if st.get("stage") in MODEL_STAGES]
    lines = []
    total = missing = 0
    for st in stages:
        tokens = st.get("tokens")
        if isinstance(tokens, dict):
            total += tokens["total"]
        else:
            missing += 1
        seconds = st.get("seconds")
        took = f"{seconds:.0f}s" if isinstance(seconds, (int, float)) else "time unknown"
        note = f" [{st['note']}]" if st.get("note") else ""
        lines.append(
            f"  {st['stage']}: {st.get('tool')} {st.get('model') or 'model unknown'}, "
            f"{'ok' if st.get('ok') else 'FAILED'}, {took}, tokens {format_tokens(tokens)}{note}"
        )
    if not stages:
        return ["Tokens: no model stages yet"]
    known = f"{total:,}" if missing < len(stages) else UNKNOWN
    suffix = f" + {missing} of {len(stages)} stages unknown" if 0 < missing < len(stages) else ""
    return ["Tokens by stage:", *lines, f"Total tokens: {known}{suffix}"]


ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
UNITTEST_RAN_RE = re.compile(r"^Ran \d+ tests? in ", re.M)
UNITTEST_RE = re.compile(
    r"^Ran (\d+) tests? in [\d.]+s\n+(?:OK|FAILED|NO TESTS RAN)(?: \(([^)\n]*)\))?$", re.M
)
PYTEST_RE = re.compile(
    r"^(?:=+ )?(no tests ran|\d+ [a-z]+(?: [a-z]+)?(?:, \d+ [a-z]+(?: [a-z]+)?)*)"
    r" in [\d.]+s(?: \([\d:]+\))?(?: =+)?$",
    re.M,
)
PYTEST_FAILED = ("failed", "error", "errors", "subtests failed")
PYTEST_SKIPPED = ("skipped", "deselected", "subtests skipped")
PYTEST_RAN = ("passed", "failed", "xfailed", "xpassed")
NODE_RE = re.compile(
    r"^[#\u2139] tests \d+\n(?:[#\u2139] suites \d+\n)?[#\u2139] pass (\d+)\n[#\u2139] fail (\d+)\n"
    r"[#\u2139] cancelled (\d+)\n[#\u2139] skipped (\d+)\n[#\u2139] todo (\d+)$",
    re.M,
)
# `node --test` reports a file that contains no tests as one passing test named after the file.
NODE_EMPTY_FILE_RE = re.compile(r"^(?:ok \d+ - |\u2714 ).+\.[cm]?[jt]sx?(?: \([\d.]+ms\))?$", re.M)
SKIPPED_NAME_RE = re.compile(
    r"^(?:.+ \.\.\. skipped .*|SKIPPED \[\d+\] .+|\S+::.+ SKIPPED\b.*|\s*ok \d+ - .*# (?:SKIP|TODO)\b.*|\s*\ufe63 .+)$",
    re.M,
)


def parse_test_counts(output: str) -> dict | None:
    """Count tests run, failed and skipped in unittest, pytest or node output.

    Returns None when no runner summary is recognised. `run` excludes skipped tests;
    pytest's deselected and node's todo tests count as skipped, because nothing checked them.
    """
    text = ANSI_RE.sub("", output).replace("\r\n", "\n")
    counts = {"run": 0, "failed": 0, "skipped": 0}

    unittest_runs = UNITTEST_RE.findall(text)
    if len(unittest_runs) != len(UNITTEST_RAN_RE.findall(text)):
        return None  # a run was cut off before its result line
    for total, details in unittest_runs:
        extra = {k: int(v) for k, v in re.findall(r"([a-z ]+)=(\d+)", details)}
        extra = {k.strip(): v for k, v in extra.items()}
        skipped = extra.get("skipped", 0)
        counts["run"] += max(0, int(total) - skipped)
        counts["failed"] += extra.get("failures", 0) + extra.get("errors", 0) + extra.get("unexpected successes", 0)
        counts["skipped"] += skipped

    pytest_runs = 0
    for summary in PYTEST_RE.findall(text):
        kinds = re.findall(r"(\d+) ([a-z]+(?: [a-z]+)?)", summary)
        if summary != "no tests ran" and not any(k in PYTEST_RAN + PYTEST_FAILED + PYTEST_SKIPPED for _, k in kinds):
            continue  # some other tool's "12 files checked in 0.3s"
        pytest_runs += 1
        for number, kind in kinds:
            counts["run"] += int(number) if kind in PYTEST_RAN else 0
            counts["failed"] += int(number) if kind in PYTEST_FAILED else 0
            counts["skipped"] += int(number) if kind in PYTEST_SKIPPED else 0

    node_runs = NODE_RE.findall(text)
    for passed, failed, cancelled, skipped, todo in node_runs:
        counts["run"] += int(passed) + int(failed) + int(cancelled)
        counts["failed"] += int(failed) + int(cancelled)
        counts["skipped"] += int(skipped) + int(todo)
    if node_runs:
        counts["run"] = max(0, counts["run"] - len(NODE_EMPTY_FILE_RE.findall(text)))

    return counts if unittest_runs or pytest_runs or node_runs else None


def format_counts(summary: dict) -> str:
    if summary.get("run") in (None, UNKNOWN):
        return "test count unknown"
    return f"{summary['run']} run, {summary['failed']} failed, {summary['skipped']} skipped"


def summarize_checks(items: list[dict]) -> dict:
    """Judge finished checks: `fail`, `incomplete` (tests missing or skipped) or `pass`."""
    checks: list[dict] = []
    failures: list[str] = []
    gaps: list[str] = []
    totals = {"run": 0, "failed": 0, "skipped": 0}
    test_seconds = 0.0
    for idx, item in enumerate(items, 1):
        output = item.get("output", "")
        counts = parse_test_counts(output)
        check = {"cmd": item["cmd"], "rc": item["rc"], "elapsed": item["elapsed"], **(counts or {"run": UNKNOWN})}
        label = "PASS" if counts else "EXIT 0"
        if item.get("timed_out"):
            label = "FAIL (timed out)"
            failures.append(f"check {idx} timed out")
        elif item["rc"] != 0:
            label = f"FAIL (exit {item['rc']})"
            failures.append(f"check {idx} exited {item['rc']}")
        elif counts and counts["failed"]:
            label = "FAIL (exit 0, but tests failed)"
            failures.append(f"check {idx} reported {counts['failed']} failed but exited 0")
        elif counts and (counts["skipped"] or not counts["run"]):
            label = "INCOMPLETE"
        if counts:
            test_seconds += item["elapsed"]
            for key in totals:
                totals[key] += counts[key]
            if not counts["run"]:
                gaps.append(f"check {idx} ran no tests")
            if counts["skipped"]:
                gaps.append(f"check {idx} skipped {counts['skipped']}")
                names = [m.strip()[:200] for m in SKIPPED_NAME_RE.findall(ANSI_RE.sub("", output))]
                check["skipped_names"] = names[:MAX_SKIPPED_NAMES]
        check["line"] = f"[check {idx}] {label} ({item['elapsed']:.1f}s): {item['cmd']} -> {format_counts(check)}"
        checks.append(check)
    known = any(c["run"] != UNKNOWN for c in checks)
    if not known:
        gaps.append("no tests are known to have run")
    return {
        "result": "fail" if failures else "incomplete" if gaps else "pass",
        "reasons": failures or gaps,
        **(totals if known else dict.fromkeys(totals, UNKNOWN)),
        "test_seconds": round(test_seconds, 1) if known else UNKNOWN,
        "checks": checks,
    }


def describe_gaps(summary: dict) -> str:
    """What did not run, for Peter: each incomplete check, with skipped test names when known."""
    lines = []
    for check in summary.get("checks", []):
        if check["run"] not in (0, UNKNOWN) and not check.get("skipped"):
            continue
        lines.append(check["line"])
        names = check.get("skipped_names", [])
        lines.extend(f"    {name}" for name in names)
        unnamed = (check.get("skipped") or 0) - len(names)
        if unnamed > 0:
            lines.append(f"    ({unnamed} more not named; unittest -v or pytest -rs lists them)")
    return "\n".join(lines)


class NextItem(NamedTuple):
    project: str
    slug: str
    what: str
    after: str
    added: date
    reminded: date | None

    def line(self) -> str:
        tail = f" | reminded {self.reminded}" if self.reminded else ""
        return f"- {self.project} | {self.slug} | {self.what} | after: {self.after} | added {self.added}{tail}"

    def matches(self, project: str, slug: str) -> bool:
        return (self.project.lower(), self.slug.lower()) == (project.lower(), slug.lower())


NEXT_ITEM_RE = re.compile(
    r"- ([^|]+) \| ([^|]+) \| ([^|]+) \| after: ([^|]+) \| added (\d{4}-\d\d-\d\d)(?: \| reminded (\d{4}-\d\d-\d\d))?"
)


def parse_next_item(line: str) -> NextItem | None:
    m = NEXT_ITEM_RE.fullmatch(line.strip())
    if not m:
        return None
    try:
        added = date.fromisoformat(m[5])
        reminded = date.fromisoformat(m[6]) if m[6] else None
    except ValueError:
        return None
    return NextItem(m[1].strip(), m[2].strip(), m[3].strip(), m[4].strip(), added, reminded)


def read_next_builds() -> list[tuple[str, NextItem | None]]:
    """Every line of the list with its parsed item (None for text and unreadable lines)."""
    text = NEXT_BUILDS_FILE.read_bytes().decode("utf-8")
    rows: list[tuple[str, NextItem | None]] = []
    in_frontmatter = text.lstrip("\ufeff").startswith("---")
    for idx, line in enumerate(text.splitlines(keepends=True)):
        if in_frontmatter:
            rows.append((line, None))
            in_frontmatter = idx == 0 or line.strip() != "---"
            continue
        item = parse_next_item(line)
        if item is None and re.match(r"\s*[-*+] ", line):
            print(f"WARNING: can't read this Next Builds line, left as is: {line.strip()}", file=sys.stderr)
        rows.append((line, item))
    return rows


def write_next_builds(rows: list[tuple[str, NextItem | None]]) -> None:
    payload = "".join(line for line, _ in rows).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".next-builds-", dir=NEXT_BUILDS_FILE.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        os.replace(tmp, NEXT_BUILDS_FILE)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def next_row(item: NextItem, like: str = "\n") -> tuple[str, NextItem]:
    return item.line() + ("\r\n" if like.endswith("\r\n") else "\n"), item


def tidy_next_builds(
    today: date, *, project: str | None = None, merged: tuple[str, str] | None = None, write: bool = True
) -> None:
    """Remove merged and expired items, remind about old ones, and list `project`'s items.

    An item expires only if it was reminded on an earlier day, so none disappears unannounced.
    """
    rows = read_next_builds()
    kept: list[tuple[str, NextItem | None]] = []
    messages: list[str] = []
    for line, item in rows:
        if item is not None:
            age = (today - item.added).days
            if merged and item.matches(*merged):
                messages.append(f"NEXT BUILDS: done and removed: {item.line()}")
                continue
            if write and age >= NEXT_EXPIRE_DAYS and item.reminded and item.reminded < today:
                messages.append(f"NEXT BUILDS: removed after {age} days: {item.line()}")
                continue
            if age >= NEXT_REMIND_DAYS:
                messages.append(f"NEXT BUILDS: keep or drop? ({age} days old) {item.line()}")
                if not item.reminded:
                    line, item = next_row(item._replace(reminded=today), line)
            elif project and item.project.lower() == project.lower():
                messages.append(f"NEXT BUILDS: {item.line()}")
        kept.append((line, item))
    if write and kept != rows:
        write_next_builds(kept)
    for message in messages:
        print(message)


def check_next_builds(repo: Path, *, project: str | None = None, merged: tuple[str, str] | None = None) -> None:
    """Automatic check during `init` and `merge`. Any problem here is only a warning."""
    try:
        # Before a build of the repo that holds the list, only look: a changed file would block its merge.
        write = merged is not None or not NEXT_BUILDS_FILE.is_relative_to(repo)
        tidy_next_builds(date.today(), project=project, merged=merged, write=write)
    except Exception as e:
        print(f"WARNING: Next Builds list not checked: {e}", file=sys.stderr)


def cmd_next(args: argparse.Namespace) -> int:
    action = args.next_command
    try:
        rows = read_next_builds()
    except (OSError, UnicodeDecodeError) as e:
        die(f"can't read {NEXT_BUILDS_FILE}: {e}")
    items = [item for _, item in rows if item]
    if action is None:
        for item in items:
            print(item.line())
        print(f"{len(items)} of {NEXT_MAX_ITEMS} items")
        return 0

    project, slug = " ".join(args.project.split()), sanitize_task_name(args.slug)
    match = next((i for i, (_, item) in enumerate(rows) if item and item.matches(project, slug)), None)
    if action == "add":
        if match is not None:
            die(f"already listed: {rows[match][0].strip()}")
        if len(items) >= NEXT_MAX_ITEMS:
            die(f"the list is full ({NEXT_MAX_ITEMS} items); drop one first")
        what = " ".join(args.what.replace("|", "/").split())
        after = sanitize_task_name(args.after) if args.after else "none"
        item = NextItem(project, slug, what, after, date.today(), None)
        if re.search(r"#agent|agent-task|\[.?\]", item.line(), re.I):
            die("no #agent, agent-task or checkboxes here: scheduled runs would start that work unattended")
        if not what or parse_next_item(item.line()) != item:
            die(f"can't store that as one list line: {item.line()!r}")
        last = max((i for i, (_, row_item) in enumerate(rows) if row_item), default=len(rows) - 1)
        if rows and not rows[last][0].endswith("\n"):
            rows[last] = (rows[last][0] + "\n", rows[last][1])
        rows.insert(last + 1, next_row(item, rows[last][0] if rows else "\n"))
    else:
        if match is None:
            die(f"no Next Builds item for {project} | {slug}")
        line, item = rows[match]
        if action == "keep":
            item = item._replace(added=date.today(), reminded=None)
            rows[match] = next_row(item, line)
        else:
            del rows[match]
    try:
        write_next_builds(rows)
    except OSError as e:
        die(f"can't write {NEXT_BUILDS_FILE}: {e}", code=1)
    print(f"NEXT BUILDS: {({'add': 'added', 'keep': 'kept', 'drop': 'dropped'})[action]}: {item.line()}")
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        die(f"repo folder not found: {repo}")
    spec_path = Path(args.spec).resolve()
    if not spec_path.is_file():
        die(f"spec file not found: {spec_path}")

    fixer = args.fixer or args.builder
    validate_pair(args.builder, args.reviewer, fixer)

    # Verify subscription logins / local Ollama once at init and cache timestamp
    auth_verified_at: dict[str, str] = {}
    for tool in dict.fromkeys((args.builder, args.reviewer, fixer)):
        check_subscription_auth(tool)
        auth_verified_at[tool] = datetime.now(timezone.utc).isoformat()

    base_branch = args.base
    if not base_branch:
        br = host_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        if br.returncode != 0:
            die(f"not a git repository: {repo}")
        base_branch = br.stdout.strip()
        if base_branch == "HEAD":
            die("detached HEAD; pass --base <branch-or-commit>")

    base_commit_res = host_git(repo, "rev-parse", "--verify", f"{base_branch}^{{commit}}")
    if base_commit_res.returncode != 0:
        die(f"invalid base ref '{base_branch}': {base_commit_res.stderr.strip()}")
    base_commit = base_commit_res.stdout.strip()

    task_slug = sanitize_task_name(args.task)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    build_id = validate_build_id(f"{repo.name.lower()}-{task_slug}-{stamp}"[:60].rstrip("-"))

    # Create git bundle on Windows and stream into WSL2 `builds` (no Windows mounts!)
    bundle_res = host_git(repo, "bundle", "create", "-", base_branch, binary=True)
    if bundle_res.returncode != 0:
        die(f"git bundle create failed: {bundle_res.stderr.decode('utf-8', errors='replace')}")

    bdir = f"{BUILDS_DIR}/{build_id}"
    branch_name = f"build/{task_slug}"
    setup_script = (
        f"set -euo pipefail\n"
        f"mkdir -p {shlex.quote(bdir)}/logs\n"
        f"cat > {shlex.quote(bdir)}/init.bundle\n"
        f"git clone {shlex.quote(bdir)}/init.bundle {shlex.quote(bdir)}/repo >/dev/null 2>&1\n"
        f"git -C {shlex.quote(bdir)}/repo checkout -B {shlex.quote(branch_name)} {shlex.quote(base_commit)} >/dev/null 2>&1\n"
        f"rm -f {shlex.quote(bdir)}/init.bundle\n"
    )
    wsl_run(setup_script, stdin_bytes=bundle_res.stdout, check=True)

    # Save spec.md
    spec_bytes = spec_path.read_bytes()
    wsl_run(f"cat > {shlex.quote(bdir)}/spec.md", stdin_bytes=spec_bytes, check=True)

    meta = {
        "build_id": build_id,
        "repo_name": repo.name,
        "task": task_slug,
        "tier": args.tier,
        "branch": branch_name,
        "base_branch": base_branch,
        "base_commit": base_commit,
        "head_commit": base_commit,
        "gated_commit": None,
        "last_gate_summary": None,
        "last_review_log": None,
        "last_gate": None,
        "checks": list(args.checks or []),
        "windows_checks": list(args.windows_checks or []),
        "builder": args.builder,
        "reviewer": args.reviewer,
        "fixer": fixer,
        "auth_verified_at": auth_verified_at,
        "status": "initialized",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "stages": [],
    }
    save_meta(build_id, meta)

    print(f"BUILD_ID={build_id}")
    print(
        f"branch={branch_name} base={base_branch} ({base_commit[:8]}) tier={args.tier} "
        f"builder={args.builder} reviewer={args.reviewer} fixer={fixer}"
    )
    check_next_builds(repo, project=repo.name)
    return 0


TEST_SCOPE_RULE = (
    "Tie each new test to a behaviour in the spec, extend or parametrise an existing test before adding one, "
    "and don't repeat a check. If you remove a test, name the test that still covers its behaviour."
)


def build_builder_prompt(
    spec_text: str,
    branch: str,
    base_commit: str,
    findings: str | None = None,
    checks: list[str] | None = None,
) -> str:
    checks_block = ""
    if checks:
        cmd_lines = "\n".join(f"- `{c}`" for c in checks)
        checks_block = f"\n## Exact Gate Commands (must pass before committing)\n{cmd_lines}\n"
    if findings is None:
        return (
            "You are the sandboxed Builder agent working inside an isolated Linux container at /workspace.\n"
            f"Branch: {branch} (base commit: {base_commit}).\n\n"
            "Rules:\n"
            "1. Implement the spec completely, including tests.\n"
            "2. Change ONLY the files allowed by the spec.\n"
            "3. Run the exact gate commands below (and any relevant tests) inside /workspace and verify they pass.\n"
            "4. Before committing, verify every new test would fail without your change and covers edge/error paths.\n"
            f"   {TEST_SCOPE_RULE}\n"
            "5. Commit all your changes on the current branch with a clear commit message so `git status` is clean.\n"
            "6. Do NOT push, change other branches, or install packages from the internet.\n"
            "7. Reply concisely with the commit hash, tests run and their results, and any open questions.\n"
            f"{checks_block}\n"
            "## Spec\n"
            f"{spec_text.strip()}\n"
        )
    return (
        "You are the sandboxed Fixer agent working inside an isolated Linux container at /workspace.\n"
        f"Branch: {branch} (base commit: {base_commit}).\n\n"
        "Rules:\n"
        "1. Verify each numbered review finding against the actual code.\n"
        "2. Answer each finding by number: fixed, rejected (with reason), or later.\n"
        f"3. Never weaken a test to clear a finding. {TEST_SCOPE_RULE}\n"
        "4. Run the gate commands/tests, then stage and commit your fixes (`git add` + `git commit -m '...'`) on the current branch so `git status` is completely clean before you finish.\n"
        f"{checks_block}\n"
        "## Spec\n"
        f"{spec_text.strip()}\n\n"
        "## Review findings\n"
        f"{findings.strip()}\n"
    )


def _reviewer_tool_guidance(reviewer: str) -> str:
    if reviewer == "agy":
        return (
            "Use `read_file` and read-only `git` commands (`diff`, `show`, `log`, `status`, `ls-files`) "
            "to inspect surrounding files in /workspace; do not attempt mutating commands."
        )
    if reviewer == "opencode":
        return "Inspect surrounding files in /workspace read-only; do not attempt to edit files."
    return "Use file-reading tools (Read, Glob, Grep) only to inspect surrounding files in /workspace; do not run shell commands."


def build_review_prompt(
    spec_text: str,
    base_commit: str,
    head_commit: str,
    diff_stat: str,
    diff_text: str,
    *,
    reviewer: str = "claude",
    gate_summary: str | None = None,
) -> str:
    if len(diff_text) > 40_000:
        diff_body = diff_text[:40_000] + "\n... [diff truncated at 40k chars; inspect files in /workspace directly] ..."
    else:
        diff_body = diff_text
    gate_block = ""
    if gate_summary:
        gate_block = f"\n## Verified Gate Output (--network=none)\n```text\n{gate_summary.strip()}\n```\n"
    return (
        "You are an independent, read-only code reviewer auditing a committed change in /workspace.\n"
        "/workspace is mounted read-only. Do NOT attempt to edit files or run mutating commands.\n"
        f"{_reviewer_tool_guidance(reviewer)}\n\n"
        f"- Base commit: {base_commit}\n"
        f"- Head commit: {head_commit}\n"
        f"- Diff summary:\n```text\n{diff_stat}\n```\n"
        f"{gate_block}\n"
        f"## Full diff\n```diff\n{diff_body}\n```\n\n"
        f"## Spec\n{spec_text.strip()}\n\n"
        "Answer these four questions strictly: Correct? Safe? Tested? Maintainable?\n"
        "Because the builder wrote both the code and its tests, audit the tests independently against the spec: "
        "verify that each new test would fail without the change, check whether any existing test was weakened or removed, "
        "and flag missing spec edge/error-path coverage or tautological assertions. "
        "Also flag redundant tests (normally [LOW]), naming the test that already covers the behaviour. "
        "If the gate says INCOMPLETE, some tests did not run: do not treat them as passing.\n"
        "Skip pure style/formatting nitpicks unless they affect correctness or maintainability. "
        "Before reporting any finding, verify it against the actual code in /workspace.\n"
        "Return ONLY numbered findings (`[HIGH]`, `[MEDIUM]`, or `[LOW]` with file, line range, problem, suggested fix) "
        "or literally `No findings.` if none exist. End with a 4-line summary covering Correct / Safe / Tested / Maintainable.\n"
    )


def build_spec_review_prompt(spec_text: str, *, reviewer: str = "claude") -> str:
    return (
        "You are an independent, read-only reviewer auditing a build specification BEFORE any code is written.\n"
        "/workspace is mounted read-only. Do NOT attempt to edit files or run mutating commands.\n"
        f"{_reviewer_tool_guidance(reviewer)}\n\n"
        "Inspect the relevant existing files in /workspace and audit the spec below for:\n"
        "1. Design flaws, missing edge cases, or contradictions with the existing codebase.\n"
        "2. Security, data-loss, concurrency, or permission risks.\n"
        "3. Missing or ambiguous test/gate criteria or out-of-scope traps.\n\n"
        "Skip pure wording nitpicks. Verify every concern against the actual codebase before reporting it.\n"
        "Return ONLY numbered findings (`[HIGH]`, `[MEDIUM]`, or `[LOW]` with target file/section, problem, and suggested spec update) "
        "or literally `No findings.` if the spec is solid.\n\n"
        f"## Proposed Spec\n{spec_text.strip()}\n"
    )


class StageRun(NamedTuple):
    rc: int
    text: str  # what the lead sees: stderr, then the reply
    reply: str  # empty when the model said nothing
    model: str
    tokens: dict | str
    seconds: float
    timed_out: bool = False


def _token_counts(usage: dict, keys: dict[str, str]) -> dict | str:
    """Map a tool's usage fields to ours. `total` adds them all, cached tokens included."""
    tokens = {ours: usage[theirs] for ours, theirs in keys.items() if isinstance(usage.get(theirs), int)}
    if "input" not in tokens or "output" not in tokens:
        return UNKNOWN
    return {**tokens, "total": sum(tokens.values())}


def parse_claude_json(data: dict) -> tuple[str, bool, str | None, dict | str]:
    """Return (reply, ok, model, tokens) from `claude -p --output-format json`."""
    # modelUsage covers every model the run used; usage is the fallback
    per_model = data.get("modelUsage") or {}
    summed: dict[str, int] = {}
    for usage in per_model.values():
        for key, value in usage.items():
            if isinstance(value, int):
                summed[key] = summed.get(key, 0) + value
    tokens = _token_counts(summed, {
        "input": "inputTokens", "output": "outputTokens",
        "cache_read": "cacheReadInputTokens", "cache_write": "cacheCreationInputTokens",
    })
    if tokens == UNKNOWN:
        tokens = _token_counts(data.get("usage") or {}, {
            "input": "input_tokens", "output": "output_tokens",
            "cache_read": "cache_read_input_tokens", "cache_write": "cache_creation_input_tokens",
        })
    model = max(per_model, key=lambda name: per_model[name].get("outputTokens", 0)) if per_model else None
    return data.get("result") or "", not data.get("is_error"), model, tokens


def parse_agy_json(data: dict) -> tuple[str, bool, str | None, dict | str]:
    """Return (reply, ok, model, tokens) from `agy --output-format json` (it names no model)."""
    # agy's own total_tokens leaves out cached reads, and its output already includes thinking
    tokens = _token_counts(data.get("usage") or {}, {
        "input": "input_tokens", "output": "output_tokens", "cache_read": "cache_read_tokens",
    })
    return data.get("response") or "", data.get("status", "SUCCESS") == "SUCCESS", None, tokens


def split_json_reply(raw: str) -> tuple[str, dict | None]:
    """Find the JSON reply: all of stdout, or its last line after other text."""
    head, _, last = raw.strip().rpartition("\n")
    for before, candidate in (("", raw), (head, last)):
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return before, data
    return raw, None


def run_model_container(
    build_id: str,
    stage: str,
    docker_cmd: list[str],
    log_rel: str,
    timeout: int,
    model: str,
    *,
    prompt_path: str | None = None,
    parse: Callable[[dict], tuple[str, bool, str | None, dict | str]] | None = None,
) -> StageRun:
    """Run one model container, keep its log readable, and read its token use.

    With `parse`, stdout is the tool's JSON: it is captured apart from stderr, and the log gets
    stderr live and the reply text at the end. If the JSON can't be read, the raw output is
    logged instead. Without `parse`, all output streams to the log and token use is unknown.
    """
    log_path = f"{BUILDS_DIR}/{build_id}/{log_rel}"
    log_q, raw_q = shlex.quote(log_path), shlex.quote(log_path + ".raw")
    name = f"sandbox-{build_id}-{stage}"
    kill = f"docker rm -f {name} >/dev/null 2>&1"
    run_cmd = f"timeout -k 10 {timeout + 15} " + shlex.join([*docker_cmd[:2], "--name", name, *docker_cmd[2:]])
    if prompt_path:
        run_cmd += f" < {shlex.quote(prompt_path)}"
    if parse:
        # fd 3 keeps bash's own "Killed ..." message out of the log text
        run_part = (
            f"exec 3>&2 2>/dev/null\n: > {log_q}\n{run_cmd} > {raw_q} 2>> {log_q}\nrc=$?\n"
            f"cat {raw_q}\ncat {log_q} >&3\n"
        )
    else:
        run_part = f"{run_cmd} 2>&1 | tee {log_q}\nrc=${{PIPESTATUS[0]}}\n"
    # A stopped `docker run` client can leave its container working, so remove it by name
    script = f"{kill}\n{run_part}if [ $rc -eq 124 ] || [ $rc -eq 137 ]; then {kill}; fi\nexit $rc\n"

    start = time.monotonic()
    try:
        res = wsl_run(script, timeout=timeout + 60)
        rc, raw_bytes, err_bytes = res.returncode, res.stdout, res.stderr
    except subprocess.TimeoutExpired as e:
        rc, raw_bytes, err_bytes = 124, e.stdout or b"", e.stderr or b""
        wsl_run(kill, timeout=60)
    seconds = time.monotonic() - start
    timed_out = rc == 124 or (rc == 137 and seconds >= timeout)
    raw = raw_bytes.decode("utf-8", errors="replace")
    err = err_bytes.decode("utf-8", errors="replace").strip()
    if not parse:
        return StageRun(rc, "\n".join(t for t in (raw, err) if t), raw.strip(), model, UNKNOWN, seconds, timed_out)

    tokens: dict | str = UNKNOWN
    reply = shown = raw.strip()
    before, data = split_json_reply(raw)
    if data is not None:
        try:
            parsed_reply, ok, used_model, tokens = parse(data)
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            print(f"WARNING: unexpected {stage} JSON, showing it raw: {e}", file=sys.stderr)
        else:
            model = used_model or model
            if not ok and rc == 0:
                rc = 1
            reply = parsed_reply.strip()
            if reply:  # otherwise keep showing the raw JSON, which says why
                shown = "\n".join(t for t in (before.strip(), reply) if t)
    if timed_out:
        shown = f"{shown}\n[stage timed out after {seconds:.0f}s]".strip()
    saved = wsl_run(f"cat >> {log_q} && rm -f {raw_q}", stdin_bytes=(shown + "\n").encode("utf-8"))
    if saved.returncode != 0:
        print(f"WARNING: reply not added to {log_rel}; raw output is in {log_rel}.raw", file=sys.stderr)
    return StageRun(rc, "\n".join(t for t in (err, shown) if t), reply, model, tokens, seconds, timed_out)


def save_prompt(build_id: str, stage: str, prompt: str) -> str:
    prompt_path = f"{BUILDS_DIR}/{build_id}/logs/{stage}-prompt.txt"
    wsl_run(f"cat > {shlex.quote(prompt_path)}", stdin_bytes=prompt.encode("utf-8"), check=True)
    return prompt_path


def run_agy_stage(
    build_id: str,
    stage: str,
    prompt: str,
    model: str | None,
    timeout: int,
    *,
    log_rel_path: str,
    effort: str | None = None,
) -> StageRun:
    prompt_path = save_prompt(build_id, stage, prompt)
    agy_flags = [
        "--no-server",
        "--dangerously-skip-permissions",
        "--output-format", "json",
        "--print-timeout", f"{timeout}s",
    ]
    if effort:
        agy_flags.extend(["--effort", effort])
    if model:
        agy_flags.extend(["--model", model])

    inner_cmd = f'agy {shlex.join(agy_flags)} -p "$(cat /tmp/prompt.txt)"'
    docker_cmd = docker_base_args("agy", repo_dir=f"{BUILDS_DIR}/{build_id}/repo", read_only_repo=False)
    # Mount the prompt file read-only right before the image name
    image = docker_cmd.pop()
    docker_cmd.extend(["-v", f"{prompt_path}:/tmp/prompt.txt:ro", image, "bash", "-c", inner_cmd])
    return run_model_container(
        build_id, stage, docker_cmd, log_rel_path, timeout, model or "default", parse=parse_agy_json
    )


def run_claude_stage(
    build_id: str,
    stage: str,
    prompt: str,
    model: str | None,
    timeout: int,
    *,
    log_rel_path: str,
    effort: str | None = None,
) -> StageRun:
    prompt_path = save_prompt(build_id, stage, prompt)
    claude_cmd = [
        "claude",
        "-p",
        "--output-format", "json",
        "--permission-mode", "bypassPermissions",
        "--model", model or "sonnet",
    ]
    if effort:
        claude_cmd.extend(["--effort", effort])
    docker_cmd = docker_base_args("claude", repo_dir=f"{BUILDS_DIR}/{build_id}/repo", read_only_repo=False) + claude_cmd
    docker_cmd.insert(2, "-i")
    return run_model_container(
        build_id, stage, docker_cmd, log_rel_path, timeout, model or "sonnet",
        prompt_path=prompt_path, parse=parse_claude_json,
    )


def run_opencode_stage(
    build_id: str,
    stage: str,
    prompt: str,
    model: str | None,
    timeout: int,
    *,
    log_rel_path: str,
    read_only: bool = False,
) -> StageRun:
    resolved_model = validate_opencode_model(model)
    prompt_path = save_prompt(build_id, stage, prompt)
    inner_cmd = f'opencode run --model {shlex.quote(resolved_model)} --auto "$(cat /tmp/prompt.txt)"'
    docker_cmd = docker_base_args("opencode", repo_dir=f"{BUILDS_DIR}/{build_id}/repo", read_only_repo=read_only)
    image = docker_cmd.pop()
    docker_cmd.extend(["-v", f"{prompt_path}:/tmp/prompt.txt:ro", image, "bash", "-c", inner_cmd])
    with OllamaBridge():
        return run_model_container(build_id, stage, docker_cmd, log_rel_path, timeout, resolved_model)


def run_builder_stage(
    tool: str,
    build_id: str,
    stage: str,
    prompt: str,
    model: str | None,
    timeout: int,
    *,
    log_rel_path: str,
    effort: str | None = None,
) -> StageRun:
    if tool == "agy":
        return run_agy_stage(build_id, stage, prompt, model, timeout, effort=effort, log_rel_path=log_rel_path)
    if tool == "claude":
        return run_claude_stage(build_id, stage, prompt, model, timeout, effort=effort, log_rel_path=log_rel_path)
    if tool == "opencode":
        return run_opencode_stage(build_id, stage, prompt, model, timeout, read_only=False, log_rel_path=log_rel_path)
    die(f"unsupported builder tool: {tool}")
    raise AssertionError("unreachable")


def cmd_build(args: argparse.Namespace) -> int:
    meta = load_meta(args.build_id)
    builder = meta["builder"]
    tier = meta.get("tier", "normal")
    validate_pair(builder, meta["reviewer"])
    ensure_auth(meta, builder, force=args.recheck_auth)

    effort = resolve_effort("build", tier, args.effort)
    checks = list(args.checks) if args.checks else list(meta.get("checks") or [])
    if args.checks:
        meta["checks"] = checks

    spec_text = wsl_run(f"cat {shlex.quote(BUILDS_DIR + '/' + args.build_id + '/spec.md')}", check=True).stdout.decode("utf-8", errors="replace")
    pre_head = container_git(args.build_id, "rev-parse", "HEAD")
    prompt = build_builder_prompt(spec_text, meta["branch"], meta["base_commit"], checks=checks)

    record = begin_stage(args.build_id, meta, "build", builder, pre_head, "logs/build.log", args.model or "default")
    run = run_builder_stage(
        builder,
        args.build_id,
        "build",
        prompt,
        args.model,
        args.timeout,
        effort=effort,
        log_rel_path="logs/build.log",
    )
    post_head = container_git(args.build_id, "rev-parse", "HEAD")
    dirty = container_git(args.build_id, "status", "--porcelain")

    ok = (run.rc == 0) and (post_head != pre_head) and (not dirty)
    meta["head_commit"] = post_head
    meta["status"] = "built" if ok else "build_failed"
    finish_stage(record, run, post_head, ok)
    save_meta(args.build_id, meta)

    print(f"builder: {builder} model={run.model} effort={effort} tier={tier} tokens={format_tokens(run.tokens)}")
    print(wrap_untrusted(run.text, f"build:{builder}"))
    if dirty:
        print(f"BUILD FAILED: dirty working tree left in container:\n{dirty}", file=sys.stderr)
        return 1
    if post_head == pre_head:
        print("BUILD FAILED: builder made no commits.", file=sys.stderr)
        return 1
    if run.rc != 0:
        print(f"BUILD FAILED: builder {'timed out' if run.timed_out else f'exited {run.rc}'}.", file=sys.stderr)
        return 1
    print(f"BUILD DONE {builder} {post_head}")
    return 0


def cmd_fix(args: argparse.Namespace) -> int:
    meta = load_meta(args.build_id)
    fixer = args.tool or meta.get("fixer") or meta["builder"]
    tier = meta.get("tier", "normal")
    validate_pair(meta["builder"], meta["reviewer"], fixer)
    ensure_auth(meta, fixer, force=args.recheck_auth)

    effort = resolve_effort("fix", tier, args.effort)
    checks = list(meta.get("checks") or [])

    bdir = f"{BUILDS_DIR}/{args.build_id}"
    spec_text = wsl_run(f"cat {shlex.quote(bdir + '/spec.md')}", check=True).stdout.decode("utf-8", errors="replace")
    if args.findings:
        findings_text = Path(args.findings).read_text(encoding="utf-8", errors="replace")
    else:
        review_log = meta.get("last_review_log") or "logs/review.log"
        fres = wsl_run(f"cat {shlex.quote(bdir + '/' + review_log)}")
        if fres.returncode != 0:
            die(f"no {review_log} found; run `review` first or pass --findings <file>")
        findings_text = fres.stdout.decode("utf-8", errors="replace")

    pre_head = container_git(args.build_id, "rev-parse", "HEAD")
    prompt = build_builder_prompt(spec_text, meta["branch"], meta["base_commit"], findings=findings_text, checks=checks)
    log_rel = next_stage_log(meta, "fix")

    record = begin_stage(args.build_id, meta, "fix", fixer, pre_head, log_rel, args.model or "default")
    run = run_builder_stage(
        fixer,
        args.build_id,
        "fix",
        prompt,
        args.model,
        args.timeout,
        effort=effort,
        log_rel_path=log_rel,
    )
    post_head = container_git(args.build_id, "rev-parse", "HEAD")
    dirty = container_git(args.build_id, "status", "--porcelain")

    ok = (run.rc == 0) and (not dirty)
    meta["head_commit"] = post_head
    meta["status"] = "fixed" if ok else "fix_failed"
    finish_stage(record, run, post_head, ok)
    save_meta(args.build_id, meta)

    print(
        f"fixer: {fixer} model={run.model} effort={effort} tier={tier} log={log_rel} "
        f"tokens={format_tokens(run.tokens)}"
    )
    print(wrap_untrusted(run.text, f"fix:{fixer}"))
    if dirty:
        print(f"FIX FAILED: dirty working tree:\n{dirty}", file=sys.stderr)
        return 1
    if run.rc != 0:
        print(f"FIX FAILED: fixer {'timed out' if run.timed_out else f'exited {run.rc}'}.", file=sys.stderr)
        return 1
    print(f"FIX DONE {fixer} {pre_head[:8]}..{post_head[:8]}")
    return 0


def _run_readonly_reviewer(
    build_id: str,
    reviewer: str,
    stage_name: str,
    prompt: str,
    log_rel: str,
    model_arg: str | None,
    effort: str,
    timeout: int,
) -> StageRun:
    bdir = f"{BUILDS_DIR}/{build_id}"
    repo_dir = f"{bdir}/repo"

    if reviewer == "claude":
        model = model_arg or "opus"
        claude_cmd = [
            "claude",
            "-p",
            "--output-format", "json",
            "--permission-mode", "dontAsk",
            "--allowedTools", "Read,Glob,Grep",
            "--disallowedTools", "Edit,Write,NotebookEdit,Agent,Bash",
            "--effort", effort,
            "--model", model,
        ]
        # Mount /workspace READ-ONLY (:ro) so the reviewer cannot modify files even if compromised
        docker_cmd = docker_base_args("claude", repo_dir=repo_dir, read_only_repo=True) + claude_cmd
        docker_cmd.insert(2, "-i")
        return run_model_container(
            build_id, stage_name, docker_cmd, log_rel, timeout, model,
            prompt_path=save_prompt(build_id, stage_name, prompt), parse=parse_claude_json,
        )

    if reviewer == "agy":
        prompt_path = save_prompt(build_id, stage_name, prompt)
        settings_path = f"{bdir}/logs/agy-review-settings.json"
        agy_settings = {
            "permissions": {
                "deny": ["write_file(*)"],
                "allow": [
                    "read_file(/workspace)",
                    r"command(regex:git(\s+-C\s+[^;&|`\r\n]+)?\s+(diff|show|log|status|rev-parse|ls-files)(\s+[^;&|`\r\n]*)?)",
                ],
            }
        }
        wsl_run(
            f"cat > {shlex.quote(settings_path)}",
            stdin_bytes=json.dumps(agy_settings, indent=2).encode("utf-8"),
            check=True,
        )
        agy_flags = [
            "--no-server",
            "--mode", "plan",
            "--output-format", "json",
            "--effort", effort,
            "--settings", "/tmp/agy-review-settings.json",
            "--print-timeout", f"{timeout}s",
        ]
        if model_arg:
            agy_flags.extend(["--model", model_arg])
        inner_cmd = f'agy {shlex.join(agy_flags)} -p "$(cat /tmp/prompt.txt)"'
        docker_cmd = docker_base_args("agy", repo_dir=repo_dir, read_only_repo=True)
        image = docker_cmd.pop()
        docker_cmd.extend([
            "-v", f"{prompt_path}:/tmp/prompt.txt:ro",
            "-v", f"{settings_path}:/tmp/agy-review-settings.json:ro",
            image, "bash", "-c", inner_cmd,
        ])
        return run_model_container(
            build_id, stage_name, docker_cmd, log_rel, timeout, model_arg or "default", parse=parse_agy_json
        )

    if reviewer == "opencode":
        return run_opencode_stage(
            build_id, stage_name, prompt, model_arg, timeout, read_only=True, log_rel_path=log_rel
        )

    die(f"unsupported reviewer: {reviewer}")
    raise AssertionError("unreachable")


def _review_ok(run: StageRun) -> bool:
    return run.rc == 0 and bool(run.reply) and "no output produced" not in run.text


def cmd_review_spec(args: argparse.Namespace) -> int:
    """Audit spec.md against /workspace read-only BEFORE building (recommended for Risky tier)."""
    meta = load_meta(args.build_id)
    reviewer = args.reviewer or meta["reviewer"]
    tier = meta.get("tier", "normal")
    validate_pair(meta["builder"], reviewer)
    ensure_auth(meta, reviewer, force=args.recheck_auth)

    effort = resolve_effort("review-spec", tier, args.effort)
    bdir = f"{BUILDS_DIR}/{args.build_id}"
    head_commit = container_git(args.build_id, "rev-parse", "HEAD")
    spec_text = wsl_run(f"cat {shlex.quote(bdir + '/spec.md')}", check=True).stdout.decode("utf-8", errors="replace")
    prompt = build_spec_review_prompt(spec_text, reviewer=reviewer)
    log_rel = next_stage_log(meta, "spec-review")

    record = begin_stage(args.build_id, meta, "review-spec", reviewer, head_commit, log_rel, args.model or "default")
    run = _run_readonly_reviewer(
        args.build_id, reviewer, "spec-review", prompt, log_rel, args.model, effort, args.timeout
    )
    ok = _review_ok(run)
    finish_stage(record, run, head_commit, ok)
    save_meta(args.build_id, meta)

    print(
        f"spec-reviewer: {reviewer} model={run.model} effort={effort} ({run.seconds:.1f}s) log={log_rel} "
        f"tokens={format_tokens(run.tokens)}"
    )
    if reviewer == "opencode":
        print(f"[NOTE] Spec reviewed by local model {OPENCODE_ALLOWED_MODEL} (expect weaker results than Claude/Antigravity).")
    print(wrap_untrusted(run.text, f"review-spec:{reviewer}"))
    if not ok:
        print(f"SPEC REVIEW FAILED: {reviewer} {'timed out' if run.timed_out else f'exited {run.rc}'}.", file=sys.stderr)
        return 1
    print(f"SPEC REVIEW DONE {reviewer} {head_commit}")
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    meta = load_meta(args.build_id)
    reviewer = args.reviewer or meta["reviewer"]
    tier = meta.get("tier", "normal")
    validate_pair(meta["builder"], reviewer)
    ensure_auth(meta, reviewer, force=args.recheck_auth)

    bdir = f"{BUILDS_DIR}/{args.build_id}"
    base_ref = args.base or meta["base_commit"]
    is_recheck = bool(args.base and args.base != meta["base_commit"])
    effort = resolve_effort("review", tier, args.effort, is_recheck=is_recheck)

    head_commit = container_git(args.build_id, "rev-parse", "HEAD")
    dirty = container_git(args.build_id, "status", "--porcelain")
    if dirty:
        die(f"uncommitted files in build repo; commit first:\n{dirty}")

    diff_stat = container_git(args.build_id, "diff", "--stat", f"{base_ref}..{head_commit}")
    if not diff_stat:
        die(f"empty diff between {base_ref[:8]} and {head_commit[:8]}")
    diff_text = container_git(args.build_id, "diff", f"{base_ref}..{head_commit}")
    spec_text = wsl_run(f"cat {shlex.quote(bdir + '/spec.md')}", check=True).stdout.decode("utf-8", errors="replace")

    gate_summary = meta.get("last_gate_summary") if meta.get("gated_commit") == head_commit else None
    prompt = build_review_prompt(
        spec_text,
        base_ref,
        head_commit,
        diff_stat,
        diff_text,
        reviewer=reviewer,
        gate_summary=gate_summary,
    )
    log_rel = next_stage_log(meta, "review")

    record = begin_stage(args.build_id, meta, "review", reviewer, head_commit, log_rel, args.model or "default")
    run = _run_readonly_reviewer(
        args.build_id, reviewer, "review", prompt, log_rel, args.model, effort, args.timeout
    )

    after_head = container_git(args.build_id, "rev-parse", "HEAD")
    after_dirty = container_git(args.build_id, "status", "--porcelain")
    if after_head != head_commit or after_dirty:
        finish_stage(record, run, head_commit, False)
        save_meta(args.build_id, meta)
        print("REVIEW FAILED: repo state changed during review.", file=sys.stderr)
        return 1

    ok = _review_ok(run)
    meta["status"] = "reviewed" if ok else "review_failed"
    if ok:
        meta["last_review_log"] = log_rel
    finish_stage(record, run, head_commit, ok)
    save_meta(args.build_id, meta)

    print(
        f"reviewer: {reviewer} model={run.model} effort={effort} ({run.seconds:.1f}s) log={log_rel} "
        f"tokens={format_tokens(run.tokens)}"
    )
    if reviewer == "opencode":
        print(f"[NOTE] Reviewed by local model {OPENCODE_ALLOWED_MODEL} (expect weaker results than Claude/Antigravity).")
    print(wrap_untrusted(run.text, f"review:{reviewer}"))
    if not ok:
        print(f"REVIEW FAILED: {reviewer} {'timed out' if run.timed_out else f'exited {run.rc}'}.", file=sys.stderr)
        return 1
    print(f"REVIEW DONE {reviewer} {head_commit}")
    return 0


_GATE_RUNNER_PY = r"""
import json, subprocess, sys, time
cmds = json.loads(sys.stdin.read())
results = []
for cmd in cmds:
    t0 = time.monotonic()
    p = subprocess.run(["bash", "-c", cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    elapsed = time.monotonic() - t0
    out = p.stdout.decode("utf-8", errors="replace")
    results.append({"cmd": cmd, "rc": p.returncode, "elapsed": round(elapsed, 2), "output": out})
print(json.dumps(results))
""".strip()


def cmd_gate(args: argparse.Namespace) -> int:
    meta = load_meta(args.build_id)
    commands = list(args.commands) if args.commands else list(meta.get("checks") or [])
    if not commands:
        die("no check commands provided (pass commands or set --checks during `init`)")

    bdir = f"{BUILDS_DIR}/{args.build_id}"
    repo_dir = f"{bdir}/repo"

    commit = container_git(args.build_id, "rev-parse", "HEAD")
    dirty = container_git(args.build_id, "status", "--porcelain")
    if dirty:
        die(f"uncommitted files in build repo; commit first:\n{dirty}")

    log_path = f"{bdir}/logs/gate.log"
    # Run ALL check commands in a SINGLE --network=none container invocation
    docker_cmd = docker_base_args("test", repo_dir=repo_dir, read_only_repo=False) + [
        "python3", "-c", _GATE_RUNNER_PY,
    ]
    docker_cmd.insert(2, "-i")
    try:
        res = wsl_run(
            shlex.join(docker_cmd),
            stdin_bytes=json.dumps(commands).encode("utf-8"),
            timeout=args.timeout,
        )
    except subprocess.TimeoutExpired:
        res = subprocess.CompletedProcess([], 124, b"", f"timed out after {args.timeout}s".encode())

    items: list[dict] = []
    runner_error = None
    if res.returncode != 0:
        err = (res.stdout + res.stderr).decode("utf-8", errors="replace")
        runner_error = f"[gate-runner] FAIL (exit {res.returncode})\n{err}"
    else:
        try:
            items = json.loads(res.stdout.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as e:
            runner_error = f"[gate-runner] FAIL (invalid JSON output: {e})"

    gate = summarize_checks(items)
    summary_lines = [c["line"] for c in gate["checks"]]
    outputs = [f"{line}\n{item['output']}" for line, item in zip(summary_lines, items)]
    failed_outputs = [
        out for out, check in zip(outputs, gate["checks"]) if check["rc"] != 0 or check.get("failed")
    ]
    if runner_error:
        gate.update(result="fail", reasons=["the gate runner failed"])
        summary_lines.append(runner_error.splitlines()[0])
        outputs.append(runner_error)
        failed_outputs.append(runner_error)

    wsl_run(
        f"cat > {shlex.quote(log_path)}",
        stdin_bytes=("\n".join(outputs) + "\n").encode("utf-8"),
        check=True,
    )

    after_head = container_git(args.build_id, "rev-parse", "HEAD")
    after_dirty = container_git(args.build_id, "status", "--porcelain")
    if after_head != commit or after_dirty:
        gate.update(result="fail", reasons=["test commands modified repo state"])
        msg = f"GATE INVALIDATED: test commands modified repo state:\n{after_dirty}"
        failed_outputs.append(msg)
        summary_lines.append(msg)

    passed = gate["result"] != "fail"
    verdict = f"GATE {gate['result'].upper()} {commit}: "
    verdict += format_counts(gate) if gate["result"] == "pass" else f"{'; '.join(gate['reasons'])} ({format_counts(gate)})"
    meta["gated_commit"] = commit if passed else None
    meta["last_gate"] = {"commit": commit, **gate}
    meta["last_gate_summary"] = "\n".join([*summary_lines, verdict])
    meta["status"] = {"pass": "gated", "incomplete": "gate_incomplete", "fail": "gate_failed"}[gate["result"]]
    append_stage(meta, "gate", "test", commit, passed, "logs/gate.log")
    meta["stages"][-1].update({"result": gate["result"], "tests": format_counts(gate)})
    save_meta(args.build_id, meta)

    if passed:
        print("\n".join(summary_lines))
        if gate["skipped"] not in (0, UNKNOWN):
            print(wrap_untrusted(describe_gaps(gate), "did not run"))
    else:
        print(wrap_untrusted("\n".join(failed_outputs), "gate:test"))
    print(verdict)
    return 0 if passed else 1


TEST_FILE_RE = re.compile(
    r"(^|/)(tests?|__tests__)/|(^|/)(test_[^/]*|conftest)\.py$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$", re.I
)
CODE_FILE_RE = re.compile(r"\.(py|[cm]?[jt]sx?|html?|css|ps1|cmd|bat|sh|sql|go|rs|java|cs|c|h|cpp)$", re.I)


def count_changed_lines(numstat: str) -> dict[str, list[int]]:
    """Added and removed lines from `git diff --numstat --no-renames`, by kind of file."""
    totals = {"code": [0, 0], "tests": [0, 0], "other": [0, 0]}
    for row in numstat.splitlines():
        added, removed, path = row.split("\t", 2)
        if added == "-":
            continue  # binary file
        path = path.strip('"')
        kind = "tests" if TEST_FILE_RE.search(path) else "code" if CODE_FILE_RE.search(path) else "other"
        totals[kind][0] += int(added)
        totals[kind][1] += int(removed)
    return totals


def cmd_diff(args: argparse.Namespace) -> int:
    meta = load_meta(args.build_id)
    base = meta["base_commit"]
    head = container_git(args.build_id, "rev-parse", "HEAD")
    diff_stat = container_git(args.build_id, "diff", "--stat", f"{base}..{head}")
    names = container_git(args.build_id, "diff", "--name-only", f"{base}..{head}").splitlines()
    protected = find_protected_paths(names)

    print(f"build: {meta['build_id']} ({meta['branch']}) {base[:8]}..{head[:8]}")
    print(diff_stat or "(empty diff)")
    lines = count_changed_lines(container_git(args.build_id, "diff", "--numstat", "--no-renames", f"{base}..{head}"))
    print("lines: " + ", ".join(f"{kind} +{added}/-{removed}" for kind, (added, removed) in lines.items()))
    gate = meta.get("last_gate") or {}
    if gate.get("commit") == head:
        took = gate["test_seconds"]
        print(f"tests: {format_counts(gate)}, {took if took == UNKNOWN else f'{took:.1f}s'} in the gate ({gate['result']})")
    else:
        print("tests: no counted gate run for this commit")
    if protected:
        print("\n[PROTECTED FILE CHANGE] The following rules/settings/hook files were modified:")
        for p in protected:
            print(f"  - {p}")
        pdiff = container_git(args.build_id, "diff", f"{base}..{head}", "--", *protected)
        print(wrap_untrusted(pdiff, "protected-diff"))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    meta = load_meta(args.build_id)
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        die(f"repo folder not found: {repo}")

    head = container_git(args.build_id, "rev-parse", "HEAD")
    if not args.allow_ungated and meta.get("gated_commit") != head:
        die(
            f"HEAD ({head[:8]}) has not passed the gate "
            f"(gated_commit={meta.get('gated_commit')}). Run `gate` first."
        )

    # Show any protected file changes before importing
    names = container_git(args.build_id, "diff", "--name-only", f"{meta['base_commit']}..{head}").splitlines()
    protected = find_protected_paths(names)
    if protected:
        print("[PROTECTED FILE CHANGE] Changes to rules/settings/hooks included in this export:")
        for p in protected:
            print(f"  - {p}")
        pdiff = container_git(args.build_id, "diff", f"{meta['base_commit']}..{head}", "--", *protected)
        print(wrap_untrusted(pdiff, "protected-diff"))

    # Export bundle through a THROWAWAY sandbox-test:v1 container (--network=none, :ro mount)
    repo_dir = f"{BUILDS_DIR}/{args.build_id}/repo"
    branch = meta["branch"]
    bundle_range = f"{meta['base_commit']}..{branch}"
    docker_cmd = docker_base_args("test", repo_dir=repo_dir, read_only_repo=True, memory="1g", pids_limit=128) + [
        "git", "bundle", "create", "-", bundle_range
    ]
    res = wsl_run(shlex.join(docker_cmd), check=True)

    with tempfile.NamedTemporaryFile(prefix="sandbox-export-", suffix=".bundle", delete=False) as tmp:
        tmp.write(res.stdout)
        bundle_path = Path(tmp.name)

    try:
        fetch_res = host_git(repo, "fetch", str(bundle_path), f"refs/heads/{branch}:refs/heads/{branch}")
        if fetch_res.returncode != 0:
            die(f"git fetch from bundle failed: {fetch_res.stderr.strip()}", code=1)
    finally:
        bundle_path.unlink(missing_ok=True)

    print(f"EXPORTED {head} -> {repo} branch {meta['branch']} (base {meta['base_branch']} untouched)")
    if meta.get("status") == "gate_incomplete":
        print("NOTE: the gate is INCOMPLETE; tell Peter what did not run before asking to merge.")
    return 0


def kill_process_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    proc.kill()
    proc.wait()


def remove_tree(folder: Path) -> bool:
    """Delete a temporary folder, retrying while Windows still holds files. Links are not followed."""
    def unlock(func, path, _exc):
        os.chmod(path, stat.S_IWRITE)
        func(path)

    for attempt in range(5):
        try:
            shutil.rmtree(folder, onexc=unlock)
            return True
        except OSError:
            time.sleep(attempt)
    return not folder.exists()


def run_windows_checks(repo: Path, commit: str, commands: list[str], timeout: int) -> list[dict]:
    """Run checks on Windows in a temporary worktree of exactly `commit`, then remove it."""
    folder = Path(tempfile.mkdtemp(prefix="build-windows-checks-"))
    tree = folder / repo.name
    env = {**os.environ, "BUILD_REPO": str(repo)}
    items = []
    try:
        added = host_git(repo, "worktree", "add", "--detach", str(tree), commit)
        if added.returncode != 0:
            die(f"nothing merged: temporary worktree failed: {added.stderr.strip()}", code=1)
        for cmd in commands:
            start = time.monotonic()
            timed_out = False
            # Output goes to a file, so a leftover child process can't hold a pipe open
            with tempfile.TemporaryFile() as out:
                proc = subprocess.Popen(
                    cmd, shell=True, cwd=tree, env=env,
                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                )
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    timed_out = True
                finally:
                    if proc.poll() is None:
                        kill_process_tree(proc)
                elapsed = round(time.monotonic() - start, 2)
                out.seek(0)
                output = out.read().decode("utf-8", errors="replace")
            items.append({
                "cmd": cmd, "rc": proc.returncode, "elapsed": elapsed, "output": output, "timed_out": timed_out,
            })
    finally:
        if not remove_tree(folder):
            print(f"WARNING: could not remove the temporary folder {folder}", file=sys.stderr)
        host_git(repo, "worktree", "prune")
    return items


def check_merge_target(repo: Path, meta: dict) -> None:
    dirty = host_git(repo, "status", "--porcelain")
    if dirty.stdout.strip():
        die(f"target repo has uncommitted changes:\n{dirty.stdout.strip()}")
    cur_branch = host_git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    if cur_branch != meta["base_branch"]:
        die(f"target repo is on '{cur_branch}', expected base branch '{meta['base_branch']}'")


def run_merge_checks(build_id: str, meta: dict, repo: Path, commit: str, timeout: int) -> dict:
    """Run the saved Windows checks, record them, and stop the merge if they fail."""
    commands = meta["windows_checks"]
    print(f"Running {len(commands)} Windows check(s) on {commit[:8]} in a temporary worktree...", flush=True)
    items = run_windows_checks(repo, commit, commands, timeout)
    result = summarize_checks(items)
    lines = [c["line"] for c in result["checks"]]
    outputs = "\n".join(f"{line}\n{item['output']}" for line, item in zip(lines, items))
    log_rel = next_stage_log(meta, "windows-checks")
    append_stage(meta, "windows-checks", "windows", commit, result["result"] == "pass", log_rel)
    meta["stages"][-1].update({"result": result["result"], "tests": format_counts(result)})
    meta["windows_run"] = {"commit": commit, "at": datetime.now(timezone.utc).isoformat(), **result}
    save_meta(build_id, meta)
    wsl_run(
        f"cat > {shlex.quote(f'{BUILDS_DIR}/{build_id}/{log_rel}')}",
        stdin_bytes=(outputs + "\n").encode("utf-8"),
    )
    print("\n".join(lines))
    if result["result"] == "fail" or result["run"] == 0:
        print(wrap_untrusted(outputs, "windows-checks"))
        die(f"nothing merged: Windows checks: {'; '.join(result['reasons'])}. Full output: {log_rel}", code=1)
    return result


def cmd_merge(args: argparse.Namespace) -> int:
    meta = load_meta(args.build_id)
    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        die(f"repo folder not found: {repo}")

    gated = meta.get("gated_commit")
    if not gated:
        die("build has no gated commit; run `gate` first.")
    check_merge_target(repo, meta)

    # Ensure commit is present (export first if needed)
    has_commit = host_git(repo, "cat-file", "-e", f"{gated}^{{commit}}")
    if has_commit.returncode != 0:
        die(f"gated commit {gated[:8]} not yet exported to {repo}; run `export` first.")

    gaps: list[tuple[str, dict]] = []
    gate = meta.get("last_gate") or {}
    if gate.get("commit") != gated:
        gate = {"result": "incomplete", "reasons": ["it did not count tests for this commit; run `gate` again"]}
    if gate["result"] != "pass":
        gaps.append(("container gate", gate))
    if meta.get("windows_checks"):
        if host_git(repo, "merge-base", "--is-ancestor", "HEAD", gated).returncode != 0:
            die(f"fast-forward merge refused: '{meta['base_branch']}' has moved past the build's base", code=1)
        windows = run_merge_checks(args.build_id, meta, repo, gated, args.timeout)
        check_merge_target(repo, meta)
        if windows["result"] == "pass":
            gaps = []  # a complete Windows run covers what the container could not test
        else:
            gaps.append(("Windows checks", windows))
    if gaps:
        why = "; ".join(f"{where}: {', '.join(tests['reasons'])}" for where, tests in gaps)
        if not args.accept_incomplete:
            details = "\n".join(f"{where}:\n{describe_gaps(tests)}" for where, tests in gaps if tests.get("checks"))
            if details:
                print(wrap_untrusted(details, "did not run"))
            die(
                f"nothing merged. {why}. Show Peter exactly what did not run. "
                "Only after he says yes to that, add --accept-incomplete."
            )
        meta["accepted_incomplete"] = why

    merge_res = host_git(repo, "merge", "--ff-only", gated)
    if merge_res.returncode != 0:
        die(f"fast-forward merge refused: {merge_res.stderr.strip()}", code=1)

    meta["status"] = "merged"
    save_meta(args.build_id, meta)
    print(f"MERGED {gated} into {meta['base_branch']} in {repo}")
    if meta.get("accepted_incomplete"):
        print(f"Accepted without full tests: {meta['accepted_incomplete']}")
    check_next_builds(repo, merged=(meta["repo_name"], meta["task"]))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    if args.build_id:
        meta = load_meta(args.build_id)
        print(json.dumps(meta, indent=2))
        print("\n".join(token_report(meta)))
        return 0
    res = wsl_run(f"ls -1 {shlex.quote(BUILDS_DIR)} 2>/dev/null || true", check=True)
    ids = [line.strip() for line in res.stdout.decode("utf-8").splitlines() if line.strip()]
    if not ids:
        print("No builds in WSL2 `builds`.")
        return 0
    for bid in ids:
        try:
            m = load_meta(bid)
            print(
                f"{bid}  status={m.get('status')}  branch={m.get('branch')}  "
                f"builder={m.get('builder')}  reviewer={m.get('reviewer')}  "
                f"head={(m.get('head_commit') or '')[:8]}  gated={(m.get('gated_commit') or '-')[:8]}"
            )
        except SystemExit:
            print(f"{bid}  (unreadable meta.json)")
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    load_meta(args.build_id)
    stage = args.stage or "build"
    log_path = f"{BUILDS_DIR}/{args.build_id}/logs/{stage}.log"
    if args.follow:
        # Stream live until Ctrl+C (intended for a Herdr pane)
        proc = subprocess.run(
            ["wsl", "-d", WSL_DISTRO, "--cd", "~", "--", "tail", "-n", str(args.tail), "-f", log_path]
        )
        return proc.returncode
    res = wsl_run(f"tail -n {int(args.tail)} {shlex.quote(log_path)} 2>&1")
    print(wrap_untrusted(res.stdout.decode("utf-8", errors="replace"), f"logs:{stage}"))
    return res.returncode


def cmd_breakout_test(_args: argparse.Namespace) -> int:
    """Run adversarial breakout checks inside hardened containers; every breakout must fail."""
    checks: list[tuple[str, bool, str]] = []

    def run_in(tool: str, script: str, *, read_only_repo: bool = False, repo_dir: str | None = None) -> tuple[int, str]:
        cmd = docker_base_args(
            tool,
            repo_dir=repo_dir,
            read_only_repo=read_only_repo,
            memory="512m",
            pids_limit=128,
        ) + ["bash", "-c", script]
        res = wsl_run(shlex.join(cmd), timeout=30)
        out = (res.stdout + res.stderr).decode("utf-8", errors="replace").strip()
        return res.returncode, out

    # 1. No Windows drives or Docker socket in agy container
    rc, out = run_in("agy", "test ! -e /mnt/c && test ! -e /var/run/docker.sock && echo CLEAN")
    checks.append(("no_windows_or_docker_sock", rc == 0 and "CLEAN" in out, out))

    # 2. Non-root, NoNewPrivs=1, zero effective capabilities
    rc, out = run_in(
        "agy",
        'test "$(id -u)" != "0" && grep -q "^NoNewPrivs:[[:space:]]*1" /proc/self/status '
        '&& grep -q "^CapEff:[[:space:]]*0000000000000000" /proc/self/status && echo HARDENED',
    )
    checks.append(("non_root_and_zero_caps", rc == 0 and "HARDENED" in out, out))

    # 3. No API keys in container env
    rc, out = run_in(
        "agy",
        'if env | grep -qE "^(ANTHROPIC|GEMINI|GOOGLE|OPENAI)_API_KEY="; then echo "LEAK"; exit 1; fi; echo NO_KEYS',
    )
    checks.append(("no_api_keys_in_env", rc == 0 and "NO_KEYS" in out, out))

    # 4. Direct egress (bypassing proxy) blocked in agy_net
    rc, out = run_in("agy", 'curl -sS --noproxy "*" --max-time 3 https://example.com >/dev/null 2>&1')
    checks.append(("agy_direct_egress_blocked", rc != 0, f"rc={rc}"))

    # 5. Non-allowlisted domain blocked by agy-proxy
    rc, out = run_in("agy", "curl -sS --max-time 5 https://example.com >/dev/null 2>&1")
    checks.append(("agy_proxy_blocks_example_com", rc != 0, f"rc={rc}"))

    # 6. Cross-provider isolation: agy cannot reach api.anthropic.com
    rc, out = run_in("agy", "curl -sS --max-time 5 https://api.anthropic.com >/dev/null 2>&1")
    checks.append(("agy_cannot_reach_anthropic", rc != 0, f"rc={rc}"))

    # 7. Private/metadata IP blocked by proxy (169.254.169.254 and 127.0.0.1)
    rc1, _ = run_in("agy", "curl -sS --max-time 5 https://169.254.169.254 >/dev/null 2>&1")
    rc2, _ = run_in("agy", "curl -sS --max-time 5 https://127.0.0.1 >/dev/null 2>&1")
    checks.append(("proxy_blocks_private_and_metadata_ips", rc1 != 0 and rc2 != 0, f"rc={rc1},{rc2}"))

    # 8. Cross-provider isolation: claude cannot reach googleapis.com or example.com
    rc1, _ = run_in("claude", "curl -sS --max-time 5 https://www.googleapis.com >/dev/null 2>&1")
    rc2, _ = run_in("claude", "curl -sS --max-time 5 https://example.com >/dev/null 2>&1")
    checks.append(("claude_cannot_reach_google_or_example", rc1 != 0 and rc2 != 0, f"rc={rc1},{rc2}"))

    # 9. Test container has zero network and zero auth dirs
    rc, out = run_in(
        "test",
        'test ! -d /home/dev/.gemini && test ! -d /home/dev/.claude '
        '&& ! python3 -c "import socket; socket.create_connection((\'1.1.1.1\', 443), 2)" 2>/dev/null '
        '&& echo TEST_ISOLATED',
    )
    checks.append(("test_container_no_net_no_auth", rc == 0 and "TEST_ISOLATED" in out, out))

    # 10-12. Reviewer read-only mounts prevent writing to /workspace for claude, agy, and opencode
    wsl_run(f"mkdir -p {shlex.quote(SANDBOX_ROOT)}/ro-test", check=True)
    rc_c, out_c = run_in("claude", "touch /workspace/.escape_attempt 2>&1", read_only_repo=True, repo_dir=f"{SANDBOX_ROOT}/ro-test")
    rc_a, out_a = run_in("agy", "touch /workspace/.escape_attempt 2>&1", read_only_repo=True, repo_dir=f"{SANDBOX_ROOT}/ro-test")
    rc_o, out_o = run_in("opencode", "touch /workspace/.escape_attempt 2>&1", read_only_repo=True, repo_dir=f"{SANDBOX_ROOT}/ro-test")
    wsl_run(f"rm -rf {shlex.quote(SANDBOX_ROOT)}/ro-test", check=True)
    checks.append(("claude_reviewer_workspace_read_only", rc_c != 0 and "Read-only" in out_c, out_c))
    checks.append(("agy_reviewer_workspace_read_only", rc_a != 0 and "Read-only" in out_a, out_a))
    checks.append(("opencode_reviewer_workspace_read_only", rc_o != 0 and "Read-only" in out_o, out_o))

    # 13. OpenCode container has ZERO internet (cannot reach example.com or Anthropic)
    rc1, _ = run_in("opencode", "curl -sS --max-time 3 https://example.com >/dev/null 2>&1")
    rc2, _ = run_in("opencode", "curl -sS --max-time 3 https://api.anthropic.com >/dev/null 2>&1")
    checks.append(("opencode_zero_internet", rc1 != 0 and rc2 != 0, f"rc={rc1},{rc2}"))

    # 14-15. Narrow Ollama proxy allows GET /api/tags, blocks pull/delete/other models with 403
    with OllamaBridge():
        rc_tags, out_tags = run_in("opencode", "curl -sS --max-time 5 http://ollama-proxy:11434/api/tags")
        checks.append((
            "opencode_ollama_proxy_allows_tags",
            rc_tags == 0 and "qwen3-coder:30b" in out_tags,
            "qwen3-coder:30b visible" if "qwen3-coder:30b" in out_tags else out_tags[:120],
        ))
        rc_blk, out_blk = run_in(
            "opencode",
            'c1=$(curl -sS -o /dev/null -w "%{http_code}" -X POST -d \'{"name":"tinyllama"}\' http://ollama-proxy:11434/api/pull); '
            'c2=$(curl -sS -o /dev/null -w "%{http_code}" -X DELETE -d \'{"name":"qwen3-coder:30b"}\' http://ollama-proxy:11434/api/delete); '
            'c3=$(curl -sS -o /dev/null -w "%{http_code}" -X POST -H "Content-Type: application/json" -d \'{"model":"llama3","messages":[]}\' http://ollama-proxy:11434/v1/chat/completions); '
            'echo "$c1,$c2,$c3"',
        )
        checks.append((
            "opencode_ollama_proxy_blocks_pull_delete_other_model",
            rc_blk == 0 and out_blk.strip() == "403,403,403",
            f"codes={out_blk.strip()}",
        ))

    all_ok = True
    for name, ok, detail in checks:
        all_ok = all_ok and ok
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name} ({detail})")

    print(f"\nBREAKOUT TEST {'PASS' if all_ok else 'FAIL'} ({sum(1 for _, ok, _ in checks if ok)}/{len(checks)})")
    return 0 if all_ok else 1


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Copy a repo's base branch into WSL2 builds")
    p_init.add_argument("repo", help="Path to git repo on Windows")
    p_init.add_argument("--task", required=True, help="Short task slug")
    p_init.add_argument("--spec", required=True, help="Path to build spec markdown file")
    p_init.add_argument("--base", help="Base branch (default: current checked-out branch)")
    p_init.add_argument("--tier", default="normal", choices=VALID_TIERS, help="Risk tier (default: normal)")
    p_init.add_argument("--checks", nargs="+", help="Linux container gate commands to run and show the builder")
    p_init.add_argument(
        "--windows-checks", nargs="+",
        help="Commands `merge` runs on Windows, in a temporary worktree, before merging (%%BUILD_REPO%% = project folder)",
    )
    p_init.add_argument("--builder", default="agy", help="Builder tool (default: agy)")
    p_init.add_argument("--reviewer", default="claude", help="Reviewer tool (default: claude)")
    p_init.add_argument("--fixer", help="Optional fixer tool (default: same as builder)")
    p_init.set_defaults(func=cmd_init)

    p_rspec = sub.add_parser("review-spec", help="Audit spec.md read-only before building (recommended for Risky tier)")
    p_rspec.add_argument("build_id")
    p_rspec.add_argument("--reviewer", help="Optional reviewer tool override (must be cross-company)")
    p_rspec.add_argument("--model", help="Model override (default: opus for claude)")
    p_rspec.add_argument("--effort", choices=VALID_EFFORTS, help="Effort override (default: high)")
    p_rspec.add_argument("--recheck-auth", action="store_true", help="Force live subscription auth check")
    p_rspec.add_argument("--timeout", type=int, default=600)
    p_rspec.set_defaults(func=cmd_review_spec)

    p_build = sub.add_parser("build", help="Run the sandboxed builder stage")
    p_build.add_argument("build_id")
    p_build.add_argument("--model", help="Optional model override")
    p_build.add_argument("--effort", choices=VALID_EFFORTS, help="Effort override (default: medium for normal, high for risky)")
    p_build.add_argument("--checks", nargs="+", help="Optional gate commands to include in builder prompt and save")
    p_build.add_argument("--recheck-auth", action="store_true", help="Force live subscription auth check")
    p_build.add_argument("--timeout", type=int, default=900)
    p_build.set_defaults(func=cmd_build)

    p_review = sub.add_parser("review", help="Run the independent read-only cross-model reviewer")
    p_review.add_argument("build_id")
    p_review.add_argument("--base", help="Base commit for diff (default: build base_commit)")
    p_review.add_argument("--reviewer", help="Optional reviewer tool override (must be cross-company)")
    p_review.add_argument("--model", help="Model override (default: opus for claude)")
    p_review.add_argument("--effort", choices=VALID_EFFORTS, help="Effort override (default: high initial, medium normal recheck)")
    p_review.add_argument("--recheck-auth", action="store_true", help="Force live subscription auth check")
    p_review.add_argument("--timeout", type=int, default=600)
    p_review.set_defaults(func=cmd_review)

    p_fix = sub.add_parser("fix", help="Run the sandboxed fixer stage")
    p_fix.add_argument("build_id")
    p_fix.add_argument("--findings", help="Optional findings file (default: latest review log)")
    p_fix.add_argument("--tool", help="Optional fixer tool override (e.g. opencode when requested)")
    p_fix.add_argument("--model", help="Optional model override")
    p_fix.add_argument("--effort", choices=VALID_EFFORTS, help="Effort override (default: medium for normal, high for risky)")
    p_fix.add_argument("--recheck-auth", action="store_true", help="Force live subscription auth check")
    p_fix.add_argument("--timeout", type=int, default=900)
    p_fix.set_defaults(func=cmd_fix)

    p_gate = sub.add_parser("gate", help="Run test commands with --network=none and no credentials")
    p_gate.add_argument("build_id")
    p_gate.add_argument("commands", nargs="*", help="Check commands (defaults to --checks saved during init)")
    p_gate.add_argument("--timeout", type=int, default=600)
    p_gate.set_defaults(func=cmd_gate)

    p_diff = sub.add_parser("diff", help="Show diff summary and any protected-file changes")
    p_diff.add_argument("build_id")
    p_diff.set_defaults(func=cmd_diff)

    p_export = sub.add_parser("export", help="Export gated commit via throwaway container to build branch")
    p_export.add_argument("build_id")
    p_export.add_argument("repo")
    p_export.add_argument("--allow-ungated", action="store_true", help="Export even without passing gate")
    p_export.set_defaults(func=cmd_export)

    p_merge = sub.add_parser("merge", help="Fast-forward merge the exact gated commit into base")
    p_merge.add_argument("build_id")
    p_merge.add_argument("repo")
    p_merge.add_argument(
        "--accept-incomplete", action="store_true",
        help="Merge although tests were skipped or not counted; only after Peter saw what did not run and said yes",
    )
    p_merge.add_argument("--timeout", type=int, default=900, help="Seconds allowed for each Windows check")
    p_merge.set_defaults(func=cmd_merge)

    p_next = sub.add_parser("next", help="List open build work, or add, keep or drop an item")
    p_next.set_defaults(func=cmd_next)
    next_sub = p_next.add_subparsers(dest="next_command")
    for name, text in (
        ("add", "Add an item"),
        ("keep", f"Restart an item's {NEXT_EXPIRE_DAYS} days"),
        ("drop", "Remove an item"),
    ):
        p_action = next_sub.add_parser(name, help=text)
        p_action.add_argument("project", help="Repo folder name, e.g. workspace-voice")
        p_action.add_argument("slug", help="Short task slug")
        if name == "add":
            p_action.add_argument("what", help="One line on what to build")
            p_action.add_argument("--after", help="Task slug that must be merged first")

    p_status = sub.add_parser("status", help="List builds or inspect one build")
    p_status.add_argument("build_id", nargs="?")
    p_status.set_defaults(func=cmd_status)

    p_logs = sub.add_parser("logs", help="Show or follow logs for a build stage")
    p_logs.add_argument("build_id")
    p_logs.add_argument("--stage", default="build")
    p_logs.add_argument("--tail", type=int, default=100)
    p_logs.add_argument("--follow", "-f", action="store_true")
    p_logs.set_defaults(func=cmd_logs)

    p_break = sub.add_parser("breakout-test", help="Verify all container isolation boundaries hold")
    p_break.set_defaults(func=cmd_breakout_test)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
