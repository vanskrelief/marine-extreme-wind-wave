"""Read-only, hash-checked entry to the expanded Stage 2 event catalog."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from src.member_b.run_member_b import ROOT
from src.member_b.threshold_modes import sha256
from src.member_c.page_reader import DashboardData, load_bundle
from src.public_snapshot_checksums import matches_frozen_manifest_sha256


DEFAULT_INDEX = ROOT / "outputs/member_C_stage2_v2/handoff_v2_r02/index.json"


def checked(ref: dict) -> Path:
    path = (ROOT / ref["path"]).resolve()
    if not path.is_relative_to(ROOT.resolve()) or not path.is_file() or sha256(path) != ref["sha256"]:
        raise ValueError(f"v2 handoff file missing or changed: {ref['path']}")
    return path


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Stage2V2Data:
    index: dict
    catalog: dict
    delivery: dict
    run_index: dict
    similarity_config: dict
    similarity_assessment: dict
    rankings: dict
    sensitivity: dict
    identity_review: dict
    peak_percentiles: dict

    @property
    def events(self):
        return self.catalog["events"]

    @property
    def cases(self):
        return self.catalog["cases"]

    def event_by_catalog_id(self, catalog_id: str) -> dict:
        matches = [e for e in self.events if e["catalog_id"] == catalog_id]
        if len(matches) != 1:
            raise KeyError(f"v2 catalog ID not unique or absent: {catalog_id}")
        return matches[0]

    def ranking_for(self, catalog_id: str) -> dict | None:
        return next((r for r in self.rankings["results"] if r["query_catalog_id"] == catalog_id), None)

    def case_by_id(self, case_id: str) -> dict:
        matches = [c for c in self.cases if c["case_id"] == case_id]
        if len(matches) != 1:
            raise KeyError(f"v2 case absent: {case_id}")
        return matches[0]

    def load_source_run(self, case_id: str) -> DashboardData:
        case = self.case_by_id(case_id)
        folder = (ROOT / case["run_directory"]).resolve()
        if not folder.is_relative_to(ROOT.resolve()):
            raise ValueError("Source run path outside workspace")
        manifest_path = folder / "manifest.json"
        if not matches_frozen_manifest_sha256(
            manifest_path, case["run_manifest_sha256"], sha256(manifest_path), root=ROOT
        ):
            raise ValueError(f"Run manifest changed: {case_id}")
        manifest = read(manifest_path)
        if manifest["run_id"] != case["run_id"]:
            raise ValueError(f"Run ID mismatch: {case_id}")
        delivery_case = next(c for c in self.delivery["cases"] if c["case_id"] == case_id)
        for key, hash_key in (("case_cube", "case_cube_sha256"),
                              ("track_at_era5_times", "track_sha256"),
                              ("baseline_thresholds", "baseline_sha256")):
            checked({"path": delivery_case[key], "sha256": delivery_case[hash_key]})
        source = load_bundle(folder, verify=True)
        if source.run_id != case["run_id"]:
            raise ValueError(f"Loaded source identity mismatch: {case_id}")
        return source

    def load_event_source(self, catalog_id: str, case_id: str | None = None) -> tuple[dict, DashboardData, dict]:
        event = self.event_by_catalog_id(catalog_id)
        case_id = event["canonical_case_id"] if case_id is None else case_id
        members = [m for m in event["source_members"] if m["case_id"] == case_id]
        if len(members) != 1:
            raise ValueError(f"Catalog source not unique for case {case_id}: {catalog_id}")
        member = members[0]
        source = self.load_source_run(case_id)
        matches = [e for e in source.events if e["event_id"] == member["source_event_id"]]
        if len(matches) != 1 or source.run_id != member["source_run_id"]:
            raise ValueError(f"Catalog/source identity mismatch: {catalog_id}")
        row = matches[0]
        if case_id == event["canonical_case_id"]:
            if (row["event_id"], source.run_id) != (event["canonical_source_event_id"], event["canonical_source_run_id"]):
                raise ValueError(f"Canonical source differs: {catalog_id}")
            for key in ("wind_peak", "wave_peak", "maximum_instant_area_km2"):
                if row[key] != event[key]:
                    raise ValueError(f"Catalog/source value mismatch: {catalog_id} {key}")
        return event, source, row


def load_stage2_v2(index_path: Path = DEFAULT_INDEX) -> Stage2V2Data:
    index = read(Path(index_path))
    if index.get("status") != "complete" or index.get("handoff_schema_version") != "2.1":
        raise ValueError("v2 handoff version/status invalid")
    files = {name: read(checked(ref)) for name, ref in index["references"].items()}
    required = {"catalog", "identity_review", "delivery", "run_index", "similarity_config",
                "similarity_assessment", "holdout_rankings", "sensitivity", "peak_percentiles"}
    if set(files) != required:
        raise ValueError("v2 handoff reference set invalid")
    catalog, delivery, runs = files["catalog"], files["delivery"], files["run_index"]
    config, assessment, rankings = files["similarity_config"], files["similarity_assessment"], files["holdout_rankings"]
    sensitivity, review = files["sensitivity"], files["identity_review"]
    percentiles = files["peak_percentiles"]
    digest = {name: ref["sha256"] for name, ref in index["references"].items()}
    if (catalog["status"] != "complete" or catalog["source_delivery_sha256"] != digest["delivery"] or
            catalog["source_run_index_sha256"] != digest["run_index"] or
            config["catalog_json_sha256"] != digest["catalog"] or
            assessment["catalog_sha256"] != digest["catalog"] or
            rankings["source_catalog_sha256"] != digest["catalog"] or
            rankings["calibration_sha256"] != digest["similarity_config"] or
            rankings["development_assessment_sha256"] != digest["similarity_assessment"] or
            sensitivity["source_delivery_sha256"] != digest["delivery"] or
            sensitivity["source_run_index_sha256"] != digest["run_index"] or
            review["catalog_sha256"] != digest["catalog"] or
            percentiles["catalog_sha256"] != digest["catalog"]):
        raise ValueError("v2 source versions are mixed")
    if (len(catalog["events"]) != index["catalog_event_count"] or
            len(catalog["cases"]) != index["case_count"] or
            len(rankings["results"]) != index["holdout_query_count"]):
        raise ValueError("v2 handoff counts differ")
    ids = {e["catalog_id"] for e in catalog["events"]}
    if len(ids) != len(catalog["events"]):
        raise ValueError("v2 catalog IDs duplicate")
    if set(percentiles["events"]) != ids or percentiles["event_count"] != len(ids):
        raise ValueError("v2 peak percentile coverage differs")
    by_case = {c["case_id"]: c for c in catalog["cases"]}
    by_run = {c["case_id"]: c for c in runs["cases"]}
    if set(by_case) != set(by_run) or set(by_case) != {c["case_id"] for c in delivery["cases"]}:
        raise ValueError("v2 case mapping differs")
    for case_id, case in by_case.items():
        if case["run_id"] != by_run[case_id]["run_id"] or case["role"] != by_run[case_id]["role"]:
            raise ValueError(f"v2 run identity mismatch: {case_id}")
        folder = (ROOT / case["run_directory"]).resolve()
        manifest_path = folder / "manifest.json"
        if not folder.is_relative_to(ROOT.resolve()) or not matches_frozen_manifest_sha256(
            manifest_path, case["run_manifest_sha256"], sha256(manifest_path), root=ROOT
        ):
            raise ValueError(f"v2 run manifest changed: {case_id}")
    holdout_ids = {e["catalog_id"] for e in catalog["events"] if e["role"] == "holdout"}
    dev_ids = {e["catalog_id"] for e in catalog["events"] if e["role"] == "development"}
    if {r["query_catalog_id"] for r in rankings["results"]} != holdout_ids:
        raise ValueError("v2 holdout query coverage differs")
    for row in rankings["results"]:
        if any(candidate["catalog_id"] not in dev_ids for candidate in row["ranked_candidates"]):
            raise ValueError("Holdout candidate leaked into development pool")
    return Stage2V2Data(index, catalog, delivery, runs, config, assessment, rankings, sensitivity, review, percentiles)
