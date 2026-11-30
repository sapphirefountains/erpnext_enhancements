# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Platform Update: one Frappe/ERPNext release pair the automatic update found, and what became of it.

Named ``UPD-<frappe>-<erpnext>`` from its pair, so every run that finds the same pair writes the
same record. The automatic update writes it through ``platform_updates.agent.record``; the
form's three buttons (``platform_updates.api``) are the only other writers. Every field is
read-only on the form.
"""

from frappe.model.document import Document


class PlatformUpdate(Document):
	def autoname(self):
		from erpnext_enhancements.platform_updates.rules import record_name

		self.name = record_name(self.as_dict())
