"""Lint .github/workflows for the patterns the project does not allow.

zizmor covers the triggers (dangerous-triggers), the expression injection
(template-injection) and the pinning (unpinned-uses, configured in
.github/zizmor.yml). This script runs it, and adds three rules zizmor has no
setting for: only named GitHub-hosted runners, container and service images
pinned to a digest, and for the release workflow and the local ("./path" or
"$/path") workflows and composite actions it calls: it allows only
actions/checkout, actions/setup-python, actions/upload-artifact,
actions/download-artifact and pypa/gh-action-pypi-publish, refuses a local
JavaScript or Docker action (its code cannot be read), and refuses any cache
key under with:. A uses: target is read (a local workflow or composite action)
or refused (every other kind). The rules read
the parsed YAML, so every spelling of a file (quoted keys, flow style,
anchors) is read the same way. zizmor runs on the whole repository, so a local
action is audited wherever it lives. The script also checks that the versions
in pyproject.toml are the ones the hashed requirements file installs.

Usage: python scripts/workflow_lint.py [workflows-directory]
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
RELEASE = ("release.yml", "release.yaml")
# The runners a job may name, by exact value.
RUNNERS = ("ubuntu-24.04", "ubuntu-24.04-arm")
_LABEL = "(?:" + "|".join(re.escape(label) for label in RUNNERS) + ")"
# The one expression a runner may be: a matrix value picks between two labels.
RUNNER_EXPRESSION = re.compile(
    r"\$\{\{\s*matrix\.[\w-]+\s*==\s*'[^']*'\s*"
    rf"&&\s*'{_LABEL}'\s*\|\|\s*'{_LABEL}'\s*[}}][}}]"
)
# A local call: "./path" or GitHub's self-repository form "$/path".
LOCAL_USES = re.compile(r"^(?:\./|\$/)(?P<path>[^@\s]*)$")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}\Z")
# The only actions the release workflow, and what it calls, may use: some
# actions cache unless told not to, so the rule names what is allowed.
RELEASE_ACTIONS = (
    "actions/checkout",
    "actions/setup-python",
    "actions/upload-artifact",
    "actions/download-artifact",
    "pypa/gh-action-pypi-publish",
)
TOOLS = ("zizmor", "pyyaml")


def runner_problem(value: object) -> str | None:
    """Why ``value`` is not an allowed ``runs-on``, or None."""
    if isinstance(value, str):
        if value in RUNNERS or RUNNER_EXPRESSION.fullmatch(value):
            return None
        return f"runner {value!r} is not one of {', '.join(RUNNERS)}"
    return f"runs-on {value!r} is not a single named runner"


def image_problem(value: object) -> str | None:
    """Why ``value`` (a container or service) is not pinned to a digest."""
    image = value.get("image") if isinstance(value, dict) else value
    if isinstance(image, str) and "${{" not in image and DIGEST.search(image):
        return None
    return f"image {image!r} is not pinned to a digest (name@sha256:...)"


# The keys the rules read: GitHub may match their case loosely, so any other
# casing is refused rather than guessed at.
READ_KEYS = (
    "jobs",
    "steps",
    "uses",
    "with",
    "runs",
    "runs-on",
    "container",
    "services",
    "image",
    "using",
)


class _Loader(yaml.SafeLoader):
    """A loader that records duplicate keys and odd-cased keys the rules read."""

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[Any, Any]:
        seen: set[str] = set()
        for key_node, _ in node.value:
            key = str(key_node.value)
            if key.lower() in seen:
                self.problems.append(f"key {key!r} appears twice in a mapping")
            seen.add(key.lower())
            if key.lower() in READ_KEYS and key != key.lower():
                self.problems.append(f"key {key!r} must be written {key.lower()!r}")
        return super().construct_mapping(node, deep)

    problems: list[str]


def _load(path: Path) -> tuple[Any, list[str]]:
    try:
        loader = _Loader(path.read_text(encoding="utf-8"))
        loader.problems = []
        try:
            document = loader.get_single_data()
        finally:
            loader.dispose()
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as error:
        return None, [f"{path.name}: cannot be read as YAML: {error}"]
    return document, [f"{path.name}: {p}" for p in loader.problems]


def _steps(document: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every step of a workflow or composite action, as (location, step)."""
    found: list[tuple[str, dict[str, Any]]] = []
    jobs = document.get("jobs")
    for name, job in jobs.items() if isinstance(jobs, dict) else ():
        steps = job.get("steps") if isinstance(job, dict) else None
        found += [
            (f"jobs.{name}.steps[{i}]", s)
            for i, s in enumerate(steps if isinstance(steps, list) else ())
            if isinstance(s, dict)
        ]
    runs = document.get("runs")
    steps = runs.get("steps") if isinstance(runs, dict) else None
    found += [
        (f"runs.steps[{i}]", s)
        for i, s in enumerate(steps if isinstance(steps, list) else ())
        if isinstance(s, dict)
    ]
    return found


