"""EasyEDA Pro dual-mode client integration, API Gateway bridge, and .eext packager."""

from __future__ import annotations

import argparse
import base64
import binascii
import collections
import concurrent.futures
import email.parser
import email.policy
import errno
import gzip
import io
import json
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
import zipfile
from collections import Counter
from collections.abc import Sequence
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw

from . import __version__
from ._resources import resolve_bundled_path
from .agent_report import (
    build_remediation_playbook,
    classify_finding_root_cause,
    classify_finding_tier,
    compare_agent_reports,
)
from .cost_optimizer import analyze_order_cost_tips, evaluate_jlc_free_proto
from .enig_badge import (
    GITHUB_REPO_URL,
    BadgeAlreadySealedError,
    GitHubLookupError,
    StarNotFoundError,
    badge_health_summary,
    forge_badge,
    load_badge_state,
    set_badge_theme_enabled,
)
from .explain_zh import TIER_ZH, build_zh_summary, explain_finding_zh
from .safety import OutputPathConflictError, UnsafeArchiveError, assert_output_dir_isolated, safe_extract_zip
from .truth_extractor import TruthExtractionError, _find_epcb2_file, _resolve_project_and_meta, list_project_variants
from .win_tray import (
    get_autostart_status,
    open_desktop_window,
    run_server_with_tray,
    set_autostart_enabled,
    should_enable_tray,
    show_info_messagebox,
)

MM_TO_MIL = 1.0 / 0.0254
DEFAULT_GATEWAY_PORTS = tuple(range(49620, 49630))
DEFAULT_BRIDGE_PORT = 49635
BRIDGE_CANDIDATE_PORTS: tuple[int, ...] = (49635, 39635, 29635, 19635, 49636, 49637)
DEFAULT_EEXT_UUID = "6a6c63666162766572696679696e7370"
MAX_REQUEST_BODY_BYTES = 2 * 1024 * 1024
MAX_LIVE_UPLOAD_BODY_BYTES = 64 * 1024 * 1024
EXTENSION_ACTIVE_TTL_SEC = 20.0
MAX_RETAINED_TEMP_DIRS = 3
_VERIFY_EXEC_LOCK = threading.Lock()

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}
_LOOPBACK_ORIGIN_RE = re.compile(
    r"^http://(127\.0\.0\.1|localhost)(:\d{1,5})?$",
    re.IGNORECASE,
)
_EDITOR_ORIGIN_RE = re.compile(
    r"^https://(pro\.lceda\.cn|pro\.easyeda\.com)(:\d{1,5})?$",
    re.IGNORECASE,
)
_ALLOWED_ORIGIN_RE = re.compile(
    r"^(?:http://(127\.0\.0\.1|localhost)|https://(pro\.lceda\.cn|pro\.easyeda\.com))(:\d{1,5})?$",
    re.IGNORECASE,
)
_LOOPBACK_ONLY_ROUTE_PREFIXES = ("/autostart", "/mcp", "/remote/", "/push-report")
_FIXED_ZIP_TIME = (2026, 12, 10, 0, 0, 0)
_SAFE_CROP_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.png$")
_SAFE_LIVE_EXTS = {".zip", ".xlsx", ".csv", ".tsv", ".txt"}
_JS_EXPORT_RE = re.compile(
    r"(?:exports\.([A-Za-z_$][A-Za-z0-9_$]*)\s*=|function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(|"
    r"\b([A-Za-z_$][A-Za-z0-9_$]*)\s*:)"
)


def _r3(value: float) -> float:
    val = round(float(value), 3)
    return 0.0 if val == -0.0 else val


def _r4(value: float) -> float:
    val = round(float(value), 4)
    return 0.0 if val == -0.0 else val


def _validate_loopback_url(url: str) -> str:
    """Validate that url uses http scheme on 127.0.0.1 or localhost only."""
    cleaned = str(url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() != "http":
        raise ValueError(f"Only http:// loopback gateway URLs are permitted (got {url!r}).")
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback EasyEDA API Gateway host '{host}'. "
            "Only 127.0.0.1 and localhost are allowed."
        )
    if parsed.port is None:
        raise ValueError(f"Gateway URL must specify an explicit port: {url!r}")
    return cleaned


def _validate_loopback_host(host: str) -> str:
    cleaned = str(host or "").strip().lower()
    if cleaned not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing to bind companion bridge on non-loopback host '{host}'. "
            "Only 127.0.0.1 and localhost are allowed."
        )
    return cleaned


def _allowed_cors_origin(origin: str | None, *, route: str | None = None) -> str | None:
    """Route-scoped CORS: privileged local endpoints accept loopback only; editor endpoints accept pro.lceda.cn/pro.easyeda.com."""
    if not origin or origin == "null":
        return None
    if _LOOPBACK_ORIGIN_RE.match(origin):
        return origin
    route_str = str(route or "").strip()
    if route_str and any(
        route_str == pfx or (pfx.endswith("/") and route_str.startswith(pfx))
        for pfx in _LOOPBACK_ONLY_ROUTE_PREFIXES
    ):
        return None
    if _EDITOR_ORIGIN_RE.match(origin):
        return origin
    return None


def _safe_cleanup_tempdir(td: tempfile.TemporaryDirectory[str]) -> None:
    try:
        td.cleanup()
    except OSError:
        pass


def finding_to_mil_geometry(
    finding: dict[str, Any],
    *,
    min_pad_mil: float = 80.0,
) -> dict[str, Any]:
    """Convert a finding's mm center/bbox into EasyEDA Pro mil canvas geometry."""
    loc = finding.get("location_mm")
    if isinstance(loc, dict):
        x_mm = float(loc.get("x", 0.0))
        y_mm = float(loc.get("y", 0.0))
        raw_bbox = loc.get("bbox_mm")
    else:
        x_mm = float(finding.get("x", 0.0))
        y_mm = float(finding.get("y", 0.0))
        raw_bbox = finding.get("bbox_mm")

    if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
        x0_mm, y0_mm, x1_mm, y1_mm = [float(v) for v in raw_bbox]
    else:
        x0_mm, y0_mm, x1_mm, y1_mm = x_mm - 0.5, y_mm - 0.5, x_mm + 0.5, y_mm + 0.5

    if x1_mm < x0_mm:
        x0_mm, x1_mm = x1_mm, x0_mm
    if y1_mm < y0_mm:
        y0_mm, y1_mm = y1_mm, y0_mm

    x_mil = _r3(x_mm * MM_TO_MIL)
    y_mil = _r3(y_mm * MM_TO_MIL)
    left_mil = _r3(x0_mm * MM_TO_MIL)
    bottom_mil = _r3(y0_mm * MM_TO_MIL)
    right_mil = _r3(x1_mm * MM_TO_MIL)
    top_mil = _r3(y1_mm * MM_TO_MIL)

    width_mil = max(right_mil - left_mil, 10.0)
    height_mil = max(top_mil - bottom_mil, 10.0)
    pad_x = max(float(min_pad_mil), width_mil * 0.6)
    pad_y = max(float(min_pad_mil), height_mil * 0.6)

    return {
        "x_mm": _r4(x_mm),
        "y_mm": _r4(y_mm),
        "bbox_mm": [_r4(x0_mm), _r4(y0_mm), _r4(x1_mm), _r4(y1_mm)],
        "x_mil": x_mil,
        "y_mil": y_mil,
        "bbox_mil": [left_mil, bottom_mil, right_mil, top_mil],
        "zoom_region_mil": {
            "left": _r3(left_mil - pad_x),
            "right": _r3(right_mil + pad_x),
            "top": _r3(top_mil + pad_y),
            "bottom": _r3(bottom_mil - pad_y),
        },
    }


def extract_raw_primitive_ids(pcb_primitive_ids: list[str] | None) -> list[str]:
    """Normalize internal IDs (cmp_<cid>, pad_<cid>_<fp>) while preserving originals."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in pcb_primitive_ids or []:
        tok = str(raw or "").strip()
        if not tok:
            continue
        candidates: list[str] = []
        if tok.startswith("cmp_") and len(tok) > 4:
            candidates.append(tok[4:])
        elif tok.startswith("pad_"):
            parts = tok.split("_")
            if len(parts) >= 3 and parts[1]:
                candidates.append(parts[1])
        candidates.append(tok)
        for cand in candidates:
            if cand not in seen:
                seen.add(cand)
                out.append(cand)
    return out


def _enrich_finding(
    finding: dict[str, Any],
    *,
    variant: str,
) -> dict[str, Any]:
    designators = [str(d) for d in (finding.get("designators") or []) if d]
    net_names = [str(n) for n in (finding.get("net_names") or []) if n]
    layer = finding.get("layer")
    layers = [str(layer)] if layer else []

    rcc = finding.get("root_cause_code") or classify_finding_root_cause(finding)
    likely_cause, steps, editor = build_remediation_playbook(
        str(rcc),
        variant=variant,
        designators=designators,
        net_names=net_names,
        layers=layers,
    )
    enriched = dict(finding)
    enriched["root_cause_code"] = str(rcc)
    enriched["likely_cause"] = finding.get("likely_cause") or likely_cause
    enriched["remediation_steps"] = list(finding.get("remediation_steps") or steps)
    enriched["easyeda_editor"] = str(finding.get("easyeda_editor") or editor)
    enriched["raw_primitive_ids"] = extract_raw_primitive_ids(finding.get("pcb_primitive_ids"))
    enriched["mil_geometry"] = finding_to_mil_geometry(enriched)
    tier = classify_finding_tier(enriched, str(rcc))
    enriched["finding_tier"] = tier
    enriched["zh_tier"] = TIER_ZH.get(tier, tier)
    enriched.update(explain_finding_zh(enriched, str(rcc), variant))
    return enriched


def normalize_findings_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize verify_findings.json or agent_report.json into a unified bridge payload."""
    if not isinstance(data, dict):
        raise ValueError("Findings payload must be a JSON object.")

    if data.get("report_type") == "jlc_fab_verify_agent_report":
        board = data.get("board") if isinstance(data.get("board"), dict) else {}
        variant = str(board.get("variant") or "default")
        findings: list[dict[str, Any]] = []
        for grp in data.get("root_cause_groups") or []:
            rcc = str(grp.get("root_cause_code") or "UNKNOWN")
            severity = str(grp.get("severity") or "error")
            check_type = str(grp.get("check_type") or "outline_layers")
            likely_cause = str(grp.get("likely_cause") or "")
            steps = list(grp.get("remediation_steps") or [])
            target_obj = grp.get("easyeda_pro_target") or {}
            editor = str(target_obj.get("editor") or "pcb")
            grp_layers = [str(x) for x in (grp.get("layers") or []) if x]
            emitted_ids: set[str] = set()
            for loc in grp.get("affected_locations_mm") or []:
                fid = str(loc.get("finding_id") or grp.get("group_id") or "F-0001")
                emitted_ids.add(fid)
                x_mm = float(loc.get("x", 0.0))
                y_mm = float(loc.get("y", 0.0))
                item = {
                    "finding_id": fid,
                    "check_type": check_type,
                    "severity": severity,
                    "layer": loc.get("layer"),
                    "net_names": list(loc.get("net_names") or grp.get("net_names") or []),
                    "designators": list(loc.get("designators") or grp.get("designators") or []),
                    "pcb_primitive_ids": [],
                    "location_mm": {
                        "x": x_mm,
                        "y": y_mm,
                        "bbox_mm": [x_mm - 0.5, y_mm - 0.5, x_mm + 0.5, y_mm + 0.5],
                    },
                    "expected": str(loc.get("expected") or ""),
                    "actual": str(loc.get("actual") or ""),
                    "delta": loc.get("delta"),
                    "delta_unit": loc.get("delta_unit"),
                    "confidence": "high",
                    "evidence_crop_path": loc.get("evidence_crop"),
                    "root_cause_code": rcc,
                    "likely_cause": likely_cause,
                    "remediation_steps": steps,
                    "easyeda_editor": editor,
                }
                findings.append(_enrich_finding(item, variant=variant))

            zoom_mm = target_obj.get("zoom_mm")
            if isinstance(zoom_mm, (list, tuple)) and len(zoom_mm) >= 2:
                zx_mm, zy_mm = float(zoom_mm[0]), float(zoom_mm[1])
            else:
                zx_mm, zy_mm = 0.0, 0.0
            for raw_fid in grp.get("finding_ids") or []:
                fid = str(raw_fid or "").strip()
                if not fid or fid in emitted_ids:
                    continue
                emitted_ids.add(fid)
                fallback_item = {
                    "finding_id": fid,
                    "check_type": check_type,
                    "severity": severity,
                    "layer": grp_layers[0] if grp_layers else None,
                    "net_names": list(grp.get("net_names") or []),
                    "designators": list(grp.get("designators") or []),
                    "pcb_primitive_ids": [],
                    "location_mm": {
                        "x": zx_mm,
                        "y": zy_mm,
                        "bbox_mm": [zx_mm - 0.5, zy_mm - 0.5, zx_mm + 0.5, zy_mm + 0.5],
                    },
                    "expected": "",
                    "actual": (
                        f"Truncated location in agent_report.json ({grp.get('count')} findings in group '{rcc}'); "
                        "using group target centroid."
                    ),
                    "delta": None,
                    "delta_unit": None,
                    "confidence": "medium",
                    "evidence_crop_path": None,
                    "root_cause_code": rcc,
                    "likely_cause": likely_cause,
                    "remediation_steps": steps,
                    "easyeda_editor": editor,
                }
                findings.append(_enrich_finding(fallback_item, variant=variant))
        agent_counts = dict(data.get("counts") or {"fatal": 0, "error": 0, "warn": 0, "total": len(findings)})
        adv_cnt = sum(1 for f in findings if f.get("finding_tier") == "advisory")
        agent_degraded = [dict(dc) for dc in (data.get("degraded_checks") or []) if isinstance(dc, dict)]
        rt_raw = data.get("runtime_ms")
        pm_raw = data.get("peak_memory_mb")
        return {
            "source_type": "agent_report",
            "tool_version": str(data.get("tool_version") or __version__),
            "variant": variant,
            "layer_count": int(board.get("layer_count") or 2),
            "status": "pass" if str(data.get("verdict") or "").upper() == "PASS" else "fail",
            "counts": agent_counts,
            "advisory_count": adv_cnt,
            "degraded_checks": agent_degraded,
            "runtime_ms": float(rt_raw) if isinstance(rt_raw, (int, float)) else None,
            "peak_memory_mb": float(pm_raw) if isinstance(pm_raw, (int, float)) else None,
            "zh_summary": build_zh_summary(agent_counts, degraded_checks=agent_degraded, advisory_count=adv_cnt),
            "findings": findings,
        }

    if "findings" in data and isinstance(data["findings"], list):
        variant = str(data.get("variant") or "default")
        summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
        raw_counts = summary.get("counts_by_severity") or {"fatal": 0, "error": 0, "warn": 0}
        degraded_checks = [dict(dc) for dc in (summary.get("degraded_checks") or []) if isinstance(dc, dict)]
        findings = [_enrich_finding(item, variant=variant) for item in data["findings"]]
        counts_out = {
            "fatal": int(raw_counts.get("fatal", 0)),
            "error": int(raw_counts.get("error", 0)),
            "warn": int(raw_counts.get("warn", 0)),
            "total": len(findings),
        }
        adv_cnt = sum(1 for f in findings if f.get("finding_tier") == "advisory")
        return {
            "source_type": "verify_findings",
            "tool_version": str(data.get("tool_version") or __version__),
            "variant": variant,
            "layer_count": int(data.get("layer_count") or 2),
            "status": str(summary.get("status") or ("fail" if findings else "pass")),
            "counts": counts_out,
            "advisory_count": adv_cnt,
            "degraded_checks": degraded_checks,
            "runtime_ms": summary.get("runtime_ms"),
            "peak_memory_mb": summary.get("peak_memory_mb"),
            "zh_summary": build_zh_summary(counts_out, degraded_checks=degraded_checks, advisory_count=adv_cnt),
            "findings": findings,
        }

    raise ValueError("Unrecognized JSON format: expected verify_findings.json or agent_report.json.")


def load_findings_from_path(report_path: Path) -> dict[str, Any]:
    """Load and normalize findings from a report directory or JSON file."""
    path = Path(report_path)
    if path.is_dir():
        vf_path = path / "verify_findings.json"
        ag_path = path / "agent_report.json"
        if vf_path.is_file():
            target = vf_path
        elif ag_path.is_file():
            target = ag_path
        else:
            raise FileNotFoundError(
                f"Neither verify_findings.json nor agent_report.json found in '{path}'."
            )
    elif path.is_file():
        target = path
    else:
        raise FileNotFoundError(f"Report path does not exist: '{path}'")

    raw = json.loads(target.read_text(encoding="utf-8"))
    payload = normalize_findings_payload(raw)
    payload["report_file"] = str(target.resolve())
    return payload


