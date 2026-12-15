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
  :func:`on_communication_validate` puts a captured Communication's links back: on insert and
  move to exactly the ones capture chose, and on any later save to the ones it had before Frappe's
  ``validate`` ran (:func:`on_communication_before_validate` notes them), so a link someone added by
  hand stays and only Frappe's own additions go.
* **An outside sender writes the subject, the body and the sender's name**, and the Desk timeline
  prints all three raw. Frappe sanitizes on save, but not a value that parses as JSON. So capture
  sanitizes them itself first (:func:`_safe_html`).
* **An old email is not a first response.** Frappe stamps an empty ``first_response_time`` on the
  referenced record from the first Sent Communication's *insert* time. Capture puts it back
  (:func:`_first_response_snapshot`).
* **No Email Account on a captured Communication.** Frappe makes a Contact for every unknown
  address when the Communication's Email Account has ``create_contact`` ticked, and the site's only
  account has it ticked. With no account, it never can.
* **Keeping a thread logged (v1.928.0) adds no second way in.** A watched thread's new emails go
  through :func:`log_thread`, with its skip rules and its read checks, to where the person's newest
  capture on the thread went (:func:`_watch_destination`). The add-on sends no Account or record
  for it. Anything that would make a re-log wrong ends the watch first: an undo or a deleted email
  (else the email would come straight back), the person's or a System Manager's off switch, their
  User being disabled, a refusal at log time, and an email that fails to land (:func:`log_watched`).
* **An email taken out of ERPNext stays out of every watch.** A colleague may keep the same
  conversation logged from their own mailbox, under another Gmail thread ID, and to their watch the
  removed email is simply new. So every removal (an undo, a deleted Captured Email, a deleted
  Communication) records the Message-ID as a **Withdrawn Email** (:func:`withdraw`), a watched log
  skips it, and only an explicit **Log** brings it back, which clears the record.
* **The hourly check (v1.929.0) is the add-on's, not the server's.** An Apps Script trigger runs as
  the person, reads their kept-logged threads with their own Gmail grant, and calls the same
  endpoint with their own ID token. The server asks Google for nothing and holds no mailbox access.
  It is off until Email Capture Settings' **Check Kept-Logged Threads Every Hour** is ticked:
  :func:`watched_threads` gives the trigger no threads and :func:`log_watched` refuses its logs.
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
from frappe.utils import cint, now_datetime

from erpnext_enhancements.crm_enhancements import email_capture_rules as rules

SETTINGS = "Email Capture Settings"
CAPTURED = "Captured Email"
CAPTURE_USER = "Email Capture User"
WATCHED = "Watched Email Thread"
WITHDRAWN = "Withdrawn Email"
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
#: Most of one Account's records read per DocType for the record picker. The largest Account on prod
#: had 31 Opportunities and 20 Projects on 2026-12-15.
ACCOUNT_RECORD_CAP = 500
#: Most records one answer of the record picker lists. Past that the person searches.
PICKER_LIMIT = 25


def log_failure(title):
	"""Log the exception being handled, without its frames' variables. Given no message, frappe's
	``log_error`` logs ``get_traceback(with_context=True)`` (16.63.2), which in developer mode adds every
	frame's variables; on the capture path those are the emails themselves (``m``, ``messages``,
	``payload``: subjects, addresses, bodies). Every Error Log written by email capture goes through
	here; a test fails the build on a ``log_error`` call that does not."""
	frappe.log_error(title=title, message=frappe.get_traceback(with_context=False) or title)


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
		# v1.929.0. A Check added to a Single reads 0 on a site where it was never saved, which is
		# the default wanted here, so it needs no backfill.
		watch_hourly=bool(cint(s.get("watch_hourly"))),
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


def can_turn_on(user):
	"""Whether ``user`` may turn capture on for themself from the add-on.

	Only when they have no Email Capture User row yet, or their row is on, or they turned it off
	themself. When anyone else turned it off (a System Manager unticking the row, which records them
	as ``turned_off_by``), or nobody knows who did, it stays off until a System Manager ticks it."""
	row = frappe.db.get_value(CAPTURE_USER, user, ["enabled", "turned_off_by"], as_dict=True)
	if not row or cint(row.get("enabled")):
		return True
	return row.get("turned_off_by") == user


def set_opt_in(user, enabled):
	"""Turn capture on or off for ``user``, who may only change their own switch, and may not turn
	back on what a System Manager turned off (:func:`can_turn_on`). The row is saved as a document,
	so its controller records who turned it off."""
	enabled = 1 if cint(enabled) else 0
	if enabled and not can_turn_on(user):
		raise CaptureRefused(
			"turned_off",
			_("A System Manager turned email capture off for you. Ask them to turn it back on."),
		)
	if frappe.db.exists(CAPTURE_USER, user):
		row = frappe.get_doc(CAPTURE_USER, user)
		if cint(row.get("enabled")) != enabled:
			row.enabled = enabled
			row.save(ignore_permissions=True)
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


