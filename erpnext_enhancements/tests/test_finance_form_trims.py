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
  field optional, so ``reqd`` cannot be fixed beside the hide. "Required" here also counts a field
  made required by a fixture Property Setter or by one of this app's Custom Fields, and the Link a
  required field fetches its value through (``fetch_from``): hide the Link and the required field
  never fills. A hidden Tab, Section or Column Break hides every field inside it, so a required
  field inside a hidden break fails too, wherever the fixtures' ``field_order`` setter and the
  Custom Fields' ``insert_after`` put it. So does a required field that a stale ``field_order``
  setter puts behind a break's ``depends_on`` when ERPNext's own layout doesn't (Payment Entry's
  reference fields, fixed in v1.875.0).
* **A field this app writes.** The QuickBooks sync, Stripe, the estimator and pay applications,
  rentals and maintenance billing all create these documents in code. A value they set on a
  field nobody can see is a value nobody can check or correct.
* **A field this app owns, or a hide ERPNext's settings own.** Custom fields from
  ``custom_field.json`` belong to the modules that made them. ERPNext writes some ``hidden``
  setters itself from Selling, Stock and Global Defaults settings (``Sales Invoice-tax_id-hidden``,
  for one). A fixture with the same name would take that record over, and the settings checkbox
  would stop working.

One setter here is not a hide. A new Payment Entry opens with no type (v1.876.3): frappe gives a
Select field with no default its first option, ERPNext lists Receive first, and so every new entry
was a receipt unless someone changed it. The fixtures give ``payment_type`` a blank first option
and keep it required, and ``payment_type_problems`` fails the build if either is undone.

The required, mandatory, default, fetch, layout and Select-option facts come from a snapshot of
ERPNext 16.61.0's doctype JSON in ``tests/data/finance_form_fields_v16_61.json``, the release prod
ran on 2026-12-03 (frappe 16.61.0 too, whose field ordering ``form_layout`` copies). A hide that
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


def field_order_setters():
	"""``{doctype: [fieldname]}`` from the fixtures' ``field_order`` Property Setters on the finance forms."""
	return {
		row["doc_type"]: json.loads(row["value"])
		for row in load_json(FIXTURES / "property_setter.json")
		if row.get("doc_type") in FINANCE_DOCTYPES and row.get("property") == "field_order"
	}


#: The finance forms whose ``field_order`` setter must list every standard field and break of the
#: snapshot. Each is generated by ``scripts/layout`` from a spec. Payment Entry joined in v1.875.3,
#: the last of the four to drop its hand-saved setter.
COMPLETE_FIELD_ORDERS = ("Sales Invoice", "Purchase Invoice", "Journal Entry", "Payment Entry")

#: Of those, the forms that keep ERPNext's own order. Purchase Invoice's spec reorders on purpose.
ERPNEXT_ORDER = ("Sales Invoice", "Journal Entry", "Payment Entry")

LAYOUT_REGISTRY = APP.parent / "scripts" / "layout" / "code_owned_fields.json"


def known_custom_fields(doctype):
	"""Custom Field names that may appear in ``doctype``'s ``field_order`` setter.

	The fixtures' own, plus the ones ``scripts/layout/code_owned_fields.json`` registers: fields
	app code or ERPNext creates on a live site (Stripe's on Sales Invoice, the US regional
	``exempt_from_sales_tax``), which are on the form but in no fixture.
	"""
	names = {row["fieldname"] for row in app_custom_field_rows().get(doctype, [])}
	names |= {row["fieldname"] for row in load_json(LAYOUT_REGISTRY).get(doctype, [])}
	return names


def field_order_gaps(standard, setter, custom):
	"""``(missing, unknown)``: standard fields the setter leaves out, and names it lists that the form lacks.

	frappe puts a standard field the setter leaves out right after its neighbour in the doctype
	JSON, so a break an upgrade added swallows the fields that follow it in the setter. A name the
	form lacks is a field an upgrade removed (``comments_tab``, ``campaign``, ``paid_loan`` were in
	the hand-saved setters until v1.875.2, ``party_balance`` until v1.875.3); frappe drops it, but
	its presence means the setter was saved against another release.
	"""
	listed = set(setter)
	missing = [name for name in standard["field_order"] if name not in listed]
	unknown = [name for name in setter if name not in standard["fieldtypes"] and name not in custom]
	return missing, unknown


