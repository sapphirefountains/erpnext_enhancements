// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/*
 * Estimating B8: the Pay Application's Sales Invoice. Certifying makes a draft invoice when Progress Billing
 * Settings says so (estimating/invoicing.py); this adds View > Sales Invoice, and Create > Sales Invoice for
 * when it could not: progress billing was off at certify, the Retainage Receivable account was unset, or the
 * invoice has since been canceled or deleted. The server refuses a second live invoice, by name. Its own
 * file, registered in hooks.py doctype_js, so the form script and this stay separate pieces of work.
 */

frappe.ui.form.on("Pay Application", {
	refresh(frm) {
		if (frm.doc.docstatus !== 1) return;
		if (frm.doc.sales_invoice) {
			frm.add_custom_button(
				__("Sales Invoice"),
				() => frappe.set_route("Form", "Sales Invoice", frm.doc.sales_invoice),
				__("View")
			);
		}
		if (!frappe.model.can_create("Sales Invoice")) return;
		frm.add_custom_button(
			__("Sales Invoice"),
			() =>
				frappe.call({
					method: "erpnext_enhancements.estimating.invoicing.make_sales_invoice",
					args: { pay_application: frm.doc.name },
					freeze: true,
					freeze_message: __("Making the Sales Invoice"),
					callback: (r) => {
						if (!r.message) return;
						frm.reload_doc();
						frappe.show_alert({ message: __("Draft Sales Invoice {0} made", [r.message]), indicator: "green" });
					},
				}),
			__("Create")
		);
	},
});
