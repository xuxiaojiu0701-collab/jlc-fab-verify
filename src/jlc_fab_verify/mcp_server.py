"""Zero-dependency MCP (Model Context Protocol) stdio server for jlc-fab-verify."""

from __future__ import annotations

import argparse
import atexit
from collections import deque
import contextlib
import contextvars
import json
import math
import os
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, BinaryIO

from . import SCHEMA_VERSION, __version__
from ._resources import resolve_bundled_path
from .agent_report import compare_agent_reports
from .eda_bridge import (
    BRIDGE_CANDIDATE_PORTS,
    DEFAULT_BRIDGE_PORT,
    EasyEDABridgeClient,
    _VERIFY_EXEC_LOCK,
    _find_finding,
    _validate_loopback_url,
    discover_running_bridge_url,
    load_findings_from_path,
)
from .exit_codes import (
    EXIT_CLI_UNAVAILABLE,
    EXIT_DEFECT,
    EXIT_INPUT_ERROR,
    EXIT_PARSE_OR_ALIGN_ERROR,
    EXIT_PASS,
)
from .fab_diff import diff_fabrication_packages
from .runner import DEFAULT_COVERAGE, DEFAULT_LIMITATIONS, run_verification
from .safety import OutputPathConflictError, assert_output_dir_isolated
from .truth_extractor import TruthExtractionError, extract_design_truth, list_project_variants

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
LEGACY_PROJECT_SUFFIXES = {".eprj", ".eprj2"}
SKILL_URI = "jlc-fab-verify://skill/SKILL.md"
MAX_MCP_MESSAGE_BYTES = 16 * 1024 * 1024
_MAX_AUTO_MCP_TEMP_DIRS = 8
_AUTO_MCP_TEMP_DIRS: deque[Path] = deque()
_ACTIVE_AUTO_MCP_TEMP_DIRS: set[Path] = set()
_PINNED_BRIDGE_TEMP_DIR: Path | None = None
_AUTO_MCP_TEMP_LOCK = threading.Lock()


def _cleanup_all_auto_mcp_temp_dirs() -> None:
    with _AUTO_MCP_TEMP_LOCK:
        while _AUTO_MCP_TEMP_DIRS:
            old_dir = _AUTO_MCP_TEMP_DIRS.popleft()
            if old_dir.exists():
                shutil.rmtree(old_dir, ignore_errors=True)
        _ACTIVE_AUTO_MCP_TEMP_DIRS.clear()


atexit.register(_cleanup_all_auto_mcp_temp_dirs)


def _track_auto_temp_dir(path: Path, *, mark_active: bool = False) -> Path:
    """Track auto-created MCP temp output directories and evict oldest idle entries cleanly."""
    with _AUTO_MCP_TEMP_LOCK:
        if mark_active:
            _ACTIVE_AUTO_MCP_TEMP_DIRS.add(path)
        _AUTO_MCP_TEMP_DIRS.append(path)
        kept: list[Path] = []
        while len(_AUTO_MCP_TEMP_DIRS) > _MAX_AUTO_MCP_TEMP_DIRS:
            old_dir = _AUTO_MCP_TEMP_DIRS.popleft()
            if old_dir == path or old_dir in _ACTIVE_AUTO_MCP_TEMP_DIRS or old_dir == _PINNED_BRIDGE_TEMP_DIR:
                kept.append(old_dir)
                continue
            if old_dir.exists():
                shutil.rmtree(old_dir, ignore_errors=True)
        for item in reversed(kept):
            _AUTO_MCP_TEMP_DIRS.appendleft(item)
    return path


def _release_auto_temp_dir(path: Path | None, *, pin_for_bridge: bool = False) -> None:
    global _PINNED_BRIDGE_TEMP_DIR
    if path is None:
        return
    with _AUTO_MCP_TEMP_LOCK:
        _ACTIVE_AUTO_MCP_TEMP_DIRS.discard(path)
        if pin_for_bridge:
            _PINNED_BRIDGE_TEMP_DIR = path


_BRIDGE_URL_OVERRIDE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "jlc_fab_verify_mcp_bridge_url_override",
    default=None,
)


class _MCPFramingError(Exception):
    def __init__(self, message: str, *, used_cl: bool) -> None:
        super().__init__(message)
        self.used_cl = used_cl


class _MCPParseError(Exception):
    def __init__(self, message: str, *, used_cl: bool) -> None:
        super().__init__(message)
        self.used_cl = used_cl

