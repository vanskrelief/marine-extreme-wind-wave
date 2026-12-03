"""Complete the global climatology and verify the inherited and new samples."""

from contextlib import ExitStack
from pathlib import Path
import shutil
import sys
from uuid import uuid4

import h5py
import numpy as np
import pandas as pd
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import polar_g1_g2_domain as previous
from scripts import polar_global_domain as domain
from scripts.build_polar_g1_g2_climatology import (
    FIELDS, GIB, KINDS, SOURCE_ROOT, STORES, read, ref, save_baseline, utc_now, write_json,
)
from src.member_a import build_expanded_climatology as c
from src.member_a.download_expanded_climatology import run_lock

OLD_MONTH = (2017, 10)
REPAIR_ROWS = slice(240, 301)
REPAIR_COLUMNS = slice(660, 720)
REPAIR_DIR = ROOT / "data/raw/era5/repairs/edh_swh_201710_s30_s60_e330_e359p5/v1"
REPAIR_COUNT = 866396
G3_DIR = ROOT / "data/ERA5_EDH_POLAR_2001-2020_ON_G3"
G3_SOURCE = G3_DIR / "manifest.json"
CAP_SAMPLES = 120, 240
REPAIR_FIELDS = tuple(k for k in c.FIELD_DTYPES if not k.startswith("wind_"))
GEOMETRY = "complete global 0.5 degree grid"


def check_space(bytes_needed):
    c.require(shutil.disk_usage(domain.OUTPUT).free >= bytes_needed,
              f"Volume needs {bytes_needed / GIB:.2f} more GiB available for this stage")


def inventory():
    manifest = read(G3_SOURCE)
    expected = {(y, m, cap, kind) for m in c.MONTHS for y in c.YEARS
                for cap in domain.CAP_ROWS for kind in KINDS}
    rows = manifest["files"]
    items = {(r["year"], r["month"], r["cap"], r["kind"]): r for r in rows}
    c.require(manifest["schema"] == "era5-edh-polar-handoff-v1" and manifest["group"] == "G3"
              and manifest["longitude_east_half_open"] == [240, 360]
              and manifest["latitude_bounds_north_south"] == {"N": [90, 60], "S": [-60, -90]}
              and manifest["utc_sampling_hours"] == list(range(0, 24, 3))
              and len(rows) == manifest["expected_files"] == manifest["verified_files"] == len(expected)
              and items.keys() == expected, "Incomplete or invalid G3 inventory")
    sources = {}
    for (year, month, cap, kind), row in items.items():
        relative = f"files/era5_polar_G3_{cap}_{year}{month:02d}_{kind}.nc"
        path = G3_DIR / relative
        c.require(row["group"] == "G3" and row["path"] == relative
                  and row["source_url"] == f"{SOURCE_ROOT}/{STORES[kind]}"
                  and row["verification"] == "passed" and path.is_file()
                  and not path.is_symlink() and path.stat().st_size == row["bytes"],
                  f"Invalid G3 input: {relative}")
        sources[year, month, cap, kind] = path, row["sha256"]
    return sources


def dates(year, month):
    return pd.date_range(f"{year}-{month:02d}-01", periods=c.TIMES[month], freq="3h")


