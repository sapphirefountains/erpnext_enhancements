# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Bench-free tests: Apply to all fountains (v1.917.0).

The operations manager, 2026-12-14: on a site visit each water feature has its own checklist,
and a technician filled in every line for every fountain. Now they fill in one and copy its
work done to the others. What must hold, because each failure invents something nobody checked
or loses something somebody entered:

* only work done is copied: a task marked done, an inspection answer that passed, and only an
  answer the other fountain's line offers; never N/A, Fail, Other, Yes or No;
* never a reading, a quantity, a note, a detail, a photo, a follow-up or a signature;
* nothing entered on the other fountain is overwritten, and it is counted as left as it was;
* the same line is matched by table, section, wording and position, and a line only one form
  has is left alone; untagged (Whole site) rows belong to no fountain;
* the required lines still blank after the copy are named (readings above all);
* the endpoints refuse a submitted visit, a reader who may not write, a one-feature visit, an
  out-of-date version and a target that is not another feature; they save through
  ``doc.save()`` like the autosave, and leave one ``Info`` note naming source, targets and every
  line filled; nothing is saved and no note left when there is nothing to fill;
* the Visit Review history shows that note as a ``copied`` event, and ``apply_to_all_note``
  refuses adding one any other way, editing one (its owner included) and deleting one;
* both dialogs, run in node: a late preview never sends the wrong source, Apply runs once and
  never during a preview; the wizard waits for unsent answers and photos, saying why once.

Runs the real ``sapphire_maintenance/apply_to_all.py``, the real endpoints in
``api/maintenance_visit.py`` against a small ``frappe`` stub installed in ``setUpModule``, and
the real ``review_history.timeline``. The wizard's dialog helpers run in node when it is there.

Run: python -m unittest erpnext_enhancements.tests.test_visit_apply_to_all
"""

import datetime
import importlib
import json
import re
import shutil
import subprocess
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

APP = REPO_ROOT / "erpnext_enhancements"
WIZARD = APP / "sapphire_maintenance" / "page" / "visit_wizard" / "visit_wizard.js"
FORM = (
	APP
	/ "sapphire_maintenance"
	/ "doctype"
	/ "sapphire_maintenance_record"
	/ "sapphire_maintenance_record.js"
)
RECORD_MODULE = "erpnext_enhancements.sapphire_maintenance.doctype.sapphire_maintenance_record.sapphire_maintenance_record"
STUBBED = ("frappe", "frappe.utils", RECORD_MODULE)

rules = None
note = None
visit = None
history = None
frappe = None
_saved_modules = {}
_modules_before = set()

NORTH, SOUTH, EAST = "SN-NORTH", "SN-SOUTH", "SN-EAST"
SKIM = ("SEC-CLEAN", "Weekly cleaning", "Skim the surface")
FILTER = ("SEC-CLEAN", "Weekly cleaning", "Clean the filter")
PUMP = ("SEC-INSP", "Inspection", "Pump operating normally")
LEAK = ("SEC-INSP", "Inspection", "Basin free of leaks")


class _Row(dict):
	"""A child row: attributes and ``get``, like frappe's."""

	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as error:
			raise AttributeError(key) from error

	def __setattr__(self, key, value):
		self[key] = value


class _Throw(Exception):
	pass


class _PermissionError(Exception):
	pass


def _throw(message, exc=None, title=None):
	raise (exc or _Throw)(message)


def task(serial, line, **values):
	section, title, words = line
	row = {
		"name": f"{serial}-{words}",
		"serial_no": serial,
		"section": section,
		"section_title": title,
		"task": words,
		"is_done": 0,
		"not_applicable": 0,
		"notes": "",
		"photo": "",
		"is_mandatory": 0,
	}
	row.update(values)
	return _Row(row)


def result(serial, line, **values):
	section, title, words = line
	row = {
		"name": f"{serial}-{words}",
		"serial_no": serial,
		"section": section,
		"section_title": title,
		"question": words,
		"selection": "",
		"answer": "",
		"other_details": "",
		"photo": "",
		"options": "",
		"is_mandatory": 0,
	}
	row.update(values)
	return _Row(row)


def reading(serial, words, **values):
	row = {
		"name": f"{serial}-{words}",
		"serial_no": serial,
		"section": "SEC-CHEM",
		"section_title": "Water chemistry",
		"reading": words,
		"reading_value": 0,
		"out_of_range": 0,
		"is_mandatory": 1,
	}
	row.update(values)
	return _Row(row)


class _Visit:
	"""Just enough of a Sapphire Maintenance Record for the rules and the endpoints."""

	def __init__(self, **tables):
		self.name = "SRV-00179-2026-V001"
		self.doctype = "Sapphire Maintenance Record"
		self.docstatus = 0
		self.serial_no = None
		self.modified = "2026-12-14 09:00:00"
		self.workflow_state = "Draft"
		self.completion_percent = 0
		self.has_out_of_range_readings = 0
		self.visit_date = None
		self.cleaning_tasks = tables.get("cleaning_tasks", [])
		self.maintenance_results = tables.get("maintenance_results", [])
		self.chemistry_readings = tables.get("chemistry_readings", [])
		self.consumables = tables.get("consumables", [])
		self.follow_ups = tables.get("follow_ups", [])
		self.saves = 0
		self.comments = []
		self.may_write = True
		self.checked = []

	def get(self, key, default=None):
		return getattr(self, key, default)

	def check_permission(self, ptype):
		self.checked.append(ptype)
		if ptype == "write" and not self.may_write:
			raise _PermissionError("No permission to write")

	def save(self):
		self.saves += 1
		self.modified = "2026-12-14 09:05:00"


class _Comment:
	"""The Comment ``apply_to_all_note.add_note`` builds; inserting it lands on the visit's list."""

	def __init__(self, values):
		self.values = dict(values)
		self.flags = types.SimpleNamespace()
		self.ignored_permissions = None

	def get(self, key, default=None):
		return self.values.get(key, default)

	def insert(self, ignore_permissions=None):
		self.ignored_permissions = ignore_permissions
		frappe.inserted.append(self)
		target = frappe.visits.get(self.values.get("reference_name"))
		if target is not None:
			target.comments.append((self.values["comment_type"], self.values["content"]))
		return self


class _StoredComment(_Comment):
	"""A Comment as the guard sees it: the row being saved, and the copy v16 loaded before."""

	def __init__(self, values, stored=None):
		super().__init__(values)
		self._stored = stored

	def get_doc_before_save(self):
		return self._stored


