"""LLM-optimized diagnostic reporting, remediation playbooks, and closed-loop diffs."""

from __future__ import annotations

import json
import shlex
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

SEVERITY_RANK: dict[str, int] = {"fatal": 0, "error": 1, "warn": 2}
DEFAULT_MAX_ITEMS_PER_GROUP = 20

# Advisory findings overlap with design-time DRC or represent process/cost heuristics
# rather than delivery-parity export defects. Kept in a secondary lane so we never
# conflict with EasyEDA Pro built-in DRC.
ADVISORY_ROOT_CAUSE_CODES: frozenset[str] = frozenset(
    {
        "DRILL_ANNULAR_RING_VIOLATION",
        "DRILL_TOO_CLOSE_TO_EDGE",
        "STENCIL_AREA_RATIO",
        "BOM_LCSC_FORMAT_INVALID",
        "DUPLICATE_SPEC_MULTI_LCSC",
    }
)


def classify_finding_tier(
    finding: dict[str, Any],
    root_cause_code: str | None = None,
) -> str:
    """Return 'advisory' for DRC/heuristic/cost notes, or 'parity' for delivery-parity defects."""
    rcc = str(root_cause_code or finding.get("root_cause_code") or "").strip()
    if not rcc:
        rcc = classify_finding_root_cause(finding)
    sev = str(finding.get("severity") or "").strip().lower()
    actual_low = str(finding.get("actual") or "").lower()
    if rcc in ADVISORY_ROOT_CAUSE_CODES:
        return "advisory"
    if rcc == "OUTLINE_GEOMETRY_MISMATCH" and sev == "warn" and "arc segment" in actual_low:
        return "advisory"
    if rcc == "CPL_MISSING_COMPONENT" and sev == "warn":
        return "advisory"
    return "parity"

