# 更新日志（Changelog）

本文件记录 **FabVerify 制造验证助手**（`fab-verify-inspector`）嘉立创 EDA 专业版扩展的主要版本更新。

## [0.7.2] - 2027-01-02

### 全仓双轮深度审计加固 + 4 项高价值工程升级
- **面板内置绿/黄/灰「免费打样核查条」**：嘉立创 EDA 面板与「⚡ 免 .exe 极速体检」现已直接渲染与 `report.html` / PR 评论一致的绿/黄/灰核查条；同时修复 `Number(null)===0` 引起的圆弧/板框外接矩形偏移、真实 `.epcb2` 封装 UUID 嵌入检测及 SMD 接插件误判。
- **3 模式像素级铜皮 Diff（叠加 / 卷帘 / 闪烁）与留痕豁免**：`diff_report.html` 新增卷帘滑块（Swipe）与闪烁对比（Blink）模式、以鼠标为中心的滚轮缩放与自适应图例；修复 PNG 上下倒置并新增 `--ignore-risk` / `ignore_risk_codes` 审计留痕豁免与 `--fail-on-risk` 门禁。
- **签核证据包独立验真 & 导出目录 Watch 模式**：所有核验与 Diff 报告自动产出覆盖全文件的 SHA-256 `evidence_manifest.json`（支持 `jlc-verify verify-pack` 离线防篡改验真）；新增 `jlc-verify watch` 只读导出目录自动复验。
- **底层解析与安全加固**：修复 Excellon `METRIC,LZ,0000.00000` 遇 `M71` 缩放错乱、`100/1W` 斜杠功率误解析、`0.0` 坐标焊盘偏移、路由级 CORS / `OPTIONS` Host 防护、`?tab=findings` 视图切换及 `report.html` 扫码 JSON 兼容。

## [0.7.1] - 2027-01-02

### 文档与扩展广场详情升级（6 大王牌亮点 + 实机图同步）
- **GitHub 首页与扩展广场详情全面升级为 6 大王牌亮点**：置顶展示 7 大交付硬伤检查（与嘉立创 DRC 零冲突）、一行 URL 9 工具 AI 遥控、1-bit 像素级铜皮 Diff & ECO、可复用 GitHub Action、绿/黄/灰免费打样核查条与标杆级交互手焊助手 iBOM（料袋扫码 / 画布反查 / `Pin-1` / `1:1` 真实焊盘打印）。
- **同步实机配图与文档指标**：扩展包新增 `images/demo-ibom-workbench.png` 实机图，修正 `demo-variant-fail.png` 图注说明，更新 `README.md`、`AGENTS.md` 与评审文档指标（`150/150` 单元测试、`9` 个 MCP 工具）。
- **版本对齐打包**：同步刷新 `jlc-fab-verify-inspector.eext` 与 `jlc-verify-bridge.exe` 版本号至 `v0.7.1`。

## [0.7.0] - 2027-01-02

### 冲冠大版本：像素级铜皮 Diff + 可复用 GitHub Action + 标杆级 iBOM + 工厂提示
- **王牌 1 · 两版生产包 1-bit 像素级铜皮 Diff + 结构化 ECO 审查（`jlc-verify diff` / MCP `diff_fab_revisions`）**：
  - 自动对齐两版制造包并逐层输出 **红（删铜）/ 绿（增铜）/ 灰（未变）** 像素级差异 PNG、`fab_diff.json`、`fab_diff.md` 与零 CDN 交互式 `diff_report.html`（含风险标签 `LAYER_REMOVED` / `FREE_PROTO_LOST` / `CPL_SIDE_FLIPPED` / `DRILL_REMOVED` 等）。
  - 同步输出结构化 ECO：BOM 增删改、CPL 移位/旋转/翻面、PTH/NPTH 钻孔增删与改径、板框与免费打样资格变化。
- **王牌 2 · 标准可复用 GitHub Action（`action.yml`）**：
  - 任意开源硬件仓库只需 6 行 YAML 即可在 push / PR 自动执行只读核验、可选版本 Diff，并在 PR 下自动创建/更新结构化审板评论。
