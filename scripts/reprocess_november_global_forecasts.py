"""Reprocess explicitly selected November IFS cycles as verified global releases."""

from argparse import ArgumentParser
from datetime import datetime, timezone
import sys
from pathlib import Path

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import polar_global_domain as global_domain
from scripts.activate_polar_g1_g2_forecasts import check_cycle, open_baseline
from src.member_b.automatic_forecasts import atomic_json, update_lock
from src.member_b.expanded_forecasts import ARCHIVE, INDEX, publish_recent
from src.member_b.vis_publish import digest, read


START = "2026111012"
END = "2026112606"
EXPECTED_CYCLES = 63
CYCLE_HOURS = ("00", "06", "12", "18")
PHYSICAL = ("u10", "v10", "u10_speed", "hs", "wind_valid", "wave_valid", "joint_valid")


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def progress(message):
    print(f"{timestamp()} {message}", flush=True)


def check_previous_coverage(previous, candidate):
    original_manifest = ROOT / previous["manifest_path"]
    original, updated = [
        (ROOT / entry["manifest_path"]).with_name("forecast_cube.nc")
        for entry in (previous, candidate)
    ]
    if (digest(original_manifest) != previous["manifest_sha256"] or
            digest(original) != read(original_manifest)["files"]["forecast_cube.nc"]):
        raise ValueError("Previous publication or physical cube changed")
    with (xr.open_dataset(original, engine="h5netcdf") as old,
          xr.open_dataset(updated, engine="h5netcdf") as new):
        np.testing.assert_array_equal(old.valid_time.values, new.valid_time.values)
        matched = new.sel(latitude=old.latitude.values, longitude=np.mod(old.longitude.values, 360))
        covered = (old.domain_covered.values.astype(bool) if "domain_covered" in old
                   else np.ones((old.sizes["latitude"], old.sizes["longitude"]), dtype=bool))
        for field in PHYSICAL:
            np.testing.assert_array_equal(old[field].values[:, covered], matched[field].values[:, covered])
        return int(covered.sum())


def preflight(cycles):
    for cycle in cycles:
        archive = read(ARCHIVE / cycle / "manifest.json")
        if (archive["status"] != "complete" or archive["cycle"] != cycle or
                not archive["verification"]["verified_utc"] or len(archive["files"]) != 75 or
                not all((ROOT / entry["path"]).is_file() for entry in archive["files"])):
            raise ValueError(f"{cycle}: local source archive is incomplete")


def stage_cycle(cycle, previous, thresholds):
    candidate = None

    def capture(path, index):
        nonlocal candidate
        if path != INDEX:
            raise ValueError(f"Invalid publication destination: {path}")
        candidate = {**index["cycles"][cycle], "origin": "全球重算发布"}

    result = publish_recent(capture, limit=0, domain=global_domain.DOMAIN, fixed_cycles=(cycle,))
    if candidate is None or result["status"] != "published" or result["published"] != [cycle]:
        raise RuntimeError(f"Global staging failed: {result}")
    progress(f"{cycle} staged {candidate['run_id']}; checking published grid and prior overlap")
    evidence = check_cycle(cycle, candidate, thresholds, global_domain)
    old_cells = check_previous_coverage(previous, candidate)
    if evidence["UTC_months"] != [11]:
        raise ValueError(f"{cycle}: unexpected month of effective times")
    return {
        "status": "validated",
        "validation_utc": timestamp(),
        "old": previous,
        "new": candidate,
        "source_archive": evidence["archive"],
        "frames": evidence["frames"],
        "event_count": evidence["event_count"],
        "previous_covered_cells": old_cells,
        "global_covered_cells": int(global_domain.COVERED.sum()),
        "physical_overlap": "exact",
        "checked_global_points": len(evidence["checked_points"]),
    }


