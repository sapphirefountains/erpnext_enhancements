"""What the finance forms may hide (Simpler financials, phase 1, v1.875.0, 2026-12-03).

Sales Invoice, Purchase Invoice, Payment Entry and Journal Entry, plus their line tables, hide
the ERPNext features Sapphire has never used: POS, loyalty, tax withholding, inter-company,
subscriptions, deferred revenue and expense, shipping rules, coupons and item weights. Every hide
is a ``hidden`` Property Setter in ``fixtures/property_setter.json``. Before each field was hidden,
prod was checked and the field was empty or at its default on every document. The README in
``accounting_intake/`` lists them with that evidence.

A hidden field is still on the document; only the form stops drawing it. That is what makes three
kinds of hide dangerous, and this suite fails the build on each:

* **A required field with no default.** The server still demands a value on save, and nobody can
  type one into a field they cannot see. A field with ``mandatory_depends_on`` is the same trap
  the moment its condition is true. Frappe's Customize Form refuses to make a standard required
  field optional, so ``reqd`` cannot be fixed beside the hide.
* **A field this app writes.** The QuickBooks sync, Stripe, the estimator and pay applications,
  rentals and maintenance billing all create these documents in code. A value they set on a
  field nobody can see is a value nobody can check or correct.
* **A field this app owns, or a hide ERPNext's settings own.** Custom fields from
  ``custom_field.json`` belong to the modules that made them. ERPNext writes some ``hidden``
  setters itself from Selling, Stock and Global Defaults settings (``Sales Invoice-tax_id-hidden``,
  for one). A fixture with the same name would take that record over, and the settings checkbox
  would stop working.

The required and mandatory facts come from a snapshot of ERPNext 16.61.0's doctype JSON in
``tests/data/finance_form_fields_v16_61.json``, the release prod ran on 2026-12-03. A hide that
names a field missing from the snapshot also fails: either a typo, which hides nothing, or a field
an upgrade added, whose rules should be read before it is hidden. After an ERPNext upgrade,
regenerate the snapshot from the new tag's JSON.

Bench-free: reads fixtures and source text, no ``frappe`` stub.

Run: python -m unittest erpnext_enhancements.tests.test_finance_form_trims
"""

import json
import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
FIXTURES = APP / "fixtures"
SNAPSHOT = Path(__file__).resolve().parent / "data" / "finance_form_fields_v16_61.json"

#: The forms this suite guards, each with the parent whose code may fill its rows.
FINANCE_DOCTYPES = {
	"Sales Invoice": "Sales Invoice",
	"Sales Invoice Item": "Sales Invoice",
	"Purchase Invoice": "Purchase Invoice",
	"Purchase Invoice Item": "Purchase Invoice",
	"Payment Entry": "Payment Entry",
	"Payment Entry Reference": "Payment Entry",
	"Journal Entry": "Journal Entry",
	"Journal Entry Account": "Journal Entry",
}

#: ``hidden`` Property Setters that ERPNext writes and owns (``is_system_generated = 1`` on prod,
#: 2026-12-03). Selling Settings writes ``tax_id``; Stock Settings writes the barcode fields; Global
#: Defaults writes the rounded totals and in-words fields; Accounts Settings writes the discount
#: accounts. A fixture of the same name would take the record over and break its setting.
SETTINGS_OWNED = {
	"Sales Invoice-additional_discount_account-hidden",
	"Sales Invoice-base_rounded_total-hidden",
	"Sales Invoice-commission_section-hidden",
	"Sales Invoice-in_words-hidden",
	"Sales Invoice-rounded_total-hidden",
	"Sales Invoice-sales_team_section-hidden",
	"Sales Invoice-scan_barcode-hidden",
	"Sales Invoice-tax_id-hidden",
	"Sales Invoice-utm_analytics_section-hidden",
	"Sales Invoice Item-barcode-hidden",
	"Sales Invoice Item-discount_account-hidden",
	"Sales Invoice Item-target_warehouse-hidden",
	"Purchase Invoice-base_rounded_total-hidden",
	"Purchase Invoice-in_words-hidden",
	"Purchase Invoice-rounded_total-hidden",
	"Purchase Invoice-scan_barcode-hidden",
	"Purchase Invoice Item-from_warehouse-hidden",
}

