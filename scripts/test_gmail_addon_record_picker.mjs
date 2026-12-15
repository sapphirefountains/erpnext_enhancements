#!/usr/bin/env node
/**
 * The Gmail add-on's record picker (v1.926.0), executed rather than grepped.
 *
 * `gmail_addon/Code.gs` is Apps Script: plain JavaScript run against Google's CardService. This
 * loads the real file into a node VM with a fake CardService that records every builder call, a
 * fake Gmail thread, and a fake ERPNext answering the add-on's `lookup` and `records` actions, then
 * draws the thread card in each state and reads back what Gmail would show. Pinned:
 *
 * - a matched Account offers its open records, with the proposal picked; a proposal that is not
 *   open (a subject tag naming a closed record) is still in the list and still picked, where before
 *   v1.926.0 the card fell back to "The Account only" without a word;
 * - "Find" sends the type, the search and the closed tick to ERPNext's `records`, lists what came
 *   back, keeps the record picked so far when it is still listed, picks the only result of a
 *   search, and otherwise leaves "The Account only" picked until the person picks;
 * - the type dropdown and the closed tick redraw the card on change, and "Find" does the same;
 * - no Account matched, or several did: the card offers "Search Accounts by name", and a matched
 *   Account can be swapped from "Not this Account?";
 * - Log sends the picked record; the account always travels as a button parameter;
 * - a refusal from `records` is said under the dropdown, never as a blank card.
 *
 * Run: node scripts/test_gmail_addon_record_picker.mjs
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CODE = fs.readFileSync(path.join(HERE, "..", "gmail_addon", "Code.gs"), "utf8");

// --- a CardService that records ------------------------------------------------------------

function widget(kind) {
	const node = { kind, calls: [] };
	const proxy = new Proxy(node, {
		get(target, prop) {
			if (prop in target) return target[prop];
			if (prop === "build") return () => node;
			return (...args) => {
				node.calls.push([prop, ...args]);
				return proxy;
			};
		},
	});
	return proxy;
}

const enumProxy = new Proxy({}, { get: (_t, prop) => String(prop) });
const CardService = new Proxy(
	{},
	{
		get(_t, prop) {
			if (String(prop).startsWith("new")) return () => widget(String(prop).slice(3));
			return enumProxy;
		},
	},
);

function arg(node, method) {
	const call = node.calls.find((c) => c[0] === method);
	return call ? call[1] : undefined;
}

/** A value made inside the VM, as a plain object of this realm, for deepStrictEqual. */
function plain(value) {
	return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
}

function sections(card) {
	return card.calls.filter((c) => c[0] === "addSection").map((c) => c[1]);
}

function widgets(section) {
	return section.calls.filter((c) => c[0] === "addWidget").map((c) => c[1]);
}

function allWidgets(card) {
	return sections(card).flatMap(widgets);
}

function field(card, name) {
	return allWidgets(card).find((w) => arg(w, "setFieldName") === name);
}

/** A dropdown's items as [label, value, selected]. */
function items(dropdown) {
	return dropdown.calls.filter((c) => c[0] === "addItem").map((c) => c.slice(1));
}

function selected(dropdown) {
	const picked = items(dropdown).filter((i) => i[2]);
	assert.equal(picked.length, 1, `exactly one item picked in ${arg(dropdown, "setFieldName")}`);
	return picked[0][1];
}

function texts(card) {
	return allWidgets(card)
		.filter((w) => w.kind === "TextParagraph")
		.map((w) => arg(w, "setText"));
}

function buttons(card) {
	const out = [];
	for (const w of allWidgets(card)) {
		let list = [w];
		if (w.kind === "ButtonSet") list = w.calls.filter((c) => c[0] === "addButton").map((c) => c[1]);
		if (w.kind === "DecoratedText") list = w.calls.filter((c) => c[0] === "setButton").map((c) => c[1]);
		for (const b of list) {
			if (b.kind !== "TextButton") continue;
			const action = arg(b, "setOnClickAction");
			out.push({ text: arg(b, "setText"), fn: action && arg(action, "setFunctionName"), params: action && plain(arg(action, "setParameters")) });
		}
	}
	return out;
}

