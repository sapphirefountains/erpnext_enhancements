# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Bench-free tests: the AI Pending Action card in plain words (``assistant_tools/pending_action_view``).

The card a person confirms used to show a tool name and raw JSON. ``describe_pending_action`` now
gives it a one-sentence headline, a before/after list, a note when the record changed after the card
was made, and the records it created or changed as links. Most of what these tests pin is about
what the view must never show, not about wording:

- a target record's current values only while the card is Pending, only when the viewer may read
  that record, and only the fields their permission levels allow;
- nothing the gate redacts: a credential-like key and a Password field read "(hidden)" on both
  sides, and the module never names ``sealed_arguments`` or decrypts anything;
- a Link's title only when the viewer may read the linked record;
- every value escaped in the HTML, because card arguments are text a model wrote;
- the "Open" links built from DocType and name, never from the URL stored in the result;
- the endpoint is GET-only and checks the card's own read permission before it reads anything;
- the notification text is built from the card alone, with no record read in the gate's path.

It installs its own ``frappe`` stub in ``setUpModule``, so it runs in its own CI step.

Run: python -m unittest erpnext_enhancements.tests.test_ai_pending_action_view -v
"""

import ast
import io
import json
import sys
import time
import tokenize
import types
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
APP = REPO_ROOT / "erpnext_enhancements"
MODULE_PATH = APP / "assistant_tools" / "pending_action_view.py"
if str(REPO_ROOT) not in sys.path:
	sys.path.insert(0, str(REPO_ROOT))

view = None
gate = None

CARD_CREATED = datetime(2026, 12, 9, 11, 0, 0)
ME = "pm@x"
EVIL = '<img src=x onerror="alert(1)">'
REDACTED_TEXT = "***REDACTED***"
SECRET_NOW = "CURRENT-SECRET-VALUE-123"
HIDDEN_NOW = "LEVEL-ONE-VALUE-456"


# ------------------------------------------------------------------------------------ the stub


class _dict(dict):
	def __getattr__(self, key):
		try:
			return self[key]
		except KeyError:
			return None

	def __setattr__(self, key, value):
		self[key] = value


class FakeThrow(Exception):
	exc = None


class FakePermissionError(Exception):
	pass


class DoesNotExistError(Exception):
	pass


def df(fieldname, fieldtype="Data", label=None, options=None, permlevel=0, in_list_view=0):
	return _dict(
		fieldname=fieldname,
		fieldtype=fieldtype,
		label=label if label is not None else fieldname.replace("_", " ").title(),
		options=options,
		permlevel=permlevel,
		in_list_view=in_list_view,
	)


class FakeMeta:
	def __init__(self, name, fields, title_field=None, issingle=0, levels=(0,)):
		self.name = name
		self.fields = fields
		self._fields = {f.fieldname: f for f in fields}
		self.title_field = title_field
		self.issingle = issingle
		self._levels = list(levels)

	def get_field(self, fieldname):
		return self._fields.get(fieldname)

	def get_permlevel_access(self, permission_type="read"):
		STATE.permlevel_calls.append(self.name)
		return list(self._levels)


class FakeDoc:
	"""A stored record. ``copy_with_fieldlevel_read_permissions`` drops what the viewer can't read."""

	def __init__(self, doctype, values):
		self.doctype = doctype
		self.values = dict(values)

	def get(self, key, default=None):
		return self.values.get(key, default)

	def as_dict(self):
		return dict(self.values)

	def copy_with_fieldlevel_read_permissions(self):
		meta = STATE.metas[self.doctype]
		levels = set(meta._levels)
		kept = {
			k: v
			for k, v in self.values.items()
			if not (
				meta.get_field(k)
				and meta.get_field(k).permlevel
				and meta.get_field(k).permlevel not in levels
			)
		}
		return FakeDoc(self.doctype, kept)


class State:
	def reset(self):
		self.metas = {}
		self.docs = {}
		self.readable = set()  # (doctype, name) the viewer may read
		self.readable_doctypes = set()  # DocTypes readable as a whole, with no record named
		self.message_log = []  # what frappe.throw would leave for _server_messages
		self.get_doc_calls = []
		self.permission_calls = []
		self.permlevel_calls = []
		self.whitelisted = {}
		self.fullnames = {"pm@x": "Project Manager", "ops@x": "Operations Lead", "tech@x": "Field Tech"}


STATE = State()


def install_stub():
	frappe = types.ModuleType("frappe")
	frappe._ = lambda text, *a, **k: text
	frappe._dict = _dict
	frappe.PermissionError = FakePermissionError
	frappe.DoesNotExistError = DoesNotExistError
	frappe.flags = _dict()

	def throw(message, exc=None):
		error = FakeThrow(message)
		error.exc = exc
		raise error

	frappe.throw = throw

	def whitelist(*args, **kwargs):
		def decorate(fn):
			STATE.whitelisted[fn.__name__] = kwargs
			return fn

		return decorate

	frappe.whitelist = whitelist

	def get_meta(doctype):
		if doctype not in STATE.metas:
			raise DoesNotExistError(doctype)
		return STATE.metas[doctype]

	frappe.get_meta = get_meta

	def has_permission(doctype, ptype="read", doc=None, **kwargs):
		# As v16.61: no record named asks about the DocType; a name that does not exist is
		# loaded anyway (get_lazy_doc), and its frappe.throw leaves a message behind.
		STATE.permission_calls.append((doctype, doc))
		if doc is None:
			return doctype in STATE.readable_doctypes or any(d == doctype for d, _n in STATE.readable)
		name = doc if isinstance(doc, str) else getattr(doc, "name", None)
		if isinstance(doc, str) and (doctype, name) not in STATE.docs:
			STATE.message_log.append(f"{doctype} {name} not found")
			raise DoesNotExistError(f"{doctype} {name}")
		return (doctype, name) in STATE.readable

	frappe.has_permission = has_permission

	def get_doc(doctype, name=None):
		STATE.get_doc_calls.append((doctype, name))
		if (doctype, name) not in STATE.docs:
			raise DoesNotExistError(f"{doctype} {name}")
		return STATE.docs[(doctype, name)]

	frappe.get_doc = get_doc

	db = types.SimpleNamespace()

	def exists(doctype, name=None):
		if doctype == "DocType":
			return name in STATE.metas
		return (doctype, name) in STATE.docs

	db.exists = exists

	def get_value(doctype, name, field):
		doc = STATE.docs.get((doctype, name))
		return doc.get(field) if doc else None

	db.get_value = get_value
	frappe.db = db

	utils = types.ModuleType("frappe.utils")

	def cint(value):
		try:
			return int(float(value))
		except Exception:
			return 0

	def get_datetime(value):
		if isinstance(value, datetime):
			return value
		return datetime.fromisoformat(str(value))

	def formatdate(value):
		value = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
		return value.strftime("%m-%d-%Y")

	def format_datetime(value):
		return get_datetime(value).strftime("%m-%d-%Y %H:%M")

	def getdate(value):
		if isinstance(value, datetime):
			return value.date()
		if isinstance(value, date):
			return value
		return date.fromisoformat(str(value)[:10])

	def get_time(value):
		if hasattr(value, "hour") and not isinstance(value, datetime):
			return value
		return datetime.fromisoformat("2000-01-01T" + str(value)).time()

	utils.cint = cint
	utils.getdate = getdate
	utils.get_time = get_time
	utils.get_datetime = get_datetime
	utils.formatdate = formatdate
	utils.format_datetime = format_datetime
	utils.format_time = lambda value: str(value)[:5]
	utils.format_duration = lambda value: f"{value}s"
	utils.get_fullname = lambda user: STATE.fullnames.get(user, user)
	utils.get_url_to_form = (
		lambda doctype, name: f"https://erp.example{utils.get_absolute_url(doctype, name)}"
	)

	def get_absolute_url(doctype, name):
		from urllib.parse import quote

		return f"/desk/{quote(doctype.lower().replace(' ', '-'))}/{quote(str(name), safe='')}"

	utils.get_absolute_url = get_absolute_url
	formatters = types.ModuleType("frappe.utils.formatters")

	def format_value(value, df=None, doc=None):
		if df.fieldtype == "Currency":
			return f"$ {float(value):,.2f}"
		if df.fieldtype == "Int":
			return str(int(float(value)))
		return f"{float(value):g}"

	formatters.format_value = format_value
	utils.formatters = formatters
	frappe.utils = utils
	sys.modules["frappe"] = frappe
	sys.modules["frappe.utils"] = utils
	sys.modules["frappe.utils.formatters"] = formatters
	return frappe


def setUpModule():
	global view, gate
	STATE.reset()
	install_stub()
	for name in list(sys.modules):
		if name.startswith("erpnext_enhancements.assistant_tools"):
			del sys.modules[name]
	from erpnext_enhancements.assistant_tools import _gate as gate_module
	from erpnext_enhancements.assistant_tools import pending_action_view as view_module

	view = view_module
	gate = gate_module


