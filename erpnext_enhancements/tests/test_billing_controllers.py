"""Bench-free tests for the Schedule of Values and Pay Application controllers, and their endpoints.

Runs the real controllers (``estimating/doctype/schedule_of_values``, ``.../pay_application``) and the
milestone-2 endpoints in ``api/estimating.py`` against an in-memory ``frappe`` stub installed in
``setUpModule``, so it has its own CI step. What it holds, in made-up numbers:

* a schedule mints a ``line_key`` per row once and keeps it; a duplicated row or a repeated item number
  is refused; totals and the difference from the contract sum are whole cents;
* a locked schedule refuses a changed line, a new base line and a new contract sum, and accepts a
  change-order row; a billed line cannot be deleted, locked or not;
* filling a schedule from an estimate partitions it exactly;
* a pay application chains to the latest one, refuses a second open one, starts the day after the last
  period, prices from the previous application's work completed BY KEY, picks up change orders
  approved by the end of its period, counts a change order as "this month" only when it is new, bills
  a milestone's percent on every line, defaults the amount certified to the payment due, and refuses at
  certify with every reason at once; only the latest application can be canceled;
* change orders with lines (v1.909.0): approving one changes a line up or down, removes one (kept at zero,
  flagged) or adds one, and the contract with it; canceling takes it back off; the floor is refused at the
  schedule too; a schedule a change order changed stays locked; the change order's own controller prices
  itself from its lines and refuses lines changed after the customer approved them; a pay application
  reads each line as of its period's end, refuses billing past a value a later change order lowered,
  and splits the G702 summary into additions and deductions, previous months and this month; a counted
  change order cannot be canceled; submitting one applies it to the locked schedule.

Run: python -m unittest erpnext_enhancements.tests.test_billing_controllers -v
"""

import datetime
import importlib
import importlib.util
import json
import re
import sys
import types
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]


class Thrown(Exception):
	pass


DOCS = {}
LOCKS = []  # (doctype, name) of every get_doc(..., for_update=True), in order
STORE = {"Pay Application": {}, "Change Order": {}}
SQL = {"billed": []}
COUNTER = {"n": 0}
PERMLEVELS = {"write": [0, 1]}


class Row(dict):
	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value

	def set(self, key, value):
		self[key] = value

	def as_dict(self):
		return dict(self)


class Flags(types.SimpleNamespace):
	"""frappe's flags: a missing flag reads None, never raises."""

	def __getattr__(self, key):
		return None

	def get(self, key, default=None):
		return self.__dict__.get(key, default)


class FakeDocument:
	TABLES = ("lines", "retainage_steps", "milestones", "change_log", "sov_changes")

	def __init__(self, *args, **fields):
		self.__dict__["_f"] = {}
		self.__dict__["flags"] = Flags()
		self.__dict__["_before"] = None
		self.__dict__["comments"] = []
		for k, v in fields.items():
			self.set(k, v)

	def __getattr__(self, key):
		if key in FakeDocument.TABLES:
			return self.__dict__["_f"].setdefault(key, [])
		return self.__dict__["_f"].get(key)

	def __setattr__(self, key, value):
		if key == "flags":
			self.__dict__["flags"] = value
			return
		self.set(key, value)

	def get(self, key, default=None):
		value = getattr(self, key)
		return default if value is None else value

	def set(self, key, value):
		if key in FakeDocument.TABLES:
			rows = [v if isinstance(v, Row) else Row(v) for v in (value or [])]
			for i, r in enumerate(rows, start=1):
				r.setdefault("idx", i)
			value = rows
		self.__dict__["_f"][key] = value

	def update(self, values):
		for k, v in values.items():
			self.set(k, v)

	def append(self, table, row):
		rows = getattr(self, table)
		row = Row(row)
		row.setdefault("idx", len(rows) + 1)
		rows.append(row)
		return row

	def as_dict(self):
		out = dict(self.__dict__["_f"])
		for t in FakeDocument.TABLES:
			if t in out:
				out[t] = [dict(r) for r in out[t]]
		return out

	def is_new(self):
		return not self.name

	def get_doc_before_save(self):
		return self.__dict__["_before"]

	def db_set(self, values, value=None):
		if isinstance(values, str):
			values = {values: value}
		self.update(values)

	def add_comment(self, kind, text):
		self.comments.append(text)

	def save(self):
		self.validate()
		self.__dict__["_before"] = FakeDocument(**self.as_dict())
		return self

	def check_permission(self, ptype):
		pass

	def get_permlevel_access(self, permission_type="write"):
		return PERMLEVELS["write"]


def _match(row, filters):
	for key, want in (filters or {}).items():
		have = row.get(key)
		if isinstance(want, list):
			op, val = want
			if op == "<" and not (have is not None and have < val):
				return False
			if op == "!=" and have == val:
				return False
			if op == "in" and have not in val:
				return False
		elif have != want:
			return False
	return True


def setUpModule():
	frappe = types.ModuleType("frappe")
	frappe._ = lambda s: s

	def throw(msg, *a, **k):
		raise Thrown(msg)

	frappe.throw = throw
	frappe.PermissionError = Thrown
	frappe.whitelist = lambda **k: (lambda fn: fn)
	frappe.has_permission = lambda *a, **k: True
	frappe.session = types.SimpleNamespace(user="pm@example.com")
	frappe.defaults = types.SimpleNamespace(get_user_default=lambda key: "Example Co")
	frappe.format_value = lambda v, df=None: f"{float(v or 0):,.2f}"

	def generate_hash(length=10):
		COUNTER["n"] += 1
		return f"k{COUNTER['n']:03d}"

	frappe.generate_hash = generate_hash

	def get_doc(doctype, name=None, for_update=False):
		if for_update:
			LOCKS.append((doctype, name))  # frappe locks the parent row, then its child rows
		return DOCS[(doctype, name)]

	def new_doc(doctype):
		return CLASSES[doctype]() if doctype in CLASSES else FakeDocument()

	def get_all(doctype, filters=None, fields=None, order_by=None, limit=None, pluck=None, **k):
		rows = [Row(r, name=n) for n, r in STORE.get(doctype, {}).items() if _match(dict(r, name=n), filters)]
		if order_by:
			field, _, direction = order_by.partition(" ")
			rows.sort(key=lambda r: r.get(field) or 0, reverse=direction.strip() == "desc")
		if limit:
			rows = rows[:limit]
		return [r[pluck] for r in rows] if pluck else rows

	frappe.get_doc, frappe.new_doc, frappe.get_all = get_doc, new_doc, get_all
	frappe.get_list = get_all

	class DB:
		def get_single_value(self, *a):
			return "Example Co"

		def exists(self, doctype, filters=None):
			if isinstance(filters, dict):
				for n, r in STORE.get(doctype, {}).items():
					if _match(dict(r, name=n), filters):
						return n
				return None
			return (doctype, filters) in DOCS

		def get_value(self, doctype, filters, field=None, as_dict=False, **k):
			if isinstance(filters, str) and doctype == "Schedule of Values" and (doctype, filters) in DOCS:
				doc = DOCS[(doctype, filters)]
				if isinstance(field, (list, tuple)):
					return Row({f: doc.get(f) for f in field})
				return doc.get(field)
			items = STORE.get(doctype, {}).items()
			if isinstance(filters, str):
				items = [(n, r) for n, r in items if n == filters]
				filters = None
			for n, r in items:
				if _match(dict(r, name=n), filters):
					if isinstance(field, (list, tuple)):
						return Row({f: r.get(f) for f in field})
					return n if field == "name" else r.get(field)
			return None

		def table_exists(self, doctype):
			return True

		def has_column(self, doctype, column):
			return True

		def sql(self, query, values=None, **k):
			return SQL["billed"]

		def set_value(self, doctype, name, field, value=None, **k):
			values = field if isinstance(field, dict) else {field: value}
			if (doctype, name) in DOCS:
				DOCS[(doctype, name)].update(values)

	frappe.db = DB()
	utils = types.ModuleType("frappe.utils")
	utils.escape_html = lambda s: str(s).replace("<", "&lt;").replace(">", "&gt;")
	utils.flt = lambda v, *a: float(v or 0)
	utils.cint = lambda v: int(float(v or 0))
	utils.strip_html = lambda s: re.sub(r"<[^>]+>", "", s or "")
	utils.get_datetime = lambda v: v if isinstance(v, datetime.datetime) else datetime.datetime.fromisoformat(str(v))

	def getdate(v):
		if isinstance(v, datetime.date):
			return v
		return datetime.date.fromisoformat(str(v)[:10])

	utils.getdate = getdate
	utils.add_days = lambda d, n: getdate(d) + datetime.timedelta(days=n)
	utils.now_datetime = lambda: datetime.datetime(2026, 11, 30, 12, 0)
	utils.nowdate = lambda: "2026-11-30"
	frappe.utils = utils
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = FakeDocument
	frappe.model = model
	model.document = document
	for name, mod in (
		("frappe", frappe),
		("frappe.utils", utils),
		("frappe.model", model),
		("frappe.model.document", document),
	):
		sys.modules[name] = mod

	global sov_mod, pa_mod, api, links, co_mod, CLASSES
	sov_mod = importlib.reload(importlib.import_module("erpnext_enhancements.estimating.doctype.schedule_of_values.schedule_of_values"))
	pa_mod = importlib.reload(importlib.import_module("erpnext_enhancements.estimating.doctype.pay_application.pay_application"))
	api = importlib.reload(importlib.import_module("erpnext_enhancements.api.estimating"))
	links = importlib.reload(importlib.import_module("erpnext_enhancements.estimating.links"))
	# The Change Order controller, loaded by path: its package __init__ (project_enhancements) imports far
	# more of frappe than this stub has, and the controller itself needs none of it.
	spec = importlib.util.spec_from_file_location(
		"_change_order_under_test", APP / "project_enhancements" / "doctype" / "change_order" / "change_order.py"
	)
	co_mod = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(co_mod)
	pa_mod.refresh_billed = lambda schedule: None
	CLASSES = {"Schedule of Values": sov_mod.ScheduleofValues, "Pay Application": pa_mod.PayApplication}