def app_custom_field_rows():
	"""``{doctype: [row]}``: the Custom Fields this app ships on the finance forms, in file order."""
	rows = {}
	for path in sorted(FIXTURES.glob("custom_field*.json")):
		for row in load_json(path):
			if row.get("dt") in FINANCE_DOCTYPES:
				rows.setdefault(row["dt"], []).append(row)
	return rows


def app_custom_fields():
	"""``{doctype: {fieldname}}`` of the Custom Fields this app ships on the finance forms."""
	return {dt: {row["fieldname"] for row in rows} for dt, rows in app_custom_field_rows().items()}


def form_layout(standard, custom_rows, field_order=None):
	"""``(order, fieldtypes)``: the order frappe gives the form's fields, and each field's type.

	A port of ``Meta.sort_fields`` and ``_update_field_order_based_on_insert_after`` from
	``frappe/model/meta.py`` at v16.61.0, kept close to the original so the two can be read side by
	side: the ``field_order`` Property Setter wins, standard fields it leaves out follow the field
	before them, and Custom Fields go after their ``insert_after`` (a new break after the last
	field of the column, section or tab it names). Custom Fields are taken in file order; frappe
	takes them by ``idx``, which the fixtures do not keep, and that only matters for ties. Custom
	Fields that patches create (``is_system_generated``) are not in the fixtures; on prod on
	2026-12-03 none of them on these forms was a break, required or fetched.
	"""
	custom = {row["fieldname"]: row for row in custom_rows}
	fields = list(standard["field_order"]) + list(custom)
	types = dict(standard["fieldtypes"])
	types.update({name: row.get("fieldtype") for name, row in custom.items()})

	order = []
	if field_order:
		order = [name for name in field_order if name in types]
		if len(order) == len(fields):
			return order, types
		if fields[0] not in order:
			prepend = []
			standard_found = False
			for name in fields:
				if name in custom:
					break
				if name in order:
					standard_found = True
					break
				prepend.append(name)
			order = prepend + order if standard_found else prepend

	existing = set(order) if order else False
	insertion = {}
	for index, name in enumerate(fields):
		if existing and name in existing:
			continue
		if name not in custom:
			if existing:
				insertion.setdefault(fields[index - 1], []).append(name)
			else:
				order.append(name)
		elif target := custom[name].get("insert_after"):
			original = target
			kind = types[name]
			if kind in ("Section Break", "Column Break") and target in order:
				for current in order[order.index(target) + 1 :]:
					if types[current] == "Section Break" or types[current] == types[original]:
						break
					target = current
			elif kind == "Tab Break" and target in order:
				for current in order[order.index(target) + 1 :]:
					if types[current] == "Tab Break":
						break
					target = current
			insertion.setdefault(target, []).append(name)
		else:
			order.insert(0, name)

	retry = True
	while retry:
		retry = False
		for anchor in list(insertion):
			if anchor not in order:
				continue
			index = order.index(anchor)
			for name in insertion.pop(anchor):
				index += 1
				order.insert(index, name)
			retry = True
	for names in insertion.values():
		order.extend(names)
	return order, types


def hidden_by_break(order, types, hidden):
	"""``{field: break}`` for every field that a hidden Tab, Section or Column Break takes off the form.

	frappe 16.61 hides the break's whole wrapper (``refresh`` in ``form/tab.js``, ``section.js`` and
	``column.js``). A tab runs to the next Tab Break, a section to the next Section or Tab Break,
	and a column to the next break of any kind.
	"""
	tab = section = column = None
	out = {}
	for name in order:
		kind = types.get(name)
		if kind == "Tab Break":
			tab, section, column = name, None, None
		elif kind == "Section Break":
			section, column = name, None
		elif kind == "Column Break":
			column = name
		else:
			hider = next((brk for brk in (tab, section, column) if brk and brk in hidden), None)
			if hider:
				out[name] = hider
	return out


