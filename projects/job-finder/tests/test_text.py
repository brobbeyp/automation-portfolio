import time
import unittest

from job_finder.text import clean_block, clean_line, find_phrase


class Clean(unittest.TestCase):
    def test_html_and_entities(self):
        self.assertEqual(clean_block("<p>A &amp; B</p><ul><li>one</li><li>two</li></ul>"),
                         "A & B\none\ntwo")
        self.assertEqual(clean_block("a<script>evil()</script>b<!-- c -->"), "a b")
        self.assertEqual(clean_block("less than 5 < 6"), "less than 5 < 6")

    def test_unclosed_scripts_are_quick(self):
        start = time.perf_counter()
        self.assertEqual(clean_block("a" + "<script>" * 25000), "a")
        self.assertLess(time.perf_counter() - start, 3)

    def test_terminal_escapes_and_invisible_characters(self):
        self.assertEqual(clean_line("\x1b[31mRed\x1b[0m\x07 \x1b]0;title\x07job\u202e\ud800"), "Red job")
        self.assertEqual(clean_line("a&#27;[2Jb&#x9b;"), "a[2Jb›")
        self.assertEqual(clean_line("two\r\nlines"), "two lines")

    def test_wrong_types(self):
        self.assertEqual((clean_line(None), clean_line(12), clean_block([])), ("", "12", ""))


class Phrases(unittest.TestCase):
    def test_whole_words(self):
        for phrase, text, expected in (
            ("lead", "Leadership Developer", False), ("lead", "Lead Developer", True),
            ("sr", "Sr. Developer", True), ("Java", "JavaScript", False),
            ("C", "C++ and C#", False), ("C++", "C++ Developer", True), ("C#", "(C#)", True),
            ("on-call", "On call", True), (".NET", "a .NET shop", True),
        ):
            with self.subTest(phrase=phrase, text=text):
                self.assertEqual(bool(find_phrase(phrase, text)), expected)


if __name__ == "__main__":
    unittest.main()
