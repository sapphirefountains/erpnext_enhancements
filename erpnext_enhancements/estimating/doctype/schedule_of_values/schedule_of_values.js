// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/*
 * The Schedule of Values form (estimating milestone 2). The lines are the standard table; this script adds
 * the reconciliation panel and the buttons: Lock / Unlock, Add Approved Change Orders, and Start
 * Application N. The server decides everything (schedule_of_values.py, api/estimating.py).
 */

const API = "erpnext_enhancements.api.estimating.";

// The form head band's API level (public/js/sf_form_band.bundle.js VERSION; scripts/test_form_band.mjs holds
// them equal). An older bundle in a tab open across a deploy means no band, never an error: it is decoration.
const REQUIRED_BAND_LEVEL = 1;

// The navy head band over the form (public/js/sf_form_band.bundle.js): title, number, status and the Build
// stripe. It reads frm.doc and writes only its own element, so the form never turns "Not Saved".
function draw_band(frm) {
	frappe.require(["sf_form_band.bundle.js", "sf_form_band.bundle.css", "sf_kit.bundle.css"], () => {
		const band = window.sf_form_band;
		if (band && band.version >= REQUIRED_BAND_LEVEL) band.mount(frm);
	});
}

// `inline`: the Currency formatter's plain string, without the right-aligned <div> it wraps a cell in
// (frappe v16.61 formatters.js _right); the panel's stylesheet aligns the column.
function money(value) {
	return frappe.format(value || 0, { fieldtype: "Currency" }, { inline: true });
}

function esc(value) {
	return frappe.utils.escape_html(value === null || value === undefined ? "" : String(value));
}

// The reconciliation panel, in the estimating screens' card (estimate_editor.bundle.css, v1.879.0): the
// difference is sf_kit's chip, good at zero and danger otherwise, so it never rests on color alone. A table,
// so it still reads row by row if a stylesheet failed to load.
function draw_reconciliation(frm) {
	const wrap = frm.fields_dict.reconcile_html && frm.fields_dict.reconcile_html.$wrapper;
	if (!wrap) return;
	frappe.require(["sf_kit.bundle.js", "sf_kit.bundle.css", "estimate_editor.bundle.css"], () => paint_reconciliation(frm, wrap));
}

function paint_reconciliation(frm, wrap) {
	const lines = frm.doc.lines || [];
	const others = lines.filter((r) => r.by_others).length;
	const changes = lines.filter((r) => r.change_order).length;
	// Live, in whole cents, while rows are typed; the server totals them again on save.
	const c = (v) => Math.round((Number(v) || 0) * 100);
	const scheduled = lines.filter((r) => !r.change_order && !r.by_others).reduce((s, r) => s + c(r.scheduled_value), 0);
	const change = lines.filter((r) => r.change_order).reduce((s, r) => s + c(r.scheduled_value), 0);
	const diff = c(frm.doc.contract_sum) - scheduled;
	const kit = window.sf_kit;
	const flag = (text, tone) => (kit && kit.chip ? kit.chip(text, tone) : esc(text));
	const row = (label, value, cls = "") =>
		`<tr class="${cls}"><th scope="row">${esc(label)}</th><td>${value}</td></tr>`;
	wrap.html(`<div class="sf-est sf-sov">
		<div class="sf-card est-card">
			<div class="cardhead"><h2>${esc(__("Reconciliation"))}</h2></div>
			<table class="est-recon">
				${row(__("Contract sum signed"), money(frm.doc.contract_sum))}
				${row(__("Sum of scheduled values"), money(scheduled / 100))}
				${row(__("Difference"), flag(money(diff / 100), diff ? "danger" : "good"))}
				${row(__("Rows by others, not billed"), esc(others))}
				${row(__("Approved change orders ({0})", [changes]), money(change / 100))}
				${row(__("Contract sum to date"), money((c(frm.doc.contract_sum) + change) / 100), "big")}
				${row(__("Billed to date"), money(frm.doc.billed_to_date))}
				${row(__("Retainage held"), money(frm.doc.retainage_held))}
				${row(__("Retainage released to date"), money(frm.doc.retainage_released))}
			</table>
			<div class="muted">${esc(
				frm.doc.status === "Closed"
					? __("Closed: the final pay application has been certified. Cancel it to bill again.")
					: frm.doc.status === "Locked"
					? __("Locked: these lines are the contract breakdown. A change in scope is a change order.")
					: __("A schedule cannot lock while the difference is not zero.")
			)}</div>
		</div>
	</div>`);
}

async function call(method, args, message) {
	const r = await frappe.call({ method: API + method, args, freeze: true, freeze_message: message });
	return r && r.message;
}

frappe.ui.form.on("Schedule of Values", {
	refresh(frm) {
		draw_band(frm);
		draw_reconciliation(frm);
		const locked = frm.doc.status === "Locked";
		const closed = frm.doc.status === "Closed";
		frm.set_df_property("lines", "read_only", locked || closed ? 1 : 0);
		frm.set_df_property("contract_sum", "read_only", locked || closed ? 1 : 0);
		if (frm.is_new()) return;
		const can_write = frm.perm[0] && frm.perm[0].write;

		if (can_write && !locked && !closed) {
			frm.add_custom_button(__("Lock"), async () => {
				if (frm.is_dirty()) await frm.save();
				if (frm.is_dirty()) return; // the save was refused; nothing to lock
				await call("lock_schedule", { schedule: frm.doc.name }, __("Locking"));
				frm.reload_doc();
			});
		}
		if (can_write && !closed) {
			frm.add_custom_button(
				__("Add Approved Change Orders"),
				async () => {
					if (frm.is_dirty()) await frm.save();
					if (frm.is_dirty()) return;
					const added = await call("add_change_orders", { schedule: frm.doc.name });
					frappe.show_alert({
						message: added ? __("Added {0} change orders.", [added]) : __("No approved change orders to add."),
						indicator: added ? "green" : "blue",
					});
					frm.reload_doc();
				},
				__("Actions")
			);
		}
		if (can_write && locked) {
			frm.add_custom_button(
				__("Unlock"),
				() =>
					frappe.confirm(
						__("Unlock the schedule so its lines can change? Only possible before any application is certified."),
						async () => {
							await call("unlock_schedule", { schedule: frm.doc.name });
							frm.reload_doc();
						}
					),
				__("Actions")
			);
		}
		if (locked && frappe.model.can_create("Pay Application")) {
			const start = async (application_type) => {
				const name = await call(
					"start_pay_application",
					{ schedule: frm.doc.name, application_type },
					__("Starting the application")
				);
				if (name) frappe.set_route("Form", "Pay Application", name);
			};
			frm.add_custom_button(__("Start Pay Application"), () => start("Progress")).addClass("btn-primary");
			// B9: an application that only releases retainage, and the final one that releases it all.
			frm.add_custom_button(__("Start Retainage Release"), () => start("Retainage Release"), __("Actions"));
			frm.add_custom_button(__("Start Final Application"), () => start("Final"), __("Actions"));
		}
		frm.add_custom_button(
			__("Pay Applications"),
			() => frappe.set_route("List", "Pay Application", { schedule_of_values: frm.doc.name }),
			__("View")
		);
		if (frm.doc.estimate) {
			frm.add_custom_button(__("Estimate"), () => frappe.set_route("Form", "Estimate", frm.doc.estimate), __("View"));
		}
	},
	contract_sum: draw_reconciliation,
});

frappe.ui.form.on("Schedule of Values Line", {
	scheduled_value: draw_reconciliation,
	lines_remove: draw_reconciliation,
});
