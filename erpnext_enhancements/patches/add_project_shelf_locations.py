"""The Project Shelf becomes a set of locations: the Warehouse tick, and its first ticks (v1.856.0).

**Why.** The Project Shelf was one warehouse, ``Project Shelf - SF``, named by
``Inventory Scanner Settings.project_shelf_warehouse``. In the week of 2026-11-23 the shop built
bays for it: two groups, ``Project Shelf 1`` and ``Project Shelf 2``, with four bays each
(``PS1-Bay 1`` .. ``PS2-Bay 4``), and counted the old shelf down to zero to recount the parts into
the bays. Nothing in the app knew the bays were the shelf: a count there named no job, the Bin
Manager offered to make a bay an item's bin, and bay stock counted as shop stock. The purchasing agent asked for
the bays to carry the Project Shelf tag (ER-2026-1360793, TASK-2026-03331).

**What makes a location part of the shelf now** (``inventory_enhancements/project_shelf.py``,
``warehouses``): the setting's warehouse, every Warehouse ticked **Project Shelf**, and every
location under a ticked group at any depth. A bay added to ``Project Shelf 1`` later is on the shelf
the moment it exists; a new group (``Project Shelf 3``) needs its tick, in the Desk.

In this order, each in its own step:

1. **The field.** ``Warehouse.custom_project_shelf``, a Check, created with
   ``create_custom_fields`` (``is_system_generated = 1``, so the fixture export skips it), the way
   ``add_job_sites_warehouse`` created the job-site field. A new column on a normal doctype with
   default 0, so MariaDB writes 0 into every existing warehouse as part of the ``ALTER``. Also named
   in ``hooks.after_install``, because ``bench install-app`` writes all of patches.txt to the Patch
   Log as already run.
2. **The first ticks, only while nothing is ticked yet.** When no warehouse has the tick (the field
   was just made), it is set on:

   * the warehouse the setting names (production: ``Project Shelf - SF``), so the old shelf, its
     ledger and its 43 tags stay part of the shelf even if the setting later points at a bay;
   * every enabled **group** whose ``warehouse_name`` starts with "Project Shelf", in the setting's
     company (production: ``Project Shelf 1 - SF`` and ``Project Shelf 2 - SF``), unless
     ``project_shelf_rules.flag_problem`` refuses it (a group holding the Boneyard, the receiving
     location or a job site).

   Written with ``frappe.db.set_value(..., update_modified=False)``: one column on three rows, no
   other field, no ``modified``, and none of Warehouse's own save logic. **Once anything carries the
   tick this step writes nothing**, so a tick somebody removed on purpose is never put back by a
   second run. On production on 2026-12-01 it writes exactly those three ticks.

What it does **not** write: no stock, no ledger row, no GL entry, no Project Shelf Tag, no setting.
The bays already hold stock moved there on 2026-11-30 (13 ledger rows in three bays); from this
release on that stock reads as the shelf's, by the jobs its rows carry. Eight of those rows are
receipts with no job (45 units in ``PS2-Bay 3``); they read as shelf stock no job claims, which the
reports and the Bin Manager say, and nothing here guesses a job for them.

**It cannot raise, so it says what it did.** A patch that raises aborts ``bench migrate``, which on
this repository is the deploy. Each step answers :data:`DONE`, :data:`ALREADY`, :data:`SKIPPED` or
:data:`FAILED` with its reason, the list is printed to the migrate output, and when a step was
skipped or failed one Error Log row titled :data:`REPORT_TITLE` says what to do by hand. Safe twice:
the second run finds the field and a tick already set, and answers "already" twice.
"""

import frappe

from erpnext_enhancements.inventory_enhancements import project_shelf_rules as rules

SETTINGS = "Inventory Scanner Settings"
SETTING = "project_shelf_warehouse"
FIELD = rules.FLAG_FIELD
SAVEPOINT = "add_project_shelf_locations"

DONE, ALREADY, SKIPPED, FAILED = "done", "already", "skipped", "failed"

#: The one Error Log row a run with a skipped or failed step leaves.
REPORT_TITLE = "Project Shelf locations patch (add_project_shelf_locations): finish these steps by hand"

RERUN = "bench --site <site> execute erpnext_enhancements.patches.add_project_shelf_locations.execute"

RECOVERY = {
	"field": f"Run the patch again: {RERUN}",
	"ticks": (
		"In the Desk, open each Project Shelf group (Project Shelf 1, Project Shelf 2) and the Project "
		"Shelf warehouse itself, tick Project Shelf, and save."
	),
}

