"""The example project under ``examples/``, held clean by the boundary check
(ADR 0037 Decision 4, ADR 0030): each host module of the example passes
``neolith check`` and ``neolith migrate`` from a copy of the project, a lending
view that reaches into catalog's models does not, and a host module that needs
a secret and finds none says so by name.

Every run is a ``neolith`` process of its own in the copy's directory, as a
deployer starts one (ADR 0022 Decision 5). The ``neolith check`` of a host
module is written once, in ``HOSTS``, and the topology tests of later tasks
run the same modules.
"""

import re
import secrets
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

import neolith
from tests import serving

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
CLEAN = "neolith check: 0 errors, 0 errors in report-only apps, 0 warnings"

# Each host module of the example, with the apps it hosts.
HOSTS = {
    "hosts.one_host": ["catalog", "lending"],
    "hosts.catalog_alone": ["catalog"],
    "hosts.lending_alone": ["lending"],
}
NEEDS_THE_SECRET = ["hosts.catalog_alone", "hosts.lending_alone"]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A copy of ``examples/`` without what a run writes, so nothing carries
    over from one test to the next."""
    copy = tmp_path / "examples"
    shutil.copytree(
        EXAMPLES, copy, ignore=shutil.ignore_patterns("__pycache__", ".data")
    )
    return copy


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """The four variables the example reads, with a secret made for this test."""
    return {
        "EXAMPLE_DATA": str(tmp_path / "data"),
        "EXAMPLE_LENDING_SECRET": secrets.token_urlsafe(32),
        "EXAMPLE_CATALOG_URL": "http://127.0.0.1:9",
    }


def _printed(done: subprocess.CompletedProcess[str]) -> str:
    return done.stdout + done.stderr


@pytest.mark.parametrize("module", list(HOSTS))
def test_each_host_module_passes_the_check_and_migrates(
    project: Path, env: dict[str, str], module: str
) -> None:
    apps = HOSTS[module]
    checked = serving.once("check", apps, settings=module, cwd=project, env=env)
    assert checked.returncode == 0, _printed(checked)
    assert checked.stdout.splitlines() + checked.stderr.splitlines() == [CLEAN]
    migrated = serving.once("migrate", apps, settings=module, cwd=project, env=env)
    assert migrated.returncode == 0, _printed(migrated)
    for done in (checked, migrated):
        assert env["EXAMPLE_LENDING_SECRET"] not in _printed(done)


def test_the_data_stays_under_the_directory_the_environment_names(
    project: Path, env: dict[str, str], tmp_path: Path
) -> None:
    done = serving.once(
        "migrate",
        HOSTS["hosts.one_host"],
        settings="hosts.one_host",
        cwd=project,
        env=env,
    )
    assert done.returncode == 0, _printed(done)
    assert (tmp_path / "data" / "catalog.sqlite3").is_file()
    assert not (project / ".data").exists()


@pytest.mark.parametrize("module", ["hosts.one_host", "hosts.catalog_alone"])
def test_an_empty_data_variable_is_the_default_directory(
    project: Path, env: dict[str, str], module: str
) -> None:
    env["EXAMPLE_DATA"] = ""
    done = serving.once(
        "migrate", HOSTS[module][:1], settings=module, cwd=project, env=env
    )
    assert done.returncode == 0, _printed(done)
    assert (project / ".data" / "catalog.sqlite3").is_file()
    assert not (project / "catalog.sqlite3").exists()


def test_a_lending_view_that_imports_catalog_s_models_fails_the_check(
    project: Path, env: dict[str, str]
) -> None:
    views = project / "lending" / "views.py"
    views.write_text(
        views.read_text(encoding="utf-8") + "\nfrom catalog.models import Title\n",
        encoding="utf-8",
    )
    apps = HOSTS["hosts.one_host"]
    done = serving.once("check", apps, settings="hosts.one_host", cwd=project, env=env)
    lines = done.stdout.splitlines() + done.stderr.splitlines()
    assert done.returncode == 1, _printed(done)
    findings = [line for line in lines if "neolith.E101" in line]
    assert len(findings) == 1, lines
    assert findings[0].startswith("lending/views.py:")
    assert "neolith.E101 app lending:" in findings[0]
    assert lines[-1] == (
        "neolith check: 1 errors, 0 errors in report-only apps, 0 warnings"
    )


@pytest.mark.parametrize("module", NEEDS_THE_SECRET)
def test_a_host_that_needs_the_secret_stops_naming_it(
    project: Path, env: dict[str, str], module: str
) -> None:
    del env["EXAMPLE_LENDING_SECRET"]
    for name in ("check", "migrate"):
        done = serving.once(name, HOSTS[module], settings=module, cwd=project, env=env)
        assert done.returncode == 1, _printed(done)
        assert "EXAMPLE_LENDING_SECRET is not set" in done.stderr
        assert "secrets.token_urlsafe(32)" in done.stderr
        assert "Traceback" not in _printed(done)
        assert "KeyError" not in _printed(done)


def test_the_attached_host_reads_no_secret_and_no_address(
    project: Path, env: Mapping[str, str]
) -> None:
    only = {"EXAMPLE_DATA": env["EXAMPLE_DATA"]}
    text = (project / "hosts" / "one_host.py").read_text(encoding="utf-8")
    assert "EXAMPLE_LENDING_SECRET" not in text
    assert "EXAMPLE_CATALOG_URL" not in text
    apps = HOSTS["hosts.one_host"]
    for name in ("check", "migrate"):
        done = serving.once(
            name, apps, settings="hosts.one_host", cwd=project, env=only
        )
        assert done.returncode == 0, _printed(done)


def test_the_lending_host_names_the_catalog_address_when_it_is_missing(
    project: Path, env: dict[str, str]
) -> None:
    del env["EXAMPLE_CATALOG_URL"]
    done = serving.once(
        "check", ["lending"], settings="hosts.lending_alone", cwd=project, env=env
    )
    assert done.returncode == 1, _printed(done)
    assert "EXAMPLE_CATALOG_URL is not set" in done.stderr
    assert env["EXAMPLE_LENDING_SECRET"] not in _printed(done)


# docs/releasing.md, the version pull request: the words and the version the
# runbook's `git grep` searches for. The example's guide names none.
_VERSION_WORDS = re.compile(
    r"(?<!\w)(alpha|beta|--pre|no release yet|Development Status|draft 0\.1)"
    r"(?!\w)",
    re.IGNORECASE,
)
# A pre-release version, as the release before this one is written.
_A_VERSION = re.compile(r"\b\d+\.\d+\.\d+(?:a|b|rc|\.dev)\d+\b")


def test_the_example_names_no_version_or_status_word() -> None:
    found = []
    for path in sorted(EXAMPLES.rglob("*")):
        parts = path.relative_to(EXAMPLES).parts
        if not path.is_file() or "__pycache__" in parts or ".data" in parts:
            continue
        for number, line in enumerate(
            path.read_bytes().decode("utf-8", "replace").splitlines(), 1
        ):
            if (
                _VERSION_WORDS.search(line)
                or _A_VERSION.search(line)
                or neolith.__version__ in line
            ):
                found.append(f"{path.relative_to(EXAMPLES)}:{number}: {line}")
    assert found == []
