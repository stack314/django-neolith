# 0042. The host does not guard or report a view-level cache; a view whose page the principal may shape asks for the backends' request inputs itself, with `vary_on_principal`

- **Status:** Accepted
- **Accepted:** 2026-12-23
- **Date:** 2026-12-22
- **Narrows:** [0023](0023-a-request-principal-comes-from-ordered-backends.md) (two sentences of Decision 6 and two of the record's consequences; Decision 4 here). When this record is accepted, 0023 gains `Narrowed by 0042 (Decision 4)` under its status (D2); nothing else in it changes.
- **Leaves unchanged:** APP-60; the principal middleware and its response phase; every key of `NEOLITH`; every check id and every finding of `neolith check`, so `neolith.W106` stays unassigned; every byte of a response from a view that does not use the new decorator. One requirement changes its words, APP-61, one is added, and one sentence of spec 05's prose changes (Decision 5).

The requirement this record adds is APP-72, numbered by the pull request that added it (P5). In this record, a *view-level cache* is a cache that stores a view's response at the view, before any middleware's response phase; Django's `cache_page` is the one Django ships.

## Context

[0023](0023-a-request-principal-comes-from-ordered-backends.md) Decision 6 has the principal middleware add the backends' declared request inputs to `Vary` in its response phase, and names what that cannot cover: "A cache between the calling code and this middleware stores before the patch. `cache_page` is one: it stores at the view." The [Django host notes](../django-host.md) give the fix, `vary_on_headers` inside `cache_page`, and the consequence.

The measurement behind #254, on 0.1.2, under WSGI and ASGI: a view under `cache_page(60)` with no `vary_on_headers` made a contract call. One user read it. The stored page was then served to a second user and to a request with no user. The view ran once for the three requests.

Plain Django has the same outcome for a view under `cache_page` that reads `request.user`. Two things are particular to a host:

- **Nothing in the view names the user.** The principal is attached to the request's root at the first connector call (0017 Decision 4). The view's own code does not read `request.user`, so nothing in it prompts its author to vary.
- **The names to vary on are not the author's to know.** The fix in the host notes writes `"Authorization"` and `"Cookie"` into an app's view. Those are the Django-user backend's inputs. The list of backends is the deployer's setting, `NEOLITH["PRINCIPAL_BACKENDS"]`, and the union of their inputs is fixed at set-up and has no public name. In a host whose backend declares another header, the documented fix leaves the exposure in place; in one whose backend declares `("*",)`, no list of header names is right, only `"*"`. An app is written once and hosted in more than one host (principles 1 and 3).

One more fact shapes the answer. The host resolves a principal for every root that makes a call, and cannot tell a page the principal *shaped* from a page whose calls only *carried* it. An action reads the principal in its own code, and no declaration says whether its reply depends on it. In this architecture a view reaches another app's data only through a connector, so a page that is the same for every reader, such as a list that one `<contract>.v1` action returns to anyone, is also a page that made a call.

### What Django does

Read at 6.1.4 and on the `stable/5.2.x` branch; paths are relative to the `django` package. The points marked *(trial)* were run on 6.1.4, in plain Django, with a cookie standing for the principal.

1. `cache_page` is `CacheMiddleware` applied to one view (`views/decorators/cache.py`; `utils/decorators.py`, `make_middleware_decorator`). On a miss it runs the view and then the middleware's `process_response`, at the view. For a response with a `render` method, such as a `TemplateResponse`, it puts `process_response` off until the response has been rendered.
2. `UpdateCacheMiddleware.process_response` builds the key from the URL and from the request's values of the headers that the response's `Vary` names at that moment, and records that list of headers for the URL, which the next look-up reads (`utils/cache.py`, `learn_cache_key` and `get_cache_key`). It stores nothing for a streaming response, for a response that sets a cookie while it varies on `Cookie`, for `Cache-Control: private`, `no-cache` or `no-store`, or for `Vary: *`. Each of these is read from the response. Before it builds the key it adds `Authorization` to `Vary` itself, when the request has that header and the response is not marked `public` (0023, fact 10). So requests that all carry `Authorization` are kept apart by its value with no decorator, while a page first stored for a request without the header is served to one that has it *(trial)*.
3. Whether it stores at all is read from one attribute of the request, `_cache_update_cache` (`middleware/cache.py`, `_should_update_cache`), which `FetchFromCacheMiddleware.process_request` sets on a miss. The site-wide cache middleware and `cache_page` are the same classes and read the same attribute. Django's documentation does not name it.
4. `SessionMiddleware` adds `Vary: Cookie`, and sets the session's cookie, in its response phase (`contrib/sessions/middleware.py`), so after a view-level cache has stored. The rule of fact 2 on a response that sets a cookie therefore does not see the cookie of a login made in the view.
5. Django's documentation says of `cache_page`: "It does not automatically vary by authentication, sessions, cookies, or other request-specific state", under the heading "Responses are cached before response middleware runs" (6.1, *The per-view cache*). Ticket [#15855](https://code.djangoproject.com/ticket/15855), "cache_page decorator bypasses any Vary headers set in middleware", is open and accepted; its report says: "I can't see a reasonable way of fixing this that maintains the current semantics of the cache_page decorator."
6. Django has this ordering problem for its own CSRF middleware, and answers it with a decorator placed inside `cache_page` that does the middleware's work at the view: "on any views that will require a CSRF token to be inserted you should use the `django.views.decorators.csrf.csrf_protect()` decorator first" (*Using CSRF protection with caching*).
7. Django's system checks for caches are `caches.E001`, `caches.W002` and `caches.W003` (`core/checks/caches.py`). None reads a view.
8. Django once had a setting that kept the cache middleware from storing a page for a logged-in user, `CACHE_MIDDLEWARE_ANONYMOUS_ONLY`. It was removed; ticket [#15201](https://code.djangoproject.com/ticket/15201) calls it "tricky to implement correctly" and points to `Vary: Cookie` as what keeps users apart.

The trial, with four requests to each view: the first user, the first user again, a second user, and no user.

| The view, under `cache_page(60)` | Runs | Who got which page |
|---|---|---|
| a page per user, no `Vary` | 1 | all four got the first user's page |
| the same, with the names added inside `cache_page` | 3 | each their own; the first user's second request came from the cache, with the names on it |
| the same, with the names added outside `cache_page` | 1 | all four got the first user's page |
| the same, with `*` added inside | 4 | each their own; nothing was stored |
| a template response whose rendering first reads the user, with the names added only when the user was read by the time the view returned | 1 | all four got the first user's page |
| the same, with the names added always | 3 | each their own |
| an async view under ASGI, names added inside | 3 | each their own |
| a page that is the same for everyone, no `Vary` | 1 | one stored page for all |
| the same, with the names added inside | 3 | one stored page per user |

Two more trials do not fit the table:

- **A view that logs a user in when the request has none, and shows that user.** Under `cache_page(60)`, with the names added inside, two requests with no cookie ran it once, and the second got the first one's page. Under the site-wide cache middleware it ran twice, each request got its own page, and nothing was stored, because the login's cookie is on the response by then.
- **Another header.** With `x-user` standing for the principal and added inside `cache_page`, requests with two values and with none each got their own page, and a repeat came from the cache.

### What other systems do

- **Django REST framework** documents the same fix as Django: `vary_on_cookie` or `vary_on_headers("Authorization")` under `cache_page`, by the author's hand.
- **ASP.NET Core**'s output caching does not store by default when the request is authenticated: "Responses to authenticated requests aren't cached."
- **Varnish**'s built-in VCL passes a request that has `Authorization` or `Cookie` to the backend and stores nothing for it.

The last two are caches deciding about their own store. The host is not the cache here: the cache is Django's, and the deployer's or the author's to place.

## Options

1. **Documentation only.** The host notes and the limits page (#248). Nothing to build. The documented fix stays wrong in a host with another backend.
2. **A warning from `neolith check`**, `neolith.W106`, for a view under `cache_page` that calls a connector and sets no `Vary`. The debate behind this record started from it.
3. **A guard at run time:** the host keeps a view-level cache from storing a page whose root started a search.
4. **A refusal at run time:** a root's first call made under a view-level cache fails.
5. **A response header** on a page whose request resolved a principal, such as `Cache-Control: private`.
6. **A decorator of the library's**, placed inside the view-level cache, that adds the host's union of declared inputs to `Vary` at the view.

## Decision

Option 6, and nothing of options 2 to 5. The reading of the code turned the starting point over: a warning needs the host to know which pages the principal shapes, and it does not.

### 1. The host adds no guard, no refusal, no header and no finding for a view-level cache

A view under a view-level cache that makes a contract call and does not vary is stored and served as on 0.1.2. `neolith check` reports nothing about it, set-up checks nothing about it, and no response gains a header the host did not add on 0.1.2. What 0023 Decision 6 lists under "What the host cannot keep" stays what the host cannot keep.

Whether a cached page may be shared is the view author's statement, made in the view's decorators: with `vary_on_principal` inside the cache, the page is kept apart by the request inputs the backends declare (Decision 2); without it, the author states that the page is the same for every principal, also for a request with none.

Alternatives weighed:

- **The warning (option 2).** It would be the one prompt at the place an author works. It needs three judgements, and each fails in a way that matters.
  - *"Calls a connector" is not "shaped by the principal".* A page built from another app's data calls a connector whether or not it is the same for every reader. `cache_page` is where such a page can be stored once for all: under the site-wide cache middleware the host's names already split it by the declared inputs (APP-60). The warning would name the cached views that use the cache as intended.
  - *A wrong warning cannot be quieted without harm.* The check has "no per-line or per-import exemption" (0030 Decision 6). The one edit that ends the warning, adding the names, turns one stored page into one for each value of the declared inputs (the table's last two rows).
  - *The check cannot see the call.* It follows names a file binds by its top-level imports, and "a callee from another module" is a blind spot (0030 Decision 5). A view that calls through a helper passes; the repository's own cached test view does (`tests/host_apps/web/principals.py`, through `tests/request_site.py`).
  - *Seeing the cache needs Django's private structure.* Read from source, the check misses `cache_page` applied in a URLconf or under another name. Read from the view objects, the cache middleware sits two closures inside the function `make_middleware_decorator` builds, which Django does not document; #245 exists to rely on fewer such names.
  - No Django check reads a view (fact 7), and principle 7 puts running over linting: a quiet check would say nothing about a cached template fragment or a value kept through the low-level cache API, which have the same exposure.
- **The guard (option 3).** The one handle is the request attribute of fact 3, which is private, and the same attribute decides for the site-wide middleware. Cleared at the root's first search, it would stop the store for every page that makes a call: a page that is the same for everyone, a page correctly varied as the host notes say, and, unless the host set it back before that middleware's response phase, every page under the site-wide middleware. Two tests of the repository assert that a user's second request is served from the cache in those last two cases (`tests/test_request_principal.py`). Everything else Django reads to decide is on the response (fact 2), which a connector call made inside the view cannot reach.
- **The refusal (option 4).** The host would have to see the cache from inside a call. The attribute of fact 3 is set on a miss under the site-wide middleware too, so it does not tell the two apart, and a refusal would fail the same three kinds of page that the guard would stop storing. Django withdrew its own setting of this kind (fact 8).
- **The header (option 5).** The principal middleware would set it in its response phase, which is after a view-level cache has stored, as its `Vary` is. For caches outside the host it is 0023's open question 8, which this record does not touch.
- **Documentation only (option 1).** Honest about the exposure, and it is what Django does (fact 5). It leaves a fix in the notes that names the deployer's headers in the author's code.

The cost: nothing prompts the author. A view under a view-level cache whose page the principal shapes, and whose author adds nothing, can serve one user's page to another, as on 0.1.2 and as in plain Django. The documentation carries the whole of the prompt: the host notes, the limits page and the decorator's own reference.

### 2. `vary_on_principal` adds the host's declared request inputs at the view

`neolith.principals.vary_on_principal` is a view decorator, used without arguments. It is the form Django uses for its CSRF middleware (fact 6), and the shape of Django's own `vary_on_cookie`.

- **What it adds.** To each response the view returns, it adds the union of the request inputs of the host's configured backends: the same union, added with the same function, `patch_vary_headers`, as the principal middleware's patch (0023 Decision 6). A name already in `Vary` is kept as written. With `*` in the union the header becomes `Vary: *`, and Django's caches then store nothing (fact 2).
- **What that gives.** A cache that keys on `Vary` then serves a stored page only to a request that was sent with the same values of the declared inputs. It is a rule about requests, not about principals; where the two differ is under *What it does not do*.
- **Always.** It adds them whether or not a search has started for the root, and whatever the response holds. The trial shows why: a template response is rendered after the view returns, so a first call made while it renders starts the search after the decorator has run.
- **With no backend** the union is empty and it adds nothing.
- **When it reads the host.** Each time the view runs, never when the module is imported: a decorator runs at import, before set-up. When no set-up of the host has passed, the view raises `neolith.UsageError`, as a connector call made then does, and returns no response. Returning the response without the names would be the unsafe direction.
- **What it does not do.** It reads nothing of the request and starts no search, so it reads no session (0017 Decision 4, *Cost*). Its cost is one header patch on each response of a view that asked for it. It leaves three gaps:
  - It does not see a change of user made while the view runs. A view that logs a user in and then calls is stored under the inputs the request came with, and the next request with the same inputs gets that user's page; such a view is not cached at the view. `vary_on_headers` has the same gap.
  - It does not see a session that ends on the server. A request with that session's cookie gets the stored page until the entry expires, as under every cache that keys on `Vary`.
  - It adds what the backends declare. A header a backend reads and does not declare is not among the names, here as in the middleware's patch (0023 Decision 3).
- **Views.** A sync view stays sync and an async view stays a coroutine function. A class-based view takes it through `method_decorator`, as it takes Django's.
- **Where it goes.** Inside the view-level cache: `cache_page(60)(vary_on_principal(view))`. Placed outside, the cache has stored a plain response before it runs (the trial's third row); a response rendered after the view returns still gets the names, because `cache_page` puts its store off until then. The host cannot check the order.

The host notes change with it. A view under `cache_page` whose page the principal may shape uses `vary_on_principal` inside `cache_page`, or is not cached there; a view that logs a user in is not cached there with it either. `vary_on_headers("Authorization", "Cookie")` adds the same names in a host whose backends declare those two, as the Django-user backend does, and leaves a name out in a host whose backends declare another.

Alternatives weighed:

- **Add the names only when a search has started**, as the middleware's patch does. APP-61 would stand as written, and a decorated view that made no call would stay shared. It fails for a response rendered after the view returns (the trial's fifth row) unless the decorator copies Django's deferral for such responses, and for any search that starts between the decorator and the cache. What a cached page varies on should not depend on when the call happened.
- **A wrapper of `cache_page`**, such as one decorator that takes the timeout and does both. The order could not be got wrong. It would copy `cache_page`'s parameters and follow Django's changes to them, and it would serve that one cache, where a `Vary` decorator serves any cache that keys on `Vary` at the view (principle 10).
- **A public name for the union**, for an author to pass to `vary_on_headers`. `vary_on_headers` takes its names when the module is imported, before set-up has fixed the union, so each author would write the wrapper this record ships.
- **`neolith.vary_on_principal`, at the top level.** One import beside `connect`. The top level holds the vocabulary of contracts and calls, and nothing of Django's request and response; `neolith.principals` already documents the request inputs and what `Vary` does with them.

The cost: one more public name to keep. A decorator placed outside the cache, or left off, is silent. A decorator on a page that is the same for everyone stores one page for each value of the inputs. `Vary: Cookie` keys on the whole `Cookie` header, so a cookie that has nothing to do with the session also splits the entries; that is `Vary`'s cost in Django, with or without a host.

### 3. A decorated view serves as the same app

A view serves as the same app, and gets the same `neolith.W001` or `neolith.W102` finding, with and without the decorator. The rule that binds a root to an app follows a wrapper whose code is no app's (0017 Decision 4; the host notes, *Which app*), and the library's own wrapper is treated as one. Without this, a wrapper defined in an installed app that is not hosted would count as the code that runs: a decorated project view would serve as `neolith`, and `neolith.W102` would say nothing about it. The host notes say today that "A wrapper defined in an installed app other than Django's own is that app's code unless its link leads into hosted code"; the library's own wrapper becomes the exception to it. Spec 02 needs no change: the library is no app in its sense, and it already takes a wrapper whose code is in no app for the code it wraps (after TRN-57).

### 4. The narrowing of 0023 (D2)

Four sentences of 0023 are narrowed. Decision 6's step 3, "When no search started, it adds nothing", is about the middleware's own response phase and stands as written.

- Decision 6: "Because of step 2 there is one place where `Vary` is patched, and it is inside the deployer's cache middleware and inside `SessionMiddleware`, whose response phase then saves whatever `get_user` changed in the session." It reads, from this record on: Because of step 2 there is one place where the host patches `Vary` on its own account, the principal middleware's response phase, and it is inside the deployer's cache middleware and inside `SessionMiddleware`, whose response phase then saves whatever `get_user` changed in the session. A view that uses `vary_on_principal` has the same names added earlier, at the view.
- Decision 6, *What the host cannot keep*: "The documentation has to say that a view under `cache_page` that makes a contract call adds `vary_on_headers` for the declared inputs, or is not cached." It reads: the documentation has to say that a view under `cache_page` whose page the principal may shape adds the declared inputs with `vary_on_principal`, inside `cache_page`, or is not cached there, and that a view that logs a user in is not cached there.
- Consequences: "A deployer who uses Django's cache middleware places it before the principal middleware, which the host checks, and one who uses `cache_page` on a view that calls adds the declared inputs with `vary_on_headers`, which the host cannot check." Its first half, on Django's cache middleware, stands. Its second half reads: and the author of a view under `cache_page` whose page the principal may shape adds the declared inputs with `vary_on_principal`, which the host cannot check.
- Consequences, on the specification: "and it adds nothing to any other response". It reads: and it adds nothing to any other response, unless the code that handles the request asks for the names (Decision 5).

### 5. What the specification says

Spec 05, under *A request's principal*. One requirement changes its words, and one is added after it:

> **APP-61.** A host MUST NOT add to the `Vary` header of a response when no search has started for its request root, unless the code that handles the request asked for the names (APP-72).

> **APP-72.** When the code that handles a request asks for them on a response it produces, a host MUST add the names of APP-60 to that response's `Vary` header at the point where the code asks, whether or not a search has started for the request root, or make the header `*` as APP-60 says.

The paragraph after them ends: "A cache placed inside the host, between the code that handles the request and the point where the host adds the names, stores a response before they are added; the host cannot reach it." One sentence is added to it: "Code whose response such a cache stores, and whose response the principal may shape, asks for the names itself (APP-72)."

APP-60 does not change, and nothing is withdrawn. Both requirements join draft 0.1 of the specification, the version it is at. No case is added to the neutral case files, which hold contract cases; django-neolith's own tests cite the two IDs (Decision 6).

### 6. Tests

For the build pull request. Each case on the test host runs on WSGI and ASGI.

- **As plain functions, with a union given and no host:** the names are added and a name already present is kept as written; an empty union adds nothing; `("*",)` gives `Vary: *`, and a toy view under `cache_page` with it is run for every request. A toy view under `cache_page` with `("x-user",)`, a header Django adds to no `Vary` itself, never shares an entry between two values or between a value and none, and a repeat is served from the cache.
- **On the test host**, whose union is `authorization` and `cookie`, with a sync and an async view under `cache_page` with `vary_on_principal` inside:
  - two logged-in users, each with their own session cookie, and a request with no cookie never share an entry, and a user's second request is served from the cache with the names on it (APP-72);
  - the same for a class-based view through `method_decorator`, and for a template response whose rendering makes the root's first call;
  - a decorated view that makes no call returns the names, and no search starts: the session is not read (APP-72, APP-57);
  - an undecorated view that makes no call gets no `Vary` from the host (APP-61, as today).
- **No host:** a decorated view called while no set-up has passed raises `neolith.UsageError`.
- **Which app (Decision 3):** a decorated view of a hosted app serves as that app; a decorated project view in no app has no calling app, and `neolith.W102` reports it at the same place as without the decorator.
- **The limits, pinned**, on the test host: a view under `cache_page` with no `Vary` runs once for a first user, a second user and a request with no user, all told apart by the cookie; and a decorated view under `cache_page` that logs a user in and then calls runs once for two requests with no cookie. The cases cite no requirement. They pin Django's order (facts 1 and 4); when one fails, Django has changed that order and the notes are read again.

## What a host that works on 0.1.2 sees after upgrading

- Nothing changes in any response, any check, any message or any setting.
- `neolith.principals` has one new name, `vary_on_principal`.
- A view that used `vary_on_headers("Authorization", "Cookie")` inside `cache_page`, as the 0.1 notes said, works as before. In a host whose backends declare another input, it should change to `vary_on_principal`; the notes say so.

## Consequences

- An app's cached view no longer names the deployer's headers. A change of the host's backends changes what its cached pages vary on, with no edit of the app (principle 3).
- A page served from a view-level cache leaves the host with the names on it, because they were stored with it. Without the decorator, a stored page leaves with no `Vary` from the host: on a hit the view does not run, so no search starts and the middleware adds nothing.
- The exposure stays for a view whose author adds nothing, for a view that logs a user in while it runs, with the decorator or without, and for every cache that does not key on `Vary` at the view: a template fragment, a value kept through the low-level cache API, a third-party page cache with its own key. The limits page (#248) says so in its line on this limit, and points to `vary_on_principal`.
- The host's public surface gains one name. The check gains no finding, and `neolith.W106` stays free for a later record.
- If Django changes `cache_page` to store after the middleware's response phase, as #15855 discusses, the host's own patch reaches that cache, and the decorator becomes redundant and stays harmless.

Follows principles 1 (*the app over the project*), 3 (*configuration over code changes*), 10 (*Django-native over framework-new*) and 12 (*small core over broad features*), and principle 7 (*running over linting*) in refusing the warning.

## The build plan

One pull request into `release/0.2.0`.

1. **`feat: add vary_on_principal for a view under a view-level cache`.** Decisions 2 to 6, with APP-61 changed and APP-72 numbered there. Files:
   - `src/neolith/principals.py` (the decorator, and its name in `__all__`), `src/neolith/_principal.py` (the patch as a plain function of a union and a response, if the decorator and the middleware are to share it) and `src/neolith/_serving.py` (Decision 3);
   - `spec/05-app-declaration.md` (Decision 5);
   - `docs/django-host.md`: the cache sentences of *The principal middleware*, with the view that logs a user in; in *A wrapper's own code* and *Wrappers*, the library's own wrapper as the exception of Decision 3; in *Principal and `Vary`*, "a response whose root started none gains nothing", which holds for the middleware's patch and not for a decorated view; and the conformance cases, where "a page that makes no connector call gets no `Vary` from the host" is about a page that did not ask. The limits page's line too, if that page has merged by then;
   - `tests/test_principal_backends.py`, `tests/test_request_principal.py`, `tests/test_serving.py` and `tests/test_check_views.py` (Decision 6), with `tests/host_apps/web/principals.py` and `tests/request_urls.py` for the views;
   - this record and `docs/adr/README.md`, marked Accepted; 0023, with its `Narrowed by 0042 (Decision 4)` line.

   It closes #254. Its changelog line is under *Added*.

## Open questions

1. **A finding for a cached view.** It needs the host to know which replies the principal shapes. A declaration on an action that its reply is the same for every principal would give the check something to read; no record proposes one. Reports from adopters of a forgotten decorator would be the reason to weigh it.
2. **`Cache-Control: private`** on a response whose root resolved a principal stays 0023's open question 8.
3. **Caches that do not key on `Vary`.** Whether the library should offer the principal's identity as part of a cache key, for a template fragment or the low-level API, is not asked by any measurement so far.

## References

- Django: [the per-view cache](https://docs.djangoproject.com/en/6.1/topics/cache/#the-per-view-cache) and [using `Vary` headers](https://docs.djangoproject.com/en/6.1/topics/cache/#using-vary-headers); [using CSRF protection with caching](https://docs.djangoproject.com/en/6.1/howto/csrf/#using-csrf-protection-with-caching); tickets [#15855](https://code.djangoproject.com/ticket/15855) and [#15201](https://code.djangoproject.com/ticket/15201).
- Django REST framework: [caching](https://www.django-rest-framework.org/api-guide/caching/).
- ASP.NET Core: [output caching middleware](https://learn.microsoft.com/en-us/aspnet/core/performance/caching/output). Varnish: [the built-in VCL](https://github.com/varnishcache/varnish-cache/blob/master/bin/varnishd/builtin.vcl), `vcl_req_authorization` and `vcl_req_cookie`.
- [RFC 9111](https://www.rfc-editor.org/rfc/rfc9111#section-4.1), section 4.1: the cache key and `Vary`.
