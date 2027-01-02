# MCP Server & Zero-Python AI Remote Control Guide

`jlc-fab-verify` ships with **two zero-external-dependency MCP transports** exposing the exact same **9 compact, orthogonal, strictly read-only tools**:

1. **Zero-Python Streamable HTTP (`POST http://127.0.0.1:49635/mcp`)** — built directly into `jlc-verify-bridge.exe` (no Python, no `git clone`, no `PYTHONPATH`). Just double-click `jlc-verify-bridge.exe` and paste the 5-line JSON below into Cursor, Antigravity, Claude Code, Codex, or Cherry Studio.
2. **Stdio MCP (`jlc-verify-mcp` / `python -m jlc_fab_verify.mcp_server`)** — ideal for headless CI, scripts, or local Python installs.

Run `jlc-verify doctor` anytime to inspect Python/OpenCV/Pillow backends, loopback ports (`49635, 39635, 29635, 19635, 49636, 49637`), live bridge status, and print a ready-to-copy MCP JSON snippet.

## Available MCP Capabilities (9 Tools + Skill + 2 Prompts)

- **Live EasyEDA Pro Remote-Control Tools (Strictly Read-Only)**:
  - `verify_open_pcb_in_easyeda`: Remotely triggers the connected EasyEDA Pro `.eext` extension to export the currently open PCB (Gerber + Drill + BOM + CPL), run full 7-check verification + JLCPCB cost-saving tips, refresh the sign-off panel, and return grouped root causes plus `report_html_url` & `ibom_url`.
  - `control_easyeda_view`: Read-only view actions — `status` (bridge/extension/board/last run), `highlight` (select & zoom arbitrary `designators`, `net_names`, and/or `x_mm, y_mm` coordinates with no `finding_id` required), `open_panel`, `open_report` (`overlay` or `ibom` hand-solder view), and `clear`.
- **File, Revision Diff & Closed-Loop Verification Tools**:
  - `diff_fab_revisions`: Read-only 1-bit pixel-level copper diff (Red removed / Green added / Gray unchanged) + structured BOM/CPL/drill ECO + zero-CDN `diff_report.html` between two fabrication packages.
  - `verify_fab_package`: Cross-source verify `.eprj3` vs Gerber/Excellon/BOM/CPL (dir or `.zip`) -> returns `agent_report.json` with grouped root causes and fix steps; automatically syncs to an active local `jlc-verify-bridge` (`127.0.0.1:49635`) unless `JLC_VERIFY_DISABLE_BRIDGE_SYNC=1`.
  - `inspect_project_variants`: Read board summary and `.evar` assembly variants / DNP component lists.
  - `explain_finding`: Inspect specific `finding_id` / `root_cause_code` locations and zoomed `crops/*.png` evidence.
  - `compare_verification_runs`: Diff before/after runs to confirm `RESOLVED` and zero regressions, with anti-cheat **`BASELINE_DRIFT`** detection (catches changed project/variant/layer count, newly skipped checks, or deleted components).
  - `get_verification_capabilities`: Query active checks, exit codes, and scope boundaries.
  - `locate_finding_in_easyeda`: Read-only highlight/zoom locating of a specific `finding_id` from a saved report directory inside EasyEDA Pro.
- **Resource**: `jlc-fab-verify://skill/SKILL.md`
- **Prompts**: `verify_and_diagnose`, `closed_loop_reverify`

> See also [INTERACTIVE_REPORT_AND_EDA_BRIDGE.md](INTERACTIVE_REPORT_AND_EDA_BRIDGE.md) for the offline `report.html` workbench, `.eext` extension, and `jlc-verify-bridge` setup.

---

## Client Configuration Examples

### 0. Zero-Python Streamable HTTP (Recommended — Works in Cursor / Antigravity / Claude Code / Codex / Cherry Studio)

