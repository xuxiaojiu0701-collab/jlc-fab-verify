# FabVerify 制造验证助手（嘉立创 EDA 专业版扩展）

> **🛡️ 与嘉立创 DRC 零冲突 · 100% 本地只读**：专拦软件内 DRC 查不到的「导出→打板」交付硬伤，现已升级 **`v0.7.2`** — **6 大王牌能力**：一行 URL 9 工具 AI 遥控、3 模式像素级铜皮版本 Diff（叠加/卷帘/闪烁）& 留痕豁免 ECO、可复用 GitHub Action + SHA-256 证据包验真、面板与报告同步绿/黄/灰免费打样核查条、标杆级 iBOM（料袋扫码 / 画布反查 / `Pin-1` / `1:1` 真实焊盘打印）。

### 🔥 6 大王牌亮点（装完 1 秒看懂为什么好用）

| 核心亮点 | 解决什么痛点 |
| :--- | :--- |
| **🛡️ 与 DRC 零冲突 · 7 大核心交付检查** | 主栏只拦 **① 漏层/阻焊钢网空层 ② 1–16+L 铜皮光栅断短路（附万用表测点）③ PTH/NPTH 与 `G85` 槽孔错配 ④ 阻焊/钢网漏开窗 ⑤ `.evar` DNP 变体漏网 ⑥ CPL 旋偏/正反面翻错 ⑦ 同一立创 C 码填错规格**；焊环/孔边距等 DRC 重叠项自动收进可折叠「参考提示」，**不和嘉立创 DRC 打架** |
| **🤖 一行 URL 让 AI 直接遥控插件（9 工具）** | 无需装 Python！伴侣小窗自带 `http://127.0.0.1:49635/mcp`，插件**静默自动连接**；粘贴到 Cursor / Claude Code / Codex / Antigravity / Cherry Studio，说人话就能**遥控导出体检、画布高亮定位器件/网络、对比版本 Diff、弹出 iBOM** |
| **🔍 1-bit 像素级铜皮版本 Diff & ECO** | `jlc-verify diff` / AI 工具 `diff_fab_revisions` **智能锚点对齐**（单边扩板零误报），输出红（删铜）/ 绿（增铜）/ 灰（未变）逐层铜皮差异图（可 **50%–2000% 滚轮缩放拖拽**）+ BOM/CPL/PTH/NPTH/`G85` 槽孔 ECO 变更单 |
| **♻️ 6 行 YAML 接入 GitHub Actions 自动审板** | 仓库内置 Node 24 可复用 **`action.yml`**（`env:` 防命令注入 + 前置只读隔离校验），每次 PR 自动评论核验结论与可选像素级铜皮 Diff，团队级硬件 CI/CD 开箱即用 |
| **💰 常驻「嘉立创免费打样 & 省钱体检」** | **绿/黄/灰透明核查条**：一眼区分本地已核验项（`1–6L 10×10~100×100mm` 参考尺寸、过孔孔径、`<0.50mm` 细间距 BGA）与**待结算页人工确认灰项**（1.6mm/绿油/单片/沉金面积≤20%/领券档位），并揪出**同值多料号换料费**（区分无空格耐压/精度）与丝印压焊盘 / SMT Mark 点零误报提示 |
| **🔧 标杆级「手焊助手 (iBOM)」一键直达** | 面板《出厂签收体检单》内置 **`手焊助手 (iBOM)`** 直达按钮：**立创料袋扫码 / `Cxxxx` 秒搜全板高亮**、**`getScreenCTM` 精确画布反查**、**SMT `Pin-1` 极性箭头叠层**、**`1:1` 真实焊盘/孔打印核对（带 `50mm` 标尺与底面镜像）**与本地打勾进度 |

- **在线交互展台（免安装先体验）**：https://xuxiaojiu0701-collab.github.io/jlc-fab-verify/
- **实机演示视频（抖音）**：https://v.douyin.com/kDv4iKpdVT0/
- **官方扩展广场**：https://jlc-ext.com/item/luciferc/fab-verify-inspector
- **GitHub 开源仓库**：https://github.com/xuxiaojiu0701-collab/jlc-fab-verify
- **免 Python 本地引擎下载（必下 · Releases）**：https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest
- **问题反馈 / 建议**：https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/issues

---

## ⚡ 30 秒快速上手（首次使用必看！）

> **工作原理（100% 本地离线）**：本工具由 **「嘉立创 EDA 扩展（界面与导出）」+「本地校验引擎 `jlc-verify-bridge.exe`（本地铜皮光栅算力）」** 组成。所有图纸与生产文件只在您本机计算，**绝不上传任何云端服务器**。

