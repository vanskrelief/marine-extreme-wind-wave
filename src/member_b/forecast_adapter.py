"""预报专用输入适配：保留原值与有效性，按 UTC 月份加载阈值。

本模块不调用历史严格阈值入口，不识别事件，也不把未知格点当作未超阈。
"""
from pathlib import Path
import json
import re

import numpy as np
import pandas as pd
import xarray as xr

from .threshold_modes import sha256

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = 'config/member_b_stage3_contract_v1.json'
SCHEMA_DOCUMENT = 'schema_member_B_stage3_v1.md'
ADAPTER_VERSION = 'forecast-adapter-1.0.0'
INPUT_DIMS = ('lead_hours', 'latitude', 'longitude')
OUTPUT_DIMS = ('valid_time', 'latitude', 'longitude')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def resolve_reference_path(relative, root=ROOT):
    root = Path(root).resolve()
    path = root / relative
    if relative == SCHEMA_DOCUMENT and not path.is_file():
        # 冻结契约保留原路径，GitHub 副本将规范移到 docs。
        path = root / 'docs' / SCHEMA_DOCUMENT
    path = path.resolve()
    require(path.is_relative_to(root), '引用越出项目目录')
    return path


def checked_path(reference, root=ROOT):
    path = resolve_reference_path(reference['path'], root)
    require(sha256(path) == reference['sha256'], f'来源哈希不符: {reference["path"]}')
    return path


def utc_timestamp(value):
    stamp = pd.Timestamp(value)
    require(not pd.isna(stamp) and stamp.tzinfo is not None, '元数据时间必须显式包含 UTC 时区')
    require(stamp.utcoffset().total_seconds() == 0, '元数据时间必须为 UTC')
    return stamp.tz_convert('UTC').tz_localize(None).to_datetime64().astype('datetime64[ns]')


def adapt_cube(cube, record, contract):
    """纯内存适配；输入 Dataset 不修改。完整周期契约不接受缺失时效。

    文件真实性由 load_forecast_cycle 核验，此函数额外核对实际内容与记录。
    """
    require(record.get('status') == 'complete', '只接受 complete 预报')
    require(bool(record.get('source_id')), 'source_id 缺失')
    require(re.fullmatch(r'\d{10}', record.get('cycle_id', '')) is not None, 'cycle_id 格式错误')
    expected_leads = np.array(contract['adapter']['lead_hours'])
    require(set(cube.sizes) == set(INPUT_DIMS), '预报维度不符')
    require(cube.lead_hours.dims == ('lead_hours',), '时效坐标必须一维')
    require(np.issubdtype(cube.lead_hours.dtype, np.integer), '时效须为整数小时')
    require(np.array_equal(cube.lead_hours.values, expected_leads), '时效缺失、重复或非递增')
    for axis, expected in [('latitude', np.arange(34., 19.9, -.5)),
                           ('longitude', np.arange(118., 132.1, .5))]:
        require(cube[axis].dims == (axis,), f'{axis}须为一维坐标')
        require(np.array_equal(cube[axis].values, expected), f'{axis}不符合冻结网格，禁止插值')
    init = utc_timestamp(record['init_time_utc'])
    require(cube.init_time.dims == () and cube.init_time.values == init, '起报时刻不一致')
    require(pd.Timestamp(init).strftime('%Y%m%d%H') == record['cycle_id'], '循环编号与起报时间不符')
    require(pd.Timestamp(init).minute == pd.Timestamp(init).second == pd.Timestamp(init).microsecond == 0
            and pd.Timestamp(init).nanosecond == 0 and pd.Timestamp(init).hour in (0, 6, 12, 18), '起报时刻不在合法循环')
    times = init + expected_leads.astype('timedelta64[h]')
    require(cube.valid_time.dims == ('lead_hours',), 'valid_time 必须依附 lead_hours')
    require(np.array_equal(cube.valid_time.values, times), 'valid_time != init_time + lead_hours')
    require(utc_timestamp(record['valid_time_start_utc']) == times[0] and
            utc_timestamp(record['valid_time_end_utc']) == times[-1], '记录有效时间边界不符')
    require(record['lead_count'] == len(times), '记录时效个数不符')
    for name in contract['adapter']['required_fields']:
        require(name in cube and cube[name].dims == INPUT_DIMS, f'{name}缺失或维序错误')
    for name in ('u10', 'v10', 'u10_speed', 'hs'):
        units = ('m',) if name == 'hs' else ('m/s', 'm s**-1')
        require(cube[name].attrs.get('units') in units, f'{name}单位不支持')
        require(not np.isinf(cube[name].values).any(), f'{name}含无穷值')
    require(not (cube.hs.values[np.isfinite(cube.hs.values)] < 0).any(), '浪高不能为负数')
    require(np.allclose(cube.u10_speed, np.hypot(cube.u10, cube.v10),
                        equal_nan=True, rtol=1e-6, atol=1e-7), '风速与 u/v 不一致')
    wind = np.isfinite(cube.u10.values) & np.isfinite(cube.v10.values)
    wave = np.isfinite(cube.hs.values)
    for name, expected in [('wind_valid', wind), ('wave_valid', wave), ('joint_valid', wind & wave)]:
        require(np.array_equal(cube[name].values, expected.astype('uint8')), f'{name}与原值不符')
    # swap_dims 只改变维度索引；保留 lead_hours(valid_time) 与标量 init_time。
    out = cube.copy(deep=True).swap_dims({'lead_hours': 'valid_time'})
    for name in ('u10', 'v10', 'u10_speed'):
        out[name].attrs['units'] = 'm/s'
    for name in ('wind_valid', 'wave_valid', 'joint_valid'):
        out[name] = out[name].astype('uint8')
    out.attrs.update(adapter_version=ADAPTER_VERSION, timezone='UTC',
                     source_id=record['source_id'], cycle_id=record['cycle_id'],
                     init_time_utc=record['init_time_utc'], cube_sha256=record['cube_sha256'],
                     manifest_sha256=record['manifest_sha256'],
                     forecast_rule_version=contract['forecast_rule_version'],
                     input_record_json=json.dumps(record, ensure_ascii=False, allow_nan=False))
    return out


