"""Turns HTML into Markdown and leaves out what a person would not see.

This has its own small tokenizer instead of html.parser. Hidden text is only safe to
drop if comments, scripts and unclosed or misnested elements end exactly where a
browser ends them, and html.parser differs there (and is very slow on some hostile
pages). The rules below follow the HTML standard's parsing chapter.
"""

import email.utils
import html
import html.entities
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urljoin, urlsplit

from page_reader.addresses import PageError
from page_reader.clean import clean, is_hidden, one_line

MAX_OUTPUT = 5_000_000  # characters; a small page with a long base address could grow
MAX_LINK = 2048
MAX_NESTING = 10  # list and quote levels that are shown by indenting
MAIN_CHARS = 500  # enough text in main/article to drop the menus around it


def _words(text):
    return frozenset(text.split())


VOID = _words("area base basefont bgsound br col embed frame hr img input keygen link meta "
              "param source track wbr")
# Elements whose content is plain characters up to their end tag.
RAW = _words("script style noscript iframe noembed noframes xmp textarea title")
# Never shown as page text. The first group is ordinary page machinery and not counted.
MACHINERY = _words("script style iframe object embed svg canvas audio video applet noembed "
                   "noframes datalist rp math:annotation math:annotation-xml")
DROPPED = MACHINERY | _words("template noscript progress meter math:mphantom")
FORMATTING = _words("a b big code em font i nobr s small strike strong tt u")
HEADINGS = _words("h1 h2 h3 h4 h5 h6")
# Elements inside svg and math are kept under names such as "math:mi", so that they are
# never mistaken for HTML elements. Inside these ones, HTML's rules apply again.
HTML_INSIDE = _words("svg:foreignobject svg:desc svg:title math:mi math:mo math:mn math:ms "
                     "math:mtext")
# What to write before each part of a formula, so that 10 to the 6th is not read as 106.
MATH_MARKS = {"math:msup": " ^", "math:msub": " _", "math:msubsup": " _^", "math:mfrac": " /",
              "math:semantics": "", "math:maction": ""}
TABLE_PARTS = _words("table caption colgroup tbody thead tfoot tr td th")
CELL_LIKE = _words("td th caption template object marquee applet")
SCOPE = CELL_LIKE | HTML_INSIDE | {"math:annotation-xml", "select", "table"}
SPECIAL = SCOPE | HEADINGS | _words(
    "address article aside blockquote button center colgroup dd details dir div dl dt "
    "fieldset figcaption figure footer form header hgroup iframe li listing main menu "
    "nav noembed noframes noscript ol p plaintext pre script search section style summary "
    "tbody textarea tfoot thead tr ul xmp")
ITEM_STOP = SPECIAL - {"address", "div", "p"}
IMPLIED_END = _words("dd dt li option optgroup p rb rp rt rtc")
CLOSES_P = HEADINGS | _words(
    "address article aside blockquote center dd details dialog dir div dl dt fieldset figcaption "
    "figure footer form header hgroup hr li listing main menu nav ol p plaintext pre search "
    "section summary table ul xmp")
BLOCKS = CLOSES_P | _words("legend option optgroup caption tr")
HTML_NAMES = VOID | RAW | DROPPED | FORMATTING | TABLE_PARTS | SPECIAL | IMPLIED_END | BLOCKS | _words(
    "html head body frameset span label abbr cite sub sup time ins del mark ruby math picture")
# Start tags that end an open svg or math element.
BREAKOUT = HEADINGS | _words(
    "b big blockquote body br center code dd div dl dt em embed head hr i img li listing menu meta "
    "nobr ol p pre ruby s small span strong strike sub sup table tt u ul var")

# Pages without a modern doctype follow older rules. If unsure, this says they do.
_DOCTYPE = re.compile(r"\s*(?:<\?xml[^>]*>\s*)?<!doctype\s+html\s*"
                      r"(?:>|public\s+[\"']-//w3c//dtd (?:xhtml 1\.|html 4\.01//))", re.I)
_SVG_CAPITALS = re.compile("fe[a-z]|foreignobject|(clip|text)path|(linear|radial)gradient|"
                           "altglyph|glyphref|animate[cmt]")
