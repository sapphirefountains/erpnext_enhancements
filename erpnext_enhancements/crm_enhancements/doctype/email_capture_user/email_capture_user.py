# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Email Capture User: one row per person who turned email capture on for themselves.

The Gmail add-on writes it (``email_capture.set_opt_in``) the first time the person ticks the
switch on its panel. Nobody's email is logged until their row says so, and a System Manager can
untick a row to stop one person without touching anyone else.
"""

from frappe.model.document import Document


class EmailCaptureUser(Document):
	pass
