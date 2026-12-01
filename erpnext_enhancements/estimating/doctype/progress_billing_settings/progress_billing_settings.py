# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Progress Billing Settings: the switch for estimating B8, and the Retainage Receivable account.

A new Single with every field new, so no site has a stored row to backfill: an unsaved Single reads
``progress_billing_enabled`` as 0 and the account as blank, which is exactly "off". Nothing writes
one field of it from code (the inverse Singles trap), only this form does.

The switch is refused until the CPA's confirmation (who and when) is recorded (who, when and what): turning it on settles
that progress invoices carry no sales tax, WI-036's open question. It may be ticked before the
account is picked: certifying then says no invoice was made and
why, and the application still certifies. An account that is picked must be usable, though, so a
mistake shows here rather than at the first certify.
"""

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext_enhancements.estimating import invoicing


class ProgressBillingSettings(Document):
	def validate(self):
		if self.progress_billing_enabled:
			problem = invoicing.cpa_problem(self.cpa_confirmed_by, self.cpa_confirmed_on, self.cpa_note)
			if problem:
				frappe.throw(problem, title=_("Progress billing cannot be turned on yet"))
		if self.retainage_receivable_account:
			problem = invoicing.account_problem(self.retainage_receivable_account, None)
			if problem:
				frappe.throw(problem, title=_("Retainage Receivable account"))
		elif self.progress_billing_enabled:
			frappe.msgprint(
				_(
					"Progress billing is on but no Retainage Receivable account is picked, so certifying will not "
					"make invoices until one is."
				),
				indicator="orange",
			)