1. **安装扩展并勾选 2 项必需权限**：安装完成后打开 **高级 → 扩展管理器 → 已安装 → 配置**，务必同时勾选：
   - ✅ **显示在顶部菜单**
   - ✅ **允许外部交互**
2. **下载并双击打开本地引擎 `jlc-verify-bridge.exe`（用插件前必须先打开！）**：
   - 前往 [GitHub Releases 最新版下载 `jlc-verify-bridge.exe`](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest)（免 Python 单文件，无需安装任何运行环境；也可以下载同页的 `jlc-fab-verify-windows-release.zip` 完整包）。
   - **每次使用“一键实检 / 外部生产包 / AI 遥控”前，先双击运行 `jlc-verify-bridge.exe`**：弹出深色状态小窗后，关闭小窗也会**自动常驻 Windows 右下角系统托盘（盾牌图标）**，且扩展启动后**自动静默连上 AI 遥控通道**（首次双击若 Windows Defender SmartScreen 提示，点「更多信息 → 仍要运行」即可，可用同页 `SHA256SUMS.txt` 校验哈希）。
   - *（免 Python 一行 URL 接入 AI 遥控：在小窗或面板「离线 / AI 联动」页点击「🤖 复制 AI 接入配置」，将 `http://127.0.0.1:49635/mcp` 粘贴到 Cursor / Antigravity / Claude Code / Codex / Cherry Studio，即可让 AI 一句话遥控当前插件导出体检、在画布高亮器件/网络或呼出手焊助手 iBOM！）*
3. **回到嘉立创 EDA 一键体检**：打开任意 PCB 文档 → 点击顶部菜单 **FabVerify → 一键导出并校验当前 PCB** → 秒出《出厂签收体检单》、白话中文修改指引与多层交互铜皮叠图（`report.html`）。

### ❓ 常见问题 10 秒排障

| 现象 | 原因与解决方法 |
| :--- | :--- |
| **点击「一键导出并校验」报 `HTTP 500` 或提示“未检测到本地引擎”** | 99% 是未下载 / 未双击打开 **`jlc-verify-bridge.exe`**，或忘了在扩展「配置」中勾选 **「允许外部交互」**。打开 `.exe` 并勾选权限后再点一次即可。 |
| **双击 `.exe` 后怎么确认它在运行？** | 首次双击会弹出深色状态小窗；关闭小窗后在 Windows 右下角任务栏托盘找到 **FabVerify 盾牌图标**（右键可重新打开状态页、`report.html`、复制地址或退出）。 |
| **Windows 提示端口冲突（`WSAEACCES 10013`）？** | `v0.4.0+` 已支持自动避让（`49635 → 39635 / 29635 / 19635 / 49636 / 49637`），WSL2 / Docker / Hyper-V 保留端口会自动切换，扩展也会自动发现。 |
| **不想下载 `.exe` 能用吗？** | **可以做轻量体检**：点击面板 **「⚡ 免 .exe 极速体检」** 秒查层数/板框尺寸/位号/料号/省钱项；仅查看 `verify_findings.json` / `agent_report.json` 也**无需 `.exe`**。完整 1-bit 铜皮光栅断短路、阻焊/钢网开窗与交互手焊图（iBOM）需启动本地 `.exe` 引擎。 |

### 🤖 不想自己看教程？复制这段话发给你的 AI 带你装

直接复制下面这段话发给豆包 / DeepSeek / ChatGPT / Kimi（或 Claude Code / Codex / Cursor）：

```text
请先阅读 https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/blob/main/extensions/easyeda-pro/README.md 和 AGENTS.md，用最通俗的中文一步步带我在嘉立创 EDA 专业版安装并运行「FabVerify 制造验证助手」（不需要装 Python）：提醒我勾选「显示在顶部菜单」和「允许外部交互」，从 Releases 最新版下载并双击运行 jlc-verify-bridge.exe（关闭小窗后常驻右下角托盘盾牌图标，100% 本地离线不上传工程）。如果我遇到 HTTP 500 或任何报错，请结合截图帮我排查。
```

> 开发者 / AI 编程助手也可直接读取仓库根目录 [`AGENTS.md`](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/blob/main/AGENTS.md) 一键安装 CLI 与 MCP Server（`jlc-verify-mcp`）。

---

## 一、功能演示 GIF（嘉立创 EDA 专业版实测）

展示外部生产包 + `.evar` 装配变体核对检出 DNP 漏出与偏差、白话中文解释卡、真实铜皮局部放大图以及一键实检通过的完整流程：

![FabVerify 功能演示 GIF](./images/demo.gif)

---

## 二、核心功能大图展示

