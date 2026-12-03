"""VIS-01 adapters and immutable all-grid diagnostic publication.

Build from the VIS-00 pinned inputs, independently validate the new release,
then adopt only this new diagnostic pointer. Existing production pages/results
and forecast_active_source.json are never changed.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import uuid

import numpy as np
import pandas as pd
import xarray as xr

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "outputs/vis_00_baseline/releases/vis-00-20261102-v2"
BASELINE_SHA256 = "dfe1a87fcc812b00a4cefa460e9c8711ccc3b54fc2e6742fd4194f188679ce6c"
OUTPUT = ROOT / "outputs/member_B_vis_v1"
VERSION = "vis-diagnostics-builder-1.0.0"
SCHEMA = "vis-diagnostics-release-1.0.0"
DIMS = ("valid_time", "latitude", "longitude")


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def safe(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Path outside root: " + str(relative))
    return path


def utc(value):
    stamp = pd.Timestamp(value)
    stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
    return stamp.isoformat().replace("+00:00", "Z")


class PinnedInputs:
    def __init__(self):
        from scripts.freeze_vis_baseline import verify
        if digest(BASELINE / "manifest.json") != BASELINE_SHA256:
            raise ValueError("VIS-00 baseline manifest does not match the frozen version")
        verify(BASELINE)
        self.audit = read(BASELINE / "evidence/data_audit.json")
        self.expected = {r["path"]: r["sha256"] for r in self.audit["source_files"]}
        self.used = {}
        self.add(BASELINE / "manifest.json", BASELINE_SHA256)
        self.add(BASELINE / "evidence/data_audit.json")
        self.contract_path = BASELINE / "source_snapshot/config/vis_v1_baseline_contract.json"
        self.contract = self.json(self.contract_path)

    def add(self, path, expected=None):
        path = safe(ROOT, path)
        rel = path.relative_to(ROOT).as_posix()
        expected = expected or self.expected.get(rel)
        actual = digest(path)
        if expected is not None and actual != expected:
            raise ValueError("Pinned input changed: " + rel)
        if rel in self.used and actual != self.used[rel]["sha256"]:
            raise ValueError("Input changed during publication: " + rel)
        ref = {"path": rel, "sha256": actual}
        self.used[rel] = ref
        return ref

    def json(self, path, expected=None):
        ref = self.add(path, expected)
        result = read(ROOT / ref["path"])
        self.add(path, ref["sha256"])
        return result

    def dataset(self, path, expected=None):
        ref = self.add(path, expected)
        with xr.open_dataset(ROOT / ref["path"], engine="h5netcdf") as opened:
            result = opened.load()
        self.add(path, ref["sha256"])
        return result

    def snapshot_bytes(self, path, expected=None):
        ref = self.add(path, expected)
        result = (ROOT / ref["path"]).read_bytes()
        if hashlib.sha256(result).hexdigest() != ref["sha256"]:
            raise ValueError("Input changed while reading: " + ref["path"])
        return result


def exact_axes(a, b):
    for axis in DIMS:
        if not np.array_equal(a[axis].values, b[axis].values):
            raise ValueError("Published coordinates differ: " + axis)


def normalized_objects(objects, identity, times):
    result = {"type": "FeatureCollection", "features": []}
    allowed = set(utc(t) for t in times)
    for feature in objects["features"]:
        props = feature["properties"]
        source_id = props.get("event_version_id", props.get("event_id"))
        if source_id is None:
            continue
        if source_id not in identity:
            raise ValueError("Object event is absent from published identity mapping")
        feature = deepcopy(feature)
        props = feature["properties"]
        moment = utc(props.get("valid_time_utc", props.get("time_utc", props.get("valid_time"))))
        if moment not in allowed:
            raise ValueError("Published object time is outside the case window")
        props.update(source_event_id=source_id, event_id=identity[source_id], valid_time_utc=moment)
        result["features"].append(feature)
    return result


def normalized_events(events, identity, associations):
    grouped = {}
    for row in events:
        source_id = row.get("event_version_id", row.get("event_id"))
        canonical = identity[source_id]
        item = grouped.setdefault(canonical, {
            "event_id": canonical, "source_event_ids": [], "source_events": [],
            "association_v2": [], "identity_policy": "published_catalog_or_family_mapping",
            "canonical_family_association_v2": [deepcopy(a) for a in associations
                                                  if a.get("catalog_id") == canonical],
            "canonical_family_association_scope":
                "canonical_source_window_only_not_current_case_reassessment",
        })
        item["source_event_ids"].append(source_id)
        item["source_events"].append(deepcopy(row))
        for evidence in associations:
            if evidence.get("source_event_id") == source_id:
                item["association_v2"].append(deepcopy(evidence))
    for item in grouped.values():
        item["source_window_association_v2_status"] = (
            "published_source_window_evidence" if item["association_v2"]
            else "not_independently_evaluated_for_this_source_window")
    return list(grouped.values())


def mask_mapping(ds, identity):
    labels = ds.event_number.values
    mapping = json.loads(ds.attrs.get("event_number_mapping", "{}"))
    if set(np.unique(labels).tolist()) - {0} - {int(k) for k in mapping}:
        raise ValueError("Event number has no published identity")
    if ds.sizes.get("longitude") == 720:
        import dask.array as da
        labels = da.from_array(labels, chunks=(1, *labels.shape[1:]))
    masks = {}
    for number, source_id in mapping.items():
        if source_id not in identity:
            raise ValueError("Event mask identity is not in the published catalog")
        target = identity[source_id]
        masks[target] = masks.get(target, False) | (labels == int(number))
    return masks


def history_track(inputs, path):
    raw = inputs.snapshot_bytes(path)
    from io import BytesIO
    table = pd.read_csv(BytesIO(raw), dtype={"storm_id": str})
    features = []
    for row in table.to_dict("records"):
        if not (np.isfinite(row["latitude"]) and np.isfinite(row["longitude"])):
            continue
        props = {key: (None if pd.isna(value) else value) for key, value in row.items()}
        props["valid_time_utc"] = utc(props["valid_time_utc"])
        features.append({"type": "Feature", "geometry": {
            "type": "Point", "coordinates": [float(row["longitude"]), float(row["latitude"])]},
            "properties": props})
    return {"type": "FeatureCollection", "features": features}


def attach(inputs, cube, refs, published):
    from .forecast_adapter import attach_monthly_thresholds
    baselines = [(inputs.dataset(ref["path"], ref["sha256"]), ref) for ref in refs]
    # The existing threshold adapter only uses cycle_id as a coverage-row label.
    # Give historical cubes a temporary label, then restore historical identity.
    adapter_cube = cube.copy(deep=True)
    historical = "cycle_id" not in adapter_cube.attrs
    if historical:
        adapter_cube.attrs["cycle_id"] = adapter_cube.attrs["case_id"]
        adapter_cube["lead_hours"] = ("valid_time", ((adapter_cube.valid_time.values -
            adapter_cube.valid_time.values[0]) / np.timedelta64(1, "h")).astype(int))
    result, coverage = attach_monthly_thresholds(adapter_cube, baselines)
    if historical:
        result.attrs.pop("cycle_id", None)
        result = result.drop_vars("lead_hours")
        for row in coverage:
            row["case_id"] = row.pop("cycle_id")
            row.pop("lead_hours", None)
            if row["analysis_status"] == "no_joint_valid_forecast":
                row["analysis_status"] = "no_joint_valid_data"
    exact_axes(result, published)
    for name in ("wind_threshold_ms", "hs_threshold_m"):
        if not np.array_equal(result[name].values, published[name].values, equal_nan=True):
            raise ValueError("UTC-month threshold does not match the pinned publication: " + name)
    if "analysis_valid" in published:
        # Preserve any additional published support restriction.
        result["analysis_valid"] = result.analysis_valid & (published.analysis_valid == 1)
    return result, coverage


def common_context(context_id, mode, case_id, cycle_id, source_run, ds, sources, baseline_refs):
    lat, lon = ds.latitude.values, ds.longitude.values
    dy, dx = float(abs(lat[1] - lat[0])), float(abs(lon[1] - lon[0]))
    south, north = max(-90., float(lat.min() - dy / 2)), min(90., float(lat.max() + dy / 2))
    context = {
        "schema_version": "vis-diagnostics-context-1.0.0",
        "context_id": context_id, "mode": mode, "case_id": case_id, "cycle_id": cycle_id,
        "source_run_id": source_run, "source_files": sources,
        "time_window": {"start_utc": utc(ds.valid_time.values[0]),
                        "end_utc": utc(ds.valid_time.values[-1]),
                        "sample_count": ds.sizes["valid_time"], "sample_interval_hours": 3,
                        "scope": "declared_full_case_window", "timezone": "UTC"},
        "spatial_domain": {
            "bounds": [float(lon.min() - dx / 2), south, float(lon.max() + dx / 2), north],
            "bounds_order": ["west", "south", "east", "north"],
            "meaning": "represented_original_grid_cell_footprints",
            "center_bounds": [float(lon.min()), float(lat.min()), float(lon.max()), float(lat.max())]},
        "grid": {"shape": [len(lat), len(lon)], "spacing_degrees": [dy, dx],
                 "latitude_order": "ascending" if lat[1] > lat[0] else "descending",
                 "longitude_order": "ascending" if lon[1] > lon[0] else "descending",
                 "indices": "zero_based_original_source_order", "interpolation": "none"},
        "units": deepcopy(inputs_contract_units()),
        "baseline_refs": baseline_refs,
        "censoring": {"window_is_full_storm_lifecycle": "unknown",
                      "window_complete_relative_to_declared_source": True},
        "evidence_status": {"physical_inputs": "hash_verified",
                            "threshold_selection": "UTC_month_exact_grid_matches_published",
                            "official_wind_radius": "not_published",
                            "physical_causal_attribution": False},
    }
    if 'domain_covered' in ds:
        from scripts import (
            southwest_pacific_domain, pacific_rectangle_domain, south_indian_domain, indian_rectangle_domain,
            north_atlantic_domain, south_atlantic_domain, polar_g1_g2_domain, polar_global_domain,
        )
        candidates = (
            southwest_pacific_domain, pacific_rectangle_domain, south_indian_domain, indian_rectangle_domain,
            north_atlantic_domain, south_atlantic_domain, polar_g1_g2_domain, polar_global_domain,
        )
        matches = [g for g in candidates if np.array_equal(ds.latitude.values, g.LAT)
                   and np.array_equal(ds.longitude.values, g.LON)
                   and np.array_equal(ds.domain_covered.values, g.COVERED)]
        if len(matches) != 1:
            raise ValueError('Unknown or inconsistent domain coverage geometry')
        geometry = matches[0]
        np.testing.assert_array_equal(ds.latitude.values, geometry.LAT)
        np.testing.assert_array_equal(ds.longitude.values, geometry.LON)
        np.testing.assert_array_equal(ds.domain_covered.values, geometry.COVERED)
        coverage = geometry.describe()
        context['spatial_domain'].update(coverage=coverage, coverage_mask='frames.nc#domain_covered')
        context['grid']['covered_grid_cells'] = int(ds.domain_covered.values.sum())
        if coverage.get('periodic_longitude'):
            context['spatial_domain'].update(periodic_longitude=True, longitude_wrap_center=180., bounds=[0., south, 360., north])
    return context


def inputs_contract_units():
    return {"u10": "m/s", "v10": "m/s", "u10_speed": "m/s", "hs": "m",
            "wind_threshold_ms": "m/s", "hs_threshold_m": "m",
            "wind_to_deg": "degrees", "wind_from_deg": "degrees", "cell_area_km2": "km2"}


def load_history(inputs):
    audit = inputs.audit
    index = inputs.json(audit["historical"]["entry_path"])
    ref = index["references"]["catalog"]
    catalog = inputs.json(ref["path"], ref["sha256"])
    catalog_map = {}
    for event in catalog["events"]:
        for member in event["source_members"]:
            key = (member["case_id"], member["source_event_id"])
            if key in catalog_map and catalog_map[key] != event["catalog_id"]:
                raise ValueError("Ambiguous source event/catalog identity")
            catalog_map[key] = event["catalog_id"]
    associations = audit["forecast"]["association_v2"]["historical_events"]
    cases = []
    for record in audit["historical"]["cases"]:
        cid, folder = record["case_id"], ROOT / record["run_directory"]
        sources = {}
        def source(key, path):
            sources[key] = inputs.add(path)
            return path
        manifest = inputs.json(source("source_run_manifest", folder / "manifest.json"))
        for name, expected in manifest["artifacts"].items():
            inputs.add(folder / name, expected)
        cube = inputs.dataset(source("physical_cube", record["source_files"]["case_cube"]))
        published = inputs.dataset(source("published_thresholds", folder / "thresholds.nc"))
        masks = inputs.dataset(source("published_event_masks", folder / "region/event_masks.nc"))
        exact_axes(cube, masks)
        baseline_path = record["source_files"]["baseline_thresholds"]
        baseline_ref = inputs.add(baseline_path)
        refs = [baseline_ref]
        for month in record["physical_cube"]["utc_months"]:
            sources["baseline_" + str(month)] = baseline_ref
        ds, coverage = attach(inputs, cube, refs, published)
        raw_events = inputs.json(source("source_events", folder / "region/events.json"))
        identity = {row["event_id"]: catalog_map[(cid, row["event_id"])] for row in raw_events}
        events = normalized_events(raw_events, identity, associations)
        source("track_csv", record["source_files"]["track_at_era5_times"])
        track = history_track(inputs, sources["track_csv"]["path"])
        objects = inputs.json(source("source_objects", folder / "region/objects.geojson"))
        rules = inputs.json(source("source_rules", folder / "region/rules.json"))
        context = common_context("history-" + cid, "history", cid, None, record["run_id"],
                                 ds, sources, refs)
        case_associations = [a for a in associations if a["case_id"] == cid]
        context.update({
            "declared_storm_id": record["declared_storm_id"],
            "storm_candidates": sorted({sid for a in case_associations for sid in a["candidate_storm_ids"]}),
            "associated_storm_ids": sorted({sid for a in case_associations for sid in a["supported_storm_ids"]}),
            "association_v2": case_associations, "candidate_universe_complete": False,
            "event_identity_mapping": identity, "rule_version": str(rules["version"]),
            "source_rule": rules, "coverage_by_time": coverage,
            "init_time": None, "lead_hours": None,
        })
        context["evidence_status"].update(
            track="exact_source_points_only_no_interpolation",
            track_exact_frame_count=len(track["features"]),
            track_unknown_frame_count=ds.sizes["valid_time"] - len(track["features"]),
            source_track_storm_id=record["declared_storm_id"],
            other_candidate_tracks="not_overlaid_by_this_source_case_track")
        cases.append({"context": context, "ds": ds, "masks": mask_mapping(masks, identity),
                      "events": events, "track": track,
                      "objects": normalized_objects(objects, identity, ds.valid_time.values)})
    return cases


def load_forecast(inputs):
    fc = inputs.audit["forecast"]
    release_manifest = inputs.json(fc["release_manifest_path"])
    folder = (ROOT / fc["release_manifest_path"]).parent
    index = inputs.json(folder / "index.json", release_manifest["files"]["index.json"])
    sources = {}
    def entry(key, role):
        ref = index["entries"][key]
        path = folder / ref["path"]
        sources[role] = inputs.add(path, ref["sha256"])
        return path
    cycle = fc["selected_cycle"]
    prefix = "events/cycles/" + cycle + "/"
    published = inputs.dataset(entry(prefix + "event_masks.nc", "published_event_masks"))
    input_context = inputs.json(entry(prefix + "input_context.json", "input_context"))
    record = input_context["input_record"]
    sources["physical_cube"] = inputs.add(record["cube_path"], record["cube_sha256"])
    cube = inputs.dataset(record["cube_path"], record["cube_sha256"]).swap_dims({"lead_hours": "valid_time"})
    cube.attrs["cycle_id"] = cycle
    for name in ("u10", "v10", "u10_speed", "hs", "wind_valid", "wave_valid", "joint_valid"):
        if not np.array_equal(cube[name].values, published[name].values, equal_nan=True):
            raise ValueError("Forecast source/published physical values differ")
    exact_axes(cube, published)
    if not np.array_equal(cube.valid_time.values,
                          cube.init_time.values + cube.lead_hours.values.astype("timedelta64[h]")):
        raise ValueError("Forecast init/lead/valid time mismatch")
    refs = []
    needed = set(cube.valid_time.dt.month.values.tolist())
    for ref in input_context["source_refs"]:
        if ref["path"].endswith("thresholds.nc"):
            base = inputs.dataset(ref["path"], ref["sha256"])
            months = needed.intersection(base.month.values.tolist())
            if months:
                refs.append(ref)
                for month in months:
                    sources["baseline_" + str(month)] = inputs.add(ref["path"], ref["sha256"])
    ds, coverage = attach(inputs, cube, refs, published)
    raw_events = inputs.json(entry(prefix + "events.json", "source_events"))
    mapping_path = entry("matching/family_mapping.json", "source_family_mapping")
    members = inputs.json(mapping_path)["members"]
    by_version = {m["event_version_id"]: m["forecast_family_id"]
                  for m in members if m["cycle_id"] == cycle}
    identity = {e["event_version_id"]: by_version[e["event_version_id"]] for e in raw_events}
    events = normalized_events(raw_events, identity, [])
    alignment = inputs.json(entry(prefix + "track_alignment.json", "track_alignment"))
    track = {"type": "FeatureCollection", "features": []}
    for row in alignment["rows"]:
        point = row["point"]
        if point is not None:
            track["features"].append({"type": "Feature", "geometry": {
                "type": "Point", "coordinates": [point["longitude_deg_e"], point["latitude_deg_n"]]},
                "properties": dict(point, valid_time_utc=utc(row["valid_time_utc"]))})
    objects = inputs.json(entry(prefix + "objects.geojson", "source_objects"))
    sources["source_run_manifest"] = inputs.add(fc["release_manifest_path"])
    context = common_context("forecast-" + cycle, "forecast", cycle, cycle, fc["run_id"],
                             ds, sources, refs)
    context.update({
        "declared_storm_id": record.get("storm_id"),
        "storm_candidates": [record["storm_id"]] if record.get("storm_id") else [],
        "associated_storm_ids": [], "association_v2": [], "candidate_universe_complete": False,
        "event_identity_mapping": identity, "rule_version": fc["rule_version"],
        "coverage_by_time": coverage, "init_time": record["init_time_utc"],
        "lead_hours": cube.lead_hours.values.tolist(), "input_record": record,
        "source_rule": {"policy": "reuse_published_event_masks_without_redetection",
                        "rule_version": fc["rule_version"]},
    })
    context["evidence_status"].update(
        track="exact_source_points_only" if track["features"] else "unknown_no_exact_track_point",
        track_exact_frame_count=len(track["features"]),
        track_unknown_frame_count=ds.sizes["valid_time"] - len(track["features"]),
        provider_published_status=record["provider_published_status"])
    return {"context": context, "ds": ds, "masks": mask_mapping(published, identity),
            "events": events, "track": track,
            "objects": normalized_objects(objects, identity, ds.valid_time.values)}


def netcdf(path, ds):
    encoding = {}
    for name, variable in ds.data_vars.items():
        if variable.dtype.kind in "buif" and variable.size:
            encoding[name] = {"zlib": True, "complevel": 4}
            if name == "member" and variable.dims == ("event", *DIMS):
                encoding[name]["chunksizes"] = (1, 1, min(64, variable.sizes["latitude"]), min(128, variable.sizes["longitude"]))
    ds.to_netcdf(path, engine="h5netcdf", encoding=encoding)


def build(inputs=None, cases=None, extension_identity=None, extra_implementation=()):
    from .vis_diagnostics import build_diagnostics
    inputs = inputs if inputs is not None else PinnedInputs()
    cases = cases if cases is not None else load_history(inputs) + [load_forecast(inputs)]
    implementation_paths = [
        "src/member_b/vis_publish.py", "src/member_b/vis_diagnostics.py",
        "src/member_b/forecast_adapter.py", "src/member_b/forecast_events.py",
        "src/member_b/identify_events.py",
    ]
    implementation_paths += list(extra_implementation)
    implementation = [inputs.add(path) for path in implementation_paths]
    identity = {"builder_version": VERSION, "schema_version": SCHEMA,
                "baseline_manifest_sha256": BASELINE_SHA256,
                "contract_sha256": digest(inputs.contract_path),
                "sources": sorted(inputs.used.values(), key=lambda r: r["path"]),
                "implementation": implementation}
    if extension_identity is not None:
        identity['extension'] = extension_identity
    run_id = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":"),
                                      ensure_ascii=False).encode("utf-8")).hexdigest()
    release = OUTPUT / "releases" / run_id
    if release.exists():
        manifest = read(release / "manifest.json")
        if manifest["identity"] != identity:
            raise ValueError("Run id collision or changed identity")
        verify_release(release / "manifest.json")
        return release / "manifest.json"
    stage = OUTPUT / "releases" / (".pending-" + uuid.uuid4().hex)
    if not stage.resolve().is_relative_to(OUTPUT.resolve()):
        raise ValueError("Invalid staging directory")
    stage.mkdir(parents=True)
    write(stage / "contract.json", inputs.contract)
    write(stage / "input_identity.json", identity)
    for ref in implementation:
        target = safe(stage / "implementation", ref["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(inputs.snapshot_bytes(ref["path"], ref["sha256"]))
    contexts = {}
    for case in cases:
        context, ds = case["context"], case["ds"]
        context_id = context["context_id"]
        context["dataset_version"] = run_id
        destination = stage / "contexts" / context_id
        destination.mkdir(parents=True)
        result = build_diagnostics(ds, case["masks"])
        result["frames"].attrs.update(dataset_version=run_id, context_id=context_id)
        result["membership"].attrs.update(dataset_version=run_id, context_id=context_id)
        netcdf(destination / "frames.nc", result["frames"])
        netcdf(destination / "membership.nc", result["membership"])
        for name, value in [
            ("context", context), ("point_statistics", result["points"]),
            ("regional_series", result["regional_series"]), ("summary", result["summary"]),
            ("events", case["events"])]:
            write(destination / (name + ".json"), value)
        write(destination / "track.geojson", case["track"])
        write(destination / "objects.geojson", case["objects"])
        contexts[context_id] = {
            "path": "contexts/" + context_id, "mode": context["mode"],
            "case_id": context["case_id"], "cycle_id": context["cycle_id"],
            "frame_count": ds.sizes["valid_time"],
            "grid_shape": [ds.sizes["latitude"], ds.sizes["longitude"]],
            "event_family_count": len(case["masks"])}
    files = {p.relative_to(stage).as_posix(): digest(p)
             for p in sorted(stage.rglob("*")) if p.is_file()}
    manifest = {"schema_version": SCHEMA, "status": "complete", "run_id": run_id,
                "identity": identity, "files": files, "contexts": contexts,
                "publication_policy": "new_diagnostic_release_only; no_old_event_or_forecast_pointer_rewrite",
                "created_utc": datetime.now(timezone.utc).isoformat()}
    write(stage / "manifest.json", manifest)
    verify_release(stage / "manifest.json")
    for ref in inputs.used.values():
        if digest(ROOT / ref["path"]) != ref["sha256"]:
            raise ValueError("Input changed before immutable publication: " + ref["path"])
    if not release.resolve().is_relative_to(OUTPUT.resolve()):
        raise ValueError("Invalid final release directory")
    # Both absolute targets have been checked to stay within OUTPUT.
    stage.rename(release)
    candidate = {"schema_version": "vis-diagnostics-candidate-1.0.0",
                 "status": "awaiting_independent_validation", "run_id": run_id,
                 "manifest_path": (release / "manifest.json").relative_to(ROOT).as_posix(),
                 "manifest_sha256": digest(release / "manifest.json")}
    write(OUTPUT / "candidate.json", candidate)
    return release / "manifest.json"


def verify_release(path):
    path = safe(ROOT, path)
    manifest = read(path)
    if manifest.get("schema_version") != SCHEMA or manifest.get("status") != "complete":
        raise ValueError("Invalid diagnostic manifest schema/status")
    expected_id = hashlib.sha256(json.dumps(manifest["identity"], sort_keys=True,
                                separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    if manifest["run_id"] != expected_id:
        raise ValueError("Diagnostic identity hash mismatch")
    actual = {p.relative_to(path.parent).as_posix()
              for p in path.parent.rglob("*") if p.is_file()}
    if actual != set(manifest["files"]) | {"manifest.json"}:
        raise ValueError("Diagnostic release file set mismatch")
    for name, expected in manifest["files"].items():
        if digest(safe(path.parent, name)) != expected:
            raise ValueError("Diagnostic artifact changed: " + name)
    return manifest


def adopt(path, validation_path):
    path = safe(ROOT, path)
    validation_path = safe(ROOT, validation_path)
    manifest = verify_release(path)
    receipt = read(validation_path)
    if not (receipt.get("status") == "passed" and receipt.get("run_id") == manifest["run_id"]
            and receipt.get("manifest_sha256") == digest(path)
            and receipt.get("context_count") == len(manifest["contexts"])):
        raise ValueError("Independent validation receipt does not bind this complete release")
    from src.member_c.vis_reader import VisData
    reader = VisData(path, expected_manifest_sha256=digest(path))
    for context_id in manifest["contexts"]:
        reader.context(context_id)
        reader.point(context_id, 0, 0)
    pointer = {"schema_version": "vis-diagnostics-pointer-1.0.0", "status": "verified",
               "run_id": manifest["run_id"], "manifest_path": path.relative_to(ROOT).as_posix(),
               "manifest_sha256": digest(path),
               "validation": {"path": validation_path.relative_to(ROOT).as_posix(),
                              "sha256": digest(validation_path)},
               "adoption_scope": "VIS_diagnostics_only_not_existing_production_UI"}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    temporary = OUTPUT / (".latest-" + uuid.uuid4().hex + ".json")
    write(temporary, pointer)
    temporary.replace(OUTPUT / "latest.json")
    return pointer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adopt", type=Path)
    parser.add_argument("--validation", type=Path)
    args = parser.parse_args()
    if args.adopt:
        if args.validation is None:
            parser.error("--adopt requires --validation")
        result = adopt(args.adopt, args.validation)
    else:
        path = build()
        result = {"status": "built", "manifest_path": path.relative_to(ROOT).as_posix(),
                  "manifest_sha256": digest(path), "run_id": read(path)["run_id"]}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
