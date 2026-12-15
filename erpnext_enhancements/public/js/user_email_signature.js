// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/*
 * v1.923.0 -- the house email signature (email_library.py, option S1 of docs/email-templates-plan.md).
 *
 * An "Email signature" button on a person's own User form (My Settings). It draws the signature from
 * their User and Employee records, lets them fill what is missing (on 2026-12-15 only 3 of 15 staff
 * with a login had a cell number on record), and then either copies it for Gmail's signature box or
 * saves it as their ERPNext email_signature, which the Desk composer adds under what they write.
 *
 * The server draws the HTML every time, from the typed values, through the design system's
 * `signature` macro: this file never builds signature markup, and the save endpoint never accepts
 * HTML from the browser. Nothing here is saved on the User or Employee record except, on "Use in
 * ERPNext", the email_signature field.
 *
 * Wrapped in an IIFE with no top-level const: doctype_js concatenates every app's User script into
 * one string, and a second top-level declaration of the same name would be a SyntaxError that takes
 * the whole form's script down with it (the note above the doctype_js entries in hooks.py).
 */

(function () {
	const METHOD = "erpnext_enhancements.email_library.";
	const GMAIL_SETTINGS = "https://mail.google.com/mail/u/0/#settings/general";

	function values(dialog) {
		const v = dialog.get_values(true) || {};
		return { name: v.name || "", title: v.title || "", mobile: v.mobile || "", office: v.office || "" };
	}

	function show_preview(dialog, html) {
		dialog.ee_signature = dialog.ee_signature || {};
		dialog.ee_signature.html = html || "";
		const $box = $('<div class="ee-signature-preview">');
		$box.css({ padding: "12px 14px", border: "1px solid var(--border-color)", "border-radius": "6px", background: "#fff" });
		// Server-drawn: every value in it went through the macro's escaping.
		$box.html(html || `<span class="text-muted">${__("Nothing to show yet.")}</span>`);
		dialog.fields_dict.preview.$wrapper.empty().append($box);
	}

	function redraw(dialog) {
		const seq = (dialog.ee_seq = (dialog.ee_seq || 0) + 1);
		return frappe.xcall(METHOD + "draw_signature", values(dialog)).then((r) => {
			if (seq !== dialog.ee_seq) return; // a later keystroke already asked again
			dialog.ee_signature.text = r.text || "";
			show_preview(dialog, r.html);
		});
	}

	async function copy_rich(dialog) {
		const html = (dialog.ee_signature && dialog.ee_signature.html) || "";
		const text = (dialog.ee_signature && dialog.ee_signature.text) || "";
		if (!html) return false;
		if (navigator.clipboard && window.ClipboardItem) {
			try {
				await navigator.clipboard.write([
					new ClipboardItem({
						"text/html": new Blob([html], { type: "text/html" }),
						"text/plain": new Blob([text], { type: "text/plain" }),
					}),
				]);
				return true;
			} catch (e) {
				// Fall through to selecting the preview, which some browsers still allow.
			}
		}
		const node = dialog.fields_dict.preview.$wrapper.find(".ee-signature-preview")[0];
		if (!node) return false;
		const range = document.createRange();
		range.selectNodeContents(node);
		const selection = window.getSelection();
		selection.removeAllRanges();
		selection.addRange(range);
		let ok = false;
		try {
			ok = document.execCommand("copy");
		} catch (e) {
			ok = false;
		}
		selection.removeAllRanges();
		return ok;
	}

	function open_dialog(frm) {
		frappe.xcall(METHOD + "my_signature", {}, "GET").then((r) => {
			const details = (r && r.details) || {};
			const dialog = new frappe.ui.Dialog({
				title: __("Your email signature"),
				size: "large",
				fields: [
					{
						fieldtype: "HTML",
						fieldname: "intro",
						options: `<p class="text-muted small">${__(
							"Drawn from your user and employee records. Fill in anything missing; what you type here is used for this signature only and is not saved on those records."
						)}</p>`,
					},
					{ fieldtype: "Data", fieldname: "name", label: __("Name"), default: details.name },
					{ fieldtype: "Data", fieldname: "title", label: __("Title"), default: details.title },
					{ fieldtype: "Column Break" },
					{ fieldtype: "Data", fieldname: "mobile", label: __("Mobile"), default: details.mobile },
					{ fieldtype: "Data", fieldname: "office", label: __("Office phone"), default: details.office },
					{ fieldtype: "Section Break", label: __("Preview") },
					{ fieldtype: "HTML", fieldname: "preview" },
					{
						fieldtype: "HTML",
						fieldname: "how",
						options: `<p class="text-muted small">${__(
							"Copy for Gmail, then in Gmail open Settings, See all settings, General, Signature, paste it into your signature and save at the bottom of the page."
						)} <a href="${GMAIL_SETTINGS}" target="_blank" rel="noopener noreferrer">${__("Open Gmail settings")}</a></p>`,
					},
				],
				primary_action_label: __("Copy for Gmail"),
				primary_action: () => {
					copy_rich(dialog).then((ok) =>
						ok
							? frappe.show_alert({ message: __("Copied. Paste it into your Gmail signature."), indicator: "green" })
							: frappe.msgprint(__("Your browser did not allow copying. Select the preview, copy it, and paste it into Gmail."))
					);
				},
				secondary_action_label: __("Use in ERPNext"),
				secondary_action: () => {
					if (dialog.ee_saving) return; // a double click must not save twice
					dialog.ee_saving = true;
					frappe
						.xcall(METHOD + "use_signature_in_erpnext", values(dialog))
						.then(() => {
							frappe.show_alert({
								message: __("Saved. Emails you write in ERPNext carry it after you reload the page."),
								indicator: "green",
							});
							if (!frm.is_dirty()) frm.reload_doc();
						})
						.finally(() => {
							dialog.ee_saving = false;
						});
				},
			});
			const later = frappe.utils.debounce(() => redraw(dialog), 400);
			["name", "title", "mobile", "office"].forEach((fieldname) => {
				const field = dialog.fields_dict[fieldname];
				field.df.onchange = later;
				field.$input && field.$input.on("input", later);
			});
			dialog.ee_signature = { html: r.html || "", text: r.text || "" };
			show_preview(dialog, r.html);
			dialog.show();
		});
	}

	frappe.ui.form.on("User", {
		refresh(frm) {
			// Your own signature only, and only for a staff account: a portal user has no Desk composer
			// and no Gmail at the company. The server checks the same.
			if (frm.is_new() || frm.doc.name !== frappe.session.user) return;
			if (frm.doc.user_type && frm.doc.user_type !== "System User") return;
			frm.add_custom_button(__("Email signature"), () => open_dialog(frm));
		},
	});
})();
