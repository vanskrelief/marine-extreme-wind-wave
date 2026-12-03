# 成员 A 第二阶段数据口径 v1

状态：第 1 步已固定口径；第 2 步完成 2020 年 7 月试下载；第 3 步已下载并核查 **2001—2020 年各年 7 月**的风浪资料；第 4 步已发布真实 **7 月基准** `era5clim-2001_2020-3h-0p5-calendar_month-m07-v1-r01`；第 5 步已按 B 现有接口完成交接，见 `data/processed/era5/climatology_2001_2020/成员A至B_7月基准接口交接.md`。第 6 步已选定两例 9 月候选并准备手工下载清单与统一处理程序，见 `data/processed/era5/candidate_cases/成员A第六步_手工下载与候选案例说明.md`；**9 月原始数据尚待用户下载，9 月真实基准和新增案例尚未完成**。逐年 7 月原始统计见 `data/raw/era5/climatology_2001_2020/july_coverage_2001_2020.csv`，基准证据见发布目录的 `manifest.json`。机器可读参数见 `config/member_a_climatology_contract_v1.json`。本文件约束成员 A 的历史气候基准；后续改动需发布新版本，不直接改写已发布的数据结果。

## 1. 研究区域和采样口径

| 项目 | 固定口径 |
|---|---|
| 研究区域 | 20–34°N、118–132°E；下载请求按北、西、南、东 `[34, 118, 20, 132]` |
| 共同网格 | 纬度 34.0→20.0°N，降序；经度 118.0→132.0°E，升序；间距均为 0.5°，共 29×29 格点 |
| 目标坐标 | 以现有 `data/processed/era5/bavi_2026/case_cube.nc` 的经纬度坐标为准；按坐标匹配，不凭数组下标拼接 |
| 时间 | UTC，00、03、06、09、12、15、18、21 时；瞬时值，每 3 小时一个样本 |
| 基准期 | 2001-01-01 至 2020-12-31，首尾均包含；先交付 7 月，再按案例需要扩展月份 |
| 分组 | 每个格点、每个日历月分别汇集基准期内**全部天气**的有效样本；不只取台风时段，不先算逐年分位再平均 |
| 风 | ERA5 10 m `u10`、`v10`，在共同网格精确选取两个分量后计算 `u10_speed = sqrt(u10² + v10²)`，单位 m/s |
| 浪 | ERA5 风浪与涌浪合成有效波高，原变量 `swh`，标准变量 `hs`，单位 m |

现有案例的风场为 0.25°、浪场为 0.5°，且浪场坐标是风场坐标子集。延续 `src/member_a/align_wind_wave.py` 的**精确坐标抽点**方法，不插值、不做空间平均。历史批次若不满足精确坐标匹配，应停止该批处理并检查来源，不静默改用最近邻。0.5°结果不能解释为近岸细尺度实况。

## 2. 缺测和质量判定

- `wind_valid = isfinite(u10) & isfinite(v10)`；风速由两个有效分量计算。
- `wave_valid = isfinite(hs)`；若源数据出现有限但为负的 `hs`，该批标为质量错误并停止发布，先核查来源。
- `joint_valid = wind_valid & wave_valid`。风、浪各自的样本数分别统计；共同有效数另行统计。风有效而浪缺测时保留风值。
- 物理量缺测保留 `NaN`，**不填 0，不跨时间或空间插值补阈值**。真实的 0 m 波高是有效值，不能当缺测。
- 有效标志不是独立验证的海陆掩膜。缺浪格点不能自动判为陆地。若历史有效范围与案例不同，输出差异清单，并在接入 B 前处理；不悄悄删格点。
- 每年每月记录预期与实际时次、重复／缺失时次；逐格点记录风、浪、共同有效样本数、缺测率及有效年份数。`quality_status` 区分 `complete`、`partial`、`unavailable`；发布阈值前根据这些证据确定可用分析掩膜。7 月基准已包含逐格点多年统计；有效标志仍不代表独立海陆掩膜。

## 3. 文件目录和交付边界

以下是新增资料的约定路径；其中 `2001/07` 至 `2020/07` 原始资料、逐年标准化样本及 7 月基准已创建并核查，其他月份尚未创建：

```text
data/raw/era5/climatology_2001_2020/YYYY/MM/{wind,wave}/
    原始下载文件、原始请求、获取状态和哈希
data/processed/era5/climatology_2001_2020/standardized/YYYY/MM/
    对齐后的逐时样本；输入哈希和逐年质量计数见基准 manifest
data/processed/era5/climatology_2001_2020/baselines/<baseline_id>/
    thresholds.nc、manifest.json
data/processed/era5/climatology_2001_2020/7月基准质量报告.md
    发布后独立复核记录
```

现有巴威案例 `data/processed/era5/bavi_2026/case_cube.nc` 只用于确定目标网格和接口试接，不参与 2001—2020 年的分位统计。现有四轮预报继续保存在 `data/forecast/ecmwf_ifs/`，不混入 ERA5 历史基准。

首个完整 7 月发布版为 `era5clim-2001_2020-3h-0p5-calendar_month-m07-v1-r01`。改动输入、统计方法或输出时递增 `rNN`，旧版及其清单保留；每版清单记录源文件哈希、处理代码哈希、配置版本、生成时间、覆盖月份和质量结论。项目目录不是 Git 仓库，不能只用提交号充当版本证据。

## 4. 与成员 B 的基准接口

首版 `thresholds.nc` 至少提供 `wind_threshold_ms(month, latitude, longitude)`、`hs_threshold_m(month, latitude, longitude)`，变量单位分别为 `m/s`、`m`。7 月首版的 `month` 坐标可仅含 `7`。全局属性需包含 `baseline_id`、`source`、`reference_start=2001-01-01`、`reference_end=2020-12-31`、`seasonality=calendar_month`、`quantile=0.95`、`sample_interval_hours=3`、`variable_statistic=instantaneous`、`wind_variable=u10_speed`、`wave_variable=hs`、`is_demo=0`。

另存 P99、风／浪／共同有效样本数、缺测率、有效年份数和质量状态，但不改变 B 当前 P95 变量的含义。保留标准化历史逐时样本，供 B 查询任意事件值的经验分位；只有 P95/P99 不能还原任意值的分位。所有分位以同格点、同日历月有效样本计算，`quantile` 方法固定为 `linear`。B 当前接口要求基准结束日早于案例首日，因此这个 2001—2020 年基准先用于 2021 年以后的案例；基准期内案例需另行定义事后分析模式。

**交付检查：**阈值文件坐标与案例完全一致，单位和属性正确；实际覆盖、样本数与质量记录相符；无效阈值不被填 0；B 已能读取真实 7 月基准并广播到 2026 年 7 月案例。详细结果见 `data/processed/era5/climatology_2001_2020/7月基准质量报告.md`。
