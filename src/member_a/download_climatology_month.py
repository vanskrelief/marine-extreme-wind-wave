"""Download and verify only the requested 2001-2020 calendar month.

For this candidate expansion, run with --month 8. Each year uses the frozen
Member A request contract and receives its own wind/wave verification record.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import datetime, timezone
import json
import subprocess
import sys

import pandas as pd

from .trial_download_climatology import ROOT, raw_folder, save_json


COLUMNS = (
    "year", "month", "status", "expected_times", "wind_actual_times", "wave_actual_times",
    "wind_missing_times", "wave_missing_times", "wind_duplicate_times", "wave_duplicate_times",
    "wind_valid_samples", "wave_valid_samples", "joint_valid_samples",
    "wind_missing_samples", "wave_missing_samples", "joint_missing_samples",
    "wind_sha256", "wave_sha256", "error",
)


def coverage_row(year: int, month: int, error: str = "") -> dict:
    report_path = raw_folder(year, month) / "trial_verification.json"
    row = dict.fromkeys(COLUMNS, "")
    row.update(year=year, month=month, expected_times=pd.Period(f"{year}-{month:02d}").days_in_month * 8,
               status="failed" if error else "pending", error=error)
    if not report_path.is_file():
        return row
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("status") != "passed" or report.get("year") != year or report.get("month") != month:
        row["status"] = "failed" if error else "incomplete"
        return row
    row.update(status="passed", error="")
    for kind in ("wind", "wave"):
        row[f"{kind}_actual_times"] = report["time"][kind]["actual_times"]
        row[f"{kind}_missing_times"] = report["time"][kind]["missing_times"]
        row[f"{kind}_duplicate_times"] = report["time"][kind]["duplicate_times"]
        row[f"{kind}_valid_samples"] = report["validity"][f"{kind}_valid_count"]
        row[f"{kind}_missing_samples"] = report["validity"][f"{kind}_missing_count"]
        row[f"{kind}_sha256"] = report["files"][kind]["sha256"]
    row["joint_valid_samples"] = report["validity"]["joint_valid_count"]
    row["joint_missing_samples"] = report["validity"]["joint_missing_count"]
    return row


def write_coverage(years: list[int], month: int, errors: dict[int, str]) -> None:
    base = ROOT / "data/raw/era5/climatology_2001_2020"
    path = base / f"month_{month:02d}_coverage_2001_2020.csv"
    stage = path.with_suffix(".csv.tmp")
    with stage.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(coverage_row(year, month, errors.get(year, "")) for year in years)
    stage.replace(path)


def run_command(action: str, year: int, month: int) -> tuple[int, str]:
    result = subprocess.run(
        [sys.executable, "-m", "src.member_a.trial_download_climatology", action,
         "--year", str(year), "--month", str(month)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return result.returncode, (result.stderr or result.stdout).strip()[-800:]


def run_year(year: int, month: int, attempts: int) -> tuple[int, str]:
    folder = raw_folder(year, month)
    history_path = folder / "batch_attempts.json"
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.is_file() else []
    for _ in range(attempts):
        started = datetime.now(timezone.utc).isoformat()
        code, message = run_command("--download", year, month)
        entry = {"attempt": len(history) + 1, "started_utc": started,
                 "finished_utc": datetime.now(timezone.utc).isoformat(),
                 "download_exit_code": code, "download_message": message}
        if code == 0:
            verify_code, verify_message = run_command("--verify", year, month)
            entry.update(verify_exit_code=verify_code, verify_message=verify_message)
            history.append(entry)
            save_json(history_path, history)
            return year, "" if verify_code == 0 else f"verification failed: {verify_message}"
        history.append(entry)
        save_json(history_path, history)
    return year, f"download failed after {attempts} attempts: {history[-1]['download_message']}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", type=int, required=True)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument("--start-year", type=int, default=2001)
    parser.add_argument("--end-year", type=int, default=2020)
    args = parser.parse_args()
    if not (1 <= args.month <= 12 and 1 <= args.workers <= 3 and 1 <= args.attempts <= 5
            and 2001 <= args.start_year <= args.end_year <= 2020):
        parser.error("invalid month/workers/attempts/year range")
    years = list(range(args.start_year, args.end_year + 1))
    errors: dict[int, str] = {}
    write_coverage(years, args.month, errors)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_year, year, args.month, args.attempts): year for year in years}
        for future in as_completed(futures):
            year = futures[future]
            try:
                _, error = future.result()
            except Exception as exc:
                error = f"runner: {type(exc).__name__}: {exc}"
            if error:
                errors[year] = error
            write_coverage(years, args.month, errors)
            print(f"{year}-{args.month:02d}: {'FAILED ' + error if error else 'PASSED'}", flush=True)
    passed = sum(coverage_row(year, args.month, errors.get(year, ""))["status"] == "passed"
                 for year in years)
    save_json(ROOT / f"data/raw/era5/climatology_2001_2020/month_{args.month:02d}_batch_summary.json", {
        "updated_utc": datetime.now(timezone.utc).isoformat(), "month": args.month,
        "years": years, "passed_years": passed, "total_years": len(years),
        "failed_years": sorted(errors), "coverage_file": f"month_{args.month:02d}_coverage_2001_2020.csv",
    })
    if passed != len(years):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
