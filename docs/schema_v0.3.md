# 成员B输出字段说明 v0.3

规则版本0.1，实现版本0.3.0。本版本继承`schema_v0.2.md`的全部业务字段与目录契约，只增加疑难连接复核清单；`run_id`、`schema_version`与文件哈希按新实现重新生成。

## 新增文件

`region/review_queue.csv`每行对应一条需要人工复核的有向边。进入条件为下列任一项：

- `method=fallback`；
- 源节点`outdegree>1`，属于分裂分支；
- 目标节点`indegree>1`，属于合并分支。

没有疑难边时文件仍保留表头。生产算法不自动决定物理身份，也不把同一事件族强制解释为唯一轨迹。

|字段|含义|
|---|---|
|review_id|运行内稳定的边复核编号，格式`R-源节点-目标节点`|
|source、target|`nodes.csv`中的源、目标节点编号|
|source_time_utc、target_time_utc|相邻两个3小时UTC时次|
|event_id|两节点属于同一保留事件族时填写，否则留空|
|review_reasons|以分号连接的`fallback_connection`、`split_branch`、`merge_branch`|
|method|生产追踪采用的`overlap`或`fallback`|
|overlap_fraction|交集面积除以两对象较小面积|
|centroid_distance_km|面积加权质心距离|
|nearest_cell_distance_km|两对象最近格点中心距离|
|area_ratio|较小对象面积除以较大对象面积|
|source_indegree、source_outdegree|源节点入度、出度|
|target_indegree、target_outdegree|目标节点入度、出度|
|review_status|B输出固定为`not_reviewed`|
|reviewer、review_decision、review_note|B输出留空，供D在独立审核结果中引用，不应直接改写归档文件|

所有行继续包含共同上下文字段：`run_id`、`schema_version`、`algorithm_version`、`rule_version`、`threshold_mode`、`is_demo`。

## 验证字段增量

- 根目录`validation.json`新增`review_item_count`。
- `region/validation.json`新增`review_items`、`review_fallback_edges`、`review_split_edges`、`review_merge_edges`。
- `verify-only`把`review_queue.csv`纳入文件哈希、清单和跨文件版本校验。

## 复杂人工样例

`tests/test_member_b_complex.py`含两组硬编码预期：

1. 三帧2×2对象每次平移两个经度格，前后无重叠但满足三个fallback门限；期望形成1个事件、2条fallback边和2条待复核记录。
2. 两个2×2对象汇合为2×7对象后再分开；期望保留全部4条边，中间节点入度2、出度2，事件汇总各记录1个合并节点和1个分裂节点，复核清单4行。

这些测试是B模块回归证据，不等于D成员独立生成期望或签署科学验收。
