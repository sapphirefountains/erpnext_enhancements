/*
 * Projects Dashboard — behaviour for the "Projects Dashboard" Custom HTML Block.
 *
 * Exported source of a Frappe Custom HTML Block; this repo copy is the source of truth
 * (setup/custom_html_blocks.py upserts it on migrate). Pairs with projects_dashboard.html
 * (shell) + projects_dashboard.css.
 *
 * Runs inside the Custom HTML Block sandbox, where `root_element` is the block's
 * root node. It loads the shared ColumnSelector asset, then fetches data through
 * the project_dashboard page's whitelisted methods
 * (erpnext_enhancements.project_enhancements.page.project_dashboard.*) and renders:
 *   - the Summary tab's four live tiles — Active, Past expected end, Due in 30 days,
 *                           No company rank — tallied here from get_project_data. Each
 *                           is a button that filters the Priority Overview, where a
 *                           press lands (Active clears it); the Overview shows the
 *                           pressed tile as a chip with an x beside the stream chips.
 *                           They sat on the head band until v1.785.0 (the operations manager: "a lot
 *                           of header space before you even see the projects");
 *                           "Updated N min ago" stays beside the Refresh button;
 *   - Priority Overview   — every active project (client streams and internal), with
 *                           stream chips (All / Design / Build / Service / Events /
 *                           Internal, with counts; any number of them can be pressed
 *                           together and the rows are their union, since v1.798.0),
 *                           a Ranked-only box (company priority is a number; off by
 *                           default) and a Group-by-stream toggle.
 *                           Flat by company rank by default; grouped, each stream is a
 *                           header row (Build, Design, Service, Events, then Internal)
 *                           ordered by Value Stream Priority. Inline-editable company /
 *                           stream rank cells; Budget (custom_project_dollar_amount)
 *                           in place of Spend %, which was always a dash because
 *                           estimated_costing is 0 on every active project;
 *   - Internal            — active projects whose project_type is internal
 *                           (INTERNAL_PROJECT_TYPES), one table with a header row per
 *                           master project;
 *   - Completed           — read-only list of inactive projects;
 *   - Portfolio Gantt     — the embeddable Gantt widget
 *                           (erpnext_enhancements.gantt.mount) in composite mode:
 *                           Project Type (or Master Project) groups -> Project
 *                           rows -> Task subtrees, loaded lazily when a
 *                           project's caret is opened, via the
 *                           permission-checked get_gantt_data endpoint.
 *                           Toolbar: find-a-project search, project / status /
 *                           type / customer / date-window / at-risk filters,
 *                           view-mode zoom (Week default), Today, and
 *                           individually toggleable grid columns. The whole
 *                           view persists per user in localStorage.
 *                           Read-only for now (drag-editing returns with the
 *                           widget's per-embed edit opt-in milestone);
 *   - Summary             — native module overview computed client-side from the
 *                           fetched project_data: headline number cards + CSS-bar
 *                           breakdowns (status / type / completion). It is what the
 *                           "Dashboard" tab used to show; that tab is gone.
 *   - Products            — v1.824.0 (the operations manager, 2026-11-18: a product sale is a Sales
 *                           Order, not a Project). Its own answer, get_products_data,
 *                           fetched the first time the tab is shown and again on Refresh
 *                           and on a return once it has been: the order board (a strip of
 *                           five stage counts, Ordered / Paid, Building, Testing, Ready,
 *                           Delivered, each a filter, over the orders grouped by stage,
 *                           with the promise date and Late), the sales pipeline (open
 *                           product quotations valued by their product lines, the deals
 *                           they name, the product-quote win rate), stock and shortages
 *                           (finished units on hand, components short by projected qty)
 *                           and the control panel projects (project type Products, with
 *                           the control-panel orders, which are not on the board: a
 *                           control panel keeps a project). The product-line chips
 *                           (E-Stops, Control Panels, Other) narrow every section. Each
 *                           section draws its own empty, no-access or error panel: prod had
 *                           no product Sales Order when the tab shipped. The rules (what is a
 *                           product, an order's stage) are product_orders.py's, not this
 *                           file's.
 * The six tabs are always visible (Mock B, v1.781.0; "View More" is retired). What a
 * person chooses is kept per browser in localStorage, never in frappe user_settings
 * (Redis only, flushed on every deploy): the tab (chb_projects_dashboard_tab_v1), each
 * tab's sort (chb_projects_dashboard_sort_v1), the stream chips, Ranked only and Group by
 * stream (chb_projects_dashboard_overview_v1), the product-line chips
 * (chb_projects_dashboard_products_v1), plus the columns and widths the shared
 * ColumnSelector / ColumnResizer already keep. The pressed tile and the pressed stage are
 * not kept.
 * The band — one slim row since v1.785.0: title, search, Refresh, "+" — carries one "+"
 * button whose menu holds "New Project" / "New Master Project". The list tabs' Columns
 * control is an icon button (tooltip "Columns") with "Reset widths" an item in its menu;
 * since v1.785.0 it sits at the right end of the Priority Overview's chips row, and on a
 * slim strip of its own for Internal and Completed, instead of on a row above the table.
 * Table edits persist back via the same whitelisted methods.
 *
 * The workspace runs this script again, with a fresh root, only when it renders the
 * page: the first visit, and coming back from a different workspace. Coming back
 * from a project, a task or a list does not (v16's Workspace.show() returns early on
 * the workspace already shown), so the script hands fetch_data() to the shared
 * return helper, public/js/global_enhancements/workspace_block_return.js, which runs
 * it again then.
 *
 * Its loading, empty, error and no-access panels, its status chips and its escaping
 * come from sf_kit, and its "only the newest answer draws" counter from
 * blocks.ticket, both handed over by the same helper (custom_html_blocks/README.md).
 * Only those: the tables, the column selector and resizer, the Gantt and the saved
 * per-user view are as they were.
 */
