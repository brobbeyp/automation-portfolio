import unittest

from page_reader.addresses import (
    PageError, is_grounding_link, is_public_ip, join_redirect, parse_url)


class PublicAddresses(unittest.TestCase):
    def test_public(self):
        for ip in ("93.184.215.14", "8.8.8.8", "172.32.0.1", "100.128.0.1", "2606:4700::1111",
                   "2a00:1450:4001:81b::200e", "::ffff:8.8.8.8", "64:ff9b::8.8.8.8"):
            self.assertTrue(is_public_ip(ip), ip)

    def test_not_public(self):
        for ip in (
            "127.0.0.1", "127.9.9.9", "10.0.0.1", "172.16.0.1", "172.31.255.255", "192.168.1.1",
            "169.254.169.254", "100.64.0.1", "100.127.255.255", "0.0.0.0", "0.1.2.3",
            "224.0.0.1", "239.255.255.255", "240.0.0.1", "255.255.255.255",
            "192.0.2.1", "198.51.100.1", "203.0.113.1", "198.18.0.1", "192.0.0.9", "192.88.99.1",
            "::", "::1", "fe80::1", "fe80::1%4", "fc00::1", "fd12::1", "fec0::1", "ff02::1",
            "ff0e::1", "2001:db8::1", "3fff::1", "100::1", "5f00::1", "4000::1",
            "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254",
            "64:ff9b::10.0.0.1", "64:ff9b:1::8.8.8.8", "::8.8.8.8", "::127.0.0.1",
            "::ffff:0:8.8.8.8", "2002:0808:0808::1", "2002:7f00:1::1",
            "2001:0:4136:e378:8000:63bf:3fff:fdd2", "2606:4700::5efe:10.0.0.1",
            "2606:4700::200:5efe:10.0.0.1", "", "example.com", "127.1",
        ):
            self.assertFalse(is_public_ip(ip), ip)


class ParseUrl(unittest.TestCase):
    def refused(self, url):
        with self.assertRaises(PageError, msg=repr(url)) as caught:
            parse_url(url)
        self.assertEqual(caught.exception.code, "invalid_url")

    def test_refused(self):
        for url in (
            "", None, 5, "example.com", "/x", "ftp://example.com/", "file:///c:/x",
            "javascript:alert(1)", "data:text/html,x", "http://", "http:///x", "http:x",
            "http://example.com:8080/", "http://example.com:0/", "http://example.com:99999/",
            "http://example.com:x/", "http://user@example.com/", "http://u:p@example.com/",
            "http://@example.com/", "http://example.com\\@evil.com/", "http://example.com/a b",
            " http://example.com/", "http://example.com/\n", "http://exa\tmple.com/",
            "http://example.com/\x00", "http://example.com/\x7f", "http://example.com/\u00a0",
            "http://example.com/\ud800", "http://exa%6dple.com/", "http://a..b/", "http://-_*/",
            "http://exam\u200bple.com/", "http://stra\u00dfe.de/", "http://" + "a" * 64 + ".com/",
            "http://[::1", "http://[fe80::1%25eth0]/", "http://[v1.x]/", "http://[127.0.0.1]/",
            "http://x/" + "a" * 2048,
        ):
            self.refused(url)

    def test_shorthand_ipv4_is_refused(self):
        for host in ("127.1", "0x7f.1", "2130706433", "0x7f000001", "0177.0.0.1", "127.0.0.0x1",
                     "1.2.3.4.5", "256.1.1.1", "\uff11\uff12\uff17.1", "127\u30021"):
            self.refused(f"http://{host}/")

    def test_full_width_digits_become_a_plain_number_address(self):
        self.assertEqual(parse_url("http://\uff11\uff12\uff17.0.0.1/").host, "127.0.0.1")

    def test_accepted(self):
        for url, expected in (
            ("HTTP://Example.COM", "http://example.com/"),
            ("http://example.com:80/", "http://example.com/"),
            ("https://example.com:443/a?b=c#frag", "https://example.com/a?b=c"),
            ("http://example.com:443/", "http://example.com:443/"),
            ("https://example.com./", "https://example.com/"),
            ("https://b\u00fccher.example/\u00fc?q=\u65e5", "https://xn--bcher-kva.example/%C3%BC?q=%E6%97%A5"),
            ("http://e.com/a/../b/./c", "http://e.com/b/c"),
            ("http://e.com/a/%2E%2e/b/..", "http://e.com/"),
            ("http://e.com/../../x", "http://e.com/x"),
            ("http://e.com/a//b/%2F?x=%20&y=[1]", "http://e.com/a//b/%2F?x=%20&y=[1]"),
            ("http://[2606:4700:0::1111]/", "http://[2606:4700::1111]/"),
            ("http://e.com?x", "http://e.com/?x"),
            ("http://e.com/" + "a" * 2035, "http://e.com/" + "a" * 2035),
        ):
            self.assertEqual(parse_url(url).url, expected)


class Redirects(unittest.TestCase):
    def test_join(self):
        start = parse_url("https://e.com/a/b?c")
        for to, expected in (("d", "https://e.com/a/d"), ("/d#x", "https://e.com/d"),
                             ("//f.com/", "https://f.com/"), ("/a b", "https://e.com/a%20b"),
                             ("/\u00c3\u00bc", "https://e.com/%C3%BC")):
            self.assertEqual(join_redirect(start, to).url, expected)

    def test_refused(self):
        start = parse_url("https://e.com/")
        for to in ("http://e.com/", "ftp://e.com/", "https://e.com:8443/", "https://u@e.com/",
                   "https://[x/", "https://127.1/"):
            with self.assertRaises(PageError, msg=to) as caught:
                join_redirect(start, to)
            self.assertEqual(caught.exception.code, "invalid_url")
        self.assertEqual(join_redirect(parse_url("http://e.com/"), "https://e.com/").scheme, "https")


class GroundingLink(unittest.TestCase):
    def test_exact_shape_only(self):
        good = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZI-Yq_9=="
        self.assertTrue(is_grounding_link(parse_url(good)))
        for url in (
            "http://vertexaisearch.cloud.google.com/grounding-api-redirect/AB",
            "http://vertexaisearch.cloud.google.com:443/grounding-api-redirect/AB",
            "https://vertexaisearch.cloud.google.com:80/grounding-api-redirect/AB",
            "https://vertexaisearch.cloud.google.com/grounding-api-redirect/",
            "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AB/c",
            "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AB?x=1",
            "https://vertexaisearch.cloud.google.com/grounding-api-redirect/../AB",
            "https://vertexaisearch.cloud.google.com/other/AB",
            "https://cloud.google.com/grounding-api-redirect/AB",
            "https://xvertexaisearch.cloud.google.com/grounding-api-redirect/AB",
            "https://vertexaisearch.cloud.google.com.evil.com/grounding-api-redirect/AB",
            "https://vertexaisearch-cloud.google.com/grounding-api-redirect/AB",
        ):
            self.assertFalse(is_grounding_link(parse_url(url)), url)
