"""Publish expanded forecast diagnostics from complete local IFS archives."""
from contextlib import nullcontext
from datetime import datetime, timezone
from uuid import uuid4
import shutil

import dask
import numpy as np
import xarray as xr

from scripts.build_expanded_vis_preview import Inputs, context_output
from scripts.build_north_pacific_climatology import DOMAIN as NORTH_PACIFIC_DOMAIN, NORTHEAST_DOMAIN, domain_paths
from scripts import southwest_pacific_domain as south_domain
from scripts import pacific_rectangle_domain as rectangle_domain
from scripts import south_indian_domain as indian_domain
from scripts import indian_rectangle_domain as indian_rectangle
from scripts import north_atlantic_domain as north_atlantic
from scripts import south_atlantic_domain as south_atlantic
from scripts import polar_g1_g2_domain as polar_g1_g2
from scripts import polar_global_domain as polar_global
from src.member_a.prepare_expanded_forecast_pilot import CONTRACT, decode, inventory
from src.member_b.run_expanded_forecast_pilot import (
    BASELINE, BASELINE_ID, DOMAIN, EVENT_CONTRACT, LAT, LEADS, LON, PHYSICAL,
    adapt_pilot, analyse, load_baseline, utc,
)
from src.member_b.stage3_handoff_reader import canonical_id
from src.member_b.vis_publish import (
    ROOT, SCHEMA, digest, mask_mapping, normalized_events, normalized_objects, read,
    verify_release, write,
)

ARCHIVE = ROOT / "data/forecast/ecmwf_ifs"
OUTPUT = ROOT / "outputs/member_B_expanded_forecasts"
INDEX = OUTPUT / "cycles.json"
MASKED_DOMAINS = {
    geometry.DOMAIN: geometry for geometry in (
        south_domain, rectangle_domain, indian_domain, indian_rectangle, north_atlantic,
        south_atlantic, polar_g1_g2, polar_global,
    )
}


def physical_cube(source, *, domain=DOMAIN, longitude=LON, latitude=LAT):
    cycle = source["cycle"]
    geometry = MASKED_DOMAINS.get(domain)
    if geometry is not None:
        np.testing.assert_array_equal(latitude, geometry.LAT)
        np.testing.assert_array_equal(longitude, geometry.LON)
    mask = geometry.COVERED if geometry is not None and not geometry.COVERED.all() else None
    arrays = {param: [] for param in ("10u", "10v", "swh")}
    for entry in source["fields"]:
        values, _ = decode(ROOT / entry["path"], cycle, entry["step"], entry["param"], latitude, longitude)
        if mask is not None:
            values = np.where(mask, values, np.float32(np.nan))
        arrays[entry["param"]].append(values)
    init = np.datetime64(datetime.strptime(cycle, "%Y%m%d%H"), "ns")
    valid = init + np.asarray(LEADS).astype("timedelta64[h]")
    dims = ("lead_hours", "latitude", "longitude")
    cube = xr.Dataset(coords={"lead_hours": LEADS, "latitude": latitude, "longitude": longitude,
                              "init_time": init, "valid_time": ("lead_hours", valid)})
    for param, name, unit in (("10u", "u10", "m/s"), ("10v", "v10", "m/s"), ("swh", "hs", "m")):
        cube[name] = (dims, np.stack(arrays[param]), {"units": unit})
    cube["u10_speed"] = np.hypot(cube.u10, cube.v10)
    cube.u10_speed.attrs["units"] = "m/s"
    cube["wind_valid"] = (np.isfinite(cube.u10) & np.isfinite(cube.v10)).astype("uint8")
    cube["wave_valid"] = np.isfinite(cube.hs).astype("uint8")
    cube["joint_valid"] = cube.wind_valid & cube.wave_valid
    if geometry is not None:
        cube['domain_covered'] = (('latitude', 'longitude'), geometry.COVERED.astype('uint8'))
    cube.attrs.update(cycle_id=cycle, domain_id=domain, timezone="UTC",
                      source_manifest_sha256=source["manifest_sha256"])
    with xr.open_dataset(ROOT / source["legacy_cube_path"], engine="h5netcdf") as old:
        overlap = cube.sel(latitude=old.latitude, longitude=old.longitude)
        for name in (*PHYSICAL, "valid_time"):
            np.testing.assert_array_equal(overlap[name].values, old[name].values)
    return cube


