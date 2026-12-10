"""EasyEDA Pro dual-mode client integration, API Gateway bridge, and .eext packager."""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from . import __version__
from .agent_report import build_remediation_playbook, classify_finding_root_cause

MM_TO_MIL = 1.0 / 0.0254
DEFAULT_GATEWAY_PORTS = tuple(range(49620, 49630))
DEFAULT_BRIDGE_PORT = 49635
DEFAULT_EEXT_UUID = "6a6c63666162766572696679696e7370"
MAX_REQUEST_BODY_BYTES = 2 * 1024 * 1024

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}
_ALLOWED_ORIGIN_RE = re.compile(r"^http://(127\.0\.0\.1|localhost)(:\d{1,5})?$", re.IGNORECASE)
_FIXED_ZIP_TIME = (2026, 12, 10, 0, 0, 0)
_JS_EXPORT_RE = re.compile(
    r"(?:exports\.([A-Za-z_$][A-Za-z0-9_$]*)\s*=|function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(|"
    r"\b([A-Za-z_$][A-Za-z0-9_$]*)\s*:)"
)


def _r3(value: float) -> float:
    val = round(float(value), 3)
    return 0.0 if val == -0.0 else val


def _r4(value: float) -> float:
    val = round(float(value), 4)
    return 0.0 if val == -0.0 else val


def _validate_loopback_url(url: str) -> str:
    """Validate that url uses http scheme on 127.0.0.1 or localhost only."""
    cleaned = str(url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() != "http":
        raise ValueError(f"Only http:// loopback gateway URLs are permitted (got {url!r}).")
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback EasyEDA API Gateway host '{host}'. "
            "Only 127.0.0.1 and localhost are allowed."
        )
    if parsed.port is None:
        raise ValueError(f"Gateway URL must specify an explicit port: {url!r}")
    return cleaned


def _validate_loopback_host(host: str) -> str:
    cleaned = str(host or "").strip().lower()
    if cleaned not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing to bind companion bridge on non-loopback host '{host}'. "
            "Only 127.0.0.1 and localhost are allowed."
        )
    return cleaned


def _allowed_cors_origin(origin: str | None) -> str | None:
    if not origin:
        return None
    if origin == "null":
        return "null"
    if _ALLOWED_ORIGIN_RE.match(origin):
        return origin
    return None


def finding_to_mil_geometry(
    finding: dict[str, Any],
    *,
    min_pad_mil: float = 80.0,
) -> dict[str, Any]:
    """Convert a finding's mm center/bbox into EasyEDA Pro mil canvas geometry."""
    loc = finding.get("location_mm")
    if isinstance(loc, dict):
        x_mm = float(loc.get("x", 0.0))
        y_mm = float(loc.get("y", 0.0))
        raw_bbox = loc.get("bbox_mm")
    else:
        x_mm = float(finding.get("x", 0.0))
        y_mm = float(finding.get("y", 0.0))
        raw_bbox = finding.get("bbox_mm")

    if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
        x0_mm, y0_mm, x1_mm, y1_mm = [float(v) for v in raw_bbox]
    else:
        x0_mm, y0_mm, x1_mm, y1_mm = x_mm - 0.5, y_mm - 0.5, x_mm + 0.5, y_mm + 0.5

    if x1_mm < x0_mm:
        x0_mm, x1_mm = x1_mm, x0_mm
    if y1_mm < y0_mm:
        y0_mm, y1_mm = y1_mm, y0_mm

    x_mil = _r3(x_mm * MM_TO_MIL)
    y_mil = _r3(y_mm * MM_TO_MIL)
    left_mil = _r3(x0_mm * MM_TO_MIL)
    bottom_mil = _r3(y0_mm * MM_TO_MIL)
    right_mil = _r3(x1_mm * MM_TO_MIL)
    top_mil = _r3(y1_mm * MM_TO_MIL)

    width_mil = max(right_mil - left_mil, 10.0)
    height_mil = max(top_mil - bottom_mil, 10.0)
    pad_x = max(float(min_pad_mil), width_mil * 0.6)
    pad_y = max(float(min_pad_mil), height_mil * 0.6)

    return {
        "x_mm": _r4(x_mm),
        "y_mm": _r4(y_mm),
        "bbox_mm": [_r4(x0_mm), _r4(y0_mm), _r4(x1_mm), _r4(y1_mm)],
        "x_mil": x_mil,
        "y_mil": y_mil,
        "bbox_mil": [left_mil, bottom_mil, right_mil, top_mil],
        "zoom_region_mil": {
            "left": _r3(left_mil - pad_x),
            "right": _r3(right_mil + pad_x),
            "top": _r3(top_mil + pad_y),
            "bottom": _r3(bottom_mil - pad_y),
        },
    }