def tearDownModule():
	for name in ("frappe", "frappe.utils", "frappe.model", "frappe.model.document"):
		sys.modules.pop(name, None)


def reset():
	DOCS.clear()
	LOCKS.clear()
	STORE["Pay Application"] = {}
	STORE["Schedule of Values"] = {}
	STORE["Change Order"] = {
		"CO-1": {
			"project": "PRJ-00001",
			"docstatus": 1,
			"customer_approved": 1,
			"cost_impact": 1500,
			"customer_approved_on": "2026-11-15 10:00:00",
		}
	}
	STORE["Change Order Line"] = {}
	STORE["Schedule of Values Line"] = {}
	SQL["billed"] = []
	COUNTER["n"] = 0
	PERMLEVELS["write"] = [0, 1]


def schedule(**fields):
	doc = sov_mod.ScheduleofValues()
	base = {
		"project": "PRJ-00001",
		"contract_sum": 10000,
		"retainage_applies": 1,
		"retainage_pct": 5,
		"stored_retainage_pct": 5,
		"billing_mode": "Progress",
		"status": "Draft",
		"lines": [
			{"item_no": "1.1", "description": "Design", "scheduled_value": 4000},
			{"item_no": "5.1", "description": "Pumps", "scheduled_value": 6000},
			{"item_no": "7.1", "description": "Tile", "scheduled_value": 0, "by_others": 1},
		],
	}
	base.update(fields)
	doc.update(base)
	return doc


def saved(doc, name):
	"""Validate as a new document, then make it 'saved' under ``name`` with its before-image."""
	doc.validate()
	doc.name = name
	doc.__dict__["_before"] = FakeDocument(**{**doc.as_dict()})
	DOCS[(_doctype(doc), name)] = doc
	return doc


def _doctype(doc):
	return "Schedule of Values" if isinstance(doc, sov_mod.ScheduleofValues) else "Pay Application"


class TestScheduleOfValues(unittest.TestCase):
	def setUp(self):
		reset()

	def test_keys_are_minted_once_and_totals_are_cents(self):
		doc = saved(schedule(contract_sum=10000.01), "SOV-1")
		keys = [r.line_key for r in doc.lines]
		self.assertEqual(keys, ["k001", "k002", "k003"])
		doc.validate()
		self.assertEqual([r.line_key for r in doc.lines], keys)
		self.assertEqual(doc.scheduled_total, 10000.0)
		self.assertEqual(doc.difference, 0.01)

	def test_duplicates_are_refused(self):
		doc = schedule()
		doc.lines[1]["item_no"] = "1.1"
		with self.assertRaises(Thrown):
			doc.validate()
		doc = saved(schedule(), "SOV-1")
		doc.append("lines", dict(doc.lines[0]))
		with self.assertRaises(Thrown):
			doc.validate()

	def test_a_locked_schedule_takes_change_orders_only(self):
		doc = saved(schedule(), "SOV-1")
		doc.status = "Locked"
		doc.__dict__["_before"] = FakeDocument(**doc.as_dict())
		doc.append("lines", {"item_no": "CO-01", "description": "Change order 1", "scheduled_value": 1500, "change_order": "CO-1"})
		doc.validate()
		self.assertEqual(doc.contract_sum_to_date, 11500.0)
		doc.lines[1]["scheduled_value"] = 5000
		with self.assertRaises(Thrown):
			doc.validate()
		doc.lines[1]["scheduled_value"] = 6000
		doc.append("lines", {"item_no": "8.1", "description": "New scope", "scheduled_value": 10})
		with self.assertRaises(Thrown):
			doc.validate()

	def test_a_billed_line_cannot_be_deleted(self):
		doc = saved(schedule(), "SOV-1")
		SQL["billed"] = [("k002",)]
		doc.set("lines", [r for r in doc.lines if r.line_key != "k002"])
		with self.assertRaises(Thrown) as cm:
			doc.validate()
		self.assertIn("Pumps", str(cm.exception))

	def test_a_locked_schedule_keeps_how_the_job_bills(self):
		doc = saved(schedule(), "SOV-1")
		doc.status = "Locked"
		doc.__dict__["_before"] = FakeDocument(**doc.as_dict())
		doc.billing_mode = "Milestones"
		with self.assertRaises(Thrown):
			doc.validate()

	def test_billed_to_date_is_never_taken_from_the_form(self):
		doc = saved(schedule(), "SOV-1")
		doc.__dict__["_before"].lines[1]["billed_to_date"] = 1500
		doc.lines[1]["billed_to_date"] = 99  # a stale copy from a form open across a certify
		doc.validate()
		self.assertEqual(doc.lines[1].billed_to_date, 1500)

	def test_a_typed_status_never_unlocks(self):
		doc = saved(schedule(), "SOV-1")
		doc.status = "Locked"
		doc.__dict__["_before"] = FakeDocument(**doc.as_dict())
		doc.status = "Draft"  # a REST update or set_value; read_only is not enforced on a save
		doc.validate()
		self.assertEqual(doc.status, "Locked")
		new = schedule(status="Locked", project="PRJ-00002")
		new.validate()
		self.assertEqual(new.status, "Draft")

	def test_a_change_order_row_is_its_change_order(self):
		doc = saved(schedule(), "SOV-1")
		doc.append("lines", {"item_no": "CO-01", "description": "Change order 1", "scheduled_value": 99999, "change_order": "CO-1"})
		doc.validate()
		self.assertEqual(doc.lines[-1].scheduled_value, 1500.0)
		self.assertEqual(str(doc.lines[-1].approved_on), "2026-11-15")
		STORE["Change Order"]["CO-2"] = dict(STORE["Change Order"]["CO-1"], project="PRJ-00999")
		doc.append("lines", {"item_no": "CO-02", "description": "Someone else's", "scheduled_value": 1, "change_order": "CO-2"})
		with self.assertRaises(Thrown):
			doc.validate()

	def test_a_row_on_a_certified_application_cannot_be_deleted_even_with_no_work(self):
		doc = saved(schedule(), "SOV-1")
		doc.append("lines", {"item_no": "CO-01", "description": "Change order 1", "change_order": "CO-1"})
		doc.validate()
		doc.__dict__["_before"] = FakeDocument(**doc.as_dict())
		SQL["billed"] = [(doc.lines[-1].line_key,)]
		doc.set("lines", doc.lines[:-1])
		with self.assertRaises(Thrown):
			doc.validate()

	def test_a_change_order_row_never_loses_or_gains_its_order_once_locked(self):
		doc = saved(schedule(), "SOV-1")
		doc.append("lines", {"item_no": "CO-01", "description": "Change order 1", "change_order": "CO-1"})
		doc.validate()
		doc.status = "Locked"
		doc.__dict__["_before"] = FakeDocument(**doc.as_dict())
		# unlinked and retyped as an ordinary line (a REST PUT or client.set_value)
		doc.lines[-1]["change_order"] = None
		doc.lines[-1]["scheduled_value"] = 50000
		with self.assertRaises(Thrown):
			doc.validate()
		doc.lines[-1]["change_order"] = "CO-1"
		doc.lines[0]["change_order"] = "CO-1"  # an order put on a base row
		with self.assertRaises(Thrown):
			doc.validate()

	def test_retainage_terms_freeze_at_lock(self):
		doc = saved(schedule(), "SOV-1")
		doc.status = "Locked"
		doc.__dict__["_before"] = FakeDocument(**doc.as_dict())
		doc.retainage_applies = 0
		with self.assertRaises(Thrown):
			doc.validate()

	def test_a_closed_schedule_takes_nothing_new(self):
		doc = saved(schedule(), "SOV-1")
		doc.status = "Closed"
		doc.retainage_held = 500
		doc.__dict__["_before"] = FakeDocument(**doc.as_dict())
		doc.retainage_held = 1  # a stale form
		doc.validate()
		self.assertEqual((doc.status, doc.retainage_held), ("Closed", 500))
		doc.append("lines", {"item_no": "CO-01", "description": "Change order 1", "change_order": "CO-1"})
		with self.assertRaises(Thrown) as cm:
			doc.validate()
		self.assertIn("final pay application", str(cm.exception))
		with self.assertRaises(Thrown):
			api.add_change_orders("SOV-1")
		self.assertEqual(api.lock_schedule("SOV-1"), "SOV-1")  # already past locked: nothing to do

	def test_start_pay_application_takes_a_type(self):
		locked_schedule()
		with self.assertRaises(Thrown):
			api.start_pay_application("SOV-1", application_type="Bonus")
		made = {}
		pa_mod.PayApplication.insert = lambda self: (made.setdefault("doc", self), setattr(self, "name", "PAY-9"))
		try:
			self.assertEqual(api.start_pay_application("SOV-1", application_type="Final"), "PAY-9")
		finally:
			del pa_mod.PayApplication.insert
		self.assertEqual(made["doc"].application_type, "Final")

	def test_one_schedule_per_project(self):
		STORE["Schedule of Values"]["SOV-0"] = {"project": "PRJ-00001"}
		with self.assertRaises(Thrown):
			schedule().validate()

	def test_milestones_must_total_100_to_lock(self):
		doc = saved(schedule(billing_mode="Milestones", milestones=[{"milestone": "Deposit", "percent": 50}]), "SOV-1")
		self.assertTrue(any("100%" in p for p in doc.lock_problems()))

	def test_lock_problems(self):
		doc = saved(schedule(contract_sum=9000), "SOV-1")
		self.assertEqual(len(doc.lock_problems()), 1)
		doc = saved(schedule(), "SOV-2")
		self.assertEqual(doc.lock_problems(), [])