def site_visit():
	"""Three fountains: North filled in, South untouched, East partly answered by hand."""
	return _Visit(
		cleaning_tasks=[
			task(NORTH, SKIM, is_done=1),
			task(NORTH, FILTER, not_applicable=1),
			task(SOUTH, SKIM),
			task(SOUTH, FILTER),
			task(EAST, SKIM, notes="Skimmer basket cracked, not done"),
			task(EAST, FILTER),
		],
		maintenance_results=[
			result(NORTH, PUMP, selection="Pass"),
			result(NORTH, LEAK, selection="Fail", answer="Weeping at the union"),
			result(SOUTH, PUMP),
			result(SOUTH, LEAK),
			result(EAST, PUMP, photo="/private/files/pump.jpg"),
			result(EAST, LEAK),
		],
		chemistry_readings=[
			reading(NORTH, "pH", reading_value=7.4),
			reading(SOUTH, "pH"),
			reading(EAST, "pH"),
		],
		consumables=[_Row(name="C1", serial_no=NORTH, item="CHLOR", qty=2)],
	)


def setUpModule():
	global rules, visit, history, frappe
	_modules_before.update(sys.modules)
	for name in STUBBED:
		_saved_modules[name] = sys.modules.pop(name, None)

	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")
	utils.escape_html = lambda text: str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
	utils.cint = lambda value: int(float(value or 0))
	utils.getdate = lambda value=None: value
	utils.get_datetime = lambda value=None: (
		datetime.datetime.fromisoformat(str(value))
		if value and not isinstance(value, datetime.datetime)
		else value
	)
	frappe.utils = utils
	frappe._ = lambda text, *a, **k: text
	frappe.whitelist = lambda *a, **k: a[0] if a and callable(a[0]) else (lambda fn: fn)
	frappe.throw = _throw
	frappe.PermissionError = _PermissionError
	frappe.parse_json = lambda value: json.loads(value) if isinstance(value, str) else value
	frappe.session = types.SimpleNamespace(user="tech@example.com")
	frappe.visits = {}
	frappe.inserted = []
	frappe.flags = types.SimpleNamespace(in_patch=False, in_migrate=False, in_install=False)
	frappe.get_doc = lambda doctype, name=None: (
		_Comment(doctype) if isinstance(doctype, dict) else frappe.visits[name]
	)
	frappe.get_all = lambda doctype, **kwargs: [
		_Row(name=NORTH, item_name="North Fountain"),
		_Row(name=SOUTH, item_name="South Fountain"),
		_Row(name=EAST, item_name="East Fountain"),
	]
	frappe.db = types.SimpleNamespace(get_value=lambda *a, **k: None)

	record_module = types.ModuleType(RECORD_MODULE)
	record_module.build_dashboard_context = lambda *a, **k: {}
	record_module.build_visit_payload = lambda *a, **k: {}

	sys.modules.update({"frappe": frappe, "frappe.utils": utils, RECORD_MODULE: record_module})
	rules = importlib.import_module("erpnext_enhancements.sapphire_maintenance.apply_to_all")
	visit = importlib.import_module("erpnext_enhancements.api.maintenance_visit")
	visit.current_visit_name = lambda name: name
	history = importlib.import_module("erpnext_enhancements.sapphire_maintenance.review_history")
	global note
	note = importlib.import_module("erpnext_enhancements.sapphire_maintenance.apply_to_all_note")


def tearDownModule():
	for name in set(sys.modules) - _modules_before:
		if name == "frappe" or name.startswith(("frappe.", "erpnext_enhancements")):
			sys.modules.pop(name, None)
	for name, module in _saved_modules.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module


def _by_serial(plan):
	return {target["serial"]: target for target in plan["targets"]}


# ---------------------------------------------------------------------- the rules


