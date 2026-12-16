// Email editor (v1.933.0): change an email template's words and pictures without touching HTML.
//
//   /desk/email-editor                        every Email Template and campaign the person can open
//   /desk/email-editor/template/<name>        an Email Template (a personal 1-on-1 or library template)
//   /desk/email-editor/campaign/<name>        a campaign (a Newsletter)
//
// WHAT IS EDITED. The page draws the email as it is sent, in an iframe: a campaign inside its shell
// (letterhead, stripe, tagline, footer), a personal template inside a letter in Gmail's own type. Only
// the body is editable, with the browser's own editing (contenteditable): no editor library, because
// an editor with a document model of its own (Quill, ProseMirror) rebuilds the HTML into that model,
// and email HTML does not survive it. Placeholders are chips the browser cannot edit inside; the server
// turns them back into the template's Jinja byte for byte (email_markup.py says how and why).
//
// SAFE BY CONSTRUCTION. The edit frame is sandboxed without scripts, so nothing in a template can run in
// the Desk. When a template opens, the page sends its markup straight back (check): one the browser
// would rearrange opens read-only, to be edited in the form. A paste is taken as plain text (or as the
// editor's own chips), a dropped or pasted picture is uploaded rather than written into the email, and
// every save is the record's own save, as the person, refused if someone saved it since it was opened.
//
// LEAVING. Unsaved changes are kept in this page when the person goes elsewhere in the Desk and are
// put back when they return to that template; closing the tab asks first.
//
// The server is api/email_editor.py. The CSS is email_editor.css beside this file, every selector under
// .eed- (a Desk Page's stylesheet is global once loaded); the frame's own CSS is EED_FRAME_CSS below.
// The small pure helpers are frappe.pages["email-editor"].logic, which scripts/test_email_editor.mjs
// runs under node.

const EED_API = "erpnext_enhancements.api.email_editor.";
const EED_KINDS = { template: "Email Template", campaign: "Newsletter" };
const EED_PICTURE_TYPES = ["image/jpeg", "image/png", "image/gif"];

const EED_FRAME_CSS = `
	body{margin:0;background:#ffffff}
	.eedit-slot{outline:none;min-height:80px}
	.eedit-slot[contenteditable="true"]{outline:2px dashed #b9d4ee;outline-offset:8px}
	.eedit-slot[contenteditable="true"]:focus{outline-color:#5b9bd8}
	.eedit-chip{display:inline-block;margin:0 1px;padding:0 7px;border:1px solid #9ec5e8;border-radius:9px;
		background:#e8f1fb;color:#0b4f8a;font:600 0.86em/1.55 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;
		white-space:nowrap;cursor:default;-webkit-user-select:none;user-select:none;vertical-align:baseline}
	.eedit-chip-block{display:block;margin:10px 0;padding:8px 10px;border:1px dashed #9ec5e8;border-radius:4px;
		background:#f3f8fd;white-space:normal}
	.eedit-chip-block.eedit-drawn{padding:4px;background:none}
	.eedit-selected{outline:3px solid #2b7bd3 !important;outline-offset:2px}
	.eedit-slot img{cursor:pointer;max-width:100%}
`;

// ------------------------------------------------------------------------------- pure helpers

