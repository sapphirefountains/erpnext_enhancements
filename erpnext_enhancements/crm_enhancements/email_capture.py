# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Customer email capture: matching, landing, undo and move (the database half).

The Gmail add-on in ``gmail_addon/`` sends a thread's headers to ``api.email_capture.addon``, which
proves who is clicking and then calls the functions here. The rules that need no database are in
:mod:`email_capture_rules`. ``docs/customer-email-capture.md`` is the design and the setup.

**What lands.** One Communication per message: medium Email, type Communication, Sent when staff
wrote it and Received otherwise. Its reference is the Opportunity or Project when exactly one fits,
else the Account. Its timeline links are the Account, the matched Contacts linked to that Account,
and the target, and nothing else. One **Captured Email** row records who logged it, from which Gmail
thread, and where it went. That row is what "My captured email" lists, and deleting it is the undo.

Things this module is careful about:

* **The person's own permissions decide.** Every Account, Contact, Opportunity and Project the
  person names or is offered is read-checked as that person (:func:`can_read`, in the order that
  does not reveal whether a record exists). A target that is not theirs to read is refused, never
  quietly linked. The Communication and Captured Email rows are inserted with
  ``ignore_permissions`` because most staff hold no Communication role. That is the same reason
  Frappe's own ``add_comment`` inserts a Comment that way after a read check on the record.
* **An email already in ERPNext is never touched.** A Message-ID that any Communication already
  has (logged by a colleague, or sent from ERPNext itself) is reported as already there, and
  nothing is changed or added. So logging again, or by a second person, makes no copy. Undo can
  then only ever delete a Communication that capture created. ``Captured Email.message_id`` is
  unique, which also settles two people logging the same message in the same second.
* **Two existing hooks must not see captured mail.** Every received email used to queue a Vertex AI
  reply draft (``api.communication.after_insert_communication``). Accounting intake would post the
  attachments as bills the day its Email Account setting is filled
  (``accounting_intake.channels.email_from_communication``). Both return early on
  :func:`is_captured`.
* **Frappe re-links on every save.** ``Communication.validate`` runs ``set_timeline_links``, which
  links every Contact whose Contact Email row matches an address, and that Contact's Account or
  Supplier. Staff have Contacts too (36 with company addresses on 2026-12-14). So
  :func:`on_communication_validate` puts a captured Communication's links back to exactly the
  ones capture chose, on insert and on every later save.
* **No Email Account on a captured Communication.** Frappe makes a Contact for every unknown
  address when the Communication's Email Account has ``create_contact`` ticked, and the site's only
  account has it ticked. With no account, it never can.
* **Nothing is queued.** Each log happens inside the click's own request, so the deploy's Redis
  FLUSHDB cannot lose one. Attachments arrive one per request, after the messages, because a request
  body is capped at the site's ``max_file_size`` (25 MB by default) and base64 makes a file a third
  larger.