def publish_cycle(cycle, identity, archive_contract, event_contract, baselines, *, domain=DOMAIN, longitude=LON, latitude=LAT):
    run_id = canonical_id(identity)
    release = OUTPUT / "releases" / run_id
    manifest_path = release / "manifest.json"
    if not release.exists():
        observed = {}
        source = inventory(cycle, archive_contract, observed)
        if source["manifest_sha256"] != identity["archive"]["sha256"]:
            raise ValueError("Archive changed before expansion")
        stage = release.with_name(".pending-" + uuid4().hex)
        stage.mkdir(parents=True)
        try:
            cube = physical_cube(source, domain=domain, longitude=longitude, latitude=latitude)
            name = "forecast_cube.nc"
            encoding = None
            if domain == polar_global.DOMAIN:
                encoding = {field: {"zlib": True, "complevel": 2, "shuffle": True,
                                    "chunksizes": (1, len(latitude), len(longitude))}
                            for field in PHYSICAL}
            cube.to_netcdf(stage / name, engine="h5netcdf", encoding=encoding)
            cube_ref = {"path": (release / name).relative_to(ROOT).as_posix(), "sha256": digest(stage / name)}
            with xr.open_dataset(stage / name, engine="h5netcdf") as saved:
                xr.testing.assert_identical(cube, saved.load())
            times = cube.valid_time.values
            fields, record = adapt_pilot(cube, {**source, "cube_path": cube_ref["path"],
                                               "cube_sha256": cube_ref["sha256"],
                                               "valid_time_start_utc": utc(times[0]), "valid_time_end_utc": utc(times[-1])},
                                         domain=domain, longitude=longitude, latitude=latitude)
            record["source_id"] = "ecmwf_ifs_open_data_fc_oper_wave_0p25_expanded_archive"
            result, coverage, validation = analyse(fields, record, event_contract, baselines, run_id)
            masks = result["masks"]
            mapping = {row["event_version_id"]: row["event_version_id"] for row in result["events"]}
            event_masks = mask_mapping(masks, mapping)
            events = normalized_events(result["events"], mapping, [])
            objects = normalized_objects(result["geojson"], mapping, fields.valid_time.values)
            refs = [ref for _, ref in baselines]
            sources = {"archive_manifest": identity["archive"], "physical_cube": cube_ref,
                       "legacy_overlap_cube": {"path": source["legacy_cube_path"],
                                               "sha256": source["legacy_cube_sha256"]},
                       "event_rule": identity["event_rule"]}
            geometry = MASKED_DOMAINS.get(domain)
            # Bound simultaneous transient membership chunks on the pole-to-pole grid.
            scheduler = (dask.config.set(scheduler="synchronous")
                         if geometry in (polar_g1_g2, polar_global) else nullcontext())
            with scheduler:
                cid, context = context_output(stage, run_id, cycle, masks, coverage,
                                              event_masks, events, objects, sources, refs, result["timeseries"])
            write(stage / "validation.json", {**validation, "legacy_overlap": "exact",
                                              "domain_coverage": geometry.describe() if geometry is not None else None,
                                              "source_fields_checked": len(source["fields"])})
            write(stage / "manifest.json", {
                "schema_version": SCHEMA, "status": "complete", "run_id": run_id, "identity": identity,
                "contexts": {cid: context}, "created_utc": datetime.now(timezone.utc).isoformat(),
                "files": {p.relative_to(stage).as_posix(): digest(p) for p in stage.rglob("*") if p.is_file()},
            })
            verify_release(stage / "manifest.json")
            for path, expected in observed.items():
                if digest(path) != expected:
                    raise ValueError(f"Archive changed during expansion: {path}")
            stage.rename(release)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    verify_release(manifest_path)
    return {"manifest_path": manifest_path.relative_to(ROOT).as_posix(),
            "manifest_sha256": digest(manifest_path), "run_id": run_id}


