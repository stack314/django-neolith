"""Serve and Drain under ``neolith run`` (spec 05; ADR 0022 Decisions 9 and
10, as ADR 0025 narrows how requests are counted).

The host serves with subclasses of Django's own development server classes,
``ThreadedWSGIServer`` and ``WSGIRequestHandler`` from
``django.core.servers.basehttp``, the classes Django's ``LiveServerThread``
starts and stops. They add no runtime dependency (K5), and they are fit for
development, tests and the 0.1 proof, not for production.

**Repeated body header fields.** A request with more than one
``Content-Type`` or ``Content-Length`` field is answered with 400, and its
connection closed, before Django sees it, as gunicorn answers it (ADR 0011,
the admitted set): Django's server keeps only the first of each. So is a
request with a header line that is not a field, after which the standard
library's parser reads no more fields; that is the only defect the parser
records that is refused.

**Header values.** Each field's value set in an ``HTTP_`` variable has
only OWS removed from either end (spec 03, HTTP-21), where Django's
server would strip every Unicode whitespace character there.
``CONTENT_TYPE`` and ``CONTENT_LENGTH`` stay as Django's server sets
them, OWS at the end included.

**Which requests are in flight.** One lock holds the state of each open
connection: idle, or busy with a request. A request is in flight from the
moment its request line is read until the request handler returns, which is
after the server has closed its response, or after the request ended without
one. The count therefore rests on neither Django's ``request_started`` and
``request_finished`` pair, which a receiver that raises can split (ADR 0022
fact 13), nor on the WSGI callable's entry, which comes after the request
line is read.

**Signals.** A signal may be delivered to any thread, and Python runs its
handler in the main thread only once that thread runs again, so the main
thread never waits on anything a signal cannot end: it waits on a socket
that Python's signal machinery writes to, and that the table writes to when
a request ends.

**Drain.** On the first ``SIGINT`` or ``SIGTERM``, under the lock, the host
marks itself draining and shuts down every idle connection. It then stops
the accept loop and closes the listening socket, and waits until no request
is in flight, or until the bound has passed since Drain began: the request
deadline, or 30 seconds when there is none. A request line read after the
mark is not served, and a busy connection closes once its response ends, so
no request that begins after Drain is served (ADR 0022 fact 14). A second
signal stops at once. Each request still in flight at the end is named on
standard error and its connection shut down, and the process ends at once
with status 1, without Python's shutdown, which would meet the threads
still running the cut requests; otherwise the status is 0.

State the module owns (CONTRIBUTING K6): the connections table of the one
server ``neolith run`` starts.
"""

import contextlib
import email.errors
import os
import select
import signal
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import FrameType
from typing import Any, Final, NoReturn, Protocol, TextIO

from django.core.servers.basehttp import ThreadedWSGIServer, WSGIRequestHandler

from neolith import _checks
from neolith._frozen import once

__all__ = ["Connections", "drain_bound", "listen", "say", "serve"]

_SHOWN: Final = 200
# The header fields a request may hold only once: wsgiref keeps the first of
# each, so a second one would be read as nothing at all.
_SINGLE_FIELDS: Final = ("Content-Type", "Content-Length")
# What is trimmed from either end of a header field's value: OWS, which is SP
# and HTAB (RFC 9110, section 5.6.3), and the line ends of a field folded onto
# lines that hold only whitespace, which Python's parser keeps and RFC 9112,
# section 5.2, reads as SP.
_TRIMMED: Final = " \t\r\n"


def drain_bound(deadline: float | None) -> float:
    """The longest Drain waits, in seconds: the request deadline, or 30
    seconds, the deadline a host has when none is configured, when the host
    gives requests none.
    """
    return float(_checks.DEFAULT_REQUEST_DEADLINE if deadline is None else deadline)


class _Connection(Protocol):
    """What the table reads of a request handler: its socket."""

    connection: Any


@once
@dataclass(frozen=True, slots=True)
class _Request:
    line: str
    began: float


def _shown(raw: bytes) -> str:
    """A request line for a message: decoded as HTTP reads it, with each
    character that does not print replaced, within a bound.
    """
    text = raw.decode("iso-8859-1").rstrip("\r\n")
    text = "".join(c if c.isprintable() else "?" for c in text)
    return text if len(text) <= _SHOWN else f"{text[:_SHOWN]}..."


def _nothing() -> None:
    pass


def _shut(handler: _Connection) -> None:
    """Shut a connection down both ways: a read blocked on it returns, and
    the client finds its end.
    """
    with contextlib.suppress(OSError):
        handler.connection.shutdown(socket.SHUT_RDWR)