def enclosing_breaks(order, types, among):
	"""``{field: {break}}``: for each field, the breaks in ``among`` whose tab, section or column holds it."""
	tab = section = column = None
	out = {}
	for name in order:
		kind = types.get(name)
		if kind == "Tab Break":
			tab, section, column = name, None, None
		elif kind == "Section Break":
			section, column = name, None
		elif kind == "Column Break":
			column = name
		else:
			out[name] = {brk for brk in (tab, section, column) if brk and brk in among}
	return out


def break_conditions(standard, setters):
	"""``{break: depends_on}``: ERPNext's conditional breaks, plus any a fixture Property Setter adds."""
	conditions = dict(standard["break_depends_on"])
	for row in setters:
		name = row["field_name"]
		if (
			row["property"] == "depends_on"
			and row.get("value")
			and standard["fieldtypes"].get(name, "").endswith("Break")
		):
			conditions[name] = row["value"]
	return conditions


def required_fields(standard, custom_rows, setters):
	"""``{field: why}`` for every field a save can demand, and every field such a field fetches through.

	Counted: ERPNext's ``reqd`` fields with no default and its ``mandatory_depends_on`` fields;
	the same added by a fixture Property Setter (``reqd`` 1 with no default, or a non-empty
	``mandatory_depends_on``) or by one of this app's Custom Fields; and the field named before
	the dot of a required field's ``fetch_from``, followed back through chains of fetches. A setter
	that clears ``reqd`` or ``mandatory_depends_on`` is not honoured: keeping the standard rule is
	the safe side of the doubt.
	"""
	required = {f: "required, no default" for f in standard["required_without_default"]}
	for f, expr in standard["mandatory_depends_on"].items():
		required.setdefault(f, f"mandatory_depends_on: {expr}")

	defaults = dict(standard["defaults"])
	fetch = dict(standard["fetch_from"])
	setter_reqd = set()
	for row in setters:
		f, prop, value = row["field_name"], row["property"], row.get("value")
		if prop == "default" and value not in (None, ""):
			defaults[f] = value
		elif prop == "fetch_from" and value:
			fetch[f] = value
		elif prop == "reqd" and str(value) == "1":
			setter_reqd.add(f)
		elif prop == "mandatory_depends_on" and value:
			required.setdefault(f, f"mandatory_depends_on {value} (Property Setter)")
	for f in sorted(setter_reqd):
		if f not in defaults:
			required.setdefault(f, "required by a Property Setter, no default")

	for row in custom_rows:
		f = row["fieldname"]
		if row.get("fetch_from"):
			fetch[f] = row["fetch_from"]
		if row.get("reqd") and row.get("default") in (None, ""):
			required.setdefault(f, "required Custom Field, no default")
		if row.get("mandatory_depends_on"):
			required.setdefault(f, f"Custom Field mandatory_depends_on: {row['mandatory_depends_on']}")

	queue = sorted(required)
	while queue:
		f = queue.pop()
		source = fetch.get(f)
		if not source or "." not in source:
			continue
		link = source.split(".", 1)[0]
		if link not in required:
			required[link] = f"{f} fetches its value through it ({source})"
			queue.append(link)
	return required


