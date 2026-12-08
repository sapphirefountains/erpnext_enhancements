#!/usr/bin/env node
/**
 * v1.885.0: Add Project Files, the browser half (public/js/project_enhancements/project_files_upload.js).
 *
 * The server half (google_drive/project_files.py) is held by
 * erpnext_enhancements/tests/test_project_files_upload.py. This one runs the real form script in a vm
 * over a stub of the frappe 16.61 pieces it calls, a stand-in jQuery and a fake XMLHttpRequest, and
 * holds:
 *
 *  - the pure helpers: sizes, the iPhone "image.jpg" rename, the chunk plan (Frappe's own cut: at
 *    least one part, even for an empty file), the size limit, the reason read out of a failed Frappe
 *    response, Automatic's folder, the note under the button (escaped), the closing summary;
 *  - the form: refresh never writes frm.doc and never touches history; the button and note show only
 *    on a saved Project the person may write; a new Project or a refused context opens nothing;
 *  - the upload: each file goes, one at a time, to Frappe's /api/method/upload_file with the CSRF
 *    header, doctype/docname, method = receive_project_file, the chosen folder, is_private 1, and
 *    NO `optimize` (Frappe's uploader shrinks photos over 200 KB to 1024x768); a file larger than
 *    frappe.boot.file_chunk_size goes in parts with Frappe's chunk fields, a one-part file without
 *    them; a double tap on Upload sends nothing twice; a lost connection fails the row with Retry,
 *    and Retry sends it again under the same upload_key (every chunk carries it, each file its own);
 *    a file over the limit is never sent, and its message follows the Attachment Sync setting; a
 *    held file reads as held; each
 *    link File lands in Attachments, and the sidebar reloads once per batch, but only while the same
 *    project is still on screen;
 *  - the source: one IIFE (Project's doctype_js files share one function scope), self-contained
 *    (no frappe.require, so a stale bundle in a tab open across a deploy cannot break it), listed in
 *    hooks.py for Project;
 *  - the fixtures: the button, its section and note exist on Project, sit in the Details tab, the
 *    next tab starts after the note, and the File fields for held files and upload keys exist,
 *    hidden and not copied.
 *
 * Every name here is invented.
 *
 * Run: node scripts/test_project_files_upload.mjs
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.join(HERE, "..");
const APP = path.join(ROOT, "erpnext_enhancements");
const SCRIPT = path.join(APP, "public", "js", "project_enhancements", "project_files_upload.js");
const SOURCE = fs.readFileSync(SCRIPT, "utf8");
const UPLOAD_METHOD = "erpnext_enhancements.google_drive.project_files.receive_project_file";
const CONTEXT_METHOD = "erpnext_enhancements.google_drive.project_files.get_upload_context";
const BUTTON = "custom_btn_add_project_files";
const NOTE = "custom_project_files_note";

let passed = 0;
async function check(label, fn) {
	try {
		await fn();
		passed += 1;
	} catch (e) {
		console.error(`FAIL ${label}`);
		throw e;
	}
}

// Objects made inside the vm have the vm's prototypes; compare them as plain data.
const plain = (value) => JSON.parse(JSON.stringify(value));

const settle = async (rounds = 60) => {
	for (let i = 0; i < rounds; i += 1) await new Promise((r) => setImmediate(r));
};

// frappe 16.61 frappe.utils.escape_html
function escape_html(txt) {
	const map = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "/": "&#x2F;", "`": "&#x60;", "=": "&#x3D;" };
	return String(txt).replace(/[&<>"'`=/]/g, (c) => map[c]);
}

function fill(text, args) {
	return String(text).replace(/\{(\d+)\}/g, (m, i) => (args && args[i] != null ? args[i] : m));
}

// ------------------------------------------------------------------ the stand-ins

/** A stand-in for the jQuery objects the script builds from HTML: records handlers and output. */
class El {
	constructor(html) {
		this.raw = html;
		this.handlers = [];
		this.parts = {};
		this.triggered = [];
	}
	on(events, selector, handler) {
		if (typeof selector === "function") [selector, handler] = [null, selector];
		this.handlers.push({ events: events.split(/\s+/), selector, handler });
		return this;
	}
	handler(event, selector) {
		const found = this.handlers.find((h) => h.events.includes(event) && (selector === undefined || h.selector === selector));
		assert.ok(found, `no ${event} handler for ${selector}`);
		return found.handler;
	}
	/** Every handler bound to the event, in binding order, as jQuery runs them. */
	fire(event, arg) {
		const bound = this.handlers.filter((h) => h.events.includes(event));
		assert.ok(bound.length, `no ${event} handler`);
		bound.forEach((h) => h.handler(arg));
	}
	find(selector) {
		const el = this;
		const found = {
			trigger(event) {
				el.triggered.push([selector, event]);
				return found;
			},
			addClass() {
				return found;
			},
			removeClass() {
				return found;
			},
		};
		return found;
	}
	filter(selector) {
		const el = this;
		return {
			html(value) {
				el.parts[selector] = value;
			},
			text(value) {
				el.parts[selector] = value;
			},
		};
	}
}