class TestFromEstimate(unittest.TestCase):
	def setUp(self):
		reset()

	def test_the_schedule_partitions_the_estimate(self):
		est = FakeDocument(
			name="EST-1",
			status="Issued",
			project="PRJ-00001",
			title="Water wall",
			customer="Example Account",
			revision=2,
			company="Example Co",
			total_amount=3717.4,
			phases=[],
		)
		est.__dict__["_f"]["phases"] = [Row(phase_number=500, label="Mechanical room")]
		est.lines = [
			{"idx": 1, "phase_number": 500, "cost_type": "Equipment", "description": "Pump", "amount": 2717.39},
			{"idx": 2, "phase_number": 500, "cost_type": "Equipment", "description": "Filter", "amount": 1000.01},
		]
		DOCS[("Estimate", "EST-1")] = est
		inserted = {}
		sov_mod.ScheduleofValues.insert = lambda self: (self.validate(), inserted.setdefault("doc", self), setattr(self, "name", "SOV-9"))
		try:
			name = api.make_schedule_of_values("EST-1")
		finally:
			del sov_mod.ScheduleofValues.insert
		doc = inserted["doc"]
		self.assertEqual(name, "SOV-9")
		self.assertEqual((doc.basis, doc.estimate, doc.estimate_revision), ("Estimate", "EST-1", 2))
		self.assertEqual([r.description for r in doc.lines], ["Mechanical room: equipment"])
		self.assertEqual(doc.difference, 0.0)

	def test_a_declined_request_or_one_that_made_its_change_order_fills_no_schedule(self):
		# The PR #1595 review: a Not Approved estimate has nothing to bill, and an Approved one's change order
		# reaches the project's schedule through Add Approved Change Orders, so a second schedule bills it twice.
		est = FakeDocument(
			name="EST-1", status="Not Approved", project="PRJ-00001", title="Bubbler", customer="Example Account",
			revision=2, company="Example Co", total_amount=1000.0, phases=[],
		)
		est.__dict__["_f"]["phases"] = [Row(phase_number=500, label="Mechanical room")]
		est.lines = [{"idx": 1, "phase_number": 500, "cost_type": "Equipment", "description": "Pump", "amount": 1000.0}]
		DOCS[("Estimate", "EST-1")] = est
		with self.assertRaises(Thrown) as ctx:
			api.make_schedule_of_values("EST-1")
		self.assertIn("not approved, so there is nothing to bill", str(ctx.exception))
		est.status = "Approved"
		est.change_order = "PRJ-00001-CO-002"
		with self.assertRaises(Thrown) as ctx:
			api.make_schedule_of_values("EST-1")
		self.assertIn("Change Order PRJ-00001-CO-002", str(ctx.exception))
		self.assertIn("Add Approved Change Orders", str(ctx.exception))
		self.assertEqual(STORE.get("Schedule of Values", {}), {}, "nothing was made")

	def test_an_estimate_with_no_account_bills_the_projects_account(self):
		# Review of A4: a deal from a Lead leaves the estimate's account blank; the project's account is billed.
		est = FakeDocument(
			name="EST-1", status="Issued", project="PRJ-00001", title="Water wall", customer="",
			revision=1, company="Example Co", total_amount=1000.0, phases=[],
		)
		est.__dict__["_f"]["phases"] = [Row(phase_number=500, label="Mechanical room")]
		est.lines = [{"idx": 1, "phase_number": 500, "cost_type": "Equipment", "description": "Pump", "amount": 1000.0}]
		DOCS[("Estimate", "EST-1")] = est
		STORE["Project"] = {"PRJ-00001": {"customer": "Project Account"}}
		inserted = {}
		sov_mod.ScheduleofValues.insert = lambda self: (self.validate(), inserted.setdefault("doc", self), setattr(self, "name", "SOV-9"))
		try:
			api.make_schedule_of_values("EST-1")
		finally:
			del sov_mod.ScheduleofValues.insert
			STORE.pop("Project", None)
		self.assertEqual(inserted["doc"].customer, "Project Account")

	def test_a_new_jobs_estimate_bills_the_project_made_from_its_opportunity(self):
		# Since 2026-12-09 an estimate links an opportunity or a project, never both: a new job's estimate
		# names only its opportunity, so the schedule bills the project made from that deal.
		found = {"CRM-OPP-1": ["PRJ-00001"], "CRM-OPP-2": [], "CRM-OPP-3": ["PRJ-00001", "PRJ-00002"]}
		fake = types.ModuleType("quotes_overview")
		fake._projects_of_opportunity = lambda opportunity: found[opportunity]
		key = "erpnext_enhancements.estimating.quotes_overview"
		saved = sys.modules.get(key)
		sys.modules[key] = fake
		try:
			est = lambda **f: types.SimpleNamespace(**{"project": "", "opportunity": "", **f})
			self.assertEqual(api._billed_project(est(project="PRJ-00009")), "PRJ-00009", "a change order names its own")
			self.assertEqual(api._billed_project(est(opportunity="CRM-OPP-1")), "PRJ-00001")
			for opportunity, words in (("CRM-OPP-2", "no project yet"), ("CRM-OPP-3", "more than one project"), ("", "opportunity first")):
				with self.assertRaises(Thrown) as ctx:
					api._billed_project(est(opportunity=opportunity))
				self.assertIn(words, str(ctx.exception))
		finally:
			if saved is None:
				sys.modules.pop(key, None)
			else:
				sys.modules[key] = saved