_REMEDIATION_TEMPLATES: dict[str, tuple[str, str, list[str]]] = {
    "ALIGNMENT_SCALE_MISMATCH": (
        "export",
        "Gerber/Excellon output units or scale factor differ from the .eprj3 PCB geometry.",
        [
            "In EasyEDA Pro Export Gerber/Excellon dialog, verify metric units (mm, 1:1 scale, no Mirror/Fit-to-page scaling).",
            "Re-export the full manufacturing archive (Gerber + Excellon) without post-processing scaling.",
            "Re-run jlc-fab-verify to confirm alignment scale_factor is within [0.999, 1.001].",
        ],
    ),
    "ALIGNMENT_RESIDUAL_EXCEEDED": (
        "export",
        "Rigid alignment between fabrication package and .eprj3 PCB exceeded max_residual_mm <= 0.050 mm.",
        [
            "Verify the fabrication package belongs to the exact same PCB revision/board as the .eprj3 project.",
            "Confirm outline/drill origin consistency (avoid mixing packages exported from panelized .epan2 or different board revisions).",
            "Re-export Gerber and Excellon drills together and re-verify alignment.",
        ],
    ),
    "MISSING_COPPER_LAYER": (
        "export",
        "Required copper layer(s) ({layers}) are missing from the Gerber export archive.",
        [
            "Open EasyEDA Pro -> Export -> PCB Fabrication File (Gerber) and ensure all Top, Bottom, and Inner signal/plane layers ({layers}) are checked.",
            "Verify layer count matches Design -> Layer Manager in the .eprj3 PCB.",
            "Re-export Gerber archive and re-run jlc-fab-verify.",
        ],
    ),
    "MISSING_OUTLINE_GERBER": (
        "export",
        "BoardOutline (.GKO) layer is missing or empty in the fabrication package.",
        [
            "Open PCB editor -> confirm closed BoardOutline primitives exist on the BoardOutline layer.",
            "Ensure BoardOutline layer is checked in Export Gerber settings so .GKO is generated.",
            "Re-export Gerber archive and verify .GKO is non-empty.",
        ],
    ),
    "BOARD_CUTOUT_MISMATCH": (
        "pcb",
        "Internal board slot/cutout geometry in .GKO does not match the .eprj3 PCB cutouts.",
        [
            "Inspect BoardOutline cutouts and NPTH slot primitives in EasyEDA Pro PCB editor on layers {layers}.",
            "Re-export Gerber (.GKO) and NPTH drill files without manual outline editing.",
            "Re-verify outline cutout parity with jlc-fab-verify.",
        ],
    ),
    "OUTLINE_GEOMETRY_MISMATCH": (
        "pcb",
        "Exported .GKO outline dimensions, area, perimeter, or arc geometry diverge from .eprj3 PCB outline.",
        [
            "Inspect BoardOutline closure and arc/segment definitions in EasyEDA Pro PCB editor.",
            "Re-export Gerber (.GKO) with high-precision metric coordinates (4:4 or 4:5 mm format).",
            "Re-run jlc-fab-verify to confirm outline dimensions match within 0.050 mm.",
        ],
    ),
    "MISSING_DRILL_FILE": (
        "export",
        "Required PTH or NPTH Excellon drill file is missing from the Gerber/Drill zip.",
        [
            "In EasyEDA Pro Export Gerber/Drill settings, enable separate PTH and NPTH Excellon drill outputs.",
            "Confirm whether NPTH/PTH holes exist in PCB and avoid disabling drill file generation.",
            "Re-export the manufacturing zip and re-verify.",
        ],
    ),
    "PTH_NPTH_CLASS_SWAP": (
        "pcb",
        "Plated vs non-plated hole classification swapped for {designators} during drill export.",
        [
            "Open EasyEDA Pro PCB editor and inspect pad/hole plating property ('Plated: Yes/No') for {designators}.",
            "Re-export Excellon PTH and NPTH drill files cleanly without merging plated and non-plated files.",
            "Re-run jlc-fab-verify to verify PTH/NPTH segregation.",
        ],
    ),
    "MISSING_DRILL_HIT": (
        "export",
        "Expected drill hit(s) for {designators} / nets {net_names} are missing from Excellon drill files.",
        [
            "Verify the pad/via hole diameter is > 0 in EasyEDA Pro PCB for {designators} (nets {net_names}).",
            "Re-export both PTH and NPTH Excellon files ensuring all through-hole drills and slots are included.",
            "Re-run jlc-fab-verify to verify drill count and connectivity.",
        ],
    ),
    "EXTRA_DRILL_HIT": (
        "pcb",
        "Extra unexpected drill hit(s) found in Excellon output not present in .eprj3 PCB truth.",
        [
            "Check for duplicate or orphaned holes/vias in EasyEDA Pro PCB or stale merged Excellon drill files.",
            "Cleanly re-export the Gerber/Excellon package into an empty output directory and re-verify.",
        ],
    ),
    "DRILL_DIAMETER_MISMATCH": (
        "pcb",
        "Excellon finished hole diameter for {designators} diverges from .eprj3 pad/via hole specification.",
        [
            "Check Excellon tool table (T01..Tnn) and pad/via hole diameter properties for {designators} in PCB editor.",
            "Re-export Excellon files using metric mm format matching EasyEDA Pro defaults.",
            "Re-run jlc-fab-verify to confirm drill tolerance <= threshold.",
        ],
    ),
    "DRILL_ANNULAR_RING_VIOLATION": (
        "pcb",
        "Annular ring around drill for {designators} ({net_names}) is below manufacturing tolerance.",
        [
            "Open EasyEDA Pro PCB editor and enlarge pad/via outer copper diameter or reduce hole diameter for {designators}.",
            "Run client DRC after adjusting pad/via geometry, re-export fabrication package, and re-verify.",
        ],
    ),
    "DRILL_SLOT_MISMATCH": (
        "pcb",
        "Slotted hole geometry (G85 slot vs round drill, slot length, or axis angle) mismatches for {designators}.",
        [
            "Inspect slot pad hole shape/length/rotation in EasyEDA Pro PCB for {designators}.",
            "Enable G85 slot drill export in Excellon options and re-export the drill archive.",
            "Re-run jlc-fab-verify.",
        ],
    ),
    "DRILL_POSITION_OFFSET": (
        "pcb",
        "Excellon drill coordinate for {designators} is shifted beyond position tolerance.",
        [
            "Verify drill origin matches Gerber origin (do not use separate drill origin offsets).",
            "Re-export Gerber + Excellon together and re-verify.",
        ],
    ),
    "DRILL_DUPLICATE_HIT": (
        "pcb",
        "Duplicate stacked or overlapping PTH/NPTH drill hits detected at the same coordinate (risk of CNC drill breakage or factory EQ hold).",
        [
            "Inspect the flagged coordinate in EasyEDA Pro PCB editor for stacked duplicate vias/pads or overlapping PTH and NPTH holes.",
            "Remove redundant overlapping holes or separate PTH and NPTH features, then re-export Excellon drill files and re-verify.",
        ],
    ),
    "DRILL_TOO_CLOSE_TO_EDGE": (
        "pcb",
        "Drill hole edge clearance for {designators} is below JLCPCB routing limit (0.25 mm), risking milling breakout or EQ hold.",
        [
            "Move the via/pad inward from the board outline so hole edge-to-outline clearance is >= 0.25 mm (or convert to an intentional castellated half-hole).",
            "Run EasyEDA Pro DRC, re-export Gerber + Excellon, and re-verify.",
        ],
    ),
    "DRILL_OTHER": (
        "pcb",
        "Excellon drill verification mismatch for {designators} on {layers}.",
        [
            "Inspect drill properties for {designators} in EasyEDA Pro PCB editor and re-export Excellon files.",
        ],
    ),
    "MISSING_MASK_LAYER": (
        "export",
        "Solder mask Gerber layer(s) ({layers}) missing from exported archive.",
        [
            "Open EasyEDA Pro Gerber Export settings and enable TopSolderMask (.GTS) and BottomSolderMask (.GBS).",
            "Re-export Gerber archive and re-run jlc-fab-verify.",
        ],
    ),
    "EMPTY_MASK_LAYER": (
        "export",
        "Solder mask Gerber file on {layers} exists in the archive but contains zero mask openings for active pads.",
        [
            "Check EasyEDA Pro Export Gerber settings and pad solder mask expansion rules on {layers}.",
            "Verify solder mask layer primitives were not filtered out or suppressed during export, then re-export and re-verify.",
        ],
    ),
    "PAD_TENTED_NO_MASK_OPENING": (
        "pcb",
        "Copper pad(s) for {designators} on {layers} have no solder mask opening (tented pad causes unsolderable joint).",
        [
            "Inspect solder mask expansion rule / per-pad 'Solder Mask Expansion' on {designators} ({layers}) in PCB editor.",
            "Ensure pads are not accidentally covered by solder mask or omitted in .GTS/.GBS export.",
            "Re-export Gerber archive and re-verify pad-to-mask openings.",
        ],
    ),
    "MASK_BRIDGE_OVER_OPENING": (
        "pcb",
        "Over-sized or merged solder mask opening on {designators} ({layers}) removes solder mask web between adjacent pads.",
        [
            "Reduce solder mask expansion on {designators} ({layers}) in PCB Design Rules -> Solder Mask Expansion.",
            "Verify distinct mask openings remain separated around fine-pitch leads, then re-export and re-verify.",
        ],
    ),
    "MASK_ENCROACHMENT": (
        "pcb",
        "Solder mask opening on {designators} ({layers}) is smaller than copper pad edge, encroaching onto solderable copper.",
        [
            "Set positive Solder Mask Expansion (e.g. +0.05 mm) for {designators} on {layers} in PCB editor.",
            "Re-export Gerber (.GTS/.GBS) and re-run jlc-fab-verify.",
        ],
    ),
    "MASK_OFFSET": (
        "pcb",
        "Solder mask aperture center for {designators} ({layers}) is misaligned from the copper pad.",
        [
            "Inspect footprint pad & custom mask graphics for {designators} on {layers} in PCB/Footprint editor.",
            "Re-export Gerber archive and re-verify.",
        ],
    ),
    "PAD_MASK_OTHER": (
        "pcb",
        "Solder mask verification mismatch for {designators} on {layers}.",
        [
            "Inspect solder mask layers ({layers}) and pad mask rules for {designators} in EasyEDA Pro.",
        ],
    ),
    "MISSING_STENCIL_LAYER": (
        "export",
        "Paste mask Gerber layer(s) ({layers}) missing from exported archive.",
        [
            "In EasyEDA Pro Gerber Export settings, enable TopPasteMask (.GTP) and BottomPasteMask (.GBP) whenever SMD pads exist.",
            "Re-export fabrication archive and re-verify.",
        ],
    ),
    "EMPTY_STENCIL_LAYER": (
        "export",
        "Paste mask Gerber file on {layers} exists in the archive but contains zero stencil apertures for paste-enabled SMD pads.",
        [
            "Check EasyEDA Pro Export Gerber settings and SMD paste mask expansion rules on {layers}.",
            "Re-export Gerber paste files (.GTP/.GBP) cleanly and re-run jlc-fab-verify.",
        ],
    ),
    "MISSING_STENCIL_OPENING": (
        "pcb",
        "SMD pad(s) for {designators} on {layers} are missing stencil paste openings in .GTP/.GBP.",
        [
            "Inspect footprint paste mask setting ('Solder Paste Expansion' / Paste layer enabled) for {designators} on {layers}.",
            "Verify .GTP/.GBP paste layers are included in Gerber export and re-run jlc-fab-verify.",
        ],
    ),
    "UNEXPECTED_STENCIL_OPENING": (
        "pcb",
        "Unexpected stencil paste aperture(s) exported for {designators} ({layers}) where paste mask is disabled in PCB design.",
        [
            "Inspect paste mask enablement and Layer 7/8 custom paste shapes for {designators} on {layers} in EasyEDA Pro.",
            "Re-export Gerber paste files (.GTP/.GBP) and re-verify.",
        ],
    ),
    "STENCIL_OVERHANG": (
        "pcb",
        "Stencil paste aperture for {designators} ({layers}) overhangs outside copper pad bounds, risking solder balling/bridging.",
        [
            "Reduce Paste Mask Expansion (typically <= 0 mm or slight negative shrink) for {designators} on {layers}.",
            "Re-export Gerber paste files (.GTP/.GBP) and re-verify.",
        ],
    ),
    "STENCIL_OFFSET": (
        "pcb",
        "Stencil paste aperture center for {designators} ({layers}) is offset from copper pad center.",
        [
            "Inspect custom paste aperture shapes/offsets in the footprint for {designators} on {layers}.",
            "Re-export Gerber paste files and re-verify.",
        ],
    ),
    "STENCIL_AREA_RATIO": (
        "pcb",
        "Stencil-to-pad area ratio for {designators} ({layers}) is outside acceptable SMT paste window.",
        [
            "Adjust Paste Mask Expansion or window-pane segmentation for {designators} on {layers} so paste/pad ratio is balanced.",
            "Re-export Gerber (.GTP/.GBP) and re-verify.",
        ],
    ),
    "STENCIL_OTHER": (
        "pcb",
        "Stencil paste verification mismatch for {designators} on {layers}.",
        [
            "Inspect paste mask settings for {designators} on {layers} in EasyEDA Pro PCB editor and re-export.",
        ],
    ),
    "CPL_DUPLICATE_ROW": (
        "export",
        "Duplicate pick-and-place CPL row(s) detected for {designators}.",
        [
            "Check component designator uniqueness in schematic/PCB for {designators} (Tools -> Designator Check).",
            "Re-export CPL / PickAndPlace CSV cleanly without appending to an existing file and re-verify.",
        ],
    ),
    "CPL_SIDE_MISMATCH": (
        "pcb",
        "CPL placement side (Top/Bottom) for {designators} disagrees with PCB component placement.",
        [
            "Verify PCB placement layer (Top vs Bottom) for {designators} in EasyEDA Pro.",
            "Ensure Bottom-side mirror options in CPL export match JLCPCB SMT format, then re-export and re-verify.",
        ],
    ),
    "CPL_POSITION_OFFSET": (
        "pcb",
        "CPL Mid X/Y pick coordinate for {designators} on {layers} diverges from .eprj3 footprint origin.",
        [
            "Check component body center vs pin-1 origin in footprint and config/jlc_cpl_rotation_offsets.yaml for {designators}.",
            "Re-export PickAndPlace CSV cleanly without manual coordinate edits and re-verify.",
        ],
    ),
    "CPL_ROTATION_MISMATCH": (
        "export",
        "CPL placement rotation angle for {designators} on {layers} diverges from .eprj3 PCB rotation (+ SMT offset).",
        [
            "Inspect rotation of {designators} on {layers} in EasyEDA Pro PCB and verify JLCPCB SMT CPL export rotation conventions.",
            "If manually edited or rotated in PickAndPlace CSV, re-export PickAndPlace directly from EasyEDA Pro.",
            "Re-run jlc-fab-verify to confirm rotation matches within threshold.",
        ],
    ),
    "CPL_OTHER": (
        "export",
        "Pick-and-place CPL verification mismatch for {designators} on {layers}.",
        [
            "Inspect {designators} in EasyEDA Pro PCB and re-export CPL / PickAndPlace CSV.",
        ],
    ),
    "DNP_VARIANT_LEAK_CPL": (
        "export",
        "Active assembly variant '{variant}' marks {designators} as DNP (not fitted), yet CPL still includes them.",
        [
            "Switch EasyEDA Pro active assembly variant to '{variant}' (or check schematic .evar settings) before exporting.",
            "Re-export PickAndPlace CPL with variant '{variant}' active so {designators} are omitted from SMT placement.",
            "Re-run jlc-fab-verify with --variant {variant}.",
        ],
    ),
    "DNP_VARIANT_LEAK_BOM": (
        "export",
        "Active assembly variant '{variant}' marks {designators} as DNP (Add into BOM = No), yet BOM still includes them.",
        [
            "Switch EasyEDA Pro active assembly variant to '{variant}' in schematic/project before exporting BOM.",
            "Re-export BOM (.xlsx/.csv) ensuring DNP parts {designators} are excluded.",
            "Re-run jlc-fab-verify with --variant {variant}.",
        ],
    ),
    "BOM_MISSING_COMPONENT": (
        "schematic",
        "Fitted component(s) {designators} (variant '{variant}') are missing from the exported BOM.",
        [
            "Open EasyEDA Pro Schematic for {designators} and verify 'Add into BOM = Yes' and valid Supplier Part / LCSC Part #.",
            "Re-export BOM (.xlsx/.csv) with active variant '{variant}' and ensure no rows were manually deleted.",
            "Re-run jlc-fab-verify to confirm BOM completeness.",
        ],
    ),
    "CPL_MISSING_COMPONENT": (
        "pcb",
        "Fitted component(s) {designators} (variant '{variant}') are missing from the exported PickAndPlace CPL.",
        [
            "Verify 'Convert to PCB = Yes' and placement attributes for {designators} under variant '{variant}'.",
            "Re-export PickAndPlace CPL from EasyEDA Pro PCB editor and re-run jlc-fab-verify.",
        ],
    ),
    "BOM_LCSC_MISMATCH": (
        "schematic",
        "BOM LCSC/Supplier Part code for {designators} is empty or differs from schematic/device truth.",
        [
            "Assign or synchronize LCSC Part Number (e.g. Cxxxxx) on {designators} in EasyEDA Pro Schematic / Device Manager.",
            "Re-export BOM (.xlsx/.csv) and re-run jlc-fab-verify.",
        ],
    ),
    "BOM_LCSC_FORMAT_INVALID": (
        "schematic",
        "BOM LCSC/Supplier Part code for {designators} does not match JLCPCB C-number format (C followed by >=4 digits).",
        [
            "Open EasyEDA Pro Schematic / Device Manager and correct the Supplier Part / LCSC Part # for {designators} (example: C25804).",
            "Re-export BOM (.xlsx/.csv) and re-run jlc-fab-verify.",
        ],
    ),
    "BOM_SAME_LCSC_CONFLICT": (
        "schematic",
        "The same LCSC Part # was mistakenly assigned to components ({designators}) with conflicting category, package, or passive value.",
        [
            "Inspect {designators} in EasyEDA Pro Schematic / Device Manager and check which component copied the wrong Supplier Part (LCSC Cxxxx).",
            "Bind the matching LCSC Part # for each distinct value/package, re-export BOM, and re-verify.",
        ],
    ),
    "BOM_QUANTITY_MISMATCH": (
        "export",
        "BOM row Quantity disagrees with the number of designators listed on the same row for {designators}.",
        [
            "Inspect the BOM row covering {designators} for manual edits or stale grouped counts.",
            "Re-export BOM directly from EasyEDA Pro with active variant '{variant}' and re-run jlc-fab-verify.",
        ],
    ),
    "BOM_DUPLICATE_ROW": (
        "export",
        "Duplicate BOM entries detected for designator(s) {designators}.",
        [
            "Check schematic annotation for duplicate designators ({designators}) via Tools -> Annotation / DRC.",
            "Re-export BOM and re-run jlc-fab-verify.",
        ],
    ),
    "BOM_CPL_EXTRA_COMPONENT": (
        "export",
        "BOM or CPL contains extra designator(s) {designators} absent from active fitted truth (variant '{variant}').",
        [
            "Check whether BOM/CPL was exported from a different schematic revision or assembly variant than '{variant}'.",
            "Re-export BOM and CPL together from the matching .eprj3 revision and re-verify.",
        ],
    ),
    "BOM_CPL_OTHER": (
        "schematic",
        "BOM/CPL consistency mismatch for {designators} under variant '{variant}'.",
        [
            "Reconcile BOM and CPL exports against schematic assembly variant '{variant}' in EasyEDA Pro.",
        ],
    ),
    "COPPER_NET_OPEN": (
        "pcb",
        "Copper/PTH 1-bit raster connectivity split net(s) {net_names} into disconnected islands (near {designators} on {layers}).",
        [
            "Open EasyEDA Pro PCB editor and inspect copper routing, thermal spokes, via holes, and plane connections for net(s) {net_names} near {designators}.",
            "Run EasyEDA Pro Design -> Check DRC (ratlines / unrouted nets) and complete missing traces or vias.",
            "Rebuild copper pour (Shift+B) if negative/positive planes are used, re-export Gerber + Drill zip, and re-verify.",
        ],
    ),
    "COPPER_NET_SHORT": (
        "pcb",
        "Unintended copper bridge or plane clearance violation shorts net(s) {net_names} on {layers}.",
        [
            "Open EasyEDA Pro PCB editor at the flagged coordinates on {layers} and inspect traces/pours between nets {net_names}.",
            "Remove the accidental copper bridge or fix clearance rule, rebuild copper pours, and run DRC.",
            "Re-export Gerber + Drill zip and re-run jlc-fab-verify to confirm zero net_short findings.",
        ],
    ),
}


