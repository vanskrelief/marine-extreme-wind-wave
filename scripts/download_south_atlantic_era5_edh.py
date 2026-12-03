"""Download the planned South Atlantic 80W--20E ERA5 files, with a two-file pilot gate."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

import aiohttp
import zarr
from numcodecs import blosc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.download_expanded_era5_edh import STORES, access_key, open_store
from scripts.south_atlantic_edh_subset import native_subset
import shutil
from scripts.verify_south_atlantic_era5 import verify
from scripts.edh_cache_integrity import install_decode_guard, quarantine_truncated_cache
from src.member_a.download_expanded_climatology import require, run_lock
from src.member_a.download_p4_02_boundary import now
from src.member_a.trial_download_climatology import sha256

DOMAIN = "s60_n00_w080_e020"
PLAN = ROOT / "docs/南大西洋80W-20E扩域_EDH下载计划.json"
ARCHIVE = ROOT / "data/raw/era5/expanded_climatology" / DOMAIN / "v1"
AUDIT = ROOT / "outputs/member_A_south_atlantic_era5_edh"
CACHE = AUDIT / "zarr_cache"
STATUS = AUDIT / "status.json"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # Windows readers/indexers may briefly hold the destination without delete
    # sharing. Keep the complete temporary JSON and retry the atomic replace.
    for attempt in range(15):
        try:
            temp.replace(path)
            break
        except PermissionError:
            if attempt == 14:
                raise
            time.sleep(.2 * (attempt + 1))


def planned_tasks():
    plan = read(PLAN)
    require(plan["proposed_domain_id"] == DOMAIN and
            plan["area_north_west_south_east"] == [0, -80, -60, 20], "Unexpected region in plan")
    tasks = plan["tasks"]
    expected = {(y, m, k) for y in range(2001, 2021) for m in (10, 11) for k in ("wind", "wave")}
    require(len(tasks) == 80 and {(t["year"], t["month"], t["kind"]) for t in tasks} == expected,
            "Plan must contain exactly 80 unique October/November wind/wave tasks")
    require([(t["year"], t["month"], t["kind"]) for t in tasks[:2]] ==
            [(2012, 10, "wind"), (2012, 10, "wave")], "Unexpected pilot order")
    for task in tasks:
        target = (ROOT / task["target_path"]).resolve()
        require(target.is_relative_to(ARCHIVE.resolve()) and target.name == "source.nc",
                "Planned target must remain within the new archive")
        require(target == ARCHIVE / str(task["year"]) / f"{task['month']:02d}" / task["kind"] / "source.nc",
                "Planned file path does not match the month and variable group")
        require(plan["source_groups"][task["kind"]]["source_zarr_url"] == STORES[task["kind"]],
                "Unexpected EDH source URL")
    return tasks


def export(source, path, task):
    for attempt in range(1, 4):
        try:
            subset = native_subset(source, task["year"], task["month"], task["kind"],
                                   west=280., east=380., north=0., south=-60., workers=3)
            subset.attrs["edh_zarr_encoding"] = repr({
                name: {key: source[name].encoding[key]
                       for key in ("compressor", "compressors", "filters", "chunks")
                       if key in source[name].encoding}
                for name in subset.data_vars
            })
            subset.attrs.update(domain_id=DOMAIN, bounds_geographic_nwse="0,-80,-60,20", bounds_unwrapped_nwse="0,280,-60,380")
            encoding = {name: {"zlib": True, "complevel": 2} for name in subset.data_vars}
            subset.to_netcdf(path, engine="h5netcdf", encoding=encoding)
            subset.close()
            return
        except (aiohttp.ClientError, OSError, TimeoutError) as exc:
            status = getattr(exc, "status", None)
            if attempt == 3 or status in (401, 403, 404, 429):
                raise
            print(f"Transient {type(exc).__name__} (HTTP {status}); retry {attempt + 1}/3", flush=True)
            rejected = quarantine_truncated_cache(CACHE, AUDIT / "truncated_cache")
            if rejected:
                print(f"Preserved {len(rejected)} incomplete cache chunks; re-fetching from EDH", flush=True)
            time.sleep(5 * attempt)


def quarantine(path, task, error, plan_hash, *, incomplete=False):
    """Preserve a rejected new-region export without changing any northern data."""
    require(path.resolve().is_relative_to(ARCHIVE.resolve()), "Quarantine source escaped new archive")
    identifier = uuid4().hex
    folder = ARCHIVE / "quarantine" / str(task["year"]) / f"{task['month']:02d}" / task["kind"]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"source.{identifier}.nc"
    require(target.resolve().is_relative_to(ARCHIVE.resolve()), "Quarantine target escaped new archive")
    row = {"task_id": task["task_id"], "year": task["year"], "month": task["month"],
           "kind": task["kind"], "domain_id": DOMAIN, "status": "quarantined",
           "plan_sha256": plan_hash, "quarantined_at_utc": now(),
           "original_path": task["target_path"], "path": target.relative_to(ROOT).as_posix(),
           "bytes": path.stat().st_size, "sha256": sha256(path),
           "error_type": type(error).__name__,
           "failure_scope": "incomplete_local_export" if incomplete else "local_quality_verification"}
    # Only the local verifier's ValueError text is eligible for diagnostics.
    if isinstance(error, ValueError):
        row["error"] = str(error)
    diagnostic = target.with_suffix(".diagnostic.json")
    row["diagnostic_path"] = diagnostic.relative_to(ROOT).as_posix()
    write(diagnostic, row)
    path.replace(target)
    receipt = path.with_name("receipt.json")
    if receipt.is_file():
        receipt.replace(target.with_suffix(".receipt.json"))
    write(path.parent / "quarantine.json", row)
    return row


def run(pilot_only=False, retry_quarantined=False):
    # Fetch multiple chunks concurrently, but serialize native Blosc decoding
    # through the process-local guard. Northern jobs keep their defaults.
    blosc.set_nthreads(1)
    zarr.config.set({"async.concurrency": 6, "threading.max_workers": 4})
    install_decode_guard()
    rejected = quarantine_truncated_cache(CACHE, AUDIT / "truncated_cache")
    if rejected:
        print(f"Preserved {len(rejected)} incomplete cache chunks before resuming", flush=True)
    print("EDH: Dask workers=3, Zarr fetch concurrency=6; guarded serial Blosc decoding", flush=True)
    tasks = planned_tasks()
    selected = tasks[:2] if pilot_only else tasks
    with run_lock(ARCHIVE), ExitStack() as stack:
        state = {"schema_version": "south-atlantic-edh-status-v1", "domain_id": DOMAIN,
                 "pid": os.getpid(), "status": "running", "started_at_utc": now(),
                 "plan_path": PLAN.relative_to(ROOT).as_posix(), "plan_sha256": sha256(PLAN),
                 "requested_files": len(selected), "total_planned_files": len(tasks),
                 "processed_files": 0, "verified_files": 0, "verified_bytes": 0,
                 "failed_files": 0, "failed_tasks": [], "pilot_status": "pending", "current": None,
                 "retry_quarantined": retry_quarantined}
        rows, failed_tasks, sources = [], [], {}
        # An explicit retry must not reuse the exact cached missing source chunk.
        active_cache = CACHE / ("retry-" + uuid4().hex) if retry_quarantined else CACHE

        def update(**fields):
            state.update(fields, updated_at_utc=now())
            write(STATUS, state)

        def checkpoint(processed, *, status="in_progress"):
            update(processed_files=processed, verified_files=len(rows),
                   verified_bytes=sum(row["bytes"] for row in rows),
                   failed_files=len(failed_tasks), failed_tasks=failed_tasks.copy())
            write(ARCHIVE / "download_manifest.json", {
                "domain_id": DOMAIN, "status": status, "expected_files": 80,
                "requested_files": len(selected), "processed_files": processed,
                "verified_files": len(rows), "failed_files": len(failed_tasks),
                "failed_tasks": failed_tasks.copy(), "updated_at_utc": now(),
                "plan_sha256": state["plan_sha256"], "files": rows.copy(),
            })

        def reject(path, task, error, index):
            failure = quarantine(path, task, error, state["plan_sha256"])
            failed_tasks.append(failure)
            update(stage="file_quarantined")
            checkpoint(index)
            print(f"  quarantined local QC failure; verified={len(rows)}, failed={len(failed_tasks)}", flush=True)
            if index <= 2:
                raise error

        update(stage="starting")
        try:
            key = access_key()
            for index, task in enumerate(selected, 1):
                path = ROOT / task["target_path"]
                part = path.with_suffix(".part")
                receipt = path.with_name("receipt.json")
                marker = path.with_name("quarantine.json")
                current = {name: task[name] for name in ("task_id", "year", "month", "kind", "phase", "target_path")}
                update(current=current, stage="checking_existing", current_task_number=index)
                print(f"[{index}/{len(selected)}] {task['year']}-{task['month']:02d} {task['kind']}", flush=True)
                previous = None
                if path.is_file() and receipt.is_file():
                    previous = read(receipt)
                    require(previous["sha256"] == sha256(path), "Previously verified file hash changed")
                    require((previous["year"], previous["month"], previous["kind"]) ==
                            (task["year"], task["month"], task["kind"]), "Previous receipt identity differs")
                    require(previous.get("plan_sha256", state["plan_sha256"]) == state["plan_sha256"],
                            "Previous receipt belongs to a different plan")
                staged = path if path.is_file() else part if part.is_file() else None
                validation = None
                if staged is not None:
                    update(stage="verifying_existing" if staged == path else "verifying_existing_partial_export")
                    try:
                        validation = verify(staged, task["year"], task["month"], task["kind"])
                    except ValueError as error:
                        reject(staged, task, error, index)
                        continue
                    except OSError as error:
                        # A crash may leave an incomplete HDF5 .part; preserve it,
                        # then perform a fresh export. A committed file error is fatal.
                        if staged != part:
                            raise
                        quarantine(staged, task, error, state["plan_sha256"], incomplete=True)
                        staged = None
                        update(stage="incomplete_partial_export_preserved")
                elif marker.is_file() and not retry_quarantined:
                    failure = read(marker)
                    if failure.get("status") == "quarantined":
                        require(failure["task_id"] == task["task_id"] and failure["domain_id"] == DOMAIN,
                                "Quarantine marker identity differs")
                        require(failure["plan_sha256"] == state["plan_sha256"],
                                "Quarantine marker belongs to a different plan")
                        failed_tasks.append({**failure, "skipped_existing_quarantine": True})
                        update(stage="skipping_existing_quarantine")
                        checkpoint(index)
                        print(f"  existing quarantine retained; verified={len(rows)}, failed={len(failed_tasks)}", flush=True)
                        if index <= 2:
                            raise ValueError("Pilot file remains quarantined; retry requires --retry-quarantined")
                        continue
                if staged is None:
                    if shutil.disk_usage(ROOT).free < 15 * 2**30:
                        raise OSError("Less than 15 GiB free; download paused before next export")
                    path.parent.mkdir(parents=True, exist_ok=True)
                    staged = part
                    update(stage="opening_remote_source")
                    if task["kind"] not in sources:
                        sources[task["kind"]] = stack.enter_context(open_store(task["kind"], key, cache=active_cache / task["kind"]))
                    update(stage="reading_remote_and_exporting")
                    export(sources[task["kind"]], staged, task)
                    update(stage="verifying_download")
                    try:
                        validation = verify(staged, task["year"], task["month"], task["kind"])
                    except ValueError as error:
                        reject(staged, task, error, index)
                        continue
                if previous is not None:
                    row = {**previous, "verified_at_utc": now(), "validation": validation,
                           "plan_sha256": state["plan_sha256"]}
                else:
                    row = {"year": task["year"], "month": task["month"], "kind": task["kind"],
                           "source_type": "EDH_export", "source_url": STORES[task["kind"]],
                           "domain_id": DOMAIN, "bounds_geographic_nwse": [0, -80, -60, 20],
                           "bounds_unwrapped_nwse": [0, 280, -60, 380],
                           "path": path.relative_to(ROOT).as_posix(), "bytes": staged.stat().st_size,
                           "sha256": sha256(staged), "verified_at_utc": now(), "validation": validation,
                           "plan_sha256": state["plan_sha256"]}
                if staged != path:
                    staged.replace(path)
                write(receipt, row)
                if marker.is_file():
                    old_marker = read(marker)
                    write(marker, {**old_marker, "status": "resolved", "resolved_at_utc": now(),
                                   "resolved_sha256": row["sha256"]})
                rows.append(row)
                update(stage="file_verified")
                checkpoint(index)
                print(f"  verified {row['bytes']:,} bytes; SHA-256 {row['sha256']}", flush=True)
                if index == 2:
                    require(len(rows) == 2 and not failed_tasks, "Pilot pair did not verify completely")
                    write(ARCHIVE / "pilot_manifest.json", {"domain_id": DOMAIN, "status": "verified",
                                                           "verified_at_utc": now(), "files": rows.copy()})
                    update(pilot_status="verified")
                    print("Pilot pair verified; continuing remaining files" if not pilot_only else "Pilot pair verified", flush=True)
            final_status = "partial_failure" if failed_tasks else "pilot_complete" if pilot_only else "complete"
            checkpoint(len(selected), status=final_status)
            update(status=final_status, stage="finished", finished_at_utc=now(), current=None)
            print(f"Finished {len(selected)} processed; {len(rows)} verified; {len(failed_tasks)} quarantined", flush=True)
            return state
        except Exception as exc:
            # Never serialize network exception strings, which may contain authentication details.
            update(status="failed", failed_at_utc=now(), error_type=type(exc).__name__,
                   http_status=getattr(exc, "status", None))
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot-only", action="store_true")
    parser.add_argument("--check-plan", action="store_true")
    parser.add_argument("--retry-quarantined", action="store_true",
                        help="Retry rejected tasks using a fresh remote cache; preserve earlier quarantines")
    args = parser.parse_args()
    if args.check_plan:
        print(f"Plan valid: {len(planned_tasks())} files; pilot order and target paths checked")
    else:
        try:
            result = run(args.pilot_only, retry_quarantined=args.retry_quarantined)
            if result["status"] == "partial_failure":
                sys.exit(2)
        except Exception as exc:
            sys.exit(f"EDH download stopped: {type(exc).__name__} (HTTP {getattr(exc, 'status', None)}); see status.json")
