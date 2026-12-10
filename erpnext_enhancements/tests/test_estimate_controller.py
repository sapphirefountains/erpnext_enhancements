"""Bench-free tests for the Estimate controller (``estimating/doctype/estimate/estimate.py``).

Runs the real controller against a small ``frappe`` stub installed in ``setUpModule``, so it has its
own CI step. What it holds:

* a new estimate copies the default rate card, but never over rates already typed on it;
* a phase row is added for every phase a line uses, and for the phase it nests under (120 -> 100),
  in number order, with the usual label;
* a bad override names its row; ``" 5 % "`` is stored as ``"5"``; a blank stays blank (inherit);
* a cost code outside the catalog, or a computed one (FEE), is refused; a cost type follows its code
  when the line has none;
* a Fountain Cost Codes activity code is stored as three-digit text (0 -> "000"), a blank stays blank,
  and 970 Rework or a code off the list is refused (choice C1-B); the code never fills the activity here;
* every line, phase and total the server stores is the engine's number;
* a superseded revision refuses an edit, and so does a decided change order request;
* the custom-line review is the server's on every save, behind Estimating Settings (2026-12-10).

Run: python -m unittest erpnext_enhancements.tests.test_estimate_controller -v
"""

import importlib
import sys
import types
import unittest


class Thrown(Exception):
	pass


class Row(dict):
	"""A child row: attribute and dict access, like a frappe Document's child."""

	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value

	def set(self, key, value):
		self[key] = value

	def as_dict(self):
		return dict(self)

	def db_update(self):
		WRITES.append(("row", dict(self)))


WRITES = []


class FakeDocument:
	def __init__(self, **fields):
		self.__dict__["_fields"] = {}
		self.flags = types.SimpleNamespace(from_revision=False)
		for k, v in fields.items():
			setattr(self, k, v)

	def __getattr__(self, key):
		return self.__dict__["_fields"].get(key)

	def __setattr__(self, key, value):
		if key == "flags":
			self.__dict__["flags"] = value
			return
		if key in ("lines", "phases"):
			value = [v if isinstance(v, Row) else Row(v) for v in value]
			for i, v in enumerate(value, start=1):
				v.setdefault("idx", i)
		self.__dict__["_fields"][key] = value

	def get(self, key, default=None):
		value = self.__dict__["_fields"].get(key)
		return default if value is None else value

	def set(self, key, value):
		setattr(self, key, value)

	def db_update(self):
		WRITES.append(("doc", dict(self.__dict__["_fields"])))

	def append(self, table, row):
		rows = self.get(table) or []
		row = Row(row)
		row["idx"] = len(rows) + 1
		rows.append(row)
		self.__dict__["_fields"][table] = rows
		return row

	def is_new(self):
		return not self.name

	def get_doc_before_save(self):
		return self.__dict__.get("_before_doc")

	def has_value_changed(self, key):
		# Like Document: against the stored copy, and True when there is none.
		before = self.__dict__.get("_before")
		return True if before is None else before.get(key) != self.get(key)

	def add_comment(self, comment_type, text):
		WRITES.append(("comment", comment_type, text))


RATE_CARD = {
	"labor_rate": 50,
	"tax_pct": 7.25,
	"markup_material": 15,
	"markup_equipment": 15,
	"labor_burden_factor": 1.3,
	"markup_subcontract": 10,
	"markup_expense": 0,
	"contingency_pct": 5,
	"insurance_factor": 1.06,
	"fee_pct": 12,
	"commission_pct": 10,
}
STORED_STATUS = {}
SINGLES = {}
CATALOG_ROWS = []
USERS = []
QUERIES = []
NOTICES = []
ERRORS = []


def setUpModule():
	frappe = types.ModuleType("frappe")
	frappe._ = lambda s: s
	frappe.bold = lambda s: s

	def throw(msg, *a, **k):
		raise Thrown(msg)

	frappe.throw = throw
	frappe.session = types.SimpleNamespace(user="estimator@example.com")
	frappe.defaults = types.SimpleNamespace(get_user_default=lambda key: "Example Co")

	class DB:
		def get_value(self, doctype, filters, field=None, **kw):
			if doctype == "Estimate Rate Card":
				return "Standard"
			if doctype == "Estimate":
				return STORED_STATUS.get(filters)
			return None

		def exists(self, doctype, name=None):
			return doctype == "Estimate Rate Card" and name == "Standard"

		def get_single_value(self, doctype, field=None):
			if doctype == "Global Defaults":
				return "Example Co"
			return SINGLES.get((doctype, field))

		def sql(self, query, values=None, as_dict=False, **k):
			QUERIES.append(query)
			if "tabEstimate Template Line" in query:
				return [tuple(r) for r in CATALOG_ROWS]
			if "tabHas Role" in query:
				return [Row(u) for u in USERS if u["role"] in values["roles"]]
			raise AssertionError(query)

	frappe.db = DB()
	frappe.has_permission = lambda doctype, ptype="read", user=None, **k: user != "no-estimates@example.com"
	frappe.get_traceback = lambda: "traceback"
	frappe.log_error = lambda title=None, message=None, **k: ERRORS.append(title)

	def enqueue_create_notification(users, doc):
		if doc.get("subject") == "boom":
			raise RuntimeError("queue down")
		NOTICES.append((users, doc))

	notification_log = types.ModuleType("frappe.desk.doctype.notification_log.notification_log")
	notification_log.enqueue_create_notification = enqueue_create_notification
	for name in ("frappe.desk", "frappe.desk.doctype", "frappe.desk.doctype.notification_log"):
		sys.modules[name] = types.ModuleType(name)
	sys.modules["frappe.desk.doctype.notification_log.notification_log"] = notification_log
	frappe.get_cached_doc = lambda doctype, name: Row(RATE_CARD)
	utils = types.ModuleType("frappe.utils")
	utils.escape_html = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
	frappe.utils = utils
	sys.modules["frappe.utils"] = utils

	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = FakeDocument
	frappe.model = model
	model.document = document
	sys.modules["frappe"] = frappe
	sys.modules["frappe.model"] = model
	sys.modules["frappe.model.document"] = document
	global estimate
	# The settings module first: it binds frappe at import, and another suite may have imported it with its own stub.
	importlib.reload(importlib.import_module("erpnext_enhancements.estimating.doctype.estimating_settings.estimating_settings"))
	estimate = importlib.import_module("erpnext_enhancements.estimating.doctype.estimate.estimate")
	importlib.reload(estimate)


def tearDownModule():
	for name in (
		"frappe",
		"frappe.model",
		"frappe.model.document",
		"frappe.utils",
		"frappe.desk",
		"frappe.desk.doctype",
		"frappe.desk.doctype.notification_log",
		"frappe.desk.doctype.notification_log.notification_log",
	):
		sys.modules.pop(name, None)


def new_estimate(lines, phases=(), **fields):
	doc = estimate.Estimate(title="Example water wall", **fields)
	doc.lines = [dict(line) for line in lines]
	doc.phases = [dict(p) for p in phases]
	return doc


