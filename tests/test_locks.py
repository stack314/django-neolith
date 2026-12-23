"""The hashed locks in .github/locks agree with pyproject.toml and the workflows."""

from __future__ import annotations

import re
import shlex
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

REPO = Path(__file__).resolve().parent.parent
LOCKS = REPO / ".github" / "locks"
PIP_INSTALL = re.compile(r"pip(?:3)? install\b[^\n]*")
# A command word that installs Python packages: pip under any name, and the
# installers that are not pip.
INSTALLER = re.compile(
    r"(?<![\w.$-])(?:pip[\d.]*|pipx|uvx?|easy_install|conda|mamba|micromamba)(?![\w.-])"
)
# Where CI installs each lock: CPython on Linux, with the Python the lock is
# made for (scripts/lock.sh).
LINUX = {
    "sys_platform": "linux",
    "platform_system": "Linux",
    "os_name": "posix",
    "platform_python_implementation": "CPython",
    "implementation_name": "cpython",
}
DOCS_ENV = {**LINUX, "python_version": "3.13", "python_full_version": "3.13.0"}
LINT_ENV = {**LINUX, "python_version": "3.12", "python_full_version": "3.12.0"}
# How uv names a requirement that pyproject.toml or an input file makes, in
# the "# via" lines of a lock.
ROOT_SOURCE = re.compile(
    r"^(?:-[rc] \S+|django-neolith \(pyproject\.toml(?::[A-Za-z0-9._-]+)?\))$"
)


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


def _locked(
    path: Path, env: dict[str, str] | None = None
) -> tuple[dict[str, Version], list[str]]:
    """The versions a lock pins by name, and the entries with no hash. Given
    an environment, an entry whose marker excludes it there is left out, as
    pip leaves it out."""
    versions: dict[str, Version] = {}
    unhashed: list[str] = []
    for lines in _entries(path):
        head = lines[0].rstrip(" \\")
        requirement = Requirement(head)
        specifiers = list(requirement.specifier)
        assert [spec.operator for spec in specifiers] == ["=="], head
        name = canonicalize_name(requirement.name)
        marker = requirement.marker
        if env is not None and marker is not None and not marker.evaluate(env):
            continue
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
        version = locked.get(canonicalize_name(requirement.name))
        if version is None:
            problems.append(f"{requirement} is not in the lock")
        elif not requirement.specifier.contains(version, prereleases=True):
            problems.append(f"{requirement} is locked at {version}")
    return problems


def _input(name: str) -> list[str]:
    """The requirements of an input file in .github/locks."""
    text = (LOCKS / name).read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line and not line.startswith("#")]


def _name(text: str) -> str:
    return canonicalize_name(Requirement(text).name)


def _via(entry: list[str]) -> list[str]:
    """What an entry of a uv lock is there for: the sources its "# via"
    annotation names, inline or one per line after it."""
    sources: list[str] = []
    for line in entry[1:]:
        text = line.strip()
        if text.startswith(("# via", "#   ")):
            sources.append(text.removeprefix("# via").removeprefix("#").strip())
    return [source for source in sources if source]


def _lint_roots() -> list[str]:
    """What the lint lock is made from (scripts/lock.sh): lint.in, the runtime
    dependencies, and the lint and test groups, which mypy reads; and the
    build backend, which installs the project there."""
    pyproject = _pyproject()
    return [
        *_input("lint.in"),
        *pyproject["project"]["dependencies"],
        *pyproject["dependency-groups"]["lint"],
        *pyproject["dependency-groups"]["test"],
        *pyproject["build-system"]["requires"],
    ]


def _installs(text: str) -> list[str]:
    """Each pip install command in a script, its continued lines joined."""
    return [m[0] for m in PIP_INSTALL.finditer(text.replace("\\\n", " "))]


def _hash_checked(install: str) -> bool:
    """A pip install from a hashed file in .github, or of the project alone,
    with no dependencies and no isolated build (which would fetch the
    backend from the index, unpinned)."""
    words = shlex.split(install)[2:]
    if len(words) == 3 and words[:2] == ["--require-hashes", "-r"]:
        return words[2].startswith(".github/")
    project = {"--no-deps", "--no-build-isolation", "."}
    return len(words) == len(set(words)) and set(words) in (project, project | {"-e"})


def _job_scripts(name: str, job: str) -> list[str]:
    """The run script of each step of a job of a workflow."""
    workflow = yaml.safe_load(
        (REPO / ".github" / "workflows" / name).read_text(encoding="utf-8")
    )
    return [step.get("run", "") for step in workflow["jobs"][job]["steps"]]


def _lint_job_scripts() -> list[str]:
    """The run script of each step of the CI lint job."""
    return _job_scripts("ci.yml", "lint")


def _lint_job_installs() -> list[str]:
    """Each pip install command of the CI lint job."""
    return [i for script in _lint_job_scripts() for i in _installs(script)]


