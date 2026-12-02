"""Custom comment CRUD endpoints for the enhanced timeline / notes UI.

Whitelisted API consumed by ``public/js/comments.js``,
``public/js/global_comments.js``, and ``public/js/crm_note_enhancements.js``
to render, add, edit, delete, and attach files to comments on any document.

Threading: a reply is a normal Comment whose ``custom_parent_comment``
(Custom Field, fixtures) points at its thread ROOT. Threads are single-level
(Slack-style) — ``add_comment`` resolves any supplied parent to the root, so
replying to a reply joins the same thread. Deleting a parent leaves its
replies in place (replies may belong to other users; ``Comment`` is in frappe
core's ``ignore_links_on_delete`` so the dangling link is allowed) — the
client renders such orphans under a "(deleted note)" stub. Mention
notifications need no code here: frappe core ``Comment.after_insert`` calls
``notify_mentions`` over the content's ``span.mention[data-id]`` blots.

Security model:
        - Read/add require an explicit ``frappe.has_permission(..., "read")``
          check on the referenced document; the Comment itself is then written
          with ``ignore_permissions=True`` (so users who can read a doc may
          comment without needing write access to Comment).
        - Edit/delete are gated by an owner check (``comment.owner ==
          frappe.session.user``) rather than DocType permissions.
        - ``link_files_to_comment`` never moves a File attached to the knowledge
          base (WI-080): its ``db_set`` runs no File hook, so the refusal in
          ``knowledge_base/files.py`` would not see it.

One note per press (v1.874.1): ``add_comment`` refuses the same note from the
same person on the same record (and thread) when it arrives again within
``REPEAT_WINDOW_SECONDS``. See ``_claim_submission``.
"""

import hashlib

import frappe
from frappe import _

from erpnext_enhancements.knowledge_base.constants import KB_DOCTYPES

# How long a note counts as "just sent". Until v1.874.1 the Comments App's Submit
# stayed live until the server answered, so a double-click (or a mouse button that
# bounces) sent the same note twice, and the two requests ran side by side. By
# 2026-12-02 prod held six such pairs on Customer, five of them since 2026-11-29,
# each 3 to 106 ms apart, plus a note saved three times on a Quotation in July.
# Every copy shows in the Comments tab and in the form's timeline. comments.js now sends once per press. This
# catches what the client cannot: a Desk tab still running the old script after a
# deploy, and a request the browser re-sends by itself. Ten seconds is far longer
# than any double-click or re-send, and far shorter than typing the note again.
REPEAT_WINDOW_SECONDS = 10


def _claim_submission(reference_doctype, reference_name, comment_text, parent_comment):
	"""Claim this note for the next ``REPEAT_WINDOW_SECONDS``. Returns ``(is_repeat, key)``.

	``is_repeat`` is True when the same person sent the same text to the same
	record and thread within the window. ``key`` is the cache key to release if
	the insert then fails, or None when there is nothing to release.

	A Redis ``SET NX`` decides it, not a lookup in the database. The twin arrives
	milliseconds later, while the first request is still inside its transaction.
	Its row is not committed, and under MariaDB's REPEATABLE READ the twin's
	snapshot may not show it even once it is. If Redis cannot be reached the note
	is saved anyway: a lost note is worse than a doubled one.
	"""
	digest = hashlib.sha256(
		"\x1f".join(
			[
				frappe.session.user or "",
				reference_doctype,
				reference_name,
				parent_comment or "",
				comment_text,
			]
		).encode("utf-8")
	).hexdigest()
	try:
		key = frappe.cache.make_key(f"ee_comment_submit:{digest}")
		claimed = frappe.cache.set(key, 1, ex=REPEAT_WINDOW_SECONDS, nx=True)
	except Exception:
		return False, None
	if not claimed:
		return True, None
	return False, key


def _release_claim(key):
	"""Give a claim back after a failed insert, so the person can send the note again at once."""
	if not key:
		return
	try:
		frappe.cache.delete(key)
	except Exception:
		pass


