# Offsite Backup

Uploads Frappe's own backups to a **Google Drive Shared Drive**, proves each upload
arrived intact, prunes on a retention policy, and shouts when backups stop
happening.

Frappe v16 **removed** the built-in Google Drive / Dropbox / S3 backup doctypes from
core — they were split out into a separate `frappe/offsite_backups` app. That app is
deliberately not installed here: it has no retention logic at all, and unbounded
growth in a Shared Drive is its own outage. So this module is that job done
properly, in about 700 lines.

| File | What it is |
|---|---|
| [`drive.py`](drive.py) | Drive v3 transport — auth, folder probe, resumable upload, paginated list, trash |
| [`backup.py`](backup.py) | Orchestration — the scheduled shims, `execute_backup`, verification, retention, the watchdog |
| [`doctype/offsite_backup_settings/`](doctype/offsite_backup_settings/) | Single: credentials, folder, retention, alert thresholds, the two buttons |
| [`doctype/offsite_backup_log/`](doctype/offsite_backup_log/) | One row per run |

## What runs when

Registered in [`hooks.py`](../hooks.py) under `scheduler_events["cron"]`, in site
timezone (`America/Denver`):

| Cron | Job | Does |
|---|---|---|
| `0 2 * * *` | `run_nightly_backup` | Database + public files + private files |
| `0 8 * * *` | `watchdog` | Alerts when either tier has gone stale |

**Every automatic run is a full backup.** The schedule used to be a database-only
run at 02:00 and a full one at 03:00 on Sundays, and its failure mode was that for
most of the week the newest recoverable copy of the *files* was days old — while
the Log showed a green run every night and the watchdog agreed. Nothing was
failing; the schedule simply was not keeping what a restore needs. The Sunday
entry is gone rather than kept, because it would now be a second full backup an
hour after the first one.

The slot is deliberately clear of the existing cron cluster at 05:00, 06:00,
06:30, 07:00 and 07:15.

The scheduled runs are logged as **`Nightly`**. `Daily` and `Weekly` rows in the
Log are from before this change — `Daily` was database-only, `Weekly` was the
Sunday full backup. Both remain valid Select options so those rows still validate,
and `Weekly` stays in `FULL_TYPES` so the watchdog's full tier keeps counting the
Sunday runs that did happen; neither can start a new run. The type was renamed
rather than redefined on purpose: folding new behaviour into the old label would
retroactively re-describe history in the one place that is supposed to be the
evidence of what was actually shipped.

**Every scheduled entry point is a thin shim.** It checks the master switch, calls
`reconcile_stale_runs()`, bails if a run is already in flight, and enqueues the real
work on the **long** queue with a 4h timeout. The scheduler is a single shared
process walking every job on the site; a multi-hour dump running inside it would
stall the QuickBooks sync and everything else on the bench.

## Setup

Done once, by hand, in the Google Cloud Console — this module deliberately creates
neither the service account nor the folder.

1. Create a **service account dedicated to backups**. Not the one
   [`../google_drive/`](../google_drive/README.md) uses: that credential is shared
   across project-folder provisioning, and the encrypted database dumps should not
   be reachable from it. It needs no IAM roles and no domain-wide delegation.
