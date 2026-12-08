#!/usr/bin/env node
/**
 * v1.883.0: Google Drive files preview in the form sidebar's attachment pane
 * (public/js/global_enhancements/drive_attachment_preview.js).
 *
 * A File whose file_url is a Drive link (every hourly shadow, every Add Project Files upload) was
 * drawn by frappe 16.61 as an <img> of a Drive web page, a broken picture, because get_preview_type
 * goes by the file NAME. The wrapper hands the pane Drive's own /preview address with a file_type of
 * "pdf", which is what makes 16.61 draw an iframe. Runs the real file in a vm over a stub
 * Attachments class whose show_attachment_preview is 16.61's get_preview_type plus a record of what
 * it was given, and holds:
 *
 *  - the address rewrite: Drive file links in their three shapes and Google Docs, Sheets, Slides and
 *    Drawings go to /preview; a folder, a local file, a look-alike host or a Drive address inside
 *    another site's query string does not;
 *  - the wrapper: a Drive link is drawn as an iframe of /preview, under its own name, from a COPY
 *    (the File in docinfo keeps its file_type); anything else reaches 16.61 exactly as it came; a
 *    second evaluation does not wrap twice; no frappe or no Attachments is left alone;
 *  - the bundle imports it after attachment_preview_nav.js, so it wraps that module's wrapper.
 *
 * Every id here is invented.
 *
 * Run: node scripts/test_drive_attachment_preview.mjs
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const APP = path.join(HERE, "..", "erpnext_enhancements");
const SCRIPT = path.join(APP, "public", "js", "global_enhancements", "drive_attachment_preview.js");
const BUNDLE = path.join(APP, "public", "js", "erpnext_enhancements.bundle.js");
const SOURCE = fs.readFileSync(SCRIPT, "utf8");

let passed = 0;
function check(label, fn) {
	try {
		fn();
		passed += 1;
	} catch (e) {
		console.error(`FAIL ${label}`);
		throw e;
	}
}

// frappe 16.61 frappe/public/js/frappe/form/sidebar/attachments.js get_preview_type, verbatim.
function get_preview_type(attachment, file_url) {
	let file_type = (attachment.file_type || "").toLowerCase();
	let file_name = (attachment.file_name || file_url || "").split("?")[0].toLowerCase();
	let image_extensions = ["jpg", "jpeg", "png", "gif", "webp", "svg", "avif", "bmp", "ico"];
	let extension = file_name.includes(".") ? file_name.split(".").pop() : "";
	if (file_type.includes("pdf") || extension === "pdf") return "pdf";
	if (extension === "csv") return "csv";
	if (file_type.includes("image") || image_extensions.includes(file_type) || image_extensions.includes(extension)) {
		return "image";
	}
	return "unsupported";
}

function load({ frappe_present = true, attachments_present = true } = {}) {
	const shown = [];
	class Attachments {
		show_attachment_preview(attachment, file_url) {
			shown.push({ self: this, attachment, file_url, type: get_preview_type(attachment, file_url) });
			return "drawn";
		}
	}
	const frappe = { ui: { form: attachments_present ? { Attachments } : {} } };
	const context = vm.createContext(frappe_present ? { frappe } : {});
	vm.runInContext(SOURCE, context, { filename: SCRIPT });
	const again = () => vm.runInContext(SOURCE, context, { filename: SCRIPT });
	return { Attachments, shown, again };
}

const { Attachments } = load();
const url = Attachments.drive_preview_url;

check("Drive file links in every shape go to /preview", () => {
	assert.equal(url("https://drive.google.com/file/d/AbC_d-1/view?usp=drivesdk"), "https://drive.google.com/file/d/AbC_d-1/preview");
	assert.equal(url("https://drive.google.com/file/d/AbC_d-1/view"), "https://drive.google.com/file/d/AbC_d-1/preview");
	assert.equal(url("https://drive.google.com/file/d/AbC_d-1"), "https://drive.google.com/file/d/AbC_d-1/preview");
	assert.equal(url("https://drive.google.com/open?id=AbC_d-1"), "https://drive.google.com/file/d/AbC_d-1/preview");
	assert.equal(url("https://drive.google.com/uc?export=download&id=AbC_d-1"), "https://drive.google.com/file/d/AbC_d-1/preview");
	assert.equal(url("  https://drive.google.com/file/d/AbC_d-1/view  "), "https://drive.google.com/file/d/AbC_d-1/preview");
});

check("Google Docs, Sheets, Slides and Drawings go to their own /preview", () => {
	assert.equal(url("https://docs.google.com/document/d/Doc1/edit?usp=drivesdk"), "https://docs.google.com/document/d/Doc1/preview");
	assert.equal(url("https://docs.google.com/spreadsheets/d/Sheet1/edit#gid=0"), "https://docs.google.com/spreadsheets/d/Sheet1/preview");
	assert.equal(url("https://docs.google.com/presentation/d/Deck1/edit"), "https://docs.google.com/presentation/d/Deck1/preview");
	assert.equal(url("https://docs.google.com/drawings/d/Draw1/edit"), "https://docs.google.com/drawings/d/Draw1/preview");
});

check("folders, local files, look-alikes and embedded addresses are not rewritten", () => {
	for (const other of [
		"https://drive.google.com/drive/folders/Folder1",
		"/private/files/pump.jpg",
		"/files/plan.pdf",
		"http://drive.google.com/file/d/AbC/view",
		"https://drive.google.com.evil.example/file/d/AbC/view",
		"https://evil.example/?next=https://drive.google.com/file/d/AbC/view",
		"https://docs.google.com/forms/d/Form1/viewform",
		"",
		null,
		undefined,
	]) {
		assert.equal(url(other), null, String(other));
	}
});

check("a Drive photo is drawn as an iframe of /preview under its own name, from a copy", () => {
	const { Attachments: A, shown } = load();
	const pane = new A();
	const file = {
		name: "file-1",
		file_name: "Photo 2026-12-08 09.05.03.jpg",
		file_url: "https://drive.google.com/file/d/AbC/view",
		file_type: "JPG",
		is_private: 1,
	};
	assert.equal(get_preview_type(file, file.file_url), "image", "16.61 alone draws it as a (broken) <img>");
	assert.equal(pane.show_attachment_preview(file, file.file_url), "drawn");
	assert.equal(shown.length, 1);
	assert.equal(shown[0].self, pane, "this is passed through");
	assert.equal(shown[0].type, "pdf", "an iframe");
	assert.equal(shown[0].file_url, "https://drive.google.com/file/d/AbC/preview");
	assert.equal(shown[0].attachment.name, "file-1", "attachment_preview_nav finds the current file by name");
	assert.equal(shown[0].attachment.file_name, file.file_name, "the pane's title is the file's name");
	assert.notEqual(shown[0].attachment, file, "a copy");
	assert.equal(file.file_type, "JPG", "the File in docinfo keeps its own type");
});

check("the address is read from the File when the caller passes none", () => {
	const { Attachments: A, shown } = load();
	new A().show_attachment_preview({ name: "f", file_name: "Bid.xlsx", file_url: "https://docs.google.com/spreadsheets/d/S1/edit" });
	assert.equal(shown[0].file_url, "https://docs.google.com/spreadsheets/d/S1/preview");
	assert.equal(shown[0].type, "pdf");
});

check("anything else reaches 16.61 exactly as it came", () => {
	const { Attachments: A, shown } = load();
	const local = { name: "f2", file_name: "pump.jpg", file_url: "/private/files/pump.jpg" };
	new A().show_attachment_preview(local, local.file_url);
	assert.equal(shown[0].attachment, local, "the same object");
	assert.equal(shown[0].file_url, "/private/files/pump.jpg");
	assert.equal(shown[0].type, "image");
	const folder = { name: "f3", file_name: "Build (folder)", file_url: "https://drive.google.com/drive/folders/F1" };
	new A().show_attachment_preview(folder, folder.file_url);
	assert.equal(shown[1].attachment, folder);
	assert.equal(shown[1].type, "unsupported", "a folder keeps 16.61's Open button");
});

check("a second evaluation does not wrap twice", () => {
	const { Attachments: A, shown, again } = load();
	const wrapped = A.prototype.show_attachment_preview;
	again();
	assert.equal(A.prototype.show_attachment_preview, wrapped, "the marker stops a second wrapper");
	new A().show_attachment_preview({ name: "f", file_name: "a.pdf", file_url: "https://drive.google.com/file/d/X/view" });
	assert.equal(shown.length, 1);
	assert.equal(shown[0].file_url, "https://drive.google.com/file/d/X/preview");
});

check("no frappe, or no Attachments, is left alone", () => {
	assert.doesNotThrow(() => load({ frappe_present: false }));
	assert.doesNotThrow(() => load({ attachments_present: false }));
});

check("the bundle imports it after attachment_preview_nav.js", () => {
	const bundle = fs.readFileSync(BUNDLE, "utf8");
	const nav = bundle.indexOf('import "./global_enhancements/attachment_preview_nav.js";');
	const drive = bundle.indexOf('import "./global_enhancements/drive_attachment_preview.js";');
	assert.ok(nav >= 0, "attachment_preview_nav is imported");
	assert.ok(drive > nav, "and this one after it, so it wraps that wrapper");
});

console.log(`ok - ${passed} checks (drive_attachment_preview.js)`);
