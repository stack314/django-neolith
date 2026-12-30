"""``neolith manage``: a Django command handed to a host named by its apps
(spec 05; ADR 0041 Decisions 3 to 6).

A process hosts one set of apps, so every case starts ``python -m neolith`` as
a process of its own, in a directory that holds the deployer's module. That
module leaves a file behind when it runs, which is how a test sees that a line
refused for its arguments built no host.
"""

import subprocess
from pathlib import Path
from typing import Any

import django
import pytest
from django.core import management
from hypothesis import given
from hypothesis import strategies as st

from neolith import _cli
from tests import test_run
from tests.test_run import DESK, Site

TOOLS = "tools"
_SEPARATOR = (
    "expected --, then a command, as neolith manage <app> [<app> ...] --settings "
    "<module> -- <command>"
)
_NO_SETTINGS = (
    "--settings after -- is not passed on; the host is the one named before the --"
)
_NO_PATH = (
    "--pythonpath after -- is not passed on; Django would add it to sys.path only "
    "after the host is built"
)
_NO_MIGRATE = (
    "migrate is not passed on; the migrate step is neolith migrate <app> [<app> "
    "...] --settings <module>"
)
_NO_CHECKAPPS = (
    "checkapps is not passed on; the boundary check is neolith check <app> [<app> "
    "...] --settings <module>"
)
_FAILS = (
    "neolith: settings: deployer cannot be imported: RuntimeError: the module fails\n"
)
_DEFAULT = (
    "neolith: database default: a host named by its apps hosts declared apps only; a "
    "host with a default database is built by a settings module\n"
)
_USAGE = (
    "usage: neolith manage [-h] --settings module app [app ...] -- command [arg ...]"
)
_BLANK = (
    "neolith: settings.DATABASES is improperly configured. Please supply the ENGINE "
    "value. Check settings documentation for more details."
)
_NAME_ONE = (
    "neolith: this host has no default database; where the command takes "
    "--database, name the app's own, as --database <label>"
)

# The commands of an app a test hosts, by name: what each one's ``handle`` does.
_COMMANDS = {
    "echo": "self.stdout.write(repr((options['words'], options['loud'])))",
    "fails": "raise CommandError('it failed', returncode=7)",
    "leaves": "raise SystemExit(5)",
    "misconfigured": "raise ImproperlyConfigured('one line\\nand another')",
    "logs": "logger.warning('a line of the app')",
    "mentions": (
        "raise ImproperlyConfigured("
        "'settings.DATABASES is improperly configured. '"
        "'Please supply the ENGINE value. Check '"
        "'settings documentation for more details.')"
    ),
    "wraps": (
        "from django.db import connection\n"
        "        try:\n"
        "            connection.cursor()\n"
        "        except ImproperlyConfigured as error:\n"
        "            raise ImproperlyConfigured('of its own') from error"
    ),
}
_COMMAND = """\
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError

from tools.models import logger


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("words", nargs="*")
        parser.add_argument("--loud", action="store_true")

    def handle(self, **options):
        {body}
"""


# The site of the command line's other tests, under a name of its own here.
run_site = test_run.site


@pytest.fixture
def site(run_site: Site) -> Site:
    run_site.deployer(below="open('imported', 'w').close()\n")
    return run_site


def manage(
    site: Site, *passed: str, apps: tuple[str, ...] = (DESK,)
) -> subprocess.CompletedProcess[str]:
    return site.neolith("manage", *apps, "--settings", "deployer", "--", *passed)


def migrated(site: Site) -> bool:
    """Whether anything made the database of ``desk``."""
    return (site.root / "desk.sqlite3").exists()


def imported(site: Site) -> bool:
    return (site.root / "imported").exists()


def tools(site: Site, *, ready: str = "pass") -> tuple[str, ...]:
    """Write a declared app with the commands above; the apps of a host that
    holds it beside ``desk``."""
    commands = site.root / TOOLS / "management" / "commands"
    commands.mkdir(parents=True)
    for package in (site.root / TOOLS, commands.parent, commands):
        (package / "__init__.py").write_text("", encoding="utf-8")
    (site.root / TOOLS / "apps.py").write_text(
        "from neolith import NeolithAppConfig\n\n\n"
        "class ToolsConfig(NeolithAppConfig):\n"
        "    name = 'tools'\n    label = 'tools'\n\n"
        f"    def ready(self):\n        super().ready()\n        {ready}\n",
        encoding="utf-8",
    )
    (site.root / TOOLS / "models.py").write_text(
        "import logging\n\nlogger = logging.getLogger(__name__)\n", encoding="utf-8"
    )
    for name, body in _COMMANDS.items():
        (commands / f"{name}.py").write_text(
            _COMMAND.format(body=body), encoding="utf-8"
        )
    return (DESK, TOOLS)


