# FabVerify 制造验证助手（嘉立创 EDA 专业版扩展）

> **以工程设计意图为绝对真值的全链路只读“出厂签收质检员”**：一键比对当前 PCB 或外部导出的 **Gerber + Excellon 钻孔 + BOM + 坐标文件（CPL）** 与原工程设计意图之间的制造等价性偏差，**每次校验均生成可视化《出厂签收体检单》与 7 维核验灯条**，支持一键打开双面交互铜皮叠图（`report.html`）、画布标红定位缺陷区域与 AI Agent（MCP）双向实时联动。

- **官方扩展广场**：https://jlc-ext.com/item/luciferc/fab-verify-inspector
- **GitHub 开源仓库**：https://github.com/xuxiaojiu0701-collab/jlc-fab-verify
- **免 Python 单文件伴侣下载（Releases）**：https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases
- **问题反馈 / 建议**：https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/issues

---

## 一、功能演示 GIF（嘉立创 EDA 专业版实测）

展示外部生产包 + `.evar` 装配变体核对检出 DNP 漏出与偏差、白话中文解释卡、真实铜皮局部放大图以及一键实检通过的完整流程：

![FabVerify 功能演示 GIF](./images/demo.gif)

---

## 二、核心功能大图展示

### 1. 外部生产包与 `.evar` 变体核对（白话中文解释卡 + 铜皮放大图）

自动发现 `.eprj3` 工程中的全部 `.evar` 装配变体（如精简版 `lite`），拦截漏剔除的 DNP 器件、旋转角偏错与开窗异常，每条问题附带「是什么 / 对制板的影响 / 怎么改」中文指引与真实铜皮光栅证据放大图：

![外部生产包与变体核对检出偏差](./images/demo-variant-fail.png)

### 2. 一键实检当前 PCB + 《出厂签收体检单》

即使板子零缺陷（`PASS`），面板也会呈现完整的《**出厂签收体检单**》：板框尺寸（含嘉立创 `≤100×100mm` 免费打样尺寸提示）、层数与正反面贴片分布、BOM/CPL/DNP 对账计数、缺立创编号（`Cxxxxxx`）与最小钻孔/环宽提醒、对比上次校验的闭环进度条、`7` 维核验灯条（完整覆盖铜皮断/短路 `net_open`/`net_short`），以及一键在浏览器打开支持 **4 层内电层视图 + 中英文切换 + 沉金主题实时同步** 的双面交互叠图（`report.html`）：

![一键实检当前 PCB 通过](./images/demo-live-pass.png)

### 3. 4 层板真实 1-bit 光栅铜皮叠图与桥接短路局部裁剪

直接从最终导出的 Gerber（支持正片与 `%IPNEG*` / `%TF.FilePolarity,Negative*` 负片内电层）+ PTH 钻孔反向光栅化重建连通域，精准拦截跨网铜皮桥接短路、物理断路、缺孔与贴片旋偏：

![4 层板真实 1-bit 光栅铜皮叠图与局部放大](./images/demo-copper-overlay.png)

---

## 三、顶部菜单与核心能力一览

| 菜单项 | 说明 | 对应本地桥接接口 / 运行模式 |
| :--- | :--- | :--- |
| **一键导出并校验当前 PCB** | 只读导出当前 PCB 的 Gerber / BOM / CPL 并结合文档源码即时生成《出厂签收体检单》与问题定位卡 | `POST /verify-live` |
| **打开制造验证面板...** | 打开三模式中文工作台（一键实检 / 外部生产包与 `.evar` 变体 / 离线 JSON & AI 联动），支持一键打开 `report.html` 双面交互叠图 | `POST /verify` · `POST /variants` · `POST /open-report` |
| **导入校验报告 JSON...** | 纯离线加载 `verify_findings.json` 或 `agent_report.json` 并在 PCB 画布高亮定位（无需启动本地服务） | 纯离线浏览器模式 |
| **开启 / 关闭 AI 实时联动 (:49635)** | 连接本地伴侣与 MCP Server，允许外部 AI Agent 实时推送报告并自动缩放高亮当前 PCB 画布 | `GET /events` · `POST /events/ack` · `POST /locate` |
| **清除画布校验高亮** | 一键清除画布上的全部临时指示框、选中态与网络高亮 | `POST /clear`（只读清理） |

### 与嘉立创 EDA 内置 DRC 的定位差异

