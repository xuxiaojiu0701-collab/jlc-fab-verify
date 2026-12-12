# Phase 0 技术 Spike 操作指南

本指南用于在本地 **EasyEDA Pro V4.1.70+** 环境下准备 3 块基础测试板，并运行 `scripts/spike/` 中的技术探针脚本，锁定 `.epcb2`/`.evar` 解析格式、Gerber/Excellon 方言与光栅化性能基线。

---

## 一、准备 3 块测试工程与生产包

### 1. Board-A（2 层开源工程 — 保留原板天然 `net_open` 作为实测真值用例）
1. 仓库内 `examples/board_a_2layer/project/` 预置了一套开源 2 层 `.eprj3` 工程，其中 `examples/board_a_2layer/fab_clean.zip` 为真实 EasyEDA Pro 导出的生产包（含原板未连完的 `GND` / `VCC` 2 处天然 `net_open`），用于稳定验证 2 层连通域核验零误报、高精度捕获能力。
2. 若需使用个人自建 2 层工程测试，可将 `.eprj3` 文件夹与全套导出包（Gerber、Excellon PTH/NPTH、BOM、CPL）作为 `--project` / `--package` 输入到独立临时目录验证。

### 2. Board-B（4 层参考板 — 来自官方开源教程）
1. 从官方开源教程仓库获取 4 层板工程：
   - 仓库：`https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai`
   - 目录：`board/rev3-4layer/prompt-badge-4layer.eprj3`
2. 放置到 `examples/board_b_4layer/project/`。
3. 用本地 EasyEDA Pro V4.1.70 打开工程，分别尝试**正片内电层**与**负片内电层（若使用）**导出生产包，保存为 `examples/board_b_4layer/fab_clean.zip`（用于实测 4 层 Gerber `%LPC*` 与 Anti-pad 表现）。

### 3. Board-C（变体与特性板）
- 在 2 层或 4 层工程中新增 1 个装配变体（例如 `lite`，将 1~2 颗器件设为 DNP），加入圆角外框、挖槽或 `G85` 槽孔焊盘，导出到 `examples/board_c_variant/`。

---

## 二、运行 Phase 0 Spike 脚本

### 1. 环境与依赖检查
```powershell
python scripts\spike\spike_00_env_check.py --out .\spike_out
```
- 检查 Python、Git、`lceda-pro` CLI 以及 `jsonschema` / `openpyxl` / `numpy` / `Pillow` / `PyYAML` / `opencv-python-headless` / `pygerber` / `gerbonara` 的安装状态。

### 2. 探针 1：实测 `.eprj3` / `.epcb2` / `.evar` 内部结构与单位
```powershell
python scripts\spike\spike_01_inspect_eprj3.py --project .\examples\board_a_2layer\project --out .\spike_out
```
重点查看 `spike_out\spike_01_eprj3_report.json`：
- 确认 `.epcb2` 每条记录的 JSON/JSONL 结构（字段名、坐标数值范围、是否以 `0.01 inch` / `mil` 存储、Y 轴方向）；
- 确认 `.evar` 与 PCB 器件之间是通过 `uniqueId` 还是 `designator` 关联；
- 脚本会自动断言运行前后源工程目录 SHA-256 完全不变。

### 3. 探针 2：实测生产包 Gerber / Excellon / BOM / CPL
```powershell
python scripts\spike\spike_02_inspect_fab_package.py --package .\examples\board_a_2layer\fab_clean.zip --out .\spike_out
```
重点查看 `spike_out\spike_02_fab_report.json`：
- 确认 Gerber 文件头是否包含 `%TF.FileFunction`、`%MOMM*`/`%MOIN*`、`%LPC*`（挖空极性）与 `G36/G37`；
- 确认 Excellon 钻孔是否包含 `G85` 槽孔指令、单位与前导零模式；
- 确认 BOM（`.csv`/`.xlsx`）多位号展开情况及 CPL 旋转角度分布。

### 4. 探针 3：4 层 1-bit 无抗锯齿光栅连通域与内存基线
```powershell
python scripts\spike\spike_03_raster_connectivity_bench.py --out .\spike_out
```
重点查看 `spike_out\spike_03_connectivity_bench.json`：
- 验证 4 层 `100mm × 100mm` 板在 `20 µm/px` 粗扫 + `5 µm/px` 局部 ROI 精扫下的耗时（ms）与峰值内存（`< 500 MB`）；
- 验证 PTH 环形采样对内电层 Anti-pad 的零假短路能力，以及注入 `net_open` / `net_short` 后的 100% 检出率。