def locked_schedule(**fields):
	doc = saved(schedule(**fields), "SOV-1")
	doc.status = "Locked"
	doc.__dict__["_before"] = FakeDocument(**doc.as_dict())
	return doc


def application(name, period_to="2026-11-30", **fields):
	pa = pa_mod.PayApplication()
	pa.update({"schedule_of_values": "SOV-1", "period_to": period_to})
	pa.update(fields)
	pa.before_insert()
	pa.name = name
	pa.validate()
	DOCS[("Pay Application", name)] = pa
	STORE["Pay Application"][name] = {
		"schedule_of_values": "SOV-1",
		"docstatus": 0,
		"application_no": pa.application_no,
		"period_to": pa.period_to,
		"previous_application": pa.previous_application,
		"milestone": pa.milestone,
	}
	return pa


def certify(pa):
	pa.validate()
	pa.before_submit()
	pa.docstatus = 1
	STORE["Pay Application"][pa.name]["docstatus"] = 1


def pct(pa, key, value):
	next(r for r in pa.lines if r.line_key == key)["this_period_pct"] = value


class TestPayApplication(unittest.TestCase):
	def setUp(self):
		reset()

	def test_the_first_application(self):
		locked_schedule()
		pa = application("PAY-1")
		self.assertEqual((pa.application_no, pa.previous_application), (1, None))
		self.assertEqual([r.line_key for r in pa.lines], ["k001", "k002", "k003"])
		pct(pa, "k001", 100)
		pct(pa, "k002", 25)
		pa.validate()
		self.assertEqual(pa.this_period_total, 5500.0)
		self.assertEqual(pa.total_retainage, 275.0)
		self.assertEqual(pa.current_payment_due, 5225.0)
		self.assertEqual(pa.amount_certified, 5225.0)

	def test_the_customers_job_number_rides_along_while_a_draft(self):
		# Typed on the schedule (and editable after the lock: it is not part of how the job bills); copied
		# onto each draft save; a certified application keeps the one it was sent with.
		sov = locked_schedule(customer_job_number="GC-4471")
		pa = application("PAY-1")
		self.assertEqual(pa.customer_job_number, "GC-4471")
		sov.customer_job_number = "GC-4471-A"
		pa.validate()
		self.assertEqual(pa.customer_job_number, "GC-4471-A")
		pct(pa, "k001", 100)
		certify(pa)
		sov.customer_job_number = "GC-9999"
		pa.validate()
		self.assertEqual(pa.customer_job_number, "GC-4471-A", "docstatus 1: the record does not move")

	def test_the_job_number_is_taken_again_at_certify_not_at_the_last_draft_save(self):
		# Frappe's submit sets docstatus to 1 BEFORE validate and before_submit run, so validate's
		# draft-only copy never fires on the way in. The schedule is corrected after the last draft
		# save and the application is certified without being saved again: the corrected number is
		# the one it is sent with.
		sov = locked_schedule(customer_job_number="GC-100")
		pa = application("PAY-1")
		self.assertEqual(pa.customer_job_number, "GC-100")
		sov.customer_job_number = "GC-101"
		pct(pa, "k001", 100)
		pa.docstatus = 1  # what Frappe does first on a submit
		pa.validate()
		pa.before_submit()
		self.assertEqual(pa.customer_job_number, "GC-101")
		# and once certified, a later change to the schedule no longer reaches it
		sov.customer_job_number = "GC-102"
		pa.validate()
		self.assertEqual(pa.customer_job_number, "GC-101")

	def test_an_unlocked_schedule_starts_nothing(self):
		saved(schedule(), "SOV-1")
		with self.assertRaises(Thrown):
			application("PAY-1")

	def test_the_chain(self):
		sov = locked_schedule()
		pa1 = application("PAY-1", period_to="2026-10-31")
		pct(pa1, "k001", 100)
		with self.assertRaises(Thrown):
			application("PAY-2")  # PAY-1 is still open
		certify(pa1)
		# The schedule is reordered: the chain follows the key, not the row
		sov.set("lines", list(reversed(sov.lines)))
		pa2 = application("PAY-2")
		self.assertEqual((pa2.application_no, pa2.previous_application), (2, "PAY-1"))
		self.assertEqual(str(pa2.period_from), "2026-11-01")
		design = next(r for r in pa2.lines if r.line_key == "k001")
		self.assertEqual(design.from_previous, 4000.0)
		self.assertEqual(pa2.less_previous_certificates, 3800.0)

	def test_a_blanked_previous_link_is_derived_again(self):
		# The reviewer's probe: PAY-1 certified at 60% of a 6,000 line, then PAY-2 with its link blanked.
		locked_schedule()
		pa1 = application("PAY-1", period_to="2026-10-31")
		pct(pa1, "k002", 60)
		certify(pa1)
		pa2 = application("PAY-2")
		pa2.previous_application = None
		pa2.application_no = 1
		pct(pa2, "k002", 100)
		pa2.validate()
		self.assertEqual((pa2.previous_application, pa2.application_no), ("PAY-1", 2))
		self.assertEqual(next(r for r in pa2.lines if r.line_key == "k002").from_previous, 3600.0)
		with self.assertRaises(Thrown) as cm:
			pa2.before_submit()
		self.assertIn("past the scheduled value", str(cm.exception))

	def test_a_short_certification_carries_into_the_next(self):
		locked_schedule()
		pa1 = application("PAY-1", period_to="2026-10-31")
		pct(pa1, "k001", 100)
		pa1.certified_less = 1
		pa1.amount_certified = 3500
		certify(pa1)
		pa2 = application("PAY-2")
		pct(pa2, "k002", 10)
		pa2.validate()
		# earned (4000 + 600) - 230 retainage = 4370, less 3500 certified
		self.assertEqual(pa2.current_payment_due, 870.0)

	def test_change_orders_join_by_their_approval_date(self):
		sov = locked_schedule()
		sov.append("lines", {"item_no": "CO-01", "description": "Change order 1", "scheduled_value": 1500, "change_order": "CO-1", "approved_on": "2026-11-15", "line_key": "kco"})
		pa1 = application("PAY-1", period_to="2026-10-31")
		self.assertNotIn("kco", [r.line_key for r in pa1.lines])
		self.assertEqual(pa1.net_change_orders, 0.0)
		certify(pa1)
		pa2 = application("PAY-2", period_to="2026-11-30")
		self.assertIn("kco", [r.line_key for r in pa2.lines])
		self.assertEqual((pa2.net_change_orders, pa2.co_this_month, pa2.co_previous_months), (1500.0, 1500.0, 0.0))
		certify(pa2)
		pa3 = application("PAY-3", period_to="2026-12-31")
		self.assertEqual((pa3.co_this_month, pa3.co_previous_months), (0.0, 1500.0))

	def test_a_canceled_or_later_change_order_leaves_a_draft(self):
		sov = locked_schedule()
		sov.append("lines", {"item_no": "CO-01", "description": "Change order 1", "scheduled_value": 1500, "change_order": "CO-1", "approved_on": "2026-11-15", "line_key": "kco"})
		pa = application("PAY-1", period_to="2026-11-30")
		self.assertIn("kco", [r.line_key for r in pa.lines])
		pa.period_to = "2026-11-10"  # moved earlier: the change order is after the period now
		pa.validate()
		self.assertNotIn("kco", [r.line_key for r in pa.lines])
		self.assertEqual(pa.net_change_orders, 0.0)
		pa.period_to = "2026-11-30"
		pa.validate()
		pct(pa, "kco", 50)
		STORE["Change Order"]["CO-1"] = {"docstatus": 2}
		pa.validate()
		# typed on, so kept, and refused by name at certify
		self.assertIn("kco", [r.line_key for r in pa.lines])
		with self.assertRaises(Thrown) as cm:
			pa.before_submit()
		self.assertIn("No longer on the schedule", str(cm.exception))

	def test_a_bad_retainage_override_is_refused_by_name(self):
		locked_schedule()
		pa = application("PAY-1")
		pa.work_retainage_override = "abc"
		with self.assertRaises(Thrown) as cm:
			pa.validate()
		self.assertIn("not a percent", str(cm.exception))
		pa.work_retainage_override = " 7.5 % "
		pa.validate()
		self.assertEqual((pa.work_retainage_override, pa.work_retainage_pct), ("7.5", 7.5))
		pa.lines[0]["work_retainage_override"] = "150"
		with self.assertRaises(Thrown):
			pa.validate()

	def test_milestones_bill_their_percent_of_every_line(self):
		locked_schedule(billing_mode="Milestones", milestones=[{"milestone": "Deposit", "percent": 50}, {"milestone": "Rough-in", "percent": 40}])
		pa = application("PAY-1", milestone="Deposit")
		self.assertEqual([r.this_period_pct for r in pa.lines], [50.0, 50.0, 0.0])
		self.assertEqual(pa.this_period_total, 5000.0)
		pa.milestone = "Nonsense"
		with self.assertRaises(Thrown):
			pa.validate()

	def test_change_orders_bill_outside_the_milestones(self):
		sov = locked_schedule(billing_mode="Milestones", milestones=[{"milestone": "M1", "percent": 50}, {"milestone": "M2", "percent": 50}])
		pa1 = application("PAY-1", period_to="2026-10-31", milestone="M1")
		certify(pa1)
		sov.append("lines", {"item_no": "CO-01", "description": "Change order 1", "scheduled_value": 1000, "change_order": "CO-1", "approved_on": "2026-11-15", "line_key": "kco"})
		# change orders alone, no milestone: the base lines bill nothing
		pa2 = application("PAY-2", period_to="2026-11-30")
		pct(pa2, "kco", 100)
		pa2.validate()
		self.assertEqual(pa2.this_period_total, 1000.0)
		pa2.before_submit()
		pa2.docstatus = 1
		STORE["Pay Application"]["PAY-2"]["docstatus"] = 1
		# the next milestone bills the base lines; the change order is already whole
		pa3 = application("PAY-3", period_to="2026-12-31", milestone="M2")
		self.assertEqual(pa3.this_period_total, 5000.0)
		self.assertEqual(next(r for r in pa3.lines if r.line_key == "kco").balance, 0.0)

	def test_certify_refuses_with_every_reason(self):
		locked_schedule()
		pa = application("PAY-1")
		pct(pa, "k001", 150)
		pct(pa, "k003", 10)
		pa.validate()
		with self.assertRaises(Thrown) as cm:
			pa.before_submit()
		self.assertIn("past the scheduled value", str(cm.exception))
		# a percent on a line by others is set back to 0, never billed
		self.assertEqual(next(r for r in pa.lines if r.line_key == "k003").this_period_pct, 0.0)

	def test_only_the_latest_can_be_canceled(self):
		locked_schedule()
		pa1 = application("PAY-1", period_to="2026-10-31")
		pct(pa1, "k001", 100)
		certify(pa1)
		application("PAY-2")
		with self.assertRaises(Thrown):
			pa1.before_cancel()

	def test_level_1_overrides_sent_on_insert_are_cleared_without_access(self):
		locked_schedule()
		PERMLEVELS["write"] = [0]  # a project manager
		pa = pa_mod.PayApplication()
		pa.update(
			{
				"schedule_of_values": "SOV-1",
				"period_to": "2026-11-30",
				"work_retainage_override": "0",
				"certified_less": 1,
				"amount_certified": 1,
				"lines": [{"line_key": "k001", "work_retainage_override": "0", "retainage_release": 50}],
			}
		)
		pa.before_insert()
		self.assertEqual((pa.work_retainage_override, pa.certified_less), ("", 0))
		self.assertEqual(pa.lines[0].work_retainage_override, "")
		self.assertEqual(pa.lines[0].retainage_release, 0)
		PERMLEVELS["write"] = [0, 1]  # accounting keeps them
		pa2 = pa_mod.PayApplication()
		pa2.update({"schedule_of_values": "SOV-1", "period_to": "2026-11-30", "work_retainage_override": "0"})
		pa2.before_insert()
		self.assertEqual(pa2.work_retainage_override, "0")

	# ---- B9: releasing retainage and the final application
	def test_a_release_carries_forward_as_a_running_total(self):
		locked_schedule()
		pa1 = application("PAY-1", period_to="2026-09-30")
		pct(pa1, "k002", 100)
		certify(pa1)
		self.assertEqual(pa1.total_retainage, 300.0)
		pa2 = application("PAY-2", period_to="2026-10-31")
		next(r for r in pa2.lines if r.line_key == "k002")["retainage_release"] = 150
		pa2.validate()
		line = next(r for r in pa2.lines if r.line_key == "k002")
		self.assertEqual((line.retainage_held_now, line.retainage_work, line.retainage_released_to_date), (300.0, 150.0, 150.0))
		self.assertEqual((pa2.retainage_released, pa2.current_payment_due), (150.0, 150.0))
		certify(pa2)
		pa3 = application("PAY-3", period_to="2026-11-30", application_type="Retainage Release")
		next(r for r in pa3.lines if r.line_key == "k002")["retainage_release"] = 150
		pa3.validate()
		line = next(r for r in pa3.lines if r.line_key == "k002")
		self.assertEqual((line.retainage_released_previous, line.retainage_released_to_date), (150.0, 300.0))
		self.assertEqual((pa3.retainage_released_to_date, pa3.total_retainage, pa3.this_period_total), (300.0, 0.0, 0.0))
		pa3.before_submit()

	def test_a_release_over_what_is_held_is_refused(self):
		locked_schedule()
		pa = application("PAY-1")
		pct(pa, "k002", 50)
		next(r for r in pa.lines if r.line_key == "k002")["retainage_release"] = 150.01
		pa.validate()
		with self.assertRaises(Thrown) as cm:
			pa.before_submit()
		self.assertIn("all the retainage held", str(cm.exception))

	def test_an_unknown_type_is_progress(self):
		locked_schedule()
		pa = application("PAY-1", application_type="Whatever")
		self.assertEqual(pa.application_type, "Progress")

	def test_a_final_application_closes_the_schedule_and_canceling_it_reopens(self):
		STORE["Change Order"] = {}  # no approved change order outside the schedule
		sov = locked_schedule()
		pa1 = application("PAY-1", period_to="2026-10-31")
		pct(pa1, "k001", 100)
		pct(pa1, "k002", 50)
		certify(pa1)
		pa2 = application("PAY-2", application_type="Final")
		pct(pa2, "k002", 50)
		next(r for r in pa2.lines if r.line_key == "k001")["retainage_release"] = 1  # ignored on a final
		pa2.validate()
		self.assertEqual((pa2.total_retainage, pa2.retainage_released, pa2.retainage_released_to_date), (0.0, 500.0, 500.0))
		# PAY-1 certified 7,000 less 350 held; the final pays the last 3,000 of work and the 350 held
		# before it (the 150 held on its own work is released in the same breath)
		self.assertEqual(pa2.current_payment_due, 3000.0 + 350.0)
		certify(pa2)
		pa2.on_submit()
		self.assertEqual(sov.status, "Closed")
		with self.assertRaises(Thrown) as cm:
			application("PAY-3")
		self.assertIn("billed out", str(cm.exception))
		pa2.on_cancel()
		self.assertEqual(sov.status, "Locked")

	def test_a_final_application_refuses_unfinished_work_and_left_out_change_orders(self):
		sov = locked_schedule()
		sov.append("lines", {"item_no": "CO-01", "description": "Change order 1", "scheduled_value": 1500, "change_order": "CO-1", "approved_on": "2026-11-15", "line_key": "kco"})
		pa = application("PAY-1", period_to="2026-11-10", application_type="Final")
		pct(pa, "k001", 100)
		pa.validate()
		with self.assertRaises(Thrown) as cm:
			pa.before_submit()
		message = str(cm.exception)
		self.assertIn("every line finished", message)
		self.assertIn("CO-1", message)

	def test_milestone_jobs_release_and_close_without_a_milestone(self):
		# review of #1508: a release or a final after the last milestone has no milestone left to pick
		STORE["Change Order"] = {}
		locked_schedule(billing_mode="Milestones", milestones=[{"milestone": "M1", "percent": 50}, {"milestone": "M2", "percent": 50}])
		for name, period, milestone in (("PAY-1", "2026-08-31", "M1"), ("PAY-2", "2026-09-30", "M2")):
			certify(application(name, period_to=period, milestone=milestone))
		pa3 = application("PAY-3", period_to="2026-10-31", application_type="Retainage Release")
		next(r for r in pa3.lines if r.line_key == "k001")["retainage_release"] = 100
		certify(pa3)
		pa4 = application("PAY-4", period_to="2026-11-30", application_type="Final")
		certify(pa4)
		self.assertEqual(pa4.total_retainage, 0.0)
		# a progress application still has to bill something
		STORE["Pay Application"]["PAY-4"]["docstatus"] = 2
		pa5 = application("PAY-5", period_to="2026-12-31")
		with self.assertRaises(Thrown) as cm:
			pa5.before_submit()
		self.assertIn("Pick the milestone", str(cm.exception))

	def test_leaving_final_clears_its_computed_release(self):
		STORE["Change Order"] = {}
		locked_schedule()
		pa1 = application("PAY-1", period_to="2026-10-31")
		pct(pa1, "k001", 100)
		certify(pa1)
		pa2 = application("PAY-2", application_type="Final")
		self.assertEqual(pa2.retainage_released, 200.0)
		pa2.__dict__["_before"] = FakeDocument(**pa2.as_dict())
		pa2.application_type = "Progress"
		pa2.validate()
		self.assertEqual([r.retainage_release for r in pa2.lines], [0, 0, 0])
		self.assertEqual((pa2.retainage_released, pa2.total_retainage), (0.0, 200.0))

	def test_a_final_cannot_be_certified_short(self):
		STORE["Change Order"] = {}
		locked_schedule()
		pa = application("PAY-1", application_type="Final")
		for key in ("k001", "k002"):
			pct(pa, key, 100)
		pa.certified_less = 1
		pa.amount_certified = 100
		pa.validate()
		with self.assertRaises(Thrown) as cm:
			pa.before_submit()
		self.assertIn("whole payment due", str(cm.exception))

	def test_a_final_refuses_an_approved_change_order_never_added(self):
		locked_schedule()  # CO-1 is approved on the project but not on the schedule
		pa = application("PAY-1", application_type="Final")
		for key in ("k001", "k002"):
			pct(pa, key, 100)
		pa.validate()
		with self.assertRaises(Thrown) as cm:
			pa.before_submit()
		self.assertIn("CO-1", str(cm.exception))

	def test_a_release_keeps_the_stored_balance(self):
		locked_schedule(stored_materials=1)
		pa1 = application("PAY-1", period_to="2026-10-31")
		next(r for r in pa1.lines if r.line_key == "k002")["stored"] = 400
		pct(pa1, "k001", 100)
		certify(pa1)
		pa2 = application("PAY-2", application_type="Retainage Release")
		next(r for r in pa2.lines if r.line_key == "k002")["stored"] = 0  # typed in the grid
		next(r for r in pa2.lines if r.line_key == "k001")["retainage_release"] = 200
		pa2.validate()
		self.assertEqual(next(r for r in pa2.lines if r.line_key == "k002").stored, 400.0)
		self.assertEqual(pa2.stored_total, 400.0)

	def test_amending_is_refused(self):
		locked_schedule()
		pa = pa_mod.PayApplication()
		pa.update({"schedule_of_values": "SOV-1", "period_to": "2026-11-30", "amended_from": "PAY-1"})
		with self.assertRaises(Thrown):
			pa.before_insert()