# ---------------------------------------------------------------------------------- fixtures


def seed():
	"""A small site: Task (with a child table), Project, Comment, Supplier, Customer, Contact, User."""
	STATE.reset()
	STATE.metas["DocType"] = FakeMeta("DocType", [])
	STATE.metas["Task"] = FakeMeta(
		"Task",
		[
			df("subject", label="Subject"),
			df("status", "Select", label="Status"),
			df("priority", "Select", label="Priority"),
			df("completed_on", "Date", label="Completed On"),
			df("exp_end_date", "Date", label="Expected End Date"),
			df("project", "Link", label="Project", options="Project"),
			df("completed_by", "Link", label="Completed By", options="User"),
			df("is_milestone", "Check", label="Is Milestone"),
			df("expected_time", "Float", label="Expected Time (in hours)"),
			df("total_billing_amount", "Currency", label="Total Billing Amount"),
			df("description", "Text Editor", label="Task Description"),
			df("cost_note", label="Cost Note", permlevel=1),
			df("api_token", label="API Token"),
			df("portal_password", "Password", label="Portal Password"),
			df("depends_on", "Table", label="Dependencies", options="Task Depends On"),
		],
		title_field="subject",
	)
	STATE.metas["Task Depends On"] = FakeMeta(
		"Task Depends On",
		[
			df("task", "Link", label="Task", options="Task", in_list_view=1),
			df("subject", label="Subject", in_list_view=1),
		],
	)
	STATE.metas["Project"] = FakeMeta(
		"Project", [df("project_name", label="Project Name")], title_field="project_name"
	)
	STATE.metas["Comment"] = FakeMeta(
		"Comment",
		[df("content", "Text Editor", label="Content"), df("subject", label="Subject")],
		title_field="subject",
	)
	STATE.metas["Supplier"] = FakeMeta(
		"Supplier",
		[df("supplier_name"), df("supplier_group", "Link", label="Supplier Group", options="Supplier Group")],
		title_field="supplier_name",
	)
	STATE.metas["Supplier Group"] = FakeMeta("Supplier Group", [])
	STATE.metas["Customer"] = FakeMeta(
		"Customer", [df("customer_name", label="Customer Name")], title_field="customer_name"
	)
	STATE.metas["Contact"] = FakeMeta(
		"Contact", [df("first_name", label="First Name")], title_field="first_name"
	)
	STATE.metas["User"] = FakeMeta("User", [df("full_name")], title_field="full_name")
	STATE.metas["Purchase Order"] = FakeMeta(
		"Purchase Order", [df("supplier", "Link", options="Supplier")], title_field="supplier"
	)
	STATE.metas["Selling Settings"] = FakeMeta(
		"Selling Settings", [df("cust_master_name", "Select", label="Customer Naming By")], issingle=1
	)

	STATE.docs[("Task", "TASK-1")] = FakeDoc(
		"Task",
		{
			"name": "TASK-1",
			"subject": "Fix pump",
			"status": "Working",
			"priority": "Medium",
			"completed_on": None,
			"project": "PRJ-00580",
			"cost_note": HIDDEN_NOW,
			"api_token": SECRET_NOW,
			"portal_password": SECRET_NOW,
			"modified": CARD_CREATED.replace(hour=10),
			"modified_by": "ops@x",
			"depends_on": [
				{"name": "row-a", "idx": 1, "task": "TASK-7", "subject": "Order parts"},
				{"name": "row-b", "idx": 2, "task": "TASK-8", "subject": "Book crew"},
			],
		},
	)
	STATE.docs[("Project", "PRJ-00580")] = FakeDoc(
		"Project", {"name": "PRJ-00580", "project_name": "Fountain Rebuild"}
	)
	STATE.docs[("Comment", "c1")] = FakeDoc(
		"Comment", {"name": "c1", "subject": "Old note", "modified": CARD_CREATED.replace(hour=9)}
	)
	for n in ("Apex", "IFS", "Olympic"):
		STATE.docs[("Supplier", n)] = FakeDoc(
			"Supplier",
			{
				"name": n,
				"supplier_name": n,
				"supplier_group": "Valves",
				"modified": CARD_CREATED.replace(hour=9),
			},
		)
	STATE.docs[("Selling Settings", "Selling Settings")] = FakeDoc(
		"Selling Settings",
		{
			"name": "Selling Settings",
			"cust_master_name": "Customer Name",
			"modified": CARD_CREATED.replace(hour=9),
		},
	)
	STATE.readable = {
		("Task", "TASK-1"),
		("Project", "PRJ-00580"),
		("Comment", "c1"),
		("Supplier", "Apex"),
		("Supplier", "IFS"),
		("Supplier", "Olympic"),
		("Selling Settings", "Selling Settings"),
	}


def card(tool_name, arguments, **values):
	base = {
		"name": "AI-PA-2026-1",
		"tool_name": tool_name,
		"summary": values.pop("summary", f"{tool_name} summary"),
		"status": "Pending",
		"requested_by": ME,
		"client_id": "claude-desktop",
		"expires_at": datetime(2026, 12, 9, 14, 0),
		"creation": CARD_CREATED,
		"decided_by": None,
		"decided_at": None,
		"target_doctype": arguments.get("doctype") if isinstance(arguments, dict) else None,
		"target_name": arguments.get("name") if isinstance(arguments, dict) else None,
		"arguments": json.dumps(arguments) if not isinstance(arguments, str) else arguments,
		"result": None,
		"error": None,
	}
	base.update(values)
	return base


def field(described, label, index=0):
	return next(f for f in described["records"][index]["fields"] if f["label"] == label)


def everything(described):
	return described["text"] + "\n" + described["html"] + "\n" + json.dumps(described, default=str)


# ------------------------------------------------------------------------------------- update


