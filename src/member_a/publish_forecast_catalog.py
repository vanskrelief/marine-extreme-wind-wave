"""Publish a versioned, read-only index of A's archived forecast cycles."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import xarray as xr

from .forecast_availability import inspect_availability, scheduler_events


ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "data/forecast/ecmwf_ifs"
CSV_PATH = BASE / "forecast_manifest.csv"
CONTRACT_PATH = ROOT / "config/member_a_stage3_forecast_input_contract_v1.json"
STEP1_PATH = ROOT / "outputs/member_A_stage3/step1_verification.json"
OUT = ROOT / "outputs/member_A_stage3/forecast_catalog"
SOURCE_SNAPSHOTS = OUT / "source_snapshots"
SCHEMA = "1.1"
SOURCE_ID = "ecmwf_ifs_open_data_fc_oper_wave_0p25"
MONITOR_START = datetime(2026, 9, 26, tzinfo=timezone.utc)
DELAY_HOURS = 8


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def canonical(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def utc(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("as-of time must include a UTC offset")
    return result.astimezone(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def cycle_time(cycle: str) -> datetime:
    return datetime.strptime(cycle, "%Y%m%d%H").replace(tzinfo=timezone.utc)


def relative(path: Path) -> str:
    target = path.resolve()
    if not target.is_relative_to(ROOT.resolve()):
        raise ValueError(f"outside project: {path}")
    return target.relative_to(ROOT.resolve()).as_posix()


def read_csv() -> dict[str, dict]:
    with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len({r["cycle"] for r in rows}) != len(rows):
        raise ValueError("duplicate cycle in forecast_manifest.csv")
    return {r["cycle"]: r for r in rows}


def inspect(folder: Path, summary: dict, contract: dict) -> dict:
    cycle = folder.name
    if cycle_time(cycle).hour not in contract["cycle"]["init_hours_utc"]:
        raise ValueError(f"unsupported cycle hour: {cycle}")
    manifest_path = folder / "manifest.json"
    manifest_hash = digest(manifest_path)
    source = json.loads(manifest_path.read_text(encoding="utf-8"))
    if source.get("cycle") != cycle or source.get("init_time") != summary["init_time"] or source.get("status") != summary["status"]:
        raise ValueError(f"CSV/manifest identity mismatch: {cycle}")
    records = source.get("files", [])
    if int(summary["field_count"]) != len(records):
        raise ValueError(f"CSV/manifest field count mismatch: {cycle}")
    required_leads = contract["cycle"]["lead_hours"]
    if source.get("required_lead_hours") != required_leads or int(summary["lead_count"]) != len(required_leads):
        raise ValueError(f"CSV/manifest required lead mismatch: {cycle}")
    fields = set(contract["source"]["streams"]["oper"] + contract["source"]["streams"]["wave"])
    seen = [(r["param"], int(r["step"])) for r in records]
    if len(seen) != len(set(seen)) or any(p not in fields or s not in required_leads for p, s in seen):
        raise ValueError(f"invalid or duplicate source field: {cycle}")
    by_param = {p: sorted(s for rp, s in seen if rp == p) for p in sorted(fields)}
    actual_leads = sorted(set.intersection(*(set(values) for values in by_param.values())))
    any_leads = sorted({s for _, s in seen})
    status = source["status"]
    expected = {(p, s) for p in fields for s in required_leads}
    if status == "complete" and (set(seen) != expected or not source.get("verification") and cycle >= "2026092418"):
        raise ValueError(f"complete cycle lacks fields or per-cycle verification: {cycle}")
    for record in records:
        path = ROOT / record["path"]
        if relative(path) != record["path"] or not path.is_file():
            raise ValueError(f"source field path missing or unsafe: {cycle}")
    cube = folder / "forecast_cube.nc"
    cube_hash = None
    cube_path = None
    valid_start = iso(cycle_time(cycle) + timedelta(hours=actual_leads[0])) if actual_leads else None
    valid_end = iso(cycle_time(cycle) + timedelta(hours=actual_leads[-1])) if actual_leads else None
    if cube.is_file():
        cube_hash = digest(cube)
        if cube_hash != source.get("nc_sha256") or cube_hash != (summary.get("nc_sha256") or None):
            raise ValueError(f"cube hash mismatch: {cycle}")
        cube_path = relative(cube)
        with xr.open_dataset(cube, engine="h5netcdf") as ds:
            cube_leads = [int(x) for x in ds.lead_hours.values.tolist()]
            if status == "complete" and cube_leads != required_leads:
                raise ValueError(f"cube lead axis invalid: {cycle}")
            if ds.sizes.get("latitude") != 29 or ds.sizes.get("longitude") != 29:
                raise ValueError(f"cube grid shape invalid: {cycle}")
            if not np.array_equal(ds.valid_time.values, np.datetime64(cycle_time(cycle).replace(tzinfo=None)) + np.asarray(cube_leads).astype("timedelta64[h]")):
                raise ValueError(f"cube time axis invalid: {cycle}")
            actual_leads = cube_leads
            valid_start = iso(cycle_time(cycle) + timedelta(hours=cube_leads[0]))
            valid_end = iso(cycle_time(cycle) + timedelta(hours=cube_leads[-1]))
    elif status == "complete":
        raise ValueError(f"complete cube missing: {cycle}")
    phase = "pilot" if cycle < "2026092418" else "pre_schedule" if cycle < "2026092600" else "continuous_archive"
    return {
        "source_id": SOURCE_ID,
        "cycle_id": cycle,
        "archive_phase": phase,
        "init_time": iso(cycle_time(cycle)),
        "valid_time_start": valid_start,
        "valid_time_end": valid_end,
        "lead_hours_actual": actual_leads,
        "lead_hours_any_field": any_leads,
        "field_lead_hours": by_param,
        "field_count_actual": len(records),
        "field_count_required": contract["cycle"]["field_count_required"],
        "status": status,
        "missing_fields": [{"param": p, "lead_hours": s} for p, s in sorted(expected - set(seen))],
        "source_fields": [{"param": r["param"], "lead_hours": int(r["step"]),
                           "path": r["path"], "sha256": r["sha256"]}
                          for r in sorted(records, key=lambda r: (int(r["step"]), r["param"]))],
        "manifest_path": relative(manifest_path),
        "manifest_sha256": manifest_hash,
        "cube_path": cube_path,
        "cube_sha256": cube_hash,
        "verified_utc": source.get("verification", {}).get("verified_utc"),
        "verification_evidence": "per_cycle_manifest" if source.get("verification") else "legacy_global_and_step1_recheck" if status == "complete" else "not_complete",
        "input_contract_version": contract["contract_version"],
    }


def expected_cycles(start: datetime, end: datetime) -> list[str]:
    value = start
    result = []
    while value <= end:
        result.append(value.strftime("%Y%m%d%H"))
        value += timedelta(hours=6)
    return result


def build(as_of: datetime) -> dict:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    step1 = json.loads(STEP1_PATH.read_text(encoding="utf-8"))
    if step1.get("status") != "passed" or step1.get("contract_sha256") != digest(CONTRACT_PATH):
        raise ValueError("Stage 3 step 1 verification missing or refers to a different contract")
    csv_hash_before = digest(CSV_PATH)
    summary = read_csv()
    folders = {p.parent.name: p.parent for p in BASE.glob("*/manifest.json")}
    if set(summary) != set(folders):
        raise ValueError(f"CSV/manifest cycle set mismatch: csv_only={sorted(set(summary)-set(folders))}, manifest_only={sorted(set(folders)-set(summary))}")
    cycles = [inspect(folders[c], summary[c], contract) for c in sorted(folders)]
    event_groups = scheduler_events(BASE / "scheduler_runs.jsonl")
    for row in cycles:
        row["availability"] = inspect_availability(ROOT, row, event_groups.get(row["cycle_id"], []))
    if step1.get("complete_cycles_checked", 0) > sum(r["status"] == "complete" for r in cycles):
        raise ValueError("Step 1 verified more cycles than the current archive contains")
    legacy = {r["cycle_id"] for r in cycles if r["verification_evidence"] == "legacy_global_and_step1_recheck"}
    if not legacy.issubset(set(step1.get("legacy_cycles_reverified", []))):
        raise ValueError("legacy cycle lacks the Step 1 full-source recheck evidence")
    cutoff = as_of - timedelta(hours=DELAY_HOURS)
    due = expected_cycles(MONITOR_START, cutoff) if cutoff >= MONITOR_START else []
    by_id = {r["cycle_id"]: r for r in cycles}
    missing = []
    for cycle in due:
        row = by_id.get(cycle)
        if row is None:
            reason = "no_manifest_after_eligibility_delay"
        elif row["status"] != "complete":
            reason = "archived_cycle_not_complete"
        else:
            continue
        missing.append({"cycle_id": cycle, "init_time": iso(cycle_time(cycle)), "reason": reason,
                        "status": row["status"] if row else "absent", "manifest_path": row["manifest_path"] if row else None})
    day = as_of.replace(hour=0, minute=0, second=0, microsecond=0)
    pending = [c for c in expected_cycles(day, as_of) if cycle_time(c) > cutoff]
    if digest(CSV_PATH) != csv_hash_before or any(digest(ROOT / r["manifest_path"]) != r["manifest_sha256"] for r in cycles):
        raise ValueError("source listing changed while catalog was being built; retry")
    result = {
        "catalog_schema_version": SCHEMA,
        "status": "complete",
        "source_id": SOURCE_ID,
        "input_contract_version": contract["contract_version"],
        "input_contract_path": relative(CONTRACT_PATH),
        "input_contract_sha256": digest(CONTRACT_PATH),
        "step1_verification_path": relative(STEP1_PATH),
        "step1_verification_sha256": digest(STEP1_PATH),
        "source_manifest_csv_path": relative(CSV_PATH),
        "source_manifest_csv_sha256": csv_hash_before,
        "availability_rule_version": "1.0",
        "as_of_utc": iso(as_of),
        "expected_cycle_policy": {"start_utc": iso(MONITOR_START), "hours_utc": [0, 6, 12, 18],
                                  "eligibility_delay_hours": DELAY_HOURS, "last_eligible_init_time": iso(cutoff)},
        "pilot_scope": "2026-09-16/17 pilot cycles and 2026-09-24/25 pre-schedule cycles are listed as archived, but their intervening dates are outside the monitored gap count",
        "cycles": cycles,
        "missing_expected_cycles": missing,
        "not_yet_eligible_cycles_today": pending,
        "counts": {"archived": len(cycles), "complete": sum(r["status"] == "complete" for r in cycles),
                   "expected_due": len(due), "missing_due": len(missing),
                   "provider_time_known": sum(r["availability"]["provider_published_at"] is not None for r in cycles),
                   "first_seen_known": sum(r["availability"]["first_seen_at"] is not None for r in cycles),
                   "download_completed_known": sum(r["availability"]["download_completed_at"] is not None for r in cycles),
                   "ready_known": sum(r["availability"]["ready_at"] is not None for r in cycles)},
    }
    return result


def publish(index: dict) -> dict:
    # The aggregate CSV is append-only in normal operation. Preserve the exact
    # bytes used by this release so later appends cannot break its provenance.
    source_hash = index["source_manifest_csv_sha256"]
    if digest(CSV_PATH) != source_hash:
        raise ValueError("source manifest changed between build and publish")
    SOURCE_SNAPSHOTS.mkdir(parents=True, exist_ok=True)
    snapshot = SOURCE_SNAPSHOTS / f"{source_hash}.csv"
    source_bytes = CSV_PATH.read_bytes()
    if snapshot.exists() and snapshot.read_bytes() != source_bytes:
        raise ValueError("source manifest snapshot collision")
    snapshot.write_bytes(source_bytes)
    blob = canonical(index)
    identity = hashlib.sha256(blob).hexdigest()
    folder = OUT / "releases" / identity[:16]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "index.json"
    if target.exists():
        if target.read_bytes() != blob:
            raise ValueError("catalog release collision or mutation")
    else:
        temporary = target.with_suffix(".json.tmp")
        temporary.write_bytes(blob)
        temporary.replace(target)
    pointer = {"status": "complete", "catalog_schema_version": SCHEMA,
               "index_path": relative(target), "index_sha256": identity,
               "as_of_utc": index["as_of_utc"], "cycle_count": index["counts"]["archived"],
               "missing_expected_count": index["counts"]["missing_due"]}
    OUT.mkdir(parents=True, exist_ok=True)
    existing = OUT / "latest.json"
    if existing.is_file() and utc(json.loads(existing.read_text(encoding="utf-8"))["as_of_utc"]) > utc(index["as_of_utc"]):
        raise ValueError("refusing to move latest catalog pointer backward")
    temporary = OUT / "latest.json.tmp"
    temporary.write_text(json.dumps(pointer, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(OUT / "latest.json")
    return pointer


def verify_published(deep: bool = False) -> dict:
    pointer = json.loads((OUT / "latest.json").read_text(encoding="utf-8"))
    target = ROOT / pointer["index_path"]
    if relative(target) != pointer["index_path"] or digest(target) != pointer["index_sha256"]:
        raise ValueError("latest index path or SHA-256 invalid")
    index = json.loads(target.read_text(encoding="utf-8"))
    if index["catalog_schema_version"] != SCHEMA or index["as_of_utc"] != pointer["as_of_utc"]:
        raise ValueError("latest pointer and index disagree")
    for path_key, hash_key in (("input_contract_path", "input_contract_sha256"),
                               ("step1_verification_path", "step1_verification_sha256")):
        path = ROOT / index[path_key]
        if relative(path) != index[path_key] or digest(path) != index[hash_key]:
            raise ValueError(f"source reference changed: {path_key}")
    current_csv = ROOT / index["source_manifest_csv_path"]
    expected_csv_hash = index["source_manifest_csv_sha256"]
    snapshot_csv = SOURCE_SNAPSHOTS / f"{expected_csv_hash}.csv"
    if digest(current_csv) == expected_csv_hash:
        csv_source_status = "current_aggregate_matches_release"
    elif snapshot_csv.is_file() and digest(snapshot_csv) == expected_csv_hash:
        csv_source_status = "historical_snapshot_matches_release_current_aggregate_advanced"
    else:
        raise ValueError("source manifest CSV changed and no matching immutable snapshot exists")
    for row in index["cycles"]:
        for path_key, hash_key in (("manifest_path", "manifest_sha256"), ("cube_path", "cube_sha256")):
            if row[path_key] is None:
                continue
            path = ROOT / row[path_key]
            if relative(path) != row[path_key] or digest(path) != row[hash_key]:
                raise ValueError(f"cycle reference changed: {row['cycle_id']} {path_key}")
        if deep:
            for field in row["source_fields"]:
                path = ROOT / field["path"]
                if relative(path) != field["path"] or digest(path) != field["sha256"]:
                    raise ValueError(f"raw field changed: {row['cycle_id']} {field['param']}/{field['lead_hours']}")
        for key in ("first_seen_evidence", "first_field_evidence", "download_completed_evidence", "verified_evidence"):
            evidence = row["availability"].get(key)
            if evidence is None:
                continue
            path = ROOT / evidence["path"]
            if relative(path) != evidence["path"] or digest(path) != evidence["sha256"]:
                raise ValueError(f"time evidence changed: {row['cycle_id']} {key}")
        for key in ("first_attempt_evidence", "ready_evidence"):
            evidence = row["availability"].get(key)
            if evidence is None:
                continue
            path = ROOT / evidence["path"]
            if relative(path) != evidence["path"]:
                raise ValueError(f"unsafe time event path: {row['cycle_id']} {key}")
            if "sha256" in evidence:
                if digest(path) != evidence["sha256"]:
                    raise ValueError(f"time sidecar changed: {row['cycle_id']} {key}")
                continue
            lines = path.read_bytes().splitlines()
            if evidence["line_number"] > len(lines) or hashlib.sha256(lines[evidence["line_number"] - 1]).hexdigest() != evidence["line_sha256"]:
                raise ValueError(f"time event changed: {row['cycle_id']} {key}")
    cutoff = utc(index["as_of_utc"]) - timedelta(hours=DELAY_HOURS)
    due = expected_cycles(MONITOR_START, cutoff) if cutoff >= MONITOR_START else []
    complete = {r["cycle_id"] for r in index["cycles"] if r["status"] == "complete"}
    expected_missing = [c for c in due if c not in complete]
    if expected_missing != [r["cycle_id"] for r in index["missing_expected_cycles"]]:
        raise ValueError("missing-cycle inventory inconsistent")
    if (len(index["cycles"]) != pointer["cycle_count"] or len(expected_missing) != pointer["missing_expected_count"]
            or index["counts"]["expected_due"] != len(due)):
        raise ValueError("catalog counts inconsistent")
    return {"status": "passed", "as_of_utc": index["as_of_utc"],
            "index_sha256": pointer["index_sha256"], "cycle_count": len(index["cycles"]),
            "missing_expected_count": len(expected_missing), "raw_field_hashes_checked": deep,
            "source_manifest_csv_status": csv_source_status,
            "source_manifest_snapshot_path": relative(snapshot_csv) if snapshot_csv.is_file() else None}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--as-of-utc", help="fixed UTC snapshot time, e.g. 2026-09-29T18:00:00Z")
    parser.add_argument("--check-only", action="store_true", help="build and summarize without publishing")
    parser.add_argument("--verify-only", action="store_true", help="verify latest published catalog and its references")
    parser.add_argument("--deep", action="store_true", help="with --verify-only, hash every raw GRIB field")
    args = parser.parse_args()
    if args.verify_only:
        print(json.dumps(verify_published(deep=args.deep), ensure_ascii=False, indent=2))
        return
    as_of = utc(args.as_of_utc) if args.as_of_utc else datetime.now(timezone.utc)
    index = build(as_of)
    pointer = None if args.check_only else publish(index)
    print(json.dumps({"as_of_utc": index["as_of_utc"], "counts": index["counts"],
                      "missing_expected_cycles": index["missing_expected_cycles"], "pointer": pointer},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
