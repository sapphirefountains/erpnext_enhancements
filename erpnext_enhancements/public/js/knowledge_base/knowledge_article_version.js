// Copyright (c) 2026, Sapphire Fountains and contributors
// For license information, please see license.txt

// Knowledge Article Version form: the review actions (WI-080 PR 3, ADR 0017).
//
// Every button calls erpnext_enhancements.api.knowledge_base, which checks everything again: a
// whitelisted method can be called directly, whatever buttons a form draws. Which buttons appear
// is NOT decided here. The controller's onload (knowledge_base/publish.version_onload) puts in
// frm.doc.__onload.kb.actions exactly the actions the same server rules (workflow.*_problems)
// allow this person now, so a button is never offered for a move the server would refuse, and no
// rule is written twice.
//
// Approve and Publish send frm.doc.modified, the version as this page loaded it. If anyone changed it
// since, the server refuses ("it changed after you opened it") and the approver reloads and reads
// again.
//
// 2026-12-09, the operations manager's decisions: a KB Approver may publish their own draft, one they
// created or asked an AI to draft. Changing or submitting someone else's draft does not make it
// theirs. For a draft they may publish (publish_draft in the actions), Publish is the primary button:
// one click and one confirmation, which says the draft becomes company guidance, that they are
// approving a draft they created (or asked an AI to draft) and are recorded as its approver, and to
// read the Preview first. Submit for Review stays under Actions, for a draft they want a second KB
// Approver to read. Anyone else's draft, a KB Author's included, is unchanged: Submit for Review,
// then a KB Approver who had no hand in it approves it.
//
// The comment box is hidden: a Comment on a draft is refused (knowledge_base/references.py),
// because every System Manager, and every AI tool acting for one, can read Comments. Request
// Changes carries the reviewer's note instead, and it stays on the version.
//
// Frappe's own Discard is taken off the menu and refused here too (v1.556.1). v16 puts it on the
// menu of every submittable draft (form/toolbar.js:385-397), next to the KB's Actions > Discard, and
// it would set docstatus 2 behind the state machine's back, leaving a version that reads as open
// and can never be saved again. The server refuses it whatever the form does (the controller's
// before_discard / on_discard); this only spares the person the click.
//
// No screen of its own: every action is a dialog over the form or a route to another form
// (frappe.set_route, which gives it a history entry), so Back and Forward work as they do
// everywhere else in the Desk.
//
// 2026-09-30, the company register's templates (POL-0002 Policy, POL-0003 Process, POL-0004 SOP):
//
// * Preview (2026-12-09) opens a panel over the form, a frappe.ui.Dialog, never a route: Back and
//   Forward are untouched, and the draft is still there when it closes. It shows the draft laid out
//   as its kind's template, marked as not approved (api preview_version, the same checks as View
//   Changes, so it is offered wherever View Changes is), in an <iframe sandbox="allow-same-origin">:
//   no script in it runs, and its HTML is set as the frame's srcdoc property, never written into the
//   Desk's own page. Its buttons: Publish, when the draft is one this person may publish; Download
//   PDF and Print, when v16 lets them print it (can_print_doc), each in a new tab, through the
//   "Article Version Preview" print format. Unsaved edits are saved first, the same way Submit for
//   Review does, because the preview draws the version as stored. Until then Preview opened the
//   print view itself (frm.print_doc, a route away from the draft).
// * Choosing a kind on a draft whose body is empty fills the body with that kind's sections and the
//   template's guidance under each (api document_template). Choosing another kind before anything
//   was typed swaps them; once the author has written anything, the body is never touched. Guidance
//   left in the body stops the draft being submitted (workflow.submit_problems says where).

const KB_METHOD = "erpnext_enhancements.api.knowledge_base.";
// The draft's print format (knowledge_base/setup_print_formats.py), for the Preview panel's Download
// PDF and Print.
const KB_PREVIEW_FORMAT = "Article Version Preview";

