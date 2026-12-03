"""Audit the new August baseline, case-month weather files, and JMA sources."""

from __future__ import annotations

import json

import numpy as np
import xarray as xr

from .download_stage2_case_months import NEEDED, folder_for
from .prepare_candidate_cases import read_jma_annual_csv
from .trial_download_climatology import ROOT, raw_folder, save_json, sha256, utc_now


BASELINE_ID = "era5clim-2001_2020-3h-0p5-calendar_month-m08-v1-r01"
OUT = ROOT / "outputs/member_A_stage2_source_expansion"


def audit() -> dict:
    baseline_dir = ROOT / "data/processed/era5/climatology_2001_2020/baselines" / BASELINE_ID
    manifest = json.loads((baseline_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "published" and manifest["covered_months"] == [8]
    assert [r["year"] for r in manifest["yearly_sources_and_samples"]] == list(range(2001, 2021))
    assert sha256(baseline_dir / "thresholds.nc") == manifest["thresholds_sha256"]
    yearly = []
    for year in range(2001, 2021):
        folder = raw_folder(year, 8)
        report = json.loads((folder / "trial_verification.json").read_text(encoding="utf-8"))
        assert report["status"] == "passed" and report["year"] == year and report["month"] == 8
        assert all(report["time"][kind]["actual_times"] == 248
                   and report["time"][kind]["missing_times"] == 0
                   and report["time"][kind]["duplicate_times"] == 0 for kind in ("wind", "wave"))
        assert report["grid"]["aligned_shape"] == [248, 29, 29]
        for kind in ("wind", "wave"):
            source = ROOT / report["files"][kind]["path"]
            assert sha256(source) == report["files"][kind]["sha256"]
        yearly.append({"year": year, "wind_valid_samples": report["validity"]["wind_valid_count"],
                       "wave_valid_samples": report["validity"]["wave_valid_count"],
                       "joint_valid_samples": report["validity"]["joint_valid_count"],
                       "wind_missing_samples": report["validity"]["wind_missing_count"],
                       "wave_missing_samples": report["validity"]["wave_missing_count"]})
    with xr.open_dataset(baseline_dir / "thresholds.nc", engine="h5netcdf") as baseline:
        assert dict(baseline.sizes) == {"month": 1, "latitude": 29, "longitude": 29}
        assert baseline.month.values.tolist() == [8]
        assert int(baseline.attrs["expected_samples_per_grid"]) == 4960
        assert np.isin(baseline.wind_valid_year_count.values, [20]).all()
        assert np.isin(baseline.hs_valid_year_count.values, [0, 20]).all()
        baseline_counts = {
            "expected_samples_per_grid": 4960,
            "wind_valid_samples": int(baseline.wind_sample_count.sum()),
            "wave_valid_samples": int(baseline.hs_sample_count.sum()),
            "joint_valid_samples": int(baseline.joint_sample_count.sum()),
            "wave_grid_cells_with_20_years": int((baseline.hs_valid_year_count == 20).sum()),
            "wave_grid_cells_without_valid_samples": int((baseline.hs_valid_year_count == 0).sum()),
        }
    assert baseline_counts["wind_valid_samples"] == sum(row["wind_valid_samples"] for row in yearly)
    assert baseline_counts["wave_valid_samples"] == sum(row["wave_valid_samples"] for row in yearly)
    assert baseline_counts["joint_valid_samples"] == sum(row["joint_valid_samples"] for row in yearly)

    case_months = []
    for (year, month), case_id in NEEDED.items():
        path = folder_for(year, month) / "trial_verification.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        assert report["status"] == "passed" and report["case_id"] == case_id
        assert report["grid"]["aligned_shape"] == [248, 29, 29]
        assert all(report["time"][kind]["actual_times"] == 248
                   and report["time"][kind]["missing_times"] == 0
                   and report["time"][kind]["duplicate_times"] == 0 for kind in ("wind", "wave"))
        for kind in ("wind", "wave"):
            source = ROOT / report["files"][kind]["path"]
            assert sha256(source) == report["files"][kind]["sha256"]
        case_months.append({"case_id": case_id, "year": year, "month": month,
                            "status": "verified_monthly_source", "wind_valid_samples": report["validity"]["wind_valid_count"],
                            "wave_valid_samples": report["validity"]["wave_valid_count"],
                            "joint_valid_samples": report["validity"]["joint_valid_count"],
                            "verification_path": path.relative_to(ROOT).as_posix()})
    tracks = []
    for year, number in ((2021, "2106"), (2023, "2305")):
        source = ROOT / f"data/raw/track/jma/table{year}.csv"
        metadata = json.loads((source.parent / f"table{year}_source.json").read_text(encoding="utf-8"))
        points = read_jma_annual_csv(source, number, year)
        assert sha256(source) == metadata["sha256"] and len(points) == metadata["candidate_points"]
        tracks.append({"year": year, "jma_number": number, "source_path": source.relative_to(ROOT).as_posix(),
                       "source_sha256": metadata["sha256"], "candidate_points": len(points),
                       "quality": "JMA final annual position table; case-time alignment pending"})
    result = {"status": "source_download_and_qc_complete", "audited_utc": utc_now(),
              "scope": "August 2001-2020 baseline plus five newly needed full case months and two JMA annual track tables",
              "baseline": {"id": BASELINE_ID, "path": (baseline_dir / "manifest.json").relative_to(ROOT).as_posix(),
                           "years_passed": 20, **baseline_counts, "yearly_coverage": yearly},
              "case_months": case_months, "jma_tracks": tracks,
              "not_done": "New case windows, aligned tracks, event detection and independent holdout evaluation are separate later steps."}
    save_json(OUT / "audit.json", result)
    return result


if __name__ == "__main__":
    result = audit()
    print(f"{result['status']}: {result['baseline']['years_passed']} baseline years; "
          f"{len(result['case_months'])} case months; {len(result['jma_tracks'])} JMA tables")
