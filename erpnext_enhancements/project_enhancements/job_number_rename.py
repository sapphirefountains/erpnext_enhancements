"""Give the old Service and Events jobs their SRV- and EVT- numbers (v1.899.0).

v1.831.0 numbered new Service jobs ``SRV-#####`` and new Events jobs ``EVT-#####`` and left every
job that already existed on ``PRJ-#####`` (``job_prefixes.py``). On 2026-12-10 the operations
manager asked for the history to follow, and picked, the same day:

* **Same number, new letters.** ``PRJ-00566`` becomes ``SRV-00566`` (or ``EVT-00566``). People
  remember the number, and it stays unique: the PRJ- counter handed each number out once.
* **Decided by Project Type** (labelled "Project Stage"), not by value stream. The type is what
  numbers a new job, and most Service jobs have no value stream at all (283 of 363 on prod).
* **A clash stays put.** ``PRJ-00101`` is a Service job, but ``SRV-00101`` was taken by a new job
  on 2026-12-02, so it keeps its PRJ number. Any job whose new name exists is left the same way and
  is listed by :func:`status`.
* **The counters move at deploy.** ``patches/move_job_rename_counters.py`` raises the SRV- and EVT-
  rule counters to the PRJ- rule's (787 that day), so from the deploy on the next new job is
  ``SRV-00788`` and can never be handed a number a renamed job holds (:func:`ensure_counters`). Every
  run checks again before it renames anything.
* **Only the backlog.** A job is renamed only if it was created before its new prefix's naming rule
  existed (2026-11-19 12:58 on prod, when v1.831.0 seeded the rules; all 428 were older). A PRJ- job
  created after that was not Service or Events when it was named, so it is a retype, and a retype
  never renames a job: a Build job set to Service by mistake stays PRJ-, and setting it back changes
  nothing (:func:`candidates`).
* **Visits and Drive folders follow.** A visit's number carries its job's (``PRJ-00179-2026-V001``),
  so it is renamed with the job, and so is the job's Drive folder (``PRJ-00566 - Fountain Repair``).
  Most folders on prod carry the short number (``PRJ-121 Water Feature Repair``), so from
  v1.902.0 a folder is renamed when it leads with ``PRJ-`` and the job's own number in any number of
  digits (:func:`folder_target`); the folders v1.899.0 left alone for that reason are tried again.

What one rename does
--------------------
``frappe.rename_doc`` (frappe v16.63.2, ``model/rename_doc.py``) rewrites every Link field that
points at the Project (107 on prod: ledger entries, invoices, tasks, timesheets and the rest), the
Dynamic Links (Comments, ToDos, Communications, QuickBooks Sync Mappings), File attachments,
Versions and child rows, and adds a "renamed from" comment to the timeline. The Project's
``after_rename`` hook (``project_id.follow_rename``) keeps ``custom_project_id`` equal to the name.
Then, in the same transaction, this module:

* stores the old number in ``custom_former_name`` ("Previous Number"). Global search, the Project
  link search (``search_fields``), Desk search (``api/desk_search.py``) and the QuickBooks job
  matcher (``mapping._match_project``) all read it, so the old number still finds the job;
* renames each of the job's visits (``PRJ-00179-2026-V001`` to ``SRV-00179-2026-V001``) and moves
  their Calendar Sync Link rows to the new name. Those rows keep the name in Data fields, which
  ``rename_doc`` does not touch. ``visit_names.current_visit_name`` still opens a visit by its old
  number, for the links already sent;
* copies the job's ``tabSeries`` rows (the visit series ``PRJ-00179-2026-V``) to the new key, keeping
  the higher counter, so the job's next visit is numbered after the ones it has instead of starting
  again at V001. Change Orders are numbered from the table itself (``quality/change_orders.co_name``),
  not ``tabSeries``, and no job being renamed has one;
* points the Drive Link Manager's suggestions (``Drive Link Candidate.reference_name``, a Data field)
  at the new name, so applying one afterwards does not fail with "no longer exists".

It leaves alone the text that already holds the old number: printed and signed contracts, emails
already sent, QuickBooks' own job names, Calendar event titles until their next sync, and notes. A
customer-portal address ``/maintenance-records/<old visit number>`` does not resolve, but those
record pages look unreachable already (``portals/README.md``: the DocType has no ``route`` field).

How it runs
-----------
Nothing happens until somebody ticks **Rename old Service and Events job numbers** on Projects
Settings (``custom_rename_old_job_numbers``, default off). Then every five minutes
(``hooks.py``, ``3-59/5 * * * *``) :func:`run_scheduled` renames up to :data:`BATCH` jobs within
:data:`DB_BUDGET` seconds, one transaction per job, and then renames the Drive folders of jobs
already renamed. ``run()`` does the same from ``bench execute``.

It is not a patch. Hundreds of renames take far longer than a deploy can wait (``bench migrate`` is
the deploy, inside Cloud Build's timeout), and the deploy flushes the job queue. So the Project
table is the work list: a job still on PRJ- with a Service or Events type is still to do, and a
renamed job with a Drive folder and no ``Rename Folder`` row in the Drive Sync Log still needs its
folder renamed. A run lost to a deploy is picked up by the next one.

Every rename clears the whole site cache (``rename_doc`` ends with ``frappe.clear_cache()``): pages
are slower, and short-lived keys go with it, among them e-sign emailed codes and their send limit
(``esign/email_code.py``), the calendar time-off lock and the ``dynamic_link_map::*`` keys. So
:func:`run_scheduled` works only inside :data:`WINDOW`, the evening and night in site time;
``run()`` by hand ignores it.

A job whose rename fails is rolled back whole and keeps its PRJ number. It writes one Error Log row
(:data:`LOG_TITLE`, with the job number only) and is not tried again for :data:`RETRY_AFTER`
seconds. That wait, and the Drive pause, live in cache keys under ``job_number_rename:``, which
``hooks.py`` lists in ``persistent_cache_keys`` so the next rename's cache clear spares them. A
deploy's FLUSHDB still empties them, which costs one more try. Nothing here raises out of the
scheduler.
"""

