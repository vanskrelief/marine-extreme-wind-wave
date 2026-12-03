"""按年补齐 2001—2020 年 7 月 ERA5 风浪，失败重试并持续写覆盖表。

运行：python -m src.member_a.download_july_2001_2020
默认两个年份并行，每年风、浪分别请求；可用 --workers 1 降低 CDS 并发。
中断后再次运行会跳过已下载且哈希不变的文件，并重新核查每年。
"""

from __future__ import annotations

import argparse
import csv
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import pandas as pd

from .trial_download_climatology import ROOT, open_raw, raw_folder, save_json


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


def raw_path(year: int, kind: str) -> Path:
    return raw_folder(year, 7) / kind / f"era5_{year:04d}07_{kind}.nc"


def year_row(year: int, error: str = "") -> dict:
    folder = raw_folder(year, 7)
    report_path = folder / "trial_verification.json"
    row = {column: "" for column in COLUMNS}
    row.update(year=year, month=7, expected_times=248, status="pending", error=error)
    if report_path.is_file():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if report.get("status") == "passed" and report.get("year") == year:
            row.update(status="passed", wind_actual_times=report["time"]["wind"]["actual_times"],
                       wave_actual_times=report["time"]["wave"]["actual_times"],
                       wind_missing_times=report["time"]["wind"]["missing_times"],
                       wave_missing_times=report["time"]["wave"]["missing_times"],
                       wind_duplicate_times=report["time"]["wind"]["duplicate_times"],
                       wave_duplicate_times=report["time"]["wave"]["duplicate_times"],
                       wind_valid_samples=report["validity"]["wind_valid_count"],
                       wave_valid_samples=report["validity"]["wave_valid_count"],
                       joint_valid_samples=report["validity"]["joint_valid_count"],
                       wind_missing_samples=report["validity"]["wind_missing_count"],
                       wave_missing_samples=report["validity"]["wave_missing_count"],
                       joint_missing_samples=report["validity"]["joint_missing_count"],
                       wind_sha256=report["files"]["wind"]["sha256"],
                       wave_sha256=report["files"]["wave"]["sha256"], error="")
            return row
    # 下载或验证失败时仍尽量记录已拿到的时次；不把文件存在当作已通过质量检查。
    datasets = {}
    for kind in ("wind", "wave"):
        path = raw_path(year, kind)
        if not path.is_file():
            continue
        try:
            dataset = open_raw(path)
            datasets[kind] = dataset
            actual = pd.DatetimeIndex(dataset.valid_time.values)
            expected = pd.date_range(f"{year:04d}-07-01", periods=248, freq="3h")
            row[f"{kind}_actual_times"] = len(actual)
            row[f"{kind}_missing_times"] = len(expected.difference(actual))
            row[f"{kind}_duplicate_times"] = int(actual.duplicated().sum())
        except Exception as exc:
            row["error"] = (row["error"] + f"; {kind} audit: {type(exc).__name__}").strip("; ")
    if "wind" in datasets and "wave" in datasets:
        try:
            wind, wave = datasets["wind"], datasets["wave"]
            if np.array_equal(wind.valid_time.values, wave.valid_time.values):
                selected = wind[["u10", "v10"]].sel(latitude=wave.latitude, longitude=wave.longitude)
                wind_valid = np.isfinite(selected.u10.values) & np.isfinite(selected.v10.values)
                wave_valid = np.isfinite(wave.swh.values)
                joint = wind_valid & wave_valid
                row.update(wind_valid_samples=int(wind_valid.sum()),
                           wave_valid_samples=int(wave_valid.sum()),
                           joint_valid_samples=int(joint.sum()),
                           wind_missing_samples=int(wind_valid.size - wind_valid.sum()),
                           wave_missing_samples=int(wave_valid.size - wave_valid.sum()),
                           joint_missing_samples=int(joint.size - joint.sum()))
        except Exception as exc:
            row["error"] = (row["error"] + f"; joint audit: {type(exc).__name__}").strip("; ")
    row["status"] = "incomplete" if not error else "failed"
    return row


def write_coverage(years: list[int], errors: dict[int, str]) -> None:
    BASE.mkdir(parents=True, exist_ok=True)
    target = BASE / "july_coverage_2001_2020.csv"
    temp = target.with_name(target.name + ".tmp")
    with temp.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        for year in years:
            writer.writerow(year_row(year, errors.get(year, "")))
    temp.replace(target)


def run_command(action: str, year: int) -> tuple[int, str]:
    process = subprocess.run(
        [sys.executable, "-m", "src.member_a.trial_download_climatology", action,
         "--year", str(year), "--month", "7"],
        cwd=ROOT, text=True, capture_output=True, encoding="utf-8", errors="replace",
    )
    message = (process.stderr or process.stdout).strip()
    return process.returncode, message[-1200:]


def run_year(year: int, attempts: int) -> tuple[int, str]:
    folder = raw_folder(year, 7)
    folder.mkdir(parents=True, exist_ok=True)
    history_path = folder / "batch_attempts.json"
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.exists() else []
    for attempt in range(1, attempts + 1):
        started = now()
        code, message = run_command("--download", year)
        entry = {"attempt": len(history) + 1, "started_utc": started,
                 "finished_utc": now(), "download_exit_code": code,
                 "download_message": message}
        if code == 0:
            verify_code, verify_message = run_command("--verify", year)
            entry.update(verify_exit_code=verify_code, verify_message=verify_message)
            history.append(entry)
            save_json(history_path, history)
            if verify_code == 0:
                return year, ""
            return year, f"verify: {verify_message}"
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
    if not (1 <= args.workers <= 3 and 1 <= args.attempts <= 5 and
            2001 <= args.start_year <= args.end_year <= 2020):
        parser.error("workers 须为 1–3，attempts 须为 1–5，年份须在 2001–2020 内")
    years = list(range(args.start_year, args.end_year + 1))
    errors: dict[int, str] = {}
    write_coverage(years, errors)
    print(f"开始 {years[0]}—{years[-1]} 年 7 月批量任务，workers={args.workers}", flush=True)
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
            print(f"{year}: {'FAILED '+error if error else 'PASSED'}", flush=True)
    passed = sum(year_row(year, errors.get(year, ""))["status"] == "passed" for year in years)
    save_json(BASE / "july_batch_summary.json", {
        "updated_utc": now(), "years": years, "passed_years": passed,
        "total_years": len(years), "failed_years": sorted(errors),
        "coverage_file": "july_coverage_2001_2020.csv",
    })
    print(f"完成：{passed}/{len(years)} 年通过", flush=True)
    if passed != len(years):
        sys.exit(1)


if __name__ == "__main__":
    main()