class TestLaborBurdenPatch(unittest.TestCase):
	"""patches/estimate_labor_burden: a stored labor markup moves to the burden, the price stays, and an
	estimate whose total would move is left alone. Made-up numbers."""

	def setUp(self):
		WRITES.clear()
		self.frappe = sys.modules["frappe"]
		self.saved = {k: getattr(self.frappe, k, None) for k in ("get_all", "get_doc", "log_error", "get_traceback")}
		self.db_saved = {
			k: getattr(self.frappe.db, k, None) for k in ("set_value", "table_exists", "has_column", "commit", "rollback", "exists", "get_global", "set_global")
		}
		self.cards = {"Standard": {"name": "Standard", "markup_labor": 35, "labor_burden_pct": 0}}
		self.docs = {}
		self.errors = []
		fr, db = self.frappe, self.frappe.db

		def get_all(doctype, fields=None, filters=None, pluck=None, **k):
			if doctype == "Estimate Rate Card":
				return [Row(r) for r in self.cards.values() if r["markup_labor"]]
			if doctype == "Estimate Line":
				self.assertEqual(filters["markup_override"], ("is", "set"))
				return [
					n
					for n, d in self.docs.items()
					for l in d.lines
					if l.cost_type == "Labor" and str(l.get("markup_override") or "").strip()
				]
			names = [n for n, d in self.docs.items() if d.markup_labor]
			return names if pluck else [Row(name=n) for n in names]

		def set_value(doctype, name, values, update_modified=True):
			self.assertFalse(update_modified)
			self.cards[name].update(values)

		fr.get_all = get_all
		fr.get_doc = lambda doctype, name: self.docs[name]
		fr.log_error = lambda title=None, message=None, **k: self.errors.append(title)
		fr.get_traceback = lambda: "traceback"
		db.set_value = set_value
		db.table_exists = lambda doctype: True
		db.has_column = lambda doctype, column: True
		self.log = []
		db.commit = lambda: self.log.append("commit")
		db.rollback = lambda: self.log.append("rollback")
		fr.log_error = lambda title=None, message=None, **k: (self.errors.append(title), self.log.append("error"))
		self.patch = importlib.reload(importlib.import_module("erpnext_enhancements.patches.estimate_labor_burden"))
		importlib.reload(importlib.import_module("erpnext_enhancements.estimating.seed"))

	def tearDown(self):
		for k, v in self.saved.items():
			setattr(self.frappe, k, v)
		for k, v in self.db_saved.items():
			setattr(self.frappe.db, k, v)

	def stored(self, name, lines, **rates):
		"""An estimate priced and stored the way it was before v1.891.0: labor marked up, no burden."""
		from erpnext_enhancements.estimating import estimate_math as em

		card = dict(RATE_CARD, markup_labor=35, labor_burden_pct=0, labor_burden_factor=0, **rates)
		doc = new_estimate(lines, **card)
		doc.validate()
		# The old engine's labor markup: each labor line priced at markup_pct=35 and no burden.
		add_ons = {f"{n}_pct": card[f"{n}_pct"] for n in ("contingency", "fee", "commission")}
		add_ons["insurance_pct"] = em.factor_pct(card["insurance_factor"])
		for line in doc.lines:
			if line.cost_type == "Labor" and line.unit_cost:
				r = em.price_line(line.qty, line.unit_cost, "Labor", markup_pct=35, **add_ons)
				for k in ("cost_amount", "markup_amount", "amount"):
					line[k] = r[k]
				line["burden_amount"] = 0
		for phase in doc.phases:
			phase["amount"] = round(
				sum(l.amount or 0 for l in doc.lines if phase.phase_number in em.phase_chain(l.phase_number)), 2
			)
		doc.total_amount = round(sum(l.amount or 0 for l in doc.lines), 2)
		doc.total_cost = round(sum(l.cost_amount or 0 for l in doc.lines), 2)
		doc.margin_amount = round(doc.total_amount - doc.total_cost, 2)
		self.docs[name] = doc
		return doc

	LINES = [
		{"phase_number": 300, "description": "Rough-in labor", "cost_type": "Labor", "cost_code": "LAB-DIRECT", "qty": 37, "unit_cost": 85},
		{"phase_number": 300, "description": "Rough piping", "cost_type": "Material", "cost_code": "22 5213.13", "qty": 120, "unit_cost": 5.91},
		{"phase_number": 700, "description": "Owner training", "cost_type": "Labor", "cost_code": "LAB-DIRECT", "qty": 6.5, "unit_cost": 85},
	]

	def test_rate_card_and_estimate_move_and_the_total_stays(self):
		doc = self.stored("EST-1", self.LINES)
		total, cost = doc.total_amount, doc.total_cost
		labor_markup = sum(l.markup_amount for l in doc.lines if l.cost_type == "Labor")
		self.patch.execute()
		self.assertEqual(self.cards["Standard"], {"name": "Standard", "markup_labor": 0, "labor_burden_pct": 35})
		self.assertEqual((doc.labor_burden_pct, doc.labor_burden_factor, doc.markup_labor), (35, 1.35, 0))
		self.assertEqual(doc.total_amount, total, "the price is unchanged")
		self.assertEqual(doc.total_cost, round(cost + labor_markup, 2), "the old markup is now cost")
		self.assertEqual(sum(l.burden_amount for l in doc.lines), labor_markup)
		self.assertEqual([w[0] for w in WRITES], ["doc", "row", "row", "row", "row", "row", "comment"])
		comment = WRITES[-1]
		self.assertEqual(comment[1], "Info")
		self.assertIn("Labor markup 35% moved to Labor Burden 35%", comment[2])
		self.assertIn(f"The total, {total}", comment[2])
		self.assertEqual(self.errors, [])
		WRITES.clear()
		self.patch.execute()  # safe twice: nothing left to move
		self.assertEqual(WRITES, [])

	def test_a_labor_markup_override_is_left_alone_and_named_whatever_the_labor_markup(self):
		# One with the estimate's labor markup, one with none: the override's percent was in both prices.
		for name in ("EST-2", "EST-3"):
			doc = self.stored(name, self.LINES)
			doc.lines[0]["markup_override"] = "45"  # stored before v1.891.0, when labor still took one
		self.docs["EST-3"].markup_labor = 0
		self.patch.execute()
		self.assertEqual(WRITES, [], "nothing on either is written")
		self.assertEqual(
			self.errors,
			["Estimating: labor markup override on EST-2", "Estimating: labor markup override on EST-3"],
		)
		self.assertEqual(self.docs["EST-2"].markup_labor, 35, "the markup was not moved either")

	def test_a_line_amount_that_would_move_is_caught_even_when_the_total_does_not(self):
		doc = self.stored("EST-4", self.LINES)
		# two stored line amounts that cancel to the cent: the total matches, the lines do not
		doc.lines[0]["amount"] = round(doc.lines[0]["amount"] + 50, 2)
		doc.lines[2]["amount"] = round(doc.lines[2]["amount"] - 50, 2)
		self.patch.execute()
		self.assertEqual(WRITES, [])
		self.assertEqual(self.errors, ["Estimating: labor burden not moved on EST-4"])

	def test_a_failure_commits_its_error_log_before_the_next_estimate(self):
		self.stored("EST-5", self.LINES)
		self.docs["EST-5"].__dict__["price"] = lambda: 1 / 0
		self.patch.execute()
		self.assertEqual(self.errors, ["Estimating: labor burden on EST-5"])
		i = self.log.index("error")
		self.assertEqual(self.log[i - 1 : i + 2], ["rollback", "error", "commit"])


