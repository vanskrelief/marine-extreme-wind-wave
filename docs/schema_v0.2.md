# 成员B输出字段说明 v0.2

规则版本0.1，实现版本0.2.0。旧业务字段的定义沿用schema_v0.1.md；本文件定义新目录及接口增量，以此作为C成员的新接入依据。

## 共同上下文

run_id标识一次可复现运行；schema_version="0.2"、algorithm_version="0.2.0"、rule_version="0.1"分别标识字段、实现、科学规则；threshold_mode为experimental_absolute或climatology_p95；is_demo表示是否使用人工测试基准。JSON为布尔，NetCDF为0/1，CSV为True/False。

业务event_id只在本次运行内解释；跨文件关联必须同时核对run_id。不得把不同阈值版本中的同名事件自动视为同一物理事件。

## 目录契约

以下路径均相对于outputs/member_B_runs/<run_id>/。

|文件|内容|
|---|---|
|manifest.json|共同上下文、status=complete、身份identity、来源路径与SHA-256、创建时间、全部产物哈希|
|config.json|本次有效配置与_run上下文；P95模式删除未使用的绝对阈值参数|
|thresholds.json|共同上下文与metadata阈值来源；P95包含基准ID、时期、季节性与哈希|
|thresholds.nc|与案例一致的valid_time,latitude,longitude阈值场；变量wind_threshold_ms、hs_threshold_m|
|validation.json|共同上下文、区域/单点事件数、对象数与检查状态；独立团队验收标记为false|
|region/events.json|区域事件族数组，增加上下文、event_type、storm_id、threshold_reference及association_scope|
|region/nodes.csv|所有通过面积筛选的逐时对象，增加上下文及event_id；未达事件寿命的对象event_id为空|
|region/edges.csv|全部合格连接边及共同上下文，可能包括未保留事件的边|
|region/objects.geojson|全部逐时对象足迹；必须用retained_event筛选保留事件|
|region/rules.json|规则快照及_run上下文|
|region/validation.json|区域检查结果、上下文、足迹检查数量|
|region/*.nc|逐时对象/事件标签与上下文属性，具体文件以manifest清单为准|
|point/point_series.csv|单点时序、有效性、联合状态及共同上下文，含每个时次实际阈值|
|point/point_events.json|单点事件数组及共同上下文；P95引用逐时阈值，不伪装为单个恒定阈值|
|point/*|图件与说明文件均纳入manifest清单|

空事件JSON为[]，GeoJSON为features=[]，CSV仍保留完整表头。未知字段保持null或CSV空值，不以0代表缺测。

## GeoJSON

FeatureCollection顶层包含共同上下文。每个Feature.id为run_id加节点ID，properties保留节点统计字段并增加共同上下文、object_id、event_id、retained_event和centroid。centroid为[经度,纬度]；event_id=null表示该对象未进入保留事件。

geometry按中心±0.25°的真实单元边界合并；保留内环，外环逆时针、内环顺时针。bbox是几何外包框而非中心点范围。完整生命周期的union_area_km2仍是事件格点并集的球面面积；逐时Feature的面积不能直接相加作为生命周期面积。

阈值来源相对路径以所在JSON目录解释，例如region/events.json中的../thresholds.json。实际逐格点阈值在根目录thresholds.nc。详细基准输入要求见README_member_B.md。
