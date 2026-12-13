"""Lint .github/workflows for the patterns the project does not allow.

zizmor covers the triggers (dangerous-triggers), the expression injection
(template-injection) and the pinning (unpinned-uses, configured in
.github/zizmor.yml). This script runs it, and adds three rules zizmor has no
setting for: only named GitHub-hosted runners, container and service images
pinned to a digest, and no cache in the release workflow or any local
workflow or action it calls. The rules read the parsed YAML, so every
spelling of a file (quoted keys, flow style, anchors) is read the same way.
It also checks that the versions in pyproject.toml are the ones the hashed
requirements file installs.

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
LOCAL_USES = re.compile(r"^\./(?P<path>[^@\s]*)$")
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
# Actions that cache, and setup-uv does so unless told not to.
CACHING_ACTIONS = ("actions/cache", "astral-sh/setup-uv", "gradle/actions")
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


def _load(path: Path) -> tuple[Any, list[str]]:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")), []
    except (yaml.YAMLError, OSError, UnicodeDecodeError) as error:
        return None, [f"{path.name}: cannot be read as YAML: {error}"]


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


def _cache_problems(document: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    for where, step in _steps(document):
        uses = step.get("uses")
        name = uses.lower().split("@")[0] if isinstance(uses, str) else ""
        if any(name == a or name.startswith(a + "/") for a in CACHING_ACTIONS):
            problems.append(f"{where}.uses: {uses!r} caches")
        with_ = step.get("with")
        for key in with_ if isinstance(with_, dict) else ():
            if "cache" in str(key).lower():
                problems.append(f"{where}.with.{key}: a cache setting")
    return problems


def _local_calls(document: dict[str, Any], root: Path) -> list[Path]:
    """The local workflows and actions ``document`` calls, as files."""
    uses: list[str] = []
    jobs = document.get("jobs")
    for job in jobs.values() if isinstance(jobs, dict) else ():
        if isinstance(job, dict) and isinstance(job.get("uses"), str):
            uses.append(job["uses"])
    uses += [s["uses"] for _, s in _steps(document) if isinstance(s.get("uses"), str)]
    files: list[Path] = []
    for reference in uses:
        match = LOCAL_USES.match(reference)
        if not match:
            continue
        target = root / match["path"]
        candidates = (
            [target]
            if target.is_file()
            else [target / "action.yml", target / "action.yaml"]
        )
        files += [c for c in candidates if c.is_file()]
    return files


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
            problems += [f"{path.name}: {p}" for p in _cache_problems(document)]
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
    problems = explicit_problems(workflows) + pin_problems()
    for problem in problems:
        print(f"::error::{problem}")
    zizmor = shutil.which("zizmor")
    if zizmor is None:
        print("::error::zizmor is not installed")
        return 1
    actions = ROOT / ".github" / "actions"
    targets = [str(workflows), *([str(actions)] if actions.is_dir() else [])]
    result = subprocess.run(  # noqa: S603
        [zizmor, "--config", str(ROOT / ".github" / "zizmor.yml"), *targets],
        check=False,
    )
    return 1 if problems or result.returncode else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
