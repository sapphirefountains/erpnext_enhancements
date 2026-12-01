# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Portal Access Settings: whether staff may invite customers yet, and the invoice history cut-off.

Read through ``portals.customer.get_settings`` and never written by code: a one-field write to a
Single that was never saved makes every other field load blank (see the repository CLAUDE.md).
Both fields read safely before the first save: no row means ``invitations_open`` 0 (closed) and
``invoice_history_from`` None (QuickBooks invoices hidden), which is why neither needs a backfill.
"""

from frappe.model.document import Document


class PortalAccessSettings(Document):
	pass
