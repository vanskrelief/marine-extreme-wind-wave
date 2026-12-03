# 第一阶段现有结果字段说明

> 历史接口：本文仅对应旧 `outputs/event_identification/default` 和 `outputs/point_detection`。2026-09-23 新统一入口采用 `schema_v0.2.md`，新增阈值来源、GeoJSON 和运行身份；请勿混用两个输出目录。

2026-09-23冻结。本文描述当前工作区真实文件接口，不声明输出中已存在schema_version或run_id。识别规则版本为0.1；参数与解释分别见config/event_rules_v0.1.json、事件识别规则_v0.1.md及algorithm_notes.md。

## 1. 文件与对象身份

|文件|对象与用途|
|---|---|
|outputs/event_identification/default/events.json|区域事件族数组；空结果应表示为[]|
|同目录rules.json|本次运行参数快照；区域JSON未内嵌threshold_mode，须随文件读取|
|同目录nodes.csv|全部通过最小格点筛选的逐时对象，含未通过事件寿命过滤的对象|
|同目录edges.csv|全部合格对象连接边，可能涉及未保留的短事件族|
|同目录event_timeseries.csv|保留事件族逐时面积与风浪最大值|
|同目录event_masks.nc|节点标签、保留事件编号、联合有效性|
|outputs/point_detection/point_series.csv|固定点56时次原值、有效性、阈值和联合状态|
|同目录point_events.json|固定点事件数组，与区域事件族不是同一种对象|
|同目录point_series_with_events.csv|原点序列增加point_event_id|

loose、strict、cells2、cells8、radius600、radius1000目录沿用区域文件结构，各目录独立编号。不能凭相同event_id认定跨参数的同一事件。区域ID如BAVI202609-C001，点ID如BAVI202609-P27N125E-001；目前没有点事件与区域事件的显式关联表。

## 2. 通用约定

- JSON采用UTF-8，未知数值用null；CSV采用UTF-8 BOM，缺失数值/未知布尔用空白。读取CSV时须保留未知状态，不把空白转为False。
- UTC字符串为ISO 8601并带Z；北京时间仅展示。点序列time_beijing使用+0800，点事件和区域JSON使用+08:00，均代表同一时区，现有格式尚未统一。
- 坐标为纬度/经度角度，风速m/s，有效波高m，距离km，面积km²。GeoJSON尚未输出，未来坐标顺序必须为[经度,纬度]。
- JSON布尔使用true/false，CSV通常写True/False。数值0、false、null意义不同。
- 不使用end_exclusive、active_hours、span_hours；起止均指首末合格样本，跨度按时间差。
- 事件结果须和同目录参数、原始输入与代码版本共同解读。统一run_id待补，目前以目录及文件哈希区分结果；结果更新应使C缓存失效。

## 3. 区域events.json

根结构为数组。下列字段均为当前事件对象已有字段。

|字段|类型与单位|定义|
|---|---|---|
|event_id|字符串|本参数运行内事件族标识|
|rule_version|字符串|科学规则版本，当前0.1|
|start_utc / end_utc|UTC字符串|首末有合格区域节点的样本时刻，闭合端点|
|start_beijing / end_beijing|带+08:00时间字符串|上述时刻的展示值|
|sampled_span_hours|数值，h|末样本减首样本，不是连续观测时长|
|time_count|整数|事件族不同有效时刻的数量|
|node_count|整数|事件族区域节点总数，分支时可大于time_count|
|max_path_nodes|整数|族内最长连续有向路径节点数|
|association|枚举|associated / unknown / insufficient_evidence，判断次序见算法说明|
|split_nodes / merge_nodes|整数|出度>1 / 入度>1的节点数，不是分支边数|
|left_time_censored / right_time_censored|布尔|是否触及输入时间窗口首/末时次|
|spatial_boundary_touched|布尔|是否有事件格点触及下载矩形外圈|
|invalid_boundary_touched|布尔|是否邻接无效格点，不能区分陆地和缺测|
|union_area_km2|数值，km²|整个事件族全期格点并集的面积|
|maximum_instant_area_km2|数值，km²|所有时次中最大的瞬时格点并集面积|
|wind_peak / wave_peak|数值，m/s或m|保留事件核心内风速/有效波高最大值|
|wind_peak_lat / wind_peak_lon|数值，度|区域风峰对应格点坐标|
|wave_peak_lat / wave_peak_lon|数值，度|区域浪峰对应格点坐标|
|wind_peak_time_utc / wave_peak_time_utc|UTC字符串|各自峰值时刻；并列处理见算法说明|
|climatological_percentile|当前null|尚未计算历史分位，不显示为0%|
|operational_risk|当前null|尚未配置作业风险，不显示为安全|
|source_status|字符串|当前为ERA5T; JMA provisional，保留产品状态|

区域事件没有独立的threshold_mode、storm_id或source_sha256字段。当前试验绝对阈值从配套rules.json读取；单台风信息依案例路径来源解释。不得把未输出的字段当作已有接口。区域输入SHA256当前在识别结果说明.md中，尚未统一到事件元数据。

## 4. nodes.csv与edges.csv

