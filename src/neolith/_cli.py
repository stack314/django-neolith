"""The ``neolith`` command line: ``neolith run``, ``neolith migrate``,
``neolith check`` and ``neolith manage`` (spec 05; ADR 0022 Decisions 9 to 12;
ADR 0030 Decision 7; ADR 0041 Decisions 3 to 5).

::

    neolith run <app> [<app> ...] --settings <module> [--bind <host>:<port>]
    neolith migrate <app> [<app> ...] --settings <module>
    neolith check <app> [<app> ...] --settings <module>
    neolith manage <app> [<app> ...] --settings <module> -- <command> [<arg> ...]
    neolith --version

Each ``<app>`` is the import path of an app package. ``--settings`` names
the deployer's module: it holds the deployer's names, ``NEOLITH`` among
them, and neither calls ``build_settings`` nor reads a setting.
``DJANGO_SETTINGS_MODULE`` is not read: it names a whole settings module,
which this module is not. The host is closed: it has no ``default``
database, so it hosts declared apps only, and a battery with tables is
refused.

The set-up is the one every entry that takes a host's apps and its
deployer's module shares (``neolith._entry``; ADR 0041 Decision 1).

The phases run in order, and a phase that refuses stops the host before the
next: the module is imported; the builder runs Declare, Resolve and
Configure; Django's settings are configured and its apps loaded, which sets
the host up; ``neolith run`` builds a handler, which boots, and only then
binds its address and serves until a signal, then drains;
``neolith migrate`` runs the ``migrateapps`` command. Each refusal is
printed as ``neolith: <line>`` on standard error, with status 1. A mistake
in the arguments prints usage with status 2.

``neolith check`` first reads ``[tool.neolith]`` (status 2 on a mistake),
then builds and sets the host up with every new database connection
refused (``neolith._check.guarded``), so an app that queries while it loads
is refused with that as the cause; then it runs the ``checkapps`` command,
which exits with the check's status.

``neolith manage`` hands what follows the ``--`` to Django's own dispatcher,
the function a project's ``manage.py`` calls, once the settings are
configured. The dispatcher loads the apps, and the output and the exit status
are the command's. No handler is built, so the host does not boot. Four
commands and two options are not passed on; they are refused as a mistake in
the arguments, before the deployer's module is imported.
"""

import argparse
import ipaddress
import logging
import os
import re
import socket
import sys
import traceback
from collections.abc import Sequence
from typing import Any, Final

from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import CommandError, CommandParser

from neolith import __version__, _entry, _naming

__all__ = ["main", "parse_bind"]

_DEFAULT_BIND: Final = "127.0.0.1:8000"
_PORT: Final = re.compile(r"0|[1-9][0-9]{0,4}")
_LABEL: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
# A label that a URL parser or the C resolver reads as a number (WHATWG
# "ends in a number"), such as 1 or 0x7f.
_NUMBER: Final = re.compile(r"[0-9]+|0[xX][0-9A-Fa-f]*")
_SETTINGS: Final = "DJANGO_SETTINGS_MODULE"
_SHOWN: Final = 300

# What neolith manage keeps back, and what to run instead (ADR 0041 Decision 4).
_DEVELOPMENT: Final = "neolith run is the development server"
_KEPT_BACK: Final = {
    "migrate": (
        "the migrate step is neolith migrate <app> [<app> ...] --settings <module>"
    ),
    "runserver": _DEVELOPMENT,
    "testserver": _DEVELOPMENT,
    "checkapps": (
        "the boundary check is neolith check <app> [<app> ...] --settings <module>"
    ),
}
_NO_COMMAND: Final = (
    "expected --, then a command, as neolith manage <app> [<app> ...] --settings "
    "<module> -- <command>"
)
_NO_DEFAULT: Final = (
    "this host has no default database; where the command takes --database, name "
    "the app's own, as --database <label>"
)