def account_projects(account):
	"""``{Project: Opportunity or None}``: every Project that is the Account's.

	A Project is the Account's when its ``customer`` is the Account, or when it was made from one of
	the Account's Opportunities. The value names that Opportunity when the Project was reached only
	through it, so the panel can say so. On 2026-12-15, 22 Projects on prod were reached that way
	only: 21 named another Account as their customer (2 of them Active) and one named none.

	The two links (the Opportunity's ``custom_created_project``, the Project's
	``custom_opportunity``) are plain editable Link fields, so one alone proves little: anyone who can
	write one of this Account's Opportunities could point it at another Account's Project. So a
	Project with a ``customer`` of its own counts through an Opportunity only when **both** links
	agree; a Project with no customer counts through either. On 2026-12-15, 20 of the 21 with
	another customer had both links agreeing; the one dropped was an Active Service job named only by
	its own ``custom_opportunity``.

	An ownership answer, not a listing: it reads without the person's permissions, and every caller
	shows or writes only what :func:`can_read` or ``frappe.get_list`` then allows."""
	out = {}
	if not account:
		return out
	for name in frappe.get_all(
		"Project", filters={"customer": account}, pluck="name", limit=ACCOUNT_RECORD_CAP
	):
		out[name] = None
	created = frappe.db.has_column("Opportunity", "custom_created_project")
	linked = frappe.db.has_column("Project", "custom_opportunity")
	opportunities = frappe.get_all(
		"Opportunity",
		filters={"opportunity_from": "Customer", "party_name": account},
		fields=["name", "custom_created_project"] if created else ["name"],
		limit=ACCOUNT_RECORD_CAP,
	)
	if not opportunities:
		return out
	# Project -> the Opportunity of this Account that names it.
	forward = {}
	for row in opportunities:
		if created and row.get("custom_created_project"):
			forward.setdefault(row.get("custom_created_project"), row.get("name"))
	fields = ["name", "customer"] + (["custom_opportunity"] if linked else [])
	rows = []
	if forward:
		rows += frappe.get_all(
			"Project", filters={"name": ["in", list(forward)]}, fields=fields, limit=ACCOUNT_RECORD_CAP
		)
	if linked:
		rows += frappe.get_all(
			"Project",
			filters={"custom_opportunity": ["in", [row.get("name") for row in opportunities]]},
			fields=fields,
			limit=ACCOUNT_RECORD_CAP,
		)
	for row in rows:
		name, back = row.get("name"), row.get("custom_opportunity") if linked else None
		if not name or name in out:
			continue
		if not row.get("customer"):
			out[name] = forward.get(name) or back
		elif forward.get(name) and forward.get(name) == back:
			out[name] = back
	return out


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
	projects = account_projects(account)
	if not projects:
		return out
	for row in frappe.get_all(
		"Project",
		filters={"name": ["in", list(projects)], "status": ["in", list(rules.OPEN_PROJECT_STATUSES)]},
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
				"via": projects.get(row.name),
			}
		)
	return out


def _readable_via(records, user):
	"""Blank each record's ``via`` (the Opportunity a Project was reached through) that ``user``
	cannot read, so the panel never shows an Opportunity's name to someone who may not open it."""
	allowed = {}
	for record in records:
		via = record.get("via")
		if via:
			if via not in allowed:
				allowed[via] = can_read("Opportunity", via, user)
			if not allowed[via]:
				record["via"] = None
	return records


def target_belongs(doctype, name, account):
	"""Whether the Opportunity or Project is the Account's (:func:`account_projects` for a Project)."""
	if not name or not account:
		return False
	if doctype == "Opportunity":
		row = frappe.db.get_value("Opportunity", name, ["opportunity_from", "party_name"], as_dict=True)
		return bool(row) and row.opportunity_from == "Customer" and row.party_name == account
	if doctype == "Project":
		if frappe.db.get_value("Project", name, "customer") == account:
			return True
		return name in account_projects(account)
	return False


def _picker_opportunities(account):
	"""The Account's Opportunities the person may read, for the record picker. ``frappe.get_list``
	applies their permissions (it runs as the add-on's person)."""
	return [
		{
			"doctype": "Opportunity",
			"name": row.get("name"),
			"status": row.get("status"),
			"title": row.get("title") or row.get("name"),
			"modified": str(row.get("modified") or ""),
		}
		for row in frappe.get_list(
			"Opportunity",
			filters={"opportunity_from": "Customer", "party_name": account},
			fields=["name", "status", "title", "modified"],
			order_by="modified desc",
			limit_page_length=ACCOUNT_RECORD_CAP,
		)
	]


def _picker_projects(account):
	"""The Account's Projects (:func:`account_projects`) the person may read, for the record picker.
	The former number (``custom_former_name``, kept by the SRV-/EVT- rename) is searchable too, so
	a PRJ- number someone remembers still finds the job."""
	projects = account_projects(account)
	if not projects:
		return []
	fields = ["name", "status", "project_name", "project_type", "modified"]
	former = frappe.db.has_column("Project", "custom_former_name")
	if former:
		fields.append("custom_former_name")
	return [
		{
			"doctype": "Project",
			"name": row.get("name"),
			"status": row.get("status"),
			"title": row.get("project_name") or row.get("name"),
			"project_type": row.get("project_type"),
			"former_name": row.get("custom_former_name") if former else None,
			"via": projects.get(row.get("name")),
			"modified": str(row.get("modified") or ""),
		}
		for row in frappe.get_list(
			"Project",
			filters={"name": ["in", list(projects)]},
			fields=fields,
			order_by="modified desc",
			limit_page_length=ACCOUNT_RECORD_CAP,
		)
	]