Indentation is tabs, the ``.editorconfig`` default for a new file.
"""

import base64
import binascii

import frappe
from frappe import _
from frappe.utils import cint

from erpnext_enhancements.crm_enhancements import email_capture_rules as rules

SETTINGS = "Email Capture Settings"
CAPTURED = "Captured Email"
CAPTURE_USER = "Email Capture User"
SOURCE_ADDON = "Gmail add-on"
TARGET_DOCTYPES = ("Opportunity", "Project")
MB = 1024 * 1024
#: Largest message body kept on a Communication, in characters. Beyond it, the plain text is kept.
BODY_LIMIT = 300_000
#: Most messages one call may carry. A Gmail thread caps at 100 messages.
MAX_MESSAGES = 100
#: Longest header value read from the add-on (To and Cc can be long).
HEADER_LIMIT = 4000
#: How many open records of one Account are offered.
MAX_RECORDS = 50


class CaptureRefused(Exception):
	"""A request the add-on made cannot be done. ``reason`` is a stable code for the panel."""

	def __init__(self, reason, message):
		super().__init__(message)
		self.reason = reason
		self.message = message


# --- settings and identity ---------------------------------------------------------------------


def load_config():
	"""Email Capture Settings, read once per request, with the rules' defaults behind blank fields.

	The block list is the exception: a list someone emptied on purpose stays empty."""
	s = frappe.get_cached_doc(SETTINGS)
	max_file_mb = cint(s.get("max_file_mb")) or 10
	max_message_mb = cint(s.get("max_message_mb")) or 25
	return frappe._dict(
		enabled=bool(cint(s.get("enabled"))),
		audiences=rules.parse_lines(s.get("addon_client_ids")),
		workspace_domain=(s.get("google_workspace_domain") or "").strip().lower(),
		internal_domains=rules.parse_domain_list(s.get("internal_domains"))
		or list(rules.DEFAULT_INTERNAL_DOMAINS),
		blocked_domains=rules.parse_domain_list(s.get("blocked_domains")),
		generic_domains=rules.parse_domain_list(s.get("generic_domains"))
		or list(rules.DEFAULT_GENERIC_DOMAINS),
		max_file_bytes=max(1, max_file_mb) * MB,
		max_message_bytes=max(1, max_message_mb) * MB,
	)


def identify(token, cfg):
	"""The ERPNext User behind the add-on's Google ID token, or :class:`rules.IdentityRefused`.

	The token is signed by Google for the person using Gmail. ``claude_chat.google_token`` checks the
	signature against Google's certificates, the expiry and the audience. The audience must be one of
	the add-on client IDs in Email Capture Settings, so a token minted for any other app is refused.
	Then the issuer, a verified address and this Workspace's ``hd`` are checked
	(:func:`rules.identity_email`), and the address must be an enabled staff account. No API key or
	secret exists anywhere in the add-on or this repository."""
	from erpnext_enhancements.claude_chat import constants as chat_constants
	from erpnext_enhancements.claude_chat import google_token

	if not cfg.audiences:
		raise rules.IdentityRefused("not_configured", _("Email capture has no add-on client ID set yet."))
	audience = rules.unverified_audience(token)
	if not audience or audience not in cfg.audiences:
		raise rules.IdentityRefused(
			"unknown_client",
			_("This add-on's client ID ({0}) is not in Email Capture Settings.").format(audience or "-"),
		)
	expect = {
		"audience": audience,
		"certs_url": chat_constants.OAUTH_CERTS_URL,
		"issuers": rules.GOOGLE_ISSUERS,
		"emails": None,
	}
	try:
		claims = google_token.verify(token, expect)
	except google_token.TokenRejected:
		raise rules.IdentityRefused(
			"invalid_token", _("Your Google sign-in could not be checked. Reopen the add-on.")
		) from None
	return resolve_user(rules.identity_email(claims, cfg.workspace_domain))


def resolve_user(email):
	"""The enabled System User whose name or email is ``email``. Administrator and Guest never."""
	fields = ["name", "enabled", "user_type"]
	row = frappe.db.get_value("User", email, fields, as_dict=True) or frappe.db.get_value(
		"User", {"email": email}, fields, as_dict=True
	)
	if (
		not row
		or not cint(row.get("enabled"))
		or row.get("user_type") != "System User"
		or row.get("name") in ("Administrator", "Guest")
	):
		raise rules.IdentityRefused(
			"no_account", _("There is no enabled ERPNext staff account for this Google address.")
		)
	return row.get("name")


def is_opted_in(user):
	return bool(cint(frappe.db.get_value(CAPTURE_USER, user, "enabled")))


def set_opt_in(user, enabled):
	"""Turn capture on or off for ``user``, who may only change their own switch."""
	enabled = 1 if cint(enabled) else 0
	if frappe.db.exists(CAPTURE_USER, user):
		frappe.db.set_value(CAPTURE_USER, user, "enabled", enabled)
	else:
		frappe.get_doc({"doctype": CAPTURE_USER, "user": user, "enabled": enabled}).insert(
			ignore_permissions=True
		)
	return {"ok": True, "opted_in": bool(enabled)}


def internal_users():
	"""Every enabled staff account's address, so a staff member on a personal domain is not a customer."""
	out = set()
	for row in frappe.get_all(
		"User", filters={"enabled": 1, "user_type": "System User"}, fields=["name", "email"]
	):
		for value in (row.get("name"), row.get("email")):
			address = rules.normalize_address(value)
			if address:
				out.add(address)
	return out


def can_read(doctype, name, user):
	"""Whether ``user`` may read ``doctype`` ``name``.

	The order matters. Frappe 16's record-level check on a name that does not exist leaves a
	"not found" message behind, so the DocType is checked first, then existence, then the record.
	Asking any other way turns a refusal into an existence test."""
	if not name or not frappe.has_permission(doctype, "read", user=user):
		return False
	if not frappe.db.exists(doctype, name):
		return False
	return bool(frappe.has_permission(doctype, "read", doc=name, user=user))


# --- matching --------------------------------------------------------------------------------


