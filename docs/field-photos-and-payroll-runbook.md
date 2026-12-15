# Field photos and payroll hours — runbook

Operational notes for WP-2 (photo capture gate), WP-3 (photo routing) and WP-8 (payroll
hours export), all shipped in v1.241.0.

Design rationale lives next to the code — see
[`workforce/README.md`](../erpnext_enhancements/workforce/README.md) and the module
docstrings in `workforce/photo_gate.py`, `workforce/photo_routing.py` and
`workforce/payroll_export.py`. This file is what you need at 7am.

---

## Before you switch anything on

**The time clock is essentially unused.** As of 2026-08-04 production has **0 Job Intervals**
and 16 Time Kiosk Logs. Everything below is built and tested but has never met a real crew.
Roll the kiosk out first; switch the photo gate on second, and not on the same day.

---

## WP-2 — the photo capture gate

### Turning it on

**Time Kiosk Settings → Job Photo Capture.**

| Setting | Default | Effect |
|---|---|---|
| `require_job_photos` | **off** | Master switch. A technician cannot Switch or Stop without a photo or a reason. |
| `min_photos_per_interval` | 1 | How many photos satisfy the gate. A configured 0 is floored to 1. |
| `allow_photo_skip` | **on** | Let a technician close with a reason instead of a photo. |
| `require_skip_reason` | on | A skip must carry text. |

Changes take effect on the next `log_time` call. No deploy, no restart, and no waiting for a
device to pick up a new bundle — the server re-reads settings every time.

### Turning it off

Untick `require_job_photos`. Photos already captured are untouched; intervals already closed
keep their recorded `photo_status`.

### What is enforced, and where

Server-side, in `api.time_kiosk.log_time`, for **Switch** and **Stop** only. Pause and Resume
are not gated — pausing for lunch is not the end of a job, and requiring a photo for it would
train everybody to skip.

The kiosk also prompts in the browser. That prompt is a courtesy: a field device is offline
half the day and serving a cached bundle of unknown age, so client-side validation there is a
suggestion, not enforcement.

### The offline behaviour — read this before fielding a complaint

**A photo still queued on a phone satisfies the gate.** The row is written to the Job Interval
the instant the shutter fires, carrying a device-minted `client_uid`; the bytes upload
whenever there is signal. So:

- a technician on a site with no coverage **can** clock out;
- the photo is not lost — it shows as `Pending` on the interval and in Job Photo Compliance;
- if the upload never completes, that is visible as a pending row rather than a missing one.

This was a deliberate choice and it is the difference between the feature shipping and it
being switched off in week two. **`allow_photo_skip = 0` turns the gate into a hard block with
no escape hatch — that remains an open people decision, not an engineering one.**

### When somebody says "it won't let me clock out"

1. Are they trying to Switch/Stop, or Pause? Pause is never gated.
2. Did the camera capture actually register? Check the Job Interval's Photos table. A row
   with status `Pending` is enough.
3. Is `allow_photo_skip` off? Then there is no way through by design — that is the setting to
   revisit, not the technician.
4. Emergency: untick `require_job_photos`. Everyone can clock out immediately.

---

## WP-3 — where the photos go

A photo whose bytes have landed is enqueued to `photo_routing.route_job_photo` (long queue,
`enqueue_after_commit`). It:

1. copies the File onto the **Project** and the **Task**;
2. tags every copy `job-photo`, `cust:<customer>`, `vs:<value stream>`, `shot:<YYYY-MM-DD>`;
3. attaches a copy to the **Customer** *only* when the Project cannot carry it into Drive.

**It never calls Google Drive.** `google_drive/drive_sync.on_file_attached` already fires on
every `File` `after_insert`, finds the folder id on the attached document, and enqueues the
upload — idempotently (it bails once `custom_drive_file_id` is set) and with quota/auth
failures logged to Drive Sync Log with a replayable payload. So routing's job is to make sure
the File is attached to something that *has* a folder.

### Finding photos

**Job Photo Library** (Workforce; System Manager / Sales Manager / Sales User / Projects
Manager). Filter by customer, project, value stream, featured-only, and date range. Thumbnails
inline. No knowledge of which technician clocked onto what is required — that is the whole
point.

Only `Uploaded` photos are listed. A pending row has nothing to show, and a library rendering
broken thumbnails teaches people it is broken. Pending photos live in Job Photo Compliance.

### Featuring a job for marketing

Tick **Feature This Job** on the Project and write a Feature Note. The **Featured Jobs**
report (Project Enhancements) sorts upcoming work first, so a photographer can be booked
*before* the crew leaves — a story needs the before, the middle and the after, and two of
those are unrecoverable once the truck pulls away. A flagged job with zero photos shows in red.

### If photos are not reaching Drive

1. Is Drive sync enabled at all? (`google_drive` settings.)
2. Does the Project have a `custom_drive_folder_id`? If not, routing should have fallen back
   to the Customer — check the Customer's attachments.
3. Is `custom_drive_folder_missing` set? Somebody deleted the folder in Drive;
   `drive_sync.reconcile_drive_links` sets that flag and routing honours it.
