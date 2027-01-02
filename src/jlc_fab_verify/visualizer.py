"""Overlay SVG/PNG rendering, crop evidence generation, and HTML/Markdown reports (Phase 2)."""

from __future__ import annotations

import html
import json
import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .agent_report import build_agent_report, render_agent_markdown
from .aligner import transform_point
from .cost_optimizer import analyze_order_cost_tips
from .copper_render import (
    COPPER_LAYER_COLORS,
    DEFAULT_COPPER_COLOR,
    SECONDARY_BOTTOM_COLOR,
    composite_copper_onto_pil,
    get_copper_layer_color,
    render_copper_layer_data_uri,
)
from .html_report import write_interactive_html_report
from .safety import write_evidence_manifest

MAX_EVIDENCE_CROPS = 50
BG_COLOR = "#0f172a"
PANEL_COLOR = "#1e293b"
OUTLINE_COLOR = "#eab308"
PAD_COLOR = "#38bdf8"
VIA_COLOR = "#22c55e"
FAB_DRILL_COLOR = "#a3e635"
FATAL_ERROR_COLOR = "#ef4444"
WARN_COLOR = "#f59e0b"
TEXT_COLOR = "#f8fafc"
MUTED_TEXT_COLOR = "#94a3b8"


def _board_bounds(design_truth: dict[str, Any]) -> tuple[float, float, float, float]:
    pts: list[tuple[float, float]] = [
        (float(p[0]), float(p[1])) for p in design_truth.get("board_outline_mm", [])
    ]
    for p in design_truth.get("pads", []):
        pts.append((float(p["x_mm"]), float(p["y_mm"])))
    for v in design_truth.get("vias", []):
        pts.append((float(v["x_mm"]), float(v["y_mm"])))
    if not pts:
        return (0.0, 0.0, 50.0, 50.0)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
    if x1 - x0 < 1.0:
        x1 = x0 + 10.0
    if y1 - y0 < 1.0:
        y1 = y0 + 10.0
    return (x0, y0, x1, y1)


def _severity_color(severity: str) -> str:
    return WARN_COLOR if severity == "warn" else FATAL_ERROR_COLOR


def _finding_matches_side(finding: dict[str, Any], side: str) -> bool:
    layer = finding.get("layer")
    if isinstance(layer, str) and layer.startswith("inner"):
        return True
    return layer in {side, "multi", "outline", None}


def _mm_to_px(
    x_mm: float,
    y_mm: float,
    bounds: tuple[float, float, float, float],
    scale: float,
    margin_px: int,
    top_offset_px: int = 0,
) -> tuple[float, float]:
    x0, _y0, _x1, y1 = bounds
    px = margin_px + (x_mm - x0) * scale
    py = top_offset_px + margin_px + (y1 - y_mm) * scale
    return px, py


def _in_bounds(
    x: float,
    y: float,
    bounds: tuple[float, float, float, float],
    pad_mm: float = 1.0,
) -> bool:
    return (
        bounds[0] - pad_mm <= x <= bounds[2] + pad_mm
        and bounds[1] - pad_mm <= y <= bounds[3] + pad_mm
    )


