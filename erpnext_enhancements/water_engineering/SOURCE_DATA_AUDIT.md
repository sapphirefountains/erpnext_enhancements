# Water Engineering — Source-Document Data Audit & Roadmap

Audit of the 11 Sapphire design documents (DOC-0025/0028/0048/0049/0062/0092/0119/0121/0123/0126/0127)
against what the calc engine + doctypes currently use. Goal: surface every datum/rule/table the
tooling *should* use but doesn't yet, prioritized.

Status legend: ✅ done · ▶ recommended next · ◇ needs a product/engineering decision · ⏳ larger effort.

---

## Closed out in v1.771.0 (Fountain Designer rebuild, phase H)

This audit was written against the schema-1 engine and its child tables. The rebuild of 2026-11-01
(`docs/fountain-designer/PLAN.md`, [ADR 0018](../../decisions/adr/0018-fountain-designer-rebuild.md))
replaced both, so every item that was still open below is closed here: **done** (with the phase that
did it), **dropped** (with why), or **moved to the backlog**. The tables further down are kept as
the record of the audit; read this section for where each item stands.

**Backlog**: `docs/fountain-designer/PLAN.md` section 6, "Open items for the designers (the electrical designer,
the junior designer)". The items moved there are tagged *(backlog)*.

| Item | Outcome |
|---|---|
| Pipe pressure as a per-segment status | ✅ done, phase B (v1.767.0): `autosize.pick_pipe` checks each segment's rating against its pressure at the real operating flow and fails it as `pipe_pressure`; the derive raises it as a `DesignIssue` on that segment (phase E) |
| Slot-channel circular-crest weir (DOC-0049 M, C=3.70) | ◇ *(backlog)*: still needs exact-cell verification before it is coded; no family uses it yet |
| Low-velocity (<0.5 FPS) settling band | ✅ done before the rebuild: `pipe.velocity_status` bands below the self-cleaning velocity (`constants.py`), and the Piping Schedule prints it (phase G) |
| Aggregated Fitting Schedule | ✅ done, phases B and G: `engine.bom.fitting_counts` and the cut list, printed on Water Feature Design - Schedules (v1.770.0) |
| O&M manual print (DOC-0123) | Split. The design's own O&M (cost a year, water plan, maintenance schedule, winterization and start-up) is ✅ done in phase G's Operations and Winterization print. The DOC-0123 control-panel O&M manual (parties, fuses, screen tree) is ⏳ *(backlog)* |
| Structural / concrete / rebar (DOC-0119) | ✅ done, phase S (v1.765.0 and v1.766.0): `engine/structural/`, the rebar schedule and quantities on the Schedules print |
| Catalog Item seeds (DOC-0028 part numbers) | Split. Pumps, nozzles and lights from manufacturer data are ✅ done, phase D (v1.758.0, `catalog_seed.py`, only approved rows). The Splash Wizard controllers, expansions and the WP-40 enclosure are ✅ named by part number in phase L's panel BOM (`engine/controls/controller.py`); seeding them as Items is ◇ *(backlog)* |
| `FT_PER_PSI` = 2.308966 | ✅ done, phase A (v1.760.0), with the golden refresh |
| DOC-0049 #7 equivalent-length minor-loss model | Dropped: Darcy-Weisbach with Darby 3-K fittings governs (decision 8, phase A); the Hazen-Williams figure stays only as the workbook cross-check |
| DOC-0049 #9 Stenner feed-pump GPD table | Dropped as a calc: the electrical load list carries the Stenner 45M class current (phase L); the feed rate comes from the Item's `custom_feed_rate_gpd` |
| DOC-0119 #2 drain-capacity divergence | ✅ done before the rebuild: `drainage.size_drain` carries the full-pipe note beside its conservative half-full figure |
| DOC-0119 #3 jet height to basin setback and freeboard | ✅ done, phases B and C: `families/jets.splash_setback_ft` and `hydraulics/basin_checks` (level rise against freeboard) |
| DOC-0119 #6 Schedules output | ✅ done, phase G (Equipment, Piping and Fitting Schedules) |
| DOC-0119 #7 package completeness checklist | ✅ done, phase E: `issues.model_readiness` and the `issue_ready` gate that submission requires |
| DOC-0028 #2 `controller_hardware` (Nextion vs LCD) | ◇ *(backlog, decision)*: phase L selects the Splash Wizard family from DOC-0062 (4-button UI and LCD), but the Control Panel Design field still defaults to Nextion; which screen the shipping panel uses is the designers' call |
| DOC-0028 #3 enclosure part number | ✅ done, phase L: the WP-40 box 500615 and lid 500616 in the panel design |
| DOC-0028 #4 valve-channel option (6 / 9) | ✅ done, phase L: the controller and its expansions are chosen by valve count (500624 to 500631) |
| DOC-0062 Splash Wizard MAX labeled FCA002 | ◇ *(backlog, upstream data)*: still to confirm with engineering; phase L records the mislabel |
| DOC-0025 #7 I/O point voltage and output fields | Split. Phase L (v1.764.0) generates the I/O list from the design, with each point's signal and device, and the pumps' phase, HP and control topology. A per-point voltage field on Control IO Point is ◇ *(backlog)* |
| DOC-0123 #9 O&M generator, #10 screen tree | ⏳ *(backlog)*, with the control-panel O&M manual above |

