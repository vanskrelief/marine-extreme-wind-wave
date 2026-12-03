"""Summarize v2 event identity checks without altering the published catalog."""

from __future__ import annotations

import json
from pathlib import Path

import xarray as xr

from .build_event_catalog import event_cells, overlap_evidence
from .run_member_b import ROOT
from .threshold_modes import sha256


CATALOG = ROOT / "outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json"
OUTPUT = ROOT / "outputs/member_B_stage2_v2/event_catalog/v2_r01/identity_review.json"


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    catalog = read(CATALOG)
    by_case = {case["case_id"]: case for case in catalog["cases"]}
    sources = {}
    for event in catalog["events"]:
        for member in event["source_members"]:
            sources[member["source_key"]] = (event, member)
    def candidate(key: str):
        event, member = sources[key]
        case = by_case[member["case_id"]]
        mask_path = ROOT / case["run_directory"] / "region/event_masks.nc"
        with xr.open_dataset(mask_path, engine="h5netcdf") as mask:
            cells = event_cells(mask, member["source_event_id"])
        return {"rule_version": event["rule_version"], "threshold_mode": event["threshold_mode"],
                "baseline_id": event["baseline_id"], "cells": cells}
    dedup = []
    for event in catalog["events"]:
        members = event["source_members"]
        if len(members) > 1:
            for i, a in enumerate(members):
                for b in members[i+1:]:
                    evidence = overlap_evidence(candidate(a["source_key"]), candidate(b["source_key"]))
                    if evidence is None or not evidence["duplicate"]:
                        raise ValueError("Published duplicate group failed its own rule")
                    dedup.append({"catalog_id": event["catalog_id"], "left_source": a["source_key"],
                                  "right_source": b["source_key"], **evidence})
    cross = catalog["cross_role_overlap_review"]
    affected_holdout = sorted({item["holdout_source"] for item in cross if item["duplicate"]})
    for item in cross:
        observed = overlap_evidence(candidate(item["development_source"]), candidate(item["holdout_source"]))
        if observed != {k: v for k, v in item.items() if k not in ("development_source", "holdout_source")}:
            raise ValueError("Cross-role evidence differs from published catalog")
    holdout_sources = [member["source_key"] for event in catalog["events"] if event["role"] == "holdout"
                       for member in event["source_members"]]
    if not set(affected_holdout).issubset(holdout_sources):
        raise ValueError("Cross-role overlap is not a holdout source")
    truncated = [{"case_id": e["canonical_case_id"], "catalog_id": e["catalog_id"],
                  "left": e["left_time_censored"], "right": e["right_time_censored"]}
                 for e in catalog["events"] if e["left_time_censored"] or e["right_time_censored"]]
    unknown = [{"case_id": e["canonical_case_id"], "catalog_id": e["catalog_id"]}
               for e in catalog["events"] if e["association_status"] == "unknown"]
    point = catalog["fixed_point_events"]
    if any(p["source_event_id"] in {m["source_event_id"] for e in catalog["events"] for m in e["source_members"]}
           for p in point):
        raise ValueError("Fixed point event shares a regional source ID")
    report = {"status": "verified_with_holdout_overlap_caveat", "catalog_sha256": sha256(CATALOG),
              "duplicate_pairs": dedup, "duplicate_pair_count": len(dedup),
              "possible_duplicate_pairs": catalog["possible_duplicate_pairs"],
              "cross_role_overlap_pairs": cross, "holdout_overlapping_development_sources": affected_holdout,
              "holdout_regional_source_count": len(holdout_sources),
              "holdout_regional_sources_without_development_overlap": len(holdout_sources)-len(affected_holdout),
              "holdout_independence_note": "NANMADOL shares three regional event cell-time families with development MUIFA; do not count those sources as independent holdout evidence or tune using holdout outputs.",
              "truncated_regional_events": truncated, "association_unknown_regional_events": unknown,
              "fixed_point_events": point, "identity_note": "Fixed-point detections have separate IDs and remain outside the independent regional catalog.",
              "old_artifacts_preserved": catalog["old_artifact_sha256"]}
    if OUTPUT.exists() and read(OUTPUT) != report:
        raise ValueError("Published review differs; use a new revision")
    if not OUTPUT.exists():
        OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    report = main()
    print(f"{report['duplicate_pair_count']} duplicate pairs; {len(report['holdout_overlapping_development_sources'])} holdout sources overlap development; {len(report['truncated_regional_events'])} truncated; {len(report['association_unknown_regional_events'])} unknown")
