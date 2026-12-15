"""Supplier portal step S1 (portals): suppliers answer Requests for Quotation on /supplier. Bench-free.

The code is EXECUTED against a small ``frappe`` stub with in-memory tables, installed in
``setUpModule`` and removed in ``tearDownModule`` (its own CI step, so it cannot cross-talk with
another suite's stub). Files are read where a rule is about the source itself; the page template is
rendered through jinja2.

Run: python -m unittest erpnext_enhancements.tests.test_supplier_portal -v

The ones that matter most:

* :class:`TestScope`, :class:`TestRequestDetail` -- a supplier sees only submitted requests sent to
  their own Suppliers, found through their Contact links (never ``Supplier.portal_users``), never
  another supplier on the same request, and "not yours" reads exactly like "not there".
* :class:`TestParseAnswer`, :class:`TestBuildQuotation` -- a rate on every line, and nothing from
  the request body reaches the quotation but the allowlisted fields; item, quantity and unit come
  from the request's own row.
* :class:`TestAnswerEndpoint` -- one draft per supplier per request, portal accounts only, and a
  quotation that comes back with a price-list rate or discount in it is refused, not kept.
* :class:`TestNewRequestEmail` -- only while invitations are open, only to the supplier's own portal
  accounts, never a sign-in key, never twice to an address ERPNext emails itself.
* :class:`TestStockEndpoints` -- ERPNext's own portal Purchase Invoice and Supplier Quotation
  endpoints refuse portal accounts, and their originals are sealed.
"""

import ast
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
REPO = APP.parent
if str(REPO) not in sys.path:
	sys.path.insert(0, str(REPO))

TODAY = datetime.date(2026, 12, 1)

STUBBED = (
	"frappe",
	"frappe.utils",
	"frappe.rate_limiter",
	"frappe.website",
	"frappe.website.utils",
	"frappe.desk",
	"frappe.desk.doctype",
	"frappe.desk.doctype.notification_log",
	"frappe.desk.doctype.notification_log.notification_log",
	"erpnext",
	"erpnext.accounts",
	"erpnext.accounts.party",
	"erpnext.accounts.doctype",
	"erpnext.accounts.doctype.accounting_dimension",
	"erpnext.accounts.doctype.accounting_dimension.accounting_dimension",
	"erpnext_enhancements.email_style",
	"erpnext_enhancements.stripe_payments",
	"erpnext_enhancements.stripe_payments.core",
	"erpnext_enhancements.stripe_payments.core.api",
	"frappe.model",
	"frappe.model.document",
)
MODULES = (
	"erpnext_enhancements.portals.route_guard",
	"erpnext_enhancements.portals.customer",
	"erpnext_enhancements.portals.parties",
	"erpnext_enhancements.portals.access",
	"erpnext_enhancements.portals.doctype.portal_access_grant.portal_access_grant",
	"erpnext_enhancements.portals.supplier",
	"erpnext_enhancements.portals.stock_endpoints",
	"erpnext_enhancements.portals.invite",
	"erpnext_enhancements.portal_login",
)
_SAVED = {}


class Redirect(Exception):
	pass


class Thrown(Exception):
	pass


class NotFound(LookupError):
	pass


class Dict(dict):
	__getattr__ = dict.get

	def __setattr__(self, key, value):
		self[key] = value

	def set(self, key, value):
		self[key] = value


def _matches(row, filters):
	for key, want in (filters or {}).items():
		have = row.get(key)
		if isinstance(want, (list, tuple)):
			op, value = want[0], want[1]
			if op == "in":
				if have not in value:
					return False
			elif op == "<":
				if not (have is not None and have < value):
					return False
			elif op == "is":
				if (value == "set") != bool(have):
					return False
			else:
				raise AssertionError(f"filter op {op!r} not in the stub")
		elif have != want:
			return False
	return True


def _query(rows, filters=None, fields=None, pluck=None, order_by=None, limit_page_length=0, **kw):
	out = [Dict(r) for r in rows if _matches(r, filters)]
	if order_by:
		for part in reversed([p.strip() for p in order_by.split(",")]):
			field, _sp, direction = part.partition(" ")
			out.sort(key=lambda r, f=field: (r.get(f) is None, r.get(f)), reverse=direction.strip() == "desc")
	if limit_page_length:
		out = out[:limit_page_length]
	if pluck:
		return [r.get(pluck) for r in out]
	if fields:
		return [Dict({f: r.get(f) for f in fields}) for r in out]
	return [Dict(name=r.get("name")) for r in out]


class Quotation(Dict):
	"""What ``frappe.new_doc("Supplier Quotation")`` hands back, with ERPNext's fill-in simulated."""

	def __init__(self):
		super().__init__(doctype="Supplier Quotation", items=[])
		self.__dict__["flags"] = types.SimpleNamespace(ignore_permissions=False)

	def append(self, table, values):
		row = Dict(values)
		self[table].append(row)
		return row

	def run_method(self, method):
		frappe_stub.state.ran.append(method)
		frappe_stub.state.fill(self)

	def insert(self):
		frappe_stub.state.on_insert(self)
		self["name"] = "SQ-0001"
		frappe_stub.state.inserted.append(self)
		return self

	def add_comment(self, kind, text):
		frappe_stub.state.comments.append((self.doctype, kind, text))


class NewDoc(Dict):
	"""``frappe.get_doc({...})`` for a new User or Contact: tables start empty, insert names it."""

	def __init__(self, values):
		super().__init__(values)
		self.setdefault("links", [])
		self.__dict__["flags"] = types.SimpleNamespace()

	def append(self, table, values):
		self.setdefault(table, []).append(Dict(values))

	def insert(self, **kwargs):
		self.setdefault("name", self.get("email") or "CONT-NEW")
		frappe_stub.state.setdefault("made", []).append(self)
		return self


class RFQDoc(Dict):
	def add_comment(self, kind, text):
		frappe_stub.state.comments.append(("Request for Quotation", kind, text))


def erpnext_fill(quotation):
	"""ERPNext's set_missing_item_details, as far as it matters here: a price field that is still
	None is filled from the price list or the last purchase (erpnext v16.61.0, ``item.get(field) is
	None``)."""
	for item in quotation["items"]:
		for field in ("price_list_rate", "base_price_list_rate", "discount_percentage"):
			if item.get(field) is None:
				item[field] = 77.0


def _install_stub():
	for name in STUBBED + MODULES:
		_SAVED[name] = sys.modules.get(name)
		if name in MODULES:
			sys.modules.pop(name, None)

	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, *a, **k: text
	frappe._dict = Dict
	frappe.PermissionError = PermissionError
	frappe.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})
	frappe.DoesNotExistError = NotFound
	frappe.Redirect = Redirect
	frappe.session = types.SimpleNamespace(user="Guest")
	frappe.local = types.SimpleNamespace(flags=types.SimpleNamespace(redirect_location=None))
	frappe.form_dict = Dict()
	frappe.state = Dict()
	frappe.whitelisted = set()

	def reset():
		frappe.state.clear()
		frappe.state.update(
			users={},  # name -> {"user_type", "enabled"}
			roles=[],
			singles={("Portal Access Settings", "invitations_open"): 1},
			tables={},  # doctype -> [rows]
			docs={},  # (doctype, name) -> doc
			part_nos={},
			names={},  # (doctype, name) -> display name
			sql=[],
			sent=[],
			comments=[],
			logged=[],
			ran=[],
			inserted=[],
			notified=[],
			fill=erpnext_fill,
			on_insert=lambda quotation: None,
			sendmail_raises=False,
			has_permission=True,
			overrides={},
			attrs={},
		)
		frappe.form_dict.clear()
		frappe.whitelisted.clear()
		frappe.local.flags.redirect_location = None

	frappe.reset = reset

	def throw(message, exc=None):
		raise (exc or Thrown)(message)

	def get_all(doctype, **kwargs):
		frappe.state.setdefault("calls", []).append((doctype, kwargs))
		if doctype == "User":
			rows = [Dict(name=name, **row) for name, row in frappe.state.users.items()]
			return _query(rows, **kwargs)
		return _query(frappe.state.tables.get(doctype, []), **kwargs)

	def get_cached_value(doctype, name, field):
		if doctype == "User":
			row = frappe.state.users.get(name)
			return row and row.get(field)
		if doctype == "Company":
			return "USD"
		return None

	def get_doc(doctype, name=None):
		if isinstance(doctype, dict):
			return NewDoc(doctype)
		try:
			return frappe.state.docs[(doctype, name)]
		except KeyError:
			raise NotFound(f"{doctype} {name}") from None

	def sendmail(**kw):
		if frappe.state.sendmail_raises:
			raise RuntimeError("smtp down")
		frappe.state.sent.append(kw)

	def log_error(title=None, message=None, **kw):
		frappe.state.logged.append(title)
		frappe.state.setdefault("logged_kw", []).append(kw)

	def get_attr(path):
		if path in frappe.state.attrs:
			return frappe.state.attrs[path]
		raise ImportError(path)

	class DB:
		def get_single_value(self, doctype, field):
			return frappe.state.singles.get((doctype, field))

		def get_value(self, doctype, name, fields=None, as_dict=False, **kw):
			if isinstance(name, dict) and doctype != "Item Supplier":
				found = _query(frappe.state.tables.get(doctype, []), filters=name, pluck=fields)
				return found[0] if found else None
			if doctype == "User":
				row = frappe.state.users.get(name)
				if not row:
					return None
				found = Dict(name=name, **row)
				return found.get(fields) if isinstance(fields, str) else found
			if doctype == "Item Supplier":
				return frappe.state.part_nos.get((name["parent"], name["supplier"]))
			if doctype == "Contact":
				for row in frappe.state.tables.get("Contact", []):
					if row["name"] == name:
						return Dict(
							user=row.get("user"), email_id=row.get("email_id"), owner=row.get("owner")
						)
				return None
			return frappe.state.names.get((doctype, name))

		def sql(self, query, values=None, **kw):
			frappe.state.sql.append((query, values))
			if "`tabSupplier Quotation`" in query:
				supplier_name, rfq = values
				parents = {
					row.get("parent")
					for row in frappe.state.tables.get("Supplier Quotation Item", [])
					if row.get("request_for_quotation") == rfq
					and row.get("parenttype") == "Supplier Quotation"
				}
				found = _query(
					frappe.state.tables.get("Supplier Quotation", []),
					filters={
						"name": ["in", sorted(p for p in parents if p)],
						"supplier": supplier_name,
						"docstatus": ["<", 2],
					},
				)
				return [(row.get("name"),) for row in found]
			return []

		def table_exists(self, doctype):
			return True

		def exists(self, doctype, filters=None):
			return bool(
				_query(
					frappe.state.tables.get(doctype, []),
					filters=filters if isinstance(filters, dict) else {"name": filters},
				)
			)

		def count(self, doctype, filters=None):
			return len(_query(frappe.state.tables.get(doctype, []), filters=filters))

		def has_column(self, doctype, column):
			return False

	frappe.throw = throw
	frappe.whitelist = lambda **kw: (lambda fn: fn)
	frappe.get_all = get_all
	frappe.get_cached_value = get_cached_value
	frappe.get_doc = get_doc
	frappe.new_doc = lambda doctype: Quotation()
	frappe.get_roles = lambda user=None: list(frappe.state.roles)
	frappe.has_permission = lambda *a, **k: frappe.state.has_permission
	frappe.sendmail = sendmail
	frappe.log_error = log_error
	frappe.get_traceback = lambda: "traceback"
	frappe.format = lambda value, df=None: f"<{value}>"
	frappe.get_attr = get_attr
	frappe.override_whitelisted_method = lambda name: frappe.state.overrides.get(name, name)
	frappe.sessions = types.SimpleNamespace(get_csrf_token=lambda: "csrf-123")
	frappe.db = DB()

	utils = types.ModuleType("frappe.utils")
	utils.flt = lambda v=0, p=None: float(v or 0)
	utils.getdate = lambda v=None: v if isinstance(v, datetime.date) else datetime.date.fromisoformat(str(v))
	utils.nowdate = lambda: TODAY.isoformat()
	utils.now_datetime = lambda: datetime.datetime(2026, 12, 1, 12, 0)
	utils.add_days = lambda date, days: (utils.getdate(date) + datetime.timedelta(days=days))
	utils.get_url = lambda path="": "https://erp.example.com" + path
	utils.strip_html_tags = lambda text: re.sub(r"<[^>]*>", "", text or "")
	utils.validate_email_address = lambda email, throw=False: email if "@" in (email or "") else ""
	utils.fmt_money = lambda amount, currency=None, **kw: f"${amount:,.2f}"

	rate_limiter = types.ModuleType("frappe.rate_limiter")
	rate_limiter.rate_limit = lambda **kw: (lambda fn: fn)

	website = types.ModuleType("frappe.website")
	website_utils = types.ModuleType("frappe.website.utils")
	website_utils.build_response = lambda path, data, status, headers=None: (path, status, headers)

	notification_log = types.ModuleType("frappe.desk.doctype.notification_log.notification_log")
	notification_log.enqueue_create_notification = lambda users, doc: frappe.state.notified.append(
		(users, doc)
	)

	party = types.ModuleType("erpnext.accounts.party")
	party.get_party_account_currency = lambda party_type, party_name, company: "USD"
	dimension = types.ModuleType("erpnext.accounts.doctype.accounting_dimension.accounting_dimension")
	dimension.get_accounting_dimensions = lambda: ["department"]

	email_style = types.ModuleType("erpnext_enhancements.email_style")
	email_style.render = lambda template, context=None, **kw: {"template": template, "context": context, **kw}

	model_document = types.ModuleType("frappe.model.document")
	model_document.Document = object

	stripe_api = types.ModuleType("erpnext_enhancements.stripe_payments.core.api")
	stripe_api.get_portal_customers = lambda user=None: list(
		frappe.state.get("customers_of", {}).get(user, [])
	)

	frappe.utils = utils
	modules = {
		"frappe": frappe,
		"frappe.utils": utils,
		"frappe.rate_limiter": rate_limiter,
		"frappe.website": website,
		"frappe.website.utils": website_utils,
		"frappe.desk": types.ModuleType("frappe.desk"),
		"frappe.desk.doctype": types.ModuleType("frappe.desk.doctype"),
		"frappe.desk.doctype.notification_log": types.ModuleType("frappe.desk.doctype.notification_log"),
		"frappe.desk.doctype.notification_log.notification_log": notification_log,
		"erpnext": types.ModuleType("erpnext"),
		"erpnext.accounts": types.ModuleType("erpnext.accounts"),
		"erpnext.accounts.party": party,
		"erpnext.accounts.doctype": types.ModuleType("erpnext.accounts.doctype"),
		"erpnext.accounts.doctype.accounting_dimension": types.ModuleType(
			"erpnext.accounts.doctype.accounting_dimension"
		),
		"erpnext.accounts.doctype.accounting_dimension.accounting_dimension": dimension,
		"erpnext_enhancements.email_style": email_style,
		"erpnext_enhancements.stripe_payments": types.ModuleType("erpnext_enhancements.stripe_payments"),
		"erpnext_enhancements.stripe_payments.core": types.ModuleType(
			"erpnext_enhancements.stripe_payments.core"
		),
		"erpnext_enhancements.stripe_payments.core.api": stripe_api,
		"frappe.model": types.ModuleType("frappe.model"),
		"frappe.model.document": model_document,
	}
	sys.modules.update(modules)
	reset()
	return frappe


