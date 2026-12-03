"""Prepare frozen Stage 2 v2 case windows without changing the v1 delivery."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .prepare_candidate_cases_v2 import normalize_track
from .trial_download_climatology import ROOT, open_raw, save_json, sha256, utc_now


WINDOWS = ROOT / "config/member_a_stage2_v2_windows.json"
SPLIT = ROOT / "config/member_stage2_candidate_split_v1.json"
OLD = ROOT / "data/processed/era5/candidate_cases/delivery_catalog.json"
BASE = ROOT / "data/processed/era5/candidate_cases/stage2_v2"
CATALOG = BASE / "delivery_catalog_v2.json"
CLIM = ROOT / "data/processed/era5/climatology_2001_2020/baselines"
COMBINED_ID = "era5clim-2001_2020-3h-0p5-calendar_month-m08_m09-v1-r01"


def source_paths(year: int, month: int) -> tuple[Path, Path]:
    if (year, month) == (2022, 9):
        folder = ROOT / "data/raw/era5/cases/MUIFA202212"
    elif (year, month) == (2024, 9):
        folder = ROOT / "data/raw/era5/cases/BEBINCA202413"
    else:
        folder = ROOT / f"data/raw/era5/case_months/{year:04d}/{month:02d}"
    return (folder / "wind" / f"era5_{year:04d}{month:02d}_wind.nc",
            folder / "wave" / f"era5_{year:04d}{month:02d}_wave.nc")


def baseline_for(months: list[int]) -> tuple[str, Path]:
    if months == [8, 9]:
        baseline_id = COMBINED_ID
    elif len(months) == 1:
        baseline_id = f"era5clim-2001_2020-3h-0p5-calendar_month-m{months[0]:02d}-v1-r01"
    else:
        raise ValueError(f"Unsupported month span: {months}")
    return baseline_id, CLIM / baseline_id / "thresholds.nc"


def combined_baseline() -> None:
    out = CLIM / COMBINED_ID
    if out.exists():
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        if sha256(out / "thresholds.nc") != manifest["thresholds_sha256"]:
            raise ValueError("Combined baseline changed")
        return
    sources = [baseline_for([month])[1] for month in (8, 9)]
    for path in sources:
        if not path.is_file():
            raise FileNotFoundError(path)
    datasets = []
    for path in sources:
        with xr.open_dataset(path, engine="h5netcdf") as ds:
            datasets.append(ds.load())
    if not np.array_equal(datasets[0].latitude, datasets[1].latitude) or not np.array_equal(datasets[0].longitude, datasets[1].longitude):
        raise ValueError("August/September baseline grids differ")
    merged = xr.concat(datasets, dim="month", combine_attrs="override")
    merged.attrs.update(baseline_id=COMBINED_ID, covered_months="08,09",
                        expected_samples_per_grid_by_month_json=json.dumps({"8": 4960, "9": 4800}))
    stage = out.with_name(out.name + ".building")
    if stage.exists():
        raise FileExistsError(stage)
    stage.mkdir(parents=True)
    merged.to_netcdf(stage / "thresholds.nc", engine="h5netcdf")
    with xr.open_dataset(stage / "thresholds.nc", engine="h5netcdf") as check:
        xr.testing.assert_equal(merged, check.load())
    save_json(stage / "manifest.json", {"status": "published", "baseline_id": COMBINED_ID,
               "created_utc": utc_now(), "covered_months": [8, 9],
               "thresholds_sha256": sha256(stage / "thresholds.nc"),
               "source_baselines": [{"path": path.relative_to(ROOT).as_posix(), "sha256": sha256(path)} for path in sources],
               "builder_sha256": sha256(Path(__file__))})
    stage.rename(out)


def month_times(start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
    if start.hour % 3 or end.hour % 3 or start > end:
        raise ValueError("Case window must use ordered 3-hour UTC times")
    return pd.date_range(start, end, freq="3h").tz_localize(None)


def case_cube(window: dict, target: Path) -> tuple[dict, pd.DatetimeIndex, list[int]]:
    start, end = pd.Timestamp(window["start_utc"]), pd.Timestamp(window["end_utc"])
    times = month_times(start, end)
    months = sorted(set(times.month.tolist()))
    segments = []
    raw_sources = []
    for year, month in sorted(set(zip(times.year.tolist(), times.month.tolist()))):
        wind_path, wave_path = source_paths(year, month)
        wind, wave = open_raw(wind_path), open_raw(wave_path)
        selected_times = times[(times.year == year) & (times.month == month)]
        for ds in (wind, wave):
            if not selected_times.isin(pd.DatetimeIndex(ds.valid_time.values)).all():
                raise ValueError(f"Source missing case times: {year}-{month:02d}")
        wind = wind.sel(valid_time=selected_times)
        wave = wave.sel(valid_time=selected_times)
        if not np.array_equal(wind.latitude.values[::2], wave.latitude.values) or not np.array_equal(wind.longitude.values[::2], wave.longitude.values):
            raise ValueError("Wind/wave grids cannot be exactly co-selected")
        uv = wind[["u10", "v10"]].sel(latitude=wave.latitude, longitude=wave.longitude)
        segments.append(xr.Dataset({"u10": uv.u10, "v10": uv.v10, "hs": wave.swh}))
        raw_sources.append({"year": year, "month": month,
                            "wind": {"path": wind_path.relative_to(ROOT).as_posix(), "sha256": sha256(wind_path)},
                            "wave": {"path": wave_path.relative_to(ROOT).as_posix(), "sha256": sha256(wave_path)}})
    source = xr.concat(segments, dim="valid_time") if len(segments) > 1 else segments[0]
    if not np.array_equal(source.valid_time.values, times.values):
        raise ValueError("Joined source time axis differs from window")
    u, v, hs = source.u10.values, source.v10.values, source.hs.values
    wind_valid = np.isfinite(u) & np.isfinite(v)
    wave_valid = np.isfinite(hs)
    joint = wind_valid & wave_valid
    dims = ("valid_time", "latitude", "longitude")
    cube = xr.Dataset({
        "u10": (dims, u, {"units": "m/s"}), "v10": (dims, v, {"units": "m/s"}),
        "u10_speed": (dims, np.where(wind_valid, np.hypot(u, v), np.nan), {"units": "m/s"}),
        "hs": (dims, hs, {"units": "m"}),
        "wind_valid": (dims, wind_valid.astype("uint8")),
        "wave_valid": (dims, wave_valid.astype("uint8")),
        "joint_valid": (dims, joint.astype("uint8")),
    }, coords={"valid_time": times.values, "latitude": source.latitude.values,
               "longitude": source.longitude.values},
        attrs={"case_id": window["case_id"], "time_zone": "UTC", "sample_interval_hours": 3,
               "spatial_method": "exact_coordinate_selection_no_interpolation"})
    path = target / "case_cube.nc"
    cube.to_netcdf(path, engine="h5netcdf")
    with xr.open_dataset(path, engine="h5netcdf") as reread:
        xr.testing.assert_equal(cube, reread.load())
    return ({"cube_path": (BASE / window["case_id"] / "case_cube.nc").relative_to(ROOT).as_posix(),
             "cube_sha256": sha256(path), "expected_times": len(times), "actual_times": len(times),
             "wind_valid_samples": int(wind_valid.sum()), "wave_valid_samples": int(wave_valid.sum()),
             "joint_valid_samples": int(joint.sum()), "raw_sources": raw_sources}, times, months)


def build() -> dict:
    combined_baseline()
    config = json.loads(WINDOWS.read_text(encoding="utf-8"))
    split = json.loads(SPLIT.read_text(encoding="utf-8"))
    by_case = {case["case_id"]: case for case in split["cases"]}
    old = json.loads(OLD.read_text(encoding="utf-8"))
    cases = [dict(case, role=by_case[case["case_id"]]["role"], source_version="v1_reused")
             for case in old["cases"] if case["case_id"] in config["reuse_v1_cases"]]
    for window in config["new_windows"]:
        case_id = window["case_id"]
        frozen = by_case[case_id]
        if frozen["role"] != window["role"]:
            raise ValueError(f"Frozen role mismatch: {case_id}")
        final = BASE / case_id
        if final.exists():
            manifest = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
            if sha256(final / "case_cube.nc") != manifest["cube"]["cube_sha256"]:
                raise ValueError(f"Existing case changed: {case_id}")
        else:
            stage = BASE / f".pending-{case_id}"
            if stage.exists():
                raise FileExistsError(stage)
            stage.mkdir(parents=True)
            cube_info, times, months = case_cube(window, stage)
            year = int(frozen["storm_id"][:4])
            case = {"case_id": case_id, "storm_id": frozen["storm_id"], "name": frozen["name"],
                    "jma_number": frozen["storm_id"][2:],
                    "track_file": f"data/raw/track/jma/table{year}.csv",
                    "track_product": "final_position_table_csv"}
            track = normalize_track(case, times, stage)
            baseline_id, baseline_path = baseline_for(months)
            if not baseline_path.is_file():
                raise FileNotFoundError(baseline_path)
            manifest = {"status": "prepared", "prepared_utc": utc_now(), "case_id": case_id,
                        "storm_id": frozen["storm_id"], "name": frozen["name"], "role": frozen["role"],
                        "analysis_start_utc": window["start_utc"], "analysis_end_utc": window["end_utc"],
                        "months": months, "window_version": config["version"], "data_status": "ready_verified",
                        "track_agency": "JMA", "track_product": "final_position_table_csv",
                        "track_quality_status": "final", "baseline_id": baseline_id,
                        "cube": cube_info, "track": track,
                        "window_config_sha256": sha256(WINDOWS), "processing_script_sha256": sha256(Path(__file__))}
            save_json(stage / "manifest.json", manifest)
            stage.rename(final)
        months = manifest["months"]
        baseline_id, baseline_path = baseline_for(months)
        entry = {"case_id": case_id, "storm_id": frozen["storm_id"], "role": frozen["role"],
                 "source_version": "v2", "months": months,
                 "case_cube": (final / "case_cube.nc").relative_to(ROOT).as_posix(),
                 "case_cube_sha256": sha256(final / "case_cube.nc"),
                 "track_at_era5_times": (final / "track_at_era5_times.csv").relative_to(ROOT).as_posix(),
                 "track_sha256": sha256(final / "track_at_era5_times.csv"),
                 "track_agency": "JMA", "track_product": "final_position_table_csv",
                 "track_quality_status": "final", "baseline_id": baseline_id,
                 "baseline_thresholds": baseline_path.relative_to(ROOT).as_posix(),
                 "baseline_sha256": sha256(baseline_path),
                 "case_manifest": (final / "manifest.json").relative_to(ROOT).as_posix(),
                 "case_manifest_sha256": sha256(final / "manifest.json")}
        cases.append(entry)
        print(f"{case_id}: {manifest['analysis_start_utc']}..{manifest['analysis_end_utc']}", flush=True)
    if len(cases) != 10 or {c["case_id"] for c in cases} != set(by_case):
        raise ValueError("v2 delivery case set differs from frozen assignment")
    result = {"status": "ready_verified", "schema_version": "stage2-v2", "created_utc": utc_now(),
              "window_config": WINDOWS.relative_to(ROOT).as_posix(), "window_config_sha256": sha256(WINDOWS),
              "split": SPLIT.relative_to(ROOT).as_posix(), "split_sha256": sha256(SPLIT),
              "cases": cases}
    if CATALOG.exists():
        previous = json.loads(CATALOG.read_text(encoding="utf-8"))
        if previous["cases"] != result["cases"]:
            raise ValueError("v2 delivery catalog differs; publish a new version")
    else:
        save_json(CATALOG, result)
    return result


if __name__ == "__main__":
    print(f"Built {len(build()['cases'])} v2 case references")
