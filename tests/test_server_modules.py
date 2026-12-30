"""``neolith.wsgi`` and ``neolith.asgi``: the host that two environment
variables name (spec 05; ADR 0041 Decisions 1, 2 and 8).

A process hosts one set of apps, and importing either module builds its host,
so every case runs a script in a process of its own, in a directory that holds
the deployer's module. The script imports the modules as a server does, and
prints what it saw as JSON.
"""

import json
import os
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests import databases
from tests.test_run import DESK, Site

KINDS = ["wsgi", "asgi"]
_HANDLERS = {"wsgi": "WSGIHandler", "asgi": "ASGIHandler"}
_OTHER = {"wsgi": "asgi", "asgi": "wsgi"}
_WAIT = 60

_NO_APPS = (
    "host: NEOLITH_APPS is not set; it names the hosted apps, as "
    "<pkg>.<app>,<pkg>.<app>"
)
_BAD_APPS = (
    "NEOLITH_APPS: expected the import paths of app packages, separated by commas, "
    "with no space and no empty entry"
)
_NO_SETTINGS = (
    "host: NEOLITH_SETTINGS is not set; it names the module that holds the "
    "deployer's settings"
)
_BOTH = (
    "host: DJANGO_SETTINGS_MODULE is set too; a server process is given a settings "
    "module, or NEOLITH_APPS and NEOLITH_SETTINGS, not both"
)
_CONFIGURED = (
    "host: Django's settings are already configured; neolith.wsgi and neolith.asgi "
    "build the host themselves"
)
_NESTED = (
    "host: neolith.wsgi and neolith.asgi cannot be imported while a host is built; a "
    "module of that host imports one"
)
_DEFAULT = (
    "database default: a host named by its apps hosts declared apps only; a host "
    "with a default database is built by a settings module"
)

# What each script starts with: ``load`` imports a server module and gives its
# handler, or the error that left the import; ``said`` shows either as JSON.
_PRELUDE = """\
import importlib, io, json, logging, os, sys


def load(kind):
    try:
        return importlib.import_module(f"neolith.{kind}").application
    except BaseException as error:
        return error


def said(found):
    name = type(found).__name__
    return [name, str(found)] if isinstance(found, BaseException) else name


def get(handler, path):
    from wsgiref.util import setup_testing_defaults

    environ = {"PATH_INFO": path, "wsgi.errors": io.StringIO()}
    setup_testing_defaults(environ)
    started = []
    response = handler(environ, lambda status, headers: started.append(status))
    body = b"".join(response).decode()
    response.close()
    return [started[0], body]


async def aget(handler, path):
    import asyncio

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "GET", "path": path, "raw_path": path.encode(),
        "query_string": b"", "headers": [(b"host", b"127.0.0.1")],
        "server": ("127.0.0.1", 80), "client": ("127.0.0.1", 1),
    }
    first = [{"type": "http.request", "body": b"", "more_body": False}]
    sent = []

    async def receive():
        if first:
            return first.pop()
        await asyncio.Event().wait()

    async def send(message):
        sent.append(message)

    await handler(scope, receive, send)
    body = b"".join(m.get("body", b"") for m in sent[1:]).decode()
    return [sent[0]["status"], body]


def show(*found):
    print(json.dumps(found))


"""


def run(
    site: Site, script: str, *, apps: str | None = DESK, **variables: str
) -> list[Any]:
    """Run ``script`` after the prelude, in an environment that names
    ``apps`` and the module ``deployer``; return what it showed."""
    env = {**site.env(), "NEOLITH_SETTINGS": "deployer"}
    if apps is not None:
        env["NEOLITH_APPS"] = apps
    env.update(variables)
    ran = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-W",
            "error",
            "-c",
            _PRELUDE + textwrap.dedent(script),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=site.root,
        timeout=_WAIT,
        env=env,
    )
    assert ran.returncode == 0, ran.stderr
    shown: list[Any] = json.loads(ran.stdout.splitlines()[-1])
    return shown


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    with databases.given(tmp_path) as given:
        yield Site(tmp_path, given)


def app(site: Site, name: str, body: str, *, above: str = "") -> str:
    """Write a declared app whose config class holds ``body``, with ``above``
    before the class."""
    (site.root / name).mkdir()
    (site.root / name / "__init__.py").write_text("", encoding="utf-8")
    (site.root / name / "apps.py").write_text(
        f"from neolith import NeolithAppConfig\n{above}\n\n"
        f"class Config(NeolithAppConfig):\n    name = {name!r}\n    label = {name!r}\n"
        + textwrap.indent(textwrap.dedent(body), "    "),
        encoding="utf-8",
    )
    return name


# The rows for a server process.


