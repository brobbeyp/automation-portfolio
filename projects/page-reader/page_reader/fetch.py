"""Downloads one page over checked connections, within strict limits."""

import contextlib
import http.client
import io
import ipaddress
import socket
import ssl
import threading
import time
import zlib
from dataclasses import dataclass

from page_reader import robots
from page_reader.addresses import (
    PageError,
    is_grounding_link,
    is_public_ip,
    join_redirect,
    parse_url,
)

USER_AGENT = "PageReader/1.0 (read-only; run by a person's AI assistant)"
REDIRECTS = (301, 302, 303, 307, 308)
CHUNK = 65536


@dataclass(frozen=True)
class Limits:
    seconds: float = 20  # for one whole call
    connect_seconds: float = 5  # for one network address, so the next can be tried
    body_bytes: int = 5_000_000  # received, and separately after decompression
    robots_bytes: int = 500_000
    redirects: int = 5
    pages_per_minute: int = 20
    host_gap: float = 1  # seconds between requests to one host
    robots_seconds: float = 3600
    robots_failure_seconds: float = 60


class Deadline:
    def __init__(self, seconds, clock):
        self.clock = clock
        self.end = clock() + seconds

    def remaining(self):
        """Seconds left; raises when there are none."""
        left = self.end - self.clock()
        if left <= 0:
            raise PageError("timeout", "Reading the page took too long.")
        return left


class RateLimiter:
    """Spaces requests out. Slots are booked under a lock, then waited for."""

    def __init__(self, limits, clock, sleep):
        self.limits, self.clock, self.sleep = limits, clock, sleep
        self.lock = threading.Lock()
        self.pages = []
        self.hosts = {}

    def wait(self, host, deadline, is_page):
        with self.lock:
            now = self.clock()
            self.pages = sorted(t for t in self.pages if t > now - 60)
            self.hosts = {h: t for h, t in self.hosts.items() if t > now - 60}
            start = max(now, self.hosts.get(host, now - 60) + self.limits.host_gap)
            if is_page and len(self.pages) >= self.limits.pages_per_minute:
                start = max(start, self.pages[-self.limits.pages_per_minute] + 60)
            if start - now > 0 and start - now >= deadline.remaining():
                raise PageError(
                    "rate_limited_here",
                    "This reader has made too many requests; try again in a minute.",
                )
            self.hosts[host] = start
            if is_page:
                self.pages.append(start)
        if start > now:
            self.sleep(start - now)


class _LimitedInput(io.RawIOBase):
    """Reads a socket; every single read obeys the deadline and the byte limit."""

    def __init__(self, sock, deadline, max_bytes):
        self.sock, self.deadline, self.left = sock, deadline, max_bytes

    def readable(self):
        return True

    def readinto(self, buffer):
        self.sock.settimeout(self.deadline.remaining())
        count = self.sock.recv_into(buffer)
        self.left -= count
        if self.left < 0:
            raise PageError("too_large", "The page is larger than the size limit.")
        return count

    def makefile(self, mode):  # what http.client asks a socket for
        return io.BufferedReader(self, CHUNK)


class _Inflater:
    """Undoes gzip or deflate, never producing more than the limit."""

    def __init__(self, encoding, limit, deadline):
        self.gzip = encoding == "gzip"
        self.limit, self.deadline = limit, deadline
        self.stream = None
        self.out = bytearray()

    def feed(self, data):
        if self.stream is None:
            bits = 31
            if not self.gzip:
                # "deflate" should have a zlib header, but some servers omit it.
                wrapped = data[0] & 15 == 8 and int.from_bytes(data[:2]) % 31 == 0
                bits = 15 if wrapped else -15
            self.stream = zlib.decompressobj(bits)
        while data:
            self.deadline.remaining()
            if self.stream.eof:
                # gzip may hold several members; anything else is padding.
                if not (self.gzip and data[0] == 0x1F):
                    return
                self.stream = zlib.decompressobj(31)
            self.out += self.stream.decompress(data, self.limit + 1 - len(self.out))
            if len(self.out) > self.limit:
                raise PageError("too_large", "The page is larger than the size limit.")
            data = self.stream.unused_data if self.stream.eof else self.stream.unconsumed_tail

    def finish(self):
        if self.stream and not self.stream.eof:
            raise zlib.error("cut off")
        return bytes(self.out)


@dataclass
class Page:
    url: str
    status: int
    headers: http.client.HTTPMessage
    body: bytes


