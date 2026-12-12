---
name: jlc-fab-verify
description: >
  Use when verifying EasyEDA Pro (.eprj3) PCB manufacturing exports (Gerber RS-274X, Excellon PTH/NPTH
  drills, BOM .xlsx/.csv, PickAndPlace CPL) against design intent before ordering PCBs or SMT assembly,
  checking .evar assembly variants (DNP exclusion), or closing the AI EDA edit-export-verify loop.
---

# jlc-fab-verify — AI Closed-Loop PCB Fabrication Verification

Use `jlc-fab-verify` as the deterministic pre-fab sign-off gate after EasyEDA Pro exports Gerber, Excellon, BOM, and CPL files. Unlike client-side DRC (which checks source primitives inside the editor), `jlc-fab-verify` performs **cross-source equivalence verification** between `.eprj3` design truth and exported fabrication artifacts on disk.

## Scope & Safety Guardrails

1. **Supported boards**: 2-layer and 4-layer rigid single boards with through-hole PTH/NPTH drills/slots. (Blind/buried vias, `.epan2` panelization, rigid-flex, and ODB++/IPC-2581 are out of scope.)
2. **Read-only inputs**: NEVER modify, extract into, or write reports inside the `.eprj3` project folder or fabrication package directory. Always choose an isolated `--out` directory (or omit `out_dir` in MCP to use system temp storage).
3. **Headless operation**: NEVER launch `lceda-pro.exe` GUI during automated verification.
4. **Token discipline**: Always pass `--report-format agent --overlay-format none --stdout` on CLI or call `verify_fab_package` (default `overlay_format="none"`) during diagnostic loops; only generate PNG/SVG overlays when visual evidence crops are needed.

## Installation & Entrypoints

- **Non-editable or editable install**: `pip install .` (or `pip install -e .`) exposes `jlc-verify`, `jlc-verify-mcp`, and `jlc-verify-bridge`.
- **MCP Server (recommended)**: `jlc-verify-mcp` (or `python -m jlc_fab_verify.mcp_server` with `PYTHONPATH=src`).
- **CLI**: `jlc-verify` (or `python -m jlc_fab_verify`).
- **Companion Bridge + `.eext`**: `jlc-verify-bridge serve --port 49635` (or double-click standalone `jlc-verify-bridge.exe`) links `jlc-verify-mcp` to EasyEDA Pro's native `.eext` extension.

## 5-Step AI Closed-Loop SOP

### Step 1: Discover Project Variants
Call `inspect_project_variants(project_path)` to verify board metadata (`layer_count`, `component_count`, `net_count`) and inspect `.evar` assembly variants. Confirm which `variant` (e.g. `default`, `lite`) the user intends to order.

### Step 2: Run Cross-Source Verification
- **Via MCP**: Call `verify_fab_package(project_path, package_path, variant=..., overlay_format="none")`.
- **Via CLI**:
  ```bash
  jlc-verify --project <project_dir> --package <fab_package.zip> --variant <variant> --out <isolated_out_dir> --report-format agent --overlay-format none --stdout
  ```
Inspect `verdict` (`PASS` | `FAIL`), `exit_code_hint` (`0`, `1`, `4`), and `counts`.

### Step 3: Triage Grouped Root Causes
Do NOT dump raw Gerber/BOM files into context. Read `root_cause_groups[]` in `agent_report.json`:
- `root_cause_code`: deterministic failure category (see table below)
- `designators` & `net_names`: exact affected parts and nets
- `affected_locations_mm`: exact `(x, y)` mm coordinates and `expected` vs `actual`
- `remediation_steps` & `easyeda_pro_target`: where to fix (`pcb`, `schematic`, or `export`)

For deeper raw evidence on a specific defect, call `explain_finding(report_dir, finding_id=...)` (optionally re-run with `overlay_format="png"` to generate zoomed `crops/*.png`), or call `locate_finding_in_easyeda(report_dir, finding_id=...)` to highlight/zoom the defect read-only inside EasyEDA Pro via the connected `.eext` extension over `jlc-verify-bridge` (`127.0.0.1:49635`, with `Run API Gateway` fallback or `dry_run=True` JS output if offline).

### Step 4: Fix in EasyEDA Pro & Re-Export
Guide or apply the fix in EasyEDA Pro (`pcb`, `schematic`, or `export` dialog) — optionally using `locate_finding_in_easyeda` (which pairs with `verify_fab_package` auto-sync to `jlc-verify-bridge`) to focus the target component, net, or region — and re-export the updated Gerber/Drill/BOM/CPL package cleanly.

### Step 5: Closed-Loop Re-Verification
Run `verify_fab_package` into a new `after_report_dir`, then call `compare_verification_runs(before_report_dir, after_report_dir)`:
- Proceed to fab order ONLY when `verdict == "PASS"` and `closed_loop_status` is `"RESOLVED"` or `"STILL_PASSING"` with `new_regression_count == 0`.

## Quick Reference: Root-Cause Remediation Map

| `root_cause_code` | Typical Cause | Primary Fix Action |
| :--- | :--- | :--- |
| `COPPER_NET_OPEN` | Unrouted ratline, broken trace, unbuilt pour, missing via | Route net / rebuild pour (`Shift+B`) in PCB editor, re-export Gerber + Drill |
| `COPPER_NET_SHORT` | Copper bridge or clearance violation between distinct nets | Remove bridge / fix clearance rule in PCB editor, re-export Gerber |
| `DNP_VARIANT_LEAK_CPL` / `DNP_VARIANT_LEAK_BOM` | Wrong assembly variant active during export | Switch active variant in EasyEDA Pro before exporting BOM/CPL |
| `BOM_MISSING_COMPONENT` / `CPL_MISSING_COMPONENT` | Part omitted from BOM/CPL export or mismatched LCSC code | Check `Add into BOM` / `Convert to PCB` and LCSC Part #, re-export |
| `CPL_ROTATION_MISMATCH` / `CPL_SIDE_MISMATCH` | SMT CPL rotation/side diverges from PCB footprint | Re-export PickAndPlace CSV cleanly in JLCPCB SMT format |
| `MISSING_DRILL_HIT` / `DRILL_DIAMETER_MISMATCH` / `PTH_NPTH_CLASS_SWAP` | Drill export omitted hits or swapped PTH/NPTH | Re-export both PTH & NPTH Excellon files in metric mm |
| `PAD_TENTED_NO_MASK_OPENING` / `MASK_BRIDGE_OVER_OPENING` | Solder mask expansion covers pad or bridges adjacent pads | Adjust Solder Mask Expansion rule in PCB, re-export `.GTS`/`.GBS` |
| `MISSING_STENCIL_OPENING` / `STENCIL_AREA_RATIO` | Missing or mis-sized paste aperture | Check Paste Mask Expansion and include `.GTP`/`.GBP` in export |
| `MISSING_COPPER_LAYER` / `MISSING_OUTLINE_GERBER` | Disabled layer(s) in Gerber export dialog | Check all signal/plane/outline layers in Gerber export dialog |
