# 0040. A connector call made on a running event loop is reported, from 0.2.0, with a warning of neolith's own that names `sync_to_async`, and is not refused

- **Status:** Accepted
- **Accepted:** 2026-12-30
- **Date:** 2026-12-22
- **Answers:** [0028](0028-the-http-transport-uses-the-standard-library-only.md)'s open question 5 (Decisions 1 to 7 here; Decision 7 declines the spec 02 requirement that question expected).
- **Narrows:** nothing. The report changes no outcome of a call and no order of checks (only a filter that an adopter sets to raise it does, Decision 4), so the sentences of 0017, 0023 and 0028 quoted below stand as written.
- **Leaves unchanged:** every requirement ID; 0028's open questions 3 and 4 (the async transport's parser, and `thread_sensitive=False` for remote fan-out); the async connector (#268).

## Context

A connector call is synchronous. [0028](0028-the-http-transport-uses-the-standard-library-only.md) Decision 8 says what that means for async code: "a synchronous call made in a thread whose event loop is running blocks that loop until the call ends, in-process today and over HTTP alike, and 0017 Decision 9's order of checks is unchanged." The guide (`docs/django-host.md`) tells authors what to write instead: "Async code calls a connector through `asgiref.sync.sync_to_async`".

Nothing tells the author of a call that is made directly. Measured on 0.1.2 (#252):

- Over HTTP, a call to a provider that takes 1.5 s, made directly in a coroutine, stalled the event loop for 1.55 s, with no warning and no log line. Made through `sync_to_async`, the longest stall was 0.05 s.
- In-process, the same direct call to a provider that reads a database ended as `internal`, because Django refuses the ORM in a thread whose event loop is running. Made through `sync_to_async`, it returned the reply.

So one line of calling code has three results. Over HTTP it gets its reply and holds the loop. In-process it gets its reply, or `internal` when the provider reads a database. And when the request's principal is still to be read from a session, it fails the whole request root: [0023](0023-a-request-principal-comes-from-ordered-backends.md)'s Consequences say "A synchronous first call made directly in the event loop evaluates `request.user` there, and Django raises `SynchronousOnlyOperation`. That is a failure of Decision 5, fixed for the root." Principle 3 calls it a bug when "changing modes requires editing the app or its callers". The form the guide gives behaves the same in every mode; the direct form does not, and says nothing.

0028 weighed a refusal and left it open. Its Decision 8, first alternative: "**Refuse a connector call from a running event loop with `UsageError`, in every mode**, as Django's `async_unsafe` does for the ORM. It turns slow requests across a process into a visible failure (principle 6). It is wider than the client: it adds a check before step 1 of 0017 Decision 9, so a call whose principal fails to resolve would get `UsageError` instead of `internal`, it changes in-process behaviour released in 0.1.0a2, and it bears on the asynchronous first call of 0023." Its open question 5 asks for "a record of its own under D2 (Decision 8's first alternative), which would quote 0017 Decision 9 and 0023, add a spec 02 requirement, and say whether Django's `DJANGO_ALLOW_ASYNC_UNSAFE` is a second form of admitting the call or not read at all." This is that record.

### What the code and the libraries do

Django was read at 5.2 (its `stable/5.2.x` branch) and 6.1.4, asgiref at 3.14.0, and Python at 3.13.5. The points marked *(probe)* were run on Python 3.13.5 with Django 6.1.4 and asgiref 3.14.0, on a 4-core arm64 machine.

1. **The connector.** `Connector._call` (`src/neolith/_connector.py`) runs the caller's steps of [0017](0017-call-context-explicit-at-the-action-ambient-for-propagation.md) Decision 9 and asks nothing about the thread it runs in. The implementation's own test host calls directly from async code, and its suite expects the reply: the async view `apage` and the async body `_abody` in `tests/host_apps/web/views.py`, and `awho` in `tests/host_apps/web/principals.py`. Each of these calls through a sync helper, so the line that calls the connector is the helper's, not the coroutine's. The guide lists among the Django host's cases: "A connector call made from a `StreamingHttpResponse` body while the server iterates it succeeds, with both a sync and an async iterator".
2. **Which loop.** Under ASGI, Django awaits an async view on the server's loop, which serves every request of the worker. Under WSGI, Django's documentation says, "async views will run in their own, one-off event loop": Django runs the view through `async_to_sync`, and asgiref runs the coroutine on a loop of its own in another thread (`asgiref/sync.py`, `AsyncToSync.__call__`) *(probe: the view ran on an executor thread, with a running loop)*. There a blocking call holds up that one request and nothing else. `asyncio.get_running_loop()` returns a loop in both cases, and asyncio does not say which case it is. The host could often say it for a request root, from the request's class, which is `ASGIRequest` under ASGI only. That matched the loop for an async view, for an async body and for a coroutine that a sync view runs through `async_to_sync`, under both servers; it did not for a coroutine that a sync view under ASGI runs with `asyncio.run`, on a loop of its own *(probe)*. A command scope, a script and a notebook have no request to ask. A function run through `sync_to_async`, with `thread_sensitive` true or false, runs in a thread with no running loop *(probe)*.
3. **How long.** A request root's default deadline is 30 seconds (TRN-59), so one direct call over HTTP can hold an ASGI worker's loop that long.
4. **Django refuses its own unsafe parts.** `async_unsafe` (`django/utils/asyncio.py`) asks `get_running_loop()` and raises `SynchronousOnlyOperation` unless the environment variable `DJANGO_ALLOW_ASYNC_UNSAFE` is set. Django's [async documentation](https://docs.djangoproject.com/en/6.1/topics/async/#async-safety) gives the reason, that these parts "have global state that is not coroutine-aware", and the variable's purpose: environments that force a running loop on the code, such as Jupyter notebooks. A deployment that sets it gets the error `async.E001` from `check --deploy` (`django/core/checks/async_checks.py`).
5. **Django warns about a mismatch it can serve.** A `StreamingHttpResponse` whose iterator is of the other kind than the server needs is served, after `warnings.warn(..., Warning, stacklevel=2)` (`django/http/response.py`, `StreamingHttpResponse.__iter__` and `__aiter__`).
6. **asgiref** refuses `async_to_sync` in a thread with a running loop: `RuntimeError`, "You cannot use AsyncToSync in the same thread as an async event loop - just await the async function directly." (`asgiref/sync.py`).
7. **Python.** asyncio reports a step that holds the loop for 0.1 seconds or more (`slow_callback_duration`) with a record at `WARNING` on the `asyncio` logger, only in debug mode, which is off by default (`asyncio/base_events.py`). It reports a coroutine that was never awaited with a `RuntimeWarning`, through `warnings` (`warnings.py`, `_warn_unawaited_coroutine`). The [`warnings` documentation](https://docs.python.org/3/library/warnings.html) describes `RuntimeWarning` as the "Base class for warnings about dubious runtime behavior", and says a `DeprecationWarning` is "ignored by default, unless triggered by code in `__main__`". Its default action prints "the first occurrence of matching warnings for each location (module + line number)". What it has shown is remembered by text, category and line, and forgotten when the filters change (`warnings.py`, `warn_explicit`).
8. **What a warning of a library does** *(probes, with a stand-in for the connector)*. Under Python's default filters, a `RuntimeWarning` subclass issued with `warnings.warn(..., skip_file_prefixes=...)` was printed once for three calls from one line, and once more for a call from another line, each time with the calling code's file and line. One line that issued two different messages was printed twice, and a line already shown was printed again after any change of the filters, a `warnings.catch_warnings()` block among them. Django 6.1 enters such a block on each `QuerySet.values()` or `values_list()` call that is given an expression (`django/db/models/query.py`, `_values`): with one between them, five calls from one line were printed five times. Python keeps what it has shown in the calling module (`__warningregistry__`); the library keeps nothing. A `DeprecationWarning` subclass issued the same way printed nothing. Under a filter that makes the category an error, the call raised; under one that ignores it, nothing was printed and the call was made. pytest lists a warning in its summary by default, and fails the test under `filterwarnings = error` ([pytest, capturing warnings](https://docs.pytest.org/en/stable/how-to/capture-warnings.html)), which is how this repository's own suite is configured. A filter that names a category of a package other than Python's own works in pytest's configuration, and is ignored in `PYTHONWARNINGS`, with "invalid module name", because Python reads that variable before installed packages are on its path. Asking for the running loop cost about 0.3 µs with no loop, and asking and warning again from a line already reported cost about 0.7 µs; the guide measures an in-process call at 0.12 ms.
9. **Other projects.** Playwright's synchronous API raises when it is entered in a thread whose loop is running: "It looks like you are using Playwright Sync API inside the asyncio loop. Please use the Async API instead." (`playwright/sync_api/_context_manager.py`). Home Assistant is an application with an event loop of its own, and its [developer documentation](https://contributors.home-assistant.io/core/internals/blocking-operations/) says a blocking call there "stalls all of Home Assistant until it returns". It logs such a call at `WARNING` once for each integration, file and line, and at `DEBUG` after that, and it raises `RuntimeError` for the two calls it marks strict, `time.sleep` and `http.client.HTTPConnection.putrequest` (`homeassistant/util/loop.py`, `homeassistant/block_async_io.py`).

### Forces

- **Visible failure** (principle 6): a call that holds a worker's loop for up to its deadline should not be silent.
- **The same in every mode** (principles 3 and 5): the direct form changes its outcome with the mode and with what the provider does.
- **Code that works today.** An async view that calls directly and gets its reply exists, in the implementation's own test host among others, and before 1.0 a breaking change is "allowed but never silent" (G6).
- **A library does not own the loop.** Outside a request root, neolith cannot tell a server's loop from one that serves a single task; inside one, the request's class tells it in most cases (point 2).
- **No hidden state** (K6), **small core** (principle 12), **Django-native** (principle 10).
- **The specification defines a call's outcome.** How a caller waits for it, and in which thread, is each implementation's own.

## Options

1. **No change.** The guide already says it. The stall stays silent for an author who has not read that paragraph.
2. **A log record** on the `neolith` logger for each such call, or once per calling line. A test run passes with it, and pytest shows it only beside a test that fails; and "once per line" needs a table of lines that neolith would keep.
3. **A warning issued through Python's `warnings`**, with a category of neolith's own, from 0.2.0, and no refusal.
4. **That warning in 0.2.0, and a refusal with `UsageError` in the release after it.** This is the option this record started from.
5. **A refusal in 0.2.0**, announced as a breaking change.

## Decision

Option 3. Decisions 1 to 5 are the report, Decision 6 is the refusal, weighed and not taken, and Decision 7 is the specification.

### 1. From 0.2.0, the connector reports a call made in a thread whose event loop is running, and the call then goes on unchanged

The connector asks `asyncio.get_running_loop()` in the calling thread, as Django's `async_unsafe` does. When it returns a loop, the call is reported (Decisions 2 to 5), and then goes on through the same steps, to the outcome and the logs it would have without the report. When it raises, nothing is reported. So:

- a call from a sync view as Django runs it, a management command, a thread of its own, or a function run through `sync_to_async` (in either `thread_sensitive` mode) is not reported, since no loop is running in its thread;
- a call made in a coroutine, or in a sync function that a coroutine calls, is reported, whether its root is a request's or a `command_scope` opened there, in every mode and over every transport, since the connector asks before any transport is chosen;
- an async view under WSGI is reported too. Its loop serves one request (Context, point 2), so the call stalls nobody else, but it is the same line of code that stalls a worker under ASGI, and in-process it fails the same way when the provider reads a database;
- a call that an action makes while it runs in-process inside a reported call is in the same thread (TRN-6), and is reported at its own line.

Only asyncio's loop is asked for. It is the one Django asks for.

Alternatives weighed:

- **Report only on a server's loop**, which in practice is only in a request root under ASGI (Context, point 2). It would spare the calls that stall nobody else. The same line would be silent under WSGI and reported only after a move to ASGI, when it already stalls a worker. The in-process `internal` of a provider that reads a database, which happens under both, would go unreported under WSGI. And a call in a `command_scope` opened on the server's loop, by a background task for example, stalls the worker too and has no request to tell it by.
- **Report only a call that took long**, as asyncio's debug mode does. No report for a fast in-process call. The report would come after the stall, depend on timing, which a test cannot fix (T3), and miss the in-process failure, which takes no time.
- **Run a call made on a loop in a thread of neolith's own.** 0028 Decision 8 weighed and refused it: it is concurrency the caller did not ask for, and in-process it would run an action outside the caller's thread (TRN-6).

### 2. The report is a warning of the category `neolith.BlockingCallWarning`, issued through Python's `warnings` at the line of the calling code

`BlockingCallWarning` is a subclass of `RuntimeWarning`, exported from `neolith`. Its message is:

```
<contract>.v<N>, action '<action>': a connector call made in a thread whose event loop is running blocks that loop until the call ends; make the call through asgiref.sync.sync_to_async
```

The message carries the contract version's identity and the action's name, and nothing that differs between two calls from one line: no trace identifier, no request, no principal. The warning is attributed to the first frame outside the `neolith` package (`skip_file_prefixes`, which Python has from 3.12, the oldest Python [0012](0012-supported-python-and-django-versions.md) supports), so the file and line it shows are those of the code that calls the connector. The prefix is the package's directory with its trailing separator: Python compares prefixes as plain strings, and without the separator an app in a package named `neolith_billing`, installed beside `neolith`, would be skipped too *(probe)*. Where the calling code is a sync helper, the helper's line is shown and not the coroutine's; where the connector's action is itself handed to the loop as a callback, it is the line of asyncio that runs it. A filter that makes the category an error gives the whole traceback.

`RuntimeWarning` is the category Python's documentation gives "dubious runtime behavior", it is shown by default, and it is what Python itself issues for the nearest mistake, a coroutine never awaited. Django reports the mismatch it can still serve the same way, through `warnings` (Context, point 5).

Alternatives weighed:

- **A log record on the `neolith` logger**, as the host logs its set-up warnings ([0022](0022-the-app-host-builds-settings-and-checks-before-it-serves.md) Decision 5: "Warnings are logged once on the `neolith.host` logger") and the HTTP transport logs each `unavailable`. Those tell a deployer about a configuration or an outage. This report is for the author of one line of code, and the place an author meets it first is a test run, where a log record fails no test, and pytest shows it only beside a test that failed for another reason. Logged per call, it is a line per call with no filter of its own to thin it; logged once per line, it needs neolith to keep a table of lines (Decision 3). A deployer who wants warnings in the logs has Python's own switch, `logging.captureWarnings(True)`.
- **A deprecation category** (`DeprecationWarning`, or `FutureWarning`). It would announce a removal, and none is decided (Decision 6). A `DeprecationWarning` subclass is also not shown by default outside `__main__` (Context, point 8), so a running server would print nothing.
- **`UserWarning`, or the bare `Warning` Django uses.** Both are shown by default. Neither says what kind of problem it is, and an adopter could not filter this report apart from others without a class of its own.
- **Both a warning and a log record.** One report in two places, with two ways to silence it.

### 3. How often the report is shown is Python's to decide, and neolith keeps no record of what it has reported

The connector issues the warning on every call that Decision 1 reports. Python's warning filter decides what becomes of it:

- under Python's default filters, it is printed once in a process for each line of calling code and each action called from that line, and once more after each change of the process's filters. Django 6.1 makes such a change in some queries (Context, point 8), so a server that runs them can print the same line many times, at worst once per call;
- under a filter that makes the category an error, the call raises it (Decision 4);
- under a filter that ignores the category, nothing is shown and the call is made.

neolith holds no table of lines, no flag and no lock for this, so it adds no state to the host (K6).

Alternatives weighed:

- **A table of reported lines in neolith**, as Home Assistant keeps (Context, point 9). It gives "once per line" for a log record as well, and keeps it when the filters change. It is process-wide state with a lock, it grows with the calling code, and a test has to reset it.
- **Once per process.** One flag. Only the first line found would ever be named.

### 4. The report comes before the caller's step 1, and it is not one of the caller's checks

The connector reports once it has the action and its one request (TRN-16), and before step 1 of 0017 Decision 9: before it looks for a call context, before it checks the calling app's declaration (TRN-40) and before it resolves a principal. 0017 Decision 9's steps follow in their order, unchanged, and each fails as it does today. So the call of 0023's Consequences, whose principal cannot be read in the event loop, is reported first and then fails with `internal`: the report names the line, and the host's log names the cause.

The report refuses nothing. Under a filter that makes the category an error, Python raises the warning from the call, and no step has run: no search for the root's principal has started, so nothing is fixed for the root ([0023](0023-a-request-principal-comes-from-ordered-backends.md) Decision 5), nothing is sent, and the call does not count as made (TRN-32). What is raised is the warning itself, which is neither a `UsageError` nor a `ContractError`. If the calling code is itself an action and lets the warning escape, its own caller gets `internal`, as for any other exception ([0008](0008-typed-contract-errors-in-both-modes.md) Decision 3).

Alternatives weighed:

- **After step 1.** The order of 0017 would then be untouched even under an error filter. The call that fails at step 1 because it is in the event loop would fail without the report that explains it.
- **In each transport.** The transport is where the blocking happens. The report would be written once per transport, and would come after the principal is resolved.

### 5. Only Python's warning filter silences the report, and `DJANGO_ALLOW_ASYNC_UNSAFE` is not read

The one control is a filter on the category, set in code with `warnings.filterwarnings` or in a test runner's configuration, for example `ignore::neolith.BlockingCallWarning` in pytest's `filterwarnings`. `PYTHONWARNINGS` and `python -W` cannot name the category of an installed package (Context, point 8); they can name `RuntimeWarning`, which covers more than this report. neolith adds no key to `NEOLITH`, no argument to `connect()` or to a call, and reads no environment variable for it.

`DJANGO_ALLOW_ASYNC_UNSAFE` is not read. It is Django's switch for Django's own state (Context, point 4). Read here, one variable would mean two things, and an adopter who set it to quiet neolith's report would switch off Django's guard as well.

Alternative weighed: **a key of `NEOLITH`, or an argument of the call, that admits the call silently.** A second form of what the filter already does, and one more key to refuse when it is wrong (K2).

### 6. The call is not refused in 0.2.0, and no release refuses it before the record that brings an async connector says so

A refusal was the first alternative of 0028 Decision 8, and option 4 scheduled it for the release after the warning. It is not taken, for three reasons.

- **It would stop calls that stall nobody else**: in an async view under WSGI, in a script that runs one coroutine, and in a notebook. Django's refusal protects its own state, and Django still gives an environment variable for the notebook (Context, point 4). Home Assistant refuses a blocking request on its own loop, where it knows the call stalls the whole application (Context, point 9). Outside a request root, neolith does not know that of the loop it finds (Context, point 2). A refusal kept to the roots where it can know is weighed below.
- **The form that would replace the call is not the last one.** Until an async connector exists (#268), the replacement is `sync_to_async` around every call. Authors made to write it now would rewrite those lines once more when calls can be awaited.
- **The report already makes the failure visible** (principle 6), at the line, in a test run and on a server, and an adopter who wants the refusal today has it: a filter that makes `BlockingCallWarning` an error raises from the call before anything of it has run (Decision 4).

What a refusal would add is one outcome in every mode for the direct form (principle 5). That holds, and it is why the question is not closed for good: the record that brings an async connector says whether the synchronous form is refused on a running loop from then on, when the refusal can point to a call that is awaited, as asgiref's does (Context, point 6).

Alternatives weighed:

- **Option 4, a refusal in the release after 0.2.0.** A date makes the warning a deprecation with an end. The three reasons above hold in that release as in this one, since the decision on an async connector is held for 1.0 (#271).
- **A refusal only in a request root under ASGI**, now or later. The first reason hardly applies to it: it would stop only calls that stall a worker, save those on a loop the view starts itself (Context, point 2). But the same view would pass under WSGI, in a test run through Django's sync test client among other places, and fail once it is served under ASGI; and the second and third reasons apply to it unchanged.
- **Option 5, a refusal in 0.2.0.** The shortest path to one outcome in every mode. It breaks, with no release of notice, every async view that calls directly and gets its reply today.

### 7. The specification gains nothing

No requirement is added, changed or withdrawn, and no conformance case follows. The specification defines what a call's outcome is, and the report changes none. A process whose own filter raises the report departs, for the calls it raises on, from the outcomes and the order of checks that spec 02 gives (TRN-16, TRN-23, TRN-34); that is the filter's doing, and no setting of neolith's asks for it. Whether a call holds its caller's thread at all is the implementation's: spec 02 asks that a connector "return the action's reply" (TRN-16), not how the caller waits. Spec 02 mentions an event loop once, in a sentence that carries no requirement (after TRN-61); how a runtime schedules its work is each implementation's own. The report is behaviour of django-neolith, described in its guide and covered by its own tests.

Alternative weighed: **a SHOULD in spec 02**, that an implementation whose calls block tells the author of a call made where it holds other work. It would be a requirement about one runtime's scheduling, written for one implementation.

Follows principles 6 (*visible failure over transparent calls*), 9 (*new and existing projects alike*), 10 (*Django-native over framework-new*) and 12 (*small core over broad features*), and K6.

## What a host that works on 0.1.2 sees after upgrading

| The calling code | Under Python's default filters | Under a filter that makes the category an error |
|---|---|---|
| A call made where no loop is running: a sync view, a management command, a thread of its own, or through `sync_to_async` | Nothing new. | Nothing new from the call itself. If the action it reaches in-process makes a reported call and lets the warning escape, the call fails with `internal` (Decision 4). |
| A call made where a loop is running: in a coroutine, an async view or an async body, or in a sync function one of them calls | The outcome it had on 0.1.2, and a warning on standard error, once for each line of calling code and action until the process's filters next change (Decision 3), naming the file, the line, the contract version, the action and `sync_to_async`. | The call raises `neolith.BlockingCallWarning` before any of its steps. |

Under pytest's default settings, the warning is listed in the run's summary. A suite configured with `filterwarnings = error` is in the last column until the call is made through `sync_to_async` or the suite adds `ignore::neolith.BlockingCallWarning`.

What this record allows, in full: one public name, `neolith.BlockingCallWarning`. No key of `NEOLITH`, no check id, no command-line option, no environment variable and no change on the wire.

## Consequences

- An author who calls a connector directly in async code learns it at the first test run or the first request, with the line and the remedy, where 0.1.2 said nothing.
- No call that works on 0.1.2 gets another outcome under Python's default filters. Under a filter that makes warnings errors, the direct form raises; that is the filter doing what it was set to do, and one `ignore` line restores 0.1.2's behaviour.
- A sync helper that several coroutines share is one line, so by default the report names the helper and not the coroutines. An author finds its callers from the traceback that an error filter gives.
- On a busy server, a line that calls directly can fill standard error where the process's filters keep changing (Decision 3). The remedy is the one the message names; until then, one `ignore` filter silences it.
- The report costs each call one question to asyncio: about 0.3 µs where no loop is running, against 0.12 ms for an in-process call (Context, point 8). The build pull request measures it on the connector itself (K10).
- An async view under WSGI, a script and a notebook that call directly are reported although they stall nobody else. The message says what is true there too: the loop is held until the call ends.
- An action that runs in-process inside a reported call has its own calls reported, at lines of the provider's code that are not at fault. The first report, at the caller's line, is the one to act on; the others stop with it.
- The implementation's own suite makes warnings errors, so its test host and the tests that call in a coroutine change with the build: those that call directly on purpose assert the report, and the others make their calls through `sync_to_async`, as the guide asks.
- The guide's paragraph "Calls from async code" gains the report, its category, the filter that silences it and the filter that turns it into a refusal. It also names asyncio's debug mode, which reports any step that holds the loop for 0.1 seconds or more.
- 0028's open question 5 is answered: the call is reported, not refused, and `DJANGO_ALLOW_ASYNC_UNSAFE` is not read. 0028's Decision 8 and 0017's Decision 9 stand as written.

## Build plan

One pull request, into `release/0.2.0`. It marks this record Accepted and closes #252.

**`feat: warn on a connector call made on a running event loop`**

- `src/neolith/_connector.py`: the report at the start of `Connector._call` (Decisions 1, 3 and 4). `src/neolith/_context.py`: the class `BlockingCallWarning`, beside `UsageError`. `src/neolith/__init__.py`: the export (Decision 2).
- `docs/django-host.md`: the paragraph "Calls from async code" and the list of the host's cases (Consequences). `docs/site/limits.md`: the limit on a direct call says that the call is reported. `scripts/docs.py`: the new name, in the reference's group of errors, so that the API reference lists it from its docstring.
- Tests, all of the implementation, none of the conformance suite (Decision 7):
  - a direct call in a coroutine is reported with the category, the message and the calling test's file and line, and has the outcome it has without the report, in-process and over HTTP;
  - no report from a sync caller, in a request or in a command scope, or through `sync_to_async` in either `thread_sensitive` mode; a report from a command scope opened in a coroutine;
  - under Python's `default` action, several calls of one action from one line give one warning, a call from a second line gives a second, and a call of another action from the first line gives a third; two calls of one action give the same message;
  - under an `error` filter the call raises `BlockingCallWarning`, the root's principal is still unresolved, a later call through `sync_to_async` succeeds, and the parent's occurrence count is unchanged;
  - a call made in no scope, in a coroutine, is reported and then raises `UsageError`;
  - an async view is reported under WSGI and under ASGI; a call an action makes in-process inside a reported call is reported at its own line;
  - a call from a package whose name starts with `neolith`, such as `neolith_billing`, is reported at its own line;
  - with `DJANGO_ALLOW_ASYNC_UNSAFE` set, the report is unchanged.
- The test host (`tests/host_apps/web/views.py`, `tests/host_apps/web/principals.py`), the tests that drive it (`tests/test_request_root.py`, `tests/test_request_principal.py`) and the tests that call in a coroutine themselves (`tests/test_command_scope.py`): as Consequences says.
- No specification file, no requirement ID, no check id.
- Changelog, under Added: a connector call made in a thread whose event loop is running issues the warning `neolith.BlockingCallWarning`, which names `sync_to_async`; the call's outcome is unchanged.

## Open questions

1. **A refusal, once calls can be awaited.** The record that brings an async connector (#268) says whether the synchronous form is then refused in a thread whose event loop is running. It would quote 0017 Decision 9 and 0023's Consequences, say what a loop that serves one request gets, and say whether the specification then gains a requirement (Decision 6).
2. **A finding before deployment.** `neolith check` reads source ([0030](0030-the-boundary-check-uses-the-standard-library-only.md)), and could report a connector call written directly in a coroutine function. It would find the line before any request does (K2), and would miss a call made in a sync helper that a coroutine calls. Not decided here.

## References

- Django 5.2 and 6.1.4: `django/utils/asyncio.py` (`async_unsafe`), `django/http/response.py` (`StreamingHttpResponse.__iter__`, `__aiter__`), `django/core/checks/async_checks.py` (`async.E001`), `django/core/handlers/asgi.py` (`ASGIRequest`); Django 6.1.4: `django/db/models/query.py` (`_values`); [Asynchronous support, async safety](https://docs.djangoproject.com/en/6.1/topics/async/#async-safety).
- asgiref 3.14.0: `asgiref/sync.py` (`AsyncToSync.__call__`, `SyncToAsync`).
- Python 3.13.5: `asyncio/base_events.py` (`slow_callback_duration`), `warnings.py` (`warn_explicit`, `_warn_unawaited_coroutine`); [`warnings`](https://docs.python.org/3/library/warnings.html), its categories, the default filter and `skip_file_prefixes`; [`logging.captureWarnings`](https://docs.python.org/3/library/logging.html#logging.captureWarnings); [Developing with asyncio, debug mode](https://docs.python.org/3/library/asyncio-dev.html#debug-mode).
- pytest: [How to capture warnings](https://docs.pytest.org/en/stable/how-to/capture-warnings.html).
- Playwright for Python: [`playwright/sync_api/_context_manager.py`](https://github.com/microsoft/playwright-python/blob/main/playwright/sync_api/_context_manager.py).
- Home Assistant: [`homeassistant/util/loop.py`](https://github.com/home-assistant/core/blob/dev/homeassistant/util/loop.py) and [`homeassistant/block_async_io.py`](https://github.com/home-assistant/core/blob/dev/homeassistant/block_async_io.py); [Blocking operations](https://contributors.home-assistant.io/core/internals/blocking-operations/).
