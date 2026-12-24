# 0043. CI runs the test suite in parallel, one file per worker at a time, and `pytest` with no option stays serial

- **Status:** Accepted
- **Accepted:** 2026-12-23
- **Date:** 2026-12-23
- **Narrows:** [0032](0032-the-conformance-suite-runs-each-case-once-per-transport.md) (two bullets of Decision 11 and one line of its list of libraries, Decisions 1 and 2 here). 0032 gains `Narrowed by 0043 (Decisions 1 and 2)` under its status (D2). Nothing else in it changes.
- **Accepted by:** the pull request that carries it, with the change to CI (#298).

## Context

0032 Decision 11 says: "The suite runs serially. pytest-xdist is not added: on a 4 GB machine each worker would hold a host and a live server." Its list of libraries weighed and not added has "**pytest-xdist**: parallel runs; memory on small machines (Decision 11)."

Since then the suite has grown to more than 12,000 tests. Run one at a time they take 9 to 11 of the 9 to 12 minutes of each CI run, and every pull request and every merge into a release branch waits for that run (CONTRIBUTING G7, T4). The reason 0032 gives is about a small machine. The hosted runners CI uses have four processors, and memory for a worker on each.

Three facts about pytest-xdist 3.9.0, read in its source, shape the decision:

1. The workers collect and run the tests; the process that starts them, the controller, collects nothing. It refuses the run unless every worker collected the same test names in the same order (`scheduler/loadscope.py`, `_check_nodes_have_same_collection`).
2. By default a worker that dies is replaced, and one that dies when it has no test left to run does not fail the run (`dsession.py`, `worker_errordown`).
3. `--dist loadfile` gives a whole file to one worker, the files with the most tests first. The default, `load`, spreads one file's tests over the workers, and each of them builds the file's module-scoped fixtures again.

## Options

1. **pytest-xdist, turned on in CI's command only.** One development dependency, plus execnet, which it needs. The report of the requirement IDs (ADR 0018) has to be written by one process.
2. **Split the suite over more CI jobs.** No dependency, but four jobs become eight or more, each installs everything again, a list says which file runs where, and the parts of the report have to be joined before the spec trace can read it.
3. **Turn it on in `addopts`.** Every `pytest` would start a worker per processor, on a small machine too: the cost 0032 names.
4. **Stay serial.** Every pull request keeps waiting.

## Decision

Option 1.

1. **CI runs the suite in parallel, and only CI does by default.** The test job runs `pytest` with `-n auto --dist loadfile`, a worker for each processor. `addopts` does not name `-n`, so `pytest` with no option runs one test at a time in one process, as before. 0032's sentence "The suite runs serially" reads, from this record on: "The suite runs serially unless pytest is given `-n`, which CI gives it". Its sentence "pytest-xdist is not added: on a 4 GB machine each worker would hold a host and a live server", and its line on pytest-xdist under *Dependencies and libraries*, no longer hold: pytest-xdist is in the `test` group, and a small machine is spared by the default.
2. **A file is not split over workers.** The tests of one file run in one process and in their order, as in a serial run, and module-scoped fixtures are built once. 0032 Decision 11's "One live server for `tests/conformance/`, ended before later modules run (Decision 5)" reads: "in each process that runs tests of `tests/conformance/`, one live server at a time, ended before that process runs a module outside it".
3. **The report is whole or empty.** The controller writes the `--spec-report` file, from what each worker says it collected and from pytest's own test reports. If the collection was cut short, a file could not be collected, a worker died before it handed over, two workers collected different tests, or `--dist each` ran each test in every worker, it leaves the file empty and the run fails, so `scripts/spec_trace.py` refuses the report. The first two hold for a run without workers as well. CI also gives `--max-worker-restart=0`: a worker that dies is not replaced.
4. **A test passes beside any other file's tests.** This is CONTRIBUTING T3 applied to a parallel run. A test's name holds no memory address, a port that must refuse a connection is held by the test (the port of a server that has stopped, from just after it stopped), and no test reads all of the checkout while tools write their caches there.

## Consequences

- A pull request waits less for CI. The pull request that carries this record gives the time of each leg before and after.
- A test that depends on what other files do at the same time fails in CI and may pass on a contributor's machine; `pytest -n 4 --dist loadfile` shows it there.
- A worker reports its result before Python and pytest clean up in it, so an error there, which fails a serial run, does not fail a parallel one. The suite collects garbage while a test can still fail for it (`tests/conftest.py`); a worker that dies in its clean-up, after every one of its tests has ended, goes unnoticed.
- The longest file is the shortest the test step can be. A file that comes to dominate it is split by hand.
- pytest-xdist (MIT) and execnet (MIT) are installed wherever the `test` group is. Neither is a runtime dependency (K5).
