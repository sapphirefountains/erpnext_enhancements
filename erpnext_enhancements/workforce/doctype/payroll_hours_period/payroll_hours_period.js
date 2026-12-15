// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt
//
// Payroll Hours Period form (v1.922.0): the review block, "Refresh from Records" and
// "Download Payroll File".
//
// The download is a POST (workforce/doctype/payroll_hours_period: export_csv), because it
// records who downloaded the file and when. The server returns the file's text and this
// script saves it as a file; a Blob of a JS string is UTF-8, and the CRLF line ends the
// payroll company needs survive it unchanged.
//
// Typing over an hours or stipend figure ticks the line's "Keep Typed Hours", so a later
// refresh leaves the correction alone. Only a change the person makes fires the event:
// a reload from the server replaces the lines without firing it. The server ticks the same
// box on save (mark_typed_lines) for a change that never passed through this form.

const EE_PAYROLL_METHOD = "erpnext_enhancements.workforce.doctype.payroll_hours_period.payroll_hours_period";

// The figures a refresh would otherwise rewrite (COMPUTED_FIELDS on the server).
const EE_PAYROLL_COMPUTED = ["regular_hours", "overtime_hours", "pto_hours", "holiday_hours", "healthcare_stipend"];

function ee_payroll_previous_period_start() {
	// The period before today's: the one being paid.
	const [y, m, d] = frappe.datetime.get_today().split("-").map(Number);
	const month = `${y}-${String(m).padStart(2, "0")}`;
	if (d > 15) return `${month}-01`;
	return frappe.datetime.add_months(`${month}-01`, -1).slice(0, 8) + "16";
}

function ee_payroll_render_review(frm) {
	const field = frm.get_field("review_html");
	if (!field) return;
	if (frm.is_new()) {
		field.$wrapper.html(
			`<p class="text-muted">${__("Save to fill the lines from the time clock, approved time off, paid holidays and the Employee records.")}</p>`,
		);
		return;
	}
	const review = (frm.doc.__onload || {}).payroll_review;
	if (!review) {
		field.$wrapper.html("");
		return;
	}
	const esc = frappe.utils.escape_html;
	const list = (items) => `<ul>${items.map((item) => `<li>${esc(item)}</li>`).join("")}</ul>`;
	let html = "";
	if (review.blockers.length) {
		html += `<p class="text-danger"><b>${__("Fix before downloading the file")}</b></p>${list(review.blockers)}`;
		if (review.allowed_with_problems) {
			html += `<p class="text-muted">${__("Payroll Export Settings allows downloading anyway.")}</p>`;
		}
	}
	if (review.notes.length) {
		html += `<p><b>${__("Check")}</b></p>${list(review.notes)}`;
	}
	if (!html) {
		html = `<p>${__("Nothing to fix. Check the figures, then download the file.")}</p>`;
	}
	field.$wrapper.html(html);
}

async function ee_payroll_refresh(frm) {
	if (frm.is_dirty()) await frm.save();
	const r = await frappe.call({
		method: `${EE_PAYROLL_METHOD}.refresh_from_records`,
		args: { name: frm.doc.name },
		freeze: true,
		freeze_message: __("Reading the records"),
	});
	const s = r.message || {};
	await frm.reload_doc();
	frappe.show_alert({
		message: __("{0} updated, {1} added, {2} kept as typed, {3} removed", [s.updated || 0, s.added || 0, s.kept || 0, s.removed || 0]),
		indicator: "green",
	});
}

function ee_payroll_save_file(filename, content) {
	const url = URL.createObjectURL(new Blob([content], { type: "text/csv" }));
	const link = document.createElement("a");
	link.href = url;
	link.download = filename;
	document.body.appendChild(link);
	link.click();
	link.remove();
	setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function ee_payroll_export(frm, reason) {
	const r = await frappe.call({
		method: `${EE_PAYROLL_METHOD}.export_csv`,
		args: { name: frm.doc.name, reason: reason || null },
		freeze: true,
		freeze_message: __("Writing the payroll file"),
	});
	if (!r.message) return;
	ee_payroll_save_file(r.message.filename, r.message.content);
	await frm.reload_doc();
}

async function ee_payroll_download(frm) {
	if (frm.is_dirty()) await frm.save();
	if (!cint(frm.doc.export_count)) {
		await ee_payroll_export(frm);
		return;
	}
	let busy = false;
	const dialog = new frappe.ui.Dialog({
		title: __("Download the file again"),
		fields: [
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Why"),
				reqd: 1,
				description: __("This period's file was downloaded before. The reason is kept on the period."),
			},
		],
		primary_action_label: __("Download"),
		async primary_action(values) {
			// One click, one download: a double click would otherwise record two.
			if (busy) return;
			busy = true;
			try {
				await ee_payroll_export(frm, values.reason);
				dialog.hide();
			} finally {
				busy = false;
			}
		},
	});
	dialog.show();
}

frappe.ui.form.on("Payroll Hours Period", {
	onload(frm) {
		if (frm.is_new() && !frm.doc.from_date) {
			frm.set_value("from_date", ee_payroll_previous_period_start());
		}
	},

	refresh(frm) {
		ee_payroll_render_review(frm);
		if (frm.is_new()) return;
		frm.add_custom_button(__("Refresh from Records"), () => ee_payroll_refresh(frm));
		frm.add_custom_button(__("Download Payroll File"), () => ee_payroll_download(frm)).addClass("btn-primary");
	},
});

const ee_payroll_line_events = {};
for (const fieldname of EE_PAYROLL_COMPUTED) {
	ee_payroll_line_events[fieldname] = (frm, cdt, cdn) => {
		const row = locals[cdt][cdn];
		if (!cint(row.keep_typed_values)) {
			frappe.model.set_value(cdt, cdn, "keep_typed_values", 1);
		}
	};
}
frappe.ui.form.on("Payroll Hours Line", ee_payroll_line_events);
