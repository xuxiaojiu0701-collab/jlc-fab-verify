"""v0.6.5 regression tests: no-space cap rating, BGA/free-proto checklist, windowed mask, iBOM scan/zoom/EN & media."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from jlc_fab_verify.checks import check_pad_mask
from jlc_fab_verify.cost_optimizer import analyze_order_cost_tips
from jlc_fab_verify.fab_parser import GerberFlash, ParsedFabPackage
from jlc_fab_verify.html_report import write_interactive_html_report

REPO_ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = REPO_ROOT / "extensions" / "easyeda-pro"


class TestV065IbomCostAndMask(unittest.TestCase):
    def test_nospace_capacitor_voltage_ratings_do_not_merge(self) -> None:
        truth = {
            "meta": {"layer_count": 2},
            "board_outline_mm": [[0, 0], [50, 0], [50, 50], [0, 50]],
            "components": [
                {"component_key": "k1", "designator": "C1", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C11111", "value": "10uF25V"},
                {"component_key": "k2", "designator": "C2", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C22222", "value": "10uF50V"},
                {"component_key": "k3", "designator": "C3", "side": "top", "bom_status": "in_bom", "footprint_norm": "0603", "lcsc_code": "C33333", "value": "10uF 25V"},
            ],
            "pads": [],
            "vias": [],
        }
        tips = analyze_order_cost_tips(truth)
        groups = tips["duplicate_spec_groups"]
        # C1 (10uF25V) and C3 (10uF 25V) match under 25V; C2 (10uF50V) MUST stay isolated!
        self.assertEqual(len(groups), 1)
        self.assertIn("25V", groups[0]["value"])
        self.assertEqual(groups[0]["distinct_lcsc_count"], 2)
        all_codes = {c["lcsc_code"] for c in groups[0]["codes"]}
        self.assertEqual(all_codes, {"C11111", "C33333"})

        # Mirror JS regex parity in extensions/easyeda-pro/src/index.js
        js_src = (EXT_DIR / "src" / "index.js").read_text(encoding="utf-8")
        self.assertIn("[pnuµμm]?[fF]", js_src)

    def test_fine_pitch_bga_and_free_proto_checklist(self) -> None:
        pads = [
            {
                "pad_id": f"bga_{r}_{c}",
                "component_key": "u1",
                "designator": "U1",
                "pad_number": f"{r}_{c}",
                "net_name": f"N{r}_{c}",
                "layer": "top",
                "x_mm": 10.0 + c * 0.4,
                "y_mm": 10.0 + r * 0.4,
                "width_mm": 0.22,
                "height_mm": 0.22,
                "hole_diameter_mm": 0.0,
                "rotation_deg": 0.0,
            }
            for r in range(4)
            for c in range(4)
        ]
        truth = {
            "meta": {"layer_count": 4},
            "board_outline_mm": [[0, 0], [80, 0], [80, 60], [0, 60]],
            "components": [
                {
                    "component_key": "u1",
                    "designator": "U1",
                    "side": "top",
                    "bom_status": "in_bom",
                    "footprint_norm": "TFBGA-16_0.4mm",
                    "lcsc_code": "C99999",
                    "value": "PMIC",
                }
            ],
            "pads": pads,
            "vias": [{"x_mm": 20.0, "y_mm": 20.0, "hole_diameter_mm": 0.30}],
        }
        tips = analyze_order_cost_tips(truth)
        self.assertEqual(tips["fine_pitch_bga_count"], 1)
        bga_tips = [t for t in tips["tips"] if t["code"] == "FINE_PITCH_BGA_FREE_PROTO_RISK"]
        self.assertEqual(len(bga_tips), 1)
        self.assertEqual(bga_tips[0]["severity"], "info")
        self.assertIn("0.40mm", bga_tips[0]["title"])

        chk = {item["id"]: item["status"] for item in tips["free_proto_checklist"]}
        self.assertEqual(chk["board_size"], "pass")
        self.assertEqual(chk["drill_tier"], "pass")
        self.assertEqual(chk["bga_pitch"], "warn")
        self.assertEqual(chk["checkout_manual"], "manual")

    def test_windowed_multi_flash_thermal_pad_no_false_positive(self) -> None:
        # 4x4 mm exposed thermal pad with 2x2 split mask openings (each 1.6x1.6 mm -> ~64% coverage)
        truth = {
            "meta": {"layer_count": 2},
            "components": [{"component_key": "u1", "designator": "U1", "side": "top", "bom_status": "in_bom"}],
            "pads": [
                {
                    "pad_id": "ep1",
                    "component_key": "u1",
                    "designator": "U1",
                    "pad_number": "EP",
                    "net_name": "GND",
                    "layer": "top",
                    "x_mm": 10.0,
                    "y_mm": 10.0,
                    "width_mm": 4.0,
                    "height_mm": 4.0,
                    "hole_diameter_mm": 0.0,
                    "rotation_deg": 0.0,
                }
            ],
            "vias": [],
        }
        flashes = [
            GerberFlash(x_mm=10.0 + dx, y_mm=10.0 + dy, width_mm=1.6, height_mm=1.6, shape="rect")
            for dx in (-0.95, 0.95)
            for dy in (-0.95, 0.95)
        ]
        parsed = ParsedFabPackage(
            package_path="mem.zip",
            package_sha256="0" * 64,
            unit_detected="MM",
            files={"top_mask": "top_mask.gts"},
            flashes_by_layer={"top_mask": flashes},
        )
        fab_data = {
            "parsed_fab": parsed,
            "fab_index": {
                "files": {"top_mask": "top_mask.gts"},
                "alignment": {
                    "scale_factor": 1.0,
                    "rotation_deg": 0.0,
                    "translation_mm": [0.0, 0.0],
                    "mirror_x": False,
                },
            },
            "thresholds": {"pad_mask_mm": 0.05},
        }
        findings = check_pad_mask.run_check(truth, fab_data)
        self.assertEqual(findings, [])

        # Confirm single-flash encroaching mask on a normal pad still triggers MASK_ENCROACHMENT
        bad_parsed = ParsedFabPackage(
            package_path="mem.zip",
            package_sha256="0" * 64,
            unit_detected="MM",
            files={"top_mask": "top_mask.gts"},
            flashes_by_layer={
                "top_mask": [GerberFlash(x_mm=10.0, y_mm=10.0, width_mm=2.0, height_mm=2.0, shape="rect")]
            },
        )
        fab_data["parsed_fab"] = bad_parsed
        bad_findings = check_pad_mask.run_check(truth, fab_data)
        self.assertTrue(len(bad_findings) >= 1)

    def test_html_report_ibom_zoom_scan_checklist_and_en_i18n(self) -> None:
        truth = {
            "meta": {"project_id": "v065_test", "layer_count": 2},
            "board_outline_mm": [[0, 0], [50, 0], [50, 50], [0, 50]],
            "components": [
                {
                    "component_key": "k1",
                    "designator": "R1",
                    "side": "top",
                    "bom_status": "in_bom",
                    "footprint_norm": "0805",
                    "lcsc_code": "C84376",
                    "value": "10k",
                    "x_mm": 15.0,
                    "y_mm": 15.0,
                }
            ],
            "pads": [],
            "vias": [{"x_mm": 20.0, "y_mm": 20.0, "hole_diameter_mm": 0.30}],
        }
        verify_findings = {
            "schema_version": "1.0",
            "tool_version": "0.7.0",
            "truth_mode": "direct",
            "variant": "default",
            "layer_count": 2,
            "summary": {
                "status": "pass",
                "counts_by_severity": {"fatal": 0, "error": 0, "warn": 0},
                "runtime_ms": 10.0,
                "peak_memory_mb": 42.0,
                "degraded_checks": [],
                "threshold_used": {"pad_mask_mm": 0.05, "stencil_mm": 0.05, "drill_mm": 0.05, "cpl_mm": 0.12, "cpl_deg": 2.0},
            },
            "coverage": ["outline_layers", "bom_cpl"],
            "limitations": [],
            "findings": [],
        }
        fab_index = {
            "files": {},
            "alignment": {
                "passed": True,
                "max_residual_mm": 0.0,
                "scale_factor": 1.0,
                "rotation_deg": 0.0,
                "translation_mm": [0.0, 0.0],
                "mirror_x": False,
            },
        }
        parsed = ParsedFabPackage(package_path="mem.zip", package_sha256="0" * 64, unit_detected="MM", files={})
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "report.html"
            write_interactive_html_report(
                out_path,
                truth,
                fab_index,
                verify_findings,
                overlay_format="none",
                parsed_fab=parsed,
                out_dir=Path(tmp),
            )
            html_txt = out_path.read_text(encoding="utf-8")
        # P0: initW / initH preserved in zoomSvgToPoint
        self.assertIn("initW: initW, initH: initH", html_txt)
        # P1: Arrow/J/K keyboard guard for iBOM mode
        self.assertIn('if (state.viewMode === "ibom")', html_txt)
        # BagScan-style LCSC bag QR scan + print assembly map
        self.assertIn('id="ibom-scan-input"', html_txt)
        self.assertIn("function extractLcscFromScan", html_txt)
        self.assertIn('id="btn-ibom-print"', html_txt)
        # Transparent free-proto green/amber/grey checklist chips
        self.assertIn("fp-chk-row", html_txt)
        self.assertIn("待结算页确认", html_txt)
        # EN translations for iBOM & cost strip
        self.assertIn('ibomPrint: "Print Map"', html_txt)
        self.assertIn('costTitle: "💰 Free-Proto & Cost Check: "', html_txt)
        # Zero innerHTML / outerHTML / document.write
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            self.assertNotIn(banned, html_txt)

    def test_extension_ack_guards_and_refreshed_media_assets(self) -> None:
        js_path = EXT_DIR / "src" / "index.js"
        js_src = js_path.read_text(encoding="utf-8")
        res = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        # Count try/catch-guarded /events/ack blocks (locate, clear, verify_live, highlight, open_panel = 5)
        self.assertGreaterEqual(js_src.count("catch (_ackErr)"), 5)

        iframe_txt = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
        self.assertIn('EXT_VERSION = "0.7.2"', iframe_txt)
        self.assertIn("符合 1–6L 10×10~100×100mm 免费打样参考尺寸", iframe_txt)

        for rel in (
            "docs/assets/hero_demo.webp",
            "docs/assets/demo_ibom_workbench.png",
            "docs/assets/demo_crop_zoom.png",
            "extensions/easyeda-pro/images/demo-live-pass.png",
            "extensions/easyeda-pro/images/demo-variant-fail.png",
            "extensions/easyeda-pro/images/demo.gif",
        ):
            p = REPO_ROOT / rel
            self.assertTrue(p.is_file() and p.stat().st_size > 10240, f"Missing or tiny asset: {rel}")


if __name__ == "__main__":
    unittest.main()
