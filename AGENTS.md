# AGENTS.md — AI 智能体安装、接入与使用指南（`jlc-fab-verify` / FabVerify）

> 本文件专为 AI 编程助手 / Agent（Claude Code、Codex CLI、Cursor、Antigravity、Gemini CLI、DeepSeek Harness 等）及对话式 AI（豆包、DeepSeek、ChatGPT、Kimi 等）编写。当用户让你阅读本仓库并协助安装、配置、核验 PCB 生产包或排查报错时，请严格遵循以下指令。

## 1. 项目定位与当前版本

- **项目名称**：`jlc-fab-verify`（嘉立创 EDA 专业版扩展名：**FabVerify 制造验证助手**，`v0.7.2`）
- **核心作用**：以 `.eprj3` 源工程（`.epcb2` / `.esch2` / `.evar`）为设计意图真值，对导出的制造包（Gerber RS-274X + Excellon 钻孔 + 阻焊/钢网 + BOM `.xlsx`/`.csv` + UTF-16 CPL）做**纯只读、零 GUI 依赖、100% 确定性**跨源一致性核验，在打板与 SMT 下单前拦截漏层、混包、漏开窗、DNP 漏网、旋偏、`G85` 槽孔错配与铜皮物理断短路。
- **官方入口**：
  - 在线交互展台（免安装直接体验）：https://xuxiaojiu0701-collab.github.io/jlc-fab-verify/
  - 扩展广场：https://jlc-ext.com/item/luciferc/fab-verify-inspector
  - Releases 下载页：https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest
  - 问题反馈：https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/issues
  - 详细规范：[SKILL.md](skills/jlc-fab-verify/SKILL.md) · [MCP_AND_SKILL_GUIDE.md](docs/MCP_AND_SKILL_GUIDE.md) · [INTERACTIVE_REPORT_AND_EDA_BRIDGE.md](docs/INTERACTIVE_REPORT_AND_EDA_BRIDGE.md)

## 2. 安全红线（必须遵守）

1. **纯只读校验**：严禁修改、解压覆盖或向 `.eprj3` 源工程目录及生产包目录/压缩包内部写入任何文件。报告输出（`--out`）必须指向独立的隔离目录（MCP 调用可省略 `out_dir`，自动使用系统临时目录）。
2. **禁止拉起 EDA GUI**：自动化核验与测试期间严禁启动 `lceda-pro.exe` 图形界面。
3. **本机回环隐私边界**：HTTP 联动仅限 `127.0.0.1` / `localhost`（默认 `49635`，遇端口冲突自动切换 `39635 / 29635 / 19635 / 49636 / 49637`）。**绝不上传任何工程文件、源码或生产包到外部服务器**（唯一可选外网调用是用户主动点击「铸造沉金铭牌」时只读查询一次 `api.github.com` 公开 Star 列表）。
4. **控制上下文开销**：诊断循环中默认使用 MCP `verify_fab_package(..., overlay_format="none")` 或 CLI `--report-format agent --overlay-format none --stdout`，禁止把原始 Gerber / BOM 全文塞进模型上下文。
5. **不擅自发布或提交**：未获用户明确确认前，不要执行 `git commit`、`git push` 或修改用户的生产文件。

---

## 3. 先判断用户需要哪条安装路径

### 路径 A：免 Python 桌面模式 + 一行 URL 接入 AI 遥控（最推荐！）

无需装 Python、无需 `git clone`！既适合普通硬件工程师点界面，也适合直接用 Cursor / Antigravity / Claude Code / Codex / Cherry Studio 遥控嘉立创 EDA：

