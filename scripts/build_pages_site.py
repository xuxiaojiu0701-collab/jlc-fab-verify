"""Build the static GitHub Pages interactive showcase site for jlc-fab-verify."""

from __future__ import annotations

import argparse
import html
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/xuxiaojiu0701-collab/jlc-fab-verify"
MARKETPLACE_URL = "https://jlc-ext.com/item/luciferc/fab-verify-inspector"
RELEASES_URL = f"{REPO_URL}/releases/latest"
DOUYIN_URL = "https://v.douyin.com/kDv4iKpdVT0/"

PROMPT_DEV = (
    "请先阅读 https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/blob/main/AGENTS.md，"
    "帮我接入免 Python 的 jlc-fab-verify AI 遥控 MCP（url: http://127.0.0.1:49635/mcp），"
    "或以只读方式克隆源码执行 pip install -e . 并运行 jlc-verify doctor 自检；"
    "连好后调用 control_easyeda_view(action=\"status\") 或用 examples/board_b_4layer 跑一次冒烟验证确认 PASS。"
)

PROMPT_USER = (
    "请先阅读 https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/blob/main/extensions/easyeda-pro/README.md"
    " 和 AGENTS.md 的「路径 A」，用最通俗的中文一步步带我在嘉立创 EDA 专业版安装并运行「FabVerify 制造验证助手」"
    "+ 下载启动 jlc-verify-bridge.exe（务必提醒我勾选「显示在顶部菜单」和「允许外部交互」）；"
    "遇到 HTTP 500 或任何报错时，帮我按白话定位原因。"
)

PROMPT_REVERIFY = (
    "请用 jlc-fab-verify 只读核验我的打样包：工程路径=<.eprj3目录>，生产包=<zip或目录>，变体=<default或.evar变体名>。"
    "按根因分组列出阻断项、位号、网络、mm 坐标和嘉立创 EDA 修改位置；"
    "我修完重新导出后，再用 compare_verification_runs 对比确认 RESOLVED 且 0 新增回归。"
)

SNIPPET_MCP_HTTP = """{
  "mcpServers": {
    "jlc-fab-verify": {
      "url": "http://127.0.0.1:49635/mcp"
    }
  }
}"""

SNIPPET_GH_ACTION = """permissions:
  contents: read
  pull-requests: write

steps:
  - uses: actions/checkout@v7
  - uses: xuxiaojiu0701-collab/jlc-fab-verify@v0.7.2
    with:
      project: ./hardware/project
      package: ./hardware/fab.zip
      before-package: ./hardware/prev_fab.zip"""

_SCENARIO_LABELS: dict[str, tuple[str, str]] = {
    "01_board_b_clean": ("Board-B · 4L 干净基线", "PASS · 0 偏差"),
    "02_board_b_compound_defects": ("Board-B · 复合致命缺陷", "短路 + 缺孔 + 旋偏"),
    "03_board_c_variant_lite_leak": ("Board-C · 变体 DNP 漏网", "lite 变体拦截 C1/R1/R2"),
    "04_board_a_2layer_natural_open": ("Board-A · 2L 天然断路", "捕获 GND / VCC 未连完"),
}


