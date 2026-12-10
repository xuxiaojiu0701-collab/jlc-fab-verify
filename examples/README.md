# 测试工程与生产包目录规范

本目录用于存放 3 套开源/脱敏测试工程及其对应的干净包与缺陷包（Phase 0 ~ Phase 4 逐步补全）：

```text
examples/
├── board_a_2layer/          # 2 层常规板（555 Type-C 呼吸灯热身工程）
│   ├── project/             # .eprj3 文件夹工程
│   ├── fab_clean.zip        # EasyEDA Pro 导出的标准生产包
│   └── fab_mutated_*.zip    # 预埋缺陷对照包
├── board_b_4layer/          # 4 层参考板（含内电层与 Anti-pad）
│   ├── project/
│   └── fab_clean.zip
└── board_c_variant/         # 含 .evar 变体、圆角/挖槽与槽孔工程
    ├── project/
    └── fab_lite_clean.zip
```

> **来源说明**：`board_b_4layer/project/` 取自嘉立创官方开源教程仓库 [`easyeda/using-easyeda-cli-to-design-pcb-with-ai`](https://github.com/easyeda/using-easyeda-cli-to-design-pcb-with-ai)（`board/rev3-4layer/prompt-badge-4layer.eprj3`），其配套 `fab_clean.zip` 由 EasyEDA Pro v4.1.126 实机导出，用于 Phase 0 跨源格式与坐标基准验证。
>
> **提示**：切勿将未脱敏的商业工程或含个人隐私信息的订单文件提交到公开仓库。
