"""The example project under ``examples/``, run as hosts of its own: one app
code, attached in one host, detached in two, and both at once in three
(OVR-5 and OVR-4; ADR 0037 Decision 1).

This tests deployment, not contract behaviour, so it stands outside the shared
contract suite that CONTRIBUTING T2 asks of contract behaviour: what is shown
is that a change of mode changes the deployer's settings module and
environment and nothing else, and that takes several ``neolith`` processes
that no conformance part drives (spec 06 says so for OVR-5). Each process is
started in the directory of one copy of ``examples/``, as a deployer starts
it (ADR 0022 Decision 5), and every wait is on a line the host prints, never
on time (T3).

``COMMANDS`` is every ``neolith`` command these tests run, written once: the
tests run what it lists, and the guide's commands must be among them. What it
takes from ``MANAGED`` is run by ``tests/test_examples_served.py``, which also
serves the example under a WSGI and an ASGI server.

The example names SQLite files. When ``tests/databases.py`` is given a server,
the two tests that run catalog change the databases, and nothing else, in the
host modules of their copy of the example.
"""

import contextlib
import hashlib
import json
import re
import secrets
import shlex
import shutil
import socket
import threading
from collections.abc import Iterator, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from markdown_it import MarkdownIt

from tests import databases, loopback, serving

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
GUIDE = EXAMPLES / "README.md"
ISBN = "9780486284736"  # the first title catalog's second migration adds
KEY_VARIABLE = "EXAMPLE_LENDING_SECRET"

Command = tuple[str, tuple[str, ...], str]

# What the topology tests run: the command, its apps and its settings module.
# ``--bind`` is not part of it: the tests bind port 0, the guide names a port.
# What ``neolith manage`` passes on, from the ``--``, is part of the command.
ATTACHED: list[Command] = [
    ("check", ("catalog", "lending"), "hosts.one_host"),
    ("migrate", ("catalog", "lending"), "hosts.one_host"),
    ("run", ("catalog", "lending"), "hosts.one_host"),
]
CATALOG: list[Command] = [
    ("migrate", ("catalog",), "hosts.catalog_alone"),
    ("run", ("catalog",), "hosts.catalog_alone"),
]
LENDING: list[Command] = [
    ("check", ("lending",), "hosts.lending_alone"),
    ("run", ("lending",), "hosts.lending_alone"),
]
# Both at once (ADR 0031 Decision 3): A holds both apps and serves catalog, B is
# catalog alone, C is lending alone and lists the two. A's migrate step is the
# one that prepares the database A and B share; B's own is in CATALOG.
BOTH: list[Command] = [
    ("check", ("catalog", "lending"), "hosts.primary"),
    ("migrate", ("catalog", "lending"), "hosts.primary"),
    ("run", ("catalog", "lending"), "hosts.primary"),
    ("check", ("lending",), "hosts.front"),
    ("run", ("lending",), "hosts.front"),
]
# Django's check of the settings, before a deployment (ADR 0041 Decision 6).
MANAGED: list[Command] = [
    ("manage -- check --deploy", ("catalog", "lending"), "hosts.one_host"),
]
COMMANDS: list[Command] = [*ATTACHED, *CATALOG, *LENDING, *BOTH, *MANAGED]


def app_hashes(project: Path) -> dict[str, str]:
    """A SHA-256 over each app's files: path from the project, size and bytes,
    ``__pycache__`` aside, since a run writes bytecode."""
    found = {}
    for app in ("catalog", "lending"):
        digest = hashlib.sha256()
        for path in sorted((project / app).rglob("*")):
            relative = path.relative_to(project)
            if path.is_file() and "__pycache__" not in relative.parts:
                data = path.read_bytes()
                name = relative.as_posix().encode()
                digest.update(name + b"\0" + str(len(data)).encode() + b"\0" + data)
        found[app] = digest.hexdigest()
    return found


