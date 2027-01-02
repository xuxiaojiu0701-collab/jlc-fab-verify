---
name: jlc-fab-verify
description: >
  Read-only EasyEDA Pro (.eprj3) PCB manufacturing package verification & zero-Python AI remote control
  (Gerber 1-16+L pos/neg copper, Excellon/G85 slots, mask/stencil, BOM/CPL, .evar DNP, cost tips, iBOM).
---

# jlc-fab-verify — Read-Only PCB Sign-Off & EasyEDA Pro AI Remote Control

Use `jlc-fab-verify` as the deterministic pre-fab sign-off gate comparing `.eprj3` design truth against exported Gerber, Excellon, BOM, and CPL packages.

## Safety & Scope Guardrails

1. **Scope**: 1–16+ layer rigid single boards (PTH/NPTH drills, `G85` slots, positive/negative planes, `.evar` variants). Out of scope: ODB++/IPC-2581, blind/buried vias, rigid-flex, `.epan2` panelization.
2. **Strictly read-only**: Never edit `.eprj3` sources or fabrication packages; never launch `lceda-pro.exe` GUI. Keep `--out` outside input directories.
3. **Loopback-only**: Companion bridge & `/mcp` run strictly on `127.0.0.1` (`49635` with automatic fallback `39635 / 29635 / 19635 / 49636 / 49637`).
4. **Token discipline**: Use `overlay_format="none"` during iterative CLI/MCP file loops; inspect `root_cause_groups[]` instead of raw Gerber/BOM files.

## Connection Modes

- **Zero-Python Live AI Remote Control (Recommended)**: Run `jlc-verify-bridge.exe` and point MCP client to `http://127.0.0.1:49635/mcp` (Streamable HTTP). The EasyEDA Pro `.eext` extension auto-connects silently.
- **Stdio MCP / CLI**: `pip install -e .` exposes `jlc-verify` (plus `jlc-verify doctor`), `jlc-verify-mcp`, and `jlc-verify-bridge`.

## 9 Compact Read-Only MCP Tools

| Tool | When to Use |
| :--- | :--- |
| `verify_open_pcb_in_easyeda` | User has a PCB open in EasyEDA Pro → one-click remote export, full 7-check verification, cost tips, and `report.html` / `ibom_url` |
| `control_easyeda_view` | Read-only view actions: `status`, `highlight` (arbitrary `designators`/`net_names`/`x_mm,y_mm`), `open_panel`, `open_report` (`overlay` or `ibom`), `clear` |
| `diff_fab_revisions` | Read-only 1-bit pixel-level copper diff (Red removed / Green added / Gray unchanged) + structured BOM/CPL/drill ECO + `diff_report.html` between two fabrication packages |
| `inspect_project_variants` | Inspect local `.eprj3` board stats & `.evar` assembly variants / DNP lists |
| `verify_fab_package` | Cross-source verify local `.eprj3` vs exported package dir or `.zip` |
| `explain_finding` | Inspect specific `finding_id` / `root_cause_code` coordinates, delta & evidence crop path |
| `compare_verification_runs` | Prove before/after resolution; blocks `BASELINE_DRIFT` if project, variant, layer count, checks, or component count changed |
| `locate_finding_in_easyeda` | Highlight & zoom a specific `finding_id` from a saved report directory inside EasyEDA Pro |
| `get_verification_capabilities` | Query active checks, exit codes (`0/1/2/3/4`), and scope boundaries |

## Closed-Loop Workflow

1. **Live PCB in EasyEDA Pro**: Call `control_easyeda_view(action="status")` → `verify_open_pcb_in_easyeda()`. Highlight problem parts with `control_easyeda_view(action="highlight", ...)` or open hand-solder view with `action="open_report", view="ibom"`.
2. **Local `.eprj3` + Package**: Call `inspect_project_variants` → `verify_fab_package(..., overlay_format="none")` → guide fix in `pcb` / `schematic` / `export` → re-export → re-verify into a new directory → `compare_verification_runs(before, after)`.
3. **Revision Diff & ECO Review**: Call `diff_fab_revisions(before_package=..., after_package=...)` (or CLI `jlc-verify diff`) to inspect Red/Green/Gray 1-bit copper diffs, risk flags, and BOM/CPL/drill changes.
4. **Order Sign-Off Gate**: Approve fab order ONLY when `verdict == "PASS"`, `closed_loop_status` is `"RESOLVED"` or `"STILL_PASSING"`, `new_regression_count == 0`, and `baseline_drift_detected == False`.

## Key Root-Cause Categories

- **Alignment / Structure (`exit=4/1`)**: `ALIGNMENT_SCALE_MISMATCH`, `ALIGNMENT_RESIDUAL_EXCEEDED`, `MISSING_COPPER_LAYER`, `MISSING_OUTLINE_GERBER`, `OUTLINE_GEOMETRY_MISMATCH`, `BOARD_CUTOUT_MISMATCH`
- **Copper Raster (`fatal`)**: `COPPER_NET_OPEN`, `COPPER_NET_SHORT` (includes recommended surface multimeter probe pad pair)
- **Drill & Slot**: `MISSING_DRILL_FILE`, `PTH_NPTH_CLASS_SWAP`, `MISSING_DRILL_HIT`, `EXTRA_DRILL_HIT`, `DRILL_DIAMETER_MISMATCH`, `DRILL_ANNULAR_RING_VIOLATION`, `DRILL_SLOT_MISMATCH`, `DRILL_POSITION_OFFSET`, `DRILL_DUPLICATE_HIT`, `DRILL_TOO_CLOSE_TO_EDGE`
- **Mask & Stencil**: `MISSING_MASK_LAYER`, `EMPTY_MASK_LAYER`, `PAD_TENTED_NO_MASK_OPENING`, `MASK_BRIDGE_OVER_OPENING`, `MASK_ENCROACHMENT`, `MASK_OFFSET`, `MISSING_STENCIL_LAYER`, `EMPTY_STENCIL_LAYER`, `MISSING_STENCIL_OPENING`, `UNEXPECTED_STENCIL_OPENING`, `STENCIL_OVERHANG`, `STENCIL_OFFSET`, `STENCIL_AREA_RATIO`
- **BOM / CPL / `.evar` Variants**: `DNP_VARIANT_LEAK_CPL`, `DNP_VARIANT_LEAK_BOM`, `BOM_MISSING_COMPONENT`, `CPL_MISSING_COMPONENT`, `BOM_LCSC_MISMATCH`, `BOM_LCSC_FORMAT_INVALID`, `BOM_SAME_LCSC_CONFLICT`, `BOM_QUANTITY_MISMATCH`, `BOM_DUPLICATE_ROW`, `BOM_CPL_EXTRA_COMPONENT`, `CPL_DUPLICATE_ROW`, `CPL_SIDE_MISMATCH`, `CPL_POSITION_OFFSET`, `CPL_ROTATION_MISMATCH`
