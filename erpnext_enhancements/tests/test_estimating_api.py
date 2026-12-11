"""Bench-free tests for the Estimate's Quotation, its seed patches and its delete links.

Runs the real ``api/estimating.py``, ``estimating/seed.py``, ``estimating/links.py`` and the four seed
patches against an in-memory ``frappe`` stub installed in ``setUpModule``, so it has its own CI step.
What it holds:

* **Issue Quotation** goes to the account, or to the opportunity's party when there is no account; one
  line per phase at the phase's price on EST-SCOPE; no taxes on a build job even when ERPNext's
  ``set_missing_values`` copies a customer's template in; the company's default taxes on a Product job;
  Pricing Rules off; the deal on ``custom_source_opportunity`` and never ``opportunity``; a draft
  quotation refreshed in place and a submitted one left alone; a "valid until" already past dropped;
  an unpriced line, a superseded revision, a missing Item and a user who cannot make Quotations all
  refused. And EST-SCOPE gets a 0 Item Price on the quotation's price list before the insert, so
  ERPNext's auto-insert never makes the first phase price its list price.
* **The seeds never raise.** A failing step rolls back, writes one Error Log and the migrate goes on;
  one bad template does not stop the others; EST-SCOPE is made with unit "Unit" when "Nos" is
  disabled, named in the Item Naming Schema's shape (its only remaining finding is the category), and
  its zero price is made once.
* **An Estimate and its Quotation can each be deleted first**: the on_trash hooks clear the Links that
  would make ``delete_doc`` refuse, and deleting the newest revision makes the one before it editable.
* **The 2026-12-10 meeting**: the line suggestions carry each phase's label and the review switch;
  ``review_custom_line`` approves a custom line as a one-off or adds it to a template under the phase of
  the same name; ``decide_change_order_request`` turns an Approved request into a Change Order with the
  customer's approval recorded, or marks it Not Approved; New Revision keeps a Not Approved request's
  status and refuses an Approved one.

Run: python -m unittest erpnext_enhancements.tests.test_estimating_api -v
"""

import datetime
import importlib
import importlib.util
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)

STORE = {}
LOG = {"errors": [], "commits": 0, "rollbacks": 0, "comments": []}
FAIL_INSERT = set()
PERMS = {"Quotation": True}
TODAY = datetime.date(2026, 11, 20)


class Thrown(Exception):
	pass


class PermissionError_(Thrown):
	pass


class ValidationError_(Exception):
	pass


def reset():
	STORE.clear()
	LOG.update(errors=[], commits=0, rollbacks=0, comments=[], prints=[], savepoints=[], savepoints_rolled_back=[])
	FAIL_INSERT.clear()
	PERMS["Quotation"] = True
	STORE["UOM"] = {"Unit": {"name": "Unit", "enabled": 1}, "Nos": {"name": "Nos", "enabled": 0}}
	STORE["Item Group"] = {"Service": {"name": "Service", "is_group": 0}}
	STORE["Price List"] = {"Standard Selling": {"name": "Standard Selling"}}
	STORE["Singles"] = {("Selling Settings", "selling_price_list"): "Standard Selling"}
	for table in ("Estimate Rate Card", "Estimate Template", "Estimate", "Quotation", "Item", "Item Price"):
		STORE.setdefault(table, {})


def _matches(row, filters):
	for key, want in (filters or {}).items():
		if row.get(key) != want:
			return False
	return True


def _find(doctype, filters):
	rows = STORE.get(doctype, {})
	if isinstance(filters, str):
		return rows.get(filters)
	for row in rows.values():
		if _matches(row, filters):
			return row
	return None


class Row(dict):
	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value

	def as_dict(self):
		return dict(self)


class Meta:
	FIELDS = {"Quotation": {"custom_source_opportunity", "custom_estimate"}, "Estimate Template": {"value_stream"}}

	def __init__(self, doctype):
		self.doctype = doctype

	def has_field(self, field):
		return field in self.FIELDS.get(self.doctype, set())


class FakeDoc:
	"""A new_doc / get_doc stand-in: attributes, child tables, insert into STORE."""

	counter = 0

	def __init__(self, doctype, **fields):
		self.__dict__["doctype"] = doctype
		self.__dict__["_f"] = {}
		self.__dict__["flags"] = types.SimpleNamespace()
		self.__dict__["meta"] = Meta(doctype)
		self.__dict__["calls"] = []
		for k, v in fields.items():
			setattr(self, k, v)

	def __getattr__(self, key):
		return self.__dict__["_f"].get(key)

	def __setattr__(self, key, value):
		self.__dict__["_f"][key] = value

	def get(self, key, default=None):
		value = self.__dict__["_f"].get(key)
		return default if value is None else value

	def set(self, key, value):
		self.__dict__["_f"][key] = [Row(v) for v in value] if isinstance(value, list) else value

	def update(self, values):
		for k, v in values.items():
			self.set(k, v)

	def append(self, table, row):
		rows = self.__dict__["_f"].setdefault(table, [])
		rows.append(Row(row, idx=len(rows) + 1))
		return rows[-1]

	def is_new(self):
		return not self.name

	def check_permission(self, ptype):
		self.calls.append(f"check_permission:{ptype}")

	def auto_insert_prices(self):
		"""ERPNext's insert_item_price with prod's settings (auto-insert on, update-existing off): a row
		with a rate, on a list with no price for its item, makes an Item Price at that rate. It runs from
		set_missing_values and again from validate on insert/save."""
		for item in self.get("items") or []:
			if not item.get("rate") or not self.selling_price_list:
				continue
			key = {"item_code": item["item_code"], "price_list": self.selling_price_list}
			if not _find("Item Price", key):
				STORE["Item Price"][f"AUTO-{len(STORE['Item Price']) + 1}"] = dict(
					key, uom=item.get("stock_uom"), price_list_rate=item["rate"]
				)

	def run_method(self, method):
		self.calls.append(method)
		if self.doctype == "Quotation" and method == "set_missing_values":
			# What ERPNext does here that matters: a selling price list from the defaults, and the
			# customer's tax template copied in (update_if_missing) with its rows appended.
			if not self.selling_price_list:
				self.selling_price_list = "Standard Selling"
			if not self.taxes_and_charges:
				self.taxes_and_charges = "Utah Sales Tax"
				self.append("taxes", {"charge_type": "On Net Total", "rate": 7.25})
			self.auto_insert_prices()
		self.calls.append(f"after:{method}:{len(STORE['Item Price'])}")

	def insert(self, ignore_permissions=False):
		if self.doctype in FAIL_INSERT:
			raise ValidationError_(f"{self.doctype} refused")
		if self.doctype == "Quotation":
			self.auto_insert_prices()  # validate runs set_missing_values again
		FakeDoc.counter += 1
		name = (
			self.get("item_code")
			if self.doctype == "Item"
			else self.get("role_name")
			or self.get("rate_card_name")
			or self.get("template_name")
			or f"{self.doctype[:3].upper()}-{FakeDoc.counter:04d}"
		)
		self.name = name
		row = dict(self.__dict__["_f"])
		row.setdefault("docstatus", 0)
		STORE.setdefault(self.doctype, {})[name] = row
		self.calls.append("insert")
		return self

	def save(self, ignore_permissions=False):
		if self.doctype == "Quotation":
			self.auto_insert_prices()
		STORE[self.doctype][self.name].update(self.__dict__["_f"])
		self.calls.append("save")
		return self

	def db_set(self, values, value=None):
		if isinstance(values, str):
			values = {values: value}
		for k, v in values.items():
			setattr(self, k, v)
		STORE["Estimate"].setdefault(self.name, {}).update(values)

	def add_comment(self, kind, text):
		LOG["comments"].append(text)


