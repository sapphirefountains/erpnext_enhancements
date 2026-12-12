// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/*
 * The Schedule of Values form (estimating milestone 2). The lines are the standard table; this script adds
 * the reconciliation panel and the buttons: Lock / Unlock, Raise a Change Order, Add Approved Change Orders,
 * and Start Application N. The server decides everything (schedule_of_values.py, api/estimating.py,
 * api/change_order.py raise_change_order).
 */

const API = "erpnext_enhancements.api.estimating.";
const CO_API = "erpnext_enhancements.api.change_order.";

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
	// The change orders: their own rows and the ones whose lines changed existing rows (the change history).
	const names = new Set(lines.filter((r) => r.change_order).map((r) => r.change_order));
	(frm.doc.change_log || []).forEach((r) => r.change_order && names.add(r.change_order));
	const changes = names.size;
	// Live, in whole cents, while rows are typed; the server totals them again on save. A row a change order
	// changed counts at what it was signed at (its value less co_adjustment); the change counts below.
	const c = (v) => Math.round((Number(v) || 0) * 100);
	const base = lines.filter((r) => !r.change_order && !r.by_others);
	const made = base.reduce((s, r) => s + c(r.co_adjustment), 0);
	const scheduled = base.reduce((s, r) => s + c(r.scheduled_value), 0) - made;
	const change = lines.filter((r) => r.change_order).reduce((s, r) => s + c(r.scheduled_value), 0) + made;
	const diff = c(frm.doc.contract_sum) - scheduled;
	const kit = window.sf_kit;
	const flag = (text, tone) => (kit && kit.chip ? kit.chip(text, tone) : esc(text));
	const raise = can_raise(frm);
	const row = (label, value, cls = "") =>
		`<tr class="${cls}"><th scope="row">${esc(label)}</th><td>${value}</td></tr>`;
	wrap.html(`<div class="sf-est sf-sov">
		<div class="sf-card est-card">
			<div class="cardhead"><h2>${esc(__("Reconciliation"))}</h2></div>
			<table class="est-recon">
				${row(__("Contract sum signed"), money(frm.doc.contract_sum))}
				${row(__("Sum of lines as signed"), money(scheduled / 100))}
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
			${
				raise
					? `<div class="bar-inline"><button type="button" class="sf-btn sf-btn--secondary sf-sov-raise">${esc(
							__("Raise a change order")
					  )}</button></div>`
					: ""
			}
		</div>
	</div>`);
	if (raise) wrap.find(".sf-sov-raise").on("click", () => raise_change_order(frm));
}

// ------------------------------------------------------------------------------------------------------------
// Raise a change order (v1.909.0; the operations manager, 2026-12-11: "make change orders simple and a change
// order could be used to remove scoped items too"). One dialog: the reason, then each line Keep, Change (its
// new amount) or Remove, and any new lines; it makes the draft change order and opens it, where it is approved
// and submitted like any other. The hints here only save a round trip: every rule is the change order's own
// (ChangeOrder._check_schedule_lines, estimating/sov_changes.py), which refuses with every reason at once.

function can_raise(frm) {
	return !frm.is_new() && frm.doc.status === "Locked" && frappe.model.can_create("Change Order");
}

function co_cents(value) {
	return Math.round((Number(value) || 0) * 100);
}

function co_signed(value_cents) {
	return (value_cents > 0 ? "+" : "") + money(value_cents / 100);
}

// Whether billed sits between 0 and the line's new value, either sign: the line is not taken below what has
// been billed on it (sov_changes._within).
function co_within(billed, value) {
	return billed >= Math.min(0, value) && billed <= Math.max(0, value);
}

