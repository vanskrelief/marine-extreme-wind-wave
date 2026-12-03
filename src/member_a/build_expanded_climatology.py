"""Build or verify the immutable October–November expanded-domain ERA5 baseline.

Run from the project root with ``python -m src.member_a.build_expanded_climatology``.
The build verifies all input references, computes both months in latitude blocks,
independently checks the quantiles by rank, and publishes only after auditing
the overlap with the two previous releases. ``--verify-only`` repeats the
numerical audit against an existing release without writing any files.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
import xarray as xr

from .trial_download_climatology import ROOT, sha256


DOMAIN_ID = "n00_n60_e100_e180"
BASELINE_ID = "era5clim-2001_2020-3h-0p5-calendar_month-m10_m11-n00_n60_e100_e180-v1-r01"
DATASET = "reanalysis-era5-single-levels"
CONTRACT = ROOT / "config/member_a_expanded_climatology_v1.json"
RAW_ROOT = ROOT / "data/raw/era5/expanded_climatology" / DOMAIN_ID / "v1"
VERSION_ROOT = ROOT / "data/processed/era5/expanded_climatology" / DOMAIN_ID / "v1"
LEGACY_ROOT = ROOT / "data/processed/era5/climatology_2001_2020"
LEGACY_IDS = {10: "era5clim-2001_2020-3h-0p5-calendar_month-m10-v1-r02",
              11: "era5clim-2001_2020-3h-0p5-calendar_month-m11-v1-r01"}
MONTHS = (10, 11)
YEARS = tuple(range(2001, 2021))
TIMES = {10: 248, 11: 240}
EXPECTED = {str(month): len(YEARS) * TIMES[month] for month in MONTHS}
LAT = np.arange(60., -.1, -.5)
LON = np.arange(100., 180.1, .5)
OLD_LAT = np.arange(34., 19.9, -.5)
OLD_LON = np.arange(118., 132.1, .5)
SAMPLE_DIMS = ("valid_time", "latitude", "longitude")
BASELINE_DIMS = ("month", "latitude", "longitude")
PHYSICAL_FIELDS = ("u10", "v10", "u10_speed", "hs")
MASK_FIELDS = ("wind_valid", "wave_valid", "joint_valid")
QUANTILE_FIELDS = {"wind_threshold_ms": "m/s", "hs_threshold_m": "m",
                   "wind_p99_ms": "m/s", "hs_p99_m": "m"}
COUNT_FIELDS = tuple(prefix + "_sample_count" for prefix in ("wind", "hs", "joint"))
MISSING_FIELDS = tuple(prefix + "_missing_fraction" for prefix in ("wind", "hs", "joint"))
YEAR_FIELDS = tuple(prefix + "_valid_year_count" for prefix in ("wind", "hs", "joint"))
QUALITY_FIELDS = ("wind_quality_status", "hs_quality_status")
FIELD_DTYPES = ({name: "float64" for name in (*QUANTILE_FIELDS, *MISSING_FIELDS)}
                | {name: "int32" for name in COUNT_FIELDS}
                | {name: "uint8" for name in (*YEAR_FIELDS, *QUALITY_FIELDS)})
QUANTILE_ATOL = 1e-12


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def expected_sample_path(folder: Path, year: int, month: int) -> Path:
    return folder / "standardized" / str(year) / f"{month:02d}" / f"samples_{year}{month:02d}.nc"


def track(path: Path, observed: dict[str, str], expected: str | None = None) -> str:
    path = path.resolve()
    require(path.is_relative_to(ROOT), f"Source is outside the project: {path}")
    key = relative(path)
    actual = observed.get(key)
    if actual is None:
        actual = sha256(path)
        observed[key] = actual
    if expected is not None:
        require(actual == expected, f"SHA-256 mismatch: {key}")
    return actual


def read_json(path: Path, observed: dict[str, str], expected: str | None = None) -> dict:
    track(path, observed, expected)
    return json.loads(path.read_text(encoding="utf-8"))


def required_digest(value: str, path: Path) -> str:
    require(isinstance(value, str) and len(value) == 64, f"Missing or invalid source SHA-256: {path}")
    return value


def require_reference(record: dict, path: Path, observed: dict[str, str]) -> None:
    require(record["path"] == relative(path), f"Source path mismatch: {path}")
    track(path, observed, required_digest(record["sha256"], path))


def collect_inputs() -> tuple[dict, dict, dict, dict]:
    observed: dict[str, str] = {}
    contract = read_json(CONTRACT, observed)
    expected_contract = {
        "contract_version": "expanded-climatology-v1.0.0", "domain_id": DOMAIN_ID,
        "dataset": DATASET, "area_north_west_south_east": [60., 100., 0., 180.],
        "reference_years": [2001, 2020], "months": list(MONTHS),
        "sample_hours_utc": list(range(0, 24, 3)), "raw_root": relative(RAW_ROOT),
        "processed_root": relative(VERSION_ROOT),
        "baseline": {"threshold_quantile": .95, "additional_quantile": .99, "quantile_method": "linear"},
    }
    for key, value in expected_contract.items():
        require(contract.get(key) == value, f"Expanded contract field differs: {key}")
    for key, value in {"spacing_degrees": .5, "latitude_count": len(LAT), "longitude_count": len(LON),
                       "latitude_order": "descending", "longitude_order": "ascending",
                       "longitude_convention": "degrees_east_0_to_360"}.items():
        require(contract["grid"].get(key) == value, f"Expanded grid contract field differs: {key}")
    completion = VERSION_ROOT / "download_manifest.json"
    if not completion.is_file():
        raise FileNotFoundError(f"Complete download manifest is required before building: {completion}")
    download = read_json(completion, observed)
    expected_download = {"status": "complete", "domain_id": DOMAIN_ID, "contract_path": relative(CONTRACT),
                         "contract_sha256": observed[relative(CONTRACT)], "verified_month_count": 40,
                         "verified_request_count": 80}
    for key, value in expected_download.items():
        require(download.get(key) == value, f"Download manifest is incomplete or differs: {key}")
    entries = download["monthly_samples"]
    require(len(entries) == 40 and {(e["year"], e["month"]) for e in entries}
            == {(year, month) for year in YEARS for month in MONTHS}, "Exactly 40 verified year/month entries are required")
    by_month = {month: [] for month in MONTHS}
    raw_paths: set[Path] = set()
    for entry in sorted(entries, key=lambda item: (item["month"], item["year"])):
        year, month = entry["year"], entry["month"]
        sample_path = expected_sample_path(VERSION_ROOT, year, month)
        verification_path = sample_path.with_suffix(".verification.json")
        require_reference(entry, sample_path, observed)
        require(entry["verification_path"] == relative(verification_path),
                f"Verification path mismatch: {year}-{month:02d}")
        verification = read_json(verification_path, observed,
                                 required_digest(entry["verification_sha256"], verification_path))
        expected_verification = {"status": "passed", "year": year, "month": month,
                                 "expected_times": TIMES[month], "standardized_sha256": entry["sha256"]}
        for key, value in expected_verification.items():
            require(verification.get(key) == value, f"Sample verification {year}-{month:02d} differs: {key}")
        raw_sources = verification["raw_sources"]
        require(set(raw_sources) == {"wind", "wave"}, f"Both raw wind and wave are required: {year}-{month:02d}")
        for reference in raw_sources.values():
            raw_path = (ROOT / reference["path"]).resolve()
            require(raw_path.is_relative_to(RAW_ROOT), f"Raw source is outside the expanded archive: {raw_path}")
            require_reference(reference, raw_path, observed)
            raw_paths.add(raw_path)
        provenance = entry.get("source_provenance")
        require(provenance == verification.get("source_provenance"), "Sample provider evidence differs")
        if provenance:
            require(set(provenance) == {"wind", "wave"} and verification["source_overlap_passed"],
                    "Missing mixed-source verification")
            for kind, source in provenance.items():
                ref = source["delivery_manifest"]
                path = (ROOT / ref["path"]).resolve()
                require(path.is_relative_to(ROOT), "Delivery manifest outside the project")
                require_reference(ref, path, observed)
                delivered = json.loads(path.read_text(encoding="utf-8-sig"))["files"]
                matches = [row for row in delivered if (row["year"], row["month"], row["kind"]) == (year, month, kind)]
                require(len(matches) == 1 and matches[0]["sha256"] == raw_sources[kind]["sha256"]
                        and matches[0]["file"] == source["delivery_file"]
                        and matches[0]["source_type"] == source["source_type"], "Delivery provider or hash differs")
        by_month[month].append(sample_path)
    require(len(raw_paths) == 80, "The 40 verified samples must reference 80 distinct raw wind/wave inputs")

    legacy = {}
    for month, baseline_id in LEGACY_IDS.items():
        folder = LEGACY_ROOT / "baselines" / baseline_id
        manifest_path = folder / "manifest.json"
        manifest = read_json(manifest_path, observed)
        require(manifest["status"] == "published" and manifest["baseline_id"] == baseline_id
                and manifest["covered_months"] == [month]
                and manifest["expected_samples_per_grid"] == EXPECTED[str(month)], f"Legacy manifest differs: {baseline_id}")
        threshold_path = folder / "thresholds.nc"
        track(threshold_path, observed, required_digest(manifest["thresholds_sha256"], threshold_path))
        records = manifest["yearly_sources_and_samples"]
        require([record["year"] for record in records] == list(YEARS), f"Legacy years differ: {baseline_id}")
        paths = []
        for record in records:
            path = expected_sample_path(LEGACY_ROOT, record["year"], month)
            require_reference(record["standardized"], path, observed)
            paths.append(path)
        legacy[month] = (baseline_id, threshold_path, paths)
    track(Path(__file__), observed)
    return by_month, legacy, observed, download


def check_coordinates(ds: xr.Dataset, latitude: np.ndarray, longitude: np.ndarray, label: str) -> None:
    for axis, expected in (("latitude", latitude), ("longitude", longitude)):
        require(axis in ds.coords and ds[axis].dims == (axis,), f"Coordinate {axis} is not one-dimensional: {label}")
        np.testing.assert_array_equal(ds[axis].values, expected, err_msg=f"{label} {axis}")


def check_sample_schema(ds: xr.Dataset, year: int, month: int, latitude: np.ndarray, longitude: np.ndarray) -> None:
    label = f"{year}-{month:02d}"
    check_coordinates(ds, latitude, longitude, label)
    expected = pd.date_range(f"{year}-{month:02d}-01", periods=TIMES[month], freq="3h")
    require("valid_time" in ds.coords and ds.valid_time.dims == ("valid_time",)
            and pd.DatetimeIndex(ds.valid_time.values).equals(expected), f"UTC timestamps differ: {label}")
    for name in (*PHYSICAL_FIELDS, *MASK_FIELDS):
        require(name in ds and ds[name].dims == SAMPLE_DIMS, f"Sample field or dimension order differs: {label} {name}")
        if name in PHYSICAL_FIELDS:
            units = ("m",) if name == "hs" else ("m/s", "m s**-1")
            require(ds[name].dtype == np.dtype("float32") and ds[name].attrs.get("units") in units,
                    f"Sample dtype or unit differs: {label} {name}")
        else:
            require(ds[name].dtype in (np.dtype("uint8"), np.dtype("bool")), f"Sample mask dtype differs: {label} {name}")


def validate_sample_values(ds: xr.Dataset, label: str) -> tuple[np.ndarray, np.ndarray]:
    u, v, speed, hs = (ds[name].values for name in PHYSICAL_FIELDS)
    require(not any(np.isinf(values).any() for values in (u, v, speed, hs)), f"Infinite sample: {label}")
    require(not np.any(hs < 0), f"Negative wave height: {label}")
    wind = np.isfinite(u) & np.isfinite(v)
    wave = np.isfinite(hs)
    expected_speed = np.where(wind, np.hypot(u, v), np.nan)
    np.testing.assert_array_equal(speed, expected_speed, err_msg=f"Float32 u10/v10 hypot differs: {label}")
    for field, expected in zip(MASK_FIELDS, (wind, wave, wind & wave)):
        np.testing.assert_array_equal(ds[field].values, expected, err_msg=f"Sample {field} differs: {label}")
    return speed, hs


def numpy_quantiles(pooled: np.ndarray, count: np.ndarray) -> np.ndarray:
    flat = pooled.reshape(len(pooled), -1)
    supported = count.ravel() > 0
    quantiles = np.full((2, flat.shape[1]), np.nan, dtype=np.float64)
    if supported.any():
        quantiles[:, supported] = np.nanquantile(flat[:, supported].astype("float64"), [.95, .99], axis=0, method="linear")
    return quantiles.reshape(2, *count.shape)


def rank_quantiles(pooled: np.ndarray, count: np.ndarray) -> np.ndarray:
    """Independent order-statistic interpolation with float64 arithmetic."""
    flat = pooled.reshape(len(pooled), -1)
    supported = np.flatnonzero(count.ravel())
    ordered = np.sort(flat[:, supported].astype("float64"), axis=0)
    columns = np.arange(len(supported))
    result = np.full((2, flat.shape[1]), np.nan, dtype=np.float64)
    for i, fraction in enumerate((.95, .99)):
        rank = (count.ravel()[supported] - 1) * fraction
        below, above = np.floor(rank).astype(int), np.ceil(rank).astype(int)
        lower, upper = ordered[below, columns], ordered[above, columns]
        result[i, supported] = lower + (rank - below) * (upper - lower)
    return result.reshape(2, *count.shape)


def tile_fields(wind: np.ndarray, wave: np.ndarray) -> dict[str, np.ndarray]:
    """Inputs are year × UTC sample × latitude × longitude for one month."""
    samples = wind.shape[0] * wind.shape[1]
    fields = {}
    wind_valid, wave_valid = np.isfinite(wind), np.isfinite(wave)
    for prefix, valid in (("wind", wind_valid), ("hs", wave_valid), ("joint", wind_valid & wave_valid)):
        count = valid.sum(axis=(0, 1), dtype=np.int32)
        fields[prefix + "_sample_count"] = count
        fields[prefix + "_missing_fraction"] = 1 - count / samples
        fields[prefix + "_valid_year_count"] = valid.any(axis=1).sum(axis=0).astype("uint8")
        if prefix != "joint":
            values = wind if prefix == "wind" else wave
            p95, p99 = numpy_quantiles(values.reshape(samples, *count.shape), count)
            threshold_name, p99_name = (("wind_threshold_ms", "wind_p99_ms") if prefix == "wind"
                                        else ("hs_threshold_m", "hs_p99_m"))
            fields[threshold_name], fields[p99_name] = p95, p99
            fields[prefix + "_quality_status"] = np.where(count == 0, 0, np.where(count == samples, 2, 1)).astype("uint8")
    return fields


def independent_tile_fields(wind: np.ndarray, wave: np.ndarray) -> dict[str, np.ndarray]:
    """Derive counts by year first, and derive quantiles without NumPy's quantile functions."""
    expected = wind.shape[0] * wind.shape[1]
    wind_valid, hs_valid = ~np.isnan(wind), ~np.isnan(wave)
    fields = {}
    for prefix, valid in (("wind", wind_valid), ("hs", hs_valid), ("joint", wind_valid & hs_valid)):
        counts_by_year = np.count_nonzero(valid, axis=1)
        count = counts_by_year.sum(axis=0)
        fields[prefix + "_sample_count"] = count
        fields[prefix + "_missing_fraction"] = (expected - count) / expected
        fields[prefix + "_valid_year_count"] = np.count_nonzero(counts_by_year, axis=0)
        if prefix != "joint":
            values = wind if prefix == "wind" else wave
            p95, p99 = rank_quantiles(values.reshape(expected, *count.shape), count)
            threshold_name, p99_name = (("wind_threshold_ms", "wind_p99_ms") if prefix == "wind"
                                        else ("hs_threshold_m", "hs_p99_m"))
            fields[threshold_name], fields[p99_name] = p95, p99
            fields[prefix + "_quality_status"] = (count > 0).astype("uint8") + (count == expected)
    return fields


