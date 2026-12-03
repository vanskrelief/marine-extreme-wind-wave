"""独立核查 10 月基准：原始数据、全格点排序分位数、跨月预报接口。"""
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import csv
from datetime import datetime, timezone
import json
import numpy as np
import pandas as pd
import xarray as xr
from src.member_a.trial_download_climatology import open_raw, sha256
from src.member_b.forecast_adapter import adapt_cube, attach_monthly_thresholds

BASE = ROOT/'data/processed/era5/climatology_2001_2020/baselines'
BASELINE_ID = 'era5clim-2001_2020-3h-0p5-calendar_month-m10-v1-r02'
OUTPUT = ROOT/'outputs/member_A_october_baseline_20261011'


def sorted_quantile(samples, quantile):
    """用排序、秩和线性插值独立核查，不调用构建脚本或 nanquantile。"""
    # 原始样本为 float32；先提升精度，避免相邻秩值相减时先在 float32 中舍入。
    flat = np.asarray(samples, dtype=np.float64).reshape(samples.shape[0], -1)
    counts = np.isfinite(flat).sum(axis=0)
    values = np.sort(np.where(np.isfinite(flat), flat, np.nan), axis=0)
    available = counts > 0
    columns = np.flatnonzero(available)
    rank = (counts[available]-1)*quantile
    low, high = np.floor(rank).astype(int), np.ceil(rank).astype(int)
    part = rank-low
    result = np.full(flat.shape[1], np.nan)
    result[available] = values[low, columns]+part*(values[high, columns]-values[low, columns])
    return result.reshape(samples.shape[1:])


