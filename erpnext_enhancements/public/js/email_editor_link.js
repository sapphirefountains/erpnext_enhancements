// Email editor (v1.933.0): "Edit in the email editor" on the Email Template and Newsletter forms, which
// opens the template in the email-editor Desk page (marketing/page/email_editor). Loaded as doctype_js for
// both DocTypes; the guard registers the two handlers once, whichever form loads it first.
//
// frappe joins every app's doctype_js for a DocType into one script, so nothing here is top level.
//
// Shown only to someone who can change this record (v1.933.0 review). The page itself is open to every
// Desk user and opens a record they cannot change read-only, saying why, so for a reader the button only
// led to a page they could not use. Saving there is checked against the same permission
// (api/email_editor.py), so this is about the toolbar, not about access.
(function () {
	if (window.__eed_form_link) return;
	window.__eed_form_link = true;

	function add_button(frm) {
		if (frm.is_new()) return;
		if (!(typeof frm.has_perm === "function" && frm.has_perm("write"))) return;
		const kind = frm.doctype === "Newsletter" ? "campaign" : "template";
		frm.add_custom_button(__("Edit in the email editor"), () => frappe.set_route("email-editor", kind, frm.doc.name));
	}

	frappe.ui.form.on("Email Template", { refresh: add_button });
	frappe.ui.form.on("Newsletter", { refresh: add_button });
})();
