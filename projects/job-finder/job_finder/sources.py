"""The four job systems: read a company's feed and turn it into Job objects."""

import html
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from urllib.parse import quote as url_quote

from job_finder import net, places
from job_finder.pay import Pay, parse_pay
from job_finder.text import clean_block, clean_line

SYSTEMS = ("greenhouse", "ashby", "lever", "workday")

WORKDAY_PAGE_SIZE = 20  # Workday answers HTTP 400 to anything larger
WORKDAY_MAX_PAGES = 5  # per search term
WORKDAY_MAX_DETAILS = 60  # per company
WORKDAY_PAUSE = 3  # seconds between requests; Workday answers 429 to fast ones
MAX_FAILURES_IN_A_ROW = 3  # then stop asking for single postings


@dataclass
class Company:
    name: str
    system: str
    slug: str = ""
    host: str = ""  # Workday only, like tenant and site
    tenant: str = ""
    site: str = ""
    tags: list = field(default_factory=list)
    search: list = field(default_factory=list)

    def feed_key(self):
        """Two entries with the same key read the same feed."""
        parts = (self.system, self.slug, self.host, self.tenant, self.site)
        return tuple(part.casefold() for part in parts)


@dataclass
class Job:
    company: str
    system: str
    id: str
    title: str
    url: str
    locations: list
    workplace: str = ""  # "remote", "hybrid", "onsite" or "" when not stated
    description: str = ""
    pay: list = field(default_factory=list)  # from the feed's own pay fields
    posted: str = ""  # YYYY-MM-DD, or "" when not stated
    problems: list = field(default_factory=list)  # reasons the data is incomplete
    countries: dict = field(default_factory=dict)  # location -> the feed's own country field
    pay_note: str = ""  # why there is no pay, if it is not simply missing


@dataclass
class Feed:
    jobs: list
    in_feed: int  # how many the feed says it has; see `searched`
    skipped: int = 0  # jobs that could not be read
    warnings: list = field(default_factory=list)
    incomplete: bool = False  # part of the feed failed
    searched: bool = False  # in_feed counts only the hits of the largest search


def read_feed(company, search_terms=(), wants_details=lambda title: True):
    """Read one company's jobs. Raises net.FetchError if the feed fails.

    The last two arguments are for Workday, where every description costs a
    request: only titles accepted by `wants_details` are looked up.
    """
    if company.system == "workday":
        return _read_workday(company, search_terms or [""], wants_details)
    data = net.fetch_json(list_url(company))
    parse = {"greenhouse": parse_greenhouse, "ashby": parse_ashby, "lever": parse_lever}
    return _parse_all(raw_jobs(company, data), parse[company.system], company)


def count_jobs(company):
    """How many jobs the feed has now. Raises net.FetchError if it fails."""
    if company.system == "workday":
        return _workday_page(company, "", 0)[1]
    return len(raw_jobs(company, net.fetch_json(list_url(company, details=False))))


def list_url(company, details=True):
    slug = url_quote(company.slug, safe="")
    if company.system == "greenhouse":
        content = "?content=true" if details else ""
        return f"https://{net.GREENHOUSE_HOST}/v1/boards/{slug}/jobs{content}"
    if company.system == "ashby":
        return f"https://{net.ASHBY_HOST}/posting-api/job-board/{slug}?includeCompensation=true"
    return f"https://{net.LEVER_HOST}/v0/postings/{slug}?mode=json"


def raw_jobs(company, data):
    """The list of listed jobs, exactly as the feed sent them."""
    jobs = data if company.system == "lever" else _dict(data).get("jobs")
    if not isinstance(jobs, list):
        raise net.FetchError("the answer does not look like a job feed")
    if company.system == "ashby":
        jobs = [job for job in jobs if _dict(job).get("isListed") is not False]
    return jobs


def _parse_all(items, parse, company):
    feed = Feed(jobs=[], in_feed=len(items))
    for item in items:
        try:
            feed.jobs.append(parse(item, company))
        except (KeyError, TypeError, ValueError, AttributeError):
            feed.skipped += 1
    _check_skipped(feed)
    return feed


