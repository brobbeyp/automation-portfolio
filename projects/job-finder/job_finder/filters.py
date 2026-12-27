"""Decide MATCH, REVIEW or REJECTED for one job.

Each check adds text to one of these lists:
  rejections  clear evidence against the job  -> REJECTED
  flags       something is missing or unclear -> REVIEW
  reasons     evidence for the job
  notes       worth knowing, does not change the decision
"""

import re
from dataclasses import dataclass, field, replace

from job_finder import places
from job_finder.pay import find_unread_pay, parse_pay
from job_finder.text import find_phrase, phrase_pattern, quote

MATCH, REVIEW, REJECTED = "MATCH", "REVIEW", "REJECTED"
MAX_DESCRIPTION = 50_000  # characters; real postings are far shorter


@dataclass
class Decision:
    rejections: list = field(default_factory=list)
    flags: list = field(default_factory=list)
    reasons: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    pay: list = field(default_factory=list)
    labels: list = field(default_factory=list)
    weight: float = 0

    @property
    def status(self):
        if self.rejections:
            return REJECTED
        return REVIEW if self.flags else MATCH


def decide(job, profile):
    decision = Decision()
    decision.flags += job.problems
    if len(job.description) > MAX_DESCRIPTION:
        decision.flags.append(f"very long text: only the first {MAX_DESCRIPTION:,} characters were read")
        job = replace(job, description=job.description[:MAX_DESCRIPTION])
    if not job.url:
        decision.flags.append("no link in the feed")
    decision.labels = labels_for(job.title, profile)
    check_title(job, profile, decision)
    check_location(job, profile, decision)
    check_pay(job, profile, decision)
    if job.description:
        check_experience(job, profile, decision)
        check_languages(job, profile, decision)
        check_dealbreakers(job, profile, decision)
    else:
        decision.flags.append("no job description to check")
    check_abroad(job, decision)
    add_preferred(job, profile, decision)
    return decision


# --- Title ---

def title_rejections(title, profile):
    """Reasons to reject on the title alone."""
    found = [f'title has "{word}": "{title}"'
             for word in profile.title_exclude if find_phrase(word, title)]
    if not any(find_phrase(word, title) for word in profile.title_include):
        found.append(f'title has none of the wanted words: "{title}"')
    if not languages_in(title, profile.known_languages, in_title=True):
        found += [f'title asks for {name}: "{title}"'
                  for name in languages_in(title, profile.other_languages, in_title=True)]
    return found


def labels_for(title, profile):
    """The profile's labels for this title. They never change the decision."""
    return [label for label, words in profile.labels.items()
            if any(find_phrase(word, title) for word in words)]


def check_title(job, profile, decision):
    decision.rejections += title_rejections(job.title, profile)
    if languages_in(job.title, profile.known_languages, in_title=True):
        others = languages_in(job.title, profile.other_languages, in_title=True)
        if others:
            decision.flags.append(f'title also names {", ".join(others)}: "{job.title}"')


# --- Location ---

def check_location(job, profile, decision):
    """One good location is enough. Reject only if every location is ruled out."""
    if not job.locations:
        decision.flags.append("location unclear: none in the feed")
        return
    good, unclear, bad = [], [], []
    for location in job.locations:
        kind, text = judge_location(location, job, profile)
        {"good": good, "unclear": unclear, "bad": bad}[kind].append(text)
    if good:
        decision.reasons += good
        office = OFFICE_TIME.search(job.description)
        if office:
            decision.flags.append("text mentions office time: "
                                  + quote(job.description, *office.span()))
        in_title = [mode for mode in places.modes_named(job.title) if mode != "remote"]
        if in_title:
            decision.flags.append(f'title mentions {in_title[0]}: "{job.title}"')
    elif unclear:
        decision.flags += unclear
    else:
        decision.rejections += bad