@pytest.mark.spec("APP-1", "APP-16")
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("variables", "message"),
    [
        ({"NEOLITH_APPS": ""}, _NO_APPS),
        ({"NEOLITH_APPS": " "}, _BAD_APPS),
        ({"NEOLITH_APPS": ","}, _BAD_APPS),
        ({"NEOLITH_APPS": f"{DESK},"}, _BAD_APPS),
        ({"NEOLITH_APPS": f",{DESK}"}, _BAD_APPS),
        ({"NEOLITH_APPS": f"{DESK},,tests.run_apps.nodb"}, _BAD_APPS),
        ({"NEOLITH_APPS": f"{DESK}, tests.run_apps.nodb"}, _BAD_APPS),
        ({"NEOLITH_APPS": f"{DESK} tests.run_apps.nodb"}, _BAD_APPS),
        ({"NEOLITH_APPS": f"{DESK}\n"}, _BAD_APPS),
        ({"NEOLITH_SETTINGS": ""}, _NO_SETTINGS),
        ({"DJANGO_SETTINGS_MODULE": "deployer"}, _BOTH),
        (
            {"NEOLITH_APPS": "", "NEOLITH_SETTINGS": "", "DJANGO_SETTINGS_MODULE": "x"},
            f"{_NO_APPS}\n{_NO_SETTINGS}\n{_BOTH}",
        ),
    ],
    ids=[
        "no apps",
        "a space",
        "a comma",
        "an empty last entry",
        "an empty first entry",
        "an empty entry",
        "a space after a comma",
        "a space for a comma",
        "a line end",
        "no settings",
        "a settings module too",
        "every one",
    ],
)
def test_a_variable_outside_the_admitted_set_is_refused_and_not_kept(
    site: Site, kind: str, variables: dict[str, str], message: str
) -> None:
    """The import raises; nothing was built, so the module can be imported
    once the variables are right."""
    site.deployer()
    assert site.migrate().returncode == 0
    refused, configured, then = run(
        site,
        f"""
        refused = said(load({kind!r}))
        from django.conf import settings
        configured = settings.configured
        os.environ.update(NEOLITH_APPS={DESK!r}, NEOLITH_SETTINGS="deployer")
        os.environ.pop("DJANGO_SETTINGS_MODULE", None)
        show(refused, configured, said(load({kind!r})))
        """,
        **variables,
    )
    assert refused == ["ImproperlyConfigured", message]
    assert not configured
    assert then == _HANDLERS[kind]


@pytest.mark.spec("APP-1", "APP-16")
@pytest.mark.parametrize("kind", KINDS)
def test_variables_that_are_not_there_are_refused_as_empty_ones_are(
    site: Site, kind: str
) -> None:
    """Such as in a process that serves nothing and imports the module."""
    [refused] = run(
        site,
        f"""
        del os.environ["NEOLITH_SETTINGS"]
        show(said(load({kind!r})))
        """,
        apps=None,
    )
    assert refused == ["ImproperlyConfigured", f"{_NO_APPS}\n{_NO_SETTINGS}"]


@pytest.mark.spec("APP-16")
@pytest.mark.parametrize("kind", KINDS)
def test_settings_that_something_else_configured_are_refused(
    site: Site, kind: str
) -> None:
    site.deployer()
    shown = run(
        site,
        f"""
        from django.conf import settings
        settings.configure()
        show(said(load({kind!r})), said(load({_OTHER[kind]!r})))
        """,
    )
    assert shown == [["ImproperlyConfigured", _CONFIGURED]] * 2


@pytest.mark.spec("APP-16")
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "changed",
    [{"NEOLITH_APPS": f"{DESK},tests.run_apps.nodb"}, {"NEOLITH_SETTINGS": "other"}],
    ids=["apps", "settings"],
)
def test_a_process_that_hosts_apps_refuses_other_values_and_goes_on(
    site: Site, kind: str, changed: dict[str, str]
) -> None:
    site.deployer()
    assert site.migrate().returncode == 0
    shown = run(
        site,
        f"""
        first = said(load({kind!r}))
        before = dict(os.environ)
        os.environ.update({changed!r})
        refused = said(load({_OTHER[kind]!r}))
        os.environ.update(before)
        show(first, refused, said(load({_OTHER[kind]!r})))
        """,
    )
    assert shown == [
        _HANDLERS[kind],
        [
            "ImproperlyConfigured",
            f"host: this process already hosts {DESK} from deployer; a process hosts "
            "one set of apps",
        ],
        _HANDLERS[_OTHER[kind]],
    ]


# A build that fails, in each phase.


