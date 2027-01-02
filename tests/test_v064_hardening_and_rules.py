"""v0.6.4 regression tests: JLC domestic rules, mOhm/MOhm, ratings, LPC macro, parsers, eext LF, MCP & JS."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from jlc_fab_verify.agent_report import compare_agent_reports
from jlc_fab_verify.checks import check_bom_cpl, check_connectivity
from jlc_fab_verify.cost_optimizer import (
    analyze_order_cost_tips,
    evaluate_jlc_free_proto,
    normalize_component_value,
)
from jlc_fab_verify.eda_bridge import (
    _extract_board_summary,
    build_eext_package,
    normalize_findings_payload,
)
from jlc_fab_verify.fab_parser import (
    BomRow,
    FabParseError,
    ParsedFabPackage,
    _parse_bom_file,
    _parse_cpl_file,
    _read_table_rows,
    parse_gerber_full,
)
from jlc_fab_verify.mcp_server import handle_jsonrpc_message

REPO_ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = REPO_ROOT / "extensions" / "easyeda-pro"


class TestV064HardeningAndRules(unittest.TestCase):
    def test_domestic_jlc_free_proto_epsilon_under10_and_6l_100x100(self) -> None:
        # Exact 100.0mm converted from mil (3937.008 mil = 100.000003 mm) must NOT fail
        exact_100 = evaluate_jlc_free_proto(4, 100.000003, 100.000002)
        self.assertTrue(exact_100["jlc_free_proto_eligible"])
        self.assertEqual(exact_100["jlc_free_proto_tier"], "free_1_4l_100x100")
        self.assertFalse(exact_100["near_miss"])

        truth_exact = {
            "meta": {"layer_count": 4},
            "board_outline_mm": [[0, 0], [100.000003, 0], [100.000003, 100.000002], [0, 100.000002]],
            "components": [],
            "pads": [],
            "vias": [],
        }
        tips_exact = analyze_order_cost_tips(truth_exact)
        self.assertFalse(any(t["code"].startswith("FREE_PROTO_NEAR_MISS") for t in tips_exact["tips"]))

        # Under 10mm side is ineligible
        tiny = evaluate_jlc_free_proto(2, 9.5, 40.0)
        self.assertFalse(tiny["jlc_free_proto_eligible"])
        self.assertEqual(tiny["jlc_free_proto_tier"], "paid_under_10x10")

        # Domestic 6L <= 100x100mm is eligible
        s6_ok = evaluate_jlc_free_proto(6, 80.0, 95.0)
        self.assertTrue(s6_ok["jlc_free_proto_eligible"])
        self.assertEqual(s6_ok["jlc_free_proto_tier"], "free_6l_100x100")

        # 6L 102x80mm triggers near-miss with explicit excess mm
        truth_6l_near = {
            "meta": {"layer_count": 6},
            "board_outline_mm": [[0, 0], [102.0, 0], [102.0, 80.0], [0, 80.0]],
            "components": [],
            "pads": [],
            "vias": [],
        }
        tips_6l = analyze_order_cost_tips(truth_6l_near)
        nm_tips = [t for t in tips_6l["tips"] if t["code"] == "FREE_PROTO_NEAR_MISS_6L"]
        self.assertEqual(len(nm_tips), 1)
        self.assertIn("宽超 2mm", nm_tips[0]["detail"])
        self.assertIn("100×100mm", nm_tips[0]["title"])

    def test_resistor_case_sensitivity_0r_and_rating_safe_merge(self) -> None:
        self.assertEqual(normalize_component_value("10MΩ", "R1"), "10M")
        self.assertEqual(normalize_component_value("10mΩ", "R2"), "0.01R")
        self.assertEqual(normalize_component_value("10m", "R3"), "0.01R")
        self.assertEqual(normalize_component_value("10M", "R4"), "10M")
        self.assertNotEqual(
            normalize_component_value("10MΩ", "R1"),
            normalize_component_value("10mΩ", "R2"),
        )
        self.assertEqual(normalize_component_value("0R", "R5"), "0R")
        self.assertEqual(normalize_component_value("0Ω", "R6"), "0R")
        self.assertEqual(normalize_component_value("0ohm", "R7"), "0R")

        # Voltage & tolerance tags must prevent dangerous merge suggestions
        truth = {
            "meta": {"layer_count": 2},
            "board_outline_mm": [[0, 0], [50, 0], [50, 50], [0, 50]],
            "components": [
                {"component_key": "k1", "designator": "C1", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C11111", "value": "10uF 6.3V"},
                {"component_key": "k2", "designator": "C2", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C22222", "value": "10uF 50V"},
                {"component_key": "k3", "designator": "R1", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C33333", "value": "10k 0.1%"},
                {"component_key": "k4", "designator": "R2", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C44444", "value": "10k 5%"},
                {"component_key": "k5", "designator": "R3", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C55555", "value": "10MΩ"},
                {"component_key": "k6", "designator": "R4", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C66666", "value": "10mΩ"},
            ],
            "pads": [],
            "vias": [],
        }
        tips = analyze_order_cost_tips(truth)
        self.assertEqual(tips["component_count"], 6)
        self.assertEqual(tips["fitted_component_count"], 6)
        self.assertEqual(tips["duplicate_spec_groups"], [])

        # BOM_SAME_LCSC_CONFLICT must catch 10MΩ vs 10mΩ sharing the same C-code
        dt_conflict = {
            "components": [
                {"component_key": "k1", "designator": "R1", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C99999", "x_mm": 1.0, "y_mm": 1.0, "pcb_primitive_id": "p1"},
                {"component_key": "k2", "designator": "R2", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C99999", "x_mm": 2.0, "y_mm": 1.0, "pcb_primitive_id": "p2"},
            ],
            "pads": [],
        }
        bom_rows = [
            BomRow(designator="R1", comment="10MΩ", value="10MΩ", footprint="0603", lcsc_code="C99999", manufacturer_part=""),
            BomRow(designator="R2", comment="10mΩ", value="10mΩ", footprint="0603", lcsc_code="C99999", manufacturer_part=""),
        ]
        fab = ParsedFabPackage(
            package_path="dummy.zip",
            package_sha256="0" * 64,
            unit_detected="mm",
            files={"bom_file": "bom.csv"},
            bom_rows=bom_rows,
        )
        findings = check_bom_cpl.run_check(dt_conflict, fab)
        self.assertTrue(any("values=0.01R/10M" in str(f.get("actual") or "") for f in findings))

    def test_agent_report_preserves_degraded_checks_and_cost_tips_fallback(self) -> None:
        agent_payload = {
            "schema_version": "1.0",
            "report_type": "jlc_fab_verify_agent_report",
            "tool_version": "0.6.4",
            "verdict": "PASS",
            "exit_code_hint": 0,
            "board": {
                "project_id": "demo",
                "variant": "default",
                "layer_count": 4,
                "truth_mode": "direct",
                "alignment_passed": True,
                "max_residual_mm": 0.0,
                "scale_factor": 1.0,
            },
            "counts": {"fatal": 0, "error": 0, "warn": 0, "total": 0},
            "runtime_ms": 123.4,
            "peak_memory_mb": 45.6,
            "degraded_checks": [{"check_name": "connectivity", "reason": "missing copper layer"}],
            "limitations": [],
            "root_cause_groups": [],
            "reverify_command": "jlc-verify ...",
            "artifacts": {},
            "token_budget_stats": {"finding_count": 0, "group_count": 0, "approx_chars": 0, "approx_tokens": 1},
        }
        norm = normalize_findings_payload(agent_payload)
        self.assertEqual(len(norm["degraded_checks"]), 1)
        self.assertEqual(norm["runtime_ms"], 123.4)
        self.assertEqual(norm["peak_memory_mb"], 45.6)

        with tempfile.TemporaryDirectory() as td:
            rdir = Path(td)
            (rdir / "order_cost_tips.json").write_text(
                json.dumps(
                    {
                        "layer_count": 6,
                        "board_size_mm": {"width": 90.0, "height": 90.0, "area_cm2": 81.0},
                        "jlc_free_proto_eligible": True,
                        "jlc_free_proto_tier": "free_6l_100x100",
                        "jlc_free_proto_hint_zh": "符合 6L 10×10~100×100mm 免费打样参考尺寸",
                    }
                ),
                encoding="utf-8",
            )
            bs = _extract_board_summary(rdir, norm)
            self.assertEqual(bs["layer_count"], 6)
            self.assertTrue(bs["jlc_free_proto_eligible"])
            self.assertEqual(bs["board_size_mm"]["width"], 90.0)
            conn_chk = next(c for c in bs["checks_matrix"] if c["key"] == "connectivity")
            self.assertEqual(conn_chk["status"], "skipped")
            self.assertEqual(conn_chk["status_label_zh"], "未测")

    def test_compare_agent_reports_baseline_drift_via_cost_tips_sidecar(self) -> None:
        base_rep = {
            "verdict": "FAIL",
            "counts": {"fatal": 0, "error": 1, "warn": 0, "total": 1},
            "board": {"project_id": "p1", "variant": "default", "layer_count": 4},
            "degraded_checks": [],
            "root_cause_groups": [
                {
                    "group_id": "RCG-01",
                    "root_cause_code": "CPL_MISSING_COMPONENT",
                    "check_type": "cpl",
                    "severity": "error",
                    "count": 1,
                    "designators": ["C1"],
                    "net_names": [],
                    "layers": ["top"],
                    "affected_locations_mm": [{"finding_id": "F-0001", "x": 1.0, "y": 1.0, "layer": "top", "designators": ["C1"], "net_names": []}],
                    "truncated_count": 0,
                }
            ],
        }
        after_rep = {
            "verdict": "PASS",
            "counts": {"fatal": 0, "error": 0, "warn": 0, "total": 0},
            "board": {"project_id": "p1", "variant": "default", "layer_count": 4},
            "degraded_checks": [],
            "root_cause_groups": [],
        }
        cmp_res = compare_agent_reports(
            base_rep,
            after_rep,
            before_cost_tips={"component_count": 20, "fitted_component_count": 20},
            after_cost_tips={"component_count": 19, "fitted_component_count": 19},
        )
        self.assertEqual(cmp_res["closed_loop_status"], "BASELINE_DRIFT")
        self.assertTrue(cmp_res["baseline_drift_detected"])
        self.assertTrue(any("component_count decreased" in r for r in cmp_res["baseline_drift_reasons"]))

    def test_lpc_composite_thermal_macro_preserves_spokes(self) -> None:
        gerber = "\n".join(
            [
                "%FSLAX45Y45*%",
                "%MOMM*%",
                "%AMTHM*7,0,0,2.0,1.0,0.2,0*%",
                "%ADD10THM*%",
                "%ADD11C,10.0*%",
                "%LPD*%",
                "D11*",
                "X0Y0D03*",
                "%LPC*%",
                "D10*",
                "X0Y0D03*",
                "M02*",
            ]
        )
        _unit, _segs, _flashes, _bbox, ops = parse_gerber_full(gerber, collect_draw_ops=True)
        self.assertTrue(any(op.kind == "composite" for op in ops))
        align = {"scale_factor": 1.0, "rotation_deg": 0.0, "tx_mm": 0.0, "ty_mm": 0.0, "mirror_x": False}

        def _check_backend() -> None:
            bmp = check_connectivity._render_copper_layer_1bit(
                200, 200, -2.0, -2.0, 20.0, ops, align, image_polarity="POS"
            )
            # Center (0,0) -> px (100,100) and 0-deg spoke at (0.75,0) -> px (137,100) must remain copper!
            self.assertGreater(int(bmp[100, 100]), 0)
            self.assertGreater(int(bmp[100, 137]), 0)
            # Diagonal 45-deg gap at (0.53,0.53) -> px (126,126) must be cleared (0)!
            self.assertEqual(int(bmp[126, 126]), 0)

        _check_backend()
        with patch.object(check_connectivity, "cv2", None):
            _check_backend()

    def test_fab_parser_chinese_cpl_bom_corrupt_xlsx_and_bomless_utf16(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Chinese CPL with units & degree symbol
            cpl = d / "cpl_zh.csv"
            cpl.write_text("位号,封装,中心X(mm),中心Y(mm),旋转角度,层\nU1,QFN-32,10.5,20.25,90°,底层\n", encoding="utf-8")
            rows = _parse_cpl_file(cpl)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].designator, "U1")
            self.assertAlmostEqual(rows[0].mid_x_mm, 10.5)
            self.assertAlmostEqual(rows[0].rotation_deg, 90.0)
            self.assertEqual(rows[0].side, "bottom")

            # BOM with Chinese commas & enumeration commas
            bom = d / "bom_zh.csv"
            bom.write_text("位号,值,封装,立创编号\nR1，R2、R3,10k,0603,C25804\n", encoding="utf-8")
            brows = _parse_bom_file(bom)
            self.assertEqual([r.designator for r in brows], ["R1", "R2", "R3"])

            # BOMless UTF-16LE TSV
            u16 = d / "cpl_u16.csv"
            u16.write_bytes("Designator\tMid X\tMid Y\tRotation\tLayer\nR1\t1.0mm\t2.0mm\t180\tTop\n".encode("utf-16-le"))
            urows = _parse_cpl_file(u16)
            self.assertEqual(len(urows), 1)
            self.assertEqual(urows[0].rotation_deg, 180.0)

            # Corrupt XLSX raises FabParseError instead of raw BadZipFile
            bad_xlsx = d / "bad.xlsx"
            bad_xlsx.write_bytes(b"not a real xlsx archive")
            with self.assertRaises(FabParseError):
                _read_table_rows(bad_xlsx)

    def test_build_eext_lf_parity_and_locales_sync(self) -> None:
        manifest = json.loads((EXT_DIR / "extension.json").read_text(encoding="utf-8"))
        desc = manifest["description"]
        for loc_name in ("en.json", "zh-Hans.json"):
            loc = json.loads((EXT_DIR / "locales" / loc_name).read_text(encoding="utf-8"))
            self.assertIn(desc, loc, f"{loc_name} missing exact description key from extension.json")

        iframe_html = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
        self.assertIn("const tipsArr =", iframe_html)
        self.assertIn("hasCostData", iframe_html)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lf_dir = root / "lf"
            crlf_dir = root / "crlf"
            shutil.copytree(EXT_DIR, lf_dir, ignore=shutil.ignore_patterns("*.eext"))
            shutil.copytree(EXT_DIR, crlf_dir, ignore=shutil.ignore_patterns("*.eext"))
            for rel in ("extension.json", "src/index.js", "iframe/index.html", "README.md", "CHANGELOG.md"):
                p_crlf = crlf_dir / rel
                if p_crlf.is_file():
                    p_crlf.write_bytes(p_crlf.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            out_lf = root / "lf.eext"
            out_crlf = root / "crlf.eext"
            build_eext_package(lf_dir, out_lf)
            build_eext_package(crlf_dir, out_crlf)
            self.assertEqual(out_lf.read_bytes(), out_crlf.read_bytes())

    def test_mcp_protocol_negotiation_and_stdout_thread_safety(self) -> None:
        init_res = handle_jsonrpc_message(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2099-01-01"}}
        )
        assert init_res is not None
        self.assertEqual(init_res["result"]["protocolVersion"], "2025-03-26")

        orig_stdout = sys.stdout
        errors: list[Exception] = []

        def _worker() -> None:
            try:
                for _ in range(10):
                    r = handle_jsonrpc_message(
                        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_verification_capabilities", "arguments": {}}}
                    )
                    assert r is not None and not r["result"]["isError"]
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertIs(sys.stdout, orig_stdout)

    def test_extension_js_v064_fixes_in_node(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")
        ext_js = EXT_DIR / "src" / "index.js"
        script = r"""
