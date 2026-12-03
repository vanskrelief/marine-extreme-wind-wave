"""Publish and read-only verify the four-cycle Stage 3 A replay evidence bundle."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import xarray as xr


ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "outputs/member_A_stage3/final_four_cycle_replay"
CATALOG_LATEST = ROOT / "outputs/member_A_stage3/forecast_catalog/latest.json"
CANDIDATE_LATEST = ROOT / "outputs/member_A_stage3/replay_candidates/latest.json"
BASELINE_LATEST = ROOT / "outputs/member_A_stage3/threshold_availability/latest.json"
TARGET_LATEST = ROOT / "outputs/member_A_stage3/demo_target_audit/latest.json"
TRACK = ROOT / "outputs/member_A_stage3/operational_track/202626"
PRIMARY = ("2026092606", "2026092612", "2026092618", "2026092700")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def load_ref(pointer_path: Path, path_field: str, hash_field: str) -> tuple[dict, Path, dict]:
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    source_path = ROOT / pointer[path_field]
    if sha256(source_path) != pointer[hash_field]:
        raise ValueError(f"Pointer hash mismatch: {pointer_path}")
    return pointer, source_path, json.loads(source_path.read_text(encoding="utf-8"))


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def csv_bytes(rows: list[dict]) -> bytes:
    if not rows:
        raise ValueError("Empty CSV")
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8-sig")


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def add_source(refs: dict[str, dict], path: Path, expected: str | None = None) -> None:
    actual = sha256(path)
    if expected is not None and actual != expected:
        raise ValueError(f"Source SHA-256 mismatch: {path}")
    refs[rel(path)] = {"path": rel(path), "sha256": actual}


def build() -> tuple[dict, dict[str, bytes]]:
    catalog_pointer, catalog_path, catalog = load_ref(CATALOG_LATEST, "index_path", "index_sha256")
    candidate_pointer, candidate_path, candidates = load_ref(CANDIDATE_LATEST, "path", "sha256")
    baseline_pointer, baseline_summary_path, baseline_summary = load_ref(BASELINE_LATEST, "summary_path", "summary_sha256")
    target_pointer, target_summary_path, target_summary = load_ref(TARGET_LATEST, "summary_path", "summary_sha256")
    if tuple(candidate_pointer["primary_cycle_ids"]) != PRIMARY or tuple(candidates["primary_cycle_ids"]) != PRIMARY:
        raise ValueError("Selected four-cycle identity changed")
    if candidate_pointer["source_catalog_sha256"] != catalog_pointer["index_sha256"]:
        raise ValueError("Candidate/catalog source mismatch")
    for summary in (baseline_summary, target_summary):
        key = "source_catalog_sha256" if "source_catalog_sha256" in summary else "catalog_sha256"
        if summary[key] != catalog_pointer["index_sha256"]:
            raise ValueError("Coverage/target catalog source mismatch")
    group = next((g for g in candidates["groups_considered"] if tuple(g["cycle_ids"]) == PRIMARY), None)
    if group is None or group["status"] != "four_cycle_forecast_candidate":
        raise ValueError("Frozen candidate group missing")
    source_refs: dict[str, dict] = {}
    catalog_csv_snapshot = ROOT / "outputs/member_A_stage3/forecast_catalog/source_snapshots" / f"{catalog['source_manifest_csv_sha256']}.csv"
    add_source(source_refs, catalog_csv_snapshot, catalog["source_manifest_csv_sha256"])
    for path, expected in ((catalog_path, catalog_pointer["index_sha256"]),
                           (candidate_path, candidate_pointer["sha256"]),
                           (baseline_summary_path, baseline_pointer["summary_sha256"]),
                           (ROOT / baseline_pointer["csv_path"], baseline_pointer["csv_sha256"]),
                           (target_summary_path, target_pointer["summary_sha256"]),
                           (ROOT / target_summary["target_config_path"], target_summary["target_config_sha256"])):
        add_source(source_refs, path, expected)
    for value in target_summary["files"].values():
        add_source(source_refs, ROOT / value["path"], value["sha256"])
    track_bulletins_path = TRACK / "bulletins.json"
    track_points_path = TRACK / "track_points.json"
    retrospective_path = TRACK / "retrospective_reference.json"
    for path in (track_bulletins_path, track_points_path, retrospective_path):
        add_source(source_refs, path)
    bulletins = json.loads(track_bulletins_path.read_text(encoding="utf-8"))
    track_points = json.loads(track_points_path.read_text(encoding="utf-8"))
    retrospective = json.loads(retrospective_path.read_text(encoding="utf-8"))
    if retrospective["use_for_operational_as_of"] is not False:
        raise ValueError("Retrospective track must be excluded from operational as-of")
    add_source(source_refs, ROOT / retrospective["source_path"], retrospective["source_sha256"])
    if len(bulletins) != 4 or [b["matched_forecast_cycle"] for b in bulletins] != list(PRIMARY):
        raise ValueError("Four matching operational bulletins required")
    for bulletin in bulletins:
        add_source(source_refs, ROOT / bulletin["source_path"], bulletin["source_sha256"])
    if any(point["source_sha256"] != next(b["source_sha256"] for b in bulletins if b["bulletin_id"] == point["bulletin_id"]) for point in track_points):
        raise ValueError("Track point source mismatch")
    baseline_rows = [row for row in read_csv(ROOT / baseline_pointer["csv_path"]) if row["cycle_id"] in PRIMARY]
    point_rows = [row for row in read_csv(ROOT / target_summary["files"]["point_series.csv"]["path"]) if row["cycle_id"] in PRIMARY]
    area_rows = [row for row in read_csv(ROOT / target_summary["files"]["area_series.csv"]["path"]) if row["cycle_id"] in PRIMARY]
    area_cell_rows = [row for row in read_csv(ROOT / target_summary["files"]["area_cells.csv"]["path"]) if row["cycle_id"] in PRIMARY]
    if (len(baseline_rows), len(point_rows), len(area_rows), len(area_cell_rows)) != (100, 100, 100, 1200):
        raise ValueError("Four-cycle baseline/target row count mismatch")
    baseline_ids = {row["baseline_id"] for row in baseline_rows}
    if len(baseline_ids) != 1 or any(row["utc_month"] != "9" for row in baseline_rows):
        raise ValueError("Four-cycle month baseline mismatch")
    baseline_id = next(iter(baseline_ids))
    baseline_manifest = ROOT / "data/processed/era5/climatology_2001_2020/baselines" / baseline_id / "manifest.json"
    baseline_meta = json.loads(baseline_manifest.read_text(encoding="utf-8"))
    add_source(source_refs, baseline_manifest)
    add_source(source_refs, baseline_manifest.parent / "thresholds.nc", baseline_meta["thresholds_sha256"])
    if any(row["baseline_thresholds_sha256"] != baseline_meta["thresholds_sha256"] for row in baseline_rows):
        raise ValueError("Baseline coverage hash mismatch")
    raw_rows = []
    cycle_rows = []
    cycle_detail = []
    for cycle_id in PRIMARY:
        cycle = next(c for c in catalog["cycles"] if c["cycle_id"] == cycle_id)
        bulletin = next(b for b in bulletins if b["matched_forecast_cycle"] == cycle_id)
        if cycle["status"] != "complete" or cycle["field_count_actual"] != 75 or len(cycle["source_fields"]) != 75:
            raise ValueError(f"Incomplete cycle: {cycle_id}")
        if cycle["lead_hours_actual"] != list(range(0, 73, 3)):
            raise ValueError(f"Nonstandard lead hours: {cycle_id}")
        add_source(source_refs, ROOT / cycle["manifest_path"], cycle["manifest_sha256"])
        add_source(source_refs, ROOT / cycle["cube_path"], cycle["cube_sha256"])
        for field in cycle["source_fields"]:
            add_source(source_refs, ROOT / field["path"], field["sha256"])
            raw_rows.append({"cycle_id": cycle_id, "lead_hours": field["lead_hours"],
                             "parameter": field["param"], "source_path": field["path"], "source_sha256": field["sha256"]})
        availability = cycle["availability"]
        for evidence in (availability.get("download_completed_evidence"), availability.get("verified_evidence")):
            if evidence and "sha256" in evidence:
                add_source(source_refs, ROOT / evidence["path"], evidence["sha256"])
        init = datetime.fromisoformat(cycle["init_time"].replace("Z", "+00:00"))
        issue = datetime.fromisoformat(bulletin["issue_time_utc"].replace("Z", "+00:00"))
        ready = datetime.fromisoformat(availability["ready_at"].replace("Z", "+00:00"))
        if not init < issue < ready:
            raise ValueError(f"Unexpected init/track issue/ready order: {cycle_id}")
        expected_times = {row["valid_time_utc"] for row in baseline_rows if row["cycle_id"] == cycle_id}
        if len(expected_times) != 25:
            raise ValueError(f"Missing baseline time rows: {cycle_id}")
        common = {"cycle_id": cycle_id, "source_id": cycle["source_id"],
            "init_time_utc": cycle["init_time"], "valid_time_start_utc": cycle["valid_time_start"],
            "valid_time_end_utc": cycle["valid_time_end"], "lead_count": 25,
            "raw_field_count": 75, "status": cycle["status"],
            "manifest_path": cycle["manifest_path"], "manifest_sha256": cycle["manifest_sha256"],
            "cube_path": cycle["cube_path"], "cube_sha256": cycle["cube_sha256"],
            "provider_published_at_utc": availability["provider_published_at"],
            "provider_published_status": availability["provider_published_status"],
            "first_seen_at_utc": availability["first_seen_at"],
            "first_seen_status": availability["first_seen_status"],
            "download_completed_at_utc": availability["download_completed_at"],
            "verified_at_utc": availability["verified_at"],
            "ready_at_utc": availability["ready_at"], "ready_status": availability["ready_status"],
            "baseline_id": baseline_id, "baseline_thresholds_sha256": baseline_meta["thresholds_sha256"],
            "storm_id": bulletin["storm_id"], "track_bulletin_id": bulletin["bulletin_id"],
            "track_issue_time_utc": bulletin["issue_time_utc"], "track_source_sha256": bulletin["source_sha256"],
            "track_source_published_before_local_forecast_ready": True,
            "track_locally_ingested_by_forecast_ready": None}
        cycle_detail.append({**common, "availability_evidence": availability,
                             "track_source_path": bulletin["source_path"], "track_source_url": bulletin["source_url"]})
        cycle_rows.append({k: ("" if v is None else v) for k, v in common.items()})
    if len(raw_rows) != 300:
        raise ValueError("Expected 300 raw forecast fields")
    raw_rows.sort(key=lambda r: (r["cycle_id"], int(r["lead_hours"]), r["parameter"]))
    all_ready = max(c["ready_at_utc"] for c in cycle_detail)
    shared_times = sorted(set.intersection(*(set(r["valid_time_utc"] for r in baseline_rows if r["cycle_id"] == c) for c in PRIMARY)))
    future_times = [t for t in shared_times if t > all_ready]
    if (len(shared_times), len(future_times), shared_times[0], shared_times[-1]) != (19, 15, group["shared_valid_time_start"], group["shared_valid_time_end"]):
        raise ValueError("Common/future time window mismatch")
    package_info = {"schema_version": "1.0", "status": "complete", "storm_id": "202626",
        "storm_name": "SURIGAE", "selected_cycle_ids": list(PRIMARY),
        "replay_mode": "retrospective_four_cycle_comparison",
        "typhoon_association_status": "supported_by_four_contemporaneously_issued_JMA_track_bulletins",
        "operational_system_replay_status": "not_demonstrated_no_historical_local_track_ingestion_log_and_backfilled_forecast_cycles",
        "common_valid_time_start_utc": shared_times[0], "common_valid_time_end_utc": shared_times[-1],
        "common_valid_time_count": len(shared_times), "all_forecasts_locally_ready_at_utc": all_ready,
        "common_future_valid_time_start_after_all_ready_utc": future_times[0],
        "common_future_valid_time_count_after_all_ready": len(future_times),
        "baseline_id": baseline_id, "baseline_status": "published_september_p95_partial_full_grid_coverage",
        "baseline_full_grid_missing_joint_valid_cells_per_time": 3,
        "baseline_demo_focus_full_joint_coverage": True,
        "target_config_path": target_summary["target_config_path"],
        "retrospective_best_track_reference_path": retrospective["source_path"],
        "retrospective_best_track_use_for_as_of": False,
        "source_catalog_sha256": catalog_pointer["index_sha256"],
        "source_catalog_csv_snapshot_path": rel(catalog_csv_snapshot),
        "source_catalog_csv_snapshot_sha256": catalog["source_manifest_csv_sha256"],
        "source_candidate_sha256": candidate_pointer["sha256"],
        "source_threshold_availability_sha256": baseline_pointer["csv_sha256"],
        "source_target_audit_summary_sha256": target_pointer["summary_sha256"],
        "limitations": [
            "ECMWF provider publication time and first local discovery time are unknown; do not infer either from init time.",
            "The four forecast cycles became locally ready out of initialization order because some were backfilled.",
            "The JMA bulletins were officially issued after matching ECMWF initialization times; their historical local ingestion by forecast ready time is undocumented.",
            "JMA forecast-center points and real-time analysis fixes are distinct from retrospective best track; best track is excluded from as-of replay.",
            "September wave P95 is missing at three forecast joint-valid cells outside the demo focus; the full 29x29 field is not threshold-complete.",
            "All four selected forecast cycles end in September; the broader archive crosses into October, where no published monthly P95 baseline exists.",
            "The demo point and area are not real operating assets, and a 0.5-degree grid cannot resolve site-scale exposure.",
            "Four-cycle wind-wave similarity and typhoon track overlap do not establish event causality, forecast accuracy, operational safety, or a B-validated cross-cycle event identity.",
        ]}
    files = {"four_cycles.json": json_bytes(cycle_detail), "four_cycles.csv": csv_bytes(cycle_rows),
        "raw_forecast_fields.csv": csv_bytes(raw_rows), "baseline_coverage.csv": csv_bytes(baseline_rows),
        "demo_point_series.csv": csv_bytes(point_rows), "demo_area_series.csv": csv_bytes(area_rows),
        "demo_area_cells.csv": csv_bytes(area_cell_rows), "operational_track_bulletins.json": json_bytes(bulletins),
        "operational_track_points.json": json_bytes(track_points), "package_info.json": json_bytes(package_info)}
    manifest = {"schema_version": "1.0", "status": "complete", "package_info": package_info,
        "files": {name: {"sha256": sha256_bytes(data), "size_bytes": len(data)} for name, data in files.items()},
        "source_references": [source_refs[key] for key in sorted(source_refs)],
        "source_reference_count": len(source_refs)}
    return manifest, files


def verify_release(pointer: dict) -> dict:
    manifest_path = ROOT / pointer["manifest_path"]
    if sha256(manifest_path) != pointer["manifest_sha256"]:
        raise ValueError("Release manifest SHA-256 mismatch")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest["status"] != "complete" or tuple(manifest["package_info"]["selected_cycle_ids"]) != PRIMARY:
        raise ValueError("Release identity/status mismatch")
    folder = manifest_path.parent
    for name, ref in manifest["files"].items():
        path = folder / name
        if sha256(path) != ref["sha256"] or path.stat().st_size != ref["size_bytes"]:
            raise ValueError(f"Release file hash/size mismatch: {path}")
    for ref in manifest["source_references"]:
        if sha256(ROOT / ref["path"]) != ref["sha256"]:
            raise ValueError(f"Referenced source hash mismatch: {ref['path']}")
    raw = read_csv(folder / "raw_forecast_fields.csv")
    coverage = read_csv(folder / "baseline_coverage.csv")
    point = read_csv(folder / "demo_point_series.csv")
    area = read_csv(folder / "demo_area_series.csv")
    cells = read_csv(folder / "demo_area_cells.csv")
    cycles = json.loads((folder / "four_cycles.json").read_text(encoding="utf-8"))
    bulletins = json.loads((folder / "operational_track_bulletins.json").read_text(encoding="utf-8"))
    track_points = json.loads((folder / "operational_track_points.json").read_text(encoding="utf-8"))
    if (len(cycles), len(raw), len(coverage), len(point), len(area), len(cells), len(bulletins), len(track_points)) != (4, 300, 100, 100, 100, 1200, 4, 35):
        raise ValueError("Release row counts changed")
    for cycle in cycles:
        cid = cycle["cycle_id"]
        if len([r for r in raw if r["cycle_id"] == cid]) != 75:
            raise ValueError(f"Raw reference count mismatch: {cid}")
        for rows, expected in ((coverage, 25), (point, 25), (area, 25), (cells, 300)):
            if len([r for r in rows if r["cycle_id"] == cid]) != expected:
                raise ValueError(f"Target/baseline row count mismatch: {cid}")
        if next(b for b in bulletins if b["matched_forecast_cycle"] == cid)["source_sha256"] != cycle["track_source_sha256"]:
            raise ValueError(f"Track reference mismatch: {cid}")
        with xr.open_dataset(ROOT / cycle["cube_path"], engine="h5netcdf") as cube:
            if list(map(int, cube.lead_hours.values)) != list(range(0, 73, 3)) or dict(cube.sizes) != {"lead_hours": 25, "latitude": 29, "longitude": 29}:
                raise ValueError(f"Cube shape/lead mismatch: {cid}")
            actual = [np.datetime_as_string(v, unit="s") + "Z" for v in cube.valid_time.values]
            indexed = [r["valid_time_utc"] for r in coverage if r["cycle_id"] == cid]
            if actual != indexed:
                raise ValueError(f"Cube/coverage time mismatch: {cid}")
    if any(r["utc_month"] != "9" or r["baseline_id"] != manifest["package_info"]["baseline_id"] for r in coverage):
        raise ValueError("Baseline month reference mismatch")
    if any(r["focus_joint_threshold_all_valid_cells_available"] != "true" or r["joint_threshold_missing_cells"] != "3" for r in coverage):
        raise ValueError("Baseline coverage status changed")
    if any(r["joint_valid"] != "true" for r in point) or any(r["joint_valid_cells"] != "12" for r in area):
        raise ValueError("Demo target validity changed")
    return {"status": "passed", "release_manifest_sha256": pointer["manifest_sha256"],
            "release_files_verified": len(manifest["files"]),
            "source_files_verified": len(manifest["source_references"]),
            "raw_forecast_fields_verified": len(raw), "cycles_verified": len(cycles),
            "baseline_rows_verified": len(coverage), "point_rows_verified": len(point),
            "area_rows_verified": len(area), "area_cell_rows_verified": len(cells),
            "operational_track_bulletins_verified": len(bulletins),
            "operational_track_points_verified": len(track_points)}


def publish() -> dict:
    manifest, files = build()
    manifest_bytes = json_bytes(manifest)
    digest = sha256_bytes(manifest_bytes)
    release = OUTPUT / "releases" / digest[:16]
    release.mkdir(parents=True, exist_ok=True)
    for name, data in {**files, "manifest.json": manifest_bytes}.items():
        path = release / name
        if path.exists() and path.read_bytes() != data:
            raise ValueError(f"Release collision: {path}")
        path.write_bytes(data)
    pointer = {"status": "complete", "schema_version": "1.0",
               "manifest_path": rel(release / "manifest.json"), "manifest_sha256": digest,
               "selected_cycle_ids": list(PRIMARY)}
    report = verify_release(pointer)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "latest.json").write_bytes(json_bytes(pointer))
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-only", action="store_true", help="Read and verify; do not write any files")
    args = parser.parse_args()
    if args.verify_only:
        pointer = json.loads((OUTPUT / "latest.json").read_text(encoding="utf-8"))
        result = verify_release(pointer)
    else:
        result = publish()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
