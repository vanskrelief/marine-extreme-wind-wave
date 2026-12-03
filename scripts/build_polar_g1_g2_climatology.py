"""Build and verify an immutable G1/G2 polar candidate beside the active baseline."""

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
import time
from uuid import uuid4

import h5netcdf
import numpy as np
import pandas as pd
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.polar_g1_g2_domain import (
    ADDED, AUDIT, BASELINE, BASELINE_ID, CAP_ROWS, COVERED, DOMAIN, GROUP_COLUMNS,
    LAT, LON, OLD_DOMAIN, OLD_OUTPUT, OLD_ROWS, OUTPUT, POLAR_COLUMNS, describe,
)
from src.member_a import build_expanded_climatology as c
from src.member_a.download_expanded_climatology import run_lock
from src.member_b.vis_publish import digest, read

KINDS = {"wind": {"u10": (165, "m s**-1"), "v10": (166, "m s**-1")},
         "wave": {"swh": (140229, "m")}}
STORES = {"wind": "era5-single-levels-atmosphere-v0.zarr",
          "wave": "era5-single-levels-ocean-waves-v0.zarr"}
SOURCE_ROOT = "https://data.earthdatahub.destine.eu/era5"
GEOMETRY = "global longitude 60S to 60N; G1/G2 polar sectors only"
FIELDS = (*c.PHYSICAL_FIELDS, *c.MASK_FIELDS)
GIB = 1024 ** 3


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = path.with_name(f".{path.name}.{uuid4().hex}.part")
    stage.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    for attempt in range(5):
        try:
            stage.replace(path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.2 * (attempt + 1))


def ref(path, expected=None):
    path = path.resolve()
    c.require(path.is_relative_to(ROOT), f"File outside workspace: {path}")
    result = {"path": path.relative_to(ROOT).as_posix(), "sha256": digest(path)}
    if expected is not None:
        c.require(result["sha256"] == expected, f"SHA-256 mismatch: {result['path']}")
    return result


def check_free(extra=0):
    c.require(shutil.disk_usage(OUTPUT).free >= 18 * GIB + extra,
              "Insufficient disk space while preserving the 18 GiB reserve")


def load_raw_inventory():
    sources, manifests = {}, {}
    expected = {(y, m, cap, kind) for y in c.YEARS for m in c.MONTHS
                for cap in CAP_ROWS for kind in KINDS}
    for group, columns in GROUP_COLUMNS.items():
        package = ROOT / "data" / f"ERA5_EDH_POLAR_2001-2020_ON_{group}"
        manifest_path = package / "manifest.json"
        manif = read(manifest_path)
        manifests[group] = ref(manifest_path)
        rows = manif["files"]
        entries = {(r["year"], r["month"], r["cap"], r["kind"]): r for r in rows}
        bounds = [int(LON[columns.start]), int(LON[columns.stop])]
        c.require(manif["schema"] == "era5-edh-polar-handoff-v1" and manif["group"] == group
                  and manif["longitude_east_half_open"] == bounds
                  and manif["latitude_bounds_north_south"] == {"N": [90, 60], "S": [-60, -90]}
                  and manif["utc_sampling_hours"] == list(range(0, 24, 3))
                  and len(rows) == manif["expected_files"] == manif["verified_files"] == len(expected)
                  and entries.keys() == expected, f"{group}: incomplete or invalid inventory")
        for (year, month, cap, kind), row in entries.items():
            relative = f"files/era5_polar_{group}_{cap}_{year}{month:02d}_{kind}.nc"
            path = package / relative
            c.require(row["group"] == group and row["path"] == relative
                      and row["source_url"] == f"{SOURCE_ROOT}/{STORES[kind]}"
                      and row["verification"] == "passed"
                      and path.is_file() and not path.is_symlink() and path.stat().st_size == row["bytes"],
                      f"{group}: invalid input {relative}")
            sources[year, month, cap, group, kind] = (path, row["sha256"])
    return sources, manifests