def compare_quantile(actual: np.ndarray, expected: np.ndarray, name: str) -> float:
    np.testing.assert_allclose(actual, expected, rtol=0, atol=QUANTILE_ATOL, equal_nan=True, err_msg=name)
    finite = np.isfinite(expected)
    return float(np.max(np.abs(actual[finite] - expected[finite]), initial=0))


def compare_other_field(actual: np.ndarray, expected: np.ndarray, name: str, label: str) -> None:
    if name in MISSING_FIELDS:
        np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-15, err_msg=label)
    else:
        np.testing.assert_array_equal(actual, expected, err_msg=label)


def latitude_tiles(size: int, block: int):
    for start in range(0, size, block):
        yield slice(start, min(start + block, size))


def month_fields(paths: list[Path], month: int, block: int,
                 existing: xr.Dataset | None = None) -> tuple[dict, dict]:
    fields = {name: np.empty((len(LAT), len(LON)), dtype=dtype) for name, dtype in FIELD_DTYPES.items()}
    max_errors = {name: 0. for name in QUANTILE_FIELDS}
    with ExitStack() as stack:
        datasets = [stack.enter_context(xr.open_dataset(path, engine="h5netcdf", cache=False)) for path in paths]
        for year, ds in zip(YEARS, datasets):
            check_sample_schema(ds, year, month, LAT, LON)
        for tile in latitude_tiles(len(LAT), block):
            shape = (len(YEARS), TIMES[month], tile.stop - tile.start, len(LON))
            wind, wave = np.empty(shape, dtype="float32"), np.empty(shape, dtype="float32")
            for i, (year, ds) in enumerate(zip(YEARS, datasets)):
                label = f"{year}-{month:02d}, latitude indices {tile.start}:{tile.stop}"
                wind[i], wave[i] = validate_sample_values(ds.isel(latitude=tile), label)
            independent = independent_tile_fields(wind, wave)
            if existing is None:
                actual = tile_fields(wind, wave)
            else:
                actual = {name: existing[name].isel(latitude=tile).values for name in FIELD_DTYPES}
            for name in FIELD_DTYPES:
                if name in QUANTILE_FIELDS:
                    max_errors[name] = max(max_errors[name], compare_quantile(actual[name], independent[name], name))
                    count = independent[("wind" if name.startswith("wind") else "hs") + "_sample_count"]
                    np.testing.assert_array_equal(np.isfinite(actual[name]), count > 0, err_msg=f"Threshold support {name}")
                    require(not np.any(actual[name] <= 0), f"Nonpositive threshold: {month} {name}")
                else:
                    compare_other_field(actual[name], independent[name], name, f"{month} {name}")
                fields[name][tile] = actual[name]
            print(f"{month:02d} latitude rows {tile.start + 1}–{tile.stop}/{len(LAT)} verified", flush=True)
    return fields, max_errors


