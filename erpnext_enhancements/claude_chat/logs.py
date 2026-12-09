# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Error Log rows written by hand, so nothing of the request goes with them.

frappe v16's ``log_error`` stores request metadata with the row, which for this module could hold a
person's question or a link token. These rows carry the title and the text given here, and nothing else.
"""

import frappe


def log_failure(title, message, commit=False):
	"""Write one Error Log row. Never raises."""
	try:
		log = frappe.new_doc("Error Log")
		log.method = title[:140]
		log.error = message
		log.flags.ignore_permissions = True
		log.insert()
		if commit:
			frappe.db.commit()
	except Exception:
		pass
