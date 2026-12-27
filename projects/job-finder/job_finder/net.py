"""All network access. Only https, and only to the four job systems."""

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

GREENHOUSE_HOST = "boards-api.greenhouse.io"
ASHBY_HOST = "api.ashbyhq.com"
LEVER_HOST = "api.lever.co"
FIXED_HOSTS = {GREENHOUSE_HOST, ASHBY_HOST, LEVER_HOST}
WORKDAY_HOST = re.compile(r"[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)?\.myworkdayjobs\.com")

TIMEOUT_SECONDS = 20
MAX_BYTES = 50 * 1024 * 1024
MAX_RETRY_AFTER = 15  # seconds; a longer wait counts as a failure
REQUESTS_PER_HOST = 2

_host_limits = {}
_host_limits_lock = threading.Lock()


class FetchError(Exception):
    """A feed could not be read. `status` is the HTTP status, or None."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def is_allowed_url(url):
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or port is not None or "@" in parts.netloc:
        return False
    return host in FIXED_HOSTS or bool(WORKDAY_HOST.fullmatch(host))


class SameHostRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        same_host = urlsplit(newurl).hostname == urlsplit(req.full_url).hostname
        if not (same_host and is_allowed_url(newurl)):
            raise FetchError("the feed redirected to another site", code)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(SameHostRedirects)


def _open(request):
    """Send one request and return the body. Tests replace this function."""
    with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
        return response.read(MAX_BYTES + 1)


def fetch_json(url, body=None):
    """GET a URL (or POST `body` as JSON) and return the decoded answer."""
    if not is_allowed_url(url):
        raise FetchError("address is not one of the supported job systems")
    headers = {"User-Agent": "job-finder/0.1", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers)

    raw, wait = _try_once(request)
    if wait is not None:
        time.sleep(wait)
        raw, wait = _try_once(request, last_try=True)

    if len(raw) > MAX_BYTES:
        raise FetchError("the answer is larger than 50 MB")
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise FetchError("the answer is not valid JSON") from None


def _try_once(request, last_try=False):
    """Return (body, None), or (None, seconds to wait) if a retry makes sense."""
    try:
        with _host_limit(request.host):
            return _open(request), None
    except urllib.error.HTTPError as error:
        wait = None if last_try else _retry_wait(error)
        error.close()
        if wait is None:
            raise FetchError(f"HTTP {error.code}", error.code) from None
        return None, wait
    except (OSError, http.client.HTTPException) as error:
        reason = getattr(error, "reason", None) or error
        if isinstance(reason, TimeoutError):
            if not last_try:
                return None, 1
            raise FetchError("network error: timed out") from None
        raise FetchError(f"network error: {reason}") from None


def _retry_wait(error):
    """Seconds to wait before one retry, or None for no retry."""
    if error.code != 429 and error.code < 500:
        return None
    retry_after = error.headers.get("Retry-After") if error.headers else None
    if retry_after is None:
        # Workday sends 429 without saying how long to wait.
        return 10 if error.code == 429 else 1
    if retry_after.strip().isdecimal() and int(retry_after) <= MAX_RETRY_AFTER:
        return int(retry_after)
    return None


def _host_limit(host):
    with _host_limits_lock:
        if host not in _host_limits:
            _host_limits[host] = threading.Semaphore(REQUESTS_PER_HOST)
        return _host_limits[host]