def _load_agent_report_if_present(report_path: Path | None) -> dict[str, Any] | None:
    if report_path is None:
        return None
    p = Path(report_path)
    ag_path = p / "agent_report.json" if p.is_dir() else p
    if not ag_path.is_file():
        return None
    try:
        data = json.loads(ag_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("report_type") == "jlc_fab_verify_agent_report":
            return data
    except (OSError, json.JSONDecodeError):
        return None
    return None


def _extract_alignment_summary(
    report_dir: Path | None,
    agent_report: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if report_dir is not None:
        idx_path = Path(report_dir) / "fab_package_index.json"
        if idx_path.is_file():
            try:
                idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(idx_data, dict) and isinstance(idx_data.get("alignment"), dict):
                    return dict(idx_data["alignment"])
            except (OSError, json.JSONDecodeError):
                pass
    if isinstance(agent_report, dict):
        board = agent_report.get("board")
        if isinstance(board, dict):
            if isinstance(board.get("alignment"), dict):
                return dict(board["alignment"])
            if any(k in board for k in ("alignment_passed", "max_residual_mm", "scale_factor")):
                return {
                    "passed": bool(board.get("alignment_passed", True)),
                    "max_residual_mm": board.get("max_residual_mm"),
                    "scale_factor": board.get("scale_factor"),
                }
    return None


def build_ai_fix_prompt(
    payload: dict[str, Any],
    agent_report: dict[str, Any] | None = None,
    *,
    finding_id: str | None = None,
) -> str:
    """Build a compact, sanitized Markdown diagnosis prompt for any LLM or AI coding agent."""
    findings = list(payload.get("findings") or [])
    if finding_id is not None:
        target_upper = str(finding_id).strip().upper()
        findings = [f for f in findings if str(f.get("finding_id") or "").strip().upper() == target_upper]

    variant = str(payload.get("variant") or "default")
    layers = int(payload.get("layer_count") or 2)
    status = str(payload.get("status") or ("fail" if findings else "pass")).upper()
    alignment = payload.get("alignment") or _extract_alignment_summary(None, agent_report)

    lines = [
        "### jlc-fab-verify EasyEDA Pro Diagnosis Context",
        f"- **Verdict**: `{status}` | **Layers**: `{layers}L` | **Variant**: `{variant}` | **Target Findings**: `{len(findings)}`",
    ]
    if isinstance(alignment, dict) and alignment:
        rms = alignment.get("max_residual_mm")
        scale = alignment.get("scale_factor")
        rot = alignment.get("rotation_deg")
        lines.append(
            f"- **Rigid Alignment**: `max_residual={rms} mm`, `scale={scale}`, `rotation={rot} deg`"
        )

    if not findings:
        lines.append("- **Summary**: All cross-source checks passed with zero manufacturing equivalence defects.")
        return "\n".join(lines)

    for f in findings[:12]:
        fid = str(f.get("finding_id") or "F-0000")
        rcc = str(f.get("root_cause_code") or f.get("check_type") or "UNKNOWN")
        sev = str(f.get("severity") or "error").upper()
        layer = str(f.get("layer") or "multi")
        geom = f.get("mil_geometry") or finding_to_mil_geometry(f)
        des = ", ".join(str(x) for x in (f.get("designators") or [])) or "-"
        nets = ", ".join(str(x) for x in (f.get("net_names") or [])) or "-"
        expected = str(f.get("expected") or "-")
        actual = str(f.get("actual") or "-")
        cause = str(f.get("likely_cause") or "").strip()
        steps = [str(s) for s in (f.get("remediation_steps") or []) if s]

        lines.extend(
            [
                "",
                f"#### {fid} · `{rcc}` ({sev})",
                f"- **Layer**: `{layer}` | **Location**: `({geom['x_mm']}, {geom['y_mm']}) mm` / `({geom['x_mil']}, {geom['y_mil']}) mil`",
                f"- **Designators**: `{des}` | **Nets**: `{nets}`",
                f"- **Expected vs Actual**: `{expected}` -> `{actual}`",
            ]
        )
        if cause:
            lines.append(f"- **Likely Cause**: {cause}")
        if steps:
            lines.append("- **Remediation Steps**:")
            for idx, step in enumerate(steps[:5], start=1):
                lines.append(f"  {idx}. {step}")

    lines.extend(
        [
            "",
            "Please explain the root cause in EasyEDA Pro (`PCB` / `Schematic` / `Export Settings`), guide the exact fix, and remind me to re-export and re-verify until `verdict == PASS`.",
        ]
    )
    return "\n".join(lines)


_CHECKS_ORDER_ZH: tuple[tuple[str, str], ...] = (
    ("outline_layers", "外形与层"),
    ("drill", "钻孔与槽孔"),
    ("pad_mask", "阻焊开窗"),
    ("stencil", "钢网开窗"),
    ("cpl", "贴片坐标"),
    ("bom_cpl", "BOM/变体对账"),
    ("connectivity", "铜皮连通域"),
)

_CHECK_KEY_TYPES: dict[str, set[str]] = {
    "outline_layers": {"outline_layers", "alignment"},
    "drill": {"drill"},
    "pad_mask": {"pad_mask"},
    "stencil": {"stencil"},
    "cpl": {"cpl"},
    "bom_cpl": {"bom_cpl"},
    "connectivity": {"connectivity", "net_open", "net_short"},
}


def _extract_board_summary(report_dir: Path | None, payload: dict[str, Any]) -> dict[str, Any]:
    """Build a compact sign-off health summary from report artifacts without altering schema v1.0."""
    layer_count = int(payload.get("layer_count") or 2)
    variant = str(payload.get("variant") or "default")
    degraded_by_name: dict[str, str] = {}
    for dc in (payload.get("degraded_checks") or []):
        if isinstance(dc, dict) and dc.get("check_name"):
            cname = str(dc["check_name"]).strip()
            degraded_by_name[cname] = str(dc.get("reason") or "缺少对应文件或真值数据，未执行该项检查").strip()
    degraded_names = set(degraded_by_name.keys())
    findings = list(payload.get("findings") or [])
    checks_matrix: list[dict[str, Any]] = []
    for key, label_zh in _CHECKS_ORDER_ZH:
        type_set = _CHECK_KEY_TYPES.get(key, {key})
        matching = [f for f in findings if str(f.get("check_type") or "") in type_set]
        skip_reason: str | None = None
        if any(str(f.get("severity") or "").lower() in {"fatal", "error"} for f in matching):
            st = "fail"
        elif any(str(f.get("severity") or "").lower() == "warn" for f in matching):
            st = "warn"
        elif degraded_names & type_set:
            st = "skipped"
            matched_deg = sorted(degraded_names & type_set)[0]
            skip_reason = degraded_by_name.get(matched_deg)
        else:
            st = "pass"
        entry: dict[str, Any] = {
            "key": key,
            "label_zh": label_zh,
            "status": st,
            "status_label_zh": "未测" if st == "skipped" else ("通过" if st == "pass" else ("警告" if st == "warn" else "未通过")),
            "count": len(matching),
        }
        if skip_reason:
            entry["skip_reason"] = skip_reason
        checks_matrix.append(entry)

    board_size_mm: dict[str, Any] | None = None
    jlc_free_proto_eligible: bool | None = None
    jlc_free_proto_tier: str | None = None
    jlc_free_proto_hint_zh: str | None = None
    cutout_count: int | None = None
    components_summary: dict[str, Any] | None = None
    pads_and_drills: dict[str, Any] | None = None
    fab_files: dict[str, Any] | None = None
    cost_tips: dict[str, Any] | None = None

    if report_dir is not None:
        tips_path = Path(report_dir) / "order_cost_tips.json"
        if tips_path.is_file():
            try:
                loaded_tips = json.loads(tips_path.read_text(encoding="utf-8"))
                if isinstance(loaded_tips, dict):
                    cost_tips = loaded_tips
                    if isinstance(loaded_tips.get("layer_count"), int):
                        layer_count = int(loaded_tips["layer_count"])
                    if isinstance(loaded_tips.get("board_size_mm"), dict):
                        board_size_mm = dict(loaded_tips["board_size_mm"])
                    if "jlc_free_proto_eligible" in loaded_tips:
                        jlc_free_proto_eligible = loaded_tips.get("jlc_free_proto_eligible")
                    if loaded_tips.get("jlc_free_proto_tier") is not None:
                        jlc_free_proto_tier = loaded_tips.get("jlc_free_proto_tier")
                    if loaded_tips.get("jlc_free_proto_hint_zh") is not None:
                        jlc_free_proto_hint_zh = loaded_tips.get("jlc_free_proto_hint_zh")
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                pass
        dt_path = Path(report_dir) / "design_truth.json"
        if dt_path.is_file():
            try:
                dt = json.loads(dt_path.read_text(encoding="utf-8"))
                if isinstance(dt, dict):
                    if cost_tips is None:
                        cost_tips = analyze_order_cost_tips(dt)
                    meta = dt.get("meta") if isinstance(dt.get("meta"), dict) else {}
                    if isinstance(meta.get("layer_count"), int):
                        layer_count = int(meta["layer_count"])
                    outline_pts = dt.get("board_outline_mm") or []
                    if isinstance(outline_pts, list) and len(outline_pts) >= 2:
                        xs = [float(p[0]) for p in outline_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
                        ys = [float(p[1]) for p in outline_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
                        if xs and ys:
                            w = max(xs) - min(xs)
                            h = max(ys) - min(ys)
                            fp_eval = evaluate_jlc_free_proto(layer_count, w, h)
                            board_size_mm = fp_eval["board_size_mm"]
                            jlc_free_proto_eligible = fp_eval["jlc_free_proto_eligible"]
                            jlc_free_proto_tier = fp_eval["jlc_free_proto_tier"]
                            jlc_free_proto_hint_zh = fp_eval["jlc_free_proto_hint_zh"]
                    cutouts = dt.get("cutouts")
                    cutout_count = len(cutouts) if isinstance(cutouts, list) else 0

                    comps = [c for c in (dt.get("components") or []) if isinstance(c, dict)]
                    in_bom_comps = [c for c in comps if str(c.get("bom_status") or "") == "in_bom"]
                    dnp_count = sum(1 for c in comps if str(c.get("bom_status") or "") == "dnp")
                    non_bom_count = sum(1 for c in comps if str(c.get("bom_status") or "") == "non_bom_mechanical")
                    top_count = sum(1 for c in in_bom_comps if str(c.get("side") or "") == "top")
                    bottom_count = sum(1 for c in in_bom_comps if str(c.get("side") or "") == "bottom")
                    uniq_fps = {str(c.get("footprint_norm") or "").strip() for c in in_bom_comps if c.get("footprint_norm")}
                    if top_count > 0 and bottom_count > 0:
                        smt_sides = "双面贴片"
                    elif top_count > 0:
                        smt_sides = "仅顶面 (Top)"
                    elif bottom_count > 0:
                        smt_sides = "仅底面 (Bottom)"
                    else:
                        smt_sides = "无贴片器件"
                    missing_lcsc_list = [
                        str(c.get("designator") or "")
                        for c in in_bom_comps
                        if not str(c.get("lcsc_code") or "").strip()
                    ]
                    pads = [p for p in (dt.get("pads") or []) if isinstance(p, dict)]
                    smd_comp_keys = {
                        str(p.get("component_key"))
                        for p in pads
                        if p.get("component_key") and float(p.get("hole_diameter_mm") or 0.0) == 0.0
                    }
                    if pads:
                        smd_top_list = [
                            c
                            for c in in_bom_comps
                            if str(c.get("side") or "") == "top"
                            and str(c.get("component_key") or "") in smd_comp_keys
                        ]
                        smd_bot_list = [
                            c
                            for c in in_bom_comps
                            if str(c.get("side") or "") == "bottom"
                            and str(c.get("component_key") or "") in smd_comp_keys
                        ]
                    else:
                        smd_top_list = [c for c in in_bom_comps if str(c.get("side") or "") == "top"]
                        smd_bot_list = [c for c in in_bom_comps if str(c.get("side") or "") == "bottom"]
                    double_side_smt_cost_alert = bool(
                        smd_top_list and smd_bot_list and min(len(smd_top_list), len(smd_bot_list)) <= 5
                    )
                    minor_smt_side: str | None = None
                    minor_smt_count = 0
                    minor_smt_designators: list[str] = []
                    smt_cost_hint_zh: str | None = None
                    if double_side_smt_cost_alert:
                        if len(smd_bot_list) <= len(smd_top_list):
                            minor_smt_side = "bottom"
                            minor_zh = "底面"
                            minor_comps = smd_bot_list
                        else:
                            minor_smt_side = "top"
                            minor_zh = "顶面"
                            minor_comps = smd_top_list
                        minor_smt_count = len(minor_comps)
                        minor_smt_designators = sorted(
                            str(c.get("designator") or "") for c in minor_comps if c.get("designator")
                        )[:8]
                        sample_txt = ", ".join(minor_smt_designators[:4])
                        smt_cost_hint_zh = (
                            f"省钱提示：{minor_zh}仅 {minor_smt_count} 颗贴片"
                            f"（{sample_txt}），移至单面可省双面 SMT 费"
                        )
                    components_summary = {
                        "total": len(comps),
                        "in_bom": len(in_bom_comps),
                        "dnp": dnp_count,
                        "non_bom": non_bom_count,
                        "top": top_count,
                        "bottom": bottom_count,
                        "smd_top": len(smd_top_list),
                        "smd_bottom": len(smd_bot_list),
                        "double_side_smt_cost_alert": double_side_smt_cost_alert,
                        "minor_smt_side": minor_smt_side,
                        "minor_smt_count": minor_smt_count,
                        "minor_smt_designators": minor_smt_designators,
                        "smt_cost_hint_zh": smt_cost_hint_zh,
                        "unique_footprints": len(uniq_fps),
                        "smt_sides": smt_sides,
                        "missing_lcsc_count": len(missing_lcsc_list),
                        "missing_lcsc_designators": [d for d in missing_lcsc_list if d][:8],
                    }

                    vias = [v for v in (dt.get("vias") or []) if isinstance(v, dict)]
                    nets = dt.get("nets") or []
                    pth_hole_count = sum(
                        1
                        for p in pads
                        if float(p.get("hole_diameter_mm") or 0.0) > 0.0 and bool(p.get("is_plated"))
                    )
                    npth_hole_count = sum(
                        1
                        for p in pads
                        if float(p.get("hole_diameter_mm") or 0.0) > 0.0 and not bool(p.get("is_plated"))
                    )
                    slot_count = sum(1 for p in pads if float(p.get("slot_length_mm") or 0.0) > 0.0)
                    hole_diams: list[float] = []
                    annular_rings: list[float] = []
                    for p in pads:
                        hd = float(p.get("hole_diameter_mm") or 0.0)
                        if hd > 0.0:
                            hole_diams.append(hd)
                            if bool(p.get("is_plated")):
                                min_pad_dim = min(float(p.get("width_mm") or 0.0), float(p.get("height_mm") or 0.0))
                                if min_pad_dim > 0.0:
                                    annular_rings.append((min_pad_dim - hd) * 0.5)
                    for v in vias:
                        hd = float(v.get("hole_diameter_mm") or 0.0)
                        od = float(v.get("outer_diameter_mm") or 0.0)
                        if hd > 0.0:
                            hole_diams.append(hd)
                            if bool(v.get("is_plated", True)) and od > 0.0:
                                annular_rings.append((od - hd) * 0.5)
                    min_drill_mm = round(min(hole_diams), 3) if hole_diams else None
                    min_annular_ring_mm = round(min(annular_rings), 3) if annular_rings else None
                    drill_below_jlc_std = bool(
                        min_drill_mm is not None
                        and ((layer_count <= 2 and min_drill_mm < 0.30) or (layer_count >= 3 and min_drill_mm < 0.20))
                    )
                    pads_and_drills = {
                        "pad_count": len(pads),
                        "via_count": len(vias),
                        "pth_hole_count": pth_hole_count,
                        "npth_hole_count": npth_hole_count,
                        "slot_count": slot_count,
                        "net_count": len(nets) if isinstance(nets, list) else 0,
                        "min_drill_mm": min_drill_mm,
                        "min_annular_ring_mm": min_annular_ring_mm,
                        "drill_below_jlc_std": drill_below_jlc_std,
                    }
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                pass

        idx_path = Path(report_dir) / "fab_package_index.json"
        if idx_path.is_file():
            try:
                idx = json.loads(idx_path.read_text(encoding="utf-8"))
                files = idx.get("files") if isinstance(idx, dict) and isinstance(idx.get("files"), dict) else None
                if files is not None:
                    inner = files.get("inner_coppers")
                    fab_files = {
                        "has_bom": bool(files.get("bom_file")),
                        "has_cpl": bool(files.get("cpl_file")),
                        "inner_copper_count": len(inner) if isinstance(inner, list) else 0,
                        "has_mask": bool(files.get("top_mask") or files.get("bottom_mask")),
                        "has_paste": bool(files.get("top_paste") or files.get("bottom_paste")),
                        "has_drill": bool(files.get("drill_pth") or files.get("drill_npth")),
                    }
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                pass

    return {
        "layer_count": layer_count,
        "variant": variant,
        "runtime_ms": payload.get("runtime_ms"),
        "peak_memory_mb": payload.get("peak_memory_mb"),
        "board_size_mm": board_size_mm,
        "jlc_free_proto_eligible": jlc_free_proto_eligible,
        "jlc_free_proto_tier": jlc_free_proto_tier,
        "jlc_free_proto_hint_zh": jlc_free_proto_hint_zh,
        "cutout_count": cutout_count,
        "components": components_summary,
        "pads_and_drills": pads_and_drills,
        "fab_files": fab_files,
        "checks_matrix": checks_matrix,
        "cost_tips": cost_tips,
    }


def _attach_report_metadata(
    payload: dict[str, Any],
    report_dir: Path | None,
    agent_report: dict[str, Any] | None = None,
    *,
    source_mode: str = "static",
    report_rev: int | None = None,
    live_truth_diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach safe crop URLs, alignment metrics, sign-off summary, and copyable AI fix prompts."""
    enriched = dict(payload)
    resolved_dir = Path(report_dir).resolve() if report_dir is not None else None
    crops_dir = (resolved_dir / "crops").resolve() if resolved_dir is not None else None
    alignment = _extract_alignment_summary(resolved_dir, agent_report)
    if alignment is not None:
        enriched["alignment"] = alignment
    enriched["source_mode"] = source_mode
    enriched["report_dir"] = str(resolved_dir) if resolved_dir is not None else None
    if report_rev is not None:
        enriched["report_rev"] = int(report_rev)
    if live_truth_diagnostics is not None:
        enriched["live_truth_diagnostics"] = live_truth_diagnostics

    report_html_available = bool(resolved_dir is not None and (resolved_dir / "report.html").is_file())
    enriched["report_html_available"] = report_html_available
    enriched["report_html_url"] = (
        (f"/report.html?v={int(report_rev)}" if report_rev is not None else "/report.html")
        if report_html_available
        else None
    )
    enriched["board_summary"] = _extract_board_summary(resolved_dir, enriched)

    updated_findings: list[dict[str, Any]] = []
    for item in payload.get("findings") or []:
        fcopy = dict(item)
        crop_url: str | None = None
        raw_crop = fcopy.get("evidence_crop_path")
        if raw_crop and resolved_dir is not None and crops_dir is not None and crops_dir.is_dir():
            cand = (resolved_dir / str(raw_crop)).resolve()
            if cand.parent == crops_dir and _SAFE_CROP_NAME_RE.match(cand.name) and cand.is_file():
                crop_url = (
                    f"/report/crops/{cand.name}?v={int(report_rev)}"
                    if report_rev is not None
                    else f"/report/crops/{cand.name}"
                )
        fcopy["crop_url"] = crop_url
        fcopy["ai_fix_prompt"] = build_ai_fix_prompt(
            {
                "variant": enriched.get("variant"),
                "layer_count": enriched.get("layer_count"),
                "status": enriched.get("status"),
                "alignment": alignment,
                "findings": [fcopy],
            },
            agent_report,
            finding_id=str(fcopy.get("finding_id") or ""),
        )
        updated_findings.append(fcopy)

    enriched["findings"] = updated_findings
    enriched["ai_fix_prompt"] = build_ai_fix_prompt(enriched, agent_report)
    return enriched


def build_locate_script(finding: dict[str, Any], *, zoom: bool = True) -> str:
    """Generate a strictly read-only EasyEDA Pro JS snippet to locate a finding on the PCB canvas."""
    geom = finding.get("mil_geometry") or finding_to_mil_geometry(finding)
    raw_ids = extract_raw_primitive_ids(finding.get("pcb_primitive_ids"))
    designators = [str(d) for d in (finding.get("designators") or []) if d]
    net_names = [str(n) for n in (finding.get("net_names") or []) if n]
    severity = str(finding.get("severity") or "error").lower()
    finding_id = str(finding.get("finding_id") or "F-0000")
    check_type = str(finding.get("check_type") or "")
    color = (
        {"r": 245, "g": 158, "b": 11, "alpha": 0.95}
        if severity == "warn"
        else {"r": 239, "g": 68, "b": 68, "alpha": 0.95}
    )

    spec = {
        "findingId": finding_id,
        "severity": severity,
        "checkType": check_type,
        "designators": designators,
        "netNames": net_names,
        "primitiveIds": raw_ids,
        "xMil": geom["x_mil"],
        "yMil": geom["y_mil"],
        "bboxMil": geom["bbox_mil"],
        "zoomRegionMil": geom["zoom_region_mil"],
        "zoom": bool(zoom),
        "color": color,
        "toast": f"jlc-fab-verify [{finding_id}] {check_type} @ ({geom['x_mm']}, {geom['y_mm']}) mm",
    }
    spec_json = json.dumps(spec, ensure_ascii=False)

    return f"""(async () => {{
  const spec = {spec_json};
  const result = {{
    ok: true,
    readOnly: true,
    findingId: spec.findingId,
    selectedPrimitiveIds: [],
    highlightedNets: [],
    markerCreated: false,
    zoomed: false,
    errors: [],
  }};
  const getVal = (obj, methodName, propNames) => {{
    if (!obj) return undefined;
    if (typeof obj[methodName] === 'function') {{
      try {{ return obj[methodName](); }} catch (_e) {{}}
    }}
    for (const p of propNames) {{
      if (obj[p] !== undefined) return obj[p];
    }}
    return undefined;
  }};
  try {{
    if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.removeIndicatorMarkers === 'function') {{
      await eda.dmt_EditorControl.removeIndicatorMarkers();
    }}
  }} catch (e) {{ result.errors.push('removeIndicatorMarkers: ' + String(e)); }}
  try {{
    if (eda.pcb_SelectControl && typeof eda.pcb_SelectControl.clearSelected === 'function') {{
      await eda.pcb_SelectControl.clearSelected();
    }}
  }} catch (e) {{ result.errors.push('clearSelected: ' + String(e)); }}
  try {{
    if (eda.pcb_Net && typeof eda.pcb_Net.unhighlightAllNets === 'function') {{
      await eda.pcb_Net.unhighlightAllNets();
    }}
  }} catch (e) {{ result.errors.push('unhighlightAllNets: ' + String(e)); }}

  const targetIds = new Set(spec.primitiveIds || []);
  try {{
    if ((spec.designators || []).length > 0 && eda.pcb_PrimitiveComponent && typeof eda.pcb_PrimitiveComponent.getAll === 'function') {{
      const wanted = new Set(spec.designators.map((d) => String(d).trim().toUpperCase()));
      const comps = await eda.pcb_PrimitiveComponent.getAll();
      if (Array.isArray(comps)) {{
        for (const comp of comps) {{
          const des = getVal(comp, 'getState_Designator', ['designator', 'name']);
          if (des && wanted.has(String(des).trim().toUpperCase())) {{
            const pid = getVal(comp, 'getState_PrimitiveId', ['primitiveId', 'id']);
            if (pid) targetIds.add(String(pid));
          }}
        }}
      }}
    }}
  }} catch (e) {{ result.errors.push('pcb_PrimitiveComponent.getAll: ' + String(e)); }}

  const idList = Array.from(targetIds);
  try {{
    if (idList.length > 0 && eda.pcb_SelectControl && typeof eda.pcb_SelectControl.doSelectPrimitives === 'function') {{
      const ok = await eda.pcb_SelectControl.doSelectPrimitives(idList);
      if (ok) result.selectedPrimitiveIds = idList;
    }}
  }} catch (e) {{ result.errors.push('doSelectPrimitives: ' + String(e)); }}

  try {{
    if (((spec.designators || []).length > 0 || (spec.netNames || []).length > 0) &&
        eda.pcb_SelectControl && typeof eda.pcb_SelectControl.doCrossProbeSelect === 'function') {{
      await eda.pcb_SelectControl.doCrossProbeSelect(spec.designators || [], [], spec.netNames || [], true, true);
    }}
  }} catch (e) {{ result.errors.push('doCrossProbeSelect: ' + String(e)); }}

  try {{
    if (eda.pcb_Net && typeof eda.pcb_Net.highlightNet === 'function') {{
      for (const netName of (spec.netNames || [])) {{
        if (!netName) continue;
        const ok = await eda.pcb_Net.highlightNet(netName);
        if (ok) result.highlightedNets.push(netName);
      }}
    }}
  }} catch (e) {{ result.errors.push('highlightNet: ' + String(e)); }}

  try {{
    if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.generateIndicatorMarkers === 'function') {{
      const b = spec.bboxMil;
      const markers = [
        {{ type: 'rectangle', left: b[0] - 12, right: b[2] + 12, top: b[3] + 12, bottom: b[1] - 12 }},
        {{ type: 'circle', x: spec.xMil, y: spec.yMil, r: 18 }},
      ];
      result.markerCreated = Boolean(
        await eda.dmt_EditorControl.generateIndicatorMarkers(markers, spec.color, 3, false)
      );
    }}
  }} catch (e) {{ result.errors.push('generateIndicatorMarkers: ' + String(e)); }}

  if (spec.zoom && eda.dmt_EditorControl) {{
    const zr = spec.zoomRegionMil;
    try {{
      if (typeof eda.dmt_EditorControl.zoomToRegion === 'function') {{
        result.zoomed = Boolean(await eda.dmt_EditorControl.zoomToRegion(zr.left, zr.right, zr.top, zr.bottom));
      }}
    }} catch (e) {{ result.errors.push('zoomToRegion: ' + String(e)); }}
    if (!result.zoomed && typeof eda.dmt_EditorControl.zoomTo === 'function') {{
      try {{
        result.zoomed = Boolean(await eda.dmt_EditorControl.zoomTo(spec.xMil, spec.yMil));
      }} catch (e) {{ result.errors.push('zoomTo: ' + String(e)); }}
    }}
  }}

  try {{
    if (eda.sys_Message && typeof eda.sys_Message.showToastMessage === 'function') {{
      eda.sys_Message.showToastMessage(spec.toast, 'info', 4);
    }}
  }} catch (e) {{ result.errors.push('showToastMessage: ' + String(e)); }}

  return result;
}})()"""


def build_clear_script() -> str:
    """Generate a strictly read-only EasyEDA Pro JS snippet to clear indicators and highlights."""
    return """(async () => {
  const result = { ok: true, readOnly: true, errors: [] };
  try {
    if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.removeIndicatorMarkers === 'function') {
      await eda.dmt_EditorControl.removeIndicatorMarkers();
    }
  } catch (e) { result.errors.push('removeIndicatorMarkers: ' + String(e)); }
  try {
    if (eda.pcb_SelectControl && typeof eda.pcb_SelectControl.clearSelected === 'function') {
      await eda.pcb_SelectControl.clearSelected();
    }
  } catch (e) { result.errors.push('clearSelected: ' + String(e)); }
  try {
    if (eda.pcb_Net && typeof eda.pcb_Net.unhighlightAllNets === 'function') {
      await eda.pcb_Net.unhighlightAllNets();
    }
  } catch (e) { result.errors.push('unhighlightAllNets: ' + String(e)); }
  return result;
})()"""


class EasyEDABridgeClient:
    """Loopback-only client for the EasyEDA Pro Run API Gateway extension."""

    def __init__(
        self,
        gateway_url: str | None = None,
        *,
        ports: tuple[int, ...] = DEFAULT_GATEWAY_PORTS,
        timeout_sec: float = 2.0,
    ) -> None:
        self.gateway_url = _validate_loopback_url(gateway_url) if gateway_url else None
        self.ports = tuple(ports)
        self.timeout_sec = float(timeout_sec)

    def _http_json(
        self,
        url: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        safe_url = _validate_loopback_url(url)
        data_bytes = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else None
        )
        headers = {"Accept": "application/json"}
        if data_bytes is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(safe_url, data=data_bytes, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout or self.timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {"ok": True}

    def discover_gateway(self) -> dict[str, Any]:
        """Probe loopback gateway port(s) for /health and return connection status."""
        candidates = (
            [self.gateway_url]
            if self.gateway_url
            else [f"http://127.0.0.1:{p}" for p in self.ports]
        )
        last_err = ""
        for base in candidates:
            if not base:
                continue
            try:
                info = self._http_json(f"{base}/health", method="GET", timeout=min(self.timeout_sec, 0.8))
                return {
                    "connected": True,
                    "gateway_url": base,
                    "health": info,
                }
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                last_err = str(exc)
        return {
            "connected": False,
            "gateway_url": self.gateway_url,
            "error": last_err or "No EasyEDA Run API Gateway responded on 127.0.0.1:49620-49629.",
        }

    def execute_script(self, script: str) -> dict[str, Any]:
        """Execute a generated script via the loopback EasyEDA API Gateway /execute endpoint."""
        status = self.discover_gateway()
        if not status.get("connected"):
            return {
                "gateway_executed": False,
                "gateway_status": status,
                "error": status.get("error"),
            }
        gw_url = str(status["gateway_url"])
        try:
            resp = self._http_json(f"{gw_url}/execute", method="POST", payload={"code": script})
            return {
                "gateway_executed": True,
                "gateway_status": status,
                "gateway_response": resp,
            }
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            return {
                "gateway_executed": False,
                "gateway_status": status,
                "error": str(exc),
            }

    def locate_finding(
        self,
        finding: dict[str, Any],
        *,
        zoom: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Generate locate JS (and optionally execute against EasyEDA Run API Gateway)."""
        geom = finding.get("mil_geometry") or finding_to_mil_geometry(finding)
        script = build_locate_script(finding, zoom=zoom)
        result: dict[str, Any] = {
            "ok": True,
            "finding_id": finding.get("finding_id"),
            "mil_geometry": geom,
            "locate_script": script,
            "dry_run": bool(dry_run),
        }
        if dry_run:
            result["gateway_executed"] = False
            result["gateway_status"] = {"connected": False, "dry_run": True}
            result["fallback_hint"] = (
                "Dry-run mode: copy locate_script or import the .eext extension into EasyEDA Pro."
            )
            return result

        exec_res = self.execute_script(script)
        result.update(exec_res)
        if not exec_res.get("gateway_executed"):
            result["fallback_hint"] = (
                "EasyEDA Run API Gateway is not connected on 127.0.0.1:49620-49629. "
                "Either enable 'Run API Gateway' -> 'Allow External Interaction' in EasyEDA Pro "
                "or open the native jlc-fab-verify .eext panel and load the JSON report."
            )
        return result

    def clear_highlights(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Generate clear JS (and optionally execute against EasyEDA Run API Gateway)."""
        script = build_clear_script()
        result: dict[str, Any] = {
            "ok": True,
            "clear_script": script,
            "dry_run": bool(dry_run),
        }
        if dry_run:
            result["gateway_executed"] = False
            result["gateway_status"] = {"connected": False, "dry_run": True}
            return result
        result.update(self.execute_script(script))
        return result


def _find_finding(payload: dict[str, Any], finding_id: str) -> dict[str, Any] | None:
    target = str(finding_id or "").strip().upper()
    for item in payload.get("findings") or []:
        if str(item.get("finding_id") or "").strip().upper() == target:
            return item
    return None


def _is_extension_connected(bridge_state: dict[str, Any]) -> bool:
    last_ts = float(bridge_state.get("last_extension_poll_ts") or 0.0)
    return last_ts > 0.0 and (time.monotonic() - last_ts) <= EXTENSION_ACTIVE_TTL_SEC


def _mark_eda_seen(bridge_state: dict[str, Any], *, refresh_poll: bool = False) -> None:
    """Record that an EasyEDA Pro extension request reached this bridge instance."""
    cond: threading.Condition = bridge_state["cond"]
    with cond:
        now_ts = time.monotonic()
        bridge_state["last_eda_request_ts"] = now_ts
        # Only keepalive a currently-active /events session (e.g. during >20s /verify-live); never resurrect dead sessions
        prev_poll_ts = float(bridge_state.get("last_extension_poll_ts") or 0.0)
        if refresh_poll and prev_poll_ts > 0.0 and (now_ts - prev_poll_ts) <= EXTENSION_ACTIVE_TTL_SEC * 2.0:
            bridge_state["last_extension_poll_ts"] = now_ts


def _publish_event(
    bridge_state: dict[str, Any],
    event_type: str,
    payload: dict[str, Any],
) -> int:
    cond: threading.Condition = bridge_state["cond"]
    with cond:
        seq = int(bridge_state.get("event_seq") or 0) + 1
        bridge_state["event_seq"] = seq
        bridge_state["events"].append(
            {
                "seq": seq,
                "type": str(event_type),
                "ts": round(time.time(), 3),
                "payload": payload,
            }
        )
        cond.notify_all()
        return seq


def _wait_for_ack(
    bridge_state: dict[str, Any],
    seq: int,
    *,
    timeout_sec: float,
    max_timeout_sec: float = 5.0,
) -> dict[str, Any] | None:
    cap = max(0.5, min(120.0, float(max_timeout_sec)))
    timeout = max(0.0, min(cap, float(timeout_sec)))
    if timeout <= 0.0:
        return None
    cond: threading.Condition = bridge_state["cond"]
    deadline = time.monotonic() + timeout
    with cond:
        while not bridge_state.get("stopping"):
            acks: dict[int, dict[str, Any]] = bridge_state["acks"]
            if seq in acks:
                return dict(acks[seq])
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                break
            cond.wait(timeout=rem)
    return None


def _update_bridge_report(
    bridge_state: dict[str, Any],
    *,
    payload: dict[str, Any],
    agent_report: dict[str, Any] | None,
    report_dir: Path | None,
    source_mode: str,
    live_truth_diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cond: threading.Condition = bridge_state["cond"]
    with cond:
        prev_agent = bridge_state.get("agent_report")
        prev_rev = int(bridge_state.get("report_rev") or 0)
        next_rev = prev_rev + 1
        enriched = _attach_report_metadata(
            payload,
            report_dir,
            agent_report,
            source_mode=source_mode,
            report_rev=next_rev,
            live_truth_diagnostics=live_truth_diagnostics,
        )
        if (
            isinstance(prev_agent, dict)
            and isinstance(agent_report, dict)
            and "verdict" in prev_agent
            and "verdict" in agent_report
            and isinstance(prev_agent.get("root_cause_groups"), list)
            and isinstance(agent_report.get("root_cause_groups"), list)
        ):
            try:
                prev_board = prev_agent.get("board") if isinstance(prev_agent.get("board"), dict) else {}
                cur_board = agent_report.get("board") if isinstance(agent_report.get("board"), dict) else {}
                prev_pid = str(prev_board.get("project_id") or prev_agent.get("project_id") or "")
                cur_pid = str(cur_board.get("project_id") or agent_report.get("project_id") or "")
                same_project = bool(prev_pid and cur_pid and prev_pid == cur_pid) or (not prev_pid and not cur_pid)
                diff = compare_agent_reports(prev_agent, agent_report)
                enriched["run_diff"] = {
                    "same_project": same_project,
                    "prev_rev": prev_rev,
                    "closed_loop_status": diff["closed_loop_status"],
                    "before_verdict": diff["before_verdict"],
                    "after_verdict": diff["after_verdict"],
                    "resolved_count": diff["resolved_count"],
                    "remaining_count": diff["remaining_count"],
                    "new_regression_count": diff["new_regression_count"],
                }
            except (KeyError, TypeError, ValueError):
                pass
        bridge_state["report_rev"] = next_rev
        bridge_state["payload"] = enriched
        bridge_state["agent_report"] = agent_report
        resolved_rep = str(Path(report_dir).resolve()) if report_dir is not None else None
        bridge_state["report_dir"] = resolved_rep
        if resolved_rep is not None:
            bridge_state.setdefault("report_dirs_by_rev", {})[next_rev] = resolved_rep
        bridge_state["last_run_mode"] = source_mode
    return enriched


def _sniff_live_table_ext(raw_bytes: bytes | None, *, fallback_ext: str) -> str:
    """Infer .xlsx vs .csv from uploaded BOM/CPL bytes to survive missing or mismatched extensions."""
    if not raw_bytes:
        return fallback_ext
    if raw_bytes.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        try:
            with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
                names = zf.namelist()
                if "[Content_Types].xml" in names or any(n.startswith("xl/") for n in names):
                    return ".xlsx"
        except zipfile.BadZipFile:
            pass
        return fallback_ext
    return ".csv"


def _safe_live_filename(raw_name: Any, *, default_name: str, allow_no_ext: bool = False) -> str:
    candidate = str(raw_name or "").strip()
    if not candidate:
        return default_name
    if "\x00" in candidate or ".." in Path(candidate).parts:
        raise ValueError(f"Unsafe live upload filename: {raw_name!r}")
    base = Path(candidate).name
    if not base or base in {".", ".."} or any(ch in base for ch in ("/", "\\", "\x00")):
        raise ValueError(f"Unsafe live upload filename: {raw_name!r}")
    suffix = Path(base).suffix.lower()
    if not suffix:
        if allow_no_ext:
            return base
        raise ValueError(f"Unsupported live upload file extension for '{base}'.")
    if suffix not in _SAFE_LIVE_EXTS:
        raise ValueError(f"Unsupported live upload file extension for '{base}'.")
    return base


def _canonical_live_table_filename(
    raw_name: Any,
    *,
    kind: str,
    default_name: str,
    raw_bytes: bytes | None = None,
) -> str:
    """Normalize Chinese, extensionless, or non-standard BOM/CPL filenames to match layer_patterns.yaml."""
    base = _safe_live_filename(raw_name, default_name=default_name, allow_no_ext=True)
    raw_ext = Path(base).suffix.lower()
    if raw_ext and raw_ext not in {".xlsx", ".csv", ".tsv", ".txt"}:
        raise ValueError(f"Unsupported {kind.upper()} file extension for '{base}': expected .xlsx or .csv.")
    if raw_ext in {".xlsx", ".csv"}:
        fallback_ext = raw_ext
    elif raw_ext in {".tsv", ".txt"}:
        fallback_ext = ".csv"
    else:
        fallback_ext = Path(default_name).suffix.lower()

    ext = _sniff_live_table_ext(raw_bytes, fallback_ext=fallback_ext)
    if ext not in {".xlsx", ".csv"}:
        raise ValueError(f"Unsupported {kind.upper()} file extension for '{base}': expected .xlsx or .csv.")

    stem = Path(base).stem if raw_ext else base
    if kind == "bom":
        return f"{stem}{ext}" if "bom" in stem.lower() else f"BOM_live{ext}"
    if kind == "cpl":
        if re.search(r"(cpl|pick(and|_)?place|pos|centroid)", stem, re.IGNORECASE):
            return f"{stem}{ext}"
        return f"PickAndPlace_live{ext}"
    raise ValueError(f"Unknown live table kind: {kind!r}")


def _decode_base64_field(raw_b64: Any, *, field_name: str) -> bytes:
    if not isinstance(raw_b64, str) or not raw_b64.strip():
        raise ValueError(f"Missing or empty base64 field: {field_name}")
    cleaned = raw_b64.strip()
    if "," in cleaned and cleaned.lower().startswith("data:"):
        cleaned = cleaned.split(",", 1)[1]
    try:
        return base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"Invalid base64 payload in '{field_name}': {exc}") from exc


_LIVE_TRUTH_LIB_ORDER: tuple[str, ...] = ("SYMBOL", "DEVICE", "FOOTPRINT", "FONT")
_MAX_ZIP_MEMBER_READ_BYTES = 64 * 1024 * 1024
_MAX_ZIP_GUNZIP_BYTES = 128 * 1024 * 1024


def _split_stream_docs(text: str) -> list[dict[str, Any]]:
    """Split EasyEDA Pro head||body| stream text into DOCHEAD-delimited sections."""
    sections: list[dict[str, Any]] = []
    preamble: dict[str, Any] | None = None
    current: dict[str, Any] | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or "||" not in line:
            continue
        head_str, rest = line.split("||", 1)
        body_str = rest[:-1] if rest.endswith("|") else rest
        try:
            head = json.loads(head_str)
        except json.JSONDecodeError:
            head = None

        if isinstance(head, dict) and str(head.get("type") or "") == "DOCHEAD":
            try:
                body = json.loads(body_str) if body_str.strip() else None
            except json.JSONDecodeError:
                body = None
            if isinstance(body, dict):
                doc_type = str(body.get("docType") or "").strip() or None
                uuid = str(body.get("uuid") or "").strip()
                current = {
                    "doc_type": doc_type,
                    "uuid": uuid,
                    "head_line": line if line.endswith("|") else f"{line}|",
                    "lines": [],
                }
                sections.append(current)
                continue

        if current is not None:
            current["lines"].append(line)
        else:
            if preamble is None:
                preamble = {"doc_type": None, "uuid": "", "head_line": "", "lines": []}
                sections.insert(0, preamble)
            preamble["lines"].append(line)

    return sections


def _override_section_footprint_uuid(sec: dict[str, Any], fp_uuid: str) -> dict[str, Any]:
    """Return a copy of a FOOTPRINT section with its DOCHEAD uuid rewritten to fp_uuid."""
    head_line = str(sec.get("head_line") or "")
    new_head = head_line
    if "||" in head_line:
        head_str, rest = head_line.split("||", 1)
        body_str = rest[:-1] if rest.endswith("|") else rest
        try:
            body = json.loads(body_str)
        except json.JSONDecodeError:
            body = None
        if isinstance(body, dict):
            body["uuid"] = fp_uuid
            new_head = f"{head_str}||{json.dumps(body, ensure_ascii=False, separators=(',', ':'))}|"
    return {
        "doc_type": sec.get("doc_type"),
        "uuid": fp_uuid,
        "head_line": new_head,
        "lines": list(sec.get("lines") or []),
    }


def _extract_pcb_footprint_refs(pcb_sections: list[dict[str, Any]]) -> set[str]:
    """Extract unique Footprint UUIDs referenced by ATTR records inside PCB sections."""
    refs: set[str] = set()
    for sec in pcb_sections:
        for line in sec.get("lines") or []:
            if "||" not in line or '"ATTR"' not in line:
                continue
            head_str, rest = line.split("||", 1)
            body_str = rest[:-1] if rest.endswith("|") else rest
            try:
                head = json.loads(head_str)
                body = json.loads(body_str) if body_str.strip() else None
            except json.JSONDecodeError:
                continue
            if (
                isinstance(head, dict)
                and head.get("type") == "ATTR"
                and isinstance(body, dict)
                and body.get("key") == "Footprint"
            ):
                val = str(body.get("value") or "").strip()
                if val:
                    refs.add(val)
    return refs


def _gunzip_bounded(raw_bytes: bytes, *, max_bytes: int = _MAX_ZIP_GUNZIP_BYTES) -> bytes | None:
    """Safely gunzip raw_bytes up to max_bytes, returning None if corrupt or oversized."""
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw_bytes), mode="rb") as gz:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = gz.read(min(1024 * 1024, max_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    return None
                chunks.append(chunk)
            return b"".join(chunks)
    except (OSError, EOFError, ValueError):
        return None


def _parse_footprint_source_entries(
    footprint_sources: list[dict[str, str]] | None,
) -> tuple[list[dict[str, Any]], Counter[str], str]:
    """Parse getDocumentFootprintSources() items into FOOTPRINT/library sections."""
    sections_out: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()
    first_head = ""

    for idx, item in enumerate(footprint_sources or []):
        fp_uuid = str(item.get("footprintUuid") or "").strip()
        doc_src = str(item.get("documentSource") or "")
        if not doc_src.strip() or "||" not in doc_src:
            continue
        if not first_head:
            first_line = next((ln.strip() for ln in doc_src.splitlines() if ln.strip()), doc_src.strip())
            first_head = first_line[:120]

        parsed = _split_stream_docs(doc_src)
        named = [sec for sec in parsed if sec.get("doc_type") is not None]
        if named:
            fp_named = [i for i, sec in enumerate(named) if sec.get("doc_type") == "FOOTPRINT"]
            if len(fp_named) == 1 and fp_uuid:
                target_idx = fp_named[0]
                named[target_idx] = _override_section_footprint_uuid(named[target_idx], fp_uuid)
            for sec in named:
                counts[str(sec["doc_type"])] += 1
            sections_out.extend(named)
            continue

        all_lines = [ln for sec in parsed for ln in (sec.get("lines") or [])]
        if all_lines:
            eff_uuid = fp_uuid or f"live_fp_{idx}"
            synth_body = json.dumps({"docType": "FOOTPRINT", "uuid": eff_uuid}, ensure_ascii=False, separators=(",", ":"))
            synth_head = f'{{"type":"DOCHEAD","ticket":0}}||{synth_body}|'
            sections_out.append(
                {
                    "doc_type": "FOOTPRINT",
                    "uuid": eff_uuid,
                    "head_line": synth_head,
                    "lines": all_lines,
                }
            )
            counts["FOOTPRINT"] += 1

    return sections_out, counts, first_head


def _assemble_live_truth_project(
    live_root: Path,
    *,
    epcb2_source: str | None,
    footprint_sources: list[dict[str, str]] | None,
    project_zip_bytes: bytes | None,
    log: Callable[[str], None] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Combine live epcb2_source, footprint_sources, and project zip into a truth project."""
    valid_epcb2 = isinstance(epcb2_source, str) and "DOCHEAD" in epcb2_source and "||" in epcb2_source
    epcb2_secs: list[dict[str, Any]] = []
    epcb2_counts: Counter[str] = Counter()
    if valid_epcb2 and isinstance(epcb2_source, str):
        epcb2_secs = [sec for sec in _split_stream_docs(epcb2_source) if sec.get("doc_type") is not None]
        for sec in epcb2_secs:
            epcb2_counts[str(sec["doc_type"])] += 1

    fp_secs, fp_counts, fp_first_head = _parse_footprint_source_entries(footprint_sources)

    proj_extract_dir = live_root / "live_project"
    proj_extract_usable = False
    zip_members: list[dict[str, Any]] = []
    total_zip_members = 0
    skipped_nested_zips: list[str] = []
    zip_secs: list[dict[str, Any]] = []
    zip_counts: Counter[str] = Counter()
    extracted_epcb2_files: list[Path] = []

    if project_zip_bytes:
        proj_zip_path = live_root / "live_project.zip"
        proj_zip_path.write_bytes(project_zip_bytes)
        try:
            safe_extract_zip(proj_zip_path, proj_extract_dir)
            proj_extract_usable = True
        except UnsafeArchiveError as exc:
            if valid_epcb2:
                if log is not None:
                    log(f"POST /verify-live ignoring non-zip/unsafe project_zip_b64 ({exc}); continuing with other sources")
            else:
                raise

    if proj_extract_usable:
        all_files = sorted(
            (p for p in proj_extract_dir.rglob("*") if p.is_file()),
            key=lambda p: p.relative_to(proj_extract_dir).as_posix(),
        )
        total_zip_members = len(all_files)
        for fpath in all_files[:50]:
            try:
                fsize = int(fpath.stat().st_size)
            except OSError:
                fsize = 0
            zip_members.append({"name": fpath.relative_to(proj_extract_dir).as_posix(), "size": fsize})

        extracted_epcb2_files = [p for p in all_files if p.suffix.lower() == ".epcb2"]
        for epcb2_file in extracted_epcb2_files:
            try:
                if epcb2_file.stat().st_size > _MAX_ZIP_MEMBER_READ_BYTES:
                    continue
                epcb2_txt = epcb2_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "DOCHEAD" in epcb2_txt and "||" in epcb2_txt:
                cand_secs = [sec for sec in _split_stream_docs(epcb2_txt) if sec.get("doc_type") is not None]
                has_fp = any(sec["doc_type"] == "FOOTPRINT" for sec in cand_secs)
                has_pcb = any(sec["doc_type"] == "PCB" for sec in cand_secs)
                if has_fp and has_pcb and not valid_epcb2 and not fp_secs:
                    cand_counts: Counter[str] = Counter(str(sec["doc_type"]) for sec in cand_secs)
                    pcb_secs_fast = [sec for sec in cand_secs if sec["doc_type"] == "PCB"]
                    fp_uuids_fast = {sec["uuid"] for sec in cand_secs if sec["doc_type"] == "FOOTPRINT" and sec["uuid"]}
                    pcb_refs_fast = _extract_pcb_footprint_refs(pcb_secs_fast)
                    diag_fast: dict[str, Any] = {
                        "mode": "zip_complete",
                        "zip_members": zip_members,
                        "total_zip_members": total_zip_members,
                        "skipped_nested_zips": skipped_nested_zips,
                        "source_doc_counts": {
                            "epcb2": dict(epcb2_counts),
                            "zip": dict(cand_counts),
                            "footprint_sources": dict(fp_counts),
                        },
                        "footprint_sources_count": len(footprint_sources or []),
                        "fp_first_head": fp_first_head,
                        "merged_footprints": int(cand_counts.get("FOOTPRINT", 0)),
                        "merged_devices": int(cand_counts.get("DEVICE", 0)),
                        "pcb_footprint_refs": sorted(pcb_refs_fast),
                        "missing_footprints": len(pcb_refs_fast - fp_uuids_fast),
                    }
                    if log is not None:
                        log(
                            f"POST /verify-live truth-assembly mode={diag_fast['mode']} "
                            f"footprints={diag_fast['merged_footprints']} devices={diag_fast['merged_devices']} "
                            f"missing_fp={diag_fast['missing_footprints']} fp_sources={diag_fast['footprint_sources_count']} "
                            f"zip_members={total_zip_members}"
                        )
                    return proj_extract_dir, diag_fast

        for fpath in all_files:
            rel_name = fpath.relative_to(proj_extract_dir).as_posix()
            try:
                if fpath.stat().st_size > _MAX_ZIP_MEMBER_READ_BYTES:
                    continue
                raw = fpath.read_bytes()
            except OSError:
                continue
            if raw.startswith((b"PK\x03\x04", b"PK\x05\x06")):
                skipped_nested_zips.append(rel_name)
                continue
            if raw.startswith(b"\x1f\x8b"):
                gunzipped = _gunzip_bounded(raw, max_bytes=_MAX_ZIP_GUNZIP_BYTES)
                if gunzipped is None:
                    continue
                raw = gunzipped
            text = raw.decode("utf-8", errors="replace")
            if "DOCHEAD" in text and "||" in text:
                f_secs = [sec for sec in _split_stream_docs(text) if sec.get("doc_type") is not None]
                for sec in f_secs:
                    zip_counts[str(sec["doc_type"])] += 1
                zip_secs.extend(f_secs)

    epcb2_pcb = [sec for sec in epcb2_secs if sec["doc_type"] == "PCB"]
    zip_pcb = [sec for sec in zip_secs if sec["doc_type"] == "PCB"]
    pcb_secs = epcb2_pcb if epcb2_pcb else zip_pcb

    if not pcb_secs:
        if isinstance(epcb2_source, str) and epcb2_source.strip() and not valid_epcb2:
            raise ValueError(
                "Provided epcb2_source does not look like valid EasyEDA Pro .epcb2 stream text; "
                "please select your local .eprj3 folder instead."
            )
        raise ValueError("Provide 'project_path', 'epcb2_source', or 'project_zip_b64'.")

    # Deduplicate library docs in ascending priority order: epcb2_source < zip < footprint_sources
    lib_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    anon_counter = 0
    for sec in [*epcb2_secs, *zip_secs, *fp_secs]:
        dtype = str(sec["doc_type"])
        if dtype == "PCB":
            continue
        uuid = str(sec.get("uuid") or "").strip()
        if not uuid:
            anon_counter += 1
            dedup_id = f"__anon_{anon_counter}"
        else:
            dedup_id = uuid
        lib_by_key[(dtype, dedup_id)] = sec

    ordered_lib: list[dict[str, Any]] = []
    emitted_keys: set[tuple[str, str]] = set()
    for dtype in _LIVE_TRUTH_LIB_ORDER:
        for key, sec in lib_by_key.items():
            if key[0] == dtype:
                ordered_lib.append(sec)
                emitted_keys.add(key)
    for key, sec in lib_by_key.items():
        if key not in emitted_keys:
            ordered_lib.append(sec)

    merged_lines: list[str] = []
    for sec in [*ordered_lib, *pcb_secs]:
        merged_lines.append(str(sec["head_line"]))
        merged_lines.extend(str(ln) for ln in (sec.get("lines") or []))
    merged_text = "\n".join(merged_lines) + "\n"

    has_evar_files = False
    if proj_extract_usable and extracted_epcb2_files:
        p_root, meta_json, _, _ = _resolve_project_and_meta(proj_extract_dir)
        target_epcb2 = _find_epcb2_file(p_root, meta_json)
        target_epcb2.write_text(merged_text, encoding="utf-8")
        has_evar_files = bool(list(p_root.rglob("*.evar")))
        result_path = p_root
    else:
        live_proj_dir = live_root / "live_project"
        live_pcb = live_proj_dir / "pcb" / "live.epcb2"
        live_pcb.parent.mkdir(parents=True, exist_ok=True)
        live_pcb.write_text(merged_text, encoding="utf-8")
        if proj_extract_usable:
            for aux_file in all_files:
                if aux_file.suffix.lower() in {".evar", ".esch2"}:
                    if aux_file.suffix.lower() == ".evar":
                        has_evar_files = True
                    rel = aux_file.relative_to(proj_extract_dir)
                    dst = live_proj_dir / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    if dst.resolve() != aux_file.resolve():
                        dst.write_bytes(aux_file.read_bytes())
        if not has_evar_files:
            has_evar_files = bool(list(live_proj_dir.rglob("*.evar")))
        result_path = live_proj_dir if has_evar_files else live_pcb

    merged_fp_uuids = {
        str(sec.get("uuid") or "").strip()
        for sec in ordered_lib
        if sec.get("doc_type") == "FOOTPRINT" and str(sec.get("uuid") or "").strip()
    }
    merged_footprints = sum(1 for sec in ordered_lib if sec.get("doc_type") == "FOOTPRINT")
    merged_devices = sum(1 for sec in ordered_lib if sec.get("doc_type") == "DEVICE")
    pcb_fp_refs = _extract_pcb_footprint_refs(pcb_secs)
    missing_footprints = len(pcb_fp_refs - merged_fp_uuids)

    diag: dict[str, Any] = {
        "mode": "merged",
        "zip_members": zip_members,
        "total_zip_members": total_zip_members,
        "skipped_nested_zips": skipped_nested_zips,
        "source_doc_counts": {
            "epcb2": dict(epcb2_counts),
            "zip": dict(zip_counts),
            "footprint_sources": dict(fp_counts),
        },
        "footprint_sources_count": len(footprint_sources or []),
        "fp_first_head": fp_first_head,
        "merged_footprints": merged_footprints,
        "merged_devices": merged_devices,
        "pcb_footprint_refs": sorted(pcb_fp_refs),
        "missing_footprints": missing_footprints,
        "has_evar_files": has_evar_files,
    }
    if log is not None:
        log(
            f"POST /verify-live truth-assembly mode={diag['mode']} "
            f"footprints={merged_footprints} devices={merged_devices} "
            f"missing_fp={missing_footprints} fp_sources={diag['footprint_sources_count']} "
            f"zip_members={total_zip_members}"
        )
    return result_path, diag


def _execute_bridge_verification(
    bridge_state: dict[str, Any],
    *,
    project_path: Path,
    package_path: Path,
    variant: str,
    strict: bool,
    overlay_format: str,
    source_mode: str,
    temp_dir_handle: tempfile.TemporaryDirectory[str] | None = None,
    live_truth_diagnostics: dict[str, Any] | None = None,
) -> tuple[int, Path, dict[str, Any]]:
    from .runner import run_verification

    td = temp_dir_handle or tempfile.TemporaryDirectory(prefix="jlc_bridge_verify_")
    try:
        out_dir = Path(td.name) / "out"
        assert_output_dir_isolated(out_dir, [project_path, package_path])

        err_messages: list[str] = []
        with _VERIFY_EXEC_LOCK:
            exit_code, verify_findings, _written = run_verification(
                project_path=project_path,
                truth_path=None,
                package_path=package_path,
                out_dir=out_dir,
                variant=variant,
                strict=strict,
                report_format="all",
                overlay_format=overlay_format,
                error_sink=err_messages,
            )

        if verify_findings is None:
            detail = "\n".join(err_messages).strip() or f"Verification failed with exit code {exit_code}."
            raise RuntimeError(detail)

        payload = load_findings_from_path(out_dir)
        agent_report = _load_agent_report_if_present(out_dir)
    except BaseException:
        if temp_dir_handle is None:
            try:
                td.cleanup()
            except OSError:
                pass
        raise
    enriched = _update_bridge_report(
        bridge_state,
        payload=payload,
        agent_report=agent_report,
        report_dir=out_dir,
        source_mode=source_mode,
        live_truth_diagnostics=live_truth_diagnostics,
    )

    evicted: list[tempfile.TemporaryDirectory[str]] = []
    cond: threading.Condition = bridge_state["cond"]
    with cond:
        temp_dirs: list[tempfile.TemporaryDirectory[str]] = bridge_state["temp_dirs"]
        temp_dirs.append(td)
        active_rep = Path(bridge_state["report_dir"]).resolve() if bridge_state.get("report_dir") else None
        dirs_by_rev: dict[int, str] = bridge_state.setdefault("report_dirs_by_rev", {})
        while len(temp_dirs) > MAX_RETAINED_TEMP_DIRS:
            evict_idx: int | None = None
            for idx_td, cand in enumerate(temp_dirs):
                cand_root = Path(cand.name).resolve()
                if active_rep is not None and (active_rep == cand_root or cand_root in active_rep.parents):
                    continue
                evict_idx = idx_td
                break
            if evict_idx is None:
                break
            cand = temp_dirs.pop(evict_idx)
            cand_root = Path(cand.name).resolve()
            evicted.append(cand)
            for old_rev in [
                rk
                for rk, rp in list(dirs_by_rev.items())
                if Path(rp).resolve() == cand_root or cand_root in Path(rp).resolve().parents
            ]:
                dirs_by_rev.pop(old_rev, None)
    for old_td in evicted:
        try:
            old_td.cleanup()
        except OSError:
            pass

    return int(exit_code), out_dir, enriched


class _BridgeHTTPServer(ThreadingHTTPServer):
    """Loopback ThreadingHTTPServer that wakes waiting /events listeners cleanly on shutdown."""

    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[BaseHTTPRequestHandler],
        *,
        bridge_state: dict[str, Any],
    ) -> None:
        self.bridge_state = bridge_state
        super().__init__(server_address, RequestHandlerClass)

    def shutdown(self) -> None:
        cond: threading.Condition = self.bridge_state["cond"]
        with cond:
            self.bridge_state["stopping"] = True
            cond.notify_all()
        super().shutdown()

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)

    def server_close(self) -> None:
        cond: threading.Condition = self.bridge_state["cond"]
        with cond:
            self.bridge_state["stopping"] = True
            cond.notify_all()
            temp_dirs = list(self.bridge_state.get("temp_dirs") or [])
            self.bridge_state["temp_dirs"] = []
            if isinstance(self.bridge_state.get("report_dirs_by_rev"), dict):
                self.bridge_state["report_dirs_by_rev"].clear()
        for td in temp_dirs:
            try:
                td.cleanup()
            except OSError:
                pass
        super().server_close()


def _render_bridge_status_html() -> bytes:
    """Render a zero-CDN, pure-Chinese, anti-translate dark desktop dashboard served at GET /."""
    favicon_svg = (
        "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E"
        "%3Crect x='2' y='2' width='60' height='60' rx='14' fill='%230b1528' stroke='%2338bdf8' stroke-width='2.5'/%3E"
        "%3Cpath d='M32 11l18 7.5-2.2 20L32 54 16.2 38.5 14 18.5z' fill='%230f233e' stroke='%2338bdf8' stroke-width='2.5'/%3E"
        "%3Cpath d='M23 32l6.5 6.8L42 25' fill='none' stroke='%2310b981' stroke-width='5' stroke-linecap='round' stroke-linejoin='round'/%3E"
        "%3C/svg%3E"
    )
    html = f"""<!DOCTYPE html>
<html lang="zh-CN" translate="no" class="notranslate">
<head>
<meta charset="utf-8"/>
<meta name="google" content="notranslate"/>
<meta name="color-scheme" content="dark"/>
<meta name="theme-color" content="#0b1120"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>FabVerify 本地校验引擎</title>
<link rel="icon" type="image/svg+xml" href="{favicon_svg}"/>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0;
    padding: 0;
    min-height: 100%;
    background: radial-gradient(circle at top right, #12213d 0%, #0b1120 48%, #070b14 100%);
    color: #e2e8f0;
    font-family: "Microsoft YaHei UI", "PingFang SC", "Segoe UI", system-ui, sans-serif;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }}
  ::-webkit-scrollbar {{ width: 6px; height: 6px; }}
  ::-webkit-scrollbar-track {{ background: #0b1120; }}
  ::-webkit-scrollbar-thumb {{ background: #26354f; border-radius: 999px; }}
  ::-webkit-scrollbar-thumb:hover {{ background: #38bdf8; }}
  body {{ padding: 18px 16px 20px; display: flex; justify-content: center; }}
  .wrap {{ width: 100%; max-width: 500px; display: flex; flex-direction: column; gap: 12px; }}
  .card {{
    background: rgba(19, 28, 49, 0.94);
    border: 1px solid #26354f;
    border-radius: 12px;
    padding: 15px 16px;
    box-shadow: 0 10px 28px rgba(2, 6, 23, 0.42);
  }}
  .header-top {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
  }}
  .brand {{ display: flex; align-items: center; gap: 11px; min-width: 0; }}
  .brand-icon {{ width: 34px; height: 34px; flex: 0 0 34px; }}
  h1 {{ margin: 0; font-size: 16px; font-weight: 700; color: #f8fafc; letter-spacing: 0.2px; }}
  .subtitle {{ font-size: 11.5px; color: #94a3b8; margin-top: 2px; }}
  .pill {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 11.5px;
    font-weight: 600;
    background: #17233a;
    color: #94a3b8;
    border: 1px solid #334155;
    white-space: nowrap;
  }}
  .pill .dot {{
    width: 7px;
    height: 7px;
    border-radius: 999px;
    background: #38bdf8;
    box-shadow: 0 0 0 0 rgba(56, 189, 248, 0.55);
    animation: pulse-ready 2.4s infinite;
  }}
  .pill.ready {{ background: rgba(12, 74, 110, 0.45); color: #7dd3fc; border-color: rgba(56, 189, 248, 0.55); }}
  .pill.ready .dot {{ background: #38bdf8; box-shadow: 0 0 0 0 rgba(56, 189, 248, 0.55); animation: pulse-ready 2.4s infinite; }}
  .pill.ok {{ background: rgba(6, 78, 59, 0.85); color: #6ee7b7; border-color: #10b981; }}
  .pill.ok .dot {{ background: #10b981; box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.65); animation: pulse-ok 2.2s infinite; }}
  .pill.err {{ background: rgba(127, 29, 29, 0.8); color: #fca5a5; border-color: #ef4444; }}
  .pill.err .dot {{ background: #ef4444; animation: none; }}
  @keyframes pulse-ready {{
    0% {{ box-shadow: 0 0 0 0 rgba(56, 189, 248, 0.48); }}
    70% {{ box-shadow: 0 0 0 6px rgba(56, 189, 248, 0); }}
    100% {{ box-shadow: 0 0 0 0 rgba(56, 189, 248, 0); }}
  }}
  @keyframes pulse-ok {{
    0% {{ box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.5); }}
    70% {{ box-shadow: 0 0 0 6px rgba(16, 185, 129, 0); }}
    100% {{ box-shadow: 0 0 0 0 rgba(16, 185, 129, 0); }}
  }}
  .grid {{
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 9px;
    margin-top: 13px;
  }}
  .stat {{
    background: #0f172a;
    border: 1px solid #1e293b;
    border-radius: 9px;
    padding: 9px 11px;
  }}
  .lbl {{ font-size: 11px; color: #94a3b8; }}
  .val {{
    font-size: 13.5px;
    font-weight: 700;
    margin-top: 3px;
    color: #7dd3fc;
    word-break: break-all;
  }}
  .val.ok {{ color: #34d399; }}
  .val.warn {{ color: #fbbf24; }}
  .val.err {{ color: #f87171; }}
  .val.mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12.5px; }}
  .actions {{
    display: flex;
    gap: 8px;
    margin-top: 12px;
    flex-wrap: wrap;
  }}
  button {{
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 8px 12px;
    font-size: 12.5px;
    font-weight: 600;
    font-family: inherit;
    cursor: pointer;
    transition: background 0.15s ease, border-color 0.15s ease, opacity 0.15s ease;
  }}
  .btn-primary {{
    flex: 1 1 210px;
    background: #0284c7;
    color: #f8fafc;
    border-color: #38bdf8;
  }}
  .btn-primary:hover:not(:disabled) {{ background: #0369a1; }}
  .btn-primary:disabled {{
    background: #1e293b;
    color: #64748b;
    border-color: #334155;
    cursor: not-allowed;
  }}
  .btn-secondary {{
    flex: 0 0 auto;
    background: #17233a;
    color: #cbd5e1;
    border-color: #334155;
  }}
  .btn-secondary:hover {{ background: #1e2e4a; border-color: #475569; color: #f8fafc; }}
  .guide-title {{
    font-size: 13.5px;
    font-weight: 700;
    color: #f1f5f9;
    margin: 0 0 8px;
    display: flex;
    align-items: center;
    gap: 6px;
  }}
  .guide-badge {{
    display: inline-block;
    font-size: 10.5px;
    font-weight: 700;
    color: #38bdf8;
    background: rgba(2, 132, 199, 0.16);
    border: 1px solid rgba(56, 189, 248, 0.35);
    padding: 1px 6px;
    border-radius: 999px;
  }}
  ol {{ margin: 0; padding-left: 19px; color: #cbd5e1; font-size: 12.5px; }}
  li {{ margin-bottom: 7px; }}
  li:last-child {{ margin-bottom: 0; }}
  code {{
    background: #0f172a;
    border: 1px solid #1e293b;
    padding: 1px 5px;
    border-radius: 4px;
    color: #7dd3fc;
    font-size: 11.5px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }}
  .footer {{
    font-size: 11.5px;
    color: #94a3b8;
    line-height: 1.55;
    padding: 0 4px;
    text-align: left;
  }}
  .footer strong {{ color: #cbd5e1; font-weight: 600; }}
  .enig-card-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}
  .enig-card-title {{
    font-size: 13px;
    font-weight: 700;
    color: #fde68a;
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
  }}
  .enig-card-actions {{
    display: flex;
    align-items: center;
    gap: 6px;
    flex-shrink: 0;
  }}
  .enig-chip {{
    display: inline-flex;
    align-items: center;
    padding: 2px 7px;
    border-radius: 999px;
    font-size: 10.5px;
    font-weight: 700;
    color: #fde68a;
    background: rgba(146, 101, 20, 0.25);
    border: 1px solid rgba(212, 175, 55, 0.45);
    white-space: nowrap;
  }}
  .enig-toggle-btn {{
    padding: 3px 8px;
    font-size: 11px;
    background: #17233a;
    color: #cbd5e1;
    border: 1px solid #334155;
    border-radius: 6px;
  }}
  .enig-toggle-btn:hover {{ border-color: #d4af37; color: #fde68a; }}
  .enig-body {{ margin-top: 10px; padding-top: 10px; border-top: 1px solid rgba(212, 175, 55, 0.22); }}
  .enig-desc {{ font-size: 11.5px; color: #cbd5e1; line-height: 1.5; margin: 0 0 9px; }}
  .enig-row {{ display: flex; gap: 7px; align-items: center; flex-wrap: wrap; margin-bottom: 8px; }}
  .enig-row:last-child {{ margin-bottom: 0; }}
  .enig-input {{
    flex: 1 1 180px;
    min-width: 0;
    background: #0b1120;
    border: 1px solid #334155;
    color: #f8fafc;
    border-radius: 7px;
    padding: 7px 9px;
    font-size: 12px;
    font-family: inherit;
    outline: none;
  }}
  .enig-input:focus {{ border-color: #eab308; }}
  .enig-link-btn {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    text-decoration: none;
    border-radius: 7px;
    padding: 6px 10px;
    font-size: 11.5px;
    font-weight: 600;
    background: #17233a;
    color: #fde68a;
    border: 1px solid rgba(212, 175, 55, 0.45);
    white-space: nowrap;
  }}
  .enig-link-btn:hover {{ background: rgba(146, 101, 20, 0.35); }}
  .enig-plaque {{
    position: relative;
    overflow: hidden;
    border-radius: 10px;
    padding: 12px 13px;
    background: linear-gradient(135deg, #2b210e 0%, #5c4518 35%, #d4af37 72%, #8a6620 100%);
    border: 1px solid #f5d87e;
    color: #fffbeb;
    box-shadow: 0 6px 18px rgba(0, 0, 0, 0.38);
    margin-bottom: 9px;
  }}
  .enig-plaque::after {{
    content: "";
    position: absolute;
    inset: 0;
    background: linear-gradient(110deg, transparent 25%, rgba(255, 250, 220, 0.28) 50%, transparent 75%);
    transform: translateX(-120%);
    animation: enig-sweep 4.8s ease-in-out infinite;
    pointer-events: none;
  }}
  .enig-plaque-top, .enig-plaque-bot {{
    position: relative;
    z-index: 1;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }}
  .enig-plaque-top {{ font-size: 13px; font-weight: 800; color: #fff8db; text-shadow: 0 1px 2px rgba(0, 0, 0, 0.5); }}
  .enig-plaque-no {{
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 10.5px;
    padding: 2px 7px;
    border-radius: 5px;
    background: rgba(15, 12, 6, 0.55);
    border: 1px solid rgba(253, 230, 138, 0.65);
    color: #fde68a;
  }}
  .enig-plaque-bot {{ margin-top: 9px; font-size: 11px; color: #fef3c7; text-shadow: 0 1px 2px rgba(0, 0, 0, 0.45); }}
  .enig-switch-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 8px 10px;
    border-radius: 8px;
    background: rgba(15, 23, 42, 0.72);
    border: 1px solid rgba(212, 175, 55, 0.28);
    margin-bottom: 8px;
  }}
  .autostart-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-top: 10px;
    padding: 9px 11px;
    border-radius: 9px;
    background: rgba(15, 23, 42, 0.85);
    border: 1px solid #1e293b;
  }}
  .autostart-lbl {{ font-size: 12px; font-weight: 600; color: #f1f5f9; }}
  .autostart-sub {{ font-size: 10.5px; color: #94a3b8; line-height: 1.4; margin-top: 2px; }}
  .autostart-msg {{ font-size: 10.5px; color: #7dd3fc; margin-top: 5px; min-height: 14px; }}
  .autostart-switch input:checked + .enig-slider {{ background: linear-gradient(135deg, #0284c7, #10b981); }}
  .autostart-switch input:checked + .enig-slider::before {{ transform: translateX(16px); background: #f8fafc; }}
  body.theme-enig .autostart-row {{ background: #0e0d0a; border-color: rgba(212, 175, 55, 0.28); }}
  body.theme-enig .autostart-lbl {{ color: #fef3c7; }}
  body.theme-enig .autostart-msg {{ color: #fde68a; }}
  body.theme-enig .autostart-switch input:checked + .enig-slider {{ background: linear-gradient(135deg, #b45309, #eab308); }}
  body.theme-enig .autostart-switch input:checked + .enig-slider::before {{ transform: translateX(16px); background: #0b0b0d; }}
  .enig-switch-lbl {{ font-size: 12px; font-weight: 600; color: #fef3c7; }}
  .enig-switch-sub {{ font-size: 10.5px; color: #94a3b8; }}
  .enig-switch {{ position: relative; display: inline-block; width: 38px; height: 22px; flex-shrink: 0; }}
  .enig-switch input {{ opacity: 0; width: 0; height: 0; }}
  .enig-slider {{
    position: absolute; cursor: pointer; inset: 0; background: #334155;
    border-radius: 999px; transition: background 0.18s ease;
  }}
  .enig-slider::before {{
    content: ""; position: absolute; height: 16px; width: 16px; left: 3px; top: 3px;
    background: #f8fafc; border-radius: 50%; transition: transform 0.18s ease;
  }}
  .enig-switch input:checked + .enig-slider {{ background: linear-gradient(135deg, #b45309, #eab308); }}
  .enig-switch input:checked + .enig-slider::before {{ transform: translateX(16px); background: #0b0b0d; }}
  .enig-msg {{ font-size: 11px; color: #fde68a; min-height: 15px; line-height: 1.45; }}
  .enig-privacy {{ font-size: 10.5px; color: #94a3b8; margin-top: 6px; line-height: 1.45; }}
  .hidden {{ display: none !important; }}
  @keyframes enig-sweep {{
    0%, 55% {{ transform: translateX(-120%); }}
    100% {{ transform: translateX(120%); }}
  }}
  body.theme-enig {{
    background: radial-gradient(circle at top right, #1f1a0f 0%, #0b0b0d 48%, #050507 100%);
    color: #f5efe0;
  }}
  body.theme-enig .card {{
    position: relative;
    overflow: hidden;
    background: rgba(18, 17, 14, 0.96);
    border-color: rgba(212, 175, 55, 0.45);
    box-shadow: 0 10px 28px rgba(0, 0, 0, 0.55), inset 0 1px 0 rgba(253, 230, 138, 0.12);
  }}
  body.theme-enig .status-card::after {{
    content: "";
    position: absolute;
    inset: 0;
    background: linear-gradient(110deg, transparent 35%, rgba(234, 179, 8, 0.08) 50%, transparent 65%);
    transform: translateX(-120%);
    animation: enig-sweep 6.5s ease-in-out infinite;
    pointer-events: none;
  }}
  body.theme-enig .stat {{ background: #0e0d0a; border-color: rgba(212, 175, 55, 0.25); }}
  body.theme-enig .val {{ color: #fde68a; }}
  body.theme-enig .val.ok {{ color: #fbbf24; }}
  body.theme-enig .btn-primary {{
    background: linear-gradient(135deg, #b45309, #d97706, #eab308);
    color: #0b0b0d;
    border-color: #fde68a;
    font-weight: 700;
  }}
  body.theme-enig .btn-primary:hover:not(:disabled) {{ filter: brightness(1.07); }}
  body.theme-enig .btn-secondary {{ background: #1d1911; color: #f5efe0; border-color: rgba(212, 175, 55, 0.35); }}
  body.theme-enig .btn-secondary:hover {{ background: #2a2417; border-color: #eab308; }}
  body.theme-enig .guide-badge {{ color: #fde68a; background: rgba(180, 130, 20, 0.2); border-color: rgba(212, 175, 55, 0.45); }}
  body.theme-enig code {{ background: #0e0d0a; border-color: rgba(212, 175, 55, 0.28); color: #fde68a; }}
  body.theme-enig .enig-input {{ background: #090806; border-color: rgba(212, 175, 55, 0.35); color: #fef3c7; }}
  body.theme-enig .pill.ok {{ background: rgba(120, 88, 22, 0.42); color: #fde68a; border-color: #d4af37; }}
  body.theme-enig .pill.ok .dot {{ background: #eab308; box-shadow: 0 0 0 0 rgba(234, 179, 8, 0.55); }}
  body.theme-enig .enig-switch-row {{ background: rgba(12, 10, 7, 0.85); }}
  .col-main, .col-side {{ display: flex; flex-direction: column; gap: 12px; min-width: 0; }}
  @media (min-width: 860px) {{
    body {{ padding: 28px 28px 24px; align-items: center; }}
    .wrap {{
      max-width: 960px;
      display: grid;
      grid-template-columns: minmax(0, 1.05fr) minmax(0, 1fr);
      gap: 16px;
      align-items: start;
    }}
    .col-main, .col-side {{ gap: 14px; }}
    .footer {{ grid-column: 1 / -1; text-align: center; }}
  }}
</style>
</head>
<body class="notranslate">
  <div class="wrap">
    <div class="col-main">
    <div class="card status-card">
      <div class="header-top">
        <div class="brand">
          <svg class="brand-icon" viewBox="0 0 64 64" aria-hidden="true">
            <rect x="2" y="2" width="60" height="60" rx="14" fill="#0b1528" stroke="#38bdf8" stroke-width="2.5"/>
            <path d="M8 20h10l4 4M56 20H46l-4 4M8 44h10l4-4M56 44H46l-4-4" fill="none" stroke="#0e7490" stroke-width="2.2" stroke-linecap="round"/>
            <path d="M32 11l18 7.5-2.2 20L32 54 16.2 38.5 14 18.5z" fill="#0f233e" stroke="#38bdf8" stroke-width="2.6" stroke-linejoin="round"/>
            <path d="M23 32l6.5 6.8L42 25" fill="none" stroke="#10b981" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
          <div>
            <h1>FabVerify 本地校验引擎</h1>
            <div class="subtitle">嘉立创 EDA 专业版只读制造验证伴侣 · jlc-verify-bridge</div>
          </div>
        </div>
        <span id="ext-pill" class="pill ready" title="引擎已在本机 127.0.0.1 就绪，可随时在嘉立创 EDA 中一键导出并校验"><span class="dot"></span><span id="ext-pill-text">引擎已就绪 · 待命</span></span>
      </div>

      <div class="grid">
        <div class="stat">
          <div class="lbl">引擎状态</div>
          <div id="st-service" class="val ok">运行中 · v{__version__}</div>
        </div>
        <div class="stat">
          <div class="lbl">最新体检结果</div>
          <div id="st-report" class="val">尚未运行</div>
        </div>
        <div class="stat">
          <div class="lbl">校验模式</div>
          <div id="st-mode" class="val">待命中</div>
        </div>
        <div class="stat">
          <div class="lbl">本机地址</div>
          <div id="st-addr" class="val mono">127.0.0.1:49635</div>
        </div>
      </div>

      <div class="actions">
        <button id="btn-open-report" class="btn-primary" type="button" disabled>打开双面交互叠图 (report.html)</button>
        <button id="btn-copy-mcp" class="btn-secondary" type="button" title="复制免 Python AI 遥控 MCP 配置（支持 Cursor / Antigravity / Claude Code / Codex / Cherry Studio）">🤖 复制 AI 接入配置</button>
        <button id="btn-copy-addr" class="btn-secondary" type="button">复制本机地址</button>
      </div>
      <div id="mcp-hint-msg" class="autostart-msg">AI 遥控接口已就绪（免 Python）：<code id="st-mcp-url">http://127.0.0.1:49635/mcp</code></div>

      <div class="autostart-row">
        <div>
          <div class="autostart-lbl">开机静默常驻托盘</div>
          <div class="autostart-sub">登录 Windows 后自动后台启动（不弹窗），打开嘉立创 EDA 直接点一次即可体检</div>
        </div>
        <label class="enig-switch autostart-switch" title="开机静默常驻托盘">
          <input id="autostart-checkbox" type="checkbox"/>
          <span class="enig-slider"></span>
        </label>
      </div>
      <div id="autostart-msg" class="autostart-msg"></div>
    </div>
    </div>

    <div class="col-side">
    <div class="card">
      <div class="guide-title">
        <span>3 步出《出厂签收体检单》</span>
        <span class="guide-badge">新手指南</span>
      </div>
      <ol>
        <li>在嘉立创 EDA 专业版扩展广场搜索 <code>FabVerify 制造验证助手</code> 安装（或通过 <code>高级 → 扩展管理器 → 导入</code> 安装 <code>.eext</code>）。</li>
        <li>打开扩展 <code>配置</code>，务必勾选 <code>显示在顶部菜单</code> 与 <code>允许外部交互</code>。</li>
        <li>打开任意 PCB → 顶部菜单 <code>FabVerify</code> → 点击 <code>一键导出并校验当前 PCB</code>，即可查看《出厂签收体检单》与双面铜皮叠图。</li>
      </ol>
    </div>

    <div class="card">
      <div class="enig-card-head">
        <div class="enig-card-title"><span>✦ 创世验板师 · 黑油沉金铭牌</span></div>
        <div class="enig-card-actions">
          <span id="enig-chip" class="enig-chip">前 1,000 名限定</span>
          <button id="btn-enig-expand" class="enig-toggle-btn" type="button">展开</button>
        </div>
      </div>
      <div id="enig-body" class="enig-body hidden">
        <div id="enig-unforged-view">
          <p class="enig-desc">觉得好用就点颗 Star 支持一下开源吧！前 1,000 位 Star 可免费铸造唯一编号的黑油沉金创世铭牌，并永久解锁 ENIG 24K 沉金外观。</p>
          <div class="enig-row">
            <a class="enig-link-btn" href="{GITHUB_REPO_URL}" target="_blank" rel="noopener noreferrer">★ 去 GitHub 点 Star</a>
          </div>
          <div class="enig-row">
            <input id="enig-user-input" class="enig-input" type="text" placeholder="输入 GitHub 英文用户名（如 xuxiaojiu0701-collab）"/>
            <button id="btn-enig-forge" class="btn-primary" type="button" style="flex:0 0 auto;padding:7px 12px;">铸造沉金铭牌</button>
          </div>
          <div class="enig-privacy">仅在你主动点击「铸造沉金铭牌」时查询一次 GitHub 公开 Star 列表，绝不上传任何工程文件；不点 Star 全部校验功能照常免费使用。</div>
        </div>
        <div id="enig-forged-view" class="hidden">
          <div class="enig-plaque">
            <div class="enig-plaque-top">
              <span id="enig-plaque-title">✦ 创世沉金铭牌 NO.0000</span>
              <span id="enig-plaque-no" class="enig-plaque-no">NO. 0000 / 1000</span>
            </div>
            <div class="enig-plaque-bot">
              <span id="enig-plaque-user">永久铭刻 @-</span>
              <span>单机单次永久封存 · 不可改绑</span>
            </div>
          </div>
          <div class="enig-switch-row">
            <div>
              <div class="enig-switch-lbl">启用黑油沉金 (ENIG) 主题</div>
              <div class="enig-switch-sub">同步生效于桌面伴侣、EDA 面板与 report.html</div>
            </div>
            <label class="enig-switch" title="切换黑油沉金主题">
              <input id="enig-theme-checkbox" type="checkbox"/>
              <span class="enig-slider"></span>
            </label>
          </div>
          <div class="enig-row">
            <a class="enig-link-btn" href="{GITHUB_REPO_URL}" target="_blank" rel="noopener noreferrer">访问仓库</a>
          </div>
        </div>
        <div id="enig-msg" class="enig-msg"></div>
      </div>
    </div>
    </div>

    <div class="footer">
      <strong>隐私与常驻说明：</strong>100% 本机回环运行（<code>127.0.0.1</code>），绝不上传任何工程文件；仅在主动点击「铸造沉金铭牌」时只读查询 GitHub 公开 API。关闭此窗口后引擎将继续常驻右下角托盘；如需退出请右键托盘盾牌图标。
      <span style="display:inline-block;margin-left:6px;"><a href="{GITHUB_REPO_URL}/issues" target="_blank" rel="noopener noreferrer" style="color:#7dd3fc;">反馈问题 / GitHub Issues</a></span>
    </div>
  </div>

  <script>
  (function() {{
    "use strict";
    var MODE_LABELS = {{
      verify_live: "一键实检",
      verify: "外部生产包",
      mcp_push: "AI 联动推送",
      static: "离线报告"
    }};
    var extPill = document.getElementById("ext-pill");
    var extPillText = document.getElementById("ext-pill-text");
    var stService = document.getElementById("st-service");
    var stReport = document.getElementById("st-report");
    var stMode = document.getElementById("st-mode");
    var stAddr = document.getElementById("st-addr");
    var stMcpUrl = document.getElementById("st-mcp-url");
    var mcpHintMsg = document.getElementById("mcp-hint-msg");
    var btnOpenReport = document.getElementById("btn-open-report");
    var btnCopyMcp = document.getElementById("btn-copy-mcp");
    var btnCopyAddr = document.getElementById("btn-copy-addr");
    var enigChip = document.getElementById("enig-chip");
    var btnEnigExpand = document.getElementById("btn-enig-expand");
    var enigBody = document.getElementById("enig-body");
    var enigUnforged = document.getElementById("enig-unforged-view");
    var enigForged = document.getElementById("enig-forged-view");
    var enigUserInput = document.getElementById("enig-user-input");
    var btnEnigForge = document.getElementById("btn-enig-forge");
    var enigPlaqueTitle = document.getElementById("enig-plaque-title");
    var enigPlaqueNo = document.getElementById("enig-plaque-no");
    var enigPlaqueUser = document.getElementById("enig-plaque-user");
    var enigThemeCb = document.getElementById("enig-theme-checkbox");
    var enigMsg = document.getElementById("enig-msg");
    var autostartCb = document.getElementById("autostart-checkbox");
    var autostartMsg = document.getElementById("autostart-msg");
    var copyTimer = null;
    var enigExpanded = false;

    function applyAutostartUI(info) {{
      if (!autostartCb) return;
      if (!info || info.supported === false) {{
        autostartCb.checked = false;
        autostartCb.disabled = true;
        if (autostartMsg) autostartMsg.textContent = (info && info.reason) || "当前系统暂不支持开机自启。";
        return;
      }}
      autostartCb.disabled = false;
      autostartCb.checked = Boolean(info.enabled);
    }}

    function fetchAutostartStatus() {{
      if (!autostartCb) return;
      fetch("/autostart", {{ cache: "no-store" }})
        .then(function(r) {{ return r.ok ? r.json() : null; }})
        .then(function(d) {{
          if (d && d.autostart) applyAutostartUI(d.autostart);
        }})
        .catch(function() {{}});
    }}

    if (autostartCb) {{
      autostartCb.addEventListener("change", function() {{
        var desired = Boolean(autostartCb.checked);
        autostartCb.disabled = true;
        if (autostartMsg) autostartMsg.textContent = desired ? "正在写入开机自启..." : "正在关闭开机自启...";
        fetch("/autostart", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ enabled: desired }})
        }})
          .then(function(resp) {{
            return resp.json().then(function(data) {{ return {{ ok: resp.ok, data: data }}; }});
          }})
          .then(function(res) {{
            if (res.ok && res.data && res.data.autostart) {{
              applyAutostartUI(res.data.autostart);
              if (autostartMsg) {{
                autostartMsg.textContent = res.data.autostart.enabled
                  ? "已开启开机自启 · 下次登录 Windows 自动常驻右下角托盘。"
                  : "已关闭开机自启。";
              }}
            }} else {{
              autostartCb.disabled = false;
              autostartCb.checked = !desired;
              if (autostartMsg) autostartMsg.textContent = (res.data && res.data.error) || "设置开机自启失败。";
            }}
          }})
          .catch(function() {{
            autostartCb.disabled = false;
            autostartCb.checked = !desired;
            if (autostartMsg) autostartMsg.textContent = "请求失败，请确认本地引擎仍在运行。";
          }});
      }});
      fetchAutostartStatus();
    }}

    function pad4(num) {{
      var s = String(Number(num || 0));
      while (s.length < 4) s = "0" + s;
      return s;
    }}

    function applyBadgeUI(b) {{
      var forged = Boolean(b && b.forged && b.badge_no);
      var themeOn = Boolean(forged && b.theme_enabled);
      document.body.classList.toggle("theme-enig", themeOn);
      if (enigUnforged) enigUnforged.classList.toggle("hidden", forged);
      if (enigForged) enigForged.classList.toggle("hidden", !forged);
      if (forged) {{
        var noStr = pad4(b.badge_no);
        var maxStr = String(b.max_slots || 1000);
        if (enigChip) enigChip.textContent = "ENIG NO." + noStr;
        if (enigPlaqueTitle) enigPlaqueTitle.textContent = "✦ 创世沉金铭牌 NO." + noStr;
        if (enigPlaqueNo) enigPlaqueNo.textContent = "NO. " + noStr + " / " + maxStr;
        if (enigPlaqueUser) enigPlaqueUser.textContent = "永久铭刻 @" + String(b.github_username || "");
        if (enigThemeCb) enigThemeCb.checked = themeOn;
      }} else {{
        if (enigChip) enigChip.textContent = "前 1,000 名限定";
        if (enigThemeCb) enigThemeCb.checked = false;
      }}
    }}

    function setEnigMessage(text) {{
      if (enigMsg) enigMsg.textContent = String(text || "");
    }}

    if (btnEnigExpand && enigBody) {{
      btnEnigExpand.addEventListener("click", function() {{
        enigExpanded = !enigExpanded;
        enigBody.classList.toggle("hidden", !enigExpanded);
        btnEnigExpand.textContent = enigExpanded ? "收起" : "展开";
        if (enigExpanded) {{
          fetch("/badge", {{ cache: "no-store" }})
            .then(function(r) {{ return r.ok ? r.json() : null; }})
            .then(function(d) {{ if (d && d.badge) applyBadgeUI(d.badge); }})
            .catch(function() {{}});
        }}
      }});
    }}

    if (btnEnigForge) {{
      btnEnigForge.addEventListener("click", function() {{
        var username = enigUserInput ? enigUserInput.value.trim() : "";
        if (!username) {{
          setEnigMessage("请输入已点 Star 的 GitHub 用户名。");
          return;
        }}
        btnEnigForge.disabled = true;
        btnEnigForge.textContent = "查询中...";
        setEnigMessage("正在核验 GitHub Star 顺位...");
        fetch("/badge/forge", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ github_username: username }})
        }})
          .then(function(resp) {{
            return resp.json().then(function(data) {{ return {{ ok: resp.ok, status: resp.status, data: data }}; }});
          }})
          .then(function(res) {{
            if (res.ok && res.data && res.data.badge) {{
              applyBadgeUI(res.data.badge);
              var noStr = pad4(res.data.badge.badge_no);
              setEnigMessage(
                res.data.already_sealed
                  ? ("本机已永久封存铭牌 NO." + noStr + "。")
                  : ("铸造完成，你的永久沉金铭牌编号为 NO." + noStr + "！")
              );
            }} else {{
              if (res.data && res.data.badge) applyBadgeUI(res.data.badge);
              setEnigMessage((res.data && res.data.error) || ("铸造失败 (HTTP " + res.status + ")"));
            }}
          }})
          .catch(function() {{
            setEnigMessage("请求失败，请确认网络畅通后重试。");
          }})
          .finally(function() {{
            btnEnigForge.disabled = false;
            btnEnigForge.textContent = "铸造沉金铭牌";
          }});
      }});
    }}

    if (enigThemeCb) {{
      enigThemeCb.addEventListener("change", function() {{
        var desired = Boolean(enigThemeCb.checked);
        fetch("/badge/theme", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ enabled: desired }})
        }})
          .then(function(resp) {{
            return resp.json().then(function(data) {{ return {{ ok: resp.ok, data: data }}; }});
          }})
          .then(function(res) {{
            if (res.ok && res.data && res.data.badge) {{
              applyBadgeUI(res.data.badge);
              setEnigMessage(desired ? "已启用黑油沉金 (ENIG) 主题。" : "已切回经典深蓝主题。");
            }} else {{
              enigThemeCb.checked = !desired;
              setEnigMessage((res.data && res.data.error) || "主题切换失败。");
            }}
          }})
          .catch(function() {{
            enigThemeCb.checked = !desired;
            setEnigMessage("主题切换请求失败。");
          }});
      }});
    }}

    if (stAddr) {{
      stAddr.textContent = window.location.host || "127.0.0.1:49635";
    }}
    if (stMcpUrl) {{
      var mcpOrigin = window.location.origin || ("http://" + (window.location.host || "127.0.0.1:49635"));
      stMcpUrl.textContent = mcpOrigin + "/mcp";
    }}

    function copyFallback(text) {{
      var ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "readonly");
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      try {{
        document.execCommand("copy");
      }} finally {{
        document.body.removeChild(ta);
      }}
    }}

    if (btnCopyMcp) {{
      var mcpCopyTimer = null;
      btnCopyMcp.addEventListener("click", function() {{
        var origin = window.location.origin || ("http://" + (window.location.host || "127.0.0.1:49635"));
        var cfg = JSON.stringify({{
          mcpServers: {{
            "jlc-fab-verify": {{
              url: origin + "/mcp"
            }}
          }}
        }}, null, 2);
        var done = function() {{
          btnCopyMcp.textContent = "已复制 MCP 配置 ✓";
          if (mcpHintMsg) {{
            mcpHintMsg.textContent = "已复制免 Python MCP 配置！粘贴到 Cursor / Antigravity / Claude Code / Codex / Cherry Studio 即可让 AI 直接遥控当前 EDA 插件。";
          }}
          if (mcpCopyTimer) clearTimeout(mcpCopyTimer);
          mcpCopyTimer = setTimeout(function() {{
            btnCopyMcp.textContent = "🤖 复制 AI 接入配置";
          }}, 2200);
        }};
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {{
          navigator.clipboard.writeText(cfg).then(done, function() {{
            copyFallback(cfg);
            done();
          }});
        }} else {{
          copyFallback(cfg);
          done();
        }}
      }});
    }}

    if (btnCopyAddr) {{
      btnCopyAddr.addEventListener("click", function() {{
        var origin = window.location.origin || ("http://" + (window.location.host || "127.0.0.1:49635"));
        var done = function() {{
          btnCopyAddr.textContent = "已复制 ✓";
          if (copyTimer) clearTimeout(copyTimer);
          copyTimer = setTimeout(function() {{
            btnCopyAddr.textContent = "复制本机地址";
          }}, 1800);
        }};
        if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {{
          navigator.clipboard.writeText(origin).then(done, function() {{
            copyFallback(origin);
            done();
          }});
        }} else {{
          copyFallback(origin);
          done();
        }}
      }});
    }}

    if (btnOpenReport) {{
      btnOpenReport.addEventListener("click", function() {{
        if (btnOpenReport.disabled) return;
        fetch("/open-report", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: "{{}}"
        }}).then(function(resp) {{
          if (!resp.ok) throw new Error("HTTP " + resp.status);
          return resp.json();
        }}).then(function(data) {{
          if (!data || !data.opened) {{
            window.open((data && data.url) || "/report.html", "_blank", "noopener,noreferrer");
          }}
        }}).catch(function() {{
          window.open("/report.html", "_blank", "noopener,noreferrer");
        }});
      }});
    }}

    async function refresh() {{
      try {{
        var resp = await fetch("/health?probe_gateway=0", {{ cache: "no-store" }});
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        var data = await resp.json();
        if (data && data.enig_badge) {{
          applyBadgeUI(data.enig_badge);
        }}
        stService.textContent = "运行中 · v" + String(data.version || "{__version__}");
        stService.className = "val ok";

        var findings = Number(data.finding_count || 0);
        if (!data.report_loaded) {{
          stReport.textContent = "尚未运行";
          stReport.className = "val";
        }} else if (findings === 0) {{
          stReport.textContent = "全部通过 (0 偏差)";
          stReport.className = "val ok";
        }} else {{
          stReport.textContent = "发现 " + String(findings) + " 处偏差";
          stReport.className = "val err";
        }}

        var modeKey = String(data.last_run_mode || "");
        stMode.textContent = MODE_LABELS[modeKey] || "待命中";

        if (btnOpenReport) {{
          var canOpenHtml = (data.report_html_available !== undefined)
            ? Boolean(data.report_html_available)
            : Boolean(data.report_loaded);
          btnOpenReport.disabled = !canOpenHtml;
        }}

        if (data.extension_connected) {{
          extPillText.textContent = "已连接 · AI 实时联动中";
          extPill.className = "pill ok";
          extPill.title = "已开启长轮询心跳，AI 与画布实时高亮定位已生效";
        }} else if (data.eda_seen || data.report_loaded) {{
          extPillText.textContent = "已联通嘉立创 EDA";
          extPill.className = "pill ok";
          extPill.title = "已收到嘉立创 EDA 校验请求；如需 AI 自动定位画布，可按需开启「连接 AI 联动」";
        }} else {{
          extPillText.textContent = "引擎已就绪 · 待命";
          extPill.className = "pill ready";
          extPill.title = "引擎已在本机 127.0.0.1 就绪，可随时在嘉立创 EDA 中一键导出并校验";
        }}
      }} catch (_err) {{
        stService.textContent = "已断开";
        stService.className = "val err";
        extPillText.textContent = "引擎已断开";
        extPill.className = "pill err";
        extPill.title = "无法连接到本地校验引擎，请重新启动 jlc-verify-bridge.exe";
        if (btnOpenReport) btnOpenReport.disabled = true;
      }}
    }}

    refresh();
    setInterval(refresh, 3000);
  }})();
  </script>
</body>
</html>
"""
    return html.encode("utf-8")


class _BridgeHTTPHandler(BaseHTTPRequestHandler):
    """HTTP handler for the local report.html / MCP / .eext <-> EasyEDA Pro companion bridge."""

    server_version = f"jlc-verify-bridge/{__version__}"

    def __init__(
        self,
        *args: Any,
        bridge_state: dict[str, Any],
        **kwargs: Any,
    ) -> None:
        self.bridge_state = bridge_state
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_cors_headers(self) -> None:
        route = urllib.parse.urlparse(self.path).path
        allowed = _allowed_cors_origin(self.headers.get("Origin"), route=route)
        if allowed is not None:
            self.send_header("Access-Control-Allow-Origin", allowed)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, Accept, X-JLC-Fab-Verify, Mcp-Session-Id, MCP-Protocol-Version",
            )

    def _log_verbose(self, message: str) -> None:
        if self.bridge_state.get("verbose"):
            print(f"[jlc-verify-bridge] {message}", file=sys.stderr, flush=True)

    def _read_exact_body(self, length: int) -> bytes:
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            part = self.rfile.read(remaining)
            if not part:
                raise ValueError(
                    f"Unexpected EOF while reading request body ({length - remaining}/{length} bytes received)."
                )
            chunks.append(part)
            remaining -= len(part)
        return b"".join(chunks)

    def _read_chunked_body(self, *, max_bytes: int) -> bytes:
        buf = bytearray()
        while True:
            size_line = self.rfile.readline(65536)
            if not size_line:
                raise ValueError("Unexpected EOF while reading chunked request size.")
            size_token = size_line.split(b";", 1)[0].strip()
            try:
                chunk_size = int(size_token, 16)
            except ValueError as exc:
                raise ValueError(f"Invalid HTTP chunk size: {size_token!r}") from exc
            if chunk_size < 0:
                raise ValueError("Negative HTTP chunk size.")
            if chunk_size == 0:
                while True:
                    trailer = self.rfile.readline(65536)
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                break
            if len(buf) + chunk_size > max_bytes:
                raise OverflowError(f"Chunked request body exceeds {max_bytes} bytes.")
            buf.extend(self._read_exact_body(chunk_size))
            eol = self.rfile.readline(4)
            if eol not in (b"\r\n", b"\n"):
                raise ValueError("Malformed HTTP chunk terminator.")
        return bytes(buf)

    def _parse_multipart_json_payload(self, raw_ctype: str, raw: bytes) -> dict[str, Any]:
        header_bytes = f"Content-Type: {raw_ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
        msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(header_bytes + raw)
        if not msg.is_multipart():
            raise ValueError("Expected multipart/form-data payload.")
        for part in msg.iter_parts():
            if part.get_param("name", header="content-disposition") == "payload":
                payload_bytes = part.get_payload(decode=True)
                if payload_bytes is None:
                    content = part.get_content()
                    payload_bytes = content.encode("utf-8") if isinstance(content, str) else bytes(content)
                parsed = json.loads(payload_bytes.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("Multipart JSON 'payload' must be an object.")
                return parsed
        raise ValueError("Multipart body missing required 'payload' field.")

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        *,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Cache-Control", "no-store")
        for hk, hv in (extra_headers or {}).items():
            self.send_header(hk, hv)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, raw, content_type="application/json; charset=utf-8")

    def _handle_mcp_post(self) -> None:
        """Serve MCP Streamable HTTP (JSON-RPC 2.0) directly on loopback POST /mcp."""
        raw_ctype = self.headers.get("Content-Type", "")
        media_type = raw_ctype.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            self._send_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Content-Type must be application/json."},
                },
            )
            return

        raw_len_hdr = self.headers.get("Content-Length")
        raw_te_hdr = self.headers.get("Transfer-Encoding")
        is_chunked = "chunked" in str(raw_te_hdr or "").lower()
        try:
            if is_chunked:
                raw = self._read_chunked_body(max_bytes=MAX_REQUEST_BODY_BYTES)
            else:
                length = int((raw_len_hdr or "0").strip())
                if length < 0 or length > MAX_REQUEST_BODY_BYTES:
                    self._send_json(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32600, "message": f"Request body exceeds {MAX_REQUEST_BODY_BYTES} bytes."},
                        },
                    )
                    return
                raw = self._read_exact_body(length) if length > 0 else b""
        except OverflowError as exc:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": str(exc)}},
            )
            return
        except ValueError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}},
            )
            return

        if not raw.strip():
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Empty JSON-RPC body."}},
            )
            return

        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
            )
            return

        from .mcp_server import handle_jsonrpc_message

        host_addr, bound_port = self.server.server_address[:2]
        self_url = f"http://{host_addr}:{bound_port}"
        proto_hdr = {"MCP-Protocol-Version": "2025-03-26"}

        if isinstance(parsed, list):
            if not parsed:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Empty JSON-RPC batch."}},
                )
                return
            responses: list[dict[str, Any]] = []
            for item in parsed:
                resp = handle_jsonrpc_message(item, bridge_url_override=self_url)
                if resp is not None:
                    responses.append(resp)
            if not responses:
                self._send_bytes(
                    HTTPStatus.ACCEPTED,
                    b"",
                    content_type="application/json; charset=utf-8",
                    extra_headers=proto_hdr,
                )
                return
            body_bytes = json.dumps(responses, ensure_ascii=False).encode("utf-8")
            self._send_bytes(
                HTTPStatus.OK,
                body_bytes,
                content_type="application/json; charset=utf-8",
                extra_headers=proto_hdr,
            )
            return

        if not isinstance(parsed, dict):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid JSON-RPC payload."}},
            )
            return

        resp = handle_jsonrpc_message(parsed, bridge_url_override=self_url)
        if resp is None:
            self._send_bytes(
                HTTPStatus.ACCEPTED,
                b"",
                content_type="application/json; charset=utf-8",
                extra_headers=proto_hdr,
            )
            return
        body_bytes = json.dumps(resp, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            HTTPStatus.OK,
            body_bytes,
            content_type="application/json; charset=utf-8",
            extra_headers=proto_hdr,
        )

    def _read_json_body(
        self,
        *,
        max_bytes: int = MAX_REQUEST_BODY_BYTES,
        allow_empty: bool = False,
        allow_multipart: bool = False,
    ) -> dict[str, Any] | None:
        raw_ctype = self.headers.get("Content-Type", "")
        media_type = raw_ctype.split(";", 1)[0].strip().lower()
        has_custom_hdr = self.headers.get("X-JLC-Fab-Verify") == "1"
        is_json = media_type == "application/json"
        is_multipart = allow_multipart and media_type == "multipart/form-data" and has_custom_hdr
        if not (is_json or is_multipart):
            self._send_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                {"ok": False, "error": "Content-Type must be application/json."},
            )
            return None

        raw_len_hdr = self.headers.get("Content-Length")
        raw_te_hdr = self.headers.get("Transfer-Encoding")
        is_chunked = "chunked" in str(raw_te_hdr or "").lower()
        try:
            if is_chunked:
                raw = self._read_chunked_body(max_bytes=max_bytes)
            else:
                raw_len = (raw_len_hdr or "0").strip()
                try:
                    length = int(raw_len)
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid Content-Length header."})
                    return None
                if length < 0 or length > max_bytes:
                    self._send_json(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                        {"ok": False, "error": f"Request body exceeds {max_bytes} bytes."},
                    )
                    return None
                raw = self._read_exact_body(length) if length > 0 else b""
        except OverflowError as exc:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": str(exc)})
            return None
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return None

        if len(raw) == 0:
            if allow_empty:
                return {}
            self._log_verbose(
                f"POST {urllib.parse.urlparse(self.path).path} -> 400 EMPTY_REQUEST_BODY "
                f"(ctype={media_type!r}, clen={raw_len_hdr!r}, te={raw_te_hdr!r})"
            )
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {
                    "ok": False,
                    "code": "EMPTY_REQUEST_BODY",
                    "error": (
                        f"Empty request body received (0 bytes). content_type={media_type!r}, "
                        f"content_length={raw_len_hdr!r}, transfer_encoding={raw_te_hdr!r}."
                    ),
                    "debug": {
                        "raw_bytes": 0,
                        "content_type": media_type,
                        "content_length": raw_len_hdr,
                        "transfer_encoding": raw_te_hdr,
                    },
                },
            )
            return None

        try:
            if is_multipart:
                return self._parse_multipart_json_payload(raw_ctype, raw)
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid JSON body: {exc}"})
            return None
        if not isinstance(parsed, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "JSON body must be an object."})
            return None
        return parsed

    def _check_loopback_host(self) -> bool:
        raw_host = self.headers.get("Host")
        if not raw_host:
            return True
        host = raw_host.strip().lower()
        if host.startswith("["):
            hostname = host.split("]", 1)[0].lstrip("[")
        else:
            hostname = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        if hostname in {"127.0.0.1", "localhost", "::1"}:
            return True
        self._send_json(
            HTTPStatus.FORBIDDEN,
            {"ok": False, "error": f"Forbidden Host header {raw_host!r}: loopback only."},
        )
        return False

    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._check_loopback_host():
            return
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._check_loopback_host():
            return
        self._send_bytes(
            HTTPStatus.METHOD_NOT_ALLOWED,
            json.dumps({"ok": False, "error": "Method Not Allowed"}).encode("utf-8"),
            content_type="application/json; charset=utf-8",
            extra_headers={"Allow": "POST, OPTIONS"},
        )

    def do_GET(self) -> None:  # noqa: N802
        if not self._check_loopback_host():
            return
        parsed_url = urllib.parse.urlparse(self.path)
        route = parsed_url.path
        origin = self.headers.get("Origin")
        if (
            origin is not None
            and (
                route in {"/report/findings", "/events", "/report.html", "/report", "/badge", "/autostart"}
                or route.startswith("/report/crops/")
            )
            and _allowed_cors_origin(origin, route=route) is None
        ):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": f"Forbidden Origin {origin!r} for bridge endpoint '{route}'."},
            )
            return
        if self.headers.get("X-JLC-Fab-Verify") == "1":
            _mark_eda_seen(self.bridge_state, refresh_poll=(route != "/health"))
        client: EasyEDABridgeClient = self.bridge_state["client"]
        with self.bridge_state["cond"]:
            payload: dict[str, Any] | None = self.bridge_state.get("payload")
            rep_dir_str: str | None = self.bridge_state.get("report_dir")
            rep_dirs_by_rev: dict[int, str] = dict(self.bridge_state.get("report_dirs_by_rev") or {})

        if route in {"/", "/index.html"}:
            self._send_bytes(
                HTTPStatus.OK,
                _render_bridge_status_html(),
                content_type="text/html; charset=utf-8",
            )
            return

        if route in {"/report.html", "/report"}:
            qs = urllib.parse.parse_qs(parsed_url.query)
            target_dir_str = rep_dir_str
            raw_rev_vals = qs.get("v")
            if raw_rev_vals:
                try:
                    req_rev = int(str(raw_rev_vals[0]).strip())
                except ValueError:
                    req_rev = None
                if req_rev is not None:
                    target_dir_str = rep_dirs_by_rev.get(req_rev)
            if not target_dir_str:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "No report directory loaded."})
                return
            report_html_path = (Path(target_dir_str) / "report.html").resolve()
            if report_html_path.parent != Path(target_dir_str).resolve() or not report_html_path.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "report.html not found in loaded report directory."})
                return
            try:
                html_bytes = report_html_path.read_bytes()
            except OSError:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unable to read report.html."})
                return
            self._send_bytes(HTTPStatus.OK, html_bytes, content_type="text/html; charset=utf-8")
            return

        if route == "/mcp":
            self._send_bytes(
                HTTPStatus.METHOD_NOT_ALLOWED,
                json.dumps(
                    {
                        "ok": False,
                        "error": "Use POST /mcp with JSON-RPC 2.0 payload (MCP Streamable HTTP).",
                    },
                    ensure_ascii=False,
                ).encode("utf-8"),
                content_type="application/json; charset=utf-8",
                extra_headers={"Allow": "POST, OPTIONS"},
            )
            return

        if route == "/health":
            qs = urllib.parse.parse_qs(parsed_url.query)
            probe_gw = str((qs.get("probe_gateway") or ["1"])[0]).strip().lower() not in {"0", "false", "no"}
            with self.bridge_state["cond"]:
                ext_connected = _is_extension_connected(self.bridge_state)
                eda_seen = float(self.bridge_state.get("last_eda_request_ts") or 0.0) > 0.0
                event_seq = int(self.bridge_state.get("event_seq") or 0)
                report_rev = int(self.bridge_state.get("report_rev") or 0)
                instance_id = str(self.bridge_state.get("bridge_instance_id") or "")
                last_mode = self.bridge_state.get("last_run_mode")
                loaded = self.bridge_state.get("payload")
                rep_dir = self.bridge_state.get("report_dir")
            report_html_available = bool(rep_dir and (Path(rep_dir) / "report.html").is_file())
            host_addr, bound_port = self.server.server_address[:2]
            gateway_info = (
                client.discover_gateway()
                if probe_gw
                else {"connected": False, "gateway_url": client.gateway_url, "skipped": True}
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "service": "jlc-verify-bridge",
                    "version": __version__,
                    "bridge_instance_id": instance_id,
                    "mcp_url": f"http://{host_addr}:{bound_port}/mcp",
                    "report_loaded": loaded is not None,
                    "report_html_available": report_html_available,
                    "report_dir": rep_dir,
                    "report_rev": report_rev,
                    "finding_count": len(loaded["findings"]) if loaded else 0,
                    "extension_connected": ext_connected,
                    "eda_seen": eda_seen,
                    "event_seq": event_seq,
                    "last_run_mode": last_mode,
                    "enig_badge": badge_health_summary(self.bridge_state.get("badge_path")),
                    "gateway": gateway_info,
                },
            )
            return

        if route == "/badge":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "badge": load_badge_state(self.bridge_state.get("badge_path")),
                },
            )
            return

        if route == "/autostart":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "autostart": get_autostart_status(),
                },
            )
            return

        if route == "/report/findings":
            if payload is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "No report directory loaded."})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        if route.startswith("/report/crops/"):
            crop_name = urllib.parse.unquote(route[len("/report/crops/"):])
            if not _SAFE_CROP_NAME_RE.match(crop_name):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid crop filename."})
                return
            qs = urllib.parse.parse_qs(parsed_url.query)
            target_dir_str = rep_dir_str
            raw_rev_vals = qs.get("v")
            if raw_rev_vals:
                try:
                    req_rev = int(str(raw_rev_vals[0]).strip())
                except ValueError:
                    req_rev = None
                if req_rev is not None:
                    if req_rev in rep_dirs_by_rev:
                        target_dir_str = rep_dirs_by_rev[req_rev]
                    else:
                        target_dir_str = None
            if not target_dir_str:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "No report directory loaded."})
                return
            crops_dir = (Path(target_dir_str) / "crops").resolve()
            target = (crops_dir / crop_name).resolve()
            if target.parent != crops_dir or not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Crop '{crop_name}' not found."})
                return
            try:
                crop_bytes = target.read_bytes()
            except OSError:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Crop '{crop_name}' not found."})
                return
            self._send_bytes(
                HTTPStatus.OK,
                crop_bytes,
                content_type="image/png",
                extra_headers={"Cross-Origin-Resource-Policy": "cross-origin"},
            )
            return

        if route == "/events":
            qs = urllib.parse.parse_qs(parsed_url.query)
            try:
                since = int((qs.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            try:
                wait_sec = max(0.0, min(15.0, float((qs.get("wait") or ["0"])[0])))
            except ValueError:
                wait_sec = 0.0
            client_tag = str((qs.get("client") or [""])[0]).strip().lower()

            cond: threading.Condition = self.bridge_state["cond"]
            deadline = time.monotonic() + wait_sec
            with cond:
                if client_tag == "eext":
                    now_ts = time.monotonic()
                    self.bridge_state["last_extension_poll_ts"] = now_ts
                    self.bridge_state["last_eda_request_ts"] = now_ts
                cur_seq = int(self.bridge_state.get("event_seq") or 0)
                if since > cur_seq:
                    matching = list(self.bridge_state["events"])
                else:
                    while not self.bridge_state.get("stopping"):
                        matching = [ev for ev in self.bridge_state["events"] if int(ev["seq"]) > since]
                        if matching:
                            break
                        rem = deadline - time.monotonic()
                        if rem <= 0.0:
                            break
                        cond.wait(timeout=rem)
                    if client_tag == "eext" and not self.bridge_state.get("stopping"):
                        self.bridge_state["last_extension_poll_ts"] = time.monotonic()
                    matching = [ev for ev in self.bridge_state["events"] if int(ev["seq"]) > since]
                    cur_seq = int(self.bridge_state.get("event_seq") or 0)
                instance_id = str(self.bridge_state.get("bridge_instance_id") or "")

            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "bridge_instance_id": instance_id,
                    "seq": cur_seq,
                    "events": matching,
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {route}"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._check_loopback_host():
            return
        route = urllib.parse.urlparse(self.path).path
        origin = self.headers.get("Origin")
        if origin is not None and _allowed_cors_origin(origin, route=route) is None:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": f"Forbidden Origin {origin!r} for bridge endpoint '{route}'."},
            )
            return
        if route == "/mcp":
            self._handle_mcp_post()
            return
        if self.headers.get("X-JLC-Fab-Verify") == "1" or route in {
            "/verify-live",
            "/verify",
            "/variants",
            "/events/ack",
        }:
            _mark_eda_seen(
                self.bridge_state,
                refresh_poll=(
                    self.headers.get("X-JLC-Fab-Verify") == "1"
                    or route in {"/verify-live", "/events/ack"}
                ),
            )
        client: EasyEDABridgeClient = self.bridge_state["client"]
        with self.bridge_state["cond"]:
            payload: dict[str, Any] | None = self.bridge_state.get("payload")
        max_bytes = MAX_LIVE_UPLOAD_BODY_BYTES if route == "/verify-live" else MAX_REQUEST_BODY_BYTES
        body = self._read_json_body(
            max_bytes=max_bytes,
            allow_empty=(route in {"/clear", "/open-report", "/remote/verify-live", "/remote/control"}),
            allow_multipart=True,
        )
        if body is None:
            return

        dry_run = bool(body.get("dry_run", False))
        if route == "/badge/forge":
            try:
                state, already_sealed = forge_badge(
                    body.get("github_username"),
                    badge_path=self.bridge_state.get("badge_path"),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            except BadgeAlreadySealedError as exc:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "ok": False,
                        "code": "ALREADY_SEALED",
                        "error": str(exc),
                        "badge": exc.existing_badge,
                    },
                )
                return
            except StarNotFoundError as exc:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "code": "STAR_NOT_FOUND", "error": str(exc)},
                )
                return
            except GitHubLookupError as exc:
                self._send_json(
                    exc.status_code,
                    {"ok": False, "code": "GITHUB_LOOKUP_ERROR", "error": str(exc)},
                )
                return
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "already_sealed": already_sealed, "badge": state},
            )
            return

        if route == "/badge/theme":
            if "enabled" not in body or not isinstance(body.get("enabled"), bool):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Field 'enabled' (boolean) is required."},
                )
                return
            try:
                state = set_badge_theme_enabled(
                    bool(body.get("enabled")),
                    badge_path=self.bridge_state.get("badge_path"),
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "badge": state})
            return

        if route == "/autostart":
            if "enabled" not in body or not isinstance(body.get("enabled"), bool):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Field 'enabled' (boolean) is required."},
                )
                return
            try:
                state = set_autostart_enabled(bool(body.get("enabled")))
            except (ValueError, RuntimeError, OSError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "autostart": state})
            return

        if route == "/open-report":
            with self.bridge_state["cond"]:
                rep_dir_str = self.bridge_state.get("report_dir")
                rep_rev = int(self.bridge_state.get("report_rev") or 0)
            if not rep_dir_str:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "No report.html available for current verification run."},
                )
                return
            report_html_path = (Path(rep_dir_str) / "report.html").resolve()
            if report_html_path.parent != Path(rep_dir_str).resolve() or not report_html_path.is_file():
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "No report.html available for current verification run."},
                )
                return
            host_addr, bound_port = self.server.server_address[:2]
            raw_view = str(body.get("view") or body.get("tab") or "overlay").strip().lower()
            query_parts: list[str] = []
            if rep_rev > 0:
                query_parts.append(f"v={rep_rev}")
            if raw_view == "ibom":
                query_parts.append("tab=ibom")
            qs_suffix = ("?" + "&".join(query_parts)) if query_parts else ""
            url = f"http://{host_addr}:{bound_port}/report.html{qs_suffix}"
            if dry_run:
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "url": url, "view": raw_view, "opened": False, "dry_run": True},
                )
                return
            opened = bool(webbrowser.open(url))
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "url": url, "view": raw_view, "opened": opened, "dry_run": False},
            )
            return

        if route == "/remote/verify-live":
            host_addr, bound_port = self.server.server_address[:2]
            base_url = f"http://{host_addr}:{bound_port}"
            variant = str(body.get("variant") or "default").strip() or "default"
            strict = bool(body.get("strict", False))
            overlay_format = str(body.get("overlay_format") or "png").strip().lower()
            if overlay_format not in {"none", "svg", "png", "both"}:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": f"Invalid overlay_format: {overlay_format}"},
                )
                return
            try:
                timeout_sec = max(5.0, min(120.0, float(body.get("timeout_sec", 45.0))))
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid 'timeout_sec' value."})
                return
            with self.bridge_state["cond"]:
                ext_connected = _is_extension_connected(self.bridge_state)
            if not ext_connected:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": False,
                        "code": "EXTENSION_OFFLINE",
                        "extension_connected": False,
                        "bridge_url": base_url,
                        "mcp_url": f"{base_url}/mcp",
                        "error": (
                            "EasyEDA Pro FabVerify extension is not connected to local bridge. "
                            "Open a PCB in EasyEDA Pro with FabVerify installed and 'Allow External Interaction' checked."
                        ),
                        "next_steps": [
                            "Open a PCB document in EasyEDA Pro.",
                            "Confirm FabVerify extension has 'Allow External Interaction' enabled (扩展管理器 → 已安装 → 配置).",
                            "Open the FabVerify panel once (it auto-connects silently) or click '开启 AI 实时联动'.",
                        ],
                    },
                )
                return

            ev_payload: dict[str, Any] = {
                "variant": variant,
                "strict": strict,
                "overlay_format": overlay_format,
                "auto_open_panel": bool(body.get("auto_open_panel", True)),
            }
            raw_proj = str(body.get("project_path") or "").strip()
            if raw_proj:
                ev_payload["project_path"] = raw_proj
            with self.bridge_state["cond"]:
                pre_rev = int(self.bridge_state.get("report_rev") or 0)
            seq = _publish_event(self.bridge_state, "verify_live", ev_payload)
            ack = _wait_for_ack(
                self.bridge_state,
                seq,
                timeout_sec=timeout_sec,
                max_timeout_sec=120.0,
            )
            if ack is None:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": False,
                        "code": "REMOTE_VERIFY_TIMEOUT",
                        "extension_connected": True,
                        "event_seq": seq,
                        "bridge_url": base_url,
                        "error": (
                            f"Timed out after {timeout_sec:.0f}s waiting for EasyEDA Pro to finish exporting "
                            "and verifying the active PCB. Ensure a PCB document tab is currently open in EasyEDA Pro."
                        ),
                    },
                )
                return
            if ack.get("ok") is False:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": False,
                        "code": "REMOTE_VERIFY_FAILED",
                        "extension_connected": True,
                        "event_seq": seq,
                        "bridge_url": base_url,
                        "error": str(ack.get("error") or "EasyEDA Pro live verification failed."),
                        "extension_ack": ack,
                    },
                )
                return
            with self.bridge_state["cond"]:
                cur_payload = self.bridge_state.get("payload")
                cur_agent = self.bridge_state.get("agent_report")
                cur_rep_dir = self.bridge_state.get("report_dir")
                cur_rev = int(self.bridge_state.get("report_rev") or 0)
            ack_rep_dir = ack.get("report_dir")
            stale_rev = (
                cur_rev <= pre_rev
                and "report_dir" in ack
                and (not ack_rep_dir or str(ack_rep_dir) != str(cur_rep_dir or ""))
            )
            if cur_payload is None or stale_rev:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": False,
                        "code": "REMOTE_VERIFY_STALE_REPORT",
                        "extension_connected": True,
                        "event_seq": seq,
                        "bridge_url": base_url,
                        "error": "Extension acknowledged verify_live without publishing a newer report to the bridge.",
                        "extension_ack": ack,
                    },
                )
                return
            rep_html_avail = bool(cur_rep_dir and (Path(cur_rep_dir) / "report.html").is_file())
            rep_html_url = (
                f"{base_url}/report.html" + (f"?v={cur_rev}" if cur_rev > 0 else "")
                if rep_html_avail
                else None
            )
            bs = cur_payload.get("board_summary") if isinstance(cur_payload, dict) else None
            counts = (
                cur_agent.get("counts")
                if isinstance(cur_agent, dict) and isinstance(cur_agent.get("counts"), dict)
                else (cur_payload.get("counts") if isinstance(cur_payload, dict) else ack.get("counts"))
            )
            verdict = (
                str(cur_agent.get("verdict"))
                if isinstance(cur_agent, dict) and cur_agent.get("verdict")
                else ("PASS" if str((cur_payload or {}).get("status") or ack.get("status") or "").lower() == "pass" else "FAIL")
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "readOnly": True,
                    "event_seq": seq,
                    "extension_connected": True,
                    "verdict": verdict,
                    "status": "pass" if verdict == "PASS" else "fail",
                    "counts": counts or {"fatal": 0, "error": 0, "warn": 0, "total": 0},
                    "finding_count": len((cur_payload or {}).get("findings") or []),
                    "zh_summary": (cur_payload or {}).get("zh_summary") or ack.get("zh_summary") or "",
                    "report_dir": cur_rep_dir,
                    "out_dir": cur_rep_dir,
                    "report_rev": cur_rev,
                    "report_html_available": rep_html_avail,
                    "report_html_url": rep_html_url,
                    "ibom_url": (f"{rep_html_url}&tab=ibom" if rep_html_url and "?" in rep_html_url else (f"{rep_html_url}?tab=ibom" if rep_html_url else None)),
                    "root_cause_groups": list((cur_agent or {}).get("root_cause_groups") or []),
                    "board_summary": bs,
                    "cost_tips": (bs.get("cost_tips") if isinstance(bs, dict) else None),
                    "extension_ack": ack,
                },
            )
            return

        if route == "/remote/control":
            host_addr, bound_port = self.server.server_address[:2]
            base_url = f"http://{host_addr}:{bound_port}"
            action = str(body.get("action") or "status").strip().lower()
            if action not in {"status", "highlight", "open_panel", "open_report", "clear"}:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": f"Unsupported remote control action: {action!r}"},
                )
                return
            with self.bridge_state["cond"]:
                ext_connected = _is_extension_connected(self.bridge_state)
                eda_seen = float(self.bridge_state.get("last_eda_request_ts") or 0.0) > 0.0
                cur_payload = self.bridge_state.get("payload")
                cur_rep_dir = self.bridge_state.get("report_dir")
                cur_rev = int(self.bridge_state.get("report_rev") or 0)
                last_mode = self.bridge_state.get("last_run_mode")
            rep_html_avail = bool(cur_rep_dir and (Path(cur_rep_dir) / "report.html").is_file())
            rep_html_url = (
                f"{base_url}/report.html" + (f"?v={cur_rev}" if cur_rev > 0 else "")
                if rep_html_avail
                else None
            )

            if action == "status":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "readOnly": True,
                        "action": "status",
                        "service": "jlc-verify-bridge",
                        "version": __version__,
                        "bridge_url": base_url,
                        "mcp_url": f"{base_url}/mcp",
                        "extension_connected": ext_connected,
                        "eda_seen": eda_seen,
                        "last_run_mode": last_mode,
                        "report_loaded": cur_payload is not None,
                        "report_dir": cur_rep_dir,
                        "report_rev": cur_rev,
                        "report_html_available": rep_html_avail,
                        "report_html_url": rep_html_url,
                        "finding_count": len(cur_payload["findings"]) if isinstance(cur_payload, dict) else 0,
                        "counts": (cur_payload.get("counts") if isinstance(cur_payload, dict) else None),
                        "zh_summary": (cur_payload.get("zh_summary") if isinstance(cur_payload, dict) else ""),
                        "board_summary": (cur_payload.get("board_summary") if isinstance(cur_payload, dict) else None),
                    },
                )
                return

            if action == "open_report":
                view = str(body.get("view") or "overlay").strip().lower()
                if view not in {"overlay", "ibom"}:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid view: {view!r}"})
                    return
                if not rep_html_avail or not rep_html_url:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": False,
                            "action": "open_report",
                            "code": "NO_REPORT_HTML",
                            "error": "No report.html available yet. Run verify_open_pcb_in_easyeda or verify_fab_package first.",
                        },
                    )
                    return
                target_url = (
                    (f"{rep_html_url}&tab=ibom" if "?" in rep_html_url else f"{rep_html_url}?tab=ibom")
                    if view == "ibom"
                    else rep_html_url
                )
                opened = False if dry_run else bool(webbrowser.open(target_url))
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "readOnly": True,
                        "action": "open_report",
                        "view": view,
                        "url": target_url,
                        "opened": opened,
                        "dry_run": dry_run,
                    },
                )
                return

            if action == "clear":
                if not dry_run and ext_connected:
                    seq = _publish_event(self.bridge_state, "clear", {})
                    ack = _wait_for_ack(self.bridge_state, seq, timeout_sec=2.0)
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "readOnly": True,
                            "action": "clear",
                            "dispatch_channel": "eext_bridge",
                            "bridge_dispatched": True,
                            "event_seq": seq,
                            "extension_ack": ack,
                        },
                    )
                    return
                clr_res = client.clear_highlights(dry_run=dry_run)
                clr_res["action"] = "clear"
                clr_res["readOnly"] = True
                self._send_json(HTTPStatus.OK, clr_res)
                return

            if action == "open_panel":
                if not ext_connected:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": False,
                            "action": "open_panel",
                            "code": "EXTENSION_OFFLINE",
                            "extension_connected": False,
                            "error": "EasyEDA Pro FabVerify extension is not connected.",
                        },
                    )
                    return
                seq = _publish_event(self.bridge_state, "open_panel", {})
                ack = _wait_for_ack(self.bridge_state, seq, timeout_sec=2.5)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "readOnly": True,
                        "action": "open_panel",
                        "dispatch_channel": "eext_bridge",
                        "bridge_dispatched": True,
                        "event_seq": seq,
                        "extension_ack": ack,
                    },
                )
                return

            # action == "highlight"
            raw_des = body.get("designators")
            raw_nets = body.get("net_names")
            designators = [str(d).strip() for d in raw_des if str(d).strip()] if isinstance(raw_des, list) else []
            net_names = [str(n).strip() for n in raw_nets if str(n).strip()] if isinstance(raw_nets, list) else []
            has_x = body.get("x_mm") is not None
            has_y = body.get("y_mm") is not None
            if has_x != has_y:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Provide both 'x_mm' and 'y_mm' together, or omit both."},
                )
                return
            has_coords = has_x and has_y
            if not designators and not net_names and not has_coords:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {
                        "ok": False,
                        "error": "highlight requires at least one of 'designators', 'net_names', or ('x_mm', 'y_mm').",
                    },
                )
                return
            label = str(body.get("label") or "").strip()
            synth_finding: dict[str, Any] = {
                "finding_id": "AI-HL",
                "check_type": label or "ai_highlight",
                "severity": "error",
                "designators": designators,
                "net_names": net_names,
                "pcb_primitive_ids": [],
            }
            geom: dict[str, Any] | None = None
            if has_coords:
                try:
                    x_mm = float(body["x_mm"])
                    y_mm = float(body["y_mm"])
                except (TypeError, ValueError):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "x_mm and y_mm must be numbers."})
                    return
                synth_finding["location_mm"] = {
                    "x": x_mm,
                    "y": y_mm,
                    "bbox_mm": [x_mm - 0.8, y_mm - 0.8, x_mm + 0.8, y_mm + 0.8],
                }
                geom = finding_to_mil_geometry(synth_finding)
                synth_finding["mil_geometry"] = geom

            hl_payload = {
                "designators": designators,
                "net_names": net_names,
                "has_coords": has_coords,
                "label": label,
                "mil_geometry": geom,
            }
            if not dry_run and ext_connected:
                seq = _publish_event(self.bridge_state, "highlight", hl_payload)
                ack = _wait_for_ack(self.bridge_state, seq, timeout_sec=3.0)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "readOnly": True,
                        "action": "highlight",
                        "dispatch_channel": "eext_bridge",
                        "bridge_dispatched": True,
                        "event_seq": seq,
                        "designators": designators,
                        "net_names": net_names,
                        "mil_geometry": geom,
                        "extension_ack": ack,
                    },
                )
                return

            fallback_script = build_locate_script(synth_finding, zoom=has_coords) if has_coords else None
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": bool(dry_run),
                    "readOnly": True,
                    "action": "highlight",
                    "dry_run": dry_run,
                    "code": None if dry_run else "EXTENSION_OFFLINE",
                    "extension_connected": ext_connected,
                    "designators": designators,
                    "net_names": net_names,
                    "mil_geometry": geom,
                    "locate_script": fallback_script,
                    "error": None if dry_run else "EasyEDA Pro FabVerify extension is not connected.",
                },
            )
            return
        if route == "/clear":
            try:
                ack_timeout = float(body.get("ack_timeout", 1.5))
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid 'ack_timeout' value."})
                return
            with self.bridge_state["cond"]:
                ext_connected = _is_extension_connected(self.bridge_state)
            if not dry_run and ext_connected:
                seq = _publish_event(self.bridge_state, "clear", {})
                ack = _wait_for_ack(self.bridge_state, seq, timeout_sec=ack_timeout)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "readOnly": True,
                        "clear_script": build_clear_script(),
                        "dry_run": False,
                        "dispatch_channel": "eext_bridge",
                        "bridge_dispatched": True,
                        "event_seq": seq,
                        "extension_ack": ack,
                        "gateway_executed": False,
                    },
                )
                return
            res = client.clear_highlights(dry_run=dry_run)
            self._send_json(HTTPStatus.OK, res)
            return

        if route == "/locate":
            try:
                ack_timeout = float(body.get("ack_timeout", 1.5))
            except (TypeError, ValueError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid 'ack_timeout' value."})
                return
            finding = body.get("finding")
            if not isinstance(finding, dict):
                fid = str(body.get("finding_id") or "").strip()
                if not fid:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "Provide either 'finding' object or 'finding_id'."},
                    )
                    return
                if payload is None:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"ok": False, "error": "No report loaded on companion server; pass full 'finding' object."},
                    )
                    return
                finding = _find_finding(payload, fid)
                if finding is None:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"ok": False, "error": f"Finding '{fid}' not found in loaded report."},
                    )
                    return
            zoom = bool(body.get("zoom", True))
            try:
                geom = finding.get("mil_geometry") or finding_to_mil_geometry(finding)
                locate_script = build_locate_script(finding, zoom=zoom)
            except (KeyError, TypeError, ValueError) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": f"Invalid finding payload for locate: {exc}"},
                )
                return
            with self.bridge_state["cond"]:
                ext_connected = _is_extension_connected(self.bridge_state)
            if not dry_run and ext_connected:
                seq = _publish_event(self.bridge_state, "locate", {"finding": finding, "zoom": zoom})
                ack = _wait_for_ack(self.bridge_state, seq, timeout_sec=ack_timeout)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "finding_id": finding.get("finding_id"),
                        "mil_geometry": geom,
                        "locate_script": locate_script,
                        "dry_run": False,
                        "dispatch_channel": "eext_bridge",
                        "bridge_dispatched": True,
                        "event_seq": seq,
                        "extension_ack": ack,
                        "gateway_executed": False,
                    },
                )
                return
            try:
                res = client.locate_finding(finding, zoom=zoom, dry_run=dry_run)
            except (KeyError, TypeError, ValueError) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": f"Invalid finding payload for locate: {exc}"},
                )
                return
            self._send_json(HTTPStatus.OK, res)
            return

        if route == "/events/ack":
            try:
                seq = int(body.get("seq") or 0)
            except (TypeError, ValueError):
                seq = 0
            if seq <= 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Provide positive integer 'seq'."})
                return
            result_obj = body.get("result") if isinstance(body.get("result"), dict) else {"ok": True}
            cond: threading.Condition = self.bridge_state["cond"]
            with cond:
                self.bridge_state["last_extension_poll_ts"] = time.monotonic()
                acks: dict[int, dict[str, Any]] = self.bridge_state["acks"]
                acks[seq] = result_obj
                if len(acks) > 128:
                    for old_key in sorted(acks.keys())[:-128]:
                        acks.pop(old_key, None)
                cond.notify_all()
            self._send_json(HTTPStatus.OK, {"ok": True, "seq": seq})
            return

        if route == "/variants":
            raw_proj = str(body.get("project_path") or "").strip()
            if not raw_proj:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "project_path is required."})
                return
            try:
                variants = list_project_variants(Path(raw_proj))
            except (TruthExtractionError, FileNotFoundError, ValueError, OSError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "project_path": str(Path(raw_proj).resolve()),
                    "variants": variants,
                },
            )
            return

        if route == "/verify":
            raw_proj = str(body.get("project_path") or "").strip()
            raw_pkg = str(body.get("package_path") or "").strip()
            if not raw_proj or not raw_pkg:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Both 'project_path' and 'package_path' are required."},
                )
                return
            proj_path = Path(raw_proj)
            pkg_path = Path(raw_pkg)
            if not proj_path.exists():
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Project path not found: {proj_path}"})
                return
            if not pkg_path.exists():
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Package path not found: {pkg_path}"})
                return
            variant = str(body.get("variant") or "default").strip() or "default"
            strict = bool(body.get("strict", False))
            overlay_format = str(body.get("overlay_format") or "png").strip().lower()
            if overlay_format not in {"none", "svg", "png", "both"}:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid overlay_format: {overlay_format}"})
                return
            try:
                exit_code, out_dir, enriched = _execute_bridge_verification(
                    self.bridge_state,
                    project_path=proj_path,
                    package_path=pkg_path,
                    variant=variant,
                    strict=strict,
                    overlay_format=overlay_format,
                    source_mode="verify",
                )
            except (
                ValueError,
                RuntimeError,
                TruthExtractionError,
                OutputPathConflictError,
                UnsafeArchiveError,
                zipfile.BadZipFile,
                OSError,
            ) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:
                self._log_verbose(f"POST /verify -> 500 {type(exc).__name__}: {exc}")
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {
                        "ok": False,
                        "error": f"Internal verification error ({type(exc).__name__}): {exc}",
                    },
                )
                return

            seq = _publish_event(
                self.bridge_state,
                "report_updated",
                {
                    "source_mode": "verify",
                    "status": enriched.get("status"),
                    "finding_count": len(enriched.get("findings") or []),
                },
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "exit_code": exit_code,
                    "event_seq": seq,
                    "report_dir": str(out_dir.resolve()),
                    "report": enriched,
                },
            )
            return

        if route == "/verify-live":
            variant = str(body.get("variant") or "default").strip() or "default"
            strict = bool(body.get("strict", False))
            overlay_format = str(body.get("overlay_format") or "png").strip().lower()
            if overlay_format not in {"none", "svg", "png", "both"}:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid overlay_format: {overlay_format}"})
                return

            td = tempfile.TemporaryDirectory(prefix="jlc_bridge_live_")
            try:
                live_root = Path(td.name)
                raw_proj = str(body.get("project_path") or "").strip()
                raw_epcb2 = body.get("epcb2_source")
                raw_proj_zip_b64 = body.get("project_zip_b64")
                raw_fp_sources = body.get("footprint_sources")
                fp_sources_clean: list[dict[str, str]] = []
                if isinstance(raw_fp_sources, list):
                    for item in raw_fp_sources[:5000]:
                        if not isinstance(item, dict):
                            continue
                        doc_src = item.get("documentSource")
                        if not isinstance(doc_src, str) or not doc_src.strip():
                            continue
                        fp_uuid_val = item.get("footprintUuid")
                        fp_sources_clean.append(
                            {
                                "footprintUuid": fp_uuid_val if isinstance(fp_uuid_val, str) else "",
                                "documentSource": doc_src,
                            }
                        )

                valid_epcb2 = isinstance(raw_epcb2, str) and "DOCHEAD" in raw_epcb2 and "||" in raw_epcb2
                if raw_proj:
                    truth_src_kind = "project_path"
                else:
                    src_parts: list[str] = []
                    if raw_proj_zip_b64:
                        src_parts.append("project_zip")
                    if fp_sources_clean:
                        src_parts.append("fp_sources")
                    if valid_epcb2:
                        src_parts.append("epcb2")
                    truth_src_kind = "+".join(src_parts) if src_parts else "none"

                bom_b64_val = body.get("bom_b64")
                cpl_b64_val = body.get("cpl_b64")
                self._log_verbose(
                    f"POST /verify-live variant={variant!r} truth={truth_src_kind} "
                    f"bom={body.get('bom_filename')!r}({len(bom_b64_val) if isinstance(bom_b64_val, str) else 0}c) "
                    f"cpl={body.get('cpl_filename')!r}({len(cpl_b64_val) if isinstance(cpl_b64_val, str) else 0}c)"
                )
                raw_client_diag = body.get("live_client_diag")
                if isinstance(raw_client_diag, dict):
                    try:
                        diag_snippet = json.dumps(raw_client_diag, ensure_ascii=False)[:500]
                        self._log_verbose(f"POST /verify-live client-diag={diag_snippet}")
                    except (TypeError, ValueError):
                        pass

                proj_path: Path | None = None
                live_diag: dict[str, Any] | None = None

                if raw_proj:
                    proj_path = Path(raw_proj)
                    if not proj_path.exists():
                        raise ValueError(f"Project path does not exist: {proj_path}")
                else:
                    proj_zip_bytes: bytes | None = None
                    if raw_proj_zip_b64:
                        proj_zip_bytes = _decode_base64_field(raw_proj_zip_b64, field_name="project_zip_b64")
                    proj_path, live_diag = _assemble_live_truth_project(
                        live_root,
                        epcb2_source=raw_epcb2 if isinstance(raw_epcb2, str) else None,
                        footprint_sources=fp_sources_clean,
                        project_zip_bytes=proj_zip_bytes,
                        log=self._log_verbose,
                    )
                    if variant != "default":
                        has_evar = (
                            bool(live_diag.get("has_evar_files"))
                            or (proj_path.is_dir() and bool(list(proj_path.rglob("*.evar"))))
                            or (proj_path.is_file() and bool(list(proj_path.parent.parent.rglob("*.evar"))))
                        )
                        if live_diag.get("mode") != "zip_complete" and not has_evar:
                            raise ValueError(
                                f"Non-default assembly variant '{variant}' requires a local .eprj3 'project_path' "
                                "(or 'project_zip_b64') containing .evar definitions; raw active PCB source "
                                "(.epcb2) does not contain .evar files."
                            )

                raw_pkg = str(body.get("package_path") or "").strip()
                if raw_pkg:
                    pkg_path = Path(raw_pkg)
                    if not pkg_path.exists():
                        raise ValueError(f"Package path does not exist: {pkg_path}")
                else:
                    gerber_bytes = _decode_base64_field(body.get("gerber_zip_b64"), field_name="gerber_zip_b64")
                    live_pkg_dir = live_root / "live_pkg"
                    live_pkg_dir.mkdir(parents=True, exist_ok=True)
                    (live_pkg_dir / "Gerber.zip").write_bytes(gerber_bytes)
                    if bom_b64_val:
                        bom_bytes = _decode_base64_field(bom_b64_val, field_name="bom_b64")
                        bom_name = _canonical_live_table_filename(
                            body.get("bom_filename"),
                            kind="bom",
                            default_name="BOM.xlsx",
                            raw_bytes=bom_bytes,
                        )
                        (live_pkg_dir / bom_name).write_bytes(bom_bytes)
                    if cpl_b64_val:
                        cpl_bytes = _decode_base64_field(cpl_b64_val, field_name="cpl_b64")
                        cpl_name = _canonical_live_table_filename(
                            body.get("cpl_filename"),
                            kind="cpl",
                            default_name="PickAndPlace.csv",
                            raw_bytes=cpl_bytes,
                        )
                        (live_pkg_dir / cpl_name).write_bytes(cpl_bytes)
                    pkg_path = live_pkg_dir

                exit_code, out_dir, enriched = _execute_bridge_verification(
                    self.bridge_state,
                    project_path=proj_path,
                    package_path=pkg_path,
                    variant=variant,
                    strict=strict,
                    overlay_format=overlay_format,
                    source_mode="verify_live",
                    temp_dir_handle=td,
                    live_truth_diagnostics=live_diag,
                )
            except (
                ValueError,
                RuntimeError,
                TruthExtractionError,
                UnsafeArchiveError,
                zipfile.BadZipFile,
                OutputPathConflictError,
                OSError,
            ) as exc:
                _safe_cleanup_tempdir(td)
                self._log_verbose(f"POST /verify-live -> 400 {exc}")
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            except Exception as exc:
                _safe_cleanup_tempdir(td)
                self._log_verbose(f"POST /verify-live -> 500 {type(exc).__name__}: {exc}")
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {
                        "ok": False,
                        "error": f"Internal live verification error ({type(exc).__name__}): {exc}",
                    },
                )
                return

            _mark_eda_seen(self.bridge_state, refresh_poll=True)
            seq = _publish_event(
                self.bridge_state,
                "report_updated",
                {
                    "source_mode": "verify_live",
                    "status": enriched.get("status"),
                    "finding_count": len(enriched.get("findings") or []),
                },
            )
            self._log_verbose(
                f"POST /verify-live -> 200 status={enriched.get('status')} findings={len(enriched.get('findings') or [])}"
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "exit_code": exit_code,
                    "event_seq": seq,
                    "report_dir": str(out_dir.resolve()),
                    "report": enriched,
                },
            )
            return

        if route == "/push-report":
            raw_dir = str(body.get("report_dir") or "").strip()
            raw_report = body.get("report")
            report_dir: Path | None = None
            agent_report: dict[str, Any] | None = None
            try:
                if raw_dir:
                    report_dir = Path(raw_dir)
                    loaded = load_findings_from_path(report_dir)
                    agent_report = _load_agent_report_if_present(report_dir)
                elif isinstance(raw_report, dict):
                    loaded = normalize_findings_payload(raw_report)
                    if raw_report.get("report_type") == "jlc_fab_verify_agent_report":
                        agent_report = raw_report
                else:
                    raise ValueError("Provide 'report_dir' or 'report' object.")
            except (FileNotFoundError, ValueError, json.JSONDecodeError, OSError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return

            enriched = _update_bridge_report(
                self.bridge_state,
                payload=loaded,
                agent_report=agent_report,
                report_dir=report_dir,
                source_mode="mcp_push",
            )
            findings = enriched.get("findings") or []
            seq = _publish_event(
                self.bridge_state,
                "report_updated",
                {
                    "source_mode": "mcp_push",
                    "status": enriched.get("status"),
                    "finding_count": len(findings),
                },
            )
            if bool(body.get("auto_locate_first", False)) and findings:
                seq = _publish_event(self.bridge_state, "locate", {"finding": findings[0], "zoom": True})
            with self.bridge_state["cond"]:
                ext_connected_push = _is_extension_connected(self.bridge_state)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "event_seq": seq,
                    "extension_connected": ext_connected_push,
                    "finding_count": len(findings),
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {route}"})


def create_bridge_server(
    *,
    report_path: Path | None = None,
    host: str = "127.0.0.1",
    port: int = DEFAULT_BRIDGE_PORT,
    gateway_url: str | None = None,
    verbose: bool = False,
    badge_path: Path | None = None,
) -> ThreadingHTTPServer:
    """Create a loopback-only companion HTTP server for report.html / MCP / .eext <-> EasyEDA Pro."""
    safe_host = _validate_loopback_host(host)
    report_dir: Path | None = None
    payload: dict[str, Any] | None = None
    agent_report: dict[str, Any] | None = None
    if report_path is not None:
        raw_p = Path(report_path)
        report_dir = raw_p.resolve() if raw_p.is_dir() else raw_p.resolve().parent
        agent_report = _load_agent_report_if_present(raw_p)
        payload = _attach_report_metadata(
            load_findings_from_path(raw_p),
            report_dir,
            agent_report,
            source_mode="static",
            report_rev=1,
        )
    client = EasyEDABridgeClient(gateway_url=gateway_url)
    lock = threading.Lock()
    bridge_state: dict[str, Any] = {
        "client": client,
        "bridge_instance_id": uuid.uuid4().hex[:12],
        "verbose": bool(verbose),
        "payload": payload,
        "agent_report": agent_report,
        "report_dir": str(report_dir) if report_dir is not None else None,
        "report_dirs_by_rev": ({1: str(report_dir)} if report_dir is not None else {}),
        "report_rev": 1 if payload is not None else 0,
        "last_run_mode": "static" if payload is not None else None,
        "lock": lock,
        "cond": threading.Condition(lock),
        "stopping": False,
        "event_seq": 0,
        "events": collections.deque(maxlen=64),
        "acks": {},
        "last_extension_poll_ts": 0.0,
        "last_eda_request_ts": 0.0,
        "badge_path": Path(badge_path) if badge_path is not None else None,
        "temp_dirs": [],
    }
    handler_cls = partial(_BridgeHTTPHandler, bridge_state=bridge_state)
    return _BridgeHTTPServer((safe_host, int(port)), handler_cls, bridge_state=bridge_state)


def ensure_extension_logo(logo_path: Path, *, overwrite: bool = False) -> Path:
    """Create a crisp 256x256 PNG extension icon if missing or overwrite=True."""
    if logo_path.is_file() and not overwrite:
        return logo_path
    logo_path.parent.mkdir(parents=True, exist_ok=True)
    scale = 4
    base = 128
    size = base * scale
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [4 * scale, 4 * scale, 123 * scale, 123 * scale],
        radius=26 * scale,
        fill=(11, 21, 40, 255),
        outline=(56, 189, 248, 220),
        width=3 * scale,
    )
    # Subtle PCB traces
    trace_color = (14, 116, 144, 180)
    draw.line([(16 * scale, 38 * scale), (34 * scale, 38 * scale), (42 * scale, 46 * scale)], fill=trace_color, width=3 * scale, joint="curve")
    draw.line([(112 * scale, 38 * scale), (94 * scale, 38 * scale), (86 * scale, 46 * scale)], fill=trace_color, width=3 * scale, joint="curve")
    draw.line([(16 * scale, 84 * scale), (32 * scale, 84 * scale), (42 * scale, 74 * scale)], fill=trace_color, width=3 * scale, joint="curve")
    draw.line([(112 * scale, 84 * scale), (96 * scale, 84 * scale), (86 * scale, 74 * scale)], fill=trace_color, width=3 * scale, joint="curve")
    # Shield polygon
    shield = [
        (64 * scale, 22 * scale),
        (98 * scale, 36 * scale),
        (94 * scale, 74 * scale),
        (64 * scale, 106 * scale),
        (34 * scale, 74 * scale),
        (30 * scale, 36 * scale),
    ]
    draw.polygon(shield, fill=(15, 35, 62, 255), outline=(56, 189, 248, 255), width=4 * scale)
    # Smooth joined checkmark polygon
    draw.line(
        [(47 * scale, 63 * scale), (59 * scale, 76 * scale), (82 * scale, 50 * scale)],
        fill=(16, 185, 129, 255),
        width=9 * scale,
        joint="curve",
    )
    resample = getattr(Image, "Resampling", Image).LANCZOS
    out_img = img.resize((256, 256), resample=resample)
    out_img.save(logo_path, format="PNG")
    return logo_path


