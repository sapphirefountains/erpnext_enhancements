"""The Opportunity's comments and CRM notes, copied to its Project's timeline (v1.882.0).

The operations manager, 2026-12-08: "I need to verify all information from the Opportunity
(including comments) comes over to the newly Created Project." Until v1.882.0 nothing on the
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

**Never twice.** A copy has the original's author and time, so a comment already on the Project
with the same author and the same time (to the microsecond) is that copy, and is skipped. Running
the creation again, linking a back-linked Project, or the Project's ``after_insert`` and the job
both asking, copies nothing new.

Who can read them: everyone who can read the Project, as with the attachments the creator
already copies. That is the point of copying them, and the reason the deal's emails are not
(project_copy.RELATED).
"""

from datetime import datetime

import frappe

#: The comment type a person writes. The rest (Attachment, Assigned, Shared, Info, Like...) are
#: Frappe's record of what happened to the Opportunity, not something said about the job.
USER_COMMENT = "Comment"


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


def comment_key(owner, creation):
	return (str(owner or "").strip().lower(), stamp(creation))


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
	seen = {comment_key(row.get("owner"), row.get("creation")) for row in held or []}
	out = []
	for row in sorted(wanted, key=lambda r: stamp(r["creation"]) or ""):
		key = comment_key(row["owner"], row["creation"])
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
		fields=["owner", "creation"],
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


def copy_on_project_insert(doc, method=None):
	"""Project ``after_insert``: a Project made with its Opportunity named gets the deal's
	comments and notes. The creator's insert lands here, and so does a Project made by hand from
	the Opportunity's Connections. Never raises: a Project is never refused over its comments.

	``getattr`` because doc_events fire during ERPNext's own test bootstrap, before this app's
	Custom Fields exist.
	"""
	opportunity = getattr(doc, "custom_opportunity", None) or ""
	if not opportunity or frappe.flags.in_install:
		return
	try:
		if not frappe.db.exists("Opportunity", opportunity):
			return
		copy_opportunity_comments(opportunity, doc.name)
	except Exception:
		frappe.log_error(
			title="Opportunity comments not copied to the Project",
			message=frappe.get_traceback(),
			reference_doctype="Project",
			reference_name=doc.name,
		)
