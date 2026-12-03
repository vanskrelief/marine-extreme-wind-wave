"""Fill the remaining team ERA5 downloads from the Earth Data Hub mirror."""

from __future__ import annotations

import argparse
import netrc
import os
from pathlib import Path
import shutil
import sys
import time
import zipfile
from contextlib import ExitStack

import aiohttp
import dask
import numpy as np
import pandas as pd
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.member_a.download_expanded_climatology import (
    Download, VARIABLES, load_month_field, overlap_check, requests_for, require, run_lock,
)
from src.member_a.download_p4_02_boundary import now, read, write
from src.member_a.trial_download_climatology import check_grid, check_times, sha256

HOST = "data.earthdatahub.destine.eu"
STORES = {
    "wind": f"https://{HOST}/era5/era5-single-levels-atmosphere-v0.zarr",
    "wave": f"https://{HOST}/era5/era5-single-levels-ocean-waves-v0.zarr",
}
BASE = ROOT / "outputs/era5_expanded_team_20261111"
TASKS = [(year, month, kind)
         for year in range(2012, 2021) for month in (10, 11)
         if (year, month) >= (2012, 11) for kind in ("wind", "wave")]
GROUPS = {"A": TASKS[:8], "B": TASKS[8:16], "D": TASKS[25:]}


class MissingKey(ValueError):
    pass


def access_key() -> str:
    configured = os.environ.get("NETRC")
    candidates = [Path(configured)] if configured else [Path.home() / "_netrc", Path.home() / ".netrc"]
    for path in candidates:
        if path.is_file():
            try:
                credentials = netrc.netrc(str(path)).authenticators(HOST)
            except (OSError, UnicodeError):
                continue
            if credentials and credentials[2]:
                return credentials[2]
    raise MissingKey("请先把 Earth Data Hub 的 API key 配置到用户目录的 _netrc。")


def open_store(kind: str, key: str, *, cache: Path = BASE / ".edh_zarr_cache") -> xr.Dataset:
    client_options = {
        "trust_env": True,
        "auth": aiohttp.BasicAuth("edh", key),
        "timeout": aiohttp.ClientTimeout(total=100, connect=25, sock_read=60),
    }
    storage_options = {
        "https": {"client_kwargs": client_options},
        "simplecache": {"cache_storage": str(cache)},
        "asyncwrapper": {"asynchronous": True},
    }
    return xr.open_dataset(f"asyncwrapper::simplecache::{STORES[kind]}", engine="zarr",
                           chunks={}, storage_options=storage_options)


def native_subset(source: xr.Dataset, year: int, month: int, kind: str, *,
                  west: float = 100.0, east: float = 180.0,
                  north: float = 60.0, south: float = 0.0,
                  workers: int = 6) -> xr.Dataset:
    spacing = 0.25 if kind == "wind" else 0.5
    require(-90 <= south <= north <= 90, "Earth Data Hub 纬度范围不合法")
    lat = np.arange(north, south - spacing / 2, -spacing)
    lon = np.arange(west, east + spacing / 2, spacing)
    native_lon = np.asarray(source.longitude.values) % 360
    lat_idx = pd.Index(source.latitude.values).get_indexer(lat)
    lon_idx = pd.Index(native_lon).get_indexer(lon)
    require((lat_idx >= 0).all() and (lon_idx >= 0).all(), "Earth Data Hub 缺少目标原生坐标")
    time_slice = f"{year}-{month:02d}"
    fields = list(VARIABLES[kind])
    subset = (source[fields].sel(valid_time=time_slice)
              .isel(valid_time=slice(None, None, 3), latitude=lat_idx, longitude=lon_idx)
              .assign_coords(longitude=lon)
              .transpose("valid_time", "latitude", "longitude")
              .drop_encoding())
    check_times(subset, year, month, kind)
    check_grid(subset, lat, lon, kind)
    for name, (param, _) in VARIABLES[kind].items():
        field = subset[name]
        units = field.attrs.get("units", "").replace(" ", "").replace("−", "-")
        allowed = {"m"} if kind == "wave" else {"ms-1", "ms**-1", "ms^-1", "m/s"}
        require(units in allowed and field.dtype == np.float32, f"{name} 的源单位或精度不符")
        require(int(field.attrs.get("GRIB_paramId", param)) == param, f"{name} 的源参数编号不符")
        field.attrs.update(GRIB_paramId=param, units="m" if kind == "wave" else "m s**-1")
    require(workers >= 1, "EDH workers must be positive")
    with dask.config.set(scheduler="synchronous" if workers == 1 else "threads", num_workers=workers):
        subset.load()
    for name in fields:
        values = subset[name].values
        require(np.isfinite(values).any() and not np.isinf(values).any(), f"{name} 原生数据异常")
        if kind == "wave":
            require(not (values < 0).any(), "有效波高出现负值")
    subset.attrs = {
        "source": "Earth Data Hub ERA5 Zarr mirror",
        "source_url": STORES[kind],
        "subset_method": "exact native coordinates and 3-hour UTC selection, no interpolation",
    }
    return subset