_TAG_NAME = re.compile(r"[A-Za-z][^\t\n\f />]*")
_ATTR_GAP = re.compile(r"[\t\n\f /]*")
_ATTR_NAME = re.compile(r"[^\t\n\f />][^\t\n\f />=]*")
_ATTR_EQUALS = re.compile(r"[\t\n\f ]*+=[\t\n\f ]*")
_ATTR_PLAIN = re.compile(r"[^\t\n\f >]*")
_COMMENT_END = re.compile(r"--!?>")
_SCRIPT_PARTS = re.compile(r"<!--(?:-*>)?|-->|<(/?)script(?=[\t\n\f />])", re.I)
_ENTITY = re.compile(r"&(?:#[0-9]{1,20};?|#[xX][0-9a-fA-F]{1,20};?|[A-Za-z][A-Za-z0-9]{1,31};?)")
_SPACE = re.compile(r"[ \t\n\xa0]+")


def _lower(text):
    return text.lower() if text.isascii() else text  # only ASCII letters count in tag names


def _unescape(text):
    return _ENTITY.sub(lambda m: html.unescape(m[0]), text) if "&" in text else text


def _unescape_attr(text):
    def fix(match):
        # In "?a=1&copy=2" the "&copy" is not the copyright sign.
        after = match.string[match.end() : match.end() + 1]
        if match[0][1] != "#" and match[0][-1] != ";" and (after == "=" or after.isalnum()):
            return match[0]
        if match[0][1] != "#" and match[0].rstrip(";")[1:] + ";" not in html.entities.html5:
            return match[0]
        return html.unescape(match[0])

    return _ENTITY.sub(fix, text) if "&" in text else text


@dataclass(eq=False, slots=True)
class Open:
    """An element that has started and not yet ended."""

    tag: str
    html: bool = True  # HTML's rules apply to its content
    hides: bool = False
    machinery: bool = False
    kind: str = ""  # how it is shown, if it is
    main: bool = False
    chrome: bool = False
    href: str = ""
    start: int = 0  # where its text starts in the current line
    marker: str = ""
    count: int = 0


@dataclass(eq=False, slots=True)
class Table:
    rows: list = field(default_factory=list)
    row: list = field(default_factory=list)
    in_cell: bool = False
    bare: bool = False  # nothing at all has been found in the current cell
    headed: bool = False  # it has <th> cells
    merged: bool = False  # it has cells that span others, so columns are not certain
    blanks: int = 0
    layout: bool = False  # used for page layout, so shown as ordinary text