def _extract_exported_js_names(js_source: str) -> set[str]:
    names: set[str] = set()
    for m in _JS_EXPORT_RE.finditer(js_source):
        tok = m.group(1) or m.group(2) or m.group(3)
        if tok:
            names.add(tok)
    return names


def _collect_menu_register_fns(menu_items: list[dict[str, Any]], out: list[str]) -> None:
    for item in menu_items:
        if not isinstance(item, dict):
            continue
        reg = item.get("registerFn")
        if isinstance(reg, str) and reg.strip():
            out.append(reg.strip())
        children = item.get("menuItems")
        if isinstance(children, list):
            _collect_menu_register_fns(children, out)


def _write_zip_entry(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
    zi = zipfile.ZipInfo(arcname, date_time=_FIXED_ZIP_TIME)
    zi.create_system = 3
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    zf.writestr(zi, data)


def _read_normalized_lf_bytes(file_path: Path) -> bytes:
    """Normalize CRLF/CR to LF so .eext archives are byte-identical across Windows and Linux."""
    raw = file_path.read_bytes()
    return raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def build_eext_package(extension_dir: Path, out_path: Path) -> Path:
    """Validate extension sources and package a deterministic EasyEDA Pro .eext archive."""
    ext_dir = Path(extension_dir).resolve()
    manifest_path = ext_dir / "extension.json"
    entry_src_path = ext_dir / "src" / "index.js"
    iframe_path = ext_dir / "iframe" / "index.html"
    logo_path = ext_dir / "images" / "logo.png"

    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing extension.json: {manifest_path}")
    if not entry_src_path.is_file():
        raise FileNotFoundError(f"Missing extension entry JS source: {entry_src_path}")
    if not iframe_path.is_file():
        raise FileNotFoundError(f"Missing iframe HTML UI: {iframe_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for req_key in ("name", "uuid", "displayName", "version", "entry", "headerMenus"):
        if not manifest.get(req_key):
            raise ValueError(f"extension.json missing required field: {req_key!r}")

    js_source = entry_src_path.read_text(encoding="utf-8")
    if "var edaEsbuildExportName" not in js_source:
        raise ValueError(
            "extension entry src/index.js must expose EasyEDA Pro IIFE global 'var edaEsbuildExportName'."
        )
    if "Object.defineProperty(exports" in js_source or re.search(r"(?m)^\s*exports\.", js_source):
        raise ValueError(
            "extension entry src/index.js must not use CommonJS 'exports' assignments."
        )
    exported_names = _extract_exported_js_names(js_source)
    header_menus = manifest.get("headerMenus") or {}
    register_fns: list[str] = []
    for ctx_items in header_menus.values():
        if isinstance(ctx_items, list):
            _collect_menu_register_fns(ctx_items, register_fns)

    missing_fns = sorted({fn for fn in register_fns if fn not in exported_names})
    if missing_fns:
        raise ValueError(
            f"extension.json headerMenus reference unexported functions in src/index.js: {missing_fns}"
        )

    ensure_extension_logo(logo_path)

    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_file, "w") as zf:
        _write_zip_entry(zf, "extension.json", _read_normalized_lf_bytes(manifest_path))
        _write_zip_entry(zf, "dist/index.js", _read_normalized_lf_bytes(entry_src_path))
        _write_zip_entry(zf, "iframe/index.html", _read_normalized_lf_bytes(iframe_path))
        _write_zip_entry(zf, "images/logo.png", logo_path.read_bytes())
        images_dir = ext_dir / "images"
        if images_dir.is_dir():
            for img_file in sorted(images_dir.iterdir()):
                if (
                    img_file.is_file()
                    and img_file.name != "logo.png"
                    and img_file.suffix.lower() in {".png", ".gif", ".jpg", ".jpeg", ".webp"}
                ):
                    _write_zip_entry(zf, f"images/{img_file.name}", img_file.read_bytes())
        for doc_name in ("README.md", "CHANGELOG.md", "LICENSE"):
            doc_path = ext_dir / doc_name
            if doc_path.is_file():
                _write_zip_entry(zf, doc_name, _read_normalized_lf_bytes(doc_path))
        locales_dir = ext_dir / "locales"
        if locales_dir.is_dir():
            for locale_file in sorted(locales_dir.glob("*.json")):
                if locale_file.is_file():
                    _write_zip_entry(zf, f"locales/{locale_file.name}", _read_normalized_lf_bytes(locale_file))
    return out_file


def build_parser() -> argparse.ArgumentParser:
    """Create CLI parser for jlc-verify-bridge."""
    parser = argparse.ArgumentParser(
        prog="jlc-verify-bridge",
        description="EasyEDA Pro API Gateway bridge and .eext packager for jlc-fab-verify.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"jlc-verify-bridge {__version__}",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Probe loopback EasyEDA Run API Gateway ports.")
    p_status.add_argument("--gateway-url", default=None, help="Explicit loopback gateway URL (e.g. http://127.0.0.1:49620).")

    p_loc = sub.add_parser("locate", help="Highlight & zoom to a finding inside EasyEDA Pro.")
    p_loc.add_argument("--report", type=Path, required=True, help="Report directory or verify_findings/agent_report JSON.")
    p_loc.add_argument("--finding-id", required=True, help="Finding ID to locate (e.g. F-0001).")
    p_loc.add_argument("--gateway-url", default=None, help="Explicit loopback gateway URL.")
    p_loc.add_argument("--dry-run", action="store_true", help="Emit JS payload without sending to gateway.")
    p_loc.add_argument("--no-zoom", action="store_true", help="Do not pan/zoom canvas.")

    p_clr = sub.add_parser("clear", help="Clear indicator markers and selection in EasyEDA Pro.")
    p_clr.add_argument("--gateway-url", default=None, help="Explicit loopback gateway URL.")
    p_clr.add_argument("--dry-run", action="store_true", help="Emit clear JS payload without sending.")

    p_srv = sub.add_parser("serve", help="Run loopback companion HTTP server for report.html <-> EasyEDA Pro.")
    p_srv.add_argument("--report", type=Path, default=None, help="Optional report directory or JSON file.")
    p_srv.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1).")
    p_srv.add_argument("--port", type=int, default=DEFAULT_BRIDGE_PORT, help=f"Loopback port (default: {DEFAULT_BRIDGE_PORT}).")
    p_srv.add_argument("--gateway-url", default=None, help="Explicit loopback EasyEDA Run API Gateway URL.")
    tray_group = p_srv.add_mutually_exclusive_group()
    tray_group.add_argument(
        "--tray",
        dest="tray",
        action="store_true",
        default=None,
        help="Run silently in the Windows system tray (default when double-clicking standalone .exe).",
    )
    tray_group.add_argument(
        "--no-tray",
        dest="tray",
        action="store_false",
        help="Disable Windows system tray mode and stay attached to console.",
    )
    p_srv.add_argument(
        "--silent",
        action="store_true",
        default=False,
        help="Start silently in Windows system tray without popping up the desktop status window.",
    )

    p_ext = sub.add_parser("build-eext", help="Build deterministic EasyEDA Pro .eext extension archive.")
    p_ext.add_argument(
        "--ext-dir",
        type=Path,
        default=Path("extensions/easyeda-pro"),
        help="Path to extension source directory.",
    )
    p_ext.add_argument(
        "--out",
        type=Path,
        default=Path("extensions/easyeda-pro/jlc-fab-verify-inspector.eext"),
        help="Destination .eext file path.",
    )
    return parser