import re
import time

import frappe
from frappe.utils import cint, now_datetime

from erpnext_enhancements.project_enhancements import job_prefixes

DOCTYPE = "Project"
VISIT = "Sapphire Maintenance Record"
CALENDAR_LINK = "Calendar Sync Link"
NAMING_RULE = "Document Naming Rule"
DRIVE_LOG = "Drive Sync Log"
LINK_CANDIDATE = "Drive Link Candidate"

#: The switch: a Check Custom Field on the Projects Settings Single, default 0.
SETTINGS = "Projects Settings"
SWITCH = "custom_rename_old_job_numbers"

#: Where the old number is kept, and the Drive folder fields on Project.
FORMER = "custom_former_name"
FOLDER = "custom_drive_folder_id"
FOLDER_MISSING = "custom_drive_folder_missing"

#: A name this applies to: the default prefix and exactly the naming rule's digits.
OLD_NAME = re.compile("^" + re.escape(job_prefixes.DEFAULT_PREFIX) + rf"(\d{{{job_prefixes.DIGITS}}})$")
#: The same test for MariaDB's REGEXP, without the escapes.
OLD_NAME_SQL = f"^{job_prefixes.DEFAULT_PREFIX}[0-9]{{{job_prefixes.DIGITS}}}$"

LOG_TITLE = "Job number rename"

#: Jobs renamed per run, and the seconds a run may spend renaming and then on Drive folders (measured
#: from the start of the run). A scheduled job runs on the default queue, which stops it at 300s.
BATCH = 40
DB_BUDGET = 100
DRIVE_BUDGET = 170

#: Hours (site time) the scheduler may rename in: from 19:00 to 05:00. Every rename clears the whole
#: site cache, so it stays out of the working day.
WINDOW = (19, 5)

#: A job whose rename failed is not tried again for this long. Keys under ``job_number_rename:`` are
#: spared by ``frappe.clear_cache()`` (``persistent_cache_keys`` in hooks.py).
RETRY_AFTER = 6 * 3600
FAILED_KEY = "job_number_rename:failed"