def g3_samples(year, month, sources):
    shape = (c.TIMES[month], *CAP_SAMPLES)
    physical = {k: np.empty(shape, dtype="float32") for k in ("u10", "v10", "hs")}
    source_refs = {}
    for index, (cap, rows) in enumerate(domain.CAP_ROWS.items()):
        tile_slice = slice(index * 60, (index + 1) * 60)
        source_refs[cap] = {}
        for kind, fields in KINDS.items():
            path, sha256 = sources[year, month, cap, kind]
            source_refs[cap][kind] = ref(path, sha256)
            step, stride = (0.25, 2) if kind == "wind" else (0.5, 1)
            north = 90 if cap == "N" else -60
            native_lat = np.arange(north, north - 30 - step / 2, -step)
            native_lon = np.arange(240, 360, step)
            latitude_selection = slice(None, -1, stride) if cap == "N" else slice(stride, None, stride)
            np.testing.assert_array_equal(native_lat[latitude_selection], domain.LAT[rows])
            np.testing.assert_array_equal(native_lon[::stride], domain.LON[domain.G3_COLUMNS])
            with xr.open_dataset(path, engine="h5netcdf", cache=False) as raw:
                c.check_coordinates(raw, native_lat, native_lon, str(path))
                c.require(raw.valid_time.dims == ("valid_time",)
                          and pd.DatetimeIndex(raw.valid_time.values).equals(dates(year, month))
                          and set(raw.data_vars) == set(fields)
                          and raw.attrs["source_url"] == f"{SOURCE_ROOT}/{STORES[kind]}",
                          f"UTC axis, variables, or source differs: {path}")
                for name, (parameter, units) in fields.items():
                    field = raw[name]
                    c.require(field.dims == c.SAMPLE_DIMS and field.dtype == np.dtype("float32")
                              and field.attrs["GRIB_paramId"] == parameter and field.attrs["units"] == units,
                              f"Field metadata differs: {path} {name}")
                    values = field.values
                    if kind == "wind":
                        c.require(np.isfinite(values).all(), f"Invalid wind samples: {path}")
                    else:
                        c.require(np.isfinite(values).any() and not np.isinf(values).any()
                                  and not (values < 0).any(), f"Invalid wave samples: {path}")
                    physical["hs" if name == "swh" else name][:, tile_slice] = values[:, latitude_selection, ::stride]
    physical["u10_speed"] = np.hypot(physical["u10"], physical["v10"])
    physical["wind_valid"] = (np.isfinite(physical["u10"]) & np.isfinite(physical["v10"])).astype("uint8")
    physical["wave_valid"] = np.isfinite(physical["hs"]).astype("uint8")
    physical["joint_valid"] = physical["wind_valid"] & physical["wave_valid"]
    return physical, source_refs


def load_repair():
    receipt = REPAIR_DIR / "receipt.json"
    path = REPAIR_DIR / "source.nc"
    record = read(receipt)
    c.require(record["status"] == "verified" and record["finite_count"] == REPAIR_COUNT,
              "The October 2017 repair has no passing source receipt")
    refs = {"receipt": ref(receipt), "sample": ref(path, record["sha256"])}
    with xr.open_dataset(path, engine="h5netcdf", cache=False) as repair:
        c.check_coordinates(repair, domain.LAT[REPAIR_ROWS], domain.LON[REPAIR_COLUMNS], str(path))
        c.require(repair.valid_time.dims == ("valid_time",)
                  and pd.DatetimeIndex(repair.valid_time.values).equals(dates(*OLD_MONTH))
                  and set(repair.data_vars) == {"swh"}, f"Repair coordinates differ: {path}")
        wave = repair.swh
        c.require(wave.dims == c.SAMPLE_DIMS and wave.dtype == np.dtype("float32") and wave.attrs["units"] == "m",
                  f"Repair field metadata differs: {path}")
        values = wave.values
        c.require(np.isfinite(values).sum() == REPAIR_COUNT and not np.isinf(values).any()
                  and not (values < 0).any(), f"Invalid repair values: {path}")
    return values, refs


def affected_regions(polar, old_path, repair):
    regions = {k: [] for k in FIELDS}
    for i, rows in enumerate(domain.CAP_ROWS.values()):
        sample_rows = slice(i * 60, (i + 1) * 60)
        for name in FIELDS:
            regions[name].append((rows, domain.G3_COLUMNS, polar[name][:, sample_rows]))
    if repair is not None:
        zone = np.s_[:, REPAIR_ROWS, REPAIR_COLUMNS]
        finite = np.isfinite(repair)
        with h5py.File(old_path, "r") as old:
            before = old["hs"][zone]
            c.require(np.isnan(before).all() and not old["wave_valid"][zone].any()
                      and not old["joint_valid"][zone].any(), "October 2017 repair would overwrite source data")
            regions["hs"].append((REPAIR_ROWS, REPAIR_COLUMNS, np.where(finite, repair, before)))
            regions["wave_valid"].append((REPAIR_ROWS, REPAIR_COLUMNS, finite.astype("uint8")))
            regions["joint_valid"].append((REPAIR_ROWS, REPAIR_COLUMNS, old["wind_valid"][zone] & finite))
    return regions


def overwrite_attributes(file):
    file.attrs.update(domain_id=domain.DOMAIN, coverage_geometry=GEOMETRY, polar_source_groups="G1,G2,G3")