class TestWhatIsCopied(unittest.TestCase):
	def test_features_are_the_tagged_rows_in_tab_order(self):
		doc = site_visit()
		self.assertEqual(rules.features(doc), [NORTH, SOUTH, EAST])

	def test_a_visit_for_one_feature_has_nothing_to_copy_between(self):
		doc = site_visit()
		doc.serial_no = NORTH
		self.assertEqual(rules.features(doc), [])
		self.assertEqual(rules.features(_Visit(cleaning_tasks=[task(NORTH, SKIM)])), [])

	def test_whole_site_rows_belong_to_no_feature(self):
		doc = site_visit()
		doc.cleaning_tasks.append(task("", ("SEC-SITE", "Site", "Lock the pump room"), is_done=1))
		self.assertEqual(rules.features(doc), [NORTH, SOUTH, EAST])
		with self.assertRaises(ValueError):
			rules.plan(doc, "")

	def test_only_a_done_task_and_a_passing_answer_are_copied(self):
		plan = _by_serial(rules.plan(site_visit(), NORTH))
		filled = {(table, row["name"]): changes for table, row, changes in plan[SOUTH]["fill"]}
		self.assertEqual(
			filled,
			{
				("cleaning_tasks", f"{SOUTH}-Skim the surface"): {"is_done": 1, "not_applicable": 0},
				("maintenance_results", f"{SOUTH}-Pump operating normally"): {"selection": "Pass"},
			},
		)

	def test_na_fail_other_yes_and_no_are_never_copied(self):
		for answer in ("Fail", "Replace", "Other", "Yes", "No", "N/A", "Drained down", "See notes"):
			with self.subTest(answer=answer):
				doc = _Visit(
					maintenance_results=[
						result(NORTH, PUMP, selection=answer),
						result(SOUTH, PUMP),
					]
				)
				plan = rules.plan(doc, NORTH)
				self.assertEqual(plan["targets"][0]["fill"], [])
				self.assertEqual(plan["copyable"], 0)
				self.assertEqual(plan["not_copied"], ["Pump operating normally"])
		doc = _Visit(cleaning_tasks=[task(NORTH, SKIM, not_applicable=1), task(SOUTH, SKIM)])
		self.assertEqual(rules.plan(doc, NORTH)["targets"][0]["fill"], [])

	def test_every_pass_answer_in_use_is_copied_without_case(self):
		for answer in ("Pass", "good", "OK", "Nothing outstanding", " Pass "):
			with self.subTest(answer=answer):
				options = "Pass\nGood\nOK\nNothing outstanding"
				doc = _Visit(
					maintenance_results=[
						result(NORTH, PUMP, selection=answer, options=options),
						result(SOUTH, PUMP, options=options),
					]
				)
				(fill,) = rules.plan(doc, NORTH)["targets"][0]["fill"]
				self.assertEqual(fill[2]["selection"].casefold(), answer.strip().casefold())

	def test_an_answer_goes_only_onto_a_line_that_offers_it_in_its_own_spelling(self):
		doc = _Visit(
			maintenance_results=[
				result(NORTH, PUMP, selection="Good", options="Good\nPoor"),
				result(SOUTH, PUMP, options="GOOD\nPoor"),
				result(EAST, PUMP, options="Pass\nFail"),
			]
		)
		plan = _by_serial(rules.plan(doc, NORTH))
		self.assertEqual(plan[SOUTH]["fill"][0][2], {"selection": "GOOD"})
		self.assertEqual(plan[EAST]["fill"], [])
		self.assertEqual(plan[SOUTH]["unmatched"], [])
		# A line with no options of its own offers the standard four.
		self.assertEqual(rules.choices(result(SOUTH, PUMP)), ["Pass", "Fail", "Replace", "Other"])

	def test_a_blank_line_that_cannot_take_the_answer_is_counted_and_named(self):
		# The review of PR #1616: the source says "Good", the other line offers only the standard
		# four. It stays blank, and the dialog, the result and the note all say so, rather than
		# "0 to fill, 0 already answered" beside a note saying the work was copied there.
		doc = _Visit(
			maintenance_results=[
				result(NORTH, PUMP, selection="Good", options="Good\nPoor"),
				result(SOUTH, PUMP),
				result(EAST, PUMP, selection="Pass"),
			]
		)
		plan = rules.plan(doc, NORTH)
		south = _by_serial(plan)[SOUTH]
		self.assertEqual(south["fill"], [])
		self.assertEqual(
			[row["name"] for _table, row, _changes in south["unmatched"]], [f"{SOUTH}-{PUMP[2]}"]
		)
		# A line already answered is "left as it was", not unmatched.
		self.assertEqual(_by_serial(plan)[EAST]["unmatched"], [])
		self.assertEqual(len(_by_serial(plan)[EAST]["kept"]), 1)
		summary = rules.describe(plan, {})
		target = {target["serial"]: target for target in summary["targets"]}[SOUTH]
		self.assertEqual((target["fill"], target["kept"]), (0, 0))
		self.assertEqual(target["unmatched"], ["Pump operating normally (no Good)"])
		self.assertEqual(summary["unmatched"], 1)
		text = rules.trail(plan, {SOUTH: "South"})
		self.assertIn("South: 0 filled, 0 left as they were, 1 not filled (no matching answer)", text)
		self.assertIn(
			"Not filled on South, its line has no such answer: Pump operating normally (no Good).", text
		)

	def test_readings_quantities_notes_photos_and_details_never_move(self):
		doc = site_visit()
		doc.cleaning_tasks[0]["notes"] = "Heavy leaf litter"
		doc.cleaning_tasks[0]["photo"] = "/files/skim.jpg"
		doc.maintenance_results[0]["answer"] = "Hums a little"
		plan = rules.plan(doc, NORTH)
		for target in plan["targets"]:
			for table, _row, changes in target["fill"]:
				self.assertLessEqual(set(changes), {"is_done", "not_applicable", "selection"}, table)
				self.assertIn(table, ("cleaning_tasks", "maintenance_results"))


class TestNeverOverwritten(unittest.TestCase):
	def test_anything_entered_is_left_and_counted(self):
		plan = _by_serial(rules.plan(site_visit(), NORTH))
		east = plan[EAST]
		# Skim has a note (the reason it was not done) and Pump a photo: both left as they were.
		self.assertEqual(east["fill"], [])
		self.assertEqual(
			sorted(row["name"] for _table, row in east["kept"]),
			[f"{EAST}-Pump operating normally", f"{EAST}-Skim the surface"],
		)
		self.assertEqual(len(plan[SOUTH]["fill"]), 2)
		self.assertEqual(plan[SOUTH]["kept"], [])

	def test_what_counts_as_entered(self):
		self.assertFalse(rules.entered("cleaning_tasks", task(SOUTH, SKIM)))
		for values in ({"is_done": 1}, {"not_applicable": 1}, {"notes": "why"}, {"photo": "/files/a.jpg"}):
			with self.subTest(values=values):
				self.assertTrue(rules.entered("cleaning_tasks", task(SOUTH, SKIM, **values)))
		self.assertFalse(rules.entered("maintenance_results", result(SOUTH, PUMP)))
		for values in (
			{"selection": "Fail"},
			{"answer": "a note"},
			{"other_details": "x"},
			{"photo": "/f.jpg"},
		):
			with self.subTest(values=values):
				self.assertTrue(rules.entered("maintenance_results", result(SOUTH, PUMP, **values)))
		# Spaces are not an answer.
		self.assertFalse(rules.entered("maintenance_results", result(SOUTH, PUMP, answer="   ")))


class TestTheSameLine(unittest.TestCase):
	def test_section_wording_and_position(self):
		doc = _Visit(
			cleaning_tasks=[
				task(NORTH, SKIM, name="n1", is_done=1),
				task(NORTH, SKIM, name="n2"),
				task(NORTH, ("SEC-OTHER", "Other cleaning", "Skim the surface"), name="n3", is_done=1),
				task(SOUTH, SKIM, name="s1"),
				task(SOUTH, SKIM, name="s2"),
				task(SOUTH, ("SEC-ELSE", "Else", "Skim the surface"), name="s3"),
				task(SOUTH, FILTER, name="s4"),
			]
		)
		(south,) = rules.plan(doc, NORTH)["targets"]
		# The first Skim of the same section only: the second was not done on North, and the
		# same words in another section are another line.
		self.assertEqual([row["name"] for _t, row, _c in south["fill"]], ["s1"])

	def test_targets_are_chosen_and_never_the_source(self):
		plan = rules.plan(site_visit(), NORTH, [EAST, NORTH, "SN-ELSEWHERE"])
		self.assertEqual([target["serial"] for target in plan["targets"]], [EAST])
		with self.assertRaises(ValueError):
			rules.plan(site_visit(), "SN-ELSEWHERE")


