"""Shared Gerber copper rasterization utilities for PNG, SVG, and interactive HTML outputs."""

from __future__ import annotations

import base64
import io
from typing import Any

import numpy as np
from PIL import Image

from .aligner import transform_point
from .checks.check_connectivity import _render_copper_layer_1bit
from .fab_parser import GerberDrawOp

_INNER_COPPER_PALETTE: tuple[tuple[int, int, int], ...] = (
    (245, 158, 11),   # inner1 #f59e0b golden copper
    (234, 179, 8),    # inner2 #eab308 warm gold
    (16, 185, 129),   # inner3 #10b981 emerald
    (6, 182, 212),    # inner4 #06b6d4 cyan
    (59, 130, 246),   # inner5 #3b82f6 blue
    (236, 72, 153),   # inner6 #ec4899 pink
    (132, 204, 22),   # inner7 #84cc16 lime
    (249, 115, 22),   # inner8 #f97316 orange
)
COPPER_LAYER_COLORS: dict[str, tuple[int, int, int]] = {
    "top": (234, 118, 42),      # #ea762a PCB copper-amber
    "bottom": (168, 85, 247),   # #a855f7 violet-copper
    **{
        f"inner{idx}": _INNER_COPPER_PALETTE[(idx - 1) % len(_INNER_COPPER_PALETTE)]
        for idx in range(1, 15)
    },
}
DEFAULT_COPPER_COLOR: tuple[int, int, int] = (245, 158, 11)
SECONDARY_BOTTOM_COLOR: tuple[int, int, int] = (99, 102, 241)


def get_copper_layer_color(layer_name: str) -> tuple[int, int, int]:
    """Return a high-contrast RGB color for top, bottom, or arbitrary inner<N> copper layers."""
    key = str(layer_name or "").strip().lower()
    if key in COPPER_LAYER_COLORS:
        return COPPER_LAYER_COLORS[key]
    if key.startswith("inner") and key[5:].isdigit():
        idx = int(key[5:])
        if idx >= 1:
            return _INNER_COPPER_PALETTE[(idx - 1) % len(_INNER_COPPER_PALETTE)]
    return DEFAULT_COPPER_COLOR


def extract_board_polygons(
    design_truth: dict[str, Any],
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]:
    """Extract outer board outline and internal cutouts from design_truth in mm."""
    outline = [
        (float(p[0]), float(p[1]))
        for p in (design_truth.get("board_outline_mm") or [])
        if isinstance(p, (list, tuple)) and len(p) >= 2
    ]
    cutouts: list[list[tuple[float, float]]] = []
    for item in design_truth.get("cutouts") or []:
        raw_pts = item.get("polygon_mm") if isinstance(item, dict) else item
        if not isinstance(raw_pts, list):
            continue
        pts = [
            (float(p[0]), float(p[1]))
            for p in raw_pts
            if isinstance(p, (list, tuple)) and len(p) >= 2
        ]
        if len(pts) >= 3:
            cutouts.append(pts)
    return outline, cutouts


def _filter_ops_for_view(
    ops: list[GerberDrawOp],
    alignment: dict[str, Any],
    view_bounds_mm: tuple[float, float, float, float],
    pad_mm: float = 1.0,
) -> list[GerberDrawOp]:
    """Filter GerberDrawOps overlapping view_bounds_mm while preserving draw order."""
    vx0, vy0, vx1, vy1 = view_bounds_mm
    kept: list[GerberDrawOp] = []
    for op in ops:
        kind = op.kind
        if kind == "flash":
            cx, cy = transform_point(op.x0_mm, op.y0_mm, alignment)
            r = max(op.width_mm, op.height_mm) * 0.5 + pad_mm
            if cx + r >= vx0 and cx - r <= vx1 and cy + r >= vy0 and cy - r <= vy1:
                kept.append(op)
        elif kind == "line":
            ax, ay = transform_point(op.x0_mm, op.y0_mm, alignment)
            bx, by = transform_point(op.x1_mm, op.y1_mm, alignment)
            r = op.width_mm * 0.5 + pad_mm
            if (
                max(ax, bx) + r >= vx0
                and min(ax, bx) - r <= vx1
                and max(ay, by) + r >= vy0
                and min(ay, by) - r <= vy1
            ):
                kept.append(op)
        elif kind == "arc" and op.points_mm:
            pts = [transform_point(px, py, alignment) for px, py in op.points_mm]
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            r = op.width_mm * 0.5 + pad_mm
            if (
                max(xs) + r >= vx0
                and min(xs) - r <= vx1
                and max(ys) + r >= vy0
                and min(ys) - r <= vy1
            ):
                kept.append(op)
        elif kind == "region" and op.contours_mm:
            pts = [
                transform_point(px, py, alignment)
                for contour in op.contours_mm
                for px, py in contour
            ]
            if not pts:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            if (
                max(xs) + pad_mm >= vx0
                and min(xs) - pad_mm <= vx1
                and max(ys) + pad_mm >= vy0
                and min(ys) - pad_mm <= vy1
            ):
                kept.append(op)
        elif kind == "composite":
            cx, cy = transform_point(op.x0_mm, op.y0_mm, alignment)
            r = max(op.width_mm, op.height_mm) * 0.5 + pad_mm
            if cx + r >= vx0 and cx - r <= vx1 and cy + r >= vy0 and cy - r <= vy1:
                kept.append(op)
    return kept


