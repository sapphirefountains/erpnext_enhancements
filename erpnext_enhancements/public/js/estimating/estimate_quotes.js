// The Quotes overview from an Estimate (v1.889.0): View > Quotations opens, in a dialog, every quotation of
// the deal (or the project) the estimate belongs to, with this estimate's revisions grouped. A separate
// file from estimate.js on purpose: that one is the lines editor's. Read-only; the record is never touched.
const ESTIMATE_REQUIRED_QUOTES_LEVEL = 1;

frappe.ui.form.on("Estimate", {
	refresh(frm) {
		if (frm.is_new() || !frappe.model.can_read("Quotation")) return;
		frm.add_custom_button(
			__("Quotations"),
			() =>
				frappe.require(["quotes_overview.bundle.js", "quotes_overview.bundle.css", "sf_kit.bundle.css"], () => {
					const qo = window.sf_quotes_overview;
					if (!qo || qo.version < ESTIMATE_REQUIRED_QUOTES_LEVEL) {
						frappe.show_alert({ message: __("Reload this page to see the quotations."), indicator: "orange" });
						return;
					}
					qo.open_dialog(frm);
				}),
			__("View")
		);
	},
});