_PHASES: dict[str, tuple[str, dict[str, Any], str]] = {
    # The apps, what the deployer's module holds, and what the refusal says.
    "import": (
        DESK,
        {"below": "raise RuntimeError('the module fails')\n"},
        "settings: deployer cannot be imported: RuntimeError: the module fails",
    ),
    "wrong kind": (
        DESK,
        {
            "below": "from neolith.host import build_settings\n"
            f"globals().update(build_settings([{DESK!r}], globals()))\n"
        },
        "settings: deployer already calls build_settings; pass the module that holds "
        "the deployer's names, or serve this one through DJANGO_SETTINGS_MODULE",
    ),
    "early read": (
        DESK,
        {"below": "from django.conf import settings\nsettings.DEBUG\n"},
        "settings: deployer reads Django settings at import; it holds the deployer's "
        "names, which are read before settings exist",
    ),
    "configures": (
        DESK,
        {"below": "from django.conf import settings\nsettings.configure()\n"},
        "settings: deployer configured Django's settings while it was imported; it "
        "holds the deployer's names, which are read before settings exist",
    ),
    "apps": (f"{DESK},{DESK}", {}, f"host: app {DESK} named twice"),
    "declare": (
        f"tests.run_apps.refused,{DESK}",
        {},
        "app tests.run_apps.refused.apps.RefusedConfig: resources: 'database' is "
        "listed twice; a kind is listed once",
    ),
    "resolve": (
        "alone",
        {"neolith": {}},
        "app alone: requires: desk.v1 has no provider; no app of this host provides "
        'it and NEOLITH["REMOTE_PROVIDERS"] has no entry for it',
    ),
    "configure": (DESK, {"neolith": {"DATABASES": {"default": {}}}}, _DEFAULT),
    "set-up": (
        f"{DESK},tests.run_apps.needs",
        {},
        "(neolith.E004) app contenttypes: has models and no declaration, and this "
        "host has no default database; it is a battery of needs",
    ),
    "boot": (
        DESK,
        {},
        "(neolith.E018) database desk: no database at its NAME; the database is in "
        "memory, or nothing has created it yet (the migrate step creates the aliases "
        "it migrates)",
    ),
}


# Imports one module, then each again, with the variables as they were and
# with others; every error must be the first one itself.
_AGAIN = """
first = load({kind!r})
again = [load({kind!r}), load({other!r})]
os.environ.update(NEOLITH_APPS="tests.run_apps.nodb", NEOLITH_SETTINGS="other")
again += [load({kind!r}), load({other!r})]
del os.environ["NEOLITH_APPS"]
os.environ["DJANGO_SETTINGS_MODULE"] = "other"
again += [load({kind!r}), load({other!r})]
show(said(first), [found is first for found in again])
"""


@pytest.mark.spec("APP-1", "APP-16", "APP-38")
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("phase", _PHASES)
def test_a_refusal_of_a_phase_leaves_the_import_and_every_later_one(
    site: Site, kind: str, phase: str
) -> None:
    """The refusal is the one ``neolith run`` prints for the same host."""
    apps, deployer, message = _PHASES[phase]
    above = "from tests.run_apps.contracts import Desk\n"
    app(site, "alone", "requires = (Desk,)\n", above=above)
    site.deployer(**deployer)
    (name, text), same = run(
        site, _AGAIN.format(kind=kind, other=_OTHER[kind]), apps=apps
    )
    expected = "DeclarationError" if phase in ("declare", "resolve") else None
    assert name == (expected or "ImproperlyConfigured")
    assert any(line.startswith(message) for line in text.splitlines()), text
    assert same == [True] * 6
    assert site.touched("desk") == []
    ran = site.neolith("run", *apps.split(","), "--settings", "deployer")
    assert ran.returncode == 1
    printed = {line.removeprefix("neolith: ") for line in ran.stderr.splitlines()}
    # What the host logs before it refuses, the command line prints too.
    assert set(text.splitlines()) <= printed


@pytest.mark.spec("APP-1", "APP-38")
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "error", ["RuntimeError('not ready')", "SystemExit('not ready')"]
)
def test_an_error_that_is_not_a_refusal_is_raised_as_it_is_and_again(
    site: Site, kind: str, error: str
) -> None:
    """An app's ``ready()`` raises: Django's settings are configured and its
    apps half loaded by then, which a second build would report instead."""
    site.deployer({})
    apps = app(site, "unready", f"def ready(self):\n    raise {error}\n")
    shown = run(site, _AGAIN.format(kind=kind, other=_OTHER[kind]), apps=apps)
    assert shown == [[error.split("(")[0], "not ready"], [True] * 6]


