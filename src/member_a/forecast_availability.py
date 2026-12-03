"""Evidence-backed availability times for a single archived forecast cycle."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


def time_utc(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError(f"timestamp has no timezone: {value}")
    return result.astimezone(timezone.utc)


def iso(value: datetime) -> str:
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def scheduler_events(path: Path) -> dict[str, list[dict]]:
    result: dict[str, list[dict]] = {}
    if not path.is_file():
        return result
    for line_number, raw in enumerate(path.read_bytes().splitlines(), start=1):
        if not raw.strip():
            continue
        event = json.loads(raw)
        cycle = event.get("cycle")
        if cycle is None:
            continue
        event["_line_number"] = line_number
        event["_line_sha256"] = hashlib.sha256(raw).hexdigest()
        result.setdefault(cycle, []).append(event)
    return result


def inspect_availability(root: Path, cycle: dict, events: list[dict]) -> dict:
    cycle_id = cycle["cycle_id"]
    raw_dir = root / "data/forecast/ecmwf_ifs" / cycle_id / "raw"
    manifest = json.loads((root / cycle["manifest_path"]).read_text(encoding="utf-8"))
    acquired = []
    for field in cycle["source_fields"]:
        meta_path = (root / field["path"]).with_suffix(".json")
        if not meta_path.is_file():
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("sha256") != field["sha256"]:
            raise ValueError(f"raw metadata hash identity mismatch: {cycle_id} {field['param']}/{field['lead_hours']}")
        if meta.get("acquired_utc"):
            acquired.append((time_utc(meta["acquired_utc"]), meta_path))
    first_acquired = min(acquired, default=None)
    all_fields_acquired = len(acquired) == cycle["field_count_required"] and cycle["status"] == "complete"
    last_acquired = max(acquired, default=None) if all_fields_acquired else None

    # The first successful index response can be called first seen only when
    # every required index has a timestamp; older cached indexes remain unknown.
    seen = []
    expected_indexes = {(int(field["lead_hours"]), "wave" if field["param"] == "swh" else "oper")
                        for field in cycle["source_fields"]}
    for lead, stream in sorted(expected_indexes):
        index = raw_dir / f"{lead:03d}h-{stream}.index"
        sidecar = index.with_suffix(".seen.json")
        if not sidecar.is_file():
            continue
        record = json.loads(sidecar.read_text(encoding="utf-8"))
        if record.get("index_sha256") != sha256(index):
            raise ValueError(f"index observation mismatch: {cycle_id} {lead}/{stream}")
        seen.append((time_utc(record["first_seen_utc"]), sidecar))
    first_seen = min(seen, default=None) if len(seen) == len(expected_indexes) else None

    attempts = [(time_utc(e["time_utc"]), e) for e in events if e.get("event") == "cycle_attempt"]
    first_attempt = min(attempts, key=lambda x: x[0]) if attempts else None
    verified_raw = manifest.get("verification", {}).get("verified_utc")
    verified = time_utc(verified_raw) if verified_raw else None
    complete_events = []
    for event in events:
        if (event.get("event") == "cycle_complete" and event.get("cube_sha256") == cycle["cube_sha256"]
                and verified is not None):
            event_time = time_utc(event["time_utc"])
            if event_time >= verified:
                complete_events.append((event_time, event))
    completed = min(complete_events, key=lambda x: x[0]) if complete_events else None
    ready_sidecar = root / "data/forecast/ecmwf_ifs" / cycle_id / "ready.json"
    sidecar_ready = None
    if ready_sidecar.is_file():
        ready_record = json.loads(ready_sidecar.read_text(encoding="utf-8"))
        if (ready_record.get("manifest_sha256") != cycle["manifest_sha256"]
                or ready_record.get("cube_sha256") != cycle["cube_sha256"]):
            raise ValueError(f"ready sidecar points to another release: {cycle_id}")
        sidecar_ready = (time_utc(ready_record["ready_utc"]), ready_sidecar)
    if last_acquired and verified and last_acquired[0] > verified:
        raise ValueError(f"field acquisition after verification: {cycle_id}")
    if verified and completed and verified > completed[0]:
        raise ValueError(f"verification after ready event: {cycle_id}")
    if verified and sidecar_ready and verified > sidecar_ready[0]:
        raise ValueError(f"verification after ready sidecar: {cycle_id}")
    def file_evidence(item: tuple[datetime, Path] | None) -> dict | None:
        if item is None:
            return None
        return {"path": item[1].relative_to(root).as_posix(), "sha256": sha256(item[1])}

    def event_evidence(item: tuple[datetime, dict] | None) -> dict | None:
        if item is None:
            return None
        event = item[1]
        return {"path": "data/forecast/ecmwf_ifs/scheduler_runs.jsonl",
                "line_number": event["_line_number"], "line_sha256": event["_line_sha256"],
                "event": event["event"]}

    ready_candidates = []
    if completed:
        ready_candidates.append((completed[0], "matching_cycle_complete_event", event_evidence(completed)))
    if sidecar_ready:
        ready_candidates.append((sidecar_ready[0], "postpublication_ready_sidecar", file_evidence(sidecar_ready)))
    ready = min(ready_candidates, key=lambda x: x[0]) if ready_candidates else None
    if first_seen and first_acquired and first_seen[0] > first_acquired[0]:
        raise ValueError(f"index observed after first raw field acquisition: {cycle_id}")
    if last_acquired and ready and last_acquired[0] > ready[0]:
        raise ValueError(f"download completed after ready: {cycle_id}")

    return {
        "provider_published_at": None,
        "provider_published_status": "unknown_no_cycle_publication_timestamp",
        "first_seen_at": iso(first_seen[0]) if first_seen else None,
        "first_seen_status": "known_from_first_successful_index_response" if first_seen else "unknown_no_complete_index_observation_log",
        "first_seen_evidence": file_evidence(first_seen),
        "first_attempt_at": iso(first_attempt[0]) if first_attempt else None,
        "first_attempt_evidence": event_evidence(first_attempt),
        "first_field_acquired_at": iso(first_acquired[0]) if first_acquired else None,
        "first_field_evidence": file_evidence(first_acquired),
        "download_completed_at": iso(last_acquired[0]) if last_acquired else None,
        "download_completed_status": "known_last_required_field_acquired" if last_acquired else "unknown_incomplete_or_missing_acquisition_metadata",
        "download_completed_evidence": file_evidence(last_acquired),
        "verified_at": iso(verified) if verified else None,
        "verified_status": "known_per_cycle_manifest" if verified else "unknown_legacy_manifest_without_per_cycle_timestamp",
        "verified_evidence": {"path": cycle["manifest_path"], "sha256": cycle["manifest_sha256"]} if verified else None,
        "ready_at": iso(ready[0]) if ready else None,
        "ready_status": "known_" + ready[1] if ready else "unknown_no_postpublication_timestamp",
        "ready_evidence": ready[2] if ready else None,
    }