def resolve(host, port):
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(item[4][0] for item in found))


def connect(ip, port, timeout):
    # No proxy: this goes straight to the checked address.
    return socket.create_connection((ip, port), timeout)


def default_tls():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # checks certificate and name
    context.load_default_certs()
    return context


class Fetcher:
    """The keyword arguments exist for tests. Nothing a user or agent passes reaches them."""

    def __init__(self, limits=Limits(), resolve=resolve, connect=connect, tls=None,
                 clock=time.monotonic, sleep=time.sleep):
        self.limits = limits
        self.resolve, self.connect, self.tls = resolve, connect, tls
        self.clock = clock
        self.limiter = RateLimiter(limits, clock, sleep)
        self.robots = {}

    def deadline(self):
        return Deadline(self.limits.seconds, self.clock)

    def fetch(self, target, deadline, check_type):
        """Follow redirects to a page. check_type(headers) runs before the body is read."""
        status = None
        try:
            for hop in range(self.limits.redirects + 1):
                status = None
                # See is_grounding_link: a search result link given to the agent.
                # Only as the first address; no page can redirect into the exception.
                grounding = hop == 0 and is_grounding_link(target)
                if not grounding and not self._robots(target, deadline).allows(target.path):
                    raise PageError("robots_disallowed",
                                    "The site's robots.txt does not allow reading this page.")
                with self._request(target, deadline, True, self.limits.body_bytes) as response:
                    status = response.status
                    location = response.headers.get("Location")
                    if status in REDIRECTS and location:
                        target = join_redirect(target, location)
                        continue
                    if grounding and status < 400:
                        raise PageError("http_error", "The search link did not lead to a page.")
                    self._check_status(status)
                    if "challenge" in response.headers.get("cf-mitigated", "").lower():
                        raise PageError("blocked", "The site asked for a check that a person is there.")
                    check_type(response.headers)
                    return Page(target.url, status, response.headers, response.body())
            raise PageError("too_many_redirects", "The site redirected too many times.")
        except PageError as error:
            error.final_url = error.final_url or target.url
            error.status = error.status or status
            raise

    @staticmethod
    def _check_status(status):
        if status in (401, 403, 429, 451):
            raise PageError("blocked", f"The site refused to show the page (status {status}).")
        if status in (404, 410):
            raise PageError("not_found", f"The page does not exist (status {status}).")
        if not 200 <= status < 300:
            raise PageError("http_error", f"The site answered with an error (status {status}).")

    # robots.txt

    def _robots(self, target, deadline):
        rules, expires = self.robots.get(target.origin, (None, 0))
        if rules is None or self.clock() >= expires:
            rules, seconds = self._load_robots(target.origin, deadline)
            now = self.clock()
            self.robots = {o: r for o, r in self.robots.items() if r[1] > now}
            self.robots[target.origin] = (rules, now + seconds)
        return rules

    def _load_robots(self, origin, deadline):
        """Return (rules, seconds to remember them). Unreadable rules mean 'no'."""
        target = parse_url(origin + "/robots.txt")
        failed = robots.DISALLOW_ALL, self.limits.robots_failure_seconds
        for hop in range(self.limits.redirects + 1):
            try:
                with self._request(target, deadline, False, self.limits.body_bytes) as response:
                    location = response.headers.get("Location")
                    if response.status in REDIRECTS and location:
                        target = join_redirect(target, location)
                        continue
                    if 400 <= response.status < 500:
                        return robots.ALLOW_ALL, self.limits.robots_seconds
                    if not 200 <= response.status < 300:
                        return failed
                    text = response.body(self.limits.robots_bytes).decode("utf-8", "replace")
                    return robots.parse(text), self.limits.robots_seconds
            except PageError as error:
                # If the site itself cannot be reached, say that, not "robots".
                if error.code in ("timeout", "rate_limited_here") or (hop == 0 and error.connecting):
                    raise
                return failed
        return failed

    # one request

    def _request(self, target, deadline, is_page, max_bytes):
        self.limiter.wait(target.host, deadline, is_page)
        sock = self._open(target, deadline)
        try:
            return _Response(sock, target, deadline, max_bytes)
        except BaseException:
            sock.close()
            raise

    def _open(self, target, deadline):
        """Look the name up once, check every answer, connect to a checked address."""
        addresses = self._lookup(target, deadline)
        if not all(is_public_ip(ip) for ip in addresses):
            raise PageError("private_address",
                            "The address leads to a private or special network, which is refused.",
                            connecting=True)
        for ip in addresses:
            timeout = min(deadline.remaining(), self.limits.connect_seconds)
            try:
                sock = self.connect(ip, target.port, timeout)
            except OSError:
                continue
            return self._secure(sock, target, deadline) if target.scheme == "https" else sock
        deadline.remaining()
        raise PageError("connection_failed", "Could not connect to the site.", connecting=True)

    def _lookup(self, target, deadline):
        try:
            return [str(ipaddress.ip_address(target.host))]
        except ValueError:
            pass
        answer = []

        def work():
            try:
                answer.append(self.resolve(target.host, target.port))
            except (OSError, UnicodeError):
                answer.append([])

        # A name lookup cannot be interrupted, so it runs aside and is abandoned if late.
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(deadline.remaining())
        if thread.is_alive():
            raise PageError("timeout", "Looking up the site's name took too long.")
        if not answer or not answer[0]:
            raise PageError("dns_failed", "The site's name could not be found.", connecting=True)
        return answer[0]

    def _secure(self, sock, target, deadline):
        try:
            if self.tls is None:
                self.tls = default_tls()
            sock.settimeout(deadline.remaining())
            return self.tls.wrap_socket(sock, server_hostname=target.host)
        except TimeoutError:
            sock.close()
            raise PageError("timeout", "Setting up a secure connection took too long.") from None
        except (ssl.SSLError, ssl.CertificateError):
            sock.close()
            raise PageError("tls_failed", "The site's secure connection could not be verified.",
                            connecting=True) from None
        except OSError:
            sock.close()
            raise PageError("connection_failed", "The site closed the connection.",
                            connecting=True) from None
        except BaseException:
            sock.close()
            raise


