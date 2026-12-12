"""Read-only design truth extraction from .eprj3 projects (Phase 2)."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from .safety import compute_path_sha256

MIL_TO_MM = 0.0254
LEGACY_PROJECT_SUFFIXES = {".eprj", ".eprj2"}
SIGNAL_LAYER_TYPES = {"TOP", "BOTTOM", "SIGNAL", "PLANE"}


class TruthExtractionError(Exception):
    """Raised when an .eprj3 project cannot be parsed into Schema v1.0 design truth."""


class UnknownVariantError(TruthExtractionError):
    """Raised when a requested non-default assembly variant is absent from .evar files."""


def _normalize_deg(angle_deg: float) -> float:
    """Normalize an angle into [0.0, 360.0) without negative zero or 360.0."""
    val = round(float(angle_deg) % 360.0, 6)
    if val >= 360.0 or val == -0.0:
        val = 0.0
    return val


def _r_mm(val: float) -> float:
    val = round(float(val), 6)
    return 0.0 if val == -0.0 else val


def _resolve_project_and_meta(project_path: Path) -> tuple[Path, dict[str, Any], Path | None, Path | None]:
    resolved = project_path.resolve()
    if not resolved.exists():
        raise TruthExtractionError(f"Project path does not exist: {resolved}")

    explicit_epcb2: Path | None = None
    if resolved.is_file():
        suffix = resolved.suffix.lower()
        if suffix in LEGACY_PROJECT_SUFFIXES:
            raise TruthExtractionError(
                f"Legacy project file '{resolved.name}' is not supported in direct mode. "
                "Please convert to .eprj3 or pass --truth-mode cli."
            )
        if suffix == ".eprj3":
            project_root = resolved.parent
            eprj3_file: Path | None = resolved
        elif suffix == ".epcb2":
            explicit_epcb2 = resolved
            project_root = resolved.parent.parent if resolved.parent.name.lower() == "pcb" else resolved.parent
            candidates = sorted(project_root.glob("*.eprj3"))
            eprj3_file = candidates[0] if candidates else None
        else:
            raise TruthExtractionError(f"Unsupported project file type: {resolved}")
    else:
        project_root = resolved
        candidates = sorted(project_root.glob("*.eprj3"))
        eprj3_file = candidates[0] if candidates else None

    meta_json: dict[str, Any] = {}
    if eprj3_file is not None and eprj3_file.is_file():
        try:
            loaded = json.loads(eprj3_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                meta_json = loaded
        except (OSError, json.JSONDecodeError) as exc:
            raise TruthExtractionError(f"Failed to parse .eprj3 index '{eprj3_file}': {exc}") from exc

    return project_root, meta_json, eprj3_file, explicit_epcb2


def _find_epcb2_file(project_root: Path, meta_json: dict[str, Any]) -> Path:
    profile = meta_json.get("profile")
    if isinstance(profile, dict):
        pcbs = profile.get("pcbs")
        if isinstance(pcbs, dict):
            for entry in pcbs.values():
                if isinstance(entry, dict) and entry.get("title"):
                    candidate = project_root / "pcb" / f"{entry['title']}.epcb2"
                    if candidate.is_file():
                        return candidate

    epcb2_files = sorted(project_root.rglob("*.epcb2"))
    if not epcb2_files:
        raise TruthExtractionError(f"No .epcb2 PCB document found under '{project_root}'.")
    return epcb2_files[0]


def _parse_epcb2_stream(
    epcb2_path: Path,
) -> tuple[dict[tuple[str, str], dict[tuple[str, str], dict[str, Any]]], str | None]:
    """Stream-parse head||body| records, applying tombstone deletions cleanly."""
    docs: dict[tuple[str, str], dict[tuple[str, str], dict[str, Any]]] = defaultdict(dict)
    current_doc: tuple[str, str] | None = None
    pcb_client_version: str | None = None

    text = epcb2_path.read_text(encoding="utf-8", errors="replace")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or "||" not in line:
            continue
        head_str, rest = line.split("||", 1)
        if rest.endswith("|"):
            rest = rest[:-1]
        try:
            head = json.loads(head_str)
            body = json.loads(rest) if rest.strip() else None
        except json.JSONDecodeError:
            continue

        if not isinstance(head, dict):
            continue
        rtype = str(head.get("type") or "")
        rid = str(head.get("id") or "")

        if rtype == "DOCHEAD" and isinstance(body, dict):
            doc_type = str(body.get("docType") or "UNKNOWN")
            doc_uuid = str(body.get("uuid") or "")
            current_doc = (doc_type, doc_uuid)
            if doc_type == "PCB" and body.get("editVersion") is not None:
                pcb_client_version = str(body["editVersion"])
            continue

        if current_doc is None:
            continue

        key = (rtype, rid)
        if body is None or (isinstance(body, dict) and len(body) == 0):
            docs[current_doc].pop(key, None)
            continue

        if isinstance(body, dict):
            docs[current_doc][key] = body

    return docs, pcb_client_version


def _tessellate_arc(
    start_mm: list[float],
    end_mm: list[float],
    center_mm: list[float],
    radius_mm: float,
    direction: str,
    steps_per_90deg: int = 12,
) -> list[list[float]]:
    """Sample intermediate points along a 2D circular arc (excluding start_mm, including end_mm)."""
    cx, cy = center_mm
    a0 = math.atan2(start_mm[1] - cy, start_mm[0] - cx)
    a1 = math.atan2(end_mm[1] - cy, end_mm[0] - cx)
    delta = a1 - a0
    if direction == "ccw":
        while delta <= 1e-9:
            delta += 2.0 * math.pi
    else:
        while delta >= -1e-9:
            delta -= 2.0 * math.pi
    n_steps = max(2, int(math.ceil(abs(delta) / (math.pi / 2.0) * steps_per_90deg)))
    pts: list[list[float]] = []
    for idx in range(1, n_steps):
        ang = a0 + delta * (idx / n_steps)
        pts.append([_r_mm(cx + radius_mm * math.cos(ang)), _r_mm(cy + radius_mm * math.sin(ang))])
    pts.append([_r_mm(end_mm[0]), _r_mm(end_mm[1])])
    return pts


def _polygon_area_and_points(segments: list[dict[str, Any]]) -> tuple[float, list[list[float]]]:
    """Convert closed or nearly-closed segments into polygon points and signed area."""
    if not segments:
        return 0.0, []
    poly: list[list[float]] = [list(segments[0]["start_mm"])]
    for seg in segments:
        if seg["type"] == "arc":
            poly.extend(
                _tessellate_arc(
                    seg["start_mm"],
                    seg["end_mm"],
                    seg["center_mm"],
                    seg["radius_mm"],
                    seg["direction"],
                )
            )
        else:
            poly.append(list(seg["end_mm"]))

    if len(poly) >= 2 and math.hypot(poly[-1][0] - poly[0][0], poly[-1][1] - poly[0][1]) < 1e-3:
        poly = poly[:-1]

    # Deduplicate consecutive identical points
    deduped: list[list[float]] = []
    for pt in poly:
        if not deduped or math.hypot(pt[0] - deduped[-1][0], pt[1] - deduped[-1][1]) > 1e-5:
            deduped.append(pt)

    area = 0.0
    n = len(deduped)
    if n >= 3:
        for i in range(n):
            x0, y0 = deduped[i]
            x1, y1 = deduped[(i + 1) % n]
            area += x0 * y1 - x1 * y0
        area = abs(area) * 0.5
    return area, deduped


def _rect_path_to_segments(path: list[Any]) -> list[dict[str, Any]]:
    """Convert EasyEDA Pro ['R', x, y, w, h, angle, radius] (top-left x,y; +w right; -h down)."""
    if len(path) < 5:
        return []
    x0_mil = float(path[1])
    y0_mil = float(path[2])
    w_mil = abs(float(path[3]))
    h_mil = abs(float(path[4]))
    angle_deg = float(path[5]) if len(path) > 5 and path[5] is not None else 0.0
    r_mil = abs(float(path[6])) if len(path) > 6 and path[6] is not None else 0.0
    r_mil = min(r_mil, w_mil * 0.5, h_mil * 0.5)

    x0 = x0_mil * MIL_TO_MM
    y0 = y0_mil * MIL_TO_MM
    w = w_mil * MIL_TO_MM
    h = h_mil * MIL_TO_MM
    r = r_mil * MIL_TO_MM

    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)

    def _rot_pt(lx: float, ly: float) -> list[float]:
        # Rotate local offset around top-left corner (x0, y0)
        return [_r_mm(x0 + lx * ca - ly * sa), _r_mm(y0 + lx * sa + ly * ca)]

    segs: list[dict[str, Any]] = []
    if r > 1e-6:
        # Traverse CCW in Y-up coordinates starting at (0, -h + r) -> up? Wait:
        # In Y-up: (0, -h+r) down to (0, -r) -> CCW around BL?
        # Wait: let's follow standard CCW order around rectangle [0..w] x [-h..0]:
        # Start bottom-left-bottom (r, -h) -> right to (w-r, -h) -> CCW arc to (w, -h+r)
        # -> up to (w, -r) -> CCW arc to (w-r, 0) -> left to (r, 0) -> CCW arc to (0, -r)
        # -> down to (0, -h+r) -> CCW arc to (r, -h).
        segs.append({"type": "line", "start_mm": _rot_pt(r, -h), "end_mm": _rot_pt(w - r, -h)})
        segs.append(
            {
                "type": "arc",
                "start_mm": _rot_pt(w - r, -h),
                "end_mm": _rot_pt(w, -h + r),
                "center_mm": _rot_pt(w - r, -h + r),
                "radius_mm": _r_mm(r),
                "direction": "ccw",
            }
        )
        segs.append({"type": "line", "start_mm": _rot_pt(w, -h + r), "end_mm": _rot_pt(w, -r)})
        segs.append(
            {
                "type": "arc",
                "start_mm": _rot_pt(w, -r),
                "end_mm": _rot_pt(w - r, 0.0),
                "center_mm": _rot_pt(w - r, -r),
                "radius_mm": _r_mm(r),
                "direction": "ccw",
            }
        )
        segs.append({"type": "line", "start_mm": _rot_pt(w - r, 0.0), "end_mm": _rot_pt(r, 0.0)})
        segs.append(
            {
                "type": "arc",
                "start_mm": _rot_pt(r, 0.0),
                "end_mm": _rot_pt(0.0, -r),
                "center_mm": _rot_pt(r, -r),
                "radius_mm": _r_mm(r),
                "direction": "ccw",
            }
        )
        segs.append({"type": "line", "start_mm": _rot_pt(0.0, -r), "end_mm": _rot_pt(0.0, -h + r)})
        segs.append(
            {
                "type": "arc",
                "start_mm": _rot_pt(0.0, -h + r),
                "end_mm": _rot_pt(r, -h),
                "center_mm": _rot_pt(r, -h + r),
                "radius_mm": _r_mm(r),
                "direction": "ccw",
            }
        )
    else:
        p0 = _rot_pt(0.0, -h)
        p1 = _rot_pt(w, -h)
        p2 = _rot_pt(w, 0.0)
        p3 = _rot_pt(0.0, 0.0)
        segs.extend(
            [
                {"type": "line", "start_mm": p0, "end_mm": p1},
                {"type": "line", "start_mm": p1, "end_mm": p2},
                {"type": "line", "start_mm": p2, "end_mm": p3},
                {"type": "line", "start_mm": p3, "end_mm": p0},
            ]
        )
    return segs


def _circle_path_to_segments(path: list[Any]) -> list[dict[str, Any]]:
    if len(path) < 4:
        return []
    cx = float(path[1]) * MIL_TO_MM
    cy = float(path[2]) * MIL_TO_MM
    r = abs(float(path[3])) * MIL_TO_MM
    if r <= 1e-6:
        return []
    left = [_r_mm(cx - r), _r_mm(cy)]
    right = [_r_mm(cx + r), _r_mm(cy)]
    center = [_r_mm(cx), _r_mm(cy)]
    return [
        {
            "type": "arc",
            "start_mm": right,
            "end_mm": left,
            "center_mm": center,
            "radius_mm": _r_mm(r),
            "direction": "ccw",
        },
        {
            "type": "arc",
            "start_mm": left,
            "end_mm": right,
            "center_mm": center,
            "radius_mm": _r_mm(r),
            "direction": "ccw",
        },
    ]


def _arc_center_from_sweep(
    x0: float, y0: float, x1: float, y1: float, sweep_deg: float
) -> tuple[list[float], float, str] | None:
    dx = x1 - x0
    dy = y1 - y0
    chord = math.hypot(dx, dy)
    if chord < 1e-9 or abs(sweep_deg) < 1e-6:
        return None
    half_angle = math.radians(abs(sweep_deg)) * 0.5
    sin_h = math.sin(half_angle)
    if abs(sin_h) < 1e-9:
        return None
    radius = chord / (2.0 * sin_h)
    h_dist = math.sqrt(max(0.0, radius * radius - (chord * 0.5) ** 2))
    mx = (x0 + x1) * 0.5
    my = (y0 + y1) * 0.5
    # Unit normal pointing left of chord (CCW turn side)
    nx = -dy / chord
    ny = dx / chord
    # Positive sweep -> CCW -> center on left when |sweep| <= 180, inverted when > 180
    sign = 1.0 if sweep_deg > 0 else -1.0
    if abs(sweep_deg) > 180.0:
        sign = -sign
    cx = mx + sign * h_dist * nx
    cy = my + sign * h_dist * ny
    direction = "ccw" if sweep_deg > 0 else "cw"
    return [_r_mm(cx), _r_mm(cy)], _r_mm(radius), direction


def _polyline_path_to_segments(path: list[Any]) -> list[dict[str, Any]]:
    """Parse EasyEDA POLY path [x0, y0, 'L', x1, y1, ..., 'ARC', sweep, xk, yk, ...]."""
    if len(path) < 4 or isinstance(path[0], str):
        return []
    segs: list[dict[str, Any]] = []
    cur_x = float(path[0]) * MIL_TO_MM
    cur_y = float(path[1]) * MIL_TO_MM
    idx = 2
    mode = "L"
    while idx < len(path):
        tok = path[idx]
        if isinstance(tok, str):
            mode = tok.upper()
            idx += 1
            continue
        if mode == "ARC":
            if idx + 2 >= len(path):
                break
            sweep_deg = float(path[idx])
            nx = float(path[idx + 1]) * MIL_TO_MM
            ny = float(path[idx + 2]) * MIL_TO_MM
            idx += 3
            arc_geom = _arc_center_from_sweep(cur_x, cur_y, nx, ny, sweep_deg)
            if arc_geom is not None:
                center_mm, radius_mm, direction = arc_geom
                segs.append(
                    {
                        "type": "arc",
                        "start_mm": [_r_mm(cur_x), _r_mm(cur_y)],
                        "end_mm": [_r_mm(nx), _r_mm(ny)],
                        "center_mm": center_mm,
                        "radius_mm": radius_mm,
                        "direction": direction,
                    }
                )
            else:
                segs.append(
                    {
                        "type": "line",
                        "start_mm": [_r_mm(cur_x), _r_mm(cur_y)],
                        "end_mm": [_r_mm(nx), _r_mm(ny)],
                    }
                )
            cur_x, cur_y = nx, ny
            mode = "L"
        else:
            if idx + 1 >= len(path):
                break
            nx = float(path[idx]) * MIL_TO_MM
            ny = float(path[idx + 1]) * MIL_TO_MM
            idx += 2
            if math.hypot(nx - cur_x, ny - cur_y) > 1e-6:
                segs.append(
                    {
                        "type": "line",
                        "start_mm": [_r_mm(cur_x), _r_mm(cur_y)],
                        "end_mm": [_r_mm(nx), _r_mm(ny)],
                    }
                )
            cur_x, cur_y = nx, ny
    return segs


def _stitch_line_segments(raw_lines: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group disconnected LINE/ARC primitives on layer 11 into ordered loops."""
    remaining = list(raw_lines)
    loops: list[list[dict[str, Any]]] = []
    tol = 0.02
    while remaining:
        first = remaining.pop(0)
        chain = [first]
        changed = True
        while changed and remaining:
            changed = False
            tail = chain[-1]["end_mm"]
            for idx, cand in enumerate(remaining):
                s = cand["start_mm"]
                e = cand["end_mm"]
                if math.hypot(s[0] - tail[0], s[1] - tail[1]) <= tol:
                    chain.append(remaining.pop(idx))
                    changed = True
                    break
                if cand["type"] == "line" and math.hypot(e[0] - tail[0], e[1] - tail[1]) <= tol:
                    cand_rev = {"type": "line", "start_mm": e, "end_mm": s}
                    remaining.pop(idx)
                    chain.append(cand_rev)
                    changed = True
                    break
        loops.append(chain)
    return loops