def setUpModule():
	reset()
	frappe = types.ModuleType("frappe")
	frappe._ = lambda s: s
	frappe.PermissionError = PermissionError_
	frappe.ValidationError = ValidationError_
	frappe.session = types.SimpleNamespace(user="estimator@example.com")
	frappe.flags = types.SimpleNamespace()

	def throw(msg, exc=None, title=None, **k):
		raise (exc or Thrown)(msg)

	frappe.throw = throw
	frappe.whitelist = lambda **k: (lambda fn: fn)
	frappe.has_permission = lambda doctype, ptype="read", throw=False, **k: PERMS.get(doctype, True)
	frappe.get_traceback = lambda: "Traceback: stub"
	frappe.log_error = lambda title=None, message=None, **k: LOG["errors"].append(title)
	frappe.get_meta = Meta
	frappe.get_app_path = lambda app, *parts: os.path.join(APP, *parts)

	def new_doc(doctype, **fields):
		return FakeDoc(doctype, **fields)

	def get_doc(doctype, name=None):
		if doctype == "Estimate":
			return ESTIMATES[name]
		row = STORE[doctype][name]
		doc = FakeDoc(doctype)
		doc.__dict__["_f"].update(row)
		return doc

	def get_all(doctype, filters=None, fields=None, pluck=None, **k):
		rows = [Row(r, name=n) for n, r in STORE.get(doctype, {}).items() if _matches(r, filters)]
		return [r[pluck] for r in rows] if pluck else rows

	def get_print(doctype=None, name=None, print_format=None, doc=None, **k):
		LOG.setdefault("prints", []).append((doctype, print_format, doc))
		return "<html>" + "|".join(i["item_name"] for i in doc.get("items")) + "</html>"

	frappe.get_print = get_print
	frappe.new_doc = new_doc
	frappe.get_doc = get_doc
	frappe.get_all = get_all

	class DB:
		def exists(self, doctype, filters=None):
			if doctype == "DocType":
				return True
			return bool(_find(doctype, filters))

		def get_value(self, doctype, filters, fields="name", as_dict=False, order_by=None, **k):
			row = _find(doctype, filters)
			if row is None:
				return None
			if isinstance(filters, dict) and fields == "name":
				return next(n for n, r in STORE[doctype].items() if r is row)
			if isinstance(fields, (list, tuple)):
				out = Row({f: row.get(f) for f in fields})
				return out if as_dict else tuple(out.values())
			return row.get(fields)

		def set_value(self, doctype, name, field, value=None, update_modified=True):
			values = field if isinstance(field, dict) else {field: value}
			STORE[doctype][name].update(values)

		def get_single_value(self, doctype, field):
			return STORE["Singles"].get((doctype, field))

		def count(self, doctype):
			return len(STORE.get(doctype, {}))

		def table_exists(self, doctype):
			return True

		def has_column(self, doctype, column):
			return True

		def commit(self):
			LOG["commits"] += 1

		def rollback(self, save_point=None):
			LOG["rollbacks"] += 1
			if save_point:
				LOG.setdefault("savepoints_rolled_back", []).append(save_point)

		def savepoint(self, name):
			LOG.setdefault("savepoints", []).append(name)

	frappe.db = DB()
	frappe.get_roles = lambda: ["Estimator"]

	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")

	class Document:
		pass

	document.Document = Document
	model.document = document
	frappe.model = model

	utils = types.ModuleType("frappe.utils")
	utils.escape_html = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
	utils.nowdate = lambda: TODAY.isoformat()
	utils.flt = lambda v, *a: float(v or 0)
	utils.now_datetime = lambda: datetime.datetime(2026, 11, 20, 12, 0)
	utils.getdate = lambda d: d if isinstance(d, datetime.date) else datetime.date.fromisoformat(str(d))
	utils.get_link_to_form = lambda doctype, name, label=None: f'<a href="/desk/{doctype}/{name}">{label or name}</a>'
	frappe.utils = utils

	erpnext = types.ModuleType("erpnext")
	controllers = types.ModuleType("erpnext.controllers")
	accounts = types.ModuleType("erpnext.controllers.accounts_controller")
	accounts._get_default_taxes_and_charges = lambda doctype, company=None: {
		"taxes_and_charges": "Company Default Tax",
		"taxes": [{"charge_type": "On Net Total", "rate": 7.25}],
	}

	for name, mod in (
		("frappe", frappe),
		("frappe.utils", utils),
		("frappe.model", model),
		("frappe.model.document", document),
		("erpnext", erpnext),
		("erpnext.controllers", controllers),
		("erpnext.controllers.accounts_controller", accounts),
	):
		sys.modules[name] = mod

	global api, seed, links
	seed = importlib.reload(importlib.import_module("erpnext_enhancements.estimating.seed"))
	links = importlib.reload(importlib.import_module("erpnext_enhancements.estimating.links"))
	# Modules that bind frappe at import, reloaded so another suite's stub is not the one they hold.
	for module in (
		"erpnext_enhancements.estimating.doctype.estimating_settings.estimating_settings",
		"erpnext_enhancements.estimating.doctype.estimate.estimate",
	):
		importlib.reload(importlib.import_module(module))
	api = importlib.reload(importlib.import_module("erpnext_enhancements.api.estimating"))


def tearDownModule():
	for name in (
		"frappe",
		"frappe.utils",
		"frappe.model",
		"frappe.model.document",
		"erpnext",
		"erpnext.controllers",
		"erpnext.controllers.accounts_controller",
	):
		sys.modules.pop(name, None)


ESTIMATES = {}


def make_estimate(**fields):
	doc = FakeDoc("Estimate")
	base = {
		"name": "EST-26-0001",
		"status": "Draft",
		"customer": "Example Account",
		"opportunity": "CRM-OPP-0001",
		"company": "Example Co",
		"job_kind": "Design-Build",
		"terms": "Net 30.",
		"total_amount": 3000,
		"phases": [
			Row(phase_number=100, label="Design and planning"),
			Row(phase_number=120, label="Schematic design"),
			Row(phase_number=500, label="Mechanical room", scope_text="Pumps & filters."),
		],
		"lines": [
			Row(idx=1, phase_number=120, description="Schematic design", amount=1000.0),
			Row(idx=2, phase_number=500, description="Pump", amount=1500.0),
			Row(idx=3, phase_number=500, description="Basin rocks", amount=500.0, basis="Allowance"),
			Row(idx=4, phase_number=500, description="Tile", amount=0, by_others=1),
		],
	}
	base.update(fields)
	for k, v in base.items():
		setattr(doc, k, v)
	doc.__dict__["save"] = lambda: doc.calls.append("estimate.save")
	ESTIMATES[doc.name] = doc
	STORE["Estimate"][doc.name] = {"status": doc.status, "quotation": doc.quotation}
	return doc


def seed_item():
	seed.seed_scope_item()
	FakeDoc.counter = 0


def issued():
	name = api.issue_quotation("EST-26-0001")
	return name, STORE["Quotation"][name]


