#!/usr/bin/env node
/**
 * The Gmail add-on's hourly check of kept-logged threads (v1.928.0), executed rather than grepped.
 *
 * Loads the real `gmail_addon/Code.gs` through `gmail_addon_harness.mjs`, with a fake trigger API
 * (ScriptApp), a fake Gmail advanced service and a fake ERPNext. Pinned:
 *
 * - inert while ERPNext's hourly switch is off: no trigger is made or even listed, and the cards say
 *   "each time you open it" only; without the script.scriptapp scope the cards still draw;
 * - with it on, opening a kept-logged thread (or the home card) keeps exactly one hourly trigger,
 *   `onWatchTick`, every hour, and the card says so;
 * - a run asks ERPNext which threads to check, reads exactly those through
 *   `Gmail.Users.Threads.get` (and their attachments through `Users.Messages.Attachments.get`),
 *   nothing else of the mailbox; asks `lookup` which emails are new; logs only those, with their
 *   bodies and as `watched` and `hourly`, sending no Account or record; uploads their attachments
 *   and never an inline image; leaves drafts and trashed messages alone;
 * - Gmail API messages are read as GmailApp would give them: headers, the date, HTML or plain text
 *   (in its charset, base64url without padding), attachments;
 * - the trigger deletes itself when ERPNext says there is nothing it may do (hourly off, capture off,
 *   no threads, a refused sign-in) and stays on a passing error; a run stops at its time budget;
 * - Stop, Undo and turning capture off delete it when no kept-logged thread is left;
 * - TEST_SITE_USERS sends only the people it names to the TEST site.
 *
 * Run: node scripts/test_gmail_addon_hourly.mjs
 */

import assert from "node:assert/strict";

import { cardOf, event, loadAddon, plain, texts } from "./gmail_addon_harness.mjs";

// --- fakes -------------------------------------------------------------------------------------

const b64url = (text, encoding = "utf8") => Buffer.from(text, encoding).toString("base64url"); // unpadded
const bytes = (data) => Array.from(Buffer.from(String(data).replace(/=+$/, ""), "base64url"));

let triggers = [];
let scopeGranted = true;
let made = [];
let listed = 0;
const ScriptApp = {
	getIdentityToken: () => "header.payload.signature",
	getProjectTriggers() {
		listed++;
		if (!scopeGranted) throw new Error("You do not have permission to call ScriptApp.getProjectTriggers.");
		return triggers.slice();
	},
	deleteTrigger(t) {
		triggers = triggers.filter((x) => x !== t);
	},
	newTrigger(fn) {
		return {
			timeBased: () => ({
				everyHours: (hours) => ({
					create() {
						const t = { getHandlerFunction: () => fn, hours };
						triggers.push(t);
						made.push([fn, hours]);
						return t;
					},
				}),
			}),
		};
	},
};
const trigger = (fn = "onWatchTick") => ({ getHandlerFunction: () => fn, hours: 1 });

