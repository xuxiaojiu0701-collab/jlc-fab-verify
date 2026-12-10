'use strict';

Object.defineProperty(exports, '__esModule', { value: true });

const MM_TO_MIL = 1.0 / 0.0254;
const PANEL_ID = 'jlc_fab_verify_inspector_panel';
const RPC_LOCATE = 'jlc_fab_verify.locate';
const RPC_CLEAR = 'jlc_fab_verify.clear';
const RPC_LOAD_FILE = 'jlc_fab_verify.loadFile';
const RPC_GET_LAST = 'jlc_fab_verify.getLastReport';
const TOPIC_REPORT_LOADED = 'jlc_fab_verify.reportLoaded';

let lastNormalizedReport = null;
let rpcRegistered = false;

function _r3(val) {
  const num = Math.round(Number(val || 0) * 1000) / 1000;
  return Object.is(num, -0) ? 0 : num;
}

function _getVal(obj, methodName, propNames) {
  if (!obj) return undefined;
  if (typeof obj[methodName] === 'function') {
    try {
      return obj[methodName]();
    } catch (_err) {
      // Ignore accessor fallback
    }
  }
  for (const prop of propNames) {
    if (obj[prop] !== undefined) return obj[prop];
  }
  return undefined;
}

function extractRawPrimitiveIds(rawIds) {
  const out = [];
  const seen = new Set();
  for (const raw of rawIds || []) {
    const tok = String(raw || '').trim();
    if (!tok) continue;
    const cands = [];
    if (tok.startsWith('cmp_') && tok.length > 4) {
      cands.push(tok.slice(4));
    } else if (tok.startsWith('pad_')) {
      const parts = tok.split('_');
      if (parts.length >= 3 && parts[1]) cands.push(parts[1]);
    }
    cands.push(tok);
    for (const c of cands) {
      if (!seen.has(c)) {
        seen.add(c);
        out.push(c);
      }
    }
  }
  return out;
}

function findingToMilGeometry(finding) {
  const loc = finding && typeof finding.location_mm === 'object' ? finding.location_mm : finding || {};
  const xMm = Number(loc.x !== undefined ? loc.x : (finding && finding.x_mm) || 0);
  const yMm = Number(loc.y !== undefined ? loc.y : (finding && finding.y_mm) || 0);
  let bboxMm = Array.isArray(loc.bbox_mm) && loc.bbox_mm.length === 4 ? loc.bbox_mm.map(Number) : null;
  if (!bboxMm) {
    bboxMm = [xMm - 0.5, yMm - 0.5, xMm + 0.5, yMm + 0.5];
  }
  const x0 = Math.min(bboxMm[0], bboxMm[2]);
  const x1 = Math.max(bboxMm[0], bboxMm[2]);
  const y0 = Math.min(bboxMm[1], bboxMm[3]);
  const y1 = Math.max(bboxMm[1], bboxMm[3]);

  const xMil = _r3(xMm * MM_TO_MIL);
  const yMil = _r3(yMm * MM_TO_MIL);
  const leftMil = _r3(x0 * MM_TO_MIL);
  const bottomMil = _r3(y0 * MM_TO_MIL);
  const rightMil = _r3(x1 * MM_TO_MIL);
  const topMil = _r3(y1 * MM_TO_MIL);
  const padX = Math.max(80.0, (rightMil - leftMil) * 0.6);
  const padY = Math.max(80.0, (topMil - bottomMil) * 0.6);

  return {
    x_mm: _r3(xMm),
    y_mm: _r3(yMm),
    bbox_mm: [_r3(x0), _r3(y0), _r3(x1), _r3(y1)],
    x_mil: xMil,
    y_mil: yMil,
    bbox_mil: [leftMil, bottomMil, rightMil, topMil],
    zoom_region_mil: {
      left: _r3(leftMil - padX),
      right: _r3(rightMil + padX),
      top: _r3(topMil + padY),
      bottom: _r3(bottomMil - padY),
    },
  };
}