def parse_bind(text: str) -> tuple[str, int, bool]:
    """Read ``--bind``: the host, the port, and whether the host is IPv6.

    The host is an IPv4 address in dotted decimal, a host name of RFC 1123
    labels whose last label is not a number and which the C resolver does
    not read as an IPv4 address in another spelling (``0x7f000001``), or an
    IPv6 address in brackets with no zone.
    The port is 0 to 65535 in decimal with no leading zero; 0 lets the
    system choose.

    Raises:
        ValueError: ``text`` is outside that form.
    """
    refused = ValueError(
        f"--bind: expected <host>:<port>, such as {_DEFAULT_BIND} or [::1]:8000, "
        f"got {_shown(text)!r}"
    )
    if text.startswith("["):
        host, closing, rest = text[1:].partition("]")
        if not closing or not rest.startswith(":"):
            raise refused
        port, ipv6 = rest[1:], True
        if "%" in host:
            raise refused
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise refused from None
    else:
        host, colon, port = text.rpartition(":")
        ipv6 = False
        if not colon or not _host_name_or_ipv4(host):
            raise refused
    if not _PORT.fullmatch(port) or int(port) > 65535:
        raise refused
    return host, int(port), ipv6


def _host_name_or_ipv4(host: str) -> bool:
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        pass
    else:
        return True
    labels = host.split(".")
    if (
        len(host) > 253
        or not all(_LABEL.fullmatch(label) for label in labels)
        or _NUMBER.fullmatch(labels[-1])
    ):
        return False
    try:
        socket.inet_aton(host)
    except OSError:
        return True
    return False


def _shown(text: str) -> str:
    return text if len(text) <= _SHOWN else f"{text[:_SHOWN]}..."