#: Drive: the Drive Sync Log action written for each folder, the failures after which a folder is no
#: longer tried, and the pause after Drive could not be reached at all.
DRIVE_ACTION = "Rename Folder"
DRIVE_ATTEMPTS = 3
DRIVE_PAUSE = 3600
DRIVE_PAUSE_KEY = "job_number_rename:drive_paused"
#: Why a folder keeps its name, written to the Drive Sync Log's ``error`` (the dry run groups by it).
KEPT_GONE = "The folder is gone or in the trash."
KEPT_ALREADY = "The folder already has the new number."
KEPT_DEAL = "The folder is named after a deal, not a job number."
KEPT_OTHER_JOB = "The folder name leads with another job's number."
KEPT_NO_NUMBER = "The folder name does not start with a job number."
#: v1.899.0 skipped every short-number folder with this reason. Nothing writes it now, and a folder
#: logged with it is tried again (:func:`pending_folders`).
RETIRED_SKIP = "The folder name does not start with the old number."
#: A folder name that leads with a job number: letters, a hyphen, digits, then no digit.
LEADING_NUMBER = re.compile(r"^([A-Z]+-)(\d+)(?!\d)")
#: A folder named after a deal: the old ``OPP000103 ...`` names and today's ``CRM-OPP-2026-...``.
DEAL_NAME = re.compile(r"^(CRM-)?OPP", re.IGNORECASE)
#: No ``Rename Folder`` row is older than this release, so the log is read from here on, through its
#: ``creation`` index, instead of all of it every run.
LOG_SINCE = "2026-12-10"
#: Renamed jobs whose folder is settled (renamed, kept, or given up after the attempts), so a run with
#: nothing left reads no log at all. When it expires, or a deploy flushes the cache, one scan writes it.
#: v1.902.0 gave it a new key: v1.899.0's (``...:folders_done``) counts the retired skips as settled,
#: and a key that outlived the deploy would keep them from being tried again.
FOLDERS_DONE_KEY = "job_number_rename:folders_settled"
FOLDERS_DONE_TTL = 24 * 3600

#: A MariaDB named lock, so a ``bench execute`` run and the scheduler never rename at once.
LOCK = "erpnext_enhancements.job_number_rename"


# ---------------------------------------------------------------------------- pure helpers


def new_name_for(name, project_type):
	"""``SRV-00566`` for ``PRJ-00566`` of type Service, ``EVT-00566`` for Events, else None."""
	match = OLD_NAME.match(name or "")
	if not match:
		return None
	prefix = job_prefixes.prefix_for(project_type)
	if prefix == job_prefixes.DEFAULT_PREFIX:
		return None
	return prefix + match.group(1)


def carry(name, old, new):
	"""``name`` with its leading job number ``old`` changed to ``new``; None if it does not lead with it.

	For a visit (``PRJ-00179-2026-V001``), a ``tabSeries`` key (``PRJ-00179-2026-V``) and a Drive
	folder (``PRJ-00179 - Fountain Repair``). The number has to end where ``old`` ends, so
	``PRJ-0017`` never carries ``PRJ-00179``'s name.
	"""
	name = name or ""
	if not old or not name.startswith(old):
		return None
	rest = name[len(old) :]
	if rest[:1].isdigit():
		return None
	return new + rest


def folder_target(current, former, new):
	"""``(new folder name, None)``, or ``(None, why it keeps its name)``.

	A folder is renamed when it leads with ``PRJ-`` and the job's own old number, in full or short
	(``PRJ-00121 - Water Feature Repair`` or ``PRJ-121 Water Feature Repair``). Only that leading number changes, to the
	job's new name in full, as the app names a new folder (``SRV-00121``); the rest stays as typed:
	``PRJ-121 Water Feature Repair`` becomes ``SRV-00121 Water Feature Repair``. A folder named after a deal
	(``OPP000103 ...``) or leading with another job's number (``PRJ-125 ...`` linked to SRV-00132)
	is not this job's to rename.
	"""
	current = current or ""
	if carry(current, new, new):
		return None, KEPT_ALREADY
	match = LEADING_NUMBER.match(current)
	if match and match.group(1) == job_prefixes.DEFAULT_PREFIX:
		if int(match.group(2)) == number_of(former):
			return new + current[match.end() :], None
		return None, KEPT_OTHER_JOB
	if DEAL_NAME.match(current):
		return None, KEPT_DEAL
	if match:
		return None, KEPT_OTHER_JOB
	return None, KEPT_NO_NUMBER