# Wide on purpose: a wrong hit only sends a remote job to REVIEW.
OFFICE_TIME = re.compile(
    r"\bon-?site\b|\bon site\b(?! reliab)"
    r"|\bhybrid (?:role|position|job|work\w*|schedule|model|arrangement)\b|\bwork(?:ing)? hybrid\b"
    r"|\bin[- ](?:the |our |an )?(?!microsoft|ms |home|back|front)(?:\w+ )?offices?\b|\b(?:from|at) (?:the|our|an) (?:\w+ ){0,3}?offices?\b"
    r"|\bdays? (?:a|per|each|every) week\b"
    r"|\b(?:not?|non|isn't|cannot|can't)[- ](?:[\w-]+ ){0,4}?remote\b|\bremote (?:\w+ ){0,2}?not\b", re.I)


def judge_location(location, job, profile):
    """Return ("good" | "unclear" | "bad", reason) for one location."""
    said = f'location "{location}"'
    country = places.country_of(location, job.countries.get(location, ""))
    if country == "foreign":
        return "bad", f"outside the US: {said}"

    modes = {job.workplace, places.mode_of(location), places.title_mode(job.title)} - {""}
    if len(modes) > 1:
        return "unclear", f"{said} is described as both {' and '.join(sorted(modes))}"
    mode = "".join(modes)
    if mode:
        said += f", {mode}"
    near = any(places.in_area(location, area) for area in profile.review_areas)
    if mode == "remote":
        if country == "us":
            return "good", f"US remote: {said}"
        return "unclear", f"remote country not stated: {said}"
    if near:
        return "unclear", f"in a listed area, check the office days: {said}"
    if places.is_vague(location):
        return "unclear", f"location unclear: {said}"
    if mode:
        return "bad", f"{mode} outside the listed areas: {said}"
    return "unclear", f"remote or onsite not stated: {said}"


ABROAD = re.compile(
    r"\b(?:work|working|live|remote(?:ly)?) (?:from )?(?:abroad|overseas|internationally"
    r"|anywhere in the world|any country)\b", re.I)


def check_abroad(job, decision):
    said = ABROAD.search(job.description)
    if said:
        decision.notes.append("work from abroad is mentioned, read it: "
                              + quote(job.description, *said.span()))
    else:
        decision.notes.append("working from outside the US is not established by the posting")


# --- Pay ---

def check_pay(job, profile, decision):
    stated = job.pay or parse_pay(job.description)
    if not stated:
        unread = find_unread_pay(job.description)
        if unread:
            decision.flags.append(f"pay unclear, cannot read the amount: {unread}")
        elif job.pay_note:
            decision.flags.append(job.pay_note)
        else:
            decision.flags.append("pay not stated" if job.description
                                  else "pay unknown: no description to read")
        return
    pays = [pay for pay in stated if pay.currency == profile.currency]
    if not pays:
        decision.pay = stated
        decision.flags.append(f"pay is not in {profile.currency}: {stated[0].quote}")
        return
    if not job.pay and not any(pay.called_pay for pay in stated):
        decision.flags.append(f"pay unclear, the text does not call this pay: {stated[0].quote}")
        return
    decision.pay = stated
    usable = [pay for pay in pays if pay.is_range and pay.yearly()]
    if len(usable) < len(pays) or len(pays) < len(stated):
        odd = next(pay for pay in stated if pay not in usable)
        decision.flags.append(f"pay unclear ({odd.describe()}): {odd.quote}")
        return

    # The minimum is private, so the messages never show the number.
    minimum = profile.minimum_pay
    lows, highs = zip(*(pay.yearly() for pay in usable))
    said = "; ".join(f"{pay.describe()} from {pay.quote}" for pay in usable)
    if max(highs) < minimum:
        decision.rejections.append(f"pay is below your minimum: {said}")
    elif min(lows) < minimum:
        decision.flags.append(f"pay starts below your minimum: {said}")
    else:
        decision.reasons.append(f"pay: {said}")


# --- Experience ---

# A number of years counts only in a sentence shaped like a requirement:
#   REQUIRED_BEFORE  "You have at least"
#   YEARS            "5+ years"
#   REQUIRED_AFTER   "of professional experience with Python"
# Any other number above the maximum makes the job REVIEW, never REJECTED.