(function() {
    // The ColumnSelector / ColumnResizer classes live in separate assets registered
    // via app_include_js. Don't assume that bundle has already executed when this
    // block renders -- load them explicitly so the dashboard works regardless of
    // asset load order / build state.
    frappe.provide("erpnext_enhancements.dashboard_components");
    frappe.require(
        [
            "/assets/erpnext_enhancements/js/project_enhancements/dashboard_components/column_selector.js",
            "/assets/erpnext_enhancements/js/project_enhancements/dashboard_components/column_resizer.js",
        ],
        () => withKit(root_element)
    );

    // The kit (panels, chips, escaping) and the ticket come from the shared helper,
    // workspace_block_return.js. A bundle cached from before them has neither: the block
    // then draws plain text, and every answer draws.
    function withKit(container) {
        const blocks = window.erpnext_enhancements && window.erpnext_enhancements.workspace_blocks;
        if (blocks && blocks.kit && blocks.ticket) {
            blocks.kit(container).then((sf) => startApp(container, sf, blocks.ticket));
            return;
        }
        const words = {
            loading: __("Loading…"),
            empty: __("Nothing to show"),
            error: __("Could not load"),
            "no-access": __("No access"),
        };
        const plain = (el, kind, opts) => (el.textContent = (opts && opts.title) || words[kind] || "");
        const escape = frappe.utils.escape_html;
        startApp(container, { esc: escape, chip: escape, state: { render: plain } }, () => () => true);
    }

    function startApp(container, sf, ticket) {
    const $root = $(container);

    // ----- SAVED VIEW (per browser) -----
    //
    // What a person chooses is kept in localStorage under chb_projects_dashboard_*_v1,
    // never in frappe user_settings (Redis only, flushed on every deploy). Every read and
    // write is wrapped: a browser with storage blocked still draws, it just forgets.
    const TAB_KEY = "chb_projects_dashboard_tab_v1";
    const SORT_KEY = "chb_projects_dashboard_sort_v1";
    const OVERVIEW_KEY = "chb_projects_dashboard_overview_v1";
    const PRODUCTS_KEY = "chb_projects_dashboard_products_v1";
    const TAB_ROUTES = ["priority-overview", "portfolio-gantt", "active-internal-projects", "completed-projects", "summary", "products"];

    function read_saved(key) {
        try {
            return JSON.parse(localStorage.getItem(key) || "null");
        } catch (e) {
            return null;
        }
    }

    function write_saved(key, value) {
        try {
            localStorage.setItem(key, JSON.stringify(value));
        } catch (e) {
            // storage disabled/full — the choice just won't persist
        }
    }

    function load_tab() {
        const saved = read_saved(TAB_KEY);
        return TAB_ROUTES.includes(saved) ? saved : "priority-overview";
    }

    let current_tab = load_tab();
    let project_data = [];
    let priority_options = { project_priority: [], company_priority: [] };
    let status_options = [];

    // The Priority Overview's filters: the pressed stream chips (a set; empty is All, and
    // the rows are the union of what is pressed — the operations manager, 2026-11-06: "being able to
    // select multiple value streams would be good, rather than just one at a time"),
    // Ranked only (off by default: ranked = the company priority is a number) and Group by
    // stream (off by default: the flat list by company rank). The pressed tile is session
    // state only.
    const DEFAULT_OVERVIEW = { streams: [], ranked_only: false, group: false };
    let overview = Object.assign({}, DEFAULT_OVERVIEW);
    let tile_filter = "active";
    let last_fetch_at = null;

    // Set by the first fetch that answers with rows. Until then, and after a denial or a
    // failed read, the panel on #dashboard-content (loading; no access; the error with Try
    // again) is the page: a tile, a chip, a box or a tab draws that panel again, never
    // "No active projects" over it.
    let loaded = false;
    let panel = { kind: "loading" };

    // The remembered chips come as `streams` (a list, since v1.798.0) or, from a browser
    // that last saved before that, as `stream` (one string; "" was All). Either way, only
    // chips the bar has are kept (a typo, or a chip a later release removed, would leave
    // the rows narrowed with nothing pressed, not even All), as load_tab does.
    function parse_streams(saved) {
        let picked = saved.streams;
        if (!Array.isArray(picked)) picked = typeof saved.stream === "string" && saved.stream ? [saved.stream] : [];
        return STREAM_CHIPS.filter((stream) => picked.includes(stream));
    }

    function load_overview() {
        const saved = read_saved(OVERVIEW_KEY);
        if (!saved || typeof saved !== "object") return;
        overview.streams = parse_streams(saved);
        overview.ranked_only = !!saved.ranked_only;
        overview.group = !!saved.group;
    }

    function save_overview() {
        write_saved(OVERVIEW_KEY, overview);
    }

    // Client-facing value streams scoping the Portfolio Gantt (gantt_root_filters) and
    // the Gantt's type filter. Kept in one place so this block stays in sync with the
    // server side (project_dashboard.py).
    const PRIORITY_PROJECT_TYPES = ["Build", "Design", "Events", "Service", "Delivery"];

    // Internal (non client-facing) project types: the Internal tab, the Internal stream
    // chip and the Internal group on Priority Overview. Mirrors INTERNAL_PROJECT_TYPES in
    // the page dashboard (project_dashboard.py); keep the lists in sync.
    const INTERNAL_PROJECT_TYPES = ["Internal", "Organizational Projects", "Group Projects", "Other"];

    // The stream a project is filed under: an internal type is "Internal", a client
    // type is itself, no type is "Uncategorized". The stream chips name the first five.
    const INTERNAL_STREAM = "Internal";
    const STREAM_CHIPS = ["Design", "Build", "Service", "Events", "Internal"];
    function stream_of(p) {
        if (INTERNAL_PROJECT_TYPES.includes(p.project_type)) return INTERNAL_STREAM;
        return p.project_type || "Uncategorized";
    }

    // Value streams to pillars (docs/app-design-system.md "Pillars and value streams";
    // print_style.STREAM_PILLAR is the record): Design violet, Build / Products / Delivery
    // navy, Service fresh-blue, Events the Rent teal; everything else, Internal included,
    // neutral. The chip tone AND the group header's edge colour come from this.
    const STREAM_PILLAR = { Design: "design", Build: "build", Products: "build", Delivery: "build", Service: "service", Events: "rent" };
    const pillar_of = (stream) => STREAM_PILLAR[stream] || "neutral";

    // Group order on Priority Overview (the operations manager, 2026-11-03): Build, Design, Service,
    // Events, then any other client stream alphabetically, and Internal last.
    const VALUE_STREAM_ORDER = ["Build", "Design", "Service", "Events"];
    const compare_value_streams = (a, b) => {
        if (a === b) return 0;
        if (a === INTERNAL_STREAM) return 1;
        if (b === INTERNAL_STREAM) return -1;
        let ia = VALUE_STREAM_ORDER.indexOf(a);
        let ib = VALUE_STREAM_ORDER.indexOf(b);
        if (ia === -1) ia = VALUE_STREAM_ORDER.length;
        if (ib === -1) ib = VALUE_STREAM_ORDER.length;
        if (ia !== ib) return ia - ib;
        return String(a).localeCompare(String(b));
    };

    // ----- DATES AND MONEY -----

    // Dates compare as ISO strings (get_project_data returns YYYY-MM-DD), so "within the
    // next 30 days" is a string range and never a time-zone question.
    const today_iso = () => frappe.datetime.get_today();
    function iso_plus_days(iso, days) {
        const d = new Date(iso + "T00:00:00Z");
        if (isNaN(d)) return iso;
        d.setUTCDate(d.getUTCDate() + days);
        return d.toISOString().slice(0, 10);
    }
    const date_part = (value) => (value ? String(value).slice(0, 10) : "");
    const pct_of = (p) => parseFloat(p.percent_complete) || 0;
    const is_past_due = (p) => Boolean(date_part(p.expected_end_date) && date_part(p.expected_end_date) < today_iso() && pct_of(p) < 100);
    const is_due_soon = (p) => {
        const end = date_part(p.expected_end_date);
        return Boolean(end && end >= today_iso() && end <= iso_plus_days(today_iso(), 30));
    };
    // "Ranked": the company priority is a number. "Unranked": it is empty or Not Assigned.
    // The named values (Maintenance, Repair Visit) are neither.
    const rank_number = (value) => parseInt(String(value === null || value === undefined ? "" : value).trim(), 10);
    const is_ranked = (p) => !isNaN(rank_number(p.custom_company_priority));
    const is_unranked = (p) => {
        const v = String(p.custom_company_priority || "").trim();
        return !v || v.toLowerCase() === "not assigned";
    };

    // Budget: whole dollars in the company currency, a dash when it is 0 or missing.
    const budget_of = (p) => parseFloat(p.custom_project_dollar_amount) || 0;
    function fmt_money(amount) {
        const currency = (frappe.boot && frappe.boot.sysdefaults && frappe.boot.sysdefaults.currency) || "USD";
        try {
            return Number(amount).toLocaleString("en-US", { style: "currency", currency, maximumFractionDigits: 0 });
        } catch (e) {
            return String(Math.round(amount));
        }
    }

    // Gantt State tracking. The Portfolio Gantt renders through the embeddable
    // Gantt widget (erpnext_enhancements.gantt.mount — public/js/gantt_widget/)
    // in composite mode: Master Project groups -> Project rows -> Task trees,
    // all fetched by the permission-checked get_gantt_data endpoint. This block
    // only owns the toolbar state below and translates it into widget config;
    // scroll preservation, today handling and expand/collapse are the widget's
    // (and DHTMLX's) own. Read-only: drag-editing returns with the widget's
    // per-embed edit opt-in milestone.
    const DEFAULT_GANTT_STATUSES = ["Active", "Working", "Client Hold"];
    const all_gantt_statuses = ["Active", "Working", "Client Hold", "Parked", "Completed", "Invoiced", "Paid", "Canceled"];
    let gantt_status_filters = DEFAULT_GANTT_STATUSES.slice();

    let portfolio_gantt_widget = null;
    let gantt_selected_projects = new Set();
    let gantt_type_filters = new Set();      // empty = every PRIORITY_PROJECT_TYPE
    let gantt_customer_filters = new Set();  // empty = all customers
    let gantt_date_window = "";              // "" | "30" | "90" | "180" | "365"
    let gantt_at_risk = false;
    let gantt_search = "";                   // free-text project-name filter
    // Optional grid columns — the name column is always shown. Toggled from the
    // Columns dropdown and persisted per user with the rest of the saved view.
    const GANTT_OPTIONAL_COLUMNS = [
        { key: "project_type", label: "Type" },
        { key: "start_date", label: "Start" },
        { key: "end_date", label: "End" },
        { key: "progress", label: "%" },
    ];
    let gantt_visible_columns = new Set(GANTT_OPTIONAL_COLUMNS.map((c) => c.key));
    // projects the user has expanded, and those whose tasks are already loaded
    // (a reload clears the latter but keeps the former, so the tree is restored)
    let gantt_expanded_projects = new Set();
    const gantt_loaded_projects = new Set();

    // Each list tab's sort, remembered per browser. A saved column must be one the tab
    // has, or the default stands.
    const DEFAULT_SORT = {
        'priority-overview': { col: 'company_priority', order: 'asc' },
        'active-internal-projects': { col: 'project_name', order: 'asc' },
        'completed-projects': { col: 'completed_on', order: 'desc' }
    };
    const SORTABLE_COLUMNS = {
        'priority-overview': ['project_name', 'project_type', 'company_priority', 'project_priority', 'percent_complete', 'expected_end', 'budget'],
        'active-internal-projects': ['project_name', 'status', 'custom_project_priority', 'percent_complete', 'project_user'],
        'completed-projects': ['project_name', 'status', 'project_type', 'project_user', 'completed_on']
    };
    let sort_state = {};
    Object.keys(DEFAULT_SORT).forEach((tab) => { sort_state[tab] = Object.assign({}, DEFAULT_SORT[tab]); });
    // The Priority Overview's sort is `auto` while it is the page's own: the default, or what
    // Group by stream set. A clicked header clears it, and the toggle swaps only an auto sort.
    // Saved with the sort, so a reload keeps the distinction; a saved sort without the flag
    // counts as the person's.
    sort_state['priority-overview'].auto = true;

    function load_sort_state() {
        const saved = read_saved(SORT_KEY);
        if (!saved || typeof saved !== "object") return;
        Object.keys(DEFAULT_SORT).forEach((tab) => {
            const s = saved[tab];
            if (!s || typeof s !== "object") return;
            if (SORTABLE_COLUMNS[tab].includes(s.col)) sort_state[tab].col = s.col;
            if (s.order === 'asc' || s.order === 'desc') sort_state[tab].order = s.order;
            if (tab === 'priority-overview') sort_state[tab].auto = s.auto === true;
        });
    }

    function save_sort_state() {
        write_saved(SORT_KEY, sort_state);
    }

    load_sort_state();
    load_overview();

    const ColumnSelector = erpnext_enhancements.dashboard_components.ColumnSelector;
    const column_selectors = {
        'priority-overview': new ColumnSelector('chb_priority_overview_columns', [
            { key: 'project_name', label: 'Project Name', locked: true },
            { key: 'project_id', label: 'Project ID' },
            { key: 'project_type', label: 'Type' },
            { key: 'company_priority', label: 'Company Priority' },
            { key: 'project_priority', label: 'Value Stream Priority' },
            { key: 'percent_complete', label: 'Completion' },
            { key: 'expected_end', label: 'Expected End' },
            { key: 'budget', label: 'Budget' }
        ]),
        'active-internal-projects': new ColumnSelector('chb_active_internal_columns', [
            { key: 'project_name', label: 'Project Name', locked: true },
            { key: 'project_id', label: 'Project ID' },
            { key: 'status', label: 'Status' },
            { key: 'custom_project_priority', label: 'Priority' },
            { key: 'percent_complete', label: '% Complete' },
            { key: 'project_user', label: 'Assigned To' }
        ]),
        'completed-projects': new ColumnSelector('chb_completed_columns', [
            { key: 'project_name', label: 'Project Name', locked: true },
            { key: 'project_id', label: 'Project ID' },
            { key: 'status', label: 'Status' },
            { key: 'project_type', label: 'Type' },
            { key: 'project_user', label: 'Assigned To' },
            { key: 'completed_on', label: 'Completed On' }
        ])
    };

    // Per-tab drag-to-resize column widths (persisted per user in localStorage).
    // Defaults roughly match the columns' historical min-widths so the baseline
    // look is preserved under the fixed table layout the resizer relies on.
    const ColumnResizer = erpnext_enhancements.dashboard_components.ColumnResizer;
    const make_table_resizer = (storageKey, columns) =>
        new ColumnResizer(storageKey, columns, {
            applyWidth: (root, key, px) => {
                const $cells = root.find(`.dashcol-${key}`);
                $cells.css("width", px == null ? "" : px + "px");
            },
            measureWidth: (root, key) => {
                const $th = root.find(`th.dashcol-${key}`).filter(":visible").first();
                return $th.length ? $th.outerWidth() : 130;
            },
        });
    const column_resizers = {
        'priority-overview': make_table_resizer('chb_priority_overview_widths', [
            { key: 'project_name', defaultWidth: 240, minWidth: 140, maxWidth: 520 },
            { key: 'project_id', defaultWidth: 110, minWidth: 90, maxWidth: 320 },
            { key: 'project_type', defaultWidth: 110, minWidth: 90, maxWidth: 240 },
            { key: 'company_priority', defaultWidth: 140, minWidth: 110, maxWidth: 320 },
            { key: 'project_priority', defaultWidth: 150, minWidth: 120, maxWidth: 340 },
            { key: 'percent_complete', defaultWidth: 170, minWidth: 120, maxWidth: 320 },
            { key: 'expected_end', defaultWidth: 170, minWidth: 120, maxWidth: 300 },
            { key: 'budget', defaultWidth: 120, minWidth: 90, maxWidth: 300 }
        ]),
        'active-internal-projects': make_table_resizer('chb_active_internal_widths', [
            { key: 'project_name', defaultWidth: 220, minWidth: 140, maxWidth: 520 },
            { key: 'project_id', defaultWidth: 130, minWidth: 90, maxWidth: 320 },
            { key: 'status', defaultWidth: 160, minWidth: 110, maxWidth: 320 },
            { key: 'custom_project_priority', defaultWidth: 160, minWidth: 110, maxWidth: 320 },
            { key: 'percent_complete', defaultWidth: 160, minWidth: 120, maxWidth: 320 },
            { key: 'project_user', defaultWidth: 160, minWidth: 110, maxWidth: 320 }
        ]),
        'completed-projects': make_table_resizer('chb_completed_widths', [
            { key: 'project_name', defaultWidth: 220, minWidth: 140, maxWidth: 520 },
            { key: 'project_id', defaultWidth: 130, minWidth: 90, maxWidth: 320 },
            { key: 'status', defaultWidth: 140, minWidth: 100, maxWidth: 300 },
            { key: 'project_type', defaultWidth: 160, minWidth: 110, maxWidth: 320 },
            { key: 'project_user', defaultWidth: 160, minWidth: 110, maxWidth: 320 },
            { key: 'completed_on', defaultWidth: 150, minWidth: 110, maxWidth: 300 }
        ])
    };

    // Column key parsed from a header cell's `dashcol-<key>` class.
    function resizer_key_of($th) {
        const m = (($th.attr('class') || '').match(/dashcol-([A-Za-z0-9_]+)/));
        return m ? m[1] : null;
    }

    // Apply saved widths and (re)attach the drag handles after a tab re-renders.
    function apply_column_resizing(container) {
        const resizer = column_resizers[current_tab];
        if (!resizer) return;
        resizer.apply(container);
        resizer.attach_handles(container, container.find('table thead th'), resizer_key_of);
    }

    // Where the Columns button is drawn: the right end of the Priority Overview's chips row,
    // or the slim strip Internal and Completed share. Neither takes a row above the table
    // (v1.785.0). The slot is emptied first: every render draws its own button.
    function tools_slot() {
        return $root.find(current_tab === "priority-overview" ? '#pd-overview-tools' : '#pd-list-tools');
    }

    function render_column_toolbar(container) {
        let selector = column_selectors[current_tab];
        const toolbar = tools_slot().empty();
        if (!selector) return;
        // The Columns button is an icon (three dots, tooltip "Columns"). "Reset widths" lives in
        // its menu rather than as a button of its own: dragging a column edge is still undoable.
        const actions = [];
        if (column_resizers[current_tab]) {
            actions.push({
                label: __("Reset column widths"),
                onClick: () => {
                    column_resizers[current_tab].reset(container);
                    render_current_tab();
                },
            });
        }
        selector.render_button(toolbar, () => {
            selector.apply(container);
            fit_group_rows(container, current_tab);
        }, { icon: true, actions });
    }

    // Project ID header is non-sortable; built inline to sit beside Project Name.
    const project_id_th = '<th class="dashcol dashcol-project_id">Project ID</th>';

    // The two cells every list tab starts with: the name (bold, a link to the project)
    // and the ID (muted, the same link).
    const project_link = (p) => `/desk/project/${encodeURIComponent(p.name)}`;
    const name_cells = (p) =>
        `<td class="dashcol dashcol-project_name project-name-cell"><a href="${project_link(p)}" class="pd-pname">${sf.esc(p.project_name || "")}</a></td>` +
        `<td class="dashcol dashcol-project_id project-id-cell pd-pid"><a href="${project_link(p)}">${sf.esc(p.name)}</a></td>`;

    // Completion as a bar on the rule colour, filled in the primary, then the number.
    const completion_cell = (p, col_key) => `
        <td class="dashcol dashcol-${col_key}">
            <div class="pd-prog">
                <div class="pd-bar" aria-hidden="true"><i style="width: ${Math.max(0, Math.min(100, pct_of(p)))}%"></i></div>
                <span class="pd-pct">${Math.round(pct_of(p))}%</span>
            </div>
        </td>`;

    // The project type as a pillar chip (sf_kit tones; the kit's stand-in draws the word).
    const type_chip = (p) => (p.project_type ? sf.chip(p.project_type, pillar_of(stream_of(p))) : '<span class="pd-muted">Uncategorized</span>');

    // frappe.call's own promise, not its callback / error options: v16 calls `error` with
    // no arguments on a 403 (request.js statusCode[403]) and not at all on some failures,
    // while the promise always settles and rejects with the jqXHR, whose `status` tells a
    // 403 (no access) from any other failure.
    const api_call = (method, args = {}) => {
        return new Promise((resolve, reject) => {
            frappe.call({
                method: `erpnext_enhancements.project_enhancements.page.project_dashboard.project_dashboard.${method}`,
                args: args,
            }).then(resolve, reject);
        });
    };

    function sanitizeId(str) {
        return String(str || "").replace(/[^a-zA-Z0-9\-_]/g, '_');
    }

    // The element the tabs draw into: the kit's panels are written into an element, never
    // a jQuery set, so the older bundle's plain-text stand-in can write it too.
    function content_el() {
        return $root.find('#dashboard-content')[0];
    }

    // The loading, no-access or error panel, remembered so render_current_tab can draw it
    // again while nothing has loaded. Not drawn on the Products tab, which shows its own
    // answer: a failed project read must not cover the product orders.
    function show_panel(kind, opts) {
        panel = { kind, opts };
        if (current_tab === "products") return;
        sf.state.render(content_el(), kind, opts);
    }

    // A tab with nothing to list: the kit's empty panel, under whatever the tab has
    // already drawn (its column toolbar, the Dashboard's zero cards).
    function empty_panel($container, title) {
        const el = $('<div class="dashboard-empty-state"></div>').appendTo($container)[0];
        sf.state.render(el, "empty", { title });
    }

    // project_dashboard.get_project_data's answer to a user without the page role
    // (check_permission): {"error": "You do not have permission to view the Project
    // Dashboard."}, on HTTP 200. Its other {"error"} is a failed read, worth a retry.
    function is_denial(message) {
        return Boolean(message && typeof message.error === "string" && /permission/i.test(message.error));
    }

    async function fetch_initial_data() {
        show_panel("loading");
        init_gantt_filters();
        await fetch_data();
    }

    // The fetch half on its own, so a return to the workspace can run it again
    // without re-binding the Gantt toolbar (init_gantt_filters binds its handlers,
    // and a second call would stack them). A return and the first load can overlap,
    // so each fetch takes a ticket on the root (blocks.ticket) and only the newest
    // one draws.
    async function fetch_data() {
        const current = ticket(container);
        // The Products tab's answer comes on its own ticket, alongside: on screen, or asked for
        // before (so a Refresh or a return never leaves it stale behind another tab).
        if (current_tab === "products" || products_asked) fetch_products();
        const $refresh = $root.find('#btn-refresh').prop('disabled', true);
        try {
            const [projectsRes, priorityRes, statusRes] = await Promise.all([
                api_call('get_project_data'),
                api_call('get_priority_options'),
                api_call('get_status_options')
            ]);
            if (!current()) return;

            if (priorityRes.message && !priorityRes.message.error) {
                priority_options = priorityRes.message;
            }
            if (statusRes.message && !statusRes.message.error) {
                status_options = statusRes.message;
            }
            if (projectsRes.message && !projectsRes.message.error) {
                project_data = projectsRes.message;
                loaded = true;
                last_fetch_at = Date.now();
                render_updated();
                render_tiles();
                render_current_tab();
            } else if (is_denial(projectsRes.message)) {
                // No page role: get_project_data answers 200 with {"error": "You do not have
                // permission ..."} rather than a 403. Asking again cannot help, so no Try again.
                show_panel("no-access");
            } else {
                const title = __("Could not load the projects.");
                show_panel("error", { title, on_action: fetch_data });
            }
        } catch (err) {
            if (!current()) return;
            const title = __("Could not load the projects: the request failed.");
            if (err && err.status === 403) show_panel("no-access");
            else show_panel("error", { title, on_action: fetch_data });
        } finally {
            if (current()) $refresh.prop('disabled', false);
        }
    }

    // ----- THE TILES (Summary tab), Refresh, "Updated N min ago" -----

    // Every active project: is_active = Yes and status not Completed / Canceled (is_active
    // is unreliable on its own). The page's one definition of active: the Active tile, the
    // All chip, the Priority Overview's rows, the Internal tab and the Summary's cards all
    // read it, so no two numbers on the page disagree.
    function active_pool() {
        return project_data.filter(p =>
            p.is_active === "Yes" &&
            p.status !== "Completed" &&
            p.status !== "Canceled"
        );
    }

    const TILE_TESTS = {
        "active": () => true,
        "past-due": is_past_due,
        "due-30": is_due_soon,
        "unranked": is_unranked,
    };

    function render_tiles() {
        const pool = active_pool();
        Object.keys(TILE_TESTS).forEach((key) => {
            $root.find(`[data-tile-count="${key}"]`).text(String(pool.filter(TILE_TESTS[key]).length));
        });
        paint_tiles();
    }

    // The tiles' words, for the Overview's filter chip (the tiles themselves are on the
    // Summary tab). Active has no chip: it is the whole list.
    const TILE_LABELS = {
        "past-due": __("Past expected end"),
        "due-30": __("Due in 30 days"),
        "unranked": __("No company rank"),
    };

    // The pressed tile, and the Overview's chip for it: hidden while the tile is Active.
    function paint_tiles() {
        Object.keys(TILE_TESTS).forEach((key) => {
            $root.find(`.pd-tile[data-tile="${key}"]`).attr('aria-pressed', key === tile_filter ? 'true' : 'false');
        });
        $root.find('#pd-tile-filter-label').text(TILE_LABELS[tile_filter] || "");
        $root.find('#pd-tile-filter').prop('hidden', !TILE_LABELS[tile_filter]);
    }

    // A tile narrows the Priority Overview; pressing it from another tab (the Summary, where
    // the tiles live) goes there. The tiles are static markup outside #dashboard-content, so
    // this one binding outlives every re-render of the Summary and the Overview.
    // The stream chips and Ranked only are cleared first (review round 1 of #1416): they are
    // the remembered values from the last Overview visit, a tab away from the tile, and a
    // "Past expected end 3" that lands on Design + Ranked only shows fewer than 3 rows. The
    // rows then equal the tile's number. Group by stream is a layout, so it stays.
    $root.find('.pd-tile').on('click', function() {
        const key = $(this).attr('data-tile');
        tile_filter = TILE_TESTS[key] ? key : "active";
        if (overview.streams.length || overview.ranked_only) {
            overview.streams = [];
            overview.ranked_only = false;
            save_overview();
        }
        paint_tiles();
        if (current_tab !== "priority-overview") show_tab("priority-overview");
        else render_current_tab();
    });

    // The x on the Overview's filter chip: back to every active project.
    $root.find('#pd-tile-filter').on('click', function() {
        tile_filter = "active";
        paint_tiles();
        render_current_tab();
    });

    // Relative time since the last successful fetch, refreshed each minute while the
    // block is still in the document (the timer retires itself once it has left).
    function render_updated() {
        const $out = $root.find('#pd-updated');
        if (!last_fetch_at) { $out.text(""); return; }
        const minutes = Math.floor((Date.now() - last_fetch_at) / 60000);
        let text;
        if (minutes < 1) text = __("Updated just now");
        else if (minutes < 60) text = __("Updated {0} min ago", [minutes]);
        else text = __("Updated {0} h ago", [Math.floor(minutes / 60)]);
        $out.text(text);
    }

    if (typeof setInterval === "function") {
        const updated_timer = setInterval(() => {
            const host = container && container.host;
            if (host && host.isConnected === false) {
                clearInterval(updated_timer);
                return;
            }
            render_updated();
        }, 60000);
    }

    $root.find('#btn-refresh').on('click', function() {
        fetch_data();
    });

    // ----- GANTT TOOLBAR CONTROLS -----

    // A plain flex <label> rather than Bootstrap's .custom-control, whose
    // absolutely-positioned input strands the tick as soon as a long value
    // (customer names) wraps to a second line. Styles: .pg-check in the CSS.
    const checkbox_row = (cls, value, checked) => {
        const label = sf.esc(value);
        return `
            <label class="pg-check" data-name="${label.toLowerCase()}">
                <input type="checkbox" class="${cls}" value="${label}" ${checked ? 'checked' : ''}>
                <span>${label}</span>
            </label>`;
    };

    // Paints every checkbox list + button label from the current filter state.
    // Called on first render and after "Reset view".
    function init_gantt_filter_controls() {
        const $status = $root.find('#gantt-status-checkboxes').empty();
        all_gantt_statuses.forEach((s) => {
            $status.append(checkbox_row('gantt-status-cb', s, gantt_status_filters.includes(s)));
        });
        $root.find('#ganttStatusDropdown').text(
            gantt_status_filters.length === all_gantt_statuses.length || !gantt_status_filters.length
                ? 'All Statuses' : `Selected (${gantt_status_filters.length})`
        );

        const $types = $root.find('#gantt-type-checkboxes').empty();
        PRIORITY_PROJECT_TYPES.forEach((t) => {
            $types.append(checkbox_row('gantt-type-cb', t, !gantt_type_filters.size || gantt_type_filters.has(t)));
        });
        $root.find('#ganttTypeDropdown').text(
            gantt_type_filters.size ? `Types (${gantt_type_filters.size})` : 'All Types'
        );

        $root.find('#ganttCustomerDropdown').text(
            gantt_customer_filters.size ? `Customers (${gantt_customer_filters.size})` : 'All Customers'
        );
        $root.find('#ganttProjectDropdown').text(
            gantt_selected_projects.size ? `Projects (${gantt_selected_projects.size})` : 'All Projects'
        );
        $root.find('#gantt-date-window').val(gantt_date_window || "");
        $root.find('#gantt-at-risk').prop('checked', gantt_at_risk);
        $root.find('#gantt-search').val(gantt_search || "");

        const $cols = $root.find('#gantt-column-checkboxes').empty();
        GANTT_OPTIONAL_COLUMNS.forEach((c) => {
            $cols.append(`
                <label class="pg-check" data-col="${c.key}">
                    <input type="checkbox" class="gantt-col-cb" value="${c.key}" ${gantt_visible_columns.has(c.key) ? 'checked' : ''}>
                    <span>${c.label}</span>
                </label>`);
        });
    }

    function init_gantt_filters() {
        $root.find('.custom-dropdown-toggle').on('click', function(e) {
            e.preventDefault();
            e.stopPropagation();
            let $menu = $(this).next('.dropdown-menu');
            let isShown = $menu.hasClass('show');
            $root.find('.dropdown-menu').removeClass('show');
            if (!isShown) $menu.addClass('show');
        });

        $(document).on('click', function(e) {
            if (!$(e.target).closest('.check-dropdown').length) {
                $root.find('.dropdown-menu').removeClass('show');
            }
        });

        $root.find('.check-dropdown .dropdown-menu').on('click', function(e) {
            e.stopPropagation();
        });

        // restore the saved view BEFORE painting the controls
        load_gantt_view();
        init_gantt_filter_controls();

        $root.find('#apply-gantt-status-filters').on('click', function() {
            gantt_status_filters = $root.find('.gantt-status-cb:checked').map(function() { return $(this).val(); }).get();
            $root.find('#ganttStatusDropdown').text(`Selected (${gantt_status_filters.length})`);
            $root.find('#gantt-status-menu').removeClass('show');
            save_gantt_view();
            fetch_and_render_portfolio_gantt();
        });

        $root.find('#apply-gantt-type-filters').on('click', function() {
            const checked = $root.find('.gantt-type-cb:checked').map(function() { return $(this).val(); }).get();
            // all ticked == no narrowing, so the default scope still applies
            gantt_type_filters = checked.length === PRIORITY_PROJECT_TYPES.length ? new Set() : new Set(checked);
            $root.find('#ganttTypeDropdown').text(gantt_type_filters.size ? `Types (${gantt_type_filters.size})` : 'All Types');
            $root.find('#gantt-type-menu').removeClass('show');
            save_gantt_view();
            fetch_and_render_portfolio_gantt();
        });

        $root.find('#apply-gantt-customer-filters').on('click', function() {
            const total = $root.find('.gantt-customer-cb').length;
            const checked = $root.find('.gantt-customer-cb:checked');
            gantt_customer_filters = checked.length < total
                ? new Set(checked.map(function() { return $(this).val(); }).get())
                : new Set();
            $root.find('#ganttCustomerDropdown').text(
                gantt_customer_filters.size ? `Customers (${gantt_customer_filters.size})` : 'All Customers'
            );
            $root.find('#gantt-customer-menu').removeClass('show');
            save_gantt_view();
            fetch_and_render_portfolio_gantt();
        });

        $root.find('#gantt-date-window').on('change', function() {
            gantt_date_window = $(this).val();
            save_gantt_view();
            fetch_and_render_portfolio_gantt();
        });

        $root.find('#gantt-at-risk').on('change', function() {
            gantt_at_risk = $(this).is(':checked');
            save_gantt_view();
            fetch_and_render_portfolio_gantt();
        });

        $root.find('.view-mode-group button').on('click', function() {
            $root.find('.view-mode-group button').removeClass('active btn-secondary').addClass('btn-outline-secondary');
            $(this).addClass('active btn-secondary').removeClass('btn-outline-secondary');
            if (portfolio_gantt_widget) {
                portfolio_gantt_widget.set_zoom(GANTT_VIEW_MODE_MAP[$(this).data('view')] || "month");
            }
            save_gantt_view();
        });

        $root.find('#gantt-today-btn').on('click', function() {
            if (portfolio_gantt_widget) portfolio_gantt_widget.scroll_to_today();
        });

        $root.find('#gantt-reset-view').on('click', reset_gantt_view);

        // Export / print. This block owns its own toolbar markup, so it drives
        // the widget's export methods directly rather than switching on the
        // widget's built-in toolbar (which would render a second control row).
        //
        // Images and print come from gantt_export.js, which re-draws the chart
        // as vector SVG from the rows — NOT a screenshot of the DHTMLX DOM.
        // That matters most here: this chart is the one with 50+ projects, and
        // DHTMLX only keeps the rows near the viewport in the DOM, so a capture
        // would silently export the handful that were scrolled into view.
        $root.find('.pg-export-item').on('click', async function() {
            const $btn = $(this);
            const kind = $btn.data('export');
            if (!portfolio_gantt_widget) return;
            const meta = {
                title: __('Project Portfolio'),
                subtitle: gantt_export_subtitle(),
                filename: 'Portfolio-Gantt',
            };
            // "Date range…" opens the widget's picker instead of exporting; the
            // format is chosen inside it. Nothing to disable — the dialog owns
            // the wait, and freezing the toolbar behind a modal would only
            // leave it frozen if somebody dismissed the dialog.
            if (kind === 'range') {
                portfolio_gantt_widget.export_range_dialog({
                    ...meta,
                    range: gantt_export_seed_range(),
                });
                return;
            }
            $root.find('#ganttExportDropdown').prop('disabled', true);
            try {
                const NS = erpnext_enhancements.gantt_export;
                if (kind === 'print') {
                    await NS.print(portfolio_gantt_widget, meta);
                } else if (kind === 'png' || kind === 'svg') {
                    await (kind === 'png' ? NS.export_png : NS.export_svg)(portfolio_gantt_widget, meta);
                } else {
                    await portfolio_gantt_widget.export_data(kind, meta);
                }
            } catch (e) {
                console.error('Portfolio Gantt export failed', e);
                frappe.show_alert({ message: __('Export failed.'), indicator: 'red' });
            } finally {
                $root.find('#ganttExportDropdown').prop('disabled', false);
            }
        });

        // Find-a-project: filters the chart in place (server-side, debounced)
        // so the user never leaves the dashboard.
        let search_timer = null;
        $root.find('#gantt-search').on('input', function() {
            const value = $(this).val().trim();
            clearTimeout(search_timer);
            search_timer = setTimeout(() => {
                if (value === gantt_search) return;
                gantt_search = value;
                save_gantt_view();
                fetch_and_render_portfolio_gantt();
            }, 400);
        });
        $root.find('#gantt-search-clear').on('click', function() {
            if (!gantt_search && !$root.find('#gantt-search').val()) return;
            $root.find('#gantt-search').val("");
            gantt_search = "";
            save_gantt_view();
            fetch_and_render_portfolio_gantt();
        });

        // Column toggles apply straight to the live chart — no refetch needed.
        $root.find('#gantt-column-checkboxes').on('change', '.gantt-col-cb', function() {
            gantt_visible_columns = new Set(
                $root.find('.gantt-col-cb:checked').map(function() { return $(this).val(); }).get()
            );
            save_gantt_view();
            apply_gantt_columns();
        });

        $root.find('#gantt-select-all-projects').on('change', function() {
            $root.find('.gantt-proj-cb').prop('checked', $(this).is(':checked'));
        });

        $root.find('#gantt-project-search, #gantt-customer-search, #global-project-search').on('keydown keyup keypress input', function(e) {
            e.stopPropagation();
            if (e.key === 'Enter') e.preventDefault();
        });

        $root.find('#gantt-project-search').on('input', function() {
            const val = $(this).val().toLowerCase();
            $root.find('.gantt-proj-filter-item').each(function() {
                $(this).toggle($(this).data('name').indexOf(val) !== -1);
            });
        });

        $root.find('#gantt-customer-search').on('input', function() {
            const val = $(this).val().toLowerCase();
            $root.find('#gantt-customer-checkboxes .pg-check').each(function() {
                $(this).toggle(String($(this).data('name')).indexOf(val) !== -1);
            });
        });

        $root.find('#apply-gantt-project-filters').on('click', function() {
            gantt_selected_projects.clear();
            const total = $root.find('.gantt-proj-cb').length;
            const checked = $root.find('.gantt-proj-cb:checked');
            if (checked.length < total) {
                checked.each(function() { gantt_selected_projects.add($(this).val()); });
                $root.find('#ganttProjectDropdown').text(`Projects (${checked.length})`);
            } else {
                $root.find('#ganttProjectDropdown').text('All Projects');
            }
            $root.find('#gantt-project-menu').removeClass('show');
            save_gantt_view();
            fetch_and_render_portfolio_gantt();
        });
    }

    function populate_projects_dropdown(projects) {
        const container = $root.find('#gantt-project-checkboxes');
        container.empty();

        const sorted = [...projects].sort((a, b) => (a.project_name || a.name).localeCompare(b.project_name || b.name));
        sorted.forEach((p) => {
            const isChecked = gantt_selected_projects.size === 0 || gantt_selected_projects.has(p.name);
            const label = sf.esc(p.project_name || p.name);
            container.append(`
                <label class="pg-check gantt-proj-filter-item" data-name="${label.toLowerCase()}">
                    <input type="checkbox" class="gantt-proj-cb" value="${sf.esc(p.name)}" ${isChecked ? 'checked' : ''}>
                    <span>${label}</span>
                </label>
            `);
        });

        const checked = $root.find('.gantt-proj-cb:checked').length;
        $root.find('#gantt-select-all-projects').prop('checked', sorted.length > 0 && checked === sorted.length);
    }

    function populate_customers_dropdown(customers) {
        const container = $root.find('#gantt-customer-checkboxes');
        container.empty();
        const unique = [...new Set((customers || []).filter(Boolean))].sort((a, b) => String(a).localeCompare(String(b)));
        unique.forEach((c) => {
            const checked = gantt_customer_filters.size === 0 || gantt_customer_filters.has(c);
            container.append(checkbox_row('gantt-customer-cb', c, checked));
        });
    }


    // ----- PORTFOLIO GANTT -----
    //
    // Rendered by the embeddable Gantt widget (erpnext_enhancements.gantt.mount)
    // in composite mode: Project Type groups -> Project rows -> Task subtrees
    // fetched lazily when a project's caret is opened. All data comes from the
    // permission-checked get_gantt_data endpoint. Read-only for now.

    const DEFAULT_GANTT_VIEW = "Week";

    const set_view_mode_button = (mode) => {
        $root.find('.view-mode-group button').removeClass('active btn-secondary').addClass('btn-outline-secondary');
        $root.find(`.view-mode-group button[data-view="${mode}"]`).addClass('active btn-secondary').removeClass('btn-outline-secondary');
    };

    const GANTT_VIEW_MODE_MAP = {
        "Quarter Day": "quarter_day",
        "Half Day": "half_day",
        "Day": "day",
        "Week": "week",
        "Month": "month",
    };

    // Colour key. Keep in sync with the pg-type-* rules in projects_dashboard.css:
    // project bars use the solid colour, their tasks a lighter shade of it.
    const GANTT_TYPE_COLORS = [
        { type: "Build", cls: "pg-type-build", color: "#1f6fb2" },
        { type: "Design", cls: "pg-type-design", color: "#7c4dbd" },
        { type: "Service", cls: "pg-type-service", color: "#2e9e5b" },
        { type: "Events", cls: "pg-type-events", color: "#d98324" },
        { type: "Delivery", cls: "pg-type-delivery", color: "#0f9aa8" },
    ];
    const GANTT_TYPE_CLASS = {};
    GANTT_TYPE_COLORS.forEach((t) => { GANTT_TYPE_CLASS[t.type] = t.cls; });

    // Task subtree loaded per project when its caret opens. Mirrors the retired
    // get_all_projects_for_gantt task query: open work only.
    const GANTT_TASK_CHILDREN = {
        doctype: "Task",
        link_field: "project",
        fields: { text: "subject", start: "exp_start_date", end: "exp_end_date", progress: "progress", parent: "parent_task" },
        filters: { status: ["not in", ["Completed", "Canceled"]] },
        extra_fields: ["status"],
        dependencies: "depends_on",
        order_by: "exp_start_date asc",
        lazy: true,
    };

    // ---- saved view (filters / zoom / expanded projects), per user ----------

    const GANTT_VIEW_KEY = "chb_portfolio_gantt_view_v1";

    function save_gantt_view() {
        try {
            localStorage.setItem(GANTT_VIEW_KEY, JSON.stringify({
                statuses: gantt_status_filters,
                types: [...gantt_type_filters],
                customers: [...gantt_customer_filters],
                projects: [...gantt_selected_projects],
                window_days: gantt_date_window,
                at_risk: gantt_at_risk,
                search: gantt_search,
                columns: [...gantt_visible_columns],
                zoom: $root.find('.view-mode-group button.active').data('view') || DEFAULT_GANTT_VIEW,
                expanded: [...gantt_expanded_projects],
            }));
        } catch (e) {
            // storage disabled/full — the view just won't persist
        }
    }

    function load_gantt_view() {
        let saved = null;
        try {
            saved = JSON.parse(localStorage.getItem(GANTT_VIEW_KEY) || "null");
        } catch (e) {
            saved = null;
        }
        if (!saved) return;
        if (Array.isArray(saved.statuses)) gantt_status_filters = saved.statuses;
        if (Array.isArray(saved.types)) gantt_type_filters = new Set(saved.types);
        if (Array.isArray(saved.customers)) gantt_customer_filters = new Set(saved.customers);
        if (Array.isArray(saved.projects)) gantt_selected_projects = new Set(saved.projects);
        if (Array.isArray(saved.expanded)) gantt_expanded_projects = new Set(saved.expanded);
        gantt_date_window = saved.window_days || "";
        gantt_at_risk = !!saved.at_risk;
        gantt_search = saved.search || "";
        if (Array.isArray(saved.columns)) gantt_visible_columns = new Set(saved.columns);
        if (saved.zoom) set_view_mode_button(saved.zoom);
    }

    function reset_gantt_view() {
        try { localStorage.removeItem(GANTT_VIEW_KEY); } catch (e) { /* ignore */ }
        gantt_status_filters = DEFAULT_GANTT_STATUSES.slice();
        gantt_type_filters = new Set();
        gantt_customer_filters = new Set();
        gantt_selected_projects = new Set();
        gantt_expanded_projects = new Set();
        gantt_date_window = "";
        gantt_at_risk = false;
        gantt_search = "";
        gantt_visible_columns = new Set(GANTT_OPTIONAL_COLUMNS.map((c) => c.key));
        set_view_mode_button(DEFAULT_GANTT_VIEW);
        init_gantt_filter_controls();
        fetch_and_render_portfolio_gantt();
    }

    // ---- config ------------------------------------------------------------

    function gantt_root_filters() {
        // Mirrors the retired get_all_projects_for_gantt scoping: active,
        // client-facing project types, never Canceled. NOTE: unlike that
        // endpoint (which read with get_all), the widget's get_gantt_data
        // enforces the caller's Project/Task read permissions.
        const filters = [
            ["is_active", "=", "Yes"],
            ["project_type", "in", gantt_type_filters.size ? [...gantt_type_filters] : PRIORITY_PROJECT_TYPES],
        ];
        if (gantt_status_filters.length) {
            filters.push(["status", "in", gantt_status_filters]);
        } else {
            filters.push(["status", "!=", "Canceled"]);
        }
        if (gantt_selected_projects.size > 0) {
            filters.push(["name", "in", [...gantt_selected_projects]]);
        }
        if (gantt_customer_filters.size > 0) {
            filters.push(["customer", "in", [...gantt_customer_filters]]);
        }
        if (gantt_date_window) {
            // overlap test: starts before the window ends AND ends after it
            // begins. Undated projects drop out, which is the point of the filter.
            const today = frappe.datetime.get_today();
            const until = frappe.datetime.add_days(today, parseInt(gantt_date_window, 10));
            filters.push(["expected_start_date", "<=", until]);
            filters.push(["expected_end_date", ">=", today]);
        }
        if (gantt_search) {
            filters.push(["project_name", "like", "%" + gantt_search + "%"]);
        }
        if (gantt_at_risk) {
            filters.push(["expected_end_date", "<", frappe.datetime.get_today()]);
            filters.push(["percent_complete", "<", 100]);
        }
        return filters;
    }

    // What the exported document says it is showing. A portfolio chart is
    // almost always filtered, and a PNG pasted into an email with no note of
    // the filters is actively misleading — it reads as "all our projects".
    function gantt_export_subtitle() {
        const parts = [];
        if (gantt_search) parts.push(__('Search: "{0}"', [gantt_search]));
        if (gantt_selected_projects.size > 0) {
            parts.push(__("{0} projects selected", [gantt_selected_projects.size]));
        }
        if (gantt_status_filters.length) parts.push(gantt_status_filters.join(", "));
        if (gantt_customer_filters.size > 0) {
            parts.push(__("{0} customers", [gantt_customer_filters.size]));
        }
        if (gantt_date_window) parts.push(__("next {0} days", [gantt_date_window]));
        if (gantt_at_risk) parts.push(__("at risk only"));
        return parts.length ? parts.join(" · ") : __("All active projects");
    }

    // What the export range dialog opens on, when the board's own date window
    // is set.
    //
    // The two are different things and stay different: the toolbar's "Next 90
    // days" decides which PROJECTS load (an overlap filter in the query, see
    // gantt_filters), while the export range decides what the exported page
    // covers — its calendar, and the child Tasks inside it, which that filter
    // never touches. But somebody who has narrowed the board to the next 90
    // days and then asks to export a range wants that same window, and having
    // to say so twice is the friction that gets a feature called fiddly.
    //
    // `to` is today + N - 1, so a 30-day window is thirty days and matches the
    // dialog's own "Next 30 days" preset exactly — the picker then opens on
    // that preset rather than on "Custom". The board filter's own comparison is
    // `<= today + N`, one day wider; what people read is the label on the
    // screen, and changing what the board shows is not this change's business.
    // 180 and 365 have no matching preset and open as Custom, which is honest.
    function gantt_export_seed_range() {
        const days = parseInt(gantt_date_window, 10);
        if (!days) return null;
        const today = frappe.datetime.get_today();
        return { from: today, to: frappe.datetime.add_days(today, days - 1) };
    }

    function gantt_widget_config() {
        const mode = $root.find('.view-mode-group button.active').data('view') || DEFAULT_GANTT_VIEW;
        return {
            doctype: "Project",
            fields: { text: "project_name", start: "expected_start_date", end: "expected_end_date", progress: "percent_complete" },
            filters: gantt_root_filters(),
            // Master Project where one is set, otherwise the project type
            group_by: ["custom_master_project", "project_type"],
            extra_fields: ["project_type", "status", "customer"],
            children: GANTT_TASK_CHILDREN,
            lazy_children: true,
            // Task rows only: Project bars are derived (expected_start/end are
            // read-only and recomputed from tasks by sync_project_dates_from_tasks),
            // and the widget never marks group rows editable.
            editable: { dates: true, progress: true },
            order_by: "expected_start_date asc",
            limit: 1000,
            today: true, // today column + open-at-today default (block owns the button)
            tooltip: true,
            zoom: GANTT_VIEW_MODE_MAP[mode] || "month",
            columns: gantt_columns(),
            gantt: { grid_width: gantt_grid_width() },
            templates: {
                task_class: portfolio_row_class,
                grid_row_class: portfolio_row_class,
            },
            on_task_expand: (id, task) => load_project_tasks(id, task),
            on_task_collapse: (id) => {
                gantt_expanded_projects.delete(id);
                save_gantt_view();
            },
            on_task_click: (id, task) => {
                // Group rows (G::) are synthetic buckets — clicking one should
                // only expand/collapse, never open the Project Type document.
                if (String(id).indexOf("G::") === 0) return;
                if (task && task.ref_doctype && task.ref_name) {
                    frappe.set_route("Form", task.ref_doctype, task.ref_name);
                }
            },
        };
    }

    // ---- grid columns ------------------------------------------------------

    const fmt_date = (value) => (value ? frappe.datetime.str_to_user(String(value).split(" ")[0]) : "");

    // The API's end_date is EXCLUSIVE (a date-only end is pushed to midnight of
    // the next day), so show the inclusive day the user actually entered.
    function inclusive_end(task) {
        if (!task.end_date) return "";
        const d = new Date(task.end_date.getTime ? task.end_date.getTime() : task.end_date);
        if (isNaN(d)) return "";
        if (d.getHours() === 0 && d.getMinutes() === 0) d.setDate(d.getDate() - 1);
        return frappe.datetime.str_to_user(moment(d).format("YYYY-MM-DD"));
    }

    const is_narrow = () => window.innerWidth < 992;

    function gantt_columns() {
        const optional = [
            { name: "project_type", label: "Type", width: 70, align: "center", template: (t) => t.project_type || "" },
            { name: "start_date", label: "Start", width: 78, align: "center", template: (t) => (t.start_date ? fmt_date(moment(t.start_date).format("YYYY-MM-DD")) : "") },
            { name: "end_date", label: "End", width: 78, align: "center", template: inclusive_end },
            { name: "progress", label: "%", width: 44, align: "center", template: (t) => (typeof t.progress === "number" ? Math.round(t.progress * 100) + "%" : "") },
        ].filter((c) => gantt_visible_columns.has(c.name));
        return [
            { name: "text", label: "Project / Task", tree: true, width: is_narrow() ? 150 : 220, resize: true },
            ...optional,
        ];
    }

    // Sized from the columns actually shown, so a phone is not left with a
    // grid wider than its screen and no room for the chart.
    function gantt_grid_width() {
        return gantt_columns().reduce((sum, c) => sum + (c.width || 80), 0) + 16;
    }

    // Columns can change without refetching — rebuild them on the live chart.
    function apply_gantt_columns() {
        if (!portfolio_gantt_widget || !portfolio_gantt_widget.gantt) return;
        const g = portfolio_gantt_widget.gantt;
        g.config.columns = gantt_columns();
        g.config.grid_width = gantt_grid_width();
        g.render();
    }

    // ---- row styling -------------------------------------------------------

    // Composite ids are prefixed G:: (group) / P:: (project) / C:: (task) by
    // get_gantt_data. Projects take their project_type colour; their tasks take
    // a lighter shade of the same colour (stamped in load_project_tasks).
    // Styles live in projects_dashboard.css.
    function portfolio_row_class(start, end, task) {
        const id = String(task.id);
        const classes = [];
        if (task.ee_placeholder) return "pg-placeholder";
        if (id.indexOf("G::") === 0) {
            classes.push("pg-master");
        } else if (id.indexOf("P::") === 0) {
            classes.push("pg-project", GANTT_TYPE_CLASS[task.project_type] || "pg-type-other");
        } else {
            classes.push("pg-task", GANTT_TYPE_CLASS[task.ee_project_type] || "pg-type-other");
        }
        if (is_overdue(task)) classes.push("pg-overdue");
        return classes.join(" ");
    }

    function is_overdue(task) {
        if (!task.end_date || String(task.id).indexOf("G::") === 0) return false;
        if (task.status === "Completed" || task.progress >= 1) return false;
        return task.end_date < new Date();
    }

    function render_gantt_legend() {
        const $legend = $root.find('#gantt-legend');
        if (!$legend.length) return;
        let html = '<span class="pg-legend-label">Project type:</span>';
        GANTT_TYPE_COLORS.forEach((t) => {
            html += `<span class="pg-legend-item"><i class="pg-swatch" style="background:${t.color}"></i>${sf.esc(t.type)}</span>`;
        });
        html += '<span class="pg-legend-item"><i class="pg-swatch pg-swatch-task"></i>Tasks (lighter shade of their project)</span>';
        html += '<span class="pg-legend-item"><i class="pg-swatch pg-swatch-overdue"></i>Past its end date</span>';
        $legend.html(html);
    }

    // ---- lazy task loading -------------------------------------------------

    // Fetch ONE project's tasks when its caret is opened. Reuses the same
    // composite config narrowed to that project, then keeps only the C:: rows —
    // the group/project rows are already on the chart.
    async function load_project_tasks(row_id, task) {
        gantt_expanded_projects.add(row_id);
        save_gantt_view();
        if (!task || !task.ref_name || gantt_loaded_projects.has(row_id)) return;
        gantt_loaded_projects.add(row_id);

        const cfg = gantt_widget_config();
        cfg.filters = [["name", "=", task.ref_name]];
        cfg.children = Object.assign({}, GANTT_TASK_CHILDREN, { lazy: false });
        try {
            const r = await frappe.call({
                method: "erpnext_enhancements.api.gantt.get_gantt_data",
                args: { config: {
                    doctype: cfg.doctype,
                    fields: cfg.fields,
                    filters: cfg.filters,
                    group_by: cfg.group_by,
                    extra_fields: cfg.extra_fields,
                    children: cfg.children,
                    order_by: cfg.order_by,
                    limit: 1,
                } },
            });
            const data = (r && r.message) || { tasks: [], links: [] };
            const child_rows = data.tasks.filter((t) => String(t.id).indexOf("C::") === 0);
            // stamp the parent project's type so tasks can be shaded to match
            child_rows.forEach((t) => { t.ee_project_type = task.project_type; });
            if (portfolio_gantt_widget && !portfolio_gantt_widget.destroyed) {
                // pass the row id so its "Loading…" placeholder is retired
                const added = portfolio_gantt_widget.add_rows(child_rows, data.links, row_id);
                if (!added && !child_rows.length) {
                    frappe.show_alert({ message: __("No scheduled tasks for {0}", [task.text]), indicator: "blue" });
                }
            }
        } catch (err) {
            gantt_loaded_projects.delete(row_id); // let the user try again
            console.error("Portfolio Gantt: loading tasks failed", err);
        }
    }

    // ---- render ------------------------------------------------------------

    async function fetch_and_render_portfolio_gantt() {
        const container = $root.find('#dashboard-content');
        if (!window.erpnext_enhancements || !erpnext_enhancements.gantt) {
            sf.state.render(container[0], "error", {
                title: __("The Gantt widget is not loaded. Please refresh the page."),
            });
            return;
        }
        let host = container.find('.pg-widget-host')[0];
        if (!host) {
            // Another tab replaced #dashboard-content. Destroy the orphaned
            // widget BEFORE dropping the reference: the mount registry keys on
            // the (now detached) host element, so a new mount on a new host
            // would never clean it up — each leaked DHTMLX instance keeps live
            // document listeners and a polling interval forever.
            if (portfolio_gantt_widget) {
                portfolio_gantt_widget.destroy();
            }
            portfolio_gantt_widget = null;
            container.empty();
            host = $('<div class="pg-widget-host"></div>').appendTo(container)[0];
        }
        // a reload discards loaded subtrees; they are re-fetched on re-expand
        gantt_loaded_projects.clear();
        try {
            if (portfolio_gantt_widget && !portfolio_gantt_widget.destroyed) {
                // toolbar state changed: rebuild the config in place and refetch
                Object.assign(portfolio_gantt_widget.config, gantt_widget_config());
                await portfolio_gantt_widget.refresh();
            } else {
                portfolio_gantt_widget = erpnext_enhancements.gantt.mount(host, gantt_widget_config());
                await portfolio_gantt_widget.ready;
            }
            render_gantt_legend();
            refresh_gantt_filter_options();
            restore_expanded_projects();
        } catch (err) {
            // the widget shows its own error overlay
            console.error("Portfolio Gantt:", err);
        }
    }

    // Re-open the projects the user had expanded before the reload.
    function restore_expanded_projects() {
        if (!portfolio_gantt_widget || !portfolio_gantt_widget.gantt) return;
        const g = portfolio_gantt_widget.gantt;
        [...gantt_expanded_projects].forEach((id) => {
            if (g.isTaskExists(id)) {
                g.open(id); // fires onTaskOpened -> load_project_tasks
            }
        });
    }

    // The pickers list every project/customer the UNFILTERED portfolio query
    // returns; a narrowed fetch must not shrink the option lists, or an
    // unchecked entry could never be re-checked.
    function refresh_gantt_filter_options() {
        const narrowed = gantt_selected_projects.size > 0 || gantt_customer_filters.size > 0;
        if (!narrowed) {
            const data = portfolio_gantt_widget && portfolio_gantt_widget.data;
            if (!data) return;
            const roots = data.tasks.filter((t) => String(t.id).indexOf("P::") === 0);
            populate_projects_dropdown(roots.map((t) => ({ name: t.ref_name, project_name: t.text })));
            populate_customers_dropdown(roots.map((t) => t.customer));
            return;
        }
        // a light roots-only query, without the project/customer narrowing, so
        // the option lists keep tracking the other filters
        const cfg = gantt_widget_config();
        const filters = cfg.filters.filter((f) => f[0] !== "name" && f[0] !== "customer");
        frappe.call({
            method: "erpnext_enhancements.api.gantt.get_gantt_data",
            args: { config: {
                doctype: cfg.doctype,
                fields: cfg.fields,
                filters: filters,
                extra_fields: cfg.extra_fields,
                order_by: cfg.order_by,
                limit: cfg.limit,
            } },
        }).then((r) => {
            const tasks = (r.message && r.message.tasks) || [];
            // single-source response: ids ARE the project names
            populate_projects_dropdown(tasks.map((t) => ({ name: t.id, project_name: t.text })));
            populate_customers_dropdown(tasks.map((t) => t.customer));
        }).catch(() => {});
    }


    // ----- HELPERS & OTHER RENDERERS -----

    function get_priority_weight(priority) {
        if (!priority) return 100; 
        let p = String(priority).trim();
        if (p.toLowerCase() === "not assigned") return 100;
        if (p.toLowerCase() === "repair visit") return 101;
        if (p.toLowerCase() === "maintenance") return 102;
        let num = parseInt(p, 10);
        if (!isNaN(num)) return num; 
        return 200; 
    }

    // A rank as a pill: the company rank filled (navy in light, sky in dark), the stream
    // rank an outline. Named values (Maintenance, Repair Visit, Not Assigned) are muted
    // text: a rank is a number, and a word is not a rank. No colour scale, so a 1 and a
    // 30 read the same way: by the number.
    function rank_html(priority, kind) {
        const p = String(priority === null || priority === undefined ? "" : priority).trim();
        if (!p || p.toLowerCase() === "not assigned") return '<span class="pd-named">Not Assigned</span>';
        if (isNaN(parseInt(p, 10))) return `<span class="pd-named">${sf.esc(p)}</span>`;
        return `<span class="pd-rank${kind === "stream" ? " pd-rank-outline" : ""}">${sf.esc(p)}</span>`;
    }

    function build_editable_priority_cell(project_name, field, current_val, options_array, col_key, kind) {
        let opts_html = '<option value="">Not Assigned</option>' +
            options_array.map(opt => `<option value="${sf.esc(opt)}" ${opt === current_val ? 'selected' : ''}>${sf.esc(opt)}</option>`).join('');

        return `
            <td class="editable-priority dashcol dashcol-${col_key}" data-project="${sf.esc(project_name)}" data-field="${field}" data-kind="${kind}">
                <div class="static-view" title="Click to edit">
                    ${rank_html(current_val, kind)}
                </div>
                <select class="edit-view" style="display: none;" aria-label="${kind === "stream" ? "Value Stream Priority" : "Company Priority"}">
                    ${opts_html}
                </select>
            </td>
        `;
    }

    async function auto_save_field(project_name, field, value, cell_element) {
        cell_element.css({'opacity': '0.5', 'pointer-events': 'none'});
        try {
            let res = await api_call('update_project_details', { project_name: project_name, field: field, value: value });
            if (res.message && res.message.status === 'success') {
                frappe.show_alert({message: 'Changes Saved', indicator: 'green'});
                let p = project_data.find(proj => proj.name === project_name);
                if(p) p[field] = value;
            } else {
                throw new Error(res.message.message || "Failed to save");
            }
        } catch (e) {
            frappe.show_alert({message: e.message || 'Network error while saving', indicator: 'red'});
            render_current_tab(); 
        } finally {
            cell_element.css({'opacity': '', 'pointer-events': ''});
        }
    }

    function th(col_name, label, title="", extra_cls="") {
        let state = sort_state[current_tab];
        let cls = "sortable-header dashcol dashcol-" + col_name;
        if (state && state.col === col_name) {
            cls += " active-sort sort-" + state.order;
        }
        if (extra_cls) cls += " " + extra_cls;
        return `<th class="${cls}" data-sort="${col_name}" title="${sf.esc(title)}">${label}</th>`;
    }

    // One table for every list tab: the shared style, fixed layout for the resizer.
    const table_shell = (head_html) => $(`
        <table class="pd-table dashboard-resizable-table">
            <thead><tr>${head_html}</tr></thead>
            <tbody></tbody>
        </table>
    `);
    const table_wrap = () => $('<div class="pd-table-wrap table-responsive"></div>');

    // A group header row inside the table (Group by stream; the Internal tab's master
    // projects): the stream's pillar edge down its left side, a muted note after it.
    // The edge is the pillar's themed chip edge (sky-200 for Build and Neutral in dark,
    // where their opening stops sink into the navy card). Spelled out per tone so each
    // token the block reads is one sf_tokens.bundle.css defines.
    const GROUP_EDGE = {
        design: "var(--sf-chip-edge-design)",
        build: "var(--sf-chip-edge-build)",
        service: "var(--sf-chip-edge-service)",
        rent: "var(--sf-chip-edge-rent)",
        neutral: "var(--sf-chip-edge-neutral)",
    };
    function group_row(label, note, pillar, colspan) {
        const edge = `--pd-group-color: ${GROUP_EDGE[pillar] || GROUP_EDGE.neutral}`;
        return `<tr class="pd-group" style="${edge}"><td colspan="${colspan}">${sf.esc(label)}${note ? `<span>${sf.esc(note)}</span>` : ""}</td></tr>`;
    }

    function bind_sortable_headers(table) {
        table.find('.sortable-header').on('click', function(e) {
            e.preventDefault();
            e.stopPropagation();
            
            let sort_col = $(this).attr('data-sort');
            let state = sort_state[current_tab];
            
            if (state.col === sort_col) {
                state.order = state.order === 'asc' ? 'desc' : 'asc';
            } else {
                state.col = sort_col;
                // Dates read best newest-first; text columns A->Z
                state.order = sort_col === 'completed_on' ? 'desc' : 'asc';
            }
            // The person's own choice now: the Group toggle leaves it alone.
            state.auto = false;
            save_sort_state();
            render_current_tab();
        });
    }

    // The group header rows (Group by stream; the Internal tab's master projects) span the
    // columns on show. The Columns menu hides cells by class, and a colspan wider than the
    // visible columns adds phantom columns, which take a share of the width under the fixed
    // table layout. Counted from the tab's selector, and set again when a column is toggled.
    function visible_column_count(tab) {
        const selector = column_selectors[tab];
        if (!selector || !Array.isArray(selector.columns) || typeof selector.is_hidden !== "function") return 1;
        return Math.max(1, selector.columns.filter((c) => !selector.is_hidden(c.key)).length);
    }
    function fit_group_rows(container, tab) {
        container.find('tr.pd-group > td').attr('colspan', String(visible_column_count(tab)));
    }

    // The Priority Overview's columns. Budget replaced Spend % (v1.781.0): Spend % was
    // estimated_costing over custom_project_dollar_amount, and estimated_costing is 0 on
    // every active project on prod, so the column had only ever shown a dash.
    function priority_head() {
        return [
            th('project_name', 'Project Name'),
            project_id_th,
            th('project_type', 'Type'),
            th('company_priority', 'Company Priority', 'Click a rank to change it'),
            th('project_priority', 'Value Stream Priority', 'Rank within the stream; click to change it'),
            th('percent_complete', 'Completion'),
            th('expected_end', 'Expected End'),
            th('budget', 'Budget', 'The project dollar amount', 'pd-num'),
        ].join('');
    }

    function priority_row(p) {
        const end = date_part(p.expected_end_date);
        const late = is_past_due(p) ? '<span class="pd-late">Past due</span>' : '';
        const end_html = end ? `${sf.esc(fmt_date(end))}${late}` : '<span class="pd-dash">—</span>';
        const budget = budget_of(p);
        return `
            <tr class="pd-row">
                ${name_cells(p)}
                <td class="dashcol dashcol-project_type">${type_chip(p)}</td>
                ${build_editable_priority_cell(p.name, 'custom_company_priority', p.custom_company_priority, priority_options.company_priority || [], 'company_priority', 'company')}
                ${build_editable_priority_cell(p.name, 'custom_project_priority', p.custom_project_priority, priority_options.project_priority || [], 'project_priority', 'stream')}
                ${completion_cell(p, 'percent_complete')}
                <td class="dashcol dashcol-expected_end pd-due">${end_html}</td>
                <td class="dashcol dashcol-budget pd-num">${budget ? sf.esc(fmt_money(budget)) : '<span class="pd-dash">—</span>'}</td>
            </tr>
        `;
    }

    // Click a rank to change it: the select takes the cell's place, saves on change.
    function bind_editable_priorities(table) {
        table.find(".editable-priority").each((_, cellEl) => {
            const cell = $(cellEl);
            const select = cell.find("select.edit-view");
            const staticView = cell.find(".static-view");

            staticView.on("click", (e) => {
                e.stopPropagation();
                table.find(".edit-view").hide();
                table.find(".static-view").show();
                staticView.hide();
                select.show().focus();
            });

            select.on("blur", () => {
                setTimeout(() => {
                    select.hide();
                    staticView.show();
                }, 150);
            });

            select.on("change", () => {
                const val = select.val();
                staticView.html(rank_html(val, cell.data('kind')));
                select.hide();
                staticView.show();
                auto_save_field(cell.data('project'), cell.data('field'), val, cell);
            });
        });
    }

    // One table: flat, or with a header row per stream when `groups` is given
    // ([{ stream, projects }], already ordered).
    function build_priority_table(projects, groups) {
        const wrapper = table_wrap();
        const table = table_shell(priority_head());
        const tbody = table.find('tbody');
        if (groups) {
            groups.forEach((g) => {
                const ranked = g.projects.filter(is_ranked).length;
                const note = __("{0} projects · {1} ranked", [g.projects.length, ranked]);
                tbody.append(group_row(g.stream, note, pillar_of(g.stream), visible_column_count('priority-overview')));
                g.projects.forEach((p) => tbody.append(priority_row(p)));
            });
        } else {
            projects.forEach((p) => tbody.append(priority_row(p)));
        }
        bind_editable_priorities(table);
        bind_sortable_headers(table);
        wrapper.append(table);
        return wrapper;
    }

    // The sort for the Priority Overview's columns. Blank dates sink either way.
    function compare_priority_rows(a, b, state) {
        let diff = 0;
        if (state.col === 'project_name') {
            diff = String(a.project_name || "").localeCompare(String(b.project_name || ""));
        } else if (state.col === 'project_type') {
            diff = compare_value_streams(stream_of(a), stream_of(b));
        } else if (state.col === 'company_priority') {
            diff = get_priority_weight(a.custom_company_priority) - get_priority_weight(b.custom_company_priority);
        } else if (state.col === 'project_priority') {
            diff = get_priority_weight(a.custom_project_priority) - get_priority_weight(b.custom_project_priority);
        } else if (state.col === 'percent_complete') {
            diff = pct_of(a) - pct_of(b);
        } else if (state.col === 'expected_end') {
            const ea = date_part(a.expected_end_date), eb = date_part(b.expected_end_date);
            if (!ea && eb) return 1;
            if (ea && !eb) return -1;
            diff = ea.localeCompare(eb);
        } else if (state.col === 'budget') {
            diff = budget_of(a) - budget_of(b);
        }
        if (diff === 0 && state.col !== 'project_name') {
            diff = String(a.project_name || "").localeCompare(String(b.project_name || ""));
        }
        return state.order === 'asc' ? diff : -diff;
    }

    // The rows the tile and the Ranked-only box leave; the stream chips count these.
    function overview_candidates() {
        const tile = TILE_TESTS[tile_filter] || TILE_TESTS.active;
        return active_pool().filter((p) => tile(p) && (!overview.ranked_only || is_ranked(p)));
    }

    function render_stream_chips(candidates) {
        $root.find('[data-stream-count=""]').text(String(candidates.length));
        STREAM_CHIPS.forEach((stream) => {
            $root.find(`[data-stream-count="${stream}"]`).text(String(candidates.filter((p) => stream_of(p) === stream).length));
        });
        // All is pressed exactly when no stream is; each stream chip shows its own state.
        $root.find('.pd-fchip[data-stream=""]').attr('aria-pressed', overview.streams.length ? 'false' : 'true');
        STREAM_CHIPS.forEach((stream) => {
            $root.find(`.pd-fchip[data-stream="${stream}"]`).attr('aria-pressed', overview.streams.includes(stream) ? 'true' : 'false');
        });
        $root.find('#pd-ranked-only').prop('checked', overview.ranked_only);
        $root.find('#pd-group-by-stream').prop('checked', overview.group);
    }

    function render_priority_overview() {
        let container = $root.find('#dashboard-content');
        container.empty();
        render_column_toolbar(container);

        const state = sort_state['priority-overview'];
        const candidates = overview_candidates();
        render_stream_chips(candidates);

        if (!active_pool().length) {
            empty_panel(container, __("No active projects."));
            return;
        }
        // The union of the pressed streams; none pressed is every stream (All).
        const projects_to_show = overview.streams.length
            ? candidates.filter((p) => overview.streams.includes(stream_of(p)))
            : candidates.slice();
        if (!projects_to_show.length) {
            empty_panel(container, __("No projects match these filters."));
            return;
        }

        projects_to_show.sort((a, b) => compare_priority_rows(a, b, state));

        if (overview.group) {
            const by_stream = {};
            projects_to_show.forEach((p) => {
                const stream = stream_of(p);
                if (!by_stream[stream]) by_stream[stream] = [];
                by_stream[stream].push(p);
            });
            const groups = Object.keys(by_stream).sort(compare_value_streams).map((stream) => ({ stream, projects: by_stream[stream] }));
            container.append(build_priority_table(projects_to_show, groups));
        } else {
            container.append(build_priority_table(projects_to_show));
        }

        column_selectors['priority-overview'].apply(container);
        apply_column_resizing(container);
    }

    // ----- PRIORITY OVERVIEW FILTERS: stream chips, Ranked only, Group by stream -----

    // A stream chip toggles its stream in the set, so Build then Service shows both; All
    // clears the set, and so does unpressing the last stream. The set is kept in the bar's
    // own order whichever way it was built, so the saved value reads the same either way.
    $root.find('.pd-fchip').on('click', function() {
        const stream = $(this).attr('data-stream') || "";
        if (!stream) {
            overview.streams = [];
        } else if (overview.streams.includes(stream)) {
            overview.streams = overview.streams.filter((s) => s !== stream);
        } else {
            overview.streams = STREAM_CHIPS.filter((s) => s === stream || overview.streams.includes(s));
        }
        save_overview();
        if (current_tab === "priority-overview") render_current_tab();
    });

    $root.find('#pd-ranked-only').on('change', function() {
        overview.ranked_only = $(this).is(':checked');
        save_overview();
        if (current_tab === "priority-overview") render_current_tab();
    });

    // Grouping orders each stream by its Value Stream Priority (the pick), so switching it
    // on moves the sort from the flat default (company rank) to the stream rank, and
    // switching it off moves it back — while the sort is the page's own (`auto`). A column
    // a person clicked, Company Priority or Value Stream Priority included, is left alone,
    // in the direction they chose; the swap itself never touches the direction either.
    $root.find('#pd-group-by-stream').on('change', function() {
        overview.group = $(this).is(':checked');
        const state = sort_state['priority-overview'];
        const own = overview.group ? 'project_priority' : 'company_priority';
        if (state.auto && state.col !== own) {
            state.col = own;
            save_sort_state();
        }
        save_overview();
        if (current_tab === "priority-overview") render_current_tab();
    });

    // The Internal tab: one table, a header row per master project (the same group row
    // the Priority Overview draws), status and priority as selects that save on change.
    function internal_row(p) {
        const status_html = `<select class="pd-select project-inline-edit" data-field="status" data-project="${sf.esc(p.name)}" aria-label="Status">
            ${status_options.map(s => `<option value="${sf.esc(s)}" ${p.status === s ? 'selected' : ''}>${sf.esc(s)}</option>`).join('')}
        </select>`;

        const priority_opts = priority_options.project_priority || [];
        const priority_html = `<select class="pd-select project-inline-edit" data-field="custom_project_priority" data-project="${sf.esc(p.name)}" aria-label="Priority">
            <option value="">Not Assigned</option>
            ${priority_opts.map(opt => `<option value="${sf.esc(opt)}" ${p.custom_project_priority === opt ? 'selected' : ''}>${sf.esc(opt)}</option>`).join('')}
        </select>`;

        return `
            <tr class="pd-row">
                ${name_cells(p)}
                <td class="dashcol dashcol-status">${status_html}</td>
                <td class="dashcol dashcol-custom_project_priority">${priority_html}</td>
                ${completion_cell(p, 'percent_complete')}
                <td class="dashcol dashcol-project_user">${p.project_user ? sf.esc(p.project_user) : '<span class="pd-muted">Unassigned</span>'}</td>
            </tr>
        `;
    }

    function build_internal_table(groups) {
        const wrapper = table_wrap();
        const table = table_shell([
            th('project_name', 'Project Name'),
            project_id_th,
            th('status', 'Status'),
            th('custom_project_priority', 'Priority'),
            th('percent_complete', '% Complete'),
            th('project_user', 'Assigned To'),
        ].join(''));
        const tbody = table.find('tbody');

        groups.forEach((g) => {
            tbody.append(group_row(g.master, __("{0} projects", [g.projects.length]), "neutral", visible_column_count('active-internal-projects')));
            g.projects.forEach((p) => tbody.append(internal_row(p)));
        });

        table.find('.project-inline-edit').on('change', function() {
            let select = $(this);
            auto_save_field(select.data('project'), select.data('field'), select.val(), select.closest('td'));
        });

        bind_sortable_headers(table);
        wrapper.append(table);
        return wrapper;
    }

    function render_active_internal() {
        let container = $root.find('#dashboard-content');
        container.empty();
        render_column_toolbar(container);

        let state = sort_state['active-internal-projects'];
        // active_pool(), so this tab and the Internal chip count the same projects.
        let internal_projects = active_pool().filter(p => INTERNAL_PROJECT_TYPES.includes(p.project_type));
        if (!internal_projects.length) {
            empty_panel(container, __("No active internal projects."));
            return;
        }

        let groups = {};
        internal_projects.forEach(p => {
            let master = p.custom_master_project || "Independent Projects";
            if (!groups[master]) groups[master] = [];
            groups[master].push(p);
        });

        let sorted_masters = Object.keys(groups).sort((a, b) => {
            if (a === "Independent Projects") return 1;
            if (b === "Independent Projects") return -1;
            return a.localeCompare(b);
        });

        const ordered = sorted_masters.map((master) => ({
            master,
            projects: groups[master].sort((a, b) => {
                let diff = 0;
                if (state.col === 'project_name') diff = String(a.project_name||"").localeCompare(String(b.project_name||""));
                else if (state.col === 'status') diff = String(a.status||"").localeCompare(String(b.status||""));
                else if (state.col === 'custom_project_priority') diff = get_priority_weight(a.custom_project_priority) - get_priority_weight(b.custom_project_priority);
                else if (state.col === 'percent_complete') diff = pct_of(a) - pct_of(b);
                else if (state.col === 'project_user') diff = String(a.project_user||"").localeCompare(String(b.project_user||""));
                if (diff === 0 && state.col !== 'project_name') diff = String(a.project_name||"").localeCompare(String(b.project_name||""));
                return state.order === 'asc' ? diff : -diff;
            }),
        }));
        container.append(build_internal_table(ordered));

        column_selectors['active-internal-projects'].apply(container);
        apply_column_resizing(container);
    }

    function render_completed_projects() {
        let container = $root.find('#dashboard-content');
        container.empty();
        render_column_toolbar(container);

        let state = sort_state['completed-projects'];
        let completed_projects = project_data.filter(p => p.is_active === "No");

        completed_projects.sort((a, b) => {
            let diff = 0;
            if (state.col === 'project_name') diff = String(a.project_name||"").localeCompare(String(b.project_name||""));
            else if (state.col === 'status') diff = String(a.status||"").localeCompare(String(b.status||""));
            else if (state.col === 'project_type') diff = String(a.project_type||"").localeCompare(String(b.project_type||""));
            else if (state.col === 'project_user') diff = String(a.project_user||"").localeCompare(String(b.project_user||""));
            else if (state.col === 'completed_on') {
                // Projects without a completion date sink to the bottom either way
                if (!a.completed_on && b.completed_on) return 1;
                if (a.completed_on && !b.completed_on) return -1;
                diff = String(a.completed_on||"").localeCompare(String(b.completed_on||""));
            }

            if (diff === 0 && state.col !== 'project_name') diff = String(a.project_name||"").localeCompare(String(b.project_name||""));
            return state.order === 'asc' ? diff : -diff;
        });

        const wrapper = table_wrap();
        const table = table_shell([
            th('project_name', 'Project Name'),
            project_id_th,
            th('status', 'Status'),
            th('project_type', 'Type'),
            th('project_user', 'Assigned To'),
            th('completed_on', 'Completed On', 'When the project was marked inactive'),
        ].join(''));

        completed_projects.forEach(p => {
            // The status word in a kit chip: finished and paid is good, the rest neutral.
            const status_tone = p.status === 'Completed' || p.status === 'Paid' ? 'good' : 'neutral';

            table.find('tbody').append(`
                <tr class="pd-row">
                    ${name_cells(p)}
                    <td class="dashcol dashcol-status">${sf.chip(p.status, status_tone)}</td>
                    <td class="dashcol dashcol-project_type">${type_chip(p)}</td>
                    <td class="dashcol dashcol-project_user pd-muted">${sf.esc(p.project_user || "Unassigned")}</td>
                    <td class="dashcol dashcol-completed_on">${p.completed_on ? sf.esc(frappe.datetime.str_to_user(p.completed_on)) : '<span class="pd-dash">—</span>'}</td>
                </tr>
            `);
        });

        bind_sortable_headers(table);
        wrapper.append(table);

        if (completed_projects.length === 0) empty_panel(container, __("No completed projects found."));
        else {
            container.append(wrapper);
            column_selectors['completed-projects'].apply(container);
            apply_column_resizing(container);
        }
    }

    // Summary tab — a native Projects-module overview computed client-side from
    // the already-fetched project_data (no extra server call). Number cards + CSS
    // bar breakdowns; deliberately no frappe.Chart, whose JS-injected styles don't
    // cross into this block's shadow root. Styled from the tokens like the tables.
    // The four tiles sit above the cards: they are the static #pd-tiles in the shell,
    // shown by show_tab_controls on this tab, never drawn into #dashboard-content, so
    // their click binding survives this render and a panel is never drawn over them.
    function build_breakdown(title, obj, full) {
        const labels = Object.keys(obj);
        const max = Math.max(1, ...labels.map(l => obj[l]));
        let rows = "";
        labels.forEach(l => {
            const v = obj[l];
            const pct = Math.round((v / max) * 100);
            rows += `
                <div class="pd-brow">
                    <div class="pd-brow-l">
                        <span>${sf.esc(l)}</span>
                        <span>${v}</span>
                    </div>
                    <div class="pd-brow-bar" aria-hidden="true"><i style="width: ${pct}%"></i></div>
                </div>`;
        });
        if (!labels.length) rows = '<div class="pd-muted">No data</div>';
        return `
            <section class="pd-breakdown${full ? ' pd-breakdown-full' : ''}">
                <h3>${sf.esc(title)}</h3>
                ${rows}
            </section>`;
    }

    function render_dashboard() {
        let container = $root.find('#dashboard-content');
        container.empty();

        const today = frappe.datetime.get_today();
        // active_pool(), so Active Projects and Overdue agree with the tiles.
        const active = active_pool();
        const total_active = active.length;

        let overdue = 0, pct_sum = 0, open_tasks = 0;
        const by_status = {}, by_type = {};
        const buckets = { "0–25%": 0, "25–50%": 0, "50–75%": 0, "75–99%": 0, "100%": 0 };

        active.forEach(p => {
            const pc = parseFloat(p.percent_complete) || 0;
            pct_sum += pc;
            if (p.expected_end_date && p.expected_end_date < today && pc < 100) overdue++;
            if (pc >= 100) buckets["100%"]++;
            else if (pc >= 75) buckets["75–99%"]++;
            else if (pc >= 50) buckets["50–75%"]++;
            else if (pc >= 25) buckets["25–50%"]++;
            else buckets["0–25%"]++;
            const s = p.status || "Unknown"; by_status[s] = (by_status[s] || 0) + 1;
            const t = p.project_type || "Unassigned"; by_type[t] = (by_type[t] || 0) + 1;
            open_tasks += Math.max(0, (parseInt(p.total_tasks) || 0) - (parseInt(p.completed_tasks) || 0));
        });

        const avg_complete = total_active ? Math.round((pct_sum / total_active) * 10) / 10 : 0;
        const completed = project_data.filter(p => p.is_active === "No").length;
        const masters = new Set(project_data.map(p => p.custom_master_project).filter(Boolean));

        // The numbers in the display face, the strong ink; only Overdue is coloured, in
        // the danger red, and it carries its word.
        const cards = [
            { label: "Active Projects", value: total_active },
            { label: "Overdue", value: overdue, bad: true },
            { label: "Avg % Complete", value: avg_complete + "%" },
            { label: "Open Tasks", value: open_tasks },
            { label: "Master Projects", value: masters.size },
            { label: "Completed", value: completed }
        ];

        let cardRow = $('<div class="pd-cards"></div>');
        cards.forEach(c => {
            cardRow.append(`
                <section class="pd-card">
                    <div class="pd-card-l">${sf.esc(c.label)}</div>
                    <div class="pd-card-n${c.bad ? ' pd-card-n-bad' : ''}">${sf.esc(c.value)}</div>
                </section>
            `);
        });
        container.append(cardRow);

        let chartRow = $('<div class="pd-breakdowns"></div>');
        chartRow.append(build_breakdown("Active Projects by Status", by_status, false));
        chartRow.append(build_breakdown("Active Projects by Type", by_type, false));
        chartRow.append(build_breakdown("Active Projects by Completion", buckets, true));
        container.append(chartRow);

        if (total_active === 0) {
            empty_panel(container, __("No active projects."));
        }
    }

    // ----- PRODUCTS TAB (v1.824.0) -----
    //
    // The operations manager, 2026-11-18: a product sale is a Sales Order, not a Project; the Stillwater
    // E-Stop first, control panels and the rest after. Four sections, for the electrical designer, the CEO, the account executive
    // and him: the order board, the sales pipeline, stock and shortages, and the control panel
    // projects. One answer, get_products_data, on its own ticket (products_turns), so a project
    // refresh landing in between never retires it and it never retires the projects. What is a
    // product and which stage an order is in are decided on the server
    // (erpnext_enhancements/product_orders.py); this block only draws them.

    // The product lines, in chip order: product_orders.LINES. And the board's stages, left to
    // right: product_orders.STAGES (their words come with the answer).
    const PRODUCT_LINES = ["E-Stops", "Control Panels", "Other"];
    const PRODUCT_STAGES = ["ordered", "building", "testing", "ready", "delivered"];
    const STAGE_WORDS = { ordered: "Ordered / Paid", building: "Building", testing: "Testing", ready: "Ready", delivered: "Delivered" };
    // The group row's edge per stage, from the pillar tones the Overview's group rows use.
    const STAGE_PILLAR = { ordered: "neutral", building: "build", testing: "rent", ready: "service", delivered: "neutral" };
    const PAID_WORDS = {
        paid: [__("Paid"), "good"],
        part_paid: [__("Part paid"), "warn"],
        unpaid: [__("Unpaid"), "warn"],
        not_invoiced: [__("Not invoiced"), "neutral"],
    };
    const COMPONENT_WORDS = { out: [__("Out of stock"), "danger"], low: [__("Below reorder"), "warn"] };

    let products = null;                         // the last answer drawn
    let products_panel = { kind: "loading" };    // what stands while there is none
    let products_asked = false;
    const products_turns = {};                   // the Products answer's own ticket holder
    let product_stage = "";                      // the pressed stage: session only
    const product_view = { lines: [] };          // the pressed line chips: kept per browser

    (function load_product_view() {
        const saved = read_saved(PRODUCTS_KEY);
        const picked = saved && typeof saved === "object" && Array.isArray(saved.lines) ? saved.lines : [];
        product_view.lines = PRODUCT_LINES.filter((line) => picked.includes(line));
    })();

    // A row is shown when no line chip is pressed, or one of its lines is. A row that names no
    // line (an Opportunity with no item) shows under every chip when `unset_shows` says so.
    function in_picked_lines(lines, unset_shows) {
        if (!product_view.lines.length) return true;
        if (!Array.isArray(lines) || !lines.length) return !!unset_shows;
        return lines.some((line) => product_view.lines.includes(line));
    }

    // The answer's shape: an object with its sections. Anything else (a list, a null, an error
    // string) is a failed read.
    function is_products_answer(message) {
        return Boolean(message && typeof message === "object" && !Array.isArray(message) && message.orders && typeof message.orders === "object");
    }

    function products_failed(title) {
        // A refresh that fails keeps the last answer on screen and says so.
        if (products) {
            frappe.show_alert({ message: title, indicator: "red" });
            return;
        }
        products_panel = { kind: "error", opts: { title, on_action: fetch_products } };
    }

    async function fetch_products() {
        products_asked = true;
        const current = ticket(products_turns);
        if (!products) {
            // Opening straight onto a remembered Products tab: show_panel leaves this tab alone,
            // so the loading panel is drawn here.
            products_panel = { kind: "loading" };
            if (current_tab === "products") sf.state.render(content_el(), "loading");
        }
        try {
            const res = await api_call('get_products_data');
            if (!current()) return;
            const message = res && res.message;
            if (is_products_answer(message)) {
                products = message;
                products_panel = null;
            } else if (is_denial(message)) {
                products = null;
                products_panel = { kind: "no-access" };
            } else {
                const title = __("Could not load the products.");
                products_failed(title);
            }
        } catch (err) {
            if (!current()) return;
            if (err && err.status === 403) {
                products = null;
                products_panel = { kind: "no-access" };
            } else {
                const title = __("Could not load the products: the request failed.");
                products_failed(title);
            }
        }
        if (current_tab === "products") render_current_tab();
    }

    // Each table of the tab: its columns, for the Columns menu and the drag-to-resize widths.
    // Keys start p_ so no rule for another tab's columns ever reaches these. A width is the
    // cell's content box (each cell adds 24px of padding): every table fits about 1,050px,
    // except the orders, which since v1.831.0 also carry a build priority and a percent complete
    // (the 2026-11-19 Ops Review) and scroll sideways on a narrower screen. Their promise-date
    // column became Expected end: the Work Orders' planned end, else the promise date, with the
    // promise under it when they differ. Its key stays p_promise, so a saved width carries over.
    const PRODUCT_TABLES = {
        orders: [
            { key: "p_order", label: "Order", locked: true, width: 130 },
            { key: "p_build", label: "Build priority", width: 90 },
            { key: "p_customer", label: "Customer", width: 130 },
            { key: "p_product", label: "Product", width: 160 },
            { key: "p_promise", label: "Expected end", width: 140 },
            { key: "p_complete", label: "Complete", width: 110 },
            { key: "p_progress", label: "Where it is", width: 160 },
            { key: "p_paid", label: "Paid", width: 80 },
            { key: "p_total", label: "Product value", width: 90, num: true },
        ],
        quotes: [
            { key: "p_quote", label: "Quotation", locked: true, width: 160 },
            { key: "p_customer", label: "Customer", width: 180 },
            { key: "p_line", label: "Line", width: 150 },
            { key: "p_date", label: "Date", width: 100 },
            { key: "p_status", label: "Status", width: 100 },
            { key: "p_value", label: "Value", width: 100, num: true },
        ],
        opportunities: [
            { key: "p_opportunity", label: "Opportunity", locked: true, width: 220 },
            { key: "p_customer", label: "Customer", width: 170 },
            { key: "p_line", label: "Line", width: 150 },
            { key: "p_close", label: "Expected close", width: 120 },
            { key: "p_status", label: "Status", width: 150 },
            { key: "p_value", label: "Value", width: 100, num: true },
        ],
        units: [
            { key: "p_item", label: "Item", locked: true, width: 220 },
            { key: "p_line", label: "Line", width: 120 },
            { key: "p_on_hand", label: "On hand", width: 90, num: true },
            { key: "p_claimed", label: "Claimed by orders", width: 130, num: true },
            { key: "p_free", label: "Free", width: 80, num: true },
            { key: "p_where", label: "Where", width: 200 },
        ],
        components: [
            { key: "p_item", label: "Component", locked: true, width: 240 },
            { key: "p_state", label: "Stock", width: 120 },
            { key: "p_on_hand", label: "On hand", width: 80, num: true },
            { key: "p_projected", label: "Projected", width: 90, num: true },
            { key: "p_on_order", label: "On order", width: 80, num: true },
            { key: "p_reorder", label: "Reorder level", width: 100, num: true },
        ],
        projects: [
            { key: "p_project", label: "Project", locked: true, width: 220 },
            { key: "p_customer", label: "Customer", width: 160 },
            { key: "p_order", label: "Order", width: 170 },
            { key: "p_status", label: "Status", width: 110 },
            { key: "p_completion", label: "Completion", width: 150 },
            { key: "p_end", label: "Expected end", width: 140 },
        ],
    };
    const product_selectors = {};
    const product_resizers = {};
    Object.keys(PRODUCT_TABLES).forEach((name) => {
        const columns = PRODUCT_TABLES[name];
        product_selectors[name] = new ColumnSelector(`chb_products_${name}_columns`, columns.map((c) => ({ key: c.key, label: c.label, locked: !!c.locked })));
        product_resizers[name] = make_table_resizer(`chb_products_${name}_widths`, columns.map((c) => ({ key: c.key, defaultWidth: c.width, minWidth: Math.min(90, c.width), maxWidth: 520 })));
    });

    function visible_product_columns(name) {
        const selector = product_selectors[name];
        return Math.max(1, PRODUCT_TABLES[name].filter((c) => !selector.is_hidden(c.key)).length);
    }

    const money = (amount) => sf.esc(fmt_money(parseFloat(amount) || 0));
    const number = (value) => {
        const n = parseFloat(value) || 0;
        return sf.esc(String(Math.round(n * 100) / 100));
    };
    const dash = '<span class="pd-dash">—</span>';
    const desk_link = (slug, name, cls) =>
        `<a href="/desk/${slug}/${encodeURIComponent(name)}"${cls ? ` class="${cls}"` : ""}>${sf.esc(name)}</a>`;
    const date_cell = (iso) => (iso ? sf.esc(fmt_date(iso)) : dash);
    const lines_html = (lines) =>
        Array.isArray(lines) && lines.length ? lines.map((line) => sf.chip(line, "build")).join(" ") : `<span class="pd-muted">${sf.esc(__("Not set"))}</span>`;
    const stage_word = (key) => {
        const listed = products && Array.isArray(products.stages) ? products.stages.find((s) => s && s.key === key) : null;
        return (listed && listed.label) || STAGE_WORDS[key] || key;
    };

    // What a section the person cannot read, or one whose read failed, draws instead.
    function section_state(section, what) {
        if (!section || section.allowed === false) {
            return { kind: "no-access", opts: { title: __("You do not have access to {0}.", [what]) } };
        }
        if (section.failed) {
            const title = __("Could not load {0}.", [what]);
            return { kind: "error", opts: { title, on_action: fetch_products } };
        }
        return null;
    }

    // One section: a heading, then its blocks.
    function product_section(key, title) {
        const $section = $(`<section class="pd-psec" data-section="${key}"></section>`);
        $section.append(`<h3 class="pd-psec-title">${sf.esc(title)}</h3>`);
        return $section;
    }

    // One table of the tab under its own small heading, with its own Columns button; a panel
    // in its place when there is nothing to list. Returns the block and, for a table, the call
    // that applies its columns once the block is on the page.
    function product_block(name, title, note, state, rows) {
        const $block = $(`<div class="pd-pblock" data-block="${name}"></div>`);
        $block.append(
            `<div class="pd-pblock-head"><h4 class="pd-pblock-title">${sf.esc(title)}</h4>` +
            (note ? `<span class="pd-pblock-note">${sf.esc(note)}</span>` : "") +
            `<div class="pd-list-tools" data-tools="${name}"></div></div>`
        );
        if (state) {
            const el = $(`<div class="dashboard-empty-state pd-pblock-state" data-state="${name}"></div>`).appendTo($block)[0];
            sf.state.render(el, state.kind, state.opts);
            return { $block, columns: null };
        }
        const head = PRODUCT_TABLES[name].map((c) => `<th class="dashcol dashcol-${c.key}${c.num ? " pd-num" : ""}">${sf.esc(c.label)}</th>`).join("");
        const table = table_shell(head);
        const tbody = table.find('tbody');
        rows.forEach((html) => tbody.append(html));
        $block.append(table_wrap().append(table));
        return { $block, columns: () => product_columns(name, $block) };
    }

    // The Columns menu and the widths, scoped to the block: two tables share column keys.
    function product_columns(name, $block) {
        const selector = product_selectors[name];
        const resizer = product_resizers[name];
        const fit = () => $block.find('tr.pd-group > td').attr('colspan', String(visible_product_columns(name)));
        selector.apply($block);
        fit();
        resizer.apply($block);
        resizer.attach_handles($block, $block.find('table thead th'), resizer_key_of);
        selector.render_button($block.find(`[data-tools="${name}"]`).empty(), () => {
            selector.apply($block);
            fit();
        }, {
            icon: true,
            actions: [{ label: __("Reset column widths"), onClick: () => { resizer.reset($block); render_current_tab(); } }],
        });
    }

    // ---- the order board ----

    // The build priority (v1.831.0, the 2026-11-19 Ops Review): which open product order to build
    // first, 1 first. A product order has no Project, so it carries this instead of a job's company
    // and value-stream priority. It is kept on the Sales Order (custom_build_priority). For someone
    // who may change it, the rank is a button: clicking it opens a number box, and Enter or leaving
    // the box saves it (blank clears it), Escape puts it back. A delivered order's is history.
    function build_cell(o, editable) {
        const rank = o.build_priority
            ? `<span class="pd-rank">${sf.esc(String(o.build_priority))}</span>`
            : `<span class="pd-named">${sf.esc(__("Not set"))}</span>`;
        if (o.stage === "delivered") return `<td class="dashcol dashcol-p_build">${o.build_priority ? rank : dash}</td>`;
        if (!editable) return `<td class="dashcol dashcol-p_build">${rank}</td>`;
        return `<td class="dashcol dashcol-p_build pd-build" data-order="${sf.esc(o.name)}">` +
            `<button type="button" class="pd-build-rank" title="${sf.esc(__("Click to set the build priority: 1 is built first"))}">${rank}</button>` +
            `<input type="number" class="pd-build-input" min="0" max="999" step="1" inputmode="numeric" value="${sf.esc(String(o.build_priority || ""))}" aria-label="${sf.esc(__("Build priority for {0}", [o.name]))}" hidden>` +
            `</td>`;
    }

    // When the order should be done (v1.831.0): the latest planned end of a Work Order still being
    // built, else the promise date, and for a delivered order the day it went. The line under it
    // says which; "After promise" when the build's own plan runs past the promise. Late still
    // means past the promise and not delivered.
    function end_cell(o) {
        const late = o.late ? `<span class="pd-late">${sf.esc(__("Late"))}</span>` : "";
        const end = o.expected_end || o.delivery_date;
        if (!end) return `<td class="dashcol dashcol-p_promise pd-due">${dash}${late}</td>`;
        let sub = __("Promise date");
        if (o.expected_end_source === "work_order") {
            sub = o.delivery_date ? __("Work Order plan · promised {0}", [fmt_date(o.delivery_date)]) : __("Work Order plan");
        } else if (o.expected_end_source === "delivered") {
            sub = __("Delivered");
        }
        const after = o.after_promise ? ` ${sf.chip(__("After promise"), "warn")}` : "";
        return `<td class="dashcol dashcol-p_promise pd-due">${sf.esc(fmt_date(end))}${late}${after}<div class="pd-psub">${sf.esc(sub)}</div></td>`;
    }

    function order_row(o, editable) {
        const items = (o.items || []).map((i) => `${number(i.qty)} &times; ${desk_link("item", i.item_code)}`).join("<br>");
        const where = [];
        if (o.stage === "delivered" && o.delivered_on) where.push(sf.esc(__("Delivered {0}", [fmt_date(o.delivered_on)])));
        else where.push(sf.esc(o.note || ""));
        (o.work_orders || []).forEach((w) => where.push(desk_link("work-order", w.name, "pd-plink")));
        (o.deliveries || []).forEach((d) => where.push(desk_link("delivery-note", d, "pd-plink")));
        if (o.partly_delivered) where.push(sf.chip(__("Part delivered"), "warn"));
        if (o.on_hold) where.push(sf.chip(__("On hold"), "warn"));
        const paid_word = o.paid && PAID_WORDS[o.paid];
        const paid = paid_word
            ? sf.chip(paid_word[0], paid_word[1])
            : `<span class="pd-dash" title="${sf.esc(__("Needs read access to Sales Invoices"))}">—</span>`;
        return `
            <tr class="pd-row">
                <td class="dashcol dashcol-p_order">${desk_link("sales-order", o.name, "pd-pname")}</td>
                ${build_cell(o, editable)}
                <td class="dashcol dashcol-p_customer">${sf.esc(o.customer_name || "")}</td>
                <td class="dashcol dashcol-p_product">${items || dash}</td>
                ${end_cell(o)}
                ${completion_cell(o, "p_complete")}
                <td class="dashcol dashcol-p_progress">${where.join(" · ")}</td>
                <td class="dashcol dashcol-p_paid">${paid}</td>
                <td class="dashcol dashcol-p_total pd-num" title="${sf.esc(__("The product lines, before tax"))}">${money(o.product_amount)}</td>
            </tr>`;
    }

    // The build priority first (1 first, every unranked order after the ranked ones; v1.831.0),
    // then the soonest promise (undated last), then the order number. A late order's promise is
    // before today and an on-time one's is not, so among equals the late ones lead their stage.
    const build_rank = (o) => {
        const n = parseInt(o.build_priority, 10);
        return n > 0 ? n : Infinity;
    };
    function compare_orders(a, b) {
        const ra = build_rank(a), rb = build_rank(b);
        if (ra !== rb) return ra < rb ? -1 : 1;
        const da = a.delivery_date || "9999-12-31", db = b.delivery_date || "9999-12-31";
        if (da !== db) return da < db ? -1 : 1;
        return String(a.name).localeCompare(String(b.name));
    }

    function render_orders_section($content, pending) {
        const section = products.orders;
        const $section = product_section("orders", __("Order board"));
        const state = section_state(section, __("Sales Orders"));
        const all = state ? [] : (section.rows || []).filter((o) => in_picked_lines(o.lines));

        // The strip: one count per stage, each a filter (pressed again, it clears). Drawn even
        // with no orders, so the five stages read before the first sale.
        const counts = {}, late = {};
        all.forEach((o) => {
            counts[o.stage] = (counts[o.stage] || 0) + 1;
            if (o.late) late[o.stage] = (late[o.stage] || 0) + 1;
        });
        const strip = PRODUCT_STAGES.map((key) => `
            <button type="button" class="pd-stage" data-stage="${key}" aria-pressed="${product_stage === key ? "true" : "false"}" title="${sf.esc(__("Show only the orders at this stage"))}">
                <span class="pd-stage-n">${counts[key] || 0}</span>
                <span class="pd-stage-l">${sf.esc(stage_word(key))}</span>
                ${late[key] ? `<span class="pd-stage-late">${sf.esc(__("{0} late", [late[key]]))}</span>` : ""}
            </button>`).join("");
        if (!state) $section.append(`<div class="pd-stages" role="group" aria-label="${sf.esc(__("Orders by stage"))}">${strip}</div>`);

        const shown = product_stage ? all.filter((o) => o.stage === product_stage) : all;
        let block_state = state;
        if (!block_state && !(section.rows || []).length) {
            block_state = { kind: "empty", opts: {
                title: __("No product orders yet."),
                body: __("A submitted Sales Order for an E-Stop or another product shows here, by stage. A delivered one stays for 30 days."),
            } };
        } else if (!block_state && !shown.length) {
            block_state = { kind: "empty", opts: { title: __("No orders in the lines or stage picked.") } };
        }
        const rows = [];
        if (!block_state) {
            const colspan = visible_product_columns("orders");
            PRODUCT_STAGES.forEach((key) => {
                const at = shown.filter((o) => o.stage === key).sort(compare_orders);
                if (!at.length) return;
                const count = at.length === 1 ? __("1 order") : __("{0} orders", [at.length]);
                rows.push(group_row(stage_word(key), count, STAGE_PILLAR[key], colspan));
                at.forEach((o) => rows.push(order_row(o, !!section.priority_editable)));
            });
        }
        const note = section.paid_visible === false ? __("Paid needs read access to Sales Invoices") : "";
        const block = product_block("orders", __("Orders"), note, block_state, rows);
        $section.append(block.$block);
        $content.append($section);
        if (block.columns) pending.push(block.columns);

        $section.find('.pd-stage').on('click', function() {
            const key = $(this).attr('data-stage') || "";
            product_stage = product_stage === key || !PRODUCT_STAGES.includes(key) ? "" : key;
            render_current_tab();
        });
        if (!state && section.priority_editable) bind_build_priority($section);
        return all.length;
    }

    // The rank button opens its number box; Enter, a change or leaving the box saves once, and
    // Escape draws the board again, which puts the button back.
    function bind_build_priority($section) {
        $section.find('.pd-build-rank').on('click', function(e) {
            if (e && e.stopPropagation) e.stopPropagation();
            const cell = $(this).closest('.pd-build');
            cell.find('.pd-build-rank').prop('hidden', true);
            cell.find('.pd-build-input').prop('hidden', false).trigger('focus');
        });
        const save = function() {
            const input = $(this);
            if (input.data('pd-done')) return;
            input.data('pd-done', true);
            save_build_priority(input.closest('.pd-build').attr('data-order'), String(input.val() || "").trim());
        };
        $section.find('.pd-build-input')
            .on('keydown', function(e) {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    save.call(this);
                } else if (e.key === 'Escape') {
                    e.preventDefault();
                    $(this).data('pd-done', true);
                    render_current_tab();
                }
            })
            .on('change blur', save);
    }

    async function save_build_priority(order_name, raw) {
        const rows = products && products.orders && Array.isArray(products.orders.rows) ? products.orders.rows : [];
        const order = rows.find((o) => o.name === order_name);
        const wanted = raw === "" ? 0 : Number(raw);
        if (!order || (order.build_priority || 0) === wanted) {
            if (current_tab === "products") render_current_tab();
            return;
        }
        if (!Number.isInteger(wanted) || wanted < 0 || wanted > 999) {
            frappe.show_alert({ message: __("A build priority is a whole number from 1 to 999, or blank."), indicator: "red" });
            if (current_tab === "products") render_current_tab();
            return;
        }
        try {
            const res = await api_call('set_build_priority', { sales_order: order_name, priority: wanted || "" });
            const message = res && res.message;
            if (!message || message.status !== "success") {
                throw new Error((message && message.message) || __("Could not save the build priority."));
            }
            order.build_priority = message.build_priority || null;
            frappe.show_alert({ message: __("Build priority saved"), indicator: "green" });
        } catch (err) {
            frappe.show_alert({ message: (err && err.message) || __("Could not save the build priority."), indicator: "red" });
        }
        if (current_tab === "products") render_current_tab();
    }

    // ---- the sales pipeline ----

    function quote_row(q) {
        return `
            <tr class="pd-row">
                <td class="dashcol dashcol-p_quote">${desk_link("quotation", q.name, "pd-pname")}</td>
                <td class="dashcol dashcol-p_customer">${sf.esc(q.party || "")}</td>
                <td class="dashcol dashcol-p_line">${lines_html(q.lines)}</td>
                <td class="dashcol dashcol-p_date">${date_cell(q.transaction_date)}</td>
                <td class="dashcol dashcol-p_status">${sf.chip(q.status || "", "neutral")}</td>
                <td class="dashcol dashcol-p_value pd-num">${money(q.product_amount)}</td>
            </tr>`;
    }

    function opportunity_row(o) {
        return `
            <tr class="pd-row">
                <td class="dashcol dashcol-p_opportunity"><a href="/desk/opportunity/${encodeURIComponent(o.name)}" class="pd-pname">${sf.esc(o.title || o.name)}</a></td>
                <td class="dashcol dashcol-p_customer">${sf.esc(o.party || "")}</td>
                <td class="dashcol dashcol-p_line">${lines_html(o.lines)}</td>
                <td class="dashcol dashcol-p_close">${date_cell(o.expected_closing)}</td>
                <td class="dashcol dashcol-p_status">${sf.chip(o.status || "", "neutral")}</td>
                <td class="dashcol dashcol-p_value pd-num">${money(o.product_amount)}</td>
            </tr>`;
    }

    function pipeline_card(label, value, sub) {
        return `
            <section class="pd-card">
                <div class="pd-card-l">${sf.esc(label)}</div>
                <div class="pd-card-n">${sf.esc(value)}</div>
                ${sub ? `<div class="pd-card-s">${sf.esc(sub)}</div>` : ""}
            </section>`;
    }

    // The win rate is the product quotes': a submitted product quotation that became an order is
    // won, one marked Lost is lost (not the Products value stream, which on prod tags E-Stop deals
    // and control-panel jobs alike). An opportunity shows when an open product quotation names it.
    function render_pipeline_section($content, pending) {
        const pipeline = products.pipeline || {};
        const $section = product_section("pipeline", __("Sales pipeline"));
        const q_state = section_state(pipeline.quotations, __("Quotations"));
        const o_state = section_state(pipeline.opportunities, __("Opportunities"));
        const quotes = q_state ? [] : (pipeline.quotations.rows || []).filter((q) => in_picked_lines(q.lines));
        const opps = o_state ? [] : (pipeline.opportunities.rows || []).filter((o) => in_picked_lines(o.lines));

        const sum = (rows) => rows.reduce((total, r) => total + (parseFloat(r.product_amount) || 0), 0);
        const quoted = pipeline.quotations || {};
        const decided = (quoted.won || 0) + (quoted.lost || 0);
        const rate = !q_state && quoted.win_rate !== null && quoted.win_rate !== undefined ? `${quoted.win_rate}%` : "—";
        let rate_sub = "";
        if (!q_state) {
            rate_sub = decided
                ? __("{0} won · {1} lost · last 12 months", [quoted.won || 0, quoted.lost || 0])
                : __("No product quote won or lost yet");
        }
        $section.append(
            '<div class="pd-cards pd-pcards">' +
            pipeline_card(__("Open quotations"), q_state ? "—" : String(quotes.length), q_state ? "" : fmt_money(sum(quotes))) +
            pipeline_card(__("Open opportunities"), o_state ? "—" : String(opps.length), o_state ? "" : fmt_money(sum(opps))) +
            pipeline_card(__("Win rate, product quotes"), rate, rate_sub) +
            "</div>"
        );

        const open_days = quoted.open_days || 90;
        let quote_state = q_state;
        if (!quote_state && !quotes.length) {
            quote_state = { kind: "empty", opts: {
                title: (quoted.rows || []).length ? __("No open quotations in the lines picked.") : __("No open product quotations."),
                body: __("A product quotation has only product and freight lines. Open: not lost, ordered or expired, and dated in the last {0} days when it has no Valid Till.", [open_days]),
            } };
        }
        const q_block = product_block("quotes", __("Open quotations"), __("Values are the product lines"), quote_state, quotes.map(quote_row));
        $section.append(q_block.$block);

        let opp_state = o_state;
        if (!opp_state && !opps.length) {
            opp_state = { kind: "empty", opts: (pipeline.opportunities.rows || []).length
                ? { title: __("No open opportunities in the lines picked.") }
                : {
                    title: __("No open opportunity has a product quotation yet."),
                    body: __("An opportunity shows here once an open product quotation names it, as a quote made from the opportunity does."),
                } };
        }
        const o_block = product_block("opportunities", __("Open opportunities"), __("From their product quotations"), opp_state, opps.map(opportunity_row));
        $section.append(o_block.$block);
        $content.append($section);
        [q_block, o_block].forEach((b) => { if (b.columns) pending.push(b.columns); });
    }

    // ---- stock and shortages ----

    function unit_row(u) {
        const claimed = u.committed === null || u.committed === undefined ? dash : number(u.committed);
        const free = u.free === null || u.free === undefined ? dash : number(u.free);
        return `
            <tr class="pd-row">
                <td class="dashcol dashcol-p_item">${desk_link("item", u.item_code, "pd-pname")}<div class="pd-psub">${sf.esc(u.item_name || "")}</div></td>
                <td class="dashcol dashcol-p_line">${lines_html([u.line])}</td>
                <td class="dashcol dashcol-p_on_hand pd-num">${number(u.on_hand)}</td>
                <td class="dashcol dashcol-p_claimed pd-num">${claimed}</td>
                <td class="dashcol dashcol-p_free pd-num">${free}</td>
                <td class="dashcol dashcol-p_where pd-muted">${sf.esc(u.warehouses || "")}</td>
            </tr>`;
    }

    function component_row(c) {
        const word = COMPONENT_WORDS[c.state] || [c.state, "neutral"];
        return `
            <tr class="pd-row">
                <td class="dashcol dashcol-p_item">${desk_link("item", c.item_code, "pd-pname")}<div class="pd-psub">${sf.esc(c.item_name || "")}</div></td>
                <td class="dashcol dashcol-p_state">${sf.chip(word[0], word[1])}</td>
                <td class="dashcol dashcol-p_on_hand pd-num">${number(c.on_hand)}</td>
                <td class="dashcol dashcol-p_projected pd-num">${number(c.projected)}</td>
                <td class="dashcol dashcol-p_on_order pd-num">${c.on_order ? number(c.on_order) : dash}</td>
                <td class="dashcol dashcol-p_reorder pd-num">${c.reorder_level ? number(c.reorder_level) : dash}</td>
            </tr>`;
    }

    function render_stock_section($content, pending) {
        const stock = products.stock;
        const $section = product_section("stock", __("Stock and shortages"));
        const state = section_state(stock, __("stock"));
        const units = state ? [] : (stock.units || []).filter((u) => in_picked_lines([u.line]));
        const components = state ? [] : (stock.components || []).filter((c) => in_picked_lines([c.line]));
        const short = components.filter((c) => c.state === "out" || c.state === "low");

        let unit_state = state;
        if (!unit_state && !(stock.units || []).length) {
            unit_state = { kind: "empty", opts: {
                title: __("No finished units on hand."),
                body: __("Units built ahead to the Build Room shelf show here, with how many the open orders have claimed."),
            } };
        } else if (!unit_state && !units.length) {
            unit_state = { kind: "empty", opts: { title: __("No finished units in the lines picked.") } };
        }
        const u_block = product_block("units", __("Finished units on hand"), "", unit_state, units.map(unit_row));
        $section.append(u_block.$block);

        let comp_state = state;
        if (!comp_state && !components.length) {
            comp_state = { kind: "empty", opts: { title: __("No component group is set up for the lines picked."), body: __("E-Stop parts are in the item group E-Stop Components.") } };
        } else if (!comp_state && !short.length) {
            comp_state = { kind: "empty", opts: { title: __("No component is projected out or below its reorder level.") } };
        }
        // Judged on projected quantity (on hand, plus ordered, minus what is reserved), so parts
        // already moved to a build are not counted twice and parts on order are counted.
        const comp_note = state ? "" : __("{0} of {1} short, by projected quantity", [short.length, components.length]);
        // Out of stock first, then below reorder, each by item code.
        short.sort((a, b) => (a.state === b.state ? String(a.item_code).localeCompare(String(b.item_code)) : a.state === "out" ? -1 : 1));
        const c_block = product_block("components", __("Component shortages"), comp_note, comp_state, short.map(component_row));
        $section.append(c_block.$block);
        $content.append($section);
        [u_block, c_block].forEach((b) => { if (b.columns) pending.push(b.columns); });
    }

    // ---- control panel projects ----
    //
    // A product order with a control panel on it needs a project (the operations manager, 2026-11-18), so it is
    // not on the order board: it shows here, once. On its Project's row when the two are linked
    // (Sales Order.project, or Project.sales_order), whatever the Project's type, or as its own
    // row, "No project yet", until one is made (product_orders.py's module docstring). A Project
    // may carry several orders.

    function panel_order_cell(orders) {
        if (!Array.isArray(orders) || !orders.length) return dash;
        return orders.map((order) => {
            const promise = order.delivery_date ? __("Promise {0}", [fmt_date(order.delivery_date)]) : "";
            return `<div class="pd-porder">${desk_link("sales-order", order.name)}` +
                `<div class="pd-psub">${sf.esc(stage_word(order.stage))}${promise ? ` · ${sf.esc(promise)}` : ""}</div></div>`;
        }).join("");
    }

    function product_project_row(p) {
        const end = p.expected_end_date
            ? `${sf.esc(fmt_date(p.expected_end_date))}${p.late ? '<span class="pd-late">Past due</span>' : ''}`
            : dash;
        // A linked Project of another type (the hand-off picks Build for a Build + Products deal).
        const type_note = p.project_type && p.project_type !== "Products" ? ` · ${sf.esc(p.project_type)}` : "";
        if (p.kind === "order") {
            return `
            <tr class="pd-row">
                <td class="dashcol dashcol-p_project">${sf.chip(__("No project yet"), "warn")}</td>
                <td class="dashcol dashcol-p_customer">${p.customer ? sf.esc(p.customer) : dash}</td>
                <td class="dashcol dashcol-p_order">${panel_order_cell(p.orders)}</td>
                <td class="dashcol dashcol-p_status">${dash}</td>
                <td class="dashcol dashcol-p_completion">${dash}</td>
                <td class="dashcol dashcol-p_end pd-due">${end}</td>
            </tr>`;
        }
        return `
            <tr class="pd-row">
                <td class="dashcol dashcol-p_project"><a href="${project_link(p)}" class="pd-pname">${sf.esc(p.project_name || p.name)}</a><div class="pd-psub">${sf.esc(p.name)}${type_note}</div></td>
                <td class="dashcol dashcol-p_customer">${p.customer ? sf.esc(p.customer) : dash}</td>
                <td class="dashcol dashcol-p_order">${panel_order_cell(p.orders)}</td>
                <td class="dashcol dashcol-p_status">${sf.chip(p.status || "", "neutral")}</td>
                ${completion_cell(p, "p_completion")}
                <td class="dashcol dashcol-p_end pd-due">${end}</td>
            </tr>`;
    }

    function render_projects_section($content, pending) {
        const section = products.projects;
        const $section = product_section("projects", __("Control panel projects"));
        let state = section_state(section, __("Projects"));
        const rows = state ? [] : (section.rows || []).filter((p) => in_picked_lines([p.line]));
        if (!state && !(section.rows || []).length) {
            state = { kind: "empty", opts: {
                title: __("No active control panel projects."),
                body: __("Custom-engineered control panels are Projects of type Products. They show here with their Sales Order, and an order for a control panel with no Project yet shows here too."),
            } };
        } else if (!state && !rows.length) {
            state = { kind: "empty", opts: { title: __("Control panel projects are under the Control Panels line.") } };
        }
        const waiting = rows.filter((p) => p.kind === "order").length;
        let note = __("Project type: Products");
        if (waiting === 1) note = __("Project type: Products · 1 order with no project yet");
        else if (waiting > 1) note = __("Project type: Products · {0} orders with no project yet", [waiting]);
        const block = product_block("projects", __("Projects and orders"), note, state, rows.map(product_project_row));
        $section.append(block.$block);
        $content.append($section);
        if (block.columns) pending.push(block.columns);
    }

    // Every product order: the board's, and the control-panel ones shown in the projects section.
    function all_product_orders() {
        if (!products || !products.orders || !Array.isArray(products.orders.rows)) return null;
        const panels = products.projects && Array.isArray(products.projects.rows)
            ? products.projects.rows.flatMap((p) => (Array.isArray(p.orders) ? p.orders : []))
            : [];
        return products.orders.rows.concat(panels);
    }

    // The line chips count the product orders in each line, the control-panel ones in the projects
    // section included; All is every product order.
    function render_line_chips() {
        const orders = all_product_orders();
        $root.find('[data-line-count=""]').text(orders ? String(orders.length) : "");
        PRODUCT_LINES.forEach((line) => {
            const n = orders ? orders.filter((o) => Array.isArray(o.lines) && o.lines.includes(line)).length : "";
            $root.find(`[data-line-count="${line}"]`).text(String(n));
        });
        $root.find('.pd-lchip[data-line=""]').attr('aria-pressed', product_view.lines.length ? 'false' : 'true');
        PRODUCT_LINES.forEach((line) => {
            $root.find(`.pd-lchip[data-line="${line}"]`).attr('aria-pressed', product_view.lines.includes(line) ? 'true' : 'false');
        });
    }

    function render_products() {
        const $content = $root.find('#dashboard-content');
        render_line_chips();
        if (!products) {
            // Never asked: ask now (the answer draws the tab again). Loading, no access or a
            // failed read stands as the tab's one panel until an answer arrives.
            if (!products_asked) fetch_products();
            const standing = products_panel || { kind: "loading" };
            sf.state.render(content_el(), standing.kind, standing.opts);
            return;
        }
        $content.empty();
        const pending = [];
        render_orders_section($content, pending);
        render_pipeline_section($content, pending);
        render_stock_section($content, pending);
        render_projects_section($content, pending);
        pending.forEach((apply) => apply());
    }

    // A line chip toggles its line in the set, as the stream chips do; All clears the set. Kept
    // in the bar's order whichever way it was built.
    $root.find('.pd-lchip').on('click', function() {
        const line = $(this).attr('data-line') || "";
        if (!line) {
            product_view.lines = [];
        } else if (product_view.lines.includes(line)) {
            product_view.lines = product_view.lines.filter((l) => l !== line);
        } else {
            product_view.lines = PRODUCT_LINES.filter((l) => l === line || product_view.lines.includes(l));
        }
        write_saved(PRODUCTS_KEY, product_view);
        if (current_tab === "products") render_current_tab();
    });

    // Which controls belong to the tab on screen: the band's search box and the stream
    // filter row are for the list tabs (the filter row, with the Columns button at its end,
    // for Priority Overview only; the slim strip with that button for Internal and
    // Completed); the tiles for the Summary, once rows have loaded, so a no-access or error
    // panel never has four dashes above it; the Gantt has its own toolbar.
    function show_tab_controls() {
        const on_gantt = current_tab === "portfolio-gantt";
        $root.find('#gantt-controls').toggle(on_gantt);
        $root.find('#standard-controls').toggle(!on_gantt);
        $root.find('#overview-controls').toggle(current_tab === "priority-overview");
        $root.find('#list-controls').toggle(current_tab === "active-internal-projects" || current_tab === "completed-projects");
        $root.find('#pd-tiles').toggle(current_tab === "summary" && loaded);
        $root.find('#products-controls').toggle(current_tab === "products");
    }

    function render_current_tab() {
        show_tab_controls();
        if (current_tab === "portfolio-gantt") {
            fetch_and_render_portfolio_gantt();
        } else {
            // Leaving the Gantt tab: the renderers below empty
            // #dashboard-content, so tear the widget down properly first
            // (destructor removes DHTMLX's document listeners + interval).
            if (portfolio_gantt_widget) {
                portfolio_gantt_widget.destroy();
                portfolio_gantt_widget = null;
            }

            // The Products tab has its own answer and its own panels, whatever the projects did.
            if (current_tab === "products") {
                render_products();
                setTimeout(apply_search_filter, 50);
                return;
            }

            // Nothing has loaded (still loading, no access, or a failed read): the panel
            // stands, with its Try again, until a fetch answers with rows.
            if (!loaded) {
                show_panel(panel.kind, panel.opts);
                return;
            }

            if (current_tab === "priority-overview") render_priority_overview();
            else if (current_tab === "active-internal-projects") render_active_internal();
            else if (current_tab === "completed-projects") render_completed_projects();
            else if (current_tab === "summary") render_dashboard();

            setTimeout(apply_search_filter, 50);
        }
    }

    // The text a person sees in a row. A rank or status select carries every option, so
    // row.text() matched "Maintenance", "Not Assigned" or any digit on every row; here a
    // select counts as its chosen option only.
    function row_search_text(row) {
        const copy = row.clone();
        copy.find('select').each(function() {
            $(this).replaceWith($('<span></span>').text($(this).find('option:selected').text()));
        });
        return copy.text().toLowerCase();
    }

    // The band's search narrows the rows of the list tab on screen by their text. A group
    // header row stays while any row under it is showing, and goes when none is.
    function apply_search_filter() {
        let search_term = $root.find('#global-project-search').val();
        search_term = (search_term || "").toLowerCase();
        let rows = $root.find('#dashboard-content table tbody tr');

        let group = null;
        let group_has_rows = false;
        const close_group = () => { if (group) group.toggle(group_has_rows); };
        rows.each(function() {
            let row = $(this);
            if (row.hasClass('pd-group')) {
                close_group();
                group = row;
                group_has_rows = false;
                return;
            }
            const shown = row_search_text(row).indexOf(search_term) !== -1;
            row.toggle(shown);
            if (shown) group_has_rows = true;
        });
        close_group();
    }

    $root.find('#global-project-search').on('input', function() {
        apply_search_filter();
    });

    $root.find('.pd-tab').on('click', function(e) {
        e.preventDefault();
        show_tab($(this).attr('data-route'));
    });

    // ----- TABS -----
    //
    // Six tabs, always in the bar. The one chosen is kept per browser (TAB_KEY), so the
    // dashboard opens where it was left.
    function show_tab(route) {
        if (!TAB_ROUTES.includes(route)) route = "priority-overview";
        $root.find('.pd-tab').removeClass('active').attr('aria-pressed', 'false');
        $root.find(`.pd-tab[data-route="${route}"]`).addClass('active').attr('aria-pressed', 'true');
        current_tab = route;
        write_saved(TAB_KEY, route);
        render_current_tab();
    }

    // Mark the remembered tab in the bar before the first fetch draws it.
    $root.find('.pd-tab').removeClass('active').attr('aria-pressed', 'false');
    $root.find(`.pd-tab[data-route="${current_tab}"]`).addClass('active').attr('aria-pressed', 'true');
    show_tab_controls();

    // ----- HEADER ACTIONS: one "+" button -----
    //
    // The "+" opens a small menu: New Project, New Master Project. Each item does what its
    // button did before (frappe.new_doc, which opens the new form on its own history entry,
    // so Back returns here). Escape or a click elsewhere closes the menu.
    (function init_new_menu() {
        const $wrap = $root.find('#pg-new-menu');
        const $toggle = $root.find('#btn-new');
        const $list = $root.find('#pg-new-list');
        if (!$wrap.length) return;

        const close = () => {
            $list.prop('hidden', true);
            $toggle.attr('aria-expanded', 'false');
        };
        const open = () => {
            $list.prop('hidden', false);
            $toggle.attr('aria-expanded', 'true');
            $list.find('.pg-new-item').first().trigger('focus');
        };

        // No stopPropagation: the click must reach the document so another open menu (Columns,
        // a Gantt filter) closes; the outside() check below knows this button is inside.
        $toggle.on('click', function() {
            if ($list.prop('hidden')) open(); else close();
        });
        $wrap.on('keydown', function(e) {
            if (e.key === 'Escape' && !$list.prop('hidden')) {
                close();
                $toggle.trigger('focus');
            } else if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && !$list.prop('hidden')) {
                e.preventDefault();
                const items = $list.find('.pg-new-item').get();
                const at = items.indexOf($(e.target).closest('.pg-new-item')[0]);
                const next = e.key === 'ArrowDown' ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
                items[next].focus();
            }
        });

        // The workspace can draw the page again (a different root), so this document-level
        // listener retires itself once its button has left the page.
        const outside = (ev) => {
            if (!$wrap[0].isConnected) {
                $(document).off('click', outside);
                return;
            }
            // composedPath sees through the shadow boundary, where ev.target is only the host
            const oe = ev.originalEvent || ev;
            const path = typeof oe.composedPath === 'function' ? oe.composedPath() : [];
            if (path.indexOf($wrap[0]) === -1) close();
        };
        $(document).on('click', outside);

        $root.find('#btn-new-project').on('click', () => { close(); frappe.new_doc('Project'); });
        $root.find('#btn-new-master-project').on('click', () => { close(); frappe.new_doc('Master Project'); });
    })();

    // Init
    fetch_initial_data();

    // Coming back to the workspace from a project or a task re-runs nothing (the
    // header), so the shared return helper runs fetch_data() then: the rows are
    // fetched again and the tab on screen is drawn again, the Portfolio Gantt
    // included, with the tab, the filters and the expanded projects kept. A bundle
    // cached from before the helper has none, and the block still draws.
    const blocks = window.erpnext_enhancements && window.erpnext_enhancements.workspace_blocks;
    if (blocks && blocks.onWorkspaceReturn) blocks.onWorkspaceReturn(container, fetch_data);
    }
})();
