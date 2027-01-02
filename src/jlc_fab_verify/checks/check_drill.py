"""Excellon PTH/NPTH drill, slot (G85), diameter, and annular ring check (Phase 2)."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from ..aligner import transform_point
from ..fab_parser import DrillHole
from ._common import make_finding, resolve_fab_context

MIN_ANNULAR_RING_MM = 0.075
SLOT_ANGLE_TOL_DEG = 5.0
DUPLICATE_DRILL_TOL_MM = 0.02
MIN_HOLE_TO_EDGE_MM = 0.25
CASTELLATED_MARGIN_MM = 0.02
_DRILL_GRID_CELL_MM = 0.5


def _drill_cell(x_mm: float, y_mm: float) -> tuple[int, int]:
    return (int(math.floor(x_mm / _DRILL_GRID_CELL_MM)), int(math.floor(y_mm / _DRILL_GRID_CELL_MM)))


def _point_to_segment_dist(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> float:
    dx = bx - ax
    dy = by - ay
    len_sq = dx * dx + dy * dy
    if len_sq < 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _point_in_polygon(px: float, py: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / (yj - yi + 1e-15) + xi):
            inside = not inside
        j = i
    return inside


@dataclass(frozen=True)
class _TruthDrill:
    prim_id: str
    kind: str  # "via" | "pad"
    designator: str | None
    net_name: str | None
    x_mm: float
    y_mm: float
    hole_dia_mm: float
    slot_len_mm: float
    outer_dim_mm: float
    outer_major_mm: float
    pad_major_axis_deg: float | None
    is_plated: bool


@dataclass(frozen=True)
class _FabDrill:
    idx: int
    raw: DrillHole
    x_mm: float
    y_mm: float


def _greedy_match(
    truth_items: list[_TruthDrill],
    fab_items: list[_FabDrill],
    max_dist_mm: float = 0.5,
) -> tuple[list[tuple[int, int, float]], set[int], set[int]]:
    candidates: list[tuple[float, int, int]] = []
    if len(truth_items) * len(fab_items) > 2500 and max_dist_mm > 0.0:
        cell = max(max_dist_mm, 0.5)
        grid: dict[tuple[int, int], list[int]] = {}
        for f_idx, f in enumerate(fab_items):
            key = (int(math.floor(f.x_mm / cell)), int(math.floor(f.y_mm / cell)))
            grid.setdefault(key, []).append(f_idx)
        for t_idx, t in enumerate(truth_items):
            gx = int(math.floor(t.x_mm / cell))
            gy = int(math.floor(t.y_mm / cell))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for f_idx in grid.get((gx + dx, gy + dy), ()):
                        f = fab_items[f_idx]
                        d = math.hypot(t.x_mm - f.x_mm, t.y_mm - f.y_mm)
                        if d <= max_dist_mm:
                            candidates.append((d, t_idx, f_idx))
    else:
        for t_idx, t in enumerate(truth_items):
            for f_idx, f in enumerate(fab_items):
                d = math.hypot(t.x_mm - f.x_mm, t.y_mm - f.y_mm)
                if d <= max_dist_mm:
                    candidates.append((d, t_idx, f_idx))
    candidates.sort(key=lambda item: item[0])

    matched: list[tuple[int, int, float]] = []
    used_t: set[int] = set()
    used_f: set[int] = set()
    for d, t_idx, f_idx in candidates:
        if t_idx in used_t or f_idx in used_f:
            continue
        used_t.add(t_idx)
        used_f.add(f_idx)
        matched.append((t_idx, f_idx, d))
    return matched, used_t, used_f


def run_check(design_truth: dict[str, Any], fab_data: Any) -> list[dict[str, Any]]:
    """Verify drill hits, hole sizes, PTH/NPTH split, annular rings, and G85 slots."""
    parsed_fab, fab_index, alignment, thresholds = resolve_fab_context(fab_data)
    drill_tol = float(thresholds["drill_mm"])
    findings: list[dict[str, Any]] = []

    truth_pth: list[_TruthDrill] = []
    truth_npth: list[_TruthDrill] = []

    for via in design_truth.get("vias", []):
        outer_d = float(via["outer_diameter_mm"])
        item = _TruthDrill(
            prim_id=str(via["via_id"]),
            kind="via",
            designator=None,
            net_name=via.get("net_name"),
            x_mm=float(via["x_mm"]),
            y_mm=float(via["y_mm"]),
            hole_dia_mm=float(via["hole_diameter_mm"]),
            slot_len_mm=0.0,
            outer_dim_mm=outer_d,
            outer_major_mm=outer_d,
            pad_major_axis_deg=None,
            is_plated=bool(via.get("is_plated", True)),
        )
        if item.is_plated:
            truth_pth.append(item)
        else:
            truth_npth.append(item)

    slot_axis_map: dict[str, Any] = {}
    if isinstance(fab_data, dict):
        drill_truth = fab_data.get("drill_truth")
        if isinstance(drill_truth, dict) and isinstance(drill_truth.get("slot_axis_deg_by_pad_id"), dict):
            slot_axis_map = drill_truth["slot_axis_deg_by_pad_id"]

    for pad in design_truth.get("pads", []):
        hd = float(pad.get("hole_diameter_mm") or 0.0)
        if hd <= 0.0:
            continue
        pw = float(pad["width_mm"])
        ph = float(pad["height_mm"])
        pad_rot = float(pad.get("rotation_deg", 0.0))
        pad_id_str = str(pad["pad_id"])
        if pad_id_str in slot_axis_map:
            major_axis_deg: float | None = float(slot_axis_map[pad_id_str]) % 180.0
        else:
            major_axis_deg = (
                ((pad_rot + (0.0 if pw > ph else 90.0)) % 180.0)
                if abs(pw - ph) > 1e-3
                else None
            )
        item = _TruthDrill(
            prim_id=pad_id_str,
            kind="pad",
            designator=pad.get("designator"),
            net_name=pad.get("net_name"),
            x_mm=float(pad["x_mm"]),
            y_mm=float(pad["y_mm"]),
            hole_dia_mm=hd,
            slot_len_mm=float(pad.get("slot_length_mm") or 0.0),
            outer_dim_mm=min(pw, ph),
            outer_major_mm=max(pw, ph),
            pad_major_axis_deg=major_axis_deg,
            is_plated=bool(pad.get("is_plated", True)),
        )
        if item.is_plated:
            truth_pth.append(item)
        else:
            truth_npth.append(item)

    fab_pth = [
        _FabDrill(idx=i, raw=h, x_mm=pt[0], y_mm=pt[1])
        for i, h in enumerate(parsed_fab.drills_pth)
        for pt in [transform_point(h.x_mm, h.y_mm, alignment)]
    ]
    fab_npth = [
        _FabDrill(idx=i, raw=h, x_mm=pt[0], y_mm=pt[1])
        for i, h in enumerate(parsed_fab.drills_npth)
        for pt in [transform_point(h.x_mm, h.y_mm, alignment)]
    ]

    files = fab_index.get("files", {})
    missing_pth_file = bool(truth_pth and files.get("drill_pth") is None and not fab_pth)
    missing_npth_file = bool(truth_npth and files.get("drill_npth") is None and not fab_npth)

    if missing_pth_file:
        sample = truth_pth[0]
        findings.append(
            make_finding(
                check_type="drill",
                severity="fatal",
                layer="multi",
                net_names=[sample.net_name] if sample.net_name else [],
                designators=[sample.designator] if sample.designator else [],
                pcb_primitive_ids=[sample.prim_id],
                x=sample.x_mm,
                y=sample.y_mm,
                bbox_mm=(
                    sample.x_mm - sample.hole_dia_mm * 0.5,
                    sample.y_mm - sample.hole_dia_mm * 0.5,
                    sample.x_mm + sample.hole_dia_mm * 0.5,
                    sample.y_mm + sample.hole_dia_mm * 0.5,
                ),
                expected=f"{len(truth_pth)} PTH drill hits in Drill_PTH_Through.DRL",
                actual="Missing PTH Excellon drill file",
                delta=len(truth_pth),
                delta_unit="count",
            )
        )

    if missing_npth_file:
        sample = truth_npth[0]
        findings.append(
            make_finding(
                check_type="drill",
                severity="fatal",
                layer="multi",
                net_names=[],
                designators=[sample.designator] if sample.designator else [],
                pcb_primitive_ids=[sample.prim_id],
                x=sample.x_mm,
                y=sample.y_mm,
                bbox_mm=(
                    sample.x_mm - sample.hole_dia_mm * 0.5,
                    sample.y_mm - sample.hole_dia_mm * 0.5,
                    sample.x_mm + sample.hole_dia_mm * 0.5,
                    sample.y_mm + sample.hole_dia_mm * 0.5,
                ),
                expected=f"{len(truth_npth)} NPTH drill hits in Drill_NPTH_Through.DRL",
                actual="Missing NPTH Excellon drill file",
                delta=len(truth_npth),
                delta_unit="count",
            )
        )

    matched_pth, used_tpth, used_fpth = (
        ([], set(), set()) if missing_pth_file else _greedy_match(truth_pth, fab_pth)
    )
    matched_npth, used_tnpth, used_fnpth = (
        ([], set(), set()) if missing_npth_file else _greedy_match(truth_npth, fab_npth)
    )

    # Cross-check unmatched truth PTH against remaining fab NPTH (plating mix-up)
    for t_idx, t in enumerate(truth_pth):
        if t_idx in used_tpth:
            continue
        r = max(0.2, t.hole_dia_mm * 0.5)
        cross_idx = None
        best_d = 0.25
        for f_idx, f in enumerate(fab_npth):
            if f_idx in used_fnpth:
                continue
            d = math.hypot(t.x_mm - f.x_mm, t.y_mm - f.y_mm)
            if d <= best_d:
                best_d = d
                cross_idx = f_idx
        if cross_idx is not None:
            used_fnpth.add(cross_idx)
            findings.append(
                make_finding(
                    check_type="drill",
                    severity="fatal",
                    layer="multi",
                    net_names=[t.net_name] if t.net_name else [],
                    designators=[t.designator] if t.designator else [],
                    pcb_primitive_ids=[t.prim_id],
                    x=t.x_mm,
                    y=t.y_mm,
                    bbox_mm=(t.x_mm - r, t.y_mm - r, t.x_mm + r, t.y_mm + r),
                    expected=f"PTH hole diameter {t.hole_dia_mm:.3f} mm at ({t.x_mm:.3f}, {t.y_mm:.3f})",
                    actual="PTH hole exported as NPTH",
                    delta=1.0,
                    delta_unit="count",
                )
            )
        elif not missing_pth_file:
            findings.append(
                make_finding(
                    check_type="drill",
                    severity="fatal",
                    layer="multi",
                    net_names=[t.net_name] if t.net_name else [],
                    designators=[t.designator] if t.designator else [],
                    pcb_primitive_ids=[t.prim_id],
                    x=t.x_mm,
                    y=t.y_mm,
                    bbox_mm=(t.x_mm - r, t.y_mm - r, t.x_mm + r, t.y_mm + r),
                    expected=f"PTH hole diameter {t.hole_dia_mm:.3f} mm at ({t.x_mm:.3f}, {t.y_mm:.3f})",
                    actual="Missing PTH drill hit",
                    delta=1.0,
                    delta_unit="count",
                )
            )

    # Cross-check unmatched truth NPTH against remaining fab PTH
    for t_idx, t in enumerate(truth_npth):
        if t_idx in used_tnpth:
            continue
        r = max(0.2, t.hole_dia_mm * 0.5)
        cross_idx = None
        best_d = 0.25
        for f_idx, f in enumerate(fab_pth):
            if f_idx in used_fpth:
                continue
            d = math.hypot(t.x_mm - f.x_mm, t.y_mm - f.y_mm)
            if d <= best_d:
                best_d = d
                cross_idx = f_idx
        if cross_idx is not None:
            used_fpth.add(cross_idx)
            findings.append(
                make_finding(
                    check_type="drill",
                    severity="fatal",
                    layer="multi",
                    net_names=[],
                    designators=[t.designator] if t.designator else [],
                    pcb_primitive_ids=[t.prim_id],
                    x=t.x_mm,
                    y=t.y_mm,
                    bbox_mm=(t.x_mm - r, t.y_mm - r, t.x_mm + r, t.y_mm + r),
                    expected=f"NPTH hole diameter {t.hole_dia_mm:.3f} mm at ({t.x_mm:.3f}, {t.y_mm:.3f})",
                    actual="NPTH hole exported as PTH",
                    delta=1.0,
                    delta_unit="count",
                )
            )
        elif not missing_npth_file:
            findings.append(
                make_finding(
                    check_type="drill",
                    severity="fatal",
                    layer="multi",
                    net_names=[],
                    designators=[t.designator] if t.designator else [],
                    pcb_primitive_ids=[t.prim_id],
                    x=t.x_mm,
                    y=t.y_mm,
                    bbox_mm=(t.x_mm - r, t.y_mm - r, t.x_mm + r, t.y_mm + r),
                    expected=f"NPTH hole diameter {t.hole_dia_mm:.3f} mm at ({t.x_mm:.3f}, {t.y_mm:.3f})",
                    actual="Missing NPTH drill hit",
                    delta=1.0,
                    delta_unit="count",
                )
            )

    # Extra unexpected fab drills
    for label, fab_list, used_f in (("PTH", fab_pth, used_fpth), ("NPTH", fab_npth, used_fnpth)):
        for f_idx, f in enumerate(fab_list):
            if f_idx in used_f:
                continue
            r = max(0.2, f.raw.diameter_mm * 0.5)
            findings.append(
                make_finding(
                    check_type="drill",
                    severity="fatal",
                    layer="multi",
                    x=f.x_mm,
                    y=f.y_mm,
                    bbox_mm=(f.x_mm - r, f.y_mm - r, f.x_mm + r, f.y_mm + r),
                    expected="No drill hole",
                    actual=f"Extra unexpected {label} drill hit diameter {f.raw.diameter_mm:.3f} mm at ({f.x_mm:.3f}, {f.y_mm:.3f})",
                    delta=1.0,
                    delta_unit="count",
                )
            )

    # Inspect matched pairs (position, diameter, slot, annular ring)
    for is_pth, t_list, f_list, pairs in (
        (True, truth_pth, fab_pth, matched_pth),
        (False, truth_npth, fab_npth, matched_npth),
    ):
        for t_idx, f_idx, dist in pairs:
            t = t_list[t_idx]
            f = f_list[f_idx]
            r = max(0.2, max(t.hole_dia_mm, f.raw.diameter_mm) * 0.5)
            bbox = (t.x_mm - r, t.y_mm - r, t.x_mm + r, t.y_mm + r)
            nets = [t.net_name] if t.net_name else []
            des = [t.designator] if t.designator else []

            if dist > drill_tol:
                findings.append(
                    make_finding(
                        check_type="drill",
                        severity="error",
                        layer="multi",
                        net_names=nets,
                        designators=des,
                        pcb_primitive_ids=[t.prim_id],
                        x=t.x_mm,
                        y=t.y_mm,
                        bbox_mm=bbox,
                        expected=f"Drill center ({t.x_mm:.3f}, {t.y_mm:.3f})",
                        actual=f"Excellon center ({f.x_mm:.3f}, {f.y_mm:.3f}) offset {dist:.3f} mm",
                        delta=dist,
                        delta_unit="mm",
                    )
                )

            dia_delta = abs(f.raw.diameter_mm - t.hole_dia_mm)
            if dia_delta > drill_tol:
                findings.append(
                    make_finding(
                        check_type="drill",
                        severity="error",
                        layer="multi",
                        net_names=nets,
                        designators=des,
                        pcb_primitive_ids=[t.prim_id],
                        x=t.x_mm,
                        y=t.y_mm,
                        bbox_mm=bbox,
                        expected=f"Hole diameter {t.hole_dia_mm:.3f} mm",
                        actual=f"Excellon hole diameter {f.raw.diameter_mm:.3f} mm",
                        delta=dia_delta,
                        delta_unit="mm",
                    )
                )

            truth_is_slot = t.slot_len_mm > 0.0
            if truth_is_slot != f.raw.is_slot:
                findings.append(
                    make_finding(
                        check_type="drill",
                        severity="error",
                        layer="multi",
                        net_names=nets,
                        designators=des,
                        pcb_primitive_ids=[t.prim_id],
                        x=t.x_mm,
                        y=t.y_mm,
                        bbox_mm=bbox,
                        expected="G85 slot" if truth_is_slot else "Round drill hole",
                        actual="G85 slot" if f.raw.is_slot else "Round drill hole",
                        delta=1.0,
                        delta_unit="count",
                    )
                )
            elif truth_is_slot and f.raw.is_slot:
                slot_delta = abs(f.raw.slot_length_mm - t.slot_len_mm)
                if slot_delta > max(0.10, drill_tol):
                    findings.append(
                        make_finding(
                            check_type="drill",
                            severity="error",
                            layer="multi",
                            net_names=nets,
                            designators=des,
                            pcb_primitive_ids=[t.prim_id],
                            x=t.x_mm,
                            y=t.y_mm,
                            bbox_mm=bbox,
                            expected=f"G85 slot length {t.slot_len_mm:.3f} mm",
                            actual=f"G85 slot length {f.raw.slot_length_mm:.3f} mm",
                            delta=slot_delta,
                            delta_unit="mm",
                        )
                    )
                if (
                    f.raw.start_mm is not None
                    and f.raw.end_mm is not None
                    and t.pad_major_axis_deg is not None
                ):
                    s_pt = transform_point(f.raw.start_mm[0], f.raw.start_mm[1], alignment)
                    e_pt = transform_point(f.raw.end_mm[0], f.raw.end_mm[1], alignment)
                    sdx, sdy = e_pt[0] - s_pt[0], e_pt[1] - s_pt[1]
                    if math.hypot(sdx, sdy) > 1e-4:
                        fab_axis_deg = math.degrees(math.atan2(sdy, sdx)) % 180.0
                        raw_diff = abs(fab_axis_deg - t.pad_major_axis_deg) % 180.0
                        axis_diff = min(raw_diff, 180.0 - raw_diff)
                        if axis_diff > SLOT_ANGLE_TOL_DEG:
                            findings.append(
                                make_finding(
                                    check_type="drill",
                                    severity="error",
                                    layer="multi",
                                    net_names=nets,
                                    designators=des,
                                    pcb_primitive_ids=[t.prim_id],
                                    x=t.x_mm,
                                    y=t.y_mm,
                                    bbox_mm=bbox,
                                    expected=f"G85 slot axis {t.pad_major_axis_deg:.1f} deg",
                                    actual=f"G85 slot axis {fab_axis_deg:.1f} deg (misoriented by {axis_diff:.1f} deg)",
                                    delta=axis_diff,
                                    delta_unit="deg",
                                )
                            )

            if is_pth:
                ring = (t.outer_dim_mm - f.raw.diameter_mm) * 0.5
                if ring < MIN_ANNULAR_RING_MM:
                    findings.append(
                        make_finding(
                            check_type="drill",
                            severity="warn",
                            layer="multi",
                            net_names=nets,
                            designators=des,
                            pcb_primitive_ids=[t.prim_id],
                            x=t.x_mm,
                            y=t.y_mm,
                            bbox_mm=bbox,
                            expected=f"Annular ring >= {MIN_ANNULAR_RING_MM:.3f} mm (advisory; follow EasyEDA Pro DRC)",
                            actual=f"Annular ring {ring:.3f} mm (pad/via {t.outer_dim_mm:.3f} mm, drill {f.raw.diameter_mm:.3f} mm)",
                            delta=MIN_ANNULAR_RING_MM - ring,
                            delta_unit="mm",
                        )
                    )
                if f.raw.is_slot and f.raw.slot_length_mm > 0.0:
                    ring_major = (t.outer_major_mm - f.raw.slot_length_mm) * 0.5
                    if ring_major < MIN_ANNULAR_RING_MM:
                        findings.append(
                            make_finding(
                                check_type="drill",
                                severity="warn",
                                layer="multi",
                                net_names=nets,
                                designators=des,
                                pcb_primitive_ids=[t.prim_id],
                                x=t.x_mm,
                                y=t.y_mm,
                                bbox_mm=bbox,
                                expected=(
                                    f"Slot major-axis annular ring >= {MIN_ANNULAR_RING_MM:.3f} mm "
                                    "(advisory; follow EasyEDA Pro DRC)"
                                ),
                                actual=(
                                    f"Slot major-axis annular ring {ring_major:.3f} mm "
                                    f"(pad major {t.outer_major_mm:.3f} mm, slot length {f.raw.slot_length_mm:.3f} mm)"
                                ),
                                delta=MIN_ANNULAR_RING_MM - ring_major,
                                delta_unit="mm",
                            )
                        )

    # Check A: Duplicate / stacked / overlapping matched drill hits (O(N) spatial grid)
    for label, fab_list, used_f in (("PTH", fab_pth, used_fpth), ("NPTH", fab_npth, used_fnpth)):
        grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        matched_indices = sorted(used_f)
        for f_idx in matched_indices:
            item = fab_list[f_idx]
            grid[_drill_cell(item.x_mm, item.y_mm)].append(f_idx)
        reported_dup_indices: set[int] = set()
        for i in matched_indices:
            if i in reported_dup_indices:
                continue
            a = fab_list[i]
            cx, cy = _drill_cell(a.x_mm, a.y_mm)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for j in grid.get((cx + dx, cy + dy), ()):
                        if j <= i or j in reported_dup_indices:
                            continue
                        b = fab_list[j]
                        if a.raw.is_slot != b.raw.is_slot:
                            continue
                        if a.raw.is_slot and abs(a.raw.slot_length_mm - b.raw.slot_length_mm) > 0.05:
                            continue
                        d = math.hypot(a.x_mm - b.x_mm, a.y_mm - b.y_mm)
                        if d <= DUPLICATE_DRILL_TOL_MM:
                            reported_dup_indices.add(j)
                            r = max(0.2, max(a.raw.diameter_mm, b.raw.diameter_mm) * 0.5)
                            findings.append(
                                make_finding(
                                    check_type="drill",
                                    severity="warn",
                                    layer="multi",
                                    x=a.x_mm,
                                    y=a.y_mm,
                                    bbox_mm=(a.x_mm - r, a.y_mm - r, a.x_mm + r, a.y_mm + r),
                                    expected=f"Single unique {label} drill hit at ({a.x_mm:.3f}, {a.y_mm:.3f})",
                                    actual=(
                                        f"Duplicate stacked {label} drill hit at ({a.x_mm:.3f}, {a.y_mm:.3f}) "
                                        f"(offset {d:.3f} mm, risk of CNC bit breakage / factory EQ)"
                                    ),
                                    delta=d,
                                    delta_unit="mm",
                                )
                            )

    if used_fpth and used_fnpth:
        npth_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        for n_idx in sorted(used_fnpth):
            nf = fab_npth[n_idx]
            npth_grid[_drill_cell(nf.x_mm, nf.y_mm)].append(n_idx)
        reported_cross: set[tuple[int, int]] = set()
        for p_idx in sorted(used_fpth):
            pf_item = fab_pth[p_idx]
            cx, cy = _drill_cell(pf_item.x_mm, pf_item.y_mm)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for n_idx in npth_grid.get((cx + dx, cy + dy), ()):
                        pair_key = (p_idx, n_idx)
                        if pair_key in reported_cross:
                            continue
                        nf_item = fab_npth[n_idx]
                        d = math.hypot(pf_item.x_mm - nf_item.x_mm, pf_item.y_mm - nf_item.y_mm)
                        if d <= DUPLICATE_DRILL_TOL_MM:
                            reported_cross.add(pair_key)
                            r = max(0.2, max(pf_item.raw.diameter_mm, nf_item.raw.diameter_mm) * 0.5)
                            findings.append(
                                make_finding(
                                    check_type="drill",
                                    severity="error",
                                    layer="multi",
                                    x=pf_item.x_mm,
                                    y=pf_item.y_mm,
                                    bbox_mm=(
                                        pf_item.x_mm - r,
                                        pf_item.y_mm - r,
                                        pf_item.x_mm + r,
                                        pf_item.y_mm + r,
                                    ),
                                    expected=(
                                        f"Distinct coordinates for PTH and NPTH holes near "
                                        f"({pf_item.x_mm:.3f}, {pf_item.y_mm:.3f})"
                                    ),
                                    actual=(
                                        f"Overlapping PTH and NPTH drill hits at same coordinate "
                                        f"({pf_item.x_mm:.3f}, {pf_item.y_mm:.3f}) (offset {d:.3f} mm)"
                                    ),
                                    delta=d,
                                    delta_unit="mm",
                                )
                            )

    # Check B: Drill hole-to-board-edge clearance (with castellated half-hole guard)
    outline_pts = [
        (float(p[0]), float(p[1]))
        for p in (design_truth.get("board_outline_mm") or [])
        if isinstance(p, (list, tuple)) and len(p) >= 2
    ]
    if len(outline_pts) >= 3:
        n_pts = len(outline_pts)
        edges = [(outline_pts[i], outline_pts[(i + 1) % n_pts]) for i in range(n_pts)]
        for t_list, f_list, pairs in (
            (truth_pth, fab_pth, matched_pth),
            (truth_npth, fab_npth, matched_npth),
        ):
            for t_idx, f_idx, _dist in pairs:
                t = t_list[t_idx]
                f = f_list[f_idx]
                if not _point_in_polygon(f.x_mm, f.y_mm, outline_pts):
                    continue
                test_pts: list[tuple[float, float]] = [(f.x_mm, f.y_mm)]
                if f.raw.is_slot and f.raw.start_mm is not None and f.raw.end_mm is not None:
                    test_pts.append(transform_point(f.raw.start_mm[0], f.raw.start_mm[1], alignment))
                    test_pts.append(transform_point(f.raw.end_mm[0], f.raw.end_mm[1], alignment))
                d_center = min(
                    _point_to_segment_dist(tx, ty, a[0], a[1], b[0], b[1])
                    for tx, ty in test_pts
                    for a, b in edges
                )
                radius = f.raw.diameter_mm * 0.5
                edge_clearance = d_center - radius
                if edge_clearance < 0.0 or d_center <= radius + CASTELLATED_MARGIN_MM:
                    continue
                if edge_clearance < MIN_HOLE_TO_EDGE_MM:
                    r = max(0.2, radius)
                    findings.append(
                        make_finding(
                            check_type="drill",
                            severity="warn",
                            layer="multi",
                            net_names=[t.net_name] if t.net_name else [],
                            designators=[t.designator] if t.designator else [],
                            pcb_primitive_ids=[t.prim_id],
                            x=t.x_mm,
                            y=t.y_mm,
                            bbox_mm=(t.x_mm - r, t.y_mm - r, t.x_mm + r, t.y_mm + r),
                            expected=(
                                f"Hole edge clearance to board outline >= {MIN_HOLE_TO_EDGE_MM:.2f} mm "
                                "(JLC routing limit)"
                            ),
                            actual=(
                                f"Hole edge is only {edge_clearance:.3f} mm from board outline "
                                "(risk of milling breakout / factory EQ)"
                            ),
                            delta=MIN_HOLE_TO_EDGE_MM - edge_clearance,
                            delta_unit="mm",
                        )
                    )

    return findings
