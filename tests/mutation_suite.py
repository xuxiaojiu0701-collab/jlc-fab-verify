"""G6 8-class defect injection & benchmark suite for jlc-fab-verify."""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import io
import json
import math
import re
import shutil
import statistics
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import openpyxl

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for path_entry in (ROOT_DIR, SRC_DIR):
    if str(path_entry) not in sys.path:
        sys.path.insert(0, str(path_entry))

import validate_contracts
from jlc_fab_verify.aligner import align_package_to_truth
from jlc_fab_verify.exit_codes import EXIT_DEFECT, EXIT_PARSE_OR_ALIGN_ERROR, EXIT_PASS
from jlc_fab_verify.runner import get_peak_working_set_mb, run_verification
from jlc_fab_verify.safety import compute_path_sha256
from jlc_fab_verify.truth_extractor import extract_design_truth

DEFECT_CLASSES: tuple[str, ...] = (
    "drill_delete",
    "drill_enlarge",
    "copper_open",
    "copper_short",
    "cpl_rotate_90",
    "stencil_delete",
    "mask_delete",
    "bom_dnp",
)

CORE_FATAL_CLASSES: frozenset[str] = frozenset(
    {
        "drill_delete",
        "drill_enlarge",
        "copper_open",
        "copper_short",
        "cpl_rotate_90",
        "bom_dnp",
    }
)

GERBER_EXTS: frozenset[str] = frozenset(
    {".gtl", ".gbl", ".g1", ".g2", ".g3", ".g4", ".gts", ".gbs", ".gtp", ".gbp", ".gko"}
)


def _pygerber_available() -> bool:
    try:
        from pygerber.gerberx3.api.v2 import GerberFile  # noqa: F401

        return True
    except Exception:
        return False


def validate_gerber_with_pygerber(text: str) -> tuple[bool, str | None]:
    """Validate RS-274X text with pygerber when available."""
    try:
        from pygerber.gerberx3.api.v2 import GerberFile
    except Exception:
        return False, "pygerber_not_installed"
    try:
        GerberFile.from_str(text).parse()
    except Exception as exc:
        raise ValueError(f"pygerber strict parse failed: {type(exc).__name__}: {exc}") from exc
    return True, None


# ---------------------------------------------------------------------------
# Structure-preserving file mutators (Excellon, Gerber RS-274X, CPL, BOM .xlsx)
# ---------------------------------------------------------------------------


def _parse_excellon_coords(line: str) -> tuple[float, float] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith(";") or stripped.startswith("T") or stripped.startswith("M"):
        return None
    m_slot = re.match(
        r"^X([+-]?\d+(?:\.\d+)?)Y([+-]?\d+(?:\.\d+)?)G85X([+-]?\d+(?:\.\d+)?)Y([+-]?\d+(?:\.\d+)?)",
        stripped,
        re.IGNORECASE,
    )
    if m_slot:
        x0, y0, x1, y1 = (
            float(m_slot.group(1)),
            float(m_slot.group(2)),
            float(m_slot.group(3)),
            float(m_slot.group(4)),
        )
        return (x0 + x1) * 0.5, (y0 + y1) * 0.5
    m_hit = re.match(r"^X([+-]?\d+(?:\.\d+)?)Y([+-]?\d+(?:\.\d+)?)$", stripped, re.IGNORECASE)
    if m_hit:
        return float(m_hit.group(1)), float(m_hit.group(2))
    return None


def _find_excellon_header_end(lines: list[str]) -> int:
    for idx, ln in enumerate(lines):
        if ln.strip() == "%":
            return idx
    raise ValueError("Excellon header terminator '%' not found.")


def mutate_excellon_delete_hole(
    text: str,
    target_x_mm: float,
    target_y_mm: float,
    tol_mm: float = 0.05,
) -> tuple[str, int]:
    """Delete the single Excellon drill/slot closest to (target_x_mm, target_y_mm)."""
    lines = text.splitlines()
    hdr_end = _find_excellon_header_end(lines)
    best_idx: int | None = None
    best_dist = float("inf")
    for idx in range(hdr_end + 1, len(lines)):
        coords = _parse_excellon_coords(lines[idx])
        if coords is None:
            continue
        d = math.hypot(coords[0] - target_x_mm, coords[1] - target_y_mm)
        if d <= tol_mm and d < best_dist:
            best_dist = d
            best_idx = idx
    if best_idx is None:
        return text, 0
    new_lines = lines[:best_idx] + lines[best_idx + 1 :]
    trailing = "\n" if text.endswith("\n") else ""
    return "\n".join(new_lines) + trailing, 1


def mutate_excellon_enlarge_hole(
    text: str,
    target_x_mm: float,
    target_y_mm: float,
    delta_dia_mm: float,
    tol_mm: float = 0.05,
) -> tuple[str, int]:
    """Enlarge only the single target Excellon hit/slot by allocating a fresh T-tool."""
    lines = text.splitlines()
    hdr_end = _find_excellon_header_end(lines)
    tools: dict[str, float] = {}
    max_tool_num = 0
    for idx in range(hdr_end):
        m_tool = re.match(r"^T(\d+)C([\d.]+)$", lines[idx].strip(), re.IGNORECASE)
        if m_tool:
            num = int(m_tool.group(1))
            max_tool_num = max(max_tool_num, num)
            tools[f"T{num:02d}"] = float(m_tool.group(2))
            tools[f"T{num}"] = float(m_tool.group(2))

    active_tool: str | None = None
    best_idx: int | None = None
    best_tool: str | None = None
    best_dist = float("inf")
    for idx in range(hdr_end + 1, len(lines)):
        st = lines[idx].strip()
        m_sel = re.match(r"^T(\d+)$", st, re.IGNORECASE)
        if m_sel:
            num = int(m_sel.group(1))
            max_tool_num = max(max_tool_num, num)
            active_tool = st.upper()
            continue
        coords = _parse_excellon_coords(st)
        if coords is None:
            continue
        d = math.hypot(coords[0] - target_x_mm, coords[1] - target_y_mm)
        if d <= tol_mm and d < best_dist:
            best_dist = d
            best_idx = idx
            best_tool = active_tool

    if best_idx is None:
        return text, 0
    if best_tool is None or best_tool not in tools:
        raise ValueError(f"Active Excellon tool '{best_tool}' missing from M48 header.")

    new_tool = f"T{max_tool_num + 1:02d}"
    new_dia = tools[best_tool] + delta_dia_mm
    new_lines: list[str] = []
    for idx, ln in enumerate(lines):
        if idx == hdr_end:
            new_lines.append(f"{new_tool}C{new_dia:.5f}")
            new_lines.append(ln)
        elif idx == best_idx:
            new_lines.append(new_tool)
            new_lines.append(ln)
            new_lines.append(best_tool)
        else:
            new_lines.append(ln)
    trailing = "\n" if text.endswith("\n") else ""
    return "\n".join(new_lines) + trailing, 1


def mutate_excellon_move_npth_to_pth(
    npth_text: str,
    pth_text: str,
    target_x_mm: float,
    target_y_mm: float,
    tol_mm: float = 0.05,
) -> tuple[str, str]:
    """Move a matching NPTH hole from NPTH drill file into PTH drill file."""
    n_lines = npth_text.splitlines()
    n_hdr_end = _find_excellon_header_end(n_lines)
    n_tools: dict[str, float] = {}
    for idx in range(n_hdr_end):
        m_tool = re.match(r"^T(\d+)C([\d.]+)$", n_lines[idx].strip(), re.IGNORECASE)
        if m_tool:
            num = int(m_tool.group(1))
            n_tools[f"T{num:02d}"] = float(m_tool.group(2))
            n_tools[f"T{num}"] = float(m_tool.group(2))

    active_tool: str | None = None
    best_idx: int | None = None
    best_tool: str | None = None
    best_dist = float("inf")
    for idx in range(n_hdr_end + 1, len(n_lines)):
        st = n_lines[idx].strip()
        m_sel = re.match(r"^T(\d+)$", st, re.IGNORECASE)
        if m_sel:
            active_tool = st.upper()
            continue
        coords = _parse_excellon_coords(st)
        if coords is None:
            continue
        d = math.hypot(coords[0] - target_x_mm, coords[1] - target_y_mm)
        if d <= tol_mm and d < best_dist:
            best_dist = d
            best_idx = idx
            best_tool = active_tool

    if best_idx is None or best_tool is None or best_tool not in n_tools:
        raise ValueError(
            f"Target NPTH hole near ({target_x_mm:.3f}, {target_y_mm:.3f}) not found."
        )

    hole_dia = n_tools[best_tool]
    hit_line = n_lines[best_idx]
    new_npth_lines = n_lines[:best_idx] + n_lines[best_idx + 1 :]
    new_npth = "\n".join(new_npth_lines) + ("\n" if npth_text.endswith("\n") else "")

    p_lines = pth_text.splitlines()
    p_hdr_end = _find_excellon_header_end(p_lines)
    max_p_tool = 0
    for idx in range(len(p_lines)):
        m_t = re.match(r"^T(\d+)", p_lines[idx].strip(), re.IGNORECASE)
        if m_t:
            max_p_tool = max(max_p_tool, int(m_t.group(1)))
    fresh_tool = f"T{max_p_tool + 1:02d}"

    m30_idx = next(
        (i for i in range(len(p_lines) - 1, p_hdr_end, -1) if p_lines[i].strip().upper() == "M30"),
        len(p_lines),
    )
    new_p_lines: list[str] = []
    for idx, ln in enumerate(p_lines):
        if idx == p_hdr_end:
            new_p_lines.append(f"{fresh_tool}C{hole_dia:.5f}")
            new_p_lines.append(ln)
        elif idx == m30_idx:
            new_p_lines.append(fresh_tool)
            new_p_lines.append(hit_line)
            new_p_lines.append(ln)
        else:
            new_p_lines.append(ln)
    if m30_idx == len(p_lines):
        new_p_lines.extend([fresh_tool, hit_line, "M30"])
    new_pth = "\n".join(new_p_lines) + ("\n" if pth_text.endswith("\n") else "")
    return new_npth, new_pth


