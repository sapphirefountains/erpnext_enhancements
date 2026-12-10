// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/**
 * Estimate Budget by Activity (Fountain Cost Codes, choice C1-B): pick an estimate to see its lines by
 * activity and cost type, with the phases they sit in alongside. The budget side of job cost.
 */
frappe.query_reports["Estimate Budget by Activity"] = {
	filters: [{ fieldname: "estimate", label: __("Estimate"), fieldtype: "Link", options: "Estimate", reqd: 1 }],
};
