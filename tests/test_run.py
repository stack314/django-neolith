"""``neolith run`` and ``neolith migrate``: the lifecycle in order, Serve and
Drain, and the schema step (spec 05; ADR 0022 Decisions 9 to 12).

A process hosts one set of apps, and Drain answers a signal, so every test
of the command line starts ``python -m neolith`` as a process of its own,
in a directory that holds the deployer's settings module. A test holds a
request in flight through named pipes (``tests/run_apps/desk/views.py``),
and waits on lines the host prints, never on time (T3). The databases are
SQLite files, or on the server ``tests/databases.py`` names.
"""

import contextlib
import http.client
import importlib.metadata
import io
import ipaddress
import logging
import os
import queue
import signal
import socket
import subprocess
import sys
import textwrap
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.servers.basehttp import ThreadedWSGIServer, WSGIRequestHandler
from hypothesis import given, settings
from hypothesis import strategies as st

from neolith import __version__, _checks, _cli, _server
from tests import databases, loopback
from tests.hosting import NEOLITH_KEYS

DESK = "tests.run_apps.desk"
# A bound no test waits out: a test that would wait for it fails on its own
# timeout instead.
LONG = 600
_WAIT = 60

_DEPLOYER = """\
SECRET_KEY = "a key for one test process only"
ALLOWED_HOSTS = ["127.0.0.1", "[::1]", "localhost"]
MIDDLEWARE = [
    "neolith.middleware.RootMiddleware",
    "neolith.middleware.PrincipalMiddleware",
]
ROOT_URLCONF = "tests.run_apps.desk.urls"
USE_TZ = True
# Its apps are called in-process only, with no caller backend (ADR 0027).
SILENCED_SYSTEM_CHECKS = ["neolith.W004"]
NEOLITH = {neolith!r}
"""


# The command line, with the deployer's module imported through importlib's
# LazyLoader, so that its code runs when it is first read, not imported.
_LAZY = """\
import importlib.abc, importlib.machinery, importlib.util, sys

class Lazy(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name != "deployer":
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is not None and spec.loader is not None:
            spec.loader = importlib.util.LazyLoader(spec.loader)
        return spec

sys.meta_path.insert(0, Lazy())
from neolith._cli import main
sys.exit(main(sys.argv[1:]))
"""


class Site:
    """A directory with the deployer's settings module ``deployer``, a
    database per app, and the pipes the desk app's views wait on."""

    def __init__(self, root: Path, given: databases.Databases) -> None:
        self.root = root
        self.given = given
        self.pipes = root / "pipes"
        self.pipes.mkdir()

    def database(self, label: str) -> dict[str, str]:
        return self.given.entry(label)

    def databases(self, *labels: str) -> dict[str, dict[str, str]]:
        return self.given.entries(*labels)

    def touched(self, *labels: str) -> list[str]:
        """The labels in whose database anything was made."""
        return [label for label in labels if databases.touched(self.database(label))]

    def deployer(
        self, neolith: dict[str, Any] | None = None, *, below: str = ""
    ) -> None:
        if neolith is None:
            neolith = {"DATABASES": self.databases("desk")}
        text = _DEPLOYER.format(neolith=neolith) + textwrap.dedent(below)
        (self.root / "deployer.py").write_text(text, encoding="utf-8")

    def env(self) -> dict[str, str]:
        return {
            "PYTHONPATH": os.pathsep.join([str(self.root), *sys.path]),
            "NEOLITH_RUN_PIPES": str(self.pipes),
            "PATH": os.environ.get("PATH", ""),
        }

    def neolith(
        self, *arguments: str, env: dict[str, str] | None = None, lazy: bool = False
    ) -> subprocess.CompletedProcess[str]:
        entry = ["-c", _LAZY] if lazy else ["-m", "neolith"]
        return subprocess.run(  # noqa: S603
            [sys.executable, "-W", "error", *entry, *arguments],
            capture_output=True,
            text=True,
            check=False,
            cwd=self.root,
            timeout=_WAIT,
            env=env or self.env(),
        )

    def migrate(self, *apps: str) -> subprocess.CompletedProcess[str]:
        return self.neolith("migrate", *(apps or (DESK,)), "--settings", "deployer")

    def hold(self, name: str) -> "Held":
        return Held(self.pipes, name)

    def serve(self, *apps: str, bind: str = "127.0.0.1:0") -> "Served":
        return Served(self, list(apps or (DESK,)), bind)


class Held:
    """A request held in flight by the desk app's views."""

    def __init__(self, pipes: Path, name: str) -> None:
        self.started = pipes / f"{name}.started"
        self.release = pipes / f"{name}.release"
        os.mkfifo(self.started)
        os.mkfifo(self.release)

    def wait_started(self) -> None:
        _bounded(lambda: self.started.read_text(encoding="utf-8"))

    def let_go(self) -> None:
        _bounded(lambda: self.release.write_text("go\n", encoding="utf-8"))


def _bounded(work: Callable[[], object]) -> None:
    """Run ``work``, which opens a pipe and so blocks until the other end
    opens it, on a thread of its own, failing the test after ``_WAIT``."""
    done = threading.Event()
    failure: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as error:
            failure.append(error)
        finally:
            done.set()

    threading.Thread(target=run, daemon=True).start()
    assert done.wait(_WAIT), "a pipe was never opened at its other end"
    if failure:
        raise failure[0]


class Served:
    """``neolith run`` in a process of its own, with what it prints."""

    def __init__(self, site: Site, apps: list[str], bind: str) -> None:
        self.process = subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                "-W",
                "error",
                "-m",
                "neolith",
                "run",
                *apps,
                "--settings",
                "deployer",
                "--bind",
                bind,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=site.root,
            env=site.env(),
        )
        self.lines: queue.Queue[tuple[str, str | None]] = queue.Queue()
        self.seen: list[tuple[str, str]] = []
        assert self.process.stdout is not None
        assert self.process.stderr is not None
        self.readers = [
            threading.Thread(target=self._read, args=(name, stream), daemon=True)
            for name, stream in (
                ("out", self.process.stdout),
                ("err", self.process.stderr),
            )
        ]
        for reader in self.readers:
            reader.start()
        self.port = 0
        self.ends = 0

    def _read(self, name: str, stream: IO[str]) -> None:
        for line in stream:
            self.lines.put((name, line.rstrip("\n")))
        self.lines.put((name, None))

    def wait_for(self, text: str) -> str:
        """The first line, on either stream, that contains ``text``."""
        while self.ends < 2:
            try:
                name, line = self.lines.get(timeout=_WAIT)
            except queue.Empty:
                break
            if line is None:
                self.ends += 1
                continue
            self.seen.append((name, line))
            if text in line:
                return line
        pytest.fail(f"no line with {text!r}; printed: {self.seen}")

    def serving(self) -> int:
        line = self.wait_for("neolith: serving ")
        address = line.split(" at http://", 1)[1].split("/", 1)[0]
        self.port = int(address.rsplit(":", 1)[1])
        return self.port

    def stop(self, number: int = signal.SIGTERM) -> None:
        self.process.send_signal(number)

    def ended(self) -> tuple[int, list[tuple[str, str]]]:
        """The exit status, and every line printed."""
        status = self.process.wait(timeout=_WAIT)
        while self.ends < 2:
            name, line = self.lines.get(timeout=_WAIT)
            if line is None:
                self.ends += 1
            else:
                self.seen.append((name, line))
        return status, self.seen

    def close(self) -> None:
        """Kill the process if it still runs, and close its pipes."""
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=_WAIT)
        for reader in self.readers:
            reader.join(timeout=_WAIT)
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                stream.close()


@pytest.fixture
def site(
    tmp_path: Path,
    django_db_blocker: Any,  # noqa: ANN401
) -> Iterator[Site]:
    with django_db_blocker.unblock(), databases.given(tmp_path) as given:
        yield Site(tmp_path, given)


@pytest.fixture
def served(site: Site) -> Iterator[Callable[..., Served]]:
    started: list[Served] = []

    def start(*apps: str, bind: str = "127.0.0.1:0") -> Served:
        process = site.serve(*apps, bind=bind)
        started.append(process)
        return process

    yield start
    for process in started:
        process.close()


# Every socket a test opens, closed after the test.
_OPENED: list[socket.socket] = []


@pytest.fixture(autouse=True)
def _sockets_closed() -> Iterator[None]:
    yield
    while _OPENED:
        _OPENED.pop().close()


def connect(port: int, host: str = "127.0.0.1") -> socket.socket:
    connection = socket.create_connection((host, port), timeout=_WAIT)
    _OPENED.append(connection)
    return connection


def send(connection: socket.socket, path: str) -> None:
    connection.sendall(
        f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode("ascii")
    )