class TestIssueQuotation(unittest.TestCase):
	def setUp(self):
		reset()
		ESTIMATES.clear()
		seed_item()

	def test_one_line_per_phase_at_its_price_with_no_tax_on_a_build_job(self):
		make_estimate()
		name, q = issued()
		self.assertEqual((q["quotation_to"], q["party_name"]), ("Customer", "Example Account"))
		self.assertEqual([i["item_name"] for i in q["items"]], ["120 Schematic design", "500 Mechanical room"])
		self.assertEqual([(i["rate"], i["price_list_rate"]) for i in q["items"]], [(1000.0, 1000.0), (2000.0, 2000.0)])
		self.assertEqual({i["item_code"] for i in q["items"]}, {"EST-SCOPE"})
		self.assertEqual({i["uom"] for i in q["items"]}, {"Unit"})
		self.assertIn("Pumps &amp; filters.", q["items"][1]["description"])
		self.assertIn("Includes an allowance: Basin rocks", q["items"][1]["description"])
		self.assertIn("Tile", q["terms"])
		# set_missing_values copied the customer's template in; a build price already carries its use tax
		self.assertEqual(q["taxes"], [])
		self.assertIsNone(q["taxes_and_charges"])
		self.assertEqual(q["ignore_pricing_rule"], 1)

	def test_the_deal_goes_on_the_custom_field_never_opportunity(self):
		make_estimate()
		name, q = issued()
		self.assertEqual(q["custom_source_opportunity"], "CRM-OPP-0001")
		self.assertNotIn("opportunity", q)
		self.assertEqual(q["custom_estimate"], "EST-26-0001")
		self.assertEqual(STORE["Estimate"]["EST-26-0001"], {"status": "Issued", "quotation": name})

	def test_no_account_quotes_the_opportunitys_party(self):
		make_estimate(customer=None)
		STORE["Opportunity"] = {"CRM-OPP-0001": {"opportunity_from": "Lead", "party_name": "LEAD-0001"}}
		name, q = issued()
		self.assertEqual((q["quotation_to"], q["party_name"]), ("Lead", "LEAD-0001"))

	def test_a_change_order_with_no_account_quotes_the_projects_account(self):
		# Review of A4: a change-order estimate names only its project, so its account gets the quotation.
		make_estimate(customer=None, opportunity=None, project="PRJ-00001")
		STORE["Project"] = {"PRJ-00001": {"customer": "Project Account"}}
		try:
			name, q = issued()
			self.assertEqual((q["quotation_to"], q["party_name"]), ("Customer", "Project Account"))
			make_estimate(customer=None, opportunity=None, project="PRJ-00002")
			with self.assertRaises(Exception) as ctx:
				issued()
			self.assertIn("a change order from its project's account", str(ctx.exception))
		finally:
			STORE.pop("Project", None)

	def test_a_product_job_takes_the_company_default_taxes(self):
		make_estimate(job_kind="Product")
		name, q = issued()
		self.assertEqual(q["taxes_and_charges"], "Company Default Tax")
		self.assertTrue(q["taxes"])

	def test_est_scope_gets_a_zero_price_before_the_insert(self):
		make_estimate()
		issued()
		prices = list(STORE["Item Price"].values())
		self.assertEqual(len(prices), 1)
		self.assertEqual((prices[0]["price_list"], prices[0]["price_list_rate"], prices[0]["uom"]), ("Standard Selling", 0, "Unit"))

	def test_a_price_list_without_a_price_gets_zero_not_the_first_phase_price(self):
		# Auto-insert is on (prod): were the rate on the row during set_missing_values, ERPNext would
		# make "EST-SCOPE / <list>" at 1000 before the zero price could go in.
		make_estimate()
		STORE["Singles"][("Selling Settings", "selling_price_list")] = None
		quotation = FakeDoc("Quotation", selling_price_list="Example Customer List")
		real_new_doc = sys.modules["frappe"].new_doc
		sys.modules["frappe"].new_doc = lambda dt, **f: quotation if dt == "Quotation" else real_new_doc(dt, **f)
		try:
			issued()
		finally:
			sys.modules["frappe"].new_doc = real_new_doc
		prices = [(p["price_list"], p["price_list_rate"]) for p in STORE["Item Price"].values()]
		self.assertEqual(prices, [("Example Customer List", 0)])

	def test_a_draft_quotation_is_refreshed_and_a_submitted_one_left_alone(self):
		make_estimate()
		first, _q = issued()
		ESTIMATES["EST-26-0001"].quotation = first
		again, _q = issued()
		self.assertEqual(again, first)
		STORE["Quotation"][first]["docstatus"] = 1
		third, _q = issued()
		self.assertNotEqual(third, first)
		self.assertEqual(STORE["Quotation"][first]["docstatus"], 1)

	def test_a_valid_until_already_past_is_dropped(self):
		make_estimate(valid_till="2026-11-01")
		name, q = issued()
		self.assertIsNone(q["valid_till"])
		make_estimate(valid_till="2026-12-31")
		name, q = issued()
		self.assertEqual(q["valid_till"], "2026-12-31")

	def test_refusals(self):
		est = make_estimate()
		est.lines[1]["amount"] = 0
		with self.assertRaises(Thrown) as cm:
			api.issue_quotation("EST-26-0001")
		self.assertIn("2 Pump", str(cm.exception))
		make_estimate(status="Superseded")
		with self.assertRaises(Thrown):
			api.issue_quotation("EST-26-0001")
		make_estimate()
		PERMS["Quotation"] = False
		with self.assertRaises(PermissionError_):
			api.issue_quotation("EST-26-0001")
		PERMS["Quotation"] = True
		STORE["Item"].clear()
		with self.assertRaises(Thrown):
			api.issue_quotation("EST-26-0001")
		self.assertEqual(STORE["Quotation"], {})


class TestPreviewQuotation(unittest.TestCase):
	"""The customer-facing quotation before it is issued (the owner's review, 2026-12-08)."""

	def setUp(self):
		reset()
		ESTIMATES.clear()
		seed_item()

	def test_the_preview_renders_the_issue_build_and_writes_nothing(self):
		make_estimate()
		STORE["Print Format"] = {"Quotation - Sapphire": {"doc_type": "Quotation"}}
		prices_before = dict(STORE["Item Price"])
		out = api.preview_quotation("EST-26-0001")
		self.assertEqual(out["html"], "<html>120 Schematic design|500 Mechanical room</html>")
		self.assertEqual(out["warnings"], [])
		doctype, print_format, doc = LOG["prints"][0]
		self.assertEqual((doctype, print_format), ("Quotation", "Quotation - Sapphire"))
		self.assertEqual([i["rate"] for i in doc.get("items")], [1000.0, 2000.0])
		self.assertEqual(doc.get("taxes"), [])
		self.assertEqual(doc.name, "Not issued")
		self.assertEqual(STORE["Quotation"], {})
		self.assertEqual(STORE["Item Price"], prices_before, "no EST-SCOPE price hold on a preview")
		self.assertEqual(STORE["Estimate"]["EST-26-0001"], {"status": "Draft", "quotation": None}, "not marked Issued")
		self.assertEqual(LOG["savepoints"], ["estimate_quotation_preview"])
		self.assertEqual(LOG["savepoints_rolled_back"], ["estimate_quotation_preview"])
		self.assertIn("check_permission:read", ESTIMATES["EST-26-0001"].calls)
		self.assertNotIn("check_permission:write", ESTIMATES["EST-26-0001"].calls)

	def test_a_new_quotation_reads_not_issued_and_a_draft_one_keeps_its_number(self):
		make_estimate()
		api.preview_quotation("EST-26-0001")
		self.assertEqual(LOG["prints"][0][2].name, "Not issued", "never None in the print's header")
		issued = api.issue_quotation("EST-26-0001")
		ESTIMATES["EST-26-0001"].status = "Draft"  # edited again after issuing
		stored = dict(STORE["Quotation"][issued])
		api.preview_quotation("EST-26-0001")
		doctype, _format, doc = LOG["prints"][-1]
		self.assertEqual(doc.name, issued, "the draft issuing would refresh, with its number")
		self.assertEqual(STORE["Quotation"][issued], stored, "and it is changed in memory only")

	def test_without_the_sapphire_format_it_falls_back_to_the_default(self):
		make_estimate()
		api.preview_quotation("EST-26-0001")
		self.assertIsNone(LOG["prints"][0][1])

	def test_an_unpriced_line_is_a_warning_and_a_quotation_reader_is_needed(self):
		est = make_estimate()
		est.lines[1]["amount"] = 0
		out = api.preview_quotation("EST-26-0001")
		self.assertIn("2 Pump", out["warnings"][0])
		PERMS["Quotation"] = False
		with self.assertRaises(PermissionError_):
			api.preview_quotation("EST-26-0001")
		PERMS["Quotation"] = True

	def test_a_failed_render_still_rolls_back(self):
		make_estimate()
		frappe = sys.modules["frappe"]
		real = frappe.get_print

		def boom(*a, **k):
			raise ValidationError_("render failed")

		frappe.get_print = boom
		try:
			with self.assertRaises(ValidationError_):
				api.preview_quotation("EST-26-0001")
		finally:
			frappe.get_print = real
		self.assertEqual(LOG["savepoints_rolled_back"], ["estimate_quotation_preview"])


