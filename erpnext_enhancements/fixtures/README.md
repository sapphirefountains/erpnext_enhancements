# Fixtures — version-controlled customizations

**The repo is the source of truth for all manual customizations.** Every manually
created Custom Field (521) and Property Setter (409) on the live site lives in
`custom_field.json` / `property_setter.json` here and is applied by `bench migrate`.
Changes made in Customize Form on the site do **not** survive: a deploy whose fixture
files changed re-asserts every committed value, and a fresh site gets everything from
these files. Whether an *unchanged* fixture file is also re-applied depends on the
bench's Frappe version — empirically on this bench, unchanged deploys have **not**
reverted UI drift. So never rely on migrate to discipline drift: if the site has
drifted, re-export and commit (or accept the revert on the next fixture-touching
deploy). Note that deploys which do change these files re-import all ~930 records,
so expect `bench migrate` to run noticeably longer on those deploys.

The other fixture files (workflow\*, notification, print_format) are the original
curated exports and are unchanged by this scheme.

**Custom Fields on another app's doctype get a file of their own.** `sync_fixtures` skips a
whole file when one record names a doctype the site does not have, so a field on a doctype that
an optional app owns would silently take every record in `custom_field.json` down with it on a
site without that app. `custom_field_hrms.json` holds the hrms ones, and
`custom_field_newsletter.json` (v1.931.0, the email campaign fields) the newsletter app's. Each
such doctype is also in the `"dt" not in` filter of the Custom Field entry in `hooks.fixtures`,
so a re-export never pulls those records back into `custom_field.json`.

## How to change a customization

1. **Preferred:** edit the JSON here in a PR (or ask Claude to do it), then deploy.
2. **For big layout work:** make the change in Customize Form on the site, then
   re-export (below) and commit. Until that commit deploys, the UI change is live but
   unversioned — don't leave it that way.

**Deletions need two steps:** removing a record from the JSON stops managing it but
does NOT delete it from the database — fixture sync only creates/updates. Also write a
one-shot patch (`frappe.delete_doc("Custom Field", name)`) for the deletion.

**To undo a Property Setter, change its value instead of deleting it:** `"0"` for `hidden`,
the old text for `label`. That takes one step and no patch. The finance-form hides
(v1.875.0) are listed, with how to bring each back, in
[`accounting_intake/README.md`](../accounting_intake/README.md#the-finance-forms-whats-hidden-and-why).

## Re-export spec

The fixture content is produced from the live site by exporting **Custom Field** and
**Property Setter** with `is_system_generated = 0`, minus the exclusions below —
exactly what the `fixtures` hook in `hooks.py` declares, so a server-side
`bench --site <site> export-fixtures --app erpnext_enhancements` exports the right
record set (but with different record order and key formatting — see below). The
canonical procedure is the MCP export (ask Claude; this README is the spec):

- records sorted by `name`; serialized with `indent=1`, sorted keys, trailing newline, LF;
  - **Exception:** `custom_docperm.json` is ordered by **`(parent, permlevel, role)`**, not `name`
    — Custom DocPerm names are meaningless hashes, and grouping the rows by doctype is what
    makes the file readable as the permission matrix it actually is. Rows hand-authored in a
    PR use a hash-shaped but greppable `name` (e.g. `wi066pocr0`) so a later site re-export
    diffs cleanly; Frappe preserves a supplied name during fixture import.
- volatile metadata stripped: `modified`, `modified_by`, `creation`, `owner`, `idx`,
  user tags/comments/assignments;
- all other keys kept verbatim, including nulls, so imports reproduce records exactly.

If you must use `bench export-fixtures` instead, reformat afterwards to this spec to
avoid a noisy diff.

## Custom DocPerm: whole permission sets, three doctypes

A Custom DocPerm row for a doctype makes frappe ignore that doctype's standard DocPerms
entirely, so `custom_docperm.json` holds the **complete** permission set of each doctype it
names, and the `fixtures` filter names exactly those doctypes:

- **Material Request** and **Purchase Order** (WI-012): the MR/PO permission split.
- **Voice Call Settings** (v1.755.0): least privilege, staff only. The five rows are exactly
  what ERPNext's own change to this doctype ends with (frappe/erpnext#61927, on
  version-16-hotfix and not yet released at the time). **Once that change is in the ERPNext
  release prod runs, these rows are redundant.** Taking them out is two steps like any
  deletion here: a patch that deletes the five Custom DocPerm rows (`vcs0deskus`,
  `vcs0sysmgr`, `vcs1sysmgr`, `vcs2deskus`, `vcs2sysmgr`), and removing them and the
  filter entry from this repo. Removing them from the JSON alone leaves them on the site.
  `tests/test_portal_hardening.py` pins them until then.

