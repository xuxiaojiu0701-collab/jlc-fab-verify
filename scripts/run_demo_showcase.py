"""One-click real-board showcase & verification demo hub for judges and video recording."""

from __future__ import annotations

import argparse
import contextlib
import html
import io
import json
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
TESTS_DIR = ROOT_DIR / "tests"
for entry in (ROOT_DIR, SRC_DIR, TESTS_DIR):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import mutation_suite as ms  # noqa: E402
from jlc_fab_verify import __version__, eda_bridge  # noqa: E402
from jlc_fab_verify.aligner import align_package_to_truth  # noqa: E402
from jlc_fab_verify.cli import main as cli_main  # noqa: E402
from jlc_fab_verify.exit_codes import (  # noqa: E402
    EXIT_DEFECT,
    EXIT_INPUT_ERROR,
    EXIT_PARSE_OR_ALIGN_ERROR,
    EXIT_PASS,
)
from jlc_fab_verify.fab_parser import load_fabrication_package  # noqa: E402
from jlc_fab_verify.runner import get_peak_working_set_mb, run_verification  # noqa: E402
from jlc_fab_verify.safety import (  # noqa: E402
    EVIDENCE_MANIFEST_NAME,
    assert_output_dir_isolated,
    compute_path_sha256,
    write_evidence_manifest,
)
from jlc_fab_verify.truth_extractor import extract_design_truth  # noqa: E402

EXAMPLES_DIR = ROOT_DIR / "examples"


def _board_input_paths() -> dict[str, Path]:
    return {
        "board_a_project": EXAMPLES_DIR / "board_a_2layer" / "project",
        "board_a_package": EXAMPLES_DIR / "board_a_2layer" / "fab_clean.zip",
        "board_b_project": EXAMPLES_DIR / "board_b_4layer" / "project",
        "board_b_package": EXAMPLES_DIR / "board_b_4layer" / "fab_clean.zip",
        "board_c_project": EXAMPLES_DIR / "board_c_variant" / "project",
        "board_c_package": EXAMPLES_DIR / "board_c_variant" / "fab_default_clean.zip",
    }


def _snapshot_hashes(paths: dict[str, Path]) -> dict[str, str]:
    return {key: compute_path_sha256(path) for key, path in paths.items()}


def _invoke_cli_captured(argv: list[str]) -> tuple[int, str, str]:
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        code = cli_main(argv)
    return code, out_buf.getvalue().strip(), err_buf.getvalue().strip()


def _load_agent_summary(out_dir: Path) -> dict[str, Any]:
    agent_path = out_dir / "agent_report.json"
    if not agent_path.is_file():
        return {}
    return json.loads(agent_path.read_text(encoding="utf-8"))


def _load_fab_index(out_dir: Path) -> dict[str, Any]:
    fab_path = out_dir / "fab_package_index.json"
    if not fab_path.is_file():
        return {}
    return json.loads(fab_path.read_text(encoding="utf-8"))


def _sanitize_repo_paths(text: str, extra_roots: tuple[tuple[Path, str], ...] = ()) -> str:
    """Replace absolute local repository/output root paths with portable tokens in showcase outputs."""
    if not text:
        return text
    out = text
    roots: list[tuple[Path, str]] = [*extra_roots, (ROOT_DIR, "<repo>")]
    # Replace longer paths first so nested out_dir under ROOT_DIR is matched cleanly
    roots.sort(key=lambda item: len(str(item[0])), reverse=True)
    for root_path, token in roots:
        resolved = root_path.resolve()
        for variant in {str(root_path), root_path.as_posix(), str(resolved), resolved.as_posix()}:
            if variant:
                out = re.sub(re.escape(variant), token, out, flags=re.IGNORECASE)
    return out


def _sanitize_json_obj(obj: Any, extra_roots: tuple[tuple[Path, str], ...]) -> Any:
    if isinstance(obj, str):
        return _sanitize_repo_paths(obj, extra_roots=extra_roots)
    if isinstance(obj, list):
        return [_sanitize_json_obj(item, extra_roots) for item in obj]
    if isinstance(obj, dict):
        return {k: _sanitize_json_obj(v, extra_roots) for k, v in obj.items()}
    return obj