def extract_raw_primitive_ids(pcb_primitive_ids: list[str] | None) -> list[str]:
    """Normalize internal IDs (cmp_<cid>, pad_<cid>_<fp>) while preserving originals."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in pcb_primitive_ids or []:
        tok = str(raw or "").strip()
        if not tok:
            continue
        candidates: list[str] = []
        if tok.startswith("cmp_") and len(tok) > 4:
            candidates.append(tok[4:])
        elif tok.startswith("pad_"):
            parts = tok.split("_")
            if len(parts) >= 3 and parts[1]:
                candidates.append(parts[1])
        candidates.append(tok)
        for cand in candidates:
            if cand not in seen:
                seen.add(cand)
                out.append(cand)
    return out


def _enrich_finding(
    finding: dict[str, Any],
    *,
    variant: str,
) -> dict[str, Any]:
    designators = [str(d) for d in (finding.get("designators") or []) if d]
    net_names = [str(n) for n in (finding.get("net_names") or []) if n]
    layer = finding.get("layer")
    layers = [str(layer)] if layer else []

    rcc = finding.get("root_cause_code") or classify_finding_root_cause(finding)
    likely_cause, steps, editor = build_remediation_playbook(
        str(rcc),
        variant=variant,
        designators=designators,
        net_names=net_names,
        layers=layers,
    )
    enriched = dict(finding)
    enriched["root_cause_code"] = str(rcc)
    enriched["likely_cause"] = finding.get("likely_cause") or likely_cause
    enriched["remediation_steps"] = list(finding.get("remediation_steps") or steps)
    enriched["easyeda_editor"] = str(finding.get("easyeda_editor") or editor)
    enriched["raw_primitive_ids"] = extract_raw_primitive_ids(finding.get("pcb_primitive_ids"))
    enriched["mil_geometry"] = finding_to_mil_geometry(enriched)
    return enriched


def normalize_findings_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize verify_findings.json or agent_report.json into a unified bridge payload."""
    if not isinstance(data, dict):
        raise ValueError("Findings payload must be a JSON object.")

    if data.get("report_type") == "jlc_fab_verify_agent_report":
        board = data.get("board") if isinstance(data.get("board"), dict) else {}
        variant = str(board.get("variant") or "default")
        findings: list[dict[str, Any]] = []
        for grp in data.get("root_cause_groups") or []:
            rcc = str(grp.get("root_cause_code") or "UNKNOWN")
            severity = str(grp.get("severity") or "error")
            check_type = str(grp.get("check_type") or "outline_layers")
            likely_cause = str(grp.get("likely_cause") or "")
            steps = list(grp.get("remediation_steps") or [])
            editor = str((grp.get("easyeda_pro_target") or {}).get("editor") or "pcb")
            for loc in grp.get("affected_locations_mm") or []:
                x_mm = float(loc.get("x", 0.0))
                y_mm = float(loc.get("y", 0.0))
                item = {
                    "finding_id": str(loc.get("finding_id") or grp.get("group_id") or "F-0001"),
                    "check_type": check_type,
                    "severity": severity,
                    "layer": loc.get("layer"),
                    "net_names": list(loc.get("net_names") or grp.get("net_names") or []),
                    "designators": list(loc.get("designators") or grp.get("designators") or []),
                    "pcb_primitive_ids": [],
                    "location_mm": {
                        "x": x_mm,
                        "y": y_mm,
                        "bbox_mm": [x_mm - 0.5, y_mm - 0.5, x_mm + 0.5, y_mm + 0.5],
                    },
                    "expected": str(loc.get("expected") or ""),
                    "actual": str(loc.get("actual") or ""),
                    "delta": loc.get("delta"),
                    "delta_unit": loc.get("delta_unit"),
                    "confidence": "high",
                    "evidence_crop_path": loc.get("evidence_crop"),
                    "root_cause_code": rcc,
                    "likely_cause": likely_cause,
                    "remediation_steps": steps,
                    "easyeda_editor": editor,
                }
                findings.append(_enrich_finding(item, variant=variant))
        return {
            "source_type": "agent_report",
            "tool_version": str(data.get("tool_version") or __version__),
            "variant": variant,
            "layer_count": int(board.get("layer_count") or 2),
            "status": "pass" if str(data.get("verdict") or "").upper() == "PASS" else "fail",
            "counts": dict(data.get("counts") or {"fatal": 0, "error": 0, "warn": 0, "total": len(findings)}),
            "findings": findings,
        }

    if "findings" in data and isinstance(data["findings"], list):
        variant = str(data.get("variant") or "default")
        summary = data.get("summary") if isinstance(data.get("summary"), dict) else {}
        raw_counts = summary.get("counts_by_severity") or {"fatal": 0, "error": 0, "warn": 0}
        findings = [_enrich_finding(item, variant=variant) for item in data["findings"]]
        return {
            "source_type": "verify_findings",
            "tool_version": str(data.get("tool_version") or __version__),
            "variant": variant,
            "layer_count": int(data.get("layer_count") or 2),
            "status": str(summary.get("status") or ("fail" if findings else "pass")),
            "counts": {
                "fatal": int(raw_counts.get("fatal", 0)),
                "error": int(raw_counts.get("error", 0)),
                "warn": int(raw_counts.get("warn", 0)),
                "total": len(findings),
            },
            "findings": findings,
        }

    raise ValueError("Unrecognized JSON format: expected verify_findings.json or agent_report.json.")


