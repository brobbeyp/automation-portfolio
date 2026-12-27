"""Finds hidden text: invisible characters, and elements hidden by their own markup."""

import re
import unicodedata

# Characters that show nothing: controls, zero-width and other format characters,
# bidi controls, variation selectors, blank fillers, tag characters, lone surrogates.
_INVISIBLE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f"
    "\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb"
    "\ufffe\uffff\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff"
    "\ud800-\udfff]"
)
# Scripts whose spelling needs joiners: Arabic, Syriac, Indic, Burmese, Khmer, Mongolian.
_JOINING = re.compile("[\u0620-\u08ff\u0900-\u0dff\u1000-\u109f\u1780-\u17b3\u17b6-\u17ff\u1820-\u18af]")


def _keep(match):
    """Keep a joiner or emoji selector only where it changes how its neighbors look."""
    char, text, at = match[0], match.string, match.start()
    before = text[at - 1] if at else ""
    after = text[at + 1 : at + 2]
    if not before:
        return ""
    if char in "\ufe0e\ufe0f":
        symbol = unicodedata.category(before)[0] == "S" or before in "0123456789#*\u203c\u2049\u3030\u303d"
        return char if symbol else ""
    if char in "\u200c\u200d" and after:
        if _JOINING.match(before) and _JOINING.match(after):
            return char
        if char == "\u200d" and unicodedata.category(after) == "So":
            if before == "\ufe0f" or unicodedata.category(before) in ("So", "Sk"):
                return char
    return ""


def clean(text):
    """Return (text without invisible characters, how many were removed)."""
    text = re.sub("\r\n|[\r\x85\u2028\u2029]", "\n", text).replace("\f", " ")
    cleaned = _INVISIBLE.sub(_keep, text)
    return cleaned, len(text) - len(cleaned)


