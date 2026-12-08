/*
 * The Quotes overview (v1.889.0), drawn: every quotation of a deal or a project on one screen, which
 * went out, to whom, and which one the customer answered. Pure: a payload from
 * erpnext_enhancements.estimating.quotes_overview in, an HTML string out, so scripts/test_quotes_overview.mjs
 * runs it under node. The Desk half (fetching, mounting, the dialog) is public/js/quotes_overview.bundle.js.
 *
 * Every word the server sent, and every name, address and note in it, goes through esc(): a customer's
 * email address or a lost-reason someone typed is page text, never markup.
 *
 * `h` is what only the Desk knows how to do, injected so this file stays testable:
 *   h.link(doctype, name)   an <a> to the record (already escaped)
 *   h.date(iso)             a date in the user's format
 *   h.when(iso)             a date and time in the user's format
 *   h.money(value, ccy)     an amount in its currency
 */

import { esc } from "../sf_kit/esc.js";
import { chip } from "../sf_kit/chip.js";
import { __ } from "../sf_kit/t.js";

const SHOWN_ADDRESSES = 3;

const HIDDEN_AMOUNT = "—";

// Nothing to report is plain muted text: a coloured pill says "something happened".
const plain = (text) => (text ? `<span class="sf-qo-plain">${esc(text)}</span>` : "");

export function status_cell(row, h) {
	const status = row.status || {};
	const detail = status.key === "lost" && status.detail ? status.detail : "";
	const valid =
		status.key === "expired" && row.valid_till ? __("Valid until {0}", [h.date(row.valid_till)]) : "";
	return (
		chip(__(status.label || ""), status.tone) +
		(detail ? `<div class="sf-qo-note">${esc(detail)}</div>` : "") +
		(valid ? `<div class="sf-qo-note">${esc(valid)}</div>` : "")
	);
}

export function sent_cell(row, h) {
	const sent = row.sent || {};
	const tone = { sent: "good", failed: "danger", pending: "warn", partial: "warn", blocked: "warn" }[sent.state] || "neutral";
	let html = sent.state === "none" ? plain(__(sent.label || "")) : chip(__(sent.label || ""), tone);
	if (sent.last_on) {
		html += `<div class="sf-qo-note">${esc(h.when(sent.last_on))}</div>`;
	}
	const to = sent.to || [];
	if (to.length) {
		const shown = to.slice(0, SHOWN_ADDRESSES).map(esc).join(", ");
		const more = to.length > SHOWN_ADDRESSES ? ` ${esc(__("+{0} more", [to.length - SHOWN_ADDRESSES]))}` : "";
		html += `<div class="sf-qo-note" title="${esc(to.join(", "))}">${esc(__("To"))} ${shown}${more}</div>`;
	}
	if (sent.count > 1) {
		html += `<div class="sf-qo-note">${esc(__("{0} emails in all", [sent.count]))}</div>`;
	}
	if (sent.note) {
		html += `<div class="sf-qo-note">${esc(__(sent.note))}</div>`;
	}
	return html;
}

export function response_cell(row, h) {
	const response = row.response || {};
	const tone = { accepted: "good", rejected: "danger" }[response.state] || "neutral";
	let html = response.state === "none" ? plain(__(response.label || "")) : chip(__(response.label || ""), tone);
	if (response.state !== "none" && !response.recorded) {
		html += `<div class="sf-qo-note">${esc(__("Worked out from the record, not recorded by anyone"))}</div>`;
	}
	if (response.on) html += `<div class="sf-qo-note">${esc(h.when(response.on))}</div>`;
	if (response.by) html += `<div class="sf-qo-note">${esc(response.by)}</div>`;
	if (response.note) html += `<div class="sf-qo-note">${esc(response.note)}</div>`;
	return html;
}

