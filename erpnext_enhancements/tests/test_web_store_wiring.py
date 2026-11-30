"""The web store sync: the wiring around the rules (v1.848.0, commerce plan option A).

``test_web_store_rules.py`` holds the decisions. This suite holds the pieces that fail without a
word:

* the schema: every field the processing writes exists on Web Order, its statuses are the rules'
  statuses, every setting the code reads exists on Web Store Settings, the three credentials are
  Password fields, the sync ships switched off, and no Guest or All role can read either DocType;
* the Sales Order link: unique, no_copy and read-only, so a second Sales Order for one web order
  cannot be saved and an amended copy does not collide with its original;
* the Stripe Payment channel "Web Store" exists, with the DocType's ``modified`` moved forward so
  migrate takes it;
* the hooks: the hourly poll, the sweep and the custom field are registered;
* the webhook on a frappe stub: a delivery test answered without a signature, a switched-off sync
  answering "ignored", a bad or missing signature refused with 401, a good one recorded;
* ``orders.ingest``: a new row committed before its job is queued, a Done order turned refunded in
  the store flagged to Accounts, a row waiting for a person left alone;
* ``orders._process``: the Stripe Payment row is made before the invoice is submitted (autopay on
  submit would otherwise charge an enrolled buyer's saved card a second time), and nothing is
  created when the PaymentIntent does not check out;
* ``orders.build_sales_order``: every line at the paid price with ``price_list_rate`` equal to it,
  pricing rules off, the web order linked, the fulfillment carried, one Actual tax row.

Run: python -m unittest erpnext_enhancements.tests.test_web_store_wiring
"""

import ast
import copy
import importlib
import json
import re
import sys
import types
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
WS = APP / "web_store"
_STUBBED = ("frappe", "frappe.utils", "frappe.utils.synchronization", "frappe.model", "frappe.model.document")
_saved = {}


def _load(path):
	return json.loads(Path(path).read_text(encoding="utf-8"))


def _fields(path):
	return {f["fieldname"]: f for f in _load(path)["fields"]}


class _Dict(dict):
	"""frappe._dict: attribute reads and writes are dict keys."""

	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError as error:
			raise AttributeError(key) from error

	__setattr__ = dict.__setitem__


class FakeDoc(_Dict):
	"""Enough of a Document for the code under test: append, db_set, add_comment, insert."""

	def __init__(self, **values):
		super().__init__(**values)
		self.flags = types.SimpleNamespace()
		self.comments = []

	def __getattr__(self, key):
		if key.startswith("__"):
			raise AttributeError(key)
		return self.get(key)

	def __setattr__(self, key, value):
		if key in ("flags", "comments"):
			object.__setattr__(self, key, value)
		else:
			self[key] = value

	def append(self, table, row):
		self.setdefault(table, []).append(row)

	def db_set(self, values, value=None, **kwargs):
		if isinstance(values, dict):
			self.update(values)
		else:
			self[values] = value
		frappe_stub.calls.append(("db_set", dict(values) if isinstance(values, dict) else {values: value}))

	def add_comment(self, kind, text):
		self.comments.append(text)

	def insert(self, **kwargs):
		frappe_stub.calls.append(("insert", self.get("doctype")))
		return self


