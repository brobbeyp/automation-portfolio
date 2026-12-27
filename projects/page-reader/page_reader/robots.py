"""A small robots.txt reader that follows RFC 9309, including * and $."""

import re
from urllib.parse import quote

AGENT = "pagereader"
_UNRESERVED = re.compile(r"[A-Za-z0-9._~-]")


def _normal(text):
    """Give equal addresses equal spelling before they are compared."""
    text = quote(text, safe="%/:=&?~#+!$,;'@()*[]{}|^`\"<>\\")

    def fix(match):
        char = chr(int(match[1], 16))
        return char if _UNRESERVED.fullmatch(char) else match[0].upper()

    return re.sub(r"%([0-9A-Fa-f]{2})", fix, text)


class Rules:
    """The rules from one robots.txt that apply to this reader."""

    def __init__(self, rules=()):
        self.rules = list(rules)  # (allow, pattern)

    def allows(self, path):
        if path == "/robots.txt":
            return True
        path = _normal(path).replace("*", "%2A").replace("$", "%24")
        best_length, best_allow = -1, True
        for allow, pattern in self.rules:
            length = len(pattern)
            if length < best_length or not _matches(pattern, path):
                continue
            # The longest matching pattern wins; on a tie, allowing wins.
            best_allow = allow or (best_allow and length == best_length)
            best_length = length
        return best_allow


ALLOW_ALL = Rules()
DISALLOW_ALL = Rules([(False, "/")])


def _matches(pattern, path):
    anchored = pattern.endswith("$")
    pieces = (pattern[:-1] if anchored else pattern).replace("$", "%24").split("*")
    if not path.startswith(pieces[0]):
        return False
    position = len(pieces[0])
    if len(pieces) == 1:
        return not anchored or position == len(path)
    last = pieces.pop() if anchored else ""
    for piece in pieces[1:]:
        found = path.find(piece, position)
        if found < 0:
            return False
        position = found + len(piece)
    return len(path) - len(last) >= position and path.endswith(last)


def parse(text):
    """Return the Rules for PageReader, else those for *, else none."""
    ours, everyone = None, []
    agents, in_rules = [], False
    for line in re.split(r"\r\n|\r|\n", text.removeprefix("\ufeff")):
        key, colon, value = line.split("#", 1)[0].partition(":")
        key, value = key.strip().lower(), value.strip()
        if not colon:
            continue
        if key == "user-agent":
            if in_rules:
                agents, in_rules = [], False
            if re.match(r"\*(\s|$)", value):
                agents.append("*")
            else:
                name = re.match(r"[A-Za-z_-]*", value)[0].lower()
                agents.append(name)
                if name == AGENT and ours is None:
                    ours = []  # a group for us counts even if it has no rules
        elif key in ("allow", "disallow"):
            in_rules = True
            if not value:
                continue
            rule = (key == "allow", _normal(value))
            if AGENT in agents:
                ours.append(rule)
            if "*" in agents:
                everyone.append(rule)
    return Rules(everyone if ours is None else ours)
