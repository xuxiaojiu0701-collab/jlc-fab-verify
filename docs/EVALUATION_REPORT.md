# `jlc-fab-verify` 完整量化评测报告

> 参赛话题：**#嘉立创EDA AI生态热身赛** ｜ 赛道：工具生态赛道 ｜ 测试基线：核心引擎与 `.eext` 扩展 **`v0.7.2`**（纯只读模式）

本报告汇总项目在真实开源 2 层/4 层工程、G6 多板缺陷注入套件、复杂压力测试、离线 AI 闭环评测以及五场景一键演示集散中心的最新实测数据，并与立项申报书逐项对应验证。

---

## 一、立项目标追溯矩阵（核心权重 100% + 拓展目标 S1–S2）

| 编号 | 立项核心 / 拓展目标 | 实测交付与关键指标 | 状态 |
| :---: | :--- | :--- | :---: |
| **G1** | `.eprj3` 纯只读真值抽取与安全边界 | 直读 `.eprj3` / `.epcb2` / `.esch2` / `.evar` 输出 Schema v1.0 `design_truth.json`；Board-B（294 器件）配准最大残差实测 `0.000008 mm`（远优于 `<= 0.01 mm`）；全套 6 组源工程与压缩包 SHA-256 `100%` 不变；`--out` 写入输入目录与 Zip Slip 路径穿越均返回退出码 `2` | ✅ 已验收 |
| **G2** | 全方言生产包解析与反作弊刚体配准 | 兼容 `G04 Layer:`、X2 与 Protel；支持嵌套 `.zip`、`Drill_PTH_Through_Via.DRL` 去重、`G85` 槽孔、横幅 `.xlsx` BOM 及 UTF-16 LE TSV CPL；Board-A/B/C 配准 `\|scale - 1.0\| <= 0.000001` 且 `max_residual_mm <= 0.000152 mm`；`1.01x` 缩放作弊自动阻断（退出码 `4`） | ✅ 已验收 |
| **G3** | 七大确定性跨源一致性核验器 | 覆盖 `outline_layers`、`drill`、`pad_mask`、`stencil`、`cpl`（含背面镜像 `x -> -x` 与角度校准）、`bom_cpl`（含 `.evar` DNP）与 `connectivity` | ✅ 已验收 |
| **G4** | 1-bit 无抗锯齿光栅连通域核验 | `20 um/px` 粗扫 + `5 um/px` 重叠瓦片精扫（`LINE_8` 无抗锯齿，OpenCV + Pillow 双后端）；精确捕获 2L `net_open` 与 4L `net_short`；峰值工作集 `< 500 MB` | ✅ 已验收 |
| **G5** | 可视化叠图报告与纯离线 CI 门禁 | 产出 `verify_findings.json`、`agent_report.json`、`report.md`、零 CDN 单文件交互式 [report.html](INTERACTIVE_REPORT_AND_EDA_BRIDGE.md)、红框叠图（SVG/PNG）、`crops/*.png` 与 [GitHub Actions CI](../.github/workflows/fab-verify.yml) | ✅ 已验收 |
| **G6** | 3 套开源真板 + 8 类缺陷注入套件 | Board-B 4L（27 注入 + 3 门禁）、Board-C 4L `.evar`（4 注入）、Board-A 2L（6 注入 + 天然断路捕获）总计 `37/37` 注入 `100.00%` 召回、`0` 意外误报 | ✅ 已验收 |
| **S1** | 4 层正/负片内电层 Anti-pad 与 ROI 精扫 | 支持 `%IPNEG*` 与 `%TF.FilePolarity,Negative*` 负片内电层（热焊盘十字桥、Anti-pad、分割平面），OpenCV 与 Pillow 离线回退双后端判定一致 | ✅ 已验收 |
| **S2** | AI Agent 闭环与 EasyEDA Pro 客户端联动 | `--report-format agent --stdout`、9 工具正交只读 MCP（含 `diff_fab_revisions` 3 模式像素级铜皮 Diff + 留痕豁免 ECO，同时支持免 Python `POST /mcp` Streamable HTTP 与 Stdio `jlc-verify-mcp`，通过 OpenAI/Anthropic/Gemini 3 厂商 Schema 校验）、可复用 `action.yml`、`jlc-verify verify-pack` / `watch`、[SKILL.md](../skills/jlc-fab-verify/SKILL.md)、防作弊 `BASELINE_DRIFT` 复验门禁、`jlc-verify doctor` 自检、原生 `.eext` 扩展（`v0.7.2`）、交互式手焊助手（`report.html` iBOM：扫码/反查/Pin-1/1:1 打印）与免 Python 单文件 `jlc-verify-bridge.exe` | ✅ 已验收 |

