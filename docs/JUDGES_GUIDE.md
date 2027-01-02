# `jlc-fab-verify` (`FabVerify`) — 评委 3 分钟体验与验收指南

> 参赛话题：**#嘉立创EDA AI生态热身赛** ｜ 赛道：工具生态赛道 ｜ 版本：**`v0.7.2`** ｜ 开源协议：MIT License

本指南帮助评委在 **3 分钟内** 完整验证本项目的核心差异化壁垒、AI 遥控体验、只读安全边界与量化零误报指标。

---

## 1. 核心定位（15 秒看懂）

- **不重复造 DRC / DFM**：软件内 DRC 管“画图规则”，板厂 DFM 管“工艺下限”，而 **`jlc-fab-verify` 填补“导出之后、下单之前”的跨源交付验真空白**——以 `.eprj3` 源工程为绝对真值，核验最终打包的 Gerber（1–16+L 正/负片）+ Excellon/`G85` 槽孔 + 阻焊/钢网 + BOM + UTF-16 CPL 是否 100% 忠实还原设计意图。
- **核心杀手锏 — 免 Python 一行 URL 让 AI 遥控嘉立创 EDA 插件**：双击 `jlc-verify-bridge.exe` 后自动暴露本机回环 **MCP Streamable HTTP (`http://127.0.0.1:49635/mcp`)**，嘉立创 EDA `.eext` 扩展静默自动连接；任意 AI 客户端填一行 URL 即可一句话遥控导出校验、在 PCB 画布高亮定位任意器件/网络，或直接呼出交互式手焊助手（iBOM）。

---

## 2. 三种验收方式（由快到深）

### 方式 A：10 秒免安装在线体验（浏览器即开）
- 打开 GitHub Pages 在线交互展台：**https://xuxiaojiu0701-collab.github.io/jlc-fab-verify/**
- 观看实机演示视频（抖音）：**https://v.douyin.com/kDv4iKpdVT0/**
- 可直接交互缩放真实 4 层板（Board-B）干净基线、复合致命缺陷（短路 + 缺孔 + 旋偏）、`.evar` 变体 DNP 漏网与 2 层板断路报告，并体验 **手焊贴片 (iBOM，支持立创料袋扫码 / `Cxxxx` 秒搜高亮、`getScreenCTM` 画布反查、`Pin-1` 极性箭头与 `1:1` 真实焊盘 `50mm` 标尺打印)** 与 **免费打样绿/黄/灰核查条**；本地还可跑 `jlc-verify diff` 体验 1-bit 像素级铜皮版本 Diff 与缩放 ECO 报告。

