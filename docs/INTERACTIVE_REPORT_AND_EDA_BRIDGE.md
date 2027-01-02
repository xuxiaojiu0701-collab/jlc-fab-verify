# Interactive Report & EasyEDA Pro Client Bridge Guide (Milestone 4+)

`jlc-fab-verify` pairs the offline deterministic verification engine with bidirectional human, AI agent, and EasyEDA Pro workflows—while keeping every source project, exported package, and active PCB canvas **strictly read-only**:

1. **Standalone Interactive `report.html` Workbench**: zero-CDN, single-file offline HTML/SVG workbench generated on every `--report-format html` / `all` run.
2. **Native `.eext` Extension & Bidirectional `jlc-verify-bridge` (`v0.7.2`)**:
   - **Mode A — Offline Read-Only JSON Inspector**: Zero local server required; load `verify_findings.json` or `agent_report.json` directly inside EasyEDA Pro.
   - **Mode B — One-Click Live PCB & External Variant Verification (`POST /verify-live`, `POST /verify`, `POST /variants`)**: Export Gerber/BOM/CPL straight from the open PCB or verify an external manufacturing archive with `.evar` variant selection, inline Gerber copper evidence crops, and one-click **Copy AI Fix Prompt**.
   - **Mode C — Live AI MCP ↔ Bridge ↔ `.eext` Loop**: AI coding agents calling `jlc-verify-mcp` (`verify_fab_package` / `locate_finding_in_easyeda`) push updates and locate instructions straight to `jlc-verify-bridge` (`127.0.0.1:49635`), highlighting and zooming inside EasyEDA Pro without requiring third-party gateway plugins (while retaining `Run API Gateway` fallback on `127.0.0.1:49620–49629`).

---

## 1. Interactive Single-File `report.html` Workbench

When running:

```bash
jlc-verify --project ./examples/board_a_2layer/project --package ./examples/board_a_2layer/fab_clean.zip --out ./out_board_a
```

`out_board_a/report.html` embeds:
- Dual interactive Top / Bottom / Split (plus dynamic **`Inner1..InnerN`** for 4/6/8+ layer boards) SVG viewports with aligned 1-bit Gerber copper overlays, **Chinese / English toggle** (defaults to Chinese with plain-language `zh_*` cards), live ENIG theme sync over loopback, wheel zoom, drag pan, live `(mm | mil)` cursor readout, and layer visibility toggles (`Outline`, `Copper`, `Pads`, `Mask/Paste`, `Drills/Vias`, `Findings`).
- Severity pills (`All`, `Fatal`, `Error`, `Warn`), check/layer dropdowns, instant search, and `List` / `Grouped by Root Cause` views.
- Right-side Defect Inspector showing expected vs. actual deltas, EasyEDA Pro remediation steps, base64-inlined high-resolution PNG crop lightbox, **Copy Fix Plan (MD)**, **Copy Locate JS**, and **Locate in EasyEDA Pro**.
- **Hand-Solder Interactive BOM (`iBOM`) tab**: groups fitted/DNP components by value, package, side, and LCSC part number; supports **LCSC bag QR / `Cxxxx` quick-scan & highlight** (auto-switching to split view for double-sided parts), **canvas reverse lookup** (click any part on the PCB to highlight its group), **SMT `Pin-1` / polarity arrows layer**, **`1:1` real-scale printable footprint check sheet** (`50.0 mm` ruler), `Print Map` (`@media print`), quick mark-soldered persistence in `localStorage`, keyboard navigation (`↑/↓/J/K`), and full ZH/EN toggle.
- **Revision Copper Diff & Reusable GitHub Action (`v0.7.0`)**: `jlc-verify diff` / MCP `diff_fab_revisions` generate 1-bit Red/Green/Gray copper diff PNGs, `fab_diff.md`, and zero-CDN `diff_report.html`; repo-root `action.yml` enables 6-line PR automated verification & review comments.
- **Always-Visible Free-Proto & Cost-Saving Checklist**: green/amber/grey chips clearly separate locally verified static rules (`board size`, `min drill`, `fine-pitch BGA <0.50mm`) from manual checkout items (`1.6mm thickness / 4–6L green mask / no panelization / ENIG area ≤20% / account coupon tier`).
- Clean **PASS** runs display a green verification badge while keeping the Top/Bottom interactive PCB viewport active.