@pytest.fixture
def given(
    tmp_path: Path,
    django_db_blocker: Any,  # noqa: ANN401
) -> Iterator[databases.Databases]:
    with django_db_blocker.unblock(), databases.given(tmp_path) as made:
        yield made


# The host modules that hold catalog, and so name its database.
WITH_CATALOG = ("one_host", "catalog_alone", "primary")


def name_databases(project: Path, given: databases.Databases, *folders: str) -> None:
    """On a server, end each host module of ``project`` that holds catalog
    with the connection settings a deployer would write there: one database
    for each of ``folders``, the last part of ``EXAMPLE_DATA``, where the
    example keeps one file. On SQLite the modules stay as they are."""
    if given.vendor == "sqlite":
        return
    entries = given.entries(*folders)
    for name in WITH_CATALOG:
        with (project / "hosts" / f"{name}.py").open("a", encoding="utf-8") as module:
            module.write(
                f'\nNEOLITH["DATABASES"] = {{"catalog": {entries!r}[DATA.name]}}\n'
            )


def copies_free(
    root: Path, given: databases.Databases, folder: str, isbn: str
) -> object:
    """The copies catalog's own database records for ``isbn``, read from the
    database that ``folder`` stands for."""
    files = sorted(root.rglob("*.sqlite3"))
    if given.vendor == "sqlite":
        entry = databases.sqlite(root / folder / "catalog.sqlite3")
    else:
        entry = given.entry(folder)
        assert files == [], "a host kept its records in a file, not on the server"
    query = f"SELECT copies_free FROM catalog_title WHERE isbn = '{isbn}'"  # noqa: S608
    [(copies,)] = databases.rows(entry, query)
    return copies


class Runs:
    """The commands one test runs from one project directory, and everything
    they print."""

    def __init__(self, project: Path) -> None:
        self.project = project
        self.commands: list[Command] = []
        self.arguments: list[list[str]] = []
        self.cwds: list[Path] = []
        self.output: list[str] = []

    def once(
        self, name: str, apps: tuple[str, ...], settings: str, env: Mapping[str, str]
    ) -> None:
        done = serving.once(name, apps, settings=settings, cwd=self.project, env=env)
        printed = done.stdout + done.stderr
        assert done.returncode == 0, printed
        self.commands.append((name, apps, settings))
        self.arguments.append(serving.command(name, apps, settings))
        self.cwds.append(self.project)
        self.output.append(printed)

    def host(
        self, apps: tuple[str, ...], settings: str, env: Mapping[str, str]
    ) -> serving.Host:
        host = serving.Host(apps, settings=settings, cwd=self.project, env=env)
        self.commands.append(("run", apps, settings))
        self.arguments.append(host.arguments)
        self.cwds.append(host.cwd)
        return host

    def printed(self, *hosts: serving.Host) -> str:
        return "\n".join([*self.output, *(host.printed() for host in hosts)])


def requests(host: serving.Host) -> list[tuple[int, object]]:
    """The requests the guide makes, in order: show a title, take its one
    copy, take another."""
    asked = [("GET", "titles"), ("POST", "holds"), ("POST", "holds")]
    replies = [host.request(method, f"/{path}/{ISBN}") for method, path in asked]
    return [(status, json.loads(body)) for status, body in replies]


def _shape(arguments: list[str], apps: tuple[str, ...], settings: str) -> list[str]:
    """``arguments`` with the apps and the settings module taken out."""
    return [
        argument
        for argument in arguments
        if argument not in apps and argument != settings
    ]


