"""Read-only checks for the EDH 0--60S, 100--180E ERA5 extension.

The northern archive owns the common equator row.  EDH and CDS numerical
differences are recorded rather than silently treated as bitwise equality.
Invalid coordinates, timestamps, values, or different finite support fail.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.member_a.download_expanded_climatology import DIMS, VARIABLES, require
from src.member_a.trial_download_climatology import check_grid, check_times, sha256


NORTH = ROOT / "data/raw/era5/expanded_climatology/n00_n60_e100_e180/v1"
STANDARD_LONGITUDE = np.arange(100.0, 180.01, 0.5)


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path.resolve())


def _units_valid(name: str, units: object) -> bool:
    normalized = str(units).replace(" ", "").replace("−", "-")
    return normalized in ({"m"} if name == "swh" else {"ms-1", "ms**-1", "ms^-1", "m/s"})


def _schema(dataset: xr.Dataset, kind: str, label: str) -> None:
    for name, (parameter, _) in VARIABLES[kind].items():
        require(name in dataset, f"{label}: missing variable {name}")
        field = dataset[name]
        require(field.dims == DIMS, f"{label}/{name}: unexpected dimensions")
        require(field.dtype == np.dtype("float32"), f"{label}/{name}: expected float32")
        require(_units_valid(name, field.attrs.get("units")), f"{label}/{name}: unexpected units")
        require(field.attrs.get("GRIB_paramId") == parameter,
                f"{label}/{name}: unexpected GRIB parameter")


def _value_summary(values: np.ndarray, label: str, *, wave: bool = False) -> dict:
    finite = np.isfinite(values)
    require(finite.any(), f"{label}: no finite data")
    require(not np.isinf(values).any(), f"{label}: infinite data")
    if wave:
        require(not (values[finite] < 0).any(), f"{label}: negative significant wave height")
    valid = values[finite]
    return {
        "values_checked": int(values.size),
        "finite_count": int(finite.sum()),
        "missing_count": int((~finite).sum()),
        "minimum": float(valid.min()),
        "maximum": float(valid.max()),
    }


def _compare(a: np.ndarray, b: np.ndarray, label: str) -> dict:
    require(a.shape == b.shape, f"{label}: seam shape differs")
    require(a.dtype == b.dtype, f"{label}: seam dtype differs")
    finite_a, finite_b = np.isfinite(a), np.isfinite(b)
    missing_mismatches = int((finite_a != finite_b).sum())
    require(missing_mismatches == 0, f"{label}: finite support differs at {missing_mismatches} seam values")
    common = finite_a & finite_b
    require(common.any(), f"{label}: no paired finite seam values")
    delta = b[common].astype(np.float64) - a[common].astype(np.float64)
    return {
        "values_checked": int(a.size),
        "paired_finite": int(common.sum()),
        "both_missing": int((~finite_a & ~finite_b).sum()),
        "missing_mismatches": missing_mismatches,
        "finite_value_mismatches": int(np.count_nonzero(delta)),
        "max_absolute_difference": float(np.abs(delta).max()),
        "rmse": float(np.sqrt(np.mean(delta * delta))),
        "mean_signed_difference_new_minus_north": float(delta.mean()),
        "dtype_matches": True,
        "numeric_policy": "diagnostic_EDH_CDS_difference_not_assumed_zero",
    }


def verify(path, year: int, month: int, kind: str) -> dict:
    """Verify an already exported file without writing or accessing the network."""
    path = Path(path)
    require(kind in VARIABLES, f"Unknown wind/wave kind: {kind}")
    require(2001 <= year <= 2020 and month in (10, 11), "Year/month outside the planned reference archive")
    north_path = NORTH / str(year) / f"{month:02d}" / kind / "source.nc"
    require(path.is_file() and north_path.is_file(), "New export or northern source file is missing")
    north_hash = sha256(north_path)
    north_status_path = north_path.with_name("download_status.json")
    if north_status_path.is_file():
        status = json.loads(north_status_path.read_text(encoding="utf-8-sig"))
        expected_hash = status.get("raw_sha256")
        if expected_hash:
            require(north_hash == expected_hash, "Northern archive differs from its download receipt")

    spacing = 0.25 if kind == "wind" else 0.5
    latitude = np.arange(0.0, -60.01, -spacing)
    longitude = np.arange(100.0, 180.01, spacing)
    north_latitude = np.arange(60.0, -0.01, -spacing)
    native_seam, standardized_seam, summaries = {}, {}, {}
    with xr.open_dataset(path, engine="h5netcdf") as target, xr.open_dataset(north_path, engine="h5netcdf") as north:
        north = north.assign_coords(longitude=north.longitude.values % 360)
        times = check_times(target, year, month, f"south {kind}")
        check_times(north, year, month, f"north {kind}")
        require(np.array_equal(target.valid_time.values, north.valid_time.values), "North/south UTC timestamps differ")
        check_grid(target, latitude, longitude, f"south {kind}")
        check_grid(north, north_latitude, longitude, f"north {kind}")
        _schema(target, kind, "south")
        _schema(north, kind, "north")
        for name in VARIABLES[kind]:
            summaries[name] = _value_summary(target[name].values, f"south {name}", wave=kind == "wave")
            if kind == "wind":
                # Atmospheric 10 m wind is defined over both land and ocean.
                # A missing Zarr chunk must not pass merely because its hole is
                # away from the common equator row; retain the file for repair.
                require(summaries[name]["missing_count"] == 0,
                        f"south {name}: incomplete atmospheric export; "
                        f"{summaries[name]['missing_count']} missing values")
            old = north[name].sel(latitude=0.0).transpose("valid_time", "longitude").values
            new = target[name].sel(latitude=0.0).transpose("valid_time", "longitude").values
            _value_summary(old, f"north seam {name}", wave=kind == "wave")
            native_seam[name] = _compare(old, new, f"native {name}")
            old_std = north[name].sel(latitude=0.0, longitude=STANDARD_LONGITUDE).transpose("valid_time", "longitude").values
            new_std = target[name].sel(latitude=0.0, longitude=STANDARD_LONGITUDE).transpose("valid_time", "longitude").values
            standardized_seam["hs" if name == "swh" else name] = _compare(old_std, new_std, f"standard {name}")
        if kind == "wind":
            old_row = north[["u10", "v10"]].sel(latitude=0.0, longitude=STANDARD_LONGITUDE).load()
            new_row = target[["u10", "v10"]].sel(latitude=0.0, longitude=STANDARD_LONGITUDE).load()
            old_valid = np.isfinite(old_row.u10.values) & np.isfinite(old_row.v10.values)
            new_valid = np.isfinite(new_row.u10.values) & np.isfinite(new_row.v10.values)
            require(np.array_equal(old_valid, new_valid), "Standard wind_valid differs on the equator")
            old_speed = np.where(old_valid, np.hypot(old_row.u10.values, old_row.v10.values), np.nan)
            new_speed = np.where(new_valid, np.hypot(new_row.u10.values, new_row.v10.values), np.nan)
            standardized_seam["u10_speed"] = _compare(old_speed, new_speed, "standard u10_speed")
            validity = {"wind_valid_mismatches": 0}
        else:
            validity = {"wave_valid_mismatches": 0}

    return {
        "status": "passed",
        "times": times,
        "grid_shape": [len(latitude), len(longitude)],
        "bounds_nwse": [0.0, 100.0, -60.0, 180.0],
        "variables": summaries,
        "seam": native_seam,
        "standardized_seam": standardized_seam,
        "standardized_seam_validity": validity,
        "standardized_seam_grid_points": len(STANDARD_LONGITUDE),
        "shared_row_owner": "existing_northern_domain",
        "north_overlap_source": _relative(north_path),
        "source_refs": {"north": {"path": _relative(north_path), "sha256": north_hash}},
        "numerical_comparison_scope": "diagnostic_only; passed_means_schema_values_and_finite_support_valid",
        "new_equator_values_used_in_joint_publication": False,
    }