class TestStillRequired(unittest.TestCase):
	def test_the_words_say_approval_not_review(self):
		# _validate_mandatory_rows runs in before_submit: a blank required line stops approval, and
		# the visit can still be sent for review with it.
		source = (APP / "sapphire_maintenance" / "apply_to_all.py").read_text(encoding="utf-8")
		self.assertNotIn("going for review", source)
		self.assertIn("cannot be approved", source)
		record = (
			APP
			/ "sapphire_maintenance"
			/ "doctype"
			/ "sapphire_maintenance_record"
			/ "sapphire_maintenance_record.py"
		).read_text(encoding="utf-8")
		before_submit = record.split("\tdef before_submit(self):", 1)[1].split("\n\tdef ", 1)[0]
		self.assertIn("self._validate_mandatory_rows()", before_submit)

	def test_a_required_reading_is_named_and_a_filled_line_is_not(self):
		doc = site_visit()
		doc.cleaning_tasks[2]["is_mandatory"] = 1  # South's Skim: filled by the copy
		doc.cleaning_tasks[3]["is_mandatory"] = 1  # South's Filter: N/A on North, not copied
		doc.maintenance_results[3]["is_mandatory"] = 1  # South's Leak: Fail on North
		plan = _by_serial(rules.plan(doc, NORTH))
		self.assertEqual(plan[SOUTH]["still_needed"], ["pH", "Clean the filter", "Basin free of leaks"])
		self.assertEqual(plan[EAST]["still_needed"], ["pH"])

	def test_a_reading_with_a_value_is_not_needed(self):
		doc = site_visit()
		doc.chemistry_readings[1]["reading_value"] = 7.2
		self.assertEqual(_by_serial(rules.plan(doc, NORTH))[SOUTH]["still_needed"], [])


class TestWords(unittest.TestCase):
	def test_labels_are_unique_where_two_features_share_a_name(self):
		labels = rules.feature_labels(
			[NORTH, SOUTH, EAST], {NORTH: "Tiered Fountain", SOUTH: "Tiered Fountain"}
		)
		self.assertEqual(
			labels,
			{NORTH: f"Tiered Fountain ({NORTH})", SOUTH: f"Tiered Fountain ({SOUTH})", EAST: EAST},
		)

	def test_the_trail_names_source_targets_and_every_line_filled(self):
		labels = {NORTH: "North <Fountain>", SOUTH: "South", EAST: "East"}
		text = rules.trail(rules.plan(site_visit(), NORTH), labels)
		self.assertTrue(text.startswith(rules.TRAIL_PREFIX))
		self.assertIn("<b>North &lt;Fountain&gt;</b>", text)
		self.assertNotIn("<Fountain>", text)
		self.assertIn("South: 2 filled, 0 left as they were", text)
		self.assertIn("East: 0 filled, 2 left as they were", text)
		self.assertIn("Filled on South: Skim the surface: done; Pump operating normally: Pass.", text)
		self.assertIn("Not copied: readings", text)

	def test_the_same_lines_everywhere_are_listed_once(self):
		doc = _Visit(cleaning_tasks=[task(NORTH, SKIM, is_done=1), task(SOUTH, SKIM), task(EAST, SKIM)])
		text = rules.trail(rules.plan(doc, NORTH), {})
		self.assertIn("Filled on each: Skim the surface: done.", text)
		self.assertNotIn("Filled on SN-SOUTH", text)


# ---------------------------------------------------------------------- the endpoints


class _Endpoint(unittest.TestCase):
	def setUp(self):
		self.doc = site_visit()
		frappe.visits = {self.doc.name: self.doc}


class TestPreview(_Endpoint):
	def test_the_dialog_gets_names_counts_and_what_is_still_needed(self):
		summary = visit.preview_apply_to_all(self.doc.name, NORTH)
		self.assertEqual(
			summary["features"],
			[
				{"serial": NORTH, "label": "North Fountain"},
				{"serial": SOUTH, "label": "South Fountain"},
				{"serial": EAST, "label": "East Fountain"},
			],
		)
		self.assertEqual(summary["source_label"], "North Fountain")
		self.assertEqual(
			[(t["label"], t["fill"], t["kept"], t["still_needed"]) for t in summary["targets"]],
			[("South Fountain", 2, 0, ["pH"]), ("East Fountain", 0, 2, ["pH"])],
		)
		self.assertEqual((summary["filled"], summary["kept"]), (2, 2))
		self.assertEqual(summary["not_copied"], ["Clean the filter", "Basin free of leaks"])
		self.assertEqual(self.doc.saves, 0)
		self.assertEqual(self.doc.comments, [])

	def test_an_unknown_source_falls_back_to_the_first_feature(self):
		self.assertEqual(visit.preview_apply_to_all(self.doc.name, "SN-ELSEWHERE")["source"], NORTH)

	def test_it_needs_write_and_a_draft_and_two_features(self):
		self.doc.may_write = False
		with self.assertRaises(_PermissionError):
			visit.preview_apply_to_all(self.doc.name, NORTH)
		self.doc.may_write = True
		self.doc.docstatus = 1
		with self.assertRaises(_Throw):
			visit.preview_apply_to_all(self.doc.name, NORTH)
		self.doc.docstatus = 0
		self.doc.serial_no = NORTH
		with self.assertRaises(_Throw):
			visit.preview_apply_to_all(self.doc.name, NORTH)