def number_of(name):
	"""The digits after the prefix, as an int."""
	return int(name[-job_prefixes.DIGITS :])


def prefix_of(name):
	return name[: -job_prefixes.DIGITS]


def in_window(hour, window=WINDOW):
	"""True when ``hour`` (0 to 23, site time) is inside ``window`` ``(start, end)``; it may wrap midnight."""
	start, end = window
	if start <= end:
		return start <= hour < end
	return hour >= start or hour < end


# ---------------------------------------------------------------------------- reading state


def _has_column(doctype, column):
	try:
		return bool(frappe.db.has_column(doctype, column))
	except Exception:
		return False


def is_enabled():
	"""The Projects Settings switch. False when it is off, missing, or cannot be read."""
	try:
		return bool(cint(frappe.db.get_single_value(SETTINGS, SWITCH)))
	except Exception:
		return False


def _rules_created():
	"""``{prefix: creation}`` of Project's SRV- and EVT- naming rules, the earliest for each prefix."""
	prefixes = [prefix for prefix, _type, _start in job_prefixes.RULES]
	created = {}
	for row in frappe.get_all(
		NAMING_RULE,
		filters={"document_type": DOCTYPE, "prefix": ["in", prefixes]},
		fields=["prefix", "creation"],
	):
		# Two rules for one prefix (one deleted and made again, say): the earliest is when numbering
		# under it began, so a job made after that was numbered by a rule and is a retype.
		if row.prefix not in created or row.creation < created[row.prefix]:
			created[row.prefix] = row.creation
	return created


def candidates():
	"""``(to_rename, clashes)``, each ``[(old, new)]`` in name order.

	The backlog: every job still named ``PRJ-#####`` whose type is Service or Events and which was
	created before its new prefix's naming rule. ``to_rename`` for those whose new name is free,
	``clashes`` for those whose new name another job has.

	A PRJ- job created after the rule was named PRJ- because it was not Service or Events at
	insert, so its type was changed later. Renaming it would make a mistaken retype permanent, so it
	is left out, as is everything when a prefix has no rule (nothing numbers new jobs that way).
	"""
	types = tuple(rule_type for _prefix, rule_type, _start in job_prefixes.RULES)
	rows = frappe.db.sql(
		"""SELECT `name`, `project_type`, `creation` FROM `tabProject`
		WHERE `name` REGEXP %(pattern)s AND `project_type` IN %(types)s
		ORDER BY `name`""",
		{"pattern": OLD_NAME_SQL, "types": types},
		as_dict=True,
	)
	created = _rules_created()
	pairs = []
	for row in rows:
		new = new_name_for(row.name, row.project_type)
		cutoff = created.get(prefix_of(new)) if new else None
		if cutoff is not None and row.creation and row.creation < cutoff:
			pairs.append((row.name, new))
	if not pairs:
		return [], []
	taken = set(frappe.get_all(DOCTYPE, filters={"name": ["in", [new for _old, new in pairs]]}, pluck="name"))
	to_rename = [(old, new) for old, new in pairs if new not in taken]
	clashes = [(old, new) for old, new in pairs if new in taken]
	return to_rename, clashes


def _rule(prefix, for_update=False):
	"""``(name, counter)`` of Project's naming rule for ``prefix``, ``(None, 0)`` when it has none."""
	names = frappe.get_all(
		NAMING_RULE,
		filters={"document_type": DOCTYPE, "prefix": prefix},
		pluck="name",
		order_by="counter desc",
		limit=1,
	)
	if not names:
		return None, 0
	counter = frappe.db.get_value(NAMING_RULE, names[0], "counter", for_update=for_update)
	return names[0], cint(counter)


