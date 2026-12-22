"""Whether this machine can bind the IPv6 loopback, for the tests that serve
or connect on ``::1``.

A machine or container without IPv6 skips those tests. CI does not: there a
skip would drop the IPv6 proof without anyone noticing, so the test fails.
"""

import functools
import os
import socket

import pytest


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