2. Download its JSON key.
3. Create (or pick) a folder on a **Shared Drive**, dedicated to these backups.
4. Share that folder with the service account's `client_email` as **Content
   manager**. Contributor is not enough, because it cannot move files to the
   trash, and pruning does exactly that. Manager is more than this needs: pruning
   never deletes anything outright (see [Pruning trashes](#pruning-trashes-it-never-deletes)),
   and Manager would also let the backup key empty the trash.
5. In **Offsite Backup Settings**: paste the key, paste the folder ID from its
   Drive URL (`.../folders/<this>`), press **Test Connection**, then press **Run
   Backup Now** and watch it succeed before ticking **Enable Offsite Backups**.

There is **no Shared Drive ID field**, on purpose. The drive id is read off the
folder metadata every run, so it cannot go stale the day somebody moves the folder.

## Taking a backup by hand

From the UI: **Run Backup Now** on the settings form prompts for *Database only* or
*Full (database + files)* and queues it. The button works whether or not
`enabled` is ticked, so the configuration can be proved before the schedule is
switched on.

From the VM, in the foreground — which is what you want when you are debugging
rather than scheduling, because failures print to the terminal instead of only
landing in a log row:

```bash
cd /home/frappe/frappe-bench
bench --site <site> execute erpnext_enhancements.offsite_backup.backup.execute_backup --kwargs '{"backup_type": "Manual Full"}'
```

`backup_type` is one of `Nightly`, `Manual`, `Manual Full`. (`Daily` and `Weekly` are
historical labels only — `execute_backup` rejects them. `Manual` is the database-only
shape, `Manual Full` the same thing `Nightly` does.)

## The parts that are load-bearing

Every one of these is a failure mode that looks like success until the day you need
the backup.

### site_config.json is never uploaded

`_create_backup()` ships `backup_path_db`, plus `backup_path_files` and
`backup_path_private_files` on a full run. It never ships `backup_path_conf`.

Frappe's `backup_encryption()` encrypts exactly three things — the database dump and
the two file archives. `copy_site_config()` writes a **verbatim plaintext copy** of
site_config.json and it is never encrypted, *even though Frappe still gives it the
same `-enc` suffix as its encrypted siblings*. That is the trap: the filename says
encrypted and the bytes are not. The file contains `db_password`, `encryption_key`
and `backup_encryption_key`. Uploading it beside the encrypted dump would put the
decryption passphrase in the same folder as the ciphertext, and `encrypt_backup`
would be ornamental — anyone who could read the backup folder could read the
database.

### The destination must be a Shared Drive

`execute_backup` raises if `check_folder` returns no `driveId`. A service account has
no Drive storage quota of its own, so a folder in somebody's My Drive charges every
upload to *that person's* quota. It works, right up until their Drive fills, and then
fails in a way that reads as an API problem.

### Test Connection checks `canTrashChildren`, not `canDelete` or `canDeleteChildren`

Three folder capabilities sound alike, and only one of them is the right to do what
pruning does:

| Capability | Means | On a Shared Drive, who has it |
|---|---|---|
| `canDelete` | Delete **the folder itself** | Manager |
| `canDeleteChildren` | **Permanently** delete the folder's contents | Manager only |
| `canTrashChildren` | Move the folder's contents to the trash | Manager and Content manager |

Pruning trashes, so Test Connection checks `canTrashChildren`. Checking `canDelete`
would pass and then fail every night at prune time.

Until v1.847.1 it checked `canDeleteChildren`, and pruning called `files().delete()`,
which is permanent deletion. Both need Manager, and the folder is shared as Content
manager, as step 4 of the setup says. With retention on, the old check did report that
pruning would fail, but it said to share the folder as Content manager, the role
already granted, so the warning could only read as a false alarm. The first real prune,
on 2026-11-30, got 404 "File not found" from Drive for every object, files that the
listing had returned a moment earlier.

### Pruning trashes; it never deletes

`_prune` calls `drive.trash_file`, which is `files().update(body={"trashed": True})`,
never `files().delete()`. Drive empties a Shared Drive's trash on its own after 30 days.

- **Why not grant Manager instead?** Manager would make permanent deletion work, and
  it would also let the backup key empty the trash, deleting the archive for good.
  That is the one thing a stolen backup credential should not be able to do. Content
  manager can trash but not empty the trash, so a pruned object can still be restored
  from the Shared Drive's trash for 30 days.
- **Storage.** A pruned object still counts against the Shared Drive's storage until
  Drive empties the trash. So the folder settles at about `retention_days + 30` days of
  backups, not `retention_days`.
- **Checked, not trusted.** `trash_file` raises if Drive's answer does not show the
  object as trashed, so `pruned_count` counts only objects that really left the folder.
- Listings ask for `trashed = false`, so an object is trashed once, and trashed objects
  do not count toward the `min_keep` floor.

### The retry budget is per-stall, not per-file

A 20 GiB tarball is roughly a thousand 20 MiB chunks and can be three hours on the
wire. Five transient 5xx spread over three hours is normal Drive behaviour, not a
broken upload — so `upload_file` resets its attempt counter *and* its backoff every
time a chunk lands. Five **consecutive** failures abort; five failures over three
hours of steady progress do not.

### An unverified upload is trashed, not kept

Drive's reported `size` is compared to the local byte count, and where Drive returns
an `md5Checksum` it is compared to a locally computed MD5 (streamed in 8 MiB blocks
— a multi-GB file is never read into memory). On any mismatch the remote object is
**moved to the trash** and the run fails. (Trashed, not deleted, for the same role
reason as pruning.) A truncated upload left in the folder is worse than no
upload, because it looks like a backup. Which check actually ran (`size` vs
`size + md5`) is recorded per artefact in the log's Details.

### Retention has two independent floors

Objects older than `retention_days` are moved to the trash, except:

- the newest `min_keep` objects are never pruned, whatever their age; and
- **nothing** is pruned when the listing returns fewer than `min_keep` objects, so a
  partial or truncated listing cannot cascade into pruning the tail of the archive.

`min_keep` counts **objects, not runs**, and a full run uploads three of them
(database, public files, private files). That is why it moved from 14 to 21 when
the schedule went nightly-full: 14 objects had been a fortnight of nights under the
old one-object-a-night mix and would have become four and a half.

`createdTime` is parsed as RFC-3339 into an aware UTC datetime and compared against
an aware UTC cutoff. Anything unparseable is left alone — an unreadable timestamp is
not evidence that a file is old.

Pruning is best-effort: the upload has already succeeded by then, so a listing or
trash failure is recorded in the log and reported, not turned into a failed run. Each
object that could not be trashed is listed under `trash_errors` in the log row's
Details, with Drive's error, and the run writes **one** Error Log row titled
"Offsite Backup: prune failed" that lists them all. Until v1.847.1 it wrote one row
per object, so a single cause added about three rows a night. The failed objects stay
in the folder and the next run tries them again.

> The folder must be **dedicated** to these backups. Retention prunes by age, not
> by filename.

### `Running` rows are the concurrency guard, so they must be reconcilable

A run inserts its log row as `Running` and **commits immediately** — an uncommitted
row is invisible to the process that needs to see it. The cost of that design is
that a run only ever leaves `Running` from inside its own process: a SIGKILL, an OOM
during a multi-GB dump, or a plain `bench restart` mid-upload strands the row
forever, and the stranded row then blocks every future run, silently.

`reconcile_stale_runs()` fails any `Running` row older than the job timeout plus a
grace margin, and is called at the top of **every** entry point including the
watchdog.

### Skips are logged

A run that bails because another is in flight writes a `Skipped` row. A line in a log
file nobody reads is how a scheduled backup quietly stops happening for a year.

### The watchdog checks the two tiers separately

Database (any type) against `alert_if_older_than_hours`, full (`Nightly` /
`Manual Full`, plus the historical `Weekly`) against
`alert_if_full_older_than_hours`.

The nightly full backup does not make this redundant. Every scheduled run now
satisfies both tiers at once, so they come apart in exactly one case: the nightly
run is failing and somebody is taking database-only backups by hand to keep going.
That is precisely when the aggregate "last successful backup" reads healthy and no
files have been shipped for a week. Both thresholds are 36 hours now — one missed
night, one cycle of grace — where the full tier used to sit at 192 because it only
had a shot at running once a week.

This is also the only check that catches *nothing running at all*. A failure email
only ever fires when a job actually ran and threw; a disabled scheduler, a dead
worker or a dropped hook produce no failures to report, just silence.

### Nothing ever renders frame locals — and there are two doors

Failures record `frappe.get_traceback()` with the default `with_context=False`. With
context on, the rendered locals of a failing Drive call include the parsed service
account key — which would then sit in the log row, the Error Log **and** the outbound
failure email. That closes the front door.

The back door is Frappe's own. `background_jobs.execute_job` logs any *escaping*
exception with `frappe.log_error(title=method_name)` and **no message**, and
`log_error` with no message falls back to `get_traceback(with_context=True)`. Frappe's
sanitiser redacts only the exact dict keys `password`, `passwd`, `secret`, `token`,
`key` and `pwd` — and a service account key's field is named **`private_key`**, which
is not one of them. So a plain `raise` would publish the key into the Error Log no
matter how carefully this module logged its own traceback.

`execute_backup` therefore re-raises a message-only `RuntimeError(...) from None`
pointing at the log row. `from None` matters: implicit chaining would render the
original frames anyway. `_redact()` strips PEM private-key blocks from anything stored
or emailed as a third line of defence.

### The failure alert is committed, not just queued

`frappe.sendmail` only *inserts* an Email Queue row; it does not commit. On the failure
path the exception then reaches `execute_job`, which calls `frappe.db.rollback(chain=True)`
**before** it logs — so an alert queued and left uncommitted is thrown away, and a failed
backup notifies nobody. Success alerts return normally and are committed by `execute_job`,
so the bug would have been invisible in any test with `notify_on_success` on and only bitten
on the path the alert exists for. The `finally` commits after notifying.

(`sendmail(now=True)` is not a fix here — on v16 it defers via `frappe.db.after_commit`,
which the same rollback resets.)

### `SystemExit` is caught too

`execute_backup` catches `BaseException`, not `Exception`. With `encrypt_backup` on,
Frappe's `BackupGenerator.backup_encryption()` calls `sys.exit(1)` when `gpg` is missing
— so the single most likely failure in the whole run raises `SystemExit`. Catching only
`Exception` would skip the bookkeeping entirely and finalise a `Failed` row with a blank
error and an alert reading "No traceback was captured", which is the least useful possible
report of the most likely failure. `SystemExit` and `KeyboardInterrupt` are re-raised
unchanged so a worker shutdown still shuts the worker down.

## Relationship to `google_drive/`

None, deliberately. [`../google_drive/`](../google_drive/README.md) provisions
per-project folders on a different Shared Drive with a different service account and
its own client builder. The duplication between `drive.py` and `drive_utils.py` is
the isolation: a compromise of the widely-shared project Drive credential must not
also hand over the encrypted database dumps. Do not consolidate them.

## Alerts

`alert_recipients` on the settings form, comma separated; falls back to
`admin_alert_recipients` in `site_config.json` when blank, so the first failure after
go-live is not reported to nobody. `notify_on_success` is off by default — the
watchdog already reports silence, and a nightly "it worked" email is a nightly email
nobody reads.