def _sanitize_and_reseal_pack(sc_dir: Path, out_root: Path) -> None:
    """Sanitize absolute local/CI paths inside showcase report files and re-seal evidence_manifest.json."""
    extra_roots = ((out_root, "<showcase>"),)
    for fname in ("agent_report.json", "design_truth.json", "fab_package_index.json", "fab_diff.json"):
        fp = sc_dir / fname
        if fp.is_file():
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
                cleaned = _sanitize_json_obj(data, extra_roots)
                fp.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
            except (OSError, json.JSONDecodeError):
                pass
    for fname in ("agent_summary.md", "report.md", "fab_diff.md"):
        fp = sc_dir / fname
        if fp.is_file():
            try:
                txt = fp.read_text(encoding="utf-8")
                fp.write_text(_sanitize_repo_paths(txt, extra_roots=extra_roots), encoding="utf-8")
            except OSError:
                pass
    manifest_p = sc_dir / EVIDENCE_MANIFEST_NAME
    if manifest_p.is_file():
        try:
            prev = json.loads(manifest_p.read_text(encoding="utf-8"))
            if isinstance(prev, dict):
                prev_inputs = prev.get("inputs") if isinstance(prev.get("inputs"), dict) else {}
                extra_in = {
                    k: str(v)
                    for k, v in prev_inputs.items()
                    if k not in {"project_sha256", "package_sha256"}
                }
                write_evidence_manifest(
                    sc_dir,
                    tool_version=str(prev.get("tool_version") or __version__),
                    verdict=str(prev.get("verdict") or "PASS"),
                    variant=str(prev.get("variant") or "default"),
                    project_sha256=str(prev_inputs.get("project_sha256") or ""),
                    package_sha256=str(prev_inputs.get("package_sha256") or ""),
                    extra_inputs=extra_in or None,
                )
        except (OSError, json.JSONDecodeError):
            pass


def _extract_root_cause_codes(agent_payload: dict[str, Any], vf_payload: dict[str, Any]) -> list[str]:
    codes: list[str] = []
    for grp in agent_payload.get("root_cause_groups") or agent_payload.get("root_causes") or []:
        code = str(grp.get("root_cause_code") or "").strip()
        if code and code not in codes:
            codes.append(code)
    if not codes:
        for f in vf_payload.get("findings") or []:
            ct = str(f.get("check_type") or "").strip().upper()
            if ct and ct not in codes:
                codes.append(ct)
    return codes