- **王牌 3 · 标杆级交互手焊助手（`report.html` iBOM）**：
  - 新增 **立创料袋扫码 / `Cxxxx` 秒搜全板高亮**（双面自动分屏、一键「标为已焊」）、**画布反向点选（Reverse Lookup）**、**SMT 极性 / `Pin-1` 方向箭头图层开关**、**`1:1` 真实物理尺寸打印封装核对（带 `50.0 mm` 校验标尺）** 与普通位号图打印；补齐 EN 双语翻译。
- **王牌 4 · 零误报工厂提示 & 透明免费打样核查条**：
  - 新增 **丝印压焊盘/开窗提示**（`SILKSCREEN_ON_PAD_ADVISORY`）、**细间距 IC 缺 SMT 光学定位点 Mark 点提示**（`SMT_FIDUCIAL_MISSING_ADVISORY`）与 **`<0.50mm` 细间距 BGA 提示**（均为纯 `info`，零误报不阻断 `PASS`）。
  - 新增绿/黄/灰透明核查条，明确区分本地已核验项与「待结算页人工确认灰项」。
- **含原 `v0.6.5` 全部修复**：iBOM 点位号后缩放 `NaN`（P0）、`10uF25V` 无空格耐压误合并（P1）、iBOM 方向键串台（P1）、`/events/ack` 全覆盖异常兜底（P1）、分窗热焊盘多 flash 阻焊聚合（P2），以及全套 `2027-01-01` 真实实机截图 / `hero_demo.webp` / `demo.gif` 与大赛目标验收表。

## [0.6.4] - 2027-01-02

### 修复与加固（规则纠偏 + P0/P1 健壮性 + 跨平台可复现打包）
- **纠偏国内嘉立创免费打样静态参考尺寸规则**：`1–4L` 与 `6L` 统一为 `10×10~100×100mm`（补齐 `<10mm` 下限与 `mil->mm` 浮点容差，彻底消除 `100.0mm` 整板误红灯与空括号文案）；并注明为本地静态参考规则，不联网抓政策，实际资格以结算页为准。
- **修复 `mΩ` / `MΩ` 大小写折叠与电阻/电容误合并**：区分毫欧与兆欧（`0R`/`0Ω` 正确归一化）；同值多料号省钱合并严格区分电容耐压与电阻精度，避免误建议将 `10uF 6.3V` 与 `10uF 50V` 合并。
- **修复闭环对比与未测状态透传**：`normalizeReportPayload()` 保留 `run_diff` 与 `advisory_count`；`agent_report.json` 保留 `degraded_checks`（不再把跳过项误显绿灯「通过」）；无 `design_truth.json` 的默认 MCP 报告也能从 `order_cost_tips.json` 回填免费尺寸与防作弊 `BASELINE_DRIFT` 器件数校验。
- **修复 AI 遥控异常卡死与并发线程安全**：`pollBridgeEventsOnce()` 补齐 `locate` / `clear` 异常兜底与 `/events/ack`；移除多线程 `POST /mcp` 全局 `stdout/stderr` 重定向；补齐本地回环 `Host` 头校验与 `DELETE /mcp` `405` 响应。
- **修复 Gerber `%LPC*` 复合宏与中文导出兼容**：正片热焊盘清除极性改用局部掩膜合成，避免误报断路；兼容中文 CPL 表头、`90°` 旋转角、中文逗号/顿号 BOM、无 BOM UTF-16LE 与损坏 `.xlsx`。
- **优化扩展离线体验**：面板主按钮离线秒回退免 `.exe` 极速体检（不再先导 40MB 包）；极速体检修复旋转矩形/双半圆板框与 `LCSC` 占位文本遮蔽；本地导入 JSON 不再被 2.5s 轮询覆盖，离线轮询启用退避；`.eext` 打包统一 LF 换行并升级 GitHub Actions 至 Node 24 主版本。

## [0.6.3] - 2026-12-30

