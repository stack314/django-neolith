# The example: a lending library

Two small apps, run three ways with the same app code. `catalog` keeps the titles of a library and provides the contract `catalog.v1`: `find` shows a title and how many copies are free, and `hold` takes one copy. `lending` has no database; it answers `GET /titles/<isbn>` and `POST /holds/<isbn>` by calling `catalog.v1`, and it imports `catalog.contracts` and nothing else of catalog.

What changes between the ways to run them is the deployer's settings module and its environment, which are the files in `hosts/`. The apps are not edited, and neither is the code that calls them. `neolith check` holds each app to that boundary before it is deployed: it reads the apps of the host it is given, so a reach into catalog's code is found where catalog is hosted too, which is `hosts.one_host`, and not under a host of lending alone, where such an import at module level stops the check at Boot instead, and one inside a function passes.

Every command runs from this directory, because `neolith` finds the apps and the settings module from the working directory. The data of the hosts is kept in `.data` here unless `EXAMPLE_DATA` names another directory. The ISBNs below are the three titles the second migration of catalog adds.

## Attached: one host, both apps

`hosts/one_host.py` hosts both apps in one process, so lending calls catalog in-process. It reads no secret and no address.

```
neolith check catalog lending --settings hosts.one_host
neolith migrate catalog lending --settings hosts.one_host
neolith run catalog lending --settings hosts.one_host --bind 127.0.0.1:8000
```

In another terminal:

```
curl http://127.0.0.1:8000/titles/9780486284736
curl -X POST http://127.0.0.1:8000/holds/9780486284736
```

The first answers `{"isbn": "9780486284736", "name": "Frankenstein", "copies_free": 1}`; the second takes the copy, and the next one answers 409 with `{"kind": "conflict"}`.

## Detached: one host for each app

`hosts/catalog_alone.py` hosts catalog alone and serves `catalog.v1` over HTTP. `hosts/lending_alone.py` hosts lending alone and calls catalog at the address `EXAMPLE_CATALOG_URL` names. They share a key, which lending signs its calls with and catalog checks; both read it from `EXAMPLE_LENDING_SECRET` and stop at start-up, naming the variable, when it is missing. Make one for the run, and keep it out of command lines and files:

```
export EXAMPLE_LENDING_SECRET=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')
```

Holds stay in `.data`, so stop the attached host and remove that directory first; the copies are then as at the start. In the first terminal:

```
neolith migrate catalog --settings hosts.catalog_alone
neolith run catalog --settings hosts.catalog_alone --bind 127.0.0.1:8001
```

In the second, with the same secret in the environment:

```
export EXAMPLE_CATALOG_URL=http://127.0.0.1:8001
neolith check lending --settings hosts.lending_alone
neolith run lending --settings hosts.lending_alone --bind 127.0.0.1:8002
```

The same two requests, to port 8002, give the same answers as above. The catalog host's log now shows each as a `POST /catalog/v1/...` request: the call went over HTTP. Stop catalog and `hold` answers 503 with `{"kind": "unavailable"}`.

## Both at once: one host attached, the same app detached, and a host in front

A host never calls an app both in-process and remotely, so running an app attached and detached at once is an arrangement of three hosts, which share one catalog database:

- A, `hosts/primary.py`, holds both apps. Lending calls catalog in-process there, and the host also serves `catalog.v1` over HTTP, as every host serves the contracts it provides.
- B, `hosts/catalog_alone.py`, is catalog alone, the host of the detached part, on the same database as A.
- C, `hosts/front.py`, is lending alone. It lists A and B in `EXAMPLE_CATALOG_URLS`, in the order it prefers, under the routing policy `local-first`. Its log, on standard error, shows each routing and transport decision as a line starting `neolith: routing:`.

The hosts share the key, which stays in `EXAMPLE_LENDING_SECRET` as in the detached part, and the data directory, which is `.data` here. Remove it first, so that the copies are as at the start, and migrate once, from A, before either starts:

```
neolith check catalog lending --settings hosts.primary
neolith migrate catalog lending --settings hosts.primary
```

In three terminals, with the secret set in each. A and B run on ports 8000 and 8001; B is started as in the detached part, with `--bind 127.0.0.1:8001`, and A is:

```
neolith run catalog lending --settings hosts.primary --bind 127.0.0.1:8000
```

The third, C, names both:

```
export EXAMPLE_CATALOG_URLS=http://127.0.0.1:8000,http://127.0.0.1:8001
neolith check lending --settings hosts.front
neolith run lending --settings hosts.front --bind 127.0.0.1:8003
```

