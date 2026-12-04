// The Comments App sends one note per press of Submit (v1.874.1).
//
// Until then the New Note dialog's Submit stayed live until the server answered, so a double-click,
// or a mouse button that bounces, called api.comments.add_comment twice and the record got two
// identical Comment rows milliseconds apart. By 2026-12-02 prod held six such pairs on Customer, five
// of them since 2026-11-29, and a triple on a Quotation. This runs the real public/js/comments.js against a stand-in for
// frappe.ui.Dialog and frappe.call that does what Frappe 16.61 does with a click: a disabled button
// fires nothing, and frappe.call answers later (`callback` on success, then `always` on every
// outcome). Every assertion below failed on the old script except the empty-note one.
//
// Run: node scripts/test_comments_app_submit.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SRC = readFileSync(
	new URL("../erpnext_enhancements/public/js/comments.js", import.meta.url),
	"utf8",
);

const ADD = "erpnext_enhancements.api.comments.add_comment";
const UPDATE = "erpnext_enhancements.api.comments.update_comment";
const DELETE = "erpnext_enhancements.api.comments.delete_comment";
const LIST = "erpnext_enhancements.api.comments.get_comments";

function harness() {
	const calls = [];
	const dialogs = [];
	const messages = [];

	class Dialog {
		constructor(opts) {
			this.opts = opts;
			this.disabled = false;
			this.hidden = false;
			dialogs.push(this);
		}
		show() {}
		hide() {
			this.hidden = true;
		}
		disable_primary_action() {
			this.disabled = true;
		}
		enable_primary_action() {
			this.disabled = false;
		}
		add_custom_action() {}
		get_field() {
			return { $wrapper: { html() {} }, quill: null };
		}
		// A mouse press on Submit: a disabled button never fires its click.
		press(values) {
			if (this.disabled) return;
			this.opts.primary_action.call(this, values);
		}
		// What a keyboard shortcut does: jQuery's trigger("click") runs the handler without
		// looking at `disabled`.
		trigger(values) {
			this.opts.primary_action.call(this, values);
		}
	}

	const ctx = {
		console,
		__: (s) => s,
		$: () => ({
			html() {
				return this;
			},
			find() {
				return [{}];
			},
			text() {
				return this;
			},
		}),
		setTimeout: () => 0,
	};
	ctx.window = ctx;
	let app_options = null;
	ctx.Vue = {
		createApp(options) {
			app_options = options;
			return { mount() {} };
		},
	};
	ctx.frappe = {
		provide(path) {
			let node = ctx;
			for (const part of path.split(".")) node = node[part] = node[part] || {};
		},
		ui: { Dialog, FileUploader: class {} },
		call(opts) {
			calls.push(opts);
		},
		confirm(_message, yes) {
			yes();
		},
		msgprint(message) {
			messages.push(message);
		},
		session: { user: "blake@example.com" },
		utils: { escape_html: (s) => String(s) },
		datetime: { str_to_user: (s) => s },
	};

	vm.createContext(ctx);
	vm.runInContext(SRC, ctx);
	const frm = {
		doc: { doctype: "Customer", name: "Test Customer" },
		fields_dict: { custom_comments_field: { wrapper: {} } },
	};
	ctx.erpnext_enhancements.render_comments_app(frm, "custom_comments_field");
	assert.ok(app_options, "render_comments_app mounted nothing");

	// A component instance the way Vue builds one: the data, with the methods bound to it.
	const app = app_options.data();
	for (const [name, fn] of Object.entries(app_options.methods)) app[name] = fn.bind(app);
	app.isLoading = false;

	const sent = (method) => calls.filter((c) => c.method === method);
	return { app, dialogs, sent, messages };
}

// The server answering one call: success runs callback, then always.
function answer_ok(call, message) {
	call.callback && call.callback({ message });
	call.always && call.always({ message });
}
function answer_error(call, exc_type) {
	call.always && call.always({ exc_type, exception: `frappe.exceptions.${exc_type}` });
}

const NOTE = { comment_text: '<div class="ql-editor read-mode"><p>Phone call</p></div>' };
const results = [];
function check(name, fn) {
	fn();
	results.push(name);
}

check("a double-click on New Note's Submit sends one note", () => {
	const { app, dialogs, sent } = harness();
	app.showAddCommentDialog();
	const dialog = dialogs.at(-1);
	dialog.press(NOTE);
	dialog.press(NOTE);
	dialog.trigger(NOTE);
	assert.equal(sent(ADD).length, 1, "add_comment was called more than once for one note");
	assert.equal(dialog.disabled, true, "Submit stays live while the note is on its way");
});

