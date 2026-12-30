"""The set-up of a host named by its apps, which every entry that takes them
shares, and the application of a server process (ADR 0041 Decisions 1 and 2).

A host is named by two things: the import paths of its apps, and the
deployer's module, which holds the deployer's names, ``NEOLITH`` among them,
and neither calls ``build_settings`` nor reads a setting. ``neolith run``,
``neolith migrate``, ``neolith check`` and ``neolith manage`` take both from
their arguments; ``neolith.wsgi`` and ``neolith.asgi`` take them from
``NEOLITH_APPS`` and ``NEOLITH_SETTINGS``. ``set_up`` builds the same host for
each: it imports the module, runs the builder for a closed host, configures
Django's settings and loads the apps. ``neolith manage`` calls ``configure``,
which stops before the apps, because the dispatcher it hands its command to
loads them itself.

``application`` is what the two server modules bind. In order, it raises a
failure kept from an earlier import; it refuses an import from a module of a
host that is being built; it judges the environment and Django's settings, and
what those refuse is not kept, since nothing was built; then it
builds the host, or uses the one an earlier import built, and builds the
handler, which boots. A failure from the import of the deployer's module on,
a refusal or any other error, is kept: Django's settings may be configured
and its apps half loaded by then, so a second build would hide the first
failure behind another.

Boot reads the schema on a thread of its own, which the importing thread
waits for while it holds the lock below and Python's lock of the module it
imports. An import of a server module on the reading thread, such as by a
migration, would wait for either for good, so it is refused before it waits:
``application`` judges it before it takes the lock, and a server module that
is still being imported refuses it itself (``_Building``).

The server modules leave ``sys.path`` and the host's log as they find them.

State the module owns (CONTRIBUTING K6): the host the server modules built in
this process, as the values of its two variables, the first failure of that
build, and whether a build runs, behind one lock.
"""

import importlib
import os
import re
import sys
import threading
from collections.abc import Callable, Sequence
from importlib.machinery import ModuleSpec
from types import ModuleType
from typing import Any, Final

import django
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from neolith import _configure, _naming, _reading, host

__all__ = ["application", "building", "configure", "set_up"]

_DJANGO: Final = "DJANGO_SETTINGS_MODULE"
_UNSET: Final = "neolith._unset"
_APPS: Final = "NEOLITH_APPS"
_SETTINGS: Final = "NEOLITH_SETTINGS"
# Import paths separated by single commas, with no space and no empty entry;
# the builder judges each path.
_PATHS: Final = re.compile(r"[^\s,]+(?:,[^\s,]+)*")
_SHOWN: Final = 300

# Reentrant, so that an app that imports a server module while the host is
# built is refused by the rows below instead of waiting for itself.
_LOCK: Final = threading.RLock()
_hosted: tuple[str, str] | None = None
_failed: BaseException | None = None
# Whether a server module's build runs, which the thread that reads the
# schema asks without the lock.
_builds = False


class _Building(ModuleType):
    """A server module while its import runs.

    A second import of the module waits for Python's lock of it, which the
    importing thread holds until its host has booted. Python first reads the
    module's ``__spec__``, and of that ``_initializing``, which says whether
    the import still runs. On the thread that reads the schema the first read
    gives an ``_Asked``, which refuses the second. Python reads that flag for
    other ends too, to word the error for a missing attribute and, from 3.14
    on, for ``__annotations__``; those take the spec from the module's
    namespace, where it stays Python's own. Every other thread waits, as for
    any module.
    """

    def __getattribute__(self, name: str) -> Any:  # noqa: ANN401
        found = super().__getattribute__(name)
        if name == "__spec__" and type(found) is ModuleSpec and _reading.here():
            return _Asked(found)
        return found


class _Asked(ModuleSpec):
    """``spec`` for the thread that reads the schema: the same attributes, with
    ``_initializing`` refused while it says that the import runs. A server
    module that something other than an import runs never says so, and an import
    of it does not wait. Python 3.12 drops the refusal in an ``import``
    statement and goes on without waiting; Boot reports it all the same
    (``_reading.keep``).
    """

    def __init__(self, spec: ModuleSpec) -> None:
        self.__dict__ = spec.__dict__  # safe read: a spec of Python's own class

    def __getattribute__(self, name: str) -> Any:  # noqa: ANN401
        found = super().__getattribute__(name)
        if name == "_initializing" and found:
            _refuse_reader()
        return found


def building(name: str) -> None:
    """Make the server module ``name`` refuse the thread that reads the schema
    until ``application`` has ended. The module calls this before anything else
    it does: an import that waits already cannot be refused.
    """
    _reclass(name, ModuleType, _Building)


def _reclass(name: str, was: type[ModuleType], to: type[ModuleType]) -> None:
    module = sys.modules.get(name)
    if module is not None and type(module) is was:
        module.__class__ = to


def application[Handler](name: str, handler: Callable[[], Handler]) -> Handler:
    """Build ``handler``, for the server module ``name``, for the host that
    ``NEOLITH_APPS`` and ``NEOLITH_SETTINGS`` name, building that host first
    when no earlier import of a server module in this process did.

    Raises:
        ImproperlyConfigured: The environment or Django's settings are
            refused, or a phase of the build refuses the host.
        BaseException: Any other error that ended the build. It and a
            build's refusal are raised again by every later call.
    """
    _refuse_reader()
    with _LOCK:
        # Code of the host that is being built may run a server module again;
        # the module whose import builds the host still refuses the reader.
        nested = _builds
        try:
            return _application(handler)
        finally:
            if not nested:
                _reclass(name, _Building, ModuleType)


