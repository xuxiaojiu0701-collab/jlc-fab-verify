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
    shape_rotated_extents,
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

    designed_paste_truth = fab_data.get("designed_paste_truth") if isinstance(fab_data, dict) else None
    paste_pads_by_id: dict[str, Any] = {}
    custom_shapes: list[dict[str, Any]] = []
    if isinstance(designed_paste_truth, dict):
        if isinstance(designed_paste_truth.get("pads_by_id"), dict):
            paste_pads_by_id = designed_paste_truth["pads_by_id"]
        if isinstance(designed_paste_truth.get("custom_shapes"), list):
            custom_shapes = designed_paste_truth["custom_shapes"]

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
            has_expected_paste = any(
                bool((paste_pads_by_id.get(str(p["pad_id"])) or {}).get("auto_paste_enabled", True))
                for p in smd_pads
            ) or any(
                isinstance(sh, dict) and sh.get("side") == side
                for sh in custom_shapes
            )
            if not has_expected_paste:
                continue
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

        if files.get(paste_key) is not None and not raw_flashes:
            expected_paste_pads = [
                p
                for p in smd_pads
                if bool((paste_pads_by_id.get(str(p["pad_id"])) or {}).get("auto_paste_enabled", True))
            ]
            if len(expected_paste_pads) >= 3:
                p0 = expected_paste_pads[0]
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
                        expected=(
                            f"Non-empty paste layer '{paste_key}' for "
                            f"{len(expected_paste_pads)} {side} in_bom SMD pads"
                        ),
                        actual=(
                            f"Empty stencil paste Gerber layer '{paste_key}' "
                            f"({files.get(paste_key)} has 0 paste apertures for "
                            f"{len(expected_paste_pads)} {side} SMD pads)"
                        ),
                        delta=len(expected_paste_pads),
                        delta_unit="count",
                    )
                )
                continue

        copper_bboxes = [pad_rotated_bbox(p) for p in smd_pads]

        # Associate custom Layer 7/8 paste shapes to the best matching SMD pad on this side
        pad_indices_by_comp: dict[str, list[int]] = defaultdict(list)
        all_pad_indices = list(range(len(smd_pads)))
        for p_idx, p in enumerate(smd_pads):
            comp_key = p.get("component_key")
            if comp_key is not None:
                pad_indices_by_comp[str(comp_key)].append(p_idx)

        assigned_custom_shapes: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for sh in custom_shapes:
            if not isinstance(sh, dict) or sh.get("side") != side:
                continue
            sb = sh.get("bbox_mm")
            if not isinstance(sb, (list, tuple)) or len(sb) != 4:
                continue
            sx0, sy0, sx1, sy1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])
            scx = float(sh.get("cx_mm", (sx0 + sx1) * 0.5))
            scy = float(sh.get("cy_mm", (sy0 + sy1) * 0.5))
            sh_comp = sh.get("component_key")
            cand_indices = (
                pad_indices_by_comp.get(str(sh_comp), [])
                if sh_comp is not None
                else all_pad_indices
            )
            best_p_idx: int | None = None
            best_score: tuple[float, float] = (-1.0, float("-inf"))
            for p_idx in cand_indices:
                cpx0, cpy0, cpx1, cpy1 = copper_bboxes[p_idx]
                exp_overlaps = not (
                    sx1 < cpx0 - 0.25
                    or cpx1 + 0.25 < sx0
                    or sy1 < cpy0 - 0.25
                    or cpy1 + 0.25 < sy0
                )
                center_near = (
                    cpx0 - 0.35 <= scx <= cpx1 + 0.35
                    and cpy0 - 0.35 <= scy <= cpy1 + 0.35
                )
                if not (exp_overlaps or center_near):
                    continue
                ix = max(0.0, min(sx1, cpx1) - max(sx0, cpx0))
                iy = max(0.0, min(sy1, cpy1) - max(sy0, cpy0))
                p = smd_pads[p_idx]
                dist = math.hypot(scx - float(p["x_mm"]), scy - float(p["y_mm"]))
                score = (ix * iy, -dist)
                if score > best_score:
                    best_score = score
                    best_p_idx = p_idx
            if best_p_idx is not None:
                assigned_custom_shapes[best_p_idx].append(sh)

        # Build designed paste expectation & matching bbox for each pad
        pad_targets: list[dict[str, Any]] = []
        match_bboxes: list[tuple[float, float, float, float]] = []
        for p_idx, pad in enumerate(smd_pads):
            px, py = float(pad["x_mm"]), float(pad["y_mm"])
            cb = copper_bboxes[p_idx]
            pad_meta = paste_pads_by_id.get(str(pad["pad_id"]))
            auto_enabled = bool(pad_meta.get("auto_paste_enabled", True)) if isinstance(pad_meta, dict) else True
            paste_exp_mm = float(pad_meta.get("paste_expansion_mm", 0.0)) if isinstance(pad_meta, dict) else 0.0
            pad_custom = assigned_custom_shapes.get(p_idx, [])
            paste_intentionally_disabled = (not auto_enabled) and (not pad_custom)
            has_designed_override = bool(pad_custom) or (auto_enabled and abs(paste_exp_mm) > 1e-4)

            if has_designed_override:
                boxes: list[tuple[float, float, float, float]] = []
                exp_area = 0.0
                cx_num = 0.0
                cy_num = 0.0
                w_sum = 0.0

                if auto_enabled:
                    base_w = float(pad["width_mm"])
                    base_h = float(pad["height_mm"])
                    ew_raw = max(1e-4, base_w + 2.0 * paste_exp_mm)
                    eh_raw = max(1e-4, base_h + 2.0 * paste_exp_mm)
                    params_copy = dict(pad.get("shape_params") or {})
                    if "corner_radius_mm" in params_copy and params_copy["corner_radius_mm"] is not None:
                        params_copy["corner_radius_mm"] = max(
                            0.0,
                            min(
                                float(params_copy["corner_radius_mm"]) + paste_exp_mm,
                                ew_raw * 0.5,
                                eh_raw * 0.5,
                            ),
                        )
                    if "chamfer_mm" in params_copy and params_copy["chamfer_mm"] is not None:
                        params_copy["chamfer_mm"] = max(
                            0.0,
                            min(
                                float(params_copy["chamfer_mm"]) + paste_exp_mm,
                                ew_raw * 0.5,
                                eh_raw * 0.5,
                            ),
                        )
                    pad_copy = dict(pad)
                    pad_copy["width_mm"] = ew_raw
                    pad_copy["height_mm"] = eh_raw
                    pad_copy["shape_params"] = params_copy
                    ew_a, eh_a = shape_rotated_extents(
                        ew_raw,
                        eh_raw,
                        float(pad.get("rotation_deg", 0.0)),
                        shape=str(pad.get("shape") or "rect"),
                        shape_params=params_copy,
                    )
                    boxes.append((px - ew_a * 0.5, py - eh_a * 0.5, px + ew_a * 0.5, py + eh_a * 0.5))
                    auto_area = pad_area_mm2(pad_copy)
                    w_auto = max(auto_area, 1e-9)
                    exp_area += auto_area
                    cx_num += px * w_auto
                    cy_num += py * w_auto
                    w_sum += w_auto

                for sh in pad_custom:
                    sb = sh["bbox_mm"]
                    sb_t = (float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3]))
                    boxes.append(sb_t)
                    sh_area = max(0.0, float(sh.get("area_mm2") or 0.0))
                    w_sh = max(sh_area, 1e-9)
                    exp_area += sh_area
                    cx_num += float(sh.get("cx_mm", (sb_t[0] + sb_t[2]) * 0.5)) * w_sh
                    cy_num += float(sh.get("cy_mm", (sb_t[1] + sb_t[3]) * 0.5)) * w_sh
                    w_sum += w_sh

                exp_bbox = (
                    min(b[0] for b in boxes),
                    min(b[1] for b in boxes),
                    max(b[2] for b in boxes),
                    max(b[3] for b in boxes),
                )
                ecx = cx_num / w_sum if w_sum > 0.0 else px
                ecy = cy_num / w_sum if w_sum > 0.0 else py
            else:
                exp_bbox = cb
                ecx, ecy = px, py
                exp_area = pad_area_mm2(pad)

            pad_targets.append(
                {
                    "exp_bbox": exp_bbox,
                    "ecx": ecx,
                    "ecy": ecy,
                    "exp_area": exp_area,
                    "paste_intentionally_disabled": paste_intentionally_disabled,
                    "has_designed_override": has_designed_override,
                }
            )
            match_bboxes.append(
                (
                    min(cb[0], exp_bbox[0]),
                    min(cb[1], exp_bbox[1]),
                    max(cb[2], exp_bbox[2]),
                    max(cb[3], exp_bbox[3]),
                )
            )

        pad_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        for p_idx, (mpx0, mpy0, mpx1, mpy1) in enumerate(match_bboxes):
            for cell in _grid_cells(mpx0 - 0.1, mpy0 - 0.1, mpx1 + 0.1, mpy1 + 0.1):
                pad_grid[cell].append(p_idx)

        assigned_flashes: dict[int, list[tuple[GerberFlash, tuple[float, float, float, float, float, float]]]] = defaultdict(list)

        for fl in raw_flashes:
            xf = transform_flash_bbox(fl, alignment)
            fcx, fcy, fx0, fy0, fx1, fy1 = xf
            cand_pads: set[int] = set()
            for cell in _grid_cells(fx0 - 0.1, fy0 - 0.1, fx1 + 0.1, fy1 + 0.1):
                cand_pads.update(pad_grid.get(cell, ()))

            best_pad_idx: int | None = None
            best_score: tuple[float, float] = (-1.0, float("-inf"))
            for p_idx in cand_pads:
                mpx0, mpy0, mpx1, mpy1 = match_bboxes[p_idx]
                exp_overlaps = not (
                    fx1 < mpx0 - 0.05
                    or mpx1 + 0.05 < fx0
                    or fy1 < mpy0 - 0.05
                    or mpy1 + 0.05 < fy0
                )
                center_near = (
                    mpx0 - 0.10 <= fcx <= mpx1 + 0.10
                    and mpy0 - 0.10 <= fcy <= mpy1 + 0.10
                )
                if not (exp_overlaps or center_near):
                    continue
                ix = max(0.0, min(fx1, mpx1) - max(fx0, mpx0))
                iy = max(0.0, min(fy1, mpy1) - max(fy0, mpy0))
                inter_area = ix * iy
                tgt = pad_targets[p_idx]
                dist = math.hypot(fcx - tgt["ecx"], fcy - tgt["ecy"])
                # Maximize intersection area, then minimize center distance
                score = (inter_area, -dist)
                if score > best_score:
                    best_score = score
                    best_pad_idx = p_idx

            if best_pad_idx is not None:
                assigned_flashes[best_pad_idx].append((fl, xf))

        for p_idx, pad in enumerate(smd_pads):
            px, py = float(pad["x_mm"]), float(pad["y_mm"])
            tgt = pad_targets[p_idx]
            ex0, ey0, ex1, ey1 = tgt["exp_bbox"]
            ecx, ecy = tgt["ecx"], tgt["ecy"]
            exp_area = tgt["exp_area"]
            has_designed_override = tgt["has_designed_override"]
            ew = ex1 - ex0
            eh = ey1 - ey0
            nets = [pad["net_name"]] if pad.get("net_name") else []
            des = [pad["designator"]] if pad.get("designator") else []
            pids = [str(pad["pad_id"])]

            matched = assigned_flashes.get(p_idx, [])
            if not matched:
                if tgt["paste_intentionally_disabled"]:
                    continue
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
                        bbox_mm=copper_bboxes[p_idx],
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

            if tgt["paste_intentionally_disabled"]:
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
                        bbox_mm=(min(ex0, fx0), min(ey0, fy0), max(ex1, fx1), max(ey1, fy1)),
                        expected=f"No stencil paste opening for paste-disabled pad {pad.get('designator')}:{pad.get('pad_number')}",
                        actual=f"Unexpected stencil paste opening on {paste_key} ({len(matched)} aperture(s)) for paste-disabled pad",
                        delta=float(len(matched)),
                        delta_unit="count",
                    )
                )
                continue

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
            center_dist = math.hypot(wcx - ecx, wcy - ecy)

            overhang = max(0.0, ex0 - fx0, ey0 - fy0, fx1 - ex1, fy1 - ey1)
            ref_label = "designed paste" if has_designed_override else "pad"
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
                        bbox_mm=(min(ex0, fx0), min(ey0, fy0), max(ex1, fx1), max(ey1, fy1)),
                        expected=f"Stencil within {ref_label} bbox +/- {stencil_tol:.3f} mm",
                        actual=f"Stencil opening overhangs {ref_label} edge by {overhang:.3f} mm",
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
                            bbox_mm=(min(ex0, fx0), min(ey0, fy0), max(ex1, fx1), max(ey1, fy1)),
                            expected=f"Stencil center ({ecx:.3f}, {ecy:.3f})",
                            actual=f"Stencil center ({wcx:.3f}, {wcy:.3f}) offset {center_dist:.3f} mm",
                            delta=center_dist,
                            delta_unit="mm",
                        )
                    )

            ratio_pct = total_paste_area / max(exp_area, 1e-6) * 100.0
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
                        bbox_mm=(min(ex0, fx0), min(ey0, fy0), max(ex1, fx1), max(ey1, fy1)),
                        expected="Stencil/pad area ratio within [60%, 115%]",
                        actual=f"Stencil/pad area ratio {ratio_pct:.1f}% ({len(matched)} aperture(s))",
                        delta=ratio_pct,
                        delta_unit="percent",
                    )
                )

    return findings