def setUpModule():
	global frappe_stub, supplier, stock_endpoints, invite, portal_login, route_guard, access
	frappe_stub = _install_stub()
	route_guard = importlib.import_module("erpnext_enhancements.portals.route_guard")
	supplier = importlib.import_module("erpnext_enhancements.portals.supplier")
	stock_endpoints = importlib.import_module("erpnext_enhancements.portals.stock_endpoints")
	invite = importlib.import_module("erpnext_enhancements.portals.invite")
	portal_login = importlib.import_module("erpnext_enhancements.portal_login")
	access = importlib.import_module("erpnext_enhancements.portals.access")


def tearDownModule():
	for name in MODULES:
		sys.modules.pop(name, None)
	for name, module in _SAVED.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module


def _read(rel):
	return (APP / rel).read_text(encoding="utf-8")


def _functions(rel):
	tree = ast.parse(_read(rel))
	return {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}


def _whitelist_kwargs(fn):
	for decorator in fn.decorator_list:
		if isinstance(decorator, ast.Call) and ast.unparse(decorator.func) == "frappe.whitelist":
			return {kw.arg: ast.literal_eval(kw.value) for kw in decorator.keywords}
	return None


def _hooks_literal(name):
	tree = ast.parse(_read("hooks.py"))
	for node in tree.body:
		if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
			return ast.literal_eval(node.value)
	raise AssertionError(f"hooks.py has no {name}")


# ---------------------------------------------------------------------------------------------
# A small world: one supplier contact, two requests, one other supplier.
# ---------------------------------------------------------------------------------------------

USER = "pat@pumps.example"
RFQ = "Request for Quotation"


def _row(name, item_code, qty, uom="Nos", **extra):
	return Dict(
		name=name,
		item_code=item_code,
		item_name=f"Item {item_code}",
		description=f"<p>About <b>{item_code}</b></p>",
		qty=qty,
		uom=uom,
		stock_uom=uom,
		conversion_factor=1,
		warehouse="Stores - SF",
		material_request="MR-1",
		material_request_item="mri-1",
		cost_center="Main - SF",
		schedule_date=datetime.date(2026, 12, 20),
		project_name="PRJ-1",
		department="Ops",
		**extra,
	)


def build_world(test):
	frappe_stub.reset()
	frappe_stub.session = types.SimpleNamespace(user=USER)
	frappe_stub.state.users = {
		USER: {"user_type": "Website User", "enabled": 1},
		"other@valves.example": {"user_type": "Website User", "enabled": 1},
		"buyer@sapphirefountains.com": {"user_type": "System User", "enabled": 1},
	}
	tables = frappe_stub.state.tables
	staff = "buyer@sapphirefountains.com"
	tables["Contact"] = [
		Dict(name="CONT-1", user=USER, email_id=USER, owner=staff, creation=1),
		Dict(
			name="CONT-2",
			user="other@valves.example",
			email_id="other@valves.example",
			owner=staff,
			creation=2,
		),
	]
	tables["Contact Email"] = [
		Dict(parent="CONT-1", parenttype="Contact", email_id=USER),
		Dict(parent="CONT-2", parenttype="Contact", email_id="other@valves.example"),
	]
	tables["Dynamic Link"] = [
		Dict(parent="CONT-1", parenttype="Contact", link_doctype="Supplier", link_name="SUP-1"),
		Dict(parent="CONT-1", parenttype="Contact", link_doctype="Customer", link_name="CUST-9"),
		Dict(parent="CONT-2", parenttype="Contact", link_doctype="Supplier", link_name="SUP-2"),
	]
	tables["Request for Quotation Supplier"] = [
		Dict(
			parent="RFQ-1", parenttype=RFQ, parentfield="suppliers", supplier="SUP-1", supplier_name="Pump Co"
		),
		Dict(
			parent="RFQ-1",
			parenttype=RFQ,
			parentfield="suppliers",
			supplier="SUP-2",
			supplier_name="Valve Co",
		),
		Dict(
			parent="RFQ-2", parenttype=RFQ, parentfield="suppliers", supplier="SUP-1", supplier_name="Pump Co"
		),
		Dict(
			parent="RFQ-3", parenttype=RFQ, parentfield="suppliers", supplier="SUP-1", supplier_name="Pump Co"
		),
		Dict(
			parent="RFQ-4",
			parenttype=RFQ,
			parentfield="suppliers",
			supplier="SUP-2",
			supplier_name="Valve Co",
		),
	]
	tables[RFQ] = [
		Dict(name="RFQ-1", docstatus=1, transaction_date=datetime.date(2026, 11, 28), schedule_date=None),
		Dict(name="RFQ-2", docstatus=1, transaction_date=datetime.date(2026, 11, 20), schedule_date=None),
		Dict(name="RFQ-3", docstatus=0, transaction_date=datetime.date(2026, 11, 30), schedule_date=None),
		Dict(name="RFQ-4", docstatus=1, transaction_date=datetime.date(2026, 11, 29), schedule_date=None),
	]
	tables["Supplier Quotation Item"] = []
	tables["Supplier Quotation"] = []
	tables["Portal Access Grant"] = [
		Dict(contact="CONT-1", user=USER, party_type="Supplier", party="SUP-1", source="Supplier Invite"),
		Dict(
			contact="CONT-2",
			user="other@valves.example",
			party_type="Supplier",
			party="SUP-2",
			source="Supplier Invite",
		),
	]
	for name, docstatus, suppliers in (
		("RFQ-1", 1, ["SUP-1", "SUP-2"]),
		("RFQ-2", 1, ["SUP-1"]),
		("RFQ-3", 0, ["SUP-1"]),
		("RFQ-4", 1, ["SUP-2"]),
	):
		frappe_stub.state.docs[(RFQ, name)] = RFQDoc(
			doctype=RFQ,
			name=name,
			owner="buyer@sapphirefountains.com",
			docstatus=docstatus,
			company="Sapphire Fountains",
			transaction_date=datetime.date(2026, 11, 28),
			schedule_date=None,
			message_for_supplier="<p>Please quote your best price.</p>",
			terms="",
			custom_project="PRJ-1",
			suppliers=[
				Dict(
					name=f"{name}-s{i}",
					supplier=s,
					supplier_name={"SUP-1": "Pump Co", "SUP-2": "Valve Co"}[s],
					email_id={"SUP-1": USER, "SUP-2": "other@valves.example"}[s],
					contact={"SUP-1": "CONT-1", "SUP-2": "CONT-2"}[s],
					send_email=0,
				)
				for i, s in enumerate(suppliers)
			],
			items=[_row(f"{name}-i1", "PUMP-1", 2), _row(f"{name}-i2", "VALVE-1", 4.5, uom="Ft")],
		)
	frappe_stub.state.part_nos = {("PUMP-1", "SUP-1"): "P-100"}
	tables["Request for Quotation Item"] = [
		Dict(parent=doc.name, parenttype=RFQ, schedule_date=row.schedule_date)
		for (doctype, _n), doc in frappe_stub.state.docs.items()
		if doctype == RFQ
		for row in doc["items"]
	]


def answer_lines(rfq="RFQ-1", **overrides):
	lines = [
		{"row": f"{rfq}-i1", "rate": "125.50", "lead_time_days": "14", "note": "In stock"},
		{"row": f"{rfq}-i2", "rate": "9", "lead_time_days": "", "note": ""},
	]
	for idx, values in overrides.items():
		lines[int(idx[1:])].update(values)
	return lines


# ---------------------------------------------------------------------------------------------
# Whose requests
# ---------------------------------------------------------------------------------------------


