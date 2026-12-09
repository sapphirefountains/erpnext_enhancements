# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Claude Chat Link: which ERPNext account a Google Chat user is.

Rows are made when an unlinked person first messages the app (status Pending), and become Linked through
the one-tap link page (``claude_chat/link.py``) or a System Manager in the Desk. Either way
:meth:`validate` refuses an account that may never be linked (``link.account_problem``), and
:meth:`on_update` revokes any other link the same ERPNext account had, so one account answers to one
Chat identity.
"""

import frappe
from frappe.model.document import Document
from frappe.utils import now_datetime


class ClaudeChatLink(Document):
	def validate(self):
		if self.status != "Linked":
			return
		from erpnext_enhancements.claude_chat import link
		from erpnext_enhancements.claude_chat import settings as chat_settings

		if not self.user:
			frappe.throw(frappe._("Choose the ERPNext account to link."))
		row = (
			frappe.db.get_value("User", self.user, ["email", "enabled", "user_type"], as_dict=True)
			or frappe._dict()
		)
		problem = link.account_problem(
			self.user,
			row.get("email") or self.user,
			row.get("enabled"),
			row.get("user_type"),
			chat_settings.get().allowed_domain,
			self.chat_email,
		)
		if problem:
			frappe.throw(problem)
		if not self.linked_on or self.has_value_changed("user"):
			self.linked_on = now_datetime()

	def on_update(self):
		if self.status != "Linked" or not self.user:
			return
		for other in frappe.get_all(
			"Claude Chat Link",
			filters={"user": self.user, "status": "Linked", "name": ["!=", self.name]},
			pluck="name",
		):
			frappe.db.set_value("Claude Chat Link", other, "status", "Revoked")
