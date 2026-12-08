"""The Opportunity's comments and CRM notes, copied to its Project's timeline (v1.887.0).

The operations manager, 2026-12-08: "I need to verify all information from the Opportunity
(including comments) comes over to the newly Created Project." Until v1.887.0 nothing on the
Opportunity's timeline reached the Project, and its CRM notes did not either. The creator wrote
them into ``custom_opportunity_comments`` and ``custom_opportunity_notes``, two Project fields
that exist neither in this app's fixtures nor on production, so every note was set on a field
Frappe does not save and silently dropped (1,108 notes on 247 deals, 2026-12-08).

Now each user Comment (``comment_type`` "Comment", not the Attachment / Assigned / Shared rows
Frappe writes for itself) and each CRM Note becomes a Comment on the Project, **by the same
person, at the same time**, so the Project's timeline reads as the deal's did.

Why the copy is written with ``db_insert`` and not ``insert``, both checked against frappe
16.61.0:

* ``Document.insert`` sets ``owner`` and ``creation`` to the session user and now
  (``set_user_and_timestamp``). The job runs as Administrator, so every comment would read
  "Administrator, just now".
* ``Comment.after_insert`` calls ``notify_mentions``, which would send every person
  @mentioned in an old comment a fresh "Administrator mentioned you" notification and email.

So the copy is named (``set_new_name``), given the original's author and time, written with
``db_insert``, and then counted into the Project's ``_comments`` (``update_comment_in_doc``, the
list view's comment count) the way ``Comment.on_update`` would. The content is copied as stored:
it was sanitized when it was first saved.

**Never twice.** A copy has the original's author, time and words, so a comment already on the
Project with the same author, the same time (to the microsecond) and the same content is that
copy, and is skipped. Running the creation again, linking a back-linked Project, or the Project's
``after_insert`` and the job both asking, copies nothing new. A copy someone has since edited on
the Project no longer matches, and a later run would copy the original again beside it; only the
rare re-run can do that, never the first copy.

**Only for someone who may read the deal.** Projects User, HR User, HR Manager and Website Manager
can make a Project and cannot read an Opportunity, and a Link field checks only that the record
exists. So the Project's ``after_insert`` copies nothing unless the person saving it can read the
Opportunity (:func:`may_read_opportunity`); otherwise naming any deal on a Project would hand them
its whole timeline. The creator's job runs as Administrator, and its endpoint already requires
write on the Opportunity.

**Nor can they plant the link for someone else's save.** ``custom_opportunity`` is an editable
Link, and the copies run as whoever saves: a link typed in by someone who cannot read the deal
would copy its files (private ones too) on the next save by someone who can, and the creator's
job would adopt it as the deal's Project. So :func:`guard_opportunity_link`, a Project
``validate``, refuses a new or changed link to an Opportunity the person saving cannot read. A
link already stored passes untouched on every later save. A save with ``ignore_permissions``
passes too: only server code sets that flag, after its own check (service-call intake makes the
deal and its Project in one go, as whoever takes the call), and a posted document cannot set it,
since frappe 16.61 drops ``flags`` from every ``Document.update``.

Who can read them: everyone who can read the Project, as with the attachments the creator
already copies. That is the point of copying them, and the reason the deal's emails are not
(project_copy.RELATED).
"""

from datetime import datetime

import frappe

#: The comment type a person writes. The rest (Attachment, Assigned, Shared, Info, Like...) are
#: Frappe's record of what happened to the Opportunity, not something said about the job.
USER_COMMENT = "Comment"

#: The savepoint a failed copy rolls back to, so the Project it was copying onto is kept whole.
SAVEPOINT = "opportunity_comment_copy"


def stamp(value):
	"""A creation time as text to the microsecond, so a datetime read back from the database
	and a string written into it compare equal. ``None`` for nothing."""
	if value in (None, ""):
		return None
	if isinstance(value, datetime):
		return value.strftime("%Y-%m-%d %H:%M:%S.%f")
	text = str(value).strip().replace("T", " ")
	if not text:
		return None
	if "." not in text:
		text += ".000000"
	head, _, fraction = text.partition(".")
	return f"{head}.{(fraction + '000000')[:6]}"


