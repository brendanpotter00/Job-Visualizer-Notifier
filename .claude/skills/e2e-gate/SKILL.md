---
name: e2e-gate
description: >
  The end-to-end regression checks, one section per feature (e2e/). `./local check`
  picks and runs the free ones for you; use this skill to run one section yourself,
  to read a red run, or to run one that costs money. Use before saying "ready to
  test", before opening a PR, or when the user says "run the e2e gate" / "e2e-gate".
---

# e2e-gate

**`./local check` picks these for you.** Run it before any message that says "ready to test"
and before a PR. What follows is for running one section, and for reading a red one.

A section is a **regression gate**, not a demo. If it is green and the feature is broken, the
section failed.

```bash
e2e/run.sh <section>              # all of it
e2e/run.sh <section> --fast       # the quick, free part
e2e/run.sh <section> --case AC-06 # one case, for a fix loop
e2e/run.sh <section> --keep-up    # leave it running; ./local down stops it
```

## Sections

What each covers, how long it takes and what it costs: [`e2e/README.md`](../../../e2e/README.md).
What each case proves and where to look first when it is red:

| Section | Runbook |
|---|---|
| `add-companies` | `sections/add-companies.md`; the full run makes ~3 live Claude calls, `--fast` none |
| `company-name-search` | `sections/company-name-search.md`; **spends real money** (~$0.27 a run), never in CI |
| `subcategories` | `sections/subcategories.md` |
| `billing` | `sections/billing.md`; needs a Stripe sandbox key and `stripe login` |
| `onboarding` | `sections/onboarding.md` |
| `company-categories` | `sections/company-categories.md` |
| `board-fetch` | `sections/board-fetch.md` |
| `live-view` | `e2e/live-view/README.md` |
| `email-digest` | `docs/implementations/emailDigest/E2E.md` |
| `pages` | `e2e/pages/ui/` |

`./local check` never runs the paid ones, and lists them under NOT CHECKED. When your change
touches one of those features, run it, or say that nobody did.

## Reading the result

`e2e/<section>/artifacts/<run>/summary.md`; under `./local check` it is in
`dev/local/.run/check/<section>/`.

| Verdict | Meaning |
|---|---|
| **GREEN** | Every case passed |
| **RED** | A case failed, or none ran: usually the app did not start, see `stack/backend.log` |
| **BLOCKED** | A live board did not answer, or a case has a known limitation. Not a bug, and not green either: those cases prove nothing |
| **INCOMPLETE** | Nothing failed, but something free could not be checked: the line `Not checked` says what, and how to get it |
| **ABORTED** | Interrupted. No result at all: run it again, and do not read its table as failures |

## What to do with a red

**Read the failing case's files before changing code.** `cases/<case>/step.txt` names the step
that failed, in words. A browser failure also leaves a screenshot and a Playwright trace under
`ui/`. Run just that case with `--case` once you have a theory.

**If the failure is in code the section's runbook marks as not its own**: report it, and do not
weaken the test to make it pass. A test bent to fit a bug is worse than no test.
