"""统一阈值接口：只读取外部气候基准，绝不从事件窗口估算P95。"""
from pathlib import Path
import hashlib
import json
import numpy as np
import pandas as pd
import xarray as xr

MODES = ('experimental_absolute', 'climatology_p95')


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def read_thresholds(ds, cfg, baseline_path=None, allow_demo=False):
    """返回与输入完全同维的阈值场和来源说明；坐标重排允许，插值禁止。"""
    mode = cfg.get('threshold_mode', 'experimental_absolute')
    if mode not in MODES:
        raise ValueError(f'不支持阈值模式: {mode}；可用: {MODES}')
    if mode == 'experimental_absolute':
        if baseline_path is not None:
            raise ValueError('绝对阈值模式不能同时提供气候基准文件')
        values = [float(cfg[k]) for k in ('wind_threshold_ms', 'hs_threshold_m')]
        if not all(np.isfinite(x) and x > 0 for x in values):
            raise ValueError('绝对阈值必须为正有限数')
        fields = xr.Dataset({k: xr.full_like(ds.u10_speed, v, dtype=float)
                             for k, v in zip(('wind_threshold_ms', 'hs_threshold_m'), values)})
        meta = dict(threshold_mode=mode, comparison='>=', is_demo=False,
                    meaning='experimental thresholds; not climatological extremes or operational risk',
                    wind_threshold_ms=values[0], hs_threshold_m=values[1])
    else:
        if baseline_path is None or not Path(baseline_path).is_file():
            raise ValueError('climatology_p95必须提供存在的基准NetCDF；禁止回退为案例分位或绝对阈值')
        before = sha256(baseline_path)
        with xr.open_dataset(baseline_path, engine='h5netcdf') as opened:
            baseline = opened.load()
        if sha256(baseline_path) != before:
            raise ValueError('基准文件在读取时发生变化')
        attrs = baseline.attrs
        for key in ('baseline_id', 'source', 'reference_start', 'reference_end',
                    'seasonality', 'quantile', 'sample_interval_hours', 'variable_statistic', 'is_demo',
                    'wind_variable', 'wave_variable'):
            if key not in attrs or str(attrs[key]).strip() == '':
                raise ValueError(f'基准缺少元数据: {key}')
        if attrs['is_demo'] not in (0, 1):
            raise ValueError('基准is_demo必须为整数0或1')
        demo = bool(attrs['is_demo'])
        if demo and not allow_demo:
            raise ValueError('人工基准仅供测试，必须显式使用--allow-demo-baseline')
        start, end = pd.Timestamp(attrs['reference_start']), pd.Timestamp(attrs['reference_end'])
        if start.tzinfo is not None or end.tzinfo is not None:
            raise ValueError('基准日期须使用无时区的YYYY-MM-DD日期')
        if end < start or (end - start).days < 730:
            raise ValueError('基准必须至少覆盖730天；这仅是接口下限，不证明气候代表性')
        if end.normalize() >= pd.Timestamp(ds.valid_time.values[0]).normalize():
            raise ValueError('基准结束日期须早于案例首日，禁止使用事件期间或未来数据')
        if float(attrs['quantile']) != .95:
            raise ValueError('climatology_p95只接受quantile=0.95')
        if float(attrs['sample_interval_hours']) != cfg['time_step_hours'] or attrs['variable_statistic'] != 'instantaneous':
            raise ValueError('基准必须与输入的3小时瞬时采样口径一致')
        if attrs['wind_variable'] != 'u10_speed' or attrs['wave_variable'] != 'hs':
            raise ValueError('基准变量须为u10_speed与hs，不能把阵风或最大单波高当作输入变量')
        seasonal = attrs['seasonality']
        if seasonal not in ('calendar_month', 'year_round'):
            raise ValueError('seasonality仅支持calendar_month或year_round')
        dims = ('month', 'latitude', 'longitude') if seasonal == 'calendar_month' else ('latitude', 'longitude')
        for axis in ('latitude', 'longitude'):
            if axis not in baseline.coords or baseline[axis].dims != (axis,):
                raise ValueError(f'基准缺少一维坐标: {axis}')
            a, b = baseline[axis].values, ds[axis].values
            if len(np.unique(a)) != len(a) or not np.array_equal(np.sort(a), np.sort(b)):
                raise ValueError(f'基准{axis}必须与输入格点完全一致，不能静默插值')
        if seasonal == 'calendar_month':
            if 'month' not in baseline.coords or baseline.month.dims != ('month',):
                raise ValueError('月基准缺少一维month坐标')
            months = baseline.month.values
            if len(set(months.tolist())) != len(months) or any(x not in range(1, 13) for x in months):
                raise ValueError('month必须为唯一的1—12整数')
            if not set(ds.valid_time.dt.month.values.tolist()).issubset(set(months.tolist())):
                raise ValueError('月基准未覆盖案例所需月份')
        fields = xr.Dataset()
        for key, unit in [('wind_threshold_ms', 'm/s'), ('hs_threshold_m', 'm')]:
            if key not in baseline or set(baseline[key].dims) != set(dims):
                raise ValueError(f'基准{key}维度必须为{dims}')
            var = baseline[key]
            if var.attrs.get('units') != unit:
                raise ValueError(f'{key}单位必须为{unit}')
            var = var.sel(latitude=ds.latitude, longitude=ds.longitude)
            if seasonal == 'calendar_month':
                var = var.sel(month=ds.valid_time.dt.month).drop_vars('month')
            fields[key] = var.broadcast_like(ds.u10_speed).transpose(*ds.u10_speed.dims)
        meta = {key: attrs[key] for key in ('baseline_id', 'source', 'reference_start', 'reference_end', 'seasonality', 'variable_statistic', 'wind_variable', 'wave_variable')}
        meta.update(threshold_mode=mode, comparison='>=', is_demo=demo, quantile=.95,
                    sample_interval_hours=float(attrs['sample_interval_hours']), baseline_sha256=before,
                    meaning='marginal P95 thresholds; not a joint return period or operational risk')
    for key, unit in [('wind_threshold_ms', 'm/s'), ('hs_threshold_m', 'm')]:
        values = fields[key].values
        if np.isinf(values).any() or np.any(np.isfinite(values) & (values <= 0)):
            raise ValueError(f'{key}包含无穷或非正阈值')
        if np.any((ds.joint_valid.values == 1) & ~np.isfinite(values)):
            raise ValueError(f'{key}缺失覆盖了共同有效格点；禁止静默丢弃这些格点')
        fields[key].attrs['units'] = unit
    fields.attrs['threshold_metadata_json'] = json.dumps(meta, ensure_ascii=False)
    return fields, meta
