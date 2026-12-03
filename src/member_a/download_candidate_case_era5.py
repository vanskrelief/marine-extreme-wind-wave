"""Download and verify the September ERA5 wind/wave originals for two candidate cases.

Run from the project root with the existing .venv-wind interpreter. Requests are
read from the immutable per-file request.json records prepared for member A.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import time
import zipfile

import numpy as np

from .prepare_candidate_cases import load_config
from .trial_download_climatology import (
    DATASET, ROOT, check_grid, check_times, credential_exists, open_raw,
    save_json, sha256, utc_now,
)


CASE_IDS = ("MUIFA202212", "BEBINCA202413")
BASE = ROOT / "data/raw/era5/cases"


def case_for(case_id: str) -> dict:
    return next(case for case in load_config()["cases"] if case["case_id"] == case_id)


def target_for(case: dict, kind: str) -> Path:
    return ROOT / case[f"{kind}_file"]


def download_one(case: dict, kind: str, attempts: int) -> None:
    import cdsapi

    target = target_for(case, kind)
    request_path = target.parent / "request.json"
    status_path = target.parent / "download_status.json"
    record = json.loads(request_path.read_text(encoding="utf-8"))
    year = int(case["analysis_start_utc"][:4])
    if (record["dataset"] != DATASET or record["case_id"] != case["case_id"]
            or record["request"]["year"] != [str(year)]
            or record["request"]["month"] != ["09"]):
        raise ValueError(f"Request record does not match case: {request_path}")
    if target.is_file():
        digest = sha256(target)
        old = json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}
        if old.get("status") == "verified" and old.get("sha256") == digest:
            return
        old.update(status="existing_file_requires_verification", path=target.relative_to(ROOT).as_posix(),
                   bytes=target.stat().st_size, sha256=digest)
        save_json(status_path, old)
        return
    for attempt in range(1, attempts + 1):
        staged = target.with_suffix(".part")
        if staged.exists():
            staged.unlink()
        started = utc_now()
        base = {"dataset": DATASET, "case_id": case["case_id"], "year": year,
                "month": 9, "kind": kind,
                "request_path": request_path.relative_to(ROOT).as_posix(),
                "submitted_utc": started, "attempt": attempt}
        save_json(status_path, {**base, "status": "submitted"})
        try:
            cdsapi.Client(quiet=True, progress=False).retrieve(DATASET, record["request"], str(staged))
            if zipfile.is_zipfile(staged) or not staged.is_file() or staged.stat().st_size == 0:
                raise ValueError("CDS did not return a nonempty unarchived NetCDF file")
            staged.replace(target)
            save_json(status_path, {**base, "status": "downloaded_unverified",
                                    "completed_utc": utc_now(),
                                    "path": target.relative_to(ROOT).as_posix(),
                                    "bytes": target.stat().st_size, "sha256": sha256(target)})
            return
        except Exception as exc:
            save_json(status_path, {**base, "status": "failed", "failed_utc": utc_now(),
                                    "error_type": type(exc).__name__, "error": str(exc)[:1000],
                                    "partial_path": staged.relative_to(ROOT).as_posix() if staged.exists() else None})
            if attempt == attempts:
                raise
            time.sleep(min(30 * attempt, 120))


def verify_case(case: dict) -> dict:
    year = int(case["analysis_start_utc"][:4])
    paths = {kind: target_for(case, kind) for kind in ("wind", "wave")}
    if any(not path.is_file() for path in paths.values()):
        raise FileNotFoundError(f"Missing ERA5 originals for {case['case_id']}")
    wind, wave = (open_raw(paths[kind]) for kind in ("wind", "wave"))
    check_grid(wave, np.arange(34., 19.9, -.5), np.arange(118., 132.1, .5), "wave")
    check_grid(wind, np.arange(34., 19.9, -.25), np.arange(118., 132.1, .25), "wind")
    times = {kind: check_times(ds, year, 9, kind) for kind, ds in (("wind", wind), ("wave", wave))}
    if not np.array_equal(wind.valid_time.values, wave.valid_time.values):
        raise ValueError("Wind and wave times differ")
    selected = wind[["u10", "v10"]].sel(latitude=wave.latitude, longitude=wave.longitude)
    for name in ("u10", "v10"):
        if (selected[name].attrs.get("units") not in ("m/s", "m s**-1")
                or selected[name].dims != ("valid_time", "latitude", "longitude")):
            raise ValueError(f"Invalid variable/units/dimensions: {name}")
    if wave.swh.attrs.get("units") != "m" or wave.swh.dims != ("valid_time", "latitude", "longitude"):
        raise ValueError("Invalid significant wave height variable/units/dimensions")
    u, v, hs = selected.u10.values, selected.v10.values, wave.swh.values
    if np.any(np.isfinite(hs) & (hs < 0)):
        raise ValueError("Negative finite wave height")
    wind_valid = np.isfinite(u) & np.isfinite(v)
    wave_valid = np.isfinite(hs)
    joint_valid = wind_valid & wave_valid
    report = {"status": "passed", "verified_utc": utc_now(), "case_id": case["case_id"],
              "year": year, "month": 9, "dataset": DATASET, "time": times,
              "grid": {"wind_shape": list(wind.u10.shape), "wave_shape": list(wave.swh.shape),
                       "aligned_shape": list(hs.shape),
                       "method": "exact_coordinate_selection_no_interpolation"},
              "units": {"u10": selected.u10.attrs["units"], "v10": selected.v10.attrs["units"],
                        "u10_speed": "m/s", "hs": wave.swh.attrs["units"]},
              "validity": {"wind_valid_count": int(wind_valid.sum()),
                           "wave_valid_count": int(wave_valid.sum()),
                           "joint_valid_count": int(joint_valid.sum()),
                           "wind_missing_count": int(wind_valid.size - wind_valid.sum()),
                           "wave_missing_count": int(wave_valid.size - wave_valid.sum()),
                           "joint_missing_count": int(joint_valid.size - joint_valid.sum())},
              "files": {kind: {"path": path.relative_to(ROOT).as_posix(),
                                "bytes": path.stat().st_size, "sha256": sha256(path)}
                        for kind, path in paths.items()}}
    save_json(BASE / case["case_id"] / "trial_verification.json", report)
    for kind, path in paths.items():
        status_path = path.parent / "download_status.json"
        status = json.loads(status_path.read_text(encoding="utf-8"))
        status.update(status="verified", verified_utc=report["verified_utc"],
                      bytes=path.stat().st_size, sha256=report["files"][kind]["sha256"])
        save_json(status_path, status)
    return report


def run_case(case_id: str, attempts: int) -> dict:
    case = case_for(case_id)
    for kind in ("wind", "wave"):
        download_one(case, kind, attempts)
    return verify_case(case)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if not (1 <= args.attempts <= 5):
        parser.error("attempts must be between 1 and 5")
    if not args.verify_only and not credential_exists():
        raise RuntimeError("No local CDS API credential is configured")
    results = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {pool.submit(verify_case if args.verify_only else run_case,
                               case_for(case_id) if args.verify_only else case_id,
                               *(() if args.verify_only else (args.attempts,))): case_id
                   for case_id in CASE_IDS}
        for future in as_completed(futures):
            case_id = futures[future]
            try:
                results[case_id] = future.result()
                print(f"{case_id}: PASSED", flush=True)
            except Exception as exc:
                results[case_id] = {"status": "failed", "error_type": type(exc).__name__,
                                    "error": str(exc)}
                print(f"{case_id}: FAILED {type(exc).__name__}: {exc}", flush=True)
    save_json(BASE / "september_candidate_download_summary.json",
              {"updated_utc": utc_now(), "cases": {case_id: {
                  "status": results[case_id]["status"],
                  "verification_path": f"data/raw/era5/cases/{case_id}/trial_verification.json"
                  if results[case_id]["status"] == "passed" else None,
                  "error": results[case_id].get("error")}
                  for case_id in CASE_IDS}})
    if any(report["status"] != "passed" for report in results.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