class TestEstimateController(unittest.TestCase):
	def test_new_estimate_copies_the_default_rate_card(self):
		doc = new_estimate([])
		doc.before_insert()
		self.assertEqual(doc.rate_card, "Standard")
		self.assertEqual(doc.fee_pct, 12)
		self.assertEqual(doc.labor_rate, 50)

	def test_typed_rates_are_kept(self):
		doc = new_estimate([], fee_pct=20)
		doc.before_insert()
		self.assertEqual(doc.fee_pct, 20)
		self.assertIsNone(doc.markup_material)

	def test_phases_are_added_with_parents_in_order(self):
		doc = new_estimate(
			[
				{
					"phase_number": 500,
					"description": "Pumps",
					"cost_type": "Equipment",
					"cost_code": "22 5216",
					"qty": 1,
					"unit_cost": 100,
				},
				{
					"phase_number": 120,
					"description": "Schematic design",
					"cost_type": "Labor",
					"qty": 10,
					"unit_cost": 90,
				},
			],
			phases=[{"phase_number": 500, "label": "Equipment vault"}],
		)
		doc.before_insert()
		doc.validate()
		self.assertEqual([p.phase_number for p in doc.phases], [100, 120, 500])
		self.assertEqual(
			[p.label for p in doc.phases], ["Design and planning", "Schematic design", "Equipment vault"]
		)
		self.assertEqual(doc.phases[0].amount, doc.phases[1].amount)
		self.assertEqual(doc.company, "Example Co")

	def test_pricing_is_the_engines(self):
		from erpnext_enhancements.estimating import estimate_math as em

		lines = [
			{
				"phase_number": 300,
				"description": "Rough piping",
				"cost_type": "Material",
				"cost_code": "22 5213.13",
				"qty": 120,
				"unit_cost": 5.91,
			},
			{
				"phase_number": 300,
				"description": "Rough-in labor",
				"cost_type": "Labor",
				"cost_code": "LAB-DIRECT",
				"qty": 40,
				"unit_cost": 50,
				"fee_override": " 20 % ",
			},
			{
				"phase_number": 700,
				"description": "Tile",
				"cost_type": "Subcontract",
				"qty": 1,
				"unit_cost": 999,
				"by_others": 1,
			},
			{
				"phase_number": 700,
				"description": "Basin rocks",
				"cost_type": "Material",
				"qty": 1,
				"sheet_price": 2000,
				"basis": "Allowance",
			},
		]
		doc = new_estimate(lines)
		doc.before_insert()
		doc.validate()
		self.assertEqual(doc.lines[1].fee_override, "20")
		self.assertEqual(doc.lines[0].amount, 1075.9)
		self.assertEqual(doc.lines[1].fee_pct, 20)
		# The rate card's labor burden (1.30, 30% added) is copied and stored on the labor line, as cost.
		self.assertEqual(doc.labor_burden_factor, 1.3)
		self.assertEqual((doc.lines[1].burden_pct, doc.lines[1].burden_amount), (30, 600))
		self.assertEqual(doc.lines[1].cost_amount, 2600)
		self.assertEqual(doc.lines[1].markup_amount, 0)
		self.assertEqual(doc.lines[2].amount, 0)
		self.assertEqual(doc.lines[3].needs_cost, 1)
		expect = em.price_estimate(
			RATE_CARD,
			[{"phase_number": 300}, {"phase_number": 700}],
			[dict(l, fee_override="20" if i == 1 else "") for i, l in enumerate(lines)],
		)
		self.assertEqual(doc.total_amount, expect["totals"]["amount"])
		self.assertEqual(doc.total_cost, expect["totals"]["cost_amount"])
		self.assertEqual(doc.missing_cost_count, 1)
		self.assertEqual(doc.missing_code_count, 1)  # the allowance line; by-others is not counted
		self.assertEqual(doc.allowance_count, 1)
		self.assertEqual(doc.prepared_by, "estimator@example.com")

	def test_a_labor_lines_hidden_markup_override_is_blanked(self):
		lines = [
			{"phase_number": 300, "description": "Labor", "cost_type": "Labor", "qty": 1, "unit_cost": 85, "markup_override": "4 5"},
			{"phase_number": 300, "description": "Pipe", "cost_type": "Material", "qty": 1, "unit_cost": 10, "markup_override": "20"},
		]
		doc = new_estimate(lines, **RATE_CARD)
		doc.validate()  # a malformed leftover on the labor line does not refuse the save
		self.assertEqual([l.markup_override for l in doc.lines], ["", "20"])

	def test_bad_override_names_its_row(self):
		doc = new_estimate(
			[
				{
					"phase_number": 300,
					"description": "Pipe",
					"cost_type": "Material",
					"qty": 1,
					"unit_cost": 1,
					"markup_override": "lots",
				}
			]
		)
		with self.assertRaises(Thrown) as ctx:
			doc.validate()
		self.assertIn("Line 1", str(ctx.exception))

	def test_a_missing_rate_card_is_named(self):
		doc = new_estimate([], rate_card="Nope")
		with self.assertRaises(Thrown) as ctx:
			doc.before_insert()
		self.assertIn("Nope", str(ctx.exception))

	def test_typed_text_in_errors_is_escaped(self):
		doc = new_estimate(
			[
				{
					"phase_number": 300,
					"description": "<img src=x>",
					"cost_type": "Material",
					"cost_code": "22 5214",
					"qty": 1,
				}
			]
		)
		with self.assertRaises(Thrown) as ctx:
			doc.validate()
		self.assertIn("&lt;img src=x&gt;", str(ctx.exception))

	def test_codes_are_checked(self):
		for code, words in (("22 5214", "not in the cost code catalog"), ("FEE", "computed")):
			doc = new_estimate(
				[
					{
						"phase_number": 300,
						"description": "Thing",
						"cost_type": "Material",
						"cost_code": code,
						"qty": 1,
					}
				]
			)
			with self.assertRaises(Thrown) as ctx:
				doc.validate()
			self.assertIn(words, str(ctx.exception))

	def test_activity_codes_are_normalized_and_checked(self):
		doc = new_estimate(
			[
				{"phase_number": 500, "description": "Pump", "cost_type": "Equipment", "cost_code": "22 5216", "activity_code": " 600 ", "qty": 1},
				{"phase_number": 100, "description": "Coordination", "cost_type": "Labor", "cost_code": "LAB-PM", "activity_code": "0", "qty": 1},
				{"phase_number": 100, "description": "Design", "cost_type": "Labor", "cost_code": "LAB-DESIGN", "activity_code": 100, "qty": 1},
				{"phase_number": 500, "description": "Blank", "cost_type": "Material", "cost_code": "22 5216", "qty": 1},
			]
		)
		doc.validate()
		self.assertEqual([line.activity_code for line in doc.lines[:3]], ["600", "000", "100"])
		self.assertFalse(doc.lines[3].activity_code, "a blank is allowed (D4), and the code never fills it on save")
		for code, words in (("970", "970 Rework is job cost only"), ("6000", "not an activity code"), ("50", "050 is not an activity code")):
			doc = new_estimate(
				[{"phase_number": 500, "description": "Thing", "cost_type": "Material", "cost_code": "", "activity_code": code, "qty": 1}]
			)
			with self.assertRaises(Thrown) as ctx:
				doc.validate()
			self.assertIn(words, str(ctx.exception))

	def test_cost_type_follows_the_code_when_blank(self):
		doc = new_estimate(
			[
				{
					"phase_number": 500,
					"description": "Pump",
					"cost_type": "",
					"cost_code": " 22 5216 ",
					"qty": 1,
				}
			]
		)
		doc.validate()
		self.assertEqual(doc.lines[0].cost_code, "22 5216")
		self.assertEqual(doc.lines[0].cost_type, "Equipment")

	def test_negative_numbers_are_refused(self):
		doc = new_estimate(
			[
				{
					"phase_number": 300,
					"description": "Credit",
					"cost_type": "Material",
					"qty": 1,
					"unit_cost": -5,
				}
			]
		)
		with self.assertRaises(Thrown):
			doc.validate()

	def test_superseded_revision_is_read_only(self):
		doc = new_estimate([], name="EST-26-0001")
		STORED_STATUS["EST-26-0001"] = "Superseded"
		try:
			with self.assertRaises(Thrown):
				doc.validate()
		finally:
			STORED_STATUS.clear()

	def test_event_with_no_phases_gets_none(self):
		doc = new_estimate(
			[
				{
					"phase_number": 0,
					"description": "Fountain rental",
					"cost_type": "Equipment",
					"qty": 2,
					"unit_cost": 100,
				}
			]
		)
		doc.before_insert()
		doc.validate()
		self.assertEqual(doc.phases, [])
		self.assertGreater(doc.total_amount, 200)

	def test_job_kind_follows_the_ticked_value_streams(self):
		doc = new_estimate([], stream_design=1, stream_build=1, job_kind="Build")
		doc.validate()
		self.assertEqual(doc.job_kind, "Design-Build")
		doc = new_estimate([], stream_rental=1)
		doc.validate()
		self.assertEqual(doc.job_kind, "Rental")
		# an estimate made before value streams, with none ticked, keeps the kind it has
		doc = new_estimate([], job_kind="Custom Panel")
		doc.validate()
		self.assertEqual(doc.job_kind, "Custom Panel")

	def test_unticking_the_last_stream_clears_the_job_kind(self):
		# Product ticked and saved, then unticked: a hidden "Product" would still add sales tax.
		doc = new_estimate([], name="EST-26-0099", job_kind="Product", stream_product=0)
		doc.__dict__["_before"] = {"stream_product": 1, "job_kind": "Product"}
		doc.validate()
		self.assertEqual(doc.job_kind, "")
		# a saved estimate whose ticks did not change keeps its kind
		doc = new_estimate([], name="EST-26-0098", job_kind="Custom Panel")
		doc.__dict__["_before"] = {"job_kind": "Custom Panel"}
		doc.validate()
		self.assertEqual(doc.job_kind, "Custom Panel")


