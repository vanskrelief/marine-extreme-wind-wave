"""准备成员 A 多案例手工下载清单，并在文件到位后统一风浪与台风路径。

--prepare-requests 只写请求和待下载清单，绝不联网。
--process CASE_ID 在原件到位后生成 B 可读取的 case_cube.nc 和 UTC 路径表。
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .trial_download_climatology import (ROOT, CONTRACT, DATASET, open_raw,
                                         prepare, requests_for, save_json, sha256)


CONFIG = ROOT / "config/member_a_candidate_cases_v1.json"
OUT = ROOT / "data/processed/era5/candidate_cases"
CASE_KEYS = ("case_id", "storm_id", "name", "analysis_start_utc", "analysis_end_utc",
             "track_agency", "track_product", "track_quality_status", "data_status")


def load_config() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


def expected_times(case: dict) -> pd.DatetimeIndex:
    start = pd.Timestamp(case["analysis_start_utc"])
    end = pd.Timestamp(case["analysis_end_utc"])
    if start >= end or start.month != end.month or start.hour % 3 or end.hour % 3:
        raise ValueError(f"{case['case_id']}: 案例窗口必须在单月内、按 UTC 三小时边界")
    return pd.date_range(start, end, freq="3h").tz_localize(None)


def case_path(case: dict, key: str) -> Path:
    return ROOT / case[key]


def request_record(year: int, month: int, kind: str, contract: dict) -> dict:
    return {"dataset": DATASET,
            "source_url": "https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels",
            "request": requests_for(year, month, contract)[kind],
            "contract_version": contract["contract_version"]}


def prepare_requests() -> Path:
    """建立 9 月 20 年与两例 9 月风浪的逐文件请求；不提交 CDS。"""
    contract, cases = json.loads(CONTRACT.read_text(encoding="utf-8")), load_config()["cases"]
    items = []
    for year in range(2001, 2021):
        folder, _ = prepare(year, 9)
        for kind in ("wind", "wave"):
            file = folder / kind / f"era5_{year}09_{kind}.nc"
            items.append({"purpose": "september_baseline", "year": year, "month": 9,
                          "case_id": "", "kind": kind, "target_path": file.relative_to(ROOT).as_posix(),
                          "request_path": (folder / kind / "request.json").relative_to(ROOT).as_posix(),
                          "local_status": "present" if file.is_file() else "awaiting_manual_download"})
    for case in cases:
        if case["data_status"] == "ready_verified":
            continue
        year, month = int(case["analysis_start_utc"][:4]), int(case["analysis_start_utc"][5:7])
        for kind in ("wind", "wave"):
            file = case_path(case, f"{kind}_file")
            file.parent.mkdir(parents=True, exist_ok=True)
            record = request_record(year, month, kind, contract)
            record["case_id"] = case["case_id"]
            request = file.parent / "request.json"
            if request.exists() and json.loads(request.read_text(encoding="utf-8")) != record:
                raise ValueError(f"既有请求与清单不同：{request}")
            if not request.exists():
                save_json(request, record)
            items.append({"purpose": "candidate_case", "year": year, "month": month,
                          "case_id": case["case_id"], "kind": kind,
                          "target_path": file.relative_to(ROOT).as_posix(),
                          "request_path": request.relative_to(ROOT).as_posix(),
                          "local_status": "present" if file.is_file() else "awaiting_manual_download"})
    OUT.mkdir(parents=True, exist_ok=True)
    target = OUT / "manual_download_inventory.csv"
    with target.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(items[0]))
        writer.writeheader()
        writer.writerows(items)
    return target


def read_jma_annual_csv(path: Path, storm_number: str, year: int) -> pd.DataFrame:
    """按 JMA 位置表 CSV 公布的 1–11 列解析 UTC；不插值或换算风速。"""
    rows = []
    last_error = None
    for encoding in ("utf-8-sig", "cp932"):
        try:
            with path.open("r", encoding=encoding, newline="") as stream:
                source_rows = list(csv.reader(stream))
            for index, row in enumerate(source_rows, 1):
                if len(row) < 11 or not row[0].strip().isdigit():
                    continue
                if row[4].strip().zfill(4) != storm_number:
                    continue
                if int(row[0]) != year:
                    raise ValueError(f"{path.name}:{index} 年份与台风编号不符")
                timestamp = pd.Timestamp(year=int(row[0]), month=int(row[1]), day=int(row[2]),
                                         hour=int(row[3]), tz="UTC")
                latitude, longitude = float(row[7]), float(row[8])
                # Historical tracks can continue poleward or across 180°E
                # after leaving the study area (HINNAMNOR/PULASAN examples).
                if not (0 <= latitude <= 90 and 0 <= longitude <= 360):
                    raise ValueError(f"{path.name}:{index} 路径坐标越界")
                rows.append({"storm_id": f"20{storm_number}", "jma_number": storm_number,
                             "name": row[5].strip().upper(), "valid_time_utc": timestamp.isoformat(),
                             "latitude": latitude, "longitude": longitude,
                             "jma_grade": row[6].strip(), "central_pressure_hpa": row[9].strip(),
                             "jma_max_wind_kt": row[10].strip(), "source_row": index})
            break
        except UnicodeError as exc:
            last_error = exc
            rows = []
    if not rows:
        raise ValueError(f"未在 {path} 找到 {storm_number} 路径；编码错误：{last_error}")
    frame = pd.DataFrame(rows).sort_values("valid_time_utc")
    times = pd.DatetimeIndex(pd.to_datetime(frame.valid_time_utc, utc=True))
    if times.has_duplicates or not times.is_monotonic_increasing:
        raise ValueError(f"{storm_number} 路径时间重复或乱序")
    return frame


def normalize_track(case: dict, times: pd.DatetimeIndex, target_dir: Path) -> dict:
    source = case_path(case, "track_file")
    if case["track_product"] == "final_position_table_csv":
        points = read_jma_annual_csv(source, case["jma_number"], int(case["storm_id"][:4]))
        quality = "final"
    elif case["track_product"] == "provisional_position_table":
        points = pd.read_csv(source, dtype={"storm_id": str})
        points = points.rename(columns={"time_utc": "valid_time_utc"})
        quality = "provisional"
    else:
        raise ValueError(f"未知路径产品：{case['track_product']}")
    if not points.storm_id.astype(str).eq(case["storm_id"]).all():
        raise ValueError("路径的稳定编号与候选清单不一致")
    point_times = pd.DatetimeIndex(pd.to_datetime(points.valid_time_utc, utc=True).dt.tz_localize(None))
    if point_times.has_duplicates or point_times.hasnans:
        raise ValueError("路径时间重复或无效")
    points["valid_time_utc"] = point_times.strftime("%Y-%m-%dT%H:%M:%SZ")
    points["source_agency"] = "JMA"
    points["source_product"] = case["track_product"]
    points["quality_status"] = quality
    points["source_sha256"] = sha256(source)
    points.to_csv(target_dir / "track_points.csv", index=False, encoding="utf-8-sig")
    aligned = points.drop(columns=["valid_time_utc"]).set_index(point_times).reindex(times)
    aligned.insert(0, "valid_time_utc", times.strftime("%Y-%m-%dT%H:%M:%SZ"))
    aligned["storm_id"] = case["storm_id"]
    aligned["name"] = case["name"]
    aligned["source_agency"] = "JMA"
    aligned["source_product"] = case["track_product"]
    aligned["quality_status"] = np.where(aligned.latitude.notna(), quality, "no_source_fix")
    aligned.to_csv(target_dir / "track_at_era5_times.csv", index=False, encoding="utf-8-sig")
    return {"source_path": source.relative_to(ROOT).as_posix(), "source_sha256": sha256(source),
            "agency": "JMA", "product": case["track_product"], "quality_status": quality,
            "source_points": len(points), "exact_match_points_in_window": int(aligned.latitude.notna().sum()),
            "missing_source_fix_times": int(aligned.latitude.isna().sum()),
            "track_points_sha256": sha256(target_dir / "track_points.csv"),
            "track_at_era5_times_sha256": sha256(target_dir / "track_at_era5_times.csv")}


def build_cube(case: dict, times: pd.DatetimeIndex, target_dir: Path) -> dict:
    wind_path, wave_path = (case_path(case, key) for key in ("wind_file", "wave_file"))
    wind, wave = open_raw(wind_path), open_raw(wave_path)
    for kind, ds in (("wind", wind), ("wave", wave)):
        actual = pd.DatetimeIndex(ds.valid_time.values)
        if actual.has_duplicates or not times.isin(actual).all():
            raise ValueError(f"{case['case_id']}/{kind}: 缺少窗口时次或有重复")
    wind, wave = wind.sel(valid_time=times), wave.sel(valid_time=times)
    with xr.open_dataset(ROOT / "data/processed/era5/bavi_2026/case_cube.nc", engine="h5netcdf") as ref:
        for axis in ("latitude", "longitude"):
            if not np.array_equal(wave[axis].values, ref[axis].values):
                raise ValueError(f"{case['case_id']}: {axis} 与约定网格不一致")
            if not np.isin(wave[axis].values, wind[axis].values).all():
                raise ValueError(f"{case['case_id']}: 风场无法精确抽取到浪场{axis}")
    if any(wind[var].attrs.get("units") not in ("m/s", "m s**-1") for var in ("u10", "v10")):
        raise ValueError("风分量单位不是 m/s")
    if wave.swh.attrs.get("units") != "m":
        raise ValueError("有效波高单位不是 m")
    selected = wind[["u10", "v10"]].sel(latitude=wave.latitude, longitude=wave.longitude)
    u, v, hs = selected.u10.values, selected.v10.values, wave.swh.values
    if np.any(np.isfinite(hs) & (hs < 0)):
        raise ValueError("波高出现负值")
    wind_valid = np.isfinite(u) & np.isfinite(v)
    wave_valid = np.isfinite(hs)
    joint_valid = wind_valid & wave_valid
    dims = ("valid_time", "latitude", "longitude")
    cube = xr.Dataset({
        "u10": (dims, u, {"units": "m/s"}),
        "v10": (dims, v, {"units": "m/s"}),
        "u10_speed": (dims, np.where(wind_valid, np.hypot(u, v), np.nan), {"units": "m/s"}),
        "hs": (dims, hs, {"units": "m"}),
        "wind_valid": (dims, wind_valid.astype("uint8")),
        "wave_valid": (dims, wave_valid.astype("uint8")),
        "joint_valid": (dims, joint_valid.astype("uint8")),
    }, coords={"valid_time": times.values, "latitude": wave.latitude.values,
               "longitude": wave.longitude.values},
        attrs={"case_id": case["case_id"], "storm_id": case["storm_id"],
               "source": DATASET, "time_zone": "UTC", "sample_interval_hours": 3,
               "spatial_method": "exact_coordinate_selection_no_interpolation"})
    target = target_dir / "case_cube.nc"
    cube.to_netcdf(target, engine="h5netcdf")
    with xr.open_dataset(target, engine="h5netcdf") as reread:
        xr.testing.assert_equal(cube, reread.load())
    return {"wind_path": wind_path.relative_to(ROOT).as_posix(), "wind_sha256": sha256(wind_path),
            "wave_path": wave_path.relative_to(ROOT).as_posix(), "wave_sha256": sha256(wave_path),
            "cube_path": target.relative_to(ROOT).as_posix(), "cube_sha256": sha256(target),
            "expected_times": len(times), "actual_times": int(cube.sizes["valid_time"]),
            "wind_valid_samples": int(wind_valid.sum()), "wave_valid_samples": int(wave_valid.sum()),
            "joint_valid_samples": int(joint_valid.sum())}


def process(case_id: str) -> Path:
    case = next((c for c in load_config()["cases"] if c["case_id"] == case_id), None)
    if case is None:
        raise ValueError(f"未知候选案例：{case_id}")
    for key in ("wind_file", "wave_file", "track_file"):
        if not case_path(case, key).is_file():
            raise FileNotFoundError(f"缺少手工下载文件：{case_path(case, key)}")
    times = expected_times(case)
    target = OUT / case_id
    if case_path(case, "case_cube") != target / "case_cube.nc":
        raise ValueError(f"{case_id}: 候选清单中的统一风浪包路径不一致")
    if (target / "manifest.json").exists():
        raise FileExistsError(f"案例已处理，不覆盖：{target}")
    target.mkdir(parents=True, exist_ok=True)
    try:
        cube = build_cube(case, times, target)
        track = normalize_track(case, times, target)
        manifest = {"status": "prepared", "prepared_utc": datetime.now(timezone.utc).isoformat(),
                    **{key: case[key] for key in CASE_KEYS},
                    "track_quality_status": track["quality_status"], "data_status": "ready_verified",
                    "candidate_config_sha256": sha256(CONFIG), "processing_script_sha256": sha256(Path(__file__)),
                    "cube": cube, "track": track}
        save_json(target / "manifest.json", manifest)
    except Exception:
        # 保留已经生成的文件供诊断，不标记 prepared。
        raise
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--prepare-requests", action="store_true")
    group.add_argument("--process", metavar="CASE_ID")
    args = parser.parse_args()
    print(prepare_requests() if args.prepare_requests else process(args.process))


if __name__ == "__main__":
    main()
