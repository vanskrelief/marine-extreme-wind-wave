"""VIS-00: inspect frozen inputs; never publish or alter scientific results.

Run from the project root with .venv-wind/Scripts/python.exe. All numbers below
are audit probes of existing arrays, not VIS-01 diagnostic products.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
import xarray as xr

from src.member_b.threshold_modes import sha256
from src.member_b.stage3_handoff_reader import Handoff
from src.member_c.stage2_v2_reader import DEFAULT_INDEX, load_stage2_v2


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class Sources:
    def __init__(self):
        self.rows = {}

    def add(self, path, role, expected=None):
        path = (ROOT / path).resolve()
        if not path.is_relative_to(ROOT):
            raise ValueError(f"Source escapes project: {path}")
        rel = path.relative_to(ROOT).as_posix()
        actual = sha256(path)
        if expected and actual != expected:
            raise ValueError(f"Source hash mismatch: {rel}")
        old = self.rows.get(rel)
        if old and old["sha256"] != actual:
            raise ValueError(f"Source changed during audit: {rel}")
        self.rows[rel] = {"path": rel, "sha256": actual, "role": role}
        return path


def loaded(path):
    with xr.open_dataset(path, engine="h5netcdf") as opened:
        return opened.load()


def grid_point(ds, indices):
    t, y, x = (int(i) for i in indices)
    return {"frame_index": t,
            "valid_time_utc": str(ds.valid_time.values[t].astype("datetime64[s]")) + "Z",
            "latitude_index": y, "longitude_index": x,
            "latitude": float(ds.latitude.values[y]), "longitude": float(ds.longitude.values[x])}


def first_point(ds, mask):
    hits = np.argwhere(mask)
    return grid_point(ds, hits[0]) if len(hits) else None


def inspect_cube(ds):
    if "lead_hours" in ds.dims:
        ds = ds.swap_dims({"lead_hours": "valid_time"})
    required = ("u10", "v10", "u10_speed", "hs", "wind_valid", "wave_valid", "joint_valid")
    if any(k not in ds for k in required):
        raise ValueError("Physical cube missing fields")
    times = ds.valid_time.values.astype("datetime64[ns]")
    steps = np.diff(times).astype("timedelta64[s]").astype(int) / 3600
    if not (len(times) and np.all(steps == 3)):
        raise ValueError("Physical cube is not consecutive 3-hour samples")
    wind = np.isfinite(ds.u10.values) & np.isfinite(ds.v10.values)
    wave = np.isfinite(ds.hs.values)
    joint = wind & wave
    for name, expected in (("wind_valid", wind), ("wave_valid", wave), ("joint_valid", joint)):
        if not np.array_equal(ds[name].values, expected.astype("uint8")):
            raise ValueError(f"Invalid mask: {name}")
    recomputed = np.hypot(ds.u10.values, ds.v10.values)
    if not np.allclose(ds.u10_speed.values, recomputed, equal_nan=True, rtol=1e-6, atol=1e-7):
        raise ValueError("u10_speed differs from hypot(u10,v10)")
    valid_error = np.abs(ds.u10_speed.values - recomputed)[wind]
    result = {
        "dimensions": dict(ds.sizes),
        "variables": {name: {"dimensions": list(ds[name].dims), "dtype": str(ds[name].dtype),
                             "units": ds[name].attrs.get("units")} for name in ds.data_vars},
        "latitude_centres": [float(ds.latitude.min()), float(ds.latitude.max())],
        "longitude_centres": [float(ds.longitude.min()), float(ds.longitude.max())],
        "grid_spacing_degrees": {name: sorted(set(np.abs(np.diff(ds[name].values)).tolist()))
                                 for name in ("latitude", "longitude")},
        "start_utc": str(times[0].astype("datetime64[s]")) + "Z",
        "end_utc": str(times[-1].astype("datetime64[s]")) + "Z",
        "sample_count": len(times), "step_hours": sorted(set(steps.tolist())),
        "utc_months": sorted(set(pd.DatetimeIndex(times).month.tolist())),
        "speed_hypot_max_abs_error_ms": float(valid_error.max()) if valid_error.size else None,
        "speed_matches_components": True, "physical_masks_match_finite_values": True,
        "wind_valid_samples": int(wind.sum()), "wave_valid_samples": int(wave.sum()),
        "joint_valid_samples": int(joint.sum()), "all_grid_time_samples": int(wind.size),
        "wind_valid_cells_per_frame": sorted(set(wind.sum(axis=(1, 2)).tolist())),
        "wave_valid_cells_per_frame": sorted(set(wave.sum(axis=(1, 2)).tolist())),
        "joint_valid_cells_per_frame": sorted(set(joint.sum(axis=(1, 2)).tolist())),
        "example_points": {"valid_wind_and_wave": first_point(ds, joint),
                           "wind_without_wave": first_point(ds, wind & ~wave),
                           "missing_wind": first_point(ds, ~wind)},
    }
    if "wind_threshold_ms" in ds and "hs_threshold_m" in ds:
        usable = joint & np.isfinite(ds.wind_threshold_ms.values) & np.isfinite(ds.hs_threshold_m.values)
        result.update(analysis_valid_samples=int(usable.sum()),
                      joint_threshold_missing_samples=int((joint & ~usable).sum()),
                      analysis_valid_cells_per_frame=sorted(set(usable.sum(axis=(1, 2)).tolist())))
        result["example_points"]["joint_valid_missing_threshold"] = first_point(ds, joint & ~usable)
        if "analysis_valid" in ds and not np.array_equal(ds.analysis_valid.values, usable.astype("uint8")):
            raise ValueError("analysis_valid differs from physical and threshold validity")
        joint_exceed = usable & (ds.u10_speed.values >= ds.wind_threshold_ms.values) & (ds.hs.values >= ds.hs_threshold_m.values)
        result["joint_exceedance_samples_audit_probe"] = int(joint_exceed.sum())
        result["example_points"]["simultaneous_exceedance"] = first_point(ds, joint_exceed)
    return result


def inspect_history(sources):
    sources.add(DEFAULT_INDEX, "historical_page_entry")
    history = load_stage2_v2()
    for name, ref in history.index["references"].items():
        sources.add(ref["path"], f"historical_entry_reference:{name}", ref["sha256"])
    cases = []
    for case in history.cases:
        case_id = case["case_id"]
        delivery = next(c for c in history.delivery["cases"] if c["case_id"] == case_id)
        source = history.load_source_run(case_id)
        folder = source.run_dir
        sources.add(folder / "manifest.json", f"history_run:{case_id}", case["run_manifest_sha256"])
        for relative, expected in source.manifest["artifacts"].items():
            sources.add(folder / relative, f"history_run_artifact:{case_id}", expected)
        paths = {}
        for key, hash_key in (("case_cube", "case_cube_sha256"), ("track_at_era5_times", "track_sha256"),
                              ("baseline_thresholds", "baseline_sha256"), ("case_manifest", "case_manifest_sha256")):
            paths[key] = sources.add(delivery[key], f"history_{key}:{case_id}", delivery[hash_key])
        cube, base = loaded(paths["case_cube"]), loaded(paths["baseline_thresholds"])
        thresholds = loaded(folder / "thresholds.nc")
        # Independently verify the published time-dependent thresholds against
        # the source baseline using UTC valid-time months and exact coordinates.
        for name in ("wind_threshold_ms", "hs_threshold_m"):
            aligned = base[name].sel(latitude=cube.latitude, longitude=cube.longitude)
            selected = aligned.sel(month=cube.valid_time.dt.month).drop_vars("month").transpose(*cube.u10_speed.dims)
            actual = thresholds[name].transpose(*cube.u10_speed.dims)
            if not np.array_equal(selected.values, actual.values, equal_nan=True):
                raise ValueError(f"Published monthly threshold mismatch: {case_id}/{name}")
        merged = xr.merge([cube, thresholds], compat="no_conflicts")
        physical = inspect_cube(merged)
        masks = loaded(folder / "region/event_masks.nc")
        for axis in ("valid_time", "latitude", "longitude"):
            if not np.array_equal(masks[axis].values, cube[axis].values):
                raise ValueError(f"Event mask coordinate mismatch: {case_id}/{axis}")
        track = pd.read_csv(paths["track_at_era5_times"], dtype={"storm_id": str})
        events = [{k: e.get(k) for k in ("event_id", "storm_id", "association", "start_utc", "end_utc",
                  "left_time_censored", "right_time_censored", "spatial_boundary_touched", "invalid_boundary_touched")}
                  for e in source.events]
        demo = merged.sel(latitude=27., longitude=125.)
        cross_month_rows = []
        for i in range(1, len(cube.valid_time)):
            if cube.valid_time.dt.month.values[i] != cube.valid_time.dt.month.values[i-1]:
                for j in (i-1, i):
                    cross_month_rows.append({"valid_time_utc": str(cube.valid_time.values[j].astype("datetime64[s]"))+"Z",
                                             "utc_month": int(cube.valid_time.dt.month.values[j]),
                                             "latitude": 27., "longitude": 125.,
                                             "wind_threshold_ms": float(demo.wind_threshold_ms.values[j]),
                                             "hs_threshold_m": float(demo.hs_threshold_m.values[j])})
        cases.append({"case_id": case_id, "declared_storm_id": delivery["storm_id"],
                      "run_id": case["run_id"], "run_directory": case["run_directory"],
                      "role": case["role"], "source_files": {k: str(p.relative_to(ROOT).as_posix()) for k,p in paths.items()},
                      "physical_cube": physical, "baseline_id": delivery["baseline_id"],
                      "baseline_months": base.month.values.tolist(),
                      "baseline_reference_period": [base.attrs.get("reference_start"),base.attrs.get("reference_end")],
                      "threshold_utc_month_selection_matches_published": True,
                      "cross_month_same_point_evidence": cross_month_rows,
                      "demonstration_point_27N_125E": {"latitude": 27., "longitude": 125.,
                          "wind_valid_samples": int(demo.wind_valid.sum()),
                          "wave_valid_samples": int(demo.wave_valid.sum()),
                          "analysis_valid_samples": int((np.isfinite(demo.wind_threshold_ms) &
                                                          np.isfinite(demo.hs_threshold_m) & (demo.joint_valid == 1)).sum())},
                      "case_metadata_coverage": case["coverage"],
                      "source_event_count": len(source.events), "source_events": events,
                      "event_mask_variables": list(masks.data_vars),
                      "event_number_mapping": json.loads(masks.attrs.get("event_number_mapping", "{}")),
                      "track_columns": list(track.columns),
                      "track_agency": delivery.get("track_agency"),
                      "track_quality_status": delivery.get("track_quality_status"),
                      "track_finite_positions": int((np.isfinite(track.latitude)&np.isfinite(track.longitude)).sum()),
                      "notes": ["Case label and declared storm ID are source metadata, not causal attribution.",
                                "Case window is not guaranteed to cover the full cyclone lifecycle.",
                                "Missing wave does not independently establish a land/ocean classification."]})
    return {"entry_path": DEFAULT_INDEX.relative_to(ROOT).as_posix(),
            "case_count": len(cases), "catalog_independent_family_count": len(history.events),
            "source_event_count_before_catalog_deduplication": sum(c["source_event_count"] for c in cases),
            "loader_verification": "load_stage2_v2 plus load_source_run(verify=True) for every case; all artifacts checked",
            "cases": cases}


def inspect_forecast(sources):
    pointer_path = sources.add("config/forecast_active_source.json", "forecast_active_pointer_at_audit")
    pointer_hash = sha256(pointer_path)
    pointer = read(pointer_path)
    contract_path = sources.add(pointer["contract_path"], "forecast_display_contract", pointer["contract_sha256"])
    contract = read(contract_path)
    entry = sources.add(contract["source"]["entry"], "forecast_release_manifest", contract["source"]["manifest_sha256"])
    handoff = Handoff(entry)  # verifies every release file, index and section identity
    sources.add(handoff.root / "index.json", "forecast_release_index", handoff.files["index.json"])
    cycle = contract["source"]["cycles"][-1]
    local = {}
    for key, ref in handoff.index["entries"].items():
        if f"events/cycles/{cycle}/" in key:
            local[key.rsplit("/", 1)[-1]] = sources.add(handoff.root / ref["path"], f"forecast_cycle_artifact:{cycle}", ref["sha256"])
    context = read(local["input_context.json"])
    for ref in context["source_refs"]:
        sources.add(ref["path"], f"forecast_cycle_source:{cycle}", ref["sha256"])
    package_ref = context["input_package_ref"]
    sources.add(package_ref["path"], "forecast_input_package", package_ref["sha256"])
    record = context["input_record"]
    raw_manifest = read(ROOT / record["manifest_path"])
    for ref in raw_manifest["files"]:
        sources.add(ref["path"], f"forecast_raw_grib:{cycle}", ref["sha256"])
    cube = loaded(local["event_masks.nc"])
    physical = inspect_cube(cube)
    archived_cube = loaded(ROOT / record["cube_path"]).swap_dims({"lead_hours": "valid_time"})
    for name in ("u10", "v10", "u10_speed", "hs", "wind_valid", "wave_valid", "joint_valid"):
        if not np.array_equal(cube[name].values, archived_cube[name].values, equal_nan=True):
            raise ValueError(f"Published physical field differs from original forecast cube: {name}")
    if not np.array_equal(cube.valid_time.values,
                          cube.init_time.values + cube.lead_hours.values.astype("timedelta64[h]")):
        raise ValueError("Forecast valid_time != init_time + lead_hours")
    association = pointer.get("typhoon_association_v2")
    association_summary = None
    if association:
        manifest_path = sources.add(association["manifest_path"], "typhoon_association_manifest", association["manifest_sha256"])
        manifest = read(manifest_path)
        for name, expected in manifest["files"].items():
            sources.add(manifest_path.parent / name, "typhoon_association_artifact", expected)
        for ref in manifest["identity"]["source_refs"]:
            if "track" in ref["path"]:
                sources.add(ref["path"], "typhoon_track_original_source", ref["sha256"])
        association_events = read(manifest_path.parent / "historical/events.json")
        association_summary = {"run_id": manifest["run_id"],
                               "forecast_run_id": manifest["identity"]["forecast_run_id"],
                               "candidate_universe_complete": manifest["identity"]["parameters"]["candidate_universe_complete"],
                               "physical_causal_attribution": False,
                               "historical_events": [{k: row[k] for k in (
                                   "catalog_id", "case_id", "source_event_id", "association_status",
                                   "candidate_storm_ids", "supported_storm_ids", "candidate_coverage")}
                                   for row in association_events],
                               "interpretation": "Source-case label, old association and v2 supported storm IDs are distinct; no global candidate completeness or causal attribution is asserted."}
    return {"run_id": contract["source"]["run_id"], "contract_path": pointer["contract_path"],
            "release_manifest_path": contract["source"]["entry"],
            "cycle_count_in_release": len(contract["source"]["cycles"]), "selected_cycle": cycle,
            "input_record": record, "physical_cube": physical,
            "coverage_by_time": context["coverage_by_time"],
            "source_event_count": len(read(local["events.json"])),
            "rule_version": cube.attrs.get("rule_version"),
            "event_number_mapping": json.loads(cube.attrs.get("event_number_mapping", "{}")),
            "event_masks_path": local["event_masks.nc"].relative_to(ROOT).as_posix(),
            "raw_field_files_checked": len(raw_manifest["files"]),
            "published_physical_values_identical_to_archived_cube": True,
            "entire_release_files_checked": len(handoff.files),
            "entire_release_verification": "Handoff verifies all listed files, exact file set, index, source_map and section identities; the pinned release manifest transitively binds older cycles.",
            "association_v2": association_summary,
            "active_pointer_unchanged_during_forecast_audit": sha256(pointer_path) == pointer_hash,
            "notes": ["Selected forecast has no declared cyclone ID/path evidence; do not fabricate an associated storm.",
                      "Read-only audit keeps the old immutable release pinned if automatic production advances."]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "outputs/vis_00_baseline/data_audit.json")
    args = parser.parse_args()
    sources = Sources()
    result = {"schema_version": "vis-00-data-audit-v1", "status": "passed",
              "created_utc": datetime.now(timezone.utc).isoformat(),
              "purpose": "VIS-00 read-only input inventory, not VIS-01 diagnostics",
              "historical": inspect_history(sources), "forecast": inspect_forecast(sources),
              "expanded_pilot": read(sources.add("config/member_a_expanded_forecast_pilot_v1.json", "isolated_expanded_pilot_scope")),
              "source_files": sorted(sources.rows.values(), key=lambda r: r["path"])}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "historical_cases": result["historical"]["case_count"],
                      "selected_forecast_cycle": result["forecast"]["selected_cycle"],
                      "source_files": len(result["source_files"]), "output": str(args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