class TestScope(unittest.TestCase):
	def setUp(self):
		build_world(self)

	def test_suppliers_come_from_the_contact_links(self):
		self.assertEqual(supplier.portal_suppliers(USER), ["SUP-1"])
		self.assertEqual(supplier.portal_suppliers("other@valves.example"), ["SUP-2"])

	def test_access_is_an_explicit_grant(self):
		# C1 review round 2: a Contact counts only with a Portal Access Grant for this account and
		# the account bound to it. A binding without a grant, or a grant without the binding, is
		# nothing.
		frappe_stub.state.tables["Portal Access Grant"] = []
		self.assertEqual(supplier.portal_suppliers(USER), [])
		frappe_stub.state.tables["Portal Access Grant"] = [
			Dict(contact="CONT-1", user=USER, party_type="Supplier", party="SUP-1")
		]
		frappe_stub.state.tables["Contact"][0]["user"] = None
		self.assertEqual(supplier.portal_suppliers(USER), [])
		self.assertNotIn("Contact Email", {c[0] for c in frappe_stub.state.calls})

	def test_a_contact_a_portal_account_made_grants_nothing(self):
		# portals.parties (the C1 review): only Contacts staff or the system made tie an account to
		# a party. A portal account's own Contact naming another supplier is ignored.
		frappe_stub.state.tables["Contact"].append(
			Dict(name="CONT-EVIL", user=USER, email_id=USER, owner=USER, creation=3)
		)
		frappe_stub.state.tables["Portal Access Grant"].append(
			Dict(contact="CONT-EVIL", user=USER, party_type="Supplier", party="SUP-2")
		)
		frappe_stub.state.tables["Dynamic Link"].append(
			Dict(parent="CONT-EVIL", parenttype="Contact", link_doctype="Supplier", link_name="SUP-2")
		)
		self.assertEqual(supplier.portal_suppliers(USER), ["SUP-1"])
		self.assertIsNone(supplier.request_detail("RFQ-4", "SUP-2", USER))
		self.assertIn(
			'parties_for_user(user or frappe.session.user, "Supplier")', _read("portals/supplier.py")
		)

	def test_a_customer_grant_never_opens_a_supplier(self):
		# S1 review B: a grant for a Customer (an invite, a rental, a signed agreement) on a Contact
		# that also links a Supplier gives nothing on /supplier. Only a grant naming the Supplier does.
		frappe_stub.state.tables["Portal Access Grant"] = [
			Dict(contact="CONT-1", user=USER, party_type="Customer", party="CUST-9", source="Rental Invite")
		]
		self.assertEqual(supplier.portal_suppliers(USER), [])
		self.assertIsNone(supplier.request_detail("RFQ-1", "SUP-1", USER))
		self.assertEqual(supplier.supplier_portal_accounts("SUP-1"), set())
		# A grant for one Supplier never opens another the Contact also links.
		frappe_stub.state.tables["Dynamic Link"].append(
			Dict(parent="CONT-1", parenttype="Contact", link_doctype="Supplier", link_name="SUP-2")
		)
		frappe_stub.state.tables["Portal Access Grant"] = [
			Dict(contact="CONT-1", user=USER, party_type="Supplier", party="SUP-1")
		]
		self.assertEqual(supplier.portal_suppliers(USER), ["SUP-1"])

	def test_nobody_else(self):
		for user in ("Guest", "Administrator", "", None, "stranger@example.com"):
			frappe_stub.session = types.SimpleNamespace(user=user or "Guest")
			with self.subTest(user=user):
				self.assertEqual(supplier.portal_suppliers(user), [])

	def test_never_the_portal_user_rows(self):
		source = _read("portals/supplier.py")
		self.assertNotIn('"Portal User"', source)
		self.assertNotIn(".portal_users", re.sub(r'"""[\s\S]*?"""', "", source))
		supplier.list_requests(USER)
		self.assertNotIn("Portal User", {c[0] for c in frappe_stub.state.calls})
		self.assertNotIn("Supplier", {c[0] for c in frappe_stub.state.calls})

	def test_the_list_is_the_users_submitted_requests(self):
		rows, more = supplier.list_requests(USER)
		self.assertFalse(more)
		# RFQ-3 is a draft; RFQ-4 went only to another supplier.
		self.assertEqual([(r.rfq, r.supplier) for r in rows], [("RFQ-1", "SUP-1"), ("RFQ-2", "SUP-1")])
		self.assertEqual({r.supplier_name for r in rows}, {"Pump Co"})
		rfq_call = next(kw for d, kw in frappe_stub.state.calls if d == RFQ)
		self.assertEqual(rfq_call["filters"]["docstatus"], 1)
		self.assertNotIn("*", rfq_call["fields"])
		pair_call = next(kw for d, kw in frappe_stub.state.calls if d == "Request for Quotation Supplier")
		self.assertEqual(pair_call["filters"]["supplier"], ["in", ["SUP-1"]])

	def test_answered_shows_drafts_and_submitted_but_not_canceled(self):
		frappe_stub.state.tables["Supplier Quotation Item"] = [
			Dict(parent="SQ-A", parenttype="Supplier Quotation", request_for_quotation="RFQ-1", docstatus=0),
			Dict(parent="SQ-B", parenttype="Supplier Quotation", request_for_quotation="RFQ-2", docstatus=2),
			Dict(parent="SQ-C", parenttype="Supplier Quotation", request_for_quotation="RFQ-2", docstatus=1),
		]
		frappe_stub.state.tables["Supplier Quotation"] = [
			Dict(name="SQ-A", supplier="SUP-1", docstatus=0, transaction_date=datetime.date(2026, 11, 29)),
			Dict(name="SQ-B", supplier="SUP-1", docstatus=2, transaction_date=None),
			# Another supplier's answer to the same request is not ours.
			Dict(name="SQ-C", supplier="SUP-2", docstatus=1, transaction_date=None),
		]
		rows, _more = supplier.list_requests(USER)
		self.assertEqual({r.rfq: r.answered for r in rows}, {"RFQ-1": True, "RFQ-2": False})
		self.assertEqual(rows[0].answered_on, datetime.date(2026, 11, 29))

	def test_the_list_is_capped(self):
		names = [f"RFQ-X{i:03d}" for i in range(supplier.LIST_LIMIT + 5)]
		frappe_stub.state.tables["Request for Quotation Supplier"] = [
			Dict(parent=n, parenttype=RFQ, parentfield="suppliers", supplier="SUP-1", supplier_name="Pump Co")
			for n in names
		]
		frappe_stub.state.tables[RFQ] = [
			Dict(name=n, docstatus=1, transaction_date=datetime.date(2026, 1, 1) + datetime.timedelta(days=i))
			for i, n in enumerate(names)
		]
		rows, more = supplier.list_requests(USER)
		self.assertTrue(more)
		self.assertEqual(len(rows), supplier.LIST_LIMIT)
		self.assertEqual(rows[0].rfq, names[-1])  # newest first

	def test_no_supplier_no_queries_beyond_the_contact(self):
		self.assertEqual(supplier.list_requests("stranger@example.com"), ([], False))
		self.assertNotIn(RFQ, {c[0] for c in frappe_stub.state.calls})


class TestRequestDetail(unittest.TestCase):
	def setUp(self):
		build_world(self)

	def test_one_of_theirs(self):
		detail = supplier.request_detail("RFQ-1", "SUP-1", USER)
		self.assertEqual(detail.rfq, "RFQ-1")
		self.assertEqual(detail.supplier_name, "Pump Co")
		self.assertEqual(detail.message, "Please quote your best price.")
		self.assertEqual([line.row for line in detail.lines], ["RFQ-1-i1", "RFQ-1-i2"])
		first, second = detail.lines
		self.assertEqual(first.description, "About PUMP-1")
		self.assertEqual(first.supplier_part_no, "P-100")
		self.assertEqual((first.qty_display, second.qty_display), ("2", "4.5"))
		self.assertFalse(detail.answered)
		self.assertEqual(detail.currency, "USD")

	def test_it_says_nothing_about_other_suppliers_or_internal_fields(self):
		detail = supplier.request_detail("RFQ-1", "SUP-1", USER)
		self.assertEqual(
			set(detail),
			{
				"rfq",
				"supplier",
				"supplier_name",
				"sent",
				"needed_by",
				"message",
				"terms",
				"currency",
				"lines",
				"answered",
				"answered_on",
				"closes_on",
				"closed",
			},
		)
		self.assertNotIn("Valve Co", json.dumps(detail, default=str))
		self.assertEqual(
			set(detail.lines[0]),
			{
				"row",
				"item_code",
				"item_name",
				"description",
				"qty",
				"qty_display",
				"uom",
				"needed_by",
				"supplier_part_no",
			},
		)

	def test_not_yours_reads_like_not_there(self):
		cases = {
			"another supplier's request": ("RFQ-4", "SUP-2"),
			"a supplier that is not the user's on a shared request": ("RFQ-1", "SUP-2"),
			"a draft": ("RFQ-3", "SUP-1"),
			"a missing request": ("RFQ-404", "SUP-1"),
			"not a string": (["RFQ-1"], "SUP-1"),
			"no name": ("", "SUP-1"),
		}
		for label, (rfq, sup) in cases.items():
			with self.subTest(label):
				self.assertIsNone(supplier.request_detail(rfq, sup, USER))
				self.assertIsNone(supplier.quotable_request(rfq, sup, USER))

	def test_a_canceled_request_is_gone(self):
		frappe_stub.state.docs[(RFQ, "RFQ-2")].docstatus = 2
		self.assertIsNone(supplier.request_detail("RFQ-2", "SUP-1", USER))

	def test_the_supplier_row_must_still_be_on_the_document(self):
		frappe_stub.state.docs[(RFQ, "RFQ-2")].suppliers = []
		self.assertIsNone(supplier.request_detail("RFQ-2", "SUP-1", USER))

	def test_the_supplier_may_be_left_out_only_when_it_is_obvious(self):
		self.assertEqual(supplier.request_detail("RFQ-2", None, USER).supplier, "SUP-1")
		frappe_stub.state.tables["Dynamic Link"].append(
			Dict(parent="CONT-1", parenttype="Contact", link_doctype="Supplier", link_name="SUP-2")
		)
		# A link alone is not theirs (grants are per party): still obvious.
		self.assertEqual(supplier.request_detail("RFQ-1", None, USER).supplier, "SUP-1")
		frappe_stub.state.tables["Portal Access Grant"].append(
			Dict(contact="CONT-1", user=USER, party_type="Supplier", party="SUP-2")
		)
		self.assertIsNone(supplier.request_detail("RFQ-1", None, USER))  # two of theirs: ask
		self.assertEqual(supplier.request_detail("RFQ-1", "SUP-2", USER).supplier, "SUP-2")

	def test_text_editor_html_becomes_plain_text(self):
		doc = frappe_stub.state.docs[(RFQ, "RFQ-1")]
		doc["items"][0]["description"] = "<p>Pump &amp; motor,&nbsp;<b>stainless</b></p><p>2&quot;</p>"
		doc.terms = "<ol><li>Net 30</li></ol>"
		detail = supplier.request_detail("RFQ-1", "SUP-1", USER)
		self.assertEqual(detail.lines[0].description, 'Pump & motor, stainless 2"')
		self.assertEqual(detail.terms, "Net 30")

	def test_a_templated_message_is_left_out(self):
		doc = frappe_stub.state.docs[(RFQ, "RFQ-1")]
		doc.message_for_supplier = "Dear {{ supplier_name }}, please quote."
		self.assertEqual(supplier.request_detail("RFQ-1", "SUP-1", USER).message, "")
		doc.message_for_supplier = "{% if x %}x{% endif %}"
		self.assertEqual(supplier.request_detail("RFQ-1", "SUP-1", USER).message, "")
		doc.message_for_supplier = "Plain"
		doc.use_html = 1
		self.assertEqual(supplier.request_detail("RFQ-1", "SUP-1", USER).message, "")


# ---------------------------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------------------------


DEFAULT = object()


