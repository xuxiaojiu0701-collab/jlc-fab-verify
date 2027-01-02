"""v0.6.0 tests: Streamable HTTP /mcp, AI remote control, zero-FP checks, drift guard, doctor & guardrails."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from jlc_fab_verify.agent_report import classify_finding_root_cause, compare_agent_reports
from jlc_fab_verify.checks import check_bom_cpl, check_connectivity
from jlc_fab_verify.cli import main as cli_main
from jlc_fab_verify.cli import run_doctor
from jlc_fab_verify.cost_optimizer import analyze_order_cost_tips
from jlc_fab_verify.eda_bridge import (
    _extract_board_summary,
    _render_bridge_status_html,
    create_bridge_server,
)
from jlc_fab_verify.explain_zh import explain_finding_zh
from jlc_fab_verify.fab_parser import BomRow, ParsedFabPackage
from jlc_fab_verify.mcp_server import TOOLS_SPEC

ROOT_DIR = Path(__file__).resolve().parents[1]
BOARD_B_DIR = ROOT_DIR / "examples" / "board_b_4layer"
EXT_DIR = ROOT_DIR / "extensions" / "easyeda-pro"


def _http_raw(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    hdrs = dict(headers or {})
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return int(err.code), {k.lower(): v for k, v in err.headers.items()}, err.read()


def _mcp_post(base_url: str, payload: Any, *, origin: str | None = None) -> tuple[int, dict[str, str], Any]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if origin is not None:
        headers["Origin"] = origin
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    st, rh, data = _http_raw(f"{base_url}/mcp", method="POST", body=raw, headers=headers, timeout=10.0)
    parsed = json.loads(data.decode("utf-8")) if data.strip() else None
    return st, rh, parsed


class TestV060AiRemoteAndChecks(unittest.TestCase):
    def test_mcp_streamable_http_protocol_and_security(self) -> None:
        srv = create_bridge_server(host="127.0.0.1", port=0, report_path=None)
        port = srv.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            # 1. GET /mcp -> 405 Method Not Allowed
            st_get, hdr_get, _ = _http_raw(f"{base_url}/mcp", method="GET")
            self.assertEqual(st_get, 405)
            self.assertIn("POST", hdr_get.get("allow", ""))

            # 2. Evil Origin CSRF blocked with 403
            st_evil, _, _ = _mcp_post(
                base_url,
                {"jsonrpc": "2.0", "id": 1, "method": "ping"},
                origin="https://evil.example.com",
            )
            self.assertEqual(st_evil, 403)

            # 3. initialize
            st_init, hdr_init, init_body = _mcp_post(
                base_url,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26", "capabilities": {}},
                },
            )
            self.assertEqual(st_init, 200)
            self.assertEqual(hdr_init.get("mcp-protocol-version"), "2025-03-26")
            self.assertEqual(init_body["result"]["serverInfo"]["name"], "jlc-fab-verify")

            # 4. notifications/initialized -> 202 Accepted, empty body
            st_notif, _, notif_body = _mcp_post(
                base_url,
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            self.assertEqual(st_notif, 202)
            self.assertIsNone(notif_body)

            # 5. tools/list returns all 9 tools
            st_tools, _, tools_body = _mcp_post(
                base_url,
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            self.assertEqual(st_tools, 200)
            names = {t["name"] for t in tools_body["result"]["tools"]}
            self.assertEqual(len(names), 9)
            self.assertIn("verify_open_pcb_in_easyeda", names)
            self.assertIn("control_easyeda_view", names)

            # 6. tools/call control_easyeda_view(status) routes to this exact bridge instance
            st_stat, _, stat_body = _mcp_post(
                base_url,
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "control_easyeda_view", "arguments": {"action": "status"}},
                },
            )
            self.assertEqual(st_stat, 200)
            sc = stat_body["result"]["structuredContent"]
            self.assertTrue(sc["ok"])
            self.assertEqual(sc["mcp_url"], f"{base_url}/mcp")
            self.assertFalse(sc["extension_connected"])

            # 7. JSON-RPC batch support
            st_batch, _, batch_body = _mcp_post(
                base_url,
                [
                    {"jsonrpc": "2.0", "id": 10, "method": "ping"},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 11, "method": "ping"},
                ],
            )
            self.assertEqual(st_batch, 200)
            self.assertEqual(len(batch_body), 2)
            self.assertEqual([r["id"] for r in batch_body], [10, 11])

            # 8. Invalid JSON -> 400 -32700
            st_bad, _, raw_bad = _http_raw(
                f"{base_url}/mcp",
                method="POST",
                body=b"{not-json",
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_bad, 400)
            self.assertEqual(json.loads(raw_bad.decode("utf-8"))["error"]["code"], -32700)

            # 9. /health exposes mcp_url
            st_h, _, raw_h = _http_raw(f"{base_url}/health?probe_gateway=0", method="GET")
            self.assertEqual(st_h, 200)
            self.assertEqual(json.loads(raw_h.decode("utf-8")).get("mcp_url"), f"{base_url}/mcp")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_remote_verify_and_control_roundtrip_with_simulated_extension(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rep_dir = Path(tmp) / "rep"
            rep_dir.mkdir()
            (rep_dir / "report.html").write_text("<html><body>ok</body></html>", encoding="utf-8")
            vf = {
                "schema_version": "1.0",
                "tool_version": "0.6.0",
                "truth_mode": "direct",
                "variant": "default",
                "layer_count": 4,
                "coverage": ["outline_layers"],
                "limitations": [],
                "summary": {
                    "status": "pass",
                    "counts_by_severity": {"fatal": 0, "error": 0, "warn": 0},
                    "runtime_ms": 12.0,
                    "peak_memory_mb": 42.0,
                    "raster_coarse_um_per_px": 20.0,
                    "raster_fine_um_per_px": 5.0,
                    "threshold_used": {
                        "pad_mask_mm": 0.05,
                        "stencil_mm": 0.05,
                        "drill_mm": 0.05,
                        "cpl_mm": 0.25,
                        "cpl_deg": 5.0,
                    },
                    "degraded_checks": [],
                },
                "findings": [],
            }
            (rep_dir / "verify_findings.json").write_text(json.dumps(vf), encoding="utf-8")

            srv = create_bridge_server(host="127.0.0.1", port=0, report_path=rep_dir)
            port = srv.server_address[1]
            base_url = f"http://127.0.0.1:{port}"
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()

            seen_events: list[dict[str, Any]] = []
            stop_ext = threading.Event()
            ext_ready = threading.Event()

            def _fake_ext_loop() -> None:
                seq = 0
                while not stop_ext.is_set():
                    try:
                        st, _, raw = _http_raw(
                            f"{base_url}/events?since={seq}&wait=1&client=eext",
                            method="GET",
                            timeout=3.0,
                        )
                        ext_ready.set()
                        if st != 200:
                            continue
                        data = json.loads(raw.decode("utf-8"))
                        for ev in data.get("events") or []:
                            ev_seq = int(ev["seq"])
                            seq = max(seq, ev_seq)
                            seen_events.append(ev)
                            ack_res = {"ok": True, "echo_type": ev["type"]}
                            if ev["type"] == "verify_live":
                                ack_res.update({"status": "pass", "finding_count": 0})
                            _http_raw(
                                f"{base_url}/events/ack",
                                method="POST",
                                body=json.dumps({"seq": ev_seq, "result": ack_res}).encode("utf-8"),
                                headers={"Content-Type": "application/json", "X-JLC-Fab-Verify": "1"},
                            )
                    except OSError:
                        time.sleep(0.05)

            ext_th = threading.Thread(target=_fake_ext_loop, daemon=True)
            ext_th.start()
            try:
                self.assertTrue(ext_ready.wait(timeout=3.0))

                # 1. verify_open_pcb_in_easyeda over POST /mcp
                st_v, _, body_v = _mcp_post(
                    base_url,
                    {
                        "jsonrpc": "2.0",
                        "id": 21,
                        "method": "tools/call",
                        "params": {
                            "name": "verify_open_pcb_in_easyeda",
                            "arguments": {"variant": "default", "timeout_sec": 8},
                        },
                    },
                )
                self.assertEqual(st_v, 200)
                sc_v = body_v["result"]["structuredContent"]
                self.assertTrue(sc_v["ok"])
                self.assertEqual(sc_v["verdict"], "PASS")
                self.assertTrue(sc_v["report_html_available"])
                self.assertIn("tab=ibom", sc_v["ibom_url"])

                # 2. control_easyeda_view(highlight)
                st_hl, _, body_hl = _mcp_post(
                    base_url,
                    {
                        "jsonrpc": "2.0",
                        "id": 22,
                        "method": "tools/call",
                        "params": {
                            "name": "control_easyeda_view",
                            "arguments": {
                                "action": "highlight",
                                "designators": ["U1", "R3"],
                                "net_names": ["GND"],
                                "label": "检查电源滤波",
                            },
                        },
                    },
                )
                self.assertEqual(st_hl, 200)
                sc_hl = body_hl["result"]["structuredContent"]
                self.assertTrue(sc_hl["ok"])
                self.assertTrue(sc_hl["bridge_dispatched"])
                self.assertEqual(sc_hl["extension_ack"]["echo_type"], "highlight")

                # 3. control_easyeda_view(open_panel)
                st_op, _, body_op = _mcp_post(
                    base_url,
                    {
                        "jsonrpc": "2.0",
                        "id": 23,
                        "method": "tools/call",
                        "params": {
                            "name": "control_easyeda_view",
                            "arguments": {"action": "open_panel"},
                        },
                    },
                )
                self.assertEqual(st_op, 200)
                self.assertEqual(body_op["result"]["structuredContent"]["extension_ack"]["echo_type"], "open_panel")

                # 4. control_easyeda_view(open_report, view="ibom", dry_run=True)
                st_ib, _, body_ib = _mcp_post(
                    base_url,
                    {
                        "jsonrpc": "2.0",
                        "id": 24,
                        "method": "tools/call",
                        "params": {
                            "name": "control_easyeda_view",
                            "arguments": {"action": "open_report", "view": "ibom", "dry_run": True},
                        },
                    },
                )
                self.assertEqual(st_ib, 200)
                sc_ib = body_ib["result"]["structuredContent"]
                self.assertTrue(sc_ib["ok"])
                self.assertEqual(sc_ib["view"], "ibom")
                self.assertIn("tab=ibom", sc_ib["url"])
                self.assertFalse(sc_ib["opened"])

                self.assertEqual([e["type"] for e in seen_events], ["verify_live", "highlight", "open_panel"])
            finally:
                stop_ext.set()
                srv.shutdown()
                srv.server_close()

    def test_extension_autoconnect_and_remote_event_handlers_in_node(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        script = f"""
