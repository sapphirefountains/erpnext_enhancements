# Automatic Frappe/ERPNext updates: design

The operations manager asked for this on 2026-11-30, after `bench update --reset` failed on production. It fails by design:
since v1.839.0 the apps sit on detached release tags, and `infra/bench_update.sh upstream` is the only
supported way to move them. The operations manager wants releases to reach production on their own, through that script,
without anyone running it by hand.

- Built in v1.864.0; ERPNext Task TASK-2026-03319.
- An independent review on 2026-12-01 found seven problems that had to be fixed before switching this on. All seven are fixed (see below).
- A second review the same day found #1531 safe to merge switched off (it shipped in v1.864.0), and listed what still had to change before switch-on. Those changes are the follow-up, v1.868.0 (its own section below).
- The operating runbook is [`infra/README.md`](../infra/README.md), section 13, "Automatic updates".

## The operations manager's picks (2026-11-30)

| Question | Pick | Why it matters |
|---|---|---|
| Schedule | Monday to Thursday nights, 02:45 Mountain | After the 02:00-02:15 offsite backup, before crews start, and somebody is at work the next morning; no Friday or weekend surprises |
| Soak | 2 days after GitHub publishes a release | Fix releases follow fast: 16.60.0 had 16.60.1 and 16.60.2 within 26 hours, and 16.55.0 had two within a day |
| Approval | Automatic; a release the pre-flight report flags waits for Approve | Clean releases need nobody; the risky ones get a person |
| Test site down | Production holds and the operations manager is emailed; Approve sends it to production without test | See the next section |

## The test VM does not exist

Every app deploy since September 2026 has logged the test VM as NOT_FOUND. While that holds:
- every release waits for Approve;
- every approved release goes to production **untested**.

The automation still does the rest: it finds the release, writes the report, gates the run, backs up,
checks health and records the result. But the "test first" step is absent until a test VM is back.
**The operations manager needs to decide whether to bring one back before switching this on.**

Open PR #1537 rebuilds the test VM as an isolated copy of production. That copy blocks outbound traffic
and keeps its bench stopped at boot. `bench_update.sh upstream` fetches the release tags from GitHub, and
the health check needs the bench running. So the automatic update's test step will refuse there as "not
started", and the run will end ATTENTION, until the test VM is allowed to reach GitHub for an update.
Settle that once #1537 lands, before relying on the test step.

## Shape

```
Cloud Scheduler (45 2 * * 2-5, America/Denver, no retries)
  -> Pub/Sub topic app-upstream-auto -> Cloud Build trigger app-upstream-auto (main)
  -> infra/upstream_auto.py (standard library only):
       gates -> pick a pair -> pre-flight report -> refuse / hold? -> Running record ->
       test VM -> health -> gates again -> prod VM -> health -> record
       each VM step over IAP ssh: bench_update.sh upstream (the manual trigger's exact command),
       and state / record / health (new; only `record` writes)
  -> ERPNext on prod: a Platform Update record per pair, an email; Platform Update Settings
  -> Cloud Monitoring log alert on "UPSTREAM-AUTO: FAILED|ATTENTION", or on Cloud Build stopping the build
```

## Decisions and their reasons

- **The orchestrator runs in Cloud Build, not on the VM or in ERPNext.** Test-then-prod spans two VMs,
  and Cloud Build already has the deploy key, IAP, and a trigger path that runs this exact update. A
  site cannot safely update itself: the restart at the end kills the process that started it.
- **The scheduler only publishes to Pub/Sub.** Running a trigger through its API takes project-wide
  `cloudbuild.builds.editor` plus actAs on the trigger's service account, which is the Terraform
  provisioner. A scheduler identity with those grants could start any trigger as the provisioner,
  `infra-prod-destroy` included (review finding 7). Now Cloud Scheduler's own service agent publishes to
  one topic, which starts this one trigger with its fixed configuration.
  - A later hardening could give the build its own service account, limited to the deploy key, IAP,
    `compute.instances.get` and listing builds. It runs as the provisioner today, like every other trigger.
- **It shells out to the existing remote command rather than starting the manual trigger.** One
  build log, one place to read a failure. The tests hold the two commands equal word for word.
- **ERPNext holds the switch and the record, reached through `bench execute` over the same ssh.** No
  new credential: no API key in Secret Manager, nothing on the public internet. The operations manager switches it off,
  approves, retries and skips from the Desk. If ERPNext cannot be read, nothing installs.
- **One record per release pair**, named `UPD-<frappe>-<erpnext>`. Every nightly run that finds the
  same pair updates the same record, and emails once per change of status, not once per night.
