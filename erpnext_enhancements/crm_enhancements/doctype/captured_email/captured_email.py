# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Captured Email: one row per message the Gmail add-on logged.

It records who logged the message, from which Gmail thread, and the Account and Opportunity or
Project it landed on. ``crm_enhancements.email_capture`` makes every row; nobody can create one by
hand. Each person can read and delete their own rows; a System Manager can read and delete all.

**Deleting a row deletes its email.** ``after_delete`` deletes the Communication, and with it the
attachments. It runs after the row has left the table, so frappe's link check on the
Communication no longer finds this row. A delete from ``on_trash`` would be refused as "linked
with Captured Email". Capture only ever points a row at a Communication it created itself
(``email_capture.analyse`` leaves an email that was already in ERPNext alone), so this cannot
delete anyone else's email. Undo in the add-on deletes permanently, with no copy kept in Deleted
Document, because the usual reason to undo is that the email should not be here at all.

**Deleting a row also ends its logger's watch on the thread** (v1.928.0). The email is new again to
the thread, so the add-on would otherwise log it straight back the next time the thread is opened.
And it records the Message-ID as a **Withdrawn Email**, because a colleague may keep the same
conversation logged from their own mailbox: no watch logs it again, only a person's Log.
"""

import frappe
from frappe.model.document import Document


class CapturedEmail(Document):
	def after_delete(self):
		from erpnext_enhancements.crm_enhancements import email_capture

		user, thread_id = self.get("captured_by"), self.get("gmail_thread_id")
		if user and thread_id:
			email_capture.stop_watching({"user": user, "gmail_thread_id": thread_id})
		email_capture.withdraw([self.get("message_id")])
		if self.communication and frappe.db.exists("Communication", self.communication):
			frappe.delete_doc(
				"Communication",
				self.communication,
				ignore_permissions=True,
				delete_permanently=bool(self.flags.get("delete_permanently")),
			)
