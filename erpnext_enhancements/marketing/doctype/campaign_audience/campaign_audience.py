# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Campaign Audience: who a campaign is for, as a saved recipe (v1.924.0).

The work is in ``marketing/email_campaigns/audiences.py`` (building the list, filling the Email
Group) and ``audience_rules.py`` (the recipe's conditions, the list check). The controller only
refuses a recipe that can never find anyone, so a mistake shows when it is saved rather than as an
empty Email Group on the day of a send.
"""

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext_enhancements.marketing.email_campaigns import audience_rules


class CampaignAudience(Document):
	def validate(self):
		problems = audience_rules.recipe_problems(self.as_dict())
		if problems:
			frappe.throw(
				"<br>".join(frappe.utils.escape_html(_(problem)) for problem in problems),
				title=_("Audience not saved"),
			)
		# Filling deletes every member the recipe does not find, so an audience may only ever point at
		# its own group. The field is read-only, but an API update or a Data Import can still write it.
		group = self.get("email_group")
		if group and group != self.name:
			frappe.throw(
				_("An audience fills only its own Email Group, {0}. Clear the Email Group field.").format(
					frappe.utils.escape_html(self.name)
				),
				title=_("Audience not saved"),
			)
