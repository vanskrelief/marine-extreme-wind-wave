"""Independently verify the expanded forecast pilot against local GRIB messages.

Read-only for source archives and pilot products. Never imports the pilot
builder, downloads data, or publishes forecast events.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import eccodes as ec
import numpy as np
import xarray as xr


ROOT = Path(__file__).resolve().parents[1]
CYCLES = ("2026102812", "2026102818", "2026102900", "2026102906")
LEADS = list(range(0, 73, 3))
PARAMETERS = {"10u": "u10", "10v": "v10", "swh": "hs"}
LATITUDE = np.arange(60., -.1, -.5)
LONGITUDE = np.arange(100., 180.1, .5)
OUTPUT = ROOT / "outputs/member_A_expanded_forecast_pilot_20261030"
PILOT = ROOT / "data/processed/forecast/expanded_domain_pilot/n00_n60_e100_e180/v1"
CONTRACT = ROOT / "config/member_a_expanded_forecast_pilot_v1.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def reference(path):
    path = Path(path)
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": sha256(path)}


def check_metadata(gid, cycle, param, step):
    valid = datetime.strptime(cycle, "%Y%m%d%H") + timedelta(hours=step)
    expected = {
        "shortName": param, "dataDate": int(cycle[:8]),
        "dataTime": int(cycle[8:]) * 100, "endStep": step,
        "dataType": "fc", "typeOfLevel": "surface" if param == "swh" else "heightAboveGround",
        "level": 0 if param == "swh" else 10,
        "stepType": "instant", "stepUnits": 1, "gridType": "regular_ll",
        "units": "m" if param == "swh" else "m s**-1",
        "Ni": 1440, "Nj": 721,
        "latitudeOfFirstGridPointInDegrees": 90.,
        "latitudeOfLastGridPointInDegrees": -90.,
        "longitudeOfFirstGridPointInDegrees": 180.,
        "longitudeOfLastGridPointInDegrees": 179.75,
        "iDirectionIncrementInDegrees": .25,
        "jDirectionIncrementInDegrees": .25,
        "validityDate": int(valid.strftime("%Y%m%d")),
        "validityTime": int(valid.strftime("%H%M")),
    }
    for name, value in expected.items():
        require(ec.codes_get(gid, name) == value,
                f"{cycle}/{param}/{step}: wrong GRIB metadata: {name}")


def independently_select(gid):
    """Select by a flat coordinate predicate, then sort into target order.

    This deliberately avoids the builder's row/column indexing algorithm.
    Longitude 180 is retained once, even though it is the first source column
    and follows the source storage seam after the 179.5-degree target column.
    """
    lat = ec.codes_get_array(gid, "latitudes")
    lon = np.mod(ec.codes_get_array(gid, "longitudes"), 360.)
    selected = ((lat >= 0.) & (lat <= 60.) & (lon >= 100.) & (lon <= 180.) &
                (np.mod(lat * 2., 1.) == 0.) & (np.mod(lon * 2., 1.) == 0.))
    require(int(selected.sum()) == len(LATITUDE) * len(LONGITUDE),
            "Source coordinates do not select exactly 121x161 target cells")
    lat, lon = lat[selected], lon[selected]
    order = np.lexsort((lon, -lat))
    shape = (len(LATITUDE), len(LONGITUDE))
    np.testing.assert_array_equal(lat[order].reshape(shape),
                                  np.broadcast_to(LATITUDE[:, None], shape))
    np.testing.assert_array_equal(lon[order].reshape(shape),
                                  np.broadcast_to(LONGITUDE[None, :], shape))
    values = ec.codes_get_values(gid)
    if ec.codes_get(gid, "bitmapPresent"):
        values = np.where(ec.codes_get_array(gid, "bitmap") == 1, values, np.nan)
    values = values[selected][order].reshape(shape)
    require(not np.isinf(values).any(), "Selected source values contain infinity")
    return values


def check_source_and_values(cycle, cube):
    folder = ROOT / "data/forecast/ecmwf_ifs" / cycle
    source_manifest_path = folder / "manifest.json"
    source_manifest = read(source_manifest_path)
    require(source_manifest["status"] == "complete", "Source archive is incomplete")
    require(source_manifest["cycle"] == cycle, "Source manifest has wrong cycle")
    expected = {(p, h) for p in PARAMETERS for h in LEADS}
    records = source_manifest["files"]
    require(len(records) == 75 and {(r["param"], r["step"]) for r in records} == expected,
            "Source fields are missing, duplicated or unexpected")
    require(source_manifest["required_lead_hours"] == LEADS and
            source_manifest["required_fields"] == list(PARAMETERS),
            "Source field contract changed")
    old_path = folder / "forecast_cube.nc"
    require(sha256(old_path) == source_manifest["nc_sha256"], "Original cube hash differs")
    refs = [reference(source_manifest_path), reference(old_path)]
    index_refs = {}
    check_count, seam_count = 0, 0
    for record in records:
        param, step = record["param"], record["step"]
        raw = folder / "raw" / f"{step:03d}h-{param}.grib2"
        meta_path = raw.with_suffix(".json")
        meta = read(meta_path)
        require(record["path"] == raw.relative_to(ROOT).as_posix(), "Unexpected GRIB source path")
        require(sha256(raw) == record["sha256"] == meta["sha256"], "GRIB source hash differs")
        require(raw.stat().st_size == meta["bytes"] == int(meta["request"]["_length"]),
                "GRIB message length differs")
        stream = "wave" if param == "swh" else "oper"
        index = folder / "raw" / f"{step:03d}h-{stream}.index"
        require(sha256(index) == meta["index_sha256"], "Index hash differs")
        rows = [json.loads(s) for s in index.read_text(encoding="utf-8").splitlines() if s.strip()]
        require(sum(row == meta["request"] for row in rows) == 1,
                "Saved request is not a unique source index record")
        request = meta["request"]
        require(request["domain"] == "g" and request["date"] == cycle[:8] and
                int(request["time"]) == int(cycle[8:]) * 100 and
                int(request["step"]) == step and request["param"] == param and
                request["stream"] == stream and request["type"] == "fc" and
                request["levtype"] == "sfc", "Index field metadata differs")
        refs.extend([reference(raw), reference(meta_path)])
        index_refs[index.relative_to(ROOT).as_posix()] = reference(index)
        with raw.open("rb") as stream:
            gid = ec.codes_grib_new_from_file(stream)
            require(gid is not None, "Empty GRIB message")
            try:
                check_metadata(gid, cycle, param, step)
                selected = independently_select(gid)
                if param == "swh":
                    require(not np.any(np.isfinite(selected) & (selected < 0)), "Negative wave height")
                actual = cube[PARAMETERS[param]].sel(lead_hours=step).values
                np.testing.assert_array_equal(actual, selected)
                np.testing.assert_array_equal(actual[:, -1], selected[:, -1])
                check_count += 1
                seam_count += 1
            finally:
                ec.codes_release(gid)
            extra = ec.codes_grib_new_from_file(stream)
            if extra is not None:
                ec.codes_release(extra)
                raise ValueError("Unexpected additional GRIB message")
    refs.extend(index_refs.values())
    with xr.open_dataset(old_path, engine="h5netcdf") as opened:
        old = opened.load()
    overlap = cube.sel(latitude=old.latitude, longitude=old.longitude)
    for field in ("u10", "v10", "hs", "u10_speed", "wind_valid", "wave_valid", "joint_valid"):
        np.testing.assert_array_equal(overlap[field].values, old[field].values)
    for ref in refs:
        require(sha256(ROOT / ref["path"]) == ref["sha256"], "Source changed while being verified")
    return {"source_fields_checked": check_count, "source_indexes_checked": len(index_refs),
            "source_global_shape": [721, 1440], "source_spacing_degrees": .25,
            "source_longitude_first": 180., "source_longitude_last": 179.75,
            "longitude_180_endpoint_fields_checked": seam_count,
            "raw_values_exactly_equal": True, "original_29x29_overlap_exactly_equal": True,
            "source_references": refs}


def check_cube(cube, cycle):
    dims = ("lead_hours", "latitude", "longitude")
    require(dict(cube.sizes) == dict(lead_hours=25, latitude=121, longitude=161),
            "Pilot cube grid or lead dimension differs")
    np.testing.assert_array_equal(cube.lead_hours.values, LEADS)
    np.testing.assert_array_equal(cube.latitude.values, LATITUDE)
    np.testing.assert_array_equal(cube.longitude.values, LONGITUDE)
    init = np.datetime64(datetime.strptime(cycle, "%Y%m%d%H"), "ns")
    require(np.datetime64(cube.init_time.values, "ns") == init, "Pilot init_time differs")
    expected_times = init + np.array(LEADS).astype("timedelta64[h]")
    np.testing.assert_array_equal(cube.valid_time.values, expected_times)
    for name in ("u10", "v10", "u10_speed", "hs", "wind_valid", "wave_valid", "joint_valid"):
        require(name in cube and cube[name].dims == dims, f"Wrong dimensions for {name}")
    for name in ("u10", "v10", "u10_speed"):
        require(cube[name].attrs.get("units") in ("m s**-1", "m/s"), f"Wrong unit for {name}")
    require(cube.hs.attrs.get("units") == "m", "Wrong wave unit")
    require(not np.isinf(cube[["u10", "v10", "hs", "u10_speed"]].to_array().values).any(),
            "Infinite pilot values")
    require(not np.any(np.isfinite(cube.hs.values) & (cube.hs.values < 0)), "Negative pilot wave height")
    np.testing.assert_array_equal(cube.u10_speed.values, np.hypot(cube.u10.values, cube.v10.values))
    wind = np.isfinite(cube.u10.values) & np.isfinite(cube.v10.values)
    wave = np.isfinite(cube.hs.values)
    for name, values in (("wind_valid", wind), ("wave_valid", wave), ("joint_valid", wind & wave)):
        require(cube[name].dtype == np.dtype("uint8"), f"Wrong dtype for {name}")
        np.testing.assert_array_equal(cube[name].values, values.astype("uint8"))
    require(len(np.unique(cube.longitude.values)) == 161 and cube.longitude.values[-1] == 180.,
            "Longitude endpoint is missing or duplicated")
    return {"grid": [121, 161], "leads": 25,
            "valid_time_start_utc": str(expected_times[0].astype("datetime64[s]")) + "Z",
            "valid_time_end_utc": str(expected_times[-1].astype("datetime64[s]")) + "Z",
            "utc_months": sorted(set(int(str(t)[5:7]) for t in expected_times)),
            "november_times": sum(str(t)[5:7] == "11" for t in expected_times),
            "nan_preserved": True, "derived_wind_and_masks_exactly_equal": True,
            "joint_valid_cells_per_time_min": int((wind & wave).sum(axis=(1, 2)).min()),
            "joint_valid_cells_per_time_max": int((wind & wave).sum(axis=(1, 2)).max())}


def main():
    contract = read(CONTRACT)
    require(contract["sample_cycles"] == list(CYCLES), "Pilot cycles changed")
    require(contract["area_north_west_south_east"] == [60., 100., 0., 180.], "Pilot area changed")
    require(contract["lead_hours"] == LEADS and contract["sample_interval_hours"] == 3,
            "Pilot time contract changed")
    require(contract["output_root"] == PILOT.relative_to(ROOT).as_posix(), "Pilot output path changed")
    require(contract["grid"]["longitude_convention"] == "degrees_east_0_to_360" and
            contract["grid"]["east_endpoint_included_once"] is True,
            "Longitude convention differs")
    expected_scope = {"physical_forecast_samples": True,
                      "expanded_domain_climatology_available": False,
                      "extreme_event_identification": False,
                      "independent_ocean_mask_prepared": False,
                      "production_activation": False}
    require(contract["scope"] == expected_scope, "Pilot scope changed")
    manifest_path = PILOT / "manifest.json"
    manifest = read(manifest_path)
    require(manifest["status"] == "complete" and manifest["domain_id"] == contract["domain_id"],
            "Pilot manifest identity differs")
    require(manifest["contract_path"] == CONTRACT.relative_to(ROOT).as_posix() and
            manifest["contract_sha256"] == sha256(CONTRACT), "Pilot contract reference differs")
    require(manifest["processing_script_path"] == "src/member_a/prepare_expanded_forecast_pilot.py",
            "Unexpected pilot builder reference")
    require(sha256(ROOT / manifest["processing_script_path"]) == manifest["processing_script_sha256"],
            "Pilot builder hash differs")
    require(manifest["scope"] == expected_scope and manifest["network_requests"] == 0 and
            manifest["downloaded_bytes"] == 0, "Pilot scope or acquisition record differs")
    require(manifest["cycle_count"] == 4 and manifest["source_field_count"] == 300,
            "Pilot source count differs")
    require([r["cycle"] for r in manifest["cycles"]] == list(CYCLES), "Pilot cycle inventory differs")
    require(manifest["area_north_west_south_east"] == contract["area_north_west_south_east"] and
            manifest["grid"] == contract["grid"] and manifest["lead_hours"] == LEADS and
            manifest["timezone"] == "UTC", "Pilot grid/time metadata differs")
    protected = [reference(CONTRACT), reference(manifest_path),
                 reference(ROOT / manifest["processing_script_path"])]
    results = []
    for entry in manifest["cycles"]:
        cycle = entry["cycle"]
        target = PILOT / "cycles" / cycle / "forecast_cube.nc"
        require(entry["cube_path"] == target.relative_to(ROOT).as_posix() and
                sha256(target) == entry["cube_sha256"] and
                target.stat().st_size == entry["cube_bytes"], "Pilot cube hash/path/bytes differ")
        protected.append(reference(target))
        with xr.open_dataset(target, engine="h5netcdf") as opened:
            cube = opened.load()
        attrs = {"cycle_id": cycle, "domain_id": contract["domain_id"],
                 "contract_version": contract["contract_version"],
                 "contract_sha256": sha256(CONTRACT), "timezone": "UTC",
                 "source_manifest_path": entry["manifest_path"],
                 "source_manifest_sha256": entry["manifest_sha256"],
                 "expanded_domain_climatology_status": "not_prepared",
                 "extreme_events_identified": 0, "independently_validated_ocean_mask": 0,
                 "production_activated": 0}
        for key, value in attrs.items():
            require(cube.attrs.get(key) == value, f"Pilot cube attribute differs: {key}")
        require("wind_threshold_ms" not in cube and "hs_threshold_m" not in cube,
                "Physical-only cube unexpectedly contains P95 thresholds")
        for field in ("u10", "v10", "u10_speed", "hs"):
            require(cube[field].dtype == np.dtype("float64"), f"Pilot precision changed: {field}")
        numerical = check_cube(cube, cycle)
        require(entry["shape"] == [25, 121, 161] and
                entry["valid_time_start_utc"] == numerical["valid_time_start_utc"] and
                entry["valid_time_end_utc"] == numerical["valid_time_end_utc"] and
                entry["valid_time_months"] == numerical["utc_months"] and
                entry["november_times"] == numerical["november_times"],
                "Pilot per-cycle time metadata differs")
        source = check_source_and_values(cycle, cube)
        by_path = {r["path"]: r["sha256"] for r in source["source_references"]}
        source_folder = ROOT / "data/forecast/ecmwf_ifs" / cycle
        require(entry["manifest_path"] == (source_folder / "manifest.json").relative_to(ROOT).as_posix() and
                entry["legacy_cube_path"] == (source_folder / "forecast_cube.nc").relative_to(ROOT).as_posix(),
                "Source archive paths differ")
        require(entry["manifest_sha256"] == by_path[entry["manifest_path"]] and
                entry["legacy_cube_sha256"] == by_path[entry["legacy_cube_path"]],
                "Source archive references differ")
        require(len(entry["fields"]) == 75 and
                {(f["param"], f["step"]) for f in entry["fields"]} ==
                {(p, h) for p in PARAMETERS for h in LEADS}, "Pilot source references are incomplete")
        for field in entry["fields"]:
            raw_expected = source_folder / "raw" / f"{field['step']:03d}h-{field['param']}.grib2"
            source_stream = "wave" if field["param"] == "swh" else "oper"
            index_expected = source_folder / "raw" / f"{field['step']:03d}h-{source_stream}.index"
            require(field["path"] == raw_expected.relative_to(ROOT).as_posix() and
                    field["metadata_path"] == raw_expected.with_suffix(".json").relative_to(ROOT).as_posix() and
                    field["index_path"] == index_expected.relative_to(ROOT).as_posix(),
                    "Pilot source identity/path binding differs")
            for path_key, hash_key in (("path", "sha256"), ("metadata_path", "metadata_sha256"),
                                       ("index_path", "index_sha256")):
                require(field[hash_key] == by_path[field[path_key]], "Pilot source reference hash differs")
            raw = ROOT / field["path"]
            require(raw.stat().st_size == field["bytes"], "Pilot source message size differs")
            meta = read(ROOT / field["metadata_path"])
            require(field["acquired_utc"] == meta.get("acquired_utc"), "Source acquisition record changed")
        results.append({"cycle": cycle, "cube": reference(target), **numerical, **source})
        print(f"{cycle}: 75 source fields, all target values and legacy overlap verified", flush=True)
    require([r["november_times"] for r in results] == [0, 0, 1, 3],
            "Expected October-to-November forecast coverage differs")
    for ref in protected:
        require(sha256(ROOT / ref["path"]) == ref["sha256"], "Pilot product changed during verification")
    context_path = OUTPUT / "preparation_context.json"
    context = read(context_path)
    require(context["selected_cycles"] == list(CYCLES), "Preparation context cycles differ")
    preserved_files = []
    active_pointer_observation = None
    for name, old_hash in context["protected_files"].items():
        current = sha256(ROOT / name)
        observation = {"path": name, "before_sha256": old_hash, "after_sha256": current,
                       "unchanged": current == old_hash}
        if name == "config/forecast_active_source.json":
            active_pointer_observation = observation
        else:
            require(current == old_hash, f"Protected static config/source/baseline changed: {name}")
            preserved_files.append(observation)
    report = {
        "status": "passed", "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        "verifier_path": Path(__file__).relative_to(ROOT).as_posix(),
        "verifier_sha256": sha256(Path(__file__)), "contract": reference(CONTRACT),
        "pilot_manifest": reference(manifest_path), "scope": expected_scope,
        "cycle_count": 4, "source_fields_checked": 300,
        "source_indexes_checked": sum(r["source_indexes_checked"] for r in results),
        "target_shape_per_cycle": [25, 121, 161],
        "physical_values_checked": 4 * 25 * 121 * 161 * 3,
        "source_hash_and_index_chains": "passed for all 300 source messages",
        "coordinate_selection_check": "independent flat coordinate predicate and lexicographic sort; no builder imports",
        "longitude_180_endpoint_check": "all 300 fields retain the single endpoint from source storage first column",
        "source_bitmap_nan_preservation": "passed; no missing-value filling",
        "raw_values_and_legacy_overlap_check": "exact equality including NaN support; zero tolerance",
        "hypot_and_uint8_masks_check": "exact equality for all four cycles",
        "november_valid_times_across_cycles": 4,
        "source_and_product_rehash_after_verification": "passed",
        "preparation_context": reference(context_path),
        "protected_static_files_checked": preserved_files,
        "protected_static_files_unchanged": True,
        "active_pointer_observation": active_pointer_observation,
        "active_pointer_observation_policy": "a concurrent external automatic update may change this live pointer; record separately",
        "network_requests_by_verifier": 0, "production_publication_by_verifier": False,
        "cycle_checks": results,
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    target = OUTPUT / "verification.json"
    if target.exists():
        existing = read(target)
        require(existing.get("pilot_manifest") == report["pilot_manifest"],
                "Existing verification belongs to a different immutable pilot")
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "cycle_checks"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