def setUpModule():
	for name in _STUBBED:
		_saved[name] = sys.modules.get(name)
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, *a, **k: text
	frappe._dict = _Dict
	frappe.calls = []
	frappe.session = types.SimpleNamespace(user="Guest")
	frappe.local = types.SimpleNamespace(response=_Dict())
	frappe.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})
	frappe.PermissionError = PermissionError
	frappe.log_error = lambda *a, **k: frappe.calls.append(("log_error", k.get("title")))
	frappe.get_traceback = lambda *a, **k: "Traceback"
	frappe.whitelist = lambda *a, **k: (lambda fn: fn) if not (a and callable(a[0])) else a[0]
	frappe.enqueue = lambda method, **kw: frappe.calls.append(("enqueue", kw.get("name"), kw.get("force")))
	frappe.set_user = lambda user: setattr(frappe.session, "user", user)
	frappe.defaults = types.SimpleNamespace(get_global_default=lambda key: "Sapphire Fountains")
	frappe.db = types.SimpleNamespace(
		commit=lambda: frappe.calls.append(("commit",)),
		rollback=lambda **k: frappe.calls.append(("rollback",)),
		savepoint=lambda *a, **k: None,
		get_value=lambda *a, **k: None,
		set_value=lambda *a, **k: frappe.calls.append(("set_value", a[1] if len(a) > 1 else None)),
		exists=lambda *a, **k: False,
		has_column=lambda doctype, column: True,
		get_single_value=lambda doctype, field: 0,
		sql=lambda *a, **k: [],
	)
	frappe.request = types.SimpleNamespace(get_data=lambda: b"")
	frappe.headers = {}
	frappe.get_request_header = lambda key, default=None: frappe.headers.get(key, default)
	frappe.new_doc = lambda doctype: FakeDoc(doctype=doctype)
	frappe.get_doc = lambda *a, **k: FakeDoc(
		**(a[0] if a and isinstance(a[0], dict) else {"doctype": a[0], "name": a[1]})
	)
	frappe.get_single = lambda doctype: FakeDoc(doctype=doctype)

	utils = types.ModuleType("frappe.utils")
	utils.cint = lambda v=0, *a, **k: int(float(v or 0))
	utils.flt = lambda v=0, *a, **k: float(v or 0)
	utils.nowdate = lambda: "2026-12-08"
	utils.now_datetime = lambda: "2026-12-08 10:20:00"
	utils.getdate = lambda v=None: str(v)[:10] if v else "2026-12-08"
	utils.add_days = lambda d, n: f"{d}+{n}d"
	utils.add_to_date = lambda *a, **k: "2026-12-08 10:00:00"
	utils.escape_html = lambda text: str(text).replace("<", "&lt;")
	sync = types.ModuleType("frappe.utils.synchronization")

	class _Lock:
		def __init__(self, *a, **k):
			pass

		def __enter__(self):
			return self

		def __exit__(self, *exc):
			return False

	sync.filelock = _Lock
	sync.LockTimeoutError = type("LockTimeoutError", (Exception,), {})
	utils.synchronization = sync
	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = object
	frappe.utils = utils
	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": utils,
			"frappe.utils.synchronization": sync,
			"frappe.model": model,
			"frappe.model.document": document,
		}
	)
	global frappe_stub, orders, webhook, rules
	frappe_stub = frappe
	for name in list(sys.modules):
		if name.startswith("erpnext_enhancements.web_store"):
			sys.modules.pop(name)
	rules = importlib.import_module("erpnext_enhancements.web_store.rules")
	orders = importlib.import_module("erpnext_enhancements.web_store.orders")
	webhook = importlib.import_module("erpnext_enhancements.web_store.webhook")


def tearDownModule():
	for name in list(sys.modules):
		if name.startswith("erpnext_enhancements.web_store"):
			sys.modules.pop(name)
	for name, module in _saved.items():
		if module is None:
			sys.modules.pop(name, None)
		else:
			sys.modules[name] = module


def _order():
	from erpnext_enhancements.tests.test_web_store_rules import ORDER

	return copy.deepcopy(ORDER)


# --- schema ------------------------------------------------------------------------------


class Schema(unittest.TestCase):
	order_fields = _fields(WS / "doctype" / "web_order" / "web_order.json")
	settings_fields = _fields(WS / "doctype" / "web_store_settings" / "web_store_settings.json")

	def test_every_field_the_processing_writes_exists(self):
		written = set()
		for name in ("orders.py", "api.py"):
			for node in ast.walk(ast.parse((WS / name).read_text(encoding="utf-8"))):
				if not isinstance(node, ast.Call):
					continue
				func = (
					node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
				)
				if func == "_set":
					written |= {kw.arg for kw in node.keywords if kw.arg}
				elif func == "db_set" and node.args and isinstance(node.args[0], ast.Dict):
					written |= {k.value for k in node.args[0].keys if isinstance(k, ast.Constant)}
		written |= set(rules.summary(_order())) | {"payload", "attempts", "last_error", "last_attempt_on"}
		self.assertTrue({"status", "customer", "sales_order", "payment_entry"} <= written)
		missing = sorted(written - set(self.order_fields))
		self.assertEqual(missing, [], f"Written by the sync but not on Web Order: {missing}")

	def test_statuses_are_the_rules_statuses(self):
		self.assertEqual(tuple(self.order_fields["status"]["options"].split("\n")), rules.STATUSES)
		self.assertEqual(self.order_fields["status"]["default"], rules.RECEIVED)

	def test_the_row_is_unique_per_store_order(self):
		self.assertEqual(self.order_fields["store_order_id"].get("unique"), 1)
		self.assertTrue(
			all(
				f.get("read_only")
				for k, f in self.order_fields.items()
				if f["fieldtype"] not in ("Section Break", "Column Break")
			)
		)

	def test_every_setting_the_code_reads_exists(self):
		source = "\n".join(p.read_text(encoding="utf-8") for p in WS.glob("*.py"))
		read = set(re.findall(r'settings\.get\("(\w+)"\)', source))
		read |= set(re.findall(r'get_secret\(settings, "(\w+)"\)', source))
		self.assertTrue({"enabled", "store_url", "shipping_item", "tax_account"} <= read)
		missing = sorted(read - set(self.settings_fields))
		self.assertEqual(missing, [], f"Read by the code but not on Web Store Settings: {missing}")

	def test_credentials_are_password_fields_and_the_sync_ships_off(self):
		for field in ("consumer_key", "consumer_secret", "webhook_secret"):
			self.assertEqual(self.settings_fields[field]["fieldtype"], "Password", field)
		self.assertEqual(self.settings_fields["enabled"]["default"], "0")

	def test_no_guest_or_all_role_and_only_system_manager_writes_settings(self):
		for name in ("web_order", "web_store_settings"):
			perms = _load(WS / "doctype" / name / f"{name}.json")["permissions"]
			roles = {p["role"] for p in perms}
			self.assertFalse(roles & {"Guest", "All", "Customer"}, name)
		settings_perms = _load(WS / "doctype" / "web_store_settings" / "web_store_settings.json")[
			"permissions"
		]
		self.assertEqual({p["role"] for p in settings_perms if p.get("write")}, {"System Manager"})

	def test_controllers_are_named_as_frappe_derives_them(self):
		for name, doctype in (("web_order", "Web Order"), ("web_store_settings", "Web Store Settings")):
			tree = ast.parse((WS / "doctype" / name / f"{name}.py").read_text(encoding="utf-8"))
			classes = {node.name for node in tree.body if isinstance(node, ast.ClassDef)}
			self.assertIn(doctype.replace(" ", "").replace("-", ""), classes)

	def test_module_is_registered(self):
		self.assertIn("Web Store", (APP / "modules.txt").read_text(encoding="utf-8").splitlines())
		self.assertEqual(_load(WS / "module_def" / "web_store.json")["module_name"], "Web Store")


