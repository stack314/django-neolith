"""``tests/databases.py``, and the CI job that points it at a server.

The other jobs run the ``data_path`` tests on SQLite, so a job that lost its
server's address and still passed would show nothing. These tests hold the
helper to failing there, and the job to naming its server.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from django.db import OperationalError

from tests import databases

ROOT = Path(__file__).resolve().parents[1]
ASKED = {databases.DATABASE: "postgresql", databases.SERVER: "127.0.0.1:5432"}

# Changes that SQLite has no statement for.
_ON_THE_SERVER = {
    "sqlite": [],
    "postgresql": [
        "ALTER TABLE bare ALTER COLUMN name TYPE varchar(20)",
        "ALTER TABLE bare ADD CONSTRAINT positive CHECK (id > 0)",
    ],
}


def test_a_server_is_used_only_when_it_is_asked_for() -> None:
    assert databases.server({}) is None
    assert databases.server(ASKED) == ("127.0.0.1", "5432")


@pytest.mark.parametrize(
    "environ",
    [
        {databases.DATABASE: "postgresql"},
        {**ASKED, databases.SERVER: ""},
        {**ASKED, databases.SERVER: "127.0.0.1"},
        {**ASKED, databases.SERVER: ":5432"},
        {databases.SERVER: "127.0.0.1:5432"},
        {**ASKED, databases.DATABASE: ""},
        {**ASKED, databases.DATABASE: "sqlite"},
    ],
    ids=[
        "no address",
        "an empty address",
        "no port",
        "no host",
        "an address alone",
        "an empty database",
        "another database",
    ],
)
def test_half_a_server_fails_instead_of_falling_back(environ: dict[str, str]) -> None:
    with pytest.raises(RuntimeError, match="NEOLITH_TEST_"):
        databases.server(environ)


@pytest.fixture(autouse=True)
def _unblocked(django_db_blocker: Any) -> Iterator[None]:  # noqa: ANN401
    """The helper opens connections of its own."""
    with django_db_blocker.unblock():
        yield


@pytest.mark.data_path
def test_each_label_gets_a_database_of_its_own_where_the_run_asks_for_it(
    tmp_path: Path,
) -> None:
    with databases.given(tmp_path) as given:
        one, other = given.entry("one"), given.entry("other")
        with databases.opened(one) as connection:
            assert connection.vendor == os.environ.get(databases.DATABASE, "sqlite")
        assert not databases.touched(one)
        databases.record(one, [("app", "0001_initial")])
        assert databases.touched(one)
        assert not databases.touched(other)
        # Reading changes nothing; writing the same row again does.
        before = databases.content(one)
        assert databases.content(one) == before
        databases.record(one, [("app", "0001_initial")], again=True)
        assert databases.content(one) != before
        # So does a change of the schema that touches no row.
        databases.execute(one, "CREATE TABLE bare (id integer, name varchar(10))")
        for change in (
            "ALTER TABLE bare ADD COLUMN more integer",
            *_ON_THE_SERVER[given.vendor],
            "CREATE INDEX bare_more ON bare (more)",
            "CREATE VIEW seen AS SELECT id FROM bare",
        ):
            before = databases.content(one)
            databases.execute(one, change)
            assert databases.content(one) != before
    if given.vendor != "sqlite":
        with pytest.raises(OperationalError):
            databases.tables(one)


def test_the_server_job_runs_the_marked_tests_on_the_server_it_starts() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    ran = {
        name: [step for step in job["steps"] if "-m pytest" in step.get("run", "")]
        for name, job in workflow["jobs"].items()
    }
    [tests] = ran.pop("postgres")
    assert tests["run"] == "python -m pytest -m data_path"
    address = databases.server(tests["env"])
    assert address is not None
    # Neither the job nor its step is skipped, or passes when it fails.
    for part in (workflow["jobs"]["postgres"], tests):
        assert not {"if", "continue-on-error"} & set(part)
    host, port = address
    assert host == "127.0.0.1"
    assert workflow["jobs"]["postgres"]["services"]["postgres"]["ports"] == [
        f"{port}:5432"
    ]
    assert not {databases.DATABASE, databases.SERVER} & set(workflow.get("env", {}))
    # No other job selects tests or names a server: each runs them on SQLite.
    others = [step for steps in ran.values() for step in steps]
    assert others
    for step in others:
        assert " -m data_path" not in step["run"]
        assert not {databases.DATABASE, databases.SERVER} & set(step.get("env", {}))


@pytest.mark.parametrize(
    "name", ["app_database", "boot", "databases", "examples", "run"]
)
def test_each_file_of_the_data_path_keeps_marked_tests(name: str) -> None:
    """The server's job passes with fewer tests as it does with all."""
    text = (ROOT / "tests" / f"test_{name}.py").read_text(encoding="utf-8")
    assert "@pytest.mark.data_path" in text.splitlines()
