"""A connector call made in a thread whose event loop is running (ADR 0040).

The connector reports it with ``BlockingCallWarning``, at the line of the
calling code and before the caller's checks, and the call goes on to the
outcome it has without the report. Python's filters decide how often the
report is shown and whether it is raised. What a raised report leaves of a
request's principal is in ``tests/test_request_principal.py`` too, on a real
session.

The report is this implementation's own behaviour, so no requirement and no
conformance case covers it (Decision 7).
"""

import asyncio
import contextlib
import io
import linecache
import logging
import os
import socket
import types
import warnings
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.test import override_settings
from django.urls import path

import neolith
from neolith import (
    BlockingCallWarning,
    ContractError,
    Principal,
    UsageError,
    _connector,
    _context,
    command_scope,
    connect,
)
from neolith._connector import Connector, InProcess
from tests import host_apps, request_site
from tests.declaration_contracts import Sku
from tests.host_apps.stock import services as stock_services
from tests.host_apps.web import views as web
from tests.http_peer import read_request
from tests.test_http_transport import (
    ALICE,
    Ask,
    Desk,
    Gone,
    Told,
    _desk,
    _error,
    _response,
    _root,
)
from tests.test_request_root import serve

REPORT = (
    "desk.v1, action 'ask': a connector call made in a thread whose event loop "
    "is running blocks that loop until the call ends; make the call through "
    "asgiref.sync.sync_to_async"
)

# The URLconf of the tests that serve a request.
urlpatterns = [path("direct/", web.adirect), path("page/", web.page)]

stock = connect("stock.v1")


class Clerk:
    """Replies with the number asked for, or with ``gone`` below zero."""

    def __init__(self) -> None:
        self.asked = 0

    def ask(self, request: Ask) -> Told:
        self.asked += 1
        if request.n < 0:
            raise ContractError("gone", "sold", Gone(n=1))
        return Told(n=request.n)

    def tell(self, request: Ask) -> None:
        pass


def _connected(clerk: Clerk | None = None) -> Any:  # noqa: ANN401
    """A connector to desk.v1 in this process."""
    provider = InProcess(Desk, clerk or Clerk(), app="desk", principal_from=("shop",))
    return Connector(Desk, provider)


@contextlib.contextmanager
def _in_process() -> Iterator[Any]:
    yield _connected()


@contextlib.contextmanager
def _over_http() -> Iterator[Any]:
    """A connector to desk.v1 over HTTP, whose provider answers as ``Clerk``
    does."""

    def script(sock: socket.socket) -> None:
        while request := read_request(sock):
            gone = b'"n":-1' in request
            body = _error(kind="gone", message="sold", data={"n": 1})
            sock.sendall(_response(422, body) if gone else _response(200, b'{"n":3}'))

    with _desk(script) as (desk, _):
        yield desk


