"""The pay application on paper and in a spreadsheet (estimating B6), without a bench.

A print format fails the worst way there is: the deploy succeeds, nothing logs, and whoever holds
the paper finds the defect (``crew_qualification_roster`` printed nothing for 27 releases). So every
format here is **rendered**, not grepped, against a sample application with base lines, a line by
others and change orders both ways, and the rendered text is checked for every stored figure.

Also: the landscape continuation sheet, escaping, our own certification wording (not the AIA's),
the hook order above the chrome pass, and the portal spreadsheet's rows.

Every number is made up: the repository is public.

Run: python -m unittest erpnext_enhancements.tests.test_pay_app_print -v
"""

import re
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

APP = REPO_ROOT / "erpnext_enhancements"
MODULE_PATH = APP / "estimating" / "setup_pay_application_print_formats.py"
HOOKS = APP / "hooks.py"

_NS = {}


def setUpModule():
	# The module imports frappe at the top and is pure strings otherwise, so it is exec'd under a
	# stub rather than imported (the procurement suite's approach).
	sys.modules.setdefault("frappe", types.ModuleType("frappe"))
	exec(compile(MODULE_PATH.read_text(encoding="utf-8"), str(MODULE_PATH), "exec"), _NS)


class _Doc:
	"""Attribute access plus .get(), like a Frappe document (not a dict: ``doc.items`` trap)."""

	def __init__(self, **fields):
		self.__dict__.update(fields)

	def __getattr__(self, key):
		return None

	def get(self, key, default=None):
		return self.__dict__.get(key, default)


def _frappe():
	names = {
		("Customer", "customer_name"): "Example General Contractor",
		("Project", "project_name"): "Lobby Water Wall",
		("User", "full_name"): "Pat Example",
	}
	return types.SimpleNamespace(
		utils=types.SimpleNamespace(fmt_money=lambda v, currency=None: f"{float(v or 0):,.2f}"),
		db=types.SimpleNamespace(get_value=lambda dt, name, field: names.get((dt, field))),
	)


def _line(idx, item_no, description, c, d, e, f=0.0, retainage=0.0, **extra):
	g = d + e + f
	row = dict(
		idx=idx,
		item_no=item_no,
		description=description,
		scheduled_value=c,
		from_previous=d,
		this_period=e,
		stored=f,
		total_completed=g,
		percent_complete=round(g * 100 / c, 2) if c else None,
		balance=c - g,
		retainage=retainage,
		is_change_order=0,
		by_others=0,
	)
	row.update(extra)
	return _Doc(**row)


def _sample(**overrides):
	lines = [
		_line(1, "1.1", "Design & <b>layout</b>", 4000.0, 4000.0, 0.0, retainage=200.0),
		_line(2, "5.1", "Pumps", 6000.0, 1500.0, 1500.0, f=250.0, retainage=162.5),
		_line(3, "7.1", "Tile", 0.0, 0.0, 0.0, by_others=1),
		_line(
			4, "CO-01", "Change order 1: added jets", 1500.0, 0.0, 750.0, retainage=37.5, is_change_order=1
		),
		_line(
			5,
			"CO-02",
			"Change order 2: smaller basin",
			-500.0,
			0.0,
			-500.0,
			retainage=-25.0,
			is_change_order=1,
		),
	]
	fields = dict(
		name="PAY-26-0003",
		doctype="Pay Application",
		docstatus=0,
		owner="pm@example.com",
		customer="CUST-0001",
		project="PRJ-00001",
		schedule_of_values="SOV-26-0001",
		application_no=3,
		application_type="Progress",
		period_to="2026-11-30",
		lines=lines,
		original_contract_sum=10000.0,
		net_change_orders=1000.0,
		contract_sum_to_date=11000.0,
		total_completed_stored=8000.0,
		retainage_work=362.5,
		retainage_stored=12.5,
		total_retainage=375.0,
		total_earned_less_retainage=7625.0,
		less_previous_certificates=5225.0,
		current_payment_due=2400.0,
		balance_to_finish=3375.0,
		percent_complete=72.73,
		scheduled_total=11000.0,
		from_previous_total=5500.0,
		this_period_total=1750.0,
		stored_total=250.0,
		balance_total=3000.0,
		co_previous_months=0.0,
		co_this_month=1000.0,
		retainage_released=0.0,
		amount_certified=2400.0,
	)
	fields.update(overrides)
	return _Doc(**fields)


