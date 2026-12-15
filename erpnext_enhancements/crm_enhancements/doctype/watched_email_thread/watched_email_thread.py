# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Watched Email Thread: a Gmail thread whose new emails the add-on keeps logging for one person.

The person starts it from the Gmail add-on ("Keep logging new emails on this thread", v1.928.0), and
``crm_enhancements.email_capture.watch`` makes the row; nobody can create one by hand. Each time the
person opens the thread in Gmail, the add-on logs its new emails through the same path and the same
skip rules as Log, to where that person's newest capture on the thread went. So a Move moves where
new emails go as well. The row stores no Account or record of its own.

It ends when the person presses Stop (on the thread or on the add-on's home card), when they undo
any email they logged on the thread (or the email is deleted in ERPNext), when they turn capture
off or a System Manager does, and when a new email could not be logged there any more (the thread
now touches a blocked domain, or the person can no longer open the record). Each of those deletes
the row. Deleting the row here does the same.

The name is ``WET-`` and a hash of the person and the thread (``email_capture_rules.watch_name``), so
one person holds one row per thread.
"""

from frappe.model.document import Document

from erpnext_enhancements.crm_enhancements import email_capture_rules as rules


class WatchedEmailThread(Document):
	def autoname(self):
		self.name = rules.watch_name(self.user, self.gmail_thread_id)