class SalesOrderLink(unittest.TestCase):
	def test_unique_no_copy_read_only(self):
		tree = ast.parse((WS / "setup.py").read_text(encoding="utf-8"))
		node = next(n for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == "FIELDS")
		field = ast.literal_eval(node.value)["Sales Order"][0]
		self.assertEqual(field["fieldname"], "custom_web_order")
		self.assertEqual(field["options"], "Web Order")
		for flag in ("unique", "no_copy", "read_only"):
			self.assertEqual(field.get(flag), 1, flag)


class StripeChannel(unittest.TestCase):
	def test_web_store_channel_and_modified_moved(self):
		meta = _load(APP / "stripe_payments" / "doctype" / "stripe_payment" / "stripe_payment.json")
		channel = next(f for f in meta["fields"] if f["fieldname"] == "channel")
		self.assertIn("Web Store", channel["options"].split("\n"))
		self.assertGreaterEqual(meta["modified"], "2026-11-30")
		self.assertIn('"channel": "Web Store"', (WS / "orders.py").read_text(encoding="utf-8"))


class Hooks(unittest.TestCase):
	hooks = (APP / "hooks.py").read_text(encoding="utf-8")

	def test_registered(self):
		for target in (
			'"erpnext_enhancements.web_store.tasks.poll_orders"',
			'"erpnext_enhancements.web_store.tasks.redrive"',
			'"erpnext_enhancements.web_store.setup.create_web_store_custom_fields"',
		):
			self.assertEqual(self.hooks.count(target), 1, target)


# --- the webhook -------------------------------------------------------------------------


class Webhook(unittest.TestCase):
	def setUp(self):
		frappe_stub.calls.clear()
		frappe_stub.local.response = _Dict()
		frappe_stub.headers = {}
		self.ingested = []
		self.settings = FakeDoc(enabled=1)
		webhook.get_settings = lambda: self.settings
		webhook.is_enabled = lambda s=None: bool((s or self.settings).get("enabled"))
		utils = importlib.import_module("erpnext_enhancements.stripe_payments.core.utils")
		self._get_secret = utils.get_secret
		utils.get_secret = lambda settings, field: "s3cret" if field == "webhook_secret" else None
		self._ingest = orders.ingest
		orders.ingest = lambda store_order_id, source, store_status=None: self.ingested.append(
			(store_order_id, source, store_status)
		) or rules.web_order_name(store_order_id)

	def tearDown(self):
		importlib.import_module(
			"erpnext_enhancements.stripe_payments.core.utils"
		).get_secret = self._get_secret
		orders.ingest = self._ingest

	def deliver(self, body, signature=None, resource="order"):
		frappe_stub.request = types.SimpleNamespace(get_data=lambda: body)
		if signature is not None:
			frappe_stub.headers["X-WC-Webhook-Signature"] = signature
		frappe_stub.headers["X-WC-Webhook-Resource"] = resource
		return webhook.handle()

	def test_delivery_test_is_answered_without_a_signature(self):
		self.assertEqual(self.deliver(b"webhook_id=7")["status"], "ping")
		self.assertEqual(self.ingested, [])

	def test_switched_off_answers_ignored_not_an_error(self):
		self.settings.enabled = 0
		body = b'{"id": 4123, "status": "processing"}'
		out = self.deliver(body, rules.expected_signature("s3cret", body))
		self.assertEqual(out["status"], "ignored")
		self.assertNotIn("http_status_code", frappe_stub.local.response)
		self.assertEqual(self.ingested, [])

	def test_bad_or_missing_signature_is_refused(self):
		body = b'{"id": 4123}'
		for signature in (None, "", rules.expected_signature("wrong", body)):
			frappe_stub.headers = {}
			frappe_stub.local.response = _Dict()
			out = self.deliver(body, signature)
			self.assertEqual(out["status"], "error")
			self.assertEqual(frappe_stub.local.response.get("http_status_code"), 401)
		self.assertEqual(self.ingested, [])

	def test_good_signature_records_the_order(self):
		body = b'{"id": 4123, "status": "processing"}'
		out = self.deliver(body, rules.expected_signature("s3cret", body))
		self.assertEqual(out, {"status": "success", "web_order": "WOO-4123"})
		self.assertEqual(self.ingested, [(4123, "Webhook", "processing")])

	def test_an_order_not_worth_a_row_is_answered_ignored(self):
		orders.ingest = lambda store_order_id, source, store_status=None: None
		body = b'{"id": 4123, "status": "pending"}'
		out = self.deliver(body, rules.expected_signature("s3cret", body))
		self.assertEqual(out["status"], "ignored")
		self.assertNotIn("http_status_code", frappe_stub.local.response)

	def test_other_resources_are_ignored(self):
		body = b'{"id": 99}'
		out = self.deliver(body, rules.expected_signature("s3cret", body), resource="product")
		self.assertEqual(out["status"], "ignored")
		self.assertEqual(self.ingested, [])


