"""从 2001—2020 年 10 月全部风浪样本构建正式月基准。

运行：python -m src.member_a.build_october_climatology_v2
r02 将分位数计算提升为 float64；保留 r01，不覆盖原已生成文件。
本模块不调用下载 API；缺任何一年风浪文件即报错，不发布不完整基准。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .trial_download_climatology import ROOT, CONTRACT, open_raw, sha256, verify


MONTH = 10
YEARS = range(2001, 2021)
BASELINE_ID = "era5clim-2001_2020-3h-0p5-calendar_month-m10-v1-r02"
RAW = ROOT / "data/raw/era5/climatology_2001_2020"
PROCESSED = ROOT / "data/processed/era5/climatology_2001_2020"


def output_path(year: int, month: int = MONTH) -> tuple:
    folder = RAW / str(year) / f"{month:02d}"
    return (folder / "wind" / f"era5_{year}{month:02d}_wind.nc",
            folder / "wave" / f"era5_{year}{month:02d}_wave.nc")


def build(month: int = MONTH) -> None:
    if month != 10:
        raise ValueError("This release builds only the October baseline")
    baseline_id = BASELINE_ID
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    published = PROCESSED / "baselines" / baseline_id
    if published.exists():
        raise FileExistsError(f"{month} 月基准已发布，不能覆盖：{published}")
    missing = [str(path.relative_to(ROOT)) for year in YEARS for path in output_path(year, month) if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"{month} 月原始文件尚缺 {len(missing)} 份；首项：{missing[0]}")
    with xr.open_dataset(ROOT / contract["paths"]["case_grid_reference"], engine="h5netcdf") as case:
        lat, lon = case.latitude.values.copy(), case.longitude.values.copy()
    times_per_year = pd.Period(f"2001-{month:02d}").days_in_month * 8
    archive_root = PROCESSED / "standardized"
    wind_years, wave_years, records = [], [], []
    for year in YEARS:
        report = verify(year, month)
        wind_path, wave_path = output_path(year, month)
        wind, wave = open_raw(wind_path), open_raw(wave_path)
        expected = pd.date_range(f"{year}-{month:02d}-01", periods=times_per_year, freq="3h")
        if (not pd.DatetimeIndex(wind.valid_time.values).equals(expected)
                or not pd.DatetimeIndex(wave.valid_time.values).equals(expected)):
            raise ValueError(f"{year}: 风浪时次不完整")
        if not np.array_equal(wave.latitude.values, lat) or not np.array_equal(wave.longitude.values, lon):
            raise ValueError(f"{year}: 浪场坐标与案例网格不一致")
        sampled = wind[["u10", "v10"]].sel(latitude=wave.latitude, longitude=wave.longitude)
        u, v, hs = sampled.u10.values, sampled.v10.values, wave.swh.values
        if any(np.isinf(values).any() for values in (u, v, hs)):
            raise ValueError(f"{year}: 原始风浪值含无穷值，停止发布")
        wind_valid = np.isfinite(u) & np.isfinite(v)
        wave_valid = np.isfinite(hs)
        speed = np.where(wind_valid, np.hypot(u, v), np.nan)
        joint = wind_valid & wave_valid
        if (int(wind_valid.sum()) != report["validity"]["wind_valid_count"]
                or int(wave_valid.sum()) != report["validity"]["wave_valid_count"]):
            raise ValueError(f"{year}: 有效数与逐年核查不一致")
        dims = ("valid_time", "latitude", "longitude")
        ds = xr.Dataset({
            "u10": (dims, u, {"units": "m/s"}),
            "v10": (dims, v, {"units": "m/s"}),
            "u10_speed": (dims, speed, {"units": "m/s"}),
            "hs": (dims, hs, {"units": "m"}),
            "wind_valid": (dims, wind_valid.astype("uint8")),
            "wave_valid": (dims, wave_valid.astype("uint8")),
            "joint_valid": (dims, joint.astype("uint8")),
        }, coords={"valid_time": expected.values, "latitude": lat, "longitude": lon},
            attrs={"year": year, "month": month, "source": contract["dataset"],
                   "spatial_method": "exact_coordinate_selection_no_interpolation",
                   "wind_raw_sha256": sha256(wind_path), "wave_raw_sha256": sha256(wave_path)})
        target = archive_root / str(year) / f"{month:02d}" / f"samples_{year}{month:02d}.nc"
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name(target.name + ".tmp")
        ds.to_netcdf(staged, engine="h5netcdf")
        with xr.open_dataset(staged, engine="h5netcdf") as reread:
            xr.testing.assert_equal(ds, reread.load())
        staged.replace(target)
        wind_years.append(speed)
        wave_years.append(hs)
        records.append({"year": year,
                        "wind_raw": {"path": wind_path.relative_to(ROOT).as_posix(), "sha256": sha256(wind_path)},
                        "wave_raw": {"path": wave_path.relative_to(ROOT).as_posix(), "sha256": sha256(wave_path)},
                        "standardized": {"path": target.relative_to(ROOT).as_posix(), "sha256": sha256(target)},
                        "expected_times": times_per_year, "wind_valid_samples": int(wind_valid.sum()),
                        "wave_valid_samples": int(wave_valid.sum()), "joint_valid_samples": int(joint.sum())})
        print(f"{year}: {month} 月样本完成", flush=True)

    def stats(year_arrays: list[np.ndarray]) -> tuple:
        yearly = np.stack(year_arrays)
        pooled = yearly.reshape(20 * times_per_year, len(lat), len(lon))
        count = np.isfinite(pooled).sum(axis=0).astype("int32")
        years = np.isfinite(yearly).any(axis=1).sum(axis=0).astype("uint8")
        flat = np.asarray(pooled, dtype=np.float64).reshape(pooled.shape[0], -1)
        has_value = count.ravel() > 0
        q95 = np.full(flat.shape[1], np.nan)
        q99 = np.full(flat.shape[1], np.nan)
        q95[has_value] = np.nanquantile(flat[:, has_value], .95, axis=0, method="linear")
        q99[has_value] = np.nanquantile(flat[:, has_value], .99, axis=0, method="linear")
        return q95.reshape(count.shape), q99.reshape(count.shape), count, years

    wp95, wp99, wc, wy = stats(wind_years)
    hp95, hp99, hc, hy = stats(wave_years)
    joint_years = [np.where(np.isfinite(w) & np.isfinite(h), 1.0, np.nan)
                   for w, h in zip(wind_years, wave_years)]
    _, _, jc, jy = stats(joint_years)
    expected = 20 * times_per_year
    dims = ("month", "latitude", "longitude")
    quality = lambda c: np.where(c == 0, 0, np.where(c == expected, 2, 1)).astype("uint8")
    ds = xr.Dataset({
        "wind_threshold_ms": (dims, wp95[None], {"units": "m/s"}),
        "hs_threshold_m": (dims, hp95[None], {"units": "m"}),
        "wind_p99_ms": (dims, wp99[None], {"units": "m/s"}),
        "hs_p99_m": (dims, hp99[None], {"units": "m"}),
        "wind_sample_count": (dims, wc[None]), "hs_sample_count": (dims, hc[None]),
        "joint_sample_count": (dims, jc[None]),
        "wind_missing_fraction": (dims, (1 - wc / expected)[None]),
        "hs_missing_fraction": (dims, (1 - hc / expected)[None]),
        "joint_missing_fraction": (dims, (1 - jc / expected)[None]),
        "wind_valid_year_count": (dims, wy[None]), "hs_valid_year_count": (dims, hy[None]),
        "joint_valid_year_count": (dims, jy[None]),
        "wind_quality_status": (dims, quality(wc)[None]),
        "hs_quality_status": (dims, quality(hc)[None]),
    }, coords={"month": [month], "latitude": lat, "longitude": lon}, attrs={
        "baseline_id": baseline_id, "source": "ERA5 reanalysis-era5-single-levels (Copernicus Climate Data Store)",
        "reference_start": "2001-01-01", "reference_end": "2020-12-31",
        "seasonality": "calendar_month", "quantile": .95, "additional_quantile": .99,
        "quantile_method": "linear", "sample_interval_hours": 3,
        "variable_statistic": "instantaneous", "wind_variable": "u10_speed", "wave_variable": "hs",
        "is_demo": 0, "covered_months": f"{month:02d}", "expected_samples_per_grid": expected,
        "spatial_method": "exact coordinate selection then hypot; no interpolation",
        "missing_policy": "retain NaN; no filling", "quantile_calculation_dtype": "float64"})
    stage = published.with_name(published.name + ".building")
    if stage.exists():
        raise FileExistsError(f"未完成的 {month} 月发布暂存目录已存在：{stage}")
    stage.mkdir(parents=True)
    threshold = stage / "thresholds.nc"
    ds.to_netcdf(threshold, engine="h5netcdf")
    with xr.open_dataset(threshold, engine="h5netcdf") as reread:
        xr.testing.assert_equal(ds, reread.load())
    manifest = {"baseline_id": baseline_id, "status": "published",
                "created_utc": datetime.now(timezone.utc).isoformat(), "covered_months": [month],
                "expected_samples_per_grid": expected,
                "thresholds_sha256": sha256(threshold), "contract_sha256": sha256(CONTRACT),
                "processing_script_path": Path(__file__).relative_to(ROOT).as_posix(),
                "processing_script_sha256": sha256(Path(__file__)),
                "reference_years": [2001, 2020], "source_dataset": contract["dataset"],
                "source_url": "https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels",
                "yearly_sources_and_samples": records,
                "wind_valid_samples": int(wc.sum()), "wave_valid_samples": int(hc.sum()),
                "joint_valid_samples": int(jc.sum())}
    (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    stage.replace(published)
    print(f"已发布 {baseline_id}", flush=True)


if __name__ == "__main__":
    build()
