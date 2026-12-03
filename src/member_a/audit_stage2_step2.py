"""Read-only Stage 2 A-step audit: monthly sources, baselines and JMA tracks.

This checks source readiness only. It never computes holdout events or fits
parameters. Case-window extraction and storm-time alignment remain later work.
"""

from __future__ import annotations

import json

import numpy as np
import xarray as xr

from .download_stage2_case_months import NEEDED, folder_for
from .prepare_candidate_cases_v2 import read_jma_annual_csv
from .trial_download_climatology import ROOT, raw_folder, save_json, sha256, utc_now


SPLIT = ROOT / "config/member_stage2_candidate_split_v1.json"
OUT = ROOT / "outputs/member_A_stage2_source_expansion/step2_audit_v1.json"


def source_file(record: dict) -> None:
    path = ROOT / record["path"]
    if not path.is_file() or sha256(path) != record["sha256"]:
        raise ValueError(f"Source missing or hash mismatch: {path}")


def source_month(report_path, year: int, month: int) -> dict:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    expected_time = (31 if month in (7, 8) else 30) * 8
    if report["status"] != "passed" or (report["year"], report["month"]) != (year, month):
        raise ValueError(f"Failed source report: {report_path}")
    if report["grid"]["wind_shape"] != [expected_time, 57, 57]:
        raise ValueError(f"Wind grid mismatch: {report_path}")
    if report["grid"]["wave_shape"] != [expected_time, 29, 29] or report["grid"]["aligned_shape"] != [expected_time, 29, 29]:
        raise ValueError(f"Wave/aligned grid mismatch: {report_path}")
    for kind in ("wind", "wave"):
        t = report["time"][kind]
        if (t["expected_times"] != expected_time or t["actual_times"] != expected_time
                or t["missing_times"] or t["duplicate_times"]):
            raise ValueError(f"Time coverage mismatch: {report_path} {kind}")
        source_file(report["files"][kind])
    valid = report["validity"]
    grid_samples = expected_time * 29 * 29
    for kind in ("wind", "wave", "joint"):
        if valid[f"{kind}_valid_count"] + valid[f"{kind}_missing_count"] != grid_samples:
            raise ValueError(f"Validity count mismatch: {report_path} {kind}")
    return {"year": year, "month": month, "expected_times": expected_time,
            "wind_valid_samples": valid["wind_valid_count"], "wave_valid_samples": valid["wave_valid_count"],
            "joint_valid_samples": valid["joint_valid_count"], "wave_missing_samples": valid["wave_missing_count"],
            "report_path": report_path.relative_to(ROOT).as_posix()}


def baseline_month(month: int) -> dict:
    baseline_id = f"era5clim-2001_2020-3h-0p5-calendar_month-m{month:02d}-v1-r01"
    base = ROOT / "data/processed/era5/climatology_2001_2020/baselines" / baseline_id
    manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
    if manifest["status"] != "published" or manifest["covered_months"] != [month]:
        raise ValueError(f"Baseline not published: {baseline_id}")
    script_paths = {
        7: "src/member_a/build_july_climatology.py",
        8: "src/member_a/build_august_climatology_generic.py",
        9: "src/member_a/build_september_climatology.py",
    }
    if sha256(ROOT / script_paths[month]) != manifest["processing_script_sha256"]:
        raise ValueError(f"Baseline processing script hash mismatch: {baseline_id}")
    source_file({"path": (base / "thresholds.nc").relative_to(ROOT).as_posix(),
                 "sha256": manifest["thresholds_sha256"]})
    years = [source_month(raw_folder(year, month) / "trial_verification.json", year, month)
             for year in range(2001, 2021)]
    if [record["year"] for record in manifest["yearly_sources_and_samples"]] != list(range(2001, 2021)):
        raise ValueError(f"Incomplete manifest years: {baseline_id}")
    with xr.open_dataset(base / "thresholds.nc", engine="h5netcdf") as ds:
        expected = years[0]["expected_times"] * 20
        recorded_expected = ds.attrs.get("expected_samples_per_grid", manifest["expected_samples_per_grid"])
        if (dict(ds.sizes) != {"month": 1, "latitude": 29, "longitude": 29}
                or ds.month.values.tolist() != [month]
                or int(recorded_expected) != expected):
            raise ValueError(f"Baseline grid/month/count mismatch: {baseline_id}")
        for var, field in (("wind_sample_count", "wind_valid_samples"),
                           ("hs_sample_count", "wave_valid_samples"),
                           ("joint_sample_count", "joint_valid_samples")):
            if int(ds[var].sum()) != sum(row[field] for row in years):
                raise ValueError(f"Baseline pooled sample mismatch: {baseline_id} {var}")
        if not np.isin(ds.wind_valid_year_count.values, [20]).all():
            raise ValueError(f"Incomplete wind years: {baseline_id}")
        if not np.isin(ds.hs_valid_year_count.values, [0, 20]).all():
            raise ValueError(f"Partial wave year coverage: {baseline_id}")
        counts = {"wind_valid_samples": int(ds.wind_sample_count.sum()),
                  "wave_valid_samples": int(ds.hs_sample_count.sum()),
                  "joint_valid_samples": int(ds.joint_sample_count.sum()),
                  "wave_grid_cells_with_20_years": int((ds.hs_valid_year_count == 20).sum()),
                  "wave_grid_cells_without_valid_samples": int((ds.hs_valid_year_count == 0).sum())}
    return {"month": month, "baseline_id": baseline_id, "years_passed": 20,
            "expected_samples_per_grid": expected, **counts,
            "yearly_coverage": years, "manifest_path": (base / "manifest.json").relative_to(ROOT).as_posix()}