Start `jlc-verify-bridge.exe` (or `jlc-verify-bridge serve`) and click **「🤖 复制 AI 接入配置」** in the bridge window, or paste:

```json
{
  "mcpServers": {
    "jlc-fab-verify": {
      "url": "http://127.0.0.1:49635/mcp"
    }
  }
}
```

> Loopback-only (`127.0.0.1` / `localhost`) with Origin validation against browser CSRF. If Windows reserves port `49635`, the bridge automatically switches to `39635 / 29635 / 19635 / 49636 / 49637` and displays the live `/mcp` URL in its status window.

> Replace `/path/to/jlc-fab-verify` with your local clone path (e.g. `~/workspace/jlc-fab-verify`). If you installed the package with `pip install .` or `pip install -e .`, you can also invoke `jlc-verify-mcp` directly without `PYTHONPATH`.

### 1. Antigravity / Cursor / Claude Desktop (`mcpServers` JSON)

```json
{
  "mcpServers": {
    "jlc-fab-verify": {
      "command": "python",
      "args": ["-m", "jlc_fab_verify.mcp_server"],
      "env": {
        "PYTHONPATH": "/path/to/jlc-fab-verify/src"
      }
    }
  }
}
```

### 2. Claude Code (`claude mcp add`)

```bash
claude mcp add jlc-fab-verify -e PYTHONPATH=/path/to/jlc-fab-verify/src -- python -m jlc_fab_verify.mcp_server
```

### 3. OpenAI Codex CLI (`~/.codex/config.toml`)

```toml
[mcp_servers.jlc_fab_verify]
command = "python"
args = ["-m", "jlc_fab_verify.mcp_server"]

[mcp_servers.jlc_fab_verify.env]
PYTHONPATH = "/path/to/jlc-fab-verify/src"
```

### 4. Gemini CLI (`~/.gemini/settings.json`)

```json
{
  "mcpServers": {
    "jlc-fab-verify": {
      "command": "python",
      "args": ["-m", "jlc_fab_verify.mcp_server"],
      "env": {
        "PYTHONPATH": "/path/to/jlc-fab-verify/src"
      }
    }
  }
}
```

### 5. Shell / CLI-Only Fallback (Works in Any Agent with Bash/PowerShell)

```bash
PYTHONPATH=src python -m jlc_fab_verify \
  --project examples/board_c_variant/project \
  --package examples/board_c_variant/fab_default_clean.zip \
  --variant lite \
  --out ./tmp_out/board_c_lite \
  --report-format agent \
  --overlay-format none \
  --stdout
```

stdout prints pure `agent_report.json` while status logs go cleanly to stderr.

---

## Real-Board Closed-Loop Walkthrough

1. **Board-A (2-Layer Natural Unrouted `net_open`)**:
   - `verify_fab_package("examples/board_a_2layer/project", "examples/board_a_2layer/fab_clean.zip")`
   - Returns `verdict: "FAIL"`, `COPPER_NET_OPEN` on `GND` (`C1`, `top`, `(7.338, 6.382)` mm) and `VCC` (`R6`, `top`, `(29.679, 19.979)` mm).
2. **Board-C (4-Layer Native `.evar` Variant DNP Leak)**:
   - `inspect_project_variants("examples/board_c_variant/project")` discovers `"lite": ["C1", "R1", "R2"]`.
   - Verifying `fab_default_clean.zip` with `variant="lite"` flags `DNP_VARIANT_LEAK_CPL` + `DNP_VARIANT_LEAK_BOM` on `C1, R1, R2`.
   - Re-exporting a clean `lite` package (with `C1, R1, R2` omitted) and re-verifying with `variant="lite"` yields `verdict: "PASS"`, and `compare_verification_runs` reports `closed_loop_status: "RESOLVED"`. (Attempting to switch `variant="lite"` -> `"default"` without fixing the `lite` export is blocked with `closed_loop_status: "BASELINE_DRIFT"`.)