def _extract_outline_and_cutouts(
    pcb_records: dict[tuple[str, str], dict[str, Any]],
) -> tuple[list[list[float]], list[dict[str, Any]], list[dict[str, Any]]]:
    loops: list[tuple[float, list[list[float]], list[dict[str, Any]]]] = []
    loose_segments: list[dict[str, Any]] = []

    for (rtype, _rid), body in pcb_records.items():
        if body.get("layerId") != 11:
            continue
        if rtype == "LINE":
            sx = float(body.get("startX", 0.0)) * MIL_TO_MM
            sy = float(body.get("startY", 0.0)) * MIL_TO_MM
            ex = float(body.get("endX", 0.0)) * MIL_TO_MM
            ey = float(body.get("endY", 0.0)) * MIL_TO_MM
            if math.hypot(ex - sx, ey - sy) > 1e-6:
                loose_segments.append(
                    {"type": "line", "start_mm": [_r_mm(sx), _r_mm(sy)], "end_mm": [_r_mm(ex), _r_mm(ey)]}
                )
            continue

        if rtype not in {"POLY", "FILL"}:
            continue
        path = body.get("path")
        if not isinstance(path, list) or not path:
            continue

        subpaths = path if isinstance(path[0], list) else [path]
        for sub in subpaths:
            if not isinstance(sub, list) or not sub:
                continue
            head_tok = str(sub[0]).upper() if isinstance(sub[0], str) else ""
            if head_tok == "R":
                segs = _rect_path_to_segments(sub)
            elif head_tok == "CIRCLE":
                segs = _circle_path_to_segments(sub)
            else:
                segs = _polyline_path_to_segments(sub)
            if segs:
                area, poly = _polygon_area_and_points(segs)
                if len(poly) >= 3:
                    loops.append((area, poly, segs))

    if loose_segments:
        for chain in _stitch_line_segments(loose_segments):
            area, poly = _polygon_area_and_points(chain)
            if len(poly) >= 3:
                loops.append((area, poly, chain))

    if not loops:
        raise TruthExtractionError("No valid board outline geometry found on OUTLINE layer (layerId=11).")

    loops.sort(key=lambda item: item[0], reverse=True)
    _, board_outline_mm, outline_segments = loops[0]
    cutouts: list[dict[str, Any]] = []
    for idx, (_area, poly, segs) in enumerate(loops[1:], start=1):
        cutouts.append(
            {
                "cutout_id": f"cutout_{idx}",
                "polygon_mm": poly,
                "segments": segs,
            }
        )
    return board_outline_mm, outline_segments, cutouts