# --------------------------------------------------------------------------------------------------------------
# Change orders with lines (v1.909.0)


def line_change_order(name, lines, approved_on="2026-12-05 09:00:00", number=5, docstatus=1):
	"""A submitted, customer-approved change order of PRJ-00001 whose lines change SOV-1."""
	STORE["Change Order"][name] = {
		"project": "PRJ-00001",
		"docstatus": docstatus,
		"customer_approved": 1,
		"customer_approved_on": approved_on,
		"co_number": number,
		"schedule_of_values": "SOV-1",
		"cost_impact": sum(line["amount"] for line in lines),
	}
	for i, line in enumerate(lines, start=1):
		STORE["Change Order Line"][f"{name}-{i}"] = dict(line, parent=name, parenttype="Change Order", idx=i)


def resave(sov):
	sov.validate()
	sov.__dict__["_before"] = FakeDocument(**sov.as_dict())
	return sov


def row(doc, key):
	return next(r for r in doc.lines if r.line_key == key)


class TestScheduleChangeOrders(unittest.TestCase):
	def setUp(self):
		reset()

	def test_a_change_order_lowers_a_line_and_the_contract(self):
		sov = locked_schedule()
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": -1000}])
		resave(sov)
		pumps = row(sov, "k002")
		self.assertEqual((pumps.scheduled_value, pumps.co_adjustment, pumps.changed_by), (5000.0, -1000.0, "CO-5"))
		self.assertEqual((sov.scheduled_total, sov.difference), (10000.0, 0.0), "the lines as signed still reconcile")
		self.assertEqual((sov.change_order_total, sov.contract_sum_to_date), (-1000.0, 9000.0))
		self.assertEqual(
			[(r.change_order, r.action, r.line_key, r.amount, str(r.approved_on)) for r in sov.change_log],
			[("CO-5", "Change", "k002", -1000.0, "2026-12-05")],
		)
		sov.validate()
		self.assertEqual(row(sov, "k002").scheduled_value, 5000.0, "saved again, the change applies once")

	def test_a_removed_line_keeps_its_row_and_an_added_one_becomes_a_change_order_row(self):
		sov = locked_schedule()
		line_change_order(
			"CO-5",
			[
				{"action": "Remove", "line_key": "k001", "amount": -4000},
				{"action": "Add", "line_key": "kadd", "description": "Fog ring", "amount": 2500},
			],
		)
		resave(sov)
		design = row(sov, "k001")
		self.assertEqual((design.scheduled_value, design.removed, design.description), (0.0, 1, "Design"))
		added = row(sov, "kadd")
		self.assertEqual(
			(added.item_no, added.description, added.change_order, added.scheduled_value, str(added.approved_on)),
			("CO-05", "Fog ring", "CO-5", 2500.0, "2026-12-05"),
		)
		self.assertEqual((sov.change_order_total, sov.contract_sum_to_date), (-1500.0, 8500.0))
		sov.validate()
		self.assertEqual(len(sov.lines), 4, "the added row is not added twice")
		self.assertEqual(sov.contract_sum_to_date, 8500.0)

	def test_a_line_cannot_go_below_what_was_billed_on_it(self):
		sov = locked_schedule()
		sov.__dict__["_before"].lines[1]["billed_to_date"] = 3500  # what refresh_billed wrote at certify
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": -3000}])
		with self.assertRaises(Thrown) as cm:
			sov.validate()
		self.assertIn("$3,500.00 billed to date", str(cm.exception))
		STORE["Change Order Line"]["CO-5-1"]["amount"] = -2500  # down to exactly what was billed
		sov.validate()
		self.assertEqual(row(sov, "k002").scheduled_value, 3500.0)

	def test_canceling_the_change_order_takes_it_back_off(self):
		sov = locked_schedule()
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": -1000}])
		resave(sov)
		STORE["Change Order"]["CO-5"]["docstatus"] = 2
		sov.validate()
		pumps = row(sov, "k002")
		self.assertEqual((pumps.scheduled_value, pumps.co_adjustment, pumps.changed_by), (6000.0, 0.0, ""))
		self.assertEqual((list(sov.change_log), sov.contract_sum_to_date), ([], 10000.0))

	# Review of #1607 (HIGH): canceling an older change order while a later one still changes the same line.

	def test_a_cancel_that_would_leave_a_line_below_what_was_billed_is_refused(self):
		# Pumps 6,000 with 3,500 billed. CO-5 adds 1,000, CO-6 takes 3,500 off, landing exactly on the
		# floor. Canceling CO-5 would leave Pumps at 2,500 with 3,500 billed.
		sov = locked_schedule()
		sov.__dict__["_before"].lines[1]["billed_to_date"] = 3500
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": 1000}])
		resave(sov)
		line_change_order(
			"CO-6", [{"action": "Change", "line_key": "k002", "amount": -3500}], approved_on="2026-12-06 09:00:00", number=6
		)
		resave(sov)
		self.assertEqual(row(sov, "k002").scheduled_value, 3500.0)
		STORE["Change Order"]["CO-5"]["docstatus"] = 2
		with self.assertRaises(Thrown) as cm:
			sov.validate()
		message = str(cm.exception)
		self.assertIn("Canceling CO-5 would leave 5.1 Pumps at $2,500.00, below the $3,500.00 billed on it", message)
		self.assertIn("cancel CO-6 first", message)
		# In the order the message gives, both come off.
		STORE["Change Order"]["CO-5"]["docstatus"] = 1
		STORE["Change Order"]["CO-6"]["docstatus"] = 2
		resave(sov)
		STORE["Change Order"]["CO-5"]["docstatus"] = 2
		resave(sov)
		self.assertEqual((row(sov, "k002").scheduled_value, sov.contract_sum_to_date), (6000.0, 10000.0))

	def test_a_cancel_that_would_leave_a_removed_line_below_nothing_is_refused(self):
		# CO-5 adds 500 to Pumps, CO-6 removes Pumps (6,500 off). Canceling CO-5 would leave it at -500,
		# no longer removed, and the contract sum wrong.
		sov = locked_schedule()
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": 500}])
		resave(sov)
		line_change_order(
			"CO-6", [{"action": "Remove", "line_key": "k002", "amount": -6500}], approved_on="2026-12-06 09:00:00", number=6
		)
		resave(sov)
		self.assertEqual((row(sov, "k002").scheduled_value, row(sov, "k002").removed), (0.0, 1))
		STORE["Change Order"]["CO-5"]["docstatus"] = 2
		with self.assertRaises(Thrown) as cm:
			sov.validate()
		self.assertIn("Canceling CO-5 would leave 5.1 Pumps at -$500.00 although CO-6 removed it", str(cm.exception))
		self.assertIn("cancel CO-6 first", str(cm.exception))

	def test_a_cancel_that_leaves_the_line_sound_goes_through(self):
		sov = locked_schedule()
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": 1000}])
		line_change_order(
			"CO-6", [{"action": "Change", "line_key": "k002", "amount": 200}], approved_on="2026-12-06 09:00:00", number=6
		)
		resave(sov)
		STORE["Change Order"]["CO-5"]["docstatus"] = 2
		resave(sov)
		self.assertEqual(row(sov, "k002").scheduled_value, 6200.0)

	def test_a_lump_sum_row_takes_the_change_orders_name_when_its_number_is_taken(self):
		# Review of #1607 (LOW): somebody typed CO-01 on a line, so the lump sum's row cannot have it too.
		sov = locked_schedule()
		for doc in (sov, sov.__dict__["_before"]):
			doc.lines[0]["item_no"] = "CO-01"
		STORE["Schedule of Values"]["SOV-1"] = {"name": "SOV-1", "project": "PRJ-00001", "status": "Locked"}
		links.apply_approved_change_order(
			FakeDocument(name="CO-1", project="PRJ-00001", customer_approved=1, co_number=1, cost_impact=1500)
		)
		self.assertEqual([r.item_no for r in sov.lines if r.change_order], ["CO-1"])

	def test_approving_and_canceling_read_the_schedule_for_update(self):
		# Review of #1607 (LOW): a change order's approval and a certify must not interleave on the schedule.
		sov = locked_schedule()
		STORE["Schedule of Values"]["SOV-1"] = {"name": "SOV-1", "project": "PRJ-00001", "status": "Locked"}
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": -1000}])
		links.apply_approved_change_order(
			FakeDocument(name="CO-5", project="PRJ-00001", customer_approved=1, schedule_of_values="SOV-1", cost_impact=-1000)
		)
		self.assertEqual(LOCKS, [("Schedule of Values", "SOV-1")])
		STORE["Change Order"]["CO-5"]["docstatus"] = 2
		STORE["Schedule of Values Line"] = {}
		links.drop_canceled_change_order(FakeDocument(name="CO-5", schedule_of_values="SOV-1"))
		self.assertEqual(LOCKS, [("Schedule of Values", "SOV-1")] * 2)
		self.assertEqual(row(sov, "k002").scheduled_value, 6000.0)

	def test_a_schedule_a_change_order_changed_stays_locked(self):
		locked_schedule()
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": -1000}])
		with self.assertRaises(Thrown) as cm:
			api.unlock_schedule("SOV-1")
		self.assertIn("CO-5", str(cm.exception))

	def test_add_approved_change_orders_leaves_change_orders_with_lines_to_themselves(self):
		sov = locked_schedule()
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": -1000}])
		self.assertEqual(api.add_change_orders("SOV-1"), 1)
		self.assertEqual([r.change_order for r in sov.lines if r.change_order], ["CO-1"])
		self.assertEqual(sov.contract_sum_to_date, 10500.0, "1,500 added by CO-1, 1,000 taken off by CO-5")

	def test_submitting_a_change_order_applies_it_to_the_locked_schedule(self):
		sov = locked_schedule()
		STORE["Schedule of Values"]["SOV-1"] = {"name": "SOV-1", "project": "PRJ-00001", "status": "Locked"}
		lump = FakeDocument(
			name="CO-1", project="PRJ-00001", customer_approved=1, co_number=1, cost_impact=1500, scope_addendum="<p>Extra jets</p>"
		)
		links.apply_approved_change_order(lump)
		added = sov.lines[-1]
		self.assertEqual(
			(added.change_order, added.item_no, added.scheduled_value, added.description),
			("CO-1", "CO-01", 1500.0, "Change order 1: Extra jets"),
		)
		links.apply_approved_change_order(lump)
		self.assertEqual(len([r for r in sov.lines if r.change_order == "CO-1"]), 1, "once")
		line_change_order("CO-5", [{"action": "Remove", "line_key": "k001", "amount": -4000}])
		links.apply_approved_change_order(
			FakeDocument(name="CO-5", project="PRJ-00001", customer_approved=1, schedule_of_values="SOV-1", cost_impact=-4000)
		)
		self.assertEqual((row(sov, "k001").removed, sov.contract_sum_to_date), (1, 7500.0))
		self.assertIn("Change order CO-5 was approved; its lines changed this schedule by -$4,000.00.", sov.comments)

	def test_a_draft_schedule_is_left_to_be_edited(self):
		sov = saved(schedule(), "SOV-1")
		STORE["Schedule of Values"]["SOV-1"] = {"name": "SOV-1", "project": "PRJ-00001", "status": "Draft"}
		links.apply_approved_change_order(FakeDocument(name="CO-1", project="PRJ-00001", customer_approved=1, cost_impact=1500))
		self.assertEqual([r.change_order for r in sov.lines if r.change_order], [])


