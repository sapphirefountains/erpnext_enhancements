"""The Desk home-grid tile for every module this app ships: label -> artwork.

Deliberately importless. Three very different consumers read this one dict, and
two of them have no bench:

* ``scripts/build_desktop_icons.py`` regenerates the SVGs from it (dev-only).
* ``setup/desktop_icons.py`` stamps ``Desktop Icon.logo_url`` from it on every migrate.
* ``tests/test_desktop_icons.py`` asserts the artwork on disk still matches it.

Adding ``import frappe`` here would force the build script and the bench-free test
to stub frappe just to read a literal, so keep this module free of imports.

Why ``logo_url`` and not the icon set Frappe looks up by filename
----------------------------------------------------------------
v16 picks a tile's image in ``frappe/public/js/frappe/ui/desktop_icon.html``, in
order: (1) ``frappe.utils.get_desktop_icon()``, which needs ``Desktop Icon.app``
set and then loads ``assets/<app>/icons/desktop_icons/<subtle|solid>/<scrub(label)>.svg``;
(2) ``logo_url`` / ``icon_image``; (3) the folder thumbnail; (4) a grey letter avatar.

Every tile of ours sat on (4) because ``create_desktop_icons_from_workspace()``
assigns ``icon.app_name`` -- a field Desktop Icon does not have; the real one is
``app`` -- so ``app`` stays NULL, (1) fails its first guard, and the letter avatar
is the only branch left. That is an upstream bug, not a missing setting here.

We use (2) rather than fixing (1) on our rows: one SVG per tile instead of a
subtle/solid pair, no ``app``/``standard`` change for v16's
``unset_standard_field_for_auto_generated_icons`` patch to undo, and no dependence
on the ``Desktop Settings.icon_style`` global. ERPNext ships its Subcontracting
tile exactly this way.

Note that ``Workspace.icon`` -- which all of these workspaces already set -- has
nothing to do with the tile. Frappe copies it once into the hidden
``Desktop Icon.icon`` field, renders it as a dead ``data-icon`` attribute, and
never reads it back.

Slugs are ``frappe.scrub(label)`` so the filename is predictable from the tile.
Colour groups tiles by function so a 36-tile grid is scannable; the glyph, not
the colour, identifies the tile.
"""

# Family colours. Baked into the artwork at build time, never read at runtime.
PLATFORM = "#7C3AED"  # violet -- the app's own plumbing
DELIVERY = "#E11D48"  # rose   -- customers, projects, the work itself
DASHBOARD = "#4F46E5"  # indigo -- read-only reporting surfaces
FINANCE = "#059669"  # emerald-- money
FIELD = "#D97706"  # amber  -- things that leave the building
PRODUCT = "#0289F7"  # blue   -- engineering and product (ERPNext's own blue)
INTEGRATION = "#475569"  # slate  -- other people's systems, and documents
PEOPLE = "#0D9488"  # teal   -- staff