def _cached_set(key):
	try:
		return set(frappe.cache.get_value(key) or ())
	except Exception:
		return set()


def _failed():
	return _cached_set(FAILED_KEY)


def _remember_failed(name):
	try:
		failed = _failed() | {name}
		frappe.cache.set_value(FAILED_KEY, sorted(failed), expires_in_sec=RETRY_AFTER)
	except Exception:
		pass


def status():
	"""Counts for checking progress, from ``bench execute`` or a console.

	It changes no record. Its folder count may write the settled-folders cache key
	(:data:`FOLDERS_DONE_KEY`), which only saves the next run a read of the Drive Sync Log.
	"""
	to_rename, clashes = candidates()
	folders = pending_folders() if _has_column(DOCTYPE, FORMER) else []
	renamed = frappe.db.count(DOCTYPE, {FORMER: ["is", "set"]}) if _has_column(DOCTYPE, FORMER) else 0
	return {
		"enabled": is_enabled(),
		"to_rename": len(to_rename),
		"clashes": [old for old, _new in clashes],
		"renamed": renamed,
		"folders_to_rename": len(folders),
		"waiting_after_failure": sorted(_failed()),
	}


# ---------------------------------------------------------------------------- the counters


def ensure_counters(to_rename):
	"""Raise a prefix's counter to the PRJ- rule's whenever a rename would land at or above it.

	A renamed job keeps its number. If the SRV- counter stood at 120, the new Service job created
	after it reached 565 would be given ``SRV-00566`` while ``PRJ-00566`` had become ``SRV-00566``
	too: a duplicate-name error in the middle of somebody's hand-off. So, before any rename, a
	prefix whose waiting renames include a number above its counter has its counter raised to the
	PRJ- rule's, which is above every number the PRJ- rule ever gave. On the first run that is both
	prefixes (to 787 on prod); after that, neither, until a PRJ- job is retyped Service or Events.

	The rule row is read ``FOR UPDATE``, as ``DocumentNamingRule.apply`` reads it when it gives out
	a number, so a job being created at the same moment waits for this. Returns
	``{prefix: (old counter, new counter)}`` for the counters it moved. The caller commits.
	"""
	highest = {}
	for _old, new in to_rename:
		prefix = prefix_of(new)
		highest[prefix] = max(highest.get(prefix, 0), number_of(new))
	if not highest:
		return {}
	_prj_rule, prj_counter = _rule(job_prefixes.DEFAULT_PREFIX)
	moved = {}
	for prefix, top in sorted(highest.items()):
		rule, counter = _rule(prefix, for_update=True)
		# No rule: nothing gives out new numbers under this prefix, so nothing can collide.
		if not rule or counter >= top:
			continue
		target = max(counter, prj_counter, top)
		frappe.db.set_value(NAMING_RULE, rule, "counter", target, update_modified=False)
		moved[prefix] = (counter, target)
	return moved


# ---------------------------------------------------------------------------- one rename


def _visits_of(old):
	"""The job's visits named after it (``PRJ-00179-2026-V001``), oldest number first."""
	if not frappe.db.exists("DocType", VISIT):
		return []
	return frappe.get_all(VISIT, filters={"name": ["like", old + "-%"]}, pluck="name", order_by="name asc")


def _rewrite_ref(ref, doctype, old, new):
	"""``<doctype>|<old>|<key>`` with the name changed, else ``ref`` unchanged."""
	parts = str(ref or "").split("|")
	if len(parts) >= 2 and parts[0] == doctype and parts[1] == old:
		parts[1] = new
	return "|".join(parts)


