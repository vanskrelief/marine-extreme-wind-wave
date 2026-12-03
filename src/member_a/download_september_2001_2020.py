"""按年下载 2001—2020 年 9 月 ERA5 风、浪，失败重试并写逐年覆盖表。

运行：python -m src.member_a.download_september_2001_2020 --workers 2 --attempts 3
可中断后重跑；已核查且哈希不变的文件由下载模块自动跳过。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import datetime, timezone
import json
import subprocess
import sys
import time

from .trial_download_climatology import ROOT, raw_folder, save_json


BASE = ROOT / "data/raw/era5/climatology_2001_2020"
COLUMNS = [
    "year", "month", "status", "expected_times", "wind_actual_times", "wave_actual_times",
    "wind_missing_times", "wave_missing_times", "wind_duplicate_times", "wave_duplicate_times",
    "wind_valid_samples", "wave_valid_samples", "joint_valid_samples",
    "wind_missing_samples", "wave_missing_samples", "joint_missing_samples",
    "wind_sha256", "wave_sha256", "error",
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def row_for(year: int, error: str = "") -> dict:
    folder = raw_folder(year, 9)
    row = {key: "" for key in COLUMNS}
    row.update(year=year, month=9, status="pending", expected_times=240, error=error)
    report_path = folder / "trial_verification.json"
    if not report_path.is_file():
        row["status"] = "failed" if error else "pending"
        return row
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("status") != "passed" or report.get("year") != year or report.get("month") != 9:
        row["status"] = "failed" if error else "incomplete"
        return row
    row.update(status="passed", error="")
    for kind in ("wind", "wave"):
        stamp = report["time"][kind]
        row[f"{kind}_actual_times"] = stamp["actual_times"]
        row[f"{kind}_missing_times"] = stamp["missing_times"]
        row[f"{kind}_duplicate_times"] = stamp["duplicate_times"]
        row[f"{kind}_sha256"] = report["files"][kind]["sha256"]
        row[f"{kind}_valid_samples"] = report["validity"][f"{kind}_valid_count"]
        row[f"{kind}_missing_samples"] = report["validity"][f"{kind}_missing_count"]
    row["joint_valid_samples"] = report["validity"]["joint_valid_count"]
    row["joint_missing_samples"] = report["validity"]["joint_missing_count"]
    return row


def write_coverage(years: list[int], errors: dict[int, str]) -> None:
    path = BASE / "september_coverage_2001_2020.csv"
    staged = path.with_name(path.name + ".tmp")
    with staged.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        for year in years:
            writer.writerow(row_for(year, errors.get(year, "")))
    staged.replace(path)


def command(action: str, year: int) -> tuple[int, str]:
    result = subprocess.run([sys.executable, "-m", "src.member_a.trial_download_climatology",
                             action, "--year", str(year), "--month", "9"],
                            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return result.returncode, (result.stderr or result.stdout).strip()[-1200:]


def run_year(year: int, attempts: int) -> tuple[int, str]:
    folder = raw_folder(year, 9)
    history_path = folder / "batch_attempts.json"
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.is_file() else []
    for attempt in range(1, attempts + 1):
        started = now()
        code, message = command("--download", year)
        entry = {"attempt": len(history) + 1, "started_utc": started,
                 "finished_utc": now(), "download_exit_code": code, "download_message": message}
        if code == 0:
            verify_code, verify_message = command("--verify", year)
            entry.update(verify_exit_code=verify_code, verify_message=verify_message)
            history.append(entry)
            save_json(history_path, history)
            if verify_code == 0:
                return year, ""
            # 原文件已存在但内容核验失败时保留证据，不自动删除或覆盖。
            return year, f"verification failed: {verify_message}"
        history.append(entry)
        save_json(history_path, history)
        if attempt < attempts:
            time.sleep(min(30 * attempt, 120))
    return year, f"download failed after {attempts} attempts: {history[-1]['download_message']}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--start-year", type=int, default=2001)
    parser.add_argument("--end-year", type=int, default=2020)
    args = parser.parse_args()
    if not (1 <= args.workers <= 3 and 1 <= args.attempts <= 5
            and 2001 <= args.start_year <= args.end_year <= 2020):
        parser.error("workers=1–3，attempts=1–5，年份须为 2001—2020")
    years = list(range(args.start_year, args.end_year + 1))
    errors: dict[int, str] = {}
    write_coverage(years, errors)
    print(f"开始 9 月 {years[0]}—{years[-1]} 年下载，workers={args.workers}", flush=True)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_year, year, args.attempts): year for year in years}
        for future in as_completed(futures):
            year = futures[future]
            try:
                _, error = future.result()
            except Exception as exc:
                error = f"runner: {type(exc).__name__}: {exc}"
            if error:
                errors[year] = error
            write_coverage(years, errors)
            print(f"{year}: {'FAILED ' + error if error else 'PASSED'}", flush=True)
    passed = sum(row_for(year, errors.get(year, ""))["status"] == "passed" for year in years)
    save_json(BASE / "september_batch_summary.json", {
        "updated_utc": now(), "years": years, "passed_years": passed,
        "total_years": len(years), "failed_years": sorted(errors),
        "coverage_file": "september_coverage_2001_2020.csv",
    })
    print(f"完成：{passed}/{len(years)} 年通过", flush=True)
    if passed != len(years):
        sys.exit(1)


if __name__ == "__main__":
    main()
