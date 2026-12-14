# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Email Capture Settings (Single): the Gmail add-on's switch, its client IDs and its address rules.

``crm_enhancements.email_capture.load_config`` reads it once per request. The lists are tidied on
save to one entry per line, so what the page shows is what the rules use. Nothing here is a secret:
an OAuth client ID is printed in every token Google issues for it.

The per-file cap stops at 18 MB because each attachment travels in one request, base64 makes it a
third larger, and frappe refuses a request body over the site's ``max_file_size`` (25 MB unless the
site config says otherwise).
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from erpnext_enhancements.crm_enhancements import email_capture_rules as rules

MAX_FILE_MB = 18
MAX_MESSAGE_MB = 100


class EmailCaptureSettings(Document):
	def validate(self):
		self.addon_client_ids = "\n".join(rules.parse_lines(self.addon_client_ids))
		self.google_workspace_domain = (self.google_workspace_domain or "").strip().lower().lstrip("@")
		for field in ("internal_domains", "blocked_domains", "generic_domains"):
			self.set(field, "\n".join(rules.parse_domain_list(self.get(field))))
		if not 1 <= cint(self.max_file_mb) <= MAX_FILE_MB:
			frappe.throw(_("Largest File is from 1 to {0} MB.").format(MAX_FILE_MB))
		if not cint(self.max_file_mb) <= cint(self.max_message_mb) <= MAX_MESSAGE_MB:
			frappe.throw(
				_("Largest Total per Message is from the largest file's size to {0} MB.").format(
					MAX_MESSAGE_MB
				)
			)
		if cint(self.enabled):
			if not self.addon_client_ids:
				frappe.throw(_("Add the add-on's OAuth client ID before turning email capture on."))
			if not self.google_workspace_domain:
				frappe.throw(_("Add the Google Workspace domain before turning email capture on."))