class TestUpdate(unittest.TestCase):
	def setUp(self):
		seed()

	def test_headline_names_the_change_with_labels_and_both_values(self):
		described = view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-1", "data": {"status": "Completed"}})
		)
		self.assertEqual(described["headline"], "Change Task TASK-1 “Fix pump”: Status Working → Completed")
		self.assertIn("Status: Working → Completed", described["text"])
		self.assertEqual(described["kind"], "update")

	def test_values_are_formatted_the_way_the_desk_shows_them(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"data": {
						"completed_on": "2026-12-09",
						"is_milestone": 1,
						"total_billing_amount": 1234.5,
						"project": "PRJ-00580",
						"completed_by": "tech@x",
					},
				},
			)
		)
		self.assertEqual(field(described, "Completed On")["before"], "(empty)")
		self.assertEqual(field(described, "Completed On")["after"], "12-09-2026")
		self.assertEqual(field(described, "Is Milestone")["after"], "Yes")
		self.assertEqual(field(described, "Is Milestone")["before"], "No")
		self.assertEqual(field(described, "Total Billing Amount")["after"], "$ 1,234.50")
		self.assertEqual(field(described, "Project")["after"], "PRJ-00580 · Fountain Rebuild")
		self.assertFalse(field(described, "Project")["changed"])
		self.assertEqual(field(described, "Completed By")["after"], "tech@x · Field Tech")
		# Project already holds that value, so four of the five change.
		self.assertEqual(
			described["headline"], "Change Task TASK-1 “Fix pump”: Completed On, Is Milestone, 2 more fields"
		)

	def test_a_level_the_viewer_cannot_read_shows_hidden_not_the_value(self):
		described = view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-1", "data": {"cost_note": "new note"}})
		)
		self.assertEqual(field(described, "Cost Note")["before"], "(hidden)")
		self.assertEqual(field(described, "Cost Note")["after"], "new note")
		self.assertNotIn(HIDDEN_NOW, everything(described))

	def test_a_readable_level_shows_the_value(self):
		STATE.metas["Task"]._levels = [0, 1]
		described = view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-1", "data": {"cost_note": "new note"}})
		)
		self.assertEqual(field(described, "Cost Note")["before"], HIDDEN_NOW)

	def test_credential_like_keys_and_password_fields_never_show_either_side(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"data": {"api_token": gate.REDACTED, "portal_password": "typed-by-model"},
				},
			)
		)
		for label in ("API Token", "Portal Password"):
			self.assertEqual(field(described, label)["before"], "(hidden)", label)
			self.assertEqual(field(described, label)["after"], "(hidden)", label)
		blob = everything(described)
		self.assertNotIn(SECRET_NOW, blob)
		self.assertNotIn("typed-by-model", blob)
		self.assertNotIn(gate.REDACTED, described["html"])

	def test_a_record_the_viewer_cannot_read_shows_only_the_proposal(self):
		STATE.readable.discard(("Task", "TASK-1"))
		described = view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-1", "data": {"status": "Completed"}})
		)
		self.assertEqual(described["headline"], "Change Task TASK-1: Status → Completed")
		self.assertIsNone(field(described, "Status")["before"])
		self.assertIn(
			"Current values are not shown for a record you cannot read, or one that was not found.",
			described["notes"],
		)
		self.assertNotIn(("Task", "TASK-1"), STATE.get_doc_calls)
		blob = everything(described)
		for value in ("Fix pump", "Working", HIDDEN_NOW, SECRET_NOW, "Operations Lead"):
			self.assertNotIn(value, blob)

	def test_a_link_title_needs_read_permission_on_the_linked_record(self):
		STATE.readable.discard(("Project", "PRJ-00580"))
		described = view.describe_pending_action(
			card("create_document", {"doctype": "Task", "data": {"subject": "S", "project": "PRJ-00580"}})
		)
		self.assertEqual(field(described, "Project")["after"], "PRJ-00580")
		self.assertNotIn("Fountain Rebuild", everything(described))

	def test_a_change_after_the_card_was_made_is_called_out(self):
		STATE.docs[("Task", "TASK-1")].values["modified"] = datetime(2026, 12, 9, 11, 30)
		described = view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-1", "data": {"status": "Completed"}})
		)
		stale = described["records"][0]["stale"]
		self.assertEqual(
			stale["text"], "Changed by Operations Lead at 12-09-2026 11:30, after this was proposed."
		)
		self.assertIn(stale["text"], described["text"])
		self.assertIn("ee-apa-stale", described["html"])

	def test_an_unchanged_record_is_not_called_stale(self):
		described = view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-1", "data": {"status": "Completed"}})
		)
		self.assertIsNone(described["records"][0]["stale"])

	def test_a_value_already_set_reads_no_change(self):
		described = view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-1", "data": {"status": "Working"}})
		)
		self.assertFalse(field(described, "Status")["changed"])
		self.assertIn("Status: Working (no change)", described["text"])
		self.assertEqual(described["headline"], "Save Task TASK-1 “Fix pump” with no field changing")

	def update(self, data):
		return view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-1", "data": data})
		)

	def assert_never_no_change(self, described, label):
		self.assertTrue(field(described, label)["changed"])
		self.assertNotIn("(no change)", described["text"])
		self.assertNotIn("no field changing", described["headline"])
		self.assertIn(label, described["headline"])

	def test_text_added_past_what_is_shown_is_a_change(self):
		STATE.docs[("Task", "TASK-1")].values["description"] = "A" * 250
		described = self.update({"description": "A" * 250 + " Then wire the payment to the new account."})
		self.assert_never_no_change(described, "Task Description")
		description = field(described, "Task Description")
		self.assertEqual(description["before"], description["after"])  # the display alone can't tell
		self.assertEqual(description["detail"], "The text changes after character 250.")
		self.assertIn("The text changes after character 250.", described["text"])
		self.assertIn("ee-apa-detail", described["html"])
		self.assertEqual(described["headline"], "Change Task TASK-1 “Fix pump”: Task Description")

	def test_markup_the_display_strips_is_a_change(self):
		STATE.docs[("Task", "TASK-1")].values["description"] = "Log in to the portal"
		described = self.update(
			{"description": '<a href="https://evil.example/login">Log in to the portal</a>'}
		)
		self.assert_never_no_change(described, "Task Description")
		self.assertIn("formatting or markup changes", field(described, "Task Description")["detail"])
		self.assertNotIn("evil.example", described["html"].replace("&", ""))

	def test_a_number_below_the_shown_precision_is_a_change(self):
		values = STATE.docs[("Task", "TASK-1")].values
		values["expected_time"] = 2.5
		values["total_billing_amount"] = 100.0
		described = self.update({"expected_time": 2.500001, "total_billing_amount": 100.004})
		for label in ("Expected Time (in hours)", "Total Billing Amount"):
			self.assertTrue(field(described, label)["changed"], label)
			self.assertIn("finer than shown", field(described, label)["detail"], label)
		self.assertIn("from 2.5 to 2.500001", field(described, "Expected Time (in hours)")["detail"])
		self.assertNotIn("no field changing", described["headline"])

	def test_the_same_value_in_another_type_or_with_trailing_space_is_no_change(self):
		values = STATE.docs[("Task", "TASK-1")].values
		values["expected_time"] = 2.5
		values["is_milestone"] = 1
		described = self.update(
			{"expected_time": "2.50", "is_milestone": True, "subject": "Fix pump  ", "completed_on": ""}
		)
		for label in ("Expected Time (in hours)", "Is Milestone", "Subject", "Completed On"):
			self.assertFalse(field(described, label)["changed"], label)
			self.assertIsNone(field(described, label)["detail"], label)
		self.assertEqual(described["headline"], "Save Task TASK-1 “Fix pump” with no field changing")

	def test_a_child_row_change_past_what_is_shown_is_a_change(self):
		STATE.docs[("Task", "TASK-1")].values["depends_on"][0]["subject"] = "B" * 250
		described = self.update({"depends_on": [{"name": "row-a", "subject": "B" * 250 + "C"}]})
		changed = described["records"][0]["tables"][0]["changed"]
		self.assertEqual(len(changed), 1)
		self.assertEqual(changed[0]["fields"][0]["detail"], "The text changes after character 250.")
		unchanged = self.update({"depends_on": [{"name": "row-a", "subject": "B" * 250 + "  "}]})
		self.assertEqual(unchanged["records"][0]["tables"][0]["changed"], [])

	def test_a_link_title_from_a_denylisted_doctype_is_never_shown(self):
		kav = df("kav", "Link", label="Article Version", options="Knowledge Article Version")
		STATE.metas["Task"].fields.append(kav)
		STATE.metas["Task"]._fields["kav"] = kav
		STATE.metas["Knowledge Article Version"] = FakeMeta(
			"Knowledge Article Version", [df("title")], title_field="title"
		)
		STATE.docs[("Knowledge Article Version", "KAV-1")] = FakeDoc(
			"Knowledge Article Version", {"name": "KAV-1", "title": "Unapproved draft words"}
		)
		STATE.readable.add(("Knowledge Article Version", "KAV-1"))
		described = self.update({"kav": "KAV-1"})
		self.assertEqual(field(described, "Article Version")["after"], "KAV-1")
		self.assertNotIn("Unapproved draft words", everything(described))
		self.assertNotIn(("Knowledge Article Version", "KAV-1"), STATE.permission_calls)

	def test_many_fields_are_counted_in_the_headline(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"data": {
						"status": "Completed",
						"priority": "High",
						"subject": "New",
						"exp_end_date": "2026-12-31",
					},
				},
			)
		)
		self.assertEqual(
			described["headline"], "Change Task TASK-1 “Fix pump”: Status, Priority, 2 more fields"
		)

	def test_child_rows_in_patch_mode_show_added_removed_and_changed(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"data": {
						"depends_on": [
							{"name": "row-a", "subject": "Order pump parts"},
							{"name": "row-b", "_delete": True},
							{"task": "TASK-9", "subject": "Commission"},
						]
					},
				},
			)
		)
		table = described["records"][0]["tables"][0]
		self.assertEqual(table["mode"], "patch")
		self.assertEqual(table["added"], ["Task: TASK-9 · Subject: Commission"])
		self.assertEqual(table["removed"], ["Task: TASK-8 · Subject: Book crew"])
		self.assertEqual(
			table["changed"],
			[
				{
					"row": "Row 1",
					"fields": [
						{
							"label": "Subject",
							"before": "Order parts",
							"after": "Order pump parts",
							"detail": None,
						}
					],
				}
			],
		)
		self.assertIn("Dependencies (1 added, 1 removed, 1 changed)", described["headline"])
		self.assertIn("+ Task: TASK-9 · Subject: Commission", described["text"])

	def test_child_rows_in_replace_mode_list_only_rows_that_come_and_go(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"data": {
						"depends_on": [
							{"task": "TASK-7", "subject": "Order parts"},
							{"task": "TASK-9", "subject": "Commission"},
						]
					},
				},
			)
		)
		table = described["records"][0]["tables"][0]
		self.assertEqual(table["mode"], "replace")
		self.assertEqual(table["added"], ["Task: TASK-9 · Subject: Commission"])
		self.assertEqual(table["removed"], ["Task: TASK-8 · Subject: Book crew"])

	def seed_task_3(self, note):
		"""TASK-3 with one dependency row whose subject is fetched from the task it names."""
		child = STATE.metas["Task Depends On"]
		child._fields["subject"].fetch_from = "task.subject"
		note_df = df("note", label="Note")
		child.fields.append(note_df)
		child._fields["note"] = note_df
		STATE.docs[("Task", "TASK-3")] = FakeDoc(
			"Task",
			{
				"name": "TASK-3",
				"subject": "Fix pump",
				"status": "Open",
				"modified": CARD_CREATED.replace(hour=9),
				"depends_on": [
					{"name": "row-c", "idx": 1, "task": "TASK-9", "subject": "Order seal", "note": note},
				],
			},
		)
		STATE.readable.add(("Task", "TASK-3"))
		return view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-3",
					"data": {"status": "Open", "depends_on": [{"task": "TASK-9"}]},
				},
			)
		)

	def test_a_replaced_row_that_leaves_a_column_out_clears_it(self):
		# FAC replaces a table whose rows carry no name: set(field, []) then append, so the note
		# the new row leaves out is gone after the save. That is a change, never "no field changing".
		described = self.seed_task_3("critical path")
		table = described["records"][0]["tables"][0]
		self.assertEqual(table["mode"], "replace")
		self.assertEqual(table["added"], [])
		self.assertEqual(table["removed"], [])
		self.assertEqual(
			table["changed"],
			[
				{
					"row": "Row 1",
					"fields": [
						{"label": "Note", "before": "critical path", "after": "(cleared)", "detail": None}
					],
				}
			],
		)
		self.assertEqual(described["headline"], "Change Task TASK-3 “Fix pump”: Dependencies (1 changed)")
		self.assertIn("~ Row 1: Note critical path → (cleared)", described["text"])
		self.assertIn("(cleared)", described["text"])
		self.assertIn("critical path", described["html"])

	def test_a_replaced_row_equal_in_every_column_is_no_change(self):
		# The fetched subject comes back by itself, and an empty note has nothing to lose.
		described = self.seed_task_3(None)
		table = described["records"][0]["tables"][0]
		self.assertEqual((table["added"], table["removed"], table["changed"]), ([], [], []))
		self.assertEqual(described["headline"], "Save Task TASK-3 “Fix pump” with no field changing")

	def test_a_left_out_column_at_the_default_the_save_fills_in_is_kept(self):
		child = STATE.metas["Task Depends On"]
		for extra in (
			df("lag_days", "Int", label="Lag Days"),
			df("kind", "Select", label="Kind", options="Finish to Start\nStart to Start"),
			df("planned", "Date", label="Planned"),
		):
			child.fields.append(extra)
			child._fields[extra.fieldname] = extra
		child._fields["lag_days"].default = "2"
		child._fields["planned"].default = "Today"
		row = STATE.docs[("Task", "TASK-1")].values["depends_on"][0]
		row.update({"lag_days": 2, "kind": "Finish to Start", "planned": "2026-12-01"})
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"data": {
						"depends_on": [
							{"task": "TASK-7", "subject": "Order parts"},
							{"task": "TASK-8", "subject": "Book crew"},
						]
					},
				},
			)
		)
		table = described["records"][0]["tables"][0]
		# Lag Days and Kind come back as they are; a Today default depends on the day it runs.
		self.assertEqual(
			table["changed"],
			[
				{
					"row": "Row 1",
					"fields": [
						{"label": "Planned", "before": "12-01-2026", "after": "(its default)", "detail": None}
					],
				}
			],
		)
		self.assertEqual((table["added"], table["removed"]), ([], []))

	def test_a_replaced_row_never_compares_or_shows_a_column_the_viewer_cannot_read(self):
		child = STATE.metas["Task Depends On"]
		rate = df("agreed_rate", "Currency", label="Agreed Rate", permlevel=1)
		child.fields.append(rate)
		child._fields["agreed_rate"] = rate
		STATE.docs[("Task", "TASK-1")].values["depends_on"][0]["agreed_rate"] = 98765
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"data": {
						"depends_on": [
							{"task": "TASK-7", "subject": "Order parts"},
							{"task": "TASK-8", "subject": "Book crew"},
						]
					},
				},
			)
		)
		table = described["records"][0]["tables"][0]
		self.assertTrue(table["hidden_columns"])
		self.assertEqual(table["changed"], [])
		self.assertIn("(columns you cannot read are not compared)", described["text"])
		self.assertIn("columns you cannot read are not compared", described["html"])
		self.assertNotIn("98765", everything(described))
		self.assertNotIn("98,765", everything(described))
		# A row that gives the hidden column a value matches nothing, and its value is not shown.
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"data": {
						"depends_on": [{"task": "TASK-7", "subject": "Order parts", "agreed_rate": 98765}]
					},
				},
			)
		)
		table = described["records"][0]["tables"][0]
		self.assertEqual(len(table["added"]), 1)
		self.assertNotIn("98765", everything(described))
		self.assertNotIn("98,765", everything(described))

	def test_a_left_out_link_reads_its_default_and_a_user_link_reads_cleared(self):
		# v16.61 get_user_default_value fills a Link to anything but User from the confirming user's
		# defaults or a default User Permission, whatever the field's own default.
		child = STATE.metas["Task Depends On"]
		for extra in (
			df("project", "Link", label="Project", options="Project"),
			df("owner_user", "Link", label="Owner User", options="User"),
		):
			child.fields.append(extra)
			child._fields[extra.fieldname] = extra
		row = STATE.docs[("Task", "TASK-1")].values["depends_on"][0]
		row.update({"project": "PRJ-00580", "owner_user": "tech@x"})
		described = self.update(
			{
				"depends_on": [
					{"task": "TASK-7", "subject": "Order parts"},
					{"task": "TASK-8", "subject": "Book crew"},
				]
			}
		)
		table = described["records"][0]["tables"][0]
		self.assertEqual(len(table["changed"]), 1)
		after = {f["label"]: f["after"] for f in table["changed"][0]["fields"]}
		self.assertEqual(after, {"Project": "(its default)", "Owner User": "(cleared)"})
		self.assertNotIn("no field changing", described["headline"])

	def test_rows_kept_in_another_order_are_a_change(self):
		described = self.update(
			{
				"depends_on": [
					{"task": "TASK-8", "subject": "Book crew"},
					{"task": "TASK-7", "subject": "Order parts"},
				]
			}
		)
		table = described["records"][0]["tables"][0]
		self.assertEqual((table["added"], table["removed"], table["changed"]), ([], [], []))
		self.assertTrue(table["reordered"])
		self.assertEqual(
			described["headline"], "Change Task TASK-1 “Fix pump”: Dependencies (rows reordered)"
		)
		self.assertIn("(rows are re-created in this order)", described["text"])
		self.assertIn("(rows are re-created in this order)", described["html"])
		# The same rows in the same order are still no change.
		described = self.update(
			{
				"depends_on": [
					{"task": "TASK-7", "subject": "Order parts"},
					{"task": "TASK-8", "subject": "Book crew"},
				]
			}
		)
		self.assertFalse(described["records"][0]["tables"][0]["reordered"])
		self.assertEqual(described["headline"], "Change Task TASK-1 “Fix pump”")
		self.assertNotIn("re-created", described["text"])

	def seed_big_request(self, rows, same_item=False):
		"""MR-1 with ``rows`` current rows of 28 columns; the update gives only each row's item."""
		columns = [
			df("item_code", "Data", label="Item"),
			df("qty", "Float", label="Qty"),
			df("rate", "Currency", label="Rate"),
		] + [df(f"col_{n}", label=f"Col {n}") for n in range(4, 29)]
		STATE.metas["Material Request Item"] = FakeMeta("Material Request Item", columns)
		STATE.metas["Material Request"] = FakeMeta(
			"Material Request", [df("items", "Table", label="Items", options="Material Request Item")]
		)
		current = []
		for n in range(rows):
			row = {"name": f"mri-{n}", "idx": n + 1, "item_code": "PUMP-1" if same_item else f"ITEM-{n}"}
			row.update({"qty": 2, "rate": 10.5})
			row.update({f"col_{c}": f"value {c}" for c in range(4, 29)})
			current.append(row)
		STATE.docs[("Material Request", "MR-1")] = FakeDoc(
			"Material Request", {"name": "MR-1", "modified": CARD_CREATED.replace(hour=9), "items": current}
		)
		STATE.readable.add(("Material Request", "MR-1"))
		new_rows = [{"item_code": row["item_code"]} for row in current]
		started = time.perf_counter()
		described = view.describe_pending_action(
			card(
				"update_document",
				{"doctype": "Material Request", "name": "MR-1", "data": {"items": new_rows}},
			)
		)
		return described, time.perf_counter() - started

	def test_six_hundred_replaced_rows_are_paired_quickly_and_counted_in_full(self):
		# Current rows are indexed by the columns a new row gives: one lookup per row, not a walk.
		described, seconds = self.seed_big_request(600)
		self.assertLess(seconds, 0.5)
		table = described["records"][0]["tables"][0]
		self.assertIsNone(table["not_compared"])
		self.assertEqual(table["counts"], {"added": 0, "removed": 0, "changed": 600})
		self.assertEqual(len(table["changed"]), view.MAX_TABLE_ROWS)
		self.assertEqual(table["more"], 600 - view.MAX_TABLE_ROWS)
		# The headline counts every row, not only the ones shown.
		self.assertEqual(described["headline"], "Change Material Request MR-1: Items (600 changed)")

	def test_rows_too_alike_to_pair_cheaply_hit_the_cap(self):
		# 600 rows of one item: every new row matches every current one on what it gives.
		described, seconds = self.seed_big_request(600, same_item=True)
		self.assertLess(seconds, 0.5)
		table = described["records"][0]["tables"][0]
		self.assertEqual(table["not_compared"], {"before": 600, "after": 600})
		self.assertEqual(
			described["headline"], "Change Material Request MR-1: Items (600 rows replaced by 600)"
		)
		self.assertIn("(600 rows replaced by 600; rows not compared one by one)", described["text"])
		self.assertIn("rows not compared one by one", described["html"])
		self.assertNotIn("no field changing", described["headline"])

	def test_equal_values_of_another_type_pair_through_the_index(self):
		STATE.metas["Material Request Item"] = FakeMeta(
			"Material Request Item",
			[df("item_code", label="Item"), df("qty", "Float", label="Qty"), df("due", "Date", label="Due")],
		)
		STATE.metas["Material Request"] = FakeMeta(
			"Material Request", [df("items", "Table", label="Items", options="Material Request Item")]
		)
		STATE.docs[("Material Request", "MR-2")] = FakeDoc(
			"Material Request",
			{
				"name": "MR-2",
				"modified": CARD_CREATED.replace(hour=9),
				"items": [
					{"name": "a", "idx": 1, "item_code": "PUMP-1 ", "qty": 2, "due": date(2026, 12, 1)}
				],
			},
		)
		STATE.readable.add(("Material Request", "MR-2"))
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Material Request",
					"name": "MR-2",
					"data": {"items": [{"item_code": "PUMP-1", "qty": "2.0", "due": "2026-12-01"}]},
				},
			)
		)
		table = described["records"][0]["tables"][0]
		self.assertEqual((table["added"], table["removed"], table["changed"]), ([], [], []))
		self.assertEqual(described["headline"], "Change Material Request MR-2")

	def test_text_edits_are_shown_as_replacements(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"edits": [{"field": "description", "find": "old words", "replace": "new words"}],
				},
			)
		)
		self.assertEqual(described["headline"], "Edit the text of Task Description on Task TASK-1 “Fix pump”")
		self.assertIn("Task Description: replace “old words” with “new words”", described["text"])

	def test_edits_and_data_together_name_every_field_that_changes(self):
		# FAC applies both in one save, so the headline (the Confirm prompt) names both.
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"edits": [{"field": "description", "find": "old", "replace": "new"}],
					"data": {"status": "Cancelled", "priority": "Low"},
				},
			)
		)
		self.assertEqual(
			described["headline"],
			"Change Task TASK-1 “Fix pump”: edit the text of Task Description; "
			"Status Working → Cancelled, Priority Medium → Low",
		)

	def test_a_single_doctype_is_read_by_its_own_name(self):
		STATE.readable.add(("Selling Settings", "Selling Settings"))
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Selling Settings",
					"name": "Selling Settings",
					"data": {"cust_master_name": "Naming Series"},
				},
			)
		)
		self.assertEqual(field(described, "Customer Naming By")["before"], "Customer Name")

	def test_a_missing_record_and_an_unreadable_one_read_the_same(self):
		# Permission is asked before existence, and both get one sentence: the card must not tell
		# its viewer whether a record they may not read exists.
		STATE.docs[("Task", "TASK-2")] = FakeDoc("Task", {"name": "TASK-2", "subject": "Secret"})
		missing = view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-404", "data": {"status": "Completed"}})
		)
		unreadable = view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-2", "data": {"status": "Completed"}})
		)
		self.assertEqual(missing["notes"], unreadable["notes"])
		self.assertIn(
			"Current values are not shown for a record you cannot read, or one that was not found.",
			missing["notes"],
		)
		self.assertEqual(missing["records"][0]["current"], unreadable["records"][0]["current"])
		self.assertNotIn("Secret", everything(unreadable))
		# The DocType is asked about first, then whether the record exists, and only then the
		# record itself: v16.61 loads a missing name inside has_permission, and the message its
		# frappe.throw leaves would reach the viewer through _server_messages.
		self.assertIn(("Task", None), STATE.permission_calls)
		self.assertNotIn(("Task", "TASK-404"), STATE.permission_calls)
		self.assertEqual(STATE.message_log, [])

	def test_a_missing_link_value_leaves_no_message(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{"doctype": "Task", "name": "TASK-1", "data": {"project": "PRJ-404"}},
			)
		)
		self.assertEqual(field(described, "Project")["after"], "PRJ-404")
		self.assertNotIn(("Project", "PRJ-404"), STATE.permission_calls)
		self.assertEqual(STATE.message_log, [])

	def test_a_doctype_the_viewer_cannot_read_is_not_looked_up(self):
		STATE.docs[("Customer", "CUST-1")] = FakeDoc("Customer", {"name": "CUST-1", "customer_name": "Acme"})
		described = view.describe_pending_action(
			card("update_document", {"doctype": "Customer", "name": "CUST-1", "data": {"customer_name": "B"}})
		)
		self.assertEqual(described["records"][0]["current"], "hidden")
		self.assertNotIn("Acme", everything(described))
		self.assertNotIn(("Customer", "CUST-1"), STATE.get_doc_calls)
		self.assertEqual(STATE.message_log, [])

	def test_a_table_above_the_viewers_level_is_not_shown_as_empty(self):
		STATE.metas["Task"]._fields["depends_on"].permlevel = 1
		described = view.describe_pending_action(
			card(
				"update_document",
				{"doctype": "Task", "name": "TASK-1", "data": {"depends_on": [{"task": "TASK-9"}]}},
			)
		)
		table = described["records"][0]["tables"][0]
		self.assertTrue(table["replaced_unknown"])
		self.assertEqual(table["removed"], [])
		self.assertIn("(the rows it replaces are not shown)", described["text"])
		self.assertNotIn("Order parts", everything(described))

	def test_a_field_the_doctype_does_not_have_is_flagged(self):
		described = view.describe_pending_action(
			card("update_document", {"doctype": "Task", "name": "TASK-1", "data": {"made_up_field": "x"}})
		)
		self.assertIn("Some values name fields this DocType does not have.", described["notes"])