A request to A, port 8000, stays in-process: A logs no `POST /catalog/v1/...`. A `POST /holds/<isbn>` to C, port 8003, is served by A, which logs the `POST`. Now stop A. A `GET /titles/<isbn>` to C is answered through B, which shows A's hold, and C logs `trying provider 2` once: `find` is idempotent, so it moves to the next provider. A `POST /holds/<isbn>` to C answers 503 with `{"kind": "unavailable"}`, and C logs `is not idempotent, so the call is not moved`: `hold` may have run, and it does not move.

**Moving catalog out of A.** A migration is a reorder of C's list, then dropping A from it, then dropping catalog from A. Stop C and start it again with B first, and a hold is served by B:

```
export EXAMPLE_CATALOG_URLS=http://127.0.0.1:8001,http://127.0.0.1:8000
neolith run lending --settings hosts.front --bind 127.0.0.1:8003
```

Then C stops listing A. A list of one origin takes no policy, so the module leaves it out:

```
export EXAMPLE_CATALOG_URLS=http://127.0.0.1:8001
neolith run lending --settings hosts.front --bind 127.0.0.1:8003
```

Now nothing lists A for catalog, and A can drop it. Stop A and run it as lending alone, under the same module, with B as its one provider:

```
neolith run lending --settings hosts.front --bind 127.0.0.1:8000
```

It answers through B, and so does C.

## In production: a WSGI or ASGI server

`neolith run` is a development server. It does not reload when a file changes, so start it again after an edit, and it serves no static files. In production, a WSGI or ASGI server of your choice serves the same host, from the same apps and the same module. This part serves the attached host.

Before a deployment, run two checks, then the migrate step:

```
neolith check catalog lending --settings hosts.one_host
neolith manage catalog lending --settings hosts.one_host -- check --deploy
neolith migrate catalog lending --settings hosts.one_host
```

The first is neolith's check of the app boundaries. The second is Django's check of the settings; here it warns of the security middleware that this host leaves out, and a warning does not fail it.

A server takes no apps and no `--settings`, so two variables name them:

```
export NEOLITH_APPS=catalog,lending
export NEOLITH_SETTINGS=hosts.one_host
```

Then start a WSGI server, such as gunicorn:

```
gunicorn neolith.wsgi:application --bind 127.0.0.1:8000
```

or an ASGI server, such as uvicorn:

```
uvicorn neolith.asgi:application --host 127.0.0.1 --port 8000
```

Neither comes with neolith; install the one you use. Holds stay in `.data`, so remove it and run the migrate step again before each server; the two requests of the attached part then give the same answers under each. A host that is refused, such as one whose migrate step was left out, answers no request: both servers print the refusal and end. The [host notes](../docs/django-host.md#serving-in-production) say what other servers need to end then, uvicorn with several workers among them.

The detached hosts are served the same way, each with its own apps, its own module and the `EXAMPLE_` variables it reads.

## Testing lending without catalog

`lending_tests/` tests lending's views with no catalog app and no database. Its settings module hosts lending beside a stand-in, a small app that provides `catalog.v1` with answers the tests pick. With `pytest` and `pytest-django` installed, run it from this directory:

```
python -m pytest
```

To test an app of your own this way, copy four things:

- `lending_tests/catalog/`, the stand-in: an app that declares the contract in `provides`, and a class that implements it. It imports `catalog.contracts` and nothing else of catalog, as lending does.
- `lending_tests/settings.py`, the host for the tests, which ends with a call of `build_settings`.
- `lending_tests/conftest.py`, which calls `neolith.testing.boot()` once, before the first request. A host whose apps have a database needs it.
- `pytest.ini`, which names the settings module.

A stand-in can end a call with any error kind the contract admits except `unavailable` and `timeout`. Only a host or a transport produces those two; raised by a stand-in, either reaches lending as `internal`. To see lending answer 503, stop catalog in the detached part above.

## What the example leaves out

- A host never calls catalog both in-process and remotely: it hosts it or lists a provider for it, not both.
- The hosts keep no sessions or cookies, so Django's CSRF protection has nothing to protect here, and they do not list its middleware. A host with sessions keeps it.
- Lending sends no principal, so catalog declares `principal_from=()`. Where lending acts for a user, catalog lists lending there.
- The key is neolith's shared-secret backend, which is for development. SQLite is shared by files on one machine; a deployment shares a server database and runs the migrate step from one place.
- The hosts answer to the loopback names alone. A deployment lists its own in `ALLOWED_HOSTS`, and its server or a proxy in front of it takes care of TLS and static files.
