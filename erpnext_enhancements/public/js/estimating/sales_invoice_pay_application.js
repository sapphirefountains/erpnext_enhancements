// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/*
 * Estimating B8: canceling a Sales Invoice that a certified Pay Application made. The server lets the cancel
 * through (invoicing.allow_cancel_with_pay_application); this keeps the Desk's Cancel All dialog from listing
 * the application as something to cancel first, the way ERPNext lists its own exceptions. ERPNext sets
 * ignore_doctypes_on_cancel_all in its onload; refresh runs after it, so the entry is added, never replaced.
 */

frappe.ui.form.on("Sales Invoice", {
	refresh(frm) {
		const ignored = frm.ignore_doctypes_on_cancel_all || [];
		if (!ignored.includes("Pay Application")) {
			frm.ignore_doctypes_on_cancel_all = [...ignored, "Pay Application"];
		}
	},
});
