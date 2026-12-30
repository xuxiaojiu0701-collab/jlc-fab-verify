"""BOM / CPL / .evar DNP three-way reconciliation check (Phase 2)."""

from __future__ import annotations

from collections import Counter, defaultdict
import re
from typing import Any

from ..aligner import transform_point
from ..cost_optimizer import normalize_component_value, normalize_package_key
from ._common import make_finding, resolve_fab_context

LCSC_CODE_RE = re.compile(r"^C\d{4,}$", re.IGNORECASE)
_STD_SMD_PKGS = {"0201", "0402", "0603", "0805", "1206", "1210", "2010", "2512"}
_PASSIVE_CAP_NORM_RE = re.compile(r"^\d+(?:\.\d+)?(?:pF|nF|uF)$")
_PASSIVE_RES_NORM_RE = re.compile(r"^\d+(?:\.\d+)?(?:R|k|M)$")


def run_check(design_truth: dict[str, Any], fab_data: Any) -> list[dict[str, Any]]:
    """Reconcile variant-aware .eprj3 components, expanded BOM, and CPL."""
    parsed_fab, fab_index, alignment, _thresholds = resolve_fab_context(fab_data)
    files = fab_index.get("files", {})
    findings: list[dict[str, Any]] = []

    has_bom = (files.get("bom_file") is not None) or bool(parsed_fab.bom_rows)
    has_cpl = (files.get("cpl_file") is not None) or bool(parsed_fab.cpl_rows)
    if not has_bom and not has_cpl:
        return []

    pads_by_comp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pad in design_truth.get("pads", []):
        if pad.get("component_key"):
            pads_by_comp[str(pad["component_key"])].append(pad)

    truth_by_des: dict[str, dict[str, Any]] = {}
    smd_designators: set[str] = set()
    in_bom_des: set[str] = set()
    dnp_des: set[str] = set()

    for comp in design_truth.get("components", []):
        des = str(comp["designator"])
        truth_by_des[des] = comp
        status = str(comp.get("bom_status") or "unknown")
        if status == "in_bom":
            in_bom_des.add(des)
        elif status == "dnp":
            dnp_des.add(des)

        cpads = pads_by_comp.get(str(comp["component_key"]), [])
        if cpads and any(float(p.get("hole_diameter_mm") or 0.0) == 0.0 for p in cpads):
            smd_designators.add(des)

    bom_des_counts = Counter(r.designator for r in parsed_fab.bom_rows)
    bom_by_des = {}
    for row in parsed_fab.bom_rows:
        if row.designator not in bom_by_des:
            bom_by_des[row.designator] = row
    cpl_by_des = {r.designator: r for r in parsed_fab.cpl_rows}

    outline_pts = design_truth.get("board_outline_mm") or [[0.0, 0.0]]
    avg_x = sum(float(p[0]) for p in outline_pts) / max(1, len(outline_pts))
    avg_y = sum(float(p[1]) for p in outline_pts) / max(1, len(outline_pts))

    # 1. DNP leak checks
    for des in sorted(dnp_des):
        comp = truth_by_des[des]
        cx, cy = float(comp["x_mm"]), float(comp["y_mm"])
        bbox = (cx - 0.8, cy - 0.8, cx + 0.8, cy + 0.8)
        pids = [str(comp["pcb_primitive_id"])]
        if has_cpl and des in cpl_by_des:
            findings.append(
                make_finding(
                    check_type="bom_cpl",
                    severity="fatal",
                    layer=str(comp["side"]),
                    designators=[des],
                    pcb_primitive_ids=pids,
                    x=cx,
                    y=cy,
                    bbox_mm=bbox,
                    expected=f"Exclude DNP component {des} from CPL",
                    actual=f"DNP component {des} mistakenly included in CPL",
                    delta=1.0,
                    delta_unit="count",
                )
            )
        if has_bom and des in bom_by_des:
            findings.append(
                make_finding(
                    check_type="bom_cpl",
                    severity="error",
                    layer=str(comp["side"]),
                    designators=[des],
                    pcb_primitive_ids=pids,
                    x=cx,
                    y=cy,
                    bbox_mm=bbox,
                    expected=f"Exclude DNP component {des} from BOM",
                    actual=f"DNP component {des} mistakenly included in BOM",
                    delta=1.0,
                    delta_unit="count",
                )
            )

    # 2. BOM reconciliation checks
    if has_bom:
        for des, cnt in sorted(bom_des_counts.items()):
            if cnt > 1:
                t_comp = truth_by_des.get(des)
                x = float(t_comp["x_mm"]) if t_comp else avg_x
                y = float(t_comp["y_mm"]) if t_comp else avg_y
                findings.append(
                    make_finding(
                        check_type="bom_cpl",
                        severity="error",
                        layer=str(t_comp["side"]) if t_comp else None,
                        designators=[des],
                        pcb_primitive_ids=[str(t_comp["pcb_primitive_id"])] if t_comp else [],
                        x=x,
                        y=y,
                        bbox_mm=(x - 0.8, y - 0.8, x + 0.8, y + 0.8),
                        expected=f"Single BOM entry for {des}",
                        actual=f"Duplicate BOM rows ({cnt} entries) for {des}",
                        delta=cnt - 1,
                        delta_unit="count",
                    )
                )

        for des in sorted(in_bom_des):
            comp = truth_by_des[des]
            cx, cy = float(comp["x_mm"]), float(comp["y_mm"])
            bbox = (cx - 0.8, cy - 0.8, cx + 0.8, cy + 0.8)
            pids = [str(comp["pcb_primitive_id"])]
            brow = bom_by_des.get(des)
            if brow is None:
                findings.append(
                    make_finding(
                        check_type="bom_cpl",
                        severity="error",
                        layer=str(comp["side"]),
                        designators=[des],
                        pcb_primitive_ids=pids,
                        x=cx,
                        y=cy,
                        bbox_mm=bbox,
                        expected=f"BOM entry for fitted component {des}",
                        actual=f"Component {des} missing from BOM",
                        delta=1.0,
                        delta_unit="count",
                    )
                )
            else:
                t_lcsc = str(comp.get("lcsc_code") or "").strip()
                b_lcsc = str(brow.lcsc_code or "").strip()
                if t_lcsc and not b_lcsc:
                    findings.append(
                        make_finding(
                            check_type="bom_cpl",
                            severity="error",
                            layer=str(comp["side"]),
                            designators=[des],
                            pcb_primitive_ids=pids,
                            x=cx,
                            y=cy,
                            bbox_mm=bbox,
                            expected=f"LCSC code {t_lcsc} for {des}",
                            actual=f"BOM LCSC code missing/empty for {des}",
                            delta=1.0,
                            delta_unit="count",
                        )
                    )
                elif t_lcsc and b_lcsc and t_lcsc.upper() != b_lcsc.upper():
                    findings.append(
                        make_finding(
                            check_type="bom_cpl",
                            severity="error",
                            layer=str(comp["side"]),
                            designators=[des],
                            pcb_primitive_ids=pids,
                            x=cx,
                            y=cy,
                            bbox_mm=bbox,
                            expected=f"LCSC code {t_lcsc} for {des}",
                            actual=f"BOM LCSC code {b_lcsc} differs from design truth",
                            delta=1.0,
                            delta_unit="count",
                        )
                    )
                elif b_lcsc and not LCSC_CODE_RE.match(b_lcsc):
                    findings.append(
                        make_finding(
                            check_type="bom_cpl",
                            severity="warn",
                            layer=str(comp["side"]),
                            designators=[des],
                            pcb_primitive_ids=pids,
                            x=cx,
                            y=cy,
                            bbox_mm=bbox,
                            expected=f"Valid LCSC Part # format (C followed by >=4 digits) for {des}",
                            actual=f"Malformed BOM LCSC part code '{b_lcsc}' (expected Cxxxx format for JLCPCB SMT)",
                            delta=1.0,
                            delta_unit="count",
                        )
                    )

        rows_by_idx: dict[int, list[Any]] = defaultdict(list)
        for row in parsed_fab.bom_rows:
            if getattr(row, "row_index", 0) > 0 and getattr(row, "has_explicit_quantity", False):
                rows_by_idx[int(row.row_index)].append(row)
        for _ridx, grp_rows in sorted(rows_by_idx.items()):
            first = grp_rows[0]
            if first.quantity_raw != first.row_designator_count:
                row_des = sorted({r.designator for r in grp_rows if r.designator})
                t_comp = next((truth_by_des[d] for d in row_des if d in truth_by_des), None)
                x = float(t_comp["x_mm"]) if t_comp else avg_x
                y = float(t_comp["y_mm"]) if t_comp else avg_y
                findings.append(
                    make_finding(
                        check_type="bom_cpl",
                        severity="error",
                        layer=str(t_comp["side"]) if t_comp else None,
                        designators=row_des,
                        pcb_primitive_ids=[str(t_comp["pcb_primitive_id"])] if t_comp else [],
                        x=x,
                        y=y,
                        bbox_mm=(x - 0.8, y - 0.8, x + 0.8, y + 0.8),
                        expected=(
                            f"BOM Quantity {first.row_designator_count} matching "
                            f"{first.row_designator_count} designator(s)"
                        ),
                        actual=(
                            f"BOM row Quantity={first.quantity_raw} disagrees with "
                            f"{first.row_designator_count} listed designator(s)"
                        ),
                        delta=abs(first.quantity_raw - first.row_designator_count),
                        delta_unit="count",
                    )
                )

        # 2b. Same LCSC code assigned to conflicting passive category / SMD package / normalized value
        lcsc_entries: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for des in sorted(in_bom_des):
            brow = bom_by_des.get(des)
            if brow is None:
                continue
            comp = truth_by_des[des]
            eff_lcsc = str(brow.lcsc_code or comp.get("lcsc_code") or "").strip().upper()
            if not eff_lcsc or not LCSC_CODE_RE.match(eff_lcsc):
                continue
            pref_m = re.match(r"^[A-Za-z]+", des)
            pref = pref_m.group(0).upper() if pref_m else ""
            raw_val = str(brow.value or brow.comment or "").strip()
            raw_fp = str(brow.footprint or comp.get("footprint_norm") or "").strip()
            pkg_norm = normalize_package_key(raw_fp)
            std_pkg = pkg_norm if pkg_norm in _STD_SMD_PKGS else ""
            val_norm = normalize_component_value(raw_val, des) if pref in {"R", "C"} else ""
            if pref == "C" and not _PASSIVE_CAP_NORM_RE.match(val_norm):
                val_norm = ""
            elif pref == "R" and not _PASSIVE_RES_NORM_RE.match(val_norm):
                val_norm = ""
            lcsc_entries[eff_lcsc].append(
                {
                    "designator": des,
                    "comp": comp,
                    "prefix": pref if pref in {"R", "C", "L"} else "",
                    "std_pkg": std_pkg,
                    "val_norm": val_norm,
                }
            )

        for lcsc_code, entries in sorted(lcsc_entries.items()):
            if len(entries) < 2:
                continue
            reasons: list[str] = []
            passive_prefs = sorted({e["prefix"] for e in entries if e["prefix"]})
            if len(passive_prefs) > 1:
                reasons.append(f"categories={'/'.join(passive_prefs)}")
            std_pkgs = sorted({e["std_pkg"] for e in entries if e["std_pkg"]})
            if len(std_pkgs) > 1:
                reasons.append(f"packages={'/'.join(std_pkgs)}")
            if len(passive_prefs) <= 1:
                vals = sorted({e["val_norm"] for e in entries if e["val_norm"]})
                if len(vals) > 1:
                    reasons.append(f"values={'/'.join(vals)}")
            if not reasons:
                continue
            first_comp = entries[0]["comp"]
            cx, cy = float(first_comp["x_mm"]), float(first_comp["y_mm"])
            des_list = [e["designator"] for e in entries][:12]
            pid_list = [str(e["comp"]["pcb_primitive_id"]) for e in entries][:12]
            findings.append(
                make_finding(
                    check_type="bom_cpl",
                    severity="error",
                    layer=str(first_comp["side"]),
                    designators=des_list,
                    pcb_primitive_ids=pid_list,
                    x=cx,
                    y=cy,
                    bbox_mm=(cx - 0.8, cy - 0.8, cx + 0.8, cy + 0.8),
                    expected=f"Single consistent component spec/package for LCSC code {lcsc_code}",
                    actual=(
                        f"Same LCSC code {lcsc_code} assigned to conflicting specs "
                        f"({'; '.join(reasons)}) across {', '.join(des_list)}"
                    ),
                    delta=float(len(entries)),
                    delta_unit="count",
                )
            )

        for des in sorted(set(bom_by_des) - in_bom_des - dnp_des):
            comp = truth_by_des.get(des)
            x = float(comp["x_mm"]) if comp else avg_x
            y = float(comp["y_mm"]) if comp else avg_y
            findings.append(
                make_finding(
                    check_type="bom_cpl",
                    severity="error",
                    layer=str(comp["side"]) if comp else None,
                    designators=[des],
                    pcb_primitive_ids=[str(comp["pcb_primitive_id"])] if comp else [],
                    x=x,
                    y=y,
                    bbox_mm=(x - 0.8, y - 0.8, x + 0.8, y + 0.8),
                    expected=f"Designator {des} present in active fitted design truth",
                    actual=f"Extra designator {des} in BOM absent from active fitted truth",
                    delta=1.0,
                    delta_unit="count",
                )
            )

    # 3. CPL completeness & BOM-vs-CPL cross-check
    if has_cpl:
        for des in sorted(in_bom_des):
            if des in cpl_by_des:
                continue
            comp = truth_by_des[des]
            cx, cy = float(comp["x_mm"]), float(comp["y_mm"])
            sev = "error" if des in smd_designators else "warn"
            findings.append(
                make_finding(
                    check_type="bom_cpl",
                    severity=sev,
                    layer=str(comp["side"]),
                    designators=[des],
                    pcb_primitive_ids=[str(comp["pcb_primitive_id"])],
                    x=cx,
                    y=cy,
                    bbox_mm=(cx - 0.8, cy - 0.8, cx + 0.8, cy + 0.8),
                    expected=f"CPL entry for fitted component {des}",
                    actual=f"Component {des} missing from CPL",
                    delta=1.0,
                    delta_unit="count",
                )
            )

        extra_cpl = set(cpl_by_des) - in_bom_des - dnp_des
        for des in sorted(extra_cpl):
            comp = truth_by_des.get(des)
            crow = cpl_by_des[des]
            tx, ty = transform_point(crow.mid_x_mm, crow.mid_y_mm, alignment)
            x = float(comp["x_mm"]) if comp else tx
            y = float(comp["y_mm"]) if comp else ty
            findings.append(
                make_finding(
                    check_type="bom_cpl",
                    severity="error",
                    layer=crow.side,
                    designators=[des],
                    pcb_primitive_ids=[str(comp["pcb_primitive_id"])] if comp else [],
                    x=x,
                    y=y,
                    bbox_mm=(x - 0.8, y - 0.8, x + 0.8, y + 0.8),
                    expected=f"Designator {des} present in active fitted design truth",
                    actual=f"Extra designator {des} in CPL absent from active fitted truth",
                    delta=1.0,
                    delta_unit="count",
                )
            )

    return findings