- **Pairing: ERPNext first, Frappe up to ERPNext's minor.** The two release in step every week, and
  ERPNext declares the Frappe range it supports. A pair outside that range, or a range that cannot be
  read, is refused outright, whatever the settings say (finding 9). An ERPNext release whose Frappe
  partner is still soaking waits for it.
- **Flags are about breakage we have seen**, not about change in general: a field added to a DocType
  whose field order we set (Project at 16.60), a permission patch, a changed signature of a function we
  override, new OS packages. A changed body of an overridden function or controller is only a note:
  those change most weeks, and flagging them would turn "automatic" into "approve each".
- **Health means the site works, and "nothing new" in the Error Log**, not "nothing at all".
  - The 2026-11-23 outage answered the ping and read the database while every page errored, and
    logged nothing. So the check also fetches `/login` and one hashed bundle from `assets.json` (finding 3).
  - Production logs a few recurring errors (11 rows of 3 kinds in the 3 days before this shipped). A
    run fails on a *kind* not seen in the 7 days before the first attempt; a retry cannot wash its own
    errors in as old ones (finding 5).
  - It also fails on wrong versions, and on a DocType deleted during migrate (the
    `remove_orphan_doctypes` trap, which exits 0).
- **Code on disk and the database are both read.**
  - `state` reports the versions the code declares and the versions `tabInstalled Application` holds.
  - When they disagree, an update switched the code and never finished its migrate. That is the
    2026-11-23 shape. Every run then ends ATTENTION until it is settled. A Retry on that release runs
    `upstream` again with the same tags (finding 1).
- **A failure stops everything until a person decides.**
  - Failed blocks every later run; Retry or Skip on that record lifts it.
  - A record left Running means a build was killed; it ends every run ATTENTION, not a silent skip (finding 6).
  - Cloud Scheduler never retries.
  - Going back is a restore from the backup the script took, never an automatic downgrade.
- **A refusal is not a failure.** An update that stopped before it changed anything is recorded as
  not started and ends ATTENTION, with no restore instructions (finding 4). That covers local changes,
  a lock, Redis down before the backup, and no disk for the backup.
  - `islands/yarn.lock`, which erpnext tracks and every build rewrites, is not counted as a local
    change. It is put back before the checkout and after the build.
- **The switch and Skip win.** Both are read again before production, from a fresh read of prod.
  Skipped is final for a run that was already going (finding 2).
  - The switch takes effect at a run's next read of it. It does not stop an update already running on a VM.
- **Fail closed and say so.**
  - A gate that cannot be read keeps the update away.
  - One that should always be readable (the build list, prod's state, GitHub) ends ATTENTION, which
    fails the build and fires the alert. A broken automation is never silently "up to date".
  - Prod is never started without an update's and a health check's time left in the build's budget,
    so Cloud Build's timeout should not stop it mid-update.

## What was checked, and what was not

- **Replayed against real releases (2026-11-30).**
  - frappe 16.56.0 / erpnext 16.55.0 to 16.60.2 / 16.60.0: the report flags Project's new tabs (the
    break of 2026-11-23), the same tabs on Customer and Supplier, the changed signatures of
    `search_link`, `search_widget` and `get_project_costing`, and `libgl1` / `libglib2.0-0`.
  - erpnext 16.60.0 to 16.61.0: two new permission patches. Production was moved to frappe 16.61.0 and
    erpnext 16.61.0 by hand on 2026-11-30, so the first live run will find nothing to do until 16.62.
- **Bench-free tests** cover:
  - the picker, and the report against scratch git repositories;
  - every gate, hold, refusal and failure path, with stand-ins for gcloud and ssh;
  - the VM subcommands on a scratch bench;
  - the record rules and the buttons.

  `terraform validate` passes.
- **Not run yet:**
  - the Pub/Sub trigger and the scheduler against the real APIs;
  - the build on Cloud Build;
  - the subcommands on a real VM, nginx's answer for the bundle included;
  - the alert's second condition, on the text Cloud Build writes when it stops a build.

  The dry run in the turn-on steps checks the build, its service account, ssh to prod and the health
  check against prod as it stands. It does not check the topic or the scheduler:
  `gcloud builds triggers run` starts the trigger directly. The turn-on steps therefore also run the
  scheduler job once with the switch off, and a build must start and end SKIPPED.
- One override names a function upstream never had: `make_project` in ERPNext's `opportunity.py`.
  Frappe consults `override_whitelisted_methods` before it imports anything, so the override serves
  that path on its own. The report only notes it (a function missing before and after is not a flag).

## The follow-up (v1.868.0): the second review's items