### 修复（实机录屏抓出的 4 个体验与检测 Bug）
- **修复窗口每 2.5 秒横跳闪烁**：`quick_offline` 与伴侣实检报告状态隔离，补齐 `[免 .exe 极速体检]` 状态标签。
- **修复 4 层板误显 `2 层板` 与 `未获取到板框坐标`**：`getAllLayers()` 严格过滤启用铜箔层（`layerStatus === 1` / `use`），板框 bbox 同时兼容 `Line` + `Polyline`（含 `R`/`CIRCLE`/`M`/`L`/`ARC` 与 `getSource()`）+ `Arc`。
- **修复 179 颗器件全报参考提示**：去除 `LCSC Part Name` / 非 `Cxxxx` `supplierId` 的误校验回退。
- **优化版本兼容提示**：同 `major.minor`（如扩展 `v0.6.3` 配伴侣 `v0.6.1`）视为兼容，不再弹出红色版本不一致横幅。

## [0.6.2] - 2026-12-30

### 优化（扩展广场与 GitHub 首页亮点置顶）
- 扩展广场详情页与 GitHub 首页置顶 **`4 大王牌亮点`**（与嘉立创 DRC 零冲突 + 7 大核心交付检查、一行 URL 让 AI 遥控插件、常驻免费打样检查、手焊助手 iBOM 一键直达），并优化广场卡片简介标签展示。

## [0.6.1] - 2026-12-30

### 优化与修复（与嘉立创 DRC 零冲突分栏 + 常驻免费打板体检 + iBOM 直达入口）
- **严格双栏分治（交付等价性硬伤 vs 参考提示，与嘉立创 DRC 零冲突）**：
  - `DRILL_ANNULAR_RING_VIOLATION` 降级为非阻断参考提示（`warn` + `advisory` 分栏），不再与嘉立创 EDA 内置 DRC 规则打架或阻断 `PASS`。
  - `DRILL_TOO_CLOSE_TO_EDGE`、`STENCIL_AREA_RATIO`、圆弧离散线段数差异、直插件 THT 缺 CPL、`BOM_LCSC_FORMAT_INVALID` 与 `DUPLICATE_SPEC_MULTI_LCSC` 统一归入可折叠次栏「参考提示 · 工艺 / DRC / 下单优化（不阻断打板）」。
  - `PAD_TENTED_NO_MASK_OPENING` 中文提示补充“若为刻意盖油测试点可忽略”。
  - `agent_summary.md`、`report.html` 与扩展面板同步展示双栏分离（100% 保持 `schema/v1.0/` 零破坏）。
- **常驻免费打板 & 省钱体检 + 直达手焊助手 (iBOM)**：
  - 免费打板尺寸规则统一收口到 `cost_optimizer.evaluate_jlc_free_proto()` 单一真值函数，注明“尺寸按板框外接矩形估算；实际免费打样资格以嘉立创结算页当期规则为准”。
  - 扩展面板与 `report.html` **常驻显示**「免费打样 & 省钱体检」状态条（即使 0 告警也展示绿色 ✓ 达标结果）；新增 `order_cost_tips.json` 侧边文件并接入 CLI `--report-format agent` 与 MCP `verify_fab_package`。
  - 扩展面板《出厂签收体检单》新增 **`手焊助手 (iBOM)`** 直达按钮（透传 `view: "ibom"` 到 `/open-report`）。
- **免 `.exe` 极速体检修复**：
  - `DUPLICATE_SPEC_MULTI_LCSC`（同值多料号换料费）仅放入省钱排雷条，不再污染主缺陷列表。
  - 修复 `layer_count: 2` 硬编码（自动探测真实铜层数与板框外接矩形免费打样尺寸），移除冗余 `Manufacturer Part` 属性判断。

## [0.6.0] - 2026-12-29

