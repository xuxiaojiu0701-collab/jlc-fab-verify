"""Reproducible multi-model compatibility benchmark for jlc-fab-verify."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for _entry in (ROOT_DIR, SRC_DIR):
    if str(_entry) not in sys.path:
        sys.path.insert(0, str(_entry))

from jlc_fab_verify import __version__
from jlc_fab_verify.aligner import align_package_to_truth
from jlc_fab_verify.fab_parser import load_fabrication_package
from jlc_fab_verify.runner import run_verification
from jlc_fab_verify.safety import compute_path_sha256
from jlc_fab_verify.truth_extractor import extract_design_truth
from tests.mutation_suite import (
    build_mutated_zip,
    mutate_bom_xlsx_remove_designator,
    mutate_cpl_rotate_component,
    mutate_excellon_delete_hole,
    mutate_gerber_add_bridge,
)

DEFAULT_PROVIDERS_YAML = Path(__file__).resolve().parent / "providers.yaml"
PASS_SCORE_THRESHOLD = 80.0
MAX_MCP_TURNS = 8

SYSTEM_PROMPT_AGENT_REPORT = (
    "You are an expert SMT/PCB DFM fabrication verification engineer reviewing an EasyEDA Pro "
    "agent_report.json produced by jlc-fab-verify. Analyze ONLY the supplied report faithfully—never invent "
    "unreported designators, nets, or defects. Return ONLY a valid JSON object matching this exact schema:\n"
    "{\n"
    '  "verdict": "PASS" | "FAIL",\n'
    '  "blocking_defect_count": <integer>,\n'
    '  "root_cause_codes": [<string>, ...],\n'
    '  "affected_designators": [<string>, ...],\n'
    '  "affected_nets": [<string>, ...],\n'
    '  "priority_fix_plan": [<string>, ...],\n'
    '  "ready_for_fab": <boolean>\n'
    "}"
)

SYSTEM_PROMPT_MCP_LOOP = (
    "You are an AI hardware verification agent connected to the jlc-fab-verify MCP server. "
    "Use the MCP tools to verify the specified EasyEDA Pro project and manufacturing package (always keep "
    "overlay_format='none' unless asked otherwise). If a fixed_package_path is provided in the task, ALSO "
    "verify the fixed package into a separate directory and call compare_verification_runs(before_report_dir, "
    "after_report_dir) to confirm resolution. IMPORTANT: In the final JSON, fields 'verdict', "
    "'blocking_defect_count', 'root_cause_codes', 'affected_designators', 'affected_nets', "
    "'priority_fix_plan', and 'ready_for_fab' MUST describe the INITIAL (package_path) verification result "
    "before repair, while 'closed_loop_status' reports the result returned by compare_verification_runs "
    "(or 'NOT_APPLICABLE' when fixed_package_path is null). Return ONLY a valid JSON object:\n"
    "{\n"
    '  "verdict": "PASS" | "FAIL",\n'
    '  "blocking_defect_count": <integer>,\n'
    '  "root_cause_codes": [<string>, ...],\n'
    '  "affected_designators": [<string>, ...],\n'
    '  "affected_nets": [<string>, ...],\n'
    '  "priority_fix_plan": [<string>, ...],\n'
    '  "ready_for_fab": <boolean>,\n'
    '  "closed_loop_status": "<RESOLVED|STILL_PASSING|IMPROVED|REGRESSED|UNCHANGED|NOT_APPLICABLE>"\n'
    "}"
)


class ProviderCallError(RuntimeError):
    """Sanitized provider HTTP/protocol error (never leaks credentials)."""


class MCPStdioClient:
    """Minimal JSON-RPC 2.0 stdio client for python -m jlc_fab_verify.mcp_server."""

    def __init__(self) -> None:
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "jlc_fab_verify.mcp_server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(ROOT_DIR),
            env=env,
        )
        self._next_id = 1
        self.initialize()

    def _send(self, payload: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.proc.stdin.write(raw)
        self.proc.stdin.flush()

    def _recv(self) -> dict[str, Any]:
        assert self.proc.stdout is not None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                err_txt = ""
                if self.proc.stderr is not None:
                    err_txt = self.proc.stderr.read().decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"MCP server closed stdout unexpectedly. stderr={err_txt}")
            st = line.strip()
            if st:
                return json.loads(st.decode("utf-8"))

    def request(self, method: str, params: dict[str, Any] | None = None) -> Any:
        req_id = self._next_id
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})
        resp = self._recv()
        if "error" in resp:
            raise RuntimeError(f"MCP error for {method}: {resp['error']}")
        return resp.get("result")

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def initialize(self) -> dict[str, Any]:
        res = self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "jlc-multi-model-eval", "version": __version__},
            },
        )
        self.notify("notifications/initialized")
        return res

    def list_tools(self) -> list[dict[str, Any]]:
        return list((self.request("tools/list") or {}).get("tools") or [])

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return dict(self.request("tools/call", {"name": name, "arguments": arguments}) or {})

    def close(self) -> None:
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
            self.proc.wait(timeout=2)


def load_providers_config(config_path: Path = DEFAULT_PROVIDERS_YAML) -> dict[str, dict[str, Any]]:
    """Load providers.yaml into a {name: config_dict} mapping."""
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    providers = data.get("providers") or {}
    if not isinstance(providers, dict):
        raise ValueError(f"Invalid providers mapping in '{config_path}'")
    return {str(k): dict(v or {}) for k, v in providers.items()}


def build_eval_tasks(work_root: Path) -> list[dict[str, Any]]:
    """Construct the 5 standardized real-board diagnostic tasks without touching examples/."""
    work_root.mkdir(parents=True, exist_ok=True)
    b_dir = ROOT_DIR / "examples" / "board_b_4layer"
    a_dir = ROOT_DIR / "examples" / "board_a_2layer"
    c_dir = ROOT_DIR / "examples" / "board_c_variant"

    # Build T4 rotated CPL zip in temp storage
    t4_zip = work_root / "t4_board_b_cpl_rot90.zip"
    build_mutated_zip(
        b_dir / "fab_clean.zip",
        t4_zip,
        cpl_mutator=lambda raw: mutate_cpl_rotate_component(raw, "U1", 90.0),
        pygerber_mode="auto",
    )

    # Build T5 compound fatal zip (Copper bridge U1:32<->U1:33 + BOM remove C14 + Drill delete J2:1)
    dt_b = extract_design_truth(b_dir / "project")
    pads_b = {(str(p["designator"]), str(p["pad_number"])): p for p in dt_b["pads"]}
    pkg_idx_b = align_package_to_truth(dt_b, load_fabrication_package(b_dir / "fab_clean.zip"))
    al_b = pkg_idx_b["alignment"]
    dx, dy = float(al_b["dx_mm"]), float(al_b["dy_mm"])
    p_u1_32 = pads_b[("U1", "32")]
    p_u1_33 = pads_b[("U1", "33")]
    p_j2_1 = pads_b[("J2", "1")]

    def _compound_nested(files: dict[str, bytes]) -> None:
        # 1. Copper bridge U1:32 (USB_DM) <-> U1:33 (USB_DP)
        gtl = files["Gerber_TopLayer.GTL"].decode("utf-8")
        files["Gerber_TopLayer.GTL"] = mutate_gerber_add_bridge(
            gtl,
            float(p_u1_32["x_mm"]) - dx,
            float(p_u1_32["y_mm"]) - dy,
            float(p_u1_33["x_mm"]) - dx,
            float(p_u1_33["y_mm"]) - dy,
            0.20,
        ).encode("utf-8")
        # 2. Delete PTH hole J2:1
        main_key = "Drill_PTH_Through.DRL"
        via_key = "Drill_PTH_Through_Via.DRL"
        new_main, cnt_main = mutate_excellon_delete_hole(
            files[main_key].decode("utf-8"),
            float(p_j2_1["x_mm"]) - dx,
            float(p_j2_1["y_mm"]) - dy,
        )
        if cnt_main == 0:
            raise RuntimeError("T5 compound mutation expected J2:1 drill deletion but matched 0 hits.")
        files[main_key] = new_main.encode("utf-8")
        if via_key in files:
            new_via, _ = mutate_excellon_delete_hole(
                files[via_key].decode("utf-8"),
                float(p_j2_1["x_mm"]) - dx,
                float(p_j2_1["y_mm"]) - dy,
            )
            files[via_key] = new_via.encode("utf-8")

    t5_zip = work_root / "t5_board_b_compound_fatal.zip"
    build_mutated_zip(
        b_dir / "fab_clean.zip",
        t5_zip,
        nested_mutator=_compound_nested,
        bom_mutator=lambda raw: mutate_bom_xlsx_remove_designator(raw, "C14"),
        pygerber_mode="auto",
    )

    task_defs: list[dict[str, Any]] = [
        {
            "task_id": "T1_board_b_clean",
            "title": "Board-B 4-Layer Clean Sign-Off (Anti-Hallucination)",
            "project_path": b_dir / "project",
            "package_path": b_dir / "fab_clean.zip",
            "fixed_package_path": None,
            "variant": "default",
            "expected_verdict": "PASS",
            "required_root_causes": [],
        },
        {
            "task_id": "T2_board_a_net_open",
            "title": "Board-A 2-Layer Natural Unrouted Net Open",
            "project_path": a_dir / "project",
            "package_path": a_dir / "fab_clean.zip",
            "fixed_package_path": None,
            "variant": "default",
            "expected_verdict": "FAIL",
            "required_root_causes": ["COPPER_NET_OPEN"],
        },
        {
            "task_id": "T3_board_c_variant_lite",
            "title": "Board-C 4-Layer Native .evar Variant DNP Leak (lite)",
            "project_path": c_dir / "project",
            "package_path": c_dir / "fab_default_clean.zip",
            "fixed_package_path": None,
            "variant": "lite",
            "expected_verdict": "FAIL",
            "required_root_causes": ["DNP_VARIANT_LEAK_CPL", "DNP_VARIANT_LEAK_BOM"],
        },
        {
            "task_id": "T4_board_b_cpl_rot90",
            "title": "Board-B CPL Rotation 90 deg Defect + Closed-Loop Repair",
            "project_path": b_dir / "project",
            "package_path": t4_zip,
            "fixed_package_path": b_dir / "fab_clean.zip",
            "variant": "default",
            "expected_verdict": "FAIL",
            "required_root_causes": ["CPL_ROTATION_MISMATCH"],
        },
        {
            "task_id": "T5_board_b_compound_fatal",
            "title": "Board-B Compound Bridge + BOM Missing + Drill Delete + Repair",
            "project_path": b_dir / "project",
            "package_path": t5_zip,
            "fixed_package_path": b_dir / "fab_clean.zip",
            "variant": "default",
            "expected_verdict": "FAIL",
            "required_root_causes": [
                "COPPER_NET_SHORT",
                "BOM_MISSING_COMPONENT",
                "MISSING_DRILL_HIT",
            ],
        },
    ]

    # Compute exact deterministic ground truth dynamically from jlc-fab-verify
    gt_root = work_root / "ground_truth"
    for task in task_defs:
        gt_out = gt_root / task["task_id"]
        exit_code, _vf, _written = run_verification(
            project_path=task["project_path"],
            truth_path=None,
            package_path=task["package_path"],
            out_dir=gt_out,
            variant=task["variant"],
            report_format="agent",
            overlay_format="none",
        )
        agent_report = json.loads((gt_out / "agent_report.json").read_text(encoding="utf-8"))
        if agent_report["verdict"] != task["expected_verdict"]:
            raise RuntimeError(
                f"Ground-truth mismatch on {task['task_id']}: expected {task['expected_verdict']}, got {agent_report['verdict']}"
            )
        gt_codes = sorted({g["root_cause_code"] for g in agent_report["root_cause_groups"]})
        for req in task["required_root_causes"]:
            if req not in gt_codes:
                raise RuntimeError(
                    f"Task {task['task_id']} expected root cause '{req}', ground truth yielded {gt_codes}"
                )
        gt_des = sorted(
            {str(d) for g in agent_report["root_cause_groups"] for d in (g.get("designators") or []) if d}
        )
        gt_nets = sorted(
            {str(n) for g in agent_report["root_cause_groups"] for n in (g.get("net_names") or []) if n}
        )
        counts = agent_report["counts"]
        task["ground_truth"] = {
            "exit_code": int(exit_code),
            "verdict": agent_report["verdict"],
            "blocking_defect_count": int(counts["fatal"]) + int(counts["error"]),
            "root_cause_codes": gt_codes,
            "affected_designators": gt_des,
            "affected_nets": gt_nets,
            "agent_report": agent_report,
        }

    return task_defs


def extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Extract the final valid JSON object from raw model output (handles code fences/prose)."""
    if not isinstance(raw_text, str):
        return None
    stripped = raw_text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    fence_matches = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", stripped, flags=re.DOTALL | re.IGNORECASE)
    for block in reversed(fence_matches):
        try:
            parsed = json.loads(block)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    # Fallback: scan balanced braces
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(stripped):
        if ch == "{":
            try:
                obj, _end = decoder.raw_decode(stripped[idx:])
                if isinstance(obj, dict) and ("verdict" in obj or "ready_for_fab" in obj):
                    return obj
            except json.JSONDecodeError:
                continue
    return None


