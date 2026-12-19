/*
 * Bin Manager entry point (v1.693.0, ER-2026-1320545): the page's pure decisions
 * (public/js/bin_manager/logic.js) and its controller (bin_manager/controller.js), as one esbuild
 * bundle with a content-hashed name.
 *
 * Loaded only by the Bin Manager Desk page (inventory_enhancements/page/bin_manager), never
 * app_include_js, together with sf_kit:
 *
 *   frappe.require(["sf_kit.bundle.js", "sf_kit.bundle.css", "bin_manager.bundle.js"], () => {
 *       const bm = window.sf_bin_manager; ...
 *   });
 *
 * A bundle rather than a raw /assets path because raw paths are served immutable for a year with
 * no hash (the "fix works on desktop, phones still broken" trap in CLAUDE.md).
 *
 * It installs `window.sf_bin_manager`: every export of logic.js, `Controller`, and (v1.812.0)
 * `views`, the filters and the views beyond one bin (bin_manager/views.js).
 */

import * as logic from "./bin_manager/logic.js";
import * as views from "./bin_manager/views.js";
import { Controller } from "./bin_manager/controller.js";

// 2 since v1.812.0: a page that asks for the views must not be handed a copy without them.
// 3 since v1.831.0 (transactions_route): a newer copy replaces an older one already installed in the tab.
// The page shows its Movements link only when the copy it got has the function, so an old copy in a tab
// open across the deploy draws the page without the link instead of throwing on the click.
// 4 since v1.843.0 (count_names_jobs, split_*, Controller.count_plan / count_whose): a count at the
// Project Shelf names its jobs. The page draws the split only on a copy at that level (BM_SPLIT_LEVEL).
// 5 since v1.856.0: the Project Shelf is a set of locations (the bays). permissions().shelf_counts and
// .shelves are lists, a move between two bays asks for no job, and a By project shelf row is sent from its
// own bay. The page's BM_SPLIT_LEVEL is 5 too: a tab holding a level-4 copy across the deploy counts
// without the split, and the server's default names the jobs.
// 6 since v1.894.0: New item from every screen, the bin optional (Controller.create_item, take_count_next;
// logic.create_bins, create_start, create_request, create_prefill, can_create). The page's BM_CREATE_LEVEL is 6:
// a tab holding a level-5 copy across the deploy keeps the bin's own New item and says to reload elsewhere.
// 7 since v1.937.0 (ER-2026-1360795): Add item here at the Project Shelf, the boneyard and a job site, and Used
// on the job (logic.here_place, here_actions, add_sources, add_job_rule, take_rule, the move_here / receive /
// found / take requests, the order-price prompt; Controller.item_here, open_site). The page's BM_ADD_LEVEL is 7:
// a tab holding a level-6 copy across the deploy draws neither button, and the bin works as it did.
const VERSION = 7;

try {
	if (typeof window !== "undefined" && !(window.sf_bin_manager && window.sf_bin_manager.version >= VERSION)) {
		window.sf_bin_manager = Object.assign({ version: VERSION, Controller, views }, logic);
	}
} catch (e) {
	if (typeof window !== "undefined" && window.console) window.console.warn("sf_bin_manager failed to start", e);
}