def find_contacts(addresses):
	"""``{address: [Contact, ...]}`` for each address, from ``custom_email`` and the Contact Email table.

	Most Contacts on prod keep their address in ``custom_email`` (1,814 of 3,150 on 2026-12-14),
	which Frappe's own linking never reads. An exact match wins over a match without the ``+tag``."""
	keys_by_address = {a: rules.lookup_keys(a) for a in addresses}
	keys = sorted({k for ks in keys_by_address.values() for k in ks})
	if not keys:
		return {}
	hits = {}
	rows = []
	if frappe.db.has_column("Contact", "custom_email"):
		rows += frappe.db.sql(
			"""select name as contact, custom_email as email from `tabContact`
			where coalesce(custom_email, '') != '' and lower(trim(custom_email)) in %(keys)s""",
			{"keys": tuple(keys)},
			as_dict=True,
		)
	rows += frappe.db.sql(
		"""select parent as contact, email_id as email from `tabContact Email`
		where parenttype = 'Contact' and lower(trim(email_id)) in %(keys)s""",
		{"keys": tuple(keys)},
		as_dict=True,
	)
	for row in rows:
		key = rules.normalize_address(row.get("email"))
		if key:
			hits.setdefault(key, set()).add(row.get("contact"))
	out = {}
	for address, address_keys in keys_by_address.items():
		for key in address_keys:
			if hits.get(key):
				out[address] = sorted(hits[key])
				break
	return out


def accounts_of_contacts(contacts):
	"""``{Contact: [Account, ...]}`` through the Contacts' Dynamic Links, enabled Accounts only."""
	if not contacts:
		return {}
	rows = frappe.db.sql(
		"""select dl.parent as contact, dl.link_name as account from `tabDynamic Link` dl
		join `tabCustomer` cu on cu.name = dl.link_name and coalesce(cu.disabled, 0) = 0
		where dl.parenttype = 'Contact' and dl.link_doctype = 'Customer' and dl.parent in %(c)s""",
		{"c": tuple(contacts)},
		as_dict=True,
	)
	out = {}
	for row in rows:
		out.setdefault(row.get("contact"), set()).add(row.get("account"))
	return {k: sorted(v) for k, v in out.items()}


def accounts_at_domain(domain):
	"""Accounts that have a Contact at ``domain``, at most five. The domain passed the rules' domain
	pattern, so it holds no LIKE wildcard."""
	pattern = "%@" + domain
	email_clause = (
		"lower(trim(c.custom_email)) like %(p)s or "
		if frappe.db.has_column("Contact", "custom_email")
		else ""
	)
	rows = frappe.db.sql(
		f"""select distinct dl.link_name from `tabContact` c
		join `tabDynamic Link` dl on dl.parent = c.name and dl.parenttype = 'Contact'
			and dl.link_doctype = 'Customer'
		join `tabCustomer` cu on cu.name = dl.link_name and coalesce(cu.disabled, 0) = 0
		where {email_clause}exists (select 1 from `tabContact Email` ce
			where ce.parent = c.name and ce.parenttype = 'Contact' and lower(trim(ce.email_id)) like %(p)s)
		limit 5""",
		{"p": pattern},
	)
	return [r[0] for r in rows]


def account_records(account):
	"""The Account's Opportunities and Projects that count as open, as candidate dicts."""
	out = []
	for row in frappe.get_all(
		"Opportunity",
		filters={
			"opportunity_from": "Customer",
			"party_name": account,
			"status": ["not in", list(rules.CLOSED_OPPORTUNITY_STATUSES)],
		},
		fields=["name", "status", "contact_person", "title"],
		order_by="modified desc",
		limit=MAX_RECORDS,
	):
		out.append(
			{
				"doctype": "Opportunity",
				"name": row.name,
				"status": row.status,
				"contact_person": row.contact_person,
				"title": row.title or row.name,
			}
		)
	for row in frappe.get_all(
		"Project",
		filters={"customer": account, "status": ["in", list(rules.OPEN_PROJECT_STATUSES)]},
		fields=["name", "status", "project_name"],
		order_by="modified desc",
		limit=MAX_RECORDS,
	):
		out.append(
			{
				"doctype": "Project",
				"name": row.name,
				"status": row.status,
				"contact_person": None,
				"title": row.project_name or row.name,
			}
		)
	return out


def target_belongs(doctype, name, account):
	"""Whether the Opportunity or Project is the Account's."""
	if doctype == "Opportunity":
		row = frappe.db.get_value("Opportunity", name, ["opportunity_from", "party_name"], as_dict=True)
		return bool(row) and row.opportunity_from == "Customer" and row.party_name == account
	if doctype == "Project":
		return frappe.db.get_value("Project", name, "customer") == account
	return False


def titles(doctype, names):
	if not names:
		return {}
	field = {"Customer": "customer_name", "Contact": "full_name"}.get(doctype)
	if not field:
		return {n: n for n in names}
	rows = frappe.get_all(doctype, filters={"name": ["in", list(names)]}, fields=["name", field])
	return {r.name: (r.get(field) or r.name) for r in rows}