frappe.ui.form.on("Knowledge Article Version", {
	refresh(frm) {
		kb_hide_comment_box(frm);
		kb_hide_native_discard(frm);
		if (frm.is_new()) return;

		const kb = (frm.doc.__onload && frm.doc.__onload.kb) || {};
		const can = new Set(kb.actions || []);
		const state = frm.doc.review_state || "Draft";

		// Content changes only in Draft; the server refuses anything else, so the form says so
		// rather than letting someone type into a version that cannot be saved. (A submitted
		// version is read-only already.)
		if (frm.doc.docstatus === 0 && state !== "Draft") {
			frm.disable_save();
			frm.set_read_only();
		}
		kb_version_intro(frm, kb, state);

		// One ungrouped, primary button per state (at most two loose buttons on any form, v1.876.0;
		// scripts/test_form_toolbar.mjs lists these three as ONE_OF): Publish on a KB Approver's own
		// Draft, with Submit for Review under Actions as the second choice; Submit for Review on any
		// other Draft; Approve and Publish In Review. Publish and Approve and Publish never meet: one
		// needs a Draft, the other a version in review.
		if (can.has("publish_draft")) {
			// One question and one request per press, as the Preview panel's Publish: a double-click
			// would otherwise ask twice (or save twice first). The press counts until the question is
			// answered No or closed, the save leaves the form unsaved, or the request fails; a success
			// leaves the page. Every refresh draws a new button with its own flag.
			let publishing = false;
			frm.add_custom_button(__("Publish"), () => {
				if (publishing) return;
				publishing = true;
				kb_publish(frm, () => {
					publishing = false;
				});
			}).addClass("btn-primary");
			if (can.has("submit_for_review")) {
				frm.add_custom_button(__("Submit for Review"), () => kb_submit(frm), __("Actions"));
			}
		} else if (can.has("submit_for_review")) {
			frm.add_custom_button(__("Submit for Review"), () => kb_submit(frm)).addClass("btn-primary");
		}
		if (can.has("approve_and_publish")) {
			frm.add_custom_button(__("Approve and Publish"), () => kb_approve(frm)).addClass("btn-primary");
		}
		if (can.has("request_changes")) {
			frm.add_custom_button(__("Request Changes"), () => kb_request_changes(frm), __("Actions"));
		}
		if (can.has("review_diff")) {
			frm.add_custom_button(__("View Changes"), () => kb_show_diff(frm), __("View"));
		}
		if (can.has("withdraw")) {
			frm.add_custom_button(__("Withdraw"), () => kb_withdraw(frm), __("Actions"));
		}
		if (can.has("discard")) {
			frm.add_custom_button(__("Discard"), () => kb_discard(frm), __("Actions"));
		}
		if (frm.doc.article) {
			frm.add_custom_button(
				__("Open Article {0}", [frm.doc.article]),
				() => frappe.set_route("Form", "Knowledge Article", frm.doc.article),
				__("View")
			);
		}
		// The panel's own rule is View Changes' (workflow.review_diff_problems: a KB role in a browser).
		// Its Download PDF and Print ask can_print_doc, not can_print: a version is submittable, and v16
		// refuses to print a draft when Print Settings says so (model.js can_print_doc), which would
		// open an error page.
		if (can.has("review_diff")) {
			frm.add_custom_button(__("Preview"), () => kb_preview(frm), __("View"));
		}
	},

	kind(frm) {
		kb_fill_template(frm);
	},

	// Frappe's own Discard, should it be reached some other way than the menu item removed above
	// (form.js _discard runs this and stops when frappe.validated is false). Never the KB's own
	// Discard, which is a kb_call and runs no form event.
	before_discard() {
		frappe.validated = false;
		frappe.msgprint({
			title: __("Discard through the knowledge base"),
			indicator: "orange",
			message: __(
				"Use Actions > Discard on a draft, or Withdraw to take it out of review first. This menu item would leave the version stuck."
			),
		});
	},
});

// ------------------------------------------------------------------ the actions

function kb_submit(frm) {
	const go = () =>
		kb_call("submit_for_review", { version: frm.doc.name }, __("Sending for review...")).then((r) => {
			const names = ((r.message && r.message.notified) || []).map((p) => p.full_name || p.user);
			if (names.length) {
				frappe.show_alert(
					{
						message: __("Sent for review. Asked: {0}.", [kb_escape(names.join(", "))]),
						indicator: "green",
					},
					7
				);
			} else {
				frappe.msgprint({
					title: __("Sent for review"),
					indicator: "orange",
					message: __(
						"It is in review, but no KB Approver is free to approve it: every one of them created, submitted or changed it. Ask the operations manager to grant KB Approver to someone who has not worked on it."
					),
				});
			}
			frm.reload_doc();
		});
	// Unsaved edits first: what is reviewed is what is stored. v16's frm.save() resolves even when
	// the server refuses the save (form.js:850-851 resolve with no on_error, whatever r.exc says), so
	// the promise alone would send the older stored copy for review and the reload after it would
	// throw the edits away. Only a save the server accepted syncs the stored doc back and clears
	// __unsaved (model/sync.js:240), so a form still dirty afterwards means it was refused: stop,
	// and leave the edits on screen with the refusal.
	if (frm.is_dirty()) {
		frm.save().then(() => {
			if (!frm.is_dirty()) go();
		});
	} else {
		go();
	}
}

