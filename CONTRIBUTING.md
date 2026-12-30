# Contributing to django-neolith

Thank you for considering a contribution. This document is the standard every pull request is reviewed against, including the maintainer's own. Each rule has an ID such as **K2**, so a review can say exactly which rule a change meets or misses.

Neolith is young. It is in beta, and the specification and the reference implementation are being written together. That makes design discussion as valuable as code right now.

Everyone taking part is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).

## Before you start

- **S1.** Small, obvious fixes (a typo, a broken link, a wrong example) can go straight to a pull request.
- **S2.** For anything else, open an issue first. Describe the problem before the solution, and agree on the approach before writing code. This saves you from building something that conflicts with a recorded decision.
- **S3.** If the change is hard to reverse, shapes public API, adds a runtime dependency or changes what the specification means, it needs a decision record (**D1**). Propose it in the issue or in the same pull request.
- **S4.** For a roadmap step, the issue holds the plan: the specification documents the step implements, the decisions and open questions it depends on, and a task list that names the requirement IDs each task covers (**P5**). A plan does not settle an open question or a Proposed decision record; that takes a record the maintainer accepts.

## Decisions

The [vision](VISION.md), the [guiding principles](docs/principles.md) and the Accepted [architecture decision records](docs/adr/README.md) are binding. They are how the project settles arguments once instead of in every review. Proposed records are working assumptions: follow them by default, and challenge them in the pull request or an issue.

- **D1.** A change that contradicts a principle or an Accepted decision record must come with a new decision record that explains why. Use the [template](docs/adr/template.md) and the next free number, with status Proposed. The maintainer accepts or rejects it.
- **D2.** An Accepted record's decision is never edited. To reverse it, write a new record and mark the old one `Superseded by NNNN`. To narrow part of it, the new record quotes the sentences it narrows, and the old record gains a line under its status, `Narrowed by NNNN (Decision k)`; nothing else in it changes. Typos and broken links in an Accepted record may be fixed.
- **D3.** Record numbers are never reused, including for rejected records.
- **D4.** When an item in [open questions](docs/open-questions.md) is settled, the same pull request records the decision and removes the item.

## Specification

Neolith is defined by a specification under `spec/`, written independently of Django and Python. django-neolith is its reference implementation ([ADR 0015](docs/adr/0015-specification-first-django-reference-implementation.md)).

- **P1.** A change to behaviour the specification defines updates the specification in the same pull request. On `main` and on every release branch, the code and the specification never disagree.
- **P2.** Specification text names no Django or Python construct. Framework-specific detail belongs in the implementation's documentation.
- **P3.** The normative words MUST, MUST NOT, REQUIRED, SHOULD and MAY are used in capitals, with their RFC 2119 meaning, only in `spec/`.
- **P4.** A change to the specification changes the conformance tests to match, in the same pull request.
- **P5.** Every statement in `spec/` that uses a normative word carries a requirement ID, such as **CON-4**, in its document's area as listed in `spec/README.md`. One ID marks one requirement. Each item of a list introduced by a normative lead-in (a final sentence with a normative word that ends in a colon or comes right before a list) carries its own ID, and the lead-in carries none. Headings use no normative word. IDs are never renumbered or reused. A withdrawn requirement stays in place in the form `~~**CON-4.** <statement>~~ Withdrawn in spec 0.2: <reason>.`
- **P6.** A pull request that adds, changes or withdraws a requirement lists those IDs in the *Spec trace* section of its description, with the tests that cite them.

## Code

These rules apply to the `neolith` package. Tests and examples follow them too, except where a rule says otherwise.

