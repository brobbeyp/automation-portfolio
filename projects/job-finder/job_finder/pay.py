"""Find stated pay ranges in text such as "$80,000 - $90,000 per year"."""

import re
from dataclasses import dataclass

from job_finder.text import quote

HOURS_PER_YEAR = 2080
# Outside these limits a number is not believable as pay, so it is ignored.
YEARLY_LIMITS = (15_000, 2_000_000)
HOURLY_LIMITS = (5, 1_000)

CODES = "USD|CAD|AUD|NZD|SGD|HKD|EUR|GBP|INR|CHF|PLN|SEK|JPY"
SYMBOLS = {"CA$": "CAD", "C$": "CAD", "AU$": "AUD", "A$": "AUD", "NZ$": "NZD", "S$": "SGD",
           "HK$": "HKD", "US$": "USD", "$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "¥": "JPY"}

_SYMBOL = "|".join(re.escape(symbol) for symbol in SYMBOLS)
_CURRENCY = rf"(?:(?:{CODES})\s?[$€£]?|{_SYMBOL})"
_NUMBER = r"(?:\d{1,3}(?:[.,]\d{3})+|\d+)(?:\.\d{1,2})?"
_AFTER = rf"(?:\s?(?:(?:{CODES})\b|[€£]))?"
_PER = r"(?:\s?(?:/|per|an|a)\s?(?:hour|hr|year|yr|annum)\b)?"
_NOT_MILLIONS = r"(?!\d|[.,]\d|\s?(?:M|MM|m|mn|B|bn|million|billion)\b|\s?%)"

RANGE = re.compile(
    rf"(?<![\w.,$€£])(?P<cur1>{_CURRENCY})?\s?(?P<low>{_NUMBER})\s?(?P<k1>[kK]\b)?"
    rf"(?P<code1>{_AFTER})(?P<per1>{_PER})"
    rf"\s*(?:-|–|—|−|\bto\b|\band\b)\s*"
    rf"(?P<cur2>{_CURRENCY})?\s?(?P<high>{_NUMBER})(?:\s?(?P<k2>[kK]\b))?{_NOT_MILLIONS}"
    rf"(?P<code2>{_AFTER})"
)
SINGLE = re.compile(
    rf"(?<![\w.,$€£])(?P<cur1>{_CURRENCY})\s?(?P<low>{_NUMBER})(?:\s?(?P<k1>[kK]\b))?"
    rf"{_NOT_MILLIONS}(?P<code1>{_AFTER})"
)

UNRELATED = (
    r"\b(?:funding|funded|raised|raise|revenue|valuation|valued|ARR|401|bonus(?:es)?|stipends?"
    r"|equity|sign-?on|signing|reimburse\w*|allowance|commissions?|OTE|relocation|tuition|budget"
    r"|quota|deals?|accounts?|contracts?|grants?|prizes?|savings|assets|sales|customers|series [a-h])\b"
)
PAY_WORD = r"\b(?:base|salary|salaries|pay|wages?|hourly|compensation)\b"
LEFT_OUT = re.compile(r"\b(?:excluding|not including|not include|exclusive of)\b[^,.;)]*", re.I)
UNRELATED_AFTER = re.compile(
    r"^[ \t]*(?:(?:in|of)[ \t]+)?(?:(?!plus|and|with|or|offers|excluding|including)[\w-]+[ \t]+)?"
    + UNRELATED, re.I,
)
UNIT_AFTER = re.compile(
    rf"^\W{{0,3}}(?:(?:{CODES}|gross|base)\W{{0,3}})*(?:(?:per|an|a|paid)\s)?"
    r"(?P<unit>hour|hourly|hr|year|yearly|yr|annum|annual|annually|month|monthly|week|weekly|day|daily)\b",
    re.I,
)
OTHER_CODE_AFTER = re.compile(rf"^[^.\n]{{0,25}}?\b(?P<code>{CODES})\b")
# A "$" next to one of these words may not be a US dollar.
OTHER_DOLLARS = {"canad": "CAD", "austral": "AUD", "new zealand": "NZD", "singapore": "SGD",
                 "hong kong": "HKD"}
OTHER_DOLLAR_WORD = re.compile(rf"\b(?:{'|'.join(OTHER_DOLLARS)})", re.I)

# Money counts as salary only if the posting calls it that. "Our clients pay
# $30,000" does not: there "pay" is a verb.
PAY_NAME = (r"\b(?:salary|salaries|wages?|compensation|hourly (?:rate|range)"
            r"|(?:base|annual|hourly|starting|target) pay"
            r"|pay(?= (?:range|rate|scale|band)s?\b|\s*:| is\b| for (?:this|the)\b))"
            r"(?:\s(?:ranges?|rates?|bands?|scales?|package))?")
OTHER_TOPIC = r"includ|benefit|repay|loan|client|customer"
CALLED_PAY_BEFORE = re.compile(
    # "Salary: ", "a salary of ", "salary range between "
    rf"{PAY_NAME}\W{{0,3}}(?:(?:is|of|from|between|at|up to|starting at|starts at)\W{{1,3}})*$"
    # "The salary range for this job in Denver is "
    rf"|{PAY_NAME}\b(?:(?!{OTHER_TOPIC})[^$€£\n])*(?:\b(?:is|are|be)|:)"
    r"\W{0,3}(?:(?:between|from|up to|approximately|currently)\s)?$", re.I)
_UNITS = rf"(?:{CODES}|per|an?|year|yearly|yr|annum|annual|annually|hour|hourly|hr|gross|base)"
CALLED_PAY_AFTER = re.compile(rf"^[ /(),-]{{0,3}}(?:{_UNITS}[ /(),-]{{1,3}}){{0,5}}(?:salary|compensation|pay|wage)\b", re.I)
ONLY_UNITS = re.compile(rf"^\W*(?:{_UNITS}\b\W*)*$", re.I)
PAY_HEADING = re.compile(rf"\bpay\b|{PAY_NAME}", re.I)
AMOUNT = re.compile(r"[$€£₹]\s?\d")


@dataclass
class Pay:
    low: float
    high: float
    currency: str
    period: str  # "year", "hour", another period, or "" when not stated
    quote: str
    is_range: bool = True
    called_pay: bool = False  # the text itself calls this amount pay

    def yearly(self):
        """(low, high) per year, or None if the period cannot be converted."""
        if self.period == "year":
            return self.low, self.high
        if self.period == "hour":
            return self.low * HOURS_PER_YEAR, self.high * HOURS_PER_YEAR
        return None

    def describe(self):
        amount = f"{self.low:,.0f}–{self.high:,.0f}" if self.is_range else f"{self.low:,.0f}"
        if self.period == "hour":
            low, high = self.yearly()
            return (f"{self.currency} {self.low:,.2f}–{self.high:,.2f} per hour "
                    f"(converted: {low:,.0f}–{high:,.0f} per year at {HOURS_PER_YEAR} hours)")
        period = f"per {self.period}" if self.period else "(period not stated)"
        return f"{self.currency} {amount} {period}"


def parse_pay(text):
    """Return the pay ranges in the text; single amounts only if there are none."""
    ranges = [_read(match, text, True) for match in RANGE.finditer(text)]
    found = [pay for pay in ranges if pay]
    if not found:
        singles = [_read(match, text, False) for match in SINGLE.finditer(text)]
        found = [pay for pay in singles if pay]
    return found


def find_unread_pay(text):
    """Quote an amount that is called pay but is not in a form parse_pay reads."""
    for match in AMOUNT.finditer(text):
        if _is_called_pay(text, match.start(), match.end()):
            return quote(text, match.start(), match.end(), 25)
    return ""


def _is_called_pay(text, start, end):
    """True for "Salary: $80,000 - $90,000", or an amount under a pay heading."""
    after = text[end:end + 80].split("\n")[0]
    before = text[max(0, start - 400):start].split("\n")
    if CALLED_PAY_AFTER.match(after):
        return True
    if before[-1].strip():
        sentence = re.split(r"[.!?;]\s", before[-1])[-1]
        return bool(CALLED_PAY_BEFORE.search(sentence[-160:]))
    if not ONLY_UNITS.match(after):
        return False
    for line in reversed(before[:-1]):
        if re.match(r"\W*[$€£₹]", line) or not re.search(r"[a-z]", line, re.I):
            continue  # more amounts under the same heading
        return (len(line.split()) <= 15 and bool(PAY_HEADING.search(line))
                and not re.search(OTHER_TOPIC, line, re.I))
    return False


def _read(match, text, is_range):
    groups = match.groupdict()
    before, after = _words_before(text, match.start()), text[match.end():match.end() + 60]
    currency = _currency(groups, before, after)
    if not currency or _is_unrelated(before, after):
        return None

    low, high = _number(groups["low"]), _number(groups.get("high") or groups["low"])
    k1, k2 = bool(groups["k1"]), bool(groups.get("k2"))
    # "$80-90K" means 80K to 90K.
    if (k1 or k2) and low < 1000:
        low *= 1000
    if (k1 or k2) and high < 1000:
        high *= 1000
    if high < low:
        return None

    period = _period(groups.get("per1"), before, after, high)
    if not is_range and not (UNIT_AFTER.match(after) or re.search(PAY_WORD, before, re.I)):
        return None
    limits = {"year": YEARLY_LIMITS, "hour": HOURLY_LIMITS}.get(period)
    if not period or (limits and not (limits[0] <= high <= limits[1])):
        return None
    return Pay(low, high, currency, period, quote(text, match.start(), match.end(), 25), is_range,
               _is_called_pay(text, match.start(), match.end()))


def _words_before(text, start):
    """The words that introduce an amount: the same sentence, or the line above."""
    before = re.split(r"[.!?]\s", text[max(0, start - 160):start])[-1]
    lines = before.split("\n")
    if lines[-1].strip() or len(lines) == 1:
        return lines[-1]
    return lines[-2]


def _is_unrelated(before, after):
    """True for amounts such as "$20M funding" or "a bonus of $5,000"."""
    if UNRELATED_AFTER.match(after):
        return True
    before = LEFT_OUT.sub("", before)
    unrelated = [match.start() for match in re.finditer(UNRELATED, before, re.I)]
    pay_words = [match.start() for match in re.finditer(PAY_WORD, before, re.I)]
    return bool(unrelated) and (not pay_words or unrelated[-1] > pay_words[-1])


def _currency(groups, before, after):
    marks = [groups.get(name) or "" for name in ("code2", "code1", "cur1", "cur2")]
    for mark in marks:
        code = re.search(CODES, mark)
        if code:
            return code.group()
    symbols = [SYMBOLS[mark.strip()] for mark in marks if mark.strip() in SYMBOLS]
    if not symbols:
        return ""
    if any(mark.strip() == "US$" for mark in marks) or symbols[0] != "USD":
        return symbols[0]
    other = OTHER_CODE_AFTER.match(after)
    if other:
        return other["code"]  # "$80,000 - $90,000 per year (CAD)"
    word = OTHER_DOLLAR_WORD.search(f"{before} {after.splitlines()[0] if after else ''}")
    if word:
        return OTHER_DOLLARS[word.group().lower()]  # "$80,000 (Canadian dollars)"
    return symbols[0]


def _number(text):
    whole, cents = re.fullmatch(r"(\d{1,3}(?:[.,]\d{3})+|\d+)(\.\d{1,2})?", text).groups()
    return float(re.sub(r"[.,]", "", whole) + (cents or ""))


def _period(between, before, after, high):
    unit = UNIT_AFTER.match(after)
    word = (unit["unit"] if unit else between or "").lower()
    if re.search(r"hour|hr", word):
        return "hour"
    if re.search(r"year|yr|ann", word):
        return "year"
    for period in ("month", "week", "day"):
        if period in word or (period == "day" and word == "daily"):
            return period
    # No unit next to the amount: only a clear size settles it.
    if high >= YEARLY_LIMITS[0]:
        return "year"
    return "hour" if re.search(r"\bhourly\b|\bper hour\b", before, re.I) else ""
