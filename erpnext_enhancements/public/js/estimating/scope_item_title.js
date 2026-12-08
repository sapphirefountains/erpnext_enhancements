/*
 * A quotation line issued from an Estimate shows its phase, "700 Start-up and training", not
 * "EST-SCOPE: 700 Start-up and training" (the owner's review, 2026-12-08).
 *
 * Every Estimate line on a Quotation uses the one non-stock Item EST-SCOPE (estimating/seed.py) and carries
 * the phase in item_name. ERPNext's link formatter for Item (erpnext/public/js/utils.js, add_link_title)
 * shows "item_code: item_name" wherever the two differ: the Quotation's items grid, its form, every Desk
 * list that shows the Item column. This wraps that formatter so an EST-SCOPE value shows item_name alone.
 * The item code itself stays EST-SCOPE, and the customer print already uses item_name.
 *
 * Global (erpnext_enhancements.bundle.js), because the formatter is global: it is installed at load and again
 * at app_ready, in case ERPNext's own assignment ran after this bundle. Idempotent: the wrapper is marked, and
 * wraps whichever formatter it finds.
 */

const SCOPE_ITEM = "EST-SCOPE";

/** The text to show for an EST-SCOPE value, or null to leave it to the wrapped formatter. Pure, for the node test. */
export function scope_item_title(value, doc, df) {
	if (value !== SCOPE_ITEM || !doc || !df) return null;
	if (doc[df.fieldname] !== value) return null; // a Link whose title belongs to some other record
	const title = doc.item_name;
	return title && title !== value ? title : null;
}

export function install() {
	if (typeof frappe === "undefined" || !frappe.form) return false;
	frappe.form.link_formatters = frappe.form.link_formatters || {};
	const current = frappe.form.link_formatters.Item;
	if (current && current.__sf_scope_item) return true;
	const wrapped = function (value, doc, df) {
		const title = scope_item_title(value, doc, df);
		if (title !== null) return title;
		return current ? current.apply(this, arguments) : value;
	};
	wrapped.__sf_scope_item = true;
	frappe.form.link_formatters.Item = wrapped;
	return true;
}

try {
	install();
	if (typeof $ !== "undefined") $(document).on("app_ready", install);
} catch (e) {
	if (window.console) window.console.warn("EST-SCOPE item title failed to install", e);
}
