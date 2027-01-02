# Contributing to `jlc-fab-verify`

Thank you for helping make pre-fab PCB verification safer and zero-false-positive for hardware engineers!

## Development Setup

```bash
git clone https://github.com/xuxiaojiu0701-collab/jlc-fab-verify.git
cd jlc-fab-verify
pip install -e ".[fab]"
```

## Required Engineering Invariants

Before opening a Pull Request, please preserve all project invariants:

1. **Strictly Read-Only**: Never modify `examples/` or `schema/v1.0/` (frozen v1.0 contracts with `additionalProperties: false`), and never write inside user project/package input paths.
2. **No GUI Launches in Automation**: Automated checks and tests must never spawn `lceda-pro.exe` GUI.
3. **Zero `innerHTML` UI Guardrail**: All 6 UI files (`eda_bridge.py`, `html_report.py`, `fab_diff.py`, `iframe/index.html`, `build_pages_site.py`, `run_demo_showcase.py`) must use safe DOM APIs (`createElement` / `textContent`) only.
4. **Cross-Platform LF `.eext` Parity**: After editing any file under `extensions/easyeda-pro/`, run `python scripts/build_eext.py` and keep `extension.json`'s `description` key synchronized with `locales/zh-Hans.json` and `locales/en.json`.
5. **No Local Path Leaks**: Tracked Markdown and source files must never contain local machine paths (`file:///C:/...`, `C:\Users\...`).

## Verification Gates

Run the full local validation suite before submitting:

```bash
python validate_contracts.py
python -m unittest discover -s tests -v
python tests/mutation_suite.py --board all
node --check extensions/easyeda-pro/src/index.js
```

## Reporting False Positives / False Negatives

When reporting a parser or verification issue, please attach:
- Output of `jlc-verify doctor`
- Relevant Gerber/Excellon/BOM/CPL header snippet (anonymized if proprietary)
- Expected vs. actual finding code (`root_cause_code`)
