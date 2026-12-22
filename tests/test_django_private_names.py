"""The names Django does not document that neolith relies on, one test for each.

A Django release may rename or remove any of them without notice, and neolith
caps no version (ADR 0012). When one goes, the test here that fails says which
name it was, which module of neolith uses it and what to read again. The names
are those that start with an underscore or are read from a code object, the
undocumented ones neolith overrides, replaces, reads with a default or reads
where an error is caught, so that nothing says so when they go, and the methods
whose bodies it copies or replaces.
"""

from __future__ import annotations

import hashlib
import inspect
import io
import json
import logging
import socketserver
import subprocess
import sys
import types
from collections.abc import Callable, Iterator
from typing import Any, NamedTuple
from wsgiref.headers import Headers

import django
import pytest
from django.apps import AppConfig
from django.apps.registry import Apps
from django.conf import LazySettings, Settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.core.handlers import wsgi
from django.core.servers import basehttp
from django.db import models
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.migrations import Migration, executor, loader
from django.db.migrations.exceptions import NodeNotFoundError
from django.db.migrations.graph import MigrationGraph
from django.http import HttpRequest, HttpResponse, StreamingHttpResponse
from django.test.utils import isolate_apps
from django.urls import include, path
from django.utils.log import log_response
from django.views import View
from django.views.debug import ExceptionReporter

from neolith import _compat, _databases, _serving

SERVER = "django/core/servers/basehttp.py"
WSGIREF = "wsgiref/handlers.py"
LOADER = "django/db/migrations/loader.py"


def _gone(name: str, module: str, read: str) -> str:
    """What a test says when Django no longer has ``name`` as neolith uses it."""
    return (
        f"Django {django.get_version()} no longer has {name} as "
        f"neolith/{module} relies on it: read {read} again, then {module}"
    )


# Settings


def test_settings_wrapped() -> None:
    held = LazySettings()
    held.configure()
    assert held.configured
    _compat.unconfigure(held)
    assert not held.configured, _gone(
        "LazySettings._wrapped", "_compat.py", "django/conf/__init__.py"
    )


def test_settings_module(monkeypatch: pytest.MonkeyPatch) -> None:
    module: Any = types.ModuleType("private_names_settings")
    module.TIME_ZONE = ""  # Django sets the process's time zone to any other
    monkeypatch.setitem(sys.modules, module.__name__, module)
    held = Settings(module.__name__)
    assert getattr(held, "SETTINGS_MODULE", None) == module.__name__, _gone(
        "Settings.SETTINGS_MODULE", "_check.py and host.py", "django/conf/__init__.py"
    )


# Responses and requests


def test_response_resource_closers() -> None:
    class Body:
        def __iter__(self) -> Iterator[bytes]:
            return iter(())

        def close(self) -> None: ...

    body = Body()
    closers = getattr(StreamingHttpResponse(body), "_resource_closers", None)
    told = _gone(
        "HttpResponseBase._resource_closers", "middleware.py", "django/http/response.py"
    )
    # The list the body's closer goes on, and the one close() runs.
    assert closers == [body.close], told
    assert "_resource_closers" in HttpResponse.close.__code__.co_names, told