def _collect_sch_designator_map(search_root: Path) -> dict[str, str]:
    """Map schematic component IDs in *.esch2 to live Designator values."""
    live_attrs: dict[tuple[Path, str], dict[str, Any]] = {}
    for esch_file in sorted(search_root.rglob("*.esch2")):
        try:
            text = esch_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw_ln in text.splitlines():
            ln = raw_ln.strip()
            if "||" not in ln:
                continue
            head_str, rest = ln.split("||", 1)
            if rest.endswith("|"):
                rest = rest[:-1]
            try:
                head = json.loads(head_str)
            except json.JSONDecodeError:
                continue
            if not isinstance(head, dict) or head.get("type") != "ATTR":
                continue
            attr_id = str(head.get("id") or "")
            try:
                body = json.loads(rest) if rest.strip() else None
            except json.JSONDecodeError:
                continue
            key = (esch_file, attr_id)
            if body is None or (isinstance(body, dict) and len(body) == 0):
                live_attrs.pop(key, None)
            elif isinstance(body, dict):
                live_attrs[key] = body

    sch_id_to_designator: dict[str, str] = {}
    for body in live_attrs.values():
        if body.get("key") == "Designator":
            parent_id = body.get("parentId")
            val = body.get("value")
            if isinstance(parent_id, str) and parent_id.strip() and isinstance(val, str) and val.strip():
                sch_id_to_designator[parent_id.strip()] = val.strip()
    return sch_id_to_designator