def list_records(user, account, kind, query=None, include_closed=False):
	"""The add-on's ``records``: one Account's Opportunities, Projects, Service jobs or Events for the
	record picker, open ones first, closed ones only when asked, at most :data:`PICKER_LIMIT`.

	Read-only, like ``lookup``. The Account must be one the person can read. The records are read
	with ``frappe.get_list`` as the person, so one they cannot read is never listed or counted, and
	each record on the page is checked once more with :func:`can_read`, which also runs the
	DocTypes' ``has_permission`` hooks. A DocType the person cannot read at all is left out rather
	than refused, so "Any type" still lists the other."""
	if not is_opted_in(user):
		raise CaptureRefused("opt_in", _("Turn on email capture for yourself first."))
	if not account or not isinstance(account, str):
		raise CaptureRefused("bad_request", _("Pick an Account first."))
	if not isinstance(kind, str) or kind not in rules.RECORD_KINDS:
		raise CaptureRefused("bad_request", _("Pick a type of record."))
	if not can_read("Customer", account, user):
		raise CaptureRefused("permission", _("You cannot open that Account."))
	query = rules.clean_search(query)
	include_closed = bool(cint(include_closed))
	records = []
	if kind in ("all", "opportunity") and frappe.has_permission("Opportunity", "read", user=user):
		records += _picker_opportunities(account)
	if kind != "opportunity" and frappe.has_permission("Project", "read", user=user):
		records += _picker_projects(account)
	listing = rules.picker_listing(records, kind, query, include_closed, PICKER_LIMIT)
	return {
		"ok": True,
		"kind": kind,
		"query": query,
		"include_closed": include_closed,
		"items": _readable_via(
			[
				{
					"doctype": r["doctype"],
					"name": r["name"],
					"status": r.get("status"),
					"title": r.get("title"),
					"via": r.get("via"),
					"open": rules.is_open(r),
				}
				for r in listing["items"]
				if can_read(r["doctype"], r["name"], user)
			],
			user,
		),
		"more": listing["more"],
		"open_count": listing["open_count"],
		"closed_count": listing["closed_count"],
	}


def record_summary(doctype, name):
	"""``{"title", "status"}`` of one Opportunity or Project, for a proposal that is not open (a
	subject tag or an earlier capture can name a closed record). Read only after :func:`can_read`."""
	field = {"Opportunity": "title", "Project": "project_name"}.get(doctype)
	if not field:
		return {}
	row = frappe.db.get_value(doctype, name, ["status", field], as_dict=True) or {}
	return {"title": row.get(field) or name, "status": row.get("status")}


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


def _json_arg(value, kind, message):
	"""``value`` parsed from JSON when it is a string, refused as ``bad_request`` unless it is a
	``kind`` (list or dict). The add-on always sends JSON; anything else is a malformed request,
	and must not reach the code below as an ``AttributeError`` and a 500."""
	if isinstance(value, str):
		try:
			value = frappe.parse_json(value) if value.strip() else None
		except (TypeError, ValueError):
			value = None
	if not isinstance(value, kind):
		raise CaptureRefused("bad_request", message)
	return value


def _message_ids(value):
	ids = _json_arg(value, list, _("The list of messages was not readable."))
	if len(ids) > MAX_MESSAGES or not all(isinstance(m, str) for m in ids):
		raise CaptureRefused("bad_request", _("The list of messages was not readable."))
	return ids


def _thread_id(value):
	return value[:140] if isinstance(value, str) else ""


def _clean_messages(messages):
	messages = _json_arg(messages, list, _("No messages were sent."))
	if not messages:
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
	withdrawn = withdrawn_ids([s["message_id"] for s in states if s["state"] == "new"])
	for state in states:
		if state["state"] == "new" and state["message_id"] in withdrawn:
			state["withdrawn"] = True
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
	thread_id = _thread_id(thread_id)
	opted_in = is_opted_in(user)
	if not opted_in:
		return {"ok": True, "opted_in": False, "status": "opt_in", "can_opt_in": can_turn_on(user)}
	if account is not None and not isinstance(account, str):
		raise CaptureRefused("bad_request", _("The Account was not readable."))
	watch = watch_state(user, thread_id)
	if not account and watch and watch["account"]:
		# A kept-logged thread shows where its new emails go, not what its addresses match today.
		account = watch["account"]["name"]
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
		# Taken out of ERPNext earlier: Log brings them back; keeping the thread logged does not.
		"withdrawn_count": sum(1 for s in states if s.get("withdrawn")),
		"logged_count": sum(1 for s in states if s["state"] == "logged"),
		"mine_count": sum(1 for s in states if s.get("mine")),
		"caps": {"max_file_bytes": cfg.max_file_bytes, "max_message_bytes": cfg.max_message_bytes},
		"watch": watch,
		"hourly": bool(cfg.get("watch_hourly")),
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
		targets=_readable_via(
			[
				{
					"doctype": c["doctype"],
					"name": c["name"],
					"status": c["status"],
					"title": c["title"],
					"via": c.get("via"),
				}
				for c in a.candidates
			],
			user,
		),
		proposed=_proposed(a),
	)
	return out


