---
name: run-tests
description: Run the right test suite in erpnext_enhancements and add a new one so it actually runs in CI. Use when running tests, when a test passes locally but not in CI (or vice versa), or when adding a test suite for new code.
---

# Running tests

Tests here split three ways, and picking the wrong one is the most common way to write a
suite that never runs.

## The three kinds

| Kind | How it runs | Where |
|---|---|---|
| **Bench-required** | Needs a real Frappe bench (`FrappeTestCase`) | Most of `erpnext_enhancements/tests/` — **not run in CI** |
| **Bench-free, unittest** | Installs a `frappe` stub in `setUpModule`, plain `python -m unittest` | Listed explicitly in a CI step; new ones in `.github/workflows/ci-suites.yml` |
| **Bench-free, pytest** | Plain pytest functions, often using `monkeypatch` | Its own `python -m pytest` step; new ones in `ci-suites.yml` |

```bash
# Bench-required (local only)
bench --site <site> run-tests --app erpnext_enhancements

# A bench-free unittest suite
python -m unittest erpnext_enhancements.tests.test_po_segregation -v

# A bench-free pytest suite
python -m pytest erpnext_enhancements/tests/test_quickbooks_online.py -q
```

## The trap

**`python -m unittest` silently cannot collect pytest-style function tests.** It does not
error — it collects nothing and reports success. The QuickBooks Online suite was listed in a
unittest step, ran nowhere, and stayed broken for weeks before anyone noticed.

So: if your new bench-free suite uses plain `def test_*()` functions or the `monkeypatch`
fixture, it **must** get a `python -m pytest` step in `ci-suites.yml`. Appending it to a
`python -m unittest` module list will look fine and test nothing.

## Adding a suite to CI

Add the step at the end of the `unit-tests-2` job in `.github/workflows/ci-suites.yml`, **not**
in `ci.yml`.

The bench-free suites span two workflow files: the first 322 steps are in `ci.yml`'s
`unit-tests` job, the rest, and every new one, in `ci-suites.yml`. GitHub will not start a run
from a workflow file over 500 KB, and it does not tell you with a red check: at v1.926.0 `ci.yml`
was 511,926 bytes, and a PR that added one step got a run that "likely failed because of a
workflow file issue", with no jobs and no CI. The `version-sync` job now fails any workflow file
over 450,000 bytes. When `ci-suites.yml` gets there, split it the same way (a contiguous tail,
moved verbatim, with the setup its steps rely on) and add the new file to `CI_FILES` in
`tests/test_suites_are_in_ci.py`.

If your suite checks that CI runs it (`test_ci_runs_this_suite` and its cousins), point the check
at the file its step is in, which for a new suite is `ci-suites.yml`.
`tests/test_suites_are_in_ci.py` reads both files and fails the build on a bench-free suite that
neither names.

Several suites get their **own step** rather than being folded into a multi-module list.
That is deliberate: each bench-free suite installs its own `frappe` stub in `setUpModule`,
and a separate process keeps them from cross-talking. If your suite stubs `frappe`,
`requests`, or `httpx`, give it its own step.

Follow the surrounding style: each step carries a comment saying which class of bug it
guards, in concrete terms ("routes the truck to the wrong address, confidently"). That
comment is the reason the step survives future cleanups.

## What CI does and doesn't cover

- **No Frappe integration-test job.** It was removed because it never reached our own
  assertions — Frappe v16's test-record auto-generation walks the entire ERPNext doctype
  dependency graph and kept aborting on environment gaps, so each fix only surfaced the
  next. Bench-required tests stay in the tree and run locally.
- **`ruff check` is advisory** (`continue-on-error`) — a pre-existing backlog. Don't treat
  it as your failure, and don't mass-fix it inside an unrelated change.
- **`version-sync` is a hard gate** comparing `__init__.py` against `package.json` on every
  push. See the `release-prep` skill. It also fails when any file in `.github/workflows/` is
  over 450,000 bytes, well before GitHub's 500 KB limit stops a workflow from running at all.
- Two non-test guards also run: `scripts/check_www_controllers.py` (a `www/` controller with
  a hyphen in its filename is never imported by Frappe, so its `get_context()` silently
  never runs) and the DocType module-placement check.

## Writing a bench-free suite

The existing ones are the reference. `tests/test_assistant_tools_schema.py` installs the
`sys.modules` stubs that several other suites then rely on; `tests/test_po_segregation.py`
is a good self-contained example. Read [`tests/README.md`](../../../erpnext_enhancements/tests/README.md).

Prefer bench-free where the logic allows it — pure algorithms, permission rules, schema
contracts, tone helpers. Anything that genuinely needs the ORM stays bench-required and
therefore only runs locally, so weigh whether the logic can be lifted into a testable helper.
