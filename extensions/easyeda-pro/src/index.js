var edaEsbuildExportName = (() => {
  'use strict';

  const MM_TO_MIL = 1.0 / 0.0254;
  const PANEL_ID = 'jlc_fab_verify_inspector_panel';
  const DEFAULT_BRIDGE_URL = 'http://127.0.0.1:49635';
  const BRIDGE_CANDIDATE_PORTS = [49635, 39635, 29635, 19635, 49636, 49637];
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
  const RPC_VERIFY_QUICK_OFFLINE = 'jlc_fab_verify.verifyQuickOffline';
  const RPC_VERIFY_EXT = 'jlc_fab_verify.verifyExternal';
  const RPC_LIST_VARIANTS = 'jlc_fab_verify.listVariants';
  const RPC_SYNC_BRIDGE = 'jlc_fab_verify.syncBridge';
  const RPC_GET_BRIDGE_HEALTH = 'jlc_fab_verify.getBridgeHealth';
  const RPC_TOGGLE_BRIDGE = 'jlc_fab_verify.toggleBridgeLink';
  const RPC_GET_BRIDGE_STATE = 'jlc_fab_verify.getBridgeState';
  const RPC_POLL_ONCE = 'jlc_fab_verify.pollBridgeOnce';
  const RPC_FETCH_CROP = 'jlc_fab_verify.fetchCropDataUri';
  const RPC_OPEN_REPORT = 'jlc_fab_verify.openInteractiveReport';
  const RPC_GET_BADGE = 'jlc_fab_verify.getEnigBadge';
  const RPC_FORGE_BADGE = 'jlc_fab_verify.forgeEnigBadge';
  const RPC_SET_BADGE_THEME = 'jlc_fab_verify.setEnigTheme';
  const TOPIC_REPORT_LOADED = 'jlc_fab_verify.reportLoaded';
  const TOPIC_BRIDGE_STATE = 'jlc_fab_verify.bridgeState';
  const TOPIC_BRIDGE_EVENT = 'jlc_fab_verify.bridgeEvent';

  let lastNormalizedReport = null;
  let reportPanelSeq = 0;
  let rpcRegistered = false;
  let bridgeLoopRunning = false;
  let bridgeLoopEpoch = 0;
  let activePollAbortController = null;
  let bridgeEventSeq = 0;
  let bridgeInstanceId = '';
  let activeBridgeUrl = DEFAULT_BRIDGE_URL;
  let bridgeConnected = false;
  let userManuallyDisabledBridge = false;
  let autoConnectPromise = null;

  function _r3(val) {
    const num = Math.round(Number(val || 0) * 1000) / 1000;
    return Object.is(num, -0) ? 0 : num;
  }

  function _toast(msg, type, sec) {
    try {
      if (typeof eda !== 'undefined' && eda.sys_Message && typeof eda.sys_Message.showToastMessage === 'function') {
        const dur = Number.isFinite(Number(sec)) ? Math.max(1, Math.min(15, Number(sec))) : 4;
        eda.sys_Message.showToastMessage(String(msg || ''), type || 'info', dur);
      }
    } catch (_err) {
      // Ignore toast failure
    }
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
      throw new Error('报告 JSON 必须是一个对象。');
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
            finding_tier: loc.finding_tier || grp.finding_tier || undefined,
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
        alignment: rawJson.alignment || (board.max_residual_mm !== undefined ? {
          passed: board.alignment_passed !== false,
          max_residual_mm: Number(board.max_residual_mm || 0),
          scale_factor: Number(board.scale_factor || 1),
        } : null),
        degraded_checks: Array.isArray(rawJson.degraded_checks) ? rawJson.degraded_checks : [],
        advisory_count: Number.isFinite(Number(rawJson.advisory_count)) ? Number(rawJson.advisory_count) : undefined,
        run_diff: rawJson.run_diff && typeof rawJson.run_diff === 'object' ? rawJson.run_diff : null,
        zh_summary: typeof rawJson.zh_summary === 'string' ? rawJson.zh_summary : '',
        board_summary: rawJson.board_summary && typeof rawJson.board_summary === 'object' ? rawJson.board_summary : null,
        report_html_available: Boolean(rawJson.report_html_available),
        report_html_url: typeof rawJson.report_html_url === 'string' ? rawJson.report_html_url : null,
        runtime_ms: Number.isFinite(Number(rawJson.runtime_ms)) ? Number(rawJson.runtime_ms) : null,
        peak_memory_mb: Number.isFinite(Number(rawJson.peak_memory_mb)) ? Number(rawJson.peak_memory_mb) : null,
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
      const runtimeVal = rawJson.runtime_ms !== undefined && rawJson.runtime_ms !== null
        ? rawJson.runtime_ms
        : summary.runtime_ms;
      const peakMemVal = rawJson.peak_memory_mb !== undefined && rawJson.peak_memory_mb !== null
        ? rawJson.peak_memory_mb
        : summary.peak_memory_mb;
      return {
        source_type: rawJson.source_type || 'verify_findings',
        source_mode: rawJson.source_mode || 'static',
        status: String(summary.status || rawJson.status || (items.length ? 'fail' : 'pass')),
        variant: String(rawJson.variant || 'default'),
        layer_count: Number(rawJson.layer_count || 2),
        alignment: rawJson.alignment || null,
        report_dir: rawJson.report_dir || null,
        report_rev: Number.isFinite(Number(rawJson.report_rev)) ? Number(rawJson.report_rev) : null,
        ai_fix_prompt: rawJson.ai_fix_prompt || '',
        degraded_checks: Array.isArray(rawJson.degraded_checks)
          ? rawJson.degraded_checks
          : (Array.isArray(summary.degraded_checks) ? summary.degraded_checks : []),
        zh_summary: typeof rawJson.zh_summary === 'string' ? rawJson.zh_summary : '',
        advisory_count: Number.isFinite(Number(rawJson.advisory_count)) ? Number(rawJson.advisory_count) : undefined,
        run_diff: rawJson.run_diff && typeof rawJson.run_diff === 'object' ? rawJson.run_diff : null,
        live_truth_diagnostics: rawJson.live_truth_diagnostics || null,
        board_summary: rawJson.board_summary && typeof rawJson.board_summary === 'object' ? rawJson.board_summary : null,
        report_html_available: Boolean(rawJson.report_html_available),
        report_html_url: typeof rawJson.report_html_url === 'string' ? rawJson.report_html_url : null,
        runtime_ms: Number.isFinite(Number(runtimeVal)) ? Number(runtimeVal) : null,
        peak_memory_mb: Number.isFinite(Number(peakMemVal)) ? Number(peakMemVal) : null,
        counts: Object.assign(
          { fatal: 0, error: 0, warn: 0, total: items.length },
          summary.counts_by_severity || rawJson.counts || {}
        ),
        findings: items,
      };
    }

    throw new Error('无法识别的 JSON 报告结构：需要 verify_findings.json 或 agent_report.json。');
  }

  async function clearHighlights(silent) {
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
    if (silent !== true) {
      _toast('FabVerify：已清除画布校验高亮与指示标记。', 'info', 3);
    }
    return res;
  }

  async function locateFindingOnCanvas(finding) {
    if (typeof eda === 'undefined') {
      throw new Error('当前环境未检测到 EasyEDA `eda` 运行时。');
    }
    const geom = (finding && finding.mil_geometry) || findingToMilGeometry(finding || {});
    const designators = Array.isArray(finding && finding.designators) ? finding.designators : [];
    const netNames = Array.isArray(finding && finding.net_names) ? finding.net_names : [];
    const rawIds = extractRawPrimitiveIds(finding && finding.pcb_primitive_ids);
    const sev = String((finding && finding.severity) || 'error').toLowerCase();
    const fid = String((finding && finding.finding_id) || 'F-0000');
    const checkType = String((finding && finding.check_type) || '');

    await clearHighlights(true);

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

    _toast(
      'FabVerify [' + fid + '] ' + checkType + ' @ (' + geom.x_mm + ', ' + geom.y_mm + ') mm',
      'info',
      4
    );

    return result;
  }

  async function highlightTargetsOnCanvas(payload) {
    if (typeof eda === 'undefined') {
      throw new Error('当前环境未检测到 EasyEDA `eda` 运行时。');
    }
    const spec = payload && typeof payload === 'object' ? payload : {};
    const designators = Array.isArray(spec.designators)
      ? spec.designators.map((d) => String(d || '').trim()).filter(Boolean)
      : [];
    const netNames = Array.isArray(spec.net_names)
      ? spec.net_names.map((n) => String(n || '').trim()).filter(Boolean)
      : [];
    const hasCoords = Boolean(spec.has_coords && spec.mil_geometry);
    const label = String(spec.label || '').trim();

    await clearHighlights(true);

    const result = {
      ok: true,
      readOnly: true,
      designators,
      netNames,
      selectedPrimitiveIds: [],
      highlightedNets: [],
      markerCreated: false,
      zoomed: false,
      milGeometry: hasCoords ? spec.mil_geometry : null,
      errors: [],
    };

    const targetIds = new Set();
    const matchedMilPoints = [];
    try {
      if (designators.length > 0 && eda.pcb_PrimitiveComponent && typeof eda.pcb_PrimitiveComponent.getAll === 'function') {
        const wanted = new Set(designators.map((d) => d.toUpperCase()));
        const comps = await eda.pcb_PrimitiveComponent.getAll();
        if (Array.isArray(comps)) {
          for (const comp of comps) {
            const des = _getVal(comp, 'getState_Designator', ['designator', 'name']);
            if (des && wanted.has(String(des).trim().toUpperCase())) {
              const pid = _getVal(comp, 'getState_PrimitiveId', ['primitiveId', 'id']);
              if (pid) targetIds.add(String(pid));
              const cx = Number(_getVal(comp, 'getState_X', ['x']));
              const cy = Number(_getVal(comp, 'getState_Y', ['y']));
              if (Number.isFinite(cx) && Number.isFinite(cy)) {
                matchedMilPoints.push([cx, cy]);
              }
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
          const ok = await eda.pcb_Net.highlightNet(netName);
          if (ok) result.highlightedNets.push(netName);
        }
      }
    } catch (err) {
      result.errors.push('highlightNet: ' + String(err));
    }

    let geom = hasCoords ? spec.mil_geometry : null;
    if (!geom && matchedMilPoints.length > 0) {
      const xs = matchedMilPoints.map((p) => p[0]);
      const ys = matchedMilPoints.map((p) => p[1]);
      const minX = Math.min.apply(null, xs);
      const maxX = Math.max.apply(null, xs);
      const minY = Math.min.apply(null, ys);
      const maxY = Math.max.apply(null, ys);
      const cxMil = _r3((minX + maxX) * 0.5);
      const cyMil = _r3((minY + maxY) * 0.5);
      const padX = Math.max(90.0, (maxX - minX) * 0.5);
      const padY = Math.max(90.0, (maxY - minY) * 0.5);
      geom = {
        x_mil: cxMil,
        y_mil: cyMil,
        bbox_mil: [_r3(minX - 20), _r3(minY - 20), _r3(maxX + 20), _r3(maxY + 20)],
        zoom_region_mil: {
          left: _r3(minX - padX),
          right: _r3(maxX + padX),
          top: _r3(maxY + padY),
          bottom: _r3(minY - padY),
        },
      };
      result.milGeometry = geom;
    }

    if (geom && eda.dmt_EditorControl && typeof eda.dmt_EditorControl.generateIndicatorMarkers === 'function') {
      try {
        const b = geom.bbox_mil;
        const color = { r: 56, g: 189, b: 248, alpha: 0.95 };
        const markers = [
          { type: 'rectangle', left: b[0] - 12, right: b[2] + 12, top: b[3] + 12, bottom: b[1] - 12 },
          { type: 'circle', x: geom.x_mil, y: geom.y_mil, r: 18 },
        ];
        result.markerCreated = Boolean(
          await eda.dmt_EditorControl.generateIndicatorMarkers(markers, color, 3, false)
        );
      } catch (err) {
        result.errors.push('generateIndicatorMarkers: ' + String(err));
      }
    }

    if (geom && eda.dmt_EditorControl) {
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

    const refParts = [].concat(designators.slice(0, 4), netNames.slice(0, 4));
    const targetDesc = label || (refParts.length > 0 ? refParts.join(', ') : (hasCoords ? ('(' + geom.x_mm + ', ' + geom.y_mm + ') mm') : '目标区域'));
    _toast('🤖 AI 已在画布高亮定位：' + targetDesc, 'info', 4);
    return result;
  }

  function _normalizeBridgeUrl(rawUrl) {
    const explicit = typeof rawUrl === 'string' ? rawUrl.trim() : '';
    const cleaned = (explicit || activeBridgeUrl || DEFAULT_BRIDGE_URL).trim().replace(/\/+$/, '');
    if (!/^http:\/\/(127\.0\.0\.1|localhost)(:\d{1,5})?$/i.test(cleaned)) {
      throw new Error('伴侣服务地址仅允许本机回环 http://127.0.0.1 或 http://localhost。');
    }
    return cleaned;
  }

  async function _arrayBufferToBase64(data) {
    if (!data) return '';
    let ab = data;
    if (typeof data.arrayBuffer === 'function') {
      ab = await data.arrayBuffer();
    } else if (typeof FileReader === 'function' && typeof Blob !== 'undefined' && data instanceof Blob) {
      ab = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(reader.error || new Error('FileReader failed'));
        reader.readAsArrayBuffer(data);
      });
    } else if (ArrayBuffer.isView(data)) {
      ab = data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
    }
    const bytes = new Uint8Array(ab);
    if (typeof Buffer !== 'undefined') {
      return Buffer.from(bytes).toString('base64');
    }
    let binary = '';
    const chunkSize = 0x4000;
    for (let i = 0; i < bytes.length; i += chunkSize) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
    }
    return btoa(binary);
  }

  const _EMPTY_BODY_ERR_RE = new RegExp(
    "Provide 'project_path', 'epcb2_source', or 'project_zip_b64'|" +
    "Both 'project_path' and 'package_path' are required|" +
    "project_path is required|" +
    "Provide either 'finding' object or 'finding_id'|" +
    "Empty request body",
    'i'
  );

  async function _sendRequest(url, method, payload, reqHeaders, signal, useDirectFetch) {
    if (!useDirectFetch && typeof eda !== 'undefined' && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function') {
      return await eda.sys_ClientUrl.request(url, method, payload, { headers: reqHeaders });
    }
    if (typeof fetch === 'function') {
      const fetchOpts = { method, headers: reqHeaders };
      if (payload !== undefined) fetchOpts.body = payload;
      if (signal) fetchOpts.signal = signal;
      return await fetch(url, fetchOpts);
    }
    throw new Error('当前环境缺少 eda.sys_ClientUrl.request 与 fetch 网络接口。');
  }

  function _formatBridgeNetworkError(url, err) {
    const msg = String(err && err.message ? err.message : err);
    if (/external|interaction|permission|allow|外部交互|权限/i.test(msg)) {
      const permErr = new Error(
        '访问本地伴侣服务被阻止：请在「扩展管理器 -> 已安装 -> 配置」中勾选「允许外部交互」。(' + msg + ')'
      );
      permErr.isBridgeOffline = true;
      return permErr;
    }
    const connErr = new Error(
      '无法连接本地伴侣服务 (' + url + ')：请确认已运行 jlc-verify-bridge.exe（或 jlc-verify-bridge serve），且扩展已勾选「允许外部交互」。(' + msg + ')'
    );
    connErr.isBridgeOffline = true;
    return connErr;
  }

  function _isBridgeOfflineFailure(err) {
    return Boolean(
      err &&
      (err.isBridgeOffline ||
        err.isEmptyServerError ||
        /无法连接|伴侣服务|ECONNREFUSED|Failed to fetch|NetworkError|外部交互|权限|返回异常响应|返回空响应/i.test(
          String(err.message || err)
        ))
    );
  }

  function _isValidBridgeHealth(data) {
    return Boolean(
      data &&
      typeof data === 'object' &&
      data.ok === true &&
      data.service === 'jlc-verify-bridge'
    );
  }

  function _candidateBridgeUrls(rawUrl) {
    const primary = _normalizeBridgeUrl(rawUrl);
    const m = /^http:\/\/(127\.0\.0\.1|localhost)(?::(\d{1,5}))?$/i.exec(primary);
    const host = m ? m[1] : '127.0.0.1';
    const port = m && m[2] ? Number(m[2]) : 80;
    const explicit = typeof rawUrl === 'string' && rawUrl.trim().length > 0;
    if (explicit && !BRIDGE_CANDIDATE_PORTS.includes(port)) {
      return [primary];
    }
    const out = [primary];
    for (const p of BRIDGE_CANDIDATE_PORTS) {
      const cand = 'http://' + host + ':' + String(p);
      if (!out.includes(cand)) out.push(cand);
    }
    return out;
  }

  async function _probeSingleBridgeHealth(baseUrl, timeoutMs) {
    const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => {
      try {
        ctrl.abort();
      } catch (_err) {
        // Ignore abort errors
      }
    }, Number(timeoutMs) || 1800) : null;
    try {
      const data = await _bridgeFetchJson(baseUrl + '/health?probe_gateway=0', {
        method: 'GET',
        signal: ctrl ? ctrl.signal : undefined,
      });
      if (_isValidBridgeHealth(data)) {
        return { bridgeUrl: baseUrl, health: data };
      }
      throw new Error('Not a jlc-verify-bridge service');
    } finally {
      if (timer !== null) clearTimeout(timer);
    }
  }

  function _firstHealthyProbe(urls, timeoutMs) {
    return new Promise((resolve) => {
      if (!urls || urls.length === 0) {
        resolve(null);
        return;
      }
      let settled = false;
      let remaining = urls.length;
      urls.forEach((u) => {
        _probeSingleBridgeHealth(u, timeoutMs).then(
          (res) => {
            if (!settled) {
              settled = true;
              resolve(res);
            }
          },
          () => {
            remaining -= 1;
            if (!settled && remaining <= 0) {
              resolve(null);
            }
          }
        );
      });
    });
  }

  async function discoverBridgeUrl(rawUrl) {
    const candidates = _candidateBridgeUrls(rawUrl);
    let firstErr = null;
    try {
      const first = await _probeSingleBridgeHealth(candidates[0], 1800);
      if (first.bridgeUrl !== activeBridgeUrl) {
        activeBridgeUrl = first.bridgeUrl;
        _publishBridgeState();
      }
      return first;
    } catch (err) {
      firstErr = err;
    }
    if (candidates.length > 1 && _isBridgeOfflineFailure(firstErr)) {
      const found = await _firstHealthyProbe(candidates.slice(1), 1500);
      if (found) {
        if (found.bridgeUrl !== activeBridgeUrl) {
          activeBridgeUrl = found.bridgeUrl;
          _publishBridgeState();
        }
        return found;
      }
    }
    throw firstErr || _formatBridgeNetworkError(candidates[0], new Error('no bridge reachable'));
  }

  async function _callWithBridgeDiscovery(rawUrl, fn) {
    const primary = _normalizeBridgeUrl(rawUrl);
    try {
      return await fn(primary);
    } catch (err) {
      if (_isBridgeOfflineFailure(err) && _candidateBridgeUrls(rawUrl).length > 1) {
        let found = null;
        try {
          found = await discoverBridgeUrl(rawUrl);
        } catch (_discErr) {
          found = null;
        }
        if (found && found.bridgeUrl && found.bridgeUrl !== primary) {
          return await fn(found.bridgeUrl);
        }
      }
      throw err;
    }
  }

  async function _parseBridgeResponse(resp, url, responseType) {
    if (!resp) {
      const err = _formatBridgeNetworkError(url, new Error('empty response object'));
      err.httpStatus = 0;
      err.isBridgeOffline = true;
      throw err;
    }
    const rawStatus = Number(resp.status);
    if (!Number.isFinite(rawStatus) || rawStatus <= 0) {
      if (resp.ok === false || !Number.isFinite(rawStatus) || rawStatus === 0) {
        const err = _formatBridgeNetworkError(url, new Error('status=' + String(resp.status)));
        err.httpStatus = 0;
        err.isBridgeOffline = true;
        throw err;
      }
    }
    const status = Number.isFinite(rawStatus) && rawStatus > 0 ? rawStatus : 200;
    if (responseType === 'arraybuffer') {
      if (resp.ok === false || status >= 400) {
        if (status >= 500) {
          const err = new Error(
            '无法连接本地伴侣服务 (' + url + ')，返回空响应 (HTTP ' + status + ')：请先双击运行 jlc-verify-bridge.exe（双击后自动常驻右下角系统托盘），同时确认扩展配置已勾选「允许外部交互」。'
          );
          err.httpStatus = status;
          err.isEmptyServerError = true;
          err.isBridgeOffline = true;
          throw err;
        }
        throw new Error('HTTP ' + status);
      }
      if (typeof resp.arrayBuffer === 'function') {
        return await resp.arrayBuffer();
      }
      throw new Error('无法读取二进制响应体 (arrayBuffer 不可用)。');
    }

    let text = '';
    try {
      text = typeof resp.text === 'function'
        ? await resp.text()
        : JSON.stringify(typeof resp.json === 'function' ? await resp.json() : resp);
    } catch (_readErr) {
      text = '';
    }
    let parsedJson = null;
    let parsed = {};
    if (text && text.trim()) {
      try {
        const candidate = JSON.parse(text);
        if (candidate && typeof candidate === 'object' && !Array.isArray(candidate)) {
          parsedJson = candidate;
          parsed = candidate;
        } else {
          parsed = { ok: false, error: text };
        }
      } catch (_err) {
        parsed = { ok: false, error: text };
      }
    }
    const isGenuineBridgeJsonError = Boolean(
      parsedJson &&
      parsedJson.ok === false &&
      typeof parsedJson.error === 'string' &&
      parsedJson.error.trim()
    );
    if (resp.ok === false || status >= 400) {
      if (status >= 500 && !isGenuineBridgeJsonError) {
        const snippet = String(text || '').replace(/\s+/g, ' ').trim().slice(0, 80);
        const err = new Error(
          '无法连接本地伴侣服务 (' + url + ')，返回异常响应 (HTTP ' + status +
          (snippet ? ': ' + snippet : '') +
          ')：请先双击运行 jlc-verify-bridge.exe（双击后自动常驻右下角系统托盘），同时确认扩展配置已勾选「允许外部交互」。'
        );
        err.httpStatus = status;
        err.isEmptyServerError = true;
        err.isBridgeOffline = true;
        throw err;
      }
      const err = new Error(parsed.error || ('HTTP ' + status));
      err.httpStatus = status;
      err.bridgeCode = parsed.code || '';
      if (parsed && parsed.badge) {
        err.badge = parsed.badge;
      }
      throw err;
    }
    return parsed;
  }

  async function _bridgeFetchJson(url, options) {
    const opts = options || {};
    const method = String(opts.method || 'GET').toUpperCase();
    const responseType = String(opts.responseType || 'json').toLowerCase();
    const bodyStr = opts.body !== undefined && opts.body !== null
      ? (typeof opts.body === 'string' ? opts.body : JSON.stringify(opts.body))
      : undefined;
    const headers = Object.assign(
      { Accept: responseType === 'arraybuffer' ? 'image/png,*/*' : 'application/json' },
      opts.headers || {}
    );
    if (bodyStr !== undefined) {
      if (!headers['Content-Type']) {
        headers['Content-Type'] = 'application/json';
      }
      headers['X-JLC-Fab-Verify'] = '1';
    }

    const hasClientUrl = typeof eda !== 'undefined' && eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function';
    const hasFetch = typeof fetch === 'function';
    const tiers = [];
    if (bodyStr === undefined || responseType === 'arraybuffer' || !hasClientUrl) {
      tiers.push({ kind: 'default', payload: bodyStr, headers, directFetch: !hasClientUrl });
    } else {
      tiers.push({ kind: 'clientUrl-string', payload: bodyStr, headers, directFetch: false });
      if (typeof Blob !== 'undefined') {
        tiers.push({
          kind: 'clientUrl-blob',
          payloadFactory: () => new Blob([bodyStr], { type: 'application/json' }),
          headers,
          directFetch: false,
        });
      }
      if (typeof FormData !== 'undefined' && typeof Blob !== 'undefined') {
        tiers.push({
          kind: 'clientUrl-formdata',
          payloadFactory: () => {
            const fd = new FormData();
            fd.append('payload', new Blob([bodyStr], { type: 'application/json' }), 'payload.json');
            return fd;
          },
          headers: Object.assign({}, opts.headers || {}, {
            Accept: 'application/json',
            'X-JLC-Fab-Verify': '1',
          }),
          directFetch: false,
        });
      }
      if (hasFetch) {
        tiers.push({ kind: 'direct-fetch', payload: bodyStr, headers, directFetch: true });
      }
    }

    let lastErr = null;
    for (let i = 0; i < tiers.length; i += 1) {
      const tier = tiers[i];
      const hasNext = i + 1 < tiers.length;
      let resp;
      try {
        const reqPayload = tier.payloadFactory ? tier.payloadFactory() : tier.payload;
        resp = await _sendRequest(url, method, reqPayload, tier.headers, opts.signal, tier.directFetch);
      } catch (err) {
        const formatted = _formatBridgeNetworkError(url, err);
        const rawMsg = String(err && err.message ? err.message : err);
        const isConnOrPerm = /ECONNREFUSED|external|interaction|permission|allow|外部交互|权限/i.test(rawMsg);
        if (hasNext && bodyStr !== undefined && !isConnOrPerm) {
          lastErr = formatted;
          continue;
        }
        throw formatted;
      }

      try {
        return await _parseBridgeResponse(resp, url, responseType);
      } catch (err) {
        lastErr = err;
        const isEmptyBodyErr = err.bridgeCode === 'EMPTY_REQUEST_BODY' || _EMPTY_BODY_ERR_RE.test(String(err.message || ''));
        const isFormDataRejected = tier.kind === 'clientUrl-formdata' && err.httpStatus === 415;
        if (hasNext && bodyStr !== undefined && (isEmptyBodyErr || isFormDataRejected)) {
          continue;
        }
        if (!tier.directFetch && (err.isBridgeOffline || err.isEmptyServerError) && hasNext) {
          const directIdx = tiers.findIndex((t, idx) => idx > i && t.directFetch);
          if (directIdx !== -1) {
            i = directIdx - 1;
            continue;
          }
        }
        throw err;
      }
    }
    throw lastErr || new Error('本地伴侣服务请求失败。');
  }

  async function fetchCropDataUri(cropUrlOrOpts, maybeBridgeUrl) {
    let cropUrl = '';
    let bridgeUrl = maybeBridgeUrl;
    if (cropUrlOrOpts && typeof cropUrlOrOpts === 'object') {
      cropUrl = String(cropUrlOrOpts.cropUrl || cropUrlOrOpts.crop_url || '').trim();
      bridgeUrl = cropUrlOrOpts.bridgeUrl || cropUrlOrOpts.bridge_url || bridgeUrl;
    } else {
      cropUrl = String(cropUrlOrOpts || '').trim();
    }
    if (!cropUrl || !/^\/report\/crops\/[A-Za-z0-9._-]+\.png(?:\?v=\d+)?$/.test(cropUrl)) {
      throw new Error('无效的铜皮证据图路径: ' + cropUrl);
    }
    const ab = await _callWithBridgeDiscovery(bridgeUrl, (u) =>
      _bridgeFetchJson(u + cropUrl, {
        method: 'GET',
        responseType: 'arrayBuffer',
      })
    );
    const b64 = await _arrayBufferToBase64(ab);
    return 'data:image/png;base64,' + b64;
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
    reportPanelSeq += 1;
    normalized._panel_seq = reportPanelSeq;
    normalized._panel_uid = String(Date.now()) + '-' + String(reportPanelSeq);
    lastNormalizedReport = normalized;
    if (typeof eda !== 'undefined' && eda.sys_MessageBus && typeof eda.sys_MessageBus.publish === 'function') {
      eda.sys_MessageBus.publish(TOPIC_REPORT_LOADED, normalized);
    }
    return normalized;
  }

  async function pickProjectPath() {
    if (typeof eda === 'undefined' || !eda.sys_FileSystem || typeof eda.sys_FileSystem.openReadFolderPathDialog !== 'function') {
      throw new Error('eda.sys_FileSystem.openReadFolderPathDialog 不可用（需要嘉立创 EDA 专业版桌面客户端）。');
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
      throw new Error('eda.sys_FileSystem.openReadFilePathDialog 不可用（需要嘉立创 EDA 专业版桌面客户端）。');
    }
    const picked = await eda.sys_FileSystem.openReadFilePathDialog(['zip']);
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

  function _normalizeLiveTableFilename(rawName, fallbackName, expectedExt) {
    const trimmed = typeof rawName === 'string' ? rawName.trim() : '';
    if (!trimmed) return fallbackName;
    const base = trimmed.split(/[\\/]/).pop() || '';
    if (!base || base === '.' || base === '..') return fallbackName;
    if (/\.(xlsx|csv|tsv|txt)$/i.test(base)) return base;
    if (!base.includes('.')) return base + expectedExt;
    return fallbackName;
  }

  async function exportLiveBundle(options) {
    if (typeof eda === 'undefined') {
      throw new Error('当前环境未检测到 EasyEDA `eda` 运行时。');
    }
    const opts = options || {};
    const mfg = eda.pcb_ManufactureData;
    if (!mfg || typeof mfg.getGerberFile !== 'function') {
      throw new Error('eda.pcb_ManufactureData.getGerberFile 不可用，请先打开一个 PCB 文档标签页。');
    }
    const gerberFile = await mfg.getGerberFile();
    if (!gerberFile) {
      throw new Error('无法从当前 PCB 文档导出 Gerber 生产包，请确认当前已激活 PCB 画布。');
    }

    let bomFile = null;
    let bomFilename = 'BOM_live.xlsx';
    let bomExt = '.xlsx';
    if (typeof mfg.getBomFile === 'function') {
      try {
        bomFile = await mfg.getBomFile('BOM_live', 'xlsx');
      } catch (_err) {
        bomFile = null;
      }
      if (!bomFile) {
        try {
          bomFile = await mfg.getBomFile('BOM_live', 'csv');
          if (bomFile) {
            bomFilename = 'BOM_live.csv';
            bomExt = '.csv';
          }
        } catch (_err2) {
          bomFile = null;
        }
      }
    }

    let cplFile = null;
    const cplFilename = 'PickAndPlace_live.csv';
    const cplExt = '.csv';
    if (typeof mfg.getPickAndPlaceFile === 'function') {
      try {
        cplFile = await mfg.getPickAndPlaceFile('PickAndPlace_live', 'csv');
      } catch (_err) {
        cplFile = null;
      }
    }

    const variantName = String(opts.variant || 'default').trim() || 'default';
    const projectPath = String(opts.projectPath || opts.project_path || '').trim();
    let epcb2Source = null;
    let isEpcb2 = false;
    let hasFootprint = false;
    let hasDevice = false;
    let projectZipB64 = '';
    const footprintSources = [];
    let fpFirstHead = '';
    let projectFileName = '';
    let projectFileSize = 0;

    if (!projectPath && eda.sys_FileManager) {
      if (typeof eda.sys_FileManager.getDocumentSource === 'function') {
        try {
          epcb2Source = await eda.sys_FileManager.getDocumentSource();
        } catch (_err) {
          epcb2Source = null;
        }
      }
      isEpcb2 = typeof epcb2Source === 'string' && epcb2Source.includes('DOCHEAD') && epcb2Source.includes('||');
      let allFootprintsEmbedded = false;
      if (isEpcb2) {
        const embeddedFpUuids = new Set();
        const referencedFpUuids = new Set();
        let curDocType = '';
        const srcLines = epcb2Source.split(/\r?\n/);
        for (let li = 0; li < srcLines.length; li += 1) {
          const ln = srcLines[li];
          if (!ln) continue;
          if (ln.indexOf('"DOCHEAD"') !== -1 || ln.indexOf('"docType"') !== -1) {
            const dtM = /"docType"\s*:\s*"([^"]+)"/.exec(ln);
            if (dtM) {
              curDocType = String(dtM[1] || '').toUpperCase();
              if (curDocType === 'FOOTPRINT') {
                const uuM = /"uuid"\s*:\s*"([^"]+)"/.exec(ln);
                if (uuM && uuM[1]) embeddedFpUuids.add(String(uuM[1]).trim().toLowerCase());
              }
            }
          }
          if (curDocType === 'PCB' && ln.indexOf('"ATTR"') !== -1 && ln.indexOf('"Footprint"') !== -1) {
            const valM = /"key"\s*:\s*"Footprint"[^}]*"value"\s*:\s*"([^"]+)"|"value"\s*:\s*"([^"]+)"[^}]*"key"\s*:\s*"Footprint"/.exec(ln);
            const u = valM ? String(valM[1] || valM[2] || '').trim().toLowerCase() : '';
            if (u && /^[0-9a-f]{16,}$/i.test(u)) referencedFpUuids.add(u);
          }
        }
        hasFootprint = embeddedFpUuids.size > 0;
        allFootprintsEmbedded = hasFootprint && (referencedFpUuids.size === 0 || Array.from(referencedFpUuids).every((u) => embeddedFpUuids.has(u)));
      }
      hasDevice = isEpcb2 && /"docType"\s*:\s*"DEVICE"/.test(epcb2Source);

      if (isEpcb2 && !allFootprintsEmbedded && typeof eda.sys_FileManager.getDocumentFootprintSources === 'function') {
        try {
          const fpSources = await eda.sys_FileManager.getDocumentFootprintSources();
          if (Array.isArray(fpSources) && fpSources.length > 0) {
            const maxFpBytes = 40 * 1024 * 1024;
            let totalFpBytes = 0;
            for (const item of fpSources) {
              const docSrc = item && typeof item.documentSource === 'string' ? item.documentSource : '';
              if (!docSrc || !docSrc.trim()) continue;
              if (totalFpBytes + docSrc.length > maxFpBytes) break;
              totalFpBytes += docSrc.length;
              if (!fpFirstHead) {
                const firstLn = docSrc.split(/\r?\n/).find((ln) => ln.trim()) || docSrc;
                fpFirstHead = firstLn.trim().slice(0, 120);
              }
              footprintSources.push({
                footprintUuid: String((item && item.footprintUuid) || ''),
                documentSource: docSrc,
              });
            }
          }
        } catch (_err) {
          // Ignore footprint source fallback error
        }
      }

      if ((variantName !== 'default' || !isEpcb2 || !allFootprintsEmbedded || !hasDevice) &&
          typeof eda.sys_FileManager.getProjectFile === 'function') {
        let projFile = null;
        try {
          projFile = await eda.sys_FileManager.getProjectFile('live_project', undefined, 'epro2');
        } catch (_err) {
          projFile = null;
        }
        if (!projFile) {
          try {
            projFile = await eda.sys_FileManager.getProjectFile();
          } catch (_err2) {
            projFile = null;
          }
        }
        if (projFile) {
          projectFileName = typeof projFile.name === 'string' ? projFile.name : '';
          projectFileSize =
            typeof projFile.size === 'number'
              ? projFile.size
              : (typeof projFile.byteLength === 'number' ? projFile.byteLength : 0);
          try {
            projectZipB64 = await _arrayBufferToBase64(projFile);
          } catch (_err3) {
            projectZipB64 = '';
          }
        }
      }
    }

    if (!projectPath && !isEpcb2 && !projectZipB64) {
      throw new Error(
        '无法读取当前 PCB 文档源码：请确认当前处于已打开的 PCB 文档标签页，或在验证面板的“设计真值路径”中选择本地 .eprj3 工程目录。'
      );
    }

    const bundle = {
      variant: variantName,
      strict: Boolean(opts.strict),
      overlay_format: String(opts.overlayFormat || opts.overlay_format || 'png'),
      gerber_zip_b64: await _arrayBufferToBase64(gerberFile),
    };
    if (projectPath) {
      bundle.project_path = projectPath;
    } else {
      if (projectZipB64) {
        bundle.project_zip_b64 = projectZipB64;
      }
      if (footprintSources.length > 0) {
        bundle.footprint_sources = footprintSources;
      }
      if (isEpcb2) {
        bundle.epcb2_source = String(epcb2Source);
      }
      bundle.live_client_diag = {
        fp_sources_count: footprintSources.length,
        fp_first_head: fpFirstHead,
        project_file_name: projectFileName,
        project_file_size: projectFileSize,
        epcb2_len: typeof epcb2Source === 'string' ? epcb2Source.length : 0,
      };
    }
    if (bomFile) {
      const bomB64 = await _arrayBufferToBase64(bomFile);
      if (bomB64) {
        bundle.bom_filename = _normalizeLiveTableFilename(bomFile.name, bomFilename, bomExt);
        bundle.bom_b64 = bomB64;
      }
    }
    if (cplFile) {
      const cplB64 = await _arrayBufferToBase64(cplFile);
      if (cplB64) {
        bundle.cpl_filename = _normalizeLiveTableFilename(cplFile.name, cplFilename, cplExt);
        bundle.cpl_b64 = cplB64;
      }
    }
    return bundle;
  }

  function _normalizeQuickPkg(rawFp) {
    const txt = String(rawFp || '').trim().toLowerCase();
    if (!txt) return '';
    const pkgM = /(?:^|[^0-9])(0201|0402|0603|0805|1206|1210|2010|2512)(?:[^0-9]|$)/.exec(txt);
    if (pkgM) return pkgM[1];
    return txt.replace(/^(?:r|c|l|res|cap|ind)[-_]/i, '').replace(/[\s_\-]+/g, '_');
  }

  function _fmtQuickNum(v) {
    return String(Number(v).toFixed(6)).replace(/\.?0+$/, '') || '0';
  }

  function _stripQuickPower(rawTxt) {
    return String(rawTxt || '')
      .replace(/(?:^|[\s/_,;\-%])(\d+)\s*\/\s*(\d+)\s*(?:mW|W)(?![A-Za-z0-9])/gi, (full, g1, g2) => {
        const num = Number(g1), den = Number(g2);
        return (num > 0 && den > 0 && num < den) ? ' ' : full;
      })
      .replace(/(?:^|[\s/_,;\-%])\d+(?:\.\d+)?\s*(?:mW|W)(?![A-Za-z0-9])/gi, ' ');
  }

  function _extractQuickPower(rawTxt) {
    const txt = String(rawTxt || '');
    const fracRe = /(?:^|[\s/_,;\-%])(\d+)\s*\/\s*(\d+)\s*(mW|W)(?![A-Za-z0-9])/gi;
    let mf;
    while ((mf = fracRe.exec(txt)) !== null) {
      const num = Number(mf[1]), den = Number(mf[2]);
      if (num > 0 && den > 0 && num < den) {
        let vw = num / den;
        if (String(mf[3] || '').toLowerCase() === 'mw') vw *= 1e-3;
        if (vw > 0) return _fmtQuickNum(vw) + 'W';
      }
    }
    const md = /(?:^|[\s/_,;\-%])(\d+(?:\.\d+)?)\s*(mW|W)(?![A-Za-z0-9])/i.exec(txt);
    if (md) {
      let vw = Number(md[1] || 0);
      if (String(md[2] || '').toLowerCase() === 'mw') vw *= 1e-3;
      if (vw > 0) return _fmtQuickNum(vw) + 'W';
    }
    return '';
  }

  function _normalizeQuickVal(rawVal, des) {
    const rawTxt = String(rawVal || '').replace(/[μµ]/g, 'u').replace(/Ω/g, 'Ω').trim();
    const cleaned = rawTxt.replace(/\s+/g, '');
    if (!cleaned || /^(?:n\/?a|none|null|dnp|nc|tbd|\?|-|--|unknown)$/i.test(cleaned)) return '';
    const prefM = /^[A-Za-z]+/.exec(String(des || '').trim());
    const pref = prefM ? prefM[0].toUpperCase() : '';
    if (pref === 'C' || pref === 'EC' || pref === 'TC' || /^\d+(?:\.\d+)?(?:pf|nf|uf|mf|f)$/i.test(cleaned)) {
      const baseC = rawTxt
        .replace(/(?<![A-Za-z0-9])(?:C0G|NP0|NPO|X7R|X5R|X6S|X7S|X8R|Y5V|Z5U)(?![A-Za-z0-9])/gi, ' ')
        .replace(/[±+\-]?\s*\d+(?:\.\d+)?\s*%/g, ' ')
        .replace(/(?:^|[\s/_,;\-%]|(?<=[pnuµμm][fF])|(?<=[fF]))\d+(?:\.\d+)?\s*[vV](?:DC|AC)?(?![A-Za-z0-9])/gi, ' ')
        .replace(/[\s/_,;\-]+/g, '');
      const mC = /^(\d+(?:\.\d+)?)(pf|nf|uf|mf|f)$/i.exec(baseC);
      if (mC) {
        const mult = { pf: 1, nf: 1e3, uf: 1e6, mf: 1e9, f: 1e12 }[mC[2].toLowerCase()];
        const pf = Number(mC[1]) * mult;
        if (pf > 0) {
          if (pf >= 1e6) return _fmtQuickNum(pf / 1e6) + 'uF';
          if (pf >= 1e3) return _fmtQuickNum(pf / 1e3) + 'nF';
          return _fmtQuickNum(pf) + 'pF';
        }
      }
    }
    if (pref === 'R' || pref === 'RN' || pref === 'RP' || pref === 'RV') {
      const baseR = _stripQuickPower(rawTxt)
        .replace(/[±+\-]?\s*\d+(?:\.\d+)?\s*%/g, ' ')
        .replace(/(?:^|[\s/_,;\-%])\d+(?:\.\d+)?\s*[vV](?:DC|AC)?(?![A-Za-z0-9])/gi, ' ')
        .replace(/[\s/_,;\-]+/g, '');
      const mIn = /^(\d+)([rRkKmM])(\d+)$/.exec(baseR);
      let ohm = -1;
      if (mIn) {
        const mul = { r: 1, R: 1, k: 1e3, K: 1e3, m: 1e-3, M: 1e6 }[mIn[2]];
        ohm = Number(mIn[1] + '.' + mIn[3]) * mul;
      } else {
        const mS = /^(\d+(?:\.\d+)?)(mΩ|mohm|mOhm|mR|m|MΩ|Mohm|MOhm|MEG|Meg|meg|M|kΩ|KΩ|kohm|Kohm|kOhm|KOhm|k|K|Ω|ohm|Ohm|OHM|r|R|GΩ|Gohm|G|g)?$/.exec(baseR);
        if (mS) {
          const u = mS[2] || '';
          const mul = (u === 'm' || u === 'mΩ' || u === 'mohm' || u === 'mOhm' || u === 'mR') ? 1e-3
            : (u === 'k' || u === 'K' || u === 'kΩ' || u === 'KΩ' || u === 'kohm' || u === 'Kohm' || u === 'kOhm' || u === 'KOhm') ? 1e3
            : (u === 'M' || u === 'MΩ' || u === 'Mohm' || u === 'MOhm' || u === 'MEG' || u === 'Meg' || u === 'meg') ? 1e6
            : (u === 'G' || u === 'GΩ' || u === 'Gohm' || u === 'g') ? 1e9 : 1;
          ohm = Number(mS[1]) * mul;
        }
      }
      if (ohm >= 0) {
        if (ohm >= 1e6) return _fmtQuickNum(ohm / 1e6) + 'M';
        if (ohm >= 1e3) return _fmtQuickNum(ohm / 1e3) + 'k';
        return _fmtQuickNum(ohm) + 'R';
      }
    }
    return cleaned.toLowerCase();
  }

  function _extractQuickRatingKey(rawVal, pref) {
    const txt = String(rawVal || '').replace(/[μµ]/g, 'u').trim();
    let volt = '';
    let tol = '';
    let dielec = '';
    let power = '';
    if (pref === 'C' || pref === 'EC' || pref === 'TC' || pref === 'R' || pref === 'RN' || pref === 'RP' || pref === 'RV') {
      const mv = /(?:^|[\s/_,;\-%]|[pnuµμm]?[fF])(\d+(?:\.\d+)?)\s*[vV](?:DC|AC)?(?![A-Za-z0-9])/i.exec(txt);
      if (mv) volt = _fmtQuickNum(Number(mv[1])) + 'V';
    }
    if (pref === 'C' || pref === 'EC' || pref === 'TC') {
      const md = /(?<![A-Za-z0-9])(C0G|NP0|NPO|X7R|X5R|X6S|X7S|X8R|Y5V|Z5U)(?![A-Za-z0-9])/i.exec(txt);
      if (md) {
        const dUp = md[1].toUpperCase();
        dielec = (dUp === 'NP0' || dUp === 'NPO') ? 'C0G' : dUp;
      }
    }
    if (pref === 'R' || pref === 'RN' || pref === 'RP' || pref === 'RV') {
      power = _extractQuickPower(txt);
    }
    const mt = /[±+\-]?\s*(\d+(?:\.\d+)?)\s*%/.exec(txt);
    if (mt) tol = _fmtQuickNum(Number(mt[1])) + '%';
    return volt + '|' + tol + '|' + dielec + '|' + power;
  }

  function _readCompSide(comp) {
    const raw = _getVal(comp, 'getState_Layer', ['layer', 'side']);
    const s = String(raw || '').toLowerCase();
    if (s === '2' || s.includes('bot')) return 'bottom';
    return 'top';
  }

  function _readCompAttr(comp, key) {
    try {
      const other = _getVal(comp, 'getState_OtherProperty', ['otherProperty']);
      if (other && typeof other === 'object') {
        for (const k of Object.keys(other)) {
          if (String(k).trim().toLowerCase() === key.toLowerCase() && other[k] !== undefined && other[k] !== null) {
            return String(other[k]).trim();
          }
        }
      }
    } catch (_err) {
      // Ignore optional attribute fallback
    }
    return '';
  }

  async function runQuickOfflineCheck(options) {
    ensureRpcServices();
    const opts = options || {};
    if (typeof eda === 'undefined' || !eda.pcb_PrimitiveComponent || typeof eda.pcb_PrimitiveComponent.getAll !== 'function') {
      throw new Error('当前环境未检测到已打开的 PCB 文档（eda.pcb_PrimitiveComponent.getAll 不可用）。');
    }
    const t0 = Date.now();
    const rawComps = await eda.pcb_PrimitiveComponent.getAll();
    const comps = Array.isArray(rawComps) ? rawComps : [];
    const findings = [];
    let seq = 0;
    const pushFinding = (sev, checkType, rcc, side, desList, pidList, xMm, yMm, expected, actual, zhTitle, zhWhat, zhImpact, zhSteps) => {
      seq += 1;
      const item = {
        finding_id: 'Q-' + String(seq).padStart(4, '0'),
        check_type: checkType,
        root_cause_code: rcc,
        severity: sev,
        finding_tier: (rcc === 'BOM_LCSC_FORMAT_INVALID' || rcc === 'BOM_PLACEHOLDER_VALUE') ? 'advisory' : 'parity',
        layer: side || 'multi',
        designators: desList || [],
        net_names: [],
        pcb_primitive_ids: pidList || [],
        location_mm: { x: _r3(xMm), y: _r3(yMm), bbox_mm: [_r3(xMm - 1), _r3(yMm - 1), _r3(xMm + 1), _r3(yMm + 1)] },
        expected: expected,
        actual: actual,
        likely_cause: zhImpact,
        remediation_steps: zhSteps || [],
        zh_title: zhTitle,
        zh_what: zhWhat,
        zh_impact: zhImpact,
        zh_fix_steps: zhSteps || [],
      };
      item.mil_geometry = findingToMilGeometry(item);
      findings.push(item);
    };

    const lcscRe = /^C\d{4,}$/i;
    const seenDes = new Map();
    const specBuckets = new Map();
    const topDes = [];
    const botDes = [];
    const missingLcscDes = [];
    const parsedComps = [];

    for (const c of comps) {
      const des = String(_getVal(c, 'getState_Designator', ['designator', 'name']) || '').trim();
      if (!des) continue;
      const pid = String(_getVal(c, 'getState_PrimitiveId', ['primitiveId', 'id']) || '');
      const xMil = Number(_getVal(c, 'getState_X', ['x']) || 0);
      const yMil = Number(_getVal(c, 'getState_Y', ['y']) || 0);
      const xMm = _r3(xMil * 0.0254);
      const yMm = _r3(yMil * 0.0254);
      const side = _readCompSide(c);
      const fpObj = _getVal(c, 'getState_Footprint', ['footprint']);
      const fpName = String(
        (fpObj && typeof fpObj === 'object' ? (fpObj.name || fpObj.title || '') : fpObj) ||
        _readCompAttr(c, 'Footprint') ||
        ''
      ).trim();
      const val = String(
        _getVal(c, 'getState_Value', ['value']) ||
        _readCompAttr(c, 'Value') ||
        _readCompAttr(c, 'Comment') ||
        ''
      ).trim();
      const explicitSupplierPart = String(
        _readCompAttr(c, 'Supplier Part') ||
        _readCompAttr(c, 'Supplier Part Number') ||
        _readCompAttr(c, 'LCSC') ||
        _readCompAttr(c, 'LCSC Part') ||
        ''
      ).trim().toUpperCase();
      const isIgnoredVendorText = /^(lcsc|立创|立创商城|-|n\/a|none)$/i.test(explicitSupplierPart);
      const effectiveExplicit = isIgnoredVendorText ? '' : explicitSupplierPart;
      const rawSupplierId = String(
        _getVal(c, 'getState_SupplierId', ['supplierId', 'lcsc']) || ''
      ).trim().toUpperCase();
      const lcsc = effectiveExplicit || (lcscRe.test(rawSupplierId) ? rawSupplierId : '');
      const addIntoBomRaw = _readCompAttr(c, 'Add into BOM');
      const isDnp = /^(no|false|0|否)$/i.test(addIntoBomRaw);

      parsedComps.push({ des, pid, xMm, yMm, side, fpName, val, lcsc, isDnp });
      if (!isDnp) {
        if (side === 'bottom') botDes.push(des);
        else topDes.push(des);
      }

      if (!seenDes.has(des)) seenDes.set(des, []);
      seenDes.get(des).push({ pid, xMm, yMm, side });

      if (!isDnp) {
        if (!lcsc) {
          missingLcscDes.push(des);
        } else if (effectiveExplicit && !lcscRe.test(effectiveExplicit)) {
          pushFinding(
            'warn', 'bom_cpl', 'BOM_LCSC_FORMAT_INVALID', side, [des], pid ? [pid] : [], xMm, yMm,
            'Valid LCSC code matching Cxxxx',
            'Invalid Supplier Part: ' + explicitSupplierPart,
            '立创料号格式异常（' + des + '）',
            '当前器件填入的立创编号「' + explicitSupplierPart + '」不符合 C+数字 格式。',
            '导出 BOM 到嘉立创 SMT 配单时可能无法自动匹配现货。',
            ['选中该器件，在右侧属性「Supplier Part」重新填写正确的立创 Cxxxx 编号。']
          );
        }
        if (/^(\?|tbd|待定)$/i.test(val)) {
          pushFinding(
            'warn', 'bom_cpl', 'BOM_PLACEHOLDER_VALUE', side, [des], pid ? [pid] : [], xMm, yMm,
            'Concrete component value',
            'Placeholder value: ' + val,
            '器件值疑似占位符（' + des + '）',
            '器件 ' + des + ' 的值仍为「' + val + '」。',
            '可能导致贴错值或采购核对困难。',
            ['在原理图中补全正式参数值并更新到 PCB。']
          );
        }
        const prefM = /^[A-Za-z]+/.exec(des);
        const pref = prefM ? prefM[0].toUpperCase() : '';
        if ((pref === 'R' || pref === 'C' || pref === 'L') && lcscRe.test(lcsc)) {
          const vn = _normalizeQuickVal(val, des);
          const pn = _normalizeQuickPkg(fpName);
          if (vn && pn) {
            const ratingKey = _extractQuickRatingKey(val, pref);
            const key = pref + '|' + pn + '|' + vn + '|' + ratingKey;
            if (!specBuckets.has(key)) specBuckets.set(key, new Map());
            const byCode = specBuckets.get(key);
            if (!byCode.has(lcsc)) byCode.set(lcsc, []);
            byCode.get(lcsc).push({ des, pid, xMm, yMm, side, pn, vn });
          }
        }
      }
    }

    for (const [des, list] of seenDes.entries()) {
      if (list.length > 1) {
        const first = list[0];
        pushFinding(
          'error', 'bom_cpl', 'BOM_DUPLICATE_ROW', first.side, [des], list.map((x) => x.pid).filter(Boolean),
          first.xMm, first.yMm,
          'Unique designator across PCB',
          'Duplicate designator count: ' + list.length,
          '重复位号（' + des + ' ×' + list.length + '）',
          'PCB 上存在 ' + list.length + ' 颗同名位号 ' + des + '。',
          'BOM 与贴片坐标会冲突错乱，可能导致漏贴或贴错位置。',
          ['在嘉立创 EDA 中重新按顺序编号位号，确认全板唯一。']
        );
      }
    }

    const dupGroups = [];
    let extraFeeders = 0;
    for (const [specKey, byCode] of specBuckets.entries()) {
      if (byCode.size < 2) continue;
      const parts = specKey.split('|');
      const extraCnt = byCode.size - 1;
      extraFeeders += extraCnt;
      const codeNames = Array.from(byCode.keys()).sort();
      const allItems = [];
      for (const arr of byCode.values()) {
        for (const it of arr) allItems.push(it);
      }
      const first = allItems[0];
      dupGroups.push({
        prefix: parts[0],
        package: parts[1],
        value: parts[2],
        distinct_lcsc_count: byCode.size,
        extra_feeder_count: extraCnt,
        codes: codeNames.map((code) => ({
          lcsc_code: code,
          designators: byCode.get(code).map((x) => x.des),
          count: byCode.get(code).length,
        })),
      });
    }

    let detectedLayerCount = 0;
    try {
      if (eda.pcb_Layer && typeof eda.pcb_Layer.getAllLayers === 'function') {
        const layers = await eda.pcb_Layer.getAllLayers();
        if (Array.isArray(layers) && layers.length > 0) {
          const hasActiveFlag = layers.some((lay) =>
            lay && (
              (lay.layerStatus !== undefined && lay.layerStatus !== null) ||
              (lay.use !== undefined && lay.use !== null) ||
              (lay.isUsing !== undefined && lay.isUsing !== null) ||
              (lay.enabled !== undefined && lay.enabled !== null)
            )
          );
          const isLayerActive = (lay) => {
            if (!hasActiveFlag) return true;
            if (lay.use !== undefined && lay.use !== null) return Boolean(lay.use);
            if (lay.isUsing !== undefined && lay.isUsing !== null) return Boolean(lay.isUsing);
            if (lay.enabled !== undefined && lay.enabled !== null) return Boolean(lay.enabled);
            const st = lay.layerStatus;
            if (typeof st === 'boolean') return st;
            const stNum = Number(st);
            if (Number.isFinite(stNum)) return stNum === 1;
            const stStr = String(st || '').trim().toLowerCase();
            return stStr === '1' || stStr === 'use' || stStr === 'enabled' || stStr === 'active' || stStr === 'show';
          };
          const copperIds = new Set();
          for (const lay of layers) {
            if (!lay || !isLayerActive(lay)) continue;
            const name = String(lay.name || lay.layerName || '').trim().toLowerCase();
            const ltype = String(lay.type || lay.layerType || '').trim().toLowerCase();
            const idNum = Number(lay.id !== undefined ? lay.id : lay.layerId);
            if (
              name.includes('silk') || name.includes('mask') || name.includes('paste') ||
              name.includes('outline') || name.includes('mech') || name.includes('drill') ||
              name.includes('doc') || name.includes('assembly') || name.includes('丝印') ||
              name.includes('阻焊') || name.includes('钢网') || name.includes('锡膏') ||
              name.includes('板框') || name.includes('装配') || name.includes('机械')
            ) {
              continue;
            }
            const isCopper =
              ltype.includes('signal') ||
              ltype.includes('copper') ||
              ltype.includes('plane') ||
              /^(top|bottom|inner\s*\d*|l\d+)(?:layer)?$/i.test(name) ||
              (Number.isFinite(idNum) && (idNum === 1 || idNum === 2 || (idNum >= 15 && idNum <= 46)));
            if (isCopper) {
              copperIds.add(Number.isFinite(idNum) ? ('id:' + idNum) : ('name:' + name));
            }
          }
          if (copperIds.size >= 1 && copperIds.size <= 32) {
            detectedLayerCount = copperIds.size;
          }
        }
      }
    } catch (_err) {
      // Optional layer detection
    }
    const effectiveLayerCount = detectedLayerCount || 2;

    let quickBoardSize = null;
    let quickFreeOk = null;
    let quickFreeTier = null;
    let quickFreeHintZh = null;
    try {
      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      let foundOutline = false;
      const toFiniteNum = (v) => {
        if (v === null || v === undefined || typeof v === 'boolean') return NaN;
        if (typeof v === 'string' && v.trim() === '') return NaN;
        const n = Number(v);
        return Number.isFinite(n) ? n : NaN;
      };
      const extendBbox = (x, y) => {
        const xn = toFiniteNum(x);
        const yn = toFiniteNum(y);
        if (Number.isFinite(xn) && Number.isFinite(yn)) {
          minX = Math.min(minX, xn);
          maxX = Math.max(maxX, xn);
          minY = Math.min(minY, yn);
          maxY = Math.max(maxY, yn);
          foundOutline = true;
        }
      };
      const isOutlineLayer = (rawLayer) => {
        const lid = Number(rawLayer);
        if (Number.isFinite(lid) && lid === 11) return true;
        const lname = String(rawLayer || '').toLowerCase();
        return lname.includes('outline') || lname.includes('边框') || lname.includes('板框');
      };
      const consumePathCoords = (src) => {
        if (!src) return;
        if (typeof src === 'object' && !Array.isArray(src)) {
          if (typeof src.getSource === 'function') {
            try { consumePathCoords(src.getSource()); } catch (_e) {}
            return;
          }
          if (Array.isArray(src.path)) {
            consumePathCoords(src.path);
            return;
          }
          if (Array.isArray(src.points)) {
            consumePathCoords(src.points);
            return;
          }
          if (src.x !== undefined && src.y !== undefined) {
            extendBbox(src.x, src.y);
          }
          return;
        }
        if (!Array.isArray(src) || src.length === 0) return;
        if (Array.isArray(src[0])) {
          for (const sub of src) consumePathCoords(sub);
          return;
        }
        if (typeof src[0] === 'object' && src[0] !== null) {
          for (const pt of src) consumePathCoords(pt);
          return;
        }
        const head = typeof src[0] === 'string' ? src[0].toUpperCase() : '';
        if (head === 'R' && src.length >= 5) {
          const rx = toFiniteNum(src[1]), ry = toFiniteNum(src[2]);
          const rw = Math.abs(toFiniteNum(src[3])), rh = Math.abs(toFiniteNum(src[4]));
          const rawAng = src.length >= 6 ? toFiniteNum(src[5]) : 0;
          const angDeg = Number.isFinite(rawAng) ? rawAng : 0;
          if (Number.isFinite(rx) && Number.isFinite(ry) && Number.isFinite(rw) && Number.isFinite(rh)) {
            const localCorners = [[0, 0], [rw, 0], [rw, -rh], [0, -rh]];
            const rad = angDeg * Math.PI / 180;
            const cosA = Math.cos(rad), sinA = Math.sin(rad);
            for (const lc of localCorners) {
              extendBbox(rx + lc[0] * cosA - lc[1] * sinA, ry + lc[0] * sinA + lc[1] * cosA);
            }
          }
          return;
        }
        if (head === 'CIRCLE' && src.length >= 4) {
          const cx = toFiniteNum(src[1]), cy = toFiniteNum(src[2]), cr = Math.abs(toFiniteNum(src[3]));
          if (Number.isFinite(cx) && Number.isFinite(cy) && Number.isFinite(cr)) {
            extendBbox(cx - cr, cy - cr);
            extendBbox(cx + cr, cy + cr);
          }
          return;
        }
        const extendArcExtrema = (sx, sy, sweepDeg, ex, ey) => {
          extendBbox(sx, sy);
          extendBbox(ex, ey);
          const sweep = Number(sweepDeg);
          if (!Number.isFinite(sweep) || Math.abs(sweep) < 1e-3 || Math.abs(sweep) >= 359.99) return;
          const dx = ex - sx, dy = ey - sy;
          const chord = Math.hypot(dx, dy);
          if (chord < 1e-6) return;
          const halfRad = (Math.abs(sweep) * Math.PI / 180) * 0.5;
          const sinH = Math.sin(halfRad);
          if (Math.abs(sinH) < 1e-6) return;
          const radius = chord / (2 * Math.abs(sinH));
          const mx = (sx + ex) * 0.5, my = (sy + ey) * 0.5;
          const distToCenter = Math.sqrt(Math.max(0, radius * radius - (chord * 0.5) * (chord * 0.5)));
          const sgn = sweep > 0 ? 1 : -1;
          const nx = -dy / chord, ny = dx / chord;
          const sideSign = Math.abs(sweep) <= 180 ? sgn : -sgn;
          const cx = mx + sideSign * nx * distToCenter;
          const cy = my + sideSign * ny * distToCenter;
          const a0 = Math.atan2(sy - cy, sx - cx);
          const sweepRad = sweep * Math.PI / 180;
          const steps = Math.max(4, Math.ceil(Math.abs(sweep) / 15));
          for (let i = 1; i < steps; i += 1) {
            const ang = a0 + sweepRad * (i / steps);
            extendBbox(cx + radius * Math.cos(ang), cy + radius * Math.sin(ang));
          }
        };
        let idx = 0;
        let lastX = null, lastY = null;
        while (idx < src.length) {
          const tok = src[idx];
          if (typeof tok === 'string') {
            const cmd = tok.toUpperCase();
            if ((cmd === 'M' || cmd === 'L') && idx + 2 < src.length) {
              const nx = toFiniteNum(src[idx + 1]);
              const ny = toFiniteNum(src[idx + 2]);
              if (Number.isFinite(nx) && Number.isFinite(ny)) {
                lastX = nx;
                lastY = ny;
                extendBbox(lastX, lastY);
              }
              idx += 3;
              continue;
            }
            if ((cmd === 'ARC' || cmd === 'CARC') && idx + 3 < src.length) {
              const sw = toFiniteNum(src[idx + 1]);
              const ex = toFiniteNum(src[idx + 2]);
              const ey = toFiniteNum(src[idx + 3]);
              if (Number.isFinite(ex) && Number.isFinite(ey)) {
                if (lastX !== null && lastY !== null && Number.isFinite(sw)) {
                  extendArcExtrema(lastX, lastY, sw, ex, ey);
                } else {
                  extendBbox(ex, ey);
                }
                lastX = ex;
                lastY = ey;
              }
              idx += 4;
              continue;
            }
            idx += 1;
            continue;
          }
          const px = toFiniteNum(src[idx]);
          const py = idx + 1 < src.length ? toFiniteNum(src[idx + 1]) : NaN;
          if (Number.isFinite(px) && Number.isFinite(py)) {
            lastX = px;
            lastY = py;
            extendBbox(lastX, lastY);
            idx += 2;
          } else {
            idx += 1;
          }
        }
      };

      if (eda.pcb_PrimitiveLine && typeof eda.pcb_PrimitiveLine.getAll === 'function') {
        const allLines = await eda.pcb_PrimitiveLine.getAll();
        if (Array.isArray(allLines)) {
          for (const ln of allLines) {
            if (isOutlineLayer(_getVal(ln, 'getState_Layer', ['layer']))) {
              extendBbox(_getVal(ln, 'getState_StartX', ['startX']), _getVal(ln, 'getState_StartY', ['startY']));
              extendBbox(_getVal(ln, 'getState_EndX', ['endX']), _getVal(ln, 'getState_EndY', ['endY']));
            }
          }
        }
      }
      if (eda.pcb_PrimitivePolyline && typeof eda.pcb_PrimitivePolyline.getAll === 'function') {
        const allPolys = await eda.pcb_PrimitivePolyline.getAll();
        if (Array.isArray(allPolys)) {
          for (const pl of allPolys) {
            if (isOutlineLayer(_getVal(pl, 'getState_Layer', ['layer']))) {
              const polySrc = _getVal(pl, 'getState_Polygon', ['polygon', 'path']);
              consumePathCoords(polySrc);
            }
          }
        }
      }
      if (eda.pcb_PrimitiveArc && typeof eda.pcb_PrimitiveArc.getAll === 'function') {
        const allArcs = await eda.pcb_PrimitiveArc.getAll();
        if (Array.isArray(allArcs)) {
          for (const ar of allArcs) {
            if (isOutlineLayer(_getVal(ar, 'getState_Layer', ['layer']))) {
              const sx = toFiniteNum(_getVal(ar, 'getState_StartX', ['startX']));
              const sy = toFiniteNum(_getVal(ar, 'getState_StartY', ['startY']));
              const ex = toFiniteNum(_getVal(ar, 'getState_EndX', ['endX']));
              const ey = toFiniteNum(_getVal(ar, 'getState_EndY', ['endY']));
              const sweep = toFiniteNum(_getVal(ar, 'getState_ArcAngle', ['arcAngle', 'sweepAngle', 'angle']));
              const cx = toFiniteNum(_getVal(ar, 'getState_CenterX', ['centerX']));
              const cy = toFiniteNum(_getVal(ar, 'getState_CenterY', ['centerY']));
              const rad = Math.abs(toFiniteNum(_getVal(ar, 'getState_Radius', ['radius'])));
              extendBbox(sx, sy);
              extendBbox(ex, ey);
              if (Number.isFinite(sweep) && Math.abs(sweep) > 1e-3 && Number.isFinite(sx) && Number.isFinite(sy) && Number.isFinite(ex) && Number.isFinite(ey)) {
                const dx = ex - sx, dy = ey - sy;
                const chord = Math.hypot(dx, dy);
                if (chord > 1e-6) {
                  const halfRad = (Math.abs(sweep) * Math.PI / 180) * 0.5;
                  const sinH = Math.sin(halfRad);
                  if (Math.abs(sinH) > 1e-6) {
                    const rCalc = Number.isFinite(rad) && rad > 0 ? rad : chord / (2 * Math.abs(sinH));
                    const mx = (sx + ex) * 0.5, my = (sy + ey) * 0.5;
                    const distC = Math.sqrt(Math.max(0, rCalc * rCalc - (chord * 0.5) * (chord * 0.5)));
                    const nx = -dy / chord, ny = dx / chord;
                    const sideSign = (sweep > 0 ? 1 : -1) * (Math.abs(sweep) <= 180 ? 1 : -1);
                    const cX = Number.isFinite(cx) ? cx : (mx + sideSign * nx * distC);
                    const cY = Number.isFinite(cy) ? cy : (my + sideSign * ny * distC);
                    const a0 = Math.atan2(sy - cY, sx - cX);
                    const swRad = sweep * Math.PI / 180;
                    const steps = Math.max(4, Math.ceil(Math.abs(sweep) / 15));
                    for (let i = 1; i < steps; i += 1) {
                      const ang = a0 + swRad * (i / steps);
                      extendBbox(cX + rCalc * Math.cos(ang), cY + rCalc * Math.sin(ang));
                    }
                  }
                }
              } else if (Number.isFinite(cx) && Number.isFinite(cy) && Number.isFinite(rad) && rad > 0) {
                extendBbox(cx - rad, cy - rad);
                extendBbox(cx + rad, cy + rad);
              }
            }
          }
        }
      }

      if (foundOutline && maxX > minX && maxY > minY) {
        const wMm = Math.round((maxX - minX) * 0.0254 * 100) / 100;
        const hMm = Math.round((maxY - minY) * 0.0254 * 100) / 100;
        quickBoardSize = { width: wMm, height: hMm, area_cm2: Math.round((wMm * hMm) / 100 * 100) / 100 };
        if (effectiveLayerCount >= 1 && effectiveLayerCount <= 4) {
          if (wMm < 10 || hMm < 10) {
            quickFreeOk = false;
            quickFreeTier = 'paid_under_10x10';
            quickFreeHintZh = '板框边长小于 10mm（嘉立创免费打样要求长宽均 ≥10mm）';
          } else if (wMm <= 100 && hMm <= 100) {
            quickFreeOk = true;
            quickFreeTier = 'free_1_4l_100x100';
            quickFreeHintZh = '符合 1–4L 10×10~100×100mm 免费打样参考尺寸';
          } else {
            quickFreeOk = false;
            quickFreeTier = 'paid_1_4l_over_100x100';
            quickFreeHintZh = '超出 100×100mm 免费尺寸';
          }
        } else if (effectiveLayerCount === 6) {
          if (wMm < 10 || hMm < 10) {
            quickFreeOk = false;
            quickFreeTier = 'paid_under_10x10';
            quickFreeHintZh = '板框边长小于 10mm（嘉立创免费打样要求长宽均 ≥10mm）';
          } else if (wMm <= 100 && hMm <= 100) {
            quickFreeOk = true;
            quickFreeTier = 'free_6l_100x100';
            quickFreeHintZh = '符合 6L 10×10~100×100mm 免费打样参考尺寸（限 1.6mm 绿油单片，沉金面积≤20%）';
          } else {
            quickFreeOk = false;
            quickFreeTier = 'paid_6l_over_100x100';
            quickFreeHintZh = '6 层板超出 100×100mm 免费尺寸';
          }
        } else {
          quickFreeOk = false;
          quickFreeTier = 'paid_multilayer';
          quickFreeHintZh = effectiveLayerCount + ' 层工艺（通常不适用常规 1–4/6 层免费券）';
        }
      }
    } catch (_err) {
      // Optional outline detection
    }

    const costTipsList = [];
    if (quickBoardSize && quickFreeOk === false && (quickFreeTier === 'paid_1_4l_over_100x100' || quickFreeTier === 'paid_6l_over_100x100')) {
      const dx = Math.round(Math.max(0, quickBoardSize.width - 100) * 100) / 100;
      const dy = Math.round(Math.max(0, quickBoardSize.height - 100) * 100) / 100;
      if (quickBoardSize.width <= 105 && quickBoardSize.height <= 105 && (dx > 0 || dy > 0)) {
        const excessParts = [];
        if (dx > 0) excessParts.push('宽超 ' + dx + 'mm');
        if (dy > 0) excessParts.push('高超 ' + dy + 'mm');
        const is6 = quickFreeTier === 'paid_6l_over_100x100';
        costTipsList.push({
          code: is6 ? 'FREE_PROTO_NEAR_MISS_6L' : 'FREE_PROTO_NEAR_MISS',
          severity: 'warn',
          title: is6 ? '6 层免费券卡线（100×100mm）' : '免费打样券卡线（1–4L 100×100mm）',
          detail: '当前外接矩形 ' + quickBoardSize.width.toFixed(1) + '×' + quickBoardSize.height.toFixed(1) + 'mm（' + excessParts.join('、') + '），略微收窄即可符合免费打样参考尺寸（以结算页为准）。',
        });
      }
    }
    if (dupGroups.length > 0) {
      costTipsList.push({
        code: 'DUPLICATE_SPEC_MULTI_LCSC',
        severity: 'warn',
        title: '发现 ' + dupGroups.length + ' 组同值同封装多料号（可少交 ' + extraFeeders + ' 次换料费）',
        detail: '如 ' + dupGroups[0].package + ' ' + dupGroups[0].value + ' 建议统一为一个基础库料号。',
      });
    }
    const _smdExplicitRe = /(?:^|[^a-z0-9])(smd|smt)(?:[^a-z0-9]|$)/i;
    const _thtFpRe = /(?:^|[^a-z0-9])(hdr|header|pinheader|dip|sip|tht|th|axial|radial|to-?220|to-?92|conn[-_]?th|rj45|dc[-_]?jack|terminal|screw|kf301|xh2\.54|ph2\.0|vh3\.96)(?:[^a-z0-9]|$)/i;
    const _isLikelySmd = (fp) => _smdExplicitRe.test(fp) || !_thtFpRe.test(fp);
    const smtTopDes = parsedComps.filter((p) => !p.isDnp && p.side !== 'bottom' && _isLikelySmd(p.fpName)).map((p) => p.des);
    const smtBotDes = parsedComps.filter((p) => !p.isDnp && p.side === 'bottom' && _isLikelySmd(p.fpName)).map((p) => p.des);
    const doubleSideMinor = smtTopDes.length > 0 && smtBotDes.length > 0 && Math.min(smtTopDes.length, smtBotDes.length) <= 5;
    if (doubleSideMinor) {
      const minorZh = smtBotDes.length <= smtTopDes.length ? '底面' : '顶面';
      const minorArr = smtBotDes.length <= smtTopDes.length ? smtBotDes : smtTopDes;
      costTipsList.push({
        code: 'DOUBLE_SIDE_MINOR_SMT',
        severity: 'warn',
        title: '双面贴片：' + minorZh + '仅 ' + minorArr.length + ' 颗疑似贴片器件',
        detail: '如 ' + minorArr.slice(0, 4).join(', ') + '，移至单面可省双面 SMT 开机与钢网费（离线估算，以完整校验为准）。',
      });
    }
    if (missingLcscDes.length > 0) {
      costTipsList.push({
        code: 'MISSING_LCSC_PARTS',
        severity: 'info',
        title: missingLcscDes.length + ' 颗器件缺少立创编号',
        detail: '如 ' + missingLcscDes.slice(0, 5).join(', ') + '；如需 SMT 贴片请补全 Cxxxx 编号。',
      });
    }

    const counts = { fatal: 0, error: 0, warn: 0, total: findings.length };
    for (const f of findings) {
      if (f.severity === 'fatal') counts.fatal += 1;
      else if (f.severity === 'error') counts.error += 1;
      else counts.warn += 1;
    }

    const hasBlocking = counts.fatal > 0 || counts.error > 0;
    const rawReport = {
      source_type: 'quick_offline',
      source_mode: 'quick_offline',
      status: hasBlocking ? 'fail' : 'pass',
      variant: 'default',
      layer_count: effectiveLayerCount,
      runtime_ms: Math.max(1, Date.now() - t0),
      counts,
      zh_summary: '⚡ 免 .exe 轻量体检完成（扫描 ' + parsedComps.length + ' 颗器件）：' + counts.error + ' 项错误、' + counts.warn + ' 项参考提示、' + costTipsList.length + ' 项省钱建议。如需 1-bit 铜皮光栅断短路、阻焊/钢网开窗与交互手焊图（iBOM），请启动本地伴侣 jlc-verify-bridge.exe。',
      board_summary: {
        layer_count: effectiveLayerCount,
        variant: 'default',
        board_size_mm: quickBoardSize,
        jlc_free_proto_eligible: quickFreeOk,
        jlc_free_proto_tier: quickFreeTier,
        jlc_free_proto_hint_zh: quickFreeHintZh,
        components: {
          total: parsedComps.length,
          in_bom: topDes.length + botDes.length,
          dnp: parsedComps.length - topDes.length - botDes.length,
          top: topDes.length,
          bottom: botDes.length,
          smt_sides: (topDes.length && botDes.length) ? '双面贴片' : (botDes.length ? '仅底面 (Bottom)' : '仅顶面 (Top)'),
          missing_lcsc_count: missingLcscDes.length,
          missing_lcsc_designators: missingLcscDes.slice(0, 8),
          double_side_smt_cost_alert: doubleSideMinor,
          smt_cost_hint_zh: doubleSideMinor ? costTipsList.find((x) => x.code === 'DOUBLE_SIDE_MINOR_SMT').detail : null,
        },
        cost_tips: {
          layer_count: effectiveLayerCount,
          board_size_mm: quickBoardSize,
          jlc_free_proto_eligible: quickFreeOk,
          jlc_free_proto_tier: quickFreeTier,
          jlc_free_proto_hint_zh: quickFreeHintZh,
          sizing_basis_note_zh: '按本地静态参考规则（2026-12）与板框外接矩形估算；实际免费资格（领券档位/1.6mm绿油/单片不拼板/沉金面积≤20%等）以嘉立创结算页为准。',
          free_proto_checklist: [
            {
              id: 'board_size',
              label_zh: '尺寸与层数',
              label_en: 'Size & Layers',
              status: quickFreeOk === true ? 'pass' : (quickFreeOk === false ? 'warn' : 'manual'),
              detail_zh: quickFreeHintZh || '未获取到完整板框外接矩形，请结合导出 Gerber 复核',
            },
            {
              id: 'drill_tier',
              label_zh: '最小孔径',
              label_en: 'Min Drill',
              status: 'manual',
              detail_zh: '免 .exe 极速体检未导出钻孔文件，启动伴侣 .exe 可自动核验',
            },
            {
              id: 'bga_pitch',
              label_zh: '细间距 BGA',
              label_en: 'Fine-Pitch BGA',
              status: 'manual',
              detail_zh: '免 .exe 极速体检未解析焊盘间距，启动伴侣 .exe 可自动核验',
            },
            {
              id: 'checkout_manual',
              label_zh: '绿油/1.6mm/单片/沉金面积',
              label_en: 'Color/Thickness/Single/ENIG',
              status: 'manual',
              detail_zh: '领券档位、阻焊颜色、板厚、非拼板及沉金面积比例请以嘉立创结算页为准',
            },
          ],
          duplicate_spec_groups: dupGroups,
          extra_feeder_count: extraFeeders,
          missing_lcsc_count: missingLcscDes.length,
          tips: costTipsList,
        },
        checks_matrix: [
          { key: 'outline_layers', label_zh: '外形与层', status: 'skipped', status_label_zh: '未测', skip_reason: '免 .exe 极速体检未导出 Gerber，请启动伴侣 .exe', count: 0 },
          { key: 'drill', label_zh: '钻孔与槽孔', status: 'skipped', status_label_zh: '未测', skip_reason: '免 .exe 极速体检未导出钻孔，请启动伴侣 .exe', count: 0 },
          { key: 'pad_mask', label_zh: '阻焊开窗', status: 'skipped', status_label_zh: '未测', skip_reason: '免 .exe 极速体检未导出阻焊层，请启动伴侣 .exe', count: 0 },
          { key: 'stencil', label_zh: '钢网开窗', status: 'skipped', status_label_zh: '未测', skip_reason: '免 .exe 极速体检未导出钢网层，请启动伴侣 .exe', count: 0 },
          { key: 'cpl', label_zh: '贴片坐标', status: 'skipped', status_label_zh: '未测', skip_reason: '免 .exe 极速体检未导出 CPL，请启动伴侣 .exe', count: 0 },
          { key: 'bom_cpl', label_zh: '位号/料号/省钱体检', status: hasBlocking ? 'fail' : (counts.warn ? 'warn' : 'pass'), count: counts.total },
          { key: 'connectivity', label_zh: '铜皮连通域', status: 'skipped', status_label_zh: '未测', skip_reason: '铜皮 1-bit 光栅断短路需启动伴侣 jlc-verify-bridge.exe', count: 0 },
        ],
      },
      degraded_checks: [
        {
          check_name: 'copper_raster_and_gerber',
          reason: '未连接本地伴侣 jlc-verify-bridge.exe，本次仅运行免 .exe 纯 JS 轻量体检。',
          fallback_applied: 'quick_offline_js_only',
        },
      ],
      findings,
    };
    const normalized = _publishLoadedReport(rawReport);
    _toast(
      'FabVerify 免 .exe 轻量体检完成：' + parsedComps.length + ' 颗器件，' + counts.total + ' 项提示（启动 .exe 可跑完整铜皮光栅校验）。',
      hasBlocking ? 'warn' : 'info',
      6
    );
    if (opts.autoOpenPanel !== false) {
      await openVerifyPanel();
    }
    return normalized;
  }

  async function verifyCurrentPcbLive(options) {
    ensureRpcServices();
    const opts = options || {};
    const isProgrammatic = Boolean(
      options &&
      typeof options === 'object' &&
      (options._fromRpc || options.bridgeUrl || options.bridge_url || options.autoOpenPanel === false || options.projectPath || options.project_path)
    );
    const shouldPrecheck = !isProgrammatic || Boolean(opts.precheckBridge);
    const silentOffline = Boolean(opts.silentOffline);
    let bridgeUrl = _normalizeBridgeUrl(opts.bridgeUrl || opts.bridge_url);
    if (shouldPrecheck) {
      try {
        const found = await discoverBridgeUrl(opts.bridgeUrl || opts.bridge_url);
        bridgeUrl = found.bridgeUrl;
      } catch (probeErr) {
        const probeMsg = String(probeErr && probeErr.message ? probeErr.message : probeErr);
        if (silentOffline) {
          throw new Error('Bridge offline: ' + probeMsg);
        }
        try {
          const quickRes = await runQuickOfflineCheck({ autoOpenPanel: opts.autoOpenPanel });
          return quickRes;
        } catch (_quickErr) {
          _toast('FabVerify：未检测到本地校验引擎（已自动探测 49635/39635 等端口），已打开 3 步引导面板。', 'error', 8);
          if (opts.autoOpenPanel !== false) {
            await openVerifyPanel();
          }
          return { ok: false, error: probeMsg };
        }
      }
    }
    _toast('FabVerify：正在导出当前 PCB 生产文件并执行本地校验...', 'info', 4);
    try {
      const bundle = await exportLiveBundle(opts);
      const resp = await _callWithBridgeDiscovery(bridgeUrl, (u) =>
        _bridgeFetchJson(u + '/verify-live', {
          method: 'POST',
          body: bundle,
        })
      );
      const normalized = _publishLoadedReport(resp.report);
      const count = Array.isArray(normalized.findings) ? normalized.findings.length : 0;
      const hasIncompleteFp = Array.isArray(normalized.degraded_checks) && normalized.degraded_checks.some(
        (dc) => String((dc && dc.fallback_applied) || '').includes('truth_incomplete_footprints')
      );
      if (normalized.status === 'pass' && hasIncompleteFp) {
        _toast('FabVerify：基础检查通过（缺少封装焊盘，部分检查已跳过，请在面板选择工程目录）。', 'warn', 6);
      } else if (normalized.status === 'pass') {
        _toast('FabVerify：当前 PCB 一键实检通过（0 项制造偏差）。', 'success', 5);
      } else {
        _toast('FabVerify：检出 ' + count + ' 项制造偏差，请在验证面板查看铜皮证据图。', 'warn', 6);
      }
      if (opts.autoOpenPanel !== false) {
        await openVerifyPanel();
      }
      return normalized;
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      _toast('FabVerify 实检失败：' + msg, 'error', 8);
      if (!isProgrammatic && opts.autoOpenPanel !== false && _isBridgeOfflineFailure(err)) {
        await openVerifyPanel();
      }
      if (isProgrammatic) {
        throw err;
      }
      return { ok: false, error: msg };
    }
  }

  async function verifyExternalPackage(params) {
    ensureRpcServices();
    const opts = params || {};
    const resp = await _callWithBridgeDiscovery(opts.bridgeUrl || opts.bridge_url, (u) =>
      _bridgeFetchJson(u + '/verify', {
        method: 'POST',
        body: {
          project_path: opts.projectPath || opts.project_path,
          package_path: opts.packagePath || opts.package_path,
          variant: String(opts.variant || 'default'),
          strict: Boolean(opts.strict),
          overlay_format: String(opts.overlayFormat || opts.overlay_format || 'png'),
        },
      })
    );
    return _publishLoadedReport(resp.report);
  }

  async function listVariantsViaBridge(params) {
    const opts = params || {};
    return await _callWithBridgeDiscovery(opts.bridgeUrl || opts.bridge_url, (u) =>
      _bridgeFetchJson(u + '/variants', {
        method: 'POST',
        body: { project_path: opts.projectPath || opts.project_path },
      })
    );
  }

  async function syncFromBridge(bridgeUrl) {
    const payload = await _callWithBridgeDiscovery(bridgeUrl, (u) =>
      _bridgeFetchJson(u + '/report/findings', { method: 'GET' })
    );
    return _publishLoadedReport(payload);
  }

  async function getBridgeHealth(bridgeUrl) {
    const found = await discoverBridgeUrl(bridgeUrl);
    return Object.assign({}, found.health, { bridge_url: found.bridgeUrl });
  }

  async function openInteractiveReport(opts) {
    const view = opts && opts.view === 'ibom' ? 'ibom' : '';
    const body = view ? { view } : {};
    return await _callWithBridgeDiscovery(opts && (opts.bridgeUrl || opts.bridge_url), (u) =>
      _bridgeFetchJson(u + '/open-report', {
        method: 'POST',
        body,
      })
    );
  }

  async function getEnigBadge(opts) {
    return await _callWithBridgeDiscovery(opts && (opts.bridgeUrl || opts.bridge_url), (u) =>
      _bridgeFetchJson(u + '/badge', {
        method: 'GET',
      })
    );
  }

  async function forgeEnigBadge(opts) {
    const username = opts && (opts.githubUsername || opts.github_username || '');
    return await _callWithBridgeDiscovery(opts && (opts.bridgeUrl || opts.bridge_url), (u) =>
      _bridgeFetchJson(u + '/badge/forge', {
        method: 'POST',
        body: { github_username: String(username || '') },
      })
    );
  }

  async function setEnigTheme(opts) {
    return await _callWithBridgeDiscovery(opts && (opts.bridgeUrl || opts.bridge_url), (u) =>
      _bridgeFetchJson(u + '/badge/theme', {
        method: 'POST',
        body: { enabled: Boolean(opts && opts.enabled) },
      })
    );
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
    const respInstId = data && data.bridge_instance_id ? String(data.bridge_instance_id) : '';
    const respSeq = Number((data && data.seq) || 0);
    if (respInstId && bridgeInstanceId && respInstId !== bridgeInstanceId) {
      bridgeEventSeq = 0;
      bridgeInstanceId = respInstId;
      try {
        await syncFromBridge(baseUrl);
      } catch (_err) {
        // Ignore transient sync failure after bridge restart
      }
    } else if (!bridgeInstanceId && respInstId) {
      bridgeInstanceId = respInstId;
    }
    if (respSeq < bridgeEventSeq) {
      bridgeEventSeq = 0;
    }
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
        let locRes;
        try {
          locRes = await locateFindingOnCanvas(evPayload.finding);
        } catch (locErr) {
          locRes = {
            ok: false,
            error: String(locErr && locErr.message ? locErr.message : locErr),
          };
        }
        try {
          await _bridgeFetchJson(baseUrl + '/events/ack', {
            method: 'POST',
            body: { seq: evSeq, result: locRes },
          });
        } catch (_ackErr) {
          // Ignore transient ack failure so remaining events still execute
        }
        if (locRes && locRes.ok !== false && typeof eda !== 'undefined' && eda.sys_MessageBus && typeof eda.sys_MessageBus.publish === 'function') {
          eda.sys_MessageBus.publish(TOPIC_BRIDGE_EVENT, { type: 'locate', seq: evSeq, finding_id: locRes.findingId });
        }
        handledCount += 1;
      } else if (evType === 'clear') {
        let clrRes;
        try {
          clrRes = await clearHighlights(true);
        } catch (clrErr) {
          clrRes = {
            ok: false,
            error: String(clrErr && clrErr.message ? clrErr.message : clrErr),
          };
        }
        try {
          await _bridgeFetchJson(baseUrl + '/events/ack', {
            method: 'POST',
            body: { seq: evSeq, result: clrRes },
          });
        } catch (_ackErr) {
          // Ignore transient ack failure so remaining events still execute
        }
        handledCount += 1;
      } else if (evType === 'verify_live') {
        _toast('🤖 AI 正在遥控 FabVerify 导出并校验当前 PCB...', 'info', 4);
        let ackPayload;
        try {
          const liveRes = await verifyCurrentPcbLive({
            _fromRpc: true,
            bridgeUrl: baseUrl,
            variant: evPayload.variant || 'default',
            strict: Boolean(evPayload.strict),
            overlayFormat: evPayload.overlay_format || 'png',
            projectPath: evPayload.project_path || '',
            autoOpenPanel: evPayload.auto_open_panel !== false,
          });
          ackPayload = {
            ok: true,
            status: liveRes && liveRes.status ? liveRes.status : 'pass',
            counts: liveRes && liveRes.counts ? liveRes.counts : { fatal: 0, error: 0, warn: 0, total: 0 },
            finding_count: liveRes && Array.isArray(liveRes.findings) ? liveRes.findings.length : 0,
            report_dir: liveRes && liveRes.report_dir ? liveRes.report_dir : null,
            report_html_url: liveRes && liveRes.report_html_url ? liveRes.report_html_url : null,
            zh_summary: liveRes && liveRes.zh_summary ? liveRes.zh_summary : '',
          };
        } catch (vErr) {
          ackPayload = {
            ok: false,
            error: String(vErr && vErr.message ? vErr.message : vErr),
          };
        }
        try {
          await _bridgeFetchJson(baseUrl + '/events/ack', {
            method: 'POST',
            body: { seq: evSeq, result: ackPayload },
          });
        } catch (_ackErr) {
          // Ignore transient ack failure so remaining events still execute
        }
        if (typeof eda !== 'undefined' && eda.sys_MessageBus && typeof eda.sys_MessageBus.publish === 'function') {
          eda.sys_MessageBus.publish(TOPIC_BRIDGE_EVENT, { type: 'verify_live', seq: evSeq, ok: ackPayload.ok });
        }
        handledCount += 1;
      } else if (evType === 'highlight') {
        let hlRes;
        try {
          hlRes = await highlightTargetsOnCanvas(evPayload);
        } catch (hlErr) {
          hlRes = { ok: false, error: String(hlErr && hlErr.message ? hlErr.message : hlErr) };
        }
        try {
          await _bridgeFetchJson(baseUrl + '/events/ack', {
            method: 'POST',
            body: { seq: evSeq, result: hlRes },
          });
        } catch (_ackErr) {
          // Ignore transient ack failure so remaining events still execute
        }
        if (typeof eda !== 'undefined' && eda.sys_MessageBus && typeof eda.sys_MessageBus.publish === 'function') {
          eda.sys_MessageBus.publish(TOPIC_BRIDGE_EVENT, { type: 'highlight', seq: evSeq, ok: Boolean(hlRes && hlRes.ok) });
        }
        handledCount += 1;
      } else if (evType === 'open_panel') {
        let panelOpened = false;
        try {
          panelOpened = Boolean(await openVerifyPanel());
        } catch (_opErr) {
          panelOpened = false;
        }
        try {
          await _bridgeFetchJson(baseUrl + '/events/ack', {
            method: 'POST',
            body: { seq: evSeq, result: { ok: true, opened: panelOpened } },
          });
        } catch (_ackErr) {
          // Ignore transient ack failure so remaining events still execute
        }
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
          await discoverBridgeUrl(activeBridgeUrl).catch(() => null);
          if (!bridgeLoopRunning || myEpoch !== bridgeLoopEpoch) break;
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

  async function autoConnectBridgeSilently(bridgeUrl) {
    if (bridgeLoopRunning || userManuallyDisabledBridge) {
      return getBridgeState();
    }
    if (autoConnectPromise) {
      return await autoConnectPromise;
    }
    autoConnectPromise = (async () => {
      try {
        const found = await discoverBridgeUrl(bridgeUrl);
        if (found && found.bridgeUrl && !bridgeLoopRunning && !userManuallyDisabledBridge) {
          startBridgeEventLoop(found.bridgeUrl);
        }
      } catch (_silentErr) {
        // Completely silent when local companion bridge is not running
      } finally {
        autoConnectPromise = null;
      }
      return getBridgeState();
    })();
    return await autoConnectPromise;
  }

  async function toggleBridgeLink(bridgeUrl) {
    ensureRpcServices();
    try {
      if (bridgeLoopRunning) {
        userManuallyDisabledBridge = true;
        const state = stopBridgeEventLoop();
        _toast('FabVerify：AI 实时联动已关闭。', 'info', 3);
        return state;
      }
      userManuallyDisabledBridge = false;
      const state = startBridgeEventLoop(bridgeUrl);
      _toast('FabVerify：已开启 AI 实时联动（' + activeBridgeUrl + '）。', 'info', 3);
      return state;
    } catch (err) {
      const msg = String(err && err.message ? err.message : err);
      _toast('切换 AI 实时联动失败：' + msg, 'error', 6);
      return getBridgeState();
    }
  }

  function ensureRpcServices() {
    if (rpcRegistered || typeof eda === 'undefined') return;
    if (!eda.sys_MessageBus || typeof eda.sys_MessageBus.rpcService !== 'function') return;
    rpcRegistered = true;

    eda.sys_MessageBus.rpcService(RPC_LOCATE, async (finding) => locateFindingOnCanvas(finding));
    eda.sys_MessageBus.rpcService(RPC_CLEAR, async () => clearHighlights(true));
    eda.sys_MessageBus.rpcService(RPC_GET_LAST, async () => lastNormalizedReport);
    eda.sys_MessageBus.rpcService(RPC_LOAD_FILE, async () => loadFindingsFile(false));
    eda.sys_MessageBus.rpcService(RPC_PICK_PROJECT, async () => pickProjectPath());
    eda.sys_MessageBus.rpcService(RPC_PICK_PACKAGE, async () => pickPackagePath());
    eda.sys_MessageBus.rpcService(RPC_GET_CONTEXT, async () => getCurrentProjectContext());
    eda.sys_MessageBus.rpcService(RPC_VERIFY_LIVE, async (opts) =>
      verifyCurrentPcbLive(Object.assign({ autoOpenPanel: false, _fromRpc: true }, opts || {}))
    );
    eda.sys_MessageBus.rpcService(RPC_VERIFY_QUICK_OFFLINE, async (opts) =>
      runQuickOfflineCheck(Object.assign({ autoOpenPanel: false }, opts || {}))
    );
    eda.sys_MessageBus.rpcService(RPC_VERIFY_EXT, async (opts) => verifyExternalPackage(opts));
    eda.sys_MessageBus.rpcService(RPC_LIST_VARIANTS, async (opts) => listVariantsViaBridge(opts));
    eda.sys_MessageBus.rpcService(RPC_SYNC_BRIDGE, async (opts) => syncFromBridge(opts && opts.bridgeUrl));
    eda.sys_MessageBus.rpcService(RPC_GET_BRIDGE_HEALTH, async (opts) => getBridgeHealth(opts && opts.bridgeUrl));
    eda.sys_MessageBus.rpcService(RPC_FETCH_CROP, async (opts) => fetchCropDataUri(opts));
    eda.sys_MessageBus.rpcService(RPC_OPEN_REPORT, async (opts) => openInteractiveReport(opts));
    eda.sys_MessageBus.rpcService(RPC_GET_BADGE, async (opts) => getEnigBadge(opts));
    eda.sys_MessageBus.rpcService(RPC_FORGE_BADGE, async (opts) => forgeEnigBadge(opts));
    eda.sys_MessageBus.rpcService(RPC_SET_BADGE_THEME, async (opts) => setEnigTheme(opts));
    eda.sys_MessageBus.rpcService(RPC_TOGGLE_BRIDGE, async (opts) => toggleBridgeLink(opts && opts.bridgeUrl));
    eda.sys_MessageBus.rpcService(RPC_GET_BRIDGE_STATE, async () => getBridgeState());
    eda.sys_MessageBus.rpcService(RPC_POLL_ONCE, async (opts) =>
      pollBridgeEventsOnce(opts && opts.bridgeUrl, opts && opts.waitSec)
    );
  }

  async function openVerifyPanel() {
    ensureRpcServices();
    if (!bridgeLoopRunning && !bridgeConnected) {
      autoConnectBridgeSilently().catch(() => null);
    }
    try {
      if (typeof eda !== 'undefined' && eda.sys_IFrame && typeof eda.sys_IFrame.openIFrame === 'function') {
        const opened = await eda.sys_IFrame.openIFrame(
          '/iframe/index.html',
          680,
          820,
          PANEL_ID,
          {
            title: 'FabVerify 制造验证面板',
            maximizeButton: true,
            minimizeButton: true,
          }
        );
        if (lastNormalizedReport && eda.sys_MessageBus && typeof eda.sys_MessageBus.publish === 'function') {
          try {
            eda.sys_MessageBus.publish(TOPIC_REPORT_LOADED, lastNormalizedReport);
          } catch (_pubErr) {
            // Ignore duplicate publish errors
          }
        }
        return opened;
      }
      _toast('当前客户端不支持 openIFrame 面板接口。', 'warn', 4);
      return false;
    } catch (err) {
      _toast('打开制造验证面板失败：' + String(err && err.message ? err.message : err), 'error', 6);
      return false;
    }
  }

  async function loadFindingsFile(autoOpenPanel) {
    ensureRpcServices();
    const isProgrammatic = autoOpenPanel === false;
    try {
      if (typeof eda === 'undefined' || !eda.sys_FileSystem || typeof eda.sys_FileSystem.openReadFileDialog !== 'function') {
        throw new Error('eda.sys_FileSystem.openReadFileDialog 不可用。');
      }
      const picked = await eda.sys_FileSystem.openReadFileDialog(['json']);
      const file = Array.isArray(picked) ? picked[0] : picked;
      if (!file) return null;
      const text = await file.text();
      const parsed = JSON.parse(text);
      const normalized = _publishLoadedReport(parsed);
      const count = Array.isArray(normalized.findings) ? normalized.findings.length : 0;
      _toast('FabVerify：已导入校验报告（共 ' + count + ' 项问题）。', 'success', 4);
      if (autoOpenPanel !== false) {
        await openVerifyPanel();
      }
      return normalized;
    } catch (err) {
      _toast('导入校验报告失败：' + String(err && err.message ? err.message : err), 'error', 6);
      if (isProgrammatic) {
        throw err;
      }
      return null;
    }
  }

  function activate() {
    ensureRpcServices();
    autoConnectBridgeSilently().catch(() => null);
  }

  return {
    activate,
    openVerifyPanel,
    loadFindingsFile,
    clearHighlights,
    locateFindingOnCanvas,
    highlightTargetsOnCanvas,
    autoConnectBridgeSilently,
    normalizeReportPayload,
    findingToMilGeometry,
    extractRawPrimitiveIds,
    pickProjectPath,
    pickPackagePath,
    getCurrentProjectContext,
    exportLiveBundle,
    verifyCurrentPcbLive,
    runQuickOfflineCheck,
    verifyExternalPackage,
    listVariantsViaBridge,
    syncFromBridge,
    getBridgeHealth,
    BRIDGE_CANDIDATE_PORTS,
    discoverBridgeUrl,
    fetchCropDataUri,
    openInteractiveReport,
    getEnigBadge,
    forgeEnigBadge,
    setEnigTheme,
    pollBridgeEventsOnce,
    startBridgeEventLoop,
    stopBridgeEventLoop,
    toggleBridgeLink,
    getBridgeState,
  };
})();

if (typeof module !== 'undefined' && module.exports) {
  module.exports = edaEsbuildExportName;
}
