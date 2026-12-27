"""Decides which web addresses and which network addresses may be used."""

import ipaddress
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit

MAX_URL = 2048


class PageError(Exception):
    """A failure with a short code and one plain sentence for the caller."""

    def __init__(self, code, message, status=None, final_url=None, connecting=False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.final_url = final_url
        self.connecting = connecting  # True if no connection could be set up at all


@dataclass(frozen=True)
class Target:
    """A checked and tidied web address."""

    scheme: str
    host: str  # ASCII name, or an IP address without brackets
    port: int
    path: str  # path and query, ASCII, never empty

    @property
    def host_header(self):
        host = f"[{self.host}]" if ":" in self.host else self.host
        default = 443 if self.scheme == "https" else 80
        return host if self.port == default else f"{host}:{self.port}"

    @property
    def origin(self):
        return f"{self.scheme}://{self.host_header}"

    @property
    def url(self):
        return self.origin + self.path


def _bad(message):
    return PageError("invalid_url", message)


def parse_url(url):
    """Return a Target, or raise PageError('invalid_url')."""
    if not isinstance(url, str) or not url:
        raise _bad("The address is empty.")
    if len(url) > MAX_URL:
        raise _bad("The address is longer than 2,048 characters.")
    # This must come before urlsplit, which silently drops some of these.
    if any(c == "\\" or c.isspace() or unicodedata.category(c) in ("Cc", "Cs") for c in url):
        raise _bad("The address contains spaces, backslashes or control characters.")
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname or ""
    except ValueError:
        raise _bad("The address is not a valid web address.") from None
    if parts.scheme not in ("http", "https"):
        raise _bad("Only http and https addresses can be read.")
    if "@" in parts.netloc:
        raise _bad("Addresses with a user name or password are refused.")
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if port not in (80, 443):
        raise _bad("Only ports 80 and 443 are allowed.")
    host = _check_ipv6(host) if "[" in parts.netloc else _check_name(host)
    path = _tidy_path(parts.path)
    if parts.query:
        path += "?" + parts.query
    return Target(parts.scheme, host, port, quote(path, safe="%/:=&?~+!$,;'@()*[]{}|^`"))


def _check_ipv6(host):
    try:
        if "%" in host:
            raise ValueError
        return str(ipaddress.IPv6Address(host))
    except ValueError:
        raise _bad("The address has an invalid IPv6 host.") from None


def _check_name(host):
    # Python's IDNA rules turn these letters into different names than browsers
    # do, so refuse them rather than open the wrong site.
    if any(c in "\u00df\u1e9e\u03c2" or unicodedata.category(c) == "Cf" for c in host):
        raise _bad("The host name has characters that must be written in their xn-- form.")
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise _bad("The host name is not valid.") from None
    host = host.removesuffix(".")
    if len(host) > 253 or not re.fullmatch(r"[a-z0-9_-]{1,63}(\.[a-z0-9_-]{1,63})*", host):
        raise _bad("The host name is not valid.")
    # A last label that is a number means an IPv4 address. Only the ordinary form
    # is accepted, so 127.1, 0x7f.1 and 2130706433 are refused here.
    if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", host.rsplit(".", 1)[-1]):
        try:
            return str(ipaddress.IPv4Address(host))
        except ValueError:
            raise _bad("The address uses an unusual form of a number address.") from None
    return host


def _tidy_path(path):
    """Resolve '.' and '..' as browsers do, so robots.txt sees the real path."""
    segments = path.split("/")[1:] or [""]
    out = []
    for number, segment in enumerate(segments, 1):
        plain = segment.lower().replace("%2e", ".")
        if plain == ".." and out:
            out.pop()
        if plain not in (".", ".."):
            out.append(segment)
        elif number == len(segments):
            out.append("")
    return "/" + "/".join(out)


def join_redirect(target, location):
    """Turn a Location header into the next Target."""
    try:
        # Headers arrive as Latin-1; many servers really send UTF-8.
        location = location.encode("latin-1").decode("utf-8")
    except UnicodeError:
        pass
    try:
        joined = urljoin(target.url, location.strip(" \t").replace(" ", "%20"))
    except ValueError:
        raise _bad("The site redirected to an invalid address.") from None
    following = parse_url(joined)
    if target.scheme == "https" and following.scheme == "http":
        raise _bad("The site redirected from a secure (https) address to an insecure one.")
    return following


def is_grounding_link(target):
    """The one exception to robots.txt.

    These links come from Google's own search results given to the agent. The
    reader asks only where the link leads and never returns that page itself.
    Nothing but this exact scheme, host, port and path shape qualifies.
    """
    return (
        target.scheme == "https"
        and target.host == "vertexaisearch.cloud.google.com"
        and target.port == 443
        and re.fullmatch(r"/grounding-api-redirect/[A-Za-z0-9_-]+=*", target.path) is not None
    )


_net = ipaddress.ip_network
# Refused in addition to everything the ipaddress module calls non-global.
_EXTRA_V4 = [_net("192.0.0.0/24"), _net("192.88.99.0/24")]
_PUBLIC_V6 = _net("2000::/3")  # the only range used for ordinary public IPv6
_EXTRA_V6 = [
    _net("2001::/23"),  # special uses, including Teredo
    _net("2001:db8::/32"),  # documentation
    _net("2002::/16"),  # 6to4, carries an IPv4 address
    _net("3fff::/20"),  # documentation
]
_MAPPED = _net("::ffff:0:0/96")
_NAT64 = _net("64:ff9b::/96")


def is_public_ip(text):
    """True only for ordinary public internet addresses."""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    if ip.version == 4:
        return (
            ip.is_global
            and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)
            and not any(ip in net for net in _EXTRA_V4)
        )
    if ip.scope_id:
        return False
    # The two IPv6 forms that carry an IPv4 address and occur on normal networks
    # are judged by the address they carry. All other such forms (compatible,
    # translated, 6to4, Teredo, ISATAP, local NAT64) are refused below.
    if ip in _MAPPED or ip in _NAT64:
        return is_public_ip(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)))
    isatap = (int(ip) >> 32) & 0xFDFFFFFF == 0x5EFE
    return (
        ip in _PUBLIC_V6
        and ip.is_global
        and not isatap
        and not any(ip in net for net in _EXTRA_V6)
    )
