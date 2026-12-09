# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""An AI Pending Action in plain words: what will happen, what changes, and where the record is.

The card a person confirms used to show the tool's name and its raw arguments. This module turns
a card into:

- **a headline**, one sentence: "Change Task TASK-2026-03525: Status Working → Completed";
- **a before/after list** with the DocType's labels and values formatted the way the Desk shows
  them (dates, money, Check as Yes/No, a Link with its record's title), child-table rows added,
  removed or changed, and one row per record for a batch;
- **a note when the record changed after the card was made**;
- **the outcome**: the records it created or changed, as links, or the error in plain words.

:func:`describe_pending_action` builds all of it as data, as plain text (``text``) and as escaped
HTML (``html``). The form shows the HTML (:func:`get_card_view`). The plain text is there for any
other place that asks a person to approve a card, such as an approval dialog inside the chat, so
every place says the same thing.

**It never changes what is approved or run.** It reads the card's ``arguments``, the copy people
already read, in which the gate has replaced every credential-like value with ``***REDACTED***``
(``_gate.redact_arguments``). It never reads ``sealed_arguments`` and never decrypts anything.
``tests/test_ai_pending_action_view.py`` fails the build if this file ever names either.

**What it shows of a record is what the viewer may read.** The current values of a target record
are shown only while the card is Pending (afterwards the "before" is gone), only when the session
user may read that record (``frappe.has_permission``), and only for the fields their permission
levels allow. Values come from the framework's own field-level copy
(``Document.copy_with_fieldlevel_read_permissions``), so a masked field shows the same placeholder
as in the Desk. Anything whose field name the gate treats as a credential, and every Password
field, shows as "(hidden)" on both sides. A Link's title is looked up only when the viewer may read
the linked record. The proposed values are the card's own arguments, which anyone who may open the
card can already read under Details.

**A difference is judged on the raw values, never on what is shown.** The shown values are
clipped, whitespace-collapsed, stripped of markup and rounded, so two values can show the same and
differ: a sentence added past character 200, text wrapped in a link, a number below the shown
precision. Whether a field changes is decided on the stored and proposed values themselves (only
None against "" and trailing whitespace are treated as equal), and a difference the display hides
is said in words ("The text changes after character 212."). The headline is also the Confirm
prompt, so it may never call a real change "no change".

**Everything is escaped.** Card arguments are text the model wrote, and the stored result can carry
record names a model chose. Every value goes through ``html.escape`` before it is put into the
HTML, and the form inserts nothing else from the card.

**Why it lives in assistant_tools/.** Nothing outside this package may import it (the FAC-optional
tripwire in ``tests/test_assistant_tools_schema.py``), and this module reuses the gate's own
redaction rule (``_gate._sensitive_key_predicate``) rather than a copy of it, as ``gating_api``
does. It is not a tool: it is not in the ``assistant_tools`` hook, so FAC never loads it, and
nothing here is reachable from the MCP.

Indentation is tabs (Frappe's convention, and ruff's here), unlike ``gating_api`` next door.
"""

import copy
import html
import json
import re
from decimal import Decimal

import frappe
from frappe import _

from erpnext_enhancements.assistant_tools._gate import (
	DENYLIST_DOCTYPES,
	REDACTED,
	TOOL_TARGET_DOCTYPES,
	_sensitive_key_predicate,
)

#: Most records one card lists. FAC caps a batch at 100.
MAX_RECORDS = 100

#: Most target records one view loads to show their current values and titles. A batch of 100
#: updates would otherwise load 100 documents for one form refresh.
MAX_LOADS = 50

#: Most Link titles one view looks up.
MAX_TITLE_LOOKUPS = 100

#: Most links the outcome lists.
MAX_LINKS = 100

#: Longest value shown, in characters, before it is cut with "…".
MAX_VALUE_CHARS = 200

#: Rows of one child table shown per kind (added, removed, changed).
MAX_TABLE_ROWS = 20

#: Work one replaced child table may spend pairing its new rows with its current ones, counted in
#: values compared or looked up. Nothing caps how many rows a card carries, and the card is built
#: in a web request each time it opens; past this it says the table is replaced and how many rows.
MAX_ROW_COMPARE_WORK = 100_000

#: Fields shown to describe one child-table row.
MAX_ROW_FIELDS = 4

#: Fields a headline names one by one before it only counts them.
HEADLINE_FIELDS = 2

#: Longest value a headline quotes.
HEADLINE_VALUE_CHARS = 40

#: Longest error shown.
MAX_ERROR_CHARS = 600

#: Fieldtypes Frappe stores as varchar (``frappe/database/mariadb/database.py`` ``type_map`` at
#: v16.61.0). A value longer than the column refuses the save (``_validate_length``), and the
#: column is ``df.length`` characters, or VARCHAR_LEN when that is unset.
VARCHAR_FIELDTYPES = frozenset(
	{
		"Data",
		"Link",
		"Dynamic Link",
		"Select",
		"Read Only",
		"Color",
		"Icon",
		"Phone",
		"Autocomplete",
	}
)
VARCHAR_LEN = 140

#: App tools whose result names the record they made under a key other than ``name``, so
#: ``gating_api._confirm_one`` stamps no ``target_name`` for them. Their DocType is
#: ``_gate.TOOL_TARGET_DOCTYPES``. ``draft_knowledge_article`` returns ``name`` and needs no entry.
RESULT_NAME_KEYS = {"save_knowledge_source": "source"}

TABLE_FIELDTYPES = frozenset({"Table", "Table MultiSelect"})
NUMBER_FIELDTYPES = frozenset({"Currency", "Float", "Int", "Percent"})
TEXT_FIELDTYPES = frozenset(
	{"Text", "Small Text", "Long Text", "Text Editor", "HTML Editor", "Markdown Editor", "Code", "HTML"}
)

#: Keys of a child-table row that say which row it is rather than what it holds.
ROW_META_KEYS = frozenset(
	{
		"name",
		"_delete",
		"doctype",
		"parent",
		"parenttype",
		"parentfield",
		"idx",
		"owner",
		"creation",
		"modified",
		"modified_by",
		"docstatus",
		"__islocal",
		"__unsaved",
	}
)

#: Labels of the standard fields, which a DocType's meta has no DocField for (frappe's
#: ``DEFAULT_FIELD_LABELS``, plus the parent keys).
STANDARD_LABELS = {
	"name": "ID",
	"creation": "Created On",
	"docstatus": "Document Status",
	"idx": "Index",
	"modified": "Last Updated On",
	"modified_by": "Last Updated By",
	"owner": "Created By",
	"doctype": "DocType",
	"parent": "Parent",
	"parenttype": "Parent Type",
	"parentfield": "Parent Field",
	"amended_from": "Amended From",
}

DOCSTATUS_LABELS = {0: "Draft", 1: "Submitted", 2: "Cancelled"}

#: Fields tried, after the DocType's title field, for what to call a record that does not exist yet.
TITLE_CANDIDATES = (
	"subject",
	"title",
	"item_name",
	"customer_name",
	"supplier_name",
	"employee_name",
	"full_name",
	"project_name",
	"lead_name",
	"first_name",
	"description",
)

#: What each tool does to its records, for the tools that write documents.
DOCUMENT_TOOLS = frozenset(
	{
		"create_document",
		"update_document",
		"delete_document",
		"cancel_document",
		"submit_document",
		"document_action",
		"run_workflow",
	}
)

#: Actions that change a record that already exists, so its current values are worth showing.
EXISTING_RECORD_ACTIONS = frozenset({"update", "delete", "cancel", "submit", "amend", "workflow", "other"})

#: The actions FAC's document_action knows (its VALID_ACTIONS, 3.1-3.4.1).
DOCUMENT_ACTIONS = ("submit", "cancel", "amend")

_ERROR_TYPE_PREFIX = re.compile(r"^\s*\[[A-Za-z_][A-Za-z0-9_.]*\]\s*")
_EXECUTION_TIME_SUFFIX = re.compile(r"\s*\(execution_time:[^)]*\)\s*$")
_TAG = re.compile(r"<[^>]*>")
_SPACE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCTUATION = re.compile(r"\s+([.,;:!?])")


# ---------------------------------------------------------------------------------- small helpers


def esc(value):
	"""``value`` as text safe to put inside HTML, quotes included."""
	return html.escape("" if value is None else str(value), quote=True)


def _clip(text, limit=MAX_VALUE_CHARS):
	text = _SPACE.sub(" ", str(text)).strip()
	return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _plain_text(value):
	"""HTML or Markdown from a text field, as one line of plain text."""
	text = _SPACE.sub(" ", html.unescape(_TAG.sub(" ", str(value)))).strip()
	return _SPACE_BEFORE_PUNCTUATION.sub(r"\1", text)


def _title_text(df, value):
	"""A title as the Desk shows it: a Data field as written, an editor field without its markup."""
	if getattr(df, "fieldtype", None) in TEXT_FIELDTYPES:
		return _clip(_plain_text(value), 80)
	return _clip(str(value), 80)


def _string(value):
	"""``value`` as a non-empty string, or None. A card's arguments can hold anything."""
	if isinstance(value, bool) or value is None:
		return None
	if isinstance(value, int | float | str):
		text = str(value).strip()
		return text or None
	return None


def _article(label):
	return "an" if str(label)[:1].upper() in "AEIOU" else "a"


def _plural(label, count):
	""" "Task" / "Tasks", "Stock Entry" / "Stock Entries", "Address" / "Addresses"."""
	if count == 1:
		return label
	words = str(label).split(" ")
	last = words[-1]
	if last[-1:] == "y" and last[-2:-1].lower() not in "aeiou":
		last = last[:-1] + "ies"
	elif last.endswith(("s", "x", "z", "ch", "sh")):
		last += "es"
	else:
		last += "s"
	return " ".join([*words[:-1], last])


def _humanize(fieldname):
	return str(fieldname).replace("_", " ").strip().title() or str(fieldname)


def plain_error(text):
	"""A stored error as a person would say it.

	The gate stores ``"[ToolReportedError] Cannot add an open task under completed Parent Task
	TASK-1. (execution_time: 0.11s)"``; a person needs only the middle. Tags are stripped
	(Frappe's messages carry ``<strong>``), and the error is cut at ``MAX_ERROR_CHARS``. The
	stored error was masked by ``_gate.mask_secrets`` before it was saved; this only trims it.
	"""
	if not text:
		return ""
	value = _plain_text(text)
	value = _EXECUTION_TIME_SUFFIX.sub("", value).strip()
	if value.startswith("Execution failed:"):
		value = value[len("Execution failed:") :].strip()
	value = _ERROR_TYPE_PREFIX.sub("", value).strip()
	return _clip(value, MAX_ERROR_CHARS)


def _desk_path(doctype, name):
	"""The Desk route of a record, built from its DocType and name, never from a stored URL."""
	try:
		from frappe.utils import get_absolute_url

		return get_absolute_url(doctype, name)
	except Exception:
		from urllib.parse import quote

		return "/desk/{}/{}".format(quote(str(doctype).lower().replace(" ", "-")), quote(str(name), safe=""))


def _fullname(user):
	if not user:
		return ""
	try:
		return frappe.utils.get_fullname(user) or user
	except Exception:
		return user


def _format_when(value):
	if not value:
		return ""
	try:
		return frappe.utils.format_datetime(value)
	except Exception:
		return str(value)


def _later(a, b):
	"""Whether datetime ``a`` is after ``b``; False when either can't be read."""
	try:
		return frappe.utils.get_datetime(a) > frappe.utils.get_datetime(b)
	except Exception:
		return False


# ----------------------------------------------------------------------------- reading the call


def _operations(tool_name, args):
	"""``(operations, call)`` for a document tool, or ``(None, None)`` for any other tool.

	Each operation is ``{"action", "doctype", "name", "data", "edits"}``: one record the call
	creates, changes or removes. ``call`` holds what applies to all of them (``batch``, ``mode``,
	``submit``, ``force``, ``reason``, ``workflow_action``, ``validate_only``, ``planned``,
	``more``). The shapes are FAC 3.4's: ``data``, ``records``, ``names`` and ``documents`` for a
	batch, ``edits`` for a text change, ``planned_masters`` for an import's missing masters.
	"""
	if tool_name not in DOCUMENT_TOOLS or not isinstance(args, dict):
		return None, None
	doctype = _string(args.get("doctype"))
	name = _string(args.get("name"))
	call = {
		"batch": False,
		"mode": _string(args.get("mode")) or "all_or_nothing",
		"submit": args.get("submit") is True,
		"force": args.get("force") is True,
		"reason": _string(args.get("reason")),
		"workflow_action": None,
		"validate_only": args.get("validate_only") is True,
		"planned": None,
		"more": 0,
		"document_action": None,
	}
	ops = []

	def op(action, doctype_, name_=None, data=None, edits=None):
		return {
			"action": action,
			"doctype": doctype_,
			"name": name_,
			"data": data if isinstance(data, dict) else None,
			"edits": edits if isinstance(edits, list) else None,
		}

	if tool_name == "create_document":
		planned = args.get("planned_masters")
		documents = args.get("documents")
		records = args.get("records")
		if isinstance(planned, dict):
			call["planned"] = {
				"count": planned.get("count"),
				"import_session": _string(args.get("import_session")),
				"shared": planned.get("shared") if isinstance(planned.get("shared"), dict) else {},
			}
		elif isinstance(documents, list):
			call["batch"] = True
			ops = [
				op("create", _string(d.get("doctype")), data=d.get("data"))
				for d in documents
				if isinstance(d, dict)
			]
		elif isinstance(records, list):
			call["batch"] = True
			ops = [op("create", doctype, data=r) for r in records if isinstance(r, dict)]
		else:
			ops = [op("create", doctype, data=args.get("data"))]
	elif tool_name == "update_document":
		documents = args.get("documents")
		records = args.get("records")
		names = args.get("names")
		if isinstance(documents, list):
			call["batch"] = True
			ops = [
				op("update", _string(d.get("doctype")), _string(d.get("name")), d.get("data"))
				for d in documents
				if isinstance(d, dict)
			]
		elif isinstance(records, list):
			call["batch"] = True
			ops = [
				op("update", doctype, _string(r.get("name")), r.get("data"))
				for r in records
				if isinstance(r, dict)
			]
		elif isinstance(names, list):
			call["batch"] = True
			ops = [op("update", doctype, _string(n), args.get("data")) for n in names if _string(n)]
		else:
			ops = [op("update", doctype, name, args.get("data"), args.get("edits"))]
	elif tool_name == "delete_document":
		names = args.get("names")
		if isinstance(names, list):
			call["batch"] = True
			ops = [op("delete", doctype, _string(n)) for n in names if _string(n)]
		else:
			ops = [op("delete", doctype, name)]
	elif tool_name == "cancel_document":
		ops = [op("cancel", doctype, name)]
	elif tool_name == "submit_document":
		ops = [op("submit", doctype, name)]
	elif tool_name == "document_action":
		# Read exactly as FAC 3.1-3.4.1 read it (`str(action or "").strip().lower() or "submit"`):
		# "Cancel" cancels there, so it must say Cancel here. A value FAC does not know gets no verb
		# of ours, never a guess, because the headline is also the Confirm prompt.
		action = str(args.get("action") or "").strip().lower() or "submit"
		if action in DOCUMENT_ACTIONS:
			ops = [op(action, doctype, name)]
		else:
			call["document_action"] = _clip(str(args.get("action")), 60)
			ops = [op("other", doctype, name)]
	elif tool_name == "run_workflow":
		call["workflow_action"] = _string(args.get("action")) or _string(args.get("workflow_action"))
		ops = [op("workflow", doctype, name)]

	if len(ops) > MAX_RECORDS:
		call["more"] = len(ops) - MAX_RECORDS
		ops = ops[:MAX_RECORDS]
	return ops, call


# ------------------------------------------------------------------------------- the view context


class _View:
	"""Caches and limits for one view, all as the session user."""

	def __init__(self, include_current, created_at):
		self.include_current = include_current
		self.created_at = created_at
		self.is_sensitive = _sensitive_key_predicate()
		self._meta = {}
		self._levels = {}
		self._titles = {}
		self._doctype_exists = {}
		self.loads = 0
		self.title_lookups = 0
		self.not_loaded = 0

	def meta(self, doctype):
		if not doctype:
			return None
		if doctype not in self._meta:
			try:
				self._meta[doctype] = frappe.get_meta(doctype)
			except Exception:
				self._meta[doctype] = None
		return self._meta[doctype]

	def levels(self, doctype):
		"""Permission levels the session user may read on ``doctype`` (a child uses its parent's)."""
		if doctype not in self._levels:
			meta = self.meta(doctype)
			try:
				self._levels[doctype] = set(meta.get_permlevel_access("read")) if meta else set()
			except Exception:
				self._levels[doctype] = set()
		return self._levels[doctype]

	def level_hidden(self, df, parent_doctype):
		"""Frappe's own rule: a field above level 0 is removed unless the user reads its level."""
		level = getattr(df, "permlevel", 0) if df is not None else 0
		return bool(level) and level not in self.levels(parent_doctype)

	def doctype_exists(self, doctype):
		if not isinstance(doctype, str) or not doctype or len(doctype) > 140:
			return False
		if doctype not in self._doctype_exists:
			try:
				self._doctype_exists[doctype] = bool(frappe.db.exists("DocType", doctype))
			except Exception:
				self._doctype_exists[doctype] = False
		return self._doctype_exists[doctype]

	def load(self, doctype, name):
		"""``(doc, state)``: the record as the user may read it, or None and why not.

		``state`` is ``shown``, ``hidden``, ``not_loaded`` (past ``MAX_LOADS``) or ``error``.
		``hidden`` covers a record the user may not read, a denylisted doctype and a record that
		does not exist, alike, so a card never tells its viewer whether a record they may not read
		exists. The order is load-bearing: the DocType's read permission first (no record named),
		then existence, then the record's own permission. Frappe 16.61's ``has_permission`` with a
		missing ``doc`` name calls ``frappe.throw`` ("Project PRJ-NOPE not found"), which puts the
		message in ``message_log``, and so in ``get_card_view``'s ``_server_messages``, while an
		unreadable record that exists leaves no message: asked first, it was the oracle.
		"""
		meta = self.meta(doctype)
		if not doctype or not name or meta is None:
			return None, "hidden"
		if doctype in DENYLIST_DOCTYPES:
			return None, "hidden"
		if self.loads >= MAX_LOADS:
			self.not_loaded += 1
			return None, "not_loaded"
		self.loads += 1
		try:
			if getattr(meta, "issingle", 0):
				name = doctype
			if not frappe.has_permission(doctype, "read"):
				return None, "hidden"
			if not getattr(meta, "issingle", 0) and not frappe.db.exists(doctype, name):
				return None, "hidden"
			if not frappe.has_permission(doctype, "read", doc=name):
				return None, "hidden"
			doc = frappe.get_doc(doctype, name)
			return _readable_copy(doc), "shown"
		except Exception as error:
			if type(error).__name__ in ("DoesNotExistError", "PermissionError"):
				return None, "hidden"
			return None, "error"

	def link_title(self, link_doctype, value):
		"""The title the Desk would show beside a Link's value, when the user may read it."""
		key = (link_doctype, value)
		if key in self._titles:
			return self._titles[key]
		title = None
		if link_doctype in DENYLIST_DOCTYPES:
			pass  # the same rule as current values: nothing of a denylisted record is shown
		elif link_doctype == "User":
			full = _fullname(value)
			title = full if full and full != value else None
		elif self.title_lookups < MAX_TITLE_LOOKUPS:
			self.title_lookups += 1
			title = self._lookup_title(link_doctype, value)
		self._titles[key] = title
		return title

	def _lookup_title(self, link_doctype, value):
		if link_doctype in DENYLIST_DOCTYPES:
			return None
		meta = self.meta(link_doctype)
		title_field = getattr(meta, "title_field", None) if meta else None
		if not title_field or title_field == "name" or self.is_sensitive(title_field):
			return None
		df = meta.get_field(title_field)
		if df is None or getattr(df, "fieldtype", None) == "Password" or self.level_hidden(df, link_doctype):
			return None
		try:
			# The order load() uses, for the reason it gives: existence before the record's own
			# permission, so a missing value leaves no "not found" message behind.
			if not frappe.has_permission(link_doctype, "read"):
				return None
			if not frappe.db.exists(link_doctype, value):
				return None
			if not frappe.has_permission(link_doctype, "read", doc=value):
				return None
			title = frappe.db.get_value(link_doctype, value, title_field)
		except Exception:
			return None
		title = _string(title)
		if not title or title == str(value):
			return None
		return _title_text(df, title)


def _readable_copy(doc):
	"""``doc`` without the values the session user may not read, masked fields masked (frappe v16)."""
	copier = getattr(doc, "copy_with_fieldlevel_read_permissions", None)
	if callable(copier):
		return copier()
	clone = frappe.get_doc(copy.deepcopy(doc.as_dict()))
	clone.apply_fieldlevel_read_permissions()
	return clone


# --------------------------------------------------------------------------------------- values


def _hidden():
	return _("(hidden)")


def _empty():
	return _("(empty)")


def _format_value(df, value, view, doc=None):
	"""One value as the Desk would show it, as plain text."""
	fieldtype = getattr(df, "fieldtype", None) if df is not None else None
	if isinstance(value, str) and value == REDACTED:
		return _hidden()
	if fieldtype == "Password":
		return _hidden()
	if fieldtype == "Check":
		try:
			return _("Yes") if frappe.utils.cint(value) else _("No")
		except Exception:
			return _("Yes") if value else _("No")
	if value is None or value == "" or value == []:
		return _empty()
	if isinstance(value, dict | list):
		if fieldtype == "Table MultiSelect" and isinstance(value, list):
			return _clip(", ".join(_multiselect_value(item) for item in value) or _empty())
		try:
			return _clip(json.dumps(value, default=str, ensure_ascii=False))
		except Exception:
			return _clip(str(value))
	try:
		if fieldtype == "Date":
			return frappe.utils.formatdate(value)
		if fieldtype == "Datetime":
			return frappe.utils.format_datetime(value)
		if fieldtype == "Time":
			return frappe.utils.format_time(value)
		if fieldtype == "Duration":
			return frappe.utils.format_duration(value)
		if fieldtype in ("Currency", "Float", "Int", "Percent"):
			float(value)  # a proposed "abc" is shown as written, not as the 0 Frappe would make of it
			from frappe.utils.formatters import format_value

			return _clip(_plain_text(format_value(value, df, doc)))
		if fieldtype in TEXT_FIELDTYPES:
			return _clip(_plain_text(value)) or _empty()
		if fieldtype in ("Link",) and getattr(df, "options", None):
			text = _clip(str(value), 120)
			title = view.link_title(df.options, str(value))
			return f"{text} · {title}" if title else text
		if fieldtype is None and getattr(df, "fieldname", None) == "docstatus":
			return _(DOCSTATUS_LABELS.get(frappe.utils.cint(value), str(value)))
	except Exception:
		pass
	return _clip(str(value))


def _multiselect_value(item):
	if isinstance(item, dict):
		for key, value in item.items():
			if key not in ROW_META_KEYS and _string(value):
				return _clip(str(value), 80)
		return ""
	return _clip(str(item), 80)


def _label(meta, df, fieldname):
	if df is not None and getattr(df, "label", None):
		return _(df.label)
	if fieldname in STANDARD_LABELS:
		return _(STANDARD_LABELS[fieldname])
	return _humanize(fieldname)


def _field_df(meta, fieldname):
	if meta is None:
		return None
	try:
		df = meta.get_field(fieldname)
	except Exception:
		df = None
	if df is None and fieldname == "docstatus":
		return frappe._dict(fieldname="docstatus", fieldtype=None)
	return df


def _value_doc(doctype, data):
	"""A dict standing in for a document not saved yet, for money formatting."""
	try:
		return frappe._dict({"doctype": doctype, **(data or {})})
	except Exception:
		return None


# ------------------------------------------------------------------------------------- records


def _record_title(view, meta, doctype, name, current, data, action):
	"""What to call the record, as the user may read it: its title field, else a likely name.

	The proposed values name the record only for a create. On an update they are the *new*
	values, so calling the record by them would show the proposal as if it were the record.
	"""
	if current is not None and meta is not None:
		title_field = getattr(meta, "title_field", None)
		if title_field and title_field != "name" and not view.is_sensitive(title_field):
			df = meta.get_field(title_field)
			if (
				df is not None
				and getattr(df, "fieldtype", None) != "Password"
				and not view.level_hidden(df, doctype)
			):
				value = _string(current.get(title_field))
				if value and value != name:
					return _title_text(df, value)
	if action == "create" and isinstance(data, dict):
		keys = [getattr(meta, "title_field", None)] if meta is not None else []
		if doctype:
			keys.append(doctype.lower().replace(" ", "_") + "_name")
		keys.extend(TITLE_CANDIDATES)
		for key in keys:
			if not key or view.is_sensitive(key):
				continue
			value = data.get(key)
			if isinstance(value, str) and value != REDACTED and value.strip():
				return _title_text(_field_df(meta, key), value)
	return None


def _too_long(df, value):
	"""The warning for a value longer than its varchar column holds, else None.

	The save would be refused after someone confirmed it: in the two months to 2026-12-09, 48
	cards failed that way after approval, a 150-character Task subject among them.
	"""
	if df is None or getattr(df, "fieldtype", None) not in VARCHAR_FIELDTYPES:
		return None
	if not isinstance(value, str) or value == REDACTED:
		return None
	try:
		limit = int(getattr(df, "length", 0) or 0) or VARCHAR_LEN
	except (TypeError, ValueError):
		limit = VARCHAR_LEN
	if len(value) <= limit:
		return None
	return _("Too long: {0} characters, and this field holds {1}. Confirming will fail.").format(
		len(value), limit
	)


def _normal(value):
	"""A raw value for comparing only: None and "" alike, trailing whitespace dropped, nothing else."""
	if value is None:
		return ""
	if isinstance(value, str):
		return value.rstrip()
	return value


def _json_form(value):
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except Exception:
			return value
	try:
		return json.dumps(value, sort_keys=True, default=str)
	except Exception:
		return str(value)


def _raw_differs(df, before, after):
	"""Whether the stored value and the proposed one differ, judged on the values themselves.

	Never on what is shown: that is clipped, collapsed, tag-stripped and rounded. Types are
	reconciled only where Frappe would store the two alike ("5" and 5 in an Int, "2026-12-09" and a
	date in a Date); anything that cannot be reconciled counts as a change.
	"""
	fieldtype = getattr(df, "fieldtype", None) if df is not None else None
	a, b = _normal(before), _normal(after)
	if a == b and type(a) is type(b):
		return False
	try:
		if fieldtype == "Check":
			return frappe.utils.cint(a) != frappe.utils.cint(b)
		if fieldtype in NUMBER_FIELDTYPES:
			return Decimal(str(a or 0)) != Decimal(str(b or 0))
		if fieldtype in ("Date", "Datetime", "Time") and a != "" and b != "":
			read = {
				"Date": frappe.utils.getdate,
				"Datetime": frappe.utils.get_datetime,
				"Time": frappe.utils.get_time,
			}[fieldtype]
			return read(a) != read(b)
	except Exception:
		pass
	if isinstance(a, dict | list) or isinstance(b, dict | list):
		return _json_form(a) != _json_form(b)
	return str(a) != str(b)


def _canon(df, value):
	"""A hashable form of a raw value: two values ``_raw_differs`` calls equal always share it.

	It reconciles types the way ``_raw_differs`` does. A value it cannot reconcile keeps a form of
	its own, so at worst two equal rows fail to pair and read as one removed and one added, which
	overstates and never hides a change.
	"""
	fieldtype = getattr(df, "fieldtype", None) if df is not None else None
	value = _normal(value)
	try:
		if fieldtype == "Check":
			return ("check", frappe.utils.cint(value))
		if fieldtype in NUMBER_FIELDTYPES:
			number = Decimal(str(value or 0))
			if not number.is_nan():
				return ("number", number)
		if fieldtype in ("Date", "Datetime", "Time") and value != "":
			read = {
				"Date": frappe.utils.getdate,
				"Datetime": frappe.utils.get_datetime,
				"Time": frappe.utils.get_time,
			}[fieldtype]
			return ("time", read(value))
	except Exception:
		pass
	if isinstance(value, dict | list):
		return ("json", _json_form(value))
	return ("text", str(value))


def _hidden_difference(df, before, after):
	"""What changes, in words, when two values differ but show the same."""
	fieldtype = getattr(df, "fieldtype", None) if df is not None else None
	a, b = _normal(before), _normal(after)
	if fieldtype in NUMBER_FIELDTYPES:
		return _("The exact value changes from {0} to {1}, finer than shown.").format(
			_clip(str(a), 40), _clip(str(b), 40)
		)
	if isinstance(a, str) and isinstance(b, str):
		text = fieldtype in TEXT_FIELDTYPES
		pa = _plain_text(a) if text else _SPACE.sub(" ", a).strip()
		pb = _plain_text(b) if text else _SPACE.sub(" ", b).strip()
		if pa == pb:
			if text:
				return _(
					"The visible text is the same, but its formatting or markup changes (a link, a tag or spacing)."
				)
			return _("Only the spacing changes.")
		same = next(
			(i for i, (x, y) in enumerate(zip(pa, pb, strict=False)) if x != y), min(len(pa), len(pb))
		)
		return _("The text changes after character {0}.").format(same)
	return _("The stored value changes, though it shows the same.")


def _compare(df, shown_before, shown_after, raw_before, raw_after):
	"""``(changed, detail)`` for a value whose stored side the viewer may read."""
	differs = _raw_differs(df, raw_before, raw_after)
	if differs and shown_before == shown_after:
		return True, _hidden_difference(df, raw_before, raw_after)
	return differs or shown_before != shown_after, None


def _multiselect_raw(item):
	"""A Table MultiSelect row's value, whole, for comparing."""
	if isinstance(item, dict):
		for key, value in item.items():
			if key not in ROW_META_KEYS and _string(value):
				return str(value)
		return ""
	return "" if item is None else str(item)


def _field_rows(view, op, meta, current):
	"""``(fields, tables)`` for the values a create or update writes."""
	doctype = op["doctype"]
	data = op["data"] or {}
	fields, tables = [], []
	show_before = op["action"] == "update" and current is not None
	value_doc = current if current is not None else _value_doc(doctype, data)
	for key, value in data.items():
		fieldname = str(key)
		df = _field_df(meta, fieldname)
		fieldtype = getattr(df, "fieldtype", None) if df is not None else None
		if fieldtype == "Table" and isinstance(value, list):
			# A table above the viewer's level reads as empty in their copy of the record, which
			# would let a replace claim it removes nothing: treat it as not shown instead.
			readable = current if current is not None and not view.level_hidden(df, doctype) else None
			tables.append(_table_rows(view, df, value, readable, op["action"], doctype))
			continue
		sensitive = view.is_sensitive(fieldname) or fieldtype == "Password"
		after = _hidden() if sensitive else _format_value(df, value, view, value_doc)
		before, changed, detail = None, True, None
		if show_before:
			if sensitive or view.level_hidden(df, doctype):
				# Always "changes": comparing a value the viewer may not read would tell them it.
				before = _hidden()
			elif fieldtype == "Table MultiSelect":
				rows = current.get(fieldname) or []
				before = _clip(", ".join(_multiselect_value(_row_dict(r)) for r in rows)) or _empty()
				proposed = value if isinstance(value, list) else [value]
				changed, detail = _compare(
					df,
					before,
					after,
					[_multiselect_raw(_row_dict(r)) for r in rows],
					[_multiselect_raw(item) for item in proposed],
				)
			else:
				before = _format_value(df, current.get(fieldname), view, current)
				changed, detail = _compare(df, before, after, current.get(fieldname), value)
		fields.append(
			{
				"fieldname": fieldname,
				"label": _label(meta, df, fieldname),
				"before": before,
				"after": after,
				"changed": changed,
				"detail": detail,
				"known": df is not None or fieldname in STANDARD_LABELS,
				"warning": None if sensitive else _too_long(df, value),
			}
		)
	return fields, tables


def _row_dict(row):
	if isinstance(row, dict):
		return row
	try:
		return row.as_dict()
	except Exception:
		return {}


def _row_text(view, child_meta, row, parent_doctype, keys=None):
	"""One child-table row in a line: "Item Code: PUMP-1 · Qty: 2"."""
	row = _row_dict(row)
	if keys is None:
		keys = [k for k in row if k not in ROW_META_KEYS and not str(k).startswith("_")]
	parts = []
	for key in keys:
		if len(parts) >= MAX_ROW_FIELDS:
			break
		df = _field_df(child_meta, key)
		if view.is_sensitive(key) or getattr(df, "fieldtype", None) == "Password":
			parts.append(f"{_label(child_meta, df, key)}: {_hidden()}")
			continue
		if view.level_hidden(df, parent_doctype):
			continue
		value = row.get(key)
		if value is None or value == "":
			continue
		parts.append(f"{_label(child_meta, df, key)}: {_format_value(df, value, view, row)}")
	return " · ".join(parts) or _("(a row with no values shown)")


def _list_view_keys(child_meta):
	if child_meta is None:
		return None
	try:
		keys = [df.fieldname for df in child_meta.fields if getattr(df, "in_list_view", 0)]
	except Exception:
		keys = []
	return keys[: MAX_ROW_FIELDS * 2] or None


def _row_against(view, child_meta, new_row, current_row, parent_doctype):
	"""How a replace-mode row stands to a current one: None when a value it gives differs, else the
	current columns it would clear (``[]`` for the same row).

	FAC replaces a table whose rows carry no ``name`` with ``doc.set(field, [])`` and ``append``, so
	every column a new row leaves out goes back to its default. Comparing only the columns it gives
	called a row that wipes a note, a rate or a warehouse unchanged, and an update that did only
	that "no field changing". A column that comes back by itself is not cleared: one already at the
	default the save fills in (``_left_out_default``), and one ``fetch_from`` fills again. The
	fetched value is the source record's value at the save, so if that record changed since, the one
	column's new value goes unshown. A column above the viewer's level is never compared, either
	way: a row that gives one does not match, and one it would clear is left to the table's "not
	compared" note, so nothing here can tell the viewer what it holds.
	"""
	current_row = _row_dict(current_row)
	given = [k for k in new_row if k not in ROW_META_KEYS and not str(k).startswith("_")]
	if not given:
		return None
	for key in given:
		df = _field_df(child_meta, key)
		if view.level_hidden(df, parent_doctype):
			return None
		if _raw_differs(df, current_row.get(key), new_row.get(key)):
			return None
	cleared = []
	for key, value in current_row.items():
		if key in new_row or key in ROW_META_KEYS or str(key).startswith("_"):
			continue
		df = _field_df(child_meta, key)
		if df is not None and getattr(df, "fetch_from", None):
			continue
		if view.level_hidden(df, parent_doctype):
			continue
		if _raw_differs(df, value, _left_out_default(df, child_meta)[0]):
			cleared.append(key)
	return cleared


def _left_out_default(df, meta=None):
	"""``(value, certain)``: what a column a replaced row leaves out holds once saved.

	Frappe 16.61 fills it on save (``Document._set_defaults``: ``update_if_missing`` from
	``frappe.new_doc`` of the child DocType). ``create_new.get_user_default_value`` comes first: a
	Link to anything but User takes a default User Permission, or the user's own or the global
	default for that fieldname, whatever the field's own default. Then
	``get_static_default_value``: the field's plain default, or a Select's first option; never for
	the title field. A ``__user``, ``Today``, ``now`` or ``:``-default depends on who confirms and
	when. Only a plain static default is certain. The rest count as empty, so a current value in one
	always reads as changing, and its new value as "(its default)".
	"""
	if df is None:
		return None, True
	fieldtype = getattr(df, "fieldtype", None)
	if fieldtype == "Link" and getattr(df, "options", None) != "User":
		return None, False
	if meta is not None and getattr(df, "fieldname", None) == getattr(meta, "title_field", None):
		return None, True
	default = getattr(df, "default", None)
	if default:
		default = str(default)
		if default in ("__user", "Today") or default.lower() == "now" or default.startswith(":"):
			return None, False
		return default, True
	options = getattr(df, "options", None)
	if fieldtype == "Select" and options and options not in ("[Select]", "Loading..."):
		return str(options).split("\n", 1)[0], True
	return None, True


def _cleared_columns(view, child_meta, current_row, keys, parent_doctype):
	"""The columns a replaced row loses, as before → after: the value it gets back, "(cleared)", or
	"(its default)" when that depends on who confirms (``_left_out_default``)."""
	current_row = _row_dict(current_row)
	out = []
	for key in keys:
		df = _field_df(child_meta, key)
		sensitive = view.is_sensitive(key) or getattr(df, "fieldtype", None) == "Password"
		default, certain = _left_out_default(df, child_meta)
		if not certain:
			after = _("(its default)")
		elif default not in (None, ""):
			after = _hidden() if sensitive else _format_value(df, default, view, current_row)
		else:
			after = _("(cleared)")
		out.append(
			{
				"label": _label(child_meta, df, key),
				"before": _hidden()
				if sensitive
				else _format_value(df, current_row.get(key), view, current_row),
				"after": after,
				"detail": None,
			}
		)
	return out


class _TooManyRows(Exception):
	"""Pairing a replaced table's rows would spend more than ``MAX_ROW_COMPARE_WORK``."""


def _match_replaced_rows(view, child_meta, rows, current, parent_doctype):
	"""Pair a replaced table's new rows with its current ones (``current``: rows as dicts).

	Returns ``(pairs, unpaired, left)``. ``pairs`` maps a new row's position to ``(current position,
	cleared columns)``, for each new row that keeps a current row's values (``[]`` when it is the
	same row). ``unpaired`` lists the new rows that keep none, and ``left`` the current rows nothing
	kept. Identical rows pair first, then rows that keep the values they give and clear others.

	Current rows are indexed by the values of the columns a new row gives (``_canon``), so finding
	its candidates is one lookup rather than a walk of the table; only a candidate's other columns
	are then compared (``_row_against``). Every value compared or looked up is counted, and past
	``MAX_ROW_COMPARE_WORK`` it raises ``_TooManyRows``.
	"""
	spent = [0]

	def spend(amount):
		spent[0] += amount
		if spent[0] > MAX_ROW_COMPARE_WORK:
			raise _TooManyRows

	indexes = {}

	def candidates(row):
		given = tuple(
			sorted((k for k in row if k not in ROW_META_KEYS and not str(k).startswith("_")), key=str)
		)
		if not given:
			return []
		dfs = [_field_df(child_meta, k) for k in given]
		if any(view.level_hidden(d, parent_doctype) for d in dfs):
			return []
		spend(len(given))
		index = indexes.get(given)
		if index is None:
			spend(len(current) * len(given))
			index = {}
			for position, current_row in enumerate(current):
				key = tuple(_canon(d, current_row.get(k)) for d, k in zip(dfs, given, strict=True))
				index.setdefault(key, []).append(position)
			indexes[given] = index
		return index.get(tuple(_canon(d, row.get(k)) for d, k in zip(dfs, given, strict=True)), [])

	taken, pairs, pending = set(), {}, []
	for i, row in enumerate(rows):  # first, rows identical to a current one: nothing comes or goes
		for position in candidates(row):
			spend(1)
			if position in taken:
				continue
			spend(len(current[position]))
			if _row_against(view, child_meta, row, current[position], parent_doctype) == []:
				taken.add(position)
				pairs[i] = (position, [])
				break
		else:
			pending.append(i)
	unpaired = []
	for i in pending:  # then rows that keep a current one's values but clear others
		for position in candidates(rows[i]):
			spend(1)
			if position in taken:
				continue
			spend(len(current[position]))
			cleared = _row_against(view, child_meta, rows[i], current[position], parent_doctype)
			if cleared is not None:
				taken.add(position)
				pairs[i] = (position, cleared)
				break
		else:
			unpaired.append(i)
	left = [current[p] for p in range(len(current)) if p not in taken]
	return pairs, unpaired, left


def _table_rows(view, df, rows, current, action, parent_doctype):
	"""A child table's change: rows added, removed and changed.

	FAC's update_document patches a table when any row carries a ``name`` (named rows change,
	``_delete`` removes, the rest are added) and replaces it otherwise. A replace whose new rows
	equal current ones lists only the rows that really come and go, the columns a kept row clears,
	and whether kept rows come back in another order (``_match_replaced_rows``). Past
	``MAX_ROW_COMPARE_WORK`` it gives only the row counts (``not_compared``). ``counts`` holds the
	totals; the lists hold at most ``MAX_TABLE_ROWS`` each.
	"""
	child_meta = view.meta(getattr(df, "options", None))
	label = _label(None, df, df.fieldname)
	rows = [r for r in rows if isinstance(r, dict)]
	current_rows = list(current.get(df.fieldname) or []) if current is not None else None
	table = {
		"fieldname": df.fieldname,
		"label": label,
		"mode": "new",
		"added": [],
		"removed": [],
		"changed": [],
		"replaced_unknown": False,
		"hidden_columns": False,
		"reordered": False,
		"not_compared": None,
		"more": 0,
	}
	list_keys = _list_view_keys(child_meta)
	if action == "create":
		table["added"] = [_row_text(view, child_meta, r, parent_doctype) for r in rows]
	elif any(r.get("name") for r in rows):
		table["mode"] = "patch"
		by_name = {}
		for current_row in current_rows or []:
			by_name[str(_row_dict(current_row).get("name"))] = _row_dict(current_row)
		for row in rows:
			row_name = _string(row.get("name"))
			existing = by_name.get(row_name) if row_name else None
			if row_name and row.get("_delete"):
				table["removed"].append(
					_row_text(view, child_meta, existing, parent_doctype, list_keys)
					if existing
					else _("Row {0}").format(row_name)
				)
			elif row_name:
				changes = []
				for key, value in row.items():
					if key in ROW_META_KEYS or str(key).startswith("_"):
						continue
					child_df = _field_df(child_meta, key)
					sensitive = view.is_sensitive(key) or getattr(child_df, "fieldtype", None) == "Password"
					after = _hidden() if sensitive else _format_value(child_df, value, view, row)
					before, changed, detail = None, True, None
					if existing is not None:
						if sensitive or view.level_hidden(child_df, parent_doctype):
							before = _hidden()
						else:
							before = _format_value(child_df, existing.get(key), view, existing)
							changed, detail = _compare(child_df, before, after, existing.get(key), value)
					if changed:
						changes.append(
							{
								"label": _label(child_meta, child_df, key),
								"before": before,
								"after": after,
								"detail": detail,
							}
						)
				where = (
					_("Row {0}").format(existing.get("idx"))
					if existing and existing.get("idx")
					else _("Row {0}").format(row_name)
				)
				if changes:
					table["changed"].append({"row": where, "fields": changes})
			else:
				table["added"].append(_row_text(view, child_meta, row, parent_doctype))
	else:
		table["mode"] = "replace"
		if current_rows is None:
			table["replaced_unknown"] = True
			table["added"] = [_row_text(view, child_meta, r, parent_doctype) for r in rows]
		else:
			current_list = [_row_dict(c) for c in current_rows]
			try:
				pairs, unpaired, left = _match_replaced_rows(
					view, child_meta, rows, current_list, parent_doctype
				)
			except _TooManyRows:
				# Too many rows to pair in a web request: say what is replaced, never "no change".
				table["not_compared"] = {"before": len(current_rows), "after": len(rows)}
			else:
				clearing = [(i, *pairs[i]) for i in sorted(pairs) if pairs[i][1]]
				table["counts"] = {"added": len(unpaired), "removed": len(left), "changed": len(clearing)}
				# Only the rows shown are written out; the counts carry the rest.
				table["changed"] = [
					{
						"row": _("Row {0}").format(current_list[position].get("idx") or "?"),
						"fields": _cleared_columns(
							view, child_meta, current_list[position], cleared, parent_doctype
						),
					}
					for _i, position, cleared in clearing[:MAX_TABLE_ROWS]
				]
				table["added"] = [
					_row_text(view, child_meta, rows[i], parent_doctype) for i in unpaired[:MAX_TABLE_ROWS]
				]
				table["removed"] = [
					_row_text(view, child_meta, c, parent_doctype, list_keys) for c in left[:MAX_TABLE_ROWS]
				]
				# FAC appends the new rows in the order given, so kept rows in another order are
				# re-created in it: a change, though no value changes.
				kept_order = [pairs[i][0] for i in sorted(pairs)]
				table["reordered"] = kept_order != sorted(kept_order)
				# The viewer's copy has no value for a column above their level, so a replace that
				# clears one cannot be seen here: say so rather than imply it was compared.
				table["hidden_columns"] = bool(child_meta) and any(
					view.level_hidden(f, parent_doctype) for f in getattr(child_meta, "fields", None) or []
				)
	counts = table.setdefault("counts", {})
	for kind in ("added", "removed", "changed"):
		total = counts.setdefault(kind, len(table[kind]))
		table[kind] = table[kind][:MAX_TABLE_ROWS]
		table["more"] += max(total - len(table[kind]), 0)
	return table


def _edit_rows(view, meta, edits):
	out = []
	for edit in edits or []:
		if not isinstance(edit, dict):
			continue
		fieldname = _string(edit.get("field")) or "?"
		df = _field_df(meta, fieldname)
		if view.is_sensitive(fieldname):
			find = replace = _hidden()
		else:
			find = _clip(str(edit.get("find") or ""), 120)
			replace = _clip(str(edit.get("replace") or ""), 120)
		out.append({"label": _label(meta, df, fieldname), "find": find, "replace": replace})
	return out


def _record(view, op):
	"""Everything shown about one record the call touches."""
	doctype = op["doctype"]
	meta = view.meta(doctype)
	record = {
		"action": op["action"],
		"doctype": doctype,
		"doctype_label": _(doctype) if doctype else _("record"),
		"name": op["name"],
		"title": None,
		"fields": [],
		"tables": [],
		"edits": [],
		"current": "n/a",
		"stale": None,
		"unknown_doctype": bool(doctype) and meta is None,
	}
	current = None
	if view.include_current and op["action"] in EXISTING_RECORD_ACTIONS and op["name"]:
		current, record["current"] = view.load(doctype, op["name"])
	record["title"] = _record_title(view, meta, doctype, op["name"], current, op["data"], op["action"])
	if current is not None and view.created_at and _later(current.get("modified"), view.created_at):
		by = _fullname(current.get("modified_by"))
		at = _format_when(current.get("modified"))
		record["stale"] = {
			"by": by,
			"at": at,
			"text": _("Changed by {0} at {1}, after this was proposed.").format(by or _("someone"), at),
		}
	if op["action"] in ("create", "update") and op["data"]:
		record["fields"], record["tables"] = _field_rows(view, op, meta, current)
	if op["edits"]:
		record["edits"] = _edit_rows(view, meta, op["edits"])
	return record


# ------------------------------------------------------------------------------------ headlines


def _named(record):
	""" "Task TASK-1 “Fix pump”" (the title only when the user may read it)."""
	text = f"{record['doctype_label']} {record['name'] or ''}".strip()
	if record["title"]:
		text += f" “{_clip(record['title'], 60)}”"
	return text


def _context(record, data):
	if not isinstance(data, dict):
		return ""
	project = _string(data.get("project"))
	if project and project != REDACTED:
		return " " + _("in project {0}").format(_clip(project, 60))
	ref_doctype, ref_name = _string(data.get("reference_doctype")), _string(data.get("reference_name"))
	if ref_doctype and ref_name:
		return " " + _("on {0} {1}").format(_(ref_doctype), _clip(ref_name, 60))
	return ""


def _row_counts(table):
	"""How many rows a table adds, removes and changes in all, not just the ones shown."""
	counts = table.get("counts") or {}
	return {kind: counts.get(kind, len(table[kind])) for kind in ("added", "removed", "changed")}


def _change_phrase(fields, tables, show_values=True):
	"""What changes on one record: "Status Working → Completed", "Status, Priority and 3 more"."""
	changed = [f for f in fields if f["changed"]]
	table_bits = []
	for table in tables:
		total = _row_counts(table)
		counts = []
		if table.get("not_compared"):
			counts.append(
				_("{0} rows replaced by {1}").format(
					table["not_compared"]["before"], table["not_compared"]["after"]
				)
			)
		if total["added"]:
			counts.append(_("{0} added").format(total["added"]))
		if total["removed"]:
			counts.append(_("{0} removed").format(total["removed"]))
		if total["changed"]:
			counts.append(_("{0} changed").format(total["changed"]))
		if table.get("reordered"):
			counts.append(_("rows reordered"))
		if counts:
			table_bits.append(_("{0} ({1})").format(table["label"], ", ".join(counts)))
	# A change the display hides is named, never shown as "X → X".
	short = all(
		len(str(f["after"])) <= HEADLINE_VALUE_CHARS
		and len(str(f["before"] or "")) <= HEADLINE_VALUE_CHARS
		and not f.get("detail")
		for f in changed
	)
	if show_values and changed and len(changed) <= HEADLINE_FIELDS and short:
		bits = [
			f"{f['label']} {f['before']} → {f['after']}"
			if f["before"] is not None
			else f"{f['label']} → {f['after']}"
			for f in changed
		]
	elif len(changed) <= 3:
		bits = [f["label"] for f in changed]
	else:
		bits = [f["label"] for f in changed[:2]] + [_("{0} more fields").format(len(changed) - 2)]
	return ", ".join(bits + table_bits)


def _single_headline(record, call, op, tool_name):
	action = record["action"]
	label = record["doctype_label"]
	if action == "create":
		if call["validate_only"]:
			return _("Check {0} {1} against its rules (nothing is saved)").format(_article(label), label)
		verb = _("Create and submit") if call["submit"] else _("Create")
		text = f"{verb} {_article(label)} {label}"
		if record["title"]:
			text += f" “{_clip(record['title'], 60)}”"
		return text + _context(record, op["data"])
	if action == "update":
		target = _named(record)
		if call["validate_only"]:
			return _("Check a change to {0} against its rules (nothing is saved)").format(target)
		phrase = _change_phrase(record["fields"], record["tables"])
		if record["edits"]:
			# FAC applies `edits` and `data` in one save: the headline names both.
			edited = ", ".join(sorted({e["label"] for e in record["edits"]}))
			if phrase:
				return _("Change {0}: edit the text of {1}; {2}").format(target, edited, phrase)
			return _("Edit the text of {0} on {1}").format(edited, target)
		if not phrase:
			if record["fields"] and record["current"] == "shown":
				return _("Save {0} with no field changing").format(target)
			return _("Change {0}").format(target)
		return _("Change {0}: {1}").format(target, phrase)
	if action == "delete":
		text = _("Delete {0}").format(_named(record))
		return text + (" " + _("(even if other records link to it)") if call["force"] else "")
	if action == "cancel":
		text = _("Cancel {0} (permanent)").format(_named(record))
		if call["reason"] and call.get("show_model_text", True):
			text += f": “{_clip(call['reason'], 80)}”"
		return text
	if action == "submit":
		return _("Submit {0}").format(_named(record))
	if action == "amend":
		return _("Amend {0} (makes a new draft copy)").format(_named(record))
	if action == "workflow":
		what = call["workflow_action"] or _("the next workflow step")
		return _("Apply “{0}” to {1}").format(_clip(what, 60), _named(record))
	if action == "other":
		return _("Run document action “{0}” on {1}").format(call["document_action"], _named(record))
	return tool_name.replace("_", " ").capitalize()


def _batch_headline(records, call, tool_name):
	count = len(records) + call["more"]
	doctypes = []
	for record in records:
		if record["doctype_label"] not in doctypes:
			doctypes.append(record["doctype_label"])
	action = records[0]["action"] if records else "update"
	verb = {"create": _("Create"), "update": _("Change"), "delete": _("Delete")}.get(action, _("Change"))
	if action == "create" and call["submit"]:
		verb = _("Create and submit")
	if call["validate_only"]:
		verb = _("Check")
	if len(doctypes) == 1:
		text = f"{verb} {count} {_plural(doctypes[0], count)}"
	else:
		tally = []
		for label in doctypes:
			n = sum(1 for r in records if r["doctype_label"] == label)
			tally.append(f"{n} {_plural(label, n)}")
		text = _("{0} {1} records: {2}").format(verb, count, ", ".join(tally))
	if action == "update" and records:
		# Every record gets the same values (FAC's `names` with one `data`, or a list that happens
		# to): say what they become. Compared over every proposed value, not only the ones that
		# change, because a record that already holds a value shows it as unchanged.
		signatures = {
			(tuple((f["label"], f["after"]) for f in r["fields"]), tuple(t["label"] for t in r["tables"]))
			for r in records
		}
		if len(signatures) == 1:
			fields = records[0]["fields"]
			short = all(len(str(f["after"])) <= HEADLINE_VALUE_CHARS for f in fields)
			if fields and len(fields) <= HEADLINE_FIELDS and short and not records[0]["tables"]:
				text += ": " + ", ".join(f"{f['label']} → {f['after']}" for f in fields)
			else:
				phrase = ", ".join(
					[f["label"] for f in fields[:3]] + [t["label"] for t in records[0]["tables"]]
				)
				if phrase:
					text += ": " + phrase
	if call["validate_only"]:
		text += " " + _("(nothing is saved)")
	return text


def _record_line(record):
	"""One batch row, in a line: what changes on this record."""
	action = record["action"]
	if action == "create":
		bits = []
		for field in record["fields"][:3]:
			bits.append(f"{field['label']}: {field['after']}" + _too_long_mark(field))
		bits.extend(_("{0} is too long").format(f["label"]) for f in record["fields"][3:] if f.get("warning"))
		for table in record["tables"][:1]:
			bits.append(_("{0}: {1} rows").format(table["label"], _row_counts(table)["added"]))
		return " · ".join(bits)
	if action == "update":
		changed = [f for f in record["fields"] if f["changed"]]
		bits = [
			(
				f"{f['label']} ({f['detail']})"
				if f.get("detail")
				else f"{f['label']}: {f['before']} → {f['after']}"
				if f["before"] is not None
				else f"{f['label']} → {f['after']}"
			)
			+ _too_long_mark(f)
			for f in changed[:3]
		]
		if record["edits"]:
			bits = [_("edits {0}").format(", ".join(sorted({e["label"] for e in record["edits"]}))), *bits]
		bits.extend(_("{0} is too long").format(f["label"]) for f in changed[3:] if f.get("warning"))
		if len(changed) > 3:
			bits.append(_("and {0} more").format(len(changed) - 3))
		table_phrase = _change_phrase([], record["tables"])
		if table_phrase:
			bits.append(table_phrase)
		return "; ".join(bits) or _("no field changes")
	return record["title"] or ""


def _too_long_mark(field):
	return " " + _("(too long)") if field.get("warning") else ""


def _record_label(record, index, mixed):
	"""A batch row's first column: the record's name (and title), its DocType too when they differ."""
	if record["action"] == "create":
		label = record["title"] or _("Record {0}").format(index + 1)
	else:
		label = str(record["name"] or "?")
		if record["title"]:
			label += f" “{_clip(record['title'], 60)}”"
	return f"{record['doctype_label']} {label}" if mixed else label


# ------------------------------------------------------------------------------------ the outcome


def _parse_result(text):
	if not text:
		return None
	try:
		return json.loads(text)
	except Exception:
		return None


def _outcome(view, action, ops, call, tool_name):
	status = action.get("status") or "Pending"
	outcome = {"status": status, "links": [], "failures": [], "error": None, "text": "", "more_links": 0}
	if status == "Executed":
		deleting = bool(ops) and all(op["action"] == "delete" for op in ops)
		result = _parse_result(action.get("result"))
		pairs = []
		if isinstance(result, dict):
			rows = result.get("results")
			if isinstance(rows, list):
				for row in rows:
					if not isinstance(row, dict):
						continue
					row_doctype = (
						_string(row.get("doctype"))
						or _string(result.get("doctype"))
						or action.get("target_doctype")
					)
					row_name = _string(row.get("name"))
					if row.get("success") is False:
						outcome["failures"].append(
							{
								"record": _clip(_string(row.get("record")) or row_name or "?", 80),
								"error": plain_error(row.get("error") or row.get("message"))
								or _("no reason given"),
							}
						)
					elif row_doctype and row_name:
						pairs.append((row_doctype, row_name))
			elif _string(result.get("name")):
				pairs.append(
					(
						_string(result.get("doctype")) or action.get("target_doctype"),
						_string(result.get("name")),
					)
				)
			elif tool_name in RESULT_NAME_KEYS and _string(result.get(RESULT_NAME_KEYS[tool_name])):
				pairs.append(
					(
						TOOL_TARGET_DOCTYPES.get(tool_name) or action.get("target_doctype"),
						_string(result.get(RESULT_NAME_KEYS[tool_name])),
					)
				)
		# The card's own target is a fallback for a result too long to keep whole, never for a
		# create: there target_name is the call's `name` argument if the model passed one, which
		# FAC ignores and confirming keeps.
		creating = bool(ops) and any(op["action"] == "create" for op in ops)
		if (
			not pairs
			and not creating
			and not outcome["failures"]
			and action.get("target_doctype")
			and action.get("target_name")
		):
			pairs.append((action.get("target_doctype"), action.get("target_name")))
		if deleting or (call and call.get("validate_only")):
			pairs = []
		seen = set()
		for doctype, name in pairs:
			if (doctype, name) in seen or not view.doctype_exists(doctype):
				continue
			seen.add((doctype, name))
			if len(outcome["links"]) >= MAX_LINKS:
				outcome["more_links"] += 1
				continue
			outcome["links"].append(
				{
					"doctype": doctype,
					"name": str(name),
					"label": _("Open {0} {1}").format(_(doctype), name),
					"path": _desk_path(doctype, name),
					"route": ["Form", doctype, str(name)],
				}
			)
		decided = _("Confirmed by {0} at {1}.").format(
			_fullname(action.get("decided_by")) or _("someone"), _format_when(action.get("decided_at"))
		)
		if deleting:
			outcome["text"] = _("Done: deleted. {0}").format(decided)
		elif call and call.get("validate_only"):
			outcome["text"] = _("Done: checked, and nothing was saved. {0}").format(decided)
		elif outcome["failures"]:
			failed = len(outcome["failures"])
			outcome["text"] = (
				_("Done, with 1 record not saved. {0}").format(decided)
				if failed == 1
				else _("Done, with {0} records not saved. {1}").format(failed, decided)
			)
		else:
			outcome["text"] = _("Done. {0}").format(decided)
	elif status == "Failed":
		outcome["error"] = plain_error(action.get("error")) or _("It failed, and no reason was recorded.")
		outcome["text"] = _("It did not run: {0}").format(outcome["error"])
	elif status == "Cancelled":
		outcome["text"] = _("Canceled by {0} at {1}. Nothing ran.").format(
			_fullname(action.get("decided_by")) or _("someone"), _format_when(action.get("decided_at"))
		)
	elif status == "Expired":
		outcome["text"] = _("Expired at {0} before anyone confirmed it. Nothing ran.").format(
			_format_when(action.get("expires_at"))
		)
	elif status == "Confirmed":
		outcome["text"] = _(
			"Confirmed by {0} at {1}, and no result was recorded: it is still running or it stopped before finishing."
		).format(_fullname(action.get("decided_by")) or _("someone"), _format_when(action.get("decided_at")))
	else:
		outcome["text"] = _("Waiting for {0} to confirm, before {1}.").format(
			_fullname(action.get("requested_by")) or _("the person it was proposed for"),
			_format_when(action.get("expires_at")),
		)
	return outcome


# ----------------------------------------------------------------------------- generic arguments


def _argument_rows(view, args):
	"""Any other tool's arguments as label and value, credential-like ones hidden."""
	rows = []
	if not isinstance(args, dict):
		return rows
	for key, value in list(args.items())[:30]:
		fieldname = str(key)
		if view.is_sensitive(fieldname) or value == REDACTED:
			shown = _hidden()
		elif isinstance(value, dict | list):
			try:
				shown = _clip(json.dumps(value, default=str, ensure_ascii=False), 300)
			except Exception:
				shown = _clip(str(value), 300)
		elif isinstance(value, bool):
			shown = _("Yes") if value else _("No")
		elif value is None or value == "":
			shown = _empty()
		else:
			shown = _clip(_plain_text(value), 300)
		rows.append({"label": _humanize(fieldname), "value": shown})
	return rows


# ------------------------------------------------------------------------------------- the view


def _get(action, key):
	if isinstance(action, dict):
		return action.get(key)
	return getattr(action, key, None)


def _action_dict(action):
	keys = (
		"name",
		"tool_name",
		"summary",
		"status",
		"requested_by",
		"client_id",
		"expires_at",
		"creation",
		"decided_by",
		"decided_at",
		"target_doctype",
		"target_name",
		"arguments",
		"result",
		"error",
	)
	return {key: _get(action, key) for key in keys}


def describe_pending_action(action, *, include_current=None, include_model_text=True):
	"""The card in plain words, as data, plain text and escaped HTML. Reads, never writes.

	``action`` is an AI Pending Action document (or a dict of its fields). Everything is as the
	session user may see it. ``include_current`` defaults to "while the card is Pending"; pass
	False to build the headline from the card's arguments without loading any target record (the
	notification does). Link titles are still looked up, each behind the user's read permission
	and at most ``MAX_TITLE_LOOKUPS`` of them.

	``model_text`` lists the free text the model wrote that is not itself a value being written
	(a cancel's ``reason``; the stored summary, when a tool has no record view and the headline
	falls back to it). ``include_model_text=False`` keeps all of it out of the headline,
	``text`` and ``html``, for a surface that must show only what will change.

	Returns ``{"headline", "kind", "batch", "records", "rows", "arguments", "notes",
	"model_text", "outcome", "text", "html"}``. ``text`` is the whole view in plain lines
	("Status: Working → Completed"), and is the same for the same card and record state: no
	relative times, fields in the order the call gave them. ``html`` is the same view for the
	Desk, every value escaped.
	"""
	card = _action_dict(action)
	tool_name = card.get("tool_name") or ""
	status = card.get("status") or "Pending"
	if include_current is None:
		include_current = status == "Pending"
	view = _View(include_current, card.get("creation"))
	notes = []
	try:
		args = json.loads(card.get("arguments") or "{}")
	except Exception:
		args = None
		notes.append(_("The card's arguments could not be read; the raw text is under Details."))

	ops, call = _operations(tool_name, args)
	model_text = []
	if call:
		call["show_model_text"] = include_model_text
		if call["reason"]:
			model_text.append({"label": _("Reason given"), "value": _clip(call["reason"], 300)})
	records = [_record(view, op) for op in ops] if ops else []
	batch = bool(call and call["batch"])
	mixed = len({r["doctype_label"] for r in records}) > 1

	if call and call["planned"]:
		planned = call["planned"]
		headline = _("Create the {0} missing records planned for import {1}").format(
			planned.get("count") or "?", planned.get("import_session") or "?"
		)
		kind = "create"
	elif records and batch:
		headline = _batch_headline(records, call, tool_name)
		kind = records[0]["action"]
	elif records:
		headline = _single_headline(records[0], call, ops[0], tool_name)
		kind = records[0]["action"]
	else:
		fallback = tool_name.replace("_", " ").capitalize() or _("AI action")
		summary = _string(card.get("summary"))
		if summary:
			model_text.append({"label": _("Summary"), "value": _clip(summary, 300)})
		headline = _clip(summary if summary and include_model_text else fallback, 300)
		kind = "other"

	rows = []
	if batch:
		for i, record in enumerate(records):
			rows.append(
				{
					"record": _record_label(record, i, mixed),
					"change": _record_line(record),
					"doctype": record["doctype"],
					"name": record["name"],
					"stale": record["stale"]["text"] if record["stale"] else None,
				}
			)

	if call:
		if call["validate_only"]:
			notes.append(_("This is a check only: nothing will be saved."))
		if call["submit"] and not call["validate_only"]:
			notes.append(
				_("It will also be submitted. A submitted record can only be cancelled, not edited.")
			)
		if batch and call["mode"] == "continue":
			notes.append(
				_("Each record is saved on its own: any that fail are skipped and the rest are kept.")
			)
		elif batch:
			notes.append(_("All of them are saved, or none are."))
		if call["more"]:
			notes.append(_("{0} more records are not listed here.").format(call["more"]))
		if any(r["action"] == "cancel" for r in records):
			notes.append(
				_(
					"Cancelling cannot be undone. On accounting and stock records it reverses their ledger entries."
				)
			)
		if call["document_action"] is not None:
			notes.append(
				_(
					"“{0}” is not an action this tool knows (submit, cancel or amend). Expect it to be refused; if it is not, check the record afterwards."
				).format(call["document_action"])
			)
		if call["planned"] and call["planned"].get("shared"):
			for doctype, values in call["planned"]["shared"].items():
				if isinstance(values, dict):
					shared = ", ".join(
						f"{_humanize(k)}: {_hidden() if view.is_sensitive(str(k)) else _clip(str(v), 60)}"
						for k, v in values.items()
					)
					notes.append(_("Every new {0} gets {1}.").format(_(str(doctype)), shared))
	if include_current and records:
		states = {r["current"] for r in records if r["action"] in EXISTING_RECORD_ACTIONS}
		if "hidden" in states:
			# One sentence for "cannot read" and "not found": see _View.load.
			notes.append(
				_("Current values are not shown for a record you cannot read, or one that was not found.")
			)
		if view.not_loaded:
			notes.append(_("Current values are shown for the first {0} records only.").format(MAX_LOADS))
		if any(r["unknown_doctype"] for r in records):
			notes.append(_("A DocType this names does not exist on this site."))
	if any(not f["known"] for r in records for f in r["fields"]) and records:
		notes.append(_("Some values name fields this DocType does not have."))
	if any(f.get("warning") for r in records for f in r["fields"]):
		notes.append(
			_(
				"A value is longer than its field holds, so confirming will fail. Ask the assistant to shorten it."
			)
		)

	outcome = _outcome(view, card, ops or [], call, tool_name)
	arguments = [] if records or (call and call["planned"]) else _argument_rows(view, args)
	described = {
		"name": card.get("name"),
		"status": status,
		"headline": headline,
		"kind": kind,
		"batch": batch,
		"records": records,
		"rows": rows,
		"arguments": arguments,
		"notes": notes,
		"model_text": model_text,
		"outcome": outcome,
		"requested_by": _fullname(card.get("requested_by")),
		"client_id": card.get("client_id") or "",
	}
	described["text"] = render_text(described)
	described["html"] = render_html(described)
	return described


# ------------------------------------------------------------------------------------- rendering


def _shows_before(record):
	"""Whether a record's view has a "Now" column: an update whose record the viewer could read."""
	return record["action"] == "update" and record["current"] == "shown"


def _field_line(field, show_before):
	if show_before and field["before"] is not None:
		if not field["changed"]:
			line = f"{field['label']}: {field['after']} " + _("(no change)")
		else:
			line = f"{field['label']}: {field['before']} → {field['after']}"
	else:
		line = f"{field['label']}: {field['after']}"
	if field.get("detail"):
		line += f" [{field['detail']}]"
	if field.get("warning"):
		line += f" [{field['warning']}]"
	return line


def render_text(described):
	"""The view as plain text: the headline, then one line per change, then the outcome."""
	lines = [described["headline"]]
	stale = [r["stale"]["text"] for r in described["records"] if r["stale"]]
	if described["batch"]:
		for row in described["rows"]:
			line = f"- {row['record']}"
			if row["change"]:
				line += f": {row['change']}"
			if row["stale"]:
				line += f" ({row['stale']})"
			lines.append(line)
	else:
		for record in described["records"]:
			for field in record["fields"]:
				lines.append("  " + _field_line(field, _shows_before(record)))
			for table in record["tables"]:
				lines.extend("  " + line for line in _table_lines(table))
			for edit in record["edits"]:
				lines.append(
					"  "
					+ _("{0}: replace “{1}” with “{2}”").format(edit["label"], edit["find"], edit["replace"])
				)
		lines.extend(stale)
	for row in described["arguments"]:
		lines.append(f"  {row['label']}: {row['value']}")
	lines.extend(described["notes"])
	outcome = described["outcome"]
	if outcome["text"] and described["status"] != "Pending":
		lines.append(outcome["text"])
	for link in outcome["links"]:
		lines.append(f"  {link['label']}")
	for failure in outcome["failures"]:
		lines.append("  " + _("Not saved: {0}: {1}").format(failure["record"], failure["error"]))
	return "\n".join(line for line in lines if line is not None)


def _table_lines(table):
	lines = []
	if table["mode"] == "replace":
		lines.append(_("{0}: the whole table is replaced").format(table["label"]))
	else:
		lines.append(f"{table['label']}:")
	for row in table["added"]:
		lines.append(f"  + {row}")
	for row in table["removed"]:
		lines.append(f"  − {row}")
	for change in table["changed"]:
		bits = [
			(
				f"{c['label']} {c['before']} → {c['after']}"
				if c["before"] is not None
				else f"{c['label']} → {c['after']}"
			)
			+ (f" [{c['detail']}]" if c.get("detail") else "")
			for c in change["fields"]
		]
		lines.append(f"  ~ {change['row']}: " + ", ".join(bits))
	if table["more"]:
		lines.append("  " + _("and {0} more rows").format(table["more"]))
	if table["mode"] == "replace" and table["replaced_unknown"]:
		lines.append("  " + _("(the rows it replaces are not shown)"))
	if table.get("not_compared"):
		lines.append("  " + _not_compared_line(table))
	if table.get("reordered"):
		lines.append("  " + _("(rows are re-created in this order)"))
	if table.get("hidden_columns"):
		lines.append("  " + _("(columns you cannot read are not compared)"))
	return lines


def _not_compared_line(table):
	return _("({0} rows replaced by {1}; rows not compared one by one)").format(
		table["not_compared"]["before"], table["not_compared"]["after"]
	)


_BOX = "border-left:3px solid {color};padding:6px 10px;margin:8px 0;background:var(--subtle-fg,transparent)"


def _html_value(value, kind):
	if value is None:
		return '<span class="text-muted">—</span>'
	if kind == "before":
		return f'<span class="text-muted">{esc(value)}</span>'
	return f"<b>{esc(value)}</b>"


def _html_fields(record, show_before):
	if not record["fields"]:
		return ""
	head = (
		f"<th>{esc(_('Field'))}</th><th>{esc(_('Now'))}</th><th>{esc(_('Will be'))}</th>"
		if show_before
		else f"<th>{esc(_('Field'))}</th><th>{esc(_('Set to'))}</th>"
	)
	body = []
	for field in record["fields"]:
		row_style = "" if field["changed"] else ' style="opacity:0.6"'
		cells = f"<td>{esc(field['label'])}</td>"
		if show_before:
			cells += f"<td>{_html_value(field['before'], 'before')}</td>"
		after = _html_value(field["after"], "after")
		if field.get("detail"):
			after += f'<div class="ee-apa-detail" style="color:var(--orange-600,orange)">{esc(field["detail"])}</div>'
		if field.get("warning"):
			after += (
				f'<div class="ee-apa-warning" style="color:var(--red-600,red)">{esc(field["warning"])}</div>'
			)
		cells += f"<td>{after}</td>"
		body.append(f"<tr{row_style}>{cells}</tr>")
	return (
		'<table class="table table-sm table-bordered" style="margin:6px 0">'
		f"<thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"
	)


def _html_table(table):
	parts = [f'<div style="margin:6px 0"><b>{esc(table["label"])}</b>']
	if table["mode"] == "replace":
		parts.append(f' <span class="text-muted">{esc(_("(the whole table is replaced)"))}</span>')
	parts.append('<ul style="margin:2px 0 0 0;padding-left:18px">')
	for row in table["added"]:
		parts.append(f'<li><span style="color:var(--green-600,green)">+</span> {esc(row)}</li>')
	for row in table["removed"]:
		parts.append(f'<li><span style="color:var(--red-600,red)">−</span> <s>{esc(row)}</s></li>')
	for change in table["changed"]:
		bits = ", ".join(
			(
				f"{esc(c['label'])} {_html_value(c['before'], 'before')} → {_html_value(c['after'], 'after')}"
				if c["before"] is not None
				else f"{esc(c['label'])} → {_html_value(c['after'], 'after')}"
			)
			+ (
				f' <span class="ee-apa-detail" style="color:var(--orange-600,orange)">({esc(c["detail"])})</span>'
				if c.get("detail")
				else ""
			)
			for c in change["fields"]
		)
		parts.append(f"<li>~ {esc(change['row'])}: {bits}</li>")
	if table["more"]:
		parts.append(f'<li class="text-muted">{esc(_("and {0} more rows").format(table["more"]))}</li>')
	if table["mode"] == "replace" and table["replaced_unknown"]:
		parts.append(f'<li class="text-muted">{esc(_("(the rows it replaces are not shown)"))}</li>')
	if table.get("not_compared"):
		parts.append(f'<li class="text-muted">{esc(_not_compared_line(table))}</li>')
	if table.get("reordered"):
		parts.append(f'<li class="text-muted">{esc(_("(rows are re-created in this order)"))}</li>')
	if table.get("hidden_columns"):
		parts.append(f'<li class="text-muted">{esc(_("(columns you cannot read are not compared)"))}</li>')
	parts.append("</ul></div>")
	return "".join(parts)


def render_html(described):
	"""The view for the Desk. Every value is escaped; nothing from the card is inserted raw."""
	out = ['<div class="ee-apa-view">']
	out.append(
		f'<div class="ee-apa-headline" style="font-size:var(--text-lg,1.1em);font-weight:600;margin-bottom:2px">'
		f"{esc(described['headline'])}</div>"
	)
	who = described["requested_by"]
	if who:
		meta_line = _("Proposed by an assistant for {0}").format(who)
		if described["client_id"]:
			meta_line += " " + _("through {0}").format(described["client_id"])
		out.append(f'<div class="text-muted small">{esc(meta_line)}</div>')

	outcome = described["outcome"]
	status = described["status"]
	if status == "Executed":
		color = "var(--orange-500,orange)" if outcome["failures"] else "var(--green-500,green)"
		box = [f'<div class="ee-apa-outcome" style="{_BOX.format(color=color)}">{esc(outcome["text"])}']
		if len(outcome["links"]) == 1:
			# The form also draws this as its primary button; the link keeps the HTML whole
			# wherever else it is shown.
			link = outcome["links"][0]
			box.append(f' <a class="ee-apa-open" href="{esc(link["path"])}">{esc(link["label"])}</a>')
		elif len(outcome["links"]) > 1:
			box.append('<ul style="margin:4px 0 0 0;padding-left:18px">')
			for link in outcome["links"]:
				box.append(f'<li><a href="{esc(link["path"])}">{esc(link["label"])}</a></li>')
			if outcome["more_links"]:
				box.append(
					f'<li class="text-muted">{esc(_("and {0} more").format(outcome["more_links"]))}</li>'
				)
			box.append("</ul>")
		for failure in outcome["failures"]:
			box.append(
				f'<div style="color:var(--red-600,red)">{esc(_("Not saved: {0}: {1}").format(failure["record"], failure["error"]))}</div>'
			)
		box.append("</div>")
		out.append("".join(box))
	elif status == "Failed":
		out.append(
			f'<div class="ee-apa-outcome" style="{_BOX.format(color="var(--red-500,red)")}">'
			f"<b>{esc(_('It did not run.'))}</b> {esc(outcome['error'])}</div>"
		)
	elif status in ("Cancelled", "Expired", "Confirmed"):
		out.append(
			f'<div class="ee-apa-outcome" style="{_BOX.format(color="var(--gray-500,gray)")}">{esc(outcome["text"])}</div>'
		)
	else:
		out.append(f'<div class="text-muted small">{esc(outcome["text"])}</div>')

	for record in described["records"]:
		if record["stale"]:
			out.append(
				f'<div class="ee-apa-stale" style="{_BOX.format(color="var(--orange-500,orange)")}">'
				f"{esc(record['stale']['text'])}</div>"
			)
			if described["batch"]:
				break

	if described["batch"]:
		head = f"<th>{esc(_('Record'))}</th><th>{esc(_('What changes'))}</th>"
		body = "".join(
			f"<tr><td>{esc(row['record'])}</td><td>{esc(row['change'])}"
			+ (
				f' <span style="color:var(--orange-600,orange)">({esc(row["stale"])})</span>'
				if row["stale"]
				else ""
			)
			+ "</td></tr>"
			for row in described["rows"]
		)
		out.append(
			'<table class="table table-sm table-bordered" style="margin:6px 0">'
			f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
		)
	else:
		for record in described["records"]:
			out.append(_html_fields(record, _shows_before(record)))
			for table in record["tables"]:
				out.append(_html_table(table))
			if record["edits"]:
				out.append('<ul style="margin:6px 0;padding-left:18px">')
				for edit in record["edits"]:
					out.append(
						f"<li>{esc(edit['label'])}: {esc(_('replace'))} <s>{esc(edit['find'])}</s> "
						f"{esc(_('with'))} <b>{esc(edit['replace'])}</b></li>"
					)
				out.append("</ul>")

	if described["arguments"]:
		body = "".join(
			f"<tr><td>{esc(row['label'])}</td><td>{esc(row['value'])}</td></tr>"
			for row in described["arguments"]
		)
		out.append(
			f'<table class="table table-sm table-bordered" style="margin:6px 0"><tbody>{body}</tbody></table>'
		)

	if described["notes"]:
		out.append('<ul class="text-muted small" style="margin:6px 0 0 0;padding-left:18px">')
		out.extend(f"<li>{esc(note)}</li>" for note in described["notes"])
		out.append("</ul>")
	out.append("</div>")
	return "".join(out)


# --------------------------------------------------------------------------------- notification


def notification_headline(action):
	"""The plain headline for the Desk notification a new card sends its requester.

	Built with ``include_current=False``: no target record is loaded in the gate's proposal path.
	A Link value's title is still looked up as the requester (``frappe.has_permission``, then
	``db.get_value``, at most ``MAX_TITLE_LOOKUPS``), as on the card itself. Unescaped: the gate
	escapes it for the in-app title. Only the title shows: v16.61's bell renders ``title`` and
	nothing else, clicking it opens the card, and an Alert is never emailed.
	"""
	return describe_pending_action(action, include_current=False)["headline"]


# ------------------------------------------------------------------------------------- endpoint


@frappe.whitelist(methods=["GET"])
def get_card_view(name):
	"""The plain view of one AI Pending Action for its form. Read-only: it writes and commits nothing.

	GET, because it changes nothing. It checks the card's own read permission first, so a user
	who may not open the card learns nothing from it, and then shows each target record only as
	far as that user may read it (``describe_pending_action``). A token-authenticated request is
	not refused, unlike ``gating_api``: reading a card decides nothing, and the token's user could
	read the same records through the API.
	"""
	if not isinstance(name, str) or not name.strip():
		frappe.throw(_("Say which AI Pending Action to show."))
	name = name.strip()
	if not frappe.has_permission("AI Pending Action", "read", doc=name):
		frappe.throw(_("You cannot read this AI Pending Action."), frappe.PermissionError)
	action = frappe.get_doc("AI Pending Action", name)
	return describe_pending_action(action)