class TestParseAnswer(unittest.TestCase):
	def setUp(self):
		build_world(self)
		self.doc = frappe_stub.state.docs[(RFQ, "RFQ-1")]

	def _parse(self, lines=DEFAULT, **kw):
		return supplier.parse_answer(self.doc, answer_lines() if lines is DEFAULT else lines, **kw)

	def _error(self, lines=DEFAULT, **kw):
		with self.assertRaises(supplier.AnswerError) as caught:
			self._parse(lines, **kw)
		return str(caught.exception)

	def test_a_good_answer(self):
		answer = self._parse(quotation_number=" Q-77 ", valid_till="2026-12-31")
		self.assertEqual([line.rate for line in answer.lines], [125.5, 9.0])
		self.assertEqual([line.lead_time_days for line in answer.lines], [14, None])
		self.assertEqual([line.note for line in answer.lines], ["In stock", ""])
		self.assertEqual(answer.quotation_number, "Q-77")
		self.assertEqual(answer.valid_till, datetime.date(2026, 12, 31))
		self.assertEqual(self._parse(json.dumps(answer_lines())).lines[0].rate, 125.5)

	def test_lines_come_back_in_the_requests_order(self):
		answer = self._parse(list(reversed(answer_lines())))
		self.assertEqual([line.rfq_row.name for line in answer.lines], ["RFQ-1-i1", "RFQ-1-i2"])

	def test_a_rate_on_every_line(self):
		self.assertEqual(self._error(answer_lines(l1={"rate": ""})), "Line 2: enter your price.")
		self.assertEqual(self._error(answer_lines(l0={"rate": None})), "Line 1: enter your price.")
		self.assertEqual(self._error(answer_lines()[:1]), "Line 2: enter your price.")

	def test_rates(self):
		good = {
			"1,250.50": 1250.5,
			"12,345,678.9": 12345678.9,
			"$1,250": 1250.0,
			"$12": 12.0,
			" 0.01 ": 0.01,
			7: 7.0,
		}
		for raw, rate in good.items():
			with self.subTest(raw=raw):
				self.assertEqual(self._parse(answer_lines(l0={"rate": raw})).lines[0].rate, rate)
		for raw in ("0", "-5", "abc", "nan", "inf", "-inf", "1e400", "2000000000", True, [], {}):
			with self.subTest(raw=raw):
				self.assertTrue(self._error(answer_lines(l0={"rate": raw})).startswith("Line 1:"))

	def test_a_comma_is_only_ever_a_thousands_separator(self):
		# Review finding 5: "1,50" is 1.50 in much of the world and was read as 150 here.
		for raw in ("1,50", "1.234,56", "12,34", "1,2345", ",5"):
			with self.subTest(raw=raw):
				self.assertEqual(
					self._error(answer_lines(l0={"rate": raw})),
					"Line 1: use a period for cents, like 1250.50.",
				)

	def test_lead_times(self):
		self.assertEqual(self._parse(answer_lines(l0={"lead_time_days": "0"})).lines[0].lead_time_days, 0)
		self.assertEqual(self._parse(answer_lines(l0={"lead_time_days": 21})).lines[0].lead_time_days, 21)
		for raw in ("14.5", "-1", "731", "two weeks", "nan", True):
			with self.subTest(raw=raw):
				self.assertIn("lead time", self._error(answer_lines(l0={"lead_time_days": raw})))

	def test_notes(self):
		self.assertEqual(
			self._parse(answer_lines(l0={"note": " Ships Friday & Monday "})).lines[0].note,
			"Ships Friday & Monday",
		)
		# Review finding 2: frappe's tag stripping and its save-time sanitizer both need a closing
		# ">", so an unclosed tag passed both and printed unescaped in ERPNext's item table.
		for raw in ("<b>Ships</b>", "<img src=x onerror=alert(1)", "2 > 1", "under < 10"):
			with self.subTest(raw=raw):
				self.assertEqual(
					self._error(answer_lines(l0={"note": raw})), "Line 1: the note can't contain < or >."
				)
		self.assertIn("too long", self._error(answer_lines(l0={"note": "x" * (supplier.MAX_NOTE + 1)})))
		self.assertIn("must be text", self._error(answer_lines(l0={"note": ["x"]})))

	def test_the_request_must_match(self):
		mismatch = "The answer does not match this request. Reload the page and try again."
		self.assertEqual(self._error([*answer_lines(), {"row": "RFQ-9-i1", "rate": "1"}]), mismatch)
		self.assertEqual(self._error([*answer_lines(), answer_lines()[0]]), mismatch)
		self.assertEqual(self._error([{"rate": "1"}, *answer_lines()]), mismatch)
		unreadable = "The answer could not be read. Reload the page and try again."
		for raw in ("not json", "{}", '{"row": "x"}', "[1, 2]", 5, None):
			with self.subTest(raw=raw):
				self.assertEqual(self._error(raw), unreadable)

	def test_the_reference_and_the_date(self):
		self.assertIn("too long", self._error(quotation_number="Q" * (supplier.MAX_REFERENCE + 1)))
		self.assertIn("can't contain < or >", self._error(quotation_number="Q-1<svg onload=x"))
		self.assertIsNone(self._parse(valid_till="").valid_till)
		self.assertEqual(self._parse(valid_till="2026-12-01").valid_till, TODAY)
		self.assertIn("already passed", self._error(valid_till="2026-11-30"))
		self.assertIn("within a year", self._error(valid_till="2028-01-01"))
		for raw in ("next week", "12/31/2026", 20261231):
			with self.subTest(raw=raw):
				self.assertIn("as a date", self._error(valid_till=raw))

	def test_nothing_else_from_the_body_is_read(self):
		hostile = answer_lines(
			l0={
				"qty": 1000,
				"item_code": "GOLD-1",
				"uom": "Ton",
				"price_list_rate": 1,
				"discount_percentage": 99,
				"warehouse": "Elsewhere",
			}
		)
		line = self._parse(hostile).lines[0]
		self.assertEqual(set(line), {"rfq_row", "rate", "lead_time_days", "note"})


class TestBuildQuotation(unittest.TestCase):
	def setUp(self):
		build_world(self)
		self.doc = frappe_stub.state.docs[(RFQ, "RFQ-1")]
		self.answer = supplier.parse_answer(self.doc, answer_lines(), "Q-77", "2026-12-31")

	def test_item_quantity_and_unit_come_from_the_request(self):
		quotation = supplier.build_quotation(self.doc, "SUP-1", self.answer)
		first, second = quotation["items"]
		self.assertEqual((first.item_code, first.qty, first.uom), ("PUMP-1", 2, "Nos"))
		self.assertEqual((second.item_code, second.qty, second.uom), ("VALVE-1", 4.5, "Ft"))
		self.assertEqual(first.request_for_quotation, "RFQ-1")
		self.assertEqual(first.request_for_quotation_item, "RFQ-1-i1")
		self.assertEqual(
			(first.rate, first.lead_time_days, first[supplier.NOTE_FIELD]), (125.5, 14, "In stock")
		)
		self.assertEqual(second[supplier.NOTE_FIELD], None)
		self.assertEqual(first.supplier_part_no, "P-100")
		self.assertEqual(first.project, "PRJ-1")
		self.assertEqual(first.department, "Ops")  # accounting dimensions travel with the row

	def test_the_header_is_named_field_by_field(self):
		quotation = supplier.build_quotation(self.doc, "SUP-1", self.answer)
		self.assertEqual(
			set(quotation) - {"doctype", "items"},
			{
				"supplier",
				"company",
				"transaction_date",
				"currency",
				"ignore_pricing_rule",
				"has_unit_price_items",
				"quotation_number",
				"valid_till",
				"project",
			},
		)
		self.assertEqual(quotation.ignore_pricing_rule, 1)
		self.assertEqual(
			(quotation.supplier, quotation.company, quotation.currency),
			("SUP-1", "Sapphire Fountains", "USD"),
		)
		self.assertTrue(quotation.flags.ignore_permissions)
		self.assertEqual(frappe_stub.state.ran, ["set_missing_values"])

	def test_no_borrowed_price_survives_the_fill_in(self):
		quotation = supplier.build_quotation(self.doc, "SUP-1", self.answer)
		self.assertEqual(supplier.borrowed_prices(quotation), [])
		for item in quotation["items"]:
			for field in supplier.BORROWED_PRICE_FIELDS:
				self.assertEqual(item[field], 0, field)

	def test_even_a_fill_in_that_overwrites_is_cleared_before_the_save(self):
		def overwrite(quotation):
			for item in quotation["items"]:
				item["price_list_rate"] = 88.0
				item["discount_amount"] = 5.0
				item["margin_type"] = "Amount"

		frappe_stub.state.fill = overwrite
		quotation = supplier.build_quotation(self.doc, "SUP-1", self.answer)
		self.assertEqual(supplier.borrowed_prices(quotation), [])
		self.assertEqual({item.margin_type for item in quotation["items"]}, {""})

	def test_the_copied_fields_are_the_ones_erpnext_copies(self):
		# create_rfq_items at erpnext v16.61.0 copies these from the RFQ row; we add qty and stock_uom
		# (from the row, never the body).
		self.assertTrue(
			{
				"item_code",
				"item_name",
				"description",
				"conversion_factor",
				"warehouse",
				"material_request",
				"material_request_item",
				"uom",
				"cost_center",
			}
			<= set(supplier.FROM_RFQ_ROW)
		)
		self.assertFalse({"rate", "price_list_rate", "discount_percentage"} & set(supplier.FROM_RFQ_ROW))


