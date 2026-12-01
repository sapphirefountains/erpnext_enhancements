// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt
//
// "Invite to customer portal" on a Contact (portals step 1, Nik's pick 2026-12-01).
//
// The server decides everything (portals/invite.py): whether invitations are open, who may press
// it, and every reason to refuse. This only asks first and says what will happen: which email gets
// the invitation, and which customers' records the account will show, because a contact linked to
// two customers sees both.

frappe.ui.form.on("Contact", {
	refresh(frm) {
		frm.trigger("ee_portal_invite_button");
	},

	ee_portal_invite_button(frm) {
		if (frm.is_new()) return;
		// The same three roles the server allows; hiding it from everyone else keeps the form from
		// offering an action that will refuse.
		if (!frappe.user.has_role(["System Manager", "Sales Manager", "Accounts Manager"])) return;
		const linked = (frm.doc.links || []).some((l) => l.link_doctype === "Customer");
		if (!linked) return;

		frm.add_custom_button(
			__("Invite to customer portal"),
			() => frm.trigger("ee_portal_invite"),
			__("Portal")
		);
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
				const customers = (preview.customers || []).map((c) => frappe.utils.escape_html(c)).join(", ");
				const question = __(
					"Email {0} an invitation to the customer portal? They will see the invoices, orders, maintenance visits and rentals of: {1}.",
					[frappe.utils.escape_html(preview.email), customers]
				);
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
