"""Bench-free tests for estimating B8: a certified Pay Application becomes a draft Sales Invoice.

Two halves, in made-up numbers:

* **The arithmetic** (``estimating/invoice_math.py``, no frappe). A five-application job is priced by the
  real engine (``pay_app_math.price_application``), chained exactly as the controller chains it, and each
  application is turned into an invoice plan: a first application, a later one, a short certification,
  a partial retainage release, a pure release and a final. Each invoice bills the amount certified, to
  the cent (the operations manager, 2026-12-01): a short certification bills each of its own lines and retainage rows at the
  same fraction and carries the rest into the next application, whose line 8 includes it. The invoices
  together equal everything certified, which is line 6 once the job is billed out: nothing is billed
  twice and nothing is lost, also across two short certifications in a row.
* **The glue** (``estimating/invoicing.py``) against an in-memory frappe stub installed in
  ``setUpModule`` (so this file has its own CI step): the switch off does nothing; an unset or unusable
  Retainage Receivable account makes no invoice but never stops the certify; the invoice is a draft with
  no tax template, rounding off, one line per moved line and the retainage charge rows; a total that
  disagrees with the G702 is refused and rolled back; canceling deletes a draft invoice and is refused
  while the invoice is submitted.

Run: python -m unittest erpnext_enhancements.tests.test_pay_app_invoice -v
"""

import ast
import importlib
import pathlib
import sys
import types
import unittest

from erpnext_enhancements.estimating import invoice_math as im
from erpnext_enhancements.estimating import pay_app_math as pm

ROOT = pathlib.Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------------------------------------- the job

SCHEDULE = {
	"contract_sum": 100000,
	"retainage_applies": 1,
	"retainage_pct": 10,
	"stored_retainage_pct": 10,
	"stored_materials": 1,
	"steps": [],
}
BASE = [
	{"line_key": "a", "item_no": "1.1", "description": "Basin shell", "scheduled_value": 50000},
	{"line_key": "b", "item_no": "1.2", "description": "Pump vault", "scheduled_value": 30000},
	{"line_key": "c", "item_no": "2.1", "description": "Lighting", "scheduled_value": 20000},
]


def price_chain(steps):
	"""Price each step the way the controller does: previous work, held retainage and releases by line key,
	line 7 from what the earlier applications were certified for. Returns the stored applications."""
	stored = []
	for step in steps:
		prev = stored[-1] if stored else None
		previous_work = (
			{
				r["line_key"]: {
					"work": r["work_completed_to_date"],
					"retainage_work": r["retainage_work"],
					"released": r["retainage_released_to_date"],
				}
				for r in prev["lines"]
			}
			if prev
			else {}
		)
		lines = []
		for base in BASE:
			key = base["line_key"]
			lines.append(
				dict(
					base,
					this_period_pct=step.get("pct", {}).get(key, 0),
					stored=step.get("stored", {}).get(key, 0),
					retainage_release=step.get("release", {}).get(key, 0),
				)
			)
		application = {
			"application_type": step.get("type", pm.PROGRESS),
			"less_previous_certificates": pm.next_previous_certificates(prev["app"] if prev else None),
		}
		priced = pm.price_application(SCHEDULE, application, lines, previous_work)
		totals = priced["totals"]
		due = totals["current_payment_due"]
		app = dict(totals, application_type=application["application_type"])
		app["amount_certified"] = step.get("certified", due)
		priced_lines = [
			dict(r, item_no=b["item_no"], description=b["description"])
			for r, b in zip(priced["lines"], BASE, strict=False)
		]
		stored.append({"app": app, "lines": priced_lines})
	return stored


def plans(stored):
	"""Each application's invoice plan, with what the one before left uncertified carried into it."""
	out = []
	carried = None
	for i, entry in enumerate(stored):
		prev = stored[i - 1] if i else None
		plan = im.plan_invoice(
			entry["app"],
			entry["lines"],
			prev["app"] if prev else None,
			{r["line_key"]: r for r in prev["lines"]} if prev else None,
			carried=carried,
		)
		carried = plan["carried_out"]
		out.append(plan)
	return out


STEPS = [
	# 1. First application: 20% of the basin, 10% of the vault, 2,000.00 of fixtures stored for lighting.
	{"pct": {"a": 20, "b": 10}, "stored": {"c": 2000}},
	# 2. Later application, certified 1,500.00 short: more work, half the stored fixtures installed.
	{"pct": {"a": 30, "c": 25}, "stored": {"c": 1000}, "short": 1500},
	# 3. Progress with a partial release: the vault finishes, half its retainage released.
	{"pct": {"a": 30, "b": 90}, "stored": {"c": 1000}, "release": {"b": 1500}},
	# 4. A pure Retainage Release application: no work, 1,000.00 more released on the basin.
	{"type": pm.RELEASE, "stored": {"c": 1000}, "release": {"a": 1000}},
	# 5. Final: everything finished, nothing stored, every cent still held released.
	{"type": pm.FINAL, "pct": {"a": 20, "c": 75}},
]


def job(steps_in=None):
	"""The five applications, each one marked ``short`` certified that much below its payment due."""
	steps = []
	for step in steps_in or STEPS:
		step = dict(step)
		short = step.pop("short", None)
		if short:
			due = price_chain([*steps, step])[-1]["app"]["current_payment_due"]
			step["certified"] = pm.dollars(pm.cents(due) - pm.cents(short))
		steps.append(step)
	return price_chain(steps)