def payment_type_problems(setters, standard):
	"""``[problem]`` if a new Payment Entry could get a type nobody picked (v1.876.3).

	frappe fills a Select field that has no default with its first option: ``get_static_default_value``
	for ``frappe.new_doc`` and so for an API insert and Data Import, and the same rule in the Desk
	form. ERPNext lists Receive first, so every new entry was a receipt unless someone changed it.
	The fixtures give ``payment_type`` a blank first option, and ``reqd`` then refuses an entry with
	no type. ``setters`` are the Payment Entry fixture rows; ``standard`` is its snapshot entry.
	"""
	mine = {row["property"]: row for row in setters if row["field_name"] == "payment_type"}
	if "options" not in mine:
		return ["no options setter: frappe makes ERPNext's first option, Receive, the type"]
	problems = []
	lines = str(mine["options"].get("value") or "").split("\n")
	erpnext = standard["select_options"]["payment_type"].split("\n")
	if lines[0] != "":
		problems.append(f"the first option is {lines[0]!r}, not blank: frappe makes it the type")
	if lines[1:] != erpnext:
		problems.append(f"the options after the blank are {lines[1:]}, not ERPNext's {erpnext}")
	if "default" in mine and mine["default"].get("value") not in (None, ""):
		problems.append("a default setter picks the type again")
	if "reqd" in mine and str(mine["reqd"].get("value")) != "1":
		problems.append("reqd is switched off: an entry with no type would save")
	if "hidden" in mine and str(mine["hidden"].get("value")) == "1":
		problems.append("the type is hidden: nobody could pick one")
	if "payment_type" not in standard["required_without_default"]:
		problems.append("ERPNext no longer requires payment_type without a default: reread its rules")
	return problems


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
		cls.custom_rows = app_custom_field_rows()
		cls.field_orders = field_order_setters()
		cls.setters = finance_setters()

	def form(self, doctype, setters=None, custom_rows=None):
		"""``(order, fieldtypes, required)`` for ``doctype`` from the snapshot and the fixtures."""
		standard = self.snapshot[doctype]
		rows = self.custom_rows.get(doctype, []) if custom_rows is None else custom_rows
		mine = [row for row in (self.setters if setters is None else setters) if row["doc_type"] == doctype]
		order, types = form_layout(standard, rows, self.field_orders.get(doctype))
		return order, types, required_fields(standard, rows, mine)

	def misplaced_required(self, doctype, field_order=None):
		"""``["field under break (depends_on)"]``: required fields the layout puts behind a condition ERPNext doesn't.

		ERPNext shows some sections only once a prerequisite is filled (the price list once there
		is a customer, the amounts once both accounts are set), and the required fields inside them
		belong there. The danger is a stale ``field_order`` setter: frappe slots a break that an
		upgrade added after its old neighbour, and the fields that follow in the setter fall under
		it. Each required field is compared with ERPNext's own layout, the same Custom Fields placed
		without the setter. ``field_order`` replaces the fixture's setter, for the canary.
		"""
		standard = self.snapshot[doctype]
		rows = self.custom_rows.get(doctype, [])
		mine = [row for row in self.setters if row["doc_type"] == doctype]
		setter = self.field_orders.get(doctype) if field_order is None else field_order
		order, types = form_layout(standard, rows, setter)
		plain_order, plain_types = form_layout(standard, rows)
		conditions = break_conditions(standard, mine)
		placed = enclosing_breaks(order, types, set(conditions))
		plain = enclosing_breaks(plain_order, plain_types, set(standard["break_depends_on"]))
		return [
			f"{f} under {brk} ({conditions[brk]})"
			for f in sorted(required_fields(standard, rows, mine))
			for brk in sorted(placed.get(f, set()) - plain.get(f, set()))
		]

	def break_problems(self, hidden=None):
		"""``["Doctype.break hides field (why)"]`` for required fields inside a hidden break.

		``hidden`` is a set of ``(doctype, field)`` to test instead of the fixtures' hides.
		"""
		if hidden is None:
			hidden = {(dt, f) for dt, f, _n in self.hidden}
		problems = []
		for doctype in FINANCE_DOCTYPES:
			order, types, required = self.form(doctype)
			hiders = hidden_by_break(order, types, {f for dt, f in hidden if dt == doctype})
			problems += [
				f"{doctype}.{hiders[f]} hides {f} ({why})"
				for f, why in sorted(required.items())
				if f in hiders
			]
		return problems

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

	def test_no_field_a_save_depends_on_is_hidden(self):
		"""The full count: ERPNext's rules, the fixtures' and Custom Fields' ``reqd``, and fetch sources."""
		bad = []
		for doctype in FINANCE_DOCTYPES:
			_order, _types, required = self.form(doctype)
			bad += [
				f"{name} ({required[f]})" for dt, f, name in self.hidden if dt == doctype and f in required
			]
		self.assertEqual(
			bad, [], "A save depends on these fields; hiding them leaves nobody able to fill them."
		)

	def test_no_hidden_break_hides_a_required_field(self):
		self.assertEqual(
			self.break_problems(),
			[],
			"A hidden Tab, Section or Column Break hides every field inside it, required ones included.",
		)

	def test_the_break_check_sees_a_hidden_section(self):
		"""Canary: the two breaks review hid in a scratch copy, which the first version let through."""
		problems = self.break_problems(
			{("Sales Invoice", "currency_and_price_list"), ("Payment Entry", "payment_accounts_section")}
		)
		self.assertIn("Sales Invoice.currency_and_price_list hides currency (required, no default)", problems)
		self.assertIn(
			"Payment Entry.payment_accounts_section hides paid_from (required, no default)", problems
		)

	def test_the_break_check_sees_a_hidden_tab_and_column(self):
		"""A tab reaches every section under it; a column stops at the next column or section."""
		problems = self.break_problems(
			{("Sales Invoice", "more_info_tab"), ("Sales Invoice", "column_break2")}
		)
		self.assertIn("Sales Invoice.more_info_tab hides debit_to (required, no default)", problems)
		self.assertIn("Sales Invoice.column_break2 hides selling_price_list (required, no default)", problems)
		self.assertNotIn("Sales Invoice.column_break2 hides currency (required, no default)", problems)

	def test_no_required_field_falls_behind_a_condition(self):
		"""v1.875.0 fix: the Payment Entry setter predated ERPNext 16.61 and put Check or Reference No
		and Date under "Tax Withholding Entry" (``eval: doc.apply_tds``). ERPNext refuses a bank
		payment without both, so a bank Payment Entry could not be saved from the form."""
		bad = [f"{dt}.{problem}" for dt in FINANCE_DOCTYPES for problem in self.misplaced_required(dt)]
		self.assertEqual(
			bad,
			[],
			"A field_order setter puts these required fields behind a condition ERPNext's layout doesn't. "
			"Move them in the setter to where ERPNext's JSON has them.",
		)

	def test_the_condition_check_sees_the_old_payment_entry_order(self):
		"""Canary: rebuild the stale placement (three fields under Tax Withholding Entry), expect a failure.

		Before v1.875.3 the setter left ``section_tax_withholding_entry`` out, and frappe slotted it in
		after ``deductions``, right above the three fields. The setter lists it now, so the canary puts
		the fields straight after it."""
		stale = [
			f
			for f in self.field_orders["Payment Entry"]
			if f not in ("reference_no", "reference_date", "clearance_date")
		]
		at = stale.index("section_tax_withholding_entry") + 1
		stale[at:at] = ["reference_no", "reference_date", "clearance_date"]
		problems = self.misplaced_required("Payment Entry", field_order=stale)
		self.assertIn("reference_no under section_tax_withholding_entry (eval: doc.apply_tds)", problems)
		self.assertIn("reference_date under section_tax_withholding_entry (eval: doc.apply_tds)", problems)

	def test_field_order_setters_list_every_standard_field(self):
		"""v1.875.2: the hand-saved Sales Invoice and Journal Entry setters were snapshots of ERPNext
		v14 and v13. 16.61's new sections fell in after their old neighbours: Journal Entry's Total
		Debit, Total Credit and Difference sat under "Auto Repeat", and Sales Invoice's In Words, Total
		Advance and Outstanding Amount under "Totals (Company Currency)". v1.875.3 did the same for
		Payment Entry, whose setter left out the Tax Withholding Entry and Auto Repeat sections. After
		an ERPNext upgrade, re-run ``scripts/layout/generate_field_order.py`` and regenerate the
		snapshot."""
		for doctype in COMPLETE_FIELD_ORDERS:
			with self.subTest(doctype=doctype):
				missing, unknown = field_order_gaps(
					self.snapshot[doctype], self.field_orders[doctype], known_custom_fields(doctype)
				)
				self.assertEqual(missing, [], f"{doctype}: standard fields the setter leaves out")
				self.assertEqual(unknown, [], f"{doctype}: names the setter lists that the form lacks")

	def test_field_order_setters_keep_erpnexts_order(self):
		"""Sales Invoice, Journal Entry and Payment Entry keep ERPNext's order; Custom Fields go among it."""
		for doctype in ERPNEXT_ORDER:
			with self.subTest(doctype=doctype):
				standard = self.snapshot[doctype]
				listed = [name for name in self.field_orders[doctype] if name in standard["fieldtypes"]]
				self.assertEqual(listed, standard["field_order"], doctype)

	def test_the_gap_check_sees_a_stale_setter(self):
		"""Canary: drop a break 16.61 added and add a name it removed, as the old setters did."""
		doctype = "Journal Entry"
		stale = [name for name in self.field_orders[doctype] if name != "section_break_ouaq"] + ["paid_loan"]
		missing, unknown = field_order_gaps(self.snapshot[doctype], stale, known_custom_fields(doctype))
		self.assertEqual(missing, ["section_break_ouaq"])
		self.assertEqual(unknown, ["paid_loan"])

	def test_the_layout_places_every_field_once(self):
		for doctype in FINANCE_DOCTYPES:
			order, types, _required = self.form(doctype)
			self.assertEqual(sorted(order), sorted(types), doctype)
			self.assertEqual(len(order), len(set(order)), doctype)

	def test_customization_reqd_and_fetch_sources_count_as_required(self):
		"""Canary for the counting itself, with records made up for the test."""
		setter = {"doc_type": "Sales Invoice", "field_name": "po_no", "property": "reqd", "value": "1"}
		_o, _t, required = self.form("Sales Invoice", setters=[setter])
		self.assertIn("po_no", required)
		field = {"fieldname": "custom_made_up", "fieldtype": "Data", "insert_after": "po_no", "reqd": 1}
		_o, _t, required = self.form("Sales Invoice", custom_rows=[field])
		self.assertIn("custom_made_up", required)
		# Purchase Invoice Item's required item_name is fetched through item_code.
		_o, _t, required = self.form("Purchase Invoice Item")
		self.assertIn("item_code", required)
		self.assertIn("item_name", required["item_code"])

	def test_a_new_payment_entry_has_no_type_until_one_is_picked(self):
		"""The type opens blank and stays required, so nobody records a receipt by not choosing."""
		mine = [row for row in self.setters if row["doc_type"] == "Payment Entry"]
		self.assertEqual(payment_type_problems(mine, self.snapshot["Payment Entry"]), [])

	def test_the_type_check_sees_each_way_back_to_receive(self):
		"""Canaries, with made-up records: each would give a new entry a type, or let it save blank."""
		standard = self.snapshot["Payment Entry"]
		blank = {
			"field_name": "payment_type",
			"property": "options",
			"value": "\nReceive\nPay\nInternal Transfer",
		}
		self.assertEqual(payment_type_problems([blank], standard), [])
		self.assertNotEqual(payment_type_problems([], standard), [])
		cases = {
			"ERPNext's own options": [{**blank, "value": standard["select_options"]["payment_type"]}],
			"an option dropped": [{**blank, "value": "\nReceive\nPay"}],
			"a default": [blank, {"field_name": "payment_type", "property": "default", "value": "Receive"}],
			"reqd off": [blank, {"field_name": "payment_type", "property": "reqd", "value": "0"}],
			"hidden": [blank, {"field_name": "payment_type", "property": "hidden", "value": "1"}],
		}
		for case, setters in cases.items():
			self.assertNotEqual(payment_type_problems(setters, standard), [], case)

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
