"""Pad copper vs solder mask opening consistency check (Phase 2)."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from ._common import (
    make_finding,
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


def _bboxes_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    pad_tol: float = 0.0,
) -> bool:
    return not (
        a[2] < b[0] - pad_tol
        or b[2] < a[0] - pad_tol
        or a[3] < b[1] - pad_tol
        or b[3] < a[1] - pad_tol
    )


def run_check(design_truth: dict[str, Any], fab_data: Any) -> list[dict[str, Any]]:
    """Verify pad copper alignment, solder mask coverage, and bridging risk."""
    parsed_fab, fab_index, alignment, thresholds = resolve_fab_context(fab_data)
    mask_tol = float(thresholds["pad_mask_mm"])
    files = fab_index.get("files", {})
    findings: list[dict[str, Any]] = []

    for side, mask_key in (("top", "top_mask"), ("bottom", "bottom_mask")):
        side_pads = [
            p
            for p in design_truth.get("pads", [])
            if p.get("layer") in {side, "multi"}
            and (bool(p.get("is_plated", False)) or float(p.get("hole_diameter_mm") or 0.0) == 0.0)
        ]
        if not side_pads:
            continue

        raw_flashes = parsed_fab.flashes_by_layer.get(mask_key, [])
        if files.get(mask_key) is None and not raw_flashes:
            p0 = side_pads[0]
            pb = pad_rotated_bbox(p0)
            findings.append(
                make_finding(
                    check_type="pad_mask",
                    severity="fatal",
                    layer=side,
                    net_names=[p0["net_name"]] if p0.get("net_name") else [],
                    designators=[p0["designator"]] if p0.get("designator") else [],
                    pcb_primitive_ids=[str(p0["pad_id"])],
                    x=float(p0["x_mm"]),
                    y=float(p0["y_mm"]),
                    bbox_mm=pb,
                    expected=f"Solder mask layer '{mask_key}' for {len(side_pads)} {side} pads",
                    actual=f"Missing solder mask Gerber layer '{mask_key}'",
                    delta=len(side_pads),
                    delta_unit="count",
                )
            )
            continue

        if files.get(mask_key) is not None and not raw_flashes and len(side_pads) >= 3:
            p0 = side_pads[0]
            pb = pad_rotated_bbox(p0)
            findings.append(
                make_finding(
                    check_type="pad_mask",
                    severity="fatal",
                    layer=side,
                    net_names=[p0["net_name"]] if p0.get("net_name") else [],
                    designators=[p0["designator"]] if p0.get("designator") else [],
                    pcb_primitive_ids=[str(p0["pad_id"])],
                    x=float(p0["x_mm"]),
                    y=float(p0["y_mm"]),
                    bbox_mm=pb,
                    expected=f"Non-empty solder mask layer '{mask_key}' for {len(side_pads)} {side} pads",
                    actual=(
                        f"Empty solder mask Gerber layer '{mask_key}' "
                        f"({files.get(mask_key)} has 0 mask openings for {len(side_pads)} {side} pads)"
                    ),
                    delta=len(side_pads),
                    delta_unit="count",
                )
            )
            continue

        xf_flashes: list[tuple[float, float, float, float, float, float]] = []
        flash_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        for idx, fl in enumerate(raw_flashes):
            item = transform_flash_bbox(fl, alignment)
            xf_flashes.append(item)
            _, _, fx0, fy0, fx1, fy1 = item
            for cell in _grid_cells(fx0 - 0.01, fy0 - 0.01, fx1 + 0.01, fy1 + 0.01):
                flash_grid[cell].append(idx)

        pad_bboxes: list[tuple[float, float, float, float]] = []
        pad_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        for p_idx, pad in enumerate(side_pads):
            pb = pad_rotated_bbox(pad)
            pad_bboxes.append(pb)
            for cell in _grid_cells(*pb):
                pad_grid[cell].append(p_idx)

        reported_bridges: set[tuple[str, str]] = set()

        for p_idx, pad in enumerate(side_pads):
            px, py = float(pad["x_mm"]), float(pad["y_mm"])
            pb = pad_bboxes[p_idx]
            px0, py0, px1, py1 = pb
            nets = [pad["net_name"]] if pad.get("net_name") else []
            des = [pad["designator"]] if pad.get("designator") else []
            pids = [str(pad["pad_id"])]

            cand_indices: set[int] = set()
            for cell in _grid_cells(*pb):
                cand_indices.update(flash_grid.get(cell, ()))

            ov_flashes: list[tuple[float, float, tuple[float, float, float, float, float, float]]] = []
            for f_idx in cand_indices:
                fcx, fcy, fx0, fy0, fx1, fy1 = xf_flashes[f_idx]
                ox = min(px1, fx1) - max(px0, fx0)
                oy = min(py1, fy1) - max(py0, fy0)
                if ox > 1e-6 and oy > 1e-6:
                    d = math.hypot(fcx - px, fcy - py)
                    ov_flashes.append((ox * oy, d, xf_flashes[f_idx]))

            if not ov_flashes:
                findings.append(
                    make_finding(
                        check_type="pad_mask",
                        severity="fatal",
                        layer=side,
                        net_names=nets,
                        designators=des,
                        pcb_primitive_ids=pids,
                        x=px,
                        y=py,
                        bbox_mm=pb,
                        expected=f"Solder mask opening on {side}_mask for pad {pad.get('designator')}:{pad.get('pad_number')}",
                        actual="Solder mask completely covers pad (no matching mask opening)",
                        delta=1.0,
                        delta_unit="count",
                    )
                )
                continue

            # Aggregate windowed/split solder-mask openings (e.g., thermal pads with multiple sub-windows)
            ov_flashes.sort(key=lambda item: (item[0], -item[1]), reverse=True)
            best_dist = ov_flashes[0][1]
            best_f = ov_flashes[0][2]
            is_windowed_opening = False
            if len(ov_flashes) >= 2:
                pad_w = max(0.0, px1 - px0)
                pad_h = max(0.0, py1 - py0)
                pad_area = pad_w * pad_h
                covered_area = min(pad_area, sum(item[0] for item in ov_flashes)) if pad_area > 0.0 else 0.0
                ux0 = min(item[2][2] for item in ov_flashes)
                uy0 = min(item[2][3] for item in ov_flashes)
                ux1 = max(item[2][4] for item in ov_flashes)
                uy1 = max(item[2][5] for item in ov_flashes)
                ucx = (ux0 + ux1) * 0.5
                ucy = (uy0 + uy1) * 0.5
                union_margin = min(px0 - ux0, ux1 - px1, py0 - uy0, uy1 - py1)
                inset_tol = max(mask_tol * 2.5, 0.35 * min(pad_w, pad_h))
                if (
                    pad_area > 0.0
                    and covered_area >= 0.45 * pad_area
                    and math.hypot(ucx - px, ucy - py) <= max(mask_tol, 0.25 * max(pad_w, pad_h))
                    and union_margin >= -inset_tol
                ):
                    is_windowed_opening = True
                    best_f = (ucx, ucy, ux0, uy0, ux1, uy1)
                    best_dist = math.hypot(ucx - px, ucy - py)

            fcx, fcy, fx0, fy0, fx1, fy1 = best_f
            neighbor_indices: set[int] = set()
            for cell in _grid_cells(fx0, fy0, fx1, fy1):
                neighbor_indices.update(pad_grid.get(cell, ()))

            if not is_windowed_opening:
                min_exp = min(px0 - fx0, fx1 - px1, py0 - fy0, fy1 - py1)
                p_net = pad.get("net_name")
                is_same_net_gang = False
                if min_exp >= -mask_tol and p_net:
                    for q_idx in neighbor_indices:
                        if q_idx == p_idx:
                            continue
                        q = side_pads[q_idx]
                        if q.get("net_name") == p_net:
                            qb = pad_bboxes[q_idx]
                            if (min(fx1, qb[2]) - max(fx0, qb[0]) > 1e-6) and (
                                min(fy1, qb[3]) - max(fy0, qb[1]) > 1e-6
                            ):
                                is_same_net_gang = True
                                break

                if best_dist > mask_tol and not is_same_net_gang:
                    findings.append(
                        make_finding(
                            check_type="pad_mask",
                            severity="error",
                            layer=side,
                            net_names=nets,
                            designators=des,
                            pcb_primitive_ids=pids,
                            x=px,
                            y=py,
                            bbox_mm=(min(px0, fx0), min(py0, fy0), max(px1, fx1), max(py1, fy1)),
                            expected=f"Mask opening center ({px:.3f}, {py:.3f})",
                            actual=f"Mask opening center ({fcx:.3f}, {fcy:.3f}) offset {best_dist:.3f} mm",
                            delta=best_dist,
                            delta_unit="mm",
                        )
                    )

                if min_exp < -mask_tol:
                    encroach = abs(min_exp)
                    findings.append(
                        make_finding(
                            check_type="pad_mask",
                            severity="error",
                            layer=side,
                            net_names=nets,
                            designators=des,
                            pcb_primitive_ids=pids,
                            x=px,
                            y=py,
                            bbox_mm=pb,
                            expected=f"Mask opening covers pad (margin >= -{mask_tol:.3f} mm)",
                            actual=f"Solder mask encroaches on copper pad by {encroach:.3f} mm",
                            delta=encroach,
                            delta_unit="mm",
                        )
                    )
            else:
                p_net = pad.get("net_name")

            # Over-opening bridging check against neighboring different-net pads
            bridge_flashes = [item[2] for item in ov_flashes] if is_windowed_opening else [best_f]
            for q_idx in neighbor_indices:
                if q_idx == p_idx:
                    continue
                q = side_pads[q_idx]
                q_net = q.get("net_name")
                if p_net and q_net:
                    if p_net == q_net:
                        continue
                elif (not p_net) and (not q_net):
                    if pad.get("designator") and pad.get("designator") == q.get("designator"):
                        continue

                qb = pad_bboxes[q_idx]
                # Skip pairs whose copper pads intentionally overlap in design truth
                if _bboxes_overlap(pb, qb):
                    continue

                max_ov_mm = 0.0
                bridge_bbox: tuple[float, float, float, float] | None = None
                for _, _, bfx0, bfy0, bfx1, bfy1 in bridge_flashes:
                    ox = min(bfx1, qb[2]) - max(bfx0, qb[0])
                    oy = min(bfy1, qb[3]) - max(bfy0, qb[1])
                    if ox > 0.005 and oy > 0.005:
                        ov_mm = min(ox, oy)
                        if ov_mm > max_ov_mm:
                            max_ov_mm = ov_mm
                            bridge_bbox = (
                                min(bfx0, qb[0]),
                                min(bfy0, qb[1]),
                                max(bfx1, qb[2]),
                                max(bfy1, qb[3]),
                            )
                if max_ov_mm > 0.0 and bridge_bbox is not None:
                    pair_key = tuple(sorted((str(pad["pad_id"]), str(q["pad_id"]))))
                    if pair_key in reported_bridges:
                        continue
                    reported_bridges.add(pair_key)
                    bridge_nets = [n for n in (p_net, q_net) if n]
                    bridge_des = [d for d in (pad.get("designator"), q.get("designator")) if d]
                    findings.append(
                        make_finding(
                            check_type="pad_mask",
                            severity="error",
                            layer=side,
                            net_names=list(dict.fromkeys(bridge_nets)),
                            designators=list(dict.fromkeys(bridge_des)),
                            pcb_primitive_ids=[str(pad["pad_id"]), str(q["pad_id"])],
                            x=px,
                            y=py,
                            bbox_mm=bridge_bbox,
                            expected="Mask opening isolated from adjacent different-net pads",
                            actual=f"Mask over-opening bridges to {q.get('designator')}:{q.get('pad_number')} by {max_ov_mm:.3f} mm",
                            delta=max_ov_mm,
                            delta_unit="mm",
                        )
                    )

    return findings