class Connections:
    """Each open connection's state, under one lock: ``None`` when it is
    between requests, or the request in flight on it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: dict[_Connection, _Request | None] = {}
        self._draining = False
        self._woken: Callable[[], None] = _nothing

    def wake(self, woken: Callable[[], None]) -> None:
        """Call ``woken``, which must not block, whenever a request ends or
        a connection closes.
        """
        self._woken = woken

    def opened(self, handler: _Connection) -> bool:
        """Note a new connection; whether it may be served."""
        with self._lock:
            if self._draining:
                return False
            self._open[handler] = None
            return True

    def begin(self, handler: _Connection, line: bytes) -> bool:
        """Note that a request line was read; whether it may be served."""
        with self._lock:
            if self._draining or handler not in self._open:
                return False
            self._open[handler] = _Request(_shown(line), time.monotonic())
            return True

    def ended(self, handler: _Connection) -> bool:
        """Note that a request ended; whether its connection must close."""
        with self._lock:
            if handler in self._open:
                self._open[handler] = None
            draining = self._draining
        self._woken()
        return draining

    def closed(self, handler: _Connection) -> None:
        """Note that a connection closed."""
        with self._lock:
            self._open.pop(handler, None)
        self._woken()

    def drain(self) -> int:
        """Begin Drain: refuse every request and connection from now on, and
        shut down every connection that is between requests. Returns the
        number of requests in flight.
        """
        with self._lock:
            self._draining = True
            for handler, request in self._open.items():
                if request is None:
                    _shut(handler)
            return len(self._busy())

    def in_flight(self) -> list[str]:
        """The line of each request in flight."""
        with self._lock:
            return [request.line for request in self._busy().values()]

    def open_count(self) -> int:
        """The number of open connections, with a request in flight or not:
        one whose request line is not read yet counts too.
        """
        with self._lock:
            return len(self._open)

    def cut(self) -> list[str]:
        """Stop: shut down every connection with a request in flight, and
        return the line of each such request.
        """
        with self._lock:
            self._draining = True
            busy = self._busy()
            for handler in busy:
                _shut(handler)
            return [request.line for request in busy.values()]

    def _busy(self) -> dict[_Connection, _Request]:
        return {h: r for h, r in self._open.items() if r is not None}


class _Handler(WSGIRequestHandler):
    """Django's request handler, which reports each connection and request
    to the server's table.
    """

    server: "_Server"
    # wsgiref writes a response's status line, its header fields and its
    # body in separate small writes. With Nagle's algorithm on, a write
    # after the first waits for the client's acknowledgement, which a client
    # delays by up to 40 ms on a reused connection, so every response after
    # a connection's first would wait that long.
    disable_nagle_algorithm = True

    def setup(self) -> None:
        super().setup()
        if not self.server.connections.opened(self):
            _shut(self)

    def parse_request(self) -> bool:
        if self.raw_requestline and not self.server.connections.begin(
            self, self.raw_requestline
        ):
            self.close_connection = True
            return False
        found: bool = super().parse_request()
        if found and any(
            isinstance(defect, email.errors.MissingHeaderBodySeparatorDefect)
            for defect in self.headers.defects
        ):
            # A line that is not a field ends the header section where the
            # parser stops, so every field after it, a second Content-Length
            # or an Authorization among them, would go unread. The parser
            # records other defects for valid requests, such as one for the
            # empty body of every multipart/form-data upload, so only this
            # one is refused.
            self.send_error(400, explain="a header field line cannot be read")
            return False
        if found and any(
            len(self.headers.get_all(name, ())) > 1 for name in _SINGLE_FIELDS
        ):
            # As gunicorn answers them, and as RFC 9112, section 6.3, asks
            # for lengths that may differ (ADR 0011, a repeated body header).
            self.send_error(
                400, explain="a request has at most one of each body header"
            )
            return False
        return found

    def get_environ(self) -> dict[str, str]:
        # wsgiref sets an HTTP_ variable for each field with its value
        # trimmed by str.strip(), which also removes every other Unicode
        # whitespace character the Latin-1 text holds at either end, such as
        # U+00A0, U+0085 and U+001C to U+001F (wsgiref/simple_server.py,
        # Python 3.13). So the HTTP_ variables are set again here, by the
        # same rules, with only OWS trimmed (spec 03, HTTP-21). The variables
        # the server sets itself hold no HTTP_ one, so each here is a field's.
        environ: dict[str, str] = super().get_environ()
        for key in [key for key in environ if key.startswith("HTTP_")]:
            del environ[key]
        for name, value in self.headers.items():
            key = name.replace("-", "_").upper()
            if key in environ:
                continue
            trimmed = value.strip(_TRIMMED)
            if f"HTTP_{key}" in environ:
                environ[f"HTTP_{key}"] += f",{trimmed}"
            else:
                environ[f"HTTP_{key}"] = trimmed
        return environ

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        finally:
            if self.server.connections.ended(self):
                self.close_connection = True

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            self.server.connections.closed(self)


class _Server(ThreadedWSGIServer):
    """Django's threaded development server, with a table of its
    connections.
    """

    def __init__(self, address: tuple[str, int], *, ipv6: bool) -> None:
        self.connections = Connections()
        super().__init__(address, _Handler, ipv6=ipv6)


def listen(host: str, port: int, *, ipv6: bool) -> _Server:
    """Bind a server to the address; it serves once ``serve`` is called.

    Raises:
        OSError: The address cannot be bound.
    """
    return _Server((host, port), ipv6=ipv6)


class _Wake:
    """What wakes the main thread: a socket that the signal machinery and
    the connections table write a byte to, so a wait ends on a signal
    whichever thread the signal was delivered to, and when a request ends.
    """

    def __init__(self) -> None:
        self._read, self._write = socket.socketpair()
        self._read.setblocking(False)
        self._write.setblocking(False)

    def fileno(self) -> int:
        """The end Python's signal handling writes the signal number to."""
        return self._write.fileno()

    def __call__(self) -> None:
        with contextlib.suppress(OSError):
            self._write.send(b"\0")

    def wait(self, seconds: float | None) -> None:
        """Wait until woken, or ``seconds`` have passed; ``None`` waits
        without a bound.
        """
        select.select([self._read], [], [], seconds)
        with contextlib.suppress(OSError):
            while self._read.recv(4096):
                pass

    def close(self) -> None:
        """Close both ends."""
        self._read.close()
        self._write.close()


