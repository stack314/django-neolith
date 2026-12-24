"""The loopback addresses, as the tests use them: ports that refuse, and whether
this machine can bind ``::1``, for the tests that serve or connect on it.

A machine or container without IPv6 skips those tests. CI does not: there a
skip would drop the IPv6 proof without anyone noticing, so the test fails.
"""

import contextlib
import functools
import os
import socket
from collections.abc import Iterator

import pytest


@contextlib.contextmanager
def refusing(port: int = 0) -> Iterator[int]:
    """A port of 127.0.0.1 that refuses every connection, for as long as this
    is open: bound, so no other process is given it, and not listened on.

    A port just closed can be taken by a server another test starts (T3). Give
    the port of a server that has stopped to take it back; that fails while
    anything still listens on it.
    """
    with socket.socket() as held:
        # Past the connections the server left in TIME_WAIT.
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        held.bind(("127.0.0.1", port))
        yield held.getsockname()[1]


@functools.cache
def has_ipv6() -> bool:
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


def on_ci() -> bool:
    return os.environ.get("CI", "").lower() not in ("", "0", "false")


def require_ipv6() -> None:
    """Skip the calling test where ``::1`` cannot be bound; fail it on CI."""
    if has_ipv6():
        return
    if on_ci():
        pytest.fail("no IPv6 loopback on CI, where the IPv6 tests must run")
    pytest.skip("this machine has no IPv6 loopback")
