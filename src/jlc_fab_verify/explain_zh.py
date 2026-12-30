"""Beginner-friendly Chinese explanations and fix guides for verified findings."""

from __future__ import annotations

import re
from typing import Any

_MULTIMETER_PROBE_RE = re.compile(r"\(multimeter probe:\s*([^)]+)\)", re.IGNORECASE)

SEVERITY_ZH: dict[str, str] = {
    "fatal": "致命·必须修复",
    "error": "错误·建议修复",
    "warn": "提醒·可评估",
}

TIER_ZH: dict[str, str] = {
    "parity": "交付等价性硬伤",
    "advisory": "参考提示（不阻断打板）",
}

CHECK_NAME_ZH: dict[str, str] = {
    "alignment": "坐标对位",
    "outline_layers": "外形与层",
    "drill": "钻孔",
    "pad_mask": "阻焊开窗",
    "stencil": "钢网",
    "cpl": "贴片坐标",
    "bom_cpl": "BOM/贴片清单",
    "connectivity": "网络连通",
}

ROOT_CAUSE_ZH: dict[str, dict[str, Any]] = {
    "ALIGNMENT_SCALE_MISMATCH": {
        "title": "制造文件缩放比例异常",
        "what": "导出的 Gerber 或钻孔文件尺寸比例与 PCB 设计不一致，整体被放大或缩小了。",
        "impact": "板厂按错误比例做板后，所有元器件焊盘、孔位和外形尺寸都会偏离，导致器件完全装不上去。",
        "fix": [
            "在嘉立创 EDA 专业版点击「导出 → PCB 制板文件 (Gerber)」，确认单位为毫米（mm）且比例为 1:1。",
            "检查是否误勾选了镜像或缩放适配选项，关闭后重新导出全套 Gerber 与钻孔压缩包。",
            "使用新导出的压缩包重新校验，确认比例因子回到 0.999~1.001 范围内。",
        ],
    },
    "ALIGNMENT_RESIDUAL_EXCEEDED": {
        "title": "生产包与当前工程对不上",
        "what": "当前生产包里的外形、孔位与工程设计不能精确重合，疑似混用了不同版本或拼板文件。",
        "impact": "若拿着旧版本或拼板 Gerber 下单，做出来的板子与当前原理图/PCB 不一致，整批报废。",
        "fix": [
            "核对外部生产包或导出文件是否来自当前打开的 PCB 工程与最新版本（避免误选拼板 .epan2）。",
            "不要单独偏移钻孔原点，在嘉立创 EDA 中统一原点重新导出全套 Gerber 与钻孔。",
            "重新校验并确认对位残差不超过 0.050 mm。",
        ],
    },
    "MISSING_COPPER_LAYER": {
        "title": "缺少铜皮信号层文件",
        "what": "导出的 Gerber 压缩包中缺少设计所需的铜皮层（图层：{layers}）。",
        "impact": "板厂收不到该层铜皮数据，做出来的 PCB 会直接少一层走线或电源内电层，电路彻底不通。",
        "fix": [
            "打开嘉立创 EDA「导出 → PCB 制板文件 (Gerber)」，确认顶层、底层及多层板（4/6/8+ 层）的内电层（{layers}）全部勾选。",
            "若无需额外内层，可在「设计 → 图层管理器」确认实际层数设置无误。",
            "重新导出完整 Gerber 压缩包后再运行一次校验。",
        ],
    },
    "MISSING_OUTLINE_GERBER": {
        "title": "缺少板框外形层 (.GKO)",
        "what": "导出的 Gerber 文件里找不到闭合的边框层（BoardOutline / .GKO），或边框内容为空。",
        "impact": "板厂无法识别 PCB 外形切割尺寸和轮廓，订单会被打回审核或切错外形。",
        "fix": [
            "在 PCB 编辑器切换到「边框层（BoardOutline）」，确认板框已绘制且首尾闭合。",
            "在导出 Gerber 对话框中确认勾选了边框层输出，不要手动删除 .GKO 文件。",
            "重新导出 Gerber 压缩包并再次校验。",
        ],
    },
    "BOARD_CUTOUT_MISMATCH": {
        "title": "板内开槽或镂空不一致",
        "what": "Gerber 边框层中的内部挖槽/镂空形状或位置与 PCB 设计不符（图层：{layers}）。",
        "impact": "板卡内部开槽铣错尺寸或漏铣，外壳结构件、按键柱或插座可能卡住无法装配。",
        "fix": [
            "在 PCB 编辑器检查相关开槽（边框层闭合线或非金属化槽孔），确认尺寸与位置正确。",
            "重新导出 Gerber（.GKO）与非金属化钻孔（NPTH）文件，避免导出后手工修改。",
            "导出后重新校验，确认镂空与开槽轮廓完全一致。",
        ],
    },
    "OUTLINE_GEOMETRY_MISMATCH": {
        "title": "板框尺寸或圆角有偏差",
        "what": "导出的边框文件宽高、面积、周长或圆弧轮廓与 PCB 工程设计存在差异。",
        "impact": "板厂铣出来的 PCB 尺寸或倒角与外壳不匹配，可能导致装壳过紧或边缘器件被切伤。",
        "fix": [
            "在 PCB 编辑器检查「边框层」线条是否闭合、有无多余重叠线段或异常圆弧。",
            "导出 Gerber 时使用默认高精度的公制毫米格式（如 4:4 或 4:5）。",
            "重新导出后再运行校验，确认外形尺寸误差在 0.050 mm 以内。",
        ],
    },
    "MISSING_DRILL_FILE": {
        "title": "缺少钻孔文件",
        "what": "生产包里缺少必要的金属化（PTH）或非金属化（NPTH）Excellon 钻孔文件。",
        "impact": "板厂没有钻孔数据就无法打孔，所有插件引脚、过孔或螺丝定位孔都会消失。",
        "fix": [
            "打开嘉立创 EDA「导出 → PCB 制板文件 (Gerber)」选项，确认已开启 PTH 与 NPTH 分开输出钻孔文件。",
            "确认导出时未屏蔽钻孔图层，避免只导出部分图层。",
            "重新导出完整压缩包后再校验。",
        ],
    },
    "PTH_NPTH_CLASS_SWAP": {
        "title": "金属孔与非金属孔搞反",
        "what": "元件 {designators} 的孔在设计中为镀铜/非镀铜，但钻孔文件把孔壁是否镀铜分错了类型。",
        "impact": "若本应导电的金属孔被做成非金属孔，焊盘之间不会导通；反之螺丝孔镀铜可能引起意外短路。",
        "fix": [
            "在 PCB 中选中元件 {designators} 对应焊盘，在右侧属性栏核对「孔镀铜 / 金属化」开关。",
            "重新导出 Gerber 与钻孔，确保 PTH（有铜孔）和 NPTH（无铜孔）不要合并到一个文件里。",
            "导出后重新运行校验确认。",
        ],
    },
    "MISSING_DRILL_HIT": {
        "title": "漏掉了钻孔或过孔",
        "what": "PCB 设计里 {designators}（网络：{net_names}）有孔，但在钻孔文件里找不到对应孔位。",
        "impact": "板子打好孔后该焊盘或过孔没有通孔，插件元件脚插不进去，或上下层信号直接断路。",
        "fix": [
            "在 PCB 编辑器检查 {designators} 焊盘或过孔的「孔径」属性是否大于 0。",
            "导出 Gerber 时勾选全部钻孔与槽孔选项（含 PTH 与 NPTH）。",
            "重新导出后再次运行校验。",
        ],
    },
    "EXTRA_DRILL_HIT": {
        "title": "多出来的钻孔",
        "what": "钻孔文件里有孔，但当前读取的 PCB 设计里找不到对应焊盘或过孔。",
        "impact": "工厂会照钻孔文件打孔，多出的孔可能打断走线或铺铜，造成开路/短路甚至报废。",
        "fix": [
            "点击「在 PCB 中定位」查看该孔位置，确认是否为残留的多余孔或重复过孔。",
            "如果这里其实是正常元件的引脚孔却被误报，请在上方「设计真值路径」选择本地工程目录重新校验。",
            "确认无误后将 Gerber 导出到空白文件夹再重新校验。",
        ],
    },
    "DRILL_DIAMETER_MISMATCH": {
        "title": "钻孔孔径大小不一致",
        "what": "钻孔文件里 {designators} 的孔径尺寸与 PCB 工程设定的孔径不一致。",
        "impact": "孔太小会导致插件排针、Type-C 等元件插不进去；孔太大则焊盘铜环变窄、容易掉焊盘。",
        "fix": [
            "在 PCB 编辑器定位 {designators}，检查焊盘或过孔属性中的「钻孔直径 / 槽孔宽」。",
            "导出 Gerber/钻孔时保持嘉立创 EDA 默认公制毫米（mm）钻孔格式。",
            "重新导出压缩包并再次校验，确认孔径一致。",
        ],
    },
    "DRILL_ANNULAR_RING_VIOLATION": {
        "title": "焊环偏窄（以DRC为准）",
        "what": "{designators}（网络：{net_names}）的孔周边铜环小于参考值 0.075 mm。",
        "impact": "此项属于设计期 DRC 规则参考、不阻断交付等价性结论；若嘉立创 EDA 内置 DRC 已按目标层数规则通过，可直接以 DRC 为准。",
        "fix": [
            "若嘉立创 EDA 内置 DRC 未报错，本条可仅作参考忽略。",
            "如需留更大破孔余量，可增大 {designators} 外径焊盘或适当减小钻孔直径后重新导出。",
        ],
    },
    "DRILL_SLOT_MISMATCH": {
        "title": "长条槽孔形状或方向不对",
        "what": "{designators} 的长条槽孔在钻孔文件里被导成了普通圆孔，或槽长、旋转方向与设计不一致。",
        "impact": "Type-C 接口外壳脚、大功率插座等扁引脚会卡住插不进板子，无法焊接固定。",
        "fix": [
            "在 PCB 中检查 {designators} 槽孔焊盘的「槽长」与「孔旋转角度」属性。",
            "导出 Gerber/钻孔时保持默认的 G85 槽孔输出格式，不要禁用槽孔输出。",
            "重新导出生产包并再次运行校验。",
        ],
    },
    "DRILL_POSITION_OFFSET": {
        "title": "钻孔位置发生偏移",
        "what": "钻孔文件中 {designators} 的孔心坐标相对 PCB 焊盘中心偏移超出了允许公差。",
        "impact": "打出来的孔歪在焊盘边缘，不仅元件引脚难对齐，还会剪断焊盘连接引发虚焊或断路。",
        "fix": [
            "在嘉立创 EDA 检查钻孔原点设置，确保 Gerber 与钻孔使用完全相同的板框/工程原点。",
            "重新统一导出 Gerber 与 Excellon 钻孔，不要分别在不同状态下多次导出覆盖。",
            "重新校验确认孔位对齐。",
        ],
    },
    "DRILL_DUPLICATE_HIT": {
        "title": "钻孔重叠或重复打孔",
        "what": "同一坐标上检测到多个重合的钻孔（或金属孔 PTH 与非金属孔 NPTH 重叠）。",
        "impact": "数控钻机在同一位置反复下钻极易断钻头、把孔壁打毛甚至引发板厂审单 EQ 暂停。",
        "fix": [
            "点击「在 PCB 中定位」检查该坐标是否叠放了重复过孔、重复焊盘或同时存在金属孔与非金属孔。",
            "删除多余重合孔位或将 PTH/NPTH 分开摆放后，重新导出钻孔文件并再次校验。",
        ],
    },
    "DRILL_TOO_CLOSE_TO_EDGE": {
        "title": "孔距板边近（参考DRC）",
        "what": "{designators} 的孔边缘到板框外形距离小于参考值 0.25 mm。",
        "impact": "此项与设计期 DRC / 板厂铣边工艺规则有关、不阻断交付等价性结论；不同孔型与 V 割工艺要求不同，请以嘉立创 DRC 及审单要求为准。",
        "fix": [
            "若为邮票孔/工艺边或嘉立创 DRC 已确认通过，可忽略此提示。",
            "否则建议将对应过孔或焊盘向板内适当挪动至 ≥0.25 mm 后重新导出。",
        ],
    },
    "DRILL_OTHER": {
        "title": "钻孔参数存在偏差",
        "what": "钻孔文件与 {designators}（图层：{layers}）的设计钻孔规格存在其它差异。",
        "impact": "可能导致孔径、孔位或孔类型不符合设计要求，影响插装或电气连接。",
        "fix": [
            "点击「在 PCB 中定位」检查 {designators} 的焊盘及钻孔属性。",
            "重新导出完整 Gerber 与钻孔压缩包并再次校验。",
        ],
    },
    "MISSING_MASK_LAYER": {
        "title": "缺少阻焊绿油层文件",
        "what": "导出的 Gerber 文件缺少阻焊开窗层（{layers}），板厂看不到哪些焊盘需要露铜。",
        "impact": "如果不提供阻焊层，整块板子的焊盘可能会被绿油全盖死（无法上锡）或全裸露（容易短路）。",
        "fix": [
            "打开嘉立创 EDA「导出 → PCB 制板文件 (Gerber)」，确认勾选顶层阻焊（.GTS）与底层阻焊（.GBS）。",
            "重新导出完整 Gerber 压缩包后再运行校验。",
        ],
    },
    "EMPTY_MASK_LAYER": {
        "title": "阻焊层文件为空（0 个开窗）",
        "what": "{layers} 层的阻焊 Gerber 文件在压缩包里存在，但里面没有任何焊盘开窗图形。",
        "impact": "板厂会按空阻焊层处理，导致该面所有焊盘被绿油完全盖死、彻底无法上锡焊接。",
        "fix": [
            "打开嘉立创 EDA「导出 → PCB 制板文件 (Gerber)」，检查阻焊层导出设置与焊盘阻焊扩展规则。",
            "重新导出完整 Gerber 压缩包，并再次校验确认阻焊开窗数正常。",
        ],
    },
    "PAD_TENTED_NO_MASK_OPENING": {
        "title": "焊盘被绿油盖死了",
        "what": "{designators} 在 {layers} 层的铜焊盘没有对应的阻焊开窗，焊盘会被油墨完全盖住。",
        "impact": "绿油盖住焊盘铜面后完全吃不上锡，贴片或手焊都会彻底虚焊、元件粘不住。（若该焊盘为刻意设计的盖油测试点，可忽略此项。）",
        "fix": [
            "在 PCB 中定位 {designators}，检查右侧属性或封装库里的「阻焊扩展」规则（避免设成极大负值或取消开窗）。",
            "若手工在阻焊层覆盖了多边形，请调整阻焊图形让铜焊盘正常露铜；若是有意盖油，请忽略。",
            "重新导出 Gerber 并校验确认所有焊接焊盘均已开窗。",
        ],
    },
    "MASK_BRIDGE_OVER_OPENING": {
        "title": "相邻焊盘阻焊连成一片",
        "what": "{designators}（{layers}）相邻引脚间的阻焊开窗合并成了一整块，失去了绿油阻焊桥。",
        "impact": "细间距芯片引脚之间没有绿油阻隔，回流焊或热风枪焊接时极易发生连锡短路。",
        "fix": [
            "在「设计 → PCB 设计规则 → 阻焊扩展」适当减小细间距芯片 {designators} 的阻焊扩展值。",
            "如使用手动开窗框，改为逐引脚独立开窗并保留引脚间的阻焊油墨条。",
            "重新导出 Gerber 后再次校验。",
        ],
    },
    "MASK_ENCROACHMENT": {
        "title": "阻焊开窗偏小侵蚀焊盘",
        "what": "{designators}（{layers}）的阻焊开窗比铜焊盘还小，油墨压到了有效焊接铜面上。",
        "impact": "有效上锡面积缩小，焊接强度变差，小阻容件立碑或 QFN 焊盘吃锡不足风险升高。",
        "fix": [
            "选中 {designators} 或在 PCB 规则中将「阻焊扩展」设置为合适正值（例如 +0.05 mm）。",
            "重新导出 Gerber（.GTS/.GBS）后再运行校验。",
        ],
    },
    "MASK_OFFSET": {
        "title": "阻焊开窗中心跑偏",
        "what": "{designators}（{layers}）的阻焊开窗中心位置相对铜焊盘中心发生了偏移。",
        "impact": "会导致焊盘一边被绿油盖住、另一边露太多铜甚至露出旁边走线，影响焊接或引发短路。",
        "fix": [
            "打开 {designators} 所属封装检查焊盘与自定义阻焊图形是否同心对齐。",
            "修改封装或更新 PCB 封装后，重新导出 Gerber 并再次校验。",
        ],
    },
    "PAD_MASK_OTHER": {
        "title": "阻焊开窗与焊盘不匹配",
        "what": "{designators}（{layers}）的阻焊层开窗与设计铜焊盘存在偏差。",
        "impact": "可能引起焊盘露铜异常、局部盖油或焊盘间绿油保护不足。",
        "fix": [
            "在 PCB 中定位 {designators}，开启阻焊层显示检查开窗轮廓与铜焊盘的对应关系。",
            "调整后重新导出 Gerber 再校验。",
        ],
    },
    "MISSING_STENCIL_LAYER": {
        "title": "缺少贴片钢网层文件",
        "what": "电路板上有表贴焊盘，但生产包里缺少钢网锡膏层文件（{layers}）。",
        "impact": "如果交由 SMT 厂贴片或自己开钢网，工厂无法为该面器件印刷锡膏，导致无法贴片。",
        "fix": [
            "在「导出 → PCB 制板文件 (Gerber)」设置中确保勾选顶层锡膏（.GTP）与底层锡膏（.GBP）。",
            "重新导出 Gerber 压缩包后再校验。",
        ],
    },
    "EMPTY_STENCIL_LAYER": {
        "title": "钢网层文件为空（0 个开口）",
        "what": "{layers} 层的锡膏钢网 Gerber 文件在压缩包里存在，但没有任何贴片开窗数据。",
        "impact": "SMT 厂或自开钢网时该面所有表贴焊盘都刷不到锡膏，回流焊后会整面空焊。",
        "fix": [
            "检查嘉立创 EDA 导出 Gerber 设置及 {layers} 层 SMD 焊盘的「助焊（锡膏）扩展」开关。",
            "重新导出 Gerber（.GTP/.GBP）后再次运行校验。",
        ],
    },
    "MISSING_STENCIL_OPENING": {
        "title": "贴片焊盘漏开钢网孔",
        "what": "{designators} 在 {layers} 层的表贴（SMD）焊盘没有对应的钢网锡膏开窗。",
        "impact": "SMT 刷锡膏时这个焊盘上面一点锡膏都不会有，回流焊后直接空焊脱落。",
        "fix": [
            "在 PCB 中选中 {designators} 对应焊盘，检查右侧属性栏「助焊（锡膏）扩展」或是否被误关闭了锡膏层输出。",
            "检查封装库并更新到 PCB 后，重新导出 Gerber 并再次校验。",
        ],
    },
    "UNEXPECTED_STENCIL_OPENING": {
        "title": "禁用钢网的焊盘意外开了钢网孔",
        "what": "{designators}（{layers}）在 PCB 设计中已关闭助焊/钢网输出，但导出的钢网 Gerber 中仍出现了开窗。",
        "impact": "金手指、测试点或免刷锡膏区域会被误刷锡膏，回流焊后可能残留焊锡、影响接触或造成虚接/短路。",
        "fix": [
            "在 PCB 中检查 {designators} 焊盘属性是否已关闭锡膏输出，并确认顶/底层锡膏层没有多余的自定义填充图形。",
            "重新导出 Gerber 文件并再次校验。",
        ],
    },
    "STENCIL_OVERHANG": {
        "title": "钢网开窗比焊盘还大",
        "what": "{designators}（{layers}）的钢网开窗边界超出了铜焊盘范围。",
        "impact": "印刷时锡膏会挤到焊盘外面的绿油上，过回流焊时容易产生锡珠或与相邻引脚连锡短路。",
        "fix": [
            "在 PCB 或封装编辑器里缩小 {designators} 的「助焊扩展 / 钢网缩进」（通常设为 0 mm 或轻微负缩进）。",
            "重新导出 Gerber 文件并再次校验。",
        ],
    },
    "STENCIL_OFFSET": {
        "title": "钢网开窗位置偏了",
        "what": "{designators}（{layers}）的钢网锡膏开窗中心相对铜焊盘中心有偏移。",
        "impact": "锡膏刷歪在焊盘边缘，容易把小器件拉偏、立碑或引起相邻引脚桥连短路。",
        "fix": [
            "检查 {designators} 封装中是否存在手工错位的自定义助焊层图形。",
            "修正封装或属性后重新导出 Gerber 并再次校验。",
        ],
    },
    "STENCIL_AREA_RATIO": {
        "title": "钢网面积比偏离（参考）",
        "what": "{designators}（{layers}）的钢网开窗面积与铜焊盘面积比例不在 60%–115% 经验区间内。",
        "impact": "属于焊接工艺经验参考；若您刻意给 QFN 散热焊盘、密脚或防立碑器件做了缩窗/网格分窗，完全可以忽略。",
        "fix": [
            "确属散热焊盘网格分窗或防立碑刻意缩窗时，请直接忽略。",
            "若为无意缩窗，可在封装属性中调整 {designators} 的「助焊（锡膏）扩展」值后重新导出。",
        ],
    },
    "STENCIL_OTHER": {
        "title": "钢网层参数有偏差",
        "what": "{designators}（{layers}）的钢网锡膏开窗与设计焊盘存在其它不一致。",
        "impact": "可能影响 SMT 刷锡膏的锡量均匀性与焊接良率。",
        "fix": [
            "在 PCB 中定位 {designators} 并打开顶/底层锡膏层核对钢网开窗效果。",
            "调整后重新导出 Gerber 再次校验。",
        ],
    },
    "CPL_DUPLICATE_ROW": {
        "title": "贴片坐标表里位号重复",
        "what": "贴片坐标（PickAndPlace）文件里，同一个位号 {designators} 出现了不止一次。",
        "impact": "SMT 贴片机会在同一位置尝试贴两次元件或直接报错停机，造成撞件或产线暂停。",
        "fix": [
            "在原理图/PCB 中使用「工具 → 编号检查」查找重复位号 {designators} 并修复唯一性。",
            "重新直接导出贴片坐标文件（不要把新数据追加进旧文件），然后再次校验。",
        ],
    },
    "CPL_SIDE_MISMATCH": {
        "title": "贴片坐标正反面不对",
        "what": "{designators} 在贴片坐标（CPL）里标注的板面（顶面/底面）与 PCB 实际摆放面相反。",
        "impact": "SMT 机器会把元件贴到错误的一面甚至镜像反贴，芯片极性错乱且无法装上焊盘。",
        "fix": [
            "在 PCB 中确认 {designators} 所在面（顶层 Top 还是底层 Bottom）是否符合设计本意。",
            "导出贴片坐标文件时使用嘉立创 EDA 默认设置（不要错误修改镜像导出选项），然后重新校验。",
        ],
    },
    "CPL_POSITION_OFFSET": {
        "title": "贴片吸取坐标点位偏移",
        "what": "{designators}（{layers}）在贴片坐标文件里的 X/Y 贴装中心与 PCB 封装中心不吻合。",
        "impact": "贴片机吸嘴会把器件放歪甚至斜着压在焊盘外面，导致偏位、立碑或短接相邻焊盘。",
        "fix": [
            "核对 {designators} 的封装原点是否设在器件本体几何中心（而非 1 号引脚中心）。",
            "如为手工编辑过坐标 CSV，请直接在嘉立创 EDA「导出 → 贴片坐标文件」重新导出后校验。",
        ],
    },
    "CPL_ROTATION_MISMATCH": {
        "title": "贴片角度方向算错了",
        "what": "{designators}（{layers}）在贴片坐标里的旋转角度与 PCB 旋转角不匹配。",
        "impact": "贴片机贴上去后芯片、二极管、LED 或插座的方向旋转错误（例如反了 90°/180°），上电直接烧片或全部虚焊。",
        "fix": [
            "在 PCB 中检查 {designators} 的旋转角及库内器件零度方向是否符合嘉立创 SMT 规范。",
            "直接在嘉立创 EDA 重新导出最新贴片坐标（CPL）文件（勿手工篡改角度列），并在 SMT 下单预览图核对方向。",
            "使用新导出的生产包重新运行校验。",
        ],
    },
    "CPL_OTHER": {
        "title": "贴片坐标信息不一致",
        "what": "{designators}（{layers}）在贴片坐标文件与 PCB 工程真值之间存在差异。",
        "impact": "SMT 贴装时可能出现位置或角度异常，建议在下单预览阶段仔细确认。",
        "fix": [
            "点击「在 PCB 中定位」检查 {designators} 的正反面、坐标中心及旋转角属性。",
            "在嘉立创 EDA「导出 → 贴片坐标文件」重新导出最新的 CSV/表格后再次校验。",
        ],
    },
    "DNP_VARIANT_LEAK_CPL": {
        "title": "不贴片的元件漏进了坐标表",
        "what": "当前装配变体「{variant}」已设定 {designators} 为不焊接（DNP），但贴片坐标文件仍保留了它。",
        "impact": "工厂会误以为这个位置还要贴片，结果多贴上不该安装的器件，甚至引起电路功能故障。",
        "fix": [
            "导出前先在嘉立创 EDA 左上角切换当前装配变体为「{variant}」。",
            "确认 {designators} 在变体中已设置不贴装后，重新导出贴片坐标文件并再次校验。",
        ],
    },
    "DNP_VARIANT_LEAK_BOM": {
        "title": "不贴片的元件漏进了 BOM",
        "what": "当前装配变体「{variant}」已设定 {designators} 为不安装（DNP），但 BOM 清单里仍包含它。",
        "impact": "SMT 配料时会多买这个物料，或者因为坐标表没有但 BOM 有而卡在审单环节。",
        "fix": [
            "导出 BOM 前确认当前装配变体已切换为「{variant}」，且 {designators} 的「加入 BOM」属性为否。",
            "重新导出 BOM 表格后使用同一变体名再次运行校验。",
        ],
    },
    "BOM_MISSING_COMPONENT": {
        "title": "BOM 清单漏掉了元件",
        "what": "装配变体「{variant}」里本应焊接的元件 {designators}，在导出的 BOM 表格里找不到。",
        "impact": "工厂配单采购和 SMT 贴片时会漏发这颗料，板子收到后该位置空焊缺件，功能不完整。",
        "fix": [
            "在原理图中找到 {designators}，检查属性栏「加入 BOM」是否为「是」，且元器件编号有效。",
            "确认原理图已更新同步到 PCB，且导出 BOM 时选对了装配变体「{variant}」，重新导出后再校验。",
        ],
    },
    "CPL_MISSING_COMPONENT": {
        "title": "贴片坐标漏掉了元件",
        "what": "装配变体「{variant}」中需要贴装的元件 {designators}，在导出的贴片坐标（CPL）里缺失。",
        "impact": "SMT 贴片机不知道这个器件贴在哪里，最终成品板上这个位置会空着没贴芯片。",
        "fix": [
            "检查 {designators} 在原理图/PCB 中是否启用了「转到 PCB = 是」且存在有效的贴片封装。",
            "从嘉立创 EDA PCB 界面重新导出贴片坐标文件后再校验。",
        ],
    },
    "BOM_LCSC_MISMATCH": {
        "title": "BOM 器件立创编号不匹配",
        "what": "{designators} 在 BOM 表中的立创商城编号（C 码）为空或与原理图器件库信息不一致。",
        "impact": "SMT 审单配料时无法自动锁定准确物料，可能买错型号/封装，或延误交期需要人工沟通确认。",
        "fix": [
            "在嘉立创 EDA 原理图或「器件管理器」里为 {designators} 绑定正确的立创商城编号（Cxxxxxx）。",
            "更新后重新导出 BOM 表格并再次校验。",
        ],
    },
    "BOM_LCSC_FORMAT_INVALID": {
        "title": "立创物料编号（C 码）格式异常",
        "what": "{designators} 在 BOM 中的立创编号不符合规范格式（应为 C 开头加至少 4 位数字，如 C25804）。",
        "impact": "嘉立创 SMT 下单系统无法自动识别并匹配物料，会导致配单失败或需要人工逐个改单。",
        "fix": [
            "在原理图或「器件管理器」检查 {designators} 的 Supplier Part / 立创商城编号字段，修正为标准 Cxxxx 编号。",
            "重新导出 BOM 表格后再运行一次校验。",
        ],
    },
    "BOM_SAME_LCSC_CONFLICT": {
        "title": "同一立创编号对应了不同参数或封装",
        "what": "器件 {designators} 在 BOM 中填了相同的立创 C 码，但它们的阻容类别、封装尺寸或标称值互相冲突。",
        "impact": "通常是复制元件后忘了改立创编号！SMT 贴片厂会按同一个 C 码全部贴成同一种料，导致参数严重贴错甚至烧板。",
        "fix": [
            "在原理图或「器件管理器」逐一核对 {designators} 的实际值、封装与 Supplier Part（立创编号）。",
            "为不同规格器件分别重新绑定正确的 Cxxxx 编号，重新导出 BOM 并再次校验。",
        ],
    },
    "BOM_QUANTITY_MISMATCH": {
        "title": "BOM 数量列与位号个数对不上",
        "what": "BOM 表格中 {designators} 所在行的「Quantity / 数量」数值与该行列出的位号实际个数不一致。",
        "impact": "人工修改表格后常见此错误，SMT 厂可能按错误数量多买或漏贴器件，导致整板缺件。",
        "fix": [
            "打开 BOM 文件核对 {designators} 所在行的位号列表与 Quantity 数量列。",
            "建议回到嘉立创 EDA（当前装配变体「{variant}」）直接重新导出 BOM 并再次校验。",
        ],
    },
    "BOM_DUPLICATE_ROW": {
        "title": "BOM 清单里位号重复出现",
        "what": "BOM 表格中的多个行重复列出了同一个位号 {designators}。",
        "impact": "SMT 审单系统解析 BOM 时会报冲突或重复算料，影响下单审核与配料数量。",
        "fix": [
            "在原理图中使用「工具 → 编号 / 检查 DRC」排查重复位号 {designators}。",
            "修复后重新导出 BOM 表格并再次校验。",
        ],
    },
    "BOM_CPL_EXTRA_COMPONENT": {
        "title": "BOM/坐标多出工程里没有的元件",
        "what": "BOM 或贴片坐标文件里包含了 {designators}，但在当前工程「{variant}」设计真值里查不到它。",
        "impact": "工厂按旧清单采购或贴装不存在的位号，轻则卡单报错，重则贴到错的位置造成返工。",
        "fix": [
            "检查是否把旧版本原理图导出的 BOM/坐标与新版 PCB 混在了一起，或切换错了装配变体。",
            "回到当前最新工程统一重新导出全套 BOM、坐标与 Gerber 再校验。",
        ],
    },
    "BOM_CPL_OTHER": {
        "title": "BOM 与坐标表内容不一致",
        "what": "{designators} 在装配变体「{variant}」下的 BOM 与贴片坐标清单存在匹配差异。",
        "impact": "可能引起 SMT 下单配料失败或人工改单风险。",
        "fix": [
            "检查 {designators} 在原理图与 PCB 中的「加入 BOM / 转到 PCB / 变体装配」属性是否一致。",
            "回到当前装配变体「{variant}」同时重新导出 BOM 与贴片坐标文件后再校验。",
        ],
    },
    "COPPER_NET_OPEN": {
        "title": "铜皮或网络物理断开（开路）",
        "what": "按真实铜皮光栅连通计算，网络 {net_names} 在 {designators}（图层：{layers}）附近断成了多段不相连的铜皮。",
        "impact": "虽然原理图连着线，但做出来的板子铜皮并未接通（常见于内层负片花焊盘断开或忘重建铺铜），电路肯定不工作。",
        "fix": [
            "按坐标定位到 {layers} 层查看网络 {net_names} 的走线、过孔连接或内电层热焊盘（花焊盘）连通情况。",
            "在嘉立创 EDA 中按「Shift+B」重建全部铺铜，并运行「设计 → 检查 DRC」查看是否有未连接飞线。",
            "补全走线或过孔并重新导出 Gerber 后再次校验。",
        ],
    },
    "COPPER_NET_SHORT": {
        "title": "不同网络铜皮粘连短路",
        "what": "真实铜皮光栅检测到网络 {net_names} 在 {layers} 层发生物理碰触桥接，短接在了一起。",
        "impact": "不同信号线或电源与地直接导通短路！板子通电轻则功能失效，重则瞬间烧毁电源或主控芯片。",
        "fix": [
            "点击「在 PCB 中定位」查看红色放大图位置，检查 {layers} 层上 {net_names} 的走线、焊盘或铺铜是否靠太近。",
            "拉开铜皮/走线安全间距、删掉多余短接铜条，按「Shift+B」重建铺铜并运行「设计 → 检查 DRC」。",
            "重新导出 Gerber + 钻孔压缩包并再次校验，确保 0 短路。",
        ],
    },
    "UNKNOWN": {
        "title": "发现制造一致性偏差",
        "what": "生产文件在 {designators}（网络：{net_names}，图层：{layers}）处与工程设计真值存在差异。",
        "impact": "具体风险请展开下方“技术细节”核对实际值与期望值，建议修正后再发板。",
        "fix": [
            "点击「在 PCB 中定位」到对应坐标查看图元属性。",
            "确认原理图、PCB、铺铜与导出设置无误后，重新导出全套文件并再次校验。",
        ],
    },
}