def _check_skipped(feed):
    """A feed that cannot be read must not look like a feed without jobs."""
    if feed.skipped and not feed.jobs:
        raise net.FetchError(f"none of the {feed.skipped} jobs in the feed could be read")
    if feed.skipped:
        feed.incomplete = True


# --- Greenhouse, Ashby, Lever ---

def parse_greenhouse(item, company):
    # `content` is HTML that was escaped once more, so unescape it first.
    content = item.get("content")
    content = html.unescape(content) if isinstance(content, str) else ""
    return Job(
        company=company.name, system="greenhouse",
        id=_required(item, "id"), title=_required(item, "title"),
        url=_web_link(item.get("absolute_url")),
        locations=places.split_locations(clean_line(_dict(item.get("location")).get("name"))),
        description=clean_block(content),
        posted=_day(item.get("first_published")),
    )


def fetch_greenhouse_pay(job, company):
    """Ask for one job's pay fields, which the list does not contain."""
    slug = url_quote(company.slug, safe="")
    url = (f"https://{net.GREENHOUSE_HOST}/v1/boards/{slug}/jobs/{url_quote(job.id, safe='')}"
           "?pay_transparency=true")
    ranges = _list(_dict(net.fetch_json(url)).get("pay_input_ranges"))
    pays = []
    for item in map(_dict, ranges):
        low, high = _amount(item.get("min_cents")), _amount(item.get("max_cents"))
        if low is None or high is None:
            continue
        title = clean_line(item.get("title"))
        pays.append(_field_pay(low / 100, high / 100, item.get("currency_type"), title,
                               f'pay_input_ranges "{title}"'))
    if ranges and not pays:
        job.pay_note = "pay unclear: the feed has pay_input_ranges that could not be read"
    return pays


def parse_ashby(item, company):
    address = _dict(_dict(item.get("address")).get("postalAddress"))
    named = [(clean_line(item.get("location")), clean_line(address.get("addressCountry")))]
    for second in map(_dict, _list(item.get("secondaryLocations"))):
        address = _dict(second.get("address"))
        address = _dict(address.get("postalAddress")) or address
        named.append((clean_line(second.get("location")), clean_line(address.get("addressCountry"))))
    locations, countries = _with_countries(named)

    # isRemote can be true for a hybrid job, so workplaceType wins.
    workplace = _workplace(item.get("workplaceType"))
    if not workplace and item.get("isRemote") is True:
        workplace = "remote"

    compensation = _dict(item.get("compensation"))
    pay, pay_note = [], ""
    for name in ("scrapeableCompensationSalarySummary", "compensationTierSummary"):
        summary = clean_line(compensation.get(name))
        pay = pay or parse_pay(summary)
        if re.search(r"\d", summary):
            pay_note = f'pay unclear, cannot read the range: "{summary[:100]}"'
    return Job(
        company=company.name, system="ashby",
        id=_required(item, "id"), title=_required(item, "title"),
        url=_web_link(item.get("jobUrl")),
        locations=locations, countries=countries,
        workplace=workplace, pay=pay, pay_note=pay_note,
        description=clean_block(item.get("descriptionPlain") or item.get("descriptionHtml")),
        posted=_day(item.get("publishedAt")),
    )


def parse_lever(item, company):
    categories = _dict(item.get("categories"))
    names = [clean_line(name) for name in
             [categories.get("location"), *_list(categories.get("allLocations"))]]
    locations = list(dict.fromkeys(name for name in names if name))
    country, countries, problems = clean_line(item.get("country")), {}, []
    if len(locations) <= 1:  # the country belongs to the job, not to each location
        locations, countries = _with_countries([("".join(locations), country)])
    else:
        problems = _country_problems(locations, country)

    # The requirements are in `lists`, not in the description.
    parts = [clean_block(item.get("descriptionPlain"))]
    for section in map(_dict, _list(item.get("lists"))):
        parts += [clean_line(section.get("text")), clean_block(section.get("content"))]
    parts.append(clean_block(item.get("additionalPlain")))

    salary, pay, pay_note = _dict(item.get("salaryRange")), [], ""
    low, high = _amount(salary.get("min")), _amount(salary.get("max"))
    if low is not None and high is not None:
        pay = [_field_pay(low, high, salary.get("currency"), clean_line(salary.get("interval")),
                          "salaryRange")]
    elif salary:
        pay_note = "pay unclear: the feed has a salaryRange that could not be read"
    return Job(
        company=company.name, system="lever",
        id=_required(item, "id"), title=_required(item, "text"),
        url=_web_link(item.get("hostedUrl")),
        locations=locations, countries=countries, problems=problems,
        workplace=_workplace(item.get("workplaceType")), pay=pay, pay_note=pay_note,
        description="\n".join(part for part in parts if part),
        posted=_day(item.get("createdAt")),
    )