function kb_approve(frm) {
	frappe.confirm(
		__(
			"{0} Every staff member and every AI tool Sapphire uses will read it. If you have not read what changed, press No and use View Changes first.",
			[kb_publish_question(frm)]
		),
		() =>
			kb_call(
				"approve_and_publish",
				// The version as this page loaded it: a copy that changed since is refused.
				{ version: frm.doc.name, modified: frm.doc.modified },
				__("Publishing...")
			).then((r) => {
				const out = r.message || {};
				frappe.show_alert(
					{
						message: __("Published {0}, version {1}.", [
							kb_escape(out.article),
							kb_escape(String(out.version_number)),
						]),
						indicator: "green",
					},
					7
				);
				frappe.set_route("Form", "Knowledge Article", out.article);
			})
	);
}

// 2026-12-09: a KB Approver publishes a draft they created, or asked an AI to draft, in one step (api
// publish_draft: Submit for Review and Approve and Publish in one request, with no review to-dos).
// The server decides whose draft it is (workflow._owns); this only asks. Unsaved edits are saved
// first, as kb_submit does, so what is published is what is on screen; the confirmation then names
// the copy the save stored. ``release`` (optional) is called when nothing was published and the
// person may press again: the question answered No or closed, the save refused, or the request failed.
function kb_publish(frm, release) {
	const done = typeof release === "function" ? release : () => {};
	// One request per question: frappe.confirm's Yes does not grey itself (it returns no promise), so
	// a double-click on it would otherwise send publish_draft twice.
	let sent = false;
	const ask = () =>
		frappe.confirm(
			__(
				"{0} It becomes company guidance for everyone who can read the knowledge base, and every AI tool Sapphire uses. You are approving a draft you created (or asked an AI to draft) without a second KB Approver, and your name is recorded as its approver. If you have not read the Preview, press No and open View > Preview first.",
				[kb_publish_question(frm)]
			),
			() => {
				if (sent) return;
				sent = true;
				kb_call(
					"publish_draft",
					// The draft as this page has it: a copy that changed since is refused.
					{ version: frm.doc.name, modified: frm.doc.modified },
					__("Publishing...")
				).then((r) => {
					const out = r.message || {};
					frappe.show_alert(
						{
							message: __("Published {0}, version {1}.", [
								kb_escape(out.article),
								kb_escape(String(out.version_number)),
							]),
							indicator: "green",
						},
						7
					);
					frappe.set_route("Form", "Knowledge Article", out.article);
				}, done);
			},
			// No, or the question closed unanswered (v16 calls this from the dialog's onhide).
			done
		);
	if (frm.is_dirty()) {
		frm.save().then(() => {
			if (!frm.is_dirty()) ask();
			else done();
		}, done);
	} else {
		ask();
	}
}

function kb_request_changes(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Request Changes"),
		fields: [
			{
				fieldname: "note",
				fieldtype: "Small Text",
				label: __("What needs to change"),
				reqd: 1,
				description: __(
					"The author sees this on the draft. It stays with the version, where only KB Authors and KB Approvers can read it, and is never copied into a to-do or an email."
				),
			},
		],
		primary_action_label: __("Send Back"),
		primary_action(values) {
			kb_call(
				"request_changes",
				{ version: frm.doc.name, note: values.note },
				__("Sending back...")
			).then(() => {
				dialog.hide();
				frappe.show_alert({ message: __("Sent back to the author."), indicator: "green" }, 5);
				frm.reload_doc();
			});
		},
	});
	dialog.show();
}

function kb_withdraw(frm) {
	frappe.confirm(
		__("Take {0} back out of review? It returns to Draft, and its review to-dos close.", [
			kb_escape(frm.doc.name),
		]),
		() =>
			kb_call("withdraw", { version: frm.doc.name }, __("Withdrawing...")).then(() => {
				frappe.show_alert({ message: __("Back to Draft."), indicator: "blue" }, 5);
				frm.reload_doc();
			})
	);
}

function kb_discard(frm) {
	frappe.confirm(
		__(
			"Discard {0}? It is kept as history and can never be edited again. To change the article later, start a new revision from it.",
			[kb_escape(frm.doc.name)]
		),
		() =>
			kb_call("discard", { version: frm.doc.name }, __("Discarding...")).then(() => {
				frappe.show_alert({ message: __("Discarded."), indicator: "gray" }, 5);
				frm.reload_doc();
			})
	);
}