- **K1.** The public API is fully type-annotated, and the type checker passes with no new ignores. An ignore that is unavoidable carries a comment saying why.
- **K2.** Fail at startup, not at first use. Misconfiguration, an unsatisfied contract requirement or a contract that does not match its implementation is detected at import or when the host starts, with a message that names the cause.
- **K3.** No placeholders in shipped code: no `TODO`, `FIXME`, stub bodies or `NotImplementedError` on a reachable path. Unfinished work stays on a branch or in an issue. The `...` body of a contract action is a declaration and is allowed.
- **K4.** No deprecated APIs. Neolith does not use a Python or Django feature that is deprecated or scheduled for removal when a newer approach exists. Code that differs by version lives only in `neolith._compat` ([ADR 0012](docs/adr/0012-supported-python-and-django-versions.md)).
- **K5.** No new runtime dependency without an Accepted decision record. Every dependency becomes a dependency of every adopter. Development-only dependencies need a one-line reason in the pull request.
- **K6.** No hidden state. Process-wide state is owned by the app host and documented. The context variable through which outgoing calls find their call context is such state, and app code never reads it directly ([ADR 0017](docs/adr/0017-call-context-explicit-at-the-action-ambient-for-propagation.md)).
- **K7.** Errors that cross a contract are contract errors with a defined kind. A transport's own exceptions never reach the caller ([ADR 0008](docs/adr/0008-typed-contract-errors-in-both-modes.md)).
- **K8.** The boundary applies to our own code. An example or test app imports another app's contract package only, never its models, services or signals ([ADR 0003](docs/adr/0003-apps-communicate-through-contracts.md)).
- **K9.** Secure by default. No secrets in code, tests or fixtures. No disabled TLS verification or authentication outside test code. Every value arriving over a transport is validated before it reaches an implementation.
- **K10.** Performance claims come with a measurement. A change made for speed shows the benchmark and its numbers in the pull request.

## Tests

- **T1.** Every behaviour change ships with tests. A bug fix ships with a regression test that fails without the fix.
- **T2.** Contract behaviour is tested through the shared contract suite, which runs over every transport. A test that exercises only one transport needs a reason.
- **T3.** Tests are deterministic. No sleeping to wait for something, no network beyond the local machine, and no dependence on test order.
- **T4.** The full CI matrix passes before review is requested. Deprecation warnings are errors ([ADR 0012](docs/adr/0012-supported-python-and-django-versions.md)).
- **T5.** A test that verifies a requirement cites it with the `spec` marker, for example `@pytest.mark.spec("CON-4")`. A test that cites an unknown or withdrawn ID fails the build. Coverage comes from the test run: only a test that ran and passed covers a requirement. Once a document's coverage is enforced, from the roadmap step that implements it, every requirement in it stated with MUST, MUST NOT or REQUIRED is covered, or has an entry under `[not-tested]` in `tests/spec_trace.toml` that gives the reason.

### Running the checks locally

You need Python 3.12 or newer and pip 25.1 or newer, which reads the dependency groups in `pyproject.toml`.

```
python -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e . --group dev
pytest --spec-report=spec-report.json
ruff check . && ruff format --check .
mypy
python scripts/spec_trace.py --report spec-report.json
```

`scripts/spec_trace.py` checks the requirement IDs in `spec/`, reads which requirements the passing tests cite from the report pytest wrote, and prints the trace (**P5**, **T5**). CI runs the same commands on Django 5.2 with Python 3.12 and on the newest supported pair, each on x86-64 and arm64 ([ADR 0012](docs/adr/0012-supported-python-and-django-versions.md)), and on Django 6.0 with Python 3.14, on x86-64 only. It runs the tests in parallel (`pytest -n auto --dist loadfile`); without `-n`, `pytest` runs one test at a time ([ADR 0043](docs/adr/0043-ci-runs-the-suite-in-parallel-and-the-default-stays-serial.md)). To try another Django locally, add it to the install line, for example `"Django~=5.2.0"`.

The test matrix and the `dev` group install from version ranges on purpose: a library keeps testing against current releases of its dependencies. Pydantic on the Django 5.2 legs is an exception: they install 2.12.0 exactly, the oldest release `pyproject.toml` admits. The lint job does not install from ranges: ruff, mypy, the stubs and everything mypy reads (Django 5.2, Pydantic and the test group) come from `.github/locks/lint.txt`, so a new release of a lint tool cannot fail a pull request that did not change; to check with the same versions, install that file with `--require-hashes`, then the project with `--no-deps --no-build-isolation -e .`. Upgrading a lint tool is a pull request of its own, which refreshes the lock and fixes what the new version reports. The installs that build what we publish (the docs site, the sdist and the wheel) also come from hashed locks in `.github/locks`. `scripts/lock.sh` (the `lock` group) refreshes them, and `tests/test_locks.py` fails when the docs, lint or audit group and its lock disagree.

