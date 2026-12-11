# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Bench-free tests for projects named by name in emails, and the visit invoice line (v1.903.0).

The business owner asked for "the name of the project as opposed to just the project number"
in the notification emails. Pinned here:

* ``email_style.project_label`` / ``project_labels``: ``PRJ-00769 · Sample Plaza Fountain``,
  a record named after the project in front when asked, the number alone when the name is
  blank or the read fails, and never a raise (Notification.send() turns a raise into a
  dropped email);
* ``sapphire_maintenance.visit_billing.billing_status``: the "Maintenance Finalized" email
  claimed "A draft Sales Invoice has been generated" over an always-empty row. It now says
  what is true when it renders, one branch per cause;
* the Notification fixtures themselves, rendered end to end: subject and body through a real
  jinja2 Environment, the real ``email_style`` globals and the real ``_shell.html`` /
  ``_components.html``, so the check is on the words a reader gets;
* a guard: no Notification may show a project id bare again, in its subject or its body.

Stubs a minimal ``frappe`` in ``setUpModule`` (execution time, not import time) and imports
the real ``email_style``, which needs nothing more.

Run: python -m unittest erpnext_enhancements.tests.test_email_project_names
"""

import json
import re
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

SITE = "https://erp.example.test"
FIXTURE = REPO_ROOT / "erpnext_enhancements" / "fixtures" / "notification.json"

email_style = None
visit_billing = None
STATE = {}
_SAVED_MODULES = {}
_STUBBED = (
	"frappe",
	"frappe.utils",
	"erpnext_enhancements.email_style",
	"erpnext_enhancements.sapphire_maintenance.visit_billing",
	"frappe.desk",
	"frappe.desk.doctype",
	"frappe.desk.doctype.notification_log",
	"frappe.desk.doctype.notification_log.notification_log",
)


class _Doc(dict):
	"""A Document as a Notification body sees it: ``.get``, attribute access, ``get_formatted``."""

	def __getattr__(self, key):
		return self.get(key)

	def get_formatted(self, field):
		return str(self.get(field) or "")


def _reset_state():
	STATE.clear()
	STATE.update(
		{
			"projects": {
				"SRV-00769": "Sample Plaza Fountain",
				"PRJ-00042": "",
				"PRJ-00051": "PRJ-00051 Annex",
			},
			"project_queries": 0,
			"invoices": {},  # name -> docstatus
			"linked": {},  # visit -> (name, docstatus), by custom_maintenance_record
			"contracts": {"MNT-CON-2026-00017": "Monthly", "MNT-CON-2026-00003": "Per Visit"},
			"settings": {"maintenance_invoicing_enabled": 0, "recurring_maintenance_billing": 0},
			"visits": {"SRV-00769-2026-V004": "SRV-00769", "SRV-00800-2026-V001": None},
			"raise_in": None,
			"errors": [],
		}
	)


def _maybe_raise(where):
	if STATE["raise_in"] == where:
		raise RuntimeError(f"{where} is down")


def _get_value(doctype, filters, fieldname=None, *args, **kwargs):
	_maybe_raise("get_value")
	if doctype == "Sales Invoice":
		if isinstance(filters, dict):
			return STATE["linked"].get(filters.get("custom_maintenance_record"))
		return STATE["invoices"].get(filters)
	if doctype == "Sapphire Maintenance Contract":
		return STATE["contracts"].get(filters)
	if doctype == "Sapphire Maintenance Record":
		return STATE["visits"].get(filters)
	raise AssertionError(f"unexpected get_value({doctype!r}, {filters!r}, {fieldname!r})")


def _get_all(doctype, filters=None, fields=None, as_list=False, **kwargs):
	assert doctype == "Project", doctype
	assert as_list, "project_labels reads tuples"
	_maybe_raise("get_all")
	STATE["project_queries"] += 1
	wanted = filters["name"][1]
	return [(p, STATE["projects"][p]) for p in wanted if p in STATE["projects"]]


def _has_column(doctype, column):
	if doctype.startswith("tab"):
		raise RuntimeError(f"has_column takes a DocType, not a table: {doctype}")
	return True


def _jinja_env():
	from jinja2 import Environment, FileSystemLoader, StrictUndefined

	return Environment(loader=FileSystemLoader(str(REPO_ROOT)), autoescape=False, undefined=StrictUndefined)


def setUpModule():
	for name in _STUBBED:
		if name in sys.modules:
			_SAVED_MODULES[name] = sys.modules.pop(name)

	env = _jinja_env()
	frappe = types.ModuleType("frappe")
	utils = types.ModuleType("frappe.utils")
	utils.get_url = lambda path="": f"{SITE}{path or ''}"
	utils.get_url_to_form = lambda doctype, name: f"{SITE}/desk/{doctype.lower().replace(' ', '-')}/{name}"
	utils.cint = lambda value: int(value or 0)
	frappe.utils = utils
	frappe._ = lambda text, *args: text
	frappe.db = types.SimpleNamespace(
		get_value=_get_value,
		get_single_value=lambda doctype, field: STATE["settings"].get(field),
		has_column=_has_column,
	)
	frappe.get_all = _get_all
	frappe.log_error = lambda *args, **kwargs: STATE["errors"].append(args)
	frappe.get_template = env.get_template

	def render_template(template, context=None, **kwargs):
		if template.endswith(".html") and "\n" not in template:
			return env.get_template(template).render(**(context or {}))
		return env.from_string(template).render(**(context or {}))

	frappe.render_template = render_template
	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	for name in ("frappe.desk", "frappe.desk.doctype", "frappe.desk.doctype.notification_log"):
		sys.modules[name] = types.ModuleType(name)
	log = types.ModuleType("frappe.desk.doctype.notification_log.notification_log")

	def get_title(doctype, name):
		_maybe_raise("get_title")
		return {"Project": STATE["projects"].get(name), "Task": "Set the pump"}.get(doctype) or name

	log.get_title = get_title
	sys.modules["frappe.desk.doctype.notification_log.notification_log"] = log

	global email_style, visit_billing
	import erpnext_enhancements.email_style as email_style
	import erpnext_enhancements.sapphire_maintenance.visit_billing as visit_billing


def tearDownModule():
	for name in _STUBBED:
		sys.modules.pop(name, None)
	sys.modules.update(_SAVED_MODULES)


class ProjectLabelTests(unittest.TestCase):
	def setUp(self):
		_reset_state()

	def test_number_then_name(self):
		self.assertEqual(email_style.project_label("SRV-00769"), "SRV-00769 · Sample Plaza Fountain")

	def test_a_record_named_after_the_project_goes_in_front(self):
		self.assertEqual(
			email_style.project_label("SRV-00769", "SRV-00769-2026-V004"),
			"SRV-00769-2026-V004 · Sample Plaza Fountain",
		)

	def test_blank_name_is_the_number_alone(self):
		self.assertEqual(email_style.project_label("PRJ-00042"), "PRJ-00042")
		self.assertEqual(email_style.project_label("PRJ-00042", "PRJ-00042-2026-V001"), "PRJ-00042-2026-V001")

	def test_a_project_that_no_longer_exists_is_the_number_alone(self):
		self.assertEqual(email_style.project_label("PRJ-09999"), "PRJ-09999")

	def test_a_name_that_carries_the_number_is_not_repeated(self):
		self.assertEqual(email_style.project_label("PRJ-00051"), "PRJ-00051 Annex")

	def test_no_project_is_empty_or_the_number_given(self):
		# "" rather than None: a Jinja `~` turns None into the word "None" in a title.
		self.assertEqual(email_style.project_label(None), "")
		self.assertEqual(email_style.project_label("", "SRV-00769-2026-V004"), "SRV-00769-2026-V004")
		self.assertEqual(STATE["project_queries"], 0, "no project, no query")

	def test_a_failed_read_is_the_number_and_never_raises(self):
		STATE["raise_in"] = "get_all"
		self.assertEqual(email_style.project_label("SRV-00769"), "SRV-00769")
		self.assertTrue(STATE["errors"], "the failure is logged")

	def test_whitespace_in_the_name_is_collapsed(self):
		STATE["projects"]["PRJ-00060"] = "  Sample\n  Courtyard  "
		self.assertEqual(email_style.project_label("PRJ-00060"), "PRJ-00060 · Sample Courtyard")

	def test_labels_for_many_projects_cost_one_query(self):
		labels = email_style.project_labels(["SRV-00769", "PRJ-00042", "SRV-00769", None, ""])
		self.assertEqual(labels, {"SRV-00769": "SRV-00769 · Sample Plaza Fountain", "PRJ-00042": "PRJ-00042"})
		self.assertEqual(STATE["project_queries"], 1)
		self.assertEqual(email_style.project_labels([]), {})

	def test_the_label_is_plain_text_and_escaped_once_by_the_component(self):
		STATE["projects"]["PRJ-00061"] = "Sample & Sons <Plaza>"
		label = email_style.project_label("PRJ-00061")
		self.assertEqual(label, "PRJ-00061 · Sample & Sons <Plaza>")
		html = email_style.kv([("Project", label)])
		self.assertIn("PRJ-00061 · Sample &amp; Sons &lt;Plaza&gt;", html)
		self.assertNotIn("&amp;amp;", html)

	def test_the_jinja_global_is_the_same_function(self):
		self.assertEqual(
			email_style.ee_project("SRV-00769", "SRV-00769-2026-V004"),
			email_style.project_label("SRV-00769", "SRV-00769-2026-V004"),
		)


class RecordTitleTests(unittest.TestCase):
	"""The My Work summary and the assignment email name a record by ``record_title``. A visit
	has no title field, so frappe's ``get_title`` gave back its bare number."""

	def setUp(self):
		_reset_state()

	def test_a_visit_is_its_number_and_its_projects_name(self):
		self.assertEqual(
			email_style.record_title("Sapphire Maintenance Record", "SRV-00769-2026-V004"),
			"SRV-00769-2026-V004 · Sample Plaza Fountain",
		)

	def test_a_visit_without_a_project_is_its_number(self):
		self.assertEqual(
			email_style.record_title("Sapphire Maintenance Record", "SRV-00800-2026-V001"),
			"SRV-00800-2026-V001",
		)

	def test_a_visit_whose_read_fails_is_its_number(self):
		STATE["raise_in"] = "get_value"
		self.assertEqual(
			email_style.record_title("Sapphire Maintenance Record", "SRV-00769-2026-V004"),
			"SRV-00769-2026-V004",
		)

	def test_anything_else_is_frappes_title(self):
		self.assertEqual(email_style.record_title("Task", "TASK-2026-00001"), "Set the pump")
		self.assertEqual(email_style.record_title("Project", "SRV-00769"), "Sample Plaza Fountain")

	def test_a_failed_title_is_the_name_and_never_raises(self):
		STATE["raise_in"] = "get_title"
		self.assertEqual(email_style.record_title("Task", "TASK-2026-00001"), "TASK-2026-00001")
		self.assertIsNone(email_style.record_title(None, None))


