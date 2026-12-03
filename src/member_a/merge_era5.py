"""合并本项目 2026-07-08 至 14 日风浪文件；不重网格，不修改原文件。"""
from pathlib import Path
import hashlib
import json
import numpy as np
import xarray as xr

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = next((p for p in (SCRIPT_DIR, *SCRIPT_DIR.parents) if (p / 'data').is_dir()), SCRIPT_DIR)
RAW = ROOT / 'data/raw/era5/bavi_2026'
OUT = ROOT / 'data/processed/era5/bavi_2026'
EXPECTED = np.arange(np.datetime64('2026-07-08T00', 'h'),
                     np.datetime64('2026-07-15T00', 'h'),
                     np.timedelta64(3, 'h')).astype('datetime64[ns]')


def digest(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def read(p):
    with p.open('rb') as f, xr.open_dataset(f, engine='h5netcdf') as d:
        return d.load()


def merge(kind, variables):
    paths = [RAW/kind/f'0711{kind}.nc', RAW/kind/f'0708-0710_0712-0714{kind}.nc']
    hashes = {str(p.relative_to(ROOT)): digest(p) for p in paths}
    datasets = [read(p) for p in paths]
    base = datasets[0]
    for d in datasets:
        if set(d.data_vars) != set(variables):
            raise ValueError(f'{kind}: 变量不一致')
        for coord in ('latitude', 'longitude', 'number'):
            xr.testing.assert_equal(base[coord], d[coord])
        for var, units in variables.items():
            if d[var].attrs.get('units') != units:
                raise ValueError(f'{var}: 单位不一致')
            if d[var].dims != ('valid_time', 'latitude', 'longitude'):
                raise ValueError(f'{var}: 维度不一致')
        if set(d.expver.values.tolist()) != set(base.expver.values.tolist()):
            raise ValueError(f'{kind}: 资料版本不一致')
    result = xr.concat(datasets, dim='valid_time', data_vars='minimal',
                       coords='minimal', compat='equals', join='exact',
                       combine_attrs='drop_conflicts').sortby('valid_time')
    if not np.array_equal(result.valid_time.values, EXPECTED):
        raise ValueError(f'{kind}: 存在缺失、重复或非预期时次，停止输出')
    result.attrs['merge_source_files'] = json.dumps(list(hashes), ensure_ascii=False)
    result.attrs['merge_note'] = 'Concatenated and sorted by valid_time; no regridding or value changes.'
    result.attrs['source_histories'] = json.dumps([d.attrs.get('history', '') for d in datasets])
    target = OUT / f'era5_{kind}_20260708_20260714.nc'
    temp = target.with_suffix('.tmp.nc')
    # 移除继承的压缩分块等设置，以当前维度无损写出。
    for name in result.variables:
        result[name].encoding = {}
    result.to_netcdf(temp, engine='h5netcdf')
    reloaded = read(temp)
    xr.testing.assert_equal(result, reloaded)
    # 对照每个原文件的每个变量，校验写出后的数值及缺测位置。
    for source in datasets:
        for var in variables:
            np.testing.assert_array_equal(
                reloaded[var].sel(valid_time=source.valid_time).values,
                source[var].values)
    for p in paths:
        if digest(p) != hashes[str(p.relative_to(ROOT))]:
            raise RuntimeError('原文件校验和改变')
    temp.replace(target)
    return {'output': str(target.relative_to(ROOT)), 'sha256': digest(target),
            'source_sha256': hashes, 'sizes': dict(result.sizes),
            'start_utc': str(EXPECTED[0]), 'end_utc': str(EXPECTED[-1]),
            'expver': np.unique(result.expver.values).tolist(),
            'missing_values': {v: int(result[v].isnull().sum()) for v in variables},
            'time_check': '56 unique consecutive 3-hourly samples',
            'reload_and_source_value_check': 'passed', 'raw_files_unchanged': True}


if __name__ == '__main__':
    OUT.mkdir(parents=True, exist_ok=True)
    reports = [merge('wind', {'u10':'m s**-1', 'v10':'m s**-1'}), merge('wave', {'swh':'m'})]
    (OUT/'merge_report.json').write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(reports, ensure_ascii=False, indent=2))
