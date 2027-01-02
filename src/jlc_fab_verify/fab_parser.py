"""Manufacturing package parser for Gerber, Excellon, BOM, and CPL files (Phase 2)."""

from __future__ import annotations

import ast
import csv
import math
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import openpyxl
import yaml

from ._resources import resolve_bundled_path
from .aligner import compute_dynamic_thresholds
from .safety import UnsafeArchiveError, compute_path_sha256, safe_extract_zip

DEFAULT_LAYER_PATTERNS_PATH = resolve_bundled_path("config/layer_patterns.yaml")

FILE_FUNCTION_RE = re.compile(r"%TF\.FileFunction,([^*\r\n]+)\*")
G04_LAYER_RE = re.compile(r"G04\s+Layer:\s*([^*\r\n]+)\*", re.IGNORECASE)
G04_NON_TARGET_LAYER_RE = re.compile(
    r"silk|mech|doc|drill|assem|keepout|courtyard|3d|fab|paste_ref|丝印|机械|文档|装配|钻孔",
    re.IGNORECASE,
)
GERBER_FS_RE = re.compile(r"%FS([LT])([AI])X(\d)(\d)Y(\d)(\d)\*%?")
GERBER_AM_RE = re.compile(r"%AM([^*\r\n]+)\*(.*?)%", re.DOTALL)
GERBER_ADD_RE = re.compile(r"%ADD(\d+)([CROP]),([^%*]+)\*%?")
GERBER_ADD_ANY_RE = re.compile(r"%ADD(\d+)([^,*\r\n]+?)(?:,([^%*]*))?\*%")
GERBER_BLOCK_COORD_RE = re.compile(r"([GXYIJDM])([-+]?\d+(?:\.\d+)?|\d+)")

EXCELLON_TOOL_RE = re.compile(r"^T0*(\d+)(?:[FSBHZ][\d.+-]+)*C([\d.]+)", re.IGNORECASE)
EXCELLON_TOOL_SELECT_RE = re.compile(r"^T0*(\d+)(?:M.*)?$", re.IGNORECASE)
EXCELLON_G85_RE = re.compile(
    r"^(?:X\s*([-+]?\d+(?:\.\d+)?))?\s*(?:Y\s*([-+]?\d+(?:\.\d+)?))?\s*G85\s*(?:X\s*([-+]?\d+(?:\.\d+)?))?\s*(?:Y\s*([-+]?\d+(?:\.\d+)?))?",
    re.IGNORECASE,
)
EXCELLON_HIT_RE = re.compile(r"^(?:X\s*([-+]?\d+(?:\.\d+)?))?\s*(?:Y\s*([-+]?\d+(?:\.\d+)?))?$", re.IGNORECASE)

DESIGNATOR_SPLIT_RE = re.compile(r"[,;，、\s]+")
COORD_VALUE_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d+)?)\s*(mm|mil|in|inch)?\s*$", re.IGNORECASE)
_HEADER_UNIT_SUFFIX_RE = re.compile(r"\s*[\(（\[]\s*(?:mm|mil|in|inch|deg|°|度)\s*[\)）\]]\s*$", re.IGNORECASE)
_ROT_VALUE_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d+)?)\s*(?:deg|°|度)?\s*$", re.IGNORECASE)

HEADER_KEYWORDS = {
    "designator",
    "designators",
    "ref",
    "位号",
    "mid x",
    "mid y",
    "midx",
    "midy",
    "center-x",
    "center-y",
    "centerx",
    "centery",
    "pos x",
    "pos y",
    "posx",
    "posy",
    "中心x",
    "中心y",
    "中心点x",
    "中心点y",
    "x坐标",
    "y坐标",
    "footprint",
    "package",
    "封装",
    "comment",
    "value",
    "值",
    "参数",
    "器件名称",
    "quantity",
    "qty",
    "数量",
    "rotation",
    "rot",
    "angle",
    "旋转",
    "旋转角度",
    "角度",
    "layer",
    "side",
    "tb",
    "层",
    "面",
    "正反面",
    "supplier part",
    "lcsc",
    "lcsc part",
    "立创编号",
    "商品编号",
    "mpn",
    "型号",
}


class FabParseError(Exception):
    """Raised when a fabrication package cannot be parsed cleanly."""


@dataclass(frozen=True)
class OutlineSegment:
    """Single centerline segment from a board outline Gerber."""

    type: str  # "line" | "arc"
    start_mm: tuple[float, float]
    end_mm: tuple[float, float]
    center_mm: tuple[float, float] | None = None
    radius_mm: float | None = None
    direction: str | None = None  # "cw" | "ccw"


@dataclass(frozen=True)
class GerberFlash:
    """Pad/paste/mask flash or region decoded from a Gerber layer."""

    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float
    shape: str = "unknown"
    area_mm2: float | None = None


@dataclass(frozen=True, slots=True)
class GerberDrawOp:
    """Ordered rasterization primitive decoded from a Gerber layer."""

    kind: str  # "flash" | "line" | "arc" | "region" | "composite"
    polarity: str = "DARK"  # "DARK" | "CLEAR"
    x0_mm: float = 0.0
    y0_mm: float = 0.0
    x1_mm: float = 0.0
    y1_mm: float = 0.0
    width_mm: float = 0.0
    height_mm: float = 0.0
    shape: str = "circle"
    points_mm: tuple[tuple[float, float], ...] = ()
    contours_mm: tuple[tuple[tuple[float, float], ...], ...] = ()
    sub_ops: tuple[GerberDrawOp, ...] = ()


@dataclass(frozen=True)
class DrillHole:
    """Plated or non-plated drilled hole or G85 slot."""

    x_mm: float
    y_mm: float
    diameter_mm: float
    is_plated: bool
    is_slot: bool = False
    slot_length_mm: float = 0.0
    start_mm: tuple[float, float] | None = None
    end_mm: tuple[float, float] | None = None
    source_file: str = ""


@dataclass(frozen=True)
class BomRow:
    """Single expanded designator row from a BOM file."""

    designator: str
    comment: str = ""
    value: str = ""
    footprint: str = ""
    lcsc_code: str | None = None
    manufacturer_part: str = ""
    quantity_raw: int = 1
    row_index: int = 0
    row_designator_count: int = 1
    has_explicit_quantity: bool = False


@dataclass(frozen=True)
class CplRow:
    """Component placement row from a PickAndPlace/CPL table."""

    designator: str
    footprint: str = ""
    mid_x_mm: float = 0.0
    mid_y_mm: float = 0.0
    ref_x_mm: float | None = None
    ref_y_mm: float | None = None
    pad_x_mm: float | None = None
    pad_y_mm: float | None = None
    side: str = "top"
    rotation_deg: float = 0.0
    is_smd: bool | None = None


@dataclass
class ParsedFabPackage:
    """Complete parsed representation of a JLC fabrication package."""

    package_path: str
    package_sha256: str
    files: dict[str, Any]
    unit_detected: str
    outline_segments: list[OutlineSegment] = field(default_factory=list)
    outline_points: list[tuple[float, float]] = field(default_factory=list)
    outline_bbox_mm: tuple[float, float, float, float] | None = None
    flashes_by_layer: dict[str, list[GerberFlash]] = field(default_factory=dict)
    copper_ops_by_layer: dict[str, list[GerberDrawOp]] = field(default_factory=dict)
    copper_polarity_by_layer: dict[str, str] = field(default_factory=dict)
    copper_bboxes_mm: dict[str, tuple[float, float, float, float]] = field(default_factory=dict)
    drills_pth: list[DrillHole] = field(default_factory=list)
    drills_npth: list[DrillHole] = field(default_factory=list)
    pth_via_deduped_count: int = 0
    bom_rows: list[BomRow] = field(default_factory=list)
    cpl_rows: list[CplRow] = field(default_factory=list)
    classified_files: dict[str, list[str]] = field(default_factory=dict)
    silkscreen_files: dict[str, str | None] = field(
        default_factory=lambda: {"top_silkscreen": None, "bottom_silkscreen": None}
    )
    silkscreen_ops_by_layer: dict[str, list[GerberDrawOp]] = field(default_factory=dict)

    def to_index_dict(self, alignment: dict[str, Any] | None = None) -> dict[str, Any]:
        """Serialize to Schema v1.0 fab_package_index payload."""
        if alignment is None:
            alignment_payload = {
                "dx_mm": 0.0,
                "dy_mm": 0.0,
                "rotation_deg": 0.0,
                "scale_factor": 1.0,
                "unit_detected": self.unit_detected,
                "max_residual_mm": 0.0,
                "threshold_used": compute_dynamic_thresholds(0.0),
                "passed": False,
            }
        else:
            alignment_payload = alignment

        return {
            "schema_version": "1.0",
            "package_path": self.package_path,
            "package_sha256": self.package_sha256,
            "files": self.files,
            "alignment": alignment_payload,
        }


def _r_mm(val: float) -> float:
    val = round(float(val), 6)
    return 0.0 if val == -0.0 else val


def _normalize_deg(angle_deg: float) -> float:
    val = round(float(angle_deg) % 360.0, 6)
    if val >= 360.0 or val == -0.0:
        val = 0.0
    return val


def _load_layer_patterns(layer_patterns_path: Path | None) -> dict[str, Any]:
    path = layer_patterns_path or resolve_bundled_path("config/layer_patterns.yaml")
    if not path.is_file():
        raise FabParseError(f"Layer patterns configuration not found: '{path}'")
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict) or not loaded:
        raise FabParseError(f"Layer patterns configuration is invalid or empty: '{path}'")
    return loaded


def _has_excellon_signature(head_text: str) -> bool:
    head_upper = head_text.upper()
    return (
        "M48" in head_upper
        or "METRIC" in head_upper
        or "INCH" in head_upper
        or ";TYPE=" in head_upper
        or bool(re.search(r"^T\d+C[\d.]+", head_text, re.MULTILINE | re.IGNORECASE))
    )


def _match_regex_list(value: str, patterns: list[str] | None, *, search: bool = False) -> bool:
    if not patterns:
        return False
    for pat in patterns:
        if search:
            if re.search(pat, value):
                return True
        else:
            if re.match(pat, value):
                return True
    return False


