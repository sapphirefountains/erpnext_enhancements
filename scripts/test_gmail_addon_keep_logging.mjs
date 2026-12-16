#!/usr/bin/env node
/**
 * The Gmail add-on's "Keep logging" (v1.928.0), executed rather than grepped.
 *
 * Loads the real `gmail_addon/Code.gs` through `gmail_addon_harness.mjs` and answers its ERPNext
 * calls with a fake. Pinned:
 *
 * - a thread with new emails offers the "Keep logging new emails on this thread" tick; Log with it
 *   ticked logs first and then asks ERPNext to `watch` the thread; without the tick it never does;
 * - a thread already logged by the person, with nothing new, offers a "Keep logging new emails"
 *   button, and a refusal (nothing of the thread is theirs) is said on the card;
 * - a kept-logged thread says where its new emails go and offers Stop; opening it, or Refresh, with
 *   new emails logs them first (`log` with `watched`, no Account or record: ERPNext decides), uploads
 *   their attachments, then draws the card from a fresh lookup;
 * - the catch-up sends bodies only for the emails the headers-only lookup marks new, never for one
 *   already in ERPNext or one taken out of it earlier (withdrawn), which only Log brings back;
 * - a kept-logged thread the lookup now skips (a blocked address joined it) sends no body at all: it
 *   asks ERPNext to `unwatch` it and says why; one whose destination the person can no longer open,
 *   or whose record now belongs to another Account (`reachable: false`), sends nothing;
 * - a closed destination is named as closed, and still caught up on open;
 * - a kept-logged thread in Spam is never logged on open (no log, no body), and the card says why;
 * - no other redraw catches up (Find, picking an Account), and a thread with nothing new sends no log;
 * - when ERPNext ends the watch (a record the person can no longer open, an email that failed to
 *   land), or refuses, the card says so and still draws, and what did land is still uploaded;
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
let inSpam = false;

const addon = loadAddon({
	onFetch(body) {
		sent.push(body);
		const answer = answers[body.action];
		return typeof answer === "function" ? answer(body.payload) : answer;
	},
	messages: () => thread,
	spam: () => inSpam,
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
assert.ok(texts(card).some((t) => t.includes("new emails can no longer be logged where this thread was logged")));
assert.ok(buttons(card).some((b) => b.fn === "onUnwatch"), "a watch that cannot be followed can still be stopped");

// --- 4. kept logged, a new email: logged on open, before the card ---------------------------------

const ATTACHMENT = { getName: () => "drawing.pdf", getSize: () => 2048, getBytes: () => [] };
thread = [message("m1"), message("m2"), message("m3", { getAttachments: () => [ATTACHMENT], getBody: () => "<p>New</p>" })];
let fresh = true;
answers = {
	lookup: () =>
		lookup({
			mine_count: fresh ? 2 : 3,
			new_count: fresh ? 1 : 0,
			watch: WATCH,
			messages: [
				{ message_id: "m1@acme.example", state: "logged", mine: true },
				{ message_id: "m2@acme.example", state: "logged", mine: true },
				{ message_id: "m3@acme.example", state: fresh ? "new" : "logged", mine: !fresh },
			],
		}),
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
assert.equal(caught.messages[2].body_html, "<p>New</p>", "the new email's body travels");
for (const m of caught.messages.slice(0, 2)) {
	assert.equal(m.body_html, undefined, "an email already in ERPNext travels without its body");
	assert.equal(m.body_text, undefined);
}
assert.deepEqual(plain(payloadOf("attach_file")).file_name, "drawing.pdf");
assert.ok(texts(card).some((t) => t.startsWith("Kept logged: 1 new email to PRJ-00010. Uploaded 1 attachment.")));
assert.equal(sent[3].payload.messages[2].body_html, undefined, "the second lookup sends headers only");
assert.equal(sent[0].payload.messages[2].body_html, undefined, "and so does the first: it decides what is new");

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
const NEW_M3 = [
	{ message_id: "m1@acme.example", state: "logged", mine: true },
	{ message_id: "m2@acme.example", state: "logged", mine: true },
	{ message_id: "m3@acme.example", state: "new" },
];
answers = {
	lookup: lookup({ mine_count: 2, new_count: 1, watch: WATCH, messages: NEW_M3 }),
	log: { ok: true, stopped: "permission", message: "Stopped keeping this thread logged. You cannot open that Project.", results: [], logged: 0, landed_on: null },
};
sent = [];
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup", "log", "lookup"]);
assert.ok(texts(card).some((t) => t.startsWith("Stopped keeping this thread logged.")));
answers.log = { ok: false, error: "rate_limited", message: "Too many requests in a short time. Wait a little and try again." };
card = addon.onGmailMessageOpen(event())[0];
assert.ok(texts(card).some((t) => t.startsWith("Too many requests")), "a refusal is said, and the card draws");

// An email that failed to land ends the watch; what did land is still uploaded, and both are said.
thread = [message("m1"), message("m2"), message("m3", { getAttachments: () => [ATTACHMENT] })];
answers = {
	lookup: lookup({ mine_count: 2, new_count: 1, watch: WATCH, messages: NEW_M3 }),
	log: {
		ok: true,
		stopped: "failed",
		message: "Stopped keeping this thread logged. An email of it could not be logged; press Log to try it yourself.",
		logged: 1,
		landed_on: { doctype: "Project", name: "PRJ-00010" },
		results: [{ message_id: "m3@acme.example", state: "landed", uploads: [{ name: "drawing.pdf", size: 2048, index: 0, accepted: true }] }],
	},
	attach_file: { ok: true },
};
sent = [];
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup", "log", "attach_file", "lookup"]);
assert.ok(texts(card).some((t) => t.startsWith("Kept logged: 1 new email to PRJ-00010. Uploaded 1 attachment. Stopped keeping this thread logged. An email")));

// A thread the lookup now skips: no body leaves Gmail; ERPNext is asked to stop, and the card says why.
answers = {
	lookup: () =>
		lookup({ status: "skip", reason: "blocked", new_count: 1, mine_count: 2, watch: sent.some((b) => b.action === "unwatch") ? null : WATCH, messages: NEW_M3 }),
	unwatch: { ok: true, stopped: 1 },
	log: () => assert.fail("a skipped thread must not be logged"),
};
sent = [];
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup", "unwatch", "lookup"]);
assert.deepEqual(plain(payloadOf("unwatch")), { thread_id: "thread-1" });
for (const b of sent) for (const m of b.payload.messages || []) assert.equal(m.body_html, undefined, "no body is sent");
assert.ok(texts(card).some((t) => t.startsWith("Stopped keeping this thread logged. Not logged: someone on this thread is at a blocked domain")));

// An email taken out of ERPNext earlier is new to the thread but never caught up: only Log adds it.
answers = {
	lookup: lookup({ mine_count: 2, new_count: 1, withdrawn_count: 1, watch: WATCH, messages: [NEW_M3[0], NEW_M3[1], { ...NEW_M3[2], withdrawn: true }] }),
	log: () => assert.fail("a withdrawn email must not be caught up"),
};
sent = [];
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup"]);
assert.ok(texts(card).includes("1 of them was taken out of ERPNext earlier. Log adds it back; keeping the thread logged never does."));
assert.ok(buttons(card).some((b) => b.fn === "onLog" && b.text === "Log 1 email"), "Log still offers it");

// Kept logged somewhere the person can no longer open: nothing is sent until they decide.
answers.lookup = lookup({ status: "unknown", account: null, account_choices: [], new_count: 1, watch: { ...WATCH, account: null, target: null }, messages: NEW_M3 });
sent = [];
addon.onGmailMessageOpen(event());
assert.deepEqual(actions(), ["lookup"]);
// The same when the Account opens but the record does not, or the record is now another Account's:
// ERPNext says it is out of reach, so no body leaves Gmail and the card says why.
answers.lookup = lookup({ mine_count: 2, new_count: 1, watch: { ...WATCH, target: null, reachable: false }, messages: NEW_M3 });
sent = [];
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup"], "an unreachable record gets no log and no body");
assert.ok(texts(card).some((t) => t.startsWith("Keep logging is on, but new emails can no longer be logged where this thread was logged")));
assert.ok(!texts(card).some((t) => t.includes("are logged to Acme Fountains")), "it does not claim the Account takes them");
assert.ok(buttons(card).some((b) => b.fn === "onUnwatch"));

// A closed destination is named as closed.
answers.lookup = lookup({ mine_count: 2, watch: { ...WATCH, target: { doctype: "Project", name: "PRJ-00010", status: "Completed", open: false } } });
card = addon.onGmailMessageOpen(event())[0];
assert.ok(
	texts(card).includes(
		"Keep logging is on: new emails on this thread are logged to PRJ-00010 (Completed) each time you open it. That record is closed; stop keeping the thread logged if it should not follow it there.",
	),
);
// And opening the thread still catches up to it: only the unattended hourly run skips a closed record
// (v1.929.0). Here the card says it is closed, and the person decides.
thread = [message("m1"), message("m2"), message("m3", { getBody: () => "<p>New</p>" })];
answers = {
	lookup: lookup({
		mine_count: 2,
		new_count: 1,
		watch: { ...WATCH, target: { doctype: "Project", name: "PRJ-00010", status: "Completed", open: false } },
		messages: [
			{ message_id: "m1@acme.example", state: "logged", mine: true },
			{ message_id: "m2@acme.example", state: "logged", mine: true },
			{ message_id: "m3@acme.example", state: "new", mine: false },
		],
	}),
	log: { ok: true, logged: 1, landed_on: { doctype: "Project", name: "PRJ-00010" }, results: [{ message_id: "m3@acme.example", state: "landed", uploads: [] }] },
};
sent = [];
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup", "log", "lookup"], "a closed record is caught up on open");
assert.equal(payloadOf("log").messages[2].body_html, "<p>New</p>");
assert.equal(payloadOf("log").hourly, undefined, "as a catch-up on open, not an hourly log");

// A thread in Spam is never kept logged on open: Gmail flagged it, and nobody clicked. No log, no
// body; the card says why, and Log is still there for the person to press.
inSpam = true;
thread = [message("m1"), message("m2"), message("m3", { getBody: () => "<p>Wire the deposit here</p>" })];
answers = {
	lookup: lookup({
		mine_count: 2,
		new_count: 1,
		watch: WATCH,
		messages: [
			{ message_id: "m1@acme.example", state: "logged", mine: true },
			{ message_id: "m2@acme.example", state: "logged", mine: true },
			{ message_id: "m3@acme.example", state: "new", mine: false },
		],
	}),
	log: () => assert.fail("a thread in Spam must not be logged on open"),
};
sent = [];
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(actions(), ["lookup"], "nothing but the headers-only lookup");
assert.equal(sent[0].payload.messages[2].body_html, undefined, "no body travels");
assert.ok(texts(card).includes("This thread is in Spam, so its new emails are not kept logged. Press Log if they are real."));
assert.ok(buttons(card).some((b) => b.fn === "onLog"), "Log is still offered");
// Refresh is a catch-up too, and skips it the same way.
sent = [];
addon.onRefresh(event({}, { account: "ACME" }));
assert.deepEqual(actions(), ["lookup"]);
inSpam = false;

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
		{ name: WATCH.name, thread_id: "18c2f0a1b2c3d4e5", subject: "Pump quote", logged_count: 2, last_logged: "2026-12-15 09:00:00" },
		{ name: "WET-ffffffffffffffffffff", thread_id: "18c2f0a1b2c3d4e6", subject: "", logged_count: 0, last_logged: "" },
	],
};
card = addon.onHomepage({});
const stops = buttons(card).filter((b) => b.fn === "onUnwatch");
assert.deepEqual(
	stops.map((b) => b.params),
	[
		{ home: "1", watch: WATCH.name, thread: "18c2f0a1b2c3d4e5" },
		{ home: "1", watch: "WET-ffffffffffffffffffff", thread: "18c2f0a1b2c3d4e6" },
	],
	"every kept-logged thread has its own Stop, which also takes it off the hourly list (v1.929.0)",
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