def polar_fields(year, month, inventory):
    shape = (c.TIMES[month], 120, 480)
    fields = {name: np.empty(shape, dtype="float32") for name in ("u10", "v10", "hs")}
    dates = pd.date_range(f"{year}-{month:02d}-01", periods=shape[0], freq="3h")
    source_refs = {}
    for index, (cap, rows) in enumerate(CAP_ROWS.items()):
        piece = slice(index * 60, (index + 1) * 60)
        for group, columns in GROUP_COLUMNS.items():
            tile = source_refs[f"{group}_{cap}"] = {}
            for kind, variables in KINDS.items():
                path, sha = inventory[year, month, cap, group, kind]
                tile[kind] = ref(path, sha)
                step, stride = (0.25, 2) if kind == "wind" else (0.5, 1)
                y_north = 90 if cap == "N" else -60
                lat = np.arange(y_north, y_north - 30 - step / 2, -step)
                west = LON[columns.start]
                lon = np.arange(west, west + 120, step)
                lat_slice = slice(None, -1, stride) if cap == "N" else slice(stride, None, stride)
                np.testing.assert_array_equal(lat[lat_slice], LAT[rows])
                np.testing.assert_array_equal(lon[::stride], LON[columns])
                with xr.open_dataset(path, engine="h5netcdf", cache=False) as raw:
                    c.check_coordinates(raw, lat, lon, str(path))
                    c.require(pd.DatetimeIndex(raw.valid_time.values).equals(dates)
                              and raw.valid_time.dims == ("valid_time",), f"{path}: UTC axis differs")
                    c.require(set(raw.data_vars) == set(variables), f"{path}: variable list differs")
                    c.require(raw.attrs.get("source_url") == f"{SOURCE_ROOT}/{STORES[kind]}",
                              f"{path}: source URL differs")
                    for name, (parameter, units) in variables.items():
                        var = raw[name]
                        c.require(var.dims == c.SAMPLE_DIMS and var.dtype == np.dtype("float32")
                                  and var.attrs["GRIB_paramId"] == parameter and var.attrs["units"] == units,
                                  f"{path}: metadata differs for {name}")
                        values = var.values
                        if name == "swh":
                            c.require(np.isfinite(values).any() and not np.isinf(values).any()
                                      and not (values < 0).any(), f"{path}: invalid wave values")
                        else:
                            c.require(np.isfinite(values).all(), f"{path}: non-finite wind")
                        target = "hs" if name == "swh" else name
                        fields[target][:, piece, columns] = values[:, lat_slice, ::stride]
    fields["u10_speed"] = np.hypot(fields["u10"], fields["v10"])
    fields["wind_valid"] = (np.isfinite(fields["u10"]) & np.isfinite(fields["v10"])).astype("uint8")
    fields["wave_valid"] = np.isfinite(fields["hs"]).astype("uint8")
    fields["joint_valid"] = fields["wind_valid"] & fields["wave_valid"]
    return fields, source_refs


def month_attrs(old):
    return dict(old.attrs) | {
        "domain_id": DOMAIN, "coverage_geometry": GEOMETRY, "shared_60_degree_rows_owner": OLD_DOMAIN,
        "polar_source_groups": "G1,G2", "periodic_longitude": 1,
    }