def load_findings_from_path(report_path: Path) -> dict[str, Any]:
    """Load and normalize findings from a report directory or JSON file."""
    path = Path(report_path)
    if path.is_dir():
        vf_path = path / "verify_findings.json"
        ag_path = path / "agent_report.json"
        if vf_path.is_file():
            target = vf_path
        elif ag_path.is_file():
            target = ag_path
        else:
            raise FileNotFoundError(
                f"Neither verify_findings.json nor agent_report.json found in '{path}'."
            )
    elif path.is_file():
        target = path
    else:
        raise FileNotFoundError(f"Report path does not exist: '{path}'")

    raw = json.loads(target.read_text(encoding="utf-8"))
    payload = normalize_findings_payload(raw)
    payload["report_file"] = str(target.resolve())
    return payload


def build_locate_script(finding: dict[str, Any], *, zoom: bool = True) -> str:
    """Generate a strictly read-only EasyEDA Pro JS snippet to locate a finding on the PCB canvas."""
    geom = finding.get("mil_geometry") or finding_to_mil_geometry(finding)
    raw_ids = extract_raw_primitive_ids(finding.get("pcb_primitive_ids"))
    designators = [str(d) for d in (finding.get("designators") or []) if d]
    net_names = [str(n) for n in (finding.get("net_names") or []) if n]
    severity = str(finding.get("severity") or "error").lower()
    finding_id = str(finding.get("finding_id") or "F-0000")
    check_type = str(finding.get("check_type") or "")
    color = (
        {"r": 245, "g": 158, "b": 11, "alpha": 0.95}
        if severity == "warn"
        else {"r": 239, "g": 68, "b": 68, "alpha": 0.95}
    )

    spec = {
        "findingId": finding_id,
        "severity": severity,
        "checkType": check_type,
        "designators": designators,
        "netNames": net_names,
        "primitiveIds": raw_ids,
        "xMil": geom["x_mil"],
        "yMil": geom["y_mil"],
        "bboxMil": geom["bbox_mil"],
        "zoomRegionMil": geom["zoom_region_mil"],
        "zoom": bool(zoom),
        "color": color,
        "toast": f"jlc-fab-verify [{finding_id}] {check_type} @ ({geom['x_mm']}, {geom['y_mm']}) mm",
    }
    spec_json = json.dumps(spec, ensure_ascii=False)

    return f"""(async () => {{
  const spec = {spec_json};
  const result = {{
    ok: true,
    readOnly: true,
    findingId: spec.findingId,
    selectedPrimitiveIds: [],
    highlightedNets: [],
    markerCreated: false,
    zoomed: false,
    errors: [],
  }};
  const getVal = (obj, methodName, propNames) => {{
    if (!obj) return undefined;
    if (typeof obj[methodName] === 'function') {{
      try {{ return obj[methodName](); }} catch (_e) {{}}
    }}
    for (const p of propNames) {{
      if (obj[p] !== undefined) return obj[p];
    }}
    return undefined;
  }};
  try {{
    if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.removeIndicatorMarkers === 'function') {{
      await eda.dmt_EditorControl.removeIndicatorMarkers();
    }}
  }} catch (e) {{ result.errors.push('removeIndicatorMarkers: ' + String(e)); }}
  try {{
    if (eda.pcb_SelectControl && typeof eda.pcb_SelectControl.clearSelected === 'function') {{
      await eda.pcb_SelectControl.clearSelected();
    }}
  }} catch (e) {{ result.errors.push('clearSelected: ' + String(e)); }}
  try {{
    if (eda.pcb_Net && typeof eda.pcb_Net.unhighlightAllNets === 'function') {{
      await eda.pcb_Net.unhighlightAllNets();
    }}
  }} catch (e) {{ result.errors.push('unhighlightAllNets: ' + String(e)); }}

  const targetIds = new Set(spec.primitiveIds || []);
  try {{
    if ((spec.designators || []).length > 0 && eda.pcb_PrimitiveComponent && typeof eda.pcb_PrimitiveComponent.getAll === 'function') {{
      const wanted = new Set(spec.designators.map((d) => String(d).trim().toUpperCase()));
      const comps = await eda.pcb_PrimitiveComponent.getAll();
      if (Array.isArray(comps)) {{
        for (const comp of comps) {{
          const des = getVal(comp, 'getState_Designator', ['designator', 'name']);
          if (des && wanted.has(String(des).trim().toUpperCase())) {{
            const pid = getVal(comp, 'getState_PrimitiveId', ['primitiveId', 'id']);
            if (pid) targetIds.add(String(pid));
          }}
        }}
      }}
    }}
  }} catch (e) {{ result.errors.push('pcb_PrimitiveComponent.getAll: ' + String(e)); }}

  const idList = Array.from(targetIds);
  try {{
    if (idList.length > 0 && eda.pcb_SelectControl && typeof eda.pcb_SelectControl.doSelectPrimitives === 'function') {{
      const ok = await eda.pcb_SelectControl.doSelectPrimitives(idList);
      if (ok) result.selectedPrimitiveIds = idList;
    }}
  }} catch (e) {{ result.errors.push('doSelectPrimitives: ' + String(e)); }}

  try {{
    if (((spec.designators || []).length > 0 || (spec.netNames || []).length > 0) &&
        eda.pcb_SelectControl && typeof eda.pcb_SelectControl.doCrossProbeSelect === 'function') {{
      await eda.pcb_SelectControl.doCrossProbeSelect(spec.designators || [], [], spec.netNames || [], true, true);
    }}
  }} catch (e) {{ result.errors.push('doCrossProbeSelect: ' + String(e)); }}

  try {{
    if (eda.pcb_Net && typeof eda.pcb_Net.highlightNet === 'function') {{
      for (const netName of (spec.netNames || [])) {{
        if (!netName) continue;
        const ok = await eda.pcb_Net.highlightNet(netName);
        if (ok) result.highlightedNets.push(netName);
      }}
    }}
  }} catch (e) {{ result.errors.push('highlightNet: ' + String(e)); }}

  try {{
    if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.generateIndicatorMarkers === 'function') {{
      const b = spec.bboxMil;
      const markers = [
        {{ type: 'rectangle', left: b[0] - 12, right: b[2] + 12, top: b[3] + 12, bottom: b[1] - 12 }},
        {{ type: 'circle', x: spec.xMil, y: spec.yMil, r: 18 }},
      ];
      result.markerCreated = Boolean(
        await eda.dmt_EditorControl.generateIndicatorMarkers(markers, spec.color, 3, false)
      );
    }}
  }} catch (e) {{ result.errors.push('generateIndicatorMarkers: ' + String(e)); }}

  if (spec.zoom && eda.dmt_EditorControl) {{
    const zr = spec.zoomRegionMil;
    try {{
      if (typeof eda.dmt_EditorControl.zoomToRegion === 'function') {{
        result.zoomed = Boolean(await eda.dmt_EditorControl.zoomToRegion(zr.left, zr.right, zr.top, zr.bottom));
      }}
    }} catch (e) {{ result.errors.push('zoomToRegion: ' + String(e)); }}
    if (!result.zoomed && typeof eda.dmt_EditorControl.zoomTo === 'function') {{
      try {{
        result.zoomed = Boolean(await eda.dmt_EditorControl.zoomTo(spec.xMil, spec.yMil));
      }} catch (e) {{ result.errors.push('zoomTo: ' + String(e)); }}
    }}
  }}

  try {{
    if (eda.sys_Message && typeof eda.sys_Message.showToastMessage === 'function') {{
      eda.sys_Message.showToastMessage(spec.toast, 'info', 4000);
    }}
  }} catch (e) {{ result.errors.push('showToastMessage: ' + String(e)); }}

  return result;
}})()"""