class TestAnswerEndpoint(unittest.TestCase):
	def setUp(self):
		build_world(self)

	def _answer(self, rfq="RFQ-1", sup="SUP-1", lines=None, **kw):
		return supplier.answer_request(
			rfq, sup, json.dumps(answer_lines(rfq) if lines is None else lines), **kw
		)

	def test_a_supplier_answers(self):
		self.assertEqual(self._answer(quotation_number="Q-1"), {"ok": True, "rfq": "RFQ-1"})
		(quotation,) = frappe_stub.state.inserted
		self.assertEqual(quotation.supplier, "SUP-1")
		self.assertEqual(quotation.quotation_number, "Q-1")
		self.assertEqual(
			[c[0] for c in frappe_stub.state.comments], ["Supplier Quotation", "Request for Quotation"]
		)
		self.assertIn(USER, frappe_stub.state.comments[0][2])
		((users, note),) = frappe_stub.state.notified
		self.assertEqual(users, ["buyer@sapphirefountains.com"])
		self.assertEqual((note["document_type"], note["document_name"]), ("Supplier Quotation", "SQ-0001"))

	def test_the_request_row_is_locked_and_the_check_is_a_locking_read(self):
		# Review finding 3: under REPEATABLE READ a plain read after the lock still sees the
		# transaction's old snapshot, so the check itself must be a locking read.
		self._answer()
		(lock, values), (check, check_values) = frappe_stub.state.sql
		self.assertIn("`tabRequest for Quotation`", lock)
		self.assertIn("FOR UPDATE", lock)
		self.assertEqual(values, ("RFQ-1",))
		self.assertIn("`tabSupplier Quotation`", check)
		self.assertIn("FOR UPDATE", check)
		self.assertIn("docstatus < 2", check)
		self.assertEqual(check_values, ("SUP-1", "RFQ-1"))
		self.assertNotIn("{", check)  # bound parameters, never formatted in

	def test_portal_accounts_only(self):
		for user in ("buyer@sapphirefountains.com", "Administrator", "Guest"):
			frappe_stub.session = types.SimpleNamespace(user=user)
			with self.subTest(user=user), self.assertRaises(PermissionError):
				self._answer()
		self.assertEqual(frappe_stub.state.inserted, [])

	def test_not_yours_and_not_there_get_one_answer(self):
		for rfq, sup in (("RFQ-4", "SUP-2"), ("RFQ-1", "SUP-2"), ("RFQ-3", "SUP-1"), ("RFQ-404", "SUP-1")):
			with self.subTest(rfq=rfq, sup=sup), self.assertRaises(NotFound) as caught:
				self._answer(rfq, sup)
			self.assertEqual(str(caught.exception), supplier.NOT_FOUND)
		self.assertEqual(frappe_stub.state.inserted, [])
		self.assertEqual(frappe_stub.state.sql, [])

	def test_one_answer_per_supplier_per_request(self):
		frappe_stub.state.tables["Supplier Quotation Item"] = [
			Dict(parent="SQ-A", parenttype="Supplier Quotation", request_for_quotation="RFQ-1", docstatus=0)
		]
		frappe_stub.state.tables["Supplier Quotation"] = [
			Dict(name="SQ-A", supplier="SUP-1", docstatus=0, transaction_date=TODAY)
		]
		with self.assertRaises(Thrown) as caught:
			self._answer()
		self.assertIn("already answered", str(caught.exception))
		self.assertEqual(frappe_stub.state.inserted, [])
		# Another supplier on the same request still may.
		frappe_stub.session = types.SimpleNamespace(user="other@valves.example")
		self.assertEqual(self._answer("RFQ-1", "SUP-2")["ok"], True)

	def test_a_bad_answer_says_why_and_saves_nothing(self):
		with self.assertRaises(Thrown) as caught:
			self._answer(lines=answer_lines(l1={"rate": "0"}))
		self.assertEqual(str(caught.exception), "Line 2: the price must be more than zero.")
		self.assertEqual(frappe_stub.state.inserted, [])

	def test_a_price_that_comes_back_is_refused_not_kept(self):
		def refill(quotation):
			quotation["items"][1]["price_list_rate"] = 66.0

		frappe_stub.state.on_insert = refill
		with self.assertRaises(Thrown) as caught:
			self._answer()
		self.assertIn("could not be saved", str(caught.exception))
		self.assertEqual(
			frappe_stub.state.logged, ["Supplier portal: answer refused, a price field was filled"]
		)
		# Review finding 4: the throw rolls the request back, so the log must not be in it.
		self.assertEqual(frappe_stub.state.logged_kw, [{"defer_insert": True}])
		self.assertEqual(frappe_stub.state.comments, [])
		self.assertEqual(frappe_stub.state.notified, [])

	def test_a_failed_notification_does_not_undo_the_answer(self):
		notification_log = sys.modules["frappe.desk.doctype.notification_log.notification_log"]
		original = notification_log.enqueue_create_notification

		def broken(users, doc):
			raise RuntimeError("redis down")

		notification_log.enqueue_create_notification = broken
		try:
			self.assertTrue(self._answer()["ok"])
		finally:
			notification_log.enqueue_create_notification = original
		self.assertEqual(frappe_stub.state.logged, ["Supplier portal: answer notification not sent"])

	def test_the_endpoint_is_a_rate_limited_post_and_not_for_guests(self):
		fns = _functions("portals/supplier.py")
		self.assertEqual(_whitelist_kwargs(fns["answer_request"]), {"methods": ["POST"]})
		self.assertIn("rate_limit", ast.unparse(fns["answer_request"].decorator_list[1]))
		whitelisted = [name for name, fn in fns.items() if _whitelist_kwargs(fn) is not None]
		self.assertEqual(whitelisted, ["answer_request"])


# ---------------------------------------------------------------------------------------------
# The "new request" email
# ---------------------------------------------------------------------------------------------


class TestNewRequestEmail(unittest.TestCase):
	def setUp(self):
		build_world(self)
		self.doc = frappe_stub.state.docs[(RFQ, "RFQ-1")]

	def _recipients(self):
		return {tuple(m["recipients"]) for m in frappe_stub.state.sent}

	def test_each_supplier_gets_its_own_email(self):
		supplier.notify_new_request(self.doc)
		self.assertEqual(self._recipients(), {(USER,), ("other@valves.example",)})
		mail = next(m for m in frappe_stub.state.sent if m["recipients"] == [USER])
		self.assertEqual(mail["reference_doctype"], RFQ)
		self.assertEqual(mail["reference_name"], "RFQ-1")
		context = mail["message"]["context"]
		self.assertEqual(context["supplier_name"], "Pump Co")
		self.assertEqual(context["line_count"], 2)
		self.assertEqual(context["answer_url"], "https://erp.example.com/supplier?rfq=RFQ-1&supplier=SUP-1")
		self.assertNotIn("Valve Co", json.dumps(mail, default=str))

	def test_closed_invitations_send_nothing(self):
		frappe_stub.state.singles[("Portal Access Settings", "invitations_open")] = 0
		supplier.notify_new_request(self.doc)
		del frappe_stub.state.singles[("Portal Access Settings", "invitations_open")]
		supplier.notify_new_request(self.doc)
		self.assertEqual(frappe_stub.state.sent, [])

	def test_every_account_granted_the_supplier_and_no_one_else(self):
		frappe_stub.state.tables["Contact"].append(
			Dict(
				name="CONT-3",
				user="sales@pumps.example",
				email_id="sales@pumps.example",
				owner="buyer@sapphirefountains.com",
			)
		)
		frappe_stub.state.tables["Portal Access Grant"].append(
			Dict(contact="CONT-3", user="sales@pumps.example", party_type="Supplier", party="SUP-1")
		)
		frappe_stub.state.tables["Dynamic Link"].append(
			Dict(parent="CONT-3", parenttype="Contact", link_doctype="Supplier", link_name="SUP-1")
		)
		frappe_stub.state.users["sales@pumps.example"] = {"user_type": "Website User", "enabled": 1}
		row = self.doc.suppliers[0]
		self.assertEqual(supplier.new_request_recipients(row), ["pat@pumps.example", "sales@pumps.example"])
		# Without the grant, the same account on a supplier Contact is never emailed.
		frappe_stub.state.tables["Portal Access Grant"].pop()
		self.assertEqual(supplier.new_request_recipients(row), [USER])
		self.assertNotIn("Contact Email", {c[0] for c in frappe_stub.state.calls})

	def test_the_rows_contact_is_not_consulted(self):
		# S1 review B: no raw read of grants by Contact. Every account granted the supplier can open
		# the request anyway, so the row's Contact field (which the server never held to the
		# supplier) decides nothing.
		row = self.doc.suppliers[0]
		row.contact = "CONT-2"  # another supplier's contact
		self.assertEqual(supplier.new_request_recipients(row), [USER])
		self.assertNotIn(
			"Portal Access Grant", ast.unparse(_functions("portals/supplier.py")["new_request_recipients"])
		)

	def test_never_through_a_contact_a_portal_account_made(self):
		frappe_stub.state.tables["Contact"].append(
			Dict(
				name="CONT-EVIL",
				user="other@valves.example",
				email_id="other@valves.example",
				owner="other@valves.example",
			)
		)
		frappe_stub.state.tables["Dynamic Link"].append(
			Dict(parent="CONT-EVIL", parenttype="Contact", link_doctype="Supplier", link_name="SUP-1")
		)
		frappe_stub.state.tables["Portal Access Grant"].append(
			Dict(contact="CONT-EVIL", user="other@valves.example", party_type="Supplier", party="SUP-1")
		)
		self.assertEqual(supplier.supplier_portal_accounts("SUP-1"), {USER})

	def test_never_staff_or_a_disabled_account(self):
		row = self.doc.suppliers[0]
		row.contact = None
		frappe_stub.state.users[USER] = {"user_type": "System User", "enabled": 1}
		self.assertEqual(supplier.new_request_recipients(row), [])
		frappe_stub.state.users[USER] = {"user_type": "Website User", "enabled": 0}
		self.assertEqual(supplier.new_request_recipients(row), [])

	def test_it_never_stops_a_submit(self):
		frappe_stub.state.sendmail_raises = True
		supplier.notify_new_request(self.doc)
		self.assertEqual(frappe_stub.state.logged, ["Supplier portal: new request email not sent"])

	def test_the_email_carries_no_key_and_no_price(self):
		template = _read("templates/emails/portals/new_request.html")
		code = re.sub(r"\{#.*?#\}", "", template, flags=re.S)
		for banned in ("login_via_key", "key=", "rate", "price_list", "attach"):
			with self.subTest(banned=banned):
				self.assertNotIn(banned, code)
		self.assertIn("answer_url", code)
		self.assertEqual(supplier.TEMPLATE, "erpnext_enhancements/templates/emails/portals/new_request.html")

	def test_it_runs_on_submit(self):
		doc_events = _hooks_literal("doc_events")
		self.assertEqual(
			doc_events[RFQ],
			{
				"validate": "erpnext_enhancements.portals.stock_endpoints.refuse_erpnext_supplier_emails",
				"on_submit": "erpnext_enhancements.portals.supplier.notify_new_request",
			},
		)


# ---------------------------------------------------------------------------------------------
# ERPNext's own portal endpoints
# ---------------------------------------------------------------------------------------------


class TestStockEndpoints(unittest.TestCase):
	def setUp(self):
		build_world(self)
		self.calls = []
		frappe_stub.state.attrs = {
			stock_endpoints.PURCHASE_INVOICE_FROM_PORTAL: lambda name: self.calls.append(("pi", name))
			or "PI",
			stock_endpoints.SUPPLIER_QUOTATION_FROM_PORTAL: lambda doc: self.calls.append(("sq", doc))
			or "SQ",
		}
		stock_endpoints._SEALED.clear()
		stock_endpoints._seal_failure_logged = False

	def test_portal_accounts_are_refused(self):
		with self.assertRaises(PermissionError):
			stock_endpoints.make_purchase_invoice_from_portal("PO-1")
		with self.assertRaises(PermissionError):
			stock_endpoints.create_supplier_quotation('{"name": "RFQ-1"}')
		self.assertEqual(self.calls, [])

	def test_staff_get_erpnexts_function_unchanged(self):
		frappe_stub.session = types.SimpleNamespace(user="buyer@sapphirefountains.com")
		self.assertEqual(stock_endpoints.make_purchase_invoice_from_portal("PO-1"), "PI")
		self.assertEqual(stock_endpoints.create_supplier_quotation("{}"), "SQ")
		self.assertEqual(self.calls, [("pi", "PO-1"), ("sq", "{}")])

	def test_the_originals_are_sealed_while_overridden(self):
		originals = list(frappe_stub.state.attrs.values())
		frappe_stub.whitelisted.update(originals)
		frappe_stub.state.overrides = {name: "ours." + name for name in stock_endpoints.ORIGINALS}
		stock_endpoints.seal_originals()
		self.assertEqual(frappe_stub.whitelisted & set(originals), set())
		frappe_stub.state.overrides = {}
		stock_endpoints.seal_originals()
		self.assertEqual(frappe_stub.whitelisted & set(originals), set(originals))

	def test_sealing_never_raises(self):
		frappe_stub.state.attrs = {}
		stock_endpoints.seal_originals()
		stock_endpoints.seal_originals()
		self.assertEqual(len(frappe_stub.state.logged), 1)

	def test_the_wrappers_mirror_erpnexts_signatures_and_methods(self):
		# erpnext v16.61.0: make_purchase_invoice_from_portal(purchase_order_name) and
		# create_supplier_quotation(doc), both @frappe.whitelist(methods=["POST"]).
		fns = _functions("portals/stock_endpoints.py")
		for name, args in (
			("make_purchase_invoice_from_portal", ["purchase_order_name"]),
			("create_supplier_quotation", ["doc"]),
		):
			with self.subTest(name=name):
				self.assertEqual([a.arg for a in fns[name].args.args], args)
				self.assertEqual(_whitelist_kwargs(fns[name]), {"methods": ["POST"]})

	def test_hooks_wire_the_overrides_and_the_seal(self):
		overrides = _hooks_literal("override_whitelisted_methods")
		for original in stock_endpoints.ORIGINALS:
			with self.subTest(original=original):
				self.assertEqual(
					overrides[original],
					"erpnext_enhancements.portals.stock_endpoints." + original.rsplit(".", 1)[1],
				)
		self.assertIn(
			"erpnext_enhancements.portals.stock_endpoints.seal_originals", _hooks_literal("before_request")
		)


