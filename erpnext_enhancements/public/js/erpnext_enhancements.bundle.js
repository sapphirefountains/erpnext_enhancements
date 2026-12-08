/*
 * Global desk scripts — single esbuild bundle (content-hashed filename).
 *
 * Same rationale as ee_kanban.bundle.js: raw /assets paths are served with a
 * 1-year immutable Cache-Control and carry no content hash, so an edit to any
 * of these files never reached a device that had already cached it (only
 * hard-refreshed desktops saw fixes). Bundle filenames are content-hashed via
 * assets.json, so every deploy gets a fresh URL on every device.
 *
 * Import order mirrors the old hooks.py app_include_js order. Every file is a
 * self-contained classic script (IIFE and/or explicit frappe.provide /
 * window.* assignments). The two files with top-level declarations
 * (erpnext_enhancements.js, activity_log_numbering.js) were audited
 * repo-wide: nothing outside each file references those identifiers, so
 * module-scoping them is safe.
 *
 * NOT in this bundle (deliberately):
 *   - vue.global.js and project_enhancements/lib/frappe-gantt.umd.js: vendored
 *     UMD/global builds that must define window.Vue / window.Gantt. Importing
 *     a UMD file from a bundle makes esbuild capture its exports instead of
 *     setting the global — and their content never changes, so the immutable
 *     /assets cache cannot serve them stale. They stay raw includes, listed
 *     BEFORE this bundle in hooks.py.
 *   - the Kanban patch suite: see ee_kanban.bundle.js.
 *   - doctype_js / lazy dashboard components: loaded on demand through
 *     frappe.require, which has a version-aware client-side cache.
 */
