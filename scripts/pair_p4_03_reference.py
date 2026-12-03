"""Build immutable P4-03B pointwise pairs on the frozen grid and UTC times."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import xarray as xr

from scripts.audit_p4_03a import LAT, LON, expected_times
from scripts.download_p4_03_reference import ROOT, PLAN, requests, version_by_time
from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path
from src.member_d.spatial_boundary_evidence_v1 import json_bytes
from src.member_b.continuous_verification import grid_areas

COVERAGE = PLAN.with_name("coverage.json")
PROTOCOL = ROOT/"config/p4_03a_verification_protocol_v1.json"
RELEASES = ROOT/"outputs/p4_03b_audit/releases"
FIELDS = {"wind": ("u10", "v10"), "wave": ("swh",)}
VARIABLES = {"u10": "m/s", "v10": "m/s", "hs": "m", "wind_speed": "m/s"}
PAIR_DIMS = ("valid_time", "latitude", "longitude")
IMPLEMENTATION = (Path(__file__).resolve(), ROOT/'scripts/download_p4_03_reference.py',
                  ROOT/'src/member_b/continuous_verification.py')
LOADED_HASHES = {path: digest(path) for path in IMPLEMENTATION}


def guard_implementation():
    if any(digest(path) != checksum for path, checksum in LOADED_HASHES.items()):
        raise ValueError('Pairing implementation changed; restart the process')


def checked(root, relative, sha256):
    path = safe_path(root, relative)
    if digest(path) != sha256:
        raise ValueError(f"SHA-256 mismatch: {relative}")
    return path


def reference_ref(path):
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": digest(path)}


def read_verified_references():
    batches = {"wind": [], "wave": []}
    refs = {"wind": [], "wave": []}
    for record in requests():
        target = record["target"]
        receipt_path = target.with_name("download_status.json")
        if not receipt_path.is_file():
            continue
        receipt = read_json(receipt_path)
        if receipt["status"] != "verified":
            continue
        if (receipt["request_sha256"] != record["request_sha256"]
                or not receipt.get("retrieved_at_utc") or not receipt.get("cds_job_id")):
            raise ValueError(f"Reference provenance missing or mismatched: {target}")
        source = checked(ROOT, target.relative_to(ROOT).as_posix(), receipt["sha256"])
        kind = record["kind"]
        with xr.open_dataset(source, engine="h5netcdf") as ds:
            time = "valid_time" if "valid_time" in ds.coords else "time"
            versions = version_by_time(ds, time)
            subset = ds[list(FIELDS[kind])].sel(latitude=LAT, longitude=LON).load()
            if time != "valid_time":
                subset = subset.rename({time: "valid_time"})
            subset = subset.reset_coords(drop=True)
            subset[f"{kind}_version"] = ("valid_time", versions)
            batches[kind].append(subset)
        refs[kind].append({**reference_ref(source), "request_id": record["request_id"],
                           "request_sha256": record["request_sha256"], "cds_job_id": receipt["cds_job_id"],
                           "retrieved_at_utc": receipt["retrieved_at_utc"],
                           "reference_versions_by_time": receipt["verification"]["reference_versions_by_time"]})
    by_kind = {}
    for kind, parts in batches.items():
        if not parts:
            continue
        joined = xr.concat(parts, dim="valid_time", join="exact").sortby("valid_time")
        if not joined.indexes["valid_time"].is_unique:
            raise ValueError(f"Duplicate reference valid times: {kind}")
        by_kind[kind] = joined
    return by_kind, refs


def build_pairs(forecast, wind, wave):
    """Exact-key reindex; preserve independently eligible wind and wave pairs."""
    for data in (wind, wave):
        if (not np.array_equal(forecast.latitude, data.latitude)
                or not np.array_equal(forecast.longitude, data.longitude)
                or not data.indexes["valid_time"].is_unique):
            raise ValueError("Reference grid or time identity differs")
    wind = wind.reindex(valid_time=forecast.valid_time, fill_value={"wind_version": "unavailable"})
    wave = wave.reindex(valid_time=forecast.valid_time, fill_value={"wave_version": "unavailable"})
    out = xr.Dataset(coords={name: forecast.coords[name] for name in (*PAIR_DIMS, "lead_hours", "init_time")})
    for name in ("u10", "v10", "hs"):
        values = forecast[name].values
        ref = (wave.swh if name == "hs" else wind[name]).values
        out[f"forecast_{name}"] = (PAIR_DIMS, values, {"units": VARIABLES[name]})
        out[f"reference_{name}"] = (PAIR_DIMS, ref, {"units": VARIABLES[name]})
    for side in ("forecast", "reference"):
        out[f"{side}_wind_speed"] = np.hypot(out[f"{side}_u10"].astype('float64'), out[f"{side}_v10"].astype('float64'))
        out[f"{side}_wind_speed"].attrs["units"] = "m/s"
    out["wind_reference_version"] = ("valid_time", wind.wind_version.values)
    out["wave_reference_version"] = ("valid_time", wave.wave_version.values)
    f_wind = (forecast.wind_valid == 1) & np.isfinite(out.forecast_wind_speed)
    r_wind = np.isfinite(out.reference_wind_speed)
    wind_valid = f_wind & r_wind
    # Both products' finite nonnegative Hs support the physical pair. Static ocean
    # eligibility for event scoring is a separate gate.
    f_wave = (forecast.wave_valid == 1) & np.isfinite(out.forecast_hs) & (out.forecast_hs >= 0)
    r_wave = np.isfinite(out.reference_hs) & (out.reference_hs >= 0)
    wave_valid = f_wave & r_wave
    for name, mask in [('forecast_wind_eligible', f_wind), ('reference_wind_eligible', r_wind),
                       ('forecast_wave_eligible', f_wave), ('reference_wave_eligible', r_wave)]:
        out[name] = mask.astype('int8')
    out['cell_area_km2'] = (('latitude', 'longitude'), grid_areas(forecast.latitude.values, forecast.longitude.values),
                            {'units': 'km2', 'earth_radius_km': 6371.0088})
    out["wind_pair_valid"] = wind_valid.astype("int8")
    out["wave_pair_valid"] = wave_valid.astype("int8")
    out["wind_threshold_ms"] = forecast.wind_threshold_ms
    out["hs_threshold_m"] = forecast.hs_threshold_m
    same_version = (out.wind_reference_version == out.wave_reference_version)
    threshold_valid = (np.isfinite(out.wind_threshold_ms) & (out.wind_threshold_ms > 0)
                       & np.isfinite(out.hs_threshold_m) & (out.hs_threshold_m > 0))
    out["compound_pair_support"] = (wind_valid & wave_valid & threshold_valid & same_version).astype("int8")
    out.attrs["scope"] = "pointwise_physical_pairs_against_reanalysis"
    return out


def complete_cycles(cycles, references):
    if not all(kind in references for kind in FIELDS):
        return []
    times = {k: set(np.datetime_as_string(v, unit="s")+"Z" for v in ds.valid_time.values)
             for k, ds in references.items()}
    common = times["wind"] & times["wave"]
    return [r for r in cycles if set(expected_times(r["cycle_id"])) <= common]


def coverage_rows(ds):
    counts = {name: ds[name].sum(("latitude", "longitude")).values.tolist()
              for name in ("wind_pair_valid", "wave_pair_valid", "compound_pair_support")}
    return [{
        "valid_time_utc": np.datetime_as_string(time, unit="s")+"Z",
        "lead_hours": int(ds.lead_hours.values[i]), "grid_cells": len(LAT)*len(LON),
        "wind_reference_version": str(ds.wind_reference_version.values[i]),
        "wave_reference_version": str(ds.wave_reference_version.values[i]),
        **{name+"_cells": int(values[i]) for name, values in counts.items()},
    } for i, time in enumerate(ds.valid_time.values)]


def publish():
    guard_implementation()
    manifest = read_json(COVERAGE.with_name("manifest.json"))
    if digest(COVERAGE) != manifest["files"][COVERAGE.name]:
        raise ValueError("Frozen forecast coverage changed")
    if digest(PROTOCOL) != manifest["implementation_and_protocol"][PROTOCOL.relative_to(ROOT).as_posix()]:
        raise ValueError("Frozen verification protocol changed")
    coverage = read_json(COVERAGE)
    references, source_refs = read_verified_references()
    candidates = [r for r in coverage["cycles"] if r["sample_role"] != "vis_display_regression"]
    ready = complete_cycles(candidates, references)
    if not ready:
        return {"status": "waiting_for_complete_reference",
                "verified_files": {k: len(v) for k, v in source_refs.items()},
                "ready_cycles": []}
    forecasts = {r["cycle_id"]: r["published_files"]["event_masks.nc"] for r in ready}
    identity = {
        "schema_version": "p4-03b-pair-release-v1.0", "forecast_coverage": reference_ref(COVERAGE),
        "forecast_fields": forecasts, "reference_files": source_refs,
        "protocol": reference_ref(PROTOCOL),
        "implementation": [reference_ref(Path(__file__).resolve()),
                           reference_ref(ROOT/"scripts/download_p4_03_reference.py"),
                           reference_ref(ROOT/"src/member_b/continuous_verification.py")],
    }
    run_id = canonical_id(identity)
    destination = RELEASES/run_id
    if destination.exists():
        old = read_json(destination/"manifest.json")
        if old["run_id"] != run_id or old["identity"] != identity:
            raise ValueError("Existing pair release identity differs")
        for name, sha in old["files"].items():
            checked(destination, name, sha)
        return {"status": "already_published", "run_id": run_id, "ready_cycles": list(forecasts)}
    RELEASES.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".building-", dir=RELEASES) as temporary:
        stage = Path(temporary)/"release"
        stage.mkdir()
        report = []
        for record in ready:
            cid = record["cycle_id"]
            ref = forecasts[cid]
            with xr.open_dataset(checked(ROOT, ref["path"], ref["sha256"]), engine="h5netcdf") as ds:
                if [np.datetime_as_string(t, unit="s")+"Z" for t in ds.valid_time.values] != expected_times(cid):
                    raise ValueError(f"Forecast time identity differs: {cid}")
                pairs = build_pairs(ds, references["wind"], references["wave"])
                pairs.attrs.update(cycle_id=cid, forecast_run_id=coverage["frozen_forecast"]["source"]["run_id"])
                pairs.to_netcdf(stage/f"{cid}.nc", engine="h5netcdf")
                report.append({"cycle_id": cid, "sample_role": record["sample_role"],
                               "coverage_by_time": coverage_rows(pairs)})
        (stage/"coverage.json").write_bytes(json_bytes({"cycles": report,
            "waiting_for_reference": [r["cycle_id"] for r in candidates if r["cycle_id"] not in forecasts],
            "scores_generated": False, "independent_scoring_enabled": False}))
        files = {p.name: digest(p) for p in sorted(stage.iterdir())}
        (stage/"manifest.json").write_bytes(json_bytes({
            "status": "complete", "run_id": run_id, "identity": identity, "files": files}))
        guard_implementation()
        stage.rename(destination)
    return {"status": "published", "run_id": run_id, "ready_cycles": list(forecasts)}


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(publish())
