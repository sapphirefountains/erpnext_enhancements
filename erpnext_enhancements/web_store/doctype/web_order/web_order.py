# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Web Order: one order from the website, and how far ERPNext has got in recording it.

Named ``WOO-<WooCommerce order id>``, so the webhook, the poll and the sweep can all insert it and
only one row ever exists. Every field is read-only on the form; the sync and the form's buttons
(``web_store.api``) write them. The processing itself is ``web_store.orders``.
"""

from frappe.model.document import Document


class WebOrder(Document):
	def autoname(self):
		from erpnext_enhancements.web_store.rules import web_order_name

		self.name = web_order_name(self.store_order_id)