function kb_show_diff(frm) {
	kb_call("review_diff", { version: frm.doc.name }, __("Comparing..."), "GET").then((r) => {
		const out = r.message || {};
		const dialog = new frappe.ui.Dialog({
			title: out.article
				? __("{0} against the published {1}", [kb_escape(out.version), kb_escape(out.article)])
				: __("{0}: a new article", [kb_escape(out.version)]),
			size: "extra-large",
			fields: [{ fieldtype: "HTML", fieldname: "diff" }],
		});
		dialog.fields_dict.diff.$wrapper.html(kb_diff_html(out));
		dialog.show();
	});
}

// ------------------------------------------------------------------ the template (2026-09-30)

function kb_preview(frm) {
	// As kb_submit: v16's frm.save() resolves even when the server refuses, and only an accepted
	// save clears the dirty flag, so a form still dirty afterwards was refused and stays as it is.
	if (frm.is_new() || frm.is_dirty()) {
		frm.save().then(() => {
			if (!frm.is_new() && !frm.is_dirty()) kb_open_preview(frm);
		});
	} else {
		kb_open_preview(frm);
	}
}

// The panel. The page comes back whole from the server (printing.version_html) and goes into the
// frame's srcdoc property: never concatenated into the Desk's markup, and never run, because the
// sandbox allows same-origin (for the pictures) and nothing else.
function kb_open_preview(frm) {
	kb_call("preview_version", { version: frm.doc.name }, __("Drawing the preview..."), "GET").then((r) => {
		const out = r.message || {};
		const kb = (frm.doc.__onload && frm.doc.__onload.kb) || {};
		const can_publish = (kb.actions || []).includes("publish_draft");
		const dialog = new frappe.ui.Dialog({
			title: __("Preview of {0}", [kb_escape(frm.doc.title || frm.doc.name)]),
			size: "extra-large",
			fields: [{ fieldtype: "HTML", fieldname: "sheet" }],
		});
		const frame = document.createElement("iframe");
		frame.setAttribute("sandbox", "allow-same-origin");
		frame.setAttribute("title", __("Preview"));
		frame.style.width = "100%";
		frame.style.height = "75vh";
		frame.style.border = "0";
		frame.style.background = "#fff";
		frame.srcdoc = out.html || "";
		dialog.fields_dict.sheet.$wrapper.empty().append(frame);
		// Each Preview builds a new panel; once it has closed, its markup (and the whole page in its
		// srcdoc) goes, rather than piling up hidden in the Desk.
		dialog.$wrapper.on("hidden.bs.modal", () => dialog.$wrapper.remove());
		if (can_publish) {
			let publishing = false;
			dialog.set_primary_action(__("Publish"), () => {
				// One question per Publish: a double-click during the panel's fade would ask twice.
				if (publishing) return;
				publishing = true;
				dialog.disable_primary_action();
				dialog.hide();
				kb_publish(frm);
			});
		}
		if (frappe.model.can_print_doc(frm)) {
			dialog.add_custom_action(__("Download PDF"), () => kb_open_tab(kb_print_url(frm, "pdf")));
			dialog.add_custom_action(__("Print"), () => kb_open_tab(kb_print_url(frm, "print")));
		}
		dialog.show();
	});
}

// v16's own addresses (printing/page/print/print.js, get_page_url): download_pdf for the PDF, and the
// print view with trigger_print for the browser's print. Every value goes through encodeURIComponent.
function kb_print_url(frm, what) {
	const query = {
		doctype: frm.doc.doctype,
		name: frm.doc.name,
		format: KB_PREVIEW_FORMAT,
		no_letterhead: 1,
	};
	if (what === "print") query.trigger_print = 1;
	const pairs = Object.keys(query).map(
		(key) => encodeURIComponent(key) + "=" + encodeURIComponent(String(query[key]))
	);
	const path = what === "pdf" ? "/api/method/frappe.utils.print_format.download_pdf" : "/printview";
	return path + "?" + pairs.join("&");
}

function kb_open_tab(url) {
	if (!window.open(url, "_blank")) frappe.msgprint(__("Please enable pop-ups"));
}