def write_month(stage, template, polar, count):
    with h5netcdf.File(template, "r") as old, h5netcdf.File(stage, "w") as target:
        target.dimensions = dict(zip(c.SAMPLE_DIMS, (count, len(LAT), len(LON))))
        target.attrs.update(month_attrs(old))
        for name, values in (("valid_time", old.variables["valid_time"][:]), ("latitude", LAT), ("longitude", LON)):
            source = old.variables[name]
            axis = target.create_variable(name, (name,), dtype=source.dtype, fillvalue=source.attrs.get("_FillValue"))
            axis.attrs.update({k: v for k, v in source.attrs.items() if k != "_FillValue"})
            axis[:] = values
        coverage = target.create_variable("domain_covered", ("latitude", "longitude"), dtype="uint8",
                                          compression="gzip", compression_opts=2)
        coverage[:] = COVERED
        for name in FIELDS:
            source = old.variables[name]
            fill = source.attrs.get("_FillValue")
            field = target.create_variable(name, c.SAMPLE_DIMS, dtype=source.dtype, fillvalue=fill,
                                           chunks=(16, 30, 120), compression="gzip", compression_opts=2,
                                           shuffle=name in c.PHYSICAL_FIELDS)
            field.attrs.update({k: v for k, v in source.attrs.items() if k != "_FillValue"})
            for slab in c.latitude_tiles(count, 16):
                data = np.full((slab.stop - slab.start, len(LAT), len(LON)),
                               np.nan if name in c.PHYSICAL_FIELDS else 0, dtype=source.dtype)
                data[:, OLD_ROWS, :] = source[slab]
                for index, rows in enumerate(CAP_ROWS.values()):
                    piece = slice(index * 60, (index + 1) * 60)
                    data[:, rows, POLAR_COLUMNS] = polar[name][slab, piece, :]
                field[slab] = data


def verify_month(path, template, polar, year, month):
    with xr.open_dataset(path, engine="h5netcdf", cache=False) as new:
        c.check_sample_schema(new, year, month, LAT, LON)
    with h5netcdf.File(path, "r") as new, h5netcdf.File(template, "r") as old:
        c.require(dict(new.attrs) == month_attrs(old), f"{path}: monthly metadata differs")
        np.testing.assert_array_equal(new["domain_covered"][:], COVERED)
        c.require(old["domain_covered"].dimensions == ("latitude", "longitude")
                  and old["domain_covered"][:].all(), f"{template}: old belt coverage differs")
        np.testing.assert_array_equal(old["latitude"][:], LAT[OLD_ROWS])
        np.testing.assert_array_equal(old["longitude"][:], LON)
        np.testing.assert_array_equal(new["valid_time"][:], old["valid_time"][:])
        for name in FIELDS:
            field, previous = new[name], old[name]
            c.require(field.dtype == previous.dtype, f"{path}: dtype changed for {name}")
            for slab in c.latitude_tiles(c.TIMES[month], 16):
                data = field[slab]
                old_values = previous[slab]
                new_old = data[:, OLD_ROWS, :]
                if name in c.PHYSICAL_FIELDS:
                    # Stronger than equal_nan: every retained float32 bit pattern matches.
                    np.testing.assert_array_equal(new_old.view("uint32"), old_values.view("uint32"))
                    c.require(np.isnan(data[:, ~COVERED]).all(), f"{path}: uncovered {name} finite")
                else:
                    np.testing.assert_array_equal(new_old, old_values)
                    c.require(not data[:, ~COVERED].any(), f"{path}: uncovered {name} nonzero")
                for index, rows in enumerate(CAP_ROWS.values()):
                    piece = slice(index * 60, (index + 1) * 60)
                    np.testing.assert_array_equal(data[:, rows, POLAR_COLUMNS], polar[name][slab, piece, :])


def merge_month(path, template, polar, year, month):
    if path.exists():
        verify_month(path, template, polar, year, month)
        return
    check_free(GIB)
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = path.with_name(f".{path.name}.{uuid4().hex}.part")
    write_month(stage, template, polar, c.TIMES[month])
    verify_month(stage, template, polar, year, month)
    stage.replace(path)


def calculate_fields(wind, wave, month):
    fields = {name: np.empty(wind.shape[-2:], dtype=dtype) for name, dtype in c.FIELD_DTYPES.items()}
    maxima = {name: 0.0 for name in c.QUANTILE_FIELDS}
    for block in c.latitude_tiles(wind.shape[2], 4):
        wind_tile, wave_tile = wind[:, :, block, :], wave[:, :, block, :]
        actual = c.tile_fields(wind_tile, wave_tile)
        independently_calculated = c.independent_tile_fields(wind_tile, wave_tile)
        for name, values in actual.items():
            if name in c.QUANTILE_FIELDS:
                difference = c.compare_quantile(values, independently_calculated[name], name)
                maxima[name] = max(maxima[name], difference)
            else:
                c.compare_other_field(values, independently_calculated[name], name, name)
            fields[name][block] = values
        if block.stop % 20 == 0:
            print(f"month {month}: independent rank/count checks through {block.stop}/120 polar rows", flush=True)
    return fields, maxima