@pytest.mark.spec("APP-1")
@pytest.mark.parametrize("kind", KINDS)
def test_an_app_that_imports_a_server_module_is_refused(site: Site, kind: str) -> None:
    """The build holds a lock, and the app is loaded on the thread that holds
    it: the import inside is refused, and does not wait for itself."""
    site.deployer({})
    apps = app(site, "nested", f"def ready(self):\n    import neolith.{_OTHER[kind]}\n")
    shown = run(site, _AGAIN.format(kind=kind, other=_OTHER[kind]), apps=apps)
    assert shown == [["ImproperlyConfigured", _CONFIGURED], [True] * 6]


@pytest.mark.spec("APP-1", "APP-16")
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("where", ["deployer", "declaration"])
def test_a_module_read_before_settings_exist_cannot_import_a_server_module(
    site: Site, kind: str, where: str
) -> None:
    """The set-up holds ``DJANGO_SETTINGS_MODULE`` itself by then: the refusal
    does not say that the deployer set it."""
    line = f"import neolith.{_OTHER[kind]}\n"
    site.deployer({}, below=line if where == "deployer" else "")
    apps = app(site, "nested", "", above=line if where == "declaration" else "")
    script = _AGAIN.format(kind=kind, other=_OTHER[kind])
    (name, text), same = run(site, script, apps=apps)
    assert name == "ImproperlyConfigured"
    assert _NESTED in text
    assert "DJANGO_SETTINGS_MODULE" not in text
    assert same == [True] * 6


# What a migration that imports a server module does with it.
_IMPORTS = {
    "import": "import neolith.{hit}\n",
    "from": "from neolith.{hit} import application\n",
    "caught": "try:\n    import neolith.{hit}\nexcept Exception:\n    pass\n",
}
# The same for a receiver, which may also raise an error of its own.
_RECEIVES = {
    "caught": _IMPORTS["caught"],
    "turned": "try:\n    from neolith.{hit} import application\n"
    "except Exception:\n    raise ValueError from None\n",
}


def migrating(site: Site, line: str) -> str:
    """Write an app with a database whose one migration starts with ``line``."""
    name = app(
        site,
        "late",
        """\
        resources = ("database",)
        default_auto_field = "django.db.models.AutoField"
        """,
    )
    package = site.root / name / "migrations"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "0001_initial.py").write_text(
        f"{line}\nfrom django.db import migrations\n\n\n"
        "class Migration(migrations.Migration):\n    initial = True\n",
        encoding="utf-8",
    )
    return name


_LATE = (
    "(neolith.E010) app late: its migrations cannot be loaded: "
    f"ImproperlyConfigured: {_CONFIGURED}"
)


@pytest.mark.spec("APP-1", "APP-16")
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("hit", KINDS)
@pytest.mark.parametrize("form", _IMPORTS)
def test_a_migration_that_imports_a_server_module_is_refused(
    site: Site, kind: str, hit: str, form: str
) -> None:
    """Boot reads migrations on a thread that the importing thread waits for,
    so an import there that waited for the build would never end: ``run``
    gives up after ``_WAIT`` seconds. Settings exist by then, so the refusal
    is the one ``ready()`` gets. It names the app that imports, not the one
    whose migrations are read first."""
    late = migrating(site, _IMPORTS[form].format(hit=hit))
    site.deployer({"DATABASES": site.databases("desk", "late")})
    script = _AGAIN.format(kind=kind, other=_OTHER[kind])
    (name, text), same = run(site, script, apps=f"{DESK},{late}")
    assert name == "ImproperlyConfigured"
    assert [line for line in text.splitlines() if "neolith.E010" in line] == [_LATE]
    assert same == [True] * 6


@pytest.mark.spec("APP-1", "APP-16")
@pytest.mark.parametrize("kind", KINDS)
def test_a_migration_cannot_import_a_module_that_waits_for_the_build(
    site: Site, kind: str
) -> None:
    """A second thread imports the other module and waits for the build; the
    migration would wait for that thread's import of it."""
    other = _OTHER[kind]
    apps = migrating(site, _IMPORTS["import"].format(hit=other))
    site.deployer(
        {"DATABASES": site.databases("late")},
        below="import builtins\nbuiltins.second.start()\nbuiltins.second.join(1)\n",
    )
    [(name, text), same] = run(
        site,
        f"""
        import builtins, threading

        found = []
        builtins.second = threading.Thread(
            target=lambda: found.append(load({other!r})), daemon=True
        )
        first = load({kind!r})
        builtins.second.join({_WAIT})
        show(said(first), [one is first for one in found])
        """,
        apps=apps,
    )
    assert name == "ImproperlyConfigured"
    assert _LATE in text.splitlines()
    assert same == [True]


_RUN_AGAIN = """\
import builtins, runpy, sys, warnings
if "neolith.wsgi" in sys.modules:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # it is in sys.modules already
        try:
            runpy.run_module("neolith.wsgi")
        except Exception as error:
            builtins.again = str(error)
"""


