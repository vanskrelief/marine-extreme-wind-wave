# 第三阶段 B→C 冻结交付与接入说明

本交付汇集成员 B 第 1—9 步已验证结果。入口为 `outputs/member_B_stage3/handoff/latest.json`；只读取该指针指向的完整发布，不扫描各步骤目录拼接最新文件。

## 1. 包结构与校验

发布目录包含 `manifest.json`、`index.json`、`provenance.json`、`delivery_summary.json`、本说明 `README.md`、标准库读取器 `reader.py`，以及 `artifacts/` 和 `contracts/`。

- `artifacts/events`：第四步四轮识别结果，包含各轮 JSON、CSV、GeoJSON 和 `event_masks.nc`。NetCDF 包含预报风浪字段、原有效掩膜、气候阈值和事件标签，可直接供曲线与地图读取。
- `artifacts/matching`：第六步匹配、家族映射、候选证据、复核队列和共同支持域。
- `artifacts/revisions`：第七步共同窗口修订、固定四轮趋势和稳定性。
- `artifacts/point`：第八步点位活动状态及时间窗。
- `artifacts/area`：第九步区域面积、覆盖率、活动状态及时间窗。
- `contracts`：从源清单引用中收集的版本化配置和第一步接口快照。

上述成果按原字节复制，保留各步骤自己的 run_id。外层 handoff run_id 表示这一套结果的组合身份，不能替换事件版本或家族映射版本。

`index.entries` 以“section/文件相对路径”为键，保存包内路径及 SHA256。`index.sections` 给出五个源发布。`index.source_map` 将原项目文件路径映射到包内副本，解决旧证据路径重定位。`provenance.json` 保存收集到的源文件引用及随包／外部状态；原始 GRIB、历史基准和早期归档不会全部复制进交付包。

接收者应从受信任的 latest 指针校验 manifest 哈希，再验证全部包内文件。manifest 是完整性清单，不是数字签名。直接打开独立 manifest 可以核验内部完整性，但仍需从可信渠道确认它属于期望版本。

## 2. C 端最小读取示例

读取器仅依赖 Python 标准库，不导入 xarray、SciPy 或任何 B 数值算法。可使用项目模块，也可直接复制包内 reader.py。目录整体复制到其他位置后仍可读取数值成果。

```python
from src.member_b.stage3_handoff_reader import Handoff

b = Handoff("outputs/member_B_stage3/handoff/latest.json")
cycles = b.entry("events/cycle_catalog.json")
families = b.entry("matching/family_mapping.json")
revisions = b.entry("revisions/adjacent_revisions.json")
point = b.entry("point/point_windows.json")
area = b.entry("area/area_windows.json")

# 读取证据时必须提供“包含该引用的文件”的包内路径。
owner = b.index["entries"]["area/area_samples.json"]["path"]
sample = b.entry("area/area_samples.json")[0]
evidence = b.evidence(sample["evidence_refs"][0], owner)
# evidence["value"] 为该 JSON Pointer 指向的已校验格点明细。

# 地图/曲线场只需读取冻结快照；path() 每次重新核对该文件哈希。
nc = b.path("artifacts/events/cycles/2026092606/event_masks.nc")
# 如需读取 NetCDF，再由 C 的 xarray/h5netcdf 环境打开 nc。
```

独立校验可运行 `python reader.py manifest.json`。项目复现命令：

```powershell
.venv-wind\Scripts\python.exe -m src.member_b.publish_stage3_handoff
.venv-wind\Scripts\python.exe -m src.member_b.stage3_handoff_reader outputs/member_B_stage3/handoff/latest.json
.venv-wind\Scripts\python.exe -m unittest discover -s tests -p 'test_member_b*.py' -v
```

读取器拒绝缺文件、哈希错误、混合身份、未列入清单文件、路径越界和符号链接。`resolve(ref, owner)` 对已打包引用返回 `bundled`；对外部档案返回 `external_archive_required`，不会静默访问本机其他目录。`evidence()` 可进一步解析 JSON Pointer 并验证 evidence_id。源 NetCDF 的变量列表和格点索引是取证定位，不是 JSON Pointer，按变量名和索引读取即可。

## 3. 页面对象及字段口径