def _bind(text: str) -> tuple[str, int, bool]:
    try:
        return parse_bind(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


class _Once(argparse.Action):
    """An option that may be given once."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,  # noqa: ANN401
        option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest, None) is not None:
            parser.error(f"{option_string} is given twice")
        setattr(namespace, self.dest, values)


def _parsers() -> tuple[argparse.ArgumentParser, argparse.ArgumentParser]:
    """The command line's parser, and that of ``neolith manage`` in it."""
    parser = argparse.ArgumentParser(
        prog="neolith",
        description="Host neolith apps from their declarations.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="print the installed version and exit",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    run = commands.add_parser(
        "run",
        help="boot the named apps in one host and serve them",
        description=(
            "Boot the named apps in one host and serve them over HTTP with "
            "Django's development server, which is not for production. On "
            "SIGINT or SIGTERM, stop taking requests and give each request in "
            "flight until the request deadline, or 30 seconds when there is "
            "none; a second signal stops at once."
        ),
        allow_abbrev=False,
    )
    migrate = commands.add_parser(
        "migrate",
        help="apply each named app's migrations to its own database",
        description="Apply each named app's migrations to the app's own database.",
        allow_abbrev=False,
    )
    check = commands.add_parser(
        "check",
        help="report what the named apps do across an app boundary",
        description=(
            "Set the named apps up in one host, run the host's checks that "
            "read no database, and report what each app's code and models do "
            "across an app boundary, with no database connection. Exit 1 "
            "when the host refuses, an enforced app has an error finding or "
            "an app listed as report-only has none, and 2 for a mistake in "
            "the arguments or in [tool.neolith] of pyproject.toml, or an error "
            "of the check itself."
        ),
        allow_abbrev=False,
    )
    manage = commands.add_parser(
        "manage",
        help="run a Django command in a host of the named apps",
        usage=("%(prog)s [-h] --settings module app [app ...] -- command [arg ...]"),
        description=(
            "Set the named apps up in one host and run a command of Django or "
            "of an app in it, as manage.py does in a project. The command and "
            "its arguments follow a --, and its output and exit status are its "
            "own. Not passed on: the commands migrate, runserver, testserver "
            "and checkapps, and the options --settings and --pythonpath. A "
            "command that takes --database is given the app's label there: the "
            "host has no default database."
        ),
        allow_abbrev=False,
    )
    for command in (run, migrate, check, manage):
        command.add_argument(
            "apps", nargs="+", metavar="app", help="the import path of an app package"
        )
        command.add_argument(
            "--settings",
            action=_Once,
            required=True,
            metavar="module",
            help="the module that holds the deployer's settings",
        )
    run.add_argument(
        "--bind",
        action=_Once,
        type=_bind,
        metavar="host:port",
        help=f"the address to serve on (default {_DEFAULT_BIND})",
    )
    return parser, manage


def _parse(argv: Sequence[str]) -> tuple[argparse.Namespace, list[str]]:
    """Read the command line: its arguments, and what ``neolith manage``
    passes on, which is empty for every other command. A mistake prints usage
    and exits with status 2.
    """
    parser, manage = _parsers()
    own, passed = list(argv), []
    if own[:1] == ["manage"]:
        if "--" in own:
            at = own.index("--")
            own, passed = own[:at], own[at + 1 :]
        elif not {"-h", "--help"}.intersection(own):
            # Said before the rest is judged: the parser would take the
            # command for an app, or its options for unknown ones.
            manage.error(_NO_COMMAND)
    arguments = parser.parse_args(own)
    if arguments.command == "manage":
        if not passed:
            manage.error(_NO_COMMAND)
        refused = _not_passed_on(passed)
        if refused is not None:
            manage.error(refused)
    return arguments, passed


def _not_passed_on(passed: Sequence[str]) -> str | None:
    """Why ``passed``, a command's name and its arguments, is not handed to
    Django, or None when it is.
    """
    name, *rest = passed
    if name in _KEPT_BACK:
        return f"{name} is not passed on; {_KEPT_BACK[name]}"
    # The parse of ManagementUtility.execute, so that the two options are
    # found where Django would act on them. An abbreviation is not found: only
    # the command's own parser knows one from an option of the command.
    parser = CommandParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--settings")
    parser.add_argument("--pythonpath")
    parser.add_argument("args", nargs="*")
    try:
        options, _ = parser.parse_known_args(rest)
    except CommandError:
        # An option with no value. Django goes on here too, and the command's
        # own parser refuses it.
        return None
    if options.settings is not None:
        return (
            "--settings after -- is not passed on; the host is the one named "
            "before the --"
        )
    if options.pythonpath is not None:
        return (
            "--pythonpath after -- is not passed on; Django would add it to "
            "sys.path only after the host is built"
        )
    return None


class _HostLog(logging.Handler):
    """The host's log under the command line: each line printed as
    ``neolith: <line>``, a warning's as ``neolith: warning: <line>``, with a
    record's traceback after it. ``printed`` holds the lines of the errors
    printed, so a refusal the host logged before raising it is printed once.
    """

    def __init__(self) -> None:
        super().__init__()
        self.printed: set[str] = set()

    def emit(self, record: logging.LogRecord) -> None:
        from neolith._check import say

        try:
            warning = record.levelno < logging.ERROR
            for line in record.getMessage().splitlines():
                if warning:
                    say(sys.stderr, f"neolith: warning: {line}")
                else:
                    self.printed.add(line)
                    say(sys.stderr, f"neolith: {line}")
            if record.exc_info:
                say(
                    sys.stderr,
                    "".join(traceback.format_exception(*record.exc_info)).rstrip(),
                )
        except Exception:
            self.handleError(record)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the ``neolith`` command line; return the exit status."""
    arguments, passed = _parse(sys.argv[1:] if argv is None else argv)
    # A standard stream that is closed is None in Python; nothing the host
    # prints may stop it.
    for stream in ("stdout", "stderr"):
        if getattr(sys, stream) is None:
            setattr(sys, stream, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
    os.environ.pop(_SETTINGS, None)
    # The modules named on the command line are found from the working
    # directory, as python -m finds them, whichever way the script started.
    here = os.getcwd()
    if "" not in sys.path and here not in sys.path:
        sys.path.insert(0, here)
    log = _HostLog()
    logging.getLogger("neolith.host").addHandler(log)
    try:
        if arguments.command == "run":
            return _run(arguments)
        if arguments.command == "check":
            return _check(arguments)
        if arguments.command == "manage":
            return _manage(arguments, passed)
        return _migrate(arguments)
    except (ImproperlyConfigured, CommandError) as refusal:
        from django.apps import apps

        if (
            arguments.command == "manage"
            and isinstance(refusal, CommandError)
            and apps.ready
        ):
            # A command raised it: Django lets it out for --traceback only.
            raise
        _report(refusal, log.printed)
        return 1


def _report(refusal: BaseException, printed: set[str]) -> None:
    from neolith._check import say

    for line in _naming.text(refusal, None).splitlines() or [
        _naming.type_name(refusal)
    ]:
        if line and line not in printed:
            say(sys.stderr, f"neolith: {line}")


def _cause(error: BaseException) -> str:
    return _naming.cause(error, _SHOWN + 3)


def _migrate(arguments: argparse.Namespace) -> int:
    from django.core.management import call_command

    _entry.set_up(arguments.settings, arguments.apps, serving=False)
    call_command("migrateapps", stdout=sys.stdout, stderr=sys.stderr)
    return 0


def _check(arguments: argparse.Namespace) -> int:
    from django.core.management import call_command

    from neolith import _check

    problems = _check.read_config()[1]
    for problem in problems:
        _check.say(sys.stderr, f"neolith: {problem}")
    if problems:
        return 2
    with _check.guarded(), _check.deployer(arguments.settings):
        _entry.set_up(arguments.settings, arguments.apps, serving=False, checking=True)
        # The command exits with the check's status itself when it is not 0.
        call_command("checkapps", stdout=sys.stdout, stderr=sys.stderr)
    return 0


def _manage(arguments: argparse.Namespace, passed: Sequence[str]) -> int:
    from django.apps import apps
    from django.core.management import execute_from_command_line

    _entry.configure(arguments.settings, arguments.apps)
    # Django shows this in its usage and its hints, so that they can be typed.
    shown = " ".join(
        ["neolith manage", *arguments.apps, "--settings", arguments.settings, "--"]
    )
    try:
        execute_from_command_line([shown, *passed])
    except ImproperlyConfigured as error:
        # Until the apps are ready no command has run.
        if apps.ready and _is_blank_default(error):
            raise ImproperlyConfigured(f"{error}\n{_NO_DEFAULT}") from error
        raise
    return 0


def _is_blank_default(error: ImproperlyConfigured) -> bool:
    """Whether Django's dummy database backend raised ``error``. In a host
    named by its apps only ``default`` has that backend: the builder refuses
    it for any other alias.
    """
    from django.db.backends.dummy import base

    at = error.__traceback__
    while at is not None and at.tb_next is not None:
        at = at.tb_next
    return at is not None and at.tb_frame.f_code is base.complain.__code__


def _run(arguments: argparse.Namespace) -> int:
    from django.core.handlers.wsgi import WSGIHandler

    from neolith import _host, _server

    host, port, ipv6 = arguments.bind or parse_bind(_DEFAULT_BIND)
    _entry.set_up(arguments.settings, arguments.apps, serving=True)
    handler = WSGIHandler()
    shown = f"[{host}]" if ipv6 else host
    try:
        server = _server.listen(host, port, ipv6=ipv6)
    except OSError as error:
        raise ImproperlyConfigured(
            f"--bind {shown}:{port}: cannot listen: {_cause(error)}"
        ) from error
    server.set_app(handler)
    current = _host._current()
    bound = _server.drain_bound(current.request_deadline if current else None)
    serving = (
        f"serving {', '.join(arguments.apps)} at http://{shown}:{server.server_port}/ "
        "with Django's development server, which is not for production"
    )
    return _server.serve(server, bound, sys.stdout, sys.stderr, serving)
