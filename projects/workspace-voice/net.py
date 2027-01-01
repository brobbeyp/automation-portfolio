"""Web helpers shared across the app: connections that follow no redirect, bounded answers, key-safe codes."""

import http.client
import re
import time
import urllib.request

from diagnostics import redact


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # The redirect is then an error, and the key goes nowhere else


def open_without_redirects(request, timeout):
    return urllib.request.build_opener(NoRedirects).open(request, timeout=timeout)


def connect_without_redirects(url, **options):
    from websockets.asyncio.client import connect  # Here, so app.py can report a missing package

    attempt = connect(url, **options)
    # websockets follows redirects, which would send the key and the conversation to another server
    attempt.process_redirect = lambda error: error
    return attempt


class AnswerTooLarge(ValueError):
    """An answer was larger than the app reads."""


def bounded_read(response, limit, deadline=None):
    """Read an answer, counting what arrives, because Content-Length can be wrong or missing."""
    body = bytearray()
    while piece := response.read1(65536):
        body.extend(piece)
        if len(body) > limit:
            raise AnswerTooLarge("The answer is too large")
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError
    if getattr(response, "length", None):  # read1 does not say that the connection closed early
        raise http.client.IncompleteRead(bytes(body))
    return bytes(body)


def safe_identifier(value, keys=()):
    """Return value if it looks like a code and holds no key, or "" for anything that may be free text."""
    if (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.\[\]-]{1,90}", value)
            and not value.startswith(("sk-", "sess-")) and redact(value, keys) == value):
        return value
    return ""


def saved_keys(config):
    """The keys to keep out of logs."""
    return [config.get("eleven_key"), config.get("openai_key")]