def verify_month(path, old_path, regions, year, month):
    with xr.open_dataset(path, engine="h5netcdf", cache=False) as actual:
        c.check_sample_schema(actual, year, month, domain.LAT, domain.LON)
        np.testing.assert_array_equal(actual.domain_covered.values, domain.COVERED)
        c.require(actual.attrs["domain_id"] == domain.DOMAIN
                  and actual.attrs["coverage_geometry"] == GEOMETRY
                  and actual.attrs["polar_source_groups"] == "G1,G2,G3", f"Metadata differs: {path}")
    with h5py.File(old_path, "r") as old, h5py.File(path, "r") as new:
        np.testing.assert_array_equal(old["domain_covered"][:], previous.COVERED)
        for name in ("valid_time", "latitude", "longitude"):
            np.testing.assert_array_equal(new[name][:], old[name][:])
        for name in FIELDS:
            previous_field, field = old[name], new[name]
            c.require(previous_field.chunks == field.chunks and previous_field.dtype == field.dtype,
                      f"Field chunk layout changed: {path} {name}")
            for frame, latitude, longitude in previous_field.iter_chunks():
                pieces = []
                for rlat, rlon, update in regions[name]:
                    south_limit = min(latitude.stop, rlat.stop)
                    north_limit = max(latitude.start, rlat.start)
                    east_limit = min(longitude.stop, rlon.stop)
                    west_limit = max(longitude.start, rlon.start)
                    if north_limit < south_limit and west_limit < east_limit:
                        local = np.s_[:, north_limit-latitude.start:south_limit-latitude.start,
                                      west_limit-longitude.start:east_limit-longitude.start]
                        original = np.s_[frame, north_limit-rlat.start:south_limit-rlat.start,
                                         west_limit-rlon.start:east_limit-rlon.start]
                        pieces.append((local, update[original]))
                if pieces:
                    chunk = frame, latitude, longitude
                    expected = previous_field[chunk]
                    for selection, values in pieces:
                        expected[selection] = values
                    actual = field[chunk]
                    if name in c.PHYSICAL_FIELDS:
                        expected, actual = expected.view("uint32"), actual.view("uint32")
                    np.testing.assert_array_equal(actual, expected, err_msg=f"{path} {name} {chunk}")
                else:
                    offset = frame.start, latitude.start, longitude.start
                    c.require(previous_field.id.read_direct_chunk(offset) == field.id.read_direct_chunk(offset),
                              f"Untouched compressed chunk differs: {path} {name} {offset}")


def merge_month(path, old_path, regions, year, month):
    if not path.exists():
        check_space(old_path.stat().st_size + GIB)
        path.parent.mkdir(parents=True, exist_ok=True)
        stage = path.with_name(f".{path.name}.{uuid4().hex}.part")
        try:
            shutil.copyfile(old_path, stage)
            with h5py.File(stage, "r+") as cube:
                overwrite_attributes(cube)
                cube["domain_covered"][:] = domain.COVERED
                for name, pieces in regions.items():
                    for rows, columns, samples in pieces:
                        cube[name][:, rows, columns] = samples
            verify_month(stage, old_path, regions, year, month)
            stage.replace(path)
        finally:
            stage.unlink(missing_ok=True)
    else:
        verify_month(path, old_path, regions, year, month)


def verified_fields(wind, wave):
    output = {name: np.empty(wind.shape[-2:], dtype=dtype) for name, dtype in c.FIELD_DTYPES.items()}
    maxima = {name: 0.0 for name in c.QUANTILE_FIELDS}
    for block in c.latitude_tiles(wind.shape[2], 4):
        wind_block, wave_block = wind[:, :, block, :], wave[:, :, block, :]
        actual = c.tile_fields(wind_block, wave_block)
        independent = c.independent_tile_fields(wind_block, wave_block)
        for name, values in actual.items():
            if name in c.QUANTILE_FIELDS:
                maxima[name] = max(maxima[name], c.compare_quantile(values, independent[name], name))
            else:
                c.compare_other_field(values, independent[name], name, name)
            output[name][block] = values
    return output, maxima


