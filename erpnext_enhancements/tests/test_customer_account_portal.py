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
		)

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
				return Dict(name=name, **row) if row else None
			if doctype == "Customer":
				return {"CUST-1": "Fountain Co", "CUST-2": "Plaza Co"}.get(name)
			return None

		def table_exists(self, doctype):
			return doctype in frappe.state.tables

		def has_column(self, doctype, column):
			return (doctype, column) in frappe.state.columns

	class Cache:
		def delete_key(self, key):
			frappe.state.cache_deleted.append(key)

	def has_permission(doctype, ptype="read", doc=None, throw=False, **kw):
		if not frappe.state.has_permission and throw:
			raise PermissionError("no write")
		return frappe.state.has_permission

	def get_doc(doctype, name=None):
		return frappe.state.docs[(doctype, name)]

	def log_error(title=None, message=None, **kw):
		frappe.state.logged.append(title)

	frappe.throw = throw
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
	utils.strip_html_tags = lambda text: re.sub(r"<[^>]*>", "", text or "")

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

	# portal_login and email_style are real modules with their own suites; invite.py reaches them
	# only inside invite_contact, so light stand-ins keep this suite on its own stub.
	portal_login = types.ModuleType("erpnext_enhancements.portal_login")

	def ensure_portal_user(customer, email, full_name=None, party_type="Customer"):
		frappe.state.calls.append(("ensure_portal_user", customer, email, full_name, party_type))
		return frappe.state.get("ensured_user", email)

	portal_login.ensure_portal_user = ensure_portal_user
	email_style = types.ModuleType("erpnext_enhancements.email_style")
	email_style.render = lambda template, context=None, **kw: {"template": template, "context": context, **kw}
	sys.modules["erpnext_enhancements.portal_login"] = portal_login
	sys.modules["erpnext_enhancements.email_style"] = email_style
	return frappe


def setUpModule():
	global frappe_stub, route_guard, setup, customer, invite
	frappe_stub = _install_stub()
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
		ensured = [c for c in frappe_stub.state.calls if c[0] == "ensure_portal_user"]
		self.assertEqual(
			ensured,
			[
				("ensure_portal_user", "CUST-1", "pat@example.com", "Pat Lee", "Customer"),
				("ensure_portal_user", "CUST-2", "pat@example.com", "Pat Lee", "Customer"),
			],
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
		self.assertEqual([c for c in frappe_stub.state.calls if c[0] == "ensure_portal_user"], [])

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


if __name__ == "__main__":
	unittest.main()
