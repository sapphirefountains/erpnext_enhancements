# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""What a Project Contract takes from its Project's job site: ``project_contract._prefill_from_project``
(v1.883.0).

A Project made from an Opportunity holds its job site in ERPNext's own **Primary Address** and the
person in its **Primary Contact** (with ``primary_contact_phone`` / ``primary_contact_email``), and
none of this app's older typed fields (0 of 52 such Projects since 2026-06-01 on production,
2026-12-08). The prefill read only the typed ones, so a contract started from any of those
Projects began with no site and no contact. Pins:

* **The site** (``project_site_address``): the typed PROJECT ADDRESS as typed, else the Primary
  Address, else the Customer / Lead Address; a linked Address as street then "City, ST ZIP" on one
  line, on the two a Certificate of Warranty prints, or its full one-line text when it has no
  street.
* **The person** (``project_site_person``), taken whole: the Primary Contact's name with the
  Project's phone and email for them, else the Contact's own; the typed name, phone and email
  only when there is no Primary Contact. One person's name never sits beside another person's
  number, whether that number would come from the typed fields or from the Opportunity the
  Project came from.

Bench-free: it installs its own ``frappe`` stub, stands in for the ``project_enhancements``
package so its ``__init__`` (and everything it imports) never runs, imports the real controller,
and puts ``sys.modules`` back afterwards.