class _Response:
    """One sent request and its answer. Use with 'with' so the socket is closed."""

    def __init__(self, sock, target, deadline, max_bytes):
        self.sock, self.deadline, self.max_bytes = sock, deadline, max_bytes
        request = (
            f"GET {target.path} HTTP/1.1\r\n"
            f"Host: {target.host_header}\r\n"
            f"User-Agent: {USER_AGENT}\r\n"
            "Accept: text/html, application/xhtml+xml, text/*;q=0.9, application/json;q=0.9, "
            "application/xml;q=0.9, */*;q=0.1\r\n"
            "Accept-Encoding: gzip, deflate\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        with _network_errors():
            sock.settimeout(deadline.remaining())
            sock.sendall(request)
            self.answer = http.client.HTTPResponse(
                _LimitedInput(sock, deadline, max_bytes), method="GET")
            try:
                self.answer.begin()
            except BaseException:
                self._close_answer()
                raise
        self.status = self.answer.status
        self.headers = self.answer.headers

    def body(self, cut_at=None):
        """The decompressed body. With cut_at, return only that many first bytes."""
        encoding = self.headers.get("Content-Encoding", "").strip().lower().removeprefix("x-")
        if encoding not in ("", "identity", "gzip", "deflate"):
            raise PageError("unsupported_type", "The page uses an unknown kind of compression.")
        plain = encoding in ("", "identity")
        inflater = None if plain else _Inflater(encoding, self.max_bytes, self.deadline)
        out = bytearray()
        with _network_errors():
            while chunk := self.answer.read(CHUNK):
                self.deadline.remaining()
                if plain:
                    out += chunk
                else:
                    inflater.feed(chunk)
                    out = inflater.out
                if cut_at is not None and len(out) >= cut_at:
                    return bytes(out[:cut_at])
            if self.answer.length:  # fewer bytes came than were announced
                raise http.client.IncompleteRead(b"")
            return bytes(out) if plain else inflater.finish()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._close_answer()
        self.sock.close()

    def _close_answer(self):
        with contextlib.suppress(ValueError):  # http.client objects if it is half closed
            self.answer.close()


class _network_errors:
    """Turns low-level errors into plain failures."""

    def __enter__(self):
        return self

    def __exit__(self, kind, error, _):
        if kind is None or isinstance(error, PageError):
            return
        if isinstance(error, TimeoutError):
            raise PageError("timeout", "Reading the page took too long.") from None
        if isinstance(error, (OSError, http.client.HTTPException, ValueError, zlib.error)):
            raise PageError("connection_failed",
                            "The connection broke or the site sent a damaged answer.") from None