def classify_finding_root_cause(finding: dict[str, Any]) -> str:
    """Classify any Schema v1.0 verify_findings item into a deterministic root-cause code."""
    check_type = str(finding.get("check_type") or "").strip()
    actual = str(finding.get("actual") or "")
    actual_low = actual.lower()
    delta_unit = finding.get("delta_unit")

    if check_type == "alignment":
        if "scale_factor" in actual and delta_unit == "percent":
            return "ALIGNMENT_SCALE_MISMATCH"
        return "ALIGNMENT_RESIDUAL_EXCEEDED"

    if check_type == "outline_layers":
        if "copper layers" in actual or "top_copper=" in actual:
            return "MISSING_COPPER_LAYER"
        if "missing or incomplete outline" in actual_low:
            return "MISSING_OUTLINE_GERBER"
        if "cutout" in actual_low:
            return "BOARD_CUTOUT_MISMATCH"
        return "OUTLINE_GEOMETRY_MISMATCH"

    if check_type == "drill":
        if "missing pth excellon" in actual_low or "missing npth excellon" in actual_low:
            return "MISSING_DRILL_FILE"
        if "exported as npth" in actual_low or "exported as pth" in actual_low:
            return "PTH_NPTH_CLASS_SWAP"
        if "missing pth drill hit" in actual_low or "missing npth drill hit" in actual_low:
            return "MISSING_DRILL_HIT"
        if "extra unexpected" in actual_low:
            return "EXTRA_DRILL_HIT"
        if "excellon hole diameter" in actual_low:
            return "DRILL_DIAMETER_MISMATCH"
        if "annular ring" in actual_low:
            return "DRILL_ANNULAR_RING_VIOLATION"
        if "g85 slot" in actual_low or "round drill hole" in actual_low:
            return "DRILL_SLOT_MISMATCH"
        if "excellon center" in actual_low:
            return "DRILL_POSITION_OFFSET"
        if "duplicate stacked" in actual_low or "overlapping pth and npth" in actual_low:
            return "DRILL_DUPLICATE_HIT"
        if "from board outline" in actual_low:
            return "DRILL_TOO_CLOSE_TO_EDGE"
        return "DRILL_OTHER"

    if check_type == "pad_mask":
        if "empty solder mask gerber" in actual_low:
            return "EMPTY_MASK_LAYER"
        if "missing solder mask gerber" in actual_low:
            return "MISSING_MASK_LAYER"
        if "completely covers pad" in actual_low:
            return "PAD_TENTED_NO_MASK_OPENING"
        if "bridges to" in actual_low:
            return "MASK_BRIDGE_OVER_OPENING"
        if "encroaches on copper pad" in actual_low:
            return "MASK_ENCROACHMENT"
        if "mask opening center" in actual_low:
            return "MASK_OFFSET"
        return "PAD_MASK_OTHER"

    if check_type == "stencil":
        if "empty stencil paste gerber" in actual_low:
            return "EMPTY_STENCIL_LAYER"
        if "missing stencil paste gerber" in actual_low:
            return "MISSING_STENCIL_LAYER"
        if "missing stencil paste opening" in actual_low:
            return "MISSING_STENCIL_OPENING"
        if "unexpected stencil paste opening" in actual_low:
            return "UNEXPECTED_STENCIL_OPENING"
        if "overhangs" in actual_low:
            return "STENCIL_OVERHANG"
        if "stencil center" in actual_low:
            return "STENCIL_OFFSET"
        if "stencil/pad area ratio" in actual_low:
            return "STENCIL_AREA_RATIO"
        return "STENCIL_OTHER"

    if check_type == "cpl":
        if "duplicate cpl rows" in actual_low:
            return "CPL_DUPLICATE_ROW"
        if "mirrored/wrong side" in actual_low or "cpl side=" in actual_low:
            return "CPL_SIDE_MISMATCH"
        if "cpl mid position" in actual_low:
            return "CPL_POSITION_OFFSET"
        if "rotation" in actual_low or delta_unit == "deg":
            return "CPL_ROTATION_MISMATCH"
        return "CPL_OTHER"

    if check_type == "bom_cpl":
        if "dnp component" in actual_low and "in cpl" in actual_low:
            return "DNP_VARIANT_LEAK_CPL"
        if "dnp component" in actual_low and "in bom" in actual_low:
            return "DNP_VARIANT_LEAK_BOM"
        if "missing from bom" in actual_low:
            return "BOM_MISSING_COMPONENT"
        if "missing from cpl" in actual_low:
            return "CPL_MISSING_COMPONENT"
        if "same lcsc code" in actual_low:
            return "BOM_SAME_LCSC_CONFLICT"
        if "malformed bom lcsc" in actual_low:
            return "BOM_LCSC_FORMAT_INVALID"
        if "bom row quantity=" in actual_low:
            return "BOM_QUANTITY_MISMATCH"
        if "lcsc code" in actual_low:
            return "BOM_LCSC_MISMATCH"
        if "duplicate bom rows" in actual_low:
            return "BOM_DUPLICATE_ROW"
        if "extra designator" in actual_low:
            return "BOM_CPL_EXTRA_COMPONENT"
        return "BOM_CPL_OTHER"

    if check_type == "net_open":
        return "COPPER_NET_OPEN"

    if check_type == "net_short":
        return "COPPER_NET_SHORT"

    return f"UNKNOWN_{check_type.upper() or 'CHECK'}"