def response(connection: socket.socket) -> tuple[int, bytes, str | None]:
    """The status, body and ``Connection`` header of the next response."""
    reply = http.client.HTTPResponse(connection)
    reply.begin()
    return reply.status, reply.read(), reply.getheader("Connection")


def closed_by_server(connection: socket.socket) -> bool:
    """Whether the server has closed the connection: a read finds its end."""
    try:
        return connection.recv(1) == b""
    except ConnectionResetError:
        return True


def lines(seen: list[tuple[str, str]], stream: str) -> list[str]:
    return [line for name, line in seen if name == stream]


# The command line's own input: usage errors leave with status 2.


@pytest.mark.spec("APP-16")
@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["serve", DESK, "--settings", "deployer"],
        ["run", "--settings", "deployer"],
        ["run", DESK],
        ["run", DESK, "--settings", "deployer", "--settings", "deployer"],
        ["run", DESK, "--set", "deployer"],
        ["run", DESK, "--settings", "deployer", "--bind", "8000"],
        ["run", DESK, "--settings", "deployer", "--bind", "1:1", "--bind", "1:1"],
        ["run", DESK, "--settings", "deployer", "--migrate"],
        ["migrate", DESK, "--settings", "deployer", "--bind", "127.0.0.1:0"],
        ["migrate", DESK, "--settings", "deployer", "--check"],
    ],
    ids=[
        "no command",
        "unknown command",
        "no app",
        "no settings",
        "settings twice",
        "abbreviated option",
        "malformed bind",
        "bind twice",
        "unknown option",
        "bind to migrate",
        "check to migrate",
    ],
)
def test_a_mistake_in_the_arguments_exits_with_usage_and_status_2(
    site: Site, arguments: list[str]
) -> None:
    site.deployer()
    ran = site.neolith(*arguments)
    assert ran.returncode == 2, ran.stderr
    assert "usage: neolith" in ran.stderr
    assert not site.touched("desk")


@pytest.mark.spec("APP-16")
@pytest.mark.parametrize(
    ("text", "admitted"),
    [
        ("127.0.0.1:8000", ("127.0.0.1", 8000, False)),
        ("0.0.0.0:0", ("0.0.0.0", 0, False)),  # noqa: S104
        ("10.1.2.3:65535", ("10.1.2.3", 65535, False)),
        ("localhost:8000", ("localhost", 8000, False)),
        ("api.example.com:80", ("api.example.com", 80, False)),
        ("a-b.c1:1", ("a-b.c1", 1, False)),
        ("[::1]:0", ("::1", 0, True)),
        ("[2001:db8::1]:8080", ("2001:db8::1", 8080, True)),
        ("[::ffff:10.0.0.1]:80", ("::ffff:10.0.0.1", 80, True)),
    ],
)
def test_bind_admits_an_address_and_a_port(
    text: str, admitted: tuple[str, int, bool]
) -> None:
    assert _cli.parse_bind(text) == admitted


@pytest.mark.spec("APP-16")
@pytest.mark.parametrize(
    "text",
    [
        "",
        "8000",
        ":8000",
        "127.0.0.1",
        "127.0.0.1:",
        "127.0.0.1:65536",
        "127.0.0.1:080",
        "127.0.0.1:-1",
        "127.0.0.1:+80",
        "127.0.0.1: 80",
        "127.0.0.1:\uff18\uff10",
        "127.0.0.1:80:80",
        "01.2.3.4:80",
        "1.2.3:80",
        "256.1.1.1:80",
        "-host:80",
        "host-:80",
        "a..b:80",
        "host_name:80",
        "host.:80",
        f"{'a' * 64}:80",
        f"{'a.' * 127}a:80",
        "hôst:80",
        " localhost:80",
        "::1:80",
        "[::1]",
        "[::1]80",
        "[::1:80",
        "[fe80::1%eth0]:80",
        "[127.0.0.1]:80",
        "[]:80",
        "[::1]:65536",
        "0x7f000001:0",
        "0x7f.0x0.0x0.0x1:0",
        "127.0.0.0x1:0",
        "0x0:0",
        "1.2.3.0x:80",
        "0177.0.0.1:80",
        "a.0X1f:80",
    ],
)
def test_bind_refuses_anything_else(text: str) -> None:
    with pytest.raises(ValueError, match=r"^--bind: expected <host>:<port>"):
        _cli.parse_bind(text)


def test_the_console_script_finds_modules_from_the_working_directory(
    site: Site,
) -> None:
    """``python -m`` puts the working directory on the path, and the script
    does the same, so the deployer's module is found either way."""
    site.deployer()
    script = Path(sys.executable).parent / "neolith"
    ran = subprocess.run(  # noqa: S603
        [str(script), "migrate", DESK, "--settings", "deployer"],
        capture_output=True,
        text=True,
        check=False,
        cwd=site.root,
        timeout=_WAIT,
        env={**site.env(), "PYTHONPATH": os.pathsep.join(sys.path)},
    )
    assert ran.returncode == 0, ran.stderr
    assert site.touched("desk") == ["desk"]


