"""The MCP server over the fake web, started by test_server.py as its own process."""

import time

from page_reader.server import main
from tests.support import FakeWeb, answer


def slow(sock):
    time.sleep(1.5)
    print("a stray print")  # must not reach the client
    sock.sendall(answer("<p>slow page"))


main(FakeWeb({"http://slow.com/": slow, "http://e.com/": answer("<title>\u65e5\u672c</title><p>caf\u00e9 \u65e5\u672c \U0001f600")}).reader)