@pytest.mark.data_path
@pytest.mark.spec("OVR-5")
def test_one_app_code_attached_and_detached(
    tmp_path: Path, given: databases.Databases
) -> None:
    project = tmp_path / "examples"
    shutil.copytree(
        EXAMPLES, project, ignore=shutil.ignore_patterns("__pycache__", ".data")
    )
    name_databases(project, given, "attached", "detached")
    before = app_hashes(project)
    secret = secrets.token_urlsafe(32)
    runs = Runs(project)

    # Attached: both apps in one process, no secret, no address.
    attached_env = {"EXAMPLE_DATA": str(tmp_path / "attached")}
    for name, apps, settings in ATTACHED[:2]:
        runs.once(name, apps, settings, attached_env)
    apps, settings = ATTACHED[2][1:]
    attached = runs.host(apps, settings, attached_env)
    try:
        attached.serving()
        attached_replies = requests(attached)
        attached.stop()
    finally:
        attached.close()

    # Detached: a fresh data directory, catalog in one process and lending in
    # another, which calls it over HTTP with the key in the environment alone.
    catalog_env = {"EXAMPLE_DATA": str(tmp_path / "detached"), KEY_VARIABLE: secret}
    runs.once(*CATALOG[0][:2], CATALOG[0][2], catalog_env)
    catalog = runs.host(CATALOG[1][1], CATALOG[1][2], catalog_env)
    hosts = [attached, catalog]
    try:
        port = catalog.serving()
        lending_env = {
            "EXAMPLE_DATA": str(tmp_path / "detached"),
            KEY_VARIABLE: secret,
            "EXAMPLE_CATALOG_URL": f"http://127.0.0.1:{port}",
        }
        runs.once(*LENDING[0][:2], LENDING[0][2], lending_env)
        lending = runs.host(LENDING[1][1], LENDING[1][2], lending_env)
        hosts.append(lending)
        lending.serving()
        detached_replies = requests(lending)
        # The guide's last claim: with catalog stopped, hold is unavailable.
        catalog.stop()
        with loopback.refusing(port):
            stopped = lending.request("POST", f"/holds/{ISBN}")
        lending.stop()
    finally:
        for host in hosts:
            host.close()

    # One outcome, whatever the mode.
    assert attached_replies == detached_replies
    assert [status for status, _ in attached_replies] == [200, 200, 409]
    assert attached_replies[2][1] == {"kind": "conflict"}
    assert (stopped[0], json.loads(stopped[1])) == (503, {"kind": "unavailable"})
    # In each mode the hold is in the database that mode was given.
    for folder in ("attached", "detached"):
        assert copies_free(tmp_path, given, folder, ISBN) == 0
    # Each call went over HTTP when detached, and only then.
    for line in ("POST /catalog/v1/find", "POST /catalog/v1/hold"):
        found = [text for _, text in catalog.lines if line in text]
        assert len(found) == (1 if "find" in line else 2), catalog.printed()
    assert not any("/catalog/v1/" in line for _, line in attached.lines)
    # The app code is what it was.
    assert app_hashes(project) == before
    # The same working directory for every process, and commands that differ
    # only in the apps, the settings module and the environment.
    assert set(runs.cwds) == {project}
    assert runs.commands == [*ATTACHED[:2], ATTACHED[2], *CATALOG, *LENDING]
    shapes: dict[str, list[list[str]]] = {}
    for (name, apps, settings), arguments in zip(
        runs.commands, runs.arguments, strict=True
    ):
        shapes.setdefault(name, []).append(_shape(arguments, apps, settings))
    for name, same in shapes.items():
        assert all(shape == same[0] for shape in same), (name, same)
    for arguments in runs.arguments:
        assert secret not in " ".join(arguments)
    # The key is in no output.
    assert secret not in runs.printed(*hosts)


