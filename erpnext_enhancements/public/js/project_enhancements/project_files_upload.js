/**
 * @file Add Project Files: the button on the Project form's Details tab (v1.885.0).
 * @description
 * The operations manager, 2026-12-08: "On the Projects Details tab, I'd like a button added that says
 * 'Add Project Files' to make uploading project files and photos easier", with the original upload
 * going to Google Drive and ERPNext linking to it, so a file exists once and shows once.
 *
 * The button (custom_btn_add_project_files) opens a dialog built for a phone held in one hand:
 *  - **Take photo** and **Record video** open the camera (`capture="environment"`); shown on a touch
 *    screen only, where they mean something.
 *  - **Choose files** takes several at once, from the photo library or the device's files. A
 *    desktop can also drop files on the dialog.
 *  - **Drive folder**: Automatic (photos and videos to Project Management › Pictures, everything else
 *    to the project folder), or any folder of the project's standard tree.
 *  - Each file gets a row with its size, a progress bar and what happened to it: saved to Google
 *    Drive, or kept in ERPNext for now (Drive did not answer; it moves by itself), or why it failed,
 *    with Retry.
 *
 * Each file goes, one at a time, to Frappe's own `/api/method/upload_file` with `method` set to
 * google_drive/project_files.receive_project_file, in chunks of `frappe.boot.file_chunk_size` (25 MB
 * unless the site says otherwise), exactly as Frappe's own uploader sends them, except that it never
 * asks for `optimize`: Frappe's uploader shrinks every photo over 200 KB to 1024x768, and a project
 * photo belongs in Drive at full size. upload_file checks write permission on the Project, puts the
 * chunks back together and hands the bytes to receive_project_file, which puts them in Drive and
 * returns the link-only File it made. That File is added to the form's Attachments straight away.
 *
 * Camera shots from an iPhone are all called "image.jpg"; they are renamed "Photo <date time>.jpg"
 * here, and the server still numbers any name the project already has ("image (2).jpg"), because
 * Frappe's sidebar shows one row per file name.
 *
 * Each row gets one `upload_key` when it is added, sent with every chunk and kept when the person
 * presses Retry. A failure shown here may have succeeded on the server (a gateway timeout, an answer
 * lost on a phone's connection), and the server answers a key it has seen with the file it already
 * saved instead of adding it twice.
 *
 * Nothing here writes to frm.doc, so opening the form, pressing the button and uploading never make
 * it "Not Saved"; nothing touches window.history either. Closing the dialog mid-upload is allowed:
 * the uploads carry on and land in Attachments when done.
 *
 * Self-contained (no bundle export), so it cannot meet a stale bundle in a tab open across a deploy.
 * The pure parts are on window.erpnext_enhancements_project_files for
 * scripts/test_project_files_upload.mjs.
 *
 * Loaded via hooks.py `doctype_js` for Project.
 */

