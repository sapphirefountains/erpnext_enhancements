# WI-011 — Apply Runbook (role cleanup)

Companion to [`wi011-access-matrix.md`](wi011-access-matrix.md). This is the exact, ordered change set to bring prod in line with the matrix, split by risk. **Group A is safe to apply now; Group B changes who can approve payments / hold admin and needs the CEO's sign-off.**

## Application status (2026-07-24) — ✅ complete

- **Group A — ✅ applied.** the purchasing agent via API; the account executive, the marketing specialist and a former technician in Desk. Verified: none of the four holds Accounts Manager or Accounts User.
- **Group B — ✅ applied** (by admin). Verified SoD: **the Finance & Accounting Manager = Accounts User (preparer), NOT Accounts Manager**; **the CEO = Accounts Manager (approver)** → preparer ≠ approver holds. `billing@` disabled.
- **Decisions:** `triton@` kept as-is (active service account); the accounts of two staff members (one on a personal Gmail address) **retained** (future users, not disabled).
- **✅ Resolved:** The outside CPA's external account had `PO Approver` removed. Verified: `PO Approver` holders are now **the CEO + the operations manager only**. WI-011 role cleanup is complete.

## Mechanism & API limitation (verified 2026-07-24)

- ~~This site uses the single **`User.role_profile_name`** field (no multi `role_profiles`).~~ **Corrected 2026-07-28 (WI-066):** this is wrong. `tabUser Role Profile` exists and **multiple role profiles per user are already in live use** — the account executive holds `Sales` + `Sales Team`, a former technician `Technician` + `Production Team`, the electrical designer `Design Team` + `Production Team`, the marketing specialist `Sales & Marketing` + `Sales Team`. Frappe **unions** the roles of every assigned profile. WI-066 depends on this: a user who carries a profile cannot hold a direct role durably (see next bullet), so the only way to give the project manager and the Finance & Accounting Manager `PO Creator` is a second, single-role profile.
- **Role changes must be made in the Desk UI, not the API.** MCP `update_document` can only edit `User.roles` when the user has **no** Role Profile assigned; while a profile is set, role edits are **silently discarded** on save and the profile field **cannot be cleared** via the API (both empty-string and `null` updates report success but do nothing). Reserve the API for reads.
  - **Root cause (found in WI-066):** `User.validate` calls `populate_role_profile_roles`, which — whenever at least one role profile is set — rebuilds `roles` from the union of those profiles on **every** save. Direct roles are dropped, not merged. The Desk enforces the same rule visually by disabling the Roles grid once a profile is assigned. So this is not an API quirk to work around: for a profiled user, **a role can only be granted through a profile**.
- The lean profiles (`Sales`, `Purchase`, …) **omit the employee baseline** (`Employee`, `Employee Self Service`, desk access), and some profiles are **bloated** (`Sales Team`/`Finance Team` include `Accounts Manager`; `Design Team`/`Production Team` include `Purchase Master Manager`). So the safe cleanup is to **uncheck the specific over-granted roles**, not reset a user to a profile. Full profile de-bloating is a Phase-2 WI-010 follow-up.

**Rollback snapshot** of every affected user (`role_profile_name` + `roles[]`) was captured before applying; role changes are non-destructive (no document/ledger impact).

## Group A — remove over-granted finance/admin roles (in Desk)

For each user below: open `Users & Permissions → User → <person>`, **clear the Role Profile field** if set, **uncheck the listed roles**, and Save.

| User | Clear profile | Uncheck roles |
|---|---|---|
| the purchasing agent | (was null) | ✅ **DONE** — System Manager, Script Manager, Accounts Manager, Accounts User, Accounts Receivable, Auditor, Finance Team, Executive Team, HR Manager |
| the account executive (Sales Rep) | `Sales` (stray) | Accounts Manager, Accounts User |
| the marketing specialist (Marketing) | `Sales Team` | Accounts Manager, Accounts User |
| a former technician (Junior Tech) | `Production Team` | Accounts User (stray) |

Unchecking `Accounts Manager` removes payment-approval (Payment Entry submit) — the SoD goal. No change needed for the project manager or Tech A (no finance/admin roles) or the designers / other technicians; their broad-but-benign role sets are a Phase-2 profile trim, not a security risk.

## Group B — needs CEO sign-off (changes approval authority / admin)

1. **The Finance & Accounting Manager — make the AP/AR *preparer* only.** Remove the `Finance Team` profile; set direct roles: `Accounts User`, `Purchase Manager`, `Purchase User`, `Stock User`, `Employee`, `Employee Self Service`, `System User`. **Removes `Accounts Manager`** so that user can enter but not approve payments.
2. **The CEO — the *approver*.** Keep `Accounts Manager` + `System Manager` + `PO Approver`. (Confirms preparer ≠ approver: the Finance & Accounting Manager prepares, the CEO approves.)
3. **The operations manager — sys-admin.** Keep `System Manager` + `PO Approver`.
4. **The outside CPA — keep access; NOT `PO Approver`** (already true). *Per direction, the outside CPA retains broad access.* **Optional tightening (recommended for an external party):** swap the `System Manager` profile for a scoped set — `Auditor` (read-all) + `Accounts Manager` + `Accounts User` + `Report Manager` + `Analytics` — which removes `Script Manager` (run server code) and user-management while keeping full accounting/reporting visibility. Decision: keep-as-is vs scope-down.
5. **Service / uncertain accounts** (decisions 2026-07-24):
   - `triton@sapphirefountains.com` — **kept as-is** (active service account, 72 roles; per direction, not scoped).
   - `poseidon@sapphirefountains.com` — active service account (used today, 12 roles); leave as-is, revisit in a Phase-2 review if desired.
   - The accounts of two staff members (one on a personal Gmail address, one on a company address) — **retained** (future users; not disabled, per direction).
   - `billing@sapphirefountains.com` — disabled ✅.

## Acceptance check after apply

- `enabled=1 System User` with null `role_profile_name` = 0 — **note:** the Finance & Accounting Manager, the CEO, the operations manager and the outside CPA are intentionally direct-role-managed (they need role sets no single profile provides), so if the criterion is read strictly as "every enabled user has a profile," either assign them a base profile + document the direct additions, or record them as approved direct-managed exceptions. **CEO to choose** which reading applies.
- ≥1 `Accounts Manager` who is not the daily preparer → the CEO (approver) ≠ the Finance & Accounting Manager (preparer). ✅ once Group B lands.
- Kiosk `Employee.user_id` for the 15 active employees → already set. ✅

## Rollback

Restore each changed user's `role_profile_name` + `roles[]` from the pre-apply snapshot. Role changes are non-destructive to data; no document or ledger impact.
