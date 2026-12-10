# `jlc-fab-verify` Inspector — Native EasyEDA Pro Extension (`.eext`)

Read-only EasyEDA Pro extension for inspecting `jlc-fab-verify` verification reports (`verify_findings.json` / `agent_report.json`) directly inside EasyEDA Pro and highlighting defect coordinates, components, and nets on the active PCB canvas.

## Build `.eext` Package

```bash
python scripts/build_eext.py
```

This validates [extension.json](extension.json) against [src/index.js](src/index.js), ensures `images/logo.png` exists, and emits `extensions/easyeda-pro/jlc-fab-verify-inspector.eext`.

## Install in EasyEDA Pro

1. Open EasyEDA Pro (`>= V2.2.0` / `V4.1.70+`).
2. Navigate to **高级 (Advanced) -> 扩展管理器 (Extension Manager) -> 导入 (Import)**.
3. Select `jlc-fab-verify-inspector.eext`.
4. Open a PCB document -> top menu **jlc-fab-verify -> Open Verification Inspector...** (or **Load Findings JSON...**).

## Read-Only Guarantee

This extension only calls read/selection/indicator/viewport APIs (`pcb_PrimitiveComponent.getAll`, `pcb_SelectControl.doSelectPrimitives`, `pcb_SelectControl.doCrossProbeSelect`, `pcb_Net.highlightNet`, `dmt_EditorControl.generateIndicatorMarkers`, `dmt_EditorControl.zoomToRegion` / `zoomTo`). It never creates, modifies, or deletes PCB primitives.