def _safe_replace_tokens(
    template: str,
    *,
    designators: str,
    net_names: str,
    layers: str,
    variant: str,
) -> str:
    return (
        template.replace("{designators}", designators)
        .replace("{net_names}", net_names)
        .replace("{layers}", layers)
        .replace("{variant}", variant)
    )


def explain_finding_zh(
    finding: dict[str, Any],
    root_cause_code: str,
    variant: str = "default",
) -> dict[str, Any]:
    """Build beginner-friendly Chinese explanation fields for an enriched finding."""
    rcc = str(root_cause_code or "UNKNOWN").strip() or "UNKNOWN"
    tpl = ROOT_CAUSE_ZH.get(rcc) or ROOT_CAUSE_ZH["UNKNOWN"]

    designators_list = [str(d) for d in (finding.get("designators") or []) if d]
    net_list = [str(n) for n in (finding.get("net_names") or []) if n]
    raw_layer = finding.get("layer")
    designators = ", ".join(designators_list) if designators_list else "相关元件"
    net_names = ", ".join(net_list) if net_list else "相关网络"
    layers = str(raw_layer) if raw_layer else "相关图层"
    variant_str = str(variant or "default").strip() or "default"

    sev = str(finding.get("severity") or "error").strip().lower()
    zh_severity = SEVERITY_ZH.get(sev, sev)

    fix_steps = [
        _safe_replace_tokens(
            str(step),
            designators=designators,
            net_names=net_names,
            layers=layers,
            variant=variant_str,
        )
        for step in (tpl.get("fix") or [])
    ]
    probe_m = _MULTIMETER_PROBE_RE.search(str(finding.get("actual") or ""))
    if probe_m:
        probe_pair = probe_m.group(1).strip()
        fix_steps.append(f"万用表蜂鸣档实测建议：表笔搭接 {probe_pair} 可直接验证物理通断。")

    return {
        "zh_title": _safe_replace_tokens(
            str(tpl["title"]),
            designators=designators,
            net_names=net_names,
            layers=layers,
            variant=variant_str,
        ),
        "zh_what": _safe_replace_tokens(
            str(tpl["what"]),
            designators=designators,
            net_names=net_names,
            layers=layers,
            variant=variant_str,
        ),
        "zh_impact": _safe_replace_tokens(
            str(tpl["impact"]),
            designators=designators,
            net_names=net_names,
            layers=layers,
            variant=variant_str,
        ),
        "zh_fix_steps": fix_steps,
        "zh_severity": zh_severity,
    }


