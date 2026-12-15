# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Campaign Audience: who a campaign is for, as a saved recipe (v1.928.0).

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
		# the group its first fill made. The field is read-only, but an API update or a Data Import can
		# still write it, and a group of the audience's own name is not necessarily its own: a sign-up
		# list called "Newsletter" exists before an audience called "Newsletter" does. So no save sets
		# or changes it; only the fill writes it (``audiences._group_for``, through ``db_set``).
		group = self.get("email_group") or None
		if self.is_new():
			stored = None
		else:
			before = self.get_doc_before_save()
			stored = (
				before.get("email_group")
				if before
				else frappe.db.get_value(self.doctype, self.name, "email_group")
			) or None
		if group != stored or (group and group != self.name):
			frappe.throw(
				_(
					"An audience's Email Group is made by its first fill and named after the audience, {0}. "
					"A save cannot set, change or clear it."
				).format(frappe.utils.escape_html(self.name)),
				title=_("Audience not saved"),
			)