def render_copper_mask_for_viewport(
    parsed_fab: Any | None,
    layer_name: str,
    design_truth: dict[str, Any],
    alignment: dict[str, Any],
    *,
    bounds: tuple[float, float, float, float],
    scale: float,
    margin_px: int,
    width_px: int,
    height_px: int,
    top_offset_px: int = 0,
    filter_to_view: bool = True,
) -> np.ndarray | None:
    """Render a boolean copper mask aligned pixel-for-pixel with PIL/SVG viewports."""
    if parsed_fab is None or width_px <= 0 or scale <= 0.0:
        return None
    avail_h = height_px - top_offset_px
    if avail_h <= 0:
        return None

    copper_ops = getattr(parsed_fab, "copper_ops_by_layer", None) or {}
    if layer_name not in copper_ops:
        return None
    ops = copper_ops.get(layer_name) or []
    polarity = str(
        (getattr(parsed_fab, "copper_polarity_by_layer", None) or {}).get(layer_name, "POS")
    ).upper()
    if not ops and polarity != "NEG":
        return None

    x0, _y0, _x1, y1 = bounds
    x_left_mm = x0 - margin_px / scale
    y_top_mm = y1 + margin_px / scale
    y_bottom_mm = y_top_mm - (avail_h - 1) / scale
    um_per_px = 1000.0 / scale

    view_ops = (
        _filter_ops_for_view(
            ops,
            alignment,
            (x_left_mm, y_bottom_mm, x_left_mm + width_px / scale, y_top_mm),
        )
        if filter_to_view
        else ops
    )
    if not view_ops and polarity != "NEG":
        return None

    outline_mm, cutouts_mm = extract_board_polygons(design_truth)
    raster = _render_copper_layer_1bit(
        width_px=width_px,
        height_px=avail_h,
        origin_x_mm=x_left_mm,
        origin_y_mm=y_bottom_mm,
        um_per_px=um_per_px,
        ops=view_ops,
        alignment=alignment,
        image_polarity=polarity,
        board_outline_mm=outline_mm,
        board_cutouts_mm=cutouts_mm,
    )
    mask = raster[::-1, :] > 0
    if not np.any(mask):
        return None
    return mask


def composite_copper_onto_pil(
    img: Image.Image,
    parsed_fab: Any | None,
    layer_specs: list[tuple[str, tuple[int, int, int], float]],
    design_truth: dict[str, Any],
    alignment: dict[str, Any],
    *,
    bounds: tuple[float, float, float, float],
    scale: float,
    margin_px: int,
    top_offset_px: int = 0,
    height_limit_px: int | None = None,
    filter_to_view: bool = True,
) -> bool:
    """Alpha-blend one or more Gerber copper layers onto a PIL RGB image in place."""
    if parsed_fab is None or not layer_specs:
        return False

    img_w, img_h = img.size
    eff_h = min(img_h, height_limit_px) if height_limit_px is not None else img_h
    if eff_h <= top_offset_px:
        return False

    arr: np.ndarray | None = None
    any_drawn = False
    for layer_name, rgb, alpha in layer_specs:
        mask = render_copper_mask_for_viewport(
            parsed_fab,
            layer_name,
            design_truth,
            alignment,
            bounds=bounds,
            scale=scale,
            margin_px=margin_px,
            width_px=img_w,
            height_px=eff_h,
            top_offset_px=top_offset_px,
            filter_to_view=filter_to_view,
        )
        if mask is None:
            continue
        if arr is None:
            arr = np.asarray(img, dtype=np.float32).copy()
        roi = arr[top_offset_px:eff_h, :, :]
        a = max(0.0, min(1.0, float(alpha)))
        fg = np.array(rgb, dtype=np.float32)
        roi[mask] = roi[mask] * (1.0 - a) + fg * a
        any_drawn = True

    if any_drawn and arr is not None:
        blended = Image.fromarray(np.clip(np.rint(arr), 0, 255).astype(np.uint8), mode="RGB")
        img.paste(blended)
    return any_drawn


def render_copper_layer_data_uri(
    parsed_fab: Any | None,
    layer_name: str,
    design_truth: dict[str, Any],
    alignment: dict[str, Any],
    *,
    bounds: tuple[float, float, float, float],
    scale: float,
    margin_px: int,
    width_px: int,
    height_px: int,
    top_offset_px: int = 0,
    rgb: tuple[int, int, int] | None = None,
    alpha: int = 215,
) -> str | None:
    """Render a transparent PNG data URI for a single copper layer matching an SVG viewBox."""
    mask = render_copper_mask_for_viewport(
        parsed_fab,
        layer_name,
        design_truth,
        alignment,
        bounds=bounds,
        scale=scale,
        margin_px=margin_px,
        width_px=width_px,
        height_px=height_px,
        top_offset_px=top_offset_px,
        filter_to_view=False,
    )
    if mask is None:
        return None

    color = rgb or get_copper_layer_color(layer_name)
    rgba = np.zeros((height_px, width_px, 4), dtype=np.uint8)
    roi = rgba[top_offset_px:height_px, :, :]
    roi[mask, 0] = color[0]
    roi[mask, 1] = color[1]
    roi[mask, 2] = color[2]
    roi[mask, 3] = max(0, min(255, int(alpha)))

    buf = io.BytesIO()
    Image.fromarray(rgba, mode="RGBA").save(buf, format="PNG", optimize=True)
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{encoded}"
