# Automatic Frappe/ERPNext updates: design

Asked for by Nik on 2026-11-30, after `bench update --reset` failed on production. It fails by design:
since v1.839.0 the apps sit on detached release tags, and `infra/bench_update.sh upstream` is the only
supported way to move them. Nik wants releases to reach production on their own, through that
script, with nobody running it by hand. Built in v1.852.0. ERPNext Task: TASK-2026-03319. The
operating runbook is [`infra/README.md`](../infra/README.md), section 13, "Automatic updates".

## Nik's picks (2026-11-30)

| Question | Pick | Why it matters |
|---|---|---|
| Schedule | Monday to Thursday nights, 02:45 Mountain | After the 02:00-02:15 offsite backup, before crews start, and somebody is at work the next morning; no Friday or weekend surprises |
| Soak | 2 days after GitHub publishes a release | Fix releases follow fast: 16.60.0 had 16.60.1 and 16.60.2 within 26 hours, and 16.55.0 had two within a day |
| Approval | Automatic; a release the pre-flight report flags waits for Approve | Clean releases need nobody; the risky ones get a person |
| Test site down | Production holds and Nik is emailed; Approve sends it to production without test | The test VM (beta) was last reported broken, and TASK-2026-03246 asks whether it still exists. Every app deploy since September has logged it as NOT_FOUND; while that holds, **every release waits for Approve**, so the automation does everything but the final yes |

## Shape

```
Cloud Scheduler (45 2 * * 2-5, America/Denver, no retries)
  -> Cloud Build trigger app-upstream-auto -> infra/upstream_auto.py (standard library only)
       gates -> pick a pair -> pre-flight report -> hold? -> test VM -> health -> prod VM -> health
       each VM step over IAP ssh: bench_update.sh upstream (the manual trigger's exact command),
       state / record / health (new, read-only except `record`)
  -> ERPNext on prod: Platform Update record per pair, email; Platform Update Settings
  -> Cloud Monitoring log alert on "UPSTREAM-AUTO: FAILED|ATTENTION" (prod may be too broken to email)
```

## Decisions and their reasons

- **The orchestrator runs in Cloud Build, not on the VM or in ERPNext.** Test-then-prod spans two VMs,
  and Cloud Build already has the deploy key, IAP, and a trigger path that runs this exact update. A
  site cannot safely update itself: the restart at the end kills the process that started it.
- **It shells out to the existing remote command rather than starting the manual trigger.** One
  build log, one place to read a failure. The tests hold the two commands equal word for word.
- **ERPNext holds the switch and the record, reached through `bench execute` over the same ssh.** No
  new credential: no API key in Secret Manager, nothing on the public internet. Nik switches it off,
  approves and retries from the Desk. If ERPNext cannot be read, nothing installs.
- **One record per release pair**, named `UPD-<frappe>-<erpnext>`, so every nightly run that finds the
  same pair updates the same record and emails once per change of status, not once per night.
- **Pairing: ERPNext first, Frappe up to ERPNext's minor.** The two release in step every week, and
  ERPNext declares the Frappe range it supports, which the report checks. An ERPNext release whose
  Frappe partner is still soaking waits for it rather than pairing with an older Frappe. Frappe already
  ahead (production on 2026-11-30: frappe 16.61.0, erpnext 16.60.0) still takes patches of its own minor.
- **Flags are about breakage we have seen**, not about change in general. A field added to a DocType
  whose field order we set (Project at 16.60), a permission patch, a changed signature of a function we
  override, new OS packages. A changed body of an overridden function or controller is a note: those
  change most weeks, and flagging them would turn "automatic" into "approve each".
- **Health is "nothing new", not "nothing at all".** Production logs a few recurring errors (11 rows of
  3 kinds in the 3 days before this shipped). A run fails on a *kind* of Error Log not seen in the 7
  days before the update, on wrong versions, on a site that does not answer, or on a DocType deleted
  during migrate (the `remove_orphan_doctypes` trap, which exits 0).
- **A failure stops everything until a person decides.** Failed or Running blocks every later run;
  Retry or Skip on that record lifts it. Cloud Scheduler never retries. Going back is a restore from the
  backup the script took, never an automatic downgrade.
- **Fail closed and say so.** A gate that cannot be read keeps the update away; one that should always
  be readable (the build list, prod's state, GitHub) ends `ATTENTION`, which fails the build and fires
  the alert, so a broken automation is not silently "up to date" forever.

## What was checked, and what was not

- **Replayed against real releases (2026-11-30).** frappe 16.56.0 / erpnext 16.55.0 -> 16.60.2 / 16.60.0
  flags Project's new tabs (the break of 2026-11-23), the same tabs on Customer and Supplier, changed
  signatures of `search_link`, `search_widget` and `get_project_costing`, and `libgl1`/`libglib2.0-0`.
  erpnext 16.60.0 -> 16.61.0 (production's next move) flags two new permission patches, so the first live
  run will hold it for Nik.
- **Bench-free tests** cover the picker, the report against scratch git repositories, every gate, hold
  and failure path with stand-ins for gcloud and ssh, the VM subcommands on a scratch bench, the record
  rules and the buttons. `terraform validate` passes.
- **Not run yet:** the scheduler-to-trigger request against the real API (the body mirrors what
  `gcloud builds triggers run --branch=main` sends), the build on Cloud Build, and the subcommands on a
  real VM. The dry run in the turn-on steps is the first real check of all three.
- One override names a function upstream never had: `make_project` in ERPNext's `opportunity.py`.
  Frappe consults `override_whitelisted_methods` before it imports anything, so the override serves
  that path on its own; the report only notes it (a function missing before and after is not a flag).