def _application[Handler](handler: Callable[[], Handler]) -> Handler:
    global _builds, _failed, _hosted
    if _failed is not None:
        raise _failed
    _refuse_nested()
    named = _named()
    _refuse_configured(named)
    _builds = True
    try:
        if _hosted is None:
            apps, module = named
            set_up(module, apps.split(","), serving=True)
        built = handler()
    except BaseException as error:
        _failed = error
        raise
    finally:
        _builds = False
    _hosted = named
    return built


def _refuse_reader() -> None:
    """Refuse an import on the thread that reads the schema, before it waits for
    the thread that waits for it. Settings exist by then, so the rows for the
    variables and for configured settings judge it; no lock is needed, since no
    host is hosted before its Boot has ended. Boot reports the refusal of a
    server module's own build even when the code that met it caught it.
    """
    if not _reading.here():
        return
    try:
        _refuse_configured(_named())
    except ImproperlyConfigured as error:
        if _builds:
            _reading.keep(error)
        raise


def _refuse_nested() -> None:
    """Refuse an import from the deployer's module or an app's declaration.
    ``set_up`` holds ``DJANGO_SETTINGS_MODULE`` at a value of its own while it
    reads them, so the row for that variable would blame the deployer.
    """
    if os.environ.get(_DJANGO) == _UNSET:
        raise ImproperlyConfigured(
            "host: neolith.wsgi and neolith.asgi cannot be imported while a host is "
            "built; a module of that host imports one"
        )


def _named() -> tuple[str, str]:
    """The values of ``NEOLITH_APPS`` and ``NEOLITH_SETTINGS``, as written.
    An empty variable counts as not set, as Django counts its own.
    """
    apps = os.environ.get(_APPS, "")
    module = os.environ.get(_SETTINGS, "")
    problems: list[str] = []
    if not apps:
        problems.append(
            f"host: {_APPS} is not set; it names the hosted apps, as "
            "<pkg>.<app>,<pkg>.<app>"
        )
    elif not _PATHS.fullmatch(apps):
        problems.append(
            f"{_APPS}: expected the import paths of app packages, separated by "
            "commas, with no space and no empty entry"
        )
    if not module:
        problems.append(
            f"host: {_SETTINGS} is not set; it names the module that holds the "
            "deployer's settings"
        )
    if os.environ.get(_DJANGO):
        problems.append(
            f"host: {_DJANGO} is set too; a server process is given a settings "
            f"module, or {_APPS} and {_SETTINGS}, not both"
        )
    if problems:
        raise ImproperlyConfigured("\n".join(problems))
    return apps, module


def _refuse_configured(named: tuple[str, str]) -> None:
    """Refuse a process whose settings something else configured, or that
    hosts the apps of other values.
    """
    if _hosted is None:
        if settings.configured:
            raise ImproperlyConfigured(
                "host: Django's settings are already configured; neolith.wsgi and "
                "neolith.asgi build the host themselves"
            )
    elif named != _hosted:
        apps, module = _hosted
        raise ImproperlyConfigured(
            f"host: this process already hosts {_shown(apps)} from "
            f"{_shown(module)}; a process hosts one set of apps"
        )


def configure(name: str, apps: Sequence[str]) -> None:
    """Import the deployer's module ``name``, build the settings of a closed
    host of ``apps`` and configure Django with them.
    """
    # Until settings exist, a read of a setting imports this module, which
    # raises: Django's own advice, to set DJANGO_SETTINGS_MODULE, does not
    # apply here.
    os.environ[_DJANGO] = _UNSET
    try:
        built = _built(name, list(apps))
    finally:
        os.environ.pop(_DJANGO, None)
    settings.configure(**built)


def set_up(
    name: str, apps: Sequence[str], *, serving: bool, checking: bool = False
) -> None:
    """Configure Django for a closed host, as ``configure`` does, and load its
    apps. When ``checking``, an error other than a refusal while the apps
    load, such as the check's refusal of a database connection, is a refusal
    that names it as the cause.
    """
    configure(name, apps)
    if not checking:
        django.setup(set_prefix=not serving)
        return
    try:
        django.setup(set_prefix=False)
    except ImproperlyConfigured:
        raise
    except Exception as error:
        raise ImproperlyConfigured(
            f"host: the apps cannot be loaded: {_cause(error)}"
        ) from error


def _built(name: str, apps: list[str]) -> dict[str, Any]:
    """Import the deployer's module ``name`` and build the settings."""
    with host._deployer_import(name):
        try:
            module = importlib.import_module(name)
            # A lazily imported module runs its code as it is read, so it is
            # read here, where every guard of the import holds.
            names = _naming.module_dict(module)
        except _configure.EarlyRead as error:
            raise ImproperlyConfigured(
                f"settings: {_shown(name)} reads Django settings at import; it "
                "holds the deployer's names, which are read before settings exist"
            ) from error
        except ImproperlyConfigured as error:
            if error is host._refused:
                raise
            raise ImproperlyConfigured(
                f"settings: {_shown(name)} cannot be imported: {_cause(error)}"
            ) from error
        except Exception as error:
            raise ImproperlyConfigured(
                f"settings: {_shown(name)} cannot be imported: {_cause(error)}"
            ) from error
    if settings.configured:
        raise ImproperlyConfigured(
            f"settings: {_shown(name)} configured Django's settings while it was "
            "imported; it holds the deployer's names, which are read before "
            "settings exist"
        )
    if names is None:
        raise ImproperlyConfigured(
            f"settings: {_shown(name)} is a {_naming.type_name(module)}, not a module"
        )
    return host._build(apps, names, closed=True)


def _shown(text: str) -> str:
    return text if len(text) <= _SHOWN else f"{text[:_SHOWN]}..."


def _cause(error: BaseException) -> str:
    return _naming.cause(error, _SHOWN + 3)