const header = (name, value) => ({ name, value });
const THREADS = {
	"t-a": {
		id: "t-a",
		messages: [
			{
				id: "g1",
				internalDate: String(Date.parse("2026-12-14T17:30:00Z")),
				labelIds: ["INBOX"],
				payload: {
					mimeType: "text/plain",
					headers: [header("From", "Pat Buyer <buyer@acme.example>"), header("To", "sales@sapphirefountains.com"), header("Subject", "Pump quote"), header("Message-ID", "<m1@acme.example>")],
					body: { size: 5, data: b64url("Hello") },
				},
			},
			{
				id: "g2",
				internalDate: String(Date.parse("2026-12-15T16:05:00Z")),
				labelIds: ["INBOX", "UNREAD"],
				payload: {
					mimeType: "multipart/mixed",
					headers: [
						header("From", "Pat Buyer <buyer@acme.example>"),
						header("To", "sales@sapphirefountains.com"),
						header("Cc", "site@acme.example"),
						header("Subject", "Re: Pump quote"),
						header("Message-Id", "<m2@acme.example>"),
						header("In-Reply-To", "<m1@acme.example>"),
						header("References", "<m1@acme.example>"),
					],
					parts: [
						{
							mimeType: "multipart/related",
							parts: [
								{
									mimeType: "multipart/alternative",
									parts: [
										{ mimeType: "text/plain", headers: [header("Content-Type", "text/plain; charset=UTF-8")], body: { size: 9, data: b64url("New reply") } },
										{ mimeType: "text/html", headers: [header("Content-Type", 'text/html; charset="UTF-8"')], body: { size: 16, data: b64url("<p>New reply</p>") } },
									],
								},
								{
									mimeType: "image/png",
									filename: "logo.png",
									headers: [header("Content-ID", "<logo>"), header("Content-Disposition", "inline; filename=logo.png")],
									body: { size: 300, attachmentId: "att-logo" },
								},
							],
						},
						{
							mimeType: "application/pdf",
							filename: "drawing.pdf",
							headers: [header("Content-Disposition", 'attachment; filename="drawing.pdf"')],
							body: { size: 7, attachmentId: "att-pdf" },
						},
					],
				},
			},
			{ id: "g3", internalDate: "0", labelIds: ["DRAFT"], payload: { mimeType: "text/plain", headers: [header("Message-ID", "<draft@sapphirefountains.com>")], body: { data: b64url("draft") } } },
		],
	},
	"t-b": {
		id: "t-b",
		messages: [
			{ id: "g4", internalDate: "1", labelIds: ["INBOX"], payload: { mimeType: "text/plain", headers: [header("From", "buyer@acme.example"), header("Message-ID", "<m4@acme.example>")], body: { data: b64url("Old") } } },
			{ id: "g5", internalDate: "2", labelIds: ["TRASH"], payload: { mimeType: "text/plain", headers: [header("Message-ID", "<m5@acme.example>")], body: { data: b64url("Gone") } } },
		],
	},
	"t-text": {
		id: "t-text",
		messages: [
			{
				id: "g6",
				internalDate: "3",
				labelIds: [],
				payload: { mimeType: "text/plain", headers: [header("Content-Type", "text/plain; charset=ISO-8859-1"), header("Message-ID", "<m6@acme.example>")], body: { data: b64url("Café <b>\r\nline two", "latin1") } },
			},
		],
	},
};
let gmailCalls = [];
const Gmail = {
	Users: {
		Threads: {
			get(user, id, opts) {
				gmailCalls.push(["Threads.get", user, id, opts && opts.format]);
				if (!THREADS[id]) throw new Error("Requested entity was not found.");
				return JSON.parse(JSON.stringify(THREADS[id]));
			},
		},
		Messages: {
			Attachments: {
				get(user, messageId, attachmentId) {
					gmailCalls.push(["Attachments.get", user, messageId, attachmentId]);
					return { data: b64url("%PDF-1.") };
				},
			},
		},
	},
};
const Utilities = {
	base64Encode: (data) => Buffer.from(data).toString("base64"),
	base64DecodeWebSafe: (data) => bytes(data),
	newBlob: (data) => ({ getDataAsString: (charset) => Buffer.from(data).toString(/^utf-?8$/i.test(charset || "UTF-8") ? "utf8" : "latin1") }),
};

let scriptProps = {};
let answers = {};
let sent = [];
let urls = [];
let logs = [];
const addon = loadAddon({
	onFetch(body, url) {
		sent.push(body);
		urls.push(url);
		const answer = answers[body.action];
		return typeof answer === "function" ? answer(body.payload) : answer;
	},
	globals: {
		ScriptApp,
		Gmail,
		Utilities,
		console: { log: (...a) => logs.push(a.join(" ")) },
		PropertiesService: {
			getScriptProperties: () => ({ getProperty: (k) => (k in scriptProps ? scriptProps[k] : null) }),
			getUserProperties: () => ({ getProperty: () => null, setProperty: () => {} }),
		},
	},
});
const actions = () => sent.map((b) => b.action);

