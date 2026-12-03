"""Fetch and independently replay IFS land-fraction/bathymetry support layers.

Only local pilot references and eight new HTTP Range requests are used. Existing
forecast archives, monthly thresholds and production configuration are read-only.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import eccodes as ec
import numpy as np
import requests
import xarray as xr


ROOT = Path(__file__).resolve().parents[2]
DOMAIN = "n00_n60_e100_e180"
CYCLES = ("2026102812", "2026102818", "2026102900", "2026102906")
CONTRACT = ROOT / "config/member_a_expanded_ocean_support_v1.json"
RAW = ROOT / "data/raw/ocean_support" / DOMAIN / "ifs"
FINAL = ROOT / "data/processed/ocean_support" / DOMAIN / "ifs/v1"
AUDIT = ROOT / "outputs/member_A_expanded_ocean_support_20261030"
PILOT = ROOT / "data/processed/forecast/expanded_domain_pilot" / DOMAIN / "v1"
LAT = np.arange(60., -.1, -.5)
LON = np.arange(100., 180.1, .5)
PARAMETERS = {"lsm": {"stream": "oper", "param_id": 172, "unit": "(0 - 1)", "url_parameter": "10u"},
              "wmb": {"stream": "wave", "param_id": 140219, "unit": "m", "url_parameter": "swh"}}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def rel(path):
    return Path(path).relative_to(ROOT).as_posix()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = path.with_name(path.name + ".tmp")
    stage.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    stage.replace(path)


def ref(path):
    return {"path": rel(path), "sha256": sha(path)}


def progress(stage, **extra):
    count = sum((RAW / c / f"000h-{p}.grib2").is_file() for c in CYCLES for p in PARAMETERS)
    save(AUDIT / "ifs_download_status.json", {"stage": stage, "updated_at_utc": now(),
         "expected_files": 8, "downloaded_files": count, **extra})


def check_contract():
    contract = read(CONTRACT)
    require(contract["domain_id"] == DOMAIN, "Unexpected support domain")
    require(contract["area_north_west_south_east"] == [60., 100., 0., 180.], "Unexpected support area")
    require(contract["grid"]["spacing_degrees"] == .5, "Unexpected support spacing")
    require(contract["pilot_cycles"] == list(CYCLES), "Unexpected support pilot cycles")
    require(contract["pilot_manifest_path"] == rel(PILOT / "manifest.json"), "Unexpected pilot reference")
    require(contract["ifs"]["parameters"] == {p: s["stream"] for p, s in PARAMETERS.items()} and
            contract["ifs"]["step_hours"] == 0, "Unexpected IFS support parameter contract")
    require(contract["ifs"]["raw_root"] == rel(RAW) and
            contract["ifs"]["processed_root"] == rel(FINAL), "Unexpected IFS support paths")
    pilot_manifest = read(PILOT / "manifest.json")
    require(pilot_manifest["status"] == "complete" and
            [r["cycle"] for r in pilot_manifest["cycles"]] == list(CYCLES), "Unexpected pilot cycles")
    return contract, pilot_manifest


def source_request(cycle, param):
    spec = PARAMETERS[param]
    folder = ROOT / "data/forecast/ecmwf_ifs" / cycle / "raw"
    index = folder / f"000h-{spec['stream']}.index"
    old_meta = folder / f"000h-{spec['url_parameter']}.json"
    meta = read(old_meta)
    require(meta["index_sha256"] == sha(index), "Original source-index hash mismatch")
    rows = [json.loads(line) for line in index.read_text(encoding="utf-8").splitlines() if line.strip()]
    matches = [r for r in rows if r.get("param") == param and r.get("levtype") == "sfc" and r.get("type") == "fc"]
    require(len(matches) == 1, f"No unique {param} source index record")
    row = matches[0]
    require(row["date"] == cycle[:8] and int(row["time"]) == int(cycle[8:]) * 100 and
            int(row["step"]) == 0 and row["stream"] == spec["stream"] and row["domain"] == "g",
            "Original source index identity differs")
    start, length = int(row["_offset"]), int(row["_length"])
    require(start >= 0 and length > 0, "Invalid source byte range")
    return {"cycle": cycle, "param": param, "param_id": spec["param_id"], "step": 0,
            "url": meta["url"], "index_url": meta["index_url"],
            "headers": {"Range": f"bytes={start}-{start + length - 1}"},
            "expected_bytes": length, "index_record": row,
            "source_index": ref(index), "source_url_metadata": ref(old_meta),
            "contract": ref(CONTRACT)}


def decode(path, cycle, param, *, independent=False):
    with Path(path).open("rb") as stream:
        gid = ec.codes_grib_new_from_file(stream)
        require(gid is not None, "Downloaded field is empty or not GRIB")
        try:
            expected = {"shortName": param, "paramId": PARAMETERS[param]["param_id"],
                        "dataType": "fc", "typeOfLevel": "meanSea" if param == "wmb" else "surface", "level": 0,
                        "dataDate": int(cycle[:8]), "dataTime": int(cycle[8:]) * 100,
                        "endStep": 0, "stepType": "instant", "stepUnits": 1,
                        "validityDate": int(cycle[:8]), "validityTime": int(cycle[8:]) * 100,
                        "gridType": "regular_ll", "Ni": 1440, "Nj": 721,
                        "iDirectionIncrementInDegrees": .25, "jDirectionIncrementInDegrees": .25}
            for key, value in expected.items():
                require(ec.codes_get(gid, key) == value, f"{cycle}/{param}: GRIB {key} differs")
            require(ec.codes_get(gid, "units") == PARAMETERS[param]["unit"], "Downloaded GRIB unit differs")
            latitude = ec.codes_get_array(gid, "latitudes")
            longitude = np.mod(ec.codes_get_array(gid, "longitudes"), 360.)
            values = ec.codes_get_values(gid)
            if ec.codes_get(gid, "bitmapPresent"):
                values = np.where(ec.codes_get_array(gid, "bitmap") == 1, values, np.nan)
            if independent:
                # Different extraction route from the builder: flat coordinate predicate and sort.
                pick = ((latitude >= 0.) & (latitude <= 60.) & (longitude >= 100.) & (longitude <= 180.) &
                        (np.mod(latitude * 2., 1.) == 0.) & (np.mod(longitude * 2., 1.) == 0.))
                require(pick.sum() == 121 * 161, "Independent target selection is incomplete")
                yy, xx = latitude[pick], longitude[pick]
                order = np.lexsort((xx, -yy))
                np.testing.assert_array_equal(yy[order].reshape(121, 161), np.broadcast_to(LAT[:, None], (121, 161)))
                np.testing.assert_array_equal(xx[order].reshape(121, 161), np.broadcast_to(LON[None, :], (121, 161)))
                selected = values[pick][order].reshape(121, 161)
            else:
                yy, xx = latitude.reshape(721, 1440), longitude.reshape(721, 1440)
                yi = [np.flatnonzero(yy[:, 0] == value) for value in LAT]
                xi = [np.flatnonzero(xx[0] == value) for value in LON]
                require(all(len(a) == 1 for a in [*yi, *xi]), "Target coordinate is missing or duplicated")
                yi, xi = np.array(yi).ravel(), np.array(xi).ravel()
                np.testing.assert_array_equal(yy[np.ix_(yi, xi)], np.broadcast_to(LAT[:, None], (121, 161)))
                np.testing.assert_array_equal(xx[np.ix_(yi, xi)], np.broadcast_to(LON[None, :], (121, 161)))
                require(int(xi[-1]) == 0, "180E is not retained from source storage first column")
                selected = values.reshape(721, 1440)[np.ix_(yi, xi)].copy()
            require(not np.isinf(selected).any() and np.isfinite(selected).any(), "Invalid support field")
            if param == "lsm":
                finite = selected[np.isfinite(selected)]
                require(np.all((finite >= 0) & (finite <= 1)), "Land-sea fraction is outside 0..1")
            header = {**expected, "units": ec.codes_get(gid, "units"),
                      "name": ec.codes_get(gid, "name"), "bitmap_present": int(ec.codes_get(gid, "bitmapPresent")),
                      "source_longitude_first": float(longitude[0]), "source_longitude_last": float(longitude[-1])}
        finally:
            ec.codes_release(gid)
        extra = ec.codes_grib_new_from_file(stream)
        if extra is not None:
            ec.codes_release(extra)
            raise ValueError("Support response contains more than one GRIB message")
    return selected, header


def receive(request, session):
    cycle, param = request["cycle"], request["param"]
    folder = RAW / cycle
    folder.mkdir(parents=True, exist_ok=True)
    raw = folder / f"000h-{param}.grib2"
    request_path = raw.with_suffix(".request.json")
    status_path = raw.with_suffix(".status.json")
    meta_path = raw.with_suffix(".json")
    if request_path.exists():
        require(read(request_path) == request, "Existing request differs; refusing to replace evidence")
    else:
        save(request_path, request)
    if raw.exists():
        meta = read(meta_path)
        require(meta["sha256"] == sha(raw) and meta["bytes"] == raw.stat().st_size == request["expected_bytes"],
                "Existing support source does not match its metadata")
        decode(raw, cycle, param)
        return meta
    staged = raw.with_suffix(".grib2.part")
    attempts = read(status_path).get("attempts", []) if status_path.exists() else []
    for attempt in range(1, 6):
        record = {"attempt": len(attempts) + 1, "started_at_utc": now()}
        try:
            progress("downloading", cycle=cycle, param=param, attempt=attempt)
            save(status_path, {"status": "requesting", "request_path": rel(request_path), "attempts": attempts, **record})
            with session.get(request["url"], headers=request["headers"], timeout=(20, 60), stream=True) as response:
                if response.status_code in (408, 429) or response.status_code >= 500:
                    response.raise_for_status()
                response.raise_for_status()
                require(response.status_code == 206, "Server did not honor the byte Range request")
                requested_range = request["headers"]["Range"].split("=", 1)[1]
                require(response.headers.get("Content-Range", "").startswith("bytes " + requested_range + "/"),
                        "Response Content-Range differs from the indexed message")
                with staged.open("wb") as output:
                    for chunk in response.iter_content(1024 * 1024):
                        if chunk:
                            output.write(chunk)
                require(staged.stat().st_size == request["expected_bytes"], "Received GRIB length differs")
                _, header = decode(staged, cycle, param)
                response_meta = {key: response.headers.get(key) for key in ("Content-Range", "Content-Length", "ETag", "Last-Modified")}
            staged.replace(raw)
            meta = {"status": "verified_raw", "acquired_utc": now(), "cycle": cycle, "param": param,
                    "path": rel(raw), "sha256": sha(raw), "bytes": raw.stat().st_size,
                    "request_path": rel(request_path), "request_sha256": sha(request_path),
                    "source_index": request["source_index"], "source_url_metadata": request["source_url_metadata"],
                    "url": request["url"], "http_response": response_meta, "grib_header": header}
            save(meta_path, meta)
            record.update(finished_at_utc=now(), status="verified_raw")
            attempts.append(record)
            save(status_path, {"status": "verified_raw", "updated_at_utc": now(), "raw": ref(raw), "attempts": attempts})
            print(f"{cycle} {param}: received and verified {raw.stat().st_size} bytes", flush=True)
            return meta
        except Exception as exc:
            response = getattr(exc, "response", None)
            retry = isinstance(exc, (requests.ConnectionError, requests.Timeout,
                                     requests.exceptions.ChunkedEncodingError)) or (
                response is not None and (response.status_code in (408, 429) or response.status_code >= 500))
            record.update(finished_at_utc=now(), status="failed", error_type=type(exc).__name__, error=str(exc)[:1000])
            attempts.append(record)
            save(status_path, {"status": "waiting_to_retry" if retry and attempt < 5 else "failed",
                 "updated_at_utc": now(), "request_path": rel(request_path), "attempts": attempts})
            if not retry or attempt == 5:
                progress("failed", cycle=cycle, param=param, error_type=type(exc).__name__, error=str(exc)[:1000])
                raise
            delay = min(5 * 2 ** (attempt - 1), 40)
            progress("retry_backoff", cycle=cycle, param=param, wait_seconds=delay, error_type=type(exc).__name__)
            time.sleep(delay)
    raise RuntimeError("Unreachable retry state")


def prepare():
    contract, pilot_manifest = check_contract()
    observed = {rel(CONTRACT): sha(CONTRACT), rel(Path(__file__)): sha(Path(__file__)),
                rel(PILOT / "manifest.json"): sha(PILOT / "manifest.json")}
    for cycle in pilot_manifest["cycles"]:
        require(sha(ROOT / cycle["cube_path"]) == cycle["cube_sha256"], "Pilot source cube changed")
        observed[cycle["cube_path"]] = cycle["cube_sha256"]
    if FINAL.exists():
        return verify()
    stage = FINAL.with_name(FINAL.name + ".building")
    require(not stage.exists(), "Unfinished IFS stage exists; inspect before retrying")
    requests_to_make = [source_request(c, p) for c in CYCLES for p in PARAMETERS]
    for request in requests_to_make:
        for key in ("source_index", "source_url_metadata"):
            source = request[key]
            observed[source["path"]] = source["sha256"]
    metas = []
    with requests.Session() as session:
        session.headers["User-Agent"] = "WindWave-Expanded-Ocean-Support/1.0"
        for request in requests_to_make:
            metas.append(receive(request, session))
    stage.mkdir(parents=True)
    records = []
    for cycle in CYCLES:
        arrays = {p: decode(RAW / cycle / f"000h-{p}.grib2", cycle, p)[0] for p in PARAMETERS}
        valid = np.isfinite(arrays["wmb"]) & (arrays["wmb"] >= 0)
        ds = xr.Dataset({"lsm": (("latitude", "longitude"), arrays["lsm"],
                                {"units": "1", "source_param_id": 172, "source_grib_units": "(0 - 1)",
                                 "meaning": "original fractional land-sea mask; not thresholded"}),
                         "wmb": (("latitude", "longitude"), arrays["wmb"],
                                 {"units": "m", "source_param_id": 140219, "meaning": "original wave model bathymetry"}),
                         "wave_bathymetry_valid": (("latitude", "longitude"), valid.astype("uint8"),
                                 {"meaning": "finite(wmb) and wmb >= 0; model bathymetry support, not an independent global ocean mask"})},
                        coords={"latitude": LAT, "longitude": LON},
                        attrs={"cycle_id": cycle, "valid_time_utc": datetime.strptime(cycle, "%Y%m%d%H").isoformat() + "Z",
                               "domain_id": DOMAIN, "contract_sha256": sha(CONTRACT), "source": "ECMWF Open Data IFS fc oper lsm + wave wmb",
                               "spatial_method": "exact 0.5 degree coordinate selection; no interpolation",
                               "missing_policy": "retain source bitmap NaN; no filling", "sea_ice_concentration": "not_in_these_support_fields",
                               "lake_fraction": "not_in_these_support_fields", "independent_global_ocean_mask": 0,
                               "production_activated": 0})
        target = stage / "cycles" / cycle / "support.nc"
        target.parent.mkdir(parents=True)
        ds.to_netcdf(target, engine="h5netcdf")
        with xr.open_dataset(target, engine="h5netcdf") as opened:
            xr.testing.assert_identical(ds, opened.load())
        records.append({"cycle": cycle, "support_path": rel(FINAL / target.relative_to(stage)),
                        "support_sha256": sha(target), "support_bytes": target.stat().st_size,
                        "source_fields": [m for m in metas if m["cycle"] == cycle]})
    for path, digest in observed.items():
        require(sha(ROOT / path) == digest, f"Original source changed: {path}")
    manifest = {"status": "complete", "prepared_at_utc": now(), "domain_id": DOMAIN,
                "contract": ref(CONTRACT), "processing_script": ref(Path(__file__)),
                "source_policy": "eight new Range downloads using unchanged local index/URL metadata",
                "source_field_count": 8, "total_raw_bytes": sum(m["bytes"] for m in metas),
                "target_grid_shape": [121, 161], "source_refs": [{"path": p, "sha256": h} for p, h in observed.items()],
                "scope": "physical land-fraction/model-bathymetry support layers only; no independent global ocean mask, ice concentration or event publication",
                "cycles": records}
    save(stage / "manifest.json", manifest)
    stage.rename(FINAL)
    return verify()


def verify():
    check_contract()
    manifest = read(FINAL / "manifest.json")
    require(manifest["status"] == "complete" and manifest["source_field_count"] == 8, "IFS manifest is incomplete")
    require(manifest["contract"] == ref(CONTRACT) and manifest["processing_script"] == ref(Path(__file__)),
            "IFS processing/contract references differ")
    require([r["cycle"] for r in manifest["cycles"]] == list(CYCLES), "IFS cycles differ")
    checks = []
    first = None
    for entry in manifest["cycles"]:
        cycle = entry["cycle"]
        target = ROOT / entry["support_path"]
        require(sha(target) == entry["support_sha256"] and target.stat().st_size == entry["support_bytes"],
                "IFS support cube hash/size differs")
        with xr.open_dataset(target, engine="h5netcdf") as opened:
            ds = opened.load()
        require(dict(ds.sizes) == {"latitude": 121, "longitude": 161}, "IFS support shape differs")
        np.testing.assert_array_equal(ds.latitude, LAT)
        np.testing.assert_array_equal(ds.longitude, LON)
        require(ds.attrs["cycle_id"] == cycle and ds.attrs["contract_sha256"] == sha(CONTRACT), "IFS cube identity differs")
        require(len(entry["source_fields"]) == 2 and
                {f["param"] for f in entry["source_fields"]} == set(PARAMETERS),
                "IFS source field references are incomplete")
        for field in entry["source_fields"]:
            param = field["param"]
            path = ROOT / field["path"]
            require(sha(path) == field["sha256"] and path.stat().st_size == field["bytes"], "IFS raw source changed")
            request_path = ROOT / field["request_path"]
            require(sha(request_path) == field["request_sha256"], "IFS request changed")
            request = read(request_path)
            require(request == source_request(cycle, param), "IFS source request differs from original index")
            expected, _ = decode(path, cycle, param, independent=True)
            np.testing.assert_array_equal(ds[param].values, expected)
        expected_valid = np.isfinite(ds.wmb.values) & (ds.wmb.values >= 0)
        np.testing.assert_array_equal(ds.wave_bathymetry_valid.values, expected_valid.astype("uint8"))
        require(ds.wave_bathymetry_valid.dtype == np.dtype("uint8"), "IFS derived support dtype differs")
        require(ds.lsm.attrs["units"] == "1" and ds.wmb.attrs["units"] == "m", "IFS support units differ")
        with xr.open_dataset(PILOT / "cycles" / cycle / "forecast_cube.nc", engine="h5netcdf") as opened:
            wave_valid = opened.wave_valid.sel(lead_hours=0).values.astype(bool)
        fraction = ds.lsm.values
        same_as_first = None if first is None else all(np.array_equal(ds[p].values, first[p], equal_nan=True) for p in PARAMETERS)
        if first is None:
            first = {p: ds[p].values.copy() for p in PARAMETERS}
        checks.append({"cycle": cycle, "grid": [121, 161], "source_values_exactly_equal": True,
                       "land_fraction_finite_cells": int(np.isfinite(fraction).sum()),
                       "land_fraction_min": float(np.nanmin(fraction)), "land_fraction_max": float(np.nanmax(fraction)),
                       "mixed_fraction_cells": int(((fraction > 0) & (fraction < 1)).sum()),
                       "wave_bathymetry_support_cells": int(expected_valid.sum()),
                       "pilot_step0_wave_valid_cells": int(wave_valid.sum()),
                       "support_true_wave_false_cells": int((expected_valid & ~wave_valid).sum()),
                       "support_false_wave_true_cells": int((~expected_valid & wave_valid).sum()),
                       "target_lsm_wmb_same_as_first_cycle": same_as_first})
    for source in manifest["source_refs"]:
        require(sha(ROOT / source["path"]) == source["sha256"], "Original source reference changed")
    report = {"status": "passed", "verified_at_utc": now(), "manifest": ref(FINAL / "manifest.json"),
              "source_fields_checked": 8, "grid": [121, 161], "source_and_new_values_exactly_equal": True,
              "independent_extraction": "flat coordinate predicate and sorting, separately from row/column build selection",
              "longitude_180_endpoint": "included once; exact source first-column values",
              "source_refs_unchanged": True, "total_raw_bytes": manifest["total_raw_bytes"],
              "wave_support_comparison_policy": "diagnostic only; finite bathymetry support is not required to equal hs validity",
              "independent_global_ocean_mask_claimed": False, "sea_ice_concentration_claimed": False,
              "lake_fraction_claimed": False, "production_activated": False, "cycle_checks": checks}
    save(AUDIT / "ifs_verification.json", report)
    progress("complete", source_fields_verified=8, manifest_path=rel(FINAL / "manifest.json"),
             verification_path=rel(AUDIT / "ifs_verification.json"))
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    try:
        verify() if args.verify_only else prepare()
    except Exception as exc:
        progress("failed", error_type=type(exc).__name__, error=str(exc)[:1500])
        raise


if __name__ == "__main__":
    main()
