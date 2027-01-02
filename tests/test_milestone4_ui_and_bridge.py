"""Milestone 4 tests: Interactive report.html workbench, EasyEDA Pro .eext extension, and loopback bridge."""

from __future__ import annotations

import base64
import contextlib
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
for path_entry in (ROOT_DIR, SRC_DIR):
    if str(path_entry) not in sys.path:
        sys.path.insert(0, str(path_entry))

from jlc_fab_verify._resources import resolve_bundled_path
from jlc_fab_verify.aligner import align_package_to_truth
from jlc_fab_verify.checks import check_connectivity
from jlc_fab_verify.eda_bridge import (
    EasyEDABridgeClient,
    _resolve_cli_argv,
    build_clear_script,
    build_eext_package,
    build_locate_script,
    create_bridge_server,
    extract_raw_primitive_ids,
    finding_to_mil_geometry,
)
from jlc_fab_verify.eda_bridge import main as bridge_main
from jlc_fab_verify.exit_codes import EXIT_DEFECT, EXIT_PASS
from jlc_fab_verify.fab_parser import load_fabrication_package
from jlc_fab_verify.html_report import write_interactive_html_report
from jlc_fab_verify.mcp_server import handle_jsonrpc_message
from jlc_fab_verify.runner import run_verification
from jlc_fab_verify.safety import compute_path_sha256
from jlc_fab_verify.truth_extractor import extract_design_truth
from jlc_fab_verify.visualizer import _render_crop_png
from tests.mutation_suite import build_mutated_zip, mutate_cpl_rotate_component, mutate_gerber_add_bridge

BOARD_A_DIR = ROOT_DIR / "examples" / "board_a_2layer"
BOARD_B_DIR = ROOT_DIR / "examples" / "board_b_4layer"
BOARD_C_DIR = ROOT_DIR / "examples" / "board_c_variant"
EXT_DIR = ROOT_DIR / "extensions" / "easyeda-pro"


def _extract_embedded_json(html_text: str) -> dict:
    m = re.search(
        r'<script id="jlc-verify-data" type="application/json">(.*?)</script>',
        html_text,
        flags=re.DOTALL,
    )
    assert m is not None, "Missing embedded jlc-verify-data JSON block"
    raw = (
        m.group(1)
        .replace("<\\/", "</")
        .replace("<\\!--", "<!--")
        .replace("\\u2028", "\u2028")
        .replace("\\u2029", "\u2029")
    )
    return json.loads(raw)


def _extract_last_inline_script(html_text: str) -> str:
    scripts = re.findall(r"<script(?![^>]*application/json)[^>]*>(.*?)</script>", html_text, flags=re.DOTALL)
    assert scripts, "No executable <script> block found"
    return scripts[-1]