@pytest.mark.spec("APP-1", "APP-16")
@pytest.mark.parametrize("where", ["ready", "migration"])
def test_a_module_run_again_in_its_build_still_refuses_a_migration(
    site: Site, where: str
) -> None:
    """The second run is refused and caught; the first still builds."""
    late = migrating(site, _IMPORTS["import"].format(hit="wsgi"))
    again = app(
        site,
        "again",
        f"""\
        resources = ("database",)
        default_auto_field = "django.db.models.AutoField"
        def ready(self):
            exec({_RUN_AGAIN if where == "ready" else ""!r})
        """,
    )
    package = site.root / again / "migrations"
    package.mkdir()
    (package / "__init__.py").write_text(
        _RUN_AGAIN if where == "migration" else "", encoding="utf-8"
    )
    site.deployer({"DATABASES": site.databases("desk", "again", "late")})
    [(name, text), again] = run(
        site,
        """
        import builtins
        show(said(load("wsgi")), builtins.again)
        """,
        apps=f"{DESK},{again},{late}",
    )
    assert name == "ImproperlyConfigured"
    assert _LATE in text.splitlines()
    assert again == _CONFIGURED


@pytest.mark.spec("APP-1", "APP-16")
def test_a_refusal_met_as_a_connection_is_made_names_its_database(site: Site) -> None:
    """Boot judges the state of SQLite aliases alone, so the first code of
    another backend that it runs is the making of Django's connection."""
    late = migrating(site, "")
    entry = {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": str(site.root / "late.db"),
    }
    site.deployer({"DATABASES": {**site.databases("desk"), "late": entry}})
    assert site.migrate(DESK, late).returncode == 0
    (site.root / "other").mkdir()
    (site.root / "other" / "__init__.py").write_text("", encoding="utf-8")
    (site.root / "other" / "base.py").write_text(
        textwrap.dedent(
            """\
            from django.db.backends.sqlite3 import base

            class DatabaseWrapper(base.DatabaseWrapper):
                vendor = "other"

                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    try:
                        import neolith.wsgi
                    except Exception:
                        pass
            """
        ),
        encoding="utf-8",
    )
    entry["ENGINE"] = "other"
    site.deployer({"DATABASES": {**site.databases("desk"), "late": entry}})
    [(name, text)] = run(site, "show(said(load('wsgi')))", apps=f"{DESK},{late}")
    assert name == "ImproperlyConfigured"
    assert text.splitlines() == [
        "host: the host cannot boot:",
        "(neolith.E012) app late: database late cannot be read: "
        f"ImproperlyConfigured: {_CONFIGURED}",
    ]


def listening(site: Site, own: bool, line: str) -> str:
    """Write an app that runs ``line`` when a connection to ``desk`` opens:
    Boot's own to it, or Django's."""
    return app(
        site,
        "listens",
        f"""\
        def ready(self):
            from django.db.backends.signals import connection_created
            connection_created.connect(self._opened)

        def _opened(self, connection, **kwargs):
            from django.db import connections
            own = connection is not connections[connection.alias]
            if connection.alias == "desk" and own is {own}:
                exec({line!r})
        """,
    )


@pytest.mark.spec("APP-1", "APP-16")
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("hit", KINDS)
@pytest.mark.parametrize("form", _RECEIVES)
@pytest.mark.parametrize(
    ("own", "where"),
    [(True, "database desk"), (False, "app desk: database desk")],
    ids=["state", "migrations"],
)
def test_other_code_boot_runs_as_it_reads_a_schema_is_refused_too(
    site: Site, kind: str, hit: str, form: str, own: bool, where: str
) -> None:
    """Such as a receiver of Django's signal for a new connection. Boot opens
    one of its own to judge the database's state, then Django's to read its
    migrations. It reports the refusal for that database alone, with what else
    it refuses."""
    late = migrating(site, "")
    site.deployer({"DATABASES": site.databases("desk", "late")})
    assert site.migrate(DESK, late).returncode == 0
    listens = listening(site, own, _RECEIVES[form].format(hit=hit))
    with (site.root / "deployer.py").open("a", encoding="utf-8") as module:
        module.write("ROOT_URLCONF = 'missing'\n")
    script = _AGAIN.format(kind=kind, other=_OTHER[kind])
    (name, text), same = run(site, script, apps=f"{DESK},{late},{listens}")
    assert name == "ImproperlyConfigured"
    assert text.splitlines() == [
        "host: the host cannot boot:",
        "settings: ROOT_URLCONF missing cannot be imported: ModuleNotFoundError: "
        "No module named 'missing'",
        f"(neolith.E012) {where} cannot be read: ImproperlyConfigured: {_CONFIGURED}",
    ]
    assert same == [True] * 6


