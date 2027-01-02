"""Two-stage 1-bit no-AA raster connectivity engine (Phase 3: 2L, Phase 4: 4L)."""

from __future__ import annotations

import gc
import math
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

try:
    import cv2  # type: ignore
except ImportError:  # pragma: no cover
    cv2 = None

from ..aligner import transform_point
from ..fab_parser import DrillHole, GerberDrawOp, ParsedFabPackage
from ._common import make_finding, pad_rotated_bbox, r6, resolve_fab_context

DEFAULT_COARSE_UM_PER_PX = 20.0
DEFAULT_FINE_UM_PER_PX = 5.0
FINE_TILE_STEP_PX = 2048


class _UnionFind:
    def __init__(self) -> None:
        self.parent: list[int] = []

    def new_root(self) -> int:
        idx = len(self.parent)
        self.parent.append(idx)
        return idx

    def find(self, x: int) -> int:
        parent = self.parent
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(self, a: int, b: int) -> int:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return ra
        if ra > rb:
            ra, rb = rb, ra
        self.parent[rb] = ra
        return ra


def _mm_to_px(
    x_mm: float,
    y_mm: float,
    origin_x_mm: float,
    origin_y_mm: float,
    um_per_px: float,
    px_offset_x: int = 0,
    px_offset_y: int = 0,
) -> tuple[int, int]:
    px_per_mm = 1000.0 / um_per_px
    return (
        int(round((x_mm - origin_x_mm) * px_per_mm)) - px_offset_x,
        int(round((y_mm - origin_y_mm) * px_per_mm)) - px_offset_y,
    )


def _rect_poly_mm(
    cx: float,
    cy: float,
    w_mm: float,
    h_mm: float,
    rot_deg: float,
) -> list[tuple[float, float]]:
    hw = w_mm * 0.5
    hh = h_mm * 0.5
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    if abs(rot_deg) <= 1e-6:
        return [(cx + dx, cy + dy) for dx, dy in corners]
    rad = math.radians(rot_deg)
    c = math.cos(rad)
    s = math.sin(rad)
    return [(cx + dx * c - dy * s, cy + dx * s + dy * c) for dx, dy in corners]