def publish_recent(atomic_json, limit=4, *, domain=DOMAIN, fixed_cycles=()):
    """Run under the automatic forecast update lock. Adopt each complete release."""
    index = read(INDEX) if INDEX.is_file() else {"cycles": {}}
    candidates = []
    for path in sorted(ARCHIVE.glob("??????????/manifest.json"), reverse=True):
        if len(candidates) >= limit:
            break
        archive = read(path)
        if (archive.get("status") == "complete" and archive.get("verification", {}).get("verified_utc")
                and archive.get("cycle") == path.parent.name):
            candidates.append(path)
    for cycle in fixed_cycles:
        path = ARCHIVE / cycle / 'manifest.json'
        if path not in candidates:
            candidates.append(path)
    inputs = Inputs()
    archive_contract = inputs.json(CONTRACT)
    event_contract = inputs.json(EVENT_CONTRACT)
    latitude = LAT
    if domain in MASKED_DOMAINS:
        geometry = MASKED_DOMAINS[domain]
        baseline_folder, baseline_id, longitude = geometry.BASELINE, geometry.BASELINE_ID, geometry.LON
        latitude = geometry.LAT
    elif domain in (NORTH_PACIFIC_DOMAIN, NORTHEAST_DOMAIN):
        climate_root, baseline_id, longitude = domain_paths(domain)
        baseline_folder = climate_root / 'baseline'
    elif domain == DOMAIN:
        baseline_folder, baseline_id, longitude = BASELINE, BASELINE_ID, LON
    else:
        raise ValueError(f'Unknown expanded forecast domain: {domain}')
    baseline, baseline_manifest = load_baseline(baseline_folder, baseline_id, [10, 11], expanded=True)
    if domain in MASKED_DOMAINS:
        np.testing.assert_array_equal(baseline[0].domain_covered.values, geometry.COVERED)
    dependencies = [inputs.add(path) for path in (
        __file__, CONTRACT, "src/member_a/prepare_expanded_forecast_pilot.py",
        "src/member_b/run_expanded_forecast_pilot.py", "src/member_b/forecast_adapter.py",
        "src/member_b/forecast_events.py", "src/member_b/identify_events.py", "src/member_b/verify_forecast_events.py",
        "src/member_b/event_geojson.py",
        "src/member_b/vis_publish.py", "src/member_b/vis_diagnostics.py",
        "scripts/build_expanded_vis_preview.py", "src/member_b/vis_event_series.py",
        "scripts/southwest_pacific_domain.py",
        "scripts/pacific_rectangle_domain.py",
        "scripts/south_indian_domain.py",
        "scripts/indian_rectangle_domain.py",
        "scripts/north_atlantic_domain.py",
        "scripts/south_atlantic_domain.py",
        "scripts/polar_g1_g2_domain.py",
    )]
    if domain == polar_global.DOMAIN:
        dependencies.append(inputs.add("scripts/polar_global_domain.py"))
    published, errors = [], {}
    for path in sorted(candidates):
        cycle = path.parent.name
        try:
            identity = {"builder": "expanded-forecast-archive-v1", "archive": inputs.add(path),
                        "event_rule": inputs.add(EVENT_CONTRACT), "baseline": baseline_manifest,
                        "dependencies": dependencies, "domain_id": domain}
            entry = publish_cycle(cycle, identity, archive_contract, event_contract, [baseline],
                                  domain=domain, longitude=longitude, latitude=latitude)
            entry.update(domain_id=domain, origin='固定扩域归档' if cycle in fixed_cycles else '自动核验发布')
            if entry != index["cycles"].get(cycle):
                updated = {"cycles": {**index["cycles"], cycle: entry}}
                atomic_json(INDEX, updated)
                index = updated
                published.append(cycle)
        except (OSError, ValueError, AssertionError, KeyError, RuntimeError) as exc:
            errors[cycle] = f"{type(exc).__name__}: {exc}"
    return {"status": "partial_failure" if errors else "published" if published else "unchanged",
            "published": published, "latest_cycle": max(index["cycles"], default=None), "errors": errors}