const ext = require({json.dumps(str(EXT_DIR / 'src' / 'index.js'))});
const calls = {{ select: [], nets: [], markers: [], zoom: [], toasts: [], acks: [], iframes: [] }};
global.eda = {{
  sys_Message: {{ showToastMessage: (m) => calls.toasts.push(m) }},
  sys_MessageBus: {{ rpcService: () => {{}}, publish: () => {{}} }},
  sys_IFrame: {{ openIFrame: async () => {{ calls.iframes.push(1); return true; }} }},
  dmt_EditorControl: {{
    removeIndicatorMarkers: async () => true,
    generateIndicatorMarkers: async (m) => {{ calls.markers.push(m); return true; }},
    zoomToRegion: async (l, r, t, b) => {{ calls.zoom.push([l, r, t, b]); return true; }},
  }},
  pcb_SelectControl: {{
    clearSelected: async () => true,
    doSelectPrimitives: async (ids) => {{ calls.select.push(ids); return true; }},
    doCrossProbeSelect: async () => true,
  }},
  pcb_Net: {{
    unhighlightAllNets: async () => true,
    highlightNet: async (n) => {{ calls.nets.push(n); return true; }},
  }},
  pcb_PrimitiveComponent: {{
    getAll: async () => [
      {{ designator: 'U1', primitiveId: 'p_u1', x: 1000, y: 2000 }},
      {{ designator: 'R3', primitiveId: 'p_r3', x: 1200, y: 2100 }},
    ],
  }},
}};