@pytest.mark.spec("APP-1")
@pytest.mark.parametrize(
    ("closed", "command", "status"),
    [("1", "migrate", 0), ("2", "run", 1), ("1", "run", 1)],
)
def test_a_closed_standard_stream_changes_no_outcome(
    site: Site, closed: str, command: str, status: int
) -> None:
    site.deployer()
    ran = subprocess.run(  # noqa: S603
        [
            "/bin/sh",
            "-c",
            f'exec "$0" "$@" {closed}>&-',
            sys.executable,
            "-W",
            "error",
            "-m",
            "neolith",
            command,
            DESK,
            "--settings",
            "deployer",
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=site.root,
        timeout=_WAIT,
        env=site.env(),
    )
    assert ran.returncode == status, ran.stderr
    assert "Traceback" not in ran.stderr
    assert site.touched("desk") == (["desk"] if command == "migrate" else [])


def test_the_host_s_log_is_printed_once_beside_the_refusals(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log = _cli._HostLog()
    record = logging.LogRecord(
        "neolith.host", logging.WARNING, __file__, 1, "(id) warned\nagain", (), None
    )
    log.emit(record)
    record = logging.LogRecord(
        "neolith.host", logging.ERROR, __file__, 1, "refused:\nline", (), None
    )
    log.emit(record)
    try:
        raise RuntimeError("the cause")
    except RuntimeError:
        failure = sys.exc_info()
    log.emit(
        logging.LogRecord(
            "neolith.host", logging.ERROR, __file__, 1, "logged only", (), failure
        )
    )
    _cli._report(ImproperlyConfigured("refused:\nline\nmore"), log.printed)
    printed = capsys.readouterr().err.splitlines()
    assert printed[:5] == [
        "neolith: warning: (id) warned",
        "neolith: warning: again",
        "neolith: refused:",
        "neolith: line",
        "neolith: logged only",
    ]
    assert printed[-2:] == ["RuntimeError: the cause", "neolith: more"]


def test_the_package_installs_one_console_script() -> None:
    scripts = importlib.metadata.entry_points(group="console_scripts")
    found = [s for s in scripts if s.value.startswith("neolith")]
    assert [(s.name, s.value) for s in found] == [("neolith", "neolith._cli:main")]


# The deployer's settings module.


@pytest.mark.spec("APP-16")
@pytest.mark.parametrize("command", ["run", "migrate"])
@pytest.mark.parametrize(
    ("below", "message"),
    [
        (
            "from neolith.host import build_settings\n"
            f"globals().update(build_settings([{DESK!r}], globals()))\n",
            "neolith: settings: deployer already calls build_settings; pass the "
            "module that holds the deployer's names, or serve this one through "
            "DJANGO_SETTINGS_MODULE",
        ),
        (
            "from django.conf import settings\nsettings.DEBUG\n",
            "neolith: settings: deployer reads Django settings at import; it holds "
            "the deployer's names, which are read before settings exist",
        ),
        (
            "from django.conf import settings\nsettings.configure()\n",
            "neolith: settings: deployer configured Django's settings while it was "
            "imported; it holds the deployer's names, which are read before "
            "settings exist",
        ),
        (
            "raise RuntimeError('the module fails')\n",
            "neolith: settings: deployer cannot be imported: RuntimeError: the "
            "module fails",
        ),
    ],
    ids=["calls the builder", "reads a setting", "configures", "raises"],
)
@pytest.mark.parametrize("lazy", [False, True], ids=["imported", "lazily imported"])
def test_a_settings_module_of_the_wrong_kind_is_refused(
    site: Site, command: str, below: str, message: str, lazy: bool
) -> None:
    site.deployer(below=below)
    ran = site.neolith(command, DESK, "--settings", "deployer", lazy=lazy)
    assert ran.returncode == 1, ran.stderr
    assert message in ran.stderr.splitlines()[0] + ran.stderr, ran.stderr
    assert not site.touched("desk")


@pytest.mark.spec("APP-16")
@pytest.mark.parametrize("command", ["run", "migrate"])
def test_an_app_that_reads_a_setting_at_import_is_refused_by_name(
    site: Site, command: str
) -> None:
    site.deployer()
    ran = site.neolith(command, "tests.settings_apps.reader", "--settings", "deployer")
    assert ran.returncode == 1
    assert (
        "neolith: app tests.settings_apps.reader: reads Django settings at import; "
        "a declaration is read before settings exist" in ran.stderr.splitlines()
    ), ran.stderr


@pytest.mark.spec("APP-16")
def test_a_settings_module_that_cannot_be_found_is_refused(site: Site) -> None:
    ran = site.neolith("run", DESK, "--settings", "elsewhere")
    assert ran.returncode == 1, ran.stderr
    assert (
        "neolith: settings: elsewhere cannot be imported: ModuleNotFoundError: No "
        "module named 'elsewhere'" in ran.stderr
    )


@pytest.mark.conformance_case("lifecycle_refused_settings_stop_the_host")
@pytest.mark.spec("APP-16")
@pytest.mark.parametrize("command", ["run", "migrate"])
def test_a_default_database_is_refused_with_the_other_settings_refusals(
    site: Site, command: str
) -> None:
    """A host named on the command line is closed (ADR 0022 Decision 4); the
    refusal comes with the other refusals of Configure."""
    site.deployer(
        {
            "DATABASES": {**site.databases("desk", "default")},
            "OTHER": 1,
        }
    )
    ran = site.neolith(command, DESK, "--settings", "deployer")
    assert ran.returncode == 1, ran.stderr
    refusals = [line for line in ran.stderr.splitlines() if line.startswith("neolith:")]
    assert refusals == [
        f"neolith: NEOLITH: unknown key 'OTHER'; {NEOLITH_KEYS}",
        "neolith: database default: a host named by its apps hosts declared apps "
        "only; a host with a default database is built by a settings module",
    ]


def test_the_environment_s_settings_module_is_ignored(site: Site) -> None:
    """``--settings`` names the deployer's module; ``DJANGO_SETTINGS_MODULE``
    names a whole settings module, which the command line never reads."""
    (site.root / "whole.py").write_text(
        "raise RuntimeError('DJANGO_SETTINGS_MODULE was read')\n", encoding="utf-8"
    )
    site.deployer(below="from django.conf import settings\nsettings.DEBUG\n")
    env = {**site.env(), "DJANGO_SETTINGS_MODULE": "whole"}
    ran = site.neolith("migrate", DESK, "--settings", "deployer", env=env)
    assert ran.returncode == 1
    assert "neolith: settings: deployer reads Django settings at import" in ran.stderr
    assert "was read" not in ran.stderr
    assert "DJANGO_SETTINGS_MODULE" not in ran.stderr


# The phases, in order.


@pytest.mark.conformance_case("lifecycle_a_refusing_phase_stops_the_host")
@pytest.mark.spec("APP-1", "APP-38")
@pytest.mark.parametrize(
    ("apps", "refusal", "later"),
    [
        (
            ["tests.run_apps.refused", DESK],
            "app tests.run_apps.refused.apps.RefusedConfig: resources: 'database' "
            "is listed twice; a kind is listed once",
            "neolith.E",
        ),
        (
            [DESK, "tests.run_apps.needs"],
            "(neolith.E004) app contenttypes: has models and no declaration, and "
            "this host has no default database; it is a battery of needs",
            "neolith.E018",
        ),
        (
            [DESK],
            "(neolith.E018) database desk: no database at its NAME; the database "
            "is in memory, or nothing has created it yet (the migrate step creates "
            "the aliases it migrates)",
            "neolith: serving",
        ),
    ],
    ids=["declare", "set-up", "boot"],
)
def test_a_phase_that_refuses_stops_the_host_before_the_next(
    site: Site, apps: list[str], refusal: str, later: str
) -> None:
    site.deployer()
    ran = site.neolith("run", *apps, "--settings", "deployer")
    assert ran.returncode == 1, ran.stderr
    printed = ran.stdout + ran.stderr
    assert f"neolith: {refusal.format(desk=site.database('desk'))}" in printed
    assert later not in printed
    # Each refusal is printed once, as the command line prints it.
    assert [line for line in ran.stderr.splitlines() if line], ran.stderr
    assert all(line.startswith("neolith: ") for line in ran.stderr.splitlines())
    assert "neolith: serving" not in printed


@pytest.mark.data_path
@pytest.mark.conformance_case("lifecycle_the_host_never_changes_a_schema")
@pytest.mark.spec("APP-33", "APP-46")
def test_a_host_never_changes_a_schema_itself(site: Site) -> None:
    """Neither a missing file, or a server's empty database, nor a database
    whose app is not migrated is created or changed by starting the host."""
    site.deployer()
    ran = site.neolith("run", DESK, "--settings", "deployer")
    assert ran.returncode == 1
    assert not site.touched("desk")
    databases.execute(site.database("desk"), "CREATE TABLE other (id INTEGER)")
    before = databases.content(site.database("desk"))
    ran = site.neolith("run", DESK, "--settings", "deployer")
    assert ran.returncode == 1
    assert (
        "neolith: (neolith.E009) app desk: database desk has 1 unapplied "
        "migrations, the first is 0001_initial; run the migrate step" in ran.stderr
    )
    assert databases.content(site.database("desk")) == before


@pytest.mark.conformance_case("lifecycle_an_address_in_use_stops_the_host")
@pytest.mark.spec("APP-1")
def test_an_address_in_use_stops_the_host(site: Site) -> None:
    site.deployer()
    assert site.migrate().returncode == 0
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        ran = site.neolith(
            "run", DESK, "--settings", "deployer", "--bind", f"127.0.0.1:{port}"
        )
    assert ran.returncode == 1
    assert f"neolith: --bind 127.0.0.1:{port}: cannot listen: " in ran.stderr
    assert "neolith: serving" not in ran.stdout


# One app, alone (spec 06, item 5).


@pytest.mark.data_path
@pytest.mark.conformance_case("lifecycle_one_app_boots_alone")
@pytest.mark.spec("APP-23", "APP-38", "APP-43")
@pytest.mark.parametrize("bind", ["127.0.0.1:0", "[::1]:0"], ids=["ipv4", "ipv6"])
def test_one_app_boots_alone_and_stops(
    site: Site, served: Callable[..., Served], bind: str
) -> None:
    if bind.startswith("["):
        loopback.require_ipv6()
    site.deployer()
    migrated = site.migrate()
    assert migrated.returncode == 0, migrated.stderr
    assert databases.tables(site.database("desk")) == ["desk_note", "django_migrations"]
    databases.execute(
        site.database("desk"), "INSERT INTO desk_note (text) VALUES ('one'), ('two')"
    )
    host = served(bind=bind)
    port = host.serving()
    line = host.seen[-1][1]
    assert line.endswith(
        "with Django's development server, which is not for production"
    )
    assert f"neolith: serving {DESK} at http://{bind.rsplit(':', 1)[0]}:{port}/" in line
    with connect(port, "::1" if bind.startswith("[") else "127.0.0.1") as client:
        send(client, "/count/")
        assert response(client)[:2] == (200, b"2")
    host.stop()
    status, seen = host.ended()
    assert status == 0, seen
    assert lines(seen, "out")[-1].startswith("neolith: stopped; ")


# Drain.


@pytest.mark.conformance_case("lifecycle_drain_lets_requests_in_flight_finish")
@pytest.mark.spec("APP-39", "APP-40", "APP-41", "APP-43")
@pytest.mark.parametrize(
    "number", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"]
)
def test_a_request_in_flight_finishes_and_nothing_new_is_served(
    site: Site, served: Callable[..., Served], number: int
) -> None:
    site.deployer({"DATABASES": site.databases("desk"), "REQUEST_DEADLINE": LONG})
    assert site.migrate().returncode == 0
    held, later = site.hold("a"), site.hold("z")
    host = served()
    port = host.serving()
    idle = connect(port)
    send(idle, "/ping/")
    assert response(idle) == (200, b"pong", None)
    busy, other = connect(port), connect(port)
    send(busy, "/hold/a/")
    held.wait_started()
    send(other, "/hold/z/")
    later.wait_started()
    host.stop(number)
    host.wait_for("neolith: draining: ")
    # No new connection, and the idle one is closed, so a request sent on
    # it is not served.
    with loopback.refusing(port), pytest.raises(ConnectionRefusedError):
        connect(port)
    assert closed_by_server(idle)
    with contextlib.suppress(OSError):
        send(idle, "/ping/")
    assert closed_by_server(idle)
    # A request in flight makes its contract call and finishes, and its
    # connection closes after the response, while the host still waits for
    # the other.
    held.let_go()
    assert response(busy)[:2] == (200, b"a 0")
    assert closed_by_server(busy)
    assert host.process.poll() is None
    later.let_go()
    assert response(other)[:2] == (200, b"z 0")
    status, seen = host.ended()
    assert status == 0, seen
    assert "neolith: stopped; every request in flight finished" in lines(seen, "out")


@pytest.mark.spec("APP-39", "APP-43")
@pytest.mark.parametrize("attempt", range(3))
def test_a_signal_sent_as_soon_as_the_host_says_it_serves_drains(
    site: Site, served: Callable[..., Served], attempt: int
) -> None:
    site.deployer()
    assert site.migrate().returncode == 0
    host = served()
    host.serving()
    host.stop()
    host.wait_for("neolith: draining: ")
    status, seen = host.ended()
    assert status == 0, seen


@pytest.mark.spec("APP-41", "APP-43")
def test_a_reader_that_has_gone_changes_nothing_about_drain(site: Site) -> None:
    """A supervisor that stops reading the host's output, so that a line
    the host prints meets a closed pipe."""
    site.deployer({"DATABASES": site.databases("desk"), "REQUEST_DEADLINE": LONG})
    assert site.migrate().returncode == 0
    held = site.hold("p")
    process = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-W",
            "error",
            "-m",
            "neolith",
            "run",
            DESK,
            "--settings",
            "deployer",
            "--bind",
            "127.0.0.1:0",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=site.root,
        env=site.env(),
    )
    try:
        assert process.stdout is not None
        assert process.stderr is not None
        line = process.stdout.readline()
        port = int(line.split(" at http://", 1)[1].split("/", 1)[0].rsplit(":", 1)[1])
        process.stdout.close()
        client = connect(port)
        send(client, "/hold/p/")
        held.wait_started()
        process.send_signal(signal.SIGTERM)
        held.let_go()
        assert response(client)[:2] == (200, b"p 0")
        assert process.wait(timeout=_WAIT) == 0
        errors = process.stderr.read()
        assert "Traceback" not in errors, errors
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=_WAIT)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()