class Extractor:
    """Call run() once, then read the results."""

    def __init__(self, url, check, xhtml=False):
        self.base, self.check, self.xhtml = url, check, xhtml
        self.title = None
        self.dates = {}  # where it was found -> value
        self.removed = 0  # hidden elements, comments and invisible characters
        self.hidden_chars = 0  # length of the hidden text that was removed
        self.invisible_chars = 0
        self.scripts = 0
        self.text_chars = 0
        self.app_root = None  # the element that scripts usually fill
        self.app_empty = False
        self.empty_cells = 0  # in the body of tables that have headings
        self.tabs, self.panels = set(), set()  # ids that tabs open; ids of hidden elements
        self.closed_tab = False

        self.stack = []
        self.open = Counter()
        self.hiding = 0  # open elements that hide their content
        self.machinery = 0
        self.begun = False  # the page's body has started
        self.page_hidden = False
        self.form = None
        self.old_rules = False
        self.base_seen = False

        self.line = []  # pieces of the current paragraph
        self.size = self.emitted = 0  # characters taken in and written out
        self.wraps = []  # the open link and the open code span
        self.context = []  # open list items and quotes
        self.lists = []
        self.tables = []
        self.pre = 0
        self.heading = ""
        self.main = self.chrome = self.main_chars = 0
        self.blocks = []  # (starts an item, is in a list, is a menu or footer, text)

    # Tokenizer

    def run(self, source):
        source = source.replace("\r\n", "\n").replace("\r", "\n")
        self.old_rules = not self.xhtml and not _DOCTYPE.match(source)
        position = 0
        while position < len(source):
            self.check()
            tag = source.find("<", position)
            if tag < 0:
                tag = len(source)
            if tag > position:
                text = _unescape(source[position:tag])
                self.begun = self.begun or not text.isspace()
                self.text(text)
            position = self._markup(source, tag) if tag < len(source) else tag
        while self.stack:
            self._closed(self.stack.pop())
        self.flush()
        if self.page_hidden:  # also what came before the page said so
            self.hidden_chars += self.text_chars
            self.text_chars = 0
            self.blocks.clear()
        self.closed_tab = self.closed_tab or not self.tabs.isdisjoint(self.panels)
        return self

    def _markup(self, source, at):
        """Handle what starts with '<' at this place; return where to go on."""
        after = source[at + 1 : at + 2]
        if after == "!":
            return self._declaration(source, at)
        if after == "?":
            return self._until(source, ">", at)
        closing = after == "/"
        name = _TAG_NAME.match(source, at + 1 + closing)
        if not name:
            if closing and at + 2 < len(source):
                return self._until(source, ">", at)
            self.text("<")
            return at + 1
        attrs, slash, position = self._attributes(source, name.end())
        if position is None:  # the page ends inside the tag
            return len(source)
        tag = _lower(name[0])
        if closing:
            self.end_tag(tag)
            return position
        if tag in RAW and not self._in_foreign() and not (self.xhtml and slash):
            return self._raw(source, position, tag, attrs)
        self.start_tag(tag, attrs, slash)
        if tag == "plaintext":
            self.text(source[position:])
            return len(source)
        return position

    @staticmethod
    def _until(source, mark, at):
        end = source.find(mark, at)
        return len(source) if end < 0 else end + len(mark)

    def _declaration(self, source, at):
        if source.startswith("<!--", at):
            short = re.compile(r"-?>").match(source, at + 4)
            if short:
                return short.end()
            end = _COMMENT_END.search(source, at + 4)
            self._hidden_text(source[at + 4 : end.start() if end else len(source)])
            self.removed += 1
            return end.end() if end else len(source)
        if source.startswith("<![CDATA[", at) and (
                self.xhtml or self.stack and ":" in self.stack[-1].tag):
            end = source.find("]]>", at)
            self.text(source[at + 9 : end if end >= 0 else len(source)])
            return len(source) if end < 0 else end + 3
        return self._until(source, ">", at)

    def _attributes(self, source, position):
        """Return (attributes, whether it ends in '/>', position after the tag)."""
        attrs = {}
        while True:
            self.check()
            position = _ATTR_GAP.match(source, position).end()
            name = _ATTR_NAME.match(source, position)
            if not name:
                if position >= len(source):
                    return attrs, False, None
                return attrs, source[position - 1] == "/", position + 1
            position, value = name.end(), ""
            equals = _ATTR_EQUALS.match(source, position)
            if equals:
                position = equals.end()
                quote = source[position : position + 1]
                if quote in ('"', "'"):
                    end = source.find(quote, position + 1)
                    if end < 0:
                        return attrs, False, None
                    value, position = source[position + 1 : end], end + 1
                else:
                    plain = _ATTR_PLAIN.match(source, position)
                    value, position = plain[0], plain.end()
                    if source[position : position + 1] == ">" and value.endswith("/"):
                        attrs.setdefault(_lower(name[0]), _unescape_attr(value))
                        return attrs, False, position + 1
            attrs.setdefault(_lower(name[0]), _unescape_attr(value))

    def _raw(self, source, start, tag, attrs):
        """Handle an element whose content is not markup."""
        if tag == "script":
            end = self._script_end(source, start)
        else:
            found = re.compile(rf"</{tag}(?=[\t\n\f />])", re.I).search(source, start)
            end = found.start() if found else len(source)
        content = source[start:end]
        if tag == "title":
            if self.title is None and not self.hiding:
                self.title = one_line(_unescape(content), 300)
        else:
            if tag == "script":
                self._script(content, attrs)
            self.start_tag(tag, attrs, False)
            if tag == "noscript":
                content = re.sub(r"<[^<>]*>", " ", content)
            self.text(_unescape(content) if tag == "textarea" else content)
            self.end_tag(tag)
        if end == len(source):
            return end
        position = self._attributes(source, end + 2 + len(tag))[2]
        return len(source) if position is None else position

    @staticmethod
    def _script_end(source, start):
        """Scripts may contain '<!-- <script> </script> -->' without ending there."""
        state = "plain"
        for part in _SCRIPT_PARTS.finditer(source, start):
            text = part[0]
            if text.startswith("<!--"):
                if state == "plain" and not text.endswith(">"):
                    state = "comment"
                elif text.endswith(">"):
                    state = "plain"
            elif text == "-->":
                state = "plain"
            elif part[1]:
                if state != "nested":
                    return part.start()
                state = "comment"
            elif state == "comment":
                state = "nested"
        return len(source)

    # Structure: which elements are open

    def _in_foreign(self):
        """Directly inside svg or math, where HTML's own rules do not apply."""
        return bool(self.stack) and not self.stack[-1].html

    def _find(self, wanted, stop):
        """Index of the innermost open element in wanted, not looking past stop."""
        self.check()
        if not any(self.open[tag] for tag in wanted):
            return None
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag in wanted:
                return index
            if self.stack[index].tag in stop:
                return None
        return None

    def _pop_to(self, index, target=None):
        """Close everything from index on."""
        kept = []
        while len(self.stack) > index:
            element = self.stack.pop()
            if self.hiding and element.tag in FORMATTING and element is not target:
                # Browsers reopen an unclosed <b>, <a> and so on after the element
                # around it ends, with its attributes, so it goes on hiding. Those that
                # do not hide are kept too, so that a later </b> ends the right one.
                kept.append(element)
                continue
            self._closed(element)
            if element.tag in CELL_LIKE:
                for inner in kept:
                    self._closed(inner)
                kept.clear()
        self.stack.extend(reversed(kept))

    def _close(self, wanted, stop):
        index = self._find(wanted, stop)
        if index is not None:
            self._pop_to(index, self.stack[index])

    def _pop_while(self, tags):
        while self.stack and self.stack[-1].tag in tags:
            self._pop_to(len(self.stack) - 1)

    def _implied_ends(self, tag):
        """Close what this start tag ends, such as a <p> before the next <p>."""
        if tag in TABLE_PARTS and tag != "table":
            around = {"td": "tr tbody thead tfoot table", "th": "tr tbody thead tfoot table",
                      "tr": "tbody thead tfoot table"}.get(tag, "table")
            index = self._find(around.split(), {"template"})
            if index is not None:
                self._pop_to(index + 1)
            return
        if tag == "li":
            self._close({"li"}, ITEM_STOP)
        elif tag in ("dd", "dt"):
            self._close({"dd", "dt"}, ITEM_STOP)
        elif tag in ("option", "optgroup"):
            if not self.open["select"]:
                self._pop_while({"option"})
            else:
                self._pop_while(IMPLIED_END - {"optgroup"} if tag == "option" else IMPLIED_END)
        elif tag in ("rb", "rt", "rtc", "rp"):
            if self._find({"ruby"}, SCOPE) is not None:
                self._pop_while(IMPLIED_END - {"rtc"} if tag in ("rt", "rp") else IMPLIED_END)
        elif tag == "button":
            self._close({"button"}, SCOPE)
        elif tag in ("a", "nobr") and self._find({tag}, CELL_LIKE) is not None:
            self.end_tag(tag)
        elif tag == "table":
            index = self._find({"table"}, CELL_LIKE)
            if index is not None:
                self._pop_to(index)
        if tag in CLOSES_P and not (tag == "table" and self.old_rules):
            self._close({"p"}, SCOPE | {"button"})
        if tag in HEADINGS and self.stack and self.stack[-1].tag in HEADINGS:
            self._pop_to(len(self.stack) - 1)

    def start_tag(self, tag, attrs, slash):
        if self.tables:
            self.tables[-1].bare = False
        foreign = self._in_foreign()
        if foreign and not self.xhtml and (tag in BREAKOUT or (
                tag == "font" and not attrs.keys().isdisjoint(("color", "face", "size")))):
            while self._in_foreign():
                self._pop_to(len(self.stack) - 1)
            foreign = False
        if tag in ("html", "head", "body", "frameset") and not foreign:
            # Browsers have one html and one body, and add these attributes to it. A
            # frameset takes the place of the body, or is ignored if that has started.
            hides = tag != "head" and is_hidden(tag, attrs)
            if tag == "frameset":
                hides = not self.begun
            self.begun = self.begun or tag == "body"
            if hides and not self.open["template"]:
                self.page_hidden = True
                self.removed += 1
                self.hiding += 1  # for good
            return
        if not foreign and not self.xhtml:
            tag = "img" if tag == "image" else tag
            if tag == "form" and self.form and not self.open["template"]:
                return  # browsers ignore a form inside a form
            if tag in ("select", "input") and self._find({"select"}, SCOPE) is not None:
                self._close({"select"}, SCOPE)
                if tag == "select":
                    return  # browsers treat this one as </select>
            self._implied_ends(tag)
            if tag in TABLE_PARTS and tag != "table" and not self.open["table"]:
                return  # browsers ignore these outside a table
        name, html_inside = tag, True
        if foreign or tag in ("svg", "math"):
            name = (self.stack[-1].tag.partition(":")[0] if foreign else tag) + ":" + tag
            if foreign and self.stack[-1].tag == "math:annotation-xml" and tag == "svg":
                name = "svg:svg"
            html_inside = name in HTML_INSIDE or (
                tag == "annotation-xml" and attrs.get("encoding", "").lower()
                in ("text/html", "application/xhtml+xml"))
        machinery = tag in MACHINERY or name in MACHINERY
        hidden = tag in DROPPED or name in DROPPED or is_hidden(tag, attrs)
        if foreign and self.stack[-1].tag in MATH_MARKS:
            around = self.stack[-1]
            mark = MATH_MARKS[around.tag][around.count : around.count + 1]
            around.count += 1
            if not mark:  # only the first element is shown
                hidden = hidden or around.count > 1
            elif mark != " " and not self.hiding:
                self._add(mark)
        if hidden and not self.hiding and not machinery:
            self.removed += 1
        if hidden or self.hiding:
            self.closed_tab |= attrs.get("role", "").strip().lower() == "tabpanel"
            self.panels.add(attrs.get("id"))
        if tag in VOID and not foreign:
            if not hidden and not self.hiding:
                self._void(tag, attrs)
            return
        if slash and (foreign or name != tag or self.xhtml):
            return
        element = Open(name, html_inside, hidden, machinery)
        self.stack.append(element)
        self.open[name] += 1
        self.hiding += hidden
        self.machinery += machinery
        if name == "form" and not self.open["template"]:
            self.form = element
        if not self.hiding:
            self._show(element, attrs)

    def end_tag(self, tag):
        if self.stack and ":" in self.stack[-1].tag:
            if tag in ("br", "p"):
                while self._in_foreign():
                    self._pop_to(len(self.stack) - 1)
            elif self.open["svg:" + tag] or self.open["math:" + tag]:
                for index in range(len(self.stack) - 1, -1, -1):
                    space, _, name = self.stack[index].tag.rpartition(":")
                    if not space:
                        break
                    if name == tag:
                        self._pop_to(index)
                        return
            if _SVG_CAPITALS.match(tag):
                return  # some browsers now look for "clipPath", which is never an HTML element
        if tag in ("html", "body", "head"):
            return  # browsers put anything that follows into the body anyway
        if tag == "br":
            self.start_tag("br", {}, False)
            return
        if tag == "form" and not self.open["template"]:
            self._end_form()
            return
        wanted = HEADINGS if tag in HEADINGS else {tag}
        if tag == "template":
            stop = ()
        elif tag in TABLE_PARTS:
            stop = {"table", "template"}
        elif tag in SPECIAL or tag == "dialog":
            stop = SCOPE | {"p": {"button"}, "li": {"ol", "ul"}}.get(tag, set())
        elif tag in FORMATTING:
            stop = SCOPE
        else:
            stop = SPECIAL
        index = self._find(wanted, stop)
        if index is None:
            return
        element = self.stack[index]
        blocks = sum(e.tag in SPECIAL for e in self.stack[index + 1 :]) if tag in FORMATTING else 0
        if not blocks:
            self._pop_to(index, element)
        elif blocks < 8 or not element.hides:  # browsers give up at 8, so it goes on hiding
            # </b> closes only the <b>; a block opened inside it stays open.
            del self.stack[index]
            self._closed(element)

    def _end_form(self):
        """</form> closes only the form; elements inside it stay open, and hidden if they were."""
        element, self.form = self.form, None
        index = self._find({"form"}, SCOPE)
        if index is None or self.stack[index] is not element:
            return
        self._pop_while(IMPLIED_END)
        if element.hides and index + 1 < len(self.stack) and not self.stack[index + 1].hides:
            self.stack[index + 1].hides = True
            self.hiding += 1
        del self.stack[index]
        self._closed(element)

    def _closed(self, element):
        self.check()
        self.open[element.tag] -= 1
        self.hiding -= element.hides
        self.machinery -= element.machinery
        if element.kind:
            self._finish(element)

    # Text

    def _hidden_text(self, text):
        self.hidden_chars += len("".join(text.split()))

    def _clean(self, text):
        text, count = clean(text)
        self.removed += count
        self.invisible_chars += count
        return text

    def text(self, text):
        loose = self.open["select"] and self._find({"select"}, {"option"}) is not None
        if self.hiding or loose:  # browsers show only the options of a list
            if not self.machinery:
                self._hidden_text(text)
            return
        text = self._clean(text)
        shown = len(text.strip())
        self.text_chars += shown
        if self.main:
            self.main_chars += shown
        self._add(text if self.pre else _SPACE.sub(" ", text))

    def _add(self, text):
        self.size += len(text)
        if self.size > MAX_OUTPUT:
            raise PageError("too_large", "The page's text is larger than the size limit.")
        if text:
            self.line.append(text)

    def _link(self, address):
        """An absolute http, https or mailto address, or '' to show only the text."""
        address = self._clean(address).strip().replace("\n", "").replace("\t", "")
        try:
            address = urljoin(self.base, address)
            scheme = urlsplit(address).scheme
        except ValueError:
            return ""
        if scheme not in ("http", "https", "mailto") or len(address) > MAX_LINK:
            return ""
        for char in " ()<>\xa0":
            address = address.replace(char, "%C2%A0" if char == "\xa0" else f"%{ord(char):02X}")
        return address

    # Elements that hold no content

    def _void(self, tag, attrs):
        if tag == "br":
            self._add("\n" if self.pre or not self._cell() else " ")
        elif tag == "hr":
            self.flush()
            if not self.pre and not self._cell():
                self._emit("---")
        elif tag == "img":
            alt = one_line(self._clean(attrs.get("alt", "")), 1000)
            if alt:
                self.text_chars += len(alt)
                self._add(f"[Image: {alt}]")
        elif tag == "input":
            self._add(" ")
        elif tag == "base" and "href" in attrs and not self.base_seen:
            self.base_seen = True
            self.base = self._link(attrs["href"]) or self.base
        elif tag == "meta":
            name = (attrs.get("property") or attrs.get("name", "")).strip().lower()
            if name in ("article:modified_time", "article:published_time"):
                self._date(name, attrs.get("content", ""))

    def _date(self, source, value):
        value = tidy_date(value)
        if value:
            self.dates.setdefault(source, value)

    def _script(self, content, attrs):
        if attrs.get("type", "").strip().lower() != "application/ld+json":
            self.scripts += 1
            return
        if len(content) > 1_000_000:
            return
        try:
            level = [json.loads(content)]
        except (ValueError, RecursionError):
            return
        while level:  # the page itself comes before nested things such as comments
            self.check()
            deeper = []
            for item in level:
                if isinstance(item, dict):
                    for key in ("dateModified", "datePublished"):
                        self._date(f"JSON-LD {key}", item.get(key))
                    deeper.extend(item.values())
                elif isinstance(item, list):
                    deeper.extend(item)
            level = deeper

    # Markdown

    def _cell(self):
        table = self.tables[-1] if self.tables else None
        return table if table and table.in_cell and not table.layout else None

    def _show(self, element, attrs):
        """A visible element starts."""
        tag = element.tag
        role = attrs.get("role", "").strip().lower()
        element.kind = "plain"
        element.main = tag in ("main", "article") or role == "main"
        element.chrome = tag in ("nav", "footer") or role in ("navigation", "contentinfo")
        if element.main or element.chrome or tag in BLOCKS:
            self.flush()
            element.kind = "block"
        self.main += element.main
        self.chrome += element.chrome
        if attrs.get("id", "").lower() in ("root", "app", "__next", "__nuxt", "___gatsby"):
            self.app_root, element.start = element, self.text_chars
        if role == "tab":
            self.tabs.update(attrs.get("aria-controls", "").split())
        if self.pre:
            if tag in ("pre", "xmp", "listing"):
                element.kind = "pre"
                self.pre += 1
            return
        if tag in ("pre", "xmp", "listing"):
            self._to_layout()
            element.kind = "pre"
            self.pre += 1
        elif tag in HEADINGS:
            self._to_layout()
            element.kind = "heading"
            self.heading = "#" * int(tag[1]) + " "
        elif tag in ("ul", "ol", "menu", "dir"):
            element.kind = "list"
            start = attrs.get("start", "")
            element.count = int(start) if re.fullmatch(r"[0-9]{1,9}", start) else 1
            self.lists.append(element)
        elif (tag == "li" or tag == "blockquote") and not self._cell():
            element.kind = "context"
            element.marker = "> "
            if tag == "li":
                element.marker = "- "
                if self.lists and self.lists[-1].tag == "ol":
                    element.marker = f"{self.lists[-1].count}. "
                    self.lists[-1].count += 1
            self.context.append(element)
        elif tag == "table":
            self._to_layout()
            element.kind = "table"
            self.tables.append(Table())
        elif tag in ("td", "th"):
            element.kind = "cell"
            self.flush()
            if self.tables:
                self.tables[-1].in_cell = True
                self.tables[-1].headed |= tag == "th"
                self.tables[-1].merged |= "colspan" in attrs or "rowspan" in attrs
                self.tables[-1].bare = tag == "td"
        elif tag == "tr":
            element.kind = "row"
        elif tag == "a" and "href" in attrs:
            address = self._link(attrs["href"])
            if not address:
                return
            for outer in [e for e in self.wraps if e.kind == "link"]:
                self._wrap(outer)
                self.wraps.remove(outer)
            element.kind, element.href = "link", address
            element.start = len(self.line)
            self.wraps.append(element)
        elif tag == "code" and not any(e.kind == "code" for e in self.wraps):
            element.kind, element.start = "code", len(self.line)
            self.wraps.append(element)
        elif tag in ("button", "select"):
            element.kind = "spaced"
            self._add(" ")
        elif tag == "rt":
            element.kind = "ruby"
            self._add("(")

    def _finish(self, element):
        """A visible element ends."""
        kind = element.kind
        if kind in ("link", "code"):
            if element in self.wraps:
                self._wrap(element)
                self.wraps.remove(element)
        elif kind == "spaced":
            self._add(" ")
        elif kind == "ruby":
            self._add(")")
        elif kind == "pre":
            if self.pre == 1:
                self._finish_pre()
            self.pre -= 1
        elif kind == "cell":
            self._finish_cell()
        elif kind == "row":
            self.flush()
            self._finish_row()
        elif kind == "table":
            self._finish_table()
        elif kind != "plain":
            self.flush()
        if element is self.app_root:
            self.app_empty = self.text_chars == element.start
        if kind == "heading":
            self.heading = ""
        elif kind in ("list", "context"):
            around = self.lists if kind == "list" else self.context
            index = len(around) - 1  # nearly always the last one
            while around[index] is not element:
                index -= 1
            del around[index]
        self.main -= element.main
        self.chrome -= element.chrome

    def _wrap(self, element):
        """Put link or code marks around the text since the element started."""
        self.check()
        whole = "".join(self.line[element.start :])
        text = " ".join(whole.split())
        if not text or (element.kind == "link" and not element.href):
            return
        marked = f"`{text}`" if element.kind == "code" else f"[{text}]({element.href})"
        del self.line[element.start :]
        self._add(" " if whole[0].isspace() else "")
        self._add(marked)
        self._add(" " if whole[-1].isspace() else "")
        if element.kind == "link":
            element.href = ""  # a link around several paragraphs is shown once

    def _take_line(self):
        """Finish the current run of text and return it."""
        for element in reversed(self.wraps):
            self._wrap(element)
        for element in self.wraps:
            element.start = 0
        text = re.sub(" {2,}", " ", "".join(self.line))
        self.line.clear()
        return re.sub(" ?\n ?", "\n", text).strip()

    def flush(self):
        """End the current paragraph."""
        if self.pre:
            if self.line and not self.line[-1].endswith("\n"):
                self._add("\n")
        elif self._cell():
            self._add(" ")
        elif self.line:
            text = self._take_line()
            if self.heading:
                text = text.replace("\n", " ")
            if text:
                self._emit(self.heading + text)

    def _emit(self, text):
        """Add a finished block, with its list and quote marks."""
        first = rest = ""
        new_item = in_list = False
        for element in self.context[-MAX_NESTING:]:
            if element.tag == "blockquote":
                first += "> "
                rest += "> "
            else:
                in_list = True
                blank = " " * len(element.marker)
                first += blank if element.count else element.marker
                rest += blank
                new_item = new_item or not element.count
                element.count = 1  # its marker has been used
        text = first + text.replace("\n", "\n" + rest)
        self.emitted += len(text)
        if self.emitted > 2 * MAX_OUTPUT:
            raise PageError("too_large", "The page's text is larger than the size limit.")
        self.blocks.append((new_item, in_list, bool(self.chrome and not self.main), text))

    def _finish_pre(self):
        text = "".join(self.line).strip("\n").rstrip()
        self.line.clear()
        for element in self.wraps:
            element.start = 0
        if text:
            longest = max(map(len, re.findall("`{3,}", text)), default=2)
            fence = "`" * (longest + 1)
            self._emit(f"{fence}\n{text}\n{fence}")

    # Tables

    def _to_layout(self):
        """A table cell holds a heading, code or a table: show the table as plain text."""
        table = self._cell()
        if table:
            table.layout = True
            line = self._take_line()
            for row in [*table.rows, table.row]:
                if any(row):
                    self._emit(" | ".join(cell for cell in row if cell))
            table.rows, table.row = [], []
            if line:
                self._emit(line)

    def _finish_cell(self):
        table = self._cell()
        if table and not self.pre:
            # Blank under a named column and after a filled cell, with not even a space or picture.
            column = len(table.row)
            named = table.rows and "".join(table.rows[0][column : column + 1])
            if table.bare and not self.line and named and any(table.row):
                table.blanks += 1
            text = self._take_line().replace("\n", " ").replace("|", "\\|")
            table.row.append(text)
            table.in_cell = False
        else:
            self.flush()

    def _finish_row(self):
        if self.tables and not self.pre and any(self.tables[-1].row):
            self.tables[-1].rows.append(self.tables[-1].row)
        if self.tables:
            self.tables[-1].row = []

    def _finish_table(self):
        self.flush()
        self._finish_row()
        table = self.tables.pop()
        self.empty_cells += table.blanks if table.headed and not table.merged else 0
        rows = table.rows
        if not rows:
            return
        width = max(map(len, rows))
        if width == 1:
            for row in rows:
                self._emit(row[0].replace("\\|", "|"))
            return
        columns = min(width, 50)
        rows[0] += [""] * (columns - len(rows[0]))
        lines = ["| " + " | ".join(row) + " |" for row in rows]
        lines.insert(1, "|" + " --- |" * columns)
        self._emit("\n".join(lines))

    def markdown(self):
        """The finished text. Menus and footers go only if the main text is substantial."""
        drop = self.main_chars >= MAIN_CHARS
        out, after_list = [], False
        for new_item, in_list, chrome, text in self.blocks:
            if drop and chrome:
                continue
            if out:
                out.append("\n" if new_item and after_list else "\n\n")
            out.append(text)
            after_list = in_list
        return "".join(out)


def tidy_date(value):
    """Return the date only if it really is one, since pages could put any text here."""
    if not isinstance(value, str) or len(value) > 60:
        return None
    value = value.strip()
    try:
        if re.fullmatch(r"[0-9]{4}(-[0-9]{2}){0,2}", value):
            return value
        if re.match(r"[0-9]{4}-", value):
            return datetime.fromisoformat(value).isoformat()
        return email.utils.parsedate_to_datetime(value).isoformat()
    except (ValueError, TypeError, IndexError, OverflowError):
        return None
