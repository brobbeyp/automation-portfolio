"""A fake internet: a local server, made-up names and addresses, and a fake clock."""

import socket
import ssl
import threading
import time
from pathlib import Path

from page_reader.fetch import Fetcher, Limits
from page_reader.reader import Reader

DATA = Path(__file__).parent / "data"
IP = "93.184.215.14"  # a public address; tests never connect to it
FAST = Limits(host_gap=0, pages_per_minute=1000)


def answer(body="", status=200, kind="text/html; charset=utf-8", **headers):
    """Bytes of a complete HTTP answer. Header names use _ for -."""
    body = body.encode() if isinstance(body, str) else body
    fields = {"Content-Length": len(body), **({"Content-Type": kind} if kind else {})}
    fields.update({name.replace("_", "-"): value for name, value in headers.items()})
    head = "".join(f"{k}: {v}\r\n" for k, v in fields.items() if v is not None)
    return f"HTTP/1.1 {status} X\r\n{head}\r\n".encode() + body


def redirect(to, status=302):
    return answer("", status, Location=to)


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class FakeWeb:
    """Serves pages keyed by address. robots.txt is a 404 unless given."""

    def __init__(self, pages=None, names=None, limits=FAST, secure=(), **options):
        self.pages = pages or {}
        self.names = names or {}
        self.requests = []  # (address, raw request)
        self.lookups = []
        self.connected = []
        self.refuse = set()
        self.secure = set(secure)  # names to serve over real TLS
        self.listener = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self._serve, daemon=True).start()
        if not secure:
            options.setdefault("tls", PretendTls())
        self.fetcher = Fetcher(limits, resolve=self.resolve, connect=self.connect, **options)
        self.reader = Reader(self.fetcher)

    def close(self):
        self.listener.close()

    def resolve(self, host, port):
        self.lookups.append(host)
        found = self.names.get(host, [IP])
        if isinstance(found, Exception):
            raise found
        return found() if callable(found) else list(found)

    def connect(self, ip, port, timeout):
        self.connected.append((ip, port))
        if ip in self.refuse:
            raise ConnectionRefusedError
        sock = socket.create_connection(self.listener.getsockname(), timeout)
        sock.sendall(b"S" if port == 443 else b"P")  # tells the fake server the port
        return sock

    def urls(self):
        return [url for url, _ in self.requests]

    def _serve(self):
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(sock,), daemon=True).start()

    def _handle(self, sock):
        try:
            with sock:
                scheme = "https" if sock.recv(1) == b"S" else "http"
                if scheme == "https" and self.secure:
                    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    context.load_cert_chain(DATA / "test-only-cert.pem", DATA / "test-only-key.pem")
                    with context.wrap_socket(sock, server_side=True) as safe:
                        self._reply(safe, scheme)
                else:
                    self._reply(sock, scheme)
        except OSError:
            pass  # the reader hung up, as some tests expect

    def _reply(self, sock, scheme):
        raw = b""
        while b"\r\n\r\n" not in raw:
            data = sock.recv(65536)
            if not data:
                return
            raw += data
        text = raw.decode("latin-1")
        path = text.split(" ")[1]
        host = text.split("Host: ")[1].split("\r\n")[0]
        url = f"{scheme}://{host}{path}"
        self.requests.append((url, text))
        page = self.pages.get(url, answer("", 404))
        if callable(page):
            page(sock)
        else:
            sock.sendall(page)


class PretendTls:
    """Stands in for TLS where a test is about something else."""

    def __init__(self, error=None):
        self.error = error
        self.names = []

    def wrap_socket(self, sock, server_hostname):
        self.names.append(server_hostname)
        if self.error:
            raise self.error
        return sock


def drip(sock):
    """One byte at a time, for ever."""
    sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n")
    while True:
        sock.sendall(b"x")
        time.sleep(0.05)
