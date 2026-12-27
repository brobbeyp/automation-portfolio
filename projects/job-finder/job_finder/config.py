"""Read companies.toml and profile.toml, and check them for mistakes."""

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from job_finder import net
from job_finder.pay import CODES
from job_finder.sources import SYSTEMS, Company

REPO = Path(__file__).resolve().parent.parent

SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,99}")
WORKDAY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")

# Every setting a profile may contain, and its type.
WORDS = "a list of words"
NUMBER = "a number"
PROFILE_SETTINGS = {
    "title": {"include": WORDS, "exclude": WORDS},
    "location": {"review_areas": WORDS},
    "pay": {"minimum": NUMBER, "currency": "a currency code"},
    "experience": {"max_years": NUMBER},
    "languages": {"known": WORDS, "other": WORDS},
    "dealbreakers": {"phrases": WORDS, "exceptions": WORDS},
    "workday": {"search": WORDS},
}


class ConfigError(Exception):
    """A settings file is missing or wrong. The message says how to fix it."""


@dataclass
class Profile:
    title_include: list
    title_exclude: list
    review_areas: list
    minimum_pay: float
    currency: str
    max_years: float
    known_languages: list
    other_languages: list
    dealbreakers: list
    dealbreaker_exceptions: list
    labels: dict  # label -> title words
    preferred: dict  # keyword -> weight
    workday_search: list


def resolve(path, default_name):
    """Relative paths start at the repo, so the current folder does not matter."""
    return REPO / (path or default_name)


def load_profile(path=None):
    path = resolve(path, "profile.toml")
    data = _read_toml(path, "profile.example.toml")

    for section, settings in data.items():
        if section in ("preferred", "labels"):
            continue
        if section not in PROFILE_SETTINGS or not isinstance(settings, dict):
            raise ConfigError(f"{path.name}: unknown section [{section}]")
        for name, value in settings.items():
            kind = PROFILE_SETTINGS[section].get(name)
            if kind is None:
                raise ConfigError(f"{path.name}: unknown setting '{name}' in [{section}]")
            _check(value, kind, f"{path.name}: [{section}] {name}")

    preferred = data.get("preferred", {})
    if not isinstance(preferred, dict):
        raise ConfigError(f"{path.name}: [preferred] must be a section")
    for word, weight in preferred.items():
        _check([word], WORDS, f"{path.name}: [preferred] {word}")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise ConfigError(f"{path.name}: [preferred] {word} must be a number")

    labels = data.get("labels", {})
    if not isinstance(labels, dict):
        raise ConfigError(f"{path.name}: [labels] must be a section")
    for label, words in labels.items():
        _check(words, WORDS, f"{path.name}: [labels] {label}")

    def get(section, name, default=None):
        value = data.get(section, {}).get(name, default)
        if value is None:
            raise ConfigError(f"{path.name}: [{section}] {name} is missing")
        return value

    if not get("title", "include"):
        raise ConfigError(f"{path.name}: [title] include needs at least one word, "
                          "or every job would be rejected")

    return Profile(
        title_include=get("title", "include"),
        title_exclude=get("title", "exclude", []),
        review_areas=get("location", "review_areas", []),
        minimum_pay=get("pay", "minimum"),
        currency=get("pay", "currency", "USD"),
        max_years=get("experience", "max_years"),
        known_languages=get("languages", "known", []),
        other_languages=get("languages", "other", []),
        dealbreakers=get("dealbreakers", "phrases", []),
        dealbreaker_exceptions=get("dealbreakers", "exceptions", []),
        labels=labels,
        preferred=preferred,
        workday_search=get("workday", "search", []),
    )


def _check(value, kind, where):
    if kind == WORDS:
        good = isinstance(value, list) and all(
            isinstance(word, str) and re.search(r"\w", word) for word in value
        )
    elif kind == NUMBER:
        good = isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0
    else:
        good = isinstance(value, str) and value in CODES.split("|")
    if not good:
        raise ConfigError(f"{where} must be {kind}")


def load_companies(path=None):
    path = resolve(path, "companies.toml")
    return parse_companies(_read_toml(path, "companies.example.toml"), path.name)


def parse_companies(data, file_name):
    entries = data.get("company", [])
    if set(data) - {"company"} or not isinstance(entries, list):
        raise ConfigError(f"{file_name}: use only [[company]] entries")
    companies, names, feeds = [], set(), set()
    for number, entry in enumerate(entries, start=1):
        try:
            company = Company(**entry)
            check_company(company)
        except (TypeError, ConfigError) as error:
            raise ConfigError(f"{file_name}: company number {number}: {error}") from None
        if company.name.casefold() in names or company.feed_key() in feeds:
            raise ConfigError(f"{file_name}: '{company.name}' is in the file twice")
        names.add(company.name.casefold())
        feeds.add(company.feed_key())
        companies.append(company)
    return companies


def check_company(company):
    """Raise ConfigError unless every value is safe to use in a web address."""
    if not isinstance(company.name, str) or not company.name.strip():
        raise ConfigError("name is missing")
    if company.system not in SYSTEMS:
        raise ConfigError(f"system must be one of: {', '.join(SYSTEMS)}")
    if company.system == "workday":
        rules = {"host": net.WORKDAY_HOST, "tenant": WORKDAY_NAME, "site": WORKDAY_NAME}
    else:
        rules = {"slug": SLUG}
    for name in ("slug", "host", "tenant", "site"):
        value = getattr(company, name)
        if name not in rules and value:
            raise ConfigError(f"{name} is not used for {company.system}")
        if name in rules and not (isinstance(value, str) and rules[name].fullmatch(value)):
            raise ConfigError(f"{name} is missing or has characters that are not allowed")
    _check(company.tags, WORDS, "tags")
    _check(company.search, WORDS, "search")


def add_company(company, path=None):
    """Append an entry. Nothing that is already in the file changes."""
    path = resolve(path, "companies.toml")
    old = path.read_bytes()
    lines = ["", "[[company]]"]
    for name in ("name", "system", "slug", "host", "tenant", "site"):
        if getattr(company, name):
            # For the characters allowed here, JSON and TOML strings are the same.
            lines.append(f"{name} = {json.dumps(getattr(company, name))}")
    line_end = "\r\n" if b"\r\n" in old else "\n"
    start = "" if not old or old.endswith(b"\n") else line_end
    new = (start + line_end.join(lines) + line_end).encode("utf-8")

    # Check the result before touching the file.
    try:
        parse_companies(tomllib.loads((old + new).decode("utf-8-sig")), path.name)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path.name}: cannot add an entry: {error}") from None
    with path.open("ab") as file:
        file.write(new)


def _read_toml(path, example_name):
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except FileNotFoundError:
        raise ConfigError(
            f"{path} does not exist. Copy the example, then edit the copy:\n"
            f'  copy "{REPO / example_name}" "{path}"'
        ) from None
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"cannot read {path}: {error}") from None
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path.name} is not valid TOML: {error}") from None
