'use strict';

Object.defineProperty(exports, '__esModule', { value: true });

const MM_TO_MIL = 1.0 / 0.0254;
const PANEL_ID = 'jlc_fab_verify_inspector_panel';
const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49635';
const STORAGE_PROJECT_PATH_KEY = 'jlc_fab_verify_last_project_path';
const STORAGE_BRIDGE_URL_KEY = 'jlc_fab_verify_bridge_url';
const RPC_LOCATE = 'jlc_fab_verify.locate';
const RPC_CLEAR = 'jlc_fab_verify.clear';
const RPC_LOAD_FILE = 'jlc_fab_verify.loadFile';
const RPC_GET_LAST = 'jlc_fab_verify.getLastReport';
const RPC_PICK_PROJECT = 'jlc_fab_verify.pickProjectPath';
const RPC_PICK_PACKAGE = 'jlc_fab_verify.pickPackagePath';
const RPC_GET_CONTEXT = 'jlc_fab_verify.getProjectContext';
const RPC_VERIFY_LIVE = 'jlc_fab_verify.verifyLive';
const RPC_VERIFY_EXT = 'jlc_fab_verify.verifyExternal';
const RPC_LIST_VARIANTS = 'jlc_fab_verify.listVariants';
const RPC_SYNC_BRIDGE = 'jlc_fab_verify.syncBridge';
const RPC_TOGGLE_BRIDGE = 'jlc_fab_verify.toggleBridgeLink';
const RPC_GET_BRIDGE_STATE = 'jlc_fab_verify.getBridgeState';
const RPC_POLL_ONCE = 'jlc_fab_verify.pollBridgeOnce';
const TOPIC_REPORT_LOADED = 'jlc_fab_verify.reportLoaded';
const TOPIC_BRIDGE_STATE = 'jlc_fab_verify.bridgeState';
const TOPIC_BRIDGE_EVENT = 'jlc_fab_verify.bridgeEvent';

let lastNormalizedReport = null;
let rpcRegistered = false;
let bridgeLoopRunning = false;
let bridgeLoopEpoch = 0;
let activePollAbortController = null;
let bridgeEventSeq = 0;
let activeBridgeUrl = DEFAULT_BRIDGE_URL;
let bridgeConnected = false;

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
      source_type: rawJson.source_type || 'verify_findings',
      source_mode: rawJson.source_mode || 'static',
      status: String(summary.status || rawJson.status || (items.length ? 'fail' : 'pass')),
      variant: String(rawJson.variant || 'default'),
      layer_count: Number(rawJson.layer_count || 2),
      alignment: rawJson.alignment || null,
      report_dir: rawJson.report_dir || null,
      ai_fix_prompt: rawJson.ai_fix_prompt || '',
      counts: Object.assign(
        { fatal: 0, error: 0, warn: 0, total: items.length },
        summary.counts_by_severity || rawJson.counts || {}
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

function _normalizeBridgeUrl(rawUrl) {
  const explicit = typeof rawUrl === 'string' ? rawUrl.trim() : '';
  const cleaned = (explicit || activeBridgeUrl || DEFAULT_BRIDGE_URL).trim().replace(/\/+$/, '');
  if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d{1,5})?$/i.test(cleaned)) {
    throw new Error('Bridge URL must target loopback http://127.0.0.1 or http://localhost only.');
  }
  return cleaned;
}

