/**
 * "Open Drive Folder" button for documents linked to a Google Drive folder.
 *
 * Targets: Project, Customer and Opportunity forms (the doctypes whose
 *   `custom_drive_folder_id` is set by google_drive.drive_utils
 *   provisioning or the settings-page backfill).
 * Loaded via: hooks.py `doctype_js` for each of those doctypes.
 *
 * The folder ID field itself stays hidden; this renders the human affordance.
 *
 * A folder ID outlives the folder. Delete or move one in Drive and the ID sits
 * here pointing at nothing, so the button hands the user a bare Google 404 that
 * reads like ERPNext is broken — PRJ-00706 and PRJ-00695 were both in that state.
 * `custom_drive_folder_missing`, set by the daily reconcile in
 * `google_drive.drive_sync`, is the form's only cheap way to know: probing Drive
 * on click would cost a network round-trip before every open.
 */
(function () {
	// Toolbar placement per doctype: under View on all three (v1.876.0). Until then Customer
	// and Opportunity kept it top-level, because a group there would have held only this
	// button. The operations manager asked for at most two buttons in a form's page head (2026-12-03), and
	// those two toolbars had four and five. Customer has ERPNext's own View group
	// (Accounts Receivable, Accounting Ledger); on Opportunity it joins the Estimates entry.
	// Past two items, form_toolbar.js folds the rest anyway.
	const DOCTYPE_GROUPS = {
		Project: "View",
		Customer: "View",
		Opportunity: "View",
	};
	Object.entries(DOCTYPE_GROUPS).forEach(([doctype, group]) => {
		frappe.ui.form.on(doctype, {
			refresh(frm) {
				const folder_id = frm.doc.custom_drive_folder_id;
				if (!folder_id || frm.is_new()) return;
				// What the button does lives in record_actions.js since v1.686.0
				// (erpnext_enhancements.record_actions), shared with the guided page's
				// Actions menu. A tab still holding the bundle from before then has no
				// record_actions: no button until it reloads, rather than one that throws.
				const actions = window.erpnext_enhancements && erpnext_enhancements.record_actions;
				if (!actions) return;
				// Still a button rather than nothing: the link being dead is
				// information the person wants, and silently hiding it just makes
				// them hunt for a button that used to be there.
				const missing = !!frm.doc.custom_drive_folder_missing;
				frm.add_custom_button(
					missing ? __("Drive Folder Missing") : __("Open Drive Folder"),
					() => actions.open_drive_folder(folder_id, missing),
					__(group)
				);
			},
		});
	});
})();