@pytest.mark.spec("APP-1", "APP-16")
@pytest.mark.parametrize("order", [("desk", "late"), ("late", "desk")])
def test_a_caught_refusal_is_not_reported_for_another_database(
    site: Site, order: tuple[str, str]
) -> None:
    """Boot opens ``desk``, whose file is there, and finds it in memory."""
    late = migrating(site, "")
    files = {
        label: {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": str(site.root / f"{label}.db"),
        }
        for label in order
    }
    site.deployer({"DATABASES": files})
    assert site.migrate(DESK, late).returncode == 0
    files["desk"]["NAME"] = f"file:{files['desk']['NAME']}?mode=memory"
    site.deployer({"DATABASES": files})
    listens = listening(site, True, _IMPORTS["caught"].format(hit="wsgi"))
    [(name, text)] = run(
        site, "show(said(load('wsgi')))", apps=f"{DESK},{late},{listens}"
    )
    assert name == "ImproperlyConfigured"
    (_, line) = text.splitlines()
    assert line.startswith("(neolith.E007) database desk: ")


@pytest.mark.spec("APP-38")
@pytest.mark.parametrize("kind", KINDS)
def test_a_migration_may_look_at_a_server_module_without_importing_it(
    site: Site, kind: str
) -> None:
    """As code that goes through ``sys.modules`` does. Python reads whether the
    module is still being imported for a missing attribute, and from 3.14 on
    for its annotations."""
    apps = migrating(
        site,
        f"""\
import builtins, importlib.util, sys
importlib.util.find_spec("neolith.{kind}")
[getattr(m, "__spec__", None) for m in [*sys.modules.values()]]
repr(sys.modules)
builtins.said = ""
if found := sys.modules.get("neolith.{kind}"):
    try:
        found.application
    except AttributeError as error:
        builtins.said = str(error)
    found.__annotations__
""",
    )
    site.deployer({"DATABASES": site.databases("desk", "late")})
    assert site.migrate(DESK, apps).returncode == 0
    handler, words = run(
        site,
        f"""
        handler = load({kind!r})
        import builtins
        show(said(handler), builtins.said)
        """,
        apps=f"{DESK},{apps}",
    )
    assert handler == _HANDLERS[kind]
    assert words.startswith(f"partially initialized module 'neolith.{kind}' ")


@pytest.mark.spec("APP-38")
@pytest.mark.parametrize(
    "made",
    [
        "importlib.util.module_from_spec(importlib.util.find_spec('neolith.wsgi'))",
        "type(sys)('neolith.wsgi')",
    ],
    ids=["from its spec", "from its path"],
)
def test_a_server_module_that_no_import_runs_can_be_imported_by_a_migration(
    site: Site, made: str
) -> None:
    """A server that runs the module's file itself holds no import lock of it,
    so an import of it finds it in ``sys.modules`` and does not wait."""
    late = migrating(
        site,
        "import sys\nif 'neolith.wsgi' in sys.modules:\n    import neolith.wsgi\n"
        "    sys.modules['neolith.wsgi'].__spec__\n",
    )
    site.deployer({"DATABASES": site.databases("desk", "late")})
    assert site.migrate(DESK, late).returncode == 0
    shown = run(
        site,
        f"""
        import importlib.util
        path = importlib.util.find_spec("neolith.wsgi").origin
        module = sys.modules["neolith.wsgi"] = {made}
        with open(path) as file:
            exec(compile(file.read(), path, "exec"), module.__dict__)
        show(said(module.application), type(module) is type(sys))
        """,
        apps=f"{DESK},{late}",
    )
    assert shown == ["WSGIHandler", True]


@pytest.mark.spec("APP-38")
def test_a_caught_import_stops_no_host_that_a_settings_module_builds(
    site: Site,
) -> None:
    """No server module builds that host, so nothing waits: the refusal goes to
    the migration alone, which catches it."""
    apps = migrating(site, _IMPORTS["caught"].format(hit="wsgi"))
    site.deployer({"DATABASES": site.databases("desk", "late")})
    assert site.migrate(DESK, apps).returncode == 0
    (site.root / "whole.py").write_text(
        "from deployer import *\n"
        "from neolith.host import build_settings\n"
        f"globals().update(build_settings([{DESK!r}, {apps!r}], globals()))\n",
        encoding="utf-8",
    )
    shown = run(
        site,
        """
        from django.core.wsgi import get_wsgi_application
        show(said(get_wsgi_application()))
        """,
        apps=None,
        DJANGO_SETTINGS_MODULE="whole",
    )
    assert shown == ["WSGIHandler"]


