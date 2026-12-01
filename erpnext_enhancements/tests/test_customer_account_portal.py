"""Customer portal step 1 (portals): /my-account, the stock-route guard, the portal home, invites,
and the invoice history rule. Bench-free.

The code is EXECUTED against a small ``frappe`` stub installed in ``setUpModule`` and removed in
``tearDownModule`` (its own CI step, so it cannot cross-talk with another suite's stub). Files are
read where a rule is about the source itself.

Run: python -m unittest erpnext_enhancements.tests.test_customer_account_portal -v

The ones that matter most:

* :class:`TestRouteGuard` -- a portal account must never reach ERPNext's stock portal pages, which
  find records by ``Customer.portal_users`` and show more than a customer should see; staff and
  guests must never be redirected (the Desk prints through ``/printview``, and a shared-document
  link opens ``/printview?key=`` signed out).
* :class:`TestInvoiceHistoryRule` -- until Accounts sets the cut-off, an invoice that came from
  QuickBooks is hidden and cannot be paid or opened through the portal; once set, only invoices
  on or after it. ``/pay``, ``/pay-card`` and the invoice PDF all go through the same rule.
* :class:`TestInvite` -- nobody is invited while invitations are closed, never a staff address,
  and never an email that sits on two Contacts.
"""

import ast
import datetime
import importlib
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

STUBBED = (
	"frappe",
	"frappe.utils",
	"frappe.rate_limiter",
	"frappe.website",
	"frappe.website.utils",
	"frappe.model",
	"frappe.model.document",
)
MODULES = (
	"erpnext_enhancements.portals.access",
	"erpnext_enhancements.portals.parties",
	"erpnext_enhancements.portals.route_guard",
	"erpnext_enhancements.portals.setup",
	"erpnext_enhancements.portals.customer",
	"erpnext_enhancements.portals.invite",
	# Imported by www/my_account.py since portals S1; its own suite is test_supplier_portal.
	"erpnext_enhancements.portals.supplier",
	"erpnext_enhancements.portal_login",
	"erpnext_enhancements.email_style",
)
_SAVED = {}


class Redirect(Exception):
	pass


class Thrown(Exception):
	pass


class Dict(dict):
	__getattr__ = dict.get

	def __setattr__(self, key, value):
		self[key] = value


def _install_stub():
	for name in STUBBED + MODULES:
		_SAVED[name] = sys.modules.get(name)
		if name in MODULES:
			sys.modules.pop(name, None)

	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, *a, **k: text
	frappe._dict = Dict
	frappe.PermissionError = PermissionError
	frappe.DoesNotExistError = LookupError
	frappe.Redirect = Redirect
	frappe.session = types.SimpleNamespace(user="Guest")
	frappe.local = types.SimpleNamespace(flags=types.SimpleNamespace(redirect_location=None))
	frappe.state = Dict()

	def reset():
		frappe.state.clear()
		frappe.state.update(
			users={},  # name -> {"user_type", "enabled"}
			roles=[],
			singles={},  # (doctype, field) -> value
			get_all=lambda doctype, **kw: [],
			calls=[],
			set_values=[],
			set_singles=[],
			logged=[],
			cache_deleted=[],
			website_cleared=0,
			sent=[],
			comments=[],
			docs={},
			has_permission=True,
			tables={"QuickBooks Sync Mapping", "Sapphire Maintenance Record", "Rental Booking"},
			columns=set(),
			raise_single=False,
			counts={},  # doctype -> frappe.db.count answer
			exists=lambda doctype, filters: False,
			inserted=[],
			saved=[],
			msgs=[],
		)
		frappe.flags.clear()
		frappe.form_dict = {}

	frappe.flags = Dict()
	frappe.reset = reset
	reset()

	def throw(message, exc=None):
		raise (exc or Thrown)(message)

	def get_cached_value(doctype, name, field):
		if frappe.state.get("raise_cached"):
			raise RuntimeError("cache down")
		row = frappe.state.users.get(name)
		return row and row.get(field)

	def get_all(doctype, **kwargs):
		frappe.state.calls.append((doctype, kwargs))
		return frappe.state.get_all(doctype, **kwargs)

	class DB:
		def get_single_value(self, doctype, field):
			if frappe.state.raise_single:
				raise RuntimeError("no db")
			return frappe.state.singles.get((doctype, field))

		def set_single_value(self, doctype, field, value):
			frappe.state.set_singles.append((doctype, field, value))

		def set_value(self, doctype, name, field, value, update_modified=True):
			frappe.state.set_values.append((doctype, name, field, value, update_modified))

		def get_value(self, doctype, name, fields=None, as_dict=False):
			if doctype == "User":
				row = frappe.state.users.get(name)
				if isinstance(fields, str):
					return row.get(fields) if row else None
				return Dict(name=name, **row) if row else None
			if doctype == "Customer":
				return {"CUST-1": "Fountain Co", "CUST-2": "Plaza Co"}.get(name)
			return None

		def table_exists(self, doctype):
			return doctype in frappe.state.tables

		def exists(self, doctype, filters=None):
			return frappe.state.exists(doctype, filters)

		def count(self, doctype, filters=None):
			answer = frappe.state.counts.get(doctype, 0)
			if isinstance(answer, Exception):
				raise answer
			return answer

		def has_column(self, doctype, column):
			return (doctype, column) in frappe.state.columns

	class Cache:
		def delete_key(self, key):
			frappe.state.cache_deleted.append(key)

	def has_permission(doctype, ptype="read", doc=None, throw=False, **kw):
		if not frappe.state.has_permission and throw:
			raise PermissionError("no write")
		return frappe.state.has_permission

	class Inserted(Dict):
		def insert(self, ignore_permissions=False, **kw):
			self.setdefault("name", self.get("email") or f"NEW-{len(frappe.state.inserted) + 1}")
			frappe.state.inserted.append(
				dict(self, ignore_permissions=ignore_permissions or self.flags.ignore_permissions)
			)
			return self

	def get_doc(doctype, name=None):
		if isinstance(doctype, dict):
			doc = Inserted(doctype)
			doc["flags"] = types.SimpleNamespace(ignore_permissions=False, no_welcome_mail=False)
			return doc
		return frappe.state.docs[(doctype, name)]

	def log_error(title=None, message=None, **kw):
		frappe.state.logged.append(title)

	frappe.throw = throw
	frappe.msgprint = lambda message=None, *a, **k: frappe.state.msgs.append(message)
	frappe.whitelist = lambda **kw: (lambda fn: fn)
	frappe.get_cached_value = get_cached_value
	frappe.get_all = get_all
	frappe.get_roles = lambda user=None: list(frappe.state.roles)
	frappe.has_permission = has_permission
	frappe.get_doc = get_doc
	frappe.sendmail = lambda **kw: frappe.state.sent.append(kw)
	frappe.log_error = log_error
	frappe.get_traceback = lambda: "traceback"
	frappe.clear_document_cache = lambda doctype, name: frappe.state.calls.append(
		("clear_document_cache", doctype)
	)
	frappe.db = DB()
	frappe.cache = Cache()

	utils = types.ModuleType("frappe.utils")
	utils.flt = lambda v=0, p=None: float(v or 0)
	utils.getdate = lambda v=None: v if isinstance(v, datetime.date) else datetime.date.fromisoformat(str(v))
	utils.fmt_money = lambda amount, currency=None, **kw: f"${amount:,.2f}"
	utils.get_url = lambda path="": "https://erp.example.com" + path
	utils.validate_email_address = lambda email, throw=False: email if "@" in (email or "") else ""
	# portals.supplier's imports (www/my_account.py imports it since portals S1).
	utils.add_days = lambda date, days: date + datetime.timedelta(days=days)
	utils.nowdate = lambda: "2026-12-01"
	utils.now_datetime = lambda: datetime.datetime(2026, 12, 1, 12, 0)

	rate_limiter = types.ModuleType("frappe.rate_limiter")
	rate_limiter.rate_limit = lambda **kw: (lambda fn: fn)

	website = types.ModuleType("frappe.website")
	website_utils = types.ModuleType("frappe.website.utils")

	def clear_cache(path=None):
		frappe.state.website_cleared += 1

	def build_response(path, data, http_status_code, headers=None):
		return types.SimpleNamespace(
			path=path, data=data, status=http_status_code, headers=dict(headers or {})
		)

	website_utils.clear_cache = clear_cache
	website_utils.build_response = build_response

	model = types.ModuleType("frappe.model")
	model_document = types.ModuleType("frappe.model.document")
	model_document.Document = object

	frappe.utils = utils
	for name, module in (
		("frappe", frappe),
		("frappe.utils", utils),
		("frappe.rate_limiter", rate_limiter),
		("frappe.website", website),
		("frappe.website.utils", website_utils),
		("frappe.model", model),
		("frappe.model.document", model_document),
	):
		sys.modules[name] = module

	# email_style is a real module with its own suite; invite.py reaches it only inside invite_contact,
	# so a light stand-in keeps this suite on its own stub. portal_login is the real module.
	email_style = types.ModuleType("erpnext_enhancements.email_style")
	email_style.render = lambda template, context=None, **kw: {"template": template, "context": context, **kw}
	sys.modules["erpnext_enhancements.email_style"] = email_style
	return frappe


