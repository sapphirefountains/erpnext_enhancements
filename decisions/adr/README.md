# Architecture decision records

**These are engineering decisions.** The business decisions live next door in
[`../OPEN-DECISIONS.md`](../OPEN-DECISIONS.md) as the `OD-n` register, and the two must not
be confused: an OD is something the business decides and no work item resolves; an ADR is
something we decided and are accountable for.

Module READMEs describe **what the code does**. These records describe **why it is built that
way**, for the choices that are expensive to reverse or surprising to inherit.

Most were written retroactively, from rationale already present in the code, `CHANGELOG.md`,
`PLAN.md`, and the CI configuration. They are collected here because that reasoning was
scattered across two dozen files — and because the recurring failure mode in this repository
is someone seeing a deliberate construct, assuming it is an oversight, and "fixing" it.

## When to add one

Add an ADR when a choice is expensive to reverse or surprising to inherit. A new endpoint
following the existing pattern does not need one. A decision about how customizations are
version-controlled, what CI gates on, or why a dependency is deliberately absent does.

Copy [`0000-template.md`](0000-template.md), take the next number, link it below. An ADR is
immutable once accepted — revisiting a decision means a new record that supersedes the old
one, so the history of the reasoning survives.

## Index

| # | Decision | Status |
|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Accepted |
| [0002](0002-native-first.md) | Native ERPNext first; a custom mechanism where a native one suffices is a defect | Accepted |
| [0003](0003-repo-is-source-of-truth-for-customizations.md) | The repo, not the site, is the source of truth for customizations | Accepted |
| [0004](0004-no-vendor-sdks.md) | Integrations are hand-rolled on `requests`; no vendor SDKs | Accepted (forced) |
| [0005](0005-bench-free-tests-in-ci.md) | CI runs only bench-free tests | Accepted, with a known gap |
| [0006](0006-ai-writes-need-desk-confirmation.md) | AI writes are confirmed in the desk, never by the model | Accepted |
| [0007](0007-tolerate-mixed-indentation.md) | Tolerate mixed indentation rather than reformat | Accepted, temporary |
| [0008](0008-global-assets-ship-as-bundles.md) | Global browser assets ship as esbuild bundles, not raw `/assets` paths | Accepted |
| [0009](0009-erpnext-google-chat-triton.md) | Employee chat is a module in this app, mirrored to Google Chat, with Triton on `@triton` | **Superseded by [0011](0011-retire-google-chat-and-coworker-chat.md)** |
| [0009-A1](0009-addendum-1-phase-5-decisions.md) | Addendum: what Phase 5 decided, and where the build diverged from the plan | **Superseded by [0011](0011-retire-google-chat-and-coworker-chat.md)** |
| [0009-A2](0009-addendum-2-phase-6-decisions.md) | Addendum: Phase 6 — `Chat Audit Log` reinstated, the gate's two doors, and the governance policy the human answered | **Superseded by [0011](0011-retire-google-chat-and-coworker-chat.md)** |
| [0010](0010-employee-feedback-to-tasks.md) | Employees file feedback in ERPNext; Triton proposes the tasks and ERPNext writes them | Accepted |
| [0011](0011-retire-google-chat-and-coworker-chat.md) | Retire the Google Chat mirror and the coworker chat product; the Triton widget is the only chat surface | Accepted |
| [0012](0012-project-inspections-do-not-use-quality-inspection.md) | Build project inspections on our own record, not ERPNext's Quality Inspection | Accepted |
| [0013](0013-pay-rates-live-in-erpnext-at-permlevel-1.md) | Hold pay rates in ERPNext at permlevel 1 and stamp them onto clock-in sessions | Accepted |
| [0014](0014-ai-write-gating-decides-per-call.md) | AI write gating decides per call, not per tool — self-service executes, acting on someone else waits for a human | Accepted (amends [0006](0006-ai-writes-need-desk-confirmation.md)) |
| [0015](0015-ai-grades-short-answers-without-sign-off.md) | An AI grades Short Answers unreviewed, and the learner disputes | Accepted |
| [0016](0016-every-source-files-an-enhancement-request.md) | Every source (feedback form, capture widget, Design Review) files an Enhancement Request; the breakdown reads the real files; shipped work reports back through the changelog | Accepted (amends [0010](0010-employee-feedback-to-tasks.md)) |
| [0017](0017-company-knowledge-lives-in-a-native-module.md) | Company knowledge lives in a native Knowledge Base module: a published-snapshot doctype plus a separate version doctype, approval by someone else enforced in code, two read-only AI tools with frozen names, a one-way Drive copy for Gemini and outages, restricted material outside ERPNext, and Training integrated one way as pointers | Accepted (2026-09-25; amended 2026-09-28) |
| [0018](0018-fountain-designer-rebuild.md) | Rebuild water engineering as the Fountain Designer: one JSON design model, a guided page, the engine kept; the nine child DocTypes and the Water Engineering Wizard retired | Accepted (2026-11-01; retirement v1.771.0) |
| [0019](0019-product-unit-tests-use-quality-inspection.md) | A product unit's pre-shipment test is ERPNext's Quality Inspection (one per serial, against the Manufacture entry); the Delivery Note gate is ours, per serial, because the native one checks one inspection per line. Narrows 0012's invariant to project inspections | Accepted (2026-11-18, v1.828.0) |
| [0020](0020-claude-in-google-chat.md) | Claude answers in Google Chat from inside this app, as the person who asked: a Chat app over HTTP with no subscriptions, its token checked in an `auth_hooks` entry bound to this project, a no-roles gateway account, a one-tap account link, read-only tools first; PR 2 adds spaces switched on one at a time under a room rule that fails toward privacy, tools off until ticked, and every change as an AI write gate card. Narrows 0011 | Accepted (2026-12-09, v1.898.0; PR 2 v1.915.0) |

0009 carries two appendices linked from the record itself — the widget behaviour inventory and
the file-by-file implementation plan — and two **addenda**. The addenda are listed above
because they are decision records rather than references: 0009 is immutable, so the choices its
§I deferred to Phase 5 had to land somewhere that a reader of 0009 can find.

**The whole 0009 family is superseded by [0011](0011-retire-google-chat-and-coworker-chat.md)
as of v1.426.0, and the records stay exactly as written.** That is the convention working as
intended rather than an exception to it: 0009 is a good statement of a real problem — the work
lives in ERPNext and the people live in Google Chat — and its answer was built, shipped and
then withdrawn for a product reason. Deleting it would erase the reasoning; 0011 records why it
was withdrawn and what replaced it, which is nothing. Read 0009 for the problem, 0011 for the
outcome, and do not treat anything in the 0009 family as instruction.