def test_a_call_that_times_out_answers_504(tmp_path: Path) -> None:
    """The host has the shortest request deadline there is, which as a rule has
    passed before the call is sent. A call that is sent all the same reaches a
    listener that never answers, so ``timeout`` is the only outcome."""
    project = tmp_path / "examples"
    shutil.copytree(
        EXAMPLES, project, ignore=shutil.ignore_patterns("__pycache__", ".data")
    )
    (project / "hosts" / "hurried.py").write_text(
        "from hosts.lending_alone import *\n"
        'NEOLITH = {**NEOLITH, "REQUEST_DEADLINE": 0.001}\n',
        encoding="utf-8",
    )
    with socket.create_server(("127.0.0.1", 0)) as silent:
        env = {
            KEY_VARIABLE: secrets.token_urlsafe(32),
            "EXAMPLE_CATALOG_URL": f"http://127.0.0.1:{silent.getsockname()[1]}",
        }
        lending = serving.Host(
            ("lending",), settings="hosts.hurried", cwd=project, env=env
        )
        try:
            lending.serving()
            for method, path in (("GET", "titles"), ("POST", "holds")):
                status, body = lending.request(method, f"/{path}/{ISBN}")
                assert (status, json.loads(body)) == (504, {"kind": "timeout"})
            lending.stop()
        finally:
            lending.close()


# Each standard kind, and one catalog.v1 does not name: the status spec 03 gives
# it (Errors; 422 for a kind that is not standard), which the stand-in below
# sends, and the status lending answers.
STATUSES = {
    "not_found": (404, 404),
    "conflict": (409, 409),
    "timeout": (504, 504),
    "unavailable": (503, 503),
    "internal": (500, 500),
    "invalid_argument": (400, 502),
    "unauthenticated": (401, 502),
    "permission_denied": (403, 502),
    "on_loan": (422, 502),
}


