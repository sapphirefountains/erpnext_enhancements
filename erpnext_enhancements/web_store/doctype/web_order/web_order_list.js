// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

frappe.listview_settings["Web Order"] = {
	add_fields: ["status"],
	get_indicator(doc) {
		const tones = {
			Done: "green",
			Ignored: "gray",
			"Needs Review": "orange",
			Error: "red",
			"Waiting for Payment": "yellow",
		};
		return [__(doc.status), tones[doc.status] || "blue", "status,=," + doc.status];
	},
};
