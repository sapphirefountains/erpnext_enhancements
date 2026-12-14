# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Claude Chat Settings: the Chat app's identity, who may use it, and the Claude key and model.

Read through ``claude_chat.settings.get`` and never written by code. Every field reads safely before the
first save: ``enabled`` 0 keeps the module off, and an empty tool or space table gives Claude no tools and
no spaces, so no backfill is needed. :meth:`validate` checks only when the module is switched on, so the
defaults always save, and it tidies the two tables' rows rather than refusing one: a tool the code stops
offering, or a space pasted as its address, must never make this page unsaveable.
"""

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

AUDIENCE_URL = "HTTP endpoint URL"
EFFORTS = ("low", "medium", "high")


class ClaudeChatSettings(Document):
	def validate(self):
		self.google_project_number = (self.google_project_number or "").strip()
		self.endpoint_url = (self.endpoint_url or "").strip()
		self.allowed_domain = (self.allowed_domain or "").strip().lower().lstrip("@")
		if self.effort and self.effort not in EFFORTS:
			self.effort = "medium"
		if self.max_tool_rounds and not 1 <= cint(self.max_tool_rounds) <= 30:
			frappe.throw(_("Max Lookup Rounds must be between 1 and 30."))
		from erpnext_enhancements.claude_chat.settings import space_name, tool_kind

		for row in getattr(self, "tools", None) or []:
			row.tool = (row.tool or "").strip()
			row.kind = tool_kind(row.tool)
		for row in getattr(self, "spaces", None) or []:
			row.space = space_name(row.space)
		if not cint(self.enabled):
			return
		problems = []
		if not re.fullmatch(r"\d{6,20}", self.google_project_number or ""):
			problems.append(_("the Google Cloud project number (digits only)"))
		if self.audience_type == AUDIENCE_URL and not self.endpoint_url.startswith("https://"):
			problems.append(_("the HTTP endpoint URL (https://…)"))
		if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", self.allowed_domain or ""):
			problems.append(_("the allowed email domain"))
		if not (self.anthropic_api_key or "").strip():
			problems.append(_("the Anthropic API key"))
		if problems:
			frappe.throw(_("Before enabling, set {0}.").format(", ".join(problems)))