function make_world({ touch = false, context = {}, chunk = 25 * 1024 * 1024 } = {}) {
	const world = {
		registered: [],
		calls: [],
		msgprints: [],
		alerts: [],
		dialogs: [],
		xhrs: [],
		history_touched: [],
		responder: null,
		context: {
			can_upload: true,
			drive_configured: true,
			folder_linked: true,
			folder_missing: false,
			pending: 0,
			max_file_size: 300 * 1024 * 1024,
			targets: [
				{ label: "Automatic", value: "auto" },
				{ label: "Project folder", value: "/" },
				{ label: "Project Management › Pictures", value: "Project Management/Pictures" },
			],
			...context,
		},
	};

	class Dialog {
		constructor(opts) {
			this.opts = opts;
			this.values = { target: opts.fields.find((f) => f.fieldname === "target").default };
			const wrapper = () => ({
				empty() {
					return this;
				},
				append(child) {
					this.child = child;
					return this;
				},
			});
			this.fields_dict = { picker: { $wrapper: wrapper() }, queue: { $wrapper: wrapper() } };
			this.modal_body = new El("<div class='modal-body'></div>");
			this.wrapper_events = [];
			const self = this;
			this.$wrapper = {
				find: () => self.modal_body,
				on: (event, handler) => self.wrapper_events.push([event, handler]),
			};
			this.button = {
				label: "",
				disabled: false,
				prop(name, value) {
					if (name === "disabled") this.disabled = value;
					return this;
				},
				toggleClass() {
					return this;
				},
				text(value) {
					this.label = value;
				},
			};
			world.dialogs.push(this);
		}
		get_value(field) {
			return this.values[field];
		}
		get_primary_btn() {
			return this.button;
		}
		set_btn_label(button, label) {
			button.label = label;
		}
		show() {
			this.shown = true;
		}
		get pick() {
			return this.fields_dict.picker.$wrapper.child;
		}
		get list() {
			return this.fields_dict.queue.$wrapper.child;
		}
	}

	class FormData {
		constructor() {
			this.entries = [];
		}
		append(key, value, filename) {
			this.entries.push([key, value, filename]);
		}
		get(key) {
			const hit = this.entries.find((e) => e[0] === key);
			return hit ? hit[1] : undefined;
		}
		has(key) {
			return this.entries.some((e) => e[0] === key);
		}
	}

	class XMLHttpRequest {
		constructor() {
			this.headers = {};
			this.listeners = {};
			this.upload_listeners = {};
			this.upload = { addEventListener: (event, handler) => (this.upload_listeners[event] = handler) };
			world.xhrs.push(this);
		}
		addEventListener(event, handler) {
			this.listeners[event] = handler;
		}
		open(method, url, async_) {
			Object.assign(this, { method, url, async_ });
		}
		setRequestHeader(key, value) {
			this.headers[key] = value;
		}
		send(form) {
			this.form = form;
			setImmediate(() => (world.responder || default_responder)(this, world));
		}
		reply(status, body) {
			this.status = status;
			this.responseText = typeof body === "string" ? body : JSON.stringify(body);
			const file = this.form.get("file");
			if (this.upload_listeners.progress) this.upload_listeners.progress({ lengthComputable: true, loaded: file.size });
			this.listeners.load();
		}
		fail() {
			this.status = 0;
			this.listeners.error();
		}
	}

	const forbid = (what) => () => {
		world.history_touched.push(what);
		throw new Error(`history.${what} called`);
	};
	const history = { pushState: forbid("pushState"), replaceState: forbid("replaceState"), back: forbid("back"), go: forbid("go") };
	const window = { matchMedia: () => ({ matches: touch }), history };

	const frappe = {
		ui: {
			form: { on: (doctype, handlers) => world.registered.push([doctype, handlers]) },
			Dialog,
		},
		call(opts) {
			world.calls.push(opts);
			return Promise.resolve({ message: world.context });
		},
		msgprint: (message) => world.msgprints.push(message),
		show_alert: (opts) => world.alerts.push(opts),
		boot: { file_chunk_size: chunk },
		csrf_token: "csrf-token-0001",
		utils: { escape_html },
	};

	const document = {
		styles: 0,
		getElementById(id) {
			return this.styles && id === "ee-project-files-style" ? {} : null;
		},
		createElement: () => ({}),
		head: {
			appendChild: () => {
				document.styles += 1;
			},
		},
	};

	const $ = (target) => (typeof target === "string" ? new El(target) : target);
	const context_ = vm.createContext({
		window,
		history,
		frappe,
		document,
		$,
		__: (text, args) => fill(text, args),
		XMLHttpRequest,
		FormData,
		Promise,
		setTimeout,
		console,
	});
	vm.runInContext(SOURCE, context_, { filename: SCRIPT });
	world.window = window;
	world.helpers = window.erpnext_enhancements_project_files;
	assert.equal(world.registered.length, 1, "one frappe.ui.form.on block");
	assert.equal(world.registered[0][0], "Project");
	world.handlers = world.registered[0][1];
	return world;
}

