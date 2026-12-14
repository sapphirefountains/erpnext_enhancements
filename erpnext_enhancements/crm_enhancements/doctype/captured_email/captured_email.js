// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// Captured Email: a "Move" button that re-attaches the email to another open Opportunity or Project
// of the same Account, or back to the Account alone. The server checks who may move it and where.
frappe.ui.form.on("Captured Email", {
	refresh(frm) {
		if (frm.is_new() || !frm.doc.communication) return;
		frm.add_custom_button(__("Open Email"), () => frappe.set_route("Form", "Communication", frm.doc.communication));
		if (frm.doc.captured_by !== frappe.session.user && !frappe.user.has_role("System Manager")) return;
		frm.add_custom_button(__("Move"), () => move_dialog(frm));
	},
});

function move_dialog(frm) {
	frappe.call({
		method: "erpnext_enhancements.api.email_capture.list_move_targets",
		args: { captured_email: frm.doc.name },
	}).then((r) => {
		const choices = (r && r.message) || [];
		const options = [{ value: "", label: __("The Account only") }].concat(
			choices.map((c) => ({
				value: `${c.doctype}::${c.name}`,
				label: `${__(c.doctype)} ${c.name}: ${c.title || ""} (${__(c.status)})`,
			}))
		);
		const current = frm.doc.target_name ? `${frm.doc.target_doctype}::${frm.doc.target_name}` : "";
		const d = new frappe.ui.Dialog({
			title: __("Move this email"),
			fields: [
				{
					fieldname: "target",
					fieldtype: "Select",
					label: __("Log it to"),
					options: options,
					default: current,
				},
			],
			primary_action_label: __("Move"),
			primary_action(values) {
				d.get_primary_btn().prop("disabled", true);
				const [doctype, name] = (values.target || "").split("::");
				frappe.call({
					method: "erpnext_enhancements.api.email_capture.move_captured",
					args: {
						captured_email: frm.doc.name,
						target_doctype: doctype || "",
						target_name: name || "",
					},
					freeze: true,
					callback() {
						d.hide();
						frm.reload_doc();
					},
					always() {
						d.get_primary_btn().prop("disabled", false);
					},
				});
			},
		});
		d.show();
	});
}
