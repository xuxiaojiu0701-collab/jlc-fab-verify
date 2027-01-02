# Security Policy

## Security & Privacy Architecture

`jlc-fab-verify` (**FabVerify 制造验证助手**) is designed from first principles as a **strictly read-only, offline, loopback-only** hardware verification engine:

1. **Read-Only Source Guarantee**: Source `.eprj3` / `.epcb2` / `.esch2` / `.evar` projects and exported manufacturing packages (`.zip` or directories) are never modified. Output isolation (`assert_output_dir_isolated`) blocks `--out` inside any input directory before any write occurs, and SHA-256 verification confirms inputs remain unchanged.
2. **Archive Hardening**: All `.zip` archives (including nested Gerber archives) are extracted through `safe_extract_zip`, blocking Zip Slip (`../`), absolute paths, symlinks, and Zip Bombs (cumulative uncompressed size & entry count budgets).
3. **Loopback-Only Bridge & Route-Scoped CORS**:
   - `jlc-verify-bridge` binds exclusively to `127.0.0.1` or `localhost` and validates the `Host` header against DNS rebinding.
   - Privileged local routes (`/autostart`, `/mcp`, `/remote/*`, `/push-report`) allow only loopback `Origin` headers.
   - EasyEDA Pro editor web routes allow only exact official editor origins (`https://pro.lceda.cn`, `https://pro.easyeda.com`); `Origin: null` and wildcard subdomains are rejected.
4. **Zero-CDN & Zero-`innerHTML` UI**: All 6 UI-rendering files (`eda_bridge.py`, `html_report.py`, `fab_diff.py`, `extensions/easyeda-pro/iframe/index.html`, `scripts/build_pages_site.py`, `scripts/run_demo_showcase.py`) render strictly offline with zero external CDNs and zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write` sinks (enforced by automated unit tests).
5. **CI & Supply-Chain Hardening**: `action.yml` passes all inputs through `env:` (no direct `${{ inputs.* }}` shell interpolation); release binaries ship with `SHA256SUMS.txt`; verification report directories emit tamper-evident `evidence_manifest.json` verified via `jlc-verify verify-pack`.
6. **Zero Telemetry / Zero Cloud Upload**: Engineering files are never transmitted to external servers. The sole optional outbound request is a user-initiated read-only check of GitHub public Stars when explicitly clicking "铸造沉金铭牌".

## Reporting a Vulnerability

Please report suspected security issues via GitHub Security Advisories or by opening an issue at <https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/issues> (for sensitive findings, omit proprietary PCB files and provide a minimal synthetic reproduction).