### 新增（免 Python AI 一行 URL 遥控插件 + 实用零误报核验升级）
- **免 Python AI 遥控（Streamable HTTP `POST /mcp`）**：
  - 本地伴侣 `jlc-verify-bridge.exe` 内置 `POST /mcp`（MCP Streamable HTTP），无需安装 Python 或配置 `PYTHONPATH`，在 Cursor / Antigravity / Claude Code / Codex / Cherry Studio 粘贴 `http://127.0.0.1:49635/mcp`（小窗与插件面板均支持 **「🤖 复制 AI 接入配置」**）即可直连。
  - 新增 2 个只读遥控 MCP 工具（总计 8 个精炼正交工具，通过 OpenAI / Anthropic / Gemini 3 厂商 Schema 校验）：
    - `verify_open_pcb_in_easyeda`：AI 一句话遥控插件导出当前 PCB 并执行全量 7 维核验 + 省钱排雷，返回《出厂签收体检单》与 `report.html` / `iBOM` 链接。
    - `control_easyeda_view`：只读查询连接状态、在画布高亮缩放任意位号/网络/坐标、打开面板、直达手焊助手（`view="ibom"`）或清除画布标记。
  - 扩展启动及打开面板时**静默自动探测并连接本机伴侣**（伴侣未启动时零打扰、无错误弹窗；手动关闭联动时尊重用户偏好）。
- **实用零误报核心升级**：
  - **同一立创料号冲突拦截（`BOM_SAME_LCSC_CONFLICT`）**：利用阻容值归一化（`0.1uF == 100nF` 零误报）拦截复制器件后忘改立创 C 码导致的跨类别/跨封装/跨值贴错料事故。
  - **断/短路万用表最佳表笔测点推荐**：真实 `net_open` / `net_short` 自动选出两岛最易下笔的顶/底层大焊盘并在中文修复指引给出蜂鸣档测点建议。
  - **盘中孔中性工艺提示（`VIA_IN_SMD_PAD_ADVISORY`）**：以纯 `info` 提示呈现（绝不发 `warn`/`error`，避免误伤 QFN/ESP32 散热过孔）。
  - **灰色 `未测` 状态透明展示**：缺层/缺 BOM 或免 `.exe` 极速体检模式下，未执行的项目明确标灰显示 `○ ... · 未测` 与跳过原因。
  - **防作弊基线漂移拦截（`BASELINE_DRIFT`）**：`compare_verification_runs` 检测工程、变体、层数、器件数缩减或新增跳过项，防止 AI 篡改基线“假装修好”。
  - **只读自检命令 `jlc-verify doctor`**：一键检查 Python、OpenCV/Pillow 后端、候选端口状态与 MCP 接入配置。

## [0.5.0] - 2026-12-29

### 新增与体验升级（打样省钱排雷 + 交互式手焊助手 + 免 `.exe` 纯 JS 轻量体检）
- **打样省钱 & 账单排雷引擎（`cost_optimizer.py`）**：
  - 确定性离线识别 **免费打样券卡线提醒**（`1–4L` 略超 `100×100mm` / `6L` 沉金略超 `50×50mm` 提示精确超出毫米数）、**同值同封装多立创料号检测**（智能归一化 `0.1uF == 100nF`、`4k7 == 4.7k`、`10kΩ == 10k`，提醒合并以节省 SMT 换料费）、**双面少量贴片提醒**、**小孔径加价档位提示** 与 **缺立创 `Cxxxx` 汇总**。
  - 同时呈现在面板《出厂签收体检单》与 `report.html` 顶部横幅。
- **交互式手焊助手（`iBOM` 模式）**：
  - `report.html` 新增 **「手焊贴片 (iBOM)」** 页签：按规格 / 封装 / 料号 / 顶底面分组，支持点击整组全板脉冲高亮匹配器件、点击单个位号聚焦缩放、逐组勾选「已焊」并持久化到 `localStorage`、实时焊接进度条以及按面别 / 未焊 / 关键词筛选（100% 离线、零 `innerHTML`）。
- **免 `.exe` 纯 JS 轻量体检模式（`runQuickOfflineCheck`）**：
  - 面板新增 **`⚡ 免 .exe 极速体检`** 按钮；未启动 `jlc-verify-bridge.exe` 时点击主按钮也会自动无缝降级执行纯前端只读体检（检测重复位号、立创料号格式、占位符器件值、同值多料号换料费与双面少量贴片），检出项仍支持在 PCB 画布只读高亮定位。

## [0.4.1] - 2026-12-27