STEPS = (
	("field", "The Warehouse field"),
	("ticks", "The first Project Shelf ticks"),
)


def _say(text):
	try:
		print(text)
	except Exception:
		pass


def _has_field():
	try:
		return bool(frappe.db.has_column("Warehouse", FIELD))
	except Exception:
		return False


def ensure_field():
	"""Create the Warehouse field. ``(status, detail)``; raises when the column is not there
	afterwards, which :func:`_step` turns into ``failed``."""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	had = _has_field()
	create_custom_fields(
		{
			"Warehouse": [
				{
					"fieldname": FIELD,
					"fieldtype": "Check",
					"label": "Project Shelf",
					"insert_after": "parent_warehouse",
					"default": "0",
					"no_copy": 1,
					"in_standard_filter": 1,
					"description": (
						"Parts bought for a job wait here. Ticked on a group, every location under it is "
						"part of the Project Shelf too, a bay added later included. Shelf stock is not "
						"counted as the shop's, nothing is kept there as an item's bin, and a count there "
						"names the jobs its change belongs to."
					),
				}
			]
		},
		update=True,
	)
	if not _has_field():
		raise RuntimeError(f"Warehouse.{FIELD} is not there after create_custom_fields")
	return (ALREADY if had else DONE), f"Warehouse.{FIELD}"


def _setting():
	"""The warehouse the setting names, or ``None``. Read from ``tabSingles`` so a Single that was never
	saved answers nothing rather than its declared default."""
	if not frappe.db.exists("DocType", SETTINGS):
		return None
	rows = frappe.db.sql(
		"select value from tabSingles where doctype = %s and field = %s", (SETTINGS, SETTING)
	)
	value = (rows[0][0] if rows else "") or ""
	return value.strip() or None


def _protected():
	"""The places a Project Shelf tick must never cover (``project_shelf_rules.flag_problem``)."""
	out = set()
	if frappe.db.exists("DocType", SETTINGS):
		for field in ("boneyard_warehouse", "overhead_receiving_warehouse", "job_sites_warehouse"):
			rows = frappe.db.sql(
				"select value from tabSingles where doctype = %s and field = %s", (SETTINGS, field)
			)
			if rows and rows[0][0]:
				out.add(rows[0][0].strip())
	try:
		if frappe.db.has_column("Warehouse", "custom_job_site_project"):
			out.update(
				frappe.get_all("Warehouse", filters=[["custom_job_site_project", "is", "set"]], pluck="name")
			)
	except Exception:
		pass
	out.discard("")
	return out


def plan():
	"""``(names, refused)``: the warehouses the first ticks go on, and ``[(name, why)]`` for a group that
	matched the name and was refused. Reads only."""
	setting = _setting()
	company = frappe.db.get_value("Warehouse", setting, "company") if setting else None
	tree = frappe.get_all(
		"Warehouse", fields=["name", "warehouse_name", "parent_warehouse", "is_group", "disabled", "company"]
	)
	parent_map = {row.name: row.parent_warehouse for row in tree}
	protected = _protected()
	names, refused = [], []
	if setting and setting in parent_map:
		names.append(setting)
	prefix = rules.SHELF_NAME.lower()
	for row in sorted(tree, key=lambda r: r.name):
		if not row.is_group or row.disabled:
			continue
		if company and row.company != company:
			continue
		if not (row.warehouse_name or "").strip().lower().startswith(prefix):
			continue
		why = rules.flag_problem(row.name, parent_map, protected, is_root=not row.parent_warehouse)
		if why:
			refused.append((row.name, why))
			continue
		names.append(row.name)
	return names, refused


def first_ticks():
	"""Tick the shelf's warehouses while nothing carries the tick. ``(status, detail)``."""
	if not _has_field():
		return SKIPPED, f"Warehouse.{FIELD} is not there, so there is nothing to tick"
	ticked = frappe.get_all("Warehouse", filters={FIELD: 1}, pluck="name")
	if ticked:
		return ALREADY, f"already ticked: {', '.join(sorted(ticked))}; not changed"
	names, refused = plan()
	for name in names:
		frappe.db.set_value("Warehouse", name, FIELD, 1, update_modified=False)
	note = "".join(f" Not ticked: {name} ({why})" for name, why in refused)
	if not names:
		return SKIPPED, "no warehouse is named by the setting and no group is called Project Shelf." + note
	return DONE, f"ticked {', '.join(names)}.{note}"