class TestDecidedChangeOrderRequest(unittest.TestCase):
	"""A change order request marked Approved or Not Approved stays as it was decided (the 2026-12-10 meeting)."""

	def tearDown(self):
		STORED_STATUS.clear()

	def test_a_decided_request_refuses_an_edit(self):
		for status, words in (("Approved", "Change Order"), ("Not Approved", "new revision")):
			STORED_STATUS["EST-26-0011"] = status
			doc = new_estimate([], name="EST-26-0011", project="PRJ-1")
			with self.assertRaises(Thrown) as ctx:
				doc.validate()
			self.assertIn(words, str(ctx.exception))

	def test_the_revision_step_and_an_open_request_still_save(self):
		STORED_STATUS["EST-26-0012"] = "Not Approved"
		doc = new_estimate([], name="EST-26-0012", project="PRJ-1")
		doc.flags.from_revision = True
		doc.validate()
		for status in ("Draft", "Issued"):
			STORED_STATUS["EST-26-0013"] = status
			new_estimate([], name="EST-26-0013", project="PRJ-1").validate()


class TestTheDemoSave(unittest.TestCase):
	"""The 2026-12-10 demo: "Internal Server Error" while a line ("Electrical connection", no cost yet) was added
	to an Issued estimate with unsaved rate changes. The save itself is sound, which this holds: the text
	Desk showed is its message for an HTTP 502 (frappe v16.63 request.js), the bench restarting under the
	deploy that ran then, not an exception here. Made-up numbers on the demo's shape."""

	def tearDown(self):
		STORED_STATUS.clear()
		SINGLES.clear()

	def demo(self):
		STORED_STATUS["EST-26-0101"] = "Issued"
		doc = new_estimate(
			[
				{"phase_number": 500, "description": "Control panel enclosure", "cost_type": "Material", "cost_code": "26 2716", "qty": 1, "unit_cost": 1800},
				{"phase_number": 500, "description": "Electrical connection", "cost_type": "Material", "qty": 1},
			],
			phases=[{"phase_number": 500, "label": "Electrical and controls"}],
			name="EST-26-0101",
			project="PRJ-1",
			**dict(RATE_CARD, markup_material=22, fee_pct=14),
		)
		return doc

	def test_a_line_with_no_cost_on_an_issued_estimate_saves_and_is_counted(self):
		doc = self.demo()
		doc.validate()
		line = doc.lines[1]
		self.assertEqual((line.needs_cost, line.amount), (1, 0))
		self.assertEqual(doc.missing_cost_count, 1)
		self.assertEqual(doc.phases[0].label, "Electrical and controls", "a renamed phase keeps its name")
		self.assertGreater(doc.total_amount, 1800)

	def test_with_the_review_on_it_is_flagged_and_still_saves(self):
		SINGLES[("Estimating Settings", "custom_line_review")] = 1
		CATALOG_ROWS[:] = [("Control panel enclosure",)]
		doc = self.demo()
		doc.validate()
		self.assertEqual([l.review_status for l in doc.lines], ["", "Needs Review"])