def _letter_context(doc, **overrides):
	"""What ``ee_pay_app_letter`` returns for the sample: the real ``compose``, fed what its database
	reads would find (invented values)."""
	from erpnext_enhancements.estimating import pay_app_letter

	fields = dict(
		project_no=doc.get("project"),
		project_name="Lobby Water Wall",
		job_no="GC-4471",
		address=("100 Example Way\nSuite 4\nSpringfield, UT 84000",),
		company_phone="",
		company_email="billing@example.com",
		sender_email="pm@example.com",
	)
	fields.update(overrides)
	return pay_app_letter.compose(**fields)


def _globals(**letter):
	from erpnext_enhancements import print_style as ps

	out = {name: getattr(ps, name) for name in dir(ps) if name.startswith("ps_")}
	out["ee_pay_app_letter"] = lambda doc: _letter_context(doc, **letter)
	return out


def _render(html, doc=None, **letter):
	from jinja2 import Environment

	return (
		Environment()
		.from_string(html)
		.render(doc=doc or _sample(), frappe=_frappe(), **_globals(**letter))
	)


def _text(html):
	return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


class _JinjaCase(unittest.TestCase):
	def setUp(self):
		try:
			import jinja2
		except ImportError:  # pragma: no cover
			self.skipTest("jinja2 not installed")


class TestDeclared(unittest.TestCase):
	def test_three_formats_and_the_default(self):
		self.assertEqual(
			[name for name, _h in _NS["FORMATS"]],
			["Pay Application - G702", "Pay Application - G703", "Pay Application - Cover Letter"],
		)
		self.assertEqual(_NS["DEFAULT_FORMAT"], "Pay Application - G702")

	def test_our_own_layout_not_the_aia_forms(self):
		for name, html in _NS["FORMATS"]:
			with self.subTest(name):
				self.assertNotIn("AIA", html)
				self.assertNotIn("knowledge, information and belief", html)
				self.assertEqual(re.findall(r"__[A-Z_]+__", html), [])

	def test_only_the_continuation_sheet_is_landscape(self):
		for name, html in _NS["FORMATS"]:
			landscape = ".print-format { orientation: landscape; }" in html
			self.assertEqual(landscape, name.endswith("G703"), name)

	def test_a_failure_rolls_back_to_a_savepoint_only(self):
		# A full rollback would also discard uncommitted writes of earlier after_migrate hooks.
		src = MODULE_PATH.read_text(encoding="utf-8")
		self.assertIn("frappe.db.savepoint(", src)
		self.assertIn("frappe.db.rollback(save_point=", src)
		self.assertNotIn("frappe.db.rollback()", src)

	def test_hooked_above_the_chrome_pass_and_on_install(self):
		src = HOOKS.read_text(encoding="utf-8")
		target = "estimating.setup_pay_application_print_formats.ensure_pay_application_print_formats"
		self.assertEqual(src.count(target), 2, "after_migrate and after_install")
		migrate = src[src.index("after_migrate = [") :]
		chrome = '"erpnext_enhancements.enhancements_core.setup_print_formats.ensure_chrome_pdf_generator"'
		self.assertLess(migrate.index(target), migrate.index(chrome))
		install = src[src.index("after_install = [") : src.index("after_migrate = [")]
		self.assertIn(target, install)


