"""Build the immutable November 2001-2020 ERA5 monthly P95/P99 baseline.

Run from the project root:
    python -m src.member_a.build_november_climatology

Use the frozen Member A contract and October r02 float64 quantile method.
No downloads, interpolation, missing-value filling, or forecast publication.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .trial_download_climatology import CONTRACT, ROOT, check_grid, check_times, open_raw, sha256


MONTH = 11
YEARS = tuple(range(2001, 2021))
TIMES_PER_YEAR = 240
EXPECTED_SAMPLES = len(YEARS) * TIMES_PER_YEAR
BASELINE_ID = "era5clim-2001_2020-3h-0p5-calendar_month-m11-v1-r01"
RAW = ROOT / "data/raw/era5/climatology_2001_2020"
PROCESSED = ROOT / "data/processed/era5/climatology_2001_2020"


def source_paths(year: int) -> tuple[Path, Path]:
    folder = RAW / str(year) / "11"
    return (folder / "wind" / f"era5_{year}11_wind.nc",
            folder / "wave" / f"era5_{year}11_wave.nc")


def statistics(year_arrays: list[np.ndarray]) -> tuple:
    """Pool individual weather samples, preserving cells with no observations."""
    yearly = np.stack(year_arrays)
    pooled = yearly.reshape(EXPECTED_SAMPLES, *yearly.shape[2:])
    counts = np.isfinite(pooled).sum(axis=0).astype("int32")
    valid_years = np.isfinite(yearly).any(axis=1).sum(axis=0).astype("uint8")
    flat = np.asarray(pooled, dtype=np.float64).reshape(EXPECTED_SAMPLES, -1)
    available = counts.ravel() > 0
    quantiles = np.full((2, flat.shape[1]), np.nan, dtype=np.float64)
    if available.any():
        quantiles[:, available] = np.nanquantile(
            flat[:, available], [.95, .99], axis=0, method="linear")
    return (quantiles[0].reshape(counts.shape), quantiles[1].reshape(counts.shape),
            counts, valid_years)


def archive_samples(ds: xr.Dataset, target: Path) -> None:
    """Existing sample archives are reusable only when content is identical."""
    if target.exists():
        with xr.open_dataset(target, engine="h5netcdf") as existing:
            xr.testing.assert_identical(ds, existing.load())
        return
    staged = target.with_name(target.name + ".tmp")
    if staged.exists():
        raise FileExistsError(f"Unfinished sample file must be inspected: {staged}")
    target.parent.mkdir(parents=True, exist_ok=True)
    ds.to_netcdf(staged, engine="h5netcdf")
    with xr.open_dataset(staged, engine="h5netcdf") as reread:
        xr.testing.assert_identical(ds, reread.load())
    staged.replace(target)


def build() -> Path:
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    contract_hash, script_hash = sha256(CONTRACT), sha256(Path(__file__))
    published = PROCESSED / "baselines" / BASELINE_ID
    stage = published.with_name(published.name + ".building")
    if published.exists() or stage.exists():
        raise FileExistsError(f"Baseline release or unfinished stage already exists: {published}")
    missing = [str(p.relative_to(ROOT)) for year in YEARS for p in source_paths(year)
               if not p.is_file()]
    if missing:
        raise FileNotFoundError(f"Missing {len(missing)} raw files; first: {missing[0]}")
    if (contract["baseline"]["threshold_quantile"] != .95
            or contract["baseline"]["additional_quantile"] != .99
            or contract["baseline"]["quantile_method"] != "linear"
            or contract["sample_hours_utc"] != list(range(0, 24, 3))):
        raise ValueError("Frozen P95/P99, linear quantile, or sampling contract changed")
    with xr.open_dataset(ROOT / contract["paths"]["case_grid_reference"], engine="h5netcdf") as case:
        lat, lon = case.latitude.values.copy(), case.longitude.values.copy()
    np.testing.assert_array_equal(lat, np.arange(34., 19.9, -.5))
    np.testing.assert_array_equal(lon, np.arange(118., 132.1, .5))
    wind_years, wave_years, records = [], [], []
    for year in YEARS:
        wind_path, wave_path = source_paths(year)
        report_path = RAW / str(year) / "11" / "trial_verification.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if (report.get("status"), report.get("year"), report.get("month")) != ("passed", year, MONTH):
            raise ValueError(f"November inputs have not passed annual verification: {year}")
        for kind, path in (("wind", wind_path), ("wave", wave_path)):
            if (report["files"][kind]["path"] != path.relative_to(ROOT).as_posix()
                    or report["files"][kind]["sha256"] != sha256(path)):
                raise ValueError(f"Raw input differs from annual verification: {year} {kind}")
        wind, wave = open_raw(wind_path), open_raw(wave_path)
        expected_times = pd.date_range(f"{year}-11-01", periods=TIMES_PER_YEAR, freq="3h")
        for kind, raw in (("wind", wind), ("wave", wave)):
            check_times(raw, year, MONTH, kind)
        check_grid(wind, np.arange(34., 19.9, -.25), np.arange(118., 132.1, .25), "wind")
        check_grid(wave, lat, lon, "wave")
        for raw, name, units in ((wind, "u10", ("m/s", "m s**-1")),
                                 (wind, "v10", ("m/s", "m s**-1")), (wave, "swh", ("m",))):
            if (name not in raw or raw[name].dims != ("valid_time", "latitude", "longitude")
                    or raw[name].attrs.get("units") not in units):
                raise ValueError(f"Raw variable, dimensions, or units do not match: {year} {name}")
        selected = wind[["u10", "v10"]].sel(latitude=lat, longitude=lon)
        u, v, hs = selected.u10.values, selected.v10.values, wave.swh.values
        if any(np.isinf(values).any() for values in (u, v, hs)):
            raise ValueError(f"Raw input contains infinity: {year}")
        if np.any(np.isfinite(hs) & (hs < 0)):
            raise ValueError(f"Raw wave height contains negative values: {year}")
        wind_valid = np.isfinite(u) & np.isfinite(v)
        wave_valid = np.isfinite(hs)
        # Keep the existing sample precision; quantiles are promoted to float64.
        speed = np.where(wind_valid, np.hypot(u, v), np.nan)
        joint = wind_valid & wave_valid
        for key, values in (("wind_valid_count", wind_valid),
                            ("wave_valid_count", wave_valid),
                            ("joint_valid_count", joint)):
            if int(values.sum()) != report["validity"][key]:
                raise ValueError(f"Raw verification count differs: {year} {key}")
        dims = ("valid_time", "latitude", "longitude")
        samples = xr.Dataset({
            "u10": (dims, u, {"units": "m/s"}),
            "v10": (dims, v, {"units": "m/s"}),
            "u10_speed": (dims, speed, {"units": "m/s"}),
            "hs": (dims, hs, {"units": "m"}),
            "wind_valid": (dims, wind_valid.astype("uint8")),
            "wave_valid": (dims, wave_valid.astype("uint8")),
            "joint_valid": (dims, joint.astype("uint8")),
        }, coords={"valid_time": expected_times.values, "latitude": lat, "longitude": lon},
            attrs={"year": year, "month": MONTH, "source": contract["dataset"],
                   "spatial_method": "exact_coordinate_selection_no_interpolation",
                   "wind_raw_sha256": report["files"]["wind"]["sha256"],
                   "wave_raw_sha256": report["files"]["wave"]["sha256"]})
        target = PROCESSED / "standardized" / str(year) / "11" / f"samples_{year}11.nc"
        archive_samples(samples, target)
        wind_years.append(speed)
        wave_years.append(hs)
        records.append({
            "year": year,
            "wind_raw": {"path": wind_path.relative_to(ROOT).as_posix(),
                         "sha256": report["files"]["wind"]["sha256"]},
            "wave_raw": {"path": wave_path.relative_to(ROOT).as_posix(),
                         "sha256": report["files"]["wave"]["sha256"]},
            "standardized": {"path": target.relative_to(ROOT).as_posix(), "sha256": sha256(target)},
            "expected_times": TIMES_PER_YEAR,
            "wind_valid_samples": int(wind_valid.sum()),
            "wave_valid_samples": int(wave_valid.sum()),
            "joint_valid_samples": int(joint.sum()),
        })
        print(f"{year}-11: sample archive verified", flush=True)

    wp95, wp99, wc, wy = statistics(wind_years)
    hp95, hp99, hc, hy = statistics(wave_years)
    joint = np.isfinite(np.stack(wind_years)) & np.isfinite(np.stack(wave_years))
    jc = joint.sum(axis=(0, 1)).astype("int32")
    jy = joint.any(axis=1).sum(axis=0).astype("uint8")
    dims = ("month", "latitude", "longitude")
    quality = lambda count: np.where(count == 0, 0, np.where(count == EXPECTED_SAMPLES, 2, 1)).astype("uint8")
    baseline = xr.Dataset({
        "wind_threshold_ms": (dims, wp95[None], {"units": "m/s"}),
        "hs_threshold_m": (dims, hp95[None], {"units": "m"}),
        "wind_p99_ms": (dims, wp99[None], {"units": "m/s"}),
        "hs_p99_m": (dims, hp99[None], {"units": "m"}),
        "wind_sample_count": (dims, wc[None]), "hs_sample_count": (dims, hc[None]),
        "joint_sample_count": (dims, jc[None]),
        "wind_missing_fraction": (dims, (1 - wc / EXPECTED_SAMPLES)[None]),
        "hs_missing_fraction": (dims, (1 - hc / EXPECTED_SAMPLES)[None]),
        "joint_missing_fraction": (dims, (1 - jc / EXPECTED_SAMPLES)[None]),
        "wind_valid_year_count": (dims, wy[None]), "hs_valid_year_count": (dims, hy[None]),
        "joint_valid_year_count": (dims, jy[None]),
        "wind_quality_status": (dims, quality(wc)[None]),
        "hs_quality_status": (dims, quality(hc)[None]),
    }, coords={"month": [MONTH], "latitude": lat, "longitude": lon}, attrs={
        "baseline_id": BASELINE_ID,
        "source": "ERA5 reanalysis-era5-single-levels (Copernicus Climate Data Store)",
        "reference_start": "2001-01-01", "reference_end": "2020-12-31",
        "seasonality": "calendar_month", "quantile": .95, "additional_quantile": .99,
        "quantile_method": "linear", "sample_interval_hours": 3,
        "variable_statistic": "instantaneous", "wind_variable": "u10_speed", "wave_variable": "hs",
        "is_demo": 0, "covered_months": "11", "expected_samples_per_grid": EXPECTED_SAMPLES,
        "spatial_method": "exact coordinate selection then hypot; no interpolation",
        "missing_policy": "retain NaN; no filling", "quantile_calculation_dtype": "float64",
    })
    for field, count in (("wind_threshold_ms", wc), ("hs_threshold_m", hc)):
        values = baseline[field].values[0]
        if not np.array_equal(np.isfinite(values), count > 0):
            raise ValueError(f"Threshold support differs from valid sample counts: {field}")
        if np.any(values[np.isfinite(values)] <= 0):
            raise ValueError(f"Nonpositive threshold: {field}")
    # Recheck all inputs before the atomic release operation.
    for entry in records:
        for kind in ("wind_raw", "wave_raw", "standardized"):
            if sha256(ROOT / entry[kind]["path"]) != entry[kind]["sha256"]:
                raise ValueError(f"Input changed during build: {entry[kind]['path']}")
    if sha256(CONTRACT) != contract_hash or sha256(Path(__file__)) != script_hash:
        raise ValueError("Contract or processing script changed during build")
    stage.mkdir(parents=True)
    threshold = stage / "thresholds.nc"
    baseline.to_netcdf(threshold, engine="h5netcdf")
    with xr.open_dataset(threshold, engine="h5netcdf") as reread:
        xr.testing.assert_identical(baseline, reread.load())
    manifest = {
        "baseline_id": BASELINE_ID, "status": "published",
        "created_utc": datetime.now(timezone.utc).isoformat(), "covered_months": [MONTH],
        "expected_samples_per_grid": EXPECTED_SAMPLES,
        "thresholds_sha256": sha256(threshold), "contract_sha256": contract_hash,
        "processing_script_path": Path(__file__).relative_to(ROOT).as_posix(),
        "processing_script_sha256": script_hash,
        "reference_years": [2001, 2020], "source_dataset": contract["dataset"],
        "source_url": "https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels",
        "yearly_sources_and_samples": records,
        "wind_valid_samples": int(wc.sum()), "wave_valid_samples": int(hc.sum()),
        "joint_valid_samples": int(jc.sum()),
    }
    (stage / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    stage.rename(published)
    print(f"Published {BASELINE_ID}", flush=True)
    return published


if __name__ == "__main__":
    build()
