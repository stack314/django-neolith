# Roadmap

0.1 has shipped. This page gives the content of 0.2.0, a proposed order for what follows it and, as history, the steps to 0.1. It gives no dates. The state of the work is in the milestones [0.2.0](https://github.com/stack314/django-neolith/milestone/9) and [1.0.0](https://github.com/stack314/django-neolith/milestone/10), and what each release holds is in the [changelog](../CHANGELOG.md).

## 0.2.0

0.2.0 closes gaps that showed when 0.1 was read as something to deploy. [#271](https://github.com/stack314/django-neolith/issues/271) lists its issues.

- **One host definition.** One definition starts a host in development and under a production server, and runs Django's commands ([#253](https://github.com/stack314/django-neolith/issues/253)).
- **Bounds on the call path.** Limits on the size of a reply and on the name lookups in flight ([#251](https://github.com/stack314/django-neolith/issues/251)), and an answer for a connector call made on a running event loop ([#252](https://github.com/stack314/django-neolith/issues/252)).
- **Per-user pages.** An answer for a page that is computed with a principal and stored by a view-level cache ([#254](https://github.com/stack314/django-neolith/issues/254)).
- **Wider proof.** The data-path tests on PostgreSQL ([#255](https://github.com/stack314/django-neolith/issues/255)), CI legs for the oldest supported Pydantic and for Django 6.0 ([#256](https://github.com/stack314/django-neolith/issues/256)), the Hypothesis cap removed ([#258](https://github.com/stack314/django-neolith/issues/258)), and tests of the Pydantic messages the code matches ([#261](https://github.com/stack314/django-neolith/issues/261)).
- **Upkeep.** CI, packaging and small fixes, a page that lists the [limits](site/limits.md), and a rule for what a patch release may contain ([#249](https://github.com/stack314/django-neolith/issues/249)).

## A proposed order after 0.2.0

This order is a proposal, not a commitment, and an issue can argue for another one. Each decision named here takes a decision record before the code it shapes ([S3](../CONTRIBUTING.md#before-you-start)).

1. **The record for production authentication** ([#262](https://github.com/stack314/django-neolith/issues/262)). It is written before events are built, so the token format changes once.
2. **Events and the outbox** ([spec 04](../spec/04-events.md)), with the host-side idempotency record ([#265](https://github.com/stack314/django-neolith/issues/265)). Both are about something delivered more than once. Events need a decision record of their own first ([open question 5](open-questions.md)).
3. **The other decisions held for 1.0**, in no order among themselves:
   - the calling apps each contract admits ([#263](https://github.com/stack314/django-neolith/issues/263));
   - hooks for contract calls, and what the call log and the trace carry ([#264](https://github.com/stack314/django-neolith/issues/264));
   - whether `connect()` carries the contract's type ([#266](https://github.com/stack314/django-neolith/issues/266));
   - the deprecation policy from 1.0 ([#267](https://github.com/stack314/django-neolith/issues/267));
   - an async form of connectors and actions ([#268](https://github.com/stack314/django-neolith/issues/268));
   - the public test seam for app authors ([#269](https://github.com/stack314/django-neolith/issues/269));
   - the format of an error body ([#270](https://github.com/stack314/django-neolith/issues/270)).
4. **Behind those**, in no order yet: `neolith detach` data moves, breaking-change detection, routing policies beyond `single` and `local-first`, and a gRPC transport.

## Roadmap to 0.1

0.1 is a walking skeleton: one app boots alone, two apps call each other through a contract over the in-process and the HTTP transport, and one test suite passes over both. Every step is a pull request that leaves the open release branch working. Each step names the specification documents it implements, so the spec is written alongside the code ([ADR 0015](adr/0015-specification-first-django-reference-implementation.md)).

| Step | Delivers | Spec |
|---|---|---|
| 1 | Package layout, `pyproject.toml`, lint, type checks, test harness. CI matrix per [ADR 0012](adr/0012-supported-python-and-django-versions.md): Django 5.2 on Python 3.12 and the newest supported pair, on x86-64 and arm64, with deprecation warnings as errors | — |
| 2 | Contracts: `@contract`, `@action`, portable types, typed errors, `@implements`, validation at import time | 01 |
| 3 | In-process transport with serialization round-trip; connector with `single` routing | 02 |
| 4 | App declaration and host: `NeolithAppConfig`, settings built from declarations, `neolith run <app>` boots one app on SQLite | 05 |
| 5 | HTTP transport: provider endpoints served by the host, OpenAPI at the well-known path, connector over the standard library's sockets and TLS, shared-secret tokens for the calling app, and the principal header | 03 |
| 6 | Conformance suite running every contract test over both transports; `local-first` routing and a failover test with two providers | 06, 02 |
| 7 | Boundary check: `neolith check` and `manage.py checkapps`, built on Python's own parser and Django's app registry ([ADR 0030](adr/0030-the-boundary-check-uses-the-standard-library-only.md)), report-only then enforced per app | 05 |
| 8 | Two small example apps under `examples/` showing attached, detached and both-at-once; the 0.1 proof | all |

Step 7 first assumed import-linter. [ADR 0030](adr/0030-the-boundary-check-uses-the-standard-library-only.md) builds the check on the standard library instead, so no step adds a library. A library a later step needs takes an Accepted decision record before that step lands ([K5](../CONTRIBUTING.md)).

Gate for releasing 0.1: verified on Python 3.15 with Django 6.1 ([ADR 0012](adr/0012-supported-python-and-django-versions.md)).

Deferred past 0.1: events and the outbox (spec 04), `neolith detach` data moves, breaking-change detection, routing policies beyond `single` and `local-first`, gRPC transport. The [proposed order](#a-proposed-order-after-020) places them.

## The public surface of 0.1

What an app author touches first, as 0.1 shipped it. It was sketched before the internals, and the internals serve it. The declaration came out differently from the first sketch: contracts are named by their classes, not by strings ([ADR 0021](adr/0021-an-app-declares-itself-on-its-neolithappconfig.md)), and a resource by its kind, with no name of its own ([ADR 0009](adr/0009-one-database-alias-per-app.md)).

```python
from typing import Protocol

from neolith import (
    CallContext, ContractError, NeolithAppConfig, Provided,
    action, connect, contract, implements,
)

@contract("inventory.v1")
class Inventory(Protocol):
    @action(idempotent=True)
    def reserve(self, request: ReserveRequest) -> ReserveReply: ...

    @action
    def release(self, request: ReleaseRequest) -> None: ...

@implements(Inventory)
class InventoryImpl:
    def reserve(self, request: ReserveRequest, ctx: CallContext) -> ReserveReply: ...
    def release(self, request: ReleaseRequest, ctx: CallContext) -> None: ...

class InventoryConfig(NeolithAppConfig):
    name = "inventory"
    label = "inventory"
    provides = (
        Provided(
            Inventory,
            implementation="inventory.services.InventoryImpl",
            principal_from=(),  # the apps that may pass a principal on their calls
        ),
    )
    resources = ("database",)

# in a caller, whose declaration has requires = (Inventory,)
inventory = connect("inventory.v1")
try:
    reply = inventory.reserve(ReserveRequest(sku="A1", qty=2))
except ContractError as e:
    e.kind  # "unavailable", "conflict", ...
```

Rules that shape it:

- Request and reply types are Pydantic models restricted to the portable type system. Anything else fails at import time with a message naming the field.
- A contract is declared as a `Protocol` class; it is never instantiated. `connect()` returns a connector whose methods mirror the actions.
- Why `Protocol` and `@implements(Inventory)` rather than a plain class and `@Inventory.implement`: mypy accepts the `...` bodies of the actions only inside a Protocol, and it does not apply a class decorator's return type ([python/mypy#3135](https://github.com/python/mypy/issues/3135)), so an `implement` attribute added by `@contract` would not type-check.
- An implementation class is checked against its contract when the module is imported: every action present, signatures compatible. Missing or extra methods are errors, not warnings.
- An implementation receives the call context as an optional second parameter annotated `CallContext`, as the sketch shows. Outgoing calls find it on their own ([ADR 0017](adr/0017-call-context-explicit-at-the-action-ambient-for-propagation.md)).
- Configuration of providers, transports and routing lives in Django settings under one key, `NEOLITH`, and is validated by the host at startup.

Shell:

```
neolith run <app> [<app> ...] --settings <module>        boot the named apps in one host
neolith migrate <app> [<app> ...] --settings <module>    apply each app's migrations to its own database
neolith check <app> [<app> ...] --settings <module>      boundary check
```

No command prints a contract's OpenAPI projection. A host serves the document of the contracts it provides at `/.well-known/neolith/openapi.json`.
