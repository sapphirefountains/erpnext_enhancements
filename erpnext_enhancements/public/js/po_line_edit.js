/**
 * Purchase Order — Change Price or Warehouse on a submitted order.
 *
 * Targets: the "Purchase Order" doctype form.
 * Loaded via: hooks.py `doctype_js["Purchase Order"]`.
 *
 * ER-2026-1360779 (TASK-2026-03330). The purchasing agent could not correct an item's cost or the warehouse it is
 * going to once the order was submitted. ERPNext's own Update Items changes a rate but never a
 * warehouse, and its button disappears once an order is fully received, which on this site is
 * nearly every submitted order. This button opens one dialog with every line: its rate and its
 * warehouse, each editable unless the server says it cannot change, in which case the field is
 * read-only and says why underneath (billed: the price is the invoice's; received: the goods are in
 * that warehouse; and so on).
 *
 * The dialog asks `api.po_line_edit.line_edit_state` (GET) what may change, sends only the lines
 * that did change to `api.po_line_edit.update_lines` (POST), and reloads the order, so the new rate,
 * warehouse, total and the Comment naming the change all show at once. Every rule is the server's
 * (`po_line_edit_rules.py`); this file refuses only what it can see for itself (a negative rate, a
 * blank warehouse, a locked field), and the server judges everything again. A refusal comes back as
 * the server's own words in Frappe's message dialog, and the dialog stays open to fix it.
 *
 * One field per line rather than a table: a dialog's Table shares one field definition between its
 * rows (frappe v16.61.0 grid_row.js `get_column_docfield` has no per-row copy without a doctype),
 * so a field cannot be read-only on one row and editable on the next.
 */
frappe.provide("erpnext_enhancements.po_line_edit");

