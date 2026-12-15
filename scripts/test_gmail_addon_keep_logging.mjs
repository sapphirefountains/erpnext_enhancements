#!/usr/bin/env node
/**
 * The Gmail add-on's "Keep logging" (v1.927.0), executed rather than grepped.
 *
 * Loads the real `gmail_addon/Code.gs` through `gmail_addon_harness.mjs` and answers its ERPNext
 * calls with a fake. Pinned:
 *
 * - a thread with new emails offers the "Keep logging new emails on this thread" tick; Log with it
 *   ticked logs first and then asks ERPNext to `watch` the thread; without the tick it never does;
 * - a thread already logged by the person, with nothing new, offers a "Keep logging new emails"
 *   button, and a refusal (nothing of the thread is theirs) is said on the card;
 * - a kept-logged thread says where its new emails go and offers Stop; opening it, or Refresh, with
 *   new emails logs them first (`log` with `watched`, the bodies, and no Account or record: ERPNext
 *   decides), uploads their attachments, then draws the card from a fresh lookup;
 * - no other redraw catches up (Find, picking an Account), and a thread with nothing new sends no log;
 * - when ERPNext ends the watch (a blocked address, a record the person can no longer open), or
 *   refuses, the card says so and still draws;
 * - Stop sends the thread from the thread card and the row from the home card, which lists every
 *   kept-logged thread with its own Stop; Undo says when it ended keep logging.
 *
 * Run: node scripts/test_gmail_addon_keep_logging.mjs
 */

import assert from "node:assert/strict";

import { buttons, cardOf, event, field, items, loadAddon, message, plain, texts, toastOf } from "./gmail_addon_harness.mjs";

let answers = {};
let sent = [];
let thread = [message("m1"), message("m2")];

const addon = loadAddon({
	onFetch(body) {
		sent.push(body);
		const answer = answers[body.action];
		return typeof answer === "function" ? answer(body.payload) : answer;
	},
	messages: () => thread,
});

const actions = () => sent.map((b) => b.action);
const payloadOf = (action) => sent.find((b) => b.action === action).payload;

function lookup(over = {}) {
	return {
		ok: true,
		opted_in: true,
		status: "ready",
		messages: [],
		new_count: 0,
		logged_count: 0,
		mine_count: 0,
		account: { name: "ACME", title: "Acme Fountains" },
		account_choices: [{ name: "ACME", title: "Acme Fountains" }],
		contacts: [{ name: "CONT-1", title: "Pat Buyer" }],
		targets: [{ doctype: "Project", name: "PRJ-00010", status: "Active", title: "Plaza rebuild", via: null }],
		proposed: { doctype: "Project", name: "PRJ-00010", how: "thread", title: "Plaza rebuild", status: "Active" },
		caps: { max_file_bytes: 10485760, max_message_bytes: 26214400 },
		watch: null,
		...over,
	};
}

const WATCH = {
	name: "WET-0123456789abcdef0123",
	logged_count: 2,
	last_logged: "2026-12-15 09:00:00",
	account: { name: "ACME", title: "Acme Fountains" },
	target: { doctype: "Project", name: "PRJ-00010" },
};

// --- 1. new emails, no watch: the tick, and Log with it -------------------------------------------

answers = { lookup: lookup({ new_count: 2 }) };
sent = [];
let card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup"], "opening a thread nobody keeps logged logs nothing");
const tick = field(card, "keep_logging");
assert.ok(tick, "the Keep logging tick sits by Log");
assert.deepEqual(plain(items(tick)), [["Keep logging new emails on this thread", "1", false]], "never ticked for the person");
assert.ok(!buttons(card).some((b) => b.fn === "onUnwatch" || b.fn === "onWatch"));

answers = {
	lookup: lookup({ mine_count: 2, logged_count: 2 }),
	log: { ok: true, results: [], logged: 2, landed_on: { doctype: "Project", name: "PRJ-00010" } },
	watch: { ok: true, watching: true },
};
sent = [];
let response = addon.onLog(event({ target: "Project::PRJ-00010", keep_logging: "1" }, { account: "ACME" }));
assert.deepEqual(actions(), ["log", "watch", "lookup"], "log first, then watch, then the card");
assert.deepEqual(plain(payloadOf("watch")), { thread_id: "thread-1", subject: "Pump quote [PRJ-00010]" });
assert.match(toastOf(response), /Keep logging is on/);
sent = [];
addon.onLog(event({ target: "Project::PRJ-00010" }, { account: "ACME" }));
assert.ok(!actions().includes("watch"), "no tick, no watch");
// The watch is refused after the log landed: the log stands, the refusal is said.
answers.watch = { ok: false, error: "too_many", message: "You are keeping 50 threads logged, the most there can be. Stop one first." };
response = addon.onLog(event({ keep_logging: "1" }, { account: "ACME" }));
assert.match(toastOf(response), /Logged 0 emails to PRJ-00010\. You are keeping 50 threads logged/);

