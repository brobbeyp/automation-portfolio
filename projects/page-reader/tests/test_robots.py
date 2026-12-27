import time
import unittest

from page_reader.robots import parse


class Robots(unittest.TestCase):
    def check(self, rules, allowed=(), refused=()):
        rules = parse(rules)
        for path in allowed:
            self.assertTrue(rules.allows(path), path)
        for path in refused:
            self.assertFalse(rules.allows(path), path)

    def test_empty(self):
        self.check("", ["/"])
        self.check("User-agent: *\nDisallow:", ["/", "/a"])
        self.check("Disallow: /", ["/a"])  # belongs to no group

    def test_prefix_and_case(self):
        self.check("USER-AGENT: *\ndisallow: /a # note\r\nDisallow:/B", ["/", "/A", "/b"],
                   ["/a", "/a/b", "/abc", "/B"])

    def test_longest_match_and_tie(self):
        self.check("User-agent: *\nDisallow: /a\nAllow: /a/b\nDisallow: /a/b/c",
                   ["/a/b", "/a/bx"], ["/a/x", "/a/b/c"])
        self.check("User-agent: *\nDisallow: /p\nAllow: /p", ["/p"])
        self.check("User-agent: *\nAllow: /p\nDisallow: /p", ["/p"])

    def test_wildcard_and_end(self):
        self.check("User-agent: *\nDisallow: /*.php$\nDisallow: /x*y*z\nDisallow: /end$",
                   ["/a.php?x", "/xz", "/xzy", "/end/", "/a.php5"],
                   ["/a.php", "/b/c.php", "/x1y2z3", "/end", "/a.php/b.php"])
        self.check("User-agent: *\nDisallow: /a*a$", ["/a"], ["/aa", "/aba"])
        self.check("User-agent: *\nDisallow: *secret", ["/s"], ["/a/secret"])
        self.check("User-agent: *\nDisallow: /*?", ["/a"], ["/a?b"])

    def test_groups(self):
        text = ("User-agent: *\nDisallow: /\n\nUser-agent: Other\nUser-agent: pagereader/2\n"
                "Disallow: /x\n\nUser-agent: PageReader\nDisallow: /y\n")
        self.check(text, ["/", "/z"], ["/x", "/y"])
        self.check("User-agent: PageReaderBot\nDisallow: /", ["/a"])
        self.check("User-agent: *\nDisallow: /\nUser-agent: PageReader\nDisallow:", ["/a"])
        self.check("User-agent: a\nSitemap: x\nUser-agent: *\nDisallow: /", [], ["/a"])

    def test_percent_encoding(self):
        self.check("User-agent: *\nDisallow: /%7ejoe\nDisallow: /\u00fc\nDisallow: /a%2fb\nDisallow: /q%2A",
                   ["/a/b", "/qx"], ["/~joe", "/%7Ejoe", "/%C3%BC", "/%c3%bc", "/a%2Fb", "/q*"])

    def test_robots_file_itself(self):
        self.check("User-agent: *\nDisallow: /", ["/robots.txt"], ["/robots.txt2"])

    def test_hostile_pattern_is_quick(self):
        start = time.perf_counter()
        self.check("User-agent: *\nDisallow: /" + "*a" * 1000 + "b$", ["/" + "a" * 2000])
        self.assertLess(time.perf_counter() - start, 1)