(function () {
	const UPLOAD_METHOD = "erpnext_enhancements.google_drive.project_files.receive_project_file";
	const CONTEXT_METHOD = "erpnext_enhancements.google_drive.project_files.get_upload_context";
	const BUTTON = "custom_btn_add_project_files";
	const NOTE = "custom_project_files_note";
	const DEFAULT_CHUNK = 25 * 1024 * 1024;
	const AUTO = "auto"; // project_files.AUTO_TARGET
	const PICTURES_LABEL = "Project Management › Pictures";
	// iOS names every camera capture this; Android and the photo library give real names.
	const GENERIC_CAMERA_NAME = /^image\.([a-z0-9]{2,5})$/i;
	const VIDEO_EXT = /^(mov|mp4|m4v|3gp|webm)$/i;

	const t = (text, args) => (typeof __ === "function" ? __(text, args) : fill(text, args));

	function fill(text, args) {
		return String(text).replace(/\{(\d+)\}/g, (match, i) => (args && args[i] != null ? args[i] : match));
	}

	function esc(value) {
		const text = String(value == null ? "" : value);
		if (typeof frappe !== "undefined" && frappe.utils && frappe.utils.escape_html) {
			return frappe.utils.escape_html(text);
		}
		return text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
	}

	// ------------------------------------------------------------------ pure helpers

	function format_size(bytes) {
		const n = Number(bytes) || 0;
		if (n < 1024) return `${n} B`;
		if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
		if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
		return `${(n / (1024 * 1024 * 1024)).toFixed(2)} GB`;
	}

	function pad(n) {
		return String(n).padStart(2, "0");
	}

	/** The name a file is sent under: a generic camera name becomes "Photo/Video <date time>.<ext>". */
	function upload_name(name, when) {
		const raw = String(name || "").trim() || "file";
		const match = GENERIC_CAMERA_NAME.exec(raw);
		if (!match) return raw;
		const at = when && typeof when.getFullYear === "function" ? when : new Date();
		const stamp =
			`${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())} ` +
			`${pad(at.getHours())}.${pad(at.getMinutes())}.${pad(at.getSeconds())}`;
		const kind = VIDEO_EXT.test(match[1]) ? "Video" : "Photo";
		return `${kind} ${stamp}.${match[1].toLowerCase()}`;
	}

	/** The byte ranges a file is sent in, as Frappe's own uploader cuts them (at least one, even empty). */
	function chunk_plan(size, chunk) {
		const total = Math.max(0, Number(size) || 0);
		const step = Math.max(1, Number(chunk) || DEFAULT_CHUNK);
		const count = Math.max(1, Math.ceil(total / step));
		const parts = [];
		for (let index = 0; index < count; index += 1) {
			const offset = index * step;
			parts.push({ index, offset, end: Math.min(total, offset + step) });
		}
		return parts;
	}

	function too_large(size, max) {
		return Boolean(max) && Number(size) > Number(max);
	}

	/** What a row says when its file is over the limit. Whether a file put straight into the Drive
	 * folder shows here by itself depends on the hourly sync ("Enable Attachment Sync"). */
	function too_large_message(max, shadow_sync) {
		const size = format_size(max);
		return shadow_sync
			? t("Larger than {0}. Put it in the project's Drive folder instead (View > Open Drive Folder); it shows here within the hour.", [size])
			: t("Larger than {0}. Put it in the project's Drive folder instead (View > Open Drive Folder). It will not show here by itself: Attachment Sync is off.", [size]);
	}

	/** One key per file, kept across Retry: 16 to 64 of A-Z a-z 0-9 _ -, as the server requires. */
	function make_key() {
		const cryptoApi = typeof crypto !== "undefined" ? crypto : null;
		if (cryptoApi && typeof cryptoApi.randomUUID === "function") return cryptoApi.randomUUID();
		let key = Date.now().toString(36);
		while (key.length < 32) key += Math.random().toString(36).slice(2);
		return key.slice(0, 32);
	}

	/** The person-readable reason out of a failed Frappe response (the text of the HTTP body). */
	function server_message(text, status) {
		let body = null;
		try {
			body = JSON.parse(text || "");
		} catch (e) {
			body = null;
		}
		const plain = (html) => String(html || "").replace(/<[^>]*>/g, "").trim();
		if (body && body._server_messages) {
			try {
				const messages = JSON.parse(body._server_messages)
					.map((m) => {
						try {
							const parsed = JSON.parse(m);
							return plain(parsed.message || parsed);
						} catch (e) {
							return plain(m);
						}
					})
					.filter(Boolean);
				if (messages.length) return messages.join(" ");
			} catch (e) {
				// fall through to the generic answers
			}
		}
		if (body && body.exception) {
			const tail = String(body.exception).split(":").slice(1).join(":").trim();
			if (tail) return plain(tail);
		}
		if (status === 403) return t("You are not allowed to add files to this project.");
		if (status === 413) return t("This file is too large for the server.");
		if (!status) return t("No connection. Check the signal and press Retry.");
		return t("The upload failed ({0}). Press Retry.", [status]);
	}

	/** Where Automatic sends this file, for the row's caption. */
	function automatic_folder(name) {
		const ext = String(name || "").toLowerCase().split(".").pop();
		const media = /^(jpe?g|png|gif|webp|heic|heif|bmp|tiff?|mov|mp4|m4v|3gp|webm|avi|mkv)$/.test(ext);
		return media ? PICTURES_LABEL : t("Project folder");
	}

	/** The line under the button, from what the loaded form already knows (no request). */
	function note_html(doc) {
		if (!doc || doc.__islocal) return "";
		if (doc.custom_drive_folder_missing) {
			return (
				`<div class="ee-pf-note ee-pf-note-warn">` +
				esc(
					t(
						"This project's Google Drive folder is missing. Files you add are kept in ERPNext until a System Manager relinks the folder in Drive Link Manager; then they move to Drive by themselves."
					)
				) +
				`</div>`
			);
		}
		const where = doc.custom_drive_folder_id
			? t("Files go to this project's Google Drive folder (photos and videos to {0}) and show under Attachments.", [
					PICTURES_LABEL,
			  ])
			: t("Files go to this project's Google Drive folder, which the first upload creates, and show under Attachments.");
		return `<div class="ee-pf-note">${esc(where)}</div>`;
	}

	/** The dialog's closing line, from each row's outcome. */
	function summary(rows) {
		const count = (state) => rows.filter((row) => row.state === state).length;
		const parts = [];
		const drive = count("drive");
		const held = count("erpnext");
		const failed = count("failed") + count("too_large");
		if (drive) parts.push(t("{0} saved to Google Drive", [drive]));
		if (held) parts.push(t("{0} kept in ERPNext for now, moving to Drive by itself", [held]));
		if (failed) parts.push(t("{0} not added", [failed]));
		return parts.join(" · ");
	}

	const helpers = {
		format_size,
		upload_name,
		chunk_plan,
		too_large,
		too_large_message,
		make_key,
		server_message,
		automatic_folder,
		note_html,
		summary,
		UPLOAD_METHOD,
		CONTEXT_METHOD,
	};
	if (typeof window !== "undefined") window.erpnext_enhancements_project_files = helpers;

	// ------------------------------------------------------------------ the form

	function draw_note(frm) {
		const field = frm.fields_dict && frm.fields_dict[NOTE];
		const can_add = !frm.is_new() && frm.has_perm && frm.has_perm("write");
		if (frm.toggle_display) {
			frm.toggle_display(BUTTON, Boolean(can_add));
			frm.toggle_display(NOTE, Boolean(can_add));
		}
		if (field && field.$wrapper) field.$wrapper.html(can_add ? note_html(frm.doc) : "");
	}

	function add_styles() {
		if (document.getElementById("ee-project-files-style")) return;
		const style = document.createElement("style");
		style.id = "ee-project-files-style";
		style.textContent = `
			.ee-pf-note { color: var(--text-muted); font-size: var(--text-sm); margin-top: 4px; }
			.ee-pf-note-warn { color: var(--orange-600, #c2410c); }
			.ee-pf-pick { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }
			.ee-pf-pick .btn { flex: 1 1 140px; min-height: 48px; font-size: var(--text-base); }
			.ee-pf-pick input[type=file] { display: none; }
			.ee-pf-drop { border: 1px dashed var(--border-color); border-radius: var(--border-radius-md, 8px);
				padding: 10px; text-align: center; color: var(--text-muted); font-size: var(--text-sm); }
			.ee-pf-drop.ee-pf-over { border-color: var(--primary); color: var(--text-color); }
			.ee-pf-list { margin-top: 8px; }
			.ee-pf-row { display: grid; grid-template-columns: 1fr auto; gap: 2px 8px; padding: 8px 0;
				border-bottom: 1px solid var(--border-color); }
			.ee-pf-name { font-weight: 500; overflow-wrap: anywhere; }
			.ee-pf-meta, .ee-pf-status { color: var(--text-muted); font-size: var(--text-sm); grid-column: 1; }
			.ee-pf-status.ee-pf-ok { color: var(--green-600, #15803d); }
			.ee-pf-status.ee-pf-held { color: var(--orange-600, #c2410c); }
			.ee-pf-status.ee-pf-bad { color: var(--red-600, #dc2626); }
			.ee-pf-act { grid-row: 1 / span 3; grid-column: 2; align-self: center; display: flex; gap: 6px; }
			.ee-pf-act .btn { min-height: 40px; min-width: 44px; }
			.ee-pf-bar { grid-column: 1 / -1; height: 4px; background: var(--control-bg); border-radius: 2px; overflow: hidden; }
			.ee-pf-bar > span { display: block; height: 100%; width: 0; background: var(--primary); transition: width .2s; }
			.ee-pf-done { margin-top: 8px; font-size: var(--text-sm); }
		`;
		document.head.appendChild(style);
	}

	function is_touch() {
		try {
			return Boolean(window.matchMedia && window.matchMedia("(pointer: coarse)").matches);
		} catch (e) {
			return false;
		}
	}

	function open_dialog(frm) {
		if (frm.is_new()) {
			frappe.msgprint(t("Save the project first, then add its files."));
			return;
		}
		const project = frm.doc.name;
		frappe
			.call({ method: CONTEXT_METHOD, type: "GET", args: { project } })
			.then((r) => {
				const ctx = (r && r.message) || {};
				if (!ctx.can_upload) {
					frappe.msgprint(t("You are not allowed to add files to this project."));
					return;
				}
				build_dialog(frm, project, ctx);
			});
	}

	function build_dialog(frm, project, ctx) {
		add_styles();
		const rows = [];
		let busy = false;
		let sequence = 0;
		const targets = (ctx.targets || []).map((choice) => ({ label: choice.label, value: choice.value }));

		const dialog = new frappe.ui.Dialog({
			title: t("Add Project Files"),
			fields: [
				{ fieldtype: "HTML", fieldname: "picker" },
				{
					fieldtype: "Select",
					fieldname: "target",
					label: t("Drive folder"),
					options: targets.length ? targets : [{ label: t("Automatic"), value: AUTO }],
					default: AUTO,
					description: t("Automatic: photos and videos to {0}, everything else to the project folder.", [PICTURES_LABEL]),
				},
				{ fieldtype: "HTML", fieldname: "queue" },
			],
			primary_action_label: t("Upload"),
			primary_action: () => start(),
		});

		const touch = is_touch();
		const pick = $(`
			<div>
				<div class="ee-pf-pick">
					${
						touch
							? `<button type="button" class="btn btn-default" data-pick="photo">${esc(t("Take photo"))}</button>
					<button type="button" class="btn btn-default" data-pick="video">${esc(t("Record video"))}</button>`
							: ""
					}
					<button type="button" class="btn btn-default" data-pick="files">${esc(t("Choose files"))}</button>
					<input type="file" data-input="photo" accept="image/*" capture="environment">
					<input type="file" data-input="video" accept="video/*" capture="environment">
					<input type="file" data-input="files" multiple>
				</div>
				${touch ? "" : `<div class="ee-pf-drop">${esc(t("or drop files here"))}</div>`}
				${
					ctx.drive_configured
						? ""
						: `<div class="ee-pf-note ee-pf-note-warn">${esc(
								t("Google Drive is not set up on this site, so files are kept in ERPNext until it is.")
						  )}</div>`
				}
				${
					ctx.folder_missing
						? `<div class="ee-pf-note ee-pf-note-warn">${esc(
								t("This project's Drive folder is missing: files are kept in ERPNext until it is relinked.")
						  )}</div>`
						: ""
				}
				${
					ctx.pending
						? `<div class="ee-pf-note">${esc(
								t("{0} file(s) on this project are waiting to move to Drive.", [ctx.pending])
						  )}</div>`
						: ""
				}
			</div>`);
		dialog.fields_dict.picker.$wrapper.empty().append(pick);
		const list = $(`<div class="ee-pf-list"></div><div class="ee-pf-done"></div>`);
		dialog.fields_dict.queue.$wrapper.empty().append(list);

		pick.on("click", "[data-pick]", (event) => {
			event.preventDefault();
			pick.find(`[data-input="${$(event.currentTarget).attr("data-pick")}"]`).trigger("click");
		});
		pick.on("change", "input[type=file]", (event) => {
			add_files(event.target.files);
			event.target.value = ""; // the same photo can be picked again after a Remove
		});
		const body = dialog.$wrapper.find(".modal-body");
		body.on("dragover", (event) => {
			event.preventDefault();
			pick.find(".ee-pf-drop").addClass("ee-pf-over");
		});
		body.on("dragleave drop", () => pick.find(".ee-pf-drop").removeClass("ee-pf-over"));
		body.on("drop", (event) => {
			event.preventDefault();
			const data = event.originalEvent && event.originalEvent.dataTransfer;
			if (data && data.files) add_files(data.files);
		});
		list.on("click", "[data-act]", (event) => {
			event.preventDefault();
			const id = Number($(event.currentTarget).closest("[data-row]").attr("data-row"));
			const row = rows.find((r) => r.id === id);
			if (!row) return;
			const act = $(event.currentTarget).attr("data-act");
			if (act === "remove" && !busy && row.state === "waiting") {
				rows.splice(rows.indexOf(row), 1);
			} else if (act === "retry" && row.state === "failed") {
				row.state = "waiting";
				row.message = "";
				row.sent = 0;
			}
			draw();
		});
		dialog.$wrapper.on("hide.bs.modal", () => {
			if (busy) frappe.show_alert({ message: t("Uploads carry on; they appear under Attachments when done."), indicator: "blue" });
		});

		function add_files(files) {
			const now = new Date();
			Array.from(files || []).forEach((file) => {
				sequence += 1;
				const row = { id: sequence, file, name: upload_name(file.name, now), size: file.size, sent: 0, state: "waiting", message: "", key: make_key() };
				if (too_large(file.size, ctx.max_file_size)) {
					row.state = "too_large";
					row.message = too_large_message(ctx.max_file_size, ctx.shadow_sync);
				}
				rows.push(row);
			});
			draw();
		}

		function status_of(row) {
			const target = dialog.get_value("target") || AUTO;
			switch (row.state) {
				case "waiting":
					return { text: target === AUTO ? t("Ready, to {0}", [automatic_folder(row.name)]) : t("Ready"), cls: "" };
				case "sending":
					return { text: t("Uploading {0}%", [row.size ? Math.min(99, Math.floor((row.sent / row.size) * 100)) : 0]), cls: "" };
				case "drive":
					return { text: row.message || t("Saved to Google Drive."), cls: "ee-pf-ok" };
				case "erpnext":
					return { text: row.message, cls: "ee-pf-held" };
				default:
					return { text: row.message, cls: "ee-pf-bad" };
			}
		}

		function actions_of(row) {
			if (row.state === "waiting" && !busy) return `<button type="button" class="btn btn-xs btn-default" data-act="remove" title="${esc(t("Remove"))}">✕</button>`;
			if (row.state === "failed") return `<button type="button" class="btn btn-xs btn-default" data-act="retry">${esc(t("Retry"))}</button>`;
			if ((row.state === "drive" || row.state === "erpnext") && row.file_url) {
				return `<a class="btn btn-xs btn-default" href="${esc(row.file_url)}" target="_blank" rel="noopener noreferrer">${esc(t("Open"))}</a>`;
			}
			return "";
		}

		function draw() {
			const html = rows
				.map((row) => {
					const status = status_of(row);
					const pct = row.state === "drive" || row.state === "erpnext" ? 100 : row.size ? Math.floor((row.sent / row.size) * 100) : 0;
					return `<div class="ee-pf-row" data-row="${row.id}">
						<div class="ee-pf-name">${esc(row.name)}</div>
						<div class="ee-pf-meta">${esc(format_size(row.size))}</div>
						<div class="ee-pf-status ${status.cls}">${esc(status.text)}</div>
						<div class="ee-pf-act">${actions_of(row)}</div>
						${row.state === "sending" ? `<div class="ee-pf-bar"><span style="width:${pct}%"></span></div>` : ""}
					</div>`;
				})
				.join("");
			list.filter(".ee-pf-list").html(html);
			const waiting = rows.filter((row) => row.state === "waiting").length;
			const done = rows.some((row) => ["drive", "erpnext", "failed", "too_large"].includes(row.state));
			list.filter(".ee-pf-done").text(!busy && done ? summary(rows) : "");
			// The label only: set_primary_action would re-bind the click on every progress event.
			const button = dialog.get_primary_btn();
			const label = waiting ? t("Upload {0}", [waiting]) : t("Upload");
			if (typeof dialog.set_btn_label === "function") dialog.set_btn_label(button, label);
			else button.text(label);
			const off = busy || !waiting;
			button.prop("disabled", off).toggleClass("disabled", off);
		}

		async function start() {
			// One run at a time: a double tap on Upload must not send every file twice.
			if (busy) return;
			const queue = rows.filter((row) => row.state === "waiting");
			if (!queue.length) return;
			busy = true;
			draw();
			const target = dialog.get_value("target") || AUTO;
			for (const row of queue) {
				row.state = "sending";
				draw();
				try {
					const result = await send_file(project, row, target, () => draw());
					if (!result || !result.name) throw new Error(t("The server did not confirm the file. Press Retry."));
					row.state = result.stored === "drive" ? "drive" : "erpnext";
					row.message = result.message || "";
					row.file_url = result.file_url;
					show_in_sidebar(frm, project, result);
				} catch (error) {
					row.state = "failed";
					row.message = (error && error.message) || t("The upload failed. Press Retry.");
				}
				draw();
			}
			busy = false;
			draw();
			if (frm.doc && frm.doc.name === project && frm.sidebar && typeof frm.sidebar.reload_docinfo === "function") {
				frm.sidebar.reload_docinfo();
			}
		}

		dialog.show();
		draw();
	}

	function send_file(project, row, target, on_progress) {
		const chunk = (frappe.boot && frappe.boot.file_chunk_size) || DEFAULT_CHUNK;
		const plan = chunk_plan(row.file.size, chunk);
		let result = null;
		return plan
			.reduce(
				(previous, part) =>
					previous.then(() =>
						post_part(project, row, part, plan.length, target, on_progress).then((message) => {
							result = message;
						})
					),
				Promise.resolve()
			)
			.then(() => result);
	}

	function post_part(project, row, part, total_parts, target, on_progress) {
		return new Promise((resolve, reject) => {
			const xhr = new XMLHttpRequest();
			xhr.upload.addEventListener("progress", (event) => {
				if (!event.lengthComputable) return;
				row.sent = Math.min(row.size, part.offset + event.loaded);
				on_progress();
			});
			xhr.addEventListener("load", () => {
				if (xhr.status === 200) {
					let body = {};
					try {
						body = JSON.parse(xhr.responseText || "{}");
					} catch (e) {
						body = {};
					}
					resolve(body.message || null);
				} else {
					reject(new Error(server_message(xhr.responseText, xhr.status)));
				}
			});
			xhr.addEventListener("error", () => reject(new Error(server_message("", 0))));
			xhr.open("POST", "/api/method/upload_file", true);
			xhr.setRequestHeader("Accept", "application/json");
			xhr.setRequestHeader("X-Frappe-CSRF-Token", frappe.csrf_token);
			const form = new FormData();
			form.append("file", row.file.slice(part.offset, part.end), row.name);
			form.append("is_private", 1);
			form.append("folder", "Home/Attachments");
			form.append("total_file_size", row.file.size);
			if (total_parts > 1) {
				form.append("chunk_index", part.index);
				form.append("total_chunk_count", total_parts);
				form.append("chunk_byte_offset", part.offset);
			}
			form.append("doctype", "Project");
			form.append("docname", project);
			form.append("method", UPLOAD_METHOD);
			form.append("target", target);
			form.append("upload_key", row.key);
			xhr.send(form);
		});
	}

	function show_in_sidebar(frm, project, file) {
		// Only while the same project is still the one on screen; a person may have moved on.
		if (!frm.doc || frm.doc.name !== project || !frm.attachments) return;
		if (typeof frm.attachments.update_attachment === "function") {
			frm.attachments.update_attachment({
				name: file.name,
				file_name: file.file_name,
				file_url: file.file_url,
				is_private: 1,
			});
		}
	}

	frappe.ui.form.on("Project", {
		refresh(frm) {
			draw_note(frm);
		},
		[BUTTON](frm) {
			open_dialog(frm);
		},
	});
})();