## Exclusions — records that look manual but are owned elsewhere

These have `is_system_generated = 0` on the site but were created by other installed
apps or the framework. They are filtered out of the `fixtures` hook in `hooks.py` and
must never be added to these files:

| Record | Owner |
|---|---|
| `User-user_category`, `User-verify_terms`, `User-hide_my_private_information_from_others` | `lms` app |
| `User-assistant_enabled` | `frappe_assistant_core` app |
| `Sapphire Maintenance Record-workflow_state` | Frappe workflow engine (auto-created) |
| `LMS Certificate-main-default_print_format` (Property Setter) | `lms` app |

Also deliberately absent: `Project-total_expense_claim` (Custom Field) — it is
`is_system_generated = 1`, created and owned by **HRMS**. (Our manual property setter
`Project-total_expense_claim-hidden` that hides it *is* in the fixtures.)

## Who else writes customizations (migrate pipeline order)

Within `bench migrate`: one-shot patches → **fixture sync (these files)** →
`sync_customizations` (`<module>/custom/*.json` — none exist in this app anymore) →
`after_migrate` hooks. Things that run *after* fixtures can override them, so the
app keeps those channels disjoint from fixture-owned records:

- `setup/custom_fields.py` (`after_migrate`) provisions the Contacts & Addresses /
  Comments tab fields. All records it manages are `is_system_generated = 1`
  (code-owned, intentionally not in fixtures); for fields that already exist it is
  insert-only or touches only its own system-generated widgets.
- `travel_management/setup_print_formats.py` (`after_migrate`) writes the
  `Travel Trip-main-default_print_format` Property Setter (v1.548.0) with
  `frappe.make_property_setter`, so it is `is_system_generated = 1`: code-owned, never
  exported, and never to be added here. It has to follow the Trip Sheet format it names, which
  the same hook creates, and a fixture would name it before it exists — on `bench install-app`,
  which runs no `after_migrate`, for good. A default naming a missing format makes the desk
  drop "Standard" from the Print menu.
- `setup/supplier_groups.py` (`after_migrate`) inserts the
  `Supplier-supplier_group-label` Property Setter **only if missing** with the same
  value the fixture carries — benign duplication, can never override the fixture.
- One-shot patches (`patches/`) own further `is_system_generated = 1` fields (e.g. the
  Project procurement buttons). Fresh installs get those from the patches, not from
  fixtures — keep the patches.

## Fresh-install caveats

These concern building a brand-new site from this app (on the production site every
fixture record already exists; the only production effect noted below is the benign
one-time `custom = 1` → app-owned flip):

- ~~16 of the 28 Link/Table target doctypes are DB-only custom DocTypes~~ —
  **resolved in v0.7.0**: all 17 such DocTypes (the 16 fixture-referenced ones plus
  the transitively required Value Streams) are now proper app DocTypes under
  `crm_enhancements/doctype/` and `project_enhancements/doctype/`. App doctype sync
  runs before fixture sync on both migrate and fresh install, so `custom_field.json`
  imports cleanly. On the live site, the first v0.7.0 migrate flips them from
  `custom = 1` to app-owned (schema and data untouched); from then on their
  definitions are edited in the repo, not the UI. One name to watch: **Lead Source**
  — this ERPNext v16 install no longer ships its old doctype of that name, but if a
  future ERPNext upgrade reintroduces it, the names will collide and ours must be
  renamed first.
- Custom Fields import in file order (alphabetical by name), so a field whose
  `insert_after` points at a field created later in the file may land at the end of
  the form (cosmetic; identical to `bench export-fixtures` behavior).
