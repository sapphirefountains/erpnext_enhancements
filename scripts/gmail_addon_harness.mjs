/**
 * Runs the real `gmail_addon/Code.gs` in a node VM, for the add-on's executed tests
 * (`test_gmail_addon_record_picker.mjs`, `test_gmail_addon_keep_logging.mjs`).
 *
 * Apps Script is plain JavaScript run against Google's services. Here CardService records every
 * builder call, so a test reads back what Gmail would show; Gmail is a fake thread; and UrlFetchApp
 * hands each request the add-on makes to ERPNext to the test's `onFetch(body, url)`, which answers as
 * ERPNext would (`body` is `{action, id_token, payload}`). `globals` adds or replaces services
 * (a trigger API, the Gmail advanced service) for a test that needs them.
 *
 * Not a test itself: nothing here asserts on its own.
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const CODE = fs.readFileSync(path.join(HERE, "..", "gmail_addon", "Code.gs"), "utf8");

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

export function arg(node, method) {
	const call = node.calls.find((c) => c[0] === method);
	return call ? call[1] : undefined;
}

/** A value made inside the VM, as a plain object of this realm, for deepStrictEqual. */
export function plain(value) {
	return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
}

export function sections(card) {
	return card.calls.filter((c) => c[0] === "addSection").map((c) => c[1]);
}

export function widgets(section) {
	return section.calls.filter((c) => c[0] === "addWidget").map((c) => c[1]);
}

export function allWidgets(card) {
	return sections(card).flatMap(widgets);
}

export function field(card, name) {
	return allWidgets(card).find((w) => arg(w, "setFieldName") === name);
}

/** A dropdown's items as [label, value, selected]. */
export function items(dropdown) {
	return dropdown.calls.filter((c) => c[0] === "addItem").map((c) => c.slice(1));
}

export function selected(dropdown) {
	const picked = items(dropdown).filter((i) => i[2]);
	assert.equal(picked.length, 1, `exactly one item picked in ${arg(dropdown, "setFieldName")}`);
	return picked[0][1];
}

export function texts(card) {
	return allWidgets(card)
		.filter((w) => w.kind === "TextParagraph")
		.map((w) => arg(w, "setText"));
}

export function buttons(card) {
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

/** The card an `update_()` ActionResponse navigates to. */
export function cardOf(response) {
	const navigation = arg(response, "setNavigation");
	return arg(navigation, "updateCard");
}

/** The toast an ActionResponse shows, or undefined. */
export function toastOf(response) {
	const notification = arg(response, "setNotification");
	return notification && arg(notification, "setText");
}

/** A Gmail event: form inputs and button parameters, on the open message `m2`. */
export function event(inputs = {}, params = {}) {
	const formInputs = {};
	for (const [k, v] of Object.entries(inputs)) formInputs[k] = { stringInputs: { value: v === null ? [] : [v] } };
	return { gmail: { accessToken: "t", messageId: "m2" }, commonEventObject: { formInputs, parameters: params } };
}

// --- Gmail, Apps Script and the add-on -------------------------------------------------------

export function message(id, over = {}) {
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
		...over,
	};
}

/** Apps Script's UserProperties over a plain object, so a test can read and set what the add-on keeps. */
export function userProperties(store) {
	return {
		getProperty: (key) => (key in store ? store[key] : null),
		setProperty: (key, value) => {
			store[key] = String(value);
		},
		deleteProperty: (key) => {
			delete store[key];
		},
	};
}

/**
 * Load Code.gs. `onFetch(body)` answers each ERPNext call; `messages()` is the open thread's
 * messages, asked for on every read so a test can add one; `spam()` says whether that thread is in
 * Spam; `threadId` is the open thread's Gmail ID; `userProps` is the person's UserProperties;
 * `globals` adds or replaces services.
 */
export function loadAddon({ onFetch, messages = () => [message("m1"), message("m2")], spam = () => false, threadId = "thread-1", userProps = {}, globals = {} }) {
	const thread = {
		getId: () => threadId,
		getFirstMessageSubject: () => "Pump quote [PRJ-00010]",
		getMessages: () => messages(),
		isInSpam: () => spam(),
	};
	const respond = (req, url) => {
		const value = onFetch(JSON.parse(req.payload), url);
		return { getResponseCode: () => 200, getContentText: () => JSON.stringify({ message: value }) };
	};
	const context = vm.createContext({
		CardService,
		GmailApp: {
			setCurrentMessageAccessToken: () => {},
			getMessageById: () => ({ getThread: () => thread }),
		},
		ScriptApp: { getIdentityToken: () => "header.payload.signature" },
		PropertiesService: {
			getScriptProperties: () => ({ getProperty: () => null }),
			getUserProperties: () => userProperties(userProps),
		},
		Session: { getEffectiveUser: () => ({ getEmail: () => "sales@sapphirefountains.com" }) },
		Utilities: { base64Encode: () => "", base64DecodeWebSafe: () => [], newBlob: () => ({ getDataAsString: () => "{}" }) },
		UrlFetchApp: {
			fetch: (url, req) => respond(req, url),
			fetchAll: (requests) => requests.map((req) => respond(req, req.url)),
		},
		console: { log: () => {} },
		JSON,
		Date,
		Math,
		String,
		Object,
		...globals,
	});
	vm.runInContext(CODE, context, { filename: "Code.gs" });
	return context;
}