function normalizeReportPayload(rawJson) {
  if (!rawJson || typeof rawJson !== 'object') {
    throw new Error('Report JSON must be an object.');
  }

  if (rawJson.report_type === 'jlc_fab_verify_agent_report') {
    const board = rawJson.board || {};
    const items = [];
    for (const grp of rawJson.root_cause_groups || []) {
      const steps = Array.isArray(grp.remediation_steps) ? grp.remediation_steps : [];
      for (const loc of grp.affected_locations_mm || []) {
        const item = {
          finding_id: String(loc.finding_id || grp.group_id || 'F-0001'),
          check_type: String(grp.check_type || 'outline_layers'),
          root_cause_code: String(grp.root_cause_code || grp.check_type || 'UNKNOWN'),
          severity: String(grp.severity || 'error'),
          layer: loc.layer || null,
          designators: Array.isArray(loc.designators) ? loc.designators : (grp.designators || []),
          net_names: Array.isArray(loc.net_names) ? loc.net_names : (grp.net_names || []),
          pcb_primitive_ids: [],
          location_mm: {
            x: Number(loc.x || 0),
            y: Number(loc.y || 0),
            bbox_mm: [
              Number(loc.x || 0) - 0.5,
              Number(loc.y || 0) - 0.5,
              Number(loc.x || 0) + 0.5,
              Number(loc.y || 0) + 0.5,
            ],
          },
          expected: String(loc.expected || ''),
          actual: String(loc.actual || ''),
          likely_cause: String(grp.likely_cause || ''),
          remediation_steps: steps,
        };
        item.mil_geometry = findingToMilGeometry(item);
        items.push(item);
      }
    }
    return {
      source_type: 'agent_report',
      status: String(rawJson.verdict || 'FAIL').toUpperCase() === 'PASS' ? 'pass' : 'fail',
      variant: String(board.variant || 'default'),
      layer_count: Number(board.layer_count || 2),
      counts: rawJson.counts || { fatal: 0, error: 0, warn: 0, total: items.length },
      findings: items,
    };
  }

  if (Array.isArray(rawJson.findings)) {
    const summary = rawJson.summary || {};
    const items = rawJson.findings.map((f) => {
      const copy = Object.assign({}, f);
      copy.mil_geometry = f.mil_geometry || findingToMilGeometry(f);
      return copy;
    });
    return {
      source_type: 'verify_findings',
      status: String(summary.status || (items.length ? 'fail' : 'pass')),
      variant: String(rawJson.variant || 'default'),
      layer_count: Number(rawJson.layer_count || 2),
      counts: Object.assign(
        { fatal: 0, error: 0, warn: 0, total: items.length },
        summary.counts_by_severity || {}
      ),
      findings: items,
    };
  }

  throw new Error('Unrecognized JSON schema: expected verify_findings.json or agent_report.json.');
}

async function clearHighlights() {
  const res = { ok: true, readOnly: true, errors: [] };
  if (typeof eda === 'undefined') return res;
  try {
    if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.removeIndicatorMarkers === 'function') {
      await eda.dmt_EditorControl.removeIndicatorMarkers();
    }
  } catch (err) {
    res.errors.push('removeIndicatorMarkers: ' + String(err));
  }
  try {
    if (eda.pcb_SelectControl && typeof eda.pcb_SelectControl.clearSelected === 'function') {
      await eda.pcb_SelectControl.clearSelected();
    }
  } catch (err) {
    res.errors.push('clearSelected: ' + String(err));
  }
  try {
    if (eda.pcb_Net && typeof eda.pcb_Net.unhighlightAllNets === 'function') {
      await eda.pcb_Net.unhighlightAllNets();
    }
  } catch (err) {
    res.errors.push('unhighlightAllNets: ' + String(err));
  }
  return res;
}

