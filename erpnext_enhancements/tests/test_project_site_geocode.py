# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Where the site geocoder finds a Project's job site: ``workforce/sites.py`` (v1.883.0).

A Project made from an Opportunity holds its job site in ERPNext's own **Primary Address** link
(``crm_enhancements/project_copy.py`` copies the deal's) and none of the two fields this module
used to read, the typed ``custom_project_address`` and the ``custom_customer__lead_address`` link.
On production on 2026-12-08, 0 of the 52 Projects made from a deal since 2026-06-01 held either,
and 0 of them had a site point. Pins:

* **The order** ``project_address_text`` reads: the typed address, then the Primary Address, then
  the Customer / Lead Address; a linked Address as its ``custom_full_address``, else its lines;
  one with nothing written on it gives way to the next link.
* **Every path that leads to a geocode** sees the Primary Address: the Project save hook (a new
  Project, an unchanged one without a point, a moved site), the geocode itself (it asks for the
  column and sends that text to Google), and the daily backfill's candidate filter.
* **The bulk resolver** reads a pinned Primary Address, and takes its Address from the first link
  the Project names, never the billing office's pin over the job site's own geocoded point.
* **The calendar-sync readers** build their project rows with ``primary_address`` in them; without
  it the reader above would read blank for them.

Bench-free: it installs its own ``frappe`` stub, runs the real module, and puts ``sys.modules``
back afterwards.

Run: python -m unittest erpnext_enhancements.tests.test_project_site_geocode
"""

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

APP = REPO_ROOT / "erpnext_enhancements"

STUBBED = (
	"frappe",
	"frappe.utils",
	"erpnext_enhancements.workforce",
	"erpnext_enhancements.workforce.sites",
)
_saved_modules = {}
_modules_before = set()
frappe = None
sites = None

#: The columns the fake site has, per doctype (a fresh site lacks some; see test_missing_columns).
SCHEMA = {
	"Project": {
		"name",
		"is_active",
		"modified",
		"custom_project_address",
		"primary_address",
		"custom_customer__lead_address",
		"custom_site_latitude",
		"custom_site_longitude",
		"custom_site_location_source",
		"custom_site_geocoded_from",
	},
	"Address": {
		"name",
		"address_line1",
		"address_line2",
		"city",
		"state",
		"pincode",
		"country",
		"custom_full_address",
		"custom_latitude",
		"custom_longitude",
	},
}


class _Row(dict):
	def __getattr__(self, name):
		try:
			return self[name]
		except KeyError:
			raise AttributeError(name) from None


def _matches(row, filters):
	for field, condition in (filters or {}).items():
		value = row.get(field)
		if isinstance(condition, list):
			operator, operand = condition
			if operator == "in" and value not in operand:
				return False
			if operator == "!=" and value == operand:
				return False
		elif value != condition:
			return False
	return True


def _matches_any(row, or_filters):
	if not or_filters:
		return True
	for field, operator, operand in or_filters:
		value = row.get(field)
		if operator == "is" and operand == "not set" and value in (None, ""):
			return True
		if operator == "=" and (value or 0) == operand:
			return True
	return False


class _Db:
	def has_column(self, doctype, column):
		if doctype not in frappe.schema:
			raise Exception(f"no table {doctype}")
		return column in frappe.schema[doctype]

	def table_exists(self, doctype):
		return False

	def get_value(self, doctype, name, fields, as_dict=False, **kwargs):
		frappe.reads.append((doctype, name, tuple(fields)))
		row = frappe.records.get(doctype, {}).get(name)
		if row is None:
			return None
		return _Row({field: row.get(field) for field in fields})

	def set_value(self, doctype, name, values, update_modified=True):
		frappe.writes.append((doctype, name, dict(values)))

	def get_single_value(self, doctype, field):
		return 0


def _get_all(doctype, filters=None, or_filters=None, fields=None, order_by=None, limit=None, **kwargs):
	frappe.listed.append((doctype, tuple(fields or ())))
	out = []
	for name, row in frappe.records.get(doctype, {}).items():
		row = dict(row, name=name)
		if _matches(row, filters) and _matches_any(row, or_filters):
			out.append(_Row({field: row.get(field) for field in fields or ["name"]}))
	return out


class _TravelSettings:
	def get_password(self, field, raise_exception=True):
		return "SERVER-KEY" if field == "google_geocoding_api_key" else None


def setUpModule():
	global frappe, sites
	_modules_before.update(sys.modules)
	for name in STUBBED:
		_saved_modules[name] = sys.modules.pop(name, None)

	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")
	utils.flt = lambda value, precision=None: float(value or 0)
	utils.cint = lambda value: int(float(value or 0))
	frappe.utils = utils
	frappe._ = lambda text, *a, **k: text
	frappe.db = _Db()
	frappe.get_all = _get_all
	frappe.get_cached_doc = lambda doctype, *a, **k: _TravelSettings()
	frappe.get_traceback = lambda *a, **k: "traceback"
	frappe.log_error = lambda *a, **k: frappe.logged.append((a, k))
	frappe.enqueue = lambda method, **kwargs: frappe.enqueued.append((method, kwargs))
	frappe.flags = types.SimpleNamespace(in_migrate=False, in_install=False, in_patch=False)
	sys.modules.update({"frappe": frappe, "frappe.utils": utils})
	_reset()

	sites = importlib.import_module("erpnext_enhancements.workforce.sites")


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
	frappe.schema = {doctype: set(columns) for doctype, columns in SCHEMA.items()}
	frappe.records = {"Project": {}, "Address": dict(_ADDRESSES)}
	for doctype, rows in records.items():
		frappe.records.setdefault(doctype, {}).update(rows)
	frappe.reads = []
	frappe.writes = []
	frappe.listed = []
	frappe.logged = []
	frappe.enqueued = []


#: The job site (written as one line by the Places picker), the customer's billing office in
#: another city, a site with only its lines, and one with nothing written on it.
_ADDRESSES = {
	"SITE-Plaza": {
		"address_line1": "12 Example Way",
		"city": "Springfield",
		"state": "UT",
		"pincode": "84000",
		"country": "United States",
		"custom_full_address": "12 Example Way, Springfield, UT 84000, USA",
	},
	"BILL-Office": {
		"address_line1": "400 Ledger Ave",
		"city": "Capital City",
		"state": "NV",
		"pincode": "89000",
		"custom_full_address": "400 Ledger Ave, Capital City, NV 89000, USA",
		"custom_latitude": 36.1,
		"custom_longitude": -115.1,
	},
	"SITE-Lines": {
		"address_line1": "7 Fountain Ct",
		"address_line2": "Unit B",
		"city": "Riverton",
		"state": "UT",
		"pincode": "84065",
		"country": "United States",
	},
	"SITE-Blank": {},
}


class _ProjectDoc:
	"""A Project in an ``on_update`` hook: attributes for the fields it has, ``name``, and what it
	held before this save (``None`` for a new one)."""

	def __init__(self, name="PRJ-0001", before=None, **fields):
		self.name = name
		self._before = before
		for field, value in fields.items():
			setattr(self, field, value)

	def get_doc_before_save(self):
		return self._before


# --------------------------------------------------------------------------- the reader


class TestProjectAddressText(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_the_order_is_typed_then_primary_then_customer_or_lead(self):
		self.assertEqual(
			sites.PROJECT_ADDRESS_FIELDS,
			("custom_project_address", "primary_address", "custom_customer__lead_address"),
		)

	def test_a_typed_address_wins(self):
		row = {
			"custom_project_address": "  1 Typed St, Springfield, UT  ",
			"primary_address": "SITE-Plaza",
			"custom_customer__lead_address": "BILL-Office",
		}
		self.assertEqual(sites.project_address_text(row), "1 Typed St, Springfield, UT")

	def test_the_primary_address_comes_before_the_customer_or_lead_address(self):
		row = {"primary_address": "SITE-Plaza", "custom_customer__lead_address": "BILL-Office"}
		self.assertEqual(sites.project_address_text(row), "12 Example Way, Springfield, UT 84000, USA")

	def test_a_project_made_from_an_opportunity_holds_only_the_primary_address(self):
		row = {
			"custom_project_address": None,
			"primary_address": "SITE-Plaza",
			"custom_customer__lead_address": None,
		}
		self.assertEqual(sites.project_address_text(row), "12 Example Way, Springfield, UT 84000, USA")

	def test_an_address_without_a_full_line_reads_as_its_lines_joined(self):
		self.assertEqual(
			sites.project_address_text({"primary_address": "SITE-Lines"}),
			"7 Fountain Ct, Unit B, Riverton, UT, 84065, United States",
		)

	def test_an_empty_or_missing_primary_address_gives_way_to_the_next_link(self):
		for name in ("SITE-Blank", "SITE-Gone"):
			with self.subTest(primary=name):
				row = {"primary_address": name, "custom_customer__lead_address": "BILL-Office"}
				self.assertEqual(
					sites.project_address_text(row), "400 Ledger Ave, Capital City, NV 89000, USA"
				)

	def test_a_row_built_without_the_primary_address_still_reads_the_older_link(self):
		self.assertEqual(
			sites.project_address_text({"custom_customer__lead_address": "SITE-Plaza"}),
			"12 Example Way, Springfield, UT 84000, USA",
		)

	def test_nothing_reads_as_blank(self):
		self.assertEqual(sites.project_address_text({}), "")
		self.assertEqual(
			sites.project_address_text({"primary_address": "", "custom_project_address": "  "}), ""
		)

	def test_a_site_without_the_full_address_column_reads_the_lines(self):
		frappe.schema["Address"].discard("custom_full_address")
		self.assertEqual(
			sites.project_address_text({"primary_address": "SITE-Plaza"}),
			"12 Example Way, Springfield, UT, 84000, United States",
		)


# --------------------------------------------------------------------------- the save hook


class TestProjectSaveHook(unittest.TestCase):
	def setUp(self):
		_reset()

	def test_the_change_key_follows_the_same_order(self):
		doc = _ProjectDoc(
			custom_project_address="",
			primary_address="SITE-Plaza",
			custom_customer__lead_address="BILL-Office",
		)
		self.assertEqual(sites._doc_address_text(doc), "SITE-Plaza")
		doc.custom_project_address = "1 Typed St"
		self.assertEqual(sites._doc_address_text(doc), "1 Typed St")
		self.assertEqual(
			sites._doc_address_text(_ProjectDoc(custom_customer__lead_address="BILL-Office")), "BILL-Office"
		)

	def test_a_doc_without_the_fields_reads_blank_instead_of_raising(self):
		# doc_events fire during ERPNext's own test bootstrap, before the custom fields exist.
		self.assertEqual(sites._doc_address_text(_ProjectDoc()), "")

	def test_a_new_project_with_only_a_primary_address_is_geocoded(self):
		sites.on_project_update(_ProjectDoc(primary_address="SITE-Plaza"))
		self.assertEqual(len(frappe.enqueued), 1)
		method, kwargs = frappe.enqueued[0]
		self.assertEqual(method, "erpnext_enhancements.workforce.sites.geocode_project")
		self.assertEqual(kwargs["project"], "PRJ-0001")
		self.assertFalse(kwargs["force"])
		self.assertTrue(kwargs["enqueue_after_commit"])

	def test_a_saved_project_still_without_a_point_is_geocoded(self):
		before = _ProjectDoc(primary_address="SITE-Plaza")
		sites.on_project_update(_ProjectDoc(before=before, primary_address="SITE-Plaza"))
		self.assertEqual(len(frappe.enqueued), 1)
		self.assertFalse(frappe.enqueued[0][1]["force"])

	def test_an_unchanged_project_with_a_point_is_left_alone(self):
		before = _ProjectDoc(primary_address="SITE-Plaza")
		doc = _ProjectDoc(
			before=before,
			primary_address="SITE-Plaza",
			custom_site_latitude=40.5,
			custom_site_longitude=-111.9,
		)
		sites.on_project_update(doc)
		self.assertEqual(frappe.enqueued, [])

	def test_a_moved_primary_address_re_geocodes(self):
		before = _ProjectDoc(primary_address="SITE-Plaza")
		doc = _ProjectDoc(
			before=before,
			primary_address="SITE-Lines",
			custom_site_latitude=40.5,
			custom_site_longitude=-111.9,
		)
		sites.on_project_update(doc)
		self.assertEqual(len(frappe.enqueued), 1)
		self.assertTrue(frappe.enqueued[0][1]["force"])

	def test_a_project_with_no_site_at_all_is_not_geocoded(self):
		sites.on_project_update(_ProjectDoc())
		self.assertEqual(frappe.enqueued, [])


# --------------------------------------------------------------------------- the geocode itself


class TestGeocodeProject(unittest.TestCase):
	def setUp(self):
		_reset(Project={"PRJ-0001": {"is_active": "Yes", "primary_address": "SITE-Plaza"}})

	def test_it_asks_for_the_primary_address_and_sends_its_text_to_google(self):
		calls = []

		def geocode_text(address, timeout=None):
			calls.append(address)
			return {"lat": 40.5, "lng": -111.9, "state": "UT", "country": "US"}, None

		with mock.patch.object(sites, "geocode_text", geocode_text):
			point = sites.geocode_project("PRJ-0001")

		self.assertEqual(point, {"lat": 40.5, "lng": -111.9})
		project_read = next(r for r in frappe.reads if r[0] == "Project")
		self.assertIn("primary_address", project_read[2])
		self.assertEqual(calls, ["12 Example Way, Springfield, UT 84000, USA"])
		self.assertEqual(len(frappe.writes), 1)
		doctype, name, values = frappe.writes[0]
		self.assertEqual((doctype, name), ("Project", "PRJ-0001"))
		self.assertEqual(values["custom_site_location_source"], "Geocoded")
		self.assertEqual(values["custom_site_geocoded_from"], "12 Example Way, Springfield, UT 84000, USA")
		self.assertEqual(frappe.logged, [])

	def test_a_project_with_no_site_makes_no_call(self):
		frappe.records["Project"]["PRJ-0001"]["primary_address"] = None
		with mock.patch.object(sites, "geocode_text", side_effect=AssertionError("no call expected")):
			self.assertIsNone(sites.geocode_project("PRJ-0001"))
		self.assertEqual(frappe.writes, [])

	def test_a_site_whose_project_lacks_the_primary_address_column_still_works(self):
		frappe.schema["Project"].discard("primary_address")
		frappe.records["Project"]["PRJ-0001"]["custom_customer__lead_address"] = "SITE-Lines"
		with mock.patch.object(
			sites, "geocode_text", return_value=({"lat": 40.5, "lng": -111.9}, None)
		) as call:
			sites.geocode_project("PRJ-0001")
		call.assert_called_once_with("7 Fountain Ct, Unit B, Riverton, UT, 84065, United States")


# --------------------------------------------------------------------------- the daily backfill


class TestBackfill(unittest.TestCase):
	def setUp(self):
		_reset(
			Project={
				"PRJ-PRIMARY": {"is_active": "Yes", "primary_address": "SITE-Plaza"},
				"PRJ-LEGACY": {"is_active": "Yes", "custom_customer__lead_address": "SITE-Lines"},
				"PRJ-NOTHING": {"is_active": "Yes"},
				"PRJ-PINNED": {
					"is_active": "Yes",
					"primary_address": "SITE-Plaza",
					"custom_site_latitude": 40.5,
					"custom_site_longitude": -111.9,
				},
				"PRJ-CLOSED": {"is_active": "No", "primary_address": "SITE-Plaza"},
			}
		)

	def test_a_project_with_only_a_primary_address_is_a_candidate(self):
		self.assertEqual(sites.backfill_missing_site_coordinates(), 2)
		enqueued = sorted(kwargs["project"] for _method, kwargs in frappe.enqueued)
		self.assertEqual(enqueued, ["PRJ-LEGACY", "PRJ-PRIMARY"])
		listed = next(fields for doctype, fields in frappe.listed if doctype == "Project")
		self.assertIn("primary_address", listed)

	def test_the_limit_still_holds(self):
		self.assertEqual(sites.backfill_missing_site_coordinates(limit=1), 1)


# --------------------------------------------------------------------------- the bulk resolver


class TestSiteCoordinatesBulk(unittest.TestCase):
	def setUp(self):
		addresses = dict(_ADDRESSES)
		addresses["SITE-Pinned"] = dict(
			_ADDRESSES["SITE-Plaza"], custom_latitude=40.6, custom_longitude=-111.8
		)
		_reset(
			Address=addresses,
			Project={
				# A Project made from an Opportunity whose Primary Address carries a pin.
				"PRJ-A": {"primary_address": "SITE-Pinned"},
				# A job site with no pin, the billing office with one, and the job site's own point.
				"PRJ-B": {
					"primary_address": "SITE-Plaza",
					"custom_customer__lead_address": "BILL-Office",
					"custom_site_latitude": 40.5,
					"custom_site_longitude": -111.9,
					"custom_site_location_source": "Geocoded",
				},
				# The older link alone, as before.
				"PRJ-C": {"custom_customer__lead_address": "BILL-Office"},
			},
		)

	def test_a_pinned_primary_address_is_the_site(self):
		found = sites.site_coordinates_bulk(["PRJ-A"])
		self.assertEqual(found["PRJ-A"]["source"], "Address")
		self.assertEqual((found["PRJ-A"]["lat"], found["PRJ-A"]["lng"]), (40.6, -111.8))

	def test_the_billing_office_pin_never_beats_the_job_site(self):
		found = sites.site_coordinates_bulk(["PRJ-B"])
		self.assertEqual(found["PRJ-B"]["source"], "Geocoded")
		self.assertEqual((found["PRJ-B"]["lat"], found["PRJ-B"]["lng"]), (40.5, -111.9))

	def test_the_older_link_alone_still_resolves(self):
		found = sites.site_coordinates_bulk(["PRJ-C"])
		self.assertEqual(found["PRJ-C"]["source"], "Address")
		self.assertEqual((found["PRJ-C"]["lat"], found["PRJ-C"]["lng"]), (36.1, -115.1))


# --------------------------------------------------------------------------- the other readers


def _function_source(path, name):
	text = path.read_text(encoding="utf-8")
	for node in ast.walk(ast.parse(text)):
		if isinstance(node, ast.FunctionDef) and node.name == name:
			return ast.get_source_segment(text, node)
	raise AssertionError(f"{name} not found in {path}")


class TestCalendarSyncRows(unittest.TestCase):
	"""``project_address_text`` reads only what the row it is given holds, so each caller that
	builds a row must ask for ``primary_address``, between the typed address and the older link."""

	def _assert_in_order(self, source):
		positions = [
			source.find(f'"{field}"') for field in ("primary_address", "custom_customer__lead_address")
		]
		self.assertNotIn(-1, positions, source)
		self.assertLess(positions[0], positions[1], source)

	def test_the_calendar_sources_project_row(self):
		self._assert_in_order(
			_function_source(APP / "project_enhancements" / "calendar_sync" / "sources.py", "_project_row")
		)

	def test_the_cutover_profile_candidates(self):
		self._assert_in_order(
			_function_source(
				APP / "project_enhancements" / "calendar_sync" / "cutover.py", "profile_candidates"
			)
		)


if __name__ == "__main__":
	unittest.main()
