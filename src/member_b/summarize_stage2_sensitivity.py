"""Check frozen control and export compact, reviewable sensitivity tables."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import xarray as xr

from .run_member_b import ROOT, verify_run
from .run_stage2_sensitivity import fields
from .threshold_modes import sha256


OUT = ROOT / "outputs/member_B_stage2_v2/sensitivity_v1"
RESULT = OUT / "results.json"
INDEX = ROOT / "outputs/member_B_stage2_v2/run_index.json"
DELIVERY = ROOT / "data/processed/era5/candidate_cases/stage2_v2/delivery_catalog_v2.json"
CATALOG = ROOT / "outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json"


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_text(path: Path, content: str):
    if path.exists():
        if path.read_text(encoding="utf-8") != content:
            raise ValueError(f"Published sensitivity report differs: {path}")
    else:
        path.write_text(content, encoding="utf-8")


def csv_text(columns: list[str], rows: list[dict]) -> str:
    from io import StringIO
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


def main():
    result, index, delivery, catalog = (read(p) for p in (RESULT, INDEX, DELIVERY, CATALOG))
    if result["source_run_index_sha256"] != sha256(INDEX) or result["source_delivery_sha256"] != sha256(DELIVERY):
        raise ValueError("Sensitivity sources changed")
    by_case = {c["case_id"]: c for c in delivery["cases"]}
    development = [entry for entry in index["cases"] if entry["role"] == "development"]
    for entry in development:
        case = by_case[entry["case_id"]]
        folder = ROOT / entry["run_directory"]
        verify_run(folder)
        with xr.open_dataset(ROOT / case["case_cube"], engine="h5netcdf") as opened:
            ds = opened.load()
        sensitivity = fields(case, ds, 95)
        with xr.open_dataset(folder / "thresholds.nc", engine="h5netcdf") as opened:
            frozen = opened.load()
        for var in ("wind_threshold_ms", "hs_threshold_m"):
            np.testing.assert_array_equal(sensitivity[var].values, frozen[var].values)
    control = next(r for r in result["threshold_duration_results"] if r["quantile"] == 95 and r["minimum_sampled_span_hours"] == 6)
    dev_events = [e for e in catalog["events"] if e["role"] == "development"]
    if control["independent_event_count"] != len(dev_events) or control["source_event_count"] != sum(c["regional_event_count"] for c in catalog["cases"] if c["role"] == "development"):
        raise ValueError("P95/6h control does not reproduce frozen development catalog")
    source_control = next(r for r in result["association_results"] if r["radius_km"] == 800 and r["lag_hours"] == 0)
    if source_control["associated_count"] != sum(e["association_status"] == "associated" for e in dev_events):
        raise ValueError("800 km / 0 h control differs from frozen catalog")
    rows = []
    for item in result["threshold_duration_results"]:
        summary = item["independent_summary"]
        rows.append({"quantile": item["quantile"], "minimum_span_hours": item["minimum_sampled_span_hours"],
                     "source_events": item["source_event_count"], "independent_events": item["independent_event_count"],
                     "duplicate_sources": item["duplicate_source_count"],
                     "wind_peak_max_ms": summary["wind_peak_max_ms"], "wave_peak_max_m": summary["wave_peak_max_m"],
                     "maximum_instant_area_max_km2": summary["maximum_instant_area_max_km2"],
                     "wind_peak_median_ms": summary["wind_peak_median_ms"],
                     "wave_peak_median_m": summary["wave_peak_median_m"],
                     "maximum_instant_area_median_km2": summary["maximum_instant_area_median_km2"],
                     "associated": summary["association_counts"]["associated"],
                     "unknown": summary["association_counts"]["unknown"],
                     "insufficient_evidence": summary["association_counts"]["insufficient_evidence"]})
    save_text(OUT / "threshold_duration_summary.csv", csv_text(list(rows[0]), rows))
    assoc_rows = [{key: item[key] for key in ("radius_km", "lag_hours", "source_event_count", "associated_count", "unknown_count", "insufficient_evidence_count")}
                  for item in result["association_results"]]
    save_text(OUT / "association_summary.csv", csv_text(list(assoc_rows[0]), assoc_rows))
    case_rows = []
    for item in result["threshold_duration_results"]:
        for case in item["case_results"]:
            case_rows.append({"quantile": item["quantile"], "minimum_span_hours": item["minimum_sampled_span_hours"],
                              **case})
    for row in case_rows:
        row["association_counts"] = json.dumps(row["association_counts"], ensure_ascii=False, sort_keys=True)
    save_text(OUT / "threshold_duration_by_case.csv", csv_text(list(case_rows[0]), case_rows))
    def f(value, digits=1):
        return "—" if value is None else f"{value:.{digits}f}"
    lines = ["# 成员 B 敏感性试验 v1", "",
             "试验只使用冻结划分中的 6 个开发案例。正式事件目录和留出案例不参与调参，结果独立存放。", "",
             "## 阈值与最短持续时间", "",
             "| 同月阈值 | 最短首末跨度 | 区域源事件 | 去重后事件 | 风峰最大值 m/s | 浪峰最大值 m | 最大瞬时面积 km² | 关联 / 未知 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in rows:
        lines.append(f"| P{row['quantile']} | {row['minimum_span_hours']} h | {row['source_events']} | {row['independent_events']} | {f(row['wind_peak_max_ms'])} | {f(row['wave_peak_max_m'])} | {f(row['maximum_instant_area_max_km2'],0)} | {row['associated']} / {row['unknown']} |")
    lines += ["", "最短持续时间沿用冻结算法的‘最后一个超阈时次减第一个超阈时次’定义，且至少有 3 个连续节点。表中的最大峰值可保持相同，因为极端格点仍属于保留下来的事件；事件数和范围更能显示参数变化。", "",
              "## 台风关联半径与滞后", "",
              "| 半径 | 仅用实际路径点的回看窗口 | 关联 | 未知 | 证据不足 |",
              "|---:|---:|---:|---:|---:|"]
    for row in assoc_rows:
        lines.append(f"| {row['radius_km']} km | {row['lag_hours']} h | {row['associated_count']} | {row['unknown_count']} | {row['insufficient_evidence_count']} |")
    lines += ["", "此组固定 P95、6 小时的 23 条开发组区域源事件，只重算关联标签。因此事件数、峰值、面积在 9 组半径和滞后设置中相同；它们在上表的变化只来自阈值和持续时间。滞后使用 [t-L, t] 内真实路径点的最大覆盖比例，不插值、不外推，也不表示因果归因。", "",
              "## 对照与限制", "",
              f"- P95、6 小时的开发组结果为 {control['source_event_count']} 条区域源事件、{control['independent_event_count']} 条独立事件，与冻结 v2 目录一致。800 km、0 小时的逐节点关联和原运行一致。",
              "- P90 从 2001—2020 年相应月份全部三小时样本按线性方法计算；P95/P99 来自已发布基准。P90 试验基准及 20 份逐年来源哈希另存于 `p90_baseline/`。",
              "- P99 下个别案例的事件条数可多于 P95：更高阈值会把原有连通事件拆成多个事件。不能要求每个案例事件数随阈值单调下降。",
              "- 这两组试验分别为 3×2 和 3×3 参数组合，未把四个参数做 54 组完全交叉；不据本试验调整留出规则。",
              "- 指导书建议的初始滞后为 24 小时，而当前正式冻结运行采用 0 小时。这里同时给出 0／24／48 小时结果，未静默改写正式定义。",
              "- 开发案例窗口会截断部分事件；未知关联受逐时路径缺口影响。所有表格只适用于这些选定窗口，不能推广为完整历史频率。", ""]
    save_text(OUT / "README.md", "\n".join(lines))
    return {"control_independent_events": len(dev_events), "rows": len(rows), "association_rows": len(assoc_rows)}


if __name__ == "__main__":
    print(main())
