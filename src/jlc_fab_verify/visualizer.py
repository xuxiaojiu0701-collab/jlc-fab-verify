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
) -> None:
    px_mm, py_mm = float(pad["x_mm"]), float(pad["y_mm"])
    pw = float(pad["width_mm"])
    ph = float(pad["height_mm"])
    if str(pad.get("shape") or "").lower() == "circle":
        d = max(pw, ph)
        p0 = _mm_to_px(px_mm - d * 0.5, py_mm + d * 0.5, bounds, scale, margin_px, top_offset_px)
        p1 = _mm_to_px(px_mm + d * 0.5, py_mm - d * 0.5, bounds, scale, margin_px, top_offset_px)
        draw.ellipse([p0[0], p0[1], p1[0], p1[1]], outline=PAD_COLOR, fill="#0c4a6e")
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
        draw.polygon(poly, outline=PAD_COLOR, fill="#0c4a6e")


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
    bounds = (cx - half_view, cy - half_view, cx + half_view, cy + half_view)

    size_px = 400
    header_h = 34
    margin_px = 16
    draw_span = size_px - header_h - 2 * margin_px
    scale = draw_span / max(bounds[2] - bounds[0], bounds[3] - bounds[1], 1e-6)

    img = Image.new("RGB", (size_px, size_px), BG_COLOR)
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()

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

    # Truth pads (filtered by finding side when finding targets top or bottom)
    finding_side = finding.get("layer")
    for pad in design_truth.get("pads", []):
        if finding_side in {"top", "bottom"} and pad.get("layer") not in {finding_side, "multi"}:
            continue
        px_mm, py_mm = float(pad["x_mm"]), float(pad["y_mm"])
        if not _in_bounds(px_mm, py_mm, bounds, pad_mm=2.0):
            continue
        _draw_pad_pil(draw, pad, bounds, scale, margin_px, header_h)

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

    # Header bar (drawn last so it sits cleanly on top)
    draw.rectangle([0, 0, size_px, header_h], fill=PANEL_COLOR)
    header_txt = f"{finding['finding_id']} | {str(finding['severity']).upper()} | {finding['check_type']}"
    draw.text((10, 10), header_txt[:54], fill=TEXT_COLOR, font=font)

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
    width_px = 1400
    margin_px = 40
    legend_h = 46
    scale = (width_px - 2 * margin_px) / max(bw, 1e-6)
    draw_h = int(round(bh * scale))
    height_px = max(420, legend_h + 2 * margin_px + draw_h)

    img = Image.new("RGB", (width_px, height_px), BG_COLOR)
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()

    # Legend bar
    draw.rectangle([0, 0, width_px, legend_h], fill=PANEL_COLOR)
    legend_text = (
        f"jlc-fab-verify Overlay ({side.upper()})  |  "
        "Yellow: Outline  Blue: Pads  Green: Vias/Drills  Red: Fatal/Error  Amber: Warn"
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

    for pad in design_truth.get("pads", []):
        if pad.get("layer") not in {side, "multi"}:
            continue
        _draw_pad_pil(draw, pad, bounds, scale, margin_px, legend_h)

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

    for item in findings:
        if not _finding_matches_side(item, side):
            continue
        bx0, by0, bx1, by1 = [float(v) for v in item["location_mm"]["bbox_mm"]]
        hp0 = _mm_to_px(bx0, by1, bounds, scale, margin_px, legend_h)
        hp1 = _mm_to_px(bx1, by0, bounds, scale, margin_px, legend_h)
        col = _severity_color(str(item["severity"]))
        draw.rectangle([hp0[0] - 4, hp0[1] - 4, hp1[0] + 4, hp1[1] + 4], outline=col, width=3)
        draw.text((hp0[0], max(legend_h + 2, hp0[1] - 14)), str(item["finding_id"]), fill=col, font=font)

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
    legend_h = 40
    scale = (width_px - 2 * margin_px) / max(bw, 1e-6)
    height_px = max(380.0, legend_h + 2 * margin_px + bh * scale)

    parts: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{int(width_px)}" '
            f'height="{int(round(height_px))}" viewBox="0 0 {int(width_px)} {int(round(height_px))}">'
        ),
        f'<rect width="100%" height="100%" fill="{BG_COLOR}"/>',
        f'<rect x="0" y="0" width="{int(width_px)}" height="{legend_h}" fill="{PANEL_COLOR}"/>',
        (
            f'<text x="16" y="25" fill="{TEXT_COLOR}" font-family="monospace" font-size="13">'
            f"jlc-fab-verify Overlay ({side.upper()}) | Yellow: Outline | Blue: Pads | Green: Drills | Red/Amber: Findings"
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
                f'fill="#0c4a6e" fill-opacity="0.7" stroke="{PAD_COLOR}" stroke-width="0.8"/>'
            )
        else:
            rot = -float(pad.get("rotation_deg", 0.0))
            x = cx - pw * 0.5
            y = cy - ph * 0.5
            parts.append(
                f'<rect x="{x:.2f}" y="{y:.2f}" width="{max(pw, 1.0):.2f}" height="{max(ph, 1.0):.2f}" '
                f'fill="#0c4a6e" fill-opacity="0.7" stroke="{PAD_COLOR}" stroke-width="0.8" '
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


def _write_html_report(
    out_path: Path,
    design_truth: dict[str, Any],
    fab_index: dict[str, Any],
    verify_findings: dict[str, Any],
    overlay_format: str,
) -> None:
    summary = verify_findings["summary"]
    counts = summary["counts_by_severity"]
    align = fab_index["alignment"]
    thresh = summary["threshold_used"]
    status = str(summary["status"]).upper()
    badge_bg = "#16a34a" if summary["status"] == "pass" else "#dc2626"

    coverage_html = ", ".join(
        f"<code>{html.escape(str(c))}</code>" for c in verify_findings.get("coverage", [])
    )
    limitations_items = "".join(
        f"<li>{html.escape(str(lim))}</li>" for lim in verify_findings.get("limitations", [])
    )
    degraded_list = summary.get("degraded_checks") or []
    degraded_html = ""
    if degraded_list:
        d_items = "".join(
            "<li><code>"
            + html.escape(str(dc["check_name"]))
            + "</code>: "
            + html.escape(str(dc["reason"]))
            + " <em>(fallback: "
            + html.escape(str(dc["fallback_applied"]))
            + ")</em></li>"
            for dc in degraded_list
        )
        degraded_html = f'<div class="card"><h3>Degraded / Skipped Checks</h3><ul>{d_items}</ul></div>'

    overlay_cards: list[str] = []
    for side in ("top", "bottom"):
        if overlay_format in {"png", "both"}:
            img_name = f"overlay_{side}.png"
            overlay_cards.append(
                f'<div class="card"><h3>{side.upper()} Overlay</h3>'
                f'<img src="{img_name}" alt="{side} overlay" style="max-width:100%;border-radius:6px"/></div>'
            )
        elif overlay_format == "svg":
            svg_name = f"overlay_{side}.svg"
            overlay_cards.append(
                f'<div class="card"><h3>{side.upper()} Overlay</h3>'
                f'<img src="{svg_name}" alt="{side} overlay" style="max-width:100%;border-radius:6px"/></div>'
            )

    rows_html: list[str] = []
    for f in verify_findings["findings"]:
        refs = html.escape(", ".join(f.get("designators") or []) or ", ".join(f.get("net_names") or []) or "-")
        delta_str = (
            html.escape(f"{f['delta']} {f['delta_unit'] or ''}".strip())
            if f.get("delta") is not None
            else "-"
        )
        crop = f.get("evidence_crop_path")
        crop_html = (
            f'<a href="{html.escape(crop)}"><img src="{html.escape(crop)}" alt="crop" width="96"/></a>'
            if crop
            else "-"
        )
        rows_html.append(
            "<tr>"
            f"<td><code>{html.escape(str(f['finding_id']))}</code></td>"
            f"<td><span class='sev sev-{html.escape(str(f['severity']))}'>{html.escape(str(f['severity']))}</span></td>"
            f"<td><code>{html.escape(str(f['check_type']))}</code></td>"
            f"<td><code>{html.escape(str(f['layer'] or '-'))}</code></td>"
            f"<td>{refs}</td>"
            f"<td>{html.escape(str(f['expected']))}</td>"
            f"<td>{html.escape(str(f['actual']))}</td>"
            f"<td>{delta_str}</td>"
            f"<td>{crop_html}</td>"
            "</tr>"
        )

    findings_section = (
        "<p class='ok-note'>All deterministic checks passed with zero findings.</p>"
        if not rows_html
        else (
            "<table><thead><tr>"
            "<th>ID</th><th>Severity</th><th>Check</th><th>Layer</th><th>Refs</th>"
            "<th>Expected</th><th>Actual</th><th>Delta</th><th>Evidence</th>"
            "</tr></thead><tbody>"
            + "".join(rows_html)
            + "</tbody></table>"
        )
    )

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>jlc-fab-verify Report — {html.escape(str(design_truth['meta']['project_id']))}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background:#0b1120; color:#e2e8f0; margin:24px; }}
  .header {{ display:flex; align-items:center; justify-content:space-between; background:#1e293b; padding:16px 20px; border-radius:10px; }}
  .badge {{ background:{badge_bg}; color:#fff; padding:6px 14px; border-radius:999px; font-weight:700; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(320px, 1fr)); gap:16px; margin-top:16px; }}
  .card {{ background:#1e293b; padding:16px; border-radius:10px; }}
  table {{ width:100%; border-collapse:collapse; margin-top:16px; background:#1e293b; border-radius:10px; overflow:hidden; }}
  th, td {{ padding:10px 12px; border-bottom:1px solid #334155; text-align:left; font-size:13px; vertical-align:top; }}
  th {{ background:#0f172a; color:#94a3b8; }}
  .sev {{ padding:2px 8px; border-radius:4px; font-weight:600; text-transform:uppercase; font-size:11px; }}
  .sev-fatal, .sev-error {{ background:#7f1d1d; color:#fecaca; }}
  .sev-warn {{ background:#78350f; color:#fde68a; }}
  .ok-note {{ color:#4ade80; font-weight:600; margin-top:16px; }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <h1 style="margin:0;font-size:20px;">jlc-fab-verify — {html.escape(str(design_truth['meta']['project_id']))}</h1>
      <div style="color:#94a3b8;font-size:13px;margin-top:4px;">
        version={html.escape(str(verify_findings['tool_version']))} | mode={html.escape(verify_findings['truth_mode'])} |
        variant={html.escape(verify_findings['variant'])} | layers={verify_findings['layer_count']} |
        runtime={summary['runtime_ms']} ms | peak_mem={summary['peak_memory_mb']} MB
      </div>
      <div style="color:#94a3b8;font-size:12px;margin-top:4px;">
        align: dx={align['dx_mm']} mm, dy={align['dy_mm']} mm, rot={align['rotation_deg']} deg,
        scale={align['scale_factor']}, residual={align['max_residual_mm']} mm, passed={align['passed']} |
        thresholds: pad_mask={thresh['pad_mask_mm']} mm, stencil={thresh['stencil_mm']} mm,
        drill={thresh['drill_mm']} mm, cpl={thresh['cpl_mm']} mm / {thresh['cpl_deg']} deg
      </div>
    </div>
    <div class="badge">{status} (F:{counts['fatal']} E:{counts['error']} W:{counts['warn']})</div>
  </div>
  <div class="grid">
    <div class="card">
      <h3>Coverage &amp; Limitations</h3>
      <p style="font-size:13px;"><strong>Coverage:</strong> {coverage_html}</p>
      <ul style="font-size:13px;margin-bottom:0;">{limitations_items}</ul>
    </div>
    {degraded_html}
  </div>
  <div class="grid">{''.join(overlay_cards)}</div>
  <h2 style="margin-top:24px;">Findings ({len(verify_findings['findings'])})</h2>
  {findings_section}
</body>
</html>
"""
    out_path.write_text(doc, encoding="utf-8")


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

    # 3. Reports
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
        _write_html_report(html_path, design_truth, fab_index, verify_findings, overlay_format)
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

    return written