def setUpModule():
	global frappe_stub, access, parties, portal_login, route_guard, setup, customer, invite
	frappe_stub = _install_stub()
	parties = importlib.import_module("erpnext_enhancements.portals.parties")
	access = importlib.import_module("erpnext_enhancements.portals.access")
	portal_login = importlib.import_module("erpnext_enhancements.portal_login")
	route_guard = importlib.import_module("erpnext_enhancements.portals.route_guard")
	setup = importlib.import_module("erpnext_enhancements.portals.setup")
	customer = importlib.import_module("erpnext_enhancements.portals.customer")
	invite = importlib.import_module("erpnext_enhancements.portals.invite")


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


# ---------------------------------------------------------------------------------------------
# The stock-route guard
# ---------------------------------------------------------------------------------------------

#: ERPNext v16.61.0's portal route rules (erpnext/hooks.py website_route_rules) for the Customer and
#: Supplier pages, as frappe hands them to a page_renderer: the endpoint after rewriting.
ERPNEXT_PORTAL_ENDPOINTS = (
	"Sales Order",  # /orders
	"order",  # /orders/X, /invoices/X, /quotations/X, /shipments/X, /purchase-orders/X ...
	"Sales Invoice",  # /invoices
	"Supplier Quotation",
	"Purchase Order",
	"Purchase Invoice",
	"Quotation",
	"Delivery Note",  # /shipments
	"Request for Quotation",  # /rfq
	"rfq",  # /rfq/X
	"BOM",  # /boms
	"Timesheet",
	"Material Request",
	"material_request_info",  # /material-requests/X
	"Project",  # /project
	"projects",  # the project detail page
)


class TestRouteGuard(unittest.TestCase):
	def setUp(self):
		frappe_stub.reset()
		frappe_stub.state.users = {
			"buyer@example.com": {"user_type": "Website User", "enabled": 1},
			"staff@sapphirefountains.com": {"user_type": "System User", "enabled": 1},
		}

	def _as(self, user):
		frappe_stub.session = types.SimpleNamespace(user=user)

	def test_fold(self):
		for raw in ("Sales Order", "sales-order", "SALES_ORDER", "  sales   order "):
			self.assertEqual(route_guard.fold(raw), "sales order")

	def test_every_erpnext_portal_endpoint_is_guarded(self):
		for endpoint in ERPNEXT_PORTAL_ENDPOINTS:
			with self.subTest(endpoint=endpoint):
				self.assertTrue(route_guard.guarded_endpoint(endpoint))

	def test_print_view_list_and_typed_doctype_routes_are_guarded(self):
		for endpoint in (
			"printview",
			"printpreview",
			"list",
			"portal",
			"Sales Invoice/SINV-0001",
			"sales-invoice/SINV-0001",
			"task_info",
			"timelog_info",
			"/Purchase Order/",
		):
			with self.subTest(endpoint=endpoint):
				self.assertTrue(route_guard.guarded_endpoint(endpoint))

	def test_this_apps_pages_and_frappes_own_pages_are_not(self):
		for endpoint in (
			"",
			"my-account",
			"pay",
			"pay-card",
			"rentals",
			"rent-a-fountain",
			"Sapphire Maintenance Record",  # /maintenance-records
			"login",
			"logout",
			"me",
			"update-password",
			"orderly",  # a whole segment, not a prefix
			"projectsx",
		):
			with self.subTest(endpoint=endpoint):
				self.assertFalse(route_guard.guarded_endpoint(endpoint))

	def test_it_never_competes_with_the_web_form_guard(self):
		# setup/stock_web_forms.py answers Not Found for the unpublished tasks, issues and addresses
		# forms; their routes are not this guard's.
		for endpoint in (
			"tasks",
			"issues",
			"address",
			"address/list",
			"addresses",
			"Task",
			"Issue",
			"Address",
		):
			with self.subTest(endpoint=endpoint):
				self.assertFalse(route_guard.guarded_endpoint(endpoint))

	def test_only_a_portal_account_is_redirected(self):
		self._as("buyer@example.com")
		self.assertTrue(route_guard.StockPortalRouteGuard("Sales Order").can_render())
		self.assertTrue(route_guard.StockPortalRouteGuard("printview").can_render())
		self.assertFalse(route_guard.StockPortalRouteGuard("pay").can_render())
		for user in ("staff@sapphirefountains.com", "Administrator", "Guest", "nobody@example.com"):
			self._as(user)
			with self.subTest(user=user):
				self.assertFalse(route_guard.StockPortalRouteGuard("printview").can_render())
				self.assertFalse(route_guard.StockPortalRouteGuard("Sales Order").can_render())

	def test_it_never_raises(self):
		self._as("buyer@example.com")
		frappe_stub.state.raise_cached = True
		self.assertFalse(route_guard.StockPortalRouteGuard("Sales Order").can_render())

	def test_the_answer_is_an_uncached_redirect_to_the_portal_home(self):
		response = route_guard.StockPortalRouteGuard("Sales Order").render()
		self.assertEqual(response.status, 302)
		self.assertEqual(response.headers, {"Location": "/my-account", "Cache-Control": "no-store"})
		self.assertEqual(route_guard.PORTAL_HOME, "/my-account")

	def test_it_is_hooked_after_the_web_form_guard(self):
		tree = ast.parse(_read("hooks.py"))
		hooked = next(
			ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "page_renderer"
		)
		self.assertEqual(
			hooked,
			[
				"erpnext_enhancements.setup.stock_web_forms.UnpublishedStockWebFormPage",
				"erpnext_enhancements.portals.route_guard.StockPortalRouteGuard",
			],
		)


# ---------------------------------------------------------------------------------------------
# Portal Settings: the home and the stock menu
# ---------------------------------------------------------------------------------------------


class TestPortalSettings(unittest.TestCase):
	def setUp(self):
		frappe_stub.reset()
		self.menu = [
			Dict(name="m1", route="/project"),
			Dict(name="m2", route="/rfq"),
			Dict(name="m3", route="/orders"),
		]

		def get_all(doctype, **kwargs):
			if doctype == "Portal Menu Item":
				routes = kwargs["filters"]["route"][1]
				return [row for row in self.menu if row.route in routes]
			return []

		frappe_stub.state.get_all = get_all

	def test_the_desk_home_becomes_my_account_and_the_stock_rows_go_off(self):
		frappe_stub.state.singles[("Portal Settings", "default_portal_home")] = "/desk"
		setup.apply_portal_settings()
		self.assertEqual(
			frappe_stub.state.set_singles, [("Portal Settings", "default_portal_home", "/my-account")]
		)
		self.assertEqual(
			frappe_stub.state.set_values,
			[("Portal Menu Item", name, "enabled", 0, False) for name in ("m1", "m2", "m3")],
		)
		self.assertIn("home_page", frappe_stub.state.cache_deleted)
		self.assertEqual(frappe_stub.state.website_cleared, 1)
		self.assertEqual(frappe_stub.state.logged, [])

	def test_only_enabled_stock_rows_are_asked_for(self):
		frappe_stub.state.singles[("Portal Settings", "default_portal_home")] = "/my-account"
		setup.apply_portal_settings()
		((doctype, kwargs),) = [c for c in frappe_stub.state.calls if c[0] == "Portal Menu Item"]
		self.assertEqual(kwargs["filters"]["enabled"], 1)
		self.assertEqual(kwargs["filters"]["parent"], "Portal Settings")
		self.assertEqual(tuple(kwargs["filters"]["route"][1]), setup.STOCK_MENU_ROUTES)

	def test_blank_and_desk_spellings_count_as_the_desk(self):
		for home in (None, "", "desk", "/desk", "/app", "app/", "me"):
			frappe_stub.reset()
			frappe_stub.state.singles[("Portal Settings", "default_portal_home")] = home
			setup.apply_portal_settings()
			with self.subTest(home=home):
				self.assertEqual(frappe_stub.state.set_singles[0][2], "/my-account")

	def test_a_chosen_home_is_left_alone(self):
		frappe_stub.state.singles[("Portal Settings", "default_portal_home")] = "/somewhere-chosen"
		self.menu = []
		setup.apply_portal_settings()
		self.assertEqual(frappe_stub.state.set_singles, [])
		self.assertEqual(frappe_stub.state.website_cleared, 0)

	def test_it_never_raises(self):
		frappe_stub.state.raise_single = True
		setup.apply_portal_settings()
		self.assertEqual(frappe_stub.state.logged, ["Portal settings not applied"])

	def test_the_menu_routes_are_erpnexts_customer_and_supplier_rows(self):
		# erpnext/hooks.py standard_portal_menu_items at v16.61.0, minus /issues and /addresses
		# (already off since v1.755.0) and /newsletters (no role).
		self.assertEqual(
			set(setup.STOCK_MENU_ROUTES),
			{
				"/project",
				"/quotations",
				"/orders",
				"/invoices",
				"/shipments",
				"/timesheets",
				"/material-requests",
				"/rfq",
				"/supplier-quotations",
				"/purchase-orders",
				"/purchase-invoices",
			},
		)

	def test_the_patch_is_registered_after_the_model_sync(self):
		text = _read("patches.txt")
		post = text.index("[post_model_sync]")
		line = "erpnext_enhancements.patches.portal_home_and_stock_menu_off"
		self.assertIn(line, text)
		self.assertGreater(text.index(line), post)
		self.assertIn("apply_portal_settings()", _read("patches/portal_home_and_stock_menu_off.py"))


