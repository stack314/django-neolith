# Neolith

Deploy Django apps, not Django projects.

**Status: beta (0.1.2). The API may change before 1.0.**

Neolith lets a Django app run inside a shared process or as its own service without changing its code. Apps talk to each other only through typed contracts, so the same code and the same tests hold in both arrangements. Neolith is defined by a specification written independently of Django and Python, and django-neolith is its reference implementation (ADR 0015).

## What this version does

- **Contracts** (spec 01). A contract and its actions are declared on a `Protocol` class and checked when the module is imported, with typed errors and the portable forms of ADR 0019.
- **Calls cross as JSON, in-process too** (ADR 0007). Every request, reply and error detail is written and read through its declared type, so an in-process call carries exactly what a remote one does.
- **The call context** (ADR 0017). An implementation's action can read the principal, the trace, the deadline and the idempotency key of the call it serves.
- **The request principal** (ADR 0023). Ordered principal backends in `NEOLITH["PRINCIPAL_BACKENDS"]`, such as `neolith.principals.DjangoUserBackend` for the logged-in Django user, name who a request is for, and `PrincipalMiddleware` fixes that principal for the request's calls.
- **App declaration and the host's set-up** (spec 05). An app declares the contracts it provides and requires on its `NeolithAppConfig`. When Django loads the apps, the host resolves each required contract to a provider and checks each implementation, and `connect()` returns a connector to a contract by its identity.
- **One database per app** (ADR 0009). `neolith.routers.AppRouter` keeps each app's data on a database alias of its own.
- **The HTTP transport** (spec 03). A connector sends a contract's calls to a provider that another host serves, with a token signed by the calling app's key. The host serves its own contract endpoints and an OpenAPI 3.1.2 document at `/.well-known/neolith/openapi.json`.
- **`local-first` routing** (spec 02). A contract version with two or more providers tries them in order, and an idempotent call moves to the next on `unavailable`, within its one deadline.
- **The conformance suite** (spec 06). Each contract case runs over the in-process and the HTTP transports, and both must give one outcome.
- **One app alone** (spec 05). `neolith run <app>` boots apps from their declarations and serves them, `neolith migrate <app>` applies each app's migrations to its own database, and `neolith manage <app>` runs Django's commands and the apps' own in the same host.
- **The boundary check** (ADR 0030). `neolith check`, or `manage.py checkapps`, reports before deployment what the hosted apps do across an app boundary, such as a relation to another app's model.

The [changelog](project/changelog.md) lists every change, and the [roadmap](project/roadmap.md) gives the content of 0.2.0, a proposed order for what follows it and, as history, the steps to 0.1.

## Where to read next

- [Concepts](concepts/index.md): apps, contracts, connectors and modes.
- [Limits](limits.md): what this version does not do, and what to do today.
- [API reference](reference/index.md): every name the `neolith` package exports.
- [Specification](spec/index.md): what any implementation does, with an ID for each requirement.
- [Decision records](adr/index.md): why the design is as it is.
- [Project](project/index.md): vision, principles, roadmap, open questions and how to contribute.

```{toctree}
:hidden:

concepts/index
limits
reference/index
spec/index
adr/index
project/index
```