class TestCustomLineReviewOnSave(unittest.TestCase):
	"""Estimate.set_review_status and notify_reviewers (the 2026-12-10 meeting): a typed line in no template
	waits for Finance or a project manager, behind Estimating Settings, off by default."""

	REVIEW = ("Estimating Settings", "custom_line_review")
	NOTICE = ("Estimating Settings", "custom_line_notice")

	def setUp(self):
		for store in (SINGLES, QUERIES, NOTICES, ERRORS, USERS):
			store.clear()
		CATALOG_ROWS[:] = [("Fountain pumps",), ("Control panel enclosure",)]

	def line(self, description, **fields):
		return dict(phase_number=500, description=description, cost_type="Material", qty=1, unit_cost=10, **fields)

	def test_off_reads_nothing_and_ignores_what_the_browser_sent(self):
		doc = new_estimate([self.line("Electrical connection", review_status="Approved One-off", reviewed_by="me@example.com")])
		doc.validate()
		self.assertEqual((doc.lines[0].review_status, doc.lines[0].reviewed_by), ("", None))
		self.assertEqual(QUERIES, [], "no catalog read while the review is off and nothing was ever reviewed")
		self.assertEqual(doc._flagged, [])

	def test_on_flags_custom_lines_only(self):
		SINGLES[self.REVIEW] = 1
		doc = new_estimate([self.line("Fountain pumps"), self.line("Electrical connection")])
		doc.validate()
		self.assertEqual([l.review_status for l in doc.lines], ["", "Needs Review"])
		self.assertEqual([l.description for l in doc._flagged], ["Electrical connection"])

	def test_a_stored_approval_is_kept_and_a_changed_description_is_reviewed_again(self):
		SINGLES[self.REVIEW] = 1
		approved = dict(review_status="Approved One-off", reviewed_by="finance@example.com", reviewed_on="2026-12-10")
		doc = new_estimate(
			[
				self.line("Electrical connection", name="row-1", review_status="Needs Review"),
				self.line("Lighting connection", name="row-2"),
			],
			name="EST-26-0009",
		)
		doc.__dict__["_before_doc"] = new_estimate(
			[self.line("Electrical connection", name="row-1", **approved), self.line("Lighting tie-in", name="row-2", **approved)]
		)
		doc.validate()
		row1, row2 = doc.lines
		self.assertEqual((row1.review_status, row1.reviewed_by, row1.reviewed_on), ("Approved One-off", "finance@example.com", "2026-12-10"))
		self.assertEqual((row2.review_status, row2.reviewed_by, row2.reviewed_on), ("Needs Review", None, None))
		self.assertEqual([l.name for l in doc._flagged], ["row-2"])

	def test_a_review_kept_while_the_switch_is_off(self):
		approved = dict(review_status="Added to Catalog", reviewed_by="finance@example.com", reviewed_on="2026-12-10")
		doc = new_estimate([self.line("Fountain pumps", name="row-1")], name="EST-26-0014")
		doc.__dict__["_before_doc"] = new_estimate([self.line("Fountain pumps", name="row-1", **approved)])
		doc.validate()
		self.assertEqual(doc.lines[0].review_status, "Added to Catalog")
		self.assertEqual(len(QUERIES), 1, "a reviewed line is worth one catalog read")

	def test_a_new_revision_keeps_the_old_reviews_and_flags_nothing_new(self):
		SINGLES[self.REVIEW] = 1
		doc = new_estimate(
			[
				self.line("Electrical connection", review_status="Approved One-off", reviewed_by="finance@example.com"),
				self.line("Lighting connection", review_status="Needs Review"),
			]
		)
		doc.flags.review_copied = True
		doc.validate()
		self.assertEqual([l.review_status for l in doc.lines], ["Approved One-off", "Needs Review"])
		self.assertEqual(doc.lines[0].reviewed_by, "finance@example.com")
		self.assertEqual(doc._flagged, [], "already waiting on the old revision: no second notice")

	def test_the_notice_goes_to_reviewers_who_can_open_estimates_and_is_escaped(self):
		SINGLES[self.REVIEW] = SINGLES[self.NOTICE] = 1
		USERS[:] = [
			{"name": "finance@example.com", "email": "finance@example.com", "role": "Finance Team"},
			{"name": "no-estimates@example.com", "email": "no-estimates@example.com", "role": "Projects Manager"},
			{"name": "sales@example.com", "email": "sales@example.com", "role": "Sales User"},
		]
		doc = new_estimate([self.line("<b>Electrical</b> connection")], name="EST-26-0010")
		doc.title = "Pond & pump"
		doc.validate()
		doc.on_update()
		(users, notice), = NOTICES
		self.assertEqual(users, ["finance@example.com"])
		self.assertEqual((notice["type"], notice["document_type"], notice["document_name"]), ("Alert", "Estimate", "EST-26-0010"))
		self.assertIn("Pond &amp; pump", notice["subject"])
		self.assertIn("&lt;b&gt;Electrical&lt;/b&gt; connection", notice["subject"])

	def test_no_notice_while_its_switch_is_off_and_a_failure_never_fails_the_save(self):
		SINGLES[self.REVIEW] = 1
		USERS[:] = [{"name": "finance@example.com", "email": "finance@example.com", "role": "Finance Team"}]
		doc = new_estimate([self.line("Electrical connection")], name="EST-26-0015")
		doc.validate()
		doc.on_update()
		self.assertEqual(NOTICES, [])
		SINGLES[self.NOTICE] = 1
		doc.title = "x"
		sys.modules["frappe.desk.doctype.notification_log.notification_log"].enqueue_create_notification = (
			lambda users, notice: (_ for _ in ()).throw(RuntimeError("queue down"))
		)
		try:
			doc.on_update()
		finally:
			sys.modules["frappe.desk.doctype.notification_log.notification_log"].enqueue_create_notification = (
				lambda users, notice: NOTICES.append((users, notice))
			)
		self.assertEqual(ERRORS, ["Estimating: custom line notice not sent"])


META = types.SimpleNamespace(get_label=lambda field: field.replace("_", " ").title())