function default_responder(xhr, world) {
	const index = xhr.form.get("chunk_index");
	const total = xhr.form.get("total_chunk_count");
	if (index != null && Number(index) < Number(total) - 1) return xhr.reply(200, {});
	world.served = (world.served || 0) + 1;
	const name = xhr.form.get("file")[1] || xhr.form.entries.find((e) => e[0] === "file")[2];
	xhr.reply(200, {
		message: {
			name: `file-${world.served}`,
			file_name: name,
			file_url: `https://drive.google.com/file/d/drive-id-${world.served}/view`,
			stored: "drive",
			message: "Saved to Google Drive.",
		},
	});
}

/** A frm whose doc throws on any write: nothing here may make the form "Not Saved". */
function make_frm({ name = "PRJ-TEST-0001", is_new = false, can_write = true, doc = {} } = {}) {
	const make_doc = (values) =>
		new Proxy(values, {
			set(target, key) {
				throw new Error(`frm.doc.${String(key)} written`);
			},
			deleteProperty(target, key) {
				throw new Error(`frm.doc.${String(key)} deleted`);
			},
		});
	const frm = {
		doc: make_doc({ doctype: "Project", name, ...doc }),
		make_doc,
		toggles: {},
		note: undefined,
		attached: [],
		reloads: 0,
		is_new: () => is_new,
		has_perm: (ptype) => ptype !== "write" || can_write,
		toggle_display(field, show) {
			this.toggles[field] = show;
		},
		fields_dict: {
			[NOTE]: {
				$wrapper: {
					html: (html) => {
						frm.note = html;
					},
				},
			},
		},
		attachments: { update_attachment: (file) => frm.attached.push(file) },
		sidebar: {
			reload_docinfo: () => {
				frm.reloads += 1;
			},
		},
		dirty() {
			throw new Error("frm.dirty() called");
		},
	};
	return frm;
}

function fake_file(name, size) {
	return {
		name,
		size,
		slice: (start, end) => ({ size: end - start, start, end, of: name }),
	};
}

async function open_dialog(world, frm) {
	world.handlers[BUTTON](frm);
	await settle();
	return world.dialogs[world.dialogs.length - 1];
}

function pick_files(dialog, files) {
	const target = { files, value: "C:\\fakepath\\x" };
	dialog.pick.handler("change", "input[type=file]")({ target });
	assert.equal(target.value, "", "the input is cleared so the same photo can be picked again");
}

function sent(world) {
	return world.xhrs.map((xhr) => ({
		xhr,
		name: xhr.form.entries.find((e) => e[0] === "file")[2],
		part: xhr.form.get("file"),
		get: (key) => xhr.form.get(key),
		has: (key) => xhr.form.has(key),
	}));
}

// ------------------------------------------------------------------ the pure helpers

await check("format_size reads like a phone's own file list", () => {
	const { format_size } = make_world().helpers;
	assert.equal(format_size(0), "0 B");
	assert.equal(format_size(900), "900 B");
	assert.equal(format_size(2048), "2 KB");
	assert.equal(format_size(5.5 * 1024 * 1024), "5.5 MB");
	assert.equal(format_size(2 * 1024 * 1024 * 1024), "2.00 GB");
	assert.equal(format_size(undefined), "0 B");
});

await check("an iPhone camera shot called image.jpg is renamed by date; real names are kept", () => {
	const { upload_name } = make_world().helpers;
	const at = new Date(2026, 11, 8, 9, 5, 3);
	assert.equal(upload_name("image.jpg", at), "Photo 2026-12-08 09.05.03.jpg");
	assert.equal(upload_name("IMAGE.JPEG", at), "Photo 2026-12-08 09.05.03.jpeg");
	assert.equal(upload_name("image.MOV", at), "Video 2026-12-08 09.05.03.mov");
	assert.equal(upload_name("image.mp4", at), "Video 2026-12-08 09.05.03.mp4");
	assert.equal(upload_name("IMG_4412.HEIC", at), "IMG_4412.HEIC");
	assert.equal(upload_name("image of pump.jpg", at), "image of pump.jpg");
	assert.equal(upload_name("Site plan.pdf", at), "Site plan.pdf");
	assert.equal(upload_name("  ", at), "file");
});