# --- ingest ------------------------------------------------------------------------------


class Ingest(unittest.TestCase):
	def setUp(self):
		frappe_stub.calls.clear()
		self.notified = []
		self._notify = orders._notify
		orders._notify = lambda subject, content, name: self.notified.append(subject)

	def tearDown(self):
		orders._notify = self._notify

	def test_a_new_row_is_committed_before_its_job_is_queued(self):
		frappe_stub.db.get_value = lambda *a, **k: None
		self.assertEqual(orders.ingest(4123, source="Webhook", store_status="processing"), "WOO-4123")
		kinds = [c[0] for c in frappe_stub.calls]
		self.assertEqual(kinds, ["insert", "commit", "enqueue"])

	def test_a_duplicate_insert_is_the_same_row(self):
		frappe_stub.db.get_value = lambda *a, **k: None

		def raise_duplicate(**kwargs):
			raise frappe_stub.DuplicateEntryError()

		original = frappe_stub.get_doc
		frappe_stub.get_doc = lambda values: types.SimpleNamespace(insert=raise_duplicate)
		try:
			self.assertEqual(orders.ingest(4123, source="Poll", store_status="processing"), "WOO-4123")
		finally:
			frappe_stub.get_doc = original
		self.assertIn(("rollback",), frappe_stub.calls)
		self.assertEqual(frappe_stub.calls[-1][0], "enqueue")

	def test_done_order_refunded_in_the_store_is_flagged(self):
		frappe_stub.db.get_value = lambda *a, **k: _Dict(status=rules.DONE, store_status="processing")
		orders.ingest(4123, source="Webhook", store_status="refunded")
		self.assertTrue(self.notified and "refunded" in self.notified[0])
		self.assertFalse(any(c[0] == "enqueue" for c in frappe_stub.calls))

	def test_rows_waiting_for_a_person_are_left_alone(self):
		frappe_stub.db.get_value = lambda *a, **k: _Dict(status=rules.REVIEW, store_status="processing")
		orders.ingest(4123, source="Poll", store_status="processing")
		self.assertEqual(frappe_stub.calls, [])

	def test_an_error_row_is_queued_again(self):
		frappe_stub.db.get_value = lambda *a, **k: _Dict(
			status=rules.ERROR, store_status="processing", attempts=2
		)
		orders.ingest(4123, source="Poll", store_status="processing")
		self.assertEqual(frappe_stub.calls, [("enqueue", "WOO-4123", False)])

	def test_an_error_row_at_the_attempt_limit_waits_for_a_person(self):
		# The webhook and the hourly poll must not keep retrying it past the fifth failure, silently.
		for attempts in (rules.MAX_ATTEMPTS, rules.MAX_ATTEMPTS + 3):
			with self.subTest(attempts):
				frappe_stub.calls.clear()
				frappe_stub.db.get_value = lambda *a, n=attempts, **k: _Dict(
					status=rules.ERROR, store_status="processing", attempts=n
				)
				self.assertEqual(orders.ingest(4123, source="Poll", store_status="processing"), "WOO-4123")
				self.assertEqual(frappe_stub.calls, [])

	def test_an_abandoned_checkout_gets_no_row(self):
		frappe_stub.db.get_value = lambda *a, **k: None
		for status in ("pending", "failed", "cancelled", None):
			with self.subTest(status):
				self.assertIsNone(orders.ingest(4123, source="Webhook", store_status=status))
		self.assertEqual(frappe_stub.calls, [])

	def test_a_not_paid_row_is_queued_again_when_the_store_reports_it(self):
		# The declined-then-retried order: WooCommerce reuses the failed order, so its next change
		# must reach processing again.
		frappe_stub.db.get_value = lambda *a, **k: _Dict(status=rules.NOT_PAID, store_status="failed")
		orders.ingest(4123, source="Webhook", store_status="processing")
		self.assertEqual(frappe_stub.calls, [("enqueue", "WOO-4123", False)])

	def test_a_person_s_ignore_stays(self):
		frappe_stub.db.get_value = lambda *a, **k: _Dict(status=rules.IGNORED, store_status="processing")
		orders.ingest(4123, source="Webhook", store_status="processing")
		self.assertEqual(frappe_stub.calls, [])


