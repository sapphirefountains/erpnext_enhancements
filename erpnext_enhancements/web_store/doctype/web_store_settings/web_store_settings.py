# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Web Store Settings: the WooCommerce key, the webhook secret, and what a web order is recorded with.

Read through ``web_store.settings.get_settings`` and never written by code (see that module for
why a one-field write would blank the rest of a Single).
"""

import frappe
from frappe import _
from frappe.model.document import Document


class WebStoreSettings(Document):
	def validate(self):
		url = (self.store_url or "").strip().rstrip("/")
		if url and not url.startswith("https://"):
			frappe.throw(_("The store address must start with https://."))
		self.store_url = url
		if (self.delivery_days or 0) < 0:
			frappe.throw(_("Days to Deliver can't be negative."))
