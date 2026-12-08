/**
 * Google Drive files preview in the form sidebar's attachment pane (v1.888.0).
 *
 * Targets: frappe.ui.form.Attachments.show_attachment_preview (frappe/public/js/frappe/form/sidebar/
 * attachments.js, read at v16.61.0, the tag prod runs). Loaded via: erpnext_enhancements.bundle.js
 * (global), imported AFTER attachment_preview_nav.js so it wraps that module's wrapper.
 *
 * A File whose file_url is a Drive link carries no bytes in ERPNext: the hourly shadow sync makes one
 * for every file it finds in a linked Drive folder (16,684 on Projects alone, 2026-12-08), and the
 * Project form's Add Project Files button makes one for every upload. Frappe chooses the preview by
 * the file NAME (get_preview_type: a ".jpg" is an image, a ".pdf" a PDF), so it drew such a file as
 * `<img src="https://drive.google.com/file/d/<id>/view">`, which is a web page, not a picture: a
 * broken image. A PDF's iframe fared no better, because Drive refuses to be framed at /view.
 *
 * Drive's own embeddable previewer is the same address ending in /preview. It draws photos, PDFs,
 * videos (streamed by Google, so a 200 MB clip never passes through ERPNext), HEIC, Office files
 * and Google Docs, for anyone whose Google account can open the file. So for a Drive link this calls
 * the pane with that address and a file_type of "pdf", which is what makes Frappe draw an iframe
 * (get_preview_type checks file_type first). The pane's open-in-new-tab link then opens the same
 * preview full size. Everything else is passed through untouched.
 *
 * Limits worth knowing: the viewer must be signed in to a Google account that can open the file (a
 * Shared Drive member). Safari blocks third-party cookies by default, so on an iPhone the frame can
 * ask to sign in even when the person is; the new-tab link, a first-party visit to Drive, still
 * works there. A Drive folder (a "… (folder)" shadow) is left as Frappe draws it, with its Open
 * button.
 *
 * Installed once on the prototype (a marker guards a second evaluation), and only when the method
 * exists, so another frappe is left alone. The rewrite itself is drive_preview_url, kept on
 * frappe.ui.form.Attachments.drive_preview_url for scripts/test_drive_attachment_preview.mjs.
 */
(function () {
	const FILE_PATH = /^https:\/\/drive\.google\.com\/file\/d\/([A-Za-z0-9_-]+)/;
	const OPEN_PATH = /^https:\/\/drive\.google\.com\/(?:open|uc)\?(?:.*&)?id=([A-Za-z0-9_-]+)/;
	const DOCS_PATH = /^https:\/\/docs\.google\.com\/(document|spreadsheets|presentation|drawings)\/d\/([A-Za-z0-9_-]+)/;

	/** The embeddable preview address for a Drive or Google Docs file link, else null. */
	function drive_preview_url(file_url) {
		const url = String(file_url || "").trim();
		let match = FILE_PATH.exec(url) || OPEN_PATH.exec(url);
		if (match) return `https://drive.google.com/file/d/${match[1]}/preview`;
		match = DOCS_PATH.exec(url);
		if (match) return `https://docs.google.com/${match[1]}/d/${match[2]}/preview`;
		return null;
	}

	if (typeof frappe === "undefined" || !frappe.ui || !frappe.ui.form) return;
	const Attachments = frappe.ui.form.Attachments;
	if (typeof Attachments !== "function" || !Attachments.prototype) return;
	Attachments.drive_preview_url = drive_preview_url;
	const proto = Attachments.prototype;
	if (proto.__ee_drive_preview || typeof proto.show_attachment_preview !== "function") return;
	proto.__ee_drive_preview = true;

	const previous_show = proto.show_attachment_preview;
	proto.show_attachment_preview = function (attachment, file_url) {
		const preview = drive_preview_url(file_url || (attachment && attachment.file_url));
		if (!preview || !attachment) return previous_show.apply(this, arguments);
		// A copy, so the File in docinfo keeps its own file_type. The name is kept, which is what
		// attachment_preview_nav finds the current file by.
		return previous_show.call(this, Object.assign({}, attachment, { file_type: "pdf" }), preview);
	};
})();