@pytest.mark.spec("APP-41", "APP-43")
def test_a_streamed_response_in_flight_finishes(
    site: Site, served: Callable[..., Served]
) -> None:
    site.deployer({"DATABASES": site.databases("desk"), "REQUEST_DEADLINE": LONG})
    assert site.migrate().returncode == 0
    held = site.hold("s")
    host = served()
    port = host.serving()
    client = connect(port)
    send(client, "/stream/s/")
    held.wait_started()
    host.stop()
    host.wait_for("neolith: draining: ")
    held.let_go()
    assert response(client) == (200, b"s 0", "close")
    status, seen = host.ended()
    assert status == 0, seen


@pytest.mark.spec("APP-41", "APP-43", "APP-44")
def test_a_request_that_outlasts_the_bound_is_cut_and_named(
    site: Site, served: Callable[..., Served]
) -> None:
    site.deployer({"DATABASES": site.databases("desk"), "REQUEST_DEADLINE": 0.5})
    assert site.migrate().returncode == 0
    held = site.hold("slow")
    host = served()
    port = host.serving()
    client = connect(port)
    send(client, "/hold/slow/")
    held.wait_started()
    host.stop()
    status, seen = host.ended()
    assert status == 1, seen
    assert (
        "neolith: drain: a request was still in flight after 0.5 seconds: GET "
        "/hold/slow/ HTTP/1.1" in lines(seen, "err")
    )
    assert closed_by_server(client)


@pytest.mark.spec("APP-43", "APP-44")
@pytest.mark.parametrize("attempt", range(3))
def test_a_cut_request_that_writes_without_end_still_exits_1(
    site: Site, attempt: int
) -> None:
    """A cut request still runs on its own thread while the host stops; one
    that holds a standard stream's lock then must not turn the exit into an
    abort."""
    site.deployer({"DATABASES": site.databases("desk"), "REQUEST_DEADLINE": 0.2})
    assert site.migrate().returncode == 0
    held = site.hold(f"flood{attempt}")
    process = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-W",
            "error",
            "-m",
            "neolith",
            "run",
            DESK,
            "--settings",
            "deployer",
            "--bind",
            "127.0.0.1:0",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        cwd=site.root,
        env=site.env(),
    )
    try:
        assert process.stdout is not None
        line = process.stdout.readline()
        port = int(line.split(" at http://", 1)[1].split("/", 1)[0].rsplit(":", 1)[1])
        client = connect(port)
        send(client, f"/flood/flood{attempt}/")
        held.wait_started()
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=_WAIT) == 1
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=_WAIT)
        if process.stdout is not None:
            process.stdout.close()


@pytest.mark.conformance_case("lifecycle_a_second_signal_stops_at_once")
@pytest.mark.spec("APP-44", "APP-45")
def test_a_second_signal_stops_at_once(
    site: Site, served: Callable[..., Served]
) -> None:
    site.deployer({"DATABASES": site.databases("desk"), "REQUEST_DEADLINE": LONG})
    assert site.migrate().returncode == 0
    held = site.hold("b")
    host = served()
    port = host.serving()
    client = connect(port)
    send(client, "/hold/b/")
    held.wait_started()
    host.stop()
    host.wait_for("neolith: draining: ")
    host.stop(signal.SIGINT)
    status, seen = host.ended()
    assert status == 1, seen
    assert (
        "neolith: drain: stopped at once with a request in flight: GET /hold/b/ "
        "HTTP/1.1" in lines(seen, "err")
    )


@pytest.mark.spec("APP-39", "APP-43")
def test_a_signal_delivered_to_a_request_s_thread_starts_drain(
    site: Site, served: Callable[..., Served]
) -> None:
    """The kernel may deliver a signal meant for the process to any thread;
    here it reaches the thread serving the request, which finishes."""
    site.deployer({"DATABASES": site.databases("desk"), "REQUEST_DEADLINE": LONG})
    assert site.migrate().returncode == 0
    host = served()
    port = host.serving()
    client = connect(port)
    send(client, "/signal/")
    assert response(client)[:2] == (200, b"sent")
    host.wait_for("neolith: draining: ")
    status, seen = host.ended()
    assert status == 0, seen


@pytest.mark.spec("APP-44", "APP-45")
def test_a_second_signal_delivered_to_a_request_s_thread_stops_at_once(
    site: Site, served: Callable[..., Served]
) -> None:
    site.deployer({"DATABASES": site.databases("desk"), "REQUEST_DEADLINE": LONG})
    assert site.migrate().returncode == 0
    stuck, signalling = site.hold("stuck"), site.hold("sig")
    host = served()
    port = host.serving()
    first, second = connect(port), connect(port)
    send(first, "/hold/stuck/")
    stuck.wait_started()
    send(second, "/signal/sig/")
    signalling.wait_started()
    host.stop()
    host.wait_for("neolith: draining: ")
    signalling.let_go()
    status, seen = host.ended()
    assert status == 1, seen
    assert (
        "neolith: drain: stopped at once with a request in flight: GET /hold/stuck/ "
        "HTTP/1.1" in lines(seen, "err")
    )


@pytest.mark.spec("APP-43")
def test_a_request_that_a_signal_receiver_ended_is_not_counted_as_in_flight(
    site: Site, served: Callable[..., Served]
) -> None:
    """Django sends ``request_started`` with ``send``, so a receiver that
    raises ends the request before ``request_finished`` (ADR 0022 fact 13);
    the count does not rest on that pair."""
    site.deployer({"DATABASES": site.databases("desk"), "REQUEST_DEADLINE": LONG})
    assert site.migrate().returncode == 0
    host = served()
    port = host.serving()
    client = connect(port)
    send(client, "/boom/")
    assert response(client)[0] == 500
    host.stop()
    status, seen = host.ended()
    assert status == 0, seen


@pytest.mark.spec("APP-42")
@pytest.mark.parametrize(
    ("deadline", "bound"),
    [(None, _checks.DEFAULT_REQUEST_DEADLINE), (0.001, 0.001), (45, 45.0)],
)
def test_drain_is_bounded_by_the_request_deadline_or_30_seconds(
    deadline: float | None, bound: float
) -> None:
    assert _server.drain_bound(deadline) == bound
    assert _checks.DEFAULT_REQUEST_DEADLINE == 30


class _Handler:
    """What the connections table reads of a request handler."""

    def __init__(self) -> None:
        self.connection, self.peer = socket.socketpair()
        _OPENED.extend((self.connection, self.peer))
        self.peer.settimeout(_WAIT)

    def shut(self) -> bool:
        """Whether the host shut the connection down."""
        return self.peer.recv(1) == b""

    def open(self) -> bool:
        """Whether the connection is still open for the host to answer."""
        self.peer.setblocking(False)
        try:
            self.peer.recv(1)
        except BlockingIOError:
            return True
        finally:
            self.peer.settimeout(_WAIT)
        return False