function reset() {
	sent = [];
	urls = [];
	logs = [];
	made = [];
	listed = 0;
	gmailCalls = [];
}

const WATCH = { name: "WET-0123456789abcdef0123", logged_count: 0, last_logged: "", account: { name: "ACME", title: "Acme Fountains" }, target: { doctype: "Project", name: "PRJ-00010" } };
function lookup(over = {}) {
	return {
		ok: true,
		opted_in: true,
		status: "ready",
		messages: [],
		new_count: 0,
		logged_count: 2,
		mine_count: 2,
		account: { name: "ACME", title: "Acme Fountains" },
		account_choices: [{ name: "ACME", title: "Acme Fountains" }],
		contacts: [],
		targets: [],
		proposed: null,
		caps: { max_file_bytes: 10485760, max_message_bytes: 26214400 },
		watch: WATCH,
		hourly: false,
		...over,
	};
}
const HOME = (over = {}) => ({ ok: true, opted_in: true, can_opt_in: true, items: [], watching: [{ name: WATCH.name, subject: "Pump quote", logged_count: 0, last_logged: "" }], hourly: false, ...over });

// --- 1. inert while the switch is off ------------------------------------------------------------

answers = { lookup: lookup(), mine: HOME() };
reset();
let card = addon.onGmailMessageOpen(event())[0];
assert.equal(listed, 0, "hourly off: the add-on does not even list triggers");
assert.ok(texts(card).some((t) => t.endsWith("each time you open it.")));
assert.ok(!texts(card).some((t) => t.includes("once an hour")));
card = addon.onHomepage({});
assert.equal(listed, 0);
assert.ok(texts(card).some((t) => t.includes("Kept logged when you open the thread in Gmail.")));
assert.deepEqual(gmailCalls, [], "the cards never use the Gmail API");

// --- 2. on: one trigger, every hour ---------------------------------------------------------------

answers = { lookup: lookup({ hourly: true }), mine: HOME({ hourly: true }) };
reset();
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(made, [["onWatchTick", 1]]);
assert.ok(texts(card).some((t) => t === "Keep logging is on: new emails on this thread are logged to PRJ-00010 each time you open it, and about once an hour while Gmail is closed."));
addon.onGmailMessageOpen(event());
addon.onHomepage({});
assert.equal(triggers.length, 1, "opening again makes no second trigger");
triggers.push(trigger()); // two, from two panels at once
addon.onGmailMessageOpen(event());
assert.equal(triggers.filter((t) => t.getHandlerFunction() === "onWatchTick").length, 1, "a second one is removed");
// A thread nobody keeps logged makes no trigger, even with the switch on.
triggers = [];
answers.lookup = lookup({ hourly: true, watch: null });
reset();
addon.onGmailMessageOpen(event());
assert.equal(listed, 0);
// Without the script.scriptapp scope: no trigger, the card still draws, and claims nothing hourly.
answers.lookup = lookup({ hourly: true });
scopeGranted = false;
card = addon.onGmailMessageOpen(event())[0];
assert.ok(texts(card).some((t) => t.endsWith("each time you open it.")));
card = addon.onHomepage({});
assert.ok(texts(card).some((t) => t.includes("Kept logged when you open the thread in Gmail.")));
scopeGranted = true;

// --- 3. a run --------------------------------------------------------------------------------------

