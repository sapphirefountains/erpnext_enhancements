// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// Supplier Delivery Turnaround (v1.936.0, ER-2026-1368785). Every filter is optional; the server
// builds its conditions from the ones that hold a value. The dates filter on Last Received, and
// open on the last 12 months, the same window as the hint on the Purchase Order.
frappe.query_reports["Supplier Delivery Turnaround"] = {
	filters: [
		{
			fieldname: "from_date",
			label: __("Received From"),
			fieldtype: "Date",
			default: frappe.datetime.add_months(frappe.datetime.get_today(), -12),
		},
		{
			fieldname: "to_date",
			label: __("To"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
		},
		{ fieldname: "supplier", label: __("Supplier"), fieldtype: "Link", options: "Supplier" },
		{ fieldname: "project", label: __("Project"), fieldtype: "Link", options: "Project" },
	],
	formatter(value, row, column, data, default_formatter) {
		const text = default_formatter(value, row, column, data);
		if (!data) return text;
		// Late against the supplier's own promise is the figure worth a color: a week or more late
		// is red, on time or early is green. Required By is our date, so it stays plain.
		if (column.fieldname === "average_late_vs_expected" && value !== null && value !== undefined) {
			if (value >= 7) return `<span style="color: var(--red-600); font-weight: 600;">${text}</span>`;
			if (value <= 0) return `<span style="color: var(--green-600);">${text}</span>`;
		}
		return text;
	},
};
