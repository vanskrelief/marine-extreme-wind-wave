"""Attach exact-grid historical peak ranks to immutable Member B P95 runs.

Writes a separate, run-bound sidecar; it never edits the hashed B event archive.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from src.member_a.query_monthly_climatology import empirical_percentile
from .run_member_b import ROOT, verify_run
from .threshold_modes import sha256


CATALOG = ROOT / "data/processed/era5/candidate_cases/delivery_catalog.json"
RUN_ROOT = ROOT / "outputs/member_B_stage2"
OUTPUT_ROOT = RUN_ROOT / "peak_percentiles"


def read_json(path: Path) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def peak_details(event: dict, variable: str) -> dict:
    key = "wind_peak" if variable == "u10_speed" else "wave_peak"
    unit = "m/s" if variable == "u10_speed" else "m"
    if event["event_type"] == "regional_compound_family":
        peak = {"value": float(event[key]), "latitude": float(event[key + "_lat"]),
                "longitude": float(event[key + "_lon"]),
                "times_utc": [event[key + "_time_utc"]]}
    elif event["event_type"] == "fixed_point_compound":
        source = event[key]
        if source["units"] != unit:
            raise ValueError(f"峰值单位错误: {event['event_id']}/{key}")
        peak = {"value": float(source["value"]), "latitude": float(event["latitude"]),
                "longitude": float(event["longitude"]), "times_utc": source["times_utc"]}
    else:
        raise ValueError(f"未知事件类型: {event['event_type']}")
    if not np.isfinite(peak["value"]) or peak["value"] < 0 or not peak["times_utc"]:
        raise ValueError(f"峰值或时间无效: {event['event_id']}/{key}")
    times = pd.to_datetime(peak["times_utc"], utc=True)
    start, end = pd.Timestamp(event["start_utc"]), pd.Timestamp(event["end_utc"])
    if any(t < start or t > end for t in times) or len(set(times.month)) != 1:
        raise ValueError(f"峰值时间超出事件或跨月: {event['event_id']}/{key}")
    peak.update(variable=variable, unit=unit, time_utc=times[0].isoformat().replace("+00:00", "Z"),
                month=int(times[0].month))
    return peak


def verify_peak_against_cube(cube: xr.Dataset, peak: dict, event_id: str) -> None:
    observed = cube[peak["variable"]].sel(
        valid_time=pd.Timestamp(peak["time_utc"]).tz_localize(None),
        latitude=peak["latitude"], longitude=peak["longitude"]).item()
    if not np.isfinite(observed) or not np.isclose(observed, peak["value"], rtol=2e-6, atol=2e-5):
        raise ValueError(f"峰值与A案例风浪包不一致: {event_id}/{peak['variable']}")


def query_peak(peak: dict, expected_baseline_id: str) -> dict:
    result = dict(peak, baseline_id=expected_baseline_id, sample_count=None,
                  count_less_or_equal=None, empirical_percentile=None, query_status="pending")
    try:
        rank = empirical_percentile(peak["month"], peak["latitude"], peak["longitude"],
                                    peak["value"], peak["variable"])
    except ValueError as exc:
        if str(exc) != "No valid historical samples at this grid cell":
            raise
        result.update(query_status="no_valid_historical_samples", reason=str(exc))
        return result
    if (rank["baseline_id"] != expected_baseline_id or rank["month"] != peak["month"] or
            rank["latitude"] != peak["latitude"] or rank["longitude"] != peak["longitude"] or
            rank["variable"] != peak["variable"] or rank["value"] != peak["value"] or
            rank["sample_count"] <= 0 or not 0 <= rank["count_less_or_equal"] <= rank["sample_count"]):
        raise ValueError("A经验分位结果与B事件或基准不一致")
    result.update(sample_count=rank["sample_count"], count_less_or_equal=rank["count_less_or_equal"],
                  empirical_percentile=rank["empirical_percentile"],
                  query_status="ok", definition=rank["definition"])
    return result


def enrich_case(case: dict) -> dict:
    case_id = case["case_id"]
    parent = RUN_ROOT / case_id / "climatology_p95"
    latest = read_json(parent / "latest.json")
    if latest["status"] != "complete" or latest["threshold_mode"] != "climatology_p95" or latest["is_demo"]:
        raise ValueError(f"不是完整真实P95运行: {case_id}")
    run_dir = parent / latest["directory"]
    manifest = verify_run(run_dir)
    if manifest["run_id"] != latest["run_id"]:
        raise ValueError(f"B运行指针与归档不一致: {case_id}")
    metadata = read_json(run_dir / "thresholds.json")["metadata"]
    if (metadata["baseline_id"] != case["baseline_id"] or
            metadata["baseline_sha256"] != case["baseline_sha256"]):
        raise ValueError(f"B运行使用的基准与A交付目录不一致: {case_id}")
    cube_path = ROOT / case["case_cube"]
    if sha256(cube_path) != case["case_cube_sha256"]:
        raise ValueError(f"A案例风浪包哈希不一致: {case_id}")
    events = []
    with xr.open_dataset(cube_path, engine="h5netcdf") as cube:
        for source_name in ("region/events.json", "point/point_events.json"):
            for event in read_json(run_dir / source_name):
                if event["run_id"] != manifest["run_id"] or event["threshold_mode"] != "climatology_p95":
                    raise ValueError(f"事件上下文不一致: {event['event_id']}")
                entry = {"event_id": event["event_id"], "event_type": event["event_type"],
                         "case_id": case_id, "source_run_id": manifest["run_id"],
                         "source_event_file": source_name}
                for variable, output_key in (("u10_speed", "wind_peak"), ("hs", "wave_peak")):
                    peak = peak_details(event, variable)
                    verify_peak_against_cube(cube, peak, event["event_id"])
                    if peak["month"] != case["month"]:
                        raise ValueError(f"峰值月份与A交付目录不一致: {event['event_id']}")
                    entry[output_key] = query_peak(peak, case["baseline_id"])
                events.append(entry)
    statuses = Counter(peak["query_status"] for entry in events
                       for peak in (entry["wind_peak"], entry["wave_peak"]))
    output = {"status": "complete" if set(statuses) <= {"ok"} else "partial",
              "case_id": case_id, "source_run_id": manifest["run_id"],
              "source_schema_version": manifest["schema_version"],
              "threshold_mode": "climatology_p95", "baseline_id": case["baseline_id"],
              "reference_start": metadata["reference_start"], "reference_end": metadata["reference_end"],
              "catalog_sha256": sha256(CATALOG), "source_manifest_sha256": sha256(run_dir / "manifest.json"),
              "source_region_events_sha256": sha256(run_dir / "region/events.json"),
              "source_point_events_sha256": sha256(run_dir / "point/point_events.json"),
              "query_script_sha256": sha256(ROOT / "src/member_a/query_monthly_climatology.py"),
              "event_count": len(events), "query_status_counts": dict(statuses),
              "interpretation": "Exact-grid, calendar-month empirical rank; not a joint probability or return period",
              "events": events}
    folder = OUTPUT_ROOT / case_id / manifest["run_id"]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "peak_percentiles.json"
    if path.exists() and read_json(path) != output:
        raise ValueError(f"已有同名峰值分位产物但内容不同: {path}")
    if not path.exists():
        write_json(path, output)
    return {"case_id": case_id, "source_run_id": manifest["run_id"],
            "status": output["status"], "event_count": len(events),
            "query_status_counts": dict(statuses),
            "result": path.relative_to(ROOT).as_posix(), "result_sha256": sha256(path)}


def run() -> dict:
    catalog = read_json(CATALOG)
    if catalog.get("status") != "ready_verified":
        raise ValueError("A交付目录尚未就绪")
    cases = catalog.get("cases", [])
    if len(cases) != 3 or {c["case_id"] for c in cases} != {"BAVI202609", "MUIFA202212", "BEBINCA202413"}:
        raise ValueError("本步骤要求A交付目录中的三个案例")
    results = [enrich_case(case) for case in cases]
    summary = {"status": "complete" if all(r["status"] == "complete" for r in results) else "partial",
               "created_at_utc": datetime.now(timezone.utc).isoformat(),
               "catalog_sha256": sha256(CATALOG), "cases": results}
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    write_json(OUTPUT_ROOT / "summary.json", summary)
    return summary


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    result = run()
    print(json.dumps(result, ensure_ascii=False, indent=2))
