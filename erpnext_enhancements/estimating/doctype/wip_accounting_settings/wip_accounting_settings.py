# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""WIP Accounting Settings: the switch for percent-complete accounting, the CPA's confirmation and the
three accounts the month-end entry posts to.

Turning the switch on is refused, with every reason at once, until the CPA's confirmation is recorded
and the company, cost center and three accounts are picked and are the right kind
(``wip_schedule.refusals``). The accounts are never created by code: Finance makes them in the chart
of accounts and picks them here. Nothing in the app writes a single field of this Single, so the
never-saved-Single trap (CLAUDE.md) cannot switch anything on: an unsaved switch reads as off.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import escape_html


class WIPAccountingSettings(Document):
	def validate(self):
		if not self.enabled:
			return
		from erpnext_enhancements.estimating import wip_schedule

		reasons = wip_schedule.refusals({f: self.get(f) for f in wip_schedule.SETTINGS_FIELDS})
		if reasons:
			frappe.throw(
				"<br>".join(escape_html(r) for r in reasons),
				title=_("Percent-complete accounting cannot be turned on yet"),
			)
