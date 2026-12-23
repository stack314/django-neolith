"""Record which requirements the tests that ran verified (ADR 0018).

A pytest plugin. With ``--spec-report=PATH``, it writes a JSON report of every
collected test that carries the ``spec`` or the ``conformance_case`` marker:
the requirement IDs it cites, the conformance case it runs, and how it ended.
``scripts/spec_trace.py --report PATH`` reads the report and counts a
requirement as covered only by tests whose outcome is ``passed`` (ADR 0032,
Decision 9).

The report is format 2::

    {"format": 2,
     "environment": {"python": "3.12.7", "architecture": "x86_64",
                     "packages": {"django-neolith": "0.1.0a3", "Django": "5.2.19"}},
     "tests": {"<node id>": {"ids": ["CON-1"], "outcome": "passed",
                             "case": "<name>",
                             "transport_outcomes": {"in-process": "same",
                                                    "http": "same"}}}}

``environment`` is read with ``platform`` and ``importlib.metadata``, so the
checker never imports Django or neolith; a package that is not installed has
the version ``null``. ``case`` is there only for a test with the
``conformance_case`` marker, and ``transport_outcomes`` only for a test that
recorded them in ``user_properties`` (the contract part's ``over_both``).

``pyproject.toml`` loads the plugin with ``-p``, not from a conftest. pytest
picks the conftests to load from the paths among its arguments, and an option
it does not know yet makes its value look like one: an existing ``report.json``
in ``--spec-report report.json`` was taken for a test path. pytest finds its
configuration file the same way, before it loads any plugin, so write
``--spec-report=PATH``. With a space, an existing report outside the project is
still taken for a path. As for ``--junitxml``, the plugin expands ``~`` and
environment variables in PATH itself, since a shell does not expand ``~``
after ``=``; ``scripts/spec_trace.py --report`` does the same. When the session
starts, it empties the report, so a PATH it cannot open for writing is refused
before any test runs, and a run that dies after that leaves no earlier report
behind. ``--help`` and ``--markers`` start no session and leave it alone.

Outcomes:

- ``passed``: setup, call and teardown all passed, and the test was not
  expected to fail;
- ``skipped``, ``xfailed``, ``xpassed``: the test did not verify anything;
- ``failed``: the call failed; ``error``: setup or teardown failed;
- ``not run``: deselected (by ``-k``, ``-m`` or a plugin), or the run
  stopped before it.

A test whose ``transport_outcomes`` is not one map of transport names to
strings is recorded as ``error``: its record of what it verified is broken.

The markers are read from pytest itself, so they apply however they are
attached: on the test, its class, the module's ``pytestmark`` or a parameter
set. A test runs at most one conformance case.

With pytest-xdist (``-n``, ADR 0043), the workers collect and run the tests and
the process that started them, the controller, writes the report. Each worker
hands over what it collected at the end of its session, and the outcomes reach
the controller as pytest's own test reports.

The report has every test or none. When the collection was cut short (a marker
with bad arguments, Ctrl-C) or a file could not be collected, the report is left
empty and the run fails, so the checker refuses it. With workers, that is also
so when a worker dies before it hands over, two workers collected different
tests, or ``--dist each`` gives a test several outcomes.
"""

from __future__ import annotations

import json
import os
import platform
import stat
from importlib import metadata
from pathlib import Path
from typing import Any

import pytest

FORMAT = 2
# Where a pytest-xdist worker puts what it collected, in ``workeroutput``.
HANDED_OVER = "spec_trace_collected"
PACKAGES = ("django-neolith", "Django")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--spec-report",
        metavar="PATH",
        default=None,
        help="write the requirement IDs cited by each test and its outcome (ADR 0018)",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(_Recorder(config), "spec-trace-recorder")


def _emptied(value: str) -> Path:
    """The report's absolute path, emptied; a usage error if it can't be opened.

    ``..`` is left for the system to resolve, as ``spec_trace.py`` leaves it,
    and no directory is created.
    """
    expanded = os.path.expanduser(os.path.expandvars(value))
    if os.path.basename(expanded) in ("", ".", ".."):
        raise pytest.UsageError(f"--spec-report needs a file path, not {value!r}")
    path = Path(expanded).absolute()
    try:
        if os.path.lexists(path) and not stat.S_ISREG(path.stat().st_mode):
            raise pytest.UsageError(
                f"--spec-report cannot write {path}: not a regular file"
            )
        path.write_text("", encoding="utf-8")
    except OSError as error:
        raise pytest.UsageError(
            f"--spec-report cannot write {path}: {error.strerror or error}"
        ) from error
    return path


def _version(distribution: str) -> str | None:
    try:
        return metadata.version(distribution)
    except metadata.PackageNotFoundError:
        return None


def environment() -> dict[str, object]:
    """Where the run happened: the interpreter, the machine and the packages."""
    return {
        "python": platform.python_version(),
        "architecture": platform.machine(),
        "packages": {name: _version(name) for name in PACKAGES},
    }


def _case(item: pytest.Item) -> str | None:
    """The name of the conformance case ``item`` runs, if it runs one."""
    names: list[str] = []
    for mark in item.iter_markers("conformance_case"):
        if len(mark.args) != 1 or mark.kwargs or not isinstance(mark.args[0], str):
            raise pytest.UsageError(
                f"{item.nodeid}: the conformance_case marker takes one case "
                "name as a string, and nothing else"
            )
        names.append(mark.args[0])
    if len(set(names)) > 1:
        raise pytest.UsageError(
            f"{item.nodeid}: a test runs one conformance case, not "
            + ", ".join(sorted(set(names)))
        )
    return names[0] if names else None