def notes(site: Site) -> Path:
    """Write a declared app with a model, and make its first migration in the
    host that holds it alone; its models module."""
    package = site.root / "notes"
    (package / "migrations").mkdir(parents=True)
    for name in ("__init__.py", "migrations/__init__.py"):
        (package / name).write_text("", encoding="utf-8")
    (package / "apps.py").write_text(
        "from neolith import NeolithAppConfig\n\n\n"
        "class NotesConfig(NeolithAppConfig):\n"
        "    name = 'notes'\n    label = 'notes'\n    resources = ('database',)\n"
        "    default_auto_field = 'django.db.models.AutoField'\n",
        encoding="utf-8",
    )
    (package / "models.py").write_text(
        "from django.db import models\n\n\nclass Entry(models.Model):\n"
        "    text = models.CharField(max_length=40)\n",
        encoding="utf-8",
    )
    site.deployer(
        {"DATABASES": site.databases("notes")},
        below="ROOT_URLCONF = 'tests.empty_urls'\n",
    )
    made = manage(site, "makemigrations", "notes", apps=("notes",))
    assert (made.returncode, made.stderr) == (0, "")
    assert (package / "migrations" / "0001_initial.py").exists()
    return package / "models.py"


# What is refused, before the deployer's module is imported.


@pytest.mark.spec("APP-16")
@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ([DESK, "--settings", "deployer"], _SEPARATOR),
        ([DESK, "--settings", "deployer", "shell"], _SEPARATOR),
        ([DESK, "--settings", "deployer", "check", "--deploy"], _SEPARATOR),
        ([DESK, "--settings", "deployer", "--"], _SEPARATOR),
        ([DESK, "--", "check"], "the following arguments are required: --settings"),
        (
            [
                *[DESK, "--settings", "deployer", "--settings", "deployer"],
                *["--", "check"],
            ],
            "--settings is given twice",
        ),
        (
            [DESK, "--settings", "deployer", "--", "runserver"],
            "runserver is not passed on; neolith run is the development server",
        ),
        (
            [DESK, "--settings", "deployer", "--", "runserver", "--noreload"],
            "runserver is not passed on; neolith run is the development server",
        ),
        (
            [DESK, "--settings", "deployer", "--", "testserver", "notes.json"],
            "testserver is not passed on; neolith run is the development server",
        ),
        ([DESK, "--settings", "deployer", "--", "checkapps"], _NO_CHECKAPPS),
        (
            [DESK, "--settings", "deployer", "--", "check", "--settings", "other"],
            _NO_SETTINGS,
        ),
        (
            [DESK, "--settings", "deployer", "--", "check", "--settings=other"],
            _NO_SETTINGS,
        ),
        ([DESK, "--settings", "deployer", "--", "check", "--settings="], _NO_SETTINGS),
        (
            [
                *[DESK, "--settings", "deployer", "--", "shell", "-c", "1"],
                *["--deploy", "--settings", "other"],
            ],
            _NO_SETTINGS,
        ),
        (
            [DESK, "--settings", "deployer", "--", "check", "--pythonpath", "."],
            _NO_PATH,
        ),
        ([DESK, "--settings", "deployer", "--", "check", "--pythonpath=."], _NO_PATH),
    ],
    ids=[
        "no separator",
        "a command with no separator",
        "a command and an option with no separator",
        "no command",
        "no settings",
        "settings twice",
        "runserver",
        "runserver and an option",
        "testserver",
        "checkapps",
        "settings",
        "settings with =",
        "empty settings",
        "settings after other options",
        "pythonpath",
        "pythonpath with =",
    ],
)
def test_a_mistake_in_the_arguments_builds_no_host(
    site: Site, arguments: list[str], message: str
) -> None:
    ran = site.neolith("manage", *arguments)
    assert (ran.returncode, ran.stdout) == (2, "")
    *usage, last = ran.stderr.splitlines()
    assert usage == [_USAGE]
    assert last == f"neolith manage: error: {message}"
    assert not imported(site)