def _move_calendar_links(doctype, old, new):
	"""Point Calendar Sync Link rows at the new name, keeping their Google event.

	``content_hash`` is blanked so the next sync writes the event again with the new name.
	"""
	if not frappe.db.exists("DocType", CALENDAR_LINK):
		return
	for link in frappe.get_all(
		CALENDAR_LINK,
		filters={"source_doctype": doctype, "source_name": old},
		fields=["name", "source_ref"],
	):
		frappe.db.set_value(
			CALENDAR_LINK,
			link.name,
			{
				"source_name": new,
				"source_ref": _rewrite_ref(link.source_ref, doctype, old, new),
				"content_hash": "",
			},
			update_modified=False,
		)


def _carry_series(old, new):
	"""Copy the job's ``tabSeries`` rows to the new key, keeping the higher counter.

	The old rows stay: nothing numbers under them again, and keeping them costs nothing.
	"""
	rows = frappe.db.sql("SELECT `name`, `current` FROM `tabSeries` WHERE `name` LIKE %s", (old + "-%",))
	for key, current in rows:
		new_key = carry(key, old, new)
		if not new_key:
			continue
		frappe.db.sql(
			"""INSERT INTO `tabSeries` (`name`, `current`) VALUES (%s, %s)
			ON DUPLICATE KEY UPDATE `current` = GREATEST(COALESCE(`current`, 0), %s)""",
			(new_key, cint(current), cint(current)),
		)


def rename_project(old, new):
	"""Rename one job and everything numbered after it. Raises on any failure; the caller commits
	or rolls back, so a failure leaves the job and all its visits on their old names.

	``force=True`` because a visit has no ``allow_rename``. No ``ignore_permissions``:
	``frappe.rename_doc`` has no such keyword (``tests/test_uom_cleanup.py``), and the scheduler and
	``bench execute`` run as Administrator.
	"""
	visits = [(name, carry(name, old, new)) for name in _visits_of(old)]
	for _name, new_visit in visits:
		if frappe.db.exists(VISIT, new_visit):
			raise frappe.ValidationError(f"A visit named {new_visit} already exists")

	frappe.rename_doc(DOCTYPE, old, new, force=True, show_alert=False, rebuild_search=False)
	if _has_column(DOCTYPE, FORMER):
		frappe.db.sql(f"UPDATE `tabProject` SET `{FORMER}` = %s WHERE `name` = %s", (old, new))

	for name, new_visit in visits:
		frappe.rename_doc(VISIT, name, new_visit, force=True, show_alert=False, rebuild_search=False)
		_move_calendar_links(VISIT, name, new_visit)

	_carry_series(old, new)
	_move_link_candidates(old, new)


def _move_link_candidates(old, new):
	"""The Drive Link Manager's suggestions name the record in a Data field, which ``rename_doc``
	does not follow; applying one by the old name would fail with "no longer exists"."""
	if not frappe.db.exists("DocType", LINK_CANDIDATE):
		return
	frappe.db.sql(
		"""UPDATE `tabDrive Link Candidate` SET `reference_name` = %s
		WHERE `reference_doctype` = %s AND `reference_name` = %s""",
		(new, DOCTYPE, old),
	)


def _rebuild_search(doctypes):
	"""Global search holds each record's name, so renamed records are found again after this."""
	from frappe.utils.global_search import rebuild_for_doctype

	for doctype in doctypes:
		try:
			rebuild_for_doctype(doctype)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=LOG_TITLE, message=f"Global search for {doctype} was not rebuilt.")


def rename_batch(deadline, limit=BATCH):
	"""Rename up to ``limit`` jobs before ``deadline`` (``time.monotonic()``). Returns ``[(old, new)]``."""
	to_rename, _clashes = candidates()
	failed = _failed()
	to_rename = [(old, new) for old, new in to_rename if old not in failed]
	if not to_rename:
		return []

	ensure_counters(to_rename)
	frappe.db.commit()

	renamed = []
	visits_renamed = False
	for old, new in to_rename[:limit]:
		if time.monotonic() >= deadline:
			break
		try:
			had_visits = bool(_visits_of(old))
			rename_project(old, new)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			_remember_failed(old)
			frappe.log_error(
				title=LOG_TITLE,
				message=f"{old} was not renamed to {new}; it keeps its number.\n\n{frappe.get_traceback()}",
			)
			continue
		renamed.append((old, new))
		visits_renamed = visits_renamed or had_visits

	if renamed:
		_rebuild_search([DOCTYPE, VISIT] if visits_renamed else [DOCTYPE])
	return renamed


