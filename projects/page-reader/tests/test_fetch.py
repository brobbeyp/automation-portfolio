import gzip
import socket
import ssl
import time
import unittest
import zlib
from dataclasses import replace
from unittest import mock

from page_reader.fetch import USER_AGENT, Limits
from tests.support import (
    DATA, FAST, IP, FakeClock, FakeWeb, PretendTls, answer, drip, redirect)

PAGE = answer("<title>T</title><p>Hello there, reader.</p>")
SEARCH = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/ABC"


class WebTest(unittest.TestCase):
    def web(self, pages=None, **options):
        web = FakeWeb(pages, **options)
        self.addCleanup(web.close)
        return web

    def fails(self, web, url, code):
        result = web.reader.read(url)
        self.assertEqual(result.get("code"), code, result)
        self.assertNotIn("text", result)
        self.assertNotIn("Traceback", result["message"])
        return result


class Connections(WebTest):
    def test_success_and_request(self):
        web = self.web({"http://e.com/a": PAGE})
        result = web.reader.read("http://e.com/a#frag")
        self.assertEqual((result["status"], result["title"], result["text"]),
                         (200, "T", "Hello there, reader."))
        raw = web.requests[-1][1]
        self.assertTrue(raw.startswith("GET /a HTTP/1.1\r\n"))
        self.assertIn(f"User-Agent: {USER_AGENT}\r\n", raw)
        for word in ("cookie", "referer", "authorization"):
            self.assertNotIn(word, raw.lower())

    def test_any_private_answer_is_refused(self):
        for ips in (["10.0.0.1"], [IP, "127.0.0.1"], ["::1", IP], [IP, "::ffff:10.0.0.1"]):
            web = self.web({"http://e.com/": PAGE}, names={"e.com": ips})
            self.fails(web, "http://e.com/", "private_address")
            self.assertEqual(web.connected, [])

    def test_private_number_address(self):
        web = self.web()
        for host in ("127.0.0.1", "[::1]", "169.254.169.254", "[::ffff:127.0.0.1]"):
            self.fails(web, f"http://{host}/", "private_address")
        self.assertEqual((web.connected, web.lookups), ([], []))

    def test_one_lookup_per_connection_and_checked_address_is_used(self):
        # A name that turns private on every second look: a repeated look-up would show.
        answers = iter([[IP], ["8.8.4.4"], ["127.0.0.1"]])
        web = self.web({"http://e.com/": PAGE}, names={"e.com": lambda: next(answers)})
        self.assertEqual(web.reader.read("http://e.com/")["status"], 200)
        self.assertEqual(web.lookups, ["e.com"] * 2)  # robots.txt, then the page
        self.assertEqual(web.connected, [(IP, 80), ("8.8.4.4", 80)])

    def test_default_connector_goes_to_the_given_address(self):
        with mock.patch("socket.create_connection") as create:
            from page_reader.fetch import connect
            connect(IP, 443, 3)
        create.assert_called_once_with((IP, 443), 3)

    def test_next_address_is_tried(self):
        web = self.web({"http://e.com/": PAGE}, names={"e.com": ["8.8.8.8", IP]})
        web.refuse = {"8.8.8.8"}
        self.assertEqual(web.reader.read("http://e.com/")["status"], 200)
        web.refuse = {"8.8.8.8", IP}
        self.fails(web, "http://e.com/2", "connection_failed")

    def test_dns_failures(self):
        web = self.web(names={"e.com": socket.gaierror(), "none.com": []})
        self.fails(web, "http://e.com/", "dns_failed")
        self.fails(web, "http://none.com/", "dns_failed")

    def test_slow_dns(self):
        web = self.web(names={"e.com": lambda: time.sleep(2) or [IP]}, limits=replace(FAST, seconds=0.3))
        start = time.monotonic()
        self.fails(web, "http://e.com/", "timeout")
        self.assertLess(time.monotonic() - start, 1.5)

    def test_proxy_settings_are_ignored(self):
        proxy = {k: "http://127.0.0.1:9" for k in ("http_proxy", "HTTP_PROXY", "ALL_PROXY")}
        with mock.patch.dict("os.environ", proxy):
            web = self.web({"http://e.com/": PAGE})
            self.assertEqual(web.reader.read("http://e.com/")["status"], 200)
        self.assertEqual({ip for ip, _ in web.connected}, {IP})

    def test_broken_answers(self):
        for raw in (b"", b"nonsense\r\n\r\n", b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 99\r\n\r\nshort",
                    answer(b"not gzip", Content_Encoding="gzip"),
                    answer(gzip.compress(b"x" * 999)[:-12], Content_Encoding="gzip"),
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nab"):
            self.fails(self.web({"http://e.com/": raw}), "http://e.com/", "connection_failed")


class Tls(WebTest):
    def context(self):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(DATA / "test-only-cert.pem")
        return context

    def test_real_certificate(self):
        web = self.web({"https://secure.test/": PAGE}, secure=["x"], tls=self.context())
        self.assertEqual(web.reader.read("https://secure.test/")["status"], 200)

    def test_wrong_name(self):
        web = self.web({"https://other.test/": PAGE}, secure=["x"], tls=self.context())
        self.fails(web, "https://other.test/", "tls_failed")
        self.assertEqual(web.requests, [])

    def test_untrusted_certificate_with_the_default_settings(self):
        web = self.web({"https://secure.test/": PAGE}, secure=["x"])
        self.fails(web, "https://secure.test/", "tls_failed")

    def test_silence_during_the_handshake(self):
        # This server takes the connection and never says a word of TLS.
        web = self.web(limits=replace(FAST, seconds=1, connect_seconds=0.2), tls=self.context())
        start = time.monotonic()
        self.fails(web, "https://secure.test/", "timeout")
        # It gets the time left for the whole call, no less and no more.
        self.assertTrue(0.8 < time.monotonic() - start < 3)

    def test_name_sent(self):
        tls = PretendTls()
        web = self.web({"https://e.com/": PAGE}, tls=tls)
        web.reader.read("https://e.com/")
        self.assertEqual(set(tls.names), {"e.com"})


class RedirectTests(WebTest):
    def test_followed_and_checked(self):
        web = self.web({"http://a.com/": redirect("https://b.com/x"), "https://b.com/x": PAGE})
        result = web.reader.read("http://a.com/")
        self.assertEqual((result["requested_url"], result["final_url"]), ("http://a.com/", "https://b.com/x"))
        self.assertIn("https://b.com/robots.txt", web.urls())

    def test_private_target(self):
        web = self.web({"http://a.com/": redirect("http://in.com/"), "http://b.com/": redirect("http://127.0.0.1/")},
                       names={"in.com": ["192.168.0.1"]})
        self.fails(web, "http://a.com/", "private_address")
        self.fails(web, "http://b.com/", "private_address")
        self.assertEqual({ip for ip, _ in web.connected}, {IP})

    def test_downgrade_and_bad_targets(self):
        web = self.web({"https://a.com/": redirect("http://a.com/x"), "http://a.com/x": PAGE,
                        "https://b.com/": redirect("file:///c:/x"), "https://c.com/": redirect("https://c.com:22/")})
        for name in "abc":
            self.fails(web, f"https://{name}.com/", "invalid_url")
        self.assertNotIn("http://a.com/x", web.urls())

    def test_loop_and_limit(self):
        pages = {f"http://a.com/{n}": redirect(f"/{n + 1}") for n in range(6)}
        web = self.web({**pages, "http://a.com/6": PAGE, "http://l.com/": redirect("/")})
        self.fails(web, "http://l.com/", "too_many_redirects")
        self.fails(web, "http://a.com/0", "too_many_redirects")  # six
        self.assertEqual(web.reader.read("http://a.com/1")["status"], 200)  # five


class LimitTests(WebTest):
    def test_drip(self):
        def slow_head(sock):
            for byte in b"HTTP/1.1 200 OK\r\n" * 99:
                sock.sendall(bytes([byte]))
                time.sleep(0.05)

        for page in (drip, slow_head):
            web = self.web({"http://e.com/": page}, limits=replace(FAST, seconds=0.5))
            start = time.monotonic()
            self.fails(web, "http://e.com/", "timeout")
            self.assertLess(time.monotonic() - start, 2)

    def test_too_large(self):
        small = replace(FAST, body_bytes=20_000)
        web = self.web({"http://e.com/ok": answer("a " * 9_000), "http://e.com/raw": answer("a " * 11_000),
                        "http://e.com/bomb": answer(gzip.compress(b"a" * 5_000_000), Content_Encoding="gzip"),
                        "http://e.com/bomb2": answer(zlib.compress(b"a" * 21_000), Content_Encoding="deflate")},
                       limits=small)
        self.assertEqual(web.reader.read("http://e.com/ok")["status"], 200)
        for name in ("raw", "bomb", "bomb2"):
            self.fails(web, f"http://e.com/{name}", "too_large")

    def test_bomb_stops_at_the_limit(self):
        from page_reader.fetch import Deadline, _Inflater
        inflater = _Inflater("gzip", 1000, Deadline(5, time.monotonic))
        with self.assertRaises(Exception):
            inflater.feed(gzip.compress(b"a" * 5_000_000))
        self.assertLessEqual(len(inflater.out), 1001)

    def test_compression(self):
        html = b"<p>squeezed words</p>"
        raw = zlib.compressobj(wbits=-15)
        for encoding, body in (("gzip", gzip.compress(html)), ("x-gzip", gzip.compress(html)),
                               ("gzip", gzip.compress(html[:9]) + gzip.compress(html[9:]) + b"\0\0"),
                               ("deflate", zlib.compress(html)), ("deflate", raw.compress(html) + raw.flush()),
                               ("identity", html)):
            web = self.web({"http://e.com/": answer(body, Content_Encoding=encoding)})
            self.assertEqual(web.reader.read("http://e.com/").get("text"), "squeezed words", encoding)
        web = self.web({"http://e.com/": answer(html, Content_Encoding="br")})
        self.fails(web, "http://e.com/", "unsupported_type")


class RobotsTests(WebTest):
    def robots(self, page, **options):
        return self.web({"http://e.com/robots.txt": page, "http://e.com/": PAGE, "http://e.com/no": PAGE}, **options)

    def test_obeyed(self):
        web = self.robots(answer("User-agent: *\nDisallow: /no", kind="text/plain"))
        self.assertEqual(web.reader.read("http://e.com/")["status"], 200)
        self.fails(web, "http://e.com/no", "robots_disallowed")
        self.assertEqual(web.urls().count("http://e.com/robots.txt"), 1)
        self.assertNotIn("http://e.com/no", web.urls())

    def test_status_codes(self):
        for status in (401, 403, 404, 410, 429):
            self.assertEqual(self.robots(answer("", status)).reader.read("http://e.com/")["status"], 200)
        for status in (500, 503):
            self.fails(self.robots(answer("", status)), "http://e.com/", "robots_disallowed")

    def test_unreadable_means_no(self):
        for page in (b"", redirect("/robots.txt"), redirect("http://127.0.0.1/")):
            self.fails(self.robots(page), "http://e.com/", "robots_disallowed")

    def test_redirected_robots(self):
        web = self.robots(redirect("http://f.com/r"))
        web.pages["http://f.com/r"] = answer("User-agent: *\nDisallow: /no")
        self.fails(web, "http://e.com/no", "robots_disallowed")
        self.assertEqual(web.reader.read("http://e.com/")["status"], 200)

    def test_checked_on_every_hop(self):
        web = self.robots(answer("User-agent: *\nDisallow: /no"))
        web.pages["http://a.com/"] = redirect("http://e.com/no")
        self.fails(web, "http://a.com/", "robots_disallowed")

    def test_only_the_first_part_is_used(self):
        text = "User-agent: *\nDisallow: /no\n" + "#" * 500 + "\nDisallow: /\n"
        web = self.robots(answer(text), limits=replace(FAST, robots_bytes=300))
        self.assertEqual(web.reader.read("http://e.com/")["status"], 200)
        self.fails(web, "http://e.com/no", "robots_disallowed")

    def test_cache_expires(self):
        clock = FakeClock()
        web = self.robots(answer("", 404), clock=clock, sleep=clock.sleep)
        for wait, loads in ((0, 1), (3500, 1), (400, 2)):
            clock.now += wait
            web.reader.read("http://e.com/")
            self.assertEqual(web.urls().count("http://e.com/robots.txt"), loads)


class GroundingTests(WebTest):
    no_robots = {"https://vertexaisearch.cloud.google.com/robots.txt": answer("User-agent: *\nDisallow: /")}

    def test_followed_without_robots(self):
        web = self.web({**self.no_robots, SEARCH: redirect("https://e.com/"), "https://e.com/": PAGE})
        self.assertEqual(web.reader.read(SEARCH)["final_url"], "https://e.com/")
        self.assertEqual(web.urls(), [SEARCH, "https://e.com/robots.txt", "https://e.com/"])

    def test_own_content_is_never_returned(self):
        self.fails(self.web({SEARCH: PAGE}), SEARCH, "http_error")
        self.fails(self.web(), SEARCH, "not_found")

    def test_destination_obeys_every_rule(self):
        web = self.web({SEARCH: redirect("https://e.com/no"), "https://e.com/robots.txt": answer("User-agent: *\nDisallow: /no")})
        self.fails(web, SEARCH, "robots_disallowed")
        self.fails(self.web({SEARCH: redirect("http://e.com/")}), SEARCH, "invalid_url")
        self.fails(self.web({SEARCH: redirect("https://10.0.0.1/")}), SEARCH, "private_address")
        web = self.web({SEARCH: PAGE}, names={"vertexaisearch.cloud.google.com": ["127.0.0.1"]})
        self.fails(web, SEARCH, "private_address")

    def test_near_misses_obey_robots(self):
        web = self.web({**self.no_robots, "https://a.com/": redirect(SEARCH)})
        self.fails(web, SEARCH + "/x", "robots_disallowed")
        self.fails(web, SEARCH + "?x=1", "robots_disallowed")
        self.fails(web, "https://a.com/", "robots_disallowed")  # no page can redirect into it


class RateTests(WebTest):
    def test_one_second_between_requests_to_a_host(self):
        clock = FakeClock()
        web = self.web({"http://e.com/": PAGE, "http://f.com/": PAGE}, limits=Limits(), clock=clock, sleep=clock.sleep)
        web.reader.read("http://e.com/")
        self.assertEqual(clock.slept, [1])  # robots.txt, a second, the page
        web.reader.read("http://f.com/")
        self.assertEqual(clock.slept, [1, 1])

    def test_twenty_a_minute(self):
        clock = FakeClock()
        web = self.web(limits=Limits(host_gap=0), clock=clock, sleep=clock.sleep)
        for n in range(20):
            self.fails(web, f"http://e.com/{n}", "not_found")
        self.fails(web, "http://e.com/20", "rate_limited_here")
        self.assertNotIn("http://e.com/20", web.urls())
        clock.now += 45  # now a short wait is enough
        self.fails(web, "http://e.com/21", "not_found")
        self.assertEqual(clock.slept, [15])


class StatusTests(WebTest):
    def test_codes(self):
        for status, code in ((401, "blocked"), (403, "blocked"), (429, "blocked"), (451, "blocked"),
                             (404, "not_found"), (410, "not_found"), (400, "http_error"),
                             (500, "http_error"), (503, "http_error"), (304, "http_error")):
            web = self.web({"http://e.com/x": answer("words", status)})
            result = self.fails(web, "http://e.com/x", code)
            self.assertEqual((result["status"], result["final_url"]), (status, "http://e.com/x"))
            self.assertEqual(web.urls().count("http://e.com/x"), 1)  # never retried
