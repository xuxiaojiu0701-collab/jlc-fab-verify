"""v0.7.2 deep-audit regression tests covering all P0 & P1 fixes."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from jlc_fab_verify.checks import check_cpl
from jlc_fab_verify.cli import main as cli_main
from jlc_fab_verify.cost_optimizer import (
    _extract_passive_rating_key,
    analyze_order_cost_tips,
    build_interactive_bom_groups,
    normalize_component_value,
)
from jlc_fab_verify.eda_bridge import _allowed_cors_origin
from jlc_fab_verify.exit_codes import EXIT_INPUT_ERROR, EXIT_PARSE_OR_ALIGN_ERROR
from jlc_fab_verify.fab_diff import _layer_sort_key, _render_diff_png_bytes, diff_fabrication_packages
from jlc_fab_verify.fab_parser import CplRow, FabParseError, GerberDrawOp, ParsedFabPackage
from jlc_fab_verify.html_report import _build_interactive_svg, write_interactive_html_report
from jlc_fab_verify.mcp_server import _FALLBACK_SKILL_MD, handle_jsonrpc_message


class TestV072AuditFixes(unittest.TestCase):
    def test_p0_1_mcp_diff_fab_revisions_without_out_dir_succeeds(self) -> None:
        pkg = str(REPO_ROOT / "examples" / "board_b_4layer" / "fab_clean.zip")
        resp = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 72,
                "method": "tools/call",
                "params": {
                    "name": "diff_fab_revisions",
                    "arguments": {
                        "before_package": pkg,
                        "after_package": pkg,
                    },
                },
            }
        )
        self.assertIsNotNone(resp)
        result = resp["result"]
        self.assertFalse(result.get("isError"), f"Unexpected MCP error: {result}")
        payload = json.loads(result["content"][0]["text"])
        self.assertTrue(payload["inputs_unchanged"])
        self.assertTrue(Path(payload["outputs"]["html"]).is_file())
        self.assertGreaterEqual(len(payload["layer_diffs"]), 4)

    def test_p0_2_diff_png_flips_vertical_orientation(self) -> None:
        # Row 0 in Y-up raster corresponds to bottom of PCB -> must appear at bottom row (h-1) of PNG.
        before_mask = np.zeros((10, 10), dtype=np.uint8)
        after_mask = np.zeros((10, 10), dtype=np.uint8)
        after_mask[0, 5] = 255  # Y-up bottom -> PNG row 9
        png_bytes, counts = _render_diff_png_bytes(before_mask, after_mask)
        self.assertEqual(counts["added_px"], 1)
        im = np.array(Image.open(io.BytesIO(png_bytes)))
        # Bottom row (9, 5) must be green added pixel; top row (0, 5) must be background.
        self.assertEqual(tuple(int(v) for v in im[9, 5]), (16, 185, 129))
        self.assertEqual(tuple(int(v) for v in im[0, 5]), (11, 18, 32))

    def test_p0_5_cli_diff_handles_zip_slip_and_bad_resolution(self) -> None:
        clean_zip = REPO_ROOT / "examples" / "board_b_4layer" / "fab_clean.zip"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            evil_zip = tmp_p / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../escape.txt", "nope")
            rc = cli_main(
                [
                    "diff",
                    "--before",
                    str(clean_zip),
                    "--after",
                    str(evil_zip),
                    "--out",
                    str(tmp_p / "out_evil"),
                ]
            )
            self.assertEqual(rc, EXIT_INPUT_ERROR)
            self.assertFalse((tmp_p / "escape.txt").exists())

            rc_res = cli_main(
                [
                    "diff",
                    "--before",
                    str(clean_zip),
                    "--after",
                    str(clean_zip),
                    "--out",
                    str(tmp_p / "out_res"),
                    "--resolution-um",
                    "0",
                ]
            )
            self.assertEqual(rc_res, EXIT_PARSE_OR_ALIGN_ERROR)

            with self.assertRaises(FabParseError):
                diff_fabrication_packages(clean_zip, clean_zip, tmp_p / "out_neg", resolution_um=-10.0)

    def test_p0_6_route_scoped_cors_hardening(self) -> None:
        # Loopback allowed everywhere
        for route in ("/autostart", "/mcp", "/remote/verify-live", "/push-report", "/verify-live", "/events"):
            self.assertEqual(
                _allowed_cors_origin("http://127.0.0.1:49635", route=route),
                "http://127.0.0.1:49635",
            )
        # Exact EasyEDA Pro editor hosts allowed ONLY on extension routes, blocked on privileged local routes
        for route in ("/verify-live", "/verify", "/variants", "/events", "/events/ack", "/badge"):
            self.assertEqual(
                _allowed_cors_origin("https://pro.lceda.cn", route=route),
                "https://pro.lceda.cn",
            )
            self.assertEqual(
                _allowed_cors_origin("https://pro.easyeda.com", route=route),
                "https://pro.easyeda.com",
            )
        for priv_route in ("/autostart", "/mcp", "/remote/verify-live", "/remote/control", "/push-report"):
            self.assertIsNone(_allowed_cors_origin("https://pro.lceda.cn", route=priv_route))
            self.assertIsNone(_allowed_cors_origin("https://pro.easyeda.com", route=priv_route))
        # Wildcard/other subdomains blocked everywhere
        for bad_origin in (
            "https://oshwhub.lceda.cn",
            "https://forum.easyeda.com",
            "https://lceda.cn",
            "https://evil.example.com",
            "null",
        ):
            self.assertIsNone(_allowed_cors_origin(bad_origin, route="/verify-live"))
            self.assertIsNone(_allowed_cors_origin(bad_origin, route="/mcp"))

    def test_p0_7_skill_md_parity_and_9_tools(self) -> None:
        skill_root = (REPO_ROOT / "skills" / "jlc-fab-verify" / "SKILL.md").read_text(encoding="utf-8")
        skill_bundled = (
            REPO_ROOT / "src" / "jlc_fab_verify" / "_bundled" / "skills" / "jlc-fab-verify" / "SKILL.md"
        ).read_text(encoding="utf-8")
        self.assertEqual(skill_root, skill_bundled)
        self.assertIn("9 Compact Read-Only MCP Tools", skill_root)
        self.assertIn("diff_fab_revisions", skill_root)
        for tool in ("verify_open_pcb_in_easyeda", "control_easyeda_view", "diff_fab_revisions"):
            self.assertIn(tool, _FALLBACK_SKILL_MD)

    def test_p1_1_cpl_asymmetric_footprint_ref_and_pad_centroid(self) -> None:
        # Footprint origin at (10, 20), pad bbox centroid at (14, 20) (asymmetric module).
        truth = {
            "components": [
                {
                    "designator": "U1",
                    "component_key": "ck_u1",
                    "pcb_primitive_id": "p_u1",
                    "bom_status": "in_bom",
                    "side": "top",
                    "x_mm": 10.0,
                    "y_mm": 20.0,
                    "rotation_deg": 0.0,
                    "footprint_norm": "esp32_wroom",
                }
            ],
            "pads": [
                {"component_key": "ck_u1", "x_mm": 12.0, "y_mm": 18.0},
                {"component_key": "ck_u1", "x_mm": 16.0, "y_mm": 22.0},
            ],
        }
        align = {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0, "scale_factor": 1.0, "mirror_x": False}
        fab_idx = {"files": {"cpl_file": "cpl.csv"}, "alignment": align}
        thresholds = {"cpl_mm": 0.5, "cpl_deg": 5.0}

        # Clean asymmetric export: Mid=(14,20) matches pad centroid, Ref=(10,20) matches origin -> 0 findings
        pkg_ok = ParsedFabPackage(
            package_path="mem",
            package_sha256="0" * 64,
            files={"cpl_file": "cpl.csv"},
            unit_detected="mm",
            cpl_rows=[
                CplRow(
                    designator="U1",
                    mid_x_mm=14.0,
                    mid_y_mm=20.0,
                    rotation_deg=0.0,
                    side="top",
                    ref_x_mm=10.0,
                    ref_y_mm=20.0,
                )
            ],
        )
        findings_ok = check_cpl.run_check(
            truth,
            {"parsed_fab": pkg_ok, "fab_index": fab_idx, "alignment": align, "thresholds": thresholds},
        )
        self.assertEqual(findings_ok, [])

        # Truly shifted export: both Mid=(19,20) and Ref=(15,20) off by 5mm -> MUST flag error
        pkg_bad = ParsedFabPackage(
            package_path="mem",
            package_sha256="0" * 64,
            files={"cpl_file": "cpl.csv"},
            unit_detected="mm",
            cpl_rows=[
                CplRow(
                    designator="U1",
                    mid_x_mm=19.0,
                    mid_y_mm=20.0,
                    rotation_deg=0.0,
                    side="top",
                    ref_x_mm=15.0,
                    ref_y_mm=20.0,
                )
            ],
        )
        findings_bad = check_cpl.run_check(
            truth,
            {"parsed_fab": pkg_bad, "fab_index": fab_idx, "alignment": align, "thresholds": thresholds},
        )
        self.assertEqual(len(findings_bad), 1)
        self.assertEqual(findings_bad[0]["check_type"], "cpl")
        self.assertEqual(findings_bad[0]["severity"], "error")

    def test_p1_2_lcsc_qr_scanner_mpn_immunity_and_fallback(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")
        # Generate a minimal report.html and test extractLcscFromScan directly in Node
        truth = {
            "meta": {"project_id": "qr_test", "layer_count": 2, "variant": "default"},
            "board_outline_mm": [[0.0, 0.0], [40.0, 0.0], [40.0, 30.0], [0.0, 30.0]],
            "cutouts": [],
            "components": [],
            "pads": [],
            "vias": [],
        }
        fab_idx = {
            "alignment": {
                "dx_mm": 0.0,
                "dy_mm": 0.0,
                "rotation_deg": 0.0,
                "scale_factor": 1.0,
                "mirror_x": False,
                "passed": True,
                "max_residual_mm": 0.0,
                "method": "identity",
            },
            "files": {},
        }
        vf = {
            "schema_version": "1.0",
            "tool_version": "0.7.2",
            "truth_mode": "direct",
            "variant": "default",
            "layer_count": 2,
            "summary": {
                "status": "pass",
                "counts_by_severity": {"fatal": 0, "error": 0, "warn": 0, "total": 0},
                "threshold_used": {
                    "pad_mask_mm": 0.08,
                    "stencil_mm": 0.08,
                    "drill_mm": 0.1,
                    "cpl_mm": 0.5,
                    "cpl_deg": 5.0,
                },
                "checked_items": [],
                "runtime_ms": 10.0,
                "peak_memory_mb": 20.0,
            },
            "findings": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            rp = Path(tmp) / "report.html"
            write_interactive_html_report(rp, truth, fab_idx, vf, overlay_format="none")
            html_txt = rp.read_text(encoding="utf-8")
        m = re.search(r"function extractLcscFromScan\(raw\)\s*\{[\s\S]*?\n    \}", html_txt)
        self.assertIsNotNone(m)
        fn_src = m.group(0)
        js_test = fn_src + """