class TestSeeds(unittest.TestCase):
	def setUp(self):
		reset()

	def test_run_never_raises_and_logs_a_failure(self):
		def boom():
			raise ValueError("no")

		self.assertIsNone(seed.run("p", "step", boom, "do it by hand"))
		self.assertEqual(LOG["errors"], ["Estimating seed: step"])
		self.assertEqual(LOG["rollbacks"], 1)
		self.assertEqual(seed.run("p", "ok", lambda: "created", "x"), "created")

	def test_scope_item_uses_unit_and_a_schema_shaped_name(self):
		self.assertEqual(seed.seed_scope_item(), "created")
		item = STORE["Item"]["EST-SCOPE"]
		self.assertEqual((item["stock_uom"], item["item_group"], item["is_stock_item"]), ("Unit", "Service", 0))
		self.assertEqual(item["item_name"], "SERVICE, ESTIMATE SCOPE")
		self.assertEqual(seed.seed_scope_item(), "already there")

	def test_scope_item_name_has_only_the_category_finding_left(self):
		path = os.path.join(APP, "inventory_enhancements", "item_naming_rules.py")
		spec = importlib.util.spec_from_file_location("_naming_rules", path)
		naming = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(naming)
		result = naming.evaluate(
			{"item_code": "EST-SCOPE", "item_name": seed.SCOPE_ITEM_NAME, "item_group": "Service", "stock_uom": "Unit"},
			[],
		)
		self.assertEqual([f["code"] for f in result["findings"]], ["name_category_unapproved"])

	def test_zero_price_is_made_once(self):
		seed.seed_scope_item()
		self.assertEqual(seed.hold_zero_price("Standard Selling"), "created")
		self.assertEqual(seed.hold_zero_price("Standard Selling"), "already there")
		self.assertEqual(len(STORE["Item Price"]), 1)

	def test_patches_run_and_never_raise(self):
		names = ("seed_estimator_role", "seed_estimate_rate_card", "seed_estimate_templates", "seed_estimate_scope_item")
		mods = [importlib.reload(importlib.import_module(f"erpnext_enhancements.patches.{n}")) for n in names]
		for mod in mods:
			mod.execute()
		self.assertIn("Estimator", STORE["Role"])
		self.assertTrue(STORE["Estimate Rate Card"]["Standard"]["is_default"])
		self.assertEqual(
			set(STORE["Estimate Template"]), {"Design-Build", "Build", "Event", "Custom Panel", "Design", "Rental"}
		)
		self.assertEqual(STORE["Estimate Template"]["Rental"]["value_stream"], "Rental")
		self.assertIsNone(STORE["Estimate Template"]["Design-Build"].get("value_stream"))
		self.assertIn("EST-SCOPE", STORE["Item"])
		self.assertEqual(len(STORE["Item Price"]), 1)
		self.assertEqual(LOG["errors"], [])

		reset()
		FAIL_INSERT.update({"Role", "Estimate Rate Card", "Estimate Template", "Item", "Item Price"})
		for mod in mods:
			mod.execute()  # must not raise: a raising patch aborts the deploy
		self.assertIn("Estimating seed: Estimator role", LOG["errors"])
		self.assertIn("Estimating seed: Item EST-SCOPE", LOG["errors"])
		self.assertEqual(sum(1 for e in LOG["errors"] if e.startswith("Estimating seed: template ")), 6)

	def test_value_streams_patch_adds_templates_sets_streams_and_backfills_estimates(self):
		# A site seeded before value streams: four templates, none with a stream; two older estimates.
		for name, kind in (("Design-Build", "Design-Build"), ("Build", "Build"), ("Event", "Event"), ("Custom Panel", "Custom Panel")):
			STORE["Estimate Template"][name] = {"template_name": name, "job_kind": kind, "disabled": 0}
		STORE["Estimate"]["EST-1"] = {"job_kind": "Design-Build"}
		STORE["Estimate"]["EST-2"] = {"job_kind": "Event", "stream_rental": 1}
		mod = importlib.reload(importlib.import_module("erpnext_enhancements.patches.estimate_value_streams"))
		mod.execute()
		mod.execute()  # safe twice
		tpl = STORE["Estimate Template"]
		self.assertEqual({n: tpl[n].get("value_stream") for n in tpl}, {
			"Design-Build": None, "Build": "Build", "Event": "Event", "Custom Panel": "Custom Panel",
			"Design": "Design", "Rental": "Rental",
		})
		self.assertEqual(STORE["Estimate"]["EST-1"].get("stream_design"), 1)
		self.assertEqual(STORE["Estimate"]["EST-1"].get("stream_build"), 1)
		self.assertIsNone(STORE["Estimate"]["EST-2"].get("stream_event"), "a ticked estimate is left alone")
		self.assertEqual(LOG["errors"], [])

		reset()
		FAIL_INSERT.add("Estimate Template")
		mod.execute()  # must not raise
		self.assertEqual(sorted(LOG["errors"]), ["Estimating seed: template Design", "Estimating seed: template Rental"])

	def test_one_bad_template_does_not_stop_the_others(self):
		mod = importlib.import_module("erpnext_enhancements.patches.seed_estimate_templates")
		real = mod._template

		def picky(spec):
			if spec["template_name"] == "Build":
				raise ValidationError_("bad row")
			return real(spec)

		mod._template = picky
		try:
			mod.execute()
		finally:
			mod._template = real
		self.assertEqual(set(STORE["Estimate Template"]), {"Design-Build", "Event", "Custom Panel", "Design", "Rental"})
		self.assertEqual(LOG["errors"], ["Estimating seed: template Build"])

	# ------------------------------------------------ v1.901.0: the activity code on seeded template lines

	def activity_patch(self):
		return importlib.reload(importlib.import_module("erpnext_enhancements.patches.estimate_template_activity_codes"))

	def old_site(self):
		"""A site seeded before v1.901.0: the templates as seeded, every line's activity blank, and the lines
		also stored as Estimate Template Line rows (what frappe.get_all reads and db.set_value writes)."""
		seeded = importlib.import_module("erpnext_enhancements.patches.seed_estimate_templates")
		for spec in seeded.load():
			seeded._template(spec)
		STORE["Estimate Template Line"] = {}
		for name, tpl in STORE["Estimate Template"].items():
			for row in tpl.get("lines") or []:
				row["activity_code"] = ""
				STORE["Estimate Template Line"][f"{name}-{row['idx']}"] = dict(
					row, parent=name, parenttype="Estimate Template", parentfield="lines"
				)
		STORE["Comment"] = {}

		def comment(doc, kind, text):
			LOG["comments"].append(text)
			STORE["Comment"][f"C{len(STORE['Comment']) + 1}"] = {
				"reference_doctype": doc.doctype,
				"reference_name": doc.name,
				"content": text,
			}

		self._real_comment = FakeDoc.add_comment
		FakeDoc.add_comment = comment
		self.addCleanup(setattr, FakeDoc, "add_comment", self._real_comment)
		return STORE["Estimate Template Line"]

	def test_template_activity_patch_codes_only_blank_lines_that_still_match_the_seed(self):
		lines = self.old_site()
		lines["Build-15"]["description"] = "Wiring and conduit"  # edited in the Desk after seeding
		lines["Design-Build-1"]["activity_code"] = "100"  # coded by hand already
		before = {n: {k: v for k, v in r.items() if k != "activity_code"} for n, r in lines.items()}
		self.activity_patch().execute()
		self.assertEqual(LOG["errors"], [])
		self.assertEqual(lines["Build-15"]["activity_code"], "", "edited: left blank")
		self.assertEqual(lines["Design-Build-1"]["activity_code"], "100", "a code someone set is kept")
		seeded = importlib.import_module("erpnext_enhancements.patches.seed_estimate_templates")
		want = {}
		for spec in seeded.load():
			for i, row in enumerate(spec["lines"], start=1):
				want[f"{spec['template_name']}-{i}"] = row[6]
		want["Build-15"] = ""
		want["Design-Build-1"] = "100"
		self.assertEqual({n: r["activity_code"] for n, r in lines.items()}, want)
		self.assertEqual(sum(1 for r in lines.values() if r["activity_code"]), 80)  # 81 seeded codes, one left
		self.assertEqual(
			{n: {k: v for k, v in r.items() if k != "activity_code"} for n, r in lines.items()},
			before,
			"nothing but the activity code is written",
		)
		self.assertEqual(len(LOG["comments"]), 1)
		self.assertIn("Row 15: Wiring and conduit", LOG["comments"][0])
		self.assertEqual(STORE["Comment"]["C1"]["reference_name"], "Build")
		# A second run codes nothing more and does not repeat the comment.
		snapshot = {n: r["activity_code"] for n, r in lines.items()}
		self.activity_patch().execute()
		self.assertEqual({n: r["activity_code"] for n, r in lines.items()}, snapshot)
		self.assertEqual(len(LOG["comments"]), 1)

	def test_template_activity_patch_never_raises(self):
		self.old_site()
		mod = self.activity_patch()
		real = sys.modules["frappe"].db.set_value

		def refuse(doctype, name, field, value=None, update_modified=True):
			if doctype == "Estimate Template Line":
				raise ValidationError_("refused")
			return real(doctype, name, field, value, update_modified)

		sys.modules["frappe"].db.set_value = refuse
		try:
			mod.execute()  # must not raise: a raising patch aborts the deploy
		finally:
			sys.modules["frappe"].db.set_value = real
		names = ("Build", "Custom Panel", "Design", "Design-Build", "Event", "Rental")
		self.assertEqual(sorted(LOG["errors"]), [f"Estimating seed: activity codes on template {n}" for n in names])

	def test_template_activity_patch_skips_a_malformed_seed_row_and_codes_the_rest(self):
		lines = self.old_site()
		mod = self.activity_patch()
		specs = mod.seed_estimate_templates.load()
		broken = [dict(spec) for spec in specs]
		design = next(spec for spec in broken if spec["template_name"] == "Design")
		design["lines"] = [design["lines"][0][:3]] + list(design["lines"][1:])  # a row cut short
		real = mod.seed_estimate_templates.load
		mod.seed_estimate_templates.load = lambda: broken
		try:
			mod.execute()  # must not raise
		finally:
			mod.seed_estimate_templates.load = real
		self.assertEqual(LOG["errors"], ["Estimating seed: activity codes on template Design"])
		self.assertEqual(lines["Design-2"]["activity_code"], "", "that template is skipped whole")
		self.assertEqual(lines["Build-1"]["activity_code"], "150", "the others are still coded")

	def test_template_activity_plan_is_careful(self):
		mod = self.activity_patch()
		spec = {
			"lines": [
				[100, 1, "Project management", "Labor", "LAB-PM", "h", "000"],
				[200, 1, "Twice", "Labor", "LAB-DIRECT", "h", "300"],
				[200, 1, "Twice", "Labor", "LAB-DIRECT", "h", "400"],
				[0, 1, "Fountain rental", "Equipment", "", "ea", ""],
				[700, 1, "Odd", "Labor", "LAB-DIRECT", "h", "970"],
				[300, 1, "No seventh value", "Labor", "LAB-DIRECT", "h"],
			]
		}
		lines = [
			{"name": "a", "idx": 1, "phase_number": 100, "description": " Project management ", "cost_type": "Labor", "cost_code": "lab-pm"},
			{"name": "b", "idx": 2, "phase_number": 200, "description": "Twice", "cost_type": "Labor", "cost_code": "LAB-DIRECT"},
			{"name": "c", "idx": 3, "phase_number": 0, "description": "Fountain rental", "cost_type": "Equipment", "cost_code": ""},
			{"name": "d", "idx": 4, "phase_number": 700, "description": "Odd", "cost_type": "Labor", "cost_code": "LAB-DIRECT"},
			{"name": "e", "idx": 5, "phase_number": 300, "description": "No seventh value", "cost_type": "Labor", "cost_code": "LAB-DIRECT"},
			{"name": "f", "idx": 6, "phase_number": 100, "description": "Project management", "cost_type": "Expense", "cost_code": "LAB-PM"},
			{"name": "g", "idx": 7, "phase_number": 100, "description": "Project management", "cost_type": "Labor", "cost_code": "LAB-PM", "activity_code": "50"},
		]
		fills, skipped = mod.plan(spec, lines)
		# a: matches (spacing and case of the code do not count). b: the seed lists it twice, so it is ambiguous,
		# and a line the seed knows is never "skipped". c, e: the seed has no activity for it. d: 970 is refused.
		# f: another cost type is an edit. g: already coded ("50" is "050").
		self.assertEqual(fills, [("a", "000")])
		self.assertEqual(skipped, [(2, "Twice"), (6, "Project management")])


