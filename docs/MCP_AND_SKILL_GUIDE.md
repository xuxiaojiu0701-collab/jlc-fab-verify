# MCP Server & Agent Integration Guide

`jlc-fab-verify` ships with a **zero-external-dependency** stdio MCP server (`jlc-verify-mcp` / `python -m jlc_fab_verify.mcp_server`), an LLM-compact `--report-format agent` mode, and a standard Agent Skill ([SKILL.md](../skills/jlc-fab-verify/SKILL.md)) compatible with any modern AI coding assistant.

## Available MCP Capabilities

- **Tools**:
  - `verify_fab_package`: Cross-source verify `.eprj3` vs Gerber/Excellon/BOM/CPL (dir or `.zip`) -> returns `agent_report.json` with grouped root causes and fix steps; automatically syncs to an active local `jlc-verify-bridge` (`127.0.0.1:49635`) unless `JLC_VERIFY_DISABLE_BRIDGE_SYNC=1`.
  - `inspect_project_variants`: Read board summary and `.evar` assembly variants / DNP component lists.
  - `explain_finding`: Inspect specific `finding_id` / `root_cause_code` locations and zoomed `crops/*.png` evidence.
  - `compare_verification_runs`: Diff before/after runs to confirm `RESOLVED` and zero regressions.
  - `get_verification_capabilities`: Query active checks, exit codes, and scope boundaries.
  - `locate_finding_in_easyeda`: Read-only highlight/zoom locating inside a running EasyEDA Pro session — dispatches via connected native `.eext` extension over `jlc-verify-bridge` (`127.0.0.1:49635`) first, falls back to `Run API Gateway` (`127.0.0.1:49620–49629`), or returns deterministic `dry_run` JS payload.
- **Resource**: `jlc-fab-verify://skill/SKILL.md`
- **Prompts**: `verify_and_diagnose`, `closed_loop_reverify`

> See also [INTERACTIVE_REPORT_AND_EDA_BRIDGE.md](INTERACTIVE_REPORT_AND_EDA_BRIDGE.md) for the offline `report.html` workbench, `.eext` extension, and `jlc-verify-bridge` setup.

---

## Client Configuration Examples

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
   - Re-verifying with `variant="default"` (or exporting `lite`) yields `verdict: "PASS"`, and `compare_verification_runs` reports `closed_loop_status: "RESOLVED"`.