function co_card(row, i) {
	const now = co_cents(row.scheduled_value);
	const billed = co_cents(row.billed_to_date);
	const name = `${row.item_no || ""} ${row.description || ""}`.trim();
	const tags = [];
	if (row.change_order) tags.push(__("change order {0}", [row.change_order]));
	if (row.removed) tags.push(__("removed"));
	const radio = (value, label, disabled) =>
		`<label><input type="radio" name="co-act-${i}" value="${value}"${value === "keep" ? " checked" : ""}${
			disabled ? " disabled" : ""
		}><span>${esc(label)}</span></label>`;
	return `<div class="co-line" data-key="${esc(row.line_key)}" data-now="${now}" data-billed="${billed}"
			data-find="${esc(name.toLowerCase())}">
		<div class="co-name">${esc(name || __("A line"))}${tags.length ? ` <span class="co-meta">(${esc(tags.join(", "))})</span>` : ""}</div>
		<div class="co-meta">${esc(__("Now"))} ${money(now / 100)} · ${esc(__("Billed to date"))} ${money(billed / 100)}</div>
		<div class="co-seg" role="radiogroup" aria-label="${esc(__("What happens to {0}", [name]))}">
			${radio("keep", __("Keep"))}${radio("change", __("Change"))}${radio("remove", __("Remove"), !now)}
		</div>
		<div class="co-new" hidden>
			<label class="co-meta" for="co-new-${i}">${esc(__("New amount"))}</label>
			<input id="co-new-${i}" type="number" inputmode="decimal" step="0.01" value="${now / 100}">
			<span class="co-delta"></span>
		</div>
		<div class="co-hint" aria-live="polite"></div>
	</div>`;
}

function co_add_row() {
	return `<div class="co-add">
		<input type="text" class="co-add-desc" maxlength="140" placeholder="${esc(__("What is the new work?"))}"
			aria-label="${esc(__("New line description"))}">
		<input type="number" inputmode="decimal" step="0.01" class="co-add-amt" placeholder="${esc(__("Amount"))}"
			aria-label="${esc(__("New line amount"))}">
		<button type="button" class="sf-btn sf-btn--quiet co-add-x" aria-label="${esc(__("Take this new line out"))}">×</button>
	</div>`;
}

// The lines as the server takes them (api/change_order.raise_change_order), and what they come to, in cents.
function co_collect(wrap) {
	const changes = [];
	let additions = 0;
	let deductions = 0;
	const count = (amount) => (amount > 0 ? (additions += amount) : (deductions += amount));
	wrap.find(".co-line").each(function () {
		const card = $(this);
		const act = card.find("input[type=radio]:checked").val();
		const now = Number(this.dataset.now) || 0;
		if (act === "change") {
			const value = co_cents(card.find(".co-new input").val());
			changes.push({ action: "Change", line_key: this.dataset.key, new_value: value / 100 });
			count(value - now);
		} else if (act === "remove") {
			changes.push({ action: "Remove", line_key: this.dataset.key });
			count(-now);
		}
	});
	wrap.find(".co-add").each(function () {
		const description = String($(this).find(".co-add-desc").val() || "").trim();
		const raw = $(this).find(".co-add-amt").val();
		if (!description && (raw === "" || raw === undefined)) return;
		const amount = co_cents(raw);
		changes.push({ action: "Add", description, amount: amount / 100 });
		count(amount);
	});
	return { changes, additions, deductions };
}

function co_paint_card(card) {
	const act = card.find("input[type=radio]:checked").val();
	const el = card[0];
	const now = Number(el.dataset.now) || 0;
	const billed = Number(el.dataset.billed) || 0;
	const hint = card.find(".co-hint").removeClass("bad").text("");
	card.toggleClass("is-picked", act !== "keep");
	card.find(".co-new").prop("hidden", act !== "change");
	if (act === "remove") {
		if (billed && !co_within(billed, 0)) {
			hint.addClass("bad").text(
				__("{0} is billed, so it cannot be removed. Change it to {0} instead: that takes off the {1} not billed yet.", [
					money(billed / 100),
					money((now - billed) / 100),
				])
			);
		} else {
			hint.text(__("Comes off the contract: {0}.", [co_signed(-now)]));
		}
	} else if (act === "change") {
		const value = co_cents(card.find(".co-new input").val());
		card.find(".co-delta").text(value === now ? "" : co_signed(value - now));
		if (!co_within(billed, value)) {
			hint.addClass("bad").text(
				__("{0} is billed to date, retainage included. It can go to {0} but not past it.", [money(billed / 100)])
			);
		}
	}
}

function co_paint_sum(wrap) {
	const { changes, additions, deductions } = co_collect(wrap);
	wrap.find(".co-sum").html(
		changes.length
			? `<span>${esc(__("Additions"))} <b>${money(additions / 100)}</b></span>
				<span>${esc(__("Deductions"))} <b>${money(deductions / 100)}</b></span>
				<span>${esc(__("Net change"))} <b>${co_signed(additions + deductions)}</b></span>`
			: `<span class="co-empty">${esc(__("Pick a line to change or remove, or add a new one."))}</span>`
	);
}

