"""End-to-end verification pipeline orchestrator (Phase 2)."""

from __future__ import annotations

import ctypes
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__
from .aligner import AlignmentError, compute_rigid_alignment
from .checks import (
    check_bom_cpl,
    check_connectivity,
    check_cpl,
    check_drill,
    check_outline,
    check_pad_mask,
    check_stencil,
)
from .checks._common import make_finding, r6
from .exit_codes import (
    EXIT_CLI_UNAVAILABLE,
    EXIT_DEFECT,
    EXIT_INPUT_ERROR,
    EXIT_PARSE_OR_ALIGN_ERROR,
    EXIT_PASS,
)
from .fab_parser import FabParseError, load_fabrication_package
from .safety import UnsafeArchiveError
from .truth_extractor import (
    TruthExtractionError,
    UnknownVariantError,
    extract_design_truth,
    extract_design_truth_with_aux,
)
from .visualizer import render_verification_outputs

SEVERITY_ORDER = {"fatal": 0, "error": 1, "warn": 2}
DEFAULT_COVERAGE = [
    "outline_layers",
    "drill",
    "pad_mask",
    "stencil",
    "cpl",
    "bom_cpl",
    "connectivity",
]
DEFAULT_LIMITATIONS = [
    "Supports 1-layer to multi-layer (2/4/6/8+ layer) rigid single boards with through-hole PTH/NPTH only.",
    "Blind/buried vias, panelization (.epan2), rigid-flex, and ODB++/IPC-2581 are not supported.",
]


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("PageFaultCount", ctypes.c_uint32),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def get_peak_working_set_mb() -> float:
    """Return process peak working set / RSS in MiB with zero tracing overhead."""
    try:
        if sys.platform == "win32":
            kernel32 = ctypes.windll.kernel32
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            hproc = kernel32.GetCurrentProcess()
            pmc = _ProcessMemoryCounters()
            pmc.cb = ctypes.sizeof(_ProcessMemoryCounters)

            fn = getattr(kernel32, "K32GetProcessMemoryInfo", None)
            if fn is None:
                fn = ctypes.windll.psapi.GetProcessMemoryInfo
            fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
            fn.restype = ctypes.c_int
            if fn(hproc, ctypes.byref(pmc), pmc.cb):
                return round(float(pmc.PeakWorkingSetSize) / (1024.0 * 1024.0), 3)
            return 0.0

        import resource

        ru_maxrss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if sys.platform == "darwin":
            return round(ru_maxrss / (1024.0 * 1024.0), 3)
        return round(ru_maxrss / 1024.0, 3)
    except Exception:
        return 0.0