def main():
    parser = ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--days", nargs="+", type=int, metavar="DD",
                           help="November UTC days to rebuild, with four archived cycles per day")
    selection.add_argument("--cycles", nargs="+", metavar="YYYYMMDDHH",
                           help="individual archived November UTC cycles to rebuild")
    parser.add_argument("--retry-failures", action="store_true",
                        help="retry any prior failures for the same selection")
    options = parser.parse_args()
    if options.days is not None:
        days = sorted(set(options.days))
        if days[0] < 10 or days[-1] > 26:
            parser.error("Select November UTC days from 10 through 26")
        cycles = tuple(f"202611{day:02d}{hour}" for day in days for hour in CYCLE_HOURS)
        scope = "_".join(f"{day:02d}" for day in days)
    else:
        cycles = tuple(sorted(set(options.cycles)))
        if any(len(cycle) != 10 or not cycle.isascii() or not cycle.isdecimal() or
               not START <= cycle <= END or cycle[-2:] not in CYCLE_HOURS for cycle in cycles):
            parser.error("Select 2026 November UTC cycles as YYYYMMDDHH inside the frozen index window")
        scope = "cycles_" + "_".join(cycle[6:] for cycle in cycles)
    receipt = global_domain.AUDIT / f"november_{scope}_global_forecast_reprocessing.json"
    with update_lock():
        index = read(INDEX)
        starting_entries = index["cycles"].copy()
        window = [cycle for cycle in starting_entries if START <= cycle <= END]
        if len(window) != EXPECTED_CYCLES or "2026111212" in window or max(starting_entries) != END:
            raise ValueError("The expected frozen forecast index does not match the cutoff window")
        missing = sorted(set(cycles) - set(window))
        if missing:
            raise ValueError(f"Requested UTC cycles are missing from the frozen index: {', '.join(missing)}")
        pending = [cycle for cycle in cycles if starting_entries[cycle].get("domain_id") != global_domain.DOMAIN]
        report = read(receipt) if receipt.is_file() else {
            "created_utc": timestamp(), "window_utc": [START, END], "cycle_count": len(cycles),
            "already_global_at_start": [cycle for cycle in cycles if cycle not in pending],
            "targets": pending, "cycles": {},
        }
        if (report["window_utc"] != [START, END] or report["cycle_count"] != len(cycles)
                or not set(pending) <= set(report["targets"]) <= set(cycles)):
            raise ValueError("Unexpected targets in the frozen batch")
        preflight(pending)
        thresholds = open_baseline(global_domain)
        report.update(status="running", updated_utc=timestamp())
        atomic_json(receipt, report)
        progress(f"Batch started: {len(pending)} pending, receipts at {receipt.relative_to(ROOT)}")
        for number, cycle in enumerate(pending, 1):
            if (report["cycles"].get(cycle, {}).get("status") == "failed" and not options.retry_failures):
                progress(f"{cycle} has a previous failure; retry with --retry-failures")
                continue
            previous = starting_entries[cycle]
            progress(f"Building {cycle} ({number}/{len(pending)})")
            try:
                row = stage_cycle(cycle, previous, thresholds)
            except (OSError, ValueError, AssertionError, KeyError, RuntimeError) as exc:
                row = {"status": "failed", "at_utc": timestamp(), "old": previous,
                       "error": f"{type(exc).__name__}: {exc}"}
                report["cycles"][cycle] = row
                report["updated_utc"] = timestamp()
                atomic_json(receipt, report)
                progress(f"{cycle} failed before publication: {row['error']}")
                continue
            report["cycles"][cycle] = row
            report["updated_utc"] = timestamp()
            atomic_json(receipt, report)
            if read(INDEX) != index:
                raise ValueError("The live index changed during locked publication")
            index = {**index, "cycles": {**index["cycles"], cycle: row["new"]}}
            atomic_json(INDEX, index)
            progress(f"Published {cycle}: {row['frames']} frames, {row['event_count']} events")

        final = read(INDEX)["cycles"]
        unchanged = set(starting_entries) - set(pending)
        if set(final) != set(starting_entries) or any(final[cycle] != starting_entries[cycle] for cycle in unchanged):
            raise ValueError("Reprocessing changed an unrelated forecast entry")
        remaining = [cycle for cycle in cycles if final[cycle].get("domain_id") != global_domain.DOMAIN]
        for cycle in report["targets"]:
            if cycle not in remaining and report["cycles"].get(cycle, {}).get("new") != final[cycle]:
                raise ValueError(f"{cycle}: global entry does not match its validation receipt")
        report.update(status="incomplete" if remaining else "complete", updated_utc=timestamp(),
                      global_cycles=len(cycles) - len(remaining), remaining=remaining)
        atomic_json(receipt, report)
        progress(f"Final verified index: {report['global_cycles']}/{len(cycles)} global, {len(remaining)} remaining")
        return bool(remaining)


if __name__ == "__main__":
    raise SystemExit(main())