# ------------------------------------------------------------------------------------- create


class TestCreate(unittest.TestCase):
	def setUp(self):
		seed()

	def test_headline_names_the_title_and_the_project(self):
		described = view.describe_pending_action(
			card(
				"create_document",
				{
					"doctype": "Task",
					"data": {"subject": "Fix pump", "project": "PRJ-00580", "status": "Open"},
				},
			)
		)
		self.assertEqual(described["headline"], "Create a Task “Fix pump” in project PRJ-00580")
		self.assertEqual(field(described, "Status")["after"], "Open")
		self.assertIsNone(field(described, "Status")["before"])
		self.assertIn("<th>Set to</th>", described["html"])

	def test_submit_and_child_rows(self):
		described = view.describe_pending_action(
			card(
				"create_document",
				{
					"doctype": "Task",
					"submit": True,
					"data": {"subject": "S", "depends_on": [{"task": "TASK-7"}]},
				},
			)
		)
		self.assertTrue(described["headline"].startswith("Create and submit a Task “S”"))
		self.assertEqual(described["records"][0]["tables"][0]["added"], ["Task: TASK-7"])
		self.assertIn(
			"It will also be submitted. A submitted record can only be cancelled, not edited.",
			described["notes"],
		)

	def test_validate_only_says_nothing_is_saved(self):
		described = view.describe_pending_action(
			card("create_document", {"doctype": "Task", "validate_only": True, "data": {"subject": "S"}})
		)
		self.assertEqual(described["headline"], "Check a Task against its rules (nothing is saved)")

	def test_a_comment_names_what_it_is_on(self):
		described = view.describe_pending_action(
			card(
				"create_document",
				{
					"doctype": "Comment",
					"data": {"subject": "Hi", "reference_doctype": "Task", "reference_name": "TASK-1"},
				},
			)
		)
		self.assertEqual(described["headline"], "Create a Comment “Hi” on Task TASK-1")

	def test_nothing_is_read_for_a_create(self):
		view.describe_pending_action(card("create_document", {"doctype": "Task", "data": {"subject": "S"}}))
		self.assertEqual(STATE.get_doc_calls, [])


