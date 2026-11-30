// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

frappe.listview_settings["Platform Update"] = {
	add_fields: ["status"],
	get_indicator(doc) {
		const tones = {
			"Waiting for Approval": "orange",
			Approved: "blue",
			Queued: "blue",
			Running: "yellow",
			Succeeded: "green",
			Failed: "red",
			Skipped: "gray",
			"Dry Run": "gray",
		};
		return [__(doc.status), tones[doc.status] || "blue", "status,=," + doc.status];
	},
};