# --- processing order --------------------------------------------------------------------


class ProcessSteps(unittest.TestCase):
	def setUp(self):
		frappe_stub.calls.clear()
		self.steps = []
		self.saved = {
			name: getattr(orders, name)
			for name in (
				"get_settings",
				"is_enabled",
				"_record_order",
				"_sellable_items",
				"_verify_payment",
				"_resolve_customer",
				"_ensure_sales_order",
				"_ensure_invoice",
				"_attach_payment_and_submit",
				"_needs_review",
				"_set",
			)
		}
		self.wo = FakeDoc(
			doctype="Web Order",
			name="WOO-4123",
			store_order_id=4123,
			status=rules.RECEIVED,
			customer=None,
			sales_order=None,
		)
		self._get_doc = frappe_stub.get_doc
		self._get_order = orders.client.get_order
		frappe_stub.get_doc = (
			lambda doctype, name=None: self.wo
			if doctype == "Web Order"
			else FakeDoc(doctype=doctype, name=name, docstatus=0)
		)
		orders.get_settings = lambda: FakeDoc(
			enabled=1,
			shipping_item="SRV-105",
			tax_account="TAX",
			store_url="https://www.sapphirefountains.com",
		)
		orders.is_enabled = lambda s=None: True
		orders.client.get_order = lambda settings, order_id: _order()
		orders._record_order = lambda wo, order: None
		orders._sellable_items = lambda order: {"PDT-0040-1-1-1-2-0"}
		orders._verify_payment = lambda wo, order, settings: self.steps.append("verify") or {"id": "pi_1"}
		orders._resolve_customer = lambda wo, order, settings: self.steps.append("customer") or "Pat Rivera"
		orders._ensure_sales_order = (
			lambda wo, order, settings, customer: self.steps.append("sales_order") or "SO-1"
		)
		orders._ensure_invoice = lambda wo, so: self.steps.append("invoice") or "SINV-1"
		orders._attach_payment_and_submit = lambda wo, order, customer, invoice, pi: self.steps.append(
			"stripe_payment_then_submit"
		) or FakeDoc(name="STR-PAY-1")
		orders._needs_review = lambda wo, reasons: self.steps.append(("review", tuple(reasons)))
		orders._set = lambda wo, **values: wo.update(values)
		reconcile = types.ModuleType("erpnext_enhancements.stripe_payments.core.reconcile")
		reconcile.finalize_payment = lambda sp, pi: self.steps.append("finalize") or "ACC-PAY-1"
		sys.modules["erpnext_enhancements.stripe_payments.core.reconcile"] = reconcile

	def tearDown(self):
		for name, value in self.saved.items():
			setattr(orders, name, value)
		frappe_stub.get_doc = self._get_doc
		orders.client.get_order = self._get_order
		sys.modules.pop("erpnext_enhancements.stripe_payments.core.reconcile", None)

	def test_the_steps_run_in_order_and_the_payment_is_checked_first(self):
		orders._process("WOO-4123", force=False)
		self.assertEqual(
			self.steps,
			["verify", "customer", "sales_order", "invoice", "stripe_payment_then_submit", "finalize"],
		)
		self.assertEqual(self.wo.status, rules.DONE)
		self.assertEqual(self.wo.payment_entry, "ACC-PAY-1")

	def test_payment_that_does_not_check_out_creates_nothing(self):
		orders._verify_payment = lambda wo, order, settings: self.steps.append("verify") and None
		orders._process("WOO-4123", force=False)
		self.assertEqual(self.steps, ["verify"])
		self.assertNotEqual(self.wo.status, rules.DONE)

	def test_review_reasons_stop_before_the_payment_is_read(self):
		orders._sellable_items = lambda order: set()
		orders._process("WOO-4123", force=False)
		self.assertEqual(len(self.steps), 1)
		self.assertEqual(self.steps[0][0], "review")

	def test_needs_review_waits_unless_a_person_forces_it(self):
		self.wo.status = rules.REVIEW
		orders._process("WOO-4123", force=False)
		self.assertEqual(self.steps, [])
		orders._process("WOO-4123", force=True)
		self.assertIn("finalize", self.steps)

	def test_unpaid_order_is_not_paid_never_ignored(self):
		for status in ("on-hold", "failed", "cancelled"):
			with self.subTest(status):
				self.steps.clear()
				self.wo.status = rules.RECEIVED
				orders.client.get_order = lambda settings, order_id, s=status: dict(
					_order(), status=s, date_paid=None, date_paid_gmt=None
				)
				orders._process("WOO-4123", force=False)
				self.assertEqual(self.wo.status, rules.NOT_PAID)
				self.assertEqual(self.steps, [])

	def test_refunded_unknown_or_part_refunded_orders_go_to_a_person(self):
		cases = {
			"refunded": dict(_order(), status="refunded"),
			"unknown status, paid": dict(_order(), status="wc-plugin-status"),
			"part refunded": dict(_order(), refunds=[{"id": 1, "total": "-10.00"}]),
			"canceled after it was paid": dict(_order(), status="cancelled"),
			"trashed after it was paid": dict(_order(), status="trash"),
		}
		for label, order in cases.items():
			with self.subTest(label):
				self.steps.clear()
				self.wo.status = rules.RECEIVED
				orders.client.get_order = lambda settings, order_id, o=order: o
				orders._process("WOO-4123", force=False)
				self.assertEqual(len(self.steps), 1, self.steps)
				self.assertEqual(self.steps[0][0], "review")

	def test_ignored_is_left_alone_unless_a_person_retries(self):
		self.wo.status = rules.IGNORED
		orders._process("WOO-4123", force=False)
		self.assertEqual(self.steps, [])