_FALLBACK_SKILL_MD = """---
name: jlc-fab-verify
description: Read-only cross-source PCB manufacturing package verification, pixel copper diff, and EasyEDA Pro AI remote control.
---
# jlc-fab-verify Skill (9 Read-Only MCP Tools)

1. Live PCB in EasyEDA Pro: call `control_easyeda_view(action="status")` then `verify_open_pcb_in_easyeda()`, and use `control_easyeda_view` (`highlight` / `open_report` with `view="ibom"` / `clear`) or `locate_finding_in_easyeda`.
2. Local `.eprj3` + package: call `inspect_project_variants` -> `verify_fab_package` (with `overlay_format="none"` during iterative fixes) -> `explain_finding`.
3. Guide fixes in EasyEDA Pro PCB/Schematic/Export, re-export package, then re-verify into a new directory.
4. Call `compare_verification_runs` to prove `closed_loop_status == "RESOLVED"` with `baseline_drift_detected == False`.
5. Revision review: call `diff_fab_revisions(before_package=..., after_package=...)` for 1-bit Red/Green/Gray copper diff PNGs, structured ECO, and `diff_report.html`.
6. Capabilities & boundaries: call `get_verification_capabilities`.
"""

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "verify_fab_package",
        "description": (
            "Verify an exported EasyEDA Pro manufacturing package (Gerber + Excellon + BOM + CPL directory "
            "or .zip archive) against its .eprj3 design truth in strictly read-only mode, returning grouped "
            "root causes, coordinates, and EasyEDA Pro remediation steps."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Path to .eprj3 project directory or .eprj3 index file.",
                },
                "package_path": {
                    "type": "string",
                    "description": "Path to exported fabrication package directory or .zip archive.",
                },
                "out_dir": {
                    "type": "string",
                    "description": "Optional isolated output directory (auto-created in temp storage if omitted).",
                },
                "variant": {
                    "type": "string",
                    "default": "default",
                    "description": "Assembly variant name for .evar DNP evaluation (default: 'default').",
                },
                "strict": {
                    "type": "boolean",
                    "default": False,
                    "description": "Promote warn findings to blocking errors (exit code 1).",
                },
                "overlay_format": {
                    "type": "string",
                    "enum": ["none", "svg", "png", "both"],
                    "default": "none",
                    "description": "Overlay/crop generation format (default 'none' for low-latency loops).",
                },
                "include_raw_findings": {
                    "type": "boolean",
                    "default": False,
                    "description": "Also emit verify_findings.json, design_truth.json, report.md, and report.html.",
                },
            },
            "required": ["project_path", "package_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "inspect_project_variants",
        "description": (
            "Read-only inspection of an .eprj3 EasyEDA Pro project: returns layer count, component/pad/via/net "
            "counts, board bounding box, and all native .evar assembly variants with DNP component lists."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Path to .eprj3 project directory or .eprj3 index file.",
                }
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "explain_finding",
        "description": (
            "Query an existing verification output directory by finding_id (e.g. 'F-0001') or root_cause_code "
            "to inspect detailed coordinates, expected vs actual delta, evidence crop path, and fix steps."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "report_dir": {
                    "type": "string",
                    "description": "Output directory containing agent_report.json from a prior run.",
                },
                "finding_id": {
                    "type": "string",
                    "description": "Optional finding ID filter (e.g. 'F-0001').",
                },
                "root_cause_code": {
                    "type": "string",
                    "description": "Optional root_cause_code filter (e.g. 'COPPER_NET_OPEN').",
                },
            },
            "required": ["report_dir"],
            "additionalProperties": False,
        },
    },
    {
        "name": "compare_verification_runs",
        "description": (
            "Compare before/after agent_report.json directories to prove defect resolution, remaining issues, "
            "or new regressions (closed_loop_status: RESOLVED, STILL_PASSING, IMPROVED, REGRESSED, UNCHANGED, "
            "or BASELINE_DRIFT when project/variant/layer/check coverage or component count changed)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "before_report_dir": {
                    "type": "string",
                    "description": "Output directory from the initial verification run.",
                },
                "after_report_dir": {
                    "type": "string",
                    "description": "Output directory from the post-fix verification run.",
                },
            },
            "required": ["before_report_dir", "after_report_dir"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_verification_capabilities",
        "description": (
            "Return supported checks, scope limitations, exit code meanings, and any bundled example boards."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "locate_finding_in_easyeda",
        "description": (
            "Locate and highlight a verification finding inside a running EasyEDA Pro instance: dispatches "
            "via the connected native .eext extension over loopback jlc-verify-bridge (127.0.0.1:49635) "
            "first, falls back to Run API Gateway (127.0.0.1:49620-49629), and converts mm coordinates to "
            "PCB mil units (returning a deterministic read-only locate JS payload if both are offline)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "report_dir": {
                    "type": "string",
                    "description": "Output directory containing verify_findings.json or agent_report.json.",
                },
                "finding_id": {
                    "type": "string",
                    "description": "Finding ID to highlight & zoom to (e.g. 'F-0001').",
                },
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, generate mil geometry & locate JS without calling the live gateway.",
                },
                "gateway_url": {
                    "type": "string",
                    "description": "Optional explicit loopback EasyEDA API Gateway URL (http://127.0.0.1:<port>).",
                },
                "bridge_url": {
                    "type": "string",
                    "description": "Optional explicit loopback jlc-verify-bridge URL (http://127.0.0.1:<port>).",
                },
            },
            "required": ["report_dir", "finding_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "verify_open_pcb_in_easyeda",
        "description": (
            "Remotely trigger the connected EasyEDA Pro FabVerify extension (.eext) to export the currently "
            "open PCB (Gerber + Drill + BOM + CPL) and run full read-only cross-source verification and "
            "JLCPCB cost-saving tips via local jlc-verify-bridge, returning verdict, grouped root causes, "
            "sign-off summary, and interactive report.html URL."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "variant": {
                    "type": "string",
                    "default": "default",
                    "description": "Assembly variant name for .evar DNP evaluation (default: 'default').",
                },
                "strict": {
                    "type": "boolean",
                    "default": False,
                    "description": "Promote warn findings to blocking errors.",
                },
                "overlay_format": {
                    "type": "string",
                    "enum": ["none", "svg", "png", "both"],
                    "default": "png",
                    "description": "Evidence crop/overlay format (default: 'png').",
                },
                "project_path": {
                    "type": "string",
                    "description": "Optional local .eprj3 project directory for full .evar / footprint truth.",
                },
                "auto_open_panel": {
                    "type": "boolean",
                    "default": True,
                    "description": "Automatically open the EasyEDA Pro FabVerify sign-off panel after verification.",
                },
                "timeout_sec": {
                    "type": "number",
                    "default": 45,
                    "description": "Seconds to wait for EasyEDA Pro export and verification (5..120).",
                },
                "bridge_url": {
                    "type": "string",
                    "description": "Optional explicit loopback jlc-verify-bridge URL (http://127.0.0.1:<port>).",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "control_easyeda_view",
        "description": (
            "Strictly read-only remote control of EasyEDA Pro FabVerify extension and interactive viewer: "
            "inspect live connection status ('status'), highlight arbitrary designators/nets/mm coordinates "
            "on the PCB canvas ('highlight'), open the in-EDA sign-off panel ('open_panel'), open interactive "
            "report.html or hand-solder iBOM ('open_report'), or clear canvas markers ('clear')."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "highlight", "open_panel", "open_report", "clear"],
                    "description": "Read-only EasyEDA view control action.",
                },
                "designators": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Component designators to select/highlight when action='highlight' (e.g. ['U1', 'R12']).",
                },
                "net_names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Net names to highlight when action='highlight' (e.g. ['GND', 'VCC_3V3']).",
                },
                "x_mm": {
                    "type": "number",
                    "description": "Optional X coordinate in mm for indicator box and zoom when action='highlight'.",
                },
                "y_mm": {
                    "type": "number",
                    "description": "Optional Y coordinate in mm for indicator box and zoom when action='highlight'.",
                },
                "label": {
                    "type": "string",
                    "description": "Optional short Chinese/English label shown in the EasyEDA Pro toast.",
                },
                "view": {
                    "type": "string",
                    "enum": ["overlay", "ibom"],
                    "default": "overlay",
                    "description": "Initial tab when action='open_report' ('overlay' copper view or 'ibom' hand-solder helper).",
                },
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, compute URLs/geometry without opening browser windows or live execution.",
                },
                "bridge_url": {
                    "type": "string",
                    "description": "Optional explicit loopback jlc-verify-bridge URL (http://127.0.0.1:<port>).",
                },
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "diff_fab_revisions",
        "description": (
            "Read-only 1-bit pixel-level copper diff and structured ECO review between two exported "
            "fabrication packages (.zip or directory), generating diff_report.html, fab_diff.md, and "
            "per-layer Red/Green/Gray diff PNGs without modifying either input."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "before_package": {
                    "type": "string",
                    "description": "Path to the previous fabrication package directory or .zip archive.",
                },
                "after_package": {
                    "type": "string",
                    "description": "Path to the new fabrication package directory or .zip archive.",
                },
                "out_dir": {
                    "type": "string",
                    "description": "Optional isolated output directory (auto-created in temp storage if omitted).",
                },
                "resolution_um": {
                    "type": "number",
                    "default": 25.0,
                    "description": "Raster pixel resolution in microns for copper diff (default: 25.0).",
                },
                "ignore_risk_codes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of expected risk flag codes to waive with audit trail (e.g. ['BOM_COMPONENT_REMOVED']).",
                },
            },
            "required": ["before_package", "after_package"],
            "additionalProperties": False,
        },
    },
]