def _visit(**fields):
	base = {
		"doctype": "Sapphire Maintenance Record",
		"name": "SRV-00769-2026-V004",
		"project": "SRV-00769",
		"maintenance_contract": "MNT-CON-2026-00003",
		"sales_invoice": None,
		"service_call": None,
	}
	base.update(fields)
	return _Doc(base)


class VisitBillingTests(unittest.TestCase):
	def setUp(self):
		_reset_state()

	def status(self, **fields):
		return visit_billing.billing_status(_visit(**fields))

	def test_a_draft_invoice_on_the_record_is_named_and_linked(self):
		STATE["invoices"]["ACC-SINV-2026-00012"] = 0
		result = self.status(sales_invoice="ACC-SINV-2026-00012")
		self.assertEqual(result["invoice"], "ACC-SINV-2026-00012")
		self.assertEqual(result["url"], f"{SITE}/desk/sales-invoice/ACC-SINV-2026-00012")
		self.assertEqual(result["value"], "ACC-SINV-2026-00012 (draft)")
		self.assertIn("Draft Sales Invoice ACC-SINV-2026-00012 covers this visit", result["line"])

	def test_a_submitted_invoice_is_not_called_a_draft(self):
		STATE["invoices"]["ACC-SINV-2026-00013"] = 1
		result = self.status(sales_invoice="ACC-SINV-2026-00013")
		self.assertEqual(result["value"], "ACC-SINV-2026-00013")
		self.assertNotIn("raft", result["line"])

	def test_an_invoice_that_names_the_visit_is_found_without_the_link(self):
		STATE["linked"]["SRV-00769-2026-V004"] = ("ACC-SINV-2026-00014", 0)
		self.assertEqual(self.status()["invoice"], "ACC-SINV-2026-00014")

	def test_a_canceled_invoice_covers_nothing(self):
		STATE["invoices"]["ACC-SINV-2026-00015"] = 2
		result = self.status(sales_invoice="ACC-SINV-2026-00015")
		self.assertIsNone(result["invoice"])
		self.assertIsNone(result["url"])

	def test_switch_off_says_so_and_claims_no_draft(self):
		result = self.status()
		self.assertEqual(result["value"], "Not drafted in ERPNext")
		self.assertIn("Draft Invoices from Approved Visits is switched off", result["line"])
		self.assertNotIn("has been generated", result["line"])
		self.assertIsNone(result["url"])

	def test_switch_on_says_the_draft_is_coming_not_that_it_exists(self):
		# The Notification renders inside the submit request; the draft is made by a job that
		# cannot start until that request commits. "Being drafted" is the truth at render time.
		STATE["settings"]["maintenance_invoicing_enabled"] = 1
		result = self.status()
		self.assertEqual(result["value"], "Being drafted")
		self.assertIn("being made in the background", result["line"])

	def test_a_monthly_contract_never_gets_a_per_visit_draft(self):
		STATE["settings"]["maintenance_invoicing_enabled"] = 1
		result = self.status(maintenance_contract="MNT-CON-2026-00017")
		self.assertEqual(result["value"], "Not drafted in ERPNext")
		self.assertIn("contract MNT-CON-2026-00017 bills Monthly", result["line"])
		self.assertIn("Recurring Maintenance Billing is switched off", result["line"])

	def test_a_monthly_contract_with_recurring_billing_on_goes_on_the_contracts_invoice(self):
		STATE["settings"]["recurring_maintenance_billing"] = 1
		result = self.status(maintenance_contract="MNT-CON-2026-00017")
		self.assertEqual(result["value"], "On the contract's Monthly invoice")
		self.assertIn("when its billing period closes", result["line"])

	def test_a_service_call_visit_bills_per_visit_whatever_its_contract(self):
		STATE["settings"]["maintenance_invoicing_enabled"] = 1
		result = self.status(service_call="SVC-2026-00004", maintenance_contract="MNT-CON-2026-00017")
		self.assertEqual(result["value"], "Being drafted")

	def test_no_contract_bills_per_visit(self):
		self.assertEqual(self.status(maintenance_contract=None)["value"], "Not drafted in ERPNext")
		STATE["settings"]["maintenance_invoicing_enabled"] = 1
		self.assertEqual(self.status(maintenance_contract=None)["value"], "Being drafted")

	def test_never_raises(self):
		STATE["raise_in"] = "get_value"
		result = self.status(sales_invoice="ACC-SINV-2026-00016")
		self.assertEqual(result["value"], "Not known")
		self.assertIsNone(result["url"])

	def test_the_jinja_global_delegates(self):
		self.assertEqual(email_style.ee_visit_billing(_visit()), self.status())