def _gerber_format_and_unit(text: str) -> tuple[int, bool]:
    m_fs = re.search(r"%FS[LT][AI]X(\d)(\d)Y\d(\d)\*%", text)
    dec = int(m_fs.group(2)) if m_fs else 5
    is_inch = "%MOIN*%" in text
    return dec, is_inch


def _mm_to_gerber_int(val_mm: float, dec: int, is_inch: bool) -> int:
    val = (val_mm / 25.4) if is_inch else val_mm
    return int(round(val * (10**dec)))


def _gerber_int_to_mm(raw_int: int, dec: int, is_inch: bool) -> float:
    val = float(raw_int) / (10**dec)
    return val * 25.4 if is_inch else val


def _insert_gerber_aperture_and_body(
    text: str,
    aperture_dia_mm: float,
    body_lines_fn: Callable[[int, int, bool], list[str]],
) -> str:
    lines = text.splitlines()
    dec, is_inch = _gerber_format_and_unit(text)
    max_code = 9
    last_add_idx = -1
    fs_mo_idx = -1
    m02_idx = -1

    for idx, ln in enumerate(lines):
        st = ln.strip()
        for m in re.finditer(r"%ADD(\d+)", st):
            max_code = max(max_code, int(m.group(1)))
            last_add_idx = idx
        if st.startswith("%FS") or st.startswith("%MO"):
            fs_mo_idx = idx
        if st == "M02*":
            m02_idx = idx

    insert_add_after = last_add_idx if last_add_idx >= 0 else fs_mo_idx
    if insert_add_after < 0:
        raise ValueError("Gerber header missing %ADD/%FS/%MO directives.")
    if m02_idx < 0:
        raise ValueError("Gerber terminator M02* not found.")

    new_code = max_code + 1
    dia_unit = (aperture_dia_mm / 25.4) if is_inch else aperture_dia_mm
    add_line = f"%ADD{new_code}C,{dia_unit:.5f}*%"
    inject_body = body_lines_fn(new_code, dec, is_inch)

    out_lines: list[str] = []
    for idx, ln in enumerate(lines):
        if idx == m02_idx:
            out_lines.extend(inject_body)
        out_lines.append(ln)
        if idx == insert_add_after:
            out_lines.append(add_line)

    trailing = "\n" if text.endswith("\n") else ""
    return "\n".join(out_lines) + trailing


def mutate_gerber_clear_cutout(
    text: str,
    x_mm: float,
    y_mm: float,
    diameter_mm: float,
) -> str:
    """Inject a %LPC*% circular flash in Gerber to create a copper open cutout."""

    def _body(code: int, dec: int, is_inch: bool) -> list[str]:
        ix = _mm_to_gerber_int(x_mm, dec, is_inch)
        iy = _mm_to_gerber_int(y_mm, dec, is_inch)
        return [
            "%LPC*%",
            f"D{code}*",
            f"G01X{ix}Y{iy}D03*",
            "%LPD*%",
        ]

    return _insert_gerber_aperture_and_body(text, diameter_mm, _body)


def mutate_gerber_add_bridge(
    text: str,
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    width_mm: float = 0.20,
) -> str:
    """Inject a %LPD*% trace bridging (x0_mm, y0_mm) to (x1_mm, y1_mm)."""

    def _body(code: int, dec: int, is_inch: bool) -> list[str]:
        ix0 = _mm_to_gerber_int(x0_mm, dec, is_inch)
        iy0 = _mm_to_gerber_int(y0_mm, dec, is_inch)
        ix1 = _mm_to_gerber_int(x1_mm, dec, is_inch)
        iy1 = _mm_to_gerber_int(y1_mm, dec, is_inch)
        return [
            "%LPD*%",
            f"D{code}*",
            f"G01X{ix0}Y{iy0}D02*",
            f"G01X{ix1}Y{iy1}D01*",
        ]

    return _insert_gerber_aperture_and_body(text, width_mm, _body)


def _rewrite_missing_modal_xy(line: str, cur_x_raw: int, cur_y_raw: int) -> str:
    """Ensure coordinate line explicitly contains both X and Y if modal predecessors are deleted."""
    st = line.strip()
    if re.search(r"D0[123]\*$", st) and not st.startswith("%") and not st.startswith("G04"):
        has_x = bool(re.search(r"X[+-]?\d+", st))
        has_y = bool(re.search(r"Y[+-]?\d+", st))
        if has_x and not has_y:
            return re.sub(r"(X[+-]?\d+)", rf"\1Y{cur_y_raw}", line, count=1)
        if has_y and not has_x:
            return re.sub(r"(Y[+-]?\d+)", rf"X{cur_x_raw}\1", line, count=1)
    return line


def mutate_gerber_delete_flash_or_region(
    text: str,
    target_x_mm: float,
    target_y_mm: float,
    tol_mm: float = 0.10,
) -> str:
    """Delete the single D03* flash or G36*..G37* region closest to (target_x_mm, target_y_mm)."""
    lines = text.splitlines()
    dec, is_inch = _gerber_format_and_unit(text)
    cur_x_raw = 0
    cur_y_raw = 0
    in_region = False
    region_start = -1
    region_pts: list[tuple[float, float]] = []
    # Candidates: (dist_mm, start_idx, end_idx_excl, end_x_raw, end_y_raw)
    candidates: list[tuple[float, int, int, int, int]] = []

    for idx, ln in enumerate(lines):
        st = ln.strip()
        if not st or st.startswith("G04") or st.startswith("%"):
            continue
        if st == "G36*" or st.startswith("G36*"):
            in_region = True
            region_start = idx
            region_pts = []
            continue

        mx = re.search(r"X([+-]?\d+)", st)
        my = re.search(r"Y([+-]?\d+)", st)
        if mx:
            cur_x_raw = int(mx.group(1))
        if my:
            cur_y_raw = int(my.group(1))
        xmm = _gerber_int_to_mm(cur_x_raw, dec, is_inch)
        ymm = _gerber_int_to_mm(cur_y_raw, dec, is_inch)

        if in_region:
            if mx or my:
                region_pts.append((xmm, ymm))
            if "G37*" in st:
                in_region = False
                if region_pts:
                    cx = (min(p[0] for p in region_pts) + max(p[0] for p in region_pts)) * 0.5
                    cy = (min(p[1] for p in region_pts) + max(p[1] for p in region_pts)) * 0.5
                    dist = math.hypot(cx - target_x_mm, cy - target_y_mm)
                    candidates.append((dist, region_start, idx + 1, cur_x_raw, cur_y_raw))
            continue

        if "D03*" in st:
            dist = math.hypot(xmm - target_x_mm, ymm - target_y_mm)
            candidates.append((dist, idx, idx + 1, cur_x_raw, cur_y_raw))

    if not candidates:
        raise ValueError("No D03* flashes or G36/G37 regions found in Gerber.")
    candidates.sort(key=lambda item: item[0])
    best_dist, s_idx, e_idx, end_x_raw, end_y_raw = candidates[0]
    if best_dist > tol_mm:
        raise ValueError(
            f"No Gerber flash/region within tol={tol_mm}mm of ({target_x_mm:.3f}, {target_y_mm:.3f}); "
            f"closest was {best_dist:.4f}mm."
        )

    out_lines = list(lines[:s_idx])
    tail_lines = list(lines[e_idx:])
    if tail_lines:
        for t_i, t_ln in enumerate(tail_lines):
            t_st = t_ln.strip()
            if not t_st or t_st.startswith("G04") or t_st.startswith("%"):
                continue
            tail_lines[t_i] = _rewrite_missing_modal_xy(t_ln, end_x_raw, end_y_raw)
            break
    out_lines.extend(tail_lines)
    trailing = "\n" if text.endswith("\n") else ""
    return "\n".join(out_lines) + trailing


def mutate_gerber_scale_outline(text: str, scale: float) -> str:
    """Uniformly scale body X/Y/I/J coordinates in an outline Gerber file."""
    out_lines: list[str] = []
    for ln in text.splitlines():
        st = ln.strip()
        if not st or st.startswith("G04") or st.startswith("%") or st == "M02*":
            out_lines.append(ln)
            continue
        if re.search(r"[XYIJ][+-]?\d+", st):
            scaled = re.sub(
                r"([XYIJ])([+-]?\d+)",
                lambda m: f"{m.group(1)}{int(round(int(m.group(2)) * scale))}",
                ln,
            )
            out_lines.append(scaled)
        else:
            out_lines.append(ln)
    trailing = "\n" if text.endswith("\n") else ""
    return "\n".join(out_lines) + trailing


def _detect_text_encoding(raw_bytes: bytes) -> str:
    if raw_bytes.startswith(b"\xff\xfe") or raw_bytes.startswith(b"\xfe\xff") or b"\x00" in raw_bytes[:200]:
        return "utf-16"
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    return "utf-8"


def _strip_quotes(tok: str) -> tuple[str, str]:
    st = tok.strip()
    if len(st) >= 2 and st[0] == '"' and st[-1] == '"':
        return st[1:-1], '"'
    return st, ""


def mutate_cpl_rotate_component(raw_bytes: bytes, designator: str, delta_deg: float = 90.0) -> bytes:
    """Rotate one CPL row's Rotation column by delta_deg preserving encoding & quoting."""
    enc = _detect_text_encoding(raw_bytes)
    text = raw_bytes.decode(enc)
    lines = text.splitlines()
    if not lines:
        raise ValueError("Empty CPL file.")
    delim = "\t" if "\t" in lines[0] else ","
    headers = [_strip_quotes(h)[0].lower() for h in lines[0].split(delim)]
    try:
        des_idx = next(i for i, h in enumerate(headers) if h in {"designator", "ref", "reference"})
        rot_idx = next(i for i, h in enumerate(headers) if h in {"rotation", "rot", "angle"})
    except StopIteration as exc:
        raise ValueError(f"CPL missing Designator/Rotation columns: {headers}") from exc

    found = False
    for r_idx in range(1, len(lines)):
        if not lines[r_idx].strip():
            continue
        parts = lines[r_idx].split(delim)
        if len(parts) <= max(des_idx, rot_idx):
            continue
        cur_des, _ = _strip_quotes(parts[des_idx])
        if cur_des == designator:
            cur_rot_str, quote = _strip_quotes(parts[rot_idx])
            new_rot = (float(cur_rot_str) + delta_deg) % 360.0
            rot_fmt = str(int(round(new_rot))) if abs(new_rot - round(new_rot)) < 1e-6 else f"{new_rot:.2f}"
            parts[rot_idx] = f"{quote}{rot_fmt}{quote}" if quote else rot_fmt
            lines[r_idx] = delim.join(parts)
            found = True
            break

    if not found:
        raise ValueError(f"CPL row for designator '{designator}' not found.")
    trailing = "\n" if text.endswith("\n") else ""
    return ("\n".join(lines) + trailing).encode(enc)