def build_remediation_playbook(
    root_cause_code: str,
    *,
    variant: str,
    designators: list[str],
    net_names: list[str],
    layers: list[str],
) -> tuple[str, list[str], str]:
    """Return (likely_cause, remediation_steps, easyeda_editor) for a root-cause group."""
    des_txt = ", ".join(designators[:8]) + (" ..." if len(designators) > 8 else "") if designators else "(unreferenced)"
    net_txt = ", ".join(net_names[:8]) + (" ..." if len(net_names) > 8 else "") if net_names else "(unreferenced)"
    layer_txt = ", ".join(layers) if layers else "multi"

    template = _REMEDIATION_TEMPLATES.get(root_cause_code)
    if template is None:
        return (
            f"Verification discrepancy ({root_cause_code}) affecting {des_txt} / nets {net_txt} on {layer_txt}.",
            [
                f"Inspect {des_txt} and nets {net_txt} in EasyEDA Pro ({layer_txt}).",
                "Re-export the fabrication package and re-run jlc-fab-verify.",
            ],
            "pcb",
        )

    editor, cause_fmt, steps_fmt = template
    ctx = {
        "variant": variant,
        "designators": des_txt,
        "net_names": net_txt,
        "layers": layer_txt,
    }
    likely_cause = cause_fmt.format(**ctx)
    steps = [s.format(**ctx) for s in steps_fmt]
    return likely_cause, steps, editor