let healthOnline = false;
global.fetch = async (url, opts) => {{
  const u = String(url);
  if (u.includes('/health')) {{
    if (!healthOnline) throw new Error('ECONNREFUSED');
    return {{ ok: true, status: 200, text: async () => JSON.stringify({{ ok: true, service: 'jlc-verify-bridge', version: '0.6.0' }}) }};
  }}
  if (u.includes('/events/ack')) {{
    calls.acks.push(JSON.parse(opts.body));
    return {{ ok: true, status: 200, text: async () => JSON.stringify({{ ok: true }}) }};
  }}
  if (u.includes('/events?')) {{
    return {{
      ok: true,
      status: 200,
      text: async () => JSON.stringify({{
        ok: true,
        bridge_instance_id: 'inst1',
        seq: 2,
        events: [
          {{ seq: 1, type: 'highlight', payload: {{ designators: ['U1', 'R3'], net_names: ['GND'], has_coords: false, label: 'AI检查' }} }},
          {{ seq: 2, type: 'open_panel', payload: {{}} }},
        ],
      }}),
    }};
  }}
  throw new Error('unexpected url ' + u);
}};

(async () => {{
  // 1. Offline auto-connect must stay completely silent (0 toasts, not running)
  const stOff = await ext.autoConnectBridgeSilently('http://127.0.0.1:49635');
  if (stOff.running || calls.toasts.length !== 0) {{
    throw new Error('Expected silent offline auto-connect: ' + JSON.stringify({{ stOff, toasts: calls.toasts }}));
  }}

  // 2. Poll remote highlight + open_panel events
  const pollRes = await ext.pollBridgeEventsOnce('http://127.0.0.1:49635', 0);
  if (!pollRes.ok || pollRes.handledCount !== 2) {{
    throw new Error('Unexpected pollRes: ' + JSON.stringify(pollRes));
  }}
  if (calls.acks.length !== 2 || calls.select[0].length !== 2 || calls.nets[0] !== 'GND' || calls.zoom.length !== 1 || calls.iframes.length !== 1) {{
    throw new Error('Missing canvas side-effects: ' + JSON.stringify(calls));
  }}

  // 3. Online auto-connect starts bridge loop automatically
  healthOnline = true;
  const stOn = await ext.autoConnectBridgeSilently('http://127.0.0.1:49635');
  if (!stOn.running) {{
    throw new Error('Expected auto-connect to start bridge loop when online');
  }}
  ext.stopBridgeEventLoop();
  console.log('OK');
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
        proc = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("OK", proc.stdout)

    def test_same_lcsc_conflict_zero_false_positive(self) -> None:
        truth = {
            "board_outline_mm": [[0.0, 0.0], [50.0, 0.0], [50.0, 50.0], [0.0, 50.0]],
            "components": [
                {"component_key": "k1", "pcb_primitive_id": "cmp_1", "designator": "C1", "footprint_norm": "C0402", "lcsc_code": "C1525", "side": "top", "x_mm": 10.0, "y_mm": 10.0, "rotation_deg": 0.0, "bom_status": "in_bom"},
                {"component_key": "k2", "pcb_primitive_id": "cmp_2", "designator": "C2", "footprint_norm": "C0402", "lcsc_code": "C1525", "side": "top", "x_mm": 15.0, "y_mm": 10.0, "rotation_deg": 0.0, "bom_status": "in_bom"},
                {"component_key": "k3", "pcb_primitive_id": "cmp_3", "designator": "R1", "footprint_norm": "R0603", "lcsc_code": "C25804", "side": "top", "x_mm": 20.0, "y_mm": 10.0, "rotation_deg": 0.0, "bom_status": "in_bom"},
                {"component_key": "k4", "pcb_primitive_id": "cmp_4", "designator": "R2", "footprint_norm": "R0603", "lcsc_code": "C25804", "side": "top", "x_mm": 25.0, "y_mm": 10.0, "rotation_deg": 0.0, "bom_status": "in_bom"},
            ],
            "pads": [],
        }
        # Clean equivalent notation: 0.1uF == 100nF and 4k7 == 4.7k -> ZERO findings
        clean_bom = [
            BomRow(designator="C1", value="0.1uF", footprint="C0402", lcsc_code="C1525"),
            BomRow(designator="C2", value="100nF", footprint="0402", lcsc_code="C1525"),
            BomRow(designator="R1", value="4k7", footprint="R0603", lcsc_code="C25804"),
            BomRow(designator="R2", value="4.7kΩ", footprint="0603", lcsc_code="C25804"),
        ]
        parsed_clean = ParsedFabPackage(
            package_path="mem",
            package_sha256="0" * 64,
            files={"bom_file": "BOM.csv", "cpl_file": None},
            unit_detected="mm",
            bom_rows=clean_bom,
        )
        res_clean = check_bom_cpl.run_check(
            truth,
            {
                "parsed_fab": parsed_clean,
                "fab_index": {"files": {"bom_file": "BOM.csv", "cpl_file": None}},
                "alignment": {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0, "scale_factor": 1.0},
                "thresholds": {},
            },
        )
        self.assertEqual(res_clean, [])

        # Real conflict: R1=10k and R2=4.7k sharing C25804, plus C1(0402) and C2(0805) sharing C1525
        bad_bom = [
            BomRow(designator="C1", value="100nF", footprint="C0402", lcsc_code="C1525"),
            BomRow(designator="C2", value="100nF", footprint="C0805", lcsc_code="C1525"),
            BomRow(designator="R1", value="10k", footprint="R0603", lcsc_code="C25804"),
            BomRow(designator="R2", value="4.7k", footprint="R0603", lcsc_code="C25804"),
        ]
        parsed_bad = ParsedFabPackage(
            package_path="mem",
            package_sha256="0" * 64,
            files={"bom_file": "BOM.csv", "cpl_file": None},
            unit_detected="mm",
            bom_rows=bad_bom,
        )
        res_bad = check_bom_cpl.run_check(
            truth,
            {
                "parsed_fab": parsed_bad,
                "fab_index": {"files": {"bom_file": "BOM.csv", "cpl_file": None}},
                "alignment": {"dx_mm": 0.0, "dy_mm": 0.0, "rotation_deg": 0.0, "scale_factor": 1.0},
                "thresholds": {},
            },
        )
        self.assertEqual(len(res_bad), 2)
        for item in res_bad:
            rcc = classify_finding_root_cause(item)
            self.assertEqual(rcc, "BOM_SAME_LCSC_CONFLICT")
            zh = explain_finding_zh(item, rcc, "default")
            self.assertIn("同一立创编号", zh["zh_title"])

    def test_multimeter_probe_pair_and_via_in_pad_neutral_tip(self) -> None:
        p_small = {"pad_id": "p1", "designator": "U1", "pad_number": "1", "layer": "top", "width_mm": 0.25, "height_mm": 0.25}
        p_large = {"pad_id": "p2", "designator": "R1", "pad_number": "2", "layer": "top", "width_mm": 1.2, "height_mm": 1.0}
        best = check_connectivity._pick_best_surface_probe_pad([p_small, p_large])
        self.assertEqual(best["pad_id"], "p2")
        self.assertEqual(check_connectivity._format_probe_pad(best), "R1.2[top]")

        zh = explain_finding_zh(
            {
                "check_type": "net_open",
                "severity": "fatal",
                "layer": "top",
                "designators": ["R1"],
                "net_names": ["GND"],
                "actual": "Net GND splits into 2 disconnected components (multimeter probe: R1.2[top] <-> C1.1[top])",
            },
            "COPPER_NET_OPEN",
        )
        self.assertTrue(any("万用表蜂鸣档实测建议" in s and "R1.2[top] <-> C1.1[top]" in s for s in zh["zh_fix_steps"]))

        # Via-in-SMD-pad produces ONLY neutral 'info' tip, never a finding
        truth_vip = {
            "meta": {"layer_count": 4},
            "board_outline_mm": [[0, 0], [40, 0], [40, 40], [0, 40]],
            "components": [],
            "pads": [
                {"pad_id": "p_ep", "designator": "U1", "x_mm": 20.0, "y_mm": 20.0, "width_mm": 4.0, "height_mm": 4.0, "rotation_deg": 0.0, "hole_diameter_mm": 0.0},
            ],
            "vias": [
                {"via_id": "v1", "x_mm": 20.0, "y_mm": 20.0, "hole_diameter_mm": 0.3, "outer_diameter_mm": 0.6, "is_plated": True},
            ],
        }
        tips_res = analyze_order_cost_tips(truth_vip)
        self.assertEqual(tips_res["via_in_smd_pad_count"], 1)
        vip_tips = [t for t in tips_res["tips"] if t["code"] == "VIA_IN_SMD_PAD_ADVISORY"]
        self.assertEqual(len(vip_tips), 1)
        self.assertEqual(vip_tips[0]["severity"], "info")

    def test_compare_agent_reports_anticheat_baseline_drift(self) -> None:
        base_fail = {
            "verdict": "FAIL",
            "board": {"project_id": "proj_a", "variant": "lite", "layer_count": 4},
            "counts": {"fatal": 1, "error": 0, "warn": 0, "total": 1},
            "degraded_checks": [],
            "root_cause_groups": [
                {
                    "root_cause_code": "DNP_VARIANT_LEAK_CPL",
                    "check_type": "bom_cpl",
                    "affected_locations_mm": [
                        {"layer": "top", "designators": ["R1"], "net_names": []},
                    ],
                    "truncated_count": 0,
                }
            ],
        }
        clean_same = {
            "verdict": "PASS",
            "board": {"project_id": "proj_a", "variant": "lite", "layer_count": 4},
            "counts": {"fatal": 0, "error": 0, "warn": 0, "total": 0},
            "degraded_checks": [],
            "root_cause_groups": [],
        }
        ok_diff = compare_agent_reports(base_fail, clean_same)
        self.assertEqual(ok_diff["closed_loop_status"], "RESOLVED")
        self.assertFalse(ok_diff["baseline_drift_detected"])

        # Cheat 1: switch variant lite -> default
        cheat_var = json.loads(json.dumps(clean_same))
        cheat_var["board"]["variant"] = "default"
        d_var = compare_agent_reports(base_fail, cheat_var)
        self.assertEqual(d_var["closed_loop_status"], "BASELINE_DRIFT")
        self.assertTrue(d_var["baseline_drift_detected"])
        self.assertTrue(any("variant changed" in r for r in d_var["baseline_drift_reasons"]))

        # Cheat 2: delete BOM/CPL file so check becomes degraded
        cheat_deg = json.loads(json.dumps(clean_same))
        cheat_deg["degraded_checks"] = [{"check_name": "bom_cpl", "reason": "BOM file missing"}]
        d_deg = compare_agent_reports(base_fail, cheat_deg)
        self.assertEqual(d_deg["closed_loop_status"], "BASELINE_DRIFT")
        self.assertTrue(any("newly degraded" in r for r in d_deg["baseline_drift_reasons"]))

        # Cheat 3: delete a component from design_truth
        t_before = {"components": [{"designator": "R1", "bom_status": "in_bom"}, {"designator": "R2", "bom_status": "in_bom"}]}
        t_after = {"components": [{"designator": "R1", "bom_status": "in_bom"}]}
        d_comp = compare_agent_reports(base_fail, clean_same, before_truth=t_before, after_truth=t_after)
        self.assertEqual(d_comp["closed_loop_status"], "BASELINE_DRIFT")
        self.assertTrue(any("component_count decreased" in r for r in d_comp["baseline_drift_reasons"]))

    def test_explicit_untested_status_and_doctor_cli(self) -> None:
        bs = _extract_board_summary(
            None,
            {
                "layer_count": 4,
                "variant": "default",
                "degraded_checks": [{"check_name": "bom_cpl", "reason": "BOM file missing"}],
                "findings": [],
            },
        )
        bom_item = next(c for c in bs["checks_matrix"] if c["key"] == "bom_cpl")
        self.assertEqual(bom_item["status"], "skipped")
        self.assertEqual(bom_item["status_label_zh"], "未测")
        self.assertIn("BOM file missing", bom_item["skip_reason"])

        diag = run_doctor(timeout=0.05)
        self.assertTrue(diag["ok"])
        self.assertTrue(diag["readOnly"])
        self.assertIn("/mcp", diag["mcp_url"])
        self.assertIn("jlc-fab-verify", diag["mcp_http_config"]["mcpServers"])
        self.assertEqual(cli_main(["doctor", "--json"]), 0)

    def test_guardrail_mcp_tool_schemas_3vendor_compatible(self) -> None:
        """Validate all MCP tool schemas against OpenAI, Anthropic, and Gemini strict rules."""
        name_re = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
        self.assertEqual(len(TOOLS_SPEC), 9)
        seen_names: set[str] = set()
        for tool in TOOLS_SPEC:
            tname = tool["name"]
            self.assertRegex(tname, name_re)
            self.assertNotIn(tname, seen_names)
            seen_names.add(tname)
            self.assertTrue(str(tool.get("description") or "").strip())

            schema = tool["inputSchema"]
            self.assertEqual(schema.get("type"), "object")
            self.assertIs(schema.get("additionalProperties"), False)
            for forbidden in ("oneOf", "anyOf", "allOf"):
                self.assertNotIn(forbidden, schema, f"Top-level {forbidden} unsupported in {tname}")
            props = schema.get("properties")
            self.assertIsInstance(props, dict)
            for req in schema.get("required", []):
                self.assertIn(req, props, f"Required field {req!r} missing from properties of {tname}")
            for pname, pspec in props.items():
                ptype = pspec.get("type")
                self.assertIn(ptype, {"string", "boolean", "number", "integer", "array", "object"})
                self.assertTrue(str(pspec.get("description") or "").strip(), f"Missing description on {tname}.{pname}")
                if ptype == "array":
                    items = pspec.get("items")
                    self.assertIsInstance(items, dict, f"Array {tname}.{pname} must define items")
                    self.assertIn(items.get("type"), {"string", "number", "integer", "boolean", "object"})
                if "enum" in pspec:
                    self.assertEqual(ptype, "string", f"Enum on non-string {tname}.{pname}")

    def test_guardrail_zero_innerhtml_and_no_local_path_leaks(self) -> None:
        # 1. Zero innerHTML in all 6 UI-rendering files
        for rel in (
            "src/jlc_fab_verify/eda_bridge.py",
            "src/jlc_fab_verify/html_report.py",
            "src/jlc_fab_verify/fab_diff.py",
            "extensions/easyeda-pro/iframe/index.html",
            "scripts/build_pages_site.py",
            "scripts/run_demo_showcase.py",
        ):
            txt = (ROOT_DIR / rel).read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", txt, f"Found innerHTML in {rel}")

        dash_html = _render_bridge_status_html().decode("utf-8")
        self.assertIn("btn-copy-mcp", dash_html)
        self.assertIn("/mcp", dash_html)

        # 2. Zero local Windows absolute path leaks in tracked docs & code
        leak_patterns = [
            re.compile(r"file:///+[A-Za-z]:/", re.IGNORECASE),
            re.compile(r"[A-Za-z]:\\" + r"Users\\" + r"Admin", re.IGNORECASE),
            re.compile(r"[A-Za-z]:\\" + r"Gemini\\" + r"EDA1", re.IGNORECASE),
        ]
        tracked = subprocess.run(
            ["git", "ls-files"],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
        if tracked.returncode == 0:
            for rel_file in tracked.stdout.splitlines():
                p = ROOT_DIR / rel_file
                if not p.is_file() or p.suffix.lower() not in {".md", ".py", ".js", ".html", ".json", ".yml", ".yaml", ".txt"}:
                    continue
                if rel_file.replace("\\", "/") == "tests/test_v060_ai_remote_and_checks.py":
                    continue
                content = p.read_text(encoding="utf-8", errors="ignore")
                for pat in leak_patterns:
                    self.assertIsNone(pat.search(content), f"Local path leak {pat.pattern!r} found in {rel_file}")


if __name__ == "__main__":
    unittest.main()