def _rotated_rect_px(
    cx_mm: float,
    cy_mm: float,
    w_mm: float,
    h_mm: float,
    rot_deg: float,
    bounds: tuple[float, float, float, float],
    scale: float,
    margin_px: int,
    top_offset_px: int,
) -> list[tuple[float, float]]:
    hw = w_mm * 0.5
    hh = h_mm * 0.5
    rad = math.radians(rot_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    corners = ((-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh))
    return [
        _mm_to_px(
            cx_mm + lx * ca - ly * sa,
            cy_mm + lx * sa + ly * ca,
            bounds,
            scale,
            margin_px,
            top_offset_px,
        )
        for lx, ly in corners
    ]


def _draw_pad_pil(
    draw: ImageDraw.ImageDraw,
    pad: dict[str, Any],
    bounds: tuple[float, float, float, float],
    scale: float,
    margin_px: int,
    top_offset_px: int,
    *,
    fill: Any = (14, 165, 233, 52),
    outline: Any = (56, 189, 248, 255),
) -> None:
    px_mm, py_mm = float(pad["x_mm"]), float(pad["y_mm"])
    pw = float(pad["width_mm"])
    ph = float(pad["height_mm"])
    if str(pad.get("shape") or "").lower() == "circle":
        d = max(pw, ph)
        p0 = _mm_to_px(px_mm - d * 0.5, py_mm + d * 0.5, bounds, scale, margin_px, top_offset_px)
        p1 = _mm_to_px(px_mm + d * 0.5, py_mm - d * 0.5, bounds, scale, margin_px, top_offset_px)
        draw.ellipse([p0[0], p0[1], p1[0], p1[1]], outline=outline, fill=fill)
    else:
        poly = _rotated_rect_px(
            px_mm,
            py_mm,
            pw,
            ph,
            float(pad.get("rotation_deg", 0.0)),
            bounds,
            scale,
            margin_px,
            top_offset_px,
        )
        draw.polygon(poly, outline=outline, fill=fill)


def _draw_pads_translucent_pil(
    img: Image.Image,
    pads: list[dict[str, Any]],
    *,
    allowed_layers: set[str],
    bounds: tuple[float, float, float, float],
    scale: float,
    margin_px: int,
    top_offset_px: int,
    in_bounds_pad_mm: float | None = None,
) -> None:
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    pad_draw = ImageDraw.Draw(overlay)
    for pad in pads:
        if pad.get("layer") not in allowed_layers:
            continue
        if in_bounds_pad_mm is not None and not _in_bounds(
            float(pad["x_mm"]), float(pad["y_mm"]), bounds, pad_mm=in_bounds_pad_mm
        ):
            continue
        _draw_pad_pil(pad_draw, pad, bounds, scale, margin_px, top_offset_px)
    composited = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    img.paste(composited)


def _crop_copper_specs(
    finding: dict[str, Any],
    parsed_fab: Any | None,
) -> list[tuple[str, tuple[int, int, int], float]]:
    if parsed_fab is None:
        return []
    copper_ops = getattr(parsed_fab, "copper_ops_by_layer", None) or {}
    finding_layer = str(finding.get("layer") or "").strip().lower()
    if finding_layer in copper_ops:
        return [(finding_layer, get_copper_layer_color(finding_layer), 0.88)]
    specs: list[tuple[str, tuple[int, int, int], float]] = []
    if "bottom" in copper_ops:
        specs.append(("bottom", SECONDARY_BOTTOM_COLOR, 0.42))
    if "top" in copper_ops:
        specs.append(("top", COPPER_LAYER_COLORS["top"], 0.82))
    return specs


def _place_non_overlapping_label(
    lx: float,
    ly: float,
    text: str,
    placed: list[tuple[float, float, float, float]],
    *,
    min_y: float,
    fallback_below_y: float,
) -> tuple[float, float]:
    lw = max(24.0, len(text) * 7.0 + 4.0)
    lh = 13.0
    cand_y = ly
    for _ in range(8):
        box = (lx, cand_y, lx + lw, cand_y + lh)
        if not any(
            not (box[2] < p[0] or box[0] > p[2] or box[3] < p[1] or box[1] > p[3])
            for p in placed
        ):
            placed.append(box)
            return lx, cand_y
        if cand_y - lh >= min_y:
            cand_y -= lh
        else:
            cand_y = fallback_below_y + len(placed) * lh
            fallback_below_y += lh
    placed.append((lx, cand_y, lx + lw, cand_y + lh))
    return lx, cand_y


def _render_crop_png(
    crop_path: Path,
    finding: dict[str, Any],
    design_truth: dict[str, Any],
    alignment: dict[str, Any],
    parsed_fab: Any | None,
) -> None:
    bx0, by0, bx1, by1 = [float(v) for v in finding["location_mm"]["bbox_mm"]]
    cx = (bx0 + bx1) * 0.5
    cy = (by0 + by1) * 0.5
    span = max(bx1 - bx0, by1 - by0, 0.5)
    half_view = max(1.5, span * 0.9 + 0.8)

    size_px = 400
    header_h = 34
    footer_h = 22
    margin_px = 16
    draw_span = size_px - header_h - footer_h - 2 * margin_px
    avail_w = size_px - 2 * margin_px
    half_view_x = half_view * (avail_w / max(draw_span, 1))
    bounds = (cx - half_view_x, cy - half_view, cx + half_view_x, cy + half_view)
    scale = draw_span / max(bounds[3] - bounds[1], 1e-6)

    img = Image.new("RGB", (size_px, size_px), BG_COLOR)
    font = ImageFont.load_default()

    # 1. Real Gerber copper layer(s) under truth pads
    copper_specs = _crop_copper_specs(finding, parsed_fab)
    composite_copper_onto_pil(
        img,
        parsed_fab,
        copper_specs,
        design_truth,
        alignment,
        bounds=bounds,
        scale=scale,
        margin_px=margin_px,
        top_offset_px=header_h,
        height_limit_px=size_px - footer_h,
        filter_to_view=True,
    )

    # 2. Truth pads (translucent cyan fill so Gerber copper traces/bridges stay visible)
    finding_side = finding.get("layer")
    allowed_pad_layers = (
        {finding_side, "multi"}
        if finding_side in {"top", "bottom"}
        else {"top", "bottom", "multi"}
    )
    _draw_pads_translucent_pil(
        img,
        design_truth.get("pads", []),
        allowed_layers=allowed_pad_layers,
        bounds=bounds,
        scale=scale,
        margin_px=margin_px,
        top_offset_px=header_h,
        in_bounds_pad_mm=2.0,
    )

    draw = ImageDraw.Draw(img)

    # Board outline & cutouts
    outline_pts = design_truth.get("board_outline_mm") or []
    if len(outline_pts) >= 3:
        pts_px = [
            _mm_to_px(float(p[0]), float(p[1]), bounds, scale, margin_px, header_h)
            for p in outline_pts
        ]
        pts_px.append(pts_px[0])
        draw.line(pts_px, fill=OUTLINE_COLOR, width=2)
    for cutout in design_truth.get("cutouts", []):
        cpts = cutout.get("polygon_mm") or []
        if len(cpts) >= 3:
            cpts_px = [
                _mm_to_px(float(p[0]), float(p[1]), bounds, scale, margin_px, header_h)
                for p in cpts
            ]
            cpts_px.append(cpts_px[0])
            draw.line(cpts_px, fill=OUTLINE_COLOR, width=1)

    # Truth vias
    for via in design_truth.get("vias", []):
        vx_mm, vy_mm = float(via["x_mm"]), float(via["y_mm"])
        if not _in_bounds(vx_mm, vy_mm, bounds, pad_mm=1.0):
            continue
        r = max(2.0, float(via["outer_diameter_mm"]) * 0.5 * scale)
        vx, vy = _mm_to_px(vx_mm, vy_mm, bounds, scale, margin_px, header_h)
        draw.ellipse([vx - r, vy - r, vx + r, vy + r], outline=VIA_COLOR, width=2)

    # Optional aligned fab flashes & drills
    if parsed_fab is not None:
        side = finding.get("layer")
        align_rot = float(alignment.get("rotation_deg", 0.0))
        flash_layers = (
            [f"{side}_mask", f"{side}_paste"]
            if side in {"top", "bottom"}
            else ["top_mask", "bottom_mask"]
        )
        for fl_layer in flash_layers:
            for fl in parsed_fab.flashes_by_layer.get(fl_layer, []):
                fx, fy = transform_point(fl.x_mm, fl.y_mm, alignment)
                if not _in_bounds(fx, fy, bounds, pad_mm=2.0):
                    continue
                if fl.shape == "circle":
                    r_fl = max(fl.width_mm, fl.height_mm) * 0.5
                    p0 = _mm_to_px(fx - r_fl, fy + r_fl, bounds, scale, margin_px, header_h)
                    p1 = _mm_to_px(fx + r_fl, fy - r_fl, bounds, scale, margin_px, header_h)
                    draw.ellipse([p0[0], p0[1], p1[0], p1[1]], outline=MUTED_TEXT_COLOR, width=1)
                else:
                    poly = _rotated_rect_px(
                        fx, fy, fl.width_mm, fl.height_mm, align_rot, bounds, scale, margin_px, header_h
                    )
                    draw.polygon(poly, outline=MUTED_TEXT_COLOR)

        for hole in parsed_fab.drills_pth + parsed_fab.drills_npth:
            hx, hy = transform_point(hole.x_mm, hole.y_mm, alignment)
            if not _in_bounds(hx, hy, bounds, pad_mm=1.0):
                continue
            r = max(2.0, hole.diameter_mm * 0.5 * scale)
            hpx, hpy = _mm_to_px(hx, hy, bounds, scale, margin_px, header_h)
            draw.ellipse([hpx - r, hpy - r, hpx + r, hpy + r], outline=FAB_DRILL_COLOR, width=2)

    # Finding highlight rectangle
    hl_col = _severity_color(str(finding["severity"]))
    hp0 = _mm_to_px(bx0, by1, bounds, scale, margin_px, header_h)
    hp1 = _mm_to_px(bx1, by0, bounds, scale, margin_px, header_h)
    pad_box = 4
    draw.rectangle(
        [hp0[0] - pad_box, hp0[1] - pad_box, hp1[0] + pad_box, hp1[1] + pad_box],
        outline=hl_col,
        width=3,
    )

    # Header and footer bars (drawn last so they stay crisp over edges)
    draw.rectangle([0, 0, size_px, header_h], fill=PANEL_COLOR)
    layer_label = str(finding.get("layer") or "multi")
    refs = finding.get("net_names") or finding.get("designators") or []
    ref_hint = ", ".join(str(r) for r in refs[:2])
    header_txt = f"{finding['finding_id']} | {str(finding['severity']).upper()} | {finding['check_type']} ({layer_label})"
    if ref_hint:
        header_txt = f"{header_txt} | {ref_hint}"
    draw.text((10, 10), header_txt[:60], fill=TEXT_COLOR, font=font)

    draw.rectangle([0, size_px - footer_h, size_px, size_px], fill=PANEL_COLOR)
    draw.text(
        (10, size_px - footer_h + 5),
        "Orange: Gerber Cu | Cyan: Truth | Green: Via/Drill | Red: Defect",
        fill=MUTED_TEXT_COLOR,
        font=font,
    )

    crop_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(crop_path, format="PNG")


def _render_board_png(
    out_path: Path,
    side: str,
    design_truth: dict[str, Any],
    alignment: dict[str, Any],
    findings: list[dict[str, Any]],
    parsed_fab: Any | None,
) -> None:
    bounds = _board_bounds(design_truth)
    bw = bounds[2] - bounds[0]
    bh = bounds[3] - bounds[1]
    max_dim = 1400
    margin_px = 40
    legend_h = 46
    scale = min(
        (max_dim - 2 * margin_px) / max(bw, 1e-6),
        (max_dim - legend_h - 2 * margin_px) / max(bh, 1e-6),
    )
    width_px = max(640, min(max_dim, int(round(2 * margin_px + bw * scale))))
    draw_h = int(round(bh * scale))
    height_px = max(420, min(max_dim, legend_h + 2 * margin_px + draw_h))

    img = Image.new("RGB", (width_px, height_px), BG_COLOR)
    font = ImageFont.load_default()

    # Real Gerber copper layer for this side (moderate opacity so finding boxes stay high-contrast)
    side_rgb = get_copper_layer_color(side)
    composite_copper_onto_pil(
        img,
        parsed_fab,
        [(side, side_rgb, 0.56)],
        design_truth,
        alignment,
        bounds=bounds,
        scale=scale,
        margin_px=margin_px,
        top_offset_px=legend_h,
        filter_to_view=False,
    )

    # Truth pads (translucent cyan fill so Gerber copper shines through)
    _draw_pads_translucent_pil(
        img,
        design_truth.get("pads", []),
        allowed_layers={side, "multi"},
        bounds=bounds,
        scale=scale,
        margin_px=margin_px,
        top_offset_px=legend_h,
    )

    draw = ImageDraw.Draw(img)

    # Legend bar (drawn after copper composite so legend stays solid)
    draw.rectangle([0, 0, width_px, legend_h], fill=PANEL_COLOR)
    legend_text = (
        f"jlc-fab-verify Overlay ({side.upper()})  |  "
        "Orange/Violet: Gerber Cu  Cyan: Truth Pads  Yellow: Outline  Green: Vias/Drills  Red/Amber: Findings"
    )
    draw.text((16, 16), legend_text, fill=TEXT_COLOR, font=font)

    outline_pts = design_truth.get("board_outline_mm") or []
    if len(outline_pts) >= 3:
        pts_px = [
            _mm_to_px(float(p[0]), float(p[1]), bounds, scale, margin_px, legend_h)
            for p in outline_pts
        ]
        pts_px.append(pts_px[0])
        draw.line(pts_px, fill=OUTLINE_COLOR, width=3)

    for cutout in design_truth.get("cutouts", []):
        cpts = cutout.get("polygon_mm") or []
        if len(cpts) >= 3:
            cpts_px = [
                _mm_to_px(float(p[0]), float(p[1]), bounds, scale, margin_px, legend_h)
                for p in cpts
            ]
            cpts_px.append(cpts_px[0])
            draw.line(cpts_px, fill=OUTLINE_COLOR, width=2)

    for via in design_truth.get("vias", []):
        r = max(2.0, float(via["outer_diameter_mm"]) * 0.5 * scale)
        vx, vy = _mm_to_px(float(via["x_mm"]), float(via["y_mm"]), bounds, scale, margin_px, legend_h)
        draw.ellipse([vx - r, vy - r, vx + r, vy + r], outline=VIA_COLOR, width=1)

    if parsed_fab is not None:
        for hole in parsed_fab.drills_pth + parsed_fab.drills_npth:
            hx, hy = transform_point(hole.x_mm, hole.y_mm, alignment)
            r = max(1.5, hole.diameter_mm * 0.5 * scale)
            hpx, hpy = _mm_to_px(hx, hy, bounds, scale, margin_px, legend_h)
            draw.ellipse([hpx - r, hpy - r, hpx + r, hpy + r], outline=FAB_DRILL_COLOR, width=1)

    side_findings = [item for item in findings if _finding_matches_side(item, side)]
    for item in side_findings:
        bx0, by0, bx1, by1 = [float(v) for v in item["location_mm"]["bbox_mm"]]
        hp0 = _mm_to_px(bx0, by1, bounds, scale, margin_px, legend_h)
        hp1 = _mm_to_px(bx1, by0, bounds, scale, margin_px, legend_h)
        col = _severity_color(str(item["severity"]))
        draw.rectangle([hp0[0] - 5, hp0[1] - 5, hp1[0] + 5, hp1[1] + 5], outline="#020617", width=6)
        draw.rectangle([hp0[0] - 4, hp0[1] - 4, hp1[0] + 4, hp1[1] + 4], outline=col, width=3)

    placed_labels: list[tuple[float, float, float, float]] = []
    for item in side_findings:
        bx0, by0, bx1, by1 = [float(v) for v in item["location_mm"]["bbox_mm"]]
        hp0 = _mm_to_px(bx0, by1, bounds, scale, margin_px, legend_h)
        hp1 = _mm_to_px(bx1, by0, bounds, scale, margin_px, legend_h)
        col = _severity_color(str(item["severity"]))
        fid_txt = str(item["finding_id"])
        lx, ly = _place_non_overlapping_label(
            hp0[0],
            max(float(legend_h + 2), hp0[1] - 16.0),
            fid_txt,
            placed_labels,
            min_y=float(legend_h + 2),
            fallback_below_y=hp1[1] + 6.0,
        )
        lw = max(34.0, len(fid_txt) * 6.5 + 8.0)
        draw.rectangle([lx - 2, ly - 1, lx + lw, ly + 12], fill="#020617", outline=col, width=1)
        draw.text((lx + 2, ly + 1), fid_txt, fill="#ffffff", font=font)

    img.save(out_path, format="PNG")


def _render_board_svg(
    out_path: Path,
    side: str,
    design_truth: dict[str, Any],
    alignment: dict[str, Any],
    findings: list[dict[str, Any]],
    parsed_fab: Any | None,
) -> None:
    bounds = _board_bounds(design_truth)
    bw = bounds[2] - bounds[0]
    bh = bounds[3] - bounds[1]
    width_px = 1200.0
    margin_px = 36
    max_dim = 1400.0
    legend_h = 40
    scale = min(
        (max_dim - 2 * margin_px) / max(bw, 1e-6),
        (max_dim - legend_h - 2 * margin_px) / max(bh, 1e-6),
    )
    width_px = max(640.0, min(max_dim, 2 * margin_px + bw * scale))
    height_px = max(380.0, min(max_dim, legend_h + 2 * margin_px + bh * scale))

    w_int = int(width_px)
    h_int = int(round(height_px))
    parts: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w_int}" '
            f'height="{h_int}" viewBox="0 0 {w_int} {h_int}">'
        ),
        f'<rect width="100%" height="100%" fill="{BG_COLOR}"/>',
        f'<rect x="0" y="0" width="{w_int}" height="{legend_h}" fill="{PANEL_COLOR}"/>',
        (
            f'<text x="16" y="25" fill="{TEXT_COLOR}" font-family="monospace" font-size="13">'
            f"jlc-fab-verify Overlay ({side.upper()}) | Copper: Gerber Cu | Cyan: Truth Pads | Yellow: Outline | Green: Drills | Red/Amber: Findings"
            "</text>"
        ),
    ]

    outline_pts = design_truth.get("board_outline_mm") or []
    if len(outline_pts) >= 3:
        pts_str = " ".join(
            f"{px:.2f},{py:.2f}"
            for p in outline_pts
            for px, py in [_mm_to_px(float(p[0]), float(p[1]), bounds, scale, margin_px, legend_h)]
        )
        parts.append(
            f'<polygon points="{pts_str}" fill="none" stroke="{OUTLINE_COLOR}" stroke-width="2.5"/>'
        )

    for cutout in design_truth.get("cutouts", []):
        cpts = cutout.get("polygon_mm") or []
        if len(cpts) >= 3:
            pts_str = " ".join(
                f"{px:.2f},{py:.2f}"
                for p in cpts
                for px, py in [_mm_to_px(float(p[0]), float(p[1]), bounds, scale, margin_px, legend_h)]
            )
            parts.append(
                f'<polygon points="{pts_str}" fill="none" stroke="{OUTLINE_COLOR}" stroke-width="1.5"/>'
            )

    copper_uri = render_copper_layer_data_uri(
        parsed_fab,
        side,
        design_truth,
        alignment,
        bounds=bounds,
        scale=scale,
        margin_px=margin_px,
        width_px=w_int,
        height_px=h_int,
        top_offset_px=legend_h,
        rgb=get_copper_layer_color(side),
    )
    if copper_uri:
        parts.append(
            f'<g data-layer="copper"><image href="{copper_uri}" x="0" y="0" '
            f'width="{w_int}" height="{h_int}" preserveAspectRatio="none" '
            f'style="image-rendering:pixelated;opacity:0.84;"/></g>'
        )

    for pad in design_truth.get("pads", []):
        if pad.get("layer") not in {side, "multi"}:
            continue
        px_mm, py_mm = float(pad["x_mm"]), float(pad["y_mm"])
        pw, ph = float(pad["width_mm"]) * scale, float(pad["height_mm"]) * scale
        cx, cy = _mm_to_px(px_mm, py_mm, bounds, scale, margin_px, legend_h)
        if str(pad.get("shape") or "").lower() == "circle":
            r = max(0.5, max(pw, ph) * 0.5)
            parts.append(
                f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" '
                f'fill="#0c4a6e" fill-opacity="0.24" stroke="{PAD_COLOR}" stroke-width="0.8"/>'
            )
        else:
            rot = -float(pad.get("rotation_deg", 0.0))
            x = cx - pw * 0.5
            y = cy - ph * 0.5
            parts.append(
                f'<rect x="{x:.2f}" y="{y:.2f}" width="{max(pw, 1.0):.2f}" height="{max(ph, 1.0):.2f}" '
                f'fill="#0c4a6e" fill-opacity="0.24" stroke="{PAD_COLOR}" stroke-width="0.8" '
                f'transform="rotate({rot:.2f} {cx:.2f} {cy:.2f})"/>'
            )

    if parsed_fab is not None:
        for hole in parsed_fab.drills_pth + parsed_fab.drills_npth:
            hx, hy = transform_point(hole.x_mm, hole.y_mm, alignment)
            cx, cy = _mm_to_px(hx, hy, bounds, scale, margin_px, legend_h)
            r = max(1.2, hole.diameter_mm * 0.5 * scale)
            parts.append(
                f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" fill="none" stroke="{VIA_COLOR}" stroke-width="1"/>'
            )
    else:
        for via in design_truth.get("vias", []):
            cx, cy = _mm_to_px(float(via["x_mm"]), float(via["y_mm"]), bounds, scale, margin_px, legend_h)
            r = max(1.2, float(via["hole_diameter_mm"]) * 0.5 * scale)
            parts.append(
                f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" fill="none" stroke="{VIA_COLOR}" stroke-width="1"/>'
            )

    for item in findings:
        if not _finding_matches_side(item, side):
            continue
        bx0, by0, bx1, by1 = [float(v) for v in item["location_mm"]["bbox_mm"]]
        p0 = _mm_to_px(bx0, by1, bounds, scale, margin_px, legend_h)
        p1 = _mm_to_px(bx1, by0, bounds, scale, margin_px, legend_h)
        rw = max(8.0, p1[0] - p0[0] + 8.0)
        rh = max(8.0, p1[1] - p0[1] + 8.0)
        rx = p0[0] - 4.0
        ry = p0[1] - 4.0
        col = _severity_color(str(item["severity"]))
        tip = html.escape(f"{item['finding_id']} [{item['severity']}] {item['check_type']}: {item['actual']}")
        parts.append(
            f'<g><title>{tip}</title>'
            f'<rect x="{rx:.2f}" y="{ry:.2f}" width="{rw:.2f}" height="{rh:.2f}" '
            f'fill="{col}" fill-opacity="0.15" stroke="{col}" stroke-width="2.5"/>'
            f'<text x="{rx:.2f}" y="{max(legend_h + 12.0, ry - 4.0):.2f}" fill="{col}" '
            f'font-family="monospace" font-size="11">{html.escape(str(item["finding_id"]))}</text>'
            "</g>"
        )

    parts.append("</svg>")
    out_path.write_text("\n".join(parts), encoding="utf-8")


