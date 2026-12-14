# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The room rule: an answer goes in a space's thread only if everyone in the space may read what it
came from. Otherwise it goes to the person who asked, privately, and the thread gets a note saying so.

ADR 0020 decision 5. The rule is built to fail toward privacy: anything it cannot check makes the answer
private, never public.

**What an answer came from** (:func:`records_from_call`, pure). As the job calls tools it collects, per
call, the ERPNext records the result put in front of Claude:

* ``get_document`` and ``fetch``: the record named in the call, plus every record in the result.
* ``search``: the ``Doctype/name`` of each hit. ``search_documents``: each hit's doctype and name, or,
  for a ``link_value`` search, the search's doctype and each hit's value. A hit the rule cannot name,
  or a result without a ``results`` list, makes the answer private.
* ``list_documents``: the whole doctype (``(doctype, None)``), because a list also says how many records
  there are, and which ones. A whole doctype passes only for a person whose read of it is unrestricted.
  A list that came back with ``unresolved_filters`` names records of another doctype as suggestions, so
  it makes the answer private.
* **A tool that failed,** or returned ``success: false``: its error text may quote anything, so the
  answer is private.
* The tools that change something: the record the call names, the record a comment or follow-up is
  about (``reference_doctype`` and ``reference_name``, in the call or in the values it sends), and any
  record in its result. A proposed change returns a card, not a record.