#: Hidden fields whose name this app does write, but on a *different* doctype. A text scan cannot
#: tell the two apart, so each was read by hand (2026-12-03) and the scan skips it. Add to this only
#: after reading every write the scan reports, and say where they go.
SAME_NAME_ELSEWHERE = {
	("Payment Entry", "taxes"): "the app writes `taxes` on Sales and Purchase Invoices, Sales Orders and "
	"rental credit notes (QuickBooks mapping, estimating, rentals, web store), never on a Payment Entry",
	("Payment Entry Reference", "payment_type"): "QuickBooks, Stripe and remittance intake set "
	"`payment_type` on the Payment Entry itself, not on its reference rows",
	("Payment Entry Reference", "account_type"): "`account_type` is written on Account records "
	"(QuickBooks chart of accounts) and used as a filter on Account; never on a reference row",
	("Sales Invoice", "paid_amount"): "QuickBooks, Stripe and remittance intake write `paid_amount` on "
	"Payment Entries; a Sales Invoice's POS paid amount is never set",
	("Sales Invoice", "timesheets"): "`timesheets` in estimating/wip_schedule.py is a key of the WIP "
	"Schedule's cost breakdown, not the invoice's Time Sheets table",
	("Sales Invoice", "from_date"): "report filters and QuickBooks group-account remaps; never the "
	"invoice's subscription period",
	("Sales Invoice", "to_date"): "report filters and QuickBooks group-account remaps; never the "
	"invoice's subscription period",
	("Purchase Invoice", "from_date"): "report filters; never the bill's subscription period",
	("Purchase Invoice", "to_date"): "report filters; never the bill's subscription period",
	("Sales Invoice Item", "purchase_order_item"): "procurement writes `purchase_order_item` on "
	"Purchase Receipt and Supplier Return rows; the invoice line's internal-transfer link is never set",
	("Sales Invoice", "payments"): "Stripe and QuickBooks name `payments` as Stripe objects, API paths "
	"and Supplier Return rows; nothing appends to a Sales Invoice's POS payments table",
	("Purchase Invoice", "sender"): "supplier_returns.py sets `sender` on the Communication it records "
	"for an emailed return; a bill's `sender` (the address of an emailed bill) is never set",
}

#: Write-shaped uses of a field name: a dict key, an attribute assignment, or the field argument of
#: set_value / db_set / set / append (frappe.model.set_value's third argument included).
WRITE_SHAPES = (
	r"[\"']{f}[\"']\s*:",
	r"\.{f}\s*=(?!=)",
	r"set_value\([^)]*?[\"']{f}[\"']",
	r"db_set\(\s*[\"']{f}[\"']",
	r"\.set\(\s*[\"']{f}[\"']",
	r"\.append\(\s*[\"']{f}[\"']",
)


def load_json(path):
	return json.loads(Path(path).read_text(encoding="utf-8"))


def finance_setters():
	return [
		row
		for row in load_json(FIXTURES / "property_setter.json")
		if row.get("doc_type") in FINANCE_DOCTYPES and row.get("doctype_or_field") == "DocField"
	]


def hidden_fields():
	"""``(doctype, fieldname, setter name)`` for every finance-form field the fixtures hide."""
	return [
		(row["doc_type"], row["field_name"], row["name"])
		for row in finance_setters()
		if row.get("property") == "hidden" and str(row.get("value")) == "1"
	]


def app_custom_fields():
	"""``{doctype: {fieldname}}`` of the Custom Fields this app ships on the finance forms."""
	owned = {}
	for path in sorted(FIXTURES.glob("custom_field*.json")):
		for row in load_json(path):
			if row.get("dt") in FINANCE_DOCTYPES:
				owned.setdefault(row["dt"], set()).add(row["fieldname"])
	return owned


def app_sources():
	"""``(relative path, text)`` for this app's own Python and JavaScript, tests and fixtures excluded."""
	for path in sorted(APP.rglob("*")):
		if path.suffix not in (".py", ".js") or not path.is_file():
			continue
		rel = path.relative_to(APP).as_posix()
		if rel.startswith(("tests/", "fixtures/")) or "/node_modules/" in rel or rel.endswith(".min.js"):
			continue
		yield rel, path.read_text(encoding="utf-8", errors="ignore")


def doctype_pattern(doctype):
	"""Mentions that tie a source file to ``doctype``: its name, or its parent's, in either spelling."""
	names = {doctype, FINANCE_DOCTYPES[doctype]}
	spellings = set()
	for name in names:
		spellings.add(re.escape(name))
		spellings.add(re.escape(name.lower().replace(" ", "_")))
	return re.compile("|".join(sorted(spellings)))


