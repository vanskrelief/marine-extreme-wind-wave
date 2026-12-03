"""Freeze P4-03A inputs and audit exact UTC coverage before computing any scores."""
from collections import defaultdict
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import xarray as xr

from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path

ROOT = Path(__file__).resolve().parents[1]
CYCLES = {
    "2026092606": "same_process_integration",
    "2026092612": "same_process_integration",
    "2026092618": "same_process_integration",
    "2026092700": "same_process_integration",
    "2026101200": "zero_forecast_event_control_candidate",
    "2026110200": "vis_display_regression",
}
LEADS = tuple(range(0, 73, 3))
LAT = np.arange(34, 19.5, -0.5)
LON = np.arange(118, 132.5, 0.5)
REFERENCE_ROOTS = ("data/raw/era5", "data/processed/era5", "data/reference", "data/processed/ocean_support")
EXCLUDED_DIRS = {"climatology_2001_2020", "expanded_climatology"}
FIELDS = ("u10", "v10", "hs")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checked(root, path, sha256):
    file = safe_path(root, path)
    require(digest(file) == sha256, f"SHA-256 mismatch: {file}")
    return file


def utc(value):
    return np.datetime_as_string(np.datetime64(value, "s"), unit="s") + "Z"


def expected_times(cycle):
    start = datetime.strptime(cycle, "%Y%m%d%H").isoformat()
    return [utc(np.datetime64(start) + np.timedelta64(lead, "h")) for lead in LEADS]


def checked_ref(ref):
    return checked(ROOT, ref["path"], ref["sha256"])