1. **安装扩展并勾全 2 项权限**：前往 [嘉立创 EDA 扩展广场](https://jlc-ext.com/item/luciferc/fab-verify-inspector) 安装 **FabVerify 制造验证助手** → 打开 **高级 → 扩展管理器 → 已安装 → 配置** → 同时勾选：
   - **显示在顶部菜单**
   - **允许外部交互**（不勾将无法连接本地引擎）
2. **下载并双击运行 `jlc-verify-bridge.exe`**：前往 [GitHub Releases 最新版](https://github.com/xuxiaojiu0701-collab/jlc-fab-verify/releases/latest) 下载单文件 **`jlc-verify-bridge.exe`**（或同页的 `jlc-fab-verify-windows-release.zip`）。每次校验前双击打开——弹出深色状态小窗后，即使关闭小窗也会**自动常驻 Windows 右下角系统托盘（盾牌图标）**，且扩展启动后**自动静默连接**；可在状态页或托盘右键开启「开机静默自启（常驻托盘）」。
   - *SmartScreen 说明*：首次双击若 Windows Defender SmartScreen 提示，点「更多信息 → 仍要运行」即可，可用同页 `SHA256SUMS.txt` 校验哈希。
3. **两种使用方式任选**：
   - **手动一键体检**：在嘉立创 EDA 打开 PCB → 顶部菜单 **FabVerify → 一键导出并校验当前 PCB**（未开 `.exe` 时也可点「⚡ 免 .exe 极速体检」）。
   - **免 Python AI 遥控（Streamable HTTP）**：在小窗点击 **「🤖 复制 AI 接入配置」**，将下面 5 行粘贴到 AI 客户端即可让 AI 直接调用 `verify_open_pcb_in_easyeda` 与 `control_easyeda_view` 遥控当前插件：

```json
{
  "mcpServers": {
    "jlc-fab-verify": {
      "url": "http://127.0.0.1:49635/mcp"
    }
  }
}
```

> 仅离线查看别人导出的 `verify_findings.json` / `agent_report.json` 时**不需要 `.exe`**，直接点击菜单「导入校验报告 JSON...」即可高亮定位。

### 路径 B：AI Agent / CLI / MCP 模式（适合开发者与自动化闭环）

先检查环境：`python --version`（需 **Python 3.10+**）和 `git --version`。

```bash
git clone https://github.com/xuxiaojiu0701-collab/jlc-fab-verify.git
cd jlc-fab-verify
pip install -e .
# 可选增强（安装 pygerber / gerbonara / opencv-python-headless；不装则自动使用纯 Python + Pillow 回退引擎）：
# pip install -e ".[fab]"
```

安装完成后确认 3 个入口可用：`jlc-verify`（含 `jlc-verify doctor` 自检）、`jlc-verify-mcp`、`jlc-verify-bridge`。

#### 挂载 MCP Server（`jlc-verify-mcp`）

请按用户当前使用的 AI 客户端配置（将 `<REPO_DIR>` 替换为实际克隆路径；若已 `pip install -e .` 也可直接将 `command` 设为 `jlc-verify-mcp` 且不填 `args` / `PYTHONPATH`）：

- **Antigravity / Cursor / Claude Desktop**（`mcpServers` JSON）：

```json
{
  "mcpServers": {
    "jlc-fab-verify": {
      "command": "python",
      "args": ["-m", "jlc_fab_verify.mcp_server"],
      "env": {
        "PYTHONPATH": "<REPO_DIR>/src"
      }
    }
  }
}
```

- **Claude Code**：

```bash
claude mcp add jlc-fab-verify -e PYTHONPATH=<REPO_DIR>/src -- python -m jlc_fab_verify.mcp_server
```

- **OpenAI Codex CLI**（`~/.codex/config.toml`）：

```toml
[mcp_servers.jlc_fab_verify]
command = "python"
args = ["-m", "jlc_fab_verify.mcp_server"]

[mcp_servers.jlc_fab_verify.env]
PYTHONPATH = "<REPO_DIR>/src"
```

- **Gemini CLI**（`~/.gemini/settings.json`）：使用上方相同的 `mcpServers` JSON。

#### 安装后必做的冒烟自检

运行仓库自带 4 层参考板 `examples/board_b_4layer`，确认安装正常（不会修改源文件）：

```bash
# Windows PowerShell：先 $env:PYTHONPATH="src";（已 pip install -e . 可省略）
jlc-verify \
  --project examples/board_b_4layer/project \
  --package examples/board_b_4layer/fab_clean.zip \
  --out ./tmp_out/smoke_board_b \
  --report-format agent \
  --overlay-format none \
  --stdout
```

- **预期结果**：退出码 `0`，stdout 输出合法 JSON，`verdict` 为 `"PASS"`，`counts` 中 `fatal / error / warn` 均为 `0`。
- 如需顺手验证检出能力：
  - `examples/board_a_2layer`（`fab_clean.zip`）：预期退出码 `1`，捕获 `GND` / `VCC` 两处 `COPPER_NET_OPEN`。
  - `examples/board_c_variant`（`fab_default_clean.zip` + `--variant lite`）：预期退出码 `1`，捕获 `C1, R1, R2` 的 `DNP_VARIANT_LEAK_CPL` / `DNP_VARIANT_LEAK_BOM`。

---

## 4. MCP 工具与 5 步闭环核验流程

### 可用 MCP 能力

- **9 个精炼正交只读工具**（同时支持免 Python `POST http://127.0.0.1:49635/mcp` 与 Stdio `jlc-verify-mcp`）：
  - `diff_fab_revisions`：只读对比两版制造包，生成 1-bit 像素级红/绿/灰铜皮差异图（叠加/卷帘/闪烁三模式）、`fab_diff.md` 与 `diff_report.html` 结构化 ECO 报告，支持 `ignore_risk_codes` 审计留痕豁免（CLI：`jlc-verify diff --before v1.zip --after v2.zip --out ./out [--ignore-risk CODE] [--fail-on-risk]`；另支持 `jlc-verify verify-pack <report_dir>` 离线校验 SHA-256 签核证据包与 `jlc-verify watch` 导出目录自动复验）。
  - `verify_open_pcb_in_easyeda`：一句话遥控已连接的嘉立创 EDA `.eext` 导出当前 PCB 并执行全量 7 维核验 + 省钱排雷，返回分组根因与 `report.html` / `ibom_url`。
  - `control_easyeda_view`：纯只读视图遥控——查连接状态（`status`）、在画布高亮任意位号/网络/坐标（`highlight`）、打开面板（`open_panel`）、打开叠图或手焊助手（`open_report`, `view="ibom"`）、清除标记（`clear`）。
  - `inspect_project_variants`：读取板卡基础信息与 `.evar` 装配变体 / DNP 列表。
  - `verify_fab_package`：只读跨源核验 `.eprj3` vs 生产包目录或 `.zip`，返回分组根因与修复步骤（自动同步到本地运行的 `jlc-verify-bridge`）。
  - `explain_finding`：按 `finding_id` / `root_cause_code` 查看位置与证据裁剪图路径。
  - `compare_verification_runs`：对比修复前后两次报告，内置防作弊 `BASELINE_DRIFT` 基线漂移检测，验证 `closed_loop_status == "RESOLVED"` 且零新增回归。
  - `get_verification_capabilities`：查询当前检查项、退出码与范围边界。
  - `locate_finding_in_easyeda`：在已连接的嘉立创 EDA 中只读高亮居中定位指定 `finding_id` 缺陷。
- **1 个技能资源**：`jlc-fab-verify://skill/SKILL.md`
- **2 个提示词模板**：`verify_and_diagnose`、`closed_loop_reverify`

### 标准 5 步 SOP

1. 调 `inspect_project_variants(project_path)` 确认层数、器件数与本次打样要使用的装配变体（如 `default` 或 `lite`）。
2. 调 `verify_fab_package(project_path, package_path, variant=..., overlay_format="none")`（或 CLI `jlc-verify ... --report-format agent --overlay-format none --stdout`）。
3. 只读 `root_cause_groups[]` 向用户汇报：根因码、涉及位号/网络、`(x, y)` mm 坐标、`expected` vs `actual` 及建议修改位置（`pcb` / `schematic` / `export`）。需要人眼复核时再启用 `overlay_format="png"` 生成 `crops/*.png` 或打开 `report.html`。
4. 指导用户在嘉立创 EDA 中修改并**重新完整导出**新的生产包（如需联动定位可调 `locate_finding_in_easyeda`）。
5. 将新包核验结果输出到新目录，调用 `compare_verification_runs(before_report_dir, after_report_dir)`。仅当 `verdict == "PASS"` 且 `new_regression_count == 0` 时告知用户可以下单。

### 退出码语义

| 退出码 | 含义 |
| :---: | :--- |
| `0` | 核验通过（0 `fatal` / 0 `error`；`--strict` 下 0 `warn`） |
| `1` | 检出阻断级制造偏差 |
| `2` | 参数错误、输出路径冲突（`--out` 在输入目录内）、恶意压缩包或缺少必需文件 |
| `3` | `lceda-pro` CLI 不可用或版本低于 V4.1.70（仅 `--truth-mode cli`） |
| `4` | 源工程格式不受支持、解析失败或反作弊配准阻断（缩放 / 残差超限） |

---

## 5. 常见报错 10 秒排障表

| 现象 / 报错 | 原因与处理 |
| :--- | :--- |
| 点击「一键导出并校验」报 `HTTP 500` 或“未检测到本地引擎” | 确认已下载并双击运行 **`jlc-verify-bridge.exe`**（托盘有盾牌图标），且扩展配置里已勾选 **「允许外部交互」** |
| Windows 报 `WSAEACCES 10013` / 端口被占用 | `v0.4.0+` 自动避让切换 `49635 → 39635 / 29635 / 19635 / 49636 / 49637`，扩展与 MCP 自动发现；也可用 `jlc-verify-bridge serve --port 49636` 手动指定 |
| `jlc-verify-mcp` 找不到模块 `jlc_fab_verify` | 确认已 `pip install -e .`，或在 MCP `env` 中配置 `PYTHONPATH=<REPO_DIR>/src` |
| 实检提示缺少封装焊盘 / 部分检查跳过 | 在面板「高级选项」手动指定本地 `.eprj3` 工程目录后重跑即可获得完整真值 |
| 需要导出 `.eprj3` 工程文件夹 | 本插件为纯只读校验器，**不导出 `.eprj3` 到磁盘**；请使用嘉立创 EDA 客户端 **文件 → 另存为（本地）** |

## 6. 当前适用范围与已知局限

- **支持**：1–16+ 层常规刚性单板（通孔 PTH/NPTH、`G85` 槽孔、正/负片内电层、`.evar` 装配变体）。
- **暂不支持**：ODB++ / IPC-2581、盲埋孔、刚挠结合板、拼板（`.epan2`）。汇报结论时务必如实说明未覆盖边界。
