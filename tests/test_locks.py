"""The hashed locks in .github/locks agree with pyproject.toml and the workflows."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

REPO = Path(__file__).resolve().parent.parent
LOCKS = REPO / ".github" / "locks"
PIP_INSTALL = re.compile(r"pip(?:3)? install\b[^\n]*")
# The Python each lock is made for (scripts/lock.sh).
DOCS_ENV = {"python_version": "3.13", "python_full_version": "3.13.0"}


def _entries(path: Path) -> list[list[str]]:
    """Each pinned entry of a lock: its first line, then its hash and
    annotation lines. The header comments belong to no entry."""
    entries: list[list[str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line[:1].isalnum():
            entries.append([line])
        elif entries:
            entries[-1].append(line)
    return entries


def _locked(path: Path) -> tuple[dict[str, Version], list[str]]:
    """The versions a lock pins by name, and the entries with no hash."""
    versions: dict[str, Version] = {}
    unhashed: list[str] = []
    for lines in _entries(path):
        head = lines[0].rstrip(" \\")
        requirement = Requirement(head)
        specifiers = list(requirement.specifier)
        assert [spec.operator for spec in specifiers] == ["=="], head
        name = requirement.name.lower().replace("_", "-")
        versions[name] = Version(specifiers[0].version)
        if not any("--hash=sha256:" in line for line in lines[1:]):
            unhashed.append(name)
    return versions, unhashed


def _required(texts: list[str], env: dict[str, str]) -> list[Requirement]:
    requirements = [Requirement(text) for text in texts]
    return [r for r in requirements if r.marker is None or r.marker.evaluate(env)]


def _pyproject() -> dict[str, Any]:
    return tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))


def _satisfied(
    requirements: list[Requirement], locked: dict[str, Version]
) -> list[str]:
    problems = []
    for requirement in requirements:
        name = requirement.name.lower().replace("_", "-")
        version = locked.get(name)
        if version is None:
            problems.append(f"{requirement} is not in the lock")
        elif not requirement.specifier.contains(version, prereleases=True):
            problems.append(f"{requirement} is locked at {version}")
    return problems


@pytest.mark.parametrize("name", ["docs.txt", "build-tools.txt"])
def test_every_locked_package_is_pinned_and_hashed(name: str) -> None:
    versions, unhashed = _locked(LOCKS / name)
    assert versions
    assert unhashed == []


def test_the_docs_lock_satisfies_the_docs_group_and_what_it_imports() -> None:
    """A change to the docs group, the runtime dependencies or the Django
    constraint without ``scripts/lock.sh`` fails here."""
    pyproject = _pyproject()
    constraint = (LOCKS / "docs-constraints.in").read_text(encoding="utf-8")
    extra = (LOCKS / "docs.in").read_text(encoding="utf-8")
    texts = [
        *(line for line in extra.splitlines() if not line.startswith("#")),
        *pyproject["project"]["dependencies"],
        *pyproject["dependency-groups"]["docs"],
        *(line for line in constraint.splitlines() if not line.startswith("#")),
    ]
    locked, _ = _locked(LOCKS / "docs.txt")
    assert _satisfied(_required(texts, DOCS_ENV), locked) == []


def test_the_docs_lock_holds_nothing_the_docs_do_not_need() -> None:
    """Dropping a docs requirement without refreshing the lock leaves a stale
    package: every locked name must be reachable, so the lock is minimal."""
    roots = {"django", "pydantic", "sphinx", "myst-parser", "pydata-sphinx-theme"}
    roots |= {"hatchling"}
    locked, _ = _locked(LOCKS / "docs.txt")
    assert roots <= set(locked)
    # uv writes "# via <package>" under each entry that something requires.
    for entry in _entries(LOCKS / "docs.txt"):
        name = Requirement(entry[0].rstrip(" \\")).name.lower()
        if name.replace("_", "-") in roots | {"markdown-it-py"}:
            continue
        assert any("# via" in line for line in entry), (
            f"{name} is locked and nothing requires it"
        )


def test_the_build_lock_has_the_tools_and_a_backend_pyproject_accepts() -> None:
    locked, _ = _locked(LOCKS / "build-tools.txt")
    wanted = [
        line
        for line in (LOCKS / "build-tools.in").read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    backend = _pyproject()["build-system"]["requires"]
    assert _satisfied([Requirement(w) for w in [*wanted, *backend]], locked) == []


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/ci.yml",
        ".github/workflows/release.yml",
        "scripts/workers_build.sh",
    ],
)
def test_every_pip_install_that_builds_what_we_publish_is_hash_checked(
    path: str,
) -> None:
    """The release workflow and the docs build install from a lock, or install
    the project alone. The CI test and lint jobs stay ranged on purpose."""
    ranged = ("--group dev", "--group test", "--upgrade pip")
    text = "\n".join(
        line
        for line in (REPO / path).read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
    # The smoke test installs the built wheel with a ranged Django, as a user
    # does, and the lint and test jobs install the dev and test groups ranged.
    lines = [
        m[0]
        for m in PIP_INSTALL.finditer(text)
        if ".whl" not in m[0] and not any(r in m[0] for r in ranged)
    ]
    assert lines
    for line in lines:
        assert "--require-hashes -r .github/" in line or (
            "--no-deps" in line and "--no-build-isolation" in line
        ), line


@pytest.mark.parametrize(
    "path",
    [".github/workflows/ci.yml", ".github/workflows/release.yml", "docs/releasing.md"],
)
def test_every_build_runs_without_isolation(path: str) -> None:
    """Without --no-isolation, build installs the backend again from the index,
    unpinned and unhashed."""
    text = "\n".join(
        line
        for line in (REPO / path).read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
    builds = re.findall(r"-m build\b[^\n]*", text)
    assert builds
    for build in builds:
        assert "--no-isolation" in build, build
