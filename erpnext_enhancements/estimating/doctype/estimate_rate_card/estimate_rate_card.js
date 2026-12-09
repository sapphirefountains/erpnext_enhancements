// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/*
 * The Estimate Rate Card form. Its two multipliers behave as they do on the Estimate form (reviews of A4):
 * under each, as it is typed, what it adds ("= 20% added") or why it is refused, and a "%" typed into
 * either is refused and the field cleared, never saved as x2. The Standard card's rates are typed here by
 * hand, and every new estimate copies them. The code is the estimate editor bundle's, shared with the
 * Estimate form (public/js/estimating/editor.js, watch_factor_fields and check_factor_field).
 */

// The editor bundle's API level these calls need; the same as REQUIRED_EDITOR_LEVEL in estimate.js and VERSION in
// public/js/estimate_editor.bundle.js (scripts/test_estimate_math.mjs holds the three equal). An older bundle in
// a tab open across a deploy means no readout, never an error: the server still refuses a bad value on save.
const REQUIRED_EDITOR_LEVEL = 5;

function with_factors(fn) {
	frappe.require("estimate_editor.bundle.js", () => {
		const ed = window.sf_estimate_editor;
		if (ed && ed.version >= REQUIRED_EDITOR_LEVEL) fn(ed);
	});
}

frappe.ui.form.on("Estimate Rate Card", {
	refresh(frm) {
		with_factors((ed) => ed.watch_factor_fields(frm));
	},
	labor_burden_factor(frm) {
		with_factors((ed) => ed.check_factor_field(frm, "labor_burden_factor"));
	},
	insurance_factor(frm) {
		with_factors((ed) => ed.check_factor_field(frm, "insurance_factor"));
	},
});