class RefusingCatalog(BaseHTTPRequestHandler):
    """A stand-in for catalog's host that ends each call with the kind the
    request gives as its ISBN."""

    def do_POST(self) -> None:
        size = int(self.headers["Content-Length"])
        kind = json.loads(self.rfile.read(size))["isbn"]
        body = json.dumps({"kind": kind, "message": "refused"}).encode()
        self.send_response(STATUSES[kind][0])
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Print nothing."""


def test_the_status_lending_answers_for_each_kind(tmp_path: Path) -> None:
    project = tmp_path / "examples"
    shutil.copytree(
        EXAMPLES, project, ignore=shutil.ignore_patterns("__pycache__", ".data")
    )
    answered: dict[tuple[str, str], tuple[int, object]] = {}
    with ThreadingHTTPServer(("127.0.0.1", 0), RefusingCatalog) as catalog:
        threading.Thread(target=catalog.serve_forever, daemon=True).start()
        env = {
            KEY_VARIABLE: secrets.token_urlsafe(32),
            "EXAMPLE_CATALOG_URL": f"http://127.0.0.1:{catalog.server_port}",
        }
        lending = serving.Host(
            ("lending",), settings="hosts.lending_alone", cwd=project, env=env
        )
        try:
            lending.serving()
            for method, path in (("GET", "titles"), ("POST", "holds")):
                for kind in STATUSES:
                    status, body = lending.request(method, f"/{path}/{kind}")
                    answered[path, kind] = (status, json.loads(body))
            lending.stop()
        finally:
            lending.close()
            catalog.shutdown()
    assert answered == {
        (path, kind): (status, {"kind": kind})
        for path in ("titles", "holds")
        for kind, (_, status) in STATUSES.items()
    }


PRIDE = "9780141439518"  # two copies: the title the moves of the guide hold


def test_front_keeps_the_hosts_own_warnings(tmp_path: Path) -> None:
    """The ``LOGGING`` of ``hosts.front`` adds the routing lines and takes none
    of the host's own away: a plain-HTTP origin that is not loopback is warned
    of, as under ``hosts.lending_alone``."""
    project = tmp_path / "examples"
    shutil.copytree(
        EXAMPLES, project, ignore=shutil.ignore_patterns("__pycache__", ".data")
    )
    key = {KEY_VARIABLE: secrets.token_urlsafe(32), "EXAMPLE_DATA": str(tmp_path)}
    urls = "http://192.0.2.1:8000,http://192.0.2.2:8000"
    done = serving.once(
        "check",
        ("lending",),
        settings="hosts.front",
        cwd=project,
        env={**key, "EXAMPLE_CATALOG_URLS": urls},
    )
    assert done.returncode == 0, done.stderr
    assert done.stderr.count("neolith.W002") == 2, done.stderr
    assert key[KEY_VARIABLE] not in done.stdout + done.stderr


def _count(host: serving.Host, text: str) -> int:
    return sum(1 for _, line in host.lines if text in line)


@pytest.mark.data_path
@pytest.mark.spec("OVR-4", "OVR-5")
def test_both_at_once_moves_only_an_idempotent_call(
    tmp_path: Path, given: databases.Databases
) -> None:
    project = tmp_path / "examples"
    shutil.copytree(
        EXAMPLES, project, ignore=shutil.ignore_patterns("__pycache__", ".data")
    )
    name_databases(project, given, "shared")
    before = app_hashes(project)
    secret = secrets.token_urlsafe(32)
    data = {"EXAMPLE_DATA": str(tmp_path / "shared"), KEY_VARIABLE: secret}
    runs = Runs(project)
    hosts: list[serving.Host] = []

    def front(urls: list[str]) -> serving.Host:
        env = {**data, "EXAMPLE_CATALOG_URLS": ",".join(urls)}
        runs.once(*BOTH[3], env)
        host = runs.host(BOTH[4][1], BOTH[4][2], env)
        hosts.append(host)
        host.serving()
        return host

    gone = contextlib.ExitStack()  # keeps A's port once A has stopped
    try:
        # One database for A and B, migrated once before either starts.
        runs.once(*BOTH[0], data)
        runs.once(*BOTH[1], data)
        a = runs.host(BOTH[2][1], BOTH[2][2], data)
        hosts.append(a)
        a.serving()
        b = runs.host(CATALOG[1][1], CATALOG[1][2], data)
        hosts.append(b)
        b.serving()
        origin = {"A": f"http://127.0.0.1:{a.port}", "B": f"http://127.0.0.1:{b.port}"}
        c = front([origin["A"], origin["B"]])

        # A request to A stays in-process: A logs the request and no POST.
        status, body = a.request("GET", f"/titles/{ISBN}")
        assert (status, json.loads(body)["copies_free"]) == (200, 1)
        a.wait_for(f"GET /titles/{ISBN}")

        # A hold through C is served by A, which logs the POST.
        status, body = c.request("POST", f"/holds/{ISBN}")
        assert (status, json.loads(body)["copies_free"]) == (200, 0)
        a.wait_for("POST /catalog/v1/hold")

        # With A stopped, find moves to B, and B shows A's hold: one database.
        a.stop()
        gone.enter_context(loopback.refusing(a.port))
        first = c
        status, body = c.request("GET", f"/titles/{ISBN}")
        assert (status, json.loads(body)["copies_free"]) == (200, 0)
        c.wait_for("trying provider 2")
        b.wait_for("POST /catalog/v1/find")

        # A hold does not move: it may have run, and it is not idempotent.
        status, body = c.request("POST", f"/holds/{ISBN}")
        assert (status, json.loads(body)) == (503, {"kind": "unavailable"})
        c.wait_for("is not idempotent, so the call is not moved")

        # The move the guide describes: C lists B first, and B serves a hold.
        c.stop()
        c = front([origin["B"], origin["A"]])
        status, body = c.request("POST", f"/holds/{PRIDE}")
        assert (status, json.loads(body)["copies_free"]) == (200, 1)
        b.wait_for("POST /catalog/v1/hold")
        second = c
        # Then C lists B alone, and A, catalog dropped, is lending alone
        # under the same module.
        c.stop()
        c = front([origin["B"]])
        env = {**data, "EXAMPLE_CATALOG_URLS": origin["B"]}
        lone = runs.host(BOTH[4][1], BOTH[4][2], env)
        hosts.append(lone)
        lone.serving()
        for host in (lone, c):
            status, body = host.request("GET", f"/titles/{PRIDE}")
            assert (status, json.loads(body)["copies_free"]) == (200, 1)
        lone.stop()
        c.stop()
        b.stop()
        # A line is counted only once its host has stopped, which reads all it
        # printed: a count taken earlier would miss a line not yet read.
        assert _count(a, "POST /catalog/v1/find") == 0, a.printed()
        assert _count(a, "POST /catalog/v1/hold") == 1, a.printed()
        assert _count(first, "trying provider 2") == 1, first.printed()
        assert _count(first, "is not idempotent, so the call is not moved") == 1
        assert _count(second, "trying provider") == 0, second.printed()
        assert _count(second, "not moved") == 0, second.printed()
        # B served the hold of the move and none else: the 503 hold never
        # reached it. Its three finds are the one that moved, the lone host's
        # and the last C's.
        assert _count(b, "POST /catalog/v1/hold") == 1, b.printed()
        assert _count(b, "POST /catalog/v1/find") == 3, b.printed()
    finally:
        gone.close()
        for host in hosts:
            host.close()

    # One hold through each of A and B, both in the one database they share.
    assert copies_free(tmp_path, given, "shared", ISBN) == 0
    assert copies_free(tmp_path, given, "shared", PRIDE) == 1
    assert app_hashes(project) == before
    assert set(runs.cwds) == {project}
    for arguments in runs.arguments:
        assert secret not in " ".join(arguments)
    assert secret not in runs.printed(*hosts)


_NEOLITH = re.compile(r"\bneolith (check|migrate|run|manage)\b")


def _guide_lines(text: str | None = None) -> list[str]:
    """The lines of the guide's code blocks, in order, as CommonMark reads
    them; a command in an HTML block fails, since it cannot be read."""
    lines: list[str] = []
    for token in MarkdownIt("commonmark").parse(
        text or GUIDE.read_text(encoding="utf-8")
    ):
        if token.type in ("fence", "code_block"):
            lines += [line.strip() for line in token.content.splitlines()]
        elif token.type == "html_block":
            assert not _NEOLITH.search(token.content), (
                f"command in HTML: {token.content!r}"
            )
    return lines


def _guide_commands_in(text: str) -> list[str]:
    return [line for line in _guide_lines(text) if _NEOLITH.search(line)]


def _guide_commands() -> list[str]:
    """Every line of a code block that runs a neolith command. A line that
    runs one behind a prefix (a variable, ``python -m``, a prompt) is not
    a command the comparison below could read, so it fails there."""
    return _guide_commands_in(GUIDE.read_text(encoding="utf-8"))


def _without_bind(words: list[str]) -> list[str]:
    kept: list[str] = []
    skip = False
    for word in words:
        if skip:
            skip = False
        elif word == "--bind":
            skip = True
        elif not word.startswith("--bind="):
            kept.append(word)
    return kept


def _as_command(line: str) -> Command:
    words = shlex.split(line)
    end = words.index("--") if "--" in words else len(words)
    words, passed = _without_bind(words[:end]), words[end:]
    assert words[0] == "neolith", line
    assert words[-2] == "--settings", line
    return " ".join([words[1], *passed]), tuple(words[2:-2]), words[-1]


def test_the_guide_runs_what_ci_runs() -> None:
    lines = _guide_commands()
    assert lines, "the guide shows no neolith command"
    commands = [_as_command(line) for line in lines]
    for line, command in zip(lines, commands, strict=True):
        assert command in COMMANDS, f"the guide's {line!r} is never run"
    # And the other way: every command the tests run is one the guide shows.
    assert set(commands) == set(COMMANDS)
    # A host that holds catalog is migrated before it is run.
    for index, (name, apps, settings) in enumerate(commands):
        if name == "run" and "catalog" in apps:
            assert ("migrate", apps, settings) in commands[:index], lines[index]
    # The address lending is given is where the guide runs catalog.
    text = GUIDE.read_text(encoding="utf-8")
    (given,) = re.findall(r"EXAMPLE_CATALOG_URL=http://127\.0\.0\.1:(\d+)", text)
    (run,) = [
        line for line in lines if "hosts.catalog_alone" in line and " run " in line
    ]
    assert re.findall(r"--bind 127\.0\.0\.1:(\d+)", run) == [given]
    # Every host module the guide names is a file of hosts/, and every file of
    # hosts/ is named in the guide.
    modules = {
        path.stem
        for path in (EXAMPLES / "hosts").glob("*.py")
        if path.stem != "__init__"
    }
    named = set(re.findall(r"\bhosts\.([a-z_]+)", GUIDE.read_text(encoding="utf-8")))
    assert named == modules


_COMMAND = "neolith run lending catalog --settings hosts.one_host"
_BLOCKS = {
    "fenced": f"```\n{_COMMAND}\n```\n",
    "indented fence": f"  ```\n  {_COMMAND}\n  ```\n",
    "tilde": f"~~~\n{_COMMAND}\n~~~\n",
    "four backticks": f"````\n{_COMMAND}\n````\n",
    "info string": f"```\n{_COMMAND}\n```bash\nmore\n",
    "unclosed": f"```\n{_COMMAND}\n",
    "indented": f"text\n\n    {_COMMAND}\n",
    "in a list item": f"- item\n\n    ```\n    {_COMMAND}\n    ```\n",
    "list item indented": f"- item\n\n      {_COMMAND}\n",
    "in a quote": f"> ```\n> {_COMMAND}\n> ```\n",
}


@pytest.mark.parametrize("form", list(_BLOCKS))
def test_a_command_in_any_code_block_is_read(form: str) -> None:
    assert _COMMAND in _guide_lines(_BLOCKS[form])
    assert _guide_commands_in(_BLOCKS[form]) == [_COMMAND]


def test_a_command_in_an_html_block_fails() -> None:
    with pytest.raises(AssertionError, match="command in HTML"):
        _guide_lines(f"<pre>\n{_COMMAND}\n</pre>\n")


def test_a_command_the_guide_changes_is_noticed() -> None:
    # The comparison above reads what is written: a changed apps list or
    # settings module is not among the commands that are run.
    line = "neolith run catalog lending --settings hosts.nowhere --bind 127.0.0.1:8000"
    for prefixed in ("X=1 " + line, "python -m " + line, "$ " + line):
        assert _NEOLITH.search(prefixed)
        with pytest.raises(AssertionError):
            _as_command(prefixed)
    assert _as_command(line) not in COMMANDS
    assert _as_command(line.replace("hosts.nowhere", "hosts.one_host")) in COMMANDS
    # So is a changed command after the ``--``, or one with no ``--``.
    line = "neolith manage catalog lending --settings hosts.one_host"
    assert _NEOLITH.search(f"$ {line}")
    assert _as_command(f"{line} -- check --deploy") in COMMANDS
    for changed in (line, f"{line} -- check", f"{line} -- check --deploy --tag x"):
        assert _as_command(changed) not in COMMANDS


def test_the_app_hash_sees_a_changed_file_and_not_bytecode(tmp_path: Path) -> None:
    project = tmp_path / "examples"
    shutil.copytree(EXAMPLES, project, ignore=shutil.ignore_patterns("__pycache__"))
    before = app_hashes(project)
    assert before["catalog"] != before["lending"]
    (project / "lending" / "__pycache__").mkdir(exist_ok=True)
    (project / "lending" / "__pycache__" / "views.pyc").write_bytes(b"bytecode")
    assert app_hashes(project) == before
    (project / "lending" / "views.py").write_text("# changed\n", encoding="utf-8")
    after = app_hashes(project)
    assert after["lending"] != before["lending"]
    assert after["catalog"] == before["catalog"]
    (project / "catalog" / "new.py").write_text("", encoding="utf-8")
    assert app_hashes(project)["catalog"] != before["catalog"]