LINE = b"GET /a/ HTTP/1.1\r\n"


@pytest.mark.spec("APP-40", "APP-41")
def test_one_lock_decides_whether_a_request_began_before_drain() -> None:
    table = _server.Connections()
    early, late, idle = _Handler(), _Handler(), _Handler()
    for handler in (early, late, idle):
        assert table.opened(handler)
    # A request whose line was read before Drain is served, and its
    # connection is left open until its response ends.
    assert table.begin(early, LINE)
    assert table.drain() == 1
    assert early.open()
    assert late.shut()
    assert idle.shut()
    # A line read after Drain began is not served, nor is a connection
    # accepted after it.
    assert not table.begin(late, LINE)
    newer = _Handler()
    assert not table.opened(newer)
    # The request in flight ends, and its connection closes.
    assert table.in_flight() == ["GET /a/ HTTP/1.1"]
    assert table.ended(early) is True
    assert table.in_flight() == []
    for handler in (early, late, idle):
        table.closed(handler)


@pytest.mark.spec("APP-41")
def test_a_request_that_ends_before_drain_leaves_its_connection_open() -> None:
    table = _server.Connections()
    handler = _Handler()
    assert table.opened(handler)
    assert table.begin(handler, LINE)
    assert table.ended(handler) is False
    assert handler.open()
    assert table.drain() == 0
    assert handler.shut()


def test_the_open_count_holds_every_open_connection_until_it_closes() -> None:
    # A connection counts from when it opens, before its request line is
    # read, while a request is in flight and between requests, until it
    # closes; one refused during Drain never counts.
    table = _server.Connections()
    first, second = _Handler(), _Handler()
    assert table.open_count() == 0
    assert table.opened(first)
    assert table.in_flight() == []
    assert table.open_count() == 1
    assert table.opened(second)
    assert table.begin(second, LINE)
    assert table.open_count() == 2
    assert table.ended(second) is False
    assert table.open_count() == 2
    table.closed(second)
    assert table.open_count() == 1
    table.closed(second)
    assert table.open_count() == 1
    assert table.drain() == 0
    assert not table.opened(_Handler())
    assert table.open_count() == 1
    table.closed(first)
    assert table.open_count() == 0


def _answer(environ: dict[str, Any], start: Callable[..., object]) -> list[bytes]:
    start("200 OK", [("Content-Type", "text/plain"), ("Content-Length", "2")])
    return [b"ok"]


def test_a_connection_is_served_without_nagle_s_delay() -> None:
    # The status line, the header fields and the body are written apart, so
    # with Nagle's algorithm on, each response after a connection's first
    # would wait for the client's delayed acknowledgement.
    server = _server.listen("127.0.0.1", 0, ipv6=False)
    server.set_app(_answer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = http.client.HTTPConnection("127.0.0.1", server.server_address[1])
        for _ in range(2):
            client.request("GET", "/")
            assert client.getresponse().read() == b"ok"
        (handler,) = server.connections._open
        nodelay = handler.connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)
        assert nodelay != 0
        client.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


@contextlib.contextmanager
def _host_serving(app: Callable[..., Any]) -> Iterator[_server._Server]:
    """The host's server, serving ``app`` on a free port."""
    server = _server.listen("127.0.0.1", 0, ipv6=False)
    server.set_app(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


def _replying(
    status: str, headers: list[tuple[str, str]], body: list[bytes]
) -> Callable[..., Any]:
    """An app that answers every request alike, and reads no request body."""

    def app(environ: dict[str, Any], start: Callable[..., object]) -> list[bytes]:
        # A list of its own: wsgiref adds the server's fields to it.
        start(status, list(headers))
        return body

    return app


class _Kept(io.BytesIO):
    """Bytes read back as one connection: a response that ends leaves the
    rest for the next one, as a client that pipelines reads them.
    """

    def close(self) -> None:
        pass

    def makefile(self, mode: str) -> "_Kept":
        return self


def _conversation(port: int, *requests: bytes) -> bytes:
    """Every byte the server sends on one connection, the requests sent at
    once, until it closes the connection.
    """
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(b"".join(requests))
        received = b""
        while chunk := sock.recv(65536):
            received += chunk
    return received


def _replies(received: bytes) -> list[tuple[int, bytes, str | None]]:
    """The status, body and ``Connection`` header of each response."""
    stream = _Kept(received)
    replies = []
    while stream.tell() < len(received):
        reply = http.client.HTTPResponse(stream)  # type: ignore[arg-type]
        reply.begin()
        replies.append((reply.status, reply.read(), reply.getheader("Connection")))
    return replies


_GET = b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
_LAST = b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
_OK = [("Content-Type", "text/plain"), ("Content-Length", "2")]


def _post(length: int | str, body: bytes) -> bytes:
    head = f"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: {length}\r\n\r\n"
    # Latin-1, as HTTP reads a field value's bytes (RFC 9110, section 5.5).
    return head.encode("latin-1") + body


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        ("204 No Content", []),
        ("204 No Content", [("Content-Length", "5")]),
        ("304 Not Modified", []),
    ],
)
def test_a_response_with_no_body_keeps_its_connection(
    status: str, headers: list[tuple[str, str]]
) -> None:
    # Such a response ends with its header section (RFC 9112, section 6.3),
    # so it needs no Content-Length to be framed; any bytes the app gives
    # for it are not sent, or the caller would read them as the next
    # response.
    with _host_serving(_replying(status, headers, [b"stray"])) as server:
        received = _conversation(server.server_address[1], _GET, _LAST)
    code = int(status[:3])
    assert _replies(received) == [(code, b"", None), (code, b"", "close")]
    # Nor is a length stated for it (RFC 9110, section 8.6).
    assert b"Content-Length" not in received


def test_a_response_to_head_sends_no_body() -> None:
    def app(
        environ: dict[str, Any], start: Callable[..., Callable[[bytes], object]]
    ) -> list[bytes]:
        write = start("200 OK", [("Content-Length", "5")])
        write(b"stray")
        return []

    head = b"HEAD / HTTP/1.1\r\nHost: 127.0.0.1\r\n"
    with _host_serving(app) as server:
        received = _conversation(
            server.server_address[1],
            head + b"\r\n",
            head + b"Connection: close\r\n\r\n",
        )
    assert received.count(b"HTTP/1.1 200 OK\r\n") == 2
    assert b"stray" not in received


@pytest.mark.parametrize("body", [[b""], [b"", b""], [b"stray"]])
def test_an_informational_status_as_the_answer_closes_its_connection(
    body: list[bytes],
) -> None:
    # A 1xx is never a final response (RFC 9110, section 15.2), so after an
    # app answers with one the request has no answer, and the connection
    # cannot carry another, framed or not.
    with _host_serving(_replying("103 Early Hints", [], body)) as server:
        received = _conversation(server.server_address[1], _GET, _GET)
    assert received.count(b"HTTP/1.1 ") == 1
    assert b"\r\nConnection: close\r\n" in received
    assert b"Content-Length" not in received
    assert received.endswith(b"\r\n\r\n")


@pytest.mark.parametrize(
    "request_",
    [
        _LAST,
        b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: keep-alive, Close\r\n\r\n",
        b"GET / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n",
    ],
    ids=["asked", "asked in a list", "HTTP/1.0"],
)
def test_a_connection_the_server_closes_is_said_to_close(request_: bytes) -> None:
    with _host_serving(_replying("200 OK", _OK, [b"ok"])) as server:
        received = _conversation(server.server_address[1], request_, _GET)
    assert _replies(received) == [(200, b"ok", "close")]


@pytest.mark.parametrize(
    "headers",
    [
        [],
        *([("Content-Length", text)] for text in ("x", "+2", "2_", "0" * 19 + "2")),
        [("Content-Length", "2"), ("Content-Length", "2")],
    ],
    ids=["none", "x", "+2", "2_", "20 digits", "repeated"],
)
def test_a_response_without_a_length_closes_its_connection(
    headers: list[tuple[str, str]],
) -> None:
    with _host_serving(_replying("200 OK", headers, [b"o", b"k"])) as server:
        received = _conversation(server.server_address[1], _GET, _GET)
    assert received.count(b"HTTP/1.1 ") == 1
    assert b"\r\nConnection: close\r\n" in received


@pytest.mark.parametrize("length", ["1", "10"])
def test_a_body_that_is_not_its_stated_length_closes_its_connection(
    length: str,
) -> None:
    # The caller would read the rest of it as the next response, or the
    # next response as the rest of it.
    stated = _replying("200 OK", [("Content-Length", length)], [b"o", b"k"])
    with _host_serving(stated) as server:
        received = _conversation(server.server_address[1], _GET, _GET)
    assert received.count(b"HTTP/1.1 ") == 1