---

## 二、真实开源测试板全量核验与 SHA-256 只读证明

以下数据来自 [run_demo_showcase.py](../scripts/run_demo_showcase.py)（含 Gerber 铜皮 1-bit 光栅叠加图与裁剪图生成；5 场景总控运行总耗时 `13.347 s`，峰值工作集 `186.734 MB`）：

| 场景编号 | 测试板与构造 | 实测退出码 | 配准最大残差 / 缩放 | 告警统计与关键发现 | 源输入 SHA-256（核验前后） |
| :---: | :--- | :---: | :---: | :--- | :--- |
| `01_board_b_clean` | Board-B 4L 干净基线（294 器件 / 4 `G85` 槽孔） | `0`（预期 `0`） | `0.000008 mm` / `1.0` | `fatal=0, error=0, warn=0`（0 误报，耗时 `1.845 s`） | `31dbfe28...` / `7ae2b2e7...`（`UNCHANGED`） |
| `02_board_b_compound_defects` | Board-B 复合致命缺陷包（铜皮桥接 + 删孔 + 旋偏 +90° + BOM 缺件） | `1`（预期 `1`） | `0.000008 mm` / `1.0` | `5` findings（`4 fatal, 1 error`）：捕获 `U1:32-33` `COPPER_NET_SHORT`、`J2:1` `MISSING_DRILL_HIT` 及连锁 `3V3` `COPPER_NET_OPEN`、`U1` `CPL_ROTATION_MISMATCH`、`C14` `BOM_MISSING_COMPONENT`，并生成只读 `eda_locate_preview.json`（耗时 `2.433 s`） | `UNCHANGED` |
| `03_board_c_variant_lite_leak` | Board-C 4L 原生 `.evar` `--variant lite` 误传默认生产包 | `1`（预期 `1`） | `0.000008 mm` / `1.0` | `6` findings（`3 fatal, 3 error`）：精确拦截禁装器件 `C1, R1, R2` 漏入默认 CPL/BOM（耗时 `2.237 s`） | `67f90cda...` / `0c5d6ef8...`（`UNCHANGED`） |
| `04_board_a_2layer_natural_open` | Board-A 2L 开源板实机导出包 | `1`（预期 `1`） | `0.000152 mm` / `1.000001` | `2` findings（`2 fatal`）：精确捕获原板未连完的 `GND` / `VCC` `NET_OPEN`，其余 6 项核验 `0` 误报（耗时 `0.578 s`） | `7dc5a719...` / `a10644b7...`（`UNCHANGED`） |
| `05_guardrails_anticheat_and_security` | `1.01x` 缩放作弊 + Zip Slip (`../evil_escape.txt`) + `--out` 路径冲突 | `4` / `2` / `2` | `scale=0.990099`（`1.01x` 缩放拦截） | `5a` 阻断作弊（`exit=4`）；`5b` 拦截路径穿越（`exit=2`）；`5c` 拒绝写源工程目录（`exit=2`）（合计 `1.682 s`） | 6/6 源工程与压缩包全部 `UNCHANGED` |

---

## 三、G6 多板缺陷注入与结构门禁实测（`tests/mutation_suite.py --board all`）

### 1. Board-B（4L 参考板 — 27 注入 + 3 结构门禁）