def is_bridge_health_payload(data: Any) -> bool:
    """Return True if data matches the jlc-verify-bridge /health response contract."""
    return (
        isinstance(data, dict)
        and data.get("ok") is True
        and data.get("service") == "jlc-verify-bridge"
    )


def probe_bridge_health(url: str, *, timeout: float = 0.25) -> dict[str, Any] | None:
    """Probe a loopback URL's /health endpoint and return payload iff it is jlc-verify-bridge."""
    try:
        safe_url = _validate_loopback_url(url)
    except ValueError:
        return None
    try:
        with urllib.request.urlopen(f"{safe_url}/health?probe_gateway=0", timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw.strip() else None
            return parsed if is_bridge_health_payload(parsed) else None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
        return None


def discover_running_bridge_url(
    *,
    host: str = "127.0.0.1",
    ports: Sequence[int] = BRIDGE_CANDIDATE_PORTS,
    timeout: float = 0.2,
) -> str | None:
    """Discover a running jlc-verify-bridge instance across candidate loopback ports."""
    safe_host = _validate_loopback_host(host)
    unique_ports: list[int] = []
    seen: set[int] = set()
    for p in ports:
        pi = int(p)
        if pi not in seen:
            seen.add(pi)
            unique_ports.append(pi)
    if not unique_ports:
        return None

    first_url = f"http://{safe_host}:{unique_ports[0]}"
    if probe_bridge_health(first_url, timeout=timeout) is not None:
        return first_url

    rest = unique_ports[1:]
    if not rest:
        return None

    urls = [f"http://{safe_host}:{p}" for p in rest]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(urls))) as ex:
        results = list(ex.map(lambda u: probe_bridge_health(u, timeout=timeout), urls))
    for u, health in zip(urls, results):
        if health is not None:
            return u
    return None


