#!/usr/bin/env node
/**
 * The Visit Review page's history screen (v1.849.0), run against its REAL script.
 *
 * Loads sapphire_maintenance/page/visit_review/visit_review.js into a vm context with a fake
 * Desk, takes its VisitReview class, and runs its real methods on an instance whose drawing
 * targets are recorders. Pinned:
 *
 *   - everything a person typed or a record holds is escaped: the send-back note, the site, the
 *     names, the visit's own name, the invoice;
 *   - a technician sent to the queue or the follow-ups lands on the history, in place of the
 *     entry (so Back does not bounce), and a reviewer is not redirected;
 *   - Back from a visit opened from the history is the browser's Back, and its button says so;
 *     a technician's visit opened from a link goes back to the history by route;
 *   - after a decision on a visit opened from the history, with nothing else waiting, the page
 *     goes Back to the history rather than stacking a new entry;
 *   - the list reloads as deep as it was read, an answer to a superseded request is dropped, and
 *     Load more never shows a visit twice.
 *
 * Run: node scripts/test_visit_review_history.js
 */

"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const FILE = path.join(
	__dirname,
	"..",
	"erpnext_enhancements",
	"sapphire_maintenance",
	"page",
	"visit_review",
	"visit_review.js"
);

let checks = 0;
let failures = 0;
function check(label, actual, expected) {
	checks += 1;
	const a = JSON.stringify(actual);
	const e = JSON.stringify(expected);
	if (a !== e) {
		failures += 1;
		console.log(`  FAIL ${label}\n    expected ${e}\n    actual   ${a}`);
	}
}
function ok(label, value) {
	check(label, !!value, true);
}

