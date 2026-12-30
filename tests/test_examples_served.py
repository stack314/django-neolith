"""The example project under ``examples/``, served as its guide says to serve it
in production: under a WSGI server and an ASGI server, from the apps and the
deployer's module that ``neolith run`` takes (ADR 0041 Decisions 2, 6 and 9).

``neolith.wsgi`` and ``neolith.asgi`` rest on how other projects' servers load
an application, which only a run under a real server shows. Each test reads the
guide's own lines, the variables and the server's command, and runs them from
a copy of ``examples/``, with the port changed to one the system picks. The
servers come from the ``test`` group and are started by their commands, so
nothing of theirs is imported here.

Every wait is on a line the server prints, on its answer or on its end, never
on time (T3). A server that outlasts the bound is killed, which ends the wait
and fails the test.
"""

import contextlib
import http.client
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import sysconfig
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import IO

import pytest

from tests import serving
from tests.test_examples import ATTACHED, EXAMPLES, ISBN, MANAGED, _guide_lines

APPLICATIONS = {
    "gunicorn": "neolith.wsgi:application",
    "uvicorn": "neolith.asgi:application",
}
# The port in the guide's commands.
PORT = "8000"
# How each server says where it listens. gunicorn says so before it loads the
# application, uvicorn after.
LISTENING = re.compile(r"(?:Listening at:|running on) http://127\.0\.0\.1:(\d+)")
UNMIGRATED = "(neolith.E018) database catalog: no database at its NAME"

# What the guide asks of the attached host, and what it says is answered.
SHOW, HOLD = ("GET", f"/titles/{ISBN}"), ("POST", f"/holds/{ISBN}")
FRANKENSTEIN = {"isbn": ISBN, "name": "Frankenstein", "copies_free": 1}
ANSWERS = [
    (SHOW, (200, FRANKENSTEIN)),
    (HOLD, (200, {**FRANKENSTEIN, "copies_free": 0})),
    (HOLD, (409, {"kind": "conflict"})),
]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    copy = tmp_path / "examples"
    shutil.copytree(
        EXAMPLES, copy, ignore=shutil.ignore_patterns("__pycache__", ".data")
    )
    return copy


def variables() -> dict[str, str]:
    """The variables the guide exports for a server process."""
    exports = [
        line.removeprefix("export ").split("=", 1)
        for line in _guide_lines()
        if line.startswith("export NEOLITH_")
    ]
    assert len(exports) == 2, exports
    return {name: value for name, value in exports}


def command(server: str) -> list[str]:
    """The guide's one command that starts ``server``, on a free port, with
    the program installed beside this Python and no other on ``PATH``, which
    may be another version than the ``test`` group's."""
    [line] = [line for line in _guide_lines() if line.startswith(f"{server} ")]
    words = shlex.split(line)
    assert APPLICATIONS[server] in words, line
    line, ports = re.subn(rf"\b{PORT}\b", "0", line)
    assert ports == 1, line
    scripts = sysconfig.get_path("scripts")
    program = shutil.which(server, path=scripts)
    assert program, f"no {server} in {scripts}; the test group installs it"
    return [program, *shlex.split(line)[1:]]


@contextlib.contextmanager
def started(
    server: str, project: Path
) -> Iterator[tuple[subprocess.Popen[str], IO[str]]]:
    """``server`` as the guide starts it, and the one stream of all it prints.
    It has a process group of its own, workers included, which is killed when
    the bound passes and on the way out."""
    environment = {
        **variables(),
        # A deprecated call is an error in the server's process too (ADR 0012).
        "PYTHONWARNINGS": "error",
        # gunicorn puts a control socket in the home directory by default.
        "GUNICORN_CMD_ARGS": "--no-control-socket",
    }
    process = subprocess.Popen(  # noqa: S603
        command(server),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        cwd=project,
        env=serving.environment(environment),
        start_new_session=True,
    )

    def kill() -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)

    late = threading.Timer(serving.BOUND, kill)
    late.start()
    assert process.stdout is not None
    try:
        yield process, process.stdout
    finally:
        late.cancel()
        late.join()
        kill()
        process.wait()
        process.stdout.close()


def ask(port: int, method: str, path: str) -> tuple[int, object]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=serving.BOUND)
    try:
        connection.request(method, path)
        reply = connection.getresponse()
        return reply.status, json.loads(reply.read())
    finally:
        connection.close()


def migrate(project: Path) -> None:
    name, apps, settings = ATTACHED[1]
    done = serving.once(name, apps, settings=settings, cwd=project, env={})
    assert done.returncode == 0, done.stderr


def test_a_server_is_given_the_host_that_neolith_run_serves() -> None:
    """The guide's variables name the apps and the module of the attached
    host, whose replies under ``neolith run`` ``test_examples`` checks."""
    _, apps, settings = ATTACHED[2]
    assert variables() == {
        "NEOLITH_APPS": ",".join(apps),
        "NEOLITH_SETTINGS": settings,
    }


@pytest.mark.spec("APP-38")
@pytest.mark.parametrize("server", APPLICATIONS)
def test_the_example_answers_under_a_server(server: str, project: Path) -> None:
    migrate(project)
    printed: list[str] = []
    with started(server, project) as (process, output):
        for line in output:
            printed.append(line)
            if found := LISTENING.search(line):
                break
        else:
            pytest.fail(f"{server} ended before it listened: {''.join(printed)}")
        port = int(found[1])
        answered = [(asked, ask(port, *asked)) for asked, _ in ANSWERS]
        process.send_signal(signal.SIGTERM)
        printed += output
        status = process.wait()
    # It drained and ended by itself: uvicorn ends by the signal it was sent.
    assert status in (0, -signal.SIGTERM), "".join(printed)
    assert answered == ANSWERS, "".join(printed)


@pytest.mark.spec("APP-1")
@pytest.mark.parametrize("server", APPLICATIONS)
def test_a_refused_host_answers_nothing_under_a_server(
    server: str, project: Path
) -> None:
    """The migrate step was left out, so Boot refuses the host as the server
    imports the application. gunicorn listens by then: a request sent to it is
    never answered. uvicorn has not opened its port."""
    printed: list[str] = []
    listened = False
    with started(server, project) as (process, output):
        for line in output:
            printed.append(line)
            if found := LISTENING.search(line):
                listened = True
                with pytest.raises(ConnectionError):
                    ask(int(found[1]), *SHOW)
        status = process.wait()
    said = "".join(printed)
    assert UNMIGRATED in said
    assert listened == (server == "gunicorn"), said
    # It ended by itself, before the bound, and said that it failed.
    assert status > 0, said


def test_the_deploy_checks_run_on_the_example(project: Path) -> None:
    """The second of the guide's two checks before deployment; the first,
    ``neolith check``, runs in ``test_examples``."""
    for name, apps, settings in MANAGED:
        subcommand, *passed = shlex.split(name)
        done = subprocess.run(  # noqa: S603
            [
                *(sys.executable, "-W", "error", "-m", "neolith", subcommand),
                *(*apps, "--settings", settings, *passed),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            cwd=project,
            timeout=serving.BOUND,
            env=serving.environment({}),
        )
        assert done.returncode == 0, done.stderr
        # The guide says that it warns of the middleware this host leaves out.
        assert "security.W001" in done.stderr, done.stderr