@pytest.mark.spec("APP-1", "APP-16")
@pytest.mark.parametrize("kind", KINDS)
def test_a_command_given_the_file_a_server_loads_says_so(site: Site, kind: str) -> None:
    site.deployer(below=f"from neolith.{kind} import application\n")
    ran = site.migrate()
    assert ran.returncode == 1
    assert _NESTED in ran.stderr
    assert "DJANGO_SETTINGS_MODULE" not in ran.stderr


@pytest.mark.spec("APP-16")
@pytest.mark.parametrize("command", ["run", "migrate", "check"])
def test_each_command_refuses_a_default_database_in_the_same_words(
    site: Site, command: str
) -> None:
    site.deployer({"DATABASES": site.databases("desk", "default")})
    ran = site.neolith(command, DESK, "--settings", "deployer")
    assert (ran.returncode, ran.stderr) == (1, f"neolith: {_DEFAULT}\n")


# A host that is built.


@pytest.fixture
def migrated(site: Site) -> Site:
    """A site whose module says each time it is run, and whose app's
    database is migrated."""
    site.deployer(
        below="import builtins\nbuiltins.runs = vars(builtins).get('runs', 0) + 1\n"
    )
    assert site.migrate().returncode == 0
    return site


@pytest.mark.spec("APP-38")
def test_the_wsgi_handler_answers_a_request(migrated: Site) -> None:
    """The host has booted once the module is imported, no database connection
    is open, and neither the import path nor the host's log has changed."""
    shown = run(
        migrated,
        """
        path = list(sys.path)
        handler = load("wsgi")
        from django.db import connections
        from neolith import _boot
        show(
            said(handler),
            _boot._kept is not None and _boot._kept.refusal,
            [c.alias for c in connections.all() if c.connection is not None],
            sys.path == path,
            len(logging.getLogger("neolith.host").handlers),
            "DJANGO_SETTINGS_MODULE" in os.environ,
            get(handler, "/count/"),
        )
        """,
        # An empty one counts as not set.
        DJANGO_SETTINGS_MODULE="",
    )
    assert shown == ["WSGIHandler", None, [], True, 0, False, ["200 OK", "0"]]


@pytest.mark.spec("APP-38")
def test_the_asgi_module_is_imported_in_a_running_loop_and_answers(
    migrated: Site,
) -> None:
    """As a server that loads its application inside its event loop does."""
    shown = run(
        migrated,
        """
        import asyncio

        async def main():
            handler = load("asgi")
            return [said(handler), await aget(handler, "/count/")]

        show(*asyncio.run(main()))
        """,
    )
    assert shown == ["ASGIHandler", [200, "0"]]


# Puts a second build of ``sqlite3`` in the place of the first, as a deployer
# does who needs a newer SQLite than Python's.
_SWAP = """\
import builtins, sys
builtins.early = [m for m in ("sqlite3", "neolith._boot") if m in sys.modules]
import sqlite3
builtins.first = sqlite3.Connection
for name in ("_sqlite3", "sqlite3", "sqlite3.dbapi2"):
    del sys.modules[name]
import sqlite3
assert sqlite3.Connection is not builtins.first
"""


@pytest.mark.spec("APP-38")
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("before", "early"),
    [("", []), ("import neolith.testing", ["neolith._boot"])],
    ids=["alone", "after Boot's module"],
)
def test_the_deployer_s_module_may_replace_sqlite3(
    site: Site, kind: str, before: str, early: list[str]
) -> None:
    """Neither ``sqlite3`` nor Boot's module is loaded before the deployer's,
    and Boot takes ``sqlite3`` from Django's backend, so both use one."""
    entry = {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": str(site.root / "desk.db"),
    }
    site.deployer({"DATABASES": {"desk": entry}}, below=_SWAP)
    assert site.migrate().returncode == 0
    shown = run(
        site,
        f"""
        {before}
        handler = load({kind!r})
        import builtins
        from django.db.backends.sqlite3 import base
        show(said(handler), builtins.early, base.Database.Connection is builtins.first)
        """,
    )
    assert shown == [_HANDLERS[kind], early, False]


@pytest.mark.spec("APP-38")
def test_boot_calls_the_backend_s_connect_once_for_a_connection(site: Site) -> None:
    """A deployer who wraps it, such as in a lock, is not called back from it."""
    entry = {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": str(site.root / "desk.db"),
    }
    site.deployer(
        {"DATABASES": {"desk": entry}},
        below="""
        import sqlite3.dbapi2
        opens, connect = [], sqlite3.dbapi2.connect

        def once(*args, **kwargs):
            assert not opens
            opens.append(1)
            try:
                return connect(*args, **kwargs)
            finally:
                opens.clear()

        sqlite3.dbapi2.connect = once
        """,
    )
    assert site.migrate().returncode == 0
    assert run(site, "show(said(load('wsgi')))") == ["WSGIHandler"]


