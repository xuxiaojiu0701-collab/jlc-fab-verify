"""Read-only pixel-level copper revision diff & structured ECO review for fabrication packages."""

from __future__ import annotations

import base64
from collections.abc import Iterable
import html
import io
import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from . import __version__
from .checks.check_connectivity import _render_copper_layer_1bit
from .checks.check_outline import _stitch_fab_outline_loops
from .cost_optimizer import evaluate_jlc_free_proto
from .fab_parser import BomRow, CplRow, DrillHole, FabParseError, ParsedFabPackage, load_fabrication_package
from .safety import assert_output_dir_isolated, compute_path_sha256, write_evidence_manifest


def _layer_sort_key(layer_name: str) -> tuple[int, int, str]:
    low = str(layer_name or "").strip().lower()
    if low == "top":
        return (0, 0, low)
    if low.startswith("inner") and low[5:].isdigit():
        return (1, int(low[5:]), low)
    if low == "bottom":
        return (2, 0, low)
    return (3, 0, low)


def _extract_stitched_outline_and_cutouts(
    pkg: ParsedFabPackage,
    align: dict[str, Any],
) -> tuple[list[tuple[float, float]] | None, list[list[tuple[float, float]]] | None]:
    if pkg.outline_segments:
        loops = _stitch_fab_outline_loops(pkg.outline_segments, align)
        if loops:
            outer = loops[0][1] if len(loops[0][1]) >= 3 else None
            cutouts = [lp[1] for lp in loops[1:] if len(lp[1]) >= 3]
            return outer, (cutouts or None)
    if len(pkg.outline_points) >= 3:
        dx = float(align.get("dx_mm", 0.0))
        dy = float(align.get("dy_mm", 0.0))
        return [(px + dx, py + dy) for px, py in pkg.outline_points], None
    return None, None

MAX_DIFF_RASTER_PX = 4500
_BG_RGB = (11, 18, 32)
_UNCHANGED_RGB = (100, 116, 139)
_REMOVED_RGB = (239, 68, 68)
_ADDED_RGB = (16, 185, 129)
_BEFORE_ONLY_RGB = (245, 158, 11)
_AFTER_ONLY_RGB = (16, 185, 129)


def _bbox_from_pkg(pkg: ParsedFabPackage) -> tuple[float, float, float, float] | None:
    if pkg.outline_bbox_mm is not None:
        return pkg.outline_bbox_mm
    bboxes = [b for b in pkg.copper_bboxes_mm.values() if b is not None]
    if not bboxes:
        return None
    return (
        min(b[0] for b in bboxes),
        min(b[1] for b in bboxes),
        max(b[2] for b in bboxes),
        max(b[3] for b in bboxes),
    )


def _bbox_dims(bbox: tuple[float, float, float, float] | None) -> tuple[float, float] | None:
    if bbox is None:
        return None
    w = float(bbox[2]) - float(bbox[0])
    h = float(bbox[3]) - float(bbox[1])
    if w <= 0.0 or h <= 0.0:
        return None
    return (round(w, 3), round(h, 3))


def _estimate_layer_count(pkg: ParsedFabPackage) -> int:
    inners = [k for k in pkg.copper_ops_by_layer if k.startswith("inner")]
    has_top = "top" in pkg.copper_ops_by_layer
    has_bot = "bottom" in pkg.copper_ops_by_layer
    return max(1, (1 if has_top else 0) + (1 if has_bot else 0) + len(inners))