def mutate_bom_xlsx_remove_designator(raw_bytes: bytes, designator: str) -> bytes:
    """Remove a single designator (even from multi-designator grouped rows) from an .xlsx BOM."""
    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes))
    des_col: int | None = None
    qty_col: int | None = None
    header_row_idx: int | None = None
    target_ws = wb.active

    for ws in wb.worksheets:
        for r_idx in range(1, min(ws.max_row, 25) + 1):
            row_vals = [ws.cell(row=r_idx, column=c_idx).value for c_idx in range(1, ws.max_column + 1)]
            norm_vals = [str(v).strip().lower() if v is not None else "" for v in row_vals]
            if "designator" in norm_vals:
                target_ws = ws
                header_row_idx = r_idx
                des_col = norm_vals.index("designator") + 1
                if "quantity" in norm_vals:
                    qty_col = norm_vals.index("quantity") + 1
                break
        if des_col is not None:
            break

    if des_col is None or header_row_idx is None:
        raise ValueError("BOM .xlsx missing 'Designator' header column.")

    removed = False
    for r_idx in range(header_row_idx + 1, target_ws.max_row + 1):
        val = target_ws.cell(row=r_idx, column=des_col).value
        if val is None:
            continue
        tokens = [t.strip() for t in re.split(r"[,;\s]+", str(val)) if t.strip()]
        if designator not in tokens:
            continue
        remaining = [t for t in tokens if t != designator]
        if not remaining:
            target_ws.delete_rows(r_idx, 1)
        else:
            target_ws.cell(row=r_idx, column=des_col).value = ", ".join(remaining)
            if qty_col is not None:
                qval = target_ws.cell(row=r_idx, column=qty_col).value
                if isinstance(qval, (int, float)):
                    target_ws.cell(row=r_idx, column=qty_col).value = len(remaining)
        removed = True
        break

    if not removed:
        raise ValueError(f"Designator '{designator}' not found in BOM .xlsx.")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def mutate_cpl_remove_designators(raw_bytes: bytes, designators: set[str] | tuple[str, ...] | list[str]) -> bytes:
    """Remove rows matching any designator in `designators` from a CPL CSV/TSV."""
    targets = {str(d).strip() for d in designators}
    enc = _detect_text_encoding(raw_bytes)
    text = raw_bytes.decode(enc)
    lines = text.splitlines()
    if not lines:
        raise ValueError("Empty CPL file.")
    delim = "\t" if "\t" in lines[0] else ","
    headers = [_strip_quotes(h)[0].lower() for h in lines[0].split(delim)]
    try:
        des_idx = next(i for i, h in enumerate(headers) if h in {"designator", "ref", "reference"})
    except StopIteration as exc:
        raise ValueError(f"CPL missing Designator column: {headers}") from exc

    kept: list[str] = [lines[0]]
    removed_count = 0
    for ln in lines[1:]:
        if not ln.strip():
            continue
        parts = ln.split(delim)
        if len(parts) > des_idx:
            cur_des, _ = _strip_quotes(parts[des_idx])
            if cur_des in targets:
                removed_count += 1
                continue
        kept.append(ln)

    if removed_count == 0:
        raise ValueError(f"None of designators {sorted(targets)} found in CPL.")
    trailing = "\n" if text.endswith("\n") else ""
    return ("\n".join(kept) + trailing).encode(enc)


def mutate_bom_xlsx_remove_designators(raw_bytes: bytes, designators: set[str] | tuple[str, ...] | list[str]) -> bytes:
    """Remove multiple designators sequentially from an .xlsx BOM."""
    out = raw_bytes
    for des in designators:
        out = mutate_bom_xlsx_remove_designator(out, des)
    return out


def build_mutated_zip(
    base_zip: Path,
    dest_zip: Path,
    *,
    nested_mutator: Callable[[dict[str, bytes]], None] | None = None,
    nested_drop: set[str] | None = None,
    cpl_mutator: Callable[[bytes], bytes] | None = None,
    bom_mutator: Callable[[bytes], bytes] | None = None,
    pygerber_mode: str = "auto",
) -> dict[str, Any]:
    """Rewrite a fabrication package .zip in temp storage while validating mutated Gerbers."""
    drop_set = set(nested_drop or ())
    pygerber_checked = 0
    validate_pg = (pygerber_mode == "on") or (pygerber_mode == "auto" and _pygerber_available())

    with zipfile.ZipFile(base_zip, "r") as zin:
        infos = zin.infolist()
        has_nested_zip = any(info.filename.lower().endswith(".zip") for info in infos)
        top_entries: list[tuple[str, bytes]] = [(info.filename, zin.read(info.filename)) for info in infos]

    if has_nested_zip:
        with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as zout:
            for fname, raw in top_entries:
                low = fname.lower()
                if low.endswith(".zip"):
                    inner_files: dict[str, bytes] = {}
                    order: list[str] = []
                    with zipfile.ZipFile(io.BytesIO(raw), "r") as nzin:
                        for ninfo in nzin.infolist():
                            if ninfo.filename in drop_set:
                                continue
                            order.append(ninfo.filename)
                            inner_files[ninfo.filename] = nzin.read(ninfo.filename)

                    before_hashes = {k: hashlib.sha256(v).digest() for k, v in inner_files.items()}
                    if nested_mutator is not None:
                        nested_mutator(inner_files)

                    inner_buf = io.BytesIO()
                    with zipfile.ZipFile(inner_buf, "w", zipfile.ZIP_DEFLATED) as nzout:
                        for inner_name in order:
                            payload = inner_files[inner_name]
                            if (
                                validate_pg
                                and hashlib.sha256(payload).digest() != before_hashes.get(inner_name)
                                and Path(inner_name).suffix.lower() in GERBER_EXTS
                            ):
                                validate_gerber_with_pygerber(payload.decode("utf-8"))
                                pygerber_checked += 1
                            nzout.writestr(inner_name, payload)
                    raw = inner_buf.getvalue()
                elif (low.startswith("pick") or "cpl" in low) and low.endswith(".csv") and cpl_mutator is not None:
                    raw = cpl_mutator(raw)
                elif "bom" in low and low.endswith(".xlsx") and bom_mutator is not None:
                    raw = bom_mutator(raw)
                zout.writestr(fname, raw)
    else:
        flat_files: dict[str, bytes] = {}
        flat_order: list[str] = []
        before_hashes = {}
        for fname, raw in top_entries:
            if fname in drop_set:
                continue
            low = fname.lower()
            if (low.startswith("pick") or "cpl" in low) and low.endswith(".csv") and cpl_mutator is not None:
                raw = cpl_mutator(raw)
            elif "bom" in low and low.endswith(".xlsx") and bom_mutator is not None:
                raw = bom_mutator(raw)
            flat_order.append(fname)
            flat_files[fname] = raw
            before_hashes[fname] = hashlib.sha256(raw).digest()

        if nested_mutator is not None:
            nested_mutator(flat_files)

        with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as zout:
            for fname in flat_order:
                payload = flat_files[fname]
                if (
                    validate_pg
                    and hashlib.sha256(payload).digest() != before_hashes.get(fname)
                    and Path(fname).suffix.lower() in GERBER_EXTS
                ):
                    validate_gerber_with_pygerber(payload.decode("utf-8"))
                    pygerber_checked += 1
                zout.writestr(fname, payload)

    return {"pygerber_checked_files": pygerber_checked}


def build_dnp_evar_project(
    src_project: Path,
    dest_project: Path,
    *,
    variant_name: str,
    dnp_designators: list[str],
) -> Path:
    """Create a temp copy of src_project augmented with an .evar DNP variant file."""
    shutil.copytree(src_project, dest_project)
    evar_path = dest_project / "mutation_variant.evar"
    evar_payload = {"variants": {variant_name: {"dnp": list(dnp_designators)}}}
    evar_path.write_text(json.dumps(evar_payload, indent=2), encoding="utf-8")
    return dest_project


# ---------------------------------------------------------------------------
# Case specifications & matching predicates
# ---------------------------------------------------------------------------


FindingPredicate = Callable[[dict[str, Any]], bool]


@dataclass(frozen=True)
class MutationCaseSpec:
    case_id: str
    defect_class: str
    description: str
    is_core_fatal: bool
    expected_exit_code: int
    primary_matcher: FindingPredicate
    causal_matcher: FindingPredicate | None = None
    variant: str = "default"
    dnp_designators: tuple[str, ...] = ()
    nested_drop: tuple[str, ...] = ()
    nested_mutator: Callable[[dict[str, bytes]], None] | None = None
    cpl_mutator: Callable[[bytes], bytes] | None = None
    bom_mutator: Callable[[bytes], bytes] | None = None


@dataclass
class MutationCaseResult:
    case_id: str
    defect_class: str
    description: str
    is_core_fatal: bool
    exit_code: int
    expected_exit_code: int
    recalled: bool
    primary_hits: int
    causal_hits: int
    unexpected_fp_count: int
    unexpected_fps: list[str]
    contract_valid: bool
    runtime_ms: float
    pygerber_checked_files: int
    findings_total: int


