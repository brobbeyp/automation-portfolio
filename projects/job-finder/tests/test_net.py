import io
import threading
import unittest
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from unittest import mock

from helpers import OfflineTest, http_error
from job_finder import net

URL = "https://api.lever.co/v0/postings/x"
REAL_OPEN = net._open  # OfflineTest replaces it


class Fetch(OfflineTest):
    def fail(self, *answers):
        """Give these answers one after the other."""
        left = list(answers)
        self.answers[URL] = lambda request: left.pop(0)

    def test_404_and_network_failure_are_different(self):
        with self.assertRaises(net.FetchError) as caught:
            net.fetch_json(URL)
        self.assertEqual(caught.exception.status, 404)
        self.fail(ConnectionRefusedError("refused"))
        with self.assertRaises(net.FetchError) as caught:
            net.fetch_json(URL)
        self.assertIsNone(caught.exception.status)
        self.assertIn("network error", str(caught.exception))

    def test_one_retry(self):
        for first in (http_error(503), http_error(429), TimeoutError()):
            self.fail(first, {"ok": 1})
            self.assertEqual(net.fetch_json(URL), {"ok": 1})
        self.fail(http_error(503), http_error(503), {"ok": 1})
        with self.assertRaises(net.FetchError):
            net.fetch_json(URL)

    def test_retry_after(self):
        self.fail(http_error(429, "7"), {})
        net.fetch_json(URL)
        self.assertEqual(self.sleeps, [7])
        self.fail(http_error(429, "3600"), {})
        with self.assertRaises(net.FetchError):
            net.fetch_json(URL)
        self.assertEqual(self.sleeps, [7])

    def test_bad_json_and_size_cap(self):
        self.fail(b"<html>")
        with self.assertRaisesRegex(net.FetchError, "JSON"):
            net.fetch_json(URL)
        self.fail(b"x" * (net.MAX_BYTES + 1))
        with self.assertRaisesRegex(net.FetchError, "50 MB"):
            net.fetch_json(URL)

    def test_user_agent(self):
        self.fail({})
        net.fetch_json(URL)
        self.assertEqual(self.requests[0].get_header("User-agent"), "job-finder/0.1")

    def test_only_known_hosts(self):
        for url in ("http://api.lever.co/x", "https://evil.com/", "https://api.lever.co@evil.com/",
                    "https://api.lever.co:444/", "https://myworkdayjobs.com/",
                    "https://x.myworkdayjobs.com.evil.com/", "https://evil.com/.myworkdayjobs.com",
                    "file:///c:/x", "https://[bad"):
            with self.subTest(url), self.assertRaises(net.FetchError):
                net.fetch_json(url)
        self.assertEqual(self.requests, [])

    def test_redirects_stay_on_the_host(self):
        redirect = net.SameHostRedirects().redirect_request
        request = urllib.request.Request(URL)
        for target in ("https://evil.com/", "http://api.lever.co/x", "https://api.ashbyhq.com/"):
            with self.subTest(target), self.assertRaises(net.FetchError):
                redirect(request, None, 302, "", {}, target)
        self.assertIsNotNone(redirect(request, None, 302, "", {}, "https://api.lever.co/y"))

    def test_the_redirect_rule_is_in_use(self):
        headers = Message()
        headers["Location"] = "https://evil.com/"
        request = urllib.request.Request(URL)
        request.timeout = 1
        with self.assertRaisesRegex(net.FetchError, "redirected to another site"):
            net._opener.error("http", request, io.BytesIO(), 302, "Found", headers)

    def test_timeout_and_size_limit_are_used(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        with mock.patch.object(net, "_opener") as opener:
            opener.open.return_value = response
            REAL_OPEN("request")
        opener.open.assert_called_once_with("request", timeout=20)
        response.read.assert_called_once_with(50 * 1024 * 1024 + 1)

    def test_two_requests_at_once_per_host(self):
        busy, most, lock = 0, 0, threading.Lock()

        def answer(request):
            nonlocal busy, most
            with lock:
                busy += 1
                most = max(most, busy)
            threading.Event().wait(0.03)
            with lock:
                busy -= 1
            return {}
        self.answers[URL] = answer
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(net.fetch_json, [URL] * 8))
        self.assertEqual(most, 2)


if __name__ == "__main__":
    unittest.main()