async function locateFindingOnCanvas(finding) {
  if (typeof eda === 'undefined') {
    throw new Error('EasyEDA global `eda` runtime is not available.');
  }
  const geom = (finding && finding.mil_geometry) || findingToMilGeometry(finding || {});
  const designators = Array.isArray(finding && finding.designators) ? finding.designators : [];
  const netNames = Array.isArray(finding && finding.net_names) ? finding.net_names : [];
  const rawIds = extractRawPrimitiveIds(finding && finding.pcb_primitive_ids);
  const sev = String((finding && finding.severity) || 'error').toLowerCase();
  const fid = String((finding && finding.finding_id) || 'F-0000');
  const checkType = String((finding && finding.check_type) || '');

  await clearHighlights();

  const result = {
    ok: true,
    readOnly: true,
    findingId: fid,
    selectedPrimitiveIds: [],
    highlightedNets: [],
    markerCreated: false,
    zoomed: false,
    milGeometry: geom,
    errors: [],
  };

  const targetIds = new Set(rawIds);
  try {
    if (designators.length > 0 && eda.pcb_PrimitiveComponent && typeof eda.pcb_PrimitiveComponent.getAll === 'function') {
      const wanted = new Set(designators.map((d) => String(d).trim().toUpperCase()));
      const comps = await eda.pcb_PrimitiveComponent.getAll();
      if (Array.isArray(comps)) {
        for (const comp of comps) {
          const des = _getVal(comp, 'getState_Designator', ['designator', 'name']);
          if (des && wanted.has(String(des).trim().toUpperCase())) {
            const pid = _getVal(comp, 'getState_PrimitiveId', ['primitiveId', 'id']);
            if (pid) targetIds.add(String(pid));
          }
        }
      }
    }
  } catch (err) {
    result.errors.push('pcb_PrimitiveComponent.getAll: ' + String(err));
  }

  const idList = Array.from(targetIds);
  try {
    if (idList.length > 0 && eda.pcb_SelectControl && typeof eda.pcb_SelectControl.doSelectPrimitives === 'function') {
      const ok = await eda.pcb_SelectControl.doSelectPrimitives(idList);
      if (ok) result.selectedPrimitiveIds = idList;
    }
  } catch (err) {
    result.errors.push('doSelectPrimitives: ' + String(err));
  }

  try {
    if ((designators.length > 0 || netNames.length > 0) &&
        eda.pcb_SelectControl && typeof eda.pcb_SelectControl.doCrossProbeSelect === 'function') {
      await eda.pcb_SelectControl.doCrossProbeSelect(designators, [], netNames, true, true);
    }
  } catch (err) {
    result.errors.push('doCrossProbeSelect: ' + String(err));
  }

  try {
    if (eda.pcb_Net && typeof eda.pcb_Net.highlightNet === 'function') {
      for (const netName of netNames) {
        if (!netName) continue;
        const ok = await eda.pcb_Net.highlightNet(netName);
        if (ok) result.highlightedNets.push(netName);
      }
    }
  } catch (err) {
    result.errors.push('highlightNet: ' + String(err));
  }

  try {
    if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.generateIndicatorMarkers === 'function') {
      const b = geom.bbox_mil;
      const color = sev === 'warn'
        ? { r: 245, g: 158, b: 11, alpha: 0.95 }
        : { r: 239, g: 68, b: 68, alpha: 0.95 };
      const markers = [
        { type: 'rectangle', left: b[0] - 12, right: b[2] + 12, top: b[3] + 12, bottom: b[1] - 12 },
        { type: 'circle', x: geom.x_mil, y: geom.y_mil, r: 18 },
      ];
      result.markerCreated = Boolean(
        await eda.dmt_EditorControl.generateIndicatorMarkers(markers, color, 3, false)
      );
    }
  } catch (err) {
    result.errors.push('generateIndicatorMarkers: ' + String(err));
  }

  if (eda.dmt_EditorControl) {
    const zr = geom.zoom_region_mil;
    try {
      if (typeof eda.dmt_EditorControl.zoomToRegion === 'function') {
        result.zoomed = Boolean(
          await eda.dmt_EditorControl.zoomToRegion(zr.left, zr.right, zr.top, zr.bottom)
        );
      }
    } catch (err) {
      result.errors.push('zoomToRegion: ' + String(err));
    }
    if (!result.zoomed && typeof eda.dmt_EditorControl.zoomTo === 'function') {
      try {
        result.zoomed = Boolean(await eda.dmt_EditorControl.zoomTo(geom.x_mil, geom.y_mil));
      } catch (err) {
        result.errors.push('zoomTo: ' + String(err));
      }
    }
  }

  try {
    if (eda.sys_Message && typeof eda.sys_Message.showToastMessage === 'function') {
      eda.sys_Message.showToastMessage(
        'jlc-fab-verify [' + fid + '] ' + checkType + ' @ (' + geom.x_mm + ', ' + geom.y_mm + ') mm',
        'info',
        4000
      );
    }
  } catch (err) {
    result.errors.push('showToastMessage: ' + String(err));
  }

  return result;
}

function ensureRpcServices() {
  if (rpcRegistered || typeof eda === 'undefined') return;
  if (!eda.sys_MessageBus || typeof eda.sys_MessageBus.rpcService !== 'function') return;
  rpcRegistered = true;

  eda.sys_MessageBus.rpcService(RPC_LOCATE, async (finding) => locateFindingOnCanvas(finding));
  eda.sys_MessageBus.rpcService(RPC_CLEAR, async () => clearHighlights());
  eda.sys_MessageBus.rpcService(RPC_GET_LAST, async () => lastNormalizedReport);
  eda.sys_MessageBus.rpcService(RPC_LOAD_FILE, async () => loadFindingsFile(false));
}

async function openVerifyPanel() {
  ensureRpcServices();
  if (typeof eda !== 'undefined' && eda.sys_IFrame && typeof eda.sys_IFrame.openIFrame === 'function') {
    return await eda.sys_IFrame.openIFrame(
      '/iframe/index.html',
      540,
      720,
      PANEL_ID,
      {
        title: 'jlc-fab-verify Inspector',
        maximizeButton: true,
        minimizeButton: true,
      }
    );
  }
  return false;
}

async function loadFindingsFile(autoOpenPanel) {
  ensureRpcServices();
  if (typeof eda === 'undefined' || !eda.sys_FileSystem || typeof eda.sys_FileSystem.openReadFileDialog !== 'function') {
    throw new Error('eda.sys_FileSystem.openReadFileDialog is unavailable.');
  }
  const files = await eda.sys_FileSystem.openReadFileDialog(['json']);
  if (!files || files.length === 0) return null;
  const text = await files[0].text();
  const parsed = JSON.parse(text);
  const normalized = normalizeReportPayload(parsed);
  lastNormalizedReport = normalized;
  if (eda.sys_MessageBus && typeof eda.sys_MessageBus.publish === 'function') {
    eda.sys_MessageBus.publish(TOPIC_REPORT_LOADED, normalized);
  }
  if (autoOpenPanel !== false) {
    await openVerifyPanel();
  }
  return normalized;
}

function activate() {
  ensureRpcServices();
}

exports.activate = activate;
exports.openVerifyPanel = openVerifyPanel;
exports.loadFindingsFile = loadFindingsFile;
exports.clearHighlights = clearHighlights;
exports.locateFindingOnCanvas = locateFindingOnCanvas;
exports.normalizeReportPayload = normalizeReportPayload;
exports.findingToMilGeometry = findingToMilGeometry;
exports.extractRawPrimitiveIds = extractRawPrimitiveIds;
