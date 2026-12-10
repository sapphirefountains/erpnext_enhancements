// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/*
 * The Pay Application form (estimating milestone 2). The lines editor is pay_app_editor.bundle.js
 * (public/js/estimating/pay_app_editor.js); this script loads it and mounts it into `lines_editor`. The
 * table view under it edits the same rows. Certifying is the standard Submit; the server refuses with every
 * reason at once (pay_application.py, pay_app_math.refusals).
 */

// The editor bundle's API level this script needs; equal to VERSION in public/js/pay_app_editor.bundle.js
// (scripts/test_estimate_math.mjs fails the build if they differ). A tab open across a deploy can pair this
// script with an older bundle, so it asks first and draws a "reload" note rather than throwing.
const REQUIRED_PAY_EDITOR_LEVEL = 2;

// The form head band's API level (public/js/sf_form_band.bundle.js VERSION; scripts/test_form_band.mjs holds
// them equal). An older bundle in a tab open across a deploy means no band, never an error: it is decoration.
const REQUIRED_BAND_LEVEL = 1;

// frappe.require resolves a stylesheet that failed to load too (frappe v16.61 assets.js), so the editor could
// draw unstyled during a deploy's asset rebuild. The shared stylesheet sets --sf-est-css on .sf-est (see
// estimate.js stylesheet_loaded, the same probe). The buttons and chips are sf_kit's, so sf_kit.bundle.css is
// probed too: a .sf-btn is 44px tall only when that stylesheet is there.
function pay_stylesheet_loaded() {
	const probe = document.createElement("div");
	probe.className = "sf-est";
	probe.style.display = "none";
	probe.innerHTML = '<button type="button" class="sf-btn"></button>';
	document.body.appendChild(probe);
	const ok =
		getComputedStyle(probe).getPropertyValue("--sf-est-css").trim() === "1" &&
		getComputedStyle(probe.firstChild).minHeight === "44px";
	probe.remove();
	return ok;
}

function with_pay_editor(frm, fn) {
	frappe.require(["pay_app_editor.bundle.js", "estimate_editor.bundle.css", "pay_app_editor.bundle.css", "sf_kit.bundle.css"], () => {
		const ed = window.sf_pay_app_editor;
		const note = (text) => {
			const wrap = frm.fields_dict.lines_editor && frm.fields_dict.lines_editor.$wrapper;
			if (wrap) wrap.html(`<div class="alert alert-warning">${text}</div>`);
		};
		if (!ed || !(ed.version >= REQUIRED_PAY_EDITOR_LEVEL)) {
			note(__("The pay application editor was updated. Reload this page to use it."));
			return;
		}
		if (!pay_stylesheet_loaded()) {
			note(__("The pay application editor's styles did not load, which can happen during an update. Reload this page."));
			return;
		}
		fn(ed);
	});
}

// The navy head band over the form (public/js/sf_form_band.bundle.js): application number, status, period and
// the Build stripe. It reads frm.doc and writes only its own element, so the form never turns "Not Saved".
function draw_band(frm) {
	frappe.require(["sf_form_band.bundle.js", "sf_form_band.bundle.css", "sf_kit.bundle.css"], () => {
		const band = window.sf_form_band;
		if (band && band.version >= REQUIRED_BAND_LEVEL) band.mount(frm);
	});
}

// The three papers an application prints as, in the order a person reaches for them: the application itself
// (the default format), the continuation sheet some general contractors want line by line, and the cover
// letter that tells their accounting staff which job the bill is for. Names are the print formats'
// (estimating/setup_pay_application_print_formats.py); one dropdown, so the toolbar keeps its two-button limit.
const PRINT_FORMATS = [
	[__("Application (G702)"), "Pay Application - G702"],
	[__("Continuation Sheet (G703)"), "Pay Application - G703"],
	[__("Cover Letter"), "Pay Application - Cover Letter"],
];

// Opens the print view in a new tab with the print dialog up, the way Print Label does on Serial No. The
// formats draw their own letterhead, hence no_letterhead. Printing shows what is SAVED, so a draft with
// percents typed and not saved is saved first (frm.save() resolves even when the server refused it at
// v16.56, so the form's own state is the answer).
async function print_application(frm, format) {
	if (frm.is_dirty() || frm.is_new()) await frm.save();
	if (frm.is_dirty() || frm.is_new()) return;
	const url =
		`/printview?doctype=${encodeURIComponent("Pay Application")}&name=${encodeURIComponent(frm.doc.name)}` +
		`&format=${encodeURIComponent(format)}&no_letterhead=1&trigger_print=1`;
	window.open(url, "_blank", "noopener");
}

frappe.ui.form.on("Pay Application", {
	refresh(frm) {
		draw_band(frm);
		with_pay_editor(frm, (ed) => ed.mount(frm));
		// can_print_doc, not can_print: a submittable draft may not print when Print Settings says so, which
		// would open an error page (model.js can_print_doc).
		if (!frm.is_new() && frappe.model.can_print_doc(frm)) {
			PRINT_FORMATS.forEach(([label, format]) =>
				frm.add_custom_button(label, () => print_application(frm, format), __("Print"))
			);
		}
		if (frm.doc.schedule_of_values) {
			frm.add_custom_button(
				__("Schedule of Values"),
				() => frappe.set_route("Form", "Schedule of Values", frm.doc.schedule_of_values),
				__("View")
			);
		}
		// B6: the portal-ready spreadsheet (one row per line, change orders, G702 totals), for general
		// contractors who take pay applications only through a payment portal. A GET download, as Excel or,
		// for a portal that takes only CSV, as CSV (the 2026-12-10 meeting): the same rows either way.
		if (!frm.is_new()) {
			const portal_sheet = (format) =>
				window.open(
					"/api/method/erpnext_enhancements.api.estimating.pay_application_export?pay_application=" +
						encodeURIComponent(frm.doc.name) +
						(format ? "&format=" + format : "")
				);
			frm.add_custom_button(__("Portal Spreadsheet (Excel)"), () => portal_sheet(""), __("View"));
			frm.add_custom_button(__("Portal Spreadsheet (CSV)"), () => portal_sheet("csv"), __("View"));
		}
		if (frm.doc.previous_application) {
			frm.add_custom_button(
				__("Previous Application"),
				() => frappe.set_route("Form", "Pay Application", frm.doc.previous_application),
				__("View")
			);
		}
	},
	milestone: (frm) => frm.doc.docstatus === 0 && frm.save(),
	// B9: the type changes what the server prices (a Final application releases all retainage).
	application_type: (frm) => frm.doc.docstatus === 0 && !frm.is_new() && frm.save(),
	work_retainage_override: (frm) => !frm.__pay_editing && with_pay_editor(frm, (ed) => ed.numbers(frm)),
	stored_retainage_override: (frm) => !frm.__pay_editing && with_pay_editor(frm, (ed) => ed.numbers(frm)),
});

// A row edited in the table view moves the editor's numbers; skipped while the editor is the one writing.
const numbers = (frm) => !frm.__pay_editing && with_pay_editor(frm, (ed) => ed.numbers(frm));
const line_handlers = {};
["this_period_pct", "stored", "work_retainage_override", "stored_retainage_override", "retainage_release"].forEach((f) => (line_handlers[f] = numbers));
frappe.ui.form.on("Pay Application Line", line_handlers);
