/**
 * Purchase Order: how long this supplier usually takes, under the Supplier field
 * (v1.936.0, ER-2026-1368785, TASK-2026-03591).
 *
 * Targets: the "Purchase Order" form, drafts only.
 * Loaded via: hooks.py `doctype_js["Purchase Order"]`.
 *
 * When a draft order has a supplier, the Supplier field's help line says the supplier's median
 * calendar days from PO Date to delivery, and how many orders that rests on, over orders fully
 * received in the last 12 months. It is there so the buyer can set Required By and the Expected
 * Delivery Date from what the supplier actually does. A supplier with nothing received in that
 * window says so instead. The figure and its rules are the server's
 * (`api/supplier_turnaround.get_supplier_turnaround`, `supplier_turnaround.py`); the median, not
 * the average, was the operations manager's pick of 2026-12-18, because one slow order would drag
 * an average past what the supplier usually does.
 *
 * Read-only: it fills in no date and never writes frm.doc, so the form never turns "Not Saved".
 * It uses the field's help line rather than the dashboard headline, which is one shared slot that
 * purchase_order_project.js already uses. A failed lookup shows nothing and breaks nothing. A
 * plain script, not a bundle, so it needs no level guard. Each supplier is asked once per page
 * load.
 */
frappe.provide("erpnext_enhancements.po_turnaround");

erpnext_enhancements.po_turnaround.cache = {};

erpnext_enhancements.po_turnaround.lookup = function (supplier) {
	const cache = erpnext_enhancements.po_turnaround.cache;
	if (!cache[supplier]) {
		cache[supplier] = frappe
			.call({
				method: "erpnext_enhancements.api.supplier_turnaround.get_supplier_turnaround",
				type: "GET",
				args: { supplier },
			})
			.then((r) => (r && r.message) || null)
			.catch(() => null);
	}
	return cache[supplier];
};

/** The help line for one answer, or "" when there is nothing to say. Pure, for the test harness. */
erpnext_enhancements.po_turnaround.message = function (answer) {
	if (!answer) return "";
	const orders = cint(answer.orders);
	if (!orders) return __("No orders from this supplier were fully received in the last 12 months.");
	// One decimal at most: a median of an even count can fall between two whole days.
	const days = String(Math.round(flt(answer.median_days) * 10) / 10);
	if (orders === 1) {
		return __(
			"Its one order fully received in the last 12 months took {0} days from PO Date to delivery.",
			[days]
		);
	}
	return __(
		"Usually {0} days from PO Date to delivery: the median of {1} orders fully received in the last 12 months.",
		[days, orders]
	);
};

erpnext_enhancements.po_turnaround.show = function (frm) {
	const field = frm.fields_dict.supplier;
	if (!field) return;
	// The help line the field had before this script touched it, put back when the hint goes.
	if (frm._ee_turnaround_base === undefined) frm._ee_turnaround_base = field.df.description || "";
	const put = (text) => {
		const base = frm._ee_turnaround_base;
		frm.set_df_property("supplier", "description", text ? (base ? `${base}<br>${text}` : text) : base);
	};

	const supplier = frm.doc.supplier;
	if (frm.doc.docstatus !== 0 || !supplier) {
		put("");
		return;
	}
	erpnext_enhancements.po_turnaround.lookup(supplier).then((answer) => {
		// The supplier or the order may have changed while the answer was on its way.
		if (frm.doc.supplier !== supplier || frm.doc.docstatus !== 0) return;
		put(erpnext_enhancements.po_turnaround.message(answer));
	});
};

frappe.ui.form.on("Purchase Order", {
	refresh(frm) {
		erpnext_enhancements.po_turnaround.show(frm);
	},
	supplier(frm) {
		erpnext_enhancements.po_turnaround.show(frm);
	},
});