def change_order_doc(lines, **fields):
	co = co_mod.ChangeOrder()
	co.update({"project": "PRJ-00001", "sov_changes": lines, **fields})
	return co


def publish_schedule(sov, status="Locked"):
	"""What the change order reads of SOV-1 through the database."""
	STORE["Schedule of Values"]["SOV-1"] = {"name": "SOV-1", "project": "PRJ-00001", "status": status}
	STORE["Schedule of Values Line"] = {
		f"SOV-1-{r.idx}": dict(r, parent="SOV-1", parenttype="Schedule of Values") for r in sov.lines
	}


class TestChangeOrderLines(unittest.TestCase):
	def setUp(self):
		reset()

	def test_the_lines_price_the_change_order(self):
		publish_schedule(locked_schedule())
		co = change_order_doc(
			[
				{"action": "Remove", "item_no": "1.1"},
				{"action": "Add", "description": "Fog ring", "amount": 2500},
				{"action": "Change", "item_no": "5.1", "amount": -500},
			],
			cost_impact=99999,
		)
		co._check_schedule_lines()
		self.assertEqual((co.schedule_of_values, co.cost_impact), ("SOV-1", -2000.0))
		self.assertEqual([r["new_value"] for r in co.sov_changes], [0.0, 2500.0, 5500.0])
		self.assertIn("Remove: 1.1 Design, $4,000.00", co.scope_addendum)

	def test_a_change_order_without_lines_is_a_lump_sum(self):
		co = change_order_doc([], cost_impact=1200, schedule_of_values="SOV-1")
		co._check_schedule_lines()
		self.assertEqual((co.schedule_of_values, co.cost_impact), (None, 1200))

	def test_the_floor_is_refused_with_the_figures(self):
		sov = locked_schedule()
		sov.lines[1]["billed_to_date"] = 3000
		publish_schedule(sov)
		with self.assertRaises(Thrown) as cm:
			change_order_doc([{"action": "Remove", "item_no": "5.1"}])._check_schedule_lines()
		self.assertIn("cannot be removed", str(cm.exception))
		self.assertIn("Change it by -$3,000.00 to $3,000.00 instead", str(cm.exception))

	def test_the_schedule_must_be_locked(self):
		publish_schedule(saved(schedule(), "SOV-1"), status="Draft")
		with self.assertRaises(Thrown) as cm:
			change_order_doc([{"action": "Remove", "item_no": "1.1"}])._check_schedule_lines()
		self.assertIn("Lock schedule of values SOV-1 first", str(cm.exception))

	def approved_removal(self):
		"""A change order removing 1.1 Design (4,000) that the customer approved at -4,000, and then another
		change order lowered the line to 3,000, so the removal would now take off 3,000."""
		sov = locked_schedule()
		publish_schedule(sov)
		co = change_order_doc([{"action": "Remove", "item_no": "1.1"}], name="PRJ-00001-CO-005", customer_approved=1)
		co._check_schedule_lines()
		co.__dict__["_before"] = FakeDocument(**dict(co.as_dict(), customer_approved=1, cost_impact=-4000))
		STORE["Schedule of Values Line"]["SOV-1-1"]["scheduled_value"] = 3000
		return co

	def test_lines_changed_after_the_customer_approved_are_refused(self):
		co = self.approved_removal()
		with self.assertRaises(Thrown) as cm:
			co._check_schedule_lines()
		self.assertIn("approved these lines as they were, at -$4,000.00", str(cm.exception))
		self.assertIn("they come to -$3,000.00", str(cm.exception))

	def test_the_project_managers_approval_cannot_carry_a_changed_amount_through(self):
		# The approval endpoints set APPROVAL_FLAG on their save. The project manager's approval keeps the
		# customer's, so the lines must still be the ones the customer signed (review of #1607).
		co = self.approved_removal()
		setattr(co.flags, co_mod.APPROVAL_FLAG, True)
		co.pm_approved = 1
		with self.assertRaises(Thrown) as cm:
			co._check_schedule_lines()
		self.assertIn("approved these lines as they were, at -$4,000.00", str(cm.exception))
		self.assertEqual(co.cost_impact, -4000.0, "nothing was rewritten")

	def test_revoking_the_customers_approval_lets_the_lines_be_checked_again(self):
		co = self.approved_removal()
		setattr(co.flags, co_mod.APPROVAL_FLAG, True)
		co.customer_approved = 0  # what revoke_approval writes
		co._check_schedule_lines()
		self.assertEqual(co.cost_impact, -3000.0)