def test_response_has_been_logged(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.Logger("tests.private_names")
    logger.addHandler(caplog.handler)
    marked: Any = HttpResponse(status=500)
    marked._has_been_logged = True
    log_response("unmarked", response=HttpResponse(status=500), logger=logger)
    log_response("marked", response=marked, logger=logger)
    assert caplog.messages == ["unmarked"], _gone(
        "the response mark _has_been_logged",
        "_endpoint.py",
        "log_response in django/utils/log.py",
    )


def test_request_exception_reporter_filter() -> None:
    request: Any = HttpRequest()
    request.exception_reporter_filter = own = object()
    assert ExceptionReporter(request, None, None, None).filter is own, _gone(
        "the request attribute exception_reporter_filter",
        "_endpoint.py",
        "get_exception_reporter_filter in django/views/debug.py",
    )


# The app registry


@pytest.fixture(scope="module")
def populate_locals() -> dict[str, object]:
    """The local variables of the frame that calls an app's ``ready()``, if
    it runs the code of ``Apps.populate``, with the values they should have
    under ``expected``.
    """
    seen: dict[str, object] = {}

    class Probe(AppConfig):
        path = ""

        def ready(self) -> None:
            frame = inspect.currentframe()
            caller = None if frame is None else frame.f_back
            if caller is not None and caller.f_code is Apps.populate.__code__:
                seen.update(caller.f_locals)

    config = Probe("probe", types.ModuleType("probe"))
    entries = [config]
    registry = Apps(entries)
    seen["expected"] = {
        "self": registry,
        "app_config": config,
        "entry": config,
        "installed_apps": entries,
    }
    return seen


@pytest.mark.parametrize("name", ["self", "app_config", "entry", "installed_apps"])
def test_populate_local(populate_locals: dict[str, Any], name: str) -> None:
    assert populate_locals.get(name) is populate_locals["expected"][name], _gone(
        f"the local variable {name} of Apps.populate",
        "_host.py",
        "Apps.populate in django/apps/registry.py",
    )


def test_import_models_is_called() -> None:
    called: list[str] = []

    class Probe(AppConfig):
        path = ""

        def import_models(self) -> None:
            called.append(self.label)
            super().import_models()

    Apps([Probe("probe", types.ModuleType("probe"))])
    assert called == ["probe"], _gone(
        "AppConfig.import_models, which Apps.populate calls,",
        "_declaration.py",
        "django/apps/registry.py and django/apps/config.py",
    )


# URLs, views and the admin


@pytest.mark.parametrize(
    "name",
    [
        "URLResolver.urlconf_module",
        "URLResolver.url_patterns",
        "URLResolver.pattern",
        "URLPattern.pattern",
        "URLPattern.callback",
    ],
)
def test_url_attribute(name: str) -> None:
    def page(request: HttpRequest) -> HttpResponse:
        return HttpResponse()

    urlconf: Any = types.ModuleType("private_names_urls")
    entry = path("page/", page)
    urlconf.urlpatterns = [entry]
    kind, _, attribute = name.partition(".")
    held = {"URLResolver": path("in/", include(urlconf)), "URLPattern": entry}[kind]
    assert type(held).__name__ == kind
    found = getattr(held, attribute, None)
    expected = {
        "URLResolver.urlconf_module": urlconf,
        "URLResolver.url_patterns": [entry],
        "URLResolver.pattern": "in/",
        "URLPattern.pattern": "page/",
        "URLPattern.callback": page,
    }[name]
    assert (str(found) if attribute == "pattern" else found) == expected, _gone(
        name, "_check_views.py", "django/urls/resolvers.py"
    )


def test_as_view_code() -> None:
    class Page(View): ...

    view: Any = Page.as_view()
    told = _gone(
        "View.as_view.<locals>.view, one code object for every class,",
        "_serving.py",
        "View.as_view in django/views/generic/base.py",
    )
    assert view.__code__ is _serving._AS_VIEW, told
    assert vars(view).get("view_class") is Page, told


# What an admin site with one model registered holds, printed as JSON.
_ADMIN = """
import json

import django
from django.conf import settings

settings.configure(INSTALLED_APPS=["django.contrib.contenttypes"])
django.setup()

from django.contrib.admin import sites
from django.contrib.contenttypes.models import ContentType

site = sites.AdminSite(name="private-names")
site.register(ContentType)
admin = site.get_model_admin(ContentType)
view = admin.get_urls()[0].callback
registry = vars(site).get("_registry")
found = {
    "wrapper": [view.__globals__["__name__"], view.__code__.co_qualname],
    "model_admin": vars(view).get("model_admin") is admin,
    "all_sites": site in getattr(sites, "all_sites", ()),
    "_registry": type(registry) is dict and registry == {ContentType: admin},
    "model": vars(admin).get("model") is ContentType,
}
print(json.dumps(found))
"""


@pytest.fixture(scope="module")
def admin() -> dict[str, Any]:
    # In a process of its own: a test of the admin check needs this one never
    # to have imported the admin.
    ran = subprocess.run(  # noqa: S603
        [sys.executable, "-W", "error", "-c", _ADMIN],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert ran.returncode == 0, ran.stderr
    found: dict[str, Any] = json.loads(ran.stdout)
    return found


def test_admin_view_wrapper(admin: dict[str, Any]) -> None:
    told = _gone(
        ".".join(_serving._ADMIN_VIEW),
        "_serving.py",
        "ModelAdmin.get_urls in django/contrib/admin/options.py",
    )
    assert admin["wrapper"] == list(_serving._ADMIN_VIEW), told
    assert admin["model_admin"], told


@pytest.mark.parametrize(
    ("key", "name"),
    [
        ("all_sites", "django.contrib.admin.sites.all_sites"),
        ("_registry", "AdminSite._registry"),
    ],
)
def test_admin_site(admin: dict[str, Any], key: str, name: str) -> None:
    assert admin[key], _gone(
        name, "_checks.py and _check_views.py", "django/contrib/admin/sites.py"
    )


def test_admin_model(admin: dict[str, Any]) -> None:
    assert admin["model"], _gone(
        "ModelAdmin.model",
        "_serving.py",
        "ModelAdmin.__init__ in django/contrib/admin/options.py",
    )


# Models


@isolate_apps("tests")
def test_field_mti_inherited() -> None:
    class Parent(models.Model):
        target = GenericForeignKey()

        class Meta:
            app_label = "tests"

        def __str__(self) -> str:
            return ""

    class Child(Parent):
        class Meta:
            app_label = "tests"

    found = [
        [getattr(field, "mti_inherited", False) for field in model._meta.private_fields]
        for model in (Parent, Child)
    ]
    assert found == [[False], [True]], _gone(
        "the private field mark mti_inherited",
        "_check_models.py and _check_imports.py",
        "ModelBase.__new__ in django/db/models/base.py",
    )


def test_generic_foreign_key_ct_field() -> None:
    field = GenericForeignKey("kind", "key")
    assert getattr(field, "ct_field", None) == "kind", _gone(
        "GenericForeignKey.ct_field",
        "_check_models.py",
        "django/contrib/contenttypes/fields.py",
    )


def test_many_to_many_db_table() -> None:
    field: Any = models.ManyToManyField("tests.Other", db_table="stated")
    assert vars(field).get("db_table") == "stated", _gone(
        "ManyToManyField.db_table",
        "_checks.py",
        "ManyToManyField.__init__ in django/db/models/fields/related.py",
    )


def test_many_to_many_through() -> None:
    field: Any = models.ManyToManyField("tests.Other", through="tests.Between")
    assert getattr(field.remote_field, "through", None) == "tests.Between", _gone(
        "ManyToManyRel.through",
        "_check_imports.py and _check_models.py",
        "django/db/models/fields/reverse_related.py",
    )


# Migrations and connections


@pytest.mark.parametrize("name", ["migrations_module", "add_external_dependencies"])
def test_loader_method_is_called(name: str) -> None:
    called: list[str] = []

    def noted(self: object, *args: Any) -> Any:  # noqa: ANN401
        called.append(name)
        return getattr(super(probe, self), name)(*args)

    probe: Any = type("Probe", (loader.MigrationLoader,), {name: noted})
    probe(None)
    assert called, _gone(f"MigrationLoader.{name}", "_boot.py", LOADER)


def test_loader_load_disk() -> None:
    kind = loader.MigrationLoader
    assert "load" in inspect.signature(kind).parameters, _gone(
        "the load argument of MigrationLoader", "_boot.py", LOADER
    )
    assert callable(getattr(kind(None, load=False), "load_disk", None)), _gone(
        "MigrationLoader.load_disk", "_boot.py", LOADER
    )


def test_missing_node_origin() -> None:
    graph = MigrationGraph()
    graph.add_node(("probe", "0002"), None)
    migration = Migration("0002", "probe")
    with pytest.raises(NodeNotFoundError) as raised:
        graph.add_dependency(migration, ("probe", "0002"), ("probe", "0001"))
    assert getattr(raised.value, "origin", None) is migration, _gone(
        "NodeNotFoundError.origin",
        "_boot.py",
        "django/db/migrations/exceptions.py and django/db/migrations/graph.py",
    )
    assert getattr(migration, "app_label", None) == "probe", _gone(
        "Migration.app_label", "_boot.py", "django/db/migrations/migration.py"
    )


def test_backend_vendor() -> None:
    assert _databases.is_sqlite("django.db.backends.sqlite3"), _gone(
        "DatabaseWrapper.vendor",
        "_databases.py",
        "django/db/backends/sqlite3/base.py",
    )


@pytest.mark.parametrize(
    ("name", "module"),
    [("connect", "_check.py"), ("get_connection_params", "_boot.py")],
)
def test_connection_method(name: str, module: str) -> None:
    # Read and not run: pytest-django refuses connections in a test like this.
    caller = {"connect": "ensure_connection", "get_connection_params": "connect"}[name]
    told = _gone(
        f"BaseDatabaseWrapper.{name}, which {caller} calls,",
        module,
        "django/db/backends/base/base.py",
    )
    assert callable(vars(BaseDatabaseWrapper).get(name)), told
    source = inspect.getsource(BaseDatabaseWrapper)
    body = source.partition(f"    def {caller}(self):")[2].partition("\n    def ")[0]
    assert f"self.{name}()" in body, told


# The development server


OVERRIDDEN = [
    "set_content_length",
    "cleanup_headers",
    "write",
    "finish_content",
    "close",
]


@pytest.fixture(scope="module")
def served() -> dict[str, object]:
    """What Django's response handler called, and what it held while the body
    was sent, for one response of five bytes.
    """
    kind = getattr(basehttp, "ServerHandler", None)
    assert isinstance(kind, type), _gone("ServerHandler", "_server.py", SERVER)
    seen: dict[str, object] = {}

    def noted(name: str) -> Callable[..., None]:
        def method(self: object, *args: object) -> None:
            seen[name] = True
            getattr(super(probe, self), name)(*args)

        return method

    def log_exception(self: object, exc_info: tuple[Any, BaseException, Any]) -> None:
        # wsgiref logs an error and goes on, which would blame a name for it.
        raise exc_info[1]

    probe: Any = type(
        "Probe",
        (kind,),
        {name: noted(name) for name in OVERRIDDEN} | {"log_exception": log_exception},
    )
    environ = {
        "REQUEST_METHOD": "GET",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "CONTENT_LENGTH": "3",
    }
    handler = probe(io.BytesIO(b"abc"), io.BytesIO(), io.StringIO(), environ)
    handler.request_handler = types.SimpleNamespace(
        server=None, close_connection=False, log_request=lambda *args: None
    )

    def app(environ: object, start_response: Callable[..., object]) -> Iterator[bytes]:
        # No Content-Length, so the handler tries to state one itself.
        start_response("200 OK", [("X-Probe", "5")])
        yield b"hello"
        for name in ("status", "headers", "bytes_sent"):
            seen[name] = getattr(handler, name, None)

    handler.run(app)
    return seen


@pytest.mark.parametrize("name", OVERRIDDEN)
def test_server_handler_method_is_called(served: dict[str, object], name: str) -> None:
    assert name in served, _gone(
        f"ServerHandler.{name}", "_server.py", f"{SERVER} and {WSGIREF}"
    )


@pytest.mark.parametrize(
    ("name", "kind", "text"),
    [
        ("status", str, "200 OK"),
        ("headers", Headers, "X-Probe: 5"),
        ("bytes_sent", int, "5"),
    ],
)
def test_server_handler_attribute(
    served: dict[str, object], name: str, kind: type, text: str
) -> None:
    told = _gone(f"ServerHandler.{name}", "_server.py", WSGIREF)
    assert isinstance(served.get(name), kind), told
    assert text in str(served[name]), told


def test_limited_stream_limit() -> None:
    kind: Any = getattr(basehttp, "ServerHandler", None)
    assert callable(kind), _gone("ServerHandler", "_server.py", SERVER)
    environ = {"REQUEST_METHOD": "POST", "CONTENT_LENGTH": "3"}
    handler = kind(io.BytesIO(b"abcdef"), io.BytesIO(), io.StringIO(), environ)
    stream = handler.get_stdin()
    told = _gone(
        "LimitedStream.limit",
        "_server.py",
        f"{SERVER} and django/core/handlers/wsgi.py",
    )
    assert isinstance(stream, getattr(wsgi, "LimitedStream", ())), told
    assert getattr(stream, "limit", None) == 3, told


@pytest.mark.parametrize(
    "name",
    [
        "setup",
        "handle_one_request",
        "parse_request",
        "get_environ",
        "get_stderr",
        "finish",
    ],
)
def test_request_handler_method(name: str) -> None:
    handler = getattr(basehttp, "WSGIRequestHandler", None)
    assert callable(getattr(handler, name, None)), _gone(
        f"WSGIRequestHandler.{name}",
        "_server.py",
        f"{SERVER} and wsgiref/simple_server.py",
    )


def test_disable_nagle_algorithm() -> None:
    handler = getattr(basehttp, "WSGIRequestHandler", None)
    told = _gone(
        "WSGIRequestHandler.disable_nagle_algorithm, which setup reads,",
        "_server.py",
        "StreamRequestHandler in socketserver.py",
    )
    assert getattr(handler, "disable_nagle_algorithm", None) is False, told
    setup = socketserver.StreamRequestHandler.setup
    assert "disable_nagle_algorithm" in setup.__code__.co_names, told


def test_threaded_server() -> None:
    told = _gone("ThreadedWSGIServer", "_server.py", SERVER)
    kind: Any = getattr(basehttp, "ThreadedWSGIServer", None)
    bases = getattr(kind, "__mro__", ())
    # Django's response handler keeps a connection only under this mixin.
    assert socketserver.ThreadingMixIn in bases, told
    # Declared by a parent, WSGIServer: this class passes on what it is given.
    taken = [inspect.signature(base.__init__).parameters for base in bases]
    assert any("ipv6" in parameters for parameters in taken), _gone(
        "the ipv6 argument of ThreadedWSGIServer", "_server.py", SERVER
    )
    server: Any = kind(
        ("127.0.0.1", 0),
        socketserver.BaseRequestHandler,
        ipv6=False,
        bind_and_activate=False,
    )
    server.server_close()
    assert callable(getattr(server, "get_app", None)), told
    assert callable(getattr(server, "set_app", None)), told


# Methods whose bodies neolith copies or replaces


class Copied(NamedTuple):
    """A method of Django's, where neolith has its own version of it, and the
    SHA-256 of Django's source that version was made from, by series.
    """

    home: types.ModuleType
    module: str
    file: str
    digests: dict[str, str]


COPIED = {
    "WSGIRequestHandler.handle_one_request": Copied(
        basehttp,
        "_server.py (_Handler._handle_one_request)",
        SERVER,
        # The two differ in the layout of the docstring alone.
        {
            "5.2": "5c6633eaf066011d12b29417847686a89698085c06b014a7969eb5e706288c77",
            "6.1": "3ceaf51e5fc58aaa2470519bb00d16fbbcfd24de5706777c6bde472bd6def59e",
        },
    ),
    "ServerHandler.close": Copied(
        basehttp,
        "_server.py (_ServerHandler.close)",
        SERVER,
        {
            "5.2": "d5a82385eb597ccf845af29d0ca634f4cd1d97cb4691185baf5eea0d45e82148",
            "6.1": "d5a82385eb597ccf845af29d0ca634f4cd1d97cb4691185baf5eea0d45e82148",
        },
    ),
    "MigrationExecutor.__init__": Copied(
        executor,
        "_boot.py (_Executor.__init__)",
        "django/db/migrations/executor.py",
        {
            "5.2": "0f5c2bd6e4c2aac820bead853beee5fd8b9adb6afaf6cb6b22422db913f76bcd",
            "6.1": "0f5c2bd6e4c2aac820bead853beee5fd8b9adb6afaf6cb6b22422db913f76bcd",
        },
    ),
    "MigrationLoader.check_consistent_history": Copied(
        loader,
        "_boot.py (_inconsistency) and _compat.py (all_replaced_applied)",
        LOADER,
        # 6.0 moved the check of a squashed migration to all_replaced_applied.
        {
            "5.2": "0ce2f2653966e1f4bfbd086aaa8d3bd32baab7df00d21910d540050d1c9f0c2e",
            "6.1": "f643568454aac7c41f01e41659a2b12a44500b7f5f7d1790921228ffa46e6092",
        },
    ),
}


@pytest.mark.parametrize("name", COPIED)
def test_copied_method(name: str) -> None:
    copied = COPIED[name]
    series = "{}.{}".format(*django.VERSION)
    # A series not recorded yet is held to the newest one that is.
    expected = copied.digests.get(series, copied.digests["6.1"])
    method: Any = copied.home
    for part in name.split("."):
        method = getattr(method, part, None)
    assert callable(method), _gone(name, copied.module, copied.file)
    source = inspect.getsource(method)
    found = hashlib.sha256(source.encode()).hexdigest()
    assert found == expected, (
        f"Django {django.get_version()} changed {name}, which neolith/"
        f"{copied.module} has its own version of: read it again in {copied.file}, "
        f"carry over what changed, then record {found} for {series}. "
        f"It is now:\n{source}"
    )
