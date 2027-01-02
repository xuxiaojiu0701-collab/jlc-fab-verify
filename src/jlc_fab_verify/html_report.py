"""Interactive standalone single-file HTML report generator (Milestone 4)."""

from __future__ import annotations

import base64
import html
import json
import re
from pathlib import Path
from typing import Any

from .aligner import transform_point
from .copper_render import get_copper_layer_color, render_copper_layer_data_uri
from .cost_optimizer import analyze_order_cost_tips, build_interactive_bom_groups
from .eda_bridge import build_locate_script, finding_to_mil_geometry, normalize_findings_payload
from .enig_badge import load_badge_state

BG_COLOR = "#0b1120"
PANEL_COLOR = "#1e293b"
OUTLINE_COLOR = "#eab308"
PAD_COLOR = "#38bdf8"
VIA_COLOR = "#22c55e"
MASK_COLOR = "#a78bfa"
PASTE_COLOR = "#2dd4bf"
FATAL_ERROR_COLOR = "#ef4444"
WARN_COLOR = "#f59e0b"
MAX_INTERACTIVE_MASK_FLASHES = 2000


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


def _mm_to_px(
    x_mm: float,
    y_mm: float,
    bounds: tuple[float, float, float, float],
    scale: float,
    margin_px: int,
) -> tuple[float, float]:
    x0, _y0, _x1, y1 = bounds
    px = margin_px + (x_mm - x0) * scale
    py = margin_px + (y1 - y_mm) * scale
    return px, py


def _finding_matches_side(finding: dict[str, Any], side: str) -> bool:
    layer = finding.get("layer")
    if isinstance(side, str) and side.startswith("inner"):
        return layer in {side, "multi", "outline", None}
    if isinstance(layer, str) and layer.startswith("inner"):
        return True
    return layer in {side, "multi", "outline", None}


def _severity_color(severity: str) -> str:
    return WARN_COLOR if str(severity).lower() == "warn" else FATAL_ERROR_COLOR