(function () {
	const STATE = "erpnext_enhancements.api.po_line_edit.line_edit_state";
	const UPDATE = "erpnext_enhancements.api.po_line_edit.update_lines";
	// ERPNext's Update Items refuses the first three; a Completed order is received and billed in full.
	const LOCKED = ["Closed", "On Hold", "Delivered", "Completed"];
	const ns = erpnext_enhancements.po_line_edit;

	const t = (text, args) => (typeof __ === "function" ? __(text, args) : text);
	const num = (value) => {
		const out = Number(value);
		return Number.isFinite(out) ? out : 0;
	};
	const blank = (value) => value === null || value === undefined || String(value).trim() === "";
	const fixed = (value, precision) =>
		num(value).toFixed(Math.max(0, parseInt(precision, 10) || 0));
	const label = (line) => `Row ${line.idx} (${line.item_code || ""})`;

	/** Whether a received line's price is locked for this person, as the server put it on the form
	 * (`api/po_line_edit.onload`: Buying Settings stop a mismatched invoice). Absent, it is not assumed:
	 * the button shows and the dialog itself says when nothing can change. */
	const stop_of = (doc) =>
		!!(doc && doc.__onload && doc.__onload.po_line_edit && doc.__onload.po_line_edit.stop);

	/** Whether a line's rate might still change: not billed, and not received while a received line's
	 * price is locked. */
	ns.rate_may_change = (row, stop) =>
		num(row.billed_amt) <= 0 && !(stop && num(row.received_qty) > 0);

	/** Whether a line's warehouse might still change: nothing received or returned, not drop-shipped,
	 * not on a subcontracted order. */
	ns.warehouse_may_change = (row, subcontracted) =>
		num(row.received_qty) <= 0 &&
		num(row.returned_qty) <= 0 &&
		!row.delivered_by_supplier &&
		!subcontracted;

	/** Whether the button belongs on this order: submitted, not locked, the person may write it, and a
	 * line that might still change. On prod nearly every submitted order is fully received, and with a
	 * received line's price locked every field of such an order is too, so the button is not drawn
	 * there. The server decides; this only keeps a button off an order where it could do nothing. */
	ns.can_offer = function (doc, can_write) {
		if (!doc || doc.docstatus !== 1 || LOCKED.includes(doc.status) || !can_write) return false;
		const stop = stop_of(doc);
		const subcontracted = !!doc.is_subcontracted;
		return (doc.items || []).some(
			(row) => ns.rate_may_change(row, stop) || ns.warehouse_may_change(row, subcontracted),
		);
	};

	/** Whether every line the server sent is locked on both fields: nothing to offer. */
	ns.nothing_editable = (lines) =>
		(lines || []).length > 0 &&
		(lines || []).every((line) => line.rate_lock && line.warehouse_lock);

	/** What a line's section is called: where to find it on the order, and what it is. */
	ns.heading = function (line) {
		const name =
			line.item_name && line.item_name !== line.item_code ? ` · ${line.item_name}` : "";
		const qty = blank(line.qty) ? "" : ` · ${num(line.qty)} ${line.uom || ""}`.trimEnd();
		return `${t("Row")} ${line.idx} · ${line.item_code || ""}${name}${qty}`;
	};

	/** The line under a section saying which field can't change and why, or "" when both can. Its own
	 * HTML field, because frappe v16.61.0 draws a field's `description` as an (i) tooltip beside the
	 * label, and a reason nobody hovers over is a reason nobody reads. Escaped: it is the server's text. */
	ns.lock_note = function (line) {
		const parts = [];
		if (line.rate_lock)
			parts.push(
				`<b>${escape(t("Rate"))}</b> ${escape(t("can't change:"))} ${escape(line.rate_lock)}`,
			);
		if (line.warehouse_lock) {
			parts.push(
				`<b>${escape(t("Warehouse"))}</b> ${escape(t("can't change:"))} ${escape(line.warehouse_lock)}`,
			);
		}
		return parts.length
			? `<p class="text-muted small" style="margin:0">${parts.join("<br>")}</p>`
			: "";
	};

	/** The dialog's fields: per line a section with its Rate and its Warehouse, each read-only when it
	 * cannot change, and a note under them saying why. */
	ns.dialog_fields = function (state) {
		const lines = (state && state.lines) || [];
		const company = state && state.company;
		const fields = [
			{
				fieldtype: "HTML",
				fieldname: "intro",
				options: `<p class="text-muted">${t(
					"Change a line's price or the warehouse it goes to. A line that was billed keeps its price, and a line that was received keeps its warehouse; the reason is shown under each field that can't change.",
				)}</p>`,
			},
		];
		lines.forEach((line, i) => {
			fields.push({
				fieldtype: "Section Break",
				fieldname: `line_${i}`,
				label: ns.heading(line),
			});
			fields.push({
				fieldtype: "Currency",
				fieldname: `rate_${i}`,
				label: t("Rate"),
				default: num(line.rate),
				precision: state.precision,
				read_only: line.rate_lock ? 1 : 0,
			});
			fields.push({ fieldtype: "Column Break", fieldname: `line_${i}_col` });
			fields.push({
				fieldtype: "Link",
				fieldname: `warehouse_${i}`,
				options: "Warehouse",
				label: t("Warehouse"),
				default: line.warehouse || "",
				read_only: line.warehouse_lock ? 1 : 0,
				get_query: () => ({ filters: { company: company, is_group: 0, disabled: 0 } }),
			});
			const note = ns.lock_note(line);
			if (note) {
				fields.push({ fieldtype: "Section Break", fieldname: `line_${i}_why` });
				fields.push({ fieldtype: "HTML", fieldname: `line_${i}_note`, options: note });
			}
		});
		return fields;
	};

	/** The changes to send, from the dialog's values: only the lines whose rate or warehouse differs
	 * from the order. Returns `{changes, problems}`; any problem means nothing is sent. */
	ns.build_changes = function (lines, values, precision) {
		const changes = [];
		const problems = [];
		(lines || []).forEach((line, i) => {
			// The line's stamp as the server read it: a stamp that moved since refuses the change.
			const change = { name: line.name };
			const rate = values ? values[`rate_${i}`] : undefined;
			if (!blank(rate)) {
				const value = Number(rate);
				if (!Number.isFinite(value)) {
					problems.push(t("{0}: the rate is not a number.", [label(line)]));
				} else if (value < 0) {
					problems.push(t("{0}: a rate can't be negative.", [label(line)]));
				} else if (fixed(value, precision) !== fixed(line.rate, precision)) {
					if (line.rate_lock) problems.push(`${label(line)}: ${line.rate_lock}`);
					else change.rate = Number(fixed(value, precision));
				}
			}
			const warehouse = values ? String(values[`warehouse_${i}`] || "").trim() : "";
			const before = String(line.warehouse || "").trim();
			if (warehouse !== before) {
				if (line.warehouse_lock) {
					problems.push(`${label(line)}: ${line.warehouse_lock}`);
				} else if (!warehouse) {
					problems.push(
						t("{0}: pick a warehouse; a line can't be left without one.", [
							label(line),
						]),
					);
				} else {
					change.warehouse = warehouse;
				}
			}
			if ("rate" in change || "warehouse" in change) {
				if (line.modified) change.modified = line.modified;
				changes.push(change);
			}
		});
		return { changes: problems.length ? [] : changes, problems };
	};

	function escape(text) {
		return frappe.utils && frappe.utils.escape_html
			? frappe.utils.escape_html(text || "")
			: text || "";
	}

	function open_dialog(frm, state) {
		const lines = state.lines || [];
		const dialog = new frappe.ui.Dialog({
			title: t("Change Price or Warehouse"),
			size: "large",
			fields: ns.dialog_fields(state),
			primary_action_label: t("Save changes"),
			primary_action(values) {
				const out = ns.build_changes(
					lines,
					values || dialog.get_values(true),
					state.precision,
				);
				if (out.problems.length) {
					frappe.msgprint({
						title: t("Nothing was changed"),
						message: out.problems.map(escape).join("<br>"),
						indicator: "orange",
					});
					return;
				}
				if (!out.changes.length) {
					frappe.show_alert({ message: t("Nothing changed."), indicator: "blue" }, 4);
					dialog.hide();
					return;
				}
				dialog.disable_primary_action && dialog.disable_primary_action();
				frappe
					.call({
						method: UPDATE,
						args: {
							purchase_order: frm.doc.name,
							changes: JSON.stringify(out.changes),
						},
						freeze: true,
						freeze_message: t("Saving…"),
					})
					.then(
						(r) => {
							const message = (r && r.message && r.message.message) || t("Saved.");
							dialog.hide();
							frappe.show_alert({ message: escape(message), indicator: "green" }, 8);
							frm.reload_doc();
						},
						() => {
							// Frappe has already shown the server's words. Keep the dialog to fix them.
							dialog.enable_primary_action && dialog.enable_primary_action();
						},
					);
			},
		});
		dialog.show();
		return dialog;
	}

	/** Ask the server what may change, then open the dialog, or say why nothing can. */
	ns.open = function (frm) {
		return frappe
			.call({ method: STATE, type: "GET", args: { purchase_order: frm.doc.name } })
			.then((r) => {
				const state = (r && r.message) || {};
				if (state.refusal) {
					frappe.msgprint({
						title: t("This order can't be changed"),
						message: escape(state.refusal),
						indicator: "orange",
					});
					return null;
				}
				if (!(state.lines || []).length) {
					frappe.msgprint({
						message: t("This order has no lines."),
						indicator: "orange",
					});
					return null;
				}
				if (ns.nothing_editable(state.lines)) {
					// One sentence, not a dialog of read-only fields.
					frappe.msgprint({
						title: t("This order can't be changed"),
						message: t(
							"Nothing on this order can change now: every line is billed or received. A received line's price can change only after its Purchase Receipt is canceled.",
						),
						indicator: "orange",
					});
					return null;
				}
				return open_dialog(frm, state);
			});
	};

	frappe.ui.form.on("Purchase Order", {
		refresh(frm) {
			if (!ns.can_offer(frm.doc, frm.has_perm && frm.has_perm("write"))) return;
			// Plain button, beside ERPNext's Update Items and this app's Receive Items.
			frm.add_custom_button(t("Change Price or Warehouse"), () => ns.open(frm));
		},
	});
})();