// Capture recorder (WI-079 slice 2): installs window.ee_capture. FIRST on purpose:
// it wraps fetch, XHR and console.error and listens for uncaught errors, and a
// script imported ahead of it could fail, or make a request, before it was
// watching. It is small, touches no frappe API at load beyond guarded reads,
// and every piece of it is inside try/catch. The report form it opens is a
// separate bundle (capture_panel.bundle.js), loaded only when used.
import "./capture/recorder.js";
import "./erpnext_enhancements.js";
import "./global_comments.js";
// Comments App: comments.js defines erpnext_enhancements.render_comments_app
// (it reads window.Vue only at call time, behind a guard); comments_auto.js
// mounts it on every doctype in COMMENT_APP_DOCTYPES — doctypes whose own form
// scripts call render_comments_app are deliberately excluded there.
import "./comments.js";
import "./comments_auto.js";
import "./crm_note_enhancements.js";
// Hand-off meeting booking dialog. Global rather than a doctype_js because the
// Closed-Won prompt below opens it from the Kanban board and the list view, where
// no form script is loaded; the Opportunity and Project forms use it too.
import "./crm_enhancements/handoff_meeting_dialog.js";
// Closed Won -> next-step prompt ("schedule the hand-off meeting" / "create the
// project"; global listener, works on the Opportunity form and the Kanban
// board). Server half: crm_enhancements/project_prompt.py.
import "./crm_enhancements/create_project_prompt.js";
import "./performance_fixes.js";
import "./activity_log_numbering.js";
import "./filter_help.js";
// Injects a "DocTypes" navigation section into the desk Global Search results
// page (frappe.searchdialog), so DocTypes typed into the awesomebar and opened
// with Enter stay reachable. Complements the awesomebar live-search patch in
// erpnext_enhancements.js. See the file header for the full rationale.
import "./global_enhancements/global_search_doctypes.js";
// Field help text as a hover "ⓘ" icon (gated by frappe.boot.ee_field_description_icons)
import "./global_enhancements/field_description_icons.js";
// Long values wrap to three lines instead of truncating, in child-table rows and
// on forms (gated by frappe.boot.ee_field_text_wrap). Mostly CSS — this half sets
// the body class, swaps an editable Data <input> for a <textarea>, and shows the
// remainder of a still-clipped cell on hover.
import "./global_enhancements/field_text_wrap.js";
// Form kit P2-B: phones show as (801) 555-0100 on every read surface (forms, grids, lists,
// report views, script reports) and a registered phone field normalizes what is typed into it,
// while the server stores +18015550100 (utils/normalize_hook.py). Wraps the Data formatter and
// ControlData.format_for_input/parse, failing open; installs nothing when frappe.boot has no
// sf_normalize (the disable_value_normalization kill switch). An ES module: it imports the
// rules from normalize/normalize.js, the twin tests/test_normalize.py holds to the Python.
import "./normalize/desk_display.js";
// Form kit P3.3, the report face: erpnext_enhancements.report_face.format, the one formatter
// script reports call for their phone, party, pillar, money and date columns. Global because a
// report's own .js can import nothing. Pure rules in report_face/cells.js (on the twin above and
// sf_kit's one escape, not the kit), the Desk half in report_face.js; the chip is drawn with
// inline declarations on the --sf-* tokens, so no stylesheet is added to any page.
// tests/test_report_face.py; docs/app-design-system.md, "The report face".
import "./report_face/report_face.js";
// Show the activity feed on the first tab only. Frappe renders the timeline into
// `.form-footer`, a SIBLING of the tab panes, so it follows you onto every tab and
// pushes the thing you came for off the screen. One shared script rather than a
// per-doctype hook -- see TASK-2026-00353.
import "./global_enhancements/activity_first_tab_only.js";
// Shared Google Maps loader (EEGoogleMaps). Injected first so all map scripts
// share the same single-flight `importLibrary` boot sequence.
import "./global_enhancements/google_maps_loader.js";
// Google Places autocomplete on address_line1 (erpnext_enhancements.address_
// autocomplete.attach). Global, not doctype_js["Address"], because the Address
// quick-entry dialog below is a frappe.ui.Dialog — no form script ever fires
// for it — and it opens from any doctype. Imported first so both consumers
// (that dialog and the Address form script) find the namespace.
import "./global_enhancements/address_autocomplete.js";
// Contact/Address quick-entry dialogs + in-place directory refresh (gated by
// frappe.boot.ee_contacts_ux; must be global — list/awesomebar/link-field
// create paths fire outside any doctype_js). Server: contacts_ux.py.
import "./global_enhancements/contact_address_quick_entry.js";
// v1.686.0: the record actions and directory rules the Desk form scripts share with the guided
// page's record tools (form_kit/ui/record_tools.js imports the same modules). The form scripts are
// doctype_js and cannot import, so they read erpnext_enhancements.record_actions (Open Drive
// Folder, Set Reminder, Generate Contract) and erpnext_enhancements.party_sources (the Contact and
// Address directory's sources, unified_tab_controller.js).
import * as record_actions from "./global_enhancements/record_actions.js";
import * as party_sources from "./global_enhancements/party_sources.js";
// Customer/Supplier quick-entry dialogs: account fields only, then the saved record
// opens its full form, where the Address Directory adds addresses (same toggle).
// Must load after erpnext.bundle.js, whose stock dialog it replaces — app order
// guarantees that.
import "./global_enhancements/party_quick_entry.js";
// ER-2026-520743: a new record made from a grid keeps what was typed. "Add multiple" ->
// "Create a new X" carries its search text (and adds the record to the grid); "Create a new
// Item" from a buying grid row carries the row's description, unit and price. Global because
// LinkSelector serves every grid; the buying half registers frappe.ui.form.on handlers.
import "./global_enhancements/link_selector_create.js";
import "./buying/new_item_prefill.js";
import "./telephony_client.js";
// global_enhancements
import "./global_enhancements/quill_mentions.js";
import "./global_enhancements/global_sidebar.js";
// Drops localStorage sidebar picks that point at deleted Workspace Sidebars
// (the desk trusts them blindly and never validates them)
import "./global_enhancements/sidebar_pref_heal.js";
// One-time heal (v1.574.2): reopens the desk sidebar that auto_collapse_sidebar.js hid.
// That script is deleted -- in frappe v16.50.0 the page-head toggle it clicked hides the
// MODULE sidebar (and the Help menu with it) and remembers that per browser. Nothing in
// this app may click .sidebar-toggle-btn; tests/test_frappe_16_50_desk_compat.py holds it.
import "./global_enhancements/sidebar_collapse_heal.js";
// v1.717.0: a hidden sidebar stays hidden on every page until it is shown again (the left Desk
// sidebar across tabs, the record sidebar and the Training rail on every form and page), kept in
// this browser. tests/test_sidebar_memory.py + scripts/test_sidebar_memory.js hold it.
import "./global_enhancements/sidebar_memory.js";
// v1.793.0 (the operations manager 2026-11-03, Mock C of the sidebar round): the module sidebar folds to frappe's own
// 48px icon rail beside the pinned Dock instead of hiding (one wrapped method,
// Sidebar.hides_when_collapsed), with the dock tiles' tooltip on each row, a pin, the rows this
// person uses most first, count badges on Task / Pending Confirmations / My Work, a Recent row, and
// a bottom bar on phones. After sidebar_memory.js: it reads that file's per-user copy of the
// collapse key. tests/test_sidebar_rail.py + scripts/test_sidebar_rail.js hold it.
import "./global_enhancements/sidebar_rail.js";
// erpnext_enhancements.workspace_blocks.onWorkspaceReturn: reloads a workspace's data
// blocks when you come back to it. v16's Workspace.show() returns early on the
// workspace already shown, so a return from a form re-runs no block script, and every
// dashboard kept its first answer until the tab was reloaded. Global because the blocks
// are DB-stored Custom HTML Blocks that cannot import anything; each guards the call,
// so a device holding an older bundle still draws every block.
import "./global_enhancements/workspace_block_return.js";
// window.sf_kit_ready(): the one loader for sf_kit on a Desk page (v1.645.0). The kit stays a
// page-loaded bundle; this is only the memoized frappe.require and the stand-in for a kit that
// never arrived, which seven pages used to carry a copy each.
import "./sf_kit_loader.js";
import "./global_enhancements/page_search.js"; // S4c: a "Pages" search section + Alt+Shift page shortcuts
import "./global_enhancements/desk_search.js"; // v1.795.0: the search box lists records first, grouped, with a preview
// WI-081 Phase 1: the "My Work" row and count in the desk sidebar, and the "Assigned to you"
// banner (Done / Snooze / Reassign / Reply) at the top of any record you are assigned on. Sets
// erpnext_enhancements.my_work.refresh_count, which the My Work page calls after it acts.
import "./global_enhancements/my_work.js";
import "./global_enhancements/unlink_and_delete.js";
// Generic document merge — global "Merge into…" form button + list bulk merge
// (gated by frappe.boot.ee_merge_tool). Server: document_merge.py.
import "./merge_tool/merge_tool.js";
// Sapphire Fountains Mermaid theme (window.sf_mermaid) — before its consumers
// (triton_widget.js here; process_document.js via doctype_js loads later).
import "./global_enhancements/mermaid_theme.js";
import "./global_enhancements/triton_widget.js";
// The framed Triton widget's gate (v1.802.0): on the classic widget it reads one boot key and
// returns. For a person on the framed widget it fetches triton_frame.bundle.js (never part of
// this bundle) and hands the button back to triton_widget.js if the frame cannot work. After
// triton_widget.js, because it wraps the SapphireTriton.ask that file defines.
import "./global_enhancements/triton_frame_gate.js";
// project_enhancements (task_tree_manager / column_selector / gantt_zoom are
// preloaded globally so doctype scripts and lazy dashboard tabs can use their
// erpnext_enhancements.* namespaces immediately)
// Shared export/print helpers (branding, downloads, the print window shell).
// Imported before its consumers so the namespace exists when they evaluate.
import "./export_utils.js";
import "./project_enhancements/task_tree_manager.js";
import "./project_enhancements/dashboard_components/column_selector.js";
import "./project_enhancements/dashboard_components/column_resizer.js";
import "./project_enhancements/gantt_zoom.js";
// Embeddable Gantt widget (erpnext_enhancements.gantt.mount) — the mount API is
// global; the heavy vendored DHTMLX lib + skin lazy-load on first mount (css
// via frappe.require, the lib JS via fetch + synchronous eval inside a
// window.Gantt/window.gantt save-restore bracket so the frappe-gantt global
// above is never clobbered, even transiently).
import "./gantt_widget/gantt_widget.js";
// Export/print for the Gantt (erpnext_enhancements.gantt_export) — renders its
// own vector SVG from the widget's rows rather than capturing the DHTMLX DOM,
// which virtualises its rows and would export only what is scrolled into view.
import "./gantt_widget/gantt_export.js";
// Live collaborative form sync (COLLAB_DOCTYPES allowlist inside)
import "./collab/live_form_sync.js";
// TR.loadAssets -- the one versioned /assets loader for the Training desk surfaces
// (the authoring canvas, and the learner page). Global rather than page-local
// because a Desk Page cannot load a helper before the helper exists, and every one
// of these surfaces needs player.css, which lives outside all of their page
// folders. frappe.require cannot do it: frappe.assets.extn() splits the URL on "?"
// and takes the last segment, so a cache-busted ".css?v=..." loads as neither css
// nor js -- silently, as an unstyled page.
import "./training/desk_assets.js";
// The guided page is where a guided DocType's records open, new and existing (form kit P5.2):
// frappe.create_routes for New, and a before_show on the Form factory for the rest. See the file.
import "./guided_default.js";
// Retired Desk pages sent on to their replacements through frappe.re_route (v1.771.0: the Water
// Engineering Wizard to the Fountain Designer). See the file.
import "./global_enhancements/retired_routes.js";
// Previous / next arrows and a "3 of 12" counter in the form sidebar's attachment preview, and
// Left / Right keys while it is open and visible (v1.780.0). Wraps frappe 16.53's
// frappe.ui.form.Attachments; installs nothing on a frappe without its preview. The rows are
// stepped in the order the sidebar has drawn them. No history entry: frappe's router re-renders
// the form on every popstate. See the file.
import "./global_enhancements/attachment_preview_nav.js";
// v1.888.0: a File that links to Google Drive (the hourly shadows, and every Add Project Files upload)
// previews through Drive's embeddable viewer instead of a broken image. After the arrows above, so it
// wraps their wrapper and their counter still finds the file by name.
import "./global_enhancements/drive_attachment_preview.js";
// Form breadcrumbs that lead to this app's pages (v1.779.0): the Project form's "Project" crumb
// goes to the Projects Dashboard, Opportunity's to the Opportunity Kanban, and a Task's trail reads
// Projects > its project > the task. Wraps frappe 16.53's frappe.ui.form.get_breadcrumbs. See the file.
import "./global_enhancements/breadcrumb_targets.js";
// At most two buttons in a form's top-right button area (v1.876.0, the operations manager 2026-12-03): past two, one
// stays and the rest fold into an "Actions" dropdown that clicks the hidden originals, ERPNext's
// buttons included. Removes nothing; folds nothing on a frappe whose toolbar markup it does not
// recognise. scripts/test_form_toolbar.mjs.
import "./global_enhancements/form_toolbar.js";

// A Quotation line issued from an Estimate shows its phase, not "EST-SCOPE: <phase>" (the owner's review,
// 2026-12-08): wraps ERPNext's Item link formatter for the one scope Item. scripts/test_estimate_math.mjs.
import "./estimating/scope_item_title.js";

// v1.686.0: installed for the form scripts (see record_actions / party_sources above). Plain objects
// copied from the module namespaces: erpnext_enhancements.record_actions.open_reminder and so on.
try {
	window.erpnext_enhancements = window.erpnext_enhancements || {};
	window.erpnext_enhancements.record_actions = Object.assign({}, record_actions);
	window.erpnext_enhancements.party_sources = Object.assign({}, party_sources);
} catch (e) {
	if (window.console) window.console.warn("record actions failed to install", e);
}