def baseline_dataset(source, polar_fields, repaired_fields, repair_cell_mask):
    with xr.open_dataset(source, engine="h5netcdf") as ds:
        old = ds.load()
    c.check_coordinates(old, domain.LAT, domain.LON, "G1/G2 threshold coordinates")
    np.testing.assert_array_equal(old.month, c.MONTHS)
    np.testing.assert_array_equal(old.domain_covered, previous.COVERED)
    c.require(set(old.data_vars) == {*c.FIELD_DTYPES, "domain_covered"}, "Unexpected G1/G2 baseline schema")
    result = old.copy(deep=True)
    result.attrs.update(domain_id=domain.DOMAIN, baseline_id=domain.BASELINE_ID,
                        coverage_geometry=GEOMETRY, polar_source_groups="G1,G2,G3")
    result.domain_covered.values[:] = domain.COVERED
    for name in c.FIELD_DTYPES:
        field = result[name]
        c.require(field.dims == c.BASELINE_DIMS and field.dtype == np.dtype(c.FIELD_DTYPES[name]),
                  f"G1/G2 threshold dtype/dimensions differ: {name}")
        for month_index, month in enumerate(c.MONTHS):
            for cap_index, rows in enumerate(domain.CAP_ROWS.values()):
                piece = slice(cap_index * 60, (cap_index + 1) * 60)
                field.values[month_index, rows, domain.G3_COLUMNS] = polar_fields[month][name][piece]
            preserved = previous.COVERED.copy()
            if month == OLD_MONTH[1] and name in REPAIR_FIELDS:
                field.values[month_index, REPAIR_ROWS, REPAIR_COLUMNS][repair_cell_mask] = repaired_fields[name][repair_cell_mask]
                preserved[REPAIR_ROWS, REPAIR_COLUMNS] &= ~repair_cell_mask
            np.testing.assert_array_equal(field.values[month_index, preserved],
                                          old[name].values[month_index, preserved])
    return result