class TestErpnextsOwnRfqEmailIsOff(unittest.TestCase):
	"""S1 review A: ERPNext's RFQ email makes a password account and a Supplier.portal_users row, a
	door around the Portal Access Grant. A ticked "Send Email" fails the save, and "Send Supplier
	Emails" is refused for everyone."""

	def setUp(self):
		build_world(self)
		self.doc = frappe_stub.state.docs[(RFQ, "RFQ-1")]
		for idx, row in enumerate(self.doc.suppliers, start=1):
			row.idx = idx

	def test_a_ticked_send_email_fails_the_save(self):
		stock_endpoints.refuse_erpnext_supplier_emails(self.doc)  # none ticked: fine
		self.doc.suppliers[1].send_email = 1
		with self.assertRaises(Thrown) as caught:
			stock_endpoints.refuse_erpnext_supplier_emails(self.doc)
		self.assertIn("Supplier row 2", str(caught.exception))
		self.assertIn("Invite to supplier portal", str(caught.exception))

	def test_send_supplier_emails_is_refused_for_everyone(self):
		called = []
		frappe_stub.state.attrs = {stock_endpoints.SEND_SUPPLIER_EMAILS: lambda name: called.append(name)}
		for user in (USER, "buyer@sapphirefountains.com", "Administrator"):
			frappe_stub.session = types.SimpleNamespace(user=user)
			with self.subTest(user=user), self.assertRaises(Thrown):
				stock_endpoints.send_supplier_emails("RFQ-1")
		self.assertEqual(called, [])

	def test_wired_and_sealed(self):
		self.assertIn(stock_endpoints.SEND_SUPPLIER_EMAILS, stock_endpoints.ORIGINALS)
		overrides = _hooks_literal("override_whitelisted_methods")
		self.assertEqual(
			overrides[stock_endpoints.SEND_SUPPLIER_EMAILS],
			"erpnext_enhancements.portals.stock_endpoints.send_supplier_emails",
		)
		fn = _functions("portals/stock_endpoints.py")["send_supplier_emails"]
		# erpnext v16.61.0: send_supplier_emails(rfq_name), @frappe.whitelist(methods=["POST"]).
		self.assertEqual([a.arg for a in fn.args.args], ["rfq_name"])
		self.assertEqual(_whitelist_kwargs(fn), {"methods": ["POST"]})


class TestErpnextsWebsitePermissionRefusesPortalAccounts(unittest.TestCase):
	"""S1 review A: ERPNext's print view and PDF for a portal user go through has_website_permission,
	which frappe ANDs over every hook for the doctype."""

	def setUp(self):
		build_world(self)

	def test_true_only_for_staff(self):
		# S1 follow-up review: a guest answers False too, so a doctype added to the hook by mistake fails
		# closed rather than opening its print view to a guest.
		for user in (USER, "Guest", "stranger@example.com"):
			with self.subTest(user=user):
				self.assertFalse(stock_endpoints.deny_portal_accounts(doc=None, ptype="read", user=user))
		for user in ("buyer@sapphirefountains.com", "Administrator"):
			with self.subTest(user=user):
				self.assertTrue(
					stock_endpoints.deny_portal_accounts(doc=None, ptype="read", user=user, verbose=False)
				)
		frappe_stub.session = types.SimpleNamespace(user=USER)
		self.assertFalse(stock_endpoints.deny_portal_accounts())
		self.assertIn("is_staff(user or frappe.session.user)", _read("portals/stock_endpoints.py"))

	def test_it_fails_closed(self):
		parties_module = sys.modules["erpnext_enhancements.portals.parties"]
		real = parties_module.is_staff

		def broken(user=None):
			raise RuntimeError("cache down")

		parties_module.is_staff = broken
		try:
			self.assertFalse(stock_endpoints.deny_portal_accounts(user="buyer@sapphirefountains.com"))
		finally:
			parties_module.is_staff = real

	def test_the_hook_holds_exactly_the_seven_documents(self):
		self.assertEqual(
			_hooks_literal("has_website_permission"),
			{
				"Sales Order": "erpnext_enhancements.portals.parties.no_stock_website_read",
				"Sales Invoice": "erpnext_enhancements.portals.parties.no_stock_website_read",
				"Quotation": "erpnext_enhancements.portals.parties.no_stock_website_read",
				"Delivery Note": "erpnext_enhancements.portals.parties.no_stock_website_read",
				"Supplier Quotation": "erpnext_enhancements.portals.stock_endpoints.deny_portal_accounts",
				"Purchase Order": "erpnext_enhancements.portals.stock_endpoints.deny_portal_accounts",
				"Purchase Invoice": "erpnext_enhancements.portals.stock_endpoints.deny_portal_accounts",
			},
		)

	def test_hooked_on_exactly_the_three_doctypes_erpnext_already_guards(self):
		# Each of the three carries ERPNext's own website_list_for_contact hook at v16.61.0, so an AND
		# with ours can only take access away. A doctype without one must never get ours: frappe
		# treats "no hook" as False and "our hook only" as True for staff.
		hooks = _hooks_literal("has_website_permission")
		path = "erpnext_enhancements.portals.stock_endpoints.deny_portal_accounts"
		for doctype in stock_endpoints.WEBSITE_PERMISSION_DOCTYPES:
			with self.subTest(doctype=doctype):
				self.assertEqual(hooks[doctype], path)
		self.assertEqual(
			set(stock_endpoints.WEBSITE_PERMISSION_DOCTYPES),
			{"Supplier Quotation", "Purchase Order", "Purchase Invoice"},
		)


class TestAnswersClose(unittest.TestCase):
	"""S1 review nit 1: a request takes answers until its latest needed-by date plus ANSWER_GRACE_DAYS."""

	def setUp(self):
		build_world(self)
		# RFQ-2's lines were needed by 2026-11-01: closed since 2026-11-15 (today is 2026-12-01).
		for row in frappe_stub.state.docs[(RFQ, "RFQ-2")]["items"]:
			row["schedule_date"] = datetime.date(2026, 11, 1)
		for row in frappe_stub.state.tables["Request for Quotation Item"]:
			if row["parent"] == "RFQ-2":
				row["schedule_date"] = datetime.date(2026, 11, 1)

	def test_the_rule(self):
		self.assertEqual(supplier.ANSWER_GRACE_DAYS, 14)
		dates = [datetime.date(2026, 12, 10), datetime.date(2026, 12, 20)]
		self.assertEqual(supplier.answers_close_on(dates), datetime.date(2027, 1, 3))
		self.assertEqual(
			supplier.answers_close_on([], datetime.date(2026, 12, 1)), datetime.date(2026, 12, 15)
		)
		self.assertIsNone(supplier.answers_close_on([None]))
		self.assertTrue(supplier.answers_open(None))
		self.assertTrue(supplier.answers_open(TODAY))
		self.assertFalse(supplier.answers_open(TODAY - datetime.timedelta(days=1)))

	def test_the_list_and_the_request_say_so(self):
		rows, _more = supplier.list_requests(USER)
		self.assertEqual({r.rfq: r.closed for r in rows}, {"RFQ-1": False, "RFQ-2": True})
		self.assertEqual(next(r for r in rows if r.rfq == "RFQ-2").closes_on, datetime.date(2026, 11, 15))
		detail = supplier.request_detail("RFQ-2", "SUP-1", USER)
		self.assertTrue(detail.closed)
		self.assertEqual(detail.closes_on, datetime.date(2026, 11, 15))
		self.assertFalse(supplier.request_detail("RFQ-1", "SUP-1", USER).closed)

	def test_the_endpoint_refuses_after_it(self):
		frappe_stub.session = types.SimpleNamespace(user=USER)
		with self.assertRaises(Thrown) as caught:
			supplier.answer_request("RFQ-2", "SUP-1", json.dumps(answer_lines("RFQ-2")))
		self.assertIn("closed for answers on 2026-11-15", str(caught.exception))
		self.assertEqual(frappe_stub.state.inserted, [])
		self.assertEqual(frappe_stub.state.sql, [])  # refused before the lock


def frappe_like_validate_email_address(email_str, throw=False):
	"""frappe 16.61.0's validate_email_address, as far as it matters here: every address it finds,
	joined with ", ". So "Bob <bob@x.com>" gives "bob@x.com" and "a@x.com, b@x.com" gives itself."""
	from email.utils import getaddresses

	email_str = (email_str or "").strip().replace("\n", ",").replace("\r", ",")
	out = []
	for _name, addr in getaddresses([email_str]):
		if addr and re.fullmatch(r"[a-z0-9!#$%&'*+/=?^_`{|}~.-]+@[a-z0-9-]+(\.[a-z0-9-]+)+", addr, re.I):
			out.append(addr)
	return ", ".join(out)


class TestOneBareAddress(unittest.TestCase):
	"""S1 follow-up review: Contact.custom_email is a plain Data field, and frappe's own check passes a
	list or a "Name <address>" form, which would name a portal account after two addresses and email
	both."""

	def setUp(self):
		build_world(self)
		self.real = access.validate_email_address
		access.validate_email_address = frappe_like_validate_email_address

	def tearDown(self):
		access.validate_email_address = self.real

	def test_the_validator_really_passes_a_list(self):
		# The trap itself, so this suite cannot pass with a stub that refuses lists for us.
		self.assertEqual(frappe_like_validate_email_address("a@x.com, b@x.com"), "a@x.com, b@x.com")
		self.assertEqual(frappe_like_validate_email_address("Bob <bob@x.com>"), "bob@x.com")

	def test_single_address(self):
		self.assertEqual(access.single_address(" Jane@Acme.com "), "jane@acme.com")
		for raw in (
			"a@x.com, b@x.com",
			"a@x.com,b@x.com",
			"a@x.com; b@x.com",
			"Bob <bob@x.com>",
			'"Bob" bob@x.com',
			"a b@x.com",
			"not-an-address",
			"",
			None,
		):
			with self.subTest(raw=raw):
				self.assertEqual(access.single_address(raw), "")

	def test_the_contacts_address(self):
		self.assertEqual(access.contact_email(Dict(email_id="", custom_email="AP@Acme.com")), "ap@acme.com")
		self.assertEqual(
			access.contact_email(Dict(email_id="", custom_email="jane@acme.com, ap@acme.com")), ""
		)
		# A messy email_id is not passed over for custom_email: the Contact's own address is the one in use.
		self.assertEqual(
			access.contact_email(Dict(email_id="Jane <jane@acme.com>", custom_email="ap@acme.com")), ""
		)

	def test_no_account_and_no_invite_for_a_list(self):
		contact = Dict(
			name="CONT-1",
			email_id="",
			custom_email="jane@acme.com, ap@acme.com",
			user=None,
			owner="buyer@sapphirefountains.com",
			links=[Dict(link_doctype="Supplier", link_name="SUP-1")],
		)
		contact.__dict__["flags"] = types.SimpleNamespace()
		frappe_stub.state.docs[("Contact", "CONT-1")] = contact
		frappe_stub.state.made = []
		self.assertIsNone(
			access.grant_portal_access("CONT-1", "Supplier Invite", parties=[("Supplier", "SUP-1")])
		)
		self.assertEqual(frappe_stub.state.made, [])
		frappe_stub.session = types.SimpleNamespace(user="buyer@sapphirefountains.com")
		frappe_stub.state.roles = ["Purchase Manager"]
		self.assertIn("no valid email address", invite.check_invite("CONT-1")[0])