def bind_bridge_server_with_fallback(
    *,
    report_path: Path | None = None,
    host: str = "127.0.0.1",
    port: int = DEFAULT_BRIDGE_PORT,
    candidate_ports: Sequence[int] | None = None,
    gateway_url: str | None = None,
    verbose: bool = False,
    badge_path: Path | None = None,
    server_factory: Callable[..., ThreadingHTTPServer] | None = None,
    probe_fn: Callable[[str], dict[str, Any] | None] | None = None,
) -> tuple[ThreadingHTTPServer | None, dict[str, Any]]:
    """Bind companion bridge server, auto-falling back past reserved/occupied default ports."""
    safe_host = _validate_loopback_host(host)
    req_port = int(port)
    if candidate_ports is not None:
        ports_to_try = tuple(int(p) for p in candidate_ports)
    elif req_port == DEFAULT_BRIDGE_PORT:
        ports_to_try = BRIDGE_CANDIDATE_PORTS
    else:
        ports_to_try = (req_port,)

    factory = server_factory or create_bridge_server
    prober = probe_fn or (lambda u: probe_bridge_health(u, timeout=0.4))
    attempted: list[dict[str, Any]] = []
    last_exc: OSError | None = None

    for cand_port in ports_to_try:
        try:
            srv = factory(
                report_path=report_path,
                host=safe_host,
                port=cand_port,
                gateway_url=gateway_url,
                verbose=verbose,
                badge_path=badge_path,
            )
            bound_port = int(srv.server_address[1])
            return srv, {
                "status": "bound",
                "port": bound_port,
                "requested_port": req_port,
                "fallback_used": int(cand_port) != req_port,
                "attempted_ports": attempted,
            }
        except OSError as exc:
            winerr = getattr(exc, "winerror", None)
            if exc.errno == errno.EADDRINUSE or winerr in {10048, 10013}:
                last_exc = exc
                attempted.append({"port": int(cand_port), "errno": exc.errno, "winerror": winerr})
                cand_url = f"http://{safe_host}:{cand_port}"
                probe_data = prober(cand_url)
                if is_bridge_health_payload(probe_data):
                    return None, {
                        "status": "existing_bridge",
                        "url": f"{cand_url}/",
                        "port": int(cand_port),
                        "attempted_ports": attempted,
                    }
                continue
            raise

    return None, {
        "status": "exhausted",
        "attempted_ports": attempted,
        "last_error": last_exc,
    }