PROMPTS_SPEC: list[dict[str, Any]] = [
    {
        "name": "verify_and_diagnose",
        "description": "Run variant-aware fabrication verification and produce a prioritized PCB repair plan.",
        "arguments": [
            {"name": "project_path", "description": "Path to .eprj3 project", "required": True},
            {"name": "package_path", "description": "Path to fabrication package", "required": True},
            {"name": "variant", "description": "Assembly variant (default: default)", "required": False},
        ],
    },
    {
        "name": "closed_loop_reverify",
        "description": "Compare before/after verification directories and confirm zero regressions.",
        "arguments": [
            {"name": "before_report_dir", "description": "Before report dir", "required": True},
            {"name": "after_report_dir", "description": "After report dir", "required": True},
        ],
    },
]


def _find_repo_root() -> Path | None:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file() and (parent / "src" / "jlc_fab_verify").is_dir():
            return parent
    cwd = Path.cwd().resolve()
    for parent in (cwd, *cwd.parents):
        if (parent / "pyproject.toml").is_file() and (parent / "src" / "jlc_fab_verify").is_dir():
            return parent
    return None


def _load_skill_markdown() -> str:
    bundled = resolve_bundled_path("skills/jlc-fab-verify/SKILL.md")
    if bundled.is_file():
        return bundled.read_text(encoding="utf-8")
    repo_root = _find_repo_root()
    if repo_root is not None:
        skill_path = repo_root / "skills" / "jlc-fab-verify" / "SKILL.md"
        if skill_path.is_file():
            return skill_path.read_text(encoding="utf-8")
    return _FALLBACK_SKILL_MD


def _tool_ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=False)}],
        "structuredContent": payload,
        "isError": False,
    }


def _tool_err(message: str) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps({"error": message}, ensure_ascii=False)}],
        "isError": True,
    }


def _validate_project_path(raw: Any) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("project_path must be a non-empty string.")
    proj_path = Path(raw.strip())
    if not proj_path.exists():
        raise ValueError(f"Project path does not exist: {proj_path}")
    if proj_path.is_file() and proj_path.suffix.lower() in LEGACY_PROJECT_SUFFIXES:
        raise ValueError(
            f"Legacy project file '{proj_path.name}' is not supported in direct mode. "
            "Please convert to EasyEDA Pro .eprj3 format."
        )
    return proj_path


def _resolve_bridge_url(explicit_url: str | None = None, *, discover: bool = True) -> str | None:
    if isinstance(explicit_url, str) and explicit_url.strip():
        return _validate_loopback_url(explicit_url.strip())
    override = _BRIDGE_URL_OVERRIDE.get()
    if isinstance(override, str) and override.strip():
        return _validate_loopback_url(override.strip())
    if os.environ.get("JLC_VERIFY_DISABLE_BRIDGE_SYNC", "").strip().lower() in {"1", "true", "yes"}:
        return None
    env_url = os.environ.get("JLC_VERIFY_BRIDGE_URL", "").strip()
    if env_url:
        return _validate_loopback_url(env_url)
    if discover:
        found = discover_running_bridge_url(host="127.0.0.1", ports=BRIDGE_CANDIDATE_PORTS, timeout=0.2)
        if found:
            return _validate_loopback_url(found)
    return _validate_loopback_url(f"http://127.0.0.1:{DEFAULT_BRIDGE_PORT}")


def _bridge_http_json_ex(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 0.2,
) -> tuple[int | None, dict[str, Any] | None]:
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
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw.strip() else {"ok": True}
            return int(resp.status), (parsed if isinstance(parsed, dict) else None)
    except urllib.error.HTTPError as err:
        try:
            raw = err.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw.strip() else None
            return int(err.code), (parsed if isinstance(parsed, dict) else {"ok": False, "error": str(err)})
        except (OSError, json.JSONDecodeError):
            return int(err.code), {"ok": False, "error": str(err)}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None, None