def forecast_inventory(contract_path, contract_hash):
    source = read_json(checked(ROOT, contract_path, contract_hash))["source"]
    path = checked(ROOT, source["entry"], source["manifest_sha256"])
    manifest = read_json(path)
    require(manifest["status"] == "complete" and manifest["run_id"] == source["run_id"]
            and canonical_id(manifest["identity"]) == source["run_id"], "Mixed forecast release")
    index_path = checked(path.parent, "index.json", manifest["files"]["index.json"])
    index = read_json(index_path)
    require(index["run_id"] == source["run_id"], "Mixed forecast index")
    summaries, coverage = [], []
    for cycle, role in CYCLES.items():
        require(cycle in source["cycles"], f"Candidate not in frozen release: {cycle}")
        refs = {}
        for name in ("input_context.json", "events.json", "event_masks.nc", "manifest.json"):
            ref = index["entries"][f"events/cycles/{cycle}/{name}"]
            require(manifest["files"][ref["path"]] == ref["sha256"], f"Mixed entry: {cycle}/{name}")
            file = checked(path.parent, ref["path"], ref["sha256"])
            refs[name] = {"path": file.relative_to(ROOT).as_posix(), "sha256": ref["sha256"]}
        context = read_json(checked_ref(refs["input_context.json"]))
        events = read_json(checked_ref(refs["events.json"]))
        record = context["input_record"]
        archive_ref = {"path": record["manifest_path"], "sha256": record["manifest_sha256"]}
        cube_ref = {"path": record["cube_path"], "sha256": record["cube_sha256"]}
        archive = read_json(checked_ref(archive_ref))
        require(archive["cycle"] == record["cycle_id"] == cycle and archive["status"] == "complete"
                and archive["nc_sha256"] == cube_ref["sha256"], f"Archive identity mismatch: {cycle}")
        field_inventory = [(r["param"], r["step"]) for r in archive["files"]]
        require(len(field_inventory) == 75 and set(field_inventory) ==
                {(param, lead) for param in ("10u", "10v", "swh") for lead in LEADS},
                f"Incorrect raw inventory: {cycle}")
        for ref in archive["files"]:
            checked_ref(ref)
        times = expected_times(cycle)
        require([r["valid_time_utc"] for r in context["coverage_by_time"]] == times
                and [r["lead_hours"] for r in context["coverage_by_time"]] == list(LEADS),
                f"Published time mismatch: {cycle}")
        require(utc(np.datetime64(record["init_time_utc"].replace("Z", ""))) == times[0],
                f"Start time mismatch: {cycle}")
        threshold_refs = {r["sha256"]: r for r in context["source_refs"] if r["path"].endswith("/thresholds.nc")}
        used = {}
        with xr.open_dataset(checked_ref(cube_ref), engine="h5netcdf") as cube, xr.open_dataset(
                checked_ref(refs["event_masks.nc"]), engine="h5netcdf") as masks:
            for ds in (cube, masks):
                require(np.array_equal(ds.latitude, LAT) and np.array_equal(ds.longitude, LON)
                        and np.array_equal(ds.lead_hours, LEADS)
                        and [utc(t) for t in ds.valid_time.values] == times, f"Grid or time mismatch: {cycle}")
            for field in FIELDS:
                require(np.array_equal(cube[field], masks[field], equal_nan=True),
                        f"Published physical field differs from archive: {cycle}/{field}")
            for position, row in enumerate(context["coverage_by_time"]):
                month = int(times[position][5:7])
                require(row["utc_month"] == month, f"Threshold UTC month mismatch: {cycle}")
                sha = row["baseline_sha256"]
                if sha not in used:
                    ref = threshold_refs[sha]
                    with xr.open_dataset(checked_ref(ref), engine="h5netcdf") as ds:
                        require(month in ds.month.values and np.array_equal(ds.latitude, LAT)
                                and np.array_equal(ds.longitude, LON), f"Baseline grid/month mismatch: {cycle}")
                        used[sha] = (ref, ds.sel(month=month).load())
                baseline = used[sha][1]
                require(int(baseline.month) == month, f"Unexpected threshold month: {cycle}")
                for field in ("wind_threshold_ms", "hs_threshold_m"):
                    require(np.array_equal(masks[field].isel(valid_time=position), baseline[field],
                                           equal_nan=True), f"Published threshold mismatch: {cycle}/{field}")
                coverage.append({
                    "cycle_id": cycle, "init_time_utc": times[0], "valid_time_utc": times[position],
                    "lead_hours": LEADS[position], "utc_month": month, "sample_role": role,
                    "baseline_id": row["baseline_id"], "baseline_sha256": sha,
                    **{field: row[field] for field in ("grid_cells", "wind_valid_cells", "wave_valid_cells",
                       "analysis_valid_cells", "joint_threshold_missing_cells")},
                })
        summaries.append({
            "cycle_id": cycle, "init_time_utc": times[0], "valid_time_start_utc": times[0],
            "valid_time_end_utc": times[-1], "sample_role": role, "independent_scoring_eligible": False,
            "event_version_ids": [e["event_version_id"] for e in events], "expected_frame_count": len(times),
            "archive_manifest": archive_ref, "forecast_cube": cube_ref, "published_files": refs,
            "baselines": [ref for ref, _ in used.values()], "raw_grib_sha256_checked": len(field_inventory),
        })
    return {"contract_path": contract_path, "contract_sha256": contract_hash, "source": source}, summaries, coverage


def scan_reference(targets):
    """Inventory local files by decoded times. Potential matches still need provenance review."""
    results = []
    for root in REFERENCE_ROOTS:
        for path in sorted((ROOT/root).rglob("*")):
            if path.suffix.lower() not in {".nc", ".nc4", ".grib", ".grib2", ".grb", ".zip"}:
                continue
            rel = path.relative_to(ROOT)
            if EXCLUDED_DIRS.intersection(rel.parts):
                continue
            row = {"path": rel.as_posix()}
            if path.suffix.lower() not in {".nc", ".nc4"}:
                results.append({**row, "status": "uninspected_container"})
                continue
            try:
                with xr.open_dataset(path, engine="h5netcdf") as ds:
                    time = next((ds[key] for key in ("valid_time", "time") if key in ds.coords), None)
                    fields = [key for key in ("u10", "v10", "swh", "hs") if key in ds.data_vars]
                    if time is None or not fields:
                        results.append({**row, "status": "no_physical_time_series"})
                        continue
                    require(time.dtype.kind == "M", f"Not decoded UTC: {path}")
                    times = {utc(t) for t in time.values.ravel()}
                    lat = next((ds[key] for key in ("latitude", "lat") if key in ds.coords), None)
                    lon = next((ds[key] for key in ("longitude", "lon") if key in ds.coords), None)
                    grid = lat is not None and lon is not None and np.isin(LAT, lat).all() and np.isin(LON, lon).all()
                    hits = sorted(times & targets)
                    results.append({**row, "status": "candidate_requires_provenance" if hits else "outside_target_times",
                                    "fields": fields, "start_utc": min(times), "end_utc": max(times),
                                    "frame_count": len(times), "grid_contains_target": bool(grid),
                                    "overlap_times_utc": hits})
            except (OSError, ValueError) as exc:
                results.append({**row, "status": "unreadable", "reason": str(exc)})
    return results