---

## 2. Native EasyEDA Pro Extension (`.eext`)

Build the deterministic `.eext` archive:

```bash
python scripts/build_eext.py
```

This outputs [`jlc-fab-verify-inspector.eext`](../extensions/easyeda-pro/jlc-fab-verify-inspector.eext).

Install inside EasyEDA Pro (`>= V2.2.0` / `V4.1.70+`):
1. Open **高级 (Advanced) -> 扩展管理器 (Extension Manager) -> 导入 (Import)** and select `extensions/easyeda-pro/jlc-fab-verify-inspector.eext`.
2. Open **已安装 -> 配置** and enable **显示在顶部菜单** and **允许外部交互** (required for local `127.0.0.1:49635` bridge communication and native path pickers).
3. Open a PCB document -> top menu **FabVerify**:
   - **一键导出并校验当前 PCB** *(One-Click Export & Verify Current PCB)*: exports Gerber/BOM/CPL + reads `.epcb2` truth (or selected `.eprj3` folder) and runs full local verification automatically.
   - **打开制造验证面板...** *(Open Verification Inspector...)*: opens the 3-tab Chinese workbench (`一键实检`, `外部生产包`, `离线 / AI 联动`) with inline Gerber copper evidence crop lightbox and **复制 AI 修复提示词**.
   - **开启 / 关闭 AI 实时联动 (:49635)** *(Toggle Live AI Bridge)*: links the `.eext` extension to local `jlc-verify-bridge` so MCP agent tool calls automatically push reports and zoom the PCB canvas.

---

## 3. Loopback Companion Bridge (`jlc-verify-bridge`) & MCP Integration

Start the loopback companion server (either double-click the zero-Python `jlc-verify-bridge.exe`, or run via Python CLI with/without `--report`):

```bash
# Option 1: Double-click jlc-verify-bridge.exe (starts on 127.0.0.1:49635 with status page http://127.0.0.1:49635/)
# Option 2: Python CLI
jlc-verify-bridge serve --port 49635
# or pre-load an existing output directory:
jlc-verify-bridge serve --report ./out_board_a --port 49635
```

Build the standalone Windows executable and release zip (`dist/jlc-fab-verify-windows-release.zip`):

```bash
python scripts/build_bridge_exe.py --smoke-test
```

### Bridge HTTP Endpoints (Loopback `127.0.0.1` / `localhost` Only)

| Endpoint | Method | Purpose |
| :--- | :--- | :--- |
| `/` | `GET` | Local read-only HTML status & quickstart dashboard |
| `/health` | `GET` | Service status, `extension_connected`, `event_seq`, `gateway` |
| `/report/findings` | `GET` | Current enriched report, alignment summary, crop URLs, and AI fix prompts |
| `/report/crops/<name>.png` | `GET` | Safe single-segment PNG evidence crop serving |
| `/events?since=0&wait=10&client=eext` | `GET` | Long-poll event stream for `.eext` (`report_updated`, `locate`, `clear`, `verify_live`, `highlight`, `open_panel`) |
| `/events/ack` | `POST` | Canvas locate/clear/remote-action execution acknowledgement from `.eext` |
| `/mcp` | `POST` | Zero-Python MCP Streamable HTTP (JSON-RPC 2.0) endpoint exposing all 9 read-only tools |
| `/remote/verify-live` | `POST` | Trigger active PCB export + verification on connected `.eext` and return enriched findings |
| `/remote/control` | `POST` | Read-only canvas view control (`status`, `highlight`, `open_panel`, `open_report`, `clear`) |
| `/autostart` | `GET` / `POST` | Query or toggle silent Windows login autostart (tray-resident companion) |
| `/variants` | `POST` | Read-only `.evar` assembly variant discovery |
| `/verify` | `POST` | Full verification of local `.eprj3` + external package directory or `.zip` |
| `/verify-live` | `POST` | Verification from live `.epcb2` / `.epro2` + `footprint_sources` + Base64 Gerber/BOM/CPL export bundle (`application/json` or `multipart/form-data` with `X-JLC-Fab-Verify: 1`) |
| `/push-report` | `POST` | Push an external CLI/MCP report directory into the live bridge and `.eext` |
| `/report.html` / `/report` | `GET` | Same-origin (`http://127.0.0.1:49635/report.html`) interactive report viewer (supports `?v=<rev>&tab=ibom`) |
| `/open-report` | `POST` | Open the active `report.html` (or hand-solder iBOM with `{"view":"ibom"}`) in the default loopback browser |
| `/badge` | `GET` | Read local offline ENIG-1K genesis badge state (`%LOCALAPPDATA%\FabVerify\enig_badge.json`) |
| `/badge/forge` | `POST` | User-triggered read-only GitHub public Star check & permanent single-machine seal |
| `/badge/theme` | `POST` | Toggle synced Matte Black + 24K ENIG Gold theme across console, panel & `report.html` |
| `/locate` / `/clear` | `POST` | Dispatch via connected `.eext` bridge, falling back to `Run API Gateway` (`49620–49629`) |

