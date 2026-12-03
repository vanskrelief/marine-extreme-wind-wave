# 成员 B 第二阶段输出字段契约 v1.0

入口为 `outputs/member_B_stage2/handoff_v1/index.json`，其 `manifest.path` 和 `manifest.sha256` 指向完整交付清单。路径均相对项目根目录；SHA-256 对原始文件字节计算。`handoff_schema_version=1.0`，源 B 主运行 `schema_version=0.3`、`algorithm_version=0.3.0`、`rule_version=0.1`，事件目录 `catalog_schema_version=1.0`，特征 `feature_schema_version=1.0`，相似排序 `similarity-v1.0`。各版本不能互相替代。

## 清单与读取关系

`manifest.json` 顶层含 `status`、各层版本、`scope`、`event_unit`、三个计数字段、`cases` 和一组 `{path,sha256}` 文件引用。`cases[]` 含 `case_id`、`run_id`、`threshold_mode`、`baseline_id`、原运行/算法/规则版本、事件数、`run_directory` 及配置、原 manifest、分位结果、特征 JSON/CSV 的哈希引用。`event_catalog` 是 C 的事件列表来源，`similarity_results` 是相似查询来源；`event_catalog_csv` 适于人工检查，不能绕过 JSON 与清单校验。`source_delivery_catalog` 和 `run_plan` 用于追溯 A 输入与运行配置。C 可用 `src.member_c.stage2_reader.load_stage2()` 在读取前统一校验。

## 事件与分位字段

`catalog.events[]` 每行是一条去重后的**区域风浪事件族**。稳定 `catalog_id` 根据规范化事件格点、规则、阈值模式、基准计算；`source_members[]` 保留来源，`canonical_source_event_id`/`canonical_source_run_id` 指主来源。`case_ids`、`storm_ids`、`threshold_mode`、`baseline_id`、`rule_version`、`case_coverage` 和 `path_quality_by_case` 用来追溯背景。固定点事件仅在每案例 `event_features.json` 与主运行中展示，不单列为目录事件族。

`wind_peak` 和 `wave_peak` 分别含 `value`、`unit`、`latitude`、`longitude`、`time_utc`、全部并列 `times_utc`、`month`、`baseline_id`、`sample_count`、`count_less_or_equal`、`empirical_percentile`、`query_status`。风分位在**风峰自己的格点和 UTC 月份**查询，浪分位在**浪峰自己的格点和 UTC 月份**查询；定义为 `100 × 历史有效样本中小于等于峰值的个数 / 历史有效样本数`。若无有效历史样本，`query_status=no_valid_historical_samples`，三个数值字段为 `null`，页面不能把它显示为 0 分位。并列峰保留全部时间，代表时间取最早的 UTC 时刻。

`start_utc`/`end_utc` 与 `sampled_span_hours` 描述采样事件跨度；`maximum_instant_area_km2` 是最大逐时球面格点面积；`common_exceedance_sample_count` 为共同超阈的采样时次数。`split_node_count`、`merge_node_count` 是事件图分支/合并记录。`time_boundary_status`、`time_boundary_flags`、`needs_window_extension` 表示窗口边缘截断；截断跨度不能解释为完整生命周期。`quality.status`/`quality.flags` 应随主数字显示。

`association_status` 与 `association_evidence` 是时空关联证据，**不是因果归因**。`no_source_fix` 时刻为路径未知；梅花有 23、贝碧嘉有 17 个该状态的案例时次，不能补造路径或把未知说成无关联。`path_quality_by_case` 记录源路径质量。仅同一目标格点且同一分析窗口定义 `same_point_peak_lag`；区域风峰与浪峰可以在不同格点，其时间差不能当作同点峰时差。

## 相似结果字段

`similarity_results.results[]` 以 `query_catalog_id` 对应目录事件。`query_*` 字段提供查询事件原值和质量，`excluded_candidates[]` 给出每个被筛事件的 `reasons`，包括自身 `self`；筛选顺序先海域格网、气象季节、规则、阈值和质量。`ranked_candidates[]` 含 `rank`、`distance`、候选目录 ID/来源、质量，以及四项 `feature_comparison`：`query_value`、`candidate_value`、`candidate_minus_query`、`development_scale`、`normalized_difference`、`weight`、`weighted_squared_contribution`。距离为加权平方和开方；同距离按 `catalog_id` 排序。标准化尺度只取冻结的 3 个开发事件，由 `similarity_calibration` 引用和哈希锁定。`catalog_coverage` 明列三案例窗口、年份/月/季节/海域；`is_complete_historical_catalog=false`。空候选是有效查询结果，应显示筛除原因和覆盖，不应显示“完全没有相似风浪事件”。
