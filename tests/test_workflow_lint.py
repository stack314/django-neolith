"""The workflow lint: each place a runner, an image or a cache can appear."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from scripts import workflow_lint

REPO = Path(__file__).resolve().parent.parent
SHA = "0" * 64
PINNED = f"python:3.12@sha256:{SHA}"
HOSTED = "ubuntu-24.04"
MATRIX = "${{ matrix.arch == 'arm64' && 'ubuntu-24.04-arm' || 'ubuntu-24.04' }}"


def _check(
    tmp_path: Path,
    workflow: str,
    *,
    name: str = "ci.yml",
    extra: dict[str, str] | None = None,
) -> list[str]:
    """The problems in a repository whose ``.github`` holds the given files."""
    for relative, text in {f"workflows/{name}": workflow, **(extra or {})}.items():
        path = tmp_path / ".github" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return workflow_lint.explicit_problems(tmp_path / ".github" / "workflows")


def _job(body: str) -> str:
    return "on: push\njobs:\n  a:\n" + textwrap.indent(textwrap.dedent(body), "    ")


@pytest.mark.parametrize("key", ["runs-on", '"runs-on"', "'runs-on'"])
@pytest.mark.parametrize(
    "value",
    [
        HOSTED,
        '"ubuntu-24.04-arm"',
        MATRIX,
    ],
)
def test_a_named_runner_is_allowed(tmp_path: Path, key: str, value: str) -> None:
    assert _check(tmp_path, _job(f"{key}: {value}\nsteps: []\n")) == []


@pytest.mark.parametrize("key", ["runs-on", '"runs-on"', "'runs-on'"])
@pytest.mark.parametrize(
    "value",
    [
        "self-hosted",
        "Self-Hosted",
        "[self-hosted, linux]",
        "[ubuntu-24.04]",
        "{ group: my-group }",
        "{ group: my-group, labels: [ubuntu-24.04] }",
        "${{ vars.RUNNER }}",
        "ubuntu-my-box",
        "ubuntu-latest",
        "${{ matrix.arch == 'arm64' && 'ubuntu-24.04-arm' || matrix.runner }}",
        "${{ needs.plan.outputs.runner || 'ubuntu-24.04' }}",
        "${{ github.actor == 'x' && 'ubuntu-24.04' || 'ubuntu-24.04' }}",
        "${{ fromJSON(vars.RUNNERS) }}",
        f"{MATRIX}-self",
        f"ubuntu-24.04 {MATRIX}",
        "my-label",
    ],
)
def test_any_other_runner_is_refused(tmp_path: Path, key: str, value: str) -> None:
    problems = _check(tmp_path, _job(f"{key}: {value}\nsteps: []\n"))
    assert len(problems) == 1
    assert "runs-on" in problems[0]


def test_a_runner_given_in_block_form_is_refused(tmp_path: Path) -> None:
    body = "runs-on:\n  - self-hosted\n  - linux\nsteps: []\n"
    assert len(_check(tmp_path, _job(body))) == 1


def test_an_anchored_runner_is_read_as_what_it_is(tmp_path: Path) -> None:
    body = "runs-on: &r self-hosted\nsteps: []\n"
    assert len(_check(tmp_path, _job(body) + "  b:\n    runs-on: *r\n")) == 2


@pytest.mark.parametrize("place", ["container", "services"])
@pytest.mark.parametrize("quoted", [False, True])
@pytest.mark.parametrize("form", ["string", "mapping"])
def test_an_image_without_a_digest_is_refused(
    tmp_path: Path, place: str, quoted: bool, form: str
) -> None:
    def field(image: str) -> str:
        key = '"image"' if quoted else "image"
        if place == "container":
            return (
                f"container: {image}\n"
                if form == "string"
                else f"container:\n  {key}: {image}\n"
            )
        entry = image if form == "string" else f"{{ {key}: {image} }}"
        return f"services:\n  db: {entry}\n"

    base = f"runs-on: {HOSTED}\nsteps: []\n"
    assert _check(tmp_path, _job(base + field(PINNED))) == []
    problems = _check(tmp_path, _job(base + field("python:3.12")))
    assert len(problems) == 1
    assert place in problems[0]


def test_a_container_image_by_expression_is_refused(tmp_path: Path) -> None:
    body = (
        f"runs-on: {HOSTED}\ncontainer: ${{{{ vars.IMAGE }}}}@sha256:{SHA}\nsteps: []\n"
    )
    assert len(_check(tmp_path, _job(body))) == 1


@pytest.mark.parametrize("key", ["uses", '"uses"'])
def test_a_docker_step_needs_a_digest(tmp_path: Path, key: str) -> None:
    def job(image: str) -> str:
        return _job(f"runs-on: {HOSTED}\nsteps:\n  - {key}: docker://{image}\n")

    assert _check(tmp_path, job(f"alpine@sha256:{SHA}")) == []
    assert len(_check(tmp_path, job("alpine:3.19"))) == 1
    assert len(_check(tmp_path, job("alpine:3.19").replace("docker", "DOCKER"))) == 1


RELEASE_JOB = (
    f"runs-on: {HOSTED}\nsteps:\n  - uses: actions/setup-python@{SHA[:40]}\n    with:\n"
)


@pytest.mark.parametrize(
    "key", ["cache", '"cache"', "cache-dependency-path", "enable-cache", "Cache"]
)
def test_the_release_workflow_has_no_cache_setting(tmp_path: Path, key: str) -> None:
    body = RELEASE_JOB + f"      {key}: pip\n"
    problems = _check(tmp_path, _job(body), name="release.yml")
    assert len(problems) == 1
    assert "release.yml" in problems[0]
    # The same setting elsewhere is not the release workflow's business.
    assert _check(tmp_path / "other", _job(body), name="ci.yml") == []


def test_the_release_workflow_in_flow_style_has_no_cache_setting(
    tmp_path: Path,
) -> None:
    body = (
        f"runs-on: {HOSTED}\nsteps:\n  - {{ uses: 'actions/setup-python@{SHA[:40]}',"
        " with: { python-version: '3.12', 'cache': pip } }\n"
    )
    assert len(_check(tmp_path, _job(body), name="release.yaml")) == 1


@pytest.mark.parametrize(
    "action",
    ["actions/cache", "actions/cache/restore", "Actions/Cache", "astral-sh/setup-uv"],
)
def test_the_release_workflow_does_not_use_a_cache_action(
    tmp_path: Path, action: str
) -> None:
    body = f"runs-on: {HOSTED}\nsteps:\n  - uses: {action}@{SHA[:40]}\n"
    assert len(_check(tmp_path, _job(body), name="release.yml")) == 1


@pytest.mark.parametrize("prefix", ["./", "$/"])
def test_a_cache_in_a_local_workflow_the_release_calls_is_refused(
    tmp_path: Path, prefix: str
) -> None:
    release = f"on: push\njobs:\n  a:\n    uses: {prefix}.github/workflows/build.yml\n"
    build = _job(RELEASE_JOB + "      cache: pip\n")
    problems = _check(
        tmp_path, release, name="release.yml", extra={"workflows/build.yml": build}
    )
    assert len(problems) == 1
    assert "build.yml" in problems[0]
    # Not called by the release: the same file is allowed.
    other = "on: push\njobs:\n  a:\n    runs-on: ubuntu-24.04\n    steps: []\n"
    assert (
        _check(
            tmp_path, other, name="release.yml", extra={"workflows/build.yml": build}
        )
        == []
    )


@pytest.mark.parametrize("prefix", ["./", "$/"])
@pytest.mark.parametrize("call", [".github/actions/setup", ".github/actions/setup/"])
def test_a_cache_in_a_local_action_the_release_calls_is_refused(
    tmp_path: Path, call: str, prefix: str
) -> None:
    release = _job(f"runs-on: {HOSTED}\nsteps:\n  - uses: {prefix}{call}\n")
    action = f"""
        name: setup
        runs:
          using: composite
          steps:
            - uses: actions/setup-python@{SHA[:40]}
              with:
                cache: pip
        """
    problems = _check(
        tmp_path,
        release,
        name="release.yml",
        extra={"actions/setup/action.yml": action},
    )
    assert len(problems) == 1
    assert "action.yml" in problems[0]


@pytest.mark.parametrize("prefix", ["./", "$/"])
def test_a_nested_local_call_is_followed(tmp_path: Path, prefix: str) -> None:
    release = f"on: push\njobs:\n  a:\n    uses: {prefix}.github/workflows/b.yml\n"
    b = f"on: push\njobs:\n  a:\n    uses: {prefix}.github/workflows/c.yml\n"
    c = _job(RELEASE_JOB + "      cache: pip\n")
    extra = {"workflows/b.yml": b, "workflows/c.yml": c}
    assert len(_check(tmp_path, release, name="release.yml", extra=extra)) == 1


@pytest.mark.parametrize("prefix", ["./", "$/"])
def test_a_call_loop_ends(tmp_path: Path, prefix: str) -> None:
    loop = f"on: push\njobs:\n  a:\n    uses: {prefix}.github/workflows/release.yml\n"
    assert _check(tmp_path, loop, name="release.yml") == []


def test_the_local_actions_get_the_runner_and_image_rules(tmp_path: Path) -> None:
    action = """
        runs:
          using: composite
          steps:
            - uses: docker://alpine:3.19
        """
    ok = _job(f"runs-on: {HOSTED}\nsteps: []\n")
    problems = _check(tmp_path, ok, extra={"actions/x/action.yml": action})
    assert len(problems) == 1
    assert "action.yml" in problems[0]


def test_text_that_only_looks_like_a_banned_value_is_allowed(tmp_path: Path) -> None:
    body = (
        f"# no self-hosted here\nname: self-hosted is not allowed\nruns-on: {HOSTED}\n"
        "steps:\n  - run: \"echo 'cache: pip, self-hosted, docker://x'\"\n"
    )
    assert _check(tmp_path, _job(body), name="release.yml") == []


def test_a_file_that_is_not_yaml_is_a_problem(tmp_path: Path) -> None:
    problems = _check(tmp_path, "jobs: [unclosed\n")
    assert len(problems) == 1
    assert "YAML" in problems[0]


@pytest.mark.parametrize("name", ["ci.yml", "release.yml", "scheduled.yml"])
def test_todays_workflows_have_no_problems(name: str) -> None:
    assert workflow_lint.explicit_problems(REPO / ".github" / "workflows") == []
    assert (REPO / ".github" / "workflows" / name).is_file()


def _pins(tmp_path: Path, pyproject: str, requirements: str) -> list[str]:
    (tmp_path / ".github").mkdir()
    (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    path = tmp_path / ".github" / "workflow-lint-requirements.txt"
    path.write_text(requirements, encoding="utf-8")
    return workflow_lint.pin_problems(tmp_path)


def test_the_pinned_versions_must_agree(tmp_path: Path) -> None:
    group = 'workflows = ["zizmor==1.0", "pyyaml==6.0"]\n'
    same = (
        "zizmor==1.0 \\\n    --hash=sha256:aa\npyyaml==6.0 \\\n    --hash=sha256:bb\n"
    )
    assert _pins(tmp_path, group, same) == []


@pytest.mark.parametrize(
    ("group", "requirements"),
    [
        ('["zizmor==1.1", "pyyaml==6.0"]', "zizmor==1.0\npyyaml==6.0\n"),
        ('["zizmor==1.0", "pyyaml==6.1"]', "zizmor==1.0\npyyaml==6.0\n"),
        ('["zizmor==1.0"]', "zizmor==1.0\npyyaml==6.0\n"),
        ('["zizmor==1.0", "pyyaml==6.0"]', "zizmor==1.0\n"),
    ],
)
def test_pinned_versions_that_differ_are_a_problem(
    tmp_path: Path, group: str, requirements: str
) -> None:
    assert len(_pins(tmp_path, f"workflows = {group}\n", requirements)) == 1


def test_the_pins_in_the_repository_agree() -> None:
    assert workflow_lint.pin_problems() == []


def test_an_image_needs_a_whole_digest(tmp_path: Path) -> None:
    body = f"runs-on: {HOSTED}\ncontainer: alpine@sha256:zz\nsteps: []\n"
    assert len(_check(tmp_path, _job(body))) == 1


def test_a_docker_local_action_needs_a_digest(tmp_path: Path) -> None:
    action = """
        runs:
          using: docker
          image: docker://alpine:3
        """
    ok = _job(f"runs-on: {HOSTED}\nsteps: []\n")
    problems = _check(tmp_path, ok, extra={"actions/x/action.yml": action})
    assert len(problems) == 1
    assert "runs.image" in problems[0]


def test_a_nested_local_action_is_checked(tmp_path: Path) -> None:
    action = "runs:\n  using: composite\n  steps:\n    - uses: docker://alpine:3\n"
    ok = _job(f"runs-on: {HOSTED}\nsteps: []\n")
    assert len(_check(tmp_path, ok, extra={"actions/a/b/action.yml": action})) == 1


@pytest.mark.parametrize("prefix", ["./", "$/"])
def test_a_local_action_outside_the_actions_directory_is_checked(
    tmp_path: Path, prefix: str
) -> None:
    body = f"runs-on: {HOSTED}\nsteps:\n  - uses: {prefix}tools/act\n"
    action = "runs:\n  using: composite\n  steps:\n    - uses: docker://alpine:3\n"
    (tmp_path / "tools" / "act").mkdir(parents=True)
    (tmp_path / "tools" / "act" / "action.yml").write_text(action, encoding="utf-8")
    assert len(_check(tmp_path, _job(body))) == 1


def test_a_file_that_is_not_text_is_a_problem(tmp_path: Path) -> None:
    path = tmp_path / ".github" / "workflows" / "x.yml"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfe\x00")
    assert len(workflow_lint.explicit_problems(path.parent)) == 1


ALLOWED = [
    "actions/checkout",
    "actions/setup-python",
    "actions/upload-artifact",
    "actions/download-artifact",
    "pypa/gh-action-pypi-publish",
]


def _calls(form: str, level: str) -> str:
    """A release workflow whose step or job ``uses`` the given reference."""
    if level == "job":
        return f"on: push\njobs:\n  a:\n    uses: {form}\n"
    return _job(f"runs-on: {HOSTED}\nsteps:\n  - uses: {form}\n")


@pytest.mark.parametrize("level", ["step", "job"])
@pytest.mark.parametrize("quoted", [False, True])
@pytest.mark.parametrize(
    "form",
    [
        "actions/setup-go@" + SHA[:40],
        "actions/setup-go/sub@" + SHA[:40],
        "astral-sh/setup-uv@" + SHA[:40],
        "actions/cache@" + SHA[:40],
        "owner/repo/.github/workflows/x.yml@" + SHA[:40],
        "actions/checkout/sub@" + SHA[:40],
        "docker://alpine@sha256:" + SHA,
        "docker://alpine:3",
        "./missing",
        "$/missing",
        "./../outside",
        "$/../outside",
    ],
)
def test_the_release_workflow_refuses_what_it_does_not_allow(
    tmp_path: Path, form: str, quoted: bool, level: str
) -> None:
    text = _calls(f'"{form}"' if quoted else form, level)
    assert _check(tmp_path, text, name="release.yml")


@pytest.mark.parametrize("level", ["step", "job"])
@pytest.mark.parametrize("name", ALLOWED)
def test_the_release_workflow_allows_its_named_actions(
    tmp_path: Path, name: str, level: str
) -> None:
    text = _calls(f"{name}@{SHA[:40]}", level)
    problems = _check(tmp_path, text, name="release.yml")
    # A job-level call to an action is not a workflow, but the lint only
    # decides what may be named; zizmor and GitHub decide the rest.
    assert problems == []


@pytest.mark.parametrize("prefix", ["./", "$/"])
@pytest.mark.parametrize("level", ["step", "job"])
def test_the_release_workflow_follows_every_local_form(
    tmp_path: Path, prefix: str, level: str
) -> None:
    called = _job(f"runs-on: {HOSTED}\nsteps:\n  - uses: actions/setup-go@{SHA[:40]}\n")
    text = _calls(f"{prefix}.github/workflows/b.yml", level)
    problems = _check(
        tmp_path, text, name="release.yml", extra={"workflows/b.yml": called}
    )
    assert len(problems) == 1
    assert "b.yml" in problems[0]


def test_an_action_the_release_does_not_reach_may_use_any_action(
    tmp_path: Path,
) -> None:
    text = _calls(f"actions/setup-go@{SHA[:40]}", "step")
    assert _check(tmp_path, text, name="ci.yml") == []


@pytest.mark.parametrize("prefix", ["./", "$/"])
def test_a_local_call_outside_the_repository_is_refused(
    tmp_path: Path, prefix: str
) -> None:
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "action.yml").write_text(
        "runs:\n  using: composite\n  steps: []\n", encoding="utf-8"
    )
    text = _calls(f"{prefix}../outside", "step")
    assert len(_check(tmp_path / "repo", text, name="release.yml")) == 1


def test_the_release_workflow_names_actions_without_regard_to_case(
    tmp_path: Path,
) -> None:
    text = _calls(f"Actions/Checkout@{SHA[:40]}", "step")
    assert _check(tmp_path, text, name="release.yml") == []


def test_a_cache_input_of_a_called_workflow_is_refused(tmp_path: Path) -> None:
    text = (
        "on: push\njobs:\n  a:\n    uses: ./.github/workflows/b.yml\n"
        "    with: { cache: true }\n"
    )
    ok = _job(f"runs-on: {HOSTED}\nsteps: []\n")
    extra = {"workflows/b.yml": ok}
    problems = _check(tmp_path, text, name="release.yml", extra=extra)
    assert len(problems) == 1
    assert "jobs.a.with.cache" in problems[0]


def test_both_action_files_of_a_directory_are_read(tmp_path: Path) -> None:
    release = _job(f"runs-on: {HOSTED}\nsteps:\n  - uses: ./.github/actions/x\n")
    clean = "runs:\n  using: composite\n  steps: []\n"
    cached = (
        f"runs:\n  using: composite\n  steps:\n    - uses: actions/cache@{SHA[:40]}\n"
    )
    extra = {"actions/x/action.yml": clean, "actions/x/action.yaml": cached}
    assert len(_check(tmp_path, release, name="release.yml", extra=extra)) >= 1


@pytest.mark.parametrize(
    "path", ["a\\u0000b", "a" * 300, "README.md", ".github/workflows/release.yml/"]
)
def test_a_local_call_that_is_no_workflow_or_action_is_refused(
    tmp_path: Path, path: str
) -> None:
    (tmp_path / "README.md").write_text("x\n", encoding="utf-8")
    text = _calls(f'"./{path}"', "step")
    assert len(_check(tmp_path, text, name="release.yml")) == 1


def test_a_relative_workflows_path_reports_each_problem_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = "on: push\njobs:\n  a:\n    uses: ./.github/workflows/b.yml\n"
    bad = "on: push\njobs:\n  a:\n    runs-on: self-hosted\n    steps: []\n"
    extra = {"workflows/b.yml": bad}
    _check(tmp_path, release, name="release.yml", extra=extra)
    monkeypatch.chdir(tmp_path)
    problems = workflow_lint.explicit_problems(Path(".github/workflows"))
    assert len(problems) == 1


def _local_action(root: Path, runs: str) -> None:
    path = root / "tools" / "act"
    path.mkdir(parents=True, exist_ok=True)
    (path / "action.yml").write_text(f"name: x\nruns:\n{runs}", encoding="utf-8")


@pytest.mark.parametrize("prefix", ["./", "$/"])
@pytest.mark.parametrize(
    "runs",
    [
        "  using: node24\n  main: index.js\n",
        "  using: node20\n  main: index.js\n",
        "  using: docker\n  image: Dockerfile\n",
        f"  using: docker\n  image: docker://alpine@sha256:{SHA}\n",
        "  using: Composite\n  steps: []\n",
    ],
    ids=["node24", "node20", "dockerfile", "docker-image", "wrong-case"],
)
def test_the_release_refuses_a_local_action_that_is_not_composite(
    tmp_path: Path, runs: str, prefix: str
) -> None:
    _local_action(tmp_path, runs)
    text = _calls(f"{prefix}tools/act", "step")
    problems = _check(tmp_path, text, name="release.yml")
    assert any("composite" in p for p in problems)


def test_the_release_reads_a_composite_local_action(tmp_path: Path) -> None:
    _local_action(tmp_path, "  using: composite\n  steps: []\n")
    text = _calls("./tools/act", "step")
    assert _check(tmp_path, text, name="release.yml") == []


def test_a_workflow_with_a_runs_key_is_refused(tmp_path: Path) -> None:
    text = _job(f"runs-on: {HOSTED}\nsteps: []\n") + "runs: { using: node24 }\n"
    assert any("composite" in p for p in _check(tmp_path, text, name="release.yml"))


def _target(name: str, root: Path) -> str:
    """A ``uses`` naming one kind of target, with the files it needs in ``root``."""
    clean_workflow = _job(f"runs-on: {HOSTED}\nsteps: []\n")
    bad_workflow = _job(
        f"runs-on: {HOSTED}\nsteps:\n  - uses: actions/cache@{SHA[:40]}\n"
    )
    composite = (
        "name: x\nruns:\n  using: composite\n  steps:\n    - uses: actions/cache@"
        + SHA[:40]
        + "\n"
    )
    files = {
        "workflow-ok": (".github/workflows/b.yml", clean_workflow),
        "workflow-bad": (".github/workflows/b.yml", bad_workflow),
        "composite-bad": ("tools/act/action.yml", composite),
        "js": ("tools/act/action.yml", "runs:\n  using: node24\n  main: i.js\n"),
        "dockerfile": (
            "tools/act/action.yml",
            "runs:\n  using: docker\n  image: Dockerfile\n",
        ),
    }
    if name in files:
        path, text = files[name]
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return {
        "workflow-ok": "./.github/workflows/b.yml",
        "workflow-bad": "$/.github/workflows/b.yml",
        "composite-bad": "$/tools/act",
        "js": "./tools/act",
        "dockerfile": "$/tools/act",
        "docker-image": "docker://alpine@sha256:" + SHA,
        "remote-action": "owner/repo@" + SHA[:40],
        "remote-action-path": "owner/repo/sub@" + SHA[:40],
        "remote-workflow": "owner/repo/.github/workflows/w.yml@" + SHA[:40],
    }[name]


# Every target a `uses` can name, and whether the release rules read it
# (a local workflow or composite action) or refuse it (anything else).
TARGETS = {
    "workflow-ok": True,
    "workflow-bad": False,
    "composite-bad": False,
    "js": False,
    "dockerfile": False,
    "docker-image": False,
    "remote-action": False,
    "remote-action-path": False,
    "remote-workflow": False,
}


# A workflow is called by a job, an action by a step.
LEVEL = {name: "job" if "workflow" in name else "step" for name in TARGETS}


@pytest.mark.parametrize("name", sorted(TARGETS))
def test_every_target_of_a_uses_is_read_or_refused(tmp_path: Path, name: str) -> None:
    text = _calls(_target(name, tmp_path), LEVEL[name])
    problems = _check(tmp_path, text, name="release.yml")
    assert (problems == []) is TARGETS[name]


@pytest.mark.parametrize("key", ["Uses", "USES", "With", "Runs-On", "Jobs"])
def test_a_key_the_rules_read_must_be_lowercase(tmp_path: Path, key: str) -> None:
    text = f"on: push\njobs:\n  a:\n    runs-on: {HOSTED}\n    steps: []\n"
    text = text.replace("jobs:", f"{key}:") if key == "Jobs" else text
    if key != "Jobs":
        text = text.replace("steps: []", f"{key}: x")
    problems = _check(tmp_path, text, name="release.yml")
    assert any("must be written" in p for p in problems)


def test_a_duplicate_key_is_refused(tmp_path: Path) -> None:
    text = (
        f"on: push\njobs:\n  a:\n    runs-on: {HOSTED}\n    steps: []\n    steps: []\n"
    )
    assert any("twice" in p for p in _check(tmp_path, text))


def test_the_same_name_in_different_mappings_is_not_a_duplicate(
    tmp_path: Path,
) -> None:
    job = f"    runs-on: {HOSTED}\n    steps: []\n"
    text = f"on: push\njobs:\n  a:\n{job}  b:\n{job}"
    assert _check(tmp_path, text) == []


def test_keys_that_differ_only_in_case_are_a_duplicate(tmp_path: Path) -> None:
    text = (
        f"on: push\njobs:\n  a:\n    runs-on: {HOSTED}\n    Steps: []\n    steps: []\n"
    )
    assert any("twice" in p for p in _check(tmp_path, text))