triggers = [trigger()];
answers = {
	watched: { ok: true, hourly: true, opted_in: true, total: 2, threads: [{ name: "WET-a", thread_id: "t-a" }, { name: "WET-b", thread_id: "t-b" }] },
	lookup: (p) =>
		p.thread_id === "t-a"
			? lookup({ hourly: true, new_count: 1, messages: [{ message_id: "m1@acme.example", state: "logged" }, { message_id: "m2@acme.example", state: "new" }] })
			: lookup({ hourly: true, messages: [{ message_id: "m4@acme.example", state: "logged" }] }),
	log: {
		ok: true,
		logged: 1,
		landed_on: { doctype: "Project", name: "PRJ-00010" },
		results: [
			{ message_id: "m1@acme.example", state: "logged" },
			{ message_id: "m2@acme.example", state: "landed", uploads: [{ name: "drawing.pdf", size: 7, index: 0, accepted: true }] },
		],
	},
	attach_file: { ok: true },
};
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup", "log", "attach_file", "lookup"]);
assert.deepEqual(
	gmailCalls,
	[
		["Threads.get", "me", "t-a", "full"],
		["Attachments.get", "me", "g2", "att-pdf"],
		["Threads.get", "me", "t-b", "full"],
	],
	"exactly the threads ERPNext named, and one attachment of one of their messages",
);
const asked = sent[1].payload;
assert.equal(asked.thread_id, "t-a");
assert.deepEqual(asked.messages.map((m) => m.message_id), ["m1@acme.example", "m2@acme.example"], "the draft is left out");
assert.equal(asked.messages[0].body_html, undefined, "lookup sends headers only");
const logged = sent[2].payload;
assert.equal(logged.watched, 1);
assert.equal(logged.hourly, 1);
assert.equal("account" in logged, false, "no Account");
assert.equal("target" in logged, false, "no record");
const [old, fresh] = logged.messages;
assert.equal(old.body_html, undefined, "an email already in ERPNext travels without its body");
assert.equal(fresh.body_html, "<p>New reply</p>");
assert.deepEqual(
	plain({ from: fresh.from, to: fresh.to, cc: fresh.cc, subject: fresh.subject, in_reply_to: fresh.in_reply_to, references: fresh.references, date: fresh.date, gmail_message_id: fresh.gmail_message_id }),
	{ from: "Pat Buyer <buyer@acme.example>", to: "sales@sapphirefountains.com", cc: "site@acme.example", subject: "Re: Pump quote", in_reply_to: "<m1@acme.example>", references: "<m1@acme.example>", date: "2026-12-15T16:05:00.000Z", gmail_message_id: "g2" },
);
assert.deepEqual(plain(fresh.attachments), [{ name: "drawing.pdf", size: 7, index: 0 }], "the inline logo is not an attachment");
const upload = sent[3].payload;
assert.deepEqual([upload.message_id, upload.file_name, Buffer.from(upload.content, "base64").toString()], ["m2@acme.example", "drawing.pdf", "%PDF-1."]);
assert.ok(logs.some((l) => l === "Keep logging, hourly: checked 2 of 2 threads, logged 1 email."));
assert.equal(triggers.length, 1, "a run with work keeps its trigger");

// GmailApp's view of a plain-text email in another charset.
const textThread = addon.apiThread_("t-text");
assert.equal(textThread.gmail[0].getPlainBody(), "Café <b>\r\nline two");
assert.equal(textThread.gmail[0].getBody(), "<div>Café &lt;b&gt;<br>line two</div>");
assert.equal(textThread.subject, "");

// A thread Gmail cannot give back is skipped; a thread ERPNext stops keeping is skipped too.
answers.watched = { ok: true, hourly: true, opted_in: true, total: 2, threads: [{ thread_id: "t-missing" }, { thread_id: "t-a" }] };
answers.log = { ok: true, stopped: "blocked", message: "Stopped keeping this thread logged.", results: [], logged: 0, landed_on: null };
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup", "log"]);
assert.ok(logs.some((l) => l.includes("could not be read from Gmail")));
assert.ok(logs.some((l) => l === "Keep logging, hourly: Stopped keeping this thread logged."));
assert.equal(triggers.length, 1);

// The time budget: a run past it checks nothing more.
const budget = addon.WATCH_TICK_SECONDS;
addon.WATCH_TICK_SECONDS = -1;
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched"]);
addon.WATCH_TICK_SECONDS = budget;

// --- 4. the trigger deletes itself when there is nothing it may do --------------------------------