@frappe.whitelist()
def get_comments(reference_doctype, reference_name):
	"""
	Retrieves comments for a given document, along with user details.
	"""
	if not reference_doctype or not reference_name:
		return []

	if not frappe.has_permission(reference_doctype, "read", reference_name):
		frappe.throw(_("You do not have permission to view this document."))

	# Fetch standard comments linked to the document. The thread-parent custom
	# field is requested only once the fixture has been migrated, so a code
	# deploy that beats `bench migrate` degrades to the flat list instead of
	# erroring on every form.
	fields = ["name", "content", "owner", "creation"]
	if frappe.db.has_column("Comment", "custom_parent_comment"):
		fields.append("custom_parent_comment")

	comments = frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"comment_type": "Comment"
		},
		fields=fields,
		order_by="creation desc"
	)

	# Get user details in bulk to avoid N+1 queries
	user_ids = [c.get("owner") for c in comments]
	if not user_ids:
		return []

	user_details = frappe.get_all(
		"User",
		filters={"name": ["in", list(set(user_ids))]},
		fields=["name", "full_name", "user_image"],
	)
	user_map = {u.get("name"): u for u in user_details}

	# Combine comment data with user details
	for comment in comments:
		user = user_map.get(comment.get("owner"))
		if user:
			comment["full_name"] = user.get("full_name")
			comment["user_image"] = user.get("user_image")
		else:
			comment["full_name"] = comment.get("owner")
			comment["user_image"] = None

	return comments


@frappe.whitelist(methods=["POST"])
def add_comment(reference_doctype, reference_name, comment_text, parent_comment=None):
	"""
	Adds a new comment to a document, optionally as a reply in a thread.

	``parent_comment`` may be any comment in the thread; it is resolved to the
	thread ROOT server-side (single-level threads), after validating that it is
	a real Comment on the same document.
	"""
	if not reference_doctype or not reference_name or not comment_text:
		frappe.throw(_("Reference document and comment text are required."))

	if not frappe.has_permission(reference_doctype, "read", reference_name):
		frappe.throw(_("You do not have permission to view this document."))

	resolved_parent = None
	if parent_comment:
		parent = frappe.db.get_value(
			"Comment",
			parent_comment,
			["name", "comment_type", "reference_doctype", "reference_name", "custom_parent_comment"],
			as_dict=True,
		)
		if not parent:
			frappe.throw(_("The note you are replying to no longer exists."))
		if (
			parent.comment_type != "Comment"
			or parent.reference_doctype != reference_doctype
			or parent.reference_name != reference_name
		):
			frappe.throw(_("Invalid parent note for this document."))
		# Single-level threads: always attach to the thread root.
		resolved_parent = parent.custom_parent_comment or parent.name

	# The same note sent twice in a row: keep the first and refuse the second.
	# DuplicateEntryError answers 409, which writes no Error Log. comments.js reads
	# its exc_type, reloads the list, and closes the dialog only if the note is there.
	is_repeat, claim = _claim_submission(reference_doctype, reference_name, comment_text, parent_comment)
	if is_repeat:
		frappe.throw(
			_("This note was already saved a moment ago. It was sent twice, so the second copy was not added."),
			frappe.DuplicateEntryError,
			title=_("Already saved"),
		)

	# A note that never commits must not hold its claim. Without this, a failure
	# after the insert (the User read below, an after_insert hook, anything that
	# raises before the request ends) would roll the row back and still refuse a
	# retry for REPEAT_WINDOW_SECONDS. frappe.app rolls back on any exception in the
	# handler, and a commit empties after_rollback, so a saved note keeps its claim.
	# Two cases this cannot reach, both rare: a COMMIT that fails (v16.61's
	# sync_database runs in the try's else, so no explicit rollback follows) and a
	# killed worker. For those the claim lapses on its own, and the client keeps the
	# typed note when the list does not show it.
	if claim:
		frappe.db.after_rollback.add(lambda: _release_claim(claim))

	try:
		doc = frappe.new_doc("Comment")
		doc.comment_type = "Comment"
		doc.reference_doctype = reference_doctype
		doc.reference_name = reference_name
		doc.content = comment_text
		if resolved_parent:
			doc.custom_parent_comment = resolved_parent
			# ignore_links: the resolved root may itself already be deleted
			# (replying inside an orphaned "(deleted note)" thread) and Link
			# validation would reject the dangling name. Safe — the parent's
			# existence on this same document was validated above.
			doc.insert(ignore_permissions=True, ignore_links=True)
		else:
			doc.insert(ignore_permissions=True)
	except BaseException:
		_release_claim(claim)
		raise

	# Refetch the comment to include user details for the frontend
	user_details = frappe.get_doc("User", doc.owner)

	return {
		"name": doc.name,
		"content": doc.content,
		"owner": doc.owner,
		"creation": doc.creation,
		"custom_parent_comment": doc.get("custom_parent_comment"),
		"full_name": user_details.full_name,
		"user_image": user_details.user_image
	}