def difference_summary(old: np.ndarray, new: np.ndarray) -> dict:
    old_valid, new_valid = np.isfinite(old), np.isfinite(new)
    both = old_valid & new_valid
    different = both & (old != new)
    delta = np.abs(old[different].astype("float64") - new[different].astype("float64"))
    return {"compared": int(old.size), "both_finite": int(both.sum()),
            "both_missing": int((~old_valid & ~new_valid).sum()),
            "old_only_finite": int((old_valid & ~new_valid).sum()),
            "expanded_only_finite": int((~old_valid & new_valid).sum()),
            "finite_value_difference_count": int(different.sum()),
            "max_absolute_difference": float(delta.max(initial=0)),
            "sum_absolute_difference": float(delta.sum())}


def merge_differences(total: dict, one: dict) -> None:
    for key, value in one.items():
        if key == "max_absolute_difference":
            total[key] = max(total.get(key, 0.), value)
        else:
            total[key] = total.get(key, 0) + value


def audit_overlap(month: int, expanded_paths: list[Path], legacy: tuple, fields: dict) -> dict:
    baseline_id, threshold_path, legacy_paths = legacy
    new_lat = np.flatnonzero(np.isin(LAT, OLD_LAT))
    new_lon = np.flatnonzero(np.isin(LON, OLD_LON))
    np.testing.assert_array_equal(LAT[new_lat], OLD_LAT)
    np.testing.assert_array_equal(LON[new_lon], OLD_LON)
    index = np.ix_(new_lat, new_lon)
    lat_slice = slice(new_lat[0], new_lat[-1] + 1)
    lon_slice = slice(new_lon[0], new_lon[-1] + 1)
    shape = (len(YEARS), TIMES[month], len(OLD_LAT), len(OLD_LON))
    old_wind, old_wave = np.empty(shape, dtype="float32"), np.empty(shape, dtype="float32")
    sample_changes = {name: {} for name in PHYSICAL_FIELDS}
    for i, (year, expanded, old) in enumerate(zip(YEARS, expanded_paths, legacy_paths)):
        with (xr.open_dataset(old, engine="h5netcdf") as old_ds,
              xr.open_dataset(expanded, engine="h5netcdf") as new_ds):
            check_sample_schema(old_ds, year, month, OLD_LAT, OLD_LON)
            old_wind[i], old_wave[i] = validate_sample_values(old_ds, f"legacy {year}-{month:02d}")
            subset = new_ds.isel(latitude=lat_slice, longitude=lon_slice)
            for name in PHYSICAL_FIELDS:
                merge_differences(sample_changes[name], difference_summary(old_ds[name].values, subset[name].values))
    independent = independent_tile_fields(old_wind, old_wave)
    comparisons = {}
    legacy_errors = {}
    with xr.open_dataset(threshold_path, engine="h5netcdf") as legacy_ds:
        check_coordinates(legacy_ds, OLD_LAT, OLD_LON, baseline_id)
        require(legacy_ds.attrs.get("baseline_id") == baseline_id and legacy_ds.month.values.tolist() == [month],
                f"Legacy threshold identity differs: {baseline_id}")
        for name in FIELD_DTYPES:
            require(name in legacy_ds and legacy_ds[name].dims == BASELINE_DIMS, f"Legacy field differs: {name}")
            old = legacy_ds[name].isel(month=0).values
            if name in QUANTILE_FIELDS:
                legacy_errors[name] = compare_quantile(old, independent[name], "legacy " + name)
            else:
                compare_other_field(old, independent[name], name, f"Legacy {name}")
            comparisons[name] = difference_summary(old, fields[name][index])
    for name, summary in comparisons.items():
        source = sample_changes["u10_speed" if name.startswith("wind") else "hs"]
        if name.startswith("joint"):
            source_is_identical = all(not any(sample_changes[var][key] for key in (
                "old_only_finite", "expanded_only_finite", "finite_value_difference_count")) for var in ("u10_speed", "hs"))
        else:
            source_is_identical = not any(source[key] for key in (
                "old_only_finite", "expanded_only_finite", "finite_value_difference_count"))
        if source_is_identical:
            require(summary["old_only_finite"] == summary["expanded_only_finite"] == 0
                    and summary["max_absolute_difference"] <= (QUANTILE_ATOL if name in QUANTILE_FIELDS else 0),
                    f"Overlap differs with identical source samples: month {month} {name}")
    return {"status": "passed", "legacy_baseline_id": baseline_id,
            "grid": [len(OLD_LAT), len(OLD_LON)], "grid_cells_checked": int(len(OLD_LAT) * len(OLD_LON)),
            "matched_utc_samples_per_grid": EXPECTED[str(month)],
            "sample_differences": sample_changes, "baseline_field_differences": comparisons,
            "legacy_recomputed_quantile_max_absolute_difference": legacy_errors}


