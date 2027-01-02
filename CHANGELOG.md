# Changelog

All notable changes to `jlc-fab-verify` (**FabVerify 制造验证助手**) are documented here.
For the EasyEDA Pro extension-specific changelog bundled inside `.eext`, see [extensions/easyeda-pro/CHANGELOG.md](extensions/easyeda-pro/CHANGELOG.md).

## [0.7.2] - 2027-01-02

### Added (High-Relevance Ecosystem Upgrades)
- **3-Mode Copper Revision Diff Viewer (`diff_report.html`)**: Added **叠加 Diff (Overlay)**, **卷帘滑块 (Swipe Curtain)**, and **闪烁对比 (Blink)** modes with dynamic legend, zoom-invariant swipe divider, and cursor-centered wheel zoom (zero-CDN, zero-`innerHTML`).
- **Audited Diff Risk Waivers (`--ignore-risk` / `ignore_risk_codes` / `ignore-diff-risks`)**: Waive expected ECO changes transparently into `waived_risk_flags` and `「已豁免告警（留痕）」` without silent suppression, plus `--fail-on-risk` / `--fail-on-warn` CI gates.
- **Tamper-Evident Sign-Off Evidence Pack (`evidence_manifest.json` + `jlc-verify verify-pack`)**: Every verification report (all formats including `md`), `jlc-verify diff` output, GitHub Action artifact, and showcase pack emits a full-manifest SHA-256 `evidence_manifest.json` verified offline by `jlc-verify verify-pack <report_dir>`.
- **Export Directory Watch Mode (`jlc-verify watch`)**: Automatically detects new/updated EasyEDA Pro `.zip` exports with partial-write debounce and runs isolated read-only verification loops.
- **In-EDA Panel `free_proto_checklist` Pills**: EasyEDA Pro extension panel (`iframe/index.html`) and offline quick-check now display the same green/amber/grey checklist pills as `report.html` and PR comments.
- **GitHub Pages Live Diff & iBOM Showcase**: Added live interactive `06_board_b_revision_diff/diff_report.html` tab, direct `?tab=ibom` hand-solder tab, `demo_ibom_workbench.png`, copyable `/mcp` + `action.yml` cards, and full absolute-path sanitization.
- **OSS Governance Files**: Added root `SECURITY.md`, `CONTRIBUTING.md`, and `CHANGELOG.md`.

### Fixed (Dual Deep-Audit P0 & P1 Hardening)
- Fixed `NameError: _track_auto_temp_dir` when MCP `diff_fab_revisions` omits `out_dir`; added strict `resolution_um` / `bool` / `ignore_risk_codes` validation, `_VERIFY_EXEC_LOCK`, and active/bridge-pinned temp-dir protection against concurrent eviction.
- Fixed vertical upside-down orientation of `diff_*.png` and `diff_report.html`; added stitched negative-plane outline/cutouts, expanded `a_bbox`, stackup layer sort (`inner1..10`), and CLI `UnsafeArchiveError` / `ValueError` handling.
- Hardened `evidence_manifest.json` (`safety.py` & `visualizer.py`): fixed `source_dir_sha256` key lookup so `project_sha256` is always populated, signed the entire manifest payload (blocking `verdict` / `inputs` / `file_count` forgery), guarded against malformed JSON/types/duplicates/nested manifests, and re-sealed manifests in `github_action_run.py` and `run_demo_showcase.py`.
- Hardened `eda_bridge.py` CORS to route-scoped loopback-only on `/autostart`, `/mcp`, `/remote/*`, `/push-report` and exact `pro.lceda.cn` / `pro.easyeda.com` editor origins; added loopback Host check to `do_OPTIONS`, bounded active session keepalive (including `/verify-live` completion), and fixed temp-dir eviction.
- Fixed `html_report.py` `?tab=findings` / `#findings` / `#overlay` calling nonexistent `setViewMode("findings")`, prioritized hash navigation over `?tab=ibom`, added quoted-JSON LCSC QR key extraction, `.ibom-side-pill` filter reset, and capped tall-board SVG/PNG canvas dimensions (`visualizer.py` + `html_report.py`).
- Fixed `fab_parser.py` Excellon `METRIC,LZ,0000.00000` + body `M71` / `M72` format clobbering (`has_file_format = True`), added Chinese bottom-side aliases (`底面`/`背面`/`底部`/`下层`/`back`/`b.cu`/`2`), header unit propagation (`(mil)`/`(in)`), and `METRIC` 3:3 default / `M30` / inline tool+hit parsing.
- Fixed `extensions/easyeda-pro/src/index.js`: eliminated `Number(null) === 0` bounding-box poisoning in outline arcs/polylines, fixed real `.epcb2` footprint UUID scanning, `POLY` `lastX`/`lastY` tracking, SMD connector filtering, and synced passive rating rules.
- Fixed `check_cpl.py` and `cost_optimizer.py`: replaced falsy `0.0` pad coordinate fallbacks (`or cx`), fixed asymmetric footprint CPL validation, fixed slash-delimited resistor wattage parsing (`100/1W`, `4.7/1W`), added fiducial deduplication, NPTH silkscreen exclusion + arc stroke width, BGA `A1` Pin-1, and deterministic iBOM group IDs.
- Hardened `action.yml` & `scripts/github_action_run.py` (`--no-cache-dir`, `upload-artifact@v7` with `!cancelled()`, whitespace/comma `--ignore-diff-risks` parsing, 60k PR comment cap, `|` escaping, pagination, fork-PR 403 notice, lowercase boolean outputs) and added `./action.yml` + Pages build dogfooding in CI.
- Synced `SKILL.md` (root & `_bundled`) and MCP guides to all **9** read-only tools and expanded zero-`innerHTML` guardrail tests to all 6 UI files.

## [0.7.1] - 2027-01-02
- Docs & JLCEDA Marketplace 6-Ace-Card refresh, synced `demo-ibom-workbench.png` inside `.eext`, aligned `v0.7.1` companion `.exe` & `SHA256SUMS.txt`.

## [0.7.0] - 2027-01-02
- Added 1-bit pixel-level copper revision diff + structured ECO (`jlc-verify diff` / `diff_fab_revisions`), reusable GitHub Action (`action.yml`), benchmark iBOM workbench (LCSC QR scan, reverse lookup, Pin-1 arrows, 1:1 physical pad print), silkscreen/fiducial/BGA advisories, and 8 P0–P2 audit fixes.

## [0.6.4] - 2027-01-02
- Fixed domestic JLC 1–6L `10×10~100×100mm` static rules, `mΩ`/`MΩ` + voltage/tolerance rating merges, `%LPC*` composite thermal macros, thread-safe `/mcp` + Host header validation, Node 24 CI, and LF-normalized `.eext` parity.
