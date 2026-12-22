"""CONTRIBUTING G7, the rule for merging into a release branch.

G7 holds merges until CI passed on the branch's tip, and names every file
that counts as CI or a checker. These tests keep its wording from being
reversed and its list of checkers from falling behind what CI runs.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CONTRIBUTING = ROOT / "CONTRIBUTING.md"


def _rule(name: str) -> str:
    text = CONTRIBUTING.read_text(encoding="utf-8")
    found = re.search(rf"^- \*\*{name}\.\*\* [^\n]*", text, re.M)
    assert found, f"CONTRIBUTING has no rule {name}"
    return found.group(0)


@pytest.mark.parametrize(
    "clause",
    [
        "once CI's run on the branch's current tip has passed",
        "While that tip fails, only a pull request whose checks passed on that tip"
        " merges: the fix",
        "needs passing checks from a run made after the current tip landed",
        "Closing and reopening it starts that run and keeps the approval",
        "a re-run does not count, since it tests the old base",
        # The known gap is written down, not hidden.
        "can still turn the tip red once; this rule then holds the next merge",
        # Any pull request checked on an older tip, not only one that predates
        # a new check: a change on the base can break it without touching it.
        "whose checks ran on an older tip meets every change since then",
    ],
)
def test_g7_holds_merges_until_ci_passed_on_the_tip(clause: str) -> None:
    # Whole clauses, so that reversing one ("a re-run also counts") fails.
    assert clause in _rule("G7")


def test_every_path_g7_names_as_a_checker_exists() -> None:
    listed = re.search(r"a checker \(([^)]*)\)", _rule("G7"))
    assert listed, "G7 does not list what counts as CI or a checker"
    paths = re.findall(r"`([^`]+)`", listed.group(1))
    assert paths
    for path in paths:
        assert (ROOT / path).exists(), f"G7 names {path}, which does not exist"


# Boots Django on the test settings and resolves the URLconf, as the first
# request test does, imports the conftests named in argv, and prints every
# non-empty module under tests/ that this loaded. "Loads" is transitive, so the
# runtime is asked rather than predicted from file names.
_LOADS = """
import importlib, os, sys
import django
django.setup()
from django.urls import get_resolver
get_resolver().url_patterns
for name in sys.argv[1:]:
    importlib.import_module(name)
tests = os.path.join(os.getcwd(), "tests") + os.sep
for module in list(sys.modules.values()):
    path = os.path.abspath(getattr(module, "__file__", None) or "")
    if path.startswith(tests) and os.path.getsize(path):
        print(os.path.relpath(path, os.getcwd()))
"""


def _checked_by_ci() -> list[str]:
    """Every file outside the package that decides whether CI passes.

    Found from what CI and its tools load without being asked, and what those
    load in turn, not listed by hand, so that a module added later is found too.
    """
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    run = sorted(set(re.findall(r"\b(scripts/[\w./-]+\.py)", workflow)))
    assert run, "ci.yml runs no script under scripts/"
    # pytest loads every conftest under the test paths, and pytest-django the
    # settings module pyproject.toml names, for every test.
    conftests = sorted(
        p.relative_to(ROOT).as_posix() for p in ROOT.glob("tests/**/conftest.py")
    )
    settings = re.search(
        r'^DJANGO_SETTINGS_MODULE = "([\w.]+)"',
        (ROOT / "pyproject.toml").read_text(encoding="utf-8"),
        re.M,
    )
    assert settings, "pyproject.toml names no settings module for pytest"
    module = settings.group(1).replace(".", "/") + ".py"
    loaded = subprocess.run(  # noqa: S603 (our own code, fixed arguments)
        [sys.executable, "-c", _LOADS, *(c[:-3].replace("/", ".") for c in conftests)],
        cwd=ROOT,
        env={**os.environ, "DJANGO_SETTINGS_MODULE": settings.group(1)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    files = [*run, *conftests, module, *loaded, "tests/spec_trace.toml"]
    if "scripts/docs.py" in run:
        # Sphinx runs the site's configuration and extensions as code, renders
        # every page through its templates, and fails on any warning.
        site = ROOT / "docs" / "site"
        code = [
            site / "conf.py",
            *sorted((site / "_ext").glob("*.py")),
            *sorted((site / "_templates").glob("*")),
        ]
        files += [path.relative_to(ROOT).as_posix() for path in code]
    return files


def test_every_file_ci_runs_is_a_checker_g7_names() -> None:
    paths = re.findall(r"`([^`]+)`", _rule("G7"))
    for checked in _checked_by_ci():
        assert any(checked.startswith(p) for p in paths), f"G7 misses {checked}"


_READS_THE_REPOSITORY = re.compile(
    r"""["'](?:docs|spec|README\.md|CONTRIBUTING\.md|CHANGELOG\.md|\.github)\b"""
)


def test_g7_counts_tests_of_the_repository_files_as_checkers() -> None:
    # A test that reads the repository's documents is a check on them: one
    # added in a pull request can fail on a base that moved, as #113 did.
    rule = _rule("G7")
    assert "a test that checks the repository's own files" in rule
    named = re.findall(r"`(tests/test_\w+\.py)`", rule)
    assert named, "G7 gives no example of such a test"
    for example in named:
        text = (ROOT / example).read_text(encoding="utf-8")
        assert _READS_THE_REPOSITORY.search(text), f"{example} reads no document"