class TestApply(_Endpoint):
	def _apply(self, targets=(SOUTH, EAST), modified="2026-12-14 09:00:00", source=NORTH):
		return visit.apply_to_all(self.doc.name, source, json.dumps(list(targets)), modified)

	def test_fills_saves_once_and_leaves_one_info_note(self):
		answer = self._apply()
		south_skim = self.doc.cleaning_tasks[2]
		south_pump = self.doc.maintenance_results[2]
		self.assertEqual((south_skim.is_done, south_skim.not_applicable), (1, 0))
		self.assertEqual(south_pump.selection, "Pass")
		# Nothing else moved: East kept its note and photo, readings stay blank.
		self.assertEqual(self.doc.cleaning_tasks[4].is_done, 0)
		self.assertEqual(self.doc.maintenance_results[4].selection, "")
		self.assertEqual([row.reading_value for row in self.doc.chemistry_readings], [7.4, 0, 0])
		self.assertEqual(self.doc.saves, 1)
		((kind, text),) = self.doc.comments
		self.assertEqual(kind, "Info")
		self.assertTrue(text.startswith(rules.TRAIL_PREFIX))
		# Written through apply_to_all_note.add_note, flagged so its guard lets this one through.
		inserted = frappe.inserted[-1]
		self.assertTrue(inserted.flags.apply_to_all_note)
		self.assertTrue(inserted.ignored_permissions)
		self.assertEqual(inserted.get("reference_doctype"), "Sapphire Maintenance Record")
		self.assertEqual(inserted.get("reference_name"), self.doc.name)
		self.assertEqual(inserted.get("comment_email"), "tech@example.com")
		self.assertIn("<b>South Fountain</b>, <b>East Fountain</b>", text)
		self.assertEqual(
			answer["rows"],
			[
				{
					"table": "cleaning_tasks",
					"name": f"{SOUTH}-Skim the surface",
					"is_done": 1,
					"not_applicable": 0,
				},
				{
					"table": "maintenance_results",
					"name": f"{SOUTH}-Pump operating normally",
					"selection": "Pass",
				},
			],
		)
		self.assertEqual((answer["filled"], answer["kept"]), (2, 2))
		self.assertEqual(answer["state"]["modified"], "2026-12-14 09:05:00")

	def test_an_unticked_feature_is_left_alone(self):
		self.doc.maintenance_results[4]["photo"] = ""  # East's Pump would now be filled
		self._apply(targets=[SOUTH])
		self.assertEqual(self.doc.maintenance_results[4].selection, "")

	def test_nothing_to_fill_saves_nothing_and_leaves_no_note(self):
		answer = self._apply(targets=[EAST])
		self.assertEqual(self.doc.saves, 0)
		self.assertEqual(self.doc.comments, [])
		self.assertEqual((answer["filled"], answer["kept"], answer["rows"]), (0, 2, []))

	def test_refusals_change_nothing(self):
		cases = [
			({"modified": "2026-12-14 08:00:00"}, "changed elsewhere"),
			({"targets": []}, "Tick at least one"),
			({"targets": [NORTH]}, "not another water feature"),
			({"targets": ["SN-ELSEWHERE"]}, "not another water feature"),
			({"source": "SN-ELSEWHERE"}, "Pick the water feature"),
		]
		for kwargs, message in cases:
			with self.subTest(kwargs=kwargs), self.assertRaises(_Throw) as caught:
				self._apply(**kwargs)
			self.assertIn(message, str(caught.exception))
		self.doc.may_write = False
		with self.assertRaises(_PermissionError):
			self._apply()
		self.assertEqual(self.doc.saves, 0)
		self.assertEqual(self.doc.cleaning_tasks[2].is_done, 0)

	def test_both_endpoints_declare_their_methods(self):
		source = (APP / "api" / "maintenance_visit.py").read_text(encoding="utf-8")
		self.assertIn('@frappe.whitelist(methods=["GET", "POST"])\ndef preview_apply_to_all(', source)
		self.assertIn('@frappe.whitelist(methods=["POST"])\ndef apply_to_all(', source)

	def test_it_saves_the_ordinary_way(self):
		source = (APP / "api" / "maintenance_visit.py").read_text(encoding="utf-8")
		body = source.split("def apply_to_all(", 1)[1].split("\n@frappe.whitelist", 1)[0]
		self.assertIn("doc.save()", body)
		self.assertIn("_check_not_stale(doc, modified)", body)
		for bypass in ("ignore_permissions", "db_set", "db_update", "ignore_validate", "set_value("):
			self.assertNotIn(bypass, body)


# ---------------------------------------------------------------------- the note stays as written


def _note_row(content=None, comment_type="Info", doctype="Sapphire Maintenance Record"):
	return {
		"comment_type": comment_type,
		"reference_doctype": doctype,
		"reference_name": "SRV-00179-2026-V001",
		"content": f"{rules.TRAIL_PREFIX} the work done on North was copied to South."
		if content is None
		else content,
	}


class TestTheNote(unittest.TestCase):
	"""The review of PR #1616: frappe lets a comment's owner rewrite it (update_comment checks the
	owner, not the type; v16.63.2), and the owner of this note is whoever pressed Apply."""

	def tearDown(self):
		frappe.flags.in_patch = False

	def _refused(self, comment, method="before_validate"):
		with self.assertRaises(_PermissionError):
			note.guard_comment(comment, method)

	def test_the_endpoints_note_goes_through(self):
		comment = _StoredComment(_note_row())
		comment.flags.apply_to_all_note = True
		note.guard_comment(comment, "before_validate")

	def test_a_lookalike_added_any_other_way_is_refused(self):
		self._refused(_StoredComment(_note_row()))
		# Tags and spaces do not hide it: the guard reads the text as the Review history does.
		self._refused(_StoredComment(_note_row(f"<p> {rules.TRAIL_PREFIX} all done</p>")))

	def test_an_edit_by_its_owner_is_refused(self):
		stored = _StoredComment(_note_row())
		for change in (
			_note_row(f"{rules.TRAIL_PREFIX} the work done on North was copied to nowhere."),
			_note_row("Nothing was copied."),  # the prefix stripped, to leave the history
			_note_row(comment_type="Comment"),
		):
			with self.subTest(change=change):
				self._refused(_StoredComment(change, stored=stored))

	def test_deleting_one_is_refused(self):
		self._refused(_StoredComment(_note_row()), "on_trash")

	def test_every_other_comment_is_left_alone(self):
		for row in (
			_note_row("Visit looks good"),
			_note_row(comment_type="Comment"),  # a typed lookalike: the history ignores it
			_note_row(doctype="Project"),
		):
			with self.subTest(row=row):
				note.guard_comment(_StoredComment(row), "before_validate")
				note.guard_comment(_StoredComment(row), "on_trash")

	def test_a_patch_may_correct_one(self):
		frappe.flags.in_patch = True
		note.guard_comment(_StoredComment(_note_row("Corrected.")), "before_validate")

	def test_the_guard_and_the_history_read_the_same_notes(self):
		for content in (
			f"{rules.TRAIL_PREFIX} x",
			f"<b>{rules.TRAIL_PREFIX}</b> x",
			f"  {rules.TRAIL_PREFIX}",
			"Applied to all fountains x",
			"",
			None,
		):
			with self.subTest(content=content):
				self.assertEqual(
					rules.is_trail(content), history.plain(content).startswith(history.COPIED_PREFIX)
				)

	def test_it_is_hooked_on_every_comment_save_and_delete(self):
		import ast

		tree = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
		(events,) = [
			ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign)
			and any(getattr(t, "id", None) == "doc_events" for t in node.targets)
		]
		guard = "erpnext_enhancements.sapphire_maintenance.apply_to_all_note.guard_comment"
		self.assertIn(guard, events["Comment"]["before_validate"])
		# The knowledge base's guard is still there beside it.
		self.assertIn(
			"erpnext_enhancements.knowledge_base.references.guard_comment",
			events["Comment"]["before_validate"],
		)
		self.assertEqual(events["Comment"]["on_trash"], guard)

	def test_the_endpoint_writes_it_through_add_note(self):
		source = (APP / "api" / "maintenance_visit.py").read_text(encoding="utf-8")
		body = source.split("def apply_to_all(", 1)[1].split("\n@frappe.whitelist", 1)[0]
		self.assertIn("apply_to_all_note.add_note(doc,", body)
		self.assertNotIn("add_comment(", body)