def existing_by_message_id(message_ids):
	"""``{message_id: {...}}`` for messages already in ERPNext, from Captured Email and Communication."""
	ids = [m for m in message_ids if m]
	if not ids:
		return {}
	out = {}
	for row in frappe.get_all(
		CAPTURED,
		filters={"message_id": ["in", ids]},
		fields=[
			"name",
			"message_id",
			"communication",
			"captured_by",
			"account",
			"target_doctype",
			"target_name",
			"attachment_bytes",
		],
	):
		out[row.message_id] = dict(row, captured=row.name)
	missing = [m for m in ids if m not in out]
	if missing:
		for row in frappe.get_all(
			"Communication",
			filters={"message_id": ["in", missing]},
			fields=["name", "message_id", "reference_doctype", "reference_name"],
		):
			out.setdefault(
				row.message_id,
				{
					"communication": row.name,
					"captured": None,
					"captured_by": None,
					"account": None,
					"target_doctype": row.reference_doctype,
					"target_name": row.reference_name,
				},
			)
	return out


def thread_target(user, thread_id, message_ids, account):
	"""Where this thread already landed, for the same Account, or None. Gmail thread IDs are per
	mailbox, so a colleague's capture is found through the Message-IDs instead."""
	rows = frappe.get_all(
		CAPTURED,
		filters={
			"account": account,
			"target_name": ["is", "set"],
			"message_id": ["in", message_ids or ["-"]],
		},
		fields=["target_doctype", "target_name"],
		order_by="creation desc",
		limit=1,
	)
	if not rows and thread_id:
		rows = frappe.get_all(
			CAPTURED,
			filters={
				"account": account,
				"target_name": ["is", "set"],
				"gmail_thread_id": thread_id,
				"captured_by": user,
			},
			fields=["target_doctype", "target_name"],
			order_by="creation desc",
			limit=1,
		)
	if rows and rows[0].target_doctype in TARGET_DOCTYPES:
		return (rows[0].target_doctype, rows[0].target_name)
	return None


def _clean_messages(messages):
	if isinstance(messages, str):
		messages = frappe.parse_json(messages)
	if not isinstance(messages, list) or not messages:
		raise CaptureRefused("bad_request", _("No messages were sent."))
	if len(messages) > MAX_MESSAGES:
		raise CaptureRefused(
			"bad_request", _("A thread can carry at most {0} messages.").format(MAX_MESSAGES)
		)
	out = []
	for m in messages:
		if not isinstance(m, dict):
			raise CaptureRefused("bad_request", _("A message was not readable."))
		clean = {}
		for key in (
			"from",
			"to",
			"cc",
			"bcc",
			"subject",
			"in_reply_to",
			"references",
			"auto_submitted",
			"precedence",
			"date",
			"gmail_message_id",
		):
			clean[key] = str(m.get(key) or "")[:HEADER_LIMIT]
		clean["message_id"] = rules.clean_message_id(m.get("message_id"))
		clean["body_html"] = m.get("body_html") if isinstance(m.get("body_html"), str) else ""
		clean["body_text"] = m.get("body_text") if isinstance(m.get("body_text"), str) else ""
		clean["body_truncated"] = bool(m.get("body_truncated"))
		clean["attachments"] = [
			{
				"name": str(a.get("name") or "")[:255],
				"size": cint(a.get("size")),
				"index": cint(a.get("index")),
			}
			for a in (m.get("attachments") or [])[:50]
			if isinstance(a, dict)
		]
		out.append(clean)
	return out


