# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Custom fields the web store sync owns, created on every migrate (``after_migrate``).

Made in code, like ``stripe_payments.setup``, because the field links to the Web Order DocType this
module ships: by ``after_migrate`` model sync has created it.
"""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

FIELDS = {
	"Sales Order": [
		{
			# The order this Sales Order records. Unique, so a second Sales Order for one web order
			# cannot be saved however the sync is interrupted; no_copy, so an amended copy of a
			# canceled order does not collide with its original.
			"fieldname": "custom_web_order",
			"label": "Web Order",
			"fieldtype": "Link",
			"options": "Web Order",
			"insert_after": "po_date",
			"read_only": 1,
			"no_copy": 1,
			"unique": 1,
			"print_hide": 1,
			"search_index": 1,
		}
	]
}


def create_web_store_custom_fields():
	create_custom_fields(FIELDS, update=True)
