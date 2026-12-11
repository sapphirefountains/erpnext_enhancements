"""One-time migration patch (post_model_sync; listed in patches.txt). v1.905.0.

Seeds the two Industry Type values the account size tiers work needs and production lacks:

* **Landscape Architecture**: firms that design outdoor spaces and specify water features.
  They are not the existing "Landscaper" value, which is the crews that build and maintain
  grounds.
* **Hospitality**: hotels, resorts and casinos. The existing "Hotel" value (7 accounts and 7
  Opportunities on 2026-12-11) is folded into it later through reviewed cards, not here.

Choice C1 of the account size tiers proposal, approved by the operations manager on
2026-12-11: keep every Industry Type that already carries data under its current name, and
seed only what is missing. A rename would rewrite the industry on accounts in the same deploy,
and the QuickBooks cutover window (Dec 14-15) allows no Customer writes.

Industry Type is ``autoname: field:industry`` with one required, unique Data field, so the
record's name is its ``industry``. Insert-only: an existing value of either name is left alone,
whatever its case or whoever made it. Each insert is wrapped, so a failure logs one Error Log
row and the migrate goes on. Safe twice.
"""

import frappe

#: The values this patch creates, if absent. Closed: nothing else is ever written.
NEW_INDUSTRY_TYPES = ("Landscape Architecture", "Hospitality")


def execute():
	if not frappe.db.exists("DocType", "Industry Type"):
		return
	for value in NEW_INDUSTRY_TYPES:
		_ensure(value)


def _ensure(value):
	if frappe.db.exists("Industry Type", value):
		return
	try:
		frappe.get_doc({"doctype": "Industry Type", "industry": value}).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# Created between the check and the insert, or present under another case: either way
		# the value exists, which is all this patch wants.
		return
	except Exception:
		frappe.log_error(
			title=f"seed_account_industry_types: could not create Industry Type {value}",
			message=frappe.get_traceback(),
		)