def validate_baseline(base, ds, *, retrospective_history=False):
    """校验月基准的统计口径、年代、变量和精确网格；缺值允许，坏值拒绝。"""
    attrs = base.attrs
    for key in ('baseline_id', 'source', 'reference_start', 'reference_end'):
        require(isinstance(attrs.get(key), str) and bool(attrs[key].strip()), f'基准缺少 {key}')
    fixed = {'seasonality': 'calendar_month', 'quantile': .95, 'sample_interval_hours': 3,
             'variable_statistic': 'instantaneous', 'wind_variable': 'u10_speed',
             'wave_variable': 'hs', 'is_demo': 0}
    for key, expected in fixed.items():
        require(attrs.get(key) == expected, f'基准 {key} 不符合正式月 P95 口径')
    for key in ('reference_start', 'reference_end'):
        require(re.fullmatch(r'\d{4}-\d{2}-\d{2}', attrs[key]) is not None, '基准日期格式应为 YYYY-MM-DD')
    start, end = pd.Timestamp(attrs['reference_start']), pd.Timestamp(attrs['reference_end'])
    require((end - start).days >= 730 and (retrospective_history or end < pd.Timestamp(ds.valid_time.values[0]).normalize()),
            '基准年代不足或使用未来资料')
    require('month' in base.coords and base.month.dims == ('month',), '缺少月坐标')
    months = base.month.values
    require(np.issubdtype(months.dtype, np.integer) and len(months) > 0 and
            len(np.unique(months)) == len(months) and np.isin(months, np.arange(1, 13)).all(), '月份必须为唯一 1—12 整数')
    for axis in ('latitude', 'longitude'):
        require(axis in base.coords and base[axis].dims == (axis,), '基准缺少一维空间坐标')
        values = base[axis].values
        require(len(np.unique(values)) == len(values) and
                np.array_equal(np.sort(values), np.sort(ds[axis].values)), f'基准 {axis} 不匹配；不插值')
    for name, unit in [('wind_threshold_ms', 'm/s'), ('hs_threshold_m', 'm')]:
        require(name in base and set(base[name].dims) == {'month', 'latitude', 'longitude'}, '阈值维度错误')
        require(base[name].attrs.get('units') == unit, '阈值单位错误')
        values = base[name].values
        require(not np.isinf(values).any() and not np.any(np.isfinite(values) & (values <= 0)), '阈值含无穷或非正值')
    aligned = base.sel(latitude=ds.latitude, longitude=ds.longitude)
    return aligned


