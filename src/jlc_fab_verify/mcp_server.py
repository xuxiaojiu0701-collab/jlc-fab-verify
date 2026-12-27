"""Zero-dependency MCP (Model Context Protocol) stdio server for jlc-fab-verify."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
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
from .runner import DEFAULT_COVERAGE, DEFAULT_LIMITATIONS, run_verification
from .safety import OutputPathConflictError, assert_output_dir_isolated
from .truth_extractor import TruthExtractionError, extract_design_truth, list_project_variants

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
LEGACY_PROJECT_SUFFIXES = {".eprj", ".eprj2"}
SKILL_URI = "jlc-fab-verify://skill/SKILL.md"
MAX_MCP_MESSAGE_BYTES = 16 * 1024 * 1024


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
description: Read-only cross-source PCB manufacturing package verification using EasyEDA Pro .eprj3 as design truth.
---
# jlc-fab-verify Skill

1. Call `inspect_project_variants` to discover PCB stats and `.evar` assembly variants.
2. Call `verify_fab_package` (with `overlay_format="none"` during iterative fixes).
3. Inspect `root_cause_groups` for designators, nets, coordinates, and remediation steps.
4. Guide fixes in EasyEDA Pro PCB/Schematic/Export, re-export package, then re-verify.
5. Call `compare_verification_runs` to prove `closed_loop_status == "RESOLVED"`.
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
            "or new regressions (closed_loop_status: RESOLVED, STILL_PASSING, IMPROVED, REGRESSED, UNCHANGED)."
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


def _bridge_http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 0.2,
) -> dict[str, Any] | None:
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
            return parsed if isinstance(parsed, dict) else None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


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
    if isinstance(raw_out, str) and raw_out.strip():
        out_path = Path(raw_out.strip())
    else:
        out_path = Path(tempfile.mkdtemp(prefix="jlc_fab_verify_"))

    try:
        assert_output_dir_isolated(out_path, [proj_path, pkg_path])
    except OutputPathConflictError as exc:
        return _tool_err(str(exc))

    err_capture = io.StringIO()
    with contextlib.redirect_stdout(sys.stderr), contextlib.redirect_stderr(err_capture):
        exit_code, verify_findings, _written = run_verification(
            project_path=proj_path,
            truth_path=None,
            package_path=pkg_path,
            out_dir=out_path,
            variant=variant,
            strict=strict,
            report_format="all" if include_raw else "agent",
            overlay_format=overlay_format,
        )

    if verify_findings is None:
        detail = err_capture.getvalue().strip() or f"Verification exited with code {exit_code}."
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
    bridge_sync = _try_push_report_to_bridge(out_path)
    if bridge_sync is not None:
        payload["bridge_sync"] = bridge_sync
    return _tool_ok(payload)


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
    return _tool_ok(compare_agent_reports(before_data, after_data))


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
    raw_br = args.get("bridge_url")
    bridge_url = _resolve_bridge_url(str(raw_br).strip() if isinstance(raw_br, str) and raw_br.strip() else None)
    dry_run = bool(args.get("dry_run", False))

    res: dict[str, Any] | None = None
    if not dry_run and bridge_url:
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


_TOOL_DISPATCH = {
    "verify_fab_package": _tool_verify_fab_package,
    "inspect_project_variants": _tool_inspect_project_variants,
    "explain_finding": _tool_explain_finding,
    "compare_verification_runs": _tool_compare_verification_runs,
    "get_verification_capabilities": _tool_get_verification_capabilities,
    "locate_finding_in_easyeda": _tool_locate_finding_in_easyeda,
}


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_jsonrpc_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Handle one JSON-RPC 2.0 request or notification and return response dict (or None)."""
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
        client_ver = str(params.get("protocolVersion") or "2024-11-05")
        negotiated = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else "2024-11-05"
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
                    "Read SKILL.md via resources/read (jlc-fab-verify://skill/SKILL.md) and always verify "
                    "PCB fabrication packages before board order in strictly read-only mode."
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
            with contextlib.redirect_stdout(sys.stderr):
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