def build_zh_summary(
    counts: dict[str, Any],
    *,
    degraded_checks: list[dict[str, Any]] | None = None,
    advisory_count: int = 0,
) -> str:
    """Build a concise Chinese summary line for the Bridge/panel header."""
    fatal = int(counts.get("fatal", 0))
    error = int(counts.get("error", 0))
    warn = int(counts.get("warn", 0))
    total = int(counts.get("total", fatal + error + warn))
    parity_total = max(0, total - int(advisory_count))
    if total == 0:
        if any("truth_incomplete_footprints" in str(dc.get("fallback_applied") or "") for dc in (degraded_checks or [])):
            return "基础检查全部通过（因缺少封装焊盘，部分检查已跳过）。"
        return "交付等价性核验全部通过，未发现制造偏差。"
    if fatal > 0:
        adv_note = f"（另有 {advisory_count} 项参考提示）" if advisory_count > 0 else ""
        return f"发现 {total} 个问题：致命 {fatal} / 错误 {error} / 提醒 {warn}{adv_note}，请先处理“致命”项。"
    if error > 0:
        adv_note = f"（另有 {advisory_count} 项参考提示）" if advisory_count > 0 else ""
        return f"发现 {total} 个问题：致命 {fatal} / 错误 {error} / 提醒 {warn}{adv_note}，建议修复“错误”项后下单。"
    if advisory_count > 0 and parity_total == 0:
        return f"交付等价性核验通过（0 阻塞偏差）；另有 {advisory_count} 项工艺/DRC/下单参考提示（不阻断打板）。"
    if advisory_count > 0:
        return f"无阻塞错误；有 {parity_total} 项交付提醒、{advisory_count} 项参考提示，请按需复核。"
    return f"发现 {total} 个提醒项（无致命或错误项），请核对后再下单。"