# --- Workday ---

def workday_api(company):
    return f"https://{company.host}/wday/cxs/{company.tenant}/{company.site}"


def _workday_page(company, term, offset):
    """Return (postings, total). `total` is only right when offset is 0."""
    body = {"appliedFacets": {}, "limit": WORKDAY_PAGE_SIZE, "offset": offset, "searchText": term}
    data = _dict(net.fetch_json(f"{workday_api(company)}/jobs", body))
    postings, total = data.get("jobPostings"), data.get("total")
    if not isinstance(postings, list) or not isinstance(total, int):
        raise net.FetchError("the answer does not look like a job feed")
    return postings, total


def _read_workday(company, terms, wants_details):
    feed = Feed(jobs=[], in_feed=0, searched=any(terms))
    postings, last_error = {}, None
    for term in terms:
        try:
            items = _workday_search(company, term, feed)
        except net.FetchError as error:
            last_error = error
            feed.warnings.append(f"{_label(term)} failed: {error}")
            feed.incomplete = True
            continue
        for item in items:
            path = _dict(item).get("externalPath")
            if is_workday_path(path):
                postings.setdefault(path, item)  # two searches can find the same job
            else:
                feed.skipped += 1
    if last_error and not postings:
        raise last_error

    for item in postings.values():
        try:
            feed.jobs.append(parse_workday_posting(item, company))
        except (KeyError, TypeError, ValueError, AttributeError):
            feed.skipped += 1
    _check_skipped(feed)
    _add_workday_details(feed, company, wants_details)
    return feed


def _workday_search(company, term, feed):
    """Read the pages for one search term. Notes on `feed` what was cut short."""
    items, total = _workday_page(company, term, 0)
    feed.in_feed = max(feed.in_feed, total)
    for page in range(1, WORKDAY_MAX_PAGES):
        offset = page * WORKDAY_PAGE_SIZE
        if offset >= total:
            return items
        time.sleep(WORKDAY_PAUSE)
        try:
            more, _ = _workday_page(company, term, offset)
        except net.FetchError as error:
            feed.warnings.append(f"{_label(term)}: page {page + 1} failed ({error}); "
                                 f"read {len(items)} of {total} jobs")
            feed.incomplete = True
            return items
        if not more:
            feed.warnings.append(f"{_label(term)}: page {page + 1} was empty; "
                                 f"read {len(items)} of {total} jobs")
            feed.incomplete = True
            return items
        items = items + more
    if total > WORKDAY_MAX_PAGES * WORKDAY_PAGE_SIZE:
        feed.warnings.append(f"{_label(term)}: read only the first {len(items)} of {total} "
                             "jobs (page cap)")
    return items


def _label(term):
    return f'search "{term}"' if term else "list of all jobs"


