# VIS-01：全格点诊断与不可变发布

完成日期：2026-11-03。依据 VIS-v1.0 及 vis-00-20261102-v2 冻结合同，已完成 B 诊断产物、只读查询接口、独立验算和发布。页面交互从 VIS-02 接续。

## 固定输入与发布入口

本次仍使用冻结的 10 个历史案例窗和预报 2026110200，未追随生产自动入口换版。每案例 29×29 格，共 9,251 份点位诊断、817 帧、687,097 格点时次。历史目录保留 36 个独立家族身份及 39 个来源事件；跨案例去重不合并不同资料窗。

- 新诊断入口：outputs/member_B_vis_v1/latest.json，状态 verified。
- 不可变 release：outputs/member_B_vis_v1/releases/6d18aeb9db9b6ef04e9770d0f2cca163f8baaebc733aaccd4bd7d3ec51dd8115/。
- manifest SHA-256：8e31770a6481ad151d9d5b6072d49ea937ae9bac42797978166126102a582ae2。
- 106 个产物文件，约 32.53 MB；另有 5 份计算源码快照及 255 项输入引用校验。
- 独立验收回执按内容哈希归档在 outputs/member_B_vis_v1/validations/<run_id>/；latest.validation 精确绑定归档文件，复跑工作区验算不改写归档。

生产预报任务在检查期间自行推进到 2026110218，后台完成时间为 2026-11-03 03:02:45 UTC。本任务只发布新的 VIS 指针，没有回退或重写 config/forecast_active_source.json。新诊断与原页面的生产版本分别管理。

## 每个案例的产物

| 文件 | 内容 |
|---|---|
| context.json | 案例、模式、原始版本、窗口、网格、单位、阈值、规则、来源哈希、截断与证据状态 |
| frames.nc | 全案例时间轴的 u/v、风速、Hs、月阈值、分层有效性、去向/来向、复合状态、格点面积、月份；预报保留 init_time 和 lead_hours |
| membership.nc | event×time×latitude×longitude 的已发布区域事件成员关系；支持多归属和零事件 |
| point_statistics.json | 全部 841 格点的有效数量、风浪统计、全部并列峰时索引、共同超阈比例、合格片段与被拒短段 |
| regional_series.json | 逐时区域风浪峰、共同分析面积和覆盖、共同超阈面积及比例、正式事件并集面积和活动家族数 |
| summary.json | 区域全窗及各事件掩膜内的独立风浪峰，保留所有并列时空位置 |
| events.json | 目录或预报家族身份、原始事件记录、来源窗口关联与 canonical 证据范围 |
| track.geojson / objects.geojson | 真实源定位、已发布逐时事件几何；缺定位不插值，不重新识别区域事件 |

物理值保持原精度。NaN 在 NetCDF 保留，在点位 JSON 查询返回 null。标准差 ddof=0；零样本统计 null；相等阈值计入；缺物理量或阈值先判未知；片段至少 3 个连续 3 小时样本且跨度至少 6h，缺步断段。

面积沿用既有事件定义的 R=6371.0088 km；点选距离仍按冻结合同使用 R=6371 km，两者用途分别注明。

PULASAN 有 3 个家族与 BEBINCA 来源重复。其当前来源窗未独立评估的状态明确保留；canonical_family_association_v2 附原 canonical 窗口证据，并标为 canonical_source_window_only_not_current_case_reassessment。事件身份共享不等于当前窗口的关联结论获得重授。

## 只读接口

src/member_c/vis_reader.py 的 VisData 绑定一个不可变 manifest。初始化只加载小清单，选中案例后才校验、加载该案例全部产物，随后使用同一份已校验内存快照。返回副本，后续新 latest 不会重定向已有实例。

~~~python
from src.member_c.vis_reader import VisData

data = VisData()
context = data.context("history-MUIFA202212")
selection = data.select_point("history-MUIFA202212", lon=125.0, lat=27.0)
point = data.point("history-MUIFA202212",
                   selection["grid_latitude_index"],
                   selection["grid_longitude_index"])
frame = data.frame("history-MUIFA202212", 0)
region = data.regional("history-MUIFA202212")
peaks = data.summary("history-MUIFA202212")
~~~

点选返回点击位置、实际原始格点、索引和距离；域外拒绝，有风无浪时不换点。统计直接读取 B 发布结果，C 不重算峰值、片段和统计。播放时钟、异步请求协议及 UI 面板属于后续任务。

