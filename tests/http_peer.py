"""A provider played byte by byte on the far end of a socket pair.

Shared by the tests of the HTTP transport's client (ADR 0028 Decision 9).
"""

import re
import socket
import threading
from collections.abc import Callable, Sequence

import pytest

from neolith import _context, _http
from neolith._http import (
    BODY_LIMIT,
    ClientError,
    Oversized,
    Pool,
    Response,
    exchange,
)

TARGET = "/inventory/v1/reserve"
# Held only here, never in a test's own locals, so that a frame listing shows
# it only if the client's frames hold it. Not a secret: no key signs it.
TOKEN = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJvcmRlcnMifQ.c2VjcmV0LXNpZ25hdHVyZQ"  # noqa: S105
FIELDS = (
    ("Authorization", TOKEN),
    ("Neolith-Timeout", "250"),
    ("Idempotency-Key", '"k-1"'),
    ("traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"),
)
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"
BODY = b'{"sku":"a-1"}'
Script = Callable[[socket.socket], None]


def hold(sock: socket.socket) -> None:
    """A provider that holds the connection and says nothing until released."""
    raise AssertionError("run by Provider, which waits instead")  # pragma: no cover


def read_request(sock: socket.socket) -> bytes:
    """One request as the provider reads it, or what arrived before the end."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(65536)
        if not chunk:
            return data
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    found = re.search(rb"\r\nContent-Length: ([0-9]+)", head)
    length = int(found[1]) if found else 0
    while len(rest) < length:
        chunk = sock.recv(65536)
        if not chunk:
            break
        rest += chunk
    return head + b"\r\n\r\n" + rest


def answer(*responses: bytes) -> Script:
    """A provider that reads a request and sends each response in turn."""

    def script(sock: socket.socket) -> None:
        for response in responses:
            if not read_request(sock):
                return
            sock.sendall(response)

    return script


class Clock:
    """This host's clock, held still by the test.

    It starts at a whole number of seconds: from the host's own reading, a
    second added and then taken away can come back a rounding step over one
    (255.6317825229074 + 1.0 - 255.6317825229074), and a test of a boundary
    in time would pass or fail with the host's uptime.
    """

    def __init__(self) -> None:
        self.at = 1000.0

    def __call__(self) -> float:
        return self.at


class HeldResolver:
    """A resolver that answers only once released, and the clock that shows how
    long the client waited for it.

    A wait for the resolver takes no real time. It ends once the resolver has
    been asked, and the clock moves by as long as it was to last. So a test
    reads the wait exactly, and a machine that is slow to start the resolver's
    thread does not use the time up (T3).
    """

    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.asked: list[str] = []
        self.clock = Clock()
        self._entered = threading.Semaphore(0)
        self._released = threading.Event()
        real = _http._Lookup

        def lookup() -> _http._Lookup:
            made = real()
            made.done = _Waited(self)
            return made

        patch.setattr(_context, "now", self.clock)
        patch.setattr(_http, "_now", self.clock)
        patch.setattr(_http, "_getaddrinfo", self._resolve)
        patch.setattr(_http, "_Lookup", lookup)

    def _resolve(self, host: str, *args: object) -> list[object]:
        self.asked.append(host)
        self._entered.release()
        self._released.wait(10)
        raise socket.gaierror("released")

    def wait(self, timeout: float) -> None:
        assert self._entered.acquire(timeout=10), "the resolver was not asked"
        self.clock.at += timeout

    def release(self) -> None:
        self._released.set()


class _Waited(threading.Event):
    def __init__(self, resolver: HeldResolver) -> None:
        super().__init__()
        self._resolver = resolver

    def wait(self, timeout: float | None = None) -> bool:
        assert timeout is not None, "a wait for a name has a bound"
        self._resolver.wait(timeout)
        return False


class Provider:
    """Plays the provider: one script per connection the client opens."""

    def __init__(self, scripts: Sequence[Script]) -> None:
        self.scripts = list(scripts)
        self.opened = 0
        self.errors: list[BaseException] = []
        self.threads: list[threading.Thread] = []
        self.release = threading.Event()

    def open(self, until: float) -> socket.socket:
        client, server = socket.socketpair()
        script = self.scripts[self.opened]
        self.opened += 1
        thread = threading.Thread(target=self._run, args=(script, server))
        self.threads.append(thread)
        thread.start()
        return client

    def _run(self, script: Script, server: socket.socket) -> None:
        try:
            if script is hold:
                self.release.wait(10)
            else:
                script(server)
        except OSError:
            pass  # the client closed its end
        except BaseException as error:
            self.errors.append(error)
        finally:
            server.close()

    def finish(self) -> None:
        self.release.set()
        for thread in self.threads:
            thread.join(10)
            assert not thread.is_alive()
        assert not self.errors


def call(
    pool: Pool,
    deadline: float | None = None,
    fields: Callable[[], Sequence[tuple[str, str]] | None] | None = None,
    body: bytes = BODY,
    limit: int | None = BODY_LIMIT,
) -> Response:
    found = exchange(
        pool, TARGET, fields or (lambda: FIELDS), body, deadline, limit=limit
    )
    assert isinstance(found, Response)
    return found


def fails(
    pool: Pool,
    deadline: float | None = None,
    fields: Callable[[], Sequence[tuple[str, str]] | None] | None = None,
    body: bytes = BODY,
    limit: int | None = BODY_LIMIT,
) -> ClientError:
    with pytest.raises(ClientError) as raised:
        call(pool, deadline, fields, body, limit)
    return raised.value


def refuses(pool: Pool, limit: int, deadline: float | None = None) -> Oversized:
    """A call whose response the client refuses for ``limit`` (ADR 0039)."""
    found = exchange(pool, TARGET, lambda: FIELDS, BODY, deadline, limit=limit)
    assert isinstance(found, Oversized)
    return found