def comment_key(owner, creation, content=None):
	"""What makes two comments the same one: author, time to the microsecond, and words."""
	return (str(owner or "").strip().lower(), stamp(creation), str(content or "").strip())


def from_comments(rows):
	"""The Opportunity's own Comment rows as copies to make: user comments with something in
	them, oldest first."""
	out = []
	for row in rows or []:
		if (row.get("comment_type") or USER_COMMENT) != USER_COMMENT:
			continue
		content = str(row.get("content") or "").strip()
		if not content or not row.get("creation"):
			continue
		owner = row.get("owner") or row.get("comment_email")
		out.append(
			{
				"owner": owner,
				"creation": row.get("creation"),
				"content": content,
				"comment_email": row.get("comment_email") or owner,
				"comment_by": row.get("comment_by") or None,
			}
		)
	return out


def from_notes(rows, fullname=None):
	"""The Opportunity's CRM Note rows (``notes``) as copies to make: by ``added_by`` at
	``added_on``, falling back to the row's own owner and creation. ``fullname`` turns a user
	into the name shown beside the comment, when given."""
	out = []
	for row in rows or []:
		content = str(row.get("note") or "").strip()
		owner = row.get("added_by") or row.get("owner")
		creation = row.get("added_on") or row.get("creation")
		if not content or not owner or not creation:
			continue
		out.append(
			{
				"owner": owner,
				"creation": creation,
				"content": content,
				"comment_email": owner,
				"comment_by": (fullname(owner) if fullname else None) or None,
			}
		)
	return out


def to_copy(wanted, held):
	"""``wanted`` minus what the Project already holds (``held``: its Comment rows), and minus
	repeats within ``wanted`` itself, oldest first."""
	seen = {comment_key(row.get("owner"), row.get("creation"), row.get("content")) for row in held or []}
	out = []
	for row in sorted(wanted, key=lambda r: stamp(r["creation"]) or ""):
		key = comment_key(row["owner"], row["creation"], row["content"])
		if key in seen:
			continue
		seen.add(key)
		out.append(row)
	return out


def _fullname(user):
	try:
		return frappe.utils.get_fullname(user)
	except Exception:
		return None


def copy_opportunity_comments(opportunity, project):
	"""Copy the Opportunity's comments and CRM notes to the Project. Returns how many it wrote.

	``opportunity`` is its name or the loaded Document (the creator passes the one it holds, so
	its notes are not read twice). Runs in the caller's transaction and does not commit: the
	creator rolls a failed creation back, comments included. Raises on a database failure; the
	callers decide whether that may stop them (it may not: see :func:`copy_on_project_insert`).
	"""
	opp = frappe.get_doc("Opportunity", opportunity) if isinstance(opportunity, str) else opportunity
	comments = frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": "Opportunity",
			"reference_name": opp.name,
			"comment_type": USER_COMMENT,
		},
		fields=["comment_type", "content", "owner", "creation", "comment_email", "comment_by"],
		order_by="creation asc",
	)
	wanted = from_comments(comments) + from_notes(opp.get("notes") or [], _fullname)
	if not wanted:
		return 0
	held = frappe.get_all(
		"Comment",
		filters={"reference_doctype": "Project", "reference_name": project, "comment_type": USER_COMMENT},
		fields=["owner", "creation", "content"],
	)
	rows = to_copy(wanted, held)
	for row in rows:
		_write(project, row)
	return len(rows)


def _write(project, row):
	# Imported here: the bench-free suites stub `frappe` without its core doctypes.
	from frappe.core.doctype.comment.comment import update_comment_in_doc

	comment = frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": USER_COMMENT,
			"reference_doctype": "Project",
			"reference_name": project,
			"content": row["content"],
			"comment_email": row["comment_email"],
			"comment_by": row["comment_by"],
		}
	)
	comment.set_new_name()
	comment.owner = row["owner"]
	comment.modified_by = row["owner"]
	comment.creation = row["creation"]
	comment.modified = row["creation"]
	comment.db_insert()
	update_comment_in_doc(comment)