# ---------------------------------------------------------------------------------------------
# The invoice history rule (commerce plan D17)
# ---------------------------------------------------------------------------------------------


class TestInvoiceHistoryRule(unittest.TestCase):
	def setUp(self):
		frappe_stub.reset()
		self.invoices = [
			Dict(name="SINV-QBO", customer="CUST-1", posting_date=datetime.date(2012, 3, 1)),
			Dict(name="SINV-NEW", customer="CUST-1", posting_date=datetime.date(2026, 12, 1)),
		]
		self.mapped = {"SINV-QBO"}

		def get_all(doctype, **kwargs):
			filters = kwargs.get("filters") or {}
			if doctype == "QuickBooks Sync Mapping":
				self.assertEqual(filters["erpnext_doctype"], "Sales Invoice")
				return [n for n in filters["erpnext_name"][1] if n in self.mapped]
			if doctype == "Sales Invoice":
				rows = [r for r in self.invoices if r.customer in filters["customer"][1]]
				if "posting_date" in filters:
					rows = [r for r in rows if r.posting_date >= filters["posting_date"][1]]
				if "name" in filters:
					rows = [r for r in rows if r.name == filters["name"]]
				return [Dict(r) for r in rows]
			return []

		frappe_stub.state.get_all = get_all

	def test_settings_before_the_first_save_are_the_safe_ones(self):
		settings = customer.get_settings()
		self.assertFalse(settings.invitations_open)
		self.assertIsNone(settings.invoice_history_from)
		frappe_stub.state.raise_single = True
		self.assertFalse(customer.get_settings().invitations_open)

	def test_settings_read(self):
		frappe_stub.state.singles[("Portal Access Settings", "invitations_open")] = "1"
		frappe_stub.state.singles[("Portal Access Settings", "invoice_history_from")] = "2026-12-01"
		settings = customer.get_settings()
		self.assertIs(settings.invitations_open, True)
		self.assertEqual(settings.invoice_history_from, datetime.date(2026, 12, 1))

	def test_with_no_cut_off_quickbooks_invoices_are_hidden(self):
		names = [r["name"] for r in customer.visible_invoices(["CUST-1"])]
		self.assertEqual(names, ["SINV-NEW"])
		self.assertFalse(customer.invoice_is_visible("SINV-QBO", ["CUST-1"]))
		self.assertTrue(customer.invoice_is_visible("SINV-NEW", ["CUST-1"]))

	def test_with_a_cut_off_the_date_decides(self):
		frappe_stub.state.singles[("Portal Access Settings", "invoice_history_from")] = "2010-01-01"
		self.assertEqual({r["name"] for r in customer.visible_invoices(["CUST-1"])}, {"SINV-QBO", "SINV-NEW"})
		frappe_stub.state.singles[("Portal Access Settings", "invoice_history_from")] = "2026-06-01"
		self.assertEqual([r["name"] for r in customer.visible_invoices(["CUST-1"])], ["SINV-NEW"])
		self.assertFalse(customer.invoice_is_visible("SINV-QBO", ["CUST-1"]))

	def test_every_list_is_the_customers_own_submitted_invoices(self):
		customer.visible_invoices(["CUST-1"], extra_filters={"outstanding_amount": [">", 0]})
		((_doctype, kwargs),) = [c for c in frappe_stub.state.calls if c[0] == "Sales Invoice"]
		self.assertEqual(kwargs["filters"]["customer"], ["in", ["CUST-1"]])
		self.assertEqual(kwargs["filters"]["docstatus"], 1)
		self.assertEqual(kwargs["filters"]["outstanding_amount"], [">", 0])

	def test_another_customers_invoice_is_not_visible(self):
		self.assertFalse(customer.invoice_is_visible("SINV-NEW", ["CUST-2"]))
		self.assertFalse(customer.invoice_is_visible("SINV-NEW", []))
		for name in ("", None, ["SINV-NEW"], {"name": "SINV-NEW"}):
			with self.subTest(name=name):
				self.assertFalse(customer.invoice_is_visible(name, ["CUST-1"]))

	def test_quickbooks_lookup_fails_closed(self):
		self.assertEqual(customer.from_quickbooks([]), set())
		frappe_stub.state.tables = set()  # no QuickBooks module on the site: nothing came from it
		self.assertEqual(customer.from_quickbooks(["SINV-QBO"]), set())

		def broken(doctype, **kwargs):
			raise RuntimeError("db gone")

		frappe_stub.state.tables = {"QuickBooks Sync Mapping"}
		frappe_stub.state.get_all = broken
		self.assertEqual(customer.from_quickbooks(["A", "B"]), {"A", "B"})

	def test_the_payment_paths_all_use_the_rule(self):
		api = _functions("stripe_payments/core/api.py")
		for name in ("portal_create_payment", "_own_invoice_or_throw", "_own_submitted_invoice"):
			with self.subTest(fn=name):
				self.assertIn("_portal_shows(", ast.unparse(api[name]))
		self.assertIn("invoice_is_visible(", ast.unparse(api["_portal_shows"]))
		pay = ast.unparse(_functions("www/pay.py")["get_context"])
		self.assertIn("invoice_filters(customers, shown)", pay)
		self.assertIn("drop_hidden(invoices, shown)", pay)
		pay_card = ast.unparse(_functions("www/pay_card.py")["get_context"])
		self.assertIn("invoice_is_visible(invoice.name, customers)", pay_card)


# ---------------------------------------------------------------------------------------------
# /my-account
# ---------------------------------------------------------------------------------------------


class TestAccountPage(unittest.TestCase):
	def setUp(self):
		frappe_stub.reset()
		frappe_stub.state.users = {
			"buyer@example.com": {"user_type": "Website User", "enabled": 1},
			"staff@sapphirefountains.com": {"user_type": "System User", "enabled": 1},
		}
		self.customers = ["CUST-1"]
		customer.portal_customers = lambda user=None: list(self.customers)
		frappe_stub.state.tables = {"Sapphire Maintenance Record"}  # no QuickBooks, no rentals

		def get_all(doctype, **kwargs):
			if doctype == "Sales Invoice":
				if "outstanding_amount" in kwargs["filters"]:
					return [
						Dict(
							name="SINV-2",
							outstanding_amount=150,
							currency="USD",
							due_date=datetime.date(2026, 12, 15),
						)
					]
				return [
					Dict(
						name="SINV-2",
						status="Overdue",
						grand_total=150,
						outstanding_amount=150,
						currency="USD",
					),
					Dict(name="SINV-1", status="Paid", grand_total=90, outstanding_amount=0, currency="USD"),
				]
			if doctype == "Sales Order":
				return [Dict(name="SO-1", status="To Deliver and Bill", grand_total=2200, currency="USD")]
			if doctype == "Sapphire Maintenance Record":
				return [Dict(name="PRJ-1-2026-V001", visit_date=datetime.date(2026, 11, 2))]
			return []

		frappe_stub.state.get_all = get_all

	def tearDown(self):
		importlib.reload(customer)

	def test_no_linked_customer_shows_nothing(self):
		self.customers = []
		ctx = customer.account_context("buyer@example.com")
		self.assertEqual(ctx.customers, [])
		self.assertEqual(frappe_stub.state.calls, [])

	def test_the_sections(self):
		ctx = customer.account_context("buyer@example.com")
		self.assertEqual(ctx.customers, ["Fountain Co"])
		self.assertEqual(ctx.to_pay.count, 1)
		self.assertEqual(ctx.to_pay.total, "$150.00")
		self.assertEqual(
			[(r["name"], r["status_label"]) for r in ctx.invoices],
			[("SINV-2", "Overdue"), ("SINV-1", "Paid")],
		)
		self.assertEqual([(r["name"], r["status_label"]) for r in ctx.orders], [("SO-1", "Being prepared")])
		self.assertEqual([v["name"] for v in ctx.visits], ["PRJ-1-2026-V001"])
		self.assertEqual(ctx.rentals, [])

	def test_every_query_is_scoped_submitted_and_names_its_fields(self):
		customer.account_context("buyer@example.com")
		doctypes = set()
		for doctype, kwargs in frappe_stub.state.calls:
			doctypes.add(doctype)
			with self.subTest(doctype=doctype):
				self.assertEqual(kwargs["filters"]["customer"], ["in", ["CUST-1"]])
				self.assertEqual(kwargs["filters"]["docstatus"], 1)
				self.assertTrue(kwargs["fields"])
				self.assertNotIn("*", kwargs["fields"])
		self.assertEqual(doctypes, {"Sales Invoice", "Sales Order", "Sapphire Maintenance Record"})

	def test_no_project_is_shown(self):
		# Nik, 2026-12-01: projects stay off My account for now.
		source = _read("portals/customer.py") + _read("www/my-account.html")
		self.assertNotIn('"Project"', source)
		customer.account_context("buyer@example.com")
		self.assertNotIn("Project", {c[0] for c in frappe_stub.state.calls})