### 1. `/mcp` 本地伴侣 + 拦截铜皮物理断路（附万用表最佳表笔测点与中文修复卡）

双击 `jlc-verify-bridge.exe` 后自动启动本机 `/mcp` 遥控服务并静默连上插件；拦截真实铜皮物理断路（同时支持自动发现 `.eprj3` 原生 `.evar` 装配变体如精简版 `lite` 的 DNP 漏网核对），每条问题附带「是什么 / 对制板的影响 / 怎么改」白话中文指引、万用表最佳表笔测点与 1-bit 铜皮光栅证据放大图：

![本地伴侣与铜皮物理断路检出及万用表测点](./images/demo-variant-fail.png)

### 2. 4L 100×100mm 一键实检通过 + 《出厂签收体检单》与绿黄灰核查条

即使板子零缺陷（`PASS`），面板也会呈现完整的《**出厂签收体检单**》：板框尺寸与嘉立创 `1–6L 10×10~100×100mm` 静态参考尺寸提示（扩展面板、免 `.exe` 极速体检与浏览器 `report.html` 均同步展示**绿/黄/灰透明核查条**，明确区分本地已核验项与待结算页确认灰项）、层数与正反面贴片分布（双面少量贴片自动弹出省钱提醒）、BOM/CPL/DNP 对账计数、缺立创编号（`Cxxxxxx`）与最小钻孔/环宽提醒、对比上次校验的闭环进度条、`7` 维核验灯条，以及一键打开支持 **动态多层内电层（`Inner1..InnerN`）+ 中英文切换 + 沉金主题实时同步** 的交互叠图（`report.html`）：

![4L 100×100mm 一键实检通过与免费打样体检](./images/demo-live-pass.png)

### 3. 标杆级「手焊助手 (iBOM)」（立创料袋扫码 / 画布反查 / `Pin-1` / `1:1` 真实焊盘打印）

面板《出厂签收体检单》点击 **`手焊助手 (iBOM)`** 一键直达！按阻容规格值归类并支持**立创料袋二维码 / `Cxxxx` 秒搜全板高亮**（双面自动分屏）、**基于 `getScreenCTM` 的精确画布反查（点击器件自动解筛并滚动到对应行）**、**SMT `Pin-1` 极性箭头叠层**与 **`1:1` 真实焊盘/孔打印核对（带 `50mm` 物理标尺与底面镜像）**，本地自动保存焊接进度：

![179 颗交互式手焊助手 iBOM 工作台](./images/demo-ibom-workbench.png)

### 4. 4 层板真实 1-bit 光栅铜皮叠图与桥接短路局部裁剪

直接从最终导出的 Gerber（支持正片与 `%IPNEG*` / `%TF.FilePolarity,Negative*` 负片内电层）+ PTH 钻孔反向光栅化重建连通域，精准拦截跨网铜皮桥接短路、物理断路、缺孔与贴片旋偏：

![4 层板真实 1-bit 光栅铜皮叠图与局部放大](./images/demo-copper-overlay.png)

---

## 三、顶部菜单与核心能力一览

| 菜单项 | 说明 | 是否需要打开 `.exe` | 对应接口 / 运行模式 |
| :--- | :--- | :---: | :--- |
| **一键导出并校验当前 PCB** | 只读导出当前 PCB 的 Gerber / BOM / CPL 并结合文档源码即时生成《出厂签收体检单》与问题定位卡 | **需要** | `POST /verify-live` |
| **打开制造验证面板...** | 打开三模式中文工作台（一键实检 / 外部生产包与 `.evar` 变体 / 离线 JSON & AI 联动），支持一键打开 `report.html` | 实检/外部包需要 | `POST /verify` · `POST /variants` · `POST /open-report` |
| **导入校验报告 JSON...** | 纯离线加载 `verify_findings.json` 或 `agent_report.json` 并在 PCB 画布高亮定位 | 不需要 | 纯离线浏览器模式 |
| **开启 / 关闭 AI 实时联动 (:49635)** | 连接本地伴侣与 MCP Server，允许外部 AI Agent 实时推送报告并自动缩放高亮当前 PCB 画布 | **需要** | `GET /events` · `POST /events/ack` · `POST /locate` |
| **清除画布校验高亮** | 一键清除画布上的全部临时指示框、选中态与网络高亮 | 不需要 | `POST /clear`（只读清理） |

### 与嘉立创 EDA 内置 DRC 的定位差异