// frappe.utils.escape_html, as Frappe writes it.
function escape_html(txt) {
	const map = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "/": "&#x2F;", "`": "&#x60;", "=": "&#x3D;" };
	return String(txt).replace(/[&<>"'`=/]/g, (c) => map[c]);
}

function makeDesk(roles) {
	const desk = { routes: [], replaced: [], back: 0, calls: [], alerts: [] };
	const frappe = {
		pages: { "visit-review": {} },
		route_flags: {},
		user: { has_role: (rl) => (Array.isArray(rl) ? rl : [rl]).some((r) => roles.includes(r)) },
		utils: { escape_html },
		datetime: { str_to_user: (v) => `user(${v})` },
		get_route: () => desk.route,
		set_route: (route) => {
			(frappe.route_flags.replace_route ? desk.replaced : desk.routes).push(route);
		},
		show_alert: (opts) => desk.alerts.push(opts),
		call: (opts) => {
			desk.calls.push(opts);
			return new Promise((resolve, reject) => desk.calls[desk.calls.length - 1].settle = { resolve, reject });
		},
	};
	const sandbox = {
		frappe,
		__: (text, args) => String(text).replace(/\{(\d+)\}/g, (m, i) => (args && args[i] != null ? args[i] : m)),
		cint: (v) => parseInt(v, 10) || 0,
		format_currency: (v) => `$${v}`,
		window: { history: { back: () => (desk.back += 1) } },
		console,
		setTimeout,
		clearTimeout,
	};
	const context = vm.createContext(sandbox);
	vm.runInContext(fs.readFileSync(FILE, "utf-8"), context, { filename: FILE });
	const VisitReview = vm.runInContext("VisitReview", context);
	const vr = Object.create(VisitReview.prototype);
	vr.page = { set_title: (t) => (desk.title = t) };
	vr.reviewer = !!frappe.user.has_role(["Maintenance Reviewer", "Maintenance Supervisor", "System Manager"]);
	vr.came_from = null;
	vr.history_filters = { from_date: "", to_date: "", outcome: "", reviewer: "", technician: "", site: "" };
	vr.history_rows = [];
	vr.history_open = new Set();
	vr.history_seq = 0;
	// Drawing targets are recorders.
	const shown = [];
	vr.show_queue = () => shown.push("queue");
	vr.show_follow_ups = () => shown.push("follow-ups");
	vr.show_visit = (name) => shown.push(`visit:${name}`);
	const list = { html: (h) => ((desk.list = h), list), find: () => ({ on() {} }) };
	vr.$body = { find: () => list, html: (h) => (desk.body = h) };
	return { vr, desk, frappe, shown };
}

const NASTY = '<img src=x onerror="alert(1)">';

async function main() {
	// ------------------------------------------------------------------ escaping
	{
		const { vr } = makeDesk(["Maintenance Reviewer"]);
		const events = [
			{ kind: "submitted", at: "2026-11-03 08:00:00", by_name: NASTY, again: false },
			{ kind: "sent_back", at: "2026-11-03 08:10:00", by_name: "Noah", note: `fix ${NASTY}` },
			{ kind: "note", at: "2026-11-03 10:00:00", by_name: "Noah", note: NASTY },
			{ kind: "chemicals", at: "2026-11-26 13:37:54", by_name: "Lena", text: NASTY },
			{ kind: "copied", at: "2026-12-14 09:05:00", by_name: NASTY, text: `the work done on ${NASTY}` },
			{ kind: "client_signed", at: "2026-11-03 07:55:00", by_name: NASTY, method: "By email" },
			{ kind: "sign_off_sent", at: "2026-11-19 16:05:00", by_name: "Kurt", status: NASTY },
			{ kind: "technician_signed", at: "2026-11-02 14:00:00", by_name: NASTY },
		];
		const html = vr.timeline_html(events);
		check("no raw tag from any event", html.includes("<img"), false);
		ok("the note is shown, escaped", html.includes("fix &lt;img"));
		ok("a sent-back note is quoted", html.includes("“fix &lt;img"));
		ok("the time is the user's format", html.includes("user(2026-11-03 08:10:00)"));
		ok("resubmitted reads as again", vr.event_html({ kind: "submitted", by_name: "A", again: true }).includes("again"));
		ok("an empty history says so", vr.timeline_html([]).includes("Nothing recorded"));
		ok(
			"Apply to all fountains reads as such, escaped",
			html.includes("used Apply to all fountains: the work done on &lt;img")
		);

		const row = {
			name: `V-${NASTY}`,
			site: NASTY,
			visit_label: NASTY,
			visit_date: "2026-11-02",
			technician_name: NASTY,
			crew: [NASTY],
			state: "draft",
			decision: { kind: "sent_back", at: "2026-11-20 09:00:00", by_name: NASTY },
			days_in_review: 1,
			send_backs: 2,
			out_of_range: true,
			client_sign_off: "emailed",
			sales_invoice: `SINV-${NASTY}`,
			events,
		};
		const card = vr.history_card_html(row);
		check("no raw tag on the card", card.includes("<img"), false);
		ok("the open link is the visit's route, encoded", card.includes(`href="/desk/visit-review/${encodeURIComponent(row.name)}"`));
		ok("the card carries the visit's name as data", card.includes(`data-hist="V-&lt;img`));
		ok("sent back twice", card.includes("Sent back 2 times"));
		ok("back with the technician", card.includes("Back with the technician"));
		ok("one day in review", card.includes("1 day in review"));
		ok("the timeline is hidden until opened", card.includes('class="vr-hist-events" hidden'));
		vr.history_open.add(row.name);
		check("an opened card stays open when redrawn", vr.history_card_html(row).includes('class="vr-hist-events" hidden'), false);
		const approved = vr.history_card_html(Object.assign({}, row, { decision: { kind: "approved", at: "2026-11-26 13:37:55", by_name: "Lena" }, state: "approved", days_in_review: 0, send_backs: 0, client_sign_off: "" }));
		ok("approved by whom and when", approved.includes("Approved by Lena, user(2026-11-26)"));
		ok("decided the same day", approved.includes("Decided the day it was sent"));
		ok("no signature says so", approved.includes("Client did not sign"));
	}

	// ------------------------------------------------------------------ routing
	{
		const { vr, desk, shown } = makeDesk(["Maintenance User"]);
		vr.show_history = () => shown.push("history");
		desk.route = ["visit-review"];
		vr.handle_route();
		check("a technician sent to the queue lands on the history, in place", desk.replaced, [["visit-review", "history"]]);
		check("and nothing is drawn for the queue", shown, []);
		desk.route = ["visit-review", "follow-ups"];
		vr.handle_route();
		check("nor for the follow-ups", desk.replaced.length, 2);
		desk.route = ["visit-review", "history"];
		vr.handle_route();
		desk.route = ["visit-review", "PRJ-1-V001"];
		vr.handle_route();
		check("the history and a visit are drawn", shown, ["history", "visit:PRJ-1-V001"]);
		check("no entry was pushed", desk.routes, []);

		// A technician's visit opened from a link: Back goes to the history by route.
		vr.came_from = null;
		vr.back_to_list();
		check("to the history by route", desk.routes, [["visit-review", "history"]]);
	}
	{
		const { vr, desk, shown } = makeDesk(["Maintenance Reviewer"]);
		vr.show_history = () => shown.push("history");
		desk.route = ["visit-review"];
		vr.handle_route();
		desk.route = ["visit-review", "follow-ups"];
		vr.handle_route();
		check("a reviewer is not redirected", shown, ["queue", "follow-ups"]);
		check("nothing replaced", desk.replaced, []);

		// Opened from the history: Back is the browser's.
		vr.came_from = "history";
		vr.back_to_list();
		check("Back from the history is the browser's", desk.back, 1);
		vr.came_from = null;
		vr.back_to_list();
		check("from nowhere, to the queue by route", desk.routes, [["visit-review"]]);

		// After a decision on a visit opened from the history, with nothing else waiting.
		vr.came_from = "history";
		vr.decided({ message: { next: null } }, "Approved.");
		check("back to the history by Back", desk.back, 2);
		check("the page forgets where it came from", vr.came_from, null);
		// ... and with another visit waiting: that one in place of this one.
		vr.came_from = "history";
		vr.decided({ message: { next: "PRJ-2-V001" } }, "Approved.");
		check("the next waiting replaces this entry", desk.replaced, [["visit-review", "PRJ-2-V001"]]);
		check("its list is still the entry behind", vr.came_from, "history");
	}

	// ------------------------------------------------------------------ loading
	{
		const { vr, desk } = makeDesk(["Maintenance Reviewer"]);
		vr.current = "history";
		vr.fill_history_options = () => {};
		vr.render_history_list = () => (desk.drawn = (desk.drawn || 0) + 1);
		vr.history_rows = new Array(120).fill({ name: "x" });
		vr.load_history(false);
		check("reloads as deep as it was read", desk.calls[0].args.page_length, 120);
		check("from the top", desk.calls[0].args.start, 0);
		check("the endpoint", desk.calls[0].method, "erpnext_enhancements.api.maintenance_review.get_review_history");
		vr.load_history(true);
		check("the next page starts under the rows drawn", [desk.calls[1].args.start, desk.calls[1].args.page_length], [120, 50]);
		vr.history_filters.site = "plaza";
		vr.history_rows = [];
		vr.load_history(false);
		check("the filters are sent", desk.calls[2].args.site, "plaza");
		check("a fresh list asks for one page", desk.calls[2].args.page_length, 50);
		// The first answer arrives last: dropped.
		desk.calls[0].settle.resolve({ message: { rows: [{ name: "stale" }], total: 1 } });
		desk.calls[2].settle.resolve({ message: { rows: [{ name: "fresh" }], total: 1 } });
		await new Promise((r) => setImmediate(r));
		check("only the newest answer is drawn", vr.history_rows.map((r) => r.name), ["fresh"]);
		check("drawn once", desk.drawn, 1);
		// A decision since the first page pushed "fresh" down into the next one: shown once.
		vr.load_history(true);
		desk.calls[3].settle.resolve({ message: { rows: [{ name: "fresh" }, { name: "older" }], total: 3 } });
		await new Promise((r) => setImmediate(r));
		check("Load more never repeats a visit", vr.history_rows.map((r) => r.name), ["fresh", "older"]);
	}

	console.log(`${checks - failures}/${checks} checks passed`);
	if (failures) process.exit(1);
}

main().catch((e) => {
	console.error(e);
	process.exit(1);
});
