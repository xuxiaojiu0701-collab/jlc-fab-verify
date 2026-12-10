"""Board outline segments, cutouts, scale anti-cheat, and copper layer count check (Phase 2)."""

from __future__ import annotations

from dataclasses import replace
import math
from typing import Any

from ..aligner import transform_point
from ..fab_parser import OutlineSegment
from ._common import make_finding, poly_area_and_perimeter, resolve_fab_context


def _poly_bbox(pts: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    if not pts:
        return (0.0, 0.0, 0.0, 0.0)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _transform_segment(seg: OutlineSegment, alignment: dict[str, Any]) -> OutlineSegment:
    return replace(
        seg,
        start_mm=transform_point(seg.start_mm[0], seg.start_mm[1], alignment),
        end_mm=transform_point(seg.end_mm[0], seg.end_mm[1], alignment),
        center_mm=(
            transform_point(seg.center_mm[0], seg.center_mm[1], alignment)
            if seg.center_mm is not None
            else None
        ),
    )


def _reverse_segment(seg: OutlineSegment) -> OutlineSegment:
    rev_dir = seg.direction
    if seg.type == "arc" and seg.direction in {"cw", "ccw"}:
        rev_dir = "ccw" if seg.direction == "cw" else "cw"
    return replace(seg, start_mm=seg.end_mm, end_mm=seg.start_mm, direction=rev_dir)


def _tessellate_chain(chain: list[OutlineSegment]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for seg in chain:
        if not pts:
            pts.append(seg.start_mm)
        if seg.type == "arc" and seg.center_mm is not None and seg.radius_mm is not None:
            cx, cy = seg.center_mm
            a0 = math.atan2(seg.start_mm[1] - cy, seg.start_mm[0] - cx)
            a1 = math.atan2(seg.end_mm[1] - cy, seg.end_mm[0] - cx)
            delta = a1 - a0
            if seg.direction == "ccw":
                while delta <= 1e-9:
                    delta += 2.0 * math.pi
            else:
                while delta >= -1e-9:
                    delta -= 2.0 * math.pi
            n_steps = max(4, int(math.ceil(abs(delta) / (math.pi / 2.0) * 12)))
            for idx in range(1, n_steps):
                ang = a0 + delta * (idx / n_steps)
                pts.append((cx + seg.radius_mm * math.cos(ang), cy + seg.radius_mm * math.sin(ang)))
        pts.append(seg.end_mm)
    if len(pts) >= 2 and math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1]) < 1e-3:
        pts = pts[:-1]
    return pts


def _stitch_fab_outline_loops(
    segments: list[OutlineSegment],
    alignment: dict[str, Any],
    tol_mm: float = 0.05,
) -> list[tuple[float, list[tuple[float, float]], list[OutlineSegment]]]:
    """Transform and stitch outline segments into closed loops sorted by descending area."""
    remaining = [_transform_segment(seg, alignment) for seg in segments]
    loops: list[tuple[float, list[tuple[float, float]], list[OutlineSegment]]] = []

    while remaining:
        chain = [remaining.pop(0)]
        while remaining:
            head = chain[0].start_mm
            tail = chain[-1].end_mm
            if math.hypot(tail[0] - head[0], tail[1] - head[1]) <= tol_mm:
                break

            best_idx: int | None = None
            best_dist = tol_mm
            reverse_match = False
            for idx, cand in enumerate(remaining):
                d_start = math.hypot(cand.start_mm[0] - tail[0], cand.start_mm[1] - tail[1])
                if d_start <= best_dist:
                    best_dist = d_start
                    best_idx = idx
                    reverse_match = False
                d_end = math.hypot(cand.end_mm[0] - tail[0], cand.end_mm[1] - tail[1])
                if d_end <= best_dist:
                    best_dist = d_end
                    best_idx = idx
                    reverse_match = True

            if best_idx is not None:
                nxt = remaining.pop(best_idx)
                chain.append(_reverse_segment(nxt) if reverse_match else nxt)
                continue

            # Try extending backward from chain start
            best_idx = None
            best_dist = tol_mm
            reverse_match = False
            for idx, cand in enumerate(remaining):
                d_end = math.hypot(cand.end_mm[0] - head[0], cand.end_mm[1] - head[1])
                if d_end <= best_dist:
                    best_dist = d_end
                    best_idx = idx
                    reverse_match = False
                d_start = math.hypot(cand.start_mm[0] - head[0], cand.start_mm[1] - head[1])
                if d_start <= best_dist:
                    best_dist = d_start
                    best_idx = idx
                    reverse_match = True

            if best_idx is not None:
                prv = remaining.pop(best_idx)
                chain.insert(0, _reverse_segment(prv) if reverse_match else prv)
                continue
            break

        pts = _tessellate_chain(chain)
        area, _ = poly_area_and_perimeter(pts)
        if len(pts) >= 3 and area > 1e-6:
            loops.append((area, pts, chain))

    loops.sort(key=lambda item: item[0], reverse=True)
    return loops


