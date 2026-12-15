# Copyright (c) 2026, Sapphire Fountains and contributors
# For license information, please see license.txt

"""Payroll Hours Line: one employee's row of a Payroll Hours Period, and of the payroll
company's file. The parent fills, refreshes and checks the lines
(``payroll_hours_period.py``); a line has no behaviour of its own."""

from frappe.model.document import Document


class PayrollHoursLine(Document):
	pass