// --- Gmail, Apps Script and a fake ERPNext ---------------------------------------------------

let answers = {};
let sent = [];

function message(id) {
	return {
		getId: () => id,
		getHeader: (name) => (name === "Message-ID" ? `<${id}@acme.example>` : ""),
		getFrom: () => "Pat Buyer <buyer@acme.example>",
		getTo: () => "sales@sapphirefountains.com",
		getCc: () => "",
		getBcc: () => "",
		getSubject: () => "Pump quote [PRJ-00010]",
		getDate: () => new Date("2026-12-14T17:30:00Z"),
		getAttachments: () => [],
		isDraft: () => false,
		isInTrash: () => false,
		getBody: () => "<p>Hello</p>",
		getPlainBody: () => "Hello",
	};
}

const thread = {
	getId: () => "thread-1",
	getFirstMessageSubject: () => "Pump quote [PRJ-00010]",
	getMessages: () => [message("m1"), message("m2")],
};

const context = vm.createContext({
	CardService,
	GmailApp: {
		setCurrentMessageAccessToken: () => {},
		getMessageById: () => ({ getThread: () => thread }),
	},
	ScriptApp: { getIdentityToken: () => "header.payload.signature" },
	PropertiesService: { getScriptProperties: () => ({ getProperty: () => null }), getUserProperties: () => ({ getProperty: () => null, setProperty: () => {} }) },
	Session: { getEffectiveUser: () => ({ getEmail: () => "sales@sapphirefountains.com" }) },
	Utilities: { base64Encode: () => "", base64DecodeWebSafe: () => [], newBlob: () => ({ getDataAsString: () => "{}" }) },
	UrlFetchApp: {
		fetch(url, req) {
			const body = JSON.parse(req.payload);
			sent.push(body);
			const answer = answers[body.action];
			const value = typeof answer === "function" ? answer(body.payload) : answer;
			return { getResponseCode: () => 200, getContentText: () => JSON.stringify({ message: value }) };
		},
	},
	JSON,
	Date,
	Math,
	String,
	Object,
});
vm.runInContext(CODE, context, { filename: "Code.gs" });
const addon = context;

function event(inputs = {}, params = {}) {
	const formInputs = {};
	for (const [k, v] of Object.entries(inputs)) formInputs[k] = { stringInputs: { value: v === null ? [] : [v] } };
	return { gmail: { accessToken: "t", messageId: "m2" }, commonEventObject: { formInputs, parameters: params } };
}

function cardOf(response) {
	// update_() answers an ActionResponse whose navigation updates the card.
	const navigation = arg(response, "setNavigation");
	return arg(navigation, "updateCard");
}

const READY = {
	ok: true,
	opted_in: true,
	status: "ready",
	messages: [],
	new_count: 2,
	logged_count: 0,
	mine_count: 0,
	account: { name: "ACME", title: "Acme Fountains" },
	account_choices: [{ name: "ACME", title: "Acme Fountains" }],
	contacts: [{ name: "CONT-1", title: "Pat Buyer" }],
	targets: [{ doctype: "Opportunity", name: "CRM-OPP-2026-00001", status: "Qualification", title: "Lobby fountain", via: null }],
	proposed: { doctype: "Project", name: "PRJ-00010", how: "explicit", title: "Plaza rebuild", status: "Completed" },
	caps: { max_file_bytes: 10485760, max_message_bytes: 26214400 },
};

// --- 1. a matched Account: the open records, the proposal picked even when it is closed --------

answers = { lookup: READY };
sent = [];
let card = addon.onGmailMessageOpen(event())[0];
let target = field(card, "target");
assert.deepEqual(
	items(target).map((i) => i[1]),
	["", "Project::PRJ-00010", "Opportunity::CRM-OPP-2026-00001"],
	"the closed proposal is listed, after The Account only",
);
assert.equal(selected(target), "Project::PRJ-00010");
assert.equal(items(target)[1][0], "PRJ-00010: Plaza rebuild (Completed)");
assert.ok(texts(card).some((t) => t.includes("from the record named in the subject")));
assert.deepEqual(sent.map((b) => b.action), ["lookup"], "no records call until the person asks");

