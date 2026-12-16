#!/usr/bin/env node
/**
 * The email editor's page (v1.933.0) under node: the pure helpers in
 * marketing/page/email_editor/email_editor.js (frappe.pages["email-editor"].logic) and the form buttons
 * in public/js/email_editor_link.js.
 *
 * What it pins:
 *   - a link a person types is cleaned exactly as email_markup.clean_link cleans it (the shared vectors
 *     in tests/data/email_editor_links.json): web, email and phone links only, never javascript:;
 *   - pasted text becomes paragraphs and line breaks, escaped;
 *   - a picture is written at most the column's width and never wider than it was made, with an HTML
 *     width for Outlook and its description escaped;
 *   - a paste of HTML keeps plain formatting, clean links and this template's own chips; a chip from
 *     anywhere else comes in as its words, scripts and styles are dropped, and no attribute survives
 *     but a cleaned href;
 *   - new chips are renumbered so no two on the page share an id;
 *   - the form button opens the right kind of template, and the script registers once however many
 *     forms load it.
 *
 * Run: node scripts/test_email_editor.mjs   (from tests/test_email_editor.py)
 */

import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const APP = path.join(HERE, "..", "erpnext_enhancements");
const PAGE_JS = fs.readFileSync(path.join(APP, "marketing/page/email_editor/email_editor.js"), "utf8");
const LINK_JS = fs.readFileSync(path.join(APP, "public/js/email_editor_link.js"), "utf8");
const LINKS = JSON.parse(fs.readFileSync(path.join(APP, "tests/data/email_editor_links.json"), "utf8"));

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
	check(label, Boolean(value), true);
}

// ------------------------------------------------------------------ the page, loaded as the Desk loads it

const page_frappe = { pages: { "email-editor": {} } };
vm.runInNewContext(PAGE_JS, { frappe: page_frappe, __: (s) => s, window: {}, console });
const L = page_frappe.pages["email-editor"].logic;
ok("the page exposes its helpers", L && typeof L.clean_link === "function");
ok("the page registers its load hook", typeof page_frappe.pages["email-editor"].on_page_load === "function");

// ------------------------------------------------------------------ links

for (const [typed, expected] of LINKS.cases) {
	check(`clean_link(${JSON.stringify(typed).slice(0, 40)})`, L.clean_link(typed), expected);
}

// ------------------------------------------------------------------ escaping and pasted text

check("esc", L.esc(`<a href="x">'&'</a>`), "&lt;a href=&quot;x&quot;&gt;&#39;&amp;&#39;&lt;/a&gt;");
check("esc of nothing", L.esc(null), "");
check("text to paragraphs", L.text_to_html("Hello\r\nthere\n\n\nSecond <b>"), "<p>Hello<br>there</p><p>Second &lt;b&gt;</p>");
check("blank text", L.text_to_html("  \n\n "), "");

// ------------------------------------------------------------------ pictures