// --- 2. logged, nothing new, no watch: the button ---------------------------------------------------

answers = { lookup: lookup({ mine_count: 2, logged_count: 2 }), watch: { ok: false, error: "not_logged", message: "Log an email of this thread first." } };
card = addon.onGmailMessageOpen(event())[0];
assert.equal(field(card, "keep_logging"), undefined, "nothing new to log: no tick");
const keep = buttons(card).find((b) => b.fn === "onWatch");
assert.deepEqual([keep.text, keep.params], ["Keep logging new emails", { account: "ACME" }]);
sent = [];
card = cardOf(addon.onWatch(event({}, { account: "ACME" })));
assert.deepEqual(plain(payloadOf("watch")), { thread_id: "thread-1", subject: "Pump quote [PRJ-00010]" });
assert.ok(texts(card).some((t) => t.includes("Log an email of this thread first.")), "a refusal is said on the card");

// --- 3. kept logged, nothing new: the sentence and Stop, and no log -----------------------------

answers = { lookup: lookup({ mine_count: 2, logged_count: 2, watch: WATCH }) };
sent = [];
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup"], "nothing new: nothing logged");
assert.ok(texts(card).some((t) => t === "Keep logging is on: new emails on this thread are logged to PRJ-00010 each time you open it."));
assert.equal(field(card, "keep_logging"), undefined);
assert.ok(!buttons(card).some((b) => b.fn === "onWatch"));
const stop = buttons(card).find((b) => b.fn === "onUnwatch");
assert.deepEqual([stop.text, stop.params], ["Stop keeping it logged", { account: "ACME" }]);
// Kept logged to the Account alone, and kept logged somewhere the person can no longer open.
answers.lookup = lookup({ watch: { ...WATCH, target: null } });
card = addon.onGmailMessageOpen(event())[0];
assert.ok(texts(card).some((t) => t.includes("are logged to Acme Fountains each time")));
answers.lookup = lookup({ status: "unknown", account: null, account_choices: [], watch: { ...WATCH, account: null, target: null } });
card = addon.onGmailMessageOpen(event())[0];
assert.ok(texts(card).some((t) => t.includes("you can no longer open where this thread was logged")));
assert.ok(buttons(card).some((b) => b.fn === "onUnwatch"), "a watch that cannot be followed can still be stopped");

// --- 4. kept logged, a new email: logged on open, before the card ---------------------------------

const ATTACHMENT = { getName: () => "drawing.pdf", getSize: () => 2048, getBytes: () => [] };
thread = [message("m1"), message("m2"), message("m3", { getAttachments: () => [ATTACHMENT], getBody: () => "<p>New</p>" })];
let fresh = true;
answers = {
	lookup: () => lookup({ mine_count: fresh ? 2 : 3, new_count: fresh ? 1 : 0, watch: WATCH }),
	log: (p) => {
		fresh = false;
		return {
			ok: true,
			logged: 1,
			landed_on: { doctype: "Project", name: "PRJ-00010" },
			results: [
				{ message_id: "m1@acme.example", state: "logged" },
				{ message_id: "m2@acme.example", state: "logged" },
				{ message_id: "m3@acme.example", state: "landed", uploads: [{ name: "drawing.pdf", size: 2048, index: 0, accepted: true }] },
			],
		};
	},
	attach_file: { ok: true },
};
sent = [];
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup", "log", "attach_file", "lookup"], "log, upload, then a fresh lookup for the card");
const caught = payloadOf("log");
assert.equal(caught.watched, 1);
assert.equal(caught.thread_id, "thread-1");
assert.equal("account" in caught, false, "ERPNext decides where: no Account is sent");
assert.equal("target" in caught, false, "and no record");
assert.equal(caught.messages.length, 3);
assert.equal(caught.messages[2].body_html, "<p>New</p>", "the bodies travel, as with Log");
assert.deepEqual(plain(payloadOf("attach_file")).file_name, "drawing.pdf");
assert.ok(texts(card).some((t) => t.startsWith("Kept logged: 1 new email to PRJ-00010. Uploaded 1 attachment.")));
assert.equal(sent[3].payload.messages[2].body_html, undefined, "the second lookup sends headers only");