@frappe.whitelist(methods=["POST"])
def link_files_to_comment(file_ids, comment_id, parent_doctype, parent_name):
	"""Attach already-uploaded File documents to the comment's parent document.

	Args:
		file_ids (list|str): File names, or a JSON-encoded list of them.
		comment_id: Comment the files belong to (currently informational; no
			dedicated File field stores it).
		parent_doctype, parent_name (str): Document the files should appear on.

	Side effects: for each file, sets ``attached_to_doctype`` /
	``attached_to_name`` via ``db_set(..., update_modified=False)``. The
	``update_modified=False`` and ``ignore_links``/``ignore_permissions`` flags
	deliberately avoid running the File ``on_update`` hook, which would bump the
	parent document's modified timestamp and cause TimestampMismatch conflicts
	while the user is editing. Per-file errors are swallowed and logged.

	Returns:
		dict: ``{"success": True}`` (always, even if some links failed — see
		Error Log "File Link Error" entries).
	"""
	import json
	if isinstance(file_ids, str):
		file_ids = json.loads(file_ids)

	# Authorization. Without it this endpoint is an IDOR: Frappe derives a private file's
	# download access from its attached_to document, so repointing any File's attached_to at a
	# doc the caller can read (e.g. their own ToDo) discloses the bytes via /private/files, and
	# detaching a File hides an attachment from a document the caller cannot write. Require write
	# on the TARGET document, and only move a File the caller owns or that already belongs to
	# that document (a System Manager may move any).
	if not frappe.has_permission(parent_doctype, "write", doc=parent_name):
		frappe.throw(
			_("Not permitted to attach files to {0} {1}.").format(parent_doctype, parent_name),
			frappe.PermissionError,
		)
	is_system_manager = "System Manager" in frappe.get_roles()

	for file_id in file_ids:
		try:
			file_doc = frappe.get_doc("File", file_id)
			already_here = (
				file_doc.attached_to_doctype == parent_doctype and file_doc.attached_to_name == parent_name
			)
			if not (already_here or is_system_manager or file_doc.owner == frappe.session.user):
				# Not the caller's file and not already on this document — refuse to move it.
				continue
			if not already_here and (file_doc.attached_to_doctype or "") in KB_DOCTYPES:
				# A knowledge base file stays with its article or draft (knowledge_base/files.py
				# refuses the move on save, and db_set below runs no hook): moved off a published
				# article, its uploader could then delete the image out of approved text.
				continue
			file_doc.attached_to_name = parent_name
			file_doc.attached_to_doctype = parent_doctype
			# Link the comment
			if not hasattr(file_doc, "attached_to_comment"):
				# Optional if you add a field for it, else just standard attachment
				pass

			# Disable updating the parent document's modified timestamp to avoid conflict errors
			file_doc.flags.ignore_links = True
			file_doc.flags.ignore_permissions = True

			# Using db_set on the file avoids triggering its on_update which updates the parent's timestamp
			if file_doc.name:
				file_doc.db_set("attached_to_doctype", parent_doctype, update_modified=False)
				file_doc.db_set("attached_to_name", parent_name, update_modified=False)
			else:
				file_doc.save(ignore_permissions=True)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "File Link Error")

	return {"success": True}

@frappe.whitelist(methods=["POST"])
def delete_comment(comment_name):
	"""
	Deletes a comment if the user is the owner.
	"""
	if not comment_name:
		frappe.throw(_("Comment name is required."))

	try:
		comment = frappe.get_doc("Comment", comment_name)

		if comment.owner != frappe.session.user:
			frappe.throw(_("You are not allowed to delete this comment."))

		comment.delete(ignore_permissions=True)
		return {"success": True}
	except frappe.PermissionError:
		frappe.throw(_("You are not allowed to delete this comment."))
	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Comment Deletion Failed")
		return {"success": False, "error": str(e)}


@frappe.whitelist(methods=["POST"])
def update_comment(comment_name, comment_text):
	if not comment_name or not comment_text:
		frappe.throw(_("Comment name and comment text are required."))

	try:
		comment = frappe.get_doc("Comment", comment_name)

		if comment.owner != frappe.session.user:
			frappe.throw(_("You are not allowed to edit this comment."))

		comment.content = comment_text
		comment.save(ignore_permissions=True)

		user_details = frappe.get_doc("User", comment.owner)

		# custom_parent_comment is load-bearing here: the client splices this
		# response over its array entry, so dropping the key would make an
		# edited reply jump out of its thread to the top level.
		return {
			"name": comment.name,
			"content": comment.content,
			"owner": comment.owner,
			"creation": comment.creation,
			"custom_parent_comment": comment.get("custom_parent_comment"),
			"full_name": user_details.full_name,
			"user_image": user_details.user_image
		}

	except Exception as e:
		frappe.log_error(frappe.get_traceback(), "Error updating comment")
		return {"error": str(e)}