- **干净基线**：`exit_code=0`, `findings=0`, `runtime=975.95 ms`, `contracts_valid=True`
- **总体注入召回**：`27/27`（`Recall=100.00%`, `Precision=100.00%`, `F1=100.00%`, `FP=0`）
- **6 类核心致命缺陷召回**：`18/18`（`100.00%`）
- **单次核验延迟统计**：`min=535.22 ms`, `median=973.99 ms`, `mean=1095.91 ms`, `p95=1317.52 ms`, `max=4601.26 ms`
- **峰值工作集与语法复核**：Board-B 单板峰值工作集 `193.758 MB`，多板全量套件（Board-A/B/C 37 项注入）峰值工作集 **`~210 MB`**（均远低于 `< 500 MB` 内存门禁）；`pygerber` RS-274X 严格语法复核：`13/13` 变异 Gerber 全部通过。

| 缺陷类别 | 注入数 | TP | FN | FP | 召回率 | 精确率 | 平均耗时 (ms) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `drill_delete`（删除钻孔） | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 1006.18 |
| `drill_enlarge`（孔径超差篡改） | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 1034.25 |
| `copper_open`（铜皮割裂断路） | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 909.07 |
| `copper_short`（铜皮跨网桥接） | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 2387.84 |
| `cpl_rotate_90`（CPL 旋偏 90°） | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 913.93 |
| `stencil_delete`（删 SMD 钢网） | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 950.13 |
| `mask_delete`（删阻焊开窗） | 3 | 3 | 0 | 0 | 100.0% | 100.0% | 977.61 |
| `bom_dnp`（BOM 漏件/多行拆删） | 6 | 6 | 0 | 0 | 100.0% | 100.0% | 1004.52 |

| 结构与反作弊门禁用例 | 预期退出码 | 实测退出码 | 命中主告警 | 意外误报 | 状态 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `G01_outline_scale_1pct`（`.GKO` 整体缩放 `1.01x`） | `4` | `4` | `1` | `0` | `PASS` |
| `G02_missing_inner_layer`（缺失内电层 `G2`） | `1` | `1` | `1` | `0` | `PASS` |
| `G03_npth_in_pth`（NPTH 孔混入 PTH 文件） | `1` | `1` | `1` | `0` | `PASS` |

### 2. Board-C（4L `.evar` 变体板）与 Board-A（2L 工程）回归摘要

- **Board-C（`board_c_variant`）**：`default` 干净基线 `exit_code=0`, `findings=0`, `runtime=1181.37 ms`；`4` 项 `bom_dnp` 用例（`1` 项干净基线 + `3` 项变异，含 `lite` 变体漏检拦截与单/批量删除）全部 `100.00%` 召回（`FP=0`），`Peak Working Set = 198.121 MB`，全门禁 `PASS`。
- **Board-A（`board_a_2layer`）**：干净导出基线精确检出天然未布完线 `GND`/`VCC` `net_open`（`exit_code=1`, `findings=2`, `runtime=120.76 ms`）；`6/6` 注入缺陷（`drill_delete`、`drill_enlarge`、`copper_short`、`cpl_rotate_90`、`stencil_delete`、`mask_delete`）全部 `100.00%` 召回（`FP=0`），`pygerber` 复核 3 份变异 Gerber 全通过，全门禁 `PASS`。

---

## 四、高复杂度压力测试与双面 / 负片专题测试摘要

由 [test_milestone5_stress_and_negative_plane.py](../tests/test_milestone5_stress_and_negative_plane.py) 覆盖验证：

1. **双面混装 2L 压测板**：覆盖 Top/Bottom 混合贴装与 `0°/90°/180°/270°` 镜像旋转规则（`lx_mil = -lx_mil`）、内框挖槽、Type-C `G85` 槽孔；干净包 `exit=0`，7 项背面专属负向变异（背面 CPL 旋偏、正反面误翻、`GBS` 阻焊缺失、`GBP` 钢网缺失、`GBL` 断/短路等）`7/7` 精准拦截。
2. **4L 负片内电层压测板**：覆盖 `%IPNEG*`（`Inner1`）与 `%TF.FilePolarity,Negative*` 分割平面（`Inner2`）、`%AM` Primitive 7 热焊盘十字桥与隔离环（Anti-pad）；验证 OpenCV 与 Pillow 离线回退双后端结果完全一致，并精准拦截“删 Anti-pad 致跨网短路”、“删热焊盘致断路”及“删平面分割线致短路”。
3. **`140×90 mm` 细间距高密度压测板**：含 `0.40 mm` 间距 QFN、120+ 过孔与负片内电层；干净包 `exit=0`（0 伪短路），单进程工作集 `< 500 MB` 阈值要求。
4. **原生 `.evar` `lite` 干净导出回环**：构造剔除 `C1/R1/R2` 后的干净 `lite` 压缩包，验证 `--variant lite` 返回 `exit=0` 而误传 `--variant default` 返回 `exit=1`。