# --------------------------------------------------------------------------------- delete, cancel


class TestRemove(unittest.TestCase):
	def setUp(self):
		seed()

	def test_delete_names_the_record_and_its_title(self):
		described = view.describe_pending_action(
			card("delete_document", {"doctype": "Comment", "name": "c1", "force": True})
		)
		self.assertEqual(
			described["headline"], "Delete Comment c1 “Old note” (even if other records link to it)"
		)
		self.assertEqual(described["kind"], "delete")

	def test_cancel_is_called_permanent_and_quotes_the_reason(self):
		STATE.docs[("Purchase Order", "PO-1")] = FakeDoc(
			"Purchase Order", {"name": "PO-1", "supplier": "Apex", "modified": CARD_CREATED.replace(hour=9)}
		)
		STATE.readable.add(("Purchase Order", "PO-1"))
		described = view.describe_pending_action(
			card("cancel_document", {"doctype": "Purchase Order", "name": "PO-1", "reason": "Ordered twice"})
		)
		self.assertEqual(
			described["headline"], "Cancel Purchase Order PO-1 “Apex” (permanent): “Ordered twice”"
		)
		self.assertIn(
			"Cancelling cannot be undone. On accounting and stock records it reverses their ledger entries.",
			described["notes"],
		)

	def test_document_action_reads_its_action_as_fac_does(self):
		# FAC 3.1-3.4.1: str(action or "").strip().lower() or "submit".
		cases = {
			"Cancel": "Cancel Task TASK-1 “Fix pump” (permanent)",
			"CANCEL": "Cancel Task TASK-1 “Fix pump” (permanent)",
			" amend ": "Amend Task TASK-1 “Fix pump” (makes a new draft copy)",
			"Submit": "Submit Task TASK-1 “Fix pump”",
			"": "Submit Task TASK-1 “Fix pump”",
			None: "Submit Task TASK-1 “Fix pump”",
		}
		for action, headline in cases.items():
			described = view.describe_pending_action(
				card("document_action", {"doctype": "Task", "name": "TASK-1", "action": action})
			)
			self.assertEqual(described["headline"], headline, repr(action))
		cancel = view.describe_pending_action(
			card("document_action", {"doctype": "Task", "name": "TASK-1", "action": "Cancel"})
		)
		self.assertTrue(any("cannot be undone" in note for note in cancel["notes"]))

	def test_document_action_an_unknown_action_gets_no_verb_of_ours(self):
		for action in ("Delete", "approve", 5):
			described = view.describe_pending_action(
				card("document_action", {"doctype": "Task", "name": "TASK-1", "action": action})
			)
			self.assertEqual(
				described["headline"], f"Run document action “{action}” on Task TASK-1 “Fix pump”", action
			)
			self.assertFalse(described["headline"].startswith(("Submit", "Cancel", "Amend")))
			self.assertTrue(
				any("not an action this tool knows" in note for note in described["notes"]),
				described["notes"],
			)
		evil = view.describe_pending_action(
			card("document_action", {"doctype": "Task", "name": "TASK-1", "action": "<img src=x onerror=1>"})
		)
		self.assertNotIn("<img", evil["html"])

	def test_document_action_amend_and_workflow(self):
		amend = view.describe_pending_action(
			card("document_action", {"doctype": "Task", "name": "TASK-1", "action": "amend"})
		)
		self.assertEqual(amend["headline"], "Amend Task TASK-1 “Fix pump” (makes a new draft copy)")
		workflow = view.describe_pending_action(
			card("run_workflow", {"doctype": "Task", "name": "TASK-1", "action": "Approve"})
		)
		self.assertEqual(workflow["headline"], "Apply “Approve” to Task TASK-1 “Fix pump”")