function kb_fill_template(frm) {
	const state = frm.doc.review_state || "Draft";
	if (frm.doc.docstatus !== 0 || state !== "Draft" || !frm.doc.kind) return;
	const body = kb_visible_text(frm.doc.body);
	// Empty, or exactly the template this form put in for another kind and nobody has touched.
	const untouched = frm.__kb_template && body === kb_visible_text(frm.__kb_template);
	if (!untouched && (body || kb_has_picture(frm.doc.body))) return;
	kb_call("document_template", { kind: frm.doc.kind }, __("Loading the template..."), "GET").then((r) => {
		const out = r.message || {};
		// The author may have changed the kind again, or started typing, while it loaded.
		if (out.kind !== frm.doc.kind) return;
		const now = kb_visible_text(frm.doc.body);
		if (now && !(frm.__kb_template && now === kb_visible_text(frm.__kb_template))) return;
		frm.__kb_template = out.body || "";
		frm.set_value("body", frm.__kb_template);
		frappe.show_alert(
			{
				message: __("Started from the {0} template ({1}). Replace the guidance in square brackets.", [
					kb_escape(out.kind),
					kb_escape(out.register_template || ""),
				]),
				indicator: "blue",
			},
			7
		);
	});
}

// The text a reader would see in a body, whitespace folded. DOMParser, not jQuery: jQuery's .html()
// runs a <script> in what it is given, and this reads whatever is in the editor.
function kb_visible_text(html) {
	if (!html) return "";
	const doc = new DOMParser().parseFromString(String(html), "text/html");
	return (doc.body.textContent || "").replace(/\s+/g, " ").trim();
}

function kb_has_picture(html) {
	if (!html) return false;
	return !!new DOMParser().parseFromString(String(html), "text/html").querySelector("img[src]");
}

// ------------------------------------------------------------------ what the form says

// What Approve asks. A first version is numbered from its kind and department (2026-09-29:
// SOP-06-0001 is an SOP in 06 Operations), and a published article's number never changes, so the
// question says both and that they become permanent. It shows only the start of the number
// (__onload.kb.number_scope, from the server's own workflow.number_scope), never a guessed number,
// which another approval could take first.
function kb_publish_question(frm) {
	const title = kb_escape(frm.doc.title || frm.doc.name);
	if (frm.doc.article) {
		return __("Publish {0} as the new version of {1}?", [title, kb_escape(frm.doc.article)]);
	}
	const kb = (frm.doc.__onload && frm.doc.__onload.kb) || {};
	const kind = kb_escape(frm.doc.kind || "");
	const department = kb_escape(frm.doc.department_block || "");
	if (kb.number_scope) {
		return __(
			"Publish {0} as a new {1} in {2}? It will be numbered {3}, and its number, kind and department can never change.",
			[title, kind, department, kb_escape(kb.number_scope) + "…"]
		);
	}
	return __(
		"Publish {0} as a new {1} in {2}? It is numbered from its kind and department, and its number, kind and department can never change.",
		[title, kind, department]
	);
}

function kb_version_intro(frm, kb, state) {
	const who = (user) => kb_escape(frappe.user.full_name(user) || user || "");
	const blockers = kb.approve_blockers || [];
	if (state === "Draft") {
		const lines = [];
		if (frm.doc.article) {
			// A revision's kind and department are read-only on the form (read_only_depends_on), and
			// the server refuses a change to either at the save; this says why.
			lines.push(
				__(
					"A revision of {0}: its kind and department are part of its number and stay as they are. To change either, start a new article, and once it is published retire {0}.",
					[kb_escape(frm.doc.article)]
				)
			);
		}
		let act = false;
		if (frm.doc.review_note) {
			// The latest note stays on the version (it is kept, not cleared), so it is labelled as
			// the last one rather than as a request still open.
			lines.push(
				__("Last review note, from {0}: {1}", [who(frm.doc.reviewer), kb_escape(frm.doc.review_note)])
			);
			act = true;
		}
		// WI-080 PR 5: why Submit for Review is not offered (publish.version_onload sends the same
		// workflow.submit_problems the button is judged by). Every draft open when the article kind
		// arrived has none, and without this the button would just be missing.
		const submit_blockers = kb.submit_blockers || [];
		if (submit_blockers.length) {
			lines.push(
				__("Before it can be submitted for review: {0}.", [submit_blockers.map(kb_escape).join("; ")])
			);
			act = true;
		}
		// 2026-12-09: the rule the Publish button follows, said where the button is.
		if ((kb.actions || []).includes("publish_draft")) {
			lines.push(
				__(
					"You are a KB Approver and you created this draft (or asked an AI to draft it), so you can publish it yourself with Publish; you are recorded as its approver. Submit for Review, under Actions, asks another KB Approver to read it first."
				)
			);
		}
		if (lines.length) {
			// Orange when there is something to act on (a note, a blocker); the revision and Publish
			// lines are information, and blue.
			frm.set_intro(lines.join("<br>"), act ? "orange" : "blue");
		} else {
			frm.set_intro();
		}
	} else if (state === "In Review") {
		let text = __("In review, submitted by {0}. A KB Approver who did not write it approves it.", [
			who(frm.doc.submitted_by),
		]);
		if (blockers.length) {
			text +=
				"<br>" +
				__("You cannot approve it: {0}.", [blockers.map(kb_escape).join("; ")]);
		}
		frm.set_intro(text, blockers.length ? "orange" : "blue");
	} else if (state === "Published") {
		frm.set_intro(
			__("Published as {0}, version {1}, approved by {2}.", [
				kb_escape(frm.doc.article || ""),
				kb_escape(String(frm.doc.version_number || "")),
				who(frm.doc.approved_by),
			]),
			"green"
		);
	} else if (state === "Superseded") {
		frm.set_intro(__("Superseded: a newer version of {0} is live. Kept as history.", [kb_escape(frm.doc.article || "")]), "gray");
	} else if (state === "Discarded") {
		frm.set_intro(__("Discarded. Kept as history; it cannot be edited again."), "gray");
	} else {
		frm.set_intro();
	}
}

