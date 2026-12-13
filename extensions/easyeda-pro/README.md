# jlc-fab-verify 制造验证助手（嘉立创 EDA 专业版扩展）

> **以工程设计意图为绝对真值的全链路只读“出厂签收质检员”**：一键比对当前 PCB 或外部导出的 **Gerber + Excellon 钻孔 + BOM + 坐标文件（CPL）** 与原工程设计意图之间的制造等价性偏差，在画布上精准高亮缺陷区域、展示真实铜皮光栅证据放大图，并支持与 AI Agent（MCP）双向实时联动定位。

## 与内置 DRC 的定位差异

- **嘉立创 EDA 内置 DRC**：主要检查**板内物理几何规则**（线宽、线距、过孔/焊盘间距、安全边距等）。
- **`jlc-fab-verify` 制造验证助手**：检查**“设计真值 → 生产输出链路”是否严格等价**——例如：
  - 阻焊开窗错位或漏删阻焊（Solder Mask）导致桥连/焊接不良
  - 钢网开窗（Paste/Stencil）缺失或偏位
  - PTH / NPTH 钻孔孔径、数量与槽孔长轴方向偏差
  - 贴片坐标（CPL）位置偏移或 90°/180° 封装旋转角误差
  - BOM 与贴片坐标错配、指定 `.evar` 装配变体（DNP）器件漏出
  - **2L / 4L 真实铜皮光栅连通域校验**：检出负片/内电层漏铺铜导致的物理开路（`net_open`）及桥接短路（`net_short`）

## 三大核心工作模式

1. **一键实检当前 PCB（`一键导出并校验当前 PCB`）**
   - 直接读取当前打开的 PCB 文档源码、封装定义与实时导出数据（Gerber / BOM / 坐标文件），发送至本机回环伴侣服务 `jlc-verify-bridge`（`127.0.0.1:49635`）即时出图并高亮定位，每条结果均提供白话中文说明（是什么、对制板的影响、怎么改）。若面板提示 **「PASS（部分检查已跳过）」**，说明当前客户端接口未吐出元件封装焊盘数据，可在「设计真值路径」选择本地 `.eprj3` 工程文件夹以执行完整全项校验。
2. **外部生产包与 `.evar` 变体审验（`打开制造验证面板... -> 外部生产包`）**
   - 选择本地 `.eprj3` 工程目录（自动发现全部 `.evar` 装配变体）与外发打样/贴片 `.zip` 生产包，核对变体 DNP 剔除、全套制造文件一致性与坐标系对准精度。
3. **离线 JSON 报告 & AI MCP 双向联动（`导入校验报告 JSON...` / `开启 / 关闭 AI 实时联动`）**
   - **纯离线模式**：无需启动任何本地服务，直接加载 `verify_findings.json` 或 `agent_report.json` 并在 PCB 画布高亮定位。
   - **AI 实时联动**：点击面板右上角「连接 AI 联动」或顶部菜单「开启 / 关闭 AI 实时联动 (:49635)」，即可让外部 AI Agent（通过 `jlc-verify-mcp`）直接驱动当前画布自动缩放与标红定位。

## 安装、权限配置与伴侣服务启动

1. **安装扩展**：在嘉立创 EDA 专业版顶部菜单进入 **高级 → 扩展管理器 → 导入**，选择 `jlc-fab-verify-inspector.eext`。
2. **开启必需权限（重要）**：在 **已安装** 列表点击本扩展下方的 **配置**，务必勾选：
   - ✅ **显示在顶部菜单**
   - ✅ **允许外部交互** *（用于连接本机 `127.0.0.1:49635` 本地伴侣引擎及系统目录选择器；仅离线导入 JSON 报告时可不勾选）*
3. **启动本地伴侣服务**（使用“一键实检 / 外部生产包 / AI 联动”前启动）：
   - **Windows 免 Python 单文件版**：从 GitHub Releases 下载并双击运行 `jlc-verify-bridge.exe`，保持控制台窗口运行（可访问 `http://127.0.0.1:49635/` 查看实时状态页）。
   - **Python CLI 模式**：在终端运行 `jlc-verify-bridge serve --port 49635`。
4. **开始校验**：打开任意 PCB 文档，点击顶部菜单 **jlc-fab-verify → 一键导出并校验当前 PCB**，即可自动完成导出、校验与弹窗展示结果。

## 严格只读与 100% 本地回环隐私承诺

- **零写入 / 零修改**：仅调用只读文档读取、制造文件导出、图元高亮选中、指示标记绘制与视口缩放 API，**绝不创建、修改或删除任何原理图或 PCB 图元**。
- **100% 本地运算**：所有 `.eprj3` / Gerber / BOM / CPL 解析与光栅连通域校验均在您自己的电脑上完成，HTTP 通信严格限制在回环地址 `127.0.0.1:49635`，**绝不向任何外部服务器上传递您的工程源码或生产文件**。

---

## English Overview

`jlc-fab-verify` is a strictly read-only EasyEDA Pro (`>= V2.2.0` / `V4.1.70+`) fabrication equivalence inspector:
- **One-Click Live PCB Verify**: Exports read-only Gerber, BOM, and CPL from the active PCB and verifies them against the design intent via loopback `jlc-verify-bridge` (`127.0.0.1:49635`).
- **External Package & `.evar` Variant Verify**: Validates `.eprj3` + `.evar` DNP variants against external fabrication `.zip` archives.
- **Offline JSON & AI MCP Live Sync**: Inspects `verify_findings.json` / `agent_report.json` offline or links with `jlc-verify-mcp` so AI agents can highlight and zoom findings directly on the active PCB canvas.
- **Local Companion Setup**: Check **显示在顶部菜单 (Show in Top Menu)** and **允许外部交互 (Allow External Interaction)** in Extension Configure, then run `jlc-verify-bridge.exe` (or `jlc-verify-bridge serve --port 49635`).