* ``NO_RECORD_TOOLS`` (fields, report filters, a water calculation): nothing.
* **Any other tool** reads records the rule cannot list (an app tool's board or summary), so the answer
  is private. So is an answer whose conversation history holds an earlier private answer.

In a space, the system prompt names the read tools the rule can check (``CHECKABLE_READ_TOOLS``) and
tells Claude to use them first when they can answer. That is guidance only: every tool ticked is still
offered, and this rule still decides where each answer goes.

**Who is in the space** (:func:`classify_members`, pure). The Chat API's member list, read as the app.
It is answered privately when the list is empty or could not be read, when it does not include the
asker (so it is not the whole list), when a Google Group is a member (its people cannot be checked),
when it has more than ``MAX_ROOM_MEMBERS`` people, or when anyone in it has not linked Google Chat to
ERPNext or has a disabled account.

**May they read it** (:class:`Reader`, frappe). For each person and record: Frappe's own
``frappe.permissions.has_permission`` on the record, as that person (roles, User Permissions, sharing,
owner rules, an app's ``has_permission`` hook), and the field levels must hold too. Each person's check
runs signed in as that person, because a hook may read the session rather than the user Frappe hands it,
and the job is otherwise signed in as Administrator, who may read everything. Frappe Assistant
Core from 3.4.0 returns only the fields the asker may read (``readable_doc_dict``), so each person must
read every level the asker reads; with an older FAC, which returns every field, each person must read
every level the doctype (and its child tables) uses. For a whole doctype: read through a role that is not
limited to the owner, no User Permissions on the person at all, and no list condition for them from any
``permission_query_conditions`` hook (the doctype's own or ``"*"``, as ERPNext registers) or Permission
Query server script, each evaluated for that person as Frappe would. A record must also read for the
person as it read for Claude: a fresh copy through its controller's ``apply_fieldlevel_read_permissions``
(field levels, masked fields, and a controller's own rule, such as KPI Snapshot hiding its revenue rows)
has to hold everything the asker's copy held.

**And the space itself:** a space is answered in its thread only when Google says it is PRIVATE
(``accessSettings.accessState``). One that people outside it can find and preview (DISCOVERABLE), or
that says nothing, is answered privately, because the member list may not be everyone who can read the
thread. A group chat has no access settings and only its members read it. Google gives a named space's
``accessSettings`` only to the ``chat.app.spaces`` scope, which a Google Workspace admin must approve,
and never to the ``chat.bot`` the app posts with, so a named space is read a second time with that scope
(:func:`space_access`). When that read fails (the scope not approved, no key stored, any error), the
answer is private and **Why Private** says why (:func:`privacy_read_problem`). The whole check has a time
budget; past it, the answer is private.

What it does not cover, written down in the module README: someone who joins the space later reads the
thread's history, and the rule is checked when the answer is posted, not when it is read.
"""

import json
import time

from erpnext_enhancements.claude_chat import constants as c

#: Tools whose call names one record: (doctype argument, name argument).
_NAMED = {"get_document": ("doctype", "name"), "update_document": ("doctype", "name")}
#: Tools whose result is made of records the rule can list (with the WRITE_TOOLS).
_RECORD_RESULTS = frozenset({"get_document", "fetch", "search", "search_documents", "list_documents"})
#: The read tools whose calls the rule can check: their records are listed, or they read none. Any other
#: read tool makes an answer private. In a space the system prompt names these, so Claude reaches for
#: them first (``agent.room_rule``). The prompt reads this set rather than a copy of it, and the rule
#: below takes its own decisions from the same two sets, so the two cannot drift apart.
CHECKABLE_READ_TOOLS = _RECORD_RESULTS | c.NO_RECORD_TOOLS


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
		for values in _change_values(args):
			_add(records, values.get("reference_doctype"), values.get("reference_name"))
	if result is None:
		return records, f"{name} failed, and its error text may name records the rule cannot check"
	data = _parsed(result)
	if data is None and isinstance(result, str) and result.strip():
		return records, f"{name} returned text the room rule cannot read"
	if isinstance(data, dict) and (data.get("success") is False or data.get("error")):
		return records, f"{name} returned an error, which may name records the rule cannot check"
	if name == "search":
		if not isinstance(data, dict) or not isinstance(data.get("results"), list):
			return records, "a search result the room rule cannot read"
		for hit in data["results"]:
			if not isinstance(hit, dict) or "/" not in _text(hit.get("id")):
				return records, "a search hit the room rule cannot name"
			_add_id(records, hit.get("id"))
	elif name == "search_documents":
		problem = _search_hits(data, args, records)
		if problem:
			return records, problem
	elif name == "list_documents":
		if isinstance(data, dict) and data.get("unresolved_filters"):
			return records, "a list that suggests records of another doctype"
	else:
		_walk(data, records)
	if len(records) > c.MAX_ROOM_RECORDS:
		return records, f"the answer drew on more than {c.MAX_ROOM_RECORDS} records"
	return records, None


def _change_values(args):
	"""The sets of field values a change tool's call carries: the call itself (``create_followup_task``),
	its ``data`` (``create_document``, ``update_document``), and each record of a batch (``records``, or
	each of ``documents``' ``data``). ``data`` sent as a JSON string is read too."""
	found = [args]
	data = _parsed(args.get("data")) if isinstance(args.get("data"), str) else args.get("data")
	if isinstance(data, dict):
		found.append(data)
	for row in args.get("records") if isinstance(args.get("records"), list) else []:
		if isinstance(row, dict):
			found.append(row)
	for row in args.get("documents") if isinstance(args.get("documents"), list) else []:
		if isinstance(row, dict) and isinstance(row.get("data"), dict):
			found.append(row["data"])
	return found


def _search_hits(data, args, records):
	"""Add each ``search_documents`` hit, or say why one cannot be named. Every mode returns ``results``:
	global hits carry their own doctype and name; a doctype search's rows carry the name; a
	``link_value`` search's rows carry the record's name as ``value``, with a description built from its
	search fields."""
	if not isinstance(data, dict) or not isinstance(data.get("results"), list):
		return "a search result the room rule cannot read"
	link_value = data.get("search_mode") == "link_value" or args.get("purpose") == "link_value"
	default = _text(data.get("doctype")) or _text(args.get("doctype"))
	for hit in data["results"]:
		if not isinstance(hit, dict):
			return "a search hit the room rule cannot name"
		doctype = _text(hit.get("doctype")) or default
		name = hit.get("value") if link_value else hit.get("name")
		if isinstance(name, int) and not isinstance(name, bool):
			name = str(name)
		if not doctype or not _text(name):
			return "a search hit the room rule cannot name"
		records.add((doctype, _text(name)))
	return None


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


def decide(records, unknown, members_problem, members, can_read, out_of_time=None):
	"""Where the answer goes: ``(constants.IN_THREAD or constants.PRIVATELY, reason)``. Pure.

	``members`` are the ERPNext accounts of everyone in the space but the asker, ``can_read(user,
	doctype, name)`` says whether one of them may read a record (name None: the whole doctype), and
	``out_of_time()``, when given, ends the check early, privately. Person by person, so a reader that
	signs in as each person (:class:`Reader`) does so once each."""
	if unknown:
		return c.PRIVATELY, unknown[0]
	if members_problem:
		return c.PRIVATELY, members_problem
	if len(records) > c.MAX_ROOM_RECORDS:
		return c.PRIVATELY, f"the answer drew on more than {c.MAX_ROOM_RECORDS} records"
	ordered = sorted(records, key=lambda r: (r[0], r[1] or ""))
	for user in members:
		for doctype, name in ordered:
			if out_of_time is not None and out_of_time():
				return c.PRIVATELY, "checking who may read the answer took too long"
			if not can_read(user, doctype, name):
				what = f"{doctype} {name}" if name else f"every {doctype} the asker can see"
				return c.PRIVATELY, f"someone in the space cannot read {what}"
	return c.IN_THREAD, ""


def check(doc, records, unknown):
	"""Apply the rule to a finished answer in a space. Returns ``(visibility, reason)``; never raises
	(a failure answers privately)."""
	if unknown:
		return c.PRIVATELY, unknown[0]
	reader = None
	try:
		deadline = time.monotonic() + c.ROOM_CHECK_SECONDS
		members, problem = space_members(doc)
		reader = Reader(doc.asker)
		return decide(
			records,
			[],
			problem,
			members,
			reader.can_read,
			out_of_time=lambda: time.monotonic() > deadline,
		)
	except Exception as e:
		return c.PRIVATELY, f"the room rule could not be checked ({type(e).__name__})"
	finally:
		if reader is not None:
			reader.close()


def space_members(doc):
	"""The ERPNext accounts of everyone in the request's space but the asker, and a problem or None."""
	import frappe

	from erpnext_enhancements.claude_chat import chat_api

	space, problem = space_access(doc.space)
	if problem is None:
		problem = space_problem(space)
	if problem:
		return [], problem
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


def space_access(space_name):
	"""The space as the rule judges it, and why it cannot be judged: ``(space, problem)``.

	``spaces.get`` with ``chat.bot`` first, which says what kind of space it is. A group chat or a direct
	message needs nothing more. Anything else, a space whose kind Google does not say included, is read
	again with ``chat.app.spaces`` (:func:`chat_api.get_space_access`), the only read Google fills
	``accessSettings`` in for, and that read decides. It is never mixed with the first: a failure gives
	the problem from :func:`privacy_read_problem`, and the answer goes privately."""
	from erpnext_enhancements.claude_chat import chat_api

	space = chat_api.get_space(space_name)
	if not needs_access_read(space):
		return space, None
	try:
		return chat_api.get_space_access(space_name), None
	except Exception as e:
		return None, privacy_read_problem(e)


def needs_access_read(space):
	"""Whether a space read with ``chat.bot`` must be read again with ``chat.app.spaces`` to learn whether
	it is private: anything but a group chat or a direct message. A read that failed outright needs no
	second read; :func:`space_problem` refuses it. Pure."""
	if not isinstance(space, dict) or not space.get("name"):
		return False
	return space.get("spaceType") not in ("GROUP_CHAT", "DIRECT_MESSAGE")


def privacy_read_problem(error):
	"""Why the ``chat.app.spaces`` read of a named space failed, as the request's **Why Private** says it.
	Pure. The reason is stored on the request, never posted in the thread."""
	status = getattr(error, "status", None)
	detail = str(getattr(error, "detail", "") or "")
	unsaid = "so Google did not say whether the space is private"
	if status == c.NO_SERVICE_KEY:
		return (
			"no service account key is stored in Claude Chat Settings, and only the admin-approved "
			f"chat.app.spaces scope, read with one, tells whether a space is private; {unsaid}"
		)
	if status == c.SPACES_TOKEN_REFUSED:
		return (
			"Google issued no chat.app.spaces token for the stored service account key (has a Google "
			f"Workspace admin approved the scope for this app?), {unsaid}"
		)
	if status == 403 and "administrator must grant" in detail.lower():
		return f"a Google Workspace admin has not approved the chat.app.spaces scope for this app, {unsaid}"
	if status == 403:
		return (
			"Google refused the chat.app.spaces read (403; has a Google Workspace admin approved the scope "
			f"for this app?), {unsaid}"
		)
	if status == "settings":
		return f"the service account key in Claude Chat Settings could not be used, {unsaid}"
	what = status if status is not None else type(error).__name__
	return f"the chat.app.spaces read of the space failed ({what}), {unsaid}"


def space_problem(space):
	"""Why a space's member list may not be everyone who can read its thread, or None. Pure.

	Google fills in ``accessSettings`` only for a ``spaceType`` of SPACE, and only when the space is read
	with ``chat.app.spaces`` (:func:`space_access`); a group chat (and a direct message) has none, and
	only its members read it. Anything else must say PRIVATE: a space that says nothing is treated like
	one people outside it can find."""
	if not isinstance(space, dict) or not space.get("name"):
		return "the space could not be read"
	if space.get("spaceType") in ("GROUP_CHAT", "DIRECT_MESSAGE"):
		return None
	state = (space.get("accessSettings") or {}).get("accessState") or ""
	if state == "PRIVATE":
		return None
	if state == "DISCOVERABLE":
		return "people outside the space can find it and read it"
	return "Google did not say the space is private"


class Reader:
	"""Whether a person may read a record, as Frappe decides it, with the field levels as the bar (see
	the module docstring). Each answer is cached for the request, and each record is loaded once.

	Each check runs signed in as the person it is about (``frappe.set_user``). Frappe passes that person
	to every permission hook as ``user``, but a hook can still read the session instead: the KPI
	Snapshot hook read ``frappe.get_roles()`` with no user until v1.915.0, and the job is signed in as
	Administrator here, so a Finance snapshot would have passed for anyone. :meth:`close` signs back in
	as whoever was signed in before the first check; :func:`check` always calls it.

	A record also has to read the same for the person as it read for Claude (:meth:`_view`,
	:func:`covers`). Permission to open a record is not the whole of what a reader sees: Frappe's
	``apply_fieldlevel_read_permissions`` masks fields per person, and a controller can override it to
	hide more. KPI Snapshot's drops its revenue and margin rows for anyone without Accounts Manager or
	System Manager, so its has_permission and its field levels pass a Sales member who would never see
	the revenue rows an Accounts Manager's answer quoted."""

	def __init__(self, asker):
		self.asker = asker
		self.cache = {}
		self.docs = {}
		self.shown = {}
		self.fields_filtered = fac_filters_fields()
		self.signed_in_before = None

	def can_read(self, user, doctype, name):
		key = (user, doctype, name)
		if key not in self.cache:
			try:
				self._sign_in_as(user)
				self.cache[key] = self._can_read(user, doctype, name)
			except Exception:
				self.cache[key] = False
		return self.cache[key]

	def _sign_in_as(self, user):
		import frappe

		current = frappe.session.user
		if current == user:
			return
		if self.signed_in_before is None:
			self.signed_in_before = current
		frappe.set_user(user)

	def close(self):
		"""Sign back in as whoever was signed in before the first check. Never raises."""
		if self.signed_in_before is None:
			return
		import frappe

		try:
			frappe.set_user(self.signed_in_before)
		except Exception:
			pass  # the job signs in as Administrator again itself (agent.where_to_answer)
		self.signed_in_before = None

	def _can_read(self, user, doctype, name):
		import frappe
		from frappe.permissions import has_permission

		if frappe.is_table(doctype):
			return False  # a child row is read through its parent, which the rule checks instead
		meta = frappe.get_meta(doctype)
		if self.fields_filtered:
			bar = set(meta.get_permlevel_access("read", user=self.asker))
		else:
			bar = used_permlevels(meta)
		if not bar <= set(meta.get_permlevel_access("read", user=user)):
			return False
		if name:
			key = (doctype, name)
			if key not in self.docs:
				self.docs[key] = frappe.get_lazy_doc(doctype, name)
			# frappe.permissions', not frappe's: only this one takes print_logs (frappe 16.63.2)
			if not has_permission(doctype, "read", doc=self.docs[key], user=user, print_logs=False):
				return False
			seen = self._view(doctype, name)  # signed in as the person, by can_read
			return covers(seen, self._shown(doctype, name))
		return unrestricted_read(meta, user)

	def _view(self, doctype, name):
		"""The record as the signed-in person reads it: a fresh copy through its controller's
		``apply_fieldlevel_read_permissions``, as ``frappe.client.get`` and Frappe Assistant Core's
		``readable_doc_dict`` both pass it. That drops the fields above the person's levels, masks the
		fields masked for them, and runs any rule of the controller's own."""
		import frappe

		doc = frappe.get_doc(doctype, name)
		doc.apply_fieldlevel_read_permissions()
		return readable(doc)

	def _shown(self, doctype, name):
		"""The record as Claude was shown it, once per request: the asker's view with Frappe Assistant
		Core from 3.4.0, which reads it through ``readable_doc_dict``; the whole record before that."""
		key = (doctype, name)
		if key not in self.shown:
			if self.fields_filtered:
				self._sign_in_as(self.asker)
				self.shown[key] = self._view(doctype, name)
			else:
				import frappe

				self.shown[key] = readable(frappe.get_doc(doctype, name))
		return self.shown[key]


#: Stamped by every save, so two reads of one record a moment apart can differ in them alone.
TIMESTAMPS = frozenset({"creation", "modified"})


def readable(doc):
	"""``doc`` as a dict of what its reader can see, after ``apply_fieldlevel_read_permissions``.

	A field that call removed is left out, never filled in: ``as_dict`` reads a removed field as missing
	and casts it, so a number the reader may not see comes back as 0, and a reader who may see it would
	seem to be shown a different value. A masked field is left out as well, since it shows its reader
	nothing. Child rows are read the same way. The two timestamps are left out (:data:`TIMESTAMPS`)."""
	held = vars(doc)
	masked = (getattr(doc, "flags", None) or {}).get("masked_fieldnames") or ()
	view = {}
	for key, value in doc.as_dict(convert_dates_to_str=True).items():
		if key in TIMESTAMPS or key in masked:
			continue
		if key not in held and not _is_virtual(doc, key):
			continue
		if isinstance(value, list) and isinstance(held.get(key), list):
			value = [
				readable(row) if hasattr(row, "as_dict") else item
				for row, item in zip(held[key], value, strict=True)
			]
		view[key] = value
	return view


def _is_virtual(doc, fieldname):
	"""Whether ``fieldname`` is a virtual field of ``doc``, which is computed and never held. ``as_dict``
	already leaves one out for a reader who may not see it."""
	try:
		return bool(getattr(doc.meta.get_field(fieldname), "is_virtual", False))
	except Exception:
		return False


def covers(seen, shown):
	"""Whether ``seen`` (a record as a person reads it) holds everything in ``shown`` (as Claude was
	shown it); both come from :func:`readable`. Pure. A dict holds every key with a covered value; a
	child table holds every row, matched by name; anything else is equal. Not equality: a person may
	read more than the asker, which the field-level bar already allows and which leaks nothing, and
	equality would send an answer private whenever a manager is in the space."""
	if isinstance(shown, dict):
		return isinstance(seen, dict) and all(
			key in seen and covers(seen[key], value) for key, value in shown.items()
		)
	if isinstance(shown, list):
		if not isinstance(seen, list):
			return False
		rows = {row.get("name"): row for row in seen if isinstance(row, dict) and row.get("name")}
		for row in shown:
			if isinstance(row, dict) and row.get("name"):
				if row["name"] not in rows or not covers(rows[row["name"]], row):
					return False
			elif row not in seen:
				return False
		return True
	return seen == shown


def fac_filters_fields():
	"""Whether the installed Frappe Assistant Core returns only the fields the caller may read. From
	3.4.0 its get_document and fetch pass the record through ``readable_doc_dict``; before, they returned
	every field. By dotted path, never an import statement (FAC is optional). Any doubt answers no, which
	makes the bar stricter."""
	import importlib

	try:
		module = importlib.import_module("frappe_assistant_core.utils.permissions")
	except Exception:
		return False
	return callable(getattr(module, "readable_doc_dict", None))


def used_permlevels(meta):
	"""Every field level the doctype and its child tables use: the bar when FAC does not filter fields."""
	import frappe

	levels = {0}
	for df in meta.fields:
		levels.add(int(df.permlevel or 0))
		if df.fieldtype in ("Table", "Table MultiSelect") and df.options:
			levels |= {int(child.permlevel or 0) for child in frappe.get_meta(df.options).fields}
	return levels


def unrestricted_read(meta, user):
	"""Whether ``user`` reads every record of a doctype: what a list the asker saw needs."""
	import frappe
	from frappe.permissions import get_role_permissions, get_user_permissions

	perms = get_role_permissions(meta, user=user)
	if not perms.get("read") or "read" in (perms.get("if_owner") or {}):
		return False
	if get_user_permissions(user):
		return False
	# The list conditions Frappe would add for this person (db_query.get_permission_query_conditions,
	# 16.63.2): each hook for the doctype and for "*", called the same way; any condition narrows the list.
	hooks = frappe.get_hooks("permission_query_conditions") or {}
	for method in [*hooks.get(meta.name, []), *hooks.get("*", [])]:
		if frappe.call(frappe.get_attr(method), user, doctype=meta.name):
			return False
	if permission_query_script(meta.name):
		return False  # a Permission Query server script narrows it; not evaluated, so treated as narrowing
	return True


def permission_query_script(doctype):
	"""The Permission Query server script Frappe applies to the doctype's lists, if there is one."""
	from frappe.core.doctype.server_script.server_script_utils import get_server_script_map

	return (get_server_script_map() or {}).get("permission_query", {}).get(doctype)
