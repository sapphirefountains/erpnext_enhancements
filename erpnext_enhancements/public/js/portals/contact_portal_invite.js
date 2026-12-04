// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt
//
// "Invite to customer portal" / "Invite to supplier portal" / "Invite to portal" on a Contact
// (portals steps C1 and S1, the operations manager's pick 2026-12-01).
//
// The server decides everything (portals/invite.py): whether invitations are open, who may press
// it for a customer's or a supplier's contact, and every reason to refuse. This only asks first and
// says what will happen: which email gets the invitation, and which customers' and suppliers'
// records the account will show, because a contact linked to two of them sees both.

frappe.ui.form.on("Contact", {
	refresh(frm) {
		frm.trigger("ee_portal_invite_button");
	},

	ee_portal_invite_button(frm) {
		if (frm.is_new()) return;
		// Everyone the server lets invite somebody; it still refuses a Sales Manager for a supplier's
		// contact and a Purchase Manager for a customer's, and says why.
		if (!frappe.user.has_role(["System Manager", "Sales Manager", "Purchase Manager", "Accounts Manager"])) return;
		const links = frm.doc.links || [];
		const customer = links.some((l) => l.link_doctype === "Customer");
		const supplier = links.some((l) => l.link_doctype === "Supplier");
		if (!customer && !supplier) return;

		let label = __("Invite to customer portal");
		if (customer && supplier) label = __("Invite to portal");
		else if (supplier) label = __("Invite to supplier portal");
		frm.add_custom_button(label, () => frm.trigger("ee_portal_invite"), __("Portal"));
	},

	ee_portal_invite(frm) {
		frappe
			.call({
				method: "erpnext_enhancements.portals.invite.invite_preview",
				type: "GET",
				args: { contact: frm.doc.name },
			})
			.then((r) => {
				const preview = (r && r.message) || {};
				if (!preview.ok) {
					frappe.msgprint({
						title: __("Can't invite yet"),
						message: frappe.utils.escape_html(preview.problem || __("This contact can't be invited.")),
						indicator: "orange",
					});
					return;
				}
				const list = (names) => (names || []).map((n) => frappe.utils.escape_html(n)).join(", ");
				const parts = [];
				if ((preview.customers || []).length) {
					parts.push(
						__("the invoices, orders, maintenance visits and rentals of: {0}", [list(preview.customers)])
					);
				}
				if ((preview.suppliers || []).length) {
					parts.push(__("the requests for quotation sent to: {0}", [list(preview.suppliers)]));
				}
				const question = __("Email {0} an invitation to the portal? They will see {1}.", [
					frappe.utils.escape_html(preview.email),
					parts.join("; "),
				]);
				frappe.confirm(question, () => frm.trigger("ee_portal_invite_send"));
			});
	},

	ee_portal_invite_send(frm) {
		frappe.dom.freeze(__("Inviting…"));
		frappe
			.call({
				method: "erpnext_enhancements.portals.invite.invite_contact",
				args: { contact: frm.doc.name },
			})
			.then((r) => {
				frappe.dom.unfreeze();
				const result = (r && r.message) || {};
				frm.reload_doc();
				frappe.show_alert({
					message: __("Invitation emailed to {0}.", [frappe.utils.escape_html(result.email || "")]),
					indicator: "green",
				});
			})
			.catch(() => frappe.dom.unfreeze());
	},
});