class InvoiceArithmetic(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.stored = job()
		cls.plans = plans(cls.stored)

	def test_first_application_by_hand(self):
		plan = self.plans[0]
		# 10,000 + 3,000 of work and 2,000 stored; retainage 10% of each, 1,500 in all.
		self.assertEqual(
			[(i["line_key"], i["amount"]) for i in plan["items"]],
			[("a", 10000.0), ("b", 3000.0), ("c", 2000.0)],
		)
		self.assertEqual(plan["retainage_held"], -1500.0)
		self.assertEqual(plan["retainage_released"], 0.0)
		self.assertEqual(plan["grand_total"], 13500.0)
		self.assertEqual(plan["grand_total"], self.stored[0]["app"]["current_payment_due"])
		self.assertIsNone(plan["refusal"])

	def test_later_application_counts_stored_material_once(self):
		plan = self.plans[1]
		lighting = next(i for i in plan["items"] if i["line_key"] == "c")
		# 25% of 20,000 installed, and 1,000 of the stored 2,000 moved into it: the line bills 4,000 more.
		self.assertEqual(lighting["this_period"], 5000.0)
		self.assertEqual(lighting["stored_change"], -1000.0)
		# certified short, so part of that 4,000 waits for the next application
		self.assertEqual(pm.cents(lighting["amount"]) + pm.cents(lighting["not_certified"]), 400000)
		self.assertIn("installed from stored materials", im.item_description(lighting))
		self.assertIn("not certified, carried to the next application", im.item_description(lighting))

	def test_short_certification_invoices_the_amount_certified(self):
		app = self.stored[1]["app"]
		plan = self.plans[1]
		self.assertEqual(pm.cents(app["current_payment_due"]) - pm.cents(app["amount_certified"]), 150000)
		self.assertEqual(plan["grand_total"], app["amount_certified"])
		self.assertEqual(plan["expected_total"], app["amount_certified"])
		self.assertEqual(plan["shortfall"], 1500.0)
		self.assertEqual(plan["carried_in"], 0.0)
		out = plan["carried_out"]
		carried = sum(out["lines"].values()) + out["held"] + out["released"]
		self.assertEqual(carried, 150000)  # exactly what line 7 will leave out of the next application

	def test_retainage_on_the_uncertified_part_is_not_booked(self):
		app, prev, plan = self.stored[1]["app"], self.stored[0]["app"], self.plans[1]
		full_held = -(pm.cents(app["total_retainage"]) - pm.cents(prev["total_retainage"]))
		billed_held = pm.cents(plan["retainage_held"])
		self.assertLess(abs(billed_held), abs(full_held))  # less retainage than the full application
		self.assertEqual(billed_held + plan["carried_out"]["held"], full_held)
		# the same fraction as the lines, to within the cent the largest remainder hands out
		ratio = pm.cents(app["amount_certified"]) / pm.cents(app["current_payment_due"])
		self.assertLessEqual(abs(billed_held - full_held * ratio), 1)
		for item in plan["items"]:
			whole = pm.cents(item["amount"]) + pm.cents(item["not_certified"])
			self.assertLessEqual(abs(pm.cents(item["amount"]) - whole * ratio), 1)

	def test_next_application_bills_what_was_left_uncertified(self):
		app = self.stored[2]["app"]
		plan = self.plans[2]
		self.assertEqual(plan["carried_in"], 1500.0)
		# certified in full, it bills its whole line 8, the 1,500.00 included
		self.assertEqual(plan["grand_total"], app["current_payment_due"])
		self.assertEqual(plan["carried_out"]["lines"], {})
		self.assertEqual((plan["carried_out"]["held"], plan["carried_out"]["released"]), (0, 0))
		self.assertTrue(any(i["carried_in"] for i in plan["items"]))

	def test_partial_release_is_its_own_row(self):
		plan = self.plans[2]
		self.assertEqual(plan["retainage_released"], 1500.0)
		app, prev = self.stored[2]["app"], self.stored[1]["app"]
		change = pm.cents(app["total_retainage"]) - pm.cents(prev["total_retainage"])
		# The two rows net to the change in G702 line 5, released and held together.
		carried = self.plans[1]["carried_out"]["held"]  # application 2's uncertified retainage, booked now
		self.assertEqual(
			pm.cents(plan["retainage_held"]) + pm.cents(plan["retainage_released"]), -change + carried
		)

	def test_pure_release_bills_only_the_release(self):
		plan = self.plans[3]
		self.assertEqual(plan["items"], [])
		self.assertEqual(plan["retainage_held"], 0.0)
		self.assertEqual(plan["retainage_released"], 1000.0)
		self.assertEqual(plan["grand_total"], 1000.0)
		self.assertIsNone(plan["refusal"])

	def test_final_releases_everything_held(self):
		final, plan = self.stored[4]["app"], self.plans[4]
		self.assertEqual(final["total_retainage"], 0.0)
		self.assertEqual(final["retainage_released_to_date"], final["total_completed_stored"] / 10)
		self.assertGreater(plan["retainage_released"], 0)
		self.assertEqual(pm.cents(plan["grand_total"]), pm.cents(final["current_payment_due"]))

	def test_every_invoice_bills_the_amount_certified_to_the_cent(self):
		for i, (entry, plan) in enumerate(zip(self.stored, self.plans, strict=True)):
			with self.subTest(application=i + 1):
				app = entry["app"]
				gross = sum(pm.cents(it["amount"]) for it in plan["items"])
				total = gross + pm.cents(plan["retainage_held"]) + pm.cents(plan["retainage_released"])
				self.assertEqual(total, pm.cents(plan["grand_total"]))
				self.assertEqual(pm.cents(plan["grand_total"]), pm.cents(app["amount_certified"]))

	def test_invoices_to_date_are_line_7_of_the_next_application(self):
		for i in range(1, len(self.stored)):
			with self.subTest(application=i + 1):
				invoiced = sum(pm.cents(p["grand_total"]) for p in self.plans[:i])
				self.assertEqual(invoiced, pm.cents(self.stored[i]["app"]["less_previous_certificates"]))

	def test_invoices_together_are_line_6_to_date(self):
		invoiced = sum(pm.cents(p["grand_total"]) for p in self.plans)
		final = self.stored[-1]["app"]
		self.assertEqual(invoiced, pm.cents(final["total_earned_less_retainage"]))
		self.assertEqual(invoiced, pm.cents(final["contract_sum_to_date"]))  # retainage all released
		gross = sum(pm.cents(i["amount"]) for p in self.plans for i in p["items"])
		self.assertEqual(gross, pm.cents(final["total_completed_stored"]))  # every line billed once, in full

	def test_two_short_certifications_in_a_row(self):
		steps = [dict(s) for s in STEPS]
		steps[2]["short"] = 700  # the partial-release application is certified short too
		stored = job(steps)
		got = plans(stored)
		self.assertEqual(got[2]["carried_in"], 1500.0)
		self.assertEqual(got[2]["shortfall"], 700.0)
		self.assertEqual(got[3]["carried_in"], 700.0)
		for entry, plan in zip(stored, got, strict=True):
			self.assertEqual(pm.cents(plan["grand_total"]), pm.cents(entry["app"]["amount_certified"]))
		final = stored[-1]["app"]
		self.assertEqual(
			sum(pm.cents(p["grand_total"]) for p in got), pm.cents(final["contract_sum_to_date"])
		)
		self.assertEqual(got[-1]["carried_out"]["lines"], {})

	def test_a_carried_amount_that_line_7_does_not_explain_is_refused(self):
		entry, prev = self.stored[2], self.stored[1]
		wrong = dict(self.plans[1]["carried_out"], held=self.plans[1]["carried_out"]["held"] + 1)
		with self.assertRaises(im.InvoiceMismatch):
			im.plan_invoice(
				entry["app"],
				entry["lines"],
				prev["app"],
				{r["line_key"]: r for r in prev["lines"]},
				carried=wrong,
			)

	def test_apportion_is_exact_with_mixed_signs(self):
		for parts, target in (([1000, -300, 501], 600), ([1, 1, 1], 2), ([-150, 1500], 0), ([999], 333)):
			with self.subTest(parts=parts, target=target):
				shares = im.apportion(parts, target)
				self.assertEqual(sum(shares), target)
				for part, share in zip(parts, shares, strict=True):
					self.assertLess(abs(share - part * target / sum(parts)), 1)
		self.assertEqual(im.apportion([5, 7], 12), [5, 7])

	def test_a_wrong_stored_figure_is_refused(self):
		entry = self.stored[0]
		app = dict(entry["app"], current_payment_due=entry["app"]["current_payment_due"] + 0.01)
		with self.assertRaises(im.InvoiceMismatch):
			im.plan_invoice(app, entry["lines"])

	def test_negative_total_is_refused(self):
		# Certify refuses a negative line 8, so this is the engine's own guard for any other caller.
		lines = [{"line_key": "a", "total_completed": -1000}]
		app = {
			"current_payment_due": -900,
			"total_earned_less_retainage": -900,
			"total_retainage": -100,
		}
		self.assertEqual(im.plan_invoice(app, lines)["refusal"][0], im.NEGATIVE)

	def test_nothing_to_bill_is_refused(self):
		self.assertEqual(im.plan_invoice({}, [])["refusal"][0], im.NOTHING)

	def test_certified_for_nothing_makes_no_invoice_and_carries_everything(self):
		entry = self.stored[0]
		plan = im.plan_invoice(dict(entry["app"], amount_certified=0), entry["lines"])
		self.assertEqual(plan["refusal"][0], im.NOTHING)
		out = plan["carried_out"]
		self.assertEqual(sum(out["lines"].values()) + out["held"] + out["released"], 1350000)


# ---------------------------------------------------------------------------------------------- the glue


class Thrown(Exception):
	pass


STATE = {}


def reset_state(**over):
	STATE.clear()
	STATE.update(
		{
			"settings": {
				"progress_billing_enabled": 1,
				"retainage_receivable_account": "1320 - Retainage - EX",
				"cpa_confirmed_by": "Example CPA",
				"cpa_confirmed_on": "2026-12-01",
				"cpa_note": "No sales tax on progress invoices for build work; retainage receivable.",
			},
			"accounts": {
				"1320 - Retainage - EX": {
					"company": "Example Co",
					"is_group": 0,
					"account_type": "",
					"root_type": "Asset",
					"disabled": 0,
				}
			},
			"invoices": {},  # name -> {"docstatus", "custom_pay_application"}
			"set_values": [],
			"deleted": [],
			"messages": [],
			"rollbacks": 0,
			"new_docs": 0,
			"skew": 0,  # cents the fake invoice gets wrong
			"customer_template": "Utah Sales Tax",
			"closed": {},  # ERPNext check -> the refusal it raises for a closed date
			"has_column": True,
			"locked_reads": [],
			"check_args": {},
			"frozen_till": None,  # Company.accounts_frozen_till_date
			"closed_period": None,  # a closed Accounting Period for Sales Invoice over the date
			"wip_entries": {},  # cheque_no -> Journal Entry name, not canceled
		}
	)
	STATE.update(over)


class Obj(dict):
	def __getattr__(self, key):
		return self.get(key)

	def __setattr__(self, key, value):
		self[key] = value

	def set(self, key, value):
		self[key] = value


class FakeMeta:
	def has_field(self, name):
		return name == "custom_pay_application"


class FakeInvoice(Obj):
	def __init__(self):
		super().__init__(items=[], taxes=[], docstatus=0)
		object.__setattr__(self, "flags", types.SimpleNamespace(dont_auto_add_taxes=False))
		object.__setattr__(self, "meta", FakeMeta())

	def append(self, table, row):
		row = Obj(row)
		self[table].append(row)
		return row

	def run_method(self, method):
		if method == "set_missing_values":
			self.selling_price_list = "Standard Selling"
			self.currency = "USD"
			self.taxes_and_charges = STATE["customer_template"]  # what ERPNext copies from the customer
		elif method == "calculate_taxes_and_totals":
			self._total()

	def _total(self):
		cents = sum(pm.cents(r.rate) for r in self["items"]) + sum(pm.cents(t.tax_amount) for t in self.taxes)
		self.grand_total = pm.dollars(cents + STATE["skew"])

	def insert(self, ignore_permissions=False):
		self._total()
		self.taxes_and_charges = STATE["customer_template"]  # refilled in validate
		self.name = f"SINV-{len(STATE['invoices']) + 1:04d}"
		self.ignore_permissions_used = ignore_permissions
		STATE["invoices"][self.name] = {"docstatus": 0, "custom_pay_application": self.custom_pay_application}
		STATE["last"] = self
		return self

	def db_set(self, field, value, **k):
		self[field] = value


def install_frappe():
	frappe = types.ModuleType("frappe")
	frappe._ = lambda s: s

	def throw(msg, *a, **k):
		raise Thrown(msg)

	frappe.throw = throw
	frappe.msgprint = lambda msg, **k: STATE["messages"].append(msg)
	frappe.whitelist = lambda **k: (lambda fn: fn)
	frappe.has_permission = lambda *a, **k: True
	frappe.log_error = lambda **k: None
	frappe.get_traceback = lambda: ""
	frappe.get_cached_value = lambda doctype, name, field: "USD"

	def new_doc(doctype):
		STATE["new_docs"] += 1
		return FakeInvoice()

	frappe.new_doc = new_doc
	frappe.get_doc = lambda doctype, name: STATE["apps"][name]

	def get_all(doctype, filters=None, pluck=None, **k):
		if doctype != "Sales Invoice":
			return []
		return [
			n
			for n, r in STATE["invoices"].items()
			if r.get("custom_pay_application") == filters.get("custom_pay_application")
			and r["docstatus"] < 2
			and not r.get("is_return")
		]

	frappe.get_all = get_all

	def delete_doc(doctype, name, **k):
		STATE["deleted"].append((doctype, name))
		STATE["invoices"].pop(name, None)

	frappe.delete_doc = delete_doc

	class DB:
		def get_single_value(self, doctype, field):
			return STATE["settings"].get(field)

		def get_value(self, doctype, name, field=None, as_dict=False, for_update=False, **k):
			if for_update:
				STATE["locked_reads"].append((doctype, name))
			if doctype == "Sales Invoice" and isinstance(name, dict):
				if for_update:
					raise AssertionError("a locking read on an unindexed column locks the table")
				found = [
					n for n, r in STATE["invoices"].items() if r.get("amended_from") == name["amended_from"]
				]
				return found[0] if found else None
			if doctype == "Company":
				return STATE["frozen_till"] if field == "accounts_frozen_till_date" else "USD"
			if doctype == "Journal Entry":
				return STATE["wip_entries"].get(name.get("cheque_no"))
			if doctype == "Account":
				row = STATE["accounts"].get(name)
				return Obj(row) if row else None
			if doctype == "Sales Invoice":
				row = STATE["invoices"].get(name)
				return row and row.get(field or "docstatus")
			if doctype == "Schedule of Values":
				return "Example Co"
			if doctype == "Item":
				return Obj(stock_uom="Nos")
			if doctype == "Pay Application":
				return STATE["apps"][name].get(field)
			return None

		def exists(self, doctype, name=None):
			return True

		def sql(self, query, values=None, **k):
			if "`tabAccounting Period`" in query:
				STATE["check_args"]["accounting_period"] = values
				return [[STATE["closed_period"]]] if STATE["closed_period"] else []
			return []

		def has_column(self, doctype, column):
			assert doctype == "Sales Invoice", doctype  # a doctype, never "tabSales Invoice"
			return STATE["has_column"]

		def set_value(self, doctype, name, field, value=None, **k):
			STATE["set_values"].append((doctype, name, field, value))
			if doctype == "Pay Application" and name in STATE.get("apps", {}):
				STATE["apps"][name][field] = value

		def savepoint(self, name):
			STATE["savepoint"] = name

		def rollback(self, save_point=None):
			STATE["rollbacks"] += 1

	frappe.db = DB()
	utils = types.ModuleType("frappe.utils")
	utils.escape_html = lambda s: str(s).replace("<", "&lt;").replace(">", "&gt;")
	utils.nowdate = lambda: "2026-12-01"
	utils.strip_html = lambda s: str(s).replace("<b>", "").replace("</b>", "")
	frappe.utils = utils
	frappe._dict = Obj
	frappe.local = types.SimpleNamespace(message_log=[])
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")

	class Document(Obj):
		pass

	document.Document = Document
	frappe.model = model
	model.document = document
	for name, mod in (
		("frappe", frappe),
		("frappe.utils", utils),
		("frappe.model", model),
		("frappe.model.document", document),
	):
		sys.modules[name] = mod
	install_erpnext()


ERPNEXT_MODULES = (
	"erpnext",
	"erpnext.accounts",
	"erpnext.accounts.utils",
	"erpnext.accounts.general_ledger",
	"erpnext.accounts.doctype",
	"erpnext.accounts.doctype.accounting_period",
	"erpnext.accounts.doctype.accounting_period.accounting_period",
)


def install_erpnext():
	"""ERPNext's own closed-period checks, each raising what STATE["closed"] says (after queuing a red
	message, as frappe.throw does)."""
	mods = {name: types.ModuleType(name) for name in ERPNEXT_MODULES}

	def check(key):
		def run(*a, **k):
			STATE["check_args"].setdefault(key, (a, k))
			if key in STATE["closed"]:
				sys.modules["frappe"].local.message_log.append({"message": STATE["closed"][key]})
				raise Thrown(STATE["closed"][key])

		return run

	mods["erpnext.accounts.utils"].get_fiscal_year = check("fiscal_year")
	mods["erpnext.accounts.general_ledger"].check_freezing_date = check("frozen")
	mods["erpnext.accounts.general_ledger"].validate_against_pcv = check("pcv")
	period = mods["erpnext.accounts.doctype.accounting_period.accounting_period"]
	period.validate_accounting_period_on_doc_save = check("accounting_period")
	sys.modules.update(mods)


def setUpModule():
	install_frappe()
	global invoicing, seed, settings_mod
	seed = importlib.import_module("erpnext_enhancements.estimating.seed")
	invoicing = importlib.reload(importlib.import_module("erpnext_enhancements.estimating.invoicing"))
	seed.hold_zero_price = lambda price_list: STATE.__setitem__("held_price", price_list)
	invoicing.seed.hold_zero_price = seed.hold_zero_price
	settings_mod = importlib.reload(
		importlib.import_module(
			"erpnext_enhancements.estimating.doctype.progress_billing_settings.progress_billing_settings"
		)
	)


def tearDownModule():
	for name in ("frappe", "frappe.utils", "frappe.model", "frappe.model.document", *ERPNEXT_MODULES):
		sys.modules.pop(name, None)


class FakeApp(Obj):
	def add_comment(self, kind, text):
		self.setdefault("comments", []).append(text)

	def check_permission(self, perm):
		return None


def make_apps():
	"""The job above as stored Pay Applications, PAY-1 .. PAY-5, chained by previous_application."""
	stored = job()
	apps = {}
	for i, entry in enumerate(stored, start=1):
		apps[f"PAY-{i}"] = FakeApp(
			entry["app"],
			name=f"PAY-{i}",
			docstatus=1,
			application_no=i,
			period_to=f"2026-0{i}-28",
			schedule_of_values="SOV-1",
			project="PRJ-00001",
			customer="Example Customer",
			previous_application=f"PAY-{i - 1}" if i > 1 else None,
			sales_invoice=None,
			lines=[Obj(r) for r in entry["lines"]],
		)
	return apps


class InvoiceGlue(unittest.TestCase):
	def setUp(self):
		reset_state()
		STATE["apps"] = make_apps()

	def certify(self, name):
		return invoicing.on_certify(STATE["apps"][name])

	def test_switch_off_does_nothing(self):
		STATE["settings"]["progress_billing_enabled"] = 0
		self.assertIsNone(self.certify("PAY-1"))
		self.assertEqual(STATE["new_docs"], 0)
		self.assertEqual(STATE["messages"], [])
		self.assertNotIn("comments", STATE["apps"]["PAY-1"])

	def test_unsaved_settings_read_as_off(self):
		STATE["settings"] = {}
		self.assertFalse(invoicing.enabled())
		STATE["settings"] = {"progress_billing_enabled": "Example Co"}
		self.assertFalse(invoicing.enabled())

	def test_unset_account_makes_no_invoice_and_never_stops_the_certify(self):
		STATE["settings"]["retainage_receivable_account"] = None
		self.assertIsNone(self.certify("PAY-1"))  # no raise: the application stays certified
		self.assertEqual(STATE["new_docs"], 0)
		self.assertIn("Pick the Retainage Receivable account", STATE["messages"][0])
		self.assertIn("Certified without a Sales Invoice", STATE["apps"]["PAY-1"]["comments"][0])

	def test_receivable_account_type_is_refused(self):
		STATE["accounts"]["1320 - Retainage - EX"]["account_type"] = "Receivable"
		self.assertIsNone(self.certify("PAY-1"))
		self.assertIn("account type Receivable", STATE["messages"][0])

	def test_other_account_problems(self):
		cases = {
			"company": ("Other Co", "belongs to"),
			"is_group": (1, "is a group"),
			"disabled": (1, "disabled"),
			"root_type": ("Income", "must be an Asset"),
		}
		for field, (value, words) in cases.items():
			with self.subTest(field=field):
				row = dict(STATE["accounts"]["1320 - Retainage - EX"], **{field: value})
				STATE["accounts"]["bad"] = row
				self.assertIn(words, invoicing.account_problem("bad", "Example Co"))
		self.assertIn("does not exist", invoicing.account_problem("missing", "Example Co"))
		self.assertIsNone(invoicing.account_problem("1320 - Retainage - EX", "Example Co"))

	def test_first_invoice_is_a_draft_without_tax(self):
		name = self.certify("PAY-1")
		si = STATE["last"]
		self.assertEqual(name, "SINV-0001")
		self.assertEqual(si.docstatus, 0)
		self.assertTrue(si.ignore_permissions_used)
		self.assertEqual(si.customer, "Example Customer")
		self.assertEqual(si.project, "PRJ-00001")
		self.assertEqual(si.custom_pay_application, "PAY-1")
		self.assertEqual(si.disable_rounded_total, 1)
		self.assertEqual((si.posting_date, si.set_posting_time), ("2026-01-28", 1))  # the period's end
		self.assertEqual(si.ignore_pricing_rule, 1)
		self.assertIn("application 1", si.remarks)
		self.assertIsNone(si.taxes_and_charges)  # refilled by validate, cleared again
		self.assertTrue(si.flags.dont_auto_add_taxes)
		self.assertEqual([t.account_head for t in si.taxes], ["1320 - Retainage - EX"])
		self.assertEqual([(t.charge_type, t.tax_amount) for t in si.taxes], [("Actual", -1500.0)])
		self.assertEqual([r.rate for r in si["items"]], [10000.0, 3000.0, 2000.0])
		for row in si["items"]:
			self.assertEqual(row.price_list_rate, row.rate)
			self.assertEqual(row.qty, 1)
			self.assertEqual(row.item_code, "EST-SCOPE")
		self.assertEqual(si.grand_total, 13500.0)
		self.assertEqual(STATE["held_price"], "Standard Selling")
		self.assertEqual(STATE["apps"]["PAY-1"]["sales_invoice"], "SINV-0001")
		self.assertIn(("Pay Application", "PAY-1", "sales_invoice", "SINV-0001"), STATE["set_values"])
		self.assertIn("Made draft Sales Invoice SINV-0001", STATE["apps"]["PAY-1"]["comments"][0])

	def test_short_certification_and_the_one_after(self):
		self.certify("PAY-2")
		short = STATE["last"]
		self.assertEqual(short.grand_total, STATE["apps"]["PAY-2"]["amount_certified"])
		self.assertIn("the 1,500.00 not certified is not invoiced", short.remarks)
		self.certify("PAY-3")  # walks back to PAY-2 for what it left uncertified
		after = STATE["last"]
		self.assertIn("1,500.00 left uncertified on earlier applications", after.remarks)
		self.assertEqual(after.grand_total, STATE["apps"]["PAY-3"]["current_payment_due"])
		self.assertEqual(sorted(t.tax_amount > 0 for t in after.taxes), [False, True])  # held and released

	def test_pure_release_invoice(self):
		self.certify("PAY-4")
		si = STATE["last"]
		self.assertEqual(len(si["items"]), 1)
		self.assertEqual((si["items"][0].rate, si["items"][0].price_list_rate), (0.0, 0.0))
		self.assertIn("Retainage release", si["items"][0].item_name)
		self.assertEqual(
			[(t.description, t.tax_amount) for t in si.taxes], [("Retainage released, application 4", 1000.0)]
		)
		self.assertEqual(si.grand_total, 1000.0)

	def test_final_invoice(self):
		self.certify("PAY-5")
		si = STATE["last"]
		self.assertEqual(pm.cents(si.grand_total), pm.cents(STATE["apps"]["PAY-5"]["current_payment_due"]))

	def test_total_mismatch_is_refused_and_rolled_back(self):
		STATE["skew"] = 1
		self.assertIsNone(self.certify("PAY-1"))
		self.assertEqual(STATE["rollbacks"], 1)
		self.assertIn("No invoice was made", STATE["messages"][0])
		self.assertIsNone(STATE["apps"]["PAY-1"]["sales_invoice"])

	def test_an_erpnext_refusal_never_stops_the_certify(self):
		sys.modules["frappe"].local = types.SimpleNamespace(message_log=["earlier"])

		def refuse(ignore_permissions=False):
			sys.modules["frappe"].local.message_log.append("Row 1: refused")
			raise ValueError("Row 1: refused")

		original = FakeInvoice.insert
		FakeInvoice.insert = lambda self, ignore_permissions=False: refuse()
		try:
			self.assertIsNone(self.certify("PAY-1"))
		finally:
			FakeInvoice.insert = original
			local = sys.modules["frappe"].local
			sys.modules["frappe"].local = types.SimpleNamespace(message_log=[])
		self.assertEqual(local.message_log, ["earlier"])  # ERPNext's red message dropped
		self.assertEqual(STATE["rollbacks"], 1)
		self.assertIn("ERPNext refused the invoice: Row 1: refused", STATE["messages"][0])
		self.assertIsNone(STATE["apps"]["PAY-1"]["sales_invoice"])

	def test_switch_needs_the_cpa_confirmation(self):
		for missing in ("cpa_confirmed_by", "cpa_confirmed_on", "cpa_note"):
			with self.subTest(missing=missing):
				reset_state()
				STATE["apps"] = make_apps()
				STATE["settings"][missing] = None if missing.endswith("_on") else "  "
				self.assertFalse(invoicing.enabled())
				self.assertIsNone(self.certify("PAY-1"))
				self.assertEqual(STATE["new_docs"], 0)

	def test_closed_period_dates_the_invoice_today(self):
		cases = (
			(
				{"closed": {"pcv": "Books have been closed till the period ending on 31-01-2026"}},
				"Books have been closed",
			),
			(
				{"closed": {"fiscal_year": "Date 2026-01-28 not in any active Fiscal Year"}},
				"not in any active Fiscal Year",
			),
			({"frozen_till": "2026-01-31"}, "the company's accounts are frozen until 2026-01-31"),
			({"closed_period": "AP-2026-01"}, "the Accounting Period AP-2026-01 is closed to Sales Invoices"),
			(
				{"wip_entries": {"WIP-2026-01": "ACC-JV-0007"}},
				"percent-complete entry ACC-JV-0007 is already made",
			),
		)
		for over, words in cases:
			with self.subTest(closed=over):
				reset_state(**over)
				STATE["apps"] = make_apps()
				sys.modules["frappe"].local.message_log = ["earlier"]
				self.certify("PAY-1")
				si = STATE["last"]
				self.assertEqual(si.posting_date, "2026-12-01")
				self.assertIn("Dated today, not 2026-01-28", si.remarks)
				self.assertIn(words, si.remarks)
				# ERPNext's refusal was an answer here, so its red message is not shown
				self.assertEqual(sys.modules["frappe"].local.message_log, ["earlier"])

	def test_open_dates_are_kept(self):
		# frozen until the day before, a WIP entry for another month, a canceled one not counted
		reset_state(frozen_till="2026-01-27", wip_entries={"WIP-2025-12": "ACC-JV-0001"})
		STATE["apps"] = make_apps()
		self.certify("PAY-1")
		self.assertEqual(STATE["last"].posting_date, "2026-01-28")
		self.assertEqual(STATE["check_args"]["pcv"][0], (False, "2026-01-28", "Example Co"))
		self.assertEqual(
			STATE["check_args"]["accounting_period"], {"company": "Example Co", "date": "2026-01-28"}
		)

	def test_closed_checks_ignore_anyones_exemption(self):
		# the stub frappe has no get_roles: reading the certifier's roles would raise here
		self.assertFalse(hasattr(sys.modules["frappe"], "get_roles"))
		reset_state(frozen_till="2026-01-31", closed_period="AP-1")
		self.assertIn("frozen", invoicing.closed_reason("2026-01-28", "Example Co"))

	def test_the_second_make_takes_row_locks_and_sees_the_first(self):
		self.certify("PAY-1")
		STATE["locked_reads"].clear()
		# this request loaded the application before the other one committed its invoice
		stale = FakeApp(STATE["apps"]["PAY-1"], sales_invoice=None)
		with self.assertRaises(invoicing.NotMade):
			invoicing.make_invoice(stale)
		self.assertIn(("Pay Application", "PAY-1"), STATE["locked_reads"])
		self.assertIn(("Sales Invoice", "SINV-0001"), STATE["locked_reads"])

	def test_an_amended_invoice_is_the_applications_invoice(self):
		self.certify("PAY-1")
		STATE["invoices"]["SINV-0001"]["docstatus"] = 2
		STATE["invoices"]["SINV-0001-1"] = {"docstatus": 1, "amended_from": "SINV-0001"}  # no link: no_copy
		app = STATE["apps"]["PAY-1"]
		self.assertEqual(invoicing.live_invoice(app), "SINV-0001-1")
		with self.assertRaises(Thrown) as caught:
			invoicing.guard_cancel(app)
		self.assertIn("SINV-0001-1", str(caught.exception))

	def test_an_amendment_keeps_the_link_and_a_return_does_not(self):
		STATE["invoices"]["SINV-0001"] = {"docstatus": 2, "custom_pay_application": "PAY-1"}
		amended = Obj(amended_from="SINV-0001")
		invoicing.carry_link_to_amendment(amended)
		self.assertEqual(amended.custom_pay_application, "PAY-1")
		ret = Obj(amended_from="SINV-0001", is_return=1)
		invoicing.carry_link_to_amendment(ret)
		self.assertIsNone(ret.custom_pay_application)
		plain = Obj()  # any other invoice: nothing read
		invoicing.carry_link_to_amendment(plain)
		self.assertIsNone(plain.custom_pay_application)

	def test_a_return_is_never_the_applications_invoice(self):
		STATE["invoices"]["SINV-0007"] = {"docstatus": 1, "custom_pay_application": "PAY-1", "is_return": 1}
		self.assertIsNone(invoicing.live_invoice(STATE["apps"]["PAY-1"]))

	def test_no_link_column_yet_is_not_an_error(self):
		STATE["has_column"] = False
		STATE["invoices"]["SINV-0007"] = {"docstatus": 0, "custom_pay_application": "PAY-1"}
		self.assertIsNone(invoicing.live_invoice(STATE["apps"]["PAY-1"]))
		invoicing.guard_cancel(STATE["apps"]["PAY-1"])

	def test_canceling_the_invoice_is_not_blocked_by_its_application(self):
		doc = Obj(
			ignore_linked_doctypes=("GL Entry", "Payment Ledger Entry")
		)  # what ERPNext's on_cancel sets
		invoicing.allow_cancel_with_pay_application(doc)
		self.assertEqual(doc.ignore_linked_doctypes, ("GL Entry", "Payment Ledger Entry", "Pay Application"))
		invoicing.allow_cancel_with_pay_application(doc)  # twice: still once
		self.assertEqual(doc.ignore_linked_doctypes.count("Pay Application"), 1)
		bare = Obj()
		invoicing.allow_cancel_with_pay_application(bare)
		self.assertEqual(bare.ignore_linked_doctypes, ("Pay Application",))

	def test_a_second_invoice_is_refused(self):
		self.certify("PAY-1")
		with self.assertRaises(Thrown) as caught:
			invoicing.make_sales_invoice("PAY-1")
		self.assertIn("already has Sales Invoice SINV-0001", str(caught.exception))

	def test_make_sales_invoice_after_the_account_is_picked(self):
		STATE["settings"]["retainage_receivable_account"] = None
		self.certify("PAY-1")
		STATE["settings"]["retainage_receivable_account"] = "1320 - Retainage - EX"
		self.assertEqual(invoicing.make_sales_invoice("PAY-1"), "SINV-0001")
		self.assertFalse(STATE["last"].ignore_permissions_used)

	def test_cancel_deletes_a_draft_invoice(self):
		self.certify("PAY-1")
		app = STATE["apps"]["PAY-1"]
		invoicing.guard_cancel(app)  # a draft never blocks
		self.assertEqual(invoicing.release_on_cancel(app), "SINV-0001")
		self.assertEqual(STATE["deleted"], [("Sales Invoice", "SINV-0001")])
		# the application's Link was cleared before the delete, or delete_doc's link check would refuse
		cleared = STATE["set_values"].index(("Pay Application", "PAY-1", "sales_invoice", None))
		self.assertGreater(cleared, 0)
		self.assertIsNone(app["sales_invoice"])

	def test_cancel_is_refused_while_the_invoice_is_submitted(self):
		self.certify("PAY-1")
		STATE["invoices"]["SINV-0001"]["docstatus"] = 1
		with self.assertRaises(Thrown) as caught:
			invoicing.guard_cancel(STATE["apps"]["PAY-1"])
		self.assertIn("SINV-0001", str(caught.exception))
		self.assertIn("cancels the invoice first", str(caught.exception))
		self.assertIn("A credit note does not release it", str(caught.exception))
		self.assertEqual(STATE["deleted"], [])

	def test_a_canceled_invoice_never_blocks(self):
		self.certify("PAY-1")
		STATE["invoices"]["SINV-0001"]["docstatus"] = 2
		invoicing.guard_cancel(STATE["apps"]["PAY-1"])
		self.assertIsNone(invoicing.release_on_cancel(STATE["apps"]["PAY-1"]))

	def test_deleting_the_draft_clears_the_application_link(self):
		self.certify("PAY-1")
		invoicing.release_invoice_link(Obj(name="SINV-0001", custom_pay_application="PAY-1"))
		self.assertIsNone(STATE["apps"]["PAY-1"]["sales_invoice"])
		invoicing.release_invoice_link(Obj(name="SINV-0009"))  # any other invoice: nothing

	def test_settings_refuse_an_unusable_account(self):
		doc = settings_mod.ProgressBillingSettings(
			progress_billing_enabled=1,
			retainage_receivable_account="1320 - Retainage - EX",
			cpa_confirmed_by="Example CPA",
			cpa_confirmed_on="2026-12-01",
			cpa_note="No sales tax on progress invoices.",
		)
		doc.validate()
		STATE["accounts"]["1320 - Retainage - EX"]["account_type"] = "Receivable"
		with self.assertRaises(Thrown):
			doc.validate()
		settings_mod.ProgressBillingSettings(
			progress_billing_enabled=1,
			cpa_confirmed_by="Example CPA",
			cpa_confirmed_on="2026-12-01",
			cpa_note="No sales tax on progress invoices.",
		).validate()  # no account yet: warns, saves
		self.assertIn("no Retainage Receivable account", STATE["messages"][-1])

	def test_settings_refuse_the_switch_without_the_cpa(self):
		with self.assertRaises(Thrown) as caught:
			settings_mod.ProgressBillingSettings(
				progress_billing_enabled=1, cpa_confirmed_by="Example CPA"
			).validate()
		self.assertIn("WI-036", str(caught.exception))
		with self.assertRaises(Thrown):  # who and when, but not what was confirmed
			settings_mod.ProgressBillingSettings(
				progress_billing_enabled=1, cpa_confirmed_by="Example CPA", cpa_confirmed_on="2026-12-01"
			).validate()
		settings_mod.ProgressBillingSettings(progress_billing_enabled=0).validate()  # off: nothing asked


# ---------------------------------------------------------------------------------------------- the wiring


class Wiring(unittest.TestCase):
	def _calls(self, method):
		src = (ROOT / "estimating/doctype/pay_application/pay_application.py").read_text(encoding="utf-8")
		tree = ast.parse(src)
		cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "PayApplication")
		fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == method)
		return {
			f"{c.func.value.id}.{c.func.attr}"
			for c in ast.walk(fn)
			if isinstance(c, ast.Call)
			and isinstance(c.func, ast.Attribute)
			and isinstance(c.func.value, ast.Name)
		}

	def test_controller_calls_the_hooks(self):
		self.assertIn("invoicing.on_certify", self._calls("on_submit"))
		self.assertIn("invoicing.guard_cancel", self._calls("before_cancel"))
		self.assertIn("invoicing.release_on_cancel", self._calls("on_cancel"))

	def test_settings_ship_off(self):
		import json

		meta = json.loads(
			(ROOT / "estimating/doctype/progress_billing_settings/progress_billing_settings.json").read_text(
				encoding="utf-8"
			)
		)
		self.assertEqual(meta["issingle"], 1)
		self.assertEqual(meta["module"], "Estimating")
		switch = next(f for f in meta["fields"] if f["fieldname"] == "progress_billing_enabled")
		self.assertEqual(switch["default"], "0")
		account = next(f for f in meta["fields"] if f["fieldname"] == "retainage_receivable_account")
		self.assertEqual(account.get("default"), None)  # picked by hand, never defaulted

	def test_invoice_link_fields(self):
		import json

		fields = json.loads((ROOT / "fixtures/custom_field.json").read_text(encoding="utf-8"))
		link = next(f for f in fields if f["name"] == "Sales Invoice-custom_pay_application")
		self.assertEqual(
			(link["fieldtype"], link["options"], link["read_only"]), ("Link", "Pay Application", 1)
		)
		self.assertEqual(link["no_copy"], 1)  # never carried onto a return, a duplicate or an amendment
		pa = json.loads(
			(ROOT / "estimating/doctype/pay_application/pay_application.json").read_text(encoding="utf-8")
		)
		field = next(f for f in pa["fields"] if f["fieldname"] == "sales_invoice")
		self.assertEqual(
			(field["fieldtype"], field["options"], field["read_only"]), ("Link", "Sales Invoice", 1)
		)
		self.assertEqual(field["no_copy"], 1)
		self.assertIn("sales_invoice", pa["field_order"])

	def test_hooks_register_the_trash_hook_and_the_form_script(self):
		src = (ROOT / "hooks.py").read_text(encoding="utf-8")
		self.assertIn('"on_trash": "erpnext_enhancements.estimating.invoicing.release_invoice_link"', src)
		self.assertIn(
			'"before_insert": "erpnext_enhancements.estimating.invoicing.carry_link_to_amendment"', src
		)
		self.assertIn(
			'"on_cancel": "erpnext_enhancements.estimating.invoicing.allow_cancel_with_pay_application"', src
		)
		tree = ast.parse(src)
		doctype_js = next(
			n.value
			for n in tree.body
			if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "doctype_js"
		)
		keys = [k.value for k in doctype_js.keys]
		self.assertEqual(
			keys.count("Sales Invoice"), 1
		)  # a second key would silently replace the Stripe button
		files = ast.literal_eval(doctype_js.values[keys.index("Sales Invoice")])
		self.assertEqual(
			files,
			[
				"public/js/stripe_payments/sales_invoice_pay_button.js",
				"public/js/estimating/sales_invoice_pay_application.js",
			],
		)
		self.assertTrue((ROOT / "public/js/estimating/sales_invoice_pay_application.js").exists())
		self.assertIn('"Pay Application": ["public/js/estimating/pay_application_invoice.js"]', src)
		self.assertTrue((ROOT / "public/js/estimating/pay_application_invoice.js").exists())

	def test_no_quickbooks_and_no_submit(self):
		src = (ROOT / "estimating/invoicing.py").read_text(encoding="utf-8")
		code = "\n".join(line for line in src.splitlines() if not line.lstrip().startswith("#"))
		self.assertNotIn("quickbooks", code.split('"""', 2)[-1].lower())
		self.assertNotIn(".submit(", code)


if __name__ == "__main__":
	unittest.main()