def build_clear_script() -> str:
    """Generate a strictly read-only EasyEDA Pro JS snippet to clear indicators and highlights."""
    return """(async () => {
  const result = { ok: true, readOnly: true, errors: [] };
  try {
    if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.removeIndicatorMarkers === 'function') {
      await eda.dmt_EditorControl.removeIndicatorMarkers();
    }
  } catch (e) { result.errors.push('removeIndicatorMarkers: ' + String(e)); }
  try {
    if (eda.pcb_SelectControl && typeof eda.pcb_SelectControl.clearSelected === 'function') {
      await eda.pcb_SelectControl.clearSelected();
    }
  } catch (e) { result.errors.push('clearSelected: ' + String(e)); }
  try {
    if (eda.pcb_Net && typeof eda.pcb_Net.unhighlightAllNets === 'function') {
      await eda.pcb_Net.unhighlightAllNets();
    }
  } catch (e) { result.errors.push('unhighlightAllNets: ' + String(e)); }
  return result;
})()"""


class EasyEDABridgeClient:
    """Loopback-only client for the EasyEDA Pro Run API Gateway extension."""

    def __init__(
        self,
        gateway_url: str | None = None,
        *,
        ports: tuple[int, ...] = DEFAULT_GATEWAY_PORTS,
        timeout_sec: float = 2.0,
    ) -> None:
        self.gateway_url = _validate_loopback_url(gateway_url) if gateway_url else None
        self.ports = tuple(ports)
        self.timeout_sec = float(timeout_sec)

    def _http_json(
        self,
        url: str,
        *,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        safe_url = _validate_loopback_url(url)
        data_bytes = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else None
        )
        headers = {"Accept": "application/json"}
        if data_bytes is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(safe_url, data=data_bytes, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout or self.timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {"ok": True}

    def discover_gateway(self) -> dict[str, Any]:
        """Probe loopback gateway port(s) for /health and return connection status."""
        candidates = (
            [self.gateway_url]
            if self.gateway_url
            else [f"http://127.0.0.1:{p}" for p in self.ports]
        )
        last_err = ""
        for base in candidates:
            if not base:
                continue
            try:
                info = self._http_json(f"{base}/health", method="GET", timeout=min(self.timeout_sec, 0.8))
                return {
                    "connected": True,
                    "gateway_url": base,
                    "health": info,
                }
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                last_err = str(exc)
        return {
            "connected": False,
            "gateway_url": self.gateway_url,
            "error": last_err or "No EasyEDA Run API Gateway responded on 127.0.0.1:49620-49629.",
        }

    def execute_script(self, script: str) -> dict[str, Any]:
        """Execute a generated script via the loopback EasyEDA API Gateway /execute endpoint."""
        status = self.discover_gateway()
        if not status.get("connected"):
            return {
                "gateway_executed": False,
                "gateway_status": status,
                "error": status.get("error"),
            }
        gw_url = str(status["gateway_url"])
        try:
            resp = self._http_json(f"{gw_url}/execute", method="POST", payload={"code": script})
            return {
                "gateway_executed": True,
                "gateway_status": status,
                "gateway_response": resp,
            }
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            return {
                "gateway_executed": False,
                "gateway_status": status,
                "error": str(exc),
            }

    def locate_finding(
        self,
        finding: dict[str, Any],
        *,
        zoom: bool = True,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Generate locate JS (and optionally execute against EasyEDA Run API Gateway)."""
        geom = finding.get("mil_geometry") or finding_to_mil_geometry(finding)
        script = build_locate_script(finding, zoom=zoom)
        result: dict[str, Any] = {
            "ok": True,
            "finding_id": finding.get("finding_id"),
            "mil_geometry": geom,
            "locate_script": script,
            "dry_run": bool(dry_run),
        }
        if dry_run:
            result["gateway_executed"] = False
            result["gateway_status"] = {"connected": False, "dry_run": True}
            result["fallback_hint"] = (
                "Dry-run mode: copy locate_script or import the .eext extension into EasyEDA Pro."
            )
            return result

        exec_res = self.execute_script(script)
        result.update(exec_res)
        if not exec_res.get("gateway_executed"):
            result["fallback_hint"] = (
                "EasyEDA Run API Gateway is not connected on 127.0.0.1:49620-49629. "
                "Either enable 'Run API Gateway' -> 'Allow External Interaction' in EasyEDA Pro "
                "or open the native jlc-fab-verify .eext panel and load the JSON report."
            )
        return result

    def clear_highlights(self, *, dry_run: bool = False) -> dict[str, Any]:
        """Generate clear JS (and optionally execute against EasyEDA Run API Gateway)."""
        script = build_clear_script()
        result: dict[str, Any] = {
            "ok": True,
            "clear_script": script,
            "dry_run": bool(dry_run),
        }
        if dry_run:
            result["gateway_executed"] = False
            result["gateway_status"] = {"connected": False, "dry_run": True}
            return result
        result.update(self.execute_script(script))
        return result


def _find_finding(payload: dict[str, Any], finding_id: str) -> dict[str, Any] | None:
    target = str(finding_id or "").strip().upper()
    for item in payload.get("findings") or []:
        if str(item.get("finding_id") or "").strip().upper() == target:
            return item
    return None


class _BridgeHTTPHandler(BaseHTTPRequestHandler):
    """HTTP handler for the local report.html <-> EasyEDA Pro companion bridge."""

    server_version = f"jlc-verify-bridge/{__version__}"

    def __init__(
        self,
        *args: Any,
        bridge_state: dict[str, Any],
        **kwargs: Any,
    ) -> None:
        self.bridge_state = bridge_state
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_cors_headers(self) -> None:
        allowed = _allowed_cors_origin(self.headers.get("Origin"))
        if allowed is not None:
            self.send_header("Access-Control-Allow-Origin", allowed)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any] | None:
        raw_len = self.headers.get("Content-Length", "0").strip()
        try:
            length = int(raw_len)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid Content-Length header."})
            return None
        if length < 0 or length > MAX_REQUEST_BODY_BYTES:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"ok": False, "error": f"Request body exceeds {MAX_REQUEST_BODY_BYTES} bytes."},
            )
            return None
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"Invalid JSON body: {exc}"})
            return None
        if not isinstance(parsed, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "JSON body must be an object."})
            return None
        return parsed

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        route = urllib.parse.urlparse(self.path).path
        client: EasyEDABridgeClient = self.bridge_state["client"]
        payload: dict[str, Any] | None = self.bridge_state.get("payload")

        if route == "/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "service": "jlc-verify-bridge",
                    "version": __version__,
                    "report_loaded": payload is not None,
                    "report_dir": self.bridge_state.get("report_dir"),
                    "finding_count": len(payload["findings"]) if payload else 0,
                    "gateway": client.discover_gateway(),
                },
            )
            return

        if route == "/report/findings":
            if payload is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "No report directory loaded."})
                return
            self._send_json(HTTPStatus.OK, payload)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {route}"})

    def do_POST(self) -> None:  # noqa: N802
        route = urllib.parse.urlparse(self.path).path
        client: EasyEDABridgeClient = self.bridge_state["client"]
        payload: dict[str, Any] | None = self.bridge_state.get("payload")
        body = self._read_json_body()
        if body is None:
            return

        dry_run = bool(body.get("dry_run", False))
        if route == "/clear":
            res = client.clear_highlights(dry_run=dry_run)
            self._send_json(HTTPStatus.OK, res)
            return

        if route == "/locate":
            finding = body.get("finding")
            if not isinstance(finding, dict):
                fid = str(body.get("finding_id") or "").strip()
                if not fid:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "Provide either 'finding' object or 'finding_id'."},
                    )
                    return
                if payload is None:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"ok": False, "error": "No report loaded on companion server; pass full 'finding' object."},
                    )
                    return
                finding = _find_finding(payload, fid)
                if finding is None:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"ok": False, "error": f"Finding '{fid}' not found in loaded report."},
                    )
                    return
            res = client.locate_finding(finding, zoom=bool(body.get("zoom", True)), dry_run=dry_run)
            self._send_json(HTTPStatus.OK, res)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown route: {route}"})


def create_bridge_server(
    *,
    report_path: Path | None = None,
    host: str = "127.0.0.1",
    port: int = DEFAULT_BRIDGE_PORT,
    gateway_url: str | None = None,
) -> ThreadingHTTPServer:
    """Create a loopback-only companion HTTP server for report.html <-> EasyEDA Pro."""
    safe_host = _validate_loopback_host(host)
    payload = load_findings_from_path(report_path) if report_path is not None else None
    client = EasyEDABridgeClient(gateway_url=gateway_url)
    bridge_state: dict[str, Any] = {
        "client": client,
        "payload": payload,
        "report_dir": str(Path(report_path).resolve()) if report_path is not None else None,
    }
    handler_cls = partial(_BridgeHTTPHandler, bridge_state=bridge_state)
    return ThreadingHTTPServer((safe_host, int(port)), handler_cls)


def ensure_extension_logo(logo_path: Path, *, overwrite: bool = False) -> Path:
    """Create a crisp 128x128 PNG extension icon if missing or overwrite=True."""
    if logo_path.is_file() and not overwrite:
        return logo_path
    logo_path.parent.mkdir(parents=True, exist_ok=True)
    size = 128
    img = Image.new("RGBA", (size, size), (15, 23, 42, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([6, 6, 121, 121], radius=20, fill=(30, 41, 59, 255), outline=(56, 189, 248, 255), width=4)
    draw.rectangle([24, 28, 104, 100], outline=(234, 179, 8, 255), width=3)
    draw.ellipse([30, 34, 48, 52], fill=(12, 74, 110, 255), outline=(56, 189, 248, 255), width=3)
    draw.ellipse([80, 34, 98, 52], fill=(12, 74, 110, 255), outline=(56, 189, 248, 255), width=3)
    draw.line([(46, 68), (58, 82), (86, 52)], fill=(34, 197, 94, 255), width=7)
    img.save(logo_path, format="PNG")
    return logo_path


def _extract_exported_js_names(js_source: str) -> set[str]:
    names: set[str] = set()
    for m in _JS_EXPORT_RE.finditer(js_source):
        tok = m.group(1) or m.group(2) or m.group(3)
        if tok:
            names.add(tok)
    return names


def _collect_menu_register_fns(menu_items: list[dict[str, Any]], out: list[str]) -> None:
    for item in menu_items:
        if not isinstance(item, dict):
            continue
        reg = item.get("registerFn")
        if isinstance(reg, str) and reg.strip():
            out.append(reg.strip())
        children = item.get("menuItems")
        if isinstance(children, list):
            _collect_menu_register_fns(children, out)


def _write_zip_entry(zf: zipfile.ZipFile, arcname: str, data: bytes) -> None:
    zi = zipfile.ZipInfo(arcname, date_time=_FIXED_ZIP_TIME)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    zf.writestr(zi, data)


def build_eext_package(extension_dir: Path, out_path: Path) -> Path:
    """Validate extension sources and package a deterministic EasyEDA Pro .eext archive."""
    ext_dir = Path(extension_dir).resolve()
    manifest_path = ext_dir / "extension.json"
    entry_src_path = ext_dir / "src" / "index.js"
    iframe_path = ext_dir / "iframe" / "index.html"
    logo_path = ext_dir / "images" / "logo.png"

    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing extension.json: {manifest_path}")
    if not entry_src_path.is_file():
        raise FileNotFoundError(f"Missing extension entry JS source: {entry_src_path}")
    if not iframe_path.is_file():
        raise FileNotFoundError(f"Missing iframe HTML UI: {iframe_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for req_key in ("name", "uuid", "displayName", "version", "entry", "headerMenus"):
        if not manifest.get(req_key):
            raise ValueError(f"extension.json missing required field: {req_key!r}")

    js_source = entry_src_path.read_text(encoding="utf-8")
    exported_names = _extract_exported_js_names(js_source)
    header_menus = manifest.get("headerMenus") or {}
    register_fns: list[str] = []
    for ctx_items in header_menus.values():
        if isinstance(ctx_items, list):
            _collect_menu_register_fns(ctx_items, register_fns)

    missing_fns = sorted({fn for fn in register_fns if fn not in exported_names})
    if missing_fns:
        raise ValueError(
            f"extension.json headerMenus reference unexported functions in src/index.js: {missing_fns}"
        )

    ensure_extension_logo(logo_path)

    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_file, "w") as zf:
        _write_zip_entry(zf, "extension.json", manifest_path.read_bytes())
        _write_zip_entry(zf, "dist/index.js", entry_src_path.read_bytes())
        _write_zip_entry(zf, "iframe/index.html", iframe_path.read_bytes())
        _write_zip_entry(zf, "images/logo.png", logo_path.read_bytes())
    return out_file


def build_parser() -> argparse.ArgumentParser:
    """Create CLI parser for jlc-verify-bridge."""
    parser = argparse.ArgumentParser(
        prog="jlc-verify-bridge",
        description="EasyEDA Pro API Gateway bridge and .eext packager for jlc-fab-verify.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Probe loopback EasyEDA Run API Gateway ports.")
    p_status.add_argument("--gateway-url", default=None, help="Explicit loopback gateway URL (e.g. http://127.0.0.1:49620).")

    p_loc = sub.add_parser("locate", help="Highlight & zoom to a finding inside EasyEDA Pro.")
    p_loc.add_argument("--report", type=Path, required=True, help="Report directory or verify_findings/agent_report JSON.")
    p_loc.add_argument("--finding-id", required=True, help="Finding ID to locate (e.g. F-0001).")
    p_loc.add_argument("--gateway-url", default=None, help="Explicit loopback gateway URL.")
    p_loc.add_argument("--dry-run", action="store_true", help="Emit JS payload without sending to gateway.")
    p_loc.add_argument("--no-zoom", action="store_true", help="Do not pan/zoom canvas.")

    p_clr = sub.add_parser("clear", help="Clear indicator markers and selection in EasyEDA Pro.")
    p_clr.add_argument("--gateway-url", default=None, help="Explicit loopback gateway URL.")
    p_clr.add_argument("--dry-run", action="store_true", help="Emit clear JS payload without sending.")

    p_srv = sub.add_parser("serve", help="Run loopback companion HTTP server for report.html <-> EasyEDA Pro.")
    p_srv.add_argument("--report", type=Path, default=None, help="Optional report directory or JSON file.")
    p_srv.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1).")
    p_srv.add_argument("--port", type=int, default=DEFAULT_BRIDGE_PORT, help=f"Loopback port (default: {DEFAULT_BRIDGE_PORT}).")
    p_srv.add_argument("--gateway-url", default=None, help="Explicit loopback EasyEDA Run API Gateway URL.")

    p_ext = sub.add_parser("build-eext", help="Build deterministic EasyEDA Pro .eext extension archive.")
    p_ext.add_argument(
        "--ext-dir",
        type=Path,
        default=Path("extensions/easyeda-pro"),
        help="Path to extension source directory.",
    )
    p_ext.add_argument(
        "--out",
        type=Path,
        default=Path("extensions/easyeda-pro/jlc-fab-verify-inspector.eext"),
        help="Destination .eext file path.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for jlc-verify-bridge."""
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "status":
            client = EasyEDABridgeClient(gateway_url=args.gateway_url)
            print(json.dumps(client.discover_gateway(), indent=2, ensure_ascii=False))
            return 0

        if args.command == "locate":
            payload = load_findings_from_path(args.report)
            finding = _find_finding(payload, args.finding_id)
            if finding is None:
                print(
                    json.dumps({"ok": False, "error": f"Finding '{args.finding_id}' not found."}, ensure_ascii=False),
                    file=sys.stderr,
                )
                return 2
            client = EasyEDABridgeClient(gateway_url=args.gateway_url)
            res = client.locate_finding(finding, zoom=not args.no_zoom, dry_run=args.dry_run)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0

        if args.command == "clear":
            client = EasyEDABridgeClient(gateway_url=args.gateway_url)
            res = client.clear_highlights(dry_run=args.dry_run)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0

        if args.command == "serve":
            srv = create_bridge_server(
                report_path=args.report,
                host=args.host,
                port=args.port,
                gateway_url=args.gateway_url,
            )
            host_addr, bound_port = srv.server_address[:2]
            print(f"[jlc-verify-bridge] listening on http://{host_addr}:{bound_port}", file=sys.stderr)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                srv.server_close()
            return 0

        if args.command == "build-eext":
            out_file = build_eext_package(args.ext_dir, args.out)
            print(json.dumps({"ok": True, "eext": str(out_file), "size_bytes": out_file.stat().st_size}))
            return 0
    except (ValueError, FileNotFoundError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    sys.exit(main())