class AttachPayment(unittest.TestCase):
	"""The Stripe Payment row and the invoice's submit: one transaction, row first."""

	def setUp(self):
		frappe_stub.calls.clear()
		self._submit = orders._submit
		self._get_value = frappe_stub.db.get_value
		orders._submit = lambda doc: frappe_stub.calls.append(("submit", doc.get("doctype")))
		self.pi = {"id": "pi_1", "latest_charge": {"id": "ch_1"}}

	def tearDown(self):
		orders._submit = self._submit
		frappe_stub.db.get_value = self._get_value

	def test_row_then_submit_then_one_commit(self):
		frappe_stub.db.get_value = lambda *a, **k: None
		wo = FakeDoc(name="WOO-4123", store_order_id=4123, store_order_number="4123", stripe_payment=None)
		orders._attach_payment_and_submit(wo, _order(), "Pat Rivera", "SINV-1", self.pi)
		kinds = [c[0] for c in frappe_stub.calls]
		self.assertEqual(kinds, ["insert", "db_set", "submit", "commit"])
		self.assertEqual(frappe_stub.calls[0], ("insert", "Stripe Payment"))
		self.assertEqual(frappe_stub.calls[2], ("submit", "Sales Invoice"))

	def test_a_row_that_is_not_this_orders_is_never_adopted(self):
		wo = FakeDoc(name="WOO-4123", store_order_id=4123, stripe_payment="STR-PAY-1")
		for row in (
			_Dict(name="STR-PAY-9", sales_invoice="SINV-1"),
			_Dict(name="STR-PAY-1", sales_invoice=None),
			_Dict(name="STR-PAY-1", sales_invoice="SINV-2"),
		):
			with self.subTest(row):
				frappe_stub.calls.clear()
				frappe_stub.db.get_value = lambda *a, r=row, **k: r
				with self.assertRaises(ValueError):
					orders._attach_payment_and_submit(wo, _order(), "Pat Rivera", "SINV-1", self.pi)
				self.assertEqual(frappe_stub.calls, [])

	def test_this_orders_own_row_is_reused(self):
		frappe_stub.db.get_value = lambda *a, **k: _Dict(name="STR-PAY-1", sales_invoice="SINV-1")
		wo = FakeDoc(name="WOO-4123", store_order_id=4123, stripe_payment="STR-PAY-1")
		orders._attach_payment_and_submit(wo, _order(), "Pat Rivera", "SINV-1", self.pi)
		self.assertEqual([c[0] for c in frappe_stub.calls], ["submit", "commit"])