NUMBER_WORDS = {word: number for number, word in enumerate(
    "zero one two three four five six seven eight nine ten".split())}
_NUMBER = rf"(?:\d{{1,2}}(?:\.\d)?|{'|'.join(NUMBER_WORDS)})"
YEARS = re.compile(
    rf"(?<![\w.,$-])(?:between (?P<between>{_NUMBER}) and {_NUMBER}"
    rf"|(?P<low>{_NUMBER})(?:\s?\(\w+\))?\s?(?:\+|plus\b|or more\b)?"
    rf"(?:\s?(?:-|–|—|\bto\b)\s?{_NUMBER}\s?\+?)?)\s?(?:years?|yrs?)\b(?: or more\b)?", re.I)
AT_MOST = r"(?:up to|less than|under|fewer than|no more than|(?:a )?maximum(?: of)?)"
AT_MOST_BEFORE = re.compile(rf"\b{AT_MOST}\s*$", re.I)
REQUIRED_BEFORE = re.compile(
    r"^\W*(?:(?:(?:minimum |basic |required )?(?:requirements?|qualifications?|experience)|required)\s?:\s*)?"
    r"(?:(?:a |an )?(?:bachelor|master|bs|ba|degree)\b.{0,80}\b(?:and|with|plus) )?"
    r"(?:(?:you|candidates?|applicants?|(?:the|this) (?:role|position|job))(?:'ll|’ll| will| must| should)? "
    r"(?:have|has|bring|needs?|requires?) |(?:must have|have|bring|requires?|requiring) "
    r"|(?:we(?:'re|’re| are) )?(?:looking for|seeking) (?:(?:someone|candidates|an? \w+) with )?"
    r"|we (?:need|require|want|expect) (?:(?:someone|candidates|an? \w+) with )?)?"
    rf"(?:(?:a |the )?(?:minimum(?: of)?|min\.?|at least|over|more than|from|{AT_MOST})\s*)?$", re.I)
REQUIRED_AFTER = re.compile(
    r"^['’]?\s+(?:of\s+)?(?:\.?[\w/&+#,-]+\s+){0,5}?(?:experience|expertise|exp)\b(?P<rest>.*)", re.I)
REQUIRED_REST = re.compile(
    r"^\s*(?:$|[^\w\s]|(?:is |are )?(?:required|needed|mandatory)\b"
    r"|(?:in|with|across|as|on|and|\w+ing)\b)", re.I)
# Words that take back or weaken a requirement, anywhere in the sentence.
DOUBT = re.compile(
    r"\b(?:prefer\w*|bonus|nice|ideal\w*|desir\w*|optional|a (?:\w+ )?plus|not|no(?! more than)|if|unless|but"
    r"|combined|collective|we|us|our)\b|n['’]t\b|\binstead\b", re.I)
WE_REQUIRE = re.compile(r"^\W*we\b", re.I)
# "or" is harmless only before one last name: "experience in Python or SQL".
OTHER_CHOICE = re.compile(
    r"\b(?:or|OR|Or)\b(?! (?!Ph|MSc?|BSc?|BA|MBA|Master|Bachelor|Degree)[A-Z][\w+#]*\W*$)")
NOT_WORK_BEFORE = re.compile(r"\bvest\w* (?:over|after|in) (?:a )?$", re.I)
NOT_WORK_AFTER = re.compile(r"^(?: of age| old|['’]? notice| vest)", re.I)
# Experience in words the patterns above cannot count: "twelve years of experience".
UNCOUNTED = re.compile(r"\b(?:years?|yrs?|decades?|months)\b[^.]{0,40}\bexperience\b", re.I)

PREFERRED = re.compile(
    r"\b(?:prefer|preferred|preferably|bonus|nice[- ]to[- ]haves?|ideally|desired|desirable"
    r"|a (?:\w+ )?plus|pluses|extra credit|optional|not required|stand out)\b", re.I)
