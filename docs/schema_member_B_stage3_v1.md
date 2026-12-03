# 成员 B 第三阶段规则与接口 v1.0.0

本文件与 `config/member_b_stage3_contract_v1.json` 共同构成第 1 步冻结契约。状态是 **接口已定义，算法尚未实现**，不是预报分析发布包。后续步骤按此实现；改变字段含义、支持域、时窗、规则或身份生成方法必须升版，不能覆盖已发布结果。

## 1. 输入绑定与字段映射

固定读取 A 的 `outputs/member_A_stage3/final_four_cycle_replay/releases/b126b7a9a9227714/manifest.json`，SHA-256 见配置。不得跟随可变 `latest.json` 自动换输入。四轮顺序为 2026092606、2026092612、2026092618、2026092700。目录条目虽相邻，也须按真实起报时间判断间隔。

先验证发布清单，再验证其 10 个交付文件及 332 个来源引用；单轮只接受 complete 且 manifest/cube 哈希一致的输入。所有路径相对项目根目录，哈希对文件原始字节计算。立方体显式使用 h5netcdf 读取。

| B 内部字段 | A 实际来源 | 类型与含义 |
|---|---|---|
| source_id / cycle_id | four_cycles.json 同名字段 | 非空字符串；cycle_id 不是处理版本 |
| init_time | init_time_utc；同时对照 cube.init_time | UTC 时间 |
| valid_time_start/end | valid_time_start_utc/end_utc | UTC 时间 |
| lead_hours | cube.lead_hours | 唯一递增整数数组 0,3,…,72；四轮表只有 lead_count |
| valid_time | cube.valid_time | 必须等于 init_time + lead_hours |
| cube / manifest 引用 | *_path、*_sha256 | 文件引用；不能只存循环编号 |
| input_contract_version | A 输入契约 contract_version | 由锁定契约读取，不臆造四轮表字段 |
| ready_at / provider_published_at | 对应 *_utc 及状态字段 | 可空时间；未知不等于起报时间 |

原变量 u10、v10、u10_speed、hs 和 wind_valid、wave_valid、joint_valid 全部保留。适配后维度为 valid_time × latitude × longitude，lead_hours 是 valid_time 上的坐标，init_time 为标量。网格为北纬 34→20、东经 118→132、0.5°，全域 29×29；不裁成 A 的探索框。坐标允许明确重排，不插值；风速标准单位 m/s，浪高 m，输入 `m s**-1` 按等价单位规范化，不改数值。无穷值、负浪高、时间重复或坐标不一致应拒绝。

## 2. 事件规则与缺资料语义

新规则版本 `forecast-compound-p95-v1.0.0`；现有历史规则 0.1 不变。继承 >= 比较、四邻域、至少 4 格点、相邻时次追踪、旧重叠/距离连接门限、至少 3 个连续节点及跨度至少 6 小时。完整数值已复制到机器配置并由验证脚本核对与旧规则一致。事件跨度仍为末时刻减首时刻。

正式预报事件使用逐格点月 P95，按每个 UTC valid_time 的月份选择。不是预报窗口内部 P95，不是联合 95% 分位，也不代表重现期。不得回退到 17.2 m/s、4 m 或邻月阈值。

分别输出风阈值有效、浪阈值有效、风可分析、浪可分析和共同可分析掩膜：风可分析 = wind_valid AND wind_threshold_valid；浪同理；analysis_valid = joint_valid AND 两种阈值有效。共同事件只在 analysis_valid 上判断风浪同时超阈；单变量超阈各用自己的可分析掩膜。阈值须正且有限，月份与网格匹配。

四轮每个时次联合有效 694 格点，其中 3 个缺浪阈值，预计共同可分析 691 格点；这是本冻结输入的核对事实，不应硬编码进适配器。完整格点统计与逐时覆盖率必须输出。未知格点不填零、不标为未超阈；如保存布尔超阈掩膜，必须同时保存对应可分析掩膜。事件接触域边或不可分析区域时保留截断标记。未知时次不跨接、不解释成消失。

缺整月基准时，该月气候识别不可用，物理量与目标活动规则仍可计算。旧历史入口的严格阈值校验保持不变，预报入口单独适配。四轮均在 9 月；未来跨月轮需要另行校验，不能以本次核对宣称跨月功能已实现。

## 3. 台风关联与身份

先识别风浪事件，再关联路径；允许零事件、多个事件、多个候选台风和未知关联。当前包的 202626 只是候选背景，不自动赋给所有事件。关联采用现有 800 km 半径、至少 50% 对象面积、至少连续 3 个关联节点规则；仅表述时空关联。

第一版路径按相同有效时间精确取点，缺时刻为 unknown，不插值、不外推。仅使用该轮显式引用的报文，不暗中补用较晚报文。该限制可能使关联覆盖不完整，须报告已知时次比例；改变采样方式须版本化。

回放模式固定为 retrospective_four_cycle_comparison。JMA issued_at 晚于对应起报时间，不能视为起报瞬间已知。事后比较可以引用当时发布的报文，但缺历史本地入库证据，不能声称复现实时系统。若未来设置 as_of_time，须过滤 issued_at，系统持有状态仍需 received_at 证据；事后最佳路径不得用于当时回放。

storm_id、event_version_id、forecast_family_id 和轮内 event_id 分开。event_version_id 由 run_id 与确定性轮内编号生成；run_id 锁定输入、配置、代码和环境。跨轮家族映射单独版本化，分裂合并保留所有关系边，补档不静默重编号既有发布。

