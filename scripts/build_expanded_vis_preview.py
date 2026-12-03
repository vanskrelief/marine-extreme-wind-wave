"""Build an isolated VIS release from the verified expanded-domain pilot cubes."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import uuid

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.member_b.forecast_adapter import attach_monthly_thresholds
from src.member_b.vis_diagnostics import build_diagnostics
from src.member_b.vis_event_series import ARTIFACT, event_table, regional_rows
from src.member_b.vis_publish import (
    SCHEMA, common_context, digest, exact_axes, mask_mapping, netcdf,
    normalized_events, normalized_objects, read, safe, utc, verify_release, write,
)

INPUT = ROOT / "outputs/member_A_expanded_forecast_pilot_20261030/index.json"
OUTPUT = ROOT / "outputs/member_C_expanded_vis_preview_v1"
SHAPE = (25, 121, 161)
PHYSICAL = ("u10", "v10", "u10_speed", "hs", "wind_valid", "wave_valid", "joint_valid")
EMPTY_GEOMETRY = {"type": "FeatureCollection", "features": []}


class Inputs:
    def __init__(self):
        self.refs = {}

    def add(self, path, expected=None):
        path = safe(ROOT, path)
        name = path.relative_to(ROOT).as_posix()
        actual = digest(path)
        if (expected and actual != expected) or (name in self.refs and self.refs[name]["sha256"] != actual):
            raise ValueError(f"Input SHA-256 differs: {name}")
        self.refs[name] = {"path": name, "sha256": actual}
        return self.refs[name]

    def json(self, path, expected=None):
        ref = self.add(path, expected)
        result = read(ROOT / ref["path"])
        self.add(path, ref["sha256"])
        return result

    def dataset(self, path, expected):
        ref = self.add(path, expected)
        with xr.open_dataset(ROOT / ref["path"], engine="h5netcdf") as opened:
            result = opened.load()
        self.add(path, ref["sha256"])
        return result


def physical_cube(inputs, row, contract):
    ds = inputs.dataset(row["cube_path"], row["cube_sha256"]).swap_dims({"lead_hours": "valid_time"})
    np.testing.assert_array_equal(ds.latitude, np.arange(60.0, -0.1, -0.5))
    np.testing.assert_array_equal(ds.longitude, np.arange(100.0, 180.1, 0.5))
    np.testing.assert_array_equal(ds.lead_hours, contract["lead_hours"])
    np.testing.assert_array_equal(ds.valid_time, ds.init_time.values + ds.lead_hours.values.astype("timedelta64[h]"))
    if (tuple(ds.sizes[key] for key in ("valid_time", "latitude", "longitude")) != SHAPE
            or ds.attrs.get("cycle_id") != row["cycle"]):
        raise ValueError("Unexpected expanded forecast shape or cycle identity")
    return ds


def analysis_cases(inputs, entry, cycles):
    if entry is None:
        return None, {}, []
    from src.member_b.run_expanded_forecast_pilot import verify_release as verify_events

    manifest_path = safe(ROOT, entry)
    if manifest_path.name != "manifest.json":
        raise ValueError("Expected an expanded event analysis release manifest.json")
    manifest_ref = inputs.add(manifest_path)
    manifest = verify_events(manifest_path.parent)
    inputs.add(manifest_path, manifest_ref["sha256"])
    entries = {row["cycle_id"]: row for row in manifest["cycles"]}
    if set(entries) != set(cycles) or len(entries) != len(manifest["cycles"]):
        raise ValueError("Expanded event analysis does not match the four pilot cycles")
    refs = manifest["baseline_refs"]
    if not refs:
        raise ValueError("Event preview requires pinned expanded P95 baselines")
    for ref in refs:
        inputs.add(ref["path"], ref["sha256"])
    return manifest_ref, entries, refs


def published_case(inputs, ref, row, cube, baselines):
    root = (ROOT / ref["path"]).parent

    def published(name):
        item = row["files"][name]
        return safe(root, item["path"]), item["sha256"]

    fields = inputs.dataset(*published("event_masks.nc"))
    exact_axes(cube, fields)
    for name in PHYSICAL:
        np.testing.assert_array_equal(cube[name], fields[name])
    raw_events = inputs.json(*published("events.json"))
    raw_objects = inputs.json(*published("objects.geojson"))
    coverage = inputs.json(*published("threshold_coverage.json"))
    if isinstance(coverage, dict):
        coverage = coverage["coverage_by_time"]
    expected, _ = attach_monthly_thresholds(cube, baselines)
    for name in ("wind_threshold_ms", "hs_threshold_m"):
        np.testing.assert_array_equal(expected[name], fields[name])
    identity = {event["event_version_id"]: event["event_version_id"] for event in raw_events}
    masks = mask_mapping(fields, identity)
    if set(masks) != set(identity):
        raise ValueError("Published expanded event masks and identity differ")
    events = normalized_events(raw_events, identity, [])
    objects = normalized_objects(raw_objects, identity, cube.valid_time.values)
    path, expected_sha = published("timeseries.json")
    series = inputs.json(path, expected_sha)
    return fields, coverage, masks, events, objects, inputs.add(path, expected_sha), series


def context_output(stage, run_id, cycle, ds, coverage, masks, events, objects, sources, refs, source_series):
    cid = "expanded-forecast-" + cycle
    physical_only = not any(row["analysis_valid_cells"] for row in coverage)
    source_manifest = sources.get("archive_manifest") or sources["pilot_manifest"]
    context = common_context(cid, "forecast", cycle, cycle, source_manifest["sha256"], ds, sources, refs)
    spatial = context["spatial_domain"]
    bounds = spatial["center_bounds"]
    spatial.update(bounds=spatial['bounds'] if spatial.get('periodic_longitude') else bounds.copy(), longitude_wrap_center=180. if spatial.get('periodic_longitude') else (bounds[0] + bounds[2]) / 2,
                   meaning="declared_bounds_including_edge_cell_centres")
    context.update(dataset_version=run_id, init_time=utc(ds.init_time.values),
                   lead_hours=ds.lead_hours.values.tolist(), coverage_by_time=coverage,
                   diagnostic_scope="physical_only" if physical_only else "expanded_p95_event_analysis",
                   event_series_source="forecast_event_timeseries_checked_against_membership")
    context["evidence_status"].update(
        threshold_selection="not_available" if physical_only else "UTC_month_exact_grid_matches_published",
        regional_event_membership="unknown" if physical_only else "published_expanded_analysis")
    folder = stage / "contexts" / cid
    folder.mkdir(parents=True)
    result = build_diagnostics(ds, masks)
    write(folder / ARTIFACT, event_table(result["frames"], result["membership"], source_series))
    result["regional_series"] = regional_rows(result["regional_series"])
    if physical_only:
        result["membership"].attrs.update(status="unavailable", meaning="expanded P95 and event analysis pending")
        for stats in result["points"].values():
            stats["compound_count"] = None
    for name in ("frames", "membership"):
        result[name].attrs.update(dataset_version=run_id, context_id=cid)
        netcdf(folder / (name + ".nc"), result[name])
    for name, value in (("context", context), ("events", events), ("point_statistics", result["points"]),
                        ("regional_series", result["regional_series"]), ("summary", result["summary"])):
        write(folder / (name + ".json"), value)
    write(folder / "track.geojson", EMPTY_GEOMETRY)
    write(folder / "objects.geojson", objects)
    return cid, {"path": f"contexts/{cid}", "mode": "forecast", "case_id": cycle, "cycle_id": cycle,
                 "frame_count": ds.sizes['valid_time'], "grid_shape": context['grid']['shape'],
                 "event_family_count": len(masks)}


def build(analysis_entry=None):
    inputs = Inputs()
    index = inputs.json(INPUT)
    if index.get("status") != "verified" or index.get("independent_verification") != "passed":
        raise ValueError("Expanded pilot cube verification is missing")
    files = {ref["path"]: ref["sha256"] for ref in index["files"]}
    pilot_path = next(path for path in files if path.endswith("/manifest.json"))
    pilot = inputs.json(pilot_path, files[pilot_path])
    pilot_ref = inputs.add(pilot_path)
    receipt_path = next(path for path in files if path.endswith("/verification.json"))
    receipt = inputs.json(receipt_path, files[receipt_path])
    if receipt.get("status") != "passed" or receipt.get("pilot_manifest") != pilot_ref:
        raise ValueError("Independent verification does not bind this expanded pilot manifest")
    contract = inputs.json(pilot["contract_path"], pilot["contract_sha256"])
    cycles = [row["cycle"] for row in pilot["cycles"]]
    if cycles != contract["sample_cycles"] or cycles != index["cycles"] or len(cycles) != 4:
        raise ValueError("Verified expanded pilot cycle identity differs")
    analysis_ref, analysis_rows, refs = analysis_cases(inputs, analysis_entry, cycles)
    baselines = [(inputs.dataset(ref["path"], ref["sha256"]), ref) for ref in refs]
    cases = []
    for row in pilot["cycles"]:
        cycle = row["cycle"]
        cube = physical_cube(inputs, row, contract)
        sources = {"physical_cube": inputs.refs[row["cube_path"]], "pilot_manifest": pilot_ref}
        if analysis_ref:
            sources["expanded_analysis"] = analysis_ref
            ds, coverage, masks, events, objects, series_ref, series = published_case(
                inputs, analysis_ref, analysis_rows[cycle], cube, baselines)
            sources["event_timeseries"] = series_ref
        else:
            ds, coverage = attach_monthly_thresholds(cube, [])
            masks, events, objects, series = {}, [], EMPTY_GEOMETRY, []
        cases.append((cycle, ds, coverage, masks, events, objects, sources, refs, series))
    for path in (__file__, "src/member_b/vis_diagnostics.py", "src/member_b/vis_publish.py",
                 "src/member_b/forecast_adapter.py", "src/member_b/forecast_events.py",
                 "src/member_b/vis_event_series.py"):
        inputs.add(path)
    identity = {"builder": "expanded-vis-preview-v1", "sources": sorted(inputs.refs.values(), key=lambda r: r["path"])}
    run_id = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()
    release = OUTPUT / "releases" / run_id
    if release.exists():
        verify_release(release / "manifest.json")
    else:
        stage = release.with_name(".pending-" + uuid.uuid4().hex)
        stage.mkdir(parents=True)
        contexts = dict(context_output(stage, run_id, *case) for case in cases)
        manifest = {
            "schema_version": SCHEMA, "status": "complete", "run_id": run_id, "identity": identity,
            "files": {p.relative_to(stage).as_posix(): digest(p) for p in stage.rglob("*") if p.is_file()},
            "contexts": contexts, "created_utc": datetime.now(timezone.utc).isoformat(),
            "publication_policy": "expanded_domain_preview_only",
        }
        write(stage / "manifest.json", manifest)
        verify_release(stage / "manifest.json")
        for ref in inputs.refs.values():
            inputs.add(ref["path"], ref["sha256"])
        stage.rename(release)
    manifest_path = release / "manifest.json"
    pointer = {"run_id": run_id, "manifest_path": manifest_path.relative_to(ROOT).as_posix(),
               "manifest_sha256": digest(manifest_path), "context_count": len(cases),
               "scope": "expanded_p95_event_analysis" if refs else "physical_only"}
    temp = OUTPUT / (".preview-" + uuid.uuid4().hex + ".json")
    write(temp, pointer)
    temp.replace(OUTPUT / "preview_entry.json")
    return pointer


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--analysis-entry", type=Path, help="Explicit expanded event analysis release manifest")
    print(json.dumps(build(parser.parse_args().analysis_entry), ensure_ascii=False, indent=2))