def build():
    with run_lock(domain.OUTPUT):
        sources = inventory()
        g3_manifest = ref(G3_SOURCE)
        inherited_manifest_path = previous.BASELINE / "manifest.json"
        inherited_manifest = read(inherited_manifest_path)
        inherited_manifest_ref = ref(inherited_manifest_path)
        c.require(inherited_manifest["status"] == "published"
                  and inherited_manifest["validation"]["status"] == "passed"
                  and inherited_manifest["baseline_id"] == previous.BASELINE_ID, "Incomplete G1/G2 baseline")
        inherited_threshold_path = previous.BASELINE / "thresholds.nc"
        inherited_threshold_ref = ref(inherited_threshold_path, inherited_manifest["thresholds_sha256"])
        monthly, thresholds, errors = {}, {}, {}
        repair = repair_refs = None
        for month in c.MONTHS:
            shape = (len(c.YEARS), c.TIMES[month], *CAP_SAMPLES)
            map_paths = [domain.OUTPUT / f".{name}-m{month}.dat" for name in ("wind", "wave")]
            check_space(np.prod(shape).item() * 8 + GIB)
            wind, wave = [np.memmap(path, mode="w+", shape=shape, dtype="float32") for path in map_paths]
            try:
                for i, year in enumerate(c.YEARS):
                    key = f"{year}-{month:02d}"
                    before = c.expected_sample_path(previous.OUTPUT, year, month)
                    expected = inherited_manifest["monthly"][key]["cube"]
                    before_ref = ref(before, expected["sha256"])
                    c.require(before_ref == expected, f"Unexpected G1/G2 cube path: {key}")
                    polar, raw = g3_samples(year, month, sources)
                    if (year, month) == OLD_MONTH:
                        repair, repair_refs = load_repair()
                    active_repair = repair if (year, month) == OLD_MONTH else None
                    target = c.expected_sample_path(domain.OUTPUT, year, month)
                    merge_month(target, before, affected_regions(polar, before, active_repair), year, month)
                    monthly[key] = {"cube": ref(target), "sources": {"inherited": before_ref, "G3": raw}}
                    if active_repair is not None:
                        monthly[key]["sources"]["wave_repair"] = repair_refs
                    wind[i], wave[i] = polar["u10_speed"], polar["hs"]
                    del polar
                    write_json(domain.AUDIT / "build_status.json", {"status": "running", "stage": "monthly_merge",
                               "last_month": key, "completed_cubes": len(monthly)})
                    print(f"{key}: merged and verified {len(monthly)}/40 monthly cubes", flush=True)
                write_json(domain.AUDIT / "build_status.json", {"status": "running", "stage": "independent_thresholds",
                           "month": month, "completed_cubes": len(monthly)})
                thresholds[month], errors[month] = verified_fields(wind, wave)
                print(f"{month}: verified all {int(domain.ADDED.sum())} added-cell thresholds", flush=True)
            finally:
                wind._mmap.close()
                wave._mmap.close()
                del wind, wave
                for path in map_paths:
                    path.unlink(missing_ok=True)
        repair_cell_mask = np.isfinite(repair).any(axis=0)
        repair_shape = (len(c.YEARS), c.TIMES[OLD_MONTH[1]], *repair_cell_mask.shape)
        repair_wind = np.empty(repair_shape, dtype="float32")
        repair_wave = np.empty_like(repair_wind)
        for i, year in enumerate(c.YEARS):
            cube = c.expected_sample_path(domain.OUTPUT, year, OLD_MONTH[1])
            with h5py.File(cube, "r") as source:
                zone = np.s_[:, REPAIR_ROWS, REPAIR_COLUMNS]
                repair_wind[i] = source["u10_speed"][zone]
                repair_wave[i] = source["hs"][zone]
        repair_fields, repair_errors = verified_fields(repair_wind, repair_wave)
        del repair_wind, repair_wave
        final = baseline_dataset(inherited_threshold_path, thresholds, repair_fields, repair_cell_mask)
        threshold_path = domain.BASELINE / "thresholds.nc"
        save_baseline(final, threshold_path)
        c.require(ref(inherited_manifest_path) == inherited_manifest_ref
                  and ref(inherited_threshold_path) == inherited_threshold_ref and ref(G3_SOURCE) == g3_manifest
                  and ref(REPAIR_DIR / "source.nc") == repair_refs["sample"]
                  and ref(REPAIR_DIR / "receipt.json") == repair_refs["receipt"],
                  "Source provenance changed during the build")
        manifest_path = domain.BASELINE / "manifest.json"
        existing = read(manifest_path) if manifest_path.is_file() else None
        validation = {
            "status": "passed",
            "verified_at_utc": existing["validation"]["verified_at_utc"] if existing else utc_now(),
            "baseline_id": domain.BASELINE_ID,
            "verified_monthly_cubes": len(monthly),
            "raw_g3_netcdf_sha256_reverified_count": len(sources),
            "inherited_monthly_hashes_reverified": True,
            "inherited_values_bitwise_retained_outside_repair": True,
            "independent_rank_and_count_checks": True,
            "checked_new_grid_cells_per_month": int(domain.ADDED.sum()),
            "new_grid_cells_with_wave_threshold": {
                str(month): int(np.isfinite(thresholds[month]["hs_threshold_m"]).sum()) for month in c.MONTHS
            },
            "max_quantile_differences": {str(month): vals for month, vals in errors.items()},
            "old_wave_repair": {
                "month": "2017-10", "restored_samples": int(np.isfinite(repair).sum()),
                "updated_october_cells": int(repair_cell_mask.sum()), "max_quantile_differences": repair_errors,
                "threshold_fields": list(REPAIR_FIELDS), "source": repair_refs,
            },
            "thresholds": ref(threshold_path),
            "monthly_cubes_total_bytes": sum((ROOT / row["cube"]["path"]).stat().st_size for row in monthly.values()),
            **domain.describe(),
        }
        manifest = {
            "status": "published", "baseline_id": domain.BASELINE_ID,
            "covered_months": list(c.MONTHS), "thresholds_sha256": validation["thresholds"]["sha256"],
            "grid_shape": [len(domain.LAT), len(domain.LON)], "old_baseline": inherited_threshold_ref,
            "old_baseline_manifest": inherited_manifest_ref,
            "edh_manifests": {**inherited_manifest["edh_manifests"], "G3": g3_manifest},
            "monthly": monthly, "validation": validation,
        }
        if existing is None:
            write_json(manifest_path, manifest)
        else:
            c.require(existing == manifest, "Existing candidate manifest has different provenance")
        write_json(domain.AUDIT / "climatology_validation.json", validation)
        write_json(domain.AUDIT / "build_status.json", {"status": "complete", "completed_cubes": len(monthly),
                   "baseline_id": domain.BASELINE_ID})
        print(f"Global baseline verified: {manifest_path}", flush=True)


if __name__ == "__main__":
    try:
        build()
    except Exception as exc:
        write_json(domain.AUDIT / "build_status.json", {"status": "failed", "time_utc": utc_now(), "error": str(exc)})
        raise