class TestOpportunityOrProjectAndMultipliers(unittest.TestCase):
	"""The 2026-12-09 meeting: an opportunity or a project, never both; the burden and insurance are multipliers."""

	def test_a_new_estimate_with_both_links_is_refused(self):
		doc = new_estimate([], opportunity="CRM-OPP-1", project="PRJ-1")
		with self.assertRaises(Thrown) as ctx:
			doc.validate()
		self.assertIn("not both", str(ctx.exception))
		for links in ({"opportunity": "CRM-OPP-1"}, {"project": "PRJ-1"}, {}):
			new_estimate([], **links).validate()

	def test_an_older_estimate_with_both_saves_until_a_link_changes(self):
		doc = new_estimate([], name="EST-26-0001", opportunity="CRM-OPP-1", project="PRJ-1")
		doc.__dict__["_before"] = {"opportunity": "CRM-OPP-1", "project": "PRJ-1"}
		doc.validate()  # untouched links: it saves as it is
		doc.project = "PRJ-2"
		with self.assertRaises(Thrown):
			doc.validate()
		doc.opportunity = ""
		doc.validate()  # clearing one is how it gets out
		# its New Revision keeps the two links it was copied with
		doc = new_estimate([], opportunity="CRM-OPP-1", project="PRJ-1")
		doc.flags.links_copied = True
		doc.validate()

	def test_a_multiplier_outside_its_band_is_refused(self):
		# labor burden 1 to 3; insurance 1 to 1.25, so a percent typed there (2, 3) cannot pass (review of A4)
		for burden, insurance in ((0, 0), (None, None), (1, 1), (1.6, 1.06), (3, 1.25)):
			new_estimate([], labor_burden_factor=burden, insurance_factor=insurance, meta=META).validate()
		for field, value in (
			("labor_burden_factor", 40),
			("labor_burden_factor", 3.5),
			("insurance_factor", 0.5),
			("insurance_factor", 2),
			("insurance_factor", 1.3),
		):
			with self.assertRaises(Thrown) as ctx:
				new_estimate([], meta=META, **{field: value}).validate()
			self.assertIn("multiplier", str(ctx.exception))
		with self.assertRaises(Thrown) as ctx:
			new_estimate([], meta=META, insurance_factor=2).validate()
		self.assertIn("type 1.02 for 2%", str(ctx.exception))

	def test_an_insurance_override_is_a_multiplier(self):
		line = {"phase_number": 300, "description": "Pipe", "cost_type": "Material", "qty": 1, "unit_cost": 100}
		doc = new_estimate([dict(line, insurance_override=" 1.05 ")], [{"phase_number": 300, "insurance_override": "1"}])
		doc.validate()
		self.assertEqual(doc.lines[0].insurance_override, "1.05")
		self.assertEqual((doc.lines[0].insurance_pct, doc.lines[0].insurance_amount), (5.0, 5.0))
		for bad in ("7", "0.9", "2", "3", "1.3"):
			with self.assertRaises(Thrown) as ctx:
				new_estimate([dict(line, insurance_override=bad)]).validate()
			self.assertIn("Insurance is a multiplier", str(ctx.exception))
		# a percent sign is refused outright, with the multiplier to type instead (review of A4)
		with self.assertRaises(Thrown) as ctx:
			new_estimate([dict(line, insurance_override="2%")]).validate()
		self.assertIn("2% is a percent", str(ctx.exception))
		self.assertIn("type 1.02 for 2%", str(ctx.exception))
		# "0" means none, stored as "1", never refused (review of A4)
		doc = new_estimate([dict(line, insurance_override="0")])
		doc.validate()
		self.assertEqual((doc.lines[0].insurance_override, doc.lines[0].insurance_amount), ("1", 0))
		# the other overrides stay percents
		doc = new_estimate([dict(line, fee_override="7")])
		doc.validate()
		self.assertEqual(doc.lines[0].fee_pct, 7)

	def test_the_rate_card_refuses_a_multiplier_outside_its_band_escaped(self):
		# re-review of A4: the rate card's message is escaped like the estimate's
		card_mod = importlib.reload(
			importlib.import_module("erpnext_enhancements.estimating.doctype.estimate_rate_card.estimate_rate_card")
		)
		card = card_mod.EstimateRateCard(insurance_factor=2, labor_rate=90)
		card.__dict__["meta"] = types.SimpleNamespace(get_label=lambda field: "<i>Insurance</i>")
		with self.assertRaises(Thrown) as ctx:
			card.validate()
		self.assertIn("&lt;i&gt;Insurance&lt;/i&gt;: 2 is outside the band", str(ctx.exception))
		card = card_mod.EstimateRateCard(insurance_factor=1.06, labor_burden_factor=1.6, labor_rate=90)
		card.__dict__["meta"] = META
		card.validate()

	def test_a_burden_of_one_is_no_rate_so_the_card_is_still_copied(self):
		doc = new_estimate([], labor_burden_factor=1, insurance_factor=1)
		doc.before_insert()
		self.assertEqual((doc.labor_burden_factor, doc.fee_pct), (1.3, 12))