def shelf_rules():
	"""Read only: ``(setting, rows)``, every enabled Putaway Rule at a location of the shelf as the ticks
	now make it up. Nothing is changed: a rule at a shelf location stays until someone says to disable it.
	The Bin Manager already refuses those locations as bins, and ignores the rules left at the old shelf
	from when it was Stores; ERPNext's own *Apply Putaway Rule* on a receipt does not, so they are listed."""
	if not _has_field():
		return None, []
	setting = _setting()
	tree = frappe.get_all("Warehouse", fields=["name", "parent_warehouse", "is_group"])
	ticked = frappe.get_all("Warehouse", filters={FIELD: 1}, pluck="name")
	shelves = rules.shelf_locations(
		setting,
		ticked,
		{row.name: row.parent_warehouse for row in tree},
		[row.name for row in tree if row.is_group],
	)
	if not shelves:
		return setting, []
	rows = frappe.get_all(
		"Putaway Rule",
		filters={"warehouse": ["in", sorted(shelves)], "disable": 0},
		fields=["name", "item_code", "warehouse"],
	)
	return setting, sorted(rows, key=lambda row: (row.warehouse or "", row.item_code or "", row.name or ""))


def rules_note(setting, rows):
	"""The read-only note on the Putaway Rules at shelf locations, for the migrate output. Each rule at a
	bay is named; the ones at the receiving shelf (``setting``) are counted, left over from Stores."""
	if not rows:
		return "Putaway Rules at Project Shelf locations: none enabled."
	lines = [
		"Putaway Rules still enabled at Project Shelf locations (read only, nothing changed; disabling them "
		"waits for a yes):"
	]
	at_setting = [row for row in rows if row.warehouse == setting]
	by_place = {}
	for row in rows:
		if row.warehouse != setting:
			by_place.setdefault(row.warehouse, []).append(row)
	for place in sorted(by_place):
		named = ", ".join(f"{row.name} ({row.item_code})" for row in by_place[place])
		lines.append(f"   {place}: {named}")
	if at_setting:
		lines.append(
			f"   {setting}: {len(at_setting)} left over from when it was Stores (the Bin Manager already "
			"ignores them)"
		)
	return "\n".join(lines)


def _step(label, fn, *args):
	"""Run one step in its own savepoint. Its answer, or ``(FAILED, …)``: never an exception."""
	try:
		frappe.db.savepoint(SAVEPOINT)
		return fn(*args)
	except Exception as error:
		try:
			frappe.db.rollback(save_point=SAVEPOINT)
		except Exception:
			pass
		title = f"Project Shelf locations patch: {label} failed"
		try:
			frappe.log_error(title=title, message=frappe.get_traceback())
		except Exception:
			pass
		return FAILED, f'{type(error).__name__}: {error} (traceback in the Error Log row "{title}")'


def report(outcomes):
	"""The steps as text, one line each, with what to do for each one not finished."""
	lines = []
	for number, (key, label) in enumerate(STEPS, start=1):
		status, detail = outcomes.get(key, (SKIPPED, "not reached"))
		lines.append(f"{number}. {label}: {status}. {detail}")
		if status in (SKIPPED, FAILED):
			lines.append(f"   By hand: {RECOVERY[key]}")
	return "\n".join(lines)


def install_field():
	"""``hooks.after_install``: the field alone, and never an exception. A fresh site has no shelf to
	tick."""
	_step("creating the Warehouse field", ensure_field)


def execute():
	outcomes = {}
	outcomes["field"] = _step("creating the Warehouse field", ensure_field)
	outcomes["ticks"] = _step("ticking the Project Shelf warehouses", first_ticks)
	text = report(outcomes)
	_say("add_project_shelf_locations:\n" + text)
	try:
		_say(rules_note(*shelf_rules()))
	except Exception:
		# Read only, and only a note: a failure here must never be the reason the deploy stops.
		_say("Putaway Rules at Project Shelf locations: could not be read.")
	# A site with no shelf at all (a fresh or test bench) skips the ticks by design: nothing to alert.
	unfinished = [
		key
		for key, (status, detail) in outcomes.items()
		if status == FAILED or (status == SKIPPED and key == "field")
	]
	if unfinished:
		try:
			frappe.log_error(
				title=REPORT_TITLE,
				message=(
					"The patch is recorded as run, and it did not finish every step. Nothing below "
					f"is retried by itself.\n\n{text}\n\nEvery step can be finished by running the "
					f"patch again; it is safe twice:\n{RERUN}"
				),
			)
		except Exception:
			pass