def _safe_embed_json(payload: Any) -> str:
    """Serialize JSON safely for inline <script type='application/json'> blocks."""
    raw = json.dumps(payload, ensure_ascii=False)
    return (
        raw.replace("</", "<\\/")
        .replace("<!--", "<\\!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _encode_crop_data_uri(out_dir: Path | None, rel_crop: str | None) -> str | None:
    if out_dir is None or not rel_crop:
        return None
    crop_path = out_dir / rel_crop
    if not crop_path.is_file():
        return None
    try:
        encoded = base64.b64encode(crop_path.read_bytes()).decode("ascii")
    except OSError:
        return None
    return f"data:image/png;base64,{encoded}"


def _build_interactive_svg(
    side: str,
    design_truth: dict[str, Any],
    alignment: dict[str, Any],
    findings: list[dict[str, Any]],
    parsed_fab: Any | None,
) -> tuple[str, dict[str, float]]:
    bounds = _board_bounds(design_truth)
    bw = bounds[2] - bounds[0]
    bh = bounds[3] - bounds[1]
    width_px = 1000.0
    margin_px = 36
    scale = (width_px - 2 * margin_px) / max(bw, 1e-6)
    height_px = max(340.0, 2 * margin_px + bh * scale)
    w_int = int(round(width_px))
    h_int = int(round(height_px))

    parts: list[str] = [
        (
            f'<svg id="pcb-svg-{side}" class="pcb-svg" data-side="{side}" '
            f'viewBox="0 0 {w_int} {h_int}" xmlns="http://www.w3.org/2000/svg">'
        ),
        f'<rect x="0" y="0" width="{w_int}" height="{h_int}" fill="{BG_COLOR}"/>',
        f'<g data-layer="outline">',
    ]

    outline_pts = design_truth.get("board_outline_mm") or []
    if len(outline_pts) >= 3:
        pts_str = " ".join(
            f"{px:.2f},{py:.2f}"
            for p in outline_pts
            for px, py in [_mm_to_px(float(p[0]), float(p[1]), bounds, scale, margin_px)]
        )
        parts.append(
            f'<polygon points="{pts_str}" fill="#0f172a" fill-opacity="0.55" '
            f'stroke="{OUTLINE_COLOR}" stroke-width="2.2"/>'
        )
    for cutout in design_truth.get("cutouts", []):
        cpts = cutout.get("polygon_mm") or []
        if len(cpts) >= 3:
            pts_str = " ".join(
                f"{px:.2f},{py:.2f}"
                for p in cpts
                for px, py in [_mm_to_px(float(p[0]), float(p[1]), bounds, scale, margin_px)]
            )
            parts.append(
                f'<polygon points="{pts_str}" fill="{BG_COLOR}" stroke="{OUTLINE_COLOR}" stroke-width="1.4"/>'
            )
    parts.append("</g>")

    parts.append('<g data-layer="copper">')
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
        top_offset_px=0,
        rgb=get_copper_layer_color(side),
    )
    if copper_uri:
        parts.append(
            f'<image href="{copper_uri}" x="0" y="0" width="{w_int}" height="{h_int}" '
            f'preserveAspectRatio="none" style="image-rendering:pixelated;opacity:0.86;"/>'
        )
    parts.append("</g>")

    parts.append('<g data-layer="pads">')
    for pad in design_truth.get("pads", []):
        if pad.get("layer") not in {side, "multi"}:
            continue
        px_mm, py_mm = float(pad["x_mm"]), float(pad["y_mm"])
        pw = float(pad["width_mm"]) * scale
        ph = float(pad["height_mm"]) * scale
        cx, cy = _mm_to_px(px_mm, py_mm, bounds, scale, margin_px)
        if str(pad.get("shape") or "").lower() == "circle":
            r = max(0.6, max(pw, ph) * 0.5)
            parts.append(
                f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" '
                f'fill="#0c4a6e" fill-opacity="0.24" stroke="{PAD_COLOR}" stroke-width="0.75"/>'
            )
        else:
            rot = -float(pad.get("rotation_deg", 0.0))
            x = cx - pw * 0.5
            y = cy - ph * 0.5
            parts.append(
                f'<rect x="{x:.2f}" y="{y:.2f}" width="{max(pw, 0.9):.2f}" height="{max(ph, 0.9):.2f}" '
                f'fill="#0c4a6e" fill-opacity="0.24" stroke="{PAD_COLOR}" stroke-width="0.75" '
                f'transform="rotate({rot:.2f} {cx:.2f} {cy:.2f})"/>'
            )
    parts.append("</g>")

    parts.append('<g data-layer="fab_mask">')
    if parsed_fab is not None and side in {"top", "bottom"}:
        mask_layer = f"{side}_mask"
        paste_layer = f"{side}_paste"
        for fl_name, color in ((mask_layer, MASK_COLOR), (paste_layer, PASTE_COLOR)):
            flashes = parsed_fab.flashes_by_layer.get(fl_name, [])[:MAX_INTERACTIVE_MASK_FLASHES]
            for fl in flashes:
                fx, fy = transform_point(fl.x_mm, fl.y_mm, alignment)
                cx, cy = _mm_to_px(fx, fy, bounds, scale, margin_px)
                pw = max(fl.width_mm * scale, 0.8)
                ph = max(fl.height_mm * scale, 0.8)
                if fl.shape == "circle":
                    r = max(0.6, max(pw, ph) * 0.5)
                    parts.append(
                        f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" '
                        f'fill="none" stroke="{color}" stroke-opacity="0.45" stroke-width="0.6"/>'
                    )
                else:
                    parts.append(
                        f'<rect x="{cx - pw * 0.5:.2f}" y="{cy - ph * 0.5:.2f}" '
                        f'width="{pw:.2f}" height="{ph:.2f}" fill="none" '
                        f'stroke="{color}" stroke-opacity="0.45" stroke-width="0.6"/>'
                    )
    parts.append("</g>")

    parts.append('<g data-layer="drills">')
    if parsed_fab is not None:
        for hole in parsed_fab.drills_pth + parsed_fab.drills_npth:
            hx, hy = transform_point(hole.x_mm, hole.y_mm, alignment)
            cx, cy = _mm_to_px(hx, hy, bounds, scale, margin_px)
            r = max(1.1, hole.diameter_mm * 0.5 * scale)
            parts.append(
                f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" '
                f'fill="none" stroke="{VIA_COLOR}" stroke-width="0.95"/>'
            )
    else:
        for via in design_truth.get("vias", []):
            cx, cy = _mm_to_px(float(via["x_mm"]), float(via["y_mm"]), bounds, scale, margin_px)
            r = max(1.1, float(via["hole_diameter_mm"]) * 0.5 * scale)
            parts.append(
                f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" '
                f'fill="none" stroke="{VIA_COLOR}" stroke-width="0.95"/>'
            )
    parts.append("</g>")

    parts.append('<g data-layer="findings">')
    for item in findings:
        if not _finding_matches_side(item, side):
            continue
        bx0, by0, bx1, by1 = [float(v) for v in item["location_mm"]["bbox_mm"]]
        p0 = _mm_to_px(bx0, by1, bounds, scale, margin_px)
        p1 = _mm_to_px(bx1, by0, bounds, scale, margin_px)
        rw = max(10.0, p1[0] - p0[0] + 8.0)
        rh = max(10.0, p1[1] - p0[1] + 8.0)
        rx = p0[0] - 4.0
        ry = p0[1] - 4.0
        cx = rx + rw * 0.5
        cy = ry + rh * 0.5
        col = _severity_color(str(item["severity"]))
        fid = html.escape(str(item["finding_id"]))
        sev = html.escape(str(item["severity"]))
        ctype = html.escape(str(item["check_type"]))
        tip = html.escape(f"{item['finding_id']} [{item['severity']}] {item['check_type']}: {item['actual']}")
        parts.append(
            f'<g class="finding-marker" data-finding-id="{fid}" data-severity="{sev}" data-check="{ctype}" '
            f'data-rx="{rx:.2f}" data-ry="{ry:.2f}" data-rw="{rw:.2f}" data-rh="{rh:.2f}">'
            f'<title>{tip}</title>'
            f'<rect class="marker-box" x="{rx:.2f}" y="{ry:.2f}" width="{rw:.2f}" height="{rh:.2f}" '
            f'rx="2" fill="{col}" fill-opacity="0.18" stroke="{col}" stroke-width="2.4"/>'
            f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="3.2" fill="{col}" fill-opacity="0.85"/>'
            f'<text x="{rx:.2f}" y="{max(12.0, ry - 4.0):.2f}" fill="{col}" '
            f'font-family="monospace" font-size="11" font-weight="700">{fid}</text>'
            "</g>"
        )
    parts.append('</g><g data-layer="ibom_hl" class="ibom-hl-layer"></g></svg>')

    meta = {
        "x0_mm": round(bounds[0], 6),
        "y0_mm": round(bounds[1], 6),
        "x1_mm": round(bounds[2], 6),
        "y1_mm": round(bounds[3], 6),
        "scale": round(scale, 6),
        "margin_px": float(margin_px),
        "width_px": float(w_int),
        "height_px": float(h_int),
    }
    return "\n".join(parts), meta


def write_interactive_html_report(
    out_path: Path,
    design_truth: dict[str, Any],
    fab_index: dict[str, Any],
    verify_findings: dict[str, Any],
    *,
    overlay_format: str = "both",
    parsed_fab: Any | None = None,
    out_dir: Path | None = None,
) -> None:
    """Write standalone offline interactive report.html (Milestone 4)."""
    summary = verify_findings["summary"]
    counts = summary["counts_by_severity"]
    align = fab_index["alignment"]
    thresh = summary["threshold_used"]
    status = str(summary["status"]).upper()
    is_pass = summary["status"] == "pass"
    project_id = str(design_truth["meta"]["project_id"])
    effective_out_dir = out_dir or out_path.parent

    copper_ops_map = getattr(parsed_fab, "copper_ops_by_layer", None) or {}
    copper_pol_map = getattr(parsed_fab, "copper_polarity_by_layer", None) or {}
    discovered_inners: set[str] = set()
    for key in copper_ops_map.keys():
        if isinstance(key, str) and re.fullmatch(r"inner\d+", key):
            discovered_inners.add(key)
    for key, pol in copper_pol_map.items():
        if isinstance(key, str) and re.fullmatch(r"inner\d+", key) and str(pol or "").upper() == "NEG":
            discovered_inners.add(key)
    inner_sides = sorted(discovered_inners, key=lambda name: int(name[5:]))
    all_sides = ["top", "bottom", *inner_sides]

    normalized = normalize_findings_payload(verify_findings)
    enriched_findings: list[dict[str, Any]] = []
    for item in normalized["findings"]:
        item_copy = dict(item)
        item_copy["locate_script"] = build_locate_script(item_copy, zoom=True)
        item_copy["crop_data_uri"] = (
            _encode_crop_data_uri(effective_out_dir, item_copy.get("evidence_crop_path"))
            if overlay_format in {"png", "both"}
            else None
        )
        layer_val = item_copy.get("layer")
        if layer_val in inner_sides:
            item_copy["side_hint"] = str(layer_val)
        elif layer_val == "bottom":
            item_copy["side_hint"] = "bottom"
        else:
            item_copy["side_hint"] = "top"
        enriched_findings.append(item_copy)

    svg_by_side: dict[str, str] = {}
    meta_by_side: dict[str, dict[str, float]] = {}
    for side_key in all_sides:
        s_svg, s_meta = _build_interactive_svg(
            side_key, design_truth, align, verify_findings["findings"], parsed_fab
        )
        svg_by_side[side_key] = s_svg
        meta_by_side[side_key] = s_meta

    inner_buttons_html = "".join(
        f'<button class="btn side-btn" data-side-mode="{s}" type="button">'
        f'Inner{s[5:]}</button>'
        for s in inner_sides
    )
    inner_panes_html = "".join(
        f'<div id="pane-{s}" class="svg-pane hidden">'
        f'<div class="pane-label">INNER {s[5:]} LAYER</div>'
        f"{svg_by_side[s]}</div>"
        for s in inner_sides
    )

    bom_rows = getattr(parsed_fab, "bom_rows", None)
    cost_tips = analyze_order_cost_tips(design_truth, bom_rows)
    ibom_groups = build_interactive_bom_groups(design_truth, bom_rows)
    if effective_out_dir.is_dir():
        try:
            tips_out_path = effective_out_dir / "order_cost_tips.json"
            if not tips_out_path.is_file():
                tips_out_path.write_text(
                    json.dumps(cost_tips, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
        except OSError:
            pass

    cost_tips_html = ""
    raw_tips = list(cost_tips.get("tips") or [])
    fp_ok = cost_tips.get("jlc_free_proto_eligible")
    fp_hint = str(cost_tips.get("jlc_free_proto_hint_zh") or "").strip()
    fp_sz = cost_tips.get("board_size_mm") if isinstance(cost_tips.get("board_size_mm"), dict) else None
    sz_txt = (
        f'{float(fp_sz["width"]):.1f}×{float(fp_sz["height"]):.1f} mm · '
        if fp_sz and fp_sz.get("width") is not None and fp_sz.get("height") is not None
        else ""
    )
    disclaimer = str(
        cost_tips.get("sizing_basis_note_zh")
        or "按本地静态参考规则（2026-12）与板框外接矩形估算；实际免费资格（领券档位/1.6mm绿油/单片不拼板/沉金面积≤20%等）以嘉立创结算页为准。"
    )
    if raw_tips:
        tip_items = "".join(
            f'<div class="cost-tip-chip cost-tip-{html.escape(str(tp.get("severity") or "info"))}">'
            f'<strong>{html.escape(str(tp.get("title") or ""))}</strong>'
            f'<span>{html.escape(str(tp.get("detail") or ""))}</span>'
            f"</div>"
            for tp in raw_tips[:6]
        )
        fp_badge = (
            f'<span class="fp-pill {"fp-ok" if fp_ok is True else "fp-warn"}">'
            f'{html.escape(("✓ " if fp_ok is True else "") + sz_txt + fp_hint)}</span>'
            if fp_hint
            else ""
        )
        cost_tips_html = (
            '<div class="cost-tips-strip">'
            f'<div class="cost-tips-head">💰 免费打样 &amp; 省钱排雷提示 {fp_badge}</div>'
            f'<div class="cost-tips-grid">{tip_items}</div>'
            f'<div class="cost-tips-note">{html.escape(disclaimer)}</div>'
            "</div>"
        )
    else:
        status_line = (
            f"✓ {sz_txt}{fp_hint} · 0 组同值多料号 · 无额外省钱告警"
            if fp_ok is True and fp_hint
            else (f"{sz_txt}{fp_hint} · 0 组同值多料号 · 无额外省钱告警" if fp_hint else "✓ 未发现多料号换料费或双面少量贴片省钱告警")
        )
        cost_tips_html = (
            f'<div class="cost-tips-strip {"cost-tips-ok" if fp_ok is not False else ""}">'
            f'<div class="cost-tips-head">💰 免费打样 &amp; 省钱体检：<span class="cost-ok-txt">{html.escape(status_line)}</span></div>'
            f'<div class="cost-tips-note">{html.escape(disclaimer)}</div>'
            "</div>"
        )

    embedded_data = {
        "schema_version": verify_findings.get("schema_version", "1.0"),
        "project_id": project_id,
        "tool_version": str(verify_findings["tool_version"]),
        "truth_mode": str(verify_findings["truth_mode"]),
        "variant": str(verify_findings["variant"]),
        "layer_count": int(verify_findings["layer_count"]),
        "status": str(summary["status"]),
        "counts": counts,
        "runtime_ms": summary["runtime_ms"],
        "peak_memory_mb": summary["peak_memory_mb"],
        "alignment": align,
        "thresholds": thresh,
        "coverage": verify_findings.get("coverage", []),
        "limitations": verify_findings.get("limitations", []),
        "degraded_checks": summary.get("degraded_checks", []),
        "findings": enriched_findings,
        "svg_meta": meta_by_side,
        "all_sides": all_sides,
        "inner_sides": inner_sides,
        "cost_tips": cost_tips,
        "ibom_groups": ibom_groups,
    }

    coverage_html = ", ".join(
        f"<code>{html.escape(str(c))}</code>" for c in verify_findings.get("coverage", [])
    )
    limitations_html = "".join(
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
        degraded_html = f'<div class="meta-box"><h4>Degraded / Skipped Checks</h4><ul>{d_items}</ul></div>'

    check_options = sorted({str(f["check_type"]) for f in enriched_findings})
    check_options_html = "".join(
        f'<option value="{html.escape(ct)}">{html.escape(ct)}</option>' for ct in check_options
    )
    layer_options = sorted({str(f.get("layer") or "multi") for f in enriched_findings})
    layer_options_html = "".join(
        f'<option value="{html.escape(ly)}">{html.escape(ly)}</option>' for ly in layer_options
    )

    badge_cls = "badge-pass" if is_pass else "badge-fail"
    align_badge_cls = "pill-ok" if align["passed"] else "pill-bad"

    try:
        badge_state = load_badge_state()
    except Exception:
        badge_state = None
    enig_active = bool(
        badge_state
        and badge_state.get("forged")
        and badge_state.get("theme_enabled")
        and badge_state.get("badge_no")
    )
    body_cls_attr = ' class="theme-enig"' if enig_active else ""
    if enig_active and badge_state is not None:
        enig_no = int(badge_state["badge_no"])
        enig_user = html.escape(str(badge_state.get("github_username") or ""))
        enig_pill_html = f'<span id="enig-header-pill" class="pill pill-enig">✦ ENIG NO.{enig_no:04d} · @{enig_user}</span>'
    else:
        enig_pill_html = '<span id="enig-header-pill" class="pill pill-enig hidden"></span>'

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>jlc-fab-verify Interactive Workbench — {html.escape(project_id)}</title>
<style>
  :root {{
    --bg: #0b1120;
    --panel: #131c31;
    --panel2: #1e293b;
    --border: #2c3b55;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --ok: #22c55e;
    --warn: #f59e0b;
    --bad: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); }}
  code, pre {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }}
  .topbar {{ display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; padding:14px 20px; background:var(--panel); border-bottom:1px solid var(--border); }}
  .title-row {{ display:flex; align-items:center; gap:10px; flex-wrap:wrap; }}
  .title-row h1 {{ margin:0; font-size:18px; letter-spacing:0.2px; }}
  .meta-line {{ color:var(--muted); font-size:12px; margin-top:4px; line-height:1.5; }}
  .badge {{ padding:6px 14px; border-radius:999px; font-weight:700; font-size:13px; color:#fff; }}
  .badge-pass {{ background:#15803d; }}
  .badge-fail {{ background:#dc2626; }}
  .pill {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; border:1px solid var(--border); background:var(--panel2); }}
  .pill-ok {{ color:#4ade80; border-color:#166534; }}
  .pill-bad {{ color:#fca5a5; border-color:#991b1b; }}
  .toolbar-bar {{ display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; padding:8px 20px; background:#0f172a; border-bottom:1px solid var(--border); font-size:12px; }}
  .btn {{ background:var(--panel2); color:var(--text); border:1px solid var(--border); padding:5px 10px; border-radius:6px; cursor:pointer; font-size:12px; font-weight:500; }}
  .btn:hover {{ border-color:var(--accent); color:#fff; }}
  .btn.active {{ background:#0369a1; border-color:var(--accent); color:#fff; }}
  .btn-primary {{ background:#0284c7; border-color:#38bdf8; color:#fff; }}
  .btn-primary:hover {{ background:#0369a1; }}
  .input, select {{ background:#0f172a; color:var(--text); border:1px solid var(--border); border-radius:6px; padding:5px 8px; font-size:12px; }}
  .details-strip {{ padding:8px 20px; background:#0d1526; border-bottom:1px solid var(--border); }}
  .details-grid {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(300px, 1fr)); gap:12px; margin-top:8px; }}
  .meta-box {{ background:var(--panel); padding:10px 14px; border-radius:8px; border:1px solid var(--border); font-size:12px; }}
  .meta-box h4 {{ margin:0 0 6px 0; font-size:13px; color:#cbd5e1; }}
  .meta-box ul {{ margin:4px 0 0 18px; padding:0; }}
  .workbench {{ display:grid; grid-template-columns: 1.45fr 1fr; gap:14px; padding:14px 20px; align-items:start; }}
  @media (max-width: 1120px) {{ .workbench {{ grid-template-columns: 1fr; }} }}
  .card {{ background:var(--panel); border:1px solid var(--border); border-radius:10px; overflow:hidden; }}
  .card-head {{ display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; padding:10px 14px; background:var(--panel2); border-bottom:1px solid var(--border); }}
  .viewport-wrap {{ display:grid; grid-template-columns:1fr; gap:10px; padding:10px; }}
  .viewport-wrap.split {{ grid-template-columns:1fr 1fr; }}
  .svg-pane {{ position:relative; border:1px solid var(--border); border-radius:8px; background:var(--bg); overflow:hidden; }}
  .pane-label {{ position:absolute; top:8px; left:10px; z-index:2; background:rgba(15,23,42,0.85); border:1px solid var(--border); padding:2px 8px; border-radius:4px; font-size:11px; color:#cbd5e1; pointer-events:none; }}
  .pcb-svg {{ width:100%; height:440px; display:block; cursor:grab; user-select:none; }}
  .pcb-svg:active {{ cursor:grabbing; }}
  .finding-marker {{ cursor:pointer; }}
  .finding-marker.selected .marker-box {{ stroke:#ffffff !important; stroke-width:3.6 !important; fill-opacity:0.35 !important; }}
  .coord-bar {{ display:flex; flex-wrap:wrap; justify-content:space-between; gap:8px; padding:7px 14px; background:#0f172a; border-top:1px solid var(--border); font-size:12px; color:var(--muted); }}
  .filter-bar {{ display:flex; flex-wrap:wrap; gap:6px; padding:10px 12px; border-bottom:1px solid var(--border); background:#11192d; }}
  .findings-scroll {{ max-height:300px; overflow-y:auto; }}
  table {{ width:100%; border-collapse:collapse; }}
  th, td {{ padding:8px 10px; border-bottom:1px solid #24324a; text-align:left; font-size:12px; vertical-align:top; }}
  th {{ position:sticky; top:0; background:#0f172a; color:var(--muted); z-index:1; }}
  tr.finding-row {{ cursor:pointer; }}
  tr.finding-row:hover {{ background:#1d2a42; }}
  tr.finding-row.selected {{ background:#163052; outline:1px solid var(--accent); }}
  .sev {{ padding:2px 6px; border-radius:4px; font-weight:700; text-transform:uppercase; font-size:10px; }}
  .sev-fatal, .sev-error {{ background:#7f1d1d; color:#fecaca; }}
  .sev-warn {{ background:#78350f; color:#fde68a; }}
  .inspector {{ padding:12px 14px; border-top:1px solid var(--border); background:#10182b; }}
  .inspector-grid {{ display:grid; grid-template-columns:1fr 180px; gap:12px; align-items:start; }}
  @media (max-width: 720px) {{ .inspector-grid {{ grid-template-columns:1fr; }} }}
  .crop-thumb {{ width:100%; max-width:180px; border-radius:6px; border:1px solid var(--border); cursor:zoom-in; background:#0f172a; }}
  .actions-row {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:10px; }}
  .status-toast {{ margin-top:8px; font-size:12px; color:#7dd3fc; min-height:18px; }}
  .pass-banner {{ margin:14px; padding:14px 16px; border-radius:8px; background:#052e16; border:1px solid #166534; color:#bbf7d0; font-size:13px; }}
  .group-card {{ padding:10px 12px; border-bottom:1px solid #24324a; cursor:pointer; }}
  .group-card:hover {{ background:#1b263c; }}
  .lightbox {{ position:fixed; inset:0; background:rgba(2,6,23,0.88); display:none; align-items:center; justify-content:center; z-index:99; padding:24px; }}
  .lightbox.open {{ display:flex; }}
  .lightbox img {{ max-width:92vw; max-height:88vh; border-radius:8px; border:2px solid var(--accent); }}
  .hidden {{ display:none !important; }}
  .pill-enig {{
    background: linear-gradient(135deg, rgba(120, 88, 22, 0.38), rgba(212, 175, 55, 0.22));
    color: #fde68a;
    border-color: rgba(212, 175, 55, 0.65);
    letter-spacing: 0.3px;
  }}
  body.theme-enig {{
    --bg: #08080a;
    --panel: #12110e;
    --panel2: #1a1711;
    --border: #5c491e;
    --text: #f5efe0;
    --muted: #b8aa8a;
    --accent: #eab308;
    background: radial-gradient(circle at top right, #1f1a0f 0%, #08080a 52%, #050507 100%);
  }}
  body.theme-enig .topbar {{ border-bottom-color: rgba(212, 175, 55, 0.45); }}
  body.theme-enig .toolbar-bar, body.theme-enig .details-strip, body.theme-enig .coord-bar, body.theme-enig th {{ background: #0d0c09; }}
  body.theme-enig .inspector {{ background: #100e0b; }}
  body.theme-enig .btn.active {{ background: #854d0e; border-color: #eab308; color: #fef3c7; }}
  body.theme-enig .btn-primary {{ background: linear-gradient(135deg, #b45309, #d97706, #eab308); border-color: #fde68a; color: #0b0b0d; font-weight: 700; }}
  body.theme-enig .btn-primary:hover {{ filter: brightness(1.06); }}
  body.theme-enig tr.finding-row.selected {{ background: #261e0f; outline: 1px solid #eab308; }}
  body.theme-enig tr.finding-row:hover {{ background: #1f190d; }}
  body.theme-enig .card {{ box-shadow: 0 8px 24px rgba(0, 0, 0, 0.45); }}
  .cost-tips-strip {{ margin: 0 18px 10px; padding: 10px 12px; border-radius: 10px; background: rgba(245, 158, 11, 0.08); border: 1px solid rgba(245, 158, 11, 0.32); }}
  .cost-tips-strip.cost-tips-ok {{ background: rgba(16, 185, 129, 0.07); border-color: rgba(16, 185, 129, 0.32); }}
  .cost-tips-head {{ font-size: 12px; font-weight: 700; color: #fde68a; margin-bottom: 4px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .cost-tips-strip.cost-tips-ok .cost-tips-head {{ color: #6ee7b7; }}
  .cost-ok-txt {{ font-weight: 500; color: #d1fae5; }}
  .cost-tips-note {{ font-size: 10.5px; color: #94a3b8; margin-top: 4px; }}
  .fp-pill {{ font-size: 10.5px; font-weight: 600; padding: 1px 7px; border-radius: 999px; border: 1px solid rgba(245, 158, 11, 0.45); color: #fde68a; background: rgba(245, 158, 11, 0.14); }}
  .fp-pill.fp-ok {{ border-color: rgba(16, 185, 129, 0.45); color: #a7f3d0; background: rgba(16, 185, 129, 0.16); }}
  .tier-pill {{ font-size: 9.5px; padding: 1px 5px; border-radius: 4px; margin-left: 4px; background: #334155; color: #cbd5e1; }}
  .tier-pill.tier-advisory {{ background: #1e293b; color: #94a3b8; border: 1px solid #475569; }}
  tr.finding-row.is-advisory {{ opacity: 0.78; }}
  .cost-tips-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 8px; }}
  .cost-tip-chip {{ font-size: 11.5px; padding: 7px 9px; border-radius: 8px; background: rgba(15, 23, 42, 0.72); border: 1px solid rgba(148, 163, 184, 0.25); display: flex; flex-direction: column; gap: 2px; }}
  .cost-tip-chip.cost-tip-warn {{ border-color: rgba(245, 158, 11, 0.45); }}
  .cost-tip-chip strong {{ color: #fef3c7; }}
  .cost-tip-chip span {{ color: #cbd5e1; }}
  .ibom-progress-wrap {{ display: flex; align-items: center; gap: 10px; margin-bottom: 8px; font-size: 12px; }}
  .ibom-progress-bar {{ flex: 1; height: 8px; background: #0f172a; border-radius: 999px; overflow: hidden; border: 1px solid var(--border); }}
  .ibom-progress-fill {{ height: 100%; width: 0%; background: linear-gradient(90deg, #10b981, #34d399); transition: width 0.18s ease; }}
  .ibom-row {{ cursor: pointer; }}
  .ibom-row.selected {{ background: rgba(16, 185, 129, 0.16); outline: 1px solid #10b981; }}
  .ibom-row.soldered td {{ opacity: 0.48; text-decoration: line-through; }}
  .ibom-chips {{ display: flex; gap: 5px; flex-wrap: wrap; margin-top: 6px; }}
  .ibom-chip {{ font-family: monospace; font-size: 11px; padding: 2px 7px; border-radius: 6px; border: 1px solid rgba(52, 211, 153, 0.45); background: rgba(16, 185, 129, 0.14); color: #a7f3d0; cursor: pointer; }}
  .ibom-chip:hover {{ background: rgba(16, 185, 129, 0.28); }}
  .ibom-detail-bar {{ margin-top: 8px; padding: 8px 10px; border-radius: 8px; background: rgba(15, 23, 42, 0.72); border: 1px solid var(--border); font-size: 12px; }}
  @keyframes ibomPulse {{ 0%, 100% {{ fill-opacity: 0.22; stroke-width: 2.6; }} 50% {{ fill-opacity: 0.42; stroke-width: 3.6; }} }}
  .ibom-hl-rect {{ animation: ibomPulse 1.6s ease-in-out infinite; }}
</style>
</head>
<body{body_cls_attr}>
  <div class="topbar">
    <div>
      <div class="title-row">
        <h1>jlc-fab-verify — {html.escape(project_id)}</h1>
        <span class="pill {align_badge_cls}">align: {align['max_residual_mm']} mm / scale={align['scale_factor']}</span>
        {enig_pill_html}
      </div>
      <div class="meta-line">
        tool_version={html.escape(str(verify_findings['tool_version']))} | mode={html.escape(str(verify_findings['truth_mode']))} |
        variant={html.escape(str(verify_findings['variant']))} | layers={verify_findings['layer_count']} |
        runtime={summary['runtime_ms']} ms | peak_mem={summary['peak_memory_mb']} MB |
        thresholds: pad_mask={thresh['pad_mask_mm']} mm, stencil={thresh['stencil_mm']} mm,
        drill={thresh['drill_mm']} mm, cpl={thresh['cpl_mm']} mm / {thresh['cpl_deg']} deg
      </div>
    </div>
    <div class="badge {badge_cls}">{status} (F:{counts['fatal']} E:{counts['error']} W:{counts['warn']})</div>
  </div>

  <div class="toolbar-bar">
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
      <strong id="lbl-bridge">EasyEDA Pro Bridge:</strong>
      <input id="bridge-url" class="input" type="text" value="http://127.0.0.1:49635" style="width:190px;" aria-label="Bridge URL"/>
      <button id="btn-test-bridge" class="btn" type="button">Test Bridge</button>
      <button id="btn-clear-eda" class="btn" type="button">Clear EDA Highlights</button>
      <span id="bridge-status" class="pill">Offline / Dual-mode ready</span>
    </div>
    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
      <button id="btn-lang-toggle" class="btn" type="button">EN</button>
      <button id="btn-export-json" class="btn" type="button">Export Filtered JSON</button>
      <span id="lbl-keys-hint" style="color:var(--muted);">Keys: Up/Down or J/K select, 0 fit, Esc close zoom</span>
    </div>
  </div>

  <details class="details-strip">
    <summary style="cursor:pointer;font-size:12px;color:#cbd5e1;">
      <strong>Coverage &amp; Limitations</strong> — Coverage: {coverage_html}
    </summary>
    <div class="details-grid">
      <div class="meta-box">
        <h4>Coverage</h4>
        <p>{coverage_html}</p>
        <h4>Known Limitations</h4>
        <ul>{limitations_html}</ul>
      </div>
      {degraded_html}
    </div>
  </details>
  {cost_tips_html}

  <div class="workbench">
    <div class="card">
      <div class="card-head">
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
          <button class="btn active side-btn" data-side-mode="top" type="button">Top</button>
          <button class="btn side-btn" data-side-mode="bottom" type="button">Bottom</button>
          {inner_buttons_html}
          <button class="btn side-btn" data-side-mode="split" type="button">Split</button>
          <span style="width:8px;"></span>
          <label style="font-size:12px;"><input type="checkbox" class="layer-toggle" data-layer="outline" checked/> <span id="lbl-lay-outline">Outline</span></label>
          <label style="font-size:12px;"><input type="checkbox" class="layer-toggle" data-layer="copper" checked/> <span id="lbl-lay-copper">Copper</span></label>
          <label style="font-size:12px;"><input type="checkbox" class="layer-toggle" data-layer="pads" checked/> <span id="lbl-lay-pads">Pads</span></label>
          <label style="font-size:12px;"><input type="checkbox" class="layer-toggle" data-layer="fab_mask" checked/> <span id="lbl-lay-mask">Mask/Paste</span></label>
          <label style="font-size:12px;"><input type="checkbox" class="layer-toggle" data-layer="drills" checked/> <span id="lbl-lay-drills">Drills/Vias</span></label>
          <label style="font-size:12px;"><input type="checkbox" class="layer-toggle" data-layer="findings" checked/> <span id="lbl-lay-findings">Findings</span></label>
        </div>
        <div style="display:flex;gap:6px;">
          <button id="btn-zoom-in" class="btn" type="button">+</button>
          <button id="btn-zoom-out" class="btn" type="button">-</button>
          <button id="btn-zoom-fit" class="btn" type="button">Fit</button>
          <button id="btn-zoom-sel" class="btn" type="button">Zoom Selected</button>
        </div>
      </div>
      <div id="viewport-wrap" class="viewport-wrap">
        <div id="pane-top" class="svg-pane">
          <div class="pane-label">TOP LAYER</div>
          {svg_by_side["top"]}
        </div>
        <div id="pane-bottom" class="svg-pane hidden">
          <div class="pane-label">BOTTOM LAYER</div>
          {svg_by_side["bottom"]}
        </div>
        {inner_panes_html}
      </div>
      <div class="coord-bar">
        <span id="cursor-coords">Cursor: move over PCB canvas for mm / mil coordinates</span>
        <span id="lbl-canvas-hint">Wheel: zoom | Drag: pan | Click red/amber box: inspect</span>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <strong id="findings-heading">Findings ({len(enriched_findings)})</strong>
        <div style="display:flex;gap:6px;">
          <button id="btn-view-list" class="btn active" type="button">List</button>
          <button id="btn-view-group" class="btn" type="button">Grouped</button>
          <button id="btn-view-ibom" class="btn" type="button">手焊贴片 (iBOM)</button>
        </div>
      </div>
      <div id="findings-filter-row" class="filter-bar">
        <button class="btn active sev-pill" data-sev="all" type="button">All</button>
        <button class="btn sev-pill" data-sev="fatal" type="button">Fatal ({counts['fatal']})</button>
        <button class="btn sev-pill" data-sev="error" type="button">Error ({counts['error']})</button>
        <button class="btn sev-pill" data-sev="warn" type="button">Warn ({counts['warn']})</button>
        <select id="filter-check" aria-label="Check filter"><option value="all">All checks</option>{check_options_html}</select>
        <select id="filter-layer" aria-label="Layer filter"><option value="all">All layers</option>{layer_options_html}</select>
        <input id="filter-search" class="input" type="search" placeholder="Search ID, net, designator, cause..." style="flex:1;min-width:140px;"/>
      </div>

      <div id="pass-empty-state" class="pass-banner {'hidden' if enriched_findings else ''}">
        All active deterministic cross-source checks passed with zero defects. Interactive PCB viewport on the left remains live for design inspection.
      </div>

      <div id="findings-list-wrap" class="findings-scroll {'hidden' if not enriched_findings else ''}">
        <table>
          <thead>
            <tr><th>ID</th><th>Sev</th><th>Check</th><th>Layer</th><th>Refs</th><th>Delta</th></tr>
          </thead>
          <tbody id="findings-tbody"></tbody>
        </table>
      </div>
      <div id="findings-group-wrap" class="findings-scroll hidden"></div>

      <div id="ibom-wrap" class="hidden">
        <div class="ibom-progress-wrap">
          <strong id="ibom-progress-lbl">已焊 0 / 0 颗（0%）</strong>
          <div class="ibom-progress-bar"><div id="ibom-progress-fill" class="ibom-progress-fill"></div></div>
          <button id="btn-ibom-reset" class="btn" type="button">清空进度</button>
        </div>
        <div class="filter-bar">
          <button class="btn active ibom-side-pill" data-ibom-side="all" type="button">全部</button>
          <button class="btn ibom-side-pill" data-ibom-side="top" type="button">顶面</button>
          <button class="btn ibom-side-pill" data-ibom-side="bottom" type="button">底面</button>
          <button class="btn ibom-side-pill" data-ibom-side="todo" type="button">未焊</button>
          <button class="btn ibom-side-pill" data-ibom-side="done" type="button">已焊</button>
          <input id="ibom-search" class="input" type="search" placeholder="搜阻容值/封装/位号/Cxxxx..." style="flex:1;min-width:140px;"/>
        </div>
        <div class="findings-scroll">
          <table>
            <thead>
              <tr><th>✓</th><th>面</th><th>规格值</th><th>封装</th><th>料号</th><th>数量</th></tr>
            </thead>
            <tbody id="ibom-tbody"></tbody>
          </table>
        </div>
        <div id="ibom-detail-bar" class="ibom-detail-bar hidden"></div>
      </div>

      <div id="inspector-panel" class="inspector">
        <div id="inspector-empty" style="color:var(--muted);font-size:12px;">
          Select a finding from the list or click a marker box on the PCB canvas to inspect evidence and locate it in EasyEDA Pro.
        </div>
        <div id="inspector-body" class="hidden">
          <div class="inspector-grid">
            <div>
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <strong id="ins-id" style="font-size:15px;"></strong>
                <span id="ins-sev" class="sev"></span>
                <code id="ins-rcc" style="color:#7dd3fc;font-size:12px;"></code>
              </div>
              <div id="ins-coords" class="meta-line" style="margin-top:6px;"></div>
              <div style="margin-top:8px;font-size:12px;">
                <div id="ins-zh-title-row" class="hidden" style="margin-bottom:4px;font-weight:700;color:#fef3c7;"><span id="ins-zh-title"></span></div>
                <div><strong id="lbl-ins-refs">Refs:</strong> <span id="ins-refs"></span></div>
                <div style="margin-top:4px;"><strong id="lbl-ins-expected">Expected:</strong> <span id="ins-expected"></span></div>
                <div style="margin-top:4px;"><strong id="lbl-ins-actual">Actual:</strong> <span id="ins-actual"></span></div>
                <div style="margin-top:4px;"><strong id="lbl-ins-cause">Likely Cause:</strong> <span id="ins-cause"></span></div>
                <div style="margin-top:6px;"><strong id="lbl-ins-steps">Remediation Steps:</strong><ol id="ins-steps" style="margin:4px 0 0 18px;padding:0;"></ol></div>
              </div>
            </div>
            <div id="ins-crop-box" style="text-align:center;">
              <img id="ins-crop-img" class="crop-thumb hidden" alt="Defect evidence crop"/>
              <div id="ins-no-crop" class="meta-box" style="color:var(--muted);">No PNG crop (run with overlay PNG/both)</div>
            </div>
          </div>
          <div class="actions-row">
            <button id="btn-locate-eda" class="btn btn-primary" type="button">Locate in EasyEDA Pro</button>
            <button id="btn-copy-md" class="btn" type="button">Copy Fix Plan (MD)</button>
            <button id="btn-copy-js" class="btn" type="button">Copy Locate JS</button>
          </div>
          <div id="ins-toast" class="status-toast"></div>
        </div>
      </div>
    </div>
  </div>

  <div id="crop-lightbox" class="lightbox" role="dialog" aria-modal="true">
    <img id="lightbox-img" alt="Zoomed evidence crop"/>
  </div>

  <script id="jlc-verify-data" type="application/json">{_safe_embed_json(embedded_data)}</script>
  <script>
  (function() {{
    "use strict";
    const dataEl = document.getElementById("jlc-verify-data");
    const REPORT = JSON.parse(dataEl.textContent || "{{}}");
    const FINDINGS = Array.isArray(REPORT.findings) ? REPORT.findings : [];
    const ALL_SIDES = Array.isArray(REPORT.all_sides) && REPORT.all_sides.length ? REPORT.all_sides : ["top", "bottom"];
    const BRIDGE_CANDIDATE_PORTS = [49635, 39635, 29635, 19635, 49636, 49637];
    const MM_TO_MIL = 1.0 / 0.0254;
    const I18N = {{
      zh: {{
        toggleBtn: "EN",
        bridgeLbl: "嘉立创 EDA 伴侣：",
        testBridge: "测试伴侣连接",
        clearEda: "清除画布高亮",
        exportJson: "导出筛选 JSON",
        keysHint: "快捷键：↑/↓ 或 J/K 切换，0 适配全板，Esc 关闭放大",
        cursorIdle: "坐标：移动鼠标到 PCB 画布查看 mm / mil 实时坐标",
        canvasHint: "滚轮缩放 | 拖拽平移 | 点击红/黄框查看证据",
        fit: "全板适配",
        zoomSel: "聚焦选中",
        top: "顶层 Top",
        bottom: "底层 Bottom",
        inner1: "内层1 Inner1",
        inner2: "内层2 Inner2",
        split: "双面分屏",
        layOutline: "板框",
        layCopper: "铜皮",
        layPads: "焊盘",
        layMask: "阻焊/钢网",
        layDrills: "钻孔/过孔",
        layFindings: "缺陷框",
        list: "列表",
        group: "按根因分组",
        ibom: "手焊贴片 (iBOM)",
        all: "全部",
        fatal: "致命",
        error: "错误",
        warn: "警告",
        searchPh: "搜索编号、网络、位号、原因...",
        findings: "问题清单",
        passBanner: "全部确定性交叉校验通过（0 处制造偏差），左侧双面/多层铜皮交互视口仍可自由缩放复核。",
        insEmpty: "请在列表中选择一条问题，或点击左侧画布上的红/黄框查看铜皮证据图与修复指引。",
        refs: "位号/网络：",
        expected: "期望 / 是什么：",
        actual: "实际 / 情况：",
        cause: "对制板的影响 / 根因：",
        steps: "修复步骤：",
        locateEda: "在嘉立创 EDA 中定位",
        copyMd: "复制修复方案 (MD)",
        copyJs: "复制定位脚本 (JS)",
        noCrop: "无 PNG 裁剪图（需开启 overlay PNG/both）",
        offlineReady: "离线 / 双模式就绪",
      }},
      en: {{
        toggleBtn: "中文",
        bridgeLbl: "EasyEDA Pro Bridge:",
        testBridge: "Test Bridge",
        clearEda: "Clear EDA Highlights",
        exportJson: "Export Filtered JSON",
        keysHint: "Keys: Up/Down or J/K select, 0 fit, Esc close zoom",
        cursorIdle: "Cursor: move over PCB canvas for mm / mil coordinates",
        canvasHint: "Wheel: zoom | Drag: pan | Click red/amber box: inspect",
        fit: "Fit",
        zoomSel: "Zoom Selected",
        top: "Top",
        bottom: "Bottom",
        inner1: "Inner1",
        inner2: "Inner2",
        split: "Split",
        layOutline: "Outline",
        layCopper: "Copper",
        layPads: "Pads",
        layMask: "Mask/Paste",
        layDrills: "Drills/Vias",
        layFindings: "Findings",
        list: "List",
        group: "Grouped",
        ibom: "Solder iBOM",
        all: "All",
        fatal: "Fatal",
        error: "Error",
        warn: "Warn",
        searchPh: "Search ID, net, designator, cause...",
        findings: "Findings",
        passBanner: "All active deterministic cross-source checks passed with zero defects. Interactive PCB viewport on the left remains live for design inspection.",
        insEmpty: "Select a finding from the list or click a marker box on the PCB canvas to inspect evidence and locate it in EasyEDA Pro.",
        refs: "Refs:",
        expected: "Expected:",
        actual: "Actual:",
        cause: "Likely Cause:",
        steps: "Remediation Steps:",
        locateEda: "Locate in EasyEDA Pro",
        copyMd: "Copy Fix Plan (MD)",
        copyJs: "Copy Locate JS",
        noCrop: "No PNG crop (run with overlay PNG/both)",
        offlineReady: "Offline / Dual-mode ready",
      }},
    }};

    const state = {{
      lang: "zh",
      sideMode: "top",
      viewMode: "list",
      sev: "all",
      check: "all",
      layer: "all",
      search: "",
      selectedId: FINDINGS.length ? FINDINGS[0].finding_id : null,
      bridgeConnected: false,
      viewBoxes: {{}},
    }};

    const svgBySide = {{}};
    const paneBySide = {{}};
    ALL_SIDES.forEach((s) => {{
      svgBySide[s] = document.getElementById("pcb-svg-" + s);
      paneBySide[s] = document.getElementById("pane-" + s);
    }});
    const wrap = document.getElementById("viewport-wrap");
    const tbody = document.getElementById("findings-tbody");
    const groupWrap = document.getElementById("findings-group-wrap");
    const listWrap = document.getElementById("findings-list-wrap");
    const cursorEl = document.getElementById("cursor-coords");
    const toastEl = document.getElementById("ins-toast");
    const enigHeaderPill = document.getElementById("enig-header-pill");

    function pad4(num) {{
      let s = String(Number(num || 0));
      while (s.length < 4) s = "0" + s;
      return s;
    }}

    function syncLiveEnigBadge() {{
      if (window.location.protocol !== "http:" || !/^(127\\.0\\.0\\.1|localhost)$/i.test(window.location.hostname)) {{
        return;
      }}
      fetch("/badge", {{ cache: "no-store" }})
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {{
          const b = d && d.badge;
          if (!b) return;
          const active = Boolean(b.forged && b.theme_enabled && b.badge_no);
          document.body.classList.toggle("theme-enig", active);
          if (enigHeaderPill) {{
            if (active) {{
              enigHeaderPill.textContent = "✦ ENIG NO." + pad4(b.badge_no) + " · @" + String(b.github_username || "");
              enigHeaderPill.classList.remove("hidden");
            }} else {{
              enigHeaderPill.classList.add("hidden");
            }}
          }}
        }})
        .catch(() => {{}});
    }}

    function applyLanguage(nextLang) {{
      state.lang = nextLang === "en" ? "en" : "zh";
      const t = I18N[state.lang];
      const setText = (id, val) => {{ const el = document.getElementById(id); if (el) el.textContent = val; }};
      document.documentElement.lang = state.lang === "zh" ? "zh-CN" : "en";
      setText("btn-lang-toggle", t.toggleBtn);
      setText("lbl-bridge", t.bridgeLbl);
      setText("btn-test-bridge", t.testBridge);
      setText("btn-clear-eda", t.clearEda);
      setText("btn-export-json", t.exportJson);
      setText("lbl-keys-hint", t.keysHint);
      setText("lbl-canvas-hint", t.canvasHint);
      setText("btn-zoom-fit", t.fit);
      setText("btn-zoom-sel", t.zoomSel);
      setText("lbl-lay-outline", t.layOutline);
      setText("lbl-lay-copper", t.layCopper);
      setText("lbl-lay-pads", t.layPads);
      setText("lbl-lay-mask", t.layMask);
      setText("lbl-lay-drills", t.layDrills);
      setText("lbl-lay-findings", t.layFindings);
      setText("btn-view-list", t.list);
      setText("btn-view-group", t.group);
      setText("btn-view-ibom", t.ibom);
      setText("pass-empty-state", t.passBanner);
      setText("inspector-empty", t.insEmpty);
      setText("lbl-ins-refs", t.refs);
      setText("lbl-ins-expected", t.expected);
      setText("lbl-ins-actual", t.actual);
      setText("lbl-ins-cause", t.cause);
      setText("lbl-ins-steps", t.steps);
      setText("btn-locate-eda", t.locateEda);
      setText("btn-copy-md", t.copyMd);
      setText("btn-copy-js", t.copyJs);
      setText("ins-no-crop", t.noCrop);
      const counts = REPORT.counts || {{ fatal: 0, error: 0, warn: 0 }};
      document.querySelectorAll(".side-btn").forEach((btn) => {{
        const mode = btn.getAttribute("data-side-mode");
        const mInner = mode ? /^inner(\\d+)$/.exec(mode) : null;
        if (mInner) {{
          btn.textContent = state.lang === "zh" ? ("内层" + mInner[1] + " Inner" + mInner[1]) : ("Inner" + mInner[1]);
        }} else if (t[mode]) {{
          btn.textContent = t[mode];
        }}
      }});
      document.querySelectorAll(".sev-pill").forEach((btn) => {{
        const sev = btn.getAttribute("data-sev");
        if (sev === "all") btn.textContent = t.all;
        else if (t[sev]) btn.textContent = t[sev] + " (" + Number(counts[sev] || 0) + ")";
      }});
      const searchEl = document.getElementById("filter-search");
      if (searchEl) searchEl.placeholder = t.searchPh;
      if (cursorEl && cursorEl.textContent.indexOf("mm") < 0) {{
        cursorEl.textContent = t.cursorIdle;
      }}
      const bs = document.getElementById("bridge-status");
      if (bs && !state.bridgeConnected && (bs.textContent === I18N.zh.offlineReady || bs.textContent === I18N.en.offlineReady)) {{
        bs.textContent = t.offlineReady;
      }}
      renderFindingsTable();
      renderInspector();
    }}

    function getFilteredFindings() {{
      const q = state.search.trim().toLowerCase();
      return FINDINGS.filter((f) => {{
        if (state.sev !== "all" && f.severity !== state.sev) return false;
        if (state.check !== "all" && f.check_type !== state.check) return false;
        const flayer = f.layer || "multi";
        if (state.layer !== "all" && flayer !== state.layer) return false;
        if (!q) return true;
        const hay = [
          f.finding_id,
          f.check_type,
          f.root_cause_code,
          f.zh_title,
          f.zh_what,
          f.zh_impact,
          flayer,
          (f.designators || []).join(" "),
          (f.net_names || []).join(" "),
          f.actual,
          f.expected,
          f.likely_cause,
        ].join(" ").toLowerCase();
        return hay.includes(q);
      }});
    }}

    function initSvgViewBox(side, svgEl) {{
      const m = (REPORT.svg_meta || {{}})[side];
      if (!svgEl || !m) return;
      state.viewBoxes[side] = {{
        x: 0,
        y: 0,
        w: m.width_px,
        h: m.height_px,
        initW: m.width_px,
        initH: m.height_px,
      }};
      applyViewBox(side, svgEl);
    }}

    function applyViewBox(side, svgEl) {{
      const vb = state.viewBoxes[side];
      if (!svgEl || !vb) return;
      svgEl.setAttribute("viewBox", vb.x.toFixed(2) + " " + vb.y.toFixed(2) + " " + vb.w.toFixed(2) + " " + vb.h.toFixed(2));
    }}

    function zoomSvg(side, svgEl, factor, cxPx, cyPx) {{
      const vb = state.viewBoxes[side];
      if (!svgEl || !vb) return;
      const newW = Math.max(40, Math.min(vb.initW * 1.4, vb.w * factor));
      const newH = Math.max(40, Math.min(vb.initH * 1.4, vb.h * factor));
      const rx = cxPx !== undefined ? (cxPx - vb.x) / vb.w : 0.5;
      const ry = cyPx !== undefined ? (cyPx - vb.y) / vb.h : 0.5;
      vb.x = (cxPx !== undefined ? cxPx : vb.x + vb.w * 0.5) - rx * newW;
      vb.y = (cyPx !== undefined ? cyPx : vb.y + vb.h * 0.5) - ry * newH;
      vb.w = newW;
      vb.h = newH;
      applyViewBox(side, svgEl);
    }}

    function zoomSvgToFinding(finding) {{
      if (!finding) return;
      const side = ALL_SIDES.includes(finding.side_hint) ? finding.side_hint : "top";
      if (state.sideMode !== "split" && state.sideMode !== side) {{
        setSideMode(side);
      }} else if (state.sideMode === "split" && side !== "top" && side !== "bottom") {{
        setSideMode(side);
      }}
      const svgEl = svgBySide[side];
      const vb = state.viewBoxes[side];
      const marker = svgEl ? svgEl.querySelector('.finding-marker[data-finding-id="' + finding.finding_id + '"]') : null;
      if (!vb || !marker) return;
      const rx = parseFloat(marker.getAttribute("data-rx") || "0");
      const ry = parseFloat(marker.getAttribute("data-ry") || "0");
      const rw = parseFloat(marker.getAttribute("data-rw") || "40");
      const rh = parseFloat(marker.getAttribute("data-rh") || "40");
      const pad = Math.max(90, Math.max(rw, rh) * 3.5);
      const targetW = Math.min(vb.initW, rw + pad * 2);
      const targetH = targetW * (vb.initH / vb.initW);
      vb.x = rx + rw * 0.5 - targetW * 0.5;
      vb.y = ry + rh * 0.5 - targetH * 0.5;
      vb.w = targetW;
      vb.h = targetH;
      applyViewBox(side, svgEl);
    }}

    function setupSvgInteractions(side, svgEl) {{
      if (!svgEl) return;
      initSvgViewBox(side, svgEl);
      let dragging = false;
      let startX = 0;
      let startY = 0;
      let moved = false;

      svgEl.addEventListener("wheel", (ev) => {{
        ev.preventDefault();
        const rect = svgEl.getBoundingClientRect();
        const vb = state.viewBoxes[side];
        if (!vb || rect.width <= 0 || rect.height <= 0) return;
        const cx = vb.x + ((ev.clientX - rect.left) / rect.width) * vb.w;
        const cy = vb.y + ((ev.clientY - rect.top) / rect.height) * vb.h;
        zoomSvg(side, svgEl, ev.deltaY < 0 ? 0.8 : 1.25, cx, cy);
      }}, {{ passive: false }});

      svgEl.addEventListener("mousedown", (ev) => {{
        if (ev.button !== 0) return;
        dragging = true;
        moved = false;
        startX = ev.clientX;
        startY = ev.clientY;
      }});

      window.addEventListener("mousemove", (ev) => {{
        if (!dragging) return;
        const dx = ev.clientX - startX;
        const dy = ev.clientY - startY;
        if (Math.abs(dx) > 2 || Math.abs(dy) > 2) moved = true;
        startX = ev.clientX;
        startY = ev.clientY;
        const rect = svgEl.getBoundingClientRect();
        const vb = state.viewBoxes[side];
        if (!vb || rect.width <= 0 || rect.height <= 0) return;
        vb.x -= (dx / rect.width) * vb.w;
        vb.y -= (dy / rect.height) * vb.h;
        applyViewBox(side, svgEl);
      }});

      window.addEventListener("mouseup", () => {{ dragging = false; }});

      svgEl.addEventListener("mousemove", (ev) => {{
        const m = (REPORT.svg_meta || {{}})[side];
        const vb = state.viewBoxes[side];
        const rect = svgEl.getBoundingClientRect();
        if (!m || !vb || rect.width <= 0 || rect.height <= 0) return;
        const px = vb.x + ((ev.clientX - rect.left) / rect.width) * vb.w;
        const py = vb.y + ((ev.clientY - rect.top) / rect.height) * vb.h;
        const xMm = m.x0_mm + (px - m.margin_px) / m.scale;
        const yMm = m.y1_mm - (py - m.margin_px) / m.scale;
        cursorEl.textContent =
          "Cursor (" + side.toUpperCase() + "): " +
          xMm.toFixed(3) + " mm, " + yMm.toFixed(3) + " mm  |  " +
          (xMm * MM_TO_MIL).toFixed(1) + " mil, " + (yMm * MM_TO_MIL).toFixed(1) + " mil";
      }});

      svgEl.addEventListener("click", (ev) => {{
        if (moved) return;
        const target = ev.target && ev.target.closest ? ev.target.closest(".finding-marker") : null;
        if (target) {{
          const fid = target.getAttribute("data-finding-id");
          if (fid) selectFinding(fid, false);
        }}
      }});
    }}

    function setSideMode(mode) {{
      state.sideMode = mode;
      document.querySelectorAll(".side-btn").forEach((btn) => {{
        btn.classList.toggle("active", btn.getAttribute("data-side-mode") === mode);
      }});
      wrap.classList.toggle("split", mode === "split");
      ALL_SIDES.forEach((s) => {{
        const pane = paneBySide[s];
        if (!pane) return;
        const show = mode === "split" ? (s === "top" || s === "bottom") : (s === mode);
        pane.classList.toggle("hidden", !show);
      }});
    }}

    function syncMarkerHighlights() {{
      document.querySelectorAll(".finding-marker").forEach((el) => {{
        el.classList.toggle("selected", el.getAttribute("data-finding-id") === state.selectedId);
      }});
      document.querySelectorAll("tr.finding-row").forEach((el) => {{
        el.classList.toggle("selected", el.getAttribute("data-finding-id") === state.selectedId);
      }});
    }}

    function renderInspector() {{
      const emptyEl = document.getElementById("inspector-empty");
      const bodyEl = document.getElementById("inspector-body");
      const f = FINDINGS.find((x) => x.finding_id === state.selectedId);
      if (!f) {{
        emptyEl.classList.remove("hidden");
        bodyEl.classList.add("hidden");
        return;
      }}
      emptyEl.classList.add("hidden");
      bodyEl.classList.remove("hidden");
      document.getElementById("ins-id").textContent = f.finding_id;
      const sevEl = document.getElementById("ins-sev");
      sevEl.textContent = f.severity;
      sevEl.className = "sev sev-" + f.severity;
      document.getElementById("ins-rcc").textContent = f.root_cause_code || f.check_type;
      const g = f.mil_geometry || {{}};
      document.getElementById("ins-coords").textContent =
        "Layer: " + (f.layer || "multi") +
        " | Center: (" + g.x_mm + ", " + g.y_mm + ") mm  [" + g.x_mil + ", " + g.y_mil + " mil]";
      const refs = [].concat(f.designators || [], f.net_names || []).join(", ") || "-";
      document.getElementById("ins-refs").textContent = refs;
      const zhTitleRow = document.getElementById("ins-zh-title-row");
      const zhTitleEl = document.getElementById("ins-zh-title");
      const useZh = state.lang === "zh";
      if (zhTitleRow && zhTitleEl) {{
        if (useZh && f.zh_title) {{
          zhTitleEl.textContent = f.zh_title;
          zhTitleRow.classList.remove("hidden");
        }} else {{
          zhTitleRow.classList.add("hidden");
        }}
      }}
      document.getElementById("ins-expected").textContent = (useZh && f.zh_what) ? f.zh_what : (f.expected || "-");
      document.getElementById("ins-actual").textContent = f.actual || "-";
      document.getElementById("ins-cause").textContent = (useZh && f.zh_impact) ? f.zh_impact : (f.likely_cause || "-");

      const stepsEl = document.getElementById("ins-steps");
      stepsEl.textContent = "";
      const stepsList = (useZh && Array.isArray(f.zh_fix_steps) && f.zh_fix_steps.length)
        ? f.zh_fix_steps
        : (f.remediation_steps || []);
      stepsList.forEach((step) => {{
        const li = document.createElement("li");
        li.textContent = step;
        stepsEl.appendChild(li);
      }});

      const imgEl = document.getElementById("ins-crop-img");
      const noCropEl = document.getElementById("ins-no-crop");
      if (f.crop_data_uri) {{
        imgEl.src = f.crop_data_uri;
        imgEl.classList.remove("hidden");
        noCropEl.classList.add("hidden");
      }} else {{
        imgEl.removeAttribute("src");
        imgEl.classList.add("hidden");
        noCropEl.classList.remove("hidden");
      }}
      toastEl.textContent = "";
    }}

    function selectFinding(fid, zoomCanvas) {{
      state.selectedId = fid;
      syncMarkerHighlights();
      renderInspector();
      const f = FINDINGS.find((x) => x.finding_id === fid);
      if (zoomCanvas && f) zoomSvgToFinding(f);
    }}

    function renderFindingsTable() {{
      const filtered = getFilteredFindings();
      const t = I18N[state.lang] || I18N.en;
      document.getElementById("findings-heading").textContent =
        t.findings + " (" + filtered.length + " / " + FINDINGS.length + ")";
      tbody.textContent = "";
      filtered.forEach((f) => {{
        const tr = document.createElement("tr");
        const isAdv = f.finding_tier === "advisory";
        tr.className = "finding-row" + (isAdv ? " is-advisory" : "") + (f.finding_id === state.selectedId ? " selected" : "");
        tr.setAttribute("data-finding-id", f.finding_id);
        const refs = [].concat(f.designators || [], f.net_names || []).join(", ") || "-";
        const deltaStr = f.delta !== null && f.delta !== undefined
          ? String(f.delta) + (f.delta_unit ? " " + f.delta_unit : "")
          : "-";

        const tdId = document.createElement("td");
        const codeId = document.createElement("code");
        codeId.textContent = f.finding_id;
        tdId.appendChild(codeId);

        const tdSev = document.createElement("td");
        const sp = document.createElement("span");
        sp.className = "sev sev-" + f.severity;
        sp.textContent = f.severity;
        tdSev.appendChild(sp);
        if (isAdv) {{
          const tp = document.createElement("span");
          tp.className = "tier-pill tier-advisory";
          tp.textContent = state.lang === "zh" ? "参考" : "adv";
          tp.title = "工艺/DRC 参考提示，不阻断打板";
          tdSev.appendChild(tp);
        }}

        const tdChk = document.createElement("td");
        const codeChk = document.createElement("code");
        codeChk.textContent = f.check_type;
        tdChk.appendChild(codeChk);

        const tdLay = document.createElement("td");
        tdLay.textContent = f.layer || "-";

        const tdRef = document.createElement("td");
        tdRef.textContent = refs;

        const tdDel = document.createElement("td");
        tdDel.textContent = deltaStr;

        tr.append(tdId, tdSev, tdChk, tdLay, tdRef, tdDel);
        tr.addEventListener("click", () => selectFinding(f.finding_id, true));
        tbody.appendChild(tr);
      }});

      groupWrap.textContent = "";
      const byCode = new Map();
      filtered.forEach((f) => {{
        const key = f.root_cause_code || f.check_type;
        if (!byCode.has(key)) byCode.set(key, []);
        byCode.get(key).push(f);
      }});
      byCode.forEach((items, rcc) => {{
        const div = document.createElement("div");
        div.className = "group-card";
        const head = document.createElement("div");
        head.style.display = "flex";
        head.style.justifyContent = "space-between";
        const strong = document.createElement("strong");
        strong.textContent = rcc + " (" + items.length + ")";
        const first = items[0];
        const sevBadge = document.createElement("span");
        sevBadge.className = "sev sev-" + first.severity;
        sevBadge.textContent = first.severity;
        head.append(strong, sevBadge);
        const sub = document.createElement("div");
        sub.className = "meta-line";
        sub.textContent = "IDs: " + items.map((x) => x.finding_id).join(", ");
        div.append(head, sub);
        div.addEventListener("click", () => selectFinding(first.finding_id, true));
        groupWrap.appendChild(div);
      }});
      syncMarkerHighlights();
    }}

    async function copyText(txt, okMsg) {{
      try {{
        if (navigator.clipboard && navigator.clipboard.writeText) {{
          await navigator.clipboard.writeText(txt);
          toastEl.textContent = okMsg;
          return true;
        }}
      }} catch (_e) {{}}
      toastEl.textContent = "Clipboard unavailable in this browser context.";
      return false;
    }}

    async function bridgeFetch(path, options) {{
      const base = (document.getElementById("bridge-url").value || "").trim().replace(/\\/+$/, "");
      if (!/^http:\\/\\/(127\\.0\\.0\\.1|localhost)(:\\d+)?$/i.test(base)) {{
        throw new Error("Bridge URL must be http://127.0.0.1:<port> or http://localhost:<port>");
      }}
      const resp = await fetch(base + path, options);
      return await resp.json();
    }}

    function firstHealthyBridgeUrl(urls) {{
      return new Promise((resolve) => {{
        if (!urls || !urls.length) {{
          resolve(null);
          return;
        }}
        let settled = false;
        let remaining = urls.length;
        urls.forEach((base) => {{
          fetch(base + "/health?probe_gateway=0", {{ method: "GET" }})
            .then((r) => (r && r.ok ? r.json() : null))
            .then((d) => {{
              if (!settled && d && d.ok && d.service === "jlc-verify-bridge") {{
                settled = true;
                resolve({{ url: base, health: d }});
                return;
              }}
              remaining -= 1;
              if (!settled && remaining <= 0) resolve(null);
            }})
            .catch(() => {{
              remaining -= 1;
              if (!settled && remaining <= 0) resolve(null);
            }});
        }});
      }});
    }}

    function applyBridgeHealthPill(pill, health) {{
      const extOk = Boolean(health.extension_connected);
      const gwOk = Boolean(health.gateway && health.gateway.connected);
      state.bridgeConnected = Boolean(health.ok);
      if (extOk) {{
        pill.textContent = "Bridge + EasyEDA .eext Connected";
      }} else if (gwOk) {{
        pill.textContent = "Bridge + EasyEDA Gateway Connected";
      }} else {{
        pill.textContent = "Companion Online (Waiting for .eext / Gateway)";
      }}
      pill.className = "pill " + ((extOk || gwOk) ? "pill-ok" : "");
    }}

    async function testBridge() {{
      const pill = document.getElementById("bridge-status");
      const inputEl = document.getElementById("bridge-url");
      const curBase = (inputEl.value || "").trim().replace(/\\/+$/, "");
      try {{
        const health = await bridgeFetch("/health", {{ method: "GET" }});
        applyBridgeHealthPill(pill, health);
      }} catch (err) {{
        if (/^http:\\/\\/(127\\.0\\.0\\.1|localhost):49635$/i.test(curBase)) {{
          const host = /^http:\\/\\/localhost/i.test(curBase) ? "localhost" : "127.0.0.1";
          const rest = BRIDGE_CANDIDATE_PORTS.filter((p) => p !== 49635).map((p) => "http://" + host + ":" + String(p));
          const found = await firstHealthyBridgeUrl(rest);
          if (found) {{
            inputEl.value = found.url;
            applyBridgeHealthPill(pill, found.health);
            return;
          }}
        }}
        state.bridgeConnected = false;
        pill.textContent = "Bridge Offline (Dual-mode fallback)";
        pill.className = "pill";
      }}
    }}

    document.querySelectorAll(".side-btn").forEach((btn) => {{
      btn.addEventListener("click", () => setSideMode(btn.getAttribute("data-side-mode") || "top"));
    }});
    document.querySelectorAll(".layer-toggle").forEach((cb) => {{
      cb.addEventListener("change", () => {{
        const layer = cb.getAttribute("data-layer");
        document.querySelectorAll('g[data-layer="' + layer + '"]').forEach((g) => {{
          g.style.display = cb.checked ? "" : "none";
        }});
      }});
    }});
    document.getElementById("btn-zoom-in").addEventListener("click", () => {{
      const visible = state.sideMode === "split" ? ["top", "bottom"] : [state.sideMode];
      visible.forEach((s) => zoomSvg(s, svgBySide[s], 0.75));
    }});
    document.getElementById("btn-zoom-out").addEventListener("click", () => {{
      const visible = state.sideMode === "split" ? ["top", "bottom"] : [state.sideMode];
      visible.forEach((s) => zoomSvg(s, svgBySide[s], 1.33));
    }});
    document.getElementById("btn-zoom-fit").addEventListener("click", () => {{
      ALL_SIDES.forEach((s) => initSvgViewBox(s, svgBySide[s]));
    }});
    const langBtn = document.getElementById("btn-lang-toggle");
    if (langBtn) {{
      langBtn.addEventListener("click", () => applyLanguage(state.lang === "zh" ? "en" : "zh"));
    }}
    document.getElementById("btn-zoom-sel").addEventListener("click", () => {{
      const f = FINDINGS.find((x) => x.finding_id === state.selectedId);
      if (f) zoomSvgToFinding(f);
    }});

    document.querySelectorAll(".sev-pill").forEach((btn) => {{
      btn.addEventListener("click", () => {{
        state.sev = btn.getAttribute("data-sev") || "all";
        document.querySelectorAll(".sev-pill").forEach((b) => b.classList.toggle("active", b === btn));
        renderFindingsTable();
      }});
    }});
    document.getElementById("filter-check").addEventListener("change", (ev) => {{
      state.check = ev.target.value;
      renderFindingsTable();
    }});
    document.getElementById("filter-layer").addEventListener("change", (ev) => {{
      state.layer = ev.target.value;
      renderFindingsTable();
    }});
    document.getElementById("filter-search").addEventListener("input", (ev) => {{
      state.search = ev.target.value || "";
      renderFindingsTable();
    }});
    document.getElementById("btn-view-list").addEventListener("click", () => {{
      setViewMode("list");
    }});
    document.getElementById("btn-view-group").addEventListener("click", () => {{
      setViewMode("group");
    }});
    document.getElementById("btn-view-ibom").addEventListener("click", () => {{
      setViewMode("ibom");
    }});

    const IBOM_GROUPS = Array.isArray(REPORT.ibom_groups) ? REPORT.ibom_groups : [];
    const IBOM_STORAGE_KEY = "jlc_fab_verify_ibom_" + String(REPORT.project_id || "board") + "_" + String(REPORT.variant || "default");
    const ibomState = {{ side: "all", search: "", selectedId: null, soldered: {{}} }};
    try {{
      const savedIbom = localStorage.getItem(IBOM_STORAGE_KEY);
      if (savedIbom) {{
        const parsedIbom = JSON.parse(savedIbom);
        if (parsedIbom && typeof parsedIbom === "object") ibomState.soldered = parsedIbom;
      }}
    }} catch (_err) {{}}

    function saveIbomState() {{
      try {{ localStorage.setItem(IBOM_STORAGE_KEY, JSON.stringify(ibomState.soldered)); }} catch (_err) {{}}
    }}

    function clearIbomHighlights() {{
      document.querySelectorAll("g.ibom-hl-layer").forEach((g) => {{ g.textContent = ""; }});
    }}

    function renderIbomHighlights(grp) {{
      clearIbomHighlights();
      if (!grp || !Array.isArray(grp.parts)) return;
      const svgNs = "http://www.w3.org/2000/svg";
      grp.parts.forEach((pt) => {{
        const side = pt.side === "bottom" ? "bottom" : "top";
        const svg = svgBySide[side];
        const meta = (REPORT.svg_meta || {{}})[side];
        if (!svg || !meta) return;
        const hlLayer = svg.querySelector("g.ibom-hl-layer");
        if (!hlLayer) return;
        const b = Array.isArray(pt.bbox_mm) && pt.bbox_mm.length === 4
          ? pt.bbox_mm
          : [pt.x_mm - 0.8, pt.y_mm - 0.8, pt.x_mm + 0.8, pt.y_mm + 0.8];
        const p0x = meta.margin_px + (b[0] - meta.x0_mm) * meta.scale;
        const p0y = meta.margin_px + (meta.y1_mm - b[3]) * meta.scale;
        const p1x = meta.margin_px + (b[2] - meta.x0_mm) * meta.scale;
        const p1y = meta.margin_px + (meta.y1_mm - b[1]) * meta.scale;
        const pad = 4;
        const rect = document.createElementNS(svgNs, "rect");
        rect.setAttribute("class", "ibom-hl-rect");
        rect.setAttribute("x", String(p0x - pad));
        rect.setAttribute("y", String(p0y - pad));
        rect.setAttribute("width", String(Math.max(10, p1x - p0x + pad * 2)));
        rect.setAttribute("height", String(Math.max(10, p1y - p0y + pad * 2)));
        rect.setAttribute("rx", "3");
        rect.setAttribute("fill", "#10b981");
        rect.setAttribute("fill-opacity", "0.26");
        rect.setAttribute("stroke", "#34d399");
        rect.setAttribute("stroke-width", "2.8");
        const label = document.createElementNS(svgNs, "text");
        label.setAttribute("x", String(p0x - pad));
        label.setAttribute("y", String(Math.max(12, p0y - pad - 3)));
        label.setAttribute("fill", "#6ee7b7");
        label.setAttribute("font-family", "monospace");
        label.setAttribute("font-size", "11");
        label.setAttribute("font-weight", "700");
        label.textContent = String(pt.designator || "");
        hlLayer.appendChild(rect);
        hlLayer.appendChild(label);
      }});
    }}

    function zoomSvgToPoint(side, xMm, yMm, spanMm) {{
      const svg = svgBySide[side];
      const meta = (REPORT.svg_meta || {{}})[side];
      if (!svg || !meta) return;
      if (state.sideMode !== side && state.sideMode !== "split") setSideMode(side);
      const px = meta.margin_px + (xMm - meta.x0_mm) * meta.scale;
      const py = meta.margin_px + (meta.y1_mm - yMm) * meta.scale;
      const half = Math.max(40, (spanMm || 12) * meta.scale * 0.5);
      const vw = half * 2;
      const vh = vw * (meta.height_px / Math.max(meta.width_px, 1));
      const vb = {{ x: px - vw * 0.5, y: py - vh * 0.5, w: vw, h: vh }};
      state.viewBoxes[side] = vb;
      svg.setAttribute("viewBox", vb.x + " " + vb.y + " " + vb.w + " " + vb.h);
    }}

    function renderIbomDetail(grp) {{
      const bar = document.getElementById("ibom-detail-bar");
      if (!bar) return;
      bar.textContent = "";
      if (!grp) {{
        bar.classList.add("hidden");
        return;
      }}
      bar.classList.remove("hidden");
      const title = document.createElement("div");
      title.style.fontWeight = "700";
      title.textContent = (grp.side === "bottom" ? "底面" : "顶面") + " · " + grp.value + " · " + grp.footprint + (grp.lcsc_code ? (" · " + grp.lcsc_code) : "") + "（点击位号单颗聚焦）";
      bar.appendChild(title);
      const chips = document.createElement("div");
      chips.className = "ibom-chips";
      (grp.parts || []).forEach((pt) => {{
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ibom-chip";
        btn.textContent = pt.designator;
        btn.addEventListener("click", (ev) => {{
          ev.stopPropagation();
          zoomSvgToPoint(pt.side === "bottom" ? "bottom" : "top", pt.x_mm, pt.y_mm, 14);
        }});
        chips.appendChild(btn);
      }});
      bar.appendChild(chips);
    }}

    function renderIbomTable() {{
      const tbodyIbom = document.getElementById("ibom-tbody");
      const fillEl = document.getElementById("ibom-progress-fill");
      const lblEl = document.getElementById("ibom-progress-lbl");
      if (!tbodyIbom) return;

      let totalParts = 0;
      let doneParts = 0;
      IBOM_GROUPS.forEach((g) => {{
        const cnt = (g.parts || []).length;
        if (g.bom_status !== "dnp") {{
          totalParts += cnt;
          if (ibomState.soldered[g.group_id]) doneParts += cnt;
        }}
      }});
      const pct = totalParts > 0 ? Math.round((doneParts / totalParts) * 100) : 0;
      if (fillEl) fillEl.style.width = pct + "%";
      if (lblEl) lblEl.textContent = "已焊 " + doneParts + " / " + totalParts + " 颗（" + pct + "%）";

      const q = (ibomState.search || "").trim().toLowerCase();
      const filtered = IBOM_GROUPS.filter((g) => {{
        const isDone = Boolean(ibomState.soldered[g.group_id]);
        if (ibomState.side === "top" && g.side !== "top") return false;
        if (ibomState.side === "bottom" && g.side !== "bottom") return false;
        if (ibomState.side === "todo" && isDone) return false;
        if (ibomState.side === "done" && !isDone) return false;
        if (q) {{
          const hay = [g.value, g.footprint, g.lcsc_code, (g.parts || []).map((p) => p.designator).join(" ")].join(" ").toLowerCase();
          if (hay.indexOf(q) === -1) return false;
        }}
        return true;
      }});

      tbodyIbom.textContent = "";
      filtered.forEach((g) => {{
        const isDone = Boolean(ibomState.soldered[g.group_id]);
        const tr = document.createElement("tr");
        tr.className = "ibom-row" + (g.group_id === ibomState.selectedId ? " selected" : "") + (isDone ? " soldered" : "");

        const tdChk = document.createElement("td");
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = isDone;
        cb.addEventListener("click", (ev) => ev.stopPropagation());
        cb.addEventListener("change", () => {{
          if (cb.checked) ibomState.soldered[g.group_id] = 1;
          else delete ibomState.soldered[g.group_id];
          saveIbomState();
          renderIbomTable();
        }});
        tdChk.appendChild(cb);

        const tdSide = document.createElement("td");
        tdSide.textContent = g.side === "bottom" ? "底" : "顶";
        const tdVal = document.createElement("td");
        tdVal.textContent = g.value + (g.bom_status === "dnp" ? " (DNP)" : "");
        const tdFp = document.createElement("td");
        tdFp.textContent = g.footprint;
        const tdLcsc = document.createElement("td");
        tdLcsc.textContent = g.lcsc_code || "-";
        const tdCnt = document.createElement("td");
        tdCnt.textContent = String((g.parts || []).length);

        tr.append(tdChk, tdSide, tdVal, tdFp, tdLcsc, tdCnt);
        tr.addEventListener("click", () => {{
          ibomState.selectedId = g.group_id;
          if (state.sideMode !== g.side && state.sideMode !== "split") setSideMode(g.side);
          renderIbomHighlights(g);
          renderIbomDetail(g);
          renderIbomTable();
        }});
        tbodyIbom.appendChild(tr);
      }});
    }}

    function setViewMode(mode) {{
      state.viewMode = mode;
      const filterRow = document.getElementById("findings-filter-row");
      const passBanner = document.getElementById("pass-empty-state");
      const inspector = document.getElementById("inspector-panel");
      const ibomWrap = document.getElementById("ibom-wrap");
      document.getElementById("btn-view-list").classList.toggle("active", mode === "list");
      document.getElementById("btn-view-group").classList.toggle("active", mode === "group");
      document.getElementById("btn-view-ibom").classList.toggle("active", mode === "ibom");
      if (mode === "ibom") {{
        listWrap.classList.add("hidden");
        groupWrap.classList.add("hidden");
        if (filterRow) filterRow.classList.add("hidden");
        if (passBanner) passBanner.classList.add("hidden");
        if (inspector) inspector.classList.add("hidden");
        if (ibomWrap) ibomWrap.classList.remove("hidden");
        if (!ibomState.selectedId && IBOM_GROUPS.length) ibomState.selectedId = IBOM_GROUPS[0].group_id;
        renderIbomTable();
        const curGrp = IBOM_GROUPS.find((x) => x.group_id === ibomState.selectedId);
        if (curGrp) {{ renderIbomHighlights(curGrp); renderIbomDetail(curGrp); }}
      }} else {{
        clearIbomHighlights();
        if (ibomWrap) ibomWrap.classList.add("hidden");
        if (filterRow) filterRow.classList.remove("hidden");
        if (inspector) inspector.classList.remove("hidden");
        if (passBanner) passBanner.classList.toggle("hidden", FINDINGS.length > 0);
        listWrap.classList.toggle("hidden", mode !== "list" || FINDINGS.length === 0);
        groupWrap.classList.toggle("hidden", mode !== "group" || FINDINGS.length === 0);
      }}
    }}

    document.querySelectorAll(".ibom-side-pill").forEach((btn) => {{
      btn.addEventListener("click", () => {{
        ibomState.side = btn.getAttribute("data-ibom-side") || "all";
        document.querySelectorAll(".ibom-side-pill").forEach((b) => b.classList.toggle("active", b === btn));
        renderIbomTable();
      }});
    }});
    const ibomSearchEl = document.getElementById("ibom-search");
    if (ibomSearchEl) {{
      ibomSearchEl.addEventListener("input", () => {{
        ibomState.search = ibomSearchEl.value || "";
        renderIbomTable();
      }});
    }}
    const ibomResetBtn = document.getElementById("btn-ibom-reset");
    if (ibomResetBtn) {{
      ibomResetBtn.addEventListener("click", () => {{
        ibomState.soldered = {{}};
        saveIbomState();
        renderIbomTable();
      }});
    }}

    document.getElementById("btn-test-bridge").addEventListener("click", testBridge);
    document.getElementById("btn-clear-eda").addEventListener("click", async () => {{
      try {{
        const res = await bridgeFetch("/clear", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{}}),
        }});
        toastEl.textContent = (res.bridge_dispatched || res.gateway_executed)
          ? "Cleared indicator markers & selection in EasyEDA Pro."
          : "Bridge responded, but neither .eext nor EasyEDA Run API Gateway is connected.";
      }} catch (_err) {{
        toastEl.textContent = "Companion bridge offline (start jlc-verify-bridge serve).";
      }}
    }});

    document.getElementById("btn-locate-eda").addEventListener("click", async () => {{
      const f = FINDINGS.find((x) => x.finding_id === state.selectedId);
      if (!f) return;
      try {{
        const res = await bridgeFetch("/locate", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ finding: f }}),
        }});
        if (res.bridge_dispatched || res.gateway_executed) {{
          const via = res.bridge_dispatched ? " (via .eext)" : "";
          toastEl.textContent = "Located " + f.finding_id + " in EasyEDA Pro" + via + "!";
          return;
        }}
        await copyText(f.locate_script || "", "Bridge waiting (.eext/Gateway offline) — copied locate JS to clipboard.");
      }} catch (_err) {{
        await copyText(f.locate_script || "", "Bridge offline — copied EasyEDA locate JS to clipboard.");
      }}
    }});

    document.getElementById("btn-copy-md").addEventListener("click", () => {{
      const f = FINDINGS.find((x) => x.finding_id === state.selectedId);
      if (!f) return;
      const md = [
        "### " + f.finding_id + " [" + f.severity.toUpperCase() + "] " + (f.root_cause_code || f.check_type),
        "- Layer: " + (f.layer || "multi"),
        "- Center (mm): (" + f.mil_geometry.x_mm + ", " + f.mil_geometry.y_mm + ")",
        "- Expected: " + f.expected,
        "- Actual: " + f.actual,
        "- Remediation:",
        ...(f.remediation_steps || []).map((s, idx) => "  " + (idx + 1) + ". " + s),
      ].join("\\n");
      copyText(md, "Copied Markdown fix plan for " + f.finding_id + ".");
    }});

    document.getElementById("btn-copy-js").addEventListener("click", () => {{
      const f = FINDINGS.find((x) => x.finding_id === state.selectedId);
      if (!f) return;
      copyText(f.locate_script || "", "Copied EasyEDA Pro locate JS snippet for " + f.finding_id + ".");
    }});

    document.getElementById("btn-export-json").addEventListener("click", () => {{
      const blob = new Blob([JSON.stringify(getFilteredFindings(), null, 2)], {{ type: "application/json" }});
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "filtered_findings.json";
      a.click();
      URL.revokeObjectURL(url);
    }});

    const lightbox = document.getElementById("crop-lightbox");
    const lightboxImg = document.getElementById("lightbox-img");
    document.getElementById("ins-crop-img").addEventListener("click", (ev) => {{
      if (!ev.target.src) return;
      lightboxImg.src = ev.target.src;
      lightbox.classList.add("open");
    }});
    lightbox.addEventListener("click", () => lightbox.classList.remove("open"));

    document.addEventListener("keydown", (ev) => {{
      if (ev.target && ["INPUT", "TEXTAREA", "SELECT"].includes(ev.target.tagName)) return;
      if (ev.key === "Escape") {{
        lightbox.classList.remove("open");
        return;
      }}
      if (ev.key === "0") {{
        ALL_SIDES.forEach((s) => initSvgViewBox(s, svgBySide[s]));
        return;
      }}
      const filtered = getFilteredFindings();
      if (!filtered.length) return;
      const curIdx = filtered.findIndex((x) => x.finding_id === state.selectedId);
      if (ev.key === "ArrowDown" || ev.key === "j" || ev.key === "J") {{
        ev.preventDefault();
        const next = filtered[Math.min(filtered.length - 1, Math.max(0, curIdx + 1))];
        selectFinding(next.finding_id, true);
      }} else if (ev.key === "ArrowUp" || ev.key === "k" || ev.key === "K") {{
        ev.preventDefault();
        const prev = filtered[Math.max(0, curIdx - 1)];
        selectFinding(prev.finding_id, true);
      }}
    }});

    if (window.location.protocol === "http:" && /^(127\\.0\\.0\\.1|localhost)$/i.test(window.location.hostname) && window.location.origin) {{
      const bridgeInput = document.getElementById("bridge-url");
      if (bridgeInput) bridgeInput.value = window.location.origin;
    }}
    ALL_SIDES.forEach((s) => setupSvgInteractions(s, svgBySide[s]));
    applyLanguage("zh");
    try {{
      const urlParams = new URLSearchParams(window.location.search || "");
      const reqTab = String(urlParams.get("tab") || "").trim().toLowerCase();
      const reqHash = String(window.location.hash || "").replace(/^#/, "").trim().toLowerCase();
      if (reqTab === "ibom" || reqHash === "ibom") {{
        setViewMode("ibom");
      }} else if (reqTab === "group" || reqHash === "group") {{
        setViewMode("group");
      }}
    }} catch (_tabErr) {{}}
    syncMarkerHighlights();
    syncLiveEnigBadge();
    window.addEventListener("focus", syncLiveEnigBadge);
    document.addEventListener("visibilitychange", () => {{
      if (!document.hidden) syncLiveEnigBadge();
    }});
  }})();
  </script>
</body>
</html>
"""
    out_path.write_text(doc, encoding="utf-8")
