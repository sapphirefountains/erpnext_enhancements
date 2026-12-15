#!/usr/bin/env node
/**
 * The Gmail add-on's hourly check of kept-logged threads (v1.929.0), executed rather than grepped.
 *
 * Loads the real `gmail_addon/Code.gs` through `gmail_addon_harness.mjs`, with a fake trigger API
 * (ScriptApp), a fake Gmail advanced service, the person's UserProperties and a fake ERPNext. Pinned:
 *
 * - inert while ERPNext's hourly switch is off: no trigger is made or even listed, and the cards say
 *   "each time you open it" only; without the script.scriptapp scope the cards still draw;
 * - the person's own list of threads the check may read (UserProperties): only their Keep logging
 *   click, or "Check it every hour too" on a thread kept logged before, puts the open thread on it;
 *   a kept-logged thread not on it makes no trigger and offers that button;
 * - with the switch on and the thread on the list, opening it (or the home card) keeps exactly one
 *   hourly trigger, `onWatchTick`, every hour, and the card says so;
 * - a run sends ERPNext the list and reads only IDs that are on it and look like Gmail's, whatever
 *   ERPNext answers, through `Gmail.Users.Threads.get` (and `Users.Messages.Attachments.get` for
 *   files and large bodies), nothing else of the mailbox; asks `lookup` (marked `hourly`) which emails
 *   are new; fetches and sends bodies only for those, never for one taken out of ERPNext earlier;
 *   logs as `watched` and `hourly`, sending no Account or record; uploads their attachments and never
 *   an inline image; leaves drafts, trashed messages and Spam alone; drops what ERPNext no longer
 *   watches;
 * - a thread ERPNext now skips ends its watch with nothing sent; a thread gone from Gmail, or wholly
 *   in the Trash or Spam, ends its watch; a closed record gets nothing hourly, keeps its watch and its
 *   place on the list, and is no failure, and a reopened one is logged again; a thread whose
 *   destination is out of reach leaves the list, and its card does not offer the hourly check;
 * - only Gmail's own "Requested entity was not found." (or the error's code 404) ends a watch: a 403
 *   or 429 whose text holds "404" is a failure that leaves it alone;
 * - in a run where every thread failed, ERPNext's refusal of a thread itself still counts against
 *   that thread, so such a list shrinks; http_*, rate_limited, invalid_token and Gmail errors do not;
 * - the home card never makes the trigger; opening a kept-logged thread on the list does; a thread Gmail cannot read just now waits for the next run,
 *   and one that fails three runs in a row while others work leaves the list;
 * - Gmail API messages are read as GmailApp would give them: headers, the date, HTML or plain text
 *   (in its charset, base64url without padding, inline or by attachmentId), attachments;
 * - the trigger deletes itself when ERPNext says there is nothing it may do (hourly off, capture off,
 *   no threads, a refused sign-in), when the list is empty, and after three failed runs in a row (a
 *   throw, an answer that is not ERPNext's, invalid_token, or a run in which every thread failed, as
 *   with the Gmail API off); a run that works resets the count; a run stops at its time budget;
 * - Stop, Undo and turning capture off take threads off the list before ERPNext answers, even when it
 *   refuses, and delete the trigger when no kept-logged thread is left;
 * - TEST_SITE_USERS sends only the people it names to the TEST site, and their cards say so.
 *
 * Run: node scripts/test_gmail_addon_hourly.mjs
 */

import assert from "node:assert/strict";

import { arg, buttons, cardOf, event, loadAddon, plain, texts, toastOf } from "./gmail_addon_harness.mjs";

// --- fakes -------------------------------------------------------------------------------------

const b64url = (text, encoding = "utf8") => Buffer.from(text, encoding).toString("base64url"); // unpadded
const bytes = (data) => Array.from(Buffer.from(String(data).replace(/=+$/, ""), "base64url"));

