# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Controller for the Marketing Email Settings Single doctype (v1.931.0).

How campaign emails go out: the master switch, the pace, the sending window and the automatic
stop. The sending job reads it through ``marketing.email_campaigns.sending.settings``, which holds
a blank or out-of-range value to its default, so a page that was never saved still sends at the
declared pace. Nothing in the app writes a single value here: a Single that has never been saved
loads every default from its JSON, and the first ``set_single_value`` would make it read blanks
instead (CLAUDE.md, the Singles bullets).

``validate`` refuses a value outside its range rather than coercing it: unlike the Marketing
Settings dials, every field here is new with the doctype, so no existing row holds a blank that a
refusal would make unsaveable.
"""

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext_enhancements.marketing.email_campaigns import rules


class MarketingEmailSettings(Document):
	def validate(self):
		problems = rules.settings_problems(self.as_dict())
		if problems:
			frappe.throw("<br>".join(_(p) for p in problems), title=_("Check the settings"))