def _transport_outcomes(properties: list[tuple[str, object]]) -> object:
    """The test's ``transport_outcomes``; None if none, or the bad values."""
    values = [value for name, value in properties if name == "transport_outcomes"]
    if not values:
        return None
    if len(values) == 1:
        (value,) = values
        if (
            isinstance(value, dict)
            and value
            and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items())
        ):
            return dict(value)
    return values


class _Recorder:
    def __init__(self, config: pytest.Config) -> None:
        self.value: str | None = config.getoption("--spec-report")
        self.path: Path | None = None
        # xdist sets workerinput on the config of a worker, and only there.
        self.is_worker = hasattr(config, "workerinput")
        self.each: bool = config.getoption("dist", "no") == "each"
        # What this process collected; the controller collects nothing.
        self.tests: dict[str, dict[str, object]] = {}
        # Whether ``tests`` has every collected test.
        self.collected = False
        # How each reported test ended, whether or not it is in the report.
        self.ended: dict[str, dict[str, object]] = {}
        # What each worker the controller started handed over, by worker.
        self.workers: dict[str, dict[str, dict[str, object]] | None] = {}
        self.refused: str | None = None
        self.uncollected: list[str] = []

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        if self.value is not None and not self.is_worker:
            self.path = _emptied(self.value)

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node: Any) -> None:  # noqa: ANN401
        """In the controller: a worker is about to start."""
        self.workers[node.gateway.id] = None

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: Any) -> None:  # noqa: ANN401
        """In the controller: a worker ended. One that died sent no output."""
        output = getattr(node, "workeroutput", None) or {}
        self.workers[node.gateway.id] = output.get(HANDED_OVER)

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.failed:
            self.uncollected.append(report.nodeid)

    def record(self, item: pytest.Item) -> None:
        """Note the IDs and case of an item, with the outcome "not run" for now."""
        ids: list[str] = []
        for mark in item.iter_markers("spec"):
            if (
                not mark.args
                or mark.kwargs
                or not all(isinstance(rid, str) for rid in mark.args)
            ):
                raise pytest.UsageError(
                    f"{item.nodeid}: the spec marker takes one or more "
                    "requirement IDs as strings, and nothing else"
                )
            ids.extend(mark.args)
        case = _case(item)
        if ids or case is not None:
            entry: dict[str, object] = {"ids": sorted(set(ids)), "outcome": "not run"}
            if case is not None:
                entry["case"] = case
            self.tests[item.nodeid] = entry

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        # Deselected by -k, -m or another plugin: recorded as "not run", so
        # an unknown or withdrawn ID on them is still checked.
        for item in items:
            self.record(item)

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        for item in items:
            self.record(item)
        # Not in pytest_collection_finish: pytest calls that after an error too.
        self.collected = True

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        entry = self.ended.setdefault(report.nodeid, {})
        expected_to_fail = hasattr(report, "wasxfail")
        if report.when == "call":
            if report.passed:
                entry["outcome"] = "xpassed" if expected_to_fail else "passed"
            elif report.skipped:
                entry["outcome"] = "xfailed" if expected_to_fail else "skipped"
            else:
                entry["outcome"] = "failed"
        elif report.failed:
            entry["outcome"] = "error"
        elif report.skipped:
            entry["outcome"] = "xfailed" if expected_to_fail else "skipped"
        if report.when == "teardown":
            # A fixture's teardown adds its properties before this report.
            outcomes = _transport_outcomes(report.user_properties)
            if isinstance(outcomes, dict):
                entry["transport_outcomes"] = outcomes
            elif outcomes is not None:
                entry["outcome"] = "error"

    def _gathered(self) -> dict[str, dict[str, object]] | None:
        """What was collected, here or by every worker; None, with the reason
        in ``refused``, if that is not known or is not every test.
        """
        if not self.workers and not self.collected:
            self.refused = "the collection was cut short"
            return None
        if self.workers and self.each:
            self.refused = "--dist each runs a test once in each worker"
            return None
        silent = [name for name, tests in self.workers.items() if tests is None]
        if silent:
            self.refused = "no record from worker " + ", ".join(silent)
            return None
        # xdist reports a worker whose tests have other names as a failed
        # collection named after the worker.
        files = [name for name in self.uncollected if name not in self.workers]
        if files:
            self.refused = "could not collect " + ", ".join(files)
            return None
        if not self.workers:
            return self.tests
        first, *others = [tests for tests in self.workers.values() if tests is not None]
        if self.uncollected or any(other != first for other in others):
            self.refused = "the workers collected different tests"
            return None
        return first

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        if self.is_worker:
            output: dict[str, object] = getattr(session.config, "workeroutput")  # noqa: B009
            output[HANDED_OVER] = self.tests if self.collected else None
            return
        if self.path is None:
            return
        tests = self._gathered()
        if tests is None:
            if session.exitstatus == pytest.ExitCode.OK:
                session.exitstatus = pytest.ExitCode.INTERNAL_ERROR
            return
        for name, ended in self.ended.items():
            if name in tests:
                tests[name].update(ended)
        report = {"format": FORMAT, "environment": environment(), "tests": tests}
        self.path.write_text(
            json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )

    def pytest_terminal_summary(
        self, terminalreporter: pytest.TerminalReporter
    ) -> None:
        if self.refused is not None:
            terminalreporter.write_line(
                f"ERROR: --spec-report: {self.refused}; the report is left empty",
                red=True,
            )