function kb_diff_html(out) {
	const parts = [];
	if (!out.article) {
		parts.push(`<p class="text-muted">${kb_escape(__("This is a first version, so all of it is new."))}</p>`);
	}
	const fields = out.fields || [];
	if (fields.length) {
		parts.push(
			`<table class="table table-bordered"><thead><tr><th>${kb_escape(__("Field"))}</th><th>${kb_escape(
				__("Published")
			)}</th><th>${kb_escape(__("This version"))}</th></tr></thead><tbody>`
		);
		for (const f of fields) {
			parts.push(
				`<tr><td>${kb_escape(__(f.label))}</td><td>${kb_escape(f.before)}</td><td>${kb_escape(f.after)}</td></tr>`
			);
		}
		parts.push("</tbody></table>");
	}
	if (out.change_note) {
		parts.push(`<p><b>${kb_escape(__("Change note"))}:</b> ${kb_escape(out.change_note)}</p>`);
	}
	const lines = out.body || [];
	if (!lines.length) {
		parts.push(`<p class="text-muted">${kb_escape(__("The text is unchanged."))}</p>`);
	} else {
		const rows = lines.map((line) => {
			let style = "";
			if (line.startsWith("+")) style = "background: var(--bg-green, #e6f4ea);";
			else if (line.startsWith("-")) style = "background: var(--bg-red, #fdecea);";
			else if (line.startsWith("@@")) style = "color: var(--text-muted, #6c757d);";
			return `<div style="${style}">${kb_escape(line) || "&nbsp;"}</div>`;
		});
		parts.push(
			`<div style="white-space: pre-wrap; word-break: break-word; font-family: var(--font-family-monospace, monospace); font-size: 0.85em;">${rows.join(
				""
			)}</div>`
		);
	}
	return parts.join("");
}

// ------------------------------------------------------------------ helpers

function kb_call(method, args, freeze_message, type) {
	// Server refusals arrive as a frappe.throw: Frappe shows its message (one sentence naming
	// every broken rule) and the promise never resolves, so nothing after it runs.
	return frappe.call({
		method: KB_METHOD + method,
		type: type || "POST",
		args,
		freeze: true,
		freeze_message,
	});
}

function kb_escape(value) {
	return frappe.utils.escape_html(value == null ? "" : String(value));
}

function kb_hide_comment_box(frm) {
	const $box = frm.footer && frm.footer.wrapper && frm.footer.wrapper.find(".comment-box");
	if ($box && $box.length) $box.toggle(false);
}

function kb_hide_native_discard(frm) {
	// v16 rebuilds the menu before every "refresh" event (form.js:623-630: refresh_header, then the
	// trigger), so removing it here removes it every time. Exact label only, and never a
	// user-action row: add_custom_button copies Actions > Discard into the menu for small screens.
	const $menu = frm.page && frm.page.menu;
	if (!$menu || !$menu.find) return;
	const label = __("Discard");
	$menu.find(".menu-item-label").each(function () {
		if ($(this).text().trim() === label) $(this).closest("li").not(".user-action").remove();
	});
}