def serve(server: _Server, bound: float, out: TextIO, err: TextIO, serving: str) -> int:
    """Serve until a signal, then drain; return the exit status.

    ``serving`` is printed once the signal handlers are in place, so a
    signal sent by whoever reads it always drains.

    Runs in the main thread, where Python runs signal handlers; the accept
    loop and each connection run on threads of their own. A signal may be
    delivered to any thread, so the handler only notes it, and the main
    thread waits on a socket that Python's signal machinery writes to
    (``signal.set_wakeup_fd``) and that the connections table writes to when
    a request ends. The first signal ends serving and the second ends the
    wait; a later one is only noted.
    """
    received: list[int] = []

    def noted(number: int, frame: FrameType | None) -> None:
        received.append(number)

    wake = _Wake()
    server.connections.wake(wake)
    previous: dict[int, Callable[[int, FrameType | None], object] | int | None] = {}
    woken: int | None = None
    try:
        woken = signal.set_wakeup_fd(wake.fileno(), warn_on_full_buffer=False)
        for signalled in (signal.SIGINT, signal.SIGTERM):
            previous[signalled] = signal.getsignal(signalled)
            signal.signal(signalled, noted)
        threading.Thread(
            target=server.serve_forever, name="neolith-serve", daemon=True
        ).start()
        _say(out, serving)
        while not received:
            wake.wait(None)
        began = time.monotonic()
        in_flight = server.connections.drain()
        server.shutdown()
        server.server_close()
        _say(
            out,
            "draining: no longer accepting connections; waiting up to "
            f"{_seconds(bound)} for {_requests(in_flight)} in flight",
        )
        reason = f"a request was still in flight after {_seconds(bound)}"
        while server.connections.in_flight():
            if len(received) > 1:
                reason = "stopped at once with a request in flight"
                break
            left = bound - (time.monotonic() - began)
            if left <= 0:
                break
            wake.wait(left)
        cut = server.connections.cut()
        for line in cut:
            _say(err, f"drain: {reason}: {line}")
        if cut:
            _stop_now(out, err)
        if in_flight:
            _say(out, "stopped; every request in flight finished")
        else:
            _say(out, "stopped; no request was in flight")
        return 0
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
        if woken is not None:
            signal.set_wakeup_fd(woken)
        server.connections.wake(_nothing)
        wake.close()


def _stop_now(out: TextIO | None, err: TextIO | None) -> NoReturn:
    """End the process with status 1 at once. A request that was cut still
    runs app code on a thread of its own, and Python's shutdown would meet
    that thread: one that holds a standard stream's lock then aborts the
    interpreter with another status. So the streams are flushed and the
    process ends without that shutdown.
    """
    for stream in (out, err):
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.flush()
    os._exit(1)


def _requests(count: int) -> str:
    return "1 request" if count == 1 else f"{count} requests"


def _seconds(value: float) -> str:
    shown = f"{value:g}"
    return f"{shown} second" if shown == "1" else f"{shown} seconds"


def _say(stream: TextIO | None, line: str) -> None:
    """Print a line of the host's, if the stream can still take it: a reader
    that has gone changes nothing about how the host drains.
    """
    say(stream, f"neolith: {line}")


def say(stream: TextIO | None, line: str) -> None:
    """Write ``line`` to ``stream``. When the stream cannot take it, such as
    a pipe whose reader has gone, it is pointed at the null device, so that
    neither this write nor Python's flush at exit raises. ``None``, which
    Python gives for a standard stream that was closed, takes nothing.
    """
    if stream is None:
        return
    try:
        stream.write(f"{line}\n")
        stream.flush()
    except (OSError, ValueError):
        with contextlib.suppress(Exception):
            null = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null, stream.fileno())
            os.close(null)
