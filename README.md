# jlc-fab-verify (`FabVerify`) — 给嘉立创 EDA 装上 AI 遥控器 + 打样前最后一道防翻车门禁

[![Fab Verify CI](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/actions/workflows/fab-verify.yml/badge.svg)](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/actions/workflows/fab-verify.yml)
![Version](https://img.shields.io/badge/version-v0.7.2-0ea5e9)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![EasyEDA Pro](https://img.shields.io/badge/EasyEDA%20Pro-.eprj3%201--16%2BL-orange)
[![JLCEDA Marketplace](https://img.shields.io/badge/%E5%98%89%E7%AB%8B%E5%88%9BEDA%E6%89%A9%E5%B1%95%E5%B9%BF%E5%9C%BA-FabVerify%20%E5%B7%B2%E4%B8%8A%E6%9E%B6-00b894)](https://jlc-ext.com/item/luciferc/fab-verify-inspector)
![Track](https://img.shields.io/badge/%E5%98%89%E7%AB%8B%E5%88%9BEDA%20AI%E7%94%9F%E6%80%81%E7%83%AD%E8%BA%AB%E8%B5%9B-%E5%B7%A5%E5%85%B7%E7%94%9F%E6%80%81%E8%B5%9B%E9%81%93-red)

> 参赛话题：**#嘉立创EDA AI生态热身赛** ｜ 参赛赛道：工具生态赛道 ｜ 开源协议：MIT License
>
> **[🌐 在线交互展台（免安装直接玩）](https://xuxiaojiu0701-collab.github.io/jlc-fab-verify/)** ｜ **[🎬 实机演示视频](https://v.douyin.com/kDv4iKpdVT0/)** ｜ **[🧩 嘉立创扩展广场一键装](https://jlc-ext.com/item/luciferc/fab-verify-inspector)** ｜ **[📦 下载免 Python 本地引擎](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest)** ｜ **[🏆 评委 3 分钟验收指南](docs/JUDGES_GUIDE.md)** ｜ **[✅ 大赛目标验收表](docs/JUDGES_GUIDE.md#4-大赛目标验收表)** ｜ **[📊 量化评测报告](docs/EVALUATION_REPORT.md)**

### 🔥 3 秒看懂 6 大王牌亮点（与嘉立创 DRC 零冲突 · 100% 本地只读）

| 核心亮点 | 一句话价值 |
| :--- | :--- |
| **🛡️ 与嘉立创 DRC 零冲突 · 专拦 DRC 查不到的 7 大交付硬伤** | 严格**双栏分治**：主栏只拦 **漏层/空层、1–16+L 铜皮光栅断短路（附万用表最佳测点）、PTH/NPTH & `G85` 槽孔错配、阻焊/钢网漏开窗、DNP 变体漏网、CPL 旋偏/翻面、同一立创 C 码填错规格**；焊环/孔边距等与 DRC 重叠的经验项统一收拢至可折叠「参考提示」，**只要 DRC 过了绝不打架** |
| **🤖 一行 URL 让任意 AI 直接遥控嘉立创 EDA（免 Python）** | 双击伴侣自带 `http://127.0.0.1:49635/mcp`（**Streamable HTTP · 9 工具**），插件**静默自动连接**；对 Cursor / Antigravity / Claude Code / Codex 说人话即可**遥控导出体检、画布标红缩放任意器件/网络、一键弹出 iBOM** |
| **🔍 1-bit 像素级铜皮版本 Diff & 结构化 ECO** | `jlc-verify diff` / AI 工具 `diff_fab_revisions` **智能锚点对齐**（单边扩板零误报），逐层生成红（删铜）/ 绿（增铜）/ 灰（未变）差异图（支持 **50%–2000% 滚轮缩放拖拽**）+ BOM/CPL/PTH/NPTH/`G85` 槽孔 ECO 变更单 |
| **♻️ 6 行 YAML 接入 GitHub Actions PR 自动审板** | 内置 Node 24 可复用 **`action.yml`**（全量 `env:` 防注入 + 前置只读隔离校验），每次 PR 自动评论核验结论与可选像素级铜皮 Diff，团队级硬件 CI/CD 开箱即用 |
| **💰 常驻「嘉立创免费打样 & 省钱体检」** | **绿/黄/灰透明核查条**：一眼区分本地已核验项（`1–6L 10×10~100×100mm` 参考尺寸、过孔孔径、`<0.50mm` 细间距 BGA）与**待结算页人工确认灰项**（1.6mm/绿油/单片/沉金面积≤20%/领券档位），并揪出**同值多料号换料费**（区分无空格耐压/精度）与丝印压焊盘/Mark 点零误报提示 |
| **🔧 标杆级「手焊助手 (iBOM)」** | 面板直达 **`手焊助手 (iBOM)`**：**立创料袋扫码 / `Cxxxx` 秒搜全板高亮**、**`getScreenCTM` 精确画布反查**、**SMT `Pin-1` 极性箭头叠层**、**`1:1` 真实焊盘/孔打印核对（带 `50mm` 标尺与底面镜像）**及中英文切换 |

<p align="center">
  <a href="https://xuxiaojiu0701-collab.github.io/jlc-fab-verify/">
    <img src="docs/assets/hero_demo.webp" width="900" alt="FabVerify 实机演示精华：4L 100×100mm PASS -> /mcp 伴侣拦截铜皮断路 + 万用表测点 -> 1-bit 微米级放大 -> 179 颗 iBOM 手焊助手">
  </a>
  <br>
  <sub>实机录屏截帧精华：4L 100×100mm 体检 PASS → 伴侣 <code>/mcp</code> 拦截铜皮物理断路 + 万用表测点 → 1-bit 无抗锯齿光栅放大 → 179 颗交互式手焊助手 (iBOM)（<a href="https://xuxiaojiu0701-collab.github.io/jlc-fab-verify/">点此进入在线交互展台缩放体验</a> · <a href="https://v.douyin.com/kDv4iKpdVT0/">观看演示视频</a>）</sub>
</p>

| 4L 100×100mm 实检 PASS & 免费打样体检 | `/mcp` 伴侣 + 拦截铜皮断路（附表笔测点） | 179 颗交互式手焊助手 (iBOM) |
| :---: | :---: | :---: |
| ![FabVerify 实机 PASS 体检单](extensions/easyeda-pro/images/demo-live-pass.png) | ![FabVerify 伴侣与铜皮断路检出](extensions/easyeda-pro/images/demo-variant-fail.png) | ![FabVerify 179 颗交互式 iBOM 手焊助手](docs/assets/demo_ibom_workbench.png) |

---

## 🤖 杀手级特色：30 秒让你的 AI 直接遥控嘉立创 EDA（免 Python · 一行 URL）

无需 `git clone`、无需配置 Python 或 `PYTHONPATH`！双击 `jlc-verify-bridge.exe` 后，内置的 **MCP Streamable HTTP** 服务已在 `http://127.0.0.1:49635/mcp` 就绪，嘉立创 EDA 插件启动后**自动静默连接**。

1. **装扩展 & 开伴侣**：在 [嘉立创扩展广场](https://jlc-ext.com/item/luciferc/fab-verify-inspector) 安装 **FabVerify 制造验证助手**（配置中勾选 ✅ **显示在顶部菜单** + ✅ **允许外部交互**），下载并双击 [jlc-verify-bridge.exe](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest)（自动常驻右下角托盘）。
2. **一行 URL 接入任意 AI 客户端**（也可在小窗或插件面板点 **「🤖 复制 AI 接入配置」**）：

```json
{
  "mcpServers": {
    "jlc-fab-verify": {
      "url": "http://127.0.0.1:49635/mcp"
    }
  }
}
```

3. **直接对 AI 说人话**（全程只读，绝不改坏原工程）：
   - `帮我检查当前嘉立创 EDA 打开的这块 PCB，看看有没有打板/贴片翻车风险或能省钱的地方` → AI 自动调用 `verify_open_pcb_in_easyeda` 遥控插件导出 Gerber/BOM/CPL 并返回《出厂签收体检单》与省钱建议。
   - `把有问题的 U1、R3 或 GND 网络直接在嘉立创 EDA 画布高亮缩放给我看` → AI 自动调用 `control_easyeda_view(action="highlight")` 瞬间在 PCB 画布拉红框并居中聚焦。
   - `打开手焊助手（iBOM）界面，方便我照着板子手焊` → AI 自动调用 `control_easyeda_view(action="open_report", view="ibom")` 直接弹出可打勾记进度的离线手焊图。
   - `对比旧版 rev1.zip 和新版 rev2.zip，告诉我到底改了哪些铜皮、BOM、CPL 和槽孔` → AI 自动调用 `diff_fab_revisions` 输出红/绿/灰像素级差异图与结构化 ECO 报告。

> **9 个精炼正交只读 MCP 工具**：`verify_open_pcb_in_easyeda`、`control_easyeda_view`、`verify_fab_package`、`diff_fab_revisions`（**1-bit 像素级铜皮 Diff + 结构化 ECO**）、`inspect_project_variants`、`explain_finding`、`compare_verification_runs`（含防作弊 `BASELINE_DRIFT` 基线漂移拦截）、`locate_finding_in_easyeda`、`get_verification_capabilities`。

---

## ⚡ 30 秒快速上手（硬件工程师免 Python 版）

> **工作原理（100% 本地离线）**：由 **「嘉立创 EDA 扩展（界面与导出）」+「本地校验引擎 `jlc-verify-bridge.exe`（本地铜皮光栅算力 + 内置 `/mcp`）」** 组成。所有图纸与生产包只在您本机计算，**绝不上传任何云端服务器**。

1. **安装扩展并勾全 2 项权限**：前往 [嘉立创 EDA 扩展广场](https://jlc-ext.com/item/luciferc/fab-verify-inspector) 安装 **FabVerify 制造验证助手** → 打开 **高级 → 扩展管理器 → 已安装 → 配置** → 勾选 ✅ **显示在顶部菜单** + ✅ **允许外部交互**。
2. **下载并双击 `jlc-verify-bridge.exe`**（或使用面板内 **⚡ 免 `.exe` 极速体检**）：前往 [GitHub Releases 最新版本](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest) 下载单文件 **`jlc-verify-bridge.exe`**。双击弹出深色状态小窗，关闭窗口后**自动常驻 Windows 右下角托盘（盾牌图标）**，支持在状态页一键开启 **「开机静默常驻托盘」**；遇 Windows 保留端口冲突自动避让 `49635 → 39635 / 29635 / 19635 / 49636 / 49637`。
   - *SmartScreen 说明*：因开源免费软件未购买商业 EV 代码签名证书，首次双击若 Windows Defender SmartScreen 弹窗，点 **「更多信息 → 仍要运行」** 即可，也可使用同页 `SHA256SUMS.txt` 核验哈希。
3. **一键体检出单**：打开任意 PCB → 顶部菜单 **FabVerify → 一键导出并校验当前 PCB** → 查看《出厂签收体检单》、打样省钱排雷、白话中文修复指引、多层交互铜皮叠图与手焊助手（`report.html`）。

| 常见问题 | 10 秒解决 |
| :--- | :--- |
| **点击「一键导出并校验」提示未连引擎或 `HTTP 500`** | 确认已双击运行 **`jlc-verify-bridge.exe`**（托盘有盾牌图标），且扩展已勾选 **「允许外部交互」**；没开 `.exe` 时也可直接点面板 **「⚡ 免 .exe 极速体检」** 秒查位号/料号/省钱项。 |
| **怎么确认 `.exe` 或 MCP 环境正常？** | 托盘右键可打开状态小窗（实时显示 MCP 地址）；开发者终端执行 `jlc-verify doctor` 一键只读自检环境与端口。 |
| **仅查看别人导出的 JSON 报告需要 `.exe` 吗？** | **不需要**。顶部菜单点击 **「导入校验报告 JSON...」** 即可纯离线画布高亮定位。 |

<details>
<summary><b>💬 不想自己看文档？复制一段话发给你的 AI（Claude Code / Cursor / Codex / 豆包 / DeepSeek）</b></summary>

- **免 Python 一行 URL 遥控模式（最推荐）**：

```text
请阅读 https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/blob/main/AGENTS.md，帮我配置免 Python 的 jlc-fab-verify MCP（url: http://127.0.0.1:49635/mcp），并带我安装嘉立创 EDA 扩展「FabVerify 制造验证助手」+ 下载运行 jlc-verify-bridge.exe（提醒勾选「显示在顶部菜单」与「允许外部交互」）。连好后调用 control_easyeda_view(action="status") 确认联通。
```

- **开发者源码 / CLI / Stdio MCP 模式**：

```text
请先阅读 https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/blob/main/AGENTS.md 和 skills/jlc-fab-verify/SKILL.md，以只读方式克隆安装 jlc-fab-verify（pip install -e .），运行 jlc-verify doctor 自检，并用 examples/board_b_4layer 跑一次冒烟验证确认返回 PASS（退出码 0）。严禁修改我的源工程与生产包目录。
```

</details>

---

## 为什么不是重复造 DRC / DFM？

`jlc-fab-verify` 专注填补 **「软件内 DRC 之后、工厂下单之前」** 的跨源交付验真空白，而且坚持**只做实用零误报功能，不花里胡哨**：

| 常见打板 / SMT 翻车场景 | EasyEDA DRC | 嘉立创 DFM | `jlc-fab-verify` |
| :--- | :---: | :---: | :---: |
| **混包 / 漏层 / 缩放**：漏勾内电层、阻焊/钢网空层、改板忘重导或误开缩放 | 查不到 | 部分放行 | **100% 拦截** |
| **铜皮物理断短路（1–16+L 正/负片）**：忘重建铺铜、内层 Anti-pad / 热焊盘断开 + **万用表最佳表笔测点推荐** | 查不到导出态 | 无网表 | **1-bit 光栅反推** |
| **BOM / 变体 / 料号排雷**：`.evar` DNP 漏贴、**同一立创 C 码填错不同值/封装**、Quantity 错配 | 查不到 | 查不到 | **三向对账拦截** |
| **CPL 旋偏 / 偏移 / 正反面误翻** & **`G85` 槽孔 / 叠孔 / 孔距板边 `<0.25mm`** | 查不到 | 按文件照做 | **逐项对齐拦截** |
| **打样省钱排雷 & 交互手焊助手 (iBOM)**：同值多料号换料费、免费券卡线、双面少量贴片、盘中孔 / 丝印压焊盘 / SMT Mark 点零误报提示 | 无 | 下单才发现 | **离线即时提醒 + 手焊打勾** |
| **改版回归对比（像素级铜皮 Diff + ECO）& GitHub Actions PR 自动审板** | 需人工比对 | 无 | **`jlc-verify diff` + `action.yml`** |
| **AI 防作弊复验门禁**：防止 AI 删器件、切变体或删 BOM 文件“假装修好” | 无 | 无 | **`BASELINE_DRIFT` 阻断** |

---

## 实测视觉证据与核心指标

| 干净基线叠图（`exit=0`, `0` 误报） | 核心指标汇总（实测可一键复现） |
| :---: | :--- |
| ![Board-B Clean Overlay](docs/assets/board_b_clean_overlay.png) | • **4L Board-B（294 器件 / 380 过孔 / 4 `G85` 槽孔）**：干净包 `exit=0`、`0` 误报，配准残差 `0.000008 mm`<br>• **Schema 契约与全量单测**：`8/8` Schema v1.0 契约 PASS + **`170+` 单元测试全绿 PASS**<br>• **G6 多板缺陷注入套件（Board-A/B/C 共 37 项注入 + 3 门禁）**：召回率 **`100.00%`**、`FP = 0`<br>• **1–16+L 正/负片内电层**：`20 um/px` 粗扫 + `5 um/px` 瓦片精扫，`OpenCV` + `Pillow` 双后端一致，峰值内存 **`~210 MB`**（远低于 500 MB 门禁）<br>• **明确诚实展示状态**：缺少生产文件或极速离线模式明确标记灰色 **`未测`**，绝不把未检查项伪装成绿灯通过<br>• **3-Vendor MCP Schema & 隐私守卫**：自动化校验 OpenAI / Anthropic / Gemini 兼容、**6 个 UI 文件全量零 `innerHTML`**、零本地路径泄露 |

---

## 开发者快速开始（CLI / Doctor / MCP / CI）

```bash
# 1. 安装（支持 Python 3.10+；无 cv2/pygerber 时自动启用纯 Python + Pillow 回退引擎）
pip install -e .

# 2. 一键只读自检（检查 Python、光栅后端、49635 等候选端口状态，并输出可复制 MCP JSON）
jlc-verify doctor

# 3. 核验真实 4 层参考板并生成交互式 report.html（含多层铜皮叠图 + 手焊助手 iBOM + 省钱提示）
jlc-verify --project ./examples/board_b_4layer/project \
           --package ./examples/board_b_4layer/fab_clean.zip \
           --out ./tmp_out/board_b \
           --variant default

# 4. 两版生产包 1-bit 像素级铜皮 Diff（叠加 / 卷帘 / 闪烁三模式 + 留痕豁免 + 结构化 ECO）
jlc-verify diff \
  --before ./examples/board_b_4layer/fab_clean.zip \
  --after ./examples/board_c_variant/fab_default_clean.zip \
  --out ./tmp_out/fab_diff

# 5. 独立验真签核证据包 SHA-256 防篡改完整性，或监听导出目录自动复验
jlc-verify verify-pack ./tmp_out/board_b
jlc-verify watch --project ./examples/board_b_4layer/project --watch-dir ./exports --out ./tmp_out/watch_runs

# 6. 启动本地伴侣（同时提供桌面小窗、/report.html 与免 Python Streamable HTTP POST /mcp）
jlc-verify-bridge serve --port 49635
```

### ♻️ 几行 YAML 接入任意硬件仓库 GitHub Actions PR 自动审板（`action.yml`）

```yaml
permissions:
  contents: read
  pull-requests: write   # 启用自动 PR 评论时必需

steps:
  - uses: actions/checkout@v7
  - uses: xuxiaojiu0701-collab/jlc-fab-verify@v0.7.2
    with:
      project: ./hardware/project
      package: ./hardware/fab.zip
      before-package: ./hardware/prev_fab.zip  # 可选：自动生成像素级铜皮 Diff + ECO 评论
```

<details>
<summary><b>📐 展开查看：系统架构图、目标验收表（G1–G6 / S1–S2）与多板基准实测矩阵</b></summary>

```mermaid
flowchart LR
    PROJ[".eprj3 / .epcb2 / .evar 设计真值"] --> ENG["确定性配准与七维核验引擎"]
    FAB["制造压缩包 (Gerber + Excellon + BOM + CPL)"] --> ENG
    ENG --> CLI["CLI / Doctor / 无头 CI 门禁 (Exit 0/1/2/3/4)"]
    ENG --> HTML["单文件交互式 report.html + 手焊助手 iBOM"]
    ENG --> EDA["EasyEDA Pro .eext v0.7.2（静默自连 + iBOM 直达 + 极速体检）"]
    ENG --> MCP["AI 遥控闭环 (POST /mcp Streamable HTTP + Stdio 9 工具 + SKILL.md)"]
```

### 必达与拓展验收表（G1–G6 & S1–S2）

| 编号 | 目标模块 | 实测状态 |
| :---: | :--- | :---: |
| **G1** | `.eprj3` 纯只读真值抽取与安全边界（SHA-256 不变、Zip Slip/路径冲突拦截） | ✅ 已验收 |
| **G2** | 全方言解析（`G04`/X2/Protel/`G85`/横幅 `.xlsx`/UTF-16 CPL）与反作弊刚体配准 | ✅ 已验收 |
| **G3** | 七大确定性跨源核验（含同立创料号冲突、空层拦截、叠孔/孔边距、`.evar` 变体） | ✅ 已验收 |
| **G4** | 1–16+L 1-bit 无抗锯齿光栅连通域（正/负片、万用表最佳表笔测点、内存 `< 500 MB`） | ✅ 已验收 |
| **G5** | 单文件交互式 `report.html`（多层内电层 + 手焊 iBOM + 省钱排雷）与 GitHub Actions CI | ✅ 已验收 |
| **G6** | Board-A / Board-B / Board-C 多板 + 8 类 37 项缺陷注入 `100%` 召回、`FP = 0` | ✅ 已验收 |
| **S1** | 多层正/负片内电层 Anti-pad / 热焊盘 / 分割平面与 `5 um/px` 瓦片 ROI 精扫 | ✅ 已验收 |
| **S2** | 免 Python `POST /mcp` 遥控 `.eext` 插件 + `compare_verification_runs` 防作弊 `BASELINE_DRIFT` | ✅ 已验收 |

### 真实工程与压力测试矩阵

| 工程矩阵 | 特征 | 实测结论 |
| :--- | :--- | :--- |
| **Board-A（`board_a_2layer`）** | 2L / 12 SMT / 1 PTH | 捕获原板天然 2 处 `net_open`（`GND`/`VCC` 附万用表测点）；6/6 注入 `100%` 召回 |
| **Board-B（`board_b_4layer`）** | 4L / 294 器件 / 380 过孔 / 4 `G85` 槽孔 | 干净包 `exit=0`、`0` 误报；27 注入 + 3 结构门禁全通过 |
| **Board-C（`board_c_variant`）** | 4L / 原生 `.evar` `lite` 变体（禁装 `C1,R1,R2`） | `lite` 拦截漏网 `C1/R1/R2`；干净 `lite` 导出 `exit=0` 通过 |
| **双面混装 / 4L 负片 / `140×90mm` 高密 QFN** | 背面镜像旋转、`%IPNEG*`、0.4mm QFN + 120 过孔 | 干净包 `exit=0`、OpenCV/Pillow 一致、峰值内存 `~283 MB` |

</details>

<details>
<summary><b>🧪 展开查看：一键复现命令、打包脚本与完整验收用例（AC-01 ~ AC-06）</b></summary>

```bash
# 先执行 pip install -e . 后，以下命令跨 Linux / macOS / Windows PowerShell 通用
# （若未 pip install -e .，Windows PowerShell 先执行 $env:PYTHONPATH="src"，bash 前置 PYTHONPATH=src）
python validate_contracts.py
python -m unittest discover -s tests -v
python tests/mutation_suite.py --board all --out ./tmp_out/mutation_all
python scripts/run_demo_showcase.py --out ./demo_showcase

# 离线多模型生态兼容性评测（支持 17 项厂商/模型模板）
python benchmarks/multi_model_eval.py --mode mock --eval-protocol mcp-closed-loop --out ./tmp_out/eval_mcp

# 构建 .eext 扩展包 & 免 Python 单文件 .exe + 7/7 步隔离冒烟验证（含 9 工具 POST /mcp）
python scripts/build_eext.py
python scripts/build_bridge_exe.py --smoke-test
```

| 用例 | 场景 | 一键复现命令（`pip install -e .` 后） | 预期结果 |
| :---: | :--- | :--- | :--- |
| **AC-01** | 4L Board-B 干净基线 | `jlc-verify --project examples/board_b_4layer/project --package examples/board_b_4layer/fab_clean.zip --out ./tmp_out/ac01` | 退出码 `0`，`0` 偏差 |
| **AC-02** | 2L Board-A 天然断路 | `jlc-verify --project examples/board_a_2layer/project --package examples/board_a_2layer/fab_clean.zip --out ./tmp_out/ac02` | 退出码 `1`，捕获 `GND`/`VCC` 断路与万用表测点 |
| **AC-03** | `.evar` `lite` 变体漏网 | `jlc-verify --project examples/board_c_variant/project --package examples/board_c_variant/fab_default_clean.zip --variant lite --out ./tmp_out/ac03` | 退出码 `1`，拦截 `C1, R1, R2` |
| **AC-04** | 5 场景演示总控台 | `python scripts/run_demo_showcase.py --out ./demo_showcase` | 退出码 `0`，源输入 SHA-256 100% 不变 |
| **AC-05** | 只读环境自检与 MCP | `jlc-verify doctor --json` | 退出码 `0`，输出端口/后端与 MCP JSON |
| **AC-06** | 安全隔离防线拦截 | `jlc-verify --project examples/board_b_4layer/project --package examples/board_b_4layer/fab_clean.zip --out examples/board_b_4layer/project/forbidden_out` | 退出码 `2`，拒绝写入源目录 |

</details>

---

## 退出码、隐私安全边界与明确局限

- **退出码**：`0` 通过 · `1` 检出阻断缺陷 · `2` 参数/路径隔离/恶意压缩包错误 · `3` CLI 不可用 · `4` 解析失败或反作弊配准阻断。
- **隐私与只读承诺**：100% 只读零修改；HTTP 与 `/mcp` 严格锁定本机回环 `127.0.0.1`/`localhost` 并启用 Origin 校验防 CSRF；绝不上传工程或生产包（唯一可选外网调用是用户自愿点击「铸造沉金铭牌」时只读查询一次 GitHub 公开 Star API）。
- **明确适用范围**：支持 **1–16+ 层常规刚性单板（通孔 PTH/NPTH、`G85` 槽孔、正/负片内电层、`.evar` 变体）**；**暂不支持** ODB++ / IPC-2581、盲埋孔、刚挠结合板与拼板（`.epan2`）。

---

## 演示视频、文档索引与反馈

- **公开演示视频（抖音）**：https://v.douyin.com/kDv4iKpdVT0/
- **文档导航**：[评委 3 分钟验收指南](docs/JUDGES_GUIDE.md) · [完整量化评测报告](docs/EVALUATION_REPORT.md) · [MCP 与 AI 遥控接入指南](docs/MCP_AND_SKILL_GUIDE.md) · [交互报告与客户端桥接](docs/INTERACTIVE_REPORT_AND_EDA_BRIDGE.md) · [AI Agent 规范 AGENTS.md](AGENTS.md) · [Agent Skill](skills/jlc-fab-verify/SKILL.md)
- **问题反馈 / 误报提交**：[GitHub Issues](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/issues)（支持结构化误报模板；点击插件面板「复制诊断」可一键复制脱敏信息）。