def baseline_dataset(source, polar_thresholds):
    with xr.open_dataset(source, engine="h5netcdf") as ds:
        old = ds.load()
    c.check_coordinates(old, LAT[OLD_ROWS], LON, "old threshold file")
    np.testing.assert_array_equal(old.month, c.MONTHS)
    c.require(old.domain_covered.values.all(), "old threshold coverage must be complete")
    c.require(set(old.data_vars) == {*c.FIELD_DTYPES, "domain_covered"}, "old baseline schema differs")
    coords = {"month": old.month, "latitude": LAT, "longitude": LON}
    attrs = dict(old.attrs) | {
        "domain_id": DOMAIN, "baseline_id": BASELINE_ID, "coverage_geometry": GEOMETRY,
        "shared_60_degree_rows_owner": OLD_DOMAIN, "polar_source_groups": "G1,G2",
    }
    final = xr.Dataset(coords=coords, attrs=attrs)
    for name in c.FIELD_DTYPES:
        field = old[name]
        c.require(field.dims == c.BASELINE_DIMS and field.dtype == np.dtype(c.FIELD_DTYPES[name]),
                  f"old threshold dtype/dims differ for {name}")
        fill = 1.0 if name in c.MISSING_FIELDS else np.nan if name in c.QUANTILE_FIELDS else 0
        values = np.full((len(c.MONTHS), len(LAT), len(LON)), fill, dtype=field.dtype)
        values[:, OLD_ROWS, :] = field.values
        for month_index, month in enumerate(c.MONTHS):
            for cap_index, rows in enumerate(CAP_ROWS.values()):
                piece = slice(cap_index * 60, (cap_index + 1) * 60)
                values[month_index, rows, POLAR_COLUMNS] = polar_thresholds[month][name][piece]
        np.testing.assert_array_equal(values[:, OLD_ROWS, :], field.values)
        if name in c.QUANTILE_FIELDS:
            c.require(np.isnan(values[:, ~COVERED]).all(), f"uncovered finite threshold {name}")
        else:
            np.testing.assert_array_equal(values[:, ~COVERED], fill)
        final[name] = (field.dims, values, field.attrs.copy())
    final["domain_covered"] = (("latitude", "longitude"), COVERED.astype("uint8"))
    return final