check("the saved note closes the dialog and shows once", () => {
	const { app, dialogs, sent } = harness();
	app.showAddCommentDialog();
	const dialog = dialogs.at(-1);
	dialog.press(NOTE);
	const row = { name: "c1", content: NOTE.comment_text, owner: "u@example.com", creation: "2026-12-02 10:00:00" };
	answer_ok(sent(ADD)[0], row);
	assert.equal(dialog.hidden, true);
	// The same row arriving again (a stray second answer) is not drawn twice.
	sent(ADD)[0].callback({ message: row });
	assert.equal(app.comments.filter((c) => c.name === "c1").length, 1, "the note is listed twice");
});

check("a failed call gives Submit back so the note can be sent again", () => {
	const { app, dialogs, sent } = harness();
	app.showAddCommentDialog();
	const dialog = dialogs.at(-1);
	dialog.press(NOTE);
	answer_error(sent(ADD)[0], "ValidationError");
	assert.equal(dialog.hidden, false, "a failed note closed the dialog and lost the text");
	assert.equal(dialog.disabled, false, "Submit stayed disabled after a failure");
	dialog.press(NOTE);
	assert.equal(sent(ADD).length, 2, "the second, deliberate try was not sent");
});

check("a repeat the server refused closes once the reloaded list shows the note", () => {
	const { app, dialogs, sent } = harness();
	app.showAddCommentDialog();
	const dialog = dialogs.at(-1);
	dialog.press(NOTE);
	answer_error(sent(ADD)[0], "DuplicateEntryError");
	assert.equal(sent(LIST).length, 1, "the list was not reloaded");
	assert.equal(dialog.hidden, false, "the dialog closed before the list said the note was saved");
	// The server may tidy the HTML it stores; the visible text is what is compared.
	sent(LIST)[0].callback({
		message: [{ name: "c1", owner: "blake@example.com", content: "<p>Phone  call</p>", creation: "x" }],
	});
	assert.equal(dialog.hidden, true, "the dialog stayed open over a note the list shows");
});

check("a repeat the server refused keeps the text when the list doesn't show the note", () => {
	const { app, dialogs, sent, messages } = harness();
	app.showAddCommentDialog();
	const dialog = dialogs.at(-1);
	dialog.press(NOTE);
	answer_error(sent(ADD)[0], "DuplicateEntryError");
	// Someone else's note with the same words is not this note.
	sent(LIST)[0].callback({
		message: [{ name: "c9", owner: "noah@example.com", content: NOTE.comment_text, creation: "x" }],
	});
	assert.equal(dialog.hidden, false, "the dialog closed and the typed note was lost");
	assert.equal(dialog.disabled, false, "Submit stayed disabled, so the note could never be sent");
	assert.equal(messages.length, 1, "nothing told the person to refresh and check");
	// A list that fails to load also keeps the text.
	const second = harness();
	second.app.showAddCommentDialog();
	const d2 = second.dialogs.at(-1);
	d2.press(NOTE);
	answer_error(second.sent(ADD)[0], "DuplicateEntryError");
	second.sent(LIST)[0].error({});
	assert.equal(d2.hidden, false);
	assert.equal(d2.disabled, false);
});

check("a double-click on a reply's Submit sends one reply", () => {
	const { app, dialogs, sent } = harness();
	app.showReplyDialog({ name: "c1", owner: "u@example.com", full_name: "U" });
	const dialog = dialogs.at(-1);
	dialog.press(NOTE);
	dialog.press(NOTE);
	assert.equal(sent(ADD).length, 1);
	assert.equal(sent(ADD)[0].args.parent_comment, "c1");
});

check("a double-click on Edit Note's Save sends one update", () => {
	const { app, dialogs, sent } = harness();
	app.showEditCommentDialog({ name: "c1", content: NOTE.comment_text });
	const dialog = dialogs.at(-1);
	dialog.press(NOTE);
	dialog.trigger(NOTE);
	assert.equal(sent(UPDATE).length, 1, "update_comment was called more than once");
	sent(UPDATE)[0].callback({ message: { error: "boom" } });
	sent(UPDATE)[0].always({});
	assert.equal(dialog.disabled, false, "Save stayed disabled after the update failed");
});

check("a second Yes on Delete sends nothing while the first is on its way", () => {
	const { app, sent } = harness();
	app.deleteComment("c1");
	app.deleteComment("c1");
	assert.equal(sent(DELETE).length, 1, "delete_comment was called twice");
	sent(DELETE)[0].always({});
	app.deleteComment("c1");
	assert.equal(sent(DELETE).length, 2, "a delete after the first answered was not sent");
});

check("an empty note is refused before anything is sent", () => {
	const { app, dialogs, sent, messages } = harness();
	app.showAddCommentDialog();
	const dialog = dialogs.at(-1);
	dialog.press({ comment_text: "   " });
	assert.equal(sent(ADD).length, 0);
	assert.equal(dialog.disabled, false);
	assert.equal(messages.length, 1);
});

for (const name of results) console.log(`ok - ${name}`);
console.log(`${results.length} checks passed`);
