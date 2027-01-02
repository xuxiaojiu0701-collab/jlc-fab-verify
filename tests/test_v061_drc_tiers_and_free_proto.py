"""v0.6.1 tests: DRC-safe advisory tiering, unified free-proto check, iBOM button & quick check."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from jlc_fab_verify.agent_report import (
    ADVISORY_ROOT_CAUSE_CODES,
    classify_finding_tier,
    render_agent_markdown,
)
from jlc_fab_verify.cost_optimizer import analyze_order_cost_tips, evaluate_jlc_free_proto
from jlc_fab_verify.eda_bridge import normalize_findings_payload
from jlc_fab_verify.explain_zh import build_zh_summary, explain_finding_zh
from jlc_fab_verify.runner import run_verification

REPO_ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = REPO_ROOT / "extensions" / "easyeda-pro"
BOARD_B_PROJ = REPO_ROOT / "examples" / "board_b_4layer" / "project"
BOARD_B_ZIP = REPO_ROOT / "examples" / "board_b_4layer" / "fab_clean.zip"


class TestV061DrcTiersAndFreeProto(unittest.TestCase):
    def test_evaluate_jlc_free_proto_single_source_of_truth(self) -> None:
        r4_ok = evaluate_jlc_free_proto(4, 96.52, 49.53)
        self.assertTrue(r4_ok["jlc_free_proto_eligible"])
        self.assertEqual(r4_ok["jlc_free_proto_tier"], "free_1_4l_100x100")
        self.assertFalse(r4_ok["near_miss"])
        self.assertIn("外接矩形", r4_ok["sizing_basis_note_zh"])

        r4_near = evaluate_jlc_free_proto(2, 102.0, 60.0)
        self.assertFalse(r4_near["jlc_free_proto_eligible"])
        self.assertTrue(r4_near["near_miss"])
        self.assertEqual(r4_near["free_proto_excess_mm"]["dx_mm"], 2.0)

        r6_ok = evaluate_jlc_free_proto(6, 80.0, 80.0)
        self.assertTrue(r6_ok["jlc_free_proto_eligible"])
        self.assertEqual(r6_ok["jlc_free_proto_tier"], "free_6l_100x100")

        r6_near = evaluate_jlc_free_proto(6, 102.5, 80.0)
        self.assertFalse(r6_near["jlc_free_proto_eligible"])
        self.assertTrue(r6_near["near_miss"])

        r8_paid = evaluate_jlc_free_proto(8, 40.0, 40.0)
        self.assertFalse(r8_paid["jlc_free_proto_eligible"])
        self.assertEqual(r8_paid["jlc_free_proto_tier"], "paid_multilayer")

        truth = {
            "meta": {"layer_count": 4},
            "board_outline_mm": [[0, 0], [96.52, 0], [96.52, 49.53], [0, 49.53]],
            "components": [],
            "pads": [],
            "vias": [],
        }
        tips = analyze_order_cost_tips(truth)
        self.assertTrue(tips["jlc_free_proto_eligible"])
        self.assertEqual(tips["jlc_free_proto_tier"], "free_1_4l_100x100")
        self.assertIn("外接矩形", tips["sizing_basis_note_zh"])

    def test_advisory_tiering_avoids_drc_conflict(self) -> None:
        for rcc in (
            "DRILL_ANNULAR_RING_VIOLATION",
            "DRILL_TOO_CLOSE_TO_EDGE",
            "STENCIL_AREA_RATIO",
            "BOM_LCSC_FORMAT_INVALID",
            "DUPLICATE_SPEC_MULTI_LCSC",
        ):
            self.assertIn(rcc, ADVISORY_ROOT_CAUSE_CODES)
            self.assertEqual(classify_finding_tier({"severity": "warn", "actual": ""}, rcc), "advisory")

        self.assertEqual(
            classify_finding_tier(
                {"severity": "warn", "actual": "2 Gerber outline arc segments"},
                "OUTLINE_GEOMETRY_MISMATCH",
            ),
            "advisory",
        )
        self.assertEqual(
            classify_finding_tier(
                {"severity": "error", "actual": "Outline bbox delta 1.2 mm"},
                "OUTLINE_GEOMETRY_MISMATCH",
            ),
            "parity",
        )
        self.assertEqual(
            classify_finding_tier({"severity": "warn", "actual": "missing THT CPL"}, "CPL_MISSING_COMPONENT"),
            "advisory",
        )
        self.assertEqual(
            classify_finding_tier({"severity": "error", "actual": "missing SMD CPL"}, "CPL_MISSING_COMPONENT"),
            "parity",
        )
        self.assertEqual(
            classify_finding_tier({"severity": "fatal", "actual": "net short"}, "COPPER_NET_SHORT"),
            "parity",
        )

        # normalize_findings_payload attaches finding_tier & tier-aware zh summary
        payload = normalize_findings_payload(
            {
                "schema_version": "1.0",
                "tool_version": "0.6.1",
                "variant": "default",
                "layer_count": 4,
                "summary": {
                    "status": "pass",
                    "counts_by_severity": {"fatal": 0, "error": 0, "warn": 1},
                },
                "findings": [
                    {
                        "finding_id": "F-0001",
                        "check_type": "drill",
                        "severity": "warn",
                        "layer": "multi",
                        "net_names": ["GND"],
                        "designators": [],
                        "pcb_primitive_ids": ["v1"],
                        "location_mm": {"x": 10.0, "y": 10.0, "bbox_mm": [9.5, 9.5, 10.5, 10.5]},
                        "expected": "Annular ring >= 0.075 mm (advisory; follow EasyEDA Pro DRC)",
                        "actual": "Annular ring 0.060 mm",
                        "delta": 0.015,
                        "delta_unit": "mm",
                        "confidence": "high",
                        "evidence_crop_path": None,
                    }
                ],
            }
        )
        self.assertEqual(payload["advisory_count"], 1)
        self.assertEqual(payload["findings"][0]["finding_tier"], "advisory")
        self.assertIn("参考提示", payload["zh_summary"])
        self.assertIn("不阻断", payload["zh_summary"])

        zh_tented = explain_finding_zh({"designators": ["TP1"], "layer": "top"}, "PAD_TENTED_NO_MASK_OPENING")
        self.assertIn("盖油测试点", zh_tented["zh_impact"])

        zh_sum = build_zh_summary({"fatal": 0, "error": 0, "warn": 2, "total": 2}, advisory_count=2)
        self.assertIn("交付等价性核验通过", zh_sum)

        md = render_agent_markdown(
            {
                "verdict": "PASS",
                "board": {
                    "project_id": "p1",
                    "variant": "default",
                    "layer_count": 4,
                    "alignment_passed": True,
                    "max_residual_mm": 0.0,
                    "scale_factor": 1.0,
                },
                "counts": {"fatal": 0, "error": 0, "warn": 1, "total": 1},
                "token_budget_stats": {"group_count": 1, "approx_tokens": 100},
                "runtime_ms": 10.0,
                "peak_memory_mb": 20.0,
                "degraded_checks": [],
                "root_cause_groups": [
                    {
                        "group_id": "RCG-01",
                        "root_cause_code": "DRILL_ANNULAR_RING_VIOLATION",
                        "severity": "warn",
                        "check_type": "drill",
                        "count": 1,
                        "designators": [],
                        "net_names": ["GND"],
                        "layers": ["multi"],
                        "likely_cause": "Annular ring advisory",
                        "affected_locations_mm": [
                            {"finding_id": "F-0001", "x": 1.0, "y": 2.0, "designators": [], "net_names": ["GND"], "actual": "Annular ring 0.06 mm"}
                        ],
                        "truncated_count": 0,
                        "remediation_steps": ["Verify against EasyEDA Pro DRC."],
                    }
                ],
                "reverify_command": "jlc-verify ...",
            }
        )
        self.assertIn("Delivery Parity (Zero DRC Conflict)", md)
        self.assertIn("Advisory Notes", md)

    def test_agent_mode_writes_order_cost_tips_sidecar_and_html_always_shows_strip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out_agent = Path(td) / "agent_only"
            code, vf, _written = run_verification(
                project_path=BOARD_B_PROJ,
                truth_path=None,
                package_path=BOARD_B_ZIP,
                out_dir=out_agent,
                report_format="agent",
                overlay_format="none",
            )
            self.assertEqual(code, 0)
            self.assertIsNotNone(vf)
            tips_path = out_agent / "order_cost_tips.json"
            self.assertTrue(tips_path.is_file())
            tips_data = json.loads(tips_path.read_text(encoding="utf-8"))
            self.assertTrue(tips_data["jlc_free_proto_eligible"])
            self.assertEqual(tips_data["layer_count"], 4)

            out_html = Path(td) / "html_only"
            code2, _vf2, _written2 = run_verification(
                project_path=BOARD_B_PROJ,
                truth_path=None,
                package_path=BOARD_B_ZIP,
                out_dir=out_html,
                report_format="html",
                overlay_format="svg",
            )
            self.assertEqual(code2, 0)
            html_txt = (out_html / "report.html").read_text(encoding="utf-8")
            # Even with 0 tips on clean Board-B, always show free-proto & cost-check strip
            self.assertIn("免费打样 &amp; 省钱体检", html_txt)
            self.assertIn("符合 1–4L 10×10~100×100mm 免费打样参考尺寸", html_txt)
            self.assertNotIn("innerHTML", html_txt)

    def test_extension_ui_ibom_button_and_zero_innerhtml(self) -> None:
        iframe_html = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
        self.assertIn("v0.6.4", iframe_html)
        self.assertIn("btn-open-ibom", iframe_html)
        self.assertIn("手焊助手 (iBOM)", iframe_html)
        self.assertIn("advisory-section", iframe_html)
        self.assertIn("免费打样 & 省钱体检", iframe_html)
        self.assertNotIn("innerHTML", iframe_html)

    def test_quick_check_detects_layer_count_and_free_proto_size_in_node(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")
        ext_js = EXT_DIR / "src" / "index.js"
        script = r"""