def _bom_by_des(rows: list[BomRow]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        des = str(row.designator or "").strip()
        if not des:
            continue
        out[des] = {
            "value": str(row.value or row.comment or "").strip(),
            "footprint": str(row.footprint or "").strip(),
            "lcsc_code": str(row.lcsc_code or "").strip().upper(),
            "manufacturer_part": str(row.manufacturer_part or "").strip(),
        }
    return out


def _cpl_by_des(rows: list[CplRow]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        des = str(row.designator or "").strip()
        if not des:
            continue
        out[des] = {
            "x_mm": round(float(row.mid_x_mm), 3),
            "y_mm": round(float(row.mid_y_mm), 3),
            "rotation_deg": round(float(row.rotation_deg) % 360.0, 2),
            "side": str(row.side or "top").lower(),
        }
    return out


def _angle_delta_deg(a: float, b: float) -> float:
    d = abs((a - b) % 360.0)
    return min(d, 360.0 - d)


def _drill_grid(holes: list[DrillHole], cell_mm: float = 0.5) -> dict[tuple[int, int], list[tuple[float, float]]]:
    grid: dict[tuple[int, int], list[tuple[float, float]]] = {}
    for h in holes:
        x, y = float(h.x_mm), float(h.y_mm)
        key = (int(math.floor(x / cell_mm)), int(math.floor(y / cell_mm)))
        grid.setdefault(key, []).append((x, y))
    return grid


def _estimate_best_translation(
    b_pkg: ParsedFabPackage,
    a_pkg: ParsedFabPackage,
    b_bbox: tuple[float, float, float, float] | None,
    a_bbox: tuple[float, float, float, float] | None,
) -> tuple[float, float, str]:
    """Choose best rigid translation (dx_after_to_before, dy_after_to_before) via drill/CPL anchors."""
    candidates: list[tuple[float, float, str]] = []

    def _add_cand(dx: float, dy: float, name: str) -> None:
        for ex, ey, _ in candidates:
            if math.hypot(dx - ex, dy - ey) <= 0.01:
                return
        candidates.append((float(dx), float(dy), name))

    _add_cand(0.0, 0.0, "zero_origin")

    b_cpl = _cpl_by_des(b_pkg.cpl_rows)
    a_cpl = _cpl_by_des(a_pkg.cpl_rows)
    common_des = sorted(set(b_cpl) & set(a_cpl))
    if len(common_des) >= 3:
        dxs = sorted(a_cpl[d]["x_mm"] - b_cpl[d]["x_mm"] for d in common_des)
        dys = sorted(a_cpl[d]["y_mm"] - b_cpl[d]["y_mm"] for d in common_des)
        mid = len(common_des) // 2
        if len(common_des) % 2 == 1:
            mdx, mdy = dxs[mid], dys[mid]
        else:
            mdx = (dxs[mid - 1] + dxs[mid]) * 0.5
            mdy = (dys[mid - 1] + dys[mid]) * 0.5
        _add_cand(mdx, mdy, "cpl_median")

    if b_bbox is not None and a_bbox is not None:
        bcx = (b_bbox[0] + b_bbox[2]) * 0.5
        bcy = (b_bbox[1] + b_bbox[3]) * 0.5
        acx = (a_bbox[0] + a_bbox[2]) * 0.5
        acy = (a_bbox[1] + a_bbox[3]) * 0.5
        _add_cand(a_bbox[0] - b_bbox[0], a_bbox[1] - b_bbox[1], "outline_bottom_left")
        _add_cand(acx - bcx, acy - bcy, "outline_center")
        _add_cand(a_bbox[0] - b_bbox[0], a_bbox[3] - b_bbox[3], "outline_top_left")
        _add_cand(a_bbox[2] - b_bbox[2], a_bbox[1] - b_bbox[1], "outline_bottom_right")
        _add_cand(a_bbox[2] - b_bbox[2], a_bbox[3] - b_bbox[3], "outline_top_right")

    b_drills = list(b_pkg.drills_pth) + list(b_pkg.drills_npth)
    a_drills = list(a_pkg.drills_pth) + list(a_pkg.drills_npth)
    if (b_drills and a_drills) or common_des:
        cell_mm = 0.5
        sample_a = a_drills
        if len(sample_a) > 500:
            step = max(1, len(sample_a) // 500)
            sample_a = sample_a[::step][:500]
        b_grid = _drill_grid(b_drills, cell_mm=cell_mm) if (b_drills and sample_a) else {}
        drill_tol = 0.15
        cpl_tol = 0.20

        best_key: tuple[int, float, int] = (0, float("-inf"), -1)
        best_res: tuple[float, float, str] | None = None
        for dx, dy, name in candidates:
            drill_hits = 0
            resid_sum = 0.0
            if b_grid and sample_a:
                for ah in sample_a:
                    tx = float(ah.x_mm) - dx
                    ty = float(ah.y_mm) - dy
                    ix = int(math.floor(tx / cell_mm))
                    iy = int(math.floor(ty / cell_mm))
                    min_d = drill_tol + 1e-9
                    for ox in (-1, 0, 1):
                        for oy in (-1, 0, 1):
                            for bx, by in b_grid.get((ix + ox, iy + oy), ()):
                                d = math.hypot(tx - bx, ty - by)
                                if d < min_d:
                                    min_d = d
                    if min_d <= drill_tol:
                        drill_hits += 1
                        resid_sum += min_d

            cpl_hits = 0
            for d_name in common_des:
                bc, ac = b_cpl[d_name], a_cpl[d_name]
                dist = math.hypot((ac["x_mm"] - dx) - bc["x_mm"], (ac["y_mm"] - dy) - bc["y_mm"])
                if dist <= cpl_tol:
                    cpl_hits += 1
                    resid_sum += dist

            total_hits = drill_hits + cpl_hits
            score = drill_hits + 2 * cpl_hits
            if total_hits > 0:
                avg_resid = resid_sum / total_hits
                key = (score, -round(avg_resid, 6), 1 if name == "zero_origin" else 0)
                if key > best_key:
                    best_key = key
                    best_res = (dx, dy, name)
        if best_res is not None:
            return best_res

    if b_bbox is not None and a_bbox is not None:
        bcx = (b_bbox[0] + b_bbox[2]) * 0.5
        bcy = (b_bbox[1] + b_bbox[3]) * 0.5
        acx = (a_bbox[0] + a_bbox[2]) * 0.5
        acy = (a_bbox[1] + a_bbox[3]) * 0.5
        return (acx - bcx, acy - bcy, "outline_center")
    return (0.0, 0.0, "zero_origin")


def _diff_drills(
    before_holes: list[DrillHole],
    after_holes: list[DrillHole],
    dx_after_to_before: float,
    dy_after_to_before: float,
    tol_mm: float = 0.10,
) -> dict[str, Any]:
    cell_mm = 0.5
    after_pts: list[tuple[float, float, float, bool, float]] = [
        (
            float(h.x_mm) - dx_after_to_before,
            float(h.y_mm) - dy_after_to_before,
            float(h.diameter_mm),
            bool(h.is_slot),
            float(h.slot_length_mm or 0.0),
        )
        for h in after_holes
    ]
    after_grid: dict[tuple[int, int], list[int]] = {}
    for j, (ax, ay, _ad, _aslot, _alen) in enumerate(after_pts):
        key = (int(math.floor(ax / cell_mm)), int(math.floor(ay / cell_mm)))
        after_grid.setdefault(key, []).append(j)

    used_after: set[int] = set()
    resized: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    slot_changed_count = 0

    for bh in before_holes:
        bx, by, bd = float(bh.x_mm), float(bh.y_mm), float(bh.diameter_mm)
        b_is_slot = bool(bh.is_slot)
        b_slot_len = float(bh.slot_length_mm or 0.0)
        ix = int(math.floor(bx / cell_mm))
        iy = int(math.floor(by / cell_mm))
        best_idx = -1
        best_dist = tol_mm + 1e-9
        for ox in (-1, 0, 1):
            for oy in (-1, 0, 1):
                for j in after_grid.get((ix + ox, iy + oy), ()):
                    if j in used_after:
                        continue
                    ax, ay, _ad, _aslot, _alen = after_pts[j]
                    d = math.hypot(ax - bx, ay - by)
                    if d < best_dist:
                        best_dist = d
                        best_idx = j
        if best_idx >= 0:
            used_after.add(best_idx)
            _ax, _ay, ad, a_is_slot, a_slot_len = after_pts[best_idx]
            slot_mutated = (b_is_slot != a_is_slot) or (
                b_is_slot and a_is_slot and abs(a_slot_len - b_slot_len) > 0.05
            )
            if slot_mutated:
                slot_changed_count += 1
            if abs(ad - bd) > 0.02 or slot_mutated:
                resized.append(
                    {
                        "x_mm": round(bx, 3),
                        "y_mm": round(by, 3),
                        "before_mm": round(bd, 3),
                        "after_mm": round(ad, 3),
                        "is_slot_before": b_is_slot,
                        "is_slot_after": a_is_slot,
                        "before_slot_mm": round(b_slot_len, 3),
                        "after_slot_mm": round(a_slot_len, 3),
                    }
                )
        else:
            if b_is_slot:
                slot_changed_count += 1
            removed.append(
                {
                    "x_mm": round(bx, 3),
                    "y_mm": round(by, 3),
                    "diameter_mm": round(bd, 3),
                    "is_slot": b_is_slot,
                    "slot_length_mm": round(b_slot_len, 3),
                }
            )

    added: list[dict[str, Any]] = []
    for j, (ax, ay, ad, a_is_slot, a_slot_len) in enumerate(after_pts):
        if j in used_after:
            continue
        if a_is_slot:
            slot_changed_count += 1
        added.append(
            {
                "x_mm": round(ax, 3),
                "y_mm": round(ay, 3),
                "diameter_mm": round(ad, 3),
                "is_slot": a_is_slot,
                "slot_length_mm": round(a_slot_len, 3),
            }
        )

    return {
        "before_count": len(before_holes),
        "after_count": len(after_holes),
        "added_count": len(added),
        "removed_count": len(removed),
        "resized_count": len(resized),
        "slot_changed_count": slot_changed_count,
        "added_sample": added[:20],
        "removed_sample": removed[:20],
        "resized_sample": resized[:20],
    }


def _render_diff_png_bytes(
    before_mask: np.ndarray,
    after_mask: np.ndarray,
) -> tuple[bytes, dict[str, int]]:
    # Flip Y-up raster vertically to match EasyEDA Pro / report.html top-down orientation
    b_on = before_mask[::-1, :] > 0
    a_on = after_mask[::-1, :] > 0
    unchanged = b_on & a_on
    removed = b_on & (~a_on)
    added = a_on & (~b_on)

    h, w = before_mask.shape[:2]
    rgb = np.empty((h, w, 3), dtype=np.uint8)
    rgb[:, :] = _BG_RGB
    rgb[unchanged] = _UNCHANGED_RGB
    rgb[removed] = _REMOVED_RGB
    rgb[added] = _ADDED_RGB

    buf = io.BytesIO()
    Image.fromarray(rgb, mode="RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue(), {
        "unchanged_px": int(np.count_nonzero(unchanged)),
        "removed_px": int(np.count_nonzero(removed)),
        "added_px": int(np.count_nonzero(added)),
    }


def _render_single_layer_png_bytes(
    mask: np.ndarray,
    fg_rgb: tuple[int, int, int],
) -> bytes:
    """Render a compact 2-color palette PNG (flipped Y-up -> top-down) for Swipe/Blink views."""
    on = mask[::-1, :] > 0
    idx_img = np.where(on, np.uint8(1), np.uint8(0))
    pal_im = Image.fromarray(idx_img, mode="P")
    palette = [0] * 768
    palette[0:3] = list(_BG_RGB)
    palette[3:6] = list(fg_rgb)
    pal_im.putpalette(palette)
    buf = io.BytesIO()
    pal_im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _build_diff_markdown(result: dict[str, Any]) -> str:
    eco = result["eco"]
    bom_d = eco["bom"]
    cpl_d = eco["cpl"]
    drl_d = eco["drills"]
    bsz = eco["board_size"]
    risks = result["risk_flags"]
    waived = list(result.get("waived_risk_flags") or [])

    lines = [
        f"# 制造包版本 Diff & ECO 审查报告（`v{__version__}`）",
        "",
        f"- **旧版**：`{result['before_package']}`（SHA-256 `{result['before_sha256'][:12]}...`）",
        f"- **新版**：`{result['after_package']}`（SHA-256 `{result['after_sha256'][:12]}...`）",
        f"- **只读完整性**：`inputs_unchanged={result['inputs_unchanged']}` · 对齐策略 `{result.get('alignment_method', 'outline_center')}` · 耗时 `{result['runtime_ms']} ms`",
        f"- **板框变化**：`{bsz['before_mm']}` → `{bsz['after_mm']}`（ΔW `{bsz['delta_width_mm']}` mm, ΔH `{bsz['delta_height_mm']}` mm）",
        f"- **铜层变化**：新增 `{eco['layers']['added_layers']}` / 移除 `{eco['layers']['removed_layers']}`",
        "",
        "## 1. 风险标签（Risk Flags）",
        "",
    ]
    if risks:
        for r in risks:
            lines.append(f"- **[{r['severity'].upper()}] `{r['code']}`**：{r['detail']}")
    else:
        lines.append("- 无未豁免的高风险变更。")
    if waived:
        lines.extend(["", "### 已豁免告警（审计留痕 / Waived Risks）", ""])
        for w in waived:
            lines.append(f"- ~~**[{w['severity'].upper()}] `{w['code']}`**~~（已按 `--ignore-risk` 豁免留痕）：{w['detail']}")

    lines.extend(
        [
            "",
            "## 2. 1-Bit 铜皮像素级差异",
            "",
            "| 铜层 | 增铜 (mm²) | 删铜 (mm²) | 保留铜 (mm²) | 变更率 | 差异图 |",
            "| :--- | :---: | :---: | :---: | :---: | :--- |",
        ]
    )
    for ld in result["layer_diffs"]:
        lines.append(
            f"| `{ld['layer']}` | {ld['added_area_mm2']:.3f} | {ld['removed_area_mm2']:.3f} | "
            f"{ld['unchanged_area_mm2']:.3f} | {ld['changed_ratio'] * 100:.2f}% | `{ld['image_file']}` |"
        )

    lines.extend(
        [
            "",
            "## 3. 结构化 ECO 汇总",
            "",
            f"- **BOM**：新增 `{len(bom_d['added'])}` · 删除 `{len(bom_d['removed'])}` · 属性变更 `{len(bom_d['changed'])}`",
            f"- **CPL**：新增 `{len(cpl_d['added'])}` · 删除 `{len(cpl_d['removed'])}` · 移位 `{len(cpl_d['moved'])}` · 旋转 `{len(cpl_d['rotated'])}` · 翻面 `{len(cpl_d['side_flipped'])}`",
            f"- **PTH 钻孔**：+{drl_d['pth']['added_count']} / -{drl_d['pth']['removed_count']} / 改径 {drl_d['pth']['resized_count']} / 槽孔变更 {drl_d['pth'].get('slot_changed_count', 0)}",
            f"- **NPTH 钻孔**：+{drl_d['npth']['added_count']} / -{drl_d['npth']['removed_count']} / 改径 {drl_d['npth']['resized_count']} / 槽孔变更 {drl_d['npth'].get('slot_changed_count', 0)}",
        ]
    )
    return "\n".join(lines) + "\n"


def _write_diff_html(
    out_path: Path,
    result: dict[str, Any],
    png_data_uris: dict[str, str],
    before_data_uris: dict[str, str] | None = None,
    after_data_uris: dict[str, str] | None = None,
) -> None:
    safe_json = (
        json.dumps(
            {
                "layer_diffs": result["layer_diffs"],
                "uris": png_data_uris,
                "before_uris": before_data_uris or {},
                "after_uris": after_data_uris or {},
            },
            ensure_ascii=False,
        )
        .replace("</", "<\\/")
    )
    active_risks_html = "".join(
        f'<div class="risk risk-{html.escape(r["severity"])}">'
        f'<strong>[{html.escape(r["severity"].upper())}] {html.escape(r["code"])}</strong> '
        f'<span>{html.escape(r["detail"])}</span></div>'
        for r in result["risk_flags"]
    )
    waived_risks_html = "".join(
        f'<div class="risk risk-waived">'
        f'<strong>[WAIVED · {html.escape(r["code"])}]</strong> '
        f'<span>{html.escape(r["detail"])}</span></div>'
        for r in (result.get("waived_risk_flags") or [])
    )
    risks_html = (
        (active_risks_html or '<div class="risk risk-ok">✓ 未检出未豁免的高风险版本变更。</div>')
        + waived_risks_html
    )
    tabs_html = "".join(
        f'<button class="tab-btn{" active" if i == 0 else ""}" type="button" data-layer="{html.escape(ld["layer"])}">'
        f'{html.escape(ld["layer"].upper())} ({ld["changed_ratio"] * 100:.2f}%)</button>'
        for i, ld in enumerate(result["layer_diffs"])
    )
    layer_rows = "".join(
        f'<tr><td><code>{html.escape(ld["layer"])}</code></td>'
        f'<td style="color:#34d399;">+{ld["added_area_mm2"]:.3f}</td>'
        f'<td style="color:#f87171;">-{ld["removed_area_mm2"]:.3f}</td>'
        f'<td>{ld["unchanged_area_mm2"]:.3f}</td>'
        f'<td>{ld["changed_ratio"] * 100:.2f}%</td></tr>'
        for ld in result["layer_diffs"]
    )
    bom_d = result["eco"]["bom"]
    cpl_d = result["eco"]["cpl"]
    drl_d = result["eco"]["drills"]
    first_layer = result["layer_diffs"][0]["layer"] if result["layer_diffs"] else ""
    first_uri = png_data_uris.get(first_layer, "")

    eco_rows: list[str] = []
    _cap = 20

    def _append_trunc_note(cat_label: str, total: int) -> None:
        if total > _cap:
            eco_rows.append(
                f'<tr><td colspan="3" style="color:#94a3b8;">…… {html.escape(cat_label)} 另有 {total - _cap} 项未展开（完整清单见 fab_diff.json）</td></tr>'
            )

    for item in bom_d["added"][:_cap]:
        eco_rows.append(f'<tr><td>BOM 新增</td><td><code>{html.escape(item["designator"])}</code></td><td>{html.escape(item["value"])} {html.escape(item["footprint"])} {html.escape(item["lcsc_code"])}</td></tr>')
    _append_trunc_note("BOM 新增", len(bom_d["added"]))
    for item in bom_d["removed"][:_cap]:
        eco_rows.append(f'<tr><td style="color:#f87171;">BOM 删除</td><td><code>{html.escape(item["designator"])}</code></td><td>{html.escape(item["value"])} {html.escape(item["footprint"])}</td></tr>')
    _append_trunc_note("BOM 删除", len(bom_d["removed"]))
    for item in bom_d["changed"][:_cap]:
        eco_rows.append(f'<tr><td style="color:#fbbf24;">BOM 变更</td><td><code>{html.escape(item["designator"])}</code></td><td>{html.escape("; ".join(item["diffs"]))}</td></tr>')
    _append_trunc_note("BOM 变更", len(bom_d["changed"]))
    for item in cpl_d["added"][:_cap]:
        eco_rows.append(f'<tr><td style="color:#34d399;">CPL 新增</td><td><code>{html.escape(item["designator"])}</code></td><td>{html.escape(str(item.get("side") or ""))} ({item.get("x_mm", 0):.2f}, {item.get("y_mm", 0):.2f})</td></tr>')
    _append_trunc_note("CPL 新增", len(cpl_d["added"]))
    for item in cpl_d["removed"][:_cap]:
        eco_rows.append(f'<tr><td style="color:#f87171;">CPL 删除</td><td><code>{html.escape(item["designator"])}</code></td><td>{html.escape(str(item.get("side") or ""))} ({item.get("x_mm", 0):.2f}, {item.get("y_mm", 0):.2f})</td></tr>')
    _append_trunc_note("CPL 删除", len(cpl_d["removed"]))
    for item in cpl_d["side_flipped"][:_cap]:
        eco_rows.append(f'<tr><td style="color:#f87171;">CPL 翻面</td><td><code>{html.escape(item["designator"])}</code></td><td>{html.escape(item["before"])} → {html.escape(item["after"])}</td></tr>')
    _append_trunc_note("CPL 翻面", len(cpl_d["side_flipped"]))
    for item in cpl_d["rotated"][:_cap]:
        eco_rows.append(f'<tr><td style="color:#fbbf24;">CPL 旋转</td><td><code>{html.escape(item["designator"])}</code></td><td>{item["before"]}° → {item["after"]}° (Δ{item["delta_deg"]}°)</td></tr>')
    _append_trunc_note("CPL 旋转", len(cpl_d["rotated"]))
    for item in cpl_d["moved"][:_cap]:
        eco_rows.append(f'<tr><td>CPL 移位</td><td><code>{html.escape(item["designator"])}</code></td><td>Δ{item["delta_mm"]} mm</td></tr>')
    _append_trunc_note("CPL 移位", len(cpl_d["moved"]))
    for drl_label, drl_key in (("PTH 钻孔", "pth"), ("NPTH 钻孔", "npth")):
        dd = drl_d.get(drl_key) or {}
        if any(int(dd.get(k) or 0) > 0 for k in ("added_count", "removed_count", "resized_count", "slot_changed_count")):
            eco_rows.append(
                f'<tr><td style="color:#38bdf8;">{drl_label}</td><td><code>{int(dd.get("before_count") or 0)}→{int(dd.get("after_count") or 0)}</code></td>'
                f'<td>+{int(dd.get("added_count") or 0)} / -{int(dd.get("removed_count") or 0)} / 改径 {int(dd.get("resized_count") or 0)} / 槽孔 {int(dd.get("slot_changed_count") or 0)}</td></tr>'
            )
    eco_rows_html = "".join(eco_rows) or '<tr><td colspan="3" style="color:#94a3b8;">BOM / CPL / 钻孔无结构化变更。</td></tr>'

    page = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>jlc-fab-verify — 版本像素铜皮 Diff &amp; ECO 报告</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin:0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif; background:#0b1220; color:#e2e8f0; }}
  .top {{ padding:14px 18px; border-bottom:1px solid #26354d; background:#0f172a; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; }}
  h1 {{ margin:0; font-size:17px; }}
  .meta {{ font-size:12px; color:#94a3b8; }}
  .wrap {{ padding:14px 18px; display:flex; flex-direction:column; gap:12px; max-width:1440px; margin:0 auto; }}
  .card {{ background:#11192d; border:1px solid #26354d; border-radius:10px; padding:12px 14px; }}
  .risk-list {{ display:flex; flex-wrap:wrap; gap:8px; }}
  .risk {{ font-size:12px; padding:6px 10px; border-radius:8px; border:1px solid #475569; background:#1e293b; }}
  .risk-warn {{ border-color:#d97706; background:rgba(245,158,11,0.12); color:#fde68a; }}
  .risk-error, .risk-fatal {{ border-color:#ef4444; background:rgba(239,68,68,0.14); color:#fecaca; }}
  .risk-ok {{ border-color:#10b981; background:rgba(16,185,129,0.12); color:#a7f3d0; }}
  .risk-waived {{ border-style:dashed; border-color:#64748b; background:rgba(100,116,139,0.12); color:#cbd5e1; opacity:0.85; }}
  .risk-waived strong {{ text-decoration:line-through; color:#94a3b8; }}
  .tabs {{ display:flex; flex-wrap:wrap; gap:6px; margin-bottom:10px; align-items:center; }}
  .tab-btn {{ padding:6px 12px; border-radius:6px; border:1px solid #334155; background:#0f172a; color:#cbd5e1; cursor:pointer; font-size:12px; }}
  .tab-btn.active {{ background:#0284c7; border-color:#38bdf8; color:#fff; }}
  .mode-group {{ display:inline-flex; gap:4px; margin-left:6px; padding:2px; border-radius:7px; background:#0a1020; border:1px solid #26354d; }}
  .mode-btn {{ padding:4px 10px; border-radius:5px; border:0; background:transparent; color:#94a3b8; cursor:pointer; font-size:11.5px; }}
  .mode-btn.active {{ background:#0ea5e9; color:#fff; font-weight:600; }}
  .sub-bar {{ display:none; align-items:center; gap:10px; margin-bottom:8px; padding:6px 10px; border-radius:7px; background:#0d1527; border:1px solid #26354d; font-size:12px; color:#cbd5e1; flex-wrap:wrap; }}
  .sub-bar.visible {{ display:flex; }}
  .sub-bar input[type="range"] {{ flex:1; min-width:160px; accent-color:#38bdf8; }}
  .legend {{ margin-left:auto; display:flex; gap:12px; font-size:12px; color:#cbd5e1; }}
  .dot {{ display:inline-block; width:10px; height:10px; border-radius:2px; margin-right:4px; vertical-align:middle; }}
  .diff-stage {{ background:#080e1a; border:1px solid #26354d; border-radius:8px; height:560px; overflow:hidden; position:relative; cursor:grab; user-select:none; display:flex; align-items:center; justify-content:center; }}
  .diff-stage.dragging {{ cursor:grabbing; }}
  .diff-viewport {{ position:relative; display:inline-flex; align-items:center; justify-content:center; max-width:100%; max-height:100%; transform-origin:center center; pointer-events:none; }}
  .diff-viewport img {{ display:block; max-width:100%; max-height:548px; image-rendering:pixelated; pointer-events:none; }}
  .diff-viewport img.overlay-layer {{ position:absolute; inset:0; width:100%; height:100%; object-fit:contain; }}
  .diff-viewport img.hidden {{ display:none; }}
  .swipe-divider {{ position:absolute; top:0; bottom:0; width:2px; background:#38bdf8; box-shadow:0 0 8px rgba(56,189,248,0.85); pointer-events:none; display:none; z-index:4; transform:translateX(-50%) scaleX(var(--inv-scale, 1)); }}
  .swipe-divider.visible {{ display:block; }}
  .diff-empty {{ color:#94a3b8; font-size:13px; padding:24px; text-align:center; }}
  .zoom-controls {{ display:flex; align-items:center; gap:6px; margin-left:8px; }}
  .zoom-pct {{ font-size:11px; color:#7dd3fc; min-width:44px; text-align:center; font-family:monospace; }}
  table {{ width:100%; border-collapse:collapse; font-size:12px; }}
  th, td {{ padding:7px 9px; border-bottom:1px solid #24324a; text-align:left; }}
  th {{ color:#94a3b8; background:#0f172a; }}
  .grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; }}
  @media (max-width:900px) {{ .grid2 {{ grid-template-columns:1fr; }} }}
</style>
</head>
<body>
  <div class="top">
    <div>
      <h1>jlc-fab-verify — 版本像素铜皮 Diff &amp; 结构化 ECO 审查</h1>
      <div class="meta">旧版：{html.escape(Path(result['before_package']).name)} → 新版：{html.escape(Path(result['after_package']).name)} · 对齐 {html.escape(str(result.get('alignment_method', 'outline_center')))} · 耗时 {result['runtime_ms']} ms · 只读 SHA-256 未变={result['inputs_unchanged']}</div>
    </div>
    <div class="meta">v{html.escape(__version__)} · Zero-CDN Offline Report</div>
  </div>
  <div class="wrap">
    <div class="card">
      <div class="risk-list">{risks_html}</div>
    </div>
    <div class="card">
      <div class="tabs">
        {tabs_html}
        <div class="mode-group" role="group" aria-label="Diff View Mode">
          <button class="mode-btn active" type="button" data-mode="overlay" id="mode-overlay">叠加 Diff</button>
          <button class="mode-btn" type="button" data-mode="swipe" id="mode-swipe">卷帘 Swipe</button>
          <button class="mode-btn" type="button" data-mode="blink" id="mode-blink">闪烁 Blink</button>
        </div>
        <div class="zoom-controls">
          <button class="tab-btn" type="button" id="diff-zoom-out" title="缩小">缩小 -</button>
          <span class="zoom-pct" id="diff-zoom-pct">100%</span>
          <button class="tab-btn" type="button" id="diff-zoom-in" title="放大">放大 +</button>
          <button class="tab-btn" type="button" id="diff-zoom-reset" title="重置视图">重置视图</button>
        </div>
        <div class="legend" id="diff-legend">
          <span><i class="dot" style="background:#10b981;"></i>新增铜皮 (Added)</span>
          <span><i class="dot" style="background:#ef4444;"></i>删除铜皮 (Removed)</span>
          <span><i class="dot" style="background:#64748b;"></i>未变铜皮 (Unchanged)</span>
        </div>
      </div>
      <div class="sub-bar" id="swipe-bar">
        <span><i class="dot" style="background:#f59e0b;"></i>左：旧版 Before</span>
        <input type="range" id="swipe-range" min="0" max="100" value="50" />
        <span><i class="dot" style="background:#10b981;"></i>右：新版 After</span>
        <span id="swipe-pct" style="font-family:monospace;color:#7dd3fc;">50%</span>
      </div>
      <div class="sub-bar" id="blink-bar">
        <button class="tab-btn" type="button" id="blink-toggle">暂停闪烁</button>
        <button class="tab-btn" type="button" id="blink-step">手动切换</button>
        <span id="blink-state" style="font-weight:700;color:#fde68a;">当前帧：旧版 Before（琥珀色）</span>
      </div>
      <div class="diff-stage" id="diff-stage">
        {f'<div class="diff-viewport" id="diff-viewport"><img id="diff-img" alt="Copper Diff Overlay" src="{first_uri}"/><img id="diff-before-img" class="overlay-layer hidden" alt="Before Copper"/><img id="diff-after-img" class="overlay-layer hidden" alt="After Copper"/><div class="swipe-divider" id="swipe-divider"></div></div>' if first_uri else '<div id="diff-empty" class="diff-empty">未解析到可渲染的铜层 Gerber 文件（请检查输入包是否包含铜层）。</div>'}
      </div>
      <div id="diff-meta" class="meta" style="margin-top:8px;"></div>
    </div>
    <div class="grid2">
      <div class="card">
        <h3 style="margin:0 0 8px;font-size:14px;">逐层铜皮差异面积 (mm²)</h3>
        <table><thead><tr><th>铜层</th><th>增铜</th><th>删铜</th><th>未变</th><th>变更率</th></tr></thead><tbody>{layer_rows}</tbody></table>
        <p class="meta" style="margin-top:8px;">PTH 钻孔：+{drl_d['pth']['added_count']} / -{drl_d['pth']['removed_count']} / 改径 {drl_d['pth']['resized_count']} / 槽孔 {drl_d['pth'].get('slot_changed_count', 0)} · NPTH：+{drl_d['npth']['added_count']} / -{drl_d['npth']['removed_count']} / 改径 {drl_d['npth']['resized_count']} / 槽孔 {drl_d['npth'].get('slot_changed_count', 0)}</p>
      </div>
      <div class="card">
        <h3 style="margin:0 0 8px;font-size:14px;">BOM / CPL 结构化 ECO 明细</h3>
        <table><thead><tr><th>类型</th><th>位号</th><th>变更详情</th></tr></thead><tbody>{eco_rows_html}</tbody></table>
      </div>
    </div>
  </div>
  <script>
  (function() {{
    const DATA = {safe_json};
    const stageEl = document.getElementById("diff-stage");
    const viewportEl = document.getElementById("diff-viewport");
    const imgEl = document.getElementById("diff-img");
    const beforeImgEl = document.getElementById("diff-before-img");
    const afterImgEl = document.getElementById("diff-after-img");
    const dividerEl = document.getElementById("swipe-divider");
    const swipeBarEl = document.getElementById("swipe-bar");
    const swipeRangeEl = document.getElementById("swipe-range");
    const swipePctEl = document.getElementById("swipe-pct");
    const blinkBarEl = document.getElementById("blink-bar");
    const blinkToggleBtn = document.getElementById("blink-toggle");
    const blinkStepBtn = document.getElementById("blink-step");
    const blinkStateEl = document.getElementById("blink-state");
    const metaEl = document.getElementById("diff-meta");
    const zoomPctEl = document.getElementById("diff-zoom-pct");
    let zScale = 1.0;
    let tx = 0.0;
    let ty = 0.0;
    let dragging = false;
    let lastX = 0;
    let lastY = 0;
    let viewMode = "overlay";
    let swipePct = 50;
    let blinkShowingAfter = false;
    let blinkRunning = true;
    let blinkTimer = null;

    function applyTransform() {{
      if (viewportEl) {{
        viewportEl.style.transform = "translate(" + tx.toFixed(1) + "px, " + ty.toFixed(1) + "px) scale(" + zScale.toFixed(3) + ")";
        viewportEl.style.setProperty("--inv-scale", (1.0 / Math.max(zScale, 0.05)).toFixed(4));
      }}
      if (zoomPctEl) zoomPctEl.textContent = Math.round(zScale * 100) + "%";
    }}

    function resetView() {{
      zScale = 1.0;
      tx = 0.0;
      ty = 0.0;
      applyTransform();
    }}

    function clampScale(val) {{
      return Math.max(0.5, Math.min(20.0, val));
    }}

    function applySwipeClip() {{
      if (beforeImgEl) beforeImgEl.style.clipPath = "inset(0 " + (100 - swipePct) + "% 0 0)";
      if (afterImgEl) afterImgEl.style.clipPath = "inset(0 0 0 " + swipePct + "%)";
      if (dividerEl) dividerEl.style.left = swipePct + "%";
      if (swipePctEl) swipePctEl.textContent = swipePct + "%";
    }}

    function applyBlinkFrame() {{
      if (!beforeImgEl || !afterImgEl) return;
      beforeImgEl.style.clipPath = "none";
      afterImgEl.style.clipPath = "none";
      beforeImgEl.classList.toggle("hidden", blinkShowingAfter);
      afterImgEl.classList.toggle("hidden", !blinkShowingAfter);
      if (blinkStateEl) {{
        blinkStateEl.textContent = blinkShowingAfter
          ? "当前帧：新版 After（翠绿色）"
          : "当前帧：旧版 Before（琥珀色）";
        blinkStateEl.style.color = blinkShowingAfter ? "#6ee7b7" : "#fde68a";
      }}
    }}

    function stopBlinkTimer() {{
      if (blinkTimer !== null) {{
        clearInterval(blinkTimer);
        blinkTimer = null;
      }}
    }}

    function startBlinkTimer() {{
      stopBlinkTimer();
      if (viewMode !== "blink" || !blinkRunning) return;
      blinkTimer = setInterval(() => {{
        blinkShowingAfter = !blinkShowingAfter;
        applyBlinkFrame();
      }}, 600);
    }}

    function renderLegendForMode(mode) {{
      const legendEl = document.getElementById("diff-legend");
      if (!legendEl) return;
      legendEl.textContent = "";
      const items = mode === "overlay"
        ? [
            ["#10b981", "新增铜皮 (Added)"],
            ["#ef4444", "删除铜皮 (Removed)"],
            ["#64748b", "未变铜皮 (Unchanged)"],
          ]
        : [
            ["#f59e0b", "旧版 Before（琥珀）"],
            ["#10b981", "新版 After（翠绿）"],
          ];
      items.forEach(([color, label]) => {{
        const sp = document.createElement("span");
        const dot = document.createElement("i");
        dot.className = "dot";
        dot.style.background = color;
        sp.appendChild(dot);
        sp.appendChild(document.createTextNode(label));
        legendEl.appendChild(sp);
      }});
    }}

    function setViewMode(mode) {{
      viewMode = mode;
      stopBlinkTimer();
      const hasLayers = Boolean(DATA.layer_diffs && DATA.layer_diffs.length > 0 && imgEl && beforeImgEl && afterImgEl);
      document.querySelectorAll(".mode-btn[data-mode]").forEach((b) => {{
        b.classList.toggle("active", b.getAttribute("data-mode") === mode);
      }});
      renderLegendForMode(mode);
      if (swipeBarEl) swipeBarEl.classList.toggle("visible", hasLayers && mode === "swipe");
      if (blinkBarEl) blinkBarEl.classList.toggle("visible", hasLayers && mode === "blink");
      if (dividerEl) dividerEl.classList.toggle("visible", hasLayers && mode === "swipe");
      if (hasLayers) {{
        if (mode === "overlay") {{
          imgEl.style.visibility = "visible";
          beforeImgEl.classList.add("hidden");
          afterImgEl.classList.add("hidden");
        }} else if (mode === "swipe") {{
          imgEl.style.visibility = "hidden";
          beforeImgEl.classList.remove("hidden");
          afterImgEl.classList.remove("hidden");
          applySwipeClip();
        }} else if (mode === "blink") {{
          imgEl.style.visibility = "hidden";
          applyBlinkFrame();
          startBlinkTimer();
        }}
      }}
    }}

    function showLayer(name) {{
      const ld = (DATA.layer_diffs || []).find((x) => x.layer === name);
      if (imgEl && DATA.uris && DATA.uris[name]) imgEl.src = DATA.uris[name];
      if (beforeImgEl && DATA.before_uris && DATA.before_uris[name]) beforeImgEl.src = DATA.before_uris[name];
      if (afterImgEl && DATA.after_uris && DATA.after_uris[name]) afterImgEl.src = DATA.after_uris[name];
      if (metaEl && ld) {{
        metaEl.textContent = "Layer " + ld.layer.toUpperCase() +
          " | +" + ld.added_area_mm2.toFixed(3) + " mm² added | -" +
          ld.removed_area_mm2.toFixed(3) + " mm² removed | " +
          (ld.changed_ratio * 100).toFixed(2) + "% changed (" +
          ld.width_px + "×" + ld.height_px + " px @ " + ld.um_per_px.toFixed(1) + " µm/px)";
      }}
      document.querySelectorAll(".tab-btn[data-layer]").forEach((b) => {{
        b.classList.toggle("active", b.getAttribute("data-layer") === name);
      }});
      resetView();
      setViewMode(viewMode);
    }}

    document.querySelectorAll(".mode-btn[data-mode]").forEach((b) => {{
      b.addEventListener("click", () => setViewMode(b.getAttribute("data-mode") || "overlay"));
    }});
    if (swipeRangeEl) {{
      swipeRangeEl.addEventListener("input", () => {{
        swipePct = Math.max(0, Math.min(100, Number(swipeRangeEl.value || 50)));
        applySwipeClip();
      }});
    }}
    if (blinkToggleBtn) {{
      blinkToggleBtn.addEventListener("click", () => {{
        blinkRunning = !blinkRunning;
        blinkToggleBtn.textContent = blinkRunning ? "暂停闪烁" : "继续闪烁";
        if (blinkRunning) startBlinkTimer();
        else stopBlinkTimer();
      }});
    }}
    if (blinkStepBtn) {{
      blinkStepBtn.addEventListener("click", () => {{
        blinkShowingAfter = !blinkShowingAfter;
        applyBlinkFrame();
      }});
    }}

    const btnIn = document.getElementById("diff-zoom-in");
    const btnOut = document.getElementById("diff-zoom-out");
    const btnReset = document.getElementById("diff-zoom-reset");
    if (btnIn) btnIn.addEventListener("click", () => {{ zScale = clampScale(zScale * 1.4); applyTransform(); }});
    if (btnOut) btnOut.addEventListener("click", () => {{ zScale = clampScale(zScale / 1.4); applyTransform(); }});
    if (btnReset) btnReset.addEventListener("click", resetView);

    if (stageEl && viewportEl) {{
      stageEl.addEventListener("wheel", (ev) => {{
        ev.preventDefault();
        const rect = stageEl.getBoundingClientRect();
        const cx = ev.clientX - (rect.left + rect.width * 0.5);
        const cy = ev.clientY - (rect.top + rect.height * 0.5);
        const prevScale = zScale;
        const factor = ev.deltaY < 0 ? 1.25 : 0.8;
        const nextScale = clampScale(prevScale * factor);
        if (nextScale !== prevScale) {{
          const ratio = nextScale / prevScale;
          tx = cx - (cx - tx) * ratio;
          ty = cy - (cy - ty) * ratio;
          zScale = nextScale;
          applyTransform();
        }}
      }}, {{ passive: false }});
      stageEl.addEventListener("mousedown", (ev) => {{
        if (ev.button !== 0) return;
        dragging = true;
        lastX = ev.clientX;
        lastY = ev.clientY;
        stageEl.classList.add("dragging");
      }});
      window.addEventListener("mousemove", (ev) => {{
        if (!dragging) return;
        tx += ev.clientX - lastX;
        ty += ev.clientY - lastY;
        lastX = ev.clientX;
        lastY = ev.clientY;
        applyTransform();
      }});
      window.addEventListener("mouseup", () => {{
        if (!dragging) return;
        dragging = false;
        stageEl.classList.remove("dragging");
      }});
      stageEl.addEventListener("dblclick", resetView);
    }}

    document.querySelectorAll(".tab-btn[data-layer]").forEach((btn) => {{
      btn.addEventListener("click", () => showLayer(btn.getAttribute("data-layer") || ""));
    }});
    if (DATA.layer_diffs && DATA.layer_diffs.length) showLayer(DATA.layer_diffs[0].layer);
    else applyTransform();
  }})();
  </script>
</body>
</html>
"""
    out_path.write_text(page, encoding="utf-8")


def diff_fabrication_packages(
    before_package: Path,
    after_package: Path,
    out_dir: Path,
    *,
    resolution_um: float = 25.0,
    ignore_risk_codes: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Compare two fabrication packages read-only with 1-bit pixel copper diff & ECO review."""
    t0 = time.perf_counter()
    before_p = Path(before_package).resolve()
    after_p = Path(after_package).resolve()
    out_p = Path(out_dir).resolve()
    assert_output_dir_isolated(out_p, [before_p, after_p])
    out_p.mkdir(parents=True, exist_ok=True)

    before_sha_pre = compute_path_sha256(before_p)
    after_sha_pre = compute_path_sha256(after_p)

    b_pkg = load_fabrication_package(before_p)
    a_pkg = load_fabrication_package(after_p)

    b_bbox = _bbox_from_pkg(b_pkg)
    a_bbox = _bbox_from_pkg(a_pkg)
    dx_after_to_before, dy_after_to_before, align_method = _estimate_best_translation(
        b_pkg, a_pkg, b_bbox, a_bbox
    )

    # ECO: layers & board size
    b_layers = sorted(b_pkg.copper_ops_by_layer.keys(), key=_layer_sort_key)
    a_layers = sorted(a_pkg.copper_ops_by_layer.keys(), key=_layer_sort_key)
    added_layers = [l for l in a_layers if l not in b_layers]
    removed_layers = [l for l in b_layers if l not in a_layers]

    b_dims = _bbox_dims(b_bbox)
    a_dims = _bbox_dims(a_bbox)
    b_fp = evaluate_jlc_free_proto(_estimate_layer_count(b_pkg), b_dims[0] if b_dims else None, b_dims[1] if b_dims else None)
    a_fp = evaluate_jlc_free_proto(_estimate_layer_count(a_pkg), a_dims[0] if a_dims else None, a_dims[1] if a_dims else None)

    # ECO: BOM
    b_bom = _bom_by_des(b_pkg.bom_rows)
    a_bom = _bom_by_des(a_pkg.bom_rows)
    bom_added = [{"designator": d, **a_bom[d]} for d in sorted(set(a_bom) - set(b_bom))]
    bom_removed = [{"designator": d, **b_bom[d]} for d in sorted(set(b_bom) - set(a_bom))]
    bom_changed: list[dict[str, Any]] = []
    for d in sorted(set(b_bom) & set(a_bom)):
        diffs = []
        for field in ("value", "footprint", "lcsc_code", "manufacturer_part"):
            if b_bom[d][field] != a_bom[d][field]:
                diffs.append(f"{field}: {b_bom[d][field]} -> {a_bom[d][field]}")
        if diffs:
            bom_changed.append({"designator": d, "diffs": diffs})

    # ECO: CPL
    b_cpl = _cpl_by_des(b_pkg.cpl_rows)
    a_cpl = _cpl_by_des(a_pkg.cpl_rows)
    cpl_added = [{"designator": d, **a_cpl[d]} for d in sorted(set(a_cpl) - set(b_cpl))]
    cpl_removed = [{"designator": d, **b_cpl[d]} for d in sorted(set(b_cpl) - set(a_cpl))]
    cpl_moved: list[dict[str, Any]] = []
    cpl_rotated: list[dict[str, Any]] = []
    cpl_flipped: list[dict[str, Any]] = []
    for d in sorted(set(b_cpl) & set(a_cpl)):
        bc, ac = b_cpl[d], a_cpl[d]
        if bc["side"] != ac["side"]:
            cpl_flipped.append({"designator": d, "before": bc["side"], "after": ac["side"]})
        ang_d = _angle_delta_deg(bc["rotation_deg"], ac["rotation_deg"])
        if ang_d > 1.0:
            cpl_rotated.append(
                {"designator": d, "before": bc["rotation_deg"], "after": ac["rotation_deg"], "delta_deg": round(ang_d, 2)}
            )
        dist = math.hypot((ac["x_mm"] - dx_after_to_before) - bc["x_mm"], (ac["y_mm"] - dy_after_to_before) - bc["y_mm"])
        if dist > 0.05:
            cpl_moved.append({"designator": d, "delta_mm": round(dist, 3)})

    # ECO: Drills
    pth_diff = _diff_drills(b_pkg.drills_pth, a_pkg.drills_pth, dx_after_to_before, dy_after_to_before)
    npth_diff = _diff_drills(b_pkg.drills_npth, a_pkg.drills_npth, dx_after_to_before, dy_after_to_before)

    # 1-bit pixel copper diff per layer
    if not math.isfinite(float(resolution_um)) or float(resolution_um) <= 0.0:
        raise FabParseError(f"Invalid resolution_um={resolution_um!r}: must be a positive finite number.")
    eff_req_um = max(5.0, min(200.0, float(resolution_um)))

    all_layers = sorted(set(b_layers) | set(a_layers), key=_layer_sort_key)
    id_align = {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0, "scale_factor": 1.0, "mirror_x": False}
    after_align = {
        "dx_mm": -dx_after_to_before,
        "dy_mm": -dy_after_to_before,
        "rotation_deg": 0.0,
        "scale_factor": 1.0,
        "mirror_x": False,
    }
    b_outline_pts, b_cutouts = _extract_stitched_outline_and_cutouts(b_pkg, id_align)
    a_outline_pts, a_cutouts = _extract_stitched_outline_and_cutouts(a_pkg, after_align)
    if a_outline_pts is None and b_outline_pts is not None:
        a_outline_pts = b_outline_pts
        a_cutouts = b_cutouts
    elif b_outline_pts is None and a_outline_pts is not None:
        b_outline_pts = a_outline_pts
        b_cutouts = a_cutouts

    layer_diffs: list[dict[str, Any]] = []
    png_data_uris: dict[str, str] = {}
    before_data_uris: dict[str, str] = {}
    after_data_uris: dict[str, str] = {}
    for layer in all_layers:
        b_ops = b_pkg.copper_ops_by_layer.get(layer) or []
        a_ops = a_pkg.copper_ops_by_layer.get(layer) or []
        l_bboxes = []
        if b_bbox is not None:
            l_bboxes.append(b_bbox)
        if a_bbox is not None:
            l_bboxes.append(
                (
                    a_bbox[0] - dx_after_to_before,
                    a_bbox[1] - dy_after_to_before,
                    a_bbox[2] - dx_after_to_before,
                    a_bbox[3] - dy_after_to_before,
                )
            )
        if layer in b_pkg.copper_bboxes_mm:
            l_bboxes.append(b_pkg.copper_bboxes_mm[layer])
        if layer in a_pkg.copper_bboxes_mm:
            ab = a_pkg.copper_bboxes_mm[layer]
            l_bboxes.append((ab[0] - dx_after_to_before, ab[1] - dy_after_to_before, ab[2] - dx_after_to_before, ab[3] - dy_after_to_before))
        if not l_bboxes:
            continue
        pad_mm = 1.0
        ox0 = min(b[0] for b in l_bboxes) - pad_mm
        oy0 = min(b[1] for b in l_bboxes) - pad_mm
        ox1 = max(b[2] for b in l_bboxes) + pad_mm
        oy1 = max(b[3] for b in l_bboxes) + pad_mm
        span_w = max(1.0, ox1 - ox0)
        span_h = max(1.0, oy1 - oy0)
        eff_um = max(eff_req_um, (max(span_w, span_h) * 1000.0) / MAX_DIFF_RASTER_PX)
        w_px = max(16, int(math.ceil((span_w * 1000.0) / eff_um)))
        h_px = max(16, int(math.ceil((span_h * 1000.0) / eff_um)))

        b_mask = _render_copper_layer_1bit(
            w_px, h_px, ox0, oy0, eff_um, b_ops, id_align,
            image_polarity=b_pkg.copper_polarity_by_layer.get(layer, "POS"),
            board_outline_mm=b_outline_pts,
            board_cutouts_mm=b_cutouts,
        )
        a_mask = _render_copper_layer_1bit(
            w_px, h_px, ox0, oy0, eff_um, a_ops, after_align,
            image_polarity=a_pkg.copper_polarity_by_layer.get(layer, "POS"),
            board_outline_mm=a_outline_pts,
            board_cutouts_mm=a_cutouts,
        )
        png_bytes, counts = _render_diff_png_bytes(b_mask, a_mask)
        img_name = f"diff_{layer}.png"
        (out_p / img_name).write_bytes(png_bytes)
        png_data_uris[layer] = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
        b_png = _render_single_layer_png_bytes(b_mask, _BEFORE_ONLY_RGB)
        a_png = _render_single_layer_png_bytes(a_mask, _AFTER_ONLY_RGB)
        before_data_uris[layer] = "data:image/png;base64," + base64.b64encode(b_png).decode("ascii")
        after_data_uris[layer] = "data:image/png;base64," + base64.b64encode(a_png).decode("ascii")

        px_area_mm2 = (eff_um / 1000.0) ** 2
        added_mm2 = counts["added_px"] * px_area_mm2
        removed_mm2 = counts["removed_px"] * px_area_mm2
        unchanged_mm2 = counts["unchanged_px"] * px_area_mm2
        union_px = counts["added_px"] + counts["removed_px"] + counts["unchanged_px"]
        changed_ratio = (counts["added_px"] + counts["removed_px"]) / union_px if union_px > 0 else 0.0

        layer_diffs.append(
            {
                "layer": layer,
                "um_per_px": round(eff_um, 2),
                "width_px": w_px,
                "height_px": h_px,
                "added_area_mm2": round(added_mm2, 4),
                "removed_area_mm2": round(removed_mm2, 4),
                "unchanged_area_mm2": round(unchanged_mm2, 4),
                "changed_ratio": round(changed_ratio, 6),
                "image_file": img_name,
            }
        )

    risk_flags: list[dict[str, str]] = []
    if not layer_diffs:
        risk_flags.append({"code": "NO_COPPER_LAYERS", "severity": "error", "detail": "旧版与新版制造包均未解析到有效铜层 Gerber 文件。"})
    if removed_layers:
        risk_flags.append({"code": "LAYER_REMOVED", "severity": "error", "detail": f"移除了铜层：{', '.join(removed_layers)}"})
    if b_fp["jlc_free_proto_eligible"] is True and a_fp["jlc_free_proto_eligible"] is False:
        risk_flags.append({"code": "FREE_PROTO_LOST", "severity": "warn", "detail": f"新版尺寸/层数超出参考免费打样范围：{a_fp['jlc_free_proto_hint_zh']}"})
    if bom_removed:
        risk_flags.append({"code": "BOM_COMPONENT_REMOVED", "severity": "warn", "detail": f"BOM 删除了 {len(bom_removed)} 颗器件（如 {', '.join(x['designator'] for x in bom_removed[:5])}）"})
    if cpl_flipped:
        risk_flags.append({"code": "CPL_SIDE_FLIPPED", "severity": "error", "detail": f"{len(cpl_flipped)} 颗器件正反面翻面（如 {', '.join(x['designator'] for x in cpl_flipped[:5])}）"})
    if cpl_rotated:
        risk_flags.append({"code": "CPL_ROTATED", "severity": "warn", "detail": f"{len(cpl_rotated)} 颗器件贴片旋转角变更（如 {', '.join(x['designator'] for x in cpl_rotated[:5])}）"})
    if pth_diff["removed_count"] > 0 or npth_diff["removed_count"] > 0:
        risk_flags.append({"code": "DRILL_REMOVED", "severity": "warn", "detail": f"删除钻孔：PTH -{pth_diff['removed_count']}，NPTH -{npth_diff['removed_count']}"})
    if pth_diff.get("slot_changed_count", 0) > 0 or npth_diff.get("slot_changed_count", 0) > 0:
        risk_flags.append(
            {
                "code": "SLOT_CHANGED",
                "severity": "warn",
                "detail": f"G85 槽孔变更：PTH {pth_diff.get('slot_changed_count', 0)} 处，NPTH {npth_diff.get('slot_changed_count', 0)} 处",
            }
        )
    if any(ld["removed_area_mm2"] >= 0.5 for ld in layer_diffs):
        big_layers = [ld["layer"] for ld in layer_diffs if ld["removed_area_mm2"] >= 0.5]
        risk_flags.append({"code": "COPPER_REMOVED_SIGNIFICANT", "severity": "warn", "detail": f"以下铜层删铜 >= 0.5 mm²：{', '.join(big_layers)}"})

    ignore_set = {str(c).strip().upper() for c in (ignore_risk_codes or ()) if str(c).strip()}
    active_risks: list[dict[str, Any]] = []
    waived_risks: list[dict[str, Any]] = []
    for rf in risk_flags:
        if str(rf.get("code") or "").strip().upper() in ignore_set:
            waived_risks.append({**rf, "waived": True})
        else:
            active_risks.append(rf)

    before_sha_post = compute_path_sha256(before_p)
    after_sha_post = compute_path_sha256(after_p)
    inputs_unchanged = (before_sha_pre == before_sha_post) and (after_sha_pre == after_sha_post)
    runtime_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    result: dict[str, Any] = {
        "schema_version": "1.0",
        "tool_version": __version__,
        "before_package": str(before_p),
        "after_package": str(after_p),
        "before_sha256": before_sha_pre,
        "after_sha256": after_sha_pre,
        "inputs_unchanged": inputs_unchanged,
        "alignment_method": align_method,
        "translation_mm": [round(dx_after_to_before, 4), round(dy_after_to_before, 4)],
        "runtime_ms": runtime_ms,
        "risk_flags": active_risks,
        "waived_risk_flags": waived_risks,
        "ignored_risk_codes": sorted(ignore_set),
        "layer_diffs": layer_diffs,
        "eco": {
            "layers": {
                "before_layers": b_layers,
                "after_layers": a_layers,
                "added_layers": added_layers,
                "removed_layers": removed_layers,
            },
            "board_size": {
                "before_mm": list(b_dims) if b_dims else None,
                "after_mm": list(a_dims) if a_dims else None,
                "delta_width_mm": round(a_dims[0] - b_dims[0], 3) if (b_dims and a_dims) else None,
                "delta_height_mm": round(a_dims[1] - b_dims[1], 3) if (b_dims and a_dims) else None,
                "before_free_proto_eligible": b_fp["jlc_free_proto_eligible"],
                "after_free_proto_eligible": a_fp["jlc_free_proto_eligible"],
            },
            "bom": {"added": bom_added, "removed": bom_removed, "changed": bom_changed},
            "cpl": {"added": cpl_added, "removed": cpl_removed, "moved": cpl_moved, "rotated": cpl_rotated, "side_flipped": cpl_flipped},
            "drills": {"pth": pth_diff, "npth": npth_diff},
        },
        "outputs": {
            "json": str(out_p / "fab_diff.json"),
            "markdown": str(out_p / "fab_diff.md"),
            "html": str(out_p / "diff_report.html"),
        },
    }

    (out_p / "fab_diff.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_p / "fab_diff.md").write_text(_build_diff_markdown(result), encoding="utf-8")
    _write_diff_html(
        out_p / "diff_report.html",
        result,
        png_data_uris,
        before_data_uris=before_data_uris,
        after_data_uris=after_data_uris,
    )
    try:
        write_evidence_manifest(
            out_p,
            tool_version=__version__,
            verdict="RISK" if active_risks else "CLEAN",
            variant="diff",
            extra_inputs={"before_sha256": before_sha_pre, "after_sha256": after_sha_pre},
        )
    except OSError:
        pass
    return result