---

## Done in this pass (v1.106–1.113)
- ✅ Pipe fittings/components picked from a catalog dropdown (no hand-typed JSON); catalog = engine's
  `FITTING_K` / `COMPONENT_COEFF`.
- ✅ AI `save_water_design` is catalog-aware (valid `type` values embedded in the tool schema).
- ✅ "Show the math" now renders per-segment friction / fitting / component cards (`segment_loss_results`).
- ✅ **Weir/edge sheet-rate guidance** (DOC-0049 B): flow-per-foot + wind band + the *operate ~0.5 /
  engineer 4–6 GPM/ft* rule; under-sheeted edges warn. **Fixed mis-citation**: the 0.5 GPM/ft tier/edge
  rate is DOC-0049 B, not DOC-0119 (corrected in `feature.py` + the tier doctype).
- ✅ `Control Panel Design.product_family` → Select (Splash Wizard Basic / PLUS / MAX, DOC-0062).
- ✅ **Pipe pressure ratings** (DOC-0049 #1): full PSI/weight table + `pipe_pressure_rating` /
  `pipe_pressure_check`; the spine flags under-rated discharge pipe.
- ✅ **Nonlinear component-loss curves** (DOC-0049 #2): `component_loss` interpolates real curves +
  warns past `max_gpm`.
- ✅ **CYA chlorine floor** (DOC-0119 #1): `chemistry_targets(cya_ppm, free_cl_ppm)`.
- ✅ **`lighting_design`** (watts/SF, DOC-0049 #5) + **`overflow_check`** (precip/overflow, DOC-0049 #6).
- ✅ **Controls capture** (DOC-0025/0123/0127): Theory of Operation, parties, 2nd control voltage, power
  source-of-confirmation, **Fuses** child table, seeded standard **I/O list**, two-stage **wind**
  interlock, LCD controller_hardware option.
- ✅ **Print formats**: Water Feature Design **Schedules** (Equipment + Piping, DOC-0121) and Control
  Panel Design **Submittal** (DOC-0126 verbatim sections).

## Still open (recommended next)
- ◇ Pipe pressure surfaced as a per-segment doctype status field (currently a warning + audit card only).
- ◇ Slot-channel circular-crest weir (DOC-0049 M, C=3.70) — needs exact-cell verification before coding.
- ◇ Low-velocity (<0.5 FPS) settling band on `velocity_status`.
- ◇ Aggregated **Fitting Schedule** (total qty per fitting type) — needs server-side aggregation (print
  Jinja can't parse the per-segment JSON); Schedules currently lists fittings per run.
- ◇ O&M manual print format (DOC-0123) — now unblocked (parties + fuses fields exist); needs the
  Project address pulled through the `project` link.
- ◇ Structural/concrete/rebar module (DOC-0119) — out of the Phase-1 hydraulic scope.
- ◇ Catalog Item seeds (DOC-0028 part numbers: controllers, pumps, lights, enclosures).
- ◇ `FT_PER_PSI` = 2.308966 (verified in DOC-0049 F-Formulas) — value upgrade + golden refresh.

---

## DOC-0049 Advanced Fluid Engineering — the core formula workbook (richest)

| # | Gap | Specifics | Plug-in | Effort | Pri |
|---|-----|-----------|---------|--------|-----|
| 1 | **Pipe pressure & weight specs** | sheets 1–3: per size OD, wall, dry/wet lb-ft, max temp, **PSI @73°F & @110°F (=½)**. e.g. 2" SCH40 = 166/83 PSI, 2" SCH80 = 255, 4" SCH40 = 133/66.5 | extend `PIPE_SPECS`; add `pipe_pressure_check(material,size,system_psi,temp)`; surface a per-segment rating status | M | ▶ HIGH — engine sizes by velocity but never checks the pipe is rated for the pressure |
| 2 | **Nonlinear component-loss curves + max-flow limits** | sheet 7: filters are convex (CCP520: 1.8→3.1 ft from 50→60 GPM), each has a hard max GPM (skimmer 75, CCP240 90…) | replace single-slope `COMPONENT_COEFF` with `(gpm,ft)` tables + `max_gpm`; interpolate in `component_loss`; warn over max | M | ▶ HIGH (changes existing TDH numbers → more accurate) |
| 3 | **Low-velocity (<0.5 FPS) settling warning** | sheets 5/6 major-loss tables blank <0.5 FPS | add a "below self-cleaning velocity" band to `velocity_status` | S | ▶ MED |
| 4 | **Slot-channel circular-crest weir** | sheet M: C=3.70 @ hd/Rs=0.33, `H=12*((Q/448.8)/(C*2πRs/12))^(2/3)`, slot n=0.02 | new `slot_channel()` in `workbook.py` | M | ◇ MED |
| 5 | **Lighting watts/SF design bands** | sheet D: shallow pond 0.25–0.75, residential 0.5–1.0, public 1.0–1.5, diving<12' 1.5–2.0, diving>12'/competition 2.0–3.0 W/SF | `lighting_design(area_sf, pool_class)` (recommend wattage vs only roll up fixtures) | S | ▶ MED |
| 6 | **Precip/overflow sizing** | sheets D/G: design rain **7.9 in/hr**; overflow pipe GPM 3"=15, 4"=29, 6"=81; autofill = 20-min refill of evap | `overflow_check(area_sf, pipe_size)` | S | ▶ MED |
| 7 | **Equivalent-pipe-length minor-loss model** | sheet 4: `L_eq = 2.018*K*Q^0.15*D^0.8655` (C=130, k=10.456) | optional `fitting_equiv_length()` cross-check | S | ◇ LOW |
| 8 | `FT_PER_PSI` is in source after all | F-Formulas F173 = **2.308966** (code comment says "not in source docs") | update value + citation; refresh any golden | S | ◇ LOW (golden-test touch) |
| 9 | Stenner feed-pump GPD table | sheet 8 setting 1–10 → 0.8–17 GPD @100 PSI | niche | S | ◇ LOW |

Notes: HW constant 10.44 (pipe) vs 10.456 (TDH) is already handled. Pump curves (sheet 8) are images — not extractable; pump rated GPM/TDH must come from manufacturer cut-sheets.

## DOC-0119 / DOC-0121 Design Guidelines

| # | Gap | Specifics | Plug-in | Effort | Pri |
|---|-----|-----------|---------|--------|-----|
| 1 | **CYA-coupled chlorine floor** | FC ≥ 7.5%×CYA and ≥2 ppm when CYA used | warn in `chemistry` when target FC below the floor | S | ▶ HIGH (sanitation correctness) |
| 2 | **Drain-capacity divergence is silent** | DOC-0119 full-pipe tables (4"@2%=196 GPM) are ~3× the engine's conservative half-full figure (engine is intentionally conservative) | `size_drain` emits an info note showing both bases | M | ▶ MED (stops "engine looks wrong") |
| 3 | Jet height → basin setback/freeboard | `jet_trajectory` advises setback but there's no field/validation | add `freeboard_in`/`setback_ft` to basin + validate ≥ jet height | M | ◇ MED |
| 4 | Sand filter cap 3 GPM/SF, chem targets | already encoded & matching ✅ | — | — | — |
| 5 | Concrete/rebar deterministic tables | 2" cover, 4–6" stem wall, #4 @18" o.c., wall→spacing (10"→12", 8"→16"), 12" gravel | new structural module/print-notes (out of Phase-1 hydraulics) | L | ⏳ |
| 6 | **Schedules (BOM) output** | DOC-0121 requires Equipment / Piping / **Fitting** Schedules, 11×17-legible | print formats from the existing child tables | M | ◇ MED-HIGH |
| 7 | Design-package completeness checklist | extend `completion_percent`/`next_inputs_needed` to a package checklist | S–M | ◇ MED |

## DOC-0028 / DOC-0062 Part Numbers & Platforms

| # | Gap | Specifics | Plug-in | Effort | Pri |
|---|-----|-----------|---------|--------|-----|
| 1 | `product_family` Select | Splash Wizard Basic/PLUS/MAX | ✅ done | S | ✅ |
| 2 | **controller_hardware mismatch** | doctype default says "Nextion HMI"; DOC-0062 EDP001/SDP001 say **LCD + 4-button UI + Power Relay**, no Nextion | reconcile the option text | S | ◇ **DECISION — which screen does the shipping panel use?** |
| 3 | `enclosure_part_no` validation | WP-40 (box 500615 / lid 500616), DC-34P (500109), backplane YH-161407 (500656) | Select/validate; keep WP-40 default | S | ▶ LOW-MED |
| 4 | Valve-channel option | sold in **6** and **9** valve variants (+ expansion) | tie to `solenoid_valve_qty` | S | ▶ MED |
| 5 | Seed catalog Items | controllers 500624–631, WP-40 box/lid 500615/616, Basic PCB 500658, pumps 500014/035/141/144/202, lights 500017/104-107 | ERPNext Item fixtures (Made-to-Spec) | M | ◇ MED |
| — | Part numbers are a flat 6-digit register (500000→501202), no smart encoding | (informational) | — | — | — |
| — | **Data bug to flag upstream**: Splash Wizard MAX is labeled `FCA002` (dup of PLUS) with empty platform cells | confirm with engineering | — | ◇ |

## DOC-0025/0123/0126/0127 Controls (Control Panel Design)

| # | Gap | Specifics | Plug-in | Effort | Pri |
|---|-----|-----------|---------|--------|-----|
| 1 | **Seed standard I/O list** | E-stop, water-level controller, wind sensor (DOC-0126 inputs) — interlocks are seeded but matching inputs aren't | `DEFAULT_IO_POINTS` mirroring `DEFAULT_INTERLOCKS` | S | ▶ HIGH |
| 2 | **`theory_of_operation` field** | DOC-0127 makes a written Theory of Operation mandatory | Long Text on CPD | S | ▶ HIGH |
| 3 | **Control Panel Submittal print format** | DOC-0126's 8 sections render from CPD (doctype already holds the data) | print format / web template | M | ◇ HIGH (deliverable) |
| 4 | Design & construction companies | Fountain Design / Electrical / Construction parties (name/phone/addr/contact/email) — feeds DOC-0025 intake + DOC-0123 O&M | small child table | S–M | ◇ HIGH (blocks O&M gen) |
| 5 | Wind two-threshold interlock | DOC-0123: medium (VFD windy speed) vs high (feature pumps off) — current single "Wind high→stop" under-models | split seed or use `threshold` | S | ▶ MED |
| 6 | Fuses child table | DOC-0123 O&M "Fuses" (qty, replacement P/N) | `Control Fuse` child | S | ◇ MED |
| 7 | IO Point voltage / output fields | DOC-0025 wants per-point voltage, + phase/HP/control-method for outputs | enrich Control IO Point | S | ◇ MED |
| 8 | source_of_confirmation + main voltage_type; 2nd control voltage | DOC-0025 power block | fields on CPD | S | ◇ LOW-MED |
| 9 | O&M manual generator | DOC-0123 section tree (needs #4 + #6 first) | print format | M | ⏳ |
| 10 | Screen tree | real set Home/Maintenance/Schedule/Status + 6 sub-screens + Run/Maintenance modes | remodel screens | M | ⏳ |
| — | DOC-0092 NCR/CAPA | company-wide quality form, **not** CPD tooling | standalone doctype if ever wanted | — | ◇ deprioritize |

## DOC-0048 Fountain Design Data — per-project entry template (thin catalog value)
- Not a manufacturer catalog: one worked example, no nozzle cut-sheets / pump curves / fitting tables.
- Reusable constants: turnover **2/hr** (already `DEFAULT_TURNOVERS_PER_HR`); evaporation min/avg/max
  **0.178 / 0.254 / 0.330 in/day** (engine already has ASHRAE `evaporation_rate`); equipment-room
  ventilation **0.48 cfm/ft²** + 3-min air change (new, but mechanical-room scope, not hydraulics).
- Two Pentair pump nameplates (22019 WhisperFlo XF 5HP, 342002 SuperFlo VST 1.5HP) → ERPNext Items, but
  no rated GPM/TDH/curve, so they feed `electrical_load` only, not `select_pump`.

---

## Recommended next batch (safe, high-value, additive)
1. Pipe pressure ratings + `pipe_pressure_check` (DOC-0049 #1) — needs careful extraction of sheets 1–3.
2. Nonlinear component-loss curves + max-flow warnings (DOC-0049 #2).
3. CYA chlorine floor warning (DOC-0119 #1).
4. `lighting_design` watts/SF + `overflow_check` (DOC-0049 #5/#6).
5. Controls quick wins: `DEFAULT_IO_POINTS`, `theory_of_operation`, wind two-threshold (DOC-0127).

## Decisions needed
- **controller_hardware**: Nextion HMI (current default) vs LCD + 4-button (DOC-0062)? Which does the
  shipping Splash Wizard actually use?
- **How far to go on deliverables**: build the Control Panel Submittal + Equipment/Piping/Fitting
  Schedule print formats? the O&M generator? a structural/concrete module? (each is its own PR)
- Confirm the DOC-0062 Splash Wizard **MAX = FCA003** (source mislabels it FCA002).
