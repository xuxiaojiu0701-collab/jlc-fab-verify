# jlc-fab-verify — 以 `.eprj3` 为设计意图真值的嘉立创生产包跨源一致性核验引擎

> `#嘉立创EDA AI生态热身赛` | 工具生态赛道（制造几何反向提取与生产包一致性核验引擎）

`jlc-fab-verify` 是一款面向嘉立创 EDA 专业版（`.eprj3`）的**纯只读、零 GUI 依赖**跨源生产包一致性核验引擎。它直接以 `.eprj3` 源工程（`.epcb2` / `.evar`）为设计意图真值，对导出的 Gerber、Excellon 钻孔、钢网、BOM 与 CPL 进行跨源等价核验与 1-bit 无抗锯齿连通域检查，拦截打样与 SMT 贴片前的致命生产错漏。

---

## 为什么不是重复造 DRC / DFM？

`jlc-fab-verify` 不替代设计期 DRC 或板厂工艺 DFM，而是专门填补 **「DRC 之后、投产下单之前」** 的跨源交付验真空白：

- **EasyEDA Pro DRC** 证明的是：**「你在软件里画的图符合设计规则」**（仅在导出前做内部自查）。
- **嘉立创下单页 DFM** 证明的是：**「你上传的 Gerber 满足工厂工艺下限」**（不知道你的原始设计意图，只能按上传文件做工艺检查）。
- **`jlc-fab-verify`** 证明的是：**「你最终打包发给工厂的 Gerber + 钻孔 + BOM + CPL，100% 忠实还原了 `.eprj3` 设计真值」**。

| 常见翻车场景（打板 / 贴片直接报废） | EasyEDA DRC | 嘉立创 DFM | `jlc-fab-verify` | 职责差异说明 |
| :--- | :---: | :---: | :---: | :--- |
| **混包 / 忘重导**：改了 PCB 只重导 Gerber，混入旧版 BOM、CPL 或钻孔 | 查不到 | 查不到 | **能查** | DRC 不看导出文件；DFM 不知道哪个版本才是设计真值 |
| **导出弹窗误操作**：漏勾内电层 / 阻焊 / 钢网层，或误开镜像与缩放 | 查不到 | 部分漏层可能放行 | **能查** | DRC 运行在导出之前，管不到导出器配置与打包结果 |
| **BOM ↔ CPL ↔ PCB 错配**：BOM 漏位号，或 DNP 器件仍留在 CPL 里被贴片厂照贴 | 查不到 | 查不到 | **能查** | PCB DRC 不管 BOM / CPL 表格与 `.evar` 变体穿透 |
| **CPL 旋转角 / 坐标 / 正反面偏错**：坐标文件里的角度或坐标与设计不一致 | 查不到 | 查不到 | **能查** | 需与 `.epcb2` 器件中心及 1 脚焊盘真实变换交叉比对 |
| **槽孔 / 钻孔导出异常**：Type-C `G85` 槽孔丢失、PTH/NPTH 分错、孔径漂移 | 查不到 | 查不到（按文件照钻） | **能查** | 需解析 `.DRL` 并反向对齐 `.epcb2` 焊盘与过孔 |
| **阻焊 / 钢网实际开窗缺失**：导出的 `GTS` / `GTP` 漏开窗或面积严重缩水 | 查不到 | 查不到 | **能查** | DRC 只验规则，不验证最终光绘开窗面积与几何存在性 |
| **最终铜皮物理断线 / 短路**：忘重铺铜就导出、内层 Anti-pad 或极性导错 | 查不到导出态 | 查不到（无设计网表） | **能查** | 从最终 Gerber + 钻孔 1-bit 光栅化反推连通域，对比 `.epcb2` 网表 |
| **线宽 / 线距 / 最小孔径 / 丝印压焊盘** | **强项** | **强项** | 不重复造轮子 | 属于设计规则与工艺规范检查，交回 DRC 与 DFM 处理 |

> 在 **AI Agent 自动画板 + CLI 自动导出** 的流水线中，不再有人眼逐层扫 Gerber Viewer 兜底，最危险的正是“软件内 DRC 0 报错、但交付包静默缺层或错包”。`jlc-fab-verify` 正是卡在 CI 与下单前的最后一道自动化 Sign-off 门禁。

---

## 核心特性与安全铁律