def _fixtures():
	with open(FIXTURE, encoding="utf-8") as handle:
		return {rec["name"]: rec for rec in json.load(handle)}


def _render(rec, doc):
	"""A Notification's subject and message as ``Notification.send_an_email`` renders them:
	``doc`` in the context and the ``ee_*`` hooks as globals."""
	env = _jinja_env()
	env.globals.update(
		{name: getattr(email_style, name) for name in dir(email_style) if name.startswith("ee_")}
	)
	env.globals["frappe"] = types.SimpleNamespace(get_fullname=lambda user: f"Full Name of {user}")
	context = {"doc": doc}
	subject = env.from_string(rec["subject"]).render(**context)
	message = env.from_string(rec["message"]).render(**context)
	return subject, message


def _text(html):
	"""The words a reader sees, near enough: tags dropped, whitespace collapsed."""
	return " ".join(re.sub(r"<[^>]+>", " ", html).split())


class NotificationRenderTests(unittest.TestCase):
	def setUp(self):
		_reset_state()
		self.fixtures = _fixtures()

	def test_maintenance_finalized_names_the_project_and_claims_no_draft(self):
		subject, message = _render(self.fixtures["Maintenance Finalized"], _visit())
		self.assertEqual(subject, "Maintenance Completed: SRV-00769-2026-V004 · Sample Plaza Fountain")
		text = _text(message)
		self.assertIn("Maintenance completed: SRV-00769-2026-V004 · Sample Plaza Fountain", text)
		self.assertIn("Project SRV-00769 · Sample Plaza Fountain", text)
		self.assertIn("Sales Invoice Not drafted in ERPNext", text)
		self.assertNotIn("has been generated", text)
		self.assertNotIn("Open the invoice", text)
		self.assertIn(f"{SITE}/desk/sapphire-maintenance-record/SRV-00769-2026-V004", message)

	def test_maintenance_finalized_links_a_real_invoice(self):
		STATE["invoices"]["ACC-SINV-2026-00012"] = 0
		_subject, message = _render(
			self.fixtures["Maintenance Finalized"], _visit(sales_invoice="ACC-SINV-2026-00012")
		)
		self.assertIn("Sales Invoice ACC-SINV-2026-00012 (draft)", _text(message))
		self.assertIn("Open the invoice", _text(message))
		self.assertIn(f'href="{SITE}/desk/sales-invoice/ACC-SINV-2026-00012"', message)

	def test_maintenance_review_needed_names_the_project(self):
		subject, message = _render(self.fixtures["Maintenance Review Needed"], _visit())
		self.assertEqual(
			subject, "Review required for Maintenance Record SRV-00769-2026-V004 · Sample Plaza Fountain"
		)
		self.assertIn("Review required: SRV-00769-2026-V004 · Sample Plaza Fountain", _text(message))
		self.assertIn("Project SRV-00769 · Sample Plaza Fountain", _text(message))

	def test_reading_out_of_range_names_the_project(self):
		subject, message = _render(
			self.fixtures["Maintenance Reading Out of Range"], _visit(chemistry_readings=[])
		)
		self.assertEqual(subject, "Water chemistry out of range: SRV-00769-2026-V004 · Sample Plaza Fountain")
		self.assertIn("Project SRV-00769 · Sample Plaza Fountain", _text(message))

	def test_task_completed_names_the_project_the_same_way(self):
		task = _Doc(doctype="Task", name="TASK-2026-00001", subject="Set the pump", project="SRV-00769")
		_subject, message = _render(self.fixtures["Task Completed"], task)
		self.assertIn("Project SRV-00769 · Sample Plaza Fountain", _text(message))

	def test_a_visit_without_a_project_still_renders(self):
		subject, message = _render(self.fixtures["Maintenance Finalized"], _visit(project=None))
		self.assertEqual(subject, "Maintenance Completed: SRV-00769-2026-V004")
		self.assertIn("Project —", _text(message))
		self.assertNotIn("None", _text(message))


