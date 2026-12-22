# Limits

This page lists what this version does not do, or does only in part, for a deployer who is deciding whether it fits. Each line gives the limit, what to do today, the record or requirement that decides it, and the open issue that would lift it, where there is one.

Features that are deferred as a whole, such as events, are in the [roadmap](project/roadmap.md). Where this page and a record differ, the record governs.

## Calling a contract

- **A connector call blocks the thread it is made in.** Made directly in async code, it stalls the event loop until it ends. *Today:* Call the connector through `asgiref.sync.sync_to_async`. *Decided in:* ADR 0028 Decision 8; open issues [#252](https://github.com/stack314/django-neolith/issues/252), [#268](https://github.com/stack314/django-neolith/issues/268).
- **A command scope has no deadline unless it is given one.** A call from it can wait without end for a remote provider that never answers. *Today:* Open it with `command_scope(app, timeout=...)`. *Decided in:* TRN-48.
- **A provider's host adds no deadline to a call that arrives without one.** A slow action then holds a worker for as long as it runs. *Today:* Give every caller a deadline: keep `NEOLITH["REQUEST_DEADLINE"]` set, and give each command scope a timeout. *Decided in:* ADR 0011, Consequences.
- **A caller over HTTP reads a reply in full, whatever its size.** *Today:* Keep replies small, for example with a page size in the request of an action that lists records. A deadline bounds how long the reading takes, not the memory. *Decided in:* ADR 0033 Decision 6; open issues [#251](https://github.com/stack314/django-neolith/issues/251), [#283](https://github.com/stack314/django-neolith/issues/283).
- **The host keeps no record of idempotency keys.** A call repeated with the same key runs the action again. *Today:* In the action, store the key from the call context with the result, and look it up first. *Decided in:* CON-5; open issue [#265](https://github.com/stack314/django-neolith/issues/265).
- **A type checker does not see a connector's actions.** It passes a misspelt action or a wrong argument. *Today:* Cover each call with a test. A misspelt action raises `AttributeError` when the test runs it. *Decided in:* ADR 0003; ADR 0021, open question 1; open issue [#266](https://github.com/stack314/django-neolith/issues/266).
- **There is no public helper for testing a contract over HTTP.** *Today:* Test in-process, where each request and reply is serialized too. For HTTP, run the provider in a host of its own, as the example project does. *Decided in:* ADR 0032 Decision 6; open issue [#269](https://github.com/stack314/django-neolith/issues/269).
- **An error body has neolith's own members, `kind`, `message` and `data`.** It is not the `application/problem+json` of RFC 9457. *Today:* Translate it at the gateway for a client that needs that format. *Decided in:* ADR 0008 Decision 8; open issue [#270](https://github.com/stack314/django-neolith/issues/270).

## Serving pages and contracts

- **The host answers contract paths before the rest of `MIDDLEWARE` runs.** Middleware for headers, metrics, logging or rate limits never sees a contract call, and the host sets no security or cache header of its own. *Today:* Do that work in the server or the proxy in front of the host. *Decided in:* ADR 0011 Decisions 2 and 4; open issue [#264](https://github.com/stack314/django-neolith/issues/264).
- **The log line of a contract call has no duration.** The line of a reply names no calling app either. *Today:* Measure at the proxy or in the action, which can read the calling app from its call context. *Decided in:* ADR 0011 Decision 5; open issue [#264](https://github.com/stack314/django-neolith/issues/264).
- **A page request starts a new trace.** A `traceparent` the client sent is not continued. *Today:* Log the client's `traceparent` in the view. *Decided in:* [Spec 02, request roots](spec/02-transports.md#request-roots); open issue [#264](https://github.com/stack314/django-neolith/issues/264).
- **A browser cannot call a contract path from another origin.** The host sends no CORS headers, and answers a preflight as a call with no credential. *Today:* Have the browser call a view, and make the contract call there. *Decided in:* ADR 0027, assumption A1; HTTP-44.
- **A host mounted under a path prefix (`SCRIPT_NAME`) serves no contract path.** *Today:* Serve the host at the root of its origin. *Decided in:* ADR 0011, Consequences.
- **`cache_page` can store a page computed for one user and serve it to another.** *Today:* On a cached view that makes a contract call, put `vary_on_headers` inside `cache_page`, with the headers the principal backends read. Or do not cache it. *Decided in:* ADR 0023 Decision 6; open issue [#254](https://github.com/stack314/django-neolith/issues/254).
- **A view in the project, outside every app, has no calling app.** A contract call from it is refused. *Today:* Move the view into the app whose work it does. `neolith check` reports such a view as `neolith.W102`. *Decided in:* TRN-58.

## Running a host

- **`neolith run` is a development server.** It has no reloader, no static files and no idle timeout. *Today:* In production, serve a settings module with any WSGI or ASGI server. *Decided in:* ADR 0022 Decision 9; open issue [#253](https://github.com/stack314/django-neolith/issues/253).
- **A host named on the command line has the commands `run`, `migrate` and `check` only.** Django's own, such as `shell` and `makemigrations`, do not reach it. *Today:* Run them through `manage.py`, with a settings module for the same apps. *Decided in:* ADR 0022 Decision 11; open issue [#253](https://github.com/stack314/django-neolith/issues/253).
- **A host named on the command line takes no `default` database.** It cannot hold `auth`, `sessions` or `admin`. *Today:* Use a settings module whose `NEOLITH["DATABASES"]` has a `default`. *Decided in:* ADR 0022 Decision 4.
- **The host builds `DATABASES` and `DATABASE_ROUTERS` itself.** It admits no other alias or router, such as one for read replicas or tenants. *Today:* Keep to one database per app, and `default`. A project that needs more does not fit. *Decided in:* ADR 0009 Decision 6.
- **The project's `LOGGING` can hide the warnings the host gives as it starts.** One that leaves `disable_existing_loggers` at its default can, and so can one that sets the `neolith` logger above `WARNING`. *Today:* Set `disable_existing_loggers` to `False`, and give the `neolith` logger a handler at `WARNING`. `manage.py check` prints the warnings too. *Decided in:* ADR 0022 Decision 5.
- **A call goes to its provider directly.** The proxy variables of the environment are not read. *Today:* Allow a direct connection from the caller's host to the provider's. *Decided in:* ADR 0028 Decision 7.

## Authentication between hosts

- **The one credential neolith ships for calls between hosts, the shared-secret token, is for development only.** Every provider that accepts an app holds that app's secret and can sign as it. *Today:* In production, run apps that call each other in one host, where a call needs no credential. *Decided in:* ADR 0010 Decision 5; open issue [#262](https://github.com/stack314/django-neolith/issues/262).
- **A provider takes the principal on the calling app's word.** An app listed in `principal_from` can name any user. *Today:* List only the apps trusted to speak for every user. *Decided in:* ADR 0017 Decision 6; open issue [#262](https://github.com/stack314/django-neolith/issues/262).
- **A calling app that a host accepts can call every contract that host provides.** *Today:* In the action, check the calling app in the call context, and refuse with `permission_denied`. *Decided in:* ADR 0027 Decision 10; open issue [#263](https://github.com/stack314/django-neolith/issues/263).
