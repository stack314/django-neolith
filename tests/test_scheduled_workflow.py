"""The scheduled workflow still runs the suite and the audit.

It runs apart from pull requests, so a change that quietly turns it off, such
as an edit to ``ci.yml`` that breaks the call, would fail no check of its own.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
READ_ONLY = {"contents": "read"}
AUDIT = """\
python -m venv "$RUNNER_TEMP/audit"
"$RUNNER_TEMP/audit/bin/python" -m pip install --require-hashes -r .github/locks/audit.txt
python -m venv "$RUNNER_TEMP/fresh"
"$RUNNER_TEMP/fresh/bin/python" -m pip install .
"$RUNNER_TEMP/fresh/bin/python" -m pip freeze --exclude django-neolith > "$RUNNER_TEMP/fresh.txt"
cat "$RUNNER_TEMP/fresh.txt"
"$RUNNER_TEMP/audit/bin/pip-audit" --strict --no-deps --disable-pip --desc -r "$RUNNER_TEMP/fresh.txt"
"""  # noqa: E501


def _workflow(name: str) -> dict[str, Any]:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    # The base loader keeps every scalar as text; the safe one reads the key
    # "on" as true.
    document = yaml.load(text, Loader=yaml.BaseLoader)  # noqa: S506
    assert isinstance(document, dict)
    return document


def test_it_has_a_schedule_and_a_manual_trigger() -> None:
    triggers = _workflow("scheduled.yml")["on"]
    assert [list(entry) for entry in triggers["schedule"]] == [["cron"]]
    assert "workflow_dispatch" in triggers


def test_it_calls_ci_which_accepts_the_call() -> None:
    """GitHub refuses to start a call to a workflow without the
    ``workflow_call`` trigger, or one with a job that asks for a permission
    the caller does not grant."""
    assert _workflow("scheduled.yml")["jobs"]["ci"] == {
        "name": "CI",
        "permissions": READ_ONLY,
        "uses": "$/.github/workflows/ci.yml",
    }
    ci = _workflow("ci.yml")
    assert "workflow_call" in ci["on"]
    assert ci["permissions"] == {}
    for name, job in ci["jobs"].items():
        assert job["permissions"] == READ_ONLY, name


def test_the_audit_reads_a_fresh_install_with_the_locked_tool() -> None:
    """The commands in full: a dropped flag, another environment or another
    installer would leave a green run that checks less."""
    job = _workflow("scheduled.yml")["jobs"]["audit"]
    assert not {"if", "continue-on-error"} & set(job)
    steps = [step for step in job["steps"] if "run" in step]
    assert not any({"if", "continue-on-error"} & set(step) for step in steps)
    commands = [line for step in steps for line in step["run"].splitlines()]
    assert commands == AUDIT.splitlines()