class InvoiceIsNeverCommittedAlone(unittest.TestCase):
	"""A draft invoice committed with no Stripe Payment row is one a person could submit by hand,
	and submitting it runs autopay. The draft is committed only with its row and its submit."""

	PATH = "erpnext.selling.doctype.sales_order.sales_order"

	def setUp(self):
		frappe_stub.calls.clear()
		self.saved = {name: sys.modules.get(name) for name in self._packages()}
		for name in self._packages():
			sys.modules[name] = types.ModuleType(name)
		invoice = FakeDoc(doctype="Sales Invoice", name="SINV-1", grand_total=2039.47)
		sys.modules[self.PATH].make_sales_invoice = lambda so: invoice
		self._get_value, self._sql = frappe_stub.db.get_value, frappe_stub.db.sql
		frappe_stub.db.get_value = lambda *a, **k: 2039.47
		frappe_stub.db.sql = lambda *a, **k: []

	def tearDown(self):
		for name, module in self.saved.items():
			if module is None:
				sys.modules.pop(name, None)
			else:
				sys.modules[name] = module
		frappe_stub.db.get_value, frappe_stub.db.sql = self._get_value, self._sql

	def _packages(self):
		parts = self.PATH.split(".")
		return [".".join(parts[: i + 1]) for i in range(len(parts))]

	def test_a_new_draft_is_not_committed(self):
		wo = FakeDoc(name="WOO-4123", sales_invoice=None)
		self.assertEqual(orders._ensure_invoice(wo, "SO-1"), "SINV-1")
		kinds = [c[0] for c in frappe_stub.calls]
		self.assertEqual(kinds, ["insert", "db_set"])
		self.assertNotIn("commit", kinds)

	def test_an_existing_draft_is_adopted_without_a_commit(self):
		frappe_stub.db.sql = lambda *a, **k: [("SINV-7",)]
		wo = FakeDoc(name="WOO-4123", sales_invoice=None)
		self.assertEqual(orders._ensure_invoice(wo, "SO-1"), "SINV-7")
		self.assertNotIn("commit", [c[0] for c in frappe_stub.calls])


class VerifyPayment(unittest.TestCase):
	"""The PaymentIntent is checked, and checked for reuse, before any document exists."""

	MODULE = "erpnext_enhancements.stripe_payments.core.client"

	def setUp(self):
		from erpnext_enhancements.tests.test_web_store_rules import PI

		self.saved_module = sys.modules.get(self.MODULE)
		fake = types.ModuleType(self.MODULE)
		fake.retrieve_payment_intent = lambda pi_id: copy.deepcopy(PI)
		sys.modules[self.MODULE] = fake
		self.reviews = []
		self._needs_review, self._set = orders._needs_review, orders._set
		orders._needs_review = lambda wo, reasons: self.reviews.append(reasons)
		orders._set = lambda wo, **values: wo.update(values)
		self.uses = {"Web Order": [], "Stripe Payment": [], "Payment Entry": []}
		frappe_stub.get_all = lambda doctype, **k: list(self.uses[doctype])
		self.settings = FakeDoc(store_url="https://www.sapphirefountains.com")
		self.wo = FakeDoc(name="WOO-4123", stripe_payment=None, stripe_payment_intent=None)

	def tearDown(self):
		if self.saved_module is None:
			sys.modules.pop(self.MODULE, None)
		else:
			sys.modules[self.MODULE] = self.saved_module
		orders._needs_review, orders._set = self._needs_review, self._set
		del frappe_stub.get_all

	def test_an_unused_payment_passes(self):
		self.assertEqual(
			orders._verify_payment(self.wo, _order(), self.settings)["id"], "pi_3Test0000000000000000001"
		)
		self.assertEqual(self.reviews, [])

	def test_a_payment_already_used_elsewhere_goes_to_a_person(self):
		for doctype, rows in (
			("Web Order", ["WOO-4000"]),
			("Stripe Payment", [{"name": "STR-PAY-9", "sales_invoice": None, "payment_entry": None}]),
			("Payment Entry", ["ACC-PAY-9"]),
		):
			with self.subTest(doctype):
				self.reviews.clear()
				self.uses = {"Web Order": [], "Stripe Payment": [], "Payment Entry": []}
				self.uses[doctype] = rows
				self.assertIsNone(orders._verify_payment(self.wo, _order(), self.settings))
				self.assertEqual(len(self.reviews), 1)


class Process(unittest.TestCase):
	def setUp(self):
		self.failures = []
		self._record_failure, self._process = orders._record_failure, orders._process
		orders._record_failure = lambda name, exc: self.failures.append(type(exc).__name__)
		self.sync = sys.modules["frappe.utils.synchronization"]
		self._filelock = self.sync.filelock

	def tearDown(self):
		orders._record_failure, orders._process = self._record_failure, self._process
		self.sync.filelock = self._filelock

	def test_a_lock_timeout_is_another_run_not_a_failure(self):
		def busy(*a, **k):
			raise self.sync.LockTimeoutError("held")

		self.sync.filelock = busy
		orders.process("WOO-4123")
		self.assertEqual(self.failures, [])

	def test_any_other_failure_is_recorded(self):
		def boom(name, force):
			raise RuntimeError("store down")

		orders._process = boom
		orders.process("WOO-4123")
		self.assertEqual(self.failures, ["RuntimeError"])

	def test_a_lock_timeout_from_inside_the_work_counts_as_a_failure(self):
		# finalize_payment takes its own lock; its timeout is a real failure and must raise the
		# attempt count, unlike a timeout taking this order's lock.
		def finalize_busy(name, force):
			raise self.sync.LockTimeoutError("stripe_finalize lock held")

		orders._process = finalize_busy
		orders.process("WOO-4123")
		self.assertEqual(self.failures, ["LockTimeoutError"])