def _add_workday_details(feed, company, wants_details):
    wanted = [job for job in feed.jobs if wants_details(job.title)]
    failures, failed_total, closed = 0, 0, 0
    for number, job in enumerate(wanted):
        if number >= WORKDAY_MAX_DETAILS or failures >= MAX_FAILURES_IN_A_ROW:
            job.problems.append("details not read")
            continue
        time.sleep(WORKDAY_PAUSE)
        try:
            data = net.fetch_json(workday_api(company) + url_quote(job.id, safe="/%"))
            add_workday_detail(job, data)
            failures = 0
        except net.FetchError as error:
            if error.status == 404:  # closed since the list was read
                feed.jobs.remove(job)
                closed += 1
                continue
            job.problems.append(f"details not read: {error}")
            failures += 1
            failed_total += 1
    if len(wanted) > WORKDAY_MAX_DETAILS:
        feed.warnings.append(f"read details for at most {WORKDAY_MAX_DETAILS} of {len(wanted)} "
                             "jobs with a fitting title (detail cap)")
    if closed and closed == min(len(wanted), WORKDAY_MAX_DETAILS):
        feed.warnings.append(f"all {closed} job pages answered HTTP 404, so none could be read")
        feed.incomplete = True
    elif closed:
        feed.warnings.append(f"{closed} jobs closed while the feed was read")
    if failed_total:
        stopped = "; stopped asking" if failures >= MAX_FAILURES_IN_A_ROW else ""
        feed.warnings.append(f"details failed for {failed_total} jobs{stopped}")
        feed.incomplete = True


def is_workday_path(path):
    return (isinstance(path, str) and ".." not in path
            and bool(re.fullmatch(r"/job(?:/[^/?#\\\s\x00-\x1f]+){1,3}", path)))


def parse_workday_posting(item, company):
    path = item["externalPath"]
    return Job(
        company=company.name, system="workday",
        id=path, title=_required(item, "title"),
        url=f"https://{company.host}/{company.site}{url_quote(path, safe='/%')}",
        locations=places.split_locations(clean_line(item.get("locationsText"))),
    )


def add_workday_detail(job, data):
    info = _dict(_dict(data).get("jobPostingInfo"))
    if not info:
        raise net.FetchError("the answer does not look like a job posting")
    country = clean_line(_dict(info.get("country")).get("descriptor"))
    # The country is that of the first location only.
    first, job.countries = _with_countries([(clean_line(info.get("location")), country)])
    others = [name for name in map(clean_line, _list(info.get("additionalLocations"))) if name]
    job.locations = first + others or job.locations
    job.problems += _country_problems(others, country)
    job.description = clean_block(info.get("jobDescription"))
    job.posted = _day(info.get("startDate"))
    if info.get("posted") is False or info.get("canApply") is False:
        job.problems.append("the feed says this job does not accept applications")


# --- Countries ---

def _with_countries(named):
    """Turn (location, country) pairs into the locations to show, and a dict
    from each of those to its country for the filter."""
    countries = {places.with_country(name, country): country for name, country in named}
    countries.pop("", None)
    return list(countries), countries


def _country_problems(locations, country):
    """One country for a job with several places: "CA" may then be Canada."""
    if not country or places.country_of("", country) == "us":
        return []
    if any(places.US.search(name) for name in locations):
        return []  # that one is stated, not guessed from a state
    if not any(places.country_of(name) == "us" for name in locations):
        return []
    return [f'the feed gives the country as "{places.country_name(country)}"']


# --- Small helpers for data that may have the wrong shape ---

def _dict(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _required(item, key):
    value = clean_line(item[key])
    if not value:
        raise ValueError(f"{key} is empty")
    return value


def _web_link(value):
    link = clean_line(value)
    return link if re.fullmatch(r"https?://\S+", link) else ""


def _day(value):
    """Turn an ISO date or a time in milliseconds into YYYY-MM-DD, or ""."""
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value / 1000, timezone.utc).date().isoformat()
        return date.fromisoformat(value[:10]).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _amount(value):
    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return float(value) if is_number and 0 < value < 1e12 else None


def _workplace(value):
    word = re.sub(r"[^a-z]", "", value.lower()) if isinstance(value, str) else ""
    return word if word in ("remote", "hybrid", "onsite") else ""


def _field_pay(low, high, currency, interval, field_name):
    """Build Pay from numbers; the period stays "" unless the feed names it."""
    period = ""
    for name, words in {"hour": r"hour", "month": r"month", "week": r"week", "day": r"\bday|daily",
                        "year": r"year|annual"}.items():
        if re.search(words, interval, re.I):
            period = name
            break
    currency = clean_line(currency).upper() or "(currency not stated)"
    text = f"{field_name}: {low:,.0f}-{high:,.0f} {currency} {interval}".strip()
    return Pay(low, high, currency, period, text)