class TestDeleteLinks(unittest.TestCase):
	def setUp(self):
		reset()

	def test_deleting_the_quotation_unlinks_its_estimates(self):
		STORE["Estimate"] = {
			"EST-1": {"quotation": "QTN-1", "status": "Superseded"},
			"EST-2": {"quotation": "QTN-1", "status": "Issued", "previous_revision": "EST-1"},
			"EST-3": {"quotation": "QTN-2", "status": "Issued"},
		}
		links.release_quotation(FakeDoc("Quotation", name="QTN-1"))
		self.assertEqual(STORE["Estimate"]["EST-1"], {"quotation": None, "status": "Superseded"})
		self.assertEqual(STORE["Estimate"]["EST-2"]["quotation"], None)
		self.assertEqual(STORE["Estimate"]["EST-2"]["status"], "Draft")
		self.assertEqual(STORE["Estimate"]["EST-3"]["quotation"], "QTN-2")

	def test_deleting_the_estimate_unlinks_its_quotations_and_keeps_the_revision_chain(self):
		STORE["Quotation"] = {"QTN-1": {"custom_estimate": "EST-2", "docstatus": 1}, "QTN-2": {"custom_estimate": "EST-9"}}
		STORE["Estimate"] = {
			"EST-1": {"status": "Superseded", "quotation": "QTN-0"},
			"EST-2": {"status": "Superseded", "previous_revision": "EST-1"},
			"EST-3": {"status": "Draft", "previous_revision": "EST-2"},
		}
		links.release_estimate(FakeDoc("Estimate", name="EST-2", status="Superseded", previous_revision="EST-1"))
		self.assertIsNone(STORE["Quotation"]["QTN-1"]["custom_estimate"])
		self.assertEqual(STORE["Quotation"]["QTN-2"]["custom_estimate"], "EST-9")
		self.assertEqual(STORE["Estimate"]["EST-3"]["previous_revision"], "EST-1")  # the chain survives
		self.assertEqual(STORE["Estimate"]["EST-1"]["status"], "Superseded")  # not the newest: untouched
		# ...so deleting the newest next still reopens the first
		links.release_estimate(FakeDoc("Estimate", name="EST-3", status="Draft", previous_revision="EST-1"))
		self.assertEqual(STORE["Estimate"]["EST-1"]["status"], "Issued")

	def test_a_draft_quotation_repriced_by_the_deleted_revision_reopens_as_draft(self):
		# A new revision takes over the old one's draft quotation; issuing it put the new prices on it.
		STORE["Estimate"] = {"EST-1": {"status": "Superseded", "quotation": "QTN-1"}}
		links.release_estimate(
			FakeDoc("Estimate", name="EST-2", status="Issued", quotation="QTN-1", previous_revision="EST-1")
		)
		self.assertEqual(STORE["Estimate"]["EST-1"], {"status": "Draft", "quotation": "QTN-1"})
		# Never issued after the revision: the shared draft still holds EST-1's prices.
		STORE["Estimate"] = {"EST-1": {"status": "Superseded", "quotation": "QTN-1"}}
		links.release_estimate(
			FakeDoc("Estimate", name="EST-2", status="Draft", quotation="QTN-1", previous_revision="EST-1")
		)
		self.assertEqual(STORE["Estimate"]["EST-1"]["status"], "Issued")

	def test_deleting_the_newest_revision_reopens_the_one_before(self):
		STORE["Estimate"] = {
			"EST-1": {"status": "Superseded", "quotation": "QTN-0"},
			"EST-0": {"status": "Superseded", "quotation": None},
		}
		links.release_estimate(FakeDoc("Estimate", name="EST-2", status="Draft", previous_revision="EST-1"))
		self.assertEqual(STORE["Estimate"]["EST-1"]["status"], "Issued")
		links.release_estimate(FakeDoc("Estimate", name="EST-1", status="Issued", previous_revision="EST-0"))
		self.assertEqual(STORE["Estimate"]["EST-0"]["status"], "Draft")

	def test_the_hooks_are_wired(self):
		hooks = open(os.path.join(APP, "hooks.py"), encoding="utf-8").read()
		self.assertIn('"on_trash": "erpnext_enhancements.estimating.links.release_quotation"', hooks)
		controller = open(os.path.join(APP, "estimating", "doctype", "estimate", "estimate.py"), encoding="utf-8").read()
		self.assertIn("links.release_estimate(self)", controller)