def dataset_from_fields(fields: dict, source_counts=None) -> xr.Dataset:
    variables = {}
    for name in FIELD_DTYPES:
        attrs = {"units": QUANTILE_FIELDS[name]} if name in QUANTILE_FIELDS else {}
        variables[name] = (BASELINE_DIMS, np.stack([fields[month][name] for month in MONTHS]), attrs)
    return xr.Dataset(variables, coords={"month": list(MONTHS), "latitude": LAT, "longitude": LON}, attrs={
        "baseline_id": BASELINE_ID, "domain_id": DOMAIN_ID,
        "source": ("ERA5 reanalysis from Copernicus Climate Data Store and Earth Data Hub"
                   if source_counts and any(key.startswith("EDH_") for key in source_counts)
                   else "ERA5 reanalysis-era5-single-levels (Copernicus Climate Data Store)"),
        "reference_start": "2001-01-01", "reference_end": "2020-12-31",
        "seasonality": "calendar_month", "quantile": .95, "additional_quantile": .99,
        "quantile_method": "linear", "sample_interval_hours": 3, "variable_statistic": "instantaneous",
        "wind_variable": "u10_speed", "wave_variable": "hs", "is_demo": 0, "covered_months": "10,11",
        "expected_samples_per_grid_by_month": np.array([EXPECTED[str(month)] for month in MONTHS], dtype="int32"),
        "spatial_method": "exact coordinate selection then float32 hypot; no interpolation",
        "missing_policy": "retain NaN; no filling", "quantile_calculation_dtype": "float64",
    })