### 新增与体验优化（开机静默自启 + 极简首屏）
- **Windows 开机静默自启开关（免管理员权限）**：
  - 桌面伴侣状态主卡片直接新增 **`开机静默常驻托盘`** 开关，右下角系统托盘右键菜单同步新增可勾选的 **`开机静默自启（常驻托盘）`** 项。
  - 严格写入当前用户注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`（无需提权），启动参数 `serve --tray --silent`，登录 Windows 后后台静默常驻托盘不弹窗；以后打开嘉立创 EDA 直接点一次顶部菜单即可体检。
  - 本地回环接口新增 `GET /autostart` 与 `POST /autostart`（严格布尔值校验与 Origin 白名单拦截）。
- **扩展面板「极简首屏」**：
  - 「一键实检」页顶部改为全宽醒目主按钮 **`一键导出并校验当前 PCB`** + 一行简明说明；原「设计真值路径 / 装配变体」默认收进可折叠的 **「高级选项」**，降低新手心理门槛。
  - 无报告时自动隐藏严重度筛选栏与搜索框，改为展示精简的 6 项体检范围欢迎卡（保留全部原有 DOM ID 与零 `innerHTML`）。

## [0.4.0] - 2026-12-27

### 新增（多层板扩展与打样前高价值体检项）
- **1–16+ 层刚性多层板全链路支持（PTH/NPTH）**：
  - `layer_patterns.yaml` 扩展支持 `InnerLayerN` / `InN_Cu` / `.G1..G14` / `.GP1..GP14` 与 X2 `%TF.FileFunction,Copper,L<N>,Inr` 数值顺序排序，同时安全识别顶/底层丝印 `.GTO` / `.GBO`（存入内存索引，不改动 Schema v1.0）。
  - `copper_render.py` 与 `visualizer.py` 扩展高对比 8 色循环内层色板（支持 `inner1`–`inner14+`）。
  - `report.html` 交互工作台改为**动态发现全部内层铜皮**，自动生成 `Inner1`..`InnerN` 标签页、独立 SVG 视口与中英文动态切换。
- **6 项实用打样前检查（零误报守卫、严格兼容 Schema v1.0）**：
  - `DRILL_DUPLICATE_HIT`：基于 `0.5 mm` 空间网格 $O(N)$ 检测重合/叠孔（同类别 `warn`）及 PTH/NPTH 同坐标重叠（`error`），不与未匹配 `EXTRA_DRILL_HIT` 重复报警。
  - `DRILL_TOO_CLOSE_TO_EDGE`：检测孔边缘到板框外形距离 `< 0.25 mm` 的爆孔/EQ 风险（自动豁免贴边半孔/邮票孔）。
  - `BOM_LCSC_FORMAT_INVALID`：校验立创物料编号 `Cxxxx` 格式规范（`warn`）。
  - `BOM_QUANTITY_MISMATCH`：校验 BOM 行 `Quantity` 数值与该行列出的位号实际个数是否一致（`error`）。
  - `EMPTY_MASK_LAYER` / `EMPTY_STENCIL_LAYER`：拦截阻焊或钢网文件“存在但为空（0 个开窗）”的静默导出事故（≥3 焊盘阈值避免干扰单焊盘测试）。
- **《出厂签收体检单》免费打样分档与双面 SMT 省钱提示**：
  - 新增嘉立创 **6 层板沉金 `≤50×50mm` 免费打样**档位识别（与 `1–4L ≤100×100mm` 并列提示）。
  - 当双面同时有贴片器件且较少面 `≤5` 颗 SMD 时，自动弹出双面 SMT 省钱提示并悬停列出具体位号。
- **白话中文解释与 AI 根因模板全覆盖**：同步补齐全部 6 项新根因代码的中文卡片、影响说明与修复步骤。

### 修复（Windows 保留端口自动避让与 HTTP 500 引导加固）
- **Windows 系统保留端口自动避让（`WSAEACCES 10013` / `EADDRINUSE 10048`）**：本地伴侣 `jlc-verify-bridge` 默认优先监听 `49635`，遇 WSL2 / Docker / Hyper-V 保留区间或端口冲突时自动切换备用端口池 `39635 / 29635 / 19635 / 49636 / 49637`；再次双击 `.exe` 时若任意候选端口已有实例运行，直接唤起已有桌面小窗，避免重复启动。
- **全链路自动发现**：EasyEDA Pro 扩展、`report.html` 与 MCP Server (`jlc-verify-mcp`) 自动探测运行中的伴侣端口并锁定回环地址（显式指定自定义端口时保持原值不变）。
- **非 JSON `HTTP 500` 引导加固**：当 `eda.sys_ClientUrl.request` 对离线/被拦截请求返回非伴侣 JSON 的 `HTTP 5xx`（如纯文本或 HTML 报错）时，统一归类为伴侣离线/未授权并弹出 3 步引导卡，同时保留真实后端 `{ "ok": false, "error": "..." }` 报错原样透传。

## [0.3.2] - 2026-12-27

### 修复
- **修复「铜皮连通域」核验灯条漏匹配**：完整映射 `net_open` / `net_short`（铜皮断/短路）与 `alignment`（坐标配准），避免检出铜皮缺陷时仍误显绿灯 `✓ 铜皮连通域`，并支持点击灯条准确筛选。
- **修复 ENIG 铭牌 PNG 导出日期与并发安全**：`/health` 摘要补充 `forged_at` 与 `sealed`，移除写死日期回退，并为本地 `enig_badge.json` 读写增加 `RLock` 文件互斥锁。
- **修复新手首次点击顶部菜单无引导问题**：交互式触发「一键导出并校验当前 PCB」前先快速探测 `127.0.0.1:49635`，伴侣未启动时立即打开带下载链接的 3 步引导面板。
- **修复实机 `.evar` 变体组装、并发锁与端口错误误判**：防止无 `.epcb2` 压缩包同路径覆盖 `.evar`、补齐 `POST /locate` / `/clear` 参数校验（非法输入返回 `400`），并修复 Windows `WSAEACCES (10013)` 被误报为“已有实例运行”的问题。

### 新增与体验优化
- **闭环复检对比条（「对比上次校验」）**：重跑同一工程时在体检单直接显示「已修复 / 剩余 / 新增」项数。
- **嘉立创打样前刚需小指标**：体检单补充 `BOM` 缺少立创编号（`Cxxxxxx`）计数、全板最小钻孔孔径与最小环宽提醒。
- **`report.html` 全面升级**：新增 4 层板内电层（`Inner1` / `Inner2`）交互视图、中英文一键切换（默认中文并展示白话解释）以及回环模式下黑油沉金主题实时同步。
- **版本不匹配提醒 & 反馈入口**：检测扩展与本地伴侣版本不一致时自动提示升级；面板与伴侣新增直达 GitHub Issues 的反馈链接及一键「复制诊断」（纯脱敏元数据）。
- **ENIG 铭牌细节打磨**：支持直接粘贴 `https://github.com/用户名` 主页链接自动提取用户名；清理未引用的 `demo-variant-pass.png` 资源（`.eext` 体积缩减约 413 KB）。

