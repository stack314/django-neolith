"""The example's own test, ``examples/lending_tests``: lending's views against
a stand-in that provides ``catalog.v1``.

A process hosts one set of apps (ADR 0022 Decision 5), and this suite's
process hosts others, so the test runs as an app author runs it: ``pytest`` in
a process of its own, from a copy of ``examples/``. The test is there to be
copied, so it uses public names only, which is checked here too.
"""

import ast
import importlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests import serving

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
LENDING_TESTS = EXAMPLES / "lending_tests"


def test_lending_s_own_test_passes_against_the_stand_in(tmp_path: Path) -> None:
    project = tmp_path / "examples"
    shutil.copytree(
        EXAMPLES, project, ignore=shutil.ignore_patterns("__pycache__", ".data")
    )
    done = subprocess.run(
        [sys.executable, "-W", "error", "-m", "pytest", "-v", "--color=no"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=project,
        timeout=serving.BOUND,
        env=serving.environment({}),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    # Every test passed, none skipped, and each view was called.
    outcomes = re.findall(
        r"^lending_tests/test_views\.py::(\w+)\S* ([A-Z]+)\b", done.stdout, re.MULTILINE
    )
    assert {outcome for _, outcome in outcomes} == {"PASSED"}, done.stdout
    assert {name for name, _ in outcomes} == {
        "test_a_title_is_shown",
        "test_a_hold_takes_a_copy",
        "test_an_error_of_catalog_has_a_status",
    }


def _neolith_imports(source: str) -> list[tuple[str, str]]:
    """Every import of neolith in ``source``: the module and the name taken
    from it, or an empty name for ``import <module>``."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module:
            found += [(node.module, alias.name) for alias in node.names]
        elif isinstance(node, ast.Import):
            found += [(alias.name, "") for alias in node.names]
    return [entry for entry in found if entry[0].partition(".")[0] == "neolith"]


def _is_public(module: str, name: str) -> bool:
    if any(part.startswith("_") for part in [*module.split("."), name]):
        return False
    names = importlib.import_module(module).__all__
    return not name or name in names or (module, name) == ("neolith", "testing")


def test_lending_s_own_test_uses_public_names_only() -> None:
    used = {
        path.relative_to(LENDING_TESTS).as_posix(): _neolith_imports(
            path.read_text(encoding="utf-8")
        )
        for path in sorted(LENDING_TESTS.rglob("*.py"))
    }
    private = [
        (path, *entry)
        for path, entries in used.items()
        for entry in entries
        if not _is_public(*entry)
    ]
    assert private == []
    # What each file needs: the settings module alone goes past ``neolith``
    # and ``neolith.testing``, to the settings builder.
    assert {path: entries for path, entries in used.items() if entries} == {
        "catalog/apps.py": [("neolith", "NeolithAppConfig"), ("neolith", "Provided")],
        "catalog/services.py": [
            ("neolith", "CallContext"),
            ("neolith", "ContractError"),
        ],
        "conftest.py": [("neolith", "testing")],
        "settings.py": [("neolith.host", "build_settings")],
    }


@pytest.mark.parametrize(
    "line",
    [
        "from neolith import _host",
        "from neolith._host import connect",
        "import neolith._boot",
        "from neolith.testing import _boot",
        "from neolith.host import settings",
    ],
)
def test_a_private_name_is_noticed(line: str) -> None:
    (entry,) = _neolith_imports(line)
    assert not _is_public(*entry)