def may_read_opportunity(opportunity):
	"""Whether the person saving may read this Opportunity: Administrator always, anyone else as
	their own permissions say."""
	if frappe.session.user == "Administrator":
		return True
	return bool(frappe.has_permission("Opportunity", "read", doc=opportunity))


def quiet_failure(messages):
	"""Drop what a caught failure left queued for the person (a ``frappe.throw`` queues its
	message before it raises), so they see no error for something that did not stop them.
	``messages`` is how many were queued before the attempt: only the ones it added go."""
	log = getattr(frappe.local, "message_log", None)
	if log is not None and len(log) > messages:
		frappe.local.message_log = log[:messages]


def copy_on_project_insert(doc, method=None):
	"""Project ``after_insert``: a Project made with its Opportunity named gets the deal's
	comments and notes. The creator's insert lands here, and so does a Project made by hand from
	the Opportunity's Connections. Never raises: a Project is never refused over its comments.

	Copies nothing for a person who cannot read the Opportunity (:func:`may_read_opportunity`).
	A failure rolls back to a savepoint, so no half-written comment is kept beside the Project,
	and its message is dropped, so the person is not shown an error for a Project that saved.

	``getattr`` because doc_events fire during ERPNext's own test bootstrap, before this app's
	Custom Fields exist.
	"""
	opportunity = getattr(doc, "custom_opportunity", None) or ""
	if not opportunity or frappe.flags.in_install:
		return
	messages = len(getattr(frappe.local, "message_log", None) or [])
	frappe.db.savepoint(SAVEPOINT)
	try:
		if not frappe.db.exists("Opportunity", opportunity):
			return
		if not may_read_opportunity(opportunity):
			return
		copy_opportunity_comments(opportunity, doc.name)
	except Exception:
		frappe.db.rollback(save_point=SAVEPOINT)
		quiet_failure(messages)
		frappe.log_error(
			title="Opportunity comments not copied to the Project",
			message=frappe.get_traceback(),
			reference_doctype="Project",
			reference_name=doc.name,
		)


def guard_opportunity_link(doc, method=None):
	"""Project ``validate``: refuse a new or changed ``custom_opportunity`` naming an Opportunity
	the person saving cannot read (Administrator always may). A stored link that is not changed
	passes, and so does clearing it. ``doc.get`` because doc_events fire during ERPNext's own test
	bootstrap, before this app's Custom Fields exist.

	A save made with ``ignore_permissions`` passes: that is server code that has gated the caller
	itself, such as ``service_calls.create_service_call``, which inserts the Opportunity and its
	Project together as whoever takes the call. Service Call create is open to roles that cannot
	read an Opportunity. A Desk save, ``frappe.client`` and Data Import never set the flag, and a
	posted document cannot: ``flags`` is in frappe's ``RESERVED_KEYWORDS`` (read at v16.61.0)."""
	if frappe.flags.get("in_migrate") or frappe.flags.get("in_install") or frappe.flags.get("in_patch"):
		return
	if (getattr(doc, "flags", None) or {}).get("ignore_permissions"):
		return
	incoming = doc.get("custom_opportunity") or ""
	if not incoming or frappe.session.user == "Administrator":
		return
	if not doc.is_new():
		before = doc.get_doc_before_save()
		stored = (before.get("custom_opportunity") if before else None) or ""
		if incoming == stored:
			return
	try:
		permitted = may_read_opportunity(incoming)
	except Exception:
		# frappe loads the record to judge it, and raises when there is none.
		permitted = False
	if permitted:
		return
	frappe.throw(
		frappe._(
			"You cannot link this Project to Opportunity {0}, because you cannot open that Opportunity. "
			"Ask someone who can open it to set the link."
		).format(incoming),
		frappe.PermissionError,
		title=frappe._("Opportunity link"),
	)