def _reported(
    run: Callable[[], object],
    action: Any = "always",  # noqa: ANN401
) -> list[warnings.WarningMessage]:
    """What ``run`` reports under a filter of ``action`` for the category.
    The filters have just changed, so nothing counts as shown before."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter(action, BlockingCallWarning)
        run()
    return caught


def _at(report: warnings.WarningMessage) -> tuple[str, str]:
    """The file a report names, and the text of the line it names there."""
    return report.filename, linecache.getline(report.filename, report.lineno).strip()


def _on_a_loop(call: Callable[[], object]) -> object:
    """Run a sync function in a coroutine, and so on a running loop."""

    async def main() -> object:
        return call()

    return asyncio.run(main())


def _shows_on(stream: io.StringIO) -> Callable[..., None]:
    """A hook that writes each warning to ``stream``, as Python's does to
    standard error."""

    def show(message: object, *args: object) -> None:
        stream.write(str(message))

    return show


def _facts(outcome: object) -> object:
    if isinstance(outcome, ContractError):
        return type(outcome), outcome.kind, outcome.message, outcome.data
    return outcome


# What is reported, and at which line.


@pytest.mark.parametrize("n", [3, -1], ids=["reply", "error"])
@pytest.mark.parametrize("connected", [_in_process, _over_http])
def test_a_call_in_a_coroutine_is_reported_at_its_line_and_keeps_its_outcome(
    connected: Callable[[], contextlib.AbstractContextManager[Any]],
    n: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="neolith")
    outcomes: list[object] = []

    async def main() -> None:
        try:
            outcomes.append(desk.ask(Ask(n=n)))
        except ContractError as error:
            outcomes.append(error)

    with connected() as desk, _root():
        [report] = _reported(lambda: asyncio.run(main()))
        try:
            outcomes.append(desk.ask(Ask(n=n)))  # with no loop running
        except ContractError as error:
            outcomes.append(error)
    assert report.category is BlockingCallWarning
    assert str(report.message) == REPORT
    assert _at(report) == (__file__, "outcomes.append(desk.ask(Ask(n=n)))")
    # One report in one place: nothing is logged beside it (Decision 2).
    assert [r for r in caplog.records if r.name.startswith("neolith")] == []
    direct, plain = map(_facts, outcomes)
    assert direct == plain
    assert direct == (
        Told(n=3) if n > 0 else (ContractError, "gone", "sold", Gone(n=1))
    )


def test_the_category_is_a_runtime_warning_and_no_error_of_neoliths() -> None:
    """Shown by Python's default filters, unlike a deprecation, and caught by
    no code that handles contract or usage errors."""
    assert issubclass(BlockingCallWarning, RuntimeWarning)
    assert not issubclass(BlockingCallWarning, UsageError | ContractError)


@pytest.mark.parametrize("sensitive", [True, False])
def test_a_call_through_sync_to_async_is_not_reported(sensitive: bool) -> None:
    desk = _connected()

    async def main() -> object:
        return await sync_to_async(desk.ask, thread_sensitive=sensitive)(Ask(n=3))

    with _root():
        assert _reported(lambda: asyncio.run(main())) == []
        assert asyncio.run(main()) == Told(n=3)


@pytest.mark.usefixtures("host")
def test_a_sync_command_scope_reports_nothing_and_one_in_a_coroutine_does() -> None:
    def quote() -> None:
        with command_scope("web"):
            request_site.couriers.quote(Sku(sku="ab"))

    assert _reported(quote) == []
    [report] = _reported(lambda: _on_a_loop(quote))
    assert _at(report) == (__file__, 'request_site.couriers.quote(Sku(sku="ab"))')


@pytest.mark.parametrize("mode", ["wsgi", "asgi"])
def test_an_async_view_is_reported_under_both_servers_and_a_sync_one_is_not(
    mode: str,
) -> None:
    served: list[bytes] = []
    with override_settings(ROOT_URLCONF=__name__):
        reports = _reported(lambda: served.append(serve(mode, "/direct/").body))
        assert _reported(lambda: served.append(serve(mode, "/page/").body)) == []
    assert served == [b"on hand 2", b"as web"]
    assert [_at(report) for report in reports] == [
        (web.__file__, 'level = site.couriers.quote(Sku(sku="ab"))')
    ]


@pytest.mark.usefixtures("host")
def test_a_call_an_action_makes_inside_a_reported_call_is_reported_at_its_line() -> (
    None
):
    """In-process, the action runs in the caller's thread (TRN-6), so its own
    call is made on the same loop."""

    async def main() -> None:
        with command_scope("web"):
            stock.level(Sku(sku="ab"))

    first, second = _reported(lambda: asyncio.run(main()))
    assert _at(first) == (__file__, 'stock.level(Sku(sku="ab"))')
    assert _at(second) == (
        stock_services.__file__,
        "quoted = couriers.quote(request)",
    )


def test_a_package_whose_name_starts_with_neolith_is_calling_code() -> None:
    """Python compares the skipped prefix as a plain string, so the package's
    directory is given with its separator: an app in ``neolith_billing``,
    installed beside ``neolith``, is reported at its own line."""
    package = os.path.dirname(neolith.__file__)
    billing = os.path.join(f"{package}_billing", "services.py")
    module: dict[str, Any] = {"__name__": "neolith_billing.services"}
    source = "def bill(desk, request):\n    return desk.ask(request)\n"
    exec(compile(source, billing, "exec"), module)  # noqa: S102
    desk = _connected()
    with _root():
        [report] = _reported(lambda: _on_a_loop(lambda: module["bill"](desk, Ask())))
    assert (report.filename, report.lineno) == (billing, 2)


def test_a_package_compiled_elsewhere_is_still_skipped() -> None:
    """Python compares the prefix with the file a frame's code was compiled
    from. In a copy of the package shipped as bytecode, that is the directory
    of the build, and the report is still at the caller's line."""
    source = Path(_connector.__file__).read_text(encoding="utf-8")
    built = os.path.join(os.sep, "build", "neolith", "_connector.py")
    moved = types.ModuleType("neolith._moved")
    moved.__file__ = _connector.__file__
    exec(compile(source, built, "exec"), vars(moved))  # noqa: S102
    desk = moved.Connector(Desk, InProcess(Desk, Clerk(), app="desk"))
    with _root():
        [report] = _reported(lambda: _on_a_loop(lambda: desk.ask(Ask())))
    assert report.filename == __file__