class TestAccountController(unittest.TestCase):
	def setUp(self):
		frappe_stub.reset()
		frappe_stub.state.users = {
			"buyer@example.com": {"user_type": "Website User", "enabled": 1},
			"staff@sapphirefountains.com": {"user_type": "System User", "enabled": 1},
			"Administrator": {"user_type": "System User", "enabled": 1},
		}
		spec = importlib.util.spec_from_file_location("ee_test_my_account", APP / "www" / "my_account.py")
		self.page = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(self.page)
		self.customers = ["CUST-1"]
		self.suppliers = []
		self.page.customer = types.SimpleNamespace(
			account_context=lambda user: Dict(user=user, customers=list(self.customers))
		)
		self.page.supplier = types.SimpleNamespace(
			portal_suppliers=lambda user: list(self.suppliers), PAGE="/supplier"
		)
		frappe_stub.local.flags.redirect_location = None

	def _get(self, user):
		frappe_stub.session = types.SimpleNamespace(user=user)
		return self.page.get_context(types.SimpleNamespace())

	def test_a_guest_is_sent_to_sign_in_and_back(self):
		with self.assertRaises(Redirect):
			self._get("Guest")
		self.assertEqual(frappe_stub.local.flags.redirect_location, "/login?redirect-to=/my-account")

	def test_staff_go_to_the_desk(self):
		for user in ("staff@sapphirefountains.com", "Administrator"):
			frappe_stub.local.flags.redirect_location = None
			with self.subTest(user=user), self.assertRaises(Redirect):
				self._get(user)
			self.assertEqual(frappe_stub.local.flags.redirect_location, "/desk")

	def test_a_customer_gets_their_account(self):
		context = self._get("buyer@example.com")
		self.assertEqual(context.account.user, "buyer@example.com")
		self.assertEqual(context.no_cache, 1)
		self.assertEqual(self.page.no_cache, 1)
		self.assertFalse(context.portal_also_supplier)

	def test_a_supplier_only_account_goes_on_to_the_supplier_page(self):
		# portals S1: this is the portal home, so a supplier's contact signs in here too.
		self.customers = []
		self.suppliers = ["SUP-1"]
		with self.assertRaises(Redirect):
			self._get("buyer@example.com")
		self.assertEqual(frappe_stub.local.flags.redirect_location, "/supplier")

	def test_an_account_that_is_both_stays_and_gets_the_link(self):
		self.suppliers = ["SUP-1"]
		context = self._get("buyer@example.com")
		self.assertTrue(context.portal_also_supplier)
		self.assertIn("{% if portal_also_supplier %}", _read("www/my-account.html"))
		self.assertIn('href="/supplier"', _read("www/my-account.html"))

	def test_an_account_with_neither_keeps_the_not_linked_page(self):
		self.customers = []
		context = self._get("buyer@example.com")
		self.assertEqual(context.account.customers, [])
		self.assertIsNone(frappe_stub.local.flags.redirect_location)

	def test_the_page_uses_the_portal_look_and_takes_no_input(self):
		html = _read("www/my-account.html")
		head = html.split("{% block head_include %}", 1)[1].split("{% endblock %}", 1)[0]
		light = '{% include "erpnext_enhancements/templates/includes/sf_portal_light.html" %}'
		tokens = "{{ bundled_asset('sf_tokens.bundle.css') }}"
		portal = "{{ bundled_asset('sf_portal.bundle.css') }}"
		self.assertIn("{{ super() }}", head)
		self.assertLess(head.index(light), head.index(tokens))
		self.assertLess(head.index(tokens), head.index(portal))
		self.assertIn(
			'{% block navbar %}{% include "erpnext_enhancements/templates/includes/sf_portal_nav.html" %}{% endblock %}',
			html,
		)
		self.assertRegex(html, r'<div class="[^"]*\bsf-portal\b[^"]*" id="sf-portal-main" tabindex="-1">')
		self.assertNotIn("<script", html)
		self.assertNotIn("<form", html)
		self.assertNotRegex(html, r'style="')
		for href in re.findall(r'href="([^"]*)"', html):
			with self.subTest(href=href):
				self.assertFalse(href.startswith(("/app", "/desk", "/printview")), href)

	def test_the_controller_name_has_no_hyphen(self):
		self.assertTrue((APP / "www" / "my_account.py").exists())
		self.assertFalse((APP / "www" / "my-account.py").exists())

	def test_it_is_in_the_portal_menu(self):
		self.assertIn(
			'{"title": "My Account", "route": "/my-account", "role": "Customer"}', _read("hooks.py")
		)


# ---------------------------------------------------------------------------------------------
# Invites
# ---------------------------------------------------------------------------------------------


class Contact(Dict):
	def add_comment(self, kind, text):
		frappe_stub.state.comments.append((kind, text))


class TestInvite(unittest.TestCase):
	def setUp(self):
		frappe_stub.reset()
		frappe_stub.session = types.SimpleNamespace(user="sales@sapphirefountains.com")
		frappe_stub.state.roles = ["Sales Manager"]
		frappe_stub.state.singles[("Portal Access Settings", "invitations_open")] = 1
		self.contact = Contact(
			name="CONT-1",
			first_name="Pat",
			last_name="Lee",
			email_id="Pat@Example.com ",
			user=None,
			links=[
				Dict(link_doctype="Customer", link_name="CUST-1"),
				Dict(link_doctype="Address", link_name="ADDR-1"),
			],
		)
		frappe_stub.state.docs[("Contact", "CONT-1")] = self.contact
		self.holders = ["CONT-1"]

		def get_all(doctype, **kwargs):
			if doctype == "Contact Email":
				self.assertEqual(kwargs["filters"]["email_id"], "pat@example.com")
				return list(self.holders)
			return []

		frappe_stub.state.get_all = get_all
		self._real_grant = access.grant_portal_access

		def grant(contact, source):
			frappe_stub.state.calls.append(("grant", contact, source))
			return frappe_stub.state.get("ensured_user", "pat@example.com")

		access.grant_portal_access = grant

	def tearDown(self):
		access.grant_portal_access = self._real_grant

	def _problem(self):
		return invite.check_invite("CONT-1")[0]

	def test_a_ready_contact(self):
		problem, details = invite.check_invite("CONT-1")
		self.assertEqual(problem, "")
		self.assertEqual(details.email, "pat@example.com")
		self.assertEqual(details.customers, ["CUST-1"])
		self.assertEqual(details.customer_names, ["Fountain Co"])
		self.assertEqual(
			invite.invite_preview("CONT-1"),
			{
				"ok": True,
				"problem": "",
				"email": "pat@example.com",
				"customers": ["Fountain Co"],
				"suppliers": [],
				"has_account": False,
			},
		)

	def test_only_the_three_roles_may_invite(self):
		for roles in ([], ["Projects Manager"], ["Customer"], ["Sales User"], ["Supplier"]):
			frappe_stub.state.roles = roles
			with self.subTest(roles=roles), self.assertRaises(PermissionError):
				invite.check_invite("CONT-1")
		self.assertEqual(
			invite.CUSTOMER_INVITE_ROLES, {"System Manager", "Sales Manager", "Accounts Manager"}
		)
		# portals S1 added Purchase Manager, for suppliers' contacts only.
		self.assertEqual(invite.INVITE_ROLES, invite.CUSTOMER_INVITE_ROLES | {"Purchase Manager"})
		frappe_stub.state.roles = ["Purchase Manager"]
		self.assertIn("Only a Sales Manager, Accounts Manager or System Manager", self._problem())
		frappe_stub.state.roles = ["Sales Manager"]
		frappe_stub.session = types.SimpleNamespace(user="Guest")
		with self.assertRaises(PermissionError):
			invite.check_invite("CONT-1")

	def test_write_permission_on_the_contact_is_needed(self):
		frappe_stub.state.has_permission = False
		with self.assertRaises(PermissionError):
			invite.check_invite("CONT-1")

	def test_closed_until_a_system_manager_opens_it(self):
		frappe_stub.state.singles[("Portal Access Settings", "invitations_open")] = 0
		self.assertIn("not open yet", self._problem())
		del frappe_stub.state.singles[("Portal Access Settings", "invitations_open")]
		self.assertIn("not open yet", self._problem())

	def test_refusals(self):
		cases = []
		self.contact.links = [Dict(link_doctype="Address", link_name="ADDR-1")]
		cases.append(("not linked to a customer or a supplier", self._problem()))
		self.contact.links = [Dict(link_doctype="Customer", link_name="CUST-1")]
		self.contact.email_id = ""
		cases.append(("no valid email", self._problem()))
		self.contact.email_id = "pat@example.com"
		frappe_stub.state.users = {"pat@example.com": {"user_type": "System User", "enabled": 1}}
		cases.append(("staff account", self._problem()))
		frappe_stub.state.users = {"pat@example.com": {"user_type": "Website User", "enabled": 0}}
		cases.append(("disabled", self._problem()))
		frappe_stub.state.users = {}
		self.contact.user = "someone@else.com"
		cases.append(("already signs in as someone@else.com", self._problem()))
		self.contact.user = None
		self.holders = ["CONT-1", "CONT-9"]
		cases.append(("more than one contact", self._problem()))
		self.holders = []
		cases.append(("not in this contact's email list", self._problem()))
		for expected, problem in cases:
			with self.subTest(expected=expected):
				self.assertIn(expected, problem)

	def test_an_existing_portal_account_is_reused(self):
		frappe_stub.state.users = {"pat@example.com": {"user_type": "Website User", "enabled": 1}}
		self.contact.user = "PAT@example.com"
		problem, details = invite.check_invite("CONT-1")
		self.assertEqual(problem, "")
		self.assertEqual(details.user, "pat@example.com")

	def test_invite_makes_the_account_and_emails_once(self):
		self.contact.links.append(Dict(link_doctype="Customer", link_name="CUST-2"))
		result = invite.invite_contact("CONT-1")
		self.assertEqual(
			result,
			{
				"user": "pat@example.com",
				"email": "pat@example.com",
				"customers": ["Fountain Co", "Plaza Co"],
				"suppliers": [],
			},
		)
		# One grant, on exactly this Contact: the account then sees both of its customers.
		self.assertEqual(
			[c for c in frappe_stub.state.calls if c[0] == "grant"], [("grant", "CONT-1", "Invite")]
		)
		(sent,) = frappe_stub.state.sent
		self.assertEqual(sent["recipients"], ["pat@example.com"])
		self.assertEqual(sent["reference_doctype"], "Contact")
		self.assertEqual(sent["reference_name"], "CONT-1")
		self.assertEqual(sent["message"]["template"], invite.TEMPLATE)
		self.assertEqual(sent["message"]["context"]["account_url"], "https://erp.example.com/my-account")
		self.assertEqual(sent["message"]["context"]["customers"], ["Fountain Co", "Plaza Co"])
		((kind, text),) = frappe_stub.state.comments
		self.assertEqual(kind, "Info")
		self.assertIn("Fountain Co, Plaza Co", text)

	def test_a_refused_invite_sends_nothing(self):
		frappe_stub.state.singles[("Portal Access Settings", "invitations_open")] = 0
		with self.assertRaises(Thrown):
			invite.invite_contact("CONT-1")
		self.assertEqual(frappe_stub.state.sent, [])
		self.assertEqual([c for c in frappe_stub.state.calls if c[0] == "grant"], [])

	def test_no_account_no_email(self):
		frappe_stub.state.ensured_user = None
		with self.assertRaises(Thrown):
			invite.invite_contact("CONT-1")
		self.assertEqual(frappe_stub.state.sent, [])

	def test_the_endpoints_declare_their_methods_and_are_not_for_guests(self):
		fns = _functions("portals/invite.py")
		self.assertEqual(_whitelist_kwargs(fns["invite_preview"]), {"methods": ["GET"]})
		self.assertEqual(_whitelist_kwargs(fns["invite_contact"]), {"methods": ["POST"]})
		self.assertIn("rate_limit", ast.unparse(fns["invite_contact"].decorator_list[1]))
		self.assertIsNone(_whitelist_kwargs(fns["check_invite"]))

	def test_the_email_carries_no_sign_in_key(self):
		template = _read("templates/emails/portals/invite.html")
		self.assertNotIn("login_via_key", template)
		self.assertNotIn("key=", template)
		self.assertIn("account_url", template)

	def test_the_form_button_asks_the_server_and_names_the_same_roles(self):
		js = _read("public/js/portals/contact_portal_invite.js")
		self.assertIn('"erpnext_enhancements.portals.invite.invite_preview"', js)
		self.assertIn('"erpnext_enhancements.portals.invite.invite_contact"', js)
		self.assertIn('type: "GET"', js)
		roles = set(re.search(r"has_role\(\[([^\]]*)\]\)", js).group(1).replace('"', "").split(", "))
		self.assertEqual(roles, set(invite.INVITE_ROLES))
		self.assertNotIn("innerHTML", js)
		self.assertIn('"public/js/portals/contact_portal_invite.js"', _read("hooks.py"))