- **纯只读零污染**：绝不修改源工程目录与输入生产包（校验前后目录/压缩包 SHA-256 100% 不变）；拒绝 `--out` 指向输入目录内部；`.zip` 解压强制防御 Zip Slip（路径穿越）与 Zip Bomb（解压体积超限）。
- **无头 CI 原生支持**：默认采用 `direct` 模式直接只读解析 `.eprj3` 文件夹中的 `.epcb2`（`head||body|` 多文档记录）与 `.evar` 文件，无需启动桌面编辑器即可在 GitHub Actions Linux Runner 上 100% 离线运行。
- **反自证刚体配准与动态错误预算**：仅允许刚体变换（平移 + 微小旋转），严禁通过 `> 0.1%` 缩放强行对齐板框；按配准残差动态计算 `threshold_used`。
- **1-bit 无抗锯齿栅格连通域**：避免抗锯齿灰阶引起细间距伪短路；基于环形采样与并查集防止 4 层板内电层 Anti-pad 误报。

---

## 退出码规范

| 退出码 | 含义 |
| :---: | :--- |
| `0` | 核验通过（0 `fatal` / 0 `error`；`--strict` 下 0 `warn`） |
| `1` | 检出阻断级生产缺陷 |
| `2` | 命令行参数错误、输出目录与输入路径冲突、恶意压缩包或缺少必需文件 |
| `3` | `lceda-pro` CLI 不可用或版本低于 V4.1.70（仅 `--truth-mode cli`） |
| `4` | 源工程格式不受支持（如未传 `--truth-mode cli` 的旧版 `.eprj`/`.eprj2`）、解析或配准失败 |

---

## 目标验收表（Roadmap & Acceptance Criteria）

### 必达核心目标（Core Goals）

| 编号 | 目标模块 | 验收标准 | 权重 | 当前状态 |
| :---: | :--- | :--- | :---: | :--- |
| **G1** | `.eprj3` 纯只读真值抽取与安全边界 | 解析 `.eprj3`/`.epcb2`/`.evar` 输出符合 Schema v1.0 的 `design_truth.json`；与 EasyEDA Pro 导出的真实制造文件交叉比对坐标误差 `<= 0.01 mm`（Board-B 实测 `<= 0.0004 mm`）；输入 SHA-256 100% 不变；拦截输出路径冲突与 Zip Slip | 15% | Phase 0 实测验证通过，契约就绪 |
| **G2** | 生产包解析、刚体配准与动态错误预算 | 兼容 EasyEDA Pro `G04 Layer` 头、Gerber X2 与 Protel 命名，支持嵌套 Gerber 压缩包、PTH/NPTH/Via 钻孔去重与 `G85` 槽孔、`.xlsx` 横幅表头及 UTF-16 TSV CPL 展开；正常包 `max_residual_mm <= 0.05 mm` 且 `|scale - 1.0| <= 0.001` | 15% | Phase 0 Board-B 实测通过 |
| **G3** | 六大确定性跨源一致性核验器 | 覆盖 ①板框与层数 ②钻孔 ③焊盘与阻焊 ④钢网开孔 ⑤CPL 坐标/正反面/旋转 ⑥BOM/CPL/DNP 变体三向对账 | 30% | 待 Phase 2 实现 |
| **G4** | 2 层板 1-bit 无抗锯齿栅格连通域核验 | 检出铜层断路（`net_open`）与跨网短接（`net_short`），峰值内存 `< 500 MB` | 15% | Spike 原型已验证 |
| **G5** | 可视化叠图报告与纯离线 CI 门禁 | 输出 `verify_findings.json`、`report.md`、`report.html`、红框叠图与 `crops/*.png` 证据图及 GitHub Actions 工作流 | 10% | CI 基础门禁已就绪 |
| **G6** | 3 套开源测试板 + 8 类缺陷注入自测套件 | 3 块干净板 0 `fatal`/0 `error`；8 类 ≥24 个缺陷注入总体召回率 `>= 95%`，6 项核心致命缺陷召回率 `= 100%` | 15% | Board-B 已就绪，待补 Board-A/C 与变异套件 |

### 拓展目标（Stretch Goals） & 明确局限（Limitations）

- **S1（4 层内电层 Anti-pad 连通域与 ROI 精扫）**：过孔环形采样判别 Anti-pad，2–5 µm/px 局部 `2mm × 2mm` ROI 重渲复核。
- **S2（AI Agent 闭环桥接）**：提供 `--format agent` 与 `SKILL.md`，支持 AI Agent 导出生产包后自动质检修复。
- **当前明确局限**：本期仅面向 **2 层与 4 层常规刚性单板（通孔 PTH/NPTH）**；**暂不支持** ODB++ / IPC-2581、盲埋孔、刚挠结合板与复杂拼板（`.epan2`），且工具严格只读不修改源文件。