def track_source(case: dict) -> dict:
    case_id = case["case_id"]
    if case_id in ("BAVI202609", "MUIFA202212", "BEBINCA202413"):
        manifest = json.loads((ROOT / f"data/processed/era5/candidate_cases/{case_id}/manifest.json").read_text(encoding="utf-8"))
        track = manifest["track"]
        source_file({"path": track["source_path"], "sha256": track["source_sha256"]})
        for key, filename in (("track_points_sha256", "track_points.csv"),
                              ("track_at_era5_times_sha256", "track_at_era5_times.csv")):
            source_file({"path": f"data/processed/era5/candidate_cases/{case_id}/{filename}",
                         "sha256": track[key]})
        return {"case_id": case_id, "storm_id": case["storm_id"], "source_path": track["source_path"],
                "source_sha256": track["source_sha256"], "source_product": track["product"],
                "quality": track["quality_status"], "source_points": track["source_points"],
                "exact_case_time_fixes": track["exact_match_points_in_window"],
                "case_times_without_source_fix": track["missing_source_fix_times"]}
    year = int(case["storm_id"][:4])
    number = case["storm_id"][2:]
    path = ROOT / f"data/raw/track/jma/table{year}.csv"
    points = read_jma_annual_csv(path, number, year)
    inside = ((points.latitude >= 20) & (points.latitude <= 34)
              & (points.longitude >= 118) & (points.longitude <= 132))
    if not inside.any():
        raise ValueError(f"No official JMA source fix inside domain: {case_id}")
    return {"case_id": case_id, "storm_id": case["storm_id"], "source_path": path.relative_to(ROOT).as_posix(),
            "source_sha256": sha256(path), "source_url": f"https://www.data.jma.go.jp/typhoon/position_table/table{year}.csv",
            "source_product": "JMA final annual position table CSV", "quality": "final_source_alignment_pending",
            "source_points": len(points), "source_points_inside_domain": int(inside.sum()),
            "source_first_utc": points.valid_time_utc.iloc[0], "source_last_utc": points.valid_time_utc.iloc[-1]}


def main() -> None:
    split = json.loads(SPLIT.read_text(encoding="utf-8"))
    baselines = [baseline_month(month) for month in (7, 8, 9)]
    case_sources = []
    for (year, month), case_id in NEEDED.items():
        case_sources.append({"case_id": case_id, "reuse": False,
                             **source_month(folder_for(year, month) / "trial_verification.json", year, month)})
    for year, case_id in ((2022, "NANMADOL202214"), (2024, "PULASAN202414")):
        case_sources.append({"case_id": case_id, "reuse": True,
                             **source_month(ROOT / f"data/raw/era5/cases/{'MUIFA202212' if year == 2022 else 'BEBINCA202413'}/trial_verification.json", year, 9)})
    tracks = [track_source(case) for case in split["cases"]]
    report = {"status": "step2_source_qc_complete", "audited_utc": utc_now(),
              "assignment_version": split["assignment_version"], "scope_months": [7, 8, 9],
              "reference_years": [2001, 2020], "baseline_months": baselines,
              "new_candidate_months": case_sources, "candidate_tracks": tracks,
              "limits": ["BAVI JMA track is provisional", "New candidate tracks have not yet been aligned to extracted case windows",
                         "Source readiness does not imply event detection or holdout evaluation"]}
    save_json(OUT, report)
    print(f"{report['status']}: {len(baselines)} baselines, {len(case_sources)} new-case month assignments, "
          f"{len(tracks)} track sources")


if __name__ == "__main__":
    main()