def test_a_response_that_fails_after_its_head_closes_its_connection() -> None:
    # Its body is cut short of its Content-Length, so another response on
    # the connection would be read as the rest of it.
    def app(environ: dict[str, Any], start: Callable[..., object]) -> Iterator[bytes]:
        start("200 OK", [("Content-Length", "4")])
        yield b"ok"
        raise RuntimeError("the app fails partway")

    with _host_serving(app) as server:
        received = _conversation(server.server_address[1], _GET, _GET)
    assert received.count(b"HTTP/1.1 ") == 1
    assert received.endswith(b"\r\n\r\nok")


@pytest.mark.parametrize(
    ("stated", "body"),
    [
        ("1", b"x"),
        (str(256 * 1024), b"x" * (256 * 1024)),
        # OWS around a field value is not part of it (RFC 9110, section 5.5).
        ("5 ", b"hello"),
        ("5\t", b"hello"),
    ],
    ids=["1", "256 KiB", "5 SP", "5 HTAB"],
)
def test_a_body_the_app_left_unread_is_discarded_and_the_connection_kept(
    stated: str, body: bytes
) -> None:
    refusing = _replying("401 Unauthorized", _OK, [b"no"])
    with _host_serving(refusing) as server:
        received = _conversation(
            server.server_address[1], _post(stated, body), _GET, _LAST
        )
    assert _replies(received) == [
        (401, b"no", None),
        (401, b"no", None),
        (401, b"no", "close"),
    ]


def _read_whole(body: IO[bytes]) -> int:
    return len(body.read())


def _read_by_line(body: IO[bytes]) -> int:
    return sum(len(line) for line in iter(body.readline, b""))


@pytest.mark.parametrize(
    "reading", [_read_whole, _read_by_line], ids=["read", "readline"]
)
def test_a_body_the_app_read_leaves_its_connection_open(
    reading: Callable[[IO[bytes]], int],
) -> None:
    # What the app read of the body is not waited for again: the next
    # request on the connection is served.
    def app(environ: dict[str, Any], start: Callable[..., object]) -> list[bytes]:
        read = str(reading(environ["wsgi.input"])).encode("ascii")
        start("200 OK", [("Content-Length", str(len(read)))])
        return [read]

    with _host_serving(app) as server:
        received = _conversation(
            server.server_address[1], _post(6, b"a\nb\nc\n"), _GET, _LAST
        )
    assert _replies(received) == [
        (200, b"6", None),
        (200, b"0", None),
        (200, b"0", "close"),
    ]


def test_past_the_bound_an_unread_body_is_left_and_the_connection_closed() -> None:
    # The rest is not waited for: the response says the connection closes,
    # and it closes while most of the body is still unsent.
    refusing = _replying("401 Unauthorized", _OK, [b"no"])
    with _host_serving(refusing) as server:
        client = connect(server.server_address[1])
        client.settimeout(10)
        client.sendall(_post(256 * 1024 + 1, b"x" * 10))
        assert response(client) == (401, b"no", "close")
        assert closed_by_server(client)


@pytest.mark.parametrize(
    "request_",
    [
        b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n\r\n"
        b"5\r\nhello\r\n0\r\n\r\n",
        *(
            _post(text, b"hello" + _GET)
            for text in ("-1", "+5", "0x5", "1_0", "5x", "\xb2", "0" * 19 + "5")
        ),
    ],
    # The superscript two is a digit to str.isdigit(), but not to int().
    ids=["chunked", "-1", "+5", "0x5", "1_0", "5x", "superscript 2", "20 digits"],
)
def test_a_body_of_unknown_length_closes_its_connection(request_: bytes) -> None:
    # Django's server reads no body under a Transfer-Encoding, and reads a
    # Content-Length with int(), so that -1 reads nothing and 0x5 fails to
    # 0: what is left would be read as the next request.
    refusing = _replying("401 Unauthorized", _OK, [b"no"])
    with _host_serving(refusing) as server:
        received = _conversation(server.server_address[1], request_, _GET)
    assert _replies(received) == [(401, b"no", "close")]


class _Body:
    """A request body of which ``sent`` bytes ever arrive."""

    def __init__(self, sent: int) -> None:
        self.left = sent
        self.reads: list[tuple[int, int]] = []

    def read(self, size: int, /) -> bytes:
        # A read that found the end is the last: the client sends no more.
        assert not self.reads or self.reads[-1][1] > 0, "read after the end"
        piece = min(size, self.left)
        self.reads.append((size, piece))
        self.left -= piece
        return b"x" * piece


@given(unread=st.integers(0, 768 * 1024), short=st.integers(0, 128 * 1024))
def test_an_unread_body_is_discarded_in_pieces_up_to_the_bound(
    unread: int, short: int
) -> None:
    sent = max(unread - short, 0)
    body = _Body(sent)
    kept = _server._discard(body, unread)
    # Each read asks for 64 KiB, or for what is left unread when that is less.
    left = unread
    for asked, got in body.reads:
        assert asked == min(left, 64 * 1024)
        left -= got
    assert sent - body.left <= min(unread, 256 * 1024)
    # The connection is kept only when the whole body was read; a longer
    # one is not read at all.
    assert kept is (unread <= 256 * 1024 and sent == unread)
    if unread > 256 * 1024:
        assert body.reads == []


@pytest.mark.spec("APP-41")
def test_a_response_that_ends_during_drain_says_its_connection_closes() -> None:
    started, go = threading.Event(), threading.Event()

    def held(environ: dict[str, Any], start: Callable[..., object]) -> list[bytes]:
        started.set()
        go.wait(_WAIT)
        return _answer(environ, start)

    with _host_serving(held) as server:
        client = connect(server.server_address[1])
        send(client, "/")
        assert started.wait(_WAIT)
        assert server.connections.drain() == 1
        go.set()
        assert response(client) == (200, b"ok", "close")
        assert closed_by_server(client)


class _Recorder:
    """A server that answers every request and keeps the environ it handed
    its app.
    """

    def __init__(self, server: ThreadedWSGIServer) -> None:
        self.server = server
        self.seen: queue.Queue[dict[str, Any]] = queue.Queue()
        server.set_app(self._app)
        self.thread = threading.Thread(target=server.serve_forever, daemon=True)
        self.thread.start()

    def _app(
        self, environ: dict[str, Any], start: Callable[..., object]
    ) -> list[bytes]:
        self.seen.put(environ)
        return _answer(environ, start)

    def environ(self, *fields: str) -> dict[str, str]:
        """The CGI variables the app is handed for a GET with the field
        lines, each sent as written in Latin-1.
        """
        head = "".join(f"{field}\r\n" for field in ("GET / HTTP/1.1", *fields))
        port = self.server.server_address[1]
        with socket.create_connection(("127.0.0.1", port), timeout=_WAIT) as sock:
            sock.sendall(f"{head}\r\n".encode("latin-1"))
            assert response(sock)[0] == 200
        environ = self.seen.get(timeout=_WAIT)
        return {
            key: value
            for key, value in environ.items()
            if not key.startswith("wsgi.") and key != "SERVER_PORT"
        }

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(10)


@pytest.fixture(scope="module")
def recorders() -> Iterator[tuple[_Recorder, _Recorder]]:
    """The host's server, and Django's development server it is built on."""
    host = _Recorder(_server.listen("127.0.0.1", 0, ipv6=False))
    django = _Recorder(ThreadedWSGIServer(("127.0.0.1", 0), WSGIRequestHandler))
    try:
        yield host, django
    finally:
        host.close()
        django.close()


# Each character str.strip() removes that HTTP does not count as whitespace.
_NOT_OWS = [c for c in map(chr, range(256)) if c.isspace() and c not in " \t\r\n"]


@pytest.mark.spec("HTTP-21")
@pytest.mark.parametrize("other", ["\xa0", "\x85", "\x1f"])
def test_the_host_trims_a_field_value_of_sp_and_htab_only(
    recorders: tuple[_Recorder, _Recorder], other: str
) -> None:
    # Python's server strips every Unicode whitespace character from each
    # end of a value, so a value that ends in one read as if it held none.
    host, _ = recorders
    environ = host.environ(
        f"Neolith-Timeout: \t1000{other} \t",
        f'Idempotency-Key: {other}"k"',
    )
    assert environ["HTTP_NEOLITH_TIMEOUT"] == f"1000{other}"
    assert environ["HTTP_IDEMPOTENCY_KEY"] == f'{other}"k"'


