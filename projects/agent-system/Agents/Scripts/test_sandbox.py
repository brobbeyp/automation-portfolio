"""Unit tests for Agents/Scripts/sandbox.py."""

import argparse
import contextlib
from datetime import date, timedelta
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


def load_sandbox():
    path = Path(__file__).resolve().parent / "sandbox.py"
    spec = importlib.util.spec_from_file_location("sandbox", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


sandbox = load_sandbox()

LIST_HEAD = "---\ntype: log\ntags:\n- log\n---\n# Next Builds\n\n## Items\n"


def setUpModule():
    """Keep every test away from the real Next Builds list."""
    folder = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(folder.cleanup)
    path = Path(folder.name) / "Next Builds.md"
    path.write_text(LIST_HEAD, encoding="utf-8")
    patcher = mock.patch.object(sandbox, "NEXT_BUILDS_FILE", path)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


class SandboxPolicyTests(unittest.TestCase):
    def test_validate_pair_allows_phase1_phase2_and_optin_opencode(self):
        sandbox.validate_pair("agy", "claude")
        sandbox.validate_pair("claude", "agy")
        sandbox.validate_pair("opencode", "claude")
        sandbox.validate_pair("opencode", "agy")
        sandbox.validate_pair("agy", "opencode")
        sandbox.validate_pair("agy", "claude", fixer="opencode")

    def test_validate_pair_refuses_codex_until_enabled(self):
        with self.assertRaises(SystemExit) as ctx:
            sandbox.validate_pair("codex", "claude")
        self.assertEqual(ctx.exception.code, 2)

    def test_validate_pair_refuses_same_company(self):
        with self.assertRaises(SystemExit) as ctx:
            sandbox.validate_pair("agy", "agy")
        self.assertEqual(ctx.exception.code, 2)
        with self.assertRaises(SystemExit) as ctx2:
            sandbox.validate_pair("claude", "claude")
        self.assertEqual(ctx2.exception.code, 2)
        with self.assertRaises(SystemExit) as ctx3:
            sandbox.validate_pair("opencode", "opencode")
        self.assertEqual(ctx3.exception.code, 2)

    def test_validate_opencode_model_locked_to_local_qwen(self):
        self.assertEqual(sandbox.validate_opencode_model(None), "ollama/qwen3-coder:30b")
        self.assertEqual(
            sandbox.validate_opencode_model("ollama/qwen3-coder:30b"),
            "ollama/qwen3-coder:30b",
        )
        with self.assertRaises(SystemExit) as ctx:
            sandbox.validate_opencode_model("anthropic/claude-opus-4")
        self.assertEqual(ctx.exception.code, 2)
        with self.assertRaises(SystemExit) as ctx2:
            sandbox.validate_opencode_model("ollama/llama3:8b")
        self.assertEqual(ctx2.exception.code, 2)

    def test_protected_path_detection(self):
        paths = [
            "src/app.py",
            "AGENTS.md",
            ".claude/settings.json",
            ".agents/hooks.json",
            "sub/CLAUDE.md",
            "Agents/Rules/Git workflow.md",
            "README.md",
        ]
        found = sandbox.find_protected_paths(paths)
        self.assertEqual(
            found,
            [
                "AGENTS.md",
                ".claude/settings.json",
                ".agents/hooks.json",
                "sub/CLAUDE.md",
                "Agents/Rules/Git workflow.md",
            ],
        )

    def test_wrap_untrusted_truncates_and_marks(self):
        big = "\n".join(f"line-{i}" for i in range(300))
        wrapped = sandbox.wrap_untrusted(big, "build:agy", max_chars=200, max_lines=10)
        self.assertIn("BEGIN UNTRUSTED CONTAINER OUTPUT (build:agy [TRUNCATED])", wrapped)
        self.assertIn("END UNTRUSTED CONTAINER OUTPUT (build:agy)", wrapped)
        self.assertIn("line-299", wrapped)
        self.assertNotIn("line-0\n", wrapped)

    def test_docker_base_args_hardening_and_no_api_keys(self):
        agy_args = sandbox.docker_base_args("agy", repo_dir="/home/builder/sandbox/builds/b1/repo")
        self.assertIn("--cap-drop=ALL", agy_args)
        self.assertIn("--security-opt=no-new-privileges:true", agy_args)
        self.assertIn("--network=agy_net", agy_args)
        self.assertIn("/home/builder/sandbox/builds/b1/repo:/workspace", agy_args)
        joined = " ".join(agy_args)
        for key in sandbox.FORBIDDEN_ENV_KEYS:
            self.assertNotIn(key, joined)

    def test_docker_base_args_reviewer_is_read_only(self):
        c_args = sandbox.docker_base_args(
            "claude",
            repo_dir="/home/builder/sandbox/builds/b1/repo",
            read_only_repo=True,
        )
        self.assertIn("/home/builder/sandbox/builds/b1/repo:/workspace:ro", c_args)
        self.assertIn("--network=claude_net", c_args)
        self.assertIn("CLAUDE_CONFIG_DIR=/home/dev/.claude", c_args)

        a_args = sandbox.docker_base_args(
            "agy",
            repo_dir="/home/builder/sandbox/builds/b1/repo",
            read_only_repo=True,
        )
        self.assertIn("/home/builder/sandbox/builds/b1/repo:/workspace:ro", a_args)
        self.assertIn("--network=agy_net", a_args)

    def test_docker_base_args_opencode_has_no_internet_proxy_or_auth(self):
        args = sandbox.docker_base_args("opencode", repo_dir="/home/builder/sandbox/builds/b1/repo")
        self.assertIn("--network=opencode_net", args)
        joined = " ".join(args)
        self.assertNotIn("HTTPS_PROXY", joined)
        self.assertNotIn("agy_config", joined)
        self.assertNotIn("claude_config", joined)

    def test_docker_base_args_test_has_no_network_and_no_auth(self):
        args = sandbox.docker_base_args("test", repo_dir="/home/builder/sandbox/builds/b1/repo")
        self.assertIn("--network=none", args)
        joined = " ".join(args)
        self.assertNotIn("agy_config", joined)
        self.assertNotIn("claude_config", joined)
        self.assertNotIn("HTTPS_PROXY", joined)

    def test_resolve_effort_by_tier_and_stage(self):
        self.assertEqual(sandbox.resolve_effort("build", "normal"), "medium")
        self.assertEqual(sandbox.resolve_effort("fix", "normal"), "medium")
        self.assertEqual(sandbox.resolve_effort("build", "risky"), "high")
        self.assertEqual(sandbox.resolve_effort("fix", "risky"), "high")
        self.assertEqual(sandbox.resolve_effort("review", "normal", is_recheck=False), "high")
        self.assertEqual(sandbox.resolve_effort("review", "normal", is_recheck=True), "medium")
        self.assertEqual(sandbox.resolve_effort("review", "risky", is_recheck=True), "high")
        self.assertEqual(sandbox.resolve_effort("review-spec", "risky"), "high")
        self.assertEqual(sandbox.resolve_effort("build", "normal", explicit="high"), "high")

    def test_next_stage_log_increments_without_overwriting(self):
        meta = {"stages": []}
        self.assertEqual(sandbox.next_stage_log(meta, "review"), "logs/review-1.log")
        meta["stages"].append({"log": "logs/review-1.log"})
        self.assertEqual(sandbox.next_stage_log(meta, "review"), "logs/review-2.log")
        self.assertEqual(sandbox.next_stage_log(meta, "fix"), "logs/fix-1.log")

    def test_is_auth_fresh_respects_ttl(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        fresh = {"auth_verified_at": {"agy": (now - timedelta(minutes=10)).isoformat()}}
        stale = {"auth_verified_at": {"agy": (now - timedelta(hours=5)).isoformat()}}
        self.assertTrue(sandbox.is_auth_fresh(fresh, "agy"))
        self.assertFalse(sandbox.is_auth_fresh(fresh, "claude"))
        self.assertFalse(sandbox.is_auth_fresh(stale, "agy"))

    def test_builder_prompt_includes_exact_gate_commands_and_rubric(self):
        p = sandbox.build_builder_prompt(
            "Add feature X",
            "build/x",
            "abc12345",
            checks=["pytest -q", "ruff check ."],
        )
        self.assertIn("Exact Gate Commands", p)
        self.assertIn("`pytest -q`", p)
        self.assertIn("`ruff check .`", p)
        self.assertIn("fail without your change", p)
        fixer = sandbox.build_builder_prompt("Add feature X", "build/x", "abc12345", findings="1. [LOW] x")
        self.assertIn("Never weaken a test", fixer)
        for prompt in (p, fixer):
            self.assertIn(sandbox.TEST_SCOPE_RULE, prompt)

    def test_review_prompt_injects_gate_summary_and_aligns_tool_guidance(self):
        p_claude = sandbox.build_review_prompt(
            "Spec", "base1", "head2", "1 file changed", "+x",
            reviewer="claude",
            gate_summary="[check 1] PASS (0.5s): pytest",
        )
        self.assertIn("Verified Gate Output (--network=none)", p_claude)
        self.assertIn("[check 1] PASS (0.5s): pytest", p_claude)
        self.assertIn("Read, Glob, Grep", p_claude)
        self.assertIn("Skip pure style/formatting nitpicks", p_claude)
        self.assertIn("audit the tests independently against the spec", p_claude)
        self.assertIn("weakened or removed", p_claude)
        self.assertIn("flag redundant tests", p_claude)

        p_agy = sandbox.build_review_prompt(
            "Spec", "base1", "head2", "1 file changed", "+x",
            reviewer="agy",
        )
        self.assertIn("read-only `git` commands", p_agy)
        self.assertNotIn("Verified Gate Output", p_agy)

    def test_spec_review_prompt_is_read_only_and_pre_build(self):
        p = sandbox.build_spec_review_prompt("Build a cache", reviewer="claude")
        self.assertIn("BEFORE any code is written", p)
        self.assertIn("Build a cache", p)
        self.assertIn("Read, Glob, Grep", p)


class SandboxGateExportMergeTests(unittest.TestCase):
    def _base_meta(self, **overrides):
        meta = {
            "build_id": "demo-task-20261231-120000",
            "repo_name": "demo",
            "task": "task",
            "tier": "normal",
            "branch": "build/task",
            "base_branch": "main",
            "base_commit": "aaaa1111",
            "head_commit": "bbbb2222",
            "gated_commit": "bbbb2222",
            "last_gate_summary": None,
            "last_gate": {"commit": "bbbb2222", "result": "pass", "run": 3, "failed": 0, "skipped": 0},
            "last_review_log": None,
            "checks": ["pytest -q"],
            "builder": "agy",
            "reviewer": "claude",
            "fixer": "agy",
            "status": "built",
            "stages": [],
        }
        meta.update(overrides)
        return meta

    def _run_gate_with(self, meta, runner_proc, git_side_effect):
        saved = {}
        args = argparse.Namespace(build_id=meta["build_id"], commands=[], timeout=60)
        buf = io.StringIO()
        with (
            mock.patch.object(sandbox, "load_meta", return_value=meta),
            mock.patch.object(sandbox, "save_meta", side_effect=lambda _bid, m: saved.update(m)),
            mock.patch.object(sandbox, "container_git", side_effect=git_side_effect),
            mock.patch.object(
                sandbox,
                "wsl_run",
                side_effect=[runner_proc, subprocess.CompletedProcess([], 0, b"", b"")],
            ),
            contextlib.redirect_stdout(buf),
        ):
            rc = sandbox.cmd_gate(args)
        self.gate_output = buf.getvalue()
        return rc, saved

    def _fake_host_git(
        self,
        *,
        status_out: str = "",
        branch_out: str = "main\n",
        cat_file_rc: int = 0,
        merge_rc: int = 0,
        merge_err: str = "",
    ):
        """Return a host_git mock where every step succeeds unless explicitly configured to fail."""
        def _dispatch(_repo, *git_args, **_kwargs):
            cmd = git_args[0] if git_args else ""
            if cmd == "status":
                return subprocess.CompletedProcess([], 0, status_out, "")
            if cmd == "rev-parse":
                return subprocess.CompletedProcess([], 0, branch_out, "")
            if cmd == "cat-file":
                return subprocess.CompletedProcess([], cat_file_rc, "", "")
            if cmd == "merge":
                return subprocess.CompletedProcess([], merge_rc, "", merge_err)
            raise AssertionError(f"unexpected host_git call: {git_args!r}")

        return mock.MagicMock(side_effect=_dispatch)

    def _assert_die(self, fn, *, expected_code: int, expected_msg: str) -> str:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                fn()
        self.assertEqual(ctx.exception.code, expected_code)
        stderr_text = err.getvalue()
        self.assertIn(expected_msg, stderr_text)
        return stderr_text

    def test_cmd_gate_passes_and_records_gated_commit_and_summary(self):
        meta = self._base_meta(gated_commit=None)
        payload = json.dumps([{"cmd": "pytest -q", "rc": 0, "elapsed": 0.4, "output": "..\n2 passed in 0.31s\n"}]).encode()
        rc, saved = self._run_gate_with(
            meta,
            subprocess.CompletedProcess([], 0, payload, b""),
            ["bbbb2222", "", "bbbb2222", ""],
        )
        self.assertEqual(rc, 0)
        self.assertEqual(saved["gated_commit"], "bbbb2222")
        self.assertEqual(saved["status"], "gated")
        self.assertIn("PASS (0.4s): pytest -q", saved["last_gate_summary"])
        self.assertIn("GATE PASS bbbb2222: 2 run, 0 failed, 0 skipped", self.gate_output)
        self.assertNotIn("2 passed in", self.gate_output)  # details stay in gate.log

    def test_cmd_gate_is_incomplete_when_tests_are_missing_or_skipped(self):
        passed = {"cmd": "a", "rc": 0, "elapsed": 0.1, "output": "3 passed in 0.10s"}
        syntax = {"cmd": "b", "rc": 0, "elapsed": 0.1, "output": ""}
        skipped = {"cmd": "c", "rc": 0, "elapsed": 0.1,
                   "output": "test_a (t.A.test_a) ... skipped 'needs browser'\n\nRan 27 tests in 0.000s\n\nOK (skipped=27)\n"}
        for items, why in (
            ([syntax], "no tests are known to have run (test count unknown)"),
            ([skipped], "check 1 ran no tests; check 1 skipped 27 (0 run, 0 failed, 27 skipped)"),
            ([passed, skipped], "check 2 ran no tests; check 2 skipped 27 (3 run, 0 failed, 27 skipped)"),
        ):
            with self.subTest(why=why):
                rc, saved = self._run_gate_with(
                    self._base_meta(gated_commit=None),
                    subprocess.CompletedProcess([], 0, json.dumps(items).encode(), b""),
                    ["bbbb2222", "", "bbbb2222", ""],
                )
                self.assertEqual(rc, 0)
                self.assertIn(f"GATE INCOMPLETE bbbb2222: {why}", self.gate_output)
                self.assertIn(f"GATE INCOMPLETE bbbb2222: {why}", saved["last_gate_summary"])
                self.assertNotIn("GATE PASS", self.gate_output)
                self.assertEqual((saved["status"], saved["gated_commit"]), ("gate_incomplete", "bbbb2222"))
        self.assertIn("needs browser", self.gate_output)  # names what did not run

    def test_cmd_gate_failing_check_clears_gated_commit(self):
        meta = self._base_meta(gated_commit="bbbb2222")
        payload = json.dumps([{"cmd": "pytest -q", "rc": 1, "elapsed": 0.3, "output": "FAIL\n"}]).encode()
        rc, saved = self._run_gate_with(
            meta,
            subprocess.CompletedProcess([], 0, payload, b""),
            ["bbbb2222", "", "bbbb2222", ""],
        )
        self.assertEqual(rc, 1)
        self.assertIsNone(saved["gated_commit"])
        self.assertEqual(saved["status"], "gate_failed")
        self.assertIn("FAIL\n", self.gate_output)  # details are shown on failure

        # A failure hidden by `|| true` or a pipe still fails the gate
        payload = json.dumps([{"cmd": "x || true", "rc": 0, "elapsed": 0.3, "output": "1 failed, 2 passed in 0.2s"}]).encode()
        rc, saved = self._run_gate_with(
            meta, subprocess.CompletedProcess([], 0, payload, b""), ["bbbb2222", "", "bbbb2222", ""],
        )
        self.assertEqual((rc, saved["gated_commit"], saved["status"]), (1, None, "gate_failed"))

    def test_cmd_gate_nonzero_runner_exit_clears_gated_commit(self):
        meta = self._base_meta(gated_commit="bbbb2222")
        rc, saved = self._run_gate_with(
            meta,
            subprocess.CompletedProcess([], 125, b"", b"docker run failed"),
            ["bbbb2222", "", "bbbb2222", ""],
        )
        self.assertEqual(rc, 1)
        self.assertIsNone(saved["gated_commit"])
        self.assertEqual(saved["status"], "gate_failed")
        self.assertIn("FAIL (exit 125)", saved["last_gate_summary"])

        rc, saved = self._run_gate_with(
            self._base_meta(gated_commit="bbbb2222"),
            subprocess.TimeoutExpired("wsl", 60),
            ["bbbb2222", "", "bbbb2222", ""],
        )
        self.assertEqual((rc, saved["gated_commit"]), (1, None))

    def test_cmd_gate_bad_runner_output_clears_gated_commit(self):
        meta = self._base_meta(gated_commit="bbbb2222")
        rc, saved = self._run_gate_with(
            meta,
            subprocess.CompletedProcess([], 0, b"not-json", b""),
            ["bbbb2222", "", "bbbb2222", ""],
        )
        self.assertEqual(rc, 1)
        self.assertIsNone(saved["gated_commit"])
        self.assertEqual(saved["status"], "gate_failed")

    def test_cmd_gate_invalidated_when_check_changes_head_or_leaves_dirty(self):
        payload = json.dumps([{"cmd": "pytest -q", "rc": 0, "elapsed": 0.1, "output": "ok"}]).encode()
        # Case 1: HEAD moved during test
        rc1, saved1 = self._run_gate_with(
            self._base_meta(gated_commit="bbbb2222"),
            subprocess.CompletedProcess([], 0, payload, b""),
            ["bbbb2222", "", "cccc3333", ""],
        )
        self.assertEqual(rc1, 1)
        self.assertIsNone(saved1["gated_commit"])
        # Case 2: working tree left dirty after test
        rc2, saved2 = self._run_gate_with(
            self._base_meta(gated_commit="bbbb2222"),
            subprocess.CompletedProcess([], 0, payload, b""),
            ["bbbb2222", "", "bbbb2222", "?? leftover.tmp"],
        )
        self.assertEqual(rc2, 1)
        self.assertIsNone(saved2["gated_commit"])

    def test_cmd_export_refuses_when_head_is_not_gated_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = self._base_meta(gated_commit="aaaa1111")
            args = argparse.Namespace(build_id=meta["build_id"], repo=tmp, allow_ungated=False)
            wsl_mock = mock.MagicMock(side_effect=AssertionError("wsl_run must not be called"))
            save_mock = mock.MagicMock(side_effect=AssertionError("save_meta must not be called"))
            git_mock = mock.MagicMock(side_effect=AssertionError("host_git must not be called"))
            with (
                mock.patch.object(sandbox, "load_meta", return_value=meta),
                mock.patch.object(sandbox, "container_git", return_value="bbbb2222"),
                mock.patch.object(sandbox, "wsl_run", wsl_mock),
                mock.patch.object(sandbox, "save_meta", save_mock),
                mock.patch.object(sandbox, "host_git", git_mock),
            ):
                self._assert_die(
                    lambda: sandbox.cmd_export(args),
                    expected_code=2,
                    expected_msg="has not passed the gate",
                )
            wsl_mock.assert_not_called()
            save_mock.assert_not_called()
            git_mock.assert_not_called()

    def test_cmd_merge_success_fast_forwards_exact_gated_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = self._base_meta(gated_commit="bbbb2222", branch="build/task", base_branch="main")
            args = argparse.Namespace(build_id=meta["build_id"], repo=tmp, accept_incomplete=False)
            git_mock = self._fake_host_git()
            saved = {}
            wsl_mock = mock.MagicMock(side_effect=AssertionError("wsl_run must not be called"))
            out = io.StringIO()
            with (
                mock.patch.object(sandbox, "load_meta", return_value=meta),
                mock.patch.object(sandbox, "host_git", git_mock),
                mock.patch.object(sandbox, "save_meta", side_effect=lambda _bid, m: saved.update(m)),
                mock.patch.object(sandbox, "wsl_run", wsl_mock),
                contextlib.redirect_stdout(out),
            ):
                rc = sandbox.cmd_merge(args)
            self.assertEqual(rc, 0)
            self.assertEqual(saved["status"], "merged")
            merge_calls = [c for c in git_mock.call_args_list if len(c.args) >= 2 and c.args[1] == "merge"]
            self.assertEqual(len(merge_calls), 1)
            self.assertEqual(merge_calls[0].args[1:], ("merge", "--ff-only", "bbbb2222"))
            wsl_mock.assert_not_called()

    def test_cmd_merge_refuses_without_gated_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = self._base_meta(gated_commit=None)
            args = argparse.Namespace(build_id=meta["build_id"], repo=tmp, accept_incomplete=False)
            git_mock = self._fake_host_git()
            save_mock = mock.MagicMock()
            wsl_mock = mock.MagicMock(side_effect=AssertionError("wsl_run must not be called"))
            with (
                mock.patch.object(sandbox, "load_meta", return_value=meta),
                mock.patch.object(sandbox, "host_git", git_mock),
                mock.patch.object(sandbox, "save_meta", save_mock),
                mock.patch.object(sandbox, "wsl_run", wsl_mock),
            ):
                self._assert_die(
                    lambda: sandbox.cmd_merge(args),
                    expected_code=2,
                    expected_msg="build has no gated commit",
                )
            git_mock.assert_not_called()
            save_mock.assert_not_called()

    def test_cmd_merge_refuses_dirty_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = self._base_meta(gated_commit="bbbb2222", base_branch="main")
            args = argparse.Namespace(build_id=meta["build_id"], repo=tmp, accept_incomplete=False)
            git_mock = self._fake_host_git(status_out=" M app.py\n")
            save_mock = mock.MagicMock()
            wsl_mock = mock.MagicMock(side_effect=AssertionError("wsl_run must not be called"))
            with (
                mock.patch.object(sandbox, "load_meta", return_value=meta),
                mock.patch.object(sandbox, "host_git", git_mock),
                mock.patch.object(sandbox, "save_meta", save_mock),
                mock.patch.object(sandbox, "wsl_run", wsl_mock),
            ):
                self._assert_die(
                    lambda: sandbox.cmd_merge(args),
                    expected_code=2,
                    expected_msg="target repo has uncommitted changes",
                )
            merge_calls = [c for c in git_mock.call_args_list if len(c.args) >= 2 and c.args[1] == "merge"]
            self.assertEqual(merge_calls, [])
            save_mock.assert_not_called()

    def test_cmd_merge_refuses_wrong_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = self._base_meta(gated_commit="bbbb2222", base_branch="main")
            args = argparse.Namespace(build_id=meta["build_id"], repo=tmp, accept_incomplete=False)
            git_mock = self._fake_host_git(branch_out="feature\n")
            save_mock = mock.MagicMock()
            wsl_mock = mock.MagicMock(side_effect=AssertionError("wsl_run must not be called"))
            with (
                mock.patch.object(sandbox, "load_meta", return_value=meta),
                mock.patch.object(sandbox, "host_git", git_mock),
                mock.patch.object(sandbox, "save_meta", save_mock),
                mock.patch.object(sandbox, "wsl_run", wsl_mock),
            ):
                self._assert_die(
                    lambda: sandbox.cmd_merge(args),
                    expected_code=2,
                    expected_msg="expected base branch 'main'",
                )
            merge_calls = [c for c in git_mock.call_args_list if len(c.args) >= 2 and c.args[1] == "merge"]
            self.assertEqual(merge_calls, [])
            save_mock.assert_not_called()

    def test_cmd_merge_refuses_unexported_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = self._base_meta(gated_commit="bbbb2222", base_branch="main")
            args = argparse.Namespace(build_id=meta["build_id"], repo=tmp, accept_incomplete=False)
            git_mock = self._fake_host_git(cat_file_rc=1)
            save_mock = mock.MagicMock()
            wsl_mock = mock.MagicMock(side_effect=AssertionError("wsl_run must not be called"))
            with (
                mock.patch.object(sandbox, "load_meta", return_value=meta),
                mock.patch.object(sandbox, "host_git", git_mock),
                mock.patch.object(sandbox, "save_meta", save_mock),
                mock.patch.object(sandbox, "wsl_run", wsl_mock),
            ):
                self._assert_die(
                    lambda: sandbox.cmd_merge(args),
                    expected_code=2,
                    expected_msg="not yet exported",
                )
            merge_calls = [c for c in git_mock.call_args_list if len(c.args) >= 2 and c.args[1] == "merge"]
            self.assertEqual(merge_calls, [])
            save_mock.assert_not_called()

    def test_cmd_merge_refuses_non_fast_forward(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = self._base_meta(gated_commit="bbbb2222", base_branch="main")
            args = argparse.Namespace(build_id=meta["build_id"], repo=tmp, accept_incomplete=False)
            git_mock = self._fake_host_git(merge_rc=128, merge_err="fatal: Not possible to fast-forward")
            save_mock = mock.MagicMock()
            wsl_mock = mock.MagicMock(side_effect=AssertionError("wsl_run must not be called"))
            with (
                mock.patch.object(sandbox, "load_meta", return_value=meta),
                mock.patch.object(sandbox, "host_git", git_mock),
                mock.patch.object(sandbox, "save_meta", save_mock),
                mock.patch.object(sandbox, "wsl_run", wsl_mock),
            ):
                self._assert_die(
                    lambda: sandbox.cmd_merge(args),
                    expected_code=1,
                    expected_msg="fast-forward merge refused",
                )
            merge_calls = [c for c in git_mock.call_args_list if len(c.args) >= 2 and c.args[1] == "merge"]
            self.assertEqual(len(merge_calls), 1)
            self.assertEqual(merge_calls[0].args[1:], ("merge", "--ff-only", "bbbb2222"))
            save_mock.assert_not_called()


class TestCountTests(unittest.TestCase):
    def test_parse_test_counts_for_each_runner(self):
        node = "# tests {}\n# suites 0\n# pass {}\n# fail {}\n# cancelled 0\n# skipped {}\n# todo {}\n# duration_ms 9.1\n"
        cases = {
            "Ran 360 tests in 136.2s\r\n\r\nOK (skipped=27)\r\n": (333, 0, 27),
            "Ran 5 tests in 0.1s\n\nFAILED (failures=1, errors=2, skipped=1, expected failures=1)\n": (4, 3, 1),
            "Ran 0 tests in 0.000s\n\nNO TESTS RAN\n": (0, 0, 0),
            "Ran 2 tests in 0.1s\n\nOK\n--\nRan 3 tests in 0.1s\n\nOK\n": (5, 0, 0),
            "Ran 5 tests in 0.1s\nKilled": None,
            "\x1b[32m==== \x1b[1m3 passed\x1b[0m, 1 skipped, 2 deselected, 4 warnings in 65.02s (0:01:05) ====\x1b[0m": (3, 0, 3),
            "2 failed, 3 passed, 1 xfailed, 1 error in 0.12s": (6, 3, 0),
            "no tests ran in 0.00s": (0, 0, 0),
            "12 files checked in 0.3s": None,
            "All checks passed!": None,
            "ok 1 - a\nok 2 - b # SKIP\n" + node.format(4, 1, 1, 1, 1): (2, 1, 2),
            # node counts a file without tests as a passing test
            "ok 1 - /workspace/none.test.js\n  ---\n" + node.format(1, 1, 0, 0, 0): (0, 0, 0),
            "\u2714 C:\\app\\none.test.js (27.8ms)\n" + node.format(1, 1, 0, 0, 0).replace("#", "\u2139"): (0, 0, 0),
        }
        for output, expected in cases.items():
            with self.subTest(output=output):
                counts = sandbox.parse_test_counts(output)
                self.assertEqual(counts and tuple(counts.values()), expected)

    def test_count_changed_lines_separates_tests_from_code(self):
        numstat = "23\t4\tapp/engine.py\n100\t2\ttests/helpers.py\n50\t0\ttest_engine.py\n7\t1\tweb/a.test.js\n5\t5\tREADME.md\n-\t-\ticon.png"
        self.assertEqual(
            sandbox.count_changed_lines(numstat),
            {"code": [23, 4], "tests": [157, 3], "other": [5, 5]},
        )


class MergeWithRealGitTests(unittest.TestCase):
    """`merge` against a real repo: main has one commit, build/task adds test_new.py."""

    PY = f'"{sys.executable}"'

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name).resolve() / "temp"
        self.repo = Path(folder.name).resolve() / "demo"
        self.temp.mkdir()
        self.repo.mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.base = self.commit("app.py", "x = 1\n")
        self.git("checkout", "-b", "build/task")
        self.built = self.commit("test_new.py", (
            "import os, pathlib, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_runs_outside_project(self):\n"
            "        self.assertFalse(pathlib.Path.cwd().is_relative_to(os.environ['BUILD_REPO']))\n"
            "    @unittest.skipIf('SKIP' in os.environ, 'needs browser')\n"
            "    def test_page(self): pass\n"
        ))
        self.git("checkout", "main")
        self.saved = {}

    def git(self, *args):
        res = sandbox.host_git(self.repo, *args)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout.strip()

    def commit(self, name, text):
        (self.repo / name).write_text(text, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-m", name)
        return self.git("rev-parse", "HEAD")

    def merge(self, windows_checks=(), *, gate="pass", accept=False, timeout=60):
        """Return (exit code, all output); exit code 0 means merged."""
        counted = {"commit": self.built, "result": gate, "reasons": ["check 1 skipped 27"], "checks": []}
        meta = {
            "build_id": "b1", "repo_name": "demo", "task": "task", "base_branch": "main", "gated_commit": self.built,
            "last_gate": counted if gate else None, "windows_checks": list(windows_checks), "stages": [],
        }
        args = argparse.Namespace(build_id="b1", repo=str(self.repo), accept_incomplete=accept, timeout=timeout)
        out = io.StringIO()
        with (
            mock.patch.object(sandbox, "load_meta", return_value=meta),
            mock.patch.object(sandbox, "save_meta", side_effect=lambda _bid, m: self.saved.update(m)),
            mock.patch.object(sandbox, "wsl_run", return_value=subprocess.CompletedProcess([], 0, b"", b"")),
            mock.patch.object(tempfile, "tempdir", str(self.temp)),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            try:
                code = sandbox.cmd_merge(args)
            except SystemExit as e:
                code = e.code
        self.assertEqual(self.git("rev-parse", "main"), self.built if code == 0 else self.base, out.getvalue())
        self.assertEqual(list(self.temp.iterdir()), [], "temporary worktree left behind")
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        return code, out.getvalue()

    def test_complete_windows_run_covers_incomplete_gate(self):
        code, out = self.merge([f"{self.PY} -m unittest"], gate="incomplete")
        self.assertEqual(code, 0, out)
        run = self.saved["windows_run"]
        self.assertEqual((run["commit"], run["result"], run["run"], run["skipped"]), (self.built, "pass", 2, 0))
        self.assertEqual(self.saved["status"], "merged")

    def test_windows_failure_timeout_or_no_tests_always_stops(self):
        for checks, timeout, why in (
            ([f'{self.PY} -c "raise SystemExit(3)"'], 60, "check 1 exited 3"),
            ([f'{self.PY} -c "import time; time.sleep(30)"'], 1, "check 1 timed out"),
            ([f'{self.PY} -c "pass"', f"{self.PY} -m unittest app & exit 0"], 60, "check 2 ran no tests"),
        ):
            with self.subTest(why=why):
                code, out = self.merge(checks, accept=True, timeout=timeout)
                self.assertEqual(code, 1, out)
                self.assertIn("nothing merged", out)
                self.assertIn(why, out)
                self.assertEqual(self.saved["windows_run"]["commit"], self.built)

    def test_untested_code_needs_accept_incomplete(self):
        with mock.patch.dict(os.environ, {"SKIP": "1"}):
            windows = [f"{self.PY} -m unittest -v"]
            for name, kwargs, shown in (
                ("skipped on Windows", {"windows_checks": windows}, "needs browser"),
                ("incomplete gate, no Windows checks", {"gate": "incomplete"}, "check 1 skipped 27"),
                ("gate from before counting", {"gate": None}, "did not count tests"),
            ):
                with self.subTest(name):
                    code, out = self.merge(**kwargs)
                    self.assertEqual(code, 2, out)
                    self.assertIn("--accept-incomplete", out)
                    self.assertIn(shown, out)
            code, out = self.merge(windows, accept=True)
        self.assertEqual(code, 0, out)
        self.assertIn("check 1 skipped 1", self.saved["accepted_incomplete"])

    def test_moved_base_is_refused_before_running_agent_code(self):
        self.base = self.commit("other.py", "y = 2\n")
        code, out = self.merge([f"{self.PY} -m unittest"])
        self.assertEqual(code, 1)
        self.assertIn("fast-forward merge refused", out)
        self.assertNotIn("windows_run", self.saved)


class TokenTrackingTests(unittest.TestCase):
    CLAUDE = {
        "type": "result", "is_error": False, "result": "No findings.", "usage": {"input_tokens": 1, "output_tokens": 1},
        "modelUsage": {
            "claude-opus-x": {"inputTokens": 2, "outputTokens": 40, "cacheReadInputTokens": 100, "cacheCreationInputTokens": 8},
            "claude-haiku-x": {"inputTokens": 5, "outputTokens": 1, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0},
        },
    }
    AGY = {
        "status": "SUCCESS", "response": "Built.\n",
        "usage": {"input_tokens": 70, "output_tokens": 12, "thinking_tokens": 7, "cache_read_tokens": 300, "total_tokens": 82},
    }

    def run_container(self, parse, stdout, *, rc=0, stderr=b"warn: slow\n"):
        """Run with a fake WSL; self.logged is the text appended to the readable log."""
        result = stdout if isinstance(stdout, Exception) else subprocess.CompletedProcess([], rc, stdout.encode(), stderr)
        done = subprocess.CompletedProcess([], 0, b"", b"")

        def fake_wsl(cmd, *, stdin_bytes=None, **_kwargs):
            if stdin_bytes is not None:
                self.logged = stdin_bytes.decode()
                return done
            if "docker run" not in cmd:
                return done
            if isinstance(result, Exception):
                raise result
            return result

        with mock.patch.object(sandbox, "wsl_run", side_effect=fake_wsl):
            return sandbox.run_model_container(
                "b1", "review", ["docker", "run", "img"], "logs/review-1.log", 5, "opus", parse=parse
            )

    def test_json_reply_gives_readable_log_and_tokens(self):
        run = self.run_container(sandbox.parse_claude_json, json.dumps(self.CLAUDE))
        self.assertEqual((run.rc, run.model, self.logged), (0, "claude-opus-x", "No findings.\n"))
        self.assertEqual(run.text, "warn: slow\nNo findings.")
        self.assertEqual(run.tokens, {"input": 7, "output": 41, "cache_read": 100, "cache_write": 8, "total": 156})

        # Text before the JSON is kept; agy's cached reads are added to its total
        run = self.run_container(sandbox.parse_agy_json, "notice\n" + json.dumps(self.AGY))
        self.assertEqual(self.logged, "notice\nBuilt.\n")
        self.assertEqual(run.tokens, {"input": 70, "output": 12, "cache_read": 300, "total": 382})

    def test_unreadable_failed_or_timed_out_replies_are_never_lost_or_counted_as_zero(self):
        run = self.run_container(sandbox.parse_agy_json, "Error: quota {", rc=1)
        self.assertEqual((run.rc, run.tokens, self.logged), (1, "unknown", "Error: quota {\n"))

        failed = {**self.CLAUDE, "is_error": True, "result": ""}
        run = self.run_container(sandbox.parse_claude_json, json.dumps(failed))
        self.assertEqual((run.rc, run.reply, run.tokens["total"]), (1, "", 156))
        self.assertIn('"is_error": true', self.logged)

        run = self.run_container(sandbox.parse_claude_json, subprocess.TimeoutExpired("wsl", 65, output=b"partial"))
        self.assertEqual((run.rc, run.timed_out, run.tokens), (124, True, "unknown"))
        self.assertIn("partial\n[stage timed out", self.logged)

    def test_every_review_attempt_is_recorded(self):
        meta = {"builder": "agy", "reviewer": "claude", "base_commit": "aaaa1111", "stages": []}
        tokens = {"input": 2, "output": 3, "total": 5}
        runs = [
            sandbox.StageRun(124, "", "", "opus", "unknown", 600.0, True),
            KeyboardInterrupt(),
            sandbox.StageRun(0, "No findings.", "No findings.", "claude-opus-x", tokens, 61.0),
        ]
        args = argparse.Namespace(
            build_id="b1", reviewer=None, base=None, model=None, effort=None, recheck_auth=False, timeout=600
        )
        saves = []
        out = io.StringIO()
        with (
            mock.patch.object(sandbox, "load_meta", return_value=meta),
            mock.patch.object(sandbox, "save_meta", side_effect=lambda _bid, m: saves.append(json.dumps(m))),
            mock.patch.object(sandbox, "ensure_auth"),
            mock.patch.object(sandbox, "container_git", side_effect=lambda _bid, cmd, *_a: "" if cmd == "status" else "bbbb2222"),
            mock.patch.object(sandbox, "wsl_run", return_value=subprocess.CompletedProcess([], 0, b"spec", b"")),
            mock.patch.object(sandbox, "_run_readonly_reviewer", side_effect=runs),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            self.assertEqual(sandbox.cmd_review(args), 1)
            with self.assertRaises(KeyboardInterrupt):
                sandbox.cmd_review(args)
            self.assertEqual(len(json.loads(saves[-1])["stages"]), 2)  # saved although the run was killed
            self.assertEqual(sandbox.cmd_review(args), 0)
        stages = json.loads(saves[-1])["stages"]
        self.assertEqual([(st["ok"], st["tokens"]) for st in stages], [(False, "unknown"), (False, "unknown"), (True, tokens)])
        self.assertEqual([st.get("note") for st in stages], ["timed out", "started; never finished", None])
        self.assertEqual(sandbox.token_report(meta)[-1], "Total tokens: 5 + 2 of 3 stages unknown")
        self.assertEqual(sandbox.token_report({"stages": stages[:1]})[-1], "Total tokens: unknown")


class NextBuildsTests(unittest.TestCase):
    def setUp(self):
        sandbox.NEXT_BUILDS_FILE.write_text(LIST_HEAD, encoding="utf-8")

    def next(self, *argv):
        """Return (exit code, output) of `sandbox.py next ...`."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = sandbox.main(["next", *argv])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def check(self, repo="C:/elsewhere/demo", **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            sandbox.check_next_builds(Path(repo), **kwargs)
        return out.getvalue()

    def set_items(self, *lines):
        sandbox.NEXT_BUILDS_FILE.write_text(LIST_HEAD + "".join(f"{line}\n" for line in lines), encoding="utf-8")

    def items(self):
        text = sandbox.NEXT_BUILDS_FILE.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(LIST_HEAD))
        return text[len(LIST_HEAD):].splitlines()

    def test_add_list_and_drop(self):
        today = date.today()
        self.assertEqual(self.next("add", "demo", "fix login", "Retry | on\ntimeout", "--after", "auth")[0], 0)
        self.assertEqual(self.items(), [f"- demo | fix-login | Retry / on timeout | after: auth | added {today}"])
        self.assertIn("already listed", self.next("add", "Demo", "fix-login", "again")[1])
        for unsafe in ("run #agent now", "type: agent-task", "- [ ] do it"):
            self.assertEqual(self.next("add", "demo", "x", unsafe)[0], 2)
        for i in range(sandbox.NEXT_MAX_ITEMS - 1):
            self.assertEqual(self.next("add", "demo", f"t{i}", "x")[0], 0)
        self.assertIn("drop one first", self.next("add", "demo", "one-more", "x")[1])
        self.assertEqual(self.next("drop", "demo", "fix-login")[0], 0)
        code, listed = self.next()
        self.assertEqual((code, listed.splitlines()), (0, [*self.items(), "9 of 10 items"]))

    def test_reminder_expiry_and_keep(self):
        today = date.today()

        def line(slug, age, reminded=None):
            tail = f" | reminded {today - timedelta(days=reminded)}" if reminded is not None else ""
            return f"- demo | {slug} | x | after: none | added {today - timedelta(days=age)}{tail}"

        self.set_items(line("new", 6), line("due", 7), line("never-reminded", 40),
                       line("reminded-today", 20, 0), line("waiting", 13, 6), line("old", 14, 1))
        out = self.check(project="other")
        self.assertEqual(self.items(), [
            line("new", 6), line("due", 7, 0), line("never-reminded", 40, 0),
            line("reminded-today", 20, 0), line("waiting", 13, 6),
        ])
        self.assertEqual(out.count("keep or drop?"), 4)
        self.assertIn(f"removed after 14 days: {line('old', 14, 1)}", out)
        self.assertNotIn("| new |", out)
        self.assertIn(line("new", 6), self.check(project="demo"))

        self.next("keep", "demo", "due")
        self.assertIn(line("due", 0), self.items())

    def test_merge_removes_its_line_and_keeps_unreadable_ones(self):
        broken = "- demo | task | half a line"
        other = f"- other | task | x | after: none | added {date.today()}"
        self.set_items(f"- Demo | task | x | after: none | added {date.today()}", broken, other)
        out = self.check(merged=("demo", "task"))
        self.assertEqual(self.items(), [broken, other])
        self.assertIn(f"left as is: {broken}", out)

    def test_list_problems_only_warn_and_own_repo_is_not_changed_before_a_build(self):
        due = "- demo | due | x | after: none | added 2020-01-01"
        self.set_items(due)
        self.assertIn("keep or drop?", self.check(repo=sandbox.NEXT_BUILDS_FILE.parent, project="demo"))
        self.assertEqual(self.items(), [due])
        with mock.patch.object(sandbox.os, "replace", side_effect=PermissionError("locked")):
            self.assertIn("WARNING: Next Builds list not checked: locked", self.check(project="demo"))
        self.assertEqual(self.items(), [due])
        self.assertEqual(len(list(sandbox.NEXT_BUILDS_FILE.parent.iterdir())), 1)  # no temporary file left
        with mock.patch.object(sandbox, "NEXT_BUILDS_FILE", Path("Z:/missing.md")):
            self.assertIn("WARNING", self.check(project="demo"))


if __name__ == "__main__":
    unittest.main()
