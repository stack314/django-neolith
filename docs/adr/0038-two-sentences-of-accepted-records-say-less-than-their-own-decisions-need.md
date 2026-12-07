# 0038. Two sentences of Accepted records say less than their own decisions need: `migrateapps --check` reads, and a W103 in an undeclared app's code names no hosted app

- **Status:** Accepted
- **Accepted:** 2026-12-04
- **Date:** 2026-12-04
- **Narrows:** [0022](0022-the-app-host-builds-settings-and-checks-before-it-serves.md) (one sentence of Decision 11, Decision 1 here) and [0030](0030-the-boundary-check-uses-the-standard-library-only.md) (one sentence of *The findings*, under Decision 1, Decision 2 here). When this record is accepted, 0022 gains `Narrowed by 0038 (Decision 1)` and 0030 gains `Narrowed by 0038 (Decision 2)` under their status (D2); nothing else in either changes.
- **Leaves unchanged:** every requirement ID, and the output of every command; both fixes bring a sentence into line with a rule the same record already holds.

## Context

Two reviews found a sentence in an Accepted record that disagrees with another sentence of the same record (#92, #195). Neither changes what the code does.

### 0022 Decision 11 and Decision 7

Decision 11 says: "`migrateapps --check` reads and writes nothing (Decision 7)." Decision 7 says Boot "checks each schema as 0009 Decision 7 asks: read per label, with nothing unapplied", and its fact 7 says that reading migration state "writes nothing of Django's own" while a connection to a missing SQLite file creates it. Spec 05's APP-50 asks for a check "that reports what Boot would refuse in each database and schema ... and writes to no database beyond what the deployer's own connection settings run on each new connection". The check therefore reads every database and schema, as Boot does, and writes to no database beyond what the deployer's own connection settings run on each new connection (APP-36). "Reads nothing" is the part of the sentence that is wrong.

### 0030 *The findings* and the W103 row

*The findings* says: "Every finding names one hosted app, except W102 and a W103 in code in no app." The W103 row covers "a first-party module, in an app or in no app, other than a test module", and Decision 1 (*Whose code*) says an undeclared app's code "is never failed" and is reported only against a hosted app, by W105. A W103 in an undeclared app's module, such as a `legacy` app in `UNDECLARED_APPS` whose `legacy/views.py` calls `neolith.testing.boot()`, is therefore in code that is in an app but in no hosted app, and the exception does not list it. The check already reports it, with `Finding.app` set to `None` (`tests/test_check_calls.py::test_w103_in_first_party_modules_other_than_test_modules`). `Finding.app` decides only whether an error fails the check or is marked report-only (Decision 6), and orders findings that have no place; a W103 is a warning and always has a place, so the output does not change.

## Options

1. **Narrowing record (this one).** Quote the two sentences and say what each reads as. It costs one record, and it is what D2 asks for when a sentence of an Accepted record changes meaning.
2. **Fix them as typos under D2.** The sentence on `migrateapps --check` could pass as a typo, but the 0030 sentence adds a case to a list, which is more than a typo.
3. **Leave both.** The records keep contradicting themselves, and a reader of 0022 Decision 11 would expect `--check` to open no connection.

## Decision

1. **`migrateapps --check` reads every database and schema as Boot does, and writes to no database beyond what the deployer's own connection settings run on each new connection.** 0022 Decision 11's sentence "`migrateapps --check` reads and writes nothing (Decision 7)" reads, from this record on: "`migrateapps --check` reads every database and schema as Boot does, and writes to no database beyond what the deployer's own connection settings run on each new connection (Decision 7)". The rest of Decision 11 is as written.
2. **A finding names one hosted app, except W102, and a W103 in code in no app or in an undeclared app.** 0030's sentence "Every finding names one hosted app, except W102 and a W103 in code in no app" reads, from this record on: "Every finding names one hosted app, except W102 and a W103 in code in no app or in an undeclared app's code". The W103 row is as written.

## Consequences

- The two sentences agree with the rows and decisions they point at. No code, message, spec sentence or test changes.
- A later reader of 0022 learns from Decision 11 that `--check` needs the databases to be reachable.
