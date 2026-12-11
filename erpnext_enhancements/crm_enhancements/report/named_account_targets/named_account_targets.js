// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

frappe.query_reports["Named Account Targets"] = {
	filters: [
		{
			// The choices are named_account_targets.py SIZE_CHOICES; the report ignores any other value.
			fieldname: "business_size",
			label: __("Business Size"),
			fieldtype: "Select",
			options: ["", "Large", "Medium", "Small", "Large or Medium", "Not sized"].join("\n"),
		},
		{
			// Account Status Prospect or Lead, or the Prospect box.
			fieldname: "prospects_only",
			label: __("Prospects only"),
			fieldtype: "Check",
			default: 0,
		},
		{
			fieldname: "sort_by",
			label: __("Sort"),
			fieldtype: "Select",
			options: ["Largest first", "Oldest activity first"].join("\n"),
			default: "Largest first",
		},
		{ fieldname: "industry", label: __("Industry"), fieldtype: "Link", options: "Industry Type" },
		{ fieldname: "territory", label: __("Territory"), fieldtype: "Link", options: "Territory" },
		{
			fieldname: "customer_type",
			label: __("Customer Type"),
			fieldtype: "Select",
			options: ["", "Commercial", "Company", "Residential", "Individual", "Partnership"].join("\n"),
		},
		{
			fieldname: "custom_account_status",
			label: __("Account Status"),
			fieldtype: "Select",
			options: ["", "Lead", "Prospect", "Client", "Champion", "Vendor", "Competitor", "Advocate"].join("\n"),
		},
		{
			// PLURAL doctype = the master list. See crm_enhancements/README.md.
			fieldname: "value_stream",
			label: __("Value Stream"),
			fieldtype: "Link",
			options: "Value Streams",
		},
		{ fieldname: "customer_group", label: __("Customer Group"), fieldtype: "Link", options: "Customer Group" },
		{
			fieldname: "no_recent_activity_days",
			label: __("No activity in the last N days"),
			fieldtype: "Int",
			default: 0,
		},
	],

	formatter(value, row, column, data, default_formatter) {
		// The account, its phone, its value streams and the last activity: the report face
		// (form kit P3.3, public/js/report_face/).
		const face = window.erpnext_enhancements?.report_face;
		return face?.format
			? face.format(value, row, column, data, default_formatter)
			: default_formatter(value, row, column, data);
	},
};
