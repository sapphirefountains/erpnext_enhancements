# Platform Updates

The ERPNext half of the automatic Frappe/ERPNext update. The work itself happens outside the
site: a Cloud Scheduler job runs the `app-upstream-auto` Cloud Build trigger, and
[`infra/upstream_auto.py`](../../infra/upstream_auto.py) picks a release pair, writes a pre-flight
report, updates the test VM, checks it, then updates production and checks it, every time through
[`infra/bench_update.sh`](../../infra/bench_update.sh) `upstream`. This module is where that work
asks permission and leaves its record. The runbook is
[`infra/README.md`](../../infra/README.md), section 13, "Automatic updates".

| File | What it is |
|---|---|
| [`doctype/platform_update_settings/`](doctype/platform_update_settings/) | Single: the off switch (ships off), who is emailed, the soak, the pins, the update window, what to do when the test VM is down |
| [`doctype/platform_update/`](doctype/platform_update/) | One record per release pair, `UPD-<frappe>-<erpnext>`: status, pre-flight report, results, the backup and commits to go back to, the log, and the Approve / Retry / Skip buttons |
| [`agent.py`](agent.py) | `state`, `record` and `health`, run by `bench execute` from `bench_update.sh` over ssh. Never raise (see the module docstring for why) |
| [`api.py`](api.py) | The three buttons: POST only, System Manager only |
| [`rules.py`](rules.py) | The record's rules with no frappe import: name, status moves, which fields a run writes, when to email |

## Nik's picks (2026-11-30)

- **Schedule:** Monday to Thursday nights at 02:45 Mountain (Tuesday to Friday mornings), after
  the 02:00 offsite backup and with somebody at work the next morning. Set in Terraform
  (`upstream_auto_schedule`), not here.
- **Soak:** 2 days after GitHub publishes a release (`soak_days`).
- **Approval:** automatic, but a release the pre-flight report flags waits for Approve
  (`hold_flagged` on, `approve_each` off).
- **Test site:** when the test VM cannot be updated first, production holds and he is emailed;
  Approve sends that release to production without the test site.

## The statuses

| Status | Means | Next |
|---|---|---|
| Waiting for Approval | Flagged, every release waits, or the test VM is down | **Approve** or **Skip This Release** |
| Approved | A person said yes; installs at the next scheduled run | the run |
| Queued | Would install, but the run could not start it (outside the window, a deploy in the way) | the next run, or Approve / Skip |
| Running | A run is installing it. One left Running after its build ended blocks the automation like a failure | **Retry** or **Skip** |
| Succeeded | Installed on production and healthy. Older open records it overtakes become Skipped | — |
| Failed | The update or a health check failed. **Nothing else installs until Retry or Skip** | read the build log, then **Retry** or **Skip** |
| Skipped | A person skipped it, or a newer install overtook it | — |
| Dry Run | What a manual dry run found; changes nothing and approves nothing | Approve, or a live run |

A record is emailed (to `notify`) when it moves into Waiting for Approval, Succeeded or Failed, and
on every dry run.

## The health check

After each VM's update and restart, `bench_update.sh health` asks:

1. the web workers for `/api/method/ping` (127.0.0.1:`webserver_port`, with the site's name as the
   host), for up to three minutes;
2. `tabInstalled Application` for both versions, which must equal the tags just installed;
3. the Error Log for **kinds** of error (its `method`, the title) that appeared since the update
   began and did not appear in the 7 days before. Recurring ones are listed but do not fail it.
   Production logged 11 rows of 3 kinds in the 3 days before this shipped, so "nothing new" is a
   fair bar;
4. `Deleted Document` for any DocType deleted since then: `bench migrate` force-deletes a DocType
   whose controller fails to import (CLAUDE.md, `remove_orphan_doctypes`), and exits 0 doing it.

## What this module does not do

- It installs nothing and runs no shell command. The site cannot update itself safely: a migrate
  run from inside the site it migrates would be killed by its own restart.
- It does not move the bench's other apps (payments, telephony, newsletter,
  frappe_assistant_core). Those still go by hand, as section 13 of the runbook describes.