@pytest.mark.spec("APP-16", "APP-23")
@pytest.mark.parametrize(
    "more", [[], ["--database", "desk"], ["desk", "zero"], ["--help"]]
)
def test_migrate_is_not_passed_on(site: Site, more: list[str]) -> None:
    """Django's own, with no label, would write one app's history into the
    database of another."""
    ran = manage(site, "migrate", *more)
    assert (ran.returncode, ran.stdout) == (2, "")
    assert ran.stderr.splitlines()[-1] == f"neolith manage: error: {_NO_MIGRATE}"
    assert not imported(site)
    assert not migrated(site)


@pytest.mark.parametrize("command", ["migrate", "run", "check"])
def test_only_manage_takes_a_separator(site: Site, command: str) -> None:
    """Another command that dropped what follows the ``--`` would do its own
    work where the line asks for a check."""
    ran = site.neolith(command, DESK, "--settings", "deployer", "--", "check")
    assert (ran.returncode, ran.stdout) == (2, "")
    last = ran.stderr.splitlines()[-1]
    assert last == "neolith: error: unrecognized arguments: -- check"
    assert not imported(site)
    assert not migrated(site)


class _Read(Exception):
    """Raised where Django's dispatcher has read the two options."""


class _Unread:
    """Django's settings, which the dispatcher asks for once it has read the
    options, or has given up reading them."""

    @property
    def INSTALLED_APPS(self) -> list[str]:
        raise _Read


_WORDS = st.sampled_from(
    [
        *["--settings", "--settings=", "--settings=x", "--pythonpath"],
        *["--pythonpath=", "--pythonpath=x", "--setting", "--setting=x"],
        *["--python=x", "--", "-", "-c", "--deploy", "x", ""],
    ]
)


@given(st.lists(_WORDS, max_size=5))
def test_the_two_options_are_found_where_django_s_dispatcher_finds_them(
    words: list[str],
) -> None:
    """So a release of Django that reads them another way fails here."""
    found: list[tuple[str | None, str | None]] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(management, "settings", _Unread())
        patch.setattr(
            management,
            "handle_default_options",
            lambda options: found.append((options.settings, options.pythonpath)),
        )
        with pytest.raises(_Read):
            management.ManagementUtility(["manage.py", "check", *words]).execute()
    given_one = any(option is not None for pair in found for option in pair)
    assert (_cli._not_passed_on(["check", *words]) is not None) == given_one


def test_the_help_of_manage_needs_no_command(site: Site) -> None:
    ran = site.neolith("manage", "--help")
    assert (ran.returncode, ran.stderr) == (0, "")
    assert ran.stdout.startswith("usage: neolith manage ")
    assert "-- command [arg ...]" in ran.stdout
    assert not imported(site)


# What is passed on.


def test_a_hosted_app_s_command_gets_its_arguments_as_written(site: Site) -> None:
    ran = manage(site, "echo", "a b", "50%", "", "--loud", apps=tools(site))
    assert (ran.returncode, ran.stderr) == (0, "")
    assert ran.stdout == "(['a b', '50%', ''], True)\n"
    assert imported(site)


def test_what_follows_a_second_separator_is_the_command_s(site: Site) -> None:
    """There ``--settings`` is a word and not an option, for Django as well."""
    ran = manage(site, "echo", "--", "--settings", "x", apps=tools(site))
    assert (ran.returncode, ran.stderr) == (0, "")
    assert ran.stdout == "(['--settings', 'x'], False)\n"


@pytest.mark.parametrize("option", ["--setting", "--python"])
def test_an_abbreviated_option_is_passed_on(site: Site, option: str) -> None:
    """Only the command's own parser accepts one, as Django has it."""
    ran = manage(site, "echo", "word", option, "nowhere", apps=tools(site))
    assert (ran.returncode, ran.stderr) == (0, "")
    assert ran.stdout == "(['word'], False)\n"


@pytest.mark.parametrize(
    ("command", "status", "stderr"),
    [("fails", 7, "CommandError: it failed\n"), ("leaves", 5, "")],
)
def test_the_exit_status_and_the_error_are_django_s(
    site: Site, command: str, status: int, stderr: str
) -> None:
    ran = manage(site, command, apps=tools(site))
    assert (ran.returncode, ran.stdout, ran.stderr) == (status, "", stderr)