def one_line(text, limit):
    """Clean text for a single line of limited length."""
    text = " ".join(clean(text[: limit * 10])[0].split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


# Hidden elements

_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?"
_LENGTH = re.compile(rf"({_NUMBER})([a-z%]*)")
_PIXELS = {"": 1, "px": 1, "pt": 1.33, "pc": 16, "em": 16, "rem": 16, "ex": 8, "ch": 8,
           "in": 96, "cm": 38, "mm": 3.8, "%": 5, "vw": 10, "vh": 10, "vmin": 10, "vmax": 10}
MAX_STYLE = 200_000  # characters; nothing honest is longer, and reading it takes time
_FAR_BACK, _FAR_AHEAD = -900, 9000  # pixels; well outside any ordinary layout


def _lengths(value):
    """Every length in a CSS value, roughly in pixels. Percentages count as 5 each."""
    return [float(n) * _PIXELS.get(unit, 1) for n, unit in _LENGTH.findall(value)]


def _first(value, default=1000.0):
    """The length a value starts with; anything computed, such as var(), is unknown."""
    match = _LENGTH.match(value)
    return float(match[1]) * _PIXELS.get(match[2], 1) if match else default


# Comments, strings, addresses and escapes must be told apart in one pass: "/*" inside a
# string is not a comment, and ";" inside one does not end a declaration.
_CSS_PIECE = re.compile(
    r"""/\*.*?(?:\*/|\Z)"""
    r"""|(?P<string>"(?:\\.|[^"\\\n\r\f])*"?|'(?:\\.|[^'\\\n\r\f])*'?)"""
    r"""|(?P<url>(?<![\w-])(?:\\?u|\\0{0,4}[57]5\s?)(?:\\?r|\\0{0,4}[57]2\s?)(?:\\?l|\\0{0,4}[46]c\s?)"""
    r"""\(\s*(?!["'\s])(?:\\.|[^)\\])*\)?)"""
    r"""|\\(?:(?P<hex>[0-9a-f]{1,6})\s?|(?P<char>[^\n\r\f]))""", re.S | re.I)
_CALC = re.compile(rf"(?<![\w-])(?:-webkit-)?(?:calc)?\(\s*({_NUMBER}[a-z%]*)\s*\)")


def _css_piece(match):
    if match["string"]:
        return '""'
    if match["url"]:
        return "url()"
    if match["hex"]:
        code = int(match["hex"], 16)
        char = chr(code) if 0 < code < 0x110000 else "\ufffd"
    else:
        char = match["char"] or " "  # a comment
    return "\ufffd" if char in ";:!(){}\"'/\\" else char  # an escaped sign is only a letter


def _declarations(style):
    for declaration in re.split("[;{}]", _CSS_PIECE.sub(_css_piece, style).lower()):
        name, colon, value = declaration.partition(":")
        if colon:
            value = " ".join(value.partition("!")[0].split())
            for _ in range(5):  # calc(0px) is 0px
                value = _CALC.sub(r"\1", value)
            yield name.strip(), value


def style_hides(style):
    """True if an inline style makes an element invisible.

    If a property is given twice, one hiding value is enough: guessing which one
    a browser would honor could reveal hidden text.
    """
    if len(style) > MAX_STYLE:
        return True
    sizes, clipped = [], False
    declarations = list(_declarations(style))
    for name, value in declarations:
        if name == "display" and value == "none":
            return True
        if name == "visibility" and value in ("hidden", "collapse"):
            return True
        if name == "content-visibility" and value == "hidden":
            return True
        if name == "opacity" and _first(value) <= 0.01:
            return True
        if name in ("filter", "-webkit-filter"):
            if any(_first(inside) <= 0.01 for inside in re.findall(r"opacity\(([^()]*)", value)):
                return True
        if name in ("font-size", "font") and _font_size(value) <= 1:
            return True
        if name == "font-size" and _first(value) <= 1:  # older pages may leave out "px"
            return True
        if name in ("color", "-webkit-text-fill-color") and _CLEAR.fullmatch(value):
            # Colored lettering is made by showing the background through clear text.
            if not any("background" in n and re.search(r"gradient|url", v) for n, v in declarations):
                return True
        if _SIZE.fullmatch(name):
            side = "width" if name.endswith(("width", "inline-size")) else "height"
            sizes.append((side, _first(value)))
        if name in ("overflow", "overflow-x", "overflow-y") and re.search(r"hidden|clip", value):
            clipped = True
        if name == "clip" and _clip_hides(value):
            return True
        if name == "clip-path" and _clip_path_hides(value):
            return True
        if name in ("left", "right", "top", "bottom", "text-indent", "translate") or name.startswith("inset"):
            if any(n <= _FAR_BACK or n >= _FAR_AHEAD for n in _lengths(value)):
                return True
        if _MARGIN.fullmatch(name):
            sides = [_first(side) for side in value.split()] or [0]
            left = sides[3] if len(sides) == 4 else sides[1 % len(sides)]
            if min(sides[0], left) <= _FAR_BACK:
                return True
        if name == "scale" and _first(value) == 0:
            return True
        if name == "transform" and _transform_hides(value):
            return True
    tiny = {side for side, size in sizes if size <= 1}
    return clipped and (any(size <= 0 for _, size in sizes) or len(tiny) == 2)


_SIZE = re.compile("(max-)?(width|height|inline-size|block-size)")
_MARGIN = re.compile("margin(-left|-top|-inline|-block)?(-start)?")  # others only move what follows
_CLEAR = re.compile(r"transparent|#[0-9a-f]{3}0|#[0-9a-f]{6}00|"
                    r"(rgb|hsl)a?\(([^,/()]*,[^,/()]*,[^,/()]*,|[^,/()]*/) ?0*(\.0*)?%? ?\)")


def _font_size(value):
    """The size in a font or font-size value, in pixels: its first length or 0."""
    for word in re.split("[ /]", value):
        size = _LENGTH.fullmatch(word)
        if size and size[2] in _PIXELS and (size[2] or float(size[1]) == 0):
            return float(size[1]) * _PIXELS[size[2]]
    return 1000


def _clip_hides(value):
    sides = _lengths(value) if value.startswith("rect") and "auto" not in value else []
    return len(sides) == 4 and (sides[2] <= sides[0] or sides[1] <= sides[3])


def _clip_path_hides(value):
    shape, _, inside = value.partition("(")
    numbers = [float(n) for n, _ in _LENGTH.findall(inside.partition("round")[0])]
    if not numbers:
        return False
    if shape == "inset" and "%" in inside:
        top = numbers[0]
        right = numbers[1] if len(numbers) > 1 else top
        bottom = numbers[2] if len(numbers) > 2 else top
        left = numbers[3] if len(numbers) > 3 else right
        return top + bottom >= 100 or left + right >= 100
    if shape in ("circle", "ellipse"):
        return numbers[0] == 0
    if shape == "polygon":
        return len(set(numbers[::2])) == 1 or len(set(numbers[1::2])) == 1
    return False


def _transform_hides(value):
    for name, inside in re.findall(r"(?<![a-z0-9])([a-z0-9]{1,20})\(([^()]*)\)", value):
        numbers = _lengths(inside)
        if name.startswith("translate") and any(n <= _FAR_BACK or n >= _FAR_AHEAD for n in numbers):
            return True
        if name.startswith("scale") and 0 in numbers:
            return True
        if name == "matrix" and len(numbers) == 6:
            if numbers[0] * numbers[3] == numbers[1] * numbers[2]:  # squeezed to nothing
                return True
            if any(n <= _FAR_BACK or n >= _FAR_AHEAD for n in numbers[4:]):
                return True
    return False


def is_hidden(tag, attrs):
    """True if an element's own attributes hide it from a person."""
    # hidden="until-found" is collapsed content that people can search for and open.
    if "hidden" in attrs and attrs["hidden"].strip().lower() != "until-found":
        return True
    if (tag == "dialog" or "popover" in attrs) and not (tag == "dialog" and "open" in attrs):
        return True  # a window that is closed until someone opens it
    if attrs.get("aria-hidden", "").strip().lower() == "true":
        return True
    if tag == "input" and attrs.get("type", "").strip().lower() == "hidden":
        return True
    return "style" in attrs and style_hides(attrs["style"])
