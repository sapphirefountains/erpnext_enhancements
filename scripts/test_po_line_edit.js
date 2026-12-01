#!/usr/bin/env node
/**
 * Change Price or Warehouse on a submitted Purchase Order (ER-2026-1360779, TASK-2026-03330). Runs the
 * REAL public/js/po_line_edit.js in a vm against a stubbed Desk.
 *
 * Holds: the button shows only on a submitted, unlocked order the person may write, with a line that
 * might still change; each field the server locked (a billed rate, a received warehouse) is read-only
 * with the server's reason under it; only the lines that changed are sent, and a change to a locked
 * field, a negative rate or a cleared warehouse is refused here with the row named and nothing sent;
 * a server refusal is drawn escaped and opens no dialog; a successful save reloads the order; a
 * failed save keeps the dialog open; and the state is asked with GET and the change sent with POST.
 *
 * Run: node scripts/test_po_line_edit.js
 */

"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");

const SCRIPT = path.join(
	__dirname,
	"..",
	"erpnext_enhancements",
	"public",
	"js",
	"po_line_edit.js",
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

// --------------------------------------------------------------------------- the stub Desk

const handlers = {};
const calls = [];
const messages = [];
const alerts = [];
const dialogs = [];
let answer = { message: {} };
let fail = false;

class Dialog {
	constructor(opts) {
		this.opts = opts;
		this.shown = false;
		this.hidden = false;
		this.disabled = 0;
		dialogs.push(this);
	}
	show() {
		this.shown = true;
	}
	hide() {
		this.hidden = true;
	}
	get_values() {
		return this.values || {};
	}
	disable_primary_action() {
		this.disabled += 1;
	}
	enable_primary_action() {
		this.disabled -= 1;
	}
	field(name) {
		return this.opts.fields.find((f) => f.fieldname === name);
	}
	press(values) {
		this.values = values;
		return this.opts.primary_action(values);
	}
}

const escapeHtml = (s) =>
	String(s)
		.replace(/&/g, "&amp;")
		.replace(/</g, "&lt;")
		.replace(/>/g, "&gt;")
		.replace(/"/g, "&quot;")
		.replace(/'/g, "&#39;");

// A thenable that settles synchronously, so the checks below need no awaiting.
function settled(ok) {
	return {
		then(onOk, onErr) {
			if (ok) return settled(true, onOk && onOk(answer));
			if (onErr) onErr(new Error("server refused"));
			return settled(true);
		},
	};
}

const sandbox = {
	console,
	__: (text, args) => (args || []).reduce((out, arg, i) => out.replace(`{${i}}`, arg), text),
	frappe: {
		provide(name) {
			let obj = sandbox;
			for (const part of name.split(".")) obj = obj[part] = obj[part] || {};
		},
		utils: { escape_html: escapeHtml },
		call(opts) {
			calls.push(opts);
			return settled(!fail);
		},
		msgprint(opts) {
			messages.push(opts);
		},
		show_alert(opts) {
			alerts.push(opts);
		},
		ui: {
			Dialog,
			form: {
				on(doctype, events) {
					handlers[doctype] = events;
				},
			},
		},
	},
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(SCRIPT, "utf8"), sandbox, { filename: SCRIPT });
const ns = sandbox.erpnext_enhancements.po_line_edit;

const LINES = [
	{
		name: "L1",
		modified: "2026-12-01 08:00:00.000001",
		idx: 1,
		item_code: "TST-PUMP",
		item_name: "Test pump",
		qty: 2,
		uom: "Nos",
		rate: 10,
		warehouse: "Stores - TC",
		rate_lock: "",
		warehouse_lock: "",
	},
	{
		name: "L2",
		idx: 2,
		item_code: "TST-PIPE",
		item_name: "Test pipe",
		qty: 10,
		uom: "Ft",
		rate: 3,
		warehouse: "Stores - TC",
		rate_lock: "received already. Cancel the receipt first to change the price.",
		warehouse_lock: "received already, so the goods are in <that> warehouse.",
	},
	{
		name: "L3",
		idx: 3,
		item_code: "TST-SVC",
		item_name: "TST-SVC",
		qty: 1,
		uom: "Nos",
		rate: 50,
		warehouse: "",
		rate_lock: "billed already, so the price is the invoice's now.",
		warehouse_lock: "",
	},
];
const STATE = {
	name: "PUR-ORD-1",
	company: "Test Company",
	currency: "USD",
	precision: 2,
	refusal: "",
	lines: LINES,
};

function makeFrm(doc, canWrite = true) {
	const frm = {
		doc,
		buttons: [],
		reloads: 0,
		has_perm: (ptype) => ptype === "write" && canWrite,
		add_custom_button(label, fn) {
			frm.buttons.push({ label, fn });
		},
		reload_doc() {
			frm.reloads += 1;
		},
	};
	return frm;
}

const order = (over = {}) => ({
	name: "PUR-ORD-1",
	docstatus: 1,
	status: "To Receive and Bill",
	items: [{ billed_amt: 0, received_qty: 0 }],
	...over,
});

// --------------------------------------------------------------------------- the button

check(
	"registers on Purchase Order",
	typeof (handlers["Purchase Order"] || {}).refresh,
	"function",
);
for (const [label, doc, write, expected] of [
	["open order, writer", order(), true, 1],
	["no write", order(), false, 0],
	["draft", order({ docstatus: 0, status: "Draft" }), true, 0],
	["canceled", order({ docstatus: 2, status: "Cancelled" }), true, 0],
	["closed", order({ status: "Closed" }), true, 0],
	["on hold", order({ status: "On Hold" }), true, 0],
	["completed", order({ status: "Completed" }), true, 0],
	[
		"fully received, unbilled, no word from the server: offered (the dialog decides)",
		order({ status: "To Bill", items: [{ received_qty: 4, billed_amt: 0 }] }),
		true,
		1,
	],
	[
		"fully received while a received price is locked (prod): nothing can change, no button",
		order({
			status: "To Bill",
			__onload: { po_line_edit: { stop: true } },
			items: [{ received_qty: 4, billed_amt: 0 }],
		}),
		true,
		0,
	],
	[
		"fully received, received prices not locked: a rate might change",
		order({
			status: "To Bill",
			__onload: { po_line_edit: { stop: false } },
			items: [{ received_qty: 4, billed_amt: 0 }],
		}),
		true,
		1,
	],
	[
		"locked prices, one line still to come: offered",
		order({
			__onload: { po_line_edit: { stop: true } },
			items: [
				{ received_qty: 4, billed_amt: 0 },
				{ received_qty: 0, billed_amt: 0 },
			],
		}),
		true,
		1,
	],
	[
		"billed, unreceived, on a subcontracted order: nothing can change",
		order({ is_subcontracted: 1, items: [{ received_qty: 0, billed_amt: 9 }] }),
		true,
		0,
	],
	[
		"received and billed in full",
		order({ items: [{ received_qty: 4, billed_amt: 9 }] }),
		true,
		0,
	],
	[
		"billed, not received: the warehouse might change",
		order({ items: [{ received_qty: 0, billed_amt: 9 }] }),
		true,
		1,
	],
	[
		"billed and drop-shipped",
		order({ items: [{ received_qty: 0, billed_amt: 9, delivered_by_supplier: 1 }] }),
		true,
		0,
	],
]) {
	const frm = makeFrm(doc, write);
	handlers["Purchase Order"].refresh(frm);
	check(`button: ${label}`, frm.buttons.length, expected);
}
check(
	"button label",
	(() => {
		const frm = makeFrm(order());
		handlers["Purchase Order"].refresh(frm);
		return frm.buttons[0].label;
	})(),
	"Change Price or Warehouse",
);

// --------------------------------------------------------------------------- the fields

const fields = ns.dialog_fields(STATE);
const field = (name) => fields.find((f) => f.fieldname === name);
check(
	"a section per line",
	fields.filter((f) => /^line_\d+$/.test(f.fieldname)).map((f) => f.fieldtype),
	["Section Break", "Section Break", "Section Break"],
);
check(
	"heading names row, code, name, qty",
	field("line_0").label,
	"Row 1 · TST-PUMP · Test pump · 2 Nos",
);
check(
	"a name that only repeats the code is left out",
	field("line_2").label,
	"Row 3 · TST-SVC · 1 Nos",
);
check("open rate is editable", field("rate_0").read_only, 0);
check("open rate opens on the line's rate", field("rate_0").default, 10);
check("open warehouse is editable", field("warehouse_0").read_only, 0);
check("received warehouse is read-only", field("warehouse_1").read_only, 1);
check(
	"no tooltip-only reason (frappe 16.61 draws a description as an (i))",
	field("warehouse_1").description,
	undefined,
);
check("an open line has no note", field("line_0_note"), undefined);
check(
	"a locked line says which field and why, visibly and escaped",
	field("line_1_note").options,
	'<p class="text-muted small" style="margin:0"><b>Rate</b> can&#39;t change: received already. Cancel the receipt first to change the price.<br><b>Warehouse</b> can&#39;t change: received already, so the goods are in &lt;that&gt; warehouse.</p>',
);
check("received rate under Stop is read-only", field("rate_1").read_only, 1);
check("billed rate is read-only", field("rate_2").read_only, 1);
check(
	"billed rate says why",
	field("line_2_note").options.includes("<b>Rate</b> can&#39;t change: billed already"),
	true,
);
check("and only the rate", field("line_2_note").options.includes("Warehouse"), false);
check("billed line's warehouse is still editable", field("warehouse_2").read_only, 0);
check(
	"warehouse is a Link to Warehouse",
	[field("warehouse_0").fieldtype, field("warehouse_0").options],
	["Link", "Warehouse"],
);
check("warehouse picker: the order's company, leaves, enabled", field("warehouse_0").get_query(), {
	filters: { company: "Test Company", is_group: 0, disabled: 0 },
});

// --------------------------------------------------------------------------- what is sent

const untouched = {
	rate_0: 10,
	warehouse_0: "Stores - TC",
	rate_1: 3,
	warehouse_1: "Stores - TC",
	rate_2: 50,
};
check("nothing changed sends nothing", ns.build_changes(LINES, untouched, 2), {
	changes: [],
	problems: [],
});
check(
	"a rate equal at the precision is no change",
	ns.build_changes(LINES, { ...untouched, rate_0: 10.001 }, 2),
	{ changes: [], problems: [] },
);
check(
	"only the changed line, rounded",
	ns.build_changes(LINES, { ...untouched, rate_0: 12.345, warehouse_0: "Shop Bin A - TC" }, 2),
	{
		changes: [
			{
				name: "L1",
				rate: 12.35,
				warehouse: "Shop Bin A - TC",
				modified: "2026-12-01 08:00:00.000001",
			},
		],
		problems: [],
	},
);
check(
	"a warehouse for a line that had none",
	ns.build_changes(LINES, { ...untouched, warehouse_2: "Shop Bin A - TC" }, 2),
	{ changes: [{ name: "L3", warehouse: "Shop Bin A - TC" }], problems: [] },
);
check(
	"a cleared rate field is left as it was",
	ns.build_changes(LINES, { ...untouched, rate_0: undefined }, 2),
	{ changes: [], problems: [] },
);
check("negative", ns.build_changes(LINES, { ...untouched, rate_0: -1 }, 2), {
	changes: [],
	problems: ["Row 1 (TST-PUMP): a rate can't be negative."],
});
check(
	"a cleared warehouse is refused, not sent",
	ns.build_changes(LINES, { ...untouched, warehouse_0: undefined }, 2),
	{
		changes: [],
		problems: ["Row 1 (TST-PUMP): pick a warehouse; a line can't be left without one."],
	},
);
check(
	"a locked field changed anyway is refused and nothing is sent",
	ns.build_changes(
		LINES,
		{ ...untouched, rate_0: 11, rate_2: 45, warehouse_1: "Shop Bin A - TC" },
		2,
	),
	{
		changes: [],
		problems: [
			`Row 2 (TST-PIPE): ${LINES[1].warehouse_lock}`,
			`Row 3 (TST-SVC): ${LINES[2].rate_lock}`,
		],
	},
);

// --------------------------------------------------------------------------- the round trip

function reset() {
	calls.length = 0;
	messages.length = 0;
	alerts.length = 0;
	dialogs.length = 0;
	fail = false;
}

reset();
answer = {
	message: {
		...STATE,
		refusal: "Purchase Order PUR-ORD-1 is <b>Closed</b>, so its lines cannot change.",
	},
};
ns.open(makeFrm(order()));
check(
	"state asked with GET",
	[calls[0].method, calls[0].type],
	["erpnext_enhancements.api.po_line_edit.line_edit_state", "GET"],
);
check("a refusal opens no dialog", dialogs.length, 0);
check(
	"the refusal is drawn escaped",
	messages[0].message,
	"Purchase Order PUR-ORD-1 is &lt;b&gt;Closed&lt;/b&gt;, so its lines cannot change.",
);

reset();
answer = { message: STATE };
const frm = makeFrm(order());
ns.open(frm);
check("a dialog opens", [dialogs.length, dialogs[0].shown], [1, true]);
const dialog = dialogs[0];
dialog.press({ ...untouched, rate_0: -5 });
check("a problem is said, nothing sent", [messages.length, calls.length], [1, 1]);
check("the dialog stays", dialog.hidden, false);

reset();
dialog.press(untouched);
check("nothing changed: no call, closes", [calls.length, dialog.hidden], [0, true]);

reset();
dialog.hidden = false;
answer = {
	message: { changed: 1, message: "Test Buyer changed this submitted order: row 1 <x>." },
};
dialog.press({ ...untouched, warehouse_0: "Shop Bin A - TC" });
check(
	"change sent with POST (the frappe.call default) to update_lines",
	[calls[0].method, calls[0].type],
	["erpnext_enhancements.api.po_line_edit.update_lines", undefined],
);
check("only the changed line is sent", JSON.parse(calls[0].args.changes), [
	{ name: "L1", warehouse: "Shop Bin A - TC", modified: "2026-12-01 08:00:00.000001" },
]);
check("for this order", calls[0].args.purchase_order, "PUR-ORD-1");
check("success closes and reloads", [dialog.hidden, frm.reloads], [true, 1]);
check(
	"the server's sentence, escaped",
	alerts[0].message,
	"Test Buyer changed this submitted order: row 1 &lt;x&gt;.",
);

reset();
dialog.hidden = false;
dialog.disabled = 0;
fail = true;
dialog.press({ ...untouched, rate_0: 11 });
check(
	"a refused save keeps the dialog open to fix it",
	[dialog.hidden, frm.reloads, dialog.disabled],
	[false, 1, 0],
);

// --------------------------------------------------------------------------- stamps and empty orders

check(
	"each change carries the line's stamp as read",
	ns.build_changes(LINES, { ...untouched, rate_0: 11 }, 2).changes,
	[{ name: "L1", rate: 11, modified: "2026-12-01 08:00:00.000001" }],
);
check(
	"a line without a stamp sends none",
	ns.build_changes(LINES, { ...untouched, warehouse_2: "Shop Bin A - TC" }, 2).changes,
	[{ name: "L3", warehouse: "Shop Bin A - TC" }],
);

reset();
const LOCKED_LINES = LINES.map((line) => ({
	...line,
	rate_lock: line.rate_lock || "billed already, so the price is the invoice's now.",
	warehouse_lock: line.warehouse_lock || "received already, so the goods are in that warehouse.",
}));
check("nothing_editable: every field locked", ns.nothing_editable(LOCKED_LINES), true);
check("nothing_editable: one open field", ns.nothing_editable(LINES), false);
answer = { message: { ...STATE, lines: LOCKED_LINES } };
ns.open(makeFrm(order()));
check("an order with nothing to change opens no dialog", dialogs.length, 0);
check(
	"and says so in one sentence",
	messages.length === 1 &&
		messages[0].message.startsWith("Nothing on this order can change now"),
	true,
);

console.log(`${checks - failures}/${checks} checks passed`);
if (failures) process.exit(1);