- **内置 DRC**：检查**设计期板内几何规则**（线宽、线距、安全间距等）。
- **FabVerify 制造验证助手**：检查“**设计意图 → 最终生产包链路**”是否严格等价（阻焊/钢网漏开窗与空层事故、PTH/NPTH/`G85` 槽孔/叠孔/孔到板边距离偏差、CPL 坐标偏移/旋偏、BOM/CPL/`.evar` 变体与立创 `Cxxxx`/数量错配、以及 1–16+L 多层真实铜皮光栅连通域开短路）。

---

## 四、严格只读与 100% 本地回环隐私承诺

- **零写入 / 零修改**：仅调用只读文档读取、制造文件导出、图元高亮选中、指示标记绘制与视口缩放 API，**绝不创建、修改或删除任何原理图或 PCB 图元**。
- **100% 本地运算**：所有 `.eprj3` / Gerber / BOM / CPL 解析与光栅连通域校验均在您自己的电脑上完成，HTTP 通信严格限制在本机回环地址（默认 `127.0.0.1:49635`，冲突时自动切换备用端口 `39635 / 29635 / 19635 / 49636 / 49637`），**绝不向任何外部服务器上传您的工程源码或生产文件**。

### 可选彩蛋：创世验板师 · 黑油沉金铭牌（v0.3.1+）

- 前 **1,000** 位在 GitHub 点亮 ★ Star 的支持者，可点击面板右上角 **「✦ 沉金铭牌」** 免费铸造唯一编号的 **ENIG-1K 黑油沉金纪念铭牌**（支持一键下载 PNG 纪念图），并解锁同步生效于面板、桌面伴侣小窗与 `report.html` 的**哑光黑油 + 24K 沉金主题**。
- **纯自愿、零上传**：仅在你主动点击「铸造铭牌」时只读查询一次 GitHub 公开 API 并离线封存至本机；不点 Star 全部校验功能照常 100% 免费离线使用。

---

## English Overview

**FabVerify Inspector** (`v0.7.2`) is a strictly read-only EasyEDA Pro (`>= V2.2.0` / `V4.1.70+`) fabrication equivalence inspector designed for **zero conflict with built-in DRC**, with **Zero-Python AI Remote Control (`POST http://127.0.0.1:49635/mcp`)**, **3-mode 1-bit pixel-level copper revision diff (`jlc-verify diff` / `diff_fab_revisions`, Overlay / Swipe / Blink + audited waivers)**, **SHA-256 sign-off evidence pack verification (`jlc-verify verify-pack`) & export watch mode (`jlc-verify watch`)**, **reusable GitHub Action (`action.yml`)**, **always-visible JLCPCB free-prototype & cost-saving checks (synced green/amber/grey checklist in-panel & in `report.html`)**, and **direct Interactive Hand-Solder iBOM launch (LCSC bag QR scan, reverse lookup, Pin-1 arrows & 1:1 print)**:
- **30-Second Setup (Two Local Components, 100% Offline)**:
  1. Install the extension and check both **显示在顶部菜单** (Show in Top Menu) and **允许外部交互** (Allow External Interaction) in Extension Manager → Configure.
  2. Download and double-click **`jlc-verify-bridge.exe`** from [GitHub Releases](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest) — keep it running in the Windows system tray while verifying (auto-falls back across `49635 → 39635 / 29635 / 19635 / 49636 / 49637` if Windows reserves `49635`).
  3. Open any PCB → top menu **FabVerify → 一键导出并校验当前 PCB**.
- **Sign-Off Health Card & Closed-Loop Diff (`v0.3.0`–`v0.7.2`)**: Every run (even `PASS`) displays board size & domestic JLC static reference tier hints (`1–6L 10×10~100×100mm`), SMT side/BOM/DNP breakdown with double-sided minor-side SMT cost-saving hint, missing LCSC Part # count, min drill / annular ring metrics, run-to-run closed-loop diff banner, 7-check status pill bar (including `net_open`/`net_short` connectivity), and one-click launch of the bilingual (ZH/EN) interactive 1–16+L copper overlay (`report.html` with dynamic `Inner1..InnerN` views and live ENIG theme sync).
- **Pre-Order Practical Checks (`v0.4.0`)**: Stacked/overlapping drill hits, hole-to-board-edge `< 0.25mm` clearance (castellated half-holes exempted), `Cxxxx` LCSC format, BOM Quantity vs. designator count, and silent empty mask/paste Gerber layers.
- **ENIG-1K Genesis Badge & Theme (`v0.3.1`)**: Optional matte-black + 24K ENIG gold genesis badge & synced theme for the first 1,000 GitHub stargazers (PNG plaque export included).
- **Marketplace & Issues**: [EDA Extension Marketplace](https://jlc-ext.com/item/luciferc/fab-verify-inspector) | [GitHub Issues](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/issues).
