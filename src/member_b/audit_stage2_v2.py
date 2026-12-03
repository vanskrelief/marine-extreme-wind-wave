"""Verify frozen-rule v2 runs and publish an independent regional event catalog."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import xarray as xr

from .build_event_catalog import (case_coverage, canonical_candidate,
                                  cell_fingerprint, event_cells, group_candidates,
                                  overlap_evidence)
from .run_member_b import ROOT, verify_run
from .threshold_modes import sha256


DELIVERY = ROOT / "data/processed/era5/candidate_cases/stage2_v2/delivery_catalog_v2.json"
INDEX = ROOT / "outputs/member_B_stage2_v2/run_index.json"
PLAN = ROOT / "config/member_b_stage2_v2/run_plan.json"
OUTPUT = ROOT / "outputs/member_B_stage2_v2/event_catalog/v2_r01"
OLD = [ROOT / "outputs/member_B_stage2/handoff_v1/manifest.json",
       ROOT / "outputs/member_B_stage2/event_catalog/v1_r02/catalog.json"]


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def publish(path: Path, data: dict):
    if path.exists():
        if read(path) != data:
            raise ValueError(f"Published artifact differs; use a new revision: {path}")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main() -> dict:
    delivery, index, plan = read(DELIVERY), read(INDEX), read(PLAN)
    if index["status"] != "complete" or index["run_plan_sha256"] != sha256(PLAN):
        raise ValueError("v2 run index/plan mismatch")
    if plan["delivery_catalog_sha256"] != sha256(DELIVERY):
        raise ValueError("v2 A delivery changed")
    if {c["case_id"] for c in delivery["cases"]} != {c["case_id"] for c in index["cases"]}:
        raise ValueError("Case set mismatch")
    if len(index["cases"]) != 10 or sum(c["role"] == "development" for c in index["cases"]) != 6 or sum(c["role"] == "holdout" for c in index["cases"]) != 4:
        raise ValueError("Frozen development/holdout split mismatch")
    if {c["case_id"]: c["role"] for c in delivery["cases"]} != {c["case_id"]: c["role"] for c in index["cases"]}:
        raise ValueError("Case role mismatch")
    old_hashes = {p.relative_to(ROOT).as_posix(): sha256(p) for p in OLD}
    cover = {case["case_id"]: case_coverage(case) for case in delivery["cases"]}
    by_delivery = {case["case_id"]: case for case in delivery["cases"]}
    candidates, point_events, cases = [], [], []
    for entry in index["cases"]:
        case_id, role = entry["case_id"], entry["role"]
        folder = (ROOT / entry["run_directory"]).resolve()
        if not folder.is_relative_to(ROOT.resolve()):
            raise ValueError("Run path outside workspace")
        manifest = verify_run(folder)
        if manifest["run_id"] != entry["run_id"]:
            raise ValueError(f"Run ID mismatch: {case_id}")
        if entry.get("run_manifest_sha256") and sha256(folder / "manifest.json") != entry["run_manifest_sha256"]:
            raise ValueError(f"Run manifest mismatch: {case_id}")
        source = by_delivery[case_id]
        identity = manifest["identity"]
        if (identity["configuration"]["case_id"] != case_id or
                identity["configuration"]["storm_id"] != source["storm_id"] or
                identity["configuration"]["input"] != source["case_cube_sha256"] or
                identity["configuration"]["track_input"] != source["track_sha256"] or
                identity["thresholds"]["baseline_id"] != source["baseline_id"] or
                manifest["rule_version"] != "0.1" or manifest["algorithm_version"] != "0.3.0"):
            raise ValueError(f"Run identity mismatch: {case_id}")
        region, points = read(folder / "region/events.json"), read(folder / "point/point_events.json")
        if len({e["event_id"] for e in region}) != len(region) or len({e["event_id"] for e in points}) != len(points):
            raise ValueError(f"Duplicate source event ID: {case_id}")
        if {e["event_id"] for e in region} & {e["event_id"] for e in points}:
            raise ValueError(f"Region and point identities overlap: {case_id}")
        for event in points:
            if event["event_type"] != "fixed_point_compound" or event["run_id"] != entry["run_id"]:
                raise ValueError(f"Point identity mismatch: {case_id}")
            if (event["left_time_censored"] != (event["start_utc"] == cover[case_id]["analysis_start_utc"]) or
                    event["right_time_censored"] != (event["end_utc"] == cover[case_id]["analysis_end_utc"])):
                raise ValueError(f"Point truncation mismatch: {case_id}")
            point_events.append({"case_id": case_id, "role": role, "source_run_id": entry["run_id"],
                                 "source_event_id": event["event_id"], "event_type": event["event_type"],
                                 "latitude": event["latitude"], "longitude": event["longitude"],
                                 "start_utc": event["start_utc"], "end_utc": event["end_utc"],
                                 "left_time_censored": event["left_time_censored"],
                                 "right_time_censored": event["right_time_censored"]})
        with xr.open_dataset(folder / "region/event_masks.nc", engine="h5netcdf") as mask:
            for event in region:
                if (event["event_type"] != "regional_compound_family" or
                        event["storm_id"] != source["storm_id"] or event["run_id"] != entry["run_id"] or
                        event["threshold_mode"] != "climatology_p95"):
                    raise ValueError(f"Regional identity mismatch: {case_id}")
                if (event["left_time_censored"] != (event["start_utc"] == cover[case_id]["analysis_start_utc"]) or
                        event["right_time_censored"] != (event["end_utc"] == cover[case_id]["analysis_end_utc"])):
                    raise ValueError(f"Regional truncation mismatch: {case_id}")
                cells = event_cells(mask, event["event_id"])
                candidate = {"case_id": case_id, "role": role, "source_run_id": entry["run_id"],
                             "source_event_id": event["event_id"],
                             "source_key": f"{case_id}:{entry['run_id']}:{event['event_id']}",
                             "storm_id": source["storm_id"], "rule_version": event["rule_version"],
                             "threshold_mode": event["threshold_mode"], "baseline_id": source["baseline_id"],
                             "start_utc": event["start_utc"], "end_utc": event["end_utc"],
                             "sampled_span_hours": event["sampled_span_hours"],
                             "left_time_censored": event["left_time_censored"],
                             "right_time_censored": event["right_time_censored"],
                             "spatial_boundary_touched": event["spatial_boundary_touched"],
                             "association_status": event["association"], "cells": cells,
                             "event": event}
                candidate["cell_fingerprint"] = cell_fingerprint(candidate)
                candidates.append(candidate)
        cases.append({"case_id": case_id, "role": role, "source_version": entry["source_version"],
                      "run_id": entry["run_id"], "run_directory": entry["run_directory"],
                      "run_manifest_sha256": sha256(folder / "manifest.json"),
                      "regional_event_count": len(region), "fixed_point_event_count": len(points),
                      "association_unknown_count": sum(e["association"] == "unknown" for e in region),
                      "regional_truncated_count": sum(e["left_time_censored"] or e["right_time_censored"] for e in region),
                      "fixed_point_truncated_count": sum(e["left_time_censored"] or e["right_time_censored"] for e in points),
                      "coverage": cover[case_id]})
    groups, possible = [], []
    for role in ("development", "holdout"):
        role_groups, role_possible = group_candidates([c for c in candidates if c["role"] == role])
        groups.extend(role_groups)
        possible.extend({"role": role, **item} for item in role_possible)
    cross_role = []
    dev = [c for c in candidates if c["role"] == "development"]
    held = [c for c in candidates if c["role"] == "holdout"]
    for a in dev:
        for b in held:
            evidence = overlap_evidence(a, b)
            if evidence:
                cross_role.append({"development_source": a["source_key"], "holdout_source": b["source_key"], **evidence})
    events = []
    for group in groups:
        selected = canonical_candidate(group)
        event = selected["event"]
        fingerprint = selected["cell_fingerprint"]
        catalog_id = f"WWF-{pd.Timestamp(selected['start_utc']).year}-{fingerprint[:16]}"
        events.append({"catalog_id": catalog_id, "role": selected["role"],
                       "identity_sha256": fingerprint, "canonical_case_id": selected["case_id"],
                       "canonical_source_run_id": selected["source_run_id"],
                       "canonical_source_event_id": selected["source_event_id"],
                       "source_members": [{"case_id": c["case_id"], "source_run_id": c["source_run_id"],
                                           "source_event_id": c["source_event_id"], "source_key": c["source_key"],
                                           "left_time_censored": c["left_time_censored"],
                                           "right_time_censored": c["right_time_censored"],
                                           "association_status": c["association_status"]}
                                          for c in sorted(group, key=lambda c: c["source_key"])],
                       "duplicate_source_count": len(group)-1, "storm_ids": sorted({c["storm_id"] for c in group}),
                       "baseline_id": selected["baseline_id"], "threshold_mode": selected["threshold_mode"],
                       "rule_version": selected["rule_version"], "start_utc": event["start_utc"],
                       "end_utc": event["end_utc"], "association_status": event["association"],
                       "left_time_censored": event["left_time_censored"],
                       "right_time_censored": event["right_time_censored"],
                       "spatial_boundary_touched": event["spatial_boundary_touched"],
                       "wind_peak": event["wind_peak"], "wave_peak": event["wave_peak"],
                       "maximum_instant_area_km2": event["maximum_instant_area_km2"]})
    events.sort(key=lambda e: (e["start_utc"], e["catalog_id"]))
    if len({e["catalog_id"] for e in events}) != len(events):
        raise ValueError("Catalog ID collision")
    if old_hashes != {p.relative_to(ROOT).as_posix(): sha256(p) for p in OLD}:
        raise ValueError("Old version changed")
    result = {"status": "complete", "version": "stage2-v2-r01", "scope": "10 selected case windows; not a historical census",
              "development_case_count": 6, "holdout_case_count": 4,
              "holdout_policy": "frozen v0.1 rule; holdout outputs excluded from tuning; dedup kept within role",
              "regional_event_count": len(candidates), "independent_regional_event_count": len(events),
              "duplicate_source_count": len(candidates)-len(events),
              "fixed_point_event_count": len(point_events),
              "dedup_rule": {"minimum_shared_utc_times": 3, "minimum_smaller_event_cell_time_containment": 0.8,
                             "same_rule_threshold_baseline_required": True, "grouping": "complete_link"},
              "source_delivery_sha256": sha256(DELIVERY), "source_run_index_sha256": sha256(INDEX),
              "source_plan_sha256": sha256(PLAN), "old_artifact_sha256": old_hashes,
              "cases": cases, "events": events, "fixed_point_events": point_events,
              "possible_duplicate_pairs": possible, "cross_role_overlap_review": cross_role,
              "builder_sha256": sha256(Path(__file__))}
    publish(OUTPUT / "catalog.json", result)
    return result


if __name__ == "__main__":
    result = main()
    print(f"{result['regional_event_count']} regional sources -> {result['independent_regional_event_count']} catalog events; {result['fixed_point_event_count']} separate fixed-point events")
