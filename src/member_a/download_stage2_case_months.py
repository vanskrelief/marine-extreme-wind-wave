"""Download and QC only missing full-month ERA5 inputs for Stage 2 candidates.

This archives weather fields, including holdout months, without running event
detection or using holdout outcomes for tuning. Reusable 2022/2024 September
files remain in the original MUIFA/BEBINCA source directories.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import time
import zipfile

import numpy as np

from .trial_download_climatology import (
    CONTRACT, DATASET, ROOT, check_grid, check_times, credential_exists,
    open_raw, requests_for, save_json, sha256, utc_now,
)


NEEDED = {
    (2021, 7): "INFA202106",
    (2022, 8): "HINNAMNOR202211",
    (2023, 7): "DOKSURI202305",
    (2024, 7): "GAEMI202403",
    (2024, 8): "SHANSHAN202410",
}
BASE = ROOT / "data/raw/era5/case_months"
SPLIT = ROOT / "config/member_stage2_candidate_split_v1.json"


def validate_split() -> None:
    cases = {case["case_id"]: case for case in json.loads(SPLIT.read_text(encoding="utf-8"))["cases"]}
    for (year, month), case_id in NEEDED.items():
        case = cases[case_id]
        if int(case["storm_id"][:4]) != year or month not in case["months_utc"]:
            raise ValueError(f"Frozen candidate assignment differs for {case_id}")


def folder_for(year: int, month: int) -> Path:
    return BASE / f"{year:04d}" / f"{month:02d}"


def target_for(year: int, month: int, kind: str) -> Path:
    return folder_for(year, month) / kind / f"era5_{year:04d}{month:02d}_{kind}.nc"


def prepare(year: int, month: int) -> None:
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    for kind, request in requests_for(year, month, contract).items():
        folder = target_for(year, month, kind).parent
        folder.mkdir(parents=True, exist_ok=True)
        record = {"dataset": DATASET, "source_url": "https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels",
                  "request": request, "contract_version": contract["contract_version"],
                  "case_id": NEEDED[year, month], "assignment_version": "stage2-candidate-split-v1"}
        request_path = folder / "request.json"
        if request_path.is_file():
            if json.loads(request_path.read_text(encoding="utf-8")) != record:
                raise ValueError(f"Existing request differs: {request_path}")
        else:
            save_json(request_path, record)
        status_path = folder / "download_status.json"
        if not status_path.is_file():
            save_json(status_path, {"status": "prepared_not_submitted", "year": year, "month": month,
                                    "kind": kind, "case_id": NEEDED[year, month]})


def download_one(year: int, month: int, kind: str, attempts: int) -> None:
    import cdsapi

    target = target_for(year, month, kind)
    status_path = target.parent / "download_status.json"
    request_path = target.parent / "request.json"
    request = json.loads(request_path.read_text(encoding="utf-8"))["request"]
    if target.is_file():
        old = json.loads(status_path.read_text(encoding="utf-8"))
        digest = sha256(target)
        if old.get("status") == "verified" and old.get("sha256") == digest:
            return
        save_json(status_path, {**old, "status": "existing_file_requires_verification",
                                "path": target.relative_to(ROOT).as_posix(), "sha256": digest})
        return
    for attempt in range(1, attempts + 1):
        stage = target.with_suffix(".part")
        if stage.exists():
            raise FileExistsError(f"Partial download requires inspection: {stage}")
        base = {"dataset": DATASET, "year": year, "month": month, "kind": kind,
                "case_id": NEEDED[year, month], "attempt": attempt,
                "request_path": request_path.relative_to(ROOT).as_posix(), "submitted_utc": utc_now()}
        save_json(status_path, {**base, "status": "submitted"})
        try:
            cdsapi.Client(quiet=True, progress=False).retrieve(DATASET, request, str(stage))
            if not stage.is_file() or stage.stat().st_size == 0 or zipfile.is_zipfile(stage):
                raise ValueError("CDS did not return a nonempty unarchived NetCDF file")
            stage.replace(target)
            save_json(status_path, {**base, "status": "downloaded_unverified", "completed_utc": utc_now(),
                                    "path": target.relative_to(ROOT).as_posix(), "bytes": target.stat().st_size,
                                    "sha256": sha256(target)})
            return
        except Exception as exc:
            save_json(status_path, {**base, "status": "failed", "failed_utc": utc_now(),
                                    "error_type": type(exc).__name__, "error": str(exc)[:800],
                                    "partial_path": stage.relative_to(ROOT).as_posix() if stage.exists() else None})
            if attempt == attempts or stage.exists():
                raise
            time.sleep(min(15 * attempt, 60))


def verify(year: int, month: int) -> dict:
    paths = {kind: target_for(year, month, kind) for kind in ("wind", "wave")}
    if any(not path.is_file() for path in paths.values()):
        raise FileNotFoundError(f"Missing wind or wave for {year}-{month:02d}")
    wind, wave = (open_raw(paths[kind]) for kind in ("wind", "wave"))
    check_grid(wind, np.arange(34., 19.9, -.25), np.arange(118., 132.1, .25), "wind")
    check_grid(wave, np.arange(34., 19.9, -.5), np.arange(118., 132.1, .5), "wave")
    stamps = {kind: check_times(ds, year, month, kind) for kind, ds in (("wind", wind), ("wave", wave))}
    if not np.array_equal(wind.valid_time.values, wave.valid_time.values):
        raise ValueError("Wind/wave times differ")
    sampled = wind[["u10", "v10"]].sel(latitude=wave.latitude, longitude=wave.longitude)
    if any(sampled[var].attrs.get("units") not in ("m/s", "m s**-1") for var in ("u10", "v10")):
        raise ValueError("Wind units differ from m/s")
    if wave.swh.attrs.get("units") != "m" or np.any(np.isfinite(wave.swh.values) & (wave.swh.values < 0)):
        raise ValueError("Invalid significant wave height")
    wind_valid = np.isfinite(sampled.u10.values) & np.isfinite(sampled.v10.values)
    wave_valid = np.isfinite(wave.swh.values)
    joint = wind_valid & wave_valid
    report = {"status": "passed", "verified_utc": utc_now(), "year": year, "month": month,
              "case_id": NEEDED[year, month], "dataset": DATASET, "time": stamps,
              "grid": {"wind_shape": list(wind.u10.shape), "wave_shape": list(wave.swh.shape),
                       "aligned_shape": list(joint.shape), "method": "exact_coordinate_selection_no_interpolation"},
              "validity": {"wind_valid_count": int(wind_valid.sum()),
                           "wave_valid_count": int(wave_valid.sum()), "joint_valid_count": int(joint.sum()),
                           "wind_missing_count": int(wind_valid.size - wind_valid.sum()),
                           "wave_missing_count": int(wave_valid.size - wave_valid.sum()),
                           "joint_missing_count": int(joint.size - joint.sum())},
              "files": {kind: {"path": path.relative_to(ROOT).as_posix(), "bytes": path.stat().st_size,
                               "sha256": sha256(path)} for kind, path in paths.items()}}
    save_json(folder_for(year, month) / "trial_verification.json", report)
    for kind, path in paths.items():
        status_path = path.parent / "download_status.json"
        old = json.loads(status_path.read_text(encoding="utf-8"))
        save_json(status_path, {**old, "status": "verified", "verified_utc": report["verified_utc"],
                                "bytes": path.stat().st_size, "sha256": report["files"][kind]["sha256"]})
    return report


def run_month(year: int, month: int, attempts: int, verify_only: bool) -> dict:
    prepare(year, month)
    if not verify_only:
        for kind in ("wind", "wave"):
            download_one(year, month, kind, attempts)
    return verify(year, month)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if not (1 <= args.workers <= 3 and 1 <= args.attempts <= 5):
        parser.error("workers and attempts out of range")
    validate_split()
    if not args.verify_only and not credential_exists():
        raise RuntimeError("CDS credential missing locally")
    results = {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_month, year, month, args.attempts, args.verify_only): (year, month)
                   for year, month in NEEDED}
        for future in as_completed(futures):
            year, month = futures[future]
            key = f"{year}-{month:02d}"
            try:
                report = future.result()
                results[key] = {"status": "passed", "case_id": report["case_id"],
                                "verification_path": (folder_for(year, month) / "trial_verification.json").relative_to(ROOT).as_posix()}
                print(f"{key} {report['case_id']}: PASSED", flush=True)
            except Exception as exc:
                results[key] = {"status": "failed", "case_id": NEEDED[year, month],
                                "error_type": type(exc).__name__, "error": str(exc)[:800]}
                print(f"{key} {NEEDED[year, month]}: FAILED {type(exc).__name__}: {exc}", flush=True)
            save_json(BASE / "download_summary.json", {"updated_utc": utc_now(), "months": results})
    if any(result["status"] != "passed" for result in results.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
