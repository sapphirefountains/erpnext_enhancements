# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The room rule: an answer goes in a space's thread only if everyone in the space may read what it
came from. Otherwise it goes to the person who asked, privately, and the thread gets a note saying so.

ADR 0020 decision 5. The rule is built to fail toward privacy: anything it cannot check makes the answer
private, never public.

**What an answer came from** (:func:`records_from_call`, pure). As the job calls tools it collects, per
call, the ERPNext records the result put in front of Claude:

* ``get_document`` and ``fetch``: the record named in the call, plus every record in the result.
* ``search``: the ``Doctype/name`` of each hit. ``search_documents``: each hit's doctype and name.
* ``list_documents``: the whole doctype (``(doctype, None)``), because a list also says how many records
  there are, and which ones. A whole doctype passes only for a person whose read of it is unrestricted.
* The tools that change something: the record the call names, and any record in its result. A proposed
  change returns a card, not a record.
* ``NO_RECORD_TOOLS`` (fields, report filters, a water calculation): nothing.
* **Any other tool** reads records the rule cannot list (an app tool's board or summary), so the answer
  is private. So is an answer whose conversation history holds an earlier private answer.

**Who is in the space** (:func:`classify_members`, pure). The Chat API's member list, read as the app.
It is answered privately when the list is empty or could not be read, when it does not include the
asker (so it is not the whole list), when a Google Group is a member (its people cannot be checked),
when it has more than ``MAX_ROOM_MEMBERS`` people, or when anyone in it has not linked Google Chat to
ERPNext or has a disabled account.

**May they read it** (:func:`can_read`, frappe). For each person and record: Frappe's own
``has_permission`` on the record, as that person (roles, User Permissions, sharing, owner rules, an
app's ``has_permission`` hook), and the field levels the asker can read must all be ones that person
can read too, or a field only the asker sees could be in the answer. For a whole doctype: read through
a role that is not limited to the owner, no User Permissions on the person at all, and no app hook that
narrows the doctype's lists or records.

What it does not cover, written down in the module README: someone who joins the space later reads the
thread's history, and the rule is checked when the answer is posted, not when it is read.
"""

import json

from erpnext_enhancements.claude_chat import constants as c

#: Tools whose call names one record: (doctype argument, name argument).
_NAMED = {"get_document": ("doctype", "name"), "update_document": ("doctype", "name")}
#: Tools whose result is made of records the rule can list (with the WRITE_TOOLS).
_RECORD_RESULTS = frozenset({"get_document", "fetch", "search", "search_documents", "list_documents"})


def records_from_call(name, arguments, result):
	"""The records one tool call put in front of Claude, and why the rule cannot tell, if it cannot.

	Returns ``(records, unknown)``: a set of ``(doctype, name)``, where a name of None means the whole
	doctype, and a sentence or None. ``result`` is what the tool returned (a JSON string, a dict, or the
	text of an error). Pure."""
	args = arguments if isinstance(arguments, dict) else {}
	if name in c.NO_RECORD_TOOLS:
		return set(), None
	if name not in _RECORD_RESULTS and name not in c.WRITE_TOOLS:
		return set(), f"{name} reads records the room rule cannot list"
	records = set()
	if name in _NAMED:
		doctype_arg, name_arg = _NAMED[name]
		_add(records, args.get(doctype_arg), args.get(name_arg))
	if name == "fetch":
		_add_id(records, args.get("id"))
	if name == "list_documents":
		doctype = _text(args.get("doctype"))
		if not doctype:
			return set(), "a list without a doctype"
		records.add((doctype, None))
	if name in c.WRITE_TOOLS:
		_add(records, args.get("reference_doctype"), args.get("reference_name"))
	data = _parsed(result)
	if data is None and isinstance(result, str) and result.strip():
		return records, f"{name} returned text the room rule cannot read"
	if name == "search":
		for hit in (data.get("results") or []) if isinstance(data, dict) else []:
			if isinstance(hit, dict):
				_add_id(records, hit.get("id"))
	elif name != "list_documents":
		default = _text(args.get("doctype")) if name == "search_documents" else None
		_walk(data, records, default)
	if len(records) > c.MAX_ROOM_RECORDS:
		return records, f"the answer drew on more than {c.MAX_ROOM_RECORDS} records"
	return records, None


def _text(value):
	return value.strip() if isinstance(value, str) else ""


def _add(records, doctype, name):
	doctype = _text(doctype)
	if isinstance(name, int) and not isinstance(name, bool):
		name = str(name)
	name = _text(name)
	if doctype and name:
		records.add((doctype, name))


def _add_id(records, value):
	"""A ``Doctype/name`` id, as Frappe Assistant Core's ``search`` and ``fetch`` write them."""
	value = _text(value)
	if "/" in value:
		doctype, name = value.split("/", 1)
		_add(records, doctype, name)


def _parsed(result):
	if isinstance(result, (dict, list)):
		return result
	if isinstance(result, str):
		try:
			return json.loads(result)
		except ValueError:
			return None
	return None


def _walk(data, records, default_doctype=None, depth=0):
	"""Every record in a result: a dict with a name and a doctype (or the call's own doctype). A child
	table row (it has a ``parent``) is skipped: who may read it is its parent's question."""
	if depth > 12:
		return
	if isinstance(data, list):
		for item in data:
			_walk(item, records, default_doctype, depth + 1)
		return
	if not isinstance(data, dict):
		return
	if "name" in data and not (data.get("parent") or data.get("parenttype")):
		_add(records, data.get("doctype") or default_doctype, data.get("name"))
	for value in data.values():
		if isinstance(value, (dict, list)):
			_walk(value, records, default_doctype, depth + 1)


def classify_members(memberships, asker_chat_user):
	"""The Chat users to check, and why the space must be answered privately, if it must. Pure.

	``memberships`` is the Chat API's list (``spaces.members.list``). Returns ``(chat_users, problem)``:
	everyone human but the asker, and a sentence or None."""
	if not memberships:
		return [], "the space's member list came back empty"
	humans, found_asker = [], False
	for membership in memberships:
		if not isinstance(membership, dict):
			return [], "a member the room rule cannot read"
		if membership.get("groupMember"):
			return [], "a Google Group is a member of the space"
		member = membership.get("member") or {}
		kind, chat_user = member.get("type") or "", member.get("name") or ""
		if kind == "BOT":
			continue
		if kind != "HUMAN" or not chat_user.startswith("users/"):
			return [], "a member the room rule cannot read"
		if chat_user == asker_chat_user:
			found_asker = True
			continue
		if chat_user not in humans:
			humans.append(chat_user)
	if not found_asker:
		return [], "the member list does not include the person who asked, so it is not the whole list"
	if len(humans) + 1 > c.MAX_ROOM_MEMBERS:
		return [], f"the space has more than {c.MAX_ROOM_MEMBERS} people"
	return humans, None


def decide(records, unknown, members_problem, members, can_read):
	"""Where the answer goes: ``(constants.IN_THREAD or constants.PRIVATELY, reason)``. Pure.

	``members`` are the ERPNext accounts of everyone in the space but the asker, and ``can_read(user,
	doctype, name)`` says whether one of them may read a record (name None: the whole doctype)."""
	if unknown:
		return c.PRIVATELY, unknown[0]
	if members_problem:
		return c.PRIVATELY, members_problem
	for doctype, name in sorted(records, key=lambda r: (r[0], r[1] or "")):
		for user in members:
			if not can_read(user, doctype, name):
				what = f"{doctype} {name}" if name else f"every {doctype} the asker can see"
				return c.PRIVATELY, f"someone in the space cannot read {what}"
	return c.IN_THREAD, ""


def check(doc, records, unknown):
	"""Apply the rule to a finished answer in a space. Returns ``(visibility, reason)``; never raises
	(a failure answers privately)."""
	if unknown:
		return c.PRIVATELY, unknown[0]
	try:
		members, problem = space_members(doc)
		return decide(records, [], problem, members, Reader(doc.asker).can_read)
	except Exception as e:
		return c.PRIVATELY, f"the room rule could not be checked ({type(e).__name__})"


def space_members(doc):
	"""The ERPNext accounts of everyone in the request's space but the asker, and a problem or None."""
	import frappe

	from erpnext_enhancements.claude_chat import chat_api

	chat_users, problem = classify_members(chat_api.list_members(doc.space), doc.chat_user)
	if problem:
		return [], problem
	if not chat_users:
		return [], None
	links = frappe.get_all(
		"Claude Chat Link",
		filters={"chat_user": ["in", chat_users], "status": "Linked"},
		fields=["chat_user", "user"],
	)
	by_chat_user = {row.chat_user: row.user for row in links if row.user}
	missing = [u for u in chat_users if u not in by_chat_user]
	if missing:
		return [], f"{len(missing)} people in the space have not linked Google Chat to ERPNext"
	users = sorted(set(by_chat_user.values()))
	enabled = {
		row.name
		for row in frappe.get_all("User", filters={"name": ["in", users], "enabled": 1}, fields=["name"])
	}
	if set(users) - enabled:
		return [], "someone in the space has a disabled ERPNext account"
	return users, None


class Reader:
	"""Whether a person may read a record, as Frappe decides it, with the asker's field levels as the bar.
	Each answer is cached for the request."""

	def __init__(self, asker):
		self.asker = asker
		self.cache = {}

	def can_read(self, user, doctype, name):
		key = (user, doctype, name)
		if key not in self.cache:
			try:
				self.cache[key] = self._can_read(user, doctype, name)
			except Exception:
				self.cache[key] = False
		return self.cache[key]

	def _can_read(self, user, doctype, name):
		import frappe

		if frappe.is_table(doctype):
			return False  # a child row is read through its parent, which the rule checks instead
		meta = frappe.get_meta(doctype)
		asker_levels = set(meta.get_permlevel_access("read", user=self.asker))
		if not asker_levels <= set(meta.get_permlevel_access("read", user=user)):
			return False
		if name:
			return bool(frappe.has_permission(doctype, "read", doc=name, user=user, print_logs=False))
		return unrestricted_read(meta, user)


def unrestricted_read(meta, user):
	"""Whether ``user`` reads every record of a doctype: what a list the asker saw needs."""
	import frappe
	from frappe.permissions import get_role_permissions, get_user_permissions

	perms = get_role_permissions(meta, user=user)
	if not perms.get("read") or "read" in (perms.get("if_owner") or {}):
		return False
	if get_user_permissions(user):
		return False
	for hook in ("permission_query_conditions", "has_permission"):
		if (frappe.get_hooks(hook) or {}).get(meta.name):
			return False
	return True