class TestRouteGuardStillClosesTheStockSupplierPages(unittest.TestCase):
	def test_closed(self):
		# ERPNext v16.61.0 endpoints behind /rfq, /rfq/X, /supplier-quotations, /purchase-orders,
		# /purchase-invoices and their detail pages.
		for endpoint in (
			"rfq",
			"rfq/RFQ-1",
			"Request for Quotation",
			"Supplier Quotation",
			"Purchase Order",
			"Purchase Invoice",
			"order",
			"printview",
		):
			with self.subTest(endpoint=endpoint):
				self.assertTrue(route_guard.guarded_endpoint(endpoint))

	def test_our_page_is_not(self):
		self.assertFalse(route_guard.guarded_endpoint("supplier"))
		self.assertEqual(route_guard.fold("supplier"), "supplier")


# ---------------------------------------------------------------------------------------------
# Invites for suppliers' contacts
# ---------------------------------------------------------------------------------------------


class Contact(Dict):
	def add_comment(self, kind, text):
		frappe_stub.state.comments.append(("Contact", kind, text))


class TestSupplierInvite(unittest.TestCase):
	def setUp(self):
		build_world(self)
		frappe_stub.session = types.SimpleNamespace(user="buyer@sapphirefountains.com")
		frappe_stub.state.roles = ["Purchase Manager"]
		frappe_stub.state.names = {("Supplier", "SUP-1"): "Pump Co", ("Customer", "CUST-1"): "Fountain Co"}
		frappe_stub.state.users.pop(USER)
		self.contact = Contact(
			name="CONT-1",
			first_name="Pat",
			last_name="Lee",
			email_id=USER,
			user=None,
			links=[Dict(link_doctype="Supplier", link_name="SUP-1")],
		)
		frappe_stub.state.docs[("Contact", "CONT-1")] = self.contact
		frappe_stub.state.tables["Contact Email"] = [
			Dict(parent="CONT-1", parenttype="Contact", email_id=USER)
		]
		self.granted = []
		self._real_grant = access.grant_portal_access

		def grant(contact, source, parties=None, email=None):
			self.granted.append((contact, source, parties, email))
			return USER

		access.grant_portal_access = grant

	def tearDown(self):
		access.grant_portal_access = self._real_grant

	def test_a_purchase_manager_invites_a_suppliers_contact(self):
		self.assertEqual(
			invite.invite_preview("CONT-1"),
			{
				"ok": True,
				"problem": "",
				"email": USER,
				"customers": [],
				"suppliers": ["Pump Co"],
				"has_account": False,
			},
		)
		result = invite.invite_contact("CONT-1")
		self.assertEqual(result["suppliers"], ["Pump Co"])
		self.assertEqual(self.granted, [("CONT-1", "Supplier Invite", [("Supplier", "SUP-1")], USER)])
		(mail,) = frappe_stub.state.sent
		self.assertEqual(mail["message"]["context"]["account_url"], "https://erp.example.com/supplier")
		self.assertEqual(mail["message"]["eyebrow"], "Supplier portal")
		self.assertEqual(mail["message"]["context"]["suppliers"], ["Pump Co"])

	def test_who_may_invite_whom(self):
		self.assertEqual(
			invite.SUPPLIER_INVITE_ROLES, {"System Manager", "Purchase Manager", "Accounts Manager"}
		)
		frappe_stub.state.roles = ["Sales Manager"]
		self.assertIn("Only a Purchase Manager", invite.check_invite("CONT-1")[0])
		for roles in (["System Manager"], ["Accounts Manager"], ["Purchase Manager"]):
			frappe_stub.state.roles = roles
			with self.subTest(roles=roles):
				self.assertEqual(invite.check_invite("CONT-1")[0], "")
		frappe_stub.state.roles = ["Purchase User"]
		with self.assertRaises(PermissionError):
			invite.check_invite("CONT-1")

	def test_a_contact_of_both_needs_both_kinds_of_role(self):
		self.contact.links.append(Dict(link_doctype="Customer", link_name="CUST-1"))
		frappe_stub.state.roles = ["Purchase Manager"]
		self.assertIn("Only a Sales Manager", invite.check_invite("CONT-1")[0])
		frappe_stub.state.roles = ["Sales Manager"]
		self.assertIn("Only a Purchase Manager", invite.check_invite("CONT-1")[0])
		frappe_stub.state.roles = ["Accounts Manager"]
		self.assertEqual(invite.check_invite("CONT-1")[0], "")
		invite.invite_contact("CONT-1")
		self.assertEqual(
			self.granted,
			[
				("CONT-1", "Invite", [("Customer", "CUST-1")], USER),
				("CONT-1", "Supplier Invite", [("Supplier", "SUP-1")], USER),
			],
		)
		(mail,) = frappe_stub.state.sent
		self.assertEqual(mail["message"]["context"]["account_url"], "https://erp.example.com/my-account")
		self.assertEqual(mail["message"]["eyebrow"], "Portal")

	def test_the_same_refusals(self):
		frappe_stub.state.singles[("Portal Access Settings", "invitations_open")] = 0
		self.assertIn("not open yet", invite.check_invite("CONT-1")[0])
		frappe_stub.state.singles[("Portal Access Settings", "invitations_open")] = 1
		frappe_stub.state.users[USER] = {"user_type": "System User", "enabled": 1}
		self.assertIn("staff account", invite.check_invite("CONT-1")[0])
		frappe_stub.state.users[USER] = {"user_type": "Website User", "enabled": 0}
		self.assertIn("disabled", invite.check_invite("CONT-1")[0])
		frappe_stub.state.users.pop(USER)
		frappe_stub.state.tables["Contact Email"].append(
			Dict(parent="CONT-7", parenttype="Contact", email_id=USER)
		)
		self.assertIn("more than one contact", invite.check_invite("CONT-1")[0])
		with self.assertRaises(Thrown):
			invite.invite_contact("CONT-1")
		self.assertEqual(frappe_stub.state.sent, [])

	def test_erpnexts_own_door_and_portal_made_contacts(self):
		# ERPNext's RFQ email adds Supplier portal_users rows past validation; while one exists, no
		# invite goes out (portals.invite.second_door_open, from the C1 review).
		frappe_stub.state.tables["Portal User"] = [Dict(parent="SUP-1", parenttype="Supplier", user=USER)]
		self.assertIn("Portal Users table has rows", invite.check_invite("CONT-1")[0])
		frappe_stub.state.tables["Portal User"] = []
		self.contact.owner = "someone@pumps.example"
		frappe_stub.state.users["someone@pumps.example"] = {"user_type": "Website User", "enabled": 1}
		self.assertIn("wasn't made by staff", invite.check_invite("CONT-1")[0])

	def test_the_button_offers_the_supplier_invite(self):
		js = _read("public/js/portals/contact_portal_invite.js")
		self.assertIn('l.link_doctype === "Supplier"', js)
		self.assertIn('__("Invite to supplier portal")', js)
		self.assertIn('__("Invite to portal")', js)
		self.assertNotIn("innerHTML", js)

	def test_the_invitation_says_what_a_supplier_gets_and_carries_no_key(self):
		template = _read("templates/emails/portals/invite.html")
		self.assertIn("{% if suppliers %}", template)
		self.assertIn("requests for quotation", template)
		self.assertNotIn("key=", re.sub(r"\{#.*?#\}", "", template, flags=re.S))


class SavedContact(Dict):
	def save(self, **kwargs):
		frappe_stub.state.setdefault("saved_contacts", []).append(dict(self))


class TestTheGrantForASupplierContact(unittest.TestCase):
	"""C1's one account maker, portals.access.grant_portal_access, on a supplier-only Contact."""

	def setUp(self):
		build_world(self)
		frappe_stub.state.users.pop(USER)
		frappe_stub.state.tables["Portal Access Grant"] = []
		frappe_stub.state.made = []
		self.contact = SavedContact(
			name="CONT-1",
			first_name="Pat",
			last_name="Lee",
			email_id=USER,
			user=None,
			owner="buyer@sapphirefountains.com",
			links=[Dict(link_doctype="Supplier", link_name="SUP-1")],
		)
		self.contact.__dict__["flags"] = types.SimpleNamespace()
		frappe_stub.state.docs[("Contact", "CONT-1")] = self.contact

	def test_a_new_supplier_account(self):
		self.assertEqual(
			access.grant_portal_access(
				"CONT-1", "Supplier Invite", parties=[("Supplier", "SUP-1")], email=USER
			),
			USER,
		)
		user, grant = frappe_stub.state.made
		self.assertEqual(user["user_type"], "Website User")
		self.assertEqual(user["roles"], [{"role": "Supplier"}])
		self.assertEqual(user["send_welcome_email"], 0)
		self.assertTrue(user.flags.no_welcome_mail)
		self.assertEqual(
			(grant["doctype"], grant["contact"], grant["user"]), ("Portal Access Grant", "CONT-1", USER)
		)
		self.assertEqual(grant["source"], "Supplier Invite")
		self.assertEqual((grant["party_type"], grant["party"]), ("Supplier", "SUP-1"))
		self.assertEqual(self.contact.user, USER)
		self.assertTrue(self.contact.flags.portal_access_grant)

	def test_never_a_supplier_the_contact_does_not_link(self):
		self.assertIsNone(
			access.grant_portal_access("CONT-1", "Supplier Invite", parties=[("Supplier", "SUP-2")])
		)
		self.assertEqual(frappe_stub.state.made, [])

	def test_the_source_is_known_to_the_code_and_the_doctype(self):
		self.assertIn("Supplier Invite", access.SOURCES)
		doc = json.loads(_read("portals/doctype/portal_access_grant/portal_access_grant.json"))
		source = next(f for f in doc["fields"] if f["fieldname"] == "source")
		self.assertEqual(source["options"].split("\n"), list(access.SOURCES))
		# A DocType JSON whose modified is not newer than the site's row is skipped by the importer.
		self.assertGreater(doc["modified"], "2026-12-01 16:00:00.000000")

	def test_the_invite_uses_it_with_a_literal_source(self):
		fn = ast.unparse(_functions("portals/invite.py")["invite_contact"])
		self.assertIn(
			"grant_portal_access(details.contact, 'Invite', parties=[('Customer', c) for c in details.customers], email=details.email)",
			fn,
		)
		self.assertIn(
			"grant_portal_access(details.contact, 'Supplier Invite', parties=[('Supplier', s) for s in details.suppliers], email=details.email)",
			fn,
		)
		self.assertNotIn("ensure_portal_user", fn)


# ---------------------------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------------------------


class TestPageController(unittest.TestCase):
	def setUp(self):
		build_world(self)
		spec = importlib.util.spec_from_file_location("ee_test_supplier_page", APP / "www" / "supplier.py")
		self.page = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(self.page)

	def _get(self, user, **args):
		frappe_stub.session = types.SimpleNamespace(user=user)
		frappe_stub.form_dict.clear()
		frappe_stub.form_dict.update(args)
		return self.page.get_context(types.SimpleNamespace())

	def test_a_guest_signs_in_and_comes_back_to_the_request(self):
		with self.assertRaises(Redirect):
			self._get("Guest", rfq="RFQ-1", supplier="SUP 1&x")
		self.assertEqual(
			frappe_stub.local.flags.redirect_location,
			"/login?redirect-to=%2Fsupplier%3Frfq%3DRFQ-1%26supplier%3DSUP%2B1%2526x",
		)
		with self.assertRaises(Redirect):
			self._get("Guest")
		self.assertEqual(frappe_stub.local.flags.redirect_location, "/login?redirect-to=%2Fsupplier")

	def test_staff_go_to_the_desk(self):
		with self.assertRaises(Redirect):
			self._get("buyer@sapphirefountains.com")
		self.assertEqual(frappe_stub.local.flags.redirect_location, "/desk")

	def test_the_list(self):
		context = self._get(USER)
		self.assertEqual([r.rfq for r in context.requests], ["RFQ-1", "RFQ-2"])
		self.assertIsNone(context.detail)
		self.assertEqual(context.csrf_token, "csrf-123")
		self.assertEqual(self.page.no_cache, 1)
		self.assertFalse(context.portal_also_customer)

	def test_a_request_and_a_stranger(self):
		self.assertEqual(self._get(USER, rfq="RFQ-1", supplier="SUP-1").detail.rfq, "RFQ-1")
		context = self._get(USER, rfq="RFQ-4", supplier="SUP-2")
		self.assertTrue(context.not_found)
		self.assertIsNone(context.detail)

	def test_the_controller_name_has_no_hyphen(self):
		self.assertTrue((APP / "www" / "supplier.py").exists())
		self.assertEqual(supplier.PAGE, "/supplier")
		self.assertIn(
			'{"title": "Quote Requests", "route": "/supplier", "role": "Supplier"}', _read("hooks.py")
		)


