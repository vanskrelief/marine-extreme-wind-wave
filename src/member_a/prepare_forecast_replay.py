"""Screen real four-cycle forecast replay candidates without assigning storm identity."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import xarray as xr

from .publish_forecast_catalog import ROOT, digest


CATALOG_POINTER = ROOT / "outputs/member_A_stage3/forecast_catalog/latest.json"
OUT = ROOT / "outputs/member_A_stage3/replay_candidates"
FOCUS = {"latitude_min": 24.0, "latitude_max": 29.0,
         "longitude_min": 127.0, "longitude_max": 132.0}
SCREEN_WIND = 17.2
SCREEN_HS = 4.0


def canonical(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def iso(value: np.datetime64) -> str:
    return np.datetime_as_string(value, unit="s") + "Z"


def load_catalog() -> tuple[dict, dict]:
    pointer = json.loads(CATALOG_POINTER.read_text(encoding="utf-8"))
    path = (ROOT / pointer["index_path"]).resolve()
    if not path.is_relative_to(ROOT.resolve()) or digest(path) != pointer["index_sha256"]:
        raise ValueError("forecast catalog pointer/hash invalid")
    index = json.loads(path.read_text(encoding="utf-8"))
    if index["catalog_schema_version"] != "1.1" or index["status"] != "complete":
        raise ValueError("expected a complete Stage 3 catalog 1.1")
    return pointer, index


def load_cycle(row: dict) -> dict:
    if row["status"] != "complete" or row["missing_fields"]:
        raise ValueError(f"incomplete cycle: {row['cycle_id']}")
    for path_key, hash_key in (("manifest_path", "manifest_sha256"), ("cube_path", "cube_sha256")):
        path = (ROOT / row[path_key]).resolve()
        if not path.is_relative_to(ROOT.resolve()) or digest(path) != row[hash_key]:
            raise ValueError(f"file missing or hash mismatch: {row['cycle_id']} {path_key}")
    with xr.open_dataset(ROOT / row["cube_path"], engine="h5netcdf") as opened:
        ds = opened.load()
    times = np.asarray(ds.valid_time.values, dtype="datetime64[ns]")
    init = np.datetime64(row["init_time"].replace("Z", ""), "ns")
    leads = np.asarray(row["lead_hours_actual"], dtype=int)
    if (len(times) != 25 or not np.array_equal(ds.lead_hours.values, leads)
            or not np.array_equal(times, init + leads.astype("timedelta64[h]"))):
        raise ValueError(f"cycle time coordinate mismatch: {row['cycle_id']}")
    return {"times": times, "latitude": ds.latitude.values, "longitude": ds.longitude.values,
            "wind": ds.u10_speed.values, "hs": ds.hs.values,
            "wind_valid": ds.wind_valid.values.astype(bool),
            "wave_valid": ds.wave_valid.values.astype(bool),
            "joint_valid": ds.joint_valid.values.astype(bool)}


def sample(cube: dict, times: list[np.datetime64], lat_index: np.ndarray, lon_index: np.ndarray) -> dict:
    positions = {time: i for i, time in enumerate(cube["times"])}
    indices = np.array([positions[time] for time in times], dtype=int)
    ix = np.ix_(indices, lat_index, lon_index)
    return {key: cube[key][ix] for key in ("wind", "hs", "wind_valid", "wave_valid", "joint_valid")}


def peak(field: np.ndarray, valid: np.ndarray, times: list[np.datetime64], lat: np.ndarray, lon: np.ndarray) -> dict | None:
    values = np.where(valid, field, np.nan)
    if not np.isfinite(values).any():
        return None
    t, y, x = np.unravel_index(np.nanargmax(values), values.shape)
    return {"value": float(values[t, y, x]), "valid_time": iso(times[t]),
            "latitude": float(lat[y]), "longitude": float(lon[x])}


def assess_group(rows: list[dict], cubes: dict[str, dict]) -> dict:
    cycle_ids = [r["cycle_id"] for r in rows]
    time_sets = [set(cubes[c]["times"]) for c in cycle_ids]
    common = sorted(set.intersection(*time_sets))
    if not common:
        raise ValueError(f"no shared valid time: {cycle_ids}")
    lat = cubes[cycle_ids[0]]["latitude"]
    lon = cubes[cycle_ids[0]]["longitude"]
    if any(not np.array_equal(cubes[c]["latitude"], lat) or not np.array_equal(cubes[c]["longitude"], lon) for c in cycle_ids):
        raise ValueError("four-cycle grid mismatch")
    focus_y = np.where((lat >= FOCUS["latitude_min"]) & (lat <= FOCUS["latitude_max"]))[0]
    focus_x = np.where((lon >= FOCUS["longitude_min"]) & (lon <= FOCUS["longitude_max"]))[0]
    full_y, full_x = np.arange(len(lat)), np.arange(len(lon))
    masks = []
    cycle_stats = []
    for row in rows:
        cube = cubes[row["cycle_id"]]
        focus = sample(cube, common, focus_y, focus_x)
        full = sample(cube, common, full_y, full_x)
        mask = focus["joint_valid"] & (focus["wind"] >= SCREEN_WIND) & (focus["hs"] >= SCREEN_HS)
        masks.append(mask)
        denom_focus = focus["joint_valid"].size
        denom_full = full["joint_valid"].size
        cycle_stats.append({
            "cycle_id": row["cycle_id"], "init_time": row["init_time"],
            "manifest_path": row["manifest_path"], "manifest_sha256": row["manifest_sha256"],
            "cube_path": row["cube_path"], "cube_sha256": row["cube_sha256"],
            "ready_at": row["availability"]["ready_at"],
            "focus_wind_valid_fraction": float(focus["wind_valid"].sum() / denom_focus),
            "focus_wave_valid_fraction": float(focus["wave_valid"].sum() / denom_focus),
            "focus_joint_valid_fraction": float(focus["joint_valid"].sum() / denom_focus),
            "full_domain_joint_valid_fraction": float(full["joint_valid"].sum() / denom_full),
            "screen_joint_cell_times": int(mask.sum()),
            "screen_joint_frames": int(mask.any(axis=(1, 2)).sum()),
            "screen_joint_cell_times_on_east_domain_edge": int((full["joint_valid"] & (full["wind"] >= SCREEN_WIND) & (full["hs"] >= SCREEN_HS))[:, :, -1].sum()),
            "focus_wind_peak": peak(focus["wind"], focus["wind_valid"], common, lat[focus_y], lon[focus_x]),
            "focus_hs_peak": peak(focus["hs"], focus["wave_valid"], common, lat[focus_y], lon[focus_x]),
        })
    intersection = np.logical_and.reduce(masks)
    union = np.logical_or.reduce(masks)
    iou = float(intersection.sum() / union.sum()) if union.any() else None
    reasons = []
    if len(common) < 13:
        reasons.append("shared_valid_time_below_36h")
    if any(s["focus_joint_valid_fraction"] < 0.95 for s in cycle_stats):
        reasons.append("focus_joint_coverage_below_95pct")
    if any(s["screen_joint_frames"] < 3 for s in cycle_stats):
        reasons.append("screened_joint_wind_wave_in_fewer_than_3_frames")
    if iou is None or iou < 0.1:
        reasons.append("four_cycle_screen_mask_iou_below_0p1")
    score = round(iou * min(s["screen_joint_cell_times"] for s in cycle_stats), 6) if not reasons else None
    ready_values = [s["ready_at"] for s in cycle_stats]
    ready_known = all(value is not None for value in ready_values)
    ready_monotonic = all(a < b for a, b in zip(ready_values, ready_values[1:])) if ready_known else None
    all_ready_at = max(ready_values) if ready_known else None
    causally_available_times = ([iso(t) for t in common if iso(t) >= all_ready_at]
                                if all_ready_at else [])
    return {
        "cycle_ids": cycle_ids,
        "status": "four_cycle_forecast_candidate" if not reasons else "screened_out",
        "screen_out_reasons": reasons,
        "shared_valid_time_start": iso(common[0]),
        "shared_valid_time_end": iso(common[-1]),
        "shared_valid_time_count": len(common),
        "shared_sample_span_hours": int((common[-1] - common[0]) / np.timedelta64(1, "h")),
        "four_cycle_screen_mask_iou_focus": iou,
        "screening_rank_score": score,
        "all_four_ready_at": all_ready_at,
        "ready_times_monotonic_with_init_time": ready_monotonic,
        "common_future_valid_time_start_after_all_ready": causally_available_times[0] if causally_available_times else None,
        "common_future_valid_time_count_after_all_ready": len(causally_available_times),
        "replay_mode": "ordered_live_cycle_replay_candidate" if ready_monotonic else "retrospective_cycle_comparison_only",
        "cycles": cycle_stats,
        "typhoon_case_status": "pending_cycle_time_track_evidence",
    }


def build() -> dict:
    pointer, catalog = load_catalog()
    rows = [r for r in catalog["cycles"] if r["status"] == "complete"]
    cubes = {r["cycle_id"]: load_cycle(r) for r in rows}
    groups = []
    for index in range(len(rows) - 3):
        group = rows[index:index + 4]
        starts = [datetime.strptime(r["cycle_id"], "%Y%m%d%H") for r in group]
        if any(starts[j + 1] - starts[j] != timedelta(hours=6) for j in range(3)):
            continue
        groups.append(assess_group(group, cubes))
    ranked = sorted((g for g in groups if g["screening_rank_score"] is not None),
                    key=lambda g: (-g["screening_rank_score"], g["cycle_ids"]))
    return {
        "schema_version": "1.1", "status": "complete",
        "source_catalog_path": pointer["index_path"],
        "source_catalog_sha256": pointer["index_sha256"],
        "selection_scope": "exploratory four-cycle forecast replay screening; no event identity or causal attribution",
        "domain": {"latitude_min": 20.0, "latitude_max": 34.0,
                   "longitude_min": 118.0, "longitude_max": 132.0},
        "exploratory_focus_box": FOCUS,
        "screening_thresholds_only": {"wind_speed_ms": SCREEN_WIND, "hs_m": SCREEN_HS,
                                       "meaning": "historical test thresholds for candidate screening, not climatological extremes or operational limits"},
        "selection_rule": "four adjacent 6-hour cycles; >=13 common 3-hour valid times; >=95% focus joint coverage in each; >=3 focus coexceedance frames in each; four-way focus space-time IoU >=0.1; rank by IoU times smallest cycle cell-time count; report availability order separately",
        "groups_considered": groups,
        "ranked_candidate_cycle_ids": [g["cycle_ids"] for g in ranked],
        "primary_cycle_ids": ranked[0]["cycle_ids"] if ranked else None,
        "primary_replay_mode": ranked[0]["replay_mode"] if ranked else None,
        "typhoon_case_status": "not_confirmed_pending_operational_track_evidence",
    }


def publish(report: dict) -> dict:
    data = canonical(report)
    hash_value = hashlib.sha256(data).hexdigest()
    folder = OUT / "releases" / hash_value[:16]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "candidates.json"
    if target.is_file():
        if target.read_bytes() != data:
            raise ValueError("candidate release collision")
    else:
        temporary = target.with_suffix(".json.tmp")
        temporary.write_bytes(data)
        temporary.replace(target)
    pointer = {"status": "complete", "schema_version": report["schema_version"],
               "path": target.relative_to(ROOT).as_posix(), "sha256": hash_value,
               "source_catalog_sha256": report["source_catalog_sha256"],
               "primary_cycle_ids": report["primary_cycle_ids"],
               "primary_replay_mode": report["primary_replay_mode"],
               "typhoon_case_status": report["typhoon_case_status"]}
    temp = OUT / "latest.json.tmp"
    temp.write_text(json.dumps(pointer, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(OUT / "latest.json")
    return pointer


def verify() -> dict:
    pointer = json.loads((OUT / "latest.json").read_text(encoding="utf-8"))
    target = (ROOT / pointer["path"]).resolve()
    if not target.is_relative_to(ROOT.resolve()) or digest(target) != pointer["sha256"]:
        raise ValueError("candidate pointer/hash invalid")
    report = json.loads(target.read_text(encoding="utf-8"))
    catalog_path = (ROOT / report["source_catalog_path"]).resolve()
    if not catalog_path.is_relative_to(ROOT.resolve()) or digest(catalog_path) != report["source_catalog_sha256"]:
        raise ValueError("source catalog changed")
    for group in report["groups_considered"]:
        for row in group["cycles"]:
            for path_key, hash_key in (("manifest_path", "manifest_sha256"), ("cube_path", "cube_sha256")):
                path = (ROOT / row[path_key]).resolve()
                if not path.is_relative_to(ROOT.resolve()) or digest(path) != row[hash_key]:
                    raise ValueError(f"candidate input changed: {row['cycle_id']} {path_key}")
    return {"status": "passed", "candidate_sha256": pointer["sha256"],
            "groups_considered": len(report["groups_considered"]),
            "qualified": len(report["ranked_candidate_cycle_ids"]),
            "primary_cycle_ids": report["primary_cycle_ids"]}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if args.verify_only:
        print(json.dumps(verify(), ensure_ascii=False, indent=2))
        return
    report = build()
    pointer = publish(report)
    print(json.dumps({"groups_considered": len(report["groups_considered"]),
                      "qualified": len(report["ranked_candidate_cycle_ids"]),
                      "primary_cycle_ids": report["primary_cycle_ids"],
                      "pointer": pointer}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