4. Check **Drive Sync Log** for `Upload to Drive` / `Failed` rows. The payload there is
   replayable.

The local copy is never at risk in any of these paths.

---

## WP-8 — payroll hours export

### What it produces

The payroll company's **employer timesheet CSV** for one semi-monthly period, named
`EmployerTimeSheet 12-1-2026 to 12-15-2026.csv`. The layout is the firm's, kept byte for byte
(CRLF line ends, a seven-row header block, a three-row column header, one row per employee
sorted by last name, a `Totals` row of `=Sum(...)` formulas). The Workforce README's *Payroll
hours export* section has it column by column.

**The firm's name and codes are not in this repository**, which is public. They live in
**Payroll Export Settings** and ship blank, and the file is refused until they are set.

### Running a period

1. Open **Payroll Hours Period** (System Manager / HR Manager / Accounts Manager) and make a
   new one. Period From defaults to the 1st or 16th of the period being paid; the end date
   and a default pay date follow. Change the pay date if the firm's differs.
2. Save. The lines fill from the records: clocked Regular and Overtime, PTO from approved
   Time Off Requests, holiday hours from the paid holiday list, S/H and the healthcare
   stipend from each Employee record.
3. Read the **Check Before Export** block and fix what it lists. A missing payroll number or
   classification is fixed on the Employee record, then **Refresh from Records**.
4. Type what ERPNext does not hold: Bonus, Commission, Additional Hourly hours, Services,
   Per Diem. Correct any hours that are wrong; the line's **Keep Typed Hours** ticks itself,
   and a later refresh leaves that line's figures alone.
5. Press **Download Payroll File** and upload the file to the firm. Downloading it again
   later asks why, and the reason is kept on the period.

The **Payroll Hours Export** report shows the same figures read-only. Its **Open Payroll
Hours Period** button goes to the period, and **Download Internal Workbook** gives the
Internal Costing and Waiting for Approval sheets.

### Regular and overtime hours (v1.480.0)

`Reg` and `OT` carry the weekly split: hours past
`Time Kiosk Settings → Overtime Weekly Hours` (default 40) inside an FLSA workweek starting on
`Overtime Week Start` (default Sunday) are overtime, in chronological order, and only intervals
that *start* inside the pay period count toward it even when their workweek straddles the
period boundary. There is no daily overtime (Utah). The arithmetic is `workforce/overtime.py`
and it is hours only. **Hours Rounding** in Payroll Export Settings rounds each interval
(exact, nearest quarter hour or nearest 6 minutes) before it is added up.

### What it will not do

Nothing in this app multiplies an hour by a premium. **`hrms` is not installed on this
site**: no Salary Structure doctype, no salary slips, no payroll module. Overtime pay is the
firm's arithmetic. Reimbursements are paid through QuickBooks, so that column stays empty.

Salaried employees report a flat **86.67** hours (2080 / 24) and no overtime. By default PTO
and holidays leave that figure alone; **Salaried PTO and Holidays** in the settings can take
them out of it instead.

### The internal workbook: Internal Costing (v1.480.0)

**Internal Costing**, with a header row saying it is not to be sent. Per employee: position,
tier, pay type, hourly rate, regular and OT hours, straight-time gross ((regular + OT) × rate)
and burdened labour cost. It exists so the accountant can reconcile the firm's return against
what the clock and the pay-rate table say without opening a form per person. The rate comes
from `Employee → Pay Rates` (permlevel 1; HR Manager, Accounts Manager, System Manager); see
the Workforce README's "Pay rates and costing" section and ADR 0013. It is never part of the
payroll file.

### Employee numbers

The firm keys on its own employee number, which is not the ERPNext employee id. It lives in
core `Employee.employee_number`. A new hire has no number until somebody sets it; they still
get a line, and the file is refused until they have one. Silently dropping somebody from a
payroll file is the worst failure mode this module has, so it does not do that.

Someone the firm should not be paid through this file (for example, paid elsewhere) is
marked **Leave Off the Payroll File** on their Employee record. The period's review lists them,
so leaving somebody off is always on purpose.

### Before relying on it

The time clock has not been used for a whole period yet. Until it has, type hourly people's
hours on the period; the review says when the clock recorded nothing. Once a full period has
been clocked, compare the period's lines with the hand-made figures for the same period before
trusting the clocked hours.

Expect the first comparison to differ on interval boundaries rather than arithmetic: an
interval spanning midnight into the next period is credited whole to the period it *started*
in, matching how the manual sheet has always handled an overnight callout.

---

## Retention

**Location logs are kept forever as of v1.480.0.** `Time Kiosk Settings.retention_days` is
`0` (the operations manager, 2026-09-17): the trail is the evidence behind a corrected timesheet and a labour-cost
dispute, and the 90-day purge had already deleted the first sixteen points before anyone asked
about them. Setting a number of days re-enables `purge_old_location_logs`.

**Photos are still an open decision.** No retention policy has been set or implemented for
job photos, deliberately — that decision was flagged as leadership's and nothing here quietly
assumes an answer. Photos accumulate indefinitely until one is made.