@pytest.mark.spec("HTTP-21")
@given(
    value=st.text(
        st.sampled_from([" ", "\t", *_NOT_OWS])
        | st.characters(codec="latin-1", exclude_characters="\r\n"),
        max_size=12,
    )
)
@settings(max_examples=60, deadline=None)
def test_every_field_value_reaches_the_app_with_only_ows_trimmed(
    recorders: tuple[_Recorder, _Recorder], value: str
) -> None:
    host, _ = recorders
    assert host.environ(f"X-Probe: {value}")["HTTP_X_PROBE"] == value.strip(" \t")


@pytest.mark.parametrize(
    ("lines", "read"),
    [
        # A field folded onto lines that hold only whitespace: RFC 9112,
        # section 5.2, reads a fold as SP, and Python's parser keeps it.
        (["X-Probe: a", " ", "\t"], "a"),
        (["X-Probe: a", " b"], "a\r\n b"),
        (["X-Probe: a\xa0 ", "x-probe: \tb\x85"], "a\xa0,b\x85"),
    ],
)
def test_the_host_trims_a_folded_or_repeated_field_s_ends(
    recorders: tuple[_Recorder, _Recorder], lines: list[str], read: str
) -> None:
    host, _ = recorders
    assert host.environ(*lines)["HTTP_X_PROBE"] == read


@given(
    fields=st.lists(
        st.tuples(
            st.sampled_from(
                [
                    "X-Probe",
                    "x-probe",
                    "Http-X-Probe",
                    "X_Probe",
                    "Path-Info",
                    "Request-Method",
                    "Content-Type",
                ]
            ),
            st.text(
                st.characters(codec="latin-1", exclude_characters="\r\n").filter(
                    lambda c: not c.isspace()
                )
                | st.sampled_from(" \t"),
                max_size=8,
            ),
        ),
        max_size=5,
    )
)
@settings(max_examples=60, deadline=None)
def test_the_host_sets_each_cgi_variable_as_django_s_server_does(
    recorders: tuple[_Recorder, _Recorder], fields: list[tuple[str, str]]
) -> None:
    # Where the two trims agree, which variable each field sets, a repeated
    # one joined, an underscore one dropped, is Django's server's own.
    if sum(name == "Content-Type" for name, _ in fields) > 1:
        fields = [field for field in fields if field[0] != "Content-Type"]
    lines = [f"{name}: {value}" for name, value in fields]
    host, django = recorders
    assert host.environ(*lines) == django.environ(*lines)


@pytest.mark.spec("APP-44")
def test_cutting_names_each_request_and_shuts_its_connection() -> None:
    table = _server.Connections()
    handler = _Handler()
    assert table.opened(handler)
    assert table.begin(handler, b"GET /\xff\x00" + b"x" * 300 + b" HTTP/1.1\r\n")
    assert table.drain() == 1
    (cut,) = table.cut()
    assert cut.startswith("GET /\xff?xxx")
    assert len(cut) <= 203
    assert cut.endswith("...")
    assert handler.shut()


def test_python_m_neolith_is_the_command_line(site: Site) -> None:
    ran = site.neolith("--help")
    assert ran.returncode == 0
    assert ran.stdout.startswith("usage: neolith ")


# Prints, once the command line has exited, whether Django was set up.
_VERSION = """
from django.apps import apps
from django.conf import settings
from neolith._cli import main
try:
    main(["--version"])
finally:
    print(settings.configured, apps.apps_ready)
"""


