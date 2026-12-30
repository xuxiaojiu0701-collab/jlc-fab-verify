"""Tests for v0.5.0 cost optimizer, interactive iBOM tab, and zero-exe quick offline check."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify.cost_optimizer import (
    analyze_order_cost_tips,
    build_interactive_bom_groups,
    normalize_component_value,
    normalize_package_key,
)
from jlc_fab_verify.html_report import write_interactive_html_report

EXT_JS = ROOT_DIR / "extensions" / "easyeda-pro" / "src" / "index.js"
IFRAME_HTML = ROOT_DIR / "extensions" / "easyeda-pro" / "iframe" / "index.html"


class TestV050CostIbomAndQuickCheck(unittest.TestCase):
    def test_passive_value_and_package_normalization(self) -> None:
        self.assertEqual(normalize_component_value("0.1uF", "C1"), "100nF")
        self.assertEqual(normalize_component_value("100nF 50V 10%", "C2"), "100nF")
        self.assertEqual(normalize_component_value("4k7", "R1"), "4.7k")
        self.assertEqual(normalize_component_value("10kΩ 1%", "R2"), "10k")
        self.assertEqual(normalize_package_key("R_0603_1608Metric"), "0603")
        self.assertEqual(normalize_package_key("C0402"), "0402")

    def test_cost_optimizer_detects_near_miss_multi_lcsc_and_minor_side(self) -> None:
        dt = {
            "meta": {"project_id": "cost_demo", "layer_count": 4},
            "board_outline_mm": [[0.0, 0.0], [100.8, 0.0], [100.8, 98.0], [0.0, 98.0]],
            "components": [
                {"component_key": "cmp_1", "designator": "C1", "footprint_norm": "C0603", "lcsc_code": "C14663", "side": "top", "x_mm": 10.0, "y_mm": 10.0, "bom_status": "in_bom"},
                {"component_key": "cmp_2", "designator": "C2", "footprint_norm": "C0603", "lcsc_code": "C99999", "side": "top", "x_mm": 14.0, "y_mm": 10.0, "bom_status": "in_bom"},
                {"component_key": "cmp_3", "designator": "R1", "footprint_norm": "R0603", "lcsc_code": "C25804", "side": "bottom", "x_mm": 20.0, "y_mm": 20.0, "bom_status": "in_bom"},
                {"component_key": "cmp_4", "designator": "U1", "footprint_norm": "QFN-16", "lcsc_code": "", "side": "top", "x_mm": 30.0, "y_mm": 30.0, "bom_status": "in_bom"},
            ],
            "pads": [
                {"component_key": "cmp_1", "x_mm": 10.0, "y_mm": 10.0, "width_mm": 0.8, "height_mm": 0.8, "hole_diameter_mm": 0.0},
                {"component_key": "cmp_3", "x_mm": 20.0, "y_mm": 20.0, "width_mm": 0.8, "height_mm": 0.8, "hole_diameter_mm": 0.0},
            ],
            "vias": [{"x_mm": 5.0, "y_mm": 5.0, "hole_diameter_mm": 0.15, "outer_diameter_mm": 0.35}],
        }
        bom_rows = [
            {"designator": "C1", "value": "100nF", "footprint": "C0603", "lcsc_code": "C14663"},
            {"designator": "C2", "value": "0.1uF", "footprint": "0603", "lcsc_code": "C99999"},
            {"designator": "R1", "value": "10kΩ", "footprint": "R0603", "lcsc_code": "C25804"},
        ]
        res = analyze_order_cost_tips(dt, bom_rows)
        self.assertTrue(res["near_miss_free_proto"])
        self.assertEqual(res["free_proto_excess_mm"]["dx_mm"], 0.8)
        self.assertEqual(res["extra_feeder_count"], 1)
        self.assertEqual(len(res["duplicate_spec_groups"]), 1)
        self.assertEqual(res["missing_lcsc_count"], 1)
        codes = {t["code"] for t in res["tips"]}
        self.assertIn("FREE_PROTO_NEAR_MISS", codes)
        self.assertIn("DUPLICATE_SPEC_MULTI_LCSC", codes)
        self.assertIn("DOUBLE_SIDE_MINOR_SMT", codes)
        self.assertIn("SMALL_DRILL_TIER_ML", codes)
        self.assertIn("MISSING_LCSC_PARTS", codes)

        ibom = build_interactive_bom_groups(dt, bom_rows)
        self.assertTrue(len(ibom) >= 3)
        self.assertEqual(sum(len(g["parts"]) for g in ibom), 4)

    def test_html_report_includes_ibom_cost_tips_and_zero_innerhtml(self) -> None:
        dt = {
            "meta": {"project_id": "ibom_test", "layer_count": 2},
            "board_outline_mm": [[0.0, 0.0], [101.2, 0.0], [101.2, 60.0], [0.0, 60.0]],
            "cutouts": [],
            "components": [
                {"component_key": "cmp_1", "pcb_primitive_id": "e1", "designator": "C1", "footprint_norm": "C0603", "lcsc_code": "C14663", "side": "top", "x_mm": 10.0, "y_mm": 10.0, "rotation_deg": 0.0, "bom_status": "in_bom"},
                {"component_key": "cmp_2", "pcb_primitive_id": "e2", "designator": "C2", "footprint_norm": "C0603", "lcsc_code": "C14663", "side": "top", "x_mm": 15.0, "y_mm": 10.0, "rotation_deg": 0.0, "bom_status": "in_bom"},
            ],
            "pads": [
                {"component_key": "cmp_1", "x_mm": 10.0, "y_mm": 10.0, "width_mm": 0.8, "height_mm": 0.8, "hole_diameter_mm": 0.0, "layer": "top"},
                {"component_key": "cmp_2", "x_mm": 15.0, "y_mm": 10.0, "width_mm": 0.8, "height_mm": 0.8, "hole_diameter_mm": 0.0, "layer": "top"},
            ],
            "vias": [],
            "nets": [],
        }
        fab_index = {
            "alignment": {"scale_factor": 1.0, "max_residual_mm": 0.0, "passed": True, "tx_mm": 0.0, "ty_mm": 0.0, "angle_deg": 0.0}
        }
        verify_findings = {
            "schema_version": "1.0",
            "tool_version": "0.5.0",
            "truth_mode": "direct",
            "variant": "default",
            "layer_count": 2,
            "coverage": ["bom_cpl"],
            "limitations": [],
            "summary": {
                "status": "pass",
                "counts_by_severity": {"fatal": 0, "error": 0, "warn": 0},
                "runtime_ms": 12,
                "peak_memory_mb": 42.0,
                "threshold_used": {"pad_mask_mm": 0.05, "stencil_mm": 0.05, "drill_mm": 0.05, "cpl_mm": 0.2, "cpl_deg": 2.0},
                "degraded_checks": [],
            },
            "findings": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            out_html = out_dir / "report.html"
            write_interactive_html_report(out_html, dt, fab_index, verify_findings, overlay_format="none", out_dir=out_dir)
            html_txt = out_html.read_text(encoding="utf-8")
            self.assertIn("btn-view-ibom", html_txt)
            self.assertIn("ibom-hl-layer", html_txt)
            self.assertIn("cost-tips-strip", html_txt)
            self.assertIn("免费打样券卡线", html_txt)
            self.assertNotIn("innerHTML", html_txt)
            self.assertTrue((out_dir / "order_cost_tips.json").is_file())
            tips_json = json.loads((out_dir / "order_cost_tips.json").read_text(encoding="utf-8"))
            self.assertTrue(tips_json["near_miss_free_proto"])

    def test_extension_zero_exe_quick_offline_check_via_node(self) -> None:
        iframe_txt = IFRAME_HTML.read_text(encoding="utf-8")
        self.assertIn("btn-verify-quick", iframe_txt)
        self.assertIn("signoff-cost-tips", iframe_txt)
        self.assertNotIn("innerHTML", iframe_txt)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")

        script = r"""