---

## 五、契约检验、扩展打包与多模型兼容性基准

1. **Schema v1.0 独立契约校验（`python validate_contracts.py`）**：`8/8 [PASS]`（涵盖 `design_truth`、`fab_package_index`、`verify_findings`、`agent_report` 4 套 JSON Schema Draft 2020-12 与黄金样例语义不变量）。
2. **EasyEDA Pro 原生扩展与零 Python 独立交付（`python scripts/build_eext.py` / `python scripts/build_bridge_exe.py --smoke-test`）**：生成确定性离线扩展包 `extensions/easyeda-pro/jlc-fab-verify-inspector.eext`（`v0.7.2`，含演示 GIF、实机截图、`README.md` 与 `locales/` 双语词典）及免 Python 单文件 `jlc-verify-bridge.exe` 发布压缩包（内置 `POST /mcp` 冒烟验证）；校验 `edaEsbuildExportName` 沙箱加载、所有菜单注册回调、仅调用只读选择/高亮/导出 API、以及通过全部端到端与实机传输降级验证。
3. **多模型生态兼容性评测（`benchmarks/multi_model_eval.py`）**：
   - 标准化 5 任务覆盖防幻觉 `PASS`（`T1`）、2L `net_open`（`T2`）、`.evar` 变体漏网（`T3`）、CPL 旋偏修复闭环（`T4`）及 3 重复合致命缺陷修复闭环（`T5`）。
   - **离线确定性基准（`--mode mock`）**：
     - `--eval-protocol agent-report`：`passed=5/5`, `avg_score=100.0`, `avg_latency_ms=0.47`, `status=COMPATIBLE`
     - `--eval-protocol mcp-closed-loop`：`passed=5/5`, `avg_score=100.0`, `avg_latency_ms=1495.14`, `mcp_calls_total=14`, `status=COMPATIBLE`
   - **多厂商实测扩展说明**：仓库已预置 **15 家全球云端厂商/模型路由**（Google Gemini、OpenAI、Anthropic、DeepSeek、Alibaba Qwen、Moonshot Kimi、Zhipu GLM、MiniMax、xAI Grok、ByteDance Doubao、Mistral AI、Groq、NVIDIA NIM、SiliconFlow、OpenRouter）与本地 Ollama / 离线确定性基线共 **17 项**协议模板，支持 `.env`（由 `.env.example` 复制）及 `*_BASE_URL` / `*_MODEL` 覆盖；配置对应 API Key 后执行下列命令即可输出真实多厂商对比表：

```bash
PYTHONPATH=src python benchmarks/multi_model_eval.py \
  --mode live \
  --eval-protocol mcp-closed-loop \
  --providers all-configured \
  --out ./tmp_out/eval_live
```

---

## 六、明确边界与当前局限

- **适用范围**：当前版本面向 **1 层至多层（2/4/6/8/16+ 层）常规刚性单板（通孔 PTH/NPTH、`G85` 槽孔、正/负片内电层、`.evar` 装配变体）**。
- **明确不支持**：ODB++ / IPC-2581 全格式解析、盲埋孔（Blind/Buried Vias）、刚挠结合板以及拼板工程（`.epan2`）。
- **只读原则**：所有 CLI、MCP 工具、交互式 HTML 与 EasyEDA Pro 扩展仅执行只读分析与视图高亮定位，绝不篡改源 `.eprj3` 工程或制造压缩包。