class TestRateMultipliersPatch(unittest.TestCase):
	"""patches/estimate_rate_multipliers: percents become multipliers, every price stays. Made-up numbers."""

	LINES = [
		{"phase_number": 300, "description": "Rough-in labor", "cost_type": "Labor", "cost_code": "LAB-DIRECT", "qty": 37, "unit_cost": 85},
		{"phase_number": 300, "description": "Rough piping", "cost_type": "Material", "cost_code": "22 5213.13", "qty": 120, "unit_cost": 5.91},
		{"phase_number": 500, "description": "Pump", "cost_type": "Equipment", "cost_code": "22 5216", "qty": 1, "unit_cost": 4200},
	]

	def setUp(self):
		WRITES.clear()
		self.frappe = sys.modules["frappe"]
		self.saved = {k: getattr(self.frappe, k, None) for k in ("get_all", "get_doc", "log_error", "get_traceback")}
		self.db_saved = {
			k: getattr(self.frappe.db, k, None) for k in ("set_value", "table_exists", "has_column", "commit", "rollback", "exists")
		}
		self.cards = {
			"Standard": {"name": "Standard", "labor_burden_pct": 1.6, "labor_burden_factor": 0, "insurance_pct": 1.06, "insurance_factor": 0},
			"Old": {"name": "Old", "labor_burden_pct": 35, "labor_burden_factor": 0, "insurance_pct": 0, "insurance_factor": 0},
			"Done": {"name": "Done", "labor_burden_pct": 35, "labor_burden_factor": 1.5, "insurance_pct": 2, "insurance_factor": 1.03},
		}
		self.docs = {}
		self.errors = []
		self.log = []
		fr, db = self.frappe, self.frappe.db

		def get_all(doctype, fields=None, filters=None, pluck=None, **k):
			if doctype == "Estimate Rate Card":
				return [Row(r) for r in self.cards.values()]
			if doctype in ("Estimate Line", "Estimate Phase"):
				self.assertEqual(filters["insurance_override"], ("is", "set"))
				table = "lines" if doctype == "Estimate Line" else "phases"
				return [n for n, d in self.docs.items() for r in d.get(table) if str(r.get("insurance_override") or "").strip()]
			(field, _cond), = filters.items()
			return [n for n, d in self.docs.items() if d.get(field)]

		def set_value(doctype, name, values, update_modified=True):
			self.assertFalse(update_modified)
			self.cards[name].update(values)

		fr.get_all = get_all
		fr.get_doc = lambda doctype, name: self.docs[name]
		fr.get_traceback = lambda: "traceback"
		fr.log_error = lambda title=None, message=None, **k: (self.errors.append(title), self.log.append("error"))
		db.set_value = set_value
		db.table_exists = lambda doctype: True
		db.has_column = lambda doctype, column: True
		db.commit = lambda: self.log.append("commit")
		db.rollback = lambda: self.log.append("rollback")
		self.globals = {}
		db.get_global = lambda key: self.globals.get(key)
		db.set_global = lambda key, value: self.globals.__setitem__(key, value)
		importlib.reload(importlib.import_module("erpnext_enhancements.estimating.seed"))
		self.patch = importlib.reload(importlib.import_module("erpnext_enhancements.patches.estimate_rate_multipliers"))

	def tearDown(self):
		for k, v in self.saved.items():
			setattr(self.frappe, k, v)
		for k, v in self.db_saved.items():
			if v is None:
				# the stub never had it (get_global, set_global): take it away again, never leave a None behind
				self.frappe.db.__dict__.pop(k, None)
			else:
				setattr(self.frappe.db, k, v)

	def stored(self, name, lines=None, phases=(), burden=35, insurance=2):
		"""An estimate priced and stored the way it was before v1.895.0: the burden and insurance as percents."""
		from erpnext_enhancements.estimating import estimate_math as em

		card = dict(RATE_CARD, labor_burden_factor=0, insurance_factor=0, labor_burden_pct=burden, insurance_pct=insurance)
		lines, phases = [dict(l) for l in (lines or self.LINES)], [dict(p) for p in phases]
		# Overrides stored as percents, as before v1.895.0: set after validate, which now wants multipliers.
		raw = [r.pop("insurance_override", "") for r in lines], [r.pop("insurance_override", "") for r in phases]
		doc = new_estimate(lines, phases, meta=META, **card)
		doc.validate()
		for row, value in zip(doc.lines, raw[0]):
			row["insurance_override"] = value
		by_number = {r.get("phase_number"): v for r, v in zip(phases, raw[1])}
		for row in doc.phases:
			row["insurance_override"] = by_number.get(row.phase_number, "")
		# The old engine read the percents: price it the way it would have, then store those figures.
		old = dict(card, labor_burden_factor=em.pct_factor(burden) if burden else 0, insurance_factor=em.pct_factor(insurance) if insurance else 0)
		pricing_phases = [
			{"phase_number": p.phase_number, **{f: (self.patch.override_factor(p.get(f)) if f == "insurance_override" else p.get(f)) for f in estimate.PHASE_OVERRIDES}}
			for p in doc.phases
		]
		pricing_lines = [
			{f: (self.patch.override_factor(l.get(f)) if f == "insurance_override" else l.get(f)) for f in estimate.LINE_INPUTS}
			for l in doc.lines
		]
		priced = em.price_estimate(old, pricing_phases, pricing_lines)
		for line, r in zip(doc.lines, priced["lines"]):
			for f in estimate.LINE_RESULTS:
				line[f] = r[f]
		for phase in doc.phases:
			phase["amount"] = priced["phases"].get(str(phase.phase_number), {}).get("amount", 0)
		doc.total_amount = priced["totals"]["amount"]
		self.docs[name] = doc
		return doc

	def test_the_rule_on_its_own(self):
		# The whole conversion rule, three small functions: change these if the operations manager decides otherwise.
		p = self.patch
		self.assertEqual([p.estimate_factor(v) for v in (35, 2, 0, None, 7.5)], [1.35, 1.02, 0.0, 0.0, 1.075])
		self.assertEqual([p.card_factor(v) for v in (1.6, 1.06, 35, 0, 3, 3.5)], [1.6, 1.06, 1.35, 0.0, 3, 1.035])
		# insurance has the tighter band: 2 on a card is 2%, never x2 (review of A4)
		ins = [p.card_factor(v, "insurance_factor") for v in (1.06, 1.25, 2, 1, 3, 0)]
		self.assertEqual(ins, [1.06, 1.25, 1.02, 1.01, 1.03, 0.0])
		self.assertEqual([p.override_factor(v) for v in ("3", "3%", " 4 ", "", None)], ["1.03", "1.03", "1.04", "", ""])

	def test_rate_cards_keep_a_typed_multiplier_and_convert_a_percent(self):
		self.patch.execute()
		self.assertEqual((self.cards["Standard"]["labor_burden_factor"], self.cards["Standard"]["insurance_factor"]), (1.6, 1.06))
		self.assertEqual((self.cards["Old"]["labor_burden_factor"], self.cards["Old"]["insurance_factor"]), (1.35, 0))
		self.assertEqual((self.cards["Done"]["labor_burden_factor"], self.cards["Done"]["insurance_factor"]), (1.5, 1.03), "already set")

	def test_an_estimate_converts_and_every_price_stays(self):
		doc = self.stored("EST-1")
		total, lines = doc.total_amount, [l.amount for l in doc.lines]
		self.patch.execute()
		self.assertEqual((doc.labor_burden_factor, doc.insurance_factor), (1.35, 1.02))
		self.assertEqual((doc.total_amount, [l.amount for l in doc.lines]), (total, lines))
		self.assertEqual(WRITES[0][0], "doc")
		comment = WRITES[-1]
		self.assertEqual(comment[:2], ("comment", "Info"))
		self.assertIn("labor burden 35% -> 1.35; insurance 2% -> 1.02", comment[2])
		self.assertIn(f"The total, {total}", comment[2])
		self.assertEqual(self.errors, [])
		WRITES.clear()
		self.patch.execute()  # safe twice
		self.assertEqual(WRITES, [])

	def test_an_estimate_named_in_leave_alone_is_not_touched(self):
		doc = self.stored("EST-26-0001")
		self.patch.LEAVE_ALONE = ("EST-26-0001",)
		self.patch.execute()
		self.assertEqual((doc.labor_burden_factor, doc.insurance_factor), (0, 0))
		self.assertEqual(WRITES, [])

	def test_insurance_overrides_convert_with_the_estimate(self):
		lines = [dict(self.LINES[1], insurance_override="3"), self.LINES[2]]
		doc = self.stored("EST-2", lines, phases=[{"phase_number": 500, "insurance_override": "4%"}])
		total = doc.total_amount
		self.patch.execute()
		self.assertEqual(doc.lines[0].insurance_override, "1.03")
		self.assertEqual(doc.phases[-1].insurance_override, "1.04")
		self.assertEqual(doc.total_amount, total)
		self.assertEqual(self.errors, [])

	def test_an_amount_that_would_move_is_left_alone(self):
		doc = self.stored("EST-3")
		doc.lines[0]["amount"] = round(doc.lines[0]["amount"] + 1, 2)
		self.patch.execute()
		self.assertEqual(WRITES, [])
		self.assertEqual(self.errors, ["Estimating: rate multipliers not set on EST-3"])

	def test_a_skipped_estimate_names_its_overrides_for_retyping(self):
		# review of A4: an override left as a percent would read "2" as x2 or refuse "0" on the next save
		messages = []
		self.frappe.log_error = lambda title=None, message=None, **k: (self.errors.append(title), messages.append(message))
		lines = [dict(self.LINES[1], insurance_override="2"), self.LINES[2]]
		doc = self.stored("EST-5", lines, phases=[{"phase_number": 500, "insurance_override": "0"}])
		doc.lines[0]["amount"] = round(doc.lines[0]["amount"] + 1, 2)
		self.patch.execute()
		self.assertEqual(WRITES, [], "nothing on it is written")
		self.assertIn('need retyping as multipliers (2 -> 1.02): Line 1 "2", Phase 500 "0"', messages[0])
		# and the same when the estimate is in LEAVE_ALONE (stored afresh: the stub shares its rows)
		messages.clear()
		self.docs.clear()
		self.globals.clear()  # a site where the patch has not run yet
		self.stored("EST-5", lines, phases=[{"phase_number": 500, "insurance_override": "0"}])
		self.patch.LEAVE_ALONE = ("EST-5",)
		self.patch.execute()
		self.assertIn("is in LEAVE_ALONE", messages[0])
		self.assertIn('Line 1 "2"', messages[0])

	def test_overrides_convert_once_even_when_the_patch_runs_again(self):
		# review of A4: with no estimate-level insurance and no site marker (a run that died before the end of
		# the estimates step), the patch's own comment tells a second run
		lines = [dict(self.LINES[1], insurance_override="3"), self.LINES[2]]
		doc = self.stored("EST-6", lines, insurance=0)
		self.patch.execute()
		self.assertEqual((doc.lines[0].insurance_override, doc.insurance_factor), ("1.03", 0))
		self.assertEqual(self.globals, {self.patch.MARKER: "v1.895.0"}, "set once the estimates step is done")
		self.globals.clear()
		comments = [w for w in WRITES if w[0] == "comment"]
		self.frappe.db.exists = lambda doctype, filters=None: doctype == "Comment" and any(
			"estimate_rate_multipliers patch" in w[2] for w in comments
		)
		WRITES.clear()
		self.patch.execute()
		self.assertEqual(doc.lines[0].insurance_override, "1.03", "not 1.0103")
		self.assertEqual(WRITES, [])

	def test_an_estimate_made_after_the_first_run_is_never_touched(self):
		# re-review of A4: made by the new code, its overrides are multipliers, its Insurance Multiplier is blank
		# (Standard's insurance is 0) and it has no comment. A re-run (bench execute, a forced run-patch) must
		# neither rewrite "1.05" to "1.0105" nor log a false Error Log asking for it to be retyped.
		self.patch.execute()  # the first run, on a site with no estimates yet
		self.assertIn(self.patch.MARKER, self.globals)
		priced = dict(self.LINES[1], insurance_override="1.05")
		sheet = dict(self.LINES[2], sheet_price=5000, insurance_override="1.05")
		doc = self.stored("EST-8", [priced, sheet], burden=0, insurance=0)
		WRITES.clear()
		self.patch.execute()
		self.assertEqual([l.insurance_override for l in doc.lines], ["1.05", "1.05"])
		self.assertEqual((WRITES, self.errors), ([], []))

	def test_a_converted_value_outside_its_band_is_never_written(self):
		# re-review of A4: insurance above 25% or a burden above 200% would make the record unsaveable
		messages = []
		self.frappe.log_error = lambda title=None, message=None, **k: (self.errors.append(title), messages.append(message))
		self.cards["Big"] = {"name": "Big", "labor_burden_pct": 35, "labor_burden_factor": 0, "insurance_pct": 30, "insurance_factor": 0}
		doc = self.stored("EST-9", insurance=30)
		self.patch.execute()
		self.assertEqual((self.cards["Big"]["labor_burden_factor"], self.cards["Big"]["insurance_factor"]), (0, 0))
		self.assertEqual((doc.labor_burden_factor, doc.insurance_factor), (0, 0))
		self.assertEqual(WRITES, [])
		self.assertIn("Estimating: rate multipliers not set on rate card Big", self.errors)
		self.assertIn("Estimating: rate multipliers not set on EST-9", self.errors)
		self.assertTrue(any("insurance 1.3 (1.3 is outside the band" in m for m in messages), messages)
		# an override that would convert past the band leaves its estimate alone too
		self.errors.clear()
		self.globals.clear()
		self.docs.clear()
		self.stored("EST-10", [dict(self.LINES[1], insurance_override="50"), self.LINES[2]])
		self.patch.execute()
		self.assertEqual(self.errors[-1], "Estimating: rate multipliers not set on EST-10")
		self.assertIn('Line 1 insurance override 50 -> 1.5', messages[-1])

	def test_an_estimate_that_cannot_be_read_is_named_for_doing_by_hand(self):
		# final review of A4: get_doc itself raises, so nothing was read; the marker then stops any re-run
		messages = []
		self.frappe.log_error = lambda title=None, message=None, **k: (self.errors.append(title), messages.append(message))
		self.stored("EST-13")
		self.frappe.get_doc = lambda doctype, name: 1 / 0
		self.patch.execute()
		self.assertEqual(self.errors, ["Estimating: rate multipliers on EST-13"])
		self.assertIn("EST-13 could not be read", messages[0])
		self.assertIn("retype each insurance override as a multiplier", messages[0])

	def test_every_significant_digit_is_kept(self):
		# final review of A4: ":g" kept 6 significant digits, so "2.0625" became "1.02062"
		self.assertEqual(self.patch.override_factor("2.0625"), "1.020625")
		self.assertEqual(self.patch.override_factor("3"), "1.03")
		line = {"phase_number": 300, "description": "Pipe", "cost_type": "Material", "qty": 1, "unit_cost": 100}
		doc = new_estimate([dict(line, insurance_override="1.020625")])
		doc.validate()
		self.assertEqual(doc.lines[0].insurance_override, "1.020625")

	def test_a_failure_and_a_leave_alone_estimate_each_get_an_error_log_line(self):
		messages = []
		self.frappe.log_error = lambda title=None, message=None, **k: (self.errors.append(title), messages.append(message))
		self.stored("EST-11", [dict(self.LINES[1], insurance_override="3"), self.LINES[2]])
		self.docs["EST-11"].__dict__["price"] = lambda: 1 / 0
		self.stored("EST-12")  # no overrides
		self.patch.LEAVE_ALONE = ("EST-12",)
		self.patch.execute()
		self.assertIn("traceback", messages[0])
		self.assertIn('Line 1 "3"', messages[0], "the failure names the overrides to retype")
		self.assertEqual(self.errors[1], "Estimating: rate multipliers not set on EST-12")
		self.assertIn("is in LEAVE_ALONE", messages[1])

	def test_overrides_are_not_converted_when_insurance_is_already_a_multiplier(self):
		lines = [dict(self.LINES[1], insurance_override="3"), self.LINES[2]]
		doc = self.stored("EST-7", lines, insurance=0)
		doc.insurance_factor = 1.02  # typed by hand after v1.895.0: its overrides are multipliers already
		doc.lines[0]["insurance_override"] = "1.03"
		self.patch.execute()
		self.assertEqual(doc.lines[0].insurance_override, "1.03")

	def test_a_failure_commits_its_error_log_before_the_next_estimate(self):
		self.stored("EST-4")
		self.docs["EST-4"].__dict__["price"] = lambda: 1 / 0
		self.patch.execute()
		self.assertEqual(self.errors, ["Estimating: rate multipliers on EST-4"])
		i = self.log.index("error")
		self.assertEqual(self.log[i - 1 : i + 2], ["rollback", "error", "commit"])


if __name__ == "__main__":
	unittest.main()