## [0.3.1] - 2026-12-23

### 新增
- **创世验板师 · 黑油沉金限定铭牌（ENIG-1K）**：面向前 1,000 位 GitHub Star 支持者提供自愿铸造的唯一编号纪念铭牌（如 `ENIG NO.0023 / 1000 · 永久铭刻 @用户名`），单机单次永久封存不可改绑，支持在面板内一键导出 `880×440` 高清金属铭牌纪念图（`.png`）。
- **黑油沉金（Matte Black + 24K ENIG Gold）限定主题**：铸造后可在面板、本地伴侣桌面小窗与导出双面交互报告（`report.html`）间同步切换哑光黑阻焊 + 24K 沉金微边框 + GPU 流光扫掠外观，并在 `report.html` 页眉显示专属 `✦ ENIG NO.xxxx` 铭牌徽章。
- **零服务器成本 & 严守隐私底线**：仅在你主动输入 GitHub 用户名并点击「铸造铭牌」时，由本地引擎只读查询一次 GitHub 公开 Star 列表并离线写入本机 `%LOCALAPPDATA%\FabVerify\enig_badge.json`；所有校验请求与工程文件继续 100% 本地回环运行，不点 Star 全部核心功能照常免费使用。

### 改进
- 本地伴侣新增 `GET /badge`、`POST /badge/forge`、`POST /badge/theme` 回环接口与 `GET /health` 的 `enig_badge` 状态摘要；扩展新增对应 RPC 接口 `getEnigBadge`、`forgeEnigBadge`、`setEnigTheme`。
- 面板在首次出现零缺陷 `PASS` 体检单时展示克制的一行可选铭牌提示（未铸造且不弹窗打扰）。