def analyse(user, cfg, thread_id, messages, account=None):
	"""Everything the panel shows about a thread, and everything :func:`land` decides, in one place.

	``account`` is the person's pick when they made one, else the match."""
	staff = internal_users()
	reason = rules.thread_skip_reason(messages, cfg.internal_domains, staff, cfg.blocked_domains)
	ids = [m["message_id"] for m in messages]
	existing = existing_by_message_id(ids)
	states = []
	for m in messages:
		state = {"message_id": m["message_id"], "state": "new", "reason": None}
		if not m["message_id"]:
			state.update(state="skip", reason="no_message_id")
		elif m["message_id"] in existing:
			found = existing[m["message_id"]]
			state.update(state="logged", mine=found.get("captured_by") == user)
		else:
			skip = rules.message_skip_reason(m, cfg.internal_domains, staff)
			if skip:
				state.update(state="skip", reason=skip)
		states.append(state)
	result = frappe._dict(skip=reason, states=states, existing=existing, staff=staff)
	if reason:
		return result

	outside = []
	for m in messages:
		for address in rules.external_addresses(rules.message_addresses(m), cfg.internal_domains, staff):
			if address not in outside:
				outside.append(address)
	contacts_by_address = find_contacts(outside)
	all_contacts = sorted({c for cs in contacts_by_address.values() for c in cs})
	accounts_by_contact = accounts_of_contacts(all_contacts)
	readable_accounts = [
		a
		for a in sorted({a for accs in accounts_by_contact.values() for a in accs})
		if can_read("Customer", a, user)
	]
	picked = rules.pick_account(readable_accounts)
	suggestion = None
	if not readable_accounts:
		for address in outside:
			suggested = rules.domain_suggestion(
				rules.domain_of(address), cfg.generic_domains, accounts_at_domain(rules.domain_of(address))
			)
			if suggested and can_read("Customer", suggested, user):
				suggestion = suggested
				break

	chosen = None
	if account:
		if not can_read("Customer", account, user):
			raise CaptureRefused(
				"permission", _("You cannot open that Account, so email cannot be logged to it.")
			)
		chosen = account
	else:
		chosen = picked["account"]

	contacts = []
	if chosen:
		contacts = [c for c in all_contacts if chosen in accounts_by_contact.get(c, [])]
	result.update(
		outside=outside,
		account=chosen,
		account_choices=picked["choices"],
		suggestion=suggestion,
		contacts=[c for c in contacts if can_read("Contact", c, user)],
		candidates=[],
		proposal={"target": None, "how": "none", "choices": []},
	)
	if not chosen:
		return result
	candidates = [c for c in account_records(chosen) if can_read(c["doctype"], c["name"], user)]
	explicit = None
	for m in reversed(messages):
		tag = rules.subject_tag(m.get("subject"))
		if tag and target_belongs(tag[0], tag[1], chosen) and can_read(tag[0], tag[1], user):
			explicit = tag
			break
	previous = thread_target(user, thread_id, ids, chosen)
	if previous and not can_read(previous[0], previous[1], user):
		previous = None
	result.update(
		candidates=candidates,
		proposal=rules.pick_target(candidates, result.contacts, thread_target=previous, explicit=explicit),
	)
	return result


def describe(user, cfg, thread_id, messages, account=None):
	"""The add-on's ``lookup``: where the thread would land, and what is already logged.

	``account`` is the person's pick, after several Accounts matched or none did. Headers only:
	the add-on sends no message body for a lookup, and a lookup stores nothing.

	For each message this person already logged, ``uploads`` lists its attachments that are not on
	ERPNext yet, so an upload cut short (the add-on has about 30 seconds per click) can be finished."""
	messages = _clean_messages(messages)
	opted_in = is_opted_in(user)
	if not opted_in:
		return {"ok": True, "opted_in": False, "status": "opt_in"}
	if account is not None and not isinstance(account, str):
		raise CaptureRefused("bad_request", _("The Account was not readable."))
	a = analyse(user, cfg, thread_id, messages, account=account or None)
	states = a.states
	for m, state in zip(messages, states, strict=True):
		if state.get("mine") and m["attachments"]:
			found = a.existing.get(m["message_id"]) or {}
			state["uploads"] = pending_uploads(
				cfg, found.get("communication"), m["attachments"], found.get("attachment_bytes")
			)
	out = {
		"ok": True,
		"opted_in": True,
		"messages": states,
		"new_count": sum(1 for s in states if s["state"] == "new"),
		"logged_count": sum(1 for s in states if s["state"] == "logged"),
		"mine_count": sum(1 for s in states if s.get("mine")),
		"caps": {"max_file_bytes": cfg.max_file_bytes, "max_message_bytes": cfg.max_message_bytes},
	}
	if a.skip:
		out.update(status="skip", reason=a.skip)
		return out
	account_titles = titles("Customer", set(a.account_choices) | {x for x in (a.account, a.suggestion) if x})
	out.update(
		status="ready" if a.account else ("pick_account" if a.account_choices else "unknown"),
		account={"name": a.account, "title": account_titles.get(a.account)} if a.account else None,
		account_choices=[{"name": n, "title": account_titles.get(n, n)} for n in a.account_choices],
		suggestion={"name": a.suggestion, "title": account_titles.get(a.suggestion)}
		if a.suggestion
		else None,
		contacts=[{"name": n, "title": t} for n, t in titles("Contact", a.contacts).items()],
		targets=[{k: c[k] for k in ("doctype", "name", "status", "title")} for c in a.candidates],
		proposed=(
			{"doctype": a.proposal["target"][0], "name": a.proposal["target"][1], "how": a.proposal["how"]}
			if a.proposal["target"]
			else None
		),
	)
	return out


# --- landing ---------------------------------------------------------------------------------


def _resolve_target(user, account, target):
	"""``(doctype, name)`` or None, after checking the person may read it and it is the Account's."""
	if not target:
		return None
	if isinstance(target, str):
		target = frappe.parse_json(target)
	doctype = (target or {}).get("doctype")
	name = (target or {}).get("name")
	if not doctype and not name:
		return None
	if doctype not in TARGET_DOCTYPES or not isinstance(name, str):
		raise CaptureRefused("bad_request", _("Email can only be logged to an Opportunity or a Project."))
	if not can_read(doctype, name, user):
		raise CaptureRefused(
			"permission",
			_("You cannot open {0} {1}, so email cannot be logged to it.").format(_(doctype), name),
		)
	if not target_belongs(doctype, name, account):
		raise CaptureRefused(
			"wrong_account", _("{0} {1} belongs to another Account.").format(_(doctype), name)
		)
	return (doctype, name)