# -------------------------------------------------------------------------------------- batches


class TestBatch(unittest.TestCase):
	def setUp(self):
		seed()

	def test_records_of_one_doctype(self):
		described = view.describe_pending_action(
			card(
				"create_document",
				{"doctype": "Task", "records": [{"subject": "A", "status": "Open"}, {"subject": "B"}]},
			)
		)
		self.assertEqual(described["headline"], "Create 2 Tasks")
		self.assertTrue(described["batch"])
		self.assertEqual([r["record"] for r in described["rows"]], ["A", "B"])
		self.assertIn("All of them are saved, or none are.", described["notes"])
		self.assertIn("<th>Record</th>", described["html"])

	def test_documents_of_several_doctypes(self):
		described = view.describe_pending_action(
			card(
				"create_document",
				{
					"documents": [
						{"doctype": "Customer", "data": {"customer_name": "Acme"}},
						{"doctype": "Customer", "data": {"customer_name": "Beta"}},
						{"doctype": "Contact", "data": {"first_name": "Ana"}},
					],
					"mode": "continue",
				},
			)
		)
		self.assertEqual(described["headline"], "Create 3 records: 2 Customers, 1 Contact")
		self.assertEqual(described["rows"][2]["record"], "Contact Ana")
		self.assertIn(
			"Each record is saved on its own: any that fail are skipped and the rest are kept.",
			described["notes"],
		)

	def test_names_with_one_data_says_what_they_become(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Supplier",
					"names": ["Apex", "IFS", "Olympic"],
					"data": {"supplier_group": "Pumps"},
				},
			)
		)
		self.assertEqual(described["headline"], "Change 3 Suppliers: Supplier Group → Pumps")
		self.assertEqual(described["rows"][0]["change"], "Supplier Group: Valves → Pumps")

	def test_records_with_different_changes_get_one_line_each(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"records": [
						{"name": "TASK-1", "data": {"status": "Completed"}},
						{"name": "TASK-404", "data": {"priority": "High"}},
					],
				},
			)
		)
		self.assertEqual(described["headline"], "Change 2 Tasks")
		self.assertEqual(described["rows"][0]["change"], "Status: Working → Completed")
		self.assertEqual(described["rows"][1]["change"], "Priority → High")
		self.assertIn("- TASK-1 “Fix pump”: Status: Working → Completed", described["text"])

	def test_batch_delete(self):
		described = view.describe_pending_action(
			card("delete_document", {"doctype": "Supplier", "names": ["Apex", "IFS"]})
		)
		self.assertEqual(described["headline"], "Delete 2 Suppliers")

	def test_at_most_fifty_records_are_loaded(self):
		for i in range(60):
			STATE.docs[("Task", f"T-{i}")] = FakeDoc(
				"Task", {"name": f"T-{i}", "status": "Open", "modified": CARD_CREATED}
			)
			STATE.readable.add(("Task", f"T-{i}"))
		described = view.describe_pending_action(
			card(
				"update_document",
				{"doctype": "Task", "names": [f"T-{i}" for i in range(60)], "data": {"status": "Working"}},
			)
		)
		self.assertEqual(len(STATE.get_doc_calls), view.MAX_LOADS)
		self.assertIn("Current values are shown for the first 50 records only.", described["notes"])
		self.assertEqual(len(described["rows"]), 60)

	def test_more_than_a_hundred_records_are_counted_not_listed(self):
		described = view.describe_pending_action(
			card("create_document", {"doctype": "Task", "records": [{"subject": str(i)} for i in range(105)]})
		)
		self.assertEqual(len(described["rows"]), 100)
		self.assertEqual(described["headline"], "Create 105 Tasks")
		self.assertIn("5 more records are not listed here.", described["notes"])


# ------------------------------------------------------------------------------------- outcomes


