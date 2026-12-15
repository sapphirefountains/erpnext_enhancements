// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt
//
// The payroll company's file is the CSV a Payroll Hours Period downloads, not anything on
// this report (v1.922.0). "Open Payroll Hours Period" goes to the period these filters
// show, or starts it; "Download Internal Workbook" gives the Internal Costing and Waiting
// for Approval sheets, which are never sent to the firm.

function ee_payroll_report_period_start(report) {
	const from_date = report.get_values().from_date;
	if (from_date) return from_date;
	// Left blank, the server shows the PREVIOUS semi-monthly period: the one being paid.
	const [y, m, d] = frappe.datetime.get_today().split("-").map(Number);
	const month = `${y}-${String(m).padStart(2, "0")}`;
	if (d > 15) return `${month}-01`;
	return frappe.datetime.add_months(`${month}-01`, -1).slice(0, 8) + "16";
}

frappe.query_reports["Payroll Hours Export"] = {
	filters: [
		{
			// Left blank, the server defaults to the PREVIOUS semi-monthly period —
			// the one actually being submitted. Defaulting to the current, still-open
			// period would hand somebody a half-finished file.
			fieldname: "from_date",
			label: __("Period From"),
			fieldtype: "Date",
		},
		{
			fieldname: "to_date",
			label: __("Period To"),
			fieldtype: "Date",
		},
		{
			fieldname: "include_projects",
			label: __("Break down by project"),
			fieldtype: "Check",
			default: 0,
		},
	],

	onload(report) {
		report.page.add_inner_button(__("Open Payroll Hours Period"), async () => {
			const from_date = ee_payroll_report_period_start(report);
			const day = Number(from_date.slice(8, 10));
			if (day !== 1 && day !== 16) {
				frappe.msgprint(__("A payroll period starts on the 1st or the 16th. Set Period From to one of those."));
				return;
			}
			const r = await frappe.db.get_value("Payroll Hours Period", { from_date }, "name");
			const name = r && r.message && r.message.name;
			if (name) {
				frappe.set_route("Form", "Payroll Hours Period", name);
			} else {
				frappe.new_doc("Payroll Hours Period", { from_date });
			}
		});

		report.page.add_inner_button(__("Download Internal Workbook"), () => {
			const filters = report.get_values();
			const params = new URLSearchParams({
				from_date: filters.from_date || "",
				to_date: filters.to_date || "",
			});
			window.open(
				"/api/method/erpnext_enhancements.workforce.payroll_export.download_payroll_workbook?" +
					params.toString()
			);
		});
	},

	formatter(value, row, column, data, default_formatter) {
		const formatted = default_formatter(value, row, column, data);
		// An employee with no payroll number stops the payroll file being written.
		if (column.fieldname === "emp_num" && data && data.employee && !data.emp_num) {
			return `<span style="color: var(--red-500); font-weight: 600;">${__("not set")}</span>`;
		}
		return formatted;
	},
};