# ---------------------------------------------------------------------------------------------
# The settings DocType
# ---------------------------------------------------------------------------------------------


class TestSettingsDoctype(unittest.TestCase):
	def setUp(self):
		path = APP / "portals" / "doctype" / "portal_access_settings" / "portal_access_settings.json"
		self.doc = json.loads(path.read_text(encoding="utf-8"))
		self.fields = {f["fieldname"]: f for f in self.doc["fields"]}

	def test_a_single_in_the_portals_module(self):
		self.assertEqual(self.doc["name"], "Portal Access Settings")
		self.assertEqual(self.doc["module"], "Portals")
		self.assertEqual(self.doc["issingle"], 1)
		self.assertIn("Portals", _read("modules.txt").splitlines())

	def test_closed_and_uncut_before_the_first_save(self):
		# A Single's default never reaches a site that already exists, so both must be safe unset.
		self.assertEqual(self.fields["invitations_open"]["fieldtype"], "Check")
		self.assertEqual(self.fields["invitations_open"]["default"], "0")
		self.assertEqual(self.fields["invoice_history_from"]["fieldtype"], "Date")
		self.assertNotIn("default", self.fields["invoice_history_from"])

	def test_only_a_system_manager_writes_it(self):
		perms = {p["role"]: p for p in self.doc["permissions"]}
		self.assertEqual(set(perms), {"System Manager", "Accounts Manager"})
		self.assertEqual(perms["System Manager"]["write"], 1)
		self.assertEqual(perms["Accounts Manager"]["write"], 0)
		self.assertEqual(perms["Accounts Manager"]["read"], 1)

	def test_the_controller_class_is_the_one_frappe_derives(self):
		tree = ast.parse(_read("portals/doctype/portal_access_settings/portal_access_settings.py"))
		classes = [n.name for n in tree.body if isinstance(n, ast.ClassDef)]
		self.assertEqual(classes, ["PortalAccessSettings"])


# ---------------------------------------------------------------------------------------------
# Who may tie an account to a Customer (the two independent reviews of #1538)
# ---------------------------------------------------------------------------------------------


class Doc(Dict):
	"""A document stand-in with frappe's flags and before-save copy."""

	def __init__(self, *args, before=None, new=False, **kwargs):
		super().__init__(*args, **kwargs)
		self["flags"] = types.SimpleNamespace(ignore_permissions=False)
		self["_before"] = before
		self["_new"] = new

	def is_new(self):
		return self["_new"]

	def get_doc_before_save(self):
		return self["_before"]


USERS = {
	"buyer@example.com": {"user_type": "Website User", "enabled": 1},
	"staff@sapphirefountains.com": {"user_type": "System User", "enabled": 1},
	"left@sapphirefountains.com": {"user_type": "System User", "enabled": 0},
	"selfservice@example.com": {"user_type": "Employee Self Service", "enabled": 1},
}


def _users_get_all(filters):
	wanted = filters["user_type"]
	return [n for n in filters["name"][1] if frappe_stub.state.users.get(n, {}).get("user_type") == wanted]


class TestOnlyStaffWriteParties(unittest.TestCase):
	"""Rule 1: the All role may create Contacts and Addresses on production; only staff may."""

	def setUp(self):
		frappe_stub.reset()
		frappe_stub.state.users = dict(USERS)

	def test_anyone_but_staff_is_refused_every_write(self):
		for user in ("buyer@example.com", "Guest", "selfservice@example.com", "nobody@example.com", None):
			for ptype in ("create", "write", "delete", "submit", "cancel", "amend", "share"):
				with self.subTest(user=user, ptype=ptype):
					frappe_stub.session = types.SimpleNamespace(user=user or "Guest")
					self.assertIs(parties.has_permission(Doc(doctype="Contact"), ptype, user), False)

	def test_reads_and_staff_are_left_to_the_role_permissions(self):
		# frappe 16.61 denies on any falsy hook answer, so "not mine to refuse" must be True.
		for ptype in (None, "read", "select", "print", "email", "report", "export"):
			with self.subTest(ptype=ptype):
				self.assertIs(
					parties.has_permission(Doc(doctype="Contact"), ptype, "buyer@example.com"), True
				)
		for user in ("staff@sapphirefountains.com", "Administrator"):
			with self.subTest(user=user):
				self.assertIs(parties.has_permission(Doc(doctype="Address"), "create", user), True)

	def test_the_session_user_is_used_when_frappe_passes_none(self):
		frappe_stub.session = types.SimpleNamespace(user="buyer@example.com")
		self.assertIs(parties.has_permission(Doc(doctype="Contact"), "create"), False)

	def test_the_validate_wall_refuses_a_portal_save(self):
		for user in ("buyer@example.com", "selfservice@example.com"):
			frappe_stub.session = types.SimpleNamespace(user=user)
			with self.subTest(user=user), self.assertRaises(PermissionError):
				parties.refuse_portal_writes(Doc(doctype="Contact"))

	def test_the_validate_wall_lets_system_saves_through(self):
		# A signer's Contact, a web buyer, a grant and frappe's own User-to-Contact sync all save with
		# ignore_permissions, which no request parameter can set.
		frappe_stub.session = types.SimpleNamespace(user="Guest")
		doc = Doc(doctype="Contact")
		doc.flags.ignore_permissions = True
		parties.refuse_portal_writes(doc)
		frappe_stub.session = types.SimpleNamespace(user="staff@sapphirefountains.com")
		parties.refuse_portal_writes(Doc(doctype="Address"))

	def test_a_web_form_save_by_a_portal_account_is_refused_even_with_ignore_permissions(self):
		frappe_stub.session = types.SimpleNamespace(user="buyer@example.com")
		frappe_stub.flags.in_web_form = True
		doc = Doc(doctype="Address")
		doc.flags.ignore_permissions = True
		with self.assertRaises(PermissionError):
			parties.refuse_portal_writes(doc)

	def test_the_hooks_are_wired(self):
		tree = ast.parse(_read("hooks.py"))

		def assigned(name):
			return next(
				ast.literal_eval(node.value)
				for node in tree.body
				if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name
			)

		perms = assigned("has_permission")
		for doctype in ("Contact", "Address"):
			with self.subTest(doctype=doctype):
				self.assertEqual(perms[doctype], "erpnext_enhancements.portals.parties.has_permission")
		events = assigned("doc_events")
		self.assertEqual(
			events["Contact"]["validate"][:2],
			[
				"erpnext_enhancements.portals.parties.refuse_portal_writes",
				"erpnext_enhancements.portals.parties.keep_portal_binding_explicit",
			],
		)
		self.assertEqual(
			events["Address"]["validate"], "erpnext_enhancements.portals.parties.refuse_portal_writes"
		)
		self.assertEqual(
			events["User"]["before_rename"], "erpnext_enhancements.portals.parties.refuse_user_rename"
		)
		for doctype in ("Customer", "Supplier"):
			with self.subTest(doctype=doctype):
				self.assertIn(
					"erpnext_enhancements.portals.parties.refuse_new_portal_users",
					events[doctype]["validate"],
				)


