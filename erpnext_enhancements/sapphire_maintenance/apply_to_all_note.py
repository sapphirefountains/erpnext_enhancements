# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""The note Apply to all fountains leaves on a visit, and the guard that keeps it as written.

``api/maintenance_visit.apply_to_all`` writes the note (:func:`add_note`). The Visit Review page
shows it in the visit's Review history (``review_history.timeline``), so a reviewer can tell
copied answers from ones entered on each fountain. That is only worth anything if the note still
says what the server wrote, and on its own frappe does not keep it that way (read at v16.63.2):

* ``Document.add_comment`` inserts the Comment as the session user, so the technician who pressed
  Apply owns it, and ``frappe.desk.form.utils.update_comment`` lets the owner rewrite a comment:
  it checks the owner, not the comment type. The technician could reword the note, or strip its
  prefix and so take it out of the Review history.
* A System Manager and a Website Manager hold create and delete on Comment, so either could add an
  ``Info`` note with the prefix, or delete one, through the REST API.

:func:`guard_comment` (``doc_events["Comment"]``: ``before_validate`` and ``on_trash``) refuses all
three for an ``Info`` Comment on a visit whose text starts with the prefix, whoever asks, unless
:func:`add_note` is writing it (``flags.apply_to_all_note``) or a patch, migrate or install is
running. It runs on every Comment on the site, so it returns after looking at the row for anything
else and never raises for an unrelated one. It cannot stop a change made in the database itself
(a bench console, SQL); the visit's Version log still records every row a copy changed.
"""

import frappe
from frappe import _

from erpnext_enhancements.sapphire_maintenance.apply_to_all import is_trail

DOCTYPE = "Sapphire Maintenance Record"
#: Set by :func:`add_note` on the Comment it inserts; the guard lets that one through.
NOTE_FLAG = "apply_to_all_note"


def add_note(doc, text):
	"""Insert ``text`` as an ``Info`` note on ``doc``'s timeline, as ``Document.add_comment`` does."""
	note = frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"comment_email": frappe.session.user,
			"reference_doctype": doc.doctype,
			"reference_name": doc.name,
			"content": text,
		}
	)
	note.flags.apply_to_all_note = True
	return note.insert(ignore_permissions=True)


def is_note(row):
	"""Whether a Comment (or its stored copy) reads as an Apply to all fountains note."""
	if row is None:
		return False
	return (
		_read(row, "comment_type") == "Info"
		and _read(row, "reference_doctype") == DOCTYPE
		and is_trail(_read(row, "content"))
	)


def guard_comment(doc, method=None):
	"""Refuse adding, editing or deleting an Apply to all fountains note by any other way."""
	stored = _stored(doc)
	if not (is_note(doc) or is_note(stored)):
		return
	if _flag(doc, NOTE_FLAG) or frappe.flags.in_patch or frappe.flags.in_migrate or frappe.flags.in_install:
		return
	if method == "on_trash":
		message = _(
			"This note records what Apply to all fountains copied on the visit, so it cannot be deleted."
		)
	elif stored is None:
		message = _(
			'Only Apply to all fountains writes a note that starts "Applied to all fountains:". '
			"Write your own note as an ordinary comment."
		)
	else:
		message = _(
			"This note records what Apply to all fountains copied on the visit, so it cannot be "
			"changed. To correct the visit, change its answers: every change is kept in its history."
		)
	frappe.throw(message, frappe.PermissionError, title=_("Apply to all fountains note"))


def _stored(doc):
	"""The row as stored, which v16 loads before any hook runs (``None`` on insert); no query."""
	getter = getattr(doc, "get_doc_before_save", None)
	return getter() if callable(getter) else None


def _read(obj, key):
	getter = getattr(obj, "get", None)
	value = getter(key) if callable(getter) else getattr(obj, key, None)
	return value or ""


def _flag(doc, name):
	flags = getattr(doc, "flags", None)
	if flags is None:
		return None
	getter = getattr(flags, "get", None)
	return getter(name) if callable(getter) else getattr(flags, name, None)
