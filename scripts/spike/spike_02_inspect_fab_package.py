"""Phase 0 Spike 02: Read-only inspector for Gerber, Excellon (G85), BOM (.csv/.xlsx), and CPL."""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

import openpyxl

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify.safety import (
    assert_output_dir_isolated,
    compute_path_sha256,
    safe_extract_zip,
)

FILE_FUNCTION_RE = re.compile(r"%TF\.FileFunction,([^*\r\n]+)\*")
G04_LAYER_RE = re.compile(r"G04\s+Layer:\s*([^*\r\n]+)\*", re.IGNORECASE)
EXCELLON_TOOL_RE = re.compile(r"^(T\d+)C([\d.]+)", re.IGNORECASE)
EXCELLON_HIT_RE = re.compile(r"^(?:X([-+\d.]+))?(?:Y([-+\d.]+))?$", re.IGNORECASE)
G85_SLOT_RE = re.compile(r"([XY][-+\d.]+.*?G85.*?[XY][-+\d.]+)", re.IGNORECASE)
DESIGNATOR_SPLIT_RE = re.compile(r"[,;\s]+")
HEADER_KEYWORDS = {
    "designator",
    "designators",
    "位号",
    "mid x",
    "footprint",
    "comment",
    "quantity",
    "rotation",
    "layer",
    "supplier part",
}


def _classify_fab_file(rel_path: str, head_text: str) -> str:
    m = FILE_FUNCTION_RE.search(head_text)
    if m:
        fn = m.group(1)
        if fn.startswith("Copper,L1,Top"):
            return "top_copper"
        if re.match(r"Copper,L\d+,Bot", fn):
            return "bottom_copper"
        if re.match(r"Copper,L\d+,Inr", fn):
            return "inner_copper"
        if fn.startswith("Soldermask,Top"):
            return "top_mask"
        if fn.startswith("Soldermask,Bot"):
            return "bottom_mask"
        if fn.startswith("Paste,Top"):
            return "top_paste"
        if fn.startswith("Paste,Bot"):
            return "bottom_paste"
        if fn.startswith("Profile"):
            return "outline"
        if fn.startswith("Plated"):
            return "drill_pth"
        if fn.startswith("NonPlated"):
            return "drill_npth"

    m_g04 = G04_LAYER_RE.search(head_text)
    if m_g04:
        layer_name = m_g04.group(1).strip()
        layer_lower = layer_name.lower()
        if layer_lower == "toplayer":
            return "top_copper"
        if layer_lower == "bottomlayer":
            return "bottom_copper"
        if re.match(r"^innerlayer\d+$", layer_lower):
            return "inner_copper"
        if layer_lower == "topsoldermasklayer":
            return "top_mask"
        if layer_lower == "bottomsoldermasklayer":
            return "bottom_mask"
        if layer_lower == "toppastemasklayer":
            return "top_paste"
        if layer_lower == "bottompastemasklayer":
            return "bottom_paste"
        if layer_lower == "boardoutlinelayer":
            return "outline"
        return "other"

    name = Path(rel_path).name.lower()
    suffix = Path(rel_path).suffix.lower()
    if suffix in {".csv", ".xlsx"}:
        if "bom" in name:
            return "bom_file"
        if any(
            tok in name
            for tok in ("cpl", "pickandplace", "pickplace", "pick_place", "centroid", "pos")
        ):
            return "cpl_file"
    if suffix in {".drl", ".txt", ".xln"}:
        if suffix == ".txt":
            head_upper = head_text.upper()
            has_excellon_sig = (
                "M48" in head_upper
                or "METRIC" in head_upper
                or "INCH" in head_upper
                or ";TYPE=" in head_upper
                or bool(re.search(r"^T\d+C[\d.]+", head_text, re.MULTILINE | re.IGNORECASE))
            )
            if not has_excellon_sig:
                return "other"
        if "npth" in name:
            return "drill_npth"
        if "pth" in name and "via" in name:
            return "drill_pth_via"
        if "pth" in name:
            return "drill_pth"
        return "drill_unknown"
    if name.endswith(".gtl") or "toplayer" in name:
        return "top_copper"
    if name.endswith(".gbl") or "bottomlayer" in name:
        return "bottom_copper"
    if re.search(r"inner\d+|\.g\d+$", name) and name.endswith(tuple(f".g{i}" for i in range(1, 20))):
        return "inner_copper"
    if name.endswith(".gts") or "topsolder" in name:
        return "top_mask"
    if name.endswith(".gbs") or "bottomsolder" in name:
        return "bottom_mask"
    if name.endswith(".gtp") or "toppaste" in name:
        return "top_paste"
    if name.endswith(".gbp") or "bottompaste" in name:
        return "bottom_paste"
    if name.endswith((".gko", ".gm1")) or "outline" in name:
        return "outline"
    return "other"


