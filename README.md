# jlc-fab-verify — 以 `.eprj3` 为设计意图真值的嘉立创生产包跨源一致性核验引擎

[![Fab Verify CI](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/actions/workflows/fab-verify.yml/badge.svg)](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/actions/workflows/fab-verify.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![EasyEDA Pro](https://img.shields.io/badge/EasyEDA%20Pro-.eprj3%20V4.1.70%2B-orange)
[![JLCEDA Marketplace](https://img.shields.io/badge/%E5%98%89%E7%AB%8B%E5%88%9BEDA%E6%89%A9%E5%B1%95%E5%B9%BF%E5%9C%BA-FabVerify%20%E5%B7%B2%E4%B8%8A%E6%9E%B6-00b894)](https://jlc-ext.com/item/luciferc/fab-verify-inspector)
![Track](https://img.shields.io/badge/%E5%98%89%E7%AB%8B%E5%88%9BEDA%20AI%E7%94%9F%E6%80%81%E7%83%AD%E8%BA%AB%E8%B5%9B-%E5%B7%A5%E5%85%B7%E7%94%9F%E6%80%81%E8%B5%9B%E9%81%93-red)

> 参赛话题：**#嘉立创EDA AI生态热身赛** ｜ 参赛赛道：工具生态赛道 ｜ 开源协议：MIT License ｜ [🌐 在线交互展台（免安装直接体验）](https://xuxiaojiu0701-collab.github.io/jlc-fab-verify/) ｜ [嘉立创 EDA 扩展广场（已上架）](https://jlc-ext.com/item/luciferc/fab-verify-inspector) ｜ [完整量化评测报告](docs/EVALUATION_REPORT.md)

`jlc-fab-verify` 是一款面向嘉立创 EDA 专业版（`.eprj3`）的**纯只读、零 GUI 依赖、100% 确定性**跨源生产包一致性核验引擎。它直接以 `.eprj3` 源工程（`.epcb2` / `.esch2` / `.evar`）为设计意图真值，对导出的 Gerber RS-274X、Excellon 钻孔（含 `G85` 槽孔与负片内电层）、钢网开孔、BOM `.xlsx` 与 UTF-16 CPL 进行反向几何提取、反作弊刚体配准与 1-bit 无抗锯齿光栅连通域重建，在打样与 SMT 贴片下单前拦截致命交付错漏，并通过单文件交互式 `report.html`、EasyEDA Pro 原生扩展（`.eext` + `jlc-verify-bridge`）与原生 MCP Server（`jlc-verify-mcp`）打通人工复检与 AI Agent 闭环修复。

---

## ⚡ 30 秒快速上手（硬件工程师免 Python 版）

> **工作原理（100% 本地离线）**：本工具由 **「嘉立创 EDA 扩展（界面与导出）」+「本地校验引擎 `jlc-verify-bridge.exe`（本地铜皮光栅算力）」** 组成。所有工程文件与生产包只在您本机运算，**绝不上传任何云端服务器**。

1. **安装扩展并勾选 2 项必需权限**：前往 [嘉立创 EDA 扩展广场](https://jlc-ext.com/item/luciferc/fab-verify-inspector) 安装 **FabVerify 制造验证助手** → 打开 **高级 → 扩展管理器 → 已安装 → 配置** → 务必勾选 ✅ **显示在顶部菜单** + ✅ **允许外部交互**。
2. **下载并双击打开 `jlc-verify-bridge.exe`（使用插件前必开！）**：前往 [GitHub Releases 最新版本](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest) 下载单文件 **`jlc-verify-bridge.exe`**（免安装 Python，也可下载同页的 `jlc-fab-verify-windows-release.zip` 完整包）。**每次校验前双击打开它**——弹出深色状态小窗后，即使关闭窗口也会**自动常驻 Windows 右下角系统托盘（盾牌图标）**，请保持它在托盘运行、不要退出（`v0.4.0+` 若遇 Windows 保留端口冲突会自动切换 `39635 / 29635 / 19635 / 49636 / 49637`，扩展自动发现）。
3. **一键体检出单**：打开任意 PCB 文档 → 点击顶部菜单 **FabVerify → 一键导出并校验当前 PCB** → 秒出《出厂签收体检单》、白话中文修复指引与多层交互铜皮叠图（`report.html`）。

| 常见问题 | 快速解决 |
| :--- | :--- |
| **点击「一键导出并校验」报 `HTTP 500` 或“未检测到本地引擎”** | 99% 是未下载/未双击打开 **`jlc-verify-bridge.exe`**，或忘了勾选 **「允许外部交互」**。打开 `.exe` 并勾选权限后再点一次即可。 |
| **怎么确认 `.exe` 正在运行？** | 首次双击会弹出深色状态小窗；关闭小窗后查看 Windows 右下角托盘 **FabVerify 盾牌图标**（右键可重开状态页、`report.html`、复制地址或退出）。 |
| **仅查看别人导出的 JSON 报告需要 `.exe` 吗？** | **不需要**。点击顶部菜单 **「导入校验报告 JSON...」** 即可纯离线在画布高亮定位缺陷。 |

> 开发者 / CLI / MCP / CI 自动化接入方式详见下文 [快速开始](#快速开始)。

---

## 🤖 给 AI 智能体的一键安装与使用指令（Copy & Paste for AI）

不想自己折腾环境或一步步看文档？**直接复制下面对应的一段话发给你的 AI**（Claude Code / Codex / Cursor / Antigravity / Gemini CLI，或豆包 / DeepSeek / ChatGPT / Kimi）：

- **如果你有 AI 编程助手（自动克隆、装 CLI、挂载 MCP、跑冒烟自检）**：

```text
请先阅读 https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/blob/main/AGENTS.md（同时参考 skills/jlc-fab-verify/SKILL.md 和 docs/MCP_AND_SKILL_GUIDE.md），帮我以只读方式安装并接入 jlc-fab-verify：
1. 检查 Python 3.10+ 和 Git（若我不想装 Python，请改按 AGENTS.md 路径 A 带我安装嘉立创插件 + jlc-verify-bridge.exe）。
2. 克隆仓库执行 pip install -e .，把 jlc-verify-mcp 挂载到我当前使用的 AI 客户端 MCP 中。
3. 严禁修改我的 .eprj3 源工程和生产包目录，报告输出到独立目录；排查时优先用 verify_fab_package（overlay_format="none"）。
4. 用 examples/board_b_4layer 跑一次冒烟验证，确认返回 PASS（退出码 0），完成后告诉我以后如何发路径给你核验。
```

- **如果你不想装 Python（纯硬件工程师，让 AI 手把手带你用 `.eext` + `.exe`）**：

```text
请先阅读 https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/blob/main/extensions/easyeda-pro/README.md 和 AGENTS.md 的「路径 A」，用最通俗的中文一步步带我在嘉立创 EDA 专业版安装并运行「FabVerify 制造验证助手」+ 下载启动 jlc-verify-bridge.exe（务必提醒我勾选「显示在顶部菜单」和「允许外部交互」）；遇到 HTTP 500 或任何报错时，帮我按白话定位原因。
```

- **装好后，每次打样前直接发给 AI（验厂 + 复验闭环）**：

```text
请用 jlc-fab-verify 只读核验我的打样包：工程路径=<.eprj3目录>，生产包=<zip或目录>，变体=<default或.evar变体名>。按根因分组列出阻断项、位号、网络、mm 坐标和嘉立创 EDA 修改位置；我修完重新导出后，再用 compare_verification_runs 对比确认 RESOLVED 且 0 新增回归。
```

---

## 为什么不是重复造 DRC / DFM？

`jlc-fab-verify` 不替代设计期 DRC 或板厂工艺 DFM，而是专门填补 **「DRC 之后、投产下单之前」** 的跨源交付验真空白：

- **EasyEDA Pro DRC** 证明的是：**「你在软件里画的图符合设计规则」**（仅在导出前做内部自查）。
- **嘉立创下单页 DFM** 证明的是：**「你上传的 Gerber 满足工厂工艺下限」**（不知道你的原始设计意图，只能按上传文件做工艺检查）。
- **`jlc-fab-verify`** 证明的是：**「你最终打包发给工厂的 Gerber + 钻孔 + 钢网 + BOM + CPL，100% 忠实还原了 `.eprj3` 设计真值」**。

| 常见翻车场景（打板 / 贴片直接报废） | EasyEDA DRC | 嘉立创 DFM | `jlc-fab-verify` | 职责差异说明 |
| :--- | :---: | :---: | :---: | :--- |
| **混包 / 忘重导**：改了 PCB 只重导 Gerber，混入旧版 BOM、CPL 或钻孔 | 查不到 | 查不到 | **能查** | DRC 不看导出文件；DFM 不知道哪个版本才是设计真值 |
| **导出弹窗误操作**：漏勾内电层 / 阻焊 / 钢网层，或误开镜像与缩放 | 查不到 | 部分漏层可能放行 | **能查** | DRC 运行在导出之前，管不到导出器配置与打包结果 |
| **BOM ↔ CPL ↔ PCB 错配**：BOM 漏位号，或 `.evar` DNP 器件仍留在 CPL 照贴 | 查不到 | 查不到 | **能查** | PCB DRC 不校验 BOM / CPL 表格与 `.evar` 装配变体 |
| **CPL 旋转角 / 坐标 / 正反面偏错**：坐标或旋转角与设计不一致 | 查不到 | 查不到 | **能查** | 需与 `.epcb2` 封装中心、背面镜像（`x -> -x`）及角度校准交叉比对 |
| **槽孔 / 钻孔导出异常**：Type-C `G85` 槽孔丢失、PTH/NPTH 分错、孔径漂移 | 查不到 | 查不到（按文件照钻） | **能查** | 需解析 `.DRL`（含 Via 去重）并反向对齐 `.epcb2` 焊盘与过孔 |
| **阻焊 / 钢网实际开窗缺失**：导出的 `GTS`/`GBS`/`GTP`/`GBP` 漏开窗或桥接 | 查不到 | 查不到 | **能查** | DRC 只验规则，不验证最终光绘开窗面积与存在性 |
| **最终铜皮物理断线 / 短路**：忘重铺铜导出、内层 Anti-pad 或负片极性导错 | 查不到导出态 | 查不到（无网表） | **能查** | 从最终 Gerber（正/负片）+ PTH 钻孔 1-bit 光栅反推连通域对比网表 |
| **线宽 / 线距 / 最小孔径 / 丝印压焊盘** | **强项** | **强项** | 不重复造轮子 | 属于设计规则与工艺规范检查，交回 DRC 与 DFM 处理 |

> 在 **AI Agent 自动画板 + CLI 自动导出** 的流水线中，不再有人眼逐层扫 Gerber Viewer 兜底，最危险的正是“软件内 DRC 0 报错、但交付包静默缺层或错包”。`jlc-fab-verify` 正是卡在 CI 与下单前的最后一道自动化 Sign-off 门禁。

---

## 系统架构与交付形态

```mermaid
flowchart LR
    PROJ[".eprj3 / .epcb2 / .evar 设计真值"] --> ENG["确定性配准与七维核验引擎"]
    FAB["制造压缩包 (Gerber + Excellon + BOM + CPL)"] --> ENG
    ENG --> CLI["CLI 与无头 CI 门禁 (Exit 0/1/2/3/4)"]
    ENG --> HTML["单文件交互式 report.html 工作台"]
    ENG --> EDA["EasyEDA Pro 三模式联动 (.eext v0.5.0 + jlc-verify-bridge)"]
    ENG --> MCP["AI Agent 闭环 (jlc-verify-mcp + --report-format agent + SKILL.md)"]
```

### 核心引擎能力

1. **纯只读真值抽取（`truth_extractor.py`）**：直读 `.epcb2` 多文档 `head||body|` 数据流与 tombstone 语义、嵌入式 `FOOTPRINT` 镜像变换、11 层板框/挖槽圆弧以及原生 `.evar` + `.esch2` 变体 DNP 穿透映射。Board-B（294 器件）与 EasyEDA Pro 真实导出的 CPL 比对误差 `<= 0.0004 mm`。
2. **全方言生产包解析与反作弊刚体配准（`fab_parser.py` / `aligner.py`）**：原生兼容 EasyEDA Pro `G04 Layer:`、Gerber X2 `%TF.FileFunction` 与 Protel 命名；支持嵌套 Gerber `.zip` 解压、`%AM` 宏（含 Primitive 7 热焊盘与旋转图形）、`G36/G37` 多轮廓区域、`%IPNEG*` / `%TF.FilePolarity,Negative*` 负片极性、Excellon `G85` 槽孔与 `Drill_PTH_Through_Via.DRL` 去重、带横幅 `.xlsx` BOM、UTF-16 LE TSV CPL；严格锁定 `|scale - 1.0| <= 0.001` 与 `max_residual_mm <= 0.05 mm`。
3. **七维确定性核验与 1-bit 无抗锯齿光栅连通域（`src/jlc_fab_verify/checks/`）**：
   - `check_outline`（板框几何、挖槽轮廓、1–16+L 多层铜层完整性）
   - `check_drill`（PTH/NPTH 分类、孔径、最低环宽、`G85` 槽孔长度与角度、叠孔/PTH-NPTH 重叠与孔到板边 `< 0.25mm` 安全距）
   - `check_pad_mask`（焊盘阻焊开窗存在性、空阻焊层拦截、面积比与相邻阻焊桥风险）
   - `check_stencil`（按设计真值对比焊盘/全局钢网扩展与自定义 7/8 层异形开孔、空钢网层拦截、分窗栅格面积合计及禁用锡膏焊盘意外开窗 `UNEXPECTED_STENCIL_OPENING`）
   - `check_cpl`（中点/正反面/旋转角偏置规则校准与多行重复拦截）
   - `check_bom_cpl`（Design truth ↔ BOM ↔ CPL 三向对账、立创 `Cxxxx` 格式、BOM 数量/位号一致性及 `.evar` DNP 漏网拦截）
   - `check_connectivity`（`20 um/px` 粗扫 + `5 um/px` `1px` 重叠瓦片精扫，`LINE_8` 无抗锯齿光栅化，`OpenCV` 与 `Pillow` 双后端，支持 2/4/6/8+L 正片与 `%IPNEG*` / `%TF.FilePolarity,Negative*` 负片内电层 Anti-pad / 热焊盘 / 分割平面重建）。

---

## 实测视觉证据（Board-B 官方 4 层板）

以下图片由 [generate_readme_assets.py](scripts/generate_readme_assets.py) 在只读模式下基于真实 4 层板 `examples/board_b_4layer` 生成：

| 干净基线叠图（`exit=0`, `0` 缺陷） | 复合缺陷注入整板红框（短路 + 缺孔 + 旋偏） | 局部放大证据裁剪（`U1:32-33` 铜皮桥接） |
| :---: | :---: | :---: |
| ![Board-B Clean Overlay](docs/assets/board_b_clean_overlay.png) | ![Board-B Defect Overlay](docs/assets/board_b_defect_overlay.png) | ![Board-B Defect Crop](docs/assets/board_b_defect_crop.png) |

- **交互式离线 `report.html` 工作台**（[html_report.py](src/jlc_fab_verify/html_report.py)）：零外部 CDN、单文件双击即开；Top/Bottom/Split 以及多层板动态 **`Inner1..InnerN` 内电层** SVG 交互视口内嵌对齐的 1-bit Gerber 铜皮叠图、**中英文一键切换**（默认中文并呈现白话解释）、回环模式 **黑油沉金 ENIG 主题实时同步**、滚轮缩放/拖拽平移、`(mm | mil)` 实时坐标读取、分层显隐（含 `Copper`）、按严重度/检查项/图层/根因聚类过滤、内嵌 Base64 证据图灯箱，并支持一键生成定位脚本与客户端 `.eext` / Gateway 联动跳转。
- **EasyEDA Pro 客户端三模式联动**（[eda_bridge.py](src/jlc_fab_verify/eda_bridge.py)、[extensions/easyeda-pro/](extensions/easyeda-pro/README.md)、[扩展广场直达](https://jlc-ext.com/item/luciferc/fab-verify-inspector)）：
  - **Mode A — 离线只读 JSON 核查**：零本地服务，在 EasyEDA Pro 扩展广场搜索 **FabVerify 制造验证助手** 或导入 `extensions/easyeda-pro/jlc-fab-verify-inspector.eext`（`v0.5.0`），直接载入 `verify_findings.json` / `agent_report.json` 并一键只读高亮/聚焦 PCB 器件、焊盘与网络。
  - **Mode B — 客户端一键实检、《出厂签收体检单》与 `.evar` 变体校对**：搭配本地免 Python 单文件 `jlc-verify-bridge.exe`（Windows 双击无黑框弹出独立深色桌面小窗并常驻右下角系统托盘，默认 `http://127.0.0.1:49635/`，遇 Windows 系统保留端口冲突自动切换备用端口 `39635 / 29635 / 19635 / 49636 / 49637`，扩展与 MCP 自动探测发现），在 EasyEDA Pro 顶部菜单点击 **FabVerify → 一键导出并校验当前 PCB** 即刻生成《出厂签收体检单》（板框尺寸与免费打样分档提示——含 `1–4L ≤100×100mm` 与 `6L沉金 ≤50×50mm`、BOM/CPL/DNP 对账、双面少量贴片省钱提示、缺立创编号与最小钻孔/环宽指标、对比上次校验闭环进度条、7 维核验灯条含 `net_open`/`net_short`），并可一键在浏览器打开多层交互叠图 `report.html`。
  - **Mode C — Live AI MCP ↔ Bridge ↔ `.eext` 双向闭环**：AI 编程助手调用 `jlc-verify-mcp` 时自动同步结果到活跃网桥，`locate_finding_in_easyeda` 优先经由已连接的 `.eext` 实时高亮居中画布（离线时回退至 `Run API Gateway` 或确定性只读 JS）。
  - **可选彩蛋 — ENIG-1K 黑油沉金创世铭牌**：前 1,000 位 GitHub Star 支持者可在桌面伴侣或面板自愿铸造唯一编号纪念铭牌（支持导出 PNG），解锁三端同步的哑光黑油 + 24K 沉金外观；不点 Star 全部功能照常 100% 免费离线使用。

---

## 目标验收表（Roadmap & Acceptance Criteria）

### 必达核心目标（G1–G6）

| 编号 | 目标模块 | 验收标准 | 权重 | 实测状态 |
| :---: | :--- | :--- | :---: | :---: |
| **G1** | `.eprj3` 纯只读真值抽取与安全边界 | 解析 `.eprj3`/`.epcb2`/`.evar` 输出 Schema v1.0 `design_truth.json`；Board-B 实测误差 `<= 0.0004 mm`；输入 SHA-256 100% 不变；拦截路径冲突与 Zip Slip | 15% | ✅ **已验收** |
| **G2** | 生产包解析、刚体配准与动态错误预算 | 兼容 `G04` / X2 / Protel、嵌套 `.zip`、Via 去重、`G85` 槽孔、横幅 `.xlsx` 及 UTF-16 TSV CPL；`\|scale - 1.0\| <= 0.001` 且 `max_residual_mm <= 0.05 mm` | 15% | ✅ **已验收** |
| **G3** | 七大确定性跨源一致性核验器 | 覆盖板框/层数、钻孔/槽孔、焊盘/阻焊、钢网开孔、CPL 坐标/正反面/旋转角、BOM/CPL/`.evar` 三向对账 | 30% | ✅ **已验收** |
| **G4** | 2L/4L 1-bit 无抗锯齿光栅连通域核验 | 检出铜层断路（`net_open`）与跨网短接（`net_short`），峰值内存 `< 500 MB` | 15% | ✅ **已验收** |
| **G5** | 可视化叠图报告与纯离线 CI 门禁 | 输出 `verify_findings.json`、`report.md`、交互式 `report.html`、红框叠图（SVG/PNG）、`crops/*.png` 与 GitHub Actions CI | 10% | ✅ **已验收** |
| **G6** | 多套开源测试板 + 8 类缺陷注入自测套件 | Board-B 4L 干净基线 0 误报；8 类 27 用例总体召回率 `100%`、6 项核心致命缺陷召回率 `100%`、FP `= 0`；覆盖 Board-A/B/C 多板回归 | 15% | ✅ **已验收** |

### 拓展目标（S1–S2）

| 编号 | 拓展能力 | 实测交付 | 当前状态 |
| :---: | :--- | :--- | :---: |
| **S1** | 4 层正/负片内电层连通域与 ROI 精扫 | 支持正片与 `%IPNEG*` / `%TF.FilePolarity,Negative*` 负片热焊盘/Anti-pad/分割平面、`5 um/px` 瓦片 ROI 复核 | ✅ **已验收** |
| **S2** | AI Agent 闭环与 EasyEDA Pro 客户端联动 | `--report-format agent --stdout`、`jlc-verify-mcp`（6 工具 + 资源 + 提示词）、`SKILL.md`、交互式 `report.html` + `.eext` + `jlc-verify-bridge` | ✅ **已验收** |

---

## 基准实测矩阵

### 1. 真实开源工程与高复杂度压力测试板

| 工程矩阵 | 层数 / 器件 / 封装特征 | 核验结论与覆盖点 |
| :--- | :--- | :--- |
| **Board-A（`board_a_2layer`）** | 2L / 12 SMT / 1 PTH | 精确捕获原板天然 2 处未连完 `net_open`（`GND`/`VCC`），其余 6 项核验 0 误报；6 类注入缺陷 `6/6`（`100%`）召回 |
| **Board-B（`board_b_4layer`）** | 4L / 294 器件 / 380 过孔 / 4 `G85` 槽孔 | 干净包 `exit=0`、`0 fatal / 0 error / 0 warn`；8 类 27 注入 + 3 结构门禁全部通过 |
| **Board-C（`board_c_variant`）** | 4L / 原生 `.evar` `lite` 变体（禁装 `C1,R1,R2`） | `default` 干净包 `exit=0`；`--variant lite` 误传默认包拦截 `C1/R1/R2` 漏网；`lite` 干净导出 `exit=0` 通过 |
| **双面混装 2L 压测板** | 2L / Top+Bottom 镜像旋转（`0°/90°/180°/270°`）+ 挖槽 + `G85` 槽孔 | 干净包 `exit=0`；覆盖背面 CPL 旋偏、正反面误翻、`GBS` 漏开窗、`GBP` 漏钢网、`GBL` 断路/短路 `7/7` 拦截 |
| **4L 负片内电层压测板** | 4L / `%IPNEG*`（`Inner1`）+ `%TF.FilePolarity,Negative*`（`Inner2` 分割） | 干净包 `exit=0`（OpenCV 与 Pillow 离线回退双后端一致）；精准拦截删 Anti-pad 短路、删热焊盘断路、删分割线短路 |
| **大尺寸高密度细间距压测板** | `140×90 mm` 4L / `0.40 mm` 间距 QFN + 120+ 过孔 + 负片内电层 | 干净包 `exit=0`（0 伪短路），`Peak Working Set < 500 MB`（实测 `~283 MB`） |

### 2. G6 8 类缺陷注入门禁摘要（Board-B 4L）

- **干净基线**：`exit_code=0`，`findings=0`，Schema v1.0 契约全通过，`project_unchanged=True`，`package_unchanged=True`
- **注入召回**：`27/27`（`Recall=100.00%`、`Precision=100.00%`、`F1=100.00%`、`FP=0`）
- **核心 6 类致命缺陷召回**：`18/18`（`100.00%`），结构与反作弊门禁 `3/3 PASS`
- **资源预算**：Peak Working Set `< 205 MB`（远低于 `< 500 MB` 阈值）

### 3. 多模型生态兼容性套件（`benchmarks/multi_model_eval.py`）

内置统一 5 任务真板与闭环修复评测基准（涵盖 `T1_board_b_clean` 防幻觉、`T2_board_a_net_open`、`T3_board_c_variant_lite`、`T4_board_b_cpl_rot90`、`T5_board_b_compound_fatal`），预置 **15 家全球云端厂商/路由**（Google Gemini、OpenAI、Anthropic、DeepSeek、Alibaba Qwen、Moonshot Kimi、Zhipu GLM、MiniMax、xAI Grok、ByteDance Doubao、Mistral AI、Groq、NVIDIA NIM、SiliconFlow、OpenRouter）及本地 Ollama、离线确定性基线共 **17 项**配置模板（支持 `.env.example` -> `.env` 自动加载）。

- **离线 CI 确定性基准（`--mode mock`）**：`agent-report` `5/5`（`avg_score=100.0`, `COMPATIBLE`）、`mcp-closed-loop` `5/5`（`avg_score=100.0`, `COMPATIBLE`）。
- **多厂商实测命令**（复制 `.env.example` 为 `.env` 并填入一个或多个 API Key 后运行；Windows PowerShell 将 `PYTHONPATH=src` 写为 `$env:PYTHONPATH="src";`）：

```bash
PYTHONPATH=src python benchmarks/multi_model_eval.py \
  --mode live \
  --eval-protocol mcp-closed-loop \
  --providers all-configured \
  --out ./tmp_out/eval_live
```

---

## 快速开始

### 0. 硬件工程师 3 步零 Python 上手（推荐）

1. **安装扩展并勾选必需权限**：前往 [嘉立创 EDA 扩展广场](https://jlc-ext.com/item/luciferc/fab-verify-inspector) 安装 **FabVerify 制造验证助手**，在 **已安装 → 配置** 中务必勾选 **「显示在顶部菜单」** 与 **「允许外部交互」**。
2. **下载并保持 `jlc-verify-bridge.exe` 运行**：前往 [GitHub Releases 最新版本](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest) 下载 `jlc-verify-bridge.exe`（免 Python 单文件），**每次使用插件进行一键实检或外部包校验前务必先双击打开它**（关闭小窗后常驻 Windows 右下角系统托盘盾牌图标，请勿退出；遇端口冲突自动切换备用端口）。
3. **一键校验当前 PCB**：回到嘉立创 EDA 点击顶部菜单 **FabVerify → 一键导出并校验当前 PCB** 即可查看《出厂签收体检单》与多层交互叠图 `report.html`。

### 1. 开发者安装依赖（标准安装 / 开发模式安装）

```bash
pip install -r requirements.txt
pip install .          # 或开发模式：pip install -e .
```

> 核心校验零依赖 GUI 即可运行；`pygerber` / `gerbonara` / `opencv-python-headless` 为增强可选项（`pip install ".[fab]"`），未安装时自动无缝切换内置纯 Python RS-274X 与 Pillow 1-bit 回退引擎。Windows 非管理员终端未执行 `pip install` 直接跑源码时，可在 PowerShell 先设置 `$env:PYTHONPATH="src"`（Linux/macOS 使用 `PYTHONPATH=src`）。

### 2. CLI 一键核验与交互式 `report.html`

```bash
# 运行真实 4 层参考板 Board-B 并生成交互式 report.html + agent_report.json + 证据叠图
jlc-verify --project ./examples/board_b_4layer/project \
           --package ./examples/board_b_4layer/fab_clean.zip \
           --out ./out/board_b \
           --variant default

# 若未 pip install -e .，可使用模块方式调用：
PYTHONPATH=src python -m jlc_fab_verify \
  --project ./examples/board_c_variant/project \
  --package ./examples/board_c_variant/fab_default_clean.zip \
  --variant lite \
  --out ./out/board_c_lite
```

输出目录下可直接双击打开 `report.html` 查看双面交互叠图与高清证据裁剪图。

### 3. EasyEDA Pro 客户端三模式联动与独立发行包

```bash
# 1) 构建确定性原生扩展 .eext (v0.5.0) 并在 EasyEDA Pro 扩展管理器导入
python scripts/build_eext.py
# 输出：extensions/easyeda-pro/jlc-fab-verify-inspector.eext

# 2) 启动本地回环网桥（提供 http://127.0.0.1:49635/ 状态页、一键实检、AI 联动与裁剪图服务）
jlc-verify-bridge serve --port 49635
# 或加载已有报告目录启动：
jlc-verify-bridge serve --report ./out/board_b --port 49635

# 3)（可选）打包免 Python 单文件 Windows 可执行程序与发行包（含 7 项隔离冒烟验证）
python scripts/build_bridge_exe.py --smoke-test

# CLI 快速探测与干跑测试：
jlc-verify-bridge status
jlc-verify-bridge locate --report ./out/board_b --finding-id F-0001 --dry-run
```

详见 [交互式报告与客户端桥接指南](docs/INTERACTIVE_REPORT_AND_EDA_BRIDGE.md)。

### 4. AI Agent 与原生 MCP 闭环接入

- **MCP Server（`jlc-verify-mcp`）**：提供 6 个工具（`verify_fab_package`、`inspect_project_variants`、`explain_finding`、`compare_verification_runs`、`get_verification_capabilities`、`locate_finding_in_easyeda`）、技能资源 `jlc-fab-verify://skill/SKILL.md` 与闭环 Prompt 模板。客户端配置详见 [MCP 与 Skill 接入指南](docs/MCP_AND_SKILL_GUIDE.md) 及 [SKILL.md](skills/jlc-fab-verify/SKILL.md)。
- **轻量 CLI Agent 输出模式**（最小上下文占用，纯净 JSON 输出至 stdout）：

```bash
PYTHONPATH=src python -m jlc_fab_verify \
  --project ./examples/board_a_2layer/project \
  --package ./examples/board_a_2layer/fab_clean.zip \
  --out ./out/board_a_agent \
  --report-format agent \
  --overlay-format none \
  --stdout
```

### 5. 运行测试、契约校验与多板压测

```bash
# 1) Schema v1.0 契约与黄金样例校验
python validate_contracts.py

# 2) 全量自动化单元/端到端/压测测试套件
python -m unittest discover -s tests -v

# 3) G6 多板缺陷注入与结构门禁全套回归（Board-B / Board-C / Board-A）
PYTHONPATH=src python tests/mutation_suite.py --board all --out ./tmp_out/mutation_all

# 4) 离线多模型协议兼容性评测
PYTHONPATH=src python benchmarks/multi_model_eval.py --mode mock --eval-protocol agent-report --out ./tmp_out/eval_agent
PYTHONPATH=src python benchmarks/multi_model_eval.py --mode mock --eval-protocol mcp-closed-loop --out ./tmp_out/eval_mcp

# 5) 一键生成 5 场景评审演示集散中心（含 offline index.html 与 SHA-256 只读校验）
PYTHONPATH=src python scripts/run_demo_showcase.py --out ./demo_showcase
```

### 6. 可一键复现的验收用例（正常 + 异常 + 安全拦截）

| 用例编号 | 场景说明 | 一键复现命令（在仓库根目录执行） | 预期退出码与可验证输出 |
| :---: | :--- | :--- | :--- |
| **AC-01** | 4 层参考板干净基线（Board-B，294 器件 / 4 `G85` 槽孔） | `PYTHONPATH=src python -m jlc_fab_verify --project examples/board_b_4layer/project --package examples/board_b_4layer/fab_clean.zip --out ./tmp_out/ac01` | 退出码 `0`；`fatal=0, error=0, warn=0`；输出 `report.html`、`verify_findings.json`、`agent_report.json` 与叠图 |
| **AC-02** | 2 层板天然断路拦截（Board-A，`GND`/`VCC` 未布完线） | `PYTHONPATH=src python -m jlc_fab_verify --project examples/board_a_2layer/project --package examples/board_a_2layer/fab_clean.zip --out ./tmp_out/ac02` | 退出码 `1`；精准捕获 `GND`/`VCC` 两处 `net_open`，其余 6 类检查 `0` 误报，附带 `crops/*.png` |
| **AC-03** | 原生 `.evar` 装配变体 DNP 漏网拦截（Board-C `--variant lite`） | `PYTHONPATH=src python -m jlc_fab_verify --project examples/board_c_variant/project --package examples/board_c_variant/fab_default_clean.zip --variant lite --out ./tmp_out/ac03` | 退出码 `1`；识别 `C1, R1, R2` 禁装器件误留在默认 CPL/BOM 中（`DNP_VARIANT_LEAK_CPL` / `DNP_VARIANT_LEAK_BOM`） |
| **AC-04** | 评审一站式 5 场景演示中心（含复合致命缺陷、1% 缩放反作弊、Zip Slip 拦截） | `PYTHONPATH=src python scripts/run_demo_showcase.py --out ./demo_showcase` | 退出码 `0`；生成 `demo_showcase/index.html`、`demo_manifest.json`、`DEMO_SUMMARY.md`，6 项源输入 SHA-256 全不变 |
| **AC-05** | AI Agent 精简诊断输出 + 多模型闭环基准 | `PYTHONPATH=src python -m jlc_fab_verify --project examples/board_a_2layer/project --package examples/board_a_2layer/fab_clean.zip --out ./tmp_out/ac05 --report-format agent --overlay-format none --stdout` | 退出码 `1`；`stdout` 输出合法 JSON，`stderr` 输出状态摘要；配合 `benchmarks/multi_model_eval.py --mode mock` 双协议 `5/5` 通过 |
| **AC-06** | 安全防线拦截（`--out` 写入输入目录内部拒绝执行） | `PYTHONPATH=src python -m jlc_fab_verify --project examples/board_b_4layer/project --package examples/board_b_4layer/fab_clean.zip --out examples/board_b_4layer/project/forbidden_out` | 退出码 `2`；`stderr` 打印隔离报错并拒绝创建目标目录，源工程保持 0 写入 |

更多实测数据、边界矩阵与多厂商实测说明请参阅 [完整量化评测报告（docs/EVALUATION_REPORT.md）](docs/EVALUATION_REPORT.md)。

---

## 演示视频与问题反馈

- **公开演示视频（抖音）**：https://v.douyin.com/kDv4iKpdVT0/
- **问题反馈 / 误报提交 / 建议**：[GitHub Issues](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/issues)（在插件面板点击 **「复制诊断」** 可一键复制不含工程文件的脱敏版本信息直接粘贴提交）
- **本地一键重现视频演示环境**：

```bash
PYTHONPATH=src python scripts/run_demo_showcase.py --out ./demo_showcase
# 然后用浏览器直接打开 ./demo_showcase/index.html，可一键浏览 5 个场景的 report.html 与只读 SHA-256 校验表
```

---

## 退出码、安全铁律与当前边界

### 退出码规范

| 退出码 | 含义 |
| :---: | :--- |
| `0` | 核验通过（0 `fatal` / 0 `error`；`--strict` 下 0 `warn`） |
| `1` | 检出阻断级生产缺陷 |
| `2` | 命令行参数错误、输出目录与输入路径冲突、恶意压缩包或缺少必需文件 |
| `3` | `lceda-pro` CLI 不可用或版本低于 V4.1.70（仅 `--truth-mode cli`） |
| `4` | 源工程格式不受支持、解析失败或反作弊配准阻断 |

### 安全边界与当前明确局限

- **纯只读零污染**：校验前后输入目录与压缩包 SHA-256 100% 不变；拒绝 `--out` 指向输入目录内部；`.zip` 解压防御 Zip Slip 与 Zip Bomb；客户端联动仅允许回环地址 `127.0.0.1` / `localhost` 与只读选择/高亮 API；**唯一可选外网请求**：仅在你主动输入 GitHub 用户名并点击「铸造沉金铭牌」时，由本地伴侣只读查询一次 GitHub 公开 API（`api.github.com`）以核验 Star，绝不上传任何工程文件或板级数据。
- **明确局限**：当前面向 **1 层至多层（2/4/6/8+ 层）常规刚性单板（通孔 PTH/NPTH）**；**暂不支持** ODB++ / IPC-2581、盲埋孔、刚挠结合板与拼板（`.epan2`），以上边界均会在输出 JSON 与交互报告中显式声明。

---

## 仓库目录结构

```text
jlc-fab-verify/
├── .github/workflows/fab-verify.yml          # 无头 Linux CI 全量门禁 + Windows 打包工作流
├── .env.example                              # 零密钥多模型评测环境变量模板（复制为 .env 使用）
├── AGENTS.md                                 # 给 AI 智能体的安装、MCP 挂载与 5 步核验指南
├── benchmarks/                               # 多模型兼容性 5 任务标准评测与 17 项厂商注册表
├── config/
│   ├── layer_patterns.yaml                   # Gerber X2 / 嘉立创 / Protel 层识别规则
│   └── jlc_cpl_rotation_offsets.yaml         # CPL 封装旋转角偏移校准配置
├── docs/
│   ├── assets/                               # README 实测叠加图与证据裁剪图
│   ├── EVALUATION_REPORT.md                  # 完整量化评测报告与目标追溯矩阵
│   ├── INTERACTIVE_REPORT_AND_EDA_BRIDGE.md  # 单文件工作台与三模式客户端联动指南
│   ├── MCP_AND_SKILL_GUIDE.md                # MCP Server 与多客户端挂载指南
│   └── PHASE0_SPIKE_GUIDE.md                 # 真实工程导出与技术排雷指南
├── examples/                                 # 3 套开源参考板（Board-A / Board-B / Board-C）
├── extensions/easyeda-pro/                   # EasyEDA Pro 原生 .eext 插件源码与打包产物 (v0.5.0)
├── schema/v1.0/                              # Schema v1.0 契约、语义不变量与 golden 样例
├── scripts/
│   ├── bridge_exe_entry.py                   # PyInstaller 单文件网桥入口
│   ├── build_bridge_exe.py                   # 构建 jlc-verify-bridge.exe + Release Zip + 冒烟测试
│   ├── build_eext.py                         # 确定性打包 jlc-fab-verify-inspector.eext
│   ├── build_pages_site.py                   # 生成 GitHub Pages 在线交互展台（_site/）
│   ├── generate_readme_assets.py             # 只读生成 README 展示 PNG 证据图
│   ├── run_demo_showcase.py                  # 一键运行 5 场景演示套并生成离线 index.html 总控台
│   └── spike/                                # Phase 0 技术探针脚本
├── skills/jlc-fab-verify/SKILL.md            # 标准 AI Agent Skill 规范
├── src/jlc_fab_verify/                       # 核心核验引擎、交互报告、桥接器、MCP Server 与 _bundled 打包资产
├── tests/                                    # 契约、内核、UI/桥接、压测与 G6 变异测试套件
├── validate_contracts.py                     # Schema v1.0 与语义不变量独立校验器
├── pyproject.toml
├── requirements.txt
└── LICENSE                                   # MIT License
```