| 页面用途 | 入口键 | C 的职责 |
|---|---|---|
| 轮次选择 | `events/cycle_catalog.json` | 保留起报时间与有效时间两条轴 |
| 单轮事件 | `events/cycles/<cycle>/events.json` | 显示原质量标记、关联状态与独立峰值位置 |
| 事件地图 | `events/cycles/<cycle>/objects.geojson`、`event_masks.nc` | 只筛选与渲染，保留来源和网格 |
| 跨轮事件身份 | `matching/family_mapping.json`、`matches.json` | 用映射覆盖展示家族，不改原事件文件 |
| 相邻修订 | `revisions/adjacent_revisions.json` | 明示每对共同窗口和正负号 |
| 四轮趋势与稳定性 | `revisions/fixed_window_trends.json` | 使用固定四轮窗口，显示信息不足和质量标记 |
| 演示点 | `point/point_samples.json`、`point_windows.json` | 展示三态、物理量和时间窗 |
| 演示区 | `area/area_samples.json`、`area_windows.json` | 同时展示超限比例、覆盖率、区域状态 |
| 区域网格证据 | `area/representative_grid.json`、`area_cells.json` | 使用已输出单元几何和球面面积 |
| 复核 | `matching/review_queue.json`及单轮 `review_queue.json` | 新建独立人工记录，不能改 B 数值 |

CSV 是 JSON 的摘要镜像，完整证据以 JSON 为准。任何 null 都须配合 status/reason 显示，不补零。不同子结果表沿用原 schema；外层统一索引解决发现与版本绑定，不伪装成所有子表已经具有同一字段结构。

## 4. 冻结结果与解释边界

- 四轮起报为 2026092606、2026092612、2026092618、2026092700，各一条事件版本，三条接受的主延续关系，合为一个家族。storm_id、event_version_id、forecast_family_id 不可互换。
- 前三轮台风关联信息不足，第四轮满足已冻结的时空关联规则；不能把家族一致当成所有轮次关联已确认。
- 固定四轮共同窗口为 2026-09-27 00 至 09-29 06 UTC，19 个样本、首末跨度 54 h。最新三轮波高峰值极差约0.521 m、峰时跨度6 h，因此“尚未稳定”；稳定性是一致性试行规则，不是准确率。
- 点位规则为风速≥10 m/s 或浪高≥2 m；四轮固定点均未触发，不能改写成“可以作业”。
- 区域共12格、约33194.886 km²。区域规则覆盖率≥80%，以至少25%总代表面积触发为门槛，未知面积使用上下界保守判断。展示超限比例的分母为规则可判定面积，触发规则的分母为总代表面积，两者不能混用。
- 共同54 h任务窗口四轮区域触发分别54、51、54、54 h，资料覆盖率均100%，仅指该演示区。
- 活动窗口使用左样本代表下一半开区间，25样本只表示24区间、最多72 h。末端样本不能再延长3 h。区域规则与气候P95事件独立。

本交付为事后四轮真实预报对照。缺历史本地接收时间证据，不能宣称已证明实时回放；单轮质量标记包括空间／分析边界、时间截断和路径覆盖不足。缺月阈值不能回退，工程阈值没有完成业务确认或科学标定。演示点、演示区不是真实资产。C 只格式化和展示，不能重算匹配、峰值、超限时间窗或去除这些限定。

## 5. 复核与后续工作

读取当前队列为空不等于人工批准。审核记录必须另存 reviewer、reviewed_at、decision、comment、被审核 handoff run_id 和事件／比较／影响结果标识；新预报版本不能自动继承旧批准。可添加简报模板，但每个数字应引用包内字段及证据。

发布器先调用已冻结算法链的核验入口，再逐字节复制和校验，检查事件—家族—活动背景引用完整性。发布失败不会更新 latest，同一输入、代码和规则复用同一交付身份。最终回归统计、迁移读取、篡改阻断和发布复用结果记录在项目 `outputs/member_B_stage3/handoff/verification.json`，该验证报告独立于不可变数值发布。

本次完成 B 的数值交付与 C 接口说明；C 的页面接入、人工审核界面与简报生成尚待 C 实现，本次没有向其他对话发送消息或修改页面。