def _links(account, contacts, target):
	links = [("Customer", account)] + [("Contact", c) for c in contacts]
	if target:
		links.append(tuple(target))
	return links


def log_thread(user, cfg, thread_id, messages, account, target=None):
	"""The add-on's ``log``: land every new message of the thread on the Account (and target).

	Returns per message what happened, and the attachments the add-on may now upload."""
	if not is_opted_in(user):
		raise CaptureRefused("opt_in", _("Turn on email capture for yourself first."))
	if not account or not isinstance(account, str):
		raise CaptureRefused("bad_request", _("Pick an Account first."))
	messages = _clean_messages(messages)
	a = analyse(user, cfg, thread_id, messages, account=account)
	if a.skip:
		raise CaptureRefused(a.skip, _("This thread is not logged: {0}.").format(_skip_sentence(a.skip)))
	chosen = _resolve_target(user, account, target)
	links = _links(account, a.contacts, chosen)
	results = []
	for m, state in zip(messages, a.states, strict=True):
		if state["state"] != "new":
			results.append(dict(state))
			continue
		frappe.db.savepoint("email_capture_message")
		try:
			landed = _land_message(user, cfg, thread_id, m, account, chosen, links, a.staff)
		except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
			frappe.db.rollback(save_point="email_capture_message")
			results.append({"message_id": m["message_id"], "state": "logged", "reason": None})
			continue
		except Exception:
			frappe.db.rollback(save_point="email_capture_message")
			frappe.log_error(title="Email capture: a message could not be logged")
			results.append({"message_id": m["message_id"], "state": "error", "reason": "failed"})
			continue
		results.append(landed)
	return {
		"ok": True,
		"results": results,
		"logged": sum(1 for r in results if r.get("state") == "landed"),
		"landed_on": {"doctype": chosen[0], "name": chosen[1]}
		if chosen
		else {"doctype": "Customer", "name": account},
	}


def _land_message(user, cfg, thread_id, m, account, target, links, staff):
	sender = rules.normalize_address(m["from"])
	sent_or_received = rules.direction(m["from"], cfg.internal_domains, staff)
	content, truncated = rules.choose_body(m["body_html"], m["body_text"], BODY_LIMIT)
	if truncated or m.get("body_truncated"):
		content += "<p><em>" + _("(Shortened when it was logged to ERPNext.)") + "</em></p>"
	reference = target or ("Customer", account)
	parent = None
	for previous in rules.reference_ids(m["in_reply_to"]):
		parent = frappe.db.get_value(CAPTURED, {"message_id": previous}, "communication")
		if parent:
			break
	comm = frappe.get_doc(
		{
			"doctype": "Communication",
			"communication_type": "Communication",
			"communication_medium": "Email",
			"sent_or_received": sent_or_received,
			"subject": (m["subject"] or _("(no subject)"))[:500],
			"content": content,
			"sender": sender,
			"sender_full_name": rules.display_name(m["from"]) or sender,
			"recipients": ", ".join(rules.split_addresses(m["to"])),
			"cc": ", ".join(rules.split_addresses(m["cc"])),
			"bcc": ", ".join(rules.split_addresses(m["bcc"])),
			"communication_date": rules.local_datetime(m["date"], _system_timezone()),
			"message_id": m["message_id"],
			"in_reply_to": parent,
			"reference_doctype": reference[0],
			"reference_name": reference[1],
			"seen": 1,
			"delivery_status": "Sent" if sent_or_received == "Sent" else "",
		}
	)
	comm.flags.email_capture = True
	comm.flags.email_capture_links = links
	comm.insert(ignore_permissions=True)
	captured = frappe.get_doc(
		{
			"doctype": CAPTURED,
			"communication": comm.name,
			"message_id": m["message_id"],
			"gmail_thread_id": str(thread_id or "")[:140],
			"gmail_message_id": m["gmail_message_id"][:140],
			"captured_by": user,
			"source": SOURCE_ADDON,
			"subject": (m["subject"] or "")[:140],
			"sender": sender,
			"sent_or_received": sent_or_received,
			"communication_date": comm.communication_date,
			"account": account,
			"target_doctype": target[0] if target else None,
			"target_name": target[1] if target else None,
		}
	)
	captured.insert(ignore_permissions=True)
	plan = rules.attachment_plan(m["attachments"], cfg.max_file_bytes, cfg.max_message_bytes)
	return {
		"message_id": m["message_id"],
		"state": "landed",
		"communication": comm.name,
		"captured": captured.name,
		"uploads": plan,
	}