def _is_native_evar_dnp(payload: dict[str, Any]) -> bool:
    """Return True if a native EasyEDA Pro GROUP_DATA payload disables assembly/BOM."""
    for key in ("Add into BOM", "Convert to PCB"):
        raw = payload.get(key)
        if raw is not None and str(raw).strip().lower() in {"no", "false", "0"}:
            return True
    if payload.get("dnp") is True or payload.get("fitted") is False or payload.get("inBom") is False:
        return True
    return False


def _parse_evar_dnp_sets(project_root: Path) -> dict[str, set[str]]:
    """Parse optional .evar variant files into {variant_name: set_of_dnp_tokens}."""
    dnp_by_variant: dict[str, set[str]] = defaultdict(set)
    evar_files = sorted(project_root.rglob("*.evar"))
    if not evar_files:
        return dnp_by_variant

    sch_maps_by_dir: dict[Path, dict[str, str]] = {}

    for evar_file in evar_files:
        text = evar_file.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            continue
        # Try single JSON payload first
        try:
            data = json.loads(text)
            _collect_dnp_from_json(data, dnp_by_variant)
            continue
        except json.JSONDecodeError:
            pass

        # Native EasyEDA Pro .evar stream + line-delimited JSON fallback
        current_doc_type: str | None = None
        current_doc_uuid: str = ""
        variant_uuid_to_title: dict[str, str] = {}
        group_uuid_to_variant_uuid: dict[str, str] = {}
        group_uuid_to_parent: dict[str, str] = {}
        native_group_state: dict[tuple[str, str], dict[str, Any]] = {}

        for raw_ln in text.splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            head: Any = None
            payload: Any = None
            if "||" in ln:
                head_str, rest = ln.split("||", 1)
                if rest.endswith("|"):
                    rest = rest[:-1]
                try:
                    head = json.loads(head_str)
                except json.JSONDecodeError:
                    head = None
                try:
                    payload = json.loads(rest) if rest.strip() else None
                except json.JSONDecodeError:
                    payload = None
            else:
                try:
                    payload = json.loads(ln)
                except json.JSONDecodeError:
                    payload = None

            if isinstance(head, dict):
                is_tombstone = (payload is None) or (isinstance(payload, dict) and len(payload) == 0)
                htype = head.get("type")
                if htype == "DOCHEAD" and isinstance(payload, dict):
                    current_doc_type = str(payload.get("docType") or "")
                    current_doc_uuid = str(payload.get("uuid") or "")
                elif htype == "META":
                    if current_doc_type == "VARIANT" and current_doc_uuid:
                        if is_tombstone:
                            variant_uuid_to_title.pop(current_doc_uuid, None)
                        elif isinstance(payload, dict):
                            title = payload.get("title")
                            if isinstance(title, str) and title.strip():
                                variant_uuid_to_title[current_doc_uuid] = title.strip()
                    elif current_doc_type == "COMPONENT_GROUP" and current_doc_uuid:
                        if is_tombstone:
                            group_uuid_to_variant_uuid.pop(current_doc_uuid, None)
                            group_uuid_to_parent.pop(current_doc_uuid, None)
                        elif isinstance(payload, dict):
                            belong = payload.get("belong")
                            if isinstance(belong, str) and belong.strip():
                                group_uuid_to_variant_uuid[current_doc_uuid] = belong.strip()
                            else:
                                group_uuid_to_variant_uuid.pop(current_doc_uuid, None)
                            parent = payload.get("parent")
                            if isinstance(parent, str) and parent.strip():
                                group_uuid_to_parent[current_doc_uuid] = parent.strip()
                            else:
                                group_uuid_to_parent.pop(current_doc_uuid, None)
                elif htype == "GROUP_DATA" and current_doc_type == "COMPONENT_GROUP_DATA":
                    comp_sch_id = str(head.get("id") or "").strip()
                    group_uuid = (
                        current_doc_uuid.split("@", 1)[1]
                        if "@" in current_doc_uuid
                        else current_doc_uuid
                    )
                    if comp_sch_id and group_uuid:
                        state_key = (group_uuid, comp_sch_id)
                        if is_tombstone:
                            native_group_state.pop(state_key, None)
                        elif isinstance(payload, dict):
                            native_group_state[state_key] = payload

            if payload is not None:
                _collect_dnp_from_json(payload, dnp_by_variant)

        def _resolve_variant_uuid(group_uuid: str) -> str | None:
            cur = group_uuid
            seen: set[str] = set()
            while cur and cur not in seen:
                seen.add(cur)
                if cur in group_uuid_to_variant_uuid:
                    return group_uuid_to_variant_uuid[cur]
                cur = group_uuid_to_parent.get(cur, "")
            return None

        if native_group_state or variant_uuid_to_title:
            for vtitle in variant_uuid_to_title.values():
                dnp_by_variant.setdefault(vtitle, set())

        if native_group_state:
            search_root = (
                evar_file.parent
                if any(evar_file.parent.rglob("*.esch2"))
                else project_root
            )
            if search_root not in sch_maps_by_dir:
                sch_maps_by_dir[search_root] = _collect_sch_designator_map(search_root)
            sch_id_to_designator = sch_maps_by_dir[search_root]
            for (group_uuid, comp_sch_id), payload in native_group_state.items():
                if not _is_native_evar_dnp(payload):
                    continue
                variant_uuid = _resolve_variant_uuid(group_uuid)
                variant_title = variant_uuid_to_title.get(variant_uuid) if variant_uuid else None
                if not variant_title:
                    continue
                token = sch_id_to_designator.get(comp_sch_id, comp_sch_id)
                dnp_by_variant[variant_title].add(token)

    return dnp_by_variant