# --- the Sales Order ---------------------------------------------------------------------


class BuildSalesOrder(unittest.TestCase):
	def setUp(self):
		self.saved = (orders.ensure_addresses, orders.ensure_contact)
		orders.ensure_addresses = lambda customer, order: {"billing": "ADDR-B", "shipping": "ADDR-S"}
		orders.ensure_contact = lambda customer, order: "CONTACT-1"

	def tearDown(self):
		orders.ensure_addresses, orders.ensure_contact = self.saved

	def test_built_at_the_paid_price(self):
		wo = FakeDoc(name="WOO-4123", store_order_id=4123, store_order_number="4123")
		settings = FakeDoc(
			shipping_item="SRV-105",
			tax_account="TAX",
			price_list="Website",
			delivery_days=7,
			warehouse="Finished Units - SF",
		)
		so = orders.build_sales_order(wo, _order(), settings, "Pat Rivera")
		self.assertEqual(so.customer, "Pat Rivera")
		self.assertEqual(so.ignore_pricing_rule, 1)
		self.assertEqual(so.disable_rounded_total, 1)
		self.assertEqual(so.custom_web_order, "WOO-4123")
		self.assertEqual(so.custom_fulfillment_method, rules.CARRIER)
		self.assertEqual(so.po_no, "Web order 4123")
		self.assertEqual(so.selling_price_list, "Website")
		self.assertEqual(
			(so.customer_address, so.shipping_address_name, so.contact_person),
			("ADDR-B", "ADDR-S", "CONTACT-1"),
		)
		self.assertEqual(
			[(r["item_code"], r["rate"], r["price_list_rate"]) for r in so["items"]],
			[("PDT-0040-1-1-1-2-0", 1874.5, 1874.5), ("SRV-105", 45.0, 45.0)],
		)
		self.assertEqual(so["items"][0]["warehouse"], "Finished Units - SF")
		self.assertNotIn("warehouse", so["items"][1])
		self.assertEqual(len(so["taxes"]), 1)
		self.assertEqual(so["taxes"][0]["charge_type"], "Actual")
		self.assertNotIn("reserve_stock", so)


# --- the client --------------------------------------------------------------------------


class ClientKeepsCredentialsOutOfTracebacks(unittest.TestCase):
	"""A job's uncaught exception renders every frame's locals into the Error Log. No frame of a
	WooCommerceError's traceback may hold the REST key or secret."""

	def setUp(self):
		import requests

		self.requests = requests
		self.client = importlib.import_module("erpnext_enhancements.web_store.client")
		self.utils = importlib.import_module("erpnext_enhancements.stripe_payments.core.utils")
		self._get_secret, self._get = self.utils.get_secret, requests.get

	def tearDown(self):
		self.utils.get_secret, self.requests.get = self._get_secret, self._get

	def frames_holding(self, error, needle):
		tb, found = error.__traceback__, 0
		while tb:
			found += any(needle in repr(v) for v in tb.tb_frame.f_locals.values())
			tb = tb.tb_next
		return found

	def raised(self):
		with self.assertRaises(self.client.WooCommerceError) as caught:
			self.client.get_order({"store_url": "https://example.test"}, 1)
		return caught.exception

	def test_a_transport_failure(self):
		self.utils.get_secret = lambda settings, field: f"cred_{field}"

		def unreachable(*a, **k):
			raise self.requests.ConnectionError("down")

		self.requests.get = unreachable
		error = self.raised()
		self.assertIn("did not answer", str(error))
		self.assertEqual(self.frames_holding(error, "cred_"), 0)

	def test_any_exception_from_requests_is_caught(self):
		# Not only RequestException: anything requests raises carries its frames, which hold auth.
		self.utils.get_secret = lambda settings, field: f"cred_{field}"

		def broken(*a, auth=None, **k):
			raise ValueError(f"bad header built from {auth!r}")

		self.requests.get = broken
		error = self.raised()
		self.assertIn("ValueError", str(error))
		self.assertNotIn("cred_", str(error))
		self.assertEqual(self.frames_holding(error, "cred_"), 0)

	def test_a_missing_secret(self):
		self.utils.get_secret = lambda settings, field: None if field == "consumer_secret" else "cred_key"
		error = self.raised()
		self.assertIn("no WooCommerce REST key", str(error))
		self.assertEqual(self.frames_holding(error, "cred_"), 0)


if __name__ == "__main__":
	unittest.main()