- **内置 DRC**：检查**设计期板内几何规则**（线宽、线距、安全间距等）。
- **FabVerify 制造验证助手**：检查“**设计意图 → 最终生产包链路**”是否严格等价（阻焊/钢网漏开窗、PTH/NPTH/`G85` 槽孔偏差、CPL 坐标偏移/旋偏、BOM/CPL/`.evar` 变体错配、以及 2L/4L 真实铜皮光栅连通域开短路）。

---

## 四、安装、权限配置与伴侣服务启动

1. **安装扩展**：在嘉立创 EDA 专业版扩展广场直接搜索 **FabVerify 制造验证助手** 安装，或访问 [扩展广场页面](https://jlc-ext.com/item/luciferc/fab-verify-inspector)；也可在 **高级 → 扩展管理器 → 导入** 本地 `.eext` 包。
2. **开启必需权限（重要）**：在 **已安装** 列表点击本扩展下方的 **配置**，务必勾选：
   - ✅ **显示在顶部菜单**
   - ✅ **允许外部交互** *（用于连接本机 `127.0.0.1:49635` 本地伴侣引擎及系统目录选择器；仅离线导入 JSON 报告时可不勾选）*
3. **启动本地伴侣服务**（使用“一键实检 / 外部生产包 / AI 联动”前启动）：
   - **Windows 免 Python 单文件版**：从 [GitHub Releases](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases) 下载并双击运行 `jlc-verify-bridge.exe`，双击即自动静默常驻 Windows 右下角系统托盘（无黑框，右键托盘图标可打开状态页、`report.html`、复制地址或退出）。
   - **Python CLI 模式**：安装后在终端运行 `jlc-verify-bridge serve --port 49635`。
4. **开始校验**：打开任意 PCB 文档，点击顶部菜单 **FabVerify → 一键导出并校验当前 PCB**，即可查看《出厂签收体检单》与完整双面交互叠图。

---

## 五、严格只读与 100% 本地回环隐私承诺

- **零写入 / 零修改**：仅调用只读文档读取、制造文件导出、图元高亮选中、指示标记绘制与视口缩放 API，**绝不创建、修改或删除任何原理图或 PCB 图元**。
- **100% 本地运算**：所有 `.eprj3` / Gerber / BOM / CPL 解析与光栅连通域校验均在您自己的电脑上完成，HTTP 通信严格限制在回环地址 `127.0.0.1:49635`，**绝不向任何外部服务器上传您的工程源码或生产文件**。

### 可选彩蛋：创世验板师 · 黑油沉金铭牌（v0.3.1 / v0.3.2）

- 前 **1,000** 位在 GitHub 点亮 ★ Star 的支持者，可点击面板右上角 **「✦ 沉金铭牌」** 免费铸造唯一编号的 **ENIG-1K 黑油沉金纪念铭牌**（支持一键下载 PNG 纪念图），并解锁同步生效于面板、桌面伴侣小窗与 `report.html` 的**哑光黑油 + 24K 沉金主题**。
- **纯自愿、零上传**：仅在你主动点击「铸造铭牌」时只读查询一次 GitHub 公开 API 并离线封存至本机；不点 Star 全部校验功能照常 100% 免费离线使用。

---

## English Overview

**FabVerify Inspector** (`v0.3.2`) is a strictly read-only EasyEDA Pro (`>= V2.2.0` / `V4.1.70+`) fabrication equivalence inspector:
- **Sign-Off Health Card & Closed-Loop Diff (`v0.3.0`–`v0.3.2`)**: Every run (even `PASS`) displays board size & `≤100×100mm` free-proto hint, SMT side/BOM/DNP breakdown, missing LCSC Part # count, min drill / annular ring metrics, run-to-run closed-loop diff banner, 7-check status pill bar (including `net_open`/`net_short` connectivity), and one-click launch of the bilingual (ZH/EN) interactive 2L/4L copper overlay (`report.html` with `Inner1`/`Inner2` views and live ENIG theme sync).
- **One-Click Live PCB Verify & `.evar` Variant Checks**: Fast-probes `127.0.0.1:49635` before exporting, auto-opens the onboarding guide if the companion isn't started, warns on extension/bridge version skew, and offers one-click sanitized diagnostic copy for [GitHub Issues](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/issues).
- **ENIG-1K Genesis Badge & Theme (`v0.3.1`)**: Optional matte-black + 24K ENIG gold genesis badge & synced theme for the first 1,000 GitHub stargazers (PNG plaque export included).
- **Marketplace & Releases**: [EDA Extension Marketplace](https://jlc-ext.com/item/luciferc/fab-verify-inspector) | [GitHub Releases](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases).
