"""Clean text that came from the internet, and search in it."""

import html
import re
import unicodedata

ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x9b[0-?]*[ -/]*[@-~]")
HIDDEN_BLOCK = re.compile(r"<(?:script|style)\b[^<>]*>.*?</(?:script|style)\s*>", re.I | re.S)
HIDDEN_END = re.compile(r"</(?:script|style)\s*>", re.I)
LINE_TAG = re.compile(r"</?(?:p|div|br|li|ul|ol|h[1-6]|tr|table|section)\b[^<>]*>", re.I)
ANY_TAG = re.compile(r"</?[a-zA-Z][^<>]*>|<!--[^<>]*-->")


def strip_controls(value):
    """Remove ANSI escapes, control characters and invisible characters."""
    value = ANSI_ESCAPE.sub("", value).replace("\r\n", "\n")
    value = re.sub(r"[\t\r\xa0]", " ", value)
    # C* covers control, format (such as text-direction tricks) and
    # surrogate characters, which cannot be printed as UTF-8.
    return "".join(c for c in value if c == "\n" or not unicodedata.category(c).startswith("C"))


def clean_block(value):
    """Turn HTML or plain text into plain text, keeping line breaks."""
    if not isinstance(value, str):
        return ""
    # Look only as far as the last closing tag. Otherwise every "<script>"
    # without one makes the search run to the end of the text again.
    end = max((match.end() for match in HIDDEN_END.finditer(value)), default=0)
    value = HIDDEN_BLOCK.sub(" ", value[:end]) + value[end:]
    value = LINE_TAG.sub("\n", value)
    value = ANY_TAG.sub("", value)
    value = strip_controls(html.unescape(value))
    lines = (re.sub(r" {2,}", " ", line).strip() for line in value.split("\n"))
    return "\n".join(line for line in lines if line)


def clean_line(value):
    """Like clean_block, but always one line. Numbers become text."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    return " ".join(clean_block(value).split())


def phrase_pattern(phrase, ignore_case=True):
    """Match a whole word or phrase: "Lead" is not in "Leadership".

    The + and # rule keeps "C" apart from "C++" and "C#".
    """
    words = [re.escape(word) for word in re.split(r"[\s-]+", phrase.strip()) if word]
    middle = r"[\s-]+".join(words)
    return re.compile(rf"(?<!\w){middle}(?![^\W\d]|[+#])", re.I if ignore_case else 0)


def find_phrase(phrase, text):
    return phrase_pattern(phrase).search(text)


def quote(text, start, end, margin=40):
    """The found words with a little of the text around them, on one line."""
    left, right = max(0, start - margin), min(len(text), end + margin)
    # Do not cut a word in half.
    while left > 0 and not text[left - 1].isspace() and start - left < margin + 20:
        left -= 1
    while right < len(text) and not text[right].isspace() and right - end < margin + 20:
        right += 1
    snippet = " ".join(text[left:right].split())
    return f'"{"…" if left else ""}{snippet}{"…" if right < len(text) else ""}"'