def attach_monthly_thresholds(ds, baselines, *, retrospective_history=False):
    """baselines 为 [(已加载 Dataset, {path,sha256}), ...]。

    同一月份出现两份基准时拒绝歧义；缺整月用 NaN 和显式状态，绝不借邻月。
    返回 (完整适配 Dataset, 逐时覆盖说明列表)。
    """
    month_lookup = {}
    for base, reference in baselines:
        aligned = validate_baseline(base, ds, retrospective_history=retrospective_history)
        for month in aligned.month.values.tolist():
            require(month not in month_lookup, f'月份 {month} 有重复基准，须显式选择版本')
            month_lookup[month] = (aligned.sel(month=month), reference, str(base.attrs['baseline_id']))
    out = ds.copy(deep=True)
    shape = out.u10_speed.shape
    wt, ht = np.full(shape, np.nan), np.full(shape, np.nan)
    ids, hashes, available = [], [], []
    for i, month in enumerate(out.valid_time.dt.month.values.tolist()):
        entry = month_lookup.get(month)
        available.append(int(entry is not None))
        if entry is None:
            ids.append('')
            hashes.append('')
            continue
        base, reference, baseline_id = entry
        wt[i] = base.wind_threshold_ms.transpose('latitude', 'longitude').values
        ht[i] = base.hs_threshold_m.transpose('latitude', 'longitude').values
        ids.append(baseline_id)
        hashes.append(reference['sha256'])
    for name, values, unit in [('wind_threshold_ms', wt, 'm/s'), ('hs_threshold_m', ht, 'm')]:
        out[name] = (OUTPUT_DIMS, values, {'units': unit})
    masks = {'wind_threshold_valid': np.isfinite(wt) & (wt > 0),
             'wave_threshold_valid': np.isfinite(ht) & (ht > 0)}
    masks['wind_analysis_valid'] = (out.wind_valid.values == 1) & masks['wind_threshold_valid']
    masks['wave_analysis_valid'] = (out.wave_valid.values == 1) & masks['wave_threshold_valid']
    masks['analysis_valid'] = masks['wind_analysis_valid'] & masks['wave_analysis_valid']
    for name, mask in masks.items():
        out[name] = (OUTPUT_DIMS, mask.astype('uint8'), {'meaning': '1=usable, 0=unknown or unavailable; never implies below threshold'})
    out['baseline_month_available'] = ('valid_time', np.array(available, dtype='uint8'))
    out['baseline_id'] = ('valid_time', np.array(ids, dtype=str))
    out['baseline_sha256'] = ('valid_time', np.array(hashes, dtype=str))
    out['utc_month'] = ('valid_time', out.valid_time.dt.month.values.astype('uint8'))
    # 面积比例只用相同比例的球面权重；不引入新的地球半径口径。
    lat = np.deg2rad(out.latitude.values)
    upper = np.minimum(lat + np.deg2rad(.25), np.pi / 2)
    lower = np.maximum(lat - np.deg2rad(.25), -np.pi / 2)
    weights = np.broadcast_to((np.sin(upper) - np.sin(lower))[:, None], shape[1:])
    coverage = []
    statuses = []
    for i, time in enumerate(out.valid_time.values):
        joint = out.joint_valid.values[i] == 1
        usable = masks['analysis_valid'][i]
        count, total = int(usable.sum()), int(joint.sum())
        if not available[i]:
            status = 'missing_month_baseline'
        elif total == 0:
            status = 'no_joint_valid_forecast'
        elif count == 0:
            status = 'no_usable_threshold_support'
        elif count < total:
            status = 'partial_threshold_coverage'
        else:
            status = 'available'
        statuses.append(status)
        coverage.append({'cycle_id': out.attrs['cycle_id'], 'valid_time_utc': str(time.astype('datetime64[s]')) + 'Z',
                         'lead_hours': int(out.lead_hours.values[i]), 'utc_month': int(out.utc_month.values[i]),
                         'baseline_id': ids[i] or None, 'baseline_sha256': hashes[i] or None,
                         'analysis_status': status, 'grid_cells': int(joint.size),
                         'wind_valid_cells': int(out.wind_valid.values[i].sum()),
                         'wave_valid_cells': int(out.wave_valid.values[i].sum()),
                         'joint_valid_cells': total,
                         'wind_analysis_valid_cells': int(masks['wind_analysis_valid'][i].sum()),
                         'wave_analysis_valid_cells': int(masks['wave_analysis_valid'][i].sum()),
                         'analysis_valid_cells': count, 'joint_threshold_missing_cells': total - count,
                         'analysis_fraction_of_joint_valid_cells': count / total if total else None,
                         'analysis_area_fraction_of_joint_valid': float(weights[usable].sum() / weights[joint].sum()) if total else None,
                         'analysis_fraction_of_full_grid': count / joint.size})
        if 'domain_covered' in out:
            covered = int(out.domain_covered.values.sum())
            coverage[-1].update(covered_domain_cells=covered,
                                analysis_fraction_of_covered_domain=count / covered if covered else None)
    out['analysis_status'] = ('valid_time', np.array(statuses, dtype=str))
    out.attrs.update(threshold_mode='climatology_p95', comparison='>=',
                     baseline_references_json=json.dumps([r for _, r in baselines], ensure_ascii=False, allow_nan=False),
                     missing_policy='NaN retained; original validity preserved; use analysis_valid for climate analysis')
    return out, coverage