def run(group: str, wait_for_key: bool) -> None:
    name = f"ERA5_EXPANDED_20261111_{group}"
    original = BASE / name
    output = BASE / f"{name}_MIXED"
    files, states = output / "files", output / "state"
    files.mkdir(parents=True, exist_ok=True)
    states.mkdir(exist_ok=True)
    contract = Download(False).request_contract
    tasks = GROUPS[group]
    rows = []
    stores = {}
    key = None
    with run_lock(output), ExitStack() as stack:
        for i, (year, month, kind) in enumerate(tasks, 1):
            name = f"era5_{year}{month:02d}_{kind}.nc"
            final = files / name
            state_path = states / f"{name}.json"
            old_file = original / "files" / name
            old_receipt = original / "state" / f"{year}{month:02d}_{kind}.json"
            recorded = read(state_path) if state_path.exists() else {}
            task_started = time.perf_counter()
            print(f"[{i}/{len(tasks)}] {name}", flush=True)
            if recorded and final.exists():
                require(recorded["sha256"] == sha256(final), f"{name} 的已验收哈希不符")
                rows.append(recorded)
                continue

            request = requests_for(year, month, contract)[kind]
            cds = read(old_receipt) if old_file.is_file() and old_receipt.is_file() else {}
            stage = final.with_suffix(".part")
            if cds.get("sha256"):
                require(cds["request"] == request and cds["sha256"] == sha256(old_file),
                        f"{name} 的 CDS 回执不匹配")
                shutil.copyfile(old_file, stage)
                source = {"source_type": "CDS_original", "original_cds_bytes_preserved": True,
                          "cds_job_id": cds.get("job_id")}
            else:
                if key is None:
                    try:
                        key = access_key()
                    except MissingKey:
                        if not wait_for_key:
                            raise
                        print("等待本机 _netrc 中的 Earth Data Hub 配置。", flush=True)
                        while key is None:
                            time.sleep(15)
                            try:
                                key = access_key()
                            except MissingKey:
                                continue
                        print("已读取本机配置，开始访问 Earth Data Hub。", flush=True)
                        task_started = time.perf_counter()
                if kind not in stores:
                    stores[kind] = stack.enter_context(open_store(kind, key))
                subset = native_subset(stores[kind], year, month, kind)
                encoding = {n: {"zlib": True, "complevel": 2} for n in VARIABLES[kind]}
                subset.to_netcdf(stage, engine="h5netcdf", encoding=encoding)
                source = {"source_type": "EDH_export", "original_cds_bytes_preserved": False,
                          "source_url": STORES[kind]}
            field = load_month_field(stage, year, month, kind)
            comparison = overlap_check(field, kind, year, month)
            if source["source_type"] == "CDS_original":
                require(comparison["passed"], f"{name} 的 CDS 重叠区验收失败")
            else:
                require(all(not item["missing_mismatches"] for item in comparison["fields"].values()),
                        f"{name} 的旧区缺测位置不一致")
            final_bytes, digest = stage.stat().st_size, sha256(stage)
            if final.exists():
                require(digest == sha256(final), f"{name} 已存在且内容不同")
            row = {"year": year, "month": month, "kind": kind, "file": f"files/{name}",
                   "request": request, "bytes": final_bytes, "sha256": digest,
                   "utc_time_count": field.sizes["valid_time"], "legacy_overlap": comparison,
                   "elapsed_seconds": round(time.perf_counter() - task_started, 2), **source}
            write(state_path, row)
            stage.replace(final)
            rows.append(row)
            print(f"已核验 {name}，{row['source_type']}，{row['elapsed_seconds']} 秒", flush=True)

        manifest = output / "manifest.json"
        write(manifest, {"batch": "20261111", "group": group, "dataset": "reanalysis-era5-single-levels",
                         "domain_id": "n00_n60_e100_e180", "prepared_at_utc": now(), "files": rows})
        target = output.with_suffix(".zip")
        staged_zip = target.with_suffix(".zip.part")
        with zipfile.ZipFile(staged_zip, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.write(manifest, f"{output.name}/manifest.json")
            for row in rows:
                archive.write(output / row["file"], f"{output.name}/{row['file']}")
        with zipfile.ZipFile(staged_zip) as archive:
            require(archive.testzip() is None, "组 ZIP 校验失败")
        staged_zip.replace(target)
        seconds = sum(row["elapsed_seconds"] for row in rows if row["source_type"] == "EDH_export")
        print(f"完成 {len(rows)}/{len(tasks)}，Earth Data Hub 取数及校验累计 {seconds:.1f} 秒", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("groups", nargs="+", choices=GROUPS)
    parser.add_argument("--plan", action="store_true")
    parser.add_argument("--wait-for-key", action="store_true")
    args = parser.parse_args()
    for group in args.groups:
        print(f"{group} 组，共 {len(GROUPS[group])} 份", flush=True)
        if args.plan:
            for year, month, kind in GROUPS[group]:
                print(f"era5_{year}{month:02d}_{kind}.nc")
        else:
            run(group, args.wait_for_key)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        print(f"已暂停。{type(exc).__name__}：{exc}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None
    except Exception as exc:
        print(f"已暂停。{type(exc).__name__}，HTTP 状态 {getattr(exc, 'status', None)}。",
              file=sys.stderr, flush=True)
        raise SystemExit(1) from None