def check_existing(published: Path, observed: dict[str, str]) -> tuple[dict, xr.Dataset]:
    manifest = json.loads((published / "manifest.json").read_text(encoding="utf-8"))
    require(manifest.get("status") == "published" and manifest.get("baseline_id") == BASELINE_ID
            and manifest.get("covered_months") == list(MONTHS)
            and manifest.get("validation", {}).get("status") == "passed", "Existing release is incomplete or differs")
    require(manifest.get("input_sha256") == observed, "Existing release input or processing hashes differ")
    threshold_path = published / "thresholds.nc"
    require(sha256(threshold_path) == manifest["thresholds_sha256"], "Existing thresholds have changed")
    with xr.open_dataset(threshold_path, engine="h5netcdf") as existing:
        baseline = existing.load()
    require(sha256(threshold_path) == manifest["thresholds_sha256"], "Existing thresholds changed during read")
    require(baseline.attrs.get("baseline_id") == BASELINE_ID and baseline.month.values.tolist() == list(MONTHS),
            "Existing threshold identity differs")
    check_coordinates(baseline, LAT, LON, BASELINE_ID)
    require(set(baseline.data_vars) == set(FIELD_DTYPES), "Existing threshold fields differ")
    for name, dtype in FIELD_DTYPES.items():
        require(baseline[name].dims == BASELINE_DIMS and baseline[name].dtype == np.dtype(dtype),
                f"Existing threshold dimension or dtype differs: {name}")
    return manifest, baseline