def test_an_action_handed_to_the_loop_is_reported_at_asyncios_line() -> None:
    """No calling code is on the stack: asyncio itself makes the call."""
    desk = _connected()

    async def main() -> None:
        asyncio.get_running_loop().call_soon(desk.ask, Ask())
        await asyncio.sleep(0)

    with _root():
        [report] = _reported(lambda: asyncio.run(main()))
    assert report.filename == asyncio.events.__file__


def test_djangos_switch_for_its_own_guard_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
    desk = _connected()
    with _root():
        [report] = _reported(lambda: _on_a_loop(lambda: desk.ask(Ask())))
    assert str(report.message) == REPORT


# How often it is shown, which is Python's to decide.


def test_by_default_a_line_is_shown_once_for_each_action_it_calls() -> None:
    desk = _connected()

    def calls() -> None:
        for called in (desk.ask, desk.ask, desk.ask, desk.tell, desk.ask, desk.tell):
            called(Ask())
        desk.ask(Ask())

    with _root():
        reports = _reported(lambda: _on_a_loop(calls), "default")
    assert [(_at(r)[1], str(r.message)) for r in reports] == [
        ("called(Ask())", REPORT),
        ("called(Ask())", REPORT.replace("'ask'", "'tell'")),
        ("desk.ask(Ask())", REPORT),
    ]


def test_two_calls_of_one_action_give_the_same_message() -> None:
    """Nothing in it tells two calls apart, such as a trace identifier, a
    principal or the request: Python shows each new text again."""
    desk = _connected()

    def calls() -> None:
        principals: tuple[Principal | None, ...] = (None, ALICE)
        for n, principal in enumerate(principals):
            with _root(principal=principal, timeout=30 * (n + 1)):
                desk.ask(Ask(n=n))

    first, second = _reported(lambda: _on_a_loop(calls))
    assert str(first.message) == str(second.message) == REPORT


# Before the caller's checks.


class Searched:
    """A root's principal still to be resolved, which counts the searches."""

    def __init__(self) -> None:
        self.searches = 0

    def form(self) -> bytes | None:
        self.searches += 1
        return None


def test_a_filter_that_raises_the_report_stops_the_call_before_any_step() -> None:
    """The warning itself is raised, and nothing of the call has happened: no
    search for the principal, no occurrence counted, no action run. The same
    call through ``sync_to_async`` is then the scope's first."""
    clerk, searched = Clerk(), Searched()
    desk = _connected(clerk)
    fields = {
        **_context.root_fields("shop", requires=("desk.v1",)),
        "idempotency_key": "k-1",
    }

    async def main() -> None:
        with _context.opened(**fields) as scope:
            scope.resolution = searched
            with pytest.raises(BlockingCallWarning) as raised:
                desk.ask(Ask(n=3))
            assert str(raised.value) == REPORT
            assert (searched.searches, scope._counts, clerk.asked) == (0, {}, 0)
            asked: Callable[[Ask], Awaitable[object]] = sync_to_async(desk.ask)
            assert await asked(Ask(n=3)) == Told(n=3)
            assert (searched.searches, clerk.asked) == (1, 1)
            assert list(scope._counts.values()) == [1]

    with warnings.catch_warnings():
        warnings.simplefilter("error", BlockingCallWarning)
        asyncio.run(main())


def test_a_report_that_cannot_be_shown_does_not_fail_the_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Python writes it to standard error, which raises when that is a closed
    file. The call keeps its outcome (Decision 1)."""
    clerk = Clerk()
    desk = _connected(clerk)
    closed = io.StringIO()
    closed.close()

    async def main() -> object:
        return desk.ask(Ask(n=3))

    with _root(), warnings.catch_warnings():
        warnings.simplefilter("always", BlockingCallWarning)
        monkeypatch.setattr(warnings, "showwarning", _shows_on(closed))
        assert asyncio.run(main()) == Told(n=3)
    assert clerk.asked == 1


def test_a_call_in_no_scope_is_reported_and_then_refused() -> None:
    desk = _connected()

    def call() -> None:
        with pytest.raises(UsageError, match="needs a call context"):
            desk.ask(Ask())

    assert _context._CURRENT.get() is None
    [report] = _reported(lambda: _on_a_loop(call))
    assert _at(report) == (__file__, "desk.ask(Ask())")


def test_a_call_that_does_not_give_its_one_request_is_not_reported() -> None:
    """The connector reports once it has the action and its request."""
    desk = _connected()

    def call() -> None:
        with pytest.raises(TypeError, match="takes one request"):
            desk.ask()

    with _root():
        assert _reported(lambda: _on_a_loop(call)) == []


@pytest.fixture
def host() -> Iterator[None]:
    with override_settings(INSTALLED_APPS=host_apps.INSTALLED):
        yield
