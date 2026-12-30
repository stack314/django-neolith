# Django host notes

These notes are django-neolith's implementation documentation, not part of any decision. They record how the host meets the request-root rules of [ADR 0017](adr/0017-call-context-explicit-at-the-action-ambient-for-propagation.md) Decision 4 on Django 5.2, and how it serves and makes calls over HTTP under [ADR 0011](adr/0011-the-host-serves-contract-endpoints-itself.md), [ADR 0014](adr/0014-pluggable-connector-transports.md), [ADR 0027](adr/0027-a-caller-backend-names-the-calling-app-over-http.md) and [ADR 0028](adr/0028-the-http-transport-uses-the-standard-library-only.md), with the edge cases found in review. [Serving in production](#serving-in-production) and [Django's commands](#djangos-commands) show how a host named by its apps is served and managed ([ADR 0041](adr/0041-a-host-named-by-its-apps-is-served-and-managed-without-a-settings-module.md)). Where these notes and a record differ, the record governs. [Limits](site/limits.md) lists what the host does not do, one line per limit.

**Databases.** The test suite runs on SQLite, and its tests of the data path (one alias per app, the router, the migrate step, Boot's checks and the example apps) also run on PostgreSQL 17; no other database is tested.

## Request roots

The conformance cases at the end of this section are in the test plan of roadmap step 4 (#11).

**Middleware.** The host ships two middleware classes. Both are sync- and async-capable, and Django runs each in the mode of the handler inside it: under ASGI that is async, unless a sync-only middleware follows in `MIDDLEWARE`, in which case Django runs them in sync mode behind `sync_to_async` (`core/handlers/base.py`, `load_middleware`). They behave the same in both modes. A class that is missing or out of order stops the host at startup (K2); [ADR 0022](adr/0022-the-app-host-builds-settings-and-checks-before-it-serves.md) puts that check at set-up and in each class's constructor.
- **The root middleware** is placed outermost, and listed once: its constructor also resolves the other entries, which Django has already imported, and refuses the class under a second path. It opens the root when the request starts and keeps a reference to it; a request that arrives while the host is not set up is refused. Closing always goes through that reference, because on ASGI the middleware runs inside a task with its own copy of the context, so nothing outside it could find the root through the variable.
- **The principal middleware** is listed once in every host, after the root middleware, with or without principal backends ([ADR 0023](adr/0023-a-request-principal-comes-from-ordered-backends.md) Decision 6); with none it does nothing per request. With the Django-user backend it follows `SessionMiddleware` and `AuthenticationMiddleware`, which that backend checks when set-up builds it; its response phase therefore runs before `SessionMiddleware`'s, and the streamed-body case below relies on that. With any backend, Django's `UpdateCacheMiddleware` comes before it, which set-up (`neolith.E020`) and its constructor check, so the cache keys a response on the `Vary` it writes. `cache_page` is the one cache the host cannot check or reach: it stores a response at the view, before any middleware's response phase adds to `Vary` (ADR 0023 Decision 6). A view under `cache_page` whose page the principal may shape therefore adds the backends' declared request inputs itself, with `neolith.principals.vary_on_principal` directly inside `cache_page`, or is not cached there; otherwise one user's page can be served to another.
- **A view under `cache_page`** states in its decorators whether its page may be shared ([ADR 0042](adr/0042-a-cached-view-asks-for-the-principals-request-inputs-itself.md)). The host does not guard it, and `neolith check` reports nothing about it.
  - **With the decorator**, as `cache_page(60)(vary_on_principal(view))`, every response of the view has the names on it before the cache stores it, whichever backends the host lists. The cache then serves a stored page only to a request sent with the same values of those headers. `vary_on_headers("Authorization", "Cookie")` adds the same names in a host whose backends declare those two, and leaves a name out in a host whose backends declare another.
  - **Without it**, the author states that the page is the same for every principal, and for a request with none.
  - **The order matters.** The decorator goes directly inside `cache_page`, outside any other decorator that may answer the request itself: such an answer would be stored without the names. Outside `cache_page` it runs after a plain response has been stored. The host can check neither.
  - **A view that logs a user in** takes no `cache_page`, with the decorator or without: its page is stored under the headers the request came with, before `SessionMiddleware` sets the new session's cookie, so the next request with the same headers gets it.
  - **A session that has ended** on the server still matches its stored page until the entry expires, as under any cache that keys on `Vary`.
  - **On Django 5.2 and 6.0, the headers in `Vary` can run together.** Before 6.1, Django builds the key of a stored page from the headers' values with nothing between them ([ticket #37101](https://code.djangoproject.com/ticket/37101)), so a request with the values `1` and `11` gets the page stored for `11` and `1`, under `cache_page` and under the site-wide cache alike. One declared header is enough, since other backends, the view and Django itself (`Authorization`) add names too. A backend that reads a header whose value is not a secret, such as a user name a proxy sets, declares `*` on those versions, and Django then stores nothing (from 5.2.14 and 6.0.5). The Django-user backend needs no change: a request that meets another's key has to hold that request's credential.
  - **A class-based view** takes the decorator through `method_decorator`. One with async handlers takes it on the handlers or around `as_view()`: Django's `View.dispatch` returns their coroutine without being a coroutine function, so on `dispatch` the decorator fails in every host whose backends declare a header, as Django's `vary_on_cookie` does.

**Which app.** The app is found from the `view_func` that `process_view` receives, using `apps.get_containing_app_config`, for each request, so an app found once cannot outlive an override of the installed apps. The view and the objects it carries are read with `vars()` and `type()`, so no attribute hook of their author runs.
- **Class-based views.** A function `View.as_view` made carries `view_class` and, since its own code is Django's, is that class's code, judged by the class's own module. `as_view` also copies `dispatch`'s attributes onto it, so a `dispatch` decorated with `method_decorator(..., name="dispatch")` leaves a `__wrapped__` that leads to the inherited `View.dispatch`; `view_class` wins over it. No other Django function's `view_class` is honoured: one that `login_required` or `never_cache` copied from the view it wraps describes that view, so the wrapper follows its `__wrapped__` instead.
- **A wrapper's own code.** `functools.wraps` copies the wrapped view's `__module__`, `__dict__` and `view_class` onto the wrapper, so those describe the view, not the wrapper. A function's own module is the one whose globals it runs in, which `wraps` never changes. A copied attribute is trusted only on the function that set it: `__module__` never is, `view_class` only on the function `View.as_view` builds, and `model_admin` never on an app's wrapper, only on the function Django's admin builds for a `ModelAdmin` view. A wrapper defined in an installed app other than Django's own is that app's code unless its link leads into hosted code (neolith is an installed app too, and its own wrapper, `vary_on_principal`'s, is the exception: it is no app's code), judged past any bound method, partial or wrapper whose code is no app's, and past any other app's wrapper that is itself followed: the rule asks what the link serves as, recursively, so wrappers compose. A wrapper whose code is no app's only wraps and follows its `__wrapped__` wherever that leads: one Django supplies, in a contrib app (`login_required`, `permission_required`, `staff_member_required`) or in none (`never_cache`), one in the project, and neolith's own, so neither `login_required`, nor `vary_on_principal`, nor a stack of project decorators changes which app a view serves as. `neolith.W102` finds the same code in a view with `vary_on_principal` and without it ([ADR 0042](adr/0042-a-cached-view-asks-for-the-principals-request-inputs-itself.md) Decision 3).
- **Wrappers** are followed to what they wrap, through the `__wrapped__` that `functools.wraps` leaves, read without running the author's code. An app's wrapper is followed only while its link leads into code of a hosted app, never into Django's or into code the view inherits; a wrapper whose code is no app's, neolith's own included, is always followed. An exact `functools.partial` runs no code of its own, so it is always its function's code, such as `functools.partial(sitemap, sitemaps=...)`, which is the sitemaps app's. A link to a class leads to the class's own module. A bound method is its function's code. An app's wrapper whose link is not followed counts as the code that runs, so a view wrapped that way in another app's module serves as that app (spec 02, after TRN-57), and the documentation says so.
- **`ModelAdmin` views.** Django wraps these so that their module is `django.contrib.admin.options` and marks them with `model_admin` (`ModelAdmin.get_urls`). The host takes the app of the most derived class in the MRO of `type(view_func.model_admin)` that is defined in a hosted app or in the project. When there is none, the classes are Django's (the stock `ModelAdmin`, `GroupAdmin`, the class `admin.site.register(Model, **options)` builds) or an app's with no declaration, and the host takes the model's app. That is the admin view's own app only: an app's wrapper over it is not followed, since its link leads into no hosted app's code. Options are configuration of the class Django builds and decide nothing. A class in the project gets no caller, and `neolith.W001` names it; the check and the binding use the one rule (`neolith._serving`). `neolith.W001` at set-up runs inside `ready()`, before any URLconf is imported, so it sees only the admin registrations made while the apps load; one made from the URLconf, or from a project module only the URLconf imports, is not warned about until a later run of the check, such as `manage.py check`.
- **Other views** take their function's module, and any other callable its type's module.
- **Views supplied by another installed app** (`django.contrib.auth`'s login view, the admin site's own views, a third-party app's views) run as that app.

**Binding.** The root middleware binds the app in `process_view`, through the root it keeps in a private variable while the request runs, whatever request object a middleware passes on, never through the host's variable, and sets the app and what it requires as one value, so a call made meanwhile in another thread reads both or neither. Django calls it after `resolve_request` and after every middleware's request phase. Because this middleware is outermost, its `process_view` runs before every other middleware's, so the rest of the request runs in the bound root: later `process_view`, `process_exception` and `process_template_response` methods and the response phase. A call made from another middleware's request phase, or on a request that never reaches a view, comes before binding.

**Principal and trace.** The trace identifier is generated when the root opens and is fixed from then on; an ordinary request's `traceparent` is not read. In a host with a principal backend, the root middleware's `process_view` hands a root it binds to an app the host holds the request and the backends set-up built from `NEOLITH["PRINCIPAL_BACKENDS"]` before it binds the root, in one step, so a call that sees the root bound, from any later `process_view` (the principal middleware's place in the list does not matter), a failure view or the body, resolves the root's one principal. A call made before binding, or from a root bound to no app the host holds, is refused at any time (spec 02, TRN-56 and TRN-58; TRN-39 for an app the host does not hold), so such a root gets no resolution: nothing is searched, marked or varied for it. The root's first call asks the backends in order (spec 05, A request's principal): the first principal decides, `None` abstains, and a raise or any other value is a failure, as is a call from the root made inside one of its own searches, by a backend or code it runs (it would otherwise search again or wait for itself), recorded on the root and logged with the trace identifier, after which every call from the root fails with `internal`. The root holds one outcome behind its own lock, which is never held across a search: a synchronous caller searches on its own thread, async callers on one event loop share one search in flight, and the first search to complete writes the outcome, which every later caller uses. No caller waits for another's search across sync and async, since a sync caller on the thread-sensitive thread would wait for a search that needs that thread. A search cut short by a cancellation records nothing.

The Django-user backend (`neolith.principals.DjangoUserBackend`) reads the request's user:
- When `request.user` is not a `SimpleLazyObject`, judged by `type()`, which a lazy object does not proxy, `login`, `logout`, `alogin`, `alogout` or other code such as Django REST framework's `Request.user` setter has put a plain instance there, and the backend uses it. This needs no I/O and is safe in the event loop.
- Otherwise it uses `request.user` from `resolve` and `await request.auser()` from `aresolve`. On Django 5.2, `auser()` keeps its own cache, which `alogout` does not clear; the type check above is what keeps a view that calls `alogout` and then resolves on the async path from calling on behalf of the user who just logged out.

The principal in force at the first call is the root's principal. A view that logs a user in or out after its first call keeps the old principal, and calls that must run as the new user open their own scope. A synchronous first call made directly in the event loop that reads the session there, which Django refuses, fails with `internal`; that failure is the root's outcome, so every later call from the root fails too, through `sync_to_async` as well. Async code makes its calls through `sync_to_async`.

**The latest point.** The principal middleware's response phase marks a root bound to an app the host holds, and no search starts after it. A call made later while no outcome is fixed, from the response phase of a middleware listed outside the principal middleware or from a thread that outlived the response, is a recorded failure and fails with `internal`, and a search still running then is dropped (spec 05, APP-59), so the host never reads the session where `SessionMiddleware` would no longer save what `get_user` changed (a `cycle_key` on a fallback key). Such code opens its own scope.

**Error and failure views.** Django calls `handler400`, `handler403`, `handler404`, `handler500` and `CSRF_FAILURE_VIEW` itself; `process_view` does not run for them. They run in the root as it stands:
- **unbound** when the error comes before `process_view`, which covers an unresolved URL (also the 404 that `APPEND_SLASH` and `LocaleMiddleware` turn into a redirect) and an exception in a request phase;
- **bound** when the error comes from the view or from a later `process_view` such as the CSRF check.

So an error view that calls a contract opens its own scope (ADR 0017 Decision 4).

**Closing.** How the root closes depends on the response:
- **Ordinary response.** The root middleware closes the root and resets the variable in a `finally` block when it returns, so a `BaseException` that escapes the chain also closes it, such as the `CancelledError` the ASGI handler raises on a client disconnect. `TemplateResponse` is rendered inside `_get_response`, before any middleware returns.
- **`FileResponse` over a plain file.** When `file_to_stream` is an `io.FileIO`, an `io.BufferedReader` over one, or an `io.BytesIO`, reading it runs no Python code. The response is left unwrapped, and its root closes when the middleware returns: replacing its `streaming_content` would clear `file_to_stream` (`FileResponse._set_streaming_content`), and `WSGIHandler` would then skip `wsgi.file_wrapper` and lose sendfile. Any other file-like object, such as a storage backend's file, may run code as it is read, so it is wrapped like any other body, and loses sendfile.
- **Any other streaming response.** Its body is iterated after the middleware returns, by the WSGI server or by the ASGI handler's `send_response`. The root middleware hands the root to a wrapper around `streaming_content`, which is a sync or async iterator object matching `response.is_async` and has a `close()` method, as `GZipMiddleware` wraps a body. An async generator would not work: Django registers a `close` attribute, and async generators lack one.
  - **Inside the root.** Each step sets the variable to the root around the item it pulls, so the body runs inside the root in whatever context the server iterates it.
  - **Normal close.** The wrapper takes over the closers Django registered for the body before it was wrapped (`_resource_closers`), such as a generator's `close`, so the body's own clean-up runs inside the root. It runs them, then closes the root, when the inner iterator is exhausted, raises, or is closed. Django registers the wrapper's `close()`, and `HttpResponseBase.close()` calls it, after the body on WSGI and after `send_response` on ASGI, including on a client disconnect during the send.
  - **An async body stopped early.** On a client disconnect the ASGI handler closes its own iterator over the body and the response, but never the body's async generator, which has no `close`. Its clean-up runs when the event loop finishes it, after the response is done, so a call from it is refused (spec 02, after TRN-61).
  - **Principal and `Vary`.** Before a streaming response that the root keeps is returned from a bound root whose principal is unresolved, the principal middleware's response phase resolves it, with `resolve` in sync mode and `aresolve` in async mode; a failure is only recorded. `SessionMiddleware` then sees the session access, adds `Vary: Cookie`, and saves any change `get_user` made to the session (`flush`, or `cycle_key` on a fallback hash). On every response whose root started a search, the principal middleware patches `Vary` with the union of the backends' request inputs, fixed at set-up (`authorization` and `cookie` for the Django-user backend), or `*`; to a response whose root started none it adds nothing. This is the per-request cost Decision 4 allows for streamed bodies, along with one context-variable set and reset per chunk. A view decorated with `vary_on_principal` has the same names added at the view, whether or not a search has started.
  - **Late-close backstop.** A `weakref.finalize` on the wrapper closes the root when the wrapper is collected.
  - **Nothing a collection runs blocks on a lock.** A collection can run the wrapper's finalizer, or its `close()` through a dropped response's generator, while the thread holds the lock of the host's table of open scopes. Closing a scope takes no lock: it marks the scope closed, which refuses its calls, and the table entry goes the next time the lock is taken. App code a collection runs, such as a body's `finally` that makes a call, may open a scope, so the lock is re-entrant. A response dropped without being closed, as the test client's partly read stream can be, has its body finalized by the collector in whatever context the collection runs, as any Python finalizer is.
  - **A signal to stop from a closer** (`KeyboardInterrupt`, `SystemExit`) stops the closers after it and goes on with a note; the root closes whatever happens. One ASGI path needs it. For a streaming response with status 400 or above, `get_response_async` awaits `log_response` after the chain returns, and a client disconnect during that await cancels the request task before `send_response` starts. The handler then sends `request_finished` and never calls `response.close()`. The wrapper and the response always form a reference cycle, so the root closes at the next cyclic garbage collection that reaches it, with no fixed bound. Until then the body never runs, but an executor that inherited the root can still use it, and each call it makes is bounded only by its own deadline (spec 02).

**Sync and async views.** A sync view under ASGI runs through `sync_to_async`, and an async view under WSGI through `async_to_sync`. Both carry context variables across the switch. Thread-sensitive mode shares one thread, but each call runs in its own copy of the context, so roots do not leak between requests.

**Conformance cases for the Django host** (on WSGI and ASGI, with a sync and an async view): A connector call made from a `StreamingHttpResponse` body while the server iterates it succeeds, with both a sync iterator and an async one that calls through `sync_to_async`; an async view that calls a connector directly gets its reply, and the call is reported with `neolith.BlockingCallWarning` at its line; a call held over until after the response is closed fails; on ASGI, a client disconnect during a streamed body closes the root; on ASGI, a streaming 4xx response whose client disconnects before the body is sent has its root closed by the backstop once the wrapper is collected (the test forces a collection); a `FileResponse` keeps `file_to_stream`, and its root is closed when the middleware returns; and a call from another middleware's request phase, before `process_view`, is refused. The caller is tested too: an admin action registered in one app's `admin.py` calls a contract with that app as the caller, not `django.contrib.admin`; an admin action on a `ModelAdmin` subclass in a project-level module has no caller and is refused, and `neolith check` warns about it; a page that makes no connector call and did not ask for the names with `vary_on_principal` gets no `Vary` from the host, one that asked gets the names, and neither evaluates `request.user`, while a streamed body whose first connector call happens during iteration gets a `Vary` that names the backend's request inputs (`Cookie` and `Authorization` for the Django-user backend) and its principal resolved before the response is returned; an async view that calls `alogout` and then a contract calls with no principal, not as the user who logged out; two concurrent first calls share one principal and one trace identifier; a view from another installed app calls as that app; and an error view rendered for an unresolved URL has no caller.

## The HTTP transport

A host serves the contracts its apps provide over HTTP, and calls a contract no hosted app provides over HTTP to the providers `NEOLITH["REMOTE_PROVIDERS"]` lists for it. Spec 03 fixes what crosses the wire; these notes say what a deployer configures and what to expect.

### Serving: the paths the host owns

**Owned paths.** The host owns every path under the prefix `/<name>/v<N>/` of each contract version it provides, and every path under `/.well-known/neolith/`, for every method. The root middleware answers them itself, ahead of the rest of `MIDDLEWARE`, so the deployer writes no URL pattern and keeps `ROOT_URLCONF` ([ADR 0011](adr/0011-the-host-serves-contract-endpoints-itself.md) Decision 2). An owned path that names no action gets 404 with an empty body, which a neolith caller reports as `unavailable`. A path under a version this host does not provide reaches the deployer's URLs as any other path does. The host serves at the root of its origin: a host under a `SCRIPT_NAME` prefix serves no contract path in 0.1.

**What still applies, and what does not.** The deployer's middleware does not run for a contract call: HSTS, request logging and metrics middleware among it, and `ATOMIC_REQUESTS` does not wrap an action, which opens a transaction on its own app's alias when it needs one. `ALLOWED_HOSTS` and `SECURE_SSL_REDIRECT` keep their meaning, because the host reads them itself: a `Host` outside `ALLOWED_HOSTS` gets Django's 400, and with `SECURE_SSL_REDIRECT` a call over plain HTTP fails with `invalid_argument`. `DATA_UPLOAD_MAX_MEMORY_SIZE` is the body limit: a call whose `Content-Length` is above it fails with `invalid_argument` before the body is read.

**`neolith.W003`.** When the host boots, it resolves each contract path and each provided prefix against `ROOT_URLCONF`, and warns about each one a URL pattern matches: the host answers that path, and the pattern is never reached there. A deployer URL deeper under an owned prefix is shadowed too, without a warning. Silence the warning in `SILENCED_SYSTEM_CHECKS` when the shadowing is meant, as for a catch-all pattern that serves a single-page app.

**Decoded paths.** A path is compared after the server's percent-decoding, as Django routes it, so `/inventory%2Fv1/res%65rve` is the contract path `/inventory/v1/reserve`. A proxy or firewall rule for an owned path matches the decoded path; a rule written against raw paths can miss a spelling of it.

**The body under ASGI.** Under WSGI, the host refuses a call that is not authenticated, or whose `Content-Length` is too large, without reading its body. Under ASGI, Django receives the whole body before any middleware runs, so the body of a call the host then refuses has already arrived, spooled to disk past `FILE_UPLOAD_MAX_MEMORY_SIZE`. The host still neither parses nor validates it. The bound on what arrives belongs to the ASGI server or the proxy in front of it, such as nginx's `client_max_body_size`.

**Concurrency under ASGI.** A sync action runs through `sync_to_async(thread_sensitive=True)`, as Django runs a sync view. Django opens a thread-sensitive context per request, so each call runs on a thread of its own and calls run concurrently, as under a threaded WSGI server.

**Response logging.** The host logs each response on a contract path once, on the `neolith.calls` logger, with the contract version, the action, the status, the kind and the trace identifier, and never the request: `INFO` for a reply and a declared kind, `WARNING` for every other kind except `internal`. It marks the response logged, so Django's `log_response` adds no `django.request` line, and no error mail carries the request's `META`. The cause of an `internal` is logged once at `ERROR` on `django.neolith`, a child of `django`, so Django's default logging mails it to `ADMINS` when `DEBUG` is false, as it does a failing view, without the request; `timeout` and `unavailable` are never mailed. On contract paths the host also sets the request's exception reporter filter to one that hides every `HTTP_NEOLITH_` key, whatever `DEBUG` says, so the end user's principal never reaches a report made with the request.

**Calls with no deadline.** A provider's host has no maximum budget of its own in 0.1. A call that arrives without `Neolith-Timeout` has no deadline, so a slow or hung action holds a worker for as long as it runs. Under ASGI, a caller that disconnects cancels the request's task while the action runs on in its thread.

### Serving: the calling app

**Caller backends.** `NEOLITH["CALLER_BACKENDS"]` names which app makes each call that arrives over HTTP ([ADR 0027](adr/0027-a-caller-backend-names-the-calling-app-over-http.md)); `NEOLITH["PRINCIPAL_BACKENDS"]` names on whose behalf a Django request acts. The two keys have the same entry form and are not interchangeable. A host that provides contracts and lists no caller backend accepts no call over HTTP, and `neolith.W004` says so at set-up. A backend's author keeps credentials out of every output: the message of `CredentialRefused` reaches the caller as it is, so it is fixed text, and nothing the backend logs or raises holds a credential. `aauthenticate` runs `authenticate` through `sync_to_async` by default, one thread hop per call; a backend that does no I/O overrides it to run inline. Over HTTP the backends' keys also say who may call at all: in-process a hosted app may call any contract its declaration requires, while over HTTP an app the provider's host holds no key for gets `unauthenticated`, which no set-up check on the caller's side can see.

**The shared-secret backend is for development.** `neolith.callers.SharedSecretBackend` checks spec 03's token with keys from its `OPTIONS`, and `NEOLITH["SIGNING_SECRETS"]` holds each hosted app's key for the calls it sends. `manage.py check --deploy` warns about it (`neolith.W006`), because of what it costs:
- every provider that accepts an app holds that app's secret and can sign as it;
- a token is a bearer token, not bound to its request: one seen on the network can be replayed, with any principal and any body, for 2 minutes when the two clocks agree and for up to 3 minutes at the 60-second difference spec 03 allows;
- an app the allow-list admits can assert any principal.
Send calls over TLS, which is the job of the server or the proxy in front of the host, not of the host. A secret is never printed by the host, but `diffsettings`, and any code that prints `settings.NEOLITH`, prints every setting as it is.

**Keep `Authorization` for the host.** A call whose `Authorization` header is removed before Django sees it fails with `unauthenticated`, with a message that names that cause. Deployments that remove it or claim it:
- mod_wsgi passes `Authorization` to the application only with `WSGIPassAuthorization On`;
- a platform, gateway or mesh that authenticates with `Authorization` on the same port, such as Cloud Run IAM, an API gateway or an Istio `RequestAuthentication`, consumes or replaces it. Keep the gateway's own credential off `Authorization` on contract paths, as Cloud Run's `X-Serverless-Authorization` allows.

**The principal and `tracestate`.** The host reads `Neolith-Principal` only once the calling app is authenticated and admitted by the contract version's allow-list. It ignores every `Neolith-` header spec 03 does not name. It passes on a `tracestate` of at most 512 characters, which is its maximum: a longer one is shortened by whole entries, and one that is not a valid list is dropped.

### Calling: remote providers

**`NEOLITH["REMOTE_PROVIDERS"]`** maps a contract identity to a list of entries, one per provider: one entry under the `single` routing policy, or two or more under `local-first` (below). Each entry's `BACKEND` is the transport, `"neolith.transports.HTTPTransport"`, and its `OPTIONS["url"]` is the provider host's origin, written exactly as its origin serializes ([ADR 0014](adr/0014-pluggable-connector-transports.md)):

```python
NEOLITH = {
    "REMOTE_PROVIDERS": {
        "inventory.v1": [
            {
                "BACKEND": "neolith.transports.HTTPTransport",
                "OPTIONS": {"url": "https://inventory.internal.example"},
            }
        ],
    },
    "SIGNING_SECRETS": {"orders": {"KEY_ID": "orders-1", "SECRET": ORDERS_KEY}},
}
```

`HTTPTransport` is a name for this setting, not a class to build or subclass. A hosted app that requires the contract needs a signing key, or set-up stops. The host reads `settings.NEOLITH` only, so a url kept in the environment is read in the settings module. Plain `http` to anything but `localhost` or a loopback address gets `neolith.W002`, which names the entry by its index in the list.

**`ALLOWED_HOSTS` on the provider.** A call's `Host` is the url's host and port, as written. The provider's host answers a `Host` outside its `ALLOWED_HOSTS` with Django's 400, which the caller reports as `unavailable`, so the provider lists the name its callers use.

**`NEOLITH["REMOTE_REPLY_MAX_SIZE"]`** is the most bytes of a remote provider's response body this host reads: 4194304 (4 MiB) when the key is absent, `None` for no limit, or an `int` from 1 to 999999999999999999 ([ADR 0039](adr/0039-the-http-client-bounds-a-response-body-and-its-name-resolutions.md)). It bounds an error body as well as a reply. A deployer whose contract returns more over HTTP sets it to a larger number:

```python
NEOLITH = {
    "REMOTE_PROVIDERS": {...},
    "REMOTE_REPLY_MAX_SIZE": 16 * 1024 * 1024,
}
```

It is one number for the host, whichever provider answers, and it holds for calls over HTTP only: an in-process reply has no limit. What counts is every byte after the response's header section, so a chunked body is refused a little below the limit, by the size of its framing. A response that declares a longer body is refused before the body is read, and any other once it passes the limit; the connection is then closed. The limit bounds the bytes received, not the memory. Reading a body with a declared length takes about three times its size, and one sent in chunks of a byte or two about twenty times; the values made from a reply's JSON text come on top.

- A success response above the limit fails the call with `internal`, and never moves it to another provider. The caller's message is the fixed text with the trace identifier. One `ERROR` on the `neolith` logger names that identifier, and its traceback ends with the cause: `the provider at https://inventory.internal.example answered 200 with a body above this host's limit of 4194304 bytes (NEOLITH["REMOTE_REPLY_MAX_SIZE"]; a declared length of 73400320)`, or `no declared length`.
- Any other response above it fails the call with `unavailable`, whatever kind its body holds, since the body is not read. The message is that text without the parentheses, and a `WARNING` has all of it.

The key may change under `override_settings`, as `REQUEST_DEADLINE` may, and a call made inside the override is held to the new limit.

**Boot never contacts a provider.** A host serves while a remote provider is down, or its url names the wrong host; that shows at the first call, as `unavailable`. A caller whose contract package is newer than its provider's, within one major version, gets `unavailable` for an action the provider does not have yet, since the provider answers that path with 404.

**Calls with no deadline.** A call waits for its provider until its deadline. With no deadline, a call to a provider that is alive but never answers waits indefinitely: TCP keepalive finds only a host or a path that has gone. Commands and background roots have no deadline unless given a timeout, so background work that calls a remote provider opens its root with `command_scope(app, timeout=...)`, and a deployer keeps a request deadline set (`NEOLITH["REQUEST_DEADLINE"]`). An unreachable provider fails within 10 seconds with `unavailable`, also on a call with no deadline. A call's token lives 60 seconds from just before its request is written, and the provider accepts it until 60 seconds after it expires, on its own clock, so a request that waits more than about 2 minutes before the provider authenticates it, queued behind a proxy or with its body still arriving, fails with `unauthenticated` ([ADR 0033](adr/0033-eight-points-of-the-http-transport-settled-for-0-1.md) Decision 2); a deadline under 2 minutes ends such a call first, with `timeout`.

**Calls from async code.** The connector is synchronous. A call made in a thread whose event loop is running blocks the loop until it ends, over HTTP as in-process. Async code calls a connector through `asgiref.sync.sync_to_async`, whose default `thread_sensitive=True` runs the calls of one request one after another, each up to its deadline, so an `asyncio.gather` over remote calls does not run them in parallel.

**The warning for a call made directly.** From 0.2.0, a call made in a thread whose event loop is running issues `neolith.BlockingCallWarning`, a `RuntimeWarning`, through Python's `warnings`, before any of the call's checks ([ADR 0040](adr/0040-a-connector-call-on-a-running-event-loop-is-reported-not-refused.md)). The call then goes on to the outcome it has without the warning. The warning names the contract version, the action, and the file and line that call the connector; where coroutines share a sync helper, that is the helper's line. An async view under WSGI, a script and a notebook are reported too, although their loop may serve nobody else.

- **How often it is shown** is up to Python's filters. By default, a line is shown once for each action it calls, and again after each change of the process's filters, which Django 6.1 makes in some queries.
- **To silence it**, add a filter: `ignore::neolith.BlockingCallWarning` in pytest's `filterwarnings`, or `warnings.filterwarnings("ignore", category=neolith.BlockingCallWarning)` in code. In a virtual environment, `PYTHONWARNINGS` and `python -W` cannot name the category: Python reads them before installed packages are on its path. No key of `NEOLITH` turns the warning off, and `DJANGO_ALLOW_ASYNC_UNSAFE` is not read for it.
- **To refuse such a call**, use `error` in place of `ignore`: the call raises the warning before any step of it has run, with the traceback that leads to the coroutine. A test suite that makes every warning an error does this already.
- **To find any other step that holds the loop**, run asyncio in debug mode, which logs each step of 0.1 seconds or more.

**Private certificate authorities.** The client verifies a provider's certificate against the system's trust store, with `VERIFY_X509_STRICT` on every supported Python, and cannot be told to skip it ([ADR 0028](adr/0028-the-http-transport-uses-the-standard-library-only.md) Decision 6). A provider behind a private authority needs that authority in the system store, or in `SSL_CERT_FILE` or `SSL_CERT_DIR` for the process. Strict verification asks the authority to follow RFC 5280, on Python 3.12 too: its certificate carries `basicConstraints` marked critical, a `keyUsage` with `keyCertSign` and a subject key identifier, and every certificate it issues carries an authority key identifier. On macOS with a python.org build, the system store may be empty until the build's `Install Certificates.command` is run. `SSLKEYLOGFILE` has no effect on these calls. Over `https`, a response with neither `Content-Length` nor chunked framing ends only on the provider's TLS `close_notify`, which Python's own `SSLSocket.close()` does not send; a response the server frames is not affected.

**No outbound proxy.** The client reads no proxy variable and follows no redirect, so a deployer behind a mandatory outbound proxy cannot reach a remote provider in 0.1.

**What a call costs.** The client keeps a pool per provider origin: up to 10 idle connections, each kept 1 second, reused newest first. A connection opened for a call that finds none idle costs a name resolution on a thread, a TCP handshake and, for `https`, a TLS handshake; above 10 concurrent calls, the connections beyond 10 are closed after each use. At most four resolutions of one origin's name run at a time, those whose calls have given up included: a call that comes while four run starts none, and waits, within its own limit, for the first of them to end, whose addresses it uses, or whose failure lets it start or join another ([ADR 0039](adr/0039-the-http-client-bounds-a-response-body-and-its-name-resolutions.md) Decision 5). Measured with the caller and the provider in one process over loopback, served by `neolith run`'s server, on a 4-core arm64 machine with 4 GB of memory and Python 3.13 (median of 300 calls of a one-field action):

| Call | `http` | `https` |
|---|---|---|
| In-process | 0.12 ms | 0.12 ms |
| On a pooled connection | 1.2 ms | 1.4 ms |
| On a new connection | 2.1 ms (2.5 ms to `localhost`) | 16 ms |

Both ends of the TLS handshake ran on the one machine, so a caller alone pays less of the 16 ms. A caller that calls one provider less than once a second finds no idle connection and pays the new-connection cost on nearly every call.

**Development servers.** `neolith run` answers without Nagle's delay. Django's `runserver` and its test live server write a response's head and body in separate writes with Nagle's algorithm on, so each call after a connection's first waits for the caller's delayed acknowledgement: about 44 ms per pooled call on the machine above, against 1.2 ms under `neolith run`. They also keep the first of a repeated `Content-Type` or `Content-Length`, which `neolith run` refuses. They close the connection after every 204, so each call to an action with an empty reply costs the caller a new connection; `neolith run` keeps it. After a refusal that leaves a request body unread, such as a call with no credential, they read the rest of the body in one read, however long; `neolith run` reads and drops up to 256 KiB of it in pieces, and closes the connection past that, so a client that writes a longer body whole before it reads the answer, as Python's `http.client` does, can fail to write it and never read the refusal. A response after which `neolith run` closes the connection says `Connection: close`, also when Drain has begun, so a caller's pool does not keep it; only a response whose head was already sent does not say so: one whose body is not the length it states, one the app ends by raising, and one that ends while Drain begins.

### Calling: routing among providers

**`NEOLITH["ROUTING_POLICIES"]`** names a routing policy per contract identity ([ADR 0031](adr/0031-a-contract-version-is-routed-by-single-unless-local-first-is-named.md)). An identity left out is routed by `single`: its one provider, the app of the host that provides it or else its one remote entry, with one attempt per call. A step 5 settings module, with one entry per identity and no `ROUTING_POLICIES`, is routed as before. `"local-first"` is the one value to write. It orders two or more remote entries, tried in the order listed:

```python
NEOLITH = {
    "ROUTING_POLICIES": {"inventory.v1": "local-first"},
    "REMOTE_PROVIDERS": {
        "inventory.v1": [
            {
                "BACKEND": "neolith.transports.HTTPTransport",
                "OPTIONS": {"url": "https://inventory-a.internal.example"},
            },
            {
                "BACKEND": "neolith.transports.HTTPTransport",
                "OPTIONS": {"url": "https://inventory-b.internal.example"},
            },
        ],
    },
    "SIGNING_SECRETS": {"orders": {"KEY_ID": "orders-1", "SECRET": ORDERS_KEY}},
}
```

The policy and the length of the list state one fact twice. A list of urls reads as load balancing in most proxies, so the policy is written out, and a second url added by mistake stops the host rather than turning on failover. Set-up stops when the two disagree, or the settings are otherwise outside the form: two or more entries without `local-first`, `local-first` with one entry, one url listed twice in a list, `"single"` written as a value (leave the identity out), any other policy name, and an identity named that no hosted app requires or that an app of the host provides. No refusal prints a url or a policy value it refused. `ROUTING_POLICIES` cannot change under `override_settings`.

**When a call moves.** Each call starts at the first entry; nothing is remembered between calls. A call moves to the next entry only when its attempt ended with `unavailable`, the action is declared idempotent, an entry is left, and at least 1 ms of the call's deadline is left. It tries each entry at most once.

| The attempt ended with | Moves to the next entry? |
|---|---|
| `unavailable`: the name did not resolve; the connection was refused or reset; the TLS handshake failed or the certificate did not verify; no connection within the attempt's share of the time (below); a reset or close after the request left; a response outside the admitted HTTP forms; a status other than success without a neolith error body, such as a proxy's `502` or `503`, or a `404` from a provider on an older contract version; a status other than success with a body above this host's `REMOTE_REPLY_MAX_SIZE`; a neolith error body of kind `unavailable` | Only for an idempotent action |
| `timeout` | Never: the outcome is unknown, and the deadline has passed |
| `unauthenticated`, `permission_denied`, `invalid_argument`, `not_found`, `conflict`, `internal`, or a kind the action declares | Never: the provider answered, or its answer could not be read after it may have run |
| A refusal before sending, such as a call with no calling app or from an app with no signing key | Never: every provider would refuse it alike |

A call that is not moved ends with that attempt's outcome. When less than 1 ms is left for the next entry, it ends with the last attempt's `unavailable`. A `timeout` after a move always says that the action might have run. Every attempt carries the same principal, trace identifier, `tracestate` and idempotency key; each gets its own token, span and budget. An action that should fail over is declared idempotent and keeps that promise for a repeated key (spec 01, CON-5): two providers of one app share its database, and a call moved after its request left may have run once already.

**No remote entry beside an app of the host.** An identity that an app of the host provides takes no remote entry, under any policy. The app answers every call to it, and an in-process call never ends with `unavailable`, so a remote entry would never be called. An app runs attached and detached at once across hosts instead: the host that holds it attached calls it in-process and also serves it over HTTP; the app runs detached in a host of its own; and every other host lists both under `local-first`, in the order it prefers. A migration is a change of that order in the other hosts' settings, then the removal of the app from the first host.

**What a provider that is down costs.** Every call tries the first entry first. One that refuses connections or whose name does not resolve costs about one round trip. One that drops packets holds the connect phase for the attempt's share of the time left: that time divided by the entries left, this one included, at least 2 seconds, and never more than the 10 second connect cap. With the default 30 second request deadline and two entries, the first gets 10 seconds (the cap, under its 15 second share) and the second the remaining 20. With three entries and the first two silent, each of the two costs 10 seconds and the third gets the last 10. A call with 8 seconds left and two entries gives the first 4 seconds. The last entry, a non-idempotent call and a call with no deadline get no share; a silent entry then costs up to the 10 second cap, or the rest of the deadline when that is less. A non-idempotent call makes one attempt and fails with `unavailable`, or with `timeout` when its deadline comes first. A provider that accepts a call and never answers holds it until the deadline, and the next entry is not tried.

**Rolling restarts and overload.** A non-idempotent call that races the first provider's Drain on a kept-alive connection, or meets the refused connections of a provider that is draining, fails with `unavailable` and does not move; an idempotent one moves. A first provider that answers `unavailable` because it is overloaded sends all of its idempotent traffic to the second at once, with nothing to slow it down, so the second needs room for both. Every entry accepts the calling app's key and lists the url's host in its `ALLOWED_HOSTS`. One that does not answers `unauthenticated`, which never moves, or Django's `400`, which is `unavailable`. A credential missing at the second provider shows only when the first fails, so check each provider once when it is added.

**Log lines.** The HTTP transport logs a `WARNING` for most attempts that end with `unavailable`; a neolith error body of kind `unavailable` is logged by the provider's host instead. Under `local-first` the connector adds one `INFO` line on the `neolith` logger for each routing decision after an attempt that ended with `unavailable`:

- moved: `inventory.v1, action 'level': provider 1 of 2 at https://inventory-a.internal.example was unavailable, and level is idempotent; trying provider 2 at https://inventory-b.internal.example with 4980 ms left (trace <trace>)`, or `with no deadline`;
- not moved, the action is not idempotent: `... was unavailable, and reserve is not idempotent, so the call is not moved to provider 2 (trace <trace>)`;
- not moved, no time left: `... was unavailable, and the call's deadline left under 1 ms to try provider 2 at <origin> (trace <trace>)`.

A call whose first attempt succeeds, a call whose last entry fails, and every call under `single` log nothing new. No line holds a key, a token, a principal, `tracestate` or a refused value; the trace identifier ties a call's lines together.

## Serving in production

`neolith run` is a development server. In production the host is served by any WSGI or ASGI server, in one of two forms:

- **A host named by its apps** ([ADR 0041](adr/0041-a-host-named-by-its-apps-is-served-and-managed-without-a-settings-module.md) Decision 2). The server is given `neolith.wsgi:application` or `neolith.asgi:application`, and two environment variables name the host. No settings module is written for it.
- **A host built by a settings module**, which ends with `build_settings(...)`. The server is given the project's own `wsgi.py` or `asgi.py`, and `DJANGO_SETTINGS_MODULE` names the module. A host with a `default` database takes this form only.

**The two variables.** `NEOLITH_APPS` holds the import paths of the apps, separated by commas with no space. `NEOLITH_SETTINGS` holds the module that `neolith run` and `neolith migrate` take as `--settings`. The host is the one `neolith run` builds from the same two:

```
neolith migrate <app> [<app> ...] --settings <module>

export NEOLITH_APPS=<app>,<app>
export NEOLITH_SETTINGS=<module>
gunicorn neolith.wsgi:application
```

- An empty variable counts as not set. `DJANGO_SETTINGS_MODULE` set beside the two is refused, since each names a host.
- The apps and the module are found on the server's import path, which the two modules do not change. gunicorn and uvicorn look in the working directory; `PYTHONPATH` adds another.
- The host's log follows the module's `LOGGING`, as under a settings module. The lines `neolith run` prints for it are the command line's own.
- The address, the number of workers and the static files are the server's to set, as for any Django application. Drain is the server's graceful shutdown: give it a timeout no shorter than `NEOLITH["REQUEST_DEADLINE"]`, such as `--graceful-timeout` for gunicorn and `--timeout-graceful-shutdown` for uvicorn.
- A server that loads a file and not a name is given a file of the form Django's own `wsgi.py` has:

```python
import os

os.environ.setdefault("NEOLITH_APPS", "<app>,<app>")
os.environ.setdefault("NEOLITH_SETTINGS", "<module>")

from neolith.wsgi import application
```

  This file is not the module that `NEOLITH_SETTINGS` names. That module is read while the host is built, so a server module imported in it is refused, by `neolith run` and `neolith migrate` too.

**One host per process.** The host is built and booted when the module is imported, so import it in a server process only. `neolith.wsgi` and `neolith.asgi` may both be imported in one process, with the same two values, and serve one host. Other values are refused, and so is a process whose Django settings something else configured. A handler built before the server forks its workers serves in each of them.

**A refused host.** A refusal, or an error such as one from an app's `ready()`, leaves the import as an exception, so the server has no application. A failed build is not tried again in that process: a later import of either module raises the first error again, whatever the variables then hold. So the process has to end, and what ends it is the server's to say:

| Server | On a failed import | What to set |
|---|---|---|
| gunicorn | A worker that fails before it has booted exits with status 3, and the master then stops the server. | Nothing. |
| uvicorn, one process | The error ends the process with status 1. | Nothing. |
| uvicorn with `--workers` above 1 | The parent starts the failed worker again, without end. It stops only for a worker that exits with status 3, and this one exits with 1. | Run one process for each instance, and let the service manager start as many as are needed. |
| uWSGI | It goes on without an application, and answers every request with 500. | `--need-app`: it exits when no application is loaded. |

This was read in the source of gunicorn 27.0.1 and uvicorn 0.58.0 and in uWSGI's options, and each row was run with a host that Boot refused, with uWSGI 2.0.31. For uWSGI, set `--enable-threads` too: the host reads its schema and resolves the names of remote providers on threads.

## Django's commands

A host named by its apps has no `manage.py`. `neolith manage` builds that host and hands a command to Django's own dispatcher, the function a project's `manage.py` calls ([ADR 0041](adr/0041-a-host-named-by-its-apps-is-served-and-managed-without-a-settings-module.md) Decisions 3 to 6):

```
neolith manage <app> [<app> ...] --settings <module> -- <command> [<arg> ...]

neolith manage <app> --settings <module> -- makemigrations <label>
neolith manage <app> --settings <module> -- shell
```

- The `--` is required. Before it an app is named by its import path; after it, by its label, except that `test` takes an import path, such as `<pkg>.<app>`.
- The command is any command of Django or of a hosted app, apart from the four below. Its output and exit status are its own, and `neolith` prints a refusal of the host as it does for `neolith migrate`.
- The host is set up and not booted, so a command runs before the migrate step too.
- A closed host installs no `auth`, so `createsuperuser` and `changepassword` do not exist in it.

**What is not passed on.** Each of these is refused with usage text and status 2, before the deployer's module is imported:

| After the `--` | Use |
|---|---|
| `migrate` | `neolith migrate`. Django's own, given one alias and no label, writes every app's history into that one database. `migrateapps`, with its `--check`, is passed on. |
| `runserver`, `testserver` | `neolith run`. |
| `checkapps` | `neolith check`. |
| `--settings` | The host is the one named before the `--`. |
| `--pythonpath` | The working directory or `PYTHONPATH`. Django would act on the option only after the host is built. |

`help` lists what Django lists, the four commands included. The two options are found with the parse of Django's dispatcher, which takes their names whole. An abbreviation, such as `--setting` or `--python`, is passed on, and the command takes it for the whole option: `--setting` then changes nothing, and `--python` adds to `sys.path` once the host is built. Write neither.

**Name the database.** The host has no `default` database, and neolith does not choose another. Give each of these commands `--database <label>`, with the label of the app: `dbshell`, `dumpdata`, `flush`, `inspectdb`, `loaddata`, `showmigrations`, `sqlflush`, `sqlmigrate` and `sqlsequencereset`.

```
neolith manage <app> [<app> ...] --settings <module> -- showmigrations <label> --database <label>
```

Without it, most of them end in Django's error for a blank `default`, "settings.DATABASES is improperly configured", and `neolith` adds a line that names the option. Two end without an error and look right: `dumpdata`, with a label or without, writes `[]`, and `sqlsequencereset <label>` prints "No sequences found."

**Where naming one does not help:**

- `makemigrations <label> --update` reads `default` and takes no `--database`. Delete the last migration, if no database has applied it, and make it again.
- `createcachetable <table>` takes `--database <label>`, exits with 0 and creates no table: a cache table is not one of the app's own.
- `squashmigrations <label> <migration>` on Django 5.2 reads `default` and takes no `--database`. Later releases read no database, and it works.

**`test`** runs in one process. A class or a run may need more:

- Each `TestCase` and `TransactionTestCase` names the databases it uses, as in `databases = {"<label>"}`. Django's own default is `default`, which this host does not have, so a class that names none fails, even one that touches no database.
- Tests that use `self.client` or a `LiveServerTestCase` need `neolith.testing.boot()`, called once in the run and before the first of them, such as in the `__init__.py` of the app's `tests` package. Without it the host reads each database's schema as it boots, and refuses one that is held in memory, as SQLite's test database is, or that the run did not make. A second call in one run fails, so for apps that are tested together, put the call in one test module outside the apps, such as `tests/boot.py` at the project's root, and import it in each app's `tests` package. `neolith check` reports a call outside a test module (`neolith.W103`), and one app's tests that import another's (`neolith.E101`). A `LiveServerTestCase` also needs `STATIC_URL` in the deployer's module, as in any Django project.
- With `--parallel`, a run of more than one test class also works where worker processes are forked. Workers started another way have no settings: `spawn` is the default on macOS and Windows, and `forkserver` on other systems from Python 3.14. On Django 6.1 the run then fails under both. On Django 5.2 it does not end under `spawn` and has to be stopped; `forkserver` is not supported by that release, so `--parallel` alone runs in one process, and `--parallel <n>` with more than one process fails or does not end.

A suite that runs in parallel under `spawn`, or under `forkserver` on Django 6.1, or that runs under pytest-django, uses a settings module.

**Before deployment**, run two checks. The first is neolith's boundary check, described next; the second is Django's own, with the settings that matter in production and neolith's warnings, such as `neolith.W006`:

```
neolith check <app> [<app> ...] --settings <module>
neolith manage <app> [<app> ...] --settings <module> -- check --deploy
```

`check --deploy` exits with 0 when it has only warnings; `--fail-level WARNING` makes them fail the run.

## The check before deployment

`neolith check` reports, before deployment, what the hosted apps do across an app boundary ([ADR 0030](adr/0030-the-boundary-check-uses-the-standard-library-only.md); spec 05, *The check before deployment*). It is one command, `checkapps`, with two entries:

```
neolith check <app> [<app> ...] --settings <module>    a closed host, as neolith run builds it
python manage.py checkapps                              the host the settings module builds
```

Run it on a host that holds every app of the repository, as a project's own settings module does: it judges only the apps of the host it builds, so in a host of one app an import of another app's code is an import of code in no installed app and is not reported.

**What runs.** The command sets the host up, as starting it does, then runs Boot's checks that read no database: `ROOT_URLCONF` imports, `neolith.W001` and `neolith.W003` again, and the migration checks `neolith.E008`, `E010`, `E011` and `E013`. Then it runs the boundary pass. It runs no Django system check of its own (`requires_system_checks = []`), and no check that reads a database: `manage.py migrateapps --check` runs those, where the databases are. The refusals and warnings of Boot's checks print on standard error as `neolith run` prints them, `neolith: <message>` and `neolith: warning: <message>`, under both entries; they are printed, not logged, so a project's `LOGGING` neither hides nor repeats them. Set-up's own warnings, such as `neolith.W004`, are logged while the apps load, so they follow the project's logging under both entries. With no `LOGGING`, `neolith check` prints them as `neolith: warning: <message>` and `manage.py checkapps`, whose apps load before the command starts, prints them bare through Python's last-resort handler; a `LOGGING` with handlers of its own can print them a second time, and one that disables existing loggers hides them.

**No database.** For the length of the command, Django's `BaseDatabaseWrapper.connect` is replaced, on the class and for the whole process, by a function that raises `neolith.UsageError` with `check: database <alias>: a connection was opened while the host was set up or checked, and the check runs without a database`. It is put back when the command ends, however it ends; runs that overlap share it, and the last to end puts Django's method back. Under `neolith check` the guard is in place before the apps load, so an app that queries while it loads is refused with that message as the cause. Under `manage.py checkapps`, Django loads the apps before the command starts, so a query while they load is not guarded there. Because the replacement is process-wide, the command is meant for a process of its own: run under `call_command` beside other threads, such as a live test server, it refuses their new connections while it runs.

**Findings.** Each finding is one line on standard output, `<path>:<line>: <id> <message>; <hint>`, sorted by path, line and id; a finding with no place in source, `neolith.E113`, is `<id> <message>; <hint>` and comes after them. `<path>` is relative to the working directory when the file lies under it. The last line is the summary, `neolith check: <n> errors, <m> errors in report-only apps, <k> warnings`. The line form matches the usual problem-matcher pattern of CI annotations.

**The contract package.** Several findings turn on an app's contract package, which the check reads from the declaration: the modules of the app's package that define a contract it provides, or a record or enum one of its actions takes or gives, and every package `__init__.py` above them ([ADR 0030](adr/0030-the-boundary-check-uses-the-standard-library-only.md) Decision 2). Any app may import it. A module that also defines a model, or holds the implementation of one of the app's contracts, is not part of it. A package `__init__.py` above a contract module may lie in the app's own package, in an outer installed app, hosted or undeclared, when the app is nested in one, or in no app; one outside every hosted app is code in no hosted app, an undeclared app's code included, and a chain goes through it. An app that provides no contract has no contract package of its own, so every import of its modules by another app is reported, except of a package `__init__.py` above the contract module of an app nested in it, which is part of the nested app's contract package. A helper that a record needs lives in the contract package or in code in no app.

**What each finding means, and what to do.** The check reports errors about a hosted app's own code, and warnings, which never change the status. A module belongs to the installed app that Django's registry gives for its name, so a nested app's modules are its own. Code in no installed app, such as the project's URLconf, settings and WSGI module, is not judged, except by `neolith.W102` and `neolith.W103`. An undeclared app is never failed: what it does to a hosted app is `neolith.W105`, against that hosted app.

- `neolith.E101`: a module of a hosted app imports a module of another hosted app that is part of no app's contract package: not of that app's, nor, when it is a package `__init__.py` above the contract module of an app nested in that app, of the nested app's. Import only the contract package, and reach the rest through a contract the other app provides.
- `neolith.E102`: a module of a hosted app imports a models module of an undeclared app, a contrib app included: its `models` module or a module under it, or a module a model of that app names as its own. An import is of a module, so `from django.contrib.auth.models import AnonymousUser` is reported, while `django.contrib.auth.decorators` is not. Keep that app's models out of this app's code, and reach its records through a contract; until it no longer needs them, an app that uses `auth`'s models stays report-only, or reads who the request acts for from the principal ([ADR 0023](adr/0023-a-request-principal-comes-from-ordered-backends.md)).
- `neolith.E103`: a module of a hosted app imports first-party code in no hosted app, such as a project helper, from which a chain of imports through such code reaches a module that `neolith.E101` or `neolith.E102` would report. The line names one shortest chain. Move what the app needs from that code into the app, or take the import of the other app out of the helper. A chain never goes into a module of a hosted app, which is judged for its own app; a package `__init__.py` in no app, one above a contract module included, is code in no app, and a chain goes through it.
- `neolith.E104`: a module of an app's contract package, or a package `__init__.py` above one, imports a module of its own app that is not part of the contract package, directly or through first-party code in no hosted app, an undeclared app's code included. Importing a contract package then loads the app's internals. Move what it needs into the contract package or into code in no app; an app's `__init__.py` imports nothing of the app's internals.
- `neolith.E105`: a module that defines a contract the app provides or one of its records or enums, or a package `__init__.py` above one, also defines a model or holds the implementation of a contract the app provides, so it is not part of the contract package. Move the models and the implementation into modules of their own, outside the contract package, as the README's example keeps a contract and its records in `contracts.py`.
- `neolith.E106`: a model of a hosted app has a relation to a model of another installed app: a foreign key, one-to-one, many-to-many (to its target or through a model of another app) or generic relation, a multi-table inheritance link, or the foreign key to `ContentType` that a `GenericForeignKey` rests on. Contrib apps are apps, so a foreign key to `settings.AUTH_USER_MODEL` in `auth` is one. So is a hosted app's own user model built on `AbstractUser`, or on any base with `PermissionsMixin`: it gets two findings, `groups` to `auth.Group` and `user_permissions` to `auth.Permission`, unless it removes or replaces those fields. A user model on `AbstractBaseUser` alone has neither. A relation Django never resolved, such as that foreign key in a host without `auth`, is judged by the label it names, a bare model name being one of the model's own app as Django reads it: the command runs none of Django's own checks, which would refuse it. A concrete parent's relations, its generic relations included, are reported on the parent only. Keep the other record's identifier in a plain field, and reach that app through a contract it provides ([ADR 0004](adr/0004-each-app-owns-its-data.md)).
- `neolith.E107`: a model of a hosted app is a proxy of another app's model, or its table, or a many-to-many table it creates, has the name of another app's model's table, compared without regard to ASCII case and without one pair of enclosing double quotes or backticks, which Django's backends leave as written. A proxy is reported on the proxying app only. A shared table name is reported on both models' apps when both are hosted, and on the hosted app only when the other has no declaration, such as `auth` with its `auth_user` table.
- `neolith.E108`: `connect("<id>")` names a contract version that is not in the app's `requires`. List the contract in the app's `requires`; without it, the host also refuses the call when it runs.
- `neolith.E109`: a database alias written as a literal or as `DEFAULT_DB_ALIAS` names `default` or another hosted app's alias, in `using=`, the place of `using` in a function of `django.db.transaction`, `.using(...)`, `.db_manager(...)` or `connections[...]`; or the code means `default` without naming it: a function of `django.db.transaction` called with no alias or with `None`, `@atomic` or `@non_atomic_requests` used bare, or `django.db.connection`. Name the app's own alias, which is its label, as in `transaction.atomic(using="orders")`, and reach another app's data through a contract it provides ([ADR 0009](adr/0009-one-database-alias-per-app.md)); an app with no database of its own reaches other data through contracts only. An alias held in a name, such as `using=self._db`, is not judged.
- `neolith.E110`: `command_scope("<label>")` names another installed app. Open the scope for the app's own label, and reach the other app through a contract it provides.
- `neolith.E111`: a string names a model or the config of another installed app: `get_model(...)` or `get_app_config("<label>")` on any receiver, a migration's registry included, `sender="<label>.<Model>"`, or `get_user_model()` when `AUTH_USER_MODEL` is another app's model. Reach that app's records through a contract it provides. A migration that reads another app's model with `apps.get_model` is reported too, and since the check has no per-line exemption, its app stays report-only until no migration file of the app holds that call. Squashing alone does not remove it: `squashmigrations` leaves a `RunPython` function defined in a migration file where it is, refers to it from the squashed migration and asks for it to be copied in by hand ("Manual porting required"), so the call stays in the app's migrations. The finding goes once that operation is removed from every migration file of the app (Django's `elidable=True` lets a squash drop it) and the replaced files are deleted.
- `neolith.E112`: a file or directory of a hosted app cannot be read, or a file cannot be compiled: any exception `ast.parse` or `compile` raises, such as a `SyntaxError`, or a `return` outside a function, which Python's parser admits and its compiler refuses. Python's import would fail on it too. Make it a file Python can import; the check judges nothing else in it.
- `neolith.E113`: an app listed in `boundary-report-only` has no error finding. Remove it from the list, so that the app's next finding fails the check.
- `neolith.W101`: `connect`, `command_scope`, `import_module`, `__import__`, `import_string`, `get_model` or `get_app_config` is called with a computed argument, such as `connect(name)`, or `import_module` with a computed package, so the check cannot read it. Write it as a literal where it is fixed; where it is chosen at run time, such as a contract version read from configuration, the warning stays, and the host's own refusals when the call runs remain.
- `neolith.W102`: a URL pattern reachable from `ROOT_URLCONF` serves a view whose code is the project's own and lies in no installed app, so a request it serves has no calling app and a contract call from it is refused. Move the view into the app whose work it does. Django's generic views, `static.serve` and a library's views are not reported, nor an admin class that `neolith.W001` already names. Nothing is reported when the URLconf does not import, which the host refuses.
- `neolith.W103`: a first-party module other than a test module calls `neolith.testing.boot()`, which turns Boot's schema read off. Call it from a test module only: `conftest.py`, `tests.py`, `test_*.py`, `*_test.py`, or a file under a directory named `tests`.
- `neolith.W104`: a module of a hosted app has no Python source, such as an extension module or a `.pyc` alone, so the check cannot read it. Keep the module's source in the app.
- `neolith.W105`: an undeclared app in the project's own code imports a module of a hosted app outside its contract package, or one of its models has a relation to a model of the hosted app. It is reported against the hosted app, since it is what keeps that app from running alone. Until the undeclared app has a declaration and reaches the hosted app through its contract package, the two cannot run apart.

A finding can mean that an app's layout does not match its dependencies, not only that one line is wrong: an app whose records live beside its models, or whose `__init__.py` imports its internals, has to move them. For that case, Packwerk's retrospective, which [ADR 0030](adr/0030-the-boundary-check-uses-the-standard-library-only.md) cites in its Decision 2, gives the advice to "consider adjusting your package layout". What the check cannot see, such as a call through another reference, raw SQL or a template, is listed in that record's Decision 5: a name it cannot follow is never a finding, and the host's checks while it serves remain.

**Report-only apps.** Every hosted app is enforced: an error finding of the app makes the check exit 1. A repository that is still untangling an app lists its label in its `pyproject.toml`, the nearest one from the working directory upward:

```toml
[tool.neolith]
boundary-report-only = ["orders"]
```

The errors of a listed app print with ` (report only)` after them, are counted apart in the summary, and do not change the status. A listed app with no error finding is `neolith.E113`, which does, so the entry goes once the app is clean. Only the check reads the key; no host does, so it can never stop a host from serving. Warnings never change the status.

**Statuses.** `0`: no host refusal, no error finding of an enforced app and no `neolith.E113`. `1`: any of those. `2`: a mistake in the arguments or in `[tool.neolith]`, a label there that is not a hosted app, or an error of the check itself, printed as `neolith: check: internal error: <type>: <message>` (with Django's `--traceback`, the traceback follows). A signal to stop, such as Ctrl-C, ends the run as Python ends it.