### 方式 B：60 秒实机「AI 遥控嘉立创 EDA」体验（免装 Python）
1. 在 [嘉立创 EDA 扩展广场](https://jlc-ext.com/item/luciferc/fab-verify-inspector) 安装 **FabVerify 制造验证助手**，在扩展「配置」勾选 ✅ **显示在顶部菜单** 与 ✅ **允许外部交互**。
2. 从 [GitHub Releases](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest) 下载并双击 **`jlc-verify-bridge.exe`**（弹出深色状态小窗，关闭后常驻托盘；点击 **「🤖 复制 AI 接入配置」**）。
3. 将复制的 5 行 JSON（`"url": "http://127.0.0.1:49635/mcp"`）粘贴到 Cursor / Antigravity / Claude Code / Codex / Cherry Studio。
4. 在嘉立创 EDA 打开任意 PCB，对 AI 说：
   - *“帮我校验当前打开的 PCB，把问题器件在画布高亮标出来”*
   - *“帮我打开手焊助手 iBOM 视图”*
   - 观察嘉立创 EDA 自动弹出 Toast、只读导出生产包、返回《出厂签收体检单》并在画布拉框缩放。

### 方式 C：60 秒命令行全自动可复现验证（纯只读、零 GUI）

在仓库根目录执行以下 4 条命令，全部确定性可复现且不修改任何源工程文件：

```bash
# 先执行 pip install -e . 后，以下命令跨 Linux / macOS / Windows PowerShell 通用
# （若未 pip install -e .，Windows PowerShell 先执行 $env:PYTHONPATH="src"，bash 前置 PYTHONPATH=src）

# 1) 环境与端口只读自检
jlc-verify doctor

# 2) Schema v1.0 契约与语义不变量校验（预期 8/8 PASS）
python validate_contracts.py

# 3) 全量单元测试 + 3-Vendor MCP Schema & 隐私防泄露守卫测试
python -m unittest discover -s tests -p "test_*.py"

# 4) 一键跑完 5 场景评审演示集散中心（含源输入 SHA-256 只读证明、1% 缩放反作弊与 Zip Slip 拦截）
python scripts/run_demo_showcase.py --out ./tmp_out/demo_showcase
```

---

## 3. 工程质量与护城河亮点速查

| 维度 | 验证证据 |
| :--- | :--- |
| **确定性零误报** | 4L 294 器件真板 Board-B 基线 `0` 误报（配准残差 `0.000008 mm`）；`170+` 单元测试全绿 PASS；3 套真板 37 项缺陷注入 `100%` 召回、`FP = 0`、峰值内存 `~210 MB`（远低于 500 MB 门禁）；盘中孔 / 丝印压焊盘 / SMT Mark 点仅给中性提示绝不制造假阳性 |
| **硬核底层算法** | 自研 `.epcb2`/`.evar` 直读解析、`%IPNEG*` 负片内电层 Anti-pad/热焊盘重建、`20um/px` 粗扫 + `5um/px` 瓦片精扫 1-bit 无抗锯齿光栅连通域（OpenCV + Pillow 双后端）+ 万用表最佳表笔测点推荐 + `jlc-verify diff` 锚点对齐像素级铜皮 Diff |
| **精炼 AI 闭环与防作弊** | 仅 **9** 个正交只读 MCP 工具（新增 `diff_fab_revisions` 像素级铜皮 Diff + ECO），通过 OpenAI / Anthropic / Gemini 3 厂商 Schema 静态测试；`compare_verification_runs` 内置 **`BASELINE_DRIFT`** 检测，阻断 AI 删器件/换变体/删 BOM 文件假装通过；根目录提供开箱即用 **`action.yml`** GitHub Action（`env:` 防注入 + 前置只读隔离） |
| **严格只读与本机隐私** | 校验前后源目录与压缩包 SHA-256 `100%` 不变；拒绝 `--out` 写入输入目录；`POST /mcp` 与所有桥接端点严格限制 `127.0.0.1` + Origin 白名单防 CSRF；前端 **6 个 UI 文件全量零 `innerHTML`** |
| **开箱即用交付完整度** | 官方扩展广场已上架 `.eext` + 免 Python 单文件 `.exe`（无黑框托盘 + 开机自启 + 保留端口自动避让）+ 免 `.exe` 纯 JS 极速体检 + `SHA256SUMS.txt` + GitHub Actions CI 全绿 + 在线 GitHub Pages 展台 |

---

## 4. 大赛目标验收表

| 赛事要求 | 本项目对应交付与可复现验证方式 | 状态 |
| :--- | :--- | :---: |
| **公开仓库与连续 Commit** | 公开 GitHub 仓库保留完整从 MVP 到 `v0.7.2` 的连续迭代提交历史、可复用 `action.yml` 与 GitHub Actions 绿灯记录 | ✅ |
| **清晰中文 README 与一键复现** | [README.md](../README.md) 置顶 6 大王牌亮点、30 秒免 Python 上手、CLI `jlc-verify doctor` 与 [AGENTS.md](../AGENTS.md) | ✅ |
| **≥3 个可运行真实测试案例** | `examples/board_a_2layer`（2L 断路）、`examples/board_b_4layer`（4L 干净 + 变异缺陷）、`examples/board_c_variant`（`.evar` 精简变体 DNP 漏网）+ `run_demo_showcase.py` 5 场景自动验收 | ✅ |
| **量化精度与零误报证明** | `validate_contracts.py`（`8/8`）、`unittest discover`（**`170+`** 全绿 PASS）、`mutation_suite.py --board all`（`37/37` 召回 `100%`, `FP=0`, 峰值 `~210 MB`），详见 [EVALUATION_REPORT.md](EVALUATION_REPORT.md) | ✅ |
| **真机演示视频与在线体验** | [演示视频](https://v.douyin.com/kDv4iKpdVT0/) + [在线交互展台](https://xuxiaojiu0701-collab.github.io/jlc-fab-verify/) + 首页 `docs/assets/hero_demo.webp` 与 3 张实机截图 | ✅ |
| **AI 生态接入与安全只读边界** | 免 Python `POST http://127.0.0.1:49635/mcp` + Stdio `jlc-verify-mcp` + [SKILL.md](../skills/jlc-fab-verify/SKILL.md)；`BASELINE_DRIFT` 防作弊与全流程 SHA-256 只读验证 | ✅ |