Run: python -m unittest erpnext_enhancements.tests.test_project_contract_job_site
"""

import importlib
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

PACKAGE = "erpnext_enhancements.project_enhancements"
CONTROLLER = f"{PACKAGE}.doctype.project_contract.project_contract"

STUBBED = (
	"frappe",
	"frappe.utils",
	"frappe.model",
	"frappe.model.document",
	"erpnext_enhancements.feature_flags",
	PACKAGE,
	f"{PACKAGE}.contract_style",
)
_saved_modules = {}
_modules_before = set()
frappe = None
pc = None

#: The fields the fake site's doctypes have (meta.has_field); a fresh site lacks the custom ones.
SCHEMA = {
	"Address": {"address_line1", "address_line2", "city", "state", "pincode", "custom_full_address"},
	"Contact": {
		"full_name",
		"first_name",
		"last_name",
		"custom_mobile_number",
		"custom_phone_number",
		"mobile_no",
		"phone",
		"custom_email",
		"email_id",
	},
}

ADDRESSES = {
	"SITE-Plaza": {
		"address_line1": "12 Example Way",
		"address_line2": "Suite 4",
		"city": "Springfield",
		"state": "UT",
		"pincode": "84000",
		"custom_full_address": "12 Example Way, Suite 4, Springfield, UT 84000, USA",
	},
	"BILL-Office": {
		"address_line1": "400 Ledger Ave",
		"city": "Capital City",
		"state": "NV",
		"pincode": "89000",
	},
	"SITE-OneLine": {"custom_full_address": "Mile 3, Canyon Road, Springfield, UT"},
	"SITE-Blank": {},
}

CONTACTS = {
	"Riley Sample-Plaza": {
		"full_name": "Riley Sample",
		"first_name": "Riley",
		"last_name": "Sample",
		"custom_mobile_number": "+18015550101",
		"mobile_no": "+18015550199",
		"custom_email": "riley@example.test",
		"email_id": "old-riley@example.test",
	},
	"Casey Example": {
		"first_name": "Casey",
		"last_name": "Example",
		"phone": "+18015550102",
		"email_id": "casey@example.test",
	},
	"Quiet Person": {"full_name": "Quiet Person"},
	"Empty Contact": {},
}


class _Record(dict):
	"""A Project, an Opportunity or a contract: ``get`` and attribute access; a field it lacks
	reads as None."""

	def __getattr__(self, name):
		if name.startswith("__"):
			raise AttributeError(name)
		return self.get(name)

	def __setattr__(self, name, value):
		self[name] = value

	def append(self, table, row):
		self.setdefault(table, []).append(row)


class _Meta:
	def __init__(self, doctype):
		self.doctype = doctype

	def has_field(self, field):
		return field in frappe.schema.get(self.doctype, set())


class _Db:
	def get_value(self, doctype, name, fields, as_dict=False, **kwargs):
		missing = [field for field in fields if field not in frappe.schema.get(doctype, set())]
		if missing:
			raise Exception(f"Unknown column {missing[0]}")
		frappe.reads.append((doctype, name))
		row = frappe.records.get(doctype, {}).get(name)
		if row is None:
			return None
		return _Record({field: row.get(field) for field in fields})


def _get_doc(doctype, name=None, *args, **kwargs):
	row = frappe.records.get(doctype, {}).get(name)
	if row is None:
		raise Exception(f"{doctype} {name} not found")
	return _Record(dict(row, name=name))


def setUpModule():
	global frappe, pc
	_modules_before.update(sys.modules)
	for name in STUBBED:
		_saved_modules[name] = sys.modules.pop(name, None)
	for name in [n for n in sys.modules if n.startswith(f"{PACKAGE}.")]:
		_saved_modules.setdefault(name, sys.modules.pop(name))

	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")
	utils.cint = lambda value: int(float(value or 0))
	utils.flt = lambda value, precision=None: float(value or 0)
	utils.today = lambda: "2026-12-08"
	utils.escape_html = lambda value: value
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = type("Document", (), {})
	frappe.utils = utils
	frappe.model = model
	model.document = document
	frappe._ = lambda text, *a, **k: text
	frappe.whitelist = lambda *a, **k: (a[0] if a and callable(a[0]) else (lambda fn: fn))
	frappe.db = _Db()
	frappe.get_meta = _Meta
	frappe.get_doc = _get_doc
	frappe.get_traceback = lambda *a, **k: "traceback"
	frappe.log_error = lambda *a, **k: frappe.logged.append((a, k))

	flags = types.ModuleType("erpnext_enhancements.feature_flags")
	flags.throw_if_process_automation_disabled = lambda *a, **k: None
	# The package's own __init__ imports half the app; only two of its modules matter here, and
	# contract_style (print CSS) is not one this suite reads.
	package = types.ModuleType(PACKAGE)
	package.__path__ = [str(REPO_ROOT / "erpnext_enhancements" / "project_enhancements")]
	style = types.ModuleType(f"{PACKAGE}.contract_style")
	package.contract_style = style
	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": utils,
			"frappe.model": model,
			"frappe.model.document": document,
			"erpnext_enhancements.feature_flags": flags,
			PACKAGE: package,
			f"{PACKAGE}.contract_style": style,
		}
	)
	_reset()

	pc = importlib.import_module(CONTROLLER)


def tearDownModule():
	for name in set(sys.modules) - _modules_before:
		if name == "frappe" or name.startswith(("frappe.", "erpnext_enhancements")):
			sys.modules.pop(name, None)
	for name, module in _saved_modules.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module


def _reset(**records):
	frappe.schema = {doctype: set(fields) for doctype, fields in SCHEMA.items()}
	frappe.records = {"Address": dict(ADDRESSES), "Contact": dict(CONTACTS), "Project": {}, "Opportunity": {}}
	for doctype, rows in records.items():
		frappe.records.setdefault(doctype, {}).update(rows)
	frappe.reads = []
	frappe.logged = []


def _contract(template_key="owner", **fields):
	return _Record(dict({"template_key": template_key, "party_type": "Customer"}, **fields))


#: A Project made from an Opportunity, as crm_enhancements/project_copy.py leaves it.
FROM_DEAL = {
	"project_name": "Example Plaza Water Wall",
	"customer": "Example Holdings",
	"custom_opportunity": "CRM-OPP-0001",
	"primary_address": "SITE-Plaza",
	"primary_contact": "Riley Sample-Plaza",
	"primary_contact_phone": "+18015550100",
	"primary_contact_email": "riley.site@example.test",
}

#: The deal, whose own contact is somebody else.
DEAL = {
	"opportunity_from": "Customer",
	"party_name": "Example Holdings",
	"contact_person": "Morgan Other",
	"contact_display": "Morgan Other",
	"contact_mobile": "+18015550999",
	"contact_email": "morgan@example.test",
}


# --------------------------------------------------------------------------- the site


class TestSiteAddress(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_a_typed_address_is_kept_as_typed(self):
		proj = {
			"custom_project_address": " 1 Typed St, Springfield, UT 84000 ",
			"primary_address": "SITE-Plaza",
		}
		self.assertEqual(pc.project_site_address(proj), "1 Typed St, Springfield, UT 84000")
		self.assertNotIn(("Address", "SITE-Plaza"), frappe.reads)

	def test_the_primary_address_on_one_line(self):
		proj = {"primary_address": "SITE-Plaza", "custom_customer__lead_address": "BILL-Office"}
		self.assertEqual(pc.project_site_address(proj), "12 Example Way, Suite 4, Springfield, UT 84000")

	def test_the_primary_address_on_a_certificates_two_lines(self):
		self.assertEqual(
			pc.project_site_address({"primary_address": "SITE-Plaza"}, two_lines=True),
			"12 Example Way, Suite 4\nSpringfield, UT 84000",
		)

	def test_the_customer_or_lead_address_comes_last(self):
		for primary in (None, "SITE-Blank", "SITE-Gone"):
			with self.subTest(primary=primary):
				proj = {"primary_address": primary, "custom_customer__lead_address": "BILL-Office"}
				self.assertEqual(pc.project_site_address(proj), "400 Ledger Ave, Capital City, NV 89000")

	def test_an_address_with_no_street_reads_as_its_one_line_text(self):
		self.assertEqual(
			pc.project_site_address({"primary_address": "SITE-OneLine"}),
			"Mile 3, Canyon Road, Springfield, UT",
		)

	def test_a_site_without_the_full_address_column_still_reads_the_lines(self):
		frappe.schema["Address"].discard("custom_full_address")
		self.assertEqual(
			pc.project_site_address({"primary_address": "SITE-Plaza"}),
			"12 Example Way, Suite 4, Springfield, UT 84000",
		)

	def test_no_site_is_none(self):
		self.assertIsNone(pc.project_site_address({}))


# --------------------------------------------------------------------------- the person


class TestSitePerson(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_the_primary_contact_with_the_projects_phone_and_email(self):
		self.assertEqual(
			pc.project_site_person(FROM_DEAL),
			{
				"contact_person": "Riley Sample",
				"contact_phone": "+18015550100",
				"contact_email": "riley.site@example.test",
			},
		)

	def test_the_contacts_own_phone_and_email_when_the_project_holds_none(self):
		proj = {"primary_contact": "Riley Sample-Plaza"}
		self.assertEqual(
			pc.project_site_person(proj),
			{
				"contact_person": "Riley Sample",
				"contact_phone": "+18015550101",
				"contact_email": "riley@example.test",
			},
		)

	def test_a_contact_without_a_full_name_reads_first_and_last(self):
		person = pc.project_site_person({"primary_contact": "Casey Example"})
		self.assertEqual(person["contact_person"], "Casey Example")
		self.assertEqual(person["contact_phone"], "+18015550102")
		self.assertEqual(person["contact_email"], "casey@example.test")

	def test_the_typed_person_never_fills_a_primary_contacts_blank(self):
		proj = {
			"primary_contact": "Quiet Person",
			"custom_customer_name": "Typed Name",
			"custom_customer_phone": "801-555-0177",
			"custom_customer_email": "typed@example.test",
		}
		self.assertEqual(
			pc.project_site_person(proj),
			{"contact_person": "Quiet Person", "contact_phone": None, "contact_email": None},
		)

	def test_the_typed_person_whole_when_there_is_no_primary_contact(self):
		proj = {
			"custom_customer_name": "Typed Name",
			"custom_customer_phone": "",
			"custom_contact_phone": "801-555-0177",
			"custom_customer_email": "typed@example.test",
		}
		self.assertEqual(
			pc.project_site_person(proj),
			{
				"contact_person": "Typed Name",
				"contact_phone": "801-555-0177",
				"contact_email": "typed@example.test",
			},
		)

	def test_a_primary_contact_that_gives_nothing_falls_back_to_the_typed_person(self):
		proj = {"primary_contact": "Empty Contact", "custom_customer_name": "Typed Name"}
		self.assertEqual(
			pc.project_site_person(proj),
			{"contact_person": "Typed Name", "contact_phone": None, "contact_email": None},
		)

	def test_a_site_without_the_custom_contact_fields_reads_the_stock_ones(self):
		frappe.schema["Contact"] -= {"custom_mobile_number", "custom_phone_number", "custom_email"}
		person = pc.project_site_person({"primary_contact": "Riley Sample-Plaza"})
		self.assertEqual(person["contact_phone"], "+18015550199")
		self.assertEqual(person["contact_email"], "old-riley@example.test")

	def test_nothing_is_all_none(self):
		self.assertEqual(
			pc.project_site_person({}), {"contact_person": None, "contact_phone": None, "contact_email": None}
		)


# --------------------------------------------------------------------------- the whole prefill


class TestPrefillFromProject(unittest.TestCase):
	def test_a_contract_from_a_project_made_from_a_deal(self):
		_reset(Project={"PRJ-0001": dict(FROM_DEAL)}, Opportunity={"CRM-OPP-0001": dict(DEAL)})
		doc = _contract()
		pc._prefill_from_project(doc, "PRJ-0001")
		self.assertEqual(doc.site_address, "12 Example Way, Suite 4, Springfield, UT 84000")
		self.assertEqual(
			(doc.contact_person, doc.contact_phone, doc.contact_email),
			("Riley Sample", "+18015550100", "riley.site@example.test"),
		)
		self.assertEqual(doc.party, "Example Holdings")
		self.assertEqual(doc.opportunity, "CRM-OPP-0001")

	def test_the_deals_contact_never_fills_the_primary_contacts_blank(self):
		project = dict(
			FROM_DEAL, primary_contact="Quiet Person", primary_contact_phone=None, primary_contact_email=None
		)
		_reset(Project={"PRJ-0001": project}, Opportunity={"CRM-OPP-0001": dict(DEAL)})
		doc = _contract()
		pc._prefill_from_project(doc, "PRJ-0001")
		self.assertEqual(
			(doc.contact_person, doc.contact_phone, doc.contact_email), ("Quiet Person", None, None)
		)

	def test_a_project_with_no_person_takes_the_deals_whole(self):
		project = {"project_name": "Bare", "custom_opportunity": "CRM-OPP-0001"}
		_reset(Project={"PRJ-0002": project}, Opportunity={"CRM-OPP-0001": dict(DEAL)})
		doc = _contract()
		pc._prefill_from_project(doc, "PRJ-0002")
		self.assertEqual(
			(doc.contact_person, doc.contact_phone, doc.contact_email),
			("Morgan Other", "+18015550999", "morgan@example.test"),
		)
		self.assertIsNone(doc.site_address)

	def test_a_contract_from_the_deal_alone_is_unchanged(self):
		_reset(Opportunity={"CRM-OPP-0001": dict(DEAL)})
		doc = _contract()
		pc._prefill_from_opportunity(doc, "CRM-OPP-0001")
		self.assertEqual(
			(doc.contact_person, doc.contact_phone, doc.contact_email),
			("Morgan Other", "+18015550999", "morgan@example.test"),
		)

	def test_a_site_already_on_the_contract_is_kept(self):
		_reset(Project={"PRJ-0001": dict(FROM_DEAL)}, Opportunity={"CRM-OPP-0001": dict(DEAL)})
		doc = _contract(site_address="Typed on the draft")
		pc._prefill_from_project(doc, "PRJ-0001")
		self.assertEqual(doc.site_address, "Typed on the draft")


class TestCertificateOfWarranty(unittest.TestCase):
	def test_the_primary_address_prints_on_two_lines(self):
		_reset(
			Project={"PRJ-0001": dict(FROM_DEAL, custom_production_completed="2026-11-30")},
			Opportunity={"CRM-OPP-0001": dict(DEAL)},
		)
		doc = _contract(template_key="warranty")
		pc._prefill_from_project(doc, "PRJ-0001")
		self.assertEqual(doc.site_address, "12 Example Way, Suite 4\nSpringfield, UT 84000")
		self.assertEqual(doc.warranty_start_date, "2026-11-30")
		self.assertEqual(frappe.logged, [])

	def test_a_typed_line_is_split_before_city_state_zip(self):
		project = dict(FROM_DEAL, custom_project_address="1 Typed St, Springfield, UT 84000")
		_reset(Project={"PRJ-0001": project}, Opportunity={"CRM-OPP-0001": dict(DEAL)})
		doc = _contract(template_key="warranty")
		pc._prefill_from_project(doc, "PRJ-0001")
		self.assertEqual(doc.site_address, "1 Typed St\nSpringfield, UT 84000")

	def test_the_customer_or_lead_address_when_there_is_no_primary_address(self):
		project = dict(FROM_DEAL, primary_address=None, custom_customer__lead_address="BILL-Office")
		_reset(Project={"PRJ-0001": project}, Opportunity={"CRM-OPP-0001": dict(DEAL)})
		doc = _contract(template_key="warranty")
		pc._prefill_from_project(doc, "PRJ-0001")
		self.assertEqual(doc.site_address, "400 Ledger Ave\nCapital City, NV 89000")


if __name__ == "__main__":
	unittest.main()