def line_of(pa, key):
	return next(r for r in pa.lines if r.line_key == key)


class TestPayApplicationChangeOrders(unittest.TestCase):
	def setUp(self):
		reset()

	def test_certifying_reads_the_schedule_for_update_and_a_draft_save_does_not(self):
		locked_schedule()
		pa = application("PAY-1")
		self.assertEqual(LOCKS, [], "a draft save takes no lock")
		pa.docstatus = 1  # Frappe sets it before validate on a submit
		pa.validate()
		self.assertEqual(LOCKS, [("Schedule of Values", "SOV-1")])

	def test_a_pay_application_after_a_deductive_change_order(self):
		sov = locked_schedule()
		pa1 = application("PAY-1", period_to="2026-10-31")
		pct(pa1, "k002", 50)
		certify(pa1)
		sov.__dict__["_before"].lines[1]["billed_to_date"] = 3000  # refresh_billed (stubbed out here)
		line_change_order(
			"CO-5",
			[{"action": "Change", "line_key": "k002", "amount": -2000}, {"action": "Remove", "line_key": "k001", "amount": -4000}],
			approved_on="2026-11-15 09:00:00",
		)
		resave(sov)
		pa2 = application("PAY-2", period_to="2026-11-30")
		design, pumps = line_of(pa2, "k001"), line_of(pa2, "k002")
		self.assertEqual((design.scheduled_value, design.removed, design.co_adjustment), (0.0, 1, -4000.0))
		self.assertEqual((pumps.scheduled_value, pumps.co_adjustment, pumps.from_previous), (4000.0, -2000.0, 3000.0))
		self.assertEqual(
			(pa2.original_contract_sum, pa2.net_change_orders, pa2.contract_sum_to_date), (10000.0, -6000.0, 4000.0)
		)
		self.assertEqual(
			(pa2.co_this_month_additions, pa2.co_this_month_deductions, pa2.co_this_month, pa2.co_previous_months),
			(0.0, -6000.0, -6000.0, 0.0),
		)
		pct(pa2, "k002", 25)  # what is left of the lowered line
		certify(pa2)
		self.assertEqual((pumps.total_completed, pumps.balance), (4000.0, 0.0))
		self.assertEqual(json.loads(pa2.change_orders_on), ["CO-5"])
		pa3 = application("PAY-3", period_to="2026-12-31")
		self.assertEqual(
			(pa3.co_previous_deductions, pa3.co_previous_months, pa3.co_this_month, pa3.net_change_orders),
			(-6000.0, -6000.0, 0.0, -6000.0),
		)

	def test_a_reduction_approved_after_the_period_waits_for_the_next_application(self):
		sov = locked_schedule()
		pa1 = application("PAY-1", period_to="2026-11-30")
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": -1000}], approved_on="2026-12-05 09:00:00")
		resave(sov)
		pa1.validate()
		self.assertEqual((line_of(pa1, "k002").scheduled_value, pa1.net_change_orders), (6000.0, 0.0))
		self.assertEqual(json.loads(pa1.change_orders_on), [])
		pct(pa1, "k002", 100)
		with self.assertRaises(Thrown) as cm:
			certify(pa1)
		self.assertIn("approved after this period took these lines below", str(cm.exception))
		self.assertIn("5.1 Pumps", str(cm.exception))
		pct(pa1, "k002", 80)  # 4,800 of a line now worth 5,000
		certify(pa1)
		pa2 = application("PAY-2", period_to="2026-12-31")
		self.assertEqual((line_of(pa2, "k002").scheduled_value, line_of(pa2, "k002").co_adjustment), (5000.0, -1000.0))
		self.assertEqual((pa2.co_this_month_deductions, pa2.co_this_month, pa2.co_previous_months), (-1000.0, -1000.0, 0.0))

	def test_the_g702_splits_additions_and_deductions_by_month(self):
		sov = locked_schedule()
		sov.append("lines", {"item_no": "CO-01", "description": "Change order 1", "change_order": "CO-1"})
		resave(sov)
		pa1 = application("PAY-1", period_to="2026-11-30")
		self.assertEqual(
			(pa1.co_previous_additions, pa1.co_this_month_additions, pa1.co_this_month_deductions), (0.0, 1500.0, 0.0)
		)
		pct(pa1, "k001", 10)
		certify(pa1)
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": -1000}], approved_on="2026-12-05 09:00:00")
		resave(sov)
		pa2 = application("PAY-2", period_to="2026-12-31")
		self.assertEqual(
			(pa2.co_previous_additions, pa2.co_previous_deductions, pa2.co_this_month_additions, pa2.co_this_month_deductions),
			(1500.0, 0.0, 0.0, -1000.0),
		)
		self.assertEqual((pa2.co_previous_months, pa2.co_this_month, pa2.net_change_orders), (1500.0, -1000.0, 500.0))
		self.assertEqual(json.loads(pa2.change_orders_on), ["CO-1", "CO-5"])

	def test_a_counted_change_order_cannot_be_canceled(self):
		sov = locked_schedule()
		line_change_order("CO-5", [{"action": "Change", "line_key": "k002", "amount": -1000}], approved_on="2026-11-15 09:00:00")
		resave(sov)
		pa = application("PAY-1", period_to="2026-11-30")
		pct(pa, "k001", 10)
		certify(pa)
		STORE["Pay Application"]["PAY-1"]["change_orders_on"] = pa.change_orders_on
		with self.assertRaises(Thrown) as cm:
			links.guard_change_order_cancel(FakeDocument(name="CO-5", schedule_of_values="SOV-1"))
		self.assertIn("PAY-1", str(cm.exception))
		line_change_order("CO-6", [{"action": "Change", "line_key": "k002", "amount": -100}], number=6)
		links.guard_change_order_cancel(FakeDocument(name="CO-6", schedule_of_values="SOV-1"))  # counted nowhere

	def test_an_application_stored_before_the_list_counts_its_change_order_rows(self):
		sov = locked_schedule()
		sov.append("lines", {"item_no": "CO-01", "description": "Change order 1", "change_order": "CO-1"})
		resave(sov)
		pa1 = application("PAY-1", period_to="2026-11-30")
		pct(pa1, "k001", 10)
		certify(pa1)
		pa1.change_orders_on = None  # certified before v1.909.0
		pa2 = application("PAY-2", period_to="2026-12-31")
		self.assertEqual((pa2.co_previous_additions, pa2.co_this_month_additions), (1500.0, 0.0))


if __name__ == "__main__":
	unittest.main()