## [0.3.0] - 2026-12-22

### 新增
- **《出厂签收体检单》KPI 卡片与 7 维核验灯条**：每次校验（包括 `PASS` 零缺陷通过态）均在面板顶部展示板框尺寸（附嘉立创 `≤100×100mm` 免费打样尺寸提示）、层数与正反面贴片分布、BOM/CPL/DNP 对账统计、过孔/PTH/NPTH/`G85` 槽孔计数、刚体配准残差与校验耗时，并提供可点击过滤的 7 项核验状态灯条。
- **一键打开双面交互叠图 (`report.html`)**：新增本地回环接口 `POST /open-report` 与扩展 RPC `jlc_fab_verify.openInteractiveReport`，在面板顶部一键呼出默认浏览器查看完整暗黑风双面 SVG 与 1-bit 铜皮叠图报告。
- **Windows 无黑框系统托盘常驻模式**：双击 `jlc-verify-bridge.exe` 自动隐藏命令行黑框并驻留右下角托盘（显示 FabVerify 盾牌徽标，支持右键打开状态控制台、`report.html`、复制地址与退出，重复双击自动唤起状态页）。
- **面板未连接引擎新手引导卡**：当本地伴侣未启动或未开启「允许外部交互」时自动展示 3 步引导卡，支持一键复制 GitHub Releases 下载链接、启动命令与一键重检。
- **全新品牌 Logo 与详情页升级**：升级为深蓝科技感 PCB 走线护盾校验徽标（`256×256` RGBA），详情页新增 4 层板真实 1-bit 铜皮叠图与桥接短路局部放大演示图、最新版 `v0.3.0` 实机《出厂签收体检单》截图、顶部菜单与接口一览表及正式上架链接。

### 改进
- 面板窗体默认尺寸优化为 `680×820`，统一用户可见提示前缀为 `FabVerify`，保留所有内部 RPC/Topic/Storage 标识符兼容。
- 伴侣服务状态页（`http://127.0.0.1:49635/`）指引同步更新为 `FabVerify` 中文步骤。

## [0.2.0] - 2026-12-22

### 新增
- **三模式中文验证面板**：支持「一键实检当前 PCB」、「外部生产包（含 `.evar` 变体选择）」与「离线导入 / AI MCP 联动」。
- **白话中文解释卡 & 真实铜皮放大证据图**：内置 43 类根因中文诊断、影响说明与修复步骤，支持在面板内查看裁剪证据图并一键跳转高亮定位 PCB 画布。
- **扩展市场合规与演示资源完善**：调整扩展标识与显示名称为 `FabVerify 制造验证助手`（不含官方前缀）、更新发布者昵称、补充 `README.md` 功能演示 GIF 与实机截图；Logo 分辨率升级至 `256×256`。
- **AI 联动可靠性增强**：支持伴侣服务重启后自动重置事件序号（`bridge_instance_id`）及报告版本（`report_rev`）自动刷新。

### 修复与安全加固
- **严格校验裁剪图路径**：对 `/report/crops/*.png` 路径增加正则白名单校验。
- **确定性打包**：`.eext` 压缩包统一使用 POSIX `create_system = 3`，保证 Windows 与 Linux 构建产物字节一致。
- **实机导出兼容**：修复嘉立创 EDA 专业版实机导出与 `epcb2_source` 实时真值合拼问题。
- **纯只读零写入**：严格不调用任何原理图/PCB 写入 API，所有验证均在本机 `127.0.0.1` 离线完成。

## [0.1.0] - 2026-12-10

### 新增
- 首次发布只读制造验证扩展框架：支持导入 `verify_findings.json` / `agent_report.json` 并在 PCB 画布高亮定位位号、网络与缺陷区域。
- 支持清除画布校验高亮指示标记与连接本地回环 `jlc-verify-bridge` 服务。