def _inspect_gerber(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    unit = "mm" if "%MOMM*" in text else ("inch" if "%MOIN*" in text else "unknown")
    fs_match = re.search(r"%FS([LT][AI]X\d+Y\d+)\*", text)
    ff_match = FILE_FUNCTION_RE.search(text)
    info: dict[str, Any] = {
        "unit": unit,
        "format_spec": fs_match.group(1) if fs_match else None,
        "x2_file_function": ff_match.group(1) if ff_match else None,
        "lpc_clear_count": text.count("%LPC*"),
        "lpd_dark_count": text.count("%LPD*"),
        "region_g36_count": len(re.findall(r"\bG36\*", text)),
        "macro_am_count": text.count("%AM"),
    }

    try:
        from pygerber.gerberx3.api.v2 import GerberFile  # type: ignore

        t0 = time.perf_counter()
        GerberFile.from_file(path).parse()
        info["pygerber_parse_ms"] = round((time.perf_counter() - t0) * 1000, 2)
    except ImportError:
        info["pygerber_parse_ms"] = None
    except Exception as exc:
        info["pygerber_error"] = str(exc)

    return info


def _parse_excellon_coord(token: str, unit: str) -> float:
    if "." in token:
        val = float(token)
    else:
        val = float(token) / 1000.0
    if unit == "inch":
        val *= 25.4
    return round(val, 3)


def _inspect_excellon(path: Path) -> tuple[dict[str, Any], set[tuple[float, float]]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    unit = "unknown"
    zero_suppression = "unknown"
    decimal_coords = False
    tools: dict[str, float] = {}
    hit_count = 0
    g85_samples: list[str] = []
    hit_coords: set[tuple[float, float]] = set()
    cur_x = 0.0
    cur_y = 0.0

    for ln in lines:
        upper = ln.upper()
        if upper.startswith("METRIC"):
            unit = "mm"
            if "TZ" in upper:
                zero_suppression = "TZ"
            elif "LZ" in upper:
                zero_suppression = "LZ"
        elif upper.startswith("INCH"):
            unit = "inch"
            if "TZ" in upper:
                zero_suppression = "TZ"
            elif "LZ" in upper:
                zero_suppression = "LZ"
        m_tool = EXCELLON_TOOL_RE.match(ln)
        if m_tool:
            tools[m_tool.group(1).upper()] = float(m_tool.group(2))
            continue
        m_slot = G85_SLOT_RE.search(ln)
        if m_slot:
            g85_samples.append(m_slot.group(1))
            if "." in ln:
                decimal_coords = True
            continue
        if (upper.startswith("X") or upper.startswith("Y")) and "G85" not in upper:
            hit_count += 1
            if "." in ln:
                decimal_coords = True
            m_xy = EXCELLON_HIT_RE.match(upper)
            if m_xy:
                if m_xy.group(1) is not None:
                    cur_x = _parse_excellon_coord(m_xy.group(1), unit)
                if m_xy.group(2) is not None:
                    cur_y = _parse_excellon_coord(m_xy.group(2), unit)
                hit_coords.add((cur_x, cur_y))

    info = {
        "unit": unit,
        "zero_suppression": zero_suppression,
        "decimal_coords": decimal_coords,
        "tools": tools,
        "drill_hit_count": hit_count,
        "g85_slot_count": len(g85_samples),
        "g85_samples": g85_samples[:5],
    }
    return info, hit_coords


def _find_header_row_idx(preview_rows: list[tuple[Any, ...]]) -> int:
    best_single = -1
    first_non_empty = 0
    found_non_empty = False
    for idx, row in enumerate(preview_rows[:20]):
        cells = [str(c).strip().lower() for c in (row or ()) if c is not None and str(c).strip() != ""]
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


def _read_table_rows(path: Path) -> tuple[str, list[str], list[dict[str, str]]]:
    if path.suffix.lower() == ".xlsx":
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            all_rows = list(ws.iter_rows(values_only=True))
            if not all_rows:
                return "xlsx", [], []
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
            return "xlsx", headers, records
        finally:
            wb.close()

    raw_bytes = path.read_bytes()
    encoding_used = "utf-8"
    text = ""
    encodings = (
        ("utf-16", "utf-8-sig", "utf-8", "gbk", "gb18030")
        if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff"))
        else ("utf-8-sig", "utf-8", "gbk", "gb18030", "utf-16")
    )
    for enc in encodings:
        try:
            text = raw_bytes.decode(enc)
            encoding_used = enc
            break
        except UnicodeDecodeError:
            continue
    if not text:
        text = raw_bytes.decode("utf-8", errors="replace")

    lines = text.splitlines()
    first_non_empty = next((ln for ln in lines if ln.strip()), "")
    delimiter = ","
    if first_non_empty.count("\t") > first_non_empty.count(","):
        delimiter = "\t"
    elif first_non_empty.count(";") > first_non_empty.count(",") and "," not in first_non_empty:
        delimiter = ";"

    reader = csv.DictReader(lines, delimiter=delimiter)
    headers = [h.strip() for h in (reader.fieldnames or [])]
    records = []
    for row in reader:
        cleaned = {(k or "").strip(): (v or "").strip() for k, v in row.items() if k is not None}
        if not cleaned or all(v == "" for v in cleaned.values()):
            continue
        records.append(cleaned)
    return f"csv:{encoding_used}", headers, records


def _inspect_bom(path: Path) -> dict[str, Any]:
    fmt, headers, rows = _read_table_rows(path)
    des_col = next(
        (h for h in headers if h.lower() in {"designator", "designators", "comment_ref", "位号"}),
        None,
    )
    expanded_designators = 0
    if des_col:
        for row in rows:
            tokens = [t for t in DESIGNATOR_SPLIT_RE.split(row.get(des_col, "")) if t]
            expanded_designators += len(tokens)
    return {
        "format": fmt,
        "headers": headers,
        "row_count": len(rows),
        "designator_column": des_col,
        "expanded_designator_count": expanded_designators,
    }


def _inspect_cpl(path: Path) -> dict[str, Any]:
    fmt, headers, rows = _read_table_rows(path)
    rot_col = next(
        (h for h in headers if h.lower() in {"rotation", "rot", "angle", "角度", "旋转"}),
        None,
    )
    side_col = next(
        (h for h in headers if h.lower() in {"layer", "side", "tb", "层", "正反面"}),
        None,
    )
    smd_col = next((h for h in headers if h.lower() == "smd"), None)
    rot_buckets: Counter[str] = Counter()
    side_counts: Counter[str] = Counter()
    smd_counts: Counter[str] = Counter()
    for row in rows:
        if rot_col and row.get(rot_col):
            try:
                deg = round(float(row[rot_col]) % 360.0, 2)
                rot_buckets[str(deg)] += 1
            except ValueError:
                rot_buckets["non_numeric"] += 1
        if side_col and row.get(side_col):
            side_counts[row[side_col].lower()] += 1
        if smd_col and row.get(smd_col):
            smd_counts[row[smd_col].lower()] += 1
    return {
        "format": fmt,
        "headers": headers,
        "row_count": len(rows),
        "rotation_column": rot_col,
        "side_column": side_col,
        "rotation_distribution": dict(rot_buckets),
        "side_distribution": dict(side_counts),
        "smd_distribution": dict(smd_counts),
        "has_ref_and_pad_coords": "Ref X" in headers and "Pad X" in headers,
    }


def _collect_fab_files(
    scan_root: Path,
    nested_root: Path,
    prefix: str = "",
    depth: int = 0,
    counter: list[int] | None = None,
) -> list[tuple[str, Path]]:
    if counter is None:
        counter = [0]
    collected: list[tuple[str, Path]] = []
    for file_path in sorted(scan_root.rglob("*")):
        if not file_path.is_file():
            continue
        rel = file_path.relative_to(scan_root).as_posix()
        full_rel = f"{prefix}/{rel}" if prefix else rel
        if file_path.suffix.lower() == ".zip" and depth < 2:
            counter[0] += 1
            dest_dir = nested_root / f"zip_{counter[0]}_{file_path.stem}"
            safe_extract_zip(file_path, dest_dir)
            collected.extend(
                _collect_fab_files(
                    dest_dir,
                    nested_root,
                    prefix=full_rel,
                    depth=depth + 1,
                    counter=counter,
                )
            )
            continue
        collected.append((full_rel, file_path))
    return collected


def inspect_fab_package(package_arg: Path, out_dir: Path) -> dict[str, Any]:
    """Inspect a manufacturing package (.zip or folder) without modifying inputs."""
    resolved = package_arg.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Package not found: {resolved}")

    assert_output_dir_isolated(out_dir, [resolved])
    sha_before = compute_path_sha256(resolved)

    with tempfile.TemporaryDirectory(prefix="jlc_spike02_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        nested_root = tmp_path / "_nested"
        if resolved.is_file():
            if resolved.suffix.lower() != ".zip":
                raise ValueError(f"Unsupported archive format: {resolved}")
            top_root = tmp_path / "_top"
            safe_extract_zip(resolved, top_root)
        else:
            top_root = resolved

        classified: dict[str, list[str]] = {}
        gerber_details: dict[str, Any] = {}
        drill_details: dict[str, Any] = {}
        bom_details: dict[str, Any] = {}
        cpl_details: dict[str, Any] = {}

        pth_hits: set[tuple[float, float]] = set()
        pth_via_hits: set[tuple[float, float]] = set()
        npth_hits: set[tuple[float, float]] = set()
        pth_hit_raw = 0
        pth_via_hit_raw = 0
        npth_hit_raw = 0
        has_pth = False
        has_pth_via = False

        for rel, file_path in _collect_fab_files(top_root, nested_root):
            head = ""
            if file_path.suffix.lower() not in {".xlsx", ".png", ".jpg", ".pdf", ".zip"}:
                head = file_path.read_text(encoding="utf-8", errors="replace")[:4096]
            role = _classify_fab_file(rel, head)
            classified.setdefault(role, []).append(rel)

            if role in {
                "top_copper",
                "bottom_copper",
                "inner_copper",
                "top_mask",
                "bottom_mask",
                "top_paste",
                "bottom_paste",
                "outline",
            }:
                gerber_details[rel] = _inspect_gerber(file_path)
            elif role in {"drill_pth", "drill_pth_via", "drill_npth", "drill_unknown"}:
                info, hits = _inspect_excellon(file_path)
                drill_details[rel] = info
                if role == "drill_pth":
                    has_pth = True
                    pth_hits |= hits
                    pth_hit_raw += info["drill_hit_count"]
                elif role == "drill_pth_via":
                    has_pth_via = True
                    pth_via_hits |= hits
                    pth_via_hit_raw += info["drill_hit_count"]
                elif role == "drill_npth":
                    npth_hits |= hits
                    npth_hit_raw += info["drill_hit_count"]
            elif role == "bom_file":
                bom_details[rel] = _inspect_bom(file_path)
            elif role == "cpl_file":
                cpl_details[rel] = _inspect_cpl(file_path)

    sha_after = compute_path_sha256(resolved)
    if sha_before != sha_after:
        raise RuntimeError("Read-only invariant violated: package SHA-256 changed!")

    drill_summary = {
        "pth_hit_total": pth_hit_raw,
        "pth_via_hit_total": pth_via_hit_raw,
        "npth_hit_total": npth_hit_raw,
        "pth_via_is_subset_of_pth": (pth_via_hits <= pth_hits) if (has_pth and has_pth_via) else None,
        "unique_pth_hits_deduped": len(pth_hits | pth_via_hits),
    }

    report = {
        "package_path": str(resolved),
        "package_sha256": sha_before,
        "read_only_verified": True,
        "classified_files": classified,
        "gerber_details": gerber_details,
        "drill_details": drill_details,
        "drill_summary": drill_summary,
        "bom_details": bom_details,
        "cpl_details": cpl_details,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "spike_02_fab_report.json"
    out_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 0 Spike 02: Inspect fabrication package.")
    parser.add_argument("--package", type=Path, required=True, help="Path to .zip or directory.")
    parser.add_argument("--out", type=Path, required=True, help="Output directory for JSON report.")
    args = parser.parse_args(argv)

    report = inspect_fab_package(args.package, args.out)
    print(f"Package: {report['package_path']}")
    print(f"SHA-256 (verified unchanged): {report['package_sha256']}")
    print(f"Classified roles: {report['classified_files']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