def _check_js_syntax(js_code: str) -> None:
    node = shutil.which("node")
    if not node:
        return
    harness = (
        "const vm = require('vm');\n"
        "const fs = require('fs');\n"
        "const code = fs.readFileSync(0, 'utf8');\n"
        "new vm.Script(code);\n"
    )
    proc = subprocess.run(
        [node, "-e", harness],
        input=js_code.encode("utf-8"),
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(f"JavaScript syntax check failed:\n{proc.stderr.decode('utf-8', errors='replace')}")


class _MockGatewayHandler(BaseHTTPRequestHandler):
    executed_codes: list[str] = []

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            body = json.dumps({"ok": True, "editor": "easyeda-pro-mock", "port": self.server.server_port}).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(HTTPStatus.NOT_FOUND)
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/execute":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw.decode("utf-8"))
            self.__class__.executed_codes.append(str(payload.get("code") or ""))
            body = json.dumps({"ok": True, "result": {"markerCreated": True, "zoomed": True}}).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(HTTPStatus.NOT_FOUND)
        self.end_headers()


class TestMilestone4UIAndBridge(unittest.TestCase):
    def test_interactive_html_workbench_on_real_boards_and_xss_safety(self) -> None:
        sha_a = compute_path_sha256(BOARD_A_DIR)
        sha_b = compute_path_sha256(BOARD_B_DIR)
        sha_c = compute_path_sha256(BOARD_C_DIR)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            # 1. Board-B Clean PASS (all artifacts)
            out_b = base / "out_b"
            code_b, _, _ = run_verification(
                project_path=BOARD_B_DIR / "project",
                truth_path=None,
                package_path=BOARD_B_DIR / "fab_clean.zip",
                out_dir=out_b,
                report_format="all",
                overlay_format="both",
            )
            self.assertEqual(code_b, EXIT_PASS)
            html_b = (out_b / "report.html").read_text(encoding="utf-8")
            self.assertLess((out_b / "report.html").stat().st_size, 5 * 1024 * 1024)
            self.assertIn('id="pcb-svg-top"', html_b)
            self.assertIn('id="pcb-svg-bottom"', html_b)
            self.assertIn('data-layer="outline"', html_b)
            self.assertIn('data-layer="copper"', html_b)
            self.assertIn('<image href="data:image/png;base64,', html_b)
            self.assertIn('data-layer="pads"', html_b)
            self.assertIn('data-layer="drills"', html_b)
            self.assertIn("peak_mem=", html_b)
            self.assertIn("pad_mask=", html_b)
            self.assertIn("Coverage", html_b)
            self.assertIn("outline_layers", html_b)
            data_b = _extract_embedded_json(html_b)
            self.assertEqual(data_b["status"], "pass")
            self.assertEqual(data_b["findings"], [])
            _check_js_syntax(_extract_last_inline_script(html_b))

            # 2. Board-A 2-layer natural COPPER_NET_OPEN with inline PNG crops + click markers
            out_a = base / "out_a"
            code_a, _, _ = run_verification(
                project_path=BOARD_A_DIR / "project",
                truth_path=None,
                package_path=BOARD_A_DIR / "fab_clean.zip",
                out_dir=out_a,
                report_format="all",
                overlay_format="both",
            )
            self.assertEqual(code_a, EXIT_DEFECT)
            html_a = (out_a / "report.html").read_text(encoding="utf-8")
            self.assertIn('class="finding-marker"', html_a)
            self.assertIn('data-finding-id="F-0001"', html_a)
            data_a = _extract_embedded_json(html_a)
            self.assertEqual(data_a["status"], "fail")
            self.assertGreaterEqual(len(data_a["findings"]), 2)
            f0 = data_a["findings"][0]
            self.assertEqual(f0["root_cause_code"], "COPPER_NET_OPEN")
            self.assertTrue((f0.get("crop_data_uri") or "").startswith("data:image/png;base64,"))
            self.assertIn("zoom_region_mil", f0["mil_geometry"])
            self.assertIn("generateIndicatorMarkers", f0["locate_script"])

            # 3. Board-C native .evar lite variant -> DNP leak + overlay_format="none" safety
            out_c = base / "out_c_none"
            code_c, _, _ = run_verification(
                project_path=BOARD_C_DIR / "project",
                truth_path=None,
                package_path=BOARD_C_DIR / "fab_default_clean.zip",
                out_dir=out_c,
                variant="lite",
                report_format="html",
                overlay_format="none",
            )
            self.assertEqual(code_c, EXIT_DEFECT)
            html_c = (out_c / "report.html").read_text(encoding="utf-8")
            data_c = _extract_embedded_json(html_c)
            self.assertGreaterEqual(len(data_c["findings"]), 1)
            self.assertIsNone(data_c["findings"][0]["crop_data_uri"])

            # 4. Mutated Board-B rot90 CPL defect + XSS script-breakout defense
            mut_zip = base / "b_rot90.zip"
            build_mutated_zip(
                BOARD_B_DIR / "fab_clean.zip",
                mut_zip,
                cpl_mutator=lambda raw: mutate_cpl_rotate_component(raw, "U1", 90.0),
                pygerber_mode="auto",
            )
            out_mut = base / "out_mut"
            self.assertEqual(
                run_verification(
                    project_path=BOARD_B_DIR / "project",
                    truth_path=None,
                    package_path=mut_zip,
                    out_dir=out_mut,
                    report_format="all",
                    overlay_format="both",
                )[0],
                EXIT_DEFECT,
            )
            data_mut = _extract_embedded_json((out_mut / "report.html").read_text(encoding="utf-8"))
            self.assertTrue(any("U1" in f["designators"] for f in data_mut["findings"]))

            # XSS payload inside synthetic finding must not prematurely close <script> tag
            xss_html = base / "xss.html"
            synth_truth = {
                "meta": {"project_id": "xss</script><script>alert(1)</script>", "layer_count": 2},
                "board_outline_mm": [[0.0, 0.0], [20.0, 0.0], [20.0, 20.0], [0.0, 20.0]],
                "cutouts": [],
                "pads": [],
                "vias": [],
            }
            synth_fab = {
                "alignment": {
                    "passed": True,
                    "dx_mm": 0.0,
                    "dy_mm": 0.0,
                    "rotation_deg": 0.0,
                    "scale_factor": 1.0,
                    "max_residual_mm": 0.0,
                }
            }
            synth_vf = {
                "schema_version": "1.0",
                "tool_version": "0.1.0",
                "truth_mode": "direct",
                "variant": "default",
                "layer_count": 2,
                "coverage": ["outline_layers"],
                "limitations": ["test"],
                "summary": {
                    "status": "fail",
                    "counts_by_severity": {"fatal": 0, "error": 1, "warn": 0},
                    "runtime_ms": 1.0,
                    "peak_memory_mb": 10.0,
                    "threshold_used": {
                        "pad_mask_mm": 0.05,
                        "stencil_mm": 0.05,
                        "drill_mm": 0.05,
                        "cpl_mm": 0.1,
                        "cpl_deg": 5.0,
                    },
                    "degraded_checks": [],
                },
                "findings": [
                    {
                        "finding_id": "F-0001",
                        "check_type": "cpl",
                        "severity": "error",
                        "layer": "top",
                        "net_names": [],
                        "designators": ["U1"],
                        "pcb_primitive_ids": [],
                        "location_mm": {"x": 5.0, "y": 5.0, "bbox_mm": [4.5, 4.5, 5.5, 5.5]},
                        "expected": "</script><img src=x onerror=alert(1)>",
                        "actual": "<!-- injected -->",
                        "delta": None,
                        "delta_unit": None,
                        "confidence": "high",
                        "evidence_crop_path": None,
                    }
                ],
            }
            write_interactive_html_report(xss_html, synth_truth, synth_fab, synth_vf, overlay_format="none")
            xss_text = xss_html.read_text(encoding="utf-8")
            self.assertNotIn("</script><img", xss_text)
            xss_parsed = _extract_embedded_json(xss_text)
            self.assertEqual(xss_parsed["findings"][0]["expected"], "</script><img src=x onerror=alert(1)>")

        self.assertEqual(sha_a, compute_path_sha256(BOARD_A_DIR))
        self.assertEqual(sha_b, compute_path_sha256(BOARD_B_DIR))
        self.assertEqual(sha_c, compute_path_sha256(BOARD_C_DIR))

    def test_bridge_mil_math_loopback_guards_and_live_http_server(self) -> None:
        geom = finding_to_mil_geometry(
            {
                "finding_id": "F-0001",
                "location_mm": {"x": 25.4, "y": 50.8, "bbox_mm": [25.4, 50.8, 25.4, 50.8]},
            }
        )
        self.assertAlmostEqual(geom["x_mil"], 1000.0, places=3)
        self.assertAlmostEqual(geom["y_mil"], 2000.0, places=3)
        self.assertGreater(geom["zoom_region_mil"]["right"] - geom["zoom_region_mil"]["left"], 150.0)
        self.assertEqual(extract_raw_primitive_ids(["cmp_gge99", "pad_gge99_p1"]), ["gge99", "cmp_gge99", "pad_gge99_p1"])

        with self.assertRaises(ValueError):
            EasyEDABridgeClient(gateway_url="http://example.com:49620")
        with self.assertRaises(ValueError):
            create_bridge_server(host="0.0.0.0", port=0)

        # Node.js mock execution of generated locate & clear scripts
        node = shutil.which("node")
        sample_finding = {
            "finding_id": "F-0001",
            "check_type": "cpl",
            "severity": "fatal",
            "layer": "top",
            "designators": ["U1"],
            "net_names": ["GND"],
            "pcb_primitive_ids": ["cmp_gge42"],
            "location_mm": {"x": 25.4, "y": 50.8, "bbox_mm": [24.4, 49.8, 26.4, 51.8]},
        }
        loc_js = build_locate_script(sample_finding)
        clr_js = build_clear_script()
        _check_js_syntax(loc_js)
        _check_js_syntax(clr_js)
        if node:
            test_driver = f"""
const calls = [];
let mutated = false;
globalThis.eda = {{
  pcb_PrimitiveComponent: {{
    getAll: async () => [{{ getState_Designator: () => 'U1', getState_PrimitiveId: () => 'gge42' }}],
    modify: async () => {{ mutated = true; }},
    delete: async () => {{ mutated = true; }},
    create: async () => {{ mutated = true; }},
  }},
  pcb_SelectControl: {{
    clearSelected: async () => {{ calls.push(['clearSelected']); return true; }},
    doSelectPrimitives: async (ids) => {{ calls.push(['doSelectPrimitives', ids]); return true; }},
    doCrossProbeSelect: async (c, p, n) => {{ calls.push(['doCrossProbeSelect', c, n]); return true; }},
  }},
  pcb_Net: {{
    unhighlightAllNets: async () => {{ calls.push(['unhighlightAllNets']); return true; }},
    highlightNet: async (net) => {{ calls.push(['highlightNet', net]); return true; }},
  }},
  dmt_EditorControl: {{
    removeIndicatorMarkers: async () => {{ calls.push(['removeIndicatorMarkers']); return true; }},
    generateIndicatorMarkers: async (markers, color) => {{ calls.push(['generateIndicatorMarkers', markers.length, color.r]); return true; }},
    zoomToRegion: async (l, r, t, b) => {{ calls.push(['zoomToRegion', l, r, t, b]); return true; }},
  }},
  sys_Message: {{
    showToastMessage: (msg) => {{ calls.push(['showToastMessage', msg]); }},
  }},
}};
(async () => {{
  const res = await {loc_js};
  const clr = await {clr_js};
  console.log(JSON.stringify({{ res, clr, calls, mutated }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
            proc = subprocess.run([node, "-e", test_driver], capture_output=True, check=True)
            out_obj = json.loads(proc.stdout.decode("utf-8"))
            self.assertFalse(out_obj["mutated"])
            self.assertTrue(out_obj["res"]["markerCreated"])
            self.assertTrue(out_obj["res"]["zoomed"])
            self.assertIn("gge42", out_obj["res"]["selectedPrimitiveIds"])
            self.assertEqual(out_obj["res"]["highlightedNets"], ["GND"])
            self.assertTrue(out_obj["clr"]["ok"])

        # Live loopback mock gateway + companion HTTP bridge server + CLI dry-run
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out_a = base / "out_a"
            self.assertEqual(
                run_verification(
                    project_path=BOARD_A_DIR / "project",
                    truth_path=None,
                    package_path=BOARD_A_DIR / "fab_clean.zip",
                    out_dir=out_a,
                    report_format="json",
                    overlay_format="none",
                )[0],
                EXIT_DEFECT,
            )

            (out_a / "report.html").write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")
            _MockGatewayHandler.executed_codes = []
            gw_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockGatewayHandler)
            gw_port = gw_srv.server_port
            gw_thread = threading.Thread(target=gw_srv.serve_forever, daemon=True)
            gw_thread.start()

            bridge_srv = create_bridge_server(
                report_path=out_a,
                host="127.0.0.1",
                port=0,
                gateway_url=f"http://127.0.0.1:{gw_port}",
            )
            br_port = bridge_srv.server_port
            br_thread = threading.Thread(target=bridge_srv.serve_forever, daemon=True)
            br_thread.start()

            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{br_port}/health", timeout=2.0) as resp:
                    health = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(health["ok"])
                self.assertTrue(health["report_loaded"])
                self.assertTrue(health["gateway"]["connected"])

                # Disallowed Origin: null -> blocked with 403 and no ACAO header
                req_null = urllib.request.Request(
                    f"http://127.0.0.1:{br_port}/report/findings",
                    headers={"Origin": "null"},
                    method="GET",
                )
                with self.assertRaises(urllib.error.HTTPError) as cm_null:
                    urllib.request.urlopen(req_null, timeout=2.0)
                self.assertEqual(cm_null.exception.code, 403)
                self.assertIsNone(cm_null.exception.headers.get("Access-Control-Allow-Origin"))

                # Same-origin report.html endpoint works
                with urllib.request.urlopen(f"http://127.0.0.1:{br_port}/report.html", timeout=2.0) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("text/html", resp.headers.get("Content-Type") or "")

                # /report/findings exposes board_summary and report_html metadata
                with urllib.request.urlopen(f"http://127.0.0.1:{br_port}/report/findings", timeout=2.0) as resp:
                    rep_json = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(rep_json.get("report_html_available"))
                self.assertRegex(str(rep_json.get("report_html_url") or ""), r"^/report\.html(?:\?v=\d+)?$")
                bs = rep_json.get("board_summary")
                self.assertIsInstance(bs, dict)
                self.assertIsInstance(bs.get("checks_matrix"), list)
                self.assertEqual(len(bs["checks_matrix"]), 7)
                self.assertIsInstance(bs.get("board_size_mm"), dict)
                self.assertIsInstance(bs.get("components"), dict)
                self.assertIsInstance(bs.get("pads_and_drills"), dict)

                # POST /open-report dry_run returns loopback-only URL without opening browser
                req_open = urllib.request.Request(
                    f"http://127.0.0.1:{br_port}/open-report",
                    data=json.dumps({"dry_run": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_open, timeout=2.0) as resp:
                    open_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(open_res["ok"])
                self.assertTrue(open_res["dry_run"])
                self.assertFalse(open_res["opened"])
                self.assertRegex(open_res["url"], r"^http://127\.0\.0\.1:\d+/report\.html(?:\?v=\d+)?$")

                # /health exposes report_rev & bridge_instance_id
                self.assertGreaterEqual(int(health.get("report_rev", 0)), 1)
                self.assertTrue(bool(health.get("bridge_instance_id")))

                # Disallowed external Origin -> NOT echoed
                req_evil = urllib.request.Request(
                    f"http://127.0.0.1:{br_port}/health",
                    headers={"Origin": "https://evil.example"},
                    method="GET",
                )
                with urllib.request.urlopen(req_evil, timeout=2.0) as resp:
                    self.assertIsNone(resp.headers.get("Access-Control-Allow-Origin"))

                # POST /locate
                req_loc = urllib.request.Request(
                    f"http://127.0.0.1:{br_port}/locate",
                    data=json.dumps({"finding_id": "F-0001"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": "http://127.0.0.1:8080"},
                    method="POST",
                )
                with urllib.request.urlopen(req_loc, timeout=2.0) as resp:
                    self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "http://127.0.0.1:8080")
                    loc_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(loc_res["gateway_executed"])
                self.assertEqual(len(_MockGatewayHandler.executed_codes), 1)

                # POST /clear
                req_clr = urllib.request.Request(
                    f"http://127.0.0.1:{br_port}/clear",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_clr, timeout=2.0) as resp:
                    clr_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(clr_res["gateway_executed"])
                self.assertEqual(len(_MockGatewayHandler.executed_codes), 2)
            finally:
                bridge_srv.shutdown()
                bridge_srv.server_close()
                gw_srv.shutdown()
                gw_srv.server_close()
                br_thread.join(timeout=2.0)
                gw_thread.join(timeout=2.0)

            # CLI dry-run locate on Board-A
            cli_out = io.StringIO()
            with contextlib.redirect_stdout(cli_out):
                rc = bridge_main(["locate", "--report", str(out_a), "--finding-id", "F-0001", "--dry-run"])
            self.assertEqual(rc, 0)
            cli_payload = json.loads(cli_out.getvalue())
            self.assertTrue(cli_payload["dry_run"])
            self.assertEqual(cli_payload["finding_id"], "F-0001")

    def test_native_eext_package_and_node_runtime_and_mcp_locate_tool(self) -> None:
        iframe_html = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
        _check_js_syntax(_extract_last_inline_script(iframe_html))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            eext_path = base / "test_inspector.eext"
            built = build_eext_package(EXT_DIR, eext_path)
            self.assertTrue(built.is_file())
            with zipfile.ZipFile(built, "r") as zf:
                names = set(zf.namelist())
                self.assertEqual(
                    names,
                    {
                        "extension.json",
                        "dist/index.js",
                        "iframe/index.html",
                        "images/logo.png",
                        "images/demo.gif",
                        "images/demo-copper-overlay.png",
                        "images/demo-ibom-workbench.png",
                        "images/demo-live-pass.png",
                        "images/demo-variant-fail.png",
                        "README.md",
                        "CHANGELOG.md",
                        "locales/en.json",
                        "locales/zh-Hans.json",
                    },
                )
                manifest = json.loads(zf.read("extension.json").decode("utf-8"))
                self.assertEqual(manifest["name"], "fab-verify-inspector")
                self.assertEqual(manifest["version"], "0.7.0")
                for field in ("name", "displayName", "publisher"):
                    self.assertNotIn("jlc", str(manifest.get(field) or "").lower(), f"{field} must not contain 'jlc'")
                for req_key in ("name", "uuid", "displayName", "description", "version", "license", "repository"):
                    self.assertTrue(manifest.get(req_key), f"missing {req_key}")
                changelog_txt = zf.read("CHANGELOG.md").decode("utf-8")
                self.assertIn("0.7.0", changelog_txt)
                readme_txt = zf.read("README.md").decode("utf-8")
                self.assertIn("demo.gif", readme_txt)
                self.assertIn("demo-copper-overlay.png", readme_txt)
                self.assertIn("一键导出并校验当前 PCB", readme_txt)
                self.assertIn("允许外部交互", readme_txt)
                zh_locale = json.loads(zf.read("locales/zh-Hans.json").decode("utf-8"))
                self.assertIn("一键导出并校验当前 PCB", zh_locale)
                png_bytes = zf.read("images/logo.png")
                self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
                import struct
                logo_w, logo_h = struct.unpack(">II", png_bytes[16:24])
                self.assertGreaterEqual(logo_w, 256)
                self.assertGreaterEqual(logo_h, 256)

                node = shutil.which("node")
                if node:
                    dist_js = zf.read("dist/index.js").decode("utf-8")
                    reg_fns = sorted(
                        {
                            item["registerFn"]
                            for ctx in (manifest.get("headerMenus") or {}).values()
                            for grp in ctx
                            for item in (grp.get("menuItems") or [])
                            if item.get("registerFn")
                        }
                    )
                    vm_check = f"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const code = fs.readFileSync(0, 'utf8');
const sandbox = {{
  Object, Number, String, Boolean, Array, Set, JSON, Error, Math, RegExp, Uint8Array, ArrayBuffer, Buffer,
  setTimeout, clearTimeout, URL, TextDecoder, TextEncoder, btoa, atob, console,
}};
sandbox.globalThis = sandbox;
vm.runInNewContext(code, sandbox);
assert.ok(sandbox.edaEsbuildExportName && typeof sandbox.edaEsbuildExportName === 'object');
for (const fnName of {json.dumps(reg_fns)}) {{
  assert.strictEqual(typeof sandbox.edaEsbuildExportName[fnName], 'function', 'Missing menu handler ' + fnName);
}}
console.log(JSON.stringify({{ ok: true, exported: {json.dumps(reg_fns)}.length }}));
"""
                    vm_proc = subprocess.run(
                        [node, "-e", vm_check],
                        input=dist_js.encode("utf-8"),
                        capture_output=True,
                        check=True,
                    )
                    vm_res = json.loads(vm_proc.stdout.decode("utf-8"))
                    self.assertTrue(vm_res["ok"])
                    self.assertGreaterEqual(vm_res["exported"], 5)

            # Verify Board-A verify_findings + agent_report under Node.js extension module
            out_a = base / "board_a_all"
            run_verification(
                project_path=BOARD_A_DIR / "project",
                truth_path=None,
                package_path=BOARD_A_DIR / "fab_clean.zip",
                out_dir=out_a,
                report_format="all",
                overlay_format="none",
            )

            node = shutil.which("node")
            if node:
                ext_js_path = json.dumps(str((EXT_DIR / "src" / "index.js").resolve()))
                vf_path = json.dumps(str((out_a / "verify_findings.json").resolve()))
                ag_path = json.dumps(str((out_a / "agent_report.json").resolve()))
                runner_js = f"""
const fs = require('fs');
const assert = require('assert');
let currentFilePath = {vf_path};
const busServices = {{}};
const busPublished = [];
const openedFrames = [];
let mutated = false;
const events = [];
globalThis.eda = {{
  sys_MessageBus: {{
    rpcService: (topic, fn) => {{ busServices[topic] = fn; }},
    publish: (topic, payload) => {{ busPublished.push([topic, payload]); }},
  }},
  sys_IFrame: {{
    openIFrame: async (htmlPath, w, h, id) => {{ openedFrames.push([htmlPath, w, h, id]); return true; }},
  }},
  sys_FileSystem: {{
    openReadFileDialog: async () => [{{ text: async () => fs.readFileSync(currentFilePath, 'utf8') }}],
  }},
  pcb_PrimitiveComponent: {{
    getAll: async () => [{{ getState_Designator: () => 'C1', getState_PrimitiveId: () => 'gge7' }}],
    create: async () => {{ mutated = true; }},
    modify: async () => {{ mutated = true; }},
    delete: async () => {{ mutated = true; }},
  }},
  pcb_SelectControl: {{
    clearSelected: async () => true,
    doSelectPrimitives: async (ids) => {{ events.push(['select', ids]); return true; }},
    doCrossProbeSelect: async (c, p, n) => {{ events.push(['crossProbe', c, n]); return true; }},
  }},
  pcb_Net: {{
    unhighlightAllNets: async () => true,
    highlightNet: async (net) => {{ events.push(['highlightNet', net]); return true; }},
  }},
  dmt_EditorControl: {{
    removeIndicatorMarkers: async () => true,
    generateIndicatorMarkers: async (markers) => {{ events.push(['markers', markers]); return true; }},
    zoomToRegion: async (l, r, t, b) => {{ events.push(['zoomToRegion', l, r, t, b]); return true; }},
  }},
  sys_Message: {{
    showToastMessage: (msg) => {{ events.push(['toast', msg]); }},
  }},
}};
const ext = require({ext_js_path});
(async () => {{
  await ext.openVerifyPanel();
  assert.strictEqual(openedFrames.length, 1);
  assert.ok(busServices['jlc_fab_verify.locate']);
  assert.ok(busServices['jlc_fab_verify.openInteractiveReport']);

  const rep1 = await ext.loadFindingsFile(false);
  assert.strictEqual(rep1.source_type, 'verify_findings');
  assert.ok(rep1.findings.length >= 2);
  assert.strictEqual(rep1._panel_seq, 1);
  assert.ok(typeof rep1._panel_uid === 'string' && rep1._panel_uid.length > 0);
  assert.strictEqual(typeof ext.getBridgeHealth, 'function');
  const locRes = await busServices['jlc_fab_verify.locate'](rep1.findings[0]);
  assert.strictEqual(locRes.readOnly, true);
  assert.strictEqual(locRes.markerCreated, true);
  assert.strictEqual(locRes.zoomed, true);

  currentFilePath = {ag_path};
  const rep2 = await ext.loadFindingsFile(false);
  assert.strictEqual(rep2.source_type, 'agent_report');
  assert.ok(rep2.findings.length >= 2);
  assert.ok(rep2._panel_seq > rep1._panel_seq);
  assert.ok(typeof rep2._panel_uid === 'string' && rep2._panel_uid.length > 0);
  assert.notStrictEqual(rep1._panel_uid, rep2._panel_uid);

  const topicsBeforeReopen = busPublished.length;
  await ext.openVerifyPanel();
  assert.ok(busPublished.length > topicsBeforeReopen);
  assert.strictEqual(busPublished[busPublished.length - 1][0], 'jlc_fab_verify.reportLoaded');

  // Verify normalizeReportPayload preserves zh_summary, degraded_checks, report_rev, board_summary, report_html_*, and live_truth_diagnostics
  const normBridge = ext.normalizeReportPayload({{
    status: 'pass',
    variant: 'default',
    layer_count: 4,
    report_rev: 7,
    report_html_available: true,
    report_html_url: '/report.html?v=7',
    runtime_ms: 123.4,
    peak_memory_mb: 88.5,
    board_summary: {{ layer_count: 4, checks_matrix: [{{ key: 'outline_layers', status: 'pass', count: 0 }}] }},
    zh_summary: '基础检查通过（因缺少封装焊盘，4 项深度检查已跳过）。',
    degraded_checks: [{{ check_name: 'drill', fallback_applied: 'truth_incomplete_footprints' }}],
    live_truth_diagnostics: {{ mode: 'epcb2_only', missing_footprints: 3 }},
    findings: [],
  }});
  assert.strictEqual(normBridge.report_rev, 7);
  assert.strictEqual(normBridge.report_html_available, true);
  assert.strictEqual(normBridge.report_html_url, '/report.html?v=7');
  assert.strictEqual(normBridge.runtime_ms, 123.4);
  assert.strictEqual(normBridge.peak_memory_mb, 88.5);
  assert.strictEqual(normBridge.board_summary.layer_count, 4);
  assert.strictEqual(normBridge.zh_summary, '基础检查通过（因缺少封装焊盘，4 项深度检查已跳过）。');
  assert.strictEqual(normBridge.degraded_checks.length, 1);
  assert.strictEqual(normBridge.degraded_checks[0].check_name, 'drill');
  assert.strictEqual(normBridge.live_truth_diagnostics.mode, 'epcb2_only');
  assert.strictEqual(normBridge.live_truth_diagnostics.missing_footprints, 3);

  const normSummaryFallback = ext.normalizeReportPayload({{
    summary: {{
      status: 'pass',
      degraded_checks: [{{ check_name: 'connectivity', fallback_applied: 'truth_incomplete_footprints' }}],
    }},
    findings: [],
  }});
  assert.strictEqual(normSummaryFallback.degraded_checks.length, 1);
  assert.strictEqual(normSummaryFallback.degraded_checks[0].check_name, 'connectivity');

  const normAgentMeta = ext.normalizeReportPayload({{
    report_type: 'jlc_fab_verify_agent_report',
    verdict: 'PASS',
    board: {{ variant: 'default', layer_count: 2 }},
    zh_summary: 'Agent 摘要透传验证。',
    degraded_checks: [{{ check_name: 'pad_mask', fallback_applied: 'truth_incomplete_footprints' }}],
    root_cause_groups: [],
  }});
  assert.strictEqual(normAgentMeta.zh_summary, 'Agent 摘要透传验证。');
  assert.strictEqual(normAgentMeta.degraded_checks.length, 1);
  assert.strictEqual(normAgentMeta.degraded_checks[0].check_name, 'pad_mask');

  const clrRes = await busServices['jlc_fab_verify.clear']();
  assert.strictEqual(clrRes.readOnly, true);
  assert.strictEqual(mutated, false);
  console.log(JSON.stringify({{ ok: true, count: rep1.findings.length, busTopics: busPublished.length }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
                proc = subprocess.run([node, "-e", runner_js], capture_output=True, check=True)
                node_res = json.loads(proc.stdout.decode("utf-8"))
                self.assertTrue(node_res["ok"])
                self.assertGreaterEqual(node_res["count"], 2)

            # MCP tool locate_finding_in_easyeda checks
            mcp_ok = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 101,
                    "method": "tools/call",
                    "params": {
                        "name": "locate_finding_in_easyeda",
                        "arguments": {"report_dir": str(out_a), "finding_id": "F-0001", "dry_run": True},
                    },
                }
            )
            assert mcp_ok is not None
            self.assertFalse(mcp_ok["result"]["isError"])
            sc = mcp_ok["result"]["structuredContent"]
            self.assertEqual(sc["finding_id"], "F-0001")
            self.assertIn("zoom_region_mil", sc["mil_geometry"])
            self.assertIn("generateIndicatorMarkers", sc["locate_script"])

            mcp_missing = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 102,
                    "method": "tools/call",
                    "params": {
                        "name": "locate_finding_in_easyeda",
                        "arguments": {"report_dir": str(out_a), "finding_id": "F-9999", "dry_run": True},
                    },
                }
            )
            assert mcp_missing is not None
            self.assertTrue(mcp_missing["result"]["isError"])

            mcp_bad_gw = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 103,
                    "method": "tools/call",
                    "params": {
                        "name": "locate_finding_in_easyeda",
                        "arguments": {
                            "report_dir": str(out_a),
                            "finding_id": "F-0001",
                            "gateway_url": "http://remote.invalid:49620",
                        },
                    },
                }
            )
            assert mcp_bad_gw is not None
            self.assertTrue(mcp_bad_gw["result"]["isError"])

    def test_copper_overlay_and_crop_bridge_visibility_and_pillow_fallback(self) -> None:
        from PIL import Image

        project_dir = BOARD_B_DIR / "project"
        clean_zip = BOARD_B_DIR / "fab_clean.zip"
        dt = extract_design_truth(project_dir)
        pads = {(str(p["designator"]), str(p["pad_number"])): p for p in dt["pads"]}
        clean_fab = load_fabrication_package(clean_zip)
        clean_idx = align_package_to_truth(dt, clean_fab)
        al = clean_idx["alignment"]
        dx, dy = float(al["dx_mm"]), float(al["dy_mm"])
        p32 = pads[("U1", "32")]
        p33 = pads[("U1", "33")]

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            mut_zip = base / "bridge.zip"
            build_mutated_zip(
                clean_zip,
                mut_zip,
                nested_mutator=lambda files: files.__setitem__(
                    "Gerber_TopLayer.GTL",
                    mutate_gerber_add_bridge(
                        files["Gerber_TopLayer.GTL"].decode("utf-8"),
                        p32["x_mm"] - dx,
                        p32["y_mm"] - dy,
                        p33["x_mm"] - dx,
                        p33["y_mm"] - dy,
                        width_mm=0.20,
                    ).encode("utf-8"),
                ),
                pygerber_mode="auto",
            )

            out_mut = base / "out_mut"
            code, vf, _ = run_verification(
                project_path=project_dir,
                truth_path=None,
                package_path=mut_zip,
                out_dir=out_mut,
                report_format="all",
                overlay_format="both",
            )
            self.assertEqual(code, EXIT_DEFECT)
            assert vf is not None
            short_f = next(f for f in vf["findings"] if f["check_type"] == "net_short")
            crop_path = out_mut / str(short_f["evidence_crop_path"])
            self.assertTrue(crop_path.is_file())

            with Image.open(crop_path) as crop_img:
                r, g, b = crop_img.getpixel((200, 206))[:3]
                self.assertGreater(r, 150, f"Expected orange Gerber copper pixel at bridge center, got {(r, g, b)}")
                self.assertGreater(r, g)
                self.assertGreater(g, b)

            # Without copper bridge, midpoint between U1:32 and U1:33 must remain background navy
            clean_crop_path = base / "clean_mid_crop.png"
            _render_crop_png(clean_crop_path, short_f, dt, al, clean_fab)
            with Image.open(clean_crop_path) as clean_crop_img:
                cr, cg, cb = clean_crop_img.getpixel((200, 206))[:3]
                self.assertLess(cr, 40, f"Expected dark background at clean gap, got {(cr, cg, cb)}")

            # Pillow fallback parity (without OpenCV) must render the copper bridge identically
            mut_fab = load_fabrication_package(mut_zip)
            mut_idx = align_package_to_truth(dt, mut_fab)
            pillow_crop_path = base / "pillow_crop.png"
            orig_cv2 = check_connectivity.cv2
            try:
                check_connectivity.cv2 = None
                _render_crop_png(pillow_crop_path, short_f, dt, mut_idx["alignment"], mut_fab)
            finally:
                check_connectivity.cv2 = orig_cv2
            with Image.open(pillow_crop_path) as pil_img:
                pr, pg, pb = pil_img.getpixel((200, 206))[:3]
                self.assertGreater(pr, 150, f"Expected copper bridge pixel under Pillow fallback, got {(pr, pg, pb)}")
                self.assertGreater(pr, pg)
                self.assertGreater(pg, pb)

    def test_stage_a_bridge_verify_live_crops_variants_and_mcp_eext_loop(self) -> None:
        sha_a = compute_path_sha256(BOARD_A_DIR)
        sha_b = compute_path_sha256(BOARD_B_DIR)
        sha_c = compute_path_sha256(BOARD_C_DIR)

        def _http_json(url: str, *, method: str = "GET", body: dict | None = None, timeout: float = 15.0) -> tuple[int, dict]:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
            headers = {"Accept": "application/json"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return int(resp.status), json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return int(err.code), json.loads(err.read().decode("utf-8"))

        bridge_srv = create_bridge_server(host="127.0.0.1", port=0)
        br_port = bridge_srv.server_port
        br_url = f"http://127.0.0.1:{br_port}"
        br_thread = threading.Thread(target=bridge_srv.serve_forever, daemon=True)
        br_thread.start()

        listener_stop = threading.Event()
        received_events: list[dict] = []

        def _eext_poll_worker() -> None:
            seq = 0
            while not listener_stop.is_set():
                try:
                    code, data = _http_json(f"{br_url}/events?since={seq}&wait=5&client=eext", timeout=8.0)
                except Exception:
                    break
                if code != 200 or not data.get("ok"):
                    break
                for ev in data.get("events") or []:
                    seq = max(seq, int(ev.get("seq") or 0))
                    received_events.append(ev)
                    if ev.get("type") in {"locate", "clear"}:
                        _http_json(
                            f"{br_url}/events/ack",
                            method="POST",
                            body={
                                "seq": ev["seq"],
                                "result": {
                                    "ok": True,
                                    "readOnly": True,
                                    "findingId": (ev.get("payload") or {}).get("finding", {}).get("finding_id"),
                                    "zoomed": True,
                                },
                            },
                        )

        listener_thread = threading.Thread(target=_eext_poll_worker, daemon=True)
        listener_thread.start()
        # Give background listener a moment to register client=eext heartbeat
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            _, h = _http_json(f"{br_url}/health?probe_gateway=0")
            if h.get("extension_connected"):
                break
            time.sleep(0.05)

        try:
            # 1. POST /variants on Board-C
            st_var, var_res = _http_json(
                f"{br_url}/variants",
                method="POST",
                body={"project_path": str(BOARD_C_DIR / "project")},
            )
            self.assertEqual(st_var, 200)
            self.assertIn("default", var_res["variants"])
            self.assertIn("lite", var_res["variants"])

            # 2. POST /verify on Board-C lite -> PNG crop served & path traversal blocked
            st_ver, ver_res = _http_json(
                f"{br_url}/verify",
                method="POST",
                body={
                    "project_path": str(BOARD_C_DIR / "project"),
                    "package_path": str(BOARD_C_DIR / "fab_default_clean.zip"),
                    "variant": "lite",
                    "overlay_format": "png",
                },
                timeout=30.0,
            )
            self.assertEqual(st_ver, 200)
            self.assertEqual(ver_res["exit_code"], EXIT_DEFECT)
            rep = ver_res["report"]
            self.assertGreaterEqual(len(rep["findings"]), 1)
            self.assertIn("DNP_VARIANT_LEAK", rep["ai_fix_prompt"])
            crop_url = rep["findings"][0].get("crop_url")
            self.assertTrue(crop_url and crop_url.startswith("/report/crops/") and "?v=" in crop_url)
            with urllib.request.urlopen(f"{br_url}{crop_url}", timeout=5.0) as cresp:
                png_data = cresp.read()
                self.assertEqual(cresp.headers.get("Cache-Control"), "no-store")
                self.assertEqual(cresp.headers.get("Cross-Origin-Resource-Policy"), "cross-origin")
            self.assertTrue(png_data.startswith(b"\x89PNG\r\n\x1a\n"))

            st_bad_crop, _ = _http_json(f"{br_url}/report/crops/%2e%2e/secret.png")
            self.assertIn(st_bad_crop, (400, 404))

            # 3. POST /verify-live on Board-B raw .epcb2 + exported Gerber/BOM/CPL (Chinese filenames) -> PASS
            epcb2_text = (BOARD_B_DIR / "project" / "pcb" / "PCB1.epcb2").read_text(encoding="utf-8")
            with zipfile.ZipFile(BOARD_B_DIR / "fab_clean.zip", "r") as zf:
                names = zf.namelist()
                gerb_name = next(n for n in names if n.lower().endswith(".zip"))
                bom_name = next(n for n in names if n.lower().endswith(".xlsx"))
                cpl_name = next(n for n in names if n.lower().endswith(".csv"))
                live_body = {
                    "epcb2_source": epcb2_text,
                    "gerber_zip_b64": base64.b64encode(zf.read(gerb_name)).decode("ascii"),
                    "bom_filename": "物料清单_PCB1.xlsx",
                    "bom_b64": base64.b64encode(zf.read(bom_name)).decode("ascii"),
                    "cpl_filename": "坐标文件_PCB1.csv",
                    "cpl_b64": base64.b64encode(zf.read(cpl_name)).decode("ascii"),
                    "variant": "default",
                    "overlay_format": "png",
                }
            st_live, live_res = _http_json(
                f"{br_url}/verify-live",
                method="POST",
                body=live_body,
                timeout=30.0,
            )
            self.assertEqual(st_live, 200)
            self.assertEqual(live_res["exit_code"], EXIT_PASS)
            self.assertEqual(live_res["report"]["status"], "pass")
            self.assertEqual(live_res["report"]["source_mode"], "verify_live")
            self.assertEqual(len(live_res["report"]["findings"]), 0)

            # Historical crop_url (?v=1 from Step 2 FAIL run) stays servable after newer PASS run!
            with urllib.request.urlopen(f"{br_url}{crop_url}", timeout=5.0) as old_cresp:
                self.assertEqual(int(old_cresp.status), 200)
                self.assertTrue(old_cresp.read().startswith(b"\x89PNG\r\n\x1a\n"))
            crop_base = crop_url.split("?", 1)[0]
            st_missing_rev, _ = _http_json(f"{br_url}{crop_base}?v=999")
            self.assertEqual(st_missing_rev, 404)

            st_bad_src, bad_src_res = _http_json(
                f"{br_url}/verify-live",
                method="POST",
                body={
                    "epcb2_source": "not valid epcb2 stream",
                    "gerber_zip_b64": live_body["gerber_zip_b64"],
                },
            )
            self.assertEqual(st_bad_src, 400)
            self.assertIn("epcb2_source", bad_src_res["error"])

            # 4. Bidirectional MCP <-> Bridge <-> .eext event loop
            with tempfile.TemporaryDirectory() as tmp:
                mcp_out = Path(tmp) / "mcp_out"
                old_env = os.environ.get("JLC_VERIFY_BRIDGE_URL")
                os.environ["JLC_VERIFY_BRIDGE_URL"] = br_url
                try:
                    mcp_ver = handle_jsonrpc_message(
                        {
                            "jsonrpc": "2.0",
                            "id": 201,
                            "method": "tools/call",
                            "params": {
                                "name": "verify_fab_package",
                                "arguments": {
                                    "project_path": str(BOARD_A_DIR / "project"),
                                    "package_path": str(BOARD_A_DIR / "fab_clean.zip"),
                                    "out_dir": str(mcp_out),
                                    "overlay_format": "png",
                                },
                            },
                        }
                    )
                    assert mcp_ver is not None
                    self.assertFalse(mcp_ver["result"]["isError"])
                    ver_sc = mcp_ver["result"]["structuredContent"]
                    self.assertTrue(ver_sc["bridge_sync"]["synced"])
                    self.assertTrue(ver_sc["bridge_sync"]["extension_connected"])

                    mcp_loc = handle_jsonrpc_message(
                        {
                            "jsonrpc": "2.0",
                            "id": 202,
                            "method": "tools/call",
                            "params": {
                                "name": "locate_finding_in_easyeda",
                                "arguments": {
                                    "report_dir": str(mcp_out),
                                    "finding_id": "F-0001",
                                    "dry_run": False,
                                },
                            },
                        }
                    )
                    assert mcp_loc is not None
                    self.assertFalse(mcp_loc["result"]["isError"])
                    loc_sc = mcp_loc["result"]["structuredContent"]
                    self.assertEqual(loc_sc["dispatch_channel"], "eext_bridge")
                    self.assertTrue(loc_sc["bridge_dispatched"])
                    self.assertTrue(loc_sc["extension_ack"]["ok"])
                finally:
                    if old_env is None:
                        os.environ.pop("JLC_VERIFY_BRIDGE_URL", None)
                    else:
                        os.environ["JLC_VERIFY_BRIDGE_URL"] = old_env

            self.assertTrue(any(ev.get("type") == "report_updated" for ev in received_events))
            self.assertTrue(any(ev.get("type") == "locate" for ev in received_events))

            # 5. Node.js v0.2.0 .eext runtime test (verifyCurrentPcbLive, verifyExternalPackage, pickers, pollBridgeEventsOnce)
            node = shutil.which("node")
            if node:
                ext_js_path = json.dumps(str((EXT_DIR / "src" / "index.js").resolve()))
                proj_c = json.dumps(str((BOARD_C_DIR / "project").resolve()))
                pkg_c = json.dumps(str((BOARD_C_DIR / "fab_default_clean.zip").resolve()))
                proj_b_dir = json.dumps(str((BOARD_B_DIR / "project").resolve()))
                fab_b_path = json.dumps(str((BOARD_B_DIR / "fab_clean.zip").resolve()))
                node_script = f"""
const fs = require('fs');
const assert = require('assert');
const zlib = require('zlib');
let mutated = false;
const storage = {{}};
const busPublished = [];
globalThis.eda = {{
  sys_MessageBus: {{
    rpcService: () => {{}},
    publish: (t, p) => {{ busPublished.push([t, p]); }},
  }},
  sys_IFrame: {{
    openIFrame: async () => true,
  }},
  sys_Storage: {{
    getExtensionUserConfig: (k) => storage[k],
    setExtensionUserConfig: async (k, v) => {{ storage[k] = v; return true; }},
  }},
  sys_FileSystem: {{
    openReadFolderPathDialog: async () => {proj_c},
    openReadFilePathDialog: async () => [{pkg_c}],
    openReadFileDialog: async () => ({{
      text: async () => JSON.stringify({{ status: 'pass', variant: 'default', layer_count: 2, findings: [] }}),
    }}),
    getProjectsPaths: async () => [{proj_b_dir}],
  }},
  sys_FileManager: {{
    getDocumentSource: async () => fs.readFileSync({json.dumps(str((BOARD_B_DIR / "project" / "pcb" / "PCB1.epcb2").resolve()))}, 'utf8'),
  }},
  dmt_Project: {{
    getCurrentProjectInfo: async () => ({{ uuid: 'proj-b', name: 'Board-B' }}),
  }},
  pcb_ManufactureData: {{
    getGerberFile: async () => {{
      // Re-use Board-B clean inner files via pre-extracted buffers
      return fs.readFileSync({json.dumps(str((BOARD_B_DIR / "fab_clean.zip").resolve()))});
    }},
  }},
  pcb_PrimitiveComponent: {{
    getAll: async () => [{{ getState_Designator: () => 'C1', getState_PrimitiveId: () => 'gge7' }}],
    create: async () => {{ mutated = true; }},
    modify: async () => {{ mutated = true; }},
    delete: async () => {{ mutated = true; }},
  }},
  pcb_SelectControl: {{
    clearSelected: async () => true,
    doSelectPrimitives: async () => true,
    doCrossProbeSelect: async () => true,
  }},
  pcb_Net: {{
    unhighlightAllNets: async () => true,
    highlightNet: async () => true,
  }},
  dmt_EditorControl: {{
    removeIndicatorMarkers: async () => true,
    generateIndicatorMarkers: async () => true,
    zoomToRegion: async () => true,
  }},
  sys_Message: {{
    showToastMessage: () => {{}},
  }},
}};
// Patch exportLiveBundle inputs cleanly for Board-B nested zip test using prebuilt zip bytes
const ext = require({ext_js_path});
(async () => {{
  const pickedProj = await ext.pickProjectPath();
  assert.strictEqual(pickedProj, {proj_c});
  const pickedPkg = await ext.pickPackagePath();
  assert.strictEqual(pickedPkg, {pkg_c});
  const ctx = await ext.getCurrentProjectContext();
  assert.strictEqual(ctx.lastProjectPath, {proj_c});

  const vars = await ext.listVariantsViaBridge({{ bridgeUrl: {json.dumps(br_url)}, projectPath: {proj_c} }});
  assert.ok(vars.variants.lite);

  const repLive = await ext.verifyCurrentPcbLive({{
    bridgeUrl: {json.dumps(br_url)},
    autoOpenPanel: false,
    variant: 'default',
    overlayFormat: 'png',
  }});
  assert.strictEqual(repLive.status, 'pass');
  assert.strictEqual(repLive.source_mode, 'verify_live');

  const repExt = await ext.verifyExternalPackage({{
    bridgeUrl: {json.dumps(br_url)},
    projectPath: {proj_c},
    packagePath: {pkg_c},
    variant: 'lite',
    overlayFormat: 'png',
  }});
  assert.strictEqual(repExt.status, 'fail');
  assert.ok(repExt.findings.length >= 1);
  assert.ok(repExt.findings[0].crop_url.startsWith('/report/crops/'));

  const loadedSingle = await ext.loadFindingsFile(false);
  assert.strictEqual(loadedSingle.status, 'pass');

            const polled = await ext.pollBridgeEventsOnce({json.dumps(br_url)}, 0);
            assert.strictEqual(polled.ok, true);
            const cropDataUri = await ext.fetchCropDataUri(repExt.findings[0].crop_url, {json.dumps(br_url)});
            assert.ok(cropDataUri.startsWith('data:image/png;base64,'));
            assert.strictEqual(mutated, false);
  console.log(JSON.stringify({{ ok: true, polledSeq: polled.seq, findings: repExt.findings.length }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
                with tempfile.TemporaryDirectory() as node_tmp:
                    js_file = Path(node_tmp) / "run_node_test.js"
                    js_file.write_text(node_script, encoding="utf-8")
                    proc = subprocess.run([node, str(js_file)], capture_output=True, check=False)
                if proc.returncode != 0:
                    raise AssertionError(
                        f"Node test failed (exit={proc.returncode}):\n"
                        f"STDOUT: {proc.stdout.decode('utf-8', errors='replace')}\n"
                        f"STDERR: {proc.stderr.decode('utf-8', errors='replace')}"
                    )
                node_res = json.loads(proc.stdout.decode("utf-8"))
                self.assertTrue(node_res["ok"])
                self.assertGreaterEqual(node_res["findings"], 1)
        finally:
            listener_stop.set()
            t0 = time.monotonic()
            bridge_srv.shutdown()
            shutdown_elapsed = time.monotonic() - t0
            bridge_srv.server_close()
            listener_thread.join(timeout=2.0)
            br_thread.join(timeout=2.0)
            self.assertLess(shutdown_elapsed, 2.0, f"Bridge shutdown hung with active /events poll: {shutdown_elapsed:.2f}s")

        self.assertEqual(sha_a, compute_path_sha256(BOARD_A_DIR))
        self.assertEqual(sha_b, compute_path_sha256(BOARD_B_DIR))
        self.assertEqual(sha_c, compute_path_sha256(BOARD_C_DIR))

    def test_stage_c_frozen_resources_status_page_and_exe_builder(self) -> None:
        from scripts.build_bridge_exe import build_pyinstaller_command

        lp = resolve_bundled_path("config/layer_patterns.yaml")
        rot = resolve_bundled_path("config/jlc_cpl_rotation_offsets.yaml")
        self.assertTrue(lp.is_file())
        self.assertTrue(rot.is_file())

        with tempfile.TemporaryDirectory() as fake_meipass:
            fake_root = Path(fake_meipass)
            (fake_root / "config").mkdir(parents=True, exist_ok=True)
            (fake_root / "config" / "layer_patterns.yaml").write_text("version: 'fake'\n", encoding="utf-8")
            (fake_root / "config" / "jlc_cpl_rotation_offsets.yaml").write_text("version: 'fake'\n", encoding="utf-8")
            had_meipass = hasattr(sys, "_MEIPASS")
            old_meipass = getattr(sys, "_MEIPASS", None)
            sys._MEIPASS = str(fake_root)  # type: ignore[attr-defined]
            try:
                self.assertEqual(
                    resolve_bundled_path("config/layer_patterns.yaml").resolve(),
                    (fake_root / "config" / "layer_patterns.yaml").resolve(),
                )
                self.assertEqual(
                    resolve_bundled_path("config/jlc_cpl_rotation_offsets.yaml").resolve(),
                    (fake_root / "config" / "jlc_cpl_rotation_offsets.yaml").resolve(),
                )
            finally:
                if had_meipass:
                    sys._MEIPASS = old_meipass  # type: ignore[attr-defined]
                else:
                    delattr(sys, "_MEIPASS")

        self.assertEqual(_resolve_cli_argv([]), ["serve", "--host", "127.0.0.1", "--port", "49635"])
        self.assertEqual(_resolve_cli_argv(["status"]), ["status"])

        srv = create_bridge_server(host="127.0.0.1", port=0)
        port = srv.server_port
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0) as resp:
                self.assertEqual(int(resp.status), 200)
                self.assertTrue(resp.headers.get("Content-Type", "").startswith("text/html"))
                self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
                body = resp.read().decode("utf-8")
                self.assertIn("jlc-verify-bridge", body)
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            cmd = build_pyinstaller_command(
                ROOT_DIR,
                dist_dir=tmp_root / "dist",
                build_dir=tmp_root / "build",
            )
            self.assertIn("--onefile", cmd)
            joined = " ".join(cmd)
            self.assertIn("layer_patterns.yaml", joined)
            self.assertIn("jlc_cpl_rotation_offsets.yaml", joined)
            self.assertTrue(cmd[-1].endswith("bridge_exe_entry.py"))

        dry = subprocess.run(
            [sys.executable, str(ROOT_DIR / "scripts" / "build_bridge_exe.py"), "--dry-run"],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            check=True,
        )
        dry_json = json.loads(dry.stdout)
        self.assertTrue(dry_json["dry_run"])
        self.assertIn("--onefile", dry_json["command"])

    def test_security_hardening_truncated_agent_lookup_and_eext_loop_fixes(self) -> None:
        from jlc_fab_verify.eda_bridge import _extract_alignment_summary, normalize_findings_payload

        # 1. Flat agent_report alignment & truncated finding_ids (> 20) remain locateable
        fake_agent = {
            "schema_version": "1.0",
            "report_type": "jlc_fab_verify_agent_report",
            "tool_version": "0.1.0",
            "verdict": "FAIL",
            "exit_code_hint": 1,
            "board": {
                "project_id": "trunc_test",
                "variant": "default",
                "layer_count": 2,
                "truth_mode": "direct",
                "alignment_passed": True,
                "max_residual_mm": 0.0012,
                "scale_factor": 1.0,
            },
            "counts": {"fatal": 0, "error": 25, "warn": 0, "total": 25},
            "runtime_ms": 10.0,
            "peak_memory_mb": 20.0,
            "degraded_checks": [],
            "limitations": [],
            "root_cause_groups": [
                {
                    "group_id": "RCG-01",
                    "root_cause_code": "MISSING_STENCIL_OPENING",
                    "severity": "error",
                    "check_type": "stencil",
                    "count": 25,
                    "finding_ids": [f"F-{i:04d}" for i in range(1, 26)],
                    "designators": ["U1"],
                    "net_names": ["GND"],
                    "layers": ["top"],
                    "affected_locations_mm": [
                        {
                            "finding_id": f"F-{i:04d}",
                            "x": float(i),
                            "y": 2.0,
                            "layer": "top",
                            "designators": ["U1"],
                            "net_names": ["GND"],
                            "expected": "paste",
                            "actual": "missing",
                        }
                        for i in range(1, 21)
                    ],
                    "truncated_count": 5,
                    "likely_cause": "paste missing",
                    "remediation_steps": ["Fix paste"],
                    "easyeda_pro_target": {"editor": "pcb", "zoom_mm": [12.5, 8.25]},
                }
            ],
        }
        al_flat = _extract_alignment_summary(None, fake_agent)
        self.assertIsNotNone(al_flat)
        assert al_flat is not None
        self.assertEqual(al_flat["max_residual_mm"], 0.0012)
        norm = normalize_findings_payload(fake_agent)
        self.assertEqual(len(norm["findings"]), 25)
        f25 = next(f for f in norm["findings"] if f["finding_id"] == "F-0025")
        self.assertEqual(f25["location_mm"]["x"], 12.5)
        self.assertEqual(f25["location_mm"]["y"], 8.25)

        with tempfile.TemporaryDirectory() as tmp:
            rep_dir = Path(tmp) / "agent_only"
            rep_dir.mkdir()
            (rep_dir / "agent_report.json").write_text(json.dumps(fake_agent), encoding="utf-8")
            loc_truncated = handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 901,
                    "method": "tools/call",
                    "params": {
                        "name": "locate_finding_in_easyeda",
                        "arguments": {"report_dir": str(rep_dir), "finding_id": "F-0025", "dry_run": True},
                    },
                }
            )
            assert loc_truncated is not None
            self.assertFalse(loc_truncated["result"]["isError"])
            self.assertEqual(loc_truncated["result"]["structuredContent"]["finding_id"], "F-0025")

        # 2. report.html recognizes extension_connected and bridge_dispatched
        with tempfile.TemporaryDirectory() as tmp:
            out_a = Path(tmp) / "out_a"
            run_verification(
                project_path=BOARD_A_DIR / "project",
                truth_path=None,
                package_path=BOARD_A_DIR / "fab_clean.zip",
                out_dir=out_a,
                report_format="html",
                overlay_format="none",
            )
            html_txt = (out_a / "report.html").read_text(encoding="utf-8")
            self.assertIn("extension_connected", html_txt)
            self.assertIn("bridge_dispatched", html_txt)

        # 3. Companion bridge CSRF/CORS hardening & /verify-live non-default variant check
        bridge_srv = create_bridge_server(host="127.0.0.1", port=0)
        br_url = f"http://127.0.0.1:{bridge_srv.server_port}"
        th = threading.Thread(target=bridge_srv.serve_forever, daemon=True)
        th.start()
        try:
            # text/plain simple POST blocked with 415
            req_txt = urllib.request.Request(
                f"{br_url}/clear",
                data=b"{}",
                headers={"Content-Type": "text/plain"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cm_415:
                urllib.request.urlopen(req_txt, timeout=2.0)
            self.assertEqual(cm_415.exception.code, 415)

            # Origin: null blocked on /variants & /verify with 403 and no ACAO header
            req_null_var = urllib.request.Request(
                f"{br_url}/variants",
                data=json.dumps({"project_path": str(BOARD_C_DIR / "project")}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": "null"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cm_403:
                urllib.request.urlopen(req_null_var, timeout=2.0)
            self.assertEqual(cm_403.exception.code, 403)
            self.assertIsNone(cm_403.exception.headers.get("Access-Control-Allow-Origin"))

            # Origin: https://pro.lceda.cn is allowed on /variants
            req_lceda_var = urllib.request.Request(
                f"{br_url}/variants",
                data=json.dumps({"project_path": str(BOARD_C_DIR / "project")}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": "https://pro.lceda.cn"},
                method="POST",
            )
            with urllib.request.urlopen(req_lceda_var, timeout=2.0) as resp_lceda:
                self.assertEqual(int(resp_lceda.status), 200)
                self.assertEqual(resp_lceda.headers.get("Access-Control-Allow-Origin"), "https://pro.lceda.cn")

            # Origin: https://evil.example blocked on POST /locate with 403
            req_evil_loc = urllib.request.Request(
                f"{br_url}/locate",
                data=json.dumps({"finding_id": "F-0001"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cm_evil:
                urllib.request.urlopen(req_evil_loc, timeout=2.0)
            self.assertEqual(cm_evil.exception.code, 403)

            # /verify-live with raw epcb2_source + non-default variant returns 400
            with zipfile.ZipFile(BOARD_B_DIR / "fab_clean.zip", "r") as zf:
                gname = next(n for n in zf.namelist() if n.lower().endswith(".zip"))
                gb64 = base64.b64encode(zf.read(gname)).decode("ascii")
            epcb2_txt = (BOARD_B_DIR / "project" / "pcb" / "PCB1.epcb2").read_text(encoding="utf-8")
            req_live_var = urllib.request.Request(
                f"{br_url}/verify-live",
                data=json.dumps(
                    {
                        "epcb2_source": epcb2_txt,
                        "gerber_zip_b64": gb64,
                        "variant": "lite",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cm_live:
                urllib.request.urlopen(req_live_var, timeout=5.0)
            self.assertEqual(cm_live.exception.code, 400)
        finally:
            bridge_srv.shutdown()
            bridge_srv.server_close()
            th.join(timeout=2.0)

        # 4. Node.js .eext non-string callback guard + rapid stop/start epoch cancellation + top-menu error toast + committed .eext parity
        node = shutil.which("node")
        if node:
            ext_js_path = json.dumps(str((EXT_DIR / "src" / "index.js").resolve()))
            node_test = f"""
const assert = require('assert');
let abortedCount = 0;
const toasts = [];
globalThis.AbortController = class {{
  constructor() {{ this.signal = {{ aborted: false }}; }}
  abort() {{ this.signal.aborted = true; abortedCount += 1; }}
}};
globalThis.fetch = async (_url, opts) => new Promise((_resolve, reject) => {{
  setTimeout(() => reject(new Error(opts && opts.signal && opts.signal.aborted ? 'aborted' : 'timeout')), 200);
}});
globalThis.eda = {{
  sys_MessageBus: {{ rpcService: () => {{}}, publish: () => {{}} }},
  sys_Message: {{ showToastMessage: (msg, type, sec) => {{ toasts.push({{ msg, type, sec }}); }} }},
  pcb_ManufactureData: {{
    getGerberFile: async () => new Uint8Array([80, 75, 3, 4]),
  }},
  sys_FileManager: {{
    getDocumentSource: async () => 'DOCHEAD||{{}}',
  }},
  sys_ClientUrl: {{
    request: async () => {{ throw new Error('ECONNREFUSED 127.0.0.1:49635'); }},
  }},
}};
const ext = require({ext_js_path});
(async () => {{
  const st1 = await ext.toggleBridgeLink({{ clickEvent: true }});
  assert.strictEqual(st1.running, true);
  assert.strictEqual(st1.bridgeUrl, 'http://127.0.0.1:49635');
  const st2 = await ext.toggleBridgeLink({{ clickEvent: true }});
  assert.strictEqual(st2.running, false);
  assert.ok(abortedCount >= 1);

  const menuRes = await ext.verifyCurrentPcbLive();
  assert.strictEqual(menuRes.ok, false);
  assert.ok(menuRes.error);
  const errToast = toasts.find((t) => t.type === 'error');
  assert.ok(errToast, 'Expected error toast on top-menu failure');
  assert.ok(errToast.sec >= 1 && errToast.sec <= 15, 'Toast duration must be in seconds, got ' + errToast.sec);
  console.log(JSON.stringify({{ ok: true, abortedCount, toastSec: errToast.sec }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
            proc = subprocess.run([node, "-e", node_test], capture_output=True, check=True)
            self.assertTrue(json.loads(proc.stdout.decode("utf-8"))["ok"])

        with tempfile.TemporaryDirectory() as tmp:
            fresh_eext = Path(tmp) / "fresh.eext"
            build_eext_package(EXT_DIR, fresh_eext)
            committed_eext = EXT_DIR / "jlc-fab-verify-inspector.eext"
            self.assertEqual(committed_eext.read_bytes(), fresh_eext.read_bytes())
            with zipfile.ZipFile(fresh_eext, "r") as zf:
                for info in zf.infolist():
                    self.assertEqual(info.create_system, 3, f"Expected POSIX create_system=3 for {info.filename}")

    def test_real_device_http_transports_and_eext_live_export_fallbacks(self) -> None:
        from jlc_fab_verify.eda_bridge import _canonical_live_table_filename

        sha_b = compute_path_sha256(BOARD_B_DIR)
        with zipfile.ZipFile(BOARD_B_DIR / "fab_clean.zip", "r") as zf:
            names = zf.namelist()
            gname = next(n for n in names if n.lower().endswith(".zip"))
            bname = next(n for n in names if "bom" in n.lower() and n.lower().endswith((".xlsx", ".csv")))
            cname = next(n for n in names if ("cpl" in n.lower() or "pickandplace" in n.lower()) and n.lower().endswith((".csv", ".xlsx")))
            bom_raw_bytes = zf.read(bname)
            cpl_raw_bytes = zf.read(cname)
            gerber_b64 = base64.b64encode(zf.read(gname)).decode("ascii")
            bom_b64 = base64.b64encode(bom_raw_bytes).decode("ascii")
            cpl_b64 = base64.b64encode(cpl_raw_bytes).decode("ascii")

        # Unit checks: extensionless, mismatched, Chinese, and unsafe filenames
        self.assertEqual(
            _canonical_live_table_filename("PickAndPlace_live", kind="cpl", default_name="PickAndPlace.csv", raw_bytes=cpl_raw_bytes),
            "PickAndPlace_live.csv",
        )
        self.assertEqual(
            _canonical_live_table_filename("BOM_live", kind="bom", default_name="BOM.xlsx", raw_bytes=bom_raw_bytes),
            "BOM_live.xlsx",
        )
        self.assertEqual(
            _canonical_live_table_filename("BOM_live.xlsx", kind="bom", default_name="BOM.xlsx", raw_bytes=b"Designator,Comment\nC1,100nF\n"),
            "BOM_live.csv",
        )
        self.assertEqual(
            _canonical_live_table_filename("PickAndPlace_live", kind="cpl", default_name="PickAndPlace.csv", raw_bytes=bom_raw_bytes),
            "PickAndPlace_live.xlsx",
        )
        self.assertEqual(
            _canonical_live_table_filename("PickAndPlace_live.txt", kind="cpl", default_name="PickAndPlace.csv", raw_bytes=cpl_raw_bytes),
            "PickAndPlace_live.csv",
        )
        self.assertEqual(
            _canonical_live_table_filename("物料清单", kind="bom", default_name="BOM.xlsx", raw_bytes=bom_raw_bytes),
            "BOM_live.xlsx",
        )
        self.assertEqual(
            _canonical_live_table_filename("坐标文件", kind="cpl", default_name="PickAndPlace.csv", raw_bytes=cpl_raw_bytes),
            "PickAndPlace_live.csv",
        )
        with self.assertRaises(ValueError):
            _canonical_live_table_filename("evil.exe", kind="cpl", default_name="PickAndPlace.csv", raw_bytes=cpl_raw_bytes)
        with self.assertRaises(ValueError):
            _canonical_live_table_filename("../evil.csv", kind="cpl", default_name="PickAndPlace.csv", raw_bytes=cpl_raw_bytes)

        epcb2_txt = (BOARD_B_DIR / "project" / "pcb" / "PCB1.epcb2").read_text(encoding="utf-8")
        live_payload_bytes = json.dumps(
            {
                "variant": "default",
                "overlay_format": "none",
                "epcb2_source": epcb2_txt,
                "gerber_zip_b64": gerber_b64,
                "bom_filename": Path(bname).name,
                "bom_b64": bom_b64,
                "cpl_filename": Path(cname).name,
                "cpl_b64": cpl_b64,
            }
        ).encode("utf-8")

        bridge_srv = create_bridge_server(host="127.0.0.1", port=0)
        port = bridge_srv.server_port
        br_url = f"http://127.0.0.1:{port}"
        th = threading.Thread(target=bridge_srv.serve_forever, daemon=True)
        th.start()
        try:
            # 1. CORS preflight advertises X-JLC-Fab-Verify
            opt_req = urllib.request.Request(
                f"{br_url}/verify-live",
                headers={"Origin": "https://pro.lceda.cn", "Access-Control-Request-Method": "POST"},
                method="OPTIONS",
            )
            with urllib.request.urlopen(opt_req, timeout=5.0) as opt_resp:
                self.assertEqual(int(opt_resp.status), 204)
                allow_hdrs = opt_resp.headers.get("Access-Control-Allow-Headers") or ""
                self.assertIn("X-JLC-Fab-Verify", allow_hdrs)

            # 2. Transfer-Encoding: chunked POST (no Content-Length header) succeeds
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30.0)
            try:
                conn.putrequest("POST", "/verify-live")
                conn.putheader("Host", f"127.0.0.1:{port}")
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Transfer-Encoding", "chunked")
                conn.endheaders()
                chunk_sz = 256 * 1024
                for idx in range(0, len(live_payload_bytes), chunk_sz):
                    part = live_payload_bytes[idx : idx + chunk_sz]
                    conn.send(f"{len(part):x}\r\n".encode("ascii") + part + b"\r\n")
                conn.send(b"0\r\n\r\n")
                chunk_resp = conn.getresponse()
                chunk_body = json.loads(chunk_resp.read().decode("utf-8"))
                self.assertEqual(chunk_resp.status, 200)
                self.assertTrue(chunk_body["ok"])
                self.assertEqual(chunk_body["report"]["status"], "pass")
                self.assertEqual(chunk_body["report"]["findings"], [])
            finally:
                conn.close()

            # 3. multipart/form-data CSRF guard (415 without custom header, 200 with X-JLC-Fab-Verify: 1)
            boundary = "----JlcVerifyTestBoundary98765"
            mp_small_body = (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="payload"; filename="payload.json"\r\n'
                f"Content-Type: application/json\r\n\r\n{{}}\r\n--{boundary}--\r\n"
            ).encode("utf-8")
            mp_body = (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="payload"; filename="payload.json"\r\n'
                f"Content-Type: application/json\r\n\r\n"
            ).encode("utf-8") + live_payload_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

            req_mp_no_hdr = urllib.request.Request(
                f"{br_url}/verify-live",
                data=mp_small_body,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cm_mp_415:
                urllib.request.urlopen(req_mp_no_hdr, timeout=5.0)
            self.assertEqual(cm_mp_415.exception.code, 415)

            req_mp_ok = urllib.request.Request(
                f"{br_url}/verify-live",
                data=mp_body,
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "X-JLC-Fab-Verify": "1",
                },
                method="POST",
            )
            with urllib.request.urlopen(req_mp_ok, timeout=30.0) as mp_resp:
                self.assertEqual(int(mp_resp.status), 200)
                mp_res = json.loads(mp_resp.read().decode("utf-8"))
                self.assertEqual(mp_res["report"]["status"], "pass")

            # 4. Empty 0-byte POST rejected on /verify-live with EMPTY_REQUEST_BODY, allowed on /clear
            req_empty_live = urllib.request.Request(
                f"{br_url}/verify-live",
                data=b"",
                headers={"Content-Type": "application/json", "Content-Length": "0"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as cm_empty:
                urllib.request.urlopen(req_empty_live, timeout=5.0)
            self.assertEqual(cm_empty.exception.code, 400)
            empty_err = json.loads(cm_empty.exception.read().decode("utf-8"))
            self.assertEqual(empty_err["code"], "EMPTY_REQUEST_BODY")
            self.assertEqual(empty_err["debug"]["raw_bytes"], 0)

            # 4b. Extensionless live BOM/CPL filenames (as returned by EasyEDA Pro File.name) succeed over HTTP
            extless_bytes = json.dumps(
                {
                    "variant": "default",
                    "overlay_format": "none",
                    "epcb2_source": epcb2_txt,
                    "gerber_zip_b64": gerber_b64,
                    "bom_filename": "BOM_live",
                    "bom_b64": bom_b64,
                    "cpl_filename": "PickAndPlace_live",
                    "cpl_b64": cpl_b64,
                }
            ).encode("utf-8")
            req_extless = urllib.request.Request(
                f"{br_url}/verify-live",
                data=extless_bytes,
                headers={"Content-Type": "application/json", "X-JLC-Fab-Verify": "1"},
                method="POST",
            )
            with urllib.request.urlopen(req_extless, timeout=30.0) as extless_resp:
                self.assertEqual(int(extless_resp.status), 200)
                extless_res = json.loads(extless_resp.read().decode("utf-8"))
                self.assertEqual(extless_res["report"]["status"], "pass")
                self.assertEqual(extless_res["report"]["findings"], [])

            req_empty_clear = urllib.request.Request(
                f"{br_url}/clear",
                data=b"",
                headers={"Content-Type": "application/json", "Content-Length": "0"},
                method="POST",
            )
            with urllib.request.urlopen(req_empty_clear, timeout=20.0) as clr_resp:
                self.assertEqual(int(clr_resp.status), 200)
                self.assertTrue(json.loads(clr_resp.read().decode("utf-8"))["ok"])

            # 5. Node.js self-healing transport fallback + exportLiveBundle footprint/project fallback
            node = shutil.which("node")
            if node:
                ext_js_path = json.dumps(str((EXT_DIR / "src" / "index.js").resolve()))
                fab_b_zip = json.dumps(str((BOARD_B_DIR / "fab_clean.zip").resolve()))
                pcb1_path = json.dumps(str((BOARD_B_DIR / "project" / "pcb" / "PCB1.epcb2").resolve()))
                bom_b_b64 = json.dumps(bom_b64)
                cpl_b_b64 = json.dumps(cpl_b64)
                node_script = f"""
const fs = require('fs');
const assert = require('assert');
const realFetch = globalThis.fetch;
const attemptLog = [];
let clientMode = 'drop-string-allow-blob';

globalThis.eda = {{
  sys_MessageBus: {{ rpcService: () => {{}}, publish: () => {{}} }},
  sys_Message: {{ showToastMessage: () => {{}} }},
  pcb_ManufactureData: {{
    getGerberFile: async () => fs.readFileSync({fab_b_zip}),
  }},
  sys_FileManager: {{
    getDocumentSource: async () => fs.readFileSync({pcb1_path}, 'utf8'),
  }},
  sys_ClientUrl: {{
    request: async (url, method, data, opts) => {{
      const hdrs = (opts && opts.headers) || {{}};
      if (clientMode === 'drop-string-allow-blob') {{
        if (typeof data === 'string') {{
          attemptLog.push('drop-string');
          return await realFetch(url, {{ method, headers: hdrs, body: '' }});
        }}
        if (data && typeof Blob !== 'undefined' && data instanceof Blob && !(typeof FormData !== 'undefined' && data instanceof FormData)) {{
          attemptLog.push('send-blob');
          const ab = await data.arrayBuffer();
          return await realFetch(url, {{ method, headers: hdrs, body: Buffer.from(ab) }});
        }}
      }} else if (clientMode === 'drop-string-and-blob-allow-formdata') {{
        if (typeof data === 'string') {{
          attemptLog.push('drop-string');
          return await realFetch(url, {{ method, headers: hdrs, body: '' }});
        }}
        if (data && typeof Blob !== 'undefined' && data instanceof Blob && !(typeof FormData !== 'undefined' && data instanceof FormData)) {{
          attemptLog.push('drop-blob');
          return await realFetch(url, {{ method, headers: hdrs, body: '' }});
        }}
        if (data && typeof FormData !== 'undefined' && data instanceof FormData) {{
          attemptLog.push('send-formdata');
          return await realFetch(url, {{ method, headers: hdrs, body: data }});
        }}
      }} else if (clientMode === 'drop-all-clienturl') {{
        attemptLog.push('drop-' + typeof data);
        const dropHdrs = Object.assign({{ 'Content-Type': 'application/json' }}, hdrs);
        return await realFetch(url, {{ method, headers: dropHdrs, body: '' }});
      }}
      const fetchOpts = {{ method, headers: hdrs }};
      if (data !== undefined) fetchOpts.body = data;
      return await realFetch(url, fetchOpts);
    }},
  }},
}};

const ext = require({ext_js_path});
(async () => {{
  clientMode = 'drop-string-allow-blob';
  const r1 = await ext.verifyCurrentPcbLive({{ bridgeUrl: {json.dumps(br_url)}, autoOpenPanel: false, overlayFormat: 'none' }});
  assert.strictEqual(r1.status, 'pass');
  assert.deepStrictEqual(attemptLog.slice(-2), ['drop-string', 'send-blob']);

  clientMode = 'drop-string-and-blob-allow-formdata';
  const r2 = await ext.verifyCurrentPcbLive({{ bridgeUrl: {json.dumps(br_url)}, autoOpenPanel: false, overlayFormat: 'none' }});
  assert.strictEqual(r2.status, 'pass');
  assert.deepStrictEqual(attemptLog.slice(-3), ['drop-string', 'drop-blob', 'send-formdata']);

  clientMode = 'drop-all-clienturl';
  const r3 = await ext.verifyCurrentPcbLive({{ bridgeUrl: {json.dumps(br_url)}, autoOpenPanel: false, overlayFormat: 'none' }});
  assert.strictEqual(r3.status, 'pass');
  clientMode = 'pass-through';
  const bridgeHealth = await ext.getBridgeHealth({json.dumps(br_url)});
  assert.strictEqual(bridgeHealth.ok, true);
  assert.strictEqual(bridgeHealth.report_loaded, true);
  assert.ok(typeof bridgeHealth.report_dir === 'string' && bridgeHealth.report_dir.length > 0);

  // Test exportLiveBundle footprint_sources forwarding (no JS merge) + getProjectFile fallback + live_client_diag
  let getProjCalled = 0;
  globalThis.eda.sys_FileManager = {{
    getDocumentSource: async () => '{{"type":"DOCHEAD"}}||{{"docType":"PCB","uuid":"pcb1"}}|',
    getDocumentFootprintSources: async () => [{{ footprintUuid: 'fp1', documentSource: '{{"type":"DOCHEAD"}}||{{"docType":"FOOTPRINT","uuid":"fp1"}}|' }}],
    getProjectFile: async () => {{
      getProjCalled += 1;
      return new Uint8Array([80, 75, 3, 4]);
    }},
  }};
  const b1 = await ext.exportLiveBundle({{}});
  assert.ok(!/"docType"\\s*:\\s*"FOOTPRINT"/.test(b1.epcb2_source));
  assert.ok(b1.epcb2_source.includes('PCB'));
  assert.ok(Array.isArray(b1.footprint_sources) && b1.footprint_sources.length === 1);
  assert.strictEqual(b1.footprint_sources[0].footprintUuid, 'fp1');
  assert.ok(b1.live_client_diag && b1.live_client_diag.fp_sources_count === 1);
  assert.ok(b1.project_zip_b64);
  assert.strictEqual(getProjCalled, 1);

  globalThis.eda.sys_FileManager = {{
    getDocumentSource: async () => undefined,
    getProjectFile: async () => new Uint8Array([80, 75, 3, 4]),
  }};
  const b2 = await ext.exportLiveBundle({{}});
  assert.ok(b2.project_zip_b64);
  assert.strictEqual(b2.epcb2_source, undefined);

  // Test extensionless BOM_live / PickAndPlace_live File.name normalization in exportLiveBundle
  const bomBuf = Buffer.from({bom_b_b64}, 'base64');
  const cplBuf = Buffer.from({cpl_b_b64}, 'base64');
  globalThis.eda.pcb_ManufactureData = {{
    getGerberFile: async () => fs.readFileSync({fab_b_zip}),
    getBomFile: async () => ({{ name: 'BOM_live', arrayBuffer: async () => bomBuf }}),
    getPickAndPlaceFile: async () => ({{ name: 'PickAndPlace_live', arrayBuffer: async () => cplBuf }}),
  }};
  globalThis.eda.sys_FileManager = {{
    getDocumentSource: async () => fs.readFileSync({pcb1_path}, 'utf8'),
  }};
  const b3 = await ext.exportLiveBundle({{}});
  assert.strictEqual(b3.bom_filename, 'BOM_live.xlsx');
  assert.strictEqual(b3.cpl_filename, 'PickAndPlace_live.csv');

  console.log(JSON.stringify({{ ok: true, attempts: attemptLog.length }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
                with tempfile.TemporaryDirectory() as node_tmp:
                    js_file = Path(node_tmp) / "run_node_test.js"
                    js_file.write_text(node_script, encoding="utf-8")
                    proc = subprocess.run([node, str(js_file)], capture_output=True, check=False)
                if proc.returncode != 0:
                    raise AssertionError(
                        f"Node test failed (exit={proc.returncode}):\n"
                        f"STDOUT: {proc.stdout.decode('utf-8', errors='replace')}\n"
                        f"STDERR: {proc.stderr.decode('utf-8', errors='replace')}"
                    )
                node_res = json.loads(proc.stdout.decode("utf-8"))
                self.assertTrue(node_res["ok"])
        finally:
            bridge_srv.shutdown()
            bridge_srv.server_close()
            th.join(timeout=2.0)

        self.assertEqual(sha_b, compute_path_sha256(BOARD_B_DIR))

    def test_iframe_live_path_isolation_and_offline_empty500_diagnostics(self) -> None:
        iframe_html = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
        _check_js_syntax(_extract_last_inline_script(iframe_html))
        self.assertIn("btn-clear-live-proj", iframe_html)
        ctx_block = re.search(
            r'rpcCall\("jlc_fab_verify\.getProjectContext"\)(.*?)\.catch\(\(\) => \{\}\);',
            iframe_html,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(ctx_block)
        assert ctx_block is not None
        self.assertNotIn("live-project-path", ctx_block.group(1))
        self.assertIn("ext-project-path", ctx_block.group(1))

        node = shutil.which("node")
        if node:
            ext_js_path = json.dumps(str((EXT_DIR / "src" / "index.js").resolve()))
            node_script = f"""
const assert = require('assert');
let mockResp = null;
globalThis.fetch = undefined;
globalThis.eda = {{
  sys_MessageBus: {{ rpcService: () => {{}}, publish: () => {{}} }},
  sys_Message: {{ showToastMessage: () => {{}} }},
  sys_ClientUrl: {{
    request: async () => mockResp,
  }},
}};
const ext = require({ext_js_path});
(async () => {{
  mockResp = {{ ok: false, status: 0, text: async () => '' }};
  await assert.rejects(
    () => ext.getBridgeHealth('http://127.0.0.1:49635'),
    (err) => String(err && err.message || '').includes('jlc-verify-bridge.exe')
  );

  mockResp = {{ ok: false, status: 500, text: async () => '' }};
  await assert.rejects(
    () => ext.getBridgeHealth('http://127.0.0.1:49635'),
    (err) => {{
      const m = String(err && err.message || '');
      return m.includes('jlc-verify-bridge.exe') && m !== 'HTTP 500';
    }}
  );

  console.log(JSON.stringify({{ ok: true }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
            proc = subprocess.run([node, "-e", node_script], capture_output=True, check=False)
            if proc.returncode != 0:
                raise AssertionError(
                    f"Node offline/empty-500 test failed:\n"
                    f"STDOUT: {proc.stdout.decode('utf-8', errors='replace')}\n"
                    f"STDERR: {proc.stderr.decode('utf-8', errors='replace')}"
                )
            self.assertTrue(json.loads(proc.stdout.decode("utf-8"))["ok"])

    def test_bridge_restart_seq_reset_and_crop_url_guard(self) -> None:
        # 1. GET /events returns buffered events immediately when since > cur_seq
        srv = create_bridge_server(host="127.0.0.1", port=0, report_path=None)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health?probe_gateway=0", timeout=2.0) as resp:
                h = json.loads(resp.read().decode("utf-8"))
            inst_id = h["bridge_instance_id"]
            self.assertTrue(inst_id)
            t0 = time.monotonic()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/events?since=99&wait=5&client=eext", timeout=3.0) as resp:
                ev = json.loads(resp.read().decode("utf-8"))
            self.assertLess(time.monotonic() - t0, 1.5)
            self.assertEqual(ev["bridge_instance_id"], inst_id)
            self.assertEqual(ev["seq"], 0)
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)

        # 2. Node test: pollBridgeEventsOnce resets seq on bridge_instance_id change & fetchCropDataUri rejects attacker URL
        node = shutil.which("node")
        if node:
            ext_js_path = json.dumps(str((EXT_DIR / "src" / "index.js").resolve()))
            node_script = f"""
const assert = require('assert');
const calls = [];
let nextResp = null;
globalThis.fetch = async (url, opts) => {{
  calls.push(String(url));
  return {{ ok: true, status: 200, text: async () => JSON.stringify(nextResp) }};
}};
globalThis.eda = {{
  sys_MessageBus: {{ rpcService: () => {{}}, publish: () => {{}} }},
  sys_Message: {{ showToastMessage: () => {{}} }},
}};
const ext = require({ext_js_path});
(async () => {{
  nextResp = {{ ok: true, bridge_instance_id: 'inst_A', seq: 5, events: [] }};
  let r = await ext.pollBridgeEventsOnce('http://127.0.0.1:49635', 0);
  assert.strictEqual(r.seq, 5);

  nextResp = {{ ok: true, bridge_instance_id: 'inst_B', seq: 1, events: [] }};
  r = await ext.pollBridgeEventsOnce('http://127.0.0.1:49635', 0);
  assert.strictEqual(r.seq, 1);

  await assert.rejects(() => ext.fetchCropDataUri('/report/crops/../../etc/passwd.png', 'http://127.0.0.1:49635'));
  await assert.rejects(() => ext.fetchCropDataUri('@attacker.example/x.png', 'http://127.0.0.1:49635'));
  console.log(JSON.stringify({{ ok: true }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
            proc = subprocess.run([node, "-e", node_script], capture_output=True, check=False)
            if proc.returncode != 0:
                raise AssertionError(
                    f"Node restart/crop-url test failed:\n"
                    f"STDOUT: {proc.stdout.decode('utf-8', errors='replace')}\n"
                    f"STDERR: {proc.stderr.decode('utf-8', errors='replace')}"
                )
            self.assertTrue(json.loads(proc.stdout.decode("utf-8"))["ok"])

    def test_v030_win_tray_onboarding_card_and_demo_asset(self) -> None:
        from unittest import mock

        from PIL import Image

        from jlc_fab_verify.win_tray import should_enable_tray
        from scripts.build_bridge_exe import build_pyinstaller_command

        # 1. should_enable_tray decision matrix on Windows
        with mock.patch.object(sys, "platform", "win32"):
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("JLC_BRIDGE_NO_TRAY", None)
                os.environ.pop("CI", None)
                self.assertTrue(should_enable_tray(invoked_empty_argv=False, tray_flag=True))
                self.assertFalse(should_enable_tray(invoked_empty_argv=True, tray_flag=False))
                with mock.patch.object(sys, "frozen", True, create=True):
                    self.assertTrue(should_enable_tray(invoked_empty_argv=True, tray_flag=None))
                    self.assertFalse(should_enable_tray(invoked_empty_argv=False, tray_flag=None))
                with mock.patch.object(sys, "frozen", False, create=True):
                    self.assertFalse(should_enable_tray(invoked_empty_argv=True, tray_flag=None))
            with mock.patch.dict(os.environ, {"JLC_BRIDGE_NO_TRAY": "1"}, clear=False):
                with mock.patch.object(sys, "frozen", True, create=True):
                    self.assertFalse(should_enable_tray(invoked_empty_argv=True, tray_flag=None))

        # 2. PyInstaller command uses --noconsole, bundles win_tray & .ico asset
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            fake_ico = tmp_root / "jlc-verify-bridge.ico"
            fake_ico.write_bytes(b"ICO")
            cmd = build_pyinstaller_command(
                ROOT_DIR,
                dist_dir=tmp_root / "dist",
                build_dir=tmp_root / "build",
                ico_path=fake_ico,
            )
            self.assertIn("--noconsole", cmd)
            self.assertNotIn("--console", cmd)
            self.assertIn("jlc_fab_verify.win_tray", cmd)
            joined = " ".join(cmd)
            self.assertIn("jlc-verify-bridge.ico", joined)

        # 3. Panel HTML includes bridge offline beginner onboarding card & latest release URL
        html_text = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="bridge-guide-card"', html_text)
        self.assertIn('id="btn-recheck-bridge"', html_text)
        self.assertIn("https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest", html_text)

        # 4. Real v0.3.0 demo-live-pass.png is valid PNG and bundled inside .eext
        demo_pass = EXT_DIR / "images" / "demo-live-pass.png"
        self.assertTrue(demo_pass.is_file())
        with Image.open(demo_pass) as im:
            self.assertGreaterEqual(im.width, 600)
            self.assertGreaterEqual(im.height, 600)
        with tempfile.TemporaryDirectory() as tmp:
            eext_out = Path(tmp) / "test.eext"
            build_eext_package(EXT_DIR, eext_out)
            with zipfile.ZipFile(eext_out, "r") as zf:
                self.assertIn("images/demo-live-pass.png", zf.namelist())

    def test_v030_desktop_app_window_and_zh_status_dashboard(self) -> None:
        from unittest import mock

        from jlc_fab_verify.eda_bridge import _render_bridge_status_html
        from jlc_fab_verify.win_tray import (
            build_app_window_command,
            open_desktop_window,
            reset_app_window_placement,
        )

        # 1. App-window command flags & placement reset
        with tempfile.TemporaryDirectory() as tmp:
            profile_dir = Path(tmp) / "profile"
            self.assertFalse(reset_app_window_placement(None))
            self.assertFalse(reset_app_window_placement(profile_dir))
            prefs_path = profile_dir / "Default" / "Preferences"
            prefs_path.parent.mkdir(parents=True, exist_ok=True)
            prefs_path.write_text(
                json.dumps(
                    {
                        "browser": {
                            "window_placement": {"maximized": True, "left": 0, "top": 0, "right": 1920, "bottom": 1080},
                            "app_window_placement": {"maximized": True},
                            "has_seen_welcome_page": True,
                        },
                        "profile": {
                            "window_placement": {"maximized": True},
                            "name": "Default",
                        },
                    }
                ),
                encoding="utf-8",
            )
            self.assertTrue(reset_app_window_placement(profile_dir))
            cleaned = json.loads(prefs_path.read_text(encoding="utf-8"))
            self.assertNotIn("window_placement", cleaned["browser"])
            self.assertNotIn("app_window_placement", cleaned["browser"])
            self.assertTrue(cleaned["browser"]["has_seen_welcome_page"])
            self.assertNotIn("window_placement", cleaned["profile"])
            self.assertEqual(cleaned["profile"]["name"], "Default")
            self.assertFalse(reset_app_window_placement(profile_dir))

            cmd = build_app_window_command(
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                "http://127.0.0.1:49635/",
                width=480,
                height=680,
                profile_dir=profile_dir,
            )
            self.assertIn("--app=http://127.0.0.1:49635/", cmd)
            self.assertIn("--window-size=480,680", cmd)
            self.assertIn("--disable-features=Translate", cmd)
            self.assertIn("--no-first-run", cmd)
            self.assertIn("--no-default-browser-check", cmd)
            self.assertIn(f"--user-data-dir={profile_dir}", cmd)

        # 2. Loopback-only guard rejects external/LAN URLs without spawning
        with mock.patch("jlc_fab_verify.win_tray.subprocess.Popen") as mock_popen, mock.patch(
            "jlc_fab_verify.win_tray.webbrowser.open"
        ) as mock_wb:
            self.assertFalse(open_desktop_window("https://evil.example/"))
            self.assertFalse(open_desktop_window("http://192.168.1.10:49635/"))
            mock_popen.assert_not_called()
            mock_wb.assert_not_called()

        # 3. Spawns Edge --app window on loopback URL when browser is available
        with mock.patch.object(sys, "platform", "win32"), mock.patch(
            "jlc_fab_verify.win_tray.find_app_mode_browser",
            return_value=r"C:\Mock\msedge.exe",
        ), mock.patch("jlc_fab_verify.win_tray.subprocess.Popen") as mock_popen, mock.patch(
            "jlc_fab_verify.win_tray.webbrowser.open"
        ) as mock_wb:
            self.assertTrue(open_desktop_window("http://127.0.0.1:49635/"))
            mock_popen.assert_called_once()
            spawned_cmd = mock_popen.call_args.args[0]
            self.assertEqual(spawned_cmd[0], r"C:\Mock\msedge.exe")
            self.assertIn("--app=http://127.0.0.1:49635/", spawned_cmd)
            mock_wb.assert_not_called()

        # 4. Falls back to webbrowser.open when no Edge/Chrome executable is found
        with mock.patch.object(sys, "platform", "win32"), mock.patch(
            "jlc_fab_verify.win_tray.find_app_mode_browser",
            return_value=None,
        ), mock.patch("jlc_fab_verify.win_tray.webbrowser.open", return_value=True) as mock_wb:
            self.assertTrue(open_desktop_window("http://127.0.0.1:49635/"))
            mock_wb.assert_called_once_with("http://127.0.0.1:49635/")

        # 5. Pure-Chinese anti-translate dark dashboard HTML + JS syntax + XSS hygiene
        html_text = _render_bridge_status_html().decode("utf-8")
        self.assertIn('<html lang="zh-CN" translate="no" class="notranslate">', html_text)
        self.assertIn('<meta name="google" content="notranslate"/>', html_text)
        self.assertIn('<meta name="color-scheme" content="dark"/>', html_text)
        self.assertIn("jlc-verify-bridge", html_text)
        self.assertIn("FabVerify 本地校验引擎", html_text)
        self.assertIn("打开双面交互叠图", html_text)
        self.assertIn("关闭此窗口后引擎将继续常驻右下角托盘", html_text)
        self.assertIn("引擎已就绪 · 待命", html_text)
        self.assertIn("已联通嘉立创 EDA", html_text)
        self.assertIn("已连接 · AI 实时联动中", html_text)
        self.assertIn("@media (min-width: 860px)", html_text)
        self.assertIn("col-main", html_text)
        self.assertIn("col-side", html_text)
        self.assertIn("v0.7.0", html_text)
        self.assertIn("输入 GitHub 英文用户名（如 xuxiaojiu0701-collab）", html_text)
        self.assertNotIn("等待嘉立创 EDA 连接", html_text)
        for old_label in ("Bridge Service", "Report Loaded", "Waiting for EasyEDA Pro", "Quick Setup"):
            self.assertNotIn(old_label, html_text)
        inline_js = _extract_last_inline_script(html_text)
        self.assertNotIn("innerHTML", inline_js)
        _check_js_syntax(inline_js)

        # 6. /health exposes eda_seen independently from extension_connected
        srv = create_bridge_server(host="127.0.0.1", port=0, report_path=None)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health?probe_gateway=0", timeout=2.0) as resp:
                h0 = json.loads(resp.read().decode("utf-8"))
            self.assertFalse(h0.get("eda_seen"))
            self.assertFalse(h0.get("extension_connected"))

            req_eda = urllib.request.Request(
                f"http://127.0.0.1:{port}/health?probe_gateway=0",
                headers={"X-JLC-Fab-Verify": "1"},
                method="GET",
            )
            with urllib.request.urlopen(req_eda, timeout=2.0) as resp:
                h1 = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(h1.get("eda_seen"))
            self.assertFalse(h1.get("extension_connected"))

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health?probe_gateway=0", timeout=2.0) as resp:
                h2 = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(h2.get("eda_seen"))
            self.assertFalse(h2.get("extension_connected"))
        finally:
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2.0)

    def test_v031_enig_genesis_badge_theme_and_report_integration(self) -> None:
        from unittest import mock

        from jlc_fab_verify import enig_badge
        from jlc_fab_verify.eda_bridge import _render_bridge_status_html

        # 1. Username normalization & validation
        self.assertEqual(enig_badge.normalize_github_username("  @xuxiaojiu0701-collab "), "xuxiaojiu0701-collab")
        for bad_name in ("", "   ", "@", "bad name", "alice/bob", "-leading", "trailing-"):
            with self.assertRaises(ValueError):
                enig_badge.normalize_github_username(bad_name)

        # 2. Multi-page unauthenticated /users/{user}/starred + /repos/{repo} lookup (mocked, zero real network)
        page1 = [
            {"starred_at": f"2026-12-20T00:{i:02d}:00Z", "repo": {"full_name": f"other/repo-{i}"}}
            for i in range(1, 101)
        ]
        page2 = [
            {"starred_at": "2026-12-21T01:00:00Z", "repo": {"full_name": "other/extra"}},
            {"starred_at": "2026-12-21T01:05:00Z", "repo": {"full_name": "xuxiaojiu0701-collab/jlc-fab-verify"}},
        ]
        seen_urls: list[str] = []

        class _FakeResp:
            def __init__(self, payload_obj: object) -> None:
                self._raw = json.dumps(payload_obj).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *args: object) -> bool:
                return False

        def _fake_opener(req: urllib.request.Request, timeout: float = 8.0) -> _FakeResp:
            seen_urls.append(req.full_url)
            if "/users/alice/starred" in req.full_url:
                if req.full_url.endswith("&page=1"):
                    return _FakeResp(page1)
                if req.full_url.endswith("&page=2"):
                    return _FakeResp(page2)
                return _FakeResp([])
            if "/users/nobody-here/starred" in req.full_url:
                return _FakeResp([])
            if "/users/missing-user/starred" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 404, "not found", hdrs=None, fp=None)
            if req.full_url.endswith("/repos/xuxiaojiu0701-collab/jlc-fab-verify"):
                return _FakeResp({"stargazers_count": 42})
            return _FakeResp([])

        rank, login, starred_at = enig_badge.lookup_github_stargazer("alice", opener=_fake_opener)
        self.assertEqual((rank, login, starred_at), (42, "alice", "2026-12-21T01:05:00Z"))
        self.assertEqual(len(seen_urls), 3)

        with self.assertRaises(enig_badge.StarNotFoundError):
            enig_badge.lookup_github_stargazer("nobody-here", opener=_fake_opener)

        with self.assertRaises(enig_badge.StarNotFoundError):
            enig_badge.lookup_github_stargazer("missing-user", opener=_fake_opener)

        def _rate_limited_opener(req: urllib.request.Request, timeout: float = 8.0) -> _FakeResp:
            raise urllib.error.HTTPError(req.full_url, 403, "rate limit", hdrs=None, fp=None)

        with self.assertRaises(enig_badge.GitHubLookupError) as cm_rl:
            enig_badge.lookup_github_stargazer("alice", opener=_rate_limited_opener)
        self.assertEqual(cm_rl.exception.status_code, 503)

        # 3. Cache hit avoids duplicate network requests (2 calls total: starred + repo)
        enig_badge.clear_stargazer_cache()
        calls_cached = {"n": 0}

        def _counting_urlopen(req: urllib.request.Request, timeout: float = 8.0) -> _FakeResp:
            calls_cached["n"] += 1
            if "/repos/" in req.full_url:
                return _FakeResp({"stargazers_count": 1})
            return _FakeResp(page2)

        with mock.patch("jlc_fab_verify.enig_badge.urllib.request.urlopen", side_effect=_counting_urlopen):
            r1 = enig_badge.lookup_github_stargazer("alice")
            r2 = enig_badge.lookup_github_stargazer("ALICE")
        self.assertEqual(r1[0], 1)
        self.assertEqual(r2[0], 1)
        self.assertEqual(calls_cached["n"], 2)
        enig_badge.clear_stargazer_cache()

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tmp_badge = base / "enig_badge.json"

            # 4. Single-machine permanent seal & theme toggle
            with self.assertRaises(ValueError):
                enig_badge.set_badge_theme_enabled(True, badge_path=tmp_badge)

            st, already = enig_badge.forge_badge(
                "@alice",
                badge_path=tmp_badge,
                lookup_fn=lambda _u: (2, "Alice", "2026-12-23T01:00:00Z"),
            )
            self.assertFalse(already)
            self.assertTrue(st["forged"])
            self.assertTrue(st["sealed"])
            self.assertTrue(st["theme_enabled"])
            self.assertEqual(st["badge_no"], 2)
            self.assertEqual(st["github_username"], "Alice")

            st_again, already2 = enig_badge.forge_badge(
                "alice",
                badge_path=tmp_badge,
                lookup_fn=lambda _u: (_ for _ in ()).throw(AssertionError("should not re-lookup")),
            )
            self.assertTrue(already2)
            self.assertEqual(st_again["badge_no"], 2)

            with self.assertRaises(enig_badge.BadgeAlreadySealedError):
                enig_badge.forge_badge(
                    "bob",
                    badge_path=tmp_badge,
                    lookup_fn=lambda _u: (3, "bob", "2026-12-23T02:00:00Z"),
                )

            st_off = enig_badge.set_badge_theme_enabled(False, badge_path=tmp_badge)
            self.assertFalse(st_off["theme_enabled"])
            st_on = enig_badge.set_badge_theme_enabled(True, badge_path=tmp_badge)
            self.assertTrue(st_on["theme_enabled"])

            # 5. Bridge HTTP endpoints + CORS guards + Node.js extension RPC wrappers
            http_badge = base / "http_badge.json"
            srv = create_bridge_server(host="127.0.0.1", port=0, badge_path=http_badge)
            br_url = f"http://127.0.0.1:{srv.server_port}"
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                def _req(path: str, method: str = "GET", body: dict | None = None, origin: str | None = None) -> tuple[int, dict]:
                    data = json.dumps(body).encode("utf-8") if body is not None else None
                    headers = {"Accept": "application/json"}
                    if data is not None:
                        headers["Content-Type"] = "application/json"
                    if origin is not None:
                        headers["Origin"] = origin
                    r = urllib.request.Request(f"{br_url}{path}", data=data, headers=headers, method=method)
                    try:
                        with urllib.request.urlopen(r, timeout=5.0) as resp:
                            return int(resp.status), json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as err:
                        return int(err.code), json.loads(err.read().decode("utf-8"))

                st_code, h0 = _req("/health?probe_gateway=0")
                self.assertEqual(st_code, 200)
                self.assertFalse(h0["enig_badge"]["forged"])

                st_code, b0 = _req("/badge")
                self.assertEqual(st_code, 200)
                self.assertFalse(b0["badge"]["forged"])

                st_code, _ = _req("/badge/theme", method="POST", body={"enabled": True})
                self.assertEqual(st_code, 400)

                for bad_origin in ("null", "https://evil.example"):
                    st_g, _ = _req("/badge", origin=bad_origin)
                    self.assertEqual(st_g, 403)
                    st_p, _ = _req("/badge/forge", method="POST", body={"github_username": "alice"}, origin=bad_origin)
                    self.assertEqual(st_p, 403)

                with mock.patch(
                    "jlc_fab_verify.enig_badge.lookup_github_stargazer",
                    return_value=(7, "Alice", "2026-12-23T01:00:00Z"),
                ):
                    st_f, forged = _req("/badge/forge", method="POST", body={"github_username": "alice"})
                self.assertEqual(st_f, 200)
                self.assertFalse(forged["already_sealed"])
                self.assertEqual(forged["badge"]["badge_no"], 7)
                self.assertTrue(forged["badge"]["theme_enabled"])

                st_c, conflict = _req("/badge/forge", method="POST", body={"github_username": "bob"})
                self.assertEqual(st_c, 409)
                self.assertEqual(conflict["code"], "ALREADY_SEALED")

                st_t0, t0 = _req("/badge/theme", method="POST", body={"enabled": False})
                self.assertEqual(st_t0, 200)
                self.assertFalse(t0["badge"]["theme_enabled"])
                self.assertFalse(_req("/health?probe_gateway=0")[1]["enig_badge"]["theme_enabled"])

                st_t1, t1 = _req("/badge/theme", method="POST", body={"enabled": True})
                self.assertEqual(st_t1, 200)
                self.assertTrue(t1["badge"]["theme_enabled"])

                # Node.js runtime invocation of getEnigBadge / forgeEnigBadge / setEnigTheme
                node = shutil.which("node")
                if node:
                    ext_js_path = json.dumps(str((EXT_DIR / "src" / "index.js").resolve()))
                    node_code = f"""
const assert = require('assert');
globalThis.eda = {{
  sys_MessageBus: {{ rpcService: () => {{}}, publish: () => {{}} }},
  sys_Message: {{ showToastMessage: () => {{}} }},
}};
const ext = require({ext_js_path});
(async () => {{
  const g = await ext.getEnigBadge({{ bridgeUrl: {json.dumps(br_url)} }});
  assert.strictEqual(g.ok, true);
  assert.strictEqual(g.badge.badge_no, 7);
  const f = await ext.forgeEnigBadge({{ bridgeUrl: {json.dumps(br_url)}, githubUsername: 'alice' }});
  assert.strictEqual(f.ok, true);
  assert.strictEqual(f.already_sealed, true);
  const t = await ext.setEnigTheme({{ bridgeUrl: {json.dumps(br_url)}, enabled: false }});
  assert.strictEqual(t.ok, true);
  assert.strictEqual(t.badge.theme_enabled, false);
  const t2 = await ext.setEnigTheme({{ bridgeUrl: {json.dumps(br_url)}, enabled: true }});
  assert.strictEqual(t2.badge.theme_enabled, true);
  console.log(JSON.stringify({{ ok: true }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
                    proc = subprocess.run([node, "-e", node_code], capture_output=True, check=False)
                    if proc.returncode != 0:
                        raise AssertionError(
                            f"Node ENIG RPC test failed:\n"
                            f"STDOUT: {proc.stdout.decode('utf-8', errors='replace')}\n"
                            f"STDERR: {proc.stderr.decode('utf-8', errors='replace')}"
                        )
                    self.assertTrue(json.loads(proc.stdout.decode("utf-8"))["ok"])
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=2.0)

            # 6. report.html ENIG gold badge & theme integration (active vs absent)
            synth_truth = {
                "meta": {"project_id": "enig_test", "layer_count": 2},
                "board_outline_mm": [[0.0, 0.0], [20.0, 0.0], [20.0, 20.0], [0.0, 20.0]],
                "cutouts": [],
                "pads": [],
                "vias": [],
            }
            synth_fab = {
                "alignment": {
                    "passed": True,
                    "dx_mm": 0.0,
                    "dy_mm": 0.0,
                    "rotation_deg": 0.0,
                    "scale_factor": 1.0,
                    "max_residual_mm": 0.0,
                }
            }
            synth_vf = {
                "schema_version": "1.0",
                "tool_version": "0.1.0",
                "truth_mode": "direct",
                "variant": "default",
                "layer_count": 2,
                "coverage": ["outline_layers"],
                "limitations": ["test"],
                "summary": {
                    "status": "pass",
                    "counts_by_severity": {"fatal": 0, "error": 0, "warn": 0},
                    "runtime_ms": 1.0,
                    "peak_memory_mb": 10.0,
                    "threshold_used": {
                        "pad_mask_mm": 0.05,
                        "stencil_mm": 0.05,
                        "drill_mm": 0.05,
                        "cpl_mm": 0.1,
                        "cpl_deg": 5.0,
                    },
                    "degraded_checks": [],
                },
                "findings": [],
            }

            absent_path = base / "nonexistent_badge.json"
            with mock.patch.dict(os.environ, {"FABVERIFY_BADGE_PATH": str(absent_path)}, clear=False):
                out_plain = base / "plain.html"
                write_interactive_html_report(out_plain, synth_truth, synth_fab, synth_vf, overlay_format="none")
                plain_html = out_plain.read_text(encoding="utf-8")
                self.assertNotIn('class="theme-enig"', plain_html)
                self.assertNotIn("ENIG NO.0007", plain_html)
                self.assertIn('id="enig-header-pill" class="pill pill-enig hidden"', plain_html)

            with mock.patch.dict(os.environ, {"FABVERIFY_BADGE_PATH": str(http_badge)}, clear=False):
                out_enig = base / "enig.html"
                write_interactive_html_report(out_enig, synth_truth, synth_fab, synth_vf, overlay_format="none")
                enig_html = out_enig.read_text(encoding="utf-8")
                self.assertIn('<body class="theme-enig">', enig_html)
                self.assertIn("ENIG NO.0007 · @Alice", enig_html)

        # 7. Dashboard & iframe ENIG elements, zero innerHTML, valid JS syntax
        dash_html = _render_bridge_status_html().decode("utf-8")
        self.assertIn("theme-enig", dash_html)
        self.assertIn("btn-enig-forge", dash_html)
        dash_js = _extract_last_inline_script(dash_html)
        self.assertNotIn("innerHTML", dash_js)
        _check_js_syntax(dash_js)

        iframe_html = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
        self.assertIn("v0.7.0", iframe_html)
        self.assertIn("btn-enig-badge", iframe_html)
        self.assertIn("enig-modal", iframe_html)
        self.assertIn("btn-export-badge-png", iframe_html)
        self.assertIn("theme-enig", iframe_html)
        iframe_js = _extract_last_inline_script(iframe_html)
        self.assertNotIn("innerHTML", iframe_js)
        _check_js_syntax(iframe_js)

    def test_v032_bugfixes_and_package_b_features(self) -> None:
        from concurrent.futures import ThreadPoolExecutor
        from unittest import mock

        from jlc_fab_verify import __version__, enig_badge
        from jlc_fab_verify.eda_bridge import (
            _assemble_live_truth_project,
            _extract_board_summary,
            _render_bridge_status_html,
            _update_bridge_report,
        )

        # 1. checks_matrix maps net_open/net_short -> connectivity and alignment -> outline_layers
        synth_payload = {
            "layer_count": 4,
            "variant": "default",
            "findings": [
                {"finding_id": "F-0001", "check_type": "net_open", "severity": "fatal"},
                {"finding_id": "F-0002", "check_type": "net_short", "severity": "fatal"},
                {"finding_id": "F-0003", "check_type": "alignment", "severity": "warn"},
            ],
            "degraded_checks": [],
        }
        summary = _extract_board_summary(None, synth_payload)
        by_key = {item["key"]: item for item in summary["checks_matrix"]}
        self.assertEqual(by_key["connectivity"]["status"], "fail")
        self.assertEqual(by_key["connectivity"]["count"], 2)
        self.assertEqual(by_key["outline_layers"]["status"], "warn")
        self.assertEqual(by_key["outline_layers"]["count"], 1)
        self.assertEqual(by_key["drill"]["status"], "pass")

        # 2. board_summary JLC pre-order readiness metrics (missing_lcsc, min_drill_mm, min_annular_ring_mm)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dt_file = base / "design_truth.json"
            dt_file.write_text(
                json.dumps(
                    {
                        "meta": {"layer_count": 2},
                        "board_outline_mm": [[0, 0], [50, 0], [50, 50], [0, 50]],
                        "cutouts": [],
                        "components": [
                            {"designator": "R1", "bom_status": "in_bom", "side": "top", "lcsc_code": "C12345", "footprint_norm": "R0603"},
                            {"designator": "U1", "bom_status": "in_bom", "side": "top", "lcsc_code": None, "footprint_norm": "SOIC-8"},
                            {"designator": "C1", "bom_status": "in_bom", "side": "bottom", "lcsc_code": "", "footprint_norm": "C0603"},
                        ],
                        "pads": [
                            {"hole_diameter_mm": 0.8, "is_plated": True, "width_mm": 1.6, "height_mm": 1.6, "slot_length_mm": 0.0},
                        ],
                        "vias": [
                            {"hole_diameter_mm": 0.15, "outer_diameter_mm": 0.35, "is_plated": True},
                        ],
                        "nets": ["GND", "VCC"],
                    }
                ),
                encoding="utf-8",
            )
            s_pre = _extract_board_summary(base, {"layer_count": 2, "variant": "default", "findings": []})
            self.assertEqual(s_pre["components"]["missing_lcsc_count"], 2)
            self.assertEqual(s_pre["components"]["missing_lcsc_designators"], ["U1", "C1"])
            self.assertAlmostEqual(s_pre["pads_and_drills"]["min_drill_mm"], 0.15, places=3)
            self.assertAlmostEqual(s_pre["pads_and_drills"]["min_annular_ring_mm"], 0.1, places=3)
            self.assertTrue(s_pre["pads_and_drills"]["drill_below_jlc_std"])

            # 3. _assemble_live_truth_project with .evar and no .epcb2 in zip does not self-overwrite
            zip_buf = io.BytesIO()
            with zipfile.ZipFile(zip_buf, "w") as zf:
                zf.writestr("variant/lite.evar", '{"docType":"VARIANT"}\n')
            live_root = base / "live_root"
            live_root.mkdir()
            epcb2_text = (
                '{"type":"DOCHEAD","id":"1"}||{"docType":"PCB","uuid":"pcb1"}|\n'
                '{"type":"LAYER","id":"1"}||{"id":1,"type":"TOP","name":"TopLayer"}|\n'
            )
            assembled_path, live_diag = _assemble_live_truth_project(
                live_root,
                epcb2_source=epcb2_text,
                footprint_sources=[],
                project_zip_bytes=zip_buf.getvalue(),
            )
            self.assertTrue(live_diag.get("has_evar_files"))
            self.assertTrue(assembled_path.is_dir())
            self.assertTrue(any(assembled_path.rglob("*.evar")))

            # 4. enig_badge: URL normalization, dynamic __version__ UA, forged_at in health summary, thread safety
            self.assertEqual(enig_badge.normalize_github_username("https://github.com/Alice/"), "Alice")
            self.assertEqual(enig_badge.normalize_github_username("github.com/Bob-99"), "Bob-99")
            with self.assertRaises(ValueError):
                enig_badge.normalize_github_username("https://github.com/owner/repo")

            seen_uas: list[str] = []

            class _FakeResp:
                def __init__(self, payload: object) -> None:
                    self._raw = json.dumps(payload).encode("utf-8")

                def read(self) -> bytes:
                    return self._raw

                def __enter__(self) -> "_FakeResp":
                    return self

                def __exit__(self, *args: object) -> None:
                    return None

            def _fake_open(req: urllib.request.Request, timeout: float = 8.0) -> _FakeResp:
                seen_uas.append(str(req.get_header("User-agent") or req.get_header("User-Agent") or ""))
                if "/users/" in req.full_url:
                    return _FakeResp([{"repo": {"full_name": enig_badge.GITHUB_REPO}, "starred_at": "2026-12-27T01:00:00Z"}])
                return _FakeResp({"stargazers_count": 12})

            rank, login, _sat = enig_badge.lookup_github_stargazer("Alice", opener=_fake_open)
            self.assertEqual((rank, login), (12, "Alice"))
            self.assertTrue(all(f"FabVerify-Bridge/{__version__}" == ua for ua in seen_uas))

            race_badge = base / "race_badge.json"
            with ThreadPoolExecutor(max_workers=4) as ex:
                futs = [
                    ex.submit(
                        enig_badge.forge_badge,
                        f"user{i}",
                        badge_path=race_badge,
                        lookup_fn=lambda u: (7, u, "2026-12-27T01:00:00Z"),
                    )
                    for i in range(4)
                ]
                ok_count = 0
                sealed_count = 0
                for fut in futs:
                    try:
                        st_res, _already = fut.result()
                        if st_res["forged"]:
                            ok_count += 1
                    except enig_badge.BadgeAlreadySealedError:
                        sealed_count += 1
            self.assertEqual(ok_count, 1)
            self.assertEqual(sealed_count, 3)
            hs = enig_badge.badge_health_summary(race_badge)
            self.assertTrue(hs["sealed"])
            self.assertTrue(bool(hs["forged_at"]))

        # 5. Closed-loop run_diff + HTTP 400 validation + /health report_html_available + /report.html?v=
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            rep1_dir = base / "rep1"
            rep1_dir.mkdir()
            (rep1_dir / "report.html").write_text("<html><body>v1</body></html>", encoding="utf-8")
            rep2_dir = base / "rep2"
            rep2_dir.mkdir()
            (rep2_dir / "report.html").write_text("<html><body>v2</body></html>", encoding="utf-8")

            srv = create_bridge_server(host="127.0.0.1", port=0, report_path=None)
            port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            try:
                base_agent = {
                    "report_type": "jlc_fab_verify_agent_report",
                    "project_id": "board-x",
                    "verdict": "FAIL",
                    "counts": {"fatal": 1, "error": 0, "warn": 0},
                    "root_cause_groups": [
                        {
                            "group_id": "G1",
                            "root_cause_code": "COPPER_NET_OPEN",
                            "check_type": "net_open",
                            "severity": "fatal",
                            "count": 1,
                            "layers": ["top"],
                            "designators": [],
                            "net_names": ["GND"],
                            "affected_locations_mm": [
                                {"finding_id": "F-0001", "layer": "top", "designators": [], "net_names": ["GND"], "x": 1.0, "y": 2.0, "actual": "open"}
                            ],
                            "truncated_count": 0,
                        }
                    ],
                }
                pass_agent = {
                    "report_type": "jlc_fab_verify_agent_report",
                    "project_id": "board-x",
                    "verdict": "PASS",
                    "counts": {"fatal": 0, "error": 0, "warn": 0},
                    "root_cause_groups": [],
                }
                _update_bridge_report(
                    srv.bridge_state,
                    payload={"status": "fail", "layer_count": 2, "variant": "default", "findings": [{"finding_id": "F-0001", "check_type": "net_open", "severity": "fatal"}]},
                    agent_report=base_agent,
                    report_dir=rep1_dir,
                    source_mode="verify",
                )
                e2 = _update_bridge_report(
                    srv.bridge_state,
                    payload={"status": "pass", "layer_count": 2, "variant": "default", "findings": []},
                    agent_report=pass_agent,
                    report_dir=rep2_dir,
                    source_mode="verify",
                )
                rd = e2.get("run_diff")
                self.assertIsInstance(rd, dict)
                self.assertTrue(rd["same_project"])
                self.assertEqual(rd["closed_loop_status"], "RESOLVED")
                self.assertEqual(rd["resolved_count"], 1)
                self.assertEqual(rd["remaining_count"], 0)
                self.assertEqual(rd["new_regression_count"], 0)

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health?probe_gateway=0", timeout=2.0) as resp:
                    h = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(h["report_html_available"])
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/report.html?v=1", timeout=2.0) as resp:
                    self.assertIn("v1", resp.read().decode("utf-8"))
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/report.html?v=2", timeout=2.0) as resp:
                    self.assertIn("v2", resp.read().decode("utf-8"))

                # Invalid ack_timeout & malformed finding return 400 (not 500)
                req_bad_clear = urllib.request.Request(
                    f"http://127.0.0.1:{port}/clear",
                    data=json.dumps({"ack_timeout": "not-a-number"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as cm_clr:
                    urllib.request.urlopen(req_bad_clear, timeout=2.0)
                self.assertEqual(cm_clr.exception.code, 400)

                req_bad_loc = urllib.request.Request(
                    f"http://127.0.0.1:{port}/locate",
                    data=json.dumps({"finding": {"finding_id": "F-BAD", "location_mm": {"x": "bad", "y": 0}}, "dry_run": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as cm_loc:
                    urllib.request.urlopen(req_bad_loc, timeout=2.0)
                self.assertEqual(cm_loc.exception.code, 400)
            finally:
                srv.shutdown()
                srv.server_close()
                th.join(timeout=2.0)

            # 6. Board-B report.html exposes 4L inner1/inner2 panes, bilingual toggle & live ENIG sync
            out_b = base / "out_b_v032"
            code_b, _, _ = run_verification(
                project_path=BOARD_B_DIR / "project",
                truth_path=None,
                package_path=BOARD_B_DIR / "fab_clean.zip",
                out_dir=out_b,
                report_format="html",
                overlay_format="both",
            )
            self.assertEqual(code_b, EXIT_PASS)
            html_b = (out_b / "report.html").read_text(encoding="utf-8")
            self.assertLess((out_b / "report.html").stat().st_size, 5 * 1024 * 1024)
            self.assertIn('id="pcb-svg-inner1"', html_b)
            self.assertIn('id="pcb-svg-inner2"', html_b)
            self.assertIn('id="btn-lang-toggle"', html_b)
            self.assertIn('id="enig-header-pill"', html_b)
            self.assertIn("syncLiveEnigBadge", html_b)
            rep_js = _extract_last_inline_script(html_b)
            self.assertNotIn("innerHTML", rep_js)
            _check_js_syntax(rep_js)

        # 7. Dashboard & iframe v0.3.2 polish assertions
        dash_html = _render_bridge_status_html().decode("utf-8")
        self.assertIn("report_html_available", dash_html)
        self.assertIn("反馈问题 / GitHub Issues", dash_html)
        self.assertNotIn("innerHTML", _extract_last_inline_script(dash_html))

        iframe_html = (EXT_DIR / "iframe" / "index.html").read_text(encoding="utf-8")
        for tok in (
            "version-mismatch-banner",
            "signoff-diff",
            "btn-copy-diag-feedback",
            "findingMatchesCheckKey",
            "missing_lcsc_count",
            "min_drill_mm",
            "反馈问题 / GitHub Issues",
        ):
            self.assertIn(tok, iframe_html)
        self.assertNotIn('"2026-12-23"', iframe_html)

        # 8. Node.js check: offline top-menu click auto-opens onboarding panel & 409 preserves err.badge
        node = shutil.which("node")
        if node:
            ext_js_path = json.dumps(str((EXT_DIR / "src" / "index.js").resolve()))
            node_script = f"""
const assert = require('assert');
let panelOpened = 0;
globalThis.eda = {{
  sys_Message: {{ showToastMessage: () => {{}} }},
  sys_MessageBus: {{ rpcService: () => {{}}, publish: () => {{}}, subscribe: () => {{}} }},
  sys_IFrame: {{ openIFrame: async () => {{ panelOpened += 1; return true; }} }},
  sys_ClientUrl: {{
    request: async (url) => {{
      if (url.includes('/badge/forge')) {{
        return {{
          ok: false,
          status: 409,
          text: async () => JSON.stringify({{
            ok: false,
            code: 'ALREADY_SEALED',
            error: 'sealed',
            badge: {{ forged: true, badge_no: 1, github_username: 'xuxiaojiu0701-collab' }},
          }}),
        }};
      }}
      throw new Error('ECONNREFUSED 127.0.0.1:49635');
    }},
  }},
}};
const ext = require({ext_js_path});
(async () => {{
  const res = await ext.verifyCurrentPcbLive();
  assert.strictEqual(res.ok, false);
  assert.strictEqual(panelOpened, 1, 'Expected offline top-menu click to auto-open onboarding panel');
  let caught = null;
  try {{
    await ext.forgeEnigBadge({{ githubUsername: 'other' }});
  }} catch (err) {{
    caught = err;
  }}
  assert.ok(caught && caught.badge && caught.badge.badge_no === 1, 'Expected 409 ALREADY_SEALED to preserve err.badge');
  console.log(JSON.stringify({{ ok: true, panelOpened }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
            proc = subprocess.run([node, "-e", node_script], capture_output=True, check=True)
            self.assertTrue(json.loads(proc.stdout.decode("utf-8"))["ok"])


if __name__ == "__main__":
    unittest.main()
