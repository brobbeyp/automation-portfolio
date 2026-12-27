"""Understand careers and posting URLs, and check if a posting is still listed."""

import re
from urllib.parse import quote as url_quote
from urllib.parse import unquote, urlsplit

from job_finder import config, net, sources

OPEN, NOT_LISTED, UNKNOWN = "open", "not listed", "unknown"

BOARD_HOSTS = {
    "boards.greenhouse.io": "greenhouse",
    "job-boards.greenhouse.io": "greenhouse",
    net.GREENHOUSE_HOST: "greenhouse",
    "jobs.ashbyhq.com": "ashby",
    "jobs.lever.co": "lever",
}
LANGUAGE = re.compile(r"[a-z]{2}-[A-Z]{2}")  # "en-US" at the start of a Workday path


UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
JOB_ID = {"greenhouse": re.compile(r"[0-9]+"), "ashby": UUID, "lever": UUID}


class LinkError(Exception):
    """The URL is not one this tool can read."""


def parse_url(url):
    """Return (Company, job id). The id is "" for a careers page."""
    try:
        # A URL copied from a sentence can end in ")" or ".".
        parts = urlsplit(url.strip().rstrip(".,;:!?)]}>'\""))
        host, port = parts.hostname or "", parts.port
    except ValueError:
        raise LinkError("this is not a valid URL") from None
    if parts.scheme != "https" or port is not None or "@" in parts.netloc:
        raise LinkError("the URL must start with https:// and have no port or user name")
    path = [unquote(part) for part in parts.path.split("/") if part]

    if net.WORKDAY_HOST.fullmatch(host):
        company, job_id = _parse_workday(host, path)
    elif host in BOARD_HOSTS:
        company, job_id = _parse_board(BOARD_HOSTS[host], host, path)
    else:
        raise LinkError("only Greenhouse, Ashby, Lever and Workday URLs are supported")
    try:
        config.check_company(company)
    except config.ConfigError as error:
        raise LinkError(f"cannot read the company from this URL: {error}") from None
    return company, job_id


def _parse_board(system, host, path):
    if host == net.GREENHOUSE_HOST:  # /v1/boards/{slug}/jobs/{id}
        path = path[2:] if path[:2] == ["v1", "boards"] else []
    if not path or path[0] == "embed":
        raise LinkError("the URL does not name a company")
    company = sources.Company(name=path[0], system=system, slug=path[0])
    if system == "greenhouse":  # /{slug}/jobs/{id}
        path = path[:1] + path[2:] if path[1:2] == ["jobs"] else path[:1]
    return company, path[1] if len(path) > 1 else ""


def _parse_workday(host, path):
    if path and LANGUAGE.fullmatch(path[0]):
        path = path[1:]
    if not path:
        raise LinkError("the URL does not name a Workday careers site")
    tenant = host.split(".")[0]
    company = sources.Company(name=tenant, system="workday", host=host, tenant=tenant, site=path[0])
    rest = path[1:]
    if "apply" in rest:
        rest = rest[:rest.index("apply")]
    if rest[:1] == ["details"]:  # another form of the same address
        rest[0] = "job"
    job_id = "/" + "/".join(rest)
    return company, job_id if sources.is_workday_path(job_id) else ""


def check(url):
    """Return (answer, explanation, True if the URL itself was the problem).

    "not listed" is only used when the company's feed itself answered.
    """
    try:
        company, job_id = parse_url(url)
    except LinkError as error:
        return UNKNOWN, str(error), True
    if not job_id:
        return UNKNOWN, "this URL is not a single job posting", True
    if company.system in JOB_ID and not JOB_ID[company.system].fullmatch(job_id):
        return UNKNOWN, f"'{job_id}' does not look like a {company.system} job id", True
    try:
        if company.system == "workday":
            return *_check_workday(company, job_id), False
        jobs = sources.raw_jobs(company, net.fetch_json(sources.list_url(company, details=False)))
    except net.FetchError as error:
        return UNKNOWN, f"could not read the company feed: {error}", False
    ids = {str(job.get("id")).lower() if isinstance(job, dict) else "" for job in jobs}
    if job_id.lower() in ids:
        return OPEN, "the job is in the company's feed right now", False
    if not all(JOB_ID[company.system].fullmatch(other) for other in ids):
        return UNKNOWN, "the feed has jobs without a readable id, so this one may be there", False
    return NOT_LISTED, f"the company's feed works and does not contain job {job_id}", False


def _check_workday(company, job_id):
    try:
        data = net.fetch_json(sources.workday_api(company) + url_quote(job_id, safe="/"))
    except net.FetchError as error:
        if error.status != 404:
            raise
        sources.count_jobs(company)  # raises if the whole site is the problem
        return NOT_LISTED, "the company's feed works and does not have this job"
    info = data.get("jobPostingInfo") if isinstance(data, dict) else None
    if not isinstance(info, dict) or not info.get("title"):
        raise net.FetchError("the answer does not look like a job posting")
    if info.get("posted") is False:
        return NOT_LISTED, "the feed says this job is not posted"
    if info.get("canApply") is False:
        return OPEN, "listed, but the feed says it does not accept applications"
    return OPEN, "the job is in the company's feed right now"