class TestAccessIsAnExplicitGrant(unittest.TestCase):
	"""Rule 2: a Contact gives access only with a Portal Access Grant, bound and made by staff."""

	def setUp(self):
		frappe_stub.reset()
		frappe_stub.state.users = dict(USERS)
		self.contacts = [
			# The data-entry route: staff typed Eve's email onto Acme's Contact, frappe bound it, no grant.
			Dict(
				name="C-ACME",
				owner="staff@sapphirefountains.com",
				user="buyer@example.com",
				links=["CUST-ACME"],
			),
			# The invite: granted.
			Dict(
				name="C-OWN", owner="staff@sapphirefountains.com", user="buyer@example.com", links=["CUST-1"]
			),
			# The write route: her own Contact, even if a grant row somehow named it.
			Dict(name="C-SELF", owner="buyer@example.com", user="buyer@example.com", links=["CUST-VICTIM"]),
			# A Contact a former employee entered: still staff-made.
			Dict(
				name="C-OLD", owner="LEFT@sapphirefountains.com", user="buyer@example.com", links=["CUST-2"]
			),
			# A Contact whose maker's account was deleted: not trusted.
			Dict(name="C-GONE", owner="deleted@example.com", user="buyer@example.com", links=["CUST-GONE"]),
			# A custom User Type is not staff.
			Dict(name="C-ESS", owner="selfservice@example.com", user="buyer@example.com", links=["CUST-ESS"]),
			# Granted, but staff later pointed the Contact at someone else.
			Dict(
				name="C-MOVED",
				owner="staff@sapphirefountains.com",
				user="other@example.com",
				links=["CUST-3"],
			),
		]
		self.grants = [
			Dict(contact=c, user="buyer@example.com")
			for c in ("C-OWN", "C-SELF", "C-OLD", "C-GONE", "C-ESS", "C-MOVED")
		]

		def get_all(doctype, **kwargs):
			filters = kwargs.get("filters") or {}
			if doctype == "Portal Access Grant":
				rows = self.grants
				if "user" in filters:
					rows = [g for g in rows if g.user == filters["user"]]
				if "contact" in filters:
					rows = [g for g in rows if g.contact in filters["contact"][1]]
				if kwargs.get("pluck"):
					return [g[kwargs["pluck"]] for g in rows]
				return [Dict(g) for g in rows]
			if doctype == "Contact":
				rows = [c for c in self.contacts if c.name in filters["name"][1]]
				if "user" in filters:
					rows = [c for c in rows if c.user == filters["user"]]
				return [Dict(name=c.name, owner=c.owner, user=c.user) for c in rows]
			if doctype == "User":
				return _users_get_all(filters)
			if doctype == "Dynamic Link":
				if "parent" in filters:
					parents = filters["parent"][1]
					return [link for c in self.contacts if c.name in parents for link in c.links]
				return [c.name for c in self.contacts if filters["link_name"] in c.links]
			return []

		frappe_stub.state.get_all = get_all

	def test_only_granted_staff_made_bound_contacts_count(self):
		self.assertEqual(set(parties.contacts_for_user("buyer@example.com")), {"C-OWN", "C-OLD"})
		self.assertEqual(
			set(parties.linked(parties.contacts_for_user("buyer@example.com"))), {"CUST-1", "CUST-2"}
		)

	def test_the_data_entry_route_grants_nothing(self):
		self.assertNotIn("CUST-ACME", parties.linked(parties.contacts_for_user("buyer@example.com")))

	def test_no_grant_no_access(self):
		self.grants = []
		self.assertEqual(parties.contacts_for_user("buyer@example.com"), [])

	def test_guest_and_administrator_have_no_contacts(self):
		for user in ("Guest", "Administrator", "", None):
			with self.subTest(user=user):
				self.assertEqual(parties.contacts_for_user(user), [])

	def test_owners_are_compared_without_case(self):
		self.assertEqual(
			parties.untrusted_owners({"LEFT@sapphirefountains.com", "Guest", "ADMINISTRATOR"}), set()
		)
		self.assertEqual(
			parties.untrusted_owners({"Buyer@Example.com", "deleted@example.com", "selfservice@example.com"}),
			{"buyer@example.com", "deleted@example.com", "selfservice@example.com"},
		)

	def test_the_reverse_lookup_follows_the_same_rule(self):
		self.assertEqual(parties.granted_users("CUST-1"), ["buyer@example.com"])
		self.assertEqual(parties.granted_users("CUST-ACME"), [])  # bound, no grant
		self.assertEqual(parties.granted_users("CUST-VICTIM"), [])  # granted, self-made
		self.assertEqual(parties.granted_users("CUST-3"), [])  # granted, moved to someone else
		self.assertEqual(parties.granted_users(""), [])

	def test_every_resolver_goes_through_the_rule(self):
		api = ast.unparse(_functions("stripe_payments/core/api.py")["get_portal_customers"])
		self.assertIn("linked(contacts_for_user(user))", api)
		visits = ast.unparse(_functions("sapphire_maintenance/permissions.py")["_customers_for_user"])
		self.assertIn("linked(contacts_for_user(user))", visits)
		for rel in (
			"training/doctype/training_assignment/training_assignment.py",
			"training/doctype/training_completion/training_completion.py",
		):
			with self.subTest(rel=rel):
				self.assertIn("contacts_for_user(user)", ast.unparse(_functions(rel)["_customer_for_user"]))
		self.assertIn(
			"granted_users(customer)",
			ast.unparse(_functions("training/portal.py")["portal_users_for_customer"]),
		)
		self.assertIn(
			"granted_users(customer)", ast.unparse(_functions("training/gamification.py")["_customer_users"])
		)


class TestNoBindingWithoutAGrant(unittest.TestCase):
	"""Rule 3: frappe's set_user binds a blank user to the User with that email; that is undone."""

	def setUp(self):
		frappe_stub.reset()
		frappe_stub.state.users = dict(USERS)
		frappe_stub.session = types.SimpleNamespace(user="staff@sapphirefountains.com")

	def test_a_new_binding_to_a_portal_account_without_a_grant_is_undone(self):
		doc = Doc(name="C-ACME", user="buyer@example.com", before=Doc(user=None))
		parties.keep_portal_binding_explicit(doc)
		self.assertIsNone(doc.user)
		self.assertEqual(len(frappe_stub.state.msgs), 1)
		new = Doc(name=None, user="buyer@example.com", new=True)
		parties.keep_portal_binding_explicit(new)
		self.assertIsNone(new.user)

	def test_a_granted_binding_stays(self):
		frappe_stub.state.exists = lambda doctype, filters: (
			doctype == "Portal Access Grant" and filters == {"contact": "C-OWN", "user": "buyer@example.com"}
		)
		doc = Doc(name="C-OWN", user="buyer@example.com", before=Doc(user=None))
		parties.keep_portal_binding_explicit(doc)
		self.assertEqual(doc.user, "buyer@example.com")

	def test_the_grant_functions_own_save_and_old_bindings_and_staff_stay(self):
		doc = Doc(name="C-OWN", user="buyer@example.com", before=Doc(user=None))
		doc.flags.portal_access_grant = True
		parties.keep_portal_binding_explicit(doc)
		self.assertEqual(doc.user, "buyer@example.com")
		old = Doc(name="C-MAIL", user="buyer@example.com", before=Doc(user="buyer@example.com"))
		parties.keep_portal_binding_explicit(old)
		self.assertEqual(old.user, "buyer@example.com")
		staff = Doc(name="C-STAFF", user="staff@sapphirefountains.com", before=Doc(user=None))
		parties.keep_portal_binding_explicit(staff)
		self.assertEqual(staff.user, "staff@sapphirefountains.com")