def run_check(design_truth: dict[str, Any], fab_data: Any) -> list[dict[str, Any]]:
    """Verify Gerber outline geometry, cutouts, and copper layer count against design truth."""
    parsed_fab, fab_index, alignment, thresholds = resolve_fab_context(fab_data)
    findings: list[dict[str, Any]] = []

    truth_pts = [(float(pt[0]), float(pt[1])) for pt in design_truth.get("board_outline_mm", [])]
    tbbox = _poly_bbox(truth_pts)
    tcx = (tbbox[0] + tbbox[2]) * 0.5
    tcy = (tbbox[1] + tbbox[3]) * 0.5

    # 1. Copper layer count check
    expected_layers = int(design_truth["meta"]["layer_count"])
    files = fab_index.get("files", {})
    top_copper = files.get("top_copper")
    bottom_copper = files.get("bottom_copper")
    inner_coppers = list(files.get("inner_coppers") or [])
    actual_layers = (1 if top_copper else 0) + (1 if bottom_copper else 0) + len(inner_coppers)

    if actual_layers != expected_layers:
        findings.append(
            make_finding(
                check_type="outline_layers",
                severity="fatal",
                layer="multi",
                x=tcx,
                y=tcy,
                bbox_mm=tbbox,
                expected=f"{expected_layers} copper layers",
                actual=f"{actual_layers} copper layers (top={bool(top_copper)}, bot={bool(bottom_copper)}, inner={len(inner_coppers)})",
                delta=abs(actual_layers - expected_layers),
                delta_unit="count",
            )
        )
    elif expected_layers >= 2 and (top_copper is None or bottom_copper is None):
        findings.append(
            make_finding(
                check_type="outline_layers",
                severity="fatal",
                layer="multi",
                x=tcx,
                y=tcy,
                bbox_mm=tbbox,
                expected="Both top_copper and bottom_copper present",
                actual=f"top_copper={top_copper}, bottom_copper={bottom_copper}",
                delta=1.0,
                delta_unit="count",
            )
        )

    # 2. Outline geometry check
    if files.get("outline") is None or (
        not parsed_fab.outline_segments and len(parsed_fab.outline_points) < 3
    ):
        findings.append(
            make_finding(
                check_type="outline_layers",
                severity="fatal",
                layer="outline",
                x=tcx,
                y=tcy,
                bbox_mm=tbbox,
                expected="Valid closed Gerber board outline polygon",
                actual="Missing or incomplete outline Gerber",
                delta=1.0,
                delta_unit="count",
            )
        )
        return findings

    fab_outer_segs: list[OutlineSegment] = []
    fab_cutout_loops: list[tuple[float, list[tuple[float, float]], list[OutlineSegment]]] = []
    if parsed_fab.outline_segments:
        fab_loops = _stitch_fab_outline_loops(parsed_fab.outline_segments, alignment)
        if fab_loops:
            _, fab_pts, fab_outer_segs = fab_loops[0]
            fab_cutout_loops = fab_loops[1:]
        else:
            fab_pts = [transform_point(pt[0], pt[1], alignment) for pt in parsed_fab.outline_points]
            if len(fab_pts) >= 2 and math.hypot(fab_pts[-1][0] - fab_pts[0][0], fab_pts[-1][1] - fab_pts[0][1]) < 1e-3:
                fab_pts = fab_pts[:-1]
            fab_outer_segs = list(parsed_fab.outline_segments)
    else:
        fab_pts = [transform_point(pt[0], pt[1], alignment) for pt in parsed_fab.outline_points]
        if len(fab_pts) >= 2 and math.hypot(fab_pts[-1][0] - fab_pts[0][0], fab_pts[-1][1] - fab_pts[0][1]) < 1e-3:
            fab_pts = fab_pts[:-1]

    fbbox = _poly_bbox(fab_pts)
    tw, th = tbbox[2] - tbbox[0], tbbox[3] - tbbox[1]
    fw, fh = fbbox[2] - fbbox[0], fbbox[3] - fbbox[1]

    outline_tol_mm = max(0.15, 2.0 * float(thresholds["drill_mm"]))
    edge_delta = max(
        abs(tbbox[0] - fbbox[0]),
        abs(tbbox[1] - fbbox[1]),
        abs(tbbox[2] - fbbox[2]),
        abs(tbbox[3] - fbbox[3]),
        abs(tw - fw),
        abs(th - fh),
    )
    if edge_delta > outline_tol_mm:
        union_bbox = (
            min(tbbox[0], fbbox[0]),
            min(tbbox[1], fbbox[1]),
            max(tbbox[2], fbbox[2]),
            max(tbbox[3], fbbox[3]),
        )
        findings.append(
            make_finding(
                check_type="outline_layers",
                severity="error",
                layer="outline",
                x=tcx,
                y=tcy,
                bbox_mm=union_bbox,
                expected=f"Outline bbox {tw:.3f} x {th:.3f} mm",
                actual=f"Gerber outline bbox {fw:.3f} x {fh:.3f} mm (max edge delta {edge_delta:.3f} mm)",
                delta=edge_delta,
                delta_unit="mm",
            )
        )

    ta, tp = poly_area_and_perimeter(truth_pts)
    fa, fp = poly_area_and_perimeter(fab_pts)
    area_pct = abs(ta - fa) / max(ta, 1e-6) * 100.0
    perim_pct = abs(tp - fp) / max(tp, 1e-6) * 100.0

    if area_pct > 1.0:
        findings.append(
            make_finding(
                check_type="outline_layers",
                severity="error",
                layer="outline",
                x=tcx,
                y=tcy,
                bbox_mm=tbbox,
                expected=f"Board area {ta:.3f} mm^2",
                actual=f"Gerber outline area {fa:.3f} mm^2 ({area_pct:.2f}% delta)",
                delta=area_pct,
                delta_unit="percent",
            )
        )

    if perim_pct > 1.0:
        findings.append(
            make_finding(
                check_type="outline_layers",
                severity="error",
                layer="outline",
                x=tcx,
                y=tcy,
                bbox_mm=tbbox,
                expected=f"Board perimeter {tp:.3f} mm",
                actual=f"Gerber outline perimeter {fp:.3f} mm ({perim_pct:.2f}% delta)",
                delta=perim_pct,
                delta_unit="percent",
            )
        )

    truth_arcs = sum(1 for seg in design_truth.get("outline_segments", []) if seg.get("type") == "arc")
    if fab_outer_segs:
        fab_arcs = sum(1 for seg in fab_outer_segs if seg.type == "arc")
        if truth_arcs > 0 and fab_arcs != truth_arcs:
            findings.append(
                make_finding(
                    check_type="outline_layers",
                    severity="warn",
                    layer="outline",
                    x=tcx,
                    y=tcy,
                    bbox_mm=tbbox,
                    expected=f"{truth_arcs} outline arc segments",
                    actual=f"{fab_arcs} Gerber outline arc segments",
                    delta=abs(truth_arcs - fab_arcs),
                    delta_unit="count",
                )
            )

    # 3. Cutouts verification
    truth_cutouts_raw = list(design_truth.get("cutouts") or [])
    if truth_cutouts_raw or fab_cutout_loops:
        t_cuts: list[dict[str, Any]] = []
        for idx, c in enumerate(truth_cutouts_raw, start=1):
            cpts = [(float(p[0]), float(p[1])) for p in (c.get("polygon_mm") or [])]
            cbbox = _poly_bbox(cpts)
            carea, _ = poly_area_and_perimeter(cpts)
            carcs = sum(1 for s in (c.get("segments") or []) if s.get("type") == "arc")
            t_cuts.append(
                {
                    "id": str(c.get("cutout_id") or f"cutout_{idx}"),
                    "bbox": cbbox,
                    "cx": (cbbox[0] + cbbox[2]) * 0.5,
                    "cy": (cbbox[1] + cbbox[3]) * 0.5,
                    "w": cbbox[2] - cbbox[0],
                    "h": cbbox[3] - cbbox[1],
                    "area": carea,
                    "arcs": carcs,
                }
            )

        f_cuts: list[dict[str, Any]] = []
        for area_f, pts_f, segs_f in fab_cutout_loops:
            cbbox = _poly_bbox(pts_f)
            f_cuts.append(
                {
                    "bbox": cbbox,
                    "cx": (cbbox[0] + cbbox[2]) * 0.5,
                    "cy": (cbbox[1] + cbbox[3]) * 0.5,
                    "w": cbbox[2] - cbbox[0],
                    "h": cbbox[3] - cbbox[1],
                    "area": area_f,
                    "arcs": sum(1 for s in segs_f if s.type == "arc"),
                }
            )

        cands: list[tuple[float, int, int]] = []
        for ti, tc in enumerate(t_cuts):
            tb = tc["bbox"]
            max_dist = max(2.0, 0.5 * max(tc["w"], tc["h"]))
            for fi, fc in enumerate(f_cuts):
                fb = fc["bbox"]
                overlaps = not (
                    tb[2] < fb[0] - 1.0
                    or fb[2] < tb[0] - 1.0
                    or tb[3] < fb[1] - 1.0
                    or fb[3] < tb[1] - 1.0
                )
                d = math.hypot(tc["cx"] - fc["cx"], tc["cy"] - fc["cy"])
                if overlaps or d <= max_dist:
                    cands.append((d, ti, fi))
        cands.sort(key=lambda item: item[0])

        used_t: set[int] = set()
        used_f: set[int] = set()
        matched_cuts: list[tuple[int, int]] = []
        for _d, ti, fi in cands:
            if ti in used_t or fi in used_f:
                continue
            used_t.add(ti)
            used_f.add(fi)
            matched_cuts.append((ti, fi))

        for ti, tc in enumerate(t_cuts):
            if ti in used_t:
                continue
            findings.append(
                make_finding(
                    check_type="outline_layers",
                    severity="error",
                    layer="outline",
                    x=tc["cx"],
                    y=tc["cy"],
                    bbox_mm=tc["bbox"],
                    expected=f"Board cutout {tc['id']} ({tc['w']:.3f} x {tc['h']:.3f} mm)",
                    actual=f"Missing board cutout {tc['id']} in Gerber outline",
                    delta=1.0,
                    delta_unit="count",
                )
            )

        for fi, fc in enumerate(f_cuts):
            if fi in used_f:
                continue
            findings.append(
                make_finding(
                    check_type="outline_layers",
                    severity="error",
                    layer="outline",
                    x=fc["cx"],
                    y=fc["cy"],
                    bbox_mm=fc["bbox"],
                    expected="No unexpected internal board cutout",
                    actual=f"Extra unexpected board cutout in Gerber outline ({fc['w']:.3f} x {fc['h']:.3f} mm)",
                    delta=1.0,
                    delta_unit="count",
                )
            )

        for ti, fi in matched_cuts:
            tc = t_cuts[ti]
            fc = f_cuts[fi]
            tb = tc["bbox"]
            fb = fc["bbox"]
            cut_edge_delta = max(
                abs(tb[0] - fb[0]),
                abs(tb[1] - fb[1]),
                abs(tb[2] - fb[2]),
                abs(tb[3] - fb[3]),
                abs(tc["w"] - fc["w"]),
                abs(tc["h"] - fc["h"]),
            )
            if cut_edge_delta > outline_tol_mm:
                findings.append(
                    make_finding(
                        check_type="outline_layers",
                        severity="error",
                        layer="outline",
                        x=tc["cx"],
                        y=tc["cy"],
                        bbox_mm=(
                            min(tb[0], fb[0]),
                            min(tb[1], fb[1]),
                            max(tb[2], fb[2]),
                            max(tb[3], fb[3]),
                        ),
                        expected=f"Cutout {tc['id']} bbox {tc['w']:.3f} x {tc['h']:.3f} mm",
                        actual=f"Gerber cutout {tc['id']} bbox {fc['w']:.3f} x {fc['h']:.3f} mm (max edge delta {cut_edge_delta:.3f} mm)",
                        delta=cut_edge_delta,
                        delta_unit="mm",
                    )
                )

            cut_area_pct = abs(tc["area"] - fc["area"]) / max(tc["area"], 1e-6) * 100.0
            if cut_area_pct > 2.0:
                findings.append(
                    make_finding(
                        check_type="outline_layers",
                        severity="error",
                        layer="outline",
                        x=tc["cx"],
                        y=tc["cy"],
                        bbox_mm=tb,
                        expected=f"Cutout {tc['id']} area {tc['area']:.3f} mm^2",
                        actual=f"Gerber cutout {tc['id']} area {fc['area']:.3f} mm^2 ({cut_area_pct:.2f}% delta)",
                        delta=cut_area_pct,
                        delta_unit="percent",
                    )
                )

            if tc["arcs"] > 0 and fc["arcs"] != tc["arcs"]:
                findings.append(
                    make_finding(
                        check_type="outline_layers",
                        severity="warn",
                        layer="outline",
                        x=tc["cx"],
                        y=tc["cy"],
                        bbox_mm=tb,
                        expected=f"Cutout {tc['id']} {tc['arcs']} arc segments",
                        actual=f"Gerber cutout {tc['id']} {fc['arcs']} arc segments",
                        delta=abs(tc["arcs"] - fc["arcs"]),
                        delta_unit="count",
                    )
                )

    return findings