def files_writing(pairs, sources):
	"""``["Doctype.field in path"]`` for each source that writes a field in ``pairs`` and names its doctype."""
	mentions = {dt: doctype_pattern(dt) for dt in FINANCE_DOCTYPES}
	shapes = {
		(dt, f): re.compile("|".join(shape.format(f=re.escape(f)) for shape in WRITE_SHAPES))
		for dt, f in pairs
	}
	found = []
	for rel, text in sources:
		tied = {dt for dt, pattern in mentions.items() if pattern.search(text)}
		if not tied:
			continue
		for (dt, f), shape in shapes.items():
			if dt in tied and f in text and shape.search(text):
				found.append(f"{dt}.{f} in {rel}")
	return found


class TestFinanceFormTrims(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.snapshot = load_json(SNAPSHOT)
		cls.hidden = hidden_fields()
		cls.sources = list(app_sources())

	def test_the_trims_are_there(self):
		"""Guards the guard: an empty list would pass every test below."""
		self.assertGreater(len(self.hidden), 100)
		for doctype in FINANCE_DOCTYPES:
			self.assertTrue(
				any(dt == doctype for dt, _f, _n in self.hidden), f"{doctype}: no hidden field at all"
			)

	def test_setter_names_follow_frappe(self):
		for row in finance_setters():
			self.assertEqual(
				row["name"], f"{row['doc_type']}-{row['field_name']}-{row['property']}", row["name"]
			)
			self.assertEqual(row.get("is_system_generated"), 0, row["name"])

	def test_hidden_fields_are_standard_fields_in_the_snapshot(self):
		unknown = [name for dt, f, name in self.hidden if f not in set(self.snapshot[dt]["fields"])]
		self.assertEqual(
			unknown,
			[],
			"Hidden fields missing from ERPNext 16.61.0's JSON: a typo hides nothing, and a field an "
			"upgrade added needs its rules read (and the snapshot regenerated) before it is hidden.",
		)

	def test_no_required_field_without_a_default_is_hidden(self):
		bad = [name for dt, f, name in self.hidden if f in set(self.snapshot[dt]["required_without_default"])]
		self.assertEqual(bad, [], "Required with no default: the save demands a value nobody can type.")

	def test_no_conditionally_required_field_is_hidden(self):
		bad = [
			f"{name} ({self.snapshot[dt]['mandatory_depends_on'][f]})"
			for dt, f, name in self.hidden
			if f in self.snapshot[dt]["mandatory_depends_on"]
		]
		self.assertEqual(bad, [], "mandatory_depends_on: required the moment its condition is true.")

	def test_no_app_owned_custom_field_is_hidden(self):
		owned = app_custom_fields()
		bad = [name for dt, f, name in self.hidden if f in owned.get(dt, set())]
		self.assertEqual(bad, [], "Custom Fields belong to the module that made them; never hide them here.")

	def test_no_settings_owned_setter_is_taken_over(self):
		names = {row["name"] for row in finance_setters()}
		self.assertEqual(
			sorted(names & SETTINGS_OWNED),
			[],
			"ERPNext's settings own these setters; change the setting instead of shipping a fixture.",
		)

	def test_the_app_does_not_write_a_hidden_field(self):
		self.assertGreater(len(self.sources), 200, "the source walk found almost nothing; is APP right?")
		pairs = [(dt, f) for dt, f, _name in self.hidden if (dt, f) not in SAME_NAME_ELSEWHERE]
		found = files_writing(pairs, self.sources)
		self.assertEqual(
			found,
			[],
			"These files write a field the finance forms hide. Unhide it, or read every write and, if "
			"they all go to another doctype, add it to SAME_NAME_ELSEWHERE with where they go.",
		)

	def test_the_write_scan_sees_a_real_write(self):
		"""Canary: the QuickBooks mapper writes a Payment Entry's ``reference_no`` and ``paid_from``.

		If a refactor of the scan stopped matching, every hidden field would pass unseen.
		"""
		found = files_writing(
			[("Payment Entry", "reference_no"), ("Payment Entry", "paid_from")], self.sources
		)
		self.assertIn("Payment Entry.reference_no in quickbooks_online/core/mapping.py", found)
		self.assertIn("Payment Entry.paid_from in quickbooks_online/core/mapping.py", found)

	def test_same_name_entries_are_still_hidden(self):
		"""A stale entry would silently exempt a field that is no longer even hidden."""
		hidden = {(dt, f) for dt, f, _n in self.hidden}
		self.assertEqual(sorted(set(SAME_NAME_ELSEWHERE) - hidden), [])


if __name__ == "__main__":
	unittest.main()