---

## 快速开始（当前 Phase 0/1 可运行验证）

### 1. 环境检查与依赖安装

```bash
# 核心依赖（合同校验、表格解析、安全机制、基础栅格原型）
pip install -r requirements.txt

# 仅运行核心契约与安全校验（当前仓库已可零额外依赖直接运行）
python validate_contracts.py
python -m unittest discover -s tests -v
```

### 2. 运行 Phase 0 技术 Spike 验证

```bash
# 1) 仓库内已包含官方 4 层参考板 Board-B（可直接跑通全套 Spike 实测）
python scripts/spike/run_all_spikes.py --project ./examples/board_b_4layer/project --package ./examples/board_b_4layer/fab_clean.zip --out ./spike_out

# 2) 当你从 EasyEDA Pro V4.1.70+ 导出 Board-A（2 层板）后，实测解析：
python scripts/spike/spike_01_inspect_eprj3.py --project ./examples/board_a_2layer/project --out ./spike_out
python scripts/spike/spike_02_inspect_fab_package.py --package ./examples/board_a_2layer/fab_clean.zip --out ./spike_out
```

### 3. CLI 命令形态预览（Phase 2 完成后全量开放）

```bash
PYTHONPATH=src python -m jlc_fab_verify --version
PYTHONPATH=src python -m jlc_fab_verify --help

# 目标完整调用形态：
# jlc-verify --project ./examples/board_a_2layer/project \
#            --package ./examples/board_a_2layer/fab_clean.zip \
#            --out ./report/ \
#            --variant default
```

---

## 测试用例规划矩阵

| 用例编号 | 类型 | 覆盖场景 | 预期结果 |
| :--- | :--- | :--- | :--- |
| `N-01` | 正常 | Board-A：2 层 555 Type-C 充电呼吸灯板干净生产包 | 退出码 `0`，`fatal=0, error=0` |
| `N-02` | 正常 | Board-B：4 层官方参考板干净生产包 | 退出码 `0`，4 层铜层与板框/钻孔全匹配 |
| `N-03` | 正常 | Board-C：含 `.evar` 变体与圆角/槽孔干净生产包 | 退出码 `0`，DNP 器件不误报缺件 |
| `E-01` | 异常 | 删 1 钻孔 + 改大 1 孔径 `0.3 mm` | 退出码 `1`，检出 `drill` 告警并附局部红框图 |
| `E-02` | 异常 | 铜层断路（`net_open`）+ 跨网短接（`net_short`） | 退出码 `1`，定位网络名并标红 |
| `E-03` | 异常 | CPL 旋偏 `90°` + DNP 器件误入 CPL | 退出码 `1`，检出 `cpl` 与 `bom_cpl` 致命缺陷 |
| `E-04` | 异常 | 绿油覆盖焊盘 + 钢网漏开孔 | 退出码 `1`，定位到 `designator` 与 `pad_number` |
| `E-05` | 异常 | 漏 1 层内电层 / 外框放缩 `1%` | 漏层报 `outline_layers`（退出码 `1`）；放缩报 `alignment`（退出码 `4`） |
| `E-06` | 安全 | Zip Slip 路径穿越压缩包 / `--out` 置于输入目录内 | 退出码 `2`，输入目录 SHA-256 零变化 |

---

## 仓库目录结构

```text
jlc-fab-verify/
├── .github/workflows/fab-verify.yml     # 无头 Linux CI 门禁工作流
├── config/
│   ├── layer_patterns.yaml              # Gerber X2 / 嘉立创 / Protel 层识别规则
│   └── jlc_cpl_rotation_offsets.yaml    # CPL 封装旋转角偏移校准配置
├── docs/
│   └── PHASE0_SPIKE_GUIDE.md            # Phase 0 真实板导出与 Spike 验证指南
├── examples/                            # 3 套开源脱敏测试工程与生产包占位说明
├── schema/v1.0/                         # Schema v1.0 契约与 golden 样例
│   ├── design_truth.schema.json
│   ├── fab_package_index.schema.json
│   ├── verify_findings.schema.json
│   └── golden/
├── scripts/spike/                       # Phase 0 技术探针脚本
├── src/jlc_fab_verify/                  # 核心引擎包（含 safety / cli / 模块桩）
├── tests/                               # 契约、安全与 Spike 自动化测试套件
├── validate_contracts.py                # Schema v1.0 与语义不变量独立校验器
├── pyproject.toml
├── requirements.txt
└── LICENSE                              # MIT License
```