await check("the chunk plan is Frappe's own cut, and an empty file still sends one part", () => {
	const { chunk_plan } = make_world().helpers;
	assert.deepEqual(plain(chunk_plan(0, 10)), [{ index: 0, offset: 0, end: 0 }]);
	assert.deepEqual(plain(chunk_plan(10, 10)), [{ index: 0, offset: 0, end: 10 }]);
	assert.deepEqual(plain(chunk_plan(25, 10)), [
		{ index: 0, offset: 0, end: 10 },
		{ index: 1, offset: 10, end: 20 },
		{ index: 2, offset: 20, end: 25 },
	]);
	assert.equal(chunk_plan(60 * 1024 * 1024, undefined).length, 3, "25 MB default chunk");
});

await check("too_large only refuses above a known limit", () => {
	const { too_large } = make_world().helpers;
	assert.equal(too_large(101, 100), true);
	assert.equal(too_large(100, 100), false);
	assert.equal(too_large(10 ** 12, 0), false);
	assert.equal(too_large(10 ** 12, undefined), false);
});

await check("the over-limit message matches the Attachment Sync setting", () => {
	const { too_large_message } = make_world().helpers;
	assert.match(too_large_message(100, true), /shows here within the hour/);
	const off = too_large_message(100, false);
	assert.doesNotMatch(off, /within the hour/, "nothing would bring it here");
	assert.match(off, /Attachment Sync is off/);
	assert.match(off, /Open Drive Folder/);
});

await check("each file's key is one the server accepts, and no two are alike", () => {
	const { make_key } = make_world().helpers;
	const keys = new Set();
	for (let i = 0; i < 200; i += 1) {
		const key = make_key();
		assert.match(key, /^[A-Za-z0-9_-]{16,64}$/);
		keys.add(key);
	}
	assert.equal(keys.size, 200);
});

await check("a failed upload says why, in words, from Frappe's response", () => {
	const { server_message } = make_world().helpers;
	const thrown = JSON.stringify({
		_server_messages: JSON.stringify([JSON.stringify({ message: "This file is larger than <b>300 MB</b>." })]),
	});
	assert.equal(server_message(thrown, 417), "This file is larger than 300 MB.");
	assert.equal(server_message(JSON.stringify({ exception: "frappe.exceptions.ValidationError: Bad folder" }), 417), "Bad folder");
	assert.match(server_message("", 403), /not allowed/);
	assert.match(server_message("<html>", 413), /too large/);
	assert.match(server_message("", 0), /No connection/);
	assert.match(server_message("oops", 502), /\(502\).*Retry/);
});

await check("Automatic sends photos and videos to Pictures and the rest to the project folder", () => {
	const { automatic_folder } = make_world().helpers;
	for (const name of ["a.jpg", "b.JPEG", "c.heic", "d.png", "e.mov", "f.MP4", "g.webm"]) {
		assert.equal(automatic_folder(name), "Project Management › Pictures", name);
	}
	for (const name of ["plan.pdf", "bid.xlsx", "notes", "drawing.dwg"]) {
		assert.equal(automatic_folder(name), "Project folder", name);
	}
});

await check("the note under the button: linked, not yet made, missing; nothing on a new doc", () => {
	const { note_html } = make_world().helpers;
	assert.equal(note_html({ __islocal: 1 }), "");
	assert.equal(note_html(null), "");
	assert.match(note_html({ custom_drive_folder_id: "x" }), /Pictures/);
	assert.match(note_html({}), /first upload creates/);
	const missing = note_html({ custom_drive_folder_id: "x", custom_drive_folder_missing: 1 });
	assert.match(missing, /ee-pf-note-warn/);
	assert.match(missing, /missing/);
	assert.match(missing, /Drive Link Manager/);
	assert.doesNotMatch(note_html({ custom_drive_folder_id: "<script>" }), /<script>/, "the folder id is never drawn");
});

await check("the closing summary counts each outcome", () => {
	const { summary } = make_world().helpers;
	assert.equal(summary([]), "");
	assert.equal(
		summary([{ state: "drive" }, { state: "drive" }, { state: "erpnext" }, { state: "failed" }, { state: "too_large" }]),
		"2 saved to Google Drive · 1 kept in ERPNext for now, moving to Drive by itself · 2 not added"
	);
});