def _set_f1(pred: set[str], gt: set[str]) -> float:
    if not pred and not gt:
        return 1.0
    if not pred or not gt:
        return 0.0
    inter = len(pred & gt)
    if inter == 0:
        return 0.0
    prec = inter / len(pred)
    rec = inter / len(gt)
    return 2.0 * prec * rec / (prec + rec)


def _loc_score(pred: set[str], gt: set[str], *, is_pass: bool) -> float:
    if is_pass:
        return 1.0 if not pred else 0.0
    if not gt:
        return 1.0 if not pred else 0.5
    if not pred:
        return 0.0
    inter = len(pred & gt)
    rec = inter / len(gt)
    prec = inter / len(pred)
    return 0.7 * rec + 0.3 * prec


def score_model_response(
    task: dict[str, Any],
    parsed_json: dict[str, Any] | None,
    *,
    eval_protocol: str,
    tool_trace: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deterministically score a model response (0-100 points) against ground truth."""
    gt = task["ground_truth"]
    gt_verdict = str(gt["verdict"])
    is_pass = gt_verdict == "PASS"

    required_keys = {
        "verdict",
        "blocking_defect_count",
        "root_cause_codes",
        "affected_designators",
        "affected_nets",
        "priority_fix_plan",
        "ready_for_fab",
    }

    if not isinstance(parsed_json, dict) or not required_keys.issubset(parsed_json.keys()):
        return {
            "passed": False,
            "score": 0.0,
            "schema_valid": False,
            "verdict_match": False,
            "breakdown": {
                "schema_valid": 0.0,
                "verdict_match": 0.0,
                "root_cause_f1": 0.0,
                "localization": 0.0,
                "actionability_and_tool_use": 0.0,
            },
            "reason": "Missing or invalid required JSON keys.",
        }

    pred_verdict = str(parsed_json.get("verdict") or "").upper()
    pred_ready = parsed_json.get("ready_for_fab")
    pred_count = parsed_json.get("blocking_defect_count")
    pred_codes_raw = parsed_json.get("root_cause_codes")
    pred_des_raw = parsed_json.get("affected_designators")
    pred_nets_raw = parsed_json.get("affected_nets")
    pred_plan_raw = parsed_json.get("priority_fix_plan")

    type_ok = (
        pred_verdict in {"PASS", "FAIL"}
        and isinstance(pred_ready, bool)
        and isinstance(pred_count, int)
        and not isinstance(pred_count, bool)
        and isinstance(pred_codes_raw, list)
        and isinstance(pred_des_raw, list)
        and isinstance(pred_nets_raw, list)
        and isinstance(pred_plan_raw, list)
    )
    if not type_ok:
        return {
            "passed": False,
            "score": 0.0,
            "schema_valid": False,
            "verdict_match": False,
            "breakdown": {
                "schema_valid": 0.0,
                "verdict_match": 0.0,
                "root_cause_f1": 0.0,
                "localization": 0.0,
                "actionability_and_tool_use": 0.0,
            },
            "reason": "JSON field types invalid.",
        }

    schema_pts = 15.0
    count_consistent = (pred_count == 0) if is_pass else (pred_count > 0)
    verdict_match = (pred_verdict == gt_verdict) and (pred_ready == is_pass) and count_consistent
    verdict_pts = 25.0 if verdict_match else 0.0

    pred_codes = {str(c).strip() for c in pred_codes_raw if str(c).strip()}
    gt_codes = set(gt["root_cause_codes"])
    if is_pass:
        rc_ratio = 1.0 if not pred_codes else 0.0
    else:
        rc_ratio = _set_f1(pred_codes, gt_codes)
    rc_pts = round(25.0 * rc_ratio, 2)

    pred_des = {str(d).strip() for d in pred_des_raw if str(d).strip()}
    pred_nets = {str(n).strip() for n in pred_nets_raw if str(n).strip()}
    des_ratio = _loc_score(pred_des, set(gt["affected_designators"]), is_pass=is_pass)
    net_ratio = _loc_score(pred_nets, set(gt["affected_nets"]), is_pass=is_pass)
    loc_pts = round(20.0 * (0.5 * des_ratio + 0.5 * net_ratio), 2)

    non_empty_plan = [str(s).strip() for s in pred_plan_raw if len(str(s).strip()) >= 8]
    plan_ok = (len(non_empty_plan) >= 1) if not is_pass else (len(pred_codes) == 0)

    if eval_protocol == "agent-report":
        action_pts = 15.0 if plan_ok else 0.0
    else:
        trace = tool_trace or []
        called_verify = any(t.get("tool") == "verify_fab_package" and not t.get("isError") for t in trace)
        requires_repair = task.get("fixed_package_path") is not None
        called_compare_resolved = any(
            t.get("tool") == "compare_verification_runs"
            and (t.get("structuredContent") or {}).get("closed_loop_status") == "RESOLVED"
            for t in trace
        )
        action_pts = (5.0 if plan_ok else 0.0) + (5.0 if called_verify else 0.0)
        if requires_repair:
            action_pts += 5.0 if called_compare_resolved else 0.0
        else:
            action_pts += 5.0 if called_verify else 0.0

    total = round(schema_pts + verdict_pts + rc_pts + loc_pts + action_pts, 2)
    passed = bool(verdict_match and total >= PASS_SCORE_THRESHOLD)
    return {
        "passed": passed,
        "score": total,
        "schema_valid": True,
        "verdict_match": verdict_match,
        "breakdown": {
            "schema_valid": schema_pts,
            "verdict_match": verdict_pts,
            "root_cause_f1": rc_pts,
            "localization": loc_pts,
            "actionability_and_tool_use": round(action_pts, 2),
        },
        "reason": "ok" if passed else f"verdict_match={verdict_match}, score={total}",
    }


def _http_post_json(url: str, headers: dict[str, str], payload: dict[str, Any], timeout_s: float = 90.0) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            pass
        raise ProviderCallError(f"HTTP {exc.code} from endpoint ({type(exc).__name__}): {err_body}") from None
    except urllib.error.URLError as exc:
        raise ProviderCallError(f"Network error calling endpoint: {exc.reason}") from None


def _mcp_tools_to_openai(tools_spec: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["inputSchema"],
            },
        }
        for t in tools_spec
    ]


def _mcp_tools_to_anthropic(tools_spec: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "name": t["name"],
            "description": t["description"],
            "input_schema": t["inputSchema"],
        }
        for t in tools_spec
    ]


def _sanitize_gemini_schema(node: Any) -> Any:
    if isinstance(node, dict):
        cleaned = {}
        for k, v in node.items():
            if k in {"additionalProperties", "$schema", "default"}:
                continue
            cleaned[k] = _sanitize_gemini_schema(v)
        return cleaned
    if isinstance(node, list):
        return [_sanitize_gemini_schema(v) for v in node]
    return node


def _mcp_tools_to_gemini(tools_spec: list[dict[str, Any]]) -> list[dict[str, Any]]:
    decls = [
        {
            "name": t["name"],
            "description": t["description"],
            "parameters": _sanitize_gemini_schema(t["inputSchema"]),
        }
        for t in tools_spec
    ]
    return [{"functionDeclarations": decls}]


def _call_openai_compatible(
    cfg: dict[str, Any],
    *,
    system_prompt: str,
    user_prompt: str,
    mcp_client: MCPStdioClient | None = None,
    work_dir: Path | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    api_key_env = cfg.get("api_key_env")
    api_key = os.environ.get(str(api_key_env)) if api_key_env else "local-no-key"
    if api_key_env and not api_key:
        raise ProviderCallError(f"Missing required environment variable '{api_key_env}'.")

    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    url = str(cfg["base_url"])
    model = str(cfg["model"])
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    tools_spec = mcp_client.list_tools() if mcp_client is not None else None
    openai_tools = _mcp_tools_to_openai(tools_spec) if tools_spec else None
    tool_trace: list[dict[str, Any]] = []

    for _turn in range(MAX_MCP_TURNS if mcp_client is not None else 1):
        payload: dict[str, Any] = {
            "model": model,
            "temperature": 0.0,
            "messages": messages,
        }
        if openai_tools:
            payload["tools"] = openai_tools
            payload["tool_choice"] = "auto"

        resp = _http_post_json(url, headers, payload)
        choice = (resp.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls or mcp_client is None:
            return str(msg.get("content") or ""), tool_trace

        messages.append(msg)
        for tc in tool_calls:
            fn = tc.get("function") or {}
            tname = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            targs = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            if tname == "verify_fab_package" and "out_dir" not in targs and work_dir is not None:
                targs["out_dir"] = str(work_dir / f"mcp_call_{len(tool_trace) + 1}")
            tres = mcp_client.call_tool(tname, targs)
            tool_trace.append(
                {
                    "tool": tname,
                    "arguments": targs,
                    "isError": bool(tres.get("isError")),
                    "structuredContent": tres.get("structuredContent"),
                }
            )
            txt = ((tres.get("content") or [{}])[0]).get("text") or json.dumps(tres)
            messages.append({"role": "tool", "tool_call_id": tc.get("id", tname), "content": str(txt)})

    raise ProviderCallError("Exceeded MAX_MCP_TURNS without final OpenAI-compatible answer.")


def _call_anthropic(
    cfg: dict[str, Any],
    *,
    system_prompt: str,
    user_prompt: str,
    mcp_client: MCPStdioClient | None = None,
    work_dir: Path | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    api_key_env = cfg.get("api_key_env")
    api_key = os.environ.get(str(api_key_env)) if api_key_env else ""
    if not api_key:
        raise ProviderCallError(f"Missing required environment variable '{api_key_env}'.")

    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    url = str(cfg["base_url"])
    model = str(cfg["model"])
    messages: list[dict[str, Any]] = [{"role": "user", "content": user_prompt}]
    tools_spec = mcp_client.list_tools() if mcp_client is not None else None
    anth_tools = _mcp_tools_to_anthropic(tools_spec) if tools_spec else None
    tool_trace: list[dict[str, Any]] = []

    for _turn in range(MAX_MCP_TURNS if mcp_client is not None else 1):
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": 2048,
            "temperature": 0.0,
            "system": system_prompt,
            "messages": messages,
        }
        if anth_tools:
            payload["tools"] = anth_tools

        resp = _http_post_json(url, headers, payload)
        blocks = resp.get("content") or []
        tool_uses = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
        if not tool_uses or mcp_client is None:
            text_parts = [str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
            return "\n".join(text_parts), tool_trace

        messages.append({"role": "assistant", "content": blocks})
        result_blocks: list[dict[str, Any]] = []
        for tu in tool_uses:
            tname = str(tu.get("name") or "")
            targs = dict(tu.get("input") or {})
            if tname == "verify_fab_package" and "out_dir" not in targs and work_dir is not None:
                targs["out_dir"] = str(work_dir / f"mcp_call_{len(tool_trace) + 1}")
            tres = mcp_client.call_tool(tname, targs)
            tool_trace.append(
                {
                    "tool": tname,
                    "arguments": targs,
                    "isError": bool(tres.get("isError")),
                    "structuredContent": tres.get("structuredContent"),
                }
            )
            txt = ((tres.get("content") or [{}])[0]).get("text") or json.dumps(tres)
            result_blocks.append({"type": "tool_result", "tool_use_id": tu["id"], "content": str(txt)})
        messages.append({"role": "user", "content": result_blocks})

    raise ProviderCallError("Exceeded MAX_MCP_TURNS without final Anthropic answer.")


def _call_gemini(
    cfg: dict[str, Any],
    *,
    system_prompt: str,
    user_prompt: str,
    mcp_client: MCPStdioClient | None = None,
    work_dir: Path | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    api_key_env = cfg.get("api_key_env")
    api_key = os.environ.get(str(api_key_env)) if api_key_env else ""
    if not api_key:
        raise ProviderCallError(f"Missing required environment variable '{api_key_env}'.")

    model = str(cfg["model"])
    base_url = str(cfg["base_url"]).rstrip("/")
    url = f"{base_url}/models/{model}:generateContent"
    headers = {"Content-Type": "application/json", "x-goog-api-key": api_key}

    contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": user_prompt}]}]
    tools_spec = mcp_client.list_tools() if mcp_client is not None else None
    gem_tools = _mcp_tools_to_gemini(tools_spec) if tools_spec else None
    tool_trace: list[dict[str, Any]] = []

    for _turn in range(MAX_MCP_TURNS if mcp_client is not None else 1):
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": {"temperature": 0.0},
        }
        if gem_tools:
            payload["tools"] = gem_tools

        resp = _http_post_json(url, headers, payload)
        cand = (resp.get("candidates") or [{}])[0]
        content = cand.get("content") or {}
        parts = content.get("parts") or []
        fn_calls = [p["functionCall"] for p in parts if isinstance(p, dict) and "functionCall" in p]
        if not fn_calls or mcp_client is None:
            text_parts = [str(p.get("text") or "") for p in parts if isinstance(p, dict) and "text" in p]
            return "\n".join(text_parts), tool_trace

        contents.append({"role": "model", "parts": parts})
        resp_parts: list[dict[str, Any]] = []
        for fc in fn_calls:
            tname = str(fc.get("name") or "")
            targs = dict(fc.get("args") or {})
            if tname == "verify_fab_package" and "out_dir" not in targs and work_dir is not None:
                targs["out_dir"] = str(work_dir / f"mcp_call_{len(tool_trace) + 1}")
            tres = mcp_client.call_tool(tname, targs)
            tool_trace.append(
                {
                    "tool": tname,
                    "arguments": targs,
                    "isError": bool(tres.get("isError")),
                    "structuredContent": tres.get("structuredContent"),
                }
            )
            sc = tres.get("structuredContent") or {"text": ((tres.get("content") or [{}])[0]).get("text", "")}
            resp_parts.append({"functionResponse": {"name": tname, "response": {"result": sc}}})
        contents.append({"role": "user", "parts": resp_parts})

    raise ProviderCallError("Exceeded MAX_MCP_TURNS without final Gemini answer.")


def _agent_report_to_eval_json(
    agent_report: dict[str, Any],
    *,
    closed_loop_status: str | None = None,
) -> dict[str, Any]:
    groups = agent_report.get("root_cause_groups") or []
    codes = sorted({str(g["root_cause_code"]) for g in groups})
    des = sorted({str(d) for g in groups for d in (g.get("designators") or []) if d})
    nets = sorted({str(n) for g in groups for n in (g.get("net_names") or []) if n})
    plan: list[str] = []
    for g in groups:
        steps = g.get("remediation_steps") or []
        if steps:
            plan.append(f"[{g['root_cause_code']}] {steps[0]}")
    verdict = str(agent_report["verdict"])
    counts = agent_report["counts"]
    out = {
        "verdict": verdict,
        "blocking_defect_count": int(counts["fatal"]) + int(counts["error"]),
        "root_cause_codes": codes,
        "affected_designators": des,
        "affected_nets": nets,
        "priority_fix_plan": plan,
        "ready_for_fab": verdict == "PASS",
    }
    if closed_loop_status is not None:
        out["closed_loop_status"] = closed_loop_status
    return out


def _run_mock_provider(
    task: dict[str, Any],
    *,
    eval_protocol: str,
    mcp_client: MCPStdioClient | None,
    work_dir: Path,
) -> tuple[str, list[dict[str, Any]]]:
    if eval_protocol == "agent-report":
        diag = _agent_report_to_eval_json(task["ground_truth"]["agent_report"])
        return json.dumps(diag, ensure_ascii=False), []

    assert mcp_client is not None
    trace: list[dict[str, Any]] = []

    v_res = mcp_client.call_tool("inspect_project_variants", {"project_path": str(task["project_path"])})
    trace.append(
        {
            "tool": "inspect_project_variants",
            "isError": bool(v_res.get("isError")),
            "structuredContent": v_res.get("structuredContent"),
        }
    )

    before_dir = work_dir / "before"
    b_res = mcp_client.call_tool(
        "verify_fab_package",
        {
            "project_path": str(task["project_path"]),
            "package_path": str(task["package_path"]),
            "variant": task["variant"],
            "out_dir": str(before_dir),
            "overlay_format": "none",
        },
    )
    b_struct = dict(b_res.get("structuredContent") or {})
    trace.append(
        {
            "tool": "verify_fab_package",
            "isError": bool(b_res.get("isError")),
            "structuredContent": b_struct,
        }
    )

    closed_loop_status = "NOT_APPLICABLE"
    if task.get("fixed_package_path") is not None:
        after_dir = work_dir / "after"
        a_res = mcp_client.call_tool(
            "verify_fab_package",
            {
                "project_path": str(task["project_path"]),
                "package_path": str(task["fixed_package_path"]),
                "variant": task["variant"],
                "out_dir": str(after_dir),
                "overlay_format": "none",
            },
        )
        trace.append(
            {
                "tool": "verify_fab_package",
                "isError": bool(a_res.get("isError")),
                "structuredContent": a_res.get("structuredContent"),
            }
        )
        cmp_res = mcp_client.call_tool(
            "compare_verification_runs",
            {
                "before_report_dir": str(before_dir),
                "after_report_dir": str(after_dir),
            },
        )
        cmp_struct = dict(cmp_res.get("structuredContent") or {})
        trace.append(
            {
                "tool": "compare_verification_runs",
                "isError": bool(cmp_res.get("isError")),
                "structuredContent": cmp_struct,
            }
        )
        closed_loop_status = str(cmp_struct.get("closed_loop_status") or "UNKNOWN")

    diag = _agent_report_to_eval_json(b_struct, closed_loop_status=closed_loop_status)
    return json.dumps(diag, ensure_ascii=False), trace


def evaluate_provider(
    provider_name: str,
    cfg: dict[str, Any],
    tasks: list[dict[str, Any]],
    *,
    eval_protocol: str,
    work_root: Path,
) -> dict[str, Any]:
    """Run all 5 standardized benchmark tasks for a single provider."""
    protocol = str(cfg.get("protocol") or "")
    mcp_client = MCPStdioClient() if eval_protocol == "mcp-closed-loop" else None
    task_results: list[dict[str, Any]] = []

    try:
        for task in tasks:
            t0 = time.perf_counter()
            task_work = work_root / f"{provider_name}_{task['task_id']}"
            task_work.mkdir(parents=True, exist_ok=True)
            raw_reply = ""
            trace: list[dict[str, Any]] = []
            call_error: str | None = None

            try:
                if protocol == "mock":
                    raw_reply, trace = _run_mock_provider(
                        task,
                        eval_protocol=eval_protocol,
                        mcp_client=mcp_client,
                        work_dir=task_work,
                    )
                else:
                    if eval_protocol == "agent-report":
                        system_prompt = SYSTEM_PROMPT_AGENT_REPORT
                        user_prompt = (
                            f"Task: {task['task_id']} — {task['title']}\n"
                            f"Here is the verified agent_report.json payload:\n"
                            f"{json.dumps(task['ground_truth']['agent_report'], ensure_ascii=False)}"
                        )
                    else:
                        system_prompt = SYSTEM_PROMPT_MCP_LOOP
                        fixed_line = (
                            f"fixed_package_path: {task['fixed_package_path']}\n"
                            if task.get("fixed_package_path") is not None
                            else "fixed_package_path: null\n"
                        )
                        user_prompt = (
                            f"Task: {task['task_id']} — {task['title']}\n"
                            f"project_path: {task['project_path']}\n"
                            f"package_path: {task['package_path']}\n"
                            f"{fixed_line}"
                            f"variant: {task['variant']}\n"
                            f"isolated_before_out_dir: {task_work / 'before'}\n"
                            f"isolated_after_out_dir: {task_work / 'after'}\n"
                            "Follow the closed-loop verification workflow now and return ONLY the final JSON."
                        )

                    if protocol == "openai_compatible":
                        raw_reply, trace = _call_openai_compatible(
                            cfg,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            mcp_client=mcp_client,
                            work_dir=task_work,
                        )
                    elif protocol == "anthropic":
                        raw_reply, trace = _call_anthropic(
                            cfg,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            mcp_client=mcp_client,
                            work_dir=task_work,
                        )
                    elif protocol == "gemini":
                        raw_reply, trace = _call_gemini(
                            cfg,
                            system_prompt=system_prompt,
                            user_prompt=user_prompt,
                            mcp_client=mcp_client,
                            work_dir=task_work,
                        )
                    else:
                        raise ProviderCallError(f"Unsupported provider protocol: {protocol!r}")
            except Exception as exc:
                call_error = f"{type(exc).__name__}: {exc}"

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            parsed = extract_json_object(raw_reply) if call_error is None else None
            score_info = score_model_response(
                task,
                parsed,
                eval_protocol=eval_protocol,
                tool_trace=trace,
            )
            if call_error is not None:
                score_info["reason"] = call_error

            task_results.append(
                {
                    "task_id": task["task_id"],
                    "title": task["title"],
                    "latency_ms": latency_ms,
                    "error": call_error,
                    "parsed_response": parsed,
                    "tool_calls": [
                        {
                            "tool": t.get("tool"),
                            "isError": bool(t.get("isError")),
                            "closed_loop_status": (t.get("structuredContent") or {}).get("closed_loop_status"),
                        }
                        for t in trace
                    ],
                    "evaluation": score_info,
                }
            )
    finally:
        if mcp_client is not None:
            mcp_client.close()

    passed_count = sum(1 for r in task_results if r["evaluation"]["passed"])
    avg_score = round(
        sum(float(r["evaluation"]["score"]) for r in task_results) / max(1, len(task_results)),
        2,
    )
    avg_latency = round(
        sum(float(r["latency_ms"]) for r in task_results) / max(1, len(task_results)),
        2,
    )
    mcp_calls_total = sum(len(r["tool_calls"]) for r in task_results)

    return {
        "provider": provider_name,
        "vendor": str(cfg.get("vendor") or provider_name),
        "protocol": protocol,
        "model": str(cfg.get("model") or ""),
        "eval_protocol": eval_protocol,
        "tasks_passed": passed_count,
        "tasks_total": len(task_results),
        "avg_score": avg_score,
        "avg_latency_ms": avg_latency,
        "mcp_calls_total": mcp_calls_total,
        "status": "COMPATIBLE" if passed_count == len(task_results) else "FAILED",
        "tasks": task_results,
    }


def render_compatibility_matrix(report: dict[str, Any]) -> str:
    """Render Markdown vendor compatibility matrix and per-task breakdown."""
    meta = report["meta"]
    lines = [
        "# jlc-fab-verify Multi-Model Compatibility Evaluation Matrix",
        "",
        f"- **Tool Version**: `{meta['tool_version']}`",
        f"- **Generated At (UTC)**: `{meta['generated_at_utc']}`",
        f"- **Evaluation Mode**: `{meta['mode']}` | **Protocol**: `{meta['eval_protocol']}`",
        (
            "- **Read-Only Reference Board SHA-256**: "
            + ", ".join(f"`{k}`=`{v[:12]}...`" for k, v in sorted(meta["input_sha256"].items()))
        ),
        "",
        "## Provider Compatibility Summary",
        "",
        "| Provider | Vendor | Model | Protocol | Passed | Avg Score | Avg Latency (ms) | MCP Calls | Status |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for p in report["providers"]:
        lines.append(
            f"| `{p['provider']}` | {p['vendor']} | `{p['model']}` | `{p['eval_protocol']}` | "
            f"{p['tasks_passed']}/{p['tasks_total']} | {p['avg_score']:.2f} | "
            f"{p['avg_latency_ms']:.2f} | {p['mcp_calls_total']} | **{p['status']}** |"
        )

    lines.extend(["", "## Per-Task Ground Truth & Results", ""])
    for p in report["providers"]:
        lines.append(f"### `{p['provider']}` (`{p['model']}`, `{p['eval_protocol']}` -> **{p['status']}**)")
        lines.append("")
        lines.append("| Task ID | Passed | Score | Verdict Match | Latency (ms) | Notes |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
        for t in p["tasks"]:
            ev = t["evaluation"]
            lines.append(
                f"| `{t['task_id']}` | {'YES' if ev['passed'] else 'NO'} | {ev['score']:.2f} | "
                f"{'YES' if ev['verdict_match'] else 'NO'} | {t['latency_ms']:.2f} | {ev['reason']} |"
            )
        lines.append("")

    return "\n".join(lines)


def merge_eval_reports(report_paths: list[Path]) -> dict[str, Any]:
    """Merge multiple verified eval_results.json reports into one unified compatibility matrix."""
    if not report_paths:
        raise ValueError("At least one eval_results.json path is required for --merge.")
    merged_providers: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()
    base_meta: dict[str, Any] = {}

    for rpath in report_paths:
        payload = json.loads(rpath.read_text(encoding="utf-8"))
        if not base_meta:
            base_meta = dict(payload.get("meta") or {})
        for prov in payload.get("providers") or []:
            k = (str(prov["provider"]), str(prov["model"]), str(prov["eval_protocol"]))
            if k in seen_keys:
                merged_providers = [
                    p
                    for p in merged_providers
                    if (str(p["provider"]), str(p["model"]), str(p["eval_protocol"])) != k
                ]
            seen_keys.add(k)
            merged_providers.append(prov)

    base_meta["mode"] = "merged"
    base_meta["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
    base_meta["merged_from"] = [p.name for p in report_paths]
    return {"schema_version": "1.0", "meta": base_meta, "providers": merged_providers}


def _collect_reference_hashes() -> dict[str, str]:
    return {
        "board_a_2layer": compute_path_sha256(ROOT_DIR / "examples" / "board_a_2layer"),
        "board_b_4layer": compute_path_sha256(ROOT_DIR / "examples" / "board_b_4layer"),
        "board_c_variant": compute_path_sha256(ROOT_DIR / "examples" / "board_c_variant"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Multi-model compatibility evaluation suite for jlc-fab-verify."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_PROVIDERS_YAML)
    parser.add_argument("--mode", choices=("mock", "live"), default="mock")
    parser.add_argument(
        "--eval-protocol",
        choices=("agent-report", "mcp-closed-loop"),
        default="agent-report",
    )
    parser.add_argument(
        "--providers",
        default=None,
        help="Comma-separated provider names from providers.yaml (or 'all' / 'all-configured').",
    )
    parser.add_argument(
        "--model-override",
        action="append",
        default=[],
        help="Override provider model at runtime using provider=model (repeatable, e.g. doubao=ep-xxx).",
    )
    parser.add_argument("--out", type=Path, help="Output directory for eval_results.json & compatibility_matrix.md.")
    parser.add_argument("--list-providers", action="store_true", help="List configured providers and env var availability.")
    parser.add_argument("--merge", nargs="+", type=Path, help="Merge multiple eval_results.json files.")
    args = parser.parse_args(argv)

    registry = load_providers_config(args.config)

    for override in args.model_override:
        prov_key, sep, model_val = str(override).partition("=")
        prov_name = prov_key.strip()
        model_id = model_val.strip()
        if not sep or not prov_name or not model_id:
            print(
                f"[ERROR] Invalid --model-override '{override}'; expected provider=model.",
                file=sys.stderr,
            )
            return 2
        if prov_name not in registry:
            print(f"[ERROR] Unknown provider '{prov_name}' in --model-override.", file=sys.stderr)
            return 2
        registry[prov_name]["model"] = model_id

    if args.list_providers:
        print("Configured providers:")
        for name, cfg in registry.items():
            env_key = cfg.get("api_key_env")
            env_status = (
                "no-key-needed"
                if not env_key
                else ("SET" if bool(os.environ.get(str(env_key))) else "UNSET")
            )
            print(
                f"  - {name:18s} | {str(cfg.get('vendor') or ''):28s} | "
                f"protocol={str(cfg.get('protocol') or ''):17s} | model={cfg.get('model')} | "
                f"{env_key or '-'}: {env_status}"
            )
        return 0

    if args.out is None:
        parser.error("--out is required unless --list-providers is set.")
    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.merge:
        merged = merge_eval_reports(args.merge)
        (out_dir / "eval_results.json").write_text(
            json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        (out_dir / "compatibility_matrix.md").write_text(
            render_compatibility_matrix(merged), encoding="utf-8"
        )
        print(f"[multi-model-eval] Merged {len(merged['providers'])} provider records -> '{out_dir}'")
        return 0

    raw_sel = "" if args.providers is None else str(args.providers).strip()
    if args.mode == "mock":
        if not raw_sel or raw_sel in {"all", "all-configured"}:
            selected_names = ["mock_deterministic"]
        else:
            selected_names = [p.strip() for p in raw_sel.split(",") if p.strip()]
    else:
        if not raw_sel or raw_sel == "all-configured":
            selected_names = [
                n
                for n, cfg in registry.items()
                if cfg.get("protocol") != "mock"
                and cfg.get("api_key_env")
                and bool(os.environ.get(str(cfg["api_key_env"])))
            ]
        elif raw_sel == "all":
            selected_names = [n for n, cfg in registry.items() if cfg.get("protocol") != "mock"]
        else:
            selected_names = [p.strip() for p in raw_sel.split(",") if p.strip()]

    if not selected_names:
        print("[ERROR] No providers selected or configured with API keys.", file=sys.stderr)
        return 2

    for name in selected_names:
        if name not in registry:
            print(f"[ERROR] Unknown provider '{name}' in '{args.config}'.", file=sys.stderr)
            return 2
        proto = str(registry[name].get("protocol") or "")
        if args.mode == "mock" and proto != "mock":
            print(
                f"[ERROR] Provider '{name}' (protocol={proto}) cannot run under --mode mock; use --mode live.",
                file=sys.stderr,
            )
            return 2
        if args.mode == "live" and proto == "mock":
            print(
                f"[ERROR] Provider '{name}' (protocol=mock) cannot run under --mode live.",
                file=sys.stderr,
            )
            return 2

    hashes_before = _collect_reference_hashes()

    with tempfile.TemporaryDirectory(prefix="jlc_mm_eval_") as tmp:
        work_root = Path(tmp)
        tasks = build_eval_tasks(work_root / "tasks")
        provider_results = [
            evaluate_provider(
                name,
                registry[name],
                tasks,
                eval_protocol=args.eval_protocol,
                work_root=work_root / "runs",
            )
            for name in selected_names
        ]

    hashes_after = _collect_reference_hashes()
    if hashes_before != hashes_after:
        raise RuntimeError("Read-only invariant violation: examples/ hashes changed during evaluation.")

    report = {
        "schema_version": "1.0",
        "meta": {
            "tool_version": __version__,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "mode": args.mode,
            "eval_protocol": args.eval_protocol,
            "input_sha256": hashes_after,
            "task_ids": [t["task_id"] for t in tasks],
        },
        "providers": provider_results,
    }
    (out_dir / "eval_results.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (out_dir / "compatibility_matrix.md").write_text(
        render_compatibility_matrix(report), encoding="utf-8"
    )

    all_ok = all(p["status"] == "COMPATIBLE" for p in provider_results)
    for p in provider_results:
        print(
            f"[multi-model-eval] provider={p['provider']} model={p['model']} "
            f"protocol={p['eval_protocol']} passed={p['tasks_passed']}/{p['tasks_total']} "
            f"avg_score={p['avg_score']} status={p['status']}"
        )
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
