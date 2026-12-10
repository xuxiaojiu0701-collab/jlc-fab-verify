# Interactive Report & EasyEDA Pro Client Bridge Guide (Milestone 4)

Milestone 4 pairs the offline deterministic verification engine with two ergonomic human & client workflows—while keeping every source file and active PCB **strictly read-only**:

1. **Standalone Interactive `report.html` Workbench**: zero-CDN, single-file offline HTML/SVG workbench generated on every `--report-format html` / `all` run.
2. **EasyEDA Pro Dual-Mode Client Integration**:
   - **Mode A (Native `.eext` Extension)**: zero external server required—load `verify_findings.json` or `agent_report.json` directly inside EasyEDA Pro.
   - **Mode B (`jlc-verify-bridge` + `Run API Gateway`)**: click **Locate in EasyEDA Pro** directly inside `report.html` (or invoke MCP tool `locate_finding_in_easyeda`).

---

## 1. Interactive Single-File `report.html` Workbench

When running:

```bash
jlc-verify --project ./examples/board_a_2layer/project --package ./examples/board_a_2layer/fab_clean.zip --out ./out_board_a
```

`out_board_a/report.html` embeds:
- Dual interactive Top / Bottom / Split SVG viewports with wheel zoom, drag pan, live `(mm | mil)` cursor readout, and layer visibility toggles (`Outline`, `Pads`, `Mask/Paste`, `Drills/Vias`, `Findings`).
- Severity pills (`All`, `Fatal`, `Error`, `Warn`), check/layer dropdowns, instant search, and `List` / `Grouped by Root Cause` views.
- Right-side Defect Inspector showing expected vs. actual deltas, EasyEDA Pro remediation steps, base64-inlined high-resolution PNG crop lightbox, **Copy Fix Plan (MD)**, **Copy Locate JS**, and **Locate in EasyEDA Pro**.
- Clean **PASS** runs display a green verification badge while keeping the Top/Bottom interactive PCB viewport active.

---

## 2. Mode A — Native EasyEDA Pro Extension (`.eext`)

Build the deterministic `.eext` archive:

```bash
python scripts/build_eext.py
```

This outputs [`jlc-fab-verify-inspector.eext`](../extensions/easyeda-pro/jlc-fab-verify-inspector.eext).

Install inside EasyEDA Pro (`>= V2.2.0` / `V4.1.70+`):
1. Open **高级 (Advanced) -> 扩展管理器 (Extension Manager) -> 导入 (Import)**.
2. Select `extensions/easyeda-pro/jlc-fab-verify-inspector.eext`.
3. Open a PCB document -> top menu **jlc-fab-verify -> Open Verification Inspector...** (or **Load Findings JSON...**).
4. Click any finding card in the panel to highlight its components, nets, and bounding box on the active PCB canvas (`mil` units) and zoom cleanly to the area.

---

## 3. Mode B — `jlc-verify-bridge` Companion + `Run API Gateway`

For one-click jump directly from `report.html` or an AI MCP client into EasyEDA Pro:

1. In EasyEDA Pro **扩展管理器**, install/enable **Run API Gateway** and check **允许外部交互 (Allow External Interaction)** (ports `127.0.0.1:49620–49629`).
2. Start the loopback-only companion bridge pointing to your report output directory:

```bash
jlc-verify-bridge serve --report ./out_board_a --port 49635
```

3. Open `out_board_a/report.html`, click **Test Bridge**, select any defect, and click **Locate in EasyEDA Pro**.

### Other `jlc-verify-bridge` Subcommands & MCP Tool

```bash
# Probe local Run API Gateway (127.0.0.1:49620-49629)
jlc-verify-bridge status

# Dry-run JS payload generation without a running EDA instance
jlc-verify-bridge locate --report ./out_board_a --finding-id F-0001 --dry-run

# Live locate / clear
jlc-verify-bridge locate --report ./out_board_a --finding-id F-0001
jlc-verify-bridge clear
```

AI agents connected via [MCP (`jlc-verify-mcp`)](../src/jlc_fab_verify/mcp_server.py) can also call `locate_finding_in_easyeda(report_dir, finding_id, dry_run=...)` as part of their verification workflow.

---

## 4. Security & Read-Only Boundaries

- **Read-Only APIs Only**: Both `.eext` and `jlc-verify-bridge` exclusively invoke selection, net highlight, indicator marker, and viewport zoom APIs (`pcb_PrimitiveComponent.getAll`, `pcb_SelectControl.*`, `pcb_Net.highlightNet`, `dmt_EditorControl.generateIndicatorMarkers` / `zoomToRegion` / `zoomTo`, `sys_Message.showToastMessage`). They never create, modify, or delete PCB primitives.
- **Loopback-Only Enforcement**: Outbound gateway probes and the companion HTTP server reject any non-loopback host (`Only 127.0.0.1 and localhost are allowed`), enforce a strict local CORS allowlist (`null`, `127.0.0.1`, `localhost`), and cap POST bodies at 2 MiB.
- **Offline XSS-Safe Embedding**: All embedded report JSON is escaped (`</` -> `<\/`, `<!--` -> `<\!--`, Unicode line separators) and rendered via safe DOM APIs (`textContent`).
