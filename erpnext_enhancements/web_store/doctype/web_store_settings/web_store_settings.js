// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

frappe.ui.form.on("Web Store Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Test Connection"), () => {
			frappe.call({
				method: "erpnext_enhancements.web_store.api.test_connection",
				freeze: true,
				freeze_message: __("Asking the store…"),
				callback(r) {
					const out = r.message || {};
					if (out.ok) {
						frappe.msgprint({
							title: __("Connected"),
							indicator: "green",
							message: __("{0} answered. Newest order: {1}.", [
								frappe.utils.escape_html(out.store || ""),
								frappe.utils.escape_html(out.newest_order || __("none yet")),
							]),
						});
					} else {
						frappe.msgprint({
							title: __("Not connected"),
							indicator: "red",
							message: frappe.utils.escape_html(out.message || __("The store did not answer.")),
						});
					}
				},
			});
		});
	},
});