@pytest.mark.spec("APP-38")
@pytest.mark.parametrize("kind", KINDS)
def test_a_host_of_three_apps_holds_each(migrated: Site, kind: str) -> None:
    apps = [DESK, "tests.run_apps.nodb", app(migrated, "third", "")]
    shown = run(
        migrated,
        f"""
        handler = load({kind!r})
        from django.apps import apps
        names = [config.name for config in apps.get_app_configs()]
        show(said(handler), [name for name in names if name in {apps!r}])
        """,
        apps=",".join(apps),
    )
    assert shown == [_HANDLERS[kind], apps]


@pytest.mark.spec("APP-38")
@pytest.mark.parametrize("kind", KINDS)
def test_the_import_leaves_the_script_prefix_to_each_request(
    migrated: Site, kind: str
) -> None:
    """As Django's own ``get_wsgi_application()`` does; its commands set the
    prefix of the thread that loads the apps."""
    with (migrated.root / "deployer.py").open("a", encoding="utf-8") as module:
        module.write('FORCE_SCRIPT_NAME = "/below"\n')
    shown = run(
        migrated,
        f"""
        handler = load({kind!r})
        from django.conf import settings
        from django.urls import get_script_prefix
        show(said(handler), settings.FORCE_SCRIPT_NAME, get_script_prefix())
        """,
    )
    assert shown == [_HANDLERS[kind], "/below", "/"]


@pytest.mark.spec("APP-38")
@pytest.mark.parametrize("kind", KINDS)
def test_both_modules_in_one_process_serve_one_host(migrated: Site, kind: str) -> None:
    shown = run(
        migrated,
        f"""
        import asyncio, builtins

        found = {{kind: load(kind) for kind in ({kind!r}, {_OTHER[kind]!r})}}
        show(
            said(found["wsgi"]),
            said(found["asgi"]),
            builtins.runs,
            get(found["wsgi"], "/count/"),
            asyncio.run(aget(found["asgi"], "/count/")),
            [
                type(sys.modules[f"neolith.{{kind}}"]) is type(sys)
                for kind in found
            ],
        )
        """,
    )
    assert shown == [
        "WSGIHandler",
        "ASGIHandler",
        1,
        ["200 OK", "0"],
        [200, "0"],
        [True, True],
    ]


@pytest.mark.spec("APP-38")
@pytest.mark.parametrize("kind", KINDS)
def test_two_threads_that_import_a_server_module_share_one_build(
    migrated: Site, kind: str
) -> None:
    """The deployer's module starts the second import and gives it time to end.
    It cannot, since the first holds the lock; without one, it is refused."""
    with (migrated.root / "deployer.py").open("a", encoding="utf-8") as module:
        module.write("builtins.second.start()\nbuiltins.second.join(1)\n")
    shown = run(
        migrated,
        f"""
        import builtins, threading

        found = []
        builtins.second = threading.Thread(
            target=lambda: found.append(load({_OTHER[kind]!r}))
        )
        first = load({kind!r})
        builtins.second.join({_WAIT})
        show(said(first), [said(one) for one in found], builtins.runs)
        """,
    )
    assert shown == [_HANDLERS[kind], [_HANDLERS[_OTHER[kind]]], 1]


@pytest.mark.spec("APP-38")
@pytest.mark.skipif(not hasattr(os, "fork"), reason="the platform has no fork")
def test_a_handler_built_before_a_fork_answers_on_both_sides(migrated: Site) -> None:
    """As under a server that loads its application, then forks its workers.

    The build joins the thread it reads the databases on. Python warns at a fork
    by the kernel's count of threads, which can still hold one just joined (T3),
    so the script counts the threads itself and leaves that warning out.
    """
    shown = run(
        migrated,
        """
        import threading, warnings

        handler = load("wsgi")
        assert threading.enumerate() == [threading.main_thread()]
        warnings.filterwarnings(
            "ignore", "This process .* is multi-threaded", DeprecationWarning
        )
        read, write = os.pipe()
        child = os.fork()
        if child == 0:
            status = 1
            try:
                os.write(write, json.dumps(get(handler, "/count/")).encode())
                status = 0
            finally:
                os._exit(status)
        os.close(write)
        with open(read, encoding="utf-8") as answer:
            forked = json.loads(answer.read() or "null")
        status = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
        show(status, forked, get(handler, "/count/"))
        """,
    )
    assert shown == [0, ["200 OK", "0"], ["200 OK", "0"]]