def load_forecast_cycle(cycle_id, contract_path=CONTRACT_PATH, root=ROOT):
    """正式入口只接受冻结四轮之一；读取前后核验文件，返回 dataset 与证据元数据。"""
    root = Path(root).resolve()
    contract_file = root / contract_path
    initial_hash = sha256(contract_file)
    c = read_json(contract_file)
    require(c['contract_version'] == '1.0.0' and c['forecast_rule_version'] == 'forecast-compound-p95-v1.0.0', '不支持的契约版本')
    # 锁定第1步契约本身，避免仅改配置却仍宣称沿用同一版本。
    freeze = read_json(root / 'outputs/member_B_stage3/step1/freeze_manifest.json')
    frozen = next(r for r in freeze['files'] if r['path'] == CONTRACT_PATH)
    require(initial_hash == frozen['sha256'], '第1步冻结契约已变化，须升版')
    refs = [c['schema_reference'], *c['locked_references'], c['input_package']]
    for ref in refs:
        checked_path(ref, root)
    m = read_json(root / c['input_package']['path'])
    require(m['status'] == 'complete', '回放包未完成')
    package_dir = Path(c['input_package']['path']).parent
    for name, item in m['files'].items():
        ref = {'path': (package_dir / name).as_posix(), 'sha256': item['sha256']}
        checked_path(ref, root)
        refs.append(ref)
    rows = read_json(root / package_dir / 'four_cycles.json')
    require([r['cycle_id'] for r in rows] == c['selected_cycle_ids'], '回放包循环列表与契约不符')
    require(cycle_id in c['selected_cycle_ids'], '循环不在冻结四轮中')
    record = next(r for r in rows if r['cycle_id'] == cycle_id)
    for field in ('cube', 'manifest'):
        refs.append({'path': record[f'{field}_path'], 'sha256': record[f'{field}_sha256']})
        checked_path(refs[-1], root)
    archive = read_json(root / record['manifest_path'])
    require(archive['status'] == 'complete' and archive['cycle'] == cycle_id and
            archive['init_time'] == record['init_time_utc'], '单轮 manifest 身份或状态不符')
    with xr.open_dataset(root / record['cube_path'], engine='h5netcdf') as opened:
        ds = adapt_cube(opened.load(), record, c)
    baselines = []
    for reference in c['baseline_references']:
        path = checked_path(reference, root)
        refs.append(reference)
        with xr.open_dataset(path, engine='h5netcdf') as opened:
            baselines.append((opened.load(), reference))
    out, coverage = attach_monthly_thresholds(ds, baselines)
    for ref in refs:
        checked_path(ref, root)
    require(sha256(contract_file) == initial_hash, '读取期间契约变化')
    metadata = {'adapter_version': ADAPTER_VERSION, 'schema_version': c['output_schema_version'],
                'rule_version': c['forecast_rule_version'], 'cycle_id': cycle_id,
                'contract_ref': {'path': contract_path, 'sha256': initial_hash},
                'input_package_ref': c['input_package'], 'input_record': record,
                'baseline_refs': c['baseline_references'], 'source_refs': refs,
                'coverage_by_time': coverage, 'event_identification_performed': False}
    return out, metadata