def _system_timezone():
	from frappe.utils import get_system_timezone

	return get_system_timezone()


def _skip_sentence(reason):
	return {
		rules.SKIP_BLOCKED: _("it includes an address on the block list (payroll, retirement or insurance)"),
		rules.SKIP_INTERNAL: _("everyone on it works here"),
		rules.SKIP_AUTOMATED: _("it is automated mail"),
	}.get(reason, reason)


# --- attachments, undo, move, mine -----------------------------------------------------------


def add_attachment(user, cfg, message_id, file_name, content_b64):
	"""Upload one attachment to a message this person logged, within the caps.

	The add-on uploads a message's files in parallel, so the Captured Email row is locked while its
	byte count is read, checked and raised: two uploads cannot both fit under one remaining cap."""
	message_id = rules.clean_message_id(message_id)
	row = frappe.db.get_value(
		CAPTURED,
		{"message_id": message_id},
		["name", "communication", "captured_by", "attachment_bytes", "attachments"],
		as_dict=True,
		for_update=True,
	)
	if not row or row.captured_by != user:
		raise CaptureRefused("not_found", _("That message is not one you logged."))
	raw = content_b64 if isinstance(content_b64, str) else ""
	# Refuse an oversized file before decoding it: base64 is four characters for every three bytes.
	if len(raw) > (cfg.max_file_bytes * 4) // 3 + 8:
		raise CaptureRefused("too_large", _("The file is over the per-file limit."))
	try:
		content = base64.b64decode(raw, validate=True)
	except (binascii.Error, ValueError):
		raise CaptureRefused("bad_request", _("The file could not be read.")) from None
	name = rules.safe_file_name(file_name)
	# Already there (a second press of Upload) before the caps, which count the file already stored.
	if not rules.not_yet_stored([{"name": name, "size": len(content)}], _stored_files(row.communication)):
		return {"ok": True, "file": name, "already": True}
	plan = rules.attachment_plan(
		[{"name": name, "size": len(content)}],
		cfg.max_file_bytes,
		cfg.max_message_bytes,
		cint(row.attachment_bytes),
	)[0]
	if not plan["accepted"]:
		raise CaptureRefused(plan["reason"], _("The file is over the size limit."))
	frappe.get_doc(
		{
			"doctype": "File",
			"file_name": name,
			"attached_to_doctype": "Communication",
			"attached_to_name": row.communication,
			"is_private": 1,
			"content": content,
		}
	).save(ignore_permissions=True)
	frappe.db.set_value("Communication", row.communication, "has_attachment", 1, update_modified=False)
	frappe.db.set_value(
		CAPTURED,
		row.name,
		{
			"attachment_bytes": cint(row.attachment_bytes) + len(content),
			"attachments": cint(row.attachments) + 1,
		},
		update_modified=False,
	)
	return {"ok": True, "file": name}


def pending_uploads(cfg, communication, attachments, already_bytes):
	"""The attachment plan for files of ``attachments`` not yet on ``communication``."""
	if not communication:
		return []
	remaining = rules.not_yet_stored(attachments, _stored_files(communication))
	return rules.attachment_plan(remaining, cfg.max_file_bytes, cfg.max_message_bytes, cint(already_bytes))


def _stored_files(communication):
	return frappe.get_all(
		"File",
		filters={"attached_to_doctype": "Communication", "attached_to_name": communication},
		fields=["file_name", "file_size"],
	)


def _owned_rows(user, message_ids):
	ids = [rules.clean_message_id(m) for m in (message_ids or []) if m]
	ids = [m for m in ids if m]
	if not ids:
		return []
	filters = {"message_id": ["in", ids]}
	if "System Manager" not in frappe.get_roles(user):
		filters["captured_by"] = user
	return frappe.get_all(CAPTURED, filters=filters, fields=["name", "account", "communication"])


def undo(user, message_ids):
	"""Delete what this person logged, by Message-ID, for good: the Captured Email, its Communication
	and the Communication's files, with no copy left in Deleted Document. Only rows this person logged
	are found (:func:`_owned_rows`), which is the permission check, so the delete itself skips it."""
	if isinstance(message_ids, str):
		message_ids = frappe.parse_json(message_ids)
	removed = 0
	for row in _owned_rows(user, message_ids):
		frappe.delete_doc(
			CAPTURED,
			row.name,
			ignore_permissions=True,
			delete_permanently=True,
			flags={"delete_permanently": True},
		)
		removed += 1
	return {"ok": True, "removed": removed}