def _classify_fab_file(rel_path: str, head_text: str, patterns_cfg: dict[str, Any]) -> str:
    # 1. Gerber X2 %TF.FileFunction
    x2_cfg = patterns_cfg.get("gerber_x2_file_function") or {}
    m_x2 = FILE_FUNCTION_RE.search(head_text)
    if m_x2:
        fn = m_x2.group(1).strip()
        for role in (
            "top_copper",
            "bottom_copper",
            "inner_coppers",
            "top_mask",
            "bottom_mask",
            "top_paste",
            "bottom_paste",
            "outline",
            "top_silkscreen",
            "bottom_silkscreen",
            "drill_pth",
            "drill_npth",
        ):
            if _match_regex_list(fn, x2_cfg.get(role)):
                return "inner_copper" if role == "inner_coppers" else role
        return "other"

    # 2. EasyEDA Pro G04 Layer: <Name>*
    g04_cfg = patterns_cfg.get("gerber_g04_layer_comments") or {}
    fn_cfg = patterns_cfg.get("filename_patterns") or {}
    name = Path(rel_path).name
    suffix = Path(rel_path).suffix.lower()

    m_g04 = G04_LAYER_RE.search(head_text)
    if m_g04:
        layer_name = m_g04.group(1).strip()
        for role in (
            "top_copper",
            "bottom_copper",
            "inner_coppers",
            "top_mask",
            "bottom_mask",
            "top_paste",
            "bottom_paste",
            "outline",
            "top_silkscreen",
            "bottom_silkscreen",
        ):
            if _match_regex_list(layer_name, g04_cfg.get(role)):
                return "inner_copper" if role == "inner_coppers" else role
        if G04_NON_TARGET_LAYER_RE.search(layer_name):
            return "other"
        for role in (
            "top_copper",
            "bottom_copper",
            "inner_coppers",
            "top_mask",
            "bottom_mask",
            "top_paste",
            "bottom_paste",
            "outline",
            "top_silkscreen",
            "bottom_silkscreen",
        ):
            if role == "outline" and suffix == ".gm1":
                continue
            if _match_regex_list(name, fn_cfg.get(role), search=True):
                return "inner_copper" if role == "inner_coppers" else role
        return "other"

    # 3. Filename patterns from YAML

    if suffix in {".csv", ".xlsx"}:
        if _match_regex_list(name, fn_cfg.get("bom_file"), search=True):
            return "bom_file"
        if _match_regex_list(name, fn_cfg.get("cpl_file"), search=True):
            return "cpl_file"

    if suffix in {".drl", ".txt", ".xln"}:
        if suffix == ".txt" and not _has_excellon_signature(head_text):
            return "other"
        # Check drill_pth_via BEFORE drill_pth
        for role in ("drill_npth", "drill_pth_via", "drill_pth"):
            if _match_regex_list(name, fn_cfg.get(role), search=True):
                return role
        if _match_regex_list(name, fn_cfg.get("drill_merged_fallback"), search=True):
            return "drill_unknown"
        return "other"

    for role in (
        "top_copper",
        "bottom_copper",
        "inner_coppers",
        "top_mask",
        "bottom_mask",
        "top_paste",
        "bottom_paste",
        "outline",
        "top_silkscreen",
        "bottom_silkscreen",
    ):
        if _match_regex_list(name, fn_cfg.get(role), search=True):
            return "inner_copper" if role == "inner_coppers" else role

    return "other"


def _inner_layer_sort_key(rel_path: str, head_text: str = "") -> tuple[int, str]:
    if head_text:
        m_x2 = re.search(r"%TF\.FileFunction,Copper,L(\d+),Inr", head_text, re.IGNORECASE)
        if m_x2:
            return (int(m_x2.group(1)), rel_path)
    m = (
        re.search(r"\.g(?:p)?(\d+)$", rel_path, re.IGNORECASE)
        or re.search(r"(?:InnerLayer|Inner|In|L)\s*(\d+)", rel_path, re.IGNORECASE)
        or re.search(r"内层\s*(\d+)", rel_path)
    )
    return (int(m.group(1)) if m else 9999, rel_path)


def _decode_gerber_coord(
    token: str,
    *,
    zero_mode: str,
    int_digits: int,
    dec_digits: int,
    unit_scale: float,
) -> float:
    if "." in token:
        return float(token) * unit_scale
    sign = -1.0 if token.startswith("-") else 1.0
    digits = token.lstrip("+-")
    total = int_digits + dec_digits
    if zero_mode == "T":
        digits = digits.ljust(total, "0")
    else:
        digits = digits.rjust(total, "0")
    val = sign * (int(digits) / (10**dec_digits)) * unit_scale
    return val


def _parse_standard_apertures(text: str, unit_scale: float) -> dict[int, tuple[float, float, str]]:
    apertures: dict[int, tuple[float, float, str]] = {}
    for m in GERBER_ADD_RE.finditer(text):
        dcode = int(m.group(1))
        shape_code = m.group(2).upper()
        params_raw = m.group(3).split(",")[0]
        parts = [float(x) * unit_scale for x in params_raw.split("X") if x]
        if shape_code == "C" and parts:
            d = parts[0]
            apertures[dcode] = (_r_mm(d), _r_mm(d), "circle")
        elif shape_code == "R" and len(parts) >= 2:
            apertures[dcode] = (_r_mm(parts[0]), _r_mm(parts[1]), "rect")
        elif shape_code == "O" and len(parts) >= 2:
            apertures[dcode] = (_r_mm(parts[0]), _r_mm(parts[1]), "oval")
        elif shape_code == "P" and parts:
            apertures[dcode] = (_r_mm(parts[0]), _r_mm(parts[0]), "polygon")
    return apertures


def _parse_standard_aperture_draw_ops(
    text: str,
    unit_scale: float,
) -> dict[int, list[GerberDrawOp]]:
    """Build local-space draw ops for standard apertures with holes or polygons."""
    local_ops: dict[int, list[GerberDrawOp]] = {}
    for m in GERBER_ADD_RE.finditer(text):
        dcode = int(m.group(1))
        shape_code = m.group(2).upper()
        params_raw = m.group(3).split(",")[0]
        raw_parts = [float(x) for x in params_raw.split("X") if x]
        if not raw_parts:
            continue

        if shape_code == "C":
            d_mm = _r_mm(raw_parts[0] * unit_scale)
            hole_mm = _r_mm(raw_parts[1] * unit_scale) if len(raw_parts) >= 2 else 0.0
            if hole_mm > 0.0:
                local_ops[dcode] = [
                    GerberDrawOp(
                        kind="flash",
                        polarity="DARK",
                        width_mm=d_mm,
                        height_mm=d_mm,
                        shape="circle",
                    ),
                    GerberDrawOp(
                        kind="flash",
                        polarity="CLEAR",
                        width_mm=hole_mm,
                        height_mm=hole_mm,
                        shape="circle",
                    ),
                ]
        elif shape_code in {"R", "O"} and len(raw_parts) >= 2:
            w_mm = _r_mm(raw_parts[0] * unit_scale)
            h_mm = _r_mm(raw_parts[1] * unit_scale)
            hole_mm = _r_mm(raw_parts[2] * unit_scale) if len(raw_parts) >= 3 else 0.0
            if hole_mm > 0.0:
                local_ops[dcode] = [
                    GerberDrawOp(
                        kind="flash",
                        polarity="DARK",
                        width_mm=w_mm,
                        height_mm=h_mm,
                        shape="rect" if shape_code == "R" else "oval",
                    ),
                    GerberDrawOp(
                        kind="flash",
                        polarity="CLEAR",
                        width_mm=hole_mm,
                        height_mm=hole_mm,
                        shape="circle",
                    ),
                ]
        elif shape_code == "P":
            dia_mm = raw_parts[0] * unit_scale
            n_verts = max(3, int(round(raw_parts[1]))) if len(raw_parts) >= 2 else 6
            rot_deg = raw_parts[2] if len(raw_parts) >= 3 else 0.0
            hole_mm = _r_mm(raw_parts[3] * unit_scale) if len(raw_parts) >= 4 else 0.0
            radius = max(1e-4, dia_mm * 0.5)
            rot_rad = math.radians(rot_deg)
            contour = tuple(
                (
                    _r_mm(radius * math.cos(rot_rad + 2.0 * math.pi * k / n_verts)),
                    _r_mm(radius * math.sin(rot_rad + 2.0 * math.pi * k / n_verts)),
                )
                for k in range(n_verts)
            )
            ops = [
                GerberDrawOp(
                    kind="region",
                    polarity="DARK",
                    contours_mm=(contour,),
                )
            ]
            if hole_mm > 0.0:
                ops.append(
                    GerberDrawOp(
                        kind="flash",
                        polarity="CLEAR",
                        width_mm=hole_mm,
                        height_mm=hole_mm,
                        shape="circle",
                    )
                )
            local_ops[dcode] = ops
    return local_ops


def _arc_bbox(
    start: tuple[float, float],
    end: tuple[float, float],
    center: tuple[float, float],
    radius: float,
    direction: str,
) -> tuple[float, float, float, float]:
    """Compute exact 2D bounding box of an arc including cardinal extrema."""
    cx, cy = center
    xs = [start[0], end[0]]
    ys = [start[1], end[1]]
    a0 = math.atan2(start[1] - cy, start[0] - cx) % (2.0 * math.pi)
    a1 = math.atan2(end[1] - cy, end[0] - cx) % (2.0 * math.pi)

    if math.hypot(start[0] - end[0], start[1] - end[1]) < 1e-6:
        return (cx - radius, cy - radius, cx + radius, cy + radius)

    def _angle_on_arc(theta: float) -> bool:
        t = theta % (2.0 * math.pi)
        if direction == "ccw":
            sweep = (a1 - a0) % (2.0 * math.pi)
            pos = (t - a0) % (2.0 * math.pi)
            return pos <= sweep + 1e-9
        sweep = (a0 - a1) % (2.0 * math.pi)
        pos = (a0 - t) % (2.0 * math.pi)
        return pos <= sweep + 1e-9

    for cardinal, pt in (
        (0.0, (cx + radius, cy)),
        (math.pi * 0.5, (cx, cy + radius)),
        (math.pi, (cx - radius, cy)),
        (math.pi * 1.5, (cx, cy - radius)),
    ):
        if _angle_on_arc(cardinal):
            xs.append(pt[0])
            ys.append(pt[1])

    return (min(xs), min(ys), max(xs), max(ys))


def _resolve_single_quadrant_center(
    cur_x: float,
    cur_y: float,
    nx: float,
    ny: float,
    abs_i: float,
    abs_j: float,
    clockwise: bool,
) -> tuple[float, float]:
    best_center = (cur_x + abs_i, cur_y + abs_j)
    best_err = float("inf")
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            cx = cur_x + sx * abs_i
            cy = cur_y + sy * abs_j
            r0 = math.hypot(cur_x - cx, cur_y - cy)
            r1 = math.hypot(nx - cx, ny - cy)
            cross = (cur_x - cx) * (ny - cy) - (cur_y - cy) * (nx - cx)
            if clockwise and cross > 1e-6:
                continue
            if (not clockwise) and cross < -1e-6:
                continue
            err = abs(r0 - r1)
            if err < best_err:
                best_err = err
                best_center = (cx, cy)
    return best_center