const assert = require('assert');
assert.strictEqual(extractLcscFromScan('{pbn:PICK,pm:C1005X5R1A105K,pc:C1525,qty:100}'), 'C1525');
assert.strictEqual(extractLcscFromScan('{"pbn":"C20240101","pc":"C1525"}'), 'C1525');
assert.strictEqual(extractLcscFromScan('C0603C104K5RAC'), '');
assert.strictEqual(extractLcscFromScan('https://item.szlcsc.com/123.html?lcsc=C25804'), 'C25804');
assert.strictEqual(extractLcscFromScan('C14663'), 'C14663');
console.log('QR_OK');
"""
        res = subprocess.run([node_bin, "-e", js_test], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("QR_OK", res.stdout)

    def test_p1_3_and_p2_1_passive_normalization_fiducial_dedup_and_npth_silk(self) -> None:
        self.assertEqual(normalize_component_value("100nF/50V", "C1"), "100nF")
        self.assertEqual(normalize_component_value("100nF 50V X7R", "C2"), "100nF")
        self.assertEqual(normalize_component_value("0.1uF 50V X7R", "C3"), "100nF")
        self.assertEqual(normalize_component_value("10k 1% 1/10W", "R1"), "10k")
        self.assertEqual(normalize_component_value("10kΩ 1% 0.1W", "R2"), "10k")

        # Dielectric & power rating keys prevent unsafe merges
        self.assertEqual(_extract_passive_rating_key("100pF 50V NP0", "C"), ("50V", "", "C0G", ""))
        self.assertEqual(_extract_passive_rating_key("100pF 50V X7R", "C"), ("50V", "", "X7R", ""))
        self.assertNotEqual(
            _extract_passive_rating_key("100pF 50V C0G", "C"),
            _extract_passive_rating_key("100pF 50V X7R", "C"),
        )
        self.assertEqual(_extract_passive_rating_key("10k 1% 1/10W", "R"), ("", "1%", "", "0.1W"))
        self.assertEqual(_extract_passive_rating_key("10k 1% 100mW", "R"), ("", "1%", "", "0.1W"))
        self.assertNotEqual(
            _extract_passive_rating_key("10k 1% 1/4W", "R"),
            _extract_passive_rating_key("10k 1% 1/16W", "R"),
        )

        # Single FID1 component with 1.0mm un-netted circle pad must NOT be double-counted as 2 fiducials!
        fine_pads = [
            {
                "pad_id": f"u1_p{i}",
                "component_key": "ck_u1",
                "layer": "top",
                "x_mm": 10.0 + i * 0.5,
                "y_mm": 10.0,
                "width_mm": 0.25,
                "height_mm": 0.6,
                "hole_diameter_mm": 0.0,
                "is_plated": True,
                "shape": "rect",
                "net_name": f"N{i}",
            }
            for i in range(16)
        ]
        # Add 1 fiducial component + its 1.0mm circular un-netted pad + 4 NPTH mounting holes
        fid_pad = {
            "pad_id": "fid1_p1",
            "component_key": "ck_fid1",
            "layer": "top",
            "x_mm": 3.0,
            "y_mm": 3.0,
            "width_mm": 1.0,
            "height_mm": 1.0,
            "hole_diameter_mm": 0.0,
            "is_plated": True,
            "shape": "circle",
            "net_name": "",
        }
        npth_pads = [
            {
                "pad_id": f"mh_{i}",
                "component_key": f"ck_mh_{i}",
                "layer": "multi",
                "x_mm": 2.0 + i * 10.0,
                "y_mm": 28.0,
                "width_mm": 3.2,
                "height_mm": 3.2,
                "hole_diameter_mm": 3.2,
                "is_plated": False,
                "shape": "circle",
                "net_name": "",
            }
            for i in range(4)
        ]
        truth = {
            "meta": {"project_id": "fid_test", "layer_count": 2},
            "board_outline_mm": [[0.0, 0.0], [40.0, 0.0], [40.0, 30.0], [0.0, 30.0]],
            "components": [
                {"designator": "U1", "component_key": "ck_u1", "bom_status": "in_bom", "side": "top", "footprint_norm": "qfn16"},
                {"designator": "FID1", "component_key": "ck_fid1", "bom_status": "dnp", "side": "top", "footprint_norm": "fiducial_1mm"},
            ],
            "pads": fine_pads + [fid_pad] + npth_pads,
            "vias": [],
        }
        # Silkscreen lines cross only the 4 NPTH mounting holes -> must NOT trigger silkscreen_on_pad
        silk_ops = [
            GerberDrawOp(kind="line", x0_mm=0.0, y0_mm=28.0, x1_mm=38.0, y1_mm=28.0, width_mm=0.15)
        ]
        parsed_fab = types.SimpleNamespace(silkscreen_ops_by_layer={"top": silk_ops})
        tips_res = analyze_order_cost_tips(truth, parsed_fab=parsed_fab)
        codes = {t["code"] for t in tips_res["tips"]}
        self.assertIn("SMT_FIDUCIAL_MISSING_ADVISORY", codes)
        self.assertNotIn("SILKSCREEN_ON_PAD_ADVISORY", codes)

    def test_p1_5_layer_sort_order_for_high_layer_count(self) -> None:
        layers = ["bottom", "inner10", "inner2", "top", "inner1", "inner11", "inner3"]
        ordered = sorted(layers, key=_layer_sort_key)
        self.assertEqual(ordered, ["top", "inner1", "inner2", "inner3", "inner10", "inner11", "bottom"])

    def test_p1_8_github_action_hardening(self) -> None:
        import github_action_run as gar

        huge_refs = [f"R{i}|bad" for i in range(50)]
        vf = {
            "summary": {
                "status": "fail",
                "counts_by_severity": {"fatal": 1, "error": 0, "warn": 0, "total": 1},
            },
            "findings": [
                {
                    "finding_id": "F-0001",
                    "severity": "fatal",
                    "check_type": "net_open",
                    "layer": "top",
                    "designators": huge_refs,
                    "net_names": ["NET|A\nB"],
                    "location_mm": {"x": 1.0, "y": 2.0},
                    "actual": "open",
                }
            ],
        }
        md = gar._build_pr_markdown(vf, 1, variant="default")
        self.assertIn("(+43)", md)
        self.assertIn("R0\\|bad", md)
        self.assertLessEqual(len(md), 60000)

        action_txt = (REPO_ROOT / "action.yml").read_text(encoding="utf-8")
        self.assertIn("python -m pip install --no-cache-dir", action_txt)
        self.assertIn("upload-artifact", action_txt)

    def test_p2_2_tall_board_svg_cap_and_stable_ibom_group_ids(self) -> None:
        truth = {
            "meta": {"project_id": "tall_strip", "layer_count": 2},
            "board_outline_mm": [[0.0, 0.0], [20.0, 0.0], [20.0, 200.0], [0.0, 200.0]],
            "cutouts": [],
            "components": [
                {"designator": "R1", "component_key": "ck_r1", "bom_status": "in_bom", "side": "top", "value": "10k", "footprint_norm": "0603", "lcsc_code": "C25804", "x_mm": 5.0, "y_mm": 10.0},
            ],
            "pads": [],
            "vias": [],
        }
        align = {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0, "scale_factor": 1.0, "mirror_x": False}
        _svg, meta = _build_interactive_svg("top", truth, align, [], None)
        self.assertLessEqual(meta["width_px"], 1400.0)
        self.assertLessEqual(meta["height_px"], 1400.0)

        g1 = build_interactive_bom_groups(truth)
        r1_id_before = g1[0]["group_id"]
        truth2 = json.loads(json.dumps(truth))
        truth2["components"].insert(
            0,
            {"designator": "C1", "component_key": "ck_c1", "bom_status": "in_bom", "side": "top", "value": "100nF", "footprint_norm": "0603", "lcsc_code": "C14663", "x_mm": 5.0, "y_mm": 20.0},
        )
        g2 = build_interactive_bom_groups(truth2)
        r1_id_after = next(g["group_id"] for g in g2 if g["lcsc_code"] == "C25804")
        self.assertEqual(r1_id_before, r1_id_after)

    def test_p0_4_extension_offline_poly_arc_updates_last_xy(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")
        js_src = (REPO_ROOT / "extensions" / "easyeda-pro" / "src" / "index.js").read_text(encoding="utf-8")
        self.assertIn("const toFiniteNum = (v) =>", js_src)
        self.assertIn("const px = toFiniteNum(src[idx]);", js_src)
        self.assertIn("lastX = px;", js_src)
        self.assertIn("lastY = py;", js_src)
        self.assertIn("function _stripQuickPower", js_src)
        res = subprocess.run([node_bin, "--check", str(REPO_ROOT / "extensions" / "easyeda-pro" / "src" / "index.js")], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_p0_8_pages_site_has_live_diff_and_ibom_tabs(self) -> None:
        import build_pages_site as bps

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "site"
            summary = bps.build_site(out_dir)
            self.assertTrue(summary["all_passed"])
            self.assertTrue(summary["inputs_unchanged"])
            self.assertTrue(summary["has_diff_demo"])
            self.assertTrue((out_dir / "showcase" / "06_board_b_revision_diff" / "diff_report.html").is_file())
            self.assertTrue((out_dir / "assets" / "demo_ibom_workbench.png").is_file())
            idx_html = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("06_board_b_revision_diff/diff_report.html", idx_html)
            self.assertIn("report.html?tab=ibom", idx_html)
            self.assertIn("http://127.0.0.1:49635/mcp", idx_html)
            self.assertIn("pull-requests: write", idx_html)
            self.assertNotIn("innerHTML", idx_html)

    def test_residual_cpl_bad_ref_still_flagged_and_passive_edge_cases(self) -> None:
        # Bad Ref X/Y on asymmetric footprint must NOT be silently excused by Mid==pad_centroid!
        truth = {
            "components": [
                {
                    "designator": "U1",
                    "component_key": "ck_u1",
                    "pcb_primitive_id": "p_u1",
                    "bom_status": "in_bom",
                    "side": "top",
                    "x_mm": 10.0,
                    "y_mm": 20.0,
                    "rotation_deg": 0.0,
                    "footprint_norm": "esp32_wroom",
                }
            ],
            "pads": [
                {"component_key": "ck_u1", "x_mm": 12.0, "y_mm": 18.0},
                {"component_key": "ck_u1", "x_mm": 16.0, "y_mm": 22.0},
            ],
        }
        align = {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0, "scale_factor": 1.0, "mirror_x": False}
        fab_idx = {"files": {"cpl_file": "cpl.csv"}, "alignment": align}
        thresholds = {"cpl_mm": 0.5, "cpl_deg": 5.0}
        pkg_bad_ref = ParsedFabPackage(
            package_path="mem",
            package_sha256="0" * 64,
            files={"cpl_file": "cpl.csv"},
            unit_detected="mm",
            cpl_rows=[
                CplRow(
                    designator="U1",
                    mid_x_mm=14.0,
                    mid_y_mm=20.0,
                    rotation_deg=0.0,
                    side="top",
                    ref_x_mm=25.0,
                    ref_y_mm=20.0,
                )
            ],
        )
        findings_bad_ref = check_cpl.run_check(
            truth,
            {"parsed_fab": pkg_bad_ref, "fab_index": fab_idx, "alignment": align, "thresholds": thresholds},
        )
        self.assertEqual(len(findings_bad_ref), 1)

        # Resistor voltage & hyphen/tight-% cap rating separation
        self.assertEqual(normalize_component_value("100nF-50V-X7R", "C1"), "100nF")
        self.assertNotEqual(
            _extract_passive_rating_key("10M 1% 200V", "R"),
            _extract_passive_rating_key("10M 1% 50V", "R"),
        )
        self.assertNotEqual(
            _extract_passive_rating_key("100nF±10%50V", "C"),
            _extract_passive_rating_key("100nF±10%6.3V", "C"),
        )

    def test_parser_chinese_side_unit_headers_and_excellon_metric_tz(self) -> None:
        from jlc_fab_verify.fab_parser import _normalize_side, _parse_cpl_file, parse_excellon_drills

        for tok in ("底面", "背面", "底部", "下层", "back", "B.Cu", "2"):
            self.assertEqual(_normalize_side(tok), "bottom", f"Failed bottom alias: {tok}")

        with tempfile.TemporaryDirectory() as tmp:
            cpl_p = Path(tmp) / "cpl_cn.tsv"
            cpl_p.write_text(
                "Exported: 2027, EasyEDA Pro\n"
                "位号\t中心X(mm)\t中心Y(mm)\t面\t旋转角度(°)\n"
                "R1\t10.5\t20.25\t底面\t90°\n",
                encoding="utf-8",
            )
            rows = _parse_cpl_file(cpl_p)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].designator, "R1")
            self.assertEqual(rows[0].side, "bottom")
            self.assertAlmostEqual(rows[0].mid_x_mm, 10.5, places=3)

            drl_p = Path(tmp) / "kicad_metric.drl"
            drl_p.write_text(
                "M48\n"
                "METRIC,TZ\n"
                "T01F00S00B00H00C0.35\n"
                "%\n"
                "T01X12500Y25000 ; via\n"
                "G05X15000 Y30000\n"
                "M30\n"
                "X99999Y99999\n",
                encoding="utf-8",
            )
            unit, holes = parse_excellon_drills(drl_p, is_plated=True, source_name="kicad_metric.drl")
            self.assertEqual(unit, "mm")
            self.assertEqual(len(holes), 2)
            self.assertAlmostEqual(holes[0].x_mm, 12.5, places=3)
            self.assertAlmostEqual(holes[0].y_mm, 25.0, places=3)
            self.assertAlmostEqual(holes[1].x_mm, 15.0, places=3)
            self.assertAlmostEqual(holes[1].y_mm, 30.0, places=3)

    def test_upgrade_1_and_2_diff_swipe_blink_waivers_and_mcp_validation(self) -> None:
        node_bin = shutil.which("node")
        before_zip = REPO_ROOT / "examples" / "board_b_4layer" / "fab_clean.zip"
        after_zip = REPO_ROOT / "examples" / "board_c_variant" / "fab_default_clean.zip"

        # MCP rejects resolution_um=0 explicitly (does NOT silently default to 25.0)
        resp_bad = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 73,
                "method": "tools/call",
                "params": {
                    "name": "diff_fab_revisions",
                    "arguments": {
                        "before_package": str(before_zip),
                        "after_package": str(before_zip),
                        "resolution_um": 0,
                    },
                },
            }
        )
        self.assertTrue(resp_bad["result"].get("isError"))

        with tempfile.TemporaryDirectory() as tmp:
            out_d = Path(tmp) / "diff_waive"
            res = diff_fabrication_packages(
                before_zip,
                after_zip,
                out_d,
                ignore_risk_codes=["BOM_COMPONENT_REMOVED", "COPPER_REMOVED_SIGNIFICANT"],
            )
            self.assertIsInstance(res.get("waived_risk_flags"), list)
            html_txt = (out_d / "diff_report.html").read_text(encoding="utf-8")
            self.assertIn("mode-swipe", html_txt)
            self.assertIn("mode-blink", html_txt)
            self.assertIn("swipe-range", html_txt)
            self.assertIn("before_uris", html_txt)
            self.assertNotIn("innerHTML", html_txt)
            if node_bin:
                scripts = [m.group(1) for m in re.finditer(r"<script[^>]*>([\s\S]*?)</script>", html_txt)]
                self.assertEqual(len(scripts), 1)
                nr = subprocess.run([node_bin, "--check"], input=scripts[0], capture_output=True, text=True, check=False)
                self.assertEqual(nr.returncode, 0, nr.stderr)

            # CLI --ignore-risk + --fail-on-warn
            rc_fail = cli_main(
                [
                    "diff",
                    "--before",
                    str(before_zip),
                    "--after",
                    str(after_zip),
                    "--out",
                    str(Path(tmp) / "diff_cli_warn"),
                    "--fail-on-warn",
                ]
            )
            # If board_b vs board_c triggers any risk flag, --fail-on-warn returns 1; if identical risks=0, returns 0
            if res["risk_flags"] or res["waived_risk_flags"]:
                self.assertEqual(rc_fail, 1)

    def test_upgrade_3_and_4_verify_pack_tamper_detection_watch_and_panel_checklist(self) -> None:
        from jlc_fab_verify.safety import verify_evidence_pack

        proj = REPO_ROOT / "examples" / "board_b_4layer" / "project"
        pkg = REPO_ROOT / "examples" / "board_b_4layer" / "fab_clean.zip"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            rep_dir = tmp_p / "pack_out"
            rc = cli_main(
                [
                    "--project",
                    str(proj),
                    "--package",
                    str(pkg),
                    "--out",
                    str(rep_dir),
                    "--report-format",
                    "all",
                    "--overlay-format",
                    "none",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((rep_dir / "evidence_manifest.json").is_file())

            # Clean pack verifies OK (exit 0)
            vp_ok = verify_evidence_pack(rep_dir)
            self.assertTrue(vp_ok["ok"])
            self.assertEqual(vp_ok["code"], "VERIFIED")
            self.assertEqual(cli_main(["verify-pack", str(rep_dir)]), 0)

            # Tamper a single byte in agent_report.json -> verify-pack MUST fail (exit 1)
            ar_p = rep_dir / "agent_report.json"
            ar_p.write_text(ar_p.read_text(encoding="utf-8") + " ", encoding="utf-8")
            vp_bad = verify_evidence_pack(rep_dir)
            self.assertFalse(vp_bad["ok"])
            self.assertEqual(vp_bad["code"], "TAMPERED_OR_INCOMPLETE")
            self.assertEqual(cli_main(["verify-pack", str(rep_dir)]), 1)

            # Watch mode --max-runs 1 detects package in watch-dir cleanly
            watch_dir = tmp_p / "exports"
            watch_dir.mkdir()
            shutil.copy2(pkg, watch_dir / "rev1.zip")
            watch_out = tmp_p / "watch_out"
            rc_w = cli_main(
                [
                    "watch",
                    "--project",
                    str(proj),
                    "--watch-dir",
                    str(watch_dir),
                    "--out",
                    str(watch_out),
                    "--interval",
                    "0.2",
                    "--max-runs",
                    "1",
                ]
            )
            self.assertEqual(rc_w, 0)
            self.assertTrue((watch_out / "run_001_rev1" / "evidence_manifest.json").is_file())

        # In-EDA panel renders free_proto_checklist pills & real .epcb2 footprint UUID check exists
        iframe_txt = (REPO_ROOT / "extensions" / "easyeda-pro" / "iframe" / "index.html").read_text(encoding="utf-8")
        self.assertIn("free_proto_checklist", iframe_txt)
        self.assertIn("fp-chk-pill", iframe_txt)
        self.assertNotIn("innerHTML", iframe_txt)
        idx_js = (REPO_ROOT / "extensions" / "easyeda-pro" / "src" / "index.js").read_text(encoding="utf-8")
        self.assertIn('"key"\\s*:\\s*"Footprint"', idx_js)
        self.assertIn("free_proto_checklist", idx_js)
        for doc_name in ("SECURITY.md", "CONTRIBUTING.md", "CHANGELOG.md"):
            self.assertTrue((REPO_ROOT / doc_name).is_file(), f"Missing {doc_name}")

    def test_audit3_manifest_full_payload_project_sha_and_diff_pack(self) -> None:
        from jlc_fab_verify.safety import EVIDENCE_MANIFEST_NAME, verify_evidence_pack

        proj_a = REPO_ROOT / "examples" / "board_a_2layer" / "project"
        pkg_a = REPO_ROOT / "examples" / "board_a_2layer" / "fab_clean.zip"
        pkg_b = REPO_ROOT / "examples" / "board_b_4layer" / "fab_clean.zip"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            # 1. Verify project_sha256 is populated (64 hex chars) and forging verdict fails verify-pack
            out_a = tmp_p / "out_a"
            rc_a = cli_main(
                [
                    "--project",
                    str(proj_a),
                    "--package",
                    str(pkg_a),
                    "--out",
                    str(out_a),
                    "--report-format",
                    "md",
                    "--overlay-format",
                    "none",
                ]
            )
            self.assertEqual(rc_a, 1)
            vp_a = verify_evidence_pack(out_a)
            self.assertTrue(vp_a["ok"])
            self.assertEqual(len(vp_a["inputs"]["project_sha256"]), 64)
            self.assertEqual(len(vp_a["inputs"]["package_sha256"]), 64)

            # Forge FAIL -> PASS without updating manifest_sha256 -> MUST FAIL
            mp = out_a / EVIDENCE_MANIFEST_NAME
            raw_m = json.loads(mp.read_text(encoding="utf-8"))
            raw_m["verdict"] = "PASS"
            mp.write_text(json.dumps(raw_m, indent=2), encoding="utf-8")
            vp_forged = verify_evidence_pack(out_a)
            self.assertFalse(vp_forged["ok"])
            self.assertFalse(vp_forged["manifest_digest_ok"])

            # Malformed root JSON & bad size_bytes must return MANIFEST_INVALID cleanly (no crash)
            mp.write_text("[]", encoding="utf-8")
            self.assertEqual(verify_evidence_pack(out_a)["code"], "MANIFEST_INVALID")
            mp.write_text(json.dumps({"files": [{"path": "report.md", "size_bytes": None, "sha256": "a"}]}), encoding="utf-8")
            self.assertEqual(verify_evidence_pack(out_a)["code"], "MANIFEST_INVALID")

            # Nested evidence_manifest.json inside subdir must be caught as unexpected
            out_nested = tmp_p / "out_nested"
            cli_main(["--project", str(proj_a), "--package", str(pkg_a), "--out", str(out_nested), "--report-format", "md", "--overlay-format", "none"])
            (out_nested / "sub").mkdir()
            (out_nested / "sub" / EVIDENCE_MANIFEST_NAME).write_text("{}", encoding="utf-8")
            vp_nested = verify_evidence_pack(out_nested)
            self.assertFalse(vp_nested["ok"])
            self.assertIn("sub/evidence_manifest.json", vp_nested["unexpected"])

            # 2. Standalone jlc-verify diff emits evidence_manifest.json passing verify-pack
            out_diff = tmp_p / "out_diff"
            self.assertEqual(
                cli_main(["diff", "--before", str(pkg_b), "--after", str(pkg_a), "--out", str(out_diff)]),
                0,
            )
            vp_diff = verify_evidence_pack(out_diff)
            self.assertTrue(vp_diff["ok"], f"diff pack failed verify-pack: {vp_diff}")
            self.assertEqual(len(vp_diff["inputs"]["before_sha256"]), 64)
            self.assertEqual(len(vp_diff["inputs"]["after_sha256"]), 64)

    def test_audit3_action_artifact_and_showcase_verify_pack_zero_path_leaks(self) -> None:
        import build_pages_site as bps
        import github_action_run as gar
        from jlc_fab_verify.safety import verify_evidence_pack

        proj_b = REPO_ROOT / "examples" / "board_b_4layer" / "project"
        pkg_b = REPO_ROOT / "examples" / "board_b_4layer" / "fab_clean.zip"
        pkg_c = REPO_ROOT / "examples" / "board_c_variant" / "fab_default_clean.zip"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            act_out = tmp_p / "action_out"
            rc = gar.main(
                [
                    "--project",
                    str(proj_b),
                    "--package",
                    str(pkg_b),
                    "--before-package",
                    str(pkg_c),
                    "--ignore-diff-risks",
                    "BOM_COMPONENT_REMOVED\nCOPPER_REMOVED_SIGNIFICANT",
                    "--out-dir",
                    str(act_out),
                    "--post-pr-comment",
                    "false",
                ]
            )
            self.assertEqual(rc, 0)
            vp_act = verify_evidence_pack(act_out)
            self.assertTrue(vp_act["ok"], f"Action artifact verify-pack failed: {vp_act}")

            # Build full Pages showcase and verify EVERY scenario + diff passes verify-pack & zero local paths
            site_out = tmp_p / "site"
            bps.build_site(site_out)
            sc_root = site_out / "showcase"
            for sc_name in (
                "01_board_b_clean",
                "02_board_b_compound_defects",
                "03_board_c_variant_lite_leak",
                "04_board_a_2layer_natural_open",
                "05_guardrails_scale_1pct",
                "06_board_b_revision_diff",
            ):
                vp = verify_evidence_pack(sc_root / sc_name)
                self.assertTrue(vp["ok"], f"Showcase {sc_name} verify-pack failed: {vp}")
            repo_str = str(REPO_ROOT).lower()
            repo_posix = REPO_ROOT.as_posix().lower()
            for fpath in sc_root.rglob("*"):
                if fpath.is_file() and fpath.suffix.lower() in {".json", ".md"}:
                    txt_l = fpath.read_text(encoding="utf-8", errors="ignore").lower()
                    self.assertNotIn(repo_str, txt_l, f"Local path leaked in {fpath}")
                    self.assertNotIn(repo_posix, txt_l, f"Local POSIX path leaked in {fpath}")

    def test_audit3_html_tab_routing_excellon_m71_and_cpl_mil_units(self) -> None:
        from jlc_fab_verify.fab_parser import _parse_cpl_file, parse_excellon_drills

        # html_report.py must NOT call nonexistent setViewMode("findings")
        hr_src = (REPO_ROOT / "src" / "jlc_fab_verify" / "html_report.py").read_text(encoding="utf-8")
        self.assertNotIn('setViewMode("findings")', hr_src)
        self.assertIn("const target = reqHash || reqTab;", hr_src)

        with tempfile.TemporaryDirectory() as tmp:
            # Excellon METRIC,TZ,0000.00000 + body M71 must keep 4:5 format (12.5mm, 25.0mm)
            drl_p = Path(tmp) / "m71_fmt.drl"
            drl_p.write_text(
                "M48\n"
                "METRIC,TZ,0000.00000\n"
                "T01C0.30\n"
                "%\n"
                "M71\n"
                "T01\n"
                "X01250000Y02500000\n"
                "M30\n",
                encoding="utf-8",
            )
            unit, holes = parse_excellon_drills(drl_p, is_plated=True, source_name="m71_fmt.drl")
            self.assertEqual(unit, "mm")
            self.assertEqual(len(holes), 1)
            self.assertAlmostEqual(holes[0].x_mm, 12.5, places=3)
            self.assertAlmostEqual(holes[0].y_mm, 25.0, places=3)

            # CPL header Mid X (mil) converts unitless cell values from mil to mm
            cpl_p = Path(tmp) / "cpl_mil.csv"
            cpl_p.write_text(
                "Designator,Mid X (mil),Mid Y (mil),Layer,Rotation\n"
                "R1,1000,2000,Top,0\n",
                encoding="utf-8",
            )
            rows = _parse_cpl_file(cpl_p)
            self.assertEqual(len(rows), 1)
            self.assertAlmostEqual(rows[0].mid_x_mm, 25.4, places=3)
            self.assertAlmostEqual(rows[0].mid_y_mm, 50.8, places=3)

    def test_audit3_zero_coord_pads_and_slash_wattage_resistors(self) -> None:
        # Pad at x_mm=0.0 must NOT fall back to cx=10.0
        truth = {
            "components": [
                {
                    "designator": "U1",
                    "component_key": "ck_u1",
                    "pcb_primitive_id": "p_u1",
                    "bom_status": "in_bom",
                    "side": "top",
                    "x_mm": 10.0,
                    "y_mm": 20.0,
                    "rotation_deg": 0.0,
                    "footprint_norm": "mod_zero",
                }
            ],
            "pads": [
                {"component_key": "ck_u1", "pad_number": "1", "x_mm": 0.0, "y_mm": 20.0, "width_mm": 1.0, "height_mm": 1.0},
                {"component_key": "ck_u1", "pad_number": "2", "x_mm": 4.0, "y_mm": 20.0, "width_mm": 1.0, "height_mm": 1.0},
            ],
        }
        align = {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0, "scale_factor": 1.0, "mirror_x": False}
        fab_idx = {"files": {"cpl_file": "cpl.csv"}, "alignment": align}
        thresholds = {"cpl_mm": 0.5, "cpl_deg": 5.0}
        pkg = ParsedFabPackage(
            package_path="mem",
            package_sha256="0" * 64,
            files={"cpl_file": "cpl.csv"},
            unit_detected="mm",
            cpl_rows=[
                CplRow(designator="U1", mid_x_mm=2.0, mid_y_mm=20.0, rotation_deg=0.0, side="top", ref_x_mm=10.0, ref_y_mm=20.0)
            ],
        )
        self.assertEqual(
            check_cpl.run_check(truth, {"parsed_fab": pkg, "fab_index": fab_idx, "alignment": align, "thresholds": thresholds}),
            [],
        )
        ibom = build_interactive_bom_groups(truth)
        self.assertEqual(ibom[0]["parts"][0]["pin1_mm"], [0.0, 20.0])

        # Slash-delimited wattage ratings: 100/1W -> 100R + 1W, 470/2W -> 470R + 2W, 4.7/1W -> 4.7R + 1W
        self.assertEqual(normalize_component_value("100/1W", "R1"), "100R")
        self.assertEqual(_extract_passive_rating_key("100/1W", "R"), ("", "", "", "1W"))
        self.assertEqual(normalize_component_value("470/2W", "R2"), "470R")
        self.assertEqual(_extract_passive_rating_key("470/2W", "R"), ("", "", "", "2W"))
        self.assertEqual(normalize_component_value("4.7/1W", "R3"), "4.7R")
        self.assertEqual(_extract_passive_rating_key("4.7/1W", "R"), ("", "", "", "1W"))
        self.assertEqual(normalize_component_value("10k 1/10W", "R4"), "10k")
        self.assertEqual(_extract_passive_rating_key("10k 1/10W", "R"), ("", "", "", "0.1W"))

    def test_audit3_mcp_bool_validation_and_watch_hardening(self) -> None:
        pkg = str(REPO_ROOT / "examples" / "board_b_4layer" / "fab_clean.zip")
        for bad_args in (
            {"before_package": pkg, "after_package": pkg, "resolution_um": True},
            {"before_package": pkg, "after_package": pkg, "ignore_risk_codes": "BOM_COMPONENT_REMOVED"},
        ):
            resp = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 74,
                    "method": "tools/call",
                    "params": {"name": "diff_fab_revisions", "arguments": bad_args},
                }
            )
            self.assertTrue(resp["result"].get("isError"), f"Expected error for {bad_args}")

        proj_a = REPO_ROOT / "examples" / "board_a_2layer" / "project"
        pkg_a = REPO_ROOT / "examples" / "board_a_2layer" / "fab_clean.zip"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            wdir = tmp_p / "w"
            wdir.mkdir()
            # Invalid --interval inf -> EXIT_INPUT_ERROR
            rc_inf = cli_main(["watch", "--project", str(proj_a), "--watch-dir", str(wdir), "--out", str(tmp_p / "o1"), "--interval", "inf"])
            self.assertEqual(rc_inf, EXIT_INPUT_ERROR)
            # Legacy .eprj project -> EXIT_PARSE_OR_ALIGN_ERROR
            leg = tmp_p / "old.eprj"
            leg.write_text("legacy", encoding="utf-8")
            rc_leg = cli_main(["watch", "--project", str(leg), "--watch-dir", str(wdir), "--out", str(tmp_p / "o2")])
            self.assertEqual(rc_leg, EXIT_PARSE_OR_ALIGN_ERROR)
            # 0-byte file skipped; defect board returns exit 1 on --max-runs 1
            (wdir / "empty.zip").write_bytes(b"")
            shutil.copy2(pkg_a, wdir / "board_a.zip")
            rc_def = cli_main(
                ["watch", "--project", str(proj_a), "--watch-dir", str(wdir), "--out", str(tmp_p / "o3"), "--interval", "0.2", "--max-runs", "1"]
            )
            self.assertEqual(rc_def, 1)


if __name__ == "__main__":
    unittest.main()