## 验收证据

- tests/test_vis_diagnostics.py、test_vis_reader.py、test_vis_publication.py 共 31 项通过，包含 9 个冻结人工案例、标准风向、缺测、缺步、相等阈值、并列峰、多事件重叠、面积分母、返回副本、哈希损坏及发布失败保留旧指针。
- scripts/check_vis_diagnostics.py 以独立 NumPy 归约与显式时间段枚举，校验全部 9,251 格点及 687,097 格点时次；按哈希读取原始物理 cube、UTC 月基准、目录/家族映射及原事件掩膜。没有调用 build_diagnostics 作为参考。
- scripts/check_vis_reader_integration.py 核对全部 817 帧、44 份完整点序列、精确当前时刻几何、预报起报/时效及跨窗证据范围。
- HINNAMNOR 8/9 月阈值切换通过。
- 真实无浪点 34°N 118°E 保留风值；真实缺阈值点 33.5°N 120.5°E 的 25 帧均未知。
- 预报 2026110200 的 0 正式事件、11 个瞬时共同超阈格点时次保持区分；每帧 3 个共同有效但缺阈值格点。
- 原值与阈值精确比较；描述统计按 1e-10 数值容差；风向对 float64 独立参考使用 1e-4 度绝对容差，原始 float32 风分量角度舍入差在该范围内。

验算记录：outputs/vis_01_audit/validation.json；查询集成及全部性能样本：reader_integration.json；测试日志：unit_tests.log。被正式采用的回执另作内容哈希归档。

## 性能范围

最终发布上进行 3 个独立 Python 进程测量，每进程仅加载 MUIFA，并各做 5 次缓存查询；不清 OS 文件缓存，导入开销单列，可能存在其它审计负载。

| Python 操作 | n | 中位数 | 均值 | 范围 |
|---|---:|---:|---:|---|
| 绑定新发布清单 | 3 | 37.64 ms | 38.14 ms | 36.01–40.77 ms |
| 单案例首次加载 | 3 | 206.61 ms | 208.05 ms | 202.92–214.64 ms |
| 绑定、载入、首次点位合计 | 3 | 246.30 ms | 250.20 ms | 244.53–259.76 ms |
| 缓存点位完整序列查询 | 15 | 3.53 ms | 3.73 ms | 3.12–5.49 ms |
| 缓存帧切片查询 | 15 | 1.92 ms | 2.02 ms | 1.66–2.61 ms |

这些是后端读取/查询时间，不含 Streamlit、曲线绘制、浏览器、WebGL 和网络底图；不能据此宣布暂停、播放或完整页面预算通过，也不与旧 148 轮绑定构造同范围加速比。

## 复核与后续

PowerShell，在项目根目录执行：

~~~powershell
.\.venv-wind\Scripts\python.exe -X utf8 -m unittest tests.test_vis_diagnostics tests.test_vis_reader tests.test_vis_publication -q
.\.venv-wind\Scripts\python.exe -X utf8 scripts/check_vis_diagnostics.py --entry outputs/member_B_vis_v1/releases/6d18aeb9db9b6ef04e9770d0f2cca163f8baaebc733aaccd4bd7d3ec51dd8115/manifest.json --expected-manifest-sha256 8e31770a6481ad151d9d5b6072d49ea937ae9bac42797978166126102a582ae2 --receipt outputs/vis_01_audit/recheck.json
.\.venv-wind\Scripts\python.exe -X utf8 scripts/check_vis_reader_integration.py --entry outputs/member_B_vis_v1/releases/6d18aeb9db9b6ef04e9770d0f2cca163f8baaebc733aaccd4bd7d3ec51dd8115/manifest.json
~~~

重建命令为 python -m src.member_b.vis_publish；先生成候选，经过独立验算后才通过 --adopt / --validation 显式采用新诊断指针。相同输入版本复用已有结果，损坏旧版本会拒绝覆盖。计算源码已归档，源码后续升级时独立验算仍可按归档检查旧发布。

VIS-00 人工表中 NANMADOL 的帧数、结束日已更正为机器冻结清单一直记录的 72 帧、2022-09-22 21 UTC，原冻结快照保留。

VIS-01 完成。下一步 VIS-02 将复用此接口改造持久地图、稳定组件身份、状态及点选协议。历史和单轮预报 UI、风箭头、播放、诊断面板及导出按 VIS-02 至 VIS-08 分别实现。