def test_the_version_is_printed_without_a_command_or_a_host(site: Site) -> None:
    """The site holds no deployer's module, and ``DJANGO_SETTINGS_MODULE``
    names a module that does not exist, so a read of either would fail."""
    env = {**site.env(), "DJANGO_SETTINGS_MODULE": "absent"}
    ran = site.neolith("--version", env=env)
    assert ran.returncode == 0, ran.stderr
    assert (ran.stdout, ran.stderr) == (f"neolith {__version__}\n", "")

    script = site.root / "print_version.py"
    script.write_text(_VERSION, encoding="utf-8")
    ran = subprocess.run(  # noqa: S603
        [sys.executable, "-W", "error", str(script)],
        capture_output=True,
        text=True,
        check=False,
        cwd=site.root,
        timeout=_WAIT,
        env=env,
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == f"neolith {__version__}\nFalse False\n"


# The migrate step.


@pytest.mark.data_path
@pytest.mark.spec("APP-48")
@pytest.mark.parametrize(
    ("apps", "neolith", "below", "refusal"),
    [
        (
            ["tests.boot_apps.fresh", "tests.boot_apps.leaning"],
            {},
            "",
            "app leaning: migration 0001_initial depends on fresh",
        ),
        (
            [DESK, "tests.run_apps.leaner"],
            {},
            "",
            "app leaner: migration 0001_initial depends on desk",
        ),
        (
            [DESK],
            {"UNDECLARED_APPS": ["tests.run_apps.borrower"]},
            "",
            "app borrower: migration 0001_initial depends on desk",
        ),
        (
            [DESK, "tests.run_apps.brings"],
            {},
            "",
            "app borrower: migration 0001_initial depends on desk",
        ),
        (
            [DESK],
            {},
            'MIGRATION_MODULES = {"neolith": '
            '"tests.run_apps.neolith_extra.migrations"}\n',
            "app neolith: migration 0001_initial depends on desk",
        ),
    ],
    ids=["hosted", "declared without a database", "undeclared", "battery", "neolith"],
)
def test_an_edge_into_a_hosted_app_is_refused_from_every_kind_of_app(
    site: Site,
    apps: list[str],
    neolith: dict[str, Any],
    below: str,
    refusal: str,
) -> None:
    """No migration depends on one whose records live in another database,
    whatever kind of installed app holds it."""
    hosted = [
        label
        for label in ("desk", "fresh", "leaning")
        if any(app.endswith(f".{label}") for app in apps)
    ]
    site.deployer({"DATABASES": site.databases(*hosted), **neolith}, below=below)
    ran = site.migrate(*apps)
    assert ran.returncode == 1, ran.stderr
    assert f"neolith: (neolith.E013) {refusal}" in ran.stderr.splitlines(), ran.stderr
    assert site.touched(*hosted) == []


@pytest.mark.data_path
@pytest.mark.spec("APP-23")
def test_the_migrate_step_migrates_each_app_on_its_own_database(site: Site) -> None:
    site.deployer({"DATABASES": site.databases("desk", "fresh")})
    ran = site.migrate(DESK, "tests.boot_apps.fresh")
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.index("Migrating app desk on database desk") < ran.stdout.index(
        "Migrating app fresh on database fresh"
    )
    applied = "SELECT app, name FROM django_migrations"
    rows = {
        label: sorted(databases.rows(site.database(label), applied))
        for label in ("desk", "fresh")
    }
    assert rows == {
        "desk": [("desk", "0001_initial")],
        "fresh": [("fresh", "0001_initial"), ("fresh", "0002_more")],
    }
    again = site.migrate(DESK, "tests.boot_apps.fresh")
    assert again.returncode == 0, again.stderr
    assert "No migrations to apply." in again.stdout


@pytest.mark.data_path
@pytest.mark.spec("APP-47", "APP-48")
@pytest.mark.parametrize(
    ("apps", "refusals"),
    [
        (
            ["tests.boot_apps.bare", "tests.boot_apps.fresh"],
            ["(neolith.E008) app bare: has a database and no migrations"],
        ),
        (
            ["tests.boot_apps.empty", "tests.boot_apps.fresh"],
            ["(neolith.E008) app empty: has a database and no migrations"],
        ),
        (
            ["tests.boot_apps.fresh", "tests.boot_apps.leaning"],
            ["(neolith.E013) app leaning: migration 0001_initial depends on fresh"],
        ),
        (
            ["tests.boot_apps.fresh", "tests.boot_apps.forked"],
            ["(neolith.E011) app forked: conflicting migrations 0002_a, 0002_b"],
        ),
        (
            [
                "tests.boot_apps.bare",
                "tests.boot_apps.fresh",
                "tests.boot_apps.leaning",
            ],
            [
                "(neolith.E008) app bare: has a database and no migrations",
                "(neolith.E013) app leaning: migration 0001_initial depends on fresh",
            ],
        ),
    ],
    ids=["no migrations", "an empty package", "another label", "conflict", "both"],
)
def test_the_migrate_step_refuses_before_it_touches_a_database(
    site: Site, apps: list[str], refusals: list[str]
) -> None:
    labels = [app.rpartition(".")[2] for app in apps]
    site.deployer({"DATABASES": site.databases(*labels)})
    ran = site.migrate(*apps)
    assert ran.returncode == 1, ran.stderr
    printed = [line for line in ran.stderr.splitlines() if line.startswith("neolith:")]
    assert printed == [
        "neolith: the migrate step refused before it touched a database:",
        *(f"neolith: {refusal}" for refusal in refusals),
    ]
    assert site.touched(*labels) == []


@pytest.mark.data_path
@pytest.mark.spec("APP-49")
def test_the_migrate_step_stops_at_the_first_failure_and_says_what_it_did(
    site: Site,
) -> None:
    site.deployer({"DATABASES": site.databases("desk", "failing", "fresh")})
    ran = site.migrate(DESK, "tests.run_apps.failing", "tests.boot_apps.fresh")
    assert ran.returncode == 1, ran.stderr
    printed = [line for line in ran.stderr.splitlines() if line.startswith("neolith:")]
    assert printed == [
        "neolith: app failing: database failing: the migrate step failed: "
        "RuntimeError: this migration fails on purpose",
        "neolith: migrated: desk",
        "neolith: failed: failing, with none of its migrations applied",
        "neolith: not migrated: fresh",
    ]
    assert "Migrating app fresh" not in ran.stdout
    assert not site.touched("fresh")


@pytest.mark.data_path
@pytest.mark.spec("APP-49")
def test_an_app_that_fails_partway_is_named_with_what_was_applied(
    site: Site,
) -> None:
    site.deployer({"DATABASES": site.databases("half")})
    ran = site.migrate("tests.run_apps.half")
    assert ran.returncode == 1, ran.stderr
    printed = [line for line in ran.stderr.splitlines() if line.startswith("neolith:")]
    assert printed == [
        "neolith: app half: database half: the migrate step failed: RuntimeError: "
        "the second migration fails on purpose",
        "neolith: migrated: none",
        "neolith: failed: half, with 0001_initial applied",
    ]


@pytest.mark.data_path
@pytest.mark.parametrize(
    ("app", "refusal"),
    [
        (
            "tests.run_apps.nodb",
            "neolith: (neolith.E011) app nodb: conflicting migrations 0002_a, 0002_b",
        ),
        (
            "tests.run_apps.dangles",
            "neolith: (neolith.E010) app dangles: its migrations cannot be loaded: "
            "NodeNotFoundError: ",
        ),
    ],
    ids=["conflict", "missing dependency"],
)
def test_the_migrate_step_judges_every_app_s_migrations_as_django_does(
    site: Site, app: str, refusal: str
) -> None:
    """Django's ``migrate`` loads the whole graph and judges conflicts over
    it, so an app the step does not migrate would stop every app it does."""
    site.deployer()
    ran = site.migrate(DESK, app)
    assert ran.returncode == 1, ran.stderr
    assert any(line.startswith(refusal) for line in ran.stderr.splitlines()), ran.stderr
    assert not site.touched("desk")


# The migrate step in a host built by a settings module.

_MANAGE = """\
import sys

from django.core.management import execute_from_command_line

execute_from_command_line(sys.argv)
"""


def _project(site: Site, neolith: dict[str, Any]) -> Callable[..., Any]:
    (site.root / "manage.py").write_text(_MANAGE, encoding="utf-8")
    site.deployer(
        neolith,
        below=(
            "from neolith.host import build_settings\n"
            f"globals().update(build_settings([{DESK!r}], globals()))\n"
        ),
    )

    def manage(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [sys.executable, "-W", "error", "manage.py", *arguments],
            capture_output=True,
            text=True,
            check=False,
            cwd=site.root,
            timeout=_WAIT,
            env={**site.env(), "DJANGO_SETTINGS_MODULE": "deployer"},
        )

    return manage


@pytest.mark.data_path
@pytest.mark.spec("APP-50")
def test_the_check_reports_what_boot_would_refuse_and_writes_nothing(
    site: Site,
) -> None:
    manage = _project(site, {"DATABASES": site.databases("desk")})
    ran = manage("migrateapps", "--check")
    assert ran.returncode == 1
    # Only SQLite has a state before a schema (APP-31); an empty database on a
    # server is judged by its migrations (APP-33).
    refusal = {
        "sqlite": "(neolith.E018) database desk: no database at its NAME;",
        "postgresql": "(neolith.E009) app desk: database desk has 1 unapplied ",
    }[site.given.vendor]
    assert refusal in ran.stderr
    assert not site.touched("desk")
    databases.execute(site.database("desk"), "CREATE TABLE other (id INTEGER)")
    before = databases.content(site.database("desk"))
    ran = manage("migrateapps", "--check")
    assert ran.returncode == 1
    assert (
        "(neolith.E009) app desk: database desk has 1 unapplied migrations, the "
        "first is 0001_initial; run the migrate step" in ran.stderr
    )
    assert databases.content(site.database("desk")) == before
    assert manage("migrateapps").returncode == 0
    after = databases.content(site.database("desk"))
    ran = manage("migrateapps", "--check")
    assert (ran.returncode, ran.stdout, ran.stderr) == (0, "", "")
    assert databases.content(site.database("desk")) == after


@pytest.mark.data_path
@pytest.mark.spec("APP-48", "APP-50")
def test_an_undeclared_app_that_depends_on_a_hosted_app_is_refused(
    site: Site,
) -> None:
    """On a real ``default``, an app without a declaration whose migration
    depends on a hosted app's would record that app's migrations on
    ``default``."""
    manage = _project(
        site,
        {
            "DATABASES": site.databases("desk", "default"),
            "UNDECLARED_APPS": [
                "django.contrib.contenttypes",
                "tests.run_apps.borrower",
            ],
        },
    )
    ran = manage("migrateapps")
    assert ran.returncode == 1
    assert (
        "(neolith.E013) app borrower: migration 0001_initial depends on desk"
        in ran.stderr
    )
    assert not site.touched("desk")
    assert not site.touched("default")
    # The check names the refusal too, beside what Boot would refuse.
    ran = manage("migrateapps", "--check")
    assert ran.returncode == 1
    assert (
        "(neolith.E013) app borrower: migration 0001_initial depends on desk"
        in ran.stderr.splitlines()
    ), ran.stderr
    assert not site.touched("desk")


@pytest.mark.data_path
@pytest.mark.spec("APP-49")
def test_a_failure_names_what_django_applied_as_a_dependency(site: Site) -> None:
    """Django's ``migrate <label>`` applies the migrations a label's depend
    on, so an app after the one that failed can be migrated already."""
    manage = _project(
        site,
        {
            "DATABASES": site.databases("desk", "default"),
            "UNDECLARED_APPS": [
                "tests.run_apps.dependent",
                "django.contrib.contenttypes",
            ],
        },
    )
    ran = manage("migrateapps")
    assert ran.returncode == 1
    assert ran.stderr.splitlines()[-2:] == [
        "migrated: desk, contenttypes",
        "failed: dependent, with none of its migrations applied",
    ], ran.stderr


@pytest.mark.data_path
def test_on_a_real_default_the_step_migrates_undeclared_apps_there(
    site: Site,
) -> None:
    manage = _project(
        site,
        {
            "DATABASES": site.databases("desk", "default"),
            "UNDECLARED_APPS": [
                "django.contrib.contenttypes",
                "django.contrib.humanize",
            ],
        },
    )
    ran = manage("migrateapps")
    assert ran.returncode == 0, ran.stderr
    assert "Migrating app desk on database desk" in ran.stdout
    assert "Migrating app contenttypes on database default" in ran.stdout
    assert "Skipping app humanize: it has no migrations" in ran.stdout
    recorded = "SELECT app FROM django_migrations"
    apps = {app for (app,) in databases.rows(site.database("default"), recorded)}
    assert apps == {"contenttypes"}
    assert manage("migrateapps", "--check").returncode == 0


@pytest.mark.spec("APP-16")
@given(
    address=st.ip_addresses(),
    port=st.integers(min_value=0, max_value=65535),
)
def test_every_ip_address_and_port_is_admitted_as_written(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address, port: int
) -> None:
    ipv6 = address.version == 6
    text = f"[{address}]:{port}" if ipv6 else f"{address}:{port}"
    assert _cli.parse_bind(text) == (str(address), port, ipv6)


@pytest.mark.spec("APP-16")
@given(text=st.text(alphabet="0123456789abfxX:.[]%-_ \n", max_size=24))
def test_what_bind_admits_reads_back_as_written(text: str) -> None:
    """An admitted address is an IP address or a host name, and the port a
    number in range, written back exactly as given: nothing is trimmed,
    normalised or guessed."""
    try:
        host, port, ipv6 = _cli.parse_bind(text)
    except ValueError:
        return
    assert (f"[{host}]:{port}" if ipv6 else f"{host}:{port}") == text
    assert 0 <= port <= 65535
    if ipv6:
        assert ipaddress.ip_address(host).version == 6
    else:
        with contextlib.suppress(ValueError):
            assert ipaddress.ip_address(host).version == 4
            return
        labels = host.split(".")
        assert all(label and label[0] != "-" and label[-1] != "-" for label in labels)
        assert not labels[-1].isdigit()
        # The resolver does not read it as an address in another spelling.
        with pytest.raises(OSError, match="illegal IP address"):
            socket.inet_aton(host)