// The finder: type dropdown and closed tick redraw on change, Find does the same, all with the Account.
const kind = field(card, "record_kind");
assert.deepEqual(items(kind).map((i) => i[1]), ["all", "opportunity", "project", "service", "event"]);
assert.equal(selected(kind), "all");
for (const name of ["record_kind", "record_closed"]) {
	const onChange = arg(field(card, name), "setOnChangeAction");
	assert.equal(arg(onChange, "setFunctionName"), "onFindRecords", `${name} redraws on change`);
	assert.deepEqual(plain(arg(onChange, "setParameters")), { account: "ACME" });
}
assert.ok(field(card, "record_query"), "a search box");
const find = buttons(card).find((b) => b.text === "Find");
assert.deepEqual([find.fn, find.params], ["onFindRecords", { account: "ACME" }]);
assert.ok(buttons(card).some((b) => b.fn === "onLog" && b.params.account === "ACME"));
// "Not this Account?" is there, folded, with the Account search.
const swap = sections(card).find((s) => arg(s, "setHeader") === "Not this Account?");
assert.ok(swap && swap.calls.some((c) => c[0] === "setCollapsible" && c[1] === true));
assert.ok(widgets(swap).some((w) => arg(w, "setFieldName") === "query"));

// A proposal that is open is listed once, not twice.
answers = { lookup: { ...READY, proposed: { doctype: "Opportunity", name: "CRM-OPP-2026-00001", how: "only_open", title: "Lobby fountain", status: "Qualification" } } };
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(items(field(card, "target")).map((i) => i[1]), ["", "Opportunity::CRM-OPP-2026-00001"]);
// No proposal: The Account only.
answers = { lookup: { ...READY, proposed: null } };
card = addon.onGmailMessageOpen(event())[0];
assert.equal(selected(field(card, "target")), "");

// --- 2. Find: what is sent, what is listed, what stays picked ----------------------------------

const PROJECTS = [
	{ doctype: "Project", name: "PRJ-00020", status: "Active", title: "Lobby fountain", via: null, open: true },
	{ doctype: "Project", name: "PRJ-00030", status: "Completed", title: "PRJ-00030", via: "CRM-OPP-2026-00002", open: false },
];
answers = {
	lookup: READY,
	records: (p) => ({ ok: true, kind: p.kind, query: (p.query || "").toLowerCase(), include_closed: !!p.include_closed, items: PROJECTS, more: false, open_count: 1, closed_count: 1 }),
};
sent = [];
card = cardOf(addon.onFindRecords(event({ record_kind: "project", record_query: "Lobby", record_closed: "1", target: "Project::PRJ-00030" }, { account: "ACME" })));
const asked = sent.find((b) => b.action === "records");
assert.deepEqual(asked.payload, { account: "ACME", kind: "project", query: "Lobby", include_closed: true });
assert.equal(sent.find((b) => b.action === "lookup").payload.account, "ACME", "the Account travels to lookup too");
target = field(card, "target");
assert.deepEqual(items(target).map((i) => i[1]), ["", "Project::PRJ-00020", "Project::PRJ-00030"], "exactly what ERPNext found");
assert.equal(selected(target), "Project::PRJ-00030", "the record picked before stays picked");
assert.equal(items(target)[2][0], "PRJ-00030 (Completed) via CRM-OPP-2026-00002", "no repeated name; the Opportunity it came through");
assert.equal(selected(field(card, "record_kind")), "project");
assert.equal(arg(field(card, "record_query"), "setValue"), "Lobby");
assert.equal(items(field(card, "record_closed"))[0][2], true, "the closed tick stays ticked");
assert.ok(texts(card).some((t) => t.includes("Found 2 records, open first")));

