"""The HTTP transport's client, against a provider played on a socket (ADR 0028).

Each test plays the provider byte by byte on the far end of a socket pair, or
of a connection to a listening socket on this machine; nothing reaches the
network. The provider's side waits on events, never on ``sleep``.
"""

import contextlib
import copy
import gzip
import os
import pickle
import select
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Buffer, Callable, Iterator, Sequence
from types import SimpleNamespace, TracebackType
from typing import Any, ClassVar, NoReturn

import pytest
from django.test import override_settings
from django.views.debug import ExceptionReporter
from hypothesis import given
from hypothesis import strategies as st

from neolith import _http
from neolith._connector import _LATE, _NOT_SENT
from neolith._context import now
from neolith._http import (
    ClientError,
    Origin,
    Oversized,
    Pool,
    Pools,
    Response,
    exchange,
)
from tests import loopback
from tests.http_peer import (
    BODY,
    FIELDS,
    OK,
    TARGET,
    TOKEN,
    Clock,
    HeldResolver,
    Provider,
    Script,
    answer,
    call,
    fails,
    hold,
    read_request,
    refuses,
)


@pytest.fixture
def provide() -> Iterator[Callable[..., tuple[Pool, Provider]]]:
    made: list[tuple[Pool, Provider]] = []

    def make(
        *scripts: Script, url: str = "http://inventory.test"
    ) -> tuple[Pool, Provider]:
        provider = Provider(scripts)
        origin = Origin.parse(url)
        context = (
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            if origin.scheme == "https"
            else None
        )
        pool = Pool(origin, context, opener=provider.open)
        made.append((pool, provider))
        return pool, provider

    yield make
    for pool, provider in made:
        pool.close()
        provider.finish()


# The request the client writes (HTTP-3)


@pytest.mark.spec("HTTP-3")
def test_the_request_is_exactly_the_admitted_one(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    seen: list[bytes] = []

    def script(sock: socket.socket) -> None:
        seen.append(read_request(sock))
        sock.sendall(OK)

    pool, _ = provide(script, url="http://inventory.test:8080")
    assert call(pool) == Response(200, b"{}")
    assert seen == [
        b"POST /inventory/v1/reserve HTTP/1.1\r\n"
        b"Host: inventory.test:8080\r\n"
        b"Accept-Encoding: identity\r\n"
        b"Content-Type: application/json\r\n"
        b"Content-Length: 13\r\n"
        b"Authorization: " + TOKEN.encode() + b"\r\n"
        b"Neolith-Timeout: 250\r\n"
        b'Idempotency-Key: "k-1"\r\n'
        b"traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01\r\n"
        b"\r\n" + BODY
    ]


def _with(name: str, value: str) -> list[tuple[str, str]]:
    return [(n, value if n == name else v) for n, v in FIELDS]


REFUSED_FIELDS = {
    "a CR LF in a value": _with("Authorization", TOKEN + "\r\nX-A: b"),
    "no Authorization": list(FIELDS[1:]),
    "no Idempotency-Key": [FIELDS[0], FIELDS[1], FIELDS[3]],
    "no traceparent": list(FIELDS[:3]),
    "out of order": [FIELDS[0], FIELDS[2], FIELDS[1]],
    "twice": [*FIELDS, FIELDS[3]],
    "a name not admitted": [*FIELDS, ("User-Agent", "neolith")],
    "a timeout of 0050": _with("Neolith-Timeout", "0050"),
    "a timeout of 11 digits": _with("Neolith-Timeout", "10000000000"),
    "a key of 256 characters": _with("Idempotency-Key", '"' + "k" * 256 + '"'),
    "an empty key": _with("Idempotency-Key", '""'),
    "a key with a lone backslash": _with("Idempotency-Key", '"a\\b"'),
    "an all-zero trace": _with(
        "traceparent", "00-" + "0" * 32 + "-00f067aa0ba902b7-01"
    ),
    "an uppercase trace": _with(
        "traceparent", "00-4BF92F3577B34DA6A3CE929D0E0E4736-00f067aa0ba902b7-01"
    ),
    "a tracestate of 513": [
        *FIELDS,
        ("tracestate", "a=" + "b" * 255 + ",c=" + "d" * 253),
    ],
    "a tracestate of 33 members": [*FIELDS, ("tracestate", ",".join(["a=1"] * 33))],
    "a tracestate of 33 empty members": [*FIELDS, ("tracestate", "," * 32)],
    "a tracestate key in uppercase": [*FIELDS, ("tracestate", "A=1")],
    "a tracestate member with no value": [*FIELDS, ("tracestate", "a=")],
    "a tracestate with a control character": [*FIELDS, ("tracestate", "a=1\x01")],
    "a token of 4097": _with("Authorization", "Bearer a.b." + "c" * 4093),
    "a principal with padding": [FIELDS[0], ("Neolith-Principal", "eyJ9=")],
    "a principal of 4097": [FIELDS[0], ("Neolith-Principal", "e" * 4097), *FIELDS[1:]],
    "an empty principal": [FIELDS[0], ("Neolith-Principal", ""), *FIELDS[1:]],
}
ADMITTED_FIELDS = {
    "a key of 255 characters with escapes": _with(
        "Idempotency-Key", '"' + "k" * 253 + '\\"\\\\"'
    ),
    "a tracestate of 512": [
        *FIELDS,
        ("tracestate", "a=" + "b" * 255 + ",c=" + "d" * 252),
    ],
    "a multi-tenant tracestate key": [*FIELDS, ("tracestate", "t0@sys=v, b=w")],
    "a tracestate with an empty member": [*FIELDS, ("tracestate", "a=1,,b=2")],
    "a tracestate with a blank member": [*FIELDS, ("tracestate", "a=1, ,b=2")],
    "a tracestate ending in a comma": [*FIELDS, ("tracestate", "a=1,")],
    "a tracestate starting with a comma": [*FIELDS, ("tracestate", ",a=1")],
    "a tracestate with blanks at its end": [*FIELDS, ("tracestate", "a=1 \t")],
    "a tracestate of 32 members": [*FIELDS, ("tracestate", ",".join(["a=1"] * 32))],
    "a tracestate of 32 empty members": [*FIELDS, ("tracestate", "," * 31)],
    "a token of 4096": _with("Authorization", "Bearer a.b." + "c" * 4092),
    "a principal": [FIELDS[0], ("Neolith-Principal", "eyJ9"), *FIELDS[1:]],
    "a principal of 4096": [FIELDS[0], ("Neolith-Principal", "e" * 4096), *FIELDS[1:]],
    "only the fields every call carries": [FIELDS[0], FIELDS[2], FIELDS[3]],
}


@pytest.mark.parametrize("given", REFUSED_FIELDS.values(), ids=REFUSED_FIELDS.keys())
def test_a_field_outside_its_grammar_is_a_mistake_and_nothing_is_written(
    provide: Callable[..., tuple[Pool, Provider]], given: list[tuple[str, str]]
) -> None:
    seen: list[bytes] = []
    pool, provider = provide(lambda sock: seen.append(read_request(sock)))
    with pytest.raises(ValueError, match="field") as raised:
        call(pool, fields=lambda: given)
    assert TOKEN not in str(raised.value)
    assert pool.take() is None
    provider.finish()
    assert seen == [b""]


@pytest.mark.parametrize("given", ADMITTED_FIELDS.values(), ids=ADMITTED_FIELDS.keys())
def test_the_nearest_admitted_fields_are_written(
    provide: Callable[..., tuple[Pool, Provider]], given: list[tuple[str, str]]
) -> None:
    pool, _ = provide(answer(OK))
    assert call(pool, fields=lambda: given).status == 200


@pytest.mark.parametrize(
    "target",
    [
        "/inventory/v1/reserve?x=1",
        "/inventory/v01/reserve",
        "/Inventory/v1/reserve",
        "/inventory/v1/reserve HTTP/1.1\r\nX: y",
        "inventory/v1/reserve",
    ],
)
def test_a_target_outside_the_action_path_grammar_is_a_mistake(
    provide: Callable[..., tuple[Pool, Provider]], target: str
) -> None:
    pool, provider = provide()
    with pytest.raises(ValueError, match="target"):
        exchange(pool, target, lambda: FIELDS, BODY, None)
    assert provider.opened == 0


# The response the client accepts (HTTP-5, HTTP-6)

REFUSED = {
    "+200": b"HTTP/1.1 +200 OK\r\nContent-Length: 0\r\n\r\n",
    "2_00": b"HTTP/1.1 2_00 OK\r\nContent-Length: 0\r\n\r\n",
    "0200": b"HTTP/1.1 0200 OK\r\nContent-Length: 0\r\n\r\n",
    "HTTP/1.7": b"HTTP/1.7 200 OK\r\nContent-Length: 0\r\n\r\n",
    "HTTP/2": b"HTTP/2 200 OK\r\nContent-Length: 0\r\n\r\n",
    "no space after the status": b"HTTP/1.1 200\r\nContent-Length: 0\r\n\r\n",
    "lowercase version": b"http/1.1 200 OK\r\nContent-Length: 0\r\n\r\n",
    "a bare LF ending the status line": b"HTTP/1.1 200 OK\nContent-Length: 0\r\n\r\n",
    "Content-Length +10": b"HTTP/1.1 200 OK\r\nContent-Length: +10\r\n\r\n0123456789",
    "Content-Length 1_0": b"HTTP/1.1 200 OK\r\nContent-Length: 1_0\r\n\r\n0123456789",
    "two Content-Length": (
        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}"
    ),
    "Content-Length with Transfer-Encoding": (
        b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"2\r\n{}\r\n0\r\n\r\n"
    ),
    "Transfer-Encoding: gzip, chunked": (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: gzip, chunked\r\n\r\n"
        b"2\r\n{}\r\n0\r\n\r\n"
    ),
    "Transfer-Encoding in HTTP/1.0": (
        b"HTTP/1.0 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n"
    ),
    "Content-Length of 19 digits": (
        b"HTTP/1.1 200 OK\r\nContent-Length: 0000000000000000002\r\n\r\n{}"
    ),
    "Content-Length of 4301 digits": (
        b"HTTP/1.1 200 OK\r\nContent-Length: " + b"1" * 4301 + b"\r\n\r\n{}"
    ),
    "a 101": b"HTTP/1.1 101 Switching Protocols\r\n\r\n" + OK,
    "six interim responses": b"HTTP/1.1 100 Continue\r\n\r\n" * 6 + OK,
    "101 field lines": (
        b"HTTP/1.1 200 OK\r\n" + b"X-A: b\r\n" * 100 + b"Content-Length: 2\r\n\r\n{}"
    ),
    "a field line with a bare CR": (
        b"HTTP/1.1 200 OK\r\nX-A: a\rContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}"
    ),
    "a space before the colon": b"HTTP/1.1 200 OK\r\nContent-Length : 2\r\n\r\n{}",
    "an obs-fold": b"HTTP/1.1 200 OK\r\nX-A: a\r\n b\r\nContent-Length: 2\r\n\r\n{}",
    "a field line with no colon": (
        b"HTTP/1.1 200 OK\r\nX-A\r\nContent-Length: 2\r\n\r\n{}"
    ),
    "a field line with a control character": (
        b"HTTP/1.1 200 OK\r\nX-A: a\x00b\r\nContent-Length: 2\r\n\r\n{}"
    ),
    "chunk size 0x5": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0x5\r\n",
    "chunk size +5": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n+5\r\n",
    "chunk size 0_5": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0_5\r\n",
    "chunk size ' 5 '": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n 5 \r\n",
    "chunk size -0": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n-0\r\n\r\n",
    "chunk size of 17 digits": (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        + b"0" * 16
        + b"2\r\n{}\r\n0\r\n\r\n"
    ),
    "a chunk extension with a bare CR": (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"2;a\rb\r\n{}\r\n0\r\n\r\n"
    ),
    "a chunk-size line over the limit": (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2;"
        + b"a" * 65534
        + b"\r\n{}\r\n0\r\n\r\n"
    ),
    "chunk data not followed by CRLF": (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}x\r\n0\r\n\r\n"
    ),
    "a trailer field with a space before its colon": (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n"
        b"X-A : b\r\n\r\n"
    ),
}