class TestRender(_JinjaCase):
	def test_compiles(self):
		from jinja2 import Environment

		for name, html in _NS["FORMATS"]:
			with self.subTest(name):
				Environment().parse(html)

	def test_g702_prints_every_summary_line(self):
		out = _render(_NS["G702_HTML"])
		text = _text(out)
		for figure in (
			"10,000.00",
			"1,000.00",
			"11,000.00",
			"8,000.00",
			"362.50",
			"12.50",
			"375.00",
			"7,625.00",
			"5,225.00",
			"2,400.00",
			"3,375.00",
		):
			self.assertIn(figure, text, figure)
		self.assertIn("Example General Contractor", text)
		self.assertIn("Lobby Water Wall", text)
		self.assertIn("<svg", out, "the wordmark is drawn by the template")
		self.assertNotIn("{{", out)
		self.assertIn("NOTARY PUBLIC", text)
		self.assertIn("as far as it knows and believes", text)

	def test_change_order_summary_splits_additions_and_deductions(self):
		text = _text(_render(_NS["G702_HTML"]))
		self.assertRegex(text, r"Total additions 1,500\.00")
		self.assertRegex(text, r"Total deductions -500\.00")
		self.assertRegex(text, r"Approved this month \(net\) 1,000\.00")

	def test_the_stored_change_order_summary_splits_by_month_and_sign(self):
		# v1.908.0: additions and deductions approved in previous months and this month, each change order
		# classed by what its lines net to, all stored on the application.
		doc = _sample(
			change_orders_on='["CO-1", "CO-2", "CO-3"]',
			co_previous_additions=1500.0,
			co_previous_deductions=0.0,
			co_this_month_additions=250.0,
			co_this_month_deductions=-750.0,
			net_change_orders=1000.0,
		)
		text = _text(_render(_NS["G702_HTML"], doc))
		self.assertRegex(text, r"Change orders Additions Deductions")
		self.assertRegex(text, r"Approved in previous months 1,500\.00 0\.00")
		self.assertRegex(text, r"Approved this month 250\.00 -750\.00")
		self.assertRegex(text, r"Totals 1,750\.00 -750\.00")
		self.assertRegex(text, r"Net change by change orders 1,000\.00")
		self.assertNotIn("(net)", text, "the older summary is for applications stored before the split")

	def test_the_continuation_sheet_says_which_lines_a_change_order_changed(self):
		doc = _sample()
		doc.lines[0].__dict__.update({"scheduled_value": 0.0, "removed": 1, "co_adjustment": -4000.0})
		doc.lines[1].__dict__.update({"co_adjustment": -1000.0})
		text = _text(_render(_NS["G703_HTML"], doc))
		self.assertIn("Removed by change order", text)
		self.assertRegex(text, r"Changed by change order: -1,000\.00")

	def test_amount_certified_only_once_certified(self):
		draft = _text(_render(_NS["G702_HTML"], _sample(amount_certified=2000.0)))
		self.assertNotIn("2,000.00", draft)
		certified = _text(_render(_NS["G702_HTML"], _sample(docstatus=1, amount_certified=2000.0)))
		self.assertIn("2,000.00", certified)

	def test_a_release_and_a_final_say_so(self):
		text = _text(
			_render(
				_NS["G702_HTML"],
				_sample(application_type="Final", retainage_released=375.0, total_retainage=0.0),
			)
		)
		self.assertIn("375.00 of retainage released on this application", text)
		self.assertIn("the final application", text)
		letter = _text(
			_render(_NS["COVER_HTML"], _sample(application_type="Final", retainage_released=375.0))
		)
		self.assertIn("final application for this contract", letter)

	def test_g703_rows_columns_and_totals(self):
		out = _render(_NS["G703_HTML"])
		text = _text(out)
		for column in (
			"Scheduled value",
			"From previous applications",
			"This period",
			"Materials presently stored",
		):
			self.assertIn(column, text)
		# a line, the change-order section after the base lines, and the stored totals row
		self.assertLess(text.index("Pumps"), text.index("Change orders"))
		self.assertLess(text.index("Change orders"), text.index("CO-01"))
		self.assertIn("By others, not billed", text)
		self.assertIn("Totals 11,000.00 5,500.00 1,750.00 250.00 8,000.00 72.7% 3,000.00 375.00", text)
		self.assertIn("54.2%", text)  # Pumps: 3,250 of 6,000
		self.assertNotIn("{{", out)

	def test_typed_text_is_escaped(self):
		out = _render(_NS["G703_HTML"])
		self.assertIn("Design &amp; &lt;b&gt;layout&lt;/b&gt;", out)
		self.assertNotIn("<b>layout</b>", out)

	def test_cover_letter(self):
		text = _text(_render(_NS["COVER_HTML"], _sample(sent_for_review_by="pm@example.com")))
		self.assertIn("Application for payment no. 3", text)
		self.assertIn("payment due on this application is 2,400.00", text)
		self.assertIn("Retainage held to date is 375.00", text)
		self.assertIn("Pat Example", text)

	def test_cover_letter_names_the_job_for_a_clerk_who_never_heard_of_us(self):
		out = _render(_NS["COVER_HTML"], _sample(sent_for_review_by="pm@example.com"))
		text = _text(out)
		self.assertIn("OUR PROJECT NO. PRJ-00001", text)
		self.assertIn("YOUR JOB NO. GC-4471", text)
		self.assertIn("PROJECT Lobby Water Wall", text)
		self.assertIn("SITE ADDRESS 100 Example Way Suite 4 Springfield, UT 84000", text)
		self.assertIn("call us at (801) 837-2199 or email billing@example.com", text)
		self.assertIn("100 Example Way<br>Suite 4<br>Springfield, UT 84000", out, "the address keeps its lines")

	def test_cover_letter_skips_a_fact_it_has_not_got(self):
		text = _text(_render(_NS["COVER_HTML"], address=(), job_no=""))
		self.assertNotIn("SITE ADDRESS", text)
		self.assertNotIn("YOUR JOB NO.", text)
		self.assertIn("OUR PROJECT NO. PRJ-00001", text)

	def test_cover_letter_prints_no_empty_strip_when_it_knows_none_of_the_four(self):
		from erpnext_enhancements import print_style as ps

		out = _render(_NS["COVER_HTML"], _sample(project=""), address=(), job_no="", project_name="")
		self.assertNotIn("OUR PROJECT NO.", out)
		self.assertNotIn(ps.facts_open().strip(), out, "no box with two rules and nothing in it")
		full = _render(_NS["COVER_HTML"])
		self.assertIn(ps.facts_open().strip(), full)

	def test_cover_letter_contact_falls_back_without_a_mailbox(self):
		signer = _text(_render(_NS["COVER_HTML"], company_email=""))
		self.assertIn("call us at (801) 837-2199 or email pm@example.com", signer)
		nothing = _text(_render(_NS["COVER_HTML"], company_email="", sender_email=""))
		self.assertIn("call us at (801) 837-2199.", nothing, "the letterhead's own number is the floor")

	def test_cover_letter_escapes_what_was_typed(self):
		out = _render(
			_NS["COVER_HTML"],
			job_no="<script>x</script>",
			address=("1 <b>Main</b> St",),
			project_name="A & B",
		)
		self.assertNotIn("<script>", out)
		self.assertNotIn("<b>Main</b>", out)
		self.assertIn("&lt;script&gt;x&lt;/script&gt;", out)
		self.assertIn("A &amp; B", out)

	def test_g702_and_g703_carry_the_customers_job_number(self):
		for html in (_NS["G702_HTML"], _NS["G703_HTML"]):
			self.assertIn("Your job no. GC-4471", _text(_render(html)))
			self.assertNotIn("Your job no.", _text(_render(html, job_no="")))

	def test_an_application_with_no_lines_still_prints(self):
		out = _render(_NS["G703_HTML"], _sample(lines=[]))
		self.assertIn("No lines on this application.", out)


