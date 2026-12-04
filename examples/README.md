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

In the first terminal:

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

## What the example leaves out

- A host never calls catalog both in-process and remotely: it hosts it or lists a provider for it, not both.
- The hosts keep no sessions or cookies, so Django's CSRF protection has nothing to protect here, and they do not list its middleware. A host with sessions keeps it.
- Lending sends no principal, so catalog declares `principal_from=()`. Where lending acts for a user, catalog lists lending there.
- The key is neolith's shared-secret backend, which is for development, and the server is Django's development server. SQLite is shared by files on one machine; a deployment shares a server database and runs the migrate step from one place.