const big = L.picture_tag("/files/email-picture-0123456789.jpg", 'A "fountain" <at dusk>', 1600, 776);
ok("a big picture is the column's width", big.includes('width="776"') && big.includes("max-width:776px"));
ok("its description is escaped", big.includes('alt="A &quot;fountain&quot; &lt;at dusk&gt;"'));
ok("it keeps its shape", big.includes("height:auto") && !/\sheight="/.test(big));
ok("a small picture is never stretched", L.picture_tag("/files/a.png", "", 300, 776).includes('width="300"'));
ok("an unknown width takes the column", L.picture_tag("/files/a.png", "", NaN, 776).includes('width="776"'));
ok("the source is escaped", L.picture_tag('/files/a".png', "", 10, 776).includes('src="/files/a&quot;.png"'));

// ------------------------------------------------------------------ paste of HTML

const txt = (value) => ({ nodeType: 3, nodeValue: value, textContent: value, childNodes: [] });
function el(tag, attrs, children) {
	const kids = children || [];
	return {
		nodeType: 1,
		nodeName: tag.toUpperCase(),
		childNodes: kids,
		getAttribute: (name) => (attrs && name in attrs ? attrs[name] : null),
		get textContent() {
			return kids.map((k) => k.textContent).join("");
		},
	};
}
const body = (...children) => el("body", {}, children);

const KNOWN = "e3sgZmlyc3RfbmFtZSB9fQ=="; // {{ first_name }}
const FOREIGN = "e3sgZnJhcHBlLmRiLnNxbCgic2VsZWN0IDEiKSB9fQ=="; // {{ frappe.db.sql("select 1") }}
const known = new Set([KNOWN]);
const chip_of = (code, label, cls) => el("span", { "data-ee": code, class: cls || "eedit-chip" }, [txt(label)]);

check(
	"a chip of this template is kept, its label escaped",
	L.clean_fragment(body(el("p", {}, [txt("Hi "), chip_of(KNOWN, "First <name>")])), known),
	`<p>Hi <span class="eedit-chip" contenteditable="false" data-ee="${KNOWN}">First &lt;name&gt;</span></p>`,
);
check(
	"a block chip stays a block",
	L.clean_fragment(body(chip_of(KNOWN, "Button", "eedit-chip eedit-chip-block")), known),
	`<span class="eedit-chip eedit-chip-block" contenteditable="false" data-ee="${KNOWN}">Button</span>`,
);
check(
	"a chip from anywhere else comes in as its words",
	L.clean_fragment(body(chip_of(FOREIGN, "Their first name")), known),
	"Their first name",
);
check(
	"a chip whose code is not base64 is only words",
	L.clean_fragment(body(el("span", { "data-ee": 'x" onload="y' }, [txt("w")])), known),
	"w",
);
check(
	"scripts and styles go with everything in them",
	L.clean_fragment(body(el("script", {}, [txt("alert(1)")]), el("style", {}, [txt("p{}")]), txt("kept")), known),
	"kept",
);
check(
	"no attribute survives but a cleaned href",
	L.clean_fragment(
		body(
			el("p", { class: "x", style: "color:red", onclick: "steal()" }, [
				el("a", { href: "example.com/book", onclick: "x" }, [txt("Book")]),
				txt(" "),
				el("a", { href: "javascript:alert(1)" }, [txt("Run")]),
				el("br"),
				el("b", {}, [txt("bold")]),
			]),
		),
		known,
	),
	'<p><a href="https://example.com/book">Book</a> Run<br><b>bold</b></p>',
);
check(
	"other elements give their words",
	L.clean_fragment(body(el("div", {}, [el("img", { src: "x" }), el("table", {}, [txt("cell")]), chip_of(KNOWN, "F")])), known),
	`cell<span class="eedit-chip" contenteditable="false" data-ee="${KNOWN}">F</span>`,
);

// ------------------------------------------------------------------ chip ids and codes

check(
	"new chips get ids of their own",
	L.renumber('<span data-eedit-id="1"></span><span data-eedit-id="12"></span>', "n3"),
	'<span data-eedit-id="n3-1"></span><span data-eedit-id="n3-12"></span>',
);
check("chip codes", L.chip_codes(`<span data-ee="${KNOWN}"></span> data-ee="bad code" <i data-ee="QQ=="></i>`), [KNOWN, "QQ=="]);

// ------------------------------------------------------------------ the form button

const routes = [];
const handlers = {};
const form_window = {};
const form_frappe = {
	ui: { form: { on: (doctype, events) => (handlers[doctype] = (handlers[doctype] || []).concat([events])) } },
	set_route: (...args) => routes.push(args),
};
const form_context = { frappe: form_frappe, __: (s) => s, window: form_window };
vm.runInNewContext(LINK_JS, form_context);
vm.runInNewContext(LINK_JS, form_context);
check("registered once for each DocType", [handlers["Email Template"].length, handlers["Newsletter"].length], [1, 1]);

function open_form(doctype, name, is_new, can_write = true) {
	const buttons = [];
	const frm = {
		doctype,
		doc: { name },
		is_new: () => is_new,
		has_perm: (ptype) => ptype === "read" || (ptype === "write" && can_write),
		add_custom_button: (label, fn) => buttons.push([label, fn]),
	};
	handlers[doctype][0].refresh(frm);
	return buttons;
}
const template_buttons = open_form("Email Template", "Sales - Your quote", false);
check("one button on a template", template_buttons.map((b) => b[0]), ["Edit in the email editor"]);
template_buttons[0][1]();
const campaign_buttons = open_form("Newsletter", "Spring 2027", false);
campaign_buttons[0][1]();
check("each opens its own kind", routes, [
	["email-editor", "template", "Sales - Your quote"],
	["email-editor", "campaign", "Spring 2027"],
]);
check("no button on a new, unsaved record", open_form("Newsletter", "new-newsletter-1", true), []);
check("no button for someone who can only read the template", open_form("Email Template", "Sales - Your quote", false, false), []);
check("no button for someone who can only read the campaign", open_form("Newsletter", "Spring 2027", false, false), []);

// ------------------------------------------------------------------ result

if (failures) {
	console.log(`${failures} of ${checks} checks FAILED`);
	process.exit(1);
}
console.log(`all ${checks} checks passed`);