def _pil_draw_capsule(
    draw: ImageDraw.ImageDraw,
    p0: tuple[int, int],
    p1: tuple[int, int],
    thick: int,
    fill: int,
    *,
    draw_start_cap: bool = True,
    draw_end_cap: bool = True,
) -> None:
    """Draw a constant-width capsule with semicircular endcaps matching cv2.line(LINE_8)."""
    x0, y0 = p0
    x1, y1 = p1
    r = max(1, thick // 2)
    if x0 == x1 and y0 == y1:
        if draw_start_cap or draw_end_cap:
            draw.ellipse([x0 - r, y0 - r, x0 + r, y0 + r], fill=fill)
        return
    if thick <= 2:
        draw.line([p0, p1], fill=fill, width=thick)
        return

    dx = float(x1 - x0)
    dy = float(y1 - y0)
    dist = math.hypot(dx, dy)
    hw = thick * 0.5
    nx = (-dy / dist) * hw
    ny = (dx / dist) * hw
    poly = [
        (int(round(x0 + nx)), int(round(y0 + ny))),
        (int(round(x0 - nx)), int(round(y0 - ny))),
        (int(round(x1 - nx)), int(round(y1 - ny))),
        (int(round(x1 + nx)), int(round(y1 + ny))),
    ]
    draw.polygon(poly, fill=fill)
    if draw_start_cap:
        draw.ellipse([x0 - r, y0 - r, x0 + r, y0 + r], fill=fill)
    if draw_end_cap:
        draw.ellipse([x1 - r, y1 - r, x1 + r, y1 + r], fill=fill)


def _pil_draw_even_odd_region(
    img: Image.Image,
    contours_px: list[list[tuple[int, int]]],
    width_px: int,
    height_px: int,
    fill: int,
) -> None:
    """Rasterize multi-contour polygon with even-odd XOR hole parity matching cv2.fillPoly."""
    xs = [pt[0] for contour in contours_px for pt in contour]
    ys = [pt[1] for contour in contours_px for pt in contour]
    bx0 = max(0, min(xs))
    by0 = max(0, min(ys))
    bx1 = min(width_px - 1, max(xs))
    by1 = min(height_px - 1, max(ys))
    if bx1 < bx0 or by1 < by0:
        return
    rw = bx1 - bx0 + 1
    rh = by1 - by0 + 1
    xor_mask = np.zeros((rh, rw), dtype=bool)
    for contour in contours_px:
        shifted = [(px - bx0, py - by0) for px, py in contour]
        sub = Image.new("1", (rw, rh), 0)
        ImageDraw.Draw(sub).polygon(shifted, fill=1)
        xor_mask ^= np.asarray(sub, dtype=bool)
    if np.any(xor_mask):
        img.paste(fill, (bx0, by0), Image.fromarray(xor_mask))


def _extract_board_polygons_mm(
    design_truth: dict[str, Any],
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]:
    """Extract board outer polygon and internal cutout polygons in mm."""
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


def _render_copper_layer_1bit(
    width_px: int,
    height_px: int,
    origin_x_mm: float,
    origin_y_mm: float,
    um_per_px: float,
    ops: list[GerberDrawOp],
    alignment: dict[str, Any],
    *,
    px_offset_x: int = 0,
    px_offset_y: int = 0,
    image_polarity: str = "POS",
    board_outline_mm: list[tuple[float, float]] | None = None,
    board_cutouts_mm: list[list[tuple[float, float]]] | None = None,
) -> np.ndarray:
    """Render ordered DARK/CLEAR Gerber draw ops onto a strict 1-bit (no-AA) uint8 canvas."""
    px_per_mm = 1000.0 / um_per_px
    rot_deg = float(alignment.get("rotation_deg", 0.0))
    is_negative = str(image_polarity or "POS").upper() == "NEG"

    if cv2 is not None:
        if is_negative:
            if board_outline_mm and len(board_outline_mm) >= 3:
                canvas = np.zeros((height_px, width_px), dtype=np.uint8)
                out_px = np.array(
                    [
                        _mm_to_px(px_m, py_m, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                        for px_m, py_m in board_outline_mm
                    ],
                    dtype=np.int32,
                )
                cv2.fillPoly(canvas, [out_px], 255, lineType=cv2.LINE_8)
            else:
                canvas = np.full((height_px, width_px), 255, dtype=np.uint8)
            for cutout in board_cutouts_mm or ():
                if len(cutout) >= 3:
                    cut_px = np.array(
                        [
                            _mm_to_px(px_m, py_m, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                            for px_m, py_m in cutout
                        ],
                        dtype=np.int32,
                    )
                    cv2.fillPoly(canvas, [cut_px], 0, lineType=cv2.LINE_8)
        else:
            canvas = np.zeros((height_px, width_px), dtype=np.uint8)
        for op in ops:
            is_copper = (op.polarity == "CLEAR") if is_negative else (op.polarity == "DARK")
            color = 255 if is_copper else 0
            kind = op.kind
            if kind == "flash":
                cx_mm, cy_mm = transform_point(op.x0_mm, op.y0_mm, alignment)
                w_mm = max(0.0, op.width_mm)
                h_mm = max(0.0, op.height_mm)
                if w_mm <= 0.0 and h_mm <= 0.0:
                    continue
                if op.shape == "circle":
                    cx, cy = _mm_to_px(cx_mm, cy_mm, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                    r = max(1, int(round(w_mm * 0.5 * px_per_mm)))
                    cv2.circle(canvas, (cx, cy), r, color, thickness=-1, lineType=cv2.LINE_8)
                elif op.shape == "oval" and abs(w_mm - h_mm) > 1e-4:
                    rad = math.radians(rot_deg)
                    ux, uy = math.cos(rad), math.sin(rad)
                    if w_mm >= h_mm:
                        half_span = (w_mm - h_mm) * 0.5
                        thick = max(1, int(round(h_mm * px_per_mm)))
                        p0 = _mm_to_px(
                            cx_mm - ux * half_span, cy_mm - uy * half_span,
                            origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                        )
                        p1 = _mm_to_px(
                            cx_mm + ux * half_span, cy_mm + uy * half_span,
                            origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                        )
                    else:
                        half_span = (h_mm - w_mm) * 0.5
                        thick = max(1, int(round(w_mm * px_per_mm)))
                        vx, vy = -uy, ux
                        p0 = _mm_to_px(
                            cx_mm - vx * half_span, cy_mm - vy * half_span,
                            origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                        )
                        p1 = _mm_to_px(
                            cx_mm + vx * half_span, cy_mm + vy * half_span,
                            origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                        )
                    cv2.line(canvas, p0, p1, color, thickness=thick, lineType=cv2.LINE_8)
                elif abs(rot_deg) > 1e-3:
                    poly_mm = _rect_poly_mm(cx_mm, cy_mm, w_mm, h_mm, rot_deg)
                    pts_px = np.array(
                        [
                            _mm_to_px(px_m, py_m, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                            for px_m, py_m in poly_mm
                        ],
                        dtype=np.int32,
                    )
                    cv2.fillPoly(canvas, [pts_px], color, lineType=cv2.LINE_8)
                else:
                    x0, y0 = _mm_to_px(
                        cx_mm - w_mm * 0.5, cy_mm - h_mm * 0.5,
                        origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                    )
                    x1, y1 = _mm_to_px(
                        cx_mm + w_mm * 0.5, cy_mm + h_mm * 0.5,
                        origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                    )
                    cv2.rectangle(canvas, (x0, y0), (x1, y1), color, thickness=-1, lineType=cv2.LINE_8)
            elif kind == "line":
                ax_mm, ay_mm = transform_point(op.x0_mm, op.y0_mm, alignment)
                bx_mm, by_mm = transform_point(op.x1_mm, op.y1_mm, alignment)
                p0 = _mm_to_px(ax_mm, ay_mm, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                p1 = _mm_to_px(bx_mm, by_mm, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                thick = max(1, int(round(max(op.width_mm, 1e-4) * px_per_mm)))
                if p0 == p1:
                    cv2.circle(canvas, p0, max(1, thick // 2), color, thickness=-1, lineType=cv2.LINE_8)
                else:
                    cv2.line(canvas, p0, p1, color, thickness=thick, lineType=cv2.LINE_8)
            elif kind == "arc" and len(op.points_mm) >= 2:
                thick = max(1, int(round(max(op.width_mm, 1e-4) * px_per_mm)))
                pts_px = [
                    _mm_to_px(
                        *transform_point(px_m, py_m, alignment),
                        origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                    )
                    for px_m, py_m in op.points_mm
                ]
                for idx in range(len(pts_px) - 1):
                    p0, p1 = pts_px[idx], pts_px[idx + 1]
                    if p0 == p1:
                        cv2.circle(canvas, p0, max(1, thick // 2), color, thickness=-1, lineType=cv2.LINE_8)
                    else:
                        cv2.line(canvas, p0, p1, color, thickness=thick, lineType=cv2.LINE_8)
            elif kind == "region" and op.contours_mm:
                polys: list[np.ndarray] = []
                for contour in op.contours_mm:
                    if len(contour) < 3:
                        continue
                    pts_px = np.array(
                        [
                            _mm_to_px(
                                *transform_point(px_m, py_m, alignment),
                                origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                            )
                            for px_m, py_m in contour
                        ],
                        dtype=np.int32,
                    )
                    polys.append(pts_px)
                if polys:
                    cv2.fillPoly(canvas, polys, color, lineType=cv2.LINE_8)
            elif kind == "composite" and op.sub_ops:
                bx0, by0, bx1, by1 = _op_bbox_mm(op, alignment)
                px0, py0 = _mm_to_px(bx0, by0, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                px1, py1 = _mm_to_px(bx1, by1, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                sx0 = max(0, min(px0, px1) - 2)
                sy0 = max(0, min(py0, py1) - 2)
                sx1 = min(width_px - 1, max(px0, px1) + 2)
                sy1 = min(height_px - 1, max(py0, py1) + 2)
                if sx1 >= sx0 and sy1 >= sy0:
                    sub_mask = _render_copper_layer_1bit(
                        sx1 - sx0 + 1,
                        sy1 - sy0 + 1,
                        origin_x_mm,
                        origin_y_mm,
                        um_per_px,
                        list(op.sub_ops),
                        alignment,
                        px_offset_x=px_offset_x + sx0,
                        px_offset_y=px_offset_y + sy0,
                        image_polarity="POS",
                    )
                    roi = canvas[sy0 : sy1 + 1, sx0 : sx1 + 1]
                    roi[sub_mask > 0] = color
        return canvas

    # Fallback: Pillow 1-bit canvas with exact stadium ovals, capsule strokes, and even-odd regions
    if is_negative:
        if board_outline_mm and len(board_outline_mm) >= 3:
            img = Image.new("1", (width_px, height_px), 0)
            draw = ImageDraw.Draw(img)
            out_px = [
                _mm_to_px(px_m, py_m, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                for px_m, py_m in board_outline_mm
            ]
            draw.polygon(out_px, fill=1)
        else:
            img = Image.new("1", (width_px, height_px), 1)
            draw = ImageDraw.Draw(img)
        for cutout in board_cutouts_mm or ():
            if len(cutout) >= 3:
                cut_px = [
                    _mm_to_px(px_m, py_m, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                    for px_m, py_m in cutout
                ]
                draw.polygon(cut_px, fill=0)
    else:
        img = Image.new("1", (width_px, height_px), 0)
        draw = ImageDraw.Draw(img)
    for op in ops:
        is_copper = (op.polarity == "CLEAR") if is_negative else (op.polarity == "DARK")
        fill = 1 if is_copper else 0
        kind = op.kind
        if kind == "flash":
            cx_mm, cy_mm = transform_point(op.x0_mm, op.y0_mm, alignment)
            w_mm = max(0.0, op.width_mm)
            h_mm = max(0.0, op.height_mm)
            if w_mm <= 0.0 and h_mm <= 0.0:
                continue
            if op.shape == "circle":
                cx, cy = _mm_to_px(cx_mm, cy_mm, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                r = max(1, int(round(w_mm * 0.5 * px_per_mm)))
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill)
            elif op.shape == "oval" and abs(w_mm - h_mm) > 1e-4:
                rad = math.radians(rot_deg)
                ux, uy = math.cos(rad), math.sin(rad)
                if w_mm >= h_mm:
                    half_span = (w_mm - h_mm) * 0.5
                    thick = max(1, int(round(h_mm * px_per_mm)))
                    p0 = _mm_to_px(
                        cx_mm - ux * half_span, cy_mm - uy * half_span,
                        origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                    )
                    p1 = _mm_to_px(
                        cx_mm + ux * half_span, cy_mm + uy * half_span,
                        origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                    )
                else:
                    half_span = (h_mm - w_mm) * 0.5
                    thick = max(1, int(round(w_mm * px_per_mm)))
                    vx, vy = -uy, ux
                    p0 = _mm_to_px(
                        cx_mm - vx * half_span, cy_mm - vy * half_span,
                        origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                    )
                    p1 = _mm_to_px(
                        cx_mm + vx * half_span, cy_mm + vy * half_span,
                        origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                    )
                _pil_draw_capsule(draw, p0, p1, thick, fill)
            elif op.shape == "oval":
                cx, cy = _mm_to_px(cx_mm, cy_mm, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                r = max(1, int(round(max(w_mm, h_mm) * 0.5 * px_per_mm)))
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill)
            else:
                poly_mm = _rect_poly_mm(cx_mm, cy_mm, w_mm, h_mm, rot_deg)
                pts_px = [
                    _mm_to_px(px_m, py_m, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
                    for px_m, py_m in poly_mm
                ]
                draw.polygon(pts_px, fill=fill)
        elif kind == "line":
            ax_mm, ay_mm = transform_point(op.x0_mm, op.y0_mm, alignment)
            bx_mm, by_mm = transform_point(op.x1_mm, op.y1_mm, alignment)
            p0 = _mm_to_px(ax_mm, ay_mm, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
            p1 = _mm_to_px(bx_mm, by_mm, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
            thick = max(1, int(round(max(op.width_mm, 1e-4) * px_per_mm)))
            _pil_draw_capsule(draw, p0, p1, thick, fill)
        elif kind == "arc" and len(op.points_mm) >= 2:
            thick = max(1, int(round(max(op.width_mm, 1e-4) * px_per_mm)))
            pts_px = [
                _mm_to_px(
                    *transform_point(px_m, py_m, alignment),
                    origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                )
                for px_m, py_m in op.points_mm
            ]
            last_idx = len(pts_px) - 2
            _ = last_idx
            for idx in range(len(pts_px) - 1):
                _pil_draw_capsule(
                    draw,
                    pts_px[idx],
                    pts_px[idx + 1],
                    thick,
                    fill,
                    draw_start_cap=(idx == 0),
                )
        elif kind == "region" and op.contours_mm:
            contours_px = [
                [
                    _mm_to_px(
                        *transform_point(px_m, py_m, alignment),
                        origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y,
                    )
                    for px_m, py_m in contour
                ]
                for contour in op.contours_mm
                if len(contour) >= 3
            ]
            if len(contours_px) == 1:
                draw.polygon(contours_px[0], fill=fill)
            elif len(contours_px) > 1:
                _pil_draw_even_odd_region(img, contours_px, width_px, height_px, fill)
        elif kind == "composite" and op.sub_ops:
            bx0, by0, bx1, by1 = _op_bbox_mm(op, alignment)
            px0, py0 = _mm_to_px(bx0, by0, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
            px1, py1 = _mm_to_px(bx1, by1, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
            sx0 = max(0, min(px0, px1) - 2)
            sy0 = max(0, min(py0, py1) - 2)
            sx1 = min(width_px - 1, max(px0, px1) + 2)
            sy1 = min(height_px - 1, max(py0, py1) + 2)
            if sx1 >= sx0 and sy1 >= sy0:
                sub_mask = _render_copper_layer_1bit(
                    sx1 - sx0 + 1,
                    sy1 - sy0 + 1,
                    origin_x_mm,
                    origin_y_mm,
                    um_per_px,
                    list(op.sub_ops),
                    alignment,
                    px_offset_x=px_offset_x + sx0,
                    px_offset_y=px_offset_y + sy0,
                    image_polarity="POS",
                )
                if np.any(sub_mask > 0):
                    img.paste(fill, (sx0, sy0), Image.fromarray((sub_mask > 0).astype(np.uint8) * 255))
    return np.asarray(img, dtype=np.uint8)


def _connected_components_1bit(
    binary_img: np.ndarray,
) -> tuple[np.ndarray, dict[int, tuple[int, int, int, int]]]:
    """Compute 8-connected label matrix (int32) and inclusive pixel bboxes for labels >= 1."""
    if cv2 is not None:
        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(
            binary_img, connectivity=8, ltype=cv2.CV_32S
        )
        bboxes: dict[int, tuple[int, int, int, int]] = {}
        for lbl in range(1, int(num_labels)):
            x0 = int(stats[lbl, cv2.CC_STAT_LEFT])
            y0 = int(stats[lbl, cv2.CC_STAT_TOP])
            w = int(stats[lbl, cv2.CC_STAT_WIDTH])
            h = int(stats[lbl, cv2.CC_STAT_HEIGHT])
            bboxes[lbl] = (x0, y0, x0 + w - 1, y0 + h - 1)
        return labels, bboxes

    height, width = binary_img.shape
    uf = _UnionFind()
    row_runs: list[list[tuple[int, int, int]]] = [[] for _ in range(height)]
    prev_runs: list[tuple[int, int, int]] = []

    for y in range(height):
        row = binary_img[y]
        nz = np.flatnonzero(row)
        if nz.size == 0:
            prev_runs = []
            continue

        if nz.size == width:
            starts = [0]
            ends = [width]
        else:
            breaks = np.flatnonzero(np.diff(nz) > 1)
            starts = [int(nz[0])] + [int(nz[i + 1]) for i in breaks]
            ends = [int(nz[i]) + 1 for i in breaks] + [int(nz[-1]) + 1]

        cur_runs: list[tuple[int, int, int]] = []
        p_idx = 0
        p_len = len(prev_runs)
        for sx, ex in zip(starts, ends):
            while p_idx < p_len and prev_runs[p_idx][1] < sx:
                p_idx += 1
            root: int | None = None
            scan = p_idx
            while scan < p_len and prev_runs[scan][0] <= ex:
                pr_root = prev_runs[scan][2]
                if root is None:
                    root = uf.find(pr_root)
                else:
                    root = uf.union(root, pr_root)
                scan += 1
            if root is None:
                root = uf.new_root()
            cur_runs.append((sx, ex, root))

        row_runs[y] = cur_runs
        prev_runs = cur_runs

    labels = np.zeros((height, width), dtype=np.int32)
    root_to_cid: dict[int, int] = {}
    bboxes = {}
    next_cid = 1
    for y, runs in enumerate(row_runs):
        if not runs:
            continue
        row_out = labels[y]
        for sx, ex, raw_root in runs:
            r = uf.find(raw_root)
            cid = root_to_cid.get(r)
            if cid is None:
                cid = next_cid
                next_cid += 1
                root_to_cid[r] = cid
                bboxes[cid] = (sx, y, ex - 1, y)
            else:
                bx0, by0, bx1, by1 = bboxes[cid]
                bboxes[cid] = (min(bx0, sx), min(by0, y), max(bx1, ex - 1), max(by1, y))
            row_out[sx:ex] = cid
    return labels, bboxes


def _sample_labels_from_map(
    labels: np.ndarray,
    queries_px: list[tuple[str, list[tuple[int, int]]]],
    *,
    all_hits: bool = False,
) -> dict[str, list[int]]:
    """Sample either first non-zero label (pads) or all distinct hit labels (PTH drills)."""
    height, width = labels.shape
    out: dict[str, list[int]] = {}
    if all_hits:
        for key, pts in queries_px:
            seen: set[int] = set()
            for px, py in pts:
                if 0 <= px < width and 0 <= py < height:
                    val = int(labels[py, px])
                    if val > 0:
                        seen.add(val)
            out[key] = sorted(seen)
        return out

    for key, pts in queries_px:
        found: list[int] = []
        for px, py in pts:
            if 0 <= px < width and 0 <= py < height:
                val = int(labels[py, px])
                if val > 0:
                    found = [val]
                    break
        out[key] = found
    return out


def _ring_sample_pixels(
    x_mm: float,
    y_mm: float,
    radius_mm: float,
    origin_x_mm: float,
    origin_y_mm: float,
    um_per_px: float,
    px_offset_x: int = 0,
    px_offset_y: int = 0,
) -> list[tuple[int, int]]:
    if radius_mm <= 0.0:
        return [_mm_to_px(x_mm, y_mm, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)]
    pts: list[tuple[int, int]] = []
    for i in range(8):
        ang = (2.0 * math.pi * i) / 8.0
        pts.append(
            _mm_to_px(
                x_mm + radius_mm * math.cos(ang),
                y_mm + radius_mm * math.sin(ang),
                origin_x_mm,
                origin_y_mm,
                um_per_px,
                px_offset_x,
                px_offset_y,
            )
        )
    return pts


def _pad_sample_pixels(
    pad: dict[str, Any],
    origin_x_mm: float,
    origin_y_mm: float,
    um_per_px: float,
    px_offset_x: int = 0,
    px_offset_y: int = 0,
) -> list[tuple[int, int]]:
    x = float(pad["x_mm"])
    y = float(pad["y_mm"])
    w = float(pad["width_mm"])
    h = float(pad["height_mm"])
    hole_d = float(pad.get("hole_diameter_mm", 0.0) or 0.0)
    if hole_d > 0.0:
        hr = hole_d * 0.5
        pad_r = min(w, h) * 0.5
        ring_r = hr + max(0.015, (pad_r - hr) * 0.4) if pad_r > hr else hr + 0.015
        pts = _ring_sample_pixels(x, y, ring_r, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
        pts.append(_mm_to_px(x, y, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y))
        return pts

    pts = [_mm_to_px(x, y, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)]
    dx = min(w, h) * 0.2
    if dx >= um_per_px / 1000.0:
        for ox, oy in ((dx, 0.0), (-dx, 0.0), (0.0, dx), (0.0, -dx)):
            pts.append(_mm_to_px(x + ox, y + oy, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y))
    return pts


def _drill_sample_pixels(
    hole: DrillHole,
    alignment: dict[str, Any],
    origin_x_mm: float,
    origin_y_mm: float,
    um_per_px: float,
    px_offset_x: int = 0,
    px_offset_y: int = 0,
) -> list[tuple[int, int]]:
    if hole.is_slot and hole.start_mm is not None and hole.end_mm is not None:
        sx, sy = transform_point(hole.start_mm[0], hole.start_mm[1], alignment)
        ex, ey = transform_point(hole.end_mm[0], hole.end_mm[1], alignment)
        dx, dy = ex - sx, ey - sy
        length = math.hypot(dx, dy)
        r = hole.diameter_mm * 0.5 + 0.02
        pts: list[tuple[int, int]] = []
        if length > 1e-6:
            ux, uy = dx / length, dy / length
            nx, ny = -uy, ux
            for t in (0.0, 0.5, 1.0):
                px_m = sx + dx * t
                py_m = sy + dy * t
                pts.append(_mm_to_px(px_m + nx * r, py_m + ny * r, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y))
                pts.append(_mm_to_px(px_m - nx * r, py_m - ny * r, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y))
            pts.append(_mm_to_px(sx - ux * r, sy - uy * r, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y))
            pts.append(_mm_to_px(ex + ux * r, ey + uy * r, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y))
        pts.append(_mm_to_px((sx + ex) * 0.5, (sy + ey) * 0.5, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y))
        return pts

    hx, hy = transform_point(hole.x_mm, hole.y_mm, alignment)
    r = hole.diameter_mm * 0.5 + 0.02
    pts = _ring_sample_pixels(hx, hy, r, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y)
    pts.append(_mm_to_px(hx, hy, origin_x_mm, origin_y_mm, um_per_px, px_offset_x, px_offset_y))
    return pts


def _expected_copper_layers(design_truth: dict[str, Any], copper_ops: dict[str, list[GerberDrawOp]]) -> list[str]:
    layer_count = int(design_truth.get("meta", {}).get("layer_count", 2))
    ordered: list[str] = ["top"]
    for idx in range(1, max(0, layer_count - 2) + 1):
        ordered.append(f"inner{idx}")
    if layer_count >= 2:
        ordered.append("bottom")
    for k in sorted(copper_ops.keys()):
        if k not in ordered:
            ordered.append(k)
    return [k for k in ordered if k in copper_ops]


def _compute_canvas_bounds(
    design_truth: dict[str, Any],
    parsed_fab: ParsedFabPackage,
    alignment: dict[str, Any],
    margin_mm: float = 2.0,
) -> tuple[float, float, float, float]:
    xs: list[float] = []
    ys: list[float] = []
    for pt in design_truth.get("board_outline_mm", []):
        xs.append(float(pt[0]))
        ys.append(float(pt[1]))
    for pad in design_truth.get("pads", []):
        px = float(pad["x_mm"])
        py = float(pad["y_mm"])
        half = max(float(pad.get("width_mm", 0.0)), float(pad.get("height_mm", 0.0))) * 0.5
        xs.extend([px - half, px + half])
        ys.extend([py - half, py + half])
    for via in design_truth.get("vias", []):
        xs.append(float(via["x_mm"]))
        ys.append(float(via["y_mm"]))
    for hole in parsed_fab.drills_pth:
        hx, hy = transform_point(hole.x_mm, hole.y_mm, alignment)
        hr = hole.diameter_mm * 0.5
        xs.extend([hx - hr, hx + hr])
        ys.extend([hy - hr, hy + hr])
    for bx0, by0, bx1, by1 in (getattr(parsed_fab, "copper_bboxes_mm", {}) or {}).values():
        for cx in (bx0, bx1):
            for cy in (by0, by1):
                tx, ty = transform_point(cx, cy, alignment)
                xs.append(tx)
                ys.append(ty)
    if not xs or not ys:
        return (-10.0, -10.0, 10.0, 10.0)
    return (min(xs) - margin_mm, min(ys) - margin_mm, max(xs) + margin_mm, max(ys) + margin_mm)


def _op_bbox_mm(op: GerberDrawOp, alignment: dict[str, Any]) -> tuple[float, float, float, float]:
    """Compute conservative axis-aligned bbox of an op in design truth mm coordinates."""
    kind = op.kind
    if kind == "flash":
        cx, cy = transform_point(op.x0_mm, op.y0_mm, alignment)
        half = math.hypot(max(0.0, op.width_mm) * 0.5, max(0.0, op.height_mm) * 0.5)
        return (cx - half, cy - half, cx + half, cy + half)
    if kind == "line":
        ax, ay = transform_point(op.x0_mm, op.y0_mm, alignment)
        bx, by = transform_point(op.x1_mm, op.y1_mm, alignment)
        half = max(0.0, op.width_mm) * 0.5
        return (min(ax, bx) - half, min(ay, by) - half, max(ax, bx) + half, max(ay, by) + half)
    if kind == "arc" and op.points_mm:
        pts = [transform_point(px, py, alignment) for px, py in op.points_mm]
        half = max(0.0, op.width_mm) * 0.5
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (min(xs) - half, min(ys) - half, max(xs) + half, max(ys) + half)
    if kind == "region" and op.contours_mm:
        pts = [transform_point(px, py, alignment) for contour in op.contours_mm for px, py in contour]
        if pts:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            return (min(xs), min(ys), max(xs), max(ys))
    if kind == "composite":
        if op.sub_ops:
            bbs = [_op_bbox_mm(sub, alignment) for sub in op.sub_ops]
            return (
                min(b[0] for b in bbs),
                min(b[1] for b in bbs),
                max(b[2] for b in bbs),
                max(b[3] for b in bbs),
            )
        cx, cy = transform_point(op.x0_mm, op.y0_mm, alignment)
        half = math.hypot(max(0.0, op.width_mm) * 0.5, max(0.0, op.height_mm) * 0.5)
        return (cx - half, cy - half, cx + half, cy + half)
    return (0.0, 0.0, 0.0, 0.0)


def _closest_net_pad_midpoint(
    pads_by_net: dict[str, list[dict[str, Any]]],
    net_names: list[str],
) -> tuple[float, float]:
    """Find midpoint of closest pair of pads belonging to distinct nets in net_names."""
    if len(net_names) >= 2:
        best_d = float("inf")
        best_mid: tuple[float, float] | None = None
        for i in range(len(net_names)):
            pa_list = pads_by_net.get(net_names[i], [])
            for j in range(i + 1, len(net_names)):
                pb_list = pads_by_net.get(net_names[j], [])
                for pa in pa_list:
                    ax, ay = float(pa["x_mm"]), float(pa["y_mm"])
                    for pb in pb_list:
                        bx, by = float(pb["x_mm"]), float(pb["y_mm"])
                        d = math.hypot(ax - bx, ay - by)
                        if d < best_d:
                            best_d = d
                            best_mid = ((ax + bx) * 0.5, (ay + by) * 0.5)
        if best_mid is not None:
            return best_mid
    all_pads = [p for plist in pads_by_net.values() for p in plist]
    if not all_pads:
        return (0.0, 0.0)
    return (
        sum(float(p["x_mm"]) for p in all_pads) / len(all_pads),
        sum(float(p["y_mm"]) for p in all_pads) / len(all_pads),
    )


def _pick_best_surface_probe_pad(pads: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the easiest-to-probe exposed surface pad (top/bottom/multi) for a multimeter tip."""
    surface = [p for p in pads if str(p.get("layer") or "").lower() in {"top", "bottom", "multi"}]
    candidates = surface if surface else list(pads)
    if not candidates:
        return None

    def _score(pad: dict[str, Any]) -> tuple[int, int, float, str]:
        w = max(0.0, float(pad.get("width_mm") or 0.0))
        h = max(0.0, float(pad.get("height_mm") or 0.0))
        min_dim = min(w, h)
        area = w * h
        has_des = 1 if str(pad.get("designator") or "").strip() else 0
        comfortable = 1 if min_dim >= 0.35 else 0
        # Sort descending on has_des, comfortable, area; ascending on pad_id via reverse logic below
        return (has_des, comfortable, round(area, 4), "")

    best = sorted(
        candidates,
        key=lambda p: (-_score(p)[0], -_score(p)[1], -_score(p)[2], str(p.get("pad_id") or "")),
    )[0]
    return best


def _format_probe_pad(pad: dict[str, Any] | None) -> str:
    if not pad:
        return ""
    des = str(pad.get("designator") or "").strip()
    pnum = str(pad.get("pad_number") or "").strip()
    layer = str(pad.get("layer") or "top").strip()
    if des and pnum:
        ref = f"{des}.{pnum}"
    elif des:
        ref = des
    else:
        ref = str(pad.get("pad_id") or "pad")
    return f"{ref}[{layer}]"


def _verify_shorts_tiled_fine(
    *,
    layers: list[str],
    copper_ops: dict[str, list[GerberDrawOp]],
    copper_polarity_by_layer: dict[str, str],
    board_outline_mm: list[tuple[float, float]],
    board_cutouts_mm: list[list[tuple[float, float]]],
    alignment: dict[str, Any],
    pads: list[dict[str, Any]],
    pth_drills: list[DrillHole],
    candidate_short_roots: set[int],
    root_to_net_pads: dict[int, dict[str, list[dict[str, Any]]]],
    coarse_local_to_global: dict[str, dict[int, int]],
    coarse_local_bboxes_px: dict[str, dict[int, tuple[int, int, int, int]]],
    global_uf: _UnionFind,
    canvas_bounds: tuple[float, float, float, float],
    coarse_um: float,
    fine_um: float,
) -> list[dict[str, Any]]:
    """Verify coarse short candidates at fine_um using memory-bounded 1px-overlapped tiled CCL."""
    board_min_x, board_min_y, board_max_x, board_max_y = canvas_bounds
    coarse_px_per_mm = 1000.0 / coarse_um
    fine_px_per_mm = 1000.0 / fine_um

    cand_nets: set[str] = set()
    for r in candidate_short_roots:
        cand_nets.update(root_to_net_pads[r].keys())
    cand_pads = [p for p in pads if str(p["net_name"]) in cand_nets]
    pads_by_id: dict[str, dict[str, Any]] = {str(p["pad_id"]): p for p in cand_pads}

    layer_rois: dict[str, tuple[float, float, float, float]] = {}
    for layer_name in layers:
        l2g = coarse_local_to_global.get(layer_name, {})
        lbboxes = coarse_local_bboxes_px.get(layer_name, {})
        roi_px_boxes = [
            lbboxes[local_lbl]
            for local_lbl, g_id in l2g.items()
            if global_uf.find(g_id) in candidate_short_roots and local_lbl in lbboxes
        ]
        if not roi_px_boxes:
            continue
        px0 = min(b[0] for b in roi_px_boxes)
        py0 = min(b[1] for b in roi_px_boxes)
        px1 = max(b[2] for b in roi_px_boxes)
        py1 = max(b[3] for b in roi_px_boxes)
        rx0 = max(board_min_x, board_min_x + px0 / coarse_px_per_mm - 0.5)
        ry0 = max(board_min_y, board_min_y + py0 / coarse_px_per_mm - 0.5)
        rx1 = min(board_max_x, board_min_x + (px1 + 1) / coarse_px_per_mm + 0.5)
        ry1 = min(board_max_y, board_min_y + (py1 + 1) / coarse_px_per_mm + 0.5)
        if rx1 > rx0 and ry1 > ry0:
            layer_rois[layer_name] = (rx0, ry0, rx1, ry1)

    if not layer_rois:
        return []

    fine_uf = _UnionFind()
    fine_pad_hits: dict[str, list[tuple[str, int]]] = {}
    fine_pth_hits: dict[int, list[tuple[str, int]]] = {}

    for layer_name in layers:
        roi = layer_rois.get(layer_name)
        if roi is None:
            continue
        roi_x0, roi_y0, roi_x1, roi_y1 = roi
        ops = copper_ops[layer_name]
        img_pol = copper_polarity_by_layer.get(layer_name, "POS")
        op_bboxes = [_op_bbox_mm(op, alignment) for op in ops]

        total_w = max(64, int(math.ceil((roi_x1 - roi_x0) * fine_px_per_mm)))
        total_h = max(64, int(math.ceil((roi_y1 - roi_y0) * fine_px_per_mm)))

        # Precompute candidate pad & drill pixel locations in layer ROI global pixel coordinates
        pad_pts_by_pid: list[tuple[str, list[tuple[int, int]]]] = []
        for p in cand_pads:
            p_layer = str(p.get("layer", "top"))
            if p_layer == layer_name or (p_layer == "multi" and layer_name in {"top", "bottom"}):
                pts = _pad_sample_pixels(p, roi_x0, roi_y0, fine_um)
                pad_pts_by_pid.append((str(p["pad_id"]), pts))

        drill_pts_in_roi: list[tuple[int, list[tuple[int, int]]]] = []
        for h_idx, hole in enumerate(pth_drills):
            pts = _drill_sample_pixels(hole, alignment, roi_x0, roi_y0, fine_um)
            if any(0 <= gx < total_w and 0 <= gy < total_h for gx, gy in pts):
                drill_pts_in_roi.append((h_idx, pts))

        x_ranges: list[tuple[int, int]] = []
        px_x0 = 0
        while px_x0 < total_w:
            px_x1 = min(total_w - 1, px_x0 + FINE_TILE_STEP_PX)
            x_ranges.append((px_x0, px_x1))
            if px_x1 >= total_w - 1:
                break
            px_x0 = px_x1  # 1-pixel shared overlap with next tile

        y_ranges: list[tuple[int, int]] = []
        px_y0 = 0
        while px_y0 < total_h:
            px_y1 = min(total_h - 1, px_y0 + FINE_TILE_STEP_PX)
            y_ranges.append((px_y0, px_y1))
            if px_y1 >= total_h - 1:
                break
            px_y0 = px_y1

        # Pre-bucket ops, candidate pads, and drills into tiles once per layer to avoid O(tiles * N) scans
        op_tile_buckets: dict[tuple[int, int], list[GerberDrawOp]] = {}
        tile_span_px = FINE_TILE_STEP_PX
        for op, (ox0, oy0, ox1, oy1) in zip(ops, op_bboxes):
            gx0 = (ox0 - 0.2 - roi_x0) * fine_px_per_mm
            gx1 = (ox1 + 0.2 - roi_x0) * fine_px_per_mm
            gy0 = (oy0 - 0.2 - roi_y0) * fine_px_per_mm
            gy1 = (oy1 + 0.2 - roi_y0) * fine_px_per_mm
            tx_start = max(0, int(math.floor(gx0 / tile_span_px)))
            tx_end = min(len(x_ranges) - 1, int(math.floor(max(gx0, gx1) / tile_span_px)))
            ty_start = max(0, int(math.floor(gy0 / tile_span_px)))
            ty_end = min(len(y_ranges) - 1, int(math.floor(max(gy0, gy1) / tile_span_px)))
            for ty_i in range(ty_start, ty_end + 1):
                for tx_i in range(tx_start, tx_end + 1):
                    op_tile_buckets.setdefault((ty_i, tx_i), []).append(op)

        pad_tile_buckets: dict[tuple[int, int], list[tuple[str, list[tuple[int, int]]]]] = {}
        for pid, pts in pad_pts_by_pid:
            seen_tiles: set[tuple[int, int]] = set()
            for gx, gy in pts:
                tx_i = min(len(x_ranges) - 1, max(0, gx // tile_span_px))
                ty_i = min(len(y_ranges) - 1, max(0, gy // tile_span_px))
                for cy_i in (ty_i, max(0, ty_i - 1)):
                    for cx_i in (tx_i, max(0, tx_i - 1)):
                        tkey = (cy_i, cx_i)
                        if tkey not in seen_tiles:
                            seen_tiles.add(tkey)
                            pad_tile_buckets.setdefault(tkey, []).append((pid, pts))

        drill_tile_buckets: dict[tuple[int, int], list[tuple[int, list[tuple[int, int]]]]] = {}
        for h_idx, pts in drill_pts_in_roi:
            seen_tiles_d: set[tuple[int, int]] = set()
            for gx, gy in pts:
                tx_i = min(len(x_ranges) - 1, max(0, gx // tile_span_px))
                ty_i = min(len(y_ranges) - 1, max(0, gy // tile_span_px))
                for cy_i in (ty_i, max(0, ty_i - 1)):
                    for cx_i in (tx_i, max(0, tx_i - 1)):
                        tkey = (cy_i, cx_i)
                        if tkey not in seen_tiles_d:
                            seen_tiles_d.add(tkey)
                            drill_tile_buckets.setdefault(tkey, []).append((h_idx, pts))

        prev_row_bottom: list[np.ndarray | None] = [None] * len(x_ranges)

        for ty, (ty0, ty1) in enumerate(y_ranges):
            tile_h = ty1 - ty0 + 1
            left_edge: np.ndarray | None = None

            for tx, (tx0, tx1) in enumerate(x_ranges):
                tile_w = tx1 - tx0 + 1
                tile_ops = op_tile_buckets.get((ty, tx), [])
                if not tile_ops and img_pol != "NEG":
                    left_edge = None
                    prev_row_bottom[tx] = None
                    continue

                tile_bmp = _render_copper_layer_1bit(
                    tile_w,
                    tile_h,
                    roi_x0,
                    roi_y0,
                    fine_um,
                    tile_ops,
                    alignment,
                    px_offset_x=tx0,
                    px_offset_y=ty0,
                    image_polarity=img_pol,
                    board_outline_mm=board_outline_mm,
                    board_cutouts_mm=board_cutouts_mm,
                )
                tile_labels, _ = _connected_components_1bit(tile_bmp)
                del tile_bmp

                max_lbl = int(tile_labels.max())
                if max_lbl <= 0:
                    del tile_labels
                    left_edge = None
                    prev_row_bottom[tx] = None
                    continue

                local_to_gid = np.full(max_lbl + 1, -1, dtype=np.int32)
                for lbl in range(1, max_lbl + 1):
                    local_to_gid[lbl] = fine_uf.new_root()

                # Stitch 1px left overlap with left neighbor's rightmost column
                if left_edge is not None:
                    cur_left = tile_labels[:, 0]
                    overlap_mask = (cur_left > 0) & (left_edge >= 0)
                    if np.any(overlap_mask):
                        pairs = set(
                            zip(
                                local_to_gid[cur_left[overlap_mask]].tolist(),
                                left_edge[overlap_mask].tolist(),
                            )
                        )
                        for g_cur, g_nbr in pairs:
                            fine_uf.union(int(g_cur), int(g_nbr))

                # Stitch 1px top overlap with upper neighbor's bottommost row
                top_nbr = prev_row_bottom[tx]
                if top_nbr is not None:
                    cur_top = tile_labels[0, :]
                    overlap_mask = (cur_top > 0) & (top_nbr >= 0)
                    if np.any(overlap_mask):
                        pairs = set(
                            zip(
                                local_to_gid[cur_top[overlap_mask]].tolist(),
                                top_nbr[overlap_mask].tolist(),
                            )
                        )
                        for g_cur, g_nbr in pairs:
                            fine_uf.union(int(g_cur), int(g_nbr))

                # Sample candidate pads falling inside this tile
                for pid, pts in pad_tile_buckets.get((ty, tx), ()):
                    for gx, gy in pts:
                        lx, ly = gx - tx0, gy - ty0
                        if 0 <= lx < tile_w and 0 <= ly < tile_h:
                            val = int(tile_labels[ly, lx])
                            if val > 0:
                                fine_pad_hits.setdefault(pid, []).append((layer_name, int(local_to_gid[val])))
                                break

                # Sample PTH drills falling inside this tile (all hit labels)
                for h_idx, pts in drill_tile_buckets.get((ty, tx), ()):
                    seen_gids: set[int] = set()
                    for gx, gy in pts:
                        lx, ly = gx - tx0, gy - ty0
                        if 0 <= lx < tile_w and 0 <= ly < tile_h:
                            val = int(tile_labels[ly, lx])
                            if val > 0:
                                seen_gids.add(int(local_to_gid[val]))
                    for gid in sorted(seen_gids):
                        fine_pth_hits.setdefault(h_idx, []).append((layer_name, gid))

                left_edge = local_to_gid[tile_labels[:, -1]].copy()
                prev_row_bottom[tx] = local_to_gid[tile_labels[-1, :]].copy()
                del tile_labels
        gc.collect()

    # Snapshot single-layer pre-PTH roots before bridging across layers via PTH drills
    pre_pth_layer_roots: dict[tuple[str, int], set[str]] = {}
    for pid, hits in fine_pad_hits.items():
        net_name = str(pads_by_id[pid]["net_name"])
        for layer_name, gid in hits:
            pre_pth_layer_roots.setdefault((layer_name, fine_uf.find(gid)), set()).add(net_name)

    pth_bridge_roots: dict[int, int] = {}
    for h_idx, hits in fine_pth_hits.items():
        if len(hits) >= 2:
            base = hits[0][1]
            for _, other in hits[1:]:
                base = fine_uf.union(base, other)
            pth_bridge_roots[h_idx] = base

    fine_root_to_net_pads: dict[int, dict[str, list[dict[str, Any]]]] = {}
    for pid, hits in fine_pad_hits.items():
        pad = pads_by_id[pid]
        net_name = str(pad["net_name"])
        seen_roots = sorted({fine_uf.find(gid) for _, gid in hits})
        for fr in seen_roots:
            fine_root_to_net_pads.setdefault(fr, {}).setdefault(net_name, []).append(pad)

    # Identify which single layer caused same-layer short without PTH, if any
    same_layer_clusters: dict[int, tuple[str, dict[str, list[dict[str, Any]]]]] = {}
    by_final_layer_pre: dict[tuple[int, str, int], set[str]] = {}
    for (layer_name, pre_r), nets_here in pre_pth_layer_roots.items():
        if len(nets_here) > 1:
            final_r = fine_uf.find(pre_r)
            by_final_layer_pre.setdefault((final_r, layer_name, pre_r), set()).update(nets_here)
    for (final_r, layer_name, pre_r), nets_here in sorted(by_final_layer_pre.items()):
        if final_r not in same_layer_clusters:
            layer_net_pads: dict[str, list[dict[str, Any]]] = {}
            for pid, hits in fine_pad_hits.items():
                pad = pads_by_id[pid]
                net_name = str(pad["net_name"])
                if (
                    any(ln == layer_name and fine_uf.find(gid) == final_r for ln, gid in hits)
                    and net_name in nets_here
                ):
                    layer_net_pads.setdefault(net_name, []).append(pad)
            same_layer_clusters[final_r] = (layer_name, layer_net_pads)

    short_findings: list[dict[str, Any]] = []
    reported_keys: set[tuple[str, ...]] = set()
    sorted_roots = sorted(
        (fr for fr, nm in fine_root_to_net_pads.items() if len(nm) > 1),
        key=lambda fr: tuple(sorted(fine_root_to_net_pads[fr].keys())),
    )
    for fr in sorted_roots:
        net_map = fine_root_to_net_pads[fr]
        shorted_nets = sorted(net_map.keys())
        key = tuple(shorted_nets)
        if key in reported_keys:
            continue
        reported_keys.add(key)

        if fr in same_layer_clusters:
            best_layer, cluster_pads = same_layer_clusters[fr]
            mx, my = _closest_net_pad_midpoint(cluster_pads, sorted(cluster_pads.keys()))
        else:
            bridging_holes = [
                pth_drills[h_idx]
                for h_idx, base in pth_bridge_roots.items()
                if fine_uf.find(base) == fr
            ]
            if bridging_holes:
                best_layer = "multi"
                mx, my = transform_point(bridging_holes[0].x_mm, bridging_holes[0].y_mm, alignment)
            else:
                best_layer = "multi"
                mx, my = _closest_net_pad_midpoint(net_map, shorted_nets)

        all_short_pads = [p for plist in net_map.values() for p in plist]
        desigs = sorted({str(p["designator"]) for p in all_short_pads if p.get("designator")})[:12]
        pids = sorted({str(p["pad_id"]) for p in all_short_pads})[:16]
        probe_hint = ""
        if len(shorted_nets) >= 2:
            pa = _format_probe_pad(_pick_best_surface_probe_pad(net_map[shorted_nets[0]]))
            pb = _format_probe_pad(_pick_best_surface_probe_pad(net_map[shorted_nets[1]]))
            if pa and pb and pa != pb:
                probe_hint = f" (multimeter probe: {pa} <-> {pb})"
        short_findings.append(
            make_finding(
                check_type="net_short",
                severity="fatal",
                layer=best_layer,
                net_names=shorted_nets,
                designators=desigs,
                pcb_primitive_ids=pids,
                x=r6(mx),
                y=r6(my),
                bbox_mm=[r6(mx - 1.0), r6(my - 1.0), r6(mx + 1.0), r6(my + 1.0)],
                expected=f"Nets {', '.join(shorted_nets)} are electrically isolated",
                actual=f"Copper/PTH connected-component bridge shorts nets: {', '.join(shorted_nets)}{probe_hint}",
                delta=float(len(shorted_nets) - 1),
                delta_unit="count",
            )
        )
    return short_findings


def run_check(design_truth: dict[str, Any], fab_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Detect net_open and net_short via 1-bit raster connected components and PTH union-find."""
    parsed_fab, _, alignment, _ = resolve_fab_context(fab_data)
    copper_ops = getattr(parsed_fab, "copper_ops_by_layer", {}) or {}
    copper_polarity = getattr(parsed_fab, "copper_polarity_by_layer", {}) or {}
    board_outline_mm, board_cutouts_mm = _extract_board_polygons_mm(design_truth)
    layers = _expected_copper_layers(design_truth, copper_ops)
    if not layers:
        return []

    coarse_um = float(
        fab_data.get("raster_coarse_um_per_px", DEFAULT_COARSE_UM_PER_PX)
        if isinstance(fab_data, dict)
        else DEFAULT_COARSE_UM_PER_PX
    )
    fine_um = float(
        fab_data.get("raster_fine_um_per_px", DEFAULT_FINE_UM_PER_PX)
        if isinstance(fab_data, dict)
        else DEFAULT_FINE_UM_PER_PX
    )

    canvas_bounds = _compute_canvas_bounds(design_truth, parsed_fab, alignment, margin_mm=2.0)
    min_x, min_y, max_x, max_y = canvas_bounds
    px_per_mm = 1000.0 / coarse_um
    width_px = max(64, int(math.ceil((max_x - min_x) * px_per_mm)))
    height_px = max(64, int(math.ceil((max_y - min_y) * px_per_mm)))

    pads = [p for p in design_truth.get("pads", []) if p.get("net_name")]
    pth_drills = list(parsed_fab.drills_pth)

    global_uf = _UnionFind()
    pad_layer_roots: dict[str, list[int]] = {}
    pth_layer_roots: dict[int, list[int]] = {idx: [] for idx in range(len(pth_drills))}
    coarse_local_to_global: dict[str, dict[int, int]] = {}
    coarse_local_bboxes_px: dict[str, dict[int, tuple[int, int, int, int]]] = {}

    for layer_name in layers:
        ops = copper_ops[layer_name]
        bitmap = _render_copper_layer_1bit(
            width_px,
            height_px,
            min_x,
            min_y,
            coarse_um,
            ops,
            alignment,
            image_polarity=copper_polarity.get(layer_name, "POS"),
            board_outline_mm=board_outline_mm,
            board_cutouts_mm=board_cutouts_mm,
        )
        labels, layer_bboxes = _connected_components_1bit(bitmap)
        del bitmap
        coarse_local_bboxes_px[layer_name] = layer_bboxes

        pad_queries: list[tuple[str, list[tuple[int, int]]]] = []
        for p in pads:
            p_layer = str(p.get("layer", "top"))
            if p_layer == layer_name or (p_layer == "multi" and layer_name in {"top", "bottom"}):
                pad_queries.append((str(p["pad_id"]), _pad_sample_pixels(p, min_x, min_y, coarse_um)))

        pth_queries: list[tuple[str, list[tuple[int, int]]]] = [
            (str(h_idx), _drill_sample_pixels(hole, alignment, min_x, min_y, coarse_um))
            for h_idx, hole in enumerate(pth_drills)
        ]

        sampled_pads = _sample_labels_from_map(labels, pad_queries, all_hits=False)
        sampled_pths = _sample_labels_from_map(labels, pth_queries, all_hits=True)
        del labels
        gc.collect()

        local_to_global: dict[int, int] = {}

        def _get_gid(local_lbl: int) -> int:
            g_id = local_to_global.get(local_lbl)
            if g_id is None:
                g_id = global_uf.new_root()
                local_to_global[local_lbl] = g_id
            return g_id

        for pid, hit_lbls in sampled_pads.items():
            for lbl in hit_lbls:
                pad_layer_roots.setdefault(pid, []).append(_get_gid(lbl))

        for h_key, hit_lbls in sampled_pths.items():
            h_idx = int(h_key)
            for lbl in hit_lbls:
                pth_layer_roots[h_idx].append(_get_gid(lbl))

        coarse_local_to_global[layer_name] = local_to_global

    # Physical cross-layer & same-layer barrel connectivity ONLY via fabricated PTH drills/slots.
    for roots in pth_layer_roots.values():
        if len(roots) >= 2:
            base = roots[0]
            for other in roots[1:]:
                base = global_uf.union(base, other)

    # Register every unique root per pad (multi-layer THT without PTH yields multiple roots).
    net_to_pad_groups: dict[str, dict[int, list[dict[str, Any]]]] = {}
    root_to_net_pads: dict[int, dict[str, list[dict[str, Any]]]] = {}

    for p in pads:
        pid = str(p["pad_id"])
        net_name = str(p["net_name"])
        roots = pad_layer_roots.get(pid, [])
        if roots:
            unique_roots = sorted({global_uf.find(r) for r in roots})
            for fr in unique_roots:
                net_to_pad_groups.setdefault(net_name, {}).setdefault(fr, []).append(p)
                root_to_net_pads.setdefault(fr, {}).setdefault(net_name, []).append(p)
        else:
            iso_r = global_uf.new_root()
            net_to_pad_groups.setdefault(net_name, {}).setdefault(iso_r, []).append(p)

    findings: list[dict[str, Any]] = []

    # 1. Net Open
    for net_name in sorted(net_to_pad_groups.keys()):
        groups = net_to_pad_groups[net_name]
        if len(groups) <= 1:
            continue
        sorted_groups = sorted(
            (sorted(plist, key=lambda item: str(item["pad_id"])) for plist in groups.values()),
            key=lambda plist: (len(plist), str(plist[0]["pad_id"])),
        )
        broken_group = sorted_groups[0]
        main_group = sorted_groups[-1]
        rep_pad = broken_group[0]
        bx0, by0, bx1, by1 = pad_rotated_bbox(rep_pad)
        desigs = sorted({str(p["designator"]) for p in broken_group if p.get("designator")})
        pids = sorted({str(p["pad_id"]) for p in broken_group})
        probe_hint = ""
        pa = _format_probe_pad(_pick_best_surface_probe_pad(broken_group))
        pb = _format_probe_pad(_pick_best_surface_probe_pad(main_group))
        if pa and pb and pa != pb:
            probe_hint = f" (multimeter probe: {pa} <-> {pb})"
        findings.append(
            make_finding(
                check_type="net_open",
                severity="fatal",
                layer=str(rep_pad.get("layer") or "multi"),
                net_names=[net_name],
                designators=desigs,
                pcb_primitive_ids=pids,
                x=r6(float(rep_pad["x_mm"])),
                y=r6(float(rep_pad["y_mm"])),
                bbox_mm=[bx0, by0, bx1, by1],
                expected=f"Net {net_name} forms 1 connected copper component",
                actual=f"Net {net_name} splits into {len(groups)} disconnected components{probe_hint}",
                delta=float(len(groups) - 1),
                delta_unit="count",
            )
        )

    # 2. Net Short (on-demand 5um/px tiled fine verification only when coarse candidates exist)
    candidate_short_roots = {r for r, net_map in root_to_net_pads.items() if len(net_map) > 1}
    if candidate_short_roots:
        findings.extend(
            _verify_shorts_tiled_fine(
                layers=layers,
                copper_ops=copper_ops,
                copper_polarity_by_layer=copper_polarity,
                board_outline_mm=board_outline_mm,
                board_cutouts_mm=board_cutouts_mm,
                alignment=alignment,
                pads=pads,
                pth_drills=pth_drills,
                candidate_short_roots=candidate_short_roots,
                root_to_net_pads=root_to_net_pads,
                coarse_local_to_global=coarse_local_to_global,
                coarse_local_bboxes_px=coarse_local_bboxes_px,
                global_uf=global_uf,
                canvas_bounds=canvas_bounds,
                coarse_um=coarse_um,
                fine_um=fine_um,
            )
        )

    return findings