def _scenario_record(
    *,
    scenario_id: str,
    title: str,
    board: str,
    exit_code: int,
    expected_exit_code: int,
    elapsed_sec: float,
    vf: dict[str, Any] | None,
    out_dir: Path,
    highlights: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    findings = list((vf or {}).get("findings") or [])
    counts = dict(((vf or {}).get("summary") or {}).get("counts_by_severity") or {})
    agent_payload = _load_agent_summary(out_dir) if out_dir.is_dir() else {}
    fab_index = _load_fab_index(out_dir) if out_dir.is_dir() else {}
    root_causes = _extract_root_cause_codes(agent_payload, vf or {})
    alignment = fab_index.get("alignment") or {}
    board_meta = agent_payload.get("board") or {}
    report_rel = f"{out_dir.name}/report.html" if (out_dir / "report.html").is_file() else None
    rec: dict[str, Any] = {
        "scenario_id": scenario_id,
        "title": title,
        "board": board,
        "exit_code": exit_code,
        "expected_exit_code": expected_exit_code,
        "passed": exit_code == expected_exit_code,
        "elapsed_sec": round(elapsed_sec, 3),
        "finding_count": len(findings),
        "counts_by_severity": {
            "fatal": int(counts.get("fatal", 0)),
            "error": int(counts.get("error", 0)),
            "warn": int(counts.get("warn", 0)),
        },
        "root_cause_codes": root_causes,
        "alignment": {
            "scale_factor": alignment.get("scale_factor", board_meta.get("scale_factor")),
            "max_residual_mm": alignment.get("max_residual_mm", board_meta.get("max_residual_mm")),
            "passed": alignment.get("passed", board_meta.get("alignment_passed")),
        },
        "report_html_rel": report_rel,
        "agent_report_rel": f"{out_dir.name}/agent_report.json"
        if (out_dir / "agent_report.json").is_file()
        else None,
        "highlights": highlights,
    }
    if extra:
        rec.update(extra)
    return rec


def _render_demo_summary_md(manifest: dict[str, Any]) -> str:
    lines = [
        "# jlc-fab-verify One-Click Judge & Demo Showcase",
        "",
        f"- Tool Version: `{manifest['tool_version']}`",
        f"- Generated At (UTC): `{manifest['generated_at_utc']}`",
        f"- All Scenarios Passed: `{manifest['all_passed']}`",
        f"- Read-Only Source SHA-256 Verified: `{manifest['all_inputs_unchanged']}` (6/6 inputs)",
        f"- Peak Working Set: `{manifest['peak_memory_mb']} MB`",
        f"- Total Elapsed: `{manifest['total_elapsed_sec']} s`",
        "",
        "## Scenario Matrix",
        "",
        "| Scenario | Board | Exit (Actual / Expected) | Findings (F/E/W) | Root Causes | Elapsed | Report |",
        "| :--- | :--- | :---: | :---: | :--- | :---: | :--- |",
    ]
    for sc in manifest["scenarios"]:
        c = sc["counts_by_severity"]
        fe_w = f"{c['fatal']}/{c['error']}/{c['warn']}"
        rcs = ", ".join(f"`{x}`" for x in sc["root_cause_codes"]) or "—"
        rpt = f"[report.html]({sc['report_html_rel']})" if sc.get("report_html_rel") else "N/A (blocked)"
        lines.append(
            f"| `{sc['scenario_id']}` {sc['title']} | {sc['board']} | "
            f"`{sc['exit_code']} / {sc['expected_exit_code']}` | `{fe_w}` | {rcs} | "
            f"{sc['elapsed_sec']} s | {rpt} |"
        )

    lines.extend(
        [
            "",
            "## EasyEDA Pro Live Bridge Quick Command",
            "",
            "```bash",
            "jlc-verify-bridge serve --report ./demo_showcase/02_board_b_compound_defects --port 49635",
            "jlc-verify-bridge locate --report ./demo_showcase/02_board_b_compound_defects --finding-id F-0001 --dry-run",
            "```",
            "",
            "## Source SHA-256 Read-Only Integrity Check",
            "",
            "| Input Key | Relative Path | Unchanged | SHA-256 (prefix) |",
            "| :--- | :--- | :---: | :--- |",
        ]
    )
    for key, info in manifest["sha256_integrity"].items():
        lines.append(
            f"| `{key}` | `{info['relative_path']}` | `{info['unchanged']}` | `{info['before'][:16]}...` |"
        )
    lines.append("")
    return "\n".join(lines)


def _render_demo_hub_html(manifest: dict[str, Any]) -> str:
    """Render zero-CDN, XSS-safe offline HTML Demo Hub page."""
    esc = html.escape
    cards_html: list[str] = []
    for sc in manifest["scenarios"]:
        c = sc["counts_by_severity"]
        is_ok = bool(sc["passed"])
        expected = int(sc["expected_exit_code"])
        if expected == EXIT_PASS:
            badge_cls = "badge-pass"
            badge_txt = "PASS (exit 0)"
        elif expected == EXIT_DEFECT:
            badge_cls = "badge-defect"
            badge_txt = f"DEFECT CAUGHT (exit {sc['exit_code']})"
        else:
            badge_cls = "badge-guard"
            badge_txt = f"BLOCKED (exit {sc['exit_code']})"

        rc_tags = "".join(
            f'<span class="tag">{esc(code)}</span>' for code in sc["root_cause_codes"]
        ) or '<span class="tag tag-clean">CLEAN_ZERO_FINDINGS</span>'

        links: list[str] = []
        if sc.get("report_html_rel"):
            links.append(
                f'<a class="btn btn-primary" href="{esc(sc["report_html_rel"])}">Open report.html</a>'
            )
        if sc.get("agent_report_rel"):
            links.append(
                f'<a class="btn btn-secondary" href="{esc(sc["agent_report_rel"])}">agent_report.json</a>'
            )
        if sc.get("locate_preview_rel"):
            links.append(
                f'<a class="btn btn-secondary" href="{esc(sc["locate_preview_rel"])}">EDA Locate JS</a>'
            )

        sub_html = ""
        if sc.get("subchecks"):
            sub_items = "".join(
                f"<li><code>{esc(str(sub['id']))}</code>: exit=<code>{esc(str(sub['exit_code']))}</code> "
                f"(expected <code>{esc(str(sub['expected_exit_code']))}</code>) &mdash; {esc(str(sub['detail']))}</li>"
                for sub in sc["subchecks"]
            )
            sub_html = f'<ul class="subchecks">{sub_items}</ul>'

        cards_html.append(
            f"""
            <article class="card">
              <div class="card-head">
                <div>
                  <div class="sc-id">{esc(sc['scenario_id'])} · {esc(sc['board'])}</div>
                  <h2>{esc(sc['title'])}</h2>
                </div>
                <span class="badge {badge_cls}">{esc(badge_txt)}</span>
              </div>
              <p class="desc">{esc(sc['highlights'])}</p>
              <div class="metrics">
                <span>Fatal: <strong>{c['fatal']}</strong></span>
                <span>Error: <strong>{c['error']}</strong></span>
                <span>Warn: <strong>{c['warn']}</strong></span>
                <span>Time: <strong>{sc['elapsed_sec']}s</strong></span>
                <span>Gate Check: <strong>{'OK' if is_ok else 'FAIL'}</strong></span>
              </div>
              <div class="tags">{rc_tags}</div>
              {sub_html}
              <div class="actions">{''.join(links)}</div>
            </article>
            """
        )

    sha_rows = "".join(
        f"<tr><td><code>{esc(k)}</code></td><td><code>{esc(v['relative_path'])}</code></td>"
        f"<td><code>{esc(v['before'][:24])}...</code></td>"
        f"<td><span class=\"{'pill-ok' if v['unchanged'] else 'pill-fail'}\">{'UNCHANGED' if v['unchanged'] else 'MODIFIED'}</span></td></tr>"
        for k, v in manifest["sha256_integrity"].items()
    )

    all_ok_badge = (
        '<span class="pill-ok">ALL 5 SHOWCASE GATES VERIFIED · 100% READ-ONLY</span>'
        if manifest["all_passed"] and manifest["all_inputs_unchanged"]
        else '<span class="pill-fail">VERIFICATION FAILED</span>'
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>jlc-fab-verify — Showcase &amp; Judge Demo Hub</title>
<style>
  :root {{
    --bg: #0b1120;
    --panel: #111827;
    --panel-2: #1e293b;
    --border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --green: #10b981;
    --red: #ef4444;
    --amber: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 28px;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Microsoft YaHei", sans-serif;
    line-height: 1.55;
  }}
  .wrap {{ max-width: 1180px; margin: 0 auto; }}
  header {{
    background: linear-gradient(135deg, #0f172a, #172554);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 22px 26px;
    margin-bottom: 22px;
  }}
  h1 {{ margin: 0 0 8px; font-size: 24px; color: #f8fafc; }}
  .subtitle {{ color: var(--muted); margin: 0 0 14px; font-size: 14px; }}
  .summary-bar {{ display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }}
  .stat-chip {{
    background: rgba(15, 23, 42, 0.75);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 6px 12px;
    font-size: 13px;
  }}
  .pill-ok {{
    display: inline-block;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    background: rgba(16, 185, 129, 0.16);
    color: #34d399;
    border: 1px solid rgba(16, 185, 129, 0.4);
  }}
  .pill-fail {{
    display: inline-block;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 600;
    background: rgba(239, 68, 68, 0.2);
    color: #fca5a5;
  }}
  .grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
    gap: 16px;
    margin-bottom: 24px;
  }}
  .card {{
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 18px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  .card-head {{ display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }}
  .sc-id {{ font-size: 12px; color: var(--accent); font-family: ui-monospace, Consolas, monospace; }}
  h2 {{ margin: 4px 0 0; font-size: 17px; color: #f1f5f9; }}
  .desc {{ margin: 0; font-size: 13px; color: var(--muted); }}
  .badge {{
    flex-shrink: 0;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    font-family: ui-monospace, Consolas, monospace;
  }}
  .badge-pass {{ background: rgba(16, 185, 129, 0.18); color: #34d399; border: 1px solid rgba(16, 185, 129, 0.4); }}
  .badge-defect {{ background: rgba(239, 68, 68, 0.18); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.4); }}
  .badge-guard {{ background: rgba(245, 158, 11, 0.18); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.4); }}
  .metrics {{
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    font-size: 12px;
    color: var(--muted);
    background: var(--panel-2);
    border-radius: 8px;
    padding: 8px 10px;
  }}
  .metrics strong {{ color: #f8fafc; }}
  .tags {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .tag {{
    font-size: 11px;
    padding: 2px 8px;
    border-radius: 6px;
    background: rgba(56, 189, 248, 0.14);
    color: #7dd3fc;
    border: 1px solid rgba(56, 189, 248, 0.35);
    font-family: ui-monospace, Consolas, monospace;
  }}
  .tag-clean {{
    background: rgba(16, 185, 129, 0.14);
    color: #6ee7b7;
    border-color: rgba(16, 185, 129, 0.35);
  }}
  .subchecks {{ margin: 0; padding-left: 18px; font-size: 12px; color: var(--muted); }}
  .actions {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: auto; padding-top: 6px; }}
  .btn {{
    text-decoration: none;
    font-size: 12px;
    font-weight: 600;
    padding: 7px 12px;
    border-radius: 8px;
    border: 1px solid var(--border);
  }}
  .btn-primary {{ background: #0284c7; border-color: #0ea5e9; color: #ffffff; }}
  .btn-secondary {{ background: var(--panel-2); color: var(--text); }}
  .section {{
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 18px;
    margin-bottom: 18px;
  }}
  .section h3 {{ margin: 0 0 10px; font-size: 16px; color: #f8fafc; }}
  pre {{
    margin: 0;
    padding: 12px;
    border-radius: 8px;
    background: #020617;
    border: 1px solid var(--border);
    color: #cbd5e1;
    font-size: 12px;
    overflow-x: auto;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }}
  th {{ color: var(--muted); font-weight: 600; }}
  code {{ font-family: ui-monospace, Consolas, monospace; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>jlc-fab-verify &mdash; Judge &amp; Demo Verification Hub</h1>
    <p class="subtitle">Read-only Cross-Source Verification Showcase (#嘉立创EDA AI生态热身赛 · 工具生态赛道)</p>
    <div class="summary-bar">
      {all_ok_badge}
      <span class="stat-chip">Version: <strong>{esc(str(manifest['tool_version']))}</strong></span>
      <span class="stat-chip">Total Time: <strong>{esc(str(manifest['total_elapsed_sec']))} s</strong></span>
      <span class="stat-chip">Peak Memory: <strong>{esc(str(manifest['peak_memory_mb']))} MB</strong></span>
      <span class="stat-chip">Generated UTC: <strong>{esc(str(manifest['generated_at_utc']))}</strong></span>
    </div>
  </header>

  <section class="grid">
    {''.join(cards_html)}
  </section>

  <section class="section">
    <h3>EasyEDA Pro Client Loopback Bridge Quick Commands</h3>
    <pre>jlc-verify-bridge serve --report ./demo_showcase/02_board_b_compound_defects --port 49635
jlc-verify-bridge locate --report ./demo_showcase/02_board_b_compound_defects --finding-id F-0001 --dry-run</pre>
  </section>

  <section class="section">
    <h3>Source Project &amp; Fabrication Package SHA-256 Read-Only Proof</h3>
    <table>
      <thead>
        <tr><th>Input</th><th>Repository Path</th><th>SHA-256 Prefix</th><th>Status</th></tr>
      </thead>
      <tbody>
        {sha_rows}
      </tbody>
    </table>
  </section>
</div>
</body>
</html>
"""


def run_demo_showcase(out_dir: Path) -> dict[str, Any]:
    """Execute the 5-scenario showcase suite read-only and emit the offline Demo Hub."""
    out_path = Path(out_dir).resolve()
    board_inputs = _board_input_paths()
    assert_output_dir_isolated(
        out_path,
        [
            EXAMPLES_DIR / "board_a_2layer",
            EXAMPLES_DIR / "board_b_4layer",
            EXAMPLES_DIR / "board_c_variant",
        ],
    )
    before_hashes = _snapshot_hashes(board_inputs)

    out_path.mkdir(parents=True, exist_ok=True)
    mut_dir = out_path / "_mutated_packages"
    mut_dir.mkdir(parents=True, exist_ok=True)

    suite_t0 = time.perf_counter()
    scenarios: list[dict[str, Any]] = []

    board_b_proj = board_inputs["board_b_project"]
    board_b_zip = board_inputs["board_b_package"]
    board_c_proj = board_inputs["board_c_project"]
    board_c_zip = board_inputs["board_c_package"]
    board_a_proj = board_inputs["board_a_project"]
    board_a_zip = board_inputs["board_a_package"]

    # Pre-read alignment/pads from Board-B (read-only) to place exact compound defects
    dt_b = extract_design_truth(board_b_proj)
    pads_b = {(str(p["designator"]), str(p["pad_number"])): p for p in dt_b["pads"]}
    pkg_idx_b = align_package_to_truth(dt_b, load_fabrication_package(board_b_zip))
    al_b = pkg_idx_b["alignment"]
    dx_b, dy_b = float(al_b["dx_mm"]), float(al_b["dy_mm"])
    p_u1_32 = pads_b[("U1", "32")]
    p_u1_33 = pads_b[("U1", "33")]
    p_j2_1 = pads_b[("J2", "1")]

    # Scenario 1: 01_board_b_clean
    s1_dir = out_path / "01_board_b_clean"
    t0 = time.perf_counter()
    s1_code, s1_vf, _ = run_verification(
        project_path=board_b_proj,
        truth_path=None,
        package_path=board_b_zip,
        out_dir=s1_dir,
        report_format="all",
        overlay_format="both",
    )
    s1_dt = time.perf_counter() - t0
    if s1_code != EXIT_PASS or s1_vf is None or len(s1_vf.get("findings") or []) != 0:
        raise RuntimeError(f"Scenario 01 expected PASS with 0 findings, got code={s1_code}")
    scenarios.append(
        _scenario_record(
            scenario_id="01_board_b_clean",
            title="4L Clean Reference Baseline (294 Parts / 4 G85 Slots)",
            board="Board-B (4L)",
            exit_code=s1_code,
            expected_exit_code=EXIT_PASS,
            elapsed_sec=s1_dt,
            vf=s1_vf,
            out_dir=s1_dir,
            highlights="0 false positives; rigid alignment residual <= 0.0004 mm; Top/Bottom overlays + report.html ready.",
        )
    )

    # Scenario 2: 02_board_b_compound_defects
    compound_zip = mut_dir / "board_b_compound_defects.zip"

    def _mutate_compound_nested(files: dict[str, bytes]) -> None:
        files["Gerber_TopLayer.GTL"] = ms.mutate_gerber_add_bridge(
            files["Gerber_TopLayer.GTL"].decode("utf-8"),
            p_u1_32["x_mm"] - dx_b,
            p_u1_32["y_mm"] - dy_b,
            p_u1_33["x_mm"] - dx_b,
            p_u1_33["y_mm"] - dy_b,
            width_mm=0.20,
        ).encode("utf-8")
        new_main, _ = ms.mutate_excellon_delete_hole(
            files["Drill_PTH_Through.DRL"].decode("utf-8"),
            p_j2_1["x_mm"] - dx_b,
            p_j2_1["y_mm"] - dy_b,
        )
        files["Drill_PTH_Through.DRL"] = new_main.encode("utf-8")
        if "Drill_PTH_Through_Via.DRL" in files:
            new_via, _ = ms.mutate_excellon_delete_hole(
                files["Drill_PTH_Through_Via.DRL"].decode("utf-8"),
                p_j2_1["x_mm"] - dx_b,
                p_j2_1["y_mm"] - dy_b,
            )
            files["Drill_PTH_Through_Via.DRL"] = new_via.encode("utf-8")

    ms.build_mutated_zip(
        board_b_zip,
        compound_zip,
        nested_mutator=_mutate_compound_nested,
        cpl_mutator=lambda raw: ms.mutate_cpl_rotate_component(raw, "U1", 90.0),
        bom_mutator=lambda raw: ms.mutate_bom_xlsx_remove_designator(raw, "C14"),
        pygerber_mode="auto",
    )

    s2_dir = out_path / "02_board_b_compound_defects"
    t0 = time.perf_counter()
    s2_code, s2_vf, _ = run_verification(
        project_path=board_b_proj,
        truth_path=None,
        package_path=compound_zip,
        out_dir=s2_dir,
        report_format="all",
        overlay_format="both",
    )
    s2_dt = time.perf_counter() - t0
    s2_types = {str(f.get("check_type") or "") for f in (s2_vf or {}).get("findings") or []}
    required_types = {"net_short", "drill", "cpl", "bom_cpl"}
    if s2_code != EXIT_DEFECT or s2_vf is None or not required_types.issubset(s2_types):
        raise RuntimeError(
            f"Scenario 02 expected EXIT_DEFECT with {sorted(required_types)}, got code={s2_code}, types={sorted(s2_types)}"
        )

    normalized_s2 = eda_bridge.load_findings_from_path(s2_dir)
    s2_findings = list(normalized_s2.get("findings") or [])
    top_fatal = next((f for f in s2_findings if f.get("severity") == "fatal"), s2_findings[0])
    locate_js = eda_bridge.build_locate_script(top_fatal, zoom=True)
    locate_preview_path = s2_dir / "eda_locate_preview.json"
    locate_preview_path.write_text(
        json.dumps(
            {
                "finding_id": top_fatal.get("finding_id"),
                "severity": top_fatal.get("severity"),
                "check_type": top_fatal.get("check_type"),
                "root_cause_code": top_fatal.get("root_cause_code"),
                "designators": top_fatal.get("designators"),
                "net_names": top_fatal.get("net_names"),
                "dry_run_locate_js": locate_js,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    scenarios.append(
        _scenario_record(
            scenario_id="02_board_b_compound_defects",
            title="Compound Defects (Copper Short + Missing Drill + CPL +90° + BOM Missing)",
            board="Board-B (4L)",
            exit_code=s2_code,
            expected_exit_code=EXIT_DEFECT,
            elapsed_sec=s2_dt,
            vf=s2_vf,
            out_dir=s2_dir,
            highlights="Intercepts U1:32-33 copper bridge, J2:1 missing PTH drill, U1 CPL +90 deg, and C14 missing from BOM .xlsx with crops + EDA locate JS.",
            extra={"locate_preview_rel": "02_board_b_compound_defects/eda_locate_preview.json"},
        )
    )

    # Scenario 3: 03_board_c_variant_lite_leak
    s3_dir = out_path / "03_board_c_variant_lite_leak"
    t0 = time.perf_counter()
    s3_code, s3_vf, _ = run_verification(
        project_path=board_c_proj,
        truth_path=None,
        package_path=board_c_zip,
        variant="lite",
        out_dir=s3_dir,
        report_format="all",
        overlay_format="both",
    )
    s3_dt = time.perf_counter() - t0
    s3_bom_des: set[str] = set()
    for f in (s3_vf or {}).get("findings") or []:
        if f.get("check_type") == "bom_cpl":
            s3_bom_des.update(str(d) for d in (f.get("designators") or []))
    if s3_code != EXIT_DEFECT or s3_vf is None or not {"C1", "R1", "R2"}.issubset(s3_bom_des):
        raise RuntimeError(
            f"Scenario 03 expected lite DNP leak for C1/R1/R2, got code={s3_code}, bom_des={sorted(s3_bom_des)}"
        )
    scenarios.append(
        _scenario_record(
            scenario_id="03_board_c_variant_lite_leak",
            title="Native .evar Variant 'lite' DNP Leak Guard",
            board="Board-C (4L .evar)",
            exit_code=s3_code,
            expected_exit_code=EXIT_DEFECT,
            elapsed_sec=s3_dt,
            vf=s3_vf,
            out_dir=s3_dir,
            highlights="Parses native EasyEDA .evar + .esch2 UUIDs and intercepts DNP components C1, R1, R2 leaked in default CPL/BOM.",
        )
    )

    # Scenario 4: 04_board_a_2layer_natural_open
    s4_dir = out_path / "04_board_a_2layer_natural_open"
    t0 = time.perf_counter()
    s4_code, s4_vf, _ = run_verification(
        project_path=board_a_proj,
        truth_path=None,
        package_path=board_a_zip,
        out_dir=s4_dir,
        report_format="all",
        overlay_format="both",
    )
    s4_dt = time.perf_counter() - t0
    s4_findings = list((s4_vf or {}).get("findings") or [])
    s4_types = {str(f.get("check_type") or "") for f in s4_findings}
    s4_nets = {str(n) for f in s4_findings for n in (f.get("net_names") or [])}
    if s4_code != EXIT_DEFECT or s4_vf is None or s4_types != {"net_open"} or not {"GND", "VCC"}.issubset(s4_nets):
        raise RuntimeError(
            f"Scenario 04 expected ONLY net_open on GND/VCC, got code={s4_code}, types={s4_types}, nets={s4_nets}"
        )
    scenarios.append(
        _scenario_record(
            scenario_id="04_board_a_2layer_natural_open",
            title="2L Unrouted Copper Connectivity Detection (Natural GND/VCC Open)",
            board="Board-A (2L)",
            exit_code=s4_code,
            expected_exit_code=EXIT_DEFECT,
            elapsed_sec=s4_dt,
            vf=s4_vf,
            out_dir=s4_dir,
            highlights="1-bit raster engine detects natural unrouted copper opens on GND and VCC with zero false positives across all other 6 checks.",
        )
    )

    # Scenario 5: 05_guardrails_anticheat_and_security (5a scale 1%, 5b Zip Slip, 5c --out conflict)
    scale_zip = mut_dir / "board_b_scale_1pct.zip"
    ms.build_mutated_zip(
        board_b_zip,
        scale_zip,
        nested_mutator=lambda files: files.__setitem__(
            "Gerber_BoardOutlineLayer.GKO",
            ms.mutate_gerber_scale_outline(files["Gerber_BoardOutlineLayer.GKO"].decode("utf-8"), 1.01).encode("utf-8"),
        ),
        pygerber_mode="auto",
    )
    s5_scale_dir = out_path / "05_guardrails_scale_1pct"
    t0 = time.perf_counter()
    s5a_code, s5a_vf, _ = run_verification(
        project_path=board_b_proj,
        truth_path=None,
        package_path=scale_zip,
        out_dir=s5_scale_dir,
        report_format="all",
        overlay_format="both",
    )
    s5a_findings = list((s5a_vf or {}).get("findings") or [])
    if s5a_code != EXIT_PARSE_OR_ALIGN_ERROR or not any(
        f.get("check_type") == "alignment" and f.get("severity") == "fatal" for f in s5a_findings
    ):
        raise RuntimeError(f"Scenario 5a expected alignment fatal (code 4), got code={s5a_code}")

    zipslip_path = mut_dir / "malicious_zipslip.zip"
    with zipfile.ZipFile(zipslip_path, "w") as zf:
        zf.writestr("../evil_escape.txt", "blocked-zip-slip")
    s5b_code, _, s5b_err = _invoke_cli_captured(
        [
            "--project",
            str(board_b_proj),
            "--package",
            str(zipslip_path),
            "--out",
            str(out_path / "05_guardrails_zipslip_out"),
            "--report-format",
            "json",
            "--overlay-format",
            "none",
        ]
    )
    if s5b_code != EXIT_INPUT_ERROR or (out_path / "evil_escape.txt").exists():
        raise RuntimeError(f"Scenario 5b Zip Slip expected exit 2, got code={s5b_code}, err={s5b_err}")

    conflict_probe = board_b_proj / "_conflict_probe"
    s5c_code, _, s5c_err = _invoke_cli_captured(
        [
            "--project",
            str(board_b_proj),
            "--package",
            str(board_b_zip),
            "--out",
            str(conflict_probe),
            "--report-format",
            "json",
            "--overlay-format",
            "none",
        ]
    )
    if s5c_code != EXIT_INPUT_ERROR or conflict_probe.exists():
        raise RuntimeError(f"Scenario 5c --out conflict expected exit 2, got code={s5c_code}, err={s5c_err}")

    s5_dt = time.perf_counter() - t0
    scenarios.append(
        _scenario_record(
            scenario_id="05_guardrails_anticheat_and_security",
            title="Anti-Cheat Scale Block (+1%) & Security Guardrails (Zip Slip / Out Conflict)",
            board="Board-B Security",
            exit_code=s5a_code,
            expected_exit_code=EXIT_PARSE_OR_ALIGN_ERROR,
            elapsed_sec=s5_dt,
            vf=s5a_vf,
            out_dir=s5_scale_dir,
            highlights="Blocks 1.01x outline scaling cheat (exit 4), Zip Slip '../evil_escape.txt' archive (exit 2), and --out inside --project (exit 2).",
            extra={
                "subchecks": [
                    {
                        "id": "5a_scale_1pct",
                        "exit_code": s5a_code,
                        "expected_exit_code": EXIT_PARSE_OR_ALIGN_ERROR,
                        "passed": s5a_code == EXIT_PARSE_OR_ALIGN_ERROR,
                        "detail": "Anti-cheat rigid alignment blocks 1.01x scaling",
                    },
                    {
                        "id": "5b_zip_slip",
                        "exit_code": s5b_code,
                        "expected_exit_code": EXIT_INPUT_ERROR,
                        "passed": s5b_code == EXIT_INPUT_ERROR,
                        "detail": _sanitize_repo_paths(s5b_err) or "Blocked ../evil_escape.txt",
                    },
                    {
                        "id": "5c_output_path_conflict",
                        "exit_code": s5c_code,
                        "expected_exit_code": EXIT_INPUT_ERROR,
                        "passed": s5c_code == EXIT_INPUT_ERROR,
                        "detail": _sanitize_repo_paths(s5c_err) or "Blocked --out inside --project",
                    },
                ]
            },
        )
    )

    # Sanitize local/CI absolute paths in all scenario outputs and re-seal evidence manifests
    for sc_dir in (
        out_path / "01_board_b_clean",
        out_path / "02_board_b_compound_defects",
        out_path / "03_board_c_variant_lite_leak",
        out_path / "04_board_a_2layer_natural_open",
        out_path / "05_guardrails_scale_1pct",
    ):
        if sc_dir.is_dir():
            _sanitize_and_reseal_pack(sc_dir, out_path)

    # Verify source projects & archives remained 100% unmodified
    after_hashes = _snapshot_hashes(board_inputs)
    sha256_integrity: dict[str, dict[str, Any]] = {}
    all_unchanged = True
    for key, path in board_inputs.items():
        b_hash = before_hashes[key]
        a_hash = after_hashes[key]
        same = b_hash == a_hash
        if not same:
            all_unchanged = False
        sha256_integrity[key] = {
            "relative_path": path.relative_to(ROOT_DIR).as_posix(),
            "before": b_hash,
            "after": a_hash,
            "unchanged": same,
        }
    if not all_unchanged:
        raise RuntimeError("Read-only integrity check FAILED: source example SHA-256 changed!")

    all_passed = all(sc["passed"] for sc in scenarios) and all(
        sub["passed"]
        for sc in scenarios
        for sub in (sc.get("subchecks") or [])
    )

    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "tool_version": __version__,
        "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "total_elapsed_sec": round(time.perf_counter() - suite_t0, 3),
        "peak_memory_mb": round(get_peak_working_set_mb(), 3),
        "all_passed": all_passed,
        "all_inputs_unchanged": all_unchanged,
        "scenarios": scenarios,
        "sha256_integrity": sha256_integrity,
    }

    (out_path / "demo_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    (out_path / "DEMO_SUMMARY.md").write_text(_render_demo_summary_md(manifest), encoding="utf-8")
    (out_path / "index.html").write_text(_render_demo_hub_html(manifest), encoding="utf-8")
    return manifest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_demo_showcase",
        description="Run the 5-scenario jlc-fab-verify showcase and emit offline HTML Demo Hub.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("./demo_showcase"),
        help="Output directory for showcase reports and index.html (default: ./demo_showcase).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    manifest = run_demo_showcase(args.out)
    print(
        f"[demo-showcase] all_passed={manifest['all_passed']} "
        f"inputs_unchanged={manifest['all_inputs_unchanged']} "
        f"scenarios={len(manifest['scenarios'])} "
        f"elapsed={manifest['total_elapsed_sec']}s "
        f"peak_mb={manifest['peak_memory_mb']} "
        f"hub='{Path(args.out).resolve() / 'index.html'}'"
    )
    return 0 if manifest["all_passed"] and manifest["all_inputs_unchanged"] else 1


if __name__ == "__main__":
    sys.exit(main())