def test_django_s_traceback_option_prints_the_traceback(site: Site) -> None:
    ran = manage(site, "fails", "--traceback", apps=tools(site))
    assert ran.returncode == 1
    assert ran.stderr.startswith("Traceback (most recent call last):\n")
    assert ran.stderr.endswith("CommandError: it failed\n")


def test_a_command_error_from_an_app_that_loads_is_a_refusal(site: Site) -> None:
    """No command ran yet, so it is printed as ``neolith migrate`` prints it."""
    raised = "raise __import__('django').core.management.CommandError('from the app')"
    apps = tools(site, ready=raised)
    ran = manage(site, "check", apps=apps)
    assert (ran.returncode, ran.stdout) == (1, "")
    assert ran.stderr == "neolith: from the app\n"


def test_a_command_nobody_has_is_django_s_to_refuse(site: Site) -> None:
    """A closed host installs no ``auth``, so it has no such command. The hint
    names a line that can be typed, with every app of the host."""
    ran = manage(site, "createsuperuser", apps=tools(site))
    assert (ran.returncode, ran.stdout) == (1, "")
    assert ran.stderr == (
        "Unknown command: 'createsuperuser'\n"
        f"Type 'neolith manage {DESK} {TOOLS} --settings deployer -- help' for "
        "usage.\n"
    )


def test_help_lists_what_django_lists(site: Site) -> None:
    ran = manage(site, "help", "--commands", apps=tools(site))
    assert (ran.returncode, ran.stderr) == (0, "")
    listed = set(ran.stdout.split())
    assert {"migrate", "runserver", "testserver", "checkapps"} <= listed
    assert {"makemigrations", "shell", "migrateapps", "echo"} <= listed


def test_django_s_deploy_checks_run(site: Site) -> None:
    """The host is set up and not booted: no database is there, which Boot
    refuses."""
    ran = manage(site, "check", "--deploy")
    assert ran.returncode == 0, ran.stderr
    assert "(security.W" in ran.stderr
    assert not migrated(site)


@pytest.mark.spec("APP-23")
def test_the_migrate_step_s_own_command_and_its_check_run(site: Site) -> None:
    before = manage(site, "migrateapps", "--check")
    assert before.returncode == 1
    assert "neolith.E018" in before.stderr
    assert manage(site, "migrateapps").returncode == 0
    after = manage(site, "migrateapps", "--check")
    assert (after.returncode, after.stderr) == (0, "")


def test_an_app_s_logger_is_as_manage_py_leaves_it(site: Site) -> None:
    """``LOGGING`` is applied once, before the apps load. Applied a second
    time, one that disables existing loggers would silence the app's."""
    site.deployer(
        below="""
        LOGGING = {
            "version": 1,
            "handlers": {"console": {"class": "logging.StreamHandler"}},
            "root": {"handlers": ["console"]},
        }
        """
    )
    ran = manage(site, "logs", apps=tools(site))
    assert (ran.returncode, ran.stderr) == (0, "a line of the app\n")


# Errors that end in a refusal's form.


@pytest.mark.spec("APP-16")
@pytest.mark.parametrize(
    ("apps", "neolith", "below", "refusal"),
    [
        ((DESK,), None, "raise RuntimeError('the module fails')\n", _FAILS),
        ((DESK, DESK), None, "", f"neolith: host: app {DESK} named twice\n"),
        ((DESK,), {"DATABASES": {"default": {}}}, "", _DEFAULT),
        ((DESK, "tests.run_apps.needs"), None, "", "neolith.E004"),
    ],
    ids=["the module", "an app twice", "a default database", "set-up"],
)
def test_a_refusal_of_the_host_is_printed_as_migrate_prints_it(
    site: Site,
    apps: tuple[str, ...],
    neolith: dict[str, Any] | None,
    below: str,
    refusal: str,
) -> None:
    site.deployer(neolith, below=below)
    ran = manage(site, "check", apps=apps)
    assert (ran.returncode, ran.stdout) == (1, "")
    assert ran.stderr == site.migrate(*apps).stderr
    assert refusal in ran.stderr
    assert "--database" not in ran.stderr