|nodes字段|定义|
|---|---|
|node_id|本运行内整数节点ID，唯一，通常从1连续编号；并非跨运行ID|
|t / time_utc|输入时间轴的零基索引 / 对应UTC时刻|
|cell_count / area_km2|对象格点数 / 球面格点面积和|
|latitude / longitude|面积加权对象质心|
|lat_min / lat_max / lon_min / lon_max|格点中心坐标范围，尚未扩展半格；不能当单元外边界|
|spatial_boundary_touched / invalid_boundary_touched|同区域事件的定义，作用于当前节点|
|track_known|该时刻台风中心经纬度是否可用|
|area_fraction_within_radius|800 km内的格点面积占对象面积比例，0至1；路径未知为空|
|associated_node|路径已知且上项≥0.5时True；路径未知时False须结合track_known解释|
|minimum_center_distance_km|对象最近格点中心至台风中心的球面距离；路径未知为空|
|centroid_center_distance_km|对象质心至台风中心距离；路径未知为空|
|wind_peak / wave_peak|当前节点内峰值，单位m/s、m|
|wind_peak_lat / wind_peak_lon / wave_peak_lat / wave_peak_lon|各峰值格点坐标|
|path_length|以该节点为末端的最长连续路径节点数|
|associated_path_length|以该节点结尾、连续关联节点的最长路径节点数；当前节点不关联则0|
|indegree / outdegree|入边数 / 出边数|
|event_id|所属保留事件族；空白表示该对象所属事件族未通过寿命过滤，不是资料缺测|

|edges字段|定义|
|---|---|
|source / target|父/子node_id；只能连接相邻3小时时次|
|method|overlap或fallback；优先条件通过时记录overlap|
|overlap_fraction|交集面积除以较小对象面积，不是IoU|
|centroid_distance_km|两个对象质心距离|
|nearest_cell_distance_km|两个对象最近格点中心距离|
|area_ratio|较小对象面积/较大对象面积|

只有查询保留事件时才按nodes.event_id过滤边；不能把所有边无条件归给某个保留事件。对象足迹目前从掩膜component_id取得，nodes.csv没有geometry字段。

## 5. event_timeseries.csv与event_masks.nc

逐时CSV：event_id、time_utc、area_km2、wind_peak、wave_peak。每行对应一个保留事件族的一个时次；面积为所有分支格点并集，峰值为该时次并集最大值。这里没有峰值位置，需回查节点或原网格。

NetCDF维度为valid_time、latitude、longitude；component_id是全部合格空间对象的node_id，0表示没有达到最小格点要求的对象；event_number是保留事件整数编号，0表示没有保留事件；joint_valid为联合有效性。0标签不能独自证明无事件，必须结合joint_valid区分无效资料。event_number_mapping属性提供整数编号到event_id的映射，rule_version属性记录规则版本。

## 6. 固定点序列与事件

|point_series.csv字段|定义|
|---|---|
|time_utc / time_beijing|UTC计算时间 / 北京时间展示值|
|latitude / longitude|当前精确选取27°N、125°E，不是最近点插值|
|wind_speed_ms / hs_m|风速与有效波高；无效值不能参与判定|
|wind_threshold_ms / hs_threshold_m|当前样本使用的试验阈值|
|wind_valid / wave_valid / joint_valid|单变量/联合有效性布尔|
|wind_exceed / wave_exceed|对应有效变量是否≥阈值；无效时空白|
|compound_exceed|联合有效且双方≥阈值；资料不足时空白|
|state|neither、wind_only、wave_only、compound、insufficient_data|
|rule_version|0.1|
|point_event_id|仅带事件的CSV增加此列；空白表示不属于保留点事件，可由state继续区分无事件与缺测|

point_events.json根结构为数组；每个事件已有字段如下。

|字段|定义|
|---|---|
|event_id / event_type / rule_version|点事件ID / fixed_point_compound / 0.1|
|latitude / longitude|固定点坐标|
|start_utc / end_utc / start_beijing / end_beijing|首末超阈样本的UTC与北京时间|
|sample_count / sampled_span_hours|该连续段样本数 / 首末样本差；3小时时等于(sample_count-1)×3|
|left_time_censored / right_time_censored|是否触及点序列首末时次|
|preceding_state / following_state|紧邻前后样本的state；序列外用null；不是样本间连续状态|
|threshold_mode|experimental_absolute；旧demo_absolute不再作为当前名称|
|wind_threshold_ms / hs_threshold_m|试验风浪阈值|
|duration_definition|英文说明首末样本跨度不代表连续观测时长|
|source_sha256|输入point_series.csv文件字节的SHA256；不是case_cube的哈希|
|wind_peak / wave_peak|对象：value数值、units单位、times_utc全部并列峰值时刻数组|

点序列的case_cube哈希在series_check.json的source_sha256中。区域峰值是平铺数值，单点峰值是对象；C必须分别读取，不能共用错误的字段访问方式。

## 7. 待实现字段与能力

schema_version、统一run_id、统一来源元数据、统一区域/点事件封装、显式点区关联、GeoJSON及疑难匹配清单仍待实现。本文件只冻结现有字段语义，不添加不存在的数据字段，也不把未来功能记为完成。

climatology_p95仍是待补接口：必须带基准时间段、位置与季节口径、单位及来源；缺基准报错，禁止回退到案例分位。当前生产入口没有完整模式分派，不应声称该报错路径已经实现。

验证边界：当前真实样例有事件；空输入、空对象输出结构、缺路径与复杂分支的完整生产流水线仍需补专门测试。本文约定不等于这些场景已经验收。