const EED_LOGIC = (function () {
	function esc(value) {
		return String(value == null ? "" : value)
			.replace(/&/g, "&amp;")
			.replace(/</g, "&lt;")
			.replace(/>/g, "&gt;")
			.replace(/"/g, "&quot;")
			.replace(/'/g, "&#39;");
	}

	// Pasted text as paragraphs: a blank line starts a new one, a single line break stays a <br>.
	function text_to_html(text) {
		const blocks = String(text || "")
			.replace(/\r\n?/g, "\n")
			.split(/\n\s*\n/)
			.map((block) => block.replace(/^\n+|\n+$/g, ""))
			.filter((block) => block.trim());
		return blocks.map((block) => "<p>" + block.split("\n").map(esc).join("<br>") + "</p>").join("");
	}

	// The same rule as email_markup.clean_link (tests/data/email_editor_links.json holds both to it).
	function clean_link(url) {
		url = String(url || "").trim();
		if (!url || /\s/.test(url) || url.length > 2000) return null;
		if (/^(https:\/\/|http:\/\/|mailto:|tel:)/i.test(url)) return url;
		if (/^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(\/|$|\?|#)/.test(url)) return "https://" + url;
		return null;
	}

	// A picture as the email carries it: full column width at most, never wider than it was made, an
	// HTML width for Outlook (which ignores CSS widths), and height:auto so it keeps its shape.
	function picture_tag(url, alt, natural_width, column) {
		const width = Math.max(1, Math.min(Number(natural_width) || column, column));
		return (
			`<img src="${esc(url)}" alt="${esc(alt)}" width="${width}" ` +
			`style="display:block;width:100%;max-width:${width}px;height:auto;border:0">`
		);
	}

	// Elements a paste drops with everything in them: what they hold is code or page furniture, not words.
	const DROP = ["SCRIPT", "STYLE", "TEMPLATE", "NOSCRIPT", "TITLE", "META", "LINK", "HEAD"];

	// Tags a paste may keep, and the attributes each may keep.
	const KEEP = {
		P: [],
		BR: [],
		STRONG: [],
		B: [],
		EM: [],
		I: [],
		U: [],
		A: ["href"],
		UL: [],
		OL: [],
		LI: [],
		H2: [],
		H3: [],
	};

	// A paste that holds the editor's own chips (copied from this editor), as HTML: only plain
	// formatting, links with a clean link, and chips (their data-ee and label, nothing else); every
	// other element is replaced by its text. ``node`` is anything shaped like a DOM node. ``known`` is
	// the set of chips this template has had: a chip from anywhere else (another page's clipboard
	// could carry any code as a data-ee) comes in as its words only. The server refuses one anyway.
	function clean_fragment(node, known) {
		let out = "";
		for (const child of Array.from(node.childNodes || [])) {
			if (child.nodeType === 3) {
				out += esc(child.nodeValue);
				continue;
			}
			if (child.nodeType !== 1) continue;
			const tag = String(child.nodeName || "").toUpperCase();
			if (DROP.includes(tag)) continue;
			const data_ee = child.getAttribute && child.getAttribute("data-ee");
			if (tag === "SPAN" && data_ee && /^[A-Za-z0-9+/=]+$/.test(data_ee)) {
				if (known && !known.has(data_ee)) {
					out += esc(child.textContent || "");
					continue;
				}
				const block = String(child.getAttribute("class") || "").includes("eedit-chip-block");
				out +=
					`<span class="eedit-chip${block ? " eedit-chip-block" : ""}" contenteditable="false" ` +
					`data-ee="${data_ee}">${esc(child.textContent || "")}</span>`;
				continue;
			}
			if (!(tag in KEEP)) {
				out += clean_fragment(child, known);
				continue;
			}
			const name = tag.toLowerCase();
			let attrs = "";
			if (tag === "A") {
				const href = clean_link(child.getAttribute && child.getAttribute("href"));
				if (!href) {
					out += clean_fragment(child, known);
					continue;
				}
				attrs = ` href="${esc(href)}"`;
			}
			out += tag === "BR" ? "<br>" : `<${name}${attrs}>${clean_fragment(child, known)}</${name}>`;
		}
		return out;
	}

	// New chips from the server number themselves from 1; give each an id no chip on the page has.
	function renumber(html, prefix) {
		return String(html || "").replace(/data-eedit-id="(\d+)"/g, (_m, n) => `data-eedit-id="${prefix}-${n}"`);
	}

	// The data-ee of every chip in some markup.
	function chip_codes(html) {
		return Array.from(String(html || "").matchAll(/data-ee="([A-Za-z0-9+/=]+)"/g), (m) => m[1]);
	}

	return { esc, text_to_html, clean_link, picture_tag, clean_fragment, renumber, chip_codes };
})();

// ------------------------------------------------------------------------------- the page

frappe.pages["email-editor"].logic = EED_LOGIC;

frappe.pages["email-editor"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Email editor"), single_column: true });
	wrapper.email_editor = new EmailEditorPage(page);
};

frappe.pages["email-editor"].on_page_show = function (wrapper) {
	if (wrapper.email_editor) wrapper.email_editor.route_changed();
};

class EmailEditorPage {
	constructor(page) {
		this.page = page;
		this.$root = $('<div class="eed-app"></div>').appendTo(page.main);
		this.drafts = new Map();
		this.rec = null;
		this.counter = 0;
		this.load_token = 0;
		window.addEventListener("beforeunload", (e) => {
			if (this.unsaved()) {
				e.preventDefault();
				e.returnValue = "";
			}
		});
	}

	call(method, args, type) {
		return new Promise((resolve, reject) => {
			frappe.call({
				method: EED_API + method,
				type: type || "POST",
				args: args || {},
				callback: (r) => resolve(r.message),
				error: (r) => reject(r),
			});
		});
	}

	key(doctype, name) {
		return doctype + "::" + name;
	}

	unsaved() {
		this.keep_draft();
		return this.drafts.size > 0;
	}

	// ----------------------------------------------------------------------- routing

	route_changed() {
		const route = frappe.get_route();
		const doctype = EED_KINDS[route[1]];
		const name = route.slice(2).join("/");
		if (doctype && name) {
			if (this.rec && this.rec.doctype === doctype && this.rec.name === name) return;
			this.keep_draft();
			this.open(doctype, name);
		} else {
			this.keep_draft();
			this.rec = null;
			this.show_list();
		}
	}

	keep_draft() {
		const rec = this.rec;
		if (!rec || !rec.slot) return;
		const key = this.key(rec.doctype, rec.name);
		if (rec.dirty) {
			this.drafts.set(key, { html: this.serialize(), subject: this.$subject.val(), modified: rec.data.modified });
		} else {
			this.drafts.delete(key);
		}
	}

	route_to(doctype, name) {
		const kind = Object.keys(EED_KINDS).find((k) => EED_KINDS[k] === doctype);
		frappe.set_route("email-editor", kind, name);
	}

	// ----------------------------------------------------------------------- the list

	async show_list() {
		this.page.set_title(__("Email editor"));
		this.page.clear_primary_action();
		this.$root.html(`<div class="eed-loading">${__("Loading…")}</div>`);
		let data;
		try {
			data = await this.call("catalogue", {}, "GET");
		} catch (e) {
			this.$root.html(`<div class="eed-notice eed-bad">${__("The list could not be loaded.")}</div>`);
			return;
		}
		const esc = EED_LOGIC.esc;
		const row = (doctype, r, extra) => {
			const kind = doctype === "Newsletter" ? "campaign" : "template";
			const href = `/desk/email-editor/${kind}/${encodeURIComponent(r.name)}`;
			return `<a class="eed-row" href="${esc(href)}" data-doctype="${esc(doctype)}" data-name="${esc(r.name)}">
				<span class="eed-row-name">${esc(r.name)}</span>
				<span class="eed-row-sub">${esc(r.subject || "")}</span>
				${extra ? `<span class="eed-pill">${esc(extra)}</span>` : ""}
			</a>`;
		};
		const campaigns = (data.campaigns || [])
			.map((r) => row("Newsletter", r, __(r.custom_campaign_status || r.content_type || "")))
			.join("");
		const templates = (data.templates || [])
			.map((r) => row("Email Template", r, r.reference_doctype ? __(r.reference_doctype) : ""))
			.join("");
		this.$root.html(`
			<div class="eed-list">
				<p class="eed-intro">${__(
					"Pick an email to change its words or pictures. What you see is the email as it is sent; the highlighted words are filled in for each person."
				)}</p>
				<input class="form-control eed-search" type="search" placeholder="${esc(__("Find an email…"))}">
				${campaigns ? `<h4>${__("Campaigns")}</h4><div class="eed-rows">${campaigns}</div>` : ""}
				<h4>${__("Templates")}</h4>
				<div class="eed-rows">${templates || `<div class="eed-empty">${__("No templates you can open.")}</div>`}</div>
			</div>`);
		this.$root.find(".eed-search").on("input", (e) => {
			const words = String(e.target.value || "").toLowerCase();
			this.$root.find(".eed-row").each((_i, el) => {
				el.style.display = el.textContent.toLowerCase().includes(words) ? "" : "none";
			});
		});
		this.$root.find(".eed-row").on("click", (e) => {
			if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
			e.preventDefault();
			this.route_to(e.currentTarget.dataset.doctype, e.currentTarget.dataset.name);
		});
	}

	// ----------------------------------------------------------------------- one template

	async open(doctype, name) {
		const token = ++this.load_token;
		this.rec = null;
		this.page.set_title(name);
		this.$root.html(`<div class="eed-loading">${__("Loading…")}</div>`);
		let data;
		try {
			data = await this.call("load", { doctype, name }, "GET");
		} catch (e) {
			if (token !== this.load_token) return;
			this.$root.html(
				`<div class="eed-notice eed-bad">${__("This email could not be opened.")} <a href="/desk/email-editor">${__(
					"Back to the list"
				)}</a></div>`
			);
			return;
		}
		if (token !== this.load_token) return;
		this.rec = { doctype, name, data, dirty: false, checked: false, editable: false, mode: "edit", selected: null };
		this.draw();
	}

	draw() {
		const rec = this.rec;
		const data = rec.data;
		const esc = EED_LOGIC.esc;
		const form_link = frappe.utils.get_form_link(rec.doctype, rec.name);
		const letter = data.layout === "letter";
		this.$root.html(`
			<div class="eed-editor">
				<div class="eed-head">
					<a class="eed-back" href="/desk/email-editor">← ${__("All emails")}</a>
					<span class="eed-kind">${esc(__(letter ? "Personal or library template" : "Campaign"))}</span>
					<span class="eed-modes" role="tablist">
						<button class="btn btn-xs btn-default eed-mode" data-mode="edit">${__("Edit")}</button>
						<button class="btn btn-xs btn-default eed-mode" data-mode="preview">${__("Preview")}</button>
					</span>
					<a class="eed-form-link" href="${esc(form_link)}">${__("Open in the form")}</a>
				</div>
				<div class="eed-notices"></div>
				<label class="eed-subject-row">${__("Subject")}
					<input class="form-control eed-subject" type="text" value="${esc(data.subject)}">
				</label>
				<div class="eed-tools"></div>
				<div class="eed-preview-bar" hidden></div>
				<div class="eed-stage">
					<iframe class="eed-frame" sandbox="allow-same-origin" title="${esc(__("The email"))}"></iframe>
					<iframe class="eed-preview" sandbox="allow-popups allow-popups-to-escape-sandbox" title="${esc(
						__("Preview")
					)}" hidden></iframe>
				</div>
				<input class="eed-file" type="file" accept="${EED_PICTURE_TYPES.join(",")}" hidden>
			</div>`);
		this.$subject = this.$root.find(".eed-subject");
		this.$subject.on("input", () => this.mark_dirty());
		this.$root.find(".eed-mode").on("click", (e) => this.set_mode(e.currentTarget.dataset.mode));
		this.$root.find(".eed-back").on("click", (e) => {
			if (e.ctrlKey || e.metaKey || e.button !== 0) return;
			e.preventDefault();
			frappe.set_route("email-editor");
		});
		this.$root.find(".eed-file").on("change", (e) => {
			const file = e.target.files && e.target.files[0];
			e.target.value = "";
			if (file) this.picture_from_file(file, this.pending_picture);
		});
		this.page.set_primary_action(__("Save"), () => this.save(), "check");
		this.set_mode("edit");
		this.build_frame();
	}

	notices() {
		const rec = this.rec;
		const data = rec.data;
		const esc = EED_LOGIC.esc;
		const lines = [];
		if (data.locked) lines.push(["eed-bad", data.locked]);
		if (data.problem) lines.push(["eed-bad", data.problem]);
		if (rec.check_failed)
			lines.push([
				"eed-bad",
				__("The editor cannot keep this email exactly as it is written ({0}), so it opens read-only. Change it in the form.", [
					rec.check_failed,
				]),
			]);
		if (rec.restored)
			lines.push(["eed-warn", __("Your unsaved changes from before are back. Save them, or reload the page to drop them.")]);
		for (const note of data.notes || []) lines.push(["eed-warn", note]);
		if (data.layout === "letter" && rec.editable)
			lines.push([
				"eed-info",
				__("A personal email is a plain letter: words, bold, lists and links. It is sent from the person's own Gmail."),
			]);
		this.$root
			.find(".eed-notices")
			.html(lines.map(([cls, text]) => `<div class="eed-notice ${cls}">${esc(text)}</div>`).join(""));
		this.$subject.prop("readonly", !rec.editable);
		this.page.btn_primary.prop("disabled", !rec.editable);
	}

	build_frame() {
		const rec = this.rec;
		const data = rec.data;
		const frame = this.$root.find(".eed-frame")[0];
		frame.addEventListener(
			"load",
			() => {
				if (this.rec !== rec) return;
				this.attach(frame);
			},
			{ once: true }
		);
		frame.srcdoc =
			`<!DOCTYPE html><html><head><meta charset="utf-8"><base target="_blank">` +
			`<style>${EED_FRAME_CSS}</style></head><body>${data.frame}</body></html>`;
	}

	async attach(frame) {
		const rec = this.rec;
		const data = rec.data;
		this.win = frame.contentWindow;
		this.doc = frame.contentDocument;
		rec.slot = this.doc.querySelector(".eedit-slot");
		if (!rec.slot) {
			rec.slot = this.doc.body;
		}
		rec.known = new Set();
		if (data.design) {
			rec.slot.innerHTML = data.design.html;
			this.draw_previews(data.design.previews);
			EED_LOGIC.chip_codes(data.design.html).forEach((code) => rec.known.add(code));
		}
		this.wire_frame();
		this.fit();
		const ready = data.design && !data.locked && !data.problem;
		if (ready) {
			try {
				const result = await this.call("check", { doctype: rec.doctype, name: rec.name, html: this.serialize() });
				if (this.rec !== rec) return;
				if (result && result.ok) {
					rec.editable = true;
				} else {
					rec.check_failed = (result && result.why) || __("it could not be checked");
				}
			} catch (e) {
				rec.check_failed = __("it could not be checked");
			}
		}
		if (rec.editable) {
			const draft = this.drafts.get(this.key(rec.doctype, rec.name));
			if (draft && draft.modified === data.modified) {
				rec.slot.innerHTML = draft.html;
				EED_LOGIC.chip_codes(draft.html).forEach((code) => rec.known.add(code));
				this.$subject.val(draft.subject);
				rec.dirty = true;
				rec.restored = true;
			}
			this.drafts.delete(this.key(rec.doctype, rec.name));
			rec.slot.contentEditable = "true";
			try {
				this.doc.execCommand("defaultParagraphSeparator", false, "p");
				this.doc.execCommand("styleWithCSS", false, false);
			} catch (e) {
				// An old browser without these commands still edits; it writes <div> lines.
			}
		}
		this.notices();
		this.draw_tools();
		this.fit();
	}

	draw_previews(previews) {
		for (const [id, html] of Object.entries(previews || {})) {
			const chip = this.doc.querySelector(`[data-eedit-id="${CSS.escape(id)}"]`);
			if (!chip || chip.shadowRoot) continue;
			try {
				chip.attachShadow({ mode: "open" }).innerHTML = html;
				chip.classList.add("eedit-drawn");
			} catch (e) {
				// The chip shows its label instead.
			}
		}
	}

	fit() {
		const frame = this.$root.find(".eed-frame")[0];
		if (!frame || !this.doc || !this.doc.documentElement) return;
		frame.style.height = Math.max(240, this.doc.documentElement.scrollHeight + 8) + "px";
	}

	wire_frame() {
		const doc = this.doc;
		const rec = this.rec;
		doc.addEventListener("input", () => {
			this.mark_dirty();
			this.fit();
		});
		doc.addEventListener("load", () => this.fit(), true);
		doc.addEventListener("click", (e) => {
			const target = e.target;
			if (!rec.editable) return;
			const chip = target.closest && target.closest(".eedit-chip");
			if (target.tagName === "IMG" && rec.slot.contains(target)) this.select(target);
			else if (chip && rec.slot.contains(chip)) this.select(chip);
			else this.select(null);
		});
		doc.addEventListener("keydown", (e) => {
			if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
				e.preventDefault();
				this.save();
			} else if ((e.key === "Delete" || e.key === "Backspace") && rec.selected) {
				e.preventDefault();
				this.remove_selected();
			}
		});
		doc.addEventListener("paste", (e) => this.paste(e));
		doc.addEventListener("drop", (e) => {
			e.preventDefault();
			const files = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
			if (files.length) this.picture_from_file(files[0], null);
		});
		doc.addEventListener("dragover", (e) => e.preventDefault());
		doc.addEventListener("selectionchange", () => {
			const selection = doc.getSelection();
			if (selection && selection.rangeCount && rec.slot.contains(selection.anchorNode)) {
				this.range = selection.getRangeAt(0).cloneRange();
			}
		});
	}

	mark_dirty() {
		if (!this.rec || !this.rec.editable) return;
		this.rec.dirty = true;
		this.page.set_indicator(__("Not saved"), "orange");
	}

	select(el) {
		const rec = this.rec;
		if (rec.selected) rec.selected.classList.remove("eedit-selected");
		rec.selected = el;
		if (el) el.classList.add("eedit-selected");
		this.draw_tools();
	}

	// What is saved: the body as the browser holds it, without the editor's selection mark. A chip's
	// drawing lives in its shadow root, which a copy does not carry.
	serialize() {
		const copy = this.rec.slot.cloneNode(true);
		copy.querySelectorAll(".eedit-selected").forEach((el) => el.classList.remove("eedit-selected"));
		return copy.innerHTML;
	}

	// ----------------------------------------------------------------------- the toolbar

	draw_tools() {
		const rec = this.rec;
		const data = rec.data;
		const $tools = this.$root.find(".eed-tools");
		if (!rec.editable || rec.mode !== "edit") {
			$tools.empty().prop("hidden", true);
			return;
		}
		const esc = EED_LOGIC.esc;
		const button = (action, label, title) =>
			`<button class="btn btn-xs btn-default" data-action="${action}" title="${esc(title || label)}">${label}</button>`;
		const parts = [];
		if (data.layout === "campaign") {
			parts.push(`<select class="form-control input-xs eed-block" title="${esc(__("Paragraph or heading"))}">
				<option value="p">${__("Paragraph")}</option>
				<option value="h2">${__("Heading")}</option>
				<option value="h3">${__("Small heading")}</option>
			</select>`);
		}
		parts.push(button("bold", "<b>B</b>", __("Bold")), button("italic", "<i>I</i>", __("Italic")));
		parts.push(button("link", __("Link")), button("unlink", __("Remove link")));
		parts.push(button("insertUnorderedList", "• " + __("List")), button("insertOrderedList", "1. " + __("List")));
		parts.push(`<span class="dropdown eed-insert">
			<button class="btn btn-xs btn-default dropdown-toggle" data-toggle="dropdown">${__("Insert")} ▾</button>
			<ul class="dropdown-menu">${this.insert_items()}</ul></span>`);
		if (data.pictures) parts.push(button("picture", rec.selected && rec.selected.tagName === "IMG" ? __("Replace picture") : __("Insert picture")));
		if (rec.selected && rec.selected.tagName === "IMG") parts.push(button("alt", __("Description")));
		if (rec.selected && rec.selected.dataset && rec.selected.dataset.eeditButton) parts.push(button("edit-button", __("Change button")));
		if (rec.selected) parts.push(button("remove", __("Remove")));
		parts.push(button("undo", "↶", __("Undo")), button("redo", "↷", __("Redo")));
		$tools.html(parts.join("")).prop("hidden", false);
		$tools.find("button, .dropdown-menu a").on("mousedown", (e) => e.preventDefault());
		$tools.find("button[data-action]").on("click", (e) => this.tool(e.currentTarget.dataset.action));
		$tools.find(".dropdown-menu a").on("click", (e) => {
			e.preventDefault();
			this.insert(e.currentTarget.dataset);
		});
		$tools.find(".eed-block").on("change", (e) => this.exec("formatBlock", e.target.value));
	}

	insert_items() {
		const data = this.rec.data;
		const esc = EED_LOGIC.esc;
		const items = (data.placeholders || []).map(
			(p) => `<li><a href="#" data-kind="placeholder" data-source="${esc(p.source)}">${esc(__(p.label))}</a></li>`
		);
		if (data.layout === "campaign") items.push(`<li><a href="#" data-kind="button">${__("A button…")}</a></li>`);
		if ((data.fields || []).length) items.push(`<li><a href="#" data-kind="field">${__("A field of the record…")}</a></li>`);
		return items.join("");
	}

	focus_editor() {
		this.win.focus();
		this.rec.slot.focus();
		if (this.range) {
			const selection = this.doc.getSelection();
			selection.removeAllRanges();
			selection.addRange(this.range);
		}
	}

	exec(command, value) {
		this.focus_editor();
		this.doc.execCommand(command, false, value == null ? null : value);
		this.mark_dirty();
		this.fit();
	}

	insert_html(html) {
		this.focus_editor();
		this.doc.execCommand("insertHTML", false, html);
		this.mark_dirty();
		this.fit();
	}

	tool(action) {
		const rec = this.rec;
		if (["bold", "italic", "insertUnorderedList", "insertOrderedList", "unlink", "undo", "redo"].includes(action)) {
			this.exec(action);
		} else if (action === "link") {
			this.link_dialog();
		} else if (action === "picture") {
			this.pending_picture = rec.selected && rec.selected.tagName === "IMG" ? rec.selected : null;
			this.$root.find(".eed-file").trigger("click");
		} else if (action === "alt") {
			this.describe_picture(rec.selected);
		} else if (action === "edit-button") {
			this.button_dialog(rec.selected);
		} else if (action === "remove") {
			this.remove_selected();
		}
	}

	remove_selected() {
		const el = this.rec.selected;
		if (!el) return;
		this.select(null);
		this.focus_editor();
		const range = this.doc.createRange();
		range.selectNode(el);
		const selection = this.doc.getSelection();
		selection.removeAllRanges();
		selection.addRange(range);
		this.doc.execCommand("delete");
		this.mark_dirty();
		this.fit();
	}

	link_dialog() {
		const selection = this.range && !this.range.collapsed;
		const dialog = new frappe.ui.Dialog({
			title: __("Link"),
			fields: [
				{ fieldname: "url", fieldtype: "Data", label: __("Web address, email or phone"), reqd: 1 },
				...(selection ? [] : [{ fieldname: "words", fieldtype: "Data", label: __("Words to show"), reqd: 1 }]),
			],
			primary_action_label: __("Add link"),
			primary_action: (values) => {
				const url = EED_LOGIC.clean_link(values.url);
				if (!url) {
					frappe.msgprint(__("That is not a web address (https://…), an email (mailto:…) or a phone link (tel:…)."));
					return;
				}
				dialog.hide();
				if (selection) this.exec("createLink", url);
				else this.insert_html(`<a href="${EED_LOGIC.esc(url)}">${EED_LOGIC.esc(values.words)}</a>`);
			},
		});
		dialog.show();
	}

	async insert(dataset) {
		const rec = this.rec;
		const args = { doctype: rec.doctype, name: rec.name, kind: dataset.kind };
		if (dataset.kind === "placeholder") {
			args.source = dataset.source;
			this.place_chip(await this.call("make_chip", args));
		} else if (dataset.kind === "button") {
			this.button_dialog(null);
		} else if (dataset.kind === "field") {
			const dialog = new frappe.ui.Dialog({
				title: __("A field of the record"),
				fields: [
					{
						fieldname: "fieldname",
						fieldtype: "Select",
						label: __("Field"),
						reqd: 1,
						options: rec.data.fields.map((f) => ({ value: f.fieldname, label: f.label })),
					},
				],
				primary_action_label: __("Insert"),
				primary_action: async (values) => {
					dialog.hide();
					this.place_chip(await this.call("make_chip", Object.assign(args, { fieldname: values.fieldname })));
				},
			});
			dialog.show();
		}
	}

	place_chip(made, replacing) {
		if (!made) return;
		const prefix = "n" + ++this.counter;
		const html = EED_LOGIC.renumber(made.html, prefix);
		EED_LOGIC.chip_codes(html).forEach((code) => this.rec.known.add(code));
		if (replacing) {
			this.select(null);
			this.focus_editor();
			const range = this.doc.createRange();
			range.selectNode(replacing);
			const selection = this.doc.getSelection();
			selection.removeAllRanges();
			selection.addRange(range);
		}
		this.insert_html(html);
		const previews = {};
		for (const [id, drawn] of Object.entries(made.previews || {})) previews[`${prefix}-${id}`] = drawn;
		this.draw_previews(previews);
		this.fit();
	}

	button_dialog(chip) {
		let current = {};
		if (chip && chip.dataset.eeditButton) {
			try {
				const bytes = Uint8Array.from(atob(chip.dataset.eeditButton), (c) => c.charCodeAt(0));
				current = JSON.parse(new TextDecoder().decode(bytes));
			} catch (e) {
				current = {};
			}
		}
		const rec = this.rec;
		const dialog = new frappe.ui.Dialog({
			title: chip ? __("Change the button") : __("A button"),
			fields: [
				{ fieldname: "label", fieldtype: "Data", label: __("Words on the button"), reqd: 1, default: current.label || "" },
				{ fieldname: "url", fieldtype: "Data", label: __("Where it goes"), reqd: 1, default: current.url || "" },
			],
			primary_action_label: chip ? __("Change") : __("Insert"),
			primary_action: async (values) => {
				const made = await this.call("make_chip", {
					doctype: rec.doctype,
					name: rec.name,
					kind: "button",
					label: values.label,
					url: values.url,
				});
				dialog.hide();
				this.place_chip(made, chip);
			},
		});
		dialog.show();
	}

	// ----------------------------------------------------------------------- pictures and pastes

	upload(file) {
		const rec = this.rec;
		const form = new FormData();
		form.append("file", file, file.name);
		form.append("doctype", rec.doctype);
		form.append("name", rec.name);
		return fetch("/api/method/" + EED_API + "upload_image", {
			method: "POST",
			body: form,
			headers: { "X-Frappe-CSRF-Token": frappe.csrf_token, Accept: "application/json" },
			credentials: "same-origin",
		}).then(async (response) => {
			const body = await response.json().catch(() => ({}));
			if (!response.ok || !body.message) {
				let text = __("The picture could not be uploaded.");
				try {
					const messages = JSON.parse(body._server_messages || "[]").map((m) => JSON.parse(m).message);
					if (messages.length) text = messages.join(" ");
				} catch (e) {
					// keep the plain sentence
				}
				throw new Error(text);
			}
			return body.message;
		});
	}

	async picture_from_file(file, replacing) {
		const rec = this.rec;
		if (!rec.data.pictures) {
			frappe.show_alert({ message: __("A personal email is a plain letter, so it takes no pictures."), indicator: "orange" });
			return;
		}
		if (!EED_PICTURE_TYPES.includes(file.type)) {
			frappe.msgprint(__("Emails show JPG, PNG and GIF pictures. Save this one as a JPG or PNG first."));
			return;
		}
		frappe.show_alert({ message: __("Uploading the picture…"), indicator: "blue" });
		let saved;
		try {
			saved = await this.upload(file);
		} catch (e) {
			frappe.msgprint(e.message);
			return;
		}
		const alt = await this.ask_description(replacing ? replacing.getAttribute("alt") : "");
		if (replacing && replacing.isConnected) {
			const column = rec.data.column;
			const width = Math.max(1, Math.min(saved.width || column, Number(replacing.getAttribute("width")) || column, column));
			replacing.setAttribute("src", saved.file_url);
			replacing.setAttribute("alt", alt);
			replacing.setAttribute("width", String(width));
			replacing.removeAttribute("height");
			replacing.style.maxWidth = width + "px";
			replacing.style.height = "auto";
			this.mark_dirty();
		} else {
			this.insert_html(EED_LOGIC.picture_tag(saved.file_url, alt, saved.width, rec.data.column));
		}
		this.fit();
	}

	ask_description(current) {
		return new Promise((resolve) => {
			const dialog = new frappe.ui.Dialog({
				title: __("Describe the picture"),
				fields: [
					{
						fieldname: "alt",
						fieldtype: "Data",
						label: __("A few words for someone whose email hides pictures"),
						default: current || "",
					},
				],
				primary_action_label: __("Done"),
				primary_action: (values) => {
					dialog.hide();
					resolve((values.alt || "").trim());
				},
			});
			dialog.onhide = () => resolve((dialog.get_value("alt") || "").trim());
			dialog.show();
		});
	}

	describe_picture(img) {
		if (!img) return;
		this.ask_description(img.getAttribute("alt")).then((alt) => {
			if (alt !== (img.getAttribute("alt") || "")) {
				img.setAttribute("alt", alt);
				this.mark_dirty();
			}
		});
	}

	paste(e) {
		e.preventDefault();
		const data = e.clipboardData;
		if (!data) return;
		const files = Array.from(data.files || []);
		if (files.length) {
			this.picture_from_file(files[0], null);
			return;
		}
		const html = data.getData("text/html");
		if (html && html.includes("data-ee=")) {
			const parsed = new DOMParser().parseFromString(html, "text/html");
			this.insert_html(EED_LOGIC.clean_fragment(parsed.body, this.rec.known));
			return;
		}
		this.insert_html(EED_LOGIC.text_to_html(data.getData("text/plain")));
	}

	// ----------------------------------------------------------------------- preview

	set_mode(mode) {
		const rec = this.rec;
		rec.mode = mode;
		this.$root.find(".eed-mode").each((_i, el) => {
			el.classList.toggle("btn-primary", el.dataset.mode === mode);
			el.classList.toggle("btn-default", el.dataset.mode !== mode);
		});
		this.$root.find(".eed-frame").prop("hidden", mode !== "edit");
		this.$root.find(".eed-preview").prop("hidden", mode !== "preview");
		this.$root.find(".eed-preview-bar").prop("hidden", mode !== "preview");
		if (rec.slot) this.draw_tools();
		if (mode === "preview") this.draw_preview_bar();
	}

	draw_preview_bar() {
		const rec = this.rec;
		const data = rec.data;
		const $bar = this.$root.find(".eed-preview-bar").empty();
		if (data.layout === "campaign") {
			$bar.append(`<span class="eed-preview-as">${__("Shown as you would get it, with your unsaved changes. Nothing is sent.")}</span>`);
			$bar.append(`<button class="btn btn-xs btn-default eed-show">${__("Refresh")}</button>`);
		} else {
			const options = (data.record_doctypes || []).map((d) => `<option value="${EED_LOGIC.esc(d)}">${EED_LOGIC.esc(__(d))}</option>`);
			$bar.append(`<select class="form-control input-xs eed-rec-type">${options.join("")}</select>`);
			$bar.append(`<span class="eed-rec-link"></span>`);
			$bar.append(`<select class="form-control input-xs eed-sign">
				<option value="full">${__("Sign with name, title and phone")}</option>
				<option value="name">${__("Sign with first name only")}</option>
			</select>`);
			$bar.append(`<button class="btn btn-xs btn-default eed-show">${__("Show")}</button>`);
			const make_link = () => {
				const $holder = $bar.find(".eed-rec-link").empty();
				this.rec_link = frappe.ui.form.make_control({
					parent: $holder,
					df: { fieldtype: "Link", options: $bar.find(".eed-rec-type").val(), fieldname: "eed_record", placeholder: __("Pick a record") },
					render_input: true,
				});
			};
			$bar.find(".eed-rec-type").on("change", make_link);
			make_link();
		}
		$bar.find(".eed-show").on("click", () => this.show_preview());
		if (data.layout === "campaign" || !(data.record_doctypes || []).length) this.show_preview();
	}

	async show_preview() {
		const rec = this.rec;
		const args = { doctype: rec.doctype, name: rec.name, subject: this.$subject.val() };
		args.html = rec.slot && rec.data.design ? this.serialize() : "";
		if (!rec.data.design) {
			this.preview_note(rec.data.problem || __("This email cannot be shown here."));
			return;
		}
		if (rec.data.layout === "letter") {
			args.record_doctype = this.$root.find(".eed-rec-type").val() || "";
			args.record_name = (this.rec_link && this.rec_link.get_value()) || "";
			args.sign_off = this.$root.find(".eed-sign").val();
		}
		let shown;
		try {
			shown = await this.call("preview", args);
		} catch (e) {
			return;
		}
		if (!shown || this.rec !== rec) return;
		const esc = EED_LOGIC.esc;
		const frame = this.$root.find(".eed-preview")[0];
		frame.srcdoc =
			`<!DOCTYPE html><html><head><meta charset="utf-8"><base target="_blank"></head><body style="margin:0">` +
			`<div style="font:13px/1.5 -apple-system,'Segoe UI',Roboto,Arial,sans-serif;color:#555;padding:10px 14px;border-bottom:1px solid #e3e5e8">` +
			`${esc(__("Subject"))}: <b style="color:#222">${esc(shown.subject)}</b></div>${shown.html}</body></html>`;
		frame.onload = () => {
			try {
				frame.style.height = Math.max(240, frame.contentDocument.documentElement.scrollHeight + 8) + "px";
			} catch (e) {
				frame.style.height = "900px";
			}
		};
	}

	preview_note(text) {
		this.$root.find(".eed-preview-bar").append(`<span class="eed-notice eed-bad">${EED_LOGIC.esc(text)}</span>`);
	}

	// ----------------------------------------------------------------------- save

	async save() {
		const rec = this.rec;
		if (!rec || !rec.editable || rec.saving) return;
		// Nothing changed: saving would only write the body back, and on an approved campaign a body
		// that comes back written differently takes the approval away for nothing.
		if (!rec.dirty) {
			frappe.show_alert({ message: __("No changes to save."), indicator: "blue" });
			return;
		}
		rec.saving = true;
		this.page.set_indicator(__("Saving…"), "blue");
		try {
			const saved = await this.call("save", {
				doctype: rec.doctype,
				name: rec.name,
				html: this.serialize(),
				subject: this.$subject.val(),
				modified: rec.data.modified,
			});
			if (this.rec !== rec) return;
			rec.data.modified = saved.modified;
			rec.data.notes = saved.notes || [];
			rec.data.design = saved.design;
			this.$subject.val(saved.subject);
			this.select(null);
			rec.slot.innerHTML = saved.design.html;
			this.draw_previews(saved.design.previews);
			EED_LOGIC.chip_codes(saved.design.html).forEach((code) => rec.known.add(code));
			rec.dirty = false;
			rec.restored = false;
			this.drafts.delete(this.key(rec.doctype, rec.name));
			this.page.set_indicator(__("Saved"), "green");
			this.notices();
			this.fit();
		} catch (e) {
			this.page.set_indicator(__("Not saved"), "red");
		} finally {
			rec.saving = false;
		}
	}
}
