"""Turn a verified targeted review export into a window-scoped admission record."""
import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path
import tempfile

from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path
from src.member_d.spatial_boundary_evidence_v1 import json_bytes
from src.member_d.targeted_review_v1 import ROOT, import_human_export

SCHEMA = "p4-02r-metric-admission-v1.0"
OBSERVED_WINDOW_METRICS = {
    "within_window_timing": ("timing", "event_type"),
    "within_window_mask_overlap": ("footprint", "event_type"),
    "typhoon_spatiotemporal_support_review": ("typhoon_support",),
    "within_window_event_type": ("event_type",),
}
FULL_EVENT_METRICS = ("full_lifetime", "full_footprint", "full_event_peaks")


def metric_status(decisions, fields):
    if decisions is None:
        return "pending_human_review"
    outcomes = {decisions[field] for field in fields}
    if "needs_revision" in outcomes:
        return "needs_revision"
    if "insufficient_data" in outcomes:
        return "insufficient_data"
    return "accepted_within_observed_window"


def summarize(workbench, export_path):
    imported = import_human_export(workbench, export_path)
    manifest_path = safe_path(ROOT, imported["manifest_ref"]["path"])
    human = read_json(manifest_path.with_name("source_export.json"))
    evidence = read_json(safe_path(ROOT, workbench).with_name("data.json"))
    groups = {item["group_id"]: item for item in evidence["groups"]}
    labels = {item["task_id"]: item for item in human["labels"]}
    rows = []
    for task in evidence["tasks"]:
        label = labels.get(task["task_id"])
        decisions = label["field_decisions"] if label else None
        boundary_flags = task["boundary_flags"]
        group = groups[task["group_id"]]
        limits = ["human_review_scope_observed_window_only", *boundary_flags]
        if group["connection_review_required"]:
            limits.append("connection_opinion_does_not_admit_a_merged_reference")
        rows.append({
            **{field: task[field] for field in (
                "task_id", "group_id", "source_event_id", "source_run_id", "task_fingerprint",
                "observed_window", "boundary_flags")},
            "group_title": group["title"],
            "decision": label["decision"] if label else "pending_human_review",
            "field_decisions": decisions,
            "observed_window_metrics": {
                name: metric_status(decisions, fields) for name, fields in OBSERVED_WINDOW_METRICS.items()
            },
            "full_event_metrics": {name: "not_admitted" for name in FULL_EVENT_METRICS},
            "full_event_limit_reasons": limits,
            "independent_scoring_eligible": False,
        })
    connections = [{
        "group_title": groups[item["group_id"]]["title"],
        **{key: item[key] for key in ("group_id", "evidence_fingerprint", "connection_identity", "notes")},
        "formal_event_graph_action": "retain_existing_graph",
    } for item in human["group_opinions"]]
    return {
        "schema_version": SCHEMA, "human_import": imported["manifest_ref"],
        "workbench_run_id": human["workbench_run_id"], "rows": rows, "connection_opinions": connections,
        "summary": {
            "task_count": len(rows), "reviewed_event_count": len(labels),
            "event_decision_counts": dict(Counter(row["decision"] for row in rows)),
            "pending_task_ids": [row["task_id"] for row in rows if row["decision"] == "pending_human_review"],
            "accepted_full_event_count": 0, "independently_scorable_count": 0,
            "saved_connection_opinion_count": len(connections),
        },
    }


def publish(workbench, export_path):
    data = summarize(workbench, export_path)
    script = Path(__file__).resolve()
    identity = {"schema_version": SCHEMA, "human_import": data["human_import"],
                "implementation_sha256": digest(script)}
    run_id = canonical_id(identity)
    destination = ROOT/"outputs/member_D_p4_02/targeted_admission/releases"/run_id
    content = json_bytes(data)
    manifest = {"status": "complete", "run_id": run_id, "identity": identity,
                "files": {"metric_admission.json": sha256(content).hexdigest()}}
    files = {"metric_admission.json": content, "manifest.json": json_bytes(manifest)}
    if destination.exists():
        if any((destination/name).read_bytes() != value for name, value in files.items()):
            raise ValueError("Immutable admission release differs")
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".building-", dir=destination.parent) as folder:
            stage = Path(folder)/"release"
            stage.mkdir()
            for name, value in files.items():
                (stage/name).write_bytes(value)
            stage.rename(destination)
    print(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbench", required=True)
    parser.add_argument("--human-export", required=True)
    args = parser.parse_args()
    publish(args.workbench, args.human_export)