ADMITTED = {
    "an empty reason": (b"HTTP/1.1 200 \r\nContent-Length: 2\r\n\r\n{}", b"{}"),
    "a reason with a tab and obs-text": (
        b"HTTP/1.1 200 \tO\xffK\r\nContent-Length: 2\r\n\r\n{}",
        b"{}",
    ),
    "Content-Length of 18 digits": (
        b"HTTP/1.1 200 OK\r\nContent-Length: 000000000000000002\r\n\r\n{}",
        b"{}",
    ),
    "100 field lines": (
        b"HTTP/1.1 200 OK\r\n" + b"X-A: b\r\n" * 99 + b"Content-Length: 2\r\n\r\n{}",
        b"{}",
    ),
    "OWS around a value": (b"HTTP/1.1 200 OK\r\nContent-Length: \t2 \r\n\r\n{}", b"{}"),
    "an empty field value": (
        b"HTTP/1.1 200 OK\r\nX-A:\r\nContent-Length: 2\r\n\r\n{}",
        b"{}",
    ),
    "chunks with extensions": (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: Chunked\r\n\r\n"
        b'1\t;a\r\n{\r\n1;a="b\tc" ; d = e\r\n}\r\n000\r\nX-T: t\r\n\r\n',
        b"{}",
    ),
    "a chunk size of 16 digits": (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        + b"0" * 15
        + b"2\r\n{}\r\n0\r\n\r\n",
        b"{}",
    ),
    "five interim responses": (
        b"HTTP/1.1 100 Continue\r\n\r\n" * 4
        + b"HTTP/1.1 103 Early Hints\r\nLink: </a>\r\n\r\n"
        + OK,
        b"{}",
    ),
    "a body to the end of the connection": (b"HTTP/1.1 200 OK\r\n\r\n{}", b"{}"),
    "HTTP/1.0": (b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\n{}", b"{}"),
}


@pytest.mark.spec("HTTP-6")
@pytest.mark.parametrize("response", REFUSED.values(), ids=REFUSED.keys())
def test_a_response_outside_the_table_is_unavailable_and_closed(
    provide: Callable[..., tuple[Pool, Provider]], response: bytes
) -> None:
    pool, _ = provide(answer(response))
    error = fails(pool)
    assert (error.kind, error.message, error.phase) == (
        "unavailable",
        "the provider at http://inventory.test did not answer in HTTP/1.1",
        "reading",
    )
    assert pool.take() is None


@pytest.mark.spec("HTTP-5", "HTTP-6")
@pytest.mark.parametrize(("response", "body"), ADMITTED.values(), ids=ADMITTED.keys())
def test_the_nearest_admitted_responses_are_read(
    provide: Callable[..., tuple[Pool, Provider]], response: bytes, body: bytes
) -> None:
    pool, _ = provide(answer(response))
    assert call(pool) == Response(200, body)


@pytest.mark.spec("HTTP-6")
def test_a_chunked_body_cut_short_is_unavailable(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, _ = provide(
        answer(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n{}")
    )
    error = fails(pool)
    assert (
        error.message
        == "the provider at http://inventory.test did not answer in HTTP/1.1"
    )
    assert "ended early" in error.cause


@pytest.mark.spec("HTTP-6")
def test_a_body_shorter_than_its_length_is_unavailable(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, _ = provide(answer(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n{}"))
    assert fails(pool).message.endswith("did not answer in HTTP/1.1")


@pytest.mark.spec("HTTP-6")
def test_the_cause_of_a_long_status_line_is_cut_for_the_log(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, _ = provide(answer(b"HTTP/1.1 200 " + b"x" * 65522 + b"\r\n\r\n"))
    error = fails(pool)
    assert error.cause.startswith("_Outside: ")
    assert len(error.cause) == len("_Outside: ") + _http.LOG_LIMIT
    pool2, _ = provide(
        answer(b"HTTP/1.1 200 " + b"x" * 65521 + b"\r\nContent-Length: 0\r\n\r\n")
    )
    assert call(pool2).status == 200


# Interim responses on a reused connection (HTTP-5)


@pytest.mark.spec("HTTP-5")
def test_a_103_then_a_late_200_is_read_and_the_next_call_gets_its_own_reply(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pause = threading.Event()

    def script(sock: socket.socket) -> None:
        read_request(sock)
        sock.sendall(b"HTTP/1.1 103 Early Hints\r\nLink: </a>; rel=preload\r\n\r\n")
        pause.wait(0.2)
        sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nreply-one")
        read_request(sock)
        sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nreply-two")

    pool, provider = provide(script)
    assert call(pool) == Response(200, b"reply-one")
    assert call(pool) == Response(200, b"reply-two")
    assert provider.opened == 1


@pytest.mark.spec("HTTP-5")
def test_a_100_before_the_final_response_is_read_past(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, _ = provide(answer(b"HTTP/1.1 100 Continue\r\n\r\n" + OK))
    assert call(pool) == Response(200, b"{}")


# Redirects and content codings (HTTP-4)


@pytest.mark.spec("HTTP-4")
def test_a_redirect_is_handed_on_and_never_followed(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, provider = provide(
        answer(
            b"HTTP/1.1 302 Found\r\nLocation: http://elsewhere.test/\r\n"
            b"Content-Length: 0\r\n\r\n"
        )
    )
    assert call(pool) == Response(302, b"")
    assert provider.opened == 1


@pytest.mark.spec("HTTP-4")
def test_a_content_coding_is_never_undone(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    coded = gzip.compress(b"{}", mtime=0)
    pool, _ = provide(
        answer(
            b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: "
            + str(len(coded)).encode()
            + b"\r\n\r\n"
            + coded
        )
    )
    assert call(pool) == Response(200, coded)


# A body above the limit (ADR 0039 Decisions 1 and 2)

LENGTH = b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n"
CHUNKED = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
TO_END = b"HTTP/1.1 200 OK\r\n\r\n"
LIMIT = 64
# What the client may take from the socket past the limit: one line of
# framing and one receive (ADR 0039 Decision 2).
SLACK = 131072

# Each response with a body of exactly 64 bytes after its header section, and
# the body read from it.
AT_THE_LIMIT = {
    "a declared length": (LENGTH % 64 + b"a" * 64, b"a" * 64),
    "one chunk": (CHUNKED + b"35\r\n" + b"a" * 53 + b"\r\n0\r\n\r\n", b"a" * 53),
    "chunks of one byte": (
        CHUNKED + b"1\r\na\r\n" * 9 + b"000000\r\n\r\n",
        b"a" * 9,
    ),
    "a trailer section": (
        CHUNKED + b"1\r\na\r\n0\r\nX-A: " + b"b" * 46 + b"\r\n\r\n",
        b"a",
    ),
    "to the end of the connection": (TO_END + b"a" * 64, b"a" * 64),
}


@pytest.mark.spec("HTTP-48")
@pytest.mark.parametrize(
    ("response", "body"), AT_THE_LIMIT.values(), ids=AT_THE_LIMIT.keys()
)
def test_a_body_of_exactly_the_limit_is_read_and_one_a_byte_longer_is_refused(
    provide: Callable[..., tuple[Pool, Provider]], response: bytes, body: bytes
) -> None:
    assert len(response.partition(b"\r\n\r\n")[2]) == LIMIT
    pool, _ = provide(answer(response))
    assert call(pool, limit=LIMIT) == Response(200, body)
    pool, _ = provide(answer(response))
    declared = 64 if b"Content-Length" in response else None
    assert refuses(pool, LIMIT - 1) == Oversized(200, LIMIT - 1, declared)


# Each response up to the byte at which the client refuses it for 64 bytes,
# after which the provider sends nothing and keeps the connection open.
REFUSED_AT = {
    "a declared length": (LENGTH % 65, 65),
    "a declared length of 18 digits": (LENGTH % (10**18 - 1), 10**18 - 1),
    "a chunk's size": (
        CHUNKED + b"20\r\n" + b"a" * 32 + b"\r\n20\r\n",
        None,
    ),
    "a chunk's size, for the CRLF after its data": (CHUNKED + b"3b\r\n", None),
    "a chunk's size of 16 digits": (CHUNKED + b"f" * 16 + b"\r\n", None),
    "the size lines of one-byte chunks": (
        CHUNKED + b"1\r\na\r\n" * 10 + b"1\r\n",
        None,
    ),
    "a size line itself": (CHUNKED + b"1;" + b"a" * 61 + b"\r\n", None),
    "the last chunk's size line": (
        CHUNKED + b"3a\r\n" + b"a" * 58 + b"\r\n0\r\n",
        None,
    ),
    "a trailer line": (
        CHUNKED + b"1\r\na\r\n0\r\nX-A: " + b"b" * 49 + b"\r\n",
        None,
    ),
    "the empty line that ends the trailer section": (
        CHUNKED + b"1\r\na\r\n0\r\nX-A: " + b"b" * 47 + b"\r\n\r\n",
        None,
    ),
    "a body to the end of the connection": (TO_END + b"a" * 65, None),
}


def answer_and_wait(response: bytes) -> Script:
    """Answer, then wait for the client to close the connection."""

    def script(sock: socket.socket) -> None:
        read_request(sock)
        sock.sendall(response)
        assert sock.recv(1) == b""

    return script


@pytest.mark.spec("HTTP-48")
@pytest.mark.parametrize(
    ("sent", "declared"), REFUSED_AT.values(), ids=REFUSED_AT.keys()
)
def test_a_body_is_refused_at_the_byte_that_passes_the_limit(
    provide: Callable[..., tuple[Pool, Provider]], sent: bytes, declared: int | None
) -> None:
    pool, provider = provide(answer_and_wait(sent), answer(OK))
    # A client that asked for one more byte would wait for it to the deadline.
    found = refuses(pool, LIMIT, deadline=now() + 30)
    assert found == Oversized(200, LIMIT, declared)
    assert call(pool) == Response(200, b"{}")
    assert provider.opened == 2


@st.composite
def _chunked_bodies(draw: st.DrawFn) -> tuple[bytes, bytes]:
    """A chunked body as sent, and its data."""
    sent, data = b"", b""
    for size in draw(st.lists(st.integers(1, 40), max_size=6)):
        extension = (
            b";" + b"x" * draw(st.integers(1, 20)) if draw(st.booleans()) else b""
        )
        sent += b"%x" % size + extension + b"\r\n" + b"d" * size + b"\r\n"
        data += b"d" * size
    sent += b"0\r\n"
    for size in draw(st.lists(st.integers(0, 20), max_size=3)):
        sent += b"X-T: " + b"t" * size + b"\r\n"
    return sent + b"\r\n", data


@pytest.mark.spec("HTTP-48")
@given(_chunked_bodies(), st.integers(-12, 12))
def test_a_chunked_body_is_refused_exactly_when_all_its_bytes_pass_the_limit(
    body: tuple[bytes, bytes], past: int
) -> None:
    sent, data = body
    limit = max(len(sent) + past, 1)
    provider = Provider([answer(CHUNKED + sent)])
    pool = Pool(Origin.parse("http://inventory.test"), opener=provider.open)
    try:
        if len(sent) <= limit:
            assert call(pool, limit=limit) == Response(200, data)
        else:
            assert refuses(pool, limit) == Oversized(200, limit, None)
    finally:
        pool.close()
        provider.finish()


def answer_and_reset(response: bytes) -> Script:
    """Answer, then reset the connection: a Unix socket closed with bytes it
    has not read gives its peer what was sent, then ``ECONNRESET``.
    """

    def script(sock: socket.socket) -> None:
        sock.recv(1)
        sock.sendall(response)

    return script


# A chunked body refused at a chunk's size line, and one refused at a trailer
# line.
_AT_A_CHUNK = CHUNKED + b"40\r\n"
_AT_A_TRAILER = CHUNKED + b"1\r\na\r\n0\r\nX-A: " + b"b" * 49 + b"\r\n"
_DATA = b"a" * 64
# Each fault of ADR 0039 Decision 3's list past the byte where the client
# refuses the body, by framing. The TLS ends without close_notify are in
# tests/test_http_tls.py.
FAULTS = {
    "a declared length, then a close": (answer, LENGTH % 65 + _DATA),
    "a declared length, then a reset": (answer_and_reset, LENGTH % 65 + _DATA),
    "a chunk, then a close": (answer, _AT_A_CHUNK),
    "a chunk, then a close in its data": (answer, _AT_A_CHUNK + b"a"),
    "a chunk, then a close in the trailer section": (
        answer,
        _AT_A_CHUNK + _DATA + b"\r\n0\r\nX-A: b\r\n",
    ),
    "a chunk, then a reset": (answer_and_reset, _AT_A_CHUNK),
    "a chunk, then a size line not admitted": (
        answer,
        _AT_A_CHUNK + _DATA + b"\r\n0x1\r\n",
    ),
    "a chunk, then no CRLF after its data": (
        answer,
        _AT_A_CHUNK + _DATA + b"x\r\n0\r\n\r\n",
    ),
    "a chunk, then a trailer line not admitted": (
        answer,
        _AT_A_CHUNK + _DATA + b"\r\n0\r\nX-A : b\r\n\r\n",
    ),
    "a chunk, then 101 trailer fields": (
        answer,
        _AT_A_CHUNK + _DATA + b"\r\n0\r\n" + b"X-A: b\r\n" * 101 + b"\r\n",
    ),
    "a trailer line, then a close": (answer, _AT_A_TRAILER),
    "a trailer line, then a reset": (answer_and_reset, _AT_A_TRAILER),
    "a trailer line, then one not admitted": (
        answer,
        _AT_A_TRAILER + b"X-A : b\r\n\r\n",
    ),
    "a trailer line, then 100 more": (
        answer,
        _AT_A_TRAILER + b"X-A: b\r\n" * 100 + b"\r\n",
    ),
    "to the end of the connection, then a reset": (
        answer_and_reset,
        TO_END + b"a" * 65,
    ),
}


@pytest.mark.spec("HTTP-48")
@pytest.mark.parametrize(("send", "response"), FAULTS.values(), ids=FAULTS.keys())
def test_a_fault_past_the_refusal_is_not_seen(
    provide: Callable[..., tuple[Pool, Provider]],
    send: Callable[[bytes], Script],
    response: bytes,
) -> None:
    pool, _ = provide(send(response))
    declared = 65 if b"Content-Length" in response else None
    assert refuses(pool, LIMIT) == Oversized(200, LIMIT, declared)
    # With no limit the client reads on and meets it.
    pool, _ = provide(send(response))
    assert fails(pool, limit=None).message.endswith("did not answer in HTTP/1.1")


# Each response the client finds outside the table before its body is above
# the limit; the last four pass the limit with the very line that is refused.
OUTSIDE_FIRST = {
    "a declared length cut short": (answer, LENGTH % 64 + b"a" * 63),
    "a declared length reset": (answer_and_reset, LENGTH % 64 + b"a" * 63),
    "a chunk cut short": (answer, CHUNKED + b"5\r\n{}"),
    "a chunk reset": (answer_and_reset, CHUNKED + b"5\r\n{}"),
    "a trailer section cut short": (answer, CHUNKED + b"1\r\na\r\n0\r\nX-A: b\r\n"),
    "a body to the end reset": (answer_and_reset, TO_END + b"a" * 64),
    "a size line not admitted": (answer, CHUNKED + b"1\r\na\r\n0x1\r\n" + b"a" * 99),
    "a chunk with no CRLF after its data": (answer, CHUNKED + b"1\r\nab\r\n"),
    "a trailer line not admitted": (answer, CHUNKED + b"0\r\nX-A : b\r\n\r\n"),
    "a long size line not admitted": (answer, CHUNKED + b"1;" + b"@" * 99 + b"\r\n"),
    "a size line over the line limit": (
        answer,
        CHUNKED + b"1;" + b"a" * 65534 + b"\r\na\r\n0\r\n\r\n",
    ),
    "a long trailer line not admitted": (
        answer,
        CHUNKED + b"0\r\nX-A : " + b"b" * 99 + b"\r\n\r\n",
    ),
    "a long line in place of a chunk's CRLF": (
        answer,
        CHUNKED + b"1\r\na" + b"b" * 99 + b"\r\n0\r\n\r\n",
    ),
}


@pytest.mark.spec("HTTP-6", "HTTP-48")
@pytest.mark.parametrize(
    ("send", "response"), OUTSIDE_FIRST.values(), ids=OUTSIDE_FIRST.keys()
)
def test_a_fault_read_before_the_limit_is_passed_is_outside_the_table(
    provide: Callable[..., tuple[Pool, Provider]],
    send: Callable[[bytes], Script],
    response: bytes,
) -> None:
    pool, _ = provide(send(response))
    error = fails(pool, limit=LIMIT)
    assert (error.kind, error.message, error.phase) == (
        "unavailable",
        "the provider at http://inventory.test did not answer in HTTP/1.1",
        "reading",
    )


@pytest.mark.spec("HTTP-6", "HTTP-48")
@pytest.mark.parametrize(
    "framing",
    [
        b"Content-Length: 2\r\nContent-Length: 65\r\n",
        b"Content-Length: 65\r\nTransfer-Encoding: chunked\r\n",
        b"Content-Length: 0000000000000000065\r\n",
    ],
    ids=["two lengths", "a length and a coding", "a length of 19 digits"],
)
def test_a_header_section_outside_the_table_is_never_judged_by_its_length(
    provide: Callable[..., tuple[Pool, Provider]], framing: bytes
) -> None:
    pool, _ = provide(answer(b"HTTP/1.1 200 OK\r\n" + framing + b"\r\n{}"))
    error = fails(pool, limit=LIMIT)
    assert error.message.endswith("did not answer in HTTP/1.1")


@pytest.mark.parametrize("status", [b"204 No Content", b"304 Not Modified"])
def test_a_204_or_304_that_declares_a_length_above_the_limit_has_no_body(
    provide: Callable[..., tuple[Pool, Provider]], status: bytes
) -> None:
    head = b"HTTP/1.1 " + status + b"\r\nContent-Length: 65\r\n\r\n"
    pool, provider = provide(answer(head), answer(OK))
    assert call(pool, limit=LIMIT) == Response(int(status[:3]), b"")
    assert call(pool, limit=LIMIT) == Response(200, b"{}")
    assert provider.opened == 2


class Counted(socket.socket):
    """The client's end of a connection, which counts the bytes it takes."""

    taken = 0

    def recv_into(self, *args: Any, **kwargs: Any) -> int:  # noqa: ANN401
        received = super().recv_into(*args, **kwargs)
        self.taken += received
        return received


def flood(head: bytes, unit: bytes) -> Script:
    """Answer with ``head``, then ``unit`` until the client closes, or 16 MiB
    of it: a client that does not refuse the body then fails the test instead
    of filling the memory.
    """

    def script(sock: socket.socket) -> None:
        read_request(sock)
        sock.sendall(head)
        for _ in range(16 * 1024 * 1024 // len(unit)):
            sock.sendall(unit)

    return script


# Bodies far above the limit, by framing; the lines are as long as the table
# admits, so the client holds the most it ever does past the limit.
FLOODS = {
    "a declared length": (LENGTH % 10**10, b"a" * 65536),
    "chunks": (CHUNKED, b"ffff\r\n" + b"a" * 65535 + b"\r\n"),
    "one-byte chunks": (CHUNKED, b"1\r\na\r\n" * 9999),
    "long size lines": (CHUNKED, b"1;" + b"a" * 65532 + b"\r\na\r\n"),
    "long trailer lines": (CHUNKED + b"0\r\n", b"X-A: " + b"a" * 65529 + b"\r\n"),
    "to the end of the connection": (TO_END, b"a" * 65536),
}


@pytest.mark.spec("HTTP-48")
@pytest.mark.parametrize(("head", "unit"), FLOODS.values(), ids=FLOODS.keys())
def test_the_client_takes_at_most_the_limit_and_128_kib_and_closes(
    provide: Callable[..., tuple[Pool, Provider]], head: bytes, unit: bytes
) -> None:
    pool, provider = provide(flood(head, unit), answer(OK))
    opened: list[Counted] = []

    def opener(until: float) -> socket.socket:
        opened.append(Counted(fileno=provider.open(until).detach()))
        return opened[-1]

    pool._opener = opener
    limit = 200_000
    assert refuses(pool, limit).status == 200
    after_the_head = opened[0].taken - (head.index(b"\r\n\r\n") + 4)
    assert after_the_head <= limit + SLACK
    assert opened[0].fileno() == -1
    assert call(pool) == Response(200, b"{}")
    assert provider.opened == 2


@pytest.mark.spec("TRN-64")
@pytest.mark.parametrize(
    "sent",
    [LENGTH % 64 + b"a" * 63, CHUNKED + b"5\r\n{}", TO_END + b"a" * 64],
    ids=["a declared length", "a chunk", "to the end of the connection"],
)
def test_a_deadline_before_the_limit_is_passed_is_a_timeout(
    provide: Callable[..., tuple[Pool, Provider]],
    monkeypatch: pytest.MonkeyPatch,
    sent: bytes,
) -> None:
    clock = Clock()
    monkeypatch.setattr(_http, "_now", clock)
    pool, _ = provide(answer_and_wait(sent))
    error = fails(pool, deadline=clock.at + 0.2, limit=LIMIT)
    assert (error.kind, error.message, error.phase) == ("timeout", _LATE, "reading")


def test_the_limit_is_4_mib_unless_another_or_none_is_given(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    assert _http.BODY_LIMIT == 4194304
    body = b"a" * 4194305
    pool, _ = provide(answer(LENGTH % len(body) + body))
    assert call(pool, limit=None) == Response(200, body)
    pool, _ = provide(answer_and_wait(LENGTH % len(body)))
    assert exchange(pool, TARGET, lambda: FIELDS, BODY, now() + 30) == Oversized(
        200, 4194304, 4194305
    )


# Persistence


@pytest.mark.parametrize(
    ("response", "kept"),
    [
        (OK, True),
        (
            b"HTTP/1.1 200 OK\r\nConnection: x-unclosed\r\nContent-Length: 2\r\n\r\n{}",
            True,
        ),
        (
            b"HTTP/1.1 200 OK\r\nConnection: keep-alive\r\nConnection: close\r\n"
            b"Content-Length: 2\r\n\r\n{}",
            False,
        ),
        (
            b"HTTP/1.1 200 OK\r\nConnection: Upgrade, CLOSE\r\n"
            b"Content-Length: 2\r\n\r\n{}",
            False,
        ),
        (b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\n{}", False),
        (
            b"HTTP/1.0 200 OK\r\nKeep-Alive: timeout=5\r\nContent-Length: 2\r\n\r\n{}",
            False,
        ),
        (
            b"HTTP/1.0 200 OK\r\nConnection: Keep-Alive\r\nContent-Length: 2\r\n\r\n{}",
            True,
        ),
        (b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n", True),
        (b"HTTP/1.1 204 No Content\r\n\r\n", True),
    ],
    ids=[
        "1.1",
        "x-unclosed",
        "close after keep-alive",
        "close in a list",
        "1.0",
        "1.0 Keep-Alive field",
        "1.0 keep-alive",
        "204 length 0",
        "204",
    ],
)
def test_a_connection_is_kept_only_as_its_connection_options_say(
    provide: Callable[..., tuple[Pool, Provider]], response: bytes, kept: bool
) -> None:
    pool, provider = provide(answer(response, OK), answer(OK))
    call(pool)
    assert call(pool) == Response(200, b"{}")
    assert provider.opened == (1 if kept else 2)


@pytest.mark.parametrize(
    "head",
    [
        b"HTTP/1.1 204 No Content\r\nContent-Length: 5\r\n\r\n",
        b"HTTP/1.1 304 Not Modified\r\nTransfer-Encoding: chunked\r\n\r\n",
    ],
)
def test_a_204_or_304_has_no_body_and_with_framing_is_not_kept(
    provide: Callable[..., tuple[Pool, Provider]], head: bytes
) -> None:
    pool, provider = provide(answer(head + b"hello"), answer(OK))
    assert call(pool).body == b""
    assert call(pool) == Response(200, b"{}")
    assert provider.opened == 2


def test_bytes_past_the_response_keep_the_connection_out_of_the_pool(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, provider = provide(
        answer(OK + b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nstale", OK),
        answer(OK),
    )
    assert call(pool) == Response(200, b"{}")
    assert call(pool) == Response(200, b"{}")
    assert provider.opened == 2


# The deadline in every phase (TRN-64). Its time starts when the call reaches
# the phase under test: from the call's start, a busy machine could use it up in
# an earlier phase (T3). Where the wait is real, the deadline is under a second
# and the peer holds for ten, so a bound of five tells the two apart.


@pytest.fixture
def held_resolver(monkeypatch: pytest.MonkeyPatch) -> Iterator[HeldResolver]:
    """A resolver that answers only when the test ends."""
    resolver = HeldResolver(monkeypatch)
    yield resolver
    resolver.release()


@pytest.mark.spec("TRN-64")
def test_the_deadline_bounds_name_resolution(held_resolver: HeldResolver) -> None:
    pool = Pool(Origin.parse("http://inventory.test"))
    started = held_resolver.clock.at
    error = fails(pool, deadline=started + 0.2)
    assert (error.kind, error.message, error.phase) == (
        "timeout",
        _NOT_SENT,
        "before writing",
    )
    assert held_resolver.clock.at == started + 0.2
    assert held_resolver.asked == ["inventory.test"]


@pytest.mark.spec("TRN-64")
def test_the_connect_cap_bounds_a_call_with_no_deadline(
    held_resolver: HeldResolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_http, "CONNECT_CAP", 0.2)
    error = fails(Pool(Origin.parse("http://inventory.test")))
    assert (error.kind, error.message) == (
        "unavailable",
        "the provider at http://inventory.test could not be reached: "
        "no connection within 0.2 seconds",
    )


@pytest.mark.spec("TRN-64")
def test_the_earlier_of_the_cap_and_the_deadline_decides_the_kind(
    held_resolver: HeldResolver, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_http, "CONNECT_CAP", 0.2)
    pool = Pool(Origin.parse("http://inventory.test"))
    error = fails(pool, deadline=held_resolver.clock.at + 5)
    assert error.kind == "unavailable"


@pytest.fixture
def unaccepting() -> Iterator[tuple[str, int]]:
    """A listening socket whose queue is full, so a connect never completes."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(0)
    address = listener.getsockname()
    filler = socket.create_connection(address)
    yield address
    filler.close()
    listener.close()


@pytest.mark.spec("TRN-64")
def test_the_deadline_bounds_connecting(unaccepting: tuple[str, int]) -> None:
    pool = Pool(Origin.parse(f"http://127.0.0.1:{unaccepting[1]}"))
    started = now()
    error = fails(pool, deadline=started + 0.3)
    assert (error.kind, error.message) == ("timeout", _NOT_SENT)
    assert now() - started < 5


@pytest.mark.spec("TRN-64")
def test_the_deadline_bounds_the_tls_handshake(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, _ = provide(hold, url="https://inventory.test")
    started = now()
    error = fails(pool, deadline=started + 0.3)
    assert (error.kind, error.message, error.phase) == (
        "timeout",
        _NOT_SENT,
        "before writing",
    )
    assert now() - started < 5


@pytest.mark.spec("TRN-64")
def test_the_deadline_bounds_writing(
    provide: Callable[..., tuple[Pool, Provider]], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(_http, "_now", clock)
    pool, _ = provide(hold)
    started = now()
    error = fails(pool, deadline=clock.at + 0.3, body=b"[" + b"0," * 2_000_000 + b"0]")
    assert (error.kind, error.message, error.phase) == ("timeout", _LATE, "writing")
    assert now() - started < 5


def drip(head: bytes, drops: bytes, read: list[float]) -> Script:
    """Send ``drops`` a byte at a time, and note when the request was read."""

    def script(sock: socket.socket) -> None:
        read_request(sock)
        read.append(now())
        sock.sendall(head)
        wait = threading.Event()
        for byte in drops:
            if wait.wait(0.05):
                return
            sock.sendall(bytes([byte]))

    return script


@pytest.mark.spec("TRN-64")
@pytest.mark.parametrize(
    ("head", "drops"),
    [
        (
            b"HTTP/1.1 200 OK\r\n",
            b"X-Drip: " + b"a" * 200 + b"\r\nContent-Length: 0\r\n\r\n",
        ),
        (b"HTTP/1.1 200 OK\r\nContent-Length: 200\r\n\r\n", b"a" * 200),
    ],
    ids=["header", "body"],
)
def test_the_deadline_cuts_a_drip(
    provide: Callable[..., tuple[Pool, Provider]],
    monkeypatch: pytest.MonkeyPatch,
    head: bytes,
    drops: bytes,
) -> None:
    read: list[float] = []
    monkeypatch.setattr(_http, "_now", lambda: now() - read[0] if read else -10.0)
    pool, _ = provide(drip(head, drops, read))
    error = fails(pool, deadline=0.3)
    assert (error.kind, error.message, error.phase) == ("timeout", _LATE, "reading")
    assert now() - read[0] < 5


@pytest.mark.spec("TRN-64")
def test_a_deadline_reached_exactly_opens_nothing(
    provide: Callable[..., tuple[Pool, Provider]], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(_http, "_now", clock)
    pool, provider = provide()
    error = fails(pool, deadline=clock.at)
    assert (error.kind, error.message) == ("timeout", _NOT_SENT)
    assert provider.opened == 0


@pytest.mark.spec("TRN-64")
def test_a_deadline_reached_exactly_on_a_ready_connection_touches_no_socket(
    provide: Callable[..., tuple[Pool, Provider]], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[bytes] = []

    def script(sock: socket.socket) -> None:
        read_request(sock)
        sock.sendall(OK)
        seen.append(read_request(sock))

    clock = Clock()
    monkeypatch.setattr(_http, "_now", clock)
    pool, provider = provide(script)
    call(pool)
    error = fails(pool, deadline=clock.at)
    assert (error.kind, error.message, error.phase) == ("timeout", _LATE, "writing")
    provider.finish()
    assert seen == [b""]


def test_a_budget_under_1_ms_sends_nothing_and_keeps_the_connection(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, provider = provide(answer(OK))
    error = fails(pool, fields=lambda: None)
    assert (error.kind, error.message, error.phase) == (
        "timeout",
        _NOT_SENT,
        "before writing",
    )
    assert call(pool) == Response(200, b"{}")
    assert provider.opened == 1


# Never sent twice (TRN-65)


@pytest.mark.spec("TRN-65")
def test_a_connection_that_ends_after_the_request_is_not_sent_again(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, provider = provide(lambda sock: read_request(sock) and None)
    error = fails(pool)
    assert (error.kind, error.phase) == ("unavailable", "reading")
    assert error.message == (
        "the connection to the provider at http://inventory.test failed before "
        "the response was complete"
    )
    assert provider.opened == 1


@pytest.mark.spec("TRN-65")
def test_a_first_send_refused_on_a_reused_connection_moves_to_one_new_connection(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    ends: list[socket.socket] = []

    def first(sock: socket.socket) -> None:
        read_request(sock)
        ends.append(sock)  # before the answer, which lets the test go on
        sock.sendall(OK)
        provider.release.wait(10)

    pool, provider = provide(first, answer(OK))
    call(pool)
    readings: list[int] = []

    def fields() -> Sequence[tuple[str, str]]:
        readings.append(provider.opened)
        if len(readings) == 1:
            ends[0].shutdown(socket.SHUT_RDWR)
            ends[0].close()
        return FIELDS

    assert call(pool, fields=fields) == Response(200, b"{}")
    assert readings == [1, 2]
    assert provider.opened == 2


@pytest.mark.spec("TRN-65")
def test_a_first_send_refused_on_a_new_connection_is_not_replaced(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, provider = provide(lambda sock: None)
    readings: list[int] = []

    def fields() -> Sequence[tuple[str, str]]:
        readings.append(1)
        provider.threads[0].join(5)
        return FIELDS

    error = fails(pool, fields=fields)
    assert (error.kind, error.phase) == ("unavailable", "writing")
    assert readings == [1]
    assert provider.opened == 1


@pytest.mark.spec("TRN-65")
def test_the_replacement_connection_is_the_only_one(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    ends: list[socket.socket] = []

    def first(sock: socket.socket) -> None:
        read_request(sock)
        ends.append(sock)  # before the answer, which lets the test go on
        sock.sendall(OK)
        provider.release.wait(10)

    pool, provider = provide(first, lambda sock: None)
    call(pool)

    def fields() -> Sequence[tuple[str, str]]:
        if provider.opened == 1:
            ends[0].shutdown(socket.SHUT_RDWR)
            ends[0].close()
        else:
            provider.threads[1].join(5)
        return FIELDS

    error = fails(pool, fields=fields)
    assert (error.kind, error.phase) == ("unavailable", "writing")
    assert provider.opened == 2


@pytest.mark.spec("TRN-65")
def test_an_early_refusal_while_writing_is_read(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    refusal = (
        b'HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Bearer realm="neolith"\r\n'
        b"Content-Length: 2\r\n\r\n{}"
    )

    def script(sock: socket.socket) -> None:
        data = b""
        while b"\r\n\r\n" not in data:
            data += sock.recv(65536)
        sock.sendall(refusal)

    pool, provider = provide(script, answer(OK))
    assert call(pool, body=b"[" + b"0," * 2_000_000 + b"0]") == Response(401, b"{}")
    assert pool._idle == []
    assert call(pool) == Response(200, b"{}")
    assert provider.opened == 2


@pytest.mark.spec("TRN-65")
def test_a_reset_while_writing_with_nothing_to_read_is_unavailable(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    def script(sock: socket.socket) -> None:
        sock.recv(65536)

    pool, provider = provide(script)
    error = fails(pool, body=b"[" + b"0," * 2_000_000 + b"0]")
    assert (error.kind, error.phase) == ("unavailable", "writing")
    assert error.message.endswith("failed before the response was complete")
    assert provider.opened == 1


# The pool


def test_the_newest_idle_connection_is_reused(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, provider = provide(answer(OK, OK))
    call(pool)
    call(pool)
    assert provider.opened == 1


def test_an_idle_connection_expires(
    provide: Callable[..., tuple[Pool, Provider]], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(_http, "_now", clock)
    pool, provider = provide(answer(OK, OK), answer(OK))
    call(pool)
    clock.at += _http.IDLE_EXPIRY + 0.001
    call(pool)
    assert provider.opened == 2


def test_an_idle_connection_kept_for_exactly_the_expiry_is_reused(
    provide: Callable[..., tuple[Pool, Provider]], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(_http, "_now", clock)
    pool, provider = provide(answer(OK, OK))
    call(pool)
    clock.at += _http.IDLE_EXPIRY
    call(pool)
    assert provider.opened == 1


def test_a_stale_pooled_connection_is_dropped_before_writing(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, provider = provide(answer(OK), answer(OK))
    call(pool)
    provider.threads[0].join(5)
    assert call(pool) == Response(200, b"{}")
    assert provider.opened == 2


def test_at_most_ten_idle_connections_are_kept_newest_first() -> None:
    pool = Pool(Origin.parse("http://inventory.test"))
    pairs = [socket.socketpair() for _ in range(_http.IDLE_LIMIT + 1)]
    connections = [_http._Connection(a) for a, _ in pairs]
    for connection in connections:
        pool.give(connection)
    assert [held for held, _ in pool._idle] == connections[1:]
    assert connections[0].sock.fileno() == -1
    assert all(connection.sock.fileno() != -1 for connection in connections[1:])
    assert pool.take() is connections[-1]
    pool.close()
    assert all(connection.sock.fileno() == -1 for connection in connections[1:-1])
    connections[-1].close()
    for _, b in pairs:
        b.close()


def test_a_closed_pool_closes_a_connection_given_back() -> None:
    pool = Pool(Origin.parse("http://inventory.test"))
    a, b = socket.socketpair()
    pool.close()
    pool.give(_http._Connection(a))
    assert a.fileno() == -1
    assert pool.take() is None
    b.close()


def test_a_pool_starts_empty_in_another_process() -> None:
    pool = Pool(Origin.parse("http://inventory.test"))
    a, b = socket.socketpair()
    pool.give(_http._Connection(a))
    pool._pid = -1
    assert pool.take() is None
    assert a.fileno() == -1
    b.close()


def test_one_pool_per_origin_and_one_tls_context_built_at_the_first_https(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[ssl.SSLContext] = []

    def make() -> ssl.SSLContext:
        built.append(ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
        return built[-1]

    monkeypatch.setattr(_http, "_make_context", make)
    pools = Pools()
    plain = pools.pool(Origin.parse("http://a.test"))
    assert built == []
    first = pools.pool(Origin.parse("https://a.test"))
    second = pools.pool(Origin.parse("https://b.test:8443"))
    assert pools.pool(Origin.parse("http://a.test")) is plain
    assert first.context is second.context is built[0]
    assert len(built) == 1
    pools.close()


@pytest.mark.parametrize(
    "url",
    [
        "ftp://a.test",
        "http://a.test/",
        "http://A.test",
        "http://a.test:0",
        "http://a.test:65536",
        "http://user@a.test",
        "http://[::1",
        "http://[fe80::1%25eth0]",
        "http://a_b.test",
        "http://a.test:80\r\n",
        "http://[1.2.3.4]",
    ],
)
def test_an_origin_outside_the_url_grammar_is_refused(url: str) -> None:
    with pytest.raises(ValueError, match="url"):
        Origin.parse(url)


@pytest.mark.parametrize(
    ("url", "host", "port", "authority"),
    [
        ("http://a.test", "a.test", 80, "a.test"),
        ("https://a.test", "a.test", 443, "a.test"),
        ("https://a.test:8443", "a.test", 8443, "a.test:8443"),
        ("http://127.0.0.1:8000", "127.0.0.1", 8000, "127.0.0.1:8000"),
        ("http://[::1]:8000", "::1", 8000, "[::1]:8000"),
    ],
)
def test_an_origin_is_read_as_written(
    url: str, host: str, port: int, authority: str
) -> None:
    origin = Origin.parse(url)
    assert (origin.host, origin.port, origin.authority) == (host, port, authority)


# Resolution and connecting, on this machine only


@pytest.fixture
def server() -> Iterator[Callable[[str], tuple[socket.socket, list[bytes]]]]:
    made: list[tuple[socket.socket, threading.Thread]] = []

    def listen(host: str) -> tuple[socket.socket, list[bytes]]:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        listener = socket.socket(family)
        listener.bind((host, 0))
        listener.listen(8)
        seen: list[bytes] = []

        def serve() -> None:
            with contextlib.suppress(OSError):
                while True:
                    sock, _ = listener.accept()
                    with sock:
                        seen.append(read_request(sock))
                        sock.sendall(
                            b"HTTP/1.1 200 OK\r\nConnection: close\r\n"
                            b"Content-Length: 2\r\n\r\n{}"
                        )

        thread = threading.Thread(target=serve)
        thread.start()
        made.append((listener, thread))
        return listener, seen

    yield listen
    for listener, thread in made:
        with contextlib.suppress(OSError):
            listener.shutdown(socket.SHUT_RDWR)
        listener.close()
        thread.join(5)


def test_an_address_is_never_resolved(
    server: Callable[[str], tuple[socket.socket, list[bytes]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_http, "_getaddrinfo", lambda *a: pytest.fail("resolved"))
    listener, seen = server("127.0.0.1")
    pool = Pool(Origin.parse(f"http://127.0.0.1:{listener.getsockname()[1]}"))
    assert call(pool) == Response(200, b"{}")
    assert len(seen) == 1


def test_localhost_is_resolved_and_reached(
    server: Callable[[str], tuple[socket.socket, list[bytes]]],
) -> None:
    listener, _ = server("127.0.0.1")
    pool = Pool(Origin.parse(f"http://localhost:{listener.getsockname()[1]}"))
    assert call(pool, deadline=now() + 5) == Response(200, b"{}")


def test_ipv6_loopback_is_reached(
    server: Callable[[str], tuple[socket.socket, list[bytes]]],
) -> None:
    loopback.require_ipv6()
    listener, _ = server("::1")
    pool = Pool(Origin.parse(f"http://[::1]:{listener.getsockname()[1]}"))
    assert call(pool) == Response(200, b"{}")


def test_a_connection_has_nodelay_and_keepalive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    pool = Pool(Origin.parse(f"http://127.0.0.1:{listener.getsockname()[1]}"))
    sock = pool._opener(now() + 5)
    accepted, _ = listener.accept()
    assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
    assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
    if hasattr(socket, "TCP_KEEPIDLE"):
        assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE) == 60
        assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL) == 10
        assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT) == 6
    for item in (sock, accepted, listener):
        item.close()


def test_a_refused_port_is_unavailable() -> None:
    with loopback.refusing() as port:
        error = fails(Pool(Origin.parse(f"http://127.0.0.1:{port}")))
    assert (error.kind, error.message) == (
        "unavailable",
        f"the provider at http://127.0.0.1:{port} could not be reached: "
        "no address accepted a connection",
    )
    assert error.cause.startswith("ConnectionRefusedError")


def test_a_name_that_does_not_resolve_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def resolve(*args: object) -> list[object]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(_http, "_getaddrinfo", resolve)
    error = fails(Pool(Origin.parse("http://inventory.test")))
    assert error.message == (
        "the provider at http://inventory.test could not be reached: "
        "its name did not resolve"
    )


def _two_addresses(
    monkeypatch: pytest.MonkeyPatch, second: tuple[str, int]
) -> tuple[Clock, list[float | None]]:
    """A name with two addresses, of which the first never answers a connect.

    That connect takes no real time: the clock moves by as long as it was to
    last, and the list has each such wait.
    """
    first = ("192.0.2.1", 80)
    clock = Clock()
    waits: list[float | None] = []

    class Unanswered(socket.socket):
        def connect(self, address: tuple[Any, ...] | str | Buffer) -> None:
            if address != first:
                return super().connect(address)
            wait = self.gettimeout()
            waits.append(wait)
            clock.at += wait or 0
            raise TimeoutError

    def resolve(*args: object) -> list[object]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", first),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", second),
        ]

    sockets = SimpleNamespace(**{**vars(socket), "socket": Unanswered})
    monkeypatch.setattr(_http, "socket", sockets)
    monkeypatch.setattr(_http, "_now", clock)
    monkeypatch.setattr(_http, "_getaddrinfo", resolve)
    return clock, waits


@pytest.mark.spec("TRN-64")
def test_each_address_gets_its_share_of_the_connect_phase(
    monkeypatch: pytest.MonkeyPatch,
    server: Callable[[str], tuple[socket.socket, list[bytes]]],
) -> None:
    listener, seen = server("127.0.0.1")
    clock, waits = _two_addresses(monkeypatch, listener.getsockname())
    pool = Pool(Origin.parse("http://inventory.test"))
    assert call(pool, deadline=clock.at + 8).status == 200
    assert waits == [4]
    assert len(seen) == 1


@pytest.mark.spec("TRN-64")
def test_the_share_is_at_least_the_floor(
    monkeypatch: pytest.MonkeyPatch,
    server: Callable[[str], tuple[socket.socket, list[bytes]]],
) -> None:
    listener, seen = server("127.0.0.1")
    clock, waits = _two_addresses(monkeypatch, listener.getsockname())
    pool = Pool(Origin.parse("http://inventory.test"))
    error = fails(pool, deadline=clock.at + _http.PER_ADDRESS)
    assert (error.kind, error.message) == ("timeout", _NOT_SENT)
    assert waits == [_http.PER_ADDRESS]
    assert seen == []


class CountingEvent(threading.Event):
    """An event that counts the callers waiting on it."""

    waiting = 0
    changed = threading.Condition()

    def wait(self, timeout: float | None = None) -> bool:
        with CountingEvent.changed:
            CountingEvent.waiting += 1
            CountingEvent.changed.notify_all()
        return super().wait(timeout)


def test_calls_that_need_one_name_share_its_resolution(
    monkeypatch: pytest.MonkeyPatch,
    server: Callable[[str], tuple[socket.socket, list[bytes]]],
) -> None:
    listener, _ = server("127.0.0.1")
    address = listener.getsockname()
    release = threading.Event()
    asked: list[str] = []

    def resolve(host: str, *args: object) -> list[object]:
        asked.append(host)
        release.wait(10)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", address)]

    real = _http._Lookup

    def lookup() -> _http._Lookup:
        made = real()
        made.done = CountingEvent()
        return made

    monkeypatch.setattr(_http, "_getaddrinfo", resolve)
    monkeypatch.setattr(_http, "_Lookup", lookup)
    monkeypatch.setattr(CountingEvent, "waiting", 0)
    pool = Pool(Origin.parse("http://inventory.test"))
    results: list[int] = []
    callers = [
        threading.Thread(
            target=lambda: results.append(call(pool, deadline=now() + 10).status)
        )
        for _ in range(2)
    ]
    for caller in callers:
        caller.start()
    with CountingEvent.changed:
        assert CountingEvent.changed.wait_for(lambda: CountingEvent.waiting == 2, 10)
    release.set()
    for caller in callers:
        caller.join(10)
    assert results == [200, 200]
    assert asked == ["inventory.test"]
    assert pool._lookup is None
    pool.close()


@pytest.mark.filterwarnings(
    "ignore:This process .* is multi-threaded:DeprecationWarning"
)
@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork is POSIX only")
def test_a_forked_child_resolves_on_its_own_while_the_parents_resolution_is_in_flight(
    monkeypatch: pytest.MonkeyPatch,
    server: Callable[[str], tuple[socket.socket, list[bytes]]],
) -> None:
    listener, seen = server("127.0.0.1")
    address = listener.getsockname()
    parent = os.getpid()
    release = threading.Event()
    entered = threading.Event()

    def resolve(host: str, *args: object) -> list[object]:
        if os.getpid() == parent:
            entered.set()
            release.wait(10)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", address)]

    monkeypatch.setattr(_http, "_getaddrinfo", resolve)
    pool = Pool(Origin.parse("http://inventory.test"))
    caller = threading.Thread(target=lambda: call(pool, deadline=now() + 10))
    caller.start()
    assert entered.wait(10)
    child = os.fork()
    if child == 0:  # pragma: no cover (the child's outcome is its exit status)
        status = 1
        try:
            status = 0 if call(pool, deadline=now() + 3).status == 200 else 2
        finally:
            os._exit(status)
    _, code = os.waitpid(child, 0)
    release.set()
    caller.join(10)
    pool.close()
    assert os.waitstatus_to_exitcode(code) == 0
    assert len(seen) == 2


# The standard library, Django and Pydantic need the hook on Linux, so they
# load first: the import that fails without it must be the package's own.
_WITHOUT_REGISTER_AT_FORK = """
import asyncio, os, random, ssl, threading
import django.db, pydantic

del os.register_at_fork

import neolith
from neolith import _http

print(_http.__name__)
"""


def test_the_package_imports_where_the_platform_has_no_fork_hook() -> None:
    # Without os.fork no child inherits a pool, so there is nothing to reset.
    ran = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _WITHOUT_REGISTER_AT_FORK],
        capture_output=True,
        text=True,
        check=False,
        env={"PYTHONPATH": os.pathsep.join(sys.path)},
    )
    assert (ran.stdout.strip(), ran.stderr[-600:]) == ("neolith._http", "")


# No frame of the client reaches an error report


def _view(pool: Pool) -> str:
    try:
        exchange(pool, TARGET, lambda: FIELDS, b"[" + b"0," * 2_000_000 + b"0]", None)
    except ClientError:
        return ExceptionReporter(None, *sys.exc_info()).get_traceback_html()
    return ""


@override_settings(DEBUG=True)
def test_a_failure_while_writing_leaves_no_token_in_the_technical_500_page(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, _ = provide(lambda sock: sock.recv(65536) and None)
    page = _view(pool)
    assert "failed before the response was complete" in page
    assert TOKEN.split()[1] not in page
    assert "c2VjcmV0" not in page


def test_a_client_error_carries_no_cause_and_no_context(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, _ = provide(lambda sock: sock.recv(65536) and None)
    error = fails(pool, body=b"[" + b"0," * 2_000_000 + b"0]")
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.__traceback__ is not None
    frames = []
    tb: TracebackType | None = error.__traceback__
    while tb is not None:
        frames.append(tb.tb_frame.f_code.co_name)
        tb = tb.tb_next
    assert frames[-1] == "exchange"


@pytest.mark.spec("TRN-64")
def test_a_deadline_reached_between_connecting_and_the_handshake_ends_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    monkeypatch.setattr(_http, "_now", clock)
    ends: list[socket.socket] = []

    def opener(until: float) -> socket.socket:
        client, server = socket.socketpair()
        ends.extend((client, server))
        clock.at = until
        return client

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    pool = Pool(Origin.parse("https://inventory.test"), context, opener=opener)
    error = fails(pool, deadline=clock.at + 1)
    assert (error.kind, error.message) == ("timeout", _NOT_SENT)
    assert ends[0].fileno() == -1
    ends[1].close()


@pytest.mark.parametrize(
    ("url", "context"),
    [("http://a.test", True), ("https://a.test", False)],
)
def test_a_pool_has_a_tls_context_exactly_for_https(url: str, context: bool) -> None:
    with pytest.raises(ValueError, match="TLS context"):
        Pool(
            Origin.parse(url),
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT) if context else None,
        )


@pytest.mark.parametrize("poll", [True, False], ids=["poll", "select"])
def test_an_idle_connection_with_something_to_read_is_dropped(
    monkeypatch: pytest.MonkeyPatch, poll: bool
) -> None:
    if not poll:
        monkeypatch.delattr(select, "poll", raising=False)
    pool = Pool(Origin.parse("http://inventory.test"))
    quiet, quiet_peer = socket.socketpair()
    spoken, spoken_peer = socket.socketpair()
    spoken_peer.sendall(b"HTTP/1.1 408 Request Timeout\r\n\r\n")
    pool.give(_http._Connection(quiet))
    pool.give(_http._Connection(spoken))
    taken = pool.take()
    assert taken is not None
    assert taken.sock is quiet
    assert spoken.fileno() == -1
    taken.close()
    for sock in (quiet_peer, spoken_peer):
        sock.close()


def test_an_idle_connection_whose_socket_is_gone_is_dropped() -> None:
    pool = Pool(Origin.parse("http://inventory.test"))
    a, b = socket.socketpair()
    connection = _http._Connection(a)
    pool.give(connection)
    a.close()
    assert pool.take() is None
    b.close()


def test_a_client_error_copies_and_pickles_with_its_fields() -> None:
    error = ClientError("unavailable", "m", "reading", "OSError: 'x'")
    for copied in (
        copy.copy(error),
        copy.deepcopy(error),
        pickle.loads(pickle.dumps(error)),  # noqa: S301 (bytes this test wrote)
    ):
        assert (copied.kind, copied.message, copied.phase, copied.cause) == (
            "unavailable",
            "m",
            "reading",
            "OSError: 'x'",
        )


@pytest.mark.spec("HTTP-6", "TRN-64")
@pytest.mark.parametrize(
    "line",
    [
        b"X-A:" + b" " * 65000 + b"\x01",
        b"X-A:" + b"\t" * 65000 + b"\x01",
        b"X-A: a" + b" a" * 32000 + b"\x01",
        b"X" * 65000 + b" :",
    ],
    ids=["spaces", "tabs", "words", "name"],
)
def test_a_hostile_field_line_is_refused_in_linear_time(
    provide: Callable[..., tuple[Pool, Provider]], line: bytes
) -> None:
    pool, _ = provide(answer(b"HTTP/1.1 200 OK\r\n" + line + b"\r\n\r\n"))
    started = time.thread_time()  # this thread's own work, not its waits
    error = fails(pool, deadline=now() + 30)
    assert error.message.endswith("did not answer in HTTP/1.1")
    assert time.thread_time() - started < 1


@pytest.mark.filterwarnings(
    "ignore:This process .* is multi-threaded:DeprecationWarning"
)
@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork is POSIX only")
def test_a_forked_child_gets_a_pool_while_another_thread_held_the_setups_lock() -> None:
    pools = Pools()
    held = threading.Event()
    release = threading.Event()

    def hold_the_lock() -> None:
        with pools._lock:
            held.set()
            release.wait(10)

    holder = threading.Thread(target=hold_the_lock)
    holder.start()
    assert held.wait(10)
    child = os.fork()
    if child == 0:  # pragma: no cover (the child's outcome is its exit status)
        status = 1
        try:
            pool = pools.pool(Origin.parse("http://b.test"))
            status = 0 if pool.take() is None else 2
        finally:
            os._exit(status)
    release.set()
    holder.join(10)
    waited = threading.Event()
    for _ in range(100):
        done, code = os.waitpid(child, os.WNOHANG)
        if done:
            break
        waited.wait(0.05)
    else:
        os.kill(child, 9)
        os.waitpid(child, 0)
        pytest.fail("the child waited on the parent's lock")
    assert os.waitstatus_to_exitcode(code) == 0
    pools.close()


def test_a_resolution_thread_that_cannot_start_is_unavailable_and_forgotten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = threading.Thread.start
    refused: list[str] = []

    def start(thread: threading.Thread) -> None:
        if not refused:
            refused.append(thread.name)
            raise RuntimeError("can't start new thread")
        real(thread)

    def resolve(*args: object) -> list[object]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(threading.Thread, "start", start)
    monkeypatch.setattr(_http, "_getaddrinfo", resolve)
    pool = Pool(Origin.parse("http://inventory.test"))
    first = fails(pool, deadline=now() + 5)
    assert first.message.endswith("could not be reached: its name did not resolve")
    assert first.cause.startswith("RuntimeError")
    assert pool._lookup is None
    second = fails(pool, deadline=now() + 5)
    assert second.message.endswith("could not be reached: its name did not resolve")
    assert second.cause.startswith("gaierror")
    assert refused == ["neolith-resolve"]


class GatedLock:
    """A lock at which the thread named "giver" stops until the test lets it on."""

    def __init__(self) -> None:
        self.inner = threading.Lock()
        self.arrived = threading.Event()
        self.gate = threading.Event()

    def __enter__(self) -> None:
        if threading.current_thread().name == "giver":
            self.arrived.set()
            self.gate.wait(10)
        self.inner.acquire()

    def __exit__(self, *exc: object) -> None:
        self.inner.release()


def test_a_connection_given_back_while_the_pool_closes_is_closed() -> None:
    pool = Pool(Origin.parse("http://inventory.test"))
    gated = GatedLock()
    pool._lock = gated  # type: ignore[assignment]
    a, b = socket.socketpair()
    giver = threading.Thread(
        target=pool.give, args=(_http._Connection(a),), name="giver"
    )
    giver.start()
    assert gated.arrived.wait(10)
    pool.close()
    gated.gate.set()
    giver.join(10)
    assert a.fileno() == -1
    assert pool._idle == []
    b.close()


@pytest.mark.parametrize("raised", [MemoryError, KeyboardInterrupt])
def test_any_failure_to_start_the_resolution_thread_is_forgotten(
    monkeypatch: pytest.MonkeyPatch, raised: type[BaseException]
) -> None:
    real = threading.Thread.start
    refused: list[str] = []

    def start(thread: threading.Thread) -> None:
        if not refused:
            refused.append(thread.name)
            raise raised
        real(thread)

    def resolve(*args: object) -> list[object]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(threading.Thread, "start", start)
    monkeypatch.setattr(_http, "_getaddrinfo", resolve)
    pool = Pool(Origin.parse("http://inventory.test"))
    with pytest.raises(raised):
        call(pool, deadline=now() + 5)
    assert pool._lookup is None
    second = fails(pool, deadline=now() + 5)
    assert second.message.endswith("could not be reached: its name did not resolve")
    assert second.cause.startswith("gaierror")


# No frame below exchange keeps the token, however the call ends


def _admitted_then_refused() -> list[tuple[str, str]]:
    return [*FIELDS, ("tracestate", "A=1")]


def _frames_below_exchange(error: BaseException) -> list[dict[str, object]]:
    seen: list[dict[str, object]] = []
    pending: list[BaseException | None] = [error]
    while pending:
        found = pending.pop()
        if found is None:
            continue
        tb: TracebackType | None = found.__traceback__
        below = found is not error
        while tb is not None:
            if below:
                seen.append(dict(tb.tb_frame.f_locals))
            below = below or tb.tb_frame.f_code is exchange.__code__
            tb = tb.tb_next
        pending.extend((found.__cause__, found.__context__))
    return seen


def _holds_token(frames: list[dict[str, object]]) -> bool:
    secret = TOKEN.split()[1]
    return any(secret in repr(value) for frame in frames for value in frame.values())


class Unexpected(Exception):
    """A failure no rule of the client names."""


@pytest.mark.parametrize("ending", ["refused field", "unexpected", "interrupt"])
def test_no_frame_below_exchange_keeps_the_token(
    provide: Callable[..., tuple[Pool, Provider]],
    monkeypatch: pytest.MonkeyPatch,
    ending: str,
) -> None:
    pool, _ = provide(answer(OK))
    fields: Callable[[], Sequence[tuple[str, str]]] = lambda: FIELDS  # noqa: E731
    if ending == "refused field":
        fields = _admitted_then_refused
        expected: type[BaseException] = ValueError
    else:
        expected = Unexpected if ending == "unexpected" else KeyboardInterrupt

        def send(*args: object, **kwargs: object) -> None:
            raise expected

        monkeypatch.setattr(_http, "_send", send)
    with pytest.raises(expected) as raised:
        exchange(pool, TARGET, fields, BODY, None)
    assert raised.value.__traceback__ is not None
    frames = _frames_below_exchange(raised.value)
    assert not _holds_token(frames)
    if ending == "refused field":
        assert raised.value.__context__ is None
        assert raised.value.__cause__ is None
        assert str(raised.value) == "the tracestate field does not match its grammar"


def test_a_client_error_leaves_no_frame_below_exchange(
    provide: Callable[..., tuple[Pool, Provider]],
) -> None:
    pool, _ = provide(lambda sock: sock.recv(65536) and None)
    with pytest.raises(ClientError) as raised:
        exchange(pool, TARGET, lambda: FIELDS, b"[" + b"0," * 200_000 + b"0]", None)
    assert _frames_below_exchange(raised.value) == []


# A resolution that outlives its callers

_LOOKUP = _http._Lookup


@pytest.mark.spec("TRN-64")
def test_a_resolution_every_caller_gave_up_on_is_forgotten(
    held_resolver: HeldResolver,
    monkeypatch: pytest.MonkeyPatch,
    server: Callable[[str], tuple[socket.socket, list[bytes]]],
) -> None:
    listener, seen = server("127.0.0.1")
    address = listener.getsockname()
    asked: list[str] = []

    def resolve(host: str, *args: object) -> list[object]:
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", address)]

    pool = Pool(Origin.parse("http://inventory.test"))
    try:
        error = fails(pool, deadline=held_resolver.clock.at + 0.2)
        assert (error.kind, error.message) == ("timeout", _NOT_SENT)
        assert pool._lookup is None
        # The first resolution is still held; the next call starts its own.
        with monkeypatch.context() as answering:
            answering.setattr(_http, "_getaddrinfo", resolve)
            answering.setattr(_http, "_Lookup", _LOOKUP)
            found = call(pool, deadline=held_resolver.clock.at + 30)
        assert found == Response(200, b"{}")
        assert held_resolver.asked == asked == ["inventory.test"]
        assert len(seen) == 1
    finally:
        pool.close()


# At most four resolutions of one origin's name (ADR 0039 Decision 5)


class Held:
    """One resolution of the stand-in resolver, which the test ends."""

    def __init__(self, thread: threading.Thread) -> None:
        self.thread = thread
        self.end = threading.Event()
        self.found = False


class Resolver:
    """A resolver that holds each resolution until the test ends that one.

    One that ends with a failure names its place in the order they began, so a
    test can tell whose failure a call took.

    The client's clock stands at ``at``. So a call that is to give up has its
    time at its wait for the name, however long the machine takes to get there
    (T3).
    """

    def __init__(self, address: tuple[object, ...]) -> None:
        self.at = now()
        self.address = address
        self.held: list[Held] = []
        self.changed = threading.Condition()
        self.over = False

    def __call__(self, host: str, *args: object) -> list[object]:
        held = Held(threading.current_thread())
        with self.changed:
            if self.over:
                raise socket.gaierror("the test is over")
            place = len(self.held)
            self.held.append(held)
            self.changed.notify_all()
        if not held.end.wait(30) or not held.found:
            raise socket.gaierror(f"resolution {place}")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", self.address)]

    def began(self, count: int) -> None:
        """Wait until ``count`` resolutions have begun, and no more have."""
        with self.changed:
            assert self.changed.wait_for(lambda: len(self.held) >= count, 10)
            assert len(self.held) == count

    def release(self, place: int, *, found: bool) -> None:
        """End one resolution, with addresses or a failure, and its thread."""
        held = self.held[place]
        held.found = found
        held.end.set()
        held.thread.join(10)
        assert not held.thread.is_alive()

    def fill(self, pool: Pool, count: int = 4) -> None:
        """Leave ``count`` resolutions running that no call waits on."""
        for _ in range(count):
            assert fails(pool, deadline=self.at + 0.05).kind == "timeout"
        assert len(pool._running) == count
        self.began(count)
        assert pool._lookup is None
        CountingEvent.waiting = 0

    def finish(self) -> None:
        """End every resolution, those that begin from now on too, and call."""
        with self.changed:
            self.over = True
        for held in self.held:
            held.end.set()
        threads = [held.thread for held in self.held]
        for thread in threads + [caller.thread for caller in Caller.started]:
            thread.join(10)
            assert not thread.is_alive()


class Caller:
    """A call on a thread of its own, and how it ended."""

    started: ClassVar[list["Caller"]] = []

    def __init__(self, pool: Pool) -> None:
        self.pool = pool
        self.outcome: Response | ClientError | None = None
        self.thread = threading.Thread(target=self._run)
        self.thread.start()
        Caller.started.append(self)

    def _run(self) -> None:
        try:
            self.outcome = call(self.pool, deadline=now() + 20)
        except ClientError as error:
            self.outcome = error

    def ended(self) -> Response | ClientError | None:
        self.thread.join(10)
        assert not self.thread.is_alive()
        return self.outcome


SERVED = Response(200, b"{}")


def waits(count: int) -> None:
    """Wait until calls have begun ``count`` waits since the last ``fill``."""
    with CountingEvent.changed:
        assert CountingEvent.changed.wait_for(
            lambda: CountingEvent.waiting >= count, 10
        )
        assert CountingEvent.waiting == count


def unresolved(outcome: object, place: int) -> None:
    """The call failed on resolution number ``place``, and on no other."""
    assert isinstance(outcome, ClientError)
    assert (outcome.kind, outcome.message) == (
        "unavailable",
        "the provider at http://inventory.test could not be reached: "
        "its name did not resolve",
    )
    assert outcome.cause == f"gaierror: 'resolution {place}'"


@pytest.fixture
def resolver(
    monkeypatch: pytest.MonkeyPatch,
    server: Callable[[str], tuple[socket.socket, list[bytes]]],
) -> Iterator[Resolver]:
    listener, _ = server("127.0.0.1")
    made = Resolver(listener.getsockname())
    real = _http._Lookup

    def lookup() -> _http._Lookup:
        counted = real()
        counted.done = CountingEvent()
        return counted

    monkeypatch.setattr(_http, "_now", lambda: made.at)
    monkeypatch.setattr(_http, "_getaddrinfo", made)
    monkeypatch.setattr(_http, "_Lookup", lookup)
    monkeypatch.setattr(CountingEvent, "waiting", 0)
    monkeypatch.setattr(Caller, "started", [])
    yield made
    made.finish()


@pytest.fixture
def capped(resolver: Resolver) -> Iterator[Pool]:
    """A pool that asks ``resolver``, which holds every resolution."""
    pool = Pool(Origin.parse("http://inventory.test"))
    yield pool
    resolver.finish()
    pool.close()


@pytest.mark.spec("TRN-64")
def test_calls_that_give_up_leave_at_most_four_resolutions(
    resolver: Resolver, capped: Pool
) -> None:
    for _ in range(12):
        error = fails(capped, deadline=resolver.at + 0.05)
        assert (error.kind, error.message, error.phase) == (
            "timeout",
            _NOT_SENT,
            "before writing",
        )
    resolver.began(4)
    assert len(capped._running) == 4


@pytest.mark.spec("TRN-64")
def test_a_call_with_no_deadline_made_while_four_run_ends_at_its_connect_bound(
    resolver: Resolver, capped: Pool
) -> None:
    resolver.fill(capped)
    with pytest.raises(ClientError) as raised:
        exchange(capped, TARGET, lambda: FIELDS, BODY, None, resolver.at + 0.1)
    assert raised.value.kind == "unavailable"
    assert "could not be reached: no connection within 0.1 s" in raised.value.message
    resolver.began(4)


def test_a_call_made_while_four_run_uses_the_addresses_of_the_first_to_end(
    resolver: Resolver, capped: Pool
) -> None:
    resolver.fill(capped)
    caller = Caller(capped)
    waits(1)
    resolver.release(0, found=True)
    assert caller.ended() == SERVED
    resolver.began(4)
    assert len(capped._running) == 3
    # The addresses are not kept: the next call starts a resolution.
    after = Caller(capped)
    resolver.began(5)
    resolver.release(4, found=True)
    assert after.ended() == SERVED


@pytest.mark.parametrize("found", [True, False])
def test_a_call_made_while_four_run_starts_its_own_when_the_first_to_end_failed(
    resolver: Resolver, capped: Pool, found: bool
) -> None:
    resolver.fill(capped)
    caller = Caller(capped)
    waits(1)
    resolver.release(0, found=False)
    waits(2)
    resolver.began(5)
    assert len(capped._running) == 4
    resolver.release(4, found=found)
    if found:
        assert caller.ended() == SERVED
    else:
        unresolved(caller.ended(), 4)


def test_one_of_two_calls_takes_the_place_a_failure_frees_and_the_other_waits_on(
    resolver: Resolver, capped: Pool
) -> None:
    resolver.fill(capped)
    callers = [Caller(capped), Caller(capped)]
    waits(2)
    resolver.release(0, found=False)
    waits(4)
    resolver.began(5)
    assert len(capped._running) == 4
    assert capped._lookup is not None
    assert capped._lookup.waiting == 1
    resolver.release(4, found=True)
    assert [caller.ended() for caller in callers] == [SERVED, SERVED]
    resolver.began(5)


def test_the_call_that_started_the_fourth_waits_on_it_while_another_is_served(
    resolver: Resolver, capped: Pool
) -> None:
    resolver.fill(capped, 3)
    starter = Caller(capped)
    waits(1)
    resolver.began(4)
    later = Caller(capped)
    waits(2)
    resolver.release(1, found=True)
    assert later.ended() == SERVED
    assert capped._lookup is not None
    assert capped._lookup.waiting == 1
    resolver.release(3, found=False)
    unresolved(starter.ended(), 3)
    resolver.began(4)


def test_a_call_made_while_three_run_is_not_served_by_an_older_one(
    resolver: Resolver, capped: Pool
) -> None:
    resolver.fill(capped, 3)
    caller = Caller(capped)
    waits(1)
    resolver.began(4)
    resolver.release(0, found=True)
    resolver.release(3, found=False)
    unresolved(caller.ended(), 3)


@pytest.mark.parametrize("found", [True, False])
def test_no_resolution_is_counted_once_every_one_has_ended(
    resolver: Resolver, capped: Pool, found: bool
) -> None:
    resolver.fill(capped)
    for place in range(4):
        resolver.release(place, found=found)
        assert len(capped._running) == 3 - place


def test_each_origin_gets_four_resolutions(resolver: Resolver, capped: Pool) -> None:
    other = Pool(Origin.parse("http://orders.test"))
    resolver.fill(capped)
    for _ in range(12):
        assert fails(other, deadline=resolver.at + 0.05).kind == "timeout"
    resolver.began(8)
    assert (len(capped._running), len(other._running)) == (4, 4)
    other.close()


@pytest.mark.filterwarnings(
    "ignore:This process .* is multi-threaded:DeprecationWarning"
)
@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork is POSIX only")
def test_a_forked_child_counts_its_resolutions_from_zero(
    resolver: Resolver, capped: Pool
) -> None:
    resolver.fill(capped)
    caller = Caller(capped)
    waits(1)
    child = os.fork()
    if child == 0:  # pragma: no cover (the child's outcome is its exit status)
        status = 1
        try:
            resolver.held, resolver.changed = [], threading.Condition()
            CountingEvent.changed = threading.Condition()
            if not capped._running and capped._first is None:
                resolver.fill(capped)
                fails(capped, deadline=resolver.at + 0.05)
                resolver.began(4)
                status = 0
        finally:
            os._exit(status)
    _, code = os.waitpid(child, 0)
    assert os.waitstatus_to_exitcode(code) == 0
    # The parent's own count and its waiting call are as they were.
    assert len(capped._running) == 4
    resolver.release(0, found=True)
    assert caller.ended() == SERVED


def test_a_pool_used_in_another_process_counts_its_resolutions_from_zero(
    resolver: Resolver, capped: Pool
) -> None:
    resolver.fill(capped)
    capped._pid = -1
    caller = Caller(capped)
    waits(1)
    resolver.began(5)
    # One the pool no longer counts takes no place from it as it ends.
    resolver.release(0, found=True)
    assert len(capped._running) == 1
    resolver.release(4, found=False)
    unresolved(caller.ended(), 4)
    assert not capped._running


def test_a_resolution_thread_that_cannot_start_frees_its_place(
    resolver: Resolver, capped: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolver.fill(capped)
    caller = Caller(capped)
    waits(1)
    real = threading.Thread.start

    def start(thread: threading.Thread) -> None:
        if thread.name == "neolith-resolve":
            raise RuntimeError("can't start new thread")
        real(thread)

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", start)
        resolver.release(0, found=False)
        error = caller.ended()
    assert isinstance(error, ClientError)
    assert error.cause.startswith("RuntimeError")
    assert len(capped._running) == 3
    after = Caller(capped)
    resolver.began(5)
    resolver.release(4, found=True)
    assert after.ended() == SERVED


def test_an_interrupted_start_leaves_no_resolution_running_uncounted(
    resolver: Resolver, capped: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Thread.start waits for the new thread, so an interrupt can end it when
    # the thread already runs.
    real = threading.Thread.start
    begun: list[threading.Thread] = []

    def start(thread: threading.Thread) -> None:
        real(thread)
        begun.append(thread)
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", start)
        with pytest.raises(KeyboardInterrupt):
            call(capped, deadline=now() + 5)
    begun[0].join(10)
    assert not begun[0].is_alive()
    resolver.began(0)
    assert not capped._running
    assert capped._lookup is None


def test_a_call_whose_time_is_up_when_the_first_to_end_fails_starts_none(
    resolver: Resolver, capped: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    late = threading.Event()
    monkeypatch.setattr(_http, "_now", lambda: resolver.at + 60 * late.is_set())
    resolver.fill(capped)
    caller = Caller(capped)
    waits(1)
    late.set()
    resolver.release(0, found=False)
    error = caller.ended()
    assert isinstance(error, ClientError)
    assert error.kind == "unavailable"
    assert "no connection within 10 seconds" in error.message
    resolver.began(4)


def test_a_resolution_that_cannot_wake_the_waiting_calls_holds_up_no_other_call(
    resolver: Resolver, capped: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An interrupt in Event.wait can leave the event's own lock held, and set()
    # then never returns. The pool's lock must not be held around it.
    resolver.fill(capped)
    caller = Caller(capped)
    waits(1)
    first = capped._first
    assert first is not None
    real, waking, go = first.done.set, threading.Event(), threading.Event()

    def stuck() -> None:
        waking.set()
        go.wait(30)
        real()

    monkeypatch.setattr(first.done, "set", stuck)
    try:
        resolver.held[0].found = True
        resolver.held[0].end.set()
        assert waking.wait(10)
        after = Caller(capped)
        resolver.began(5)
        resolver.release(4, found=True)
        assert after.ended() == SERVED
    finally:
        go.set()
    assert caller.ended() == SERVED


def test_a_resolution_no_call_waits_on_is_not_woken_before_the_waiting_calls(
    resolver: Resolver, capped: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The calls that began these four were interrupted, say, and left the
    # events' own locks held: set() on one of them never returns.
    resolver.fill(capped)
    go = threading.Event()
    for lookup in capped._running:
        monkeypatch.setattr(lookup.done, "set", lambda: go.wait(30))
    caller = Caller(capped)
    waits(1)
    try:
        resolver.held[0].found = True
        resolver.held[0].end.set()
        assert caller.ended() == SERVED
    finally:
        go.set()


class LeftHeld:
    """A lock whose first holder is interrupted as it takes it, and keeps it."""

    held = False

    def __enter__(self) -> None:
        assert not self.held, "a wait that never ends"
        self.held = True
        raise KeyboardInterrupt

    def __exit__(self, *args: object) -> None:
        raise AssertionError("the lock was never entered")


def test_an_interrupt_that_leaves_the_pools_lock_held_ends_the_call(
    resolver: Resolver, capped: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # From Python 3.14 on, a signal is handled between a lock's __enter__ and
    # the body of its with statement.
    def stop() -> NoReturn:
        raise AssertionError("the call has time left")

    with monkeypatch.context() as patched:
        patched.setattr(capped, "_lock", LeftHeld())
        with pytest.raises(KeyboardInterrupt):
            capped._resolve(resolver.at + 5, stop)


def interrupted(resolver: Resolver, pool: Pool, running: int) -> None:
    """Make a call that an interrupt ends while ``running`` resolutions run.

    Below four it has started one more, which no call waits on now.
    """
    with pytest.raises(KeyboardInterrupt):
        call(pool, deadline=resolver.at + 5)
    resolver.began(running or 1)
    assert (pool._lookup, pool._first) == (None, None)


def served_after(resolver: Resolver, pool: Pool, running: int) -> None:
    """The next call is served as if the interrupted one had not been made."""
    CountingEvent.waiting = 0
    after = Caller(pool)
    waits(1)
    # Below four it starts its own; at four it takes the first to end.
    resolver.began(running or 2)
    resolver.release(0 if running else 1, found=True)
    assert after.ended() == SERVED


@pytest.mark.parametrize("running", [0, 4])
def test_no_later_call_waits_on_the_event_of_an_interrupted_wait(
    resolver: Resolver, capped: Pool, monkeypatch: pytest.MonkeyPatch, running: int
) -> None:
    # An interrupt in Event.wait can leave the event's own lock held, and a
    # later wait on that event then never returns, whatever its limit.
    resolver.fill(capped, running)
    left_held: list[threading.Event] = []
    real = CountingEvent.wait

    def wait(event: CountingEvent, timeout: float | None = None) -> bool:
        assert event not in left_held, "a wait that never returns"
        if not left_held:
            left_held.append(event)
            raise KeyboardInterrupt
        return real(event, timeout)

    monkeypatch.setattr(CountingEvent, "wait", wait)
    interrupted(resolver, capped, running)
    served_after(resolver, capped, running)


@pytest.mark.parametrize("running", [0, 4])
def test_a_call_interrupted_before_its_wait_is_not_counted_as_waiting(
    resolver: Resolver, capped: Pool, monkeypatch: pytest.MonkeyPatch, running: int
) -> None:
    resolver.fill(capped, running)

    def clock() -> float:
        # The first reading after the call is counted, before it waits.
        joined = capped._lookup or capped._first
        if joined is not None and joined.waiting:
            raise KeyboardInterrupt
        return resolver.at

    with monkeypatch.context() as patched:
        patched.setattr(_http, "_now", clock)
        interrupted(resolver, capped, running)
    served_after(resolver, capped, running)


def test_an_interrupt_leaves_the_other_calls_on_the_same_wait(
    resolver: Resolver, capped: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolver.fill(capped)
    other = Caller(capped)
    waits(1)
    first = capped._first

    def wait(event: CountingEvent, timeout: float | None = None) -> bool:
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(CountingEvent, "wait", wait)
        with pytest.raises(KeyboardInterrupt):
            call(capped, deadline=resolver.at + 5)
    assert first is not None
    assert capped._first is first
    assert first.waiting == 1
    resolver.release(0, found=True)
    assert other.ended() == SERVED


class Bug(Exception):
    """A failure in the client's own code."""


def test_a_failure_while_the_client_handles_its_own_error_keeps_no_token(
    provide: Callable[..., tuple[Pool, Provider]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def deep(written: bytes) -> None:
        raise OSError("reset")

    def send(connection: object, data: bytes, *args: object, **kwargs: object) -> None:
        # The OSError's frames, not the Bug's, hold the request: only
        # following the chain clears them.
        try:
            deep(data)
        except OSError:
            raise Bug from None

    monkeypatch.setattr(_http, "_send", send)
    pool, _ = provide(answer(OK))
    with pytest.raises(Bug) as raised:
        exchange(pool, TARGET, lambda: FIELDS, BODY, None)
    assert raised.value.__context__ is not None
    assert not _holds_token(_frames_below_exchange(raised.value))


def _caller_inner(pool: Pool) -> None:
    own_value = "kept-by-the-caller"  # noqa: F841 (read from the frame)
    raise LookupError("the caller's own failure")


def test_the_callers_handled_exception_keeps_its_frames(
    provide: Callable[..., tuple[Pool, Provider]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def send(*args: object, **kwargs: object) -> None:
        raise Unexpected

    monkeypatch.setattr(_http, "_send", send)
    pool, _ = provide(answer(OK))
    handled: BaseException | None = None
    try:
        _caller_inner(pool)
    except LookupError as error:
        handled = error
        with pytest.raises(Unexpected) as raised:
            exchange(pool, TARGET, lambda: FIELDS, BODY, None)
    assert handled is not None
    assert raised.value.__context__ is handled
    tb = handled.__traceback__
    assert tb is not None
    assert tb.tb_next is not None
    assert tb.tb_next.tb_frame.f_locals["own_value"] == "kept-by-the-caller"