class TestPrintButton(unittest.TestCase):
	"""The form's Print dropdown names the formats this module installs, so a rename cannot orphan it."""

	def setUp(self):
		self.js = (APP / "estimating" / "doctype" / "pay_application" / "pay_application.js").read_text(
			encoding="utf-8"
		)

	def test_the_dropdown_lists_every_installed_format_under_one_group(self):
		listed = re.findall(r'\[__\("[^"]+"\), "(Pay Application - [^"]+)"\]', self.js)
		self.assertEqual(listed, [name for name, _h in _NS["FORMATS"]])
		self.assertIn('__("Print")', self.js)
		self.assertEqual(self.js.count("frm.add_custom_button(label,"), 1, "one call, one group")

	def test_it_prints_what_is_saved_and_never_doubles_the_letterhead(self):
		self.assertIn("no_letterhead=1", self.js)
		self.assertIn("trigger_print=1", self.js)
		self.assertIn("frm.is_dirty()", self.js)
		self.assertIn("frappe.model.can_print_doc(frm)", self.js)

	def test_print_is_the_button_the_toolbar_keeps(self):
		toolbar = (APP / "public" / "js" / "global_enhancements" / "form_toolbar.js").read_text(
			encoding="utf-8"
		)
		self.assertIn('"Pay Application": ["Print"]', toolbar)


