"""Retrieve only the frozen P4-03A September and October CDS requests."""
import argparse
from collections import Counter
from contextlib import contextmanager
import os
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import numpy as np
import xarray as xr

from src.member_a.download_p4_02_boundary import (
    ACTIVE, client_for, now, remote_record, request_hash, safe_error, verify_file, write,
)
from src.member_b.stage3_handoff_reader import digest, read_json

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT/"outputs/p4_03a_audit/p4-03a-20261106-v1/reference_requests.json"
RAW = ROOT/"data/raw/era5/p4_03_reference"
STATE = ROOT/"outputs/p4_03b_audit"
VERSION = {"0001": "ERA5", "0005": "ERA5T"}


def requests():
    manifest = read_json(PLAN.with_name("manifest.json"))
    if digest(PLAN) != manifest["files"][PLAN.name]:
        raise ValueError("Frozen reference plan changed")
    for row in read_json(PLAN)["requests"]:
        if row["scope"] != "first_batch":
            continue
        kind = row["request_id"].rsplit("-", 1)[-1]
        yield {**row, "kind": kind, "native_grid_degrees": .25 if kind == "wind" else .5,
               "request_sha256": request_hash(row["request"]),
               "target": RAW/row["request_id"]/"reference.nc"}


def version_by_time(ds, time_name):
    """Require explicit experiment version evidence, with no inferred promotion."""
    if "expver" not in ds or ds.expver.dims not in ((), (time_name,)):
        raise ValueError("Missing or ambiguous per-time expver")
    values = np.broadcast_to(ds.expver.values, (ds.sizes[time_name],))
    versions = []
    for value in values:
        if isinstance(value, bytes):
            value = value.decode("ascii")
        code = str(value).strip().zfill(4)
        if code not in VERSION:
            raise ValueError(f"Unknown expver: {code}")
        versions.append(VERSION[code])
    return versions


def verify_reference(path, record):
    result = verify_file(path, record)
    with xr.open_dataset(path, engine="h5netcdf") as ds:
        time_name = "valid_time" if "valid_time" in ds.coords else "time"
        versions = version_by_time(ds, time_name)
        for name in result["variables"]:
            values = ds[name].values
            if np.isinf(values).any() or not np.isfinite(values).any(axis=(1, 2)).all():
                raise ValueError(f"Invalid or wholly missing field frame: {name}")
        result["reference_versions_by_time"] = {
            np.datetime_as_string(t, unit="s")+"Z": version
            for t, version in zip(ds[time_name].values, versions)
        }
    return result


@contextmanager
def lock(state=None):
    state = Path(state) if state is not None else STATE
    state.mkdir(parents=True, exist_ok=True)
    with (state/".download.lock").open("a+b") as stream:
        if not stream.tell():
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def prepare(record):
    target = record["target"]
    ref = target.parent/"request.json"
    payload = {k: v for k, v in record.items() if k != "target"}
    if ref.is_file() and read_json(ref) != payload:
        raise ValueError(f"Request changed: {record['request_id']}")
    if not ref.is_file():
        write(ref, payload)
    status_path = target.parent/"download_status.json"
    status = read_json(status_path) if status_path.is_file() else {
        "request_id": record["request_id"], "request_sha256": record["request_sha256"],
        "status": "prepared",
    }
    if status["request_sha256"] != record["request_sha256"]:
        raise ValueError(f"Status belongs to another request: {record['request_id']}")
    if not status_path.is_file():
        write(status_path, status)
    return status_path, status


def discover(client, records, cache):
    jobs = client.get_jobs(limit=100, sortby="-created",
                           status=["accepted", "running", "successful"]).json["jobs"]
    dataset = records[0]["dataset"]
    wanted = {record["request_sha256"] for record in records}
    recovered = {}
    active = 0
    for job in jobs:
        if job.get("processID") != dataset:
            continue
        active += job["status"] in ACTIVE
        jid = job["jobID"]
        if jid not in cache:
            details = client.get_remote(jid).json
            ids = details["metadata"]["request"]["ids"]
            cache[jid] = request_hash(ids)
    for job in sorted(jobs, key=lambda item: item["status"] not in ACTIVE):
        jid = job["jobID"]
        key = cache.get(jid)
        if job.get("processID") == dataset and key in wanted:
            recovered.setdefault(key, jid)
    return active, recovered