def save_baseline(final, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path if path.exists() else path.with_name(f".{path.name}.{uuid4().hex}.part")
    if staged != path:
        encoding = {name: {"zlib": True, "complevel": 2} for name in final.data_vars}
        final.to_netcdf(staged, engine="h5netcdf", encoding=encoding)
    with xr.open_dataset(staged, engine="h5netcdf") as ds:
        xr.testing.assert_identical(ds.load(), final)
    if staged != path:
        staged.replace(path)


def build():
    with run_lock(OUTPUT):
        check_free(2 * GIB)
        write_json(AUDIT / "build_status.json", {"status": "running", "stage": "inventory", "completed_cubes": 0})
        inventory, input_manifests = load_raw_inventory()
        old_manifest_path = OLD_OUTPUT / "baseline/manifest.json"
        old_manifest = read(old_manifest_path)
        old_threshold = OLD_OUTPUT / "baseline/thresholds.nc"
        old_baseline = ref(old_threshold, old_manifest["thresholds_sha256"])
        old_manifest_ref = ref(old_manifest_path)
        monthly, thresholds, errors = {}, {}, {}
        for month in c.MONTHS:
            shape = (len(c.YEARS), c.TIMES[month], 120, 480)
            map_paths = [OUTPUT / f".{name}-m{month}.dat" for name in ("wind", "wave")]
            needed = np.prod(shape, dtype=np.int64).item() * 4 * len(map_paths)
            check_free(needed + GIB)
            wind, wave = [np.memmap(path, mode="w+", shape=shape, dtype="float32") for path in map_paths]
            try:
                for i, year in enumerate(c.YEARS):
                    key = f"{year}-{month:02d}"
                    old_path = c.expected_sample_path(OLD_OUTPUT, year, month)
                    old_ref = ref(old_path, old_manifest["monthly"][key]["cube"]["sha256"])
                    c.require(old_ref == old_manifest["monthly"][key]["cube"], f"old path differs: {key}")
                    polar, source_refs = polar_fields(year, month, inventory)
                    output = c.expected_sample_path(OUTPUT, year, month)
                    merge_month(output, old_path, polar, year, month)
                    monthly[key] = {"cube": ref(output), "sources": {"old_belt": old_ref, **source_refs}}
                    wind[i], wave[i] = polar["u10_speed"], polar["hs"]
                    del polar
                    write_json(AUDIT / "build_status.json", {"status": "running", "stage": "monthly_merge",
                                                            "last_month": key, "completed_cubes": len(monthly)})
                    print(f"{key}: monthly cube and complete old/raw/coverage readback verified ({len(monthly)}/40)", flush=True)
                write_json(AUDIT / "build_status.json", {"status": "running", "stage": "independent_thresholds",
                                                        "month": month, "completed_cubes": len(monthly)})
                thresholds[month], errors[month] = calculate_fields(wind, wave, month)
            finally:
                wind._mmap.close()
                wave._mmap.close()
                del wind, wave
                for path in map_paths:
                    path.unlink(missing_ok=True)
        final = baseline_dataset(old_threshold, thresholds)
        threshold = BASELINE / "thresholds.nc"
        save_baseline(final, threshold)
        # Recheck the baseline manifests and threshold provenance at commit time.
        c.require(ref(old_manifest_path) == old_manifest_ref and ref(old_threshold) == old_baseline,
                  "old baseline provenance changed during candidate build")
        for record in input_manifests.values():
            c.require(ref(ROOT / record["path"]) == record, "polar delivery manifest changed during the build")
        validation = {
            "status": "passed", "verified_at_utc": utc_now(), "baseline_id": BASELINE_ID,
            "old_monthly_physical_fields_bitwise_retained": True, "old_monthly_masks_retained": True,
            "old_thresholds_and_quality_fields_retained": True, "raw_netcdf_sha256_reverified_count": len(inventory),
            "verified_monthly_cubes": len(monthly), "independent_rank_and_count_checks": True,
            "checked_new_grid_cells_per_month": int(ADDED.sum()),
            "max_quantile_differences": {str(month): values for month, values in errors.items()},
            "thresholds": ref(threshold),
            "monthly_cubes_total_bytes": sum((ROOT / row["cube"]["path"]).stat().st_size for row in monthly.values()),
            **describe(),
        }
        manifest_path = BASELINE / "manifest.json"
        existing = read(manifest_path) if manifest_path.exists() else None
        if existing is not None:
            validation["verified_at_utc"] = existing["validation"]["verified_at_utc"]
        manifest = {
            "status": "published", "baseline_id": BASELINE_ID,
            "covered_months": list(c.MONTHS), "thresholds_sha256": validation["thresholds"]["sha256"],
            "grid_shape": [len(LAT), len(LON)], "old_baseline": old_baseline,
            "old_baseline_manifest": old_manifest_ref, "edh_manifests": input_manifests,
            "monthly": monthly, "validation": validation,
        }
        if existing is None:
            write_json(manifest_path, manifest)
        else:
            c.require(existing == manifest, "Existing candidate manifest has different provenance")
        write_json(AUDIT / "climatology_validation.json", validation)
        write_json(AUDIT / "build_status.json", {"status": "complete", "completed_cubes": len(monthly),
                                                "baseline_id": BASELINE_ID})
        print(f"Candidate climatology verified: {BASELINE}", flush=True)


if __name__ == "__main__":
    try:
        build()
    except Exception as exc:
        write_json(AUDIT / "build_failure.json", {"status": "failed", "time_utc": utc_now(), "error": str(exc)})
        raise