## 4. 跨轮比较

先用绝对有效时间交集，再取逐格点共同可分析支持域。相邻两轮与四轮整体窗口分开标识。四轮共同窗口为 2026-09-27T00:00:00Z 至 2026-09-29T06:00:00Z，19 个样本、跨度 54 小时。全轮指标不得混入共同窗口趋势。

时空 IoU 按球面格点面积加权，交并均只计算共同支持域；零并集返回 null/status，不填 0 或 1。峰时并列时保留全部时刻，代表时间取最早 UTC；风峰浪峰分别保留地点。变化量为新减旧，峰时差为新减旧，正值表示推迟。范围差分区分共同、旧独有、新独有和未知。

允许未匹配，输出分裂、合并、歧义与待复核边。候选评分参数、最低匹配分数和稳定性门限留待第 5—7 步形成专门版本，未冻结前不得发布正式匹配或稳定性标签。方案中的示例权重和稳定性数字不视为已验证参数。稳定性只表示一致性。

## 5. B 输出最小字段（后续实现遵守）

所有表必须携带 schema_version、run_id、规则/算法版本和来源引用；时间 JSON 为带 Z 的 ISO UTC 字符串，缺数值用 null + status/reason。JSON 禁止 NaN/Infinity；CSV 是同一结果的镜像，不能绕过 manifest。以下是最低字段集合，可添加非破坏性字段。

| 结果对象 | 必备字段 |
|---|---|
| run manifest | status, run_id, schema_version, algorithm_version, rule_version, config_ref, input_package_ref, source_refs, files[{path,sha256}], environment |
| cycle | source_id, cycle_id, init_time, lead_hours, valid_times, cube_ref, manifest_ref, baseline_refs, data_status, analysis_status, coverage_by_time |
| event | event_version_id, cycle_id, local_event_id, start_utc, end_utc, sampled_span_hours, wind_peak, wave_peak, maximum_instant_area_km2, footprint_ref, mask_ref, boundary_flags, association_status, association_evidence, quality_flags |
| peak | value, unit, latitude, longitude, time_utc, times_utc, evidence_refs |
| match edge | old_event_version_id, new_event_version_id, mapping_version, forecast_family_id, match_status, relation_type, score, score_components, window_id, support_coverage, needs_review, reason |
| revision | old/new_event_version_id, window_id, common_valid_times, support_definition, support_coverage, metric, unit, old_value, new_value, delta, status, evidence_refs |
| target sample | target_id, target_version, cycle_id, valid_time, lead_hours, wind_ms, hs_m, rule_id, rule_version, state, triggered_variables, data_coverage, evidence_refs |
| target window | target_id, cycle_id, window_start, window_end, estimated_duration_hours, state, triggered_rules, left_censored, right_censored, interval_method, evidence_refs |
| area sample | target_id, cycle_id, valid_time, represented_area_km2, joint_valid_area_km2, rule_decidable_area_km2, triggered_area_km2, exceedance_fraction, coverage_fraction, state, evidence_refs |
| evidence | evidence_id, path, sha256, field_or_json_pointer, cycle_id, valid_time, grid_indices_or_target_id, unit |
| review item | review_id, subject_ids, reason, evidence_refs, status=not_reviewed |

掩膜以 NetCDF 保存，逐时几何以 GeoJSON 保存，坐标 [longitude,latitude]；面积不是经纬度平面面积。数据状态、分析状态、匹配状态、变化状态、台风关联状态分列，不能用一个“消失”标签代替。空事件数组是有效结果，但必须配合 analysis_status，不能掩盖分析不可用。

## 6. 目标规则与时窗

目标沿用锁定的 A GeoJSON：27°N、125°E 点和 12 格点演示区。点精确取格点；区按中心入多边形取代表格点并使用球面面积权重。它们不是实际资产，点不代表整个作业区。活动规则独立于事件检测；第 8 步发布明确 demo_only 的阈值配置，第 9 步冻结区域触发条件，本步不提供可执行业务阈值。

OR 规则：任一已知量超限即 triggered；全部必需量有效且均不超限才 not_triggered；否则 insufficient_information。同时保留风浪各自缺测信息。区域超限面积占比 = 已知触发面积 / 规则可判定面积；覆盖率 = 规则可判定面积 / 代表区域面积，同时另报风浪共同有效率。OR 已知超限、另一变量缺测时，规则可判定但气象资料不完整。零分母为 null。区域整体状态须由后续显式区域规则决定。

第 i 个样本代表 [t_i,t_i+1)，末端 +72h 只作样本，不增加未来三小时；25 样本最多表示 24 区间、72 小时。未知中断连续时窗，按任务窗口裁剪，保留左右截断标记。事件 sampled_span 与活动 estimated_duration 不能混用。

## 7. 发布与复核

后续数值发布到 outputs/member_B_stage3 的不可变 run 目录，成功完成核验才更新 latest；失败保留诊断，不更新入口。C 只读取同一完整清单下的计算结果，不自行重算峰值、匹配或时窗。人工审核单独保存，不能改写 B 数字。第 1 步的 verification.json 仅证明所列输入检查通过，不证明后续算法、GRIB 重新解码或科学验收已完成。

复核命令：

```powershell
.\.venv-wind\Scripts\python.exe -m src.member_b.verify_stage3_contract
```

需要另存报告时加 `--output outputs/member_B_stage3/step1/verification.json`。脚本不访问网络，不运行事件识别，不更新 A 或 B 的 latest。