To build the documentation site and check it against the site's rules ([ADR 0024](docs/adr/0024-user-documentation-is-built-with-sphinx-from-this-repository.md)), you need Python 3.13 or newer:

```
python -m pip install -e . --group docs
python scripts/docs.py check
```

`python scripts/docs.py serve` builds the site and serves it at `http://127.0.0.1:8000/`. Until the repository is public, run the check before requesting review. `python scripts/docs.py publish` runs the check as a development build, builds the newest release of each series from its sdist on PyPI (it needs the network), and adds the files the site serves at its root, in `build/docs/site/`; Cloudflare Workers Builds runs it through `scripts/workers_build.sh` and deploys it on each push to `main`, with `wrangler.json`: `dev/` from `main`, and `X.Y/` for each release series.

## Writing

These rules apply to documentation, docstrings, error messages, commit messages and pull request text.

- **W1.** Each core concept has one name: *app*, *contract*, *action*, *contract package*, *provider*, *connector*, *transport*, *event*, *declaration*, *app host* (*host* for short), and *mode* (*attached* or *detached*). Do not give these concepts other names. For example, say "HTTP transport", not "HTTP binding". Do not call a connector a *client*, a transport an *adapter*, or a contract an *interface* or *port*. Ordinary uses of those words are fine, such as "the transport interface". In plain prose, *service* means an app deployed detached. Each term is defined in [spec 00](spec/00-overview.md#terms). W1 is provisional until [open question 3](docs/open-questions.md) is closed.
- **W2.** Describe trade-offs. Do not call Django, other projects or other approaches wrong. Credit prior work where it is relevant.
- **W3.** No unverifiable claims, such as *first*, *only*, *fastest* or *best*, unless a source is linked.
- **W4.** The principles, decision records and specification never address the reader as *you*. Guides and this document may.
- **W5.** The vision, principles and decision records stay abstract, with names like `<contract>.v1`. Concrete examples belong in the specification and guides, and should vary rather than repeat one domain.
- **W6.** Plain language. Short sentences, one idea each. Prefer a list to a long paragraph when items are parallel.

## Privacy

- **X1.** Nothing committed or posted to this repository refers to private or environment-specific things: private or internal links, hostnames, machine or hardware names, personal file paths, or credentials. This includes commit trailers that carry such references, which must be removed before pushing. Ordinary trailers such as `Co-authored-by` are fine.

## Commits and pull requests

- **G1.** Work on a branch named `<type>/<short-name>`, for example `fix/connector-timeout`, and open the pull request against the open release branch. That branch is named `release/<version>`, where `<version>` is the title of the open milestone, for example `release/0.1.0a2`. Never push to `main` or to a release branch. GitHub proposes `main` as the base; change it to the release branch. A `Closes #N` line does not close the issue when the pull request merges into a release branch.
- **G2.** Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/). Types: `feat`, `fix`, `docs`, `spec`, `test`, `refactor`, `perf`, `build`, `ci`, `chore`. The subject is imperative, starts in lower case after the type, and is at most 72 characters. The body says why.
- **G3.** One logical change per pull request. Unrelated clean-up goes in its own pull request.
- **G4.** The pull request description opens with a summary of three or four bullets. It then says what changed and why, links the issue or decision record, names every specification document and decision record it touches, and says how the change was verified.
- **G5.** Pull requests into a release branch are squash-merged. The pull request title becomes the commit subject, so it follows **G2**. A release pull request from `release/<version>` into `main` is merged with a merge commit, so `main` keeps one commit per change. One pull request into a release branch is merged with a merge commit too: the one that brings `main` into the open release branch after a hotfix, so that branch keeps `main`'s history.
- **G6.** A breaking change uses `!` after the type, for example `feat!:`, and has a *Breaking changes* section in the description. Before 1.0, breaking changes are allowed but never silent.
- **G7.** A pull request merges into a release branch once it has an approving review, passing checks, and every review comment answered or resolved, and once CI's run on the branch's current tip has passed. While that tip fails, only a pull request whose checks passed on that tip merges: the fix. A pull request that changes CI or a checker (`.github/`, `scripts/`, `pyproject.toml`, `tests/spec_trace.toml`; a file pytest or Sphinx loads without being asked, or a test-suite module that such a file loads, which today means `tests/conftest.py`, `tests/conformance/conftest.py`, `tests/conformance/contract/conftest.py`, `tests/conformance/__init__.py`, `tests/conformance/contract/__init__.py`, `tests/settings.py`, `tests/host_apps/`, `tests/declaration_contracts.py`, `tests/request_urls.py`, `tests/request_site.py`, `tests/plain_app/`, `docs/site/conf.py`, `docs/site/_ext/` and `docs/site/_templates/`; or a test that checks the repository's own files, such as `tests/test_api_docs.py`), or whose base was retargeted, needs passing checks from a run made after the current tip landed. Closing and reopening it starts that run and keeps the approval; a re-run does not count, since it tests the old base. A pull request whose checks ran on an older tip meets every change since then only when it merges, a new check or a renamed function among them, so it can still turn the tip red once; this rule then holds the next merge until a fix lands. `main` changes only through a release pull request, which the maintainer merges.
- **G8.** Each release is built on its own branch, `release/<version>`, made from `main`, and has a milestone with the same version as its title. One release branch is open at a time: the one for the release being built. A release starts with a pull request into its branch that sets the version and dates the changelog section. The release pull request from that branch into `main` then lists the changes it carries and every decision record whose status it changes; GitHub deletes the branch when it merges, and the tag marks the release. Once the release is published, the next release's branch is made from `main`, and its first pull request starts the next `.dev` version. A hotfix takes the same path on a second release branch, made from `main`, while the open release branch stays as it is.
- **G9.** A patch release, such as 0.1.2 after 0.1.1, holds fixes, tests, documentation, CI and packaging. It adds, renames and removes nothing public, and it changes no behaviour that the specification or the documentation defines. Public means a name, parameter, attribute or method without a leading underscore that adopters import, pass, read or call; a key of `NEOLITH` or of `[tool.neolith]`, or a value it accepts; a logger's name; a check ID, a new warning's included; a command, an option or an exit status; and a wire form the specification defines. The wording of messages and log lines is not public, and a log record may gain a field. A patch release adds no runtime dependency and drops no version of Python, Django or a dependency that the release before it supports ([ADR 0012](docs/adr/0012-supported-python-and-django-versions.md)). A fix in it may change what an adopter sees in three ways: it brings the code back to what the specification or the documentation says, it refuses at startup what failed when it was used (**K2**), or it corrects a defect in behaviour that neither defines. A requirement that states such a fix is added with it (**P1**), and the changelog entry says what changes for an adopter. Everything else waits for the next minor release, such as 0.2.0. The one exception is a fix for a vulnerability or for lost data that cannot work within these limits: it may go past them as far as the fix needs, and **G6** applies to what it breaks. The Accepted decision records still bind it (**D1**): it keeps the Python and Django versions that ADR 0012 keeps, and a new runtime dependency needs a record (**K5**).

The maintainers keep the step-by-step release procedure.

## How review works

Every pull request is reviewed against this document. Review comments cite the rule they apply, for example "**K2**: this is only detected on the first call". A pull request that breaks a rule is changed, or the exception is agreed in writing in the pull request by the maintainer.

Reviewers look in this order, because an early problem can make later ones moot:

1. **Decisions and specification** (D, P): does the change fit what is recorded, and is a new record needed?
2. **Correctness and tests** (K, T): does it work, fail safely, and prove it?
3. **Writing and privacy** (W, X).
4. **Hygiene** (G).

## Responsibility

- **R1.** You are responsible for every line you submit, however it was produced, including with AI tools. You should be able to explain any part of the change and why it is needed.
- **R2.** The maintainers use AI tools too, and are held to R1 the same way.

Be respectful and assume good faith, in issues, reviews and everywhere else in the project.

## Reporting a security issue

Do not open a public issue. Report it privately through the repository's Security tab ("Report a vulnerability"). You will get a reply before any details are made public.

## License

Contributions are accepted under the project's [BSD 3-Clause License](LICENSE). By submitting a pull request, you agree that your contribution is licensed under it.
