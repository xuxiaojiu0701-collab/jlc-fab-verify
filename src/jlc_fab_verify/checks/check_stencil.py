"""SMD stencil aperture position and area-ratio check (Phase 2)."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from ..fab_parser import GerberFlash
from ._common import (
    make_finding,
    pad_area_mm2,
    pad_rotated_bbox,
    resolve_fab_context,
    transform_flash_bbox,
)

GRID_CELL_MM = 2.0


def _grid_cells(x0: float, y0: float, x1: float, y1: float) -> list[tuple[int, int]]:
    ix0 = int(math.floor(x0 / GRID_CELL_MM))
    ix1 = int(math.floor(x1 / GRID_CELL_MM))
    iy0 = int(math.floor(y0 / GRID_CELL_MM))
    iy1 = int(math.floor(y1 / GRID_CELL_MM))
    return [(ix, iy) for ix in range(ix0, ix1 + 1) for iy in range(iy0, iy1 + 1)]


def run_check(design_truth: dict[str, Any], fab_data: Any) -> list[dict[str, Any]]:
    """Verify paste layer apertures against in_bom SMD pads (with grid aggregation)."""
    parsed_fab, fab_index, alignment, thresholds = resolve_fab_context(fab_data)
    stencil_tol = float(thresholds["stencil_mm"])
    files = fab_index.get("files", {})
    findings: list[dict[str, Any]] = []

    bom_status_by_comp = {
        str(comp["component_key"]): str(comp.get("bom_status", "unknown"))
        for comp in design_truth.get("components", [])
    }

    for side, paste_key in (("top", "top_paste"), ("bottom", "bottom_paste")):
        smd_pads = [
            p
            for p in design_truth.get("pads", [])
            if p.get("layer") == side
            and float(p.get("hole_diameter_mm") or 0.0) == 0.0
            and p.get("component_key") is not None
            and bom_status_by_comp.get(str(p["component_key"])) == "in_bom"
        ]
        if not smd_pads:
            continue

        raw_flashes = parsed_fab.flashes_by_layer.get(paste_key, [])
        if files.get(paste_key) is None and not raw_flashes:
            p0 = smd_pads[0]
            pb = pad_rotated_bbox(p0)
            findings.append(
                make_finding(
                    check_type="stencil",
                    severity="error",
                    layer=side,
                    net_names=[p0["net_name"]] if p0.get("net_name") else [],
                    designators=[p0["designator"]] if p0.get("designator") else [],
                    pcb_primitive_ids=[str(p0["pad_id"])],
                    x=float(p0["x_mm"]),
                    y=float(p0["y_mm"]),
                    bbox_mm=pb,
                    expected=f"Paste layer '{paste_key}' for {len(smd_pads)} {side} in_bom SMD pads",
                    actual=f"Missing stencil paste Gerber layer '{paste_key}'",
                    delta=len(smd_pads),
                    delta_unit="count",
                )
            )
            continue

        pad_bboxes = [pad_rotated_bbox(p) for p in smd_pads]
        pad_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        for p_idx, (px0, py0, px1, py1) in enumerate(pad_bboxes):
            for cell in _grid_cells(px0 - 0.1, py0 - 0.1, px1 + 0.1, py1 + 0.1):
                pad_grid[cell].append(p_idx)

        assigned_flashes: dict[int, list[tuple[GerberFlash, tuple[float, float, float, float, float, float]]]] = defaultdict(list)

        for fl in raw_flashes:
            xf = transform_flash_bbox(fl, alignment)
            fcx, fcy, fx0, fy0, fx1, fy1 = xf
            cand_pads: set[int] = set()
            for cell in _grid_cells(fx0 - 0.1, fy0 - 0.1, fx1 + 0.1, fy1 + 0.1):
                cand_pads.update(pad_grid.get(cell, ()))

            best_pad_idx: int | None = None
            best_score: tuple[float, float] = (-1.0, float("inf"))
            for p_idx in cand_pads:
                px0, py0, px1, py1 = pad_bboxes[p_idx]
                exp_overlaps = not (
                    fx1 < px0 - 0.05
                    or px1 + 0.05 < fx0
                    or fy1 < py0 - 0.05
                    or py1 + 0.05 < fy0
                )
                center_near = (
                    px0 - 0.10 <= fcx <= px1 + 0.10
                    and py0 - 0.10 <= fcy <= py1 + 0.10
                )
                if not (exp_overlaps or center_near):
                    continue
                ix = max(0.0, min(fx1, px1) - max(fx0, px0))
                iy = max(0.0, min(fy1, py1) - max(fy0, py0))
                inter_area = ix * iy
                p = smd_pads[p_idx]
                dist = math.hypot(fcx - float(p["x_mm"]), fcy - float(p["y_mm"]))
                # Maximize intersection area, then minimize center distance
                score = (inter_area, -dist)
                if score > best_score:
                    best_score = score
                    best_pad_idx = p_idx

            if best_pad_idx is not None:
                assigned_flashes[best_pad_idx].append((fl, xf))

        for p_idx, pad in enumerate(smd_pads):
            px, py = float(pad["x_mm"]), float(pad["y_mm"])
            px0, py0, px1, py1 = pad_bboxes[p_idx]
            ew = px1 - px0
            eh = py1 - py0
            nets = [pad["net_name"]] if pad.get("net_name") else []
            des = [pad["designator"]] if pad.get("designator") else []
            pids = [str(pad["pad_id"])]

            matched = assigned_flashes.get(p_idx, [])
            if not matched:
                findings.append(
                    make_finding(
                        check_type="stencil",
                        severity="error",
                        layer=side,
                        net_names=nets,
                        designators=des,
                        pcb_primitive_ids=pids,
                        x=px,
                        y=py,
                        bbox_mm=(px0, py0, px1, py1),
                        expected=f"Stencil paste opening for {pad.get('designator')}:{pad.get('pad_number')}",
                        actual=f"Missing stencil paste opening on {paste_key}",
                        delta=1.0,
                        delta_unit="count",
                    )
                )
                continue

            fx0 = min(xf[2] for _, xf in matched)
            fy0 = min(xf[3] for _, xf in matched)
            fx1 = max(xf[4] for _, xf in matched)
            fy1 = max(xf[5] for _, xf in matched)

            total_paste_area = 0.0
            sum_wx = 0.0
            sum_wy = 0.0
            w_norm = 0.0
            for fl, (fcx, fcy, _ax0, _ay0, _ax1, _ay1) in matched:
                area = (
                    fl.area_mm2
                    if fl.area_mm2 is not None
                    else max(0.0, float(fl.width_mm) * float(fl.height_mm))
                )
                w_item = max(area, 1e-9)
                total_paste_area += area
                sum_wx += fcx * w_item
                sum_wy += fcy * w_item
                w_norm += w_item

            wcx = sum_wx / w_norm
            wcy = sum_wy / w_norm
            center_dist = math.hypot(wcx - px, wcy - py)

            overhang = max(0.0, px0 - fx0, py0 - fy0, fx1 - px1, fy1 - py1)
            if overhang > stencil_tol:
                findings.append(
                    make_finding(
                        check_type="stencil",
                        severity="error",
                        layer=side,
                        net_names=nets,
                        designators=des,
                        pcb_primitive_ids=pids,
                        x=px,
                        y=py,
                        bbox_mm=(min(px0, fx0), min(py0, fy0), max(px1, fx1), max(py1, fy1)),
                        expected=f"Stencil within pad bbox +/- {stencil_tol:.3f} mm",
                        actual=f"Stencil opening overhangs pad edge by {overhang:.3f} mm",
                        delta=overhang,
                        delta_unit="mm",
                    )
                )
            elif len(matched) == 1 and matched[0][0].shape != "region":
                offset_limit = max(stencil_tol, 0.25 * min(ew, eh))
                if center_dist > offset_limit:
                    findings.append(
                        make_finding(
                            check_type="stencil",
                            severity="error",
                            layer=side,
                            net_names=nets,
                            designators=des,
                            pcb_primitive_ids=pids,
                            x=px,
                            y=py,
                            bbox_mm=(min(px0, fx0), min(py0, fy0), max(px1, fx1), max(py1, fy1)),
                            expected=f"Stencil center ({px:.3f}, {py:.3f})",
                            actual=f"Stencil center ({wcx:.3f}, {wcy:.3f}) offset {center_dist:.3f} mm",
                            delta=center_dist,
                            delta_unit="mm",
                        )
                    )

            ratio_pct = total_paste_area / max(pad_area_mm2(pad), 1e-6) * 100.0
            if ratio_pct < 60.0 or ratio_pct > 115.0:
                findings.append(
                    make_finding(
                        check_type="stencil",
                        severity="warn",
                        layer=side,
                        net_names=nets,
                        designators=des,
                        pcb_primitive_ids=pids,
                        x=px,
                        y=py,
                        bbox_mm=(min(px0, fx0), min(py0, fy0), max(px1, fx1), max(py1, fy1)),
                        expected="Stencil/pad area ratio within [60%, 115%]",
                        actual=f"Stencil/pad area ratio {ratio_pct:.1f}% ({len(matched)} aperture(s))",
                        delta=ratio_pct,
                        delta_unit="percent",
                    )
                )

    return findings
