"""Extract auditable event features from immutable Member B P95 runs."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .run_member_b import ROOT, verify_run
from .threshold_modes import sha256


CATALOG = ROOT / "data/processed/era5/candidate_cases/delivery_catalog.json"
RUN_ROOT = ROOT / "outputs/member_B_stage2"
PERCENTILE_SUMMARY = RUN_ROOT / "peak_percentiles/summary.json"
OUTPUT_ROOT = RUN_ROOT / "event_features"
SCHEMA_VERSION = "1.0"
SAMPLE_STEP_HOURS = 3


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def read_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, encoding="utf-8-sig", dtype={"event_id": "string", "point_event_id": "string"})


def periods_from_times(times_utc: list[str]) -> list[dict]:
    """Group sampled exceedance instants; do not invent continuous observation hours."""
    times = pd.DatetimeIndex(pd.to_datetime(times_utc, utc=True))
    if len(times) == 0 or times.hasnans or not times.is_unique or not times.is_monotonic_increasing:
        raise ValueError("共同超阈时刻必须非空、唯一且递增")
    groups = []
    start = previous = times[0]
    count = 1
    for current in times[1:]:
        gap = current - previous
        if gap < pd.Timedelta(hours=SAMPLE_STEP_HOURS) or gap % pd.Timedelta(hours=SAMPLE_STEP_HOURS):
            raise ValueError("共同超阈时刻未按UTC三小时网格采样")
        if gap == pd.Timedelta(hours=SAMPLE_STEP_HOURS):
            count += 1
        else:
            groups.append((start, previous, count))
            start, count = current, 1
        previous = current
    groups.append((start, previous, count))
    return [{"start_utc": a.isoformat().replace("+00:00", "Z"),
             "end_utc": b.isoformat().replace("+00:00", "Z"),
             "sample_count": n, "first_to_last_span_hours": (b-a).total_seconds()/3600}
            for a, b, n in groups]


def same_point_peak_lag(event: dict, peaks: dict, series: pd.DataFrame) -> dict:
    """Wave peak time minus wind peak time at one fixed grid cell and event window."""
    if event["event_type"] != "fixed_point_compound":
        return {"status": "not_computed_no_single_target", "lag_hours": None}
    event_id = event["event_id"]
    block = series.loc[series["point_event_id"] == event_id].sort_values("time_utc")
    if len(block) != event["sample_count"] or block.empty:
        raise ValueError(f"固定点事件与时序样本数不一致: {event_id}")
    lat, lon = float(event["latitude"]), float(event["longitude"])
    if not (block["latitude"].eq(lat).all() and block["longitude"].eq(lon).all()):
        raise ValueError(f"固定点事件混入其他格点: {event_id}")
    selected = {}
    for key, column in (("wind_peak", "wind_speed_ms"), ("wave_peak", "hs_m")):
        peak = peaks[key]
        if (peak["latitude"], peak["longitude"]) != (lat, lon):
            raise ValueError(f"风浪峰值不是同一目标格点: {event_id}/{key}")
        maximum = block[column].max()
        tied = sorted(block.loc[block[column] == maximum, "time_utc"].tolist())
        if not tied or tied != sorted(peak["times_utc"]):
            raise ValueError(f"固定点并列峰时刻与原序列不一致: {event_id}/{key}")
        if not np.isclose(maximum, peak["value"], rtol=2e-6, atol=2e-5):
            raise ValueError(f"固定点峰值与原序列不一致: {event_id}/{key}")
        selected[key] = tied[0]
    lag = (pd.Timestamp(selected["wave_peak"]) - pd.Timestamp(selected["wind_peak"])).total_seconds()/3600
    return {"status": "computed", "target_latitude": lat, "target_longitude": lon,
            "analysis_start_utc": event["start_utc"], "analysis_end_utc": event["end_utc"],
            "selection_rule": "earliest UTC time among tied maxima for each variable within this fixed-point event",
            "wind_peak_time_utc": selected["wind_peak"],
            "wave_peak_time_utc": selected["wave_peak"],
            "wind_peak_times_utc": peaks["wind_peak"]["times_utc"],
            "wave_peak_times_utc": peaks["wave_peak"]["times_utc"],
            "lag_hours": lag, "sign_definition": "wave_peak_time minus wind_peak_time; positive means wave peak later"}


def region_features(event: dict, folder: Path, peaks: dict, tables: dict, cfg: dict) -> dict:
    eid = event["event_id"]
    timeseries = tables["timeseries"].loc[tables["timeseries"]["event_id"] == eid].sort_values("time_utc")
    nodes = tables["nodes"].loc[tables["nodes"]["event_id"] == eid]
    if timeseries.empty or nodes.empty or len(timeseries) != event["time_count"] or len(nodes) != event["node_count"]:
        raise ValueError(f"区域事件逐时资料与事件摘要不一致: {eid}")
    times = timeseries["time_utc"].tolist()
    if times[0] != event["start_utc"] or times[-1] != event["end_utc"]:
        raise ValueError(f"区域事件起止与逐时资料不一致: {eid}")
    if not np.isclose(timeseries["area_km2"].max(), event["maximum_instant_area_km2"]):
        raise ValueError(f"区域最大瞬时面积不一致: {eid}")
    if int((nodes["outdegree"] > 1).sum()) != event["split_nodes"] or int((nodes["indegree"] > 1).sum()) != event["merge_nodes"]:
        raise ValueError(f"分裂／合并计数不一致: {eid}")
    ids = set(nodes["node_id"])
    edges = tables["edges"].loc[tables["edges"]["source"].isin(ids) & tables["edges"]["target"].isin(ids)]
    associated_path = int(nodes["associated_path_length"].max())
    required = cfg["typhoon_association"]["minimum_consecutive_associated_nodes_on_directed_path"]
    if (event["association"] == "associated") != (associated_path >= required):
        raise ValueError(f"台风关联摘要与有向路径证据不一致: {eid}")
    known = nodes.loc[nodes["track_known"]]
    association = {"status": event["association"], "meaning": "spatiotemporal association, not causal attribution",
                   "storm_id": event["storm_id"],
                   "node_count": int(len(nodes)), "track_known_node_count": int(len(known)),
                   "track_missing_node_count": int((~nodes["track_known"]).sum()),
                   "associated_node_count": int(nodes["associated_node"].sum()),
                   "longest_consecutive_associated_path_nodes": associated_path,
                   "required_consecutive_associated_nodes": required,
                   "radius_km": cfg["typhoon_association"]["radius_km"],
                   "minimum_component_area_fraction_in_radius": cfg["typhoon_association"]["minimum_component_area_fraction_in_radius"],
                   "closest_cell_to_track_km": float(known["minimum_center_distance_km"].min()) if len(known) else None,
                   "maximum_component_area_fraction_in_radius": float(known["area_fraction_within_radius"].max()) if len(known) else None,
                   "scope": event["association_scope"]}
    return {"common_exceedance": {"definition": "at least one retained regional object jointly exceeds wind and wave P95 at this sampled UTC instant",
                                  "sample_count": len(times), "periods": periods_from_times(times)},
            "maximum_instant_area_km2": float(event["maximum_instant_area_km2"]),
            "union_footprint_area_km2": float(event["union_area_km2"]),
            "branching": {"status": "evaluated", "split_node_count": int(event["split_nodes"]),
                          "merge_node_count": int(event["merge_nodes"]),
                          "directed_edge_count": len(edges),
                          "fallback_edge_count": int((edges["method"] == "fallback").sum())},
            "typhoon_association": association,
            "same_point_peak_lag": {"status": "not_computed_no_single_target", "lag_hours": None}}


def point_features(event: dict, peaks: dict, series: pd.DataFrame) -> dict:
    eid = event["event_id"]
    block = series.loc[series["point_event_id"] == eid].sort_values("time_utc")
    if len(block) != event["sample_count"] or not block["compound_exceed"].eq(True).all():
        raise ValueError(f"固定点事件共同超阈时序不一致: {eid}")
    times = block["time_utc"].tolist()
    if times[0] != event["start_utc"] or times[-1] != event["end_utc"]:
        raise ValueError(f"固定点事件起止与时序不一致: {eid}")
    return {"common_exceedance": {"definition": "both variables exceed their local P95 at this fixed grid cell and sampled UTC instant",
                                  "sample_count": len(times), "periods": periods_from_times(times)},
            "maximum_instant_area_km2": None, "union_footprint_area_km2": None,
            "branching": {"status": "not_applicable_fixed_point", "split_node_count": None,
                          "merge_node_count": None, "directed_edge_count": None, "fallback_edge_count": None},
            "typhoon_association": {"status": "not_evaluated_fixed_point", "meaning": "point detector does not test cyclone association"},
            "same_point_peak_lag": same_point_peak_lag(event, peaks, series)}


def event_quality(event: dict, case: dict) -> dict:
    flags = [name for name in ("left_time_censored", "right_time_censored", "spatial_boundary_touched", "invalid_boundary_touched")
             if event.get(name)]
    if event.get("association") == "unknown":
        flags.append("typhoon_association_unknown")
    if case["track_quality_status"] == "provisional":
        flags.append("provisional_track")
    return {"status": "review_flags_present" if flags else "no_recorded_flags",
            "flags": flags, "track_quality_status": case["track_quality_status"]}


def build_case(case: dict, percentile_entry: dict) -> dict:
    case_id = case["case_id"]
    parent = RUN_ROOT / case_id / "climatology_p95"
    latest = read_json(parent / "latest.json")
    folder = parent / latest["directory"]
    manifest = verify_run(folder)
    if latest["run_id"] != manifest["run_id"] or manifest["threshold_mode"] != "climatology_p95" or manifest["is_demo"]:
        raise ValueError(f"B运行不是当前完整真实P95版本: {case_id}")
    source = ROOT / percentile_entry["result"]
    if sha256(source) != percentile_entry["result_sha256"]:
        raise ValueError(f"第二步峰值分位哈希不一致: {case_id}")
    percentile_data = read_json(source)
    if (percentile_data["source_run_id"] != manifest["run_id"] or
            percentile_data["baseline_id"] != case["baseline_id"] or
            percentile_data["status"] != "complete"):
        raise ValueError(f"第二步峰值分位来源与当前运行不一致: {case_id}")
    peaks_by_id = {row["event_id"]: row for row in percentile_data["events"]}
    if len(peaks_by_id) != len(percentile_data["events"]):
        raise ValueError(f"第二步峰值分位含重复事件: {case_id}")
    regional = read_json(folder / "region/events.json")
    point = read_json(folder / "point/point_events.json")
    if set(peaks_by_id) != {row["event_id"] for row in regional + point}:
        raise ValueError(f"峰值分位事件集合与B原归档不一致: {case_id}")
    tables = {"timeseries": read_csv(folder / "region/event_timeseries.csv"),
              "nodes": read_csv(folder / "region/nodes.csv"),
              "edges": read_csv(folder / "region/edges.csv")}
    series = read_csv(folder / "point/point_series_with_events.csv")
    cfg = read_json(folder / "config.json")
    features = []
    for event in regional + point:
        eid = event["event_id"]
        peaks = peaks_by_id[eid]
        if peaks["source_run_id"] != manifest["run_id"]:
            raise ValueError(f"峰值查询运行ID不一致: {eid}")
        detail = region_features(event, folder, peaks, tables, cfg) if event["event_type"] == "regional_compound_family" else point_features(event, peaks, series)
        times = pd.Timestamp(event["end_utc"]) - pd.Timestamp(event["start_utc"])
        if times.total_seconds()/3600 != event["sampled_span_hours"]:
            raise ValueError(f"事件跨度与起止不一致: {eid}")
        features.append({"event_id": eid, "event_type": event["event_type"], "case_id": case_id,
                         "source_run_id": manifest["run_id"], "storm_id": case["storm_id"],
                         "rule_version": manifest["rule_version"], "threshold_mode": "climatology_p95",
                         "baseline_id": case["baseline_id"],
                         "start_utc": event["start_utc"], "end_utc": event["end_utc"],
                         "sampled_span_hours": float(event["sampled_span_hours"]),
                         "duration_definition": "last sampled event instant minus first; does not add one time step",
                         "wind_peak": peaks["wind_peak"], "wave_peak": peaks["wave_peak"],
                         **detail, "quality": event_quality(event, case)})
    output = {"status": "complete", "feature_schema_version": SCHEMA_VERSION,
              "case_id": case_id, "source_run_id": manifest["run_id"],
              "source_manifest_sha256": sha256(folder / "manifest.json"),
              "source_percentile_result_sha256": sha256(source),
              "extractor_sha256": sha256(Path(__file__)),
              "event_count": len(features), "regional_event_count": len(regional),
              "point_event_count": len(point), "features": features}
    target = OUTPUT_ROOT / case_id / manifest["run_id"]
    target.mkdir(parents=True, exist_ok=True)
    json_path = target / "event_features.json"
    if json_path.exists() and read_json(json_path) != output:
        raise ValueError(f"同名特征结果已有不同内容: {json_path}")
    if not json_path.exists():
        write_json(json_path, output)
    csv_path = target / "event_features.csv"
    columns = ["event_id", "event_type", "case_id", "source_run_id", "baseline_id",
               "start_utc", "end_utc", "sampled_span_hours", "wind_peak_ms",
               "wind_peak_latitude", "wind_peak_longitude", "wind_peak_time_utc", "wind_peak_percentile",
               "wave_peak_m", "wave_peak_latitude", "wave_peak_longitude", "wave_peak_time_utc", "wave_peak_percentile",
               "maximum_instant_area_km2", "union_footprint_area_km2", "common_exceedance_sample_count",
               "common_exceedance_periods_json", "split_node_count", "merge_node_count", "directed_edge_count",
               "typhoon_association_status", "track_known_node_count", "track_missing_node_count",
               "associated_node_count", "longest_consecutive_associated_path_nodes", "same_point_peak_lag_hours",
               "same_point_peak_lag_status", "quality_status", "quality_flags_json"]
    rows = []
    for f in features:
        w, h, b, a = f["wind_peak"], f["wave_peak"], f["branching"], f["typhoon_association"]
        rows.append({"event_id": f["event_id"], "event_type": f["event_type"], "case_id": case_id,
                     "source_run_id": f["source_run_id"], "baseline_id": f["baseline_id"],
                     "start_utc": f["start_utc"], "end_utc": f["end_utc"],
                     "sampled_span_hours": f["sampled_span_hours"],
                     "wind_peak_ms": w["value"], "wind_peak_latitude": w["latitude"],
                     "wind_peak_longitude": w["longitude"], "wind_peak_time_utc": w["time_utc"],
                     "wind_peak_percentile": w["empirical_percentile"],
                     "wave_peak_m": h["value"], "wave_peak_latitude": h["latitude"],
                     "wave_peak_longitude": h["longitude"], "wave_peak_time_utc": h["time_utc"],
                     "wave_peak_percentile": h["empirical_percentile"],
                     "maximum_instant_area_km2": f["maximum_instant_area_km2"],
                     "union_footprint_area_km2": f["union_footprint_area_km2"],
                     "common_exceedance_sample_count": f["common_exceedance"]["sample_count"],
                     "common_exceedance_periods_json": json.dumps(f["common_exceedance"]["periods"], ensure_ascii=False),
                     "split_node_count": b["split_node_count"], "merge_node_count": b["merge_node_count"],
                     "directed_edge_count": b["directed_edge_count"],
                     "typhoon_association_status": a["status"],
                     "track_known_node_count": a.get("track_known_node_count"),
                     "track_missing_node_count": a.get("track_missing_node_count"),
                     "associated_node_count": a.get("associated_node_count"),
                     "longest_consecutive_associated_path_nodes": a.get("longest_consecutive_associated_path_nodes"),
                     "same_point_peak_lag_hours": f["same_point_peak_lag"]["lag_hours"],
                     "same_point_peak_lag_status": f["same_point_peak_lag"]["status"],
                     "quality_status": f["quality"]["status"],
                     "quality_flags_json": json.dumps(f["quality"]["flags"], ensure_ascii=False)})
    if not csv_path.exists():
        with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
    else:
        with csv_path.open("r", newline="", encoding="utf-8-sig") as handle:
            existing = list(csv.DictReader(handle))
        if len(existing) != len(rows) or [x["event_id"] for x in existing] != [x["event_id"] for x in rows]:
            raise ValueError(f"同名特征CSV与事件集合不一致: {csv_path}")
    return {"case_id": case_id, "source_run_id": manifest["run_id"],
            "event_count": len(features), "regional_event_count": len(regional), "point_event_count": len(point),
            "json": json_path.relative_to(ROOT).as_posix(), "json_sha256": sha256(json_path),
            "csv": csv_path.relative_to(ROOT).as_posix(), "csv_sha256": sha256(csv_path)}


def run() -> dict:
    catalog = read_json(CATALOG)
    percentiles = read_json(PERCENTILE_SUMMARY)
    if catalog["status"] != "ready_verified" or percentiles["status"] != "complete" or percentiles["catalog_sha256"] != sha256(CATALOG):
        raise ValueError("A交付目录或第二步峰值分位未就绪")
    by_case = {row["case_id"]: row for row in percentiles["cases"]}
    cases = catalog["cases"]
    if len(cases) != 3 or set(by_case) != {case["case_id"] for case in cases}:
        raise ValueError("案例集合与第二步峰值分位不一致")
    entries = [build_case(case, by_case[case["case_id"]]) for case in cases]
    summary = {"status": "complete", "feature_schema_version": SCHEMA_VERSION,
               "created_at_utc": datetime.now(timezone.utc).isoformat(),
               "catalog_sha256": sha256(CATALOG), "percentile_summary_sha256": sha256(PERCENTILE_SUMMARY),
               "cases": entries}
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    write_json(OUTPUT_ROOT / "summary.json", summary)
    return summary


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(run(), ensure_ascii=False, indent=2))
