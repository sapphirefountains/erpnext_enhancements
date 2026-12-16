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

	class DuplicateEntryError(Exception):
		pass

	frappe.DuplicateEntryError = DuplicateEntryError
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
					if not row:
						return None
					return name if fields == "name" else row.get(fields)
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
		# The two come first and in this order. A later renderer must not overlap them: the email
		# campaigns' NewsletterUnsubscribePost (v1.932.0) answers only a POST to an unsubscribe page.
		self.assertEqual(
			hooked[:2],
			[
				"erpnext_enhancements.setup.stock_web_forms.UnpublishedStockWebFormPage",
				"erpnext_enhancements.portals.route_guard.StockPortalRouteGuard",
			],
		)
		self.assertEqual(
			hooked[2:],
			["erpnext_enhancements.marketing.email_campaigns.newsletter_guard.NewsletterUnsubscribePost"],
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
		# The operations manager, 2026-12-01: projects stay off My account for now.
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

		def grant(contact, source, parties=None, email=None):
			frappe_stub.state.calls.append(("grant", contact, source, parties, email))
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
		cases.append(("not saved on this contact", self._problem()))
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
		# One call, on exactly this Contact: a grant per customer the confirmation listed, for this address.
		self.assertEqual(
			[c for c in frappe_stub.state.calls if c[0] == "grant"],
			[
				(
					"grant",
					"CONT-1",
					"Invite",
					[("Customer", "CUST-1"), ("Customer", "CUST-2")],
					"pat@example.com",
				)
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
	"""Rule 2: an account sees a party only through a grant for that party, bound, linked, staff-made."""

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
			# The invite: granted for CUST-1. Staff later linked it to CUST-LATER too: no grant for that.
			Dict(
				name="C-OWN",
				owner="staff@sapphirefountains.com",
				user="buyer@example.com",
				links=["CUST-1", "CUST-LATER"],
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
			# Granted for CUST-4, then staff unlinked CUST-4 from the Contact.
			Dict(name="C-UNLINKED", owner="staff@sapphirefountains.com", user="buyer@example.com", links=[]),
		]
		self.grants = [
			Dict(contact=c, user="buyer@example.com", party_type="Customer", party=party)
			for c, party in (
				("C-OWN", "CUST-1"),
				("C-SELF", "CUST-VICTIM"),
				("C-OLD", "CUST-2"),
				("C-GONE", "CUST-GONE"),
				("C-ESS", "CUST-ESS"),
				("C-MOVED", "CUST-3"),
				("C-UNLINKED", "CUST-4"),
			)
		]

		def get_all(doctype, **kwargs):
			filters = kwargs.get("filters") or {}
			if doctype == "Portal Access Grant":
				rows = [g for g in self.grants if g.party_type == filters.get("party_type", g.party_type)]
				if "user" in filters:
					rows = [g for g in rows if g.user == filters["user"]]
				if "party" in filters:
					rows = [g for g in rows if g.party == filters["party"]]
				return [Dict(g) for g in rows]
			if doctype == "Contact":
				rows = [c for c in self.contacts if c.name in filters["name"][1]]
				if "user" in filters:
					rows = [c for c in rows if c.user == filters["user"]]
				return [Dict(name=c.name, owner=c.owner, user=c.user) for c in rows]
			if doctype == "User":
				return _users_get_all(filters)
			if doctype == "Dynamic Link":
				parents = filters["parent"][1]
				rows = [
					Dict(parent=c.name, link_name=link)
					for c in self.contacts
					if c.name in parents
					for link in c.links
				]
				if "link_name" in filters:
					rows = [r for r in rows if r.link_name == filters["link_name"]]
				return rows
			return []

		frappe_stub.state.get_all = get_all

	def test_only_granted_bound_linked_staff_made_parties_count(self):
		self.assertEqual(set(parties.parties_for_user("buyer@example.com")), {"CUST-1", "CUST-2"})

	def test_the_data_entry_route_grants_nothing(self):
		self.assertNotIn("CUST-ACME", parties.parties_for_user("buyer@example.com"))

	def test_linking_a_granted_contact_to_one_more_customer_gives_nothing(self):
		self.assertNotIn("CUST-LATER", parties.parties_for_user("buyer@example.com"))

	def test_unlinking_takes_the_customer_away(self):
		self.assertNotIn("CUST-4", parties.parties_for_user("buyer@example.com"))

	def test_no_grant_no_access(self):
		self.grants = []
		self.assertEqual(parties.parties_for_user("buyer@example.com"), [])

	def test_a_supplier_grant_is_not_a_customer(self):
		self.grants = [Dict(contact="C-OWN", user="buyer@example.com", party_type="Supplier", party="CUST-1")]
		self.assertEqual(parties.parties_for_user("buyer@example.com"), [])

	def test_guest_and_administrator_have_no_parties(self):
		for user in ("Guest", "Administrator", "", None):
			with self.subTest(user=user):
				self.assertEqual(parties.parties_for_user(user), [])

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
		self.assertEqual(parties.granted_users("CUST-4"), [])  # granted, unlinked
		self.assertEqual(parties.granted_users("CUST-LATER"), [])  # linked later, never granted
		self.assertEqual(parties.granted_users(""), [])

	def test_every_resolver_goes_through_the_rule(self):
		api = ast.unparse(_functions("stripe_payments/core/api.py")["get_portal_customers"])
		self.assertIn("parties_for_user(user)", api)
		visits = ast.unparse(_functions("sapphire_maintenance/permissions.py")["_customers_for_user"])
		self.assertIn("parties_for_user(user)", visits)
		for rel in (
			"training/doctype/training_assignment/training_assignment.py",
			"training/doctype/training_completion/training_completion.py",
		):
			with self.subTest(rel=rel):
				self.assertIn("parties_for_user(user)", ast.unparse(_functions(rel)["_customer_for_user"]))
		self.assertIn(
			"granted_users(customer)",
			ast.unparse(_functions("training/portal.py")["portal_users_for_customer"]),
		)
		self.assertIn(
			"granted_users(customer)", ast.unparse(_functions("training/gamification.py")["_customer_users"])
		)

	def test_staff_are_told_a_new_link_gives_no_access(self):
		frappe_stub.session = types.SimpleNamespace(user="staff@sapphirefountains.com")
		frappe_stub.state.exists = lambda doctype, filters: doctype == "Portal Access Grant"
		before = Doc(links=[Dict(link_doctype="Customer", link_name="CUST-1")])
		doc = Doc(
			name="C-OWN",
			user="buyer@example.com",
			links=[
				Dict(link_doctype="Customer", link_name="CUST-1"),
				Dict(link_doctype="Customer", link_name="CUST-9"),
			],
			before=before,
		)
		parties.warn_granted_link_change(doc)
		(message,) = frappe_stub.state.msgs
		self.assertIn("CUST-9", message)
		self.assertIn("Invite to customer portal", message)
		frappe_stub.state.msgs.clear()
		# A new Supplier link names the supplier invite, which is the only thing that grants one (S1).
		doc.links = [
			Dict(link_doctype="Customer", link_name="CUST-1"),
			Dict(link_doctype="Supplier", link_name="SUP-3"),
		]
		parties.warn_granted_link_change(doc)
		(message,) = frappe_stub.state.msgs
		self.assertIn("SUP-3", message)
		self.assertIn("Invite to supplier portal", message)
		frappe_stub.state.msgs.clear()
		doc.links.append(Dict(link_doctype="Customer", link_name="CUST-9"))
		parties.warn_granted_link_change(doc)
		(message,) = frappe_stub.state.msgs
		self.assertIn("Invite to portal", message)
		frappe_stub.state.msgs.clear()
		frappe_stub.state.exists = lambda doctype, filters: False  # no grant on this Contact: nothing to say
		parties.warn_granted_link_change(doc)
		self.assertEqual(frappe_stub.state.msgs, [])


class GrantContact(Dict):
	def save(self):
		frappe_stub.state.saved.append(
			("Contact", self.name, self.user, self.flags.portal_access_grant, self.load_no)
		)


class GrantUser(Dict):
	def append(self, field, row):
		self.setdefault(field, []).append(Dict(row))

	def save(self):
		frappe_stub.state.saved.append(("User", self.name, sorted(r.role for r in self.roles)))


class TestTheOneGrantFunction(unittest.TestCase):
	"""Every way an account gets access writes Portal Access Grants on exactly one Contact."""

	def setUp(self):
		frappe_stub.reset()
		frappe_stub.session = types.SimpleNamespace(user="staff@sapphirefountains.com")
		frappe_stub.state.users = {"staff@sapphirefountains.com": {"user_type": "System User", "enabled": 1}}
		self.loads = 0
		self.contact_values = dict(
			name="C-1",
			first_name="Pat",
			last_name="Lee",
			email_id="Pat@Example.com",
			owner="staff@sapphirefountains.com",
			user=None,
			links=[Dict(link_doctype="Customer", link_name="CUST-1")],
		)
		real_get_doc = frappe_stub.get_doc

		def get_doc(doctype, name=None):
			# A fresh copy on every load, numbered, so the test can see which copy was saved.
			if doctype == "Contact":
				self.loads += 1
				doc = GrantContact(load_no=self.loads, **self.contact_values)
				doc["flags"] = types.SimpleNamespace(ignore_permissions=False, portal_access_grant=False)
				return doc
			return real_get_doc(doctype, name)

		self._real_get_doc = real_get_doc
		frappe_stub.get_doc = get_doc
		frappe_stub.state.get_all = (
			lambda doctype, **kw: _users_get_all(kw["filters"]) if doctype == "User" else []
		)

	def tearDown(self):
		frappe_stub.get_doc = self._real_get_doc

	def test_a_new_account_gets_its_grants_then_the_binding_on_a_fresh_copy(self):
		self.assertEqual(access.grant_portal_access("C-1", "Invite"), "pat@example.com")
		user, grant = frappe_stub.state.inserted
		self.assertEqual(user["doctype"], "User")
		self.assertEqual(user["user_type"], "Website User")
		self.assertEqual(user["send_welcome_email"], 0)
		self.assertEqual(user["roles"], [{"role": "Customer"}])
		self.assertEqual(grant["doctype"], "Portal Access Grant")
		self.assertEqual(
			(grant["contact"], grant["user"], grant["party_type"], grant["party"], grant["source"]),
			("C-1", "pat@example.com", "Customer", "CUST-1", "Invite"),
		)
		self.assertEqual(grant["granted_by"], "staff@sapphirefountains.com")
		self.assertTrue(grant["ignore_permissions"])
		# Saved once, flagged, and on the copy loaded AFTER the User insert (a new User's after_insert,
		# ERPNext's update_contact, saves this Contact; saving the first copy fails check_if_latest).
		((kind, name, bound, flagged, load_no),) = frappe_stub.state.saved
		self.assertEqual((kind, name, bound, flagged), ("Contact", "C-1", "pat@example.com", True))
		self.assertEqual(load_no, 2)
		self.assertEqual(self.loads, 2)

	def test_only_the_named_parties_and_only_ones_the_contact_links(self):
		self.contact_values["links"] = [
			Dict(link_doctype="Customer", link_name="CUST-1"),
			Dict(link_doctype="Customer", link_name="CUST-2"),
		]
		access.grant_portal_access(
			"C-1", "Rental Invite", parties=[("Customer", "CUST-2"), ("Customer", "CUST-X")]
		)
		grants = [r for r in frappe_stub.state.inserted if r["doctype"] == "Portal Access Grant"]
		self.assertEqual([(g["party_type"], g["party"]) for g in grants], [("Customer", "CUST-2")])
		self.assertIsNone(
			access.grant_portal_access("C-1", "Rental Invite", parties=[("Customer", "CUST-X")])
		)

	def test_the_signer_path_needs_the_contacts_own_address(self):
		self.assertIsNone(access.grant_portal_access("C-1", "Events Agreement", email="someone@else.com"))
		self.assertEqual(frappe_stub.state.inserted, [])
		self.assertEqual(
			access.grant_portal_access("C-1", "Events Agreement", email="PAT@example.com"), "pat@example.com"
		)

	def test_the_older_custom_email_field_is_the_address_when_email_id_is_blank(self):
		self.contact_values.update(email_id="", custom_email="Old@Example.com")
		self.assertEqual(access.grant_portal_access("C-1", "Invite"), "old@example.com")

	def test_a_customer_source_never_grants_a_supplier_or_its_role(self):
		# The Contact links a Supplier too: a rental invite still grants the Customer only, and only the
		# Customer role, so it can never open the supplier portal (the review of #1539).
		frappe_stub.state.users["pat@example.com"] = {"user_type": "Website User", "enabled": 1}
		frappe_stub.state.docs[("User", "pat@example.com")] = GrantUser(
			name="pat@example.com", roles=[], flags=types.SimpleNamespace(ignore_permissions=False)
		)
		self.contact_values["links"].append(Dict(link_doctype="Supplier", link_name="SUP-1"))
		self.assertEqual(access.grant_portal_access("C-1", "Rental Invite"), "pat@example.com")
		grants = [r for r in frappe_stub.state.inserted if r["doctype"] == "Portal Access Grant"]
		self.assertEqual([(g["party_type"], g["party"]) for g in grants], [("Customer", "CUST-1")])
		self.assertIn(("User", "pat@example.com", ["Customer"]), frappe_stub.state.saved)
		self.assertIsNone(access.grant_portal_access("C-1", "Rental Invite", parties=[("Supplier", "SUP-1")]))

	def test_only_the_supplier_invite_grants_a_supplier(self):
		self.contact_values["links"] = [
			Dict(link_doctype="Customer", link_name="CUST-1"),
			Dict(link_doctype="Supplier", link_name="SUP-1"),
		]
		self.assertEqual(access.grant_portal_access("C-1", "Supplier Invite"), "pat@example.com")
		user = next(r for r in frappe_stub.state.inserted if r["doctype"] == "User")
		self.assertEqual(user["roles"], [{"role": "Supplier"}])
		grants = [r for r in frappe_stub.state.inserted if r["doctype"] == "Portal Access Grant"]
		self.assertEqual(
			[(g["party_type"], g["party"], g["source"]) for g in grants],
			[("Supplier", "SUP-1", "Supplier Invite")],
		)
		self.assertEqual(
			access.SOURCE_PARTY_TYPES,
			{
				"Invite": "Customer",
				"Rental Invite": "Customer",
				"Events Agreement": "Customer",
				"Training": "Customer",
				"Supplier Invite": "Supplier",
			},
		)

	def test_an_existing_grant_is_not_written_twice_and_a_race_is_harmless(self):
		frappe_stub.state.exists = lambda doctype, filters: doctype == "Portal Access Grant"
		self.contact_values["user"] = "pat@example.com"
		frappe_stub.state.users["pat@example.com"] = {"user_type": "Website User", "enabled": 1}
		frappe_stub.state.docs[("User", "pat@example.com")] = GrantUser(
			name="pat@example.com", roles=[Dict(role="Customer")]
		)
		access.grant_portal_access("C-1", "Invite")
		self.assertEqual(frappe_stub.state.inserted, [])
		self.assertEqual(frappe_stub.state.saved, [])

		# Two requests at once: the second insert hits the derived primary key and is ignored.
		frappe_stub.state.exists = lambda doctype, filters: False
		real = frappe_stub.get_doc

		def get_doc(doctype, name=None):
			doc = real(doctype, name)
			if isinstance(doctype, dict) and doctype.get("doctype") == "Portal Access Grant":
				doc.insert = lambda **kw: (_ for _ in ()).throw(frappe_stub.DuplicateEntryError("PAG-x"))
			return doc

		frappe_stub.get_doc = get_doc
		try:
			self.assertEqual(access.grant_portal_access("C-1", "Invite"), "pat@example.com")
		finally:
			frappe_stub.get_doc = real

	def test_the_grant_name_is_derived_from_the_four_values(self):
		from erpnext_enhancements.portals.doctype.portal_access_grant.portal_access_grant import grant_name

		one = grant_name("C-1", "pat@example.com", "Customer", "CUST-1")
		self.assertEqual(one, grant_name("c-1", "PAT@example.com", "Customer", "CUST-1"))
		self.assertNotEqual(one, grant_name("C-1", "pat@example.com", "Customer", "CUST-2"))
		self.assertRegex(one, r"^PAG-[0-9a-f]{20}$")

	def test_refusals_make_nothing(self):
		cases = {
			"staff": lambda: frappe_stub.state.users.update(
				{"pat@example.com": {"user_type": "System User", "enabled": 1}}
			),
			"disabled": lambda: frappe_stub.state.users.update(
				{"pat@example.com": {"user_type": "Website User", "enabled": 0}}
			),
			"other account": lambda: self.contact_values.update(user="someone@else.com"),
			"no email": lambda: self.contact_values.update(email_id=""),
			"portal-made contact": lambda: self.contact_values.update(owner="buyer@example.com"),
			"no party": lambda: self.contact_values.update(links=[]),
		}
		for label, arrange in cases.items():
			with self.subTest(label=label):
				self.tearDown()
				self.setUp()
				arrange()
				self.assertIsNone(access.grant_portal_access("C-1", "Invite"))
				self.assertEqual(frappe_stub.state.inserted, [])
				self.assertEqual(frappe_stub.state.saved, [])

	def test_only_the_known_sources(self):
		with self.assertRaises(Thrown):
			access.grant_portal_access("C-1", "Somewhere")


class TestTheContactForASignedAgreement(unittest.TestCase):
	"""contact_for: the Contact on this customer whose own address it is, else a new one."""

	def setUp(self):
		frappe_stub.reset()
		frappe_stub.state.columns = {("Contact", "custom_email")}
		self.contacts = {}
		self.links = {}
		self.emails = {}

		def get_all(doctype, **kw):
			filters = kw.get("filters") or {}
			if doctype == "Contact Email":
				return [n for n, emails in self.emails.items() if filters["email_id"] in emails]
			if doctype == "Contact" and "custom_email" in filters:
				return [
					n
					for n, c in self.contacts.items()
					if (c.get("custom_email") or "").lower() == filters["custom_email"]
				]
			if doctype == "Contact":
				return [Dict(name=n, **self.contacts[n]) for n in filters["name"][1]]
			if doctype == "Dynamic Link":
				return [p for p in filters["parent"][1] if filters["link_name"] in self.links.get(p, [])]
			return []

		frappe_stub.state.get_all = get_all

	def test_this_customers_contact_with_that_primary_address(self):
		self.contacts["C-1"] = dict(email_id="pat@example.com")
		self.emails["C-1"] = ["pat@example.com"]
		self.links["C-1"] = ["CUST-1"]
		self.assertEqual(access.contact_for("CUST-1", "Pat@Example.com"), "C-1")
		self.assertEqual(frappe_stub.state.inserted, [])

	def test_this_customers_contact_with_the_address_in_custom_email(self):
		self.contacts["C-2"] = dict(email_id="", custom_email="pat@example.com")
		self.links["C-2"] = ["CUST-1"]
		self.assertEqual(access.contact_for("CUST-1", "pat@example.com"), "C-2")

	def test_a_secondary_address_on_this_customers_contact_refuses(self):
		self.contacts["C-3"] = dict(email_id="boss@example.com")
		self.emails["C-3"] = ["boss@example.com", "pat@example.com"]
		self.links["C-3"] = ["CUST-1"]
		self.assertIsNone(access.contact_for("CUST-1", "pat@example.com"))
		self.assertEqual(frappe_stub.state.inserted, [])

	def test_another_customers_contact_is_never_used(self):
		self.contacts["C-OTHER"] = dict(email_id="pat@example.com")
		self.emails["C-OTHER"] = ["pat@example.com"]
		self.links["C-OTHER"] = ["CUST-OTHER"]
		name = access.contact_for("CUST-1", "pat@example.com", "Pat Lee")
		(made,) = frappe_stub.state.inserted
		self.assertEqual(made["links"], [{"link_doctype": "Customer", "link_name": "CUST-1"}])
		self.assertEqual(made["email_ids"], [{"email_id": "pat@example.com", "is_primary": 1}])
		self.assertEqual(name, made["name"])

	def test_ensure_portal_user_refuses_before_making_anything(self):
		calls = []
		real = (access.contact_for, access.grant_portal_access)
		access.contact_for = (
			lambda customer, email, full_name=None: calls.append(("contact_for", customer, email)) or "C-9"
		)
		access.grant_portal_access = lambda contact, source, parties=None, email=None: (
			calls.append(("grant", contact, source, parties, email)) or "x@y.com"
		)
		try:
			self.assertEqual(portal_login.ensure_portal_user("CUST-1", "X@Y.com", "X Y"), "x@y.com")
			self.assertEqual(
				calls,
				[
					("contact_for", "CUST-1", "x@y.com"),
					("grant", "C-9", "Events Agreement", [("Customer", "CUST-1")], "x@y.com"),
				],
			)
			for user_type, enabled in (("System User", 1), ("Website User", 0)):
				calls.clear()
				frappe_stub.state.users["old@example.com"] = {"user_type": user_type, "enabled": enabled}
				with self.subTest(user_type=user_type, enabled=enabled):
					self.assertIsNone(portal_login.ensure_portal_user("CUST-1", "old@example.com"))
					self.assertEqual(calls, [])  # nothing made, not even a Contact
		finally:
			access.contact_for, access.grant_portal_access = real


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


class TestEveryAccountComesFromTheGrant(unittest.TestCase):
	"""No other code makes a portal account, writes a grant, or reads a Contact's user to find a party."""

	QUERIES = {
		"get_all",
		"get_list",
		"get_value",
		"get_values",
		"exists",
		"count",
		"get_doc",
		"get_cached_value",
		"get_cached_doc",
	}

	#: The rule itself may read anything.
	RULE = "portals/parties.py"

	#: The only other calls allowed to read a Contact's user or find Contacts by address, each exactly,
	#: with its reason. A new call, even in one of these files, fails until it is reviewed here.
	ALLOWED_CALLS = {
		(
			"portals/access.py",
			"frappe.get_all('Contact Email', filters={'email_id': email, 'parenttype': 'Contact'}, pluck='parent')",
		): "contacts_with_email: who carries an address, for contact_for and the invite's duplicate check",
		(
			"training/portal.py",
			"frappe.db.get_value('Contact', contact, 'user')",
		): "revoke_portal_access reads a Contact's user to take a role away; grants nothing",
		(
			"claude_chat/gateway.py",
			"frappe.get_all('Contact Email', filters={'parenttype': 'Contact', 'email_id': c.RETIRED_GATEWAY_USER}, pluck='parent')",
		): "_repoint_contact (v1.898.1): the Contact on the Chat gateway's fixed old address, moved to its "
		"new one so frappe's create_contact makes no second Contact; never reads user or a party",
		(
			"claude_chat/gateway.py",
			"frappe.get_all('Contact Email', filters={'parenttype': 'Contact', 'email_id': c.GATEWAY_USER}, pluck='parent', limit=1)",
		): "_repoint_contact (v1.898.1): whether a Contact already has the gateway's fixed new address",
	}

	#: Files that may name the Portal Access Grant DocType: its writer, the rule, and the DocType itself.
	GRANT_FILES = {
		"portals/access.py",
		"portals/parties.py",
		"portals/doctype/portal_access_grant/portal_access_grant.py",
		"portals/doctype/portal_access_grant/__init__.py",
	}

	_parsed = None

	def _sources(self):
		"""Every app module outside tests/ and patches/, parsed once for the whole class."""
		if TestEveryAccountComesFromTheGrant._parsed is None:
			parsed = []
			for path in sorted(APP.rglob("*.py")):
				rel = path.relative_to(APP).as_posix()
				if rel.startswith(("tests/", "patches/")):
					continue
				text = path.read_text(encoding="utf-8")
				parsed.append((rel, text, ast.parse(text)))
			TestEveryAccountComesFromTheGrant._parsed = parsed
		return TestEveryAccountComesFromTheGrant._parsed

	@staticmethod
	def _doctype_arg(call):
		"""The doctype a query call names: its first argument or its ``doctype=`` keyword."""
		if call.args:
			first = call.args[0]
			if isinstance(first, ast.Dict):
				for key, value in zip(first.keys, first.values, strict=False):
					if isinstance(key, ast.Constant) and key.value == "doctype":
						return value
			return first
		for keyword in call.keywords:
			if keyword.arg == "doctype":
				return keyword.value
		return None

	def _calls(self):
		for rel, text, tree in self._sources():
			mentions_contact = bool(re.search(r"""["']Contact( Email)?["']""", text))
			# Module-level string constants (GRANT = "Portal Access Grant") resolve to their value.
			constants = {
				target.id: node.value.value
				for node in tree.body
				if isinstance(node, ast.Assign)
				and isinstance(node.value, ast.Constant)
				and isinstance(node.value.value, str)
				for target in node.targets
				if isinstance(target, ast.Name)
			}
			for node in ast.walk(tree):
				if not isinstance(node, ast.Call):
					continue
				name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
				if name not in self.QUERIES:
					continue
				doctype = self._doctype_arg(node)
				if isinstance(doctype, ast.Name) and doctype.id in constants:
					doctype = ast.Constant(constants[doctype.id])
				if isinstance(doctype, ast.Constant) and doctype.value in ("Contact", "Contact Email"):
					yield rel, doctype.value, ast.unparse(node)
				elif doctype is not None and not isinstance(doctype, ast.Constant) and mentions_contact:
					# A doctype held in a variable, in a file that names Contact: judged like Contact.
					yield rel, "Contact (variable)", ast.unparse(node)

	def _offends(self, doctype, call):
		if doctype.startswith("Contact") and doctype != "Contact Email" and re.search(r"'user'", call):
			return True
		return doctype == "Contact Email" and bool(re.search(r"'email_id'\s*:", call))

	def test_no_other_code_reads_contact_user_or_finds_contacts_by_email(self):
		offenders = [
			f"{rel}: {call[:120]}"
			for rel, doctype, call in self._calls()
			if rel != self.RULE and (rel, call) not in self.ALLOWED_CALLS and self._offends(doctype, call)
		]
		self.assertEqual(offenders, [])

	def test_every_allowed_call_still_exists(self):
		seen = {(rel, call) for rel, _doctype, call in self._calls()}
		self.assertEqual(set(self.ALLOWED_CALLS) - seen, set())

	def test_the_scan_sees_the_shapes_the_reviews_named(self):
		samples = [
			'frappe.db.exists("Contact", {"user": u})',
			'frappe.get_all("Contact", filters={"user": u}, pluck="name")',
			'frappe.get_all(doctype="Contact", filters={"user": u})',
			'frappe.db.get_value("Contact", {"user": u}, "name")',
			'frappe.get_all("Contact Email", filters={"email_id": u}, pluck="parent")',
			'frappe.get_all("Contact", filters={"name": ["in", c]}, pluck="user")',
			'frappe.get_all(kind, filters={"user": u})',
		]
		for sample in samples:
			call = ast.parse(sample).body[0].value
			doctype = self._doctype_arg(call)
			kind = doctype.value if isinstance(doctype, ast.Constant) else "Contact (variable)"
			with self.subTest(sample=sample):
				self.assertTrue(self._offends(kind, ast.unparse(call)))

	def test_no_raw_sql_or_query_builder_reads_contact_user(self):
		offenders = []
		for rel, text, tree in self._sources():
			if rel == self.RULE:
				continue
			for node in ast.walk(tree):
				if isinstance(node, ast.Constant) and isinstance(node.value, str):
					value = node.value
					if re.search(r"tabContact(?! Email| Phone)", value) and re.search(r"\buser\b", value):
						offenders.append(f"{rel}: SQL")
			if re.search(r"""DocType\(\s*["']Contact["']\s*\)""", text) and re.search(r"\.user\b", text):
				offenders.append(f"{rel}: query builder")
		self.assertEqual(offenders, [])

	def test_only_the_grant_function_writes_a_grant(self):
		offenders = []
		for rel, text, tree in self._sources():
			if rel in self.GRANT_FILES:
				continue
			docstrings = {
				id(node.body[0].value)
				for node in ast.walk(tree)
				if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
				and node.body
				and isinstance(node.body[0], ast.Expr)
				and isinstance(node.body[0].value, ast.Constant)
			}
			for node in ast.walk(tree):
				if (
					isinstance(node, ast.Constant)
					and isinstance(node.value, str)
					and "Portal Access Grant" in node.value
					and id(node) not in docstrings
				):
					offenders.append(f"{rel}: names the DocType")
				if isinstance(node, ast.Attribute) and node.attr == "GRANT":
					offenders.append(f"{rel}: uses a GRANT constant")
				if isinstance(node, ast.ImportFrom) and (node.module or "").endswith(
					("portals.access", "portals.parties")
				):
					if any(alias.name in ("GRANT", "_insert_grant") for alias in node.names):
						offenders.append(f"{rel}: imports the grant constant or writer")
		self.assertEqual(offenders, [])

	def test_only_the_grant_function_makes_a_website_user(self):
		offenders = []
		for rel, text, tree in self._sources():
			if rel == "portals/access.py":
				continue
			if re.search(r"""["']user_type["']\s*:\s*["']Website User["']""", text):
				offenders.append(f"{rel}: dict")
			for node in ast.walk(tree):
				if (
					isinstance(node, ast.Assign)
					and any(isinstance(t, ast.Attribute) and t.attr == "user_type" for t in node.targets)
					and isinstance(node.value, ast.Constant)
					and node.value.value == "Website User"
				):
					offenders.append(f"{rel}: attribute")
				if isinstance(node, ast.keyword) and node.arg == "user_type":
					if isinstance(node.value, ast.Constant) and node.value.value == "Website User":
						offenders.append(f"{rel}: keyword")
		self.assertEqual(offenders, [])

	def test_the_account_makers_call_the_grant(self):
		self.assertIn(
			"grant_portal_access(contact, 'Rental Invite', parties=[('Customer', doc.customer)])",
			ast.unparse(_functions("asset_management/rental_portal.py")["invite_to_portal"]),
		)
		self.assertIn(
			"source='Events Agreement'",
			ast.unparse(_functions("asset_management/rental_portal.py")["open_portal_for_signer"]),
		)
		self.assertIn(
			"grant_portal_access(details.contact, 'Invite', parties=[('Customer', c) for c in details.customers], email=details.email)",
			ast.unparse(_functions("portals/invite.py")["invite_contact"]),
		)
		self.assertIn(
			"grant_portal_access(doc.name, 'Training')",
			ast.unparse(_functions("training/portal.py")["grant_portal_access"]),
		)
		ensure = ast.unparse(_functions("portal_login.py")["ensure_portal_user"])
		self.assertIn("access.account_refusal(email)", ensure)
		self.assertLess(ensure.index("access.account_refusal(email)"), ensure.index("access.contact_for("))
		self.assertIn(
			"access.grant_portal_access(contact, source, parties=[('Customer', customer)], email=email)",
			ensure,
		)

	def test_the_contact_is_loaded_again_after_the_account_step(self):
		grant = ast.unparse(_functions("portals/access.py")["grant_portal_access"])
		loads = [m.start() for m in re.finditer(r"frappe\.get_doc\('Contact', contact", grant)]
		self.assertEqual(len(loads), 2)
		self.assertLess(grant.index("user.insert()"), loads[1])
		self.assertLess(loads[1], grant.index("contact.save()"))

	def test_the_grant_doctype_is_written_by_code_only(self):
		doc = json.loads(
			(APP / "portals" / "doctype" / "portal_access_grant" / "portal_access_grant.json").read_text(
				encoding="utf-8"
			)
		)
		self.assertEqual(doc["module"], "Portals")
		self.assertNotIn("autoname", doc)  # named by the controller, from the four values
		self.assertTrue(all(not p.get("create") and not p.get("write") for p in doc["permissions"]))
		self.assertNotIn("All", {p["role"] for p in doc["permissions"]})
		fields = {f["fieldname"]: f for f in doc["fields"]}
		for name in ("contact", "user", "party"):
			with self.subTest(field=name):
				self.assertTrue(fields[name]["search_index"])
		self.assertEqual(fields["party"]["fieldtype"], "Dynamic Link")
		self.assertEqual(fields["party_type"]["options"].split("\n"), ["Customer", "Supplier"])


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
				return [Dict(contact="CONT-OTHER", party="CUST-2")]
			if doctype == "Contact":
				return [Dict(name="CONT-OTHER", owner="staff@sapphirefountains.com")]
			if doctype == "Dynamic Link":
				return [Dict(parent="CONT-OTHER", link_name="CUST-2")]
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


class TestErpnextsStockReadDoor(unittest.TestCase):
	"""ERPNext's stock portal opens customer documents through has_website_permission; not to us."""

	def setUp(self):
		frappe_stub.reset()
		frappe_stub.state.users = dict(USERS)

	def test_portal_accounts_and_guests_are_refused_staff_are_not(self):
		for user, expected in (
			("buyer@example.com", False),
			("Guest", False),
			("selfservice@example.com", False),
			("staff@sapphirefountains.com", True),
			("Administrator", True),
		):
			with self.subTest(user=user):
				self.assertIs(
					parties.no_stock_website_read(Doc(doctype="Sales Invoice"), "read", user), expected
				)
		frappe_stub.session = types.SimpleNamespace(user="buyer@example.com")
		self.assertIs(parties.no_stock_website_read(Doc(doctype="Sales Order")), False)

	def test_the_hook_covers_the_four_customer_documents(self):
		tree = ast.parse(_read("hooks.py"))
		hooked = next(
			ast.literal_eval(node.value)
			for node in tree.body
			if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "has_website_permission"
		)
		for doctype in ("Sales Order", "Sales Invoice", "Quotation", "Delivery Note"):
			with self.subTest(doctype=doctype):
				self.assertEqual(
					hooked[doctype], "erpnext_enhancements.portals.parties.no_stock_website_read"
				)
		# The supplier's documents carry portals.stock_endpoints.deny_portal_accounts in the same dict
		# (S1); this function covers exactly the four customer documents.
		self.assertEqual(
			set(parties.STOCK_WEBSITE_READ),
			{d for d, path in hooked.items() if path.endswith(".no_stock_website_read")},
		)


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