@pytest.mark.parametrize(
    ("command", "stderr"),
    [
        ("misconfigured", "neolith: one line\nneolith: and another\n"),
        ("wraps", "neolith: of its own\n"),
        ("mentions", f"{_BLANK}\n"),
    ],
)
def test_no_line_is_added_after_another_error(
    site: Site, command: str, stderr: str
) -> None:
    """One that quotes Django's words is not Django's error either."""
    ran = manage(site, command, apps=tools(site))
    assert (ran.returncode, ran.stdout, ran.stderr) == (1, "", stderr)


def test_no_line_is_added_when_an_app_meets_the_error_as_it_loads(site: Site) -> None:
    """No command ran, so an option of one is no help."""
    apps = tools(
        site, ready="__import__('django.db').db.connections['default'].cursor()"
    )
    ran = manage(site, "check", apps=apps)
    assert (ran.returncode, ran.stdout, ran.stderr) == (1, "", f"{_BLANK}\n")


# A command that expects a ``default`` database.


@pytest.mark.parametrize(
    "command", [["showmigrations"], ["sqlmigrate", "desk", "0001"], ["flush"]]
)
def test_a_command_that_takes_database_is_told_to_name_one(
    site: Site, command: list[str]
) -> None:
    ran = manage(site, *command, *(["--no-input"] if command == ["flush"] else []))
    assert (ran.returncode, ran.stdout) == (1, "")
    assert ran.stderr == f"{_BLANK}\n{_NAME_ONE}\n"


def test_the_line_is_added_for_a_command_that_takes_no_database(site: Site) -> None:
    """``makemigrations --update`` reads ``default``, whatever the app's own
    alias, and nothing on its command line changes that."""
    models = notes(site)
    models.write_text(models.read_text("utf-8").replace("40", "400"), "utf-8")
    ran = manage(site, "makemigrations", "notes", "--update", apps=("notes",))
    assert ran.returncode == 1
    assert ran.stderr == f"{_BLANK}\n{_NAME_ONE}\n"


def test_squashmigrations_reads_default_on_django_5_2_only(site: Site) -> None:
    notes(site)
    ran = manage(
        site, "squashmigrations", "notes", "0001", "--no-input", apps=("notes",)
    )
    squashed = site.root / "notes" / "migrations" / "0001_squashed_0001_initial.py"
    if django.VERSION < (6, 0):
        assert (ran.returncode, ran.stderr) == (1, f"{_BLANK}\n{_NAME_ONE}\n")
        assert not squashed.exists()
    else:
        assert (ran.returncode, ran.stderr) == (0, "")
        assert squashed.exists()


# The commands the host notes say to give ``--database <label>``.
_FIXTURE = '[{"model": "desk.note", "pk": 1, "fields": {"text": "loaded"}}]'


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["dbshell"], "sqlite3 was given"),
        (["dumpdata", "desk"], '"text": "kept"'),
        (["flush", "--no-input"], ""),
        (["inspectdb"], "class DeskNote(models.Model):"),
        (["loaddata", "notes.json"], "Installed 1 object(s)"),
        (["showmigrations", "desk"], "[X] 0001_initial"),
        (["sqlflush"], 'DELETE FROM "desk_note"'),
        (["sqlmigrate", "desk", "0001"], 'CREATE TABLE "desk_note"'),
        # SQLite has no sequence to reset: this holds only that the option is taken.
        (["sqlsequencereset", "desk"], ""),
    ],
    ids=lambda value: value[0] if isinstance(value, list) else "",
)
def test_a_command_works_on_the_app_s_own_database(
    site: Site, command: list[str], expected: str
) -> None:
    assert site.migrate().returncode == 0
    wrote = manage(
        site,
        "shell",
        "-c",
        "from tests.run_apps.desk.models import Note\nNote(text='kept').save()",
    )
    assert wrote.returncode == 0, wrote.stderr
    (site.root / "notes.json").write_text(_FIXTURE, encoding="utf-8")
    # dbshell starts the database's own client, which a machine may not have.
    client = site.root / "sqlite3"
    client.write_text('#!/bin/sh\necho "sqlite3 was given $1"\n', encoding="utf-8")
    client.chmod(0o755)
    env = site.env()
    env["PATH"] = f"{site.root}:{env['PATH']}"
    ran = site.neolith(
        *["manage", DESK, "--settings", "deployer", "--", *command],
        *["--database", "desk"],
        env=env,
    )
    assert ran.returncode == 0, ran.stderr
    assert expected in ran.stdout