def _build_reverify_command(
    *,
    project_path: Path | None,
    truth_path: Path | None,
    package_path: Path | None,
    out_dir: Path | None,
    variant: str,
    strict: bool,
) -> str:
    pkg_arg = str(package_path) if package_path is not None else "<fab_package.zip>"
    out_arg = str(out_dir) if out_dir is not None else "<out_dir>"
    if project_path is None and truth_path is not None:
        source_flags = ["--truth", str(truth_path)]
    else:
        proj_arg = str(project_path) if project_path is not None else "<project_dir>"
        source_flags = ["--project", proj_arg]
    parts = [
        "jlc-verify",
        *source_flags,
        "--package",
        pkg_arg,
        "--variant",
        variant,
        "--out",
        out_arg,
        "--report-format",
        "agent",
        "--overlay-format",
        "none",
        "--stdout",
    ]
    if strict:
        parts.append("--strict")
    return " ".join(shlex.quote(p) for p in parts)


def build_agent_report(
    design_truth: dict[str, Any],
    fab_index: dict[str, Any],
    verify_findings: dict[str, Any],
    *,
    out_dir: Path | None = None,
    project_path: Path | None = None,
    truth_path: Path | None = None,
    package_path: Path | None = None,
    strict: bool = False,
    max_items_per_group: int = DEFAULT_MAX_ITEMS_PER_GROUP,
) -> dict[str, Any]:
    """Convert raw verification outputs into a compact, grouped LLM diagnostic payload."""
    summary = verify_findings["summary"]
    raw_counts = summary["counts_by_severity"]
    findings = verify_findings.get("findings") or []
    align = fab_index["alignment"]
    variant = str(verify_findings["variant"])
    verdict = "PASS" if summary["status"] == "pass" else "FAIL"
    exit_code_hint = 4 if not align["passed"] else (0 if verdict == "PASS" else 1)

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in findings:
        rcc = classify_finding_root_cause(item)
        ctype = str(item["check_type"])
        grouped[(rcc, ctype)].append(item)

    sorted_groups = sorted(
        grouped.items(),
        key=lambda kv: (
            min(SEVERITY_RANK.get(str(it["severity"]), 9) for it in kv[1]),
            -len(kv[1]),
            kv[0][0],
            kv[0][1],
        ),
    )

    root_cause_groups: list[dict[str, Any]] = []
    limit = max(1, int(max_items_per_group))
    for idx, ((rcc, ctype), items) in enumerate(sorted_groups, start=1):
        top_sev = min(
            (str(it["severity"]) for it in items),
            key=lambda s: SEVERITY_RANK.get(s, 9),
        )
        designators = sorted({str(d) for it in items for d in (it.get("designators") or []) if d})
        net_names = sorted({str(n) for it in items for n in (it.get("net_names") or []) if n})
        layers = sorted({str(it["layer"]) for it in items if it.get("layer")})
        finding_ids = [str(it["finding_id"]) for it in items]

        affected_locations: list[dict[str, Any]] = []
        for it in items[:limit]:
            loc = it["location_mm"]
            affected_locations.append(
                {
                    "finding_id": str(it["finding_id"]),
                    "x": float(loc["x"]),
                    "y": float(loc["y"]),
                    "layer": str(it["layer"]) if it.get("layer") is not None else None,
                    "designators": list(it.get("designators") or []),
                    "net_names": list(it.get("net_names") or []),
                    "expected": str(it["expected"]),
                    "actual": str(it["actual"]),
                    "delta": it.get("delta"),
                    "delta_unit": it.get("delta_unit"),
                    "evidence_crop": it.get("evidence_crop_path"),
                }
            )

        likely_cause, steps, editor = build_remediation_playbook(
            rcc,
            variant=variant,
            designators=designators,
            net_names=net_names,
            layers=layers,
        )
        first_loc = items[0]["location_mm"]
        root_cause_groups.append(
            {
                "group_id": f"RCG-{idx:02d}",
                "root_cause_code": rcc,
                "severity": top_sev,
                "check_type": ctype,
                "count": len(items),
                "finding_ids": finding_ids,
                "designators": designators,
                "net_names": net_names,
                "layers": layers,
                "affected_locations_mm": affected_locations,
                "truncated_count": max(0, len(items) - limit),
                "likely_cause": likely_cause,
                "remediation_steps": steps,
                "easyeda_pro_target": {
                    "editor": editor,
                    "search_designators": designators[:20],
                    "search_nets": net_names[:20],
                    "zoom_mm": [float(first_loc["x"]), float(first_loc["y"])],
                },
            }
        )

    counts = {
        "fatal": int(raw_counts["fatal"]),
        "error": int(raw_counts["error"]),
        "warn": int(raw_counts["warn"]),
        "total": int(len(findings)),
    }

    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "report_type": "jlc_fab_verify_agent_report",
        "tool_version": str(verify_findings["tool_version"]),
        "verdict": verdict,
        "exit_code_hint": exit_code_hint,
        "board": {
            "project_id": str(design_truth["meta"]["project_id"]),
            "variant": variant,
            "layer_count": int(verify_findings["layer_count"]),
            "truth_mode": str(verify_findings["truth_mode"]),
            "alignment_passed": bool(align["passed"]),
            "max_residual_mm": float(align["max_residual_mm"]),
            "scale_factor": float(align["scale_factor"]),
        },
        "counts": counts,
        "runtime_ms": float(summary["runtime_ms"]),
        "peak_memory_mb": float(summary["peak_memory_mb"]),
        "degraded_checks": [
            {
                "check_name": str(dc["check_name"]),
                "reason": str(dc["reason"]),
            }
            for dc in (summary.get("degraded_checks") or [])
        ],
        "limitations": list(verify_findings.get("limitations") or []),
        "root_cause_groups": root_cause_groups,
        "reverify_command": _build_reverify_command(
            project_path=project_path,
            truth_path=truth_path,
            package_path=package_path,
            out_dir=out_dir,
            variant=variant,
            strict=strict,
        ),
        "artifacts": {
            "out_dir": str(out_dir) if out_dir is not None else None,
            "agent_report_json": "agent_report.json",
            "agent_summary_md": "agent_summary.md",
        },
        "token_budget_stats": {
            "finding_count": len(findings),
            "group_count": len(root_cause_groups),
            "approx_chars": 0,
            "approx_tokens": 1,
        },
    }

    # Stabilize self-referential byte/token length estimate in <= 2 passes.
    for _ in range(2):
        serialized_len = len(json.dumps(payload, ensure_ascii=False))
        payload["token_budget_stats"] = {
            "finding_count": len(findings),
            "group_count": len(root_cause_groups),
            "approx_chars": serialized_len,
            "approx_tokens": max(1, (serialized_len + 3) // 4),
        }

    return payload


def render_agent_markdown(agent_report: dict[str, Any]) -> str:
    """Render concise LLM-ready diagnostic summary Markdown from agent_report JSON."""
    board = agent_report["board"]
    counts = agent_report["counts"]
    stats = agent_report["token_budget_stats"]

    lines = [
        f"# jlc-fab-verify Agent Diagnostic Summary — `{agent_report['verdict']}`",
        "",
        f"- **Project**: `{board['project_id']}` | **Variant**: `{board['variant']}` | **Layers**: `{board['layer_count']}`",
        (
            f"- **Counts**: `fatal={counts['fatal']}`, `error={counts['error']}`, "
            f"`warn={counts['warn']}`, `total={counts['total']}` (groups: `{stats['group_count']}`)"
        ),
        (
            f"- **Alignment**: `passed={board['alignment_passed']}`, "
            f"`max_residual_mm={board['max_residual_mm']}`, `scale_factor={board['scale_factor']}`"
        ),
        f"- **Performance**: `{agent_report['runtime_ms']} ms`, `{agent_report['peak_memory_mb']} MB`, ~`{stats['approx_tokens']}` tokens",
        "",
    ]

    if agent_report["degraded_checks"]:
        lines.append("## Degraded Checks")
        lines.append("")
        for dc in agent_report["degraded_checks"]:
            lines.append(f"- `{dc['check_name']}`: {dc['reason']}")
        lines.append("")

    groups = agent_report["root_cause_groups"]
    parity_groups = []
    advisory_groups = []
    for grp in groups:
        sample_loc = (grp.get("affected_locations_mm") or [{}])[0]
        probe = {
            "root_cause_code": grp.get("root_cause_code"),
            "check_type": grp.get("check_type"),
            "severity": grp.get("severity"),
            "actual": sample_loc.get("actual") or "",
        }
        if classify_finding_tier(probe, str(grp.get("root_cause_code") or "")) == "advisory":
            advisory_groups.append(grp)
        else:
            parity_groups.append(grp)

    def _emit_group_lines(target_groups: list[dict[str, Any]]) -> None:
        for grp in target_groups:
            des = ", ".join(grp["designators"]) or "-"
            nets = ", ".join(grp["net_names"]) or "-"
            layers = ", ".join(grp["layers"]) or "-"
            lines.append(
                f"### {grp['group_id']}: `{grp['root_cause_code']}` "
                f"(`{grp['severity']}`, `{grp['check_type']}`, count={grp['count']})"
            )
            lines.append(f"- **Designators**: {des}")
            lines.append(f"- **Nets**: {nets}")
            lines.append(f"- **Layers**: {layers}")
            lines.append(f"- **Likely Cause**: {grp['likely_cause']}")
            lines.append("- **Affected Locations (mm)**:")
            for loc in grp["affected_locations_mm"]:
                loc_refs = ", ".join(loc["designators"]) or ", ".join(loc["net_names"]) or "-"
                lines.append(
                    f"  - `{loc['finding_id']}` ({loc['x']}, {loc['y']}) [{loc_refs}]: {loc['actual']}"
                )
            if grp["truncated_count"] > 0:
                lines.append(f"  - ... `{grp['truncated_count']}` additional location(s) truncated.")
            lines.append("- **Remediation Steps**:")
            for step_idx, step in enumerate(grp["remediation_steps"], start=1):
                lines.append(f"  {step_idx}. {step}")
            lines.append("")

    lines.append("## Root-Cause Groups — Delivery Parity (Zero DRC Conflict)")
    lines.append("")
    if not parity_groups:
        lines.append("All active delivery-parity checks passed with 0 discrepancies. Manufacturing package matches `.eprj3` design truth.")
        lines.append("")
    else:
        _emit_group_lines(parity_groups)

    if advisory_groups:
        lines.append("## Advisory Notes — Process / DRC / Pre-Order Reference (Non-Blocking)")
        lines.append("")
        _emit_group_lines(advisory_groups)

    lines.extend(
        [
            "## Re-Verify Command",
            "",
            "```bash",
            agent_report["reverify_command"],
            "```",
            "",
        ]
    )
    return "\n".join(lines)


Fingerprint = tuple[str, str, str, tuple[str, ...], tuple[str, ...]]


def _group_fingerprints(agent_report: dict[str, Any]) -> Counter[Fingerprint]:
    counts: Counter[Fingerprint] = Counter()
    for grp in agent_report.get("root_cause_groups") or []:
        rcc = str(grp["root_cause_code"])
        ctype = str(grp["check_type"])
        for loc in grp.get("affected_locations_mm") or []:
            key: Fingerprint = (
                rcc,
                ctype,
                str(loc.get("layer") or ""),
                tuple(sorted(str(d) for d in (loc.get("designators") or []))),
                tuple(sorted(str(n) for n in (loc.get("net_names") or []))),
            )
            counts[key] += 1
        truncated = int(grp.get("truncated_count") or 0)
        if truncated > 0:
            layers = [str(l) for l in (grp.get("layers") or [])]
            layer_tok = layers[0] if len(layers) == 1 else ("multi" if layers else "")
            trunc_key: Fingerprint = (
                rcc,
                ctype,
                layer_tok,
                tuple(sorted(str(d) for d in (grp.get("designators") or []))),
                tuple(sorted(str(n) for n in (grp.get("net_names") or []))),
            )
            counts[trunc_key] += truncated
    return counts


def _counter_to_items(counter: Counter[Fingerprint]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for key in sorted(counter.keys()):
        rcc, ctype, layer, designators, net_names = key
        items.append(
            {
                "root_cause_code": rcc,
                "check_type": ctype,
                "layer": layer or None,
                "designators": list(designators),
                "net_names": list(net_names),
                "count": int(counter[key]),
            }
        )
    return items


def compare_agent_reports(
    before_report: dict[str, Any],
    after_report: dict[str, Any],
    *,
    before_truth: dict[str, Any] | None = None,
    after_truth: dict[str, Any] | None = None,
    before_cost_tips: dict[str, Any] | None = None,
    after_cost_tips: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare before/after agent_report.json payloads with anti-cheat baseline drift checks."""
    before_fp = _group_fingerprints(before_report)
    after_fp = _group_fingerprints(after_report)

    resolved_fp = before_fp - after_fp
    remaining_fp = before_fp & after_fp
    regression_fp = after_fp - before_fp

    resolved_count = sum(resolved_fp.values())
    remaining_count = sum(remaining_fp.values())
    new_regression_count = sum(regression_fp.values())

    before_verdict = str(before_report["verdict"])
    after_verdict = str(after_report["verdict"])

    drift_reasons: list[str] = []
    b_board = before_report.get("board") if isinstance(before_report.get("board"), dict) else {}
    a_board = after_report.get("board") if isinstance(after_report.get("board"), dict) else {}
    b_pid = str(b_board.get("project_id") or "")
    a_pid = str(a_board.get("project_id") or "")
    if b_pid and a_pid and b_pid != a_pid:
        drift_reasons.append(f"project_id changed: '{b_pid}' -> '{a_pid}'")
    b_var = str(b_board.get("variant") or "")
    a_var = str(a_board.get("variant") or "")
    if b_var and a_var and b_var != a_var:
        drift_reasons.append(f"variant changed: '{b_var}' -> '{a_var}'")
    b_layers = b_board.get("layer_count")
    a_layers = a_board.get("layer_count")
    if isinstance(b_layers, int) and isinstance(a_layers, int) and b_layers != a_layers:
        drift_reasons.append(f"layer_count changed: {b_layers}L -> {a_layers}L")

    b_degraded = {
        str(dc.get("check_name") or "").strip()
        for dc in (before_report.get("degraded_checks") or [])
        if isinstance(dc, dict) and dc.get("check_name")
    }
    a_degraded = {
        str(dc.get("check_name") or "").strip()
        for dc in (after_report.get("degraded_checks") or [])
        if isinstance(dc, dict) and dc.get("check_name")
    }
    newly_skipped = sorted(a_degraded - b_degraded)
    if newly_skipped:
        drift_reasons.append(f"newly degraded/skipped check(s) in after run: {', '.join(newly_skipped)}")

    if isinstance(before_truth, dict) and isinstance(after_truth, dict):
        b_comps = [c for c in (before_truth.get("components") or []) if isinstance(c, dict)]
        a_comps = [c for c in (after_truth.get("components") or []) if isinstance(c, dict)]
        b_fitted = sum(1 for c in b_comps if str(c.get("bom_status") or "") == "in_bom")
        a_fitted = sum(1 for c in a_comps if str(c.get("bom_status") or "") == "in_bom")
        if b_comps and len(a_comps) < len(b_comps):
            drift_reasons.append(f"component_count decreased: {len(b_comps)} -> {len(a_comps)}")
        elif b_fitted and a_fitted < b_fitted:
            drift_reasons.append(f"fitted component count decreased: {b_fitted} -> {a_fitted}")
    elif isinstance(before_cost_tips, dict) and isinstance(after_cost_tips, dict):
        b_cnt = before_cost_tips.get("component_count")
        a_cnt = after_cost_tips.get("component_count")
        b_fit = before_cost_tips.get("fitted_component_count")
        a_fit = after_cost_tips.get("fitted_component_count")
        if isinstance(b_cnt, int) and isinstance(a_cnt, int) and b_cnt > 0 and a_cnt < b_cnt:
            drift_reasons.append(f"component_count decreased: {b_cnt} -> {a_cnt}")
        elif isinstance(b_fit, int) and isinstance(a_fit, int) and b_fit > 0 and a_fit < b_fit:
            drift_reasons.append(f"fitted component count decreased: {b_fit} -> {a_fit}")

    baseline_drift_detected = bool(drift_reasons)

    if before_verdict == "PASS" and after_verdict == "PASS" and new_regression_count == 0:
        closed_loop_status = "BASELINE_DRIFT" if baseline_drift_detected else "STILL_PASSING"
    elif before_verdict == "FAIL" and after_verdict == "PASS" and new_regression_count == 0:
        closed_loop_status = "BASELINE_DRIFT" if baseline_drift_detected else "RESOLVED"
    elif new_regression_count > 0 or (before_verdict == "PASS" and after_verdict == "FAIL"):
        closed_loop_status = "REGRESSED"
    elif resolved_count > 0 and new_regression_count == 0 and after_verdict == "FAIL":
        closed_loop_status = "IMPROVED"
    else:
        closed_loop_status = "UNCHANGED"

    return {
        "schema_version": "1.0",
        "before_verdict": before_verdict,
        "after_verdict": after_verdict,
        "before_counts": dict(before_report["counts"]),
        "after_counts": dict(after_report["counts"]),
        "resolved_count": int(resolved_count),
        "remaining_count": int(remaining_count),
        "new_regression_count": int(new_regression_count),
        "resolved_items": _counter_to_items(resolved_fp),
        "remaining_items": _counter_to_items(remaining_fp),
        "new_regressions": _counter_to_items(regression_fp),
        "baseline_drift_detected": baseline_drift_detected,
        "baseline_drift_reasons": drift_reasons,
        "closed_loop_status": closed_loop_status,
    }