def step(client, records, submit, *, state=None, plan=None, verifier=None):
    state = Path(state) if state is not None else STATE
    plan = Path(plan) if plan is not None else PLAN
    verify = verifier if verifier is not None else verify_reference
    pending = []
    for record in records:
        target = record["target"]
        path, status = prepare(record)
        if target.exists():
            try:
                result = verify(target, record)
                if status.get("sha256") != result["sha256"] or not status.get("retrieved_at_utc"):
                    raise ValueError("Missing receipt or local file hash mismatch")
                status.update(status="verified", verification=result)
            except (ValueError, OSError) as exc:
                status.update(status="existing_file_rejected", **safe_error(exc))
            write(path, status)
        else:
            pending.append((record, path, status))
    if pending:
        cache_path = state/"remote_request_cache.json"
        cache = read_json(cache_path) if cache_path.is_file() else {}
        try:
            active, recovered = discover(client, records, cache)
        finally:
            write(cache_path, cache)
        # Reserve at most one small-domain submission each step and one active P4-03 job.
        waiting = any(status.get("cds_job_id") or record["request_sha256"] in recovered
                      or status.get("submission_intent_utc") for record, _, status in pending)
        for record, path, status in pending:
            target = record["target"]
            try:
                jid = status.get("cds_job_id") or recovered.get(record["request_sha256"])
                if not jid and status.get("submission_intent_utc"):
                    raise ValueError("Prior submission unresolved. Recover its exact CDS job before retry.")
                if not jid and submit and not waiting and active < 3:
                    status.update(status="submitting", submission_intent_utc=now())
                    write(path, status)
                    waiting = True
                    jid = client.submit(record["dataset"], record["request"]).request_id
                if not jid:
                    status["status"] = "waiting_for_capacity" if submit else "prepared"
                    write(path, status)
                    continue
                status["cds_job_id"] = jid
                write(path, status)
                remote = client.get_remote(jid)
                details = remote_record(remote, record)
                status["remote_status"] = details["status"]
                if details["status"] == "successful":
                    stage = target.with_name(f"{target.name}.{uuid4().hex}.part")
                    remote.download(str(stage))
                    result = verify(stage, record)
                    retrieved = now()
                    status.update(status="validated_before_link", retrieved_at_utc=retrieved,
                                  sha256=result["sha256"], verification=result)
                    write(path, status)
                    os.link(stage, target)
                    stage.unlink()
                    status["status"] = "verified"
                elif details["status"] in ACTIVE:
                    status["status"] = "waiting_for_cds"
                else:
                    status.update(status="remote_terminal_state", **safe_error(
                        RuntimeError(str(details.get("message", "Remote job terminated")))))
            except Exception as exc:
                status.update(status="blocked", **safe_error(exc))
            write(path, status)
    result = {
        "updated_at_utc": now(),
        "plan_sha256": digest(plan),
        "requests": [read_json(row["target"].parent/"download_status.json") for row in records],
    }
    result["counts"] = dict(Counter(row["status"] for row in result["requests"]))
    write(state/"download_status.json", result)
    print(result["counts"], flush=True)
    return result["counts"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--submit", action="store_true")
    parser.add_argument("--follow-minutes", type=int, default=0)
    args = parser.parse_args()
    records = list(requests())
    deadline = monotonic() + 60*args.follow_minutes
    with lock():
        client = client_for(25)
        while True:
            try:
                counts = step(client, records, args.submit)
            except Exception as exc:
                write(STATE/"download_error.json", {"updated_at_utc": now(), **safe_error(exc)})
                print(safe_error(exc), flush=True)
                break
            if counts.get("verified") == len(records) or monotonic() >= deadline:
                break
            if any(key in counts for key in ("blocked", "remote_terminal_state", "existing_file_rejected")):
                break
            sleep(30)


if __name__ == "__main__":
    main()