def _write_markdown_report(
    out_path: Path,
    design_truth: dict[str, Any],
    fab_index: dict[str, Any],
    verify_findings: dict[str, Any],
) -> None:
    summary = verify_findings["summary"]
    counts = summary["counts_by_severity"]
    align = fab_index["alignment"]
    thresh = summary["threshold_used"]

    lines = [
        "# jlc-fab-verify Verification Report",
        "",
        "## Execution Summary",
        "",
        f"- **Tool Version**: `{verify_findings['tool_version']}`",
        f"- **Project**: `{design_truth['meta']['project_id']}` (variant `{verify_findings['variant']}`, `{verify_findings['layer_count']}` copper layers)",
        f"- **Truth Mode**: `{verify_findings['truth_mode']}`",
        f"- **Status**: **{str(summary['status']).upper()}** (`fatal={counts['fatal']}`, `error={counts['error']}`, `warn={counts['warn']}`)",
        (
            f"- **Rigid Alignment**: `dx={align['dx_mm']} mm`, `dy={align['dy_mm']} mm`, "
            f"`rotation={align['rotation_deg']} deg`, `scale_factor={align['scale_factor']}`, "
            f"`max_residual_mm={align['max_residual_mm']} mm`, `passed={align['passed']}`"
        ),
        (
            f"- **Dynamic Thresholds**: `pad_mask={thresh['pad_mask_mm']} mm`, "
            f"`stencil={thresh['stencil_mm']} mm`, `drill={thresh['drill_mm']} mm`, "
            f"`cpl={thresh['cpl_mm']} mm / {thresh['cpl_deg']} deg`"
        ),
        f"- **Performance**: `{summary['runtime_ms']} ms`, peak working set `{summary['peak_memory_mb']} MB`",
        f"- **Coverage**: {', '.join(f'`{c}`' for c in verify_findings['coverage'])}",
        "",
        "### Known Limitations",
        "",
    ]
    for lim in verify_findings["limitations"]:
        lines.append(f"- {lim}")

    if summary["degraded_checks"]:
        lines.extend(["", "### Degraded / Skipped Checks", ""])
        for dc in summary["degraded_checks"]:
            lines.append(
                f"- `{dc['check_name']}`: {dc['reason']} (fallback: {dc['fallback_applied']})"
            )

    lines.extend(["", "## Findings", ""])
    findings = verify_findings["findings"]
    if not findings:
        lines.append("No discrepancies detected across covered deterministic checks.")
    else:
        lines.extend(
            [
                "| ID | Severity | Check | Layer | Designators / Nets | Expected | Actual | Delta | Evidence |",
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for f in findings:
            refs = ", ".join(f.get("designators") or []) or ", ".join(f.get("net_names") or []) or "-"
            delta_str = (
                f"{f['delta']} {f['delta_unit'] or ''}".strip()
                if f.get("delta") is not None
                else "-"
            )
            crop = f.get("evidence_crop_path")
            crop_md = f"[{Path(crop).name}]({crop})" if crop else "-"
            exp = str(f["expected"]).replace("|", "\\|")
            act = str(f["actual"]).replace("|", "\\|")
            lines.append(
                f"| `{f['finding_id']}` | `{f['severity']}` | `{f['check_type']}` | `{f['layer'] or '-'}` | "
                f"{refs} | {exp} | {act} | {delta_str} | {crop_md} |"
            )

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def render_verification_outputs(
    out_dir: Path,
    design_truth: dict[str, Any],
    fab_index: dict[str, Any],
    verify_findings: dict[str, Any],
    *,
    parsed_fab: Any | None = None,
    report_format: str = "all",
    overlay_format: str = "both",
    project_path: Path | None = None,
    truth_path: Path | None = None,
    package_path: Path | None = None,
    strict: bool = False,
) -> list[Path]:
    """Render verification reports, overlay highlights, and evidence crops into out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    alignment = fab_index["alignment"]
    findings = verify_findings["findings"]

    # 1. Generate evidence crops BEFORE serializing verify_findings.json/reports
    if overlay_format in {"png", "both"} and findings:
        for finding in findings[:MAX_EVIDENCE_CROPS]:
            rel_crop = f"crops/{finding['finding_id']}_{finding['check_type']}.png"
            crop_path = out_dir / rel_crop
            _render_crop_png(crop_path, finding, design_truth, alignment, parsed_fab)
            finding["evidence_crop_path"] = rel_crop
            written.append(crop_path)

    # 2. Full-board Top & Bottom overlays
    if overlay_format in {"svg", "both"}:
        for side in ("top", "bottom"):
            svg_path = out_dir / f"overlay_{side}.svg"
            _render_board_svg(svg_path, side, design_truth, alignment, findings, parsed_fab)
            written.append(svg_path)

    if overlay_format in {"png", "both"}:
        for side in ("top", "bottom"):
            png_path = out_dir / f"overlay_{side}.png"
            _render_board_png(png_path, side, design_truth, alignment, findings, parsed_fab)
            written.append(png_path)

    # 3. Reports & sidecar cost/free-proto summary
    tips_payload: dict[str, Any] | None = None
    if report_format in {"json", "html", "agent", "all"}:
        try:
            bom_rows = getattr(parsed_fab, "bom_rows", None) if parsed_fab is not None else None
            tips_payload = analyze_order_cost_tips(
                design_truth,
                bom_rows,
                parsed_fab=parsed_fab,
                alignment=alignment,
            )
            tips_path = out_dir / "order_cost_tips.json"
            tips_path.write_text(
                json.dumps(tips_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            written.append(tips_path)
        except OSError:
            pass

    if report_format in {"json", "all"}:
        for fname, payload in (
            ("design_truth.json", design_truth),
            ("fab_package_index.json", fab_index),
            ("verify_findings.json", verify_findings),
        ):
            jp = out_dir / fname
            jp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            written.append(jp)

    if report_format in {"md", "all"}:
        md_path = out_dir / "report.md"
        _write_markdown_report(md_path, design_truth, fab_index, verify_findings)
        written.append(md_path)

    if report_format in {"html", "all"}:
        html_path = out_dir / "report.html"
        write_interactive_html_report(
            html_path,
            design_truth,
            fab_index,
            verify_findings,
            overlay_format=overlay_format,
            parsed_fab=parsed_fab,
            out_dir=out_dir,
            precomputed_cost_tips=tips_payload,
        )
        written.append(html_path)

    if report_format in {"agent", "all"}:
        agent_payload = build_agent_report(
            design_truth,
            fab_index,
            verify_findings,
            out_dir=out_dir,
            project_path=project_path,
            truth_path=truth_path,
            package_path=package_path,
            strict=strict,
        )
        agent_json_path = out_dir / "agent_report.json"
        agent_json_path.write_text(
            json.dumps(agent_payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        written.append(agent_json_path)

        agent_md_path = out_dir / "agent_summary.md"
        agent_md_path.write_text(render_agent_markdown(agent_payload), encoding="utf-8")
        written.append(agent_md_path)

    if report_format in {"json", "md", "html", "agent", "all"}:
        try:
            manifest_path = write_evidence_manifest(
                out_dir,
                tool_version=str(verify_findings.get("tool_version") or ""),
                verdict=str((verify_findings.get("summary") or {}).get("status") or "fail"),
                variant=str(verify_findings.get("variant") or "default"),
                project_sha256=str((design_truth.get("meta") or {}).get("source_dir_sha256") or ""),
                package_sha256=str(fab_index.get("package_sha256") or ""),
            )
            written.append(manifest_path)
        except OSError:
            pass

    return written