class TestTemplate(unittest.TestCase):
	HOSTILE = '"><img src=x onerror=alert(1)><script>alert(2)</script>'

	def _render(self, **context):
		try:
			import jinja2
		except ImportError:
			self.skipTest("jinja2 is not installed")
		templates = {
			"templates/web.html": "{% block title %}{% endblock %}{% block head_include %}{% endblock %}"
			"{% block navbar %}{% endblock %}{% block page_content %}{% endblock %}{% block script %}{% endblock %}",
			"erpnext_enhancements/templates/includes/sf_portal_light.html": "",
			"erpnext_enhancements/templates/includes/sf_portal_nav.html": "",
			"supplier": _read("www/supplier.html"),
		}
		env = jinja2.Environment(loader=jinja2.DictLoader(templates), autoescape=False)
		env.globals["_"] = lambda text, *a, **k: text
		env.globals["bundled_asset"] = lambda name: "/assets/" + name
		env.globals["frappe"] = types.SimpleNamespace(format=lambda value, df=None: str(value))
		base = {
			"suppliers": ["SUP-1"],
			"limits": Dict(note=500, reference=140, lead_days=730),
			"csrf_token": "tok</script>",
			"detail": None,
			"not_found": False,
			"requests": [],
			"requests_more": False,
		}
		base.update(context)
		return env.get_template("supplier").render(**base)

	def _detail(self, value, answered=False, closed=False):
		line = Dict(
			row=value,
			item_code=value,
			item_name=value,
			description=value,
			qty=1,
			qty_display=value,
			uom=value,
			needed_by=value,
			supplier_part_no=value,
		)
		return Dict(
			rfq=value,
			supplier=value,
			supplier_name=value,
			sent=value,
			needed_by=value,
			message=value,
			terms=value,
			currency=value,
			lines=[line, Dict(line)],
			answered=answered,
			answered_on=value if answered else None,
			closes_on=value,
			closed=closed,
		)

	def test_hostile_values_are_escaped_everywhere(self):
		for html in (
			self._render(detail=self._detail(self.HOSTILE)),
			self._render(detail=self._detail(self.HOSTILE, answered=True)),
			self._render(
				requests=[
					Dict(
						rfq=self.HOSTILE,
						supplier=self.HOSTILE,
						supplier_name=self.HOSTILE,
						sent=None,
						needed_by=None,
						answered=False,
					)
				]
			),
		):
			with self.subTest():
				self.assertNotIn("<img", html)
				self.assertNotIn("<script>alert", html)
				self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)

	def test_the_csrf_token_is_json_encoded(self):
		html = self._render(detail=self._detail("RFQ-1"))
		self.assertIn('const csrf = "tok\\u003c/script\\u003e";', html)

	def test_a_closed_request_shows_a_note_and_no_form(self):
		html = self._render(detail=self._detail("RFQ-1", closed=True))
		self.assertNotIn('id="sf-rfq-answer"', html)
		self.assertIn("This request closed for answers on", html)
		row = Dict(
			rfq="R", supplier="S", supplier_name="S", sent=None, needed_by=None, answered=False, closed=True
		)
		self.assertIn(">Closed<", self._render(requests=[row]))

	def test_the_form_shows_only_on_an_open_request(self):
		self.assertIn('id="sf-rfq-answer"', self._render(detail=self._detail("RFQ-1")))
		for html in (
			self._render(detail=self._detail("RFQ-1", answered=True)),
			self._render(not_found=True),
			self._render(),
			self._render(suppliers=[]),
		):
			with self.subTest():
				self.assertNotIn('id="sf-rfq-answer"', html)
		self.assertIn("not linked to a supplier", self._render(suppliers=[]))
		self.assertIn("was not found", self._render(not_found=True))

	def test_every_price_box_is_required_and_labelled(self):
		html = self._render(detail=self._detail("RFQ-1"))
		inputs = re.findall(r"<input [^>]*>", html)
		self.assertEqual(len([i for i in inputs if 'name="rate"' in i]), 2)
		for tag in inputs:
			ident = re.search(r'id="([^"]+)"', tag).group(1)
			with self.subTest(input=ident):
				self.assertIn(f'for="{ident}"', html)
			if 'name="rate"' in tag:
				self.assertIn("required", tag)

	def test_the_script_posts_to_the_endpoint_and_reads_only_its_own_markup(self):
		raw = _read("www/supplier.html")
		script = raw.split("{% block script %}", 1)[1]
		markup = raw.split("{% block script %}", 1)[0]
		self.assertIn('"/api/method/erpnext_enhancements.portals.supplier.answer_request"', script)
		self.assertIn('"X-Frappe-CSRF-Token": csrf', script)
		self.assertIn('method: "POST"', script)
		self.assertNotIn("innerHTML", script)
		self.assertNotIn("eval(", script)
		for ident in re.findall(r'getElementById\("([^"]+)"', script):
			if ident.endswith("-"):
				continue
			with self.subTest(ident=ident):
				self.assertIn(f'id="{ident}"', markup)
		for cls in re.findall(r'querySelector(?:All)?\("\.([\w-]+)"', script):
			with self.subTest(cls=cls):
				self.assertIn(cls, markup)
		for field in ('"rfq"', '"supplier"', '"lines"', '"quotation_number"', '"valid_till"'):
			self.assertIn(f"body.set({field}", script)
		# The same names the endpoint takes.
		fn = _functions("portals/supplier.py")["answer_request"]
		self.assertEqual(
			[a.arg for a in fn.args.args], ["rfq", "supplier", "lines", "quotation_number", "valid_till"]
		)

	def test_the_portal_look_and_no_desk_links(self):
		raw = _read("www/supplier.html")
		head = raw.split("{% block head_include %}", 1)[1].split("{% endblock %}", 1)[0]
		light = '{% include "erpnext_enhancements/templates/includes/sf_portal_light.html" %}'
		tokens = "{{ bundled_asset('sf_tokens.bundle.css') }}"
		portal = "{{ bundled_asset('sf_portal.bundle.css') }}"
		self.assertIn("{{ super() }}", head)
		self.assertLess(head.index(light), head.index(tokens))
		self.assertLess(head.index(tokens), head.index(portal))
		self.assertIn(
			'{% block navbar %}{% include "erpnext_enhancements/templates/includes/sf_portal_nav.html" %}{% endblock %}',
			raw,
		)
		self.assertRegex(raw, r'<div class="[^"]*\bsf-portal\b[^"]*" id="sf-portal-main" tabindex="-1">')
		self.assertNotRegex(raw, r'style="')
		for href in re.findall(r'href="([^"]*)"', raw):
			with self.subTest(href=href):
				self.assertFalse(href.startswith(("/app", "/desk", "/printview", "/rfq")), href)


class TestNavBar(unittest.TestCase):
	def _links(self, path, **context):
		try:
			import jinja2
		except ImportError:
			self.skipTest("jinja2 is not installed")
		env = jinja2.Environment()
		env.globals["_"] = lambda text, *a, **k: text
		env.globals["ee_rent_form_enabled"] = lambda: True
		frappe = types.SimpleNamespace(session=types.SimpleNamespace(user=USER))
		html = env.from_string(_read("templates/includes/sf_portal_nav.html")).render(
			frappe=frappe, path=path, **context
		)
		self.html = html
		return {
			text.strip(): (href, "aria-current" in attrs)
			for href, attrs, text in re.findall(r'<a href="([^"]*)"([^>]*)>([^<]*)</a>', html)
		}

	def test_the_supplier_bar(self):
		links = self._links("supplier")
		self.assertEqual(links, {"Quote Requests": ("/supplier", True), "Sign out": ("/logout", False)})
		self.assertIn('aria-label="Supplier menu"', self.html)

	def test_a_supplier_who_is_also_a_customer(self):
		links = self._links("supplier", portal_also_customer=True)
		self.assertEqual(list(links), ["My Account", "Quote Requests", "Sign out"])

	def test_my_account_links_quote_requests_for_a_supplier_too(self):
		links = self._links("my-account", portal_also_supplier=True)
		self.assertEqual(links["Quote Requests"], ("/supplier", False))
		self.assertEqual(links["My Account"], ("/my-account", True))
		self.assertNotIn("Quote Requests", self._links("pay"))


# ---------------------------------------------------------------------------------------------
# Fixtures, docs and CI
# ---------------------------------------------------------------------------------------------


class TestFixtures(unittest.TestCase):
	def setUp(self):
		self.setters = {r["name"]: r for r in json.loads(_read("fixtures/property_setter.json"))}
		self.fields = {r["name"]: r for r in json.loads(_read("fixtures/custom_field.json"))}

	def test_erpnext_emails_and_attaches_nothing_unless_someone_chooses(self):
		for name, doc_type, field in (
			(
				"Request for Quotation Supplier-send_email-default",
				"Request for Quotation Supplier",
				"send_email",
			),
			(
				"Request for Quotation-send_attached_files-default",
				"Request for Quotation",
				"send_attached_files",
			),
		):
			with self.subTest(name=name):
				row = self.setters[name]
				self.assertEqual(
					(
						row["doc_type"],
						row["field_name"],
						row["property"],
						row["value"],
						row["doctype_or_field"],
					),
					(doc_type, field, "default", "0", "DocField"),
				)
				self.assertEqual(row["is_system_generated"], 0)

	def test_the_note_field(self):
		row = self.fields["Supplier Quotation Item-custom_supplier_note"]
		self.assertEqual(
			(row["dt"], row["fieldname"], row["fieldtype"]),
			("Supplier Quotation Item", supplier.NOTE_FIELD, "Small Text"),
		)
		self.assertEqual(row["is_system_generated"], 0)
		order = json.loads(self.setters["Supplier Quotation Item-main-field_order"]["value"])
		self.assertEqual(order[order.index("lead_time_days") + 1], supplier.NOTE_FIELD)


class TestDocsAndCi(unittest.TestCase):
	def test_the_module_readme_and_the_www_readme_name_the_files(self):
		readme = _read("portals/README.md")
		for name in ("supplier.py", "stock_endpoints.py", "www/supplier.html", "new_request.html"):
			with self.subTest(name=name):
				self.assertIn(name, readme)
		self.assertIn("supplier.html", _read("www/README.md"))

	def test_this_suite_has_its_own_ci_step(self):
		ci = (REPO / ".github" / "workflows" / "ci-suites.yml").read_text(encoding="utf-8")
		self.assertIn("python -m unittest erpnext_enhancements.tests.test_supplier_portal -v", ci)

	def test_the_public_repo_names_no_real_supplier(self):
		# The repository is public: fixtures here are invented, and the code names none.
		for rel in (
			"portals/supplier.py",
			"portals/stock_endpoints.py",
			"www/supplier.html",
			"www/supplier.py",
		):
			with self.subTest(rel=rel):
				self.assertNotRegex(_read(rel), r"SUP-\d|Pump Co|Valve Co")


if __name__ == "__main__":
	unittest.main()