class TestStreamSetup(unittest.TestCase):
	"""stream_setup counts every estimate's lines, so it gates on the role, never on a share (review of A2,
	2026-12-08: the doctype-level check passes at v16.61 for anyone one Estimate is shared with)."""

	def setUp(self):
		reset()
		self.frappe = sys.modules["frappe"]
		self.saved = (self.frappe.has_permission, getattr(self.frappe, "get_list", None), getattr(self.frappe.db, "sql", None))
		self.saved_roles = self.frappe.get_roles
		self.allowed = {}
		self.checks = []
		self.queries = []

		def has_permission(doctype, ptype="read", doc=None, user=None, throw=False, **k):
			self.checks.append((doctype, ptype, k.get("ignore_share_permissions")))
			ok = self.allowed.get(doctype, True)
			if not ok and throw:
				raise PermissionError_(doctype)
			return ok

		def sql(query, values=None, as_dict=False, **k):
			self.queries.append((query, values))
			return []

		self.frappe.has_permission = has_permission
		self.frappe.get_list = lambda doctype, **k: []
		self.frappe.db.sql = sql

	def tearDown(self):
		self.frappe.has_permission, get_list, sql = self.saved
		self.frappe.get_list = get_list
		self.frappe.db.sql = sql
		self.frappe.get_roles = self.saved_roles

	def test_needs_estimate_read_and_a_share_does_not_count(self):
		self.allowed["Estimate"] = False
		with self.assertRaises(PermissionError_):
			api.stream_setup()
		self.assertEqual(self.checks, [("Estimate", "read", True)])
		self.assertEqual(self.queries, [], "nothing is read")

	def test_needs_estimate_template_read(self):
		self.allowed["Estimate Template"] = False
		with self.assertRaises(PermissionError_):
			api.stream_setup()
		self.assertEqual(self.checks[-1], ("Estimate Template", "read", True))
		self.assertEqual(self.queries, [])

	def test_counts_skip_superseded_revisions_most_used_first_and_bounded(self):
		self.assertEqual(
			api.stream_setup(),
			{"templates": [], "suggestions": {}, "review": {"enabled": False, "can_review": False}},
		)
		(query, values), = self.queries
		self.assertIn("!= 'Superseded'", query)
		self.assertIn("nx.previous_revision = est.name", query, "a revised request is not counted twice")
		self.assertIn("order by variant_rank, n desc", query)
		self.assertEqual(values, {"limit": api.MAX_USED_DESCRIPTIONS})

	def test_the_limit_counts_descriptions_not_their_activity_rows(self):
		# Review of #1598: grouping by activity_code split one description into a row per activity, so a plain
		# `limit` on the rows counted fewer descriptions as coding spread. The limit is on the variant's rank.
		query = " ".join(self.query_text().split())
		self.assertNotRegex(query, r"\blimit\s+(%|\d)", "no limit clause on the activity rows")
		self.assertIn("where variant_rank <= %(limit)s", query)
		self.assertIn(
			"partition by g.phase_number, g.phase_label, g.description, g.cost_type, g.cost_code, g.uom", query,
			"a variant is the description with its type, code and unit; never its activity",
		)
		self.assertIn("dense_rank() over ( order by v.variant_n desc,", query)

	def test_each_line_carries_its_phase_label_and_the_review_switch(self):
		# The 2026-12-10 meeting: the label, not the number, decides where a suggestion is offered.
		self.assertIn("coalesce(ph.label, '') as phase_label", self.query_text())
		self.frappe.get_list = lambda doctype, **k: [Row(name="Build", value_stream="Build")]
		STORE["Estimate Template"]["Build"] = {
			"name": "Build",
			"value_stream": "Build",
			"phases": [Row(phase_number=500, label="Mechanical room", scope_text="")],
			"lines": [Row(phase_number=500, description="Water treatment equipment", cost_type="Equipment", cost_code="22 5219", uom="LS")],
		}
		self.frappe.db.sql = lambda query, values=None, **k: [
			Row(phase_number=500, phase_label="Electrical and controls", description="Electrical connection", cost_type="Subcontract", cost_code="", uom="LS", n=1)
		]
		STORE["Singles"][("Estimating Settings", "custom_line_review")] = 1
		self.frappe.get_roles = lambda: ["Estimator", "Finance Team"]
		out = api.stream_setup()
		by_desc = {r["description"]: r for r in out["suggestions"]["500"]}
		self.assertEqual(by_desc["Water treatment equipment"]["phases"], ["Mechanical room"])
		self.assertEqual(by_desc["Electrical connection"]["phases"], ["Electrical and controls"])
		self.assertEqual(out["review"], {"enabled": True, "can_review": True})

	def test_each_line_carries_its_activity_code(self):
		# Choice C1-B: a picked suggestion fills the line's activity with the rest; used lines are grouped by it,
		# so rules.line_suggestions can count which activity a description is coded to most.
		self.assertIn("line.activity_code", self.query_text())
		self.assertRegex(self.query_text(), r"group by [^;]*line\.activity_code")
		self.frappe.get_list = lambda doctype, **k: [Row(name="Build", value_stream="Build")]
		STORE["Estimate Template"]["Build"] = {
			"name": "Build",
			"value_stream": "Build",
			"phases": [Row(phase_number=500, label="Mechanical room", scope_text="")],
			"lines": [
				Row(phase_number=500, description="Fountain pumps", cost_type="Equipment", cost_code="22 5216", activity_code="600", uom="ea"),
				# A template line saved before the field existed reads None.
				Row(phase_number=500, description="Pump vault", cost_type="Subcontract", cost_code="03 3000", uom="LS"),
			],
		}
		self.frappe.db.sql = lambda query, values=None, **k: [
			Row(phase_number=500, phase_label="Mechanical room", description="Pump vault", cost_type="Subcontract", cost_code="03 3000", activity_code="400", uom="LS", n=2)
		]
		by_desc = {r["description"]: r for r in api.stream_setup()["suggestions"]["500"]}
		self.assertEqual(by_desc["Fountain pumps"]["activity_code"], "600")
		self.assertEqual(by_desc["Pump vault"]["activity_code"], "400")

	def query_text(self):
		api.stream_setup()
		return self.queries[-1][0]


class TestEstimateBudgetByActivity(unittest.TestCase):
	"""The report reads cost only for a person with permlevel 1 read on the estimate."""

	def setUp(self):
		reset()
		self.report = importlib.import_module(
			"erpnext_enhancements.estimating.report.estimate_budget_by_activity.estimate_budget_by_activity"
		)
		self.doc = make_estimate(
			name="EST-26-0030",
			lines=[
				Row(idx=1, phase_number=500, description="Pump", cost_type="Equipment", activity_code="600", amount=1500.0, cost_amount=1000.0),
				Row(idx=2, phase_number=120, description="Schematic design", cost_type="Labor", activity_code="", amount=1000.0, cost_amount=600.0),
				Row(idx=3, phase_number=500, description="Tile", cost_type="Subcontract", activity_code="800", amount=0, by_others=1),
			],
		)
		self.asked = []

	def access(self, allowed):
		def has_permlevel_access_to(fieldname, df=None, permission_type="read"):
			self.asked.append(fieldname)
			return allowed

		self.doc.__dict__["has_permlevel_access_to"] = has_permlevel_access_to

	def test_with_cost_access(self):
		self.access(True)
		cols, data, message = self.report.execute({"estimate": "EST-26-0030"})
		self.assertIn("check_permission:read", self.doc.calls)
		self.assertEqual(self.asked, ["total_cost"])
		self.assertIn("cost_amount", [c["fieldname"] for c in cols])
		self.assertEqual(
			[(r["activity_title"], r["phases"], r.get("cost_amount"), r["amount"]) for r in data],
			[
				("600 Equipment Set", "500 Mechanical room", 1000.0, 1500.0),
				("Not coded", "120 Schematic design", 600.0, 1000.0),
				("Total", "", 1600.0, 2500.0),
			],
		)
		self.assertIn("1 of 2 lines have no activity code yet", message)

	def test_without_it_the_cost_is_never_read_or_shown(self):
		self.access(False)
		cols, data, message = self.report.execute({"estimate": "EST-26-0030"})
		self.assertNotIn("cost_amount", [c["fieldname"] for c in cols])
		self.assertTrue(all("cost_amount" not in r for r in data))
		self.assertEqual(data[-1]["amount"], 2500.0)
		self.assertIn("Cost is not shown", message)

	def test_no_estimate_no_rows(self):
		cols, data = self.report.execute({})
		self.assertEqual(data, [])
		self.assertTrue(cols)