// Refresh catches up the same way; Find and an Account pick do not.
fresh = true;
sent = [];
cardOf(addon.onRefresh(event({}, { account: "" })));
assert.deepEqual(actions(), ["lookup", "log", "attach_file", "lookup"]);
for (const redraw of [() => addon.onFindRecords(event({ record_kind: "all" }, { account: "ACME" })), () => addon.onPickAccount(event({}, { account: "ACME" }))]) {
	fresh = true;
	sent = [];
	answers.records = { ok: true, items: [], more: false, open_count: 0, closed_count: 0 };
	redraw();
	assert.ok(!actions().includes("log"), "only opening the thread and Refresh catch up");
}

// --- 5. ERPNext ends the watch, or refuses: said, and the card still draws ---------------------------

thread = [message("m1"), message("m2"), message("m3")];
answers = {
	lookup: lookup({ mine_count: 2, new_count: 1, watch: WATCH }),
	log: { ok: true, stopped: "blocked", message: "Stopped keeping this thread logged. This thread is not logged: it includes a blocked address.", results: [], logged: 0, landed_on: null },
};
sent = [];
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup", "log", "lookup"]);
assert.ok(texts(card).some((t) => t.startsWith("Stopped keeping this thread logged.")));
answers.log = { ok: false, error: "rate_limited", message: "Too many requests in a short time. Wait a little and try again." };
card = addon.onGmailMessageOpen(event())[0];
assert.ok(texts(card).some((t) => t.startsWith("Too many requests")), "a refusal is said, and the card draws");

// --- 6. Stop, from the thread and from home; Undo -----------------------------------------------------

answers = { lookup: lookup({ mine_count: 2 }), unwatch: { ok: true, stopped: 1 }, mine: { ok: true, opted_in: true, can_opt_in: true, items: [], watching: [] } };
sent = [];
response = addon.onUnwatch(event({}, { account: "ACME" }));
assert.deepEqual(plain(payloadOf("unwatch")), { thread_id: "thread-1" });
assert.match(toastOf(response), /^Stopped\. New emails on that thread are no longer logged for you\./);
sent = [];
response = addon.onUnwatch({ commonEventObject: { parameters: { home: "1", watch: WATCH.name } } });
assert.deepEqual(plain(payloadOf("unwatch")), { name: WATCH.name }, "home has no open thread: the row is named");
assert.ok(actions().includes("mine"), "and home redraws");

answers.mine = {
	ok: true,
	opted_in: true,
	can_opt_in: true,
	items: [],
	watching: [
		{ name: WATCH.name, subject: "Pump quote", logged_count: 2, last_logged: "2026-12-15 09:00:00" },
		{ name: "WET-ffffffffffffffffffff", subject: "", logged_count: 0, last_logged: "" },
	],
};
card = addon.onHomepage({});
const stops = buttons(card).filter((b) => b.fn === "onUnwatch");
assert.deepEqual(
	stops.map((b) => b.params),
	[{ home: "1", watch: WATCH.name }, { home: "1", watch: "WET-ffffffffffffffffffff" }],
	"every kept-logged thread has its own Stop",
);
answers.mine.watching = [];
card = addon.onHomepage({});
assert.ok(!buttons(card).some((b) => b.fn === "onUnwatch"), "no section when nothing is kept logged");

answers = { lookup: lookup(), undo: { ok: true, removed: 2, stopped_watching: 1 } };
response = addon.onUndoThread(event({}, { account: "ACME" }));
assert.match(toastOf(response), /Removed 2 emails from ERPNext\. Gmail still has them\. Keep logging is off for this thread\./);
answers.undo = { ok: true, removed: 1, stopped_watching: 0 };
answers.mine = { ok: true, opted_in: true, can_opt_in: true, items: [], watching: [] };
response = addon.onUndoOne({ commonEventObject: { parameters: { message_id: "m1@acme.example" } } });
assert.equal(toastOf(response), "Removed from ERPNext. Gmail still has it.");

console.log("gmail add-on keep logging: all checks passed");