- **A. Crash loops.**
  - `state` reports each bench unit's automatic restarts (systemd's `NRestarts`) and uptime.
  - A unit that restarted itself in the last 30 minutes, is not active, or cannot be read ends the
    run ATTENTION. One that a person or a deploy restarted that recently ends it SKIPPED, to settle.
  - `health` watches the units for five minutes after the restart, then asks for the ping and
    `/login` again.
  - The 2026-12-01 loop (fifteen segfaults, Redis down each time) would have passed the old checks.
- **B. Late failures.**
  - `upstream` writes `started` before the switch and `finished` after the build.
  - A started mark alone means the update stopped after it switched the code, even when frappe had
    already stamped the versions (it does that before `after_migrate` and the build).
  - The run ends ATTENTION. Once the release's record is Approved, it re-runs `upstream` with that pair.
- **C. Every installed app.** Code against the database for every installed app, not just frappe and
  erpnext. A stopped deploy migrate (erpnext_enhancements on 2026-12-01) ends ATTENTION and names
  `app-deploy-prod`.
- **D.** Failed overrides Skipped for the run in progress: a failure after the update changed
  something must stop the automation and reach a person.
- **E.** The dry run's limits are stated (above), and the turn-on steps run the scheduler once.
- **F.** The time budget counts from the build's own start time (`gcloud builds describe`), not
  from the script.
- **G.**
  - The health check's wording covers honcho and `bench serve` as well as gunicorn.
  - `ARROW_DEFAULT_MEMORY_POOL=system` is in every production unit, so the gunicorn cutover keeps
    it. Under honcho the startup script keeps the operations manager's drop-in on `frappe-bench.service`, and
    `install_bench_units.sh --rollback` writes it back.
  - The ATTENTION text names the button that works.
- **Advisable, done.** The build runs as its own service account, `sa-upstream-auto-build`, with only
  what it needs. Whether a user-specified account needs the repository read-token role is not proven;
  it is granted, and `upstream_auto_build_sa = false` falls back to the provisioner.

## The third review (2026-12-01), fixed in the same release

- **The check before prod keeps each problem's kind.** A crash loop or local changes found after the
  test stage end ATTENTION, as at the start, not SKIPPED with no email.
- **A stale mark no longer stops every run.** The `started` mark names the commits the update started
  from and the backup taken before it. Code back on those commits with a database that agrees is a
  restore; a Succeeded record with code and database at the tags is a finish. Anything else settled
  by hand: `bench_update.sh clear-mark`.
- **The first backup survives retries.** prune never removes the backup an unfinished update's mark
  names, and a re-run keeps the first attempt's commits and backup in the mark. The record keeps the
  first attempt's backup and commits through a re-run (a fresh run, after a restore, writes its own),
  and only production's: a test VM's failure names its backup in the log.
- **Only a decision made with the failure known re-runs it:** a person's Approve or Retry pressed
  after the mark. This automation's own failure always takes a Retry (the record is Failed or Running),
  so an approval given before someone else's failed run (the manual trigger) is never taken for one.
  The record's time is the site's clock, the mark's UTC; the offset is read from the site's clock
  against the build's.
- **Retry of prod's interrupted update goes without the test stage**, so it is one press and one night
  even while the test VM is down. The test stage ran (or Approve waived it) when the update started,
  and the test VM cannot reproduce prod's half-finished state.
- **The cutover keeps pyarrow's allocator.** Every unit in `infra/configs/systemd/` carries
  `Environment=ARROW_DEFAULT_MEMORY_POOL=system`; `production-web-tier.md` step 6 removes the honcho
  drop-in once the old unit is stopped, and `--rollback` writes it back. The startup script removes a
  leftover one before its refresh of the units, which would refuse it.
- **A build that fails before the script runs alerts.** A third condition matches any failed build of
  this trigger (severity ERROR, or a line starting `ERROR: `). Unverified until it first fires.
- **The Cloud Build service agent** gets `iam.serviceAccountUser` on the build's account only, as
  `iam.tf` gives it on the provisioner. Not yet proven necessary.
- **A failed re-run prints the first attempt's way back** (its backup and commits from the mark), and
  says that its own backup was taken during the re-run, of the half-migrated database.
- **The build's budget is 10800 s**: a whole test stage plus all of prod's, so a slow test stage does
  not leave prod SKIPPED for time, which sends no alert. The update window still bounds prod's start.
- **Smaller:** the health call's budget is 1100 s (the worst case is about 1020 s); prod also needs
  300 s for the records after its health check; the build's start time is read inside the run's error
  handling and keeps Cloud Build's nanoseconds; every unit is reported, and any automatic restart since
  the update's own restart fails the watch; a VM script older than main says so; the turn-on steps
  say what a scheduler run right after the dry run prints.