const path = require("path");
const extPath = process.argv[1];
const published = [];
global.eda = {
  sys_Message: { showToastMessage: () => {} },
  sys_MessageBus: { rpcService: () => {}, publish: (t, p) => published.push({ t, p }) },
  pcb_PrimitiveComponent: {
    getAll: async () => ([
      { getState_Designator: () => "C1", getState_PrimitiveId: () => "p1", getState_X: () => 400, getState_Y: () => 400, getState_Layer: () => 1, getState_Footprint: () => ({ name: "C0603" }), getState_Value: () => "100nF", getState_OtherProperty: () => ({ "Supplier Part": "C14663" }) },
      { getState_Designator: () => "C2", getState_PrimitiveId: () => "p2", getState_X: () => 500, getState_Y: () => 400, getState_Layer: () => 1, getState_Footprint: () => ({ name: "0603" }), getState_Value: () => "0.1uF", getState_OtherProperty: () => ({ "Supplier Part": "C99999" }) },
      { getState_Designator: () => "R1", getState_PrimitiveId: () => "p3", getState_X: () => 600, getState_Y: () => 400, getState_Layer: () => 2, getState_Footprint: () => ({ name: "R0603" }), getState_Value: () => "?", getState_OtherProperty: () => ({ "Supplier Part": "BADCODE" }) },
      { getState_Designator: () => "R1", getState_PrimitiveId: () => "p4", getState_X: () => 650, getState_Y: () => 400, getState_Layer: () => 1, getState_Footprint: () => ({ name: "R0603" }), getState_Value: () => "10k", getState_OtherProperty: () => ({}) }
    ])
  }
};
const ext = require(path.resolve(extPath));
(async () => {
  const rep = await ext.runQuickOfflineCheck({ autoOpenPanel: false });
  const codes = rep.findings.map((f) => f.root_cause_code);
  console.log(JSON.stringify({ source_type: rep.source_type, status: rep.status, codes, tips: rep.board_summary.cost_tips.tips.length }));
})();
"""
        res = subprocess.run([node_bin, "-e", script, str(EXT_JS)], capture_output=True, text=True, check=True)
        out = json.loads(res.stdout.strip())
        self.assertEqual(out["source_type"], "quick_offline")
        self.assertEqual(out["status"], "fail")
        for expected_code in (
            "BOM_DUPLICATE_ROW",
            "BOM_LCSC_FORMAT_INVALID",
            "BOM_PLACEHOLDER_VALUE",
        ):
            self.assertIn(expected_code, out["codes"])
        # v0.6.1: cost-saving multi-LCSC tip stays in cost_tips, not main defect findings
        self.assertNotIn("DUPLICATE_SPEC_MULTI_LCSC", out["codes"])
        self.assertGreaterEqual(out["tips"], 2)


if __name__ == "__main__":
    unittest.main()
