/*
 * Estimate lines editor entry point (estimating milestone 1): the editor (public/js/estimating/editor.js)
 * and its pricing engine (public/js/estimating/estimate_math.js) as one esbuild bundle with a
 * content-hashed name, plus its stylesheet.
 *
 * Loaded only by the Estimate form script (estimating/doctype/estimate/estimate.js), never
 * app_include_js:
 *
 *   frappe.require(["estimate_editor.bundle.js", "estimate_editor.bundle.css"], () => window.sf_estimate_editor.mount(frm));
 *
 * A bundle rather than a raw /assets path because raw paths are served immutable for a year with no
 * hash (the "fix works on desktop, phones still broken" trap in CLAUDE.md).
 */

import * as editor from "./estimating/editor.js";
import * as math from "./estimating/estimate_math.js";

// The editor's API LEVEL, which the form script checks before it mounts (REQUIRED_EDITOR_LEVEL in
// estimating/doctype/estimate/estimate.js). BUMP IT whenever the form script starts calling something
// this bundle did not export before, and bump REQUIRED_EDITOR_LEVEL to the same number in the same change:
// scripts/test_estimate_math.mjs fails the build if the two differ. The form script travels in the form's
// meta and this bundle through frappe.boot.assets_json, so a tab open across a deploy can pair a new script
// with an old bundle; the level lets the script say "reload" instead of throwing (CLAUDE.md, v1.816.1).
// 2 (v1.891.0): the pricing math prices labor with the burden and copy_rates copies it; an old bundle
// would price labor with the retired labor markup.
// 3 (v1.892.0): the form calls apply_streams.
// 4 (v1.893.0): the form calls follow_latest and the preview.
// 5 (v1.895.0): the labor burden and insurance are multipliers (labor_burden_factor, insurance_factor); an old
// bundle would price from the retired percent fields and copy them from the rate card. The Estimate and Estimate
// Rate Card forms also call watch_factor_fields and check_factor_field (the readout under both multipliers).
// 6 (v1.903.1): the Fountain Cost Codes activity picker. A level-5 bundle has no activity list at all, and one
// kept across a later deploy would offer the old list: a code added since is never offered, and one removed is
// refused only at save (review of #1598). BUMP IT whenever ACTIVITY_CODES or REFUSED_ACTIVITIES change in
// estimating/editor.js; scripts/test_estimate_math.mjs pins the list to the level and fails until you do.
const VERSION = 6;

if (!window.sf_estimate_editor || !(window.sf_estimate_editor.version >= VERSION)) {
	window.sf_estimate_editor = Object.assign({ version: VERSION, math }, editor);
}