async function _arrayBufferToBase64(data) {
  if (!data) return '';
  let ab = data;
  if (typeof data.arrayBuffer === 'function') {
    ab = await data.arrayBuffer();
  } else if (ArrayBuffer.isView(data)) {
    ab = data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
  }
  const bytes = new Uint8Array(ab);
  if (typeof Buffer !== 'undefined') {
    return Buffer.from(bytes).toString('base64');
  }
  let binary = '';
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

async function _bridgeFetchJson(url, options) {
  const opts = options || {};
  const method = String(opts.method || 'GET').toUpperCase();
  const bodyStr = opts.body !== undefined && opts.body !== null
    ? (typeof opts.body === 'string' ? opts.body : JSON.stringify(opts.body))
    : undefined;
  const headers = Object.assign({ Accept: 'application/json' }, opts.headers || {});
  if (bodyStr !== undefined && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }

  let resp;
  if (typeof eda !== 'undefined' && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function') {
    resp = await eda.sys_ClientUrl.request(url, method, bodyStr, { headers });
  } else if (typeof fetch === 'function') {
    const fetchOpts = { method, headers };
    if (bodyStr !== undefined) fetchOpts.body = bodyStr;
    if (opts.signal) fetchOpts.signal = opts.signal;
    resp = await fetch(url, fetchOpts);
  } else {
    throw new Error('Neither eda.sys_ClientUrl.request nor global fetch is available.');
  }

  const text = typeof resp.text === 'function'
    ? await resp.text()
    : JSON.stringify(typeof resp.json === 'function' ? await resp.json() : resp);
  let parsed = {};
  if (text && text.trim()) {
    try {
      parsed = JSON.parse(text);
    } catch (_err) {
      parsed = { ok: false, error: text };
    }
  }
  const status = Number(resp.status || (resp.ok === false ? 500 : 200));
  if (resp.ok === false || status >= 400) {
    throw new Error(parsed.error || ('HTTP ' + status));
  }
  return parsed;
}

function _publishBridgeState() {
  const snapshot = getBridgeState();
  if (typeof eda !== 'undefined' && eda.sys_MessageBus && typeof eda.sys_MessageBus.publish === 'function') {
    eda.sys_MessageBus.publish(TOPIC_BRIDGE_STATE, snapshot);
  }
  return snapshot;
}

function getBridgeState() {
  return {
    running: bridgeLoopRunning,
    connected: bridgeConnected,
    bridgeUrl: activeBridgeUrl,
    eventSeq: bridgeEventSeq,
  };
}

function _publishLoadedReport(rawReport) {
  const normalized = normalizeReportPayload(rawReport);
  lastNormalizedReport = normalized;
  if (typeof eda !== 'undefined' && eda.sys_MessageBus && typeof eda.sys_MessageBus.publish === 'function') {
    eda.sys_MessageBus.publish(TOPIC_REPORT_LOADED, normalized);
  }
  return normalized;
}

async function pickProjectPath() {
  if (typeof eda === 'undefined' || !eda.sys_FileSystem || typeof eda.sys_FileSystem.openReadFolderPathDialog !== 'function') {
    throw new Error('eda.sys_FileSystem.openReadFolderPathDialog is unavailable (requires EasyEDA Pro desktop client).');
  }
  const picked = await eda.sys_FileSystem.openReadFolderPathDialog();
  if (picked && eda.sys_Storage && typeof eda.sys_Storage.setExtensionUserConfig === 'function') {
    try {
      await eda.sys_Storage.setExtensionUserConfig(STORAGE_PROJECT_PATH_KEY, String(picked));
    } catch (_err) {
      // Optional cache
    }
  }
  return picked || null;
}

async function pickPackagePath() {
  if (typeof eda === 'undefined' || !eda.sys_FileSystem || typeof eda.sys_FileSystem.openReadFilePathDialog !== 'function') {
    throw new Error('eda.sys_FileSystem.openReadFilePathDialog is unavailable (requires EasyEDA Pro desktop client).');
  }
  const picked = await eda.sys_FileSystem.openReadFilePathDialog(['zip'], false);
  if (Array.isArray(picked) && picked.length > 0) return picked[0];
  return typeof picked === 'string' && picked ? picked : null;
}

async function getCurrentProjectContext() {
  const ctx = {
    projectInfo: null,
    projectsPaths: [],
    lastProjectPath: null,
    bridgeUrl: activeBridgeUrl,
  };
  if (typeof eda === 'undefined') return ctx;
  try {
    if (eda.dmt_Project && typeof eda.dmt_Project.getCurrentProjectInfo === 'function') {
      ctx.projectInfo = (await eda.dmt_Project.getCurrentProjectInfo()) || null;
    }
  } catch (_err) {
    // Ignore when no project focused
  }
  try {
    if (eda.sys_FileSystem && typeof eda.sys_FileSystem.getProjectsPaths === 'function') {
      const paths = await eda.sys_FileSystem.getProjectsPaths();
      if (Array.isArray(paths)) ctx.projectsPaths = paths;
    }
  } catch (_err) {
    // Web client fallback
  }
  try {
    if (eda.sys_Storage && typeof eda.sys_Storage.getExtensionUserConfig === 'function') {
      const savedProj = eda.sys_Storage.getExtensionUserConfig(STORAGE_PROJECT_PATH_KEY);
      if (savedProj) ctx.lastProjectPath = String(savedProj);
      const savedUrl = eda.sys_Storage.getExtensionUserConfig(STORAGE_BRIDGE_URL_KEY);
      if (savedUrl) {
        activeBridgeUrl = _normalizeBridgeUrl(savedUrl);
        ctx.bridgeUrl = activeBridgeUrl;
      }
    }
  } catch (_err) {
    // Ignore storage read failure
  }
  return ctx;
}

async function exportLiveBundle(options) {
  if (typeof eda === 'undefined') {
    throw new Error('EasyEDA global `eda` runtime is not available.');
  }
  const opts = options || {};
  const mfg = eda.pcb_ManufactureData;
  if (!mfg || typeof mfg.getGerberFile !== 'function') {
    throw new Error('eda.pcb_ManufactureData.getGerberFile is unavailable. Open a PCB document first.');
  }
  const gerberFile = await mfg.getGerberFile();
  if (!gerberFile) {
    throw new Error('Failed to export Gerber package from active PCB document.');
  }

  let bomFile = null;
  let bomFilename = 'BOM_live.xlsx';
  if (typeof mfg.getBomFile === 'function') {
    try {
      bomFile = await mfg.getBomFile('BOM_live', 'xlsx');
    } catch (_err) {
      bomFile = null;
    }
    if (!bomFile) {
      try {
        bomFile = await mfg.getBomFile('BOM_live', 'csv');
        if (bomFile) bomFilename = 'BOM_live.csv';
      } catch (_err2) {
        bomFile = null;
      }
    }
  }

  let cplFile = null;
  const cplFilename = 'PickAndPlace_live.csv';
  if (typeof mfg.getPickAndPlaceFile === 'function') {
    try {
      cplFile = await mfg.getPickAndPlaceFile('PickAndPlace_live', 'csv');
    } catch (_err) {
      cplFile = null;
    }
  }

  const projectPath = String(opts.projectPath || opts.project_path || '').trim();
  let epcb2Source = null;
  if (!projectPath && eda.sys_FileManager && typeof eda.sys_FileManager.getDocumentSource === 'function') {
    epcb2Source = await eda.sys_FileManager.getDocumentSource();
  }

  const bundle = {
    variant: String(opts.variant || 'default').trim() || 'default',
    strict: Boolean(opts.strict),
    overlay_format: String(opts.overlayFormat || opts.overlay_format || 'png'),
    gerber_zip_b64: await _arrayBufferToBase64(gerberFile),
  };
  if (projectPath) {
    bundle.project_path = projectPath;
  } else if (epcb2Source) {
    bundle.epcb2_source = String(epcb2Source);
  }
  if (bomFile) {
    bundle.bom_filename = (bomFile && bomFile.name) ? String(bomFile.name) : bomFilename;
    bundle.bom_b64 = await _arrayBufferToBase64(bomFile);
  }
  if (cplFile) {
    bundle.cpl_filename = (cplFile && cplFile.name) ? String(cplFile.name) : cplFilename;
    bundle.cpl_b64 = await _arrayBufferToBase64(cplFile);
  }
  return bundle;
}

async function verifyCurrentPcbLive(options) {
  ensureRpcServices();
  const opts = options || {};
  const bridgeUrl = _normalizeBridgeUrl(opts.bridgeUrl || opts.bridge_url);
  const bundle = await exportLiveBundle(opts);
  const resp = await _bridgeFetchJson(bridgeUrl + '/verify-live', {
    method: 'POST',
    body: bundle,
  });
  const normalized = _publishLoadedReport(resp.report);
  if (opts.autoOpenPanel !== false) {
    await openVerifyPanel();
  }
  return normalized;
}

async function verifyExternalPackage(params) {
  ensureRpcServices();
  const opts = params || {};
  const bridgeUrl = _normalizeBridgeUrl(opts.bridgeUrl || opts.bridge_url);
  const resp = await _bridgeFetchJson(bridgeUrl + '/verify', {
    method: 'POST',
    body: {
      project_path: opts.projectPath || opts.project_path,
      package_path: opts.packagePath || opts.package_path,
      variant: String(opts.variant || 'default'),
      strict: Boolean(opts.strict),
      overlay_format: String(opts.overlayFormat || opts.overlay_format || 'png'),
    },
  });
  return _publishLoadedReport(resp.report);
}

async function listVariantsViaBridge(params) {
  const opts = params || {};
  const bridgeUrl = _normalizeBridgeUrl(opts.bridgeUrl || opts.bridge_url);
  return await _bridgeFetchJson(bridgeUrl + '/variants', {
    method: 'POST',
    body: { project_path: opts.projectPath || opts.project_path },
  });
}

async function syncFromBridge(bridgeUrl) {
  const baseUrl = _normalizeBridgeUrl(bridgeUrl);
  const payload = await _bridgeFetchJson(baseUrl + '/report/findings', { method: 'GET' });
  return _publishLoadedReport(payload);
}

async function pollBridgeEventsOnce(bridgeUrl, waitSec, signal) {
  if (signal && signal.aborted) {
    return { ok: false, aborted: true, seq: bridgeEventSeq, handledCount: 0 };
  }
  const baseUrl = _normalizeBridgeUrl(bridgeUrl);
  const wait = Number.isFinite(Number(waitSec)) ? Number(waitSec) : 0;
  const data = await _bridgeFetchJson(
    baseUrl + '/events?since=' + bridgeEventSeq + '&wait=' + wait + '&client=eext',
    { method: 'GET', signal }
  );
  if (signal && signal.aborted) {
    return { ok: false, aborted: true, seq: bridgeEventSeq, handledCount: 0 };
  }
  bridgeConnected = true;
  let handledCount = 0;
  const events = Array.isArray(data.events) ? data.events : [];
  for (const ev of events) {
    const evSeq = Number(ev.seq || 0);
    if (evSeq > bridgeEventSeq) bridgeEventSeq = evSeq;
    const evType = String(ev.type || '');
    const evPayload = ev.payload || {};
    if (evType === 'report_updated') {
      try {
        await syncFromBridge(baseUrl);
      } catch (_err) {
        // Ignore transient sync failure
      }
      handledCount += 1;
    } else if (evType === 'locate' && evPayload.finding) {
      const locRes = await locateFindingOnCanvas(evPayload.finding);
      await _bridgeFetchJson(baseUrl + '/events/ack', {
        method: 'POST',
        body: { seq: evSeq, result: locRes },
      });
      if (typeof eda !== 'undefined' && eda.sys_MessageBus && typeof eda.sys_MessageBus.publish === 'function') {
        eda.sys_MessageBus.publish(TOPIC_BRIDGE_EVENT, { type: 'locate', seq: evSeq, finding_id: locRes.findingId });
      }
      handledCount += 1;
    } else if (evType === 'clear') {
      const clrRes = await clearHighlights();
      await _bridgeFetchJson(baseUrl + '/events/ack', {
        method: 'POST',
        body: { seq: evSeq, result: clrRes },
      });
      handledCount += 1;
    }
  }
  if (Number(data.seq || 0) > bridgeEventSeq) {
    bridgeEventSeq = Number(data.seq);
  }
  _publishBridgeState();
  return { ok: true, seq: bridgeEventSeq, handledCount };
}

function stopBridgeEventLoop() {
  bridgeLoopEpoch += 1;
  bridgeLoopRunning = false;
  bridgeConnected = false;
  if (activePollAbortController) {
    try {
      activePollAbortController.abort();
    } catch (_err) {
      // Ignore abort errors
    }
    activePollAbortController = null;
  }
  return _publishBridgeState();
}

function startBridgeEventLoop(bridgeUrl) {
  activeBridgeUrl = _normalizeBridgeUrl(bridgeUrl);
  if (bridgeLoopRunning) return getBridgeState();
  const myEpoch = ++bridgeLoopEpoch;
  bridgeLoopRunning = true;
  _publishBridgeState();

  (async () => {
    while (bridgeLoopRunning && myEpoch === bridgeLoopEpoch) {
      const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
      activePollAbortController = ctrl;
      try {
        await pollBridgeEventsOnce(activeBridgeUrl, 10, ctrl ? ctrl.signal : undefined);
      } catch (_err) {
        if (!bridgeLoopRunning || myEpoch !== bridgeLoopEpoch) break;
        bridgeConnected = false;
        _publishBridgeState();
        await new Promise((resolve) => setTimeout(resolve, 2000));
      } finally {
        if (activePollAbortController === ctrl) {
          activePollAbortController = null;
        }
      }
      if (!bridgeLoopRunning || myEpoch !== bridgeLoopEpoch) break;
    }
  })();
  return getBridgeState();
}

async function toggleBridgeLink(bridgeUrl) {
  ensureRpcServices();
  if (bridgeLoopRunning) {
    const state = stopBridgeEventLoop();
    if (typeof eda !== 'undefined' && eda.sys_Message && typeof eda.sys_Message.showToastMessage === 'function') {
      eda.sys_Message.showToastMessage('jlc-fab-verify Live AI Bridge stopped.', 'info', 2500);
    }
    return state;
  }
  const state = startBridgeEventLoop(bridgeUrl);
  if (typeof eda !== 'undefined' && eda.sys_Message && typeof eda.sys_Message.showToastMessage === 'function') {
    eda.sys_Message.showToastMessage('jlc-fab-verify Live AI Bridge linked: ' + activeBridgeUrl, 'info', 2500);
  }
  return state;
}

function ensureRpcServices() {
  if (rpcRegistered || typeof eda === 'undefined') return;
  if (!eda.sys_MessageBus || typeof eda.sys_MessageBus.rpcService !== 'function') return;
  rpcRegistered = true;

  eda.sys_MessageBus.rpcService(RPC_LOCATE, async (finding) => locateFindingOnCanvas(finding));
  eda.sys_MessageBus.rpcService(RPC_CLEAR, async () => clearHighlights());
  eda.sys_MessageBus.rpcService(RPC_GET_LAST, async () => lastNormalizedReport);
  eda.sys_MessageBus.rpcService(RPC_LOAD_FILE, async () => loadFindingsFile(false));
  eda.sys_MessageBus.rpcService(RPC_PICK_PROJECT, async () => pickProjectPath());
  eda.sys_MessageBus.rpcService(RPC_PICK_PACKAGE, async () => pickPackagePath());
  eda.sys_MessageBus.rpcService(RPC_GET_CONTEXT, async () => getCurrentProjectContext());
  eda.sys_MessageBus.rpcService(RPC_VERIFY_LIVE, async (opts) =>
    verifyCurrentPcbLive(Object.assign({ autoOpenPanel: false }, opts || {}))
  );
  eda.sys_MessageBus.rpcService(RPC_VERIFY_EXT, async (opts) => verifyExternalPackage(opts));
  eda.sys_MessageBus.rpcService(RPC_LIST_VARIANTS, async (opts) => listVariantsViaBridge(opts));
  eda.sys_MessageBus.rpcService(RPC_SYNC_BRIDGE, async (opts) => syncFromBridge(opts && opts.bridgeUrl));
  eda.sys_MessageBus.rpcService(RPC_TOGGLE_BRIDGE, async (opts) => toggleBridgeLink(opts && opts.bridgeUrl));
  eda.sys_MessageBus.rpcService(RPC_GET_BRIDGE_STATE, async () => getBridgeState());
  eda.sys_MessageBus.rpcService(RPC_POLL_ONCE, async (opts) =>
    pollBridgeEventsOnce(opts && opts.bridgeUrl, opts && opts.waitSec)
  );
}

async function openVerifyPanel() {
  ensureRpcServices();
  if (typeof eda !== 'undefined' && eda.sys_IFrame && typeof eda.sys_IFrame.openIFrame === 'function') {
    return await eda.sys_IFrame.openIFrame(
      '/iframe/index.html',
      620,
      780,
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
  const picked = await eda.sys_FileSystem.openReadFileDialog(['json'], false);
  const file = Array.isArray(picked) ? picked[0] : picked;
  if (!file) return null;
  const text = await file.text();
  const parsed = JSON.parse(text);
  const normalized = _publishLoadedReport(parsed);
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
exports.pickProjectPath = pickProjectPath;
exports.pickPackagePath = pickPackagePath;
exports.getCurrentProjectContext = getCurrentProjectContext;
exports.exportLiveBundle = exportLiveBundle;
exports.verifyCurrentPcbLive = verifyCurrentPcbLive;
exports.verifyExternalPackage = verifyExternalPackage;
exports.listVariantsViaBridge = listVariantsViaBridge;
exports.syncFromBridge = syncFromBridge;
exports.pollBridgeEventsOnce = pollBridgeEventsOnce;
exports.startBridgeEventLoop = startBridgeEventLoop;
exports.stopBridgeEventLoop = stopBridgeEventLoop;
exports.toggleBridgeLink = toggleBridgeLink;
exports.getBridgeState = getBridgeState;
