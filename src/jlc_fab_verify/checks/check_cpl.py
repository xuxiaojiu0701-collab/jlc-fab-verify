"""CPL pick-and-place position, side, and calibrated rotation check (Phase 2)."""

from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from .._resources import resolve_bundled_path
from ..aligner import transform_point
from ._common import make_finding, resolve_fab_context

DEFAULT_ROT_CFG_PATH = resolve_bundled_path("config/jlc_cpl_rotation_offsets.yaml")


def _load_rotation_rules(cfg_path: Path | None = None) -> list[tuple[re.Pattern[str], float]]:
    path = cfg_path or resolve_bundled_path("config/jlc_cpl_rotation_offsets.yaml")
    if not path.is_file():
        return []
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        return []
    rules: list[tuple[re.Pattern[str], float]] = []
    for entry in loaded.get("footprint_offsets_deg") or []:
        if not isinstance(entry, dict):
            continue
        pat = entry.get("pattern")
        if not pat:
            continue
        try:
            rules.append((re.compile(str(pat)), float(entry.get("offset_deg") or 0.0)))
        except re.error:
            continue
    return rules


def _footprint_offset_deg(footprint_norm: str, rules: list[tuple[re.Pattern[str], float]]) -> float:
    for rx, offset in rules:
        if rx.search(footprint_norm):
            return offset
    return 0.0


