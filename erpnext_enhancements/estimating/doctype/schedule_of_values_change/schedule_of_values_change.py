# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Schedule of Values Change: one approved change in a schedule's history. Derived by the parent
(``ScheduleofValues.apply_change_orders``); no logic of its own."""

from frappe.model.document import Document


class ScheduleofValuesChange(Document):
	pass