class TestOnlyManagersRenameAccounts(unittest.TestCase):
	"""Rule 4: a portal account holds a write share on its own User and could rename itself."""

	def setUp(self):
		frappe_stub.reset()

	def test_a_portal_account_cannot_rename_itself(self):
		frappe_stub.session = types.SimpleNamespace(user="buyer@example.com")
		frappe_stub.state.roles = ["Customer"]
		with self.assertRaises(PermissionError):
			parties.refuse_user_rename(
				Doc(name="buyer@example.com"), "before_rename", "buyer@example.com", "x@y.com", False
			)

	def test_staff_without_system_manager_cannot_either(self):
		frappe_stub.session = types.SimpleNamespace(user="staff@sapphirefountains.com")
		frappe_stub.state.roles = ["Sales Manager", "Accounts Manager"]
		with self.assertRaises(PermissionError):
			parties.refuse_user_rename(Doc(name="a@b.com"), "before_rename", "a@b.com", "c@d.com", False)

	def test_a_system_manager_and_administrator_can(self):
		frappe_stub.session = types.SimpleNamespace(user="it@sapphirefountains.com")
		frappe_stub.state.roles = ["System Manager"]
		self.assertIsNone(
			parties.refuse_user_rename(Doc(name="a@b.com"), "before_rename", "a@b.com", "c@d.com", False)
		)
		frappe_stub.session = types.SimpleNamespace(user="Administrator")
		frappe_stub.state.roles = []
		self.assertIsNone(
			parties.refuse_user_rename(Doc(name="a@b.com"), "before_rename", "a@b.com", "c@d.com", False)
		)


class GrantContact(Dict):
	def save(self):
		frappe_stub.state.saved.append(("Contact", self.name, self.user, self.flags.portal_access_grant))


class GrantUser(Dict):
	def append(self, field, row):
		self.setdefault(field, []).append(Dict(row))

	def save(self):
		frappe_stub.state.saved.append(("User", self.name, sorted(r.role for r in self.roles)))


class TestTheOneGrantFunction(unittest.TestCase):
	"""Every way an account gets access writes a Portal Access Grant on exactly one Contact."""

	def setUp(self):
		frappe_stub.reset()
		frappe_stub.session = types.SimpleNamespace(user="staff@sapphirefountains.com")
		frappe_stub.state.users = {"staff@sapphirefountains.com": {"user_type": "System User", "enabled": 1}}
		self.contact = GrantContact(
			name="C-1",
			first_name="Pat",
			last_name="Lee",
			email_id="Pat@Example.com",
			owner="staff@sapphirefountains.com",
			user=None,
			links=[Dict(link_doctype="Customer", link_name="CUST-1")],
		)
		self.contact["flags"] = types.SimpleNamespace(ignore_permissions=False, portal_access_grant=False)
		frappe_stub.state.docs[("Contact", "C-1")] = self.contact
		frappe_stub.state.get_all = lambda doctype, **kw: (
			_users_get_all(kw["filters"]) if doctype == "User" else []
		)

	def test_a_new_account_gets_a_grant_then_the_binding(self):
		self.assertEqual(access.grant_portal_access("C-1", "Invite"), "pat@example.com")
		user, grant = frappe_stub.state.inserted
		self.assertEqual(user["doctype"], "User")
		self.assertEqual(user["user_type"], "Website User")
		self.assertEqual(user["send_welcome_email"], 0)
		self.assertEqual(user["roles"], [{"role": "Customer"}])
		self.assertEqual(grant["doctype"], "Portal Access Grant")
		self.assertEqual(
			(grant["contact"], grant["user"], grant["source"]), ("C-1", "pat@example.com", "Invite")
		)
		self.assertEqual(grant["granted_by"], "staff@sapphirefountains.com")
		self.assertTrue(grant["ignore_permissions"])
		# The binding is saved after the grant row, flagged so the binding guard keeps it.
		self.assertEqual(frappe_stub.state.saved, [("Contact", "C-1", "pat@example.com", True)])

	def test_an_existing_account_is_reused_and_gets_the_roles_its_links_need(self):
		frappe_stub.state.users["pat@example.com"] = {"user_type": "Website User", "enabled": 1}
		frappe_stub.state.docs[("User", "pat@example.com")] = GrantUser(
			name="pat@example.com",
			roles=[Dict(role="Customer")],
			flags=types.SimpleNamespace(ignore_permissions=False),
		)
		self.contact.links.append(Dict(link_doctype="Supplier", link_name="SUP-1"))
		self.assertEqual(access.grant_portal_access("C-1", "Rental Invite"), "pat@example.com")
		self.assertIn(("User", "pat@example.com", ["Customer", "Supplier"]), frappe_stub.state.saved)

	def test_an_existing_grant_is_not_written_twice(self):
		frappe_stub.state.exists = lambda doctype, filters: doctype == "Portal Access Grant"
		self.contact.user = "pat@example.com"
		frappe_stub.state.users["pat@example.com"] = {"user_type": "Website User", "enabled": 1}
		frappe_stub.state.docs[("User", "pat@example.com")] = GrantUser(
			name="pat@example.com", roles=[Dict(role="Customer")]
		)
		access.grant_portal_access("C-1", "Invite")
		self.assertEqual(frappe_stub.state.inserted, [])
		self.assertEqual(frappe_stub.state.saved, [])

	def test_refusals_make_nothing(self):
		cases = {
			"staff": lambda: frappe_stub.state.users.update(
				{"pat@example.com": {"user_type": "System User", "enabled": 1}}
			),
			"disabled": lambda: frappe_stub.state.users.update(
				{"pat@example.com": {"user_type": "Website User", "enabled": 0}}
			),
			"other account": lambda: self.contact.update(user="someone@else.com"),
			"no email": lambda: self.contact.update(email_id=""),
			"portal-made contact": lambda: self.contact.update(owner="buyer@example.com"),
		}
		for label, arrange in cases.items():
			with self.subTest(label=label):
				self.setUp()
				arrange()
				self.assertIsNone(access.grant_portal_access("C-1", "Invite"))
				self.assertEqual(frappe_stub.state.inserted, [])
				self.assertEqual(frappe_stub.state.saved, [])

	def test_only_the_known_sources(self):
		with self.assertRaises(Thrown):
			access.grant_portal_access("C-1", "Somewhere")

	def test_contact_for_never_uses_another_customers_contact(self):
		def get_all(doctype, **kw):
			if doctype == "Contact Email":
				return ["C-OTHER"]  # the address is on another customer's Contact
			if doctype == "Dynamic Link":
				return []  # ...which is not linked to this customer
			return []

		frappe_stub.state.get_all = get_all
		name = access.contact_for("CUST-1", "pat@example.com", "Pat Lee")
		(made,) = frappe_stub.state.inserted
		self.assertEqual(made["doctype"], "Contact")
		self.assertEqual(made["links"], [{"link_doctype": "Customer", "link_name": "CUST-1"}])
		self.assertEqual(name, made["name"])

	def test_contact_for_reuses_this_customers_contact(self):
		frappe_stub.state.get_all = lambda doctype, **kw: ["C-1"]
		self.assertEqual(access.contact_for("CUST-1", "pat@example.com"), "C-1")
		self.assertEqual(frappe_stub.state.inserted, [])

	def test_ensure_portal_user_is_contact_for_then_the_grant(self):
		calls = []
		real = (access.contact_for, access.grant_portal_access)
		access.contact_for = (
			lambda customer, email, full_name=None: calls.append(("contact_for", customer, email)) or "C-9"
		)
		access.grant_portal_access = (
			lambda contact, source: calls.append(("grant", contact, source)) or "x@y.com"
		)
		try:
			self.assertEqual(portal_login.ensure_portal_user("CUST-1", "X@Y.com", "X Y"), "x@y.com")
			self.assertEqual(
				calls, [("contact_for", "CUST-1", "x@y.com"), ("grant", "C-9", "Events Agreement")]
			)
			calls.clear()
			frappe_stub.state.users["boss@sapphirefountains.com"] = {"user_type": "System User", "enabled": 1}
			self.assertIsNone(portal_login.ensure_portal_user("CUST-1", "boss@sapphirefountains.com"))
			self.assertEqual(calls, [])  # a staff address: nothing is made, not even a Contact
		finally:
			access.contact_for, access.grant_portal_access = real