def _safe_eval_ast(node: ast.AST) -> float:
    """Safely evaluate arithmetic AST nodes for Gerber aperture macro expressions."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.UnaryOp):
        operand = _safe_eval_ast(node.operand)
        if isinstance(node.op, ast.UAdd):
            return operand
        if isinstance(node.op, ast.USub):
            return -operand
        raise ValueError("Unsupported unary op")
    if isinstance(node, ast.BinOp):
        left = _safe_eval_ast(node.left)
        right = _safe_eval_ast(node.right)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        raise ValueError("Unsupported binary op")
    raise ValueError("Unsupported AST node in macro expression")


def _eval_macro_expr(expr: str, env: dict[int, float]) -> float:
    """Evaluate a Gerber %AM parameter expression using safe AST evaluation."""
    substituted = re.sub(
        r"\$(\d+)",
        lambda m: f"({env.get(int(m.group(1)), 0.0)})",
        expr.strip(),
    )
    normalized = re.sub(r"(?<=[\d\)\s])[xX](?=[\s\d\+\-\(\.])", "*", substituted)
    parsed = ast.parse(normalized, mode="eval")
    return _safe_eval_ast(parsed.body)


def _rotate_macro_pt(x: float, y: float, rot_deg: float) -> tuple[float, float]:
    if abs(rot_deg) <= 1e-12:
        return x, y
    rad = math.radians(rot_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    return (x * ca - y * sa, x * sa + y * ca)


def _rect_poly_local(
    cx: float,
    cy: float,
    w: float,
    h: float,
    rot_deg: float,
    unit_scale: float,
) -> tuple[tuple[float, float], ...]:
    hw, hh = w * 0.5, h * 0.5
    pts: list[tuple[float, float]] = []
    for px0, py0 in ((cx - hw, cy - hh), (cx + hw, cy - hh), (cx + hw, cy + hh), (cx - hw, cy + hh)):
        rx, ry = _rotate_macro_pt(px0, py0, rot_deg)
        pts.append((_r_mm(rx * unit_scale), _r_mm(ry * unit_scale)))
    return tuple(pts)


def _compute_macro_area_mm2(
    local_ops: list[GerberDrawOp],
    min_x_mm: float,
    min_y_mm: float,
    max_x_mm: float,
    max_y_mm: float,
) -> float | None:
    if not local_ops:
        return None
    if len(local_ops) == 1:
        op = local_ops[0]
        if op.polarity != "DARK":
            return 0.0
        if op.kind == "region" and op.contours_mm:
            return _r_mm(_contour_area(list(op.contours_mm[0])))
        if op.kind == "flash":
            return _shape_area_mm2(op.width_mm, op.height_mm, op.shape)
    w_mm = max_x_mm - min_x_mm
    h_mm = max_y_mm - min_y_mm
    if w_mm <= 1e-6 or h_mm <= 1e-6:
        return 0.0
    from PIL import Image, ImageDraw

    step = max(0.005, max(w_mm, h_mm) / 256.0)
    px_w = max(1, min(512, int(math.ceil(w_mm / step)) + 2))
    px_h = max(1, min(512, int(math.ceil(h_mm / step)) + 2))
    # Recompute effective step if capped at 512 px
    step_x = w_mm / max(1, px_w - 2)
    step_y = h_mm / max(1, px_h - 2)
    eff_step = max(step_x, step_y)
    ox = min_x_mm - eff_step
    oy = min_y_mm - eff_step

    img = Image.new("L", (px_w, px_h), 0)
    draw = ImageDraw.Draw(img)
    for op in local_ops:
        fill = 255 if op.polarity == "DARK" else 0
        if op.kind == "region":
            for contour in op.contours_mm:
                if len(contour) >= 3:
                    pts = [((pt[0] - ox) / eff_step, (pt[1] - oy) / eff_step) for pt in contour]
                    draw.polygon(pts, fill=fill)
        elif op.kind == "flash":
            rx = op.width_mm * 0.5
            ry = op.height_mm * 0.5
            bbox = (
                (op.x0_mm - rx - ox) / eff_step,
                (op.y0_mm - ry - oy) / eff_step,
                (op.x0_mm + rx - ox) / eff_step,
                (op.y0_mm + ry - oy) / eff_step,
            )
            if op.shape == "circle":
                draw.ellipse(bbox, fill=fill)
            else:
                draw.rectangle(bbox, fill=fill)
    raw = img.tobytes()
    nonzero = len(raw) - raw.count(0)
    return _r_mm(nonzero * eff_step * eff_step)


def _parse_macro_apertures_detailed_with_meta(
    text: str,
    unit_scale: float,
) -> tuple[
    dict[int, tuple[float, float, str]],
    dict[int, list[GerberDrawOp]],
    dict[int, tuple[float, float, float | None]],
]:
    """Pure-Python bounding box, local draw ops, and (cx_off_mm, cy_off_mm, area_mm2) for Gerber %AM macros."""
    macro_defs: dict[str, str] = {}
    for m in GERBER_AM_RE.finditer(text):
        macro_defs[m.group(1).strip()] = m.group(2)
    if not macro_defs:
        return {}, {}, {}

    macro_apertures: dict[int, tuple[float, float, str]] = {}
    macro_local_ops: dict[int, list[GerberDrawOp]] = {}
    macro_meta: dict[int, tuple[float, float, float | None]] = {}
    for m in GERBER_ADD_ANY_RE.finditer(text):
        dcode = int(m.group(1))
        name = m.group(2).strip()
        if name in {"C", "R", "O", "P"} or name not in macro_defs:
            continue

        raw_params = (m.group(3) or "").strip()
        params_list = [float(p) for p in raw_params.split("X") if p] if raw_params else []
        env: dict[int, float] = {idx + 1: val for idx, val in enumerate(params_list)}

        xs: list[float] = []
        ys: list[float] = []
        local_ops: list[GerberDrawOp] = []
        try:
            for raw_block in macro_defs[name].split("*"):
                block = raw_block.strip()
                if not block or block == "0" or block.startswith("0 "):
                    continue
                assign_m = re.match(r"^\$(\d+)\s*=\s*(.+)$", block)
                if assign_m:
                    env[int(assign_m.group(1))] = _eval_macro_expr(assign_m.group(2), env)
                    continue

                vals = [_eval_macro_expr(field, env) for field in block.split(",") if field.strip() != ""]
                if len(vals) < 2:
                    continue
                code = int(round(vals[0]))
                if code == 7 and len(vals) >= 7:
                    # Thermal primitive has no explicit exposure arg: cx, cy, outer_d, inner_d, gap, rot
                    cx, cy = vals[1], vals[2]
                    outer_d, inner_d, gap = abs(vals[3]), abs(vals[4]), abs(vals[5])
                    rot = vals[6]
                    rx, ry = _rotate_macro_pt(cx, cy, rot)
                    r_out = outer_d * 0.5
                    xs.extend([rx - r_out, rx + r_out])
                    ys.extend([ry - r_out, ry + r_out])
                    outer_mm = _r_mm(outer_d * unit_scale)
                    inner_mm = _r_mm(inner_d * unit_scale)
                    if outer_mm > 0.0:
                        local_ops.append(
                            GerberDrawOp(
                                kind="flash",
                                polarity="DARK",
                                x0_mm=_r_mm(rx * unit_scale),
                                y0_mm=_r_mm(ry * unit_scale),
                                width_mm=outer_mm,
                                height_mm=outer_mm,
                                shape="circle",
                            )
                        )
                    if inner_mm > 0.0:
                        local_ops.append(
                            GerberDrawOp(
                                kind="flash",
                                polarity="CLEAR",
                                x0_mm=_r_mm(rx * unit_scale),
                                y0_mm=_r_mm(ry * unit_scale),
                                width_mm=inner_mm,
                                height_mm=inner_mm,
                                shape="circle",
                            )
                        )
                    if gap > 0.0 and outer_d > 0.0:
                        span = outer_d + 0.002
                        local_ops.append(
                            GerberDrawOp(
                                kind="region",
                                polarity="CLEAR",
                                contours_mm=(_rect_poly_local(cx, cy, span, gap, rot, unit_scale),),
                            )
                        )
                        local_ops.append(
                            GerberDrawOp(
                                kind="region",
                                polarity="CLEAR",
                                contours_mm=(_rect_poly_local(cx, cy, gap, span, rot, unit_scale),),
                            )
                        )
                    continue

                exposure = vals[1]
                polarity = "CLEAR" if exposure == 0.0 else "DARK"

                if code == 1 and len(vals) >= 5:
                    dia, cx, cy = abs(vals[2]), vals[3], vals[4]
                    rot = vals[5] if len(vals) >= 6 else 0.0
                    rx, ry = _rotate_macro_pt(cx, cy, rot)
                    r = dia * 0.5
                    if exposure != 0.0:
                        xs.extend([rx - r, rx + r])
                        ys.extend([ry - r, ry + r])
                    dia_mm = _r_mm(dia * unit_scale)
                    if dia_mm > 0.0:
                        local_ops.append(
                            GerberDrawOp(
                                kind="flash",
                                polarity=polarity,
                                x0_mm=_r_mm(rx * unit_scale),
                                y0_mm=_r_mm(ry * unit_scale),
                                width_mm=dia_mm,
                                height_mm=dia_mm,
                                shape="circle",
                            )
                        )
                elif code in {2, 20} and len(vals) >= 7:
                    w, sx, sy, ex, ey = abs(vals[2]), vals[3], vals[4], vals[5], vals[6]
                    rot = vals[7] if len(vals) >= 8 else 0.0
                    dx, dy = ex - sx, ey - sy
                    seg_len = math.hypot(dx, dy)
                    hw = w * 0.5
                    if seg_len < 1e-12:
                        pts = [(sx - hw, sy - hw), (sx + hw, sy - hw), (sx + hw, sy + hw), (sx - hw, sy + hw)]
                    else:
                        px, py = (-dy / seg_len) * hw, (dx / seg_len) * hw
                        pts = [
                            (sx + px, sy + py),
                            (sx - px, sy - py),
                            (ex - px, ey - py),
                            (ex + px, ey + py),
                        ]
                    rot_pts_mm: list[tuple[float, float]] = []
                    for px0, py0 in pts:
                        rx, ry = _rotate_macro_pt(px0, py0, rot)
                        if exposure != 0.0:
                            xs.append(rx)
                            ys.append(ry)
                        rot_pts_mm.append((_r_mm(rx * unit_scale), _r_mm(ry * unit_scale)))
                    local_ops.append(
                        GerberDrawOp(kind="region", polarity=polarity, contours_mm=(tuple(rot_pts_mm),))
                    )
                elif code == 21 and len(vals) >= 6:
                    w, h, cx, cy = abs(vals[2]), abs(vals[3]), vals[4], vals[5]
                    rot = vals[6] if len(vals) >= 7 else 0.0
                    hw, hh = w * 0.5, h * 0.5
                    rot_pts_mm = []
                    for px0, py0 in (
                        (cx - hw, cy - hh),
                        (cx + hw, cy - hh),
                        (cx + hw, cy + hh),
                        (cx - hw, cy + hh),
                    ):
                        rx, ry = _rotate_macro_pt(px0, py0, rot)
                        if exposure != 0.0:
                            xs.append(rx)
                            ys.append(ry)
                        rot_pts_mm.append((_r_mm(rx * unit_scale), _r_mm(ry * unit_scale)))
                    local_ops.append(
                        GerberDrawOp(kind="region", polarity=polarity, contours_mm=(tuple(rot_pts_mm),))
                    )
                elif code == 22 and len(vals) >= 6:
                    w, h, lx, ly = abs(vals[2]), abs(vals[3]), vals[4], vals[5]
                    rot = vals[6] if len(vals) >= 7 else 0.0
                    rot_pts_mm = []
                    for px0, py0 in (
                        (lx, ly),
                        (lx + w, ly),
                        (lx + w, ly + h),
                        (lx, ly + h),
                    ):
                        rx, ry = _rotate_macro_pt(px0, py0, rot)
                        if exposure != 0.0:
                            xs.append(rx)
                            ys.append(ry)
                        rot_pts_mm.append((_r_mm(rx * unit_scale), _r_mm(ry * unit_scale)))
                    local_ops.append(
                        GerberDrawOp(kind="region", polarity=polarity, contours_mm=(tuple(rot_pts_mm),))
                    )
                elif code == 4 and len(vals) >= 5:
                    n_verts = int(round(vals[2]))
                    needed = 3 + 2 * (n_verts + 1)
                    if n_verts >= 3 and len(vals) >= needed:
                        rot = vals[needed] if len(vals) > needed else 0.0
                        rot_pts_mm = []
                        for idx in range(n_verts + 1):
                            px0 = vals[3 + 2 * idx]
                            py0 = vals[3 + 2 * idx + 1]
                            rx, ry = _rotate_macro_pt(px0, py0, rot)
                            if exposure != 0.0:
                                xs.append(rx)
                                ys.append(ry)
                            if idx < n_verts:
                                rot_pts_mm.append((_r_mm(rx * unit_scale), _r_mm(ry * unit_scale)))
                        if len(rot_pts_mm) >= 3:
                            local_ops.append(
                                GerberDrawOp(kind="region", polarity=polarity, contours_mm=(tuple(rot_pts_mm),))
                            )
                elif code == 5 and len(vals) >= 6:
                    n_verts = int(round(vals[2]))
                    cx, cy, dia = vals[3], vals[4], abs(vals[5])
                    rot = vals[6] if len(vals) >= 7 else 0.0
                    r = dia * 0.5
                    if n_verts >= 3:
                        rot_pts_mm = []
                        for k in range(n_verts):
                            ang = 2.0 * math.pi * k / n_verts
                            px0 = cx + r * math.cos(ang)
                            py0 = cy + r * math.sin(ang)
                            rx, ry = _rotate_macro_pt(px0, py0, rot)
                            if exposure != 0.0:
                                xs.append(rx)
                                ys.append(ry)
                            rot_pts_mm.append((_r_mm(rx * unit_scale), _r_mm(ry * unit_scale)))
                        local_ops.append(
                            GerberDrawOp(kind="region", polarity=polarity, contours_mm=(tuple(rot_pts_mm),))
                        )
        except (ValueError, SyntaxError, ZeroDivisionError):
            continue

        if xs and ys:
            min_x_mm = min(xs) * unit_scale
            max_x_mm = max(xs) * unit_scale
            min_y_mm = min(ys) * unit_scale
            max_y_mm = max(ys) * unit_scale
            w_mm = max(1e-4, _r_mm(max_x_mm - min_x_mm))
            h_mm = max(1e-4, _r_mm(max_y_mm - min_y_mm))
            cx_off_mm = _r_mm(0.5 * (min_x_mm + max_x_mm))
            cy_off_mm = _r_mm(0.5 * (min_y_mm + max_y_mm))
            area_mm2 = _compute_macro_area_mm2(local_ops, min_x_mm, min_y_mm, max_x_mm, max_y_mm)
            macro_apertures[dcode] = (w_mm, h_mm, "macro")
            macro_meta[dcode] = (cx_off_mm, cy_off_mm, area_mm2)
            if local_ops:
                macro_local_ops[dcode] = local_ops
    return macro_apertures, macro_local_ops, macro_meta


def _parse_macro_apertures_detailed(
    text: str,
    unit_scale: float,
) -> tuple[dict[int, tuple[float, float, str]], dict[int, list[GerberDrawOp]]]:
    macro_apertures, macro_local_ops, _ = _parse_macro_apertures_detailed_with_meta(text, unit_scale)
    return macro_apertures, macro_local_ops


def _parse_macro_apertures(text: str, unit_scale: float) -> dict[int, tuple[float, float, str]]:
    """Pure-Python bounding box evaluator for Gerber %AM aperture macros."""
    macro_apertures, _ = _parse_macro_apertures_detailed(text, unit_scale)
    return macro_apertures


def _shape_area_mm2(w_mm: float, h_mm: float, shape: str) -> float | None:
    if w_mm <= 0.0 or h_mm <= 0.0:
        return None
    if shape == "circle":
        return _r_mm(math.pi * (w_mm * 0.5) ** 2)
    if shape == "rect":
        return _r_mm(w_mm * h_mm)
    if shape == "oval":
        r = min(w_mm, h_mm) * 0.5
        return _r_mm(math.pi * r * r + abs(w_mm - h_mm) * min(w_mm, h_mm))
    return None


def _contour_area(pts: list[tuple[float, float]]) -> float:
    if len(pts) < 3:
        return 0.0
    area = 0.0
    n = len(pts)
    for idx in range(n):
        x0, y0 = pts[idx]
        x1, y1 = pts[(idx + 1) % n]
        area += x0 * y1 - x1 * y0
    return abs(area) * 0.5


def _tessellate_arc_pts(
    start: tuple[float, float],
    end: tuple[float, float],
    center: tuple[float, float],
    radius: float,
    direction: str,
    steps_per_90deg: int = 12,
) -> list[tuple[float, float]]:
    cx, cy = center
    a0 = math.atan2(start[1] - cy, start[0] - cx)
    a1 = math.atan2(end[1] - cy, end[0] - cx)
    delta = a1 - a0
    if direction == "ccw":
        while delta <= 1e-9:
            delta += 2.0 * math.pi
    else:
        while delta >= -1e-9:
            delta -= 2.0 * math.pi
    n_steps = max(2, int(math.ceil(abs(delta) / (math.pi / 2.0) * steps_per_90deg)))
    pts: list[tuple[float, float]] = []
    for idx in range(1, n_steps):
        ang = a0 + delta * (idx / n_steps)
        pts.append((cx + radius * math.cos(ang), cy + radius * math.sin(ang)))
    pts.append(end)
    return pts


def _detect_gerber_image_polarity(text: str) -> str:
    """Detect copper Gerber image polarity ('POS' or 'NEG') from X2 FilePolarity and %IPNEG/%IPPOS."""
    x2_polarity: str | None = None
    ip_polarity: str | None = None
    for ext_m in re.finditer(r"%([^%]*)%", text, re.DOTALL):
        for raw_sub in ext_m.group(1).split("*"):
            sub = raw_sub.strip()
            if not sub:
                continue
            upper = sub.upper()
            if upper == "IPNEG":
                ip_polarity = "NEG"
            elif upper == "IPPOS":
                ip_polarity = "POS"
            elif re.match(r"^TF\.FILEPOLARITY\s*,\s*NEGATIVE$", upper):
                x2_polarity = "NEG"
            elif re.match(r"^TF\.FILEPOLARITY\s*,\s*POSITIVE$", upper):
                x2_polarity = "POS"
    if x2_polarity is not None:
        return x2_polarity
    return ip_polarity or "POS"


def parse_gerber_geometry(
    text: str,
    *,
    use_gerbonara_path: Path | None = None,
) -> tuple[
    str,
    list[OutlineSegment],
    list[GerberFlash],
    tuple[float, float, float, float] | None,
]:
    """Pure-Python RS-274X parser (macros, %LPD/%LPC, G36/G37) with optional gerbonara fallback."""
    unit, segments, flashes, bbox, _ = parse_gerber_full(
        text,
        use_gerbonara_path=use_gerbonara_path,
        collect_draw_ops=False,
    )
    return unit, segments, flashes, bbox


def parse_gerber_full(
    text: str,
    *,
    use_gerbonara_path: Path | None = None,
    collect_draw_ops: bool = True,
) -> tuple[
    str,
    list[OutlineSegment],
    list[GerberFlash],
    tuple[float, float, float, float] | None,
    list[GerberDrawOp],
]:
    """Parse RS-274X Gerber into segments, flashes, bbox, and ordered DARK/CLEAR draw ops."""
    unit = "inch" if "%MOIN*" in text else "mm"
    unit_scale = 25.4 if unit == "inch" else 1.0

    fs_match = GERBER_FS_RE.search(text)
    if fs_match:
        zero_mode = fs_match.group(1)
        coord_mode = fs_match.group(2)
        x_int, x_dec = int(fs_match.group(3)), int(fs_match.group(4))
        y_int, y_dec = int(fs_match.group(5)), int(fs_match.group(6))
    else:
        zero_mode = "L"
        coord_mode = "A"
        x_int, x_dec = 4, 5
        y_int, y_dec = 4, 5

    apertures = _parse_standard_apertures(text, unit_scale)
    has_macro = "%AM" in text
    pure_macros, macro_local_ops, macro_meta = (
        _parse_macro_apertures_detailed_with_meta(text, unit_scale) if has_macro else ({}, {}, {})
    )
    aperture_local_ops: dict[int, list[GerberDrawOp]] = (
        {**_parse_standard_aperture_draw_ops(text, unit_scale), **macro_local_ops}
        if collect_draw_ops
        else {}
    )

    # Optional gerbonara fallback ONLY when an %ADD macro wasn't resolved in pure Python
    gerbonara_macros: dict[int, tuple[float, float, str]] = {}
    if has_macro and use_gerbonara_path is not None and use_gerbonara_path.is_file():
        macro_dcodes = {
            int(m.group(1))
            for m in GERBER_ADD_ANY_RE.finditer(text)
            if m.group(2).strip() not in {"C", "R", "O", "P"}
        }
        unresolved = macro_dcodes - set(apertures.keys()) - set(pure_macros.keys())
        if unresolved:
            try:
                from gerbonara import GerberFile as GerbonaraFile  # type: ignore

                gf = GerbonaraFile.open(use_gerbonara_path)
                for obj in gf.objects:
                    ap = getattr(obj, "aperture", None)
                    orig_num = getattr(ap, "original_number", None)
                    if orig_num is not None and int(orig_num) in unresolved and int(orig_num) not in gerbonara_macros:
                        bb = ap.bounding_box() if hasattr(ap, "bounding_box") else None
                        if bb is not None:
                            (bx0, by0), (bx1, by1) = bb
                            # gerbonara Aperture.bounding_box() already returns mm
                            gerbonara_macros[int(orig_num)] = (
                                max(1e-4, _r_mm(abs(bx1 - bx0))),
                                max(1e-4, _r_mm(abs(by1 - by0))),
                                "macro",
                            )
            except Exception:
                pass

    all_apertures = {**gerbonara_macros, **pure_macros, **apertures}

    segments: list[OutlineSegment] = []
    flashes: list[GerberFlash] = []
    draw_ops: list[GerberDrawOp] = []
    min_x, min_y = float("inf"), float("inf")
    max_x, max_y = float("-inf"), float("-inf")

    def _expand_bbox(x0: float, y0: float, x1: float, y1: float) -> None:
        nonlocal min_x, min_y, max_x, max_y
        min_x = min(min_x, x0, x1)
        min_y = min(min_y, y0, y1)
        max_x = max(max_x, x0, x1)
        max_y = max(max_y, y0, y1)

    cur_x = 0.0
    cur_y = 0.0
    interp_mode = 1  # 1=linear, 2=cw arc, 3=ccw arc
    multi_quadrant = True
    cur_dcode = 10
    last_d_op: int | None = None
    polarity_dark = True
    in_region = False
    region_contours: list[list[tuple[float, float]]] = []
    cur_contour: list[tuple[float, float]] = []

    def _emit_flash_draw_ops(cx: float, cy: float, w_mm: float, h_mm: float, sh: str) -> None:
        if not collect_draw_ops:
            return
        local_ops = aperture_local_ops.get(cur_dcode)
        if local_ops:
            if not polarity_dark and any(lop.polarity == "CLEAR" for lop in local_ops):
                shifted_ops: list[GerberDrawOp] = []
                for lop in local_ops:
                    if lop.kind == "region":
                        shifted_ops.append(
                            GerberDrawOp(
                                kind="region",
                                polarity=lop.polarity,
                                contours_mm=tuple(
                                    tuple((_r_mm(cx + px), _r_mm(cy + py)) for px, py in contour)
                                    for contour in lop.contours_mm
                                ),
                            )
                        )
                    else:
                        shifted_ops.append(
                            GerberDrawOp(
                                kind=lop.kind,
                                polarity=lop.polarity,
                                x0_mm=_r_mm(cx + lop.x0_mm),
                                y0_mm=_r_mm(cy + lop.y0_mm),
                                width_mm=lop.width_mm,
                                height_mm=lop.height_mm,
                                shape=lop.shape,
                            )
                        )
                draw_ops.append(
                    GerberDrawOp(
                        kind="composite",
                        polarity="CLEAR",
                        x0_mm=_r_mm(cx),
                        y0_mm=_r_mm(cy),
                        width_mm=w_mm,
                        height_mm=h_mm,
                        shape="macro",
                        sub_ops=tuple(shifted_ops),
                    )
                )
                return
            for lop in local_ops:
                if not polarity_dark:
                    if lop.polarity == "CLEAR":
                        continue
                    eff_pol = "CLEAR"
                else:
                    eff_pol = lop.polarity
                if lop.kind == "region":
                    draw_ops.append(
                        GerberDrawOp(
                            kind="region",
                            polarity=eff_pol,
                            contours_mm=tuple(
                                tuple((_r_mm(cx + px), _r_mm(cy + py)) for px, py in contour)
                                for contour in lop.contours_mm
                            ),
                        )
                    )
                else:
                    draw_ops.append(
                        GerberDrawOp(
                            kind=lop.kind,
                            polarity=eff_pol,
                            x0_mm=_r_mm(cx + lop.x0_mm),
                            y0_mm=_r_mm(cy + lop.y0_mm),
                            width_mm=lop.width_mm,
                            height_mm=lop.height_mm,
                            shape=lop.shape,
                        )
                    )
            return
        draw_ops.append(
            GerberDrawOp(
                kind="flash",
                polarity="DARK" if polarity_dark else "CLEAR",
                x0_mm=_r_mm(cx),
                y0_mm=_r_mm(cy),
                width_mm=w_mm,
                height_mm=h_mm,
                shape=sh,
            )
        )

    def _emit_region_flash() -> None:
        if len(cur_contour) >= 3:
            region_contours.append(list(cur_contour))
        if not region_contours:
            return
        if collect_draw_ops:
            draw_ops.append(
                GerberDrawOp(
                    kind="region",
                    polarity="DARK" if polarity_dark else "CLEAR",
                    contours_mm=tuple(
                        tuple((_r_mm(pt[0]), _r_mm(pt[1])) for pt in contour)
                        for contour in region_contours
                    ),
                )
            )
        if not polarity_dark:
            return
        all_pts = [pt for contour in region_contours for pt in contour]
        if not all_pts:
            return
        xs = [pt[0] for pt in all_pts]
        ys = [pt[1] for pt in all_pts]
        rx0, ry0, rx1, ry1 = min(xs), min(ys), max(xs), max(ys)
        cx = (rx0 + rx1) * 0.5
        cy = (ry0 + ry1) * 0.5
        rw = max(1e-4, _r_mm(rx1 - rx0))
        rh = max(1e-4, _r_mm(ry1 - ry0))

        contour_infos: list[tuple[float, float, float, float, float]] = []
        for contour in region_contours:
            cxs = [pt[0] for pt in contour]
            cys = [pt[1] for pt in contour]
            contour_infos.append((_contour_area(contour), min(cxs), min(cys), max(cxs), max(cys)))
        contour_infos.sort(key=lambda item: item[0], reverse=True)
        if len(contour_infos) == 1:
            area = contour_infos[0][0]
        else:
            o_area, ox0, oy0, ox1, oy1 = contour_infos[0]
            all_nested = all(
                ix0 > ox0 + 1e-6 and iy0 > oy0 + 1e-6 and ix1 < ox1 - 1e-6 and iy1 < oy1 - 1e-6
                for _, ix0, iy0, ix1, iy1 in contour_infos[1:]
            )
            area = max(0.0, o_area - sum(info[0] for info in contour_infos[1:])) if all_nested else sum(
                info[0] for info in contour_infos
            )

        flashes.append(
            GerberFlash(
                x_mm=_r_mm(cx),
                y_mm=_r_mm(cy),
                width_mm=rw,
                height_mm=rh,
                shape="region",
                area_mm2=_r_mm(area),
            )
        )
        _expand_bbox(rx0, ry0, rx1, ry1)

    stripped = re.sub(r"G04[^*\r\n]*\*", "", text)
    stream_items: list[tuple[str, str]] = []
    pos = 0
    for ext_m in re.finditer(r"%([^%]*)%", stripped, re.DOTALL):
        chunk = stripped[pos : ext_m.start()]
        for raw_cmd in chunk.split("*"):
            c = raw_cmd.strip()
            if c:
                stream_items.append(("cmd", c))
        ext_body = ext_m.group(1).strip()
        if ext_body:
            stream_items.append(("ext", ext_body))
        pos = ext_m.end()
    tail_chunk = stripped[pos:]
    for raw_cmd in tail_chunk.split("*"):
        c = raw_cmd.strip()
        if c:
            stream_items.append(("cmd", c))

    for kind, item in stream_items:
        if kind == "ext":
            for ext_sub in item.split("*"):
                sub = ext_sub.strip()
                if sub == "LPC":
                    polarity_dark = False
                elif sub == "LPD":
                    polarity_dark = True
            continue

        cmd = item
        if cmd.startswith("M02"):
            continue
        if cmd == "G36":
            in_region = True
            region_contours = []
            cur_contour = []
            continue
        if cmd == "G37":
            _emit_region_flash()
            in_region = False
            region_contours = []
            cur_contour = []
            continue
        if cmd == "G74":
            multi_quadrant = False
            continue
        if cmd == "G75":
            multi_quadrant = True
            continue
        if cmd in {"G01", "G1"}:
            interp_mode = 1
            continue
        if cmd in {"G02", "G2"}:
            interp_mode = 2
            continue
        if cmd in {"G03", "G3"}:
            interp_mode = 3
            continue

        # Tool selection / modal prefix / standalone D03 (no coordinates)
        if "X" not in cmd and "Y" not in cmd and "I" not in cmd and "J" not in cmd:
            for prefix, val_str in GERBER_BLOCK_COORD_RE.findall(cmd):
                if prefix == "G":
                    gcode = int(val_str)
                    if gcode in {1, 2, 3}:
                        interp_mode = gcode
                    elif gcode == 36:
                        in_region = True
                        region_contours = []
                        cur_contour = []
                    elif gcode == 37:
                        _emit_region_flash()
                        in_region = False
                        region_contours = []
                        cur_contour = []
                    elif gcode == 74:
                        multi_quadrant = False
                    elif gcode == 75:
                        multi_quadrant = True
                elif prefix == "D":
                    dval = int(val_str)
                    if dval >= 10:
                        cur_dcode = dval
                    elif dval == 3 and (not in_region):
                        w_mm, h_mm, sh = all_apertures.get(cur_dcode, (0.0, 0.0, "unknown"))
                        _emit_flash_draw_ops(cur_x, cur_y, w_mm, h_mm, sh)
                        if polarity_dark:
                            flashes.append(
                                GerberFlash(
                                    x_mm=_r_mm(cur_x),
                                    y_mm=_r_mm(cur_y),
                                    width_mm=w_mm,
                                    height_mm=h_mm,
                                    shape=sh,
                                    area_mm2=_shape_area_mm2(w_mm, h_mm, sh),
                                )
                            )
                            _expand_bbox(
                                cur_x - w_mm * 0.5,
                                cur_y - h_mm * 0.5,
                                cur_x + w_mm * 0.5,
                                cur_y + h_mm * 0.5,
                            )
            continue

        tokens = GERBER_BLOCK_COORD_RE.findall(cmd)
        if not tokens:
            continue

        nx: float | None = None
        ny: float | None = None
        oi = 0.0
        oj = 0.0
        d_op: int | None = None
        g36_inline = False
        g37_inline = False
        for prefix, val_str in tokens:
            if prefix == "G":
                gcode = int(val_str)
                if gcode in {1, 2, 3}:
                    interp_mode = gcode
                elif gcode == 36:
                    g36_inline = True
                elif gcode == 37:
                    g37_inline = True
                elif gcode == 74:
                    multi_quadrant = False
                elif gcode == 75:
                    multi_quadrant = True
            elif prefix == "X":
                dx = _decode_gerber_coord(
                    val_str, zero_mode=zero_mode, int_digits=x_int, dec_digits=x_dec, unit_scale=unit_scale
                )
                nx = (cur_x + dx) if coord_mode == "I" else dx
            elif prefix == "Y":
                dy = _decode_gerber_coord(
                    val_str, zero_mode=zero_mode, int_digits=y_int, dec_digits=y_dec, unit_scale=unit_scale
                )
                ny = (cur_y + dy) if coord_mode == "I" else dy
            elif prefix == "I":
                oi = _decode_gerber_coord(
                    val_str, zero_mode=zero_mode, int_digits=x_int, dec_digits=x_dec, unit_scale=unit_scale
                )
            elif prefix == "J":
                oj = _decode_gerber_coord(
                    val_str, zero_mode=zero_mode, int_digits=y_int, dec_digits=y_dec, unit_scale=unit_scale
                )
            elif prefix == "D":
                dval = int(val_str)
                if dval >= 10:
                    cur_dcode = dval
                else:
                    d_op = dval

        if g36_inline and not in_region:
            in_region = True
            region_contours = []
            cur_contour = []

        if d_op in {1, 2, 3}:
            last_d_op = d_op
        elif d_op is None and (nx is not None or ny is not None) and last_d_op in {1, 2}:
            d_op = last_d_op

        tx = cur_x if nx is None else nx
        ty = cur_y if ny is None else ny

        if in_region:
            if d_op == 2:
                if len(cur_contour) >= 3:
                    region_contours.append(list(cur_contour))
                cur_contour = [(tx, ty)]
                cur_x, cur_y = tx, ty
            elif d_op == 1:
                if not cur_contour:
                    cur_contour = [(cur_x, cur_y)]
                if interp_mode == 1:
                    cur_contour.append((tx, ty))
                else:
                    clockwise = interp_mode == 2
                    if multi_quadrant:
                        cx, cy = cur_x + oi, cur_y + oj
                    else:
                        cx, cy = _resolve_single_quadrant_center(
                            cur_x, cur_y, tx, ty, abs(oi), abs(oj), clockwise
                        )
                    radius = math.hypot(cur_x - cx, cur_y - cy)
                    direction = "cw" if clockwise else "ccw"
                    cur_contour.extend(
                        _tessellate_arc_pts((cur_x, cur_y), (tx, ty), (cx, cy), radius, direction)
                    )
                cur_x, cur_y = tx, ty
            if g37_inline:
                _emit_region_flash()
                in_region = False
                region_contours = []
                cur_contour = []
            continue

        if d_op == 2:
            cur_x, cur_y = tx, ty
        elif d_op == 1:
            w_mm, h_mm, sh = all_apertures.get(cur_dcode, (0.0, 0.0, "circle"))
            stroke_w = max(w_mm, h_mm)
            pol = "DARK" if polarity_dark else "CLEAR"
            if interp_mode == 1:
                segments.append(
                    OutlineSegment(
                        type="line",
                        start_mm=(_r_mm(cur_x), _r_mm(cur_y)),
                        end_mm=(_r_mm(tx), _r_mm(ty)),
                    )
                )
                if collect_draw_ops:
                    draw_ops.append(
                        GerberDrawOp(
                            kind="line",
                            polarity=pol,
                            x0_mm=_r_mm(cur_x),
                            y0_mm=_r_mm(cur_y),
                            x1_mm=_r_mm(tx),
                            y1_mm=_r_mm(ty),
                            width_mm=stroke_w,
                            shape=sh,
                        )
                    )
                _expand_bbox(cur_x, cur_y, tx, ty)
            else:
                clockwise = interp_mode == 2
                if multi_quadrant:
                    cx, cy = cur_x + oi, cur_y + oj
                else:
                    cx, cy = _resolve_single_quadrant_center(
                        cur_x, cur_y, tx, ty, abs(oi), abs(oj), clockwise
                    )
                radius = math.hypot(cur_x - cx, cur_y - cy)
                direction = "cw" if clockwise else "ccw"
                segments.append(
                    OutlineSegment(
                        type="arc",
                        start_mm=(_r_mm(cur_x), _r_mm(cur_y)),
                        end_mm=(_r_mm(tx), _r_mm(ty)),
                        center_mm=(_r_mm(cx), _r_mm(cy)),
                        radius_mm=_r_mm(radius),
                        direction=direction,
                    )
                )
                if collect_draw_ops:
                    arc_pts = [(cur_x, cur_y)] + _tessellate_arc_pts(
                        (cur_x, cur_y), (tx, ty), (cx, cy), radius, direction
                    )
                    draw_ops.append(
                        GerberDrawOp(
                            kind="arc",
                            polarity=pol,
                            width_mm=stroke_w,
                            shape=sh,
                            points_mm=tuple((_r_mm(px), _r_mm(py)) for px, py in arc_pts),
                        )
                    )
                ax0, ay0, ax1, ay1 = _arc_bbox(
                    (cur_x, cur_y), (tx, ty), (cx, cy), radius, direction
                )
                _expand_bbox(ax0, ay0, ax1, ay1)
            cur_x, cur_y = tx, ty
        elif d_op == 3:
            cur_x, cur_y = tx, ty
            w_mm, h_mm, sh = all_apertures.get(cur_dcode, (0.0, 0.0, "unknown"))
            _emit_flash_draw_ops(cur_x, cur_y, w_mm, h_mm, sh)
            if polarity_dark:
                if cur_dcode in macro_meta:
                    cx_off_mm, cy_off_mm, m_area = macro_meta[cur_dcode]
                    fx_mm = cur_x + cx_off_mm
                    fy_mm = cur_y + cy_off_mm
                    fl_area = m_area
                else:
                    fx_mm = cur_x
                    fy_mm = cur_y
                    fl_area = _shape_area_mm2(w_mm, h_mm, sh)
                flashes.append(
                    GerberFlash(
                        x_mm=_r_mm(fx_mm),
                        y_mm=_r_mm(fy_mm),
                        width_mm=w_mm,
                        height_mm=h_mm,
                        shape=sh,
                        area_mm2=fl_area,
                    )
                )
                _expand_bbox(fx_mm - w_mm * 0.5, fy_mm - h_mm * 0.5, fx_mm + w_mm * 0.5, fy_mm + h_mm * 0.5)

    bbox = None
    if min_x < float("inf"):
        bbox = (_r_mm(min_x), _r_mm(min_y), _r_mm(max_x), _r_mm(max_y))
    return unit, segments, flashes, bbox, draw_ops


def _parse_excellon_coord(
    token: str,
    *,
    unit: str,
    zero_mode: str,
    dec_digits: int,
    int_digits: int,
) -> float:
    if "." in token:
        val = float(token)
    else:
        sign = -1.0 if token.startswith("-") else 1.0
        digits = token.lstrip("+-")
        total = int_digits + dec_digits
        if zero_mode == "L":
            # LZ (leading zeros present, trailing omitted): pad right
            digits = digits.ljust(total, "0")
        else:
            # TZ (trailing zeros present, leading omitted): pad left
            digits = digits.rjust(total, "0")
        val = sign * (int(digits) / (10**dec_digits))
    if unit == "inch":
        val *= 25.4
    return round(val, 5)


def parse_excellon_drills(
    path: Path,
    *,
    is_plated: bool,
    source_name: str,
) -> tuple[str, list[DrillHole]]:
    """Parse an Excellon drill file including T01 tool mapping and G85 slots."""
    text = path.read_text(encoding="utf-8", errors="replace")
    unit = "mm"
    unit_explicit = False
    zero_mode = "T"
    int_digits, dec_digits = 4, 5
    has_file_format = False
    tools: dict[int, float] = {}
    raw_tool_vals: dict[int, float] = {}
    current_tool: int | None = None
    cur_x = 0.0
    cur_y = 0.0
    holes: list[DrillHole] = []

    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        upper = ln.upper()
        if upper.startswith(";"):
            m_ff = re.search(r"FILE_FORMAT\s*=\s*(\d+)\s*:\s*(\d+)", upper)
            if m_ff:
                int_digits = int(m_ff.group(1))
                dec_digits = int(m_ff.group(2))
                has_file_format = True
            continue
        # Strip inline semicolon comments on non-comment lines
        if ";" in ln:
            ln = ln.split(";", 1)[0].strip()
            if not ln:
                continue
            upper = ln.upper()
        if upper == "M30" or upper.startswith("M30 "):
            break
        if upper.startswith("METRIC") or re.match(r"^M71(?:\b|,|$)", upper):
            unit = "mm"
            unit_explicit = True
            if not has_file_format:
                int_digits, dec_digits = 3, 3
            if "TZ" in upper:
                zero_mode = "T"
            elif "LZ" in upper:
                zero_mode = "L"
            m_fmt = re.search(r"(0+)\.(0+)", upper)
            if m_fmt:
                int_digits = len(m_fmt.group(1))
                dec_digits = len(m_fmt.group(2))
                has_file_format = True
            continue
        if upper.startswith("INCH") or re.match(r"^M72(?:\b|,|$)", upper):
            prev_unit = unit
            unit = "inch"
            if not has_file_format:
                int_digits, dec_digits = 2, 4
            if "TZ" in upper:
                zero_mode = "T"
            elif "LZ" in upper:
                zero_mode = "L"
            m_fmt = re.search(r"(0+)\.(0+)", upper)
            if m_fmt:
                int_digits = len(m_fmt.group(1))
                dec_digits = len(m_fmt.group(2))
                has_file_format = True
            if not unit_explicit and prev_unit != "inch" and raw_tool_vals:
                for tk, tv in raw_tool_vals.items():
                    tools[tk] = round(tv * 25.4, 5)
            unit_explicit = True
            continue

        m_tool = EXCELLON_TOOL_RE.match(ln)
        if m_tool:
            t_num = int(m_tool.group(1))
            raw_dia = float(m_tool.group(2))
            raw_tool_vals[t_num] = raw_dia
            dia = raw_dia * 25.4 if unit == "inch" else raw_dia
            tools[t_num] = round(dia, 5)
            continue

        m_sel = EXCELLON_TOOL_SELECT_RE.match(upper)
        if m_sel and "X" not in upper and "Y" not in upper:
            current_tool = int(m_sel.group(1))
            continue

        # Support combined tool/mode prefix on coordinate lines (e.g. T01X10Y20, G05X10Y20)
        hit_upper = upper
        m_inline_tool = re.match(r"^T0*(\d+)\s*(?=[XYG])", hit_upper)
        if m_inline_tool:
            current_tool = int(m_inline_tool.group(1))
            hit_upper = hit_upper[m_inline_tool.end() :].strip()
        if hit_upper.startswith("G05") and len(hit_upper) > 3 and hit_upper[3] in "XY ":
            hit_upper = hit_upper[3:].strip()

        dia = tools.get(current_tool or -1, 0.0)
        if "G85" in hit_upper:
            m_g85 = EXCELLON_G85_RE.match(hit_upper)
            if m_g85:
                sx = (
                    _parse_excellon_coord(m_g85.group(1), unit=unit, zero_mode=zero_mode, dec_digits=dec_digits, int_digits=int_digits)
                    if m_g85.group(1) is not None
                    else cur_x
                )
                sy = (
                    _parse_excellon_coord(m_g85.group(2), unit=unit, zero_mode=zero_mode, dec_digits=dec_digits, int_digits=int_digits)
                    if m_g85.group(2) is not None
                    else cur_y
                )
                ex = (
                    _parse_excellon_coord(m_g85.group(3), unit=unit, zero_mode=zero_mode, dec_digits=dec_digits, int_digits=int_digits)
                    if m_g85.group(3) is not None
                    else sx
                )
                ey = (
                    _parse_excellon_coord(m_g85.group(4), unit=unit, zero_mode=zero_mode, dec_digits=dec_digits, int_digits=int_digits)
                    if m_g85.group(4) is not None
                    else sy
                )
                cur_x, cur_y = ex, ey
                mx = _r_mm((sx + ex) * 0.5)
                my = _r_mm((sy + ey) * 0.5)
                slot_len = _r_mm(math.hypot(ex - sx, ey - sy) + dia)
                holes.append(
                    DrillHole(
                        x_mm=mx,
                        y_mm=my,
                        diameter_mm=_r_mm(dia),
                        is_plated=is_plated,
                        is_slot=True,
                        slot_length_mm=slot_len,
                        start_mm=(_r_mm(sx), _r_mm(sy)),
                        end_mm=(_r_mm(ex), _r_mm(ey)),
                        source_file=source_name,
                    )
                )
            continue

        if hit_upper.startswith("X") or hit_upper.startswith("Y"):
            m_xy = EXCELLON_HIT_RE.match(hit_upper)
            if m_xy:
                if m_xy.group(1) is not None:
                    cur_x = _parse_excellon_coord(
                        m_xy.group(1), unit=unit, zero_mode=zero_mode, dec_digits=dec_digits, int_digits=int_digits
                    )
                if m_xy.group(2) is not None:
                    cur_y = _parse_excellon_coord(
                        m_xy.group(2), unit=unit, zero_mode=zero_mode, dec_digits=dec_digits, int_digits=int_digits
                    )
                holes.append(
                    DrillHole(
                        x_mm=_r_mm(cur_x),
                        y_mm=_r_mm(cur_y),
                        diameter_mm=_r_mm(dia),
                        is_plated=is_plated,
                        is_slot=False,
                        slot_length_mm=0.0,
                        source_file=source_name,
                    )
                )

    return unit, holes


def _norm_header_cell(raw: Any) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    return _HEADER_UNIT_SUFFIX_RE.sub("", txt).strip().lower()


def _find_header_row_idx(preview_rows: list[tuple[Any, ...]]) -> int:
    best_single = -1
    first_non_empty = 0
    found_non_empty = False
    for idx, row in enumerate(preview_rows[:20]):
        cells = [_norm_header_cell(c) for c in (row or ()) if c is not None and str(c).strip() != ""]
        if not cells:
            continue
        if not found_non_empty:
            first_non_empty = idx
            found_non_empty = True
        matches = sum(1 for cell in cells if cell in HEADER_KEYWORDS)
        if matches >= 2:
            return idx
        if matches == 1 and best_single == -1:
            best_single = idx
    return best_single if best_single != -1 else first_non_empty


def _read_table_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    if path.suffix.lower() == ".xlsx":
        try:
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        except Exception as exc:
            raise FabParseError(f"Failed to open XLSX table '{path.name}': {exc}") from exc
        try:
            ws = wb.active
            if ws is None:
                return [], []
            all_rows = list(ws.iter_rows(values_only=True))
            if not all_rows:
                return [], []
            header_idx = _find_header_row_idx(all_rows)
            raw_headers = all_rows[header_idx]
            headers = [str(h or "").strip() for h in raw_headers]
            records: list[dict[str, str]] = []
            for row in all_rows[header_idx + 1 :]:
                if row is None:
                    continue
                rec = {
                    headers[idx]: ("" if idx >= len(row) or row[idx] is None else str(row[idx]).strip())
                    for idx in range(len(headers))
                    if headers[idx]
                }
                if not rec or all(v == "" for v in rec.values()):
                    continue
                records.append(rec)
            return headers, records
        except Exception as exc:
            raise FabParseError(f"Failed to read XLSX table '{path.name}': {exc}") from exc
        finally:
            wb.close()

    raw_bytes = path.read_bytes()
    sample = raw_bytes[:256]
    looks_utf16_no_bom = (
        not raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff"))
        and len(sample) >= 4
        and sample.count(b"\x00") > len(sample) * 0.2
    )
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings: tuple[str, ...] = ("utf-16", "utf-8-sig", "utf-8", "gbk", "gb18030")
    elif looks_utf16_no_bom:
        even_nuls = sample[0::2].count(0)
        odd_nuls = sample[1::2].count(0)
        encodings = (
            ("utf-16-le", "utf-16-be", "utf-8-sig", "gbk", "gb18030")
            if odd_nuls >= even_nuls
            else ("utf-16-be", "utf-16-le", "utf-8-sig", "gbk", "gb18030")
        )
    else:
        encodings = ("utf-8-sig", "utf-8", "gbk", "gb18030", "utf-16")
    text = ""
    for enc in encodings:
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        text = raw_bytes.decode("utf-8", errors="replace")
    if "\x00" in text:
        text = text.replace("\x00", "")

    lines = text.splitlines()
    non_empty_lines = [ln for ln in lines if ln.strip()]
    delimiter = ""
    best_kw_score = 1
    for ln in non_empty_lines[:20]:
        for cand_delim in ("\t", ",", ";"):
            try:
                cells = [_norm_header_cell(c) for c in next(csv.reader([ln], delimiter=cand_delim), []) if c.strip()]
            except csv.Error:
                continue
            score = sum(1 for cell in cells if cell in HEADER_KEYWORDS)
            if score > best_kw_score:
                best_kw_score = score
                delimiter = cand_delim
    if not delimiter:
        first_non_empty = non_empty_lines[0] if non_empty_lines else ""
        delimiter = ","
        if first_non_empty.count("\t") > first_non_empty.count(","):
            delimiter = "\t"
        elif first_non_empty.count(";") > first_non_empty.count(",") and "," not in first_non_empty:
            delimiter = ";"

    try:
        all_rows = [tuple(r) for r in csv.reader(lines, delimiter=delimiter)]
    except csv.Error as exc:
        raise FabParseError(f"Failed to parse table '{path.name}': {exc}") from exc
    if not all_rows:
        return [], []
    header_idx = _find_header_row_idx(all_rows)
    headers = [str(h or "").strip() for h in all_rows[header_idx]]
    records = []
    for row in all_rows[header_idx + 1 :]:
        if not row:
            continue
        cleaned = {
            headers[idx]: ("" if idx >= len(row) else str(row[idx]).strip())
            for idx in range(len(headers))
            if headers[idx]
        }
        if not cleaned or all(v == "" for v in cleaned.values()):
            continue
        records.append(cleaned)
    return headers, records


def _pick_col(headers: list[str], candidates: tuple[str, ...]) -> str | None:
    lower_map = {h.strip().lower(): h for h in headers}
    for cand in candidates:
        if cand in lower_map:
            return lower_map[cand]
    stripped_map: dict[str, str] = {}
    for h in headers:
        norm = _HEADER_UNIT_SUFFIX_RE.sub("", h.strip()).strip().lower()
        stripped_map.setdefault(norm, h)
    for cand in candidates:
        if cand in stripped_map:
            return stripped_map[cand]
    return None


def _header_coord_unit(col_name: str | None) -> str:
    if not col_name:
        return "mm"
    m = re.search(r"[\(\[（【]\s*(mm|mil|in|inch)\s*[\)\]）】]", str(col_name), re.IGNORECASE)
    return m.group(1).lower() if m else "mm"


def _parse_coord_mm(raw: str | None, *, default_unit: str = "mm") -> float | None:
    if raw is None or not str(raw).strip():
        return None
    m = COORD_VALUE_RE.match(str(raw))
    if not m:
        return None
    val = float(m.group(1))
    unit = (m.group(2) or default_unit or "mm").lower()
    if unit == "mil":
        val *= 0.0254
    elif unit in {"in", "inch"}:
        val *= 25.4
    return _r_mm(val)


def _normalize_side(raw: str | None) -> str:
    val = (raw or "t").strip().lower()
    if (
        val in {"b", "bot", "bottom", "bottomlayer", "back", "b.cu", "b_cu", "2", "反面", "底层", "底面", "背面", "底部", "下层"}
        or "bot" in val
        or "底" in val
        or "背" in val
        or "反面" in val
    ):
        return "bottom"
    return "top"


def _parse_bom_file(path: Path) -> list[BomRow]:
    headers, rows = _read_table_rows(path)
    des_col = _pick_col(headers, ("designator", "designators", "comment_ref", "位号"))
    if not des_col:
        return []
    comment_col = _pick_col(headers, ("comment", "name", "器件名称"))
    value_col = _pick_col(headers, ("value", "值", "参数"))
    fp_col = _pick_col(headers, ("footprint", "package", "封装"))
    lcsc_col = _pick_col(headers, ("supplier part", "lcsc", "lcsc part", "立创编号", "商品编号"))
    mpn_col = _pick_col(headers, ("manufacturer part", "mpn", "型号"))
    qty_col = _pick_col(headers, ("quantity", "qty", "数量"))

    out: list[BomRow] = []
    for row_idx, row in enumerate(rows, start=1):
        tokens = [t.strip() for t in DESIGNATOR_SPLIT_RE.split(row.get(des_col, "")) if t.strip()]
        qty_raw = 1
        has_explicit_quantity = False
        if qty_col and row.get(qty_col):
            try:
                raw_val = float(row[qty_col])
                if raw_val.is_integer() and int(raw_val) >= 0:
                    qty_raw = int(raw_val)
                    has_explicit_quantity = True
                else:
                    qty_raw = int(raw_val)
            except ValueError:
                qty_raw = len(tokens) or 1
        lcsc_raw = row.get(lcsc_col, "").strip() if lcsc_col else ""
        for des in tokens:
            out.append(
                BomRow(
                    designator=des,
                    comment=row.get(comment_col, "") if comment_col else "",
                    value=row.get(value_col, "") if value_col else "",
                    footprint=row.get(fp_col, "") if fp_col else "",
                    lcsc_code=lcsc_raw or None,
                    manufacturer_part=row.get(mpn_col, "") if mpn_col else "",
                    quantity_raw=qty_raw,
                    row_index=row_idx,
                    row_designator_count=len(tokens),
                    has_explicit_quantity=has_explicit_quantity,
                )
            )
    return out


def _parse_cpl_file(path: Path) -> list[CplRow]:
    headers, rows = _read_table_rows(path)
    des_col = _pick_col(headers, ("designator", "ref", "位号"))
    if not des_col:
        return []
    fp_col = _pick_col(headers, ("footprint", "package", "封装"))
    mid_x_col = _pick_col(headers, ("mid x", "midx", "center-x", "centerx", "pos x", "posx", "x", "中心x", "中心点x", "x坐标"))
    mid_y_col = _pick_col(headers, ("mid y", "midy", "center-y", "centery", "pos y", "posy", "y", "中心y", "中心点y", "y坐标"))
    ref_x_col = _pick_col(headers, ("ref x",))
    ref_y_col = _pick_col(headers, ("ref y",))
    pad_x_col = _pick_col(headers, ("pad x",))
    pad_y_col = _pick_col(headers, ("pad y",))
    side_col = _pick_col(headers, ("layer", "side", "tb", "层", "面", "正反面"))
    rot_col = _pick_col(headers, ("rotation", "rot", "angle", "旋转", "角度", "旋转角度"))
    smd_col = _pick_col(headers, ("smd",))

    mid_x_unit = _header_coord_unit(mid_x_col)
    mid_y_unit = _header_coord_unit(mid_y_col)
    ref_x_unit = _header_coord_unit(ref_x_col)
    ref_y_unit = _header_coord_unit(ref_y_col)
    pad_x_unit = _header_coord_unit(pad_x_col)
    pad_y_unit = _header_coord_unit(pad_y_col)

    out: list[CplRow] = []
    for row in rows:
        des = row.get(des_col, "").strip()
        if not des:
            continue
        mx = _parse_coord_mm(row.get(mid_x_col) if mid_x_col else None, default_unit=mid_x_unit)
        my = _parse_coord_mm(row.get(mid_y_col) if mid_y_col else None, default_unit=mid_y_unit)
        if mx is None or my is None:
            continue
        rot = 0.0
        if rot_col and row.get(rot_col):
            rot_m = _ROT_VALUE_RE.match(row[rot_col])
            if rot_m:
                rot = _normalize_deg(float(rot_m.group(1)))
            else:
                rot = 0.0
        is_smd: bool | None = None
        if smd_col and row.get(smd_col):
            sval = row[smd_col].strip().lower()
            if sval in {"yes", "true", "1", "smd"}:
                is_smd = True
            elif sval in {"no", "false", "0"}:
                is_smd = False
        out.append(
            CplRow(
                designator=des,
                footprint=row.get(fp_col, "") if fp_col else "",
                mid_x_mm=mx,
                mid_y_mm=my,
                ref_x_mm=_parse_coord_mm(row.get(ref_x_col) if ref_x_col else None, default_unit=ref_x_unit),
                ref_y_mm=_parse_coord_mm(row.get(ref_y_col) if ref_y_col else None, default_unit=ref_y_unit),
                pad_x_mm=_parse_coord_mm(row.get(pad_x_col) if pad_x_col else None, default_unit=pad_x_unit),
                pad_y_mm=_parse_coord_mm(row.get(pad_y_col) if pad_y_col else None, default_unit=pad_y_unit),
                side=_normalize_side(row.get(side_col) if side_col else None),
                rotation_deg=rot,
                is_smd=is_smd,
            )
        )
    return out


def _consume_zip_budget(extracted: list[Path], dest_dir: Path, budget: list[int]) -> None:
    spent_bytes = sum(p.stat().st_size for p in extracted if p.is_file())
    spent_entries = sum(1 for _ in dest_dir.rglob("*"))
    budget[0] -= spent_bytes
    budget[1] -= spent_entries
    if budget[0] < 0 or budget[1] < 0:
        raise UnsafeArchiveError("Cumulative archive extraction budget exceeded.")


def _collect_fab_files(
    scan_root: Path,
    nested_root: Path,
    prefix: str = "",
    depth: int = 0,
    counter: list[int] | None = None,
    budget: list[int] | None = None,
) -> list[tuple[str, Path]]:
    if counter is None:
        counter = [0]
    if budget is None:
        budget = [200 * 1024 * 1024, 2000]
    collected: list[tuple[str, Path]] = []
    for file_path in sorted(scan_root.rglob("*")):
        if not file_path.is_file():
            continue
        rel = file_path.relative_to(scan_root).as_posix()
        full_rel = f"{prefix}/{rel}" if prefix else rel
        if file_path.suffix.lower() == ".zip" and depth < 2:
            if budget[0] <= 0 or budget[1] <= 0:
                raise UnsafeArchiveError("Cumulative archive extraction budget exceeded.")
            counter[0] += 1
            dest_dir = nested_root / f"zip_{counter[0]}_{file_path.stem}"
            extracted = safe_extract_zip(
                file_path,
                dest_dir,
                max_total_bytes=budget[0],
                max_files=budget[1],
            )
            _consume_zip_budget(extracted, dest_dir, budget)
            collected.extend(
                _collect_fab_files(
                    dest_dir,
                    nested_root,
                    prefix=full_rel,
                    depth=depth + 1,
                    counter=counter,
                    budget=budget,
                )
            )
            continue
        collected.append((full_rel, file_path))
    return collected


def _outline_points_from_segments(segments: list[OutlineSegment]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for seg in segments:
        if not pts:
            pts.append(seg.start_mm)
        if seg.type == "arc" and seg.center_mm is not None and seg.radius_mm is not None:
            cx, cy = seg.center_mm
            a0 = math.atan2(seg.start_mm[1] - cy, seg.start_mm[0] - cx)
            a1 = math.atan2(seg.end_mm[1] - cy, seg.end_mm[0] - cx)
            delta = a1 - a0
            if seg.direction == "ccw":
                while delta <= 1e-9:
                    delta += 2.0 * math.pi
            else:
                while delta >= -1e-9:
                    delta -= 2.0 * math.pi
            n_steps = max(2, int(math.ceil(abs(delta) / (math.pi / 2.0) * 12)))
            for idx in range(1, n_steps):
                ang = a0 + delta * (idx / n_steps)
                pts.append((_r_mm(cx + seg.radius_mm * math.cos(ang)), _r_mm(cy + seg.radius_mm * math.sin(ang))))
        pts.append(seg.end_mm)
    return pts


def load_fabrication_package(
    package_path: Path,
    *,
    layer_patterns_path: Path | None = None,
) -> ParsedFabPackage:
    """Safely inspect and parse a manufacturing directory or .zip archive into structured data."""
    resolved = package_path.resolve()
    if not resolved.exists():
        raise FabParseError(f"Fabrication package does not exist: {resolved}")

    patterns_cfg = _load_layer_patterns(layer_patterns_path)
    sha_before = compute_path_sha256(resolved)

    files_index: dict[str, Any] = {
        "top_copper": None,
        "bottom_copper": None,
        "inner_coppers": [],
        "top_mask": None,
        "bottom_mask": None,
        "top_paste": None,
        "bottom_paste": None,
        "outline": None,
        "drill_pth": None,
        "drill_npth": None,
        "cpl_file": None,
        "bom_file": None,
    }
    classified_files: dict[str, list[str]] = {}
    silkscreen_files: dict[str, str | None] = {
        "top_silkscreen": None,
        "bottom_silkscreen": None,
    }
    silkscreen_ops_by_layer: dict[str, list[GerberDrawOp]] = {}
    flashes_by_layer: dict[str, list[GerberFlash]] = {
        "top_mask": [],
        "bottom_mask": [],
        "top_paste": [],
        "bottom_paste": [],
    }
    copper_ops_by_layer: dict[str, list[GerberDrawOp]] = {}
    copper_polarity_by_layer: dict[str, str] = {}
    copper_bboxes_mm: dict[str, tuple[float, float, float, float]] = {}
    inner_copper_raw: dict[str, tuple[list[GerberDrawOp], tuple[float, float, float, float] | None]] = {}
    inner_copper_polarity_raw: dict[str, str] = {}
    inner_copper_heads: dict[str, str] = {}
    outline_segments: list[OutlineSegment] = []
    outline_points: list[tuple[float, float]] = []
    outline_bbox_mm: tuple[float, float, float, float] | None = None
    drills_pth: list[DrillHole] = []
    drills_pth_via_pending: list[DrillHole] = []
    drills_npth: list[DrillHole] = []
    bom_rows: list[BomRow] = []
    cpl_rows: list[CplRow] = []
    units_seen: list[str] = []

    with tempfile.TemporaryDirectory(prefix="jlc_fab_parse_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        nested_root = tmp_path / "_nested"
        budget = [200 * 1024 * 1024, 2000]
        if resolved.is_file():
            if resolved.suffix.lower() != ".zip":
                raise FabParseError(f"Unsupported fabrication package format: {resolved}")
            top_root = tmp_path / "_top"
            extracted = safe_extract_zip(
                resolved,
                top_root,
                max_total_bytes=budget[0],
                max_files=budget[1],
            )
            _consume_zip_budget(extracted, top_root, budget)
        else:
            top_root = resolved

        collected = _collect_fab_files(top_root, nested_root, budget=budget)
        inner_copper_candidates: list[str] = []

        for rel, file_path in collected:
            head = ""
            if file_path.suffix.lower() not in {".xlsx", ".png", ".jpg", ".pdf", ".zip"}:
                head = file_path.read_text(encoding="utf-8", errors="replace")[:4096]
            role = _classify_fab_file(rel, head, patterns_cfg)
            classified_files.setdefault(role, []).append(rel)

            if role in {
                "top_copper",
                "bottom_copper",
                "top_mask",
                "bottom_mask",
                "top_paste",
                "bottom_paste",
                "outline",
            }:
                if files_index[role] is None:
                    files_index[role] = rel
            elif role in {"top_silkscreen", "bottom_silkscreen"}:
                if silkscreen_files[role] is None:
                    silkscreen_files[role] = rel
                    side_key = "top" if role == "top_silkscreen" else "bottom"
                    try:
                        silk_text = file_path.read_text(encoding="utf-8", errors="replace")
                        _, _, _, _, silk_ops = parse_gerber_full(
                            silk_text, use_gerbonara_path=file_path
                        )
                        silkscreen_ops_by_layer[side_key] = silk_ops
                    except Exception:
                        pass
            elif role == "inner_copper":
                inner_copper_candidates.append(rel)
                inner_copper_heads[rel] = head
            elif role == "drill_pth" and files_index["drill_pth"] is None:
                files_index["drill_pth"] = rel
            elif role == "drill_npth" and files_index["drill_npth"] is None:
                files_index["drill_npth"] = rel
            elif role == "bom_file" and files_index["bom_file"] is None:
                files_index["bom_file"] = rel
            elif role == "cpl_file" and files_index["cpl_file"] is None:
                files_index["cpl_file"] = rel

            if role == "outline":
                text = file_path.read_text(encoding="utf-8", errors="replace")
                unit, segs, _, bbox = parse_gerber_geometry(text, use_gerbonara_path=file_path)
                units_seen.append(unit)
                if not outline_segments:
                    outline_segments = segs
                    outline_points = _outline_points_from_segments(segs)
                    outline_bbox_mm = bbox
            elif role in {"top_copper", "bottom_copper", "inner_copper"}:
                if role == "top_copper" and "top" in copper_ops_by_layer:
                    continue
                if role == "bottom_copper" and "bottom" in copper_ops_by_layer:
                    continue
                if role == "inner_copper" and rel in inner_copper_raw:
                    continue
                text = file_path.read_text(encoding="utf-8", errors="replace")
                img_pol = _detect_gerber_image_polarity(text)
                unit, _, _, bbox, draw_ops = parse_gerber_full(
                    text, use_gerbonara_path=file_path, collect_draw_ops=True
                )
                units_seen.append(unit)
                if role == "top_copper":
                    copper_ops_by_layer["top"] = draw_ops
                    copper_polarity_by_layer["top"] = img_pol
                    if bbox is not None:
                        copper_bboxes_mm["top"] = bbox
                elif role == "bottom_copper":
                    copper_ops_by_layer["bottom"] = draw_ops
                    copper_polarity_by_layer["bottom"] = img_pol
                    if bbox is not None:
                        copper_bboxes_mm["bottom"] = bbox
                elif role == "inner_copper":
                    inner_copper_raw[rel] = (draw_ops, bbox)
                    inner_copper_polarity_raw[rel] = img_pol
            elif role in {"top_mask", "bottom_mask", "top_paste", "bottom_paste"}:
                text = file_path.read_text(encoding="utf-8", errors="replace")
                unit, _, flashes, _ = parse_gerber_geometry(text, use_gerbonara_path=file_path)
                units_seen.append(unit)
                if not flashes_by_layer[role]:
                    flashes_by_layer[role] = flashes
            elif role == "drill_pth":
                unit, holes = parse_excellon_drills(file_path, is_plated=True, source_name=rel)
                units_seen.append(unit)
                drills_pth.extend(holes)
            elif role == "drill_pth_via":
                unit, holes = parse_excellon_drills(file_path, is_plated=True, source_name=rel)
                units_seen.append(unit)
                drills_pth_via_pending.extend(holes)
            elif role == "drill_npth":
                unit, holes = parse_excellon_drills(file_path, is_plated=False, source_name=rel)
                units_seen.append(unit)
                drills_npth.extend(holes)
            elif role == "drill_unknown":
                head_upper = head.upper()
                if "NON_PLATED" in head_upper or "NONPLATED" in head_upper:
                    unit, holes = parse_excellon_drills(file_path, is_plated=False, source_name=rel)
                    units_seen.append(unit)
                    drills_npth.extend(holes)
                    if files_index["drill_npth"] is None:
                        files_index["drill_npth"] = rel
                else:
                    unit, holes = parse_excellon_drills(file_path, is_plated=True, source_name=rel)
                    units_seen.append(unit)
                    drills_pth.extend(holes)
                    if files_index["drill_pth"] is None:
                        files_index["drill_pth"] = rel
            elif role == "bom_file" and not bom_rows:
                bom_rows = _parse_bom_file(file_path)
            elif role == "cpl_file" and not cpl_rows:
                cpl_rows = _parse_cpl_file(file_path)

        sorted_inners = sorted(
            inner_copper_candidates,
            key=lambda r: _inner_layer_sort_key(r, inner_copper_heads.get(r, "")),
        )
        files_index["inner_coppers"] = sorted_inners
        for idx, rel_inner in enumerate(sorted_inners, start=1):
            if rel_inner in inner_copper_raw:
                ops_inner, bbox_inner = inner_copper_raw[rel_inner]
                layer_key = f"inner{idx}"
                copper_ops_by_layer[layer_key] = ops_inner
                copper_polarity_by_layer[layer_key] = inner_copper_polarity_raw.get(rel_inner, "POS")
                if bbox_inner is not None:
                    copper_bboxes_mm[layer_key] = bbox_inner

    # Deduplicate drill_pth_via hits already covered by drill_pth
    pth_via_deduped_count = 0
    if drills_pth_via_pending:
        if not drills_pth:
            drills_pth.extend(drills_pth_via_pending)
            if files_index["drill_pth"] is None:
                files_index["drill_pth"] = drills_pth_via_pending[0].source_file
        else:
            for via_hole in drills_pth_via_pending:
                is_dup = any(
                    math.hypot(via_hole.x_mm - existing.x_mm, via_hole.y_mm - existing.y_mm) <= 0.005
                    and abs(via_hole.diameter_mm - existing.diameter_mm) <= 0.01
                    for existing in drills_pth
                )
                if is_dup:
                    pth_via_deduped_count += 1
                else:
                    drills_pth.append(via_hole)

    sha_after = compute_path_sha256(resolved)
    if sha_before != sha_after:
        raise FabParseError("Read-only invariant violated: package SHA-256 changed during parsing.")

    unit_detected = "inch" if units_seen and all(u == "inch" for u in units_seen) else "mm"

    return ParsedFabPackage(
        package_path=str(resolved),
        package_sha256=sha_before,
        files=files_index,
        unit_detected=unit_detected,
        outline_segments=outline_segments,
        outline_points=outline_points,
        outline_bbox_mm=outline_bbox_mm,
        flashes_by_layer=flashes_by_layer,
        copper_ops_by_layer=copper_ops_by_layer,
        copper_polarity_by_layer=copper_polarity_by_layer,
        copper_bboxes_mm=copper_bboxes_mm,
        drills_pth=drills_pth,
        drills_npth=drills_npth,
        pth_via_deduped_count=pth_via_deduped_count,
        bom_rows=bom_rows,
        cpl_rows=cpl_rows,
        classified_files=classified_files,
        silkscreen_files=silkscreen_files,
        silkscreen_ops_by_layer=silkscreen_ops_by_layer,
    )


def parse_fabrication_package(
    package_path: Path,
    *,
    layer_patterns_path: Path | None = None,
) -> dict[str, Any]:
    """Safely inspect and parse a manufacturing directory or .zip archive."""
    parsed = load_fabrication_package(
        package_path,
        layer_patterns_path=layer_patterns_path,
    )
    return parsed.to_index_dict()
