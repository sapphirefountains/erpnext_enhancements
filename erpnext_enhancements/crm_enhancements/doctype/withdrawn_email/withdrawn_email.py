# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Withdrawn Email: an email taken out of ERPNext, by Message-ID only (v1.928.0).

``crm_enhancements.email_capture.withdraw`` writes one whenever a captured email is removed: an undo
in the Gmail add-on, a deleted Captured Email row, or a deleted Communication. A kept-logged Gmail
thread never logs it again, including a colleague's, whose mailbox holds the same conversation
under another thread ID; to their watch the removed email would otherwise be new. A person pressing
**Log** brings it back on purpose and deletes the row. Nobody creates one by hand; a System Manager
can read them, and deleting one lets kept-logged threads log that email again.
"""

from frappe.model.document import Document


class WithdrawnEmail(Document):
	pass
