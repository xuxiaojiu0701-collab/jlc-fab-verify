"""Milestone 3 tests: --report-format agent, jlc-verify-mcp server, SKILL.md, and multi-model benchmark."""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for path_entry in (ROOT_DIR, SRC_DIR):
    if str(path_entry) not in sys.path:
        sys.path.insert(0, str(path_entry))

import validate_contracts
from benchmarks import multi_model_eval
from jlc_fab_verify.agent_report import classify_finding_root_cause, compare_agent_reports
from jlc_fab_verify.cli import main as cli_main
from jlc_fab_verify.exit_codes import EXIT_INPUT_ERROR, EXIT_PASS
from jlc_fab_verify.mcp_server import SKILL_URI, serve_stdio
from jlc_fab_verify.runner import run_verification
from jlc_fab_verify.safety import compute_path_sha256
from tests.mutation_suite import build_mutated_zip, mutate_cpl_rotate_component

BOARD_A_DIR = ROOT_DIR / "examples" / "board_a_2layer"
BOARD_B_DIR = ROOT_DIR / "examples" / "board_b_4layer"
BOARD_C_DIR = ROOT_DIR / "examples" / "board_c_variant"


class TestMilestone3AILoop(unittest.TestCase):
    def test_agent_report_schema_and_grouping_on_real_boards(self) -> None:
        sha_a = compute_path_sha256(BOARD_A_DIR)
        sha_b = compute_path_sha256(BOARD_B_DIR)
        sha_c = compute_path_sha256(BOARD_C_DIR)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Board-B clean -> PASS + compact token efficiency vs raw design_truth.json
            out_b_agent = base / "b_agent"
            code_b, _vf_b, _ = run_verification(
                project_path=BOARD_B_DIR / "project",
                truth_path=None,
                package_path=BOARD_B_DIR / "fab_clean.zip",
                out_dir=out_b_agent,
                report_format="agent",
                overlay_format="none",
            )
            self.assertEqual(code_b, EXIT_PASS)
            b_agent_json = out_b_agent / "agent_report.json"
            self.assertTrue(b_agent_json.is_file())
            self.assertTrue((out_b_agent / "agent_summary.md").is_file())
            self.assertFalse((out_b_agent / "design_truth.json").exists())
            self.assertEqual(validate_contracts.validate_instance("agent_report", b_agent_json), [])
            b_data = json.loads(b_agent_json.read_text(encoding="utf-8"))
            self.assertEqual(b_data["verdict"], "PASS")
            self.assertEqual(b_data["counts"]["total"], 0)
            self.assertEqual(b_data["root_cause_groups"], [])

            out_b_json = base / "b_json"
            run_verification(
                project_path=BOARD_B_DIR / "project",
                truth_path=None,
                package_path=BOARD_B_DIR / "fab_clean.zip",
                out_dir=out_b_json,
                report_format="json",
                overlay_format="none",
            )
            raw_truth_bytes = (out_b_json / "design_truth.json").stat().st_size
            agent_bytes = b_agent_json.stat().st_size
            self.assertLess(agent_bytes * 10, raw_truth_bytes)

            # 2. Board-A 2-layer -> COPPER_NET_OPEN on GND / VCC
            out_a = base / "a_agent"
            run_verification(
                project_path=BOARD_A_DIR / "project",
                truth_path=None,
                package_path=BOARD_A_DIR / "fab_clean.zip",
                out_dir=out_a,
                report_format="agent",
                overlay_format="none",
            )
            a_json = out_a / "agent_report.json"
            self.assertEqual(validate_contracts.validate_instance("agent_report", a_json), [])
            a_data = json.loads(a_json.read_text(encoding="utf-8"))
            self.assertEqual(a_data["verdict"], "FAIL")
            a_codes = {g["root_cause_code"] for g in a_data["root_cause_groups"]}
            self.assertIn("COPPER_NET_OPEN", a_codes)
            open_grp = next(g for g in a_data["root_cause_groups"] if g["root_cause_code"] == "COPPER_NET_OPEN")
            self.assertEqual(set(open_grp["net_names"]), {"GND", "VCC"})

            # 3. Board-C native .evar lite -> DNP_VARIANT_LEAK_CPL + DNP_VARIANT_LEAK_BOM
            out_c = base / "c_agent"
            run_verification(
                project_path=BOARD_C_DIR / "project",
                truth_path=None,
                package_path=BOARD_C_DIR / "fab_default_clean.zip",
                out_dir=out_c,
                variant="lite",
                report_format="agent",
                overlay_format="none",
            )
            c_json = out_c / "agent_report.json"
            self.assertEqual(validate_contracts.validate_instance("agent_report", c_json), [])
            c_data = json.loads(c_json.read_text(encoding="utf-8"))
            self.assertEqual(c_data["verdict"], "FAIL")
            c_codes = {g["root_cause_code"] for g in c_data["root_cause_groups"]}
            self.assertEqual(c_codes, {"DNP_VARIANT_LEAK_CPL", "DNP_VARIANT_LEAK_BOM"})
            all_des = {d for g in c_data["root_cause_groups"] for d in g["designators"]}
            self.assertEqual(all_des, {"C1", "R1", "R2"})

        self.assertEqual(sha_a, compute_path_sha256(BOARD_A_DIR))
        self.assertEqual(sha_b, compute_path_sha256(BOARD_B_DIR))
        self.assertEqual(sha_c, compute_path_sha256(BOARD_C_DIR))

    def test_cli_report_format_agent_and_stdout_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out_dir = base / "cli_agent"
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                code = cli_main(
                    [
                        "--project",
                        str(BOARD_B_DIR / "project"),
                        "--package",
                        str(BOARD_B_DIR / "fab_clean.zip"),
                        "--out",
                        str(out_dir),
                        "--report-format",
                        "agent",
                        "--overlay-format",
                        "none",
                        "--stdout",
                    ]
                )
            self.assertEqual(code, EXIT_PASS)
            parsed = json.loads(stdout_buf.getvalue())
            self.assertEqual(parsed["report_type"], "jlc_fab_verify_agent_report")
            self.assertEqual(parsed["verdict"], "PASS")
            self.assertIn("[jlc-verify] status=pass", stderr_buf.getvalue())
            self.assertEqual(validate_contracts.validate_instance("agent_report", out_dir / "agent_report.json"), [])

            # Invalid combination: --stdout with --report-format md
            bad_err = io.StringIO()
            with contextlib.redirect_stderr(bad_err):
                bad_code = cli_main(
                    [
                        "--project",
                        str(BOARD_B_DIR / "project"),
                        "--package",
                        str(BOARD_B_DIR / "fab_clean.zip"),
                        "--out",
                        str(base / "cli_bad"),
                        "--report-format",
                        "md",
                        "--stdout",
                    ]
                )
            self.assertEqual(bad_code, EXIT_INPUT_ERROR)

    def test_root_cause_taxonomy_coverage(self) -> None:
        samples = [
            ({"check_type": "alignment", "actual": "Alignment gate failed: scale_factor=1.01", "delta_unit": "percent"}, "ALIGNMENT_SCALE_MISMATCH"),
            ({"check_type": "alignment", "actual": "Alignment gate failed: max_residual_mm=0.2", "delta_unit": "mm"}, "ALIGNMENT_RESIDUAL_EXCEEDED"),
            ({"check_type": "outline_layers", "actual": "2 copper layers (top=True, bot=True, inner=0)"}, "MISSING_COPPER_LAYER"),
            ({"check_type": "outline_layers", "actual": "Missing or incomplete outline Gerber"}, "MISSING_OUTLINE_GERBER"),
            ({"check_type": "outline_layers", "actual": "Missing board cutout C1 in Gerber outline"}, "BOARD_CUTOUT_MISMATCH"),
            ({"check_type": "outline_layers", "actual": "Gerber outline bbox 40.0 x 30.0 mm"}, "OUTLINE_GEOMETRY_MISMATCH"),
            ({"check_type": "drill", "actual": "Missing PTH Excellon drill file"}, "MISSING_DRILL_FILE"),
            ({"check_type": "drill", "actual": "PTH hole exported as NPTH"}, "PTH_NPTH_CLASS_SWAP"),
            ({"check_type": "drill", "actual": "Missing PTH drill hit"}, "MISSING_DRILL_HIT"),
            ({"check_type": "drill", "actual": "Extra unexpected PTH drill hit diameter 0.300 mm"}, "EXTRA_DRILL_HIT"),
            ({"check_type": "drill", "actual": "Excellon hole diameter 0.900 mm"}, "DRILL_DIAMETER_MISMATCH"),
            ({"check_type": "drill", "actual": "Annular ring 0.020 mm"}, "DRILL_ANNULAR_RING_VIOLATION"),
            ({"check_type": "drill", "actual": "Round drill hole"}, "DRILL_SLOT_MISMATCH"),
            ({"check_type": "drill", "actual": "Excellon center (1.0, 2.0) offset 0.2 mm"}, "DRILL_POSITION_OFFSET"),
            ({"check_type": "pad_mask", "actual": "Missing solder mask Gerber layer 'top_mask'"}, "MISSING_MASK_LAYER"),
            ({"check_type": "pad_mask", "actual": "Solder mask completely covers pad"}, "PAD_TENTED_NO_MASK_OPENING"),
            ({"check_type": "pad_mask", "actual": "Mask over-opening bridges to J1:A4 by 0.050 mm"}, "MASK_BRIDGE_OVER_OPENING"),
            ({"check_type": "pad_mask", "actual": "Solder mask encroaches on copper pad by 0.100 mm"}, "MASK_ENCROACHMENT"),
            ({"check_type": "pad_mask", "actual": "Mask opening center (1.0, 2.0) offset 0.1 mm"}, "MASK_OFFSET"),
            ({"check_type": "stencil", "actual": "Missing stencil paste Gerber layer 'top_paste'"}, "MISSING_STENCIL_LAYER"),
            ({"check_type": "stencil", "actual": "Missing stencil paste opening on top_paste"}, "MISSING_STENCIL_OPENING"),
            ({"check_type": "stencil", "actual": "Stencil opening overhangs pad edge by 0.120 mm"}, "STENCIL_OVERHANG"),
            ({"check_type": "stencil", "actual": "Stencil center (1.0, 2.0) offset 0.1 mm"}, "STENCIL_OFFSET"),
            ({"check_type": "stencil", "actual": "Stencil/pad area ratio 42.0%"}, "STENCIL_AREA_RATIO"),
            ({"check_type": "cpl", "actual": "Duplicate CPL rows (2 entries) for R1"}, "CPL_DUPLICATE_ROW"),
            ({"check_type": "cpl", "actual": "CPL side=bottom (mirrored/wrong side)"}, "CPL_SIDE_MISMATCH"),
            ({"check_type": "cpl", "actual": "CPL Mid position (1.0, 2.0) offset 0.5 mm"}, "CPL_POSITION_OFFSET"),
            ({"check_type": "cpl", "actual": "CPL rotation 90.0 deg", "delta_unit": "deg"}, "CPL_ROTATION_MISMATCH"),
            ({"check_type": "bom_cpl", "actual": "DNP component R1 mistakenly included in CPL"}, "DNP_VARIANT_LEAK_CPL"),
            ({"check_type": "bom_cpl", "actual": "DNP component R1 mistakenly included in BOM"}, "DNP_VARIANT_LEAK_BOM"),
            ({"check_type": "bom_cpl", "actual": "Component C14 missing from BOM"}, "BOM_MISSING_COMPONENT"),
            ({"check_type": "bom_cpl", "actual": "Component U1 missing from CPL"}, "CPL_MISSING_COMPONENT"),
            ({"check_type": "bom_cpl", "actual": "BOM LCSC code missing/empty for R1"}, "BOM_LCSC_MISMATCH"),
            ({"check_type": "bom_cpl", "actual": "Duplicate BOM rows (2 entries) for R1"}, "BOM_DUPLICATE_ROW"),
            ({"check_type": "bom_cpl", "actual": "Extra designator X1 in BOM"}, "BOM_CPL_EXTRA_COMPONENT"),
            ({"check_type": "net_open", "actual": "Net GND splits into 2 disconnected components"}, "COPPER_NET_OPEN"),
            ({"check_type": "net_short", "actual": "Copper/PTH bridge shorts nets: USB_DM, USB_DP"}, "COPPER_NET_SHORT"),
        ]
        for finding, expected_code in samples:
            self.assertEqual(classify_finding_root_cause(finding), expected_code)

    def test_compare_agent_reports_closed_loop_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            mut_zip = base / "b_rot90.zip"
            build_mutated_zip(
                BOARD_B_DIR / "fab_clean.zip",
                mut_zip,
                cpl_mutator=lambda raw: mutate_cpl_rotate_component(raw, "U1", 90.0),
                pygerber_mode="auto",
            )
            fail_dir = base / "fail_run"
            pass_dir = base / "pass_run"
            run_verification(
                project_path=BOARD_B_DIR / "project",
                truth_path=None,
                package_path=mut_zip,
                out_dir=fail_dir,
                report_format="agent",
                overlay_format="none",
            )
            run_verification(
                project_path=BOARD_B_DIR / "project",
                truth_path=None,
                package_path=BOARD_B_DIR / "fab_clean.zip",
                out_dir=pass_dir,
                report_format="agent",
                overlay_format="none",
            )
            fail_rep = json.loads((fail_dir / "agent_report.json").read_text(encoding="utf-8"))
            pass_rep = json.loads((pass_dir / "agent_report.json").read_text(encoding="utf-8"))

            resolved = compare_agent_reports(fail_rep, pass_rep)
            self.assertEqual(resolved["closed_loop_status"], "RESOLVED")
            self.assertGreaterEqual(resolved["resolved_count"], 1)
            self.assertEqual(resolved["new_regression_count"], 0)

            still_ok = compare_agent_reports(pass_rep, pass_rep)
            self.assertEqual(still_ok["closed_loop_status"], "STILL_PASSING")

            regressed = compare_agent_reports(pass_rep, fail_rep)
            self.assertEqual(regressed["closed_loop_status"], "REGRESSED")
            self.assertGreaterEqual(regressed["new_regression_count"], 1)

            # Synthetic partial improvement (2 defects -> 1 defect)
            two_fail = copy.deepcopy(fail_rep)
            grp2 = copy.deepcopy(two_fail["root_cause_groups"][0])
            grp2["group_id"] = "RCG-02"
            grp2["root_cause_code"] = "BOM_MISSING_COMPONENT"
            grp2["check_type"] = "bom_cpl"
            grp2["designators"] = ["C14"]
            grp2["finding_ids"] = ["F-0002"]
            grp2["affected_locations_mm"][0]["finding_id"] = "F-0002"
            grp2["affected_locations_mm"][0]["designators"] = ["C14"]
            two_fail["root_cause_groups"].append(grp2)
            two_fail["counts"]["fatal"] += 1
            two_fail["counts"]["total"] += 1
            improved = compare_agent_reports(two_fail, fail_rep)
            self.assertEqual(improved["closed_loop_status"], "IMPROVED")
            self.assertEqual(improved["resolved_count"], 1)
            self.assertEqual(improved["remaining_count"], 1)

    def test_mcp_server_stdio_subprocess_full_protocol_and_content_length(self) -> None:
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SRC_DIR)

        proc = subprocess.Popen(
            [sys.executable, "-m", "jlc_fab_verify.mcp_server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(ROOT_DIR),
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None
        next_id = 1

        def _rpc(method: str, params: dict | None = None) -> dict:
            nonlocal next_id
            req_id = next_id
            next_id += 1
            msg = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}
            proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
            proc.stdin.flush()
            line = proc.stdout.readline()
            self.assertTrue(line, "MCP server terminated unexpectedly")
            resp = json.loads(line.decode("utf-8"))
            self.assertEqual(resp["id"], req_id)
            return resp

        try:
            init_resp = _rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], "jlc-fab-verify")

            # Notification (no id -> must not emit response)
            proc.stdin.write((json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode("utf-8"))
            proc.stdin.flush()

            ping_resp = _rpc("ping")
            self.assertEqual(ping_resp["result"], {})

            tools_resp = _rpc("tools/list")
            tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
            self.assertEqual(
                tool_names,
                {
                    "verify_fab_package",
                    "inspect_project_variants",
                    "explain_finding",
                    "compare_verification_runs",
                    "get_verification_capabilities",
                    "locate_finding_in_easyeda",
                    "verify_open_pcb_in_easyeda",
                    "control_easyeda_view",
                    "diff_fab_revisions",
                },
            )

            res_list = _rpc("resources/list")
            self.assertEqual(res_list["result"]["resources"][0]["uri"], SKILL_URI)
            res_read = _rpc("resources/read", {"uri": SKILL_URI})
            self.assertIn("jlc-fab-verify", res_read["result"]["contents"][0]["text"])

            prompts_list = _rpc("prompts/list")
            self.assertEqual(len(prompts_list["result"]["prompts"]), 2)
            prompt_get = _rpc(
                "prompts/get",
                {"name": "verify_and_diagnose", "arguments": {"project_path": "p", "package_path": "pkg"}},
            )
            self.assertTrue(prompt_get["result"]["messages"])

            caps = _rpc("tools/call", {"name": "get_verification_capabilities", "arguments": {}})
            self.assertFalse(caps["result"]["isError"])
            self.assertIn("board_b_4layer", caps["result"]["structuredContent"]["repo_examples"])

            vars_res = _rpc(
                "tools/call",
                {"name": "inspect_project_variants", "arguments": {"project_path": str(BOARD_C_DIR / "project")}},
            )
            self.assertFalse(vars_res["result"]["isError"])
            v_sc = vars_res["result"]["structuredContent"]
            self.assertEqual(v_sc["variants"].get("lite"), ["C1", "R1", "R2"])
            self.assertTrue(v_sc["has_evar_variants"])

            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                before_dir = base / "c_lite"
                after_dir = base / "c_default"

                v_fail = _rpc(
                    "tools/call",
                    {
                        "name": "verify_fab_package",
                        "arguments": {
                            "project_path": str(BOARD_C_DIR / "project"),
                            "package_path": str(BOARD_C_DIR / "fab_default_clean.zip"),
                            "variant": "lite",
                            "out_dir": str(before_dir),
                            "overlay_format": "none",
                        },
                    },
                )
                self.assertFalse(v_fail["result"]["isError"])
                self.assertEqual(v_fail["result"]["structuredContent"]["verdict"], "FAIL")

                exp = _rpc(
                    "tools/call",
                    {
                        "name": "explain_finding",
                        "arguments": {"report_dir": str(before_dir), "finding_id": "F-0001"},
                    },
                )
                self.assertFalse(exp["result"]["isError"])
                self.assertEqual(len(exp["result"]["structuredContent"]["matched_groups"]), 1)

                v_pass = _rpc(
                    "tools/call",
                    {
                        "name": "verify_fab_package",
                        "arguments": {
                            "project_path": str(BOARD_C_DIR / "project"),
                            "package_path": str(BOARD_C_DIR / "fab_default_clean.zip"),
                            "variant": "default",
                            "out_dir": str(after_dir),
                            "overlay_format": "none",
                        },
                    },
                )
                self.assertFalse(v_pass["result"]["isError"])
                self.assertEqual(v_pass["result"]["structuredContent"]["verdict"], "PASS")

                cmp_res = _rpc(
                    "tools/call",
                    {
                        "name": "compare_verification_runs",
                        "arguments": {
                            "before_report_dir": str(before_dir),
                            "after_report_dir": str(after_dir),
                        },
                    },
                )
                self.assertFalse(cmp_res["result"]["isError"])
                cmp_sc = cmp_res["result"]["structuredContent"]
                self.assertEqual(cmp_sc["closed_loop_status"], "BASELINE_DRIFT")
                self.assertTrue(cmp_sc["baseline_drift_detected"])
                self.assertTrue(any("variant changed" in r for r in cmp_sc["baseline_drift_reasons"]))

                # Output-inside-input isolation guardrail via MCP
                bad_out = _rpc(
                    "tools/call",
                    {
                        "name": "verify_fab_package",
                        "arguments": {
                            "project_path": str(BOARD_B_DIR / "project"),
                            "package_path": str(BOARD_B_DIR / "fab_clean.zip"),
                            "out_dir": str(BOARD_B_DIR / "project" / "inside"),
                        },
                    },
                )
                self.assertTrue(bad_out["result"]["isError"])
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
            rc = proc.wait(timeout=5)
            self.assertEqual(rc, 0)

        # Also test Content-Length framing in-process via serve_stdio
        req_bytes = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping", "params": {}}).encode("utf-8")
        cl_in = io.BytesIO(f"Content-Length: {len(req_bytes)}\r\n\r\n".encode("ascii") + req_bytes)
        cl_out = io.BytesIO()
        self.assertEqual(serve_stdio(cl_in, cl_out), 0)
        cl_raw = cl_out.getvalue()
        self.assertTrue(cl_raw.startswith(b"Content-Length: "))
        _hdr, _sep, body = cl_raw.partition(b"\r\n\r\n")
        self.assertEqual(json.loads(body.decode("utf-8"))["id"], 7)

    def test_multi_model_eval_mock_agent_report_and_mcp_loop_and_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out_agent = base / "eval_agent"
            out_mcp = base / "eval_mcp"
            out_merged = base / "eval_merged"

            rc_agent = multi_model_eval.main(
                [
                    "--mode",
                    "mock",
                    "--eval-protocol",
                    "agent-report",
                    "--providers",
                    "mock_deterministic",
                    "--out",
                    str(out_agent),
                ]
            )
            self.assertEqual(rc_agent, 0)
            rep_agent = json.loads((out_agent / "eval_results.json").read_text(encoding="utf-8"))
            self.assertEqual(rep_agent["providers"][0]["tasks_passed"], 5)
            self.assertEqual(rep_agent["providers"][0]["status"], "COMPATIBLE")
            self.assertTrue((out_agent / "compatibility_matrix.md").is_file())

            rc_mcp = multi_model_eval.main(
                [
                    "--mode",
                    "mock",
                    "--eval-protocol",
                    "mcp-closed-loop",
                    "--providers",
                    "mock_deterministic",
                    "--out",
                    str(out_mcp),
                ]
            )
            self.assertEqual(rc_mcp, 0)
            rep_mcp = json.loads((out_mcp / "eval_results.json").read_text(encoding="utf-8"))
            prov_mcp = rep_mcp["providers"][0]
            self.assertEqual(prov_mcp["tasks_passed"], 5)
            self.assertEqual(prov_mcp["status"], "COMPATIBLE")
            self.assertGreaterEqual(prov_mcp["mcp_calls_total"], 10)
            t4 = next(t for t in prov_mcp["tasks"] if t["task_id"] == "T4_board_b_cpl_rot90")
            self.assertEqual(t4["parsed_response"].get("closed_loop_status"), "RESOLVED")
            t5 = next(t for t in prov_mcp["tasks"] if t["task_id"] == "T5_board_b_compound_fatal")
            self.assertEqual(t5["parsed_response"].get("closed_loop_status"), "RESOLVED")

            # Negative scorer checks: hallucination on T1 PASS and wrong verdict on T2 FAIL
            tasks = multi_model_eval.build_eval_tasks(base / "tasks_check")
            t1 = next(t for t in tasks if t["task_id"] == "T1_board_b_clean")
            hallucinated = multi_model_eval.score_model_response(
                t1,
                {
                    "verdict": "PASS",
                    "blocking_defect_count": 0,
                    "root_cause_codes": ["CPL_ROTATION_MISMATCH"],
                    "affected_designators": ["U1"],
                    "affected_nets": ["GND"],
                    "priority_fix_plan": ["Invented fix"],
                    "ready_for_fab": True,
                },
                eval_protocol="agent-report",
            )
            self.assertFalse(hallucinated["passed"])
            self.assertLess(hallucinated["score"], multi_model_eval.PASS_SCORE_THRESHOLD)

            t2 = next(t for t in tasks if t["task_id"] == "T2_board_a_net_open")
            wrong_verdict = multi_model_eval.score_model_response(
                t2,
                {
                    "verdict": "PASS",
                    "blocking_defect_count": 0,
                    "root_cause_codes": [],
                    "affected_designators": [],
                    "affected_nets": [],
                    "priority_fix_plan": [],
                    "ready_for_fab": True,
                },
                eval_protocol="agent-report",
            )
            self.assertFalse(wrong_verdict["passed"])
            self.assertFalse(wrong_verdict["verdict_match"])

            # Test --merge across both reports
            rc_merge = multi_model_eval.main(
                [
                    "--merge",
                    str(out_agent / "eval_results.json"),
                    str(out_mcp / "eval_results.json"),
                    "--out",
                    str(out_merged),
                ]
            )
            self.assertEqual(rc_merge, 0)
            merged_data = json.loads((out_merged / "eval_results.json").read_text(encoding="utf-8"))
            self.assertEqual(len(merged_data["providers"]), 2)
            self.assertTrue((out_merged / "compatibility_matrix.md").is_file())

    def test_audit_fixes_mode_guards_overrides_contradiction_and_truth_reverify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                self.assertEqual(
                    multi_model_eval.main(
                        ["--mode", "mock", "--providers", "gemini", "--out", str(base / "bad_mock")]
                    ),
                    2,
                )
                self.assertEqual(
                    multi_model_eval.main(
                        ["--mode", "live", "--providers", "mock_deterministic", "--out", str(base / "bad_live")]
                    ),
                    2,
                )
                self.assertEqual(
                    multi_model_eval.main(
                        ["--mode", "mock", "--model-override", "badformat", "--out", str(base / "bad_ovr")]
                    ),
                    2,
                )

            out_ovr = base / "eval_ovr"
            rc_ovr = multi_model_eval.main(
                [
                    "--mode",
                    "mock",
                    "--model-override",
                    "mock_deterministic=custom-test-model",
                    "--out",
                    str(out_ovr),
                ]
            )
            self.assertEqual(rc_ovr, 0)
            ovr_data = json.loads((out_ovr / "eval_results.json").read_text(encoding="utf-8"))
            self.assertEqual(ovr_data["providers"][0]["model"], "custom-test-model")

            # Contradictory PASS with non-zero blocking_defect_count must fail verdict_match
            tasks = multi_model_eval.build_eval_tasks(base / "tasks_contradict")
            t1 = next(t for t in tasks if t["task_id"] == "T1_board_b_clean")
            contradictory = multi_model_eval.score_model_response(
                t1,
                {
                    "verdict": "PASS",
                    "blocking_defect_count": 3,
                    "root_cause_codes": [],
                    "affected_designators": [],
                    "affected_nets": [],
                    "priority_fix_plan": [],
                    "ready_for_fab": True,
                },
                eval_protocol="agent-report",
            )
            self.assertFalse(contradictory["verdict_match"])
            self.assertFalse(contradictory["passed"])

            # --truth run emits --truth in reverify_command and conforms to hardened contract invariants
            json_out = base / "truth_extract"
            run_verification(
                project_path=BOARD_B_DIR / "project",
                truth_path=None,
                package_path=BOARD_B_DIR / "fab_clean.zip",
                out_dir=json_out,
                report_format="json",
                overlay_format="none",
            )
            truth_file = json_out / "design_truth.json"
            agent_from_truth = base / "agent_from_truth"
            code_t, _vf_t, _ = run_verification(
                project_path=None,
                truth_path=truth_file,
                package_path=BOARD_B_DIR / "fab_clean.zip",
                out_dir=agent_from_truth,
                report_format="agent",
                overlay_format="none",
            )
            self.assertEqual(code_t, EXIT_PASS)
            rep_truth_path = agent_from_truth / "agent_report.json"
            self.assertEqual(validate_contracts.validate_instance("agent_report", rep_truth_path), [])
            rep_truth = json.loads(rep_truth_path.read_text(encoding="utf-8"))
            self.assertIn("--truth", rep_truth["reverify_command"])
            self.assertNotIn("--project", rep_truth["reverify_command"])

    def test_stage_b_eval_harness_dotenv_overrides_retries_and_gemini_schema(self) -> None:
        from email.message import Message
        from unittest import mock
        import urllib.error
        from jlc_fab_verify.mcp_server import TOOLS_SPEC

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            env_file = base / ".env"
            env_file.write_text(
                "\n".join(
                    [
                        "# comment line",
                        "",
                        "JLC_TEST_PLAIN=hello_world",
                        "export JLC_TEST_QUOTED=\"quoted value\"",
                        "JLC_TEST_SINGLE='single value'",
                        "JLC_TEST_EXISTING=from_dotenv",
                        "INVALID LINE WITHOUT EQUALS",
                    ]
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"JLC_TEST_EXISTING": "from_shell"}, clear=False):
                os.environ.pop("JLC_TEST_PLAIN", None)
                os.environ.pop("JLC_TEST_QUOTED", None)
                os.environ.pop("JLC_TEST_SINGLE", None)
                loaded_cnt = multi_model_eval.load_dotenv_file(env_file)
                self.assertEqual(loaded_cnt, 3)
                self.assertEqual(os.environ.get("JLC_TEST_PLAIN"), "hello_world")
                self.assertEqual(os.environ.get("JLC_TEST_QUOTED"), "quoted value")
                self.assertEqual(os.environ.get("JLC_TEST_SINGLE"), "single value")
                self.assertEqual(os.environ.get("JLC_TEST_EXISTING"), "from_shell")

            self.assertEqual(
                multi_model_eval._normalize_openai_chat_url("https://api.openai.com/v1"),
                "https://api.openai.com/v1/chat/completions",
            )
            self.assertEqual(
                multi_model_eval._normalize_openai_chat_url("https://api.openai.com/v1/"),
                "https://api.openai.com/v1/chat/completions",
            )
            self.assertEqual(
                multi_model_eval._normalize_openai_chat_url("https://api.openai.com/v1/chat/completions"),
                "https://api.openai.com/v1/chat/completions",
            )
            self.assertEqual(
                multi_model_eval._normalize_openai_chat_url("https://api.minimax.chat/v1/text/chatcompletion_v2"),
                "https://api.minimax.chat/v1/text/chatcompletion_v2",
            )

            gem_tools = multi_model_eval._mcp_tools_to_gemini(TOOLS_SPEC)
            decls = {d["name"]: d for d in gem_tools[0]["functionDeclarations"]}
            self.assertNotIn("parameters", decls["get_verification_capabilities"])
            self.assertIn("parameters", decls["verify_fab_package"])

            raw_think = (
                "<think>Draft scratchpad {\"verdict\": \"PASS\", \"ready_for_fab\": true}</think>\n"
                "Final evaluation:\n"
                "{\"verdict\": \"FAIL\", \"blocking_defect_count\": 2, \"ready_for_fab\": false}"
            )
            extracted = multi_model_eval.extract_json_object(raw_think)
            self.assertIsNotNone(extracted)
            assert extracted is not None
            self.assertEqual(extracted["verdict"], "FAIL")
            self.assertEqual(extracted["blocking_defect_count"], 2)

            # Retry HTTP 429 -> 200 cleanly
            hdrs = Message()
            hdrs["Retry-After"] = "0"
            err_429 = urllib.error.HTTPError(
                "https://example.invalid/v1/chat/completions",
                429,
                "Too Many Requests",
                hdrs,
                io.BytesIO(b'{"error":"rate_limited"}'),
            )

            class _FakeResp:
                def __enter__(self) -> "_FakeResp":
                    return self

                def __exit__(self, *_a: object) -> bool:
                    return False

                def read(self) -> bytes:
                    return b'{"ok": true}'

            with mock.patch("urllib.request.urlopen", side_effect=[err_429, _FakeResp()]) as mock_open:
                res_retry = multi_model_eval._http_post_json(
                    "https://example.invalid/v1/chat/completions",
                    {"Content-Type": "application/json"},
                    {"model": "x"},
                    max_retries=2,
                    retry_base_delay=0.0,
                )
            self.assertEqual(res_retry, {"ok": True})
            self.assertEqual(mock_open.call_count, 2)

            # Temperature-400 fallback + malformed tool JSON recovery + assistant message sanitization
            seen_payloads: list[dict] = []

            class _FakeMCP:
                def list_tools(self) -> list[dict]:
                    return [
                        {
                            "name": "get_verification_capabilities",
                            "description": "caps",
                            "inputSchema": {"type": "object", "properties": {}},
                        }
                    ]

                def call_tool(self, name: str, arguments: dict) -> dict:
                    return {
                        "isError": False,
                        "content": [{"type": "text", "text": json.dumps({"tool": name, "args": arguments})}],
                        "structuredContent": {"tool": name},
                    }

            def _fake_http(url: str, headers: dict, payload: dict, **_kw: object) -> dict:
                seen_payloads.append(json.loads(json.dumps(payload)))
                if len(seen_payloads) == 1:
                    raise multi_model_eval.ProviderCallError("HTTP 400: unsupported parameter 'temperature'")
                if len(seen_payloads) == 2:
                    return {
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "reasoning_content": "thinking",
                                    "tool_calls": [
                                        {
                                            "id": "",
                                            "type": "function",
                                            "function": {
                                                "name": "get_verification_capabilities",
                                                "arguments": "{not-valid-json",
                                            },
                                        }
                                    ],
                                }
                            }
                        ],
                    }
                if len(seen_payloads) == 3:
                    return {
                        "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "call_good",
                                            "type": "function",
                                            "function": {
                                                "name": "get_verification_capabilities",
                                                "arguments": "{}",
                                            },
                                        }
                                    ],
                                }
                            }
                        ],
                    }
                return {
                    "usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18},
                    "choices": [{"message": {"role": "assistant", "content": '{"verdict":"PASS","ready_for_fab":true}'}}],
                }

            usage_acc: dict[str, int] = {}
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "dummy-test-key"}, clear=False):
                with mock.patch.object(multi_model_eval, "_http_post_json", side_effect=_fake_http):
                    reply_txt, call_trace = multi_model_eval._call_openai_compatible(
                        {
                            "api_key_env": "OPENAI_API_KEY",
                            "base_url": "https://example.invalid/v1",
                            "model": "reasoning-model",
                        },
                        system_prompt="sys",
                        user_prompt="usr",
                        mcp_client=_FakeMCP(),  # type: ignore[arg-type]
                        usage_out=usage_acc,
                    )
            self.assertIn('"verdict":"PASS"', reply_txt)
            self.assertIn("temperature", seen_payloads[0])
            self.assertNotIn("temperature", seen_payloads[1])
            self.assertEqual(call_trace[0]["isError"], True)
            self.assertEqual(call_trace[1]["isError"], False)
            self.assertEqual(seen_payloads[2]["messages"][2]["content"], "")
            self.assertTrue(seen_payloads[2]["messages"][2]["tool_calls"][0]["id"])
            self.assertEqual(usage_acc["total_tokens"], 61)

            # CLI flags: --base-url-override validation, --list-providers --no-dotenv, incremental save
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                self.assertEqual(
                    multi_model_eval.main(
                        ["--mode", "mock", "--base-url-override", "badformat", "--out", str(base / "bad_url")]
                    ),
                    2,
                )

            list_buf = io.StringIO()
            with contextlib.redirect_stdout(list_buf):
                self.assertEqual(multi_model_eval.main(["--list-providers", "--no-dotenv"]), 0)
            list_out = list_buf.getvalue()
            self.assertIn("Loaded .env: none", list_out)
            for pname in ("gemini", "mistral", "groq", "nvidia", "siliconflow", "openrouter"):
                self.assertIn(pname, list_out)

            inc_out = base / "inc_mock"
            rc_inc = multi_model_eval.main(
                [
                    "--no-dotenv",
                    "--mode",
                    "mock",
                    "--eval-protocol",
                    "agent-report",
                    "--providers",
                    "mock_deterministic",
                    "--out",
                    str(inc_out),
                ]
            )
            self.assertEqual(rc_inc, 0)
            per_prov = inc_out / "providers" / "mock_deterministic.json"
            self.assertTrue(per_prov.is_file())
            per_data = json.loads(per_prov.read_text(encoding="utf-8"))
            self.assertEqual(per_data["providers"][0]["status"], "COMPATIBLE")
            self.assertIn("token_usage", per_data["providers"][0])

    def test_mcp_framing_edge_cases_and_eval_live_api_hardening(self) -> None:
        from unittest import mock

        # 1. MCP Content-Type before Content-Length, negative Content-Length, and CL parse error
        req_bytes = json.dumps({"jsonrpc": "2.0", "id": 11, "method": "ping", "params": {}}).encode("utf-8")
        cl_msg = (
            b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
            + f"Content-Length: {len(req_bytes)}\r\n\r\n".encode("ascii")
            + req_bytes
            + b"Content-Length: -5\r\n\r\n"
            + b"Content-Length: 4\r\n\r\n{bad"
        )
        cl_out = io.BytesIO()
        self.assertEqual(serve_stdio(io.BytesIO(cl_msg), cl_out), 0)
        out_raw = cl_out.getvalue()
        self.assertGreaterEqual(out_raw.count(b"Content-Length: "), 3)
        self.assertIn(b'"id": 11', out_raw)
        self.assertIn(b"-32600", out_raw)
        self.assertIn(b"-32700", out_raw)

        # 2. _http_post_json adds default User-Agent
        class _DummyResp:
            def __enter__(self) -> "_DummyResp":
                return self

            def __exit__(self, *_a: object) -> bool:
                return False

            def read(self) -> bytes:
                return b'{"ok": true}'

        captured_reqs: list[object] = []

        def _fake_urlopen(req: object, timeout: float = 0.0) -> _DummyResp:
            captured_reqs.append(req)
            return _DummyResp()

        with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            multi_model_eval._http_post_json(
                "https://example.invalid/v1/chat/completions",
                {"Content-Type": "application/json"},
                {"model": "x"},
                max_retries=0,
            )
        self.assertIn("jlc-fab-verify-eval/", captured_reqs[0].get_header("User-agent"))

        # 3. MCPStdioClient converts JSON-RPC error into recoverable isError tool result
        fake_client = object.__new__(multi_model_eval.MCPStdioClient)
        with mock.patch.object(
            multi_model_eval.MCPStdioClient,
            "request",
            side_effect=multi_model_eval.MCPToolProtocolError("Unknown tool: 'typo_tool'"),
        ):
            recovered = fake_client.call_tool("typo_tool", {})
        self.assertTrue(recovered["isError"])
        self.assertIn("typo_tool", recovered["content"][0]["text"])

        # 4. _call_openai_compatible rejects MiniMax base_resp / HTTP-200 error payloads
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "dummy"}, clear=False):
            with mock.patch.object(
                multi_model_eval,
                "_http_post_json",
                return_value={"base_resp": {"status_code": 1004, "status_msg": "invalid key"}},
            ):
                with self.assertRaises(multi_model_eval.ProviderCallError):
                    multi_model_eval._call_openai_compatible(
                        {"api_key_env": "OPENAI_API_KEY", "base_url": "https://example.invalid/v1", "model": "m"},
                        system_prompt="sys",
                        user_prompt="usr",
                    )

        # 5. _call_gemini URL normalization, extra_headers, thought filtering, and non-dict args guard
        gem_calls: list[tuple[str, dict, dict]] = []

        class _MockMCP:
            def list_tools(self) -> list[dict]:
                return [
                    {
                        "name": "get_verification_capabilities",
                        "description": "caps",
                        "inputSchema": {"type": "object", "properties": {}},
                    }
                ]

            def call_tool(self, name: str, arguments: dict) -> dict:
                return {"isError": False, "content": [{"type": "text", "text": "{}"}], "structuredContent": {"ok": True}}

        def _fake_gem_http(url: str, headers: dict, payload: dict, **_kw: object) -> dict:
            gem_calls.append((url, dict(headers), json.loads(json.dumps(payload))))
            if len(gem_calls) == 1:
                return {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"functionCall": {"name": "get_verification_capabilities", "args": ["bad"]}}
                                ]
                            }
                        }
                    ]
                }
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"thought": True, "text": '{"verdict": "FAIL"}'},
                                {"text": '{"verdict": "PASS", "ready_for_fab": true}'},
                            ]
                        }
                    }
                ]
            }

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "dummy"}, clear=False):
            with mock.patch.object(multi_model_eval, "_http_post_json", side_effect=_fake_gem_http):
                gem_txt, gem_trace = multi_model_eval._call_gemini(
                    {
                        "api_key_env": "GEMINI_API_KEY",
                        "base_url": "https://generativelanguage.googleapis.com",
                        "model": "gemini-2.5-flash",
                        "extra_headers": {"X-Custom-Header": "ok"},
                    },
                    system_prompt="sys",
                    user_prompt="usr",
                    mcp_client=_MockMCP(),  # type: ignore[arg-type]
                )
        self.assertEqual(gem_calls[0][0], "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent")
        self.assertEqual(gem_calls[0][1]["X-Custom-Header"], "ok")
        self.assertTrue(gem_trace[0]["isError"])
        self.assertNotIn("FAIL", gem_txt)
        self.assertIn("PASS", gem_txt)

        # 6. _call_anthropic URL normalization, extra_headers, and non-dict input guard
        anth_calls: list[tuple[str, dict]] = []

        def _fake_anth_http(url: str, headers: dict, payload: dict, **_kw: object) -> dict:
            anth_calls.append((url, dict(headers)))
            if len(anth_calls) == 1:
                return {
                    "content": [
                        {"type": "tool_use", "id": "tu_1", "name": "get_verification_capabilities", "input": ["bad"]}
                    ]
                }
            return {"content": [{"type": "text", "text": '{"verdict":"PASS","ready_for_fab":true}'}]}

        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "dummy"}, clear=False):
            with mock.patch.object(multi_model_eval, "_http_post_json", side_effect=_fake_anth_http):
                anth_txt, anth_trace = multi_model_eval._call_anthropic(
                    {
                        "api_key_env": "ANTHROPIC_API_KEY",
                        "base_url": "https://api.anthropic.com/v1",
                        "model": "claude-sonnet-4-20250514",
                        "extra_headers": {"X-Anthropic-Custom": "yes"},
                    },
                    system_prompt="sys",
                    user_prompt="usr",
                    mcp_client=_MockMCP(),  # type: ignore[arg-type]
                )
        self.assertEqual(anth_calls[0][0], "https://api.anthropic.com/v1/messages")
        self.assertEqual(anth_calls[0][1]["X-Anthropic-Custom"], "yes")
        self.assertTrue(anth_trace[0]["isError"])
        self.assertIn("PASS", anth_txt)

    def test_multi_model_eval_p1_fixes(self) -> None:
        from unittest import mock

        # 1. mcp-closed-loop rejects 0 tool calls and missing/wrong closed_loop_status
        fake_task = {
            "task_id": "T4_test",
            "fixed_package_path": Path("fixed.zip"),
            "ground_truth": {
                "verdict": "FAIL",
                "root_cause_codes": ["CPL_ROTATION_MISMATCH"],
                "affected_designators": ["U1"],
                "affected_nets": [],
            },
        }
        good_json = {
            "verdict": "FAIL",
            "blocking_defect_count": 1,
            "root_cause_codes": ["CPL_ROTATION_MISMATCH"],
            "affected_designators": ["U1"],
            "affected_nets": [],
            "priority_fix_plan": ["Fix rotation angle in CPL export."],
            "ready_for_fab": False,
        }
        # Missing closed_loop_status -> schema_valid False
        res_missing = multi_model_eval.score_model_response(
            fake_task, dict(good_json), eval_protocol="mcp-closed-loop", tool_trace=[]
        )
        self.assertFalse(res_missing["passed"])
        self.assertFalse(res_missing["schema_valid"])

        # Present closed_loop_status="RESOLVED" but 0 tool calls -> passed False
        res_no_tools = multi_model_eval.score_model_response(
            fake_task,
            {**good_json, "closed_loop_status": "RESOLVED"},
            eval_protocol="mcp-closed-loop",
            tool_trace=[],
        )
        self.assertFalse(res_no_tools["passed"])
        self.assertFalse(res_no_tools["tool_gate_ok"])

        # Valid closed-loop tool trace -> passed True
        res_ok = multi_model_eval.score_model_response(
            fake_task,
            {**good_json, "closed_loop_status": "RESOLVED"},
            eval_protocol="mcp-closed-loop",
            tool_trace=[
                {"tool": "verify_fab_package", "isError": False, "structuredContent": {}},
                {"tool": "compare_verification_runs", "isError": False, "structuredContent": {"closed_loop_status": "RESOLVED"}},
            ],
        )
        self.assertTrue(res_ok["passed"])

        # 2. load_dotenv_file handles UTF-8 BOM and skips blank KEY=
        with tempfile.TemporaryDirectory() as tmp:
            env_f = Path(tmp) / ".env"
            env_f.write_bytes(b"\xef\xbb\xbfTEST_EVAL_BLANK=\nTEST_EVAL_VAL=hello\n")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("TEST_EVAL_BLANK", None)
                os.environ.pop("TEST_EVAL_VAL", None)
                multi_model_eval.load_dotenv_file(env_f)
                self.assertNotIn("TEST_EVAL_BLANK", os.environ)
                self.assertEqual(os.environ.get("TEST_EVAL_VAL"), "hello")

        # 3. Trailing slash stripped by _normalize_openai_chat_url
        self.assertEqual(
            multi_model_eval._normalize_openai_chat_url("https://example.com/custom/"),
            "https://example.com/custom",
        )

        # 4. OpenAI-compatible tool message includes 'name' and retries MiniMax 2013
        class _DummyMCP:
            def list_tools(self) -> list[dict]:
                return [{"name": "get_verification_capabilities", "description": "d", "inputSchema": {"type": "object"}}]

            def call_tool(self, name: str, args: dict) -> dict:
                return {"isError": False, "content": [{"type": "text", "text": '{"ok":true}'}], "structuredContent": {"ok": True}}

        seen_payloads: list[dict] = []

        def _fake_http(url: str, headers: dict, payload: dict, **_kw: object) -> dict:
            seen_payloads.append(copy.deepcopy(payload))
            if len(seen_payloads) == 1:
                return {"base_resp": {"status_code": 2013, "status_msg": "invalid temperature"}}
            if len(seen_payloads) == 2:
                return {
                    "choices": [
                        {
                            "message": {
                                "content": "",
                                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "get_verification_capabilities", "arguments": "{}"}}],
                            }
                        }
                    ]
                }
            return {"choices": [{"message": {"content": '{"verdict":"PASS","ready_for_fab":true}'}}]}

        with mock.patch.dict(os.environ, {"MM_KEY": "k"}, clear=False):
            with mock.patch.object(multi_model_eval, "_http_post_json", side_effect=_fake_http):
                multi_model_eval._call_openai_compatible(
                    {"api_key_env": "MM_KEY", "base_url": "https://api.minimax.chat/v1/text/chatcompletion_v2", "model": "MiniMax-Text-01"},
                    system_prompt="sys",
                    user_prompt="usr",
                    mcp_client=_DummyMCP(),  # type: ignore[arg-type]
                )
        self.assertEqual(seen_payloads[1]["temperature"], 0.01)
        tool_msgs = [m for m in seen_payloads[2]["messages"] if m.get("role") == "tool"]
        self.assertEqual(tool_msgs[0]["name"], "get_verification_capabilities")

        # 5. Gemini raises ProviderCallError on empty parts with non-STOP finishReason
        with mock.patch.dict(os.environ, {"GEM_KEY": "k"}, clear=False):
            with mock.patch.object(
                multi_model_eval,
                "_http_post_json",
                return_value={"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]},
            ):
                with self.assertRaises(multi_model_eval.ProviderCallError):
                    multi_model_eval._call_gemini(
                        {"api_key_env": "GEM_KEY", "base_url": "https://generativelanguage.googleapis.com/v1beta", "model": "gemini-2.5-flash"},
                        system_prompt="sys",
                        user_prompt="usr",
                    )

        # 6. Markdown escaping & merge_eval_reports mixed protocol
        md = multi_model_eval.render_compatibility_matrix(
            {
                "meta": {
                    "tool_version": "0.1.0",
                    "generated_at_utc": "2026-12-19T00:00:00Z",
                    "mode": "merged",
                    "eval_protocol": "mixed",
                    "input_sha256": {"a": "1234567890abcdef"},
                },
                "providers": [
                    {
                        "provider": "p1",
                        "vendor": "V|1",
                        "model": "m1",
                        "eval_protocol": "agent-report",
                        "tasks_passed": 0,
                        "tasks_total": 1,
                        "avg_score": 0.0,
                        "avg_latency_ms": 1.0,
                        "mcp_calls_total": 0,
                        "status": "FAILED",
                        "tasks": [
                            {
                                "task_id": "t1",
                                "latency_ms": 1.0,
                                "evaluation": {"passed": False, "score": 0.0, "verdict_match": False, "reason": "a|b\nc"},
                            }
                        ],
                    }
                ],
            }
        )
        self.assertIn("V\\|1", md)
        self.assertIn("a\\|b c", md)

        with tempfile.TemporaryDirectory() as tmp:
            r1 = Path(tmp) / "r1.json"
            r2 = Path(tmp) / "r2.json"
            r1.write_text(json.dumps({"meta": {"input_sha256": {"a": "1"}, "task_ids": ["T1"]}, "providers": [{"provider": "p1", "model": "m", "eval_protocol": "agent-report"}]}), encoding="utf-8")
            r2.write_text(json.dumps({"meta": {"input_sha256": {"b": "2"}, "task_ids": ["T2"]}, "providers": [{"provider": "p2", "model": "m", "eval_protocol": "mcp-closed-loop"}]}), encoding="utf-8")
            merged = multi_model_eval.merge_eval_reports([r1, r2])
            self.assertEqual(merged["meta"]["eval_protocol"], "mixed")
            self.assertEqual(merged["meta"]["input_sha256"], {"a": "1", "b": "2"})
            self.assertEqual(merged["meta"]["task_ids"], ["T1", "T2"])


if __name__ == "__main__":
    unittest.main()
