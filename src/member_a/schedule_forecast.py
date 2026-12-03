"""Run ECMWF IFS 00/06/12/18 UTC archive cycles on a recurring local schedule.

The Windows Task Scheduler invokes ``--once`` every three hours. Each tick
retries recent incomplete cycles, logs outcomes, and atomically updates the
latest-complete pointer only after full source/cube verification.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import time

from .archive_forecast import BASE, ROOT, STEPS, archive, now, save, sha, verify_cycle


LOG = BASE / "scheduler_runs.jsonl"
STATUS = BASE / "scheduler_status.json"
LATEST = BASE / "latest_complete.json"
LOCK = BASE / ".scheduler.lock"


def refresh_manifest_csv() -> None:
    """Publish a compact status table without rereading large GRIB arrays."""
    path = BASE / "forecast_manifest.csv"
    staged = path.with_name(path.name + ".tmp")
    columns = ("cycle", "init_time", "status", "field_count", "lead_count",
               "verified_utc", "nc_sha256")
    with staged.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for source in sorted(BASE.glob("*/manifest.json")):
            record = json.loads(source.read_text(encoding="utf-8"))
            writer.writerow({"cycle": record.get("cycle"), "init_time": record.get("init_time"),
                             "status": record.get("status"), "field_count": len(record.get("files", [])),
                             "lead_count": len(record.get("required_lead_hours", [])),
                             "verified_utc": record.get("verification", {}).get("verified_utc"),
                             "nc_sha256": record.get("nc_sha256")})
    staged.replace(path)


def append_log(event: dict) -> None:
    BASE.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"time_utc": now(), **event}, ensure_ascii=False) + "\n")
        stream.flush()


@contextmanager
def single_instance():
    """Hold a one-byte OS lock so manual and scheduled runs cannot overlap."""
    import msvcrt

    BASE.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("another forecast scheduler run is active") from exc
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def eligible_cycles(instant: datetime, delay_hours: int = 8,
                    lookback_hours: int = 48) -> list[str]:
    if instant.tzinfo is None or delay_hours < 0 or lookback_hours <= delay_hours:
        raise ValueError("UTC-aware time and a lookback longer than the delay are required")
    latest = instant.astimezone(timezone.utc) - timedelta(hours=delay_hours)
    earliest = instant.astimezone(timezone.utc) - timedelta(hours=lookback_hours)
    day = latest.replace(hour=0, minute=0, second=0, microsecond=0)
    cycles = []
    while day >= earliest - timedelta(hours=18):
        for hour in (18, 12, 6, 0):
            cycle = day + timedelta(hours=hour)
            if earliest <= cycle <= latest:
                cycles.append(cycle.strftime("%Y%m%d%H"))
        day -= timedelta(days=1)
    return sorted(set(cycles), reverse=True)


def validate_pointer(pointer: dict) -> bool:
    try:
        cycle = pointer["cycle"]
        folder = BASE / cycle
        manifest = folder / "manifest.json"
        cube = folder / "forecast_cube.nc"
        if (pointer["status"] != "complete" or not manifest.is_file() or not cube.is_file()
                or sha(manifest) != pointer["manifest_sha256"]
                or sha(cube) != pointer["cube_sha256"]):
            return False
        record = json.loads(manifest.read_text(encoding="utf-8"))
        return record.get("status") == "complete" and record.get("cycle") == cycle
    except (KeyError, OSError, ValueError):
        return False


def pointer_for(cycle: str, record: dict, verified_utc: str) -> dict:
    folder = BASE / cycle
    return {"status": "complete", "cycle": cycle, "init_time": record["init_time"],
            "valid_time_start": record["init_time"],
            "valid_time_end": (datetime.strptime(cycle, "%Y%m%d%H").replace(tzinfo=timezone.utc)
                               + timedelta(hours=STEPS[-1])).isoformat().replace("+00:00", "Z"),
            "required_fields": record["required_fields"], "lead_hours": STEPS,
            "field_count": len(record["files"]),
            "manifest_path": (folder / "manifest.json").relative_to(ROOT).as_posix(),
            "manifest_sha256": sha(folder / "manifest.json"),
            "cube_path": (folder / "forecast_cube.nc").relative_to(ROOT).as_posix(),
            "cube_sha256": sha(folder / "forecast_cube.nc"),
            "verified_utc": verified_utc, "published_utc": now()}


def latest_complete() -> dict | None:
    if LATEST.is_file():
        pointer = json.loads(LATEST.read_text(encoding="utf-8"))
        if validate_pointer(pointer):
            return pointer
    for manifest in sorted(BASE.glob("*/manifest.json"), reverse=True):
        cycle = manifest.parent.name
        record = json.loads(manifest.read_text(encoding="utf-8"))
        if record.get("status") != "complete":
            continue
        try:
            check = verify_cycle(cycle, record)
        except Exception as exc:
            append_log({"event": "invalid_complete_cycle", "cycle": cycle,
                        "error_type": type(exc).__name__, "error": str(exc)[:1000]})
            continue
        pointer = pointer_for(cycle, record, check["verified_utc"])
        save(LATEST, pointer)
        return pointer
    return None


def publish_if_newer(cycle: str, record: dict) -> dict:
    if record.get("status") != "complete":
        raise ValueError("incomplete cycle cannot become latest")
    check = verify_cycle(cycle, record)
    current = latest_complete()
    if current is None or cycle > current["cycle"]:
        pointer = pointer_for(cycle, record, check["verified_utc"])
        save(LATEST, pointer)
        append_log({"event": "latest_published", "cycle": cycle,
                    "cube_sha256": pointer["cube_sha256"]})
        return pointer
    return current


def run_once(cycles: list[str] | None = None, max_cycles: int = 2,
             attempts: int = 2, delay_hours: int = 8,
             lookback_hours: int = 48) -> dict:
    if not (1 <= max_cycles <= 8 and 1 <= attempts <= 5):
        raise ValueError("max_cycles must be 1–8 and attempts 1–5")
    with single_instance():
        started = now()
        pointer = latest_complete()
        selected = cycles if cycles is not None else eligible_cycles(
            datetime.now(timezone.utc), delay_hours, lookback_hours)
        if cycles is None:
            selected = [cycle for cycle in selected if not (
                (BASE / cycle / "manifest.json").is_file()
                and json.loads((BASE / cycle / "manifest.json").read_text(encoding="utf-8")).get("status") == "complete")]
        selected = selected[:max_cycles]
        append_log({"event": "tick_started", "cycles": selected,
                    "previous_latest": pointer["cycle"] if pointer else None})
        results = []
        for cycle in selected:
            error = None
            for attempt in range(1, attempts + 1):
                append_log({"event": "cycle_attempt", "cycle": cycle, "attempt": attempt})
                try:
                    record = archive(cycle)
                    if record.get("status") != "complete":
                        raise ValueError(f"archive status {record.get('status')}; errors={record.get('errors')}")
                    pointer = publish_if_newer(cycle, record)
                    results.append({"cycle": cycle, "status": "complete", "attempt": attempt})
                    append_log({"event": "cycle_complete", "cycle": cycle, "attempt": attempt,
                                "cube_sha256": record["nc_sha256"]})
                    error = None
                    break
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    append_log({"event": "cycle_failed", "cycle": cycle,
                                "attempt": attempt, "error": error[:1500]})
                    if attempt < attempts:
                        time.sleep(min(60 * attempt, 180))
            if error is not None:
                results.append({"cycle": cycle, "status": "failed", "attempt": attempts,
                                "error": error[:1500]})
        refresh_manifest_csv()
        status = {"status": "failed" if any(r["status"] == "failed" for r in results) else "ok",
                  "started_utc": started, "finished_utc": now(), "attempted_cycles": results,
                  "latest_complete_cycle": pointer["cycle"] if pointer else None,
                  "latest_complete_path": LATEST.relative_to(ROOT).as_posix() if pointer else None}
        save(STATUS, status)
        append_log({"event": "tick_finished", **status})
        return status


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--cycle", action="append", help="specific YYYYMMDDHH cycle, repeatable")
    parser.add_argument("--max-cycles", type=int, default=2)
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument("--delay-hours", type=int, default=8)
    parser.add_argument("--lookback-hours", type=int, default=48)
    args = parser.parse_args()
    if args.status:
        print(json.dumps({"last_run": json.loads(STATUS.read_text(encoding="utf-8")) if STATUS.is_file() else None,
                          "latest_complete": json.loads(LATEST.read_text(encoding="utf-8")) if LATEST.is_file() else None},
                         ensure_ascii=False, indent=2))
        return
    if not args.once:
        parser.error("use --once or --status")
    result = run_once(args.cycle, args.max_cycles, args.attempts,
                      args.delay_hours, args.lookback_hours)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] == "failed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
