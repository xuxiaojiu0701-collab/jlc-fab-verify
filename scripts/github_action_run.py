"""Reusable GitHub Action runner for jlc-fab-verify (PR review comment + step summary + outputs)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jlc_fab_verify import __version__  # noqa: E402
from jlc_fab_verify.fab_diff import diff_fabrication_packages  # noqa: E402
from jlc_fab_verify.runner import run_verification  # noqa: E402
from jlc_fab_verify.safety import (  # noqa: E402
    EVIDENCE_MANIFEST_NAME,
    OutputPathConflictError,
    assert_output_dir_isolated,
    write_evidence_manifest,
)

COMMENT_MARKER = "<!-- jlc-fab-verify-pr-comment -->"


def _build_pr_markdown(
    verify_findings: dict[str, Any] | None,
    exit_code: int,
    *,
    variant: str,
    cost_tips: dict[str, Any] | None = None,
    diff_result: dict[str, Any] | None = None,
    diff_warning: str | None = None,
) -> str:
    lines: list[str] = [COMMENT_MARKER]
    if verify_findings is None:
        lines.extend(
            [
                f"## ❌ jlc-fab-verify (`v{__version__}`) — 核验未完成 (exit `{exit_code}`)",
                "",
                "请检查 Action 日志以确认工程路径、生产包路径或配准反作弊门禁结果。",
            ]
        )
        return "\n".join(lines) + "\n"

    summary = verify_findings.get("summary") or {}
    counts = summary.get("counts_by_severity") or {}
    status = str(summary.get("status") or "fail").upper()
    badge = "✅ PASS" if status == "PASS" and exit_code == 0 else "❌ FAIL"
    layers = int(verify_findings.get("layer_count") or 0)
    fatal_c = int(counts.get("fatal") or 0)
    err_c = int(counts.get("error") or 0)
    warn_c = int(counts.get("warn") or 0)

    lines.extend(
        [
            f"## {badge} — `jlc-fab-verify` 制造包核验报告 (`v{__version__}`)",
            "",
            f"- **板层 / 变体**：`{layers}L` / `{variant}`",
            f"- **缺陷统计**：Fatal `{fatal_c}` · Error `{err_c}` · Warn `{warn_c}`（exit `{exit_code}`）",
            f"- **耗时 / 峰值内存**：`{summary.get('runtime_ms', '-')}` ms / `{summary.get('peak_memory_mb', '-')}` MB",
        ]
    )

    if isinstance(cost_tips, dict):
        sz = cost_tips.get("board_size_mm") or {}
        if sz.get("width") and sz.get("height"):
            hint = str(cost_tips.get("jlc_free_proto_hint_zh") or "")
            fp_ok = cost_tips.get("jlc_free_proto_eligible")
            icon = "✓" if fp_ok is True else ("⚠" if fp_ok is False else "○")
            lines.append(
                f"- **免费打样参考**：{icon} `{float(sz['width']):.1f}×{float(sz['height']):.1f} mm` {hint}"
            )
        chk = cost_tips.get("free_proto_checklist") or []
        if chk:
            chk_icon = {"pass": "✓", "warn": "⚠", "manual": "○"}
            chk_line = " · ".join(
                f"{chk_icon.get(str(c.get('status')), '○')} {c.get('label_zh')}"
                for c in chk
            )
            lines.append(f"- **核查条**：{chk_line}")

    findings = list(verify_findings.get("findings") or [])
    if findings:
        lines.extend(
            [
                "",
                "### 检出问题（最多展示前 12 条）",
                "",
                "| ID | 级别 | 类型 | 图层 | 位号 / 网络 | 坐标 (mm) | 实际情况 |",
                "| :--- | :---: | :--- | :---: | :--- | :---: | :--- |",
            ]
        )
        for item in findings[:12]:
            loc = item.get("location_mm") or {}
            raw_refs = [
                str(r).replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()
                for r in (list(item.get("designators") or []) + list(item.get("net_names") or []))
                if str(r).strip()
            ]
            if len(raw_refs) > 8:
                refs = ", ".join(raw_refs[:8]) + f" (+{len(raw_refs) - 8})"
            else:
                refs = ", ".join(raw_refs) or "-"
            actual = str(item.get("actual") or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ")[:120]
            lines.append(
                f"| `{item.get('finding_id')}` | `{str(item.get('severity')).upper()}` | "
                f"`{item.get('check_type')}` | `{item.get('layer') or 'multi'}` | {refs} | "
                f"({float(loc.get('x', 0)):.2f}, {float(loc.get('y', 0)):.2f}) | {actual} |"
            )
        if len(findings) > 12:
            lines.append(f"\n*…… 另有 {len(findings) - 12} 条问题，请下载 Action Artifact 查看 `report.html`。*")
    else:
        lines.extend(["", "> 全部已启用的跨源一致性核验项均通过，0 制造偏差。"])

    if isinstance(diff_result, dict):
        eco = diff_result.get("eco") or {}
        bom_d = eco.get("bom") or {}
        cpl_d = eco.get("cpl") or {}
        drl_d = eco.get("drills") or {}
        risks = diff_result.get("risk_flags") or []
        waived_risks = diff_result.get("waived_risk_flags") or []
        lines.extend(
            [
                "",
                "### 版本像素铜皮 Diff & 结构化 ECO 变更",
                "",
                f"- **BOM 变更**：+{len(bom_d.get('added') or [])} / -{len(bom_d.get('removed') or [])} / Δ{len(bom_d.get('changed') or [])}",
                f"- **CPL 变更**：+{len(cpl_d.get('added') or [])} / -{len(cpl_d.get('removed') or [])} / 移位 {len(cpl_d.get('moved') or [])} / 旋转 {len(cpl_d.get('rotated') or [])} / 翻面 {len(cpl_d.get('side_flipped') or [])}",
                f"- **钻孔变更（PTH）**：+{drl_d.get('pth', {}).get('added_count', 0)} / -{drl_d.get('pth', {}).get('removed_count', 0)} / 改径 {drl_d.get('pth', {}).get('resized_count', 0)}",
                f"- **风险标签**：`{', '.join(r.get('code', '') for r in risks) if risks else '无'}`",
            ]
        )
        if waived_risks:
            lines.append(
                f"- **已豁免风险（留痕）**：`{', '.join(r.get('code', '') for r in waived_risks)}`"
            )
        ldiffs = diff_result.get("layer_diffs") or []
        if ldiffs:
            lines.extend(
                [
                    "",
                    "| 铜层 | 增铜 (mm²) | 删铜 (mm²) | 变更率 |",
                    "| :--- | :---: | :---: | :---: |",
                ]
            )
            for ld in ldiffs:
                lines.append(
                    f"| `{ld.get('layer')}` | {float(ld.get('added_area_mm2', 0)):.3f} | "
                    f"{float(ld.get('removed_area_mm2', 0)):.3f} | {float(ld.get('changed_ratio', 0)) * 100:.2f}% |"
                )

    if diff_warning:
        lines.extend(["", f"> ⚠️ {diff_warning}"])

    lines.extend(["", "---", "*由 [jlc-fab-verify](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify) 纯只读自动生成*"])
    md = "\n".join(lines) + "\n"
    max_comment_chars = 60000
    if len(md) > max_comment_chars:
        suffix = "\n\n*……（报告内容过长已截断，完整内容请查看 Action Artifact 中的 `report.html`）*\n"
        md = md[: max_comment_chars - len(suffix)] + suffix
    return md


def _write_github_output(values: dict[str, str]) -> None:
    out_file = os.environ.get("GITHUB_OUTPUT")
    if not out_file:
        return
    try:
        with open(out_file, "a", encoding="utf-8") as fh:
            for k, v in values.items():
                clean_v = str(v).replace("\r", " ").replace("\n", " ")
                fh.write(f"{k}={clean_v}\n")
    except OSError:
        pass


def _write_step_summary(md: str) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_file:
        return
    try:
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write(md)
    except OSError:
        pass


def _upsert_pr_comment(body_md: str) -> bool:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    event_path = os.environ.get("GITHUB_EVENT_PATH") or ""
    if not token or not repo or not event_path or not Path(event_path).is_file():
        return False
    try:
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    pr_obj = event.get("pull_request") or {}
    pr_num = pr_obj.get("number")
    if not pr_num:
        return False
    head_full = str(((pr_obj.get("head") or {}).get("repo") or {}).get("full_name") or "")
    base_full = str(((pr_obj.get("base") or {}).get("repo") or {}).get("full_name") or "")
    is_fork_pr = bool(head_full and base_full and head_full.lower() != base_full.lower())

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "jlc-fab-verify-action",
        "Content-Type": "application/json",
    }
    base = f"https://api.github.com/repos/{repo}"
    existing_id: int | None = None
    try:
        next_url: str | None = f"{base}/issues/{pr_num}/comments?per_page=100"
        pages = 0
        while next_url and pages < 10:
            pages += 1
            req = urllib.request.Request(next_url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                comments = json.loads(resp.read().decode("utf-8"))
                link_hdr = resp.headers.get("Link") or ""
            for cm in comments:
                if isinstance(cm, dict) and COMMENT_MARKER in str(cm.get("body") or ""):
                    existing_id = int(cm["id"])
                    break
            if existing_id is not None:
                break
            next_url = None
            for part in link_hdr.split(","):
                if 'rel="next"' in part:
                    start_i = part.find("<")
                    end_i = part.find(">")
                    if start_i != -1 and end_i > start_i:
                        next_url = part[start_i + 1 : end_i].strip()
                    break
    except urllib.error.HTTPError as exc:
        if exc.code == 403 and is_fork_pr:
            hint = " (fork PR GITHUB_TOKEN is read-only; comment skipped safely)"
        elif exc.code == 403:
            hint = " (check workflow permissions: pull-requests: write)"
        else:
            hint = ""
        print(f"[jlc-fab-verify action] PR comment list failed: HTTP {exc.code}{hint}", file=sys.stderr)
        return False
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as exc:
        print(f"[jlc-fab-verify action] PR comment list failed: {exc}", file=sys.stderr)
        return False

    payload = json.dumps({"body": body_md}).encode("utf-8")
    try:
        if existing_id is not None:
            url = f"{base}/issues/comments/{existing_id}"
            req = urllib.request.Request(url, data=payload, headers=headers, method="PATCH")
        else:
            url = f"{base}/issues/{pr_num}/comments"
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15):
            return True
    except urllib.error.HTTPError as exc:
        if exc.code == 403 and is_fork_pr:
            hint = " (fork PR GITHUB_TOKEN is read-only; comment skipped safely)"
        elif exc.code == 403:
            hint = " (check workflow permissions: pull-requests: write)"
        else:
            hint = ""
        print(f"[jlc-fab-verify action] PR comment upsert failed: HTTP {exc.code}{hint}", file=sys.stderr)
        return False
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"[jlc-fab-verify action] PR comment upsert failed: {exc}", file=sys.stderr)
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="github_action_run")
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--variant", default="default")
    parser.add_argument("--strict", default="false")
    parser.add_argument("--before-package", default="")
    parser.add_argument("--ignore-diff-risks", default="")
    parser.add_argument("--out-dir", default="jlc_fab_verify_report", type=Path)
    parser.add_argument("--post-pr-comment", default="true")
    args = parser.parse_args(argv)

    strict = str(args.strict).strip().lower() in {"1", "true", "yes", "on"}
    post_comment = str(args.post_pr_comment).strip().lower() in {"1", "true", "yes", "on"}
    out_dir: Path = args.out_dir
    before_raw = str(args.before_package or "").strip()
    before_path = Path(before_raw) if before_raw else None

    protected_inputs: list[Path] = [args.project, args.package]
    if before_path is not None and before_path.exists():
        protected_inputs.append(before_path)
    try:
        assert_output_dir_isolated(out_dir, protected_inputs)
    except OutputPathConflictError as exc:
        msg = f"[ERROR] Output directory isolation failed: {exc}"
        print(msg, file=sys.stderr)
        _write_step_summary(
            f"{COMMENT_MARKER}\n## ❌ jlc-fab-verify (`v{__version__}`) — 输出目录隔离校验失败 (exit `2`)\n\n"
            f"> {exc}\n"
        )
        _write_github_output(
            {
                "verdict": "FAIL",
                "exit_code": "2",
                "fatal_count": "0",
                "error_count": "0",
                "warn_count": "0",
                "free_proto_eligible": "",
                "report_dir": str(out_dir),
            }
        )
        return 2

    exit_code, verify_findings, _written = run_verification(
        project_path=args.project,
        truth_path=None,
        package_path=args.package,
        out_dir=out_dir,
        variant=args.variant,
        strict=strict,
        report_format="all",
        overlay_format="both",
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    cost_tips: dict[str, Any] | None = None
    tips_path = out_dir / "order_cost_tips.json"
    if tips_path.is_file():
        try:
            cost_tips = json.loads(tips_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cost_tips = None

    diff_result: dict[str, Any] | None = None
    diff_warning: str | None = None
    if verify_findings is not None and before_raw and before_path is not None:
        if not before_path.exists():
            diff_warning = f"指定的 `--before-package` 不存在，已跳过版本 Diff：`{before_raw}`"
            print(f"[jlc-fab-verify action] {diff_warning}", file=sys.stderr)
        else:
            try:
                ignore_codes = [c.strip() for c in re.split(r"[\s,;]+", str(args.ignore_diff_risks or "")) if c.strip()]
                diff_result = diff_fabrication_packages(
                    before_path,
                    args.package,
                    out_dir / "fab_diff",
                    ignore_risk_codes=ignore_codes,
                )
            except Exception as exc:
                diff_warning = f"版本铜皮 Diff 执行失败：{exc}"
                print(f"[jlc-fab-verify action] {diff_warning}", file=sys.stderr)

    md = _build_pr_markdown(
        verify_findings,
        exit_code,
        variant=args.variant,
        cost_tips=cost_tips,
        diff_result=diff_result,
        diff_warning=diff_warning,
    )
    (out_dir / "pr_comment.md").write_text(md, encoding="utf-8")
    _write_step_summary(md)

    # Re-seal evidence_manifest.json after adding pr_comment.md / fab_diff/ so verify-pack passes on Action Artifacts
    manifest_file = out_dir / EVIDENCE_MANIFEST_NAME
    if verify_findings is not None and manifest_file.is_file():
        try:
            prev_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            prev_inputs = prev_manifest.get("inputs") if isinstance(prev_manifest, dict) else {}
            write_evidence_manifest(
                out_dir,
                tool_version=str(verify_findings.get("tool_version") or __version__),
                verdict=str((verify_findings.get("summary") or {}).get("status") or "fail"),
                variant=str(verify_findings.get("variant") or args.variant),
                project_sha256=str((prev_inputs or {}).get("project_sha256") or ""),
                package_sha256=str((prev_inputs or {}).get("package_sha256") or ""),
            )
        except (OSError, json.JSONDecodeError):
            pass

    counts = ((verify_findings or {}).get("summary") or {}).get("counts_by_severity") or {}
    verdict = str(((verify_findings or {}).get("summary") or {}).get("status") or "fail").upper()
    raw_fp = (cost_tips or {}).get("jlc_free_proto_eligible")
    fp_out = "true" if raw_fp is True else ("false" if raw_fp is False else "")
    _write_github_output(
        {
            "verdict": verdict,
            "exit_code": str(exit_code),
            "fatal_count": str(int(counts.get("fatal") or 0)),
            "error_count": str(int(counts.get("error") or 0)),
            "warn_count": str(int(counts.get("warn") or 0)),
            "free_proto_eligible": fp_out,
            "report_dir": str(out_dir),
        }
    )

    if post_comment:
        _upsert_pr_comment(md)

    return int(exit_code)


if __name__ == "__main__":
    raise SystemExit(main())
