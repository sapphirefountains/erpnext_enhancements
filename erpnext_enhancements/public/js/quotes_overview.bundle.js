/*
 * The Quotes overview (v1.889.0): every quotation of a deal or a project on one screen, which went out,
 * to whom, and which one the customer answered. The decisions are estimating/quotes_overview_math.py on
 * the server and public/js/estimating/quotes_overview_view.js (pure, run under node) here; this is the
 * Desk half, which fetches and writes DOM.
 *
 * Loaded by the Opportunity, Project and Estimate form scripts, never app_include_js, with its stylesheet
 * and sf_kit's (the chips are sf_kit's):
 *
 *   frappe.require(["quotes_overview.bundle.js", "quotes_overview.bundle.css", "sf_kit.bundle.css"], () => {
 *   	const qo = window.sf_quotes_overview;
 *   	if (qo && qo.version >= REQUIRED_QUOTES_LEVEL) qo.mount(frm, "custom_quotes_html", "custom_quotes_section");
 *   });
 *
 * What it is careful about:
 *
 *   - It never touches the record. Writing to frm.doc on load (set_value, add_child, clear_table) marks a
 *     form "Not Saved", and then ERPNext's Create menu refuses (v1.876.5, the Customer form). It draws
 *     into an HTML field's wrapper and nothing else; scripts/test_quotes_overview.mjs runs it over a doc
 *     that records every write.
 *   - A reply is drawn only if it is still the newest request for the same record (a second refresh, or
 *     a move to another Opportunity in the same form, must not paint the older answer over the newer).
 *   - The section is collapsed while there is nothing to show and opened when there is.
 *   - frappe.call is settled on its own promise with `silent`, so a refusal shows in the panel and not as
 *     a dialog over the form (CLAUDE.md memory: frappe.db.get_list never settles when its request fails).
 *   - The stylesheet sets --sf-qo-css on .sf-qo; frappe.require resolves a stylesheet that failed to load,
 *     so without it the panel would be raw text, and a "reload" note is shown instead.
 *
 * A bundle rather than a raw /assets path because raw paths are served immutable for a year with no hash.
 */

import { render, failed_html } from "./estimating/quotes_overview_view.js";

// The API level a form script checks before it mounts (REQUIRED_QUOTES_LEVEL in the three form scripts).
// BUMP IT when a form script starts calling something this bundle did not export before, and every
// REQUIRED_QUOTES_LEVEL with it: scripts/test_quotes_overview.mjs fails the build if they differ. A tab
// open across a deploy can pair a new form script with an old bundle (CLAUDE.md).
const VERSION = 1;

const METHODS = {
	Opportunity: ["erpnext_enhancements.estimating.quotes_overview.for_opportunity", "opportunity"],
	Project: ["erpnext_enhancements.estimating.quotes_overview.for_project", "project"],
	Estimate: ["erpnext_enhancements.estimating.quotes_overview.for_estimate", "estimate"],
};

function helpers() {
	const date = (value) =>
		frappe.datetime && frappe.datetime.str_to_user ? frappe.datetime.str_to_user(String(value).slice(0, 10)) : value;
	return {
		link: (doctype, name) =>
			`<a href="${frappe.utils.get_form_link(doctype, name)}">${frappe.utils.escape_html(name)}</a>`,
		date,
		when: (value) =>
			// str_to_user reads a string with no space as a bare date (v16.61) and drops the time: the
			// server sends "YYYY-MM-DD HH:MM:SS", and an ISO "T" from anywhere else is made a space here.
			String(value).length > 10 && frappe.datetime && frappe.datetime.str_to_user
				? frappe.datetime.str_to_user(String(value).replace("T", " ").slice(0, 19))
				: date(value),
		money: (value, currency) =>
			typeof window.format_currency === "function" ? window.format_currency(value, currency) : String(value),
	};
}

function stylesheet_loaded() {
	const probe = document.createElement("div");
	probe.className = "sf-qo";
	probe.style.display = "none";
	document.body.appendChild(probe);
	const ok = getComputedStyle(probe).getPropertyValue("--sf-qo-css").trim() === "1";
	probe.remove();
	return ok;
}

/** The request, settled on frappe.call's own promise. Resolves the payload, rejects on any failure. */
export function fetch_overview(doctype, name) {
	const [method, arg] = METHODS[doctype];
	return Promise.resolve(frappe.call({ method, type: "GET", silent: true, args: { [arg]: name } })).then((r) => {
		if (!r || !r.message) throw new Error("empty");
		return r.message;
	});
}

export function html_for(data) {
	return render(data, helpers());
}

function set_section(frm, section, show, expanded) {
	if (!section) return;
	if (typeof frm.toggle_display === "function") frm.toggle_display(section, !!show);
	const control = frm.fields_dict && frm.fields_dict[section];
	if (show && expanded !== undefined && control && typeof control.collapse === "function") {
		control.collapse(!expanded);
	}
}

/**
 * Draw the overview into the HTML field `field` of an Opportunity or Project form. Call it from the
 * form's refresh. `section` is the collapsible section break holding the field.
 */
export function mount(frm, field, section) {
	const control = frm && frm.fields_dict && frm.fields_dict[field];
	if (!control || !METHODS[frm.doctype]) return false;
	const wrapper = control.$wrapper;
	if (frm.is_new() || !frappe.model.can_read("Quotation")) {
		wrapper.empty();
		set_section(frm, section, false);
		return false;
	}
	if (!stylesheet_loaded()) {
		wrapper.html(failed_html(__("Reload this page to see the quotations.")));
		return false;
	}
	const name = frm.doc.name;
	const token = (frm.__sf_qo_token || 0) + 1;
	frm.__sf_qo_token = token;
	// Never leave another record's rows on screen while this one's are on the way.
	if (frm.__sf_qo_for !== name) wrapper.html(`<div class="sf-qo sf-qo-empty">${__("Loading…")}</div>`);
	frm.__sf_qo_for = name;
	set_section(frm, section, true);
	fetch_overview(frm.doctype, name).then(
		(data) => {
			if (frm.__sf_qo_token !== token || frm.doc.name !== name) return;
			wrapper.html(html_for(data));
			set_section(frm, section, true, !!(data.rows && data.rows.length));
		},
		() => {
			if (frm.__sf_qo_token !== token || frm.doc.name !== name) return;
			wrapper.html(failed_html(__("The quotations could not be loaded.")));
		}
	);
	return true;
}

/** The overview in a dialog, for a form with no section of its own (the Estimate). */
export function open_dialog(frm) {
	if (!METHODS[frm.doctype] || !stylesheet_loaded()) return false;
	const dialog = new frappe.ui.Dialog({
		title: __("Quotations"),
		size: "extra-large",
		fields: [{ fieldtype: "HTML", fieldname: "body" }],
	});
	const body = dialog.fields_dict.body.$wrapper;
	body.html(`<div class="sf-qo sf-qo-empty">${__("Loading…")}</div>`);
	dialog.show();
	fetch_overview(frm.doctype, frm.doc.name).then(
		(data) => body.html(html_for(data)),
		() => body.html(failed_html(__("The quotations could not be loaded.")))
	);
	return true;
}

if (!window.sf_quotes_overview || !(window.sf_quotes_overview.version >= VERSION)) {
	window.sf_quotes_overview = { version: VERSION, mount, open_dialog };
}