def _collect_dnp_from_json(obj: Any, target: dict[str, set[str]]) -> None:
    if isinstance(obj, dict):
        # Format 1: {"variants": {"varA": {"dnp": ["R1"]}}} or {"variant": "varA", "dnp": [...]}
        vname = obj.get("variant") or obj.get("variantName") or obj.get("name")
        if isinstance(vname, str) and vname.strip():
            vkey = vname.strip()
            has_variant_fields = any(
                k in obj for k in ("dnp", "DNP", "disabled", "notFitted", "excluded", "components")
            )
            if has_variant_fields:
                target.setdefault(vkey, set())
            for key in ("dnp", "DNP", "disabled", "notFitted", "excluded"):
                vals = obj.get(key)
                if isinstance(vals, list):
                    for item in vals:
                        if isinstance(item, str) and item.strip():
                            target[vkey].add(item.strip())
                        elif isinstance(item, dict):
                            tok = item.get("designator") or item.get("componentId") or item.get("uuid")
                            if isinstance(tok, str) and tok.strip():
                                target[vkey].add(tok.strip())
                elif isinstance(vals, dict):
                    for k, flag in vals.items():
                        if flag:
                            target[vkey].add(str(k))
        # Also support component status map {"components": {"R9": {"bom": false}}}
        comps = obj.get("components")
        if isinstance(vname, str) and vname.strip() and isinstance(comps, dict):
            vkey = vname.strip()
            for k, val in comps.items():
                if isinstance(val, dict):
                    is_dnp = bool(val.get("dnp")) or (val.get("fitted") is False) or (val.get("inBom") is False)
                    if is_dnp:
                        target[vkey].add(str(k))
        # Recurse for nested structures
        variants_map = obj.get("variants")
        if isinstance(variants_map, dict):
            for k, val in variants_map.items():
                kstr = str(k).strip()
                if kstr:
                    target.setdefault(kstr, set())
                if isinstance(val, dict):
                    wrapped = dict(val)
                    wrapped.setdefault("variant", str(k))
                    _collect_dnp_from_json(wrapped, target)
    elif isinstance(obj, list):
        for item in obj:
            _collect_dnp_from_json(item, target)


def _map_pad_shape(default_pad: dict[str, Any], width_mm: float, height_mm: float) -> tuple[str, dict[str, Any]]:
    raw_type = str(default_pad.get("padType") or "RECT").upper()
    radius_mil = default_pad.get("radius")
    if raw_type == "RECT":
        if radius_mil is not None and float(radius_mil) > 1e-6:
            return "roundrect", {"corner_radius_mm": _r_mm(float(radius_mil) * MIL_TO_MM)}
        return "rect", {}
    if raw_type == "OVAL":
        return "oval", {}
    if raw_type in {"ELLIPSE", "ROUND", "CIRCLE"}:
        if abs(width_mm - height_mm) <= 1e-4:
            return "circle", {}
        return "oval", {}
    if raw_type == "POLYGON":
        return "polygon", {}
    if raw_type == "CHAMFERED":
        chamfer_mil = default_pad.get("chamfer") or 0.0
        params = {"chamfer_mm": _r_mm(float(chamfer_mil) * MIL_TO_MM)} if chamfer_mil else {}
        return "chamfered", params
    return "rect", {}


def _extract_pad_hole(hole_obj: Any) -> tuple[float, float]:
    if not isinstance(hole_obj, dict):
        return 0.0, 0.0
    hole_type = str(hole_obj.get("holeType") or "").upper()
    hw = max(0.0, float(hole_obj.get("width") or 0.0)) * MIL_TO_MM
    hh = max(0.0, float(hole_obj.get("height") or 0.0)) * MIL_TO_MM
    if hole_type == "SLOT" and hw > 0.0 and hh > 0.0:
        return _r_mm(min(hw, hh)), _r_mm(max(hw, hh))
    if hw > 0.0 or hh > 0.0:
        return _r_mm(max(hw, hh)), 0.0
    return 0.0, 0.0


def _pad_layer_for_component(raw_layer_id: Any, comp_side: str) -> str:
    try:
        lid = int(raw_layer_id)
    except (TypeError, ValueError):
        return comp_side
    if lid == 12:
        return "multi"
    if lid == 1:
        return "bottom" if comp_side == "bottom" else "top"
    if lid == 2:
        return "top" if comp_side == "bottom" else "bottom"
    return comp_side


def list_project_variants(project_path: Path) -> dict[str, list[str]]:
    """List available assembly variants and their sorted DNP component tokens read-only."""
    project_root, _meta_json, _eprj3_file, _explicit_epcb2 = _resolve_project_and_meta(project_path)
    raw = _parse_evar_dnp_sets(project_root)
    result: dict[str, list[str]] = {"default": sorted(raw.get("default", set()))}
    for name in sorted(k for k in raw.keys() if k != "default"):
        result[name] = sorted(raw[name])
    return result