# ---------------------------------------------------------------------------- Drive folders


def pending_folders():
	"""``[(name, former, folder_id)]``: renamed jobs whose Drive folder still needs renaming.

	A folder is done once the Drive Sync Log has a ``Rename Folder`` row for the job that is Success
	or Skipped, and given up after :data:`DRIVE_ATTEMPTS` Failed ones. A Skipped row with
	:data:`RETIRED_SKIP` does not count: v1.899.0 wrote it for every short-number folder, so those
	are tried again by the next run, and the run after a deploy, until each has a row of its own.
	The Project table and the log are the work list, so nothing waits in the job queue for a deploy
	to flush. A folder the daily check has marked missing is left out. The log has no index on
	``action`` (44k rows on prod, December 2026), so it is read only from :data:`LOG_SINCE`, through
	its ``creation`` index, and not at all once every renamed job's folder is settled
	(:data:`FOLDERS_DONE_KEY`).
	"""
	if not (_has_column(DOCTYPE, FORMER) and _has_column(DOCTYPE, FOLDER)):
		return []
	missing = f" AND COALESCE(`{FOLDER_MISSING}`, 0) = 0" if _has_column(DOCTYPE, FOLDER_MISSING) else ""
	rows = frappe.db.sql(
		f"""SELECT `name`, `{FORMER}` AS former, `{FOLDER}` AS folder_id FROM `tabProject`
		WHERE COALESCE(`{FORMER}`, '') != '' AND COALESCE(`{FOLDER}`, '') != ''{missing}
		ORDER BY `name`""",
		as_dict=True,
	)
	settled = _cached_set(FOLDERS_DONE_KEY)
	rows = [row for row in rows if row.name not in settled]
	if not rows:
		return []
	done, failures = set(), {}
	for name, log_status, retired, count in frappe.db.sql(
		"""SELECT `reference_name`, `status`, COALESCE(`error`, '') = %s AS retired, COUNT(*)
		FROM `tabDrive Sync Log`
		WHERE `creation` >= %s AND `action` = %s AND `reference_doctype` = %s
		GROUP BY `reference_name`, `status`, retired""",
		(RETIRED_SKIP, LOG_SINCE, DRIVE_ACTION, DOCTYPE),
	):
		if log_status == "Success" or (log_status == "Skipped" and not cint(retired)):
			done.add(name)
		elif log_status == "Failed":
			failures[name] = cint(count)
	pending = [
		(row.name, row.former, row.folder_id)
		for row in rows
		if row.name not in done and failures.get(row.name, 0) < DRIVE_ATTEMPTS
	]
	waiting = {name for name, _former, _folder_id in pending}
	newly_settled = {row.name for row in rows} - waiting
	if newly_settled:
		try:
			frappe.cache.set_value(
				FOLDERS_DONE_KEY, sorted(settled | newly_settled), expires_in_sec=FOLDERS_DONE_TTL
			)
		except Exception:
			pass
	return pending


def _drive():
	"""``(service, shared_drive_id)``, or None when Drive is not set up here or was unreachable lately."""
	from erpnext_enhancements.google_drive.drive_utils import get_drive_service, get_service_account_info

	if frappe.cache.get_value(DRIVE_PAUSE_KEY):
		return None
	if not get_service_account_info():
		return None
	return get_drive_service()


def _log_folder(status, name, folder_id, file_name=None, error=None, payload=None):
	from erpnext_enhancements.google_drive.drive_sync import log_sync

	log_sync(
		DRIVE_ACTION,
		status,
		reference_doctype=DOCTYPE,
		reference_name=name,
		file_name=file_name,
		drive_file_id=folder_id,
		error=error,
		payload=payload,
	)


