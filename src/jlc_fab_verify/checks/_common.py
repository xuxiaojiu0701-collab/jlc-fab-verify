"""Shared geometry, alignment-resolution, and finding-builder helpers for deterministic checks."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from ..aligner import compute_dynamic_thresholds, transform_point
from ..fab_parser import GerberFlash, ParsedFabPackage, load_fabrication_package


def r6(val: float) -> float:
    """Round floating-point value to 6 decimals without negative zero."""
    out = round(float(val), 6)
    return 0.0 if out == -0.0 else out


def make_finding(
    *,
    check_type: str,
    severity: str,
    layer: str | None,
    net_names: list[str] | None = None,
    designators: list[str] | None = None,
    pcb_primitive_ids: list[str] | None = None,
    x: float,
    y: float,
    bbox_mm: tuple[float, float, float, float] | list[float],
    expected: str,
    actual: str,
    delta: float | None,
    delta_unit: str | None,
    confidence: str = "high",
    evidence_crop_path: str | None = None,
    finding_id: str = "F-0000",
) -> dict[str, Any]:
    """Construct a Schema v1.0 verify_findings entry with non-inverted bbox_mm."""
    x0, y0, x1, y1 = (
        float(bbox_mm[0]),
        float(bbox_mm[1]),
        float(bbox_mm[2]),
        float(bbox_mm[3]),
    )
    return {
        "finding_id": finding_id,
        "check_type": check_type,
        "severity": severity,
        "layer": layer,
        "net_names": list(net_names or []),
        "designators": list(designators or []),
        "pcb_primitive_ids": list(pcb_primitive_ids or []),
        "location_mm": {
            "x": r6(x),
            "y": r6(y),
            "bbox_mm": [
                r6(min(x0, x1)),
                r6(min(y0, y1)),
                r6(max(x0, x1)),
                r6(max(y0, y1)),
            ],
        },
        "expected": expected,
        "actual": actual,
        "delta": r6(delta) if delta is not None else None,
        "delta_unit": delta_unit,
        "confidence": confidence,
        "evidence_crop_path": evidence_crop_path,
    }


def shape_rotated_extents(
    width_mm: float,
    height_mm: float,
    rotation_deg: float,
    shape: str = "rect",
    shape_params: dict[str, Any] | None = None,
) -> tuple[float, float]:
    """Return exact rotated axis-aligned bounding box extents (width, height) in mm."""
    w = max(0.0, float(width_mm))
    h = max(0.0, float(height_mm))
    sh = str(shape or "rect").lower()
    params = shape_params if isinstance(shape_params, dict) else {}

    if sh == "circle":
        d = max(w, h)
        return (d, d)

    rad = math.radians(float(rotation_deg))
    ca, sa = abs(math.cos(rad)), abs(math.sin(rad))

    if sh == "oval":
        d = min(w, h)
        seg = abs(w - h)
        if w >= h:
            return (seg * ca + d, seg * sa + d)
        return (seg * sa + d, seg * ca + d)

    if sh == "roundrect":
        r = min(max(0.0, float(params.get("corner_radius_mm") or 0.0)), w * 0.5, h * 0.5)
        iw = max(0.0, w - 2.0 * r)
        ih = max(0.0, h - 2.0 * r)
        return (iw * ca + ih * sa + 2.0 * r, iw * sa + ih * ca + 2.0 * r)

    if sh == "chamfered":
        c = min(max(0.0, float(params.get("chamfer_mm") or 0.0)), w * 0.5, h * 0.5)
        m = min(ca, sa)
        return (w * ca + h * sa - 2.0 * c * m, w * sa + h * ca - 2.0 * c * m)

    return (w * ca + h * sa, w * sa + h * ca)


def pad_rotated_bbox(pad: dict[str, Any]) -> tuple[float, float, float, float]:
    """Return axis-aligned rotated bounding box (x0, y0, x1, y1) of a truth pad in mm."""
    cx = float(pad["x_mm"])
    cy = float(pad["y_mm"])
    w = float(pad["width_mm"])
    h = float(pad["height_mm"])
    shape = str(pad.get("shape") or "rect").lower()
    params = pad.get("shape_params") if isinstance(pad.get("shape_params"), dict) else {}
    if shape == "polygon":
        pts = params.get("polygon_points_mm")
        if isinstance(pts, list) and len(pts) >= 3:
            xs = [float(pt[0]) for pt in pts]
            ys = [float(pt[1]) for pt in pts]
            return (min(xs), min(ys), max(xs), max(ys))
    ew, eh = shape_rotated_extents(
        w,
        h,
        float(pad.get("rotation_deg", 0.0)),
        shape=shape,
        shape_params=params,
    )
    return (cx - ew * 0.5, cy - eh * 0.5, cx + ew * 0.5, cy + eh * 0.5)


def pad_area_mm2(pad: dict[str, Any]) -> float:
    """Compute nominal copper pad area in mm^2 according to shape and shape_params."""
    w = max(0.0, float(pad["width_mm"]))
    h = max(0.0, float(pad["height_mm"]))
    shape = str(pad.get("shape") or "rect").lower()
    params = pad.get("shape_params") if isinstance(pad.get("shape_params"), dict) else {}

    if shape == "circle":
        return math.pi * (w * 0.5) ** 2
    if shape == "oval":
        short_s = min(w, h)
        r = short_s * 0.5
        return math.pi * r * r + abs(w - h) * short_s
    if shape == "roundrect":
        r = min(float(params.get("corner_radius_mm") or 0.0), w * 0.5, h * 0.5)
        return max(0.0, w * h - (4.0 - math.pi) * r * r)
    if shape == "chamfered":
        c = min(float(params.get("chamfer_mm") or 0.0), w * 0.5, h * 0.5)
        return max(0.0, w * h - 2.0 * c * c)
    if shape == "polygon":
        pts = params.get("polygon_points_mm")
        if isinstance(pts, list) and len(pts) >= 3:
            area, _ = poly_area_and_perimeter(pts)
            return area
    return w * h


def poly_area_and_perimeter(pts: list[tuple[float, float]] | list[list[float]]) -> tuple[float, float]:
    """Return unsigned polygon area (mm^2) and closed perimeter (mm)."""
    if len(pts) < 3:
        return 0.0, 0.0
    cleaned = [(float(p[0]), float(p[1])) for p in pts]
    if len(cleaned) >= 2 and math.hypot(cleaned[-1][0] - cleaned[0][0], cleaned[-1][1] - cleaned[0][1]) < 1e-4:
        cleaned = cleaned[:-1]
    n = len(cleaned)
    if n < 3:
        return 0.0, 0.0
    area = 0.0
    perim = 0.0
    for idx in range(n):
        x0, y0 = cleaned[idx]
        x1, y1 = cleaned[(idx + 1) % n]
        area += x0 * y1 - x1 * y0
        perim += math.hypot(x1 - x0, y1 - y0)
    return abs(area) * 0.5, perim


def resolve_fab_context(
    fab_data: Any,
) -> tuple[ParsedFabPackage, dict[str, Any], dict[str, Any], dict[str, float]]:
    """Normalize bundle dict, fab_index dict, or ParsedFabPackage into check inputs."""
    if isinstance(fab_data, ParsedFabPackage):
        parsed_fab = fab_data
        fab_index = parsed_fab.to_index_dict()
        alignment = fab_index["alignment"]
    elif isinstance(fab_data, dict) and isinstance(fab_data.get("parsed_fab"), ParsedFabPackage):
        parsed_fab = fab_data["parsed_fab"]
        fab_index = fab_data.get("fab_index") or parsed_fab.to_index_dict(
            alignment=fab_data.get("alignment")
        )
        alignment = fab_data.get("alignment") or fab_index["alignment"]
    elif isinstance(fab_data, dict) and "package_path" in fab_data:
        parsed_fab = load_fabrication_package(Path(str(fab_data["package_path"])))
        alignment = fab_data.get("alignment") or parsed_fab.to_index_dict()["alignment"]
        fab_index = dict(fab_data)
        fab_index.setdefault("files", parsed_fab.files)
    else:
        raise TypeError(f"Unsupported fab_data input for check module: {type(fab_data)!r}")

    thresholds = dict(
        (fab_data.get("thresholds") if isinstance(fab_data, dict) else None)
        or alignment.get("threshold_used")
        or compute_dynamic_thresholds(float(alignment.get("max_residual_mm", 0.0)))
    )
    return parsed_fab, fab_index, alignment, thresholds


def transform_flash_bbox(
    flash: GerberFlash,
    alignment: dict[str, Any],
) -> tuple[float, float, float, float, float, float]:
    """Transform flash center into design truth frame and compute rotated axis-aligned bbox."""
    cx, cy = transform_point(flash.x_mm, flash.y_mm, alignment)
    rot = float(alignment.get("rotation_deg", 0.0))
    if abs(rot) > 1e-3:
        ew, eh = shape_rotated_extents(
            flash.width_mm,
            flash.height_mm,
            rot,
            shape=flash.shape,
        )
    else:
        ew = float(flash.width_mm)
        eh = float(flash.height_mm)
    return (cx, cy, cx - ew * 0.5, cy - eh * 0.5, cx + ew * 0.5, cy + eh * 0.5)
