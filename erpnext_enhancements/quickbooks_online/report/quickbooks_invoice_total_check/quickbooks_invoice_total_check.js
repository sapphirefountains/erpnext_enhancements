// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

/* eslint-disable */

// QuickBooks-linked Sales Invoices whose total differs from QuickBooks' own, and a button that
// rebuilds the Clean drafts among them from the QuickBooks data already stored. The why is in the
// report's Python docstring; the per-wave gate that reads it is G12 in the cutover runbook.

(function () {
	const REFRESH_METHOD = "erpnext_enhancements.quickbooks_online.core.api.refresh_drafts";
	// Rows per refresh_drafts request: the server refuses more than 50 (matching.MAX_REVIEW_ITEMS),
	// and the Record Matching page sends 20 at a time for the same reason it does here: each row
	// saves a document.
	const CHUNK = 20;

	/**
	 * frappe.call, settled on the promise it returns, so a chunk loop can never hang. Frappe v16's
	 * `error` callback is not called on a QueryTimeout or a Deadlock; the promise still rejects.
	 */
	function settle(args) {
		return new Promise((resolve) => {
			let pending;
			try {
				pending = frappe.call({ method: REFRESH_METHOD, args });
			} catch (e) {
				resolve({ ok: false });
				return;
			}
			if (!pending || typeof pending.then !== "function") {
				resolve({ ok: false });
				return;
			}
			pending.then(
				(data) => resolve({ ok: true, message: (data || {}).message || [] }),
				() => resolve({ ok: false }),
			);
		});
	}

	// The roles core.api.refresh_drafts itself requires (QBO_OPERATOR_ROLES). Anyone else would
	// only ever see the request refused, so they are not shown the button.
	const OPERATOR_ROLES = ["System Manager", "Accounts Manager"];

	function refreshable_rows(report) {
		return (report.data || []).filter((row) => row && row.refreshable && row.qbo_id && row.qbo_entity_type);
	}

	async function run_refresh(report, rows) {
		const tally = { refreshed: 0, still_differs: [], refused: [], not_sent: 0 };
		for (let start = 0; start < rows.length; start += CHUNK) {
			const chunk = rows.slice(start, start + CHUNK);
			frappe.show_progress(__("Rebuilding drafts"), start, rows.length, __("{0} of {1}", [start, rows.length]));
			const result = await settle({
				items: chunk.map((row) => ({ entity_type: row.qbo_entity_type, qbo_id: row.qbo_id })),
			});
			if (!result.ok) {
				// Stop rather than carry on blind: the rows not yet sent are listed, and pressing the
				// button again picks up whatever is still Clean and different.
				tally.not_sent = rows.length - start;
				break;
			}
			for (const item of result.message) {
				const label = item.qbo_id || "";
				if (!item.ok) {
					tally.refused.push(`${label}: ${item.error || __("refused")}`);
				} else if (item.action === "still_differs") {
					tally.still_differs.push(label);
				} else {
					tally.refreshed += 1;
				}
			}
		}
		frappe.hide_progress();
		show_tally(tally);
		report.refresh();
	}

	function show_tally(tally) {
		const esc = frappe.utils.escape_html;
		const lines = [`<p>${esc(__("{0} drafts rebuilt and now match QuickBooks.", [tally.refreshed]))}</p>`];
		if (tally.still_differs.length) {
			lines.push(
				`<p>${esc(
					__("{0} were rebuilt but still differ; they are now flagged on the Record Matching page: {1}", [
						tally.still_differs.length,
						tally.still_differs.join(", "),
					]),
				)}</p>`,
			);
		}
		if (tally.refused.length) {
			lines.push(`<p>${esc(__("{0} were refused and left as they were:", [tally.refused.length]))}</p>`);
			lines.push(`<ul>${tally.refused.map((line) => `<li>${esc(line)}</li>`).join("")}</ul>`);
		}
		if (tally.not_sent) {
			lines.push(
				`<p>${esc(
					__("The run stopped on a failed request; {0} drafts were not sent. Press the button again to continue.", [
						tally.not_sent,
					]),
				)}</p>`,
			);
		}
		frappe.msgprint({ title: __("Refresh Clean drafts"), message: lines.join(""), wide: true });
	}

	function refresh_clean_drafts(report) {
		const rows = refreshable_rows(report);
		if (!rows.length) {
			frappe.msgprint(__("No Clean draft in this list differs from QuickBooks."));
			return;
		}
		frappe.confirm(
			__(
				"Rebuild {0} draft invoices from the QuickBooks data already stored? Drafts only: nothing is submitted, and QuickBooks is not contacted.",
				[rows.length],
			),
			() => run_refresh(report, rows),
		);
	}

	frappe.query_reports["QuickBooks Invoice Total Check"] = {
		filters: [
			{
				fieldname: "from_date",
				label: __("From Date"),
				fieldtype: "Date",
				default: frappe.datetime.get_today().slice(0, 4) + "-01-01",
				reqd: 1,
			},
			{
				fieldname: "to_date",
				label: __("To Date"),
				fieldtype: "Date",
				default: frappe.datetime.get_today(),
				reqd: 1,
			},
			{
				fieldname: "status",
				label: __("Invoice Status"),
				fieldtype: "Select",
				options: ["Draft", "Submitted", "Draft and Submitted"].join("\n"),
				default: "Draft",
				reqd: 1,
			},
			{
				fieldname: "only_mismatches",
				label: __("Only Totals That Differ"),
				fieldtype: "Check",
				default: 1,
			},
		],

		onload(report) {
			if (frappe.user.has_role(OPERATOR_ROLES)) {
				report.page.add_inner_button(__("Refresh Clean drafts"), () => refresh_clean_drafts(report));
			}
		},
	};
})();