PREFERRED_BEFORE = re.compile(rf"^\W*{PREFERRED.pattern}\W*$", re.I)
PREFERRED_REST = re.compile(
    rf"^(?: (?:in|with) [\w+#.]+)? (?:is |are |would be )?(?:strongly |highly )?{PREFERRED.pattern}\W*$", re.I)
PREFERRED_HEADING = re.compile(
    rf"^\W*{PREFERRED.pattern}(?: (?:qualifications?|requirements?|skills?|points?|experience))?"
    r"(?: \(.*\))?\W*$", re.I)
HEADING = re.compile(
    r"^(?:(?:basic|minimum|required|preferred|key|desired|additional) )?(?:requirements?"
    r"|qualifications?|responsibilities|skills|must[- ]haves?|nice[- ]to[- ]haves?|bonus"
    r"|what (?:you|we)|who you|about|benefits|preferred|you have|you might)\b", re.I)
REQUIRED_HEADING = re.compile(
    r"\b(?:requir\w+|qualifications?|must|need|you(?:['’]ll| will)? (?:have|bring)|who you are|you are"
    r"|about you|looking for|experience|skills|minimum|basic)\b", re.I)
SAYS_REQUIRED = re.compile(r"\b(?:requir\w+|must|minimum|at least)\b", re.I)
JUNIOR_TITLE = re.compile(
    r"\b(?:junior|jr|entry[- ]level|new (?:college )?grad(?:uate)?|graduate|early[- ]career|associate"
    r"|apprentice|trainee|intern(?:ship)?)\b", re.I)


def check_experience(job, profile, decision):
    found = {"required": [], "preferred": [], "unclear": []}
    fine, small = [], []
    for sentence, section in _sentences(job.description):
        without_years = YEARS.sub(" ", sentence)
        uncounted = UNCOUNTED.search(without_years)
        if uncounted:
            kind = "preferred" if section == "preferred" else "unclear"
            found[kind].append(quote(without_years, *uncounted.span()))
        doubt = _has_doubt(sentence, without_years)
        explicit = SAYS_REQUIRED.search(sentence)
        for match in YEARS.finditer(sentence):
            before, after = sentence[:match.start()], sentence[match.end():match.end() + 200]
            if NOT_WORK_BEFORE.search(before[-30:]) or NOT_WORK_AFTER.match(after):
                continue
            said = quote(sentence, *match.span())
            kind = _kind_of_years(before, after, section, explicit)
            if _years_needed(match, before) <= profile.max_years:
                (fine if kind == "required" else small).append(said)
            elif kind == "required" and (doubt or (section == "other" and not explicit)):
                found["unclear"].append(said)
            else:
                found[kind].append(said)

    too_many, unclear, preferred = found["required"], found["unclear"], found["preferred"]
    junior = JUNIOR_TITLE.search(job.title)
    limit = f"{profile.max_years:g}"
    if too_many:
        decision.rejections.append(f"asks for more than {limit} years: {too_many[0]}")
    elif unclear:
        decision.flags.append(f"years of experience unclear: {unclear[0]}")
    elif fine:
        decision.reasons.append(f"experience within {limit} years: {fine[0]}")
    elif junior:
        decision.reasons.append(f'junior title: "{job.title}"')
    elif small:
        decision.flags.append(f"years of experience unclear: {small[0]}")
    else:
        decision.flags.append("years of experience not stated")
    if preferred:
        decision.notes.append(f"years that are only preferred: {preferred[0]}")


def _kind_of_years(before, after, section, explicit):
    """Return "required", "preferred" or "unclear" for one number of years."""
    shape = REQUIRED_AFTER.match(after)
    if section == "preferred":
        return "unclear" if explicit else "preferred"
    if (len(before) <= 200 and PREFERRED_BEFORE.match(before)) or (
            shape and PREFERRED_REST.match(shape["rest"])):
        return "preferred"
    # `before` must match from start to end, so a long one never fits.
    if (shape and REQUIRED_REST.match(shape["rest"])
            and len(before) <= 200 and REQUIRED_BEFORE.match(before)):
        return "required"
    return "unclear"


