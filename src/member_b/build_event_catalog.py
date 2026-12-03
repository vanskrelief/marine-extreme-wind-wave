"""Build a versioned catalog of independent regional wind-wave event families."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .run_member_b import ROOT, verify_run
from .threshold_modes import sha256


CATALOG_INPUT = ROOT / "data/processed/era5/candidate_cases/delivery_catalog.json"
FEATURE_SUMMARY = ROOT / "outputs/member_B_stage2/event_features/summary.json"
RUN_ROOT = ROOT / "outputs/member_B_stage2"
OUTPUT = RUN_ROOT / "event_catalog/v1_r02"
CATALOG_SCHEMA_VERSION = "1.0"
DUPLICATE_MIN_SHARED_TIMES = 3
DUPLICATE_MIN_CONTAINMENT = 0.80
POSSIBLE_MIN_CONTAINMENT = 0.25


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def checked_path(relative: str, expected_sha256: str) -> Path:
    path = (ROOT / relative).resolve()
    if not path.is_relative_to(ROOT.resolve()) or not path.is_file() or sha256(path) != expected_sha256:
        raise ValueError(f"来源文件缺失、越界或哈希不匹配: {relative}")
    return path


def case_coverage(case: dict) -> dict:
    case_manifest = read_json(checked_path(case["case_manifest"], case["case_manifest_sha256"]))
    cube_path = checked_path(case["case_cube"], case["case_cube_sha256"])
    track_path = checked_path(case["track_at_era5_times"], case["track_sha256"])
    if (case_manifest["case_id"] != case["case_id"] or case_manifest["storm_id"] != case["storm_id"] or
            case_manifest["cube"]["cube_sha256"] != case["case_cube_sha256"] or
            case_manifest["track"]["track_at_era5_times_sha256"] != case["track_sha256"] or
            case_manifest["data_status"] != "ready_verified"):
        raise ValueError(f"A案例清单与交付目录不一致: {case['case_id']}")
    with xr.open_dataset(cube_path, engine="h5netcdf") as cube:
        times = pd.DatetimeIndex(cube.valid_time.values).tz_localize("UTC")
        nlat, nlon = len(cube.latitude), len(cube.longitude)
        wind_valid = int(cube.wind_valid.values.sum())
        wave_valid = int(cube.wave_valid.values.sum())
        joint_valid = int(cube.joint_valid.values.sum())
    expected = case_manifest["cube"]["expected_times"]
    actual = case_manifest["cube"]["actual_times"]
    if (len(times) != actual or actual != expected or wind_valid != case_manifest["cube"]["wind_valid_samples"] or
            wave_valid != case_manifest["cube"]["wave_valid_samples"] or
            joint_valid != case_manifest["cube"]["joint_valid_samples"] or
            times[0].isoformat().replace("+00:00", "Z") != case_manifest["analysis_start_utc"] or
            times[-1].isoformat().replace("+00:00", "Z") != case_manifest["analysis_end_utc"]):
        raise ValueError(f"案例覆盖统计与风浪包不一致: {case['case_id']}")
    track = pd.read_csv(track_path, dtype={"storm_id": str})
    track_times = pd.to_datetime(track.valid_time_utc, utc=True)
    if (len(track) != len(times) or not track_times.is_unique or
            not np.array_equal(track_times.to_numpy(), times.to_numpy()) or
            not track.storm_id.eq(case["storm_id"]).all()):
        raise ValueError(f"逐时路径与风浪包不一致: {case['case_id']}")
    missing = track.quality_status.eq("no_source_fix")
    if (int(missing.sum()) != case_manifest["track"]["missing_source_fix_times"] or
            int((~missing).sum()) != case_manifest["track"]["exact_match_points_in_window"] or
            not track.loc[missing, ["latitude", "longitude"]].isna().all().all() or
            track.loc[~missing, ["latitude", "longitude"]].isna().any().any()):
        raise ValueError(f"路径缺口状态与原始位置不一致: {case['case_id']}")
    if case["track_quality_status"] != case_manifest["track"]["quality_status"]:
        raise ValueError(f"路径质量口径不一致: {case['case_id']}")
    return {"case_id": case["case_id"], "storm_id": case["storm_id"],
            "analysis_start_utc": case_manifest["analysis_start_utc"],
            "analysis_end_utc": case_manifest["analysis_end_utc"],
            "expected_times": expected, "actual_times": actual,
            "sample_interval_hours_utc": 3, "grid_degrees": 0.5,
            "grid_shape": [nlat, nlon], "wind_valid_samples": wind_valid,
            "wave_valid_samples": wave_valid, "joint_valid_samples": joint_valid,
            "track_agency": case["track_agency"], "track_product": case["track_product"],
            "track_quality_status": case["track_quality_status"],
            "track_exact_fix_times": int((~missing).sum()),
            "track_no_source_fix_times": int(missing.sum()),
            "missing_fix_policy": "unknown; no interpolation or extrapolation",
            "case_manifest_sha256": case["case_manifest_sha256"],
            "case_cube_sha256": case["case_cube_sha256"], "track_sha256": case["track_sha256"]}


def event_cells(mask: xr.Dataset, event_id: str) -> frozenset[tuple[int, int, int]]:
    mapping = json.loads(mask.attrs["event_number_mapping"])
    matches = [int(number) for number, name in mapping.items() if name == event_id]
    if len(matches) != 1:
        raise ValueError(f"掩膜未唯一映射事件: {event_id}")
    indexes = np.argwhere(mask.event_number.values == matches[0])
    if len(indexes) == 0:
        raise ValueError(f"掩膜事件没有格点: {event_id}")
    times = pd.DatetimeIndex(mask.valid_time.values).tz_localize("UTC")
    lat = np.rint(mask.latitude.values.astype(float) * 2).astype(int)
    lon = np.rint(mask.longitude.values.astype(float) * 2).astype(int)
    if (not np.allclose(lat / 2, mask.latitude.values) or
            not np.allclose(lon / 2, mask.longitude.values)):
        raise ValueError("目录身份要求精确0.5度网格")
    epoch_hours = times.asi8 // 3_600_000_000_000
    return frozenset((int(epoch_hours[t]), int(lat[y]), int(lon[x])) for t, y, x in indexes)


def cell_fingerprint(candidate: dict) -> str:
    identity = {"rule_version": candidate["rule_version"],
                "threshold_mode": candidate["threshold_mode"],
                "baseline_id": candidate["baseline_id"],
                "cells": sorted(candidate["cells"])}
    raw = json.dumps(identity, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def overlap_evidence(a: dict, b: dict) -> dict | None:
    """Compare exact common UTC-grid cells; same time or cyclone alone is insufficient."""
    if any(a[key] != b[key] for key in ("rule_version", "threshold_mode", "baseline_id")):
        return None
    shared = a["cells"] & b["cells"]
    if not shared:
        return None
    shared_times = len({cell[0] for cell in shared})
    containment = len(shared) / min(len(a["cells"]), len(b["cells"]))
    return {"shared_cell_times": len(shared), "shared_utc_times": shared_times,
            "smaller_event_containment": containment,
            "duplicate": shared_times >= DUPLICATE_MIN_SHARED_TIMES and containment >= DUPLICATE_MIN_CONTAINMENT}


def group_candidates(candidates: list[dict]) -> tuple[list[list[dict]], list[dict]]:
    """Complete-link grouping prevents a bridge event merging two distinct families."""
    groups: list[list[dict]] = []
    possible = []
    for candidate in sorted(candidates, key=lambda c: (c["start_utc"], c["case_id"], c["source_event_id"])):
        matches = []
        for i, group in enumerate(groups):
            evidence = [overlap_evidence(candidate, other) for other in group]
            if all(item is not None and item["duplicate"] for item in evidence):
                matches.append(i)
        if len(matches) > 1:
            raise ValueError("候选事件与多个去重组匹配，需人工复核")
        if matches:
            groups[matches[0]].append(candidate)
        else:
            groups.append([candidate])
    # Report non-duplicate spatial overlap for later review, never auto-merge it.
    for i, a in enumerate(candidates):
        for b in candidates[i+1:]:
            evidence = overlap_evidence(a, b)
            if evidence and not evidence["duplicate"] and evidence["smaller_event_containment"] >= POSSIBLE_MIN_CONTAINMENT:
                possible.append({"left_source": a["source_key"], "right_source": b["source_key"], **evidence})
    return groups, possible


def canonical_candidate(group: list[dict]) -> dict:
    """Prefer an uncensored and more complete observing window, then a fixed tie-break."""
    return sorted(group, key=lambda c: (int(c["left_time_censored"]) + int(c["right_time_censored"]),
                                        -len(c["cells"]), -c["sampled_span_hours"], c["source_key"]))[0]


def load_candidates(case: dict, feature_entry: dict, coverage: dict) -> list[dict]:
    feature_path = checked_path(feature_entry["json"], feature_entry["json_sha256"])
    feature_data = read_json(feature_path)
    parent = RUN_ROOT / case["case_id"] / "climatology_p95"
    latest = read_json(parent / "latest.json")
    folder = parent / latest["directory"]
    manifest = verify_run(folder)
    if (manifest["run_id"] != feature_entry["source_run_id"] or latest["run_id"] != manifest["run_id"] or
            feature_data["source_run_id"] != manifest["run_id"] or
            feature_data["source_manifest_sha256"] != sha256(folder / "manifest.json") or
            feature_data["status"] != "complete"):
        raise ValueError(f"特征表与当前B运行不一致: {case['case_id']}")
    event_data = read_json(folder / "region/events.json")
    by_event = {item["event_id"]: item for item in event_data}
    features = [item for item in feature_data["features"] if item["event_type"] == "regional_compound_family"]
    if len(by_event) != len(features) or set(by_event) != {item["event_id"] for item in features}:
        raise ValueError(f"区域事件族与特征表不一致: {case['case_id']}")
    candidates = []
    with xr.open_dataset(folder / "region/event_masks.nc", engine="h5netcdf") as mask:
        for feature in features:
            eid = feature["event_id"]
            event = by_event[eid]
            if any(feature[key] != event[key] for key in ("start_utc", "end_utc", "sampled_span_hours")):
                raise ValueError(f"事件起止与特征表不一致: {eid}")
            if (feature["typhoon_association"]["status"] != event["association"] or
                    feature["baseline_id"] != case["baseline_id"] or
                    feature["storm_id"] != case["storm_id"]):
                raise ValueError(f"关联状态或身份与来源不一致: {eid}")
            cells = event_cells(mask, eid)
            if len({c[0] for c in cells}) != feature["common_exceedance"]["sample_count"]:
                raise ValueError(f"事件掩膜时次与特征表不一致: {eid}")
            if (event["left_time_censored"] != (event["start_utc"] == coverage["analysis_start_utc"]) or
                    event["right_time_censored"] != (event["end_utc"] == coverage["analysis_end_utc"])):
                raise ValueError(f"窗口截断标记与A案例边界不一致: {eid}")
            candidate = {"case_id": case["case_id"], "source_run_id": manifest["run_id"],
                         "source_event_id": eid, "source_key": f"{case['case_id']}:{manifest['run_id']}:{eid}",
                         "storm_id": case["storm_id"], "rule_version": feature["rule_version"],
                         "threshold_mode": feature["threshold_mode"], "baseline_id": feature["baseline_id"],
                         "start_utc": feature["start_utc"], "end_utc": feature["end_utc"],
                         "sampled_span_hours": feature["sampled_span_hours"],
                         "left_time_censored": event["left_time_censored"],
                         "right_time_censored": event["right_time_censored"],
                         "spatial_boundary_touched": event["spatial_boundary_touched"],
                         "association_status": event["association"],
                         "feature": feature, "cells": cells,
                         "feature_json_sha256": feature_entry["json_sha256"],
                         "event_masks_sha256": sha256(folder / "region/event_masks.nc")}
            candidate["cell_fingerprint"] = cell_fingerprint(candidate)
            candidates.append(candidate)
    return candidates


def catalog_event(group: list[dict], coverage_by_case: dict[str, dict]) -> dict:
    chosen = canonical_candidate(group)
    fingerprint = chosen["cell_fingerprint"]
    year = pd.Timestamp(chosen["start_utc"]).year
    catalog_id = f"WWF-{year}-{fingerprint[:16]}"
    members = []
    for source in sorted(group, key=lambda c: c["source_key"]):
        members.append({"case_id": source["case_id"], "storm_id": source["storm_id"],
                        "source_run_id": source["source_run_id"], "source_event_id": source["source_event_id"],
                        "source_key": source["source_key"], "cell_fingerprint": source["cell_fingerprint"],
                        "left_time_censored": source["left_time_censored"],
                        "right_time_censored": source["right_time_censored"],
                        "association_status": source["association_status"]})
    temporal_flags = [name for name in ("left_time_censored", "right_time_censored") if chosen[name]]
    group_start = min(coverage_by_case[member["case_id"]]["analysis_start_utc"] for member in group)
    group_end = max(coverage_by_case[member["case_id"]]["analysis_end_utc"] for member in group)
    record = {"catalog_id": catalog_id, "catalog_schema_version": CATALOG_SCHEMA_VERSION,
              "identity_method": "sha256 of canonical member's sorted (UTC hour, half-degree latitude, half-degree longitude) event cells plus rule/threshold/baseline",
              "identity_sha256": fingerprint,
              "canonical_case_id": chosen["case_id"], "canonical_source_run_id": chosen["source_run_id"],
              "canonical_source_event_id": chosen["source_event_id"],
              "case_ids": sorted({member["case_id"] for member in group}),
              "storm_ids": sorted({member["storm_id"] for member in group}),
              "threshold_mode": chosen["threshold_mode"], "rule_version": chosen["rule_version"],
              "baseline_id": chosen["baseline_id"],
              "start_utc": chosen["start_utc"], "end_utc": chosen["end_utc"],
              "sampled_span_hours": chosen["sampled_span_hours"],
              "maximum_instant_area_km2": chosen["feature"]["maximum_instant_area_km2"],
              "wind_peak": chosen["feature"]["wind_peak"], "wave_peak": chosen["feature"]["wave_peak"],
              "common_exceedance_sample_count": chosen["feature"]["common_exceedance"]["sample_count"],
              "split_node_count": chosen["feature"]["branching"]["split_node_count"],
              "merge_node_count": chosen["feature"]["branching"]["merge_node_count"],
              "association_status": chosen["association_status"],
              "association_evidence": chosen["feature"]["typhoon_association"],
              "source_members": members, "duplicate_source_count": len(group)-1,
              "source_window_union_start_utc": group_start, "source_window_union_end_utc": group_end,
              "time_boundary_status": "truncated" if temporal_flags else "not_time_censored_in_selected_window",
              "time_boundary_flags": temporal_flags,
              "needs_window_extension": bool(temporal_flags),
              "spatial_boundary_touched": chosen["spatial_boundary_touched"],
              "case_coverage": [coverage_by_case[case_id] for case_id in sorted({c["case_id"] for c in group})],
              "path_quality_by_case": [{"case_id": case_id,
                                        "track_quality_status": coverage_by_case[case_id]["track_quality_status"],
                                        "track_no_source_fix_times": coverage_by_case[case_id]["track_no_source_fix_times"]}
                                       for case_id in sorted({c["case_id"] for c in group})],
              "quality": chosen["feature"]["quality"]}
    return record


def build() -> dict:
    delivery = read_json(CATALOG_INPUT)
    summary = read_json(FEATURE_SUMMARY)
    if (delivery.get("status") != "ready_verified" or summary.get("status") != "complete" or
            summary.get("catalog_sha256") != sha256(CATALOG_INPUT)):
        raise ValueError("A交付目录或第三步特征表未就绪")
    cases = delivery["cases"]
    if len(cases) != 3 or {case["case_id"] for case in cases} != {"BAVI202609", "MUIFA202212", "BEBINCA202413"}:
        raise ValueError("本阶段交付目录案例集合不符合预期")
    by_case = {entry["case_id"]: entry for entry in summary["cases"]}
    if set(by_case) != {case["case_id"] for case in cases}:
        raise ValueError("特征表案例集合与A交付目录不同")
    coverage = {case["case_id"]: case_coverage(case) for case in cases}
    candidates = [candidate for case in cases for candidate in load_candidates(case, by_case[case["case_id"]], coverage[case["case_id"]])]
    groups, possible = group_candidates(candidates)
    events = sorted((catalog_event(group, coverage) for group in groups), key=lambda e: (e["start_utc"], e["catalog_id"]))
    if len({e["catalog_id"] for e in events}) != len(events):
        raise ValueError("目录ID发生碰撞")
    result = {"status": "complete", "catalog_schema_version": CATALOG_SCHEMA_VERSION,
              "catalog_scope": "three selected post-baseline typhoon case windows; not a complete historical census",
              "event_unit": "independent retained regional wind-wave event family; fixed-point events are not separate catalog entries",
              "dedup_rule": {"same_rule_threshold_baseline_required": True,
                             "minimum_shared_utc_times": DUPLICATE_MIN_SHARED_TIMES,
                             "minimum_smaller_event_cell_time_containment": DUPLICATE_MIN_CONTAINMENT,
                             "grouping": "complete-link; every pair in a duplicate group must qualify"},
              "source_catalog_sha256": sha256(CATALOG_INPUT),
              "source_feature_summary_sha256": sha256(FEATURE_SUMMARY),
              "builder_sha256": sha256(Path(__file__)),
              "source_case_count": len(cases), "source_regional_event_count": len(candidates),
              "independent_event_count": len(events),
              "duplicate_source_count": len(candidates)-len(events),
              "possible_duplicate_review_count": len(possible),
              "case_coverage": [coverage[c["case_id"]] for c in cases],
              "possible_duplicate_pairs": possible, "events": events}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    json_path = OUTPUT / "catalog.json"
    if json_path.exists() and read_json(json_path) != result:
        raise ValueError("现有目录内容与本次生成不同，请发布新目录版本")
    if not json_path.exists():
        write_json(json_path, result)
    csv_path = OUTPUT / "catalog.csv"
    columns = ["catalog_id", "canonical_case_id", "canonical_source_run_id", "canonical_source_event_id",
               "case_ids_json", "storm_ids_json", "start_utc", "end_utc", "sampled_span_hours",
               "threshold_mode", "rule_version", "baseline_id", "maximum_instant_area_km2",
               "wind_peak_ms", "wave_peak_m", "common_exceedance_sample_count",
               "split_node_count", "merge_node_count", "association_status",
               "time_boundary_status", "needs_window_extension", "spatial_boundary_touched",
               "track_quality_status", "track_no_source_fix_times", "expected_times", "actual_times",
               "wind_valid_samples", "wave_valid_samples", "joint_valid_samples",
               "duplicate_source_count", "quality_flags_json"]
    rows = []
    for event in events:
        cov = coverage[event["canonical_case_id"]]
        rows.append({"catalog_id": event["catalog_id"], "canonical_case_id": event["canonical_case_id"],
                     "canonical_source_run_id": event["canonical_source_run_id"],
                     "canonical_source_event_id": event["canonical_source_event_id"],
                     "case_ids_json": json.dumps(event["case_ids"]),
                     "storm_ids_json": json.dumps(event["storm_ids"]),
                     "start_utc": event["start_utc"], "end_utc": event["end_utc"],
                     "sampled_span_hours": event["sampled_span_hours"],
                     "threshold_mode": event["threshold_mode"], "rule_version": event["rule_version"],
                     "baseline_id": event["baseline_id"],
                     "maximum_instant_area_km2": event["maximum_instant_area_km2"],
                     "wind_peak_ms": event["wind_peak"]["value"], "wave_peak_m": event["wave_peak"]["value"],
                     "common_exceedance_sample_count": event["common_exceedance_sample_count"],
                     "split_node_count": event["split_node_count"], "merge_node_count": event["merge_node_count"],
                     "association_status": event["association_status"],
                     "time_boundary_status": event["time_boundary_status"],
                     "needs_window_extension": event["needs_window_extension"],
                     "spatial_boundary_touched": event["spatial_boundary_touched"],
                     "track_quality_status": cov["track_quality_status"],
                     "track_no_source_fix_times": cov["track_no_source_fix_times"],
                     "expected_times": cov["expected_times"], "actual_times": cov["actual_times"],
                     "wind_valid_samples": cov["wind_valid_samples"], "wave_valid_samples": cov["wave_valid_samples"],
                     "joint_valid_samples": cov["joint_valid_samples"],
                     "duplicate_source_count": event["duplicate_source_count"],
                     "quality_flags_json": json.dumps(event["quality"]["flags"], ensure_ascii=False)})
    if not csv_path.exists():
        with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader(); writer.writerows(rows)
    else:
        with csv_path.open("r", newline="", encoding="utf-8-sig") as handle:
            existing = list(csv.DictReader(handle))
        if [row["catalog_id"] for row in existing] != [row["catalog_id"] for row in rows]:
            raise ValueError("现有目录CSV与本次事件集合不同，请发布新版本")
    index = {"status": "complete", "catalog_schema_version": CATALOG_SCHEMA_VERSION,
             "created_at_utc": datetime.now(timezone.utc).isoformat(),
             "json": json_path.relative_to(ROOT).as_posix(), "json_sha256": sha256(json_path),
             "csv": csv_path.relative_to(ROOT).as_posix(), "csv_sha256": sha256(csv_path),
             "independent_event_count": len(events), "duplicate_source_count": len(candidates)-len(events)}
    write_json(OUTPUT / "index.json", index)
    return index


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(build(), ensure_ascii=False, indent=2))