def _bridge_http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 0.2,
) -> dict[str, Any] | None:
    status, parsed = _bridge_http_json_ex(url, method=method, payload=payload, timeout=timeout)
    if status is None or status >= 400:
        return None
    return parsed


def _try_push_report_to_bridge(report_dir: Path) -> dict[str, Any] | None:
    try:
        base_url = _resolve_bridge_url(None)
    except ValueError:
        return None
    if not base_url:
        return None
    resp = _bridge_http_json(
        f"{base_url}/push-report",
        method="POST",
        payload={"report_dir": str(report_dir.resolve())},
        timeout=0.25,
    )
    if resp and resp.get("ok"):
        return {
            "synced": True,
            "bridge_url": base_url,
            "extension_connected": bool(resp.get("extension_connected")),
            "event_seq": resp.get("event_seq"),
        }
    return None


def _tool_verify_fab_package(args: dict[str, Any]) -> dict[str, Any]:
    proj_path = _validate_project_path(args.get("project_path"))
    raw_pkg = args.get("package_path")
    if not isinstance(raw_pkg, str) or not raw_pkg.strip():
        raise ValueError("package_path must be a non-empty string.")
    pkg_path = Path(raw_pkg.strip())
    if not pkg_path.exists():
        raise ValueError(f"Fabrication package does not exist: {pkg_path}")

    overlay_format = str(args.get("overlay_format") or "none")
    if overlay_format not in {"none", "svg", "png", "both"}:
        raise ValueError(f"Invalid overlay_format: {overlay_format!r}")

    variant = str(args.get("variant") or "default")
    strict = bool(args.get("strict", False))
    include_raw = bool(args.get("include_raw_findings", False))

    raw_out = args.get("out_dir")
    auto_temp_dir: Path | None = None
    if isinstance(raw_out, str) and raw_out.strip():
        out_path = Path(raw_out.strip())
    else:
        auto_temp_dir = _track_auto_temp_dir(Path(tempfile.mkdtemp(prefix="jlc_fab_verify_")), mark_active=True)
        out_path = auto_temp_dir

    try:
        try:
            assert_output_dir_isolated(out_path, [proj_path, pkg_path])
        except OutputPathConflictError as exc:
            return _tool_err(str(exc))

        err_lines: list[str] = []
        with _VERIFY_EXEC_LOCK:
            exit_code, verify_findings, _written = run_verification(
                project_path=proj_path,
                truth_path=None,
                package_path=pkg_path,
                out_dir=out_path,
                variant=variant,
                strict=strict,
                report_format="all" if include_raw else "agent",
                overlay_format=overlay_format,
                error_sink=err_lines,
            )

        if verify_findings is None:
            detail = "\n".join(err_lines).strip() or f"Verification exited with code {exit_code}."
            return _tool_err(detail)

        agent_json_path = out_path / "agent_report.json"
        if not agent_json_path.is_file():
            return _tool_err(f"Expected agent_report.json was not produced in '{out_path}'.")

        payload = json.loads(agent_json_path.read_text(encoding="utf-8"))
        resolved_out = str(out_path.resolve())
        payload["exit_code"] = int(exit_code)
        payload["out_dir"] = resolved_out
        if isinstance(payload.get("artifacts"), dict):
            payload["artifacts"]["out_dir"] = resolved_out
        cost_tips_path = out_path / "order_cost_tips.json"
        if cost_tips_path.is_file():
            try:
                payload["order_cost_tips"] = json.loads(cost_tips_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        bridge_sync = _try_push_report_to_bridge(out_path)
        if bridge_sync is not None:
            payload["bridge_sync"] = bridge_sync
        _release_auto_temp_dir(auto_temp_dir, pin_for_bridge=(bridge_sync is not None))
        auto_temp_dir = None
        return _tool_ok(payload)
    finally:
        _release_auto_temp_dir(auto_temp_dir)


def _tool_inspect_project_variants(args: dict[str, Any]) -> dict[str, Any]:
    proj_path = _validate_project_path(args.get("project_path"))
    try:
        variants = list_project_variants(proj_path)
        truth = extract_design_truth(proj_path, variant="default")
    except TruthExtractionError as exc:
        return _tool_err(str(exc))

    pts = truth.get("board_outline_mm") or []
    if pts:
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        bbox = [round(min(xs), 4), round(min(ys), 4), round(max(xs), 4), round(max(ys), 4)]
    else:
        bbox = [0.0, 0.0, 0.0, 0.0]

    has_evar = (len(variants) > 1) or bool(variants.get("default"))
    return _tool_ok(
        {
            "project_id": truth["meta"]["project_id"],
            "layer_count": truth["meta"]["layer_count"],
            "component_count": len(truth["components"]),
            "pad_count": len(truth["pads"]),
            "via_count": len(truth["vias"]),
            "net_count": len(truth["nets"]),
            "board_bbox_mm": bbox,
            "variants": variants,
            "has_evar_variants": has_evar,
        }
    )


def _tool_explain_finding(args: dict[str, Any]) -> dict[str, Any]:
    raw_dir = args.get("report_dir")
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        raise ValueError("report_dir must be a non-empty string.")
    report_dir = Path(raw_dir.strip())
    agent_path = report_dir / "agent_report.json"
    if not agent_path.is_file():
        return _tool_err(f"agent_report.json not found in '{report_dir}'.")

    agent_data = json.loads(agent_path.read_text(encoding="utf-8"))
    finding_id = args.get("finding_id")
    root_cause_code = args.get("root_cause_code")

    matched_groups: list[dict[str, Any]] = []
    resolved_crops: list[str] = []
    for grp in agent_data.get("root_cause_groups") or []:
        if root_cause_code and grp.get("root_cause_code") != root_cause_code:
            continue
        if finding_id and finding_id not in (grp.get("finding_ids") or []):
            continue
        grp_copy = json.loads(json.dumps(grp))
        if finding_id:
            grp_copy["affected_locations_mm"] = [
                loc for loc in grp_copy["affected_locations_mm"] if loc.get("finding_id") == finding_id
            ]
        for loc in grp_copy.get("affected_locations_mm") or []:
            rel_crop = loc.get("evidence_crop")
            if rel_crop:
                cand = (report_dir / rel_crop).resolve()
                if cand.is_file():
                    loc["evidence_crop_abs"] = str(cand)
                    resolved_crops.append(str(cand))
        matched_groups.append(grp_copy)

    raw_matches: list[dict[str, Any]] = []
    raw_path = report_dir / "verify_findings.json"
    if raw_path.is_file():
        vf = json.loads(raw_path.read_text(encoding="utf-8"))
        matched_ids = {fid for grp in matched_groups for fid in (grp.get("finding_ids") or [])}
        if finding_id:
            matched_ids = {finding_id}
        for item in vf.get("findings") or []:
            if item.get("finding_id") in matched_ids:
                raw_matches.append(item)

    return _tool_ok(
        {
            "report_dir": str(report_dir.resolve()),
            "verdict": agent_data.get("verdict"),
            "filter": {"finding_id": finding_id, "root_cause_code": root_cause_code},
            "matched_groups": matched_groups,
            "evidence_crop_paths": sorted(set(resolved_crops)),
            "raw_findings": raw_matches,
        }
    )


def _tool_compare_verification_runs(args: dict[str, Any]) -> dict[str, Any]:
    raw_before = args.get("before_report_dir")
    raw_after = args.get("after_report_dir")
    if not isinstance(raw_before, str) or not raw_before.strip():
        raise ValueError("before_report_dir must be a non-empty string.")
    if not isinstance(raw_after, str) or not raw_after.strip():
        raise ValueError("after_report_dir must be a non-empty string.")

    before_path = Path(raw_before.strip()) / "agent_report.json"
    after_path = Path(raw_after.strip()) / "agent_report.json"
    if not before_path.is_file():
        return _tool_err(f"Before agent_report.json not found: '{before_path}'")
    if not after_path.is_file():
        return _tool_err(f"After agent_report.json not found: '{after_path}'")

    before_data = json.loads(before_path.read_text(encoding="utf-8"))
    after_data = json.loads(after_path.read_text(encoding="utf-8"))
    before_truth_path = Path(raw_before.strip()) / "design_truth.json"
    after_truth_path = Path(raw_after.strip()) / "design_truth.json"
    before_truth = None
    after_truth = None
    if before_truth_path.is_file() and after_truth_path.is_file():
        try:
            before_truth = json.loads(before_truth_path.read_text(encoding="utf-8"))
            after_truth = json.loads(after_truth_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            before_truth = None
            after_truth = None
    before_tips = None
    after_tips = None
    before_tips_path = Path(raw_before.strip()) / "order_cost_tips.json"
    after_tips_path = Path(raw_after.strip()) / "order_cost_tips.json"
    if before_tips_path.is_file() and after_tips_path.is_file():
        try:
            before_tips = json.loads(before_tips_path.read_text(encoding="utf-8"))
            after_tips = json.loads(after_tips_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            before_tips = None
            after_tips = None
    return _tool_ok(
        compare_agent_reports(
            before_data,
            after_data,
            before_truth=before_truth,
            after_truth=after_truth,
            before_cost_tips=before_tips,
            after_cost_tips=after_tips,
        )
    )


def _tool_get_verification_capabilities(_args: dict[str, Any]) -> dict[str, Any]:
    repo_root = _find_repo_root()
    examples_list: list[str] = []
    if repo_root is not None and (repo_root / "examples").is_dir():
        examples_list = sorted(
            p.name for p in (repo_root / "examples").iterdir() if p.is_dir()
        )
    return _tool_ok(
        {
            "tool_version": __version__,
            "schema_version": SCHEMA_VERSION,
            "supported_checks": list(DEFAULT_COVERAGE),
            "limitations": list(DEFAULT_LIMITATIONS),
            "mcp_tool_count": len(TOOLS_SPEC),
            "mcp_http_endpoint_default": f"http://127.0.0.1:{DEFAULT_BRIDGE_PORT}/mcp",
            "exit_codes": {
                str(EXIT_PASS): "PASS (zero fatal/error findings)",
                str(EXIT_DEFECT): "FAIL (defects detected)",
                str(EXIT_INPUT_ERROR): "INPUT_ERROR (missing paths or isolated out conflict)",
                str(EXIT_CLI_UNAVAILABLE): "CLI_UNAVAILABLE",
                str(EXIT_PARSE_OR_ALIGN_ERROR): "PARSE_OR_ALIGN_ERROR",
            },
            "repo_examples": examples_list,
        }
    )


def _tool_locate_finding_in_easyeda(args: dict[str, Any]) -> dict[str, Any]:
    raw_dir = args.get("report_dir")
    raw_fid = args.get("finding_id")
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        raise ValueError("report_dir must be a non-empty string.")
    if not isinstance(raw_fid, str) or not raw_fid.strip():
        raise ValueError("finding_id must be a non-empty string.")

    report_path = Path(raw_dir.strip())
    try:
        payload = load_findings_from_path(report_path)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        return _tool_err(str(exc))

    finding = _find_finding(payload, raw_fid.strip())
    if finding is None:
        return _tool_err(f"Finding '{raw_fid.strip()}' not found in '{report_path}'.")

    raw_gw = args.get("gateway_url")
    gw_url = str(raw_gw).strip() if isinstance(raw_gw, str) and raw_gw.strip() else None
    dry_run = bool(args.get("dry_run", False))

    res: dict[str, Any] | None = None
    if not dry_run:
        raw_br = args.get("bridge_url")
        bridge_url = _resolve_bridge_url(
            str(raw_br).strip() if isinstance(raw_br, str) and raw_br.strip() else None
        )
        if bridge_url:
            health = _bridge_http_json(f"{bridge_url}/health?probe_gateway=0", method="GET", timeout=0.3)
            if health and health.get("ok") and health.get("extension_connected"):
                bridge_res = _bridge_http_json(
                    f"{bridge_url}/locate",
                    method="POST",
                    payload={"finding": finding, "zoom": True, "dry_run": False, "ack_timeout": 2.0},
                    timeout=2.5,
                )
                if bridge_res and bridge_res.get("ok"):
                    res = bridge_res

    if res is None:
        client = EasyEDABridgeClient(gateway_url=gw_url)
        res = client.locate_finding(finding, dry_run=dry_run)

    res.update(
        {
            "root_cause_code": finding.get("root_cause_code"),
            "designators": list(finding.get("designators") or []),
            "net_names": list(finding.get("net_names") or []),
            "location_mm": finding.get("location_mm"),
        }
    )
    return _tool_ok(res)


def _tool_verify_open_pcb_in_easyeda(args: dict[str, Any]) -> dict[str, Any]:
    raw_br = args.get("bridge_url")
    explicit_br = str(raw_br).strip() if isinstance(raw_br, str) and raw_br.strip() else None
    bridge_url = _resolve_bridge_url(explicit_br)
    if not bridge_url:
        return _tool_err(
            "Local jlc-verify-bridge sync is disabled via JLC_VERIFY_DISABLE_BRIDGE_SYNC. "
            "Pass an explicit loopback bridge_url or unset that variable."
        )

    overlay_format = str(args.get("overlay_format") or "png").strip().lower()
    if overlay_format not in {"none", "svg", "png", "both"}:
        raise ValueError(f"Invalid overlay_format: {overlay_format!r}")

    try:
        timeout_sec = max(5.0, min(120.0, float(args.get("timeout_sec", 45.0))))
    except (TypeError, ValueError) as exc:
        raise ValueError("timeout_sec must be a number between 5 and 120.") from exc

    body: dict[str, Any] = {
        "variant": str(args.get("variant") or "default").strip() or "default",
        "strict": bool(args.get("strict", False)),
        "overlay_format": overlay_format,
        "auto_open_panel": bool(args.get("auto_open_panel", True)),
        "timeout_sec": timeout_sec,
    }
    raw_proj = args.get("project_path")
    if isinstance(raw_proj, str) and raw_proj.strip():
        body["project_path"] = raw_proj.strip()

    status, resp = _bridge_http_json_ex(
        f"{bridge_url}/remote/verify-live",
        method="POST",
        payload=body,
        timeout=timeout_sec + 5.0,
    )
    if status is None or resp is None:
        return _tool_ok(
            {
                "ok": False,
                "code": "BRIDGE_OFFLINE",
                "bridge_url": bridge_url,
                "extension_connected": False,
                "error": f"Cannot reach local jlc-verify-bridge at {bridge_url}.",
                "next_steps": [
                    "Double-click jlc-verify-bridge.exe (or run `jlc-verify-bridge serve`).",
                    "Open a PCB document in EasyEDA Pro with FabVerify installed and 'Allow External Interaction' checked.",
                    "Call verify_open_pcb_in_easyeda again.",
                ],
            }
        )
    if status >= 400 and resp.get("ok") is not True:
        return _tool_err(str(resp.get("error") or f"Bridge returned HTTP {status}"))
    return _tool_ok(resp)


def _tool_control_easyeda_view(args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "").strip().lower()
    if action not in {"status", "highlight", "open_panel", "open_report", "clear"}:
        raise ValueError(
            f"Invalid action: {action!r}. Expected one of status, highlight, open_panel, open_report, clear."
        )

    raw_br = args.get("bridge_url")
    explicit_br = str(raw_br).strip() if isinstance(raw_br, str) and raw_br.strip() else None
    bridge_url = _resolve_bridge_url(explicit_br)
    if not bridge_url:
        return _tool_err(
            "Local jlc-verify-bridge sync is disabled via JLC_VERIFY_DISABLE_BRIDGE_SYNC. "
            "Pass an explicit loopback bridge_url or unset that variable."
        )

    body: dict[str, Any] = {
        "action": action,
        "dry_run": bool(args.get("dry_run", False)),
    }
    if "designators" in args and args["designators"] is not None:
        if not isinstance(args["designators"], list):
            raise ValueError("designators must be a list of strings.")
        body["designators"] = [str(d).strip() for d in args["designators"] if str(d).strip()]
    if "net_names" in args and args["net_names"] is not None:
        if not isinstance(args["net_names"], list):
            raise ValueError("net_names must be a list of strings.")
        body["net_names"] = [str(n).strip() for n in args["net_names"] if str(n).strip()]
    if args.get("x_mm") is not None:
        body["x_mm"] = float(args["x_mm"])
    if args.get("y_mm") is not None:
        body["y_mm"] = float(args["y_mm"])
    if isinstance(args.get("label"), str) and args["label"].strip():
        body["label"] = args["label"].strip()
    if isinstance(args.get("view"), str) and args["view"].strip():
        view_val = args["view"].strip().lower()
        if view_val not in {"overlay", "ibom"}:
            raise ValueError(f"Invalid view: {view_val!r}. Expected 'overlay' or 'ibom'.")
        body["view"] = view_val

    status, resp = _bridge_http_json_ex(
        f"{bridge_url}/remote/control",
        method="POST",
        payload=body,
        timeout=8.0,
    )
    if status is None or resp is None:
        return _tool_ok(
            {
                "ok": False,
                "action": action,
                "code": "BRIDGE_OFFLINE",
                "bridge_url": bridge_url,
                "extension_connected": False,
                "error": f"Cannot reach local jlc-verify-bridge at {bridge_url}.",
                "next_steps": [
                    "Double-click jlc-verify-bridge.exe (or run `jlc-verify-bridge serve`).",
                    "Ensure EasyEDA Pro FabVerify extension has 'Allow External Interaction' checked.",
                ],
            }
        )
    if status >= 400 and resp.get("ok") is not True:
        return _tool_err(str(resp.get("error") or f"Bridge returned HTTP {status}"))
    return _tool_ok(resp)


def _tool_diff_fab_revisions(args: dict[str, Any]) -> dict[str, Any]:
    raw_before = args.get("before_package")
    raw_after = args.get("after_package")
    if not isinstance(raw_before, str) or not raw_before.strip():
        raise ValueError("before_package must be a non-empty string.")
    if not isinstance(raw_after, str) or not raw_after.strip():
        raise ValueError("after_package must be a non-empty string.")
    before_p = Path(raw_before.strip())
    after_p = Path(raw_after.strip())
    if not before_p.exists():
        return _tool_err(f"Before package not found: '{before_p}'")
    if not after_p.exists():
        return _tool_err(f"After package not found: '{after_p}'")

    raw_res = args.get("resolution_um")
    if raw_res is None:
        res_um = 25.0
    elif isinstance(raw_res, bool):
        return _tool_err(f"Invalid resolution_um={raw_res!r}: must be a positive finite number.")
    else:
        try:
            res_um = float(raw_res)
        except (TypeError, ValueError):
            return _tool_err(f"Invalid resolution_um={raw_res!r}: must be a positive finite number.")
        if not math.isfinite(res_um) or res_um <= 0.0:
            return _tool_err(f"Invalid resolution_um={raw_res!r}: must be a positive finite number.")
        res_um = max(5.0, min(200.0, res_um))

    raw_ignore = args.get("ignore_risk_codes")
    ignore_codes: list[str] = []
    if raw_ignore is not None:
        if not isinstance(raw_ignore, list):
            return _tool_err("Invalid ignore_risk_codes: must be an array of risk code strings.")
        ignore_codes = [str(c).strip() for c in raw_ignore if str(c).strip()]

    raw_out = args.get("out_dir")
    auto_temp_dir: Path | None = None
    if isinstance(raw_out, str) and raw_out.strip():
        out_p = Path(raw_out.strip())
    else:
        auto_temp_dir = _track_auto_temp_dir(Path(tempfile.mkdtemp(prefix="jlc_fab_diff_mcp_")), mark_active=True)
        out_p = auto_temp_dir

    try:
        with _VERIFY_EXEC_LOCK:
            diff_res = diff_fabrication_packages(
                before_p,
                after_p,
                out_p,
                resolution_um=res_um,
                ignore_risk_codes=ignore_codes,
            )
    except OutputPathConflictError as exc:
        return _tool_err(str(exc))
    except Exception as exc:
        return _tool_err(f"Copper diff failed: {exc}")
    finally:
        _release_auto_temp_dir(auto_temp_dir)
    return _tool_ok(diff_res)


_TOOL_DISPATCH = {
    "verify_fab_package": _tool_verify_fab_package,
    "inspect_project_variants": _tool_inspect_project_variants,
    "explain_finding": _tool_explain_finding,
    "compare_verification_runs": _tool_compare_verification_runs,
    "get_verification_capabilities": _tool_get_verification_capabilities,
    "locate_finding_in_easyeda": _tool_locate_finding_in_easyeda,
    "verify_open_pcb_in_easyeda": _tool_verify_open_pcb_in_easyeda,
    "control_easyeda_view": _tool_control_easyeda_view,
    "diff_fab_revisions": _tool_diff_fab_revisions,
}


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_jsonrpc_message(
    msg: dict[str, Any],
    *,
    bridge_url_override: str | None = None,
) -> dict[str, Any] | None:
    """Handle one JSON-RPC 2.0 request or notification and return response dict (or None)."""
    token = (
        _BRIDGE_URL_OVERRIDE.set(_validate_loopback_url(bridge_url_override))
        if isinstance(bridge_url_override, str) and bridge_url_override.strip()
        else None
    )
    try:
        return _handle_jsonrpc_message_inner(msg)
    finally:
        if token is not None:
            _BRIDGE_URL_OVERRIDE.reset(token)


def _handle_jsonrpc_message_inner(msg: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _jsonrpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid Request")

    method = msg.get("method")
    if not isinstance(method, str):
        return _jsonrpc_error(msg.get("id"), -32600, "Invalid Request: missing method")

    # JSON-RPC Notification (no 'id' field): never send a response.
    if "id" not in msg:
        return None

    req_id = msg.get("id")
    params = msg.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _jsonrpc_error(req_id, -32602, "Invalid params: must be an object")

    if method == "initialize":
        client_ver = str(params.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSIONS[0])
        negotiated = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": negotiated,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": "jlc-fab-verify", "version": __version__},
                "instructions": (
                    "Read SKILL.md via resources/read (jlc-fab-verify://skill/SKILL.md). "
                    "When the user has a PCB open in EasyEDA Pro with FabVerify running, call "
                    "verify_open_pcb_in_easyeda to export & verify in one click, or control_easyeda_view "
                    "to highlight components/nets or open interactive report.html / hand-solder iBOM. "
                    "All operations are strictly read-only."
                ),
            },
        )

    if method == "ping":
        return _jsonrpc_result(req_id, {})

    if method == "tools/list":
        return _jsonrpc_result(req_id, {"tools": TOOLS_SPEC})

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or name not in _TOOL_DISPATCH:
            return _jsonrpc_error(req_id, -32602, f"Unknown tool: {name!r}")
        if not isinstance(arguments, dict):
            return _jsonrpc_error(req_id, -32602, "Tool arguments must be an object.")
        try:
            res = _TOOL_DISPATCH[name](arguments)
            return _jsonrpc_result(req_id, res)
        except ValueError as exc:
            return _jsonrpc_result(req_id, _tool_err(str(exc)))
        except Exception as exc:  # pragma: no cover - defensive runtime boundary
            return _jsonrpc_result(req_id, _tool_err(f"{type(exc).__name__}: {exc}"))

    if method == "resources/list":
        return _jsonrpc_result(
            req_id,
            {
                "resources": [
                    {
                        "uri": SKILL_URI,
                        "name": "jlc-fab-verify-skill",
                        "description": "Agent Skills SOP for EasyEDA Pro manufacturing verification.",
                        "mimeType": "text/markdown",
                    }
                ]
            },
        )

    if method == "resources/read":
        uri = params.get("uri")
        if uri != SKILL_URI:
            return _jsonrpc_error(req_id, -32602, f"Unknown resource URI: {uri!r}")
        return _jsonrpc_result(
            req_id,
            {
                "contents": [
                    {
                        "uri": SKILL_URI,
                        "mimeType": "text/markdown",
                        "text": _load_skill_markdown(),
                    }
                ]
            },
        )

    if method == "prompts/list":
        return _jsonrpc_result(req_id, {"prompts": PROMPTS_SPEC})

    if method == "prompts/get":
        pname = params.get("name")
        pargs = params.get("arguments") or {}
        if not isinstance(pargs, dict):
            return _jsonrpc_error(req_id, -32602, "Prompt arguments must be an object.")
        if pname == "verify_and_diagnose":
            proj = pargs.get("project_path", "<project_path>")
            pkg = pargs.get("package_path", "<package_path>")
            var = pargs.get("variant", "default")
            text = (
                f"Verify EasyEDA Pro project '{proj}' against fabrication package '{pkg}' "
                f"(variant '{var}') using inspect_project_variants and verify_fab_package. "
                "Report the grouped root causes, exact mm coordinates, affected designators/nets, "
                "and concrete remediation steps."
            )
            return _jsonrpc_result(
                req_id,
                {
                    "description": "Variant-aware fabrication verification prompt",
                    "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
                },
            )
        if pname == "closed_loop_reverify":
            b_dir = pargs.get("before_report_dir", "<before_report_dir>")
            a_dir = pargs.get("after_report_dir", "<after_report_dir>")
            text = (
                f"Call compare_verification_runs with before_report_dir='{b_dir}' and "
                f"after_report_dir='{a_dir}' and summarize resolved defects and any regressions."
            )
            return _jsonrpc_result(
                req_id,
                {
                    "description": "Closed-loop before/after verification prompt",
                    "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
                },
            )
        return _jsonrpc_error(req_id, -32602, f"Unknown prompt: {pname!r}")

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")


def _read_next_message(in_stream: BinaryIO) -> tuple[dict[str, Any] | None, bool, bool]:
    """Read next JSON-RPC message supporting newline-delimited JSON and Content-Length framing.

    Returns (parsed_msg_or_None, used_content_length, reached_eof).
    """
    while True:
        raw_line = in_stream.readline()
        if not raw_line:
            return None, False, True
        stripped = raw_line.strip()
        if not stripped:
            continue

        if stripped.startswith((b"{", b"[")):
            try:
                parsed = json.loads(stripped.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise _MCPParseError(str(exc), used_cl=False) from exc
            return parsed, False, False

        if b":" in stripped:
            headers: dict[str, str] = {}
            line = raw_line.decode("ascii", errors="replace").strip()
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
            while True:
                hdr_line = in_stream.readline()
                if not hdr_line:
                    return None, True, True
                if hdr_line in (b"\r\n", b"\n"):
                    break
                hl = hdr_line.decode("ascii", errors="replace").strip()
                if not hl:
                    break
                if ":" in hl:
                    hk, _, hv = hl.partition(":")
                    headers[hk.strip().lower()] = hv.strip()
            if "content-length" not in headers:
                raise _MCPFramingError("Missing Content-Length header", used_cl=True)
            try:
                length = int(headers["content-length"])
            except ValueError as exc:
                raise _MCPFramingError(f"Invalid Content-Length: {headers['content-length']!r}", used_cl=True) from exc
            if length <= 0 or length > MAX_MCP_MESSAGE_BYTES:
                raise _MCPFramingError(
                    f"Content-Length out of valid range (1..{MAX_MCP_MESSAGE_BYTES}): {length}",
                    used_cl=True,
                )
            body = in_stream.read(length)
            if len(body) < length:
                return None, True, True
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise _MCPParseError(str(exc), used_cl=True) from exc
            return parsed, True, False

        raise _MCPParseError("Malformed JSON-RPC line", used_cl=False)


def _write_message(out_stream: BinaryIO, payload: dict[str, Any], *, content_length: bool) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if content_length:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        out_stream.write(header + encoded)
    else:
        out_stream.write(encoded + b"\n")
    out_stream.flush()


def serve_stdio(
    in_stream: BinaryIO | None = None,
    out_stream: BinaryIO | None = None,
) -> int:
    """Serve MCP JSON-RPC 2.0 requests on stdio until EOF."""
    src = in_stream if in_stream is not None else sys.stdin.buffer
    dst = out_stream if out_stream is not None else sys.stdout.buffer

    while True:
        try:
            msg, used_cl, is_eof = _read_next_message(src)
        except _MCPParseError as exc:
            _write_message(dst, _jsonrpc_error(None, -32700, f"Parse error: {exc}"), content_length=exc.used_cl)
            continue
        except _MCPFramingError as exc:
            _write_message(dst, _jsonrpc_error(None, -32600, f"Framing error: {exc}"), content_length=exc.used_cl)
            continue
        except (ValueError, KeyError) as exc:
            _write_message(dst, _jsonrpc_error(None, -32600, f"Framing error: {exc}"), content_length=False)
            continue

        if is_eof:
            return 0
        if msg is None:
            continue

        with contextlib.redirect_stdout(sys.stderr):
            response = handle_jsonrpc_message(msg)
        if response is not None:
            _write_message(dst, response, content_length=used_cl)


def main(argv: list[str] | None = None) -> int:
    """Entrypoint for `jlc-verify-mcp` console script."""
    parser = argparse.ArgumentParser(
        prog="jlc-verify-mcp",
        description="Stdio MCP Server for jlc-fab-verify cross-source PCB verification.",
    )
    parser.add_argument("--version", action="version", version=f"jlc-verify-mcp {__version__}")
    parser.parse_args(argv)
    return serve_stdio()


if __name__ == "__main__":
    sys.exit(main())
