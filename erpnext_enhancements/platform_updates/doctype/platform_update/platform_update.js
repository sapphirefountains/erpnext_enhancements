// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// Platform Update: the three decisions a person makes about a release pair. Each goes through
// platform_updates.api (POST, System Manager only) and only changes the record's status; the next
// scheduled run of the automatic update acts on it.

const PLATFORM_UPDATES_API = "erpnext_enhancements.platform_updates.api.";

const PLATFORM_UPDATE_TONES = {
	"Waiting for Approval": "orange",
	Approved: "blue",
	Queued: "blue",
	Running: "yellow",
	Succeeded: "green",
	Failed: "red",
	Skipped: "gray",
	"Dry Run": "gray",
};

frappe.ui.form.on("Platform Update", {
	refresh(frm) {
		const doc = frm.doc;
		frm.disable_save();
		frm.page.set_indicator(__(doc.status), PLATFORM_UPDATE_TONES[doc.status] || "blue");

		if (["Waiting for Approval", "Queued", "Dry Run"].includes(doc.status)) {
			frm.add_custom_button(__("Approve"), () =>
				decide(
					frm,
					"approve",
					__(
						"Install this release at the next scheduled run? It goes to production even if it is flagged, and untested when the test VM is not running."
					)
				)
			);
		}
		if (["Failed", "Running"].includes(doc.status)) {
			frm.add_custom_button(__("Retry"), () =>
				decide(
					frm,
					"retry",
					__(
						"Try this release again at the next scheduled run? Read the build log and fix the cause first. If production's code is ahead of its database, the run installs the same tags again to finish the migrate. When the test VM is down, it waits for Approve."
					)
				)
			);
		}
		if (!["Succeeded", "Skipped"].includes(doc.status)) {
			frm.add_custom_button(__("Skip This Release"), () =>
				decide(
					frm,
					"skip",
					__(
						"Never install this release automatically? A newer release gets its own record."
					)
				), __("Actions")
			);
		}
		if (doc.build_url && doc.build_url.startsWith("https://console.cloud.google.com/")) {
			frm.add_custom_button(__("Build Log"), () => window.open(doc.build_url, "_blank", "noopener"), __("View"));
		}

		if (doc.status === "Waiting for Approval" && doc.hold_reason) {
			frm.set_intro(frappe.utils.escape_html(doc.hold_reason), "orange");
		} else if (doc.status === "Failed" && doc.result) {
			frm.set_intro(frappe.utils.escape_html(doc.result), "red");
		}
	},
});

function decide(frm, method, question) {
	frappe.confirm(question, () =>
		frappe.call({
			method: PLATFORM_UPDATES_API + method,
			args: { name: frm.doc.name },
			freeze: true,
			callback(r) {
				if (r.exc) return;
				frm.reload_doc();
			},
		})
	);
}