def rename_folder_of(service, shared_drive_id, name, former, folder_id):
	"""Rename one job's Drive folder from its old number to its new one. Returns the outcome.

	A folder that leads with the job's own old number is renamed (``PRJ-00566 - Fountain Repair`` to
	``SRV-00566 - Fountain Repair``, ``PRJ-121 Water Feature Repair`` to ``SRV-00121 Water Feature Repair``); any other keeps
	its name and is logged Skipped with the reason from :func:`folder_target`, as is one that is gone
	or in the trash. A Drive error is logged Failed and the
	folder is tried again on a later run, up to :data:`DRIVE_ATTEMPTS` times. An error that is not
	from Drive (no connection) is raised, so the caller can stop for this run.
	"""
	from googleapiclient.errors import HttpError

	from erpnext_enhancements.google_drive.drive_utils import get_folder_meta, rename_folder

	try:
		meta = get_folder_meta(service, folder_id, shared_drive_id)
		if meta is None or meta.get("trashed"):
			_log_folder("Skipped", name, folder_id, error=KEPT_GONE)
			return "gone"
		current = meta.get("name") or ""
		target, why = folder_target(current, former, name)
		if not target:
			_log_folder("Skipped", name, folder_id, file_name=current, error=why)
			return "kept"
		rename_folder(service, folder_id, target, shared_drive_id)
	except HttpError as error:
		_log_folder("Failed", name, folder_id, error=str(error))
		return "failed"
	_log_folder("Success", name, folder_id, file_name=target, payload={"from": current})
	return "renamed"


def rename_folders(deadline):
	"""Rename the Drive folders of renamed jobs until ``deadline``. Returns ``{outcome: count}``."""
	outcomes = {}
	todo = pending_folders()
	if not todo:
		return outcomes
	try:
		drive = _drive()
	except Exception:
		frappe.log_error(
			title=LOG_TITLE, message="Drive could not be opened; folders wait.\n\n" + frappe.get_traceback()
		)
		return outcomes
	if not drive:
		return outcomes
	service, shared_drive_id = drive
	for name, former, folder_id in todo:
		if time.monotonic() >= deadline:
			break
		try:
			outcome = rename_folder_of(service, shared_drive_id, name, former, folder_id)
		except Exception:
			# Not a Drive answer: no connection (the TEST site has no way out), DNS, a timeout.
			# One attempt per hour, not one per folder per run.
			frappe.cache.set_value(DRIVE_PAUSE_KEY, 1, expires_in_sec=DRIVE_PAUSE)
			frappe.log_error(
				title=LOG_TITLE,
				message="Drive could not be reached; folders wait an hour.\n\n" + frappe.get_traceback(),
			)
			break
		outcomes[outcome] = outcomes.get(outcome, 0) + 1
		frappe.db.commit()
	return outcomes


# ---------------------------------------------------------------------------- entry points


def run(limit=BATCH, db_budget=DB_BUDGET, drive_budget=DRIVE_BUDGET):
	"""One pass: rename up to ``limit`` jobs, then Drive folders. Ignores the switch, so it can be run
	by hand (``bench --site <site> execute erpnext_enhancements.project_enhancements.job_number_rename.run``).
	Returns what it did, or ``{"busy": True}`` when another run holds the lock.
	"""
	start = time.monotonic()
	got = frappe.db.sql("SELECT GET_LOCK(%s, 0)", (LOCK,))
	if not (got and cint(got[0][0])):
		return {"busy": True}
	try:
		renamed = rename_batch(start + db_budget, limit=limit)
		folders = rename_folders(start + drive_budget)
		return {"renamed": len(renamed), "folders": folders}
	finally:
		try:
			frappe.db.sql("SELECT RELEASE_LOCK(%s)", (LOCK,))
		except Exception:
			pass


def run_scheduled():
	"""``scheduler_events`` ``3-59/5 * * * *``. Does nothing outside :data:`WINDOW` or while the switch
	is off; never raises."""
	try:
		if not in_window(now_datetime().hour) or not is_enabled():
			return
		run()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title=LOG_TITLE, message=frappe.get_traceback())