# ---------------------------------------------------------------------- the reviewer's view


class TestReviewHistory(unittest.TestCase):
	def test_the_note_is_a_copied_event_by_whoever_did_it(self):
		text = rules.trail(rules.plan(site_visit(), NORTH), {NORTH: "North", SOUTH: "South", EAST: "East"})
		events = history.timeline(
			[
				{
					"comment_type": "Info",
					"content": text,
					"owner": "tech@example.com",
					"creation": "2026-12-14 09:05:00",
				}
			],
			names={"tech@example.com": "A Technician"},
		)
		(event,) = events
		self.assertEqual(event["kind"], "copied")
		self.assertEqual(event["by_name"], "A Technician")
		self.assertTrue(event["text"].startswith("the work done on North was copied to South, East."))
		self.assertNotIn("<", event["text"])

	def test_other_info_notes_and_a_typed_lookalike_are_not_copied_events(self):
		events = history.timeline(
			[
				{
					"comment_type": "Info",
					"content": "Something else",
					"owner": "a",
					"creation": "2026-12-14 09:00:00",
				},
				{
					"comment_type": "Comment",
					"content": f"{rules.TRAIL_PREFIX} I copied it all",
					"owner": "b",
					"creation": "2026-12-14 09:01:00",
				},
			]
		)
		self.assertEqual([event["kind"] for event in events], [])

	def test_the_info_notes_are_read(self):
		source = (APP / "sapphire_maintenance" / "review_history.py").read_text(encoding="utf-8")
		self.assertIn('"comment_type": ["in", ["Workflow", "Comment", "Info"]]', source)


# ---------------------------------------------------------------------- the two screens


class TestScreens(unittest.TestCase):
	def test_the_wizard_offers_it_on_the_two_steps_of_work_done(self):
		source = WIZARD.read_text(encoding="utf-8")
		for step in ("render_results", "render_tasks"):
			body = re.search(rf"\n\t{step}\(\) \{{(.*?)\n\t\}}\n", source, re.S).group(1)
			self.assertIn("this.render_apply_to_all();", body, step)
		self.assertIn("erpnext_enhancements.api.maintenance_visit.preview_apply_to_all", source)
		self.assertIn("erpnext_enhancements.api.maintenance_visit.apply_to_all", source)
		# Unsent answers first: the copy is made from the server's version. Silent, so a refusal
		# is said once (vz_apply_all_hold), not by frappe and then again by the page.
		body = source.split("\topen_apply_to_all() {", 1)[1].split("\n\t}\n", 1)[0]
		self.assertIn("this.flush_save({ silent: true })", body)
		self.assertIn("this.has_dirty()", body)
		# A photo still on its way: its line reads as blank on the server (review of PR #1616).
		self.assertIn("this._photo_runs[doc.name]", body)
		self.assertIn("vz_photos_waiting(this._photo_waiting, doc.name)", body)
		self.assertIn("vz_apply_all_hold(", body)
		# Only for someone who may change this visit (get_visit_bootstrap's may_edit).
		card = source.split("\trender_apply_to_all() {", 1)[1].split("\n\t}\n", 1)[0]
		self.assertIn("!this.may_edit", card)
		self.assertIn("this.may_edit = data.may_edit !== false;", source)
		api = (APP / "api" / "maintenance_visit.py").read_text(encoding="utf-8")
		bootstrap = api.split("def get_visit_bootstrap(", 1)[1].split("\ndef ", 1)[0]
		self.assertIn(
			'"may_edit": bool(doc.docstatus == 0 and frappe.has_permission(doc.doctype, ptype="write", doc=doc))',
			bootstrap,
		)

	def test_the_form_offers_it_too(self):
		source = FORM.read_text(encoding="utf-8")
		self.assertIn(
			'frm.add_custom_button(__("Apply to all fountains"), () => ee_apply_to_all(frm), __("Tools"))',
			source,
		)
		# This visit's own write permission, not the doctype's (review of PR #1616).
		self.assertIn(
			'ee_copy_features(frm).length && frappe.perm.has_perm(frm.doctype, 0, "write", frm.doc)', source
		)
		opener = source.split("function ee_apply_to_all(frm) {", 1)[1].split("\n}\n", 1)[0]
		self.assertIn(".catch(", opener)
		self.assertIn("frm.is_dirty()", source)
		self.assertIn("frm.reload_doc()", source)

	def test_the_dialogs_escape_what_frappe_writes_as_html(self):
		for path in (WIZARD, FORM):
			source = path.read_text(encoding="utf-8")
			with self.subTest(path=path.name):
				self.assertIn("label: frappe.utils.escape_html(String(feature.label", source)

	def test_the_wizard_dialog_escapes_and_counts(self):
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		source = WIZARD.read_text(encoding="utf-8")
		pieces = []
		for name in ("vz_apply_all_body", "vz_apply_all_result"):
			match = re.search(rf"\nfunction {name}\(.*?\n\}}\n", source, re.S)
			self.assertIsNotNone(match, f"{name}() is gone from visit_wizard.js")
			pieces.append(match.group(0))
		nasty = '<img src=x onerror="alert(1)">'
		summary = {
			"source": NORTH,
			"source_label": nasty,
			"copyable": 2,
			"not_copied": [nasty],
			"targets": [
				{
					"serial": f'{SOUTH}"><b',
					"label": nasty,
					"fill": 2,
					"kept": 1,
					"still_needed": [nasty, "ORP"],
				},
				{"serial": EAST, "label": "East", "fill": 0, "kept": 0, "still_needed": []},
			],
			"filled": 2,
			"kept": 1,
		}
		script = (
			"const __ = (text, args) => text.replace(/\\{(\\d+)\\}/g, (_m, i) => String(args[i]));\n"
			"const frappe = { utils: { escape_html: (t) => String(t).replace(/&/g, '&amp;').replace(/</g, '&lt;')"
			".replace(/>/g, '&gt;').replace(/\"/g, '&quot;') } };\n"
			+ "".join(pieces)
			+ f"const summary = {json.dumps(summary)};\n"
			"console.log(JSON.stringify([vz_apply_all_body(summary), vz_apply_all_result(summary),"
			" vz_apply_all_body(Object.assign({}, summary, {copyable: 0}))]));\n"
		)
		run = subprocess.run(
			[node, "-e", script], capture_output=True, text=True, encoding="utf-8", check=False, timeout=60
		)
		self.assertEqual(run.returncode, 0, run.stderr)
		body, message, empty = json.loads(run.stdout)
		for html in (body, message, empty):
			self.assertNotIn("<img", html)
		self.assertIn('data-serial="SN-SOUTH&quot;&gt;&lt;b"', body)
		self.assertEqual(body.count('type="checkbox"'), 2)
		self.assertIn("2 to fill, 1 already answered", body)
		self.assertIn("Still required here, by hand: &lt;img", body)
		self.assertNotIn("Nothing on", body)
		self.assertIn("Nothing on &lt;img", empty)
		self.assertIn("2 items filled, 1 left as they were.", message)
		self.assertIn("Still required by hand: &lt;img src=x onerror=&quot;alert(1)&quot;&gt;, ORP", message)