def main():
    path = BASE/BASELINE_ID
    manifest = json.loads((path/'manifest.json').read_text(encoding='utf-8'))
    assert manifest['status'] == 'published' and manifest['covered_months'] == [10]
    assert manifest['baseline_id'] == BASELINE_ID and manifest['expected_samples_per_grid'] == 4960
    assert sha256(path/'thresholds.nc') == manifest['thresholds_sha256']
    assert sha256(ROOT/'config/member_a_climatology_contract_v1.json') == manifest['contract_sha256']
    assert sha256(ROOT/manifest['processing_script_path']) == manifest['processing_script_sha256']
    with xr.open_dataset(path/'thresholds.nc', engine='h5netcdf') as opened:
        baseline = opened.load()
    expected_attrs = {'seasonality': 'calendar_month', 'quantile': .95,
                      'additional_quantile': .99, 'quantile_method': 'linear',
                      'sample_interval_hours': 3, 'is_demo': 0,
                      'reference_start': '2001-01-01', 'reference_end': '2020-12-31'}
    for key, value in expected_attrs.items():
        assert baseline.attrs[key] == value, key
    assert list(baseline.month.values) == [10]
    lat, lon = np.arange(34., 19.9, -.5), np.arange(118., 132.1, .5)
    np.testing.assert_array_equal(baseline.latitude, lat)
    np.testing.assert_array_equal(baseline.longitude, lon)
    assert [v['year'] for v in manifest['yearly_sources_and_samples']] == list(range(2001, 2021))
    wind, wave, checks = [], [], []
    for entry in manifest['yearly_sources_and_samples']:
        year = entry['year']
        for kind in ('wind_raw', 'wave_raw', 'standardized'):
            assert sha256(ROOT/entry[kind]['path']) == entry[kind]['sha256']
        report = json.loads((ROOT/f'data/raw/era5/climatology_2001_2020/{year}/10/trial_verification.json').read_text(encoding='utf-8'))
        assert report['status'] == 'passed' and report['year'] == year and report['month'] == 10
        for kind in ('wind', 'wave'):
            assert report['time'][kind]['actual_times'] == 248
            assert report['time'][kind]['missing_times'] == report['time'][kind]['duplicate_times'] == 0
        raw_wind = open_raw(ROOT/entry['wind_raw']['path'])
        raw_wave = open_raw(ROOT/entry['wave_raw']['path'])
        expected_times = pd.date_range(f'{year}-10-01', periods=248, freq='3h')
        assert pd.DatetimeIndex(raw_wind.valid_time.values).equals(expected_times)
        assert pd.DatetimeIndex(raw_wave.valid_time.values).equals(expected_times)
        selected = raw_wind[['u10', 'v10']].sel(latitude=lat, longitude=lon)
        u, v, hs = selected.u10.values, selected.v10.values, raw_wave.swh.values
        for values in (u, v, hs):
            assert not np.isinf(values).any()
        assert not np.any(np.isfinite(hs) & (hs < 0))
        speed = np.where(np.isfinite(u) & np.isfinite(v), np.hypot(u, v), np.nan)
        with xr.open_dataset(ROOT/entry['standardized']['path'], engine='h5netcdf') as samples:
            assert samples.attrs['year'] == year and samples.attrs['month'] == 10
            assert pd.DatetimeIndex(samples.valid_time.values).equals(expected_times)
            for name, values in [('u10', u), ('v10', v), ('u10_speed', speed), ('hs', hs)]:
                np.testing.assert_array_equal(samples[name], values)
            for name, values in [('wind_valid', np.isfinite(speed)), ('wave_valid', np.isfinite(hs)),
                                 ('joint_valid', np.isfinite(speed) & np.isfinite(hs))]:
                np.testing.assert_array_equal(samples[name], values.astype('uint8'))
        wind.append(speed)
        wave.append(hs)
        checks.append({'year': year, 'times': 248, 'source_hashes': 'passed', 'values': 'passed'})
        print(f'{year}: raw and standardized samples verified', flush=True)
    pooled_wind, pooled_wave = np.concatenate(wind), np.concatenate(wave)
    joint = np.isfinite(pooled_wind) & np.isfinite(pooled_wave)
    for values, prefix, p95_name, p99_name, count_name, year_name in [
        (pooled_wind, 'wind', 'wind_threshold_ms', 'wind_p99_ms', 'wind_sample_count', 'wind_valid_year_count'),
        (pooled_wave, 'hs', 'hs_threshold_m', 'hs_p99_m', 'hs_sample_count', 'hs_valid_year_count')]:
        count = np.isfinite(values).sum(axis=0)
        for quantile, name in [(.95, p95_name), (.99, p99_name)]:
            actual = baseline[name].sel(month=10).values
            expected = sorted_quantile(values, quantile)
            assert actual.dtype == np.dtype('float64'), name
            np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12, equal_nan=True)
            assert np.array_equal(np.isfinite(actual), count > 0)
            assert (actual[np.isfinite(actual)] > 0).all()
        np.testing.assert_array_equal(baseline[count_name].sel(month=10), count)
        np.testing.assert_allclose(baseline[prefix+'_missing_fraction'].sel(month=10), 1-count/4960)
        np.testing.assert_array_equal(baseline[year_name].sel(month=10), np.isfinite(values).reshape(20, 248, 29, 29).any(axis=1).sum(axis=0))
        np.testing.assert_array_equal(baseline[prefix+'_quality_status'].sel(month=10), np.where(count == 0, 0, np.where(count == 4960, 2, 1)))
    np.testing.assert_array_equal(baseline.joint_sample_count.sel(month=10), joint.sum(axis=0))
    np.testing.assert_allclose(baseline.joint_missing_fraction.sel(month=10), 1-joint.sum(axis=0)/4960)
    np.testing.assert_array_equal(baseline.joint_valid_year_count.sel(month=10), joint.reshape(20, 248, 29, 29).any(axis=1).sum(axis=0))
    for field, count in [('wind_valid_samples', np.isfinite(pooled_wind).sum()),
                         ('wave_valid_samples', np.isfinite(pooled_wave).sum()), ('joint_valid_samples', joint.sum())]:
        assert manifest[field] == int(count)

    # 只核查适配接口，不发布新的事件结果，不改变旧四轮分析契约。
    contract = json.loads((ROOT/'config/member_b_stage3_contract_v1.json').read_text(encoding='utf-8'))
    september_path = BASE/'era5clim-2001_2020-3h-0p5-calendar_month-m09-v1-r01/thresholds.nc'
    with xr.open_dataset(september_path, engine='h5netcdf') as opened:
        september = opened.load()
    references = [(september, {'path': september_path.relative_to(ROOT).as_posix(), 'sha256': sha256(september_path)}),
                  (baseline, {'path': (path/'thresholds.nc').relative_to(ROOT).as_posix(), 'sha256': manifest['thresholds_sha256']})]
    coverage = []
    for folder in sorted((ROOT/'data/forecast/ecmwf_ifs').iterdir()):
        if not folder.is_dir() or not ('2026092700' <= folder.name <= '2026101018') or not (folder/'manifest.json').exists():
            continue
        raw_manifest = json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        if raw_manifest.get('status') != 'complete':
            continue
        assert sha256(folder/'forecast_cube.nc') == raw_manifest['nc_sha256']
        with xr.open_dataset(folder/'forecast_cube.nc', engine='h5netcdf') as opened:
            cube = opened.load()
        row = {'cycle_id': folder.name, 'source_id': 'ecmwf_ifs_open_data_fc_oper_wave_0p25',
               'status': 'complete', 'lead_count': 25, 'init_time_utc': raw_manifest['init_time'],
               'valid_time_start_utc': str(cube.valid_time.values[0].astype('datetime64[s]'))+'Z',
               'valid_time_end_utc': str(cube.valid_time.values[-1].astype('datetime64[s]'))+'Z',
               'manifest_sha256': sha256(folder/'manifest.json'), 'cube_sha256': raw_manifest['nc_sha256']}
        adapted = adapt_cube(cube, row, contract)
        result, rows = attach_monthly_thresholds(adapted, references)
        for i, entry in enumerate(rows):
            assert entry['analysis_status'] != 'missing_month_baseline'
            month = int(result.utc_month.values[i])
            base = september if month == 9 else baseline
            assert month in (9, 10)
            for field in ('wind_threshold_ms', 'hs_threshold_m'):
                np.testing.assert_array_equal(result[field].values[i], base[field].sel(month=month).values)
        for name in ('u10', 'v10', 'u10_speed', 'hs', 'joint_valid'):
            np.testing.assert_array_equal(result[name].values, cube[name].values)
        coverage.extend(rows)
    assert coverage and any(r['utc_month'] == 10 for r in coverage)
    previous = json.loads((OUTPUT/'previous_baselines_sha256.json').read_text(encoding='utf-8'))
    assert all(sha256(ROOT/name) == value for name, value in previous.items())
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with (OUTPUT/'forecast_threshold_coverage.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(coverage[0]))
        writer.writeheader()
        writer.writerows(coverage)
    both = np.isfinite(baseline.wind_threshold_ms.values[0]) & np.isfinite(baseline.hs_threshold_m.values[0])
    report = {'status': 'passed', 'verified_at_utc': datetime.now(timezone.utc).isoformat(),
              'baseline_id': BASELINE_ID, 'thresholds_sha256': manifest['thresholds_sha256'],
              'years': 20, 'times_per_year': 248, 'expected_samples_per_grid': 4960, 'grid': [29, 29],
              'quantile_check': 'independent float64 sorted order statistics and linear interpolation; tolerance 1e-12; all 841 cells, P95 and P99',
              'year_checks': checks, 'wind_threshold_cells': int(np.isfinite(baseline.wind_threshold_ms).sum()),
              'wave_threshold_cells': int(np.isfinite(baseline.hs_threshold_m).sum()),
              'joint_threshold_cells': int(both.sum()),
              'forecast_cycles_checked': len({r['cycle_id'] for r in coverage}), 'forecast_times_checked': len(coverage),
              'october_times_checked': sum(r['utc_month'] == 10 for r in coverage),
              'october_usable_cells_per_time_min': min(r['analysis_valid_cells'] for r in coverage if r['utc_month'] == 10),
              'october_usable_cells_per_time_max': max(r['analysis_valid_cells'] for r in coverage if r['utc_month'] == 10),
              'old_baselines_unchanged': True, 'new_event_results_published': False,
              'coverage_file': 'forecast_threshold_coverage.csv', 'checks': [
                  'all source hashes', 'complete timestamps and exact grid alignment', 'source values and masks',
                  'all-grid P95/P99', 'sample counts, missing fractions, year counts and quality status',
                  'valid-time month selection for September and October', 'physical forecast values preserved']}
    (OUTPUT/'baseline_verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items() if k != 'year_checks'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
