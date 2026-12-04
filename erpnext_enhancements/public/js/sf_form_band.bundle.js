/*
 * The form head band (v1.879.0): the app design system's navy Head band at the top of a plain Desk
 * form, for any DocType that opts in. The decisions are public/js/form_kit/form_band.js (pure, run
 * under node); this is the Desk half, which only ever writes DOM.
 *
 * Loaded by an opted-in form script, never app_include_js, with its stylesheet and sf_kit's (the status
 * is sf_kit's chip):
 *
 *   frappe.require(["sf_form_band.bundle.js", "sf_form_band.bundle.css", "sf_kit.bundle.css"], () => {
 *   	const band = window.sf_form_band;
 *   	if (band && band.version >= REQUIRED_BAND_LEVEL) band.mount(frm);
 *   });
 *
 * Called from the form's refresh. What it is careful about:
 *
 *   - It never touches the record. Writing to frm.doc on load (frm.set_value, frm.add_child,
 *     frm.clear_table) marks a form "Not Saved", and then ERPNext's Create menu refuses with "You have
 *     unsaved changes in this form" (v1.876.5, the Customer form). The band reads frm.doc and writes
 *     only the element it owns. scripts/test_form_band.mjs runs it over a doc that records every write.
 *   - It follows what is typed, saved or not, without a form handler per field: one
 *     frappe.model.on(doctype, "*") per DocType (frappe v16.61 model.js trigger runs it after the value
 *     is set), filtered to the fields the band reads, coalesced to one redraw per tick.
 *   - Its slot is the first child of frm.layout.wrapper (`.form-layout`, frappe v16.61 layout.js),
 *     above the form page and above any banner another script prepends there (My Work's assignment
 *     banners, the PO package tracker); it moves itself back to the top on every refresh.
 *   - frappe.require resolves a stylesheet that failed to load as well as one that loaded (frappe v16.61
 *     assets.js), so a band drawn then would be raw text over the form. The stylesheet sets
 *     --sf-form-band-css on .sf-form-band; without it the band is not drawn at all. It is decoration, so
 *     no band is the right failure, not a "reload" note in its place.
 *
 * A bundle rather than a raw /assets path because raw paths are served immutable for a year with no hash
 * (CLAUDE.md).
 */

import * as band from "./form_kit/form_band.js";

// The band's API LEVEL, which an opted-in form script checks before it mounts (REQUIRED_BAND_LEVEL in
// estimate.js, schedule_of_values.js and pay_application.js). BUMP IT whenever a form script starts
// calling something this bundle did not export before, and bump every REQUIRED_BAND_LEVEL with it:
// scripts/test_form_band.mjs fails the build if they differ. A tab open across a deploy can pair a new
// form script with an old bundle (CLAUDE.md, the doctype_js and bundle from two deploys); the level lets
// the script skip the band instead of throwing.
const VERSION = 1;

const SLOT = "sf-form-band";
const watched = new Set();
const forms = {};

function stylesheet_loaded() {
	const probe = document.createElement("div");
	probe.className = SLOT;
	probe.style.display = "none";
	document.body.appendChild(probe);
	const ok = getComputedStyle(probe).getPropertyValue("--sf-form-band-css").trim() === "1";
	probe.remove();
	return ok;
}

// The Desk's own formatting: the site's date format (docs/app-design-system.md, Dates and times) and
// the site's currency. Plain strings, escaped by band_html.
function format(value, kind) {
	if (kind === "Date" && frappe.datetime && frappe.datetime.str_to_user) return frappe.datetime.str_to_user(value);
	if (kind === "Currency" && typeof window.format_currency === "function") return window.format_currency(value);
	return value;
}

function layout_of(frm) {
	const wrapper = frm && frm.layout && frm.layout.wrapper;
	if (!wrapper) return null;
	return typeof wrapper.get === "function" ? wrapper.get(0) : wrapper;
}

function slot(frm) {
	const layout = layout_of(frm);
	if (!layout) return null;
	let el = Array.from(layout.children || []).find((child) => child.classList && child.classList.contains(SLOT));
	if (!el) {
		el = document.createElement("div");
		el.className = SLOT;
	}
	if (layout.firstElementChild !== el) layout.prepend(el);
	return el;
}

/** Draw (or redraw) the band for `frm`. Reads frm.doc; writes only the band's own element. */
export function draw(frm) {
	const el = slot(frm);
	if (!el) return false;
	const model = band.band_model(frm.doctype, frm.doc, { is_new: !!(frm.is_new && frm.is_new()), format });
	const html = band.band_html(model);
	// A field the band does not show changing the same tick costs nothing: same markup, no repaint.
	if (el.__sf_band_html !== html) {
		el.innerHTML = html;
		el.__sf_band_html = html;
	}
	return true;
}

function watch(doctype) {
	if (watched.has(doctype) || !frappe.model || typeof frappe.model.on !== "function") return;
	watched.add(doctype);
	const fields = new Set(band.band_fields(doctype));
	let queued = false;
	frappe.model.on(doctype, "*", (fieldname, value, doc) => {
		if (!fields.has(fieldname)) return;
		const frm = forms[doctype];
		if (!frm || !frm.doc || !doc || frm.doc.name !== doc.name || queued) return;
		queued = true;
		setTimeout(() => {
			queued = false;
			try {
				draw(frm);
			} catch (e) {
				console.warn("sf_form_band: redraw failed", e);
			}
		}, 0);
	});
}

/** Mount the band on an opted-in form; call it from the form's refresh. False when nothing was drawn. */
export function mount(frm) {
	if (!frm || !frm.doc || !frm.doctype) return false;
	if (!stylesheet_loaded()) return false;
	forms[frm.doctype] = frm;
	watch(frm.doctype);
	return draw(frm);
}

if (!window.sf_form_band || !(window.sf_form_band.version >= VERSION)) {
	window.sf_form_band = {
		version: VERSION,
		mount,
		draw,
		model: band.band_model,
		html: band.band_html,
		fields: band.band_fields,
		FORM_BANDS: band.FORM_BANDS,
	};
}