def move(user, message_ids, target):
	"""Re-attach what this person logged to another of the Account's Opportunities or Projects, or
	back to the Account alone when ``target`` is empty."""
	if isinstance(message_ids, str):
		message_ids = frappe.parse_json(message_ids)
	moved = 0
	for row in _owned_rows(user, message_ids):
		move_one(user, row.name, target)
		moved += 1
	return {"ok": True, "moved": moved}


def move_one(user, captured_name, target):
	row = frappe.get_doc(CAPTURED, captured_name)
	if row.captured_by != user and "System Manager" not in frappe.get_roles(user):
		raise CaptureRefused("permission", _("Only the person who logged an email can move it."))
	if not can_read("Customer", row.account, user):
		raise CaptureRefused("permission", _("You cannot open this email's Account."))
	chosen = _resolve_target(user, row.account, target)
	comm = frappe.get_doc("Communication", row.communication)
	contacts = [
		link.link_name for link in (comm.get("timeline_links") or []) if link.link_doctype == "Contact"
	]
	reference = chosen or ("Customer", row.account)
	comm.reference_doctype, comm.reference_name = reference
	comm.flags.email_capture = True
	comm.flags.email_capture_links = _links(row.account, contacts, chosen)
	comm.save(ignore_permissions=True)
	row.db_set(
		{"target_doctype": chosen[0] if chosen else None, "target_name": chosen[1] if chosen else None}
	)
	return {"ok": True}


def move_choices(user, captured_name):
	"""The open records the Captured Email may move to, for the Desk dialog."""
	row = frappe.get_doc(CAPTURED, captured_name)
	if row.captured_by != user and "System Manager" not in frappe.get_roles(user):
		raise CaptureRefused("permission", _("Only the person who logged an email can move it."))
	if not can_read("Customer", row.account, user):
		return []
	return [
		{k: c[k] for k in ("doctype", "name", "status", "title")}
		for c in account_records(row.account)
		if can_read(c["doctype"], c["name"], user)
	]


def mine(user, limit=25):
	"""This person's most recent captures, for the add-on's home card."""
	rows = frappe.get_all(
		CAPTURED,
		filters={"captured_by": user},
		fields=[
			"name",
			"subject",
			"sender",
			"communication_date",
			"account",
			"target_doctype",
			"target_name",
			"message_id",
		],
		order_by="creation desc",
		limit=max(1, min(cint(limit) or 25, 50)),
	)
	names = titles("Customer", {r.account for r in rows if r.account})
	return {
		"ok": True,
		"opted_in": is_opted_in(user),
		"items": [
			dict(r, account_title=names.get(r.account), communication_date=str(r.communication_date or ""))
			for r in rows
		],
	}


def search_accounts(user, query):
	"""Accounts the person can read whose name contains ``query``: the unknown-sender picker."""
	query = str(query or "").strip()[:60]
	if len(query) < 2:
		return {"ok": True, "items": []}
	rows = frappe.get_list(
		"Customer",
		filters={"disabled": 0},
		or_filters={"customer_name": ["like", f"%{query}%"], "name": ["like", f"%{query}%"]},
		fields=["name", "customer_name"],
		order_by="customer_name asc",
		limit_page_length=10,
	)
	return {"ok": True, "items": [{"name": r.name, "title": r.customer_name or r.name} for r in rows]}


# --- hooks -----------------------------------------------------------------------------------


def is_captured(doc):
	"""Whether a Communication came from email capture. Never raises: it runs inside other hooks,
	including during a fresh install, before the Captured Email table exists."""
	try:
		if doc.flags.get("email_capture"):
			return True
		name = doc.get("name")
		if not name or doc.get("communication_medium") != "Email" or doc.is_new():
			return False
		return bool(frappe.db.exists(CAPTURED, {"communication": name}))
	except Exception:
		return False


def on_communication_validate(doc, method=None):
	"""Communication ``validate``: keep a captured email's links to exactly what capture chose.

	Frappe's own ``set_timeline_links`` ran just before this (doc_events follow the controller). On
	insert and move, the wanted links travel on ``doc.flags``. On any later save, they are the links
	already stored. Returns at once for every Communication that is not captured email."""
	if doc.get("communication_medium") != "Email":
		return
	wanted = doc.flags.get("email_capture_links")
	if wanted is None:
		if not is_captured(doc):
			return
		wanted = frappe.db.sql(
			"""select link_doctype, link_name from `tabCommunication Link`
			where parenttype = 'Communication' and parent = %s order by idx""",
			doc.name,
		)
	doc.set("timeline_links", [])
	seen = set()
	for link_doctype, link_name in wanted:
		if (link_doctype, link_name) in seen:
			continue
		seen.add((link_doctype, link_name))
		doc.append("timeline_links", {"link_doctype": link_doctype, "link_name": link_name})
