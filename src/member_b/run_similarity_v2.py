"""Rank holdout events against a frozen development-only similarity catalog."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

from .calibrate_similarity_v2 import (CATALOG, CONFIG, DELIVERY, FEATURES, area_by_case,
                                      distance, event_view, quality_reasons, read, source_event)
from .run_member_b import ROOT
from .threshold_modes import sha256


ASSESSMENT = ROOT / "outputs/member_B_stage2_v2/similarity_v2/development_assessment.json"
OUTPUT = ROOT / "outputs/member_B_stage2_v2/similarity_v2/holdout_rankings.json"


def publish(path: Path, value):
    if path.exists():
        if read(path) != value:
            raise ValueError(f"Ranking artifact differs; publish a new version: {path}")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def exclusion_reasons(query: dict, candidate: dict, overlap: bool) -> list[str]:
    reasons = []
    if query["sea_area_id"] != candidate["sea_area_id"]:
        reasons.append("different_sea_area_grid")
    if query["season"] != candidate["season"]:
        reasons.append("different_meteorological_season")
    if query["rule_version"] != candidate["rule_version"]:
        reasons.append("different_rule_version")
    if query["threshold_mode"] != candidate["threshold_mode"]:
        reasons.append("different_threshold_mode")
    reasons.extend(quality_reasons(candidate))
    if overlap:
        reasons.append("cross_role_duplicate_of_query")
    return reasons


def details(query: dict, candidate: dict, config: dict) -> tuple[float, dict]:
    comparison = {}
    for name, _ in FEATURES:
        q, c = query["features"][name], candidate["features"][name]
        p = config["features"][name]
        diff = c-q
        normalized = diff/p["scale"]
        comparison[name] = {"query_value": q, "candidate_value": c,
                            "candidate_minus_query": diff, "unit": p["unit"],
                            "development_scale": p["scale"], "normalized_difference": normalized,
                            "weight": p["weight"], "weighted_squared_contribution": p["weight"]*normalized**2}
    return distance(query, candidate, config["features"]), comparison


def main():
    catalog, delivery, config, assessment = (read(p) for p in (CATALOG, DELIVERY, CONFIG, ASSESSMENT))
    if (catalog["status"] != "complete" or config["catalog_json_sha256"] != sha256(CATALOG) or
            assessment["catalog_sha256"] != sha256(CATALOG) or
            config["similarity_cutoff"] is not None or
            catalog["source_delivery_sha256"] != sha256(DELIVERY)):
        raise ValueError("Frozen development calibration / v2 source mismatch")
    if config["area_by_case"] != area_by_case(delivery):
        raise ValueError("Sea area grid changed")
    cases = {c["case_id"]: c for c in catalog["cases"]}
    views = {e["catalog_id"]: event_view(e, source_event(e, cases), config["area_by_case"], cases)
             for e in catalog["events"]}
    development = [e for e in catalog["events"] if e["role"] == "development"]
    held = [e for e in catalog["events"] if e["role"] == "holdout"]
    if sorted(v["catalog_id"] for v in (views[e["catalog_id"]] for e in development) if not quality_reasons(v)) != config["development_catalog_ids"]:
        raise ValueError("Eligible development candidate pool differs from frozen calibration")
    overlap = catalog["cross_role_overlap_review"]
    overlap_by_holdout = {}
    for item in overlap:
        if item["duplicate"]:
            overlap_by_holdout.setdefault(item["holdout_source"], set()).add(item["development_source"])
    coverage = {"scope": catalog["scope"], "total_case_windows": len(delivery["cases"]),
                "development_case_windows": 6, "holdout_case_windows": 4,
                "total_independent_regional_events_within_role": len(catalog["events"]),
                "development_catalog_events": len(development),
                "eligible_development_candidates": len(config["development_catalog_ids"]),
                "holdout_catalog_events": len(held),
                "same_area_grid_ids": sorted({v["sea_area_id"] for v in views.values()}),
                "is_complete_historical_catalog": False}
    results = []
    for event in held:
        query = views[event["catalog_id"]]
        query_sources = {m["source_key"] for m in event["source_members"]}
        duplicate_dev_sources = set().union(*(overlap_by_holdout.get(k, set()) for k in query_sources))
        ranked, excluded = [], []
        for candidate_event in development:
            candidate = views[candidate_event["catalog_id"]]
            candidate_sources = {m["source_key"] for m in candidate_event["source_members"]}
            reasons = exclusion_reasons(query, candidate, bool(candidate_sources & duplicate_dev_sources))
            if reasons:
                excluded.append({"catalog_id": candidate["catalog_id"], "case_ids": candidate["case_ids"],
                                 "reasons": reasons})
            else:
                dist, comparison = details(query, candidate, config)
                ranked.append({"catalog_id": candidate["catalog_id"], "case_ids": candidate["case_ids"],
                               "storm_ids": candidate["storm_ids"], "distance": dist,
                               "feature_comparison": comparison,
                               "candidate_quality_caveats": [key for key in ("spatial_boundary_touched", "invalid_boundary_touched") if candidate[key]],
                               "association_status": candidate["association_status"]})
        ranked.sort(key=lambda c: (c["distance"], c["catalog_id"]))
        for rank, item in enumerate(ranked, 1):
            item["rank"] = rank
        reasons = dict(Counter(reason for row in excluded for reason in row["reasons"]))
        results.append({"query_catalog_id": query["catalog_id"], "query_case_ids": query["case_ids"],
                        "query_storm_ids": query["storm_ids"], "query_season": query["season"],
                        "query_sea_area_id": query["sea_area_id"], "query_feature_values": query["features"],
                        "query_quality_reasons": quality_reasons(query),
                        "query_quality_caveats": [key for key in ("spatial_boundary_touched", "invalid_boundary_touched") if query[key]],
                        "independent_holdout_evidence": not bool(duplicate_dev_sources),
                        "overlapping_development_sources": sorted(duplicate_dev_sources),
                        "candidate_count_before_filter": len(development),
                        "eligible_candidate_count": len(ranked), "excluded_candidate_count": len(excluded),
                        "exclusion_reason_counts": reasons, "excluded_candidates": excluded,
                        "ranked_candidates": ranked,
                        "empty_reason": None if ranked else "no_development_candidate_after_area_season_rule_quality_and_overlap_filters",
                        "result_label": "nearest archived cases" if ranked else "no eligible archived case",
                        "similarity_cutoff": None, "sufficiently_similar": None,
                        "interpretation": "Distance ranks only eligible archived development events; it is not a probability or validated enough-similar judgment."})
    result = {"status": "complete", "ranking_version": config["version"],
              "source_catalog_sha256": sha256(CATALOG), "calibration_sha256": sha256(CONFIG),
              "development_assessment_sha256": sha256(ASSESSMENT),
              "holdout_query_count": len(results), "empty_result_count": sum(not r["ranked_candidates"] for r in results),
              "nonindependent_holdout_query_count": sum(not r["independent_holdout_evidence"] for r in results),
              "catalog_coverage": coverage, "results": results}
    publish(OUTPUT, result)
    return result


if __name__ == "__main__":
    output = main()
    print(f"Ranked {output['holdout_query_count']} holdout events; empty={output['empty_result_count']}; overlap={output['nonindependent_holdout_query_count']}")
