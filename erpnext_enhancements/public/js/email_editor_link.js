// Email editor (v1.926.0): "Edit in the email editor" on the Email Template and Newsletter forms, which
// opens the template in the email-editor Desk page (marketing/page/email_editor). Loaded as doctype_js for
// both DocTypes; the guard registers the two handlers once, whichever form loads it first.
//
// frappe joins every app's doctype_js for a DocType into one script, so nothing here is top level.
(function () {
	if (window.__eed_form_link) return;
	window.__eed_form_link = true;

	function add_button(frm) {
		if (frm.is_new()) return;
		const kind = frm.doctype === "Newsletter" ? "campaign" : "template";
		frm.add_custom_button(__("Edit in the email editor"), () => frappe.set_route("email-editor", kind, frm.doc.name));
	}

	frappe.ui.form.on("Email Template", { refresh: add_button });
	frappe.ui.form.on("Newsletter", { refresh: add_button });
})();