class TestReviewCustomLine(unittest.TestCase):
	"""review_custom_line: Finance or a project manager settles a custom line (the 2026-12-10 meeting)."""

	def setUp(self):
		reset()
		self.frappe = sys.modules["frappe"]
		self.saved = (self.frappe.get_roles, getattr(self.frappe.db, "sql", None))
		self.roles = ["Finance Team"]
		self.frappe.get_roles = lambda: list(self.roles)
		self.frappe.db.sql = lambda query, *a, **k: [("Fountain pumps",), ("Water treatment equipment",)]
		self.doc = make_estimate(
			name="EST-26-0020",
			project="PRJ-1",
			opportunity=None,
			phases=[Row(phase_number=500, label="Electrical and controls")],
			lines=[
				Row(idx=1, name="row-1", phase_number=500, description="Electrical connection", cost_type="Subcontract", cost_code="", uom="LS", amount=0, review_status="Needs Review"),
				Row(idx=2, name="row-2", phase_number=500, description="Fountain pumps", cost_type="Equipment", cost_code="22 5216", uom="ea", amount=10),
			],
		)
		STORE["Singles"][("Estimating Settings", "custom_line_review")] = 1
		STORE["Estimate Line"] = {"row-1": {"review_status": "Needs Review"}, "row-2": {}}
		STORE["Estimate Template"]["Build"] = {
			"name": "Build",
			"phases": [Row(phase_number=500, label="Mechanical room"), Row(phase_number=600, label="Controls and electrical")],
			"lines": [Row(phase_number=500, description="Water treatment equipment")],
		}

	def tearDown(self):
		self.frappe.get_roles, sql = self.saved
		self.frappe.db.sql = sql

	def test_a_one_off_writes_the_row_only(self):
		out = api.review_custom_line("EST-26-0020", "row-1", "one_off")
		self.assertEqual(
			out, {"review_status": "Approved One-off", "reviewed_by": "estimator@example.com", "reviewed_on": TODAY.isoformat()}
		)
		self.assertEqual(STORE["Estimate Line"]["row-1"], out)
		self.assertIn("approved as a one-off", LOG["comments"][-1])
		self.assertIn("check_permission:read", self.doc.calls)
		self.assertNotIn("estimate.save", self.doc.calls, "the estimate is not saved over")

	def test_the_catalog_takes_it_under_the_phase_of_the_same_name(self):
		out = api.review_custom_line("EST-26-0020", "row-1", "catalog", template="Build")
		self.assertEqual(out["review_status"], "Added to Catalog")
		added = STORE["Estimate Template"]["Build"]["lines"][-1]
		self.assertEqual(added["phase_number"], 600, "Electrical and controls is the template's Controls and electrical, not its 500")
		self.assertEqual(
			{k: added.get(k) for k in ("description", "cost_type", "cost_code", "uom", "include")},
			{"description": "Electrical connection", "cost_type": "Subcontract", "cost_code": "", "uom": "LS", "include": 1},
		)
		self.assertNotIn("unit_cost", added, "never this job's cost")
		self.assertIn("added to template Build, phase 600", LOG["comments"][-1])

	def test_the_catalog_keeps_the_lines_activity_code(self):
		self.doc.lines[0].activity_code = "700"
		api.review_custom_line("EST-26-0020", "row-1", "catalog", template="Build")
		self.assertEqual(STORE["Estimate Template"]["Build"]["lines"][-1]["activity_code"], "700")
		self.doc.lines[0].activity_code = None
		STORE["Estimate Line"]["row-1"] = {"review_status": "Needs Review"}
		STORE["Estimate Template"]["Build"]["lines"] = [Row(phase_number=500, description="Water treatment equipment")]
		api.review_custom_line("EST-26-0020", "row-1", "catalog", template="Build")
		self.assertEqual(STORE["Estimate Template"]["Build"]["lines"][-1]["activity_code"], "")

	def test_a_description_the_template_already_has_is_not_added_twice(self):
		STORE["Estimate Template"]["Build"]["lines"].append(Row(phase_number=600, description="electrical  CONNECTION"))
		api.review_custom_line("EST-26-0020", "row-1", "catalog", template="Build")
		self.assertEqual(len(STORE["Estimate Template"]["Build"]["lines"]), 2)

	def test_refusals(self):
		cases = [
			(("row-2", "one_off"), {}, "Line 2 is not waiting for review"),
			(("row-2", "catalog"), {"template": "Build"}, "Line 2 is not waiting for review"),
			(("row-9", "one_off"), {}, "not on EST-26-0020"),
			(("row-1", "approve"), {}, "one_off or catalog"),
			(("row-1", "catalog"), {}, "Pick the template"),
		]
		for args, kw, words in cases:
			with self.assertRaises(Thrown) as ctx:
				api.review_custom_line("EST-26-0020", *args, **kw)
			self.assertIn(words, str(ctx.exception))
		self.doc.phases = [Row(phase_number=500, label="Water wall and lighting")]
		with self.assertRaises(Thrown) as ctx:
			api.review_custom_line("EST-26-0020", "row-1", "catalog", template="Build")
		self.assertIn("no phase like Water wall and lighting", str(ctx.exception))
		self.assertEqual(STORE["Estimate Line"]["row-1"], {"review_status": "Needs Review"}, "nothing was written")

	def test_a_line_flagged_before_the_switch_went_off_can_still_be_settled(self):
		"""The switch decides whether a save flags a custom line; a flag it left behind is not stranded.

		Switched on, a line flagged, switched off: the line keeps its Needs Review (rules.review_status), so
		refusing here left a chip nobody could clear (the review of v1.900.0)."""
		STORE["Singles"][("Estimating Settings", "custom_line_review")] = 0
		out = api.review_custom_line("EST-26-0020", "row-1", "one_off")
		self.assertEqual(out["review_status"], "Approved One-off")
		self.assertEqual(STORE["Estimate Line"]["row-1"], out)
		STORE["Estimate Line"]["row-1"] = {"review_status": "Needs Review"}
		self.doc.lines[0].review_status = "Needs Review"
		out = api.review_custom_line("EST-26-0020", "row-1", "catalog", template="Build")
		self.assertEqual(out["review_status"], "Added to Catalog")
		self.assertEqual(len(STORE["Estimate Template"]["Build"]["lines"]), 2)

	def test_with_the_switch_off_a_line_never_flagged_is_still_refused(self):
		"""Its own Needs Review is the gate, so turning the switch off opens nothing new to review."""
		STORE["Singles"][("Estimating Settings", "custom_line_review")] = 0
		self.doc.lines[0].review_status = ""
		STORE["Estimate Line"]["row-1"] = {}
		for decision, kw in (("one_off", {}), ("catalog", {"template": "Build"})):
			with self.assertRaises(Thrown) as ctx:
				api.review_custom_line("EST-26-0020", "row-1", decision, **kw)
			self.assertIn("Line 1 is not waiting for review", str(ctx.exception))
		self.assertEqual(STORE["Estimate Line"]["row-1"], {})
		self.assertEqual(len(STORE["Estimate Template"]["Build"]["lines"]), 1)

	def test_only_a_reviewer_and_never_on_a_superseded_revision(self):
		self.roles = ["Estimator"]
		with self.assertRaises(PermissionError_):
			api.review_custom_line("EST-26-0020", "row-1", "one_off")
		self.roles = ["Projects Manager"]
		self.doc.status = "Superseded"
		with self.assertRaises(Thrown) as ctx:
			api.review_custom_line("EST-26-0020", "row-1", "one_off")
		self.assertIn("newest revision", str(ctx.exception))


class TestPortalSpreadsheetFormat(unittest.TestCase):
	"""pay_application_export: Excel by default, CSV with format=csv (the 2026-12-10 meeting), same rows."""

	def setUp(self):
		reset()
		self.frappe = sys.modules["frappe"]
		self.calls = []
		csv_mod = types.ModuleType("frappe.utils.csvutils")
		csv_mod.build_csv_response = lambda data, filename: self.calls.append(("csv", data, filename))
		xlsx_mod = types.ModuleType("frappe.utils.xlsxutils")
		xlsx_mod.build_xlsx_response = lambda data, filename: self.calls.append(("xlsx", data, filename))
		self.modules = {"frappe.utils.csvutils": csv_mod, "frappe.utils.xlsxutils": xlsx_mod}
		self.saved_modules = {k: sys.modules.get(k) for k in self.modules}
		sys.modules.update(self.modules)
		from erpnext_enhancements.estimating import pay_app_export

		self.ex = pay_app_export
		self.saved_ex = (pay_app_export.rows, pay_app_export.filename)
		pay_app_export.rows = lambda app, lines: [["Item", "Description of work"], ["1.1", "Pumps"]]
		pay_app_export.filename = lambda app: "PAY-26-0009 application 2"
		self.saved_get_doc = self.frappe.get_doc
		self.checks = []
		test = self

		class App:
			lines = []

			def as_dict(self):
				return {"name": "PAY-26-0009"}

			def check_permission(self, ptype):
				test.checks.append(ptype)

		self.frappe.get_doc = lambda doctype, name=None: App()

	def tearDown(self):
		self.frappe.get_doc = self.saved_get_doc
		self.ex.rows, self.ex.filename = self.saved_ex
		for k, v in self.saved_modules.items():
			if v is None:
				sys.modules.pop(k, None)
			else:
				sys.modules[k] = v

	def test_excel_by_default_csv_on_request_same_rows(self):
		api.pay_application_export("PAY-26-0009")
		api.pay_application_export("PAY-26-0009", format=" CSV ")
		api.pay_application_export("PAY-26-0009", format="pdf")
		self.assertEqual([c[0] for c in self.calls], ["xlsx", "csv", "xlsx"], "anything else is the Excel sheet")
		self.assertEqual(self.calls[0][1:], self.calls[1][1:])
		self.assertEqual(self.checks, ["read", "read", "read"])


