import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INITIALIZE = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}


def request(id, method, **params):
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": params}


def call(id, **arguments):
    return request(id, "tools/call", name="read_page", arguments=arguments)


def exchange(command, *messages):
    """Run a server from another folder; return its answers in order, and stderr."""
    lines = [m if isinstance(m, bytes) else json.dumps(m, ensure_ascii=False).encode() for m in messages]
    done = subprocess.run(command, input=b"\n".join(lines) + b"\n", capture_output=True, timeout=30,
                          cwd=tempfile.gettempdir(), env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert b"\r" not in done.stdout
    return [json.loads(line) for line in done.stdout.decode("utf-8").splitlines()], done.stderr.decode()


SLOW = [sys.executable, "-m", "tests.slow_server"]


class BothStartForms(unittest.TestCase):
    def test_exchange(self):
        script = str(ROOT / "page_reader" / "server.py")
        for command in ([sys.executable, script], [sys.executable, "-I", script],  # -I ignores PYTHONPATH
                        [sys.executable, "-m", "page_reader.server"]):
            answers, errors = exchange(
                command, INITIALIZE, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                request(1, "tools/list"), call(2, url="http://127.0.0.1/caf\u00e9-\u65e5\u672c"))
            self.assertEqual(errors, "")
            self.assertEqual([a["id"] for a in answers], [0, 1, 2])
            self.assertEqual(answers[0]["result"]["protocolVersion"], "2025-06-18")
            self.assertEqual(answers[0]["result"]["serverInfo"]["name"], "pagereader")
            tool, = answers[1]["result"]["tools"]
            self.assertEqual((tool["name"], tool["annotations"]["readOnlyHint"], tool["inputSchema"]["required"]),
                             ("read_page", True, ["url"]))
            self.assertTrue(answers[2]["result"]["isError"])
            text = answers[2]["result"]["content"][0]["text"]
            self.assertIn("private_address", text)
            self.assertIn("caf\u00e9-\u65e5\u672c", text)


class MaxBytes(unittest.TestCase):
    def test_option(self):
        server = [sys.executable, str(ROOT / "page_reader" / "server.py"), "--max-bytes"]
        answers, errors = exchange([*server, "9500"], request(1, "ping"))
        self.assertEqual((answers, errors), ([{"jsonrpc": "2.0", "id": 1, "result": {}}], ""))
        for bad in ("7999", "many"):
            answers, errors = exchange([*server, bad], request(1, "ping"))
            self.assertEqual(answers, [])
            self.assertIn("--max-bytes", errors)


class Protocol(unittest.TestCase):
    def test_page_with_other_alphabets(self):
        (answer,), _ = exchange(SLOW, call("a", url="http://e.com/"))
        self.assertEqual((answer["id"], answer["result"]["isError"]), ("a", False))
        self.assertIn("Title: \u65e5\u672c", answer["result"]["content"][0]["text"])
        self.assertIn("caf\u00e9 \u65e5\u672c \U0001f600", answer["result"]["content"][0]["text"])

    def test_slow_page_does_not_block(self):
        answers, errors = exchange(SLOW, call(1, url="http://slow.com/"), request(2, "ping"), call(3, url="http://e.com/"))
        self.assertEqual([a["id"] for a in answers], [2, 3, 1])
        self.assertEqual(answers[0]["result"], {})
        self.assertIn("slow page", answers[2]["result"]["content"][0]["text"])
        self.assertIn("a stray print", errors)

    def test_too_many_pages_at_once(self):
        answers, _ = exchange(SLOW, *(call(n, url="http://slow.com/") for n in range(9)))
        self.assertEqual(answers[0]["id"], 8)
        self.assertIn("rate_limited_here", answers[0]["result"]["content"][0]["text"])
        self.assertEqual(sum(a["result"]["isError"] for a in answers), 1)

    def test_bad_messages(self):
        answers, errors = exchange(
            SLOW, b"{bad", b"\xff\xfe", b"[]", b"5", b"", b"[" * 100_000, {"jsonrpc": "2.0", "id": 1},
            {"jsonrpc": "2.0", "id": 9, "result": {}}, {"jsonrpc": "2.0", "method": "unknown/note"},
            request(2, "no/such"), {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": [1]},
            request(4, "tools/call", name="other"), request(5, "ping"),
            request(6, "initialize", protocolVersion="1999-01-01"))
        self.assertEqual([(a["id"], a.get("error", {}).get("code")) for a in answers], [
            (None, -32700), (None, -32700), (None, -32600), (None, -32600), (None, -32700), (1, -32600),
            (2, -32601), (3, -32602), (4, -32602), (5, None), (6, None)])
        self.assertEqual(answers[-1]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(errors, "")

    def test_bad_arguments(self):
        bad = [{}, {"url": 5}, {"url": None}, {"url": "http://e.com/", "part": 0}, {"url": "http://e.com/", "part": "2"},
               {"url": "http://e.com/", "part": True}, {"url": "http://e.com/", "part": 1.5}]
        messages = [call(n, **arguments) for n, arguments in enumerate(bad)]
        answers, _ = exchange(SLOW, *messages, request(90, "tools/call", name="read_page", arguments=[1]),
                              request(91, "tools/call", name="read_page"))
        self.assertEqual(len(answers), len(bad) + 2)
        for answer in answers:
            self.assertTrue(answer["result"]["isError"])
            self.assertIn("Bad arguments", answer["result"]["content"][0]["text"])