def extract_design_truth(
    project_path: Path,
    *,
    variant: str = "default",
    truth_mode: str = "direct",
    cli_path: Path | None = None,
) -> dict[str, Any]:
    """Extract Schema v1.0 design_truth payload from an .eprj3 project without modifying it."""
    if truth_mode != "direct":
        raise TruthExtractionError(
            f"truth_mode='{truth_mode}' is not implemented yet; only 'direct' is supported."
        )

    project_root, meta_json, _eprj3_file, explicit_epcb2 = _resolve_project_and_meta(project_path)
    sha_before = compute_path_sha256(project_root)

    epcb2_path = explicit_epcb2 or _find_epcb2_file(project_root, meta_json)
    docs, client_version = _parse_epcb2_stream(epcb2_path)

    pcb_doc_keys = [k for k in docs if k[0] == "PCB"]
    if not pcb_doc_keys:
        raise TruthExtractionError(f"No PCB document section found in '{epcb2_path}'.")
    pcb_records = docs[pcb_doc_keys[0]]

    # Canvas origin
    canvas_body = pcb_records.get(("CANVAS", "CANVAS")) or {}
    origin_mm = {
        "x": _r_mm(float(canvas_body.get("originX") or 0.0) * MIL_TO_MM),
        "y": _r_mm(float(canvas_body.get("originY") or 0.0) * MIL_TO_MM),
    }

    # Active copper layers
    copper_layer_ids: set[int] = set()
    for (rtype, _rid), body in pcb_records.items():
        if rtype != "LAYER":
            continue
        if not body.get("use", False):
            continue
        lid = body.get("layerId")
        ltype = str(body.get("layerType") or "").upper()
        if isinstance(lid, int) and (
            ltype in SIGNAL_LAYER_TYPES or lid in {1, 2} or 15 <= lid <= 46
        ):
            copper_layer_ids.add(lid)
    layer_count = max(1, len(copper_layer_ids)) if copper_layer_ids else 2

    board_outline_mm, outline_segments, cutouts = _extract_outline_and_cutouts(pcb_records)

    # Index device metadata and footprint definitions
    device_metas: dict[str, dict[str, Any]] = {}
    footprint_meta_titles: dict[str, str] = {}
    footprint_attr_names: dict[str, str] = {}
    footprint_pads: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    footprint_npth_fills: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)

    for (doc_type, doc_uuid), recs in docs.items():
        if doc_type == "DEVICE":
            meta_rec = recs.get(("META", "META"))
            if meta_rec:
                device_metas[doc_uuid] = meta_rec
        elif doc_type == "FOOTPRINT":
            meta_rec = recs.get(("META", "META"))
            if meta_rec and meta_rec.get("title"):
                footprint_meta_titles[doc_uuid] = str(meta_rec["title"])
            for (rtype, rid), body in recs.items():
                if rtype == "ATTR" and body.get("key") == "Name" and body.get("value"):
                    footprint_attr_names[doc_uuid] = str(body["value"])
                elif rtype == "PAD":
                    footprint_pads[doc_uuid].append((rid, body))
                elif rtype == "FILL" and body.get("layerId") in {12, 47} and not body.get("netName"):
                    footprint_npth_fills[doc_uuid].append((rid, body))

    # Index PCB ATTRs by parent component id and PAD_NET bindings
    attrs_by_parent: dict[str, dict[str, str]] = defaultdict(dict)
    pad_nets_by_fp_id: dict[tuple[str, str], str] = {}
    pad_nets_by_num: dict[tuple[str, str], str] = {}

    for (rtype, rid), body in pcb_records.items():
        if rtype == "ATTR":
            parent_id = body.get("parentId")
            key = body.get("key")
            val = body.get("value")
            if isinstance(parent_id, str) and isinstance(key, str) and val is not None:
                attrs_by_parent[parent_id][key] = str(val)
        elif rtype == "PAD_NET":
            net_val = str(body.get("padNet") or "").strip()
            if not net_val:
                continue
            try:
                arr = json.loads(rid)
            except json.JSONDecodeError:
                continue
            if isinstance(arr, list) and len(arr) >= 4:
                comp_id = str(arr[1])
                pad_num = str(arr[2])
                fp_pad_id = str(arr[3])
                pad_nets_by_fp_id[(comp_id, fp_pad_id)] = net_val
                pad_nets_by_num[(comp_id, pad_num)] = net_val

    variant_norm = str(variant or "default").strip() or "default"
    dnp_sets = _parse_evar_dnp_sets(project_root)
    if variant_norm != "default" and variant_norm not in dnp_sets:
        available = ["default"] + sorted(k for k in dnp_sets.keys() if k != "default")
        case_match = next(
            (cand for cand in available if cand.lower() == variant_norm.lower()),
            None,
        )
        hint = f" Did you mean '{case_match}'?" if case_match else ""
        raise UnknownVariantError(
            f"Unknown assembly variant '{variant_norm}' (not found in .evar definitions). "
            f"Available variants: {', '.join(available)}.{hint}"
        )
    active_dnp_tokens = dnp_sets.get(variant_norm, set())

    components_raw = [
        (rid, body)
        for (rtype, rid), body in pcb_records.items()
        if rtype == "COMPONENT"
    ]
    components_raw.sort(key=lambda item: (attrs_by_parent[item[0]].get("Designator", ""), item[0]))

    components: list[dict[str, Any]] = []
    pads: list[dict[str, Any]] = []

    for cid, cbody in components_raw:
        comp_attrs = attrs_by_parent.get(cid, {})
        inline_attrs = cbody.get("attrs") if isinstance(cbody.get("attrs"), dict) else {}

        designator = comp_attrs.get("Designator") or str(inline_attrs.get("Designator") or cid)
        footprint_uuid = comp_attrs.get("Footprint") or ""
        device_uuid = comp_attrs.get("Device") or ""
        if not device_uuid and isinstance(inline_attrs.get("DeviceName"), str):
            try:
                dev_obj = json.loads(inline_attrs["DeviceName"])
                if isinstance(dev_obj, dict) and dev_obj.get("uuid"):
                    device_uuid = str(dev_obj["uuid"])
            except json.JSONDecodeError:
                pass

        footprint_norm = (
            footprint_meta_titles.get(footprint_uuid)
            or footprint_attr_names.get(footprint_uuid)
            or footprint_uuid
            or "UNKNOWN"
        )

        dev_meta = device_metas.get(device_uuid, {})
        dev_attributes = dev_meta.get("attributes") if isinstance(dev_meta.get("attributes"), dict) else {}
        raw_lcsc = str(dev_attributes.get("Supplier Part") or "").strip()
        lcsc_code = raw_lcsc or None

        add_into_bom_raw = dev_attributes.get("Add into BOM")
        if add_into_bom_raw is None:
            add_into_bom_raw = inline_attrs.get("Add into BOM")
        add_into_bom = str(add_into_bom_raw).strip().lower() if add_into_bom_raw is not None else "yes"

        if designator in active_dnp_tokens or cid in active_dnp_tokens or str(inline_attrs.get("DNP", "")).lower() in {"1", "true", "yes"}:
            bom_status = "dnp"
        elif add_into_bom in {"no", "false", "0"}:
            bom_status = "non_bom_mechanical" if lcsc_code is None else "dnp"
        else:
            bom_status = "in_bom"

        layer_id = int(cbody.get("layerId") or 1)
        side = "bottom" if layer_id == 2 else "top"
        cx_mil = float(cbody.get("x") or 0.0)
        cy_mil = float(cbody.get("y") or 0.0)
        c_angle = float(cbody.get("angle") or 0.0)

        comp_key = f"cmp_{cid}"
        components.append(
            {
                "component_key": comp_key,
                "pcb_primitive_id": cid,
                "designator": designator,
                "footprint_norm": footprint_norm,
                "lcsc_code": lcsc_code,
                "side": side,
                "x_mm": _r_mm(cx_mil * MIL_TO_MM),
                "y_mm": _r_mm(cy_mil * MIL_TO_MM),
                "rotation_deg": _normalize_deg(c_angle),
                "bom_status": bom_status,
            }
        )

        rad = math.radians(c_angle)
        ca, sa = math.cos(rad), math.sin(rad)

        for fp_pad_id, pbody in sorted(footprint_pads.get(footprint_uuid, []), key=lambda x: x[0]):
            lx_mil = float(pbody.get("centerX") or 0.0) + float(pbody.get("padOffsetX") or 0.0)
            ly_mil = float(pbody.get("centerY") or 0.0) + float(pbody.get("padOffsetY") or 0.0)
            if side == "bottom":
                lx_mil = -lx_mil

            wx_mm = _r_mm((cx_mil + lx_mil * ca - ly_mil * sa) * MIL_TO_MM)
            wy_mm = _r_mm((cy_mil + lx_mil * sa + ly_mil * ca) * MIL_TO_MM)

            default_pad = pbody.get("defaultPad") if isinstance(pbody.get("defaultPad"), dict) else {}
            hole_mm, slot_mm = _extract_pad_hole(pbody.get("hole"))
            raw_w_mm = _r_mm(float(default_pad.get("width") or 0.0) * MIL_TO_MM)
            raw_h_mm = _r_mm(float(default_pad.get("height") or 0.0) * MIL_TO_MM)
            width_mm = raw_w_mm if raw_w_mm > 1e-4 else max(1e-4, hole_mm)
            height_mm = raw_h_mm if raw_h_mm > 1e-4 else max(1e-4, hole_mm)
            shape, shape_params = _map_pad_shape(default_pad, width_mm, height_mm)

            pad_num = str(pbody.get("num") or fp_pad_id)
            net_name = pad_nets_by_fp_id.get((cid, fp_pad_id))
            if net_name is None:
                net_name = pad_nets_by_num.get((cid, pad_num))

            is_plated = bool(pbody.get("plated", True)) if hole_mm > 0.0 else False
            pad_angle = float(pbody.get("padAngle") or 0.0)
            rot_deg = _normalize_deg(c_angle - pad_angle if side == "bottom" else c_angle + pad_angle)
            pads.append(
                {
                    "pad_id": f"pad_{cid}_{fp_pad_id}",
                    "component_key": comp_key,
                    "designator": designator,
                    "pad_number": pad_num,
                    "layer": _pad_layer_for_component(pbody.get("layerId"), side),
                    "net_name": net_name,
                    "shape": shape,
                    "shape_params": shape_params,
                    "x_mm": wx_mm,
                    "y_mm": wy_mm,
                    "width_mm": width_mm,
                    "height_mm": height_mm,
                    "rotation_deg": rot_deg,
                    "hole_diameter_mm": hole_mm,
                    "slot_length_mm": slot_mm,
                    "is_plated": is_plated,
                }
            )

        # Footprint NPTH alignment posts / mounting holes modeled as CIRCLE FILL on layers 12 or 47
        for fp_fill_id, fbody in sorted(footprint_npth_fills.get(footprint_uuid, []), key=lambda x: x[0]):
            path = fbody.get("path")
            if not isinstance(path, list):
                continue
            subpaths = path if (path and isinstance(path[0], list)) else [path]
            circle_items = [
                sub for sub in subpaths
                if isinstance(sub, list) and len(sub) >= 4 and str(sub[0]).upper() == "CIRCLE"
            ]
            for c_idx, sub in enumerate(circle_items):
                fx_mil = float(sub[1])
                fy_mil = float(sub[2])
                fr_mil = abs(float(sub[3]))
                if fr_mil <= 1e-6:
                    continue
                if side == "bottom":
                    fx_mil = -fx_mil
                wx_mm = _r_mm((cx_mil + fx_mil * ca - fy_mil * sa) * MIL_TO_MM)
                wy_mm = _r_mm((cy_mil + fx_mil * sa + fy_mil * ca) * MIL_TO_MM)
                d_mm = max(1e-4, _r_mm(2.0 * fr_mil * MIL_TO_MM))
                suffix = "" if len(circle_items) == 1 else f"_{c_idx + 1}"
                pads.append(
                    {
                        "pad_id": f"npth_{cid}_{fp_fill_id}{suffix}",
                        "component_key": comp_key,
                        "designator": designator,
                        "pad_number": f"NPTH_{fp_fill_id}{suffix}",
                        "layer": "multi",
                        "net_name": None,
                        "shape": "circle",
                        "shape_params": {},
                        "x_mm": wx_mm,
                        "y_mm": wy_mm,
                        "width_mm": d_mm,
                        "height_mm": d_mm,
                        "rotation_deg": 0.0,
                        "hole_diameter_mm": d_mm,
                        "slot_length_mm": 0.0,
                        "is_plated": False,
                    }
                )

    # Standalone PCB-level PADs and HOLE/NPTH FILLs (e.g. board mounting holes)
    for (rtype, rid), body in sorted(pcb_records.items(), key=lambda x: (x[0][0], x[0][1])):
        if rtype == "PAD":
            default_pad = body.get("defaultPad") if isinstance(body.get("defaultPad"), dict) else {}
            hole_mm, slot_mm = _extract_pad_hole(body.get("hole"))
            raw_w_mm = _r_mm(float(default_pad.get("width") or 0.0) * MIL_TO_MM)
            raw_h_mm = _r_mm(float(default_pad.get("height") or 0.0) * MIL_TO_MM)
            width_mm = raw_w_mm if raw_w_mm > 1e-4 else max(1e-4, hole_mm)
            height_mm = raw_h_mm if raw_h_mm > 1e-4 else max(1e-4, hole_mm)
            shape, shape_params = _map_pad_shape(default_pad, width_mm, height_mm)
            lid = int(body.get("layerId") or 12)
            layer_str = "top" if lid == 1 else ("bottom" if lid == 2 else "multi")
            net_name = str(body.get("netName") or "").strip() or None
            pads.append(
                {
                    "pad_id": f"pad_pcb_{rid}",
                    "component_key": None,
                    "designator": None,
                    "pad_number": str(body.get("num") or rid),
                    "layer": layer_str,
                    "net_name": net_name,
                    "shape": shape,
                    "shape_params": shape_params,
                    "x_mm": _r_mm((float(body.get("centerX") or 0.0) + float(body.get("padOffsetX") or 0.0)) * MIL_TO_MM),
                    "y_mm": _r_mm((float(body.get("centerY") or 0.0) + float(body.get("padOffsetY") or 0.0)) * MIL_TO_MM),
                    "width_mm": width_mm,
                    "height_mm": height_mm,
                    "rotation_deg": _normalize_deg(float(body.get("padAngle") or 0.0)),
                    "hole_diameter_mm": hole_mm,
                    "slot_length_mm": slot_mm,
                    "is_plated": bool(body.get("plated", True)) if hole_mm > 0.0 else False,
                }
            )
        elif rtype == "FILL" and body.get("layerId") == 47:
            path = body.get("path")
            if not isinstance(path, list):
                continue
            subpaths = path if (path and isinstance(path[0], list)) else [path]
            for c_idx, sub in enumerate(subpaths):
                if isinstance(sub, list) and len(sub) >= 4 and str(sub[0]).upper() == "CIRCLE":
                    d_mm = max(1e-4, _r_mm(2.0 * abs(float(sub[3])) * MIL_TO_MM))
                    pads.append(
                        {
                            "pad_id": f"npth_pcb_{rid}_{c_idx + 1}",
                            "component_key": None,
                            "designator": None,
                            "pad_number": f"NPTH_{rid}_{c_idx + 1}",
                            "layer": "multi",
                            "net_name": None,
                            "shape": "circle",
                            "shape_params": {},
                            "x_mm": _r_mm(float(sub[1]) * MIL_TO_MM),
                            "y_mm": _r_mm(float(sub[2]) * MIL_TO_MM),
                            "width_mm": d_mm,
                            "height_mm": d_mm,
                            "rotation_deg": 0.0,
                            "hole_diameter_mm": d_mm,
                            "slot_length_mm": 0.0,
                            "is_plated": False,
                        }
                    )

    # Vias
    vias: list[dict[str, Any]] = []
    for (rtype, rid), body in sorted(pcb_records.items(), key=lambda x: x[0][1]):
        if rtype != "VIA":
            continue
        raw_vtype = str(body.get("viaType") or "NORMAL").upper()
        via_type = "blind" if "BLIND" in raw_vtype else ("buried" if "BURIED" in raw_vtype else "through")
        net_name = str(body.get("netName") or "").strip() or None
        outer_d = max(1e-4, _r_mm(float(body.get("viaDiameter") or 0.0) * MIL_TO_MM))
        hole_d = max(1e-4, _r_mm(float(body.get("holeDiameter") or 0.0) * MIL_TO_MM))
        vias.append(
            {
                "via_id": f"via_{rid}",
                "via_type": via_type,
                "layer_from": 1,
                "layer_to": layer_count,
                "net_name": net_name,
                "x_mm": _r_mm(float(body.get("centerX") or 0.0) * MIL_TO_MM),
                "y_mm": _r_mm(float(body.get("centerY") or 0.0) * MIL_TO_MM),
                "outer_diameter_mm": outer_d,
                "hole_diameter_mm": hole_d,
                "is_plated": True,
            }
        )

    # Aggregate net connectivity from emitted pads and vias
    net_buckets: dict[str, dict[str, list[str]]] = defaultdict(lambda: {"pad_ids": [], "via_ids": []})
    for pad in pads:
        if pad["net_name"]:
            net_buckets[pad["net_name"]]["pad_ids"].append(pad["pad_id"])
    for via in vias:
        if via["net_name"]:
            net_buckets[via["net_name"]]["via_ids"].append(via["via_id"])

    nets = [
        {
            "net_name": net_name,
            "pad_ids": net_buckets[net_name]["pad_ids"],
            "via_ids": net_buckets[net_name]["via_ids"],
        }
        for net_name in sorted(net_buckets.keys())
    ]

    sha_after = compute_path_sha256(project_root)
    if sha_before != sha_after:
        raise TruthExtractionError("Read-only invariant violated: project SHA-256 changed during extraction.")

    project_id = str(meta_json.get("name") or project_root.name)
    return {
        "schema_version": "1.0",
        "meta": {
            "project_id": project_id,
            "project_path": str(project_root),
            "truth_mode": truth_mode,
            "client_version": client_version,
            "variant": variant_norm,
            "layer_count": layer_count,
            "origin_mm": origin_mm,
            "source_dir_sha256": sha_before,
        },
        "board_outline_mm": board_outline_mm,
        "outline_segments": outline_segments,
        "cutouts": cutouts,
        "components": components,
        "pads": pads,
        "vias": vias,
        "nets": nets,
    }