def run_check(design_truth: dict[str, Any], fab_data: Any) -> list[dict[str, Any]]:
    """Verify CPL component placement coordinates, side, and rotation angle."""
    parsed_fab, fab_index, alignment, thresholds = resolve_fab_context(fab_data)
    files = fab_index.get("files", {})
    if files.get("cpl_file") is None and not parsed_fab.cpl_rows:
        return []

    cpl_mm = float(thresholds["cpl_mm"])
    cpl_deg = float(thresholds["cpl_deg"])
    rot_rules = _load_rotation_rules()
    findings: list[dict[str, Any]] = []

    truth_by_des = {
        str(c["designator"]): c for c in design_truth.get("components", [])
    }
    pads_by_comp: dict[str, list[dict[str, Any]]] = {}
    for p in design_truth.get("pads") or []:
        ck = str(p.get("component_key") or "")
        if ck:
            pads_by_comp.setdefault(ck, []).append(p)

    des_counts = Counter(r.designator for r in parsed_fab.cpl_rows)
    cpl_by_des = {}
    for row in parsed_fab.cpl_rows:
        if row.designator not in cpl_by_des:
            cpl_by_des[row.designator] = row

    for des, cnt in sorted(des_counts.items()):
        if cnt > 1:
            t_comp = truth_by_des.get(des)
            row = cpl_by_des[des]
            tx, ty = transform_point(row.mid_x_mm, row.mid_y_mm, alignment)
            x = float(t_comp["x_mm"]) if t_comp else tx
            y = float(t_comp["y_mm"]) if t_comp else ty
            findings.append(
                make_finding(
                    check_type="cpl",
                    severity="error",
                    layer=row.side,
                    designators=[des],
                    pcb_primitive_ids=[str(t_comp["pcb_primitive_id"])] if t_comp else [],
                    x=x,
                    y=y,
                    bbox_mm=(x - 0.5, y - 0.5, x + 0.5, y + 0.5),
                    expected=f"Single CPL row for {des}",
                    actual=f"Duplicate CPL rows ({cnt} entries) for {des}",
                    delta=cnt - 1,
                    delta_unit="count",
                )
            )

    for comp in design_truth.get("components", []):
        if comp.get("bom_status") != "in_bom":
            continue
        des = str(comp["designator"])
        row = cpl_by_des.get(des)
        if row is None:
            continue

        cx, cy = float(comp["x_mm"]), float(comp["y_mm"])
        bbox = (cx - 0.8, cy - 0.8, cx + 0.8, cy + 0.8)
        pids = [str(comp["pcb_primitive_id"])]

        if comp["side"] != row.side:
            findings.append(
                make_finding(
                    check_type="cpl",
                    severity="fatal",
                    layer=str(comp["side"]),
                    designators=[des],
                    pcb_primitive_ids=pids,
                    x=cx,
                    y=cy,
                    bbox_mm=bbox,
                    expected=f"CPL side={comp['side']} for {des}",
                    actual=f"CPL side={row.side} (mirrored/wrong side)",
                    delta=1.0,
                    delta_unit="count",
                )
            )

        mx, my = transform_point(row.mid_x_mm, row.mid_y_mm, alignment)
        dist_mid = math.hypot(mx - cx, my - cy)
        eff_dist = dist_mid
        exp_x, exp_y = cx, cy
        if eff_dist > cpl_mm:
            # Asymmetric footprints (modules, USB-C, relays): EasyEDA Pro Mid X/Y is the
            # pad/body centroid while comp["x_mm"]/["y_mm"] is footprint origin (cbody).
            # Only relax via pad centroid when Ref X/Y (if provided) matches footprint origin.
            cpads = pads_by_comp.get(str(comp.get("component_key") or "")) or []
            if cpads:
                xs = [float(p["x_mm"]) if p.get("x_mm") is not None else cx for p in cpads]
                ys = [float(p["y_mm"]) if p.get("y_mm") is not None else cy for p in cpads]
                pad_cx = (min(xs) + max(xs)) * 0.5
                pad_cy = (min(ys) + max(ys)) * 0.5
                dist_pad = math.hypot(mx - pad_cx, my - pad_cy)
                ref_ok = True
                if row.ref_x_mm is not None and row.ref_y_mm is not None:
                    rx, ry = transform_point(float(row.ref_x_mm), float(row.ref_y_mm), alignment)
                    ref_ok = math.hypot(rx - cx, ry - cy) <= max(cpl_mm, 0.25)
                if ref_ok and dist_pad < eff_dist:
                    eff_dist = dist_pad
                    exp_x, exp_y = pad_cx, pad_cy
        if eff_dist > cpl_mm:
            findings.append(
                make_finding(
                    check_type="cpl",
                    severity="error",
                    layer=str(comp["side"]),
                    designators=[des],
                    pcb_primitive_ids=pids,
                    x=cx,
                    y=cy,
                    bbox_mm=bbox,
                    expected=f"CPL Mid position ({exp_x:.3f}, {exp_y:.3f})",
                    actual=f"CPL Mid position ({mx:.3f}, {my:.3f}) offset {eff_dist:.3f} mm",
                    delta=eff_dist,
                    delta_unit="mm",
                )
            )

        offset_deg = _footprint_offset_deg(str(comp.get("footprint_norm") or ""), rot_rules)
        expected_rot = (float(comp["rotation_deg"]) + offset_deg) % 360.0
        align_rot = float(alignment.get("rotation_deg", 0.0))
        aligned_row_rot = (float(row.rotation_deg) + align_rot) % 360.0
        diff_deg = abs((aligned_row_rot - expected_rot + 180.0) % 360.0 - 180.0)
        if diff_deg > cpl_deg:
            rot_note = (
                f"CPL rotation {row.rotation_deg:.1f} deg (aligned {aligned_row_rot:.1f} deg, side={row.side})"
                if abs(align_rot) > 1e-3
                else f"CPL rotation {row.rotation_deg:.1f} deg (side={row.side})"
            )
            findings.append(
                make_finding(
                    check_type="cpl",
                    severity="fatal",
                    layer=str(comp["side"]),
                    designators=[des],
                    pcb_primitive_ids=pids,
                    x=cx,
                    y=cy,
                    bbox_mm=bbox,
                    expected=f"CPL rotation {expected_rot:.1f} deg (side={comp['side']})",
                    actual=rot_note,
                    delta=diff_deg,
                    delta_unit="deg",
                )
            )

    return findings