class TestLetterContext(unittest.TestCase):
	"""``pay_app_letter``: where the letter's facts come from (no bench: frappe is a stub)."""

	def setUp(self):
		from erpnext_enhancements.estimating import pay_app_letter

		self.pl = pay_app_letter

	def test_address_takes_the_first_home_with_text(self):
		lines = self.pl.address_lines("", "   ", "12 Example Rd<br>Springfield&amp;UT", "ignored")
		self.assertEqual(lines, ["12 Example Rd", "Springfield&UT"])
		self.assertEqual(self.pl.address_lines(None, ""), [])
		self.assertEqual(self.pl.address_lines("a\r\n\r\n b ", "c"), ["a", "b"])

	def test_phone_and_email_precedence(self):
		got = self.pl.compose(company_phone="8015550142", company_email="", sender_email="s@example.com")
		self.assertEqual((got["phone"], got["email"]), ("(801) 555-0142", "s@example.com"))
		got = self.pl.compose(company_email="co@example.com", sender_email="s@example.com")
		self.assertEqual(got["email"], "co@example.com")
		got = self.pl.compose()
		self.assertEqual(got["email"], "")
		self.assertEqual(got["project_no"], "")
		self.assertTrue(got["phone"], "falls back to the letterhead's number")

	def test_the_global_never_trusts_the_doc_it_is_handed_and_never_raises(self):
		calls = []

		class _Frappe:
			db = types.SimpleNamespace(exists=lambda dt, name: True)

			@staticmethod
			def get_doc(dt, name):
				calls.append(name)
				return _Doc(name=name)

			@staticmethod
			def has_permission(dt, ptype, doc=None):
				return False

			@staticmethod
			def log_error(**kw):
				calls.append("logged")

			@staticmethod
			def get_traceback():
				return ""

		real = self.pl.frappe
		self.pl.frappe = _Frappe
		try:
			refused = self.pl.ee_pay_app_letter(_Doc(name="PAY-26-0001"))
			self.assertEqual(refused, self.pl.compose(), "no read permission, nothing printed")
			self.assertEqual(calls, ["PAY-26-0001"])
			_Frappe.has_permission = staticmethod(lambda *a, **k: 1 / 0)
			self.assertEqual(self.pl.ee_pay_app_letter(_Doc(name="PAY-26-0001")), self.pl.compose())
			self.assertEqual(calls[-1], "logged")
			self.assertEqual(self.pl.ee_pay_app_letter(None), self.pl.compose())
		finally:
			self.pl.frappe = real

	def _lookup(self, app, *, project=None, sov=None, contract_address="", newest=(), company=None, users=None):
		"""Run ``_for_application`` against a stub ``frappe``; returns (letter, the calls it made).

		The blanket ``except`` in ``ee_pay_app_letter`` would turn a typo in a query into a blank letter
		with no visible failure, so the lookups are exercised directly, without it.
		"""
		calls = []
		sov = {"customer_job_number": "", "project_contract": "", "company": "Example Co", **(sov or {})}
		project = {
			"project_name": "Lobby Water Wall",
			"custom_project_address": "",
			"custom_address_display": "",
			**(project or {}),
		}
		company = {"phone_no": "", "email": "", **(company or {})}
		users = users if users is not None else {}

		def get_value(doctype, name, fields, as_dict=False):
			calls.append(("get_value", doctype, name))
			if doctype == "Schedule of Values":
				return _Doc(**sov)
			if doctype == "Project":
				return _Doc(**project)
			if doctype == "Project Contract":
				return contract_address
			if doctype == "Company":
				return _Doc(**company)
			if doctype == "User":
				row = users.get(name)
				return _Doc(**row) if row else None
			raise AssertionError(f"unexpected read of {doctype}")

		def get_all(doctype, filters=None, fields=None, order_by=None, limit=None):
			calls.append(("get_all", doctype, filters, order_by, limit))
			return [_Doc(site_address=a) for a in newest][:limit]

		stub = types.SimpleNamespace(
			db=types.SimpleNamespace(
				get_value=get_value, get_single_value=lambda dt, f: "Default Co"
			),
			get_all=get_all,
			_dict=dict,
		)
		real = self.pl.frappe
		self.pl.frappe = stub
		try:
			return self.pl._for_application(app), calls
		finally:
			self.pl.frappe = real

	def _app(self, **fields):
		base = dict(
			schedule_of_values="SOV-26-0001",
			project="PRJ-00001",
			docstatus=0,
			customer_job_number="",
			sent_for_review_by="",
			owner="pm@example.com",
		)
		base.update(fields)
		return _Doc(**base)

	def test_a_draft_prints_the_schedules_job_number_a_certified_one_its_own_copy(self):
		sov = {"customer_job_number": "GC-101"}
		draft, _ = self._lookup(self._app(customer_job_number="GC-100"), sov=sov)
		self.assertEqual(draft["job_no"], "GC-101", "a draft reads the schedule as it stands")
		sent, _ = self._lookup(self._app(docstatus=1, customer_job_number="GC-100"), sov=sov)
		self.assertEqual(sent["job_no"], "GC-100", "a certified one keeps what it was sent with")
		old, _ = self._lookup(self._app(docstatus=1), sov=sov)
		self.assertEqual(old["job_no"], "GC-101", "certified before the copy existed: the schedule's")

	def test_the_address_falls_through_its_four_homes_in_order(self):
		users = {"pm@example.com": {"email": "pm@example.com", "enabled": 1}}
		got, calls = self._lookup(
			self._app(), project={"custom_project_address": "1 Typed St"}, contract_address="2 Contract Ave", users=users
		)
		self.assertEqual(got["site_address"], "1 Typed St")
		self.assertFalse([c for c in calls if c[0] == "get_all"], "no sweep when an address is already known")
		got, _ = self._lookup(
			self._app(),
			project={"custom_address_display": "3 Display Rd<br>Springfield"},
			contract_address="2 Contract Ave",
			sov={"project_contract": "PC-1"},
			users=users,
		)
		self.assertEqual(got["site_address"], "3 Display Rd<br>Springfield")
		got, _ = self._lookup(
			self._app(), contract_address="2 Contract Ave", sov={"project_contract": "PC-1"}, users=users
		)
		self.assertEqual(got["site_address"], "2 Contract Ave")
		got, calls = self._lookup(self._app(), newest=("4 Newest Ln",), users=users)
		self.assertEqual(got["site_address"], "4 Newest Ln")
		sweep = next(c for c in calls if c[0] == "get_all")
		self.assertEqual(sweep[1], "Project Contract")
		self.assertEqual(sweep[2], {"project": "PRJ-00001", "site_address": ["is", "set"]})
		self.assertEqual((sweep[3], sweep[4]), ("modified desc", 1))
		got, _ = self._lookup(self._app(), users=users)
		self.assertEqual(got["site_address"], "", "nothing is invented")

	def test_the_signer_is_a_person_with_an_enabled_account(self):
		users = {
			"pm@example.com": {"email": "pm@example.com", "enabled": 1},
			"gone@example.com": {"email": "gone@example.com", "enabled": 0},
			"Administrator": {"email": "admin@example.com", "enabled": 1},
		}
		got, _ = self._lookup(self._app(), users=users)
		self.assertEqual(got["email"], "pm@example.com")
		got, _ = self._lookup(self._app(sent_for_review_by="gone@example.com"), users=users)
		self.assertEqual(got["email"], "", "a disabled user is not offered")
		got, _ = self._lookup(self._app(owner="Administrator"), users=users)
		self.assertEqual(got["email"], "", "Administrator's placeholder address is not offered")
		got, _ = self._lookup(self._app(owner="Administrator"), users=users, company={"email": "bill@example.com"})
		self.assertEqual(got["email"], "bill@example.com", "the company mailbox still wins")

	def test_the_company_falls_back_to_the_default_company(self):
		got, calls = self._lookup(self._app(), sov={"company": ""}, company={"phone_no": "8015550142"})
		self.assertIn(("get_value", "Company", "Default Co"), calls)
		self.assertEqual(got["phone"], "(801) 555-0142")

	def test_registered_as_a_jinja_method(self):
		src = HOOKS.read_text(encoding="utf-8")
		self.assertIn('"erpnext_enhancements.estimating.pay_app_letter.ee_pay_app_letter"', src)