@pytest.mark.parametrize(
    "name", ["docs.txt", "build-tools.txt", "lint.txt", "audit.txt"]
)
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
        *pyproject["build-system"]["requires"],
    ]
    locked, _ = _locked(LOCKS / "docs.txt", DOCS_ENV)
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


def test_the_lint_lock_satisfies_the_lint_group_and_what_mypy_reads() -> None:
    """A change to the lint or test group, the runtime dependencies or
    lint.in without ``scripts/lock.sh`` fails here, and so does a locked
    package that pip would skip on CI's Python."""
    required = _required(_lint_roots(), LINT_ENV)
    locked, _ = _locked(LOCKS / "lint.txt", LINT_ENV)
    assert _satisfied(required, locked) == []
    # The lock does not say which extras it was made with, so this test could
    # not tell whether an extra's packages are there.
    assert [str(r) for r in required if r.extras] == []


def test_the_lint_lock_is_made_with_the_build_backend_pyproject_names() -> None:
    """uv does not read build-system.requires: lint.in repeats it, so raising
    the backend's floor there makes ``scripts/lock.sh`` move the pin."""
    backend = _pyproject()["build-system"]["requires"]
    assert set(backend) <= set(_input("lint.in"))


def test_the_lint_lock_holds_nothing_the_lint_job_does_not_need() -> None:
    """Dropping a lint or test requirement without refreshing the lock leaves
    a stale package: a package the lock holds for pyproject.toml or lint.in
    alone must still be asked for there, and one held for another package
    needs that package locked."""
    roots = {_name(text) for text in _lint_roots()}
    locked, _ = _locked(LOCKS / "lint.txt")
    for entry in _entries(LOCKS / "lint.txt"):
        name = _name(entry[0].rstrip(" \\"))
        sources = _via(entry)
        assert sources, f"{name} is locked and nothing requires it"
        packages = [s for s in sources if not ROOT_SOURCE.match(s)]
        assert set(packages) <= set(locked), f"{name}: {packages}"
        if not packages:
            assert name in roots, f"{name} is locked and nothing requires it"


def test_the_lint_job_installs_its_tools_from_the_lint_lock() -> None:
    """ruff, mypy, the stubs and what mypy reads come from the lock, by
    version and hash, so a release of any of them cannot turn the job red;
    the project goes in without its dependencies and without an isolated
    build. A ranged install in the lint job fails here."""
    installs = _lint_job_installs()
    assert any("--require-hashes -r .github/locks/lint.txt" in i for i in installs)
    for install in installs:
        assert _hash_checked(install), install


def test_the_lint_job_installs_with_pip_install_alone() -> None:
    """The test above reads ``pip install`` commands only, so the lint job may
    use no other installer (pipx, uv, uvx, conda) and no other spelling of
    pip, which would install a ranged tool unseen."""
    for script in _lint_job_scripts():
        for line in script.replace("\\\n", " ").splitlines():
            if line.lstrip().startswith("#"):
                continue
            for match in INSTALLER.finditer(line):
                assert PIP_INSTALL.match(line, match.start()), line


def test_the_audit_lock_is_the_audit_group_and_what_it_needs() -> None:
    """A change to the audit group without ``scripts/lock.sh`` fails here, and
    so does a locked package that nothing in the group needs."""
    group = _pyproject()["dependency-groups"]["audit"]
    versions, _ = _locked(LOCKS / "audit.txt", LINT_ENV)
    assert _satisfied(_required(group, LINT_ENV), versions) == []
    roots = {_name(text) for text in group}
    locked, _ = _locked(LOCKS / "audit.txt")
    for entry in _entries(LOCKS / "audit.txt"):
        name = _name(entry[0].rstrip(" \\"))
        packages = [s for s in _via(entry) if not ROOT_SOURCE.match(s)]
        assert set(packages) <= set(locked), f"{name}: {packages}"
        assert packages or name in roots, f"{name} is locked and nothing requires it"


def test_the_scheduled_audit_installs_its_tool_from_the_audit_lock() -> None:
    """The one other install is the package itself with its dependencies from
    the index, which is what the job audits."""
    scripts = _job_scripts("scheduled.yml", "audit")
    assert [i for script in scripts for i in _installs(script)] == [
        "pip install --require-hashes -r .github/locks/audit.txt",
        "pip install .",
    ]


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
    the project alone. The CI test job stays ranged on purpose."""
    ranged = ("--group test", "--upgrade pip")
    text = "\n".join(
        line
        for line in (REPO / path).read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
    # The smoke test installs the built wheel with a ranged Django, as a user
    # does, and the test job installs the test group ranged.
    lines = [
        line
        for line in _installs(text)
        if ".whl" not in line and not any(r in line for r in ranged)
    ]
    assert lines
    for line in lines:
        assert _hash_checked(line), line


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