const path = require("path");
const extPath = process.argv[1];
global.eda = {
  sys_Message: { showToastMessage: () => {} },
  sys_MessageBus: { rpcService: () => {}, publish: () => {} },
  pcb_Layer: {
    getAllLayers: async () => ([
      { id: 1, name: "TopLayer", type: "SIGNAL" },
      { id: 15, name: "Inner1", type: "PLANE" },
      { id: 16, name: "Inner2", type: "PLANE" },
      { id: 2, name: "BottomLayer", type: "SIGNAL" },
      { id: 3, name: "TopSilkLayer", type: "SILK" }
    ])
  },
  pcb_PrimitiveLine: {
    getAll: async () => ([
      { getState_Layer: () => 11, getState_StartX: () => 0, getState_StartY: () => 0, getState_EndX: () => 4000, getState_EndY: () => 0 },
      { getState_Layer: () => 11, getState_StartX: () => 4000, getState_StartY: () => 0, getState_EndX: () => 4000, getState_EndY: () => 2000 }
    ])
  },
  pcb_PrimitiveComponent: {
    getAll: async () => ([
      { getState_Designator: () => "C1", getState_PrimitiveId: () => "p1", getState_X: () => 400, getState_Y: () => 400, getState_Layer: () => 1, getState_Footprint: () => ({ name: "C0603" }), getState_Value: () => "100nF", getState_OtherProperty: () => ({ "Supplier Part": "C14663" }) },
      { getState_Designator: () => "C2", getState_PrimitiveId: () => "p2", getState_X: () => 500, getState_Y: () => 400, getState_Layer: () => 1, getState_Footprint: () => ({ name: "0603" }), getState_Value: () => "0.1uF", getState_OtherProperty: () => ({ "Supplier Part": "C99999" }) }
    ])
  }
};
const ext = require(path.resolve(extPath));
(async () => {
  const rep = await ext.runQuickOfflineCheck({ autoOpenPanel: false });
  console.log(JSON.stringify({
    layer_count: rep.layer_count,
    status: rep.status,
    finding_codes: rep.findings.map((f) => f.root_cause_code),
    free_ok: rep.board_summary.jlc_free_proto_eligible,
    board_size_mm: rep.board_summary.board_size_mm,
    tip_codes: rep.board_summary.cost_tips.tips.map((t) => t.code),
  }));
})();
"""
        res = subprocess.run([node_bin, "-e", script, str(ext_js)], capture_output=True, text=True, check=True)
        out = json.loads(res.stdout.strip())
        self.assertEqual(out["layer_count"], 4)
        self.assertEqual(out["status"], "pass")
        self.assertEqual(out["finding_codes"], [])
        self.assertFalse(out["free_ok"])  # 4000 mil = 101.6 mm -> near miss!
        self.assertIn("FREE_PROTO_NEAR_MISS", out["tip_codes"])
        self.assertIn("DUPLICATE_SPEC_MULTI_LCSC", out["tip_codes"])

    def test_v062_quick_check_active_layers_polyline_and_lcsc_guard(self) -> None:
        iframe_html = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
        self.assertIn('quick_offline: "免 .exe 极速体检"', iframe_html)
        self.assertIn("localQuickSnapshotActive", iframe_html)
        self.assertIn("isBridgeVersionCompatible", iframe_html)
        self.assertNotIn("innerHTML", iframe_html)

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")
        ext_js = EXT_DIR / "src" / "index.js"
        script = r"""