class TestChangeOrderRequest(unittest.TestCase):
	"""decide_change_order_request and New Revision on a project's estimate (the 2026-12-10 meeting)."""

	def setUp(self):
		reset()
		self.frappe = sys.modules["frappe"]
		self.saved = (self.frappe.has_permission, getattr(self.frappe, "copy_doc", None))
		self.perm_calls = []
		self.denied = set()

		def has_permission(doctype, ptype="read", doc=None, throw=False, **k):
			self.perm_calls.append((doctype, ptype))
			if (doctype, ptype) in self.denied:
				if throw:
					raise PermissionError_(doctype)
				return False
			return True

		self.frappe.has_permission = has_permission
		self.approvals = []
		self.saved_module = sys.modules.get("erpnext_enhancements.api.change_order")
		module = types.ModuleType("erpnext_enhancements.api.change_order")
		module.record_customer_approval = lambda name, how: self.approvals.append((name, how))
		sys.modules["erpnext_enhancements.api.change_order"] = module
		STORE["Change Order"] = {}
		self.doc = make_estimate(
			name="EST-26-0030",
			project="PRJ-1",
			opportunity=None,
			status="Issued",
			quotation="SAL-QTN-0001",
			revision=2,
			title="Add a <b>bubbler</b>",
			phases=[
				Row(phase_number=100, label="Design and planning", amount=0),
				Row(phase_number=500, label="Mechanical room", scope_text="Pumps & filters.\nOne vault.", amount=3000),
			],
		)

	def tearDown(self):
		self.frappe.has_permission, copy_doc = self.saved
		self.frappe.copy_doc = copy_doc
		if self.saved_module is None:
			sys.modules.pop("erpnext_enhancements.api.change_order", None)
		else:
			sys.modules["erpnext_enhancements.api.change_order"] = self.saved_module

	def test_approved_makes_the_change_order_and_records_how(self):
		out = api.decide_change_order_request("EST-26-0030", "approved", how="Signed by email")
		co = STORE["Change Order"][out["change_order"]]
		self.assertEqual(out["status"], "Approved")
		self.assertEqual((co["project"], co["cause"], co["cost_impact"]), ("PRJ-1", "Customer Request", 3000.0))
		self.assertEqual(co["client_request_description"], "<p>Add a &lt;b&gt;bubbler&lt;/b&gt;</p>")
		self.assertEqual(co["scope_addendum"], "<p><b>Mechanical room</b></p><p>Pumps &amp; filters.<br>One vault.</p>")
		for words in ("EST-26-0030", "revision 2", "SAL-QTN-0001"):
			self.assertIn(words, co["cost_basis"])
		self.assertEqual(self.approvals, [(out["change_order"], "Signed by email")])
		self.assertEqual(STORE["Estimate"]["EST-26-0030"]["status"], "Approved")
		self.assertEqual(STORE["Estimate"]["EST-26-0030"]["change_order"], out["change_order"])
		self.assertIn(("Change Order", "create"), self.perm_calls)
		self.assertIn(("Change Order", "submit"), self.perm_calls)
		self.assertIn("check_permission:write", self.doc.calls)
		self.assertIn("Signed by email", LOG["comments"][-1])

	def test_not_approved_keeps_the_reason_and_makes_nothing(self):
		out = api.decide_change_order_request("EST-26-0030", "not_approved", note="Over <budget>")
		self.assertEqual(out, {"status": "Not Approved", "change_order": None})
		self.assertEqual(STORE["Estimate"]["EST-26-0030"]["status"], "Not Approved")
		self.assertIn("Over &lt;budget&gt;", LOG["comments"][-1])
		self.assertEqual(STORE["Change Order"], {})

	def test_refusals_make_nothing(self):
		def refused(words, exc=Thrown, **kw):
			args = dict(estimate="EST-26-0030", decision="approved", how="Signed by email")
			args.update(kw)
			with self.assertRaises(exc) as ctx:
				api.decide_change_order_request(**args)
			self.assertIn(words, str(ctx.exception))

		refused("Say how", how="  ")
		refused("Cause must be one of", cause="Weather")
		refused("approved or not_approved", decision="maybe")
		self.denied.add(("Change Order", "create"))
		refused("Change Order", exc=PermissionError_)
		self.denied.clear()
		self.doc.lines = self.doc.lines + [Row(idx=5, phase_number=500, description="Electrical connection", amount=0)]
		refused("leave them out")
		self.doc.lines = self.doc.lines[:-1]
		STORE["Estimate"]["EST-26-0031"] = {"previous_revision": "EST-26-0030"}
		refused('newer one, <a href="/desk/Estimate/EST-26-0031">EST-26-0031</a>')
		del STORE["Estimate"]["EST-26-0031"]
		self.doc.status = STORE["Estimate"]["EST-26-0030"]["status"] = "Not Approved"
		refused("already marked Not Approved")
		self.doc.status = STORE["Estimate"]["EST-26-0030"]["status"] = "Issued"
		self.doc.project = None
		refused("Only an estimate on a project")
		self.assertEqual(STORE["Change Order"], {})
		self.assertEqual(self.approvals, [])

	def revise(self):
		self.copies = []

		def copy_doc(doc):
			new = FakeDoc("Estimate", **{k: v for k, v in doc.__dict__["_f"].items() if k != "name"})
			self.copies.append(new)
			return new

		self.frappe.copy_doc = copy_doc
		return api.new_revision("EST-26-0030")

	def test_a_not_approved_request_is_revised_and_keeps_its_status(self):
		self.doc.status = "Not Approved"
		name = self.revise()
		self.assertEqual(self.doc.status, "Not Approved", "the revision list shows it was turned down")
		self.assertIn("Revised after it was not approved", LOG["comments"][-1])
		new = self.copies[0]
		self.assertEqual((new.name, new.status, new.revision, new.previous_revision), (name, "Draft", 3, "EST-26-0030"))
		self.assertTrue(new.flags.review_copied, "the line reviews carry over")

	def test_an_open_request_is_superseded_and_an_approved_one_is_not_revised(self):
		self.revise()
		self.assertEqual(self.doc.status, "Superseded")
		self.doc.status = "Approved"
		self.doc.change_order = "PRJ-1-CO-001"
		with self.assertRaises(Thrown) as ctx:
			self.revise()
		self.assertIn("PRJ-1-CO-001", str(ctx.exception))

	def test_a_revision_that_already_has_a_newer_one_is_refused_and_named(self):
		# The PR #1595 review: the refusal named nothing to open, so a revised Not Approved revision was a dead end.
		self.doc.status = "Not Approved"
		STORE["Estimate"]["EST-26-0031"] = {"previous_revision": "EST-26-0030"}
		with self.assertRaises(Thrown) as ctx:
			self.revise()
		self.assertIn('already has a newer one, <a href="/desk/Estimate/EST-26-0031">EST-26-0031</a>', str(ctx.exception))

	def test_a_decision_another_tab_committed_first_stops_the_second(self):
		# The PR #1595 review: two tabs could each make a change order. The status is read under a row lock,
		# so the second request sees the first one's committed decision, not the estimate it loaded.
		reads = []
		db = self.frappe.db
		plain = type(db).get_value

		def get_value(this, doctype, filters, fields="name", **k):
			reads.append((doctype, fields, k.get("for_update")))
			return plain(this, doctype, filters, fields, **k)

		type(db).get_value = get_value
		try:
			STORE["Estimate"]["EST-26-0030"]["status"] = "Approved"  # committed by the other tab
			with self.assertRaises(Thrown) as ctx:
				api.decide_change_order_request("EST-26-0030", "approved", how="Signed by email")
		finally:
			type(db).get_value = plain
		self.assertEqual(self.doc.status, "Issued", "this request had loaded it undecided")
		self.assertIn("already marked Approved", str(ctx.exception))
		self.assertIn(("Estimate", "status", True), reads)
		self.assertEqual(STORE["Change Order"], {})
		self.assertEqual(self.approvals, [])

	def test_an_accepted_request_can_be_decided(self):
		self.doc.status = STORE["Estimate"]["EST-26-0030"]["status"] = "Accepted"
		out = api.decide_change_order_request("EST-26-0030", "not_approved", note="Over budget")
		self.assertEqual(out["status"], "Not Approved")


if __name__ == "__main__":
	unittest.main()
