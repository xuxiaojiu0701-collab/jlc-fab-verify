"""Deterministic JLCPCB cost-saving tips & interactive BOM grouping helpers."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import math
import re
from typing import Any

from .aligner import transform_point

_IGNORED_VALUES = {
    "",
    "-",
    "--",
    "n/a",
    "na",
    "none",
    "null",
    "dnp",
    "nc",
    "tbd",
    "?",
    "unknown",
    "testpoint",
    "tp",
}

_LCSC_RE = re.compile(r"^C\d{4,}$", re.IGNORECASE)
_CAP_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(pf|nf|uf|µf|μf|mf|f)$", re.IGNORECASE)
_RES_SUFFIX_RE = re.compile(
    r"^(\d+(?:\.\d+)?)\s*(mΩ|mohm|mOhm|mR|m|MΩ|Mohm|MOhm|MEG|Meg|meg|M|kΩ|KΩ|kohm|Kohm|kOhm|KOhm|k|K|Ω|ohm|Ohm|OHM|r|R|GΩ|Gohm|G|g)?$"
)
_RES_INLINE_RE = re.compile(r"^(\d+)([rRkKmM])(\d+)$")
_FP_PREFIX_RE = re.compile(r"^(?:R|C|L|RES|CAP|IND)[-_]", re.IGNORECASE)
_STD_PKG_RE = re.compile(r"(?:^|[^0-9])(0201|0402|0603|0805|1206|1210|2010|2512)(?:[^0-9]|$)")
_TOL_RE = re.compile(r"\s*[±+\-]?\s*\d+(?:\.\d+)?\s*%\s*")
_VOLT_RE = re.compile(r"(?:^|[\s/_,;\-%]|(?<=[pnuµμm][fF])|(?<=[fF]))\d+(?:\.\d+)?\s*[vV](?:DC|AC)?(?![A-Za-z0-9])", re.IGNORECASE)
_DIELEC_RE = re.compile(r"(?<![A-Za-z0-9])(C0G|NP0|NPO|X7R|X5R|X6S|X7S|X8R|Y5V|Z5U)(?![A-Za-z0-9])", re.IGNORECASE)
_POWER_FRAC_RE = re.compile(r"(?:^|[\s/_,;\-%])(\d+)\s*/\s*(\d+)\s*(mW|W)(?![A-Za-z0-9])", re.IGNORECASE)
_POWER_DEC_RE = re.compile(r"(?:^|[\s/_,;\-%])(\d+(?:\.\d+)?)\s*(mW|W)(?![A-Za-z0-9])", re.IGNORECASE)


def _strip_power_ratings(text: str) -> str:
    """Strip resistor wattage ratings (e.g. 1/10W, 0.25W, /1W) without eating value digits before '/'."""
    def _repl_frac(m: re.Match[str]) -> str:
        num = int(m.group(1))
        den = int(m.group(2))
        if 0 < num < den:
            return " "
        return m.group(0)

    out = _POWER_FRAC_RE.sub(_repl_frac, text)
    out = _POWER_DEC_RE.sub(" ", out)
    return out


def _extract_power_tag(text: str) -> str:
    """Extract normalized resistor wattage tag (handling fractional <1W ratings and slash-delimited /1W)."""
    for m in _POWER_FRAC_RE.finditer(text):
        num = int(m.group(1))
        den = int(m.group(2))
        if 0 < num < den:
            val_w = float(num) / float(den)
            if str(m.group(3) or "").lower() == "mw":
                val_w *= 1e-3
            if val_w > 0:
                return f"{_format_num(val_w)}W"
    md = _POWER_DEC_RE.search(text)
    if md:
        val_w = float(md.group(1))
        if str(md.group(2) or "").lower() == "mw":
            val_w *= 1e-3
        if val_w > 0:
            return f"{_format_num(val_w)}W"
    return ""
_TOL_EXTRACT_RE = re.compile(r"[±+\-]?\s*(\d+(?:\.\d+)?)\s*%")
_VOLT_EXTRACT_RE = re.compile(r"(?:^|[\s/_,;\-%]|[pnuµμm]?[fF])(\d+(?:\.\d+)?)\s*[vV](?:DC|AC)?(?![A-Za-z0-9])", re.IGNORECASE)
_BGA_FP_RE = re.compile(r"(?:^|[^a-z0-9])(bga|wlcsp|csp|fbga|tfbga|lfbga)(?:[^a-z0-9]|$)", re.IGNORECASE)
_FIDUCIAL_RE = re.compile(r"(?:^|[^a-z])(fid|fiducial|mark|optical)(?:[^a-z0-9]|$)", re.IGNORECASE)
_POLARIZED_PREFIXES = {"U", "D", "LED", "Q", "J", "CN", "IC", "EC", "TC", "DS", "DZ"}
_PIN1_PRIORITY = (
    ("1", "Pin 1"),
    ("A1", "A1 (BGA Pin 1)"),
    ("K", "K (Cathode)"),
    ("+", "+"),
    ("C", "C (Cathode)"),
    ("A", "A (Anode)"),
)


def _segment_intersects_aabb(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    bx0: float,
    by0: float,
    bx1: float,
    by1: float,
) -> bool:
    """Exact Liang-Barsky segment-AABB intersection test."""
    dx = x1 - x0
    dy = y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - bx0), (dx, bx1 - x0), (-dy, y0 - by0), (dy, by1 - y0)):
        if p == 0.0:
            if q < 0.0:
                return False
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return False
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return False
                if r < t1:
                    t1 = r
    return t0 <= t1


def _format_num(val: float) -> str:
    txt = f"{val:.6f}".rstrip("0").rstrip(".")
    return txt or "0"


def normalize_package_key(raw_fp: str) -> str:
    """Normalize package/footprint string so SMD passives group consistently."""
    txt = str(raw_fp or "").strip().lower()
    if not txt:
        return ""
    m = _STD_PKG_RE.search(txt)
    if m:
        return m.group(1)
    txt = _FP_PREFIX_RE.sub("", txt)
    txt = re.sub(r"[\s_\-]+", "_", txt)
    return txt


def normalize_component_value(raw_val: str, designator: str = "") -> str:
    """Normalize passive values (e.g. 0.1uF == 100nF, 4k7 == 4.7k, 10kΩ == 10k)."""
    txt = str(raw_val or "").strip()
    if not txt:
        return ""
    # Remove common tolerance / trailing voltage tags for grouping passives
    des_prefix = re.match(r"^[A-Za-z]+", str(designator or "").strip())
    prefix = des_prefix.group(0).upper() if des_prefix else ""

    cleaned = txt.replace("μ", "u").replace("µ", "u").replace("Ω", "Ω").strip()
    cleaned_no_ws = re.sub(r"\s+", "", cleaned)
    if cleaned_no_ws.lower() in _IGNORED_VALUES:
        return ""

    is_cap = prefix in {"C", "EC", "TC"}
    is_res = prefix in {"R", "RN", "RP", "RV"}

    if is_cap or _CAP_RE.match(cleaned_no_ws):
        base = _DIELEC_RE.sub(" ", cleaned)
        base = _TOL_RE.sub(" ", base)
        base = _VOLT_RE.sub(" ", base)
        base = re.sub(r"[\s/_,;\-]+", "", base)
        m = _CAP_RE.match(base)
        if m:
            num = float(m.group(1))
            unit = m.group(2).lower()
            mult_pf = {"pf": 1.0, "nf": 1e3, "uf": 1e6, "mf": 1e9, "f": 1e12}.get(unit)
            if mult_pf is not None and num > 0:
                pf = num * mult_pf
                if pf >= 1e6:
                    return f"{_format_num(pf / 1e6)}uF"
                if pf >= 1e3:
                    return f"{_format_num(pf / 1e3)}nF"
                return f"{_format_num(pf)}pF"

    if is_res:
        base = _strip_power_ratings(cleaned)
        base = _TOL_RE.sub(" ", base)
        base = _VOLT_RE.sub(" ", base)
        base = re.sub(r"[\s/_,;\-]+", "", base)
        m_inline = _RES_INLINE_RE.match(base)
        if m_inline:
            whole, unit, frac = m_inline.group(1), m_inline.group(2), m_inline.group(3)
            num = float(f"{whole}.{frac}")
            ohm = num * {"r": 1.0, "R": 1.0, "k": 1e3, "K": 1e3, "m": 1e-3, "M": 1e6}[unit]
        else:
            m_suf = _RES_SUFFIX_RE.match(base)
            if m_suf:
                num = float(m_suf.group(1))
                u = m_suf.group(2) or ""
                if u in {"m", "mΩ", "mohm", "mOhm", "mR"}:
                    ohm = num * 1e-3
                elif u in {"k", "K", "kΩ", "KΩ", "kohm", "Kohm", "kOhm", "KOhm"}:
                    ohm = num * 1e3
                elif u in {"M", "MΩ", "Mohm", "MOhm", "MEG", "Meg", "meg"}:
                    ohm = num * 1e6
                elif u in {"G", "GΩ", "Gohm", "g"}:
                    ohm = num * 1e9
                else:
                    ohm = num
            else:
                ohm = -1.0
        if ohm >= 0:
            if ohm >= 1e6:
                return f"{_format_num(ohm / 1e6)}M"
            if ohm >= 1e3:
                return f"{_format_num(ohm / 1e3)}k"
            return f"{_format_num(ohm)}R"

    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _extract_passive_rating_key(raw_val: str, prefix: str) -> tuple[str, str, str, str]:
    """Extract normalized (voltage, tolerance, dielectric, power) tags so distinct ratings never merge."""
    txt = str(raw_val or "").strip().replace("μ", "u").replace("µ", "u")
    volt_tag = ""
    tol_tag = ""
    dielec_tag = ""
    power_tag = ""
    if prefix in {"C", "EC", "TC", "R", "RN", "RP", "RV"}:
        mv = _VOLT_EXTRACT_RE.search(txt)
        if mv:
            volt_tag = f"{_format_num(float(mv.group(1)))}V"
    if prefix in {"C", "EC", "TC"}:
        md = _DIELEC_RE.search(txt)
        if md:
            raw_d = md.group(1).upper()
            dielec_tag = "C0G" if raw_d in {"NP0", "NPO"} else raw_d
    if prefix in {"R", "RN", "RP", "RV"}:
        power_tag = _extract_power_tag(txt)
    mt = _TOL_EXTRACT_RE.search(txt)
    if mt:
        tol_tag = f"{_format_num(float(mt.group(1)))}%"
    return (volt_tag, tol_tag, dielec_tag, power_tag)


def _extract_bom_value_map(bom_rows: list[Any] | None) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Extract designator -> (value, footprint, lcsc_code) maps from parsed BomRow or dicts."""
    val_map: dict[str, str] = {}
    fp_map: dict[str, str] = {}
    lcsc_map: dict[str, str] = {}
    if not bom_rows:
        return val_map, fp_map, lcsc_map
    for row in bom_rows:
        if isinstance(row, dict):
            des = str(row.get("designator") or "").strip()
            raw_val = str(row.get("value") or row.get("comment") or "").strip()
            raw_fp = str(row.get("footprint") or "").strip()
            raw_lcsc = str(row.get("lcsc_code") or "").strip()
        else:
            des = str(getattr(row, "designator", "") or "").strip()
            raw_val = str(getattr(row, "value", "") or getattr(row, "comment", "") or "").strip()
            raw_fp = str(getattr(row, "footprint", "") or "").strip()
            raw_lcsc = str(getattr(row, "lcsc_code", "") or "").strip()
        if not des:
            continue
        if raw_val and des not in val_map:
            val_map[des] = raw_val
        if raw_fp and des not in fp_map:
            fp_map[des] = raw_fp
        if raw_lcsc and des not in lcsc_map:
            lcsc_map[des] = raw_lcsc
    return val_map, fp_map, lcsc_map


