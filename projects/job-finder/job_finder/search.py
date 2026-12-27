"""Search all companies at once and sort the results."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone

from job_finder import filters, net, sources

COMPANIES_AT_ONCE = 6
MAX_PAY_LOOKUPS = 60  # per company


@dataclass
class Result:
    job: sources.Job
    decision: filters.Decision
    fetched_at: str


@dataclass
class CompanyReport:
    company: sources.Company
    status: str = "ok"  # "ok", "partial" or "failed"
    error: str = ""
    in_feed: int = 0
    searched: bool = False  # in_feed is a count of search hits, not of the whole feed
    skipped: int = 0
    warnings: list = field(default_factory=list)
    results: list = field(default_factory=list)


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def for_each_company(work, companies):
    """Run work(company) for several companies at once; keep their order."""
    with ThreadPoolExecutor(max_workers=COMPANIES_AT_ONCE) as pool:
        return list(pool.map(work, companies))


def search(companies, profile):
    """Return one CompanyReport per company. A failure never stops the others."""
    return for_each_company(lambda company: search_company(company, profile), companies)


def search_company(company, profile):
    report = CompanyReport(company)
    try:
        feed = sources.read_feed(
            company,
            search_terms=company.search or profile.workday_search,
            wants_details=lambda title: not filters.title_rejections(title, profile),
        )
        report.in_feed, report.skipped = feed.in_feed, feed.skipped
        report.searched = feed.searched
        report.warnings = feed.warnings
        report.status = "partial" if feed.incomplete else "ok"
        fetched_at = now()
        report.results = [Result(job, filters.decide(job, profile), fetched_at)
                          for job in feed.jobs]
        if company.system == "greenhouse":
            _look_up_missing_pay(report, profile)
    except net.FetchError as error:
        report.status, report.error = "failed", _explain(error)
    except Exception as error:  # a bug for one company must not hide the others
        report.status = "failed"
        report.error = f"unexpected problem: {type(error).__name__}: {error}"
        report.results = []
    return report


def _look_up_missing_pay(report, profile):
    """Greenhouse keeps some pay ranges out of the list; ask job by job."""
    wanted = [result for result in report.results
              if result.decision.status != filters.REJECTED and not result.decision.pay]
    failures, stopped = 0, False
    for number, result in enumerate(wanted):
        if stopped or number >= MAX_PAY_LOOKUPS:
            result.job.pay_note = "pay unknown: not in the text, and the feed's pay field was not read"
        else:
            try:
                result.job.pay = sources.fetch_greenhouse_pay(result.job, report.company)
            except net.FetchError as error:
                result.job.pay_note = f"pay unknown: pay lookup failed: {error}"
                failures += 1
                stopped = failures >= sources.MAX_FAILURES_IN_A_ROW
        result.decision = filters.decide(result.job, profile)
    if len(wanted) > MAX_PAY_LOOKUPS:
        report.warnings.append(f"looked up pay for only {MAX_PAY_LOOKUPS} of {len(wanted)} jobs "
                               "without a stated range (pay lookup cap)")
    if failures:
        report.warnings.append(f"pay lookup failed for {failures} jobs"
                               + ("; stopped asking" if stopped else ""))
        report.status = "partial"


def _explain(error):
    if error.status == 404:
        return "HTTP 404: this company feed does not exist (check the entry)"
    return str(error)


def test_company(company):
    """Return (company, number of jobs or None, error)."""
    try:
        return company, sources.count_jobs(company), ""
    except net.FetchError as error:
        return company, None, _explain(error)


def sort_results(reports):
    """MATCH, REVIEW, REJECTED; then highest weight; then newest."""
    order = [filters.MATCH, filters.REVIEW, filters.REJECTED]
    results = [result for report in reports for result in report.results]
    results.sort(key=lambda result: result.job.posted, reverse=True)  # "" sorts last
    results.sort(key=lambda result: (order.index(result.decision.status),
                                     -result.decision.weight))
    return results
