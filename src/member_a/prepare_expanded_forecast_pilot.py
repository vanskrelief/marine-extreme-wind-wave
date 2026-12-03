r"""Prepare checked expanded-domain physical forecast samples from local GRIB.

PowerShell, project root:
  .\.venv-wind\Scripts\python.exe -X utf8 -m src.member_a.prepare_expanded_forecast_pilot

This offline preparation does not change the production archive or activate events.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import eccodes as ec
import numpy as np
import xarray as xr

from .trial_download_climatology import ROOT, sha256


CONTRACT = ROOT / "config/member_a_expanded_forecast_pilot_v1.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def project_path(name: str) -> Path:
    path = (ROOT / name).resolve()
    require(path.is_relative_to(ROOT.resolve()), f"Path escapes the project: {name}")
    return path


def track(path: Path, observed: dict, expected=None):
    digest = sha256(path)
    require(expected is None or digest == expected, f"Source hash mismatch: {path}")
    require(path not in observed or observed[path] == digest, f"Source changed while reading: {path}")
    observed[path] = digest
    return digest


def match_axis(axis, target, label):
    """Map each coordinate independently, including the source longitude seam."""
    indices = []
    for coordinate in target:
        matches = np.flatnonzero(np.isclose(axis, coordinate, atol=1e-8, rtol=0))
        require(len(matches) == 1, f"Missing or duplicate source {label}: {coordinate}")
        indices.append(int(matches[0]))
    return np.asarray(indices)


def decode(path, cycle, step, param, latitude, longitude):
    with path.open("rb") as stream:
        message = ec.codes_grib_new_from_file(stream)
        require(message is not None, f"Empty GRIB: {path}")
        try:
            init = datetime.strptime(cycle, "%Y%m%d%H")
            valid = init + timedelta(hours=step)
            expected = {
                "edition": 2, "shortName": param, "dataType": "fc",
                "typeOfLevel": "surface" if param == "swh" else "heightAboveGround",
                "level": 0 if param == "swh" else 10,
                "dataDate": int(cycle[:8]), "dataTime": int(cycle[8:]) * 100,
                "endStep": step, "stepUnits": 1, "stepType": "instant", "gridType": "regular_ll",
                "validityDate": int(valid.strftime("%Y%m%d")),
                "validityTime": int(valid.strftime("%H%M")),
                "units": "m" if param == "swh" else "m s**-1",
                "Ni": 1440, "Nj": 721,
                "iDirectionIncrementInDegrees": .25, "jDirectionIncrementInDegrees": .25,
            }
            for key, value in expected.items():
                require(ec.codes_get(message, key) == value, f"GRIB {key} mismatch: {path}")
            shape = (721, 1440)
            lats = ec.codes_get_array(message, "latitudes").reshape(shape)
            lons = ec.codes_get_array(message, "longitudes").reshape(shape)
            # Check the full coordinate mesh; source scan order need not equal target order.
            np.testing.assert_array_equal(lats, np.broadcast_to(lats[:, :1], shape))
            np.testing.assert_array_equal(lons, np.broadcast_to(lons[:1, :], shape))
            np.testing.assert_array_equal(np.sort(lats[:, 0]), np.arange(-90., 90.01, .25))
            np.testing.assert_array_equal(np.sort(lons[0] % 360), np.arange(0., 360., .25))
            yi = match_axis(lats[:, 0], latitude, "latitude")
            xi = match_axis(lons[0] % 360, longitude % 360, "longitude")
            values = ec.codes_get_values(message).reshape(shape)
            if ec.codes_get(message, "bitmapPresent"):
                bitmap = ec.codes_get_array(message, "bitmap").reshape(shape)
                values = np.where(bitmap == 1, values, np.nan)
            selected = values[np.ix_(yi, xi)].copy()
            require(not np.isinf(selected).any() and np.isfinite(selected).any(),
                    f"Invalid or empty physical field: {path}")
            if param == "swh":
                require(not np.any(selected[np.isfinite(selected)] < 0), f"Negative wave height: {path}")
            header = {**expected, "longitude_first": float(lons[0, 0]),
                      "longitude_last": float(lons[0, -1]),
                      "target_east_endpoint_source_column": int(xi[-1])}
        finally:
            ec.codes_release(message)
        extra = ec.codes_grib_new_from_file(stream)
        if extra is not None:
            ec.codes_release(extra)
            raise ValueError(f"Unexpected additional GRIB message: {path}")
    return selected, header


def inventory(cycle, contract, observed):
    folder = project_path(contract["source"]["archive_root"]) / cycle
    manifest_path = folder / "manifest.json"
    digest = track(manifest_path, observed)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    leads = contract["lead_hours"]
    parameters = contract["source"]["parameters"]
    expected = {(param, step) for param in parameters for step in leads}
    records = manifest.get("files", [])
    require(manifest.get("status") == "complete" and manifest.get("cycle") == cycle,
            f"Incomplete or mismatched source manifest: {cycle}")
    require(manifest.get("required_lead_hours") == leads
            and manifest.get("required_fields") == list(parameters), f"Source contract differs: {cycle}")
    require(len(records) == len(expected) and {(r["param"], r["step"]) for r in records} == expected,
            f"Incomplete or repeated field inventory: {cycle}")
    require(manifest["init_time"] == datetime.strptime(cycle, "%Y%m%d%H").isoformat() + "Z",
            f"Source initial time mismatch: {cycle}")
    legacy_cube = folder / "forecast_cube.nc"
    track(legacy_cube, observed, manifest["nc_sha256"])
    indexes, sources = {}, []
    for entry in sorted(records, key=lambda r: (r["step"], r["param"])):
        param, step = entry["param"], entry["step"]
        raw = folder / "raw" / f"{step:03d}h-{param}.grib2"
        require(entry["path"] == relative(raw), f"Source raw path mismatch: {raw}")
        raw_hash = track(raw, observed, entry["sha256"])
        meta_path = raw.with_suffix(".json")
        meta_hash = track(meta_path, observed)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        require(meta.get("sha256") == raw_hash and meta.get("bytes") == raw.stat().st_size,
                f"Source metadata differs: {raw}")
        index = folder / "raw" / f"{step:03d}h-{parameters[param]}.index"
        index_hash = track(index, observed, meta["index_sha256"])
        if index not in indexes:
            indexes[index] = [json.loads(line) for line in index.read_text(encoding="utf-8").splitlines()
                              if line.strip()]
        matches = [row for row in indexes[index]
                   if row.get("param") == param and row.get("levtype") == "sfc" and row.get("type") == "fc"]
        require(len(matches) == 1 and matches[0] == meta["request"], f"Index/request mismatch: {raw}")
        request = matches[0]
        require(int(request["step"]) == step and request["date"] == cycle[:8]
                and int(request["time"]) == int(cycle[8:]) * 100
                and int(request["_length"]) == raw.stat().st_size, f"Index field identity mismatch: {raw}")
        sources.append({"param": param, "step": step, "path": relative(raw), "sha256": raw_hash,
                        "bytes": raw.stat().st_size, "metadata_path": relative(meta_path),
                        "metadata_sha256": meta_hash, "index_path": relative(index),
                        "index_sha256": index_hash, "acquired_utc": meta.get("acquired_utc")})
    return {"cycle": cycle, "manifest_path": relative(manifest_path), "manifest_sha256": digest,
            "legacy_cube_path": relative(legacy_cube), "legacy_cube_sha256": manifest["nc_sha256"],
            "fields": sources}


def prepare():
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    observed = {}
    track(CONTRACT, observed)
    track(Path(__file__), observed)
    north, west, south, east = contract["area_north_west_south_east"]
    require((north, west, south, east) == (60., 100., 0., 180.), "Unexpected pilot domain")
    require(contract["lead_hours"] == list(range(0, 73, 3)), "Unexpected forecast lead hours")
    require(contract["sample_interval_hours"] == 3 and contract["timezone"] == "UTC",
            "Unexpected time sampling convention")
    for key, value in {"spacing_degrees": .5, "latitude_count": 121, "longitude_count": 161,
                       "latitude_order": "descending", "longitude_order": "ascending",
                       "longitude_convention": "degrees_east_0_to_360",
                       "east_endpoint_included_once": True}.items():
        require(contract["grid"][key] == value, f"Unexpected grid declaration: {key}")
    require(contract["source"]["parameters"] == {"10u": "oper", "10v": "oper", "swh": "wave"}
            and contract["source"]["raw_grid_shape"] == [721, 1440]
            and contract["source"]["resolution"] == "0p25"
            and contract["source"]["forecast_type"] == "fc"
            and contract["source"]["model"] == "ifs", "Unexpected source declaration")
    require(contract["output_variables"] == ["u10", "v10", "u10_speed", "hs", "wind_valid", "wave_valid", "joint_valid"],
            "Unexpected output fields")
    latitude, longitude = np.arange(north, south - .01, -.5), np.arange(west, east + .01, .5)
    require((len(latitude), len(longitude)) == (121, 161), "Unexpected target grid")
    cycles = contract["sample_cycles"]
    require(len(cycles) == 4 and len(set(cycles)) == 4, "Four unique source cycles are required")
    stamps = [datetime.strptime(cycle, "%Y%m%d%H") for cycle in cycles]
    require(all(b - a == timedelta(hours=6) for a, b in zip(stamps, stamps[1:])), "Cycles must be consecutive")
    final = project_path(contract["output_root"])
    stage = final.with_name(final.name + ".building")
    require(not final.exists() and not stage.exists(), f"Sample output or unfinished stage exists: {final}")
    inventories = [inventory(cycle, contract, observed) for cycle in cycles]
    stage.mkdir(parents=True)
    cycle_results = []
    for source in inventories:
        cycle = source["cycle"]
        arrays = {param: [] for param in contract["source"]["parameters"]}
        first_headers = {}
        for entry in source["fields"]:
            values, header = decode(project_path(entry["path"]), cycle, entry["step"],
                                    entry["param"], latitude, longitude)
            arrays[entry["param"]].append(values)
            first_headers.setdefault(entry["param"], header)
        init = np.datetime64(datetime.strptime(cycle, "%Y%m%d%H"), "ns")
        leads = np.asarray(contract["lead_hours"], dtype="int32")
        dims = ("lead_hours", "latitude", "longitude")
        cube = xr.Dataset(coords={"lead_hours": leads, "latitude": latitude, "longitude": longitude,
                                  "init_time": init,
                                  "valid_time": ("lead_hours", init + leads.astype("timedelta64[h]"))})
        for param, name, unit in (("10u", "u10", "m/s"), ("10v", "v10", "m/s"), ("swh", "hs", "m")):
            cube[name] = (dims, np.stack(arrays[param]), {"units": unit})
        cube["u10_speed"] = np.hypot(cube.u10, cube.v10)
        cube.u10_speed.attrs["units"] = "m/s"
        cube["wind_valid"] = (np.isfinite(cube.u10) & np.isfinite(cube.v10)).astype("uint8")
        cube["wave_valid"] = np.isfinite(cube.hs).astype("uint8")
        cube["joint_valid"] = (cube.wind_valid & cube.wave_valid).astype("uint8")
        cube.joint_valid.attrs["meaning"] = "paired physical validity; not an independently validated ocean mask"
        cube.attrs.update(
            source="ECMWF Open Data IFS fc oper+wave", cycle_id=cycle, domain_id=contract["domain_id"],
            contract_version=contract["contract_version"], contract_sha256=observed[CONTRACT],
            source_manifest_path=source["manifest_path"], source_manifest_sha256=source["manifest_sha256"],
            timezone="UTC", spatial_method="exact coordinate selection; no interpolation",
            sample_interval_hours=3, lead_horizon_hours=72, grid_spacing_degrees=.5,
            longitude_convention="degrees_east_0_to_360",
            missing_policy="retain bitmap missing values as NaN; no filling",
            scope="expanded-domain physical forecast sample only",
            expanded_domain_climatology_status="not_prepared", extreme_events_identified=0,
            independently_validated_ocean_mask=0, production_activated=0)
        # The original regional archive is an additional independent overlap reference.
        with xr.open_dataset(project_path(source["legacy_cube_path"]), engine="h5netcdf") as old:
            overlap = cube.sel(latitude=old.latitude, longitude=old.longitude)
            for name in contract["output_variables"]:
                np.testing.assert_array_equal(overlap[name].values, old[name].values, err_msg=f"{cycle}: {name} overlap")
            np.testing.assert_array_equal(cube.valid_time.values, old.valid_time.values)
        target = stage / "cycles" / cycle / "forecast_cube.nc"
        target.parent.mkdir(parents=True)
        cube.to_netcdf(target, engine="h5netcdf")
        with xr.open_dataset(target, engine="h5netcdf") as reread:
            xr.testing.assert_identical(cube, reread.load())
        count = cube.joint_valid.sum(("latitude", "longitude")).values
        utc_months = cube.valid_time.dt.month.values
        cycle_results.append({**source, "cube_path": relative(final / target.relative_to(stage)),
                              "cube_sha256": sha256(target), "cube_bytes": target.stat().st_size,
                              "shape": [25, 121, 161], "source_headers_first_lead": first_headers,
                              "valid_time_start_utc": str(cube.valid_time.values[0].astype("datetime64[s]")) + "Z",
                              "valid_time_end_utc": str(cube.valid_time.values[-1].astype("datetime64[s]")) + "Z",
                              "valid_time_months": sorted(set(int(m) for m in utc_months)),
                              "november_times": int((utc_months == 11).sum()),
                              "joint_valid_cells_min": int(count.min()), "joint_valid_cells_max": int(count.max()),
                              "old_region_values_and_masks_equal": True})
        print(f"{cycle}: 75 fields checked; cube 25 x 121 x 161 written and reread", flush=True)
    for path, digest in observed.items():
        require(sha256(path) == digest, f"Input changed during preparation: {path}")
    manifest = {
        "status": "complete", "prepared_at_utc": datetime.now(timezone.utc).isoformat(),
        "contract_path": relative(CONTRACT), "contract_sha256": observed[CONTRACT],
        "processing_script_path": relative(Path(__file__)), "processing_script_sha256": observed[Path(__file__)],
        "domain_id": contract["domain_id"], "area_north_west_south_east": [north, west, south, east],
        "grid": contract["grid"], "lead_hours": contract["lead_hours"], "timezone": "UTC",
        "cycle_count": len(cycle_results), "source_field_count": sum(len(c["fields"]) for c in cycle_results),
        "network_requests": 0, "downloaded_bytes": 0, "scope": contract["scope"],
        "source_rehash_after_processing": "passed", "cycles": cycle_results,
    }
    (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    stage.rename(final)
    print(f"Prepared {len(cycle_results)} physical sample cycles: {relative(final)}", flush=True)
    return final


if __name__ == "__main__":
    prepare()
