"""成员 A M2：一个日历月的 ERA5 风、浪分批试下载与原始数据核查。

在项目根目录运行：
  python -m src.member_a.trial_download_climatology --prepare
  python -m src.member_a.trial_download_climatology --download
  python -m src.member_a.trial_download_climatology --verify

--prepare 不联网；--download 需要本机 CDS API 凭据及已接受的数据集条款。
凭据只由 cdsapi 从本机配置读取，绝不写入项目文件。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import zipfile

import numpy as np
import pandas as pd
import xarray as xr


ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "config/member_a_climatology_contract_v1.json"
DATASET = "reanalysis-era5-single-levels"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def save_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def raw_folder(year: int, month: int) -> Path:
    return ROOT / f"data/raw/era5/climatology_2001_2020/{year:04d}/{month:02d}"


def requests_for(year: int, month: int, contract: dict) -> dict[str, dict]:
    n_days = pd.Period(f"{year:04d}-{month:02d}").days_in_month
    common = {
        "product_type": ["reanalysis"],
        "year": [f"{year:04d}"],
        "month": [f"{month:02d}"],
        "day": [f"{day:02d}" for day in range(1, n_days + 1)],
        "time": [f"{hour:02d}:00" for hour in contract["sample_hours_utc"]],
        "area": contract["area_north_west_south_east"],
        "data_format": "netcdf",
        "download_format": "unarchived",
    }
    variables = contract["source_variables"]
    return {
        "wind": {**common, "variable": [variables["wind_u"], variables["wind_v"]]},
        "wave": {**common, "variable": [variables["wave"]]},
    }


def prepare(year: int, month: int) -> tuple[Path, dict[str, dict]]:
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    if not (2001 <= year <= 2020) or not (1 <= month <= 12):
        raise ValueError("试下载年月必须位于 2001—2020 年基准期")
    folder = raw_folder(year, month)
    requests = requests_for(year, month, contract)
    for kind, request in requests.items():
        target = folder / kind
        target.mkdir(parents=True, exist_ok=True)
        request_record = {
            "dataset": DATASET,
            "source_url": "https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels",
            "request": request,
            "contract_version": contract["contract_version"],
        }
        request_path = target / "request.json"
        if request_path.exists():
            existing = json.loads(request_path.read_text(encoding="utf-8"))
            if existing != request_record:
                raise ValueError(f"既有请求与当前契约不同：{request_path}；请先创建新批次目录，不覆盖请求证据")
        else:
            save_json(request_path, request_record)
        status = target / "download_status.json"
        if not status.exists():
            save_json(status, {"status": "prepared_not_submitted", "dataset": DATASET,
                               "year": year, "month": month, "kind": kind})
    return folder, requests


def credential_exists() -> bool:
    import os
    return bool(os.environ.get("CDSAPI_KEY")) or (Path.home() / ".cdsapirc").is_file()


def download(year: int, month: int) -> None:
    folder, requests = prepare(year, month)
    if not credential_exists():
        raise RuntimeError("未发现本机 CDS API 凭据；请登录 CDS、接受数据集条款并配置 ~/.cdsapirc，勿发送密钥")
    import cdsapi

    client = cdsapi.Client(quiet=True, progress=False)
    for kind, request in requests.items():
        target = folder / kind
        final = target / f"era5_{year:04d}{month:02d}_{kind}.nc"
        status_path = target / "download_status.json"
        if final.exists():
            current_hash = sha256(final)
            old_status = json.loads(status_path.read_text(encoding="utf-8"))
            if old_status.get("status") == "verified" and old_status.get("sha256") == current_hash:
                continue
            old_status.update(status="existing_file_requires_verification",
                              path=final.relative_to(ROOT).as_posix(),
                              bytes=final.stat().st_size, sha256=current_hash)
            save_json(status_path, old_status)
            continue
        staged = target / f"era5_{year:04d}{month:02d}_{kind}.part"
        if staged.exists():
            staged.unlink()
        started = utc_now()
        save_json(status_path, {"status": "submitted", "dataset": DATASET, "year": year,
                                "month": month, "kind": kind, "submitted_utc": started,
                                "request_path": (target / "request.json").relative_to(ROOT).as_posix()})
        try:
            client.retrieve(DATASET, request, str(staged))
            if zipfile.is_zipfile(staged):
                raise ValueError("CDS 返回 ZIP；保留 .part 待人工核查，未把 ZIP 冒充 NetCDF")
            if not staged.is_file() or staged.stat().st_size == 0:
                raise ValueError("下载文件为空")
            # 下载完成只表示收到字节；--verify 通过后才更新为 verified。
            staged.replace(final)
            save_json(status_path, {"status": "downloaded_unverified", "dataset": DATASET,
                                    "year": year, "month": month, "kind": kind,
                                    "submitted_utc": started, "completed_utc": utc_now(),
                                    "request_path": (target / "request.json").relative_to(ROOT).as_posix(),
                                    "path": final.relative_to(ROOT).as_posix(),
                                    "bytes": final.stat().st_size, "sha256": sha256(final)})
        except Exception as error:
            save_json(status_path, {"status": "failed", "dataset": DATASET, "year": year,
                                    "month": month, "kind": kind, "submitted_utc": started,
                                    "failed_utc": utc_now(), "error_type": type(error).__name__,
                                    "error": str(error)[:1000],
                                    "partial_path": staged.relative_to(ROOT).as_posix() if staged.exists() else None})
            raise


def open_raw(path: Path) -> xr.Dataset:
    # 当前案例为 h5netcdf 可读；新 CDS NetCDF4 也允许 netcdf4 引擎读取。
    for engine in ("h5netcdf", "netcdf4"):
        try:
            with xr.open_dataset(path, engine=engine) as source:
                return source.load()
        except (OSError, ValueError):
            pass
    raise ValueError(f"无法按 NetCDF 读取 {path.name}")


def check_times(ds: xr.Dataset, year: int, month: int, label: str) -> dict:
    if "valid_time" not in ds.coords:
        raise ValueError(f"{label} 缺少 valid_time 坐标")
    actual = pd.DatetimeIndex(ds.valid_time.values)
    end_day = pd.Period(f"{year:04d}-{month:02d}").days_in_month
    expected = pd.date_range(f"{year:04d}-{month:02d}-01", periods=end_day * 8, freq="3h")
    if not actual.equals(expected):
        missing = expected.difference(actual)
        extra = actual.difference(expected)
        raise ValueError(f"{label} 时次不符：实际 {len(actual)}，预期 {len(expected)}，"
                         f"缺 {len(missing)}，多出 {len(extra)}，重复 {int(actual.duplicated().sum())}")
    return {"expected_times": len(expected), "actual_times": len(actual),
            "first_utc": actual[0].isoformat() + "Z", "last_utc": actual[-1].isoformat() + "Z",
            "missing_times": 0, "duplicate_times": 0}


def check_grid(ds: xr.Dataset, latitude: np.ndarray, longitude: np.ndarray, label: str) -> None:
    for coord, expected in (("latitude", latitude), ("longitude", longitude)):
        if coord not in ds.coords or not np.array_equal(ds[coord].values, expected):
            raise ValueError(f"{label} 的 {coord} 坐标与约定网格不一致")


def verify(year: int, month: int) -> dict:
    folder, _ = prepare(year, month)
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    paths = {kind: folder / kind / f"era5_{year:04d}{month:02d}_{kind}.nc" for kind in ("wind", "wave")}
    if any(not path.is_file() for path in paths.values()):
        raise FileNotFoundError("风、浪原始 NetCDF 尚未同时下载，不能执行对齐核查")
    wind, wave = (open_raw(paths[kind]) for kind in ("wind", "wave"))
    lat = np.arange(34., 19.9, -.5)
    lon = np.arange(118., 132.1, .5)
    check_grid(wave, lat, lon, "wave")
    check_grid(wind, np.arange(34., 19.9, -.25), np.arange(118., 132.1, .25), "wind")
    times = {kind: check_times(ds, year, month, kind) for kind, ds in (("wind", wind), ("wave", wave))}
    if not np.array_equal(wind.valid_time.values, wave.valid_time.values):
        raise ValueError("风浪有效时间不一致")
    if not np.isin(wave.latitude, wind.latitude).all() or not np.isin(wave.longitude, wind.longitude).all():
        raise ValueError("波浪网格并非风场网格子集，不能精确抽点")
    for name in ("u10", "v10"):
        if name not in wind or wind[name].attrs.get("units") not in ("m s**-1", "m/s"):
            raise ValueError(f"{name} 缺失或单位不是 m/s")
        if wind[name].dims != ("valid_time", "latitude", "longitude"):
            raise ValueError(f"{name} 维度不是 valid_time/latitude/longitude")
    if "swh" not in wave or wave.swh.attrs.get("units") != "m":
        raise ValueError("swh 缺失或单位不是 m")
    if wave.swh.dims != ("valid_time", "latitude", "longitude"):
        raise ValueError("swh 维度不是 valid_time/latitude/longitude")
    selected = wind[["u10", "v10"]].sel(latitude=wave.latitude, longitude=wave.longitude)
    speed = np.hypot(selected.u10.values, selected.v10.values)
    hs = wave.swh.values
    if np.any(np.isfinite(hs) & (hs < 0)):
        raise ValueError("波高存在负值，不能发布")
    wind_valid = np.isfinite(selected.u10.values) & np.isfinite(selected.v10.values)
    wave_valid = np.isfinite(hs)
    joint_valid = wind_valid & wave_valid
    report = {
        "status": "passed", "verified_utc": utc_now(), "year": year, "month": month,
        "dataset": DATASET, "contract_version": contract["contract_version"],
        "time": times, "grid": {"wind_shape": list(wind.u10.shape),
                                "wave_shape": list(wave.swh.shape), "aligned_shape": list(speed.shape),
                                "method": "exact_coordinate_selection_no_interpolation"},
        "units": {"u10": wind.u10.attrs["units"], "v10": wind.v10.attrs["units"],
                  "u10_speed": "m/s", "hs": wave.swh.attrs["units"]},
        "validity": {"wind_valid_count": int(wind_valid.sum()),
                     "wave_valid_count": int(wave_valid.sum()),
                     "joint_valid_count": int(joint_valid.sum()),
                     "wind_missing_count": int(wind_valid.size - wind_valid.sum()),
                     "wave_missing_count": int(wave_valid.size - wave_valid.sum()),
                     "joint_missing_count": int(joint_valid.size - joint_valid.sum()),
                     "joint_valid_min_per_time": int(joint_valid.sum((1, 2)).min()),
                     "joint_valid_max_per_time": int(joint_valid.sum((1, 2)).max())},
        "files": {kind: {"path": path.relative_to(ROOT).as_posix(),
                          "bytes": path.stat().st_size, "sha256": sha256(path)}
                  for kind, path in paths.items()},
    }
    save_json(folder / "trial_verification.json", report)
    for kind, path in paths.items():
        status_path = path.parent / "download_status.json"
        status = json.loads(status_path.read_text(encoding="utf-8"))
        status.update(status="verified", verified_utc=report["verified_utc"],
                      bytes=path.stat().st_size, sha256=report["files"][kind]["sha256"])
        save_json(status_path, status)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--prepare", action="store_true")
    group.add_argument("--download", action="store_true")
    group.add_argument("--verify", action="store_true")
    parser.add_argument("--year", type=int, default=2020)
    parser.add_argument("--month", type=int, default=7)
    args = parser.parse_args()
    if args.prepare:
        folder, _ = prepare(args.year, args.month)
        print(f"已准备风、浪请求：{folder.relative_to(ROOT)}；尚未提交 CDS")
    elif args.download:
        download(args.year, args.month)
        print("风、浪下载完成；请运行 --verify")
    else:
        print(json.dumps(verify(args.year, args.month), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        sys.exit(1)