await check("the helpers name the server's real endpoints", () => {
	const { helpers } = make_world();
	assert.equal(helpers.UPLOAD_METHOD, UPLOAD_METHOD);
	assert.equal(helpers.CONTEXT_METHOD, CONTEXT_METHOD);
	const server = fs.readFileSync(path.join(APP, "google_drive", "project_files.py"), "utf8");
	assert.match(server, /@frappe\.whitelist\(methods=\["POST"\]\)\s*\ndef receive_project_file\(/);
	assert.match(server, /@frappe\.whitelist\(methods=\["GET"\]\)\s*\ndef get_upload_context\(/);
	assert.match(server, /AUTO_TARGET = "auto"/, "the dialog's Automatic value is the server's");
});

// ------------------------------------------------------------------ the form

await check("refresh shows the button and note on a saved Project the person may write", () => {
	const world = make_world();
	const frm = make_frm({ doc: { custom_drive_folder_id: "x" } });
	world.handlers.refresh(frm);
	assert.equal(frm.toggles[BUTTON], true);
	assert.equal(frm.toggles[NOTE], true);
	assert.match(frm.note, /Pictures/);
	assert.equal(world.calls.length, 0, "refresh makes no request");
	assert.deepEqual(world.history_touched, []);
});

await check("refresh hides both for a reader, and on a new Project", () => {
	const world = make_world();
	const reader = make_frm({ can_write: false });
	world.handlers.refresh(reader);
	assert.equal(reader.toggles[BUTTON], false);
	assert.equal(reader.toggles[NOTE], false);
	assert.equal(reader.note, "");
	const fresh = make_frm({ is_new: true, doc: { __islocal: 1 } });
	world.handlers.refresh(fresh);
	assert.equal(fresh.toggles[BUTTON], false);
	assert.equal(fresh.note, "");
});

await check("the button on a new Project asks to save first and opens nothing", async () => {
	const world = make_world();
	const frm = make_frm({ is_new: true });
	world.handlers[BUTTON](frm);
	await settle();
	assert.equal(world.calls.length, 0);
	assert.equal(world.dialogs.length, 0);
	assert.match(world.msgprints[0], /Save the project first/);
});

await check("the context is a GET for this project; a refusal opens no dialog", async () => {
	const world = make_world({ context: { can_upload: false } });
	const frm = make_frm();
	await open_dialog(world, frm);
	assert.equal(world.calls[0].method, CONTEXT_METHOD);
	assert.equal(world.calls[0].type, "GET");
	assert.deepEqual(plain(world.calls[0].args), { project: "PRJ-TEST-0001" });
	assert.equal(world.dialogs.length, 0);
	assert.match(world.msgprints[0], /not allowed/);
});

await check("the dialog: camera buttons on a touch screen only, drop zone on a desktop, warnings", async () => {
	const phone = make_world({ touch: true, context: { drive_configured: false, folder_missing: true, pending: 2 } });
	const on_phone = await open_dialog(phone, make_frm());
	assert.match(on_phone.pick.raw, /data-pick="photo"/);
	assert.match(on_phone.pick.raw, /data-pick="video"/);
	assert.match(on_phone.pick.raw, /accept="image\/\*" capture="environment"/);
	assert.match(on_phone.pick.raw, /accept="video\/\*" capture="environment"/);
	assert.match(on_phone.pick.raw, /data-input="files" multiple/);
	assert.doesNotMatch(on_phone.pick.raw, /ee-pf-drop/);
	assert.match(on_phone.pick.raw, /not set up on this site/);
	assert.match(on_phone.pick.raw, /folder is missing/);
	assert.match(on_phone.pick.raw, /2 file\(s\) on this project are waiting/);
	on_phone.pick.handler("click", "[data-pick]")({
		preventDefault() {},
		currentTarget: { attr: (name) => (name === "data-pick" ? "photo" : null) },
	});
	assert.deepEqual(on_phone.pick.triggered, [['[data-input="photo"]', "click"]], "Take photo opens the camera input");

	const desk = make_world();
	const on_desk = await open_dialog(desk, make_frm());
	assert.doesNotMatch(on_desk.pick.raw, /data-pick="photo"/);
	assert.match(on_desk.pick.raw, /ee-pf-drop/);
	assert.doesNotMatch(on_desk.pick.raw, /ee-pf-note-warn/);
	const target = on_desk.opts.fields.find((f) => f.fieldname === "target");
	assert.equal(target.fieldtype, "Select");
	assert.equal(target.default, "auto");
	assert.deepEqual(
		plain(target.options.map((o) => o.value)),
		["auto", "/", "Project Management/Pictures"],
		"the server's folder choices, as {label, value}"
	);
	assert.equal(on_desk.button.disabled, true, "Upload is off until a file is picked");
});

await check("Upload sends each file to upload_file, one at a time, in Frappe's chunks, without optimize", async () => {
	const world = make_world({ chunk: 10 });
	const frm = make_frm();
	const dialog = await open_dialog(world, frm);
	pick_files(dialog, [fake_file("image.jpg", 7), fake_file("Site plan.pdf", 25)]);
	assert.equal(dialog.button.label, "Upload 2");
	assert.equal(dialog.button.disabled, false);
	assert.match(dialog.list.parts[".ee-pf-list"], /Ready, to Project Management › Pictures/);
	assert.match(dialog.list.parts[".ee-pf-list"], /Ready, to Project folder/);

	dialog.opts.primary_action();
	await settle();

	const posts = sent(world);
	assert.equal(posts.length, 4, "one part for the photo, three for the 25-byte PDF at 10 bytes a part");
	for (const post of posts) {
		assert.equal(post.xhr.method, "POST");
		assert.equal(post.xhr.url, "/api/method/upload_file");
		assert.equal(post.xhr.async_, true);
		assert.equal(post.xhr.headers["X-Frappe-CSRF-Token"], "csrf-token-0001");
		assert.equal(post.get("doctype"), "Project");
		assert.equal(post.get("docname"), "PRJ-TEST-0001");
		assert.equal(post.get("method"), UPLOAD_METHOD);
		assert.equal(post.get("target"), "auto");
		assert.equal(post.get("is_private"), 1);
		assert.equal(post.get("folder"), "Home/Attachments");
		assert.equal(post.has("optimize"), false, "never shrink a project photo");
		assert.equal(post.has("max_width"), false);
		assert.equal(post.has("file_url"), false);
		assert.equal(post.has("library_file_name"), false);
	}
	const [photo, ...pdf] = posts;
	assert.match(photo.name, /^Photo \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.jpg$/, "the iPhone name is replaced");
	assert.equal(photo.part.size, 7);
	assert.equal(photo.get("total_file_size"), 7);
	assert.equal(photo.has("chunk_index"), false, "a one-part file sends no chunk fields");
	assert.deepEqual(
		pdf.map((p) => [p.name, p.get("chunk_index"), p.get("total_chunk_count"), p.get("chunk_byte_offset"), p.part.size, p.get("total_file_size")]),
		[
			["Site plan.pdf", 0, 3, 0, 10, 25],
			["Site plan.pdf", 1, 3, 10, 10, 25],
			["Site plan.pdf", 2, 3, 20, 5, 25],
		]
	);

	assert.deepEqual(
		frm.attached.map((f) => [f.name, f.is_private]),
		[
			["file-1", 1],
			["file-2", 1],
		],
		"each link File lands in Attachments once, after its last part"
	);
	assert.match(frm.attached[1].file_url, /^https:\/\/drive\.google\.com\//);
	assert.equal(frm.reloads, 1, "the sidebar reloads once per batch");
	assert.equal(dialog.list.parts[".ee-pf-done"], "2 saved to Google Drive");
	assert.match(dialog.list.parts[".ee-pf-list"], /ee-pf-ok/);
	assert.match(dialog.list.parts[".ee-pf-list"], /data-act=|href="https:&#x2F;&#x2F;drive/, "an Open link per saved file");
	assert.equal(dialog.button.label, "Upload");
	assert.equal(dialog.button.disabled, true);
	assert.deepEqual(world.history_touched, []);
});

await check("the chosen folder is what is sent", async () => {
	const world = make_world();
	const dialog = await open_dialog(world, make_frm());
	dialog.values.target = "Project Management/Pictures";
	pick_files(dialog, [fake_file("Pump.pdf", 3)]);
	dialog.opts.primary_action();
	await settle();
	assert.equal(sent(world)[0].get("target"), "Project Management/Pictures");
});

await check("a double tap on Upload sends nothing twice", async () => {
	const world = make_world();
	const frm = make_frm();
	const dialog = await open_dialog(world, frm);
	pick_files(dialog, [fake_file("a.pdf", 3), fake_file("b.pdf", 4)]);
	dialog.opts.primary_action();
	dialog.opts.primary_action();
	await settle();
	dialog.opts.primary_action();
	await settle();
	assert.deepEqual(
		sent(world).map((p) => p.name),
		["a.pdf", "b.pdf"]
	);
	assert.equal(frm.attached.length, 2);
});

await check("a lost connection fails the row with Retry, and Retry sends it again", async () => {
	const world = make_world();
	let attempts = 0;
	world.responder = (xhr, w) => {
		attempts += 1;
		if (attempts === 1) return xhr.fail();
		return default_responder(xhr, w);
	};
	const frm = make_frm();
	const dialog = await open_dialog(world, frm);
	pick_files(dialog, [fake_file("Pump curve.pdf", 3)]);
	dialog.opts.primary_action();
	await settle();
	assert.match(dialog.list.parts[".ee-pf-list"], /No connection/);
	assert.match(dialog.list.parts[".ee-pf-list"], /data-act="retry"/);
	assert.equal(dialog.list.parts[".ee-pf-done"], "1 not added");
	assert.equal(frm.attached.length, 0);
	assert.equal(dialog.button.disabled, true, "nothing is waiting until Retry");

	dialog.list.handler("click", "[data-act]")({
		preventDefault() {},
		currentTarget: {
			attr: (name) => (name === "data-act" ? "retry" : null),
			closest: () => ({ attr: () => "1" }),
		},
	});
	assert.equal(dialog.button.disabled, false);
	dialog.opts.primary_action();
	await settle();
	assert.equal(sent(world).length, 2);
	assert.equal(frm.attached.length, 1);
	assert.equal(dialog.list.parts[".ee-pf-done"], "1 saved to Google Drive");
	// The failure may have been a lost answer: the retry carries the same key, so the server can
	// answer with the file it already saved instead of adding it twice.
	const [first, second] = sent(world);
	assert.match(first.get("upload_key"), /^[A-Za-z0-9_-]{16,64}$/);
	assert.equal(second.get("upload_key"), first.get("upload_key"));
});

await check("every chunk of one file carries its key, and each file its own", async () => {
	const world = make_world({ chunk: 4 });
	const frm = make_frm();
	const dialog = await open_dialog(world, frm);
	pick_files(dialog, [fake_file("Drone.mov", 10), fake_file("a.pdf", 3)]);
	dialog.opts.primary_action();
	await settle();
	const parts = sent(world);
	assert.equal(parts.length, 4, "three chunks and one");
	const movie = new Set(parts.slice(0, 3).map((p) => p.get("upload_key")));
	assert.equal(movie.size, 1);
	assert.notEqual(parts[3].get("upload_key"), parts[0].get("upload_key"));
});

await check("Frappe's refusal is shown in its own words", async () => {
	const world = make_world();
	world.responder = (xhr) =>
		xhr.reply(403, { _server_messages: JSON.stringify([JSON.stringify({ message: "Not permitted for this project" })]) });
	const dialog = await open_dialog(world, make_frm());
	pick_files(dialog, [fake_file("a.pdf", 3)]);
	dialog.opts.primary_action();
	await settle();
	assert.match(dialog.list.parts[".ee-pf-list"], /Not permitted for this project/);
	assert.match(dialog.list.parts[".ee-pf-list"], /ee-pf-bad/);
});

await check("a reply with no File is a failure, not a silent success", async () => {
	const world = make_world();
	world.responder = (xhr) => xhr.reply(200, {});
	const frm = make_frm();
	const dialog = await open_dialog(world, frm);
	pick_files(dialog, [fake_file("a.pdf", 3)]);
	dialog.opts.primary_action();
	await settle();
	assert.match(dialog.list.parts[".ee-pf-list"], /did not confirm/);
	assert.equal(frm.attached.length, 0);
});

await check("a file over the limit is never sent, and says where to put it instead", async () => {
	const world = make_world({ context: { max_file_size: 100 } });
	const frm = make_frm();
	const dialog = await open_dialog(world, frm);
	pick_files(dialog, [fake_file("Drone.mov", 500), fake_file("a.pdf", 3)]);
	assert.match(dialog.list.parts[".ee-pf-list"], /Larger than 100 B/);
	assert.match(dialog.list.parts[".ee-pf-list"], /Open Drive Folder/);
	assert.match(dialog.list.parts[".ee-pf-list"], /Attachment Sync is off/, "the context did not say it is on");
	assert.equal(dialog.button.label, "Upload 1");
	dialog.opts.primary_action();
	await settle();
	assert.deepEqual(
		sent(world).map((p) => p.name),
		["a.pdf"]
	);
	assert.equal(dialog.list.parts[".ee-pf-done"], "1 saved to Google Drive · 1 not added");
});

await check("a file the server kept in ERPNext reads as held, not as saved", async () => {
	const world = make_world();
	world.responder = (xhr) =>
		xhr.reply(200, {
			message: {
				name: "file-9",
				file_name: "a.pdf",
				file_url: "/private/files/a.pdf",
				stored: "erpnext",
				message: "Kept in ERPNext for now; it moves to Google Drive by itself.",
			},
		});
	const frm = make_frm();
	const dialog = await open_dialog(world, frm);
	pick_files(dialog, [fake_file("a.pdf", 3)]);
	dialog.opts.primary_action();
	await settle();
	assert.match(dialog.list.parts[".ee-pf-list"], /ee-pf-held/);
	assert.match(dialog.list.parts[".ee-pf-list"], /moves to Google Drive by itself/);
	assert.equal(dialog.list.parts[".ee-pf-done"], "1 kept in ERPNext for now, moving to Drive by itself");
	assert.equal(frm.attached.length, 1, "a held file is still an attachment");
});

await check("Remove takes a waiting file off the list before Upload", async () => {
	const world = make_world();
	const dialog = await open_dialog(world, make_frm());
	pick_files(dialog, [fake_file("wrong.jpg", 3), fake_file("right.jpg", 3)]);
	dialog.list.handler("click", "[data-act]")({
		preventDefault() {},
		currentTarget: {
			attr: (name) => (name === "data-act" ? "remove" : null),
			closest: () => ({ attr: () => "1" }),
		},
	});
	assert.equal(dialog.button.label, "Upload 1");
	dialog.opts.primary_action();
	await settle();
	assert.deepEqual(
		sent(world).map((p) => p.name),
		["right.jpg"]
	);
});

await check("after a move to another project, nothing is drawn into that project's sidebar", async () => {
	const world = make_world();
	const frm = make_frm();
	world.responder = (xhr, w) => {
		frm.doc = frm.make_doc({ doctype: "Project", name: "PRJ-TEST-0002" }); // frappe swaps frm.doc on a route
		default_responder(xhr, w);
	};
	const dialog = await open_dialog(world, frm);
	pick_files(dialog, [fake_file("a.pdf", 3)]);
	dialog.opts.primary_action();
	await settle();
	assert.equal(sent(world)[0].get("docname"), "PRJ-TEST-0001", "the file still goes to the project it was picked on");
	assert.equal(frm.attached.length, 0);
	assert.equal(frm.reloads, 0);
});

await check("closing the dialog mid-upload says the uploads carry on", async () => {
	const world = make_world();
	world.responder = () => {}; // never answers
	const dialog = await open_dialog(world, make_frm());
	pick_files(dialog, [fake_file("a.pdf", 3)]);
	dialog.opts.primary_action();
	await settle();
	const [event, on_hide] = dialog.wrapper_events.find((e) => e[0] === "hide.bs.modal");
	assert.equal(event, "hide.bs.modal");
	on_hide();
	assert.match(world.alerts[0].message, /carry on/);
});

await check("drop on a desktop adds the files", async () => {
	const world = make_world();
	const dialog = await open_dialog(world, make_frm());
	dialog.modal_body.fire("drop", {
		preventDefault() {},
		originalEvent: { dataTransfer: { files: [fake_file("a.pdf", 3), fake_file("b.png", 3)] } },
	});
	assert.equal(dialog.button.label, "Upload 2");
});

// ------------------------------------------------------------------ the source and the wiring

await check("the script is one IIFE and self-contained", () => {
	const body = SOURCE.replace(/^\s*\/\*\*[\s\S]*?\*\/\s*/, "").trim();
	assert.ok(body.startsWith("(function () {"), "starts an IIFE: Project's doctype_js files share one scope");
	assert.ok(body.endsWith("})();"), "ends the IIFE");
	assert.doesNotMatch(SOURCE, /frappe\.require\(/, "no bundle to meet stale in a tab open across a deploy");
	assert.doesNotMatch(SOURCE, /window\.sf_/);
	assert.doesNotMatch(SOURCE, /frm\.(set_value|dirty|doc\.\w+\s*=[^=])/, "never writes the form");
	assert.doesNotMatch(SOURCE, /history\.(push|replace)State|frappe\.set_route/, "never touches Back/Forward");
});

await check("hooks.py loads it for Project", () => {
	const hooks = fs.readFileSync(path.join(APP, "hooks.py"), "utf8");
	const start = hooks.indexOf("doctype_js");
	assert.ok(start >= 0);
	const project = hooks.indexOf('"Project": [', start);
	assert.ok(project >= 0, "a Project list in doctype_js");
	const end = hooks.indexOf("]", project);
	assert.ok(hooks.slice(project, end).includes('"public/js/project_enhancements/project_files_upload.js"'));
});

await check("the button, its section and note sit on the Details tab; the held-file field is hidden", () => {
	const fields = JSON.parse(fs.readFileSync(path.join(APP, "fixtures", "custom_field.json"), "utf8"));
	const setters = JSON.parse(fs.readFileSync(path.join(APP, "fixtures", "property_setter.json"), "utf8"));
	const by = (dt, fieldname) => fields.find((f) => f.dt === dt && f.fieldname === fieldname);
	const button = by("Project", BUTTON);
	assert.ok(button, "the button field");
	assert.equal(button.fieldtype, "Button");
	assert.equal(button.label, "Add Project Files");
	assert.equal(by("Project", "custom_project_files_section").fieldtype, "Section Break");
	assert.equal(by("Project", NOTE).fieldtype, "HTML");
	for (const [fieldname, fieldtype] of [
		["custom_drive_pending_folder", "Data"],
		["custom_drive_upload_key", "Data"],
		["custom_drive_pending_attempts", "Int"],
		["custom_drive_pending_retry_at", "Datetime"],
	]) {
		const field = by("File", fieldname);
		assert.ok(field, `File.${fieldname}`);
		assert.equal(field.fieldtype, fieldtype, fieldname);
		assert.equal(field.hidden, 1, fieldname);
		assert.equal(field.read_only, 1, fieldname);
		assert.equal(field.no_copy, 1, `${fieldname}: a copied File is not the same upload`);
	}
	// The tab after the note starts after the note, not between the section and its fields.
	assert.equal(by("Project", "custom_contacts__addresses").insert_after, NOTE);

	const order = JSON.parse(setters.find((p) => p.name === "Project-main-field_order").value);
	const at = order.indexOf("custom_project_files_section");
	assert.deepEqual(order.slice(at, at + 3), ["custom_project_files_section", BUTTON, NOTE]);
	const tabs = new Set(fields.filter((f) => f.dt === "Project" && f.fieldtype === "Tab Break").map((f) => f.fieldname));
	tabs.add("details_tab"); // ERPNext's own first tab
	const tab_before = order.slice(0, at).filter((f) => tabs.has(f)).pop();
	assert.equal(tab_before, "details_tab", "inside the Details tab");
});

console.log(`ok - ${passed} checks (project_files_upload.js)`);
