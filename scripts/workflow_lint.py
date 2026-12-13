"""Lint .github/workflows for the patterns the project does not allow.

zizmor covers the triggers (dangerous-triggers), the expression injection
(template-injection) and the pinning (unpinned-uses, configured in
.github/zizmor.yml). This script runs it, and adds the two rules zizmor has
no setting for: only GitHub-hosted runners, docker images pinned to a digest,
and no cache in the release workflow. Local composite actions are linted too.
It also checks that the version in pyproject.toml is the one the hashed
requirements file installs.

Usage: python scripts/workflow_lint.py [workflows-directory]
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE = {"release.yml", "release.yaml"}
# Any key that names a cache (cache, cache-dependency-path, enable-cache, ...),
# in block or flow style, quoted or not, and any use of actions/cache.
CACHE_KEY = re.compile(
    r"""(?:^|[\s{,\-?])["']?[\w-]*cache[\w-]*["']?\s*:""", re.IGNORECASE
)
CACHE_ACTION = re.compile(r"\buses\s*:\s*[\"']?actions/cache\b")
RUNS_ON = re.compile(r"\bruns-on\s*:\s*(.*)$")
# The GitHub-hosted runner labels; anything else may be a self-hosted runner.
HOSTED = re.compile(r"^(?:ubuntu|windows|macos)-[\w.-]+$")
DOCKER = re.compile(r"\buses\s*:\s*[\"']?docker://(\S+)")
ZIZMOR_PIN = re.compile(r"zizmor==([\w.]+)")


def runner_problem(value: str) -> str | None:
    value = value.strip().strip("\"'")
    if not value:
        return "runs-on in block form; use one GitHub-hosted label"
    if value.startswith("${{"):
        # A choice between labels: "${{ c && 'ubuntu-24.04-arm' || 'ubuntu-24.04' }}".
        value = re.sub(r"[=!]=\s*'[^']*'", "", value)  # a compared value is no label
        literals = re.findall(r"'([^']*)'", value)
        rest = re.sub(r"'[^']*'", "", value)
        ok = literals and all(HOSTED.match(x) for x in literals)
        if ok and not re.search(
            r"\b(?:vars|secrets|inputs|env|github|fromJSON)\b", rest
        ):
            return None
        return f"runner {value!r} is not a choice between GitHub-hosted labels"
    if not HOSTED.match(value):
        return f"runner {value!r} is not a GitHub-hosted label"
    return None


def explicit_problems(workflows: Path) -> list[str]:
    problems: list[str] = []
    for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = re.sub(r"(^|\s)#.*$", "", line)
            where = f"{path.name}:{number}"
            runs_on = RUNS_ON.search(code)
            if runs_on and (reason := runner_problem(runs_on[1])):
                problems.append(f"{where}: {reason}")
            docker = DOCKER.search(code)
            if docker and "@sha256:" not in docker[1]:
                problems.append(f"{where}: docker image not pinned to a digest")
            if path.name in RELEASE and (
                CACHE_KEY.search(code) or CACHE_ACTION.search(code)
            ):
                problems.append(f"{where}: cache in the release workflow")
    return problems


def pin_problems() -> list[str]:
    group = ZIZMOR_PIN.search((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    hashed = ZIZMOR_PIN.search(
        (ROOT / ".github" / "zizmor-requirements.txt").read_text(encoding="utf-8")
    )
    if not group or not hashed or group[1] != hashed[1]:
        return ["zizmor: pyproject.toml and .github/zizmor-requirements.txt differ"]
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
