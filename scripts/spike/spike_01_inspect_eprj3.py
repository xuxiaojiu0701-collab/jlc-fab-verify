"""Phase 0 Spike 01: Read-only inspector for EasyEDA Pro .eprj3 / .epcb2 / .evar files."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify.safety import assert_output_dir_isolated, compute_path_sha256


def _resolve_project_root(project_arg: Path) -> Path:
    resolved = project_arg.resolve()
    if resolved.is_file():
        return resolved.parent
    return resolved


def _extract_numeric_stats(obj: Any, stats: dict[str, float], key_hint: str = "") -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        val = float(obj)
        stats["count"] += 1
        stats["min"] = min(stats["min"], val)
        stats["max"] = max(stats["max"], val)
        if key_hint.lower() in {"x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "width", "height"}:
            stats["coord_like_count"] += 1
            stats["coord_min"] = min(stats["coord_min"], val)
            stats["coord_max"] = max(stats["coord_max"], val)
        return
    if isinstance(obj, list):
        for item in obj:
            _extract_numeric_stats(item, stats, key_hint)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _extract_numeric_stats(v, stats, str(k))


def _finalize_numeric_stats(stats: dict[str, float]) -> dict[str, Any]:
    clean_stats: dict[str, Any] = {}
    if stats["count"] > 0:
        clean_stats["min"] = stats["min"]
        clean_stats["max"] = stats["max"]
        clean_stats["count"] = int(stats["count"])
    if stats["coord_like_count"] > 0:
        clean_stats["coord_min"] = stats["coord_min"]
        clean_stats["coord_max"] = stats["coord_max"]
        clean_stats["coord_like_count"] = int(stats["coord_like_count"])
    return clean_stats


def _parse_epcb2_piped(text: str) -> dict[str, Any]:
    record_types: Counter[str] = Counter()
    doc_type_counts: Counter[str] = Counter()
    pcb_record_types: Counter[str] = Counter()
    canvas_units: dict[str, list[str]] = {}
    stats = {
        "count": 0,
        "min": float("inf"),
        "max": float("-inf"),
        "coord_like_count": 0,
        "coord_min": float("inf"),
        "coord_max": float("-inf"),
    }
    record_count = 0
    tombstone_count = 0
    current_doc_type = "UNKNOWN"

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "||" not in line:
            record_types["<unparsed_line>"] += 1
            continue
        head_str, rest = line.split("||", 1)
        if rest.endswith("|"):
            rest = rest[:-1]
        try:
            head = json.loads(head_str)
            body = json.loads(rest) if rest.strip() else None
        except json.JSONDecodeError:
            record_types["<unparsed_line>"] += 1
            continue

        rtype = str((head.get("type") if isinstance(head, dict) else None) or "<dict>")
        if rtype == "DOCHEAD":
            doc_type = str((body.get("docType") if isinstance(body, dict) else None) or "UNKNOWN")
            current_doc_type = doc_type
            doc_type_counts[doc_type] += 1
            record_types["DOCHEAD"] += 1
            record_count += 1
            continue

        if body is None or (isinstance(body, dict) and len(body) == 0):
            tombstone_count += 1
            continue

        record_count += 1
        record_types[rtype] += 1
        if current_doc_type == "PCB":
            pcb_record_types[rtype] += 1
        if rtype == "CANVAS" and isinstance(body, dict) and body.get("unit"):
            unit_str = str(body["unit"])
            units = canvas_units.setdefault(current_doc_type, [])
            if unit_str not in units:
                units.append(unit_str)
        _extract_numeric_stats(body, stats)

    return {
        "parse_mode": "epcb2_piped",
        "record_count": record_count,
        "tombstone_count": tombstone_count,
        "doc_type_counts": dict(doc_type_counts),
        "pcb_record_types": dict(pcb_record_types.most_common(30)),
        "canvas_units": canvas_units,
        "record_types": dict(record_types.most_common(30)),
        "numeric_stats": _finalize_numeric_stats(stats),
    }


def _parse_json_or_jsonl(file_path: Path) -> dict[str, Any]:
    text = file_path.read_text(encoding="utf-8", errors="replace").strip()
    record_types: Counter[str] = Counter()
    stats = {
        "count": 0,
        "min": float("inf"),
        "max": float("-inf"),
        "coord_like_count": 0,
        "coord_min": float("inf"),
        "coord_max": float("-inf"),
    }
    parse_mode = "unknown"
    record_count = 0

    if not text:
        return {"parse_mode": "empty", "record_count": 0, "record_types": {}, "numeric_stats": {}}

    try:
        parsed = json.loads(text)
        parse_mode = "json"
        if isinstance(parsed, dict):
            record_count = 1
            for k in parsed.keys():
                record_types[f"key:{k}"] += 1
        elif isinstance(parsed, list):
            record_count = len(parsed)
            for row in parsed:
                if isinstance(row, list) and row:
                    record_types[str(row[0])] += 1
                elif isinstance(row, dict):
                    record_types[str(row.get("type") or row.get("kind") or "dict")] += 1
        _extract_numeric_stats(parsed, stats)
    except json.JSONDecodeError:
        first_non_empty = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        if "||" in first_non_empty:
            return _parse_epcb2_piped(text)

        parse_mode = "jsonl"
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                record_types["<unparsed_line>"] += 1
                continue
            record_count += 1
            if isinstance(row, list) and row:
                record_types[str(row[0])] += 1
            elif isinstance(row, dict):
                rtype = row.get("type") or row.get("kind") or row.get("cmd") or "<dict>"
                record_types[str(rtype)] += 1
            _extract_numeric_stats(row, stats)

    return {
        "parse_mode": parse_mode,
        "record_count": record_count,
        "record_types": dict(record_types.most_common(30)),
        "numeric_stats": _finalize_numeric_stats(stats),
    }


def inspect_eprj3_project(project_arg: Path, out_dir: Path) -> dict[str, Any]:
    """Inspect .eprj3 directory structure and record schemas in pure read-only mode."""
    project_root = _resolve_project_root(project_arg)
    if not project_root.is_dir():
        raise FileNotFoundError(f"Project directory not found: {project_root}")

    assert_output_dir_isolated(out_dir, [project_root])
    sha_before = compute_path_sha256(project_root)

    ext_counts: Counter[str] = Counter()
    eprj3_files: list[str] = []
    epcb2_summaries: dict[str, Any] = {}
    evar_summaries: dict[str, Any] = {}
    esch2_files: list[str] = []

    for path in sorted(project_root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(project_root).as_posix()
        suffix = path.suffix.lower() or "<no_ext>"
        ext_counts[suffix] += 1

        if suffix == ".eprj3":
            eprj3_files.append(rel)
        elif suffix == ".epcb2":
            epcb2_summaries[rel] = _parse_json_or_jsonl(path)
        elif suffix == ".evar":
            evar_summaries[rel] = _parse_json_or_jsonl(path)
        elif suffix == ".esch2":
            esch2_files.append(rel)

    sha_after = compute_path_sha256(project_root)
    if sha_before != sha_after:
        raise RuntimeError("Read-only invariant violated: project SHA-256 changed!")

    report = {
        "project_root": str(project_root),
        "source_dir_sha256": sha_before,
        "read_only_verified": True,
        "extension_counts": dict(ext_counts),
        "eprj3_index_files": eprj3_files,
        "esch2_files": esch2_files,
        "epcb2_files": epcb2_summaries,
        "evar_files": evar_summaries,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "spike_01_eprj3_report.json"
    out_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 0 Spike 01: Inspect .eprj3 project.")
    parser.add_argument("--project", type=Path, required=True, help="Path to .eprj3 folder/file.")
    parser.add_argument("--out", type=Path, required=True, help="Output directory for JSON report.")
    args = parser.parse_args(argv)

    report = inspect_eprj3_project(args.project, args.out)
    print(f"Project: {report['project_root']}")
    print(f"SHA-256 (verified unchanged): {report['source_dir_sha256']}")
    print(f"Extensions: {report['extension_counts']}")
    print(f"PCB files inspected: {list(report['epcb2_files'].keys())}")
    print(f"Variant files inspected: {list(report['evar_files'].keys())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