const path = require("path");
const extPath = process.argv[1];
global.eda = {
  sys_Message: { showToastMessage: () => {} },
  sys_MessageBus: { rpcService: () => {}, publish: () => {} },
  pcb_Layer: {
    getAllLayers: async () => ([
      { id: 1, name: "TopLayer", type: "SIGNAL", layerStatus: 1 },
      { id: 2, name: "BottomLayer", type: "SIGNAL", layerStatus: 1 },
      { id: 15, name: "Inner1_GND", type: "PLANE", layerStatus: 1 },
      { id: 16, name: "Inner2_PWR", type: "PLANE", layerStatus: 1 },
      ...Array.from({ length: 30 }, (_, i) => ({
        id: 17 + i,
        name: "Inner" + (3 + i),
        type: "SIGNAL",
        layerStatus: 0
      }))
    ])
  },
  pcb_PrimitivePolyline: {
    getAll: async () => ([
      {
        getState_Layer: () => 11,
        getState_Polygon: () => ({ getSource: () => ["R", 0, 0, 3937, 3937, 0, 0] })
      }
    ])
  },
  pcb_PrimitiveComponent: {
    getAll: async () => ([
      {
        getState_Designator: () => "U1",
        getState_PrimitiveId: () => "u1",
        getState_X: () => 500,
        getState_Y: () => 500,
        getState_Layer: () => 1,
        getState_Footprint: () => ({ name: "QFN-32" }),
        getState_Value: () => "STM32",
        getState_SupplierId: () => "internal_uuid_not_c_code",
        getState_OtherProperty: () => ({ "LCSC Part Name": "STM32G030C8T6 32bit MCU" })
      }
    ])
  }
};
const ext = require(path.resolve(extPath));
(async () => {
  const rep = await ext.runQuickOfflineCheck({ autoOpenPanel: false });
  console.log(JSON.stringify({
    layer_count: rep.layer_count,
    source_mode: rep.source_mode,
    status: rep.status,
    findings_count: rep.findings.length,
    board_size_mm: rep.board_summary.board_size_mm,
    free_ok: rep.board_summary.jlc_free_proto_eligible,
  }));
})();
"""
        res = subprocess.run([node_bin, "-e", script, str(ext_js)], capture_output=True, text=True, check=True)
        out = json.loads(res.stdout.strip())
        self.assertEqual(out["layer_count"], 4)
        self.assertEqual(out["source_mode"], "quick_offline")
        self.assertEqual(out["status"], "pass")
        self.assertEqual(out["findings_count"], 0)
        self.assertTrue(out["free_ok"])
        self.assertAlmostEqual(out["board_size_mm"]["width"], 100.0, delta=0.1)
        self.assertAlmostEqual(out["board_size_mm"]["height"], 100.0, delta=0.1)


if __name__ == "__main__":
    unittest.main()
