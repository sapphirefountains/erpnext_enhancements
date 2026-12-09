# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Claude Chat Link: which ERPNext account a Google Chat user is.

Rows are made when an unlinked person first messages the app (status Pending), and become Linked through
the one-tap link page (``claude_chat/link.py``) or a System Manager in the Desk. Either way
:meth:`validate` refuses an account that may never be linked (``link.account_problem``), and
:meth:`on_update` revokes any other link the same ERPNext account had, so one account answers to one
Chat identity, and emails the account's owner: which Chat account, when, by whom, and how to undo it. A
link made by somebody else (a System Manager in the Desk, or anyone holding the owner's signed-in
session) is then never silent.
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
		row = link.account_facts(self.user)
		problem = link.account_problem(
			self.user,
			row.get("email") or self.user,
			row.get("enabled"),
			row.get("user_type"),
			chat_settings.get().allowed_domain,
			self.chat_email,
			row.get(link.ASSISTANT_FIELD),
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
		if self.has_value_changed("status") or self.has_value_changed("user"):
			self.tell_owner()

	def tell_owner(self):
		"""Email the ERPNext account's owner that a Chat account now answers as them. Never raises: the
		link stands whether or not the email goes out, and a failure is logged."""
		try:
			from frappe.utils import format_datetime, get_fullname

			from erpnext_enhancements import email_style
			from erpnext_enhancements.claude_chat.link import account_facts

			email = account_facts(self.user).get("email")
			if not email:
				return
			chat = self.chat_display_name or self.chat_user
			if self.chat_email:
				chat = f"{chat} ({self.chat_email})"
			by = frappe.session.user
			body = (
				email_style.p(
					frappe._(
						"Your ERPNext account was linked to a Google Chat account. Claude in Google Chat now "
						"answers that account using your ERPNext access."
					)
				)
				+ email_style.kv(
					[
						(frappe._("Google Chat account"), chat),
						(frappe._("ERPNext account"), self.user),
						(frappe._("Linked on"), format_datetime(self.linked_on or now_datetime())),
						(frappe._("Linked by"), f"{get_fullname(by)} ({by})"),
					]
				)
				+ email_style.p(
					frappe._(
						"If this was you, there is nothing to do. To undo it, send unlink to Claude in Google "
						"Chat from that account."
					)
				)
				+ email_style.p(
					frappe._(
						"If it wasn't you, tell a System Manager now. They can revoke it in Claude Chat Link {0}."
					).format(self.name)
				)
			)
			frappe.sendmail(
				recipients=[email],
				subject=frappe._("Your ERPNext account was linked to Google Chat"),
				message=email_style.wrap(body, title=frappe._("Linked to Google Chat")),
				reference_doctype=self.doctype,
				reference_name=self.name,
			)
		except Exception as e:
			from erpnext_enhancements.claude_chat.logs import log_failure

			log_failure("Claude Chat: could not email a link notice", f"{type(e).__name__}: {str(e)[:300]}")
