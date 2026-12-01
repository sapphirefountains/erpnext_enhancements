// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/**
 * WIP Schedule (percent-complete accounting): cost-to-cost percent complete, earned revenue and
 * over/under billing per contracted job, as of a date, with a coverage line above the rows.
 *
 * "Build Month-End Entry" drafts the period's over/under-billing Journal Entry and its reversal. The
 * server refuses it, with every reason, while WIP Accounting Settings is off, before the CPA's
 * confirmation is recorded, or while an account is unset; the button only asks.
 */
frappe.query_reports["WIP Schedule"] = {
	filters: [
		{ fieldname: "as_of", label: __("As Of"), fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company" },
		{ fieldname: "project", label: __("Project"), fieldtype: "Link", options: "Project" },
	],
	onload(report) {
		if (!frappe.user.has_role(["Accounts Manager", "System Manager"])) return;
		report.page.add_inner_button(__("Build Month-End Entry"), () => {
			const as_of = report.get_filter_value("as_of") || frappe.datetime.get_today();
			// The month that ended most recently on or before "As Of": the last day of the previous month
			// unless "As Of" is itself a month's last day.
			// The helpers return moment's default format ("YYYY-MM-DD" or ISO), so only the date part is
			// read. frappe.datetime.month_end() takes no date at v16.61, hence the next-day test.
			const is_month_end = frappe.datetime.add_days(as_of, 1).slice(8, 10) === "01";
			const first = `${as_of.slice(0, 7)}-01`;
			const period = (is_month_end ? first : frappe.datetime.add_months(first, -1)).slice(0, 7);
			frappe.prompt(
				[
					{
						fieldname: "period",
						label: __("Month (YYYY-MM)"),
						fieldtype: "Data",
						default: period,
						reqd: 1,
						description: __("A draft entry dated the month's last day, and its reversal dated the next day. Both need review and submitting."),
					},
				],
				(values) => {
					frappe.call({
						method: "erpnext_enhancements.estimating.wip_schedule.build_month_end_entry",
						type: "POST",
						args: { period: values.period },
						freeze: true,
						callback(r) {
							const out = r.message;
							if (!out) return;
							const skipped = (out.skipped || [])
								.map((s) => `${frappe.utils.escape_html(s.project)}: ${frappe.utils.escape_html(s.reason)}`)
								.join("<br>");
							frappe.msgprint({
								title: __("Draft WIP entries made"),
								indicator: "green",
								message:
									`${__("Entry")}: ${frappe.utils.get_form_link("Journal Entry", out.entry, true)} (${out.posting_date})<br>` +
									`${__("Reversal")}: ${frappe.utils.get_form_link("Journal Entry", out.reversal, true)} (${out.reversal_date})<br>` +
									`${__("Jobs")}: ${out.jobs}` +
									(skipped ? `<br><br>${__("Left out")}:<br>${skipped}` : ""),
							});
						},
					});
				},
				__("Build Month-End WIP Entry"),
				__("Build Drafts")
			);
		});
	},
};
