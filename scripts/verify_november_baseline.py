r"""独立核查 11 月基准；只读取资料，唯一结果为本次核查 JSON。

项目根目录 PowerShell：
  .\.venv-wind\Scripts\python.exe -B scripts/verify_november_baseline.py

从四十份原始文件重新精确抽点并在 float32 中计算风速；将历史样本
提升到 float64 后以排序、秩和线性插值核对 P95/P99。不调用构建器、
原始资料 verify 写入函数或 NumPy 分位数函数。跨月部分使用合成资料，
仅核查既有阈值选择接口，不表示真实预报已接入或事件已发布。
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.member_b.forecast_adapter import attach_monthly_thresholds

BASELINE_ID = "era5clim-2001_2020-3h-0p5-calendar_month-m11-v1-r01"
OCTOBER_ID = "era5clim-2001_2020-3h-0p5-calendar_month-m10-v1-r02"
BASE = ROOT / "data/processed/era5/climatology_2001_2020/baselines"
RAW = ROOT / "data/raw/era5/climatology_2001_2020"
SAMPLES = ROOT / "data/processed/era5/climatology_2001_2020/standardized"
CONTRACT = ROOT / "config/member_a_climatology_contract_v1.json"
OUTPUT = ROOT / "outputs/member_A_november_baseline_20261026"
SNAPSHOT = OUTPUT / "previous_baselines_sha256_before_p95.json"
REPORT = OUTPUT / "baseline_verification.json"
YEARS = list(range(2001, 2021))
MONTH = 11
TIMES = 240
EXPECTED = len(YEARS) * TIMES
LATITUDE = np.arange(34.0, 19.9, -0.5)
LONGITUDE = np.arange(118.0, 132.1, 0.5)
DIMS = ("valid_time", "latitude", "longitude")
FIELDS = {
    "wind_threshold_ms", "hs_threshold_m", "wind_p99_ms", "hs_p99_m",
    "wind_sample_count", "hs_sample_count", "joint_sample_count",
    "wind_missing_fraction", "hs_missing_fraction", "joint_missing_fraction",
    "wind_valid_year_count", "hs_valid_year_count", "joint_valid_year_count",
    "wind_quality_status", "hs_quality_status",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_dataset(path):
    with xr.open_dataset(path, engine="h5netcdf") as opened:
        return opened.load()


def file_reference(reference, expected_path, tracked):
    require(reference["path"] == expected_path.relative_to(ROOT).as_posix(),
            f"来源路径不符：{reference['path']}")
    actual = digest(expected_path)
    require(actual == reference["sha256"], f"来源 SHA256 不符：{expected_path}")
    if "bytes" in reference:
        require(expected_path.stat().st_size == reference["bytes"],
                f"来源文件大小不符：{expected_path}")
    tracked[expected_path] = actual
    return actual


def sorted_quantiles(samples):
    """用独立的排序秩插值实现；无有效样本时保持 NaN。"""
    flat = np.asarray(samples, dtype=np.float64).reshape(samples.shape[0], -1)
    finite = np.isfinite(flat)
    counts = finite.sum(axis=0)
    sorted_values = np.sort(np.where(finite, flat, np.nan), axis=0)
    columns = np.flatnonzero(counts)
    result = {}
    for q in (0.95, 0.99):
        rank = (counts[columns] - 1) * q
        low, high = np.floor(rank).astype(int), np.ceil(rank).astype(int)
        weight = rank - low
        values = np.full(flat.shape[1], np.nan, dtype=np.float64)
        values[columns] = (sorted_values[low, columns]
                           + weight * (sorted_values[high, columns] - sorted_values[low, columns]))
        result[q] = values.reshape(samples.shape[1:])
    return result


def check_grid(ds, latitude, longitude, label):
    for axis, expected in (("latitude", latitude), ("longitude", longitude)):
        require(axis in ds.coords and ds[axis].dims == (axis,), f"{label}: {axis} 坐标维度")
        np.testing.assert_array_equal(ds[axis].values, expected, err_msg=f"{label}: {axis}")


def check_times(ds, expected, label):
    require("valid_time" in ds.coords and ds.valid_time.dims == ("valid_time",),
            f"{label}: valid_time 坐标维度")
    require(pd.DatetimeIndex(ds.valid_time.values).equals(expected), f"{label}: 完整 UTC 时次不符")


def check_variables(ds, specification, label, dtype=None):
    for name, units in specification.items():
        require(name in ds and ds[name].dims == DIMS, f"{label}: {name} 变量/维序不符")
        require(ds[name].attrs.get("units") in units, f"{label}: {name} 单位不符")
        if dtype is not None:
            require(ds[name].dtype == np.dtype(dtype), f"{label}: {name} 须为 {dtype}")
        require(not np.isinf(ds[name].values).any(), f"{label}: {name} 存在无穷值")


def check_requests(year, contract, tracked):
    common = {
        "product_type": ["reanalysis"], "year": [str(year)], "month": ["11"],
        "day": [f"{day:02d}" for day in range(1, 31)],
        "time": [f"{hour:02d}:00" for hour in range(0, 24, 3)],
        "area": [34.0, 118.0, 20.0, 132.0],
        "data_format": "netcdf", "download_format": "unarchived",
    }
    variables = {"wind": ["10m_u_component_of_wind", "10m_v_component_of_wind"],
                 "wave": ["significant_height_of_combined_wind_waves_and_swell"]}
    for kind in ("wind", "wave"):
        path = RAW / str(year) / "11" / kind / "request.json"
        record = read_json(path)
        require(record["dataset"] == contract["dataset"], f"{year} {kind}: 请求数据集")
        require(record["contract_version"] == contract["contract_version"], f"{year} {kind}: 请求契约")
        require(record["request"] == {**common, "variable": variables[kind]}, f"{year} {kind}: 请求参数")
        tracked[path] = digest(path)


def check_year(entry, contract, tracked):
    year = entry["year"]
    wind_path = RAW / str(year) / "11/wind" / f"era5_{year}11_wind.nc"
    wave_path = RAW / str(year) / "11/wave" / f"era5_{year}11_wave.nc"
    sample_path = SAMPLES / str(year) / "11" / f"samples_{year}11.nc"
    hashes = {kind: file_reference(entry[kind], path, tracked)
              for kind, path in (("wind_raw", wind_path), ("wave_raw", wave_path),
                                 ("standardized", sample_path))}
    check_requests(year, contract, tracked)
    verification_path = RAW / str(year) / "11/trial_verification.json"
    prior = read_json(verification_path)
    tracked[verification_path] = digest(verification_path)
    require(prior["status"] == "passed" and prior["year"] == year and prior["month"] == MONTH,
            f"{year}: 逐年核查状态/身份")
    require(prior["dataset"] == contract["dataset"] and prior["contract_version"] == contract["contract_version"],
            f"{year}: 逐年核查契约")
    for kind, path in (("wind", wind_path), ("wave", wave_path)):
        file_reference(prior["files"][kind], path, tracked)
        times = prior["time"][kind]
        require(times["expected_times"] == times["actual_times"] == TIMES
                and times["missing_times"] == times["duplicate_times"] == 0,
                f"{year} {kind}: 逐年核查时次数")
        state_path = path.parent / "download_status.json"
        state = read_json(state_path)
        require(state["status"] == "verified" and state["year"] == year and state["month"] == MONTH,
                f"{year} {kind}: 原文件状态")
        require(state["sha256"] == hashes[kind + "_raw"]
                and state["bytes"] == path.stat().st_size, f"{year} {kind}: 原文件状态哈希/大小")
        tracked[state_path] = digest(state_path)

    wind, wave = load_dataset(wind_path), load_dataset(wave_path)
    expected_times = pd.date_range(f"{year}-11-01", periods=TIMES, freq="3h")
    check_times(wind, expected_times, f"{year} wind")
    check_times(wave, expected_times, f"{year} wave")
    check_grid(wind, np.arange(34.0, 19.9, -0.25), np.arange(118.0, 132.1, 0.25), f"{year} wind")
    check_grid(wave, LATITUDE, LONGITUDE, f"{year} wave")
    check_variables(wind, {"u10": ("m/s", "m s**-1"), "v10": ("m/s", "m s**-1")},
                    f"{year} wind", "float32")
    check_variables(wave, {"swh": ("m",)}, f"{year} wave", "float32")
    # 坐标已逐项核验；直接切取原生风场的偶数索引，避免依赖构建器的 sel 路径。
    u = wind.u10.values[:, ::2, ::2]
    v = wind.v10.values[:, ::2, ::2]
    hs = wave.swh.values
    require(not (hs[np.isfinite(hs)] < 0).any(), f"{year}: 波高负值")
    wind_valid = np.isfinite(u) & np.isfinite(v)
    wave_valid = np.isfinite(hs)
    speed = np.where(wind_valid, np.hypot(u, v), np.nan)
    require(speed.dtype == np.dtype("float32"), f"{year}: hypot 须保留原始 float32 运算")
    joint = wind_valid & wave_valid
    validity = prior["validity"]
    for prefix, mask in (("wind", wind_valid), ("wave", wave_valid), ("joint", joint)):
        count = int(mask.sum())
        require(validity[prefix + "_valid_count"] == count
                and validity[prefix + "_missing_count"] == mask.size - count,
                f"{year}: 逐年 {prefix} 样本计数")
        require(entry[prefix + "_valid_samples"] == count, f"{year}: manifest {prefix} 样本计数")
    require(entry["expected_times"] == TIMES, f"{year}: manifest 预期时次")
    require(validity["joint_valid_min_per_time"] == int(joint.sum((1, 2)).min())
            and validity["joint_valid_max_per_time"] == int(joint.sum((1, 2)).max()),
            f"{year}: 逐时共同有效数")

    samples = load_dataset(sample_path)
    check_times(samples, expected_times, f"{year} samples")
    check_grid(samples, LATITUDE, LONGITUDE, f"{year} samples")
    sample_vars = {"u10", "v10", "u10_speed", "hs", "wind_valid", "wave_valid", "joint_valid"}
    require(set(samples.data_vars) == sample_vars, f"{year}: 标准化样本字段集合")
    check_variables(samples, {"u10": ("m/s",), "v10": ("m/s",),
                              "u10_speed": ("m/s",), "hs": ("m",)},
                    f"{year} samples", "float32")
    for name, expected in (("u10", u), ("v10", v), ("u10_speed", speed), ("hs", hs)):
        np.testing.assert_array_equal(samples[name].values, expected, err_msg=f"{year} samples {name}")
    for name, mask in (("wind_valid", wind_valid), ("wave_valid", wave_valid), ("joint_valid", joint)):
        require(samples[name].dims == DIMS and samples[name].dtype == np.dtype("uint8"),
                f"{year}: {name} 维度/类型")
        np.testing.assert_array_equal(samples[name].values, mask.astype("uint8"), err_msg=f"{year} {name}")
    for key, expected in {"year": year, "month": MONTH, "source": contract["dataset"],
                          "spatial_method": "exact_coordinate_selection_no_interpolation",
                          "wind_raw_sha256": hashes["wind_raw"], "wave_raw_sha256": hashes["wave_raw"]}.items():
        require(samples.attrs.get(key) == expected, f"{year}: 样本属性 {key}")
    return speed, hs, {"year": year, "times": TIMES, "raw_files": 2,
                       "raw_hashes_and_status": "passed", "standardized_hash_and_all_values": "passed",
                       "wind_valid_samples": int(wind_valid.sum()),
                       "wave_valid_samples": int(wave_valid.sum()), "joint_valid_samples": int(joint.sum())}


def check_statistics(baseline, manifest, wind_years, wave_years):
    metrics = {}
    counts_by_prefix = {}
    for values, prefix, p95, p99 in ((wind_years, "wind", "wind_threshold_ms", "wind_p99_ms"),
                                     (wave_years, "hs", "hs_threshold_m", "hs_p99_m")):
        yearly = np.stack(values)
        pooled = yearly.reshape(EXPECTED, 29, 29)
        valid = np.isfinite(pooled)
        count = valid.sum(axis=0)
        counts_by_prefix[prefix] = count
        quantiles = sorted_quantiles(pooled)
        for q, name in ((0.95, p95), (0.99, p99)):
            actual = baseline[name].sel(month=MONTH).values
            expected = quantiles[q]
            require(actual.dtype == np.dtype("float64"), f"{name}: 分位数须为 float64")
            np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12,
                                       equal_nan=True, err_msg=name)
            np.testing.assert_array_equal(np.isfinite(actual), count > 0, err_msg=name + " validity")
            require((actual[np.isfinite(actual)] > 0).all(), f"{name}: 非正阈值")
            errors = np.abs(actual[np.isfinite(expected)] - expected[np.isfinite(expected)])
            metrics[name] = {"cells_checked": 841, "valid_cells": int((count > 0).sum()),
                             "nan_cells": int((count == 0).sum()),
                             "max_absolute_difference": float(errors.max()) if errors.size else 0.0}
        np.testing.assert_array_equal(baseline[prefix + "_sample_count"].values[0], count)
        np.testing.assert_allclose(baseline[prefix + "_missing_fraction"].values[0],
                                   1 - count / EXPECTED, rtol=0, atol=0)
        np.testing.assert_array_equal(baseline[prefix + "_valid_year_count"].values[0],
                                      np.isfinite(yearly).any(axis=1).sum(axis=0))
        np.testing.assert_array_equal(baseline[prefix + "_quality_status"].values[0],
                                      np.where(count == 0, 0, np.where(count == EXPECTED, 2, 1)))
        manifest_field = "wind_valid_samples" if prefix == "wind" else "wave_valid_samples"
        require(manifest[manifest_field] == int(count.sum()), manifest_field)
    joint_yearly = np.isfinite(np.stack(wind_years)) & np.isfinite(np.stack(wave_years))
    count = joint_yearly.sum(axis=(0, 1))
    counts_by_prefix["joint"] = count
    np.testing.assert_array_equal(baseline.joint_sample_count.values[0], count)
    np.testing.assert_allclose(baseline.joint_missing_fraction.values[0], 1 - count / EXPECTED, rtol=0, atol=0)
    np.testing.assert_array_equal(baseline.joint_valid_year_count.values[0], joint_yearly.any(axis=1).sum(axis=0))
    require(manifest["joint_valid_samples"] == int(count.sum()), "joint_valid_samples")
    return metrics, counts_by_prefix


def interface_check(november, november_reference, tracked):
    """合成时次检查；不读取实际预报、不改配置、不发布事件。"""
    october_path = BASE / OCTOBER_ID / "thresholds.nc"
    tracked[october_path] = digest(october_path)
    october = load_dataset(october_path)
    times = pd.to_datetime(["2026-10-31T21:00:00", "2026-11-01T00:00:00", "2026-11-01T03:00:00"])
    shape = (len(times), 29, 29)
    u, v, hs = (np.full(shape, value, dtype="float32") for value in (6, 8, 2))
    cube = xr.Dataset({
        "u10": (DIMS, u, {"units": "m/s"}), "v10": (DIMS, v, {"units": "m/s"}),
        "u10_speed": (DIMS, np.hypot(u, v), {"units": "m/s"}), "hs": (DIMS, hs, {"units": "m"}),
        **{name: (DIMS, np.ones(shape, dtype="uint8")) for name in ("wind_valid", "wave_valid", "joint_valid")},
    }, coords={"valid_time": times, "latitude": LATITUDE, "longitude": LONGITUDE,
               "lead_hours": ("valid_time", [0, 3, 6]), "init_time": times[0]},
        attrs={"cycle_id": "synthetic-interface-check"})
    original = cube.copy(deep=True)
    october_reference = {"path": october_path.relative_to(ROOT).as_posix(), "sha256": tracked[october_path]}
    attached, coverage = attach_monthly_thresholds(cube, [(october, october_reference),
                                                        (november, november_reference)])
    require([row["utc_month"] for row in coverage] == [10, 11, 11], "接口月份选择")
    for index, base in enumerate((october, november, november)):
        month = 10 if index == 0 else 11
        for name in ("wind_threshold_ms", "hs_threshold_m"):
            np.testing.assert_array_equal(attached[name].values[index], base[name].sel(month=month).values)
        require(coverage[index]["baseline_id"] == base.attrs["baseline_id"], "接口 baseline_id")
        require(coverage[index]["analysis_status"] != "missing_month_baseline", "接口完整月份缺失")
        expected_usable = np.isfinite(base.wind_threshold_ms.values[0]) & np.isfinite(base.hs_threshold_m.values[0])
        np.testing.assert_array_equal(attached.analysis_valid.values[index], expected_usable.astype("uint8"))
        require(coverage[index]["analysis_valid_cells"] == int(expected_usable.sum()), "接口有效格点数")
    for name in original.data_vars:
        xr.testing.assert_equal(attached[name], original[name])
    xr.testing.assert_identical(cube, original)
    missing, missing_coverage = attach_monthly_thresholds(cube, [(october, october_reference)])
    for index in (1, 2):
        require(missing_coverage[index]["analysis_status"] == "missing_month_baseline", "缺11月接口状态")
        require(np.isnan(missing.wind_threshold_ms.values[index]).all()
                and np.isnan(missing.hs_threshold_m.values[index]).all(), "禁止借用10月阈值")
        require(not missing.analysis_valid.values[index].any(), "缺月信息不足掩膜")
    for name in original.data_vars:
        xr.testing.assert_equal(missing[name], original[name])
    return {"status": "passed", "test_type": "synthetic valid_time interface check only",
            "actual_forecast_cycles_checked": 0, "synthetic_times_checked": len(times),
            "coverage": coverage, "missing_november_returns_nan_and_unknown": True,
            "physical_values_and_validity_preserved": True,
            "configuration_or_event_publication_performed": False}


def verify():
    tracked = {}
    path = BASE / BASELINE_ID
    manifest_path = path / "manifest.json"
    manifest = read_json(manifest_path)
    tracked[manifest_path] = digest(manifest_path)
    for key, expected in {"status": "published", "baseline_id": BASELINE_ID,
                          "covered_months": [MONTH], "expected_samples_per_grid": EXPECTED,
                          "reference_years": [2001, 2020], "source_dataset": "reanalysis-era5-single-levels",
                          "source_url": "https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels",
                          "processing_script_path": "src/member_a/build_november_climatology.py"}.items():
        require(manifest.get(key) == expected, "manifest " + key)
    threshold_path = path / "thresholds.nc"
    threshold_hash = digest(threshold_path)
    require(threshold_hash == manifest["thresholds_sha256"], "thresholds SHA256")
    tracked[threshold_path] = threshold_hash
    tracked[CONTRACT] = digest(CONTRACT)
    require(tracked[CONTRACT] == manifest["contract_sha256"], "契约 SHA256")
    script_path = ROOT / manifest["processing_script_path"]
    tracked[script_path] = digest(script_path)
    require(tracked[script_path] == manifest["processing_script_sha256"], "构建器 SHA256")
    contract = read_json(CONTRACT)
    require(contract["reference_start"] == "2001-01-01" and contract["reference_end"] == "2020-12-31"
            and contract["sample_interval_hours"] == 3 and contract["sample_hours_utc"] == list(range(0, 24, 3))
            and contract["area_north_west_south_east"] == [34., 118., 20., 132.], "冻结资料契约")
    baseline = load_dataset(threshold_path)
    require(set(baseline.data_vars) == FIELDS, "基准字段应为预期的15项")
    require(dict(baseline.sizes) == {"month": 1, "latitude": 29, "longitude": 29}, "基准维度大小")
    require(baseline.month.dims == ("month",) and np.issubdtype(baseline.month.dtype, np.integer), "month 维度/类型")
    np.testing.assert_array_equal(baseline.month.values, [MONTH])
    check_grid(baseline, LATITUDE, LONGITUDE, "baseline")
    expected_attrs = {
        "baseline_id": BASELINE_ID, "source": "ERA5 reanalysis-era5-single-levels (Copernicus Climate Data Store)",
        "reference_start": "2001-01-01", "reference_end": "2020-12-31",
        "seasonality": "calendar_month", "quantile": .95, "additional_quantile": .99,
        "quantile_method": "linear", "sample_interval_hours": 3, "variable_statistic": "instantaneous",
        "wind_variable": "u10_speed", "wave_variable": "hs", "is_demo": 0,
        "covered_months": "11", "expected_samples_per_grid": EXPECTED,
        "spatial_method": "exact coordinate selection then hypot; no interpolation",
        "missing_policy": "retain NaN; no filling", "quantile_calculation_dtype": "float64",
    }
    for key, expected in expected_attrs.items():
        require(baseline.attrs.get(key) == expected, "baseline attribute " + key)
    for name in FIELDS:
        require(baseline[name].dims == ("month", "latitude", "longitude"), name + " dimensions")
        require(not np.isinf(baseline[name].values).any(), name + " infinite values")
        if "sample_count" in name:
            require(baseline[name].dtype == np.dtype("int32"), name + " dtype")
        elif "year_count" in name or "quality_status" in name:
            require(baseline[name].dtype == np.dtype("uint8"), name + " dtype")
    for name, unit in (("wind_threshold_ms", "m/s"), ("wind_p99_ms", "m/s"),
                       ("hs_threshold_m", "m"), ("hs_p99_m", "m")):
        require(baseline[name].attrs.get("units") == unit, name + " units")
    entries = manifest["yearly_sources_and_samples"]
    require([entry["year"] for entry in entries] == YEARS, "manifest 年份顺序/覆盖")
    wind, wave, checks = [], [], []
    for entry in entries:
        speed, hs, check = check_year(entry, contract, tracked)
        wind.append(speed)
        wave.append(hs)
        checks.append(check)
        print(f"{entry['year']}-11: raw hashes, grid, timestamps and all standardized values passed", flush=True)
    metrics, counts = check_statistics(baseline, manifest, wind, wave)
    interface = interface_check(baseline, {"path": threshold_path.relative_to(ROOT).as_posix(),
                                           "sha256": threshold_hash}, tracked)
    previous = read_json(SNAPSHOT)
    require(isinstance(previous, dict) and bool(previous), "旧基准哈希快照为空")
    tracked[SNAPSHOT] = digest(SNAPSHOT)
    for name, expected in previous.items():
        old_path = ROOT / name
        require(old_path.is_relative_to(BASE) and old_path.parent.name != BASELINE_ID, "旧基准快照路径")
        require(digest(old_path) == expected, "旧基准已变化：" + name)
        tracked[old_path] = expected
    for observed_path, expected in tracked.items():
        require(digest(observed_path) == expected, "读取过程中来源发生变化：" + str(observed_path))
    point = baseline.sel(month=MONTH, latitude=27.0, longitude=125.0)
    point_values = {name: (float(point[name].values) if np.isfinite(point[name].values) else None)
                    for name in ("wind_threshold_ms", "hs_threshold_m", "wind_p99_ms", "hs_p99_m")}
    for name in ("wind_sample_count", "hs_sample_count", "joint_sample_count",
                 "wind_valid_year_count", "hs_valid_year_count", "joint_valid_year_count"):
        point_values[name] = int(point[name].values)
    both = np.isfinite(baseline.wind_threshold_ms.values[0]) & np.isfinite(baseline.hs_threshold_m.values[0])
    return {
        "status": "passed", "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        "baseline_id": BASELINE_ID, "thresholds_sha256": threshold_hash,
        "manifest_sha256": tracked[manifest_path], "verifier_path": Path(__file__).relative_to(ROOT).as_posix(),
        "verifier_sha256": digest(Path(__file__)), "years": 20, "times_per_year": TIMES,
        "expected_samples_per_grid": EXPECTED, "grid": [29, 29], "raw_files_checked": 40,
        "standardized_files_checked": 20, "baseline_fields_checked": len(FIELDS),
        "quantile_check": "independent float64 sorted order statistics and linear interpolation; all 841 cells; P95 and P99; rtol=atol=1e-12",
        "wind_speed_check": "exact every-second native coordinate selection; float32 hypot before float64 quantile calculation",
        "quantile_fields": metrics, "year_checks": checks,
        "wind_threshold_cells": int(np.isfinite(baseline.wind_threshold_ms).sum()),
        "wave_threshold_cells": int(np.isfinite(baseline.hs_threshold_m).sum()),
        "joint_threshold_cells": int(both.sum()),
        "wind_valid_samples": int(counts["wind"].sum()), "wave_valid_samples": int(counts["hs"].sum()),
        "joint_valid_samples": int(counts["joint"].sum()),
        "fixed_point": {"latitude": 27.0, "longitude": 125.0, **point_values},
        "synthetic_interface_check": interface,
        "old_baselines_unchanged": True, "old_baseline_files_checked": len(previous),
        "old_baseline_snapshot": SNAPSHOT.relative_to(ROOT).as_posix(),
        "all_observed_sources_rehashed_after_read": True, "observed_files_checked": len(tracked),
        "new_event_results_published": False, "production_configuration_updated": False,
        "checks": ["all raw/source/standardized/contract/processing hashes and metadata",
                   "complete timestamps and native/exact common grids", "raw values, units and NaN masks",
                   "all standardized values and masks", "all 841 cells P95/P99 using independent sorted interpolation",
                   "sample counts, missing fractions, valid year counts and quality status",
                   "synthetic October-to-November valid_time threshold selection and missing-month unknown",
                   "old published baseline file hashes preserved"],
    }


def main():
    try:
        report = verify()
    except Exception as error:
        report = {"status": "failed", "verified_at_utc": datetime.now(timezone.utc).isoformat(),
                  "baseline_id": BASELINE_ID, "error_type": type(error).__name__, "error": str(error)[:2500]}
        OUTPUT.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        raise
    OUTPUT.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items()
                      if key not in ("year_checks", "synthetic_interface_check")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