async function raise_change_order(frm) {
	if (frm.is_dirty()) await frm.save();
	if (frm.is_dirty()) return; // the save was refused
	await new Promise((resolve) => frappe.model.with_doctype("Change Order", resolve));
	await new Promise((resolve) => frappe.require(["sf_kit.bundle.css", "estimate_editor.bundle.css"], resolve));
	const df = frappe.meta.get_docfield("Change Order", "cause");
	const causes = String((df && df.options) || "Customer Request").split("\n").filter(Boolean);
	const rows = (frm.doc.lines || []).filter((r) => r.line_key && !r.by_others);
	let busy = false;
	const dialog = new frappe.ui.Dialog({
		title: __("Raise a change order"),
		size: "large",
		fields: [
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Why is the scope changing?"),
				description: __("The customer reads this first."),
				reqd: 1,
			},
			{ fieldname: "cause", fieldtype: "Select", label: __("Cause"), options: causes.join("\n"), default: causes[0] },
			{ fieldname: "lines_html", fieldtype: "HTML" },
		],
		primary_action_label: __("Create change order"),
		primary_action: async (values) => {
			if (busy) return; // a double click submits twice (frappe dialogs do not guard it)
			const { changes } = co_collect(wrap);
			if (!changes.length) {
				frappe.msgprint(__("Pick a line to change or remove, or add a new one."));
				return;
			}
			busy = true;
			dialog.get_primary_btn().prop("disabled", true);
			try {
				const r = await frappe.call({
					method: CO_API + "raise_change_order",
					args: { schedule: frm.doc.name, reason: values.reason, cause: values.cause, changes: JSON.stringify(changes) },
					freeze: true,
					freeze_message: __("Creating the change order"),
				});
				const out = r && r.message;
				if (out && out.name) {
					dialog.hide();
					frappe.show_alert(
						{
							message: __("Change order {0} is drafted. Approve it, record the customer's approval, then submit it.", [
								out.name,
							]),
							indicator: "green",
						},
						10
					);
					frappe.set_route("Form", "Change Order", out.name);
				}
			} catch (e) {
				// The server's refusal has been shown already; the dialog stays open to fix the lines.
			} finally {
				busy = false;
				dialog.get_primary_btn().prop("disabled", false);
			}
		},
	});
	const wrap = dialog.fields_dict.lines_html.$wrapper;
	wrap.html(`<div class="sf-est sf-co-raise">
		${
			rows.length > 6
				? `<input type="search" class="co-find" placeholder="${esc(__("Find a line"))}" aria-label="${esc(__("Find a line"))}">`
				: ""
		}
		<div class="co-lines">${rows.map(co_card).join("")}</div>
		<div class="co-adds">
			<h3>${esc(__("New lines"))}</h3>
			<div class="co-add-list"></div>
			<button type="button" class="sf-btn sf-btn--secondary co-add-more">${esc(__("Add a new line"))}</button>
		</div>
		<div class="co-sum" aria-live="polite"></div>
	</div>`);
	wrap.on("change input", ".co-line input", function () {
		co_paint_card($(this).closest(".co-line"));
		co_paint_sum(wrap);
	});
	wrap.on("input", ".co-add input", () => co_paint_sum(wrap));
	wrap.on("click", ".co-add-x", function () {
		$(this).closest(".co-add").remove();
		co_paint_sum(wrap);
	});
	wrap.on("click", ".co-add-more", () => {
		wrap.find(".co-add-list").append(co_add_row());
		wrap.find(".co-add-list .co-add:last .co-add-desc").trigger("focus");
	});
	wrap.on("input", ".co-find", function () {
		const q = String($(this).val() || "").trim().toLowerCase();
		wrap.find(".co-line").each(function () {
			$(this).prop("hidden", !!q && !String(this.dataset.find || "").includes(q));
		});
	});
	co_paint_sum(wrap);
	dialog.show();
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
		if (can_raise(frm)) {
			frm.add_custom_button(__("Raise a Change Order"), () => raise_change_order(frm), __("Actions"));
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
						__(
							"Unlock the schedule so its lines can change? Only possible before any application is certified and before a change order has changed its lines."
						),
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