def _runner_and_image_problems(document: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    jobs = document.get("jobs")
    for name, job in jobs.items() if isinstance(jobs, dict) else ():
        if not isinstance(job, dict):
            continue
        if "runs-on" in job and (reason := runner_problem(job["runs-on"])):
            problems.append(f"jobs.{name}.runs-on: {reason}")
        if "container" in job and (reason := image_problem(job["container"])):
            problems.append(f"jobs.{name}.container: {reason}")
        services = job.get("services")
        for service, spec in services.items() if isinstance(services, dict) else ():
            if reason := image_problem(spec):
                problems.append(f"jobs.{name}.services.{service}: {reason}")
    for where, step in _steps(document):
        uses = step.get("uses")
        if (
            isinstance(uses, str)
            and uses.lower().startswith("docker://")
            and not DIGEST.search(uses)
        ):
            problems.append(f"{where}.uses: image {uses!r} is not pinned to a digest")
    runs = document.get("runs")
    image = runs.get("image") if isinstance(runs, dict) else None
    if (
        isinstance(image, str)
        and image.lower().startswith("docker://")
        and not DIGEST.search(image)
    ):
        problems.append(f"runs.image: image {image!r} is not pinned to a digest")
    return problems


def _uses(document: dict[str, Any]) -> list[tuple[str, str]]:
    """Every ``uses`` of a document, at job and step level, as (location, value)."""
    found: list[tuple[str, str]] = []
    jobs = document.get("jobs")
    for name, job in jobs.items() if isinstance(jobs, dict) else ():
        if isinstance(job, dict) and isinstance(job.get("uses"), str):
            found.append((f"jobs.{name}.uses", job["uses"]))
    found += [
        (f"{w}.uses", s["uses"])
        for w, s in _steps(document)
        if isinstance(s.get("uses"), str)
    ]
    return found


def _local_file(reference: str, root: Path) -> list[Path] | None:
    """The file a local call names, or None if it is not a local call."""
    match = LOCAL_USES.match(reference)
    if not match:
        return None
    try:
        target = (root / match["path"]).resolve()
        if root.resolve() not in (target, *target.parents):
            return []
        if target.is_file():
            named = target.suffix in (".yml", ".yaml") and not match["path"].endswith(
                "/"
            )
            return [target] if named else []
        return [
            c for c in (target / "action.yml", target / "action.yaml") if c.is_file()
        ]
    except (OSError, ValueError):
        return []


def _release_problems(document: dict[str, Any], root: Path) -> list[str]:
    """What the release workflow, and what it calls, may use and set."""
    problems: list[str] = []
    runs = document.get("runs")
    if "runs" in document and not (
        isinstance(runs, dict) and runs.get("using") == "composite"
    ):
        problems.append("runs: only a composite action can be read; refused")
    for where, uses in _uses(document):
        files = _local_file(uses, root)
        name = uses.lower().split("@")[0]
        if files is None and name not in RELEASE_ACTIONS:
            problems.append(
                f"{where}: {uses!r} is not one of {', '.join(RELEASE_ACTIONS)}"
            )
        elif files == []:
            problems.append(
                f"{where}: {uses!r} is not a file or action in the repository"
            )
    jobs = document.get("jobs")
    withs = [
        (f"jobs.{name}", job.get("with"))
        for name, job in (jobs.items() if isinstance(jobs, dict) else ())
        if isinstance(job, dict)
    ] + [(where, step.get("with")) for where, step in _steps(document)]
    for where, with_ in withs:
        for key in with_ if isinstance(with_, dict) else ():
            if "cache" in str(key).lower():
                problems.append(f"{where}.with.{key}: a cache setting")
    return problems


def _local_calls(document: dict[str, Any], root: Path) -> list[Path]:
    """The local workflows and actions ``document`` calls, as files."""
    return [f for _, uses in _uses(document) for f in _local_file(uses, root) or []]


def _reach(
    starts: list[Path], root: Path, cache: dict[Path, tuple[Any, list[str]]]
) -> list[Path]:
    """``starts`` and every local workflow or action they call, each once."""
    order: list[Path] = []
    queue = list(starts)
    while queue:
        path = queue.pop(0)
        if path in order:
            continue
        order.append(path)
        if path not in cache:
            cache[path] = _load(path)
        document = cache[path][0]
        if isinstance(document, dict):
            queue += _local_calls(document, root)
    return order


def explicit_problems(workflows: Path) -> list[str]:
    """The problems in the workflows, the local actions, and what they call."""
    workflows = workflows.resolve()
    root = workflows.parent.parent
    files = sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")])
    actions = root / ".github" / "actions"
    if actions.is_dir():
        files += sorted([*actions.rglob("action.yml"), *actions.rglob("action.yaml")])
    loaded: dict[Path, tuple[Any, list[str]]] = {}
    problems: list[str] = []
    # The runner and image rules: every file, and every local file they call.
    for path in _reach(files, root, loaded):
        document, errors = loaded[path]
        problems += errors
        if isinstance(document, dict):
            problems += [
                f"{path.name}: {p}" for p in _runner_and_image_problems(document)
            ]
    # The cache rule: the release workflow, and everything it calls.
    releases = [path for path in files if path.name in RELEASE]
    for path in _reach(releases, root, loaded):
        document = loaded[path][0]
        if isinstance(document, dict):
            problems += [f"{path.name}: {p}" for p in _release_problems(document, root)]
    return problems


def _versions(text: str) -> dict[str, str]:
    return {
        name: match[1]
        for name in TOOLS
        if (match := re.search(rf"\b{name}==([\w.]+)", text, re.IGNORECASE))
    }


def pin_problems(root: Path = ROOT) -> list[str]:
    group = _versions((root / "pyproject.toml").read_text(encoding="utf-8"))
    hashed = _versions(
        (root / ".github" / "workflow-lint-requirements.txt").read_text(
            encoding="utf-8"
        )
    )
    if set(group) != set(TOOLS) or group != hashed:
        return [
            "pyproject.toml and .github/workflow-lint-requirements.txt "
            f"name different versions of {', '.join(TOOLS)}"
        ]
    return []


def main(argv: list[str]) -> int:
    workflows = Path(argv[1]) if len(argv) > 1 else ROOT / ".github" / "workflows"
    root = workflows.resolve().parent.parent
    problems = explicit_problems(workflows) + pin_problems()
    for problem in problems:
        print(f"::error::{problem}")
    zizmor = shutil.which("zizmor")
    if zizmor is None:
        print("::error::zizmor is not installed")
        return 1
    # The whole repository: a local action may live anywhere.
    result = subprocess.run(  # noqa: S603
        [zizmor, "--config", str(ROOT / ".github" / "zizmor.yml"), str(root)],
        check=False,
    )
    return 1 if problems or result.returncode else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