def _near_xy(finding: dict[str, Any], x: float, y: float, max_dist_mm: float = 0.5) -> bool:
    loc = finding.get("location_mm") or {}
    return math.hypot(float(loc.get("x", 0.0)) - x, float(loc.get("y", 0.0)) - y) <= max_dist_mm


def _make_board_b_cases(board_dir: Path) -> tuple[list[MutationCaseSpec], list[MutationCaseSpec]]:
    project_dir = board_dir / "project"
    dt = extract_design_truth(project_dir)

    pads_by_key = {(str(p["designator"]), str(p["pad_number"])): p for p in dt["pads"]}
    pads_all = dt["pads"]
    vias_by_id = {str(v["via_id"]): v for v in dt["vias"]}

    def _pad(des: str, num: str) -> dict[str, Any]:
        return pads_by_key[(des, num)]

    # Helpers to build inner-zip Gerber/Excellon mutations
    def _mutate_pth_pair(
        fn: Callable[[str], tuple[str, int]],
        *,
        require_main: bool = True,
    ) -> Callable[[dict[str, bytes]], None]:
        def _apply(files: dict[str, bytes]) -> None:
            main_key = "Drill_PTH_Through.DRL"
            via_key = "Drill_PTH_Through_Via.DRL"
            new_main, cnt_main = fn(files[main_key].decode("utf-8"))
            if require_main and cnt_main == 0:
                raise ValueError(f"Expected drill mutation in {main_key}, matched 0 hits.")
            files[main_key] = new_main.encode("utf-8")
            if via_key in files:
                new_via, _ = fn(files[via_key].decode("utf-8"))
                files[via_key] = new_via.encode("utf-8")

        return _apply

    def _mutate_gerber_file(filename: str, fn: Callable[[str], str]) -> Callable[[dict[str, bytes]], None]:
        def _apply(files: dict[str, bytes]) -> None:
            files[filename] = fn(files[filename].decode("utf-8")).encode("utf-8")

        return _apply

    # Locate exact targets on Board-B
    p_j2_1 = _pad("J2", "1")
    p_j2_3 = _pad("J2", "3")
    slot_j1_13 = next(
        p
        for p in pads_all
        if p["designator"] == "J1"
        and p["pad_number"] == "13"
        and abs(float(p["slot_length_mm"]) - 1.0) < 0.05
    )
    via_gnd_1 = vias_by_id["via_0d951dfa3fd1e487"]
    via_gnd_2 = vias_by_id["via_224abcda9a63943f"]

    p_sw2_1 = _pad("SW2", "1")
    p_sw3_2 = _pad("SW3", "2")
    p_sw1_2 = _pad("SW1", "2")

    p_u1_32 = _pad("U1", "32")
    p_u1_33 = _pad("U1", "33")
    p_u1_42 = _pad("U1", "42")
    p_u1_43 = _pad("U1", "43")
    p_u1_8 = _pad("U1", "8")
    p_u1_9 = _pad("U1", "9")

    p_f1_1 = _pad("F1", "1")
    p_c14_1 = _pad("C14", "1")
    p_j1_a5 = _pad("J1", "A5")
    p_c1_1 = _pad("C1", "1")

    npth_pad = next(p for p in pads_all if p["designator"] == "J1" and p["hole_diameter_mm"] > 0 and not p["is_plated"])

    # Compute exact un-aligned fabrication coords for Gerber injections (Board-B alignment ~ 0)
    pkg_idx = align_package_to_truth(dt, __import__("jlc_fab_verify.fab_parser", fromlist=["load_fabrication_package"]).load_fabrication_package(board_dir / "fab_clean.zip"))
    al = pkg_idx["alignment"]
    dx, dy = float(al["dx_mm"]), float(al["dy_mm"])

    cases: list[MutationCaseSpec] = [
        # 1. drill_delete (3)
        MutationCaseSpec(
            case_id="M01_drill_delete_j2_1",
            defect_class="drill_delete",
            description="Delete PTH hole J2:1 (3V3)",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_pth_pair(
                lambda txt, x=p_j2_1["x_mm"] - dx, y=p_j2_1["y_mm"] - dy: mutate_excellon_delete_hole(txt, x, y)
            ),
            primary_matcher=lambda f, p=p_j2_1: (
                f["check_type"] == "drill"
                and f["severity"] == "fatal"
                and "Missing PTH" in f["actual"]
                and _near_xy(f, p["x_mm"], p["y_mm"])
            ),
            causal_matcher=lambda f, net=p_j2_1["net_name"]: (
                f["check_type"] == "net_open" and net in (f.get("net_names") or [])
            ),
        ),
        MutationCaseSpec(
            case_id="M02_drill_delete_j1_slot",
            defect_class="drill_delete",
            description="Delete PTH G85 slot J1:13 (GND)",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_pth_pair(
                lambda txt, x=slot_j1_13["x_mm"] - dx, y=slot_j1_13["y_mm"] - dy: mutate_excellon_delete_hole(txt, x, y)
            ),
            primary_matcher=lambda f, p=slot_j1_13: (
                f["check_type"] == "drill"
                and f["severity"] == "fatal"
                and "Missing PTH" in f["actual"]
                and _near_xy(f, p["x_mm"], p["y_mm"])
            ),
            causal_matcher=lambda f: f["check_type"] == "net_open" and "GND" in (f.get("net_names") or []),
        ),
        MutationCaseSpec(
            case_id="M03_drill_delete_gnd_via",
            defect_class="drill_delete",
            description="Delete GND stitching via from Drill_PTH_Through and Drill_PTH_Through_Via",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_pth_pair(
                lambda txt, x=via_gnd_1["x_mm"] - dx, y=via_gnd_1["y_mm"] - dy: mutate_excellon_delete_hole(txt, x, y)
            ),
            primary_matcher=lambda f, v=via_gnd_1: (
                f["check_type"] == "drill"
                and f["severity"] == "fatal"
                and "Missing PTH" in f["actual"]
                and _near_xy(f, v["x_mm"], v["y_mm"])
            ),
            causal_matcher=lambda f: f["check_type"] == "net_open" and "GND" in (f.get("net_names") or []),
        ),
        # 2. drill_enlarge (3)
        MutationCaseSpec(
            case_id="M04_drill_enlarge_j2_1",
            defect_class="drill_enlarge",
            description="Enlarge PTH pad hole J2:1 by +0.20 mm",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_pth_pair(
                lambda txt, x=p_j2_1["x_mm"] - dx, y=p_j2_1["y_mm"] - dy: mutate_excellon_enlarge_hole(txt, x, y, 0.20)
            ),
            primary_matcher=lambda f, p=p_j2_1: (
                f["check_type"] == "drill"
                and f["severity"] == "error"
                and "diameter" in f["actual"]
                and _near_xy(f, p["x_mm"], p["y_mm"])
            ),
            causal_matcher=lambda f, p=p_j2_1: (
                f["check_type"] == "drill"
                and f["severity"] == "error"
                and "Annular ring" in f["actual"]
                and _near_xy(f, p["x_mm"], p["y_mm"])
            ),
        ),
        MutationCaseSpec(
            case_id="M05_drill_enlarge_j2_3",
            defect_class="drill_enlarge",
            description="Enlarge PTH pad hole J2:3 by +0.45 mm",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_pth_pair(
                lambda txt, x=p_j2_3["x_mm"] - dx, y=p_j2_3["y_mm"] - dy: mutate_excellon_enlarge_hole(txt, x, y, 0.45)
            ),
            primary_matcher=lambda f, p=p_j2_3: (
                f["check_type"] == "drill"
                and f["severity"] == "error"
                and "diameter" in f["actual"]
                and _near_xy(f, p["x_mm"], p["y_mm"])
            ),
            causal_matcher=lambda f, p=p_j2_3: (
                f["check_type"] == "drill"
                and f["severity"] == "error"
                and "Annular ring" in f["actual"]
                and _near_xy(f, p["x_mm"], p["y_mm"])
            ),
        ),
        MutationCaseSpec(
            case_id="M06_drill_enlarge_gnd_via",
            defect_class="drill_enlarge",
            description="Enlarge GND stitching via by +0.15 mm",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_pth_pair(
                lambda txt, x=via_gnd_2["x_mm"] - dx, y=via_gnd_2["y_mm"] - dy: mutate_excellon_enlarge_hole(txt, x, y, 0.15)
            ),
            primary_matcher=lambda f, v=via_gnd_2: (
                f["check_type"] == "drill"
                and f["severity"] == "error"
                and "diameter" in f["actual"]
                and _near_xy(f, v["x_mm"], v["y_mm"])
            ),
            causal_matcher=lambda f, v=via_gnd_2: (
                f["check_type"] == "drill"
                and f["severity"] == "error"
                and "Annular ring" in f["actual"]
                and _near_xy(f, v["x_mm"], v["y_mm"])
            ),
        ),
        # 3. copper_open (3)
        MutationCaseSpec(
            case_id="M07_copper_open_boot0",
            defect_class="copper_open",
            description="Inject %LPC*% circular cutout on SW2:1 (BOOT0)",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopLayer.GTL",
                lambda txt, p=p_sw2_1: mutate_gerber_clear_cutout(
                    txt,
                    p["x_mm"] - dx,
                    p["y_mm"] - dy,
                    math.hypot(float(p["width_mm"]), float(p["height_mm"])) + 0.30,
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "net_open"
                and f["severity"] == "fatal"
                and "BOOT0" in (f.get("net_names") or [])
            ),
        ),
        MutationCaseSpec(
            case_id="M08_copper_open_key",
            defect_class="copper_open",
            description="Inject %LPC*% circular cutout on SW3:2 (KEY)",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopLayer.GTL",
                lambda txt, p=p_sw3_2: mutate_gerber_clear_cutout(
                    txt,
                    p["x_mm"] - dx,
                    p["y_mm"] - dy,
                    math.hypot(float(p["width_mm"]), float(p["height_mm"])) + 0.30,
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "net_open"
                and f["severity"] == "fatal"
                and "KEY" in (f.get("net_names") or [])
            ),
        ),
        MutationCaseSpec(
            case_id="M09_copper_open_nrst",
            defect_class="copper_open",
            description="Inject %LPC*% circular cutout on SW1:2 (NRST)",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopLayer.GTL",
                lambda txt, p=p_sw1_2: mutate_gerber_clear_cutout(
                    txt,
                    p["x_mm"] - dx,
                    p["y_mm"] - dy,
                    math.hypot(float(p["width_mm"]), float(p["height_mm"])) + 0.30,
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "net_open"
                and f["severity"] == "fatal"
                and "NRST" in (f.get("net_names") or [])
            ),
        ),
        # 4. copper_short (3)
        MutationCaseSpec(
            case_id="M10_copper_short_usb",
            defect_class="copper_short",
            description="Bridge U1:32 (USB_DM) <-> U1:33 (USB_DP) on TopLayer",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopLayer.GTL",
                lambda txt, a=p_u1_32, b=p_u1_33: mutate_gerber_add_bridge(
                    txt, a["x_mm"] - dx, a["y_mm"] - dy, b["x_mm"] - dx, b["y_mm"] - dy, 0.20
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "net_short"
                and f["severity"] == "fatal"
                and {"USB_DM", "USB_DP"}.issubset(set(f.get("net_names") or []))
            ),
        ),
        MutationCaseSpec(
            case_id="M11_copper_short_i2c1",
            defect_class="copper_short",
            description="Bridge U1:42 (SCL1) <-> U1:43 (SDA1) on TopLayer",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopLayer.GTL",
                lambda txt, a=p_u1_42, b=p_u1_43: mutate_gerber_add_bridge(
                    txt, a["x_mm"] - dx, a["y_mm"] - dy, b["x_mm"] - dx, b["y_mm"] - dy, 0.20
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "net_short"
                and f["severity"] == "fatal"
                and {"SCL1", "SDA1"}.issubset(set(f.get("net_names") or []))
            ),
        ),
        MutationCaseSpec(
            case_id="M12_copper_short_pwr",
            defect_class="copper_short",
            description="Bridge U1:8 (GND) <-> U1:9 (3V3) on TopLayer",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopLayer.GTL",
                lambda txt, a=p_u1_8, b=p_u1_9: mutate_gerber_add_bridge(
                    txt, a["x_mm"] - dx, a["y_mm"] - dy, b["x_mm"] - dx, b["y_mm"] - dy, 0.20
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "net_short"
                and f["severity"] == "fatal"
                and {"GND", "3V3"}.issubset(set(f.get("net_names") or []))
            ),
        ),
        # 5. cpl_rotate_90 (3)
        MutationCaseSpec(
            case_id="M13_cpl_rot90_u1",
            defect_class="cpl_rotate_90",
            description="Rotate MCU U1 +90 deg in CPL",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            cpl_mutator=lambda raw: mutate_cpl_rotate_component(raw, "U1", 90.0),
            primary_matcher=lambda f: (
                f["check_type"] == "cpl"
                and f["severity"] == "fatal"
                and "U1" in (f.get("designators") or [])
                and f.get("delta_unit") == "deg"
            ),
        ),
        MutationCaseSpec(
            case_id="M14_cpl_rot90_j1",
            defect_class="cpl_rotate_90",
            description="Rotate USB-C J1 +90 deg in CPL",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            cpl_mutator=lambda raw: mutate_cpl_rotate_component(raw, "J1", 90.0),
            primary_matcher=lambda f: (
                f["check_type"] == "cpl"
                and f["severity"] == "fatal"
                and "J1" in (f.get("designators") or [])
                and f.get("delta_unit") == "deg"
            ),
        ),
        MutationCaseSpec(
            case_id="M15_cpl_rot90_c1",
            defect_class="cpl_rotate_90",
            description="Rotate capacitor C1 +90 deg in CPL",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            cpl_mutator=lambda raw: mutate_cpl_rotate_component(raw, "C1", 90.0),
            primary_matcher=lambda f: (
                f["check_type"] == "cpl"
                and f["severity"] == "fatal"
                and "C1" in (f.get("designators") or [])
                and f.get("delta_unit") == "deg"
            ),
        ),
        # 6. stencil_delete (3)
        MutationCaseSpec(
            case_id="M16_stencil_delete_f1_1",
            defect_class="stencil_delete",
            description="Delete F1:1 D03* paste opening in GTP",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopPasteMaskLayer.GTP",
                lambda txt, p=p_f1_1: mutate_gerber_delete_flash_or_region(
                    txt, p["x_mm"] - dx, p["y_mm"] - dy, tol_mm=0.10
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "stencil"
                and f["severity"] == "error"
                and "F1" in (f.get("designators") or [])
                and "Missing stencil" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="M17_stencil_delete_u1_32",
            defect_class="stencil_delete",
            description="Delete U1:32 fine-pitch D03* paste opening in GTP",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopPasteMaskLayer.GTP",
                lambda txt, p=p_u1_32: mutate_gerber_delete_flash_or_region(
                    txt, p["x_mm"] - dx, p["y_mm"] - dy, tol_mm=0.10
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "stencil"
                and f["severity"] == "error"
                and "U1" in (f.get("designators") or [])
                and "Missing stencil" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="M18_stencil_delete_c14_1",
            defect_class="stencil_delete",
            description="Delete C14:1 paste opening in GTP",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopPasteMaskLayer.GTP",
                lambda txt, p=p_c14_1: mutate_gerber_delete_flash_or_region(
                    txt, p["x_mm"] - dx, p["y_mm"] - dy, tol_mm=0.10
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "stencil"
                and f["severity"] == "error"
                and "C14" in (f.get("designators") or [])
                and "Missing stencil" in f["actual"]
            ),
        ),
        # 7. mask_delete (3)
        MutationCaseSpec(
            case_id="M19_mask_delete_j1_a5",
            defect_class="mask_delete",
            description="Delete J1:A5 fine-pitch solder mask opening in GTS",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopSolderMaskLayer.GTS",
                lambda txt, p=p_j1_a5: mutate_gerber_delete_flash_or_region(
                    txt, p["x_mm"] - dx, p["y_mm"] - dy, tol_mm=0.10
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "pad_mask"
                and f["severity"] == "fatal"
                and "J1" in (f.get("designators") or [])
                and "completely covers pad" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="M20_mask_delete_c1_1",
            defect_class="mask_delete",
            description="Delete C1:1 solder mask opening in GTS",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopSolderMaskLayer.GTS",
                lambda txt, p=p_c1_1: mutate_gerber_delete_flash_or_region(
                    txt, p["x_mm"] - dx, p["y_mm"] - dy, tol_mm=0.10
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "pad_mask"
                and f["severity"] == "fatal"
                and "C1" in (f.get("designators") or [])
                and "completely covers pad" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="M21_mask_delete_u1_32",
            defect_class="mask_delete",
            description="Delete U1:32 solder mask opening in GTS",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber_file(
                "Gerber_TopSolderMaskLayer.GTS",
                lambda txt, p=p_u1_32: mutate_gerber_delete_flash_or_region(
                    txt, p["x_mm"] - dx, p["y_mm"] - dy, tol_mm=0.10
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "pad_mask"
                and f["severity"] == "fatal"
                and "U1" in (f.get("designators") or [])
                and "completely covers pad" in f["actual"]
            ),
        ),
        # 8. bom_dnp (6: 3 core fatal DNP-in-CPL + 3 BOM missing)
        MutationCaseSpec(
            case_id="M22_dnp_in_cpl_f1",
            defect_class="bom_dnp",
            description="Mark F1 DNP in .evar, remove F1 from BOM, keep F1 in CPL",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            variant="dnp_mut",
            dnp_designators=("F1",),
            bom_mutator=lambda raw: mutate_bom_xlsx_remove_designator(raw, "F1"),
            primary_matcher=lambda f: (
                f["check_type"] == "bom_cpl"
                and f["severity"] == "fatal"
                and "F1" in (f.get("designators") or [])
                and "DNP" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="M23_dnp_in_cpl_r1",
            defect_class="bom_dnp",
            description="Mark R1 DNP in .evar, remove R1 from multi-designator BOM row, keep in CPL",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            variant="dnp_mut",
            dnp_designators=("R1",),
            bom_mutator=lambda raw: mutate_bom_xlsx_remove_designator(raw, "R1"),
            primary_matcher=lambda f: (
                f["check_type"] == "bom_cpl"
                and f["severity"] == "fatal"
                and "R1" in (f.get("designators") or [])
                and "DNP" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="M24_dnp_in_cpl_c1",
            defect_class="bom_dnp",
            description="Mark C1 DNP in .evar, remove C1 from multi-designator BOM row, keep in CPL",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            variant="dnp_mut",
            dnp_designators=("C1",),
            bom_mutator=lambda raw: mutate_bom_xlsx_remove_designator(raw, "C1"),
            primary_matcher=lambda f: (
                f["check_type"] == "bom_cpl"
                and f["severity"] == "fatal"
                and "C1" in (f.get("designators") or [])
                and "DNP" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="M25_bom_missing_c14",
            defect_class="bom_dnp",
            description="Delete single-designator BOM row C14",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            bom_mutator=lambda raw: mutate_bom_xlsx_remove_designator(raw, "C14"),
            primary_matcher=lambda f: (
                f["check_type"] == "bom_cpl"
                and f["severity"] == "error"
                and "C14" in (f.get("designators") or [])
                and "missing from BOM" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="M26_bom_missing_c3",
            defect_class="bom_dnp",
            description="Delete C3 from multi-designator BOM row 'C1, C3, C15'",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            bom_mutator=lambda raw: mutate_bom_xlsx_remove_designator(raw, "C3"),
            primary_matcher=lambda f: (
                f["check_type"] == "bom_cpl"
                and f["severity"] == "error"
                and "C3" in (f.get("designators") or [])
                and "missing from BOM" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="M27_bom_missing_r2",
            defect_class="bom_dnp",
            description="Delete R2 from multi-designator BOM row 'R1, R2'",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            bom_mutator=lambda raw: mutate_bom_xlsx_remove_designator(raw, "R2"),
            primary_matcher=lambda f: (
                f["check_type"] == "bom_cpl"
                and f["severity"] == "error"
                and "R2" in (f.get("designators") or [])
                and "missing from BOM" in f["actual"]
            ),
        ),
    ]

    guards: list[MutationCaseSpec] = [
        MutationCaseSpec(
            case_id="G01_outline_scale_1pct",
            defect_class="structural_guard",
            description="Scale GKO outline by 1.01 (+1%) to verify anti-cheat alignment gate",
            is_core_fatal=False,
            expected_exit_code=EXIT_PARSE_OR_ALIGN_ERROR,
            nested_mutator=_mutate_gerber_file(
                "Gerber_BoardOutlineLayer.GKO",
                lambda txt: mutate_gerber_scale_outline(txt, 1.01),
            ),
            primary_matcher=lambda f: f["check_type"] == "alignment" and f["severity"] == "fatal",
        ),
        MutationCaseSpec(
            case_id="G02_missing_inner_layer",
            defect_class="structural_guard",
            description="Drop Gerber_InnerLayer2.G2 from nested Gerber archive",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            nested_drop=("Gerber_InnerLayer2.G2",),
            primary_matcher=lambda f: f["check_type"] == "outline_layers" and f["severity"] == "fatal",
            causal_matcher=lambda f: f["check_type"] in {"net_open", "outline_layers"},
        ),
        MutationCaseSpec(
            case_id="G03_npth_in_pth",
            defect_class="structural_guard",
            description="Move NPTH hole into Drill_PTH_Through.DRL",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=lambda files: _apply_move_npth(
                files, npth_pad["x_mm"] - dx, npth_pad["y_mm"] - dy
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "drill" and f["severity"] == "fatal" and "NPTH" in f["actual"]
            ),
            causal_matcher=lambda f, p=npth_pad: (
                f["check_type"] == "drill"
                and _near_xy(f, p["x_mm"], p["y_mm"])
            ),
        ),
    ]
    return cases, guards


def _apply_move_npth(files: dict[str, bytes], x_mm: float, y_mm: float) -> None:
    npth_txt = files["Drill_NPTH_Through.DRL"].decode("utf-8")
    pth_txt = files["Drill_PTH_Through.DRL"].decode("utf-8")
    new_npth, new_pth = mutate_excellon_move_npth_to_pth(npth_txt, pth_txt, x_mm, y_mm)
    files["Drill_NPTH_Through.DRL"] = new_npth.encode("utf-8")
    files["Drill_PTH_Through.DRL"] = new_pth.encode("utf-8")


def _make_board_c_cases(board_dir: Path) -> tuple[list[MutationCaseSpec], list[MutationCaseSpec]]:
    dnp_lite = ("C1", "R1", "R2")
    cases: list[MutationCaseSpec] = [
        MutationCaseSpec(
            case_id="BC01_lite_mismatch_default_pack",
            defect_class="bom_dnp",
            description="Run --variant lite on default package -> catch R1/R2/C1 DNP leak in BOM & CPL",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            variant="lite",
            primary_matcher=lambda f: (
                f["check_type"] == "bom_cpl"
                and f["severity"] == "fatal"
                and bool(set(f.get("designators") or []) & {"C1", "R1", "R2"})
                and "DNP" in f["actual"]
            ),
            causal_matcher=lambda f: (
                f["check_type"] == "bom_cpl"
                and f["severity"] == "error"
                and bool(set(f.get("designators") or []) & {"C1", "R1", "R2"})
                and "DNP" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="BC02_lite_clean_derived_pack",
            defect_class="bom_dnp",
            description="Verify derived lite clean export (R1/R2/C1 removed from BOM+CPL) passes --variant lite cleanly",
            is_core_fatal=True,
            expected_exit_code=EXIT_PASS,
            variant="lite",
            bom_mutator=lambda raw: mutate_bom_xlsx_remove_designators(raw, dnp_lite),
            cpl_mutator=lambda raw: mutate_cpl_remove_designators(raw, dnp_lite),
            primary_matcher=lambda _f: False,
        ),
        MutationCaseSpec(
            case_id="BC03_default_vs_lite_pack",
            defect_class="bom_dnp",
            description="Run --variant default on lite package -> catch missing R1/R2/C1 in BOM & CPL",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            variant="default",
            bom_mutator=lambda raw: mutate_bom_xlsx_remove_designators(raw, dnp_lite),
            cpl_mutator=lambda raw: mutate_cpl_remove_designators(raw, dnp_lite),
            primary_matcher=lambda f: (
                f["check_type"] == "bom_cpl"
                and bool(set(f.get("designators") or []) & {"C1", "R1", "R2"})
                and "missing from" in f["actual"]
            ),
        ),
        MutationCaseSpec(
            case_id="BC04_lite_single_dnp_leak_r1_cpl",
            defect_class="bom_dnp",
            description="Remove C1/R1/R2 from BOM and C1/R2 from CPL while leaving R1 in CPL under --variant lite",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            variant="lite",
            bom_mutator=lambda raw: mutate_bom_xlsx_remove_designators(raw, dnp_lite),
            cpl_mutator=lambda raw: mutate_cpl_remove_designators(raw, ("C1", "R2")),
            primary_matcher=lambda f: (
                f["check_type"] == "bom_cpl"
                and f["severity"] == "fatal"
                and "R1" in (f.get("designators") or [])
                and "DNP" in f["actual"]
            ),
        ),
    ]
    return cases, []


def _make_board_a_cases(board_dir: Path) -> tuple[list[MutationCaseSpec], list[MutationCaseSpec]]:
    project_dir = board_dir / "project"
    dt = extract_design_truth(project_dir)
    pads_by_key = {(str(p["designator"]), str(p["pad_number"])): p for p in dt["pads"]}
    pkg_idx = align_package_to_truth(
        dt,
        __import__("jlc_fab_verify.fab_parser", fromlist=["load_fabrication_package"]).load_fabrication_package(
            board_dir / "fab_clean.zip"
        ),
    )
    al = pkg_idx["alignment"]
    dx, dy = float(al["dx_mm"]), float(al["dy_mm"])

    p_c1_1 = pads_by_key[("C1", "1")]
    p_c1_2 = pads_by_key[("C1", "2")]
    p_r6_1 = pads_by_key[("R6", "1")]
    p_r6_2 = pads_by_key[("R6", "2")]
    pth_pad = next(p for p in dt["pads"] if float(p.get("hole_diameter_mm") or 0.0) > 0 and p.get("is_plated"))

    def _mutate_gerber(filename: str, fn: Callable[[str], str]) -> Callable[[dict[str, bytes]], None]:
        def _apply(files: dict[str, bytes]) -> None:
            files[filename] = fn(files[filename].decode("utf-8")).encode("utf-8")

        return _apply

    def _mutate_pth(fn: Callable[[str], tuple[str, int]]) -> Callable[[dict[str, bytes]], None]:
        def _apply(files: dict[str, bytes]) -> None:
            new_txt, cnt = fn(files["Drill_PTH_Through.DRL"].decode("utf-8"))
            if cnt == 0:
                raise ValueError("Expected Board-A PTH drill mutation hit >= 1.")
            files["Drill_PTH_Through.DRL"] = new_txt.encode("utf-8")

        return _apply

    # Natural GND/VCC unrouted ratlines already exist in Board-A's original .epcb2
    natural_open = lambda f: (  # noqa: E731
        f["check_type"] == "net_open" and set(f.get("net_names") or []) <= {"GND", "VCC"}
    )

    cases: list[MutationCaseSpec] = [
        MutationCaseSpec(
            case_id="BA01_drill_delete_pth",
            defect_class="drill_delete",
            description="Delete Board-A 0.9144mm PTH hole",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_pth(
                lambda txt, x=pth_pad["x_mm"] - dx, y=pth_pad["y_mm"] - dy: mutate_excellon_delete_hole(txt, x, y)
            ),
            primary_matcher=lambda f, p=pth_pad: (
                f["check_type"] == "drill"
                and f["severity"] == "fatal"
                and "Missing PTH" in f["actual"]
                and _near_xy(f, p["x_mm"], p["y_mm"])
            ),
            causal_matcher=natural_open,
        ),
        MutationCaseSpec(
            case_id="BA02_drill_enlarge_pth",
            defect_class="drill_enlarge",
            description="Enlarge Board-A 0.9144mm PTH hole by +0.30mm",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_pth(
                lambda txt, x=pth_pad["x_mm"] - dx, y=pth_pad["y_mm"] - dy: mutate_excellon_enlarge_hole(txt, x, y, 0.30)
            ),
            primary_matcher=lambda f, p=pth_pad: (
                f["check_type"] == "drill"
                and _near_xy(f, p["x_mm"], p["y_mm"])
                and ("diameter" in f["actual"].lower() or "annular" in f["actual"].lower())
            ),
            causal_matcher=natural_open,
        ),
        MutationCaseSpec(
            case_id="BA03_cpl_rotate_90_l1",
            defect_class="cpl_rotate_90",
            description="Rotate L1 by +90 deg in Board-A CPL",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            cpl_mutator=lambda raw: mutate_cpl_rotate_component(raw, "L1", 90.0),
            primary_matcher=lambda f: (
                f["check_type"] == "cpl"
                and f["severity"] == "fatal"
                and "L1" in (f.get("designators") or [])
            ),
            causal_matcher=natural_open,
        ),
        MutationCaseSpec(
            case_id="BA04_mask_delete_c1_2",
            defect_class="mask_delete",
            description="Delete C1:2 solder mask opening in Board-A GTS",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber(
                "Gerber_TopSolderMaskLayer.GTS",
                lambda txt, p=p_c1_2: mutate_gerber_delete_flash_or_region(
                    txt, p["x_mm"] - dx, p["y_mm"] - dy, tol_mm=0.10
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "pad_mask"
                and f["severity"] == "fatal"
                and "C1" in (f.get("designators") or [])
            ),
            causal_matcher=natural_open,
        ),
        MutationCaseSpec(
            case_id="BA05_stencil_delete_c1_2",
            defect_class="stencil_delete",
            description="Delete C1:2 paste opening in Board-A GTP",
            is_core_fatal=False,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber(
                "Gerber_TopPasteMaskLayer.GTP",
                lambda txt, p=p_c1_2: mutate_gerber_delete_flash_or_region(
                    txt, p["x_mm"] - dx, p["y_mm"] - dy, tol_mm=0.10
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "stencil"
                and f["severity"] == "error"
                and "C1" in (f.get("designators") or [])
            ),
            causal_matcher=natural_open,
        ),
        MutationCaseSpec(
            case_id="BA06_copper_short_r6",
            defect_class="copper_short",
            description="Bridge R6:1 (GND) and R6:2 (VCC) in Board-A TopLayer.GTL",
            is_core_fatal=True,
            expected_exit_code=EXIT_DEFECT,
            nested_mutator=_mutate_gerber(
                "Gerber_TopLayer.GTL",
                lambda txt: mutate_gerber_add_bridge(
                    txt,
                    p_r6_1["x_mm"] - dx,
                    p_r6_1["y_mm"] - dy,
                    p_r6_2["x_mm"] - dx,
                    p_r6_2["y_mm"] - dy,
                ),
            ),
            primary_matcher=lambda f: (
                f["check_type"] == "net_short"
                and f["severity"] == "fatal"
                and {"GND", "VCC"} <= set(f.get("net_names") or [])
            ),
            causal_matcher=natural_open,
        ),
    ]
    return cases, []


BOARD_CONFIGS: dict[str, dict[str, Any]] = {
    "board_b_4layer": {
        "dir": ROOT_DIR / "examples" / "board_b_4layer",
        "zip_name": "fab_clean.zip",
        "build_cases": _make_board_b_cases,
        "require_min_24": True,
        "allow_natural_net_open": False,
    },
    "board_c_variant": {
        "dir": ROOT_DIR / "examples" / "board_c_variant",
        "zip_name": "fab_default_clean.zip",
        "build_cases": _make_board_c_cases,
        "require_min_24": False,
        "allow_natural_net_open": False,
    },
    "board_a_2layer": {
        "dir": ROOT_DIR / "examples" / "board_a_2layer",
        "zip_name": "fab_clean.zip",
        "build_cases": _make_board_a_cases,
        "require_min_24": False,
        "allow_natural_net_open": True,
    },
}


# ---------------------------------------------------------------------------
# Single-case execution & suite evaluation
# ---------------------------------------------------------------------------


def run_single_mutation_case(
    board_dir: Path,
    spec: MutationCaseSpec,
    *,
    base_zip_name: str = "fab_clean.zip",
    pygerber_mode: str = "auto",
) -> MutationCaseResult:
    """Build mutated temporary inputs, execute run_verification(), and score findings."""
    base_project = board_dir / "project"
    base_zip = board_dir / base_zip_name

    with tempfile.TemporaryDirectory(prefix=f"jlc_mut_{spec.case_id}_") as tmp:
        tmp_path = Path(tmp)
        mut_zip = tmp_path / "fab_mutated.zip"
        meta = build_mutated_zip(
            base_zip,
            mut_zip,
            nested_mutator=spec.nested_mutator,
            nested_drop=set(spec.nested_drop),
            cpl_mutator=spec.cpl_mutator,
            bom_mutator=spec.bom_mutator,
            pygerber_mode=pygerber_mode,
        )

        if spec.dnp_designators:
            proj_to_use = build_dnp_evar_project(
                base_project,
                tmp_path / "proj_mut",
                variant_name=spec.variant,
                dnp_designators=list(spec.dnp_designators),
            )
        else:
            proj_to_use = base_project

        out_dir = tmp_path / "out"
        exit_code, verify_findings, _ = run_verification(
            project_path=proj_to_use,
            truth_path=None,
            package_path=mut_zip,
            out_dir=out_dir,
            variant=spec.variant,
            report_format="json",
            overlay_format="none",
        )

        vf_path = out_dir / "verify_findings.json"
        contract_valid = vf_path.is_file() and (validate_contracts.validate_instance("verify_findings", vf_path) == [])
        findings = (verify_findings or {}).get("findings") or []

        primary_hits = 0
        causal_hits = 0
        unexpected: list[str] = []
        if spec.expected_exit_code == EXIT_PASS:
            for f in findings:
                if spec.causal_matcher is not None and spec.causal_matcher(f):
                    causal_hits += 1
                else:
                    unexpected.append(
                        f"{f.get('check_type')}/{f.get('severity')}: {f.get('designators')} {f.get('net_names')} - {f.get('actual')}"
                    )
            recalled = (exit_code == EXIT_PASS) and (len(unexpected) == 0)
            primary_hits = 1 if recalled else 0
        else:
            for f in findings:
                if spec.primary_matcher(f):
                    primary_hits += 1
                elif spec.causal_matcher is not None and spec.causal_matcher(f):
                    causal_hits += 1
                else:
                    unexpected.append(
                        f"{f.get('check_type')}/{f.get('severity')}: {f.get('designators')} {f.get('net_names')} - {f.get('actual')}"
                    )
            recalled = (exit_code == spec.expected_exit_code) and (primary_hits >= 1)
        runtime_ms = float((verify_findings or {}).get("summary", {}).get("runtime_ms") or 0.0)

        return MutationCaseResult(
            case_id=spec.case_id,
            defect_class=spec.defect_class,
            description=spec.description,
            is_core_fatal=spec.is_core_fatal,
            exit_code=exit_code,
            expected_exit_code=spec.expected_exit_code,
            recalled=recalled,
            primary_hits=primary_hits,
            causal_hits=causal_hits,
            unexpected_fp_count=len(unexpected),
            unexpected_fps=unexpected,
            contract_valid=contract_valid,
            runtime_ms=runtime_ms,
            pygerber_checked_files=int(meta["pygerber_checked_files"]),
            findings_total=len(findings),
        )


def evaluate_mutation_summary(
    *,
    board_name: str,
    clean_baseline: dict[str, Any],
    case_results: list[MutationCaseResult],
    guard_results: list[MutationCaseResult],
    project_unchanged: bool,
    package_unchanged: bool,
    peak_working_set_mb: float,
    total_suite_wall_ms: float,
    pygerber_available: bool,
    require_min_24: bool = True,
) -> dict[str, Any]:
    """Aggregate G6 metrics and verify acceptance gates."""
    total_injected = len(case_results)
    total_tp = sum(1 for r in case_results if r.recalled)
    total_fn = total_injected - total_tp
    clean_fp = int(clean_baseline.get("unexpected_fp_count", clean_baseline.get("findings_count")) or 0)
    case_fp = sum(r.unexpected_fp_count for r in case_results) + sum(r.unexpected_fp_count for r in guard_results)
    total_fp = clean_fp + case_fp

    recall = round(total_tp / total_injected, 6) if total_injected else 0.0
    precision = round(total_tp / (total_tp + total_fp), 6) if (total_tp + total_fp) > 0 else 0.0
    f1 = round((2.0 * precision * recall) / (precision + recall), 6) if (precision + recall) > 0 else 0.0

    core_cases = [r for r in case_results if r.is_core_fatal]
    core_tp = sum(1 for r in core_cases if r.recalled)
    core_recall = round(core_tp / len(core_cases), 6) if core_cases else 0.0

    by_class: dict[str, Any] = {}
    for cls in DEFECT_CLASSES:
        cls_rows = [r for r in case_results if r.defect_class == cls]
        inj = len(cls_rows)
        tp = sum(1 for r in cls_rows if r.recalled)
        fn = inj - tp
        fp = sum(r.unexpected_fp_count for r in cls_rows)
        r_cls = round(tp / inj, 6) if inj else 0.0
        p_cls = round(tp / (tp + fp), 6) if (tp + fp) > 0 else 0.0
        rts = [r.runtime_ms for r in cls_rows]
        by_class[cls] = {
            "injected": inj,
            "tp": tp,
            "fn": fn,
            "fp": fp,
            "recall": r_cls,
            "precision": p_cls,
            "avg_runtime_ms": round(statistics.mean(rts), 2) if rts else 0.0,
            "max_runtime_ms": round(max(rts), 2) if rts else 0.0,
        }

    all_runtimes = [float(clean_baseline.get("runtime_ms") or 0.0)] + [r.runtime_ms for r in case_results] + [
        r.runtime_ms for r in guard_results
    ]
    sorted_rts = sorted(all_runtimes)
    p95_idx = max(0, min(len(sorted_rts) - 1, math.ceil(0.95 * len(sorted_rts)) - 1))

    all_contracts_valid = bool(clean_baseline.get("contracts_valid")) and all(
        r.contract_valid for r in case_results
    ) and all(r.contract_valid for r in guard_results)

    guards_passed = all(r.recalled and r.unexpected_fp_count == 0 for r in guard_results)

    gates = {
        "clean_zero_fp": bool(clean_baseline.get("passed")) and clean_fp == 0,
        "readonly_preserved": bool(project_unchanged and package_unchanged),
        "min_24_injections": (total_injected >= 24) if require_min_24 else (total_injected >= 1),
        "overall_recall_ge_95": recall >= 0.95,
        "core_fatal_recall_100": (core_recall == 1.0) if core_cases else True,
        "zero_unexpected_fp": total_fp == 0,
        "structural_guards_100": guards_passed,
        "peak_memory_lt_500mb": peak_working_set_mb < 500.0,
        "all_contracts_valid": all_contracts_valid,
    }

    pygerber_validated_files = sum(r.pygerber_checked_files for r in case_results) + sum(
        r.pygerber_checked_files for r in guard_results
    )

    return {
        "schema_version": "1.0",
        "board": board_name,
        "passed": all(gates.values()),
        "gates": gates,
        "readonly_sha256": {
            "project_unchanged": project_unchanged,
            "package_unchanged": package_unchanged,
        },
        "clean_baseline": clean_baseline,
        "metrics": {
            "total_injected": total_injected,
            "total_tp": total_tp,
            "total_fn": total_fn,
            "total_fp": total_fp,
            "recall": recall,
            "precision": precision,
            "f1": f1,
            "core_fatal_injected": len(core_cases),
            "core_fatal_tp": core_tp,
            "core_fatal_recall": core_recall,
            "by_class": by_class,
            "runtime_ms": {
                "min": round(min(sorted_rts), 2),
                "median": round(statistics.median(sorted_rts), 2),
                "mean": round(statistics.mean(sorted_rts), 2),
                "p95": round(sorted_rts[p95_idx], 2),
                "max": round(max(sorted_rts), 2),
                "total_suite_wall_ms": round(total_suite_wall_ms, 2),
            },
            "peak_working_set_mb": round(peak_working_set_mb, 3),
            "pygerber_available": pygerber_available,
            "pygerber_validated_files": pygerber_validated_files,
            "all_contracts_valid": all_contracts_valid,
        },
        "cases": [dataclasses.asdict(r) for r in case_results],
        "structural_guards": [dataclasses.asdict(r) for r in guard_results],
    }


def _render_markdown_report(summary: dict[str, Any]) -> str:
    m = summary["metrics"]
    cb = summary["clean_baseline"]
    rt = m["runtime_ms"]
    lines = [
        f"# G6 Mutation Suite Report ({summary['board']})",
        "",
        f"- **Overall Passed**: `{summary['passed']}`",
        f"- **Clean Baseline**: `exit_code={cb['exit_code']}`, `findings={cb['findings_count']}`, `runtime={cb['runtime_ms']} ms`, `contracts_valid={cb['contracts_valid']}`",
        f"- **Injected Cases**: `{m['total_tp']}/{m['total_injected']}` recalled (`Recall={m['recall']*100:.2f}%`, `Precision={m['precision']*100:.2f}%`, `F1={m['f1']*100:.2f}%`, `FP={m['total_fp']}`)",
        f"- **Core 6-Class Fatal Recall**: `{m['core_fatal_tp']}/{m['core_fatal_injected']}` (`{m['core_fatal_recall']*100:.2f}%`)",
        f"- **Latency (per verification)**: `min={rt['min']} ms`, `median={rt['median']} ms`, `mean={rt['mean']} ms`, `p95={rt['p95']} ms`, `max={rt['max']} ms` (suite wall `{rt['total_suite_wall_ms']} ms`)",
        f"- **Peak Working Set**: `{m['peak_working_set_mb']} MB` (`< 500 MB` gate: `{summary['gates']['peak_memory_lt_500mb']}`)",
        f"- **pygerber RS-274X Validation**: `available={m['pygerber_available']}`, `validated_files={m['pygerber_validated_files']}`",
        f"- **Read-only SHA-256**: `project_unchanged={summary['readonly_sha256']['project_unchanged']}`, `package_unchanged={summary['readonly_sha256']['package_unchanged']}`",
        "",
        "## Acceptance Gates",
        "",
        "| Gate | Passed |",
        "| :--- | :---: |",
    ]
    for gname, ok in summary["gates"].items():
        lines.append(f"| `{gname}` | `{'PASS' if ok else 'FAIL'}` |")

    lines.extend(
        [
            "",
            "## Per-Class Results (8 Defect Classes)",
            "",
            "| Class | Injected | TP | FN | FP | Recall | Precision | Avg Runtime (ms) |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for cls, row in m["by_class"].items():
        lines.append(
            f"| `{cls}` | {row['injected']} | {row['tp']} | {row['fn']} | {row['fp']} | "
            f"{row['recall']*100:.1f}% | {row['precision']*100:.1f}% | {row['avg_runtime_ms']:.2f} |"
        )

    lines.extend(
        [
            "",
            "## Structural & Alignment Guards",
            "",
            "| Case | Expected Exit | Actual Exit | Primary Hits | Unexpected FP | Status |",
            "| :--- | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for g in summary["structural_guards"]:
        status = "PASS" if (g["recalled"] and g["unexpected_fp_count"] == 0) else "FAIL"
        lines.append(
            f"| `{g['case_id']}` | `{g['expected_exit_code']}` | `{g['exit_code']}` | "
            f"{g['primary_hits']} | {g['unexpected_fp_count']} | `{status}` |"
        )
    lines.append("")
    return "\n".join(lines)


def run_mutation_suite(
    *,
    board: str = "board_b_4layer",
    out_dir: Path | None = None,
    pygerber_mode: str = "auto",
) -> dict[str, Any]:
    """Run clean baseline + 8-class mutation suite + structural guards on real board."""
    if board not in BOARD_CONFIGS:
        raise ValueError(f"Unknown board '{board}'. Available: {sorted(BOARD_CONFIGS)}")

    cfg = BOARD_CONFIGS[board]
    board_dir: Path = cfg["dir"]
    zip_name = str(cfg.get("zip_name") or "fab_clean.zip")
    allow_nat_open = bool(cfg.get("allow_natural_net_open", False))
    require_min_24 = bool(cfg.get("require_min_24", True))
    project_dir = board_dir / "project"
    package_zip = board_dir / zip_name

    proj_sha_before = compute_path_sha256(project_dir)
    pkg_sha_before = compute_path_sha256(package_zip)
    t_suite_start = time.perf_counter()

    # 1. Clean baseline run
    with tempfile.TemporaryDirectory(prefix="jlc_mut_clean_") as tmp_clean:
        clean_out = Path(tmp_clean) / "out"
        c_code, c_vf, _ = run_verification(
            project_path=project_dir,
            truth_path=None,
            package_path=package_zip,
            out_dir=clean_out,
            report_format="json",
            overlay_format="none",
        )
        contracts_ok = all(
            (clean_out / fn).is_file() and (validate_contracts.validate_instance(sc, clean_out / fn) == [])
            for sc, fn in (
                ("design_truth", "design_truth.json"),
                ("fab_package_index", "fab_package_index.json"),
                ("verify_findings", "verify_findings.json"),
            )
        )
        c_findings = (c_vf or {}).get("findings") or []
        c_summary = (c_vf or {}).get("summary") or {}
        if allow_nat_open:
            expected_nat = [
                f for f in c_findings
                if f.get("check_type") == "net_open" and set(f.get("net_names") or []) <= {"GND", "VCC"}
            ]
            unexpected_base = len(c_findings) - len(expected_nat)
            base_passed = (c_code == EXIT_DEFECT and len(expected_nat) == 2 and unexpected_base == 0)
        else:
            unexpected_base = len(c_findings)
            base_passed = (c_code == EXIT_PASS and c_summary.get("status") == "pass" and len(c_findings) == 0)
        clean_baseline = {
            "case_id": f"N00_{board}_clean",
            "passed": base_passed,
            "exit_code": c_code,
            "findings_count": len(c_findings),
            "unexpected_fp_count": unexpected_base,
            "runtime_ms": float(c_summary.get("runtime_ms") or 0.0),
            "peak_memory_mb": float(c_summary.get("peak_memory_mb") or 0.0),
            "contracts_valid": contracts_ok,
        }

    # 2. Injections + structural guards
    case_specs, guard_specs = cfg["build_cases"](board_dir)
    case_results = [
        run_single_mutation_case(board_dir, spec, base_zip_name=zip_name, pygerber_mode=pygerber_mode)
        for spec in case_specs
    ]
    guard_results = [
        run_single_mutation_case(board_dir, spec, base_zip_name=zip_name, pygerber_mode=pygerber_mode)
        for spec in guard_specs
    ]

    total_wall_ms = (time.perf_counter() - t_suite_start) * 1000.0
    proj_sha_after = compute_path_sha256(project_dir)
    pkg_sha_after = compute_path_sha256(package_zip)
    peak_ws_mb = get_peak_working_set_mb()

    summary = evaluate_mutation_summary(
        board_name=board,
        clean_baseline=clean_baseline,
        case_results=case_results,
        guard_results=guard_results,
        project_unchanged=(proj_sha_before == proj_sha_after),
        package_unchanged=(pkg_sha_before == pkg_sha_after),
        peak_working_set_mb=peak_ws_mb,
        total_suite_wall_ms=total_wall_ms,
        pygerber_available=_pygerber_available(),
        require_min_24=require_min_24,
    )

    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "mutation_report.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (out_dir / "mutation_report.md").write_text(
            _render_markdown_report(summary),
            encoding="utf-8",
        )

    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run G6 8-class mutation suite & benchmark.")
    parser.add_argument(
        "--board",
        default="board_b_4layer",
        choices=sorted(list(BOARD_CONFIGS.keys()) + ["all"]),
    )
    parser.add_argument("--out", type=Path, default=None, help="Output directory for JSON/Markdown reports.")
    parser.add_argument(
        "--validate-pygerber",
        choices=("auto", "on", "off"),
        default="auto",
        help="Validate mutated Gerber RS-274X syntax with pygerber.",
    )
    args = parser.parse_args(argv)

    if args.board != "all":
        summary = run_mutation_suite(
            board=args.board,
            out_dir=args.out,
            pygerber_mode=args.validate_pygerber,
        )
        print(_render_markdown_report(summary))
        return 0 if summary["passed"] else 1

    boards = ["board_b_4layer", "board_c_variant", "board_a_2layer"]
    summaries: list[dict[str, Any]] = []
    md_parts: list[str] = ["# G6 Multi-Board Mutation Suite Summary\n"]
    for bname in boards:
        sub_out = (args.out / bname) if args.out is not None else None
        res = run_mutation_suite(
            board=bname,
            out_dir=sub_out,
            pygerber_mode=args.validate_pygerber,
        )
        summaries.append(res)
        md_parts.append(_render_markdown_report(res))

    all_passed = all(bool(s.get("passed")) for s in summaries)
    combined = {
        "schema_version": "1.0",
        "board": "all",
        "passed": all_passed,
        "boards": {s["board"]: s for s in summaries},
    }
    combined_md = "\n---\n\n".join(md_parts)
    if args.out is not None:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "mutation_report_all.json").write_text(
            json.dumps(combined, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (args.out / "mutation_report_all.md").write_text(combined_md, encoding="utf-8")
    print(combined_md)
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