class TestEveryAccountComesFromTheGrant(unittest.TestCase):
	"""No other code makes a portal account or reads a Contact's user to find a party."""

	QUERIES = {
		"get_all",
		"get_list",
		"get_value",
		"get_values",
		"exists",
		"count",
		"get_doc",
		"get_cached_value",
	}

	#: The rule itself may read anything.
	RULE = "portals/parties.py"

	#: The only other calls allowed to read a Contact's user or find Contacts by address, each exactly,
	#: with its reason. A new call, even in one of these files, fails until it is reviewed here.
	ALLOWED_CALLS = {
		(
			"portals/access.py",
			"frappe.get_all('Contact Email', filters={'email_id': email, 'parenttype': 'Contact'}, pluck='parent')",
		): "contact_for finds this customer's own Contact by address, before a grant",
		(
			"portals/invite.py",
			"frappe.get_all('Contact Email', filters={'email_id': email, 'parenttype': 'Contact'}, pluck='parent')",
		): "refuses an email that sits on two Contacts; grants nothing",
		(
			"training/portal.py",
			"frappe.db.get_value('Contact', contact, 'user')",
		): "revoke_portal_access reads a Contact's user to take a role away; grants nothing",
	}

	def _calls(self):
		for path in sorted(APP.rglob("*.py")):
			rel = path.relative_to(APP).as_posix()
			if rel.startswith(("tests/", "patches/")):
				continue
			tree = ast.parse(path.read_text(encoding="utf-8"))
			for node in ast.walk(tree):
				if not isinstance(node, ast.Call) or not node.args:
					continue
				name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
				first = node.args[0]
				if (
					name in self.QUERIES
					and isinstance(first, ast.Constant)
					and first.value in ("Contact", "Contact Email")
				):
					yield rel, first.value, ast.unparse(node)

	def test_no_other_code_reads_contact_user_or_finds_contacts_by_email(self):
		offenders = []
		for rel, doctype, call in self._calls():
			if rel == self.RULE or (rel, call) in self.ALLOWED_CALLS:
				continue
			if doctype == "Contact" and re.search(r"'user'", call):
				offenders.append(f"{rel}: {call[:120]}")
			if doctype == "Contact Email" and re.search(r"'email_id'\s*:", call):
				offenders.append(f"{rel}: {call[:120]}")
		self.assertEqual(offenders, [])

	def test_the_scan_sees_the_shapes_the_review_named(self):
		samples = [
			'frappe.db.exists("Contact", {"user": u})',
			'frappe.get_all("Contact", filters={"user": u}, pluck="name")',
			'frappe.db.get_value("Contact", {"user": u}, "name")',
			'frappe.get_all("Contact Email", filters={"email_id": u}, pluck="parent")',
			'frappe.get_all("Contact", filters={"name": ["in", c]}, pluck="user")',
		]
		for sample in samples:
			call = ast.parse(sample).body[0].value
			text = ast.unparse(call)
			with self.subTest(sample=sample):
				self.assertTrue(re.search(r"'user'", text) or re.search(r"'email_id'\s*:", text))

	def test_no_raw_sql_or_query_builder_reads_contact_user(self):
		offenders = []
		for path in sorted(APP.rglob("*.py")):
			rel = path.relative_to(APP).as_posix()
			if rel.startswith(("tests/", "patches/")) or rel == self.RULE:
				continue
			text = path.read_text(encoding="utf-8")
			for node in ast.walk(ast.parse(text)):
				if isinstance(node, ast.Constant) and isinstance(node.value, str):
					value = node.value
					if re.search(r"tabContact(?! Email| Phone)", value) and re.search(r"\buser\b", value):
						offenders.append(f"{rel}: SQL")
			if re.search(r"""DocType\(\s*["']Contact["']\s*\)""", text) and re.search(r"\.user\b", text):
				offenders.append(f"{rel}: query builder")
		self.assertEqual(offenders, [])

	def test_only_the_grant_makes_a_website_user(self):
		offenders = []
		for path in sorted(APP.rglob("*.py")):
			rel = path.relative_to(APP).as_posix()
			if rel.startswith(("tests/", "patches/")) or rel == "portals/access.py":
				continue
			text = path.read_text(encoding="utf-8")
			if re.search(r"""["']user_type["']\s*:\s*["']Website User["']""", text):
				offenders.append(rel)
		self.assertEqual(offenders, [])

	def test_the_account_makers_call_the_grant(self):
		self.assertIn(
			"grant_portal_access(contact, 'Rental Invite')",
			ast.unparse(_functions("asset_management/rental_portal.py")["invite_to_portal"]),
		)
		self.assertIn(
			"source='Events Agreement'",
			ast.unparse(_functions("asset_management/rental_portal.py")["open_portal_for_signer"]),
		)
		self.assertIn(
			"grant_portal_access(details.contact, 'Invite')",
			ast.unparse(_functions("portals/invite.py")["invite_contact"]),
		)
		self.assertIn(
			"grant_portal_access(doc.name, 'Training')",
			ast.unparse(_functions("training/portal.py")["grant_portal_access"]),
		)
		ensure = ast.unparse(_functions("portal_login.py")["ensure_portal_user"])
		self.assertIn("access.contact_for(customer, email, full_name)", ensure)
		self.assertIn("access.grant_portal_access(contact, source)", ensure)

	def test_the_grant_doctype_is_written_by_code_only(self):
		doc = json.loads(
			(APP / "portals" / "doctype" / "portal_access_grant" / "portal_access_grant.json").read_text(
				encoding="utf-8"
			)
		)
		self.assertEqual(doc["module"], "Portals")
		self.assertTrue(all(not p.get("create") and not p.get("write") for p in doc["permissions"]))
		self.assertNotIn("All", {p["role"] for p in doc["permissions"]})
		fields = {f["fieldname"]: f for f in doc["fields"]}
		self.assertTrue(fields["contact"]["search_index"] and fields["user"]["search_index"])


class TestErpnextsPortalUserDoor(unittest.TestCase):
	"""ERPNext's stock pages read Customer/Supplier portal_users; no new row is allowed."""

	def setUp(self):
		frappe_stub.reset()

	def test_a_new_row_is_refused(self):
		before = Doc(portal_users=[Dict(user="a@example.com")])
		doc = Doc(portal_users=[Dict(user="a@example.com"), Dict(user="b@example.com")], before=before)
		with self.assertRaises(Thrown):
			parties.refuse_new_portal_users(doc)
		with self.assertRaises(Thrown):
			parties.refuse_new_portal_users(Doc(portal_users=[Dict(user="b@example.com")], new=True))

	def test_keeping_or_removing_rows_is_fine(self):
		before = Doc(portal_users=[Dict(user="A@example.com"), Dict(user="b@example.com")])
		parties.refuse_new_portal_users(Doc(portal_users=[Dict(user="a@example.com")], before=before))
		parties.refuse_new_portal_users(Doc(portal_users=[], before=before))
		parties.refuse_new_portal_users(Doc(new=True))


class TestInviteSafetyChecks(unittest.TestCase):
	def setUp(self):
		frappe_stub.reset()
		frappe_stub.session = types.SimpleNamespace(user="sales@sapphirefountains.com")
		frappe_stub.state.roles = ["Sales Manager"]
		frappe_stub.state.users = dict(USERS)
		frappe_stub.state.singles[("Portal Access Settings", "invitations_open")] = 1
		self.contact = Contact(
			name="CONT-1",
			first_name="Pat",
			email_id="pat@example.com",
			owner="staff@sapphirefountains.com",
			user=None,
			links=[Dict(link_doctype="Customer", link_name="CUST-1")],
		)
		frappe_stub.state.docs[("Contact", "CONT-1")] = self.contact

		def get_all(doctype, **kwargs):
			filters = kwargs.get("filters") or {}
			if doctype == "Contact Email":
				return ["CONT-1"]
			if doctype == "User":
				return _users_get_all(filters)
			if doctype == "Portal Access Grant":
				return ["CONT-OTHER"]
			if doctype == "Contact":
				return [Dict(name="CONT-OTHER", owner="staff@sapphirefountains.com")]
			if doctype == "Dynamic Link":
				return ["CUST-2"]
			return []

		frappe_stub.state.get_all = get_all

	def test_erpnexts_own_door_must_be_shut(self):
		frappe_stub.state.counts = {"Portal User": 1}
		self.assertIn("Portal Users table has rows", invite.check_invite("CONT-1")[0])
		frappe_stub.state.counts = {"Payment Gateway Account": 1}
		frappe_stub.state.tables = {"Payment Gateway Account"}
		self.assertIn("Payment Gateway Account", invite.check_invite("CONT-1")[0])
		frappe_stub.state.counts = {"Portal User": RuntimeError("db gone")}
		self.assertIn("could not run", invite.check_invite("CONT-1")[0])

	def test_a_contact_staff_did_not_make_cannot_be_invited(self):
		for owner in ("buyer@example.com", "selfservice@example.com", "deleted@example.com"):
			self.contact.owner = owner
			with self.subTest(owner=owner):
				self.assertIn("wasn't made by staff", invite.check_invite("CONT-1")[0])

	def test_an_existing_account_lists_every_customer_it_will_see(self):
		frappe_stub.state.users["pat@example.com"] = {"user_type": "Website User", "enabled": 1}
		problem, details = invite.check_invite("CONT-1")
		self.assertEqual(problem, "")
		self.assertEqual(details.customer_names, ["Fountain Co", "Plaza Co"])
		self.assertEqual(details.customers, ["CUST-1"])


class TestSmallerReviewItems(unittest.TestCase):
	def setUp(self):
		frappe_stub.reset()
		frappe_stub.state.users = dict(USERS)

	def test_a_keyed_printview_link_opens_for_a_signed_in_portal_account(self):
		frappe_stub.session = types.SimpleNamespace(user="buyer@example.com")
		frappe_stub.form_dict = {"key": "abc123", "doctype": "Sales Invoice"}
		self.assertFalse(route_guard.StockPortalRouteGuard("printview").can_render())
		frappe_stub.form_dict = {"doctype": "Sales Invoice"}
		self.assertTrue(route_guard.StockPortalRouteGuard("printview").can_render())
		frappe_stub.form_dict = {"key": "abc123"}
		self.assertTrue(route_guard.StockPortalRouteGuard("Sales Order").can_render())  # only printview

	def test_the_card_charge_checks_the_history_rule_again(self):
		confirm = ast.unparse(_functions("stripe_payments/core/api.py")["portal_confirm_card_payment"])
		self.assertIn("_portal_shows(invoice, customers)", confirm)


if __name__ == "__main__":
	unittest.main()
