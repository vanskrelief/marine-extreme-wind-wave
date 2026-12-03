# 成员B统一运行与交接

2026-09-24：科学规则0.1，实现0.3.0，输出schema 0.3。已完成阈值模式接口、逐时对象GeoJSON、统一运行版本、疑难连接复核清单与复杂追踪回归样例。默认仍为风速≥17.2 m/s且有效波高≥4 m，其余时空规则不变。

## 运行

在项目根目录的PowerShell中执行：

```powershell
.\.venv-wind\Scripts\python.exe -m pip install -r requirements/legacy/requirements-member-b.txt
.\.venv-wind\Scripts\python.exe -m src.member_b.run_member_b
.\.venv-wind\Scripts\python.exe -m unittest discover -s tests -v
```

输入路径和科学参数见config/event_rules_v0.1.json。四个旧脚本的命令入口现在都调用完整统一流程，无须依次运行。旧输出及旧交付压缩包是历史快照。

成功结果位于outputs/member_B_runs/<run_id>，latest.json仅指向完整且通过核验的版本。C成员按该指针定位后，整组读取同一目录。使用以下命令核验交付（将占位目录替换为实际目录）：

```powershell
.\.venv-wind\Scripts\python.exe -m src.member_b.run_member_b --verify-only outputs/member_B_runs/<run_id>
```

## 两种阈值

- experimental_absolute：默认实验绝对阈值，配置中设置两个正数；不代表气候极端或作业风险等级。
- climatology_p95：读取外部NetCDF的逐格点P95阈值；没有基准直接报错，不使用本次台风窗口分位数，也不回退成绝对阈值。

```powershell
.\.venv-wind\Scripts\python.exe -m src.member_b.run_member_b --threshold-mode climatology_p95 --baseline data\processed\era5\climatology_2001_2020\baselines\era5clim-2001_2020-3h-0p5-calendar_month-m07-v1-r01\thresholds.nc
```

成员 A 现已交付 **2001—2020 年真实 7 月基准**，文件为 `data/processed/era5/climatology_2001_2020/baselines/era5clim-2001_2020-3h-0p5-calendar_month-m07-v1-r01/thresholds.nc`，`is_demo=0`。仅覆盖 7 月；对其他月份的案例，接口会因月坐标缺失而拒绝使用。接口交接记录见 `data/processed/era5/climatology_2001_2020/成员A至B_7月基准接口交接.md`。此前的人工基准测试仍须显式使用 `--allow-demo-baseline`，不能代替真实基准。

基准使用h5netcdf可读NetCDF；要求：

|项目|契约|
|---|---|
|变量|wind_threshold_ms（units="m/s"）、hs_threshold_m（units="m"）|
|空间|latitude、longitude一维坐标与案例完全相同；允许坐标重排，不自动插值|
|月基准|seasonality="calendar_month"；变量维度month,latitude,longitude；month为唯一1—12整数，覆盖案例涉及月份；按每个UTC时刻所属月份选择|
|全年基准|seasonality="year_round"；变量维度latitude,longitude；明确未作季节分组|
|全局属性|baseline_id、source、reference_start、reference_end、seasonality、quantile=0.95、sample_interval_hours=3、variable_statistic="instantaneous"、wind_variable="u10_speed"、wave_variable="hs"、is_demo=0或1|
|日期|无时区日期YYYY-MM-DD，跨度至少730天，结束日期早于案例首日。730天仅为接口防误用下限，不能证明气候代表性|
|有效性|阈值为正有限值；NaN只允许出现在联合无效格点，不得使有效观测被悄悄丢弃|

实际基准还需人工审查资料来源、样本量、缺测处理、季节划分和分位数计算方法。风与浪各自P95共同超阈，不等于联合95%分位或某一重现期。

## 文件与版本

完整字段增量见schema_v0.3.md。run_id由有效配置、输入和基准文件哈希、代码哈希及运行环境共同生成；相同身份复跑验证并复用，变化产生新目录。manifest记录产物SHA-256；verify-only同时检查文件清单、哈希与跨文件运行上下文。

失败运行保留.pending目录及failure.json供排错，不更新latest.json。图件也属于同一清单；请不要只复制events.json而遗漏阈值来源、清单和字段说明。

GeoJSON每个Feature对应一个逐时对象，由实际格点单元边界合并，保留孔洞、不平滑。经纬度顺序为[longitude, latitude]；几何采用Polygon或MultiPolygon，遵循[RFC 7946](https://www.rfc-editor.org/rfc/rfc7946)。它不是台风风圈或整个生命周期的单个包络。面积统计仍采用球面网格面积，不能直接使用经纬度平面面积充当km²。

## 验证与边界

17项unittest通过：模式/基准校验、跨月阈值、孔洞和多多边形、空事件与全缺测、失败发布、版本复用与篡改拒绝、真实案例回归，以及无重叠平移、汇合后再分开的复杂追踪样例。真实案例保持1个区域事件族、1个固定点事件；34个逐时对象全部输出足迹，其中33个属于保留事件。测试还逐格核对GeoJSON覆盖，并独立按球面边界复算面积。

`region/review_queue.csv`列出所有fallback连接、分裂边和合并边，保存连接指标、原因和节点度数。生产运行只写`review_status=not_reviewed`；D成员应在独立文件中给出审核结论，避免改写受manifest哈希保护的B输出。当前巴威案例没有上述疑难边，因此清单为0行；复杂样例分别验证2条fallback边和4条汇合/分裂歧义边。

这些是实现和回归检查，不替代D成员的独立科学验收。当前输入是历史案例资料，不是实时预报接入；没有新增业务预警或台风路径预测能力。

## 第二阶段 B→C 交付（2026-09-27）

三案例的运行配置、冻结版本、派生结果及只读交付入口见 [第二阶段字段契约](schema_member_B_stage2_v1.md)、[运行配置](../config/member_b_stage2/README.md)、[C 接入说明](README_member_C_stage2.md)。本节的原始 B 运行 `schema_version=0.3` 未改动；第二阶段交付清单为独立 `handoff_schema_version=1.0`。旧 `outputs/member_B_runs/latest.json` 仍是第一阶段页面入口，不代表三案例目录。

从项目根目录发布并复核交付：

```powershell
.\.venv-wind\Scripts\python.exe -m src.member_b.publish_stage2_handoff
.\.venv-wind\Scripts\python.exe -m src.member_b.publish_stage2_handoff --verify-only
.\.venv-wind\Scripts\python.exe -m unittest discover -s tests
```

发布器校验 A 交付目录、三次 B 主运行及其完整 manifest、清单引用的派生文件哈希、阈值基准 ID、目录去重身份、相似排序覆盖与冻结尺度版本。当前回归集 39 项通过；三次 P95 主运行也分别通过原 `run_member_b --verify-only`。该校验确认文件完整性和内部一致性，不能替代对事件科学解释的独立验收。