# ---------------------------------------------------------------------- the two dialogs, run


def _js_pieces(path, functions, constants=()):
	source = path.read_text(encoding="utf-8")
	pieces = []
	for name in constants:
		match = re.search(rf"\nconst {name} = .*?;\n", source, re.S)
		assert match, f"{name} is gone from {path.name}"
		pieces.append(match.group(0))
	for name in functions:
		match = re.search(rf"\nfunction {name}\(.*?\n\}}\n", source, re.S)
		assert match, f"{name}() is gone from {path.name}"
		pieces.append(match.group(0))
	return "".join(pieces)


# A frappe just big enough for the two dialogs: every frappe.call waits until the test answers it,
# press() is what Ctrl+Enter does (frappe triggers the button's click even when it is disabled),
# and pick() is the technician choosing another fountain in the Select.
_HARNESS = r"""
const __ = (text, args) => String(text).replace(/\{(\d+)\}/g, (_m, i) => String((args || [])[i]));
const esc = (t) => String(t).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const calls = [];
const said = [];
let checked = [];
const frappe = {
	utils: { escape_html: esc },
	msgprint: (message) => said.push(message),
	call: (opts) => {
		let answer, refuse;
		const promise = new Promise((resolve, reject) => { answer = resolve; refuse = reject; });
		calls.push({ opts, answer, refuse });
		return promise;
	},
	ui: {
		Dialog: class {
			constructor(opts) {
				this.opts = opts;
				this.values = {};
				this.enabled = true;
				this.hidden = false;
				this.fields_dict = {};
				for (const df of opts.fields) {
					const field = { df, handlers: {}, html: "", refresh() {} };
					field.$input = { on: (event, fn) => (field.handlers[event] = fn) };
					field.$wrapper = {
						html: (markup) => (field.html = markup),
						find: () => ({ map: (fn) => ({ get: () => checked.map((serial, i) => fn(i, { "data-serial": serial })) }) }),
					};
					this.fields_dict[df.fieldname] = field;
					if (df.default !== undefined) this.values[df.fieldname] = df.default;
				}
			}
			get_value(name) { return this.values[name]; }
			set_value(name, value) { this.values[name] = value; }
			get_values() { return this.values; }
			set_df_property(name, prop, value) { this.fields_dict[name].df[prop] = value; }
			disable_primary_action() { this.enabled = false; }
			enable_primary_action() { this.enabled = true; }
			set_message() {}
			clear_message() {}
			show() {}
			hide() { this.hidden = true; }
			press() { return this.opts.primary_action(this.get_values()); }
			pick(source) { this.values.source = source; this.fields_dict.source.handlers.change(); }
		},
	},
};
const $ = (element) => ({ attr: (key) => element[key] });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const NAMES = { A: "Fountain A", B: "Fountain B", C: "Fountain C" };
const preview = (source) => ({
	source,
	source_label: NAMES[source],
	copyable: 1,
	not_copied: [],
	features: Object.keys(NAMES).map((serial) => ({ serial, label: NAMES[serial] })),
	targets: Object.keys(NAMES).filter((serial) => serial !== source).map((serial) => ({
		serial, label: NAMES[serial], fill: 1, kept: 0, unmatched: [], still_needed: [],
	})),
});
const applies = () => calls.filter((c) => c.opts.method.endsWith(".apply_to_all"));
const previews = () => calls.filter((c) => c.opts.method.endsWith(".preview_apply_to_all"));

async function run(open, tick_first) {
	const out = {};
	// 1. Pick B, then back to A before B's preview lands; B's answer must not win.
	calls.length = 0;
	let applied = [];
	let dialog = open("SRV-1", preview("A"), () => "v1", (answer) => applied.push(answer));
	tick_first(dialog);
	dialog.pick("B");
	dialog.pick("A");
	out.enabled_back_on_a = dialog.enabled;
	previews()[0].answer({ message: preview("B") });
	await settle();
	dialog.press();
	out.race = JSON.parse(JSON.stringify(applies().map((c) => c.opts.args)));
	// 2. Apply on the wire: a second press and Ctrl+Enter send nothing more.
	dialog.press();
	dialog.press();
	out.presses = applies().length;
	applies()[0].refuse({ status: 417 });
	await settle();
	out.enabled_after_refusal = dialog.enabled;
	dialog.press();
	out.after_refusal = applies().length;
	applies()[1].answer({ message: { filled: 2 } });
	await settle();
	out.hidden = dialog.hidden;
	out.applied = applied;
	// 3. Ctrl+Enter while another source's preview is on its way sends nothing; once it lands,
	// Apply sends that source.
	calls.length = 0;
	dialog = open("SRV-1", preview("A"), () => "v2", () => {});
	tick_first(dialog);
	dialog.pick("C");
	dialog.press();
	out.during_preview = applies().length;
	previews()[0].answer({ message: preview("C") });
	await settle();
	dialog.press();
	out.after_preview = applies().map((c) => [c.opts.args.source, c.opts.args.modified]);
	return out;
}
"""