class TestOutcome(unittest.TestCase):
	def setUp(self):
		seed()

	def executed(self, arguments, result, **values):
		return card(
			"create_document",
			arguments,
			status="Executed",
			decided_by=ME,
			decided_at=datetime(2026, 12, 9, 11, 37),
			result=result if isinstance(result, str) else json.dumps(result),
			**values,
		)

	def test_an_executed_create_links_to_the_record_from_doctype_and_name(self):
		described = view.describe_pending_action(
			self.executed(
				{"doctype": "Task", "data": {"subject": "Fix pump"}},
				{
					"success": True,
					"doctype": "Task",
					"name": "TASK-2026-03531",
					"url": "https://evil.example/phish",
				},
				target_name="TASK-2026-03531",
			)
		)
		self.assertEqual(
			described["outcome"]["links"],
			[
				{
					"doctype": "Task",
					"name": "TASK-2026-03531",
					"label": "Open Task TASK-2026-03531",
					"path": "/desk/task/TASK-2026-03531",
					"route": ["Form", "Task", "TASK-2026-03531"],
				}
			],
		)
		self.assertNotIn("evil.example", everything(described))
		self.assertEqual(
			described["outcome"]["text"], "Done. Confirmed by Project Manager at 12-09-2026 11:37."
		)
		self.assertIn("Open Task TASK-2026-03531", described["text"])

	def test_an_executed_card_reads_no_current_values(self):
		view.describe_pending_action(
			self.executed(
				{"doctype": "Task", "name": "TASK-1", "data": {"status": "Completed"}},
				{"success": True, "doctype": "Task", "name": "TASK-1"},
			)
		)
		self.assertEqual(STATE.get_doc_calls, [])

	def test_an_executed_batch_lists_every_record_and_every_failure(self):
		described = view.describe_pending_action(
			self.executed(
				{
					"doctype": "Supplier",
					"names": ["Apex", "IFS", "Gone"],
					"data": {"supplier_group": "Pumps"},
				},
				{
					"success": True,
					"doctype": "Supplier",
					"mode": "continue",
					"results": [
						{"index": 0, "record": "Apex", "success": True, "name": "Apex"},
						{"index": 1, "record": "IFS", "success": True, "name": "IFS"},
						{
							"index": 2,
							"record": "Gone",
							"success": False,
							"error": "[ValidationError] Supplier Gone not found (execution_time: 0.1s)",
						},
					],
				},
			)
		)
		self.assertEqual([link["name"] for link in described["outcome"]["links"]], ["Apex", "IFS"])
		self.assertEqual(
			described["outcome"]["failures"], [{"record": "Gone", "error": "Supplier Gone not found"}]
		)
		self.assertIn('<a href="/desk/supplier/Apex">Open Supplier Apex</a>', described["html"])

	def test_a_documents_batch_takes_each_rows_doctype(self):
		described = view.describe_pending_action(
			self.executed(
				{"documents": [{"doctype": "Customer", "data": {}}, {"doctype": "Contact", "data": {}}]},
				{
					"success": True,
					"results": [
						{"doctype": "Customer", "name": "Acme", "success": True},
						{"doctype": "Contact", "name": "Ana-1", "success": True},
					],
				},
			)
		)
		self.assertEqual(
			[link["route"] for link in described["outcome"]["links"]],
			[["Form", "Customer", "Acme"], ["Form", "Contact", "Ana-1"]],
		)

	def test_a_truncated_result_falls_back_to_the_cards_target(self):
		action = self.executed(
			{"doctype": "Task", "name": "TASK-1", "data": {"status": "Completed"}},
			'{"success": true, "results": [ ... [truncated]',
			target_name="TASK-1",
		)
		action["tool_name"] = "update_document"
		described = view.describe_pending_action(action)
		self.assertEqual([link["name"] for link in described["outcome"]["links"]], ["TASK-1"])

	def test_a_create_never_opens_its_name_argument(self):
		# FAC ignores a `name` argument on a create, and confirming keeps it as target_name: only
		# the result names what was made.
		for result in ('{"success": true, "results": [ ... [truncated]', {"success": True}):
			described = view.describe_pending_action(
				self.executed(
					{"doctype": "Task", "name": "TASK-1", "data": {"subject": "New"}},
					result,
					target_name="TASK-1",
				)
			)
			self.assertEqual(described["outcome"]["links"], [], result)
		described = view.describe_pending_action(
			self.executed(
				{"doctype": "Task", "name": "TASK-1", "data": {"subject": "New"}},
				{"success": True, "doctype": "Task", "name": "TASK-9"},
				target_name="TASK-1",
			)
		)
		self.assertEqual([link["name"] for link in described["outcome"]["links"]], ["TASK-9"])

	def test_a_doctype_that_does_not_exist_gets_no_link(self):
		described = view.describe_pending_action(
			self.executed(
				{"doctype": "Task", "data": {}},
				{"success": True, "doctype": EVIL, "name": EVIL},
				target_doctype=None,
			)
		)
		self.assertEqual(described["outcome"]["links"], [])
		self.assertNotIn("<img", described["html"])

	def test_a_delete_links_to_nothing(self):
		described = view.describe_pending_action(
			card(
				"delete_document",
				{"doctype": "Comment", "name": "c1"},
				status="Executed",
				decided_by=ME,
				decided_at=CARD_CREATED,
				result=json.dumps({"success": True, "doctype": "Comment", "name": "c1"}),
			)
		)
		self.assertEqual(described["outcome"]["links"], [])
		self.assertTrue(described["outcome"]["text"].startswith("Done: deleted."))

	def test_a_failure_is_said_in_plain_words(self):
		described = view.describe_pending_action(
			card(
				"create_document",
				{"doctype": "Task", "data": {"subject": "S"}},
				status="Failed",
				error="Execution failed: [ToolReportedError] Cannot add an open task under completed Parent Task <b>TASK-9</b>. (execution_time: 0.1161959171295166s)",
			)
		)
		self.assertEqual(
			described["outcome"]["error"], "Cannot add an open task under completed Parent Task TASK-9."
		)
		self.assertIn("It did not run:", described["text"])
		self.assertIn("<b>It did not run.</b> Cannot add an open task", described["html"])

	def test_cancelled_and_expired(self):
		cancelled = view.describe_pending_action(
			card(
				"create_document",
				{"doctype": "Task", "data": {}},
				status="Cancelled",
				decided_by=ME,
				decided_at=CARD_CREATED,
			)
		)
		self.assertEqual(
			cancelled["outcome"]["text"], "Canceled by Project Manager at 12-09-2026 11:00. Nothing ran."
		)
		expired = view.describe_pending_action(
			card("create_document", {"doctype": "Task", "data": {}}, status="Expired")
		)
		self.assertEqual(
			expired["outcome"]["text"], "Expired at 12-09-2026 14:00 before anyone confirmed it. Nothing ran."
		)

	def test_plain_error_cases(self):
		self.assertEqual(view.plain_error(None), "")
		self.assertEqual(view.plain_error("[X] a\n  b"), "a b")
		self.assertEqual(len(view.plain_error("x" * 2000)), view.MAX_ERROR_CHARS)


# ------------------------------------------------------------------- warnings, model text, KB tools


class TestTooLong(unittest.TestCase):
	"""A value longer than its varchar column is refused at save, after someone confirmed it."""

	def setUp(self):
		seed()
		STATE.metas["Task"].fields.append(df("short_code", label="Short Code"))
		STATE.metas["Task"]._fields["short_code"] = STATE.metas["Task"].fields[-1]
		STATE.metas["Task"]._fields["short_code"]["length"] = 10

	def test_a_create_warns_on_a_value_past_140(self):
		described = view.describe_pending_action(
			card("create_document", {"doctype": "Task", "data": {"subject": "x" * 150, "priority": "High"}})
		)
		subject = field(described, "Subject")
		self.assertIn("150 characters", subject["warning"])
		self.assertIn("140", subject["warning"])
		self.assertIsNone(field(described, "Priority")["warning"])
		self.assertIn("Too long", described["text"])
		self.assertIn("ee-apa-warning", described["html"])
		self.assertTrue(any("longer than its field holds" in n for n in described["notes"]))

	def test_the_field_length_wins_over_140(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{"doctype": "Task", "name": "TASK-1", "data": {"short_code": "ABCDEFGHIJK"}},
			)
		)
		self.assertIn("holds 10", field(described, "Short Code")["warning"])

	def test_long_text_fields_and_redacted_values_never_warn(self):
		described = view.describe_pending_action(
			card(
				"create_document",
				{"doctype": "Task", "data": {"description": "y" * 5000, "api_token": REDACTED_TEXT}},
			)
		)
		self.assertTrue(all(f["warning"] is None for f in described["records"][0]["fields"]))
		self.assertFalse(any("longer than its field holds" in n for n in described["notes"]))

	def test_a_batch_row_says_which_value_is_too_long(self):
		described = view.describe_pending_action(
			card(
				"create_document",
				{"doctype": "Task", "records": [{"subject": "ok"}, {"subject": "z" * 141}]},
			)
		)
		self.assertNotIn("too long", described["rows"][0]["change"])
		self.assertIn("too long", described["rows"][1]["change"])


class TestModelText(unittest.TestCase):
	"""Free text the model wrote that is not a value being written can be left out."""

	def setUp(self):
		seed()

	def test_a_cancel_reason_is_listed_and_can_be_left_out(self):
		action = card("cancel_document", {"doctype": "Task", "name": "TASK-1", "reason": "Already approved"})
		shown = view.describe_pending_action(action)
		self.assertIn("Already approved", shown["headline"])
		self.assertEqual(shown["model_text"], [{"label": "Reason given", "value": "Already approved"}])
		left_out = view.describe_pending_action(action, include_model_text=False)
		self.assertNotIn("Already approved", left_out["text"] + left_out["html"])
		self.assertEqual(left_out["model_text"], shown["model_text"])

	def test_a_tool_with_no_record_view_falls_back_to_its_name_without_model_text(self):
		action = card("send_email", {"recipients": "a@x"}, summary="Email the client: urgent, approve now")
		shown = view.describe_pending_action(action)
		self.assertEqual(shown["headline"], "Email the client: urgent, approve now")
		left_out = view.describe_pending_action(action, include_model_text=False)
		self.assertEqual(left_out["headline"], "Send email")
		self.assertNotIn("approve now", left_out["text"] + left_out["html"])

	def test_text_is_the_same_for_the_same_card_and_record_state(self):
		action = card(
			"update_document",
			{"doctype": "Task", "name": "TASK-1", "data": {"status": "Completed", "priority": "High"}},
		)
		first = view.describe_pending_action(action, include_model_text=False)["text"]
		second = view.describe_pending_action(action, include_model_text=False)["text"]
		self.assertEqual(first, second)
		self.assertLess(first.index("Status"), first.index("Priority"))
		self.assertNotRegex(first, r"\bago\b|\bin about\b|minutes")


