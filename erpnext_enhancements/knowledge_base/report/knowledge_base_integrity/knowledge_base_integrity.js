// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// What only a write past the knowledge base's own code can break (WI-080 PR 4). Every run checks
// everything, and a healthy site returns no problem rows. The checks are in
// knowledge_base/reporting.py; no row ever quotes an article's or a draft's text.
//
// 2026-12-09: a KB Approver may publish their own draft, one they created or asked an AI to draft,
// so an article approved by its live version's owner or AI requester is not a problem. With Show
// Self-Approved ticked each one is listed after the problems, for information
// (reporting.self_approved_notes). It is unticked by default, so an Auto Email Report saved from
// this dialog sends problems only, and an "only if there is any data" one stays silent until
// something is broken.
frappe.query_reports["Knowledge Base Integrity"] = {
	filters: [
		{
			fieldname: "show_self_approved",
			label: __("Show Self-Approved"),
			fieldtype: "Check",
			default: 0,
		},
	],
};