def _board_dims_from_truth(design_truth: dict[str, Any]) -> tuple[float, float] | None:
    outline_pts = design_truth.get("board_outline_mm") or []
    xs = [float(p[0]) for p in outline_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
    ys = [float(p[1]) for p in outline_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
    if not xs or not ys:
        return None
    return (max(xs) - min(xs), max(ys) - min(ys))


FREE_PROTO_DISCLAIMER_ZH = (
    "按本地静态参考规则（2026-12）与板框外接矩形估算；"
    "实际免费资格（领券档位/1.6mm绿油/单片不拼板/沉金面积≤20%等）以嘉立创结算页为准。"
)


def evaluate_jlc_free_proto(
    layer_count: int,
    width_mm: float | None,
    height_mm: float | None,
) -> dict[str, Any]:
    """Single source of truth for domestic JLC free-prototype board-size eligibility."""
    layers = int(layer_count or 2)
    if width_mm is None or height_mm is None or width_mm <= 0.0 or height_mm <= 0.0:
        return {
            "board_size_mm": None,
            "jlc_free_proto_eligible": None,
            "jlc_free_proto_tier": None,
            "jlc_free_proto_hint_zh": None,
            "near_miss": False,
            "free_proto_excess_mm": None,
            "sizing_basis_note_zh": FREE_PROTO_DISCLAIMER_ZH,
        }

    w = float(width_mm)
    h = float(height_mm)
    rw = round(w, 2)
    rh = round(h, 2)
    area_cm2 = (rw * rh) / 100.0
    board_size_mm = {
        "width": rw,
        "height": rh,
        "area_cm2": round(area_cm2, 2),
    }

    near_miss = False
    excess_mm: dict[str, float] | None = None
    if layers in {1, 2, 3, 4}:
        if rw < 10.0 or rh < 10.0:
            eligible: bool | None = False
            tier = "paid_under_10x10"
            hint_zh = "板框边长小于 10mm（嘉立创免费打样要求长宽均 ≥10mm）"
        elif rw <= 100.0 and rh <= 100.0:
            eligible = True
            tier = "free_1_4l_100x100"
            hint_zh = "符合 1–4L 10×10~100×100mm 免费打样参考尺寸"
        else:
            eligible = False
            tier = "paid_1_4l_over_100x100"
            hint_zh = "超出 100×100mm 免费尺寸"
            if rw <= 105.0 and rh <= 105.0 and (rw > 100.0 or rh > 100.0):
                near_miss = True
                excess_mm = {
                    "limit_mm": 100.0,
                    "dx_mm": round(max(0.0, rw - 100.0), 2),
                    "dy_mm": round(max(0.0, rh - 100.0), 2),
                }
    elif layers == 6:
        if rw < 10.0 or rh < 10.0:
            eligible = False
            tier = "paid_under_10x10"
            hint_zh = "板框边长小于 10mm（嘉立创免费打样要求长宽均 ≥10mm）"
        elif rw <= 100.0 and rh <= 100.0:
            eligible = True
            tier = "free_6l_100x100"
            hint_zh = "符合 6L 10×10~100×100mm 免费打样参考尺寸（限 1.6mm 绿油单片，沉金面积≤20%）"
        else:
            eligible = False
            tier = "paid_6l_over_100x100"
            hint_zh = "6 层板超出 100×100mm 免费尺寸"
            if rw <= 105.0 and rh <= 105.0 and (rw > 100.0 or rh > 100.0):
                near_miss = True
                excess_mm = {
                    "limit_mm": 100.0,
                    "dx_mm": round(max(0.0, rw - 100.0), 2),
                    "dy_mm": round(max(0.0, rh - 100.0), 2),
                }
    else:
        eligible = False
        tier = "paid_multilayer"
        hint_zh = f"{layers} 层工艺（通常不适用常规 1–4/6 层免费券）"

    return {
        "board_size_mm": board_size_mm,
        "jlc_free_proto_eligible": eligible,
        "jlc_free_proto_tier": tier,
        "jlc_free_proto_hint_zh": hint_zh,
        "near_miss": near_miss,
        "free_proto_excess_mm": excess_mm,
        "sizing_basis_note_zh": FREE_PROTO_DISCLAIMER_ZH,
    }


def analyze_order_cost_tips(
    design_truth: dict[str, Any],
    bom_rows: list[Any] | None = None,
    *,
    parsed_fab: Any | None = None,
    alignment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return deterministic JLCPCB pre-order cost-saving tips and duplicate-spec groups."""
    meta = design_truth.get("meta") if isinstance(design_truth.get("meta"), dict) else {}
    layer_count = int(meta.get("layer_count") or 2)
    dims = _board_dims_from_truth(design_truth)
    comps = [c for c in (design_truth.get("components") or []) if isinstance(c, dict)]
    in_bom = [c for c in comps if str(c.get("bom_status") or "") == "in_bom"]
    pads = [p for p in (design_truth.get("pads") or []) if isinstance(p, dict)]
    vias = [v for v in (design_truth.get("vias") or []) if isinstance(v, dict)]

    val_map, fp_map, lcsc_map = _extract_bom_value_map(bom_rows)
    tips: list[dict[str, str]] = []

    # 1. Free-proto size eligibility & near-miss check (single source of truth)
    free_proto = evaluate_jlc_free_proto(
        layer_count,
        dims[0] if dims is not None else None,
        dims[1] if dims is not None else None,
    )
    near_miss_free_proto = bool(free_proto["near_miss"])
    free_proto_excess_mm = free_proto["free_proto_excess_mm"]
    if dims is not None and near_miss_free_proto and isinstance(free_proto_excess_mm, dict):
        w, h = dims
        dx = float(free_proto_excess_mm["dx_mm"])
        dy = float(free_proto_excess_mm["dy_mm"])
        excess_parts = []
        if dx > 0:
            excess_parts.append(f"宽超 {dx:g}mm")
        if dy > 0:
            excess_parts.append(f"高超 {dy:g}mm")
        if excess_parts and free_proto["jlc_free_proto_tier"] == "paid_1_4l_over_100x100":
            tips.append(
                {
                    "code": "FREE_PROTO_NEAR_MISS",
                    "severity": "warn",
                    "title": "免费打样券卡线（1–4L 100×100mm）",
                    "detail": (
                        f"当前外接矩形 {w:.1f}×{h:.1f}mm（{'、'.join(excess_parts)}），"
                        "略微收窄即可享受 1–4 层免费打样参考尺寸（以结算页为准）。"
                    ),
                }
            )
        elif excess_parts and free_proto["jlc_free_proto_tier"] == "paid_6l_over_100x100":
            tips.append(
                {
                    "code": "FREE_PROTO_NEAR_MISS_6L",
                    "severity": "warn",
                    "title": "6 层免费券卡线（100×100mm）",
                    "detail": (
                        f"当前外接矩形 {w:.1f}×{h:.1f}mm（{'、'.join(excess_parts)}），"
                        "略微收窄至 ≤100×100mm 可符合 6 层免费打样参考尺寸（以结算页为准）。"
                    ),
                }
            )

    # 2. Same value + same package (+ matching rating/tolerance/dielectric/power) with multiple distinct LCSC codes
    spec_buckets: dict[tuple[str, str, str, str, str, str, str], dict[str, list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    missing_lcsc_des: list[str] = []
    for comp in in_bom:
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        lcsc = str(lcsc_map.get(des) or comp.get("lcsc_code") or "").strip().upper()
        if not lcsc:
            missing_lcsc_des.append(des)
        elif not _LCSC_RE.match(lcsc):
            continue
        raw_val = val_map.get(des) or str(comp.get("value") or "")
        raw_fp = fp_map.get(des) or str(comp.get("footprint_norm") or "")
        des_pref_m = re.match(r"^[A-Za-z]+", des)
        des_pref = des_pref_m.group(0).upper() if des_pref_m else ""
        # Group passives (R/C/L) by normalized spec + package + rating to avoid dangerous merges
        if des_pref not in {"R", "C", "L"}:
            continue
        val_norm = normalize_component_value(raw_val, des)
        pkg_norm = normalize_package_key(raw_fp)
        volt_tag, tol_tag, dielec_tag, power_tag = _extract_passive_rating_key(raw_val, des_pref)
        if not val_norm or not pkg_norm or not lcsc:
            continue
        spec_buckets[(des_pref, pkg_norm, val_norm, volt_tag, tol_tag, dielec_tag, power_tag)][lcsc].append(des)

    duplicate_spec_groups: list[dict[str, Any]] = []
    total_extra_feeders = 0
    for (des_pref, pkg_norm, val_norm, volt_tag, tol_tag, dielec_tag, power_tag), by_lcsc in sorted(spec_buckets.items()):
        if len(by_lcsc) < 2:
            continue
        extra_cnt = len(by_lcsc) - 1
        total_extra_feeders += extra_cnt
        codes_summary = [
            {"lcsc_code": code, "designators": sorted(dess), "count": len(dess)}
            for code, dess in sorted(by_lcsc.items())
        ]
        val_display = " ".join(p for p in (val_norm, volt_tag, dielec_tag, power_tag, tol_tag) if p)
        duplicate_spec_groups.append(
            {
                "prefix": des_pref,
                "package": pkg_norm,
                "value": val_display,
                "distinct_lcsc_count": len(by_lcsc),
                "extra_feeder_count": extra_cnt,
                "codes": codes_summary,
            }
        )

    if duplicate_spec_groups:
        sample = duplicate_spec_groups[0]
        sample_codes = " / ".join(c["lcsc_code"] for c in sample["codes"][:3])
        tips.append(
            {
                "code": "DUPLICATE_SPEC_MULTI_LCSC",
                "severity": "warn",
                "title": f"发现 {len(duplicate_spec_groups)} 组同值同封装多料号（可少交 {total_extra_feeders} 次换料费）",
                "detail": (
                    f"如 {sample['package']} {sample['value']} 同时使用了 {sample_codes}，"
                    "建议统一为一个基础库料号以降低 SMT 换料与编带费。"
                ),
            }
        )

    # 3. Double-sided minor-side SMT alert
    smd_comp_keys = {
        str(p.get("component_key"))
        for p in pads
        if p.get("component_key") and float(p.get("hole_diameter_mm") or 0.0) == 0.0
    }
    if pads:
        smd_top = [c for c in in_bom if str(c.get("side") or "") == "top" and str(c.get("component_key") or "") in smd_comp_keys]
        smd_bot = [c for c in in_bom if str(c.get("side") or "") == "bottom" and str(c.get("component_key") or "") in smd_comp_keys]
    else:
        smd_top = [c for c in in_bom if str(c.get("side") or "") == "top"]
        smd_bot = [c for c in in_bom if str(c.get("side") or "") == "bottom"]
    if smd_top and smd_bot and min(len(smd_top), len(smd_bot)) <= 5:
        minor_zh = "底面" if len(smd_bot) <= len(smd_top) else "顶面"
        minor_comps = smd_bot if len(smd_bot) <= len(smd_top) else smd_top
        sample_des = ", ".join(sorted(str(c.get("designator") or "") for c in minor_comps if c.get("designator"))[:4])
        tips.append(
            {
                "code": "DOUBLE_SIDE_MINOR_SMT",
                "severity": "warn",
                "title": f"双面贴片：{minor_zh}仅 {len(minor_comps)} 颗 SMD",
                "detail": f"位号（{sample_des}）若挪至另一面，可省一整面 SMT 开机与钢网费用。",
            }
        )

    # 4. Small via/drill tier surcharge warning (< 0.30mm on 1-2L or < 0.20mm on 4L+)
    hole_diams = [float(p.get("hole_diameter_mm") or 0.0) for p in pads if float(p.get("hole_diameter_mm") or 0.0) > 0.0]
    hole_diams.extend(float(v.get("hole_diameter_mm") or 0.0) for v in vias if float(v.get("hole_diameter_mm") or 0.0) > 0.0)
    if hole_diams:
        min_d = min(hole_diams)
        if layer_count <= 2 and min_d < 0.30:
            tips.append(
                {
                    "code": "SMALL_DRILL_TIER_2L",
                    "severity": "info",
                    "title": f"双层板含小孔径（最小 {min_d:.2f}mm）",
                    "detail": "嘉立创 1–2 层板 ≤0.20mm 或特定小孔可能触发工艺加价，常规过孔建议 ≥0.30mm。",
                }
            )
        elif layer_count >= 3 and min_d < 0.20:
            tips.append(
                {
                    "code": "SMALL_DRILL_TIER_ML",
                    "severity": "info",
                    "title": f"多层板含超小孔径（最小 {min_d:.2f}mm）",
                    "detail": "多层板 <0.20mm 过孔可能增加打样/批量费用，非 BGA 密集区建议 ≥0.20mm。",
                }
            )

    # 5. Neutral advisory for Via-in-SMD-pad (never a blocking finding; avoids FP on QFN/ESP32 thermal vias)
    smd_pad_boxes: list[tuple[float, float, float, float, str]] = []
    for p in pads:
        if float(p.get("hole_diameter_mm") or 0.0) > 0.0:
            continue
        px = float(p.get("x_mm") or 0.0)
        py = float(p.get("y_mm") or 0.0)
        pw = float(p.get("width_mm") or 0.0)
        ph = float(p.get("height_mm") or 0.0)
        rot = abs(float(p.get("rotation_deg") or 0.0)) % 180.0
        if 45.0 <= rot <= 135.0:
            pw, ph = ph, pw
        if pw > 0.0 and ph > 0.0:
            smd_pad_boxes.append((px - pw * 0.5, py - ph * 0.5, px + pw * 0.5, py + ph * 0.5, str(p.get("designator") or "")))
    via_in_pad_count = 0
    via_in_pad_des: set[str] = set()
    for v in vias:
        vx = float(v.get("x_mm") or 0.0)
        vy = float(v.get("y_mm") or 0.0)
        for bx0, by0, bx1, by1, pdes in smd_pad_boxes:
            if bx0 <= vx <= bx1 and by0 <= vy <= by1:
                via_in_pad_count += 1
                if pdes:
                    via_in_pad_des.add(pdes)
                break
    if via_in_pad_count > 0:
        sample_vip = ", ".join(sorted(via_in_pad_des)[:5])
        vip_ref = f"（涉及 {sample_vip}）" if sample_vip else ""
        plug_hint = (
            "嘉立创 6 层及以上免费盘中孔树脂塞孔；"
            if layer_count >= 6
            else "1–4 层盘中孔回流焊存在漏锡风险，下单若勾选树脂塞孔会产生加价，"
        )
        tips.append(
            {
                "code": "VIA_IN_SMD_PAD_ADVISORY",
                "severity": "info",
                "title": f"盘中孔工艺提示：检测到 {via_in_pad_count} 颗过孔位于 SMD 焊盘内{vip_ref}",
                "detail": f"{plug_hint}若是芯片底部散热过孔可按需保留，非散热焊盘建议将过孔移出焊盘外。",
            }
        )

    # 5b. Fine-pitch BGA/CSP free-proto risk advisory (info only; avoids false blocking)
    smd_pads_by_comp: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for p in pads:
        if float(p.get("hole_diameter_mm") or 0.0) > 0.0:
            continue
        ck = str(p.get("component_key") or "").strip()
        if not ck:
            continue
        smd_pads_by_comp[ck].append((float(p.get("x_mm") or 0.0), float(p.get("y_mm") or 0.0)))

    fine_pitch_bga_des: list[str] = []
    min_bga_pitch_mm: float | None = None
    for comp in in_bom:
        ck = str(comp.get("component_key") or "").strip()
        des = str(comp.get("designator") or "").strip()
        raw_fp = fp_map.get(des) or str(comp.get("footprint_norm") or "")
        if not ck or not raw_fp:
            continue
        if not (_BGA_FP_RE.search(raw_fp) or "bga" in raw_fp.lower() or "wlcsp" in raw_fp.lower()):
            continue
        pts = smd_pads_by_comp.get(ck) or []
        if len(pts) < 16:
            continue
        # Compute minimum center-to-center distance between distinct pads of this BGA
        pts_sorted = sorted(pts)
        comp_min = float("inf")
        n_pts = len(pts_sorted)
        for i in range(n_pts):
            xi, yi = pts_sorted[i]
            for j in range(i + 1, n_pts):
                xj, yj = pts_sorted[j]
                dx = xj - xi
                if dx >= comp_min or dx >= 0.55:
                    break
                dy = yj - yi
                if abs(dy) >= comp_min or abs(dy) >= 0.55:
                    continue
                d = (dx * dx + dy * dy) ** 0.5
                if d > 1e-4 and d < comp_min:
                    comp_min = d
        if 0.15 <= comp_min < 0.50:
            if des:
                fine_pitch_bga_des.append(des)
            if min_bga_pitch_mm is None or comp_min < min_bga_pitch_mm:
                min_bga_pitch_mm = round(comp_min, 3)

    if fine_pitch_bga_des and min_bga_pitch_mm is not None:
        sample_bga = ", ".join(sorted(fine_pitch_bga_des)[:5])
        tips.append(
            {
                "code": "FINE_PITCH_BGA_FREE_PROTO_RISK",
                "severity": "info",
                "title": f"高密度 BGA/CSP 提示：最小球距约 {min_bga_pitch_mm:.2f}mm（{sample_bga}）",
                "detail": (
                    "<0.50mm 细间距 BGA/CSP 常规扇出常需盘中孔树脂塞孔或 HDI 工艺，"
                    "可能导致常规免费打样券不可用或产生工艺加价（静态参考，以结算页为准）。"
                ),
            }
        )

    # 6. Missing LCSC codes summary
    if missing_lcsc_des:
        sample_miss = ", ".join(sorted(missing_lcsc_des)[:5])
        tips.append(
            {
                "code": "MISSING_LCSC_PARTS",
                "severity": "info",
                "title": f"{len(missing_lcsc_des)} 颗 BOM 器件缺少立创编号",
                "detail": f"如 {sample_miss}；若需要嘉立创 SMT 贴片，请在下单前补全 Cxxxx 编号。",
            }
        )

    # 7. Silkscreen-on-pad advisory (pure info; factory clips silkscreen over exposed pads)
    silk_on_pad_count = 0
    silk_ops_map = getattr(parsed_fab, "silkscreen_ops_by_layer", None) if parsed_fab is not None else None
    if isinstance(silk_ops_map, dict) and silk_ops_map and pads:
        eff_align = alignment or {
            "dx_mm": 0.0,
            "dy_mm": 0.0,
            "rotation_deg": 0.0,
            "scale_factor": 1.0,
            "mirror_x": False,
        }
        cell_mm = 2.0
        for side in ("top", "bottom"):
            sops = silk_ops_map.get(side) or []
            if not sops:
                continue
            side_pad_grid: dict[tuple[int, int], list[tuple[str, float, float, float, float]]] = defaultdict(list)
            for p in pads:
                if str(p.get("layer") or "") not in {side, "multi"}:
                    continue
                if not bool(p.get("is_plated", True)) and float(p.get("hole_diameter_mm") or 0.0) > 0.0:
                    continue
                px = float(p.get("x_mm") or 0.0)
                py = float(p.get("y_mm") or 0.0)
                pw = float(p.get("width_mm") or 0.0)
                ph = float(p.get("height_mm") or 0.0)
                if pw <= 0.0 or ph <= 0.0:
                    continue
                rot = abs(float(p.get("rotation_deg") or 0.0)) % 180.0
                if 45.0 <= rot <= 135.0:
                    pw, ph = ph, pw
                bx0, by0, bx1, by1 = px - pw * 0.5, py - ph * 0.5, px + pw * 0.5, py + ph * 0.5
                pid = str(p.get("pad_id") or f"{side}:{px:.3f}:{py:.3f}")
                for ix in range(int(math.floor(bx0 / cell_mm)), int(math.floor(bx1 / cell_mm)) + 1):
                    for iy in range(int(math.floor(by0 / cell_mm)), int(math.floor(by1 / cell_mm)) + 1):
                        side_pad_grid[(ix, iy)].append((pid, bx0, by0, bx1, by1))
            hit_pads: set[str] = set()

            def _mark_segment_hits(ax: float, ay: float, bx: float, by: float, half_w: float = 0.0) -> None:
                hw = max(0.0, float(half_w))
                ix0 = int(math.floor((min(ax, bx) - hw) / cell_mm))
                ix1 = int(math.floor((max(ax, bx) + hw) / cell_mm))
                iy0 = int(math.floor((min(ay, by) - hw) / cell_mm))
                iy1 = int(math.floor((max(ay, by) + hw) / cell_mm))
                seen_pids: set[str] = set()
                for ix in range(ix0, ix1 + 1):
                    for iy in range(iy0, iy1 + 1):
                        for pid, bx0, by0, bx1, by1 in side_pad_grid.get((ix, iy), ()):
                            if pid in hit_pads or pid in seen_pids:
                                continue
                            seen_pids.add(pid)
                            if _segment_intersects_aabb(ax, ay, bx, by, bx0 - hw, by0 - hw, bx1 + hw, by1 + hw):
                                hit_pads.add(pid)

            for op in sops:
                if getattr(op, "polarity", "DARK") == "CLEAR":
                    continue
                kind = getattr(op, "kind", "")
                if kind == "line":
                    ax, ay = transform_point(float(op.x0_mm), float(op.y0_mm), eff_align)
                    bx, by = transform_point(float(op.x1_mm), float(op.y1_mm), eff_align)
                    _mark_segment_hits(ax, ay, bx, by, half_w=float(getattr(op, "width_mm", 0.0) or 0.0) * 0.5)
                elif kind == "flash":
                    fx, fy = transform_point(float(op.x0_mm), float(op.y0_mm), eff_align)
                    cell = (int(math.floor(fx / cell_mm)), int(math.floor(fy / cell_mm)))
                    for pid, bx0, by0, bx1, by1 in side_pad_grid.get(cell, ()):
                        if bx0 <= fx <= bx1 and by0 <= fy <= by1:
                            hit_pads.add(pid)
                elif kind == "arc" and getattr(op, "points_mm", None):
                    raw_pts = list(op.points_mm)
                    if len(raw_pts) >= 2:
                        step = max(1, (len(raw_pts) - 1) // 32)
                        sampled = [transform_point(float(px), float(py), eff_align) for px, py in raw_pts[::step]]
                        end_pt = transform_point(float(raw_pts[-1][0]), float(raw_pts[-1][1]), eff_align)
                        if sampled[-1] != end_pt:
                            sampled.append(end_pt)
                        arc_half_w = float(getattr(op, "width_mm", 0.0) or 0.0) * 0.5
                        for idx_s in range(len(sampled) - 1):
                            _mark_segment_hits(
                                sampled[idx_s][0],
                                sampled[idx_s][1],
                                sampled[idx_s + 1][0],
                                sampled[idx_s + 1][1],
                                half_w=arc_half_w,
                            )
                elif kind == "region":
                    contours = getattr(op, "contours_mm", None) or ()
                    if not contours and getattr(op, "points_mm", None):
                        contours = (op.points_mm,)
                    for contour in contours:
                        raw_pts = list(contour)
                        if len(raw_pts) < 2:
                            continue
                        step = max(1, len(raw_pts) // 64)
                        sampled = [transform_point(float(px), float(py), eff_align) for px, py in raw_pts[::step]]
                        n_s = len(sampled)
                        for idx_s in range(n_s):
                            p0 = sampled[idx_s]
                            p1 = sampled[(idx_s + 1) % n_s]
                            _mark_segment_hits(p0[0], p0[1], p1[0], p1[1])
            silk_on_pad_count += len(hit_pads)
        if silk_on_pad_count >= 3:
            tips.append(
                {
                    "code": "SILKSCREEN_ON_PAD_ADVISORY",
                    "severity": "info",
                    "title": f"丝印压焊盘提示：约 {silk_on_pad_count} 个焊盘与丝印重叠",
                    "detail": "板厂会自动裁切压在阻焊开窗上的丝印，可能导致位号残缺或 Pin-1 极性点丢失（仅供参考，不阻断打板）。",
                }
            )

    # 8. SMT fiducial / Mark point advisory (pure info for boards with fine-pitch ICs)
    fine_pitch_sides: set[str] = set()
    for comp in in_bom:
        ck = str(comp.get("component_key") or "").strip()
        side = str(comp.get("side") or "top")
        pts = smd_pads_by_comp.get(ck) or []
        if len(pts) < 16:
            continue
        pts_sorted = sorted(pts)
        comp_min = float("inf")
        n_pts = len(pts_sorted)
        for i in range(n_pts):
            xi, yi = pts_sorted[i]
            for j in range(i + 1, n_pts):
                xj, yj = pts_sorted[j]
                dx = xj - xi
                if dx >= comp_min or dx >= 0.70:
                    break
                dy = yj - yi
                if abs(dy) >= comp_min or abs(dy) >= 0.70:
                    continue
                d = math.hypot(dx, dy)
                if d > 1e-4 and d < comp_min:
                    comp_min = d
        if 0.15 <= comp_min <= 0.65:
            fine_pitch_sides.add("bottom" if side == "bottom" else "top")

    smt_fiducial_missing = False
    if fine_pitch_sides:
        fid_count_by_side: dict[str, int] = {"top": 0, "bottom": 0}
        counted_fid_comp_keys: set[str] = set()
        for comp in comps:
            side_c = "bottom" if str(comp.get("side") or "top") == "bottom" else "top"
            des_c = str(comp.get("designator") or "")
            val_c = str(val_map.get(des_c) or comp.get("value") or "")
            fp_c = str(fp_map.get(des_c) or comp.get("footprint_norm") or "")
            if _FIDUCIAL_RE.search(des_c) or _FIDUCIAL_RE.search(val_c) or _FIDUCIAL_RE.search(fp_c):
                fid_count_by_side[side_c] += 1
                ck_f = str(comp.get("component_key") or "").strip()
                if ck_f:
                    counted_fid_comp_keys.add(ck_f)
        # Also count isolated single circular un-netted SMD pads (0.8..1.5mm) not already counted above
        comp_pad_counts: dict[str, int] = defaultdict(int)
        for p in pads:
            ck = str(p.get("component_key") or "")
            if ck:
                comp_pad_counts[ck] += 1
        for p in pads:
            if float(p.get("hole_diameter_mm") or 0.0) > 0.0:
                continue
            if str(p.get("shape") or "").lower() != "circle":
                continue
            if str(p.get("net_name") or "").strip():
                continue
            ck_p = str(p.get("component_key") or "").strip()
            if ck_p and ck_p in counted_fid_comp_keys:
                continue
            diam = float(p.get("width_mm") or 0.0)
            if 0.8 <= diam <= 1.5 and comp_pad_counts.get(ck_p, 0) <= 1:
                side_p = "bottom" if str(p.get("layer") or "top") == "bottom" else "top"
                fid_count_by_side[side_p] += 1
                if ck_p:
                    counted_fid_comp_keys.add(ck_p)
        missing_sides = sorted(s for s in fine_pitch_sides if fid_count_by_side.get(s, 0) < 2)
        if missing_sides:
            smt_fiducial_missing = True
            side_zh = "、".join("顶面" if s == "top" else "底面" for s in missing_sides)
            tips.append(
                {
                    "code": "SMT_FIDUCIAL_MISSING_ADVISORY",
                    "severity": "info",
                    "title": f"SMT 光学定位点提示：{side_zh}含细间距 IC 但未检测到 ≥2 个 Mark 点",
                    "detail": "贴片 QFN/LQFP/BGA（≤0.65mm 间距）建议在对角放置 2–3 个不对称 1.0mm 裸铜 Mark 点以提升 SMT 贴装精度。",
                }
            )

    has_small_drill_tip = any(t.get("code") in {"SMALL_DRILL_TIER_2L", "SMALL_DRILL_TIER_ML"} for t in tips)
    if free_proto["jlc_free_proto_eligible"] is True:
        size_status = "pass"
    elif free_proto["jlc_free_proto_eligible"] is False:
        size_status = "warn"
    else:
        size_status = "manual"

    if not hole_diams:
        drill_status = "manual"
        drill_detail = "无钻孔数据，待核对过孔孔径"
    elif has_small_drill_tip:
        drill_status = "warn"
        drill_detail = f"最小孔径 {min(hole_diams):.2f}mm，可能触发小孔工艺加价"
    else:
        drill_status = "pass"
        drill_detail = f"最小孔径 {min(hole_diams):.2f}mm，在常规参考范围内"

    free_proto_checklist: list[dict[str, str]] = [
        {
            "id": "board_size",
            "status": size_status,
            "label_zh": "板框尺寸",
            "label_en": "Board size",
            "detail_zh": str(free_proto["jlc_free_proto_hint_zh"] or "未检测到板框坐标，待核对尺寸"),
        },
        {
            "id": "drill_tier",
            "status": drill_status,
            "label_zh": "过孔孔径",
            "label_en": "Min drill",
            "detail_zh": drill_detail,
        },
        {
            "id": "bga_pitch",
            "status": "warn" if fine_pitch_bga_des else "pass",
            "label_zh": "细间距 BGA",
            "label_en": "Fine-pitch BGA",
            "detail_zh": (
                f"检测到 {len(fine_pitch_bga_des)} 颗 <0.50mm BGA/CSP（最小 {min_bga_pitch_mm:.2f}mm）"
                if fine_pitch_bga_des and min_bga_pitch_mm is not None
                else "未检测到 <0.50mm 细间距 BGA/CSP"
            ),
        },
        {
            "id": "checkout_manual",
            "status": "manual",
            "label_zh": "待结算页确认",
            "label_en": "Checkout check",
            "detail_zh": "待结算页确认：1.6mm 板厚 / 4–6L 绿油阻焊 / 单片不拼板 / 沉金面积≤20% / 账户领券档位",
        },
    ]

    return {
        "layer_count": layer_count,
        "component_count": len(comps),
        "fitted_component_count": len(in_bom),
        "board_size_mm": free_proto["board_size_mm"],
        "jlc_free_proto_eligible": free_proto["jlc_free_proto_eligible"],
        "jlc_free_proto_tier": free_proto["jlc_free_proto_tier"],
        "jlc_free_proto_hint_zh": free_proto["jlc_free_proto_hint_zh"],
        "sizing_basis_note_zh": free_proto["sizing_basis_note_zh"],
        "near_miss_free_proto": near_miss_free_proto,
        "free_proto_excess_mm": free_proto_excess_mm,
        "duplicate_spec_groups": duplicate_spec_groups,
        "extra_feeder_count": total_extra_feeders,
        "via_in_smd_pad_count": via_in_pad_count,
        "fine_pitch_bga_count": len(fine_pitch_bga_des),
        "silk_on_pad_count": silk_on_pad_count,
        "smt_fiducial_missing": smt_fiducial_missing,
        "free_proto_checklist": free_proto_checklist,
        "missing_lcsc_count": len(missing_lcsc_des),
        "tips": tips,
    }


def build_interactive_bom_groups(
    design_truth: dict[str, Any],
    bom_rows: list[Any] | None = None,
) -> list[dict[str, Any]]:
    """Build compact interactive hand-solder (iBOM) groups from truth + BOM rows."""
    val_map, fp_map, lcsc_map = _extract_bom_value_map(bom_rows)
    pads_by_comp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pad in design_truth.get("pads") or []:
        ck = pad.get("component_key")
        if ck:
            pads_by_comp[str(ck)].append(pad)

    buckets: dict[tuple[str, str, str, str, str, str], dict[str, Any]] = {}
    for comp in sorted(
        (c for c in (design_truth.get("components") or []) if isinstance(c, dict)),
        key=lambda c: str(c.get("designator") or ""),
    ):
        bom_status = str(comp.get("bom_status") or "unknown")
        if bom_status == "non_bom_mechanical":
            continue
        des = str(comp.get("designator") or "").strip()
        if not des:
            continue
        side = str(comp.get("side") or "top")
        if side not in {"top", "bottom"}:
            side = "top"
        raw_val = val_map.get(des) or str(comp.get("value") or "")
        raw_fp = fp_map.get(des) or str(comp.get("footprint_norm") or "")
        lcsc = str(lcsc_map.get(des) or comp.get("lcsc_code") or "").strip().upper()
        value_disp = raw_val.strip() or "-"
        fp_disp = raw_fp.strip() or "-"
        des_pref_m = re.match(r"^[A-Za-z]+", des)
        des_pref_i = des_pref_m.group(0).upper() if des_pref_m else ""
        rating_key = "|".join(_extract_passive_rating_key(raw_val, des_pref_i)) if not lcsc else ""
        group_key = (
            side,
            "dnp" if bom_status == "dnp" else "in_bom",
            normalize_component_value(raw_val, des) or value_disp.lower(),
            normalize_package_key(raw_fp) or fp_disp.lower(),
            lcsc,
            rating_key,
        )
        if group_key not in buckets:
            stable_hash = hashlib.sha1("|".join(group_key).encode("utf-8")).hexdigest()[:10]
            gid = f"ibom_{stable_hash}"
            buckets[group_key] = {
                "group_id": gid,
                "side": side,
                "bom_status": "dnp" if bom_status == "dnp" else "in_bom",
                "value": value_disp,
                "footprint": fp_disp,
                "lcsc_code": lcsc,
                "parts": [],
            }
        cx = round(float(comp.get("x_mm") or 0.0), 3)
        cy = round(float(comp.get("y_mm") or 0.0), 3)
        cpads = pads_by_comp.get(str(comp.get("component_key") or ""), [])
        if cpads:
            xs = [float(p["x_mm"]) if p.get("x_mm") is not None else cx for p in cpads]
            ys = [float(p["y_mm"]) if p.get("y_mm") is not None else cy for p in cpads]
            hw = max(0.45, max(float(p.get("width_mm") or 0.4) for p in cpads) * 0.5)
            hh = max(0.45, max(float(p.get("height_mm") or 0.4) for p in cpads) * 0.5)
            bbox = [round(min(xs) - hw, 3), round(min(ys) - hh, 3), round(max(xs) + hw, 3), round(max(ys) + hh, 3)]
        else:
            bbox = [round(cx - 0.8, 3), round(cy - 0.8, 3), round(cx + 0.8, 3), round(cy + 0.8, 3)]
        des_pref_m = re.match(r"^[A-Za-z]+", des)
        des_pref = des_pref_m.group(0).upper() if des_pref_m else ""
        pin1_mm: list[float] | None = None
        pin1_label: str | None = None
        for target_pn, target_lbl in _PIN1_PRIORITY:
            for p in cpads:
                pn = str(p.get("pad_number") or "").strip().upper()
                if pn == target_pn:
                    px_val = float(p["x_mm"]) if p.get("x_mm") is not None else cx
                    py_val = float(p["y_mm"]) if p.get("y_mm") is not None else cy
                    pin1_mm = [round(px_val, 3), round(py_val, 3)]
                    pin1_label = target_lbl
                    break
            if pin1_mm is not None:
                break
        is_polarized = (des_pref in _POLARIZED_PREFIXES) or (len(cpads) >= 3)
        buckets[group_key]["parts"].append(
            {
                "designator": des,
                "x_mm": cx,
                "y_mm": cy,
                "rotation_deg": round(float(comp.get("rotation_deg") or 0.0), 2),
                "pin1_mm": pin1_mm,
                "pin1_label": pin1_label,
                "is_polarized": bool(is_polarized),
                "bbox_mm": bbox,
                "side": side,
            }
        )

    groups = list(buckets.values())
    groups.sort(
        key=lambda g: (
            0 if g["bom_status"] == "in_bom" else 1,
            0 if g["side"] == "top" else 1,
            -len(g["parts"]),
            str(g["value"]).lower(),
            str(g["footprint"]).lower(),
        )
    )
    return groups