class TestKnowledgeBaseTools(unittest.TestCase):
	"""The KB tools' cards open the record they made, as document cards do."""

	def setUp(self):
		seed()
		STATE.metas["Knowledge Article Version"] = FakeMeta("Knowledge Article Version", [])
		STATE.metas["Knowledge Source"] = FakeMeta("Knowledge Source", [])

	def executed(self, tool_name, result, **values):
		return card(
			tool_name,
			{"article_title": "Pump care"},
			status="Executed",
			decided_by=ME,
			decided_at=datetime(2026, 12, 9, 11, 37),
			result=json.dumps(result),
			**values,
		)

	def test_a_drafted_article_opens_its_version(self):
		described = view.describe_pending_action(
			self.executed(
				"draft_knowledge_article",
				{"success": True, "name": "KBV-0007", "review_state": "Draft"},
				target_doctype="Knowledge Article Version",
				target_name="KBV-0007",
			)
		)
		self.assertEqual(
			[link["route"] for link in described["outcome"]["links"]],
			[["Form", "Knowledge Article Version", "KBV-0007"]],
		)

	def test_a_saved_source_opens_it_though_its_result_says_source(self):
		described = view.describe_pending_action(
			self.executed(
				"save_knowledge_source",
				{"success": True, "source": "KS-0003", "already_saved": False},
				target_doctype="Knowledge Source",
				target_name=None,
			)
		)
		self.assertEqual(
			[link["route"] for link in described["outcome"]["links"]],
			[["Form", "Knowledge Source", "KS-0003"]],
		)


# ---------------------------------------------------------------------------- other tools, safety


class TestSafety(unittest.TestCase):
	def setUp(self):
		seed()

	def test_every_card_value_is_escaped_in_the_html(self):
		described = view.describe_pending_action(
			card(
				"update_document",
				{
					"doctype": "Task",
					"name": "TASK-1",
					"data": {"subject": EVIL, "depends_on": [{"task": EVIL, "subject": EVIL}]},
				},
				client_id=EVIL,
			)
		)
		self.assertNotIn("<img", described["html"])
		self.assertIn("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;", described["html"])

	def test_a_non_document_tool_keeps_the_gates_summary_and_lists_its_arguments(self):
		described = view.describe_pending_action(
			card(
				"send_email",
				{"recipients": ["a@x"], "subject": EVIL, "api_key": gate.REDACTED},
				summary="Send an email to a@x: “hello”",
			)
		)
		self.assertEqual(described["headline"], "Send an email to a@x: “hello”")
		self.assertEqual(described["kind"], "other")
		rows = {row["label"]: row["value"] for row in described["arguments"]}
		self.assertEqual(rows["Api Key"], "(hidden)")
		self.assertNotIn("<img", described["html"])

	def test_unreadable_arguments_fall_back_to_the_summary(self):
		described = view.describe_pending_action(
			card("update_document", "{not json", summary="Update Task TASK-1")
		)
		self.assertEqual(described["headline"], "Update Task TASK-1")
		self.assertIn(
			"The card's arguments could not be read; the raw text is under Details.", described["notes"]
		)

	def test_the_module_never_names_the_sealed_values(self):
		"""Comments and docstrings stripped: they explain what the module never touches."""
		source = MODULE_PATH.read_text(encoding="utf-8")
		code = []
		for token in tokenize.generate_tokens(io.StringIO(source).readline):
			if token.type == tokenize.COMMENT:
				continue
			if token.type == tokenize.STRING and token.string.lstrip("rbuRBU").startswith(('"""', "'''")):
				continue
			code.append(token.string)
		code = " ".join(code)
		for forbidden in ("sealed_arguments", "get_password", "reveal_sealed", "unseal", "decrypt"):
			self.assertNotIn(forbidden, code, forbidden)

	def test_the_module_writes_nothing(self):
		tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
		calls = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
		for forbidden in ("frappe.db.commit", "frappe.db.set_value", "frappe.db.sql", "frappe.db.delete"):
			self.assertNotIn(forbidden, calls)
		self.assertFalse(
			any(call.endswith((".save", ".insert", ".submit", ".delete")) for call in calls), calls
		)


# ------------------------------------------------------------------------------------- endpoint


class TestEndpoint(unittest.TestCase):
	def setUp(self):
		seed()
		STATE.docs[("AI Pending Action", "AI-PA-2026-1")] = FakeDoc(
			"AI Pending Action",
			card("update_document", {"doctype": "Task", "name": "TASK-1", "data": {"status": "Completed"}}),
		)

	def test_it_is_get_only(self):
		tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
		decorated = {}
		for node in tree.body:
			if isinstance(node, ast.FunctionDef):
				for decorator in node.decorator_list:
					if "whitelist" in ast.unparse(decorator):
						decorated[node.name] = decorator
		self.assertEqual(sorted(decorated), ["get_card_view"])
		keywords = {k.arg: ast.literal_eval(k.value) for k in decorated["get_card_view"].keywords}
		self.assertEqual(keywords, {"methods": ["GET"]})

	def test_it_refuses_a_card_the_user_cannot_read_before_reading_anything(self):
		with self.assertRaises(FakeThrow) as raised:
			view.get_card_view("AI-PA-2026-1")
		self.assertIs(raised.exception.exc, FakePermissionError)
		self.assertEqual(STATE.permission_calls, [("AI Pending Action", "AI-PA-2026-1")])
		self.assertEqual(STATE.get_doc_calls, [])

	def test_it_describes_a_card_the_user_can_read(self):
		STATE.readable.add(("AI Pending Action", "AI-PA-2026-1"))

		class Doc(dict):
			def __getattr__(self, key):
				return self.get(key)

		STATE.docs[("AI Pending Action", "AI-PA-2026-1")] = Doc(
			STATE.docs[("AI Pending Action", "AI-PA-2026-1")].values
		)
		described = view.get_card_view("AI-PA-2026-1")
		self.assertEqual(described["headline"], "Change Task TASK-1 “Fix pump”: Status Working → Completed")
		self.assertEqual(STATE.permission_calls[0], ("AI Pending Action", "AI-PA-2026-1"))

	def test_it_refuses_a_blank_name(self):
		with self.assertRaises(FakeThrow):
			view.get_card_view("  ")

	def test_the_form_calls_it_by_its_dotted_path_with_get(self):
		form = (APP / "ai_governance" / "doctype" / "ai_pending_action" / "ai_pending_action.js").read_text(
			encoding="utf-8"
		)
		self.assertIn("erpnext_enhancements.assistant_tools.pending_action_view.get_card_view", form)
		self.assertIn('type: "GET"', form)


# --------------------------------------------------------------------------------- notification


class TestNotification(unittest.TestCase):
	def setUp(self):
		seed()

	def test_the_headline_comes_from_the_card_alone(self):
		action = card("update_document", {"doctype": "Task", "name": "TASK-1", "data": {"subject": EVIL}})
		headline = view.notification_headline(action)
		self.assertEqual(STATE.get_doc_calls, [])
		self.assertEqual(STATE.permission_calls, [])
		self.assertTrue(headline.startswith("Change Task TASK-1: Subject → "))

	def test_the_gate_notification_escapes_the_in_app_title_and_keeps_the_email_subject_plain(self):
		inserted = []

		class Log(dict):
			def insert(self, ignore_permissions=False):
				inserted.append(dict(self))

		action = types.SimpleNamespace(
			**card("create_document", {"doctype": "Task", "data": {"subject": EVIL}})
		)
		fake = sys.modules["frappe"]
		with (
			mock.patch.object(gate, "frappe", fake),
			mock.patch.object(fake, "get_doc", lambda values: Log(values), create=True),
			mock.patch.object(fake, "publish_realtime", lambda *a, **k: None, create=True),
		):
			gate._notify_requester(action)
		self.assertEqual(len(inserted), 1)
		log = inserted[0]
		self.assertEqual(log["subject"], f"AI action awaiting your confirmation: Create a Task “{EVIL}”")
		self.assertNotIn("<img", log["title"])
		self.assertIn("&lt;img", log["title"])
		self.assertNotIn("email_content", log)
		self.assertEqual(
			(log["document_type"], log["document_name"], log["for_user"]),
			("AI Pending Action", "AI-PA-2026-1", ME),
		)

	def test_the_gate_notification_survives_a_view_that_raises(self):
		inserted = []

		class Log(dict):
			def insert(self, ignore_permissions=False):
				inserted.append(dict(self))

		action = types.SimpleNamespace(
			**card("create_document", {"doctype": "Task", "data": {}}, summary="Create Task")
		)
		fake = sys.modules["frappe"]
		with (
			mock.patch.object(gate, "frappe", fake),
			mock.patch.object(fake, "get_doc", lambda values: Log(values), create=True),
			mock.patch.object(fake, "publish_realtime", lambda *a, **k: None, create=True),
			mock.patch.object(view, "describe_pending_action", side_effect=RuntimeError("boom")),
		):
			gate._notify_requester(action)
		self.assertEqual(inserted[0]["subject"], "AI action awaiting your confirmation: Create Task")


# ------------------------------------------------------------------------------------------ CI


class TestWiring(unittest.TestCase):
	def test_it_is_wired_into_ci(self):
		ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
		self.assertIn("python -m unittest erpnext_enhancements.tests.test_ai_pending_action_view", ci)
		self.assertIn("node scripts/test_ai_pending_action_form.mjs", ci)


if __name__ == "__main__":
	unittest.main()
