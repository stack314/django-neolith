"""Suite-wide guards."""

import faulthandler
import gc
import sqlite3
import sqlite3.dbapi2
from collections.abc import Iterator
from typing import Any

import pytest

from neolith import _context, _http, testing


@pytest.fixture(autouse=True, scope="session")
def _booted() -> None:
    """The test host boots once, without reading a schema: the test runner
    builds each test database itself (ADR 0022 Decision 7).
    """
    testing.boot()


@pytest.fixture(autouse=True, scope="session")
def _collected_before_the_end() -> Iterator[None]:
    """What the last tests left in reference cycles is collected while a test
    can still fail for it. pytest collects once more after the session, and an
    error there fails a serial run, but a worker of a parallel run has reported
    its result by then (ADR 0043).
    """
    yield
    gc.collect()


@pytest.fixture(autouse=True, scope="session")
def _a_kept_connection_outlasts_a_slow_test() -> Iterator[None]:
    """The HTTP client reuses a connection idle for a second or less. A test
    whose second call must find the first one's connection would fail when a
    busy machine takes longer than that between the two (T3), so here it is
    kept for a minute. The tests of the expiry read the constant and hold the
    clock still.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_http, "IDLE_EXPIRY", 60.0)
        yield


@pytest.fixture(autouse=True)
def _no_scope_left_open() -> Iterator[None]:
    """Every scope a test opens is closed when it ends.

    The table of open scopes is the process's, so a scope one test leaves
    open changes what a later test finds there.
    """
    yield
    left = _context.open_scopes()
    for scope in left:
        _context.close(scope)
    assert not left, f"{len(left)} scope(s) left open by this test"


_LEAKED: list[str] = []


class _Watched(sqlite3.Connection):
    """A SQLite connection that notes it when it is collected still open.

    Python 3.13 and later warn when the collector closes a connection, and
    pytest reports the warning against whichever test the collector happens
    to run in. This notes the leak against the test that made the connection.
    """

    def __del__(self) -> None:
        try:
            self.total_changes  # noqa: B018  # raises once the connection is closed
        except sqlite3.ProgrammingError:
            return
        _LEAKED.append("a SQLite connection was collected still open")
        self.close()


_MADE: list[int] = []
_connect = sqlite3.connect


def _watched_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:  # noqa: ANN401
    kwargs.setdefault("factory", _Watched)
    _MADE.append(1)
    made: sqlite3.Connection = _connect(*args, **kwargs)
    return made


@pytest.fixture(autouse=True, scope="session")
def _watch_sqlite_connections() -> Iterator[None]:
    """Every connection a test or the code under test opens goes through
    ``_Watched``; Django's SQLite backend opens its own through
    ``sqlite3.dbapi2``. A connection made by calling ``sqlite3.Connection``
    itself, through a ``connect`` imported before this runs, or with a
    ``factory`` of the caller's own, is not watched."""
    sqlite3.connect = _watched_connect  # type: ignore[assignment]
    sqlite3.dbapi2.connect = _watched_connect  # type: ignore[assignment]
    try:
        yield
    finally:
        sqlite3.connect = _connect
        sqlite3.dbapi2.connect = _connect


@pytest.fixture(autouse=True)
def _no_sqlite_connection_left_open() -> Iterator[None]:
    """A connection a test opens is closed, or still reachable, when it
    ends. The collector runs here, in a test that opened a connection, so a
    leak fails that test every time, not a later one at random."""
    before = len(_MADE)
    yield
    if len(_MADE) != before:
        gc.collect()
    left, _LEAKED[:] = list(_LEAKED), []
    assert not left, f"{len(left)} SQLite connection(s) left open by this test"


# The modules whose code a collection can reach: the request root's wrappers
# close from finalizers and from generators the collector finalizes.
_COLLECTED = {"tests.test_request_root", "tests.test_request_admin"}
# Far longer than any of their tests takes on the slowest machine.
_HANG = 120


@pytest.fixture(autouse=True)
def _collect_often_and_never_hang(request: pytest.FixtureRequest) -> Iterator[None]:
    """In those modules, collect at nearly every allocation, so a path that
    takes a lock from a collection is met at once, and end the run with
    every thread's stack when a test hangs, rather than hang the suite.
    """
    if request.module.__name__ not in _COLLECTED:
        yield
        return
    thresholds = gc.get_threshold()
    gc.set_threshold(1, 1, 1)
    faulthandler.dump_traceback_later(_HANG, exit=True)
    try:
        yield
    finally:
        faulthandler.cancel_dump_traceback_later()
        gc.set_threshold(*thresholds)