const assert = require("assert");
const path = require("path");
const ext = require(path.resolve(process.argv[1]));

(async () => {
  // 1. normalizeReportPayload preserves run_diff, advisory_count, finding_tier & alignment
  const norm = ext.normalizeReportPayload({
    report_type: "jlc_fab_verify_agent_report",
    verdict: "PASS",
    board: { layer_count: 4, variant: "default", alignment_passed: true, max_residual_mm: 0.0002, scale_factor: 1.0 },
    advisory_count: 2,
    run_diff: { resolved_count: 1, remaining_count: 0, new_count: 0 },
    root_cause_groups: [{
      group_id: "RCG-01",
      check_type: "drill",
      root_cause_code: "DRILL_ANNULAR_RING_VIOLATION",
      severity: "warn",
      finding_tier: "advisory",
      affected_locations_mm: [{ finding_id: "F-0001", x: 1, y: 2, layer: "top", expected: "", actual: "" }]
    }]
  });
  assert.strictEqual(norm.run_diff.resolved_count, 1);
  assert.strictEqual(norm.advisory_count, 2);
  assert.strictEqual(norm.findings[0].finding_tier, "advisory");
  assert.strictEqual(norm.alignment.max_residual_mm, 0.0002);

  // 2. runQuickOfflineCheck handles rotated R, two 180-deg arcs circle, placeholder LCSC shadowing, and 6L 100x100
  global.eda = {
    sys_Message: { showToastMessage: () => {} },
    sys_MessageBus: { rpcService: () => {}, publish: () => {} },
    pcb_Layer: {
      getAllLayers: async () => ([
        { id: 1, name: "TopLayer", type: "SIGNAL", layerStatus: 1 },
        { id: 2, name: "BottomLayer", type: "SIGNAL", layerStatus: 1 },
        { id: 15, name: "Inner1", type: "PLANE", layerStatus: 1 },
        { id: 16, name: "Inner2", type: "PLANE", layerStatus: 1 },
        { id: 17, name: "Inner3", type: "PLANE", layerStatus: 1 },
        { id: 18, name: "Inner4", type: "PLANE", layerStatus: 1 },
      ])
    },
    pcb_PrimitiveArc: {
      getAll: async () => ([
        { getState_Layer: () => 11, getState_StartX: () => -1000, getState_StartY: () => 0, getState_EndX: () => 1000, getState_EndY: () => 0, getState_ArcAngle: () => 180 },
        { getState_Layer: () => 11, getState_StartX: () => 1000, getState_StartY: () => 0, getState_EndX: () => -1000, getState_EndY: () => 0, getState_ArcAngle: () => 180 },
      ])
    },
    pcb_PrimitiveComponent: {
      getAll: async () => ([
        {
          getState_Designator: () => "C1",
          getState_PrimitiveId: () => "p1",
          getState_X: () => 0,
          getState_Y: () => 0,
          getState_Layer: () => 1,
          getState_Footprint: () => ({ name: "0603" }),
          getState_Value: () => "10uF 6.3V",
          getState_SupplierId: () => "C14663",
          getState_OtherProperty: () => ({ "Supplier Part": "LCSC" })
        },
        {
          getState_Designator: () => "C2",
          getState_PrimitiveId: () => "p2",
          getState_X: () => 100,
          getState_Y: () => 0,
          getState_Layer: () => 1,
          getState_Footprint: () => ({ name: "0603" }),
          getState_Value: () => "10uF 50V",
          getState_SupplierId: () => "C99999",
          getState_OtherProperty: () => ({})
        }
      ])
    }
  };
  const qrep = await ext.runQuickOfflineCheck({ autoOpenPanel: false });
  assert.strictEqual(qrep.layer_count, 6);
  assert.strictEqual(qrep.board_summary.components.missing_lcsc_count, 0);
  assert.strictEqual(qrep.board_summary.cost_tips.duplicate_spec_groups.length, 0);
  assert.strictEqual(qrep.board_summary.jlc_free_proto_eligible, true);
  assert.strictEqual(qrep.board_summary.jlc_free_proto_tier, "free_6l_100x100");
  assert.ok(qrep.board_summary.board_size_mm.width > 49 && qrep.board_summary.board_size_mm.width < 52);
  assert.ok(qrep.board_summary.board_size_mm.height > 49 && qrep.board_summary.board_size_mm.height < 52);

  // 3. pollBridgeEventsOnce catches throwing clear/locate and still acks
  const acked = [];
  const origFetch = global.fetch;
  global.fetch = async (url, init) => {
    if (String(url).includes("/events?")) {
      return {
        ok: true,
        status: 200,
        headers: { get: () => "application/json" },
        text: async () => JSON.stringify({
          ok: true,
          bridge_instance_id: "b1",
          seq: 2,
          events: [
            { seq: 1, type: "locate", payload: { finding: { finding_id: "F-1" } } },
            { seq: 2, type: "clear", payload: {} },
          ]
        })
      };
    }
    if (String(url).includes("/events/ack")) {
      acked.push(JSON.parse(init.body));
      return { ok: true, status: 200, headers: { get: () => "application/json" }, text: async () => '{"ok":true}' };
    }
    throw new Error("unexpected fetch " + url);
  };
  global.eda.dmt_EditorControl = {
    removeIndicatorMarkers: async () => { throw new Error("boom clear"); },
    zoomToRegion: async () => { throw new Error("boom locate"); },
  };
  global.eda.pcb_SelectControl = {
    clearSelected: async () => { throw new Error("boom clear"); },
    doSelectPrimitives: async () => { throw new Error("boom locate"); },
  };
  try {
    const pRes = await ext.pollBridgeEventsOnce("http://127.0.0.1:49635", 0);
    assert.strictEqual(pRes.handledCount, 2);
    assert.strictEqual(acked.length, 2);
    assert.strictEqual(acked[0].seq, 1);
    assert.strictEqual(acked[1].seq, 2);
    assert.ok(Array.isArray(acked[1].result.errors) && acked[1].result.errors.length >= 2);
  } finally {
    global.fetch = origFetch;
  }
  console.log("JS_V064_OK");
})();
"""
        res = subprocess.run([node_bin, "-e", script, str(ext_js)], capture_output=True, text=True, check=True)
        self.assertIn("JS_V064_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
