# 测试工程与生产包目录规范

本目录用于存放 3 套开源/实测工程及其配套生产包，覆盖 **2 层常规板**、**4 层参考板** 与 **原生 `.evar` 装配变体板**：

```text
examples/
├── board_a_2layer/          # 2 层官方示例工程（easyeda-eprj3-format）
│   ├── project/             # .eprj3 文件夹工程（2 层）
│   └── fab_clean.zip        # EasyEDA Pro v4.1.128 导出的生产包（含天然未连完 net_open 2 处）
├── board_b_4layer/          # 4 层参考板（含内电层与 Anti-pad，0 误报干净基线）
│   ├── project/
│   └── fab_clean.zip
└── board_c_variant/         # 含原生 .evar 变体工程（lite 变体禁装 R1/R2/C1）
    ├── project/             # sch/Schematic1/Schematic1.evar 为 EasyEDA Pro v4.1.128 原生生成
    └── fab_default_clean.zip # 默认变体生产包（default 通过 / --variant lite 检出 R1/R2/C1 多装）
```

> **来源说明**：
> - `board_a_2layer/project/` 取自嘉立创官方格式仓库 [`easyeda/easyeda-eprj3-format`](https://github.com/easyeda/easyeda-eprj3-format)（`example/eprj3-example`），其原板 PCB 本身包含未布完线的 `GND`/`VCC` 飞线，实测用于验证 2 层光栅连通性引擎的天然 `net_open` 检出（其余 6 类检查全 0 误报）。
> - `board_b_4layer/project/` 取自嘉立创官方开源教程仓库 [`easyeda/using-easyeda-cli-to-design-pcb-with-ai`](https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai)（`board/rev3-4layer/prompt-badge-4layer.eprj3`），配套 `fab_clean.zip` 用于 4 层干净基线与 G6 27-case 变异测试门禁。
> - `board_c_variant/project/` 基于 Board-B 在 EasyEDA Pro v4.1.128 中新建原生 `lite` 变体（`.evar`），用于验证原生 `.evar` + `.esch2` 的 UUID/ID 映射与变体漏切拦截。
>
> **提示**：切勿将未脱敏的商业工程或含个人隐私信息的订单文件提交到公开仓库。