When an AI agent runs [`jlc-verify-mcp`](../src/jlc_fab_verify/mcp_server.py):
- `jlc-verify-bridge` binds `127.0.0.1:49635` by default and automatically falls back across `BRIDGE_CANDIDATE_PORTS` (`49635`, `39635`, `29635`, `19635`, `49636`, `49637`) if Windows reserves or another process occupies `49635` (`WSAEACCES 10013` / `EADDRINUSE 10048`). Re-launching `.exe` wakes the existing instance on whichever candidate port it bound.
- `verify_fab_package` automatically discovers and syncs its report to any active local bridge across `BRIDGE_CANDIDATE_PORTS` (fast fail-silent `0.2s–0.25s` timeout if offline; override via `JLC_VERIFY_BRIDGE_URL` or disable with `JLC_VERIFY_DISABLE_BRIDGE_SYNC=1`).
- `locate_finding_in_easyeda` dispatches via the connected `.eext` bridge first and transparently falls back to `Run API Gateway` or deterministic `dry_run` JS output.

### Other `jlc-verify-bridge` Subcommands

```bash
jlc-verify-bridge --version   # or -V
jlc-verify-bridge status
jlc-verify-bridge locate --report ./out_board_a --finding-id F-0001 --dry-run
jlc-verify-bridge locate --report ./out_board_a --finding-id F-0001
jlc-verify-bridge clear
jlc-verify-bridge build-eext --ext-dir ./extensions/easyeda-pro --out ./extensions/easyeda-pro/jlc-fab-verify-inspector.eext
```

---

## 4. Security & Read-Only Boundaries

- **Read-Only APIs Only**: Both `.eext` and `jlc-verify-bridge` exclusively invoke read, export, selection, net highlight, indicator marker, and viewport zoom APIs. They never create, modify, or delete PCB primitives.
- **Loopback-Only Enforcement & CSRF/CORS Hardening**: Outbound probes and the companion HTTP server reject any non-loopback host (`Only 127.0.0.1 and localhost are allowed`), require `Content-Type: application/json` (`415` otherwise; `/verify-live` also accepts `multipart/form-data` with `X-JLC-Fab-Verify: 1`) on all `POST` endpoints, validate request `Origin` headers (`403` for disallowed origins including `Origin: null` across all sensitive `GET`/`POST` endpoints), enforce path-traversal checks on crop filenames, and validate live upload filenames/extensions. Use the same-origin `http://127.0.0.1:49635/report.html` route for live loopback Locate and live ENIG theme sync. The **only** optional outbound network call in the entire companion is the user-triggered read-only GitHub public API lookup inside `POST /badge/forge` (zero project/PCB data ever leaves the machine).
- **Offline XSS-Safe Embedding**: All embedded report JSON is escaped (`</` -> `<\/`, `<!--` -> `<\!--`, Unicode line separators) and rendered via safe DOM APIs (`textContent`).