def _resolve_cli_argv(argv: list[str] | None) -> list[str]:
    """Default empty invocation (e.g. double-clicking standalone .exe) to local companion serve."""
    raw = list(sys.argv[1:]) if argv is None else list(argv)
    if not raw:
        return ["serve", "--host", "127.0.0.1", "--port", str(DEFAULT_BRIDGE_PORT)]
    if raw[0] in {"--tray", "--no-tray", "--silent"}:
        return ["serve", "--host", "127.0.0.1", "--port", str(DEFAULT_BRIDGE_PORT), *raw]
    return raw


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for jlc-verify-bridge."""
    invoked_empty = (len(sys.argv) <= 1) if argv is None else (len(argv) == 0)
    parser = build_parser()
    args = parser.parse_args(_resolve_cli_argv(argv))

    try:
        if args.command == "status":
            client = EasyEDABridgeClient(gateway_url=args.gateway_url)
            print(json.dumps(client.discover_gateway(), indent=2, ensure_ascii=False))
            return 0

        if args.command == "locate":
            payload = load_findings_from_path(args.report)
            finding = _find_finding(payload, args.finding_id)
            if finding is None:
                print(
                    json.dumps({"ok": False, "error": f"Finding '{args.finding_id}' not found."}, ensure_ascii=False),
                    file=sys.stderr,
                )
                return 2
            client = EasyEDABridgeClient(gateway_url=args.gateway_url)
            res = client.locate_finding(finding, zoom=not args.no_zoom, dry_run=args.dry_run)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0

        if args.command == "clear":
            client = EasyEDABridgeClient(gateway_url=args.gateway_url)
            res = client.clear_highlights(dry_run=args.dry_run)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0

        if args.command == "serve":
            use_tray = should_enable_tray(
                invoked_empty_argv=invoked_empty,
                tray_flag=getattr(args, "tray", None),
            )
            srv, bind_info = bind_bridge_server_with_fallback(
                report_path=args.report,
                host=args.host,
                port=args.port,
                gateway_url=args.gateway_url,
                verbose=not use_tray,
            )
            if srv is None:
                if bind_info.get("status") == "existing_bridge":
                    running_url = str(bind_info["url"])
                    if use_tray:
                        opened = open_desktop_window(running_url)
                        if not opened:
                            show_info_messagebox(
                                "FabVerify 本地引擎",
                                f"FabVerify 本地引擎已在运行中（{running_url}）。\n"
                                "可在 Windows 右下角任务栏托盘找到图标。",
                            )
                        return 0
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "error": (
                                    f"Port {bind_info['port']} on {args.host} already hosts a running "
                                    f"jlc-verify-bridge instance ({running_url})."
                                ),
                            },
                            ensure_ascii=False,
                        ),
                        file=sys.stderr,
                    )
                    return 2

                ports_str = ", ".join(str(x["port"]) for x in bind_info.get("attempted_ports") or [])
                if use_tray:
                    err_detail = (
                        f"已自动尝试端口 {ports_str} 均无法绑定（可能是 Windows 系统保留端口权限冲突 "
                        "WSAEACCES 10013、杀毒软件拦截或端口全部被占用）。\n\n"
                        "请放行 jlc-verify-bridge.exe 或在终端指定其他端口启动：\n"
                        "jlc-verify-bridge serve --port 28635"
                    )
                    show_info_messagebox("FabVerify 本地引擎启动失败", err_detail)
                    return 2
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "error": (
                                f"Unable to bind companion bridge on {args.host}; "
                                f"attempted ports: [{ports_str}]."
                            ),
                            "attempted_ports": bind_info.get("attempted_ports") or [],
                        },
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                )
                return 2
            host_addr, bound_port = srv.server_address[:2]
            status_url = f"http://{host_addr}:{bound_port}/"
            if use_tray:
                try:
                    ico_candidate = resolve_bundled_path("assets/jlc-verify-bridge.ico")
                    ico_path: Path | None = ico_candidate if ico_candidate.is_file() else None
                except FileNotFoundError:
                    ico_path = None

                def _latest_report_html_url() -> str | None:
                    bstate = getattr(srv, "bridge_state", None)
                    if not isinstance(bstate, dict):
                        return None
                    cond_obj = bstate.get("cond")
                    if cond_obj is not None:
                        with cond_obj:
                            rep_dir_str = bstate.get("report_dir")
                    else:
                        rep_dir_str = bstate.get("report_dir")
                    if rep_dir_str and (Path(str(rep_dir_str)) / "report.html").is_file():
                        return f"{status_url}report.html"
                    return None

                return run_server_with_tray(
                    srv,
                    status_url=status_url,
                    report_html_checker=_latest_report_html_url,
                    ico_path=ico_path,
                    open_on_start=not bool(getattr(args, "silent", False)),
                )
            lines = [
                f"[jlc-verify-bridge] v{__version__} listening on http://{host_addr}:{bound_port}",
                f"[jlc-verify-bridge] status UI : {status_url}",
            ]
            if bind_info.get("fallback_used"):
                lines.append(
                    f"[jlc-verify-bridge] default port {args.port} unavailable; auto-switched to port {bound_port}"
                )
            lines.extend(
                [
                    "[jlc-verify-bridge] EasyEDA Pro: import jlc-fab-verify-inspector.eext & enable '允许外部交互'",
                    "[jlc-verify-bridge] Keep this window open while verifying. Press Ctrl+C to stop.",
                ]
            )
            print("\n".join(lines), file=sys.stderr)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                srv.server_close()
            return 0

        if args.command == "build-eext":
            out_file = build_eext_package(args.ext_dir, args.out)
            print(json.dumps({"ok": True, "eext": str(out_file), "size_bytes": out_file.stat().st_size}))
            return 0
    except (ValueError, FileNotFoundError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    sys.exit(main())