for (const [answer, removed] of [
	[{ ok: true, hourly: false, opted_in: null, threads: [], total: 0 }, true],
	[{ ok: true, hourly: true, opted_in: false, threads: [], total: 0 }, true],
	[{ ok: true, hourly: true, opted_in: true, threads: [], total: 0 }, true],
	[{ ok: false, error: "invalid_token", message: "Your Google sign-in was not sent." }, true],
	[{ ok: false, error: "disabled", message: "Off." }, true],
	[{ ok: false, error: "hourly_off", message: "Off." }, true],
	[{ ok: false, error: "rate_limited", message: "Too many." }, false],
	[{ ok: false, error: "http_502", message: "ERPNext answered 502." }, false],
]) {
	triggers = [trigger(), trigger("somethingElse")];
	answers = { watched: answer };
	reset();
	addon.onWatchTick();
	assert.equal(triggers.some((t) => t.getHandlerFunction() === "onWatchTick"), !removed, JSON.stringify(answer));
	assert.ok(triggers.some((t) => t.getHandlerFunction() === "somethingElse"), "only its own trigger is touched");
}
// Refused part way through a run: it stops and removes itself.
triggers = [trigger()];
answers = {
	watched: { ok: true, hourly: true, opted_in: true, total: 2, threads: [{ thread_id: "t-a" }, { thread_id: "t-b" }] },
	lookup: { ok: false, error: "turned_off", message: "A System Manager turned email capture off for you." },
};
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup"]);
assert.equal(triggers.length, 0);

// --- 5. Stop, Undo and turning capture off delete it when nothing is left ------------------------

const mineAnswer = HOME({ watching: [] });
for (const [fn, action, answer, removed] of [
	["onUnwatch", "unwatch", { ok: true, stopped: 1, remaining_watches: 0 }, true],
	["onUnwatch", "unwatch", { ok: true, stopped: 1, remaining_watches: 3 }, false],
	["onUndoThread", "undo", { ok: true, removed: 2, stopped_watching: 1, remaining_watches: 0 }, true],
	["onUndoThread", "undo", { ok: true, removed: 2, stopped_watching: 0, remaining_watches: null }, false],
	["onUndoOne", "undo", { ok: true, removed: 1, stopped_watching: 1, remaining_watches: 0 }, true],
]) {
	triggers = [trigger()];
	answers = { lookup: lookup({ watch: null }), mine: mineAnswer, [action]: answer };
	reset();
	addon[fn](event({}, { account: "ACME", message_id: "m1@acme.example", home: fn === "onUndoOne" ? "1" : "" }));
	assert.equal(triggers.length, removed ? 0 : 1, `${fn} ${JSON.stringify(answer)}`);
}
triggers = [trigger()];
answers = { set_opt_in: { ok: true, opted_in: false }, mine: mineAnswer };
addon.onOptIn(event({}, { enabled: "0", home: "1" }));
assert.equal(triggers.length, 0, "turning capture off for yourself removes it");
triggers = [trigger()];
answers.set_opt_in = { ok: true, opted_in: true };
addon.onOptIn(event({}, { enabled: "1", home: "1" }));
assert.equal(triggers.length, 1, "turning it on leaves it");

// --- 6. TEST_SITE_USERS ------------------------------------------------------------------------------

answers = { mine: HOME() };
reset();
addon.onHomepage({});
assert.ok(urls[0].startsWith("https://erp.sapphirefountains.com/api/method/"));
scriptProps = { TEST_SITE_USERS: "someone@sapphirefountains.com, Sales@SapphireFountains.com" };
reset();
addon.onHomepage({});
assert.ok(urls[0].startsWith("https://beta.erp.sapphirefountains.com/api/method/"), "a named tester goes to TEST");
scriptProps = { TEST_SITE_USERS: "someone@sapphirefountains.com", ERP_URL: "https://erp.sapphirefountains.com/" };
reset();
addon.onHomepage({});
assert.ok(urls[0].startsWith("https://erp.sapphirefountains.com/api/method/"), "everyone else stays where ERP_URL says");
scriptProps = {};

console.log("gmail add-on hourly check: all checks passed");