def _load_precomputed_truth(truth_path: Path) -> dict[str, Any]:
    try:
        data = json.loads(truth_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TruthExtractionError(f"Failed to read precomputed truth JSON '{truth_path}': {exc}") from exc
    if not isinstance(data, dict):
        raise TruthExtractionError(f"Precomputed truth JSON must be an object: '{truth_path}'.")
    required = {
        "schema_version",
        "meta",
        "board_outline_mm",
        "outline_segments",
        "cutouts",
        "components",
        "pads",
        "vias",
        "nets",
    }
    missing = sorted(required - set(data.keys()))
    if missing:
        raise TruthExtractionError(f"Precomputed truth JSON missing required keys: {missing}")
    meta = data.get("meta")
    if not isinstance(meta, dict):
        raise TruthExtractionError("Precomputed truth JSON 'meta' must be an object.")
    project_id = meta.get("project_id")
    if not isinstance(project_id, str) or not project_id.strip():
        raise TruthExtractionError("Precomputed truth JSON missing valid 'meta.project_id'.")
    lc = meta.get("layer_count")
    if isinstance(lc, bool) or not isinstance(lc, int) or lc < 1:
        raise TruthExtractionError("Precomputed truth JSON missing valid integer 'meta.layer_count' >= 1.")
    return data


def _has_any_fab_file(files_dict: dict[str, Any]) -> bool:
    for val in files_dict.values():
        if isinstance(val, list):
            if len(val) > 0:
                return True
        elif val is not None:
            return True
    return False


def _outline_bbox(design_truth: dict[str, Any]) -> tuple[float, float, float, float]:
    pts = design_truth.get("board_outline_mm") or [[0.0, 0.0]]
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _emit_error(msg: str, error_sink: list[str] | None) -> None:
    if error_sink is not None:
        error_sink.append(msg)
    else:
        print(msg, file=sys.stderr)


def run_verification(
    *,
    project_path: Path | None,
    truth_path: Path | None,
    package_path: Path,
    out_dir: Path,
    truth_mode: str = "direct",
    cli_path: Path | None = None,
    variant: str = "default",
    strict: bool = False,
    report_format: str = "all",
    overlay_format: str = "both",
    error_sink: list[str] | None = None,
) -> tuple[int, dict[str, Any] | None, list[Path]]:
    """Run read-only extraction, parsing, alignment, 7 checks, and visualization."""
    t_start = time.perf_counter()

    # 1. Design truth extraction / loading
    effective_mode = "precomputed" if truth_path is not None else truth_mode
    truth_aux: dict[str, Any] = {}
    if truth_path is not None:
        try:
            design_truth = _load_precomputed_truth(truth_path)
        except TruthExtractionError as exc:
            _emit_error(f"[ERROR] {exc}", error_sink)
            return EXIT_PARSE_OR_ALIGN_ERROR, None, []
    else:
        if truth_mode == "cli":
            if cli_path is None or not cli_path.exists():
                _emit_error(
                    "[ERROR] --truth-mode cli requested, but lceda-pro CLI executable is unavailable.",
                    error_sink,
                )
                return EXIT_CLI_UNAVAILABLE, None, []
        assert project_path is not None
        try:
            design_truth, truth_aux = extract_design_truth_with_aux(
                project_path,
                variant=variant,
                truth_mode=truth_mode,
                cli_path=cli_path,
            )
        except UnknownVariantError as exc:
            _emit_error(f"[ERROR] {exc}", error_sink)
            return EXIT_INPUT_ERROR, None, []
        except TruthExtractionError as exc:
            _emit_error(f"[ERROR] {exc}", error_sink)
            return EXIT_PARSE_OR_ALIGN_ERROR, None, []

    # 2. Fabrication package parsing
    try:
        parsed_fab = load_fabrication_package(package_path)
    except UnsafeArchiveError as exc:
        _emit_error(f"[ERROR] {exc}", error_sink)
        return EXIT_INPUT_ERROR, None, []
    except (FabParseError, OSError) as exc:
        _emit_error(f"[ERROR] {exc}", error_sink)
        return EXIT_PARSE_OR_ALIGN_ERROR, None, []

    if not _has_any_fab_file(parsed_fab.files):
        _emit_error(
            f"[ERROR] No recognized Gerber, drill, BOM, or CPL files found in '{package_path}'.",
            error_sink,
        )
        return EXIT_INPUT_ERROR, None, []

    # 3. Rigid alignment
    try:
        alignment = compute_rigid_alignment(design_truth, parsed_fab)
    except AlignmentError as exc:
        _emit_error(f"[ERROR] {exc}", error_sink)
        return EXIT_PARSE_OR_ALIGN_ERROR, None, []

    fab_index = parsed_fab.to_index_dict(alignment=alignment)
    effective_variant = str(design_truth["meta"].get("variant") or variant)
    layer_count = int(design_truth["meta"]["layer_count"])

    # 4. Alignment gate vs 7 deterministic checks
    degraded_checks: list[dict[str, Any]] = []
    raw_findings: list[dict[str, Any]] = []
    coverage: list[str]

    raster_coarse_um: float | None = None
    raster_fine_um: float | None = None
    if not alignment["passed"]:
        coverage = ["alignment"]
        tb = _outline_bbox(design_truth)
        cx = (tb[0] + tb[2]) * 0.5
        cy = (tb[1] + tb[3]) * 0.5
        scale_delta_pct = abs(float(alignment["scale_factor"]) - 1.0) * 100.0
        scale_failed = abs(float(alignment["scale_factor"]) - 1.0) > 0.001
        raw_findings.append(
            make_finding(
                check_type="alignment",
                severity="fatal",
                layer="multi",
                x=cx,
                y=cy,
                bbox_mm=tb,
                expected="Rigid alignment: scale_factor in [0.999, 1.001] and max_residual_mm <= 0.050 mm",
                actual=(
                    f"Alignment gate failed: scale_factor={alignment['scale_factor']}, "
                    f"max_residual_mm={alignment['max_residual_mm']} mm"
                ),
                delta=scale_delta_pct if scale_failed else float(alignment["max_residual_mm"]),
                delta_unit="percent" if scale_failed else "mm",
            )
        )
        for check_name in DEFAULT_COVERAGE:
            degraded_checks.append(
                {
                    "check_name": check_name,
                    "reason": (
                        "Skipped because rigid alignment gate failed "
                        f"(scale_factor={alignment['scale_factor']}, "
                        f"max_residual_mm={alignment['max_residual_mm']} mm)."
                    ),
                    "affected_files": [],
                    "fallback_applied": "Halted downstream checks at alignment gate.",
                }
            )
    else:
        coverage = list(DEFAULT_COVERAGE)
        fab_bundle = {
            "parsed_fab": parsed_fab,
            "fab_index": fab_index,
            "alignment": alignment,
            "thresholds": alignment["threshold_used"],
        }
        if truth_aux.get("paste_truth"):
            fab_bundle["designed_paste_truth"] = truth_aux["paste_truth"]
        if truth_aux.get("drill_truth"):
            fab_bundle["drill_truth"] = truth_aux["drill_truth"]
        if fab_index["files"].get("bom_file") is None and not parsed_fab.bom_rows:
            degraded_checks.append(
                {
                    "check_name": "bom_cpl",
                    "reason": "BOM file missing from fabrication package (bare PCB export).",
                    "affected_files": [],
                    "fallback_applied": "Skipped BOM reconciliation; remaining checks active.",
                }
            )
        if fab_index["files"].get("cpl_file") is None and not parsed_fab.cpl_rows:
            degraded_checks.append(
                {
                    "check_name": "cpl",
                    "reason": "CPL/PickAndPlace file missing from fabrication package (bare PCB export).",
                    "affected_files": [],
                    "fallback_applied": "Skipped CPL placement/rotation verification.",
                }
            )

        skip_pad_dependent = bool(design_truth.get("components")) and not bool(design_truth.get("pads"))
        if skip_pad_dependent:
            n_components = len(design_truth.get("components") or [])
            for cname in ("drill", "pad_mask", "stencil", "connectivity"):
                degraded_checks.append(
                    {
                        "check_name": cname,
                        "reason": (
                            f"Design truth has {n_components} components but 0 footprint pads "
                            "(footprint definitions missing from supplied PCB source); "
                            "pad-dependent check skipped to avoid false positives."
                        ),
                        "affected_files": [],
                        "fallback_applied": (
                            "truth_incomplete_footprints: provide the full .eprj3 project folder "
                            "for complete verification."
                        ),
                    }
                )
        elif not getattr(parsed_fab, "copper_ops_by_layer", {}):
            degraded_checks.append(
                {
                    "check_name": "connectivity",
                    "reason": "No copper Gerber layers available for 1-bit raster connectivity.",
                    "affected_files": [],
                    "fallback_applied": "Skipped raster connectivity check.",
                }
            )
        if not skip_pad_dependent and getattr(parsed_fab, "copper_ops_by_layer", {}):
            raster_coarse_um = check_connectivity.DEFAULT_COARSE_UM_PER_PX
            raster_fine_um = check_connectivity.DEFAULT_FINE_UM_PER_PX
            fab_bundle["raster_coarse_um_per_px"] = raster_coarse_um
            fab_bundle["raster_fine_um_per_px"] = raster_fine_um

        check_modules = (
            (check_outline, check_cpl, check_bom_cpl)
            if skip_pad_dependent
            else (
                check_outline,
                check_drill,
                check_pad_mask,
                check_stencil,
                check_cpl,
                check_bom_cpl,
                check_connectivity,
            )
        )
        for mod in check_modules:
            raw_findings.extend(mod.run_check(design_truth, fab_bundle))

    # Apply --strict promotion BEFORE deterministic sort & renumber
    if strict:
        for item in raw_findings:
            if item["severity"] == "warn":
                item["severity"] = "error"

    raw_findings.sort(
        key=lambda f: (
            SEVERITY_ORDER.get(str(f["severity"]), 9),
            str(f["check_type"]),
            str(f["layer"] or ""),
            float(f["location_mm"]["x"]),
            float(f["location_mm"]["y"]),
            str(f["expected"]),
        )
    )
    for idx, item in enumerate(raw_findings, start=1):
        item["finding_id"] = f"F-{idx:04d}"

    counts = {"fatal": 0, "error": 0, "warn": 0}
    for item in raw_findings:
        counts[str(item["severity"])] += 1
    status = "fail" if (counts["fatal"] + counts["error"]) > 0 else "pass"

    runtime_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
    peak_memory_mb = get_peak_working_set_mb()

    verify_findings: dict[str, Any] = {
        "schema_version": "1.0",
        "tool_version": __version__,
        "truth_mode": effective_mode,
        "variant": effective_variant,
        "layer_count": layer_count,
        "coverage": coverage,
        "limitations": list(DEFAULT_LIMITATIONS),
        "summary": {
            "status": status,
            "counts_by_severity": counts,
            "runtime_ms": runtime_ms,
            "peak_memory_mb": r6(peak_memory_mb),
            "raster_coarse_um_per_px": raster_coarse_um,
            "raster_fine_um_per_px": raster_fine_um,
            "threshold_used": alignment["threshold_used"],
            "degraded_checks": degraded_checks,
        },
        "findings": raw_findings,
    }

    written_files = render_verification_outputs(
        out_dir,
        design_truth,
        fab_index,
        verify_findings,
        parsed_fab=parsed_fab,
        report_format=report_format,
        overlay_format=overlay_format,
        project_path=project_path,
        truth_path=truth_path,
        package_path=package_path,
        strict=strict,
    )

    if not alignment["passed"]:
        return EXIT_PARSE_OR_ALIGN_ERROR, verify_findings, written_files
    return (EXIT_PASS if status == "pass" else EXIT_DEFECT), verify_findings, written_files