def require_unchanged(observed: dict[str, str]) -> None:
    for name, expected in observed.items():
        require(sha256(ROOT / name) == expected, f"Source changed during validation: {name}")


def build(latitude_block: int = 8, verify_only: bool = False) -> Path:
    require(1 <= latitude_block <= 16, "Latitude block must be between 1 and 16 rows")
    by_month, legacy, observed, download = collect_inputs()
    published = VERSION_ROOT / "baseline"
    existing = None
    if published.exists():
        prior_manifest, existing = check_existing(published, observed)
        if not verify_only:
            print(f"Reused verified immutable baseline: {published}", flush=True)
            return published
    elif verify_only:
        raise FileNotFoundError(f"No baseline to verify: {published}")
    fields, errors, overlap, coverage = {}, {}, {}, {}
    for month in MONTHS:
        existing_month = existing.sel(month=month) if existing is not None else None
        fields[month], errors[str(month)] = month_fields(by_month[month], month, latitude_block, existing_month)
        overlap[str(month)] = audit_overlap(month, by_month[month], legacy[month], fields[month])
        coverage[str(month)] = {name: {"cells_with_samples": int((fields[month][name] > 0).sum()),
                                       "valid_samples": int(fields[month][name].sum())} for name in COUNT_FIELDS}
    validation = {"status": "passed", "method": "independent float64 sorted ranks with linear interpolation",
                  "quantile_absolute_tolerance": QUANTILE_ATOL, "all_grid_cells_checked_per_month": len(LAT) * len(LON),
                  "all_baseline_fields_checked_per_month": len(FIELD_DTYPES), "quantile_max_absolute_difference": errors,
                  "all_standardized_sample_values_and_masks_checked": True,
                  "legacy_overlap_by_month": overlap, "coverage_by_month": coverage}
    source_counts = {}
    for entry in download["monthly_samples"]:
        for kind in ("wind", "wave"):
            source_type = entry.get("source_provenance", {}).get(kind, {}).get("source_type", "CDS_original")
            source_counts[source_type] = source_counts.get(source_type, 0) + 1
    baseline = dataset_from_fields(fields, source_counts)
    if existing is not None:
        require_unchanged(observed)
        xr.testing.assert_identical(baseline, existing)
        require(overlap == prior_manifest["validation"]["legacy_overlap_by_month"]
                and coverage == prior_manifest["validation"]["coverage_by_month"]
                and errors == prior_manifest["validation"]["quantile_max_absolute_difference"], "Recorded independent audit differs")
        require(sha256(published / "thresholds.nc") == prior_manifest["thresholds_sha256"],
                "Published thresholds changed during verification")
        print(f"Independent verification passed: {published}", flush=True)
        return published
    manifest = {"baseline_id": BASELINE_ID, "domain_id": DOMAIN_ID, "status": "published",
                "created_utc": datetime.now(timezone.utc).isoformat(), "covered_months": list(MONTHS),
                "reference_years": [2001, 2020], "source_dataset": DATASET, "source_file_counts": source_counts,
                "expected_samples_per_grid_by_month": EXPECTED,
                "contract_path": relative(CONTRACT), "contract_sha256": observed[relative(CONTRACT)],
                "download_manifest_path": relative(VERSION_ROOT / "download_manifest.json"),
                "download_manifest_sha256": observed[relative(VERSION_ROOT / "download_manifest.json")],
                "processing_script_path": relative(Path(__file__)), "processing_script_sha256": observed[relative(Path(__file__))],
                "monthly_samples": download["monthly_samples"], "input_sha256": observed, "validation": validation}
    with TemporaryDirectory(prefix=".baseline-", dir=VERSION_ROOT) as temp:
        stage = Path(temp) / "release"
        stage.mkdir()
        threshold = stage / "thresholds.nc"
        baseline.to_netcdf(threshold, engine="h5netcdf")
        with xr.open_dataset(threshold, engine="h5netcdf") as written:
            xr.testing.assert_identical(baseline, written.load())
        manifest["thresholds_sha256"] = sha256(threshold)
        (stage / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        require_unchanged(observed)
        try:
            stage.rename(published)
        except OSError:
            if not published.is_dir():
                raise
            check_existing(published, observed)
    print(f"Published {BASELINE_ID}: {published}", flush=True)
    return published


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--latitude-block", type=int, default=8, help="Latitude rows per block (1–16, default 8)")
    parser.add_argument("--verify-only", action="store_true", help="Repeat the full audit without publishing")
    args = parser.parse_args()
    build(args.latitude_block, args.verify_only)


if __name__ == "__main__":
    main()