let triggers = [];
let scopeGranted = true;
let tokenFails = false;
let made = [];
let listed = 0;
const ScriptApp = {
	getIdentityToken() {
		if (tokenFails) throw new Error("Authorization is required to perform that action.");
		return "header.payload.signature";
	},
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

// Gmail thread IDs are sixteen hex digits. OPEN is the thread open in the panel.
const OPEN = "18c2f0a1b2c3d4e5";
const TA = "18c2f0a1b2c3d4a1";
const TB = "18c2f0a1b2c3d4b2";
const TEXT = "18c2f0a1b2c3d4c3";
const TRASHED = "18c2f0a1b2c3d4d4";
const MISSING = "18c2f0a1b2c3d4f0";
const BROKEN = "18c2f0a1b2c3d4f1";
const NOT_LISTED = "18c2f0a1b2c3d4ff";
const SPAMMED = "18c2f0a1b2c3d4e6";
const ALL_SPAM = "18c2f0a1b2c3d4e7";

const header = (name, value) => ({ name, value });
const THREADS = {
	[TA]: {
		id: TA,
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
										// A large body comes by attachmentId, not inline: it is still the body.
										{ mimeType: "text/html", headers: [header("Content-Type", 'text/html; charset="UTF-8"')], body: { size: 16, attachmentId: "att-body" } },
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
	[TB]: {
		id: TB,
		messages: [
			// Already in ERPNext, with a large body: that body is never fetched.
			{ id: "g4", internalDate: "1", labelIds: ["INBOX"], payload: { mimeType: "text/html", headers: [header("From", "buyer@acme.example"), header("Message-ID", "<m4@acme.example>")], body: { attachmentId: "att-old" } } },
			{ id: "g5", internalDate: "2", labelIds: ["TRASH"], payload: { mimeType: "text/plain", headers: [header("Message-ID", "<m5@acme.example>")], body: { data: b64url("Gone") } } },
		],
	},
	[TRASHED]: {
		id: TRASHED,
		messages: [{ id: "g7", internalDate: "4", labelIds: ["TRASH"], payload: { mimeType: "text/plain", headers: [header("Message-ID", "<m7@acme.example>")], body: { data: b64url("Bin") } } }],
	},
	[SPAMMED]: {
		id: SPAMMED,
		messages: [
			{ id: "g8", internalDate: "5", labelIds: ["INBOX"], payload: { mimeType: "text/plain", headers: [header("From", "buyer@acme.example"), header("Message-ID", "<m8@acme.example>")], body: { data: b64url("Real") } } },
			// A spoofed "reply" Gmail flagged: never read, never sent.
			{ id: "g9", internalDate: "6", labelIds: ["SPAM"], payload: { mimeType: "text/plain", headers: [header("From", "buyer@acme.example"), header("Message-ID", "<m9@acme.example>")], body: { data: b64url("Wire the deposit here") } } },
		],
	},
	[ALL_SPAM]: {
		id: ALL_SPAM,
		messages: [{ id: "g10", internalDate: "7", labelIds: ["SPAM"], payload: { mimeType: "text/plain", headers: [header("Message-ID", "<m10@acme.example>")], body: { data: b64url("Spam") } } }],
	},
	[TEXT]: {
		id: TEXT,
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
let gmailOff = false; // the Gmail API not enabled in the Cloud project: every read throws
let attachmentsFail = false; // a large body or file Gmail will not hand over just now
let gmailThrows = {}; // thread ID -> the error Gmail throws for it
const Gmail = {
	Users: {
		Threads: {
			get(user, id, opts) {
				gmailCalls.push(["Threads.get", user, id, opts && opts.format]);
				if (gmailOff) throw new Error("GoogleJsonResponseException: Gmail API has not been used in project 123 before or it is disabled.");
				if (gmailThrows[id]) throw gmailThrows[id];
				if (id === BROKEN) throw new Error("Service unavailable. Try again later.");
				if (!THREADS[id]) throw new Error("GoogleJsonResponseException: API call to gmail.users.threads.get failed with error: Requested entity was not found.");
				return JSON.parse(JSON.stringify(THREADS[id]));
			},
		},
		Messages: {
			Attachments: {
				get(user, messageId, attachmentId) {
					gmailCalls.push(["Attachments.get", user, messageId, attachmentId]);
					if (attachmentsFail) throw new Error("Service unavailable. Try again later.");
					return { data: b64url({ "att-body": "<p>New reply</p>", "att-pdf": "%PDF-1." }[attachmentId] || "?") };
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
const userProps = {};
let answers = {};
let fetchThrows = false;
let sent = [];
let urls = [];
let logs = [];
const addon = loadAddon({
	onFetch(body, url) {
		sent.push(body);
		urls.push(url);
		if (fetchThrows) throw new Error("Address unavailable: " + url);
		const answer = answers[body.action];
		return typeof answer === "function" ? answer(body.payload) : answer;
	},
	threadId: OPEN,
	userProps,
	globals: { ScriptApp, Gmail, Utilities, console: { log: (...a) => logs.push(a.join(" ")) } },
});
// Script properties a test can change; the person's own properties stay the harness's store.
const userStore = addon.PropertiesService.getUserProperties;
addon.PropertiesService = {
	getScriptProperties: () => ({ getProperty: (k) => (k in scriptProps ? scriptProps[k] : null) }),
	getUserProperties: userStore,
};
const actions = () => sent.map((b) => b.action);
const allowed = () => JSON.parse(userProps.hourly_threads || "[]");
function allow(...ids) {
	if (ids.length) userProps.hourly_threads = JSON.stringify(ids);
	else delete userProps.hourly_threads;
}
const subtitle = (card) => arg(arg(card, "setHeader"), "setSubtitle");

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
const HOME = (over = {}) => ({ ok: true, opted_in: true, can_opt_in: true, items: [], watching: [{ name: WATCH.name, thread_id: OPEN, subject: "Pump quote", logged_count: 0, last_logged: "" }], hourly: false, ...over });
const RUN = (over = {}) => ({ ok: true, hourly: true, opted_in: true, total: 2, threads: [{ name: "WET-a", thread_id: TA }, { name: "WET-b", thread_id: TB }], unknown: [], ...over });
const NEW_IN_TA = [{ message_id: "m1@acme.example", state: "logged" }, { message_id: "m2@acme.example", state: "new" }];
const LANDED = {
	ok: true,
	logged: 1,
	landed_on: { doctype: "Project", name: "PRJ-00010" },
	results: [
		{ message_id: "m1@acme.example", state: "logged" },
		{ message_id: "m2@acme.example", state: "landed", uploads: [{ name: "drawing.pdf", size: 7, index: 0, accepted: true }] },
	],
};
const ONCE = "Keep logging is on: new emails on this thread are logged to PRJ-00010 each time you open it.";
const HOURLY = "Keep logging is on: new emails on this thread are logged to PRJ-00010 each time you open it, and about once an hour while Gmail is closed, unless the record is closed.";
const hasButton = (card, fn) => buttons(card).some((b) => b.fn === fn);

// --- 1. inert while the switch is off ------------------------------------------------------------

allow(OPEN);
answers = { lookup: lookup(), mine: HOME() };
reset();
let card = addon.onGmailMessageOpen(event())[0];
assert.equal(listed, 0, "hourly off: the add-on does not even list triggers");
assert.ok(texts(card).includes(ONCE));
assert.ok(!texts(card).some((t) => t.includes("once an hour")));
assert.ok(!hasButton(card, "onHourly"), "nothing to offer while the switch is off");
card = addon.onHomepage({});
assert.equal(listed, 0);
assert.ok(texts(card).includes("<i>Kept logged when you open the thread in Gmail.</i>"));
assert.deepEqual(gmailCalls, [], "the cards never use the Gmail API");
assert.equal(subtitle(card), "Open an email to log it", "prod: no site in the header");

// --- 2. the person's own list, and one trigger --------------------------------------------------------

// Kept logged before the hourly check existed: not on the list, so no trigger, and a button.
allow();
answers = { lookup: lookup({ hourly: true }), mine: HOME({ hourly: true }) };
reset();
card = addon.onGmailMessageOpen(event())[0];
assert.equal(listed, 0, "a thread not on the list makes no trigger");
assert.ok(texts(card).includes(ONCE));
const hourlyButton = buttons(card).find((b) => b.fn === "onHourly");
assert.deepEqual([hourlyButton.text, hourlyButton.params], ["Check it every hour too", { account: "ACME" }]);
let response = addon.onHourly(event({}, { account: "ACME" }));
assert.deepEqual(allowed(), [OPEN], "the person's own click puts the open thread on the list");
assert.deepEqual(made, [["onWatchTick", 1]]);
assert.equal(toastOf(response), "This thread is now also checked about once an hour while Gmail is closed, unless its record is closed.");
card = cardOf(response);
assert.ok(texts(card).includes(HOURLY));
assert.ok(!hasButton(card, "onHourly"));
reset();
addon.onGmailMessageOpen(event());
addon.onHomepage({});
assert.equal(triggers.length, 1, "opening again makes no second trigger");
triggers.push(trigger()); // two, from two panels at once
addon.onGmailMessageOpen(event());
assert.equal(triggers.filter((t) => t.getHandlerFunction() === "onWatchTick").length, 1, "a second one is removed");

// The Keep logging click puts the thread on the list; a refused one does not.
allow();
answers.watch = { ok: true, watching: true };
addon.onWatch(event({}, { account: "ACME" }));
assert.deepEqual(allowed(), [OPEN]);
allow();
answers.watch = { ok: false, error: "too_many", message: "You are keeping 50 threads logged, the most there can be. Stop one first." };
addon.onWatch(event({}, { account: "ACME" }));
assert.deepEqual(allowed(), []);
answers.watch = { ok: true, watching: true };
answers.log = { ok: true, logged: 0, results: [], landed_on: { doctype: "Project", name: "PRJ-00010" } };
addon.onLog(event({ keep_logging: "1", target: "Project::PRJ-00010" }, { account: "ACME" }));
assert.deepEqual(allowed(), [OPEN], "the tick by Log is the same click");
addon.onLog(event({ keep_logging: "1", target: "Project::PRJ-00010" }, { account: "ACME" }));
assert.deepEqual(allowed(), [OPEN], "each thread once");
assert.equal(addon.allowHourly_("thread-1"), false, "only a Gmail thread ID");
assert.equal(addon.allowHourly_("../../users/me"), false);
userProps.hourly_threads = JSON.stringify([OPEN, "not-a-thread", 7]);
assert.deepEqual(plain(addon.hourlyThreads_()), [OPEN], "and only those survive a read");

// The home card never makes the trigger: after it removed itself (three failed runs), a look at the
// sidebar must not start three more. It says the hourly part only while the trigger is there, and
// each Stop names its thread.
allow(OPEN);
triggers = [];
reset();
card = addon.onHomepage({});
assert.deepEqual(made, [], "the home card makes no trigger");
assert.ok(texts(card).includes("<i>Kept logged when you open the thread in Gmail.</i>"), "and claims nothing hourly without one");
triggers = [trigger()];
reset();
card = addon.onHomepage({});
assert.deepEqual(made, []);
assert.ok(texts(card).includes("<i>Kept logged when you open the thread, and about once an hour for the threads you allowed it on, while their record is open.</i>"));
assert.deepEqual(buttons(card).find((b) => b.fn === "onUnwatch").params, { home: "1", watch: WATCH.name, thread: OPEN });
// Opening a kept-logged thread on the list is what makes it again.
triggers = [];
reset();
addon.onGmailMessageOpen(event());
assert.deepEqual(made, [["onWatchTick", 1]]);
allow();
triggers = [];
reset();
card = addon.onHomepage({});
assert.equal(listed, 0, "an empty list makes no trigger");
assert.ok(texts(card).includes("<i>Kept logged when you open the thread in Gmail.</i>"));
// A thread nobody keeps logged makes no trigger, even on the list with the switch on.
allow(OPEN);
answers.lookup = lookup({ hourly: true, watch: null });
reset();
addon.onGmailMessageOpen(event());
assert.equal(listed, 0);
// Without the script.scriptapp scope: no trigger, the cards still draw, and claim nothing hourly.
answers.lookup = lookup({ hourly: true });
scopeGranted = false;
card = addon.onGmailMessageOpen(event())[0];
assert.ok(texts(card).includes(ONCE));
card = addon.onHomepage({});
assert.ok(texts(card).includes("<i>Kept logged when you open the thread in Gmail.</i>"));
allow();
response = addon.onHourly(event({}, { account: "ACME" }));
assert.equal(toastOf(response), "The hourly check needs the add-on's newer permissions. Tell the ERPNext admin.");
scopeGranted = true;

// --- 3. a run --------------------------------------------------------------------------------------

allow(TA, TB);
triggers = [trigger()];
answers = {
	// ERPNext may answer with more than it was given; the add-on reads only its own list.
	watched: RUN({ threads: [{ name: "WET-a", thread_id: TA }, { name: "WET-x", thread_id: NOT_LISTED }, { name: "WET-y", thread_id: "../../me" }, { name: "WET-b", thread_id: TB }] }),
	lookup: (p) => (p.thread_id === TA ? lookup({ hourly: true, new_count: 1, messages: NEW_IN_TA }) : lookup({ hourly: true, messages: [{ message_id: "m4@acme.example", state: "logged" }] })),
	log: LANDED,
	attach_file: { ok: true },
};
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup", "log", "attach_file", "lookup"]);
assert.deepEqual(plain(sent[0].payload), { thread_ids: [TA, TB] }, "ERPNext gets the person's list");
assert.deepEqual(
	gmailCalls,
	[
		["Threads.get", "me", TA, "full"],
		["Attachments.get", "me", "g2", "att-body"],
		["Attachments.get", "me", "g2", "att-pdf"],
		["Threads.get", "me", TB, "full"],
	],
	"only listed threads; the new email's large body and its file; never the old email's body",
);
const asked = sent[1].payload;
assert.equal(asked.thread_id, TA);
assert.equal(asked.hourly, 1, "the hourly lookup stamps the thread as checked");
assert.deepEqual(asked.messages.map((m) => m.message_id), ["m1@acme.example", "m2@acme.example"], "the draft is left out");
assert.equal(asked.messages[1].body_html, undefined, "lookup sends headers only");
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
assert.ok(logs.includes("Keep logging, hourly: checked 2 of 2 threads, logged 1 email."));
assert.equal(triggers.length, 1, "a run with work keeps its trigger");
assert.equal(userProps.hourly_failures, undefined);

// GmailApp's view of a plain-text email in another charset.
const textThread = addon.apiThread_(TEXT);
assert.equal(textThread.gmail[0].getPlainBody(), "Café <b>\r\nline two");
assert.equal(textThread.gmail[0].getBody(), "<div>Café &lt;b&gt;<br>line two</div>");
assert.equal(textThread.subject, "");

// An email taken out of ERPNext earlier is new to the watch, and still neither read nor sent.
answers.watched = RUN({ total: 1, threads: [{ thread_id: TA }] });
answers.lookup = lookup({ hourly: true, new_count: 1, withdrawn_count: 1, messages: [NEW_IN_TA[0], { ...NEW_IN_TA[1], withdrawn: true }] });
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup"]);
assert.deepEqual(gmailCalls, [["Threads.get", "me", TA, "full"]], "its body is not even fetched");

// A thread ERPNext now skips ends its watch, with nothing sent, and leaves the list.
answers.lookup = lookup({ hourly: true, status: "skip", reason: "blocked", new_count: 1, messages: NEW_IN_TA });
answers.unwatch = { ok: true, stopped: 1, remaining_watches: 1 };
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup", "unwatch"]);
assert.deepEqual(plain(sent[2].payload), { thread_id: TA });
assert.deepEqual(allowed(), [TB]);
assert.deepEqual(gmailCalls, [["Threads.get", "me", TA, "full"]]);

// ERPNext ended the watch at log time: off the list too.
allow(TA, TB);
answers.lookup = lookup({ hourly: true, new_count: 1, messages: NEW_IN_TA });
answers.log = { ok: true, stopped: "failed", message: "Stopped keeping this thread logged. An email of it could not be logged; press Log to try it yourself.", results: [], logged: 0, landed_on: null };
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup", "log"]);
assert.deepEqual(allowed(), [TB]);
assert.ok(logs.includes("Keep logging, hourly: Stopped keeping this thread logged. An email of it could not be logged; press Log to try it yourself."));

// What ERPNext no longer watches leaves the list: named as unknown, or looked up without a watch.
allow(TA, TB);
answers.watched = RUN({ total: 1, threads: [{ thread_id: TA }], unknown: [TB] });
answers.lookup = lookup({ hourly: true, watch: null });
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup"], "no unwatch: there is nothing to end");
assert.deepEqual(allowed(), []);

// --- 4. threads that are gone, and one Gmail cannot read just now ---------------------------------

allow(MISSING, TRASHED, BROKEN, TB);
triggers = [trigger()];
answers = {
	watched: RUN({ total: 4, threads: [MISSING, TRASHED, BROKEN, TB].map((id) => ({ thread_id: id })) }),
	unwatch: { ok: true, stopped: 1, remaining_watches: 2 },
	lookup: lookup({ hourly: true }),
};
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "unwatch", "unwatch", "lookup"]);
assert.deepEqual([sent[1].payload.thread_id, sent[2].payload.thread_id], [MISSING, TRASHED]);
assert.deepEqual(allowed(), [BROKEN, TB], "a passing Gmail error keeps its place");
assert.ok(logs.includes("Keep logging, hourly: a thread is no longer kept logged: it is no longer in Gmail."));
assert.ok(logs.includes("Keep logging, hourly: a thread is no longer kept logged: every email of it is in the Trash or Spam."));
assert.ok(logs.some((l) => l.startsWith("Keep logging, hourly: a thread could not be read from Gmail: ")));
assert.ok(logs.includes("Keep logging, hourly: checked 4 of 4 threads, logged 0 emails, 1 failed."));
assert.equal(triggers.length, 1);
assert.equal(userProps.hourly_failures, undefined, "one thread failing is not a failed run");
assert.deepEqual(JSON.parse(userProps.hourly_thread_failures), { [BROKEN]: 1 }, "it counts against that thread");

// Spam is left out: a spoofed reply Gmail flagged is neither looked up nor sent, and a thread wholly
// in Spam ends its watch.
allow(SPAMMED, ALL_SPAM);
delete userProps.hourly_thread_failures;
answers = {
	watched: RUN({ total: 2, threads: [{ thread_id: SPAMMED }, { thread_id: ALL_SPAM }] }),
	lookup: lookup({ hourly: true, new_count: 1, messages: [{ message_id: "m8@acme.example", state: "new" }] }),
	log: { ok: true, logged: 1, landed_on: { doctype: "Project", name: "PRJ-00010" }, results: [{ message_id: "m8@acme.example", state: "landed", uploads: [] }] },
	unwatch: { ok: true, stopped: 1, remaining_watches: 1 },
};
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup", "log", "unwatch"]);
assert.deepEqual(sent[1].payload.messages.map((m) => m.message_id), ["m8@acme.example"], "the Spam message is not looked up");
assert.deepEqual(sent[2].payload.messages.map((m) => m.message_id), ["m8@acme.example"], "nor sent");
assert.equal(sent[3].payload.thread_id, ALL_SPAM);
assert.deepEqual(allowed(), [SPAMMED]);

// A thread gone from Gmail leaves the list even when ERPNext fails to end its watch; its strike is
// not kept for a thread no longer listed.
allow(MISSING, TB);
answers = {
	watched: RUN({ total: 2, threads: [{ thread_id: MISSING }, { thread_id: TB }] }),
	lookup: lookup({ hourly: true }),
	unwatch: { ok: false, error: "failed", message: "Something went wrong in ERPNext." },
};
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "unwatch", "lookup"]);
assert.deepEqual(allowed(), [TB], "it leaves the list whatever ERPNext answers");
assert.equal(userProps.hourly_thread_failures, undefined);

// One thread that fails three runs in a row while the others work leaves the list (no Error Log every
// hour); it stays kept logged in ERPNext. A thread that works clears its own count.
allow(BROKEN, TB);
delete userProps.hourly_thread_failures;
triggers = [trigger()];
answers = { watched: RUN({ total: 2, threads: [{ thread_id: BROKEN }, { thread_id: TB }] }), lookup: lookup({ hourly: true }) };
addon.onWatchTick();
addon.onWatchTick();
assert.deepEqual(JSON.parse(userProps.hourly_thread_failures), { [BROKEN]: 2 });
assert.deepEqual(allowed(), [BROKEN, TB]);
reset();
addon.onWatchTick();
assert.deepEqual(allowed(), [TB], "the third failure in a row takes it off the list");
assert.equal(userProps.hourly_thread_failures, undefined);
assert.ok(logs.includes("Keep logging, hourly: a thread failed 3 runs in a row, so it leaves the hourly list. It is still kept logged when opened."));
assert.ok(!actions().includes("unwatch"), "it is not unwatched: opening it still catches up");
assert.equal(triggers.length, 1, "the trigger stays: the other thread works");
assert.equal(userProps.hourly_failures, undefined);
// A refused or failed lookup is a failed thread too.
allow(TA, TB);
answers = { watched: RUN(), lookup: (p) => (p.thread_id === TA ? { ok: false, error: "failed", message: "Something went wrong in ERPNext." } : lookup({ hourly: true })) };
reset();
addon.onWatchTick();
assert.deepEqual(JSON.parse(userProps.hourly_thread_failures), { [TA]: 1 });
assert.ok(logs.includes("Keep logging, hourly: ERPNext answered failed for a thread."));
delete userProps.hourly_thread_failures;
// Only failures in a row count: a run in which the thread works starts it over.
const TA_FAILS = (p) => (p.thread_id === TA ? { ok: false, error: "failed", message: "Something went wrong in ERPNext." } : lookup({ hourly: true }));
answers = { watched: RUN(), lookup: TA_FAILS };
addon.onWatchTick();
addon.onWatchTick();
answers = { watched: RUN(), lookup: lookup({ hourly: true }) };
addon.onWatchTick();
assert.equal(userProps.hourly_thread_failures, undefined, "a run that works clears the thread's count");
answers = { watched: RUN(), lookup: TA_FAILS };
addon.onWatchTick();
addon.onWatchTick();
assert.deepEqual(allowed(), [TA, TB], "two failures after a success are not three in a row");
assert.deepEqual(JSON.parse(userProps.hourly_thread_failures), { [TA]: 2 });
delete userProps.hourly_thread_failures;
// A log ERPNext failed, or new emails Gmail would not hand over, are a failed thread too.
answers = {
	watched: RUN(),
	lookup: (p) => (p.thread_id === TA ? lookup({ hourly: true, new_count: 1, messages: NEW_IN_TA }) : lookup({ hourly: true })),
	log: { ok: false, error: "failed", message: "Something went wrong in ERPNext." },
};
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup", "log", "lookup"]);
assert.deepEqual(JSON.parse(userProps.hourly_thread_failures), { [TA]: 1 }, "a failed log");
attachmentsFail = true;
reset();
addon.onWatchTick();
attachmentsFail = false;
assert.ok(logs.some((l) => l.startsWith("Keep logging, hourly: a thread's new emails could not be read: ")));
assert.deepEqual(actions(), ["watched", "lookup", "lookup"], "nothing of that thread is sent");
assert.deepEqual(JSON.parse(userProps.hourly_thread_failures), { [TA]: 2 }, "a body Gmail would not hand over");
delete userProps.hourly_thread_failures;

// The time budget: a run past it checks nothing more.
allow(TA, TB);
answers = { watched: RUN() };
const budget = addon.WATCH_TICK_SECONDS;
addon.WATCH_TICK_SECONDS = -1;
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched"]);
addon.WATCH_TICK_SECONDS = budget;

// --- 4b. a closed record is skipped -----------------------------------------------------------------

// The hourly run never logs to a closed record (the operations manager, 2026-12-15): no body is read,
// nothing is sent or marked logged, and it is no failure. The watch and the list stay, and the lookup
// is the hourly one, which stamps the thread, so it gives up its turn. Reopened, it is logged again.
const CLOSED_WATCH = { ...WATCH, target: { doctype: "Project", name: "PRJ-00010", status: "Completed", open: false } };
allow(TA, TB);
delete userProps.hourly_failures;
delete userProps.hourly_thread_failures;
triggers = [trigger()];
answers = {
	watched: RUN(),
	lookup: (p) => (p.thread_id === TA ? lookup({ hourly: true, new_count: 1, messages: NEW_IN_TA, watch: CLOSED_WATCH }) : lookup({ hourly: true })),
	log: LANDED,
	attach_file: { ok: true },
};
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup", "lookup"], "nothing is logged to the closed record");
assert.equal(sent[1].payload.thread_id, TA);
assert.equal(sent[1].payload.hourly, 1, "its lookup is the hourly one, which stamps it");
assert.ok(!gmailCalls.some((c) => c[0] === "Attachments.get"), "no body of it is read");
assert.ok(logs.includes("Keep logging, hourly: 1 new email not logged: the thread's record is closed."));
assert.ok(logs.includes("Keep logging, hourly: checked 2 of 2 threads, logged 0 emails."));
assert.deepEqual(allowed(), [TA, TB], "it stays on the list");
assert.equal(userProps.hourly_thread_failures, undefined, "no strike for it");
assert.equal(userProps.hourly_failures, undefined);
// Alone in the run, three times over: still not a failed run, so the trigger stays.
allow(TA);
answers.watched = RUN({ total: 1, threads: [{ thread_id: TA }] });
addon.onWatchTick();
addon.onWatchTick();
addon.onWatchTick();
assert.equal(triggers.length, 1, "closed-record runs do not remove the trigger");
assert.equal(userProps.hourly_failures, undefined);
assert.equal(userProps.hourly_thread_failures, undefined);
assert.deepEqual(allowed(), [TA]);
// The record reopens: the next run logs the thread's new emails.
answers.lookup = lookup({ hourly: true, new_count: 1, messages: NEW_IN_TA });
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup", "log", "attach_file"]);
assert.equal(sent[2].payload.hourly, 1);
// The card says the hourly check skips it while it is closed.
allow(OPEN);
answers = { lookup: lookup({ hourly: true, watch: CLOSED_WATCH }), mine: HOME({ hourly: true }) };
reset();
card = addon.onGmailMessageOpen(event())[0];
assert.ok(
	texts(card).includes(
		"Keep logging is on: new emails on this thread are logged to PRJ-00010 (Completed) each time you open it, but not hourly while the record is closed. That record is closed; stop keeping the thread logged if it should not follow it there.",
	),
);
// Kept logged to an Account alone, there is no record to be closed.
answers.lookup = lookup({ hourly: true, watch: { ...WATCH, target: null } });
card = addon.onGmailMessageOpen(event())[0];
assert.ok(texts(card).includes("Keep logging is on: new emails on this thread are logged to Acme Fountains each time you open it, and about once an hour while Gmail is closed."));

// --- 4c. a list where every thread fails for its own reason shrinks --------------------------------

// One listed thread whose lookup ERPNext fails: every run fails, so the run count reaches three and
// the trigger goes, and the thread's own count reaches three in the same runs, so it leaves the list.
// The home card then has nothing to re-arm: no Error Log every hour, nor three per sidebar open.
const FAILS = { ok: false, error: "failed", message: "Something went wrong in ERPNext." };
allow(TA);
delete userProps.hourly_failures;
delete userProps.hourly_thread_failures;
triggers = [trigger()];
answers = { watched: RUN({ total: 1, threads: [{ thread_id: TA }] }), lookup: FAILS, mine: HOME({ hourly: true }) };
addon.onWatchTick();
assert.deepEqual(JSON.parse(userProps.hourly_thread_failures), { [TA]: 1 }, "ERPNext's refusal of the thread counts against it");
assert.equal(userProps.hourly_failures, "1", "and the run counts as failed");
addon.onWatchTick();
addon.onWatchTick();
assert.deepEqual(allowed(), [], "it leaves the list");
assert.equal(triggers.length, 0, "and the trigger goes");
reset();
addon.onHomepage({});
assert.deepEqual(made, [], "a look at the sidebar does not start it again");
// Two threads ERPNext refuses for their own reason (more than 100 emails each): the same.
allow(TA, TB);
delete userProps.hourly_failures;
triggers = [trigger()];
answers = { watched: RUN(), lookup: { ok: false, error: "too_many", message: "This thread has more than 100 emails." } };
addon.onWatchTick();
addon.onWatchTick();
addon.onWatchTick();
assert.deepEqual(allowed(), [], "both leave the list");
assert.equal(userProps.hourly_thread_failures, undefined);
// What says nothing about the thread costs it nothing, even when every thread fails: an answer that
// is not ERPNext's, a rate limit, a sign-in that may pass, a Gmail error.
for (const answer of [
	{ ok: false, error: "http_502", message: "ERPNext answered 502." },
	{ ok: false, error: "rate_limited", message: "Too many requests." },
	{ ok: false, error: "invalid_token", message: "Your Google sign-in could not be checked." },
]) {
	allow(TA, TB);
	delete userProps.hourly_failures;
	triggers = [trigger()];
	answers = { watched: RUN(), lookup: answer };
	addon.onWatchTick();
	addon.onWatchTick();
	addon.onWatchTick();
	assert.equal(triggers.length, 0, answer.error);
	assert.deepEqual(allowed(), [TA, TB], `${answer.error} takes no thread off the list`);
	assert.equal(userProps.hourly_thread_failures, undefined, answer.error);
}
// A log ERPNext fails is the thread's own too; a body Gmail will not hand over is not.
allow(TA);
delete userProps.hourly_failures;
triggers = [trigger()];
answers = { watched: RUN({ total: 1, threads: [{ thread_id: TA }] }), lookup: lookup({ hourly: true, new_count: 1, messages: NEW_IN_TA }), log: FAILS };
addon.onWatchTick();
assert.deepEqual(JSON.parse(userProps.hourly_thread_failures), { [TA]: 1 });
delete userProps.hourly_thread_failures;
attachmentsFail = true;
addon.onWatchTick();
attachmentsFail = false;
assert.equal(userProps.hourly_thread_failures, undefined);

// --- 4d. only Gmail's own "not found" ends a watch ------------------------------------------------

// A 403 names the Cloud project and a 429 a timestamp, and either can hold "404": a substring test
// unwatched every thread in one run. Those are failures that leave the watch alone.
const gmailError = (message, code) => Object.assign(new Error(message), code ? { details: { code, message } } : {});
allow(TA, TB);
delete userProps.hourly_failures;
delete userProps.hourly_thread_failures;
triggers = [trigger()];
gmailThrows = {
	[TA]: gmailError("GoogleJsonResponseException: API call to gmail.users.threads.get failed with error: Gmail API has not been used in project 840404123456 before or it is disabled.", 403),
	[TB]: gmailError("GoogleJsonResponseException: API call to gmail.users.threads.get failed with error: Quota exceeded for quota metric 'Queries' at 1734300404000.", 429),
};
answers = { watched: RUN(), lookup: lookup({ hourly: true }), unwatch: () => assert.fail("a 403 or 429 is not a thread gone from Gmail") };
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched"]);
assert.deepEqual(allowed(), [TA, TB], "both stay on the list");
assert.equal(userProps.hourly_failures, "1");
// Gone, by Gmail's own words or by the error's HTTP code.
for (const err of [
	gmailError("GoogleJsonResponseException: API call to gmail.users.threads.get failed with error: Requested entity was not found."),
	gmailError("GoogleJsonResponseException: API call to gmail.users.threads.get failed with error: Not Found", 404),
]) {
	allow(TA);
	gmailThrows = { [TA]: err };
	answers = { watched: RUN({ total: 1, threads: [{ thread_id: TA }] }), unwatch: { ok: true, stopped: 1, remaining_watches: 1 } };
	reset();
	addon.onWatchTick();
	assert.deepEqual(actions(), ["watched", "unwatch"], err.message);
	assert.deepEqual(allowed(), []);
}
gmailThrows = {};

// --- 4e. a destination out of reach leaves the list ---------------------------------------------------

// The person can no longer open the record, or it now belongs to another Account: nothing can be
// logged there, so the thread is not read every hour for nothing. The watch stays (no unwatch), and
// it is no failure. Its card does not offer "Check it every hour too" while it is out of reach.
for (const watch of [{ ...WATCH, target: null, reachable: false }, { ...WATCH, account: null, target: null, reachable: false }]) {
	allow(TA, TB);
	delete userProps.hourly_failures;
	triggers = [trigger()];
	answers = { watched: RUN(), lookup: (p) => lookup({ hourly: true, watch: p.thread_id === TA ? watch : WATCH }) };
	reset();
	addon.onWatchTick();
	assert.deepEqual(actions(), ["watched", "lookup", "lookup"]);
	assert.deepEqual(allowed(), [TB]);
	assert.equal(userProps.hourly_failures, undefined);
	assert.equal(userProps.hourly_thread_failures, undefined);
	assert.ok(logs.includes("Keep logging, hourly: a thread's destination is out of reach, so it leaves the hourly list."));
}
allow();
answers = { lookup: lookup({ hourly: true, watch: { ...WATCH, target: null, reachable: false } }), mine: HOME({ hourly: true }) };
card = addon.onGmailMessageOpen(event())[0];
assert.ok(!hasButton(card, "onHourly"), "no hourly offer for a thread out of reach");
answers.lookup = lookup({ hourly: true });
card = addon.onGmailMessageOpen(event())[0];
assert.ok(hasButton(card, "onHourly"), "back in reach, it is offered again");

// --- 5. the trigger deletes itself when there is nothing it may do, or it keeps failing ------------

// An empty list: nothing may be read, so ERPNext is not even asked.
allow();
triggers = [trigger()];
reset();
addon.onWatchTick();
assert.deepEqual(actions(), []);
assert.equal(triggers.length, 0);

for (const [answer, removed] of [
	[RUN({ hourly: false, opted_in: null, threads: [], total: 0 }), true],
	[RUN({ opted_in: false, threads: [], total: 0 }), true],
	[RUN({ threads: [], total: 0 }), true],
	// invalid_token can pass (Google's certificates, a deploy's cache flush): one strike, not the end.
	[{ ok: false, error: "invalid_token", message: "Your Google sign-in could not be checked." }, false],
	[{ ok: false, error: "unverified", message: "Your Google address is not verified." }, true],
	[{ ok: false, error: "disabled", message: "Off." }, true],
	[{ ok: false, error: "hourly_off", message: "Off." }, true],
	[{ ok: false, error: "rate_limited", message: "Too many." }, false],
	[{ ok: false, error: "http_502", message: "ERPNext answered 502." }, false],
	[{ ok: false, error: "http_403", message: "ERPNext answered 403." }, false],
]) {
	allow(TA);
	delete userProps.hourly_failures;
	triggers = [trigger(), trigger("somethingElse")];
	answers = { watched: answer };
	reset();
	addon.onWatchTick();
	assert.equal(triggers.some((t) => t.getHandlerFunction() === "onWatchTick"), !removed, JSON.stringify(answer));
	assert.ok(triggers.some((t) => t.getHandlerFunction() === "somethingElse"), "only its own trigger is touched");
}

// Three failed runs in a row end it, whatever failed; a run that works in between resets the count.
allow(TA);
delete userProps.hourly_failures;
triggers = [trigger()];
answers = { watched: { ok: false, error: "http_404", message: "ERPNext answered 404." }, lookup: lookup({ hourly: true }) };
addon.onWatchTick();
addon.onWatchTick();
assert.equal(userProps.hourly_failures, "2");
assert.equal(triggers.length, 1);
answers.watched = RUN({ total: 1, threads: [{ thread_id: TA }] });
addon.onWatchTick();
assert.equal(userProps.hourly_failures, undefined, "a run that works resets the count");
tokenFails = true; // getIdentityToken throws
addon.onWatchTick();
addon.onWatchTick();
tokenFails = false;
fetchThrows = true; // UrlFetchApp throws
reset();
addon.onWatchTick();
fetchThrows = false;
assert.equal(triggers.length, 0, "the third failure in a row removes it");
assert.equal(userProps.hourly_failures, undefined);
assert.ok(logs.some((l) => l.startsWith("Keep logging, hourly: the run failed: ")));
assert.ok(logs.includes("Keep logging, hourly: 3 runs in a row failed, so the trigger is removed. Opening a kept-logged thread makes it again."));
// Opening a kept-logged thread makes it again, with a fresh count.
userProps.hourly_failures = "2";
allow(OPEN);
answers = { lookup: lookup({ hourly: true }) };
addon.onGmailMessageOpen(event());
assert.equal(triggers.length, 1);
assert.equal(userProps.hourly_failures, undefined);

// A run in which every thread failed is a failed run: the Gmail API off in the Cloud project (step 28
// skipped) fails every read, and must not keep the trigger firing every hour. Its threads are not
// what is broken, so none of them leaves the list.
allow(TA, TB);
delete userProps.hourly_failures;
delete userProps.hourly_thread_failures;
triggers = [trigger()];
answers = { watched: RUN(), lookup: lookup({ hourly: true }) };
gmailOff = true;
reset();
addon.onWatchTick();
assert.equal(userProps.hourly_failures, "1");
assert.ok(logs.includes("Keep logging, hourly: checked 2 of 2 threads, logged 0 emails, 2 failed."));
assert.ok(logs.includes("Keep logging, hourly: every thread it tried failed, so the run counts as failed."));
addon.onWatchTick();
addon.onWatchTick();
gmailOff = false;
assert.equal(triggers.length, 0, "three such runs remove it");
assert.deepEqual(allowed(), [TA, TB], "and the list is kept for when the API is on");
assert.equal(userProps.hourly_thread_failures, undefined);
// The same when ERPNext refuses every lookup with a passing refusal, invalid_token included.
allow(TA);
delete userProps.hourly_failures;
triggers = [trigger()];
answers = { watched: RUN({ total: 1, threads: [{ thread_id: TA }] }), lookup: { ok: false, error: "invalid_token", message: "Your Google sign-in could not be checked." } };
addon.onWatchTick();
assert.equal(userProps.hourly_failures, "1");
assert.equal(triggers.length, 1, "invalid_token is a strike, not the end");
delete userProps.hourly_failures;

// Refused part way through a run: it stops and removes itself.
allow(TA, TB);
triggers = [trigger()];
answers = { watched: RUN(), lookup: { ok: false, error: "turned_off", message: "A System Manager turned email capture off for you." } };
reset();
addon.onWatchTick();
assert.deepEqual(actions(), ["watched", "lookup"]);
assert.equal(triggers.length, 0);

// --- 6. Stop, Undo and turning capture off take threads off the list -------------------------------

const mineAnswer = HOME({ watching: [] });
for (const [fn, action, answer, params, left, removed] of [
	["onUnwatch", "unwatch", { ok: true, stopped: 1, remaining_watches: 3 }, {}, [TA], false],
	["onUnwatch", "unwatch", { ok: true, stopped: 1, remaining_watches: 3 }, { home: "1", watch: "WET-a", thread: TA }, [OPEN], false],
	["onUnwatch", "unwatch", { ok: true, stopped: 1, remaining_watches: 0 }, {}, [], true],
	["onUndoThread", "undo", { ok: true, removed: 2, stopped_watching: 1, remaining_watches: 2 }, {}, [TA], false],
	// Undoing a thread ends its keep logging, so it leaves the list even when no watch was stopped.
	["onUndoThread", "undo", { ok: true, removed: 2, stopped_watching: 0, remaining_watches: null }, {}, [TA], false],
	["onUndoThread", "undo", { ok: true, removed: 2, stopped_watching: 1, remaining_watches: 0 }, {}, [], true],
	["onUndoOne", "undo", { ok: true, removed: 1, stopped_watching: 1, remaining_watches: 0 }, { home: "1", message_id: "m1@acme.example" }, [], true],
]) {
	allow(OPEN, TA);
	triggers = [trigger()];
	answers = { lookup: lookup({ watch: null }), mine: mineAnswer, [action]: answer };
	reset();
	addon[fn](event({}, { account: "ACME", ...params }));
	const label = `${fn} ${JSON.stringify(params)} ${JSON.stringify(answer)}`;
	assert.deepEqual(allowed(), left, label);
	assert.equal(triggers.length, removed ? 0 : 1, label);
}
allow(OPEN, TA);
triggers = [trigger()];
answers = { set_opt_in: { ok: true, opted_in: false }, mine: mineAnswer };
addon.onOptIn(event({}, { enabled: "0", home: "1" }));
assert.equal(triggers.length, 0, "turning capture off for yourself removes it");
assert.deepEqual(allowed(), [], "and empties the list");
// The list is the person's: their click takes the thread off it even when ERPNext refuses or fails,
// so a broken or hostile ERPNext cannot keep a thread on the hourly read list.
const NO = { ok: false, error: "failed", message: "Something went wrong in ERPNext." };
for (const [fn, action, params, left] of [
	["onUnwatch", "unwatch", {}, [TA]],
	["onUnwatch", "unwatch", { home: "1", watch: "WET-a", thread: TA }, [OPEN]],
	["onUndoThread", "undo", {}, [TA]],
]) {
	allow(OPEN, TA);
	triggers = [trigger()];
	answers = { lookup: lookup({ watch: null }), mine: mineAnswer, [action]: NO };
	reset();
	addon[fn](event({}, { account: "ACME", ...params }));
	assert.deepEqual(actions().slice(0, 1), [action], fn);
	assert.deepEqual(allowed(), left, `${fn} ${JSON.stringify(params)} with ERPNext refusing`);
}
allow(OPEN, TA);
triggers = [trigger()];
answers = { set_opt_in: NO, mine: mineAnswer };
addon.onOptIn(event({}, { enabled: "0", home: "1" }));
assert.deepEqual(allowed(), [], "turning capture off empties the list even when ERPNext refuses");
assert.equal(triggers.length, 0);
allow(OPEN);
triggers = [trigger()];
answers.set_opt_in = { ok: true, opted_in: true };
addon.onOptIn(event({}, { enabled: "1", home: "1" }));
assert.equal(triggers.length, 1, "turning it on leaves it");
assert.deepEqual(allowed(), [OPEN]);

// --- 7. TEST_SITE_USERS, and a header that says so ------------------------------------------------------

answers = { mine: HOME() };
reset();
card = addon.onHomepage({});
assert.ok(urls[0].startsWith("https://erp.sapphirefountains.com/api/method/"));
assert.equal(subtitle(card), "Open an email to log it");
scriptProps = { TEST_SITE_USERS: "someone@sapphirefountains.com, Sales@SapphireFountains.com" };
reset();
card = addon.onHomepage({});
assert.ok(urls[0].startsWith("https://beta.erp.sapphirefountains.com/api/method/"), "a named tester goes to TEST");
assert.equal(subtitle(card), "TEST site: beta.erp.sapphirefountains.com · Open an email to log it", "and every card says so");
answers.lookup = lookup();
card = addon.onGmailMessageOpen(event())[0];
assert.equal(subtitle(card), "TEST site: beta.erp.sapphirefountains.com · Pump quote [PRJ-00010]");
scriptProps = { TEST_SITE_USERS: "someone@sapphirefountains.com", ERP_URL: "https://erp.sapphirefountains.com/" };
reset();
card = addon.onHomepage({});
assert.ok(urls[0].startsWith("https://erp.sapphirefountains.com/api/method/"), "everyone else stays where ERP_URL says");
assert.equal(subtitle(card), "Open an email to log it");
scriptProps = { ERP_URL: "https://beta.erp.sapphirefountains.com" };
card = addon.onHomepage({});
assert.equal(subtitle(card), "TEST site: beta.erp.sapphirefountains.com · Open an email to log it", "ERP_URL left on TEST shows too");
scriptProps = {};

console.log("gmail add-on hourly check: all checks passed");
