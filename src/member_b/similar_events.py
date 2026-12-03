"""Filter and rank cataloged wind-wave events with frozen development scales."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .run_member_b import ROOT
from .threshold_modes import sha256


CATALOG_INDEX = ROOT / "outputs/member_B_stage2/event_catalog/v1_r02/index.json"
DELIVERY_CATALOG = ROOT / "data/processed/era5/candidate_cases/delivery_catalog.json"
CALIBRATION = ROOT / "config/member_b_similarity_v1.json"
OUTPUT = ROOT / "outputs/member_B_stage2/similarity/v1"
VERSION = "similarity-v1.0"
FEATURES = (
    ("wind_peak_ms", "m/s", lambda event: event["wind_peak"]["value"]),
    ("wave_peak_m", "m", lambda event: event["wave_peak"]["value"]),
    ("sampled_span_hours", "h", lambda event: event["sampled_span_hours"]),
    ("maximum_instant_area_km2", "km2", lambda event: event["maximum_instant_area_km2"]),
)
SEASON_MONTHS = {"DJF": (12, 1, 2), "MAM": (3, 4, 5),
                 "JJA": (6, 7, 8), "SON": (9, 10, 11)}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def season_of(event: dict) -> str:
    """Use the UTC month of the wave peak, avoiding arbitrary start-month boundaries."""
    month = pd.Timestamp(event["wave_peak"]["time_utc"]).month
    return next(season for season, months in SEASON_MONTHS.items() if month in months)


def event_values(event: dict) -> dict[str, float]:
    if event["wind_peak"].get("unit") != "m/s" or event["wave_peak"].get("unit") != "m":
        raise ValueError(f"峰值单位不匹配: {event['catalog_id']}")
    values = {name: float(getter(event)) for name, _, getter in FEATURES}
    if not all(np.isfinite(value) and value > 0 for value in values.values()):
        raise ValueError(f"相似检索特征不是正有限值: {event['catalog_id']}")
    return values


def candidate_quality_reasons(event: dict) -> list[str]:
    reasons = []
    if event["time_boundary_status"] == "truncated" or event["needs_window_extension"]:
        reasons.append("quality_time_window_truncated")
    if event["association_status"] != "associated":
        reasons.append("quality_typhoon_association_unconfirmed")
    if any(source["track_quality_status"] != "final" for source in event["path_quality_by_case"]):
        reasons.append("quality_track_not_final")
    if event["quality"]["status"] not in ("no_recorded_flags", "review_flags_present"):
        reasons.append("quality_status_unrecognized")
    if any(event[key]["query_status"] != "ok" for key in ("wind_peak", "wave_peak")):
        reasons.append("quality_peak_percentile_unavailable")
    return reasons


def candidate_warnings(event: dict) -> list[str]:
    """Spatial boundary and invalid-grid contact remain visible but are not hard exclusions."""
    return [flag for flag in event["quality"]["flags"]
            if flag in ("spatial_boundary_touched", "invalid_boundary_touched")]


def load_catalog() -> tuple[dict, str]:
    index = read_json(CATALOG_INDEX)
    path = ROOT / index["json"]
    if index["status"] != "complete" or sha256(path) != index["json_sha256"]:
        raise ValueError("第4步目录索引或JSON哈希无效")
    catalog = read_json(path)
    if catalog["status"] != "complete" or catalog["catalog_schema_version"] != "1.0":
        raise ValueError("第4步目录状态或格式无效")
    if len({event["catalog_id"] for event in catalog["events"]}) != catalog["independent_event_count"]:
        raise ValueError("目录ID或事件数不一致")
    return catalog, index["json_sha256"]


def sea_area_by_case(catalog: dict) -> dict[str, dict]:
    delivery = read_json(DELIVERY_CATALOG)
    if delivery["status"] != "ready_verified" or sha256(DELIVERY_CATALOG) != catalog["source_catalog_sha256"]:
        raise ValueError("A交付目录与第4步目录不一致")
    result = {}
    for case in delivery["cases"]:
        path = (ROOT / case["case_cube"]).resolve()
        if not path.is_relative_to(ROOT.resolve()) or sha256(path) != case["case_cube_sha256"]:
            raise ValueError(f"海域网格来源哈希无效: {case['case_id']}")
        with xr.open_dataset(path, engine="h5netcdf") as ds:
            lat = ds.latitude.values.astype(float).tolist()
            lon = ds.longitude.values.astype(float).tolist()
        if len(lat) < 2 or len(lon) < 2:
            raise ValueError(f"海域网格无效: {case['case_id']}")
        grid = {"latitude": lat, "longitude": lon}
        area_id = "sea-grid-" + hashlib.sha256(canonical(grid)).hexdigest()[:16]
        result[case["case_id"]] = {"sea_area_id": area_id,
                                   "latitude_min": min(lat), "latitude_max": max(lat),
                                   "longitude_min": min(lon), "longitude_max": max(lon),
                                   "grid_degrees": float(abs(lat[1]-lat[0])),
                                   "grid_shape": [len(lat), len(lon)]}
    if set(result) != {case["case_id"] for case in catalog["case_coverage"]}:
        raise ValueError("海域网格案例与目录案例不一致")
    return result


def event_area_id(event: dict, areas: dict[str, dict]) -> str:
    area_ids = {areas[case_id]["sea_area_id"] for case_id in event["case_ids"]}
    if len(area_ids) != 1:
        raise ValueError(f"同一目录事件混合不同海域网格: {event['catalog_id']}")
    return next(iter(area_ids))


def calibrate(catalog: dict, catalog_sha256: str, areas: dict[str, dict]) -> dict:
    """Fit once on the declared development catalog; never refit per query."""
    development = [event for event in catalog["events"] if not candidate_quality_reasons(event)]
    if len(development) < 3:
        raise ValueError("可用开发目录少于3个事件，无法冻结四特征尺度")
    ids = sorted(event["catalog_id"] for event in development)
    stats = {}
    for name, unit, _ in FEATURES:
        values = np.array([event_values(event)[name] for event in development], dtype=float)
        scale = float(np.std(values, ddof=1))
        if not np.isfinite(scale) or scale <= 0:
            raise ValueError(f"开发目录特征零尺度或无效: {name}")
        stats[name] = {"unit": unit, "mean": float(np.mean(values)), "scale": scale,
                       "scale_method": "sample_standard_deviation_ddof_1", "weight": 1.0/len(FEATURES)}
    config = {"version": VERSION, "catalog_json_sha256": catalog_sha256,
              "development_catalog_ids": ids, "development_event_count": len(ids),
              "development_selection": "associated regional P95 families, final track, no time-window censoring, valid peak queries",
              "quality_filter_version": "quality-v1.0",
              "candidate_exclusion_policy": ["self", "different_sea_area_grid", "different_meteorological_season",
                                             "different_rule_version", "different_threshold_mode",
                                             "quality_time_window_truncated", "quality_typhoon_association_unconfirmed",
                                             "quality_track_not_final", "quality_status_unrecognized",
                                             "quality_peak_percentile_unavailable"],
              "allowed_quality_caveats": ["spatial_boundary_touched", "invalid_boundary_touched"],
              "season_definition": "meteorological season of wave-peak UTC month: DJF/MAM/JJA/SON",
              "sea_area_definition": "exact ordered latitude/longitude grid coordinate signature",
              "distance_definition": "sqrt(sum(weight * ((candidate - query) / development_scale)^2))",
              "scale_source": "frozen development catalog only; no per-query or holdout refit",
              "features": stats,
              "area_by_case": areas,
              "not_probability": True,
              "similarity_cutoff": None}
    if CALIBRATION.exists() and read_json(CALIBRATION) != config:
        raise ValueError("现有相似检索配置与当前开发目录不同，请显式发布新版本")
    if not CALIBRATION.exists():
        write_json(CALIBRATION, config)
    return config


def exclusion_reasons(query: dict, candidate: dict, config: dict) -> list[str]:
    reasons = []
    if query["catalog_id"] == candidate["catalog_id"]:
        reasons.append("self")
    areas = config["area_by_case"]
    if event_area_id(query, areas) != event_area_id(candidate, areas):
        reasons.append("different_sea_area_grid")
    if season_of(query) != season_of(candidate):
        reasons.append("different_meteorological_season")
    if query["rule_version"] != candidate["rule_version"]:
        reasons.append("different_rule_version")
    if query["threshold_mode"] != candidate["threshold_mode"]:
        reasons.append("different_threshold_mode")
    reasons.extend(candidate_quality_reasons(candidate))
    return reasons


def distance_details(query: dict, candidate: dict, config: dict) -> tuple[float, dict]:
    q, c = event_values(query), event_values(candidate)
    comparison = {}
    contributions = []
    for name, _, _ in FEATURES:
        parameters = config["features"][name]
        difference = c[name] - q[name]
        normalized = difference / parameters["scale"]
        contribution = parameters["weight"] * normalized**2
        comparison[name] = {"query_value": q[name], "candidate_value": c[name],
                            "candidate_minus_query": difference, "unit": parameters["unit"],
                            "development_scale": parameters["scale"],
                            "normalized_difference": normalized,
                            "weight": parameters["weight"],
                            "weighted_squared_contribution": contribution}
        contributions.append(contribution)
    return float(np.sqrt(sum(contributions))), comparison


def catalog_coverage(catalog: dict, areas: dict[str, dict]) -> dict:
    events = catalog["events"]
    years = sorted({pd.Timestamp(event["start_utc"]).year for event in events})
    months = sorted({pd.Timestamp(event["wave_peak"]["time_utc"]).month for event in events})
    return {"scope": catalog["catalog_scope"], "independent_event_count": len(events),
            "case_count": catalog["source_case_count"],
            "case_ids": [case["case_id"] for case in catalog["case_coverage"]],
            "years_with_cases": years, "wave_peak_calendar_months": months,
            "meteorological_seasons": sorted({season_of(event) for event in events}),
            "sea_areas": sorted({area["sea_area_id"] for area in areas.values()}),
            "area_by_case": areas,
            "baselines": sorted({event["baseline_id"] for event in events}),
            "case_windows": [{key: case[key] for key in ("case_id", "analysis_start_utc", "analysis_end_utc",
                                                      "expected_times", "actual_times", "track_no_source_fix_times")}
                             for case in catalog["case_coverage"]],
            "is_complete_historical_catalog": False}


def rank_one(query: dict, catalog: dict, config: dict, coverage: dict) -> dict:
    event_values(query)
    excluded = []
    ranked = []
    for candidate in catalog["events"]:
        reasons = exclusion_reasons(query, candidate, config)
        if reasons:
            excluded.append({"catalog_id": candidate["catalog_id"],
                             "source_event_id": candidate["canonical_source_event_id"],
                             "reasons": reasons})
            continue
        distance, comparison = distance_details(query, candidate, config)
        ranked.append({"catalog_id": candidate["catalog_id"],
                       "source_event_id": candidate["canonical_source_event_id"],
                       "case_ids": candidate["case_ids"], "storm_ids": candidate["storm_ids"],
                       "distance": distance, "feature_comparison": comparison,
                       "candidate_quality_status": candidate["quality"]["status"],
                       "candidate_quality_caveats": candidate_warnings(candidate),
                       "association_status": candidate["association_status"]})
    ranked.sort(key=lambda row: (row["distance"], row["catalog_id"]))
    for rank, row in enumerate(ranked, 1):
        row["rank"] = rank
    return {"query_catalog_id": query["catalog_id"],
            "query_source_event_id": query["canonical_source_event_id"],
            "query_case_ids": query["case_ids"], "query_sea_area_id": event_area_id(query, config["area_by_case"]),
            "query_season": season_of(query), "query_rule_version": query["rule_version"],
            "query_threshold_mode": query["threshold_mode"],
            "query_feature_values": event_values(query),
            "query_quality_status": query["quality"]["status"],
            "query_quality_reasons": candidate_quality_reasons(query),
            "query_quality_caveats": candidate_warnings(query),
            "candidate_count_before_filter": len(catalog["events"]),
            "eligible_candidate_count": len(ranked), "excluded_candidate_count": len(excluded),
            "excluded_candidates": excluded, "ranked_candidates": ranked,
            "ranking_version": config["version"], "development_catalog_ids": config["development_catalog_ids"],
            "catalog_coverage": coverage,
            "interpretation": "distance ranks only the current eligible catalog; it is not a probability or validated similarity threshold"}


def run(query_id: str | None = None) -> dict:
    catalog, catalog_sha = load_catalog()
    areas = sea_area_by_case(catalog)
    config = calibrate(catalog, catalog_sha, areas)
    if read_json(CALIBRATION) != config or config["catalog_json_sha256"] != catalog_sha:
        raise ValueError("冻结尺度配置与目录不一致")
    events = catalog["events"]
    if query_id:
        events = [event for event in events if event["catalog_id"] == query_id]
        if not events:
            raise ValueError(f"查询目录ID不存在: {query_id}")
    coverage = catalog_coverage(catalog, areas)
    results = [rank_one(event, catalog, config, coverage) for event in events]
    output = {"status": "complete", "ranking_version": VERSION,
              "catalog_json_sha256": catalog_sha, "calibration_sha256": sha256(CALIBRATION),
              "query_count": len(results), "results": results}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    name = "all_rankings.json" if not query_id else f"{query_id}.json"
    path = OUTPUT / name
    if path.exists() and read_json(path) != output:
        raise ValueError("同名排名结果内容不同，请发布新版本")
    if not path.exists():
        write_json(path, output)
    index = {"status": "complete", "ranking_version": VERSION,
             "created_at_utc": datetime.now(timezone.utc).isoformat(),
             "catalog_json_sha256": catalog_sha,
             "calibration": CALIBRATION.relative_to(ROOT).as_posix(),
             "calibration_sha256": sha256(CALIBRATION),
             "result": path.relative_to(ROOT).as_posix(), "result_sha256": sha256(path),
             "query_count": len(results)}
    if not query_id:
        write_json(OUTPUT / "index.json", index)
    return index


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query-id", help="Optional catalog ID; omitted means rank every catalog event")
    args = parser.parse_args()
    print(json.dumps(run(args.query_id), ensure_ascii=False, indent=2))