# Desktop Icon label (which is also its docname) -> (svg slug, lucide glyph, colour).
#
# Glyph names are lucide ids from `frappe/public/icons/lucide/icons.svg` WITHOUT the
# `icon-` prefix, on version-16 (lucide-static v0.552.0). That vintage uses the newer
# lucide naming, so it is `chart-line`, not `line-chart`; the build script hard-fails
# on a name the sprite does not have rather than emitting an empty tile.
TILES = {
	# Platform
	"Enhancements Core": ("enhancements_core", "settings", PLATFORM),
	"AI Governance": ("ai_governance", "bot", PLATFORM),
	# Delivery and customers
	"CRM Enhancements": ("crm_enhancements", "contact", DELIVERY),
	"Project Enhancements": ("project_enhancements", "folder-kanban", DELIVERY),
	"Task Enhancements": ("task_enhancements", "list-checks", DELIVERY),
	# Dashboards
	"KPI Dashboards": ("kpi_dashboards", "layout-dashboard", DASHBOARD),
	"Executive Dashboard": ("executive_dashboard", "briefcase", DASHBOARD),
	"Finance Dashboard": ("finance_dashboard", "chart-line", DASHBOARD),
	"Sales Dashboard": ("sales_dashboard", "trending-up", DASHBOARD),
	"Marketing Dashboard": ("marketing_dashboard", "megaphone", DASHBOARD),
	"Operations Dashboard": ("operations_dashboard", "gauge", DASHBOARD),
	"Production Dashboard": ("production_dashboard", "factory", DASHBOARD),
	"Product Dashboard": ("product_dashboard", "box", DASHBOARD),
	"Design Dashboard": ("design_dashboard", "pen-tool", DASHBOARD),
	"HR Dashboard": ("hr_dashboard", "user-check", DASHBOARD),
	"Morning Briefing": ("morning_briefing", "sunrise", DASHBOARD),
	# Finance
	"Finance Hub": ("finance_hub", "wallet", FINANCE),
	"QuickBooks Online": ("quickbooks_online", "book-open-check", FINANCE),
	# Field and maintenance
	"Sapphire Maintenance": ("sapphire_maintenance", "wrench", FIELD),
	"Fleet Maintenance": ("fleet_maintenance", "truck", FIELD),
	"Devices": ("devices", "smartphone", FIELD),
	"Travel": ("travel", "plane", FIELD),
	"Asset Management": ("asset_management", "boxes", FIELD),
	# Engineering and product
	"Water Engineering": ("water_engineering", "droplets", PRODUCT),
	"Product Configurator": ("product_configurator", "sliders-horizontal", PRODUCT),
	"Inventory Enhancements": ("inventory_enhancements", "warehouse", PRODUCT),
	"Shipping": ("shipping", "package", PRODUCT),
	# Integrations and documents
	"Integration Hub": ("integration_hub", "plug", INTEGRATION),
	"Google Drive": ("google_drive", "hard-drive", INTEGRATION),
	"Process Documentation": ("process_documentation", "file-text", INTEGRATION),
	"QuickBooks Time": ("quickbooks_time", "clock", INTEGRATION),
	# The company knowledge base (WI-080 PR 4). Slate with the other documents; `book-marked`
	# because a handbook is a book with a ribbon in it, and no other tile uses it. It has no roles
	# (its workspace has none), so every staff user sees it: the Article's `Desk User` read is
	# what lets them open the workspace behind it (the module gate).
	"Knowledge Base": ("knowledge_base", "book-marked", INTEGRATION),
	# People
	"HR": ("hr", "id-card", PEOPLE),
	"Workforce": ("workforce", "users-round", PEOPLE),
	"Training": ("training", "graduation-cap", PEOPLE),
	# The one tile here that is NOT a workspace (v1.482.0). It is an `External` link
	# tile straight to the /kiosk PWA, seeded by `patches/seed_time_kiosk_desktop_icon`
	# because `_create_tile` (rightly) refuses a label with no Workspace behind it, and
	# `_sync_roles` skips it for the same reason -- so it has no roles and every signed-in
	# user sees it, which is the point: the time clock is the one thing every technician
	# touches. FIELD amber, not Workforce's teal: the kiosk leaves the building. `timer`
	# rather than `clock`, which QuickBooks Time already owns.
	"Time Kiosk": ("time_kiosk", "timer", FIELD),
	# The second non-workspace tile (v1.523.0): an `External` link straight to the /stock-scan
	# page, seeded by `patches/seed_stock_scan_shortcuts` for the same reason as the kiosk's.
	# Unlike the kiosk it DOES carry roles -- the page's own gate (Stock User, Stock Manager,
	# Inventory Clerk, System Manager), set by the patch and left alone by `_sync_roles`,
	# which skips a label with no Workspace. PRODUCT blue with the Inventory Enhancements
	# module it belongs to; `scan-qr-code` because the page opens from a QR label.
	"Stock Scan": ("stock_scan", "scan-qr-code", PRODUCT),
	# The team hubs (WI-074). One per `* Team` role, which are the only roles on this
	# site that discriminate -- no role at all is held by every System User, but the
	# Team roles split the company cleanly. Their `Desktop Icon.roles` is NOT listed
	# here: it is derived at every migrate from the matching `Workspace.roles`, so a
	# tile is visible exactly when its page is openable and there is no second list to
	# keep in step. See `setup/desktop_icons.py`.
	"HR Hub": ("hr_hub", "user-cog", PEOPLE),
	"Design Hub": ("design_hub", "palette", PRODUCT),
	"Production Hub": ("production_hub", "hard-hat", PRODUCT),
	"Marketing Hub": ("marketing_hub", "target", DELIVERY),
	"Sales Hub": ("sales_hub", "handshake", DELIVERY),
	"Operations Hub": ("operations_hub", "route", FIELD),
	"Support Hub": ("support_hub", "life-buoy", FIELD),
	# Executive Hub was hand-made in the Desk in February and never entered the repo;
	# v1.401.0 adopted it. DASHBOARD indigo rather than a hub colour because seventeen
	# of its twenty-one links are reports -- it really is a reporting surface. The
	# glyph is deliberately NOT `briefcase`: Executive Dashboard already owns that,
	# and two tiles with one glyph is worse than either having no tile.
	"Executive Hub": ("executive_hub", "compass", DASHBOARD),
	# quality (WI-075). The key MUST be "Quality Control" and not "Quality": tiles are keyed
	# by workspace LABEL, and erpnext's Quality Management module already owns a public
	# workspace named `Quality` plus the Desktop Icon that goes with it. A "Quality" key here
	# would stamp our artwork onto ERPNext's tile and derive its roles from ERPNext's
	# workspace. `shield-check` is unused by any other tile; DELIVERY rose because an
	# inspection is about the work itself, not about reporting on it.
	"Quality Control": ("quality_control", "shield-check", DELIVERY),
}

# What a tile is CALLED, where that differs from its docname. The operations manager, 2026-10-12: "can we call it
# just Maintenance instead of Sapphire Maintenance so people can find it on the homepage easier".
#
# Only the words change. The Desktop Icon's docname, the Workspace's name (its `label`, which is
# its docname), the module and every `/desk/...` URL stay exactly as they are, so bookmarks,
# links in emails and every lookup above keep working. `setup/desktop_icons._sync_display_labels`
# writes the tile's `label`, the legacy Workspace Sidebar's `title` and the tile in each saved
# home layout; the workspace JSON carries the page heading (`title`).
DISPLAY_LABELS = {
	"Sapphire Maintenance": "Maintenance",
}

# Where the generated artwork lives, relative to the app package, and the URL it is
# served at. `<app>/public` is symlinked to `sites/assets/<app>`, so the two agree.
ASSET_SUBDIR = "public/desktop_icons"
ASSET_URL = "/assets/erpnext_enhancements/desktop_icons/{slug}.svg"


def logo_url(slug: str) -> str:
	"""Return the ``Desktop Icon.logo_url`` value for a tile slug."""
	return ASSET_URL.format(slug=slug)