// The pick from before is not in the new list: The Account only until the person picks.
card = cardOf(addon.onFindRecords(event({ record_kind: "project", target: "Opportunity::CRM-OPP-2026-00001" }, { account: "ACME" })));
assert.equal(selected(field(card, "target")), "");
// A search that leaves one record picks it.
answers.records = (p) => ({ ok: true, kind: p.kind, query: "", include_closed: false, items: [PROJECTS[0]], more: false, open_count: 1, closed_count: 3 });
card = cardOf(addon.onFindRecords(event({ record_kind: "project", target: "" }, { account: "ACME" })));
assert.equal(selected(field(card, "target")), "Project::PRJ-00020");
assert.ok(texts(card).some((t) => t.includes("3 closed ones not shown")));
// Nothing open: say how many closed ones there are.
answers.records = (p) => ({ ok: true, kind: p.kind, query: "", include_closed: false, items: [], more: false, open_count: 0, closed_count: 4 });
card = cardOf(addon.onFindRecords(event({ record_kind: "event" }, { account: "ACME" })));
assert.deepEqual(items(field(card, "target")).map((i) => i[1]), [""]);
assert.ok(texts(card).some((t) => t.includes("No open Events. 4 closed ones: tick Include closed.")));
// More than a page: narrow the search.
answers.records = (p) => ({ ok: true, kind: p.kind, query: "", include_closed: false, items: PROJECTS, more: true, open_count: 30, closed_count: 0 });
card = cardOf(addon.onFindRecords(event({ record_kind: "all" }, { account: "ACME" })));
assert.ok(texts(card).some((t) => t.includes("narrow the search")));
// ERPNext refuses: the sentence is shown, the card still draws.
answers.records = { ok: false, error: "permission", message: "You cannot open that Account." };
card = cardOf(addon.onFindRecords(event({ record_kind: "project" }, { account: "ACME" })));
assert.deepEqual(items(field(card, "target")).map((i) => i[1]), [""]);
assert.ok(texts(card).some((t) => t.includes("You cannot open that Account.")));

// --- 3. Log sends the record picked --------------------------------------------------------------

answers = {
	lookup: READY,
	log: { ok: true, results: [], logged: 0, landed_on: { doctype: "Project", name: "PRJ-00030" } },
};
sent = [];
addon.onLog(event({ target: "Project::PRJ-00030" }, { account: "ACME" }));
const logged = sent.find((b) => b.action === "log").payload;
assert.equal(logged.account, "ACME");
assert.deepEqual(plain(logged.target), { doctype: "Project", name: "PRJ-00030" });
sent = [];
addon.onLog(event({ target: "" }, { account: "ACME" }));
assert.equal(sent.find((b) => b.action === "log").payload.target, null, "The Account only sends no record");

// --- 4. no Account matched, or several -----------------------------------------------------------

answers = { lookup: { ...READY, status: "unknown", account: null, account_choices: [], targets: [], proposed: null, suggestion: null } };
card = addon.onGmailMessageOpen(event())[0];
assert.ok(field(card, "query"), "Search Accounts by name");
assert.ok(buttons(card).some((b) => b.fn === "onSearch"));
assert.equal(field(card, "target"), undefined, "no record list before there is an Account");
assert.ok(!buttons(card).some((b) => b.fn === "onLog"), "nothing to log to yet");

answers = { lookup: { ...READY, status: "pick_account", account: null, account_choices: [{ name: "ACME", title: "Acme" }, { name: "GLOBEX", title: "Globex" }], targets: [], proposed: null } };
card = addon.onGmailMessageOpen(event())[0];
assert.deepEqual(items(field(card, "account")).map((i) => i[1]), ["ACME", "GLOBEX"]);
assert.ok(field(card, "query"), "several Accounts can still be searched past");

// Search → Use → the record picker for that Account.
answers = { search_accounts: { ok: true, items: [{ name: "ACME", title: "Acme Fountains" }] }, lookup: READY };
const results = cardOf(addon.onSearch(event({ query: "acme" })));
const use = buttons(results).find((b) => b.text === "Use");
assert.deepEqual([use.fn, use.params], ["onPickAccount", { account: "ACME" }]);
sent = [];
card = cardOf(addon.onPickAccount(event({}, { account: "ACME" })));
assert.equal(sent[0].payload.account, "ACME");
assert.ok(field(card, "record_kind"), "the record picker follows the Account pick");

console.log("gmail add-on record picker: all checks passed");
