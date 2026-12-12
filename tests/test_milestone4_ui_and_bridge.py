"""Milestone 4 tests: Interactive report.html workbench, EasyEDA Pro .eext extension, and loopback bridge."""

from __future__ import annotations

import base64
import contextlib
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

                # Allowed Origin: null -> echoed
                req_null = urllib.request.Request(
                    f"http://127.0.0.1:{br_port}/report/findings",
                    headers={"Origin": "null"},
                    method="GET",
                )
                with urllib.request.urlopen(req_null, timeout=2.0) as resp:
                    self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "null")
                    rep_json = json.loads(resp.read().decode("utf-8"))
                self.assertGreaterEqual(len(rep_json["findings"]), 2)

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
                self.assertEqual(names, {"extension.json", "dist/index.js", "iframe/index.html", "images/logo.png"})
                manifest = json.loads(zf.read("extension.json").decode("utf-8"))
                self.assertEqual(manifest["name"], "jlc-fab-verify-inspector")
                png_bytes = zf.read("images/logo.png")
                self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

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

  const rep1 = await ext.loadFindingsFile(false);
  assert.strictEqual(rep1.source_type, 'verify_findings');
  assert.ok(rep1.findings.length >= 2);
  const locRes = await busServices['jlc_fab_verify.locate'](rep1.findings[0]);
  assert.strictEqual(locRes.readOnly, true);
  assert.strictEqual(locRes.markerCreated, true);
  assert.strictEqual(locRes.zoomed, true);

  currentFilePath = {ag_path};
  const rep2 = await ext.loadFindingsFile(false);
  assert.strictEqual(rep2.source_type, 'agent_report');
  assert.ok(rep2.findings.length >= 2);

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
  assert.strictEqual(mutated, false);
  console.log(JSON.stringify({{ ok: true, polledSeq: polled.seq, findings: repExt.findings.length }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
                proc = subprocess.run([node, "-e", node_script], capture_output=True, check=True)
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

        # 4. Node.js .eext non-string callback guard + rapid stop/start epoch cancellation + committed .eext parity
        node = shutil.which("node")
        if node:
            ext_js_path = json.dumps(str((EXT_DIR / "src" / "index.js").resolve()))
            node_test = f"""
const assert = require('assert');
let abortedCount = 0;
globalThis.AbortController = class {{
  constructor() {{ this.signal = {{ aborted: false }}; }}
  abort() {{ this.signal.aborted = true; abortedCount += 1; }}
}};
globalThis.fetch = async (_url, opts) => new Promise((_resolve, reject) => {{
  setTimeout(() => reject(new Error(opts && opts.signal && opts.signal.aborted ? 'aborted' : 'timeout')), 200);
}});
globalThis.eda = {{
  sys_MessageBus: {{ rpcService: () => {{}}, publish: () => {{}} }},
  sys_Message: {{ showToastMessage: () => {{}} }},
}};
const ext = require({ext_js_path});
(async () => {{
  const st1 = await ext.toggleBridgeLink({{ clickEvent: true }});
  assert.strictEqual(st1.running, true);
  assert.strictEqual(st1.bridgeUrl, 'http://127.0.0.1:49635');
  const st2 = await ext.toggleBridgeLink({{ clickEvent: true }});
  assert.strictEqual(st2.running, false);
  assert.ok(abortedCount >= 1);
  console.log(JSON.stringify({{ ok: true, abortedCount }}));
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
            proc = subprocess.run([node, "-e", node_test], capture_output=True, check=True)
            self.assertTrue(json.loads(proc.stdout.decode("utf-8"))["ok"])

        with tempfile.TemporaryDirectory() as tmp:
            fresh_eext = Path(tmp) / "fresh.eext"
            build_eext_package(EXT_DIR, fresh_eext)
            committed_eext = EXT_DIR / "jlc-fab-verify-inspector.eext"
            self.assertEqual(committed_eext.read_bytes(), fresh_eext.read_bytes())


if __name__ == "__main__":
    unittest.main()