def _has_doubt(sentence, without_years):
    """True if the sentence weakens the requirement or offers another way in."""
    return bool(DOUBT.search(WE_REQUIRE.sub("", sentence)) or OTHER_CHOICE.search(without_years))


def _years_needed(match, before):
    if AT_MOST_BEFORE.search(before[-30:]):
        return 0
    low = (match["between"] or match["low"]).lower()
    return NUMBER_WORDS[low] if low in NUMBER_WORDS else float(low)


def _sentences(text):
    """Yield (sentence, section). The section comes from the heading above it:
    "required" (also without a heading), "preferred", or "other"."""
    section = "required"
    # Keep "5+ years of experience" and "or a degree" on the next line together.
    text = re.sub(r"(?<=\bor)\n|\n(?=or\b)", " ", text, flags=re.I)
    for line in text.split("\n"):
        # "Preferred: Python" is not a heading: it already has its content.
        short = len(line.split()) <= 8 and ":" not in line[:-1] and not line.endswith(".")
        short = short and not YEARS.search(line)
        if short and (line.endswith(":") or HEADING.match(line) or PREFERRED_HEADING.match(line)):
            if PREFERRED_HEADING.match(line) or (line.endswith(":") and PREFERRED.search(line)):
                section = "preferred"
            elif REQUIRED_HEADING.search(line) and not PREFERRED.search(line):
                section = "required"
            else:
                section = "other"
        for sentence in re.split(r"(?<=[.!?;])\s+(?!or\b)", line):
            yield sentence, section


# --- Programming languages ---

# Names that are also common words or letters: these need capitals.
CAPITALS_ONLY = {"go", "c", "d", "r", "swift", "rust", "dart", "scheme", "basic", "julia"}
GO_VERB = r"(?![\s-](?i:to|live|above|beyond|ahead|further|the|out|for|through)\b|-)"
GO_IN_TEXT = re.compile(
    rf"(?:[,/(]\s?|\b(?:in|with|using|and|or|know|like|as)\s)Go\b{GO_VERB}"
    r"|\bGo(?:\s?[,/)]|\s(?:or|and)\s[A-Z]|\s(?:programming|developer|engineer|services?|code)\b)")


def find_language(name, text, in_title=False):
    lower = name.lower()
    if lower in ("go", "golang"):
        golang = find_phrase("golang", text)
        in_words = re.compile(rf"\bGo\b{GO_VERB}") if in_title else GO_IN_TEXT
        return golang or in_words.search(text)
    if len(lower) == 1:  # not "Series C", "C-suite", "R&D" or "Objective-C"
        letter = re.escape(name.upper())
        return re.search(rf"(?<![\w&.+#-])(?<!Series ){letter}(?![\w&+#'’-]|\.\w)", text)
    return phrase_pattern(name, ignore_case=lower not in CAPITALS_ONLY).search(text)


def languages_in(text, names, in_title=False):
    return [name for name in names if find_language(name, text, in_title)]


def check_languages(job, profile, decision):
    text = f"{job.title}\n{job.description}"
    if languages_in(text, profile.known_languages):
        return
    others = languages_in(text, profile.other_languages)
    if others:
        found = find_language(others[0], text)
        decision.flags.append(f"names {', '.join(others)} but no language you know: "
                              + quote(text, *found.span()))


# --- Dealbreakers and preferred words ---

def check_dealbreakers(job, profile, decision):
    text = f"{job.title}\n{job.description}"
    searched = text
    for phrase in profile.dealbreaker_exceptions:
        # Blank out the exception; same length, so positions stay right.
        searched = phrase_pattern(phrase).sub(lambda match: "|" * len(match.group()), searched)
    for phrase in profile.dealbreakers:
        found = find_phrase(phrase, searched)
        if found:
            decision.flags.append(f'possible dealbreaker "{phrase}": {quote(text, *found.span())}')


def add_preferred(job, profile, decision):
    text = f"{job.title}\n{job.description}"
    found = [word for word in profile.preferred if find_phrase(word, text)]
    decision.weight = sum(profile.preferred[word] for word in found)
    if found:
        decision.notes.append(f"preferred words: {', '.join(found)}")
