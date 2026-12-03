"""Publish a C-owned, hash-pinned entry point for B's separate v2 artifacts."""

from __future__ import annotations

import json
from pathlib import Path

from src.member_b.run_member_b import ROOT
from src.member_b.threshold_modes import sha256


OUT = ROOT / "outputs/member_C_stage2_v2/handoff_v2_r02/index.json"
SOURCES = {
    "catalog": "outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json",
    "identity_review": "outputs/member_B_stage2_v2/event_catalog/v2_r01/identity_review.json",
    "delivery": "data/processed/era5/candidate_cases/stage2_v2/delivery_catalog_v2.json",
    "run_index": "outputs/member_B_stage2_v2/run_index.json",
    "similarity_config": "config/member_b_similarity_v2.json",
    "similarity_assessment": "outputs/member_B_stage2_v2/similarity_v2/development_assessment.json",
    "holdout_rankings": "outputs/member_B_stage2_v2/similarity_v2/holdout_rankings.json",
    "sensitivity": "outputs/member_B_stage2_v2/sensitivity_v1/results.json",
    "peak_percentiles": "outputs/member_B_stage2_v2/peak_percentiles_v1/events.json",
}


def build():
    refs = {}
    for name, relative in SOURCES.items():
        path = ROOT / relative
        if not path.is_file():
            raise FileNotFoundError(path)
        refs[name] = {"path": relative, "sha256": sha256(path)}
    catalog = json.loads((ROOT / SOURCES["catalog"]).read_text(encoding="utf-8"))
    rankings = json.loads((ROOT / SOURCES["holdout_rankings"]).read_text(encoding="utf-8"))
    if catalog["status"] != "complete" or rankings["status"] != "complete":
        raise ValueError("B v2 artifacts incomplete")
    index = {"status": "complete", "handoff_schema_version": "2.1",
             "scope": "10 selected case windows; not a historical census",
             "catalog_event_count": len(catalog["events"]),
             "case_count": len(catalog["cases"]),
             "holdout_query_count": len(rankings["results"]), "references": refs}
    if OUT.exists():
        if json.loads(OUT.read_text(encoding="utf-8")) != index:
            raise ValueError("Published C handoff differs; create a new version")
    else:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(index, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return index


if __name__ == "__main__":
    print(f"Published {build()['case_count']} cases")