class TestDialogs(unittest.TestCase):
	"""Both dialogs, run in node against a fake frappe (the review of PR #1616)."""

	def _run(self, path, functions, open_call, tick_first, constants=()):
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		script = (
			_HARNESS
			+ _js_pieces(path, functions, constants)
			+ f"run({open_call}, {tick_first}).then((out) => console.log(JSON.stringify(out)));\n"
		)
		done = subprocess.run(
			[node, "-e", script], capture_output=True, text=True, encoding="utf-8", check=False, timeout=60
		)
		self.assertEqual(done.returncode, 0, done.stderr)
		return json.loads(done.stdout)

	def _check(self, out, targets_of_a):
		# The source on screen is the one sent, with ITS targets, never the late answer's.
		((args),) = out["race"]
		self.assertEqual(args["source"], "A")
		self.assertEqual(json.loads(args["targets"]), targets_of_a)
		self.assertEqual(args["modified"], "v1")
		self.assertTrue(out["enabled_back_on_a"])
		self.assertEqual(out["presses"], 1)
		self.assertTrue(out["enabled_after_refusal"])
		self.assertEqual(out["after_refusal"], 2)
		self.assertTrue(out["hidden"])
		self.assertEqual(out["applied"], [{"filled": 2}])
		self.assertEqual(out["during_preview"], 0)
		self.assertEqual(out["after_preview"], [["C", "v2"]])

	def test_the_wizard_dialog(self):
		out = self._run(
			WIZARD,
			("vz_apply_all_body", "vz_apply_all_dialog"),
			"vz_apply_all_dialog",
			# Every fountain shown is ticked: the plan's checkboxes, read from the source's targets.
			"(dialog) => (checked = ['B', 'C'])",
		)
		self._check(out, ["B", "C"])

	def test_the_form_dialog(self):
		out = self._run(
			FORM,
			("ee_apply_all_targets", "ee_apply_all_notes", "ee_apply_all_dialog"),
			"ee_apply_all_dialog",
			# MultiCheck answers positions in the source's own target list; "0" is its first.
			"(dialog) => (dialog.values.targets = ['0'])",
		)
		# A's first target is B. B's answer landing late would have made it A: the source itself.
		self._check(out, ["B"])

	def test_why_it_waits_is_said_once_and_right(self):
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		stale = {
			"status": 417,
			"responseJSON": {
				"exc_type": "ValidationError",
				"_server_messages": json.dumps(
					[json.dumps({"message": "This visit was changed elsewhere <b>. Reload to continue."})]
				),
			},
		}
		script = (
			_HARNESS
			+ _js_pieces(
				WIZARD,
				("vz_try_later", "vz_server_message", "vz_apply_all_hold", "vz_photos_waiting"),
				("VZ_TRY_LATER", "vz_photo_prefix"),
			)
			+ f"const stale = {json.dumps(stale)};\n"
			+ "const key = vz_photo_prefix('SRV-1', 'cleaning_tasks', 'row-1') + 'p1';\n"
			+ "console.log(JSON.stringify({\n"
			+ " stale: vz_apply_all_hold(stale, false, false),\n"
			+ " offline: vz_apply_all_hold({ status: 0 }, false, false),\n"
			+ " unsent: vz_apply_all_hold(null, true, false),\n"
			+ " photos: vz_apply_all_hold(null, false, true),\n"
			+ " clear: vz_apply_all_hold(null, false, false),\n"
			+ " mine: vz_photos_waiting(new Set([key]), 'SRV-1'),\n"
			+ " other: vz_photos_waiting(new Set([key]), 'SRV-10'),\n"
			+ " none: vz_photos_waiting(new Set(), 'SRV-1'),\n"
			+ "}));\n"
		)
		done = subprocess.run(
			[node, "-e", script], capture_output=True, text=True, encoding="utf-8", check=False, timeout=60
		)
		self.assertEqual(done.returncode, 0, done.stderr)
		out = json.loads(done.stdout)
		# Out of date: the server's own words (reload), escaped, and not "once it says Saved".
		self.assertEqual(out["stale"]["title"], "Not saved")
		self.assertIn(
			"This visit was changed elsewhere &lt;b&gt;. Reload to continue.", out["stale"]["message"]
		)
		self.assertNotIn("once it says Saved", out["stale"]["message"])
		for case in ("offline", "unsent"):
			self.assertEqual(out[case]["title"], "Not sent yet", case)
			self.assertIn("once it says Saved", out[case]["message"])
		self.assertEqual(out["photos"]["title"], "Photos still sending")
		self.assertIsNone(out["clear"])
		self.assertEqual((out["mine"], out["other"], out["none"]), (True, False, False))

	def test_the_unmatched_lines_are_shown(self):
		node = shutil.which("node")
		if not node:
			self.skipTest("node is not installed")
		summary = {
			"source": NORTH,
			"source_label": "North",
			"copyable": 1,
			"targets": [
				{"serial": SOUTH, "label": "South", "fill": 0, "kept": 0, "unmatched": ["Pump (no <Good>)"]}
			],
			"filled": 0,
			"kept": 0,
			"unmatched": 1,
		}
		script = (
			_HARNESS
			+ _js_pieces(WIZARD, ("vz_apply_all_body", "vz_apply_all_result"))
			+ _js_pieces(FORM, ("ee_apply_all_targets", "ee_apply_all_notes"))
			+ f"const summary = {json.dumps(summary)};\n"
			+ "console.log(JSON.stringify([vz_apply_all_body(summary), vz_apply_all_result(summary),"
			+ " ee_apply_all_targets(summary)[0].label, ee_apply_all_notes(summary)]));\n"
		)
		done = subprocess.run(
			[node, "-e", script], capture_output=True, text=True, encoding="utf-8", check=False, timeout=60
		)
		self.assertEqual(done.returncode, 0, done.stderr)
		body, message, option, notes = json.loads(done.stdout)
		self.assertIn("0 to fill, 0 already answered and left as they are, 1 with no matching answer", body)
		self.assertIn("this fountain's line has no such answer: Pump (no &lt;Good&gt;)", body)
		self.assertIn("1 not filled: no matching answer.", message)
		self.assertIn("1 with no matching answer", option)
		self.assertIn("Not filled on South, its line has no such answer: Pump (no &lt;Good&gt;)", notes)
		for markup in (body, message, notes):
			self.assertNotIn("<Good>", markup)


if __name__ == "__main__":
	unittest.main()