# A project id read straight off the document: `doc.project`, `doc.get("project")`, or the
# same through `doc["project"]`. Fine as the argument of ee_project(); anywhere else it is a
# number with no name.
_PROJECT_READ = re.compile(r"""doc(?:\.project\b|\.get\(\s*["']project["']\s*\)|\[\s*["']project["']\s*\])""")
_WRAPPED = re.compile(
	r"""ee_project\(\s*doc(?:\.project\b|\.get\(\s*["']project["']\s*\)|\[\s*["']project["']\s*\])"""
)


APP = REPO_ROOT / "erpnext_enhancements"

# The Python senders that showed a project, or a visit named after one, by number alone, and the
# call each now makes. Text, not behaviour: each is pinned by its own suite where it has one, and
# this keeps the next edit from quietly putting the bare number back.
PYTHON_SENDERS = {
	"process_steps.py": "email_style.project_labels(",  # Hand-Off SLA digest, Project column
	"quality/critical_alerts.py": 'email_style.project_label(doc.get("custom_project"))',  # NCR alert
	"quality/inspector_advisory.py": 'email_style.project_label(doc.get("project"))',  # inspector note
	"api/maintenance_workflow.py": 'email_style.project_label(doc.get("project"), doc.name)',  # service report
	"task_enhancements/assignment_alerts.py": "email_style.record_title(",  # My Work summary
	"email_style.py": "title = record_title(ref_type, ref_name)",  # the ToDo assignment email
	"project_enhancements/contract_builder.py": 'email_style.project_label(doc.get("project"))',  # warranty
}


class PythonSendersGuard(unittest.TestCase):
	def test_each_sender_names_the_project(self):
		for rel, call in PYTHON_SENDERS.items():
			src = (APP / rel).read_text(encoding="utf-8")
			self.assertIn(call, src, f"{rel} no longer names the project: expected {call}")


class NoBareProjectGuard(unittest.TestCase):
	def test_no_notification_shows_a_project_by_number_alone(self):
		for name, rec in _fixtures().items():
			for field in ("subject", "message"):
				src = rec.get(field) or ""
				bare = len(_PROJECT_READ.findall(src)) - len(_WRAPPED.findall(src))
				self.assertEqual(
					bare,
					0,
					f"{name}.{field} shows a project id without its name: wrap it in ee_project(...)",
				)

	def test_the_guard_still_finds_things(self):
		self.assertEqual(len(_PROJECT_READ.findall('("Project", doc.get("project"))')), 1)
		self.assertEqual(len(_PROJECT_READ.findall("{{ doc.project }}")), 1)
		self.assertEqual(len(_WRAPPED.findall('ee_project(doc.get("project"), doc.name)')), 1)


if __name__ == "__main__":
	unittest.main()