def _proposed(a):
	"""The proposal for the panel, with its title and status. A subject tag or an earlier capture can
	name a closed record, which is not among the open candidates, so the panel would otherwise have
	nothing to show for it (before v1.927.0 it fell back to "The Account only" without a word)."""
	if not a.proposal["target"]:
		return None
	doctype, name = a.proposal["target"]
	known = next((c for c in a.candidates if c["doctype"] == doctype and c["name"] == name), None)
	if known is None:
		known = record_summary(doctype, name)
	return {
		"doctype": doctype,
		"name": name,
		"how": a.proposal["how"],
		"title": known.get("title") or name,
		"status": known.get("status"),
	}


# --- landing ---------------------------------------------------------------------------------


def _resolve_target(user, account, target):
	"""``(doctype, name)`` or None, after checking the person may read it and it is the Account's."""
	if not target:
		return None
	target = _json_arg(target, dict, _("Email can only be logged to an Opportunity or a Project."))
	doctype = target.get("doctype")
	name = target.get("name")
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


def log_thread(user, cfg, thread_id, messages, account, target=None, watched=False):
	"""The add-on's ``log``: land every new message of the thread on the Account (and target).

	Returns per message what happened, and the attachments the add-on may now upload. A person's
	**Log** brings back an email taken out of ERPNext earlier (a Withdrawn Email) and clears that
	record; a ``watched`` log (:func:`log_watched`) leaves it out."""
	if not is_opted_in(user):
		raise CaptureRefused("opt_in", _("Turn on email capture for yourself first."))
	if not account or not isinstance(account, str):
		raise CaptureRefused("bad_request", _("Pick an Account first."))
	messages = _clean_messages(messages)
	thread_id = _thread_id(thread_id)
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
		if watched and state.get("withdrawn"):
			results.append(dict(state, state="skip", reason="withdrawn"))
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
			log_failure("Email capture: a message could not be logged")
			results.append({"message_id": m["message_id"], "state": "error", "reason": "failed"})
			continue
		results.append(landed)
	if not watched:
		_unwithdraw([r["message_id"] for r in results if r.get("state") == "landed"])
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
	content = _safe_html(content)
	subject = _plain(m["subject"], 500)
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
			"subject": subject or _("(no subject)"),
			"content": content,
			"sender": sender,
			"sender_full_name": _plain(rules.display_name(m["from"]), 140) or sender,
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
	before = _first_response_snapshot(reference) if sent_or_received == "Sent" else None
	comm.insert(ignore_permissions=True)
	_restore_first_response(before)
	captured = frappe.get_doc(
		{
			"doctype": CAPTURED,
			"communication": comm.name,
			"message_id": m["message_id"],
			"gmail_thread_id": str(thread_id or "")[:140],
			"gmail_message_id": m["gmail_message_id"][:140],
			"captured_by": user,
			"source": SOURCE_ADDON,
			"subject": _plain(m["subject"], 140),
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


def _safe_html(value):
	"""``value`` with every tag and attribute ``sanitize_html`` does not allow removed, whenever it
	holds markup at all.

	Frappe sanitizes a field when a document is saved, but ``sanitize_html`` returns any value that
	parses as JSON unchanged unless ``always_sanitize`` is passed (frappe v16.63.2,
	``utils/html_utils.py``). The Desk timeline prints ``subject``, ``content`` and
	``sender_full_name`` raw (``timeline_message_box.html``, ``form_timeline.js``), and a sender
	outside the company writes all three. So a subject sent as the JSON string
	``"<img src=x onerror=...>"``, or a body that is a JSON array, would be stored as it came and run
	for every Desk user who opened the Account, Opportunity or Project."""
	value = str(value or "")
	if "<" not in value and ">" not in value:
		return value
	from frappe.utils.html_utils import sanitize_html

	return sanitize_html(value, always_sanitize=True)


def _plain(value, limit):
	"""A subject or a sender's name as plain text: sanitized, then its tags removed."""
	return rules.plain_text(_safe_html(value), limit)


#: What Frappe stamps on a referenced record from its first Sent Communication
#: (``communication.update_first_response_time``, frappe v16.63.2).
FIRST_RESPONSE_FIELDS = ("first_response_time", "first_responded_on")


def _first_response_snapshot(reference):
	"""The referenced record's first-response fields, when they are still empty, so they can be put
	back after a captured email is saved.

	Frappe's ``Communication.on_update`` fills an empty ``first_response_time`` (an Opportunity has
	one) from the first Sent Communication, measured to that Communication's ``creation``. For a
	captured email that is the moment it was logged, not when it was sent, so an old thread logged
	today would record a first response of weeks. Capture leaves the field as it found it."""
	doctype, name = reference
	meta = frappe.get_meta(doctype)
	fields = [f for f in FIRST_RESPONSE_FIELDS if meta.has_field(f)]
	if "first_response_time" not in fields:
		return None
	row = frappe.db.get_value(doctype, name, [*fields, "modified", "modified_by"], as_dict=True)
	if not row or row.get("first_response_time"):
		return None
	return (doctype, name, fields, row)


def _restore_first_response(snapshot):
	if not snapshot:
		return
	doctype, name, fields, before = snapshot
	if not frappe.db.get_value(doctype, name, "first_response_time"):
		return
	values = {f: before.get(f) for f in fields}
	values.update(modified=before.get("modified"), modified_by=before.get("modified_by"))
	frappe.db.set_value(doctype, name, values, update_modified=False)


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
	"""The Captured Email rows of ``message_ids`` that ``user`` logged, whatever their roles.

	The add-on sends every Message-ID of the open thread, and a colleague may have logged some of
	them. So this filter is the whole permission check for the add-on's undo and move, and a System
	Manager's "Undo mine" must not delete what someone else logged. (A System Manager can still
	delete or move one Captured Email on purpose from its Desk form.)"""
	ids = [rules.clean_message_id(m) for m in message_ids if m]
	ids = [m for m in ids if m]
	if not ids:
		return []
	return frappe.get_all(
		CAPTURED,
		filters={"message_id": ["in", ids], "captured_by": user},
		fields=["name", "account", "communication", "gmail_thread_id"],
	)


def undo(user, message_ids):
	"""Delete what this person logged, by Message-ID, for good: the Captured Email, its Communication
	and the Communication's files, with no copy left in Deleted Document. Only rows this person logged
	are found (:func:`_owned_rows`), which is the permission check, so the delete itself skips it."""
	message_ids = _message_ids(message_ids)
	rows = _owned_rows(user, message_ids)
	# An undone email is new again to the thread, so a watch on it would log it straight back.
	# Captured Email.after_delete stops it too; doing it here first lets the panel say so.
	threads = sorted({r.gmail_thread_id for r in rows if r.get("gmail_thread_id")})
	stopped = stop_watching({"user": user, "gmail_thread_id": ["in", threads]}) if threads else 0
	removed = 0
	for row in rows:
		frappe.delete_doc(
			CAPTURED,
			row.name,
			ignore_permissions=True,
			delete_permanently=True,
			flags={"delete_permanently": True},
		)
		removed += 1
	return {
		"ok": True,
		"removed": removed,
		"stopped_watching": stopped,
		"remaining_watches": _watch_count(user) if stopped else None,
	}


def move(user, message_ids, target):
	"""Re-attach what this person logged to another of the Account's Opportunities or Projects, or
	back to the Account alone when ``target`` is empty."""
	message_ids = _message_ids(message_ids)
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
	# Frappe fills reference_owner only when it is empty (validate_reference), so the old record's
	# owner would stay behind; it decides who sees the email through the "owner" permission rule.
	comm.reference_owner = None
	comm.flags.email_capture = True
	comm.flags.email_capture_links = _links(row.account, contacts, chosen)
	before = _first_response_snapshot(reference) if comm.get("sent_or_received") == "Sent" else None
	comm.save(ignore_permissions=True)
	_restore_first_response(before)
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


def mine(user, limit=25, cfg=None):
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
	opted_in = is_opted_in(user)
	watching = frappe.get_all(
		WATCHED,
		filters={"user": user},
		fields=["name", "gmail_thread_id", "subject", "last_logged", "logged_count"],
		order_by="creation desc",
		limit=rules.MAX_WATCHES,
	)
	return {
		"ok": True,
		"opted_in": opted_in,
		"can_opt_in": opted_in or can_turn_on(user),
		"items": [
			dict(r, account_title=names.get(r.account), communication_date=str(r.communication_date or ""))
			for r in rows
		],
		"hourly": bool(cfg and cfg.get("watch_hourly")),
		"watching": [
			{
				"name": w.name,
				# The home card's Stop also takes the thread off the add-on's hourly list (v1.929.0).
				"thread_id": w.gmail_thread_id or "",
				"subject": w.subject or "",
				"last_logged": str(w.last_logged or ""),
				"logged_count": cint(w.logged_count),
			}
			for w in watching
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


# --- keeping a thread logged (v1.928.0) --------------------------------------------------------


def _watch_row(user, thread_id):
	"""This person's watch on ``thread_id``, or None."""
	if not thread_id:
		return None
	return frappe.db.get_value(
		WATCHED,
		{"name": rules.watch_name(user, thread_id), "user": user},
		["name", "logged_count", "last_logged"],
		as_dict=True,
	)


def _watch_destination(user, thread_id):
	"""Where a watched thread's new emails go: where this person's newest capture on it went.

	``{"account": ..., "target": {"doctype", "name"} or None}``, or None when nothing of the thread
	that this person logged is left. Read without a permission check; every caller checks what it
	shows, and :func:`log_thread` checks the Account and the record again before it writes."""
	if not thread_id:
		return None
	rows = frappe.get_all(
		CAPTURED,
		filters={"captured_by": user, "gmail_thread_id": thread_id},
		fields=["account", "target_doctype", "target_name"],
		order_by="creation desc",
		limit=1,
	)
	if not rows or not rows[0].account:
		return None
	row = rows[0]
	target = None
	if row.target_doctype in TARGET_DOCTYPES and row.target_name:
		target = {"doctype": row.target_doctype, "name": row.target_name}
	return {"account": row.account, "target": target}


def watch_state(user, thread_id):
	"""The panel's view of this person's watch on the thread, or None when there is none.

	``account`` and ``target`` are where new emails go, and only when the person can still open
	them; a watch they can no longer follow still shows, so it can still be stopped. ``reachable``
	says whether a new email could be logged there now: the person can open the Account and the
	record, and the record is still the Account's (what :func:`log_thread` checks). While it is not,
	the add-on sends no bodies: :func:`log_thread` would refuse them."""
	row = _watch_row(user, thread_id)
	if not row:
		return None
	out = {
		"name": row.name,
		"logged_count": cint(row.logged_count),
		"last_logged": str(row.last_logged or ""),
		"account": None,
		"target": None,
		"reachable": False,
	}
	where = _watch_destination(user, thread_id)
	if where and can_read("Customer", where["account"], user):
		out["account"] = {
			"name": where["account"],
			"title": titles("Customer", {where["account"]}).get(where["account"]),
		}
		target = where["target"]
		if not target:
			out["reachable"] = True  # kept logged to the Account alone
		elif can_read(target["doctype"], target["name"], user) and target_belongs(
			target["doctype"], target["name"], where["account"]
		):
			# A closed record (Lost, Closed Won, Completed...) still takes new emails on open, as Log
			# would; the card says it is closed, so the person can Stop if the thread should not follow
			# it. The hourly check skips it (:func:`log_watched`).
			status, is_open = _record_state(target)
			out["target"] = dict(target, status=status, open=is_open)
			out["reachable"] = True
	return out


def _record_state(target):
	"""``(status, open)`` of a watch's record, by the test the card's "closed" uses
	(:func:`rules.is_open`). Read only after :func:`can_read`."""
	status = record_summary(target["doctype"], target["name"]).get("status")
	return status, rules.is_open(dict(target, status=status))


def watch(user, thread_id, subject=None):
	"""Keep logging this thread's new emails for this person, to where their newest capture on it went.

	Needs one email of the thread that this person logged, which is also what says where new ones
	go. Asking twice is the same as asking once."""
	if not is_opted_in(user):
		raise CaptureRefused("opt_in", _("Turn on email capture for yourself first."))
	thread_id = _thread_id(thread_id)
	if not thread_id:
		raise CaptureRefused("bad_request", _("The thread was not readable."))
	if _watch_row(user, thread_id):
		return {"ok": True, "watching": True}
	if not _watch_destination(user, thread_id):
		raise CaptureRefused(
			"not_logged",
			_("Log an email of this thread first. New ones then follow it to the same place."),
		)
	if _watch_count(user) >= rules.MAX_WATCHES:
		raise CaptureRefused(
			"too_many",
			_("You are keeping {0} threads logged, the most there can be. Stop one first.").format(
				rules.MAX_WATCHES
			),
		)
	doc = frappe.get_doc(
		{
			"doctype": WATCHED,
			"user": user,
			"gmail_thread_id": thread_id,
			"subject": _plain(subject if isinstance(subject, str) else "", 140),
		}
	)
	try:
		doc.insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		pass  # the same person, the same thread, the same second: one row is the point
	return {"ok": True, "watching": True}


def unwatch(user, thread_id=None, name=None):
	"""Stop keeping a thread logged: by thread from its card, by row from the home card. Only the
	person's own rows are found, which is the permission check."""
	filters = {"user": user}
	if isinstance(name, str) and name:
		filters["name"] = name
	elif _thread_id(thread_id):
		filters["gmail_thread_id"] = _thread_id(thread_id)
	else:
		raise CaptureRefused("bad_request", _("Which thread to stop was not sent."))
	stopped = stop_watching(filters)
	# The add-on deletes its hourly trigger when nothing is left to check (v1.929.0).
	return {"ok": True, "stopped": stopped, "remaining_watches": _watch_count(user)}


def _watch_count(user):
	return frappe.db.count(WATCHED, {"user": user})


def stop_watching(filters):
	"""Delete the Watched Email Thread rows that match ``filters``, and say how many. Hooks call it,
	so it never raises on a site without the table (a fresh install, before the first migrate)."""
	try:
		if not frappe.db.table_exists(WATCHED):
			return 0
	except Exception:
		return 0
	names = frappe.get_all(WATCHED, filters=filters, pluck="name")
	if names:
		frappe.db.delete(WATCHED, {"name": ["in", names]})
	return len(names)


#: Refusals that are about the request, not the thread: they leave a watch alone.
_KEEP_WATCH_REASONS = ("bad_request", "opt_in")


def log_watched(user, cfg, thread_id, messages, hourly=False):
	"""The add-on's log of a kept-logged thread: its new emails, to where this person's newest capture
	on it went (:func:`_watch_destination`). The add-on sends no Account or record for it.

	Everything goes through :func:`log_thread`: the same skip rules, the same read checks, the same
	"already in ERPNext" test. When it refuses for a reason about the thread or the record (the
	thread now touches a blocked domain, the person can no longer open the Account or the record, the
	record moved to another Account), the watch ends and the answer says why. That answer is an
	``ok``: a refusal would roll the request back, and the watch with it.

	``hourly`` marks a log from the add-on's hourly trigger (v1.929.0), refused while Email Capture
	Settings' **Check Kept-Logged Threads Every Hour** is off. The watch stays: the switch decides.
	An hourly log to a closed record lands nothing either, and is no failure: see below."""
	if hourly and not cfg.get("watch_hourly"):
		raise CaptureRefused("hourly_off", _("The hourly check is turned off in ERPNext."))
	thread_id = _thread_id(thread_id)
	if not _watch_row(user, thread_id):
		raise CaptureRefused("not_watching", _("This thread is not being kept logged."))
	where = _watch_destination(user, thread_id)
	if not where:
		return _watch_ended(
			user,
			thread_id,
			"not_logged",
			_("Nothing you logged from this thread is in ERPNext any more."),
		)
	target = where["target"]
	if (
		hourly
		and target
		and can_read(target["doctype"], target["name"], user)
		and target_belongs(target["doctype"], target["name"], where["account"])
		and not _record_state(target)[1]
	):
		# The hourly run never logs to a closed record (the operations manager's pick, 2026-12-15): no
		# one is looking. The add-on sends it no bodies; this holds for one that does. Nothing lands and
		# the watch stays, so opening the thread still catches up, where the card says the record is
		# closed and the person decides, and a record that reopens is checked hourly again. An ``ok``,
		# not a refusal: the add-on counts a refusal as a failed thread. (A record the person can no
		# longer open, or one now another Account's, falls through to log_thread, which refuses it and
		# ends the watch, as on open.)
		return {"ok": True, "skipped": "closed", "results": [], "logged": 0, "landed_on": None}
	try:
		out = log_thread(user, cfg, thread_id, messages, where["account"], target, watched=True)
	except CaptureRefused as e:
		if e.reason in _KEEP_WATCH_REASONS:
			raise
		return _watch_ended(user, thread_id, e.reason, e.message)
	if any(r.get("state") == "error" for r in out["results"]):
		# An email that raises while landing would raise again on every open (and, with the hourly
		# check, every hour), each time with an Error Log. End the watch; Log by hand shows why.
		stop_watching({"user": user, "gmail_thread_id": thread_id})
		return dict(
			out,
			stopped="failed",
			message=_(
				"Stopped keeping this thread logged. An email of it could not be logged; "
				"press Log to try it yourself."
			),
		)
	now = now_datetime()
	row = _watch_row(user, thread_id)
	values = {"last_checked": now}
	if out.get("logged"):
		values.update(last_logged=now, logged_count=cint(row.logged_count) + cint(out["logged"]))
	frappe.db.set_value(WATCHED, row.name, values, update_modified=False)
	return out


def watched_threads(user, cfg, thread_ids=None):
	"""The add-on's hourly trigger asks which threads to check (v1.929.0).

	``thread_ids`` is the add-on's own list of the threads its person allowed the hourly check to
	read: only their own **Keep logging** click puts a thread on it, and Stop or Undo takes it off.
	ERPNext can only narrow that list, never add to it, so a compromised ERPNext cannot point a
	person's trigger at any other thread of their mailbox. The add-on checks every ID it is handed
	against its list again before it reads anything.

	Nothing while the hourly check is off, or while the person has capture off; the trigger deletes
	itself on either. Otherwise the person's own watches among ``thread_ids``, at most
	``WATCH_RUN_CAP``, the least recently checked first; ``total`` counts them all, and ``unknown``
	names the IDs on the list that are not watched any more, which the add-on drops from it. Nothing
	is stamped here: the trigger's lookup of each thread stamps it (:func:`mark_hourly_check`), so a
	run that stops at its time budget does not cost the threads it never reached their turn."""
	nothing = {"ok": True, "hourly": True, "opted_in": True, "threads": [], "total": 0, "unknown": []}
	if not cfg.get("watch_hourly"):
		return dict(nothing, hourly=False, opted_in=None)
	if not is_opted_in(user):
		return dict(nothing, opted_in=False)
	allowed = rules.hourly_thread_ids(thread_ids)
	if not allowed:
		return nothing
	rows = frappe.get_all(
		WATCHED,
		filters={"user": user, "gmail_thread_id": ["in", allowed]},
		fields=["name", "gmail_thread_id"],
		order_by="last_hourly_check asc",
		limit=rules.MAX_WATCHES,
	)
	known = {r.gmail_thread_id for r in rows}
	return dict(
		nothing,
		threads=[{"name": r.name, "thread_id": r.gmail_thread_id} for r in rows[: rules.WATCH_RUN_CAP]],
		total=len(rows),
		unknown=[t for t in allowed if t not in known],
	)


def mark_hourly_check(user, cfg, thread_id):
	"""Stamp ``last_hourly_check`` on the person's watch of the thread, when the hourly trigger looks
	it up (v1.929.0). It is also the TEST check's proof: only a call carrying a valid ID token gets
	this far, so a stamp means ``ScriptApp.getIdentityToken`` worked inside a time-driven trigger."""
	if not cfg.get("watch_hourly"):
		return
	row = _watch_row(user, _thread_id(thread_id))
	if row:
		frappe.db.set_value(WATCHED, row.name, "last_hourly_check", now_datetime(), update_modified=False)


def _watch_ended(user, thread_id, reason, message):
	stop_watching({"user": user, "gmail_thread_id": thread_id})
	return {
		"ok": True,
		"stopped": reason,
		"message": _("Stopped keeping this thread logged. {0}").format(message),
		"results": [],
		"logged": 0,
		"landed_on": None,
	}


def _withdrawn_table():
	"""Whether the Withdrawn Email table exists. Hooks call the functions below, so they never raise
	on a site without it (a fresh install, before the first migrate)."""
	try:
		return bool(frappe.db.table_exists(WITHDRAWN))
	except Exception:
		return False


def withdraw(message_ids):
	"""Record emails taken out of ERPNext (an undo, a deleted Captured Email or Communication), by
	Message-ID, so that no watch logs them again: a colleague keeping the same conversation logged
	sees them as new. Only the Message-ID is kept, with who removed it and when."""
	ids = sorted({str(m)[:255] for m in message_ids or [] if m})
	if not ids or not _withdrawn_table():
		return 0
	already = set(frappe.get_all(WITHDRAWN, filters={"message_id": ["in", ids]}, pluck="message_id"))
	user = getattr(getattr(frappe, "session", None), "user", None) or "Administrator"
	now = now_datetime()
	added = 0
	for message_id in ids:
		if message_id in already:
			continue
		try:
			frappe.get_doc(
				{
					"doctype": WITHDRAWN,
					"message_id": message_id,
					"withdrawn_by": user,
					"withdrawn_on": now,
				}
			).insert(ignore_permissions=True)
			added += 1
		except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
			pass  # two removals of one email at once: one record is the point
	return added


def withdrawn_ids(message_ids):
	"""The Message-IDs among ``message_ids`` that were taken out of ERPNext and not logged since."""
	ids = [m for m in message_ids or [] if m]
	if not ids or not _withdrawn_table():
		return set()
	return set(frappe.get_all(WITHDRAWN, filters={"message_id": ["in", ids]}, pluck="message_id"))


def _unwithdraw(message_ids):
	"""A person logged these emails again on purpose: they are no longer withdrawn."""
	ids = [m for m in message_ids or [] if m]
	if ids and _withdrawn_table():
		frappe.db.delete(WITHDRAWN, {"message_id": ["in", ids]})


def on_user_update(doc, method=None):
	"""User ``on_update``: a disabled person's kept-logged threads end, as when they turn capture off,
	so re-enabling the account does not quietly start logging them again. Never raises."""
	try:
		if not cint(doc.get("enabled")) and doc.get("name"):
			stop_watching({"user": doc.get("name")})
	except Exception:
		log_failure("Email capture: ending a disabled user's watches failed")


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


def on_communication_before_validate(doc, method=None):
	"""Communication ``before_validate``: note a captured email's links as they stand, before
	Frappe's ``validate`` adds its own.

	That is what was stored plus whatever a person added or removed on the form. On insert and move
	the wanted links travel on ``doc.flags`` instead, so there is nothing to note."""
	if doc.get("communication_medium") != "Email" or doc.flags.get("email_capture_links") is not None:
		return
	if not is_captured(doc):
		return
	doc.flags.email_capture_kept_links = [
		(link.get("link_doctype"), link.get("link_name"), link.get("link_title"))
		for link in (doc.get("timeline_links") or [])
	]


def on_communication_validate(doc, method=None):
	"""Communication ``validate``: put a captured email's links back after Frappe's own.

	Frappe's ``set_timeline_links`` ran just before this (doc_events follow the controller) and
	added every Contact matching an address, staff included, with their Accounts. On insert and move
	the links become exactly the ones capture chose. On any later save they become the ones noted by
	:func:`on_communication_before_validate`, so a link a person added by hand stays and only
	Frappe's additions go. Returns at once for every Communication that is not captured email."""
	if doc.get("communication_medium") != "Email":
		return
	wanted = doc.flags.get("email_capture_links")
	if wanted is None:
		wanted = doc.flags.get("email_capture_kept_links")
	if wanted is None:
		return
	doc.set("timeline_links", [])
	seen = set()
	for link in wanted:
		link_doctype, link_name = link[0], link[1]
		link_title = link[2] if len(link) > 2 else None
		if not link_doctype or not link_name or (link_doctype, link_name) in seen:
			continue
		seen.add((link_doctype, link_name))
		if link_title:
			doc.append(
				"timeline_links",
				{
					"link_doctype": link_doctype,
					"link_name": link_name,
					"link_title": link_title,
					"communication_date": doc.get("communication_date"),
				},
			)
		else:
			# Frappe's own add_link reads the record's title, as every other link on the email has.
			doc.add_link(link_doctype, link_name)


def on_communication_trash(doc, method=None):
	"""Communication ``on_trash``: deleting a captured email deletes its Captured Email row.

	The row only describes that Communication, and a Link to it would otherwise make Frappe refuse the
	delete. Undo deletes in the other direction (``Captured Email.after_delete``), which reaches here
	after its row is already gone. A direct delete, so no hook runs twice. Never raises on a site
	without the Captured Email table."""
	if doc.get("communication_medium") != "Email" or not doc.get("name"):
		return
	try:
		if not frappe.db.table_exists(CAPTURED):
			return
	except Exception:
		return
	# The email is gone, so a watch on its thread would log it again: end that watch first, and
	# record it as withdrawn, which keeps it out of a colleague's watch on the same conversation.
	rows = frappe.get_all(
		CAPTURED,
		filters={"communication": doc.name},
		fields=["captured_by", "gmail_thread_id", "message_id"],
	)
	for row in rows:
		if row.captured_by and row.gmail_thread_id:
			stop_watching({"user": row.captured_by, "gmail_thread_id": row.gmail_thread_id})
	withdraw([row.message_id for row in rows])
	frappe.db.delete(CAPTURED, {"communication": doc.name})
