# `jlc-fab-verify` Inspector — Native EasyEDA Pro Extension (`.eext`)

Read-only EasyEDA Pro extension (`v0.2.0`) providing three workflows inside EasyEDA Pro while guaranteeing zero modification to `.eprj3` designs, active PCB canvases, or manufacturing packages:

1. **One-Click Live PCB Verify (`一键实检`)**: Calls `eda.pcb_ManufactureData.getGerberFile()` / `getBomFile()` / `getPickAndPlaceFile()` + `eda.sys_FileManager.getDocumentSource()` (or local `.eprj3` folder) and sends them to local `jlc-verify-bridge` (`127.0.0.1:49635`) for instant verification and Gerber copper evidence crop inspection.
2. **External Package & `.evar` Variant Verify (`外部生产包`)**: Picks a local `.eprj3` project folder, discovers `.evar` assembly variants (`POST /variants`), verifies an external `.zip` or directory (`POST /verify`), and displays aligned crops and mil coordinates.
3. **Offline JSON / Live AI Bridge Sync (`离线 / AI 联动`)**: Loads `verify_findings.json` / `agent_report.json` offline with zero local server, OR links the live event bus (`Link AI Bridge`) so AI agents driving `jlc-verify-mcp` (`verify_fab_package` / `locate_finding_in_easyeda`) highlight and zoom directly on your open EasyEDA Pro PCB canvas without requiring any third-party gateway extension. Also supports **Copy AI Fix Prompt** per finding or for the full report.

## Build `.eext` Package

```bash
python scripts/build_eext.py
```

This validates [extension.json](extension.json) against [src/index.js](src/index.js) and [iframe/index.html](iframe/index.html), ensures `images/logo.png` exists, and emits `extensions/easyeda-pro/jlc-fab-verify-inspector.eext`.

## Install & Configure in EasyEDA Pro

1. Open EasyEDA Pro (`>= V2.2.0` / `V4.1.70+`).
2. Navigate to **高级 (Advanced) -> 扩展管理器 (Extension Manager) -> 导入 (Import)** and select `jlc-fab-verify-inspector.eext`.
3. In **已安装 (Installed) -> 配置 (Configure)**, check:
   - **显示在顶部菜单 (Show in Top Menu)**
   - **允许外部交互 (Allow External Interaction)** *(required for local `127.0.0.1:49635` Bridge live verification, AI sync, and native file/folder path pickers; not required for pure offline JSON viewing)*
4. Start the local companion bridge when using Live PCB / External Package / AI Sync:
   - **Zero-Python Standalone (Windows)**: download and double-click `jlc-verify-bridge.exe` from Releases (starts `http://127.0.0.1:49635/` with a live status dashboard).
   - **Python CLI**:
     ```bash
     jlc-verify-bridge serve --port 49635
     ```
   - **Build standalone `.exe` + `.zip` release locally**:
     ```bash
     python scripts/build_bridge_exe.py --smoke-test
     ```
5. Open a PCB document -> top menu **jlc-fab-verify**:
   - **One-Click Export & Verify Current PCB**
   - **Open Verification Inspector...**
   - **Load Findings JSON...**
   - **Toggle Live AI Bridge (:49635)**
   - **Clear Verification Highlights**

## Read-Only & Local Privacy Guarantee

- Only calls read, export, selection, indicator marker, and viewport zoom APIs (`pcb_ManufactureData.get*`, `sys_FileManager.getDocumentSource`, `pcb_PrimitiveComponent.getAll`, `pcb_SelectControl.*`, `pcb_Net.highlightNet`, `dmt_EditorControl.generateIndicatorMarkers` / `zoomToRegion` / `zoomTo`).
- Never creates, modifies, or deletes any PCB or schematic primitive.
- All verification, Gerber rasterization, and HTTP communication stay strictly on loopback `127.0.0.1` with zero external uploads.
