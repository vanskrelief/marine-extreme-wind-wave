# 成员 B 第二阶段运行配置 v1

唯一案例输入索引为 `data/processed/era5/candidate_cases/delivery_catalog.json`。`run_plan.json` 锁定该文件及规则模板 SHA-256，并列出三次 `climatology_p95` 运行和一次 BAVI 的绝对阈值对照。三份 `*_p95.json` 是各案例传给既有 B 主流程的配置；7 月 BAVI 选 7 月基准，9 月梅花和贝碧嘉选同一版 9 月基准。不要通过目录中的 `latest.json` 猜测交付版本；最终版本由 `outputs/member_B_stage2/handoff_v1/manifest.json` 的 `run_id` 固定。

|案例|P95 主运行 ID|基准月份|固定点事件数|
|---|---|---:|---:|
|BAVI202609|`b-18f6f8aca2e1924022b20a65`|7|1|
|MUIFA202212|`b-9a16f7f989abd62e57a1d108`|9|1|
|BEBINCA202413|`b-9e7ee913e2da69d0d7c68867`|9|0|

排序配置 `config/member_b_similarity_v1.json` 为 `similarity-v1.0`：开发目录中的 3 个合格事件决定四项标准化尺度与等权重；BAVI 属 7 月，没有同季合格候选。结果只对当前目录排序，距离不是概率或业务预警阈值。

在项目根目录执行完整性检查：

```powershell
.\.venv-wind\Scripts\python.exe -m src.member_b.run_member_b --verify-only outputs/member_B_stage2/BAVI202609/climatology_p95/b-18f6f8aca2e1924022b20a65
.\.venv-wind\Scripts\python.exe -m src.member_b.run_member_b --verify-only outputs/member_B_stage2/MUIFA202212/climatology_p95/b-9a16f7f989abd62e57a1d108
.\.venv-wind\Scripts\python.exe -m src.member_b.run_member_b --verify-only outputs/member_B_stage2/BEBINCA202413/climatology_p95/b-9e7ee913e2da69d0d7c68867
.\.venv-wind\Scripts\python.exe -m src.member_b.publish_stage2_handoff --verify-only
```

如需重算，顺序为 `prepare_stage2_cases` → 三案例 `run_member_b` → `enrich_peak_percentiles` → `extract_event_features` → `build_event_catalog` → `similar_events` → `publish_stage2_handoff`。重算造成任何受保护文件变化时，原交付版本会拒绝校验，应在新版本目录发布，而不是覆盖当前冻结结果。具体命令参数查看各模块 `--help`。
