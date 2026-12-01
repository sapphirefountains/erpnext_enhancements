# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Platform Update Settings: the automatic Frappe/ERPNext update's switch, soak, pins and window.

Read by ``platform_updates.agent.policy`` and never written by code: it is a Single, and one
field written by code would blank every other field on a site where nobody has saved the page
(CLAUDE.md). It ships switched off.
"""

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext_enhancements.platform_updates import rules


class PlatformUpdateSettings(Document):
	def validate(self):
		for field, app in (("pin_frappe", "Frappe"), ("pin_erpnext", "ERPNext")):
			value = (self.get(field) or "").strip()
			if value and not rules.TAG_RE.match(value):
				frappe.throw(_("The {0} limit must be a release tag such as v16.61.0.").format(app))
			self.set(field, value)
		soak = self.soak_days or 0
		if soak < 0 or soak > 60:
			frappe.throw(_("Days a Release Must Wait must be between 0 and 60."))
		start, end = rules.hms(self.window_start), rules.hms(self.window_end)
		if not start or not end or start >= end:
			frappe.throw(_("Start No Earlier Than must come before Start No Later Than."))
		addresses = rules.recipients(self.notify)
		for address in addresses:
			frappe.utils.validate_email_address(address, throw=True)
		if self.enabled and not addresses:
			frappe.throw(_("Add at least one address to email before turning automatic updates on."))
