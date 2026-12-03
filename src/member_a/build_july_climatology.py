"""构建 2001—2020 年真实 7 月 ERA5 逐格点基准和可查询的逐时样本。

运行：python -m src.member_a.build_july_climatology
发布目录不可覆盖；输入或算法改变时须增加 baseline_id 中的修订号。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil

import numpy as np
import pandas as pd
import xarray as xr

from .trial_download_climatology import ROOT, CONTRACT, open_raw, sha256


YEARS = range(2001, 2021)
MONTH = 7
RAW = ROOT / "data/raw/era5/climatology_2001_2020"
PROCESSED = ROOT / "data/processed/era5/climatology_2001_2020"
SCRIPT = Path(__file__).resolve()


def load_contract() -> dict:
    return json.loads(CONTRACT.read_text(encoding="utf-8"))


def output_paths(contract: dict) -> tuple[Path, Path, str]:
    baseline_id = contract["baseline"]["first_release_id_pattern"]
    return PROCESSED / "standardized", PROCESSED / "baselines" / baseline_id, baseline_id


def source_paths(year: int) -> tuple[Path, Path, Path]:
    folder = RAW / str(year) / "07"
    return (folder / "wind" / f"era5_{year}07_wind.nc",
            folder / "wave" / f"era5_{year}07_wave.nc",
            folder / "trial_verification.json")


def check_source(year: int) -> tuple[Path, Path, dict]:
    wind_path, wave_path, report_path = source_paths(year)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("status") != "passed" or report.get("year") != year or report.get("month") != MONTH:
        raise ValueError(f"{year}: 原始数据未通过逐年核查")
    for kind, path in (("wind", wind_path), ("wave", wave_path)):
        status = json.loads((path.parent / "download_status.json").read_text(encoding="utf-8"))
        current_hash = sha256(path)
        if (status.get("status") != "verified" or status.get("sha256") != current_hash
                or report["files"][kind]["sha256"] != current_hash):
            raise ValueError(f"{year}/{kind}: 原文件或 SHA-256 与核查记录不符")
    return wind_path, wave_path, report


def exact_grid(source: xr.Dataset, target: xr.Dataset, year: int) -> xr.Dataset:
    for axis in ("latitude", "longitude"):
        if not np.isin(target[axis].values, source[axis].values).all():
            raise ValueError(f"{year}: {axis} 坐标不能精确抽取")
    return source[["u10", "v10"]].sel(latitude=target.latitude, longitude=target.longitude)


def standardize_year(year: int, case_lat: np.ndarray, case_lon: np.ndarray,
                     standardized_root: Path, contract: dict) -> tuple[Path, dict, np.ndarray, np.ndarray]:
    wind_path, wave_path, report = check_source(year)
    wind, wave = open_raw(wind_path), open_raw(wave_path)
    expected = pd.date_range(f"{year}-07-01", periods=248, freq="3h")
    for kind, ds in (("wind", wind), ("wave", wave)):
        if not pd.DatetimeIndex(ds.valid_time.values).equals(expected):
            raise ValueError(f"{year}/{kind}: 时次不完整或顺序错误")
    if not np.array_equal(wind.valid_time.values, wave.valid_time.values):
        raise ValueError(f"{year}: 风浪时间未对齐")
    for axis, case_values in (("latitude", case_lat), ("longitude", case_lon)):
        if not np.array_equal(wave[axis].values, case_values):
            raise ValueError(f"{year}: 浪场 {axis} 与案例网格不一致")
    if any(wind[name].attrs.get("units") not in ("m s**-1", "m/s") for name in ("u10", "v10")):
        raise ValueError(f"{year}: 风分量单位不是 m/s")
    if wave.swh.attrs.get("units") != "m":
        raise ValueError(f"{year}: 波高单位不是 m")
    selected = exact_grid(wind, wave, year)
    u, v, hs = selected.u10.values, selected.v10.values, wave.swh.values
    if np.any(np.isfinite(hs) & (hs < 0)):
        raise ValueError(f"{year}: 出现负波高")
    wind_valid = np.isfinite(u) & np.isfinite(v)
    wave_valid = np.isfinite(hs)
    joint_valid = wind_valid & wave_valid
    speed = np.where(wind_valid, np.hypot(u, v), np.nan)
    if (int(wind_valid.sum()) != report["validity"]["wind_valid_count"]
            or int(wave_valid.sum()) != report["validity"]["wave_valid_count"]
            or int(joint_valid.sum()) != report["validity"]["joint_valid_count"]):
        raise ValueError(f"{year}: 对齐后有效样本数与原始核查不一致")
    dims = ("valid_time", "latitude", "longitude")
    ds = xr.Dataset(
        data_vars={
            "u10": (dims, u, {"units": "m/s"}),
            "v10": (dims, v, {"units": "m/s"}),
            "u10_speed": (dims, speed, {"units": "m/s", "formula": "sqrt(u10**2 + v10**2) after exact coordinate selection"}),
            "hs": (dims, hs, {"units": "m", "source_variable": "swh"}),
            "wind_valid": (dims, wind_valid.astype("uint8"), {"units": "1", "flag_meanings": "invalid valid"}),
            "wave_valid": (dims, wave_valid.astype("uint8"), {"units": "1", "flag_meanings": "invalid valid"}),
            "joint_valid": (dims, joint_valid.astype("uint8"), {"units": "1", "flag_meanings": "invalid valid"}),
        },
        coords={"valid_time": wave.valid_time.values, "latitude": case_lat, "longitude": case_lon},
        attrs={"source": contract["dataset"], "year": year, "month": MONTH,
               "contract_version": contract["contract_version"], "sample_interval_hours": 3,
               "time_zone": "UTC", "spatial_method": "exact_coordinate_selection_no_interpolation",
               "wind_raw_sha256": report["files"]["wind"]["sha256"],
               "wave_raw_sha256": report["files"]["wave"]["sha256"]},
    )
    target = standardized_root / str(year) / "07" / f"samples_{year}07.nc"
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(target.name + ".tmp")
    ds.to_netcdf(staged, engine="h5netcdf", encoding={
        name: {"zlib": True, "complevel": 4} for name in ds.data_vars
    })
    with xr.open_dataset(staged, engine="h5netcdf") as reread:
        if (not np.array_equal(reread.u10_speed.values, speed, equal_nan=True)
                or not np.array_equal(reread.hs.values, hs, equal_nan=True)):
            raise ValueError(f"{year}: 历史样本回读与内存结果不一致")
    staged.replace(target)
    entry = {"year": year, "expected_times": 248, "actual_times": int(ds.sizes["valid_time"]),
             "wind_valid_samples": int(wind_valid.sum()), "wave_valid_samples": int(wave_valid.sum()),
             "joint_valid_samples": int(joint_valid.sum()),
             "raw_wind": {"path": wind_path.relative_to(ROOT).as_posix(), "sha256": sha256(wind_path)},
             "raw_wave": {"path": wave_path.relative_to(ROOT).as_posix(), "sha256": sha256(wave_path)},
             "standardized": {"path": target.relative_to(ROOT).as_posix(), "sha256": sha256(target)} }
    return target, entry, speed, hs


def counts_and_thresholds(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    valid = np.isfinite(samples)
    count = valid.sum(axis=0).astype("int32")
    # 全缺测格点单独跳过，避免 nanquantile 的空切片警告。
    flat = samples.reshape(samples.shape[0], -1)
    mask = count.ravel() > 0
    p95 = np.full(flat.shape[1], np.nan, dtype="float64")
    p99 = np.full(flat.shape[1], np.nan, dtype="float64")
    p95[mask] = np.nanquantile(flat[:, mask], .95, axis=0, method="linear")
    p99[mask] = np.nanquantile(flat[:, mask], .99, axis=0, method="linear")
    shape = count.shape
    year_count = valid.reshape(20, 248, *shape).any(axis=1).sum(axis=0).astype("uint8")
    return p95.reshape(shape), p99.reshape(shape), count, year_count


def build() -> Path:
    contract = load_contract()
    standardized_root, published, baseline_id = output_paths(contract)
    if published.exists():
        raise FileExistsError(f"发布目录已存在，不能覆盖：{published}")
    with xr.open_dataset(ROOT / contract["paths"]["case_grid_reference"], engine="h5netcdf") as case:
        case_lat, case_lon = case.latitude.values.copy(), case.longitude.values.copy()
        case_joint = case.joint_valid.values.astype(bool)
    if (len(case_lat), len(case_lon)) != (29, 29):
        raise ValueError("案例网格不是约定的 29×29")
    wind_arrays, wave_arrays, yearly = [], [], []
    for year in YEARS:
        _, entry, speed, hs = standardize_year(year, case_lat, case_lon, standardized_root, contract)
        yearly.append(entry)
        wind_arrays.append(speed)
        wave_arrays.append(hs)
        print(f"{year}: 样本对齐和存档完成", flush=True)
    wind = np.concatenate(wind_arrays, axis=0)
    wave = np.concatenate(wave_arrays, axis=0)
    joint = np.isfinite(wind) & np.isfinite(wave)
    wp95, wp99, wc, wy = counts_and_thresholds(wind)
    hp95, hp99, hc, hy = counts_and_thresholds(wave)
    jc = joint.sum(axis=0).astype("int32")
    jy = joint.reshape(20, 248, 29, 29).any(axis=1).sum(axis=0).astype("uint8")
    expected_count = len(YEARS) * 248
    # 0=unavailable, 1=partial, 2=complete；按各物理量自己的有效数判定。
    quality = lambda c: np.where(c == 0, 0, np.where(c == expected_count, 2, 1)).astype("uint8")
    coords = {"month": np.array([MONTH], dtype="uint8"), "latitude": case_lat, "longitude": case_lon}
    dims = ("month", "latitude", "longitude")
    data = {
        "wind_threshold_ms": (dims, wp95[None], {"units": "m/s", "quantile": .95}),
        "hs_threshold_m": (dims, hp95[None], {"units": "m", "quantile": .95}),
        "wind_p99_ms": (dims, wp99[None], {"units": "m/s", "quantile": .99}),
        "hs_p99_m": (dims, hp99[None], {"units": "m", "quantile": .99}),
        "wind_sample_count": (dims, wc[None], {"units": "1"}),
        "hs_sample_count": (dims, hc[None], {"units": "1"}),
        "joint_sample_count": (dims, jc[None], {"units": "1"}),
        "wind_missing_fraction": (dims, (1 - wc / expected_count)[None], {"units": "1"}),
        "hs_missing_fraction": (dims, (1 - hc / expected_count)[None], {"units": "1"}),
        "joint_missing_fraction": (dims, (1 - jc / expected_count)[None], {"units": "1"}),
        "wind_valid_year_count": (dims, wy[None], {"units": "1"}),
        "hs_valid_year_count": (dims, hy[None], {"units": "1"}),
        "joint_valid_year_count": (dims, jy[None], {"units": "1"}),
        "wind_quality_status": (dims, quality(wc)[None], {"flag_values": np.array([0,1,2], dtype="uint8"),
                                                      "flag_meanings": "unavailable partial complete"}),
        "hs_quality_status": (dims, quality(hc)[None], {"flag_values": np.array([0,1,2], dtype="uint8"),
                                                  "flag_meanings": "unavailable partial complete"}),
    }
    ds = xr.Dataset(data_vars=data, coords=coords, attrs={
        "baseline_id": baseline_id,
        "source": "ERA5 reanalysis-era5-single-levels (Copernicus Climate Data Store)",
        "reference_start": contract["reference_start"],
        "reference_end": contract["reference_end"],
        "covered_months": "07",
        "seasonality": "calendar_month", "quantile": .95, "additional_quantile": .99,
        "quantile_method": "linear", "sample_interval_hours": 3,
        "variable_statistic": "instantaneous", "wind_variable": "u10_speed", "wave_variable": "hs",
        "wind_speed_processing": "exact coordinate selection of u10 and v10, then hypot",
        "is_demo": 0, "contract_version": contract["contract_version"],
        "quality_status_codes": "0=unavailable;1=partial;2=complete",
        "missing_policy": "NaN retained; no temporal or spatial gap filling",
    })
    # 案例中共同有效格点必须有两类真实阈值，且不擅自把缺浪格点当作陆地。
    if np.any(case_joint & (~np.isfinite(wp95)[None] | ~np.isfinite(hp95)[None])):
        raise ValueError("案例共同有效格点缺少真实 7 月阈值")
    stage = published.with_name(published.name + ".building")
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    threshold_path = stage / "thresholds.nc"
    ds.to_netcdf(threshold_path, engine="h5netcdf")
    with xr.open_dataset(threshold_path, engine="h5netcdf") as reread:
        xr.testing.assert_equal(ds, reread.load())
    manifest = {
        "baseline_id": baseline_id, "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "published", "covered_months": [7], "reference_years": [2001, 2020],
        "expected_samples_per_grid": expected_count, "source_dataset": contract["dataset"],
        "source_url": "https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels",
        "contract_path": CONTRACT.relative_to(ROOT).as_posix(), "contract_sha256": sha256(CONTRACT),
        "processing_script_path": SCRIPT.relative_to(ROOT).as_posix(), "processing_script_sha256": sha256(SCRIPT),
        "thresholds_sha256": sha256(threshold_path), "yearly_sources_and_samples": yearly,
        "statistics": {"wind_valid_samples": int(wc.sum()), "wave_valid_samples": int(hc.sum()),
                       "joint_valid_samples": int(jc.sum()),
                       "wind_complete_cells": int((wc == expected_count).sum()),
                       "wave_complete_cells": int((hc == expected_count).sum()),
                       "wave_unavailable_cells": int((hc == 0).sum())},
    }
    (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    published.parent.mkdir(parents=True, exist_ok=True)
    stage.replace(published)
    print(f"已发布：{published.relative_to(ROOT)}", flush=True)
    return published


def empirical_percentile(latitude: float, longitude: float, value: float, variable: str = "u10_speed") -> dict:
    """查询某格点 20 年 7 月经验分位：100 × (有效样本中 <= value 的个数) / n。"""
    if variable not in ("u10_speed", "hs") or not np.isfinite(value):
        raise ValueError("variable 须为 u10_speed/hs，查询值须为有限数")
    standardized_root, published, baseline_id = output_paths(load_contract())
    manifest = json.loads((published / "manifest.json").read_text(encoding="utf-8"))
    values = []
    for entry in manifest["yearly_sources_and_samples"]:
        path = ROOT / entry["standardized"]["path"]
        if sha256(path) != entry["standardized"]["sha256"]:
            raise ValueError(f"历史样本哈希不匹配：{path}")
        with xr.open_dataset(path, engine="h5netcdf") as ds:
            series = ds[variable].sel(latitude=latitude, longitude=longitude).values
            values.append(series[np.isfinite(series)])
    pooled = np.concatenate(values)
    if pooled.size == 0:
        raise ValueError("该格点没有有效历史样本")
    return {"baseline_id": baseline_id, "month": 7, "latitude": latitude,
            "longitude": longitude, "variable": variable, "value": value,
            "sample_count": int(pooled.size), "count_less_or_equal": int(np.count_nonzero(pooled <= value)),
            "empirical_percentile": 100 * float(np.count_nonzero(pooled <= value)) / pooled.size,
            "definition": "100 * count(sample <= value) / valid_sample_count"}


if __name__ == "__main__":
    build()