class TestPortalSpreadsheet(unittest.TestCase):
	def setUp(self):
		from erpnext_enhancements.estimating import pay_app_export

		self.ex = pay_app_export
		sample = _sample()
		self.rows = pay_app_export.rows(sample.__dict__, [r.__dict__ for r in sample.lines])

	def test_columns_in_portal_order(self):
		self.assertEqual(
			self.rows[5],
			[
				"Item",
				"Description of work",
				"Scheduled value",
				"From previous applications",
				"This period",
				"Materials presently stored",
				"Total completed and stored",
				"% complete",
				"Balance to finish",
				"Retainage",
			],
		)

	def test_lines_change_orders_totals_and_summary(self):
		items = [r[0] for r in self.rows if r]
		self.assertLess(items.index("5.1"), items.index("CO-01"))
		pumps = next(r for r in self.rows if r and r[0] == "5.1")
		self.assertEqual(pumps, ["5.1", "Pumps", 6000.0, 1500.0, 1500.0, 250.0, 3250.0, 54.17, 2750.0, 162.5])
		tile = next(r for r in self.rows if r and r[0] == "7.1")
		self.assertEqual(tile[1], "Tile (by others, not billed)")
		self.assertEqual(tile[2:], [None] * 8)
		totals = next(r for r in self.rows if len(r) > 1 and r[1] == "Totals")
		self.assertEqual(totals[2:], [11000.0, 5500.0, 1750.0, 250.0, 8000.0, 72.73, 3000.0, 375.0])
		summary = {r[0]: r[2] for r in self.rows if len(r) == 3 and r[0]}
		self.assertEqual((summary["1"], summary["8"], summary["9"]), (10000.0, 2400.0, 3375.0))

	def test_a_release_adds_its_row(self):
		sample = _sample(retainage_released=375.0)
		rows = self.ex.rows(sample.__dict__, [r.__dict__ for r in sample.lines])
		self.assertEqual(rows[-1], ["", "Retainage released on this application", 375.0])

	def test_filename_is_safe(self):
		self.assertEqual(
			self.ex.filename({"name": 'PAY-26-0003"; x', "application_no": 3}), "PAY-26-0003x application 3"
		)

	def test_the_endpoint_is_a_read_only_get(self):
		src = (APP / "api" / "estimating.py").read_text(encoding="utf-8")
		block = src[
			src.index("def pay_application_export") - 60 : src.index("def pay_application_export") + 1400
		]
		self.assertIn('@frappe.whitelist(methods=["GET"])', block)
		self.assertIn('check_permission("read")', block)
		self.assertNotIn("amount_certified", self.ex.HEADER)

	def test_the_form_offers_excel_and_csv(self):
		# The 2026-12-10 meeting: some portals take only CSV. Same endpoint, same rows, format=csv.
		form = (APP / "estimating" / "doctype" / "pay_application" / "pay_application.js").read_text(encoding="utf-8")
		self.assertIn('__("Portal Spreadsheet (Excel)")', form)
		self.assertIn('__("Portal Spreadsheet (CSV)")', form)
		self.assertIn('"&format=" + format', form)
		src = (APP / "api" / "estimating.py").read_text(encoding="utf-8")
		self.assertIn("build_csv_response(rows, name)", src)


if __name__ == "__main__":
	unittest.main()