def missing_requests(times):
    """Group exact missing UTC dates with the same hour set, without requesting extra times."""
    by_day = defaultdict(list)
    for value in sorted(times):
        by_day[value[:10]].append(value[11:16])
    groups = defaultdict(list)
    for day, hours in by_day.items():
        groups[(day[:7], tuple(hours))].append(day[-2:])
    requests = []
    for (month, hours), days in groups.items():
        for field, variables in (
            ("wind", ["10m_u_component_of_wind", "10m_v_component_of_wind"]),
            ("wave", ["significant_height_of_combined_wind_waves_and_swell"]),
        ):
            requests.append({
                "request_id": f"{month}-{days[0]}-{days[-1]}-{field}",
                "scope": "defer_until_full_window_available" if month == "2026-11" else "first_batch",
                "dataset": "reanalysis-era5-single-levels",
                "frame_count": len(days)*len(hours),
                "request": {"product_type": ["reanalysis"], "variable": variables, "year": [month[:4]],
                            "month": [month[-2:]], "day": days, "time": list(hours),
                            "area": [34, 118, 20, 132], "data_format": "netcdf", "download_format": "unarchived"},
            })
    return requests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    destination = safe_path(ROOT, args.out)
    require(destination.is_relative_to(ROOT/"outputs/p4_03a_audit") and not destination.exists(),
            "Use a new directory below outputs/p4_03a_audit")
    frozen, cycles, coverage = forecast_inventory(args.contract, args.sha256)
    targets = {row["valid_time_utc"] for row in coverage}
    inventory = scan_reference(targets)
    unresolved = [r for r in inventory if r["status"] in {
        "candidate_requires_provenance", "uninspected_container", "unreadable"}]
    require(not unresolved, f"Review local reference candidates before generating missing-data requests: {unresolved}")
    for row in coverage:
        row.update(reference_product="ERA5_or_ERA5T_pending_provenance", wind_reference_available=False,
                   wave_reference_available=False, pair_status="blocked_missing_reference",
                   missing_reason="no_local_contemporaneous_era5_wind_or_wave_at_exact_valid_time")
    for cycle in cycles:
        cycle.update(reference_product="ERA5_or_ERA5T_pending_provenance", verified_wind_frames=0,
                     verified_wave_frames=0, p4_03b_eligible=False)
    result = {
        "schema_version": "p4-03a-coverage-v1", "checked_utc": datetime.now(timezone.utc).isoformat(),
        "frozen_forecast": frozen, "cycles": cycles, "coverage": coverage,
        "reference_roots": REFERENCE_ROOTS, "excluded_climate_dirs": sorted(EXCLUDED_DIRS),
        "local_reference_inventory": inventory, "unique_valid_time_count": len(targets),
        "reference_requests": missing_requests(targets), "scores_generated": False,
    }
    destination.mkdir(parents=True)
    artifact = destination/"coverage.json"
    artifact.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")
    print(json.dumps({"coverage": artifact.relative_to(ROOT).as_posix(), "sha256": digest(artifact),
                      "cycles": len(cycles), "frames": len(coverage), "unique_times": len(targets),
                      "local_reference_files_examined": len(inventory), "requests": len(result["reference_requests"])},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