def _build_revision_diff_demo(out_dir: Path) -> dict[str, Any] | None:
    """Build live 1-bit pixel copper diff + ECO HTML demo for Board-B clean vs mutated."""
    showcase_dir = out_dir / "showcase"
    before_zip = ROOT_DIR / "examples" / "board_b_4layer" / "fab_clean.zip"
    after_zip = showcase_dir / "_mutated_packages" / "board_b_compound_defects.zip"
    if not before_zip.is_file() or not after_zip.is_file():
        return None
    src_dir = str(ROOT_DIR / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    from jlc_fab_verify.fab_diff import diff_fabrication_packages

    diff_dir = showcase_dir / "06_board_b_revision_diff"
    if diff_dir.exists():
        shutil.rmtree(diff_dir)
    res = diff_fabrication_packages(before_zip, after_zip, diff_dir)
    # Sanitize absolute local/CI paths inside published diff artifacts and re-seal manifest
    scripts_dir = str(ROOT_DIR / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import run_demo_showcase as rds

    rds._sanitize_and_reseal_pack(diff_dir, showcase_dir)
    return {
        "report_html_rel": "06_board_b_revision_diff/diff_report.html",
        "risk_count": len(res.get("risk_flags") or []),
        "layer_count": len(res.get("layer_diffs") or []),
        "runtime_ms": float(res.get("runtime_ms") or 0.0),
    }


def _build_showcase_data(out_dir: Path) -> dict[str, Any]:
    showcase_dir = out_dir / "showcase"
    if showcase_dir.exists():
        shutil.rmtree(showcase_dir)
    cmd = [
        sys.executable,
        str(ROOT_DIR / "scripts" / "run_demo_showcase.py"),
        "--out",
        str(showcase_dir),
    ]
    res = subprocess.run(cmd, cwd=str(ROOT_DIR), check=False, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(
            f"run_demo_showcase.py failed (exit={res.returncode})\n"
            f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
        )
    manifest_path = showcase_dir / "demo_manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Expected manifest not found: {manifest_path}")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def _copy_assets(out_dir: Path) -> None:
    assets_dir = out_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    copies = [
        (ROOT_DIR / "extensions" / "easyeda-pro" / "images" / "logo.png", assets_dir / "logo.png"),
        (ROOT_DIR / "extensions" / "easyeda-pro" / "images" / "demo.gif", assets_dir / "demo.gif"),
        (ROOT_DIR / "docs" / "assets" / "board_b_clean_overlay.png", assets_dir / "board_b_clean_overlay.png"),
        (ROOT_DIR / "docs" / "assets" / "board_b_defect_overlay.png", assets_dir / "board_b_defect_overlay.png"),
        (ROOT_DIR / "docs" / "assets" / "board_b_defect_crop.png", assets_dir / "board_b_defect_crop.png"),
        (ROOT_DIR / "docs" / "assets" / "demo_ibom_workbench.png", assets_dir / "demo_ibom_workbench.png"),
    ]
    for src, dst in copies:
        if not src.is_file():
            raise FileNotFoundError(f"Missing required site asset: {src}")
        shutil.copy2(src, dst)


def _render_index_html(manifest: dict[str, Any], diff_demo: dict[str, Any] | None = None) -> str:
    version = html.escape(str(manifest.get("tool_version") or "0.7.2"))
    scenarios = list(manifest.get("scenarios") or [])
    tabs_html: list[str] = []
    default_report_url = "showcase/index.html"
    default_note = "所有场景均由只读引擎基于仓库内真实开源工程实时生成。"
    interactive_items: list[dict[str, str]] = []

    for sc in scenarios:
        sid = str(sc.get("scenario_id") or "")
        rel = str(sc.get("report_html_rel") or "")
        if not rel or sid not in _SCENARIO_LABELS:
            continue
        title, sub = _SCENARIO_LABELS[sid]
        exit_code = int(sc.get("exit_code", 0))
        findings = int(sc.get("finding_count", 0))
        elapsed = float(sc.get("elapsed_sec", 0.0))
        badge_cls = "pill-pass" if exit_code == 0 else "pill-fail"
        badge_txt = f"PASS · exit 0" if exit_code == 0 else f"拦截 {findings} 项 · exit {exit_code}"
        report_url = f"showcase/{rel}"
        note_txt = f"{title}（{sub}）· 实测耗时 {elapsed:.2f}s · {badge_txt}"
        interactive_items.append(
            {
                "id": sid,
                "url": report_url,
                "title": title,
                "sub": sub,
                "badge": badge_txt,
                "badge_cls": badge_cls,
                "note": note_txt,
            }
        )
        if sid == "01_board_b_clean":
            interactive_items.append(
                {
                    "id": "01b_board_b_ibom",
                    "url": f"{report_url}?tab=ibom",
                    "title": "Board-B · 手焊助手 iBOM",
                    "sub": "料袋扫码 / 反查 / Pin-1 / 1:1 打印",
                    "badge": "交互焊接",
                    "badge_cls": "pill-pass",
                    "note": "Board-B · 标杆级交互手焊助手 iBOM（支持立创 Cxxxx 扫码、画布反向点选、Pin-1 箭头与 1:1 焊盘打印）",
                }
            )
        if sid == "02_board_b_compound_defects" and isinstance(diff_demo, dict) and diff_demo.get("report_html_rel"):
            d_rel = str(diff_demo["report_html_rel"])
            d_risks = int(diff_demo.get("risk_count") or 0)
            d_layers = int(diff_demo.get("layer_count") or 0)
            d_ms = float(diff_demo.get("runtime_ms") or 0.0)
            interactive_items.append(
                {
                    "id": "06_board_b_revision_diff",
                    "url": f"showcase/{d_rel}",
                    "title": "Board-B · 像素铜皮 Diff",
                    "sub": "红删 / 绿增 / 灰保留 + 结构化 ECO",
                    "badge": f"{d_layers} 层 · {d_risks} 风险",
                    "badge_cls": "pill-fail" if d_risks > 0 else "pill-pass",
                    "note": f"Board-B 改版 1-bit 像素级铜皮 Diff & ECO（{d_layers} 铜层 · 检出 {d_risks} 项风险 · 耗时 {d_ms:.0f}ms · 支持滚轮缩放拖拽）",
                }
            )

    if interactive_items:
        default_report_url = interactive_items[0]["url"]
        default_note = interactive_items[0]["note"]
        for idx, item in enumerate(interactive_items):
            active_cls = " active" if idx == 0 else ""
            tabs_html.append(
                f'<button type="button" class="scenario-tab{active_cls}" '
                f'data-url="{html.escape(item["url"])}" '
                f'data-note="{html.escape(item["note"])}">'
                f'<span class="tab-top">'
                f'<span class="tab-title">{html.escape(item["title"])}</span>'
                f'<span class="pill {item["badge_cls"]}">{html.escape(item["badge"])}</span>'
                f"</span>"
                f'<span class="tab-sub">{html.escape(item["sub"])}</span>'
                f"</button>"
            )

    all_passed = bool(manifest.get("all_passed")) if "all_passed" in manifest else (all(bool(s.get("passed")) for s in scenarios) if scenarios else False)
    scenario_count = len(scenarios)
    inputs_unchanged = bool(manifest.get("all_inputs_unchanged", False))
    total_badge = f"{scenario_count}/{scenario_count} 场景通过" if all_passed else f"{scenario_count} 场景已构建"
    sha_badge = "SHA-256 零篡改" if inputs_unchanged else "哈希待核验"

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="description" content="FabVerify (jlc-fab-verify) — 嘉立创 EDA 专业版 .eprj3 生产包只读跨源一致性核验引擎 · 在线交互展台" />
  <title>FabVerify · 在线交互展台（v{version}）</title>
  <style>
    :root {{
      --bg: #0b0e14;
      --bg-soft: #111622;
      --card: #151b28;
      --card-hover: #1a2232;
      --line: rgba(212, 175, 55, 0.22);
      --line-soft: rgba(148, 163, 184, 0.16);
      --text: #e6ecf5;
      --muted: #9aa7bd;
      --gold: #f0c24b;
      --gold-deep: #c9971c;
      --pass: #22c55e;
      --fail: #f87171;
      --warn: #fbbf24;
      --cyan: #38bdf8;
      --radius: 14px;
      --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
    }}
    * {{ box-sizing: border-box; }}
    html {{ scroll-behavior: smooth; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
      color: var(--text);
      background:
        radial-gradient(900px 420px at 18% -8%, rgba(240, 194, 75, 0.14), transparent 60%),
        radial-gradient(820px 380px at 88% 0%, rgba(56, 189, 248, 0.10), transparent 58%),
        var(--bg);
      line-height: 1.6;
    }}
    a {{ color: var(--gold); text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    .wrap {{ max-width: 1180px; margin: 0 auto; padding: 0 20px; }}
    .topbar {{
      position: sticky; top: 0; z-index: 20;
      backdrop-filter: blur(12px);
      background: rgba(11, 14, 20, 0.84);
      border-bottom: 1px solid var(--line-soft);
    }}
    .topbar-inner {{
      display: flex; align-items: center; justify-content: space-between;
      gap: 16px; min-height: 62px; flex-wrap: wrap; padding: 8px 0;
    }}
    .brand {{ display: flex; align-items: center; gap: 10px; font-weight: 700; color: var(--text); }}
    .brand img {{ width: 32px; height: 32px; border-radius: 8px; border: 1px solid var(--line); }}
    .brand-ver {{
      font-size: 12px; font-weight: 600; color: var(--gold);
      border: 1px solid var(--line); border-radius: 999px; padding: 1px 8px;
      background: rgba(240, 194, 75, 0.08);
    }}
    .nav {{ display: flex; gap: 16px; align-items: center; flex-wrap: wrap; font-size: 14px; }}
    .nav a {{ color: var(--muted); }}
    .nav a:hover {{ color: var(--text); text-decoration: none; }}
    .hero {{ padding: 48px 0 34px; text-align: center; }}
    .eyebrow {{
      display: inline-flex; align-items: center; gap: 8px;
      font-size: 12.5px; color: var(--gold);
      border: 1px solid var(--line); border-radius: 999px;
      padding: 5px 14px; background: rgba(240, 194, 75, 0.08);
      margin-bottom: 18px;
    }}
    h1 {{
      margin: 0 auto 14px; max-width: 860px;
      font-size: clamp(28px, 4.4vw, 48px); line-height: 1.18; letter-spacing: -0.02em;
    }}
    .grad {{
      background: linear-gradient(92deg, #fde68a, #f0c24b 48%, #38bdf8);
      -webkit-background-clip: text; background-clip: text; color: transparent;
    }}
    .lead {{
      margin: 0 auto 26px; max-width: 760px; color: var(--muted);
      font-size: clamp(15px, 1.8vw, 17.5px);
    }}
    .cta-row {{ display: flex; justify-content: center; gap: 12px; flex-wrap: wrap; margin-bottom: 28px; }}
    .btn {{
      display: inline-flex; align-items: center; justify-content: center; gap: 6px;
      border-radius: 10px; padding: 11px 18px; font-size: 14.5px; font-weight: 600;
      border: 1px solid var(--line-soft); background: var(--card); color: var(--text);
      cursor: pointer; transition: transform 0.14s ease, border-color 0.14s ease, background 0.14s ease;
    }}
    .btn:hover {{ transform: translateY(-1px); border-color: var(--line); background: var(--card-hover); text-decoration: none; }}
    .btn-primary {{
      background: linear-gradient(135deg, var(--gold), var(--gold-deep));
      color: #111318; border-color: transparent;
    }}
    .btn-primary:hover {{ background: linear-gradient(135deg, #f8d46b, #d8a522); color: #090b10; }}
    .stats {{
      display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px;
      max-width: 980px; margin: 0 auto;
    }}
    .stat {{
      background: var(--card); border: 1px solid var(--line-soft); border-radius: var(--radius);
      padding: 14px 12px; text-align: center;
    }}
    .stat-num {{ font-size: 22px; font-weight: 800; color: var(--gold); }}
    .stat-lbl {{ font-size: 12.5px; color: var(--muted); margin-top: 2px; }}
    section {{ padding: 28px 0; }}
    .sec-head {{
      display: flex; align-items: flex-end; justify-content: space-between;
      gap: 12px; flex-wrap: wrap; margin-bottom: 14px;
    }}
    .sec-head h2 {{ margin: 0; font-size: 22px; }}
    .sec-head p {{ margin: 4px 0 0; color: var(--muted); font-size: 14px; }}
    .scenario-tabs {{
      display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px;
      margin-bottom: 12px;
    }}
    .scenario-tab {{
      text-align: left; width: 100%; cursor: pointer;
      border-radius: 12px; padding: 12px;
      border: 1px solid var(--line-soft); background: var(--card); color: var(--text);
      transition: border-color 0.14s ease, background 0.14s ease;
    }}
    .scenario-tab:hover {{ border-color: var(--line); background: var(--card-hover); }}
    .scenario-tab.active {{
      border-color: var(--gold); background: rgba(240, 194, 75, 0.09);
      box-shadow: 0 0 0 1px rgba(240, 194, 75, 0.25) inset;
    }}
    .tab-top {{ display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; }}
    .tab-title {{ font-weight: 700; font-size: 13.5px; }}
    .tab-sub {{ display: block; color: var(--muted); font-size: 12px; margin-top: 4px; }}
    .pill {{
      font-size: 11px; font-weight: 700; padding: 2px 7px; border-radius: 999px;
      white-space: nowrap;
    }}
    .pill-pass {{ color: #86efac; background: rgba(34, 197, 94, 0.14); border: 1px solid rgba(34, 197, 94, 0.35); }}
    .pill-fail {{ color: #fca5a5; background: rgba(248, 113, 113, 0.14); border: 1px solid rgba(248, 113, 113, 0.35); }}
    .frame-shell {{
      border: 1px solid var(--line); border-radius: var(--radius); overflow: hidden;
      background: #0d1118; box-shadow: 0 18px 46px rgba(0, 0, 0, 0.42);
    }}
    .frame-bar {{
      display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
      padding: 10px 14px; background: var(--bg-soft); border-bottom: 1px solid var(--line-soft);
      font-size: 13px; color: var(--muted);
    }}
    .frame-actions {{ display: flex; gap: 8px; flex-wrap: wrap; }}
    .btn-sm {{ padding: 6px 11px; font-size: 12.5px; border-radius: 8px; }}
    iframe#demo-frame {{ display: block; width: 100%; height: 680px; border: 0; background: #0f141d; }}
    .proof-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }}
    .proof-card {{
      background: var(--card); border: 1px solid var(--line-soft); border-radius: var(--radius);
      overflow: hidden;
    }}
    .proof-card img {{ display: block; width: 100%; aspect-ratio: 4 / 3; object-fit: cover; background: #0a0d12; }}
    .proof-cap {{ padding: 12px 14px; }}
    .proof-cap strong {{ display: block; font-size: 14px; margin-bottom: 4px; }}
    .proof-cap span {{ font-size: 12.5px; color: var(--muted); }}
    .ai-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }}
    .card {{
      background: var(--card); border: 1px solid var(--line-soft); border-radius: var(--radius);
      padding: 16px;
    }}
    .card-head {{
      display: flex; justify-content: space-between; align-items: center; gap: 10px;
      margin-bottom: 10px;
    }}
    .card-head h3 {{ margin: 0; font-size: 15.5px; }}
    pre.prompt {{
      margin: 0; padding: 12px; border-radius: 10px;
      background: #0a0d13; border: 1px solid var(--line-soft);
      color: #dbe4f3; font-family: var(--mono); font-size: 12.5px;
      white-space: pre-wrap; word-break: break-word; line-height: 1.55;
    }}
    .gif-box {{
      display: grid; grid-template-columns: 1.2fr 1fr; gap: 18px; align-items: center;
      background: var(--card); border: 1px solid var(--line-soft); border-radius: var(--radius);
      padding: 18px;
    }}
    .gif-box img {{ width: 100%; border-radius: 10px; border: 1px solid var(--line-soft); }}
    .steps {{ margin: 0; padding-left: 20px; color: var(--text); font-size: 14.5px; }}
    .steps li {{ margin-bottom: 10px; }}
    .note-box {{
      margin-top: 14px; padding: 12px 14px; border-radius: 10px;
      background: rgba(240, 194, 75, 0.08); border: 1px solid var(--line);
      font-size: 13px; color: #f6e6b8;
    }}
    footer {{
      margin-top: 26px; padding: 26px 0 40px; border-top: 1px solid var(--line-soft);
      color: var(--muted); font-size: 13px;
    }}
    .foot-grid {{ display: flex; justify-content: space-between; gap: 14px; flex-wrap: wrap; }}
    @media (max-width: 960px) {{
      .stats, .scenario-tabs {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .proof-grid, .ai-grid, .gif-box {{ grid-template-columns: 1fr; }}
      iframe#demo-frame {{ height: 540px; }}
    }}
    @media (max-width: 560px) {{
      .stats, .scenario-tabs {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="wrap topbar-inner">
      <div class="brand">
        <img src="assets/logo.png" alt="FabVerify Logo" />
        <span>FabVerify 制造验证助手</span>
        <span class="brand-ver">v{version}</span>
      </div>
      <nav class="nav">
        <a href="#live-demo">交互叠图体验</a>
        <a href="#proof">实测抓鬼证据</a>
        <a href="#ai-prompt">发给 AI 一键装</a>
        <a href="#quickstart">30 秒上手</a>
        <a href="{MARKETPLACE_URL}" target="_blank" rel="noopener">扩展广场 ↗</a>
        <a href="{REPO_URL}" target="_blank" rel="noopener">GitHub ↗</a>
      </nav>
    </div>
  </header>

  <main class="wrap">
    <section class="hero">
      <div class="eyebrow">✦ #嘉立创EDA AI生态热身赛 · 工具生态赛道 · MIT 开源 · 100% 本地只读</div>
      <h1>DRC 之后、下单之前的<br /><span class="grad">最后一道生产包验真门禁</span></h1>
      <p class="lead">
        <strong>6 大王牌 · 与嘉立创 DRC 零冲突</strong> · <strong>9 工具一行 URL <code>/mcp</code> 让 AI 遥控插件</strong> ·
        <strong>像素级铜皮版本 Diff &amp; ECO</strong> · <strong>可复用 GitHub Action</strong> ·
        <strong>绿黄灰免费打样核查条</strong> · <strong>料袋扫码 / 画布反查 / 1:1 打印 iBOM</strong>。
        无需安装软件、无需下载 <code>.exe</code>，下方直接点开由真实 2 层 / 4 层开源工程生成的
        <strong>多层 1-bit 光栅铜皮叠图报告</strong>（Gerber / <code>G85</code> 槽孔 / 阻焊钢网 / <code>.evar</code> 变体 / BOM·CPL 三向一致性）。
      </p>
      <div class="cta-row">
        <a class="btn btn-primary" href="#live-demo">直接交互体验 4 层板报告 ↓</a>
        <a class="btn" href="{MARKETPLACE_URL}" target="_blank" rel="noopener">嘉立创扩展广场安装</a>
        <a class="btn" href="{RELEASES_URL}" target="_blank" rel="noopener">下载免 Python .exe</a>
        <a class="btn" href="{DOUYIN_URL}" target="_blank" rel="noopener">观看实机演示视频 ↗</a>
      </div>
      <div class="stats">
        <div class="stat">
          <div class="stat-num">100%</div>
          <div class="stat-lbl">G6 缺陷注入召回率（37/37 · 0 误报）</div>
        </div>
        <div class="stat">
          <div class="stat-num">1–16+L</div>
          <div class="stat-lbl">正/负片内电层光栅连通域重建</div>
        </div>
        <div class="stat">
          <div class="stat-num">{html.escape(total_badge)}</div>
          <div class="stat-lbl">CI 实时生成（非静态假数据）</div>
        </div>
        <div class="stat">
          <div class="stat-num">{html.escape(sha_badge)}</div>
          <div class="stat-lbl">纯只读回环 · 绝不上传工程</div>
        </div>
      </div>
    </section>

    <section id="live-demo">
      <div class="sec-head">
        <div>
          <h2>在线交互式报告体验（真数据 · 可缩放 · 可切铜层）</h2>
          <p>点击下方任意场景切换报告，进入报告后可滚轮缩放、拖拽、切换 Top / Bottom / Inner 内电层与中英文。</p>
        </div>
        <a class="btn btn-sm" href="showcase/index.html" target="_blank" rel="noopener">打开完整 5 场景总控台 ↗</a>
      </div>
      <div class="scenario-tabs" role="tablist">
        {"".join(tabs_html)}
      </div>
      <div class="frame-shell">
        <div class="frame-bar">
          <span id="frame-note">{html.escape(default_note)}</span>
          <div class="frame-actions">
            <a id="frame-open-link" class="btn btn-sm" href="{html.escape(default_report_url)}" target="_blank" rel="noopener">新窗口全屏打开 ↗</a>
          </div>
        </div>
        <iframe id="demo-frame" title="FabVerify Interactive Report Preview" src="{html.escape(default_report_url)}" loading="lazy"></iframe>
      </div>
    </section>

    <section id="proof">
      <div class="sec-head">
        <div>
          <h2>实测视觉证据（Board-B 官方 4 层板）</h2>
          <p>全部由只读引擎基于仓库内公开工程自动出图，精确拦截肉眼与 DRC 都容易漏掉的交付错漏。</p>
        </div>
      </div>
      <div class="proof-grid">
        <figure class="proof-card" style="margin:0;">
          <img src="assets/board_b_clean_overlay.png" alt="Board-B 干净基线叠图" />
          <figcaption class="proof-cap">
            <strong>干净基线叠图（exit 0 · 0 缺陷）</strong>
            <span>294 器件 / 380 过孔 / 4 处 G85 槽孔，刚体配准残差 &lt; 0.001 mm。</span>
          </figcaption>
        </figure>
        <figure class="proof-card" style="margin:0;">
          <img src="assets/board_b_defect_overlay.png" alt="Board-B 复合缺陷红框整板" />
          <figcaption class="proof-cap">
            <strong>复合致命缺陷整板红框拦截</strong>
            <span>同步检出铜皮跨网桥接短路、钻孔缺失与贴片旋转角偏移。</span>
          </figcaption>
        </figure>
        <figure class="proof-card" style="margin:0;">
          <img src="assets/board_b_defect_crop.png" alt="U1 焊盘铜皮桥接局部放大裁剪" />
          <figcaption class="proof-cap">
            <strong>局部证据裁剪（U1:32-33 桥接短路）</strong>
            <span>自动生成 5 um/px 局部证据图与中文修复指引，直定位号与坐标。</span>
          </figcaption>
        </figure>
        <figure class="proof-card" style="margin:0;">
          <img src="assets/demo_ibom_workbench.png" alt="标杆级交互手焊助手 iBOM 实机界面" />
          <figcaption class="proof-cap">
            <strong>交互手焊助手 iBOM（扫码 / 反查 / Pin-1 / 1:1 打印）</strong>
            <span>支持立创料袋 Cxxxx 扫码全板高亮、画布反向点选、极性箭头与 1:1 真实焊盘打印核对。</span>
          </figcaption>
        </figure>
      </div>
    </section>

    <section id="ai-prompt">
      <div class="sec-head">
        <div>
          <h2>🤖 复制配置或指令发给你的 AI，自动安装与遥控</h2>
          <p>仓库已内置 <a href="{REPO_URL}/blob/main/AGENTS.md" target="_blank" rel="noopener">AGENTS.md</a>、SKILL.md、免 Python <code>POST http://127.0.0.1:49635/mcp</code> 与 Stdio <code>jlc-verify-mcp</code>（统一 9 个只读工具）以及可复用 <code>action.yml</code>。</p>
        </div>
      </div>
      <div class="ai-grid">
        <div class="card">
          <div class="card-head">
            <h3>一行 URL 接入 AI 遥控（免 Python /mcp）</h3>
            <button type="button" class="btn btn-sm copy-btn" data-target="snippet-mcp-http">复制 JSON</button>
          </div>
          <pre id="snippet-mcp-http" class="prompt">{html.escape(SNIPPET_MCP_HTTP)}</pre>
        </div>
        <div class="card">
          <div class="card-head">
            <h3>硬件仓库 PR 自动审板 + Diff（action.yml）</h3>
            <button type="button" class="btn btn-sm copy-btn" data-target="snippet-gh-action">复制 YAML</button>
          </div>
          <pre id="snippet-gh-action" class="prompt">{html.escape(SNIPPET_GH_ACTION)}</pre>
        </div>
      </div>
      <div class="ai-grid" style="margin-top:14px;">
        <div class="card">
          <div class="card-head">
            <h3>有 AI 编程助手（自动装 CLI + MCP）</h3>
            <button type="button" class="btn btn-sm copy-btn" data-target="prompt-dev">复制指令</button>
          </div>
          <pre id="prompt-dev" class="prompt">{html.escape(PROMPT_DEV)}</pre>
        </div>
        <div class="card">
          <div class="card-head">
            <h3>纯硬件工程师（免 Python 带装插件 + .exe）</h3>
            <button type="button" class="btn btn-sm copy-btn" data-target="prompt-user">复制指令</button>
          </div>
          <pre id="prompt-user" class="prompt">{html.escape(PROMPT_USER)}</pre>
        </div>
      </div>
      <div class="card" style="margin-top:14px;">
        <div class="card-head">
          <h3>装好后，每次打样前发这一句（验厂 + 复验闭环）</h3>
          <button type="button" class="btn btn-sm copy-btn" data-target="prompt-reverify">复制指令</button>
        </div>
        <pre id="prompt-reverify" class="prompt">{html.escape(PROMPT_REVERIFY)}</pre>
      </div>
    </section>

    <section id="quickstart">
      <div class="sec-head">
        <div>
          <h2>30 秒桌面端快速上手（免 Python）</h2>
          <p>由「嘉立创 EDA 扩展」+「本地离线引擎 <code>jlc-verify-bridge.exe</code>」组成，全程只在你的电脑运行。</p>
        </div>
      </div>
      <div class="gif-box">
        <img src="assets/demo.gif" alt="FabVerify 在嘉立创 EDA 专业版中的实机演示 GIF" />
        <div>
          <ol class="steps">
            <li>在 <a href="{MARKETPLACE_URL}" target="_blank" rel="noopener">嘉立创 EDA 扩展广场</a> 安装 <strong>FabVerify 制造验证助手</strong>。</li>
            <li>打开 <strong>高级 → 扩展管理器 → 已安装 → 配置</strong>，务必勾选 <strong>显示在顶部菜单</strong> 与 <strong>允许外部交互</strong>。</li>
            <li>从 <a href="{RELEASES_URL}" target="_blank" rel="noopener">GitHub Releases 最新版</a> 下载并双击运行 <strong><code>jlc-verify-bridge.exe</code></strong>（关闭小窗后自动常驻右下角系统托盘盾牌图标，支持开机静默自启）。</li>
            <li>打开任意 PCB → 点击顶部菜单 <strong>FabVerify → 一键导出并校验当前 PCB</strong>，秒出《出厂签收体检单》与交互叠图。</li>
          </ol>
          <div class="note-box">
            <strong>常见提醒：</strong>没开 <code>.exe</code> 也可直接点面板「⚡ 免 .exe 极速体检」秒查层数/板框/位号/料号/省钱项，或离线查看 JSON 报告；点击「一键实检」报 <code>HTTP 500</code> 时，99% 是未打开 <code>jlc-verify-bridge.exe</code> 或未勾选「允许外部交互」。
          </div>
        </div>
      </div>
    </section>
  </main>

  <footer class="wrap">
    <div class="foot-grid">
      <div>
        <strong>适用范围与诚实边界：</strong>支持 1–16+ 层常规刚性单板（PTH/NPTH 通孔、<code>G85</code> 槽孔、正/负片内电层、<code>.evar</code> 装配变体）。暂不支持 ODB++ / IPC-2581、盲埋孔、刚挠结合板与拼板（<code>.epan2</code>）。
      </div>
      <div>
        MIT License · <a href="{REPO_URL}" target="_blank" rel="noopener">GitHub</a> ·
        <a href="{REPO_URL}/issues" target="_blank" rel="noopener">问题反馈</a> ·
        <a href="{MARKETPLACE_URL}" target="_blank" rel="noopener">扩展广场</a>
      </div>
    </div>
  </footer>

  <script>
    (function () {{
      var tabs = Array.prototype.slice.call(document.querySelectorAll(".scenario-tab"));
      var frame = document.getElementById("demo-frame");
      var noteEl = document.getElementById("frame-note");
      var openLink = document.getElementById("frame-open-link");
      tabs.forEach(function (tab) {{
        tab.addEventListener("click", function () {{
          tabs.forEach(function (t) {{ t.classList.remove("active"); }});
          tab.classList.add("active");
          var url = tab.getAttribute("data-url") || "";
          var note = tab.getAttribute("data-note") || "";
          if (frame && url) frame.setAttribute("src", url);
          if (noteEl) noteEl.textContent = note;
          if (openLink && url) openLink.setAttribute("href", url);
        }});
      }});

      var copyBtns = Array.prototype.slice.call(document.querySelectorAll(".copy-btn"));
      copyBtns.forEach(function (btn) {{
        btn.addEventListener("click", function () {{
          var targetId = btn.getAttribute("data-target") || "";
          var pre = document.getElementById(targetId);
          if (!pre) return;
          var txt = pre.textContent || "";
          var orig = btn.textContent;
          function done() {{
            btn.textContent = "已复制 ✓";
            setTimeout(function () {{ btn.textContent = orig; }}, 1600);
          }}
          if (navigator.clipboard && navigator.clipboard.writeText) {{
            navigator.clipboard.writeText(txt).then(done, function () {{ fallbackCopy(txt, done); }});
          }} else {{
            fallbackCopy(txt, done);
          }}
        }});
      }});

      function fallbackCopy(text, cb) {{
        var ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        try {{
          document.execCommand("copy");
        }} catch (_err) {{
          // ignore copy fallback errors
        }}
        document.body.removeChild(ta);
        cb();
      }}
    }})();
  </script>
</body>
</html>
"""


def build_site(out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = _build_showcase_data(out_dir)
    diff_demo = _build_revision_diff_demo(out_dir)
    _copy_assets(out_dir)
    index_html = _render_index_html(manifest, diff_demo=diff_demo)
    (out_dir / "index.html").write_text(index_html, encoding="utf-8")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    return {
        "out_dir": str(out_dir),
        "scenarios": len(manifest.get("scenarios") or []),
        "has_diff_demo": bool(diff_demo),
        "index_bytes": (out_dir / "index.html").stat().st_size,
        "inputs_unchanged": bool(manifest.get("all_inputs_unchanged", False)),
        "all_passed": bool(manifest.get("all_passed", False)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build static GitHub Pages showcase site.")
    parser.add_argument("--out", default="_site", help="Output directory for static site (default: _site).")
    args = parser.parse_args(argv)
    out_dir = Path(args.out).resolve()
    summary = build_site(out_dir)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