export function row_html(row, data, h) {
	const total = data.show_amounts
		? row.grand_total === null || row.grand_total === undefined
			? HIDDEN_AMOUNT
			: esc(h.money(row.grand_total, row.currency))
		: HIDDEN_AMOUNT;
	const accepted = row.response && row.response.state === "accepted" && row.docstatus === 1;
	const muted = row.status && (row.status.key === "canceled" || row.status.key === "draft");
	const classes = ["sf-qo-row", accepted ? "sf-qo-row--accepted" : "", muted ? "sf-qo-row--muted" : ""]
		.filter(Boolean)
		.join(" ");
	const flags = (row.flags || []).map((f) => `<div class="sf-qo-flag">${esc(__(f))}</div>`).join("");
	const issued = row.issued_on
		? `<div>${esc(row.issued_by || "")}</div><div class="sf-qo-note">${esc(h.when(row.issued_on))}</div>`
		: `<div>${esc(row.issued_by || "")}</div>`;
	const customer = row.customer_name ? `<div class="sf-qo-note">${esc(row.customer_name)}</div>` : "";
	const cell = (label, html, extra = "") =>
		`<td data-label="${esc(__(label))}"${extra}><div class="sf-qo-cell">${html}</div></td>`;
	return `<tr class="${classes}" data-quotation="${esc(row.name)}">
		${cell("Quotation", `<strong>${h.link("Quotation", row.name)}</strong>${customer}${flags}`)}
		${cell("Status", status_cell(row, h))}
		${cell("Total", total, ' class="sf-qo-num"')}
		${cell("Valid until", row.valid_till ? esc(h.date(row.valid_till)) : HIDDEN_AMOUNT)}
		${cell("Issued", issued)}
		${cell("Sent", sent_cell(row, h))}
		${cell("Customer's answer", response_cell(row, h))}
	</tr>`;
}

export function group_title(group, h) {
	if (!group.estimate) return esc(__("Not from an estimate"));
	const name = group.can_open ? h.link("Estimate", group.estimate) : esc(group.estimate);
	const revision = group.revision ? ` · ${esc(__("revision {0}", [group.revision]))}` : "";
	const status = group.estimate_status ? ` · ${esc(__(group.estimate_status))}` : "";
	return `${esc(__("Estimate"))} ${name}${revision}${status}`;
}

export function summary_html(data) {
	const s = data.summary || {};
	const parts = [
		esc(__("{0} quotations", [s.total || 0])),
		esc(__("{0} emailed", [s.emailed || 0])),
		(s.accepted || []).length
			? esc(__("Accepted: {0}", [s.accepted.join(", ")]))
			: esc(__("None shown as accepted")),
	];
	if ((s.rejected || []).length) parts.push(esc(__("Lost: {0}", [s.rejected.join(", ")])));
	const warnings = (s.warnings || []).map((w) => `<div class="sf-qo-warn">${esc(__(w))}</div>`).join("");
	return `<div class="sf-qo-summary">${parts.join(" · ")}</div>${warnings}`;
}

export function render(data, h) {
	if (!data || !data.rows || !data.rows.length) {
		return `<div class="sf-qo sf-qo-empty">${esc(__("No quotations yet."))}</div>`;
	}
	const notes = [];
	if (!data.show_amounts) {
		notes.push(esc(__("Amounts are hidden: you may not see a quotation's total.")));
	}
	if (data.truncated) {
		notes.push(esc(__("Showing the newest {0} quotations.", [data.max])));
	}
	const groups = data.groups
		.map((group) => {
			const title = data.groups.length > 1 || group.estimate
				? `<div class="sf-qo-group">${group_title(group, h)}</div>`
				: "";
			return `${title}<div class="sf-qo-scroll"><table class="sf-qo-table">
				<thead><tr>
					<th>${esc(__("Quotation"))}</th><th>${esc(__("Status"))}</th><th>${esc(__("Total"))}</th>
					<th>${esc(__("Valid until"))}</th><th>${esc(__("Issued"))}</th><th>${esc(__("Sent"))}</th>
					<th>${esc(__("Customer's answer"))}</th>
				</tr></thead>
				<tbody>${group.rows.map((row) => row_html(row, data, h)).join("")}</tbody>
			</table></div>`;
		})
		.join("");
	const note = notes.map((n) => `<div class="sf-qo-note">${n}</div>`).join("");
	return `<div class="sf-qo">${summary_html(data)}${note}${groups}</div>`;
}

export function failed_html(message) {
	return `<div class="sf-qo sf-qo-empty">${esc(message || __("The quotations could not be loaded."))}</div>`;
}
