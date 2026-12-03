"""P4-02 只增边界诊断：核对真实输入，复用冻结规则，不替换原事件目录。

缺时次、域外风浪或对应多年 P95 都显式阻断；不估计案例分位数、内插基准或补零。
本模块不调用 CDS。空间请求只是待获取清单，不能作为空间影响已核查的证据。
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .stage3_handoff_reader import canonical_id, digest, read_json, safe_path

ROOT = Path(__file__).resolve().parents[2]
CATALOG = 'outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json'
DEFAULT_OUTPUT = 'outputs/member_B_p4_02_work/time_extensions'
DOMAIN = [34.0, 118.0, 20.0, 132.0]  # CDS 顺序：北、西、南、东。
SPATIAL_REPRESENTATIVES = ('MUIFA202212', 'BEBINCA202413')
VARIABLES = {'wind': ['10m_u_component_of_wind', '10m_v_component_of_wind'],
             'wave': ['significant_height_of_combined_wind_waves_and_swell']}


def utc(value):
    stamp = pd.Timestamp(value)
    return (stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')).isoformat().replace('+00:00', 'Z')


def write_new_json(path, value):
    """新输出幂等；已有不同内容不覆盖，要求另起版本。"""
    path = Path(path)
    if path.exists():
        if read_json(path) != value:
            raise ValueError('immutable diagnostic output differs: ' + str(path))
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def file_ref(path, root):
    path = Path(path).resolve()
    return {'path': path.relative_to(Path(root).resolve()).as_posix(), 'sha256': digest(path)}


def archive_implementation(output, *, root=ROOT):
    target = Path(output) / 'implementation' / Path(__file__).name
    content = Path(__file__).read_bytes()
    if target.exists():
        if target.read_bytes() != content:
            raise ValueError('immutable implementation archive differs')
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return file_ref(target, root)


def inspect_netcdf(path, root=ROOT):
    """只读坐标及元数据；时次保存完整集合，不把 min/max 区间误当连续覆盖。"""
    result = file_ref(path, root)
    with xr.open_dataset(path, engine='h5netcdf') as ds:
        result.update(variables=sorted(ds.data_vars), sizes=dict(ds.sizes),
                      latitude=[float(v) for v in ds.latitude.values],
                      longitude=[float(v) for v in ds.longitude.values])
        result['times_utc'] = [utc(v) for v in ds.valid_time.values] if 'valid_time' in ds.coords else []
        result['months'] = [int(v) for v in ds.month.values] if 'month' in ds.coords else []
        result['baseline_id'] = str(ds.attrs.get('baseline_id', ''))
        result['reference_start'] = str(ds.attrs.get('reference_start', ''))
        result['reference_end'] = str(ds.attrs.get('reference_end', ''))
    result['area_north_west_south_east'] = [max(result['latitude']), min(result['longitude']),
                                           min(result['latitude']), max(result['longitude'])]
    result['kind'] = ('wind' if {'u10', 'v10'}.issubset(result['variables']) else
                      'wave' if 'swh' in result['variables'] else 'baseline' if result['months'] else 'cube')
    return result


def domain_contains(outer, inner):
    return outer[0] >= inner[0] and outer[1] <= inner[1] and outer[2] <= inner[2] and outer[3] >= inner[3]


def grid_contains(record, area):
    """包围盒相同仍可能有格点缺口；必须能精确选出目标 0.5° 坐标。"""
    if not domain_contains(record['area_north_west_south_east'], area):
        return False
    latitudes = set(np.round(record['latitude'], 8))
    longitudes = set(np.round(record['longitude'], 8))
    expected_lat = set(np.round(np.arange(area[2], area[0] + .25, .5), 8))
    expected_lon = set(np.round(np.arange(area[1], area[3] + .25, .5), 8))
    return expected_lat.issubset(latitudes) and expected_lon.issubset(longitudes)


def assess_temporal_coverage(required_times, raw_records, baseline_records, area=DOMAIN):
    """精确时次集合和多年月基准分别检查，任何缺口均不能用数值替代。"""
    required = {utc(value) for value in required_times}
    required_months = sorted({pd.Timestamp(value).month for value in required})
    selected, missing = [], {}
    for kind in ('wind', 'wave'):
        candidates = [record for record in raw_records if record['kind'] == kind and
                   grid_contains(record, area) and
                   required.intersection(record['times_utc'])]
        sources, present = [], set()
        # 同月原域和新缓冲文件可能重复覆盖；优先原域，每时次只使用一个可追溯来源。
        for record in sorted(candidates, key=lambda item: (len(item['latitude'])*len(item['longitude']), item['path'])):
            contribution = required.intersection(record['times_utc']) - present
            if contribution:
                sources.append({**record, 'selected_times_utc': sorted(contribution)})
                present.update(contribution)
        selected.extend(sources)
        missing[kind] = sorted(required - present)
    candidates = [record for record in baseline_records if grid_contains(record, area)]
    covered_months = {month for record in candidates for month in record['months']}
    missing_months = sorted(set(required_months) - covered_months)
    # 全跨度的组合基准优先；否则记录可验证的逐月基准，执行时在新输出组合。
    single = [record for record in candidates if set(required_months).issubset(record['months'])]
    if single:
        baseline_sources = [sorted(single, key=lambda item: (len(item['months']), item['path']))[0]]
    else:
        baseline_sources = []
        for month in required_months:
            matching = [record for record in candidates if month in record['months']]
            if matching:
                baseline_sources.append(sorted(matching, key=lambda item: (len(item['months']), item['path']))[0])
    ready = not any(missing.values()) and not missing_months
    return {'status': 'ready_local_sources' if ready else 'blocked_missing_inputs',
            'missing_times_utc': missing, 'missing_baseline_months': missing_months,
            'raw_sources': list({record['path']: record for record in selected}.values()),
            'baseline_sources': list({record['path']: record for record in baseline_sources}.values()),
            'required_months': required_months, 'substitution_allowed': False}


def cds_requests(times, area, *, purpose):
    """给出不提交的月度请求；保留目标时次集合以核对 CDS 笛卡尔积。"""
    grouped = {}
    for value in times:
        stamp = pd.Timestamp(value)
        grouped.setdefault((stamp.year, stamp.month), set()).add(utc(stamp))
    result = []
    for (year, month), requested in sorted(grouped.items()):
        stamps = [pd.Timestamp(value) for value in sorted(requested)]
        common = {'product_type': ['reanalysis'], 'year': [str(year)], 'month': [f'{month:02d}'],
                  'day': [f'{value:02d}' for value in sorted({stamp.day for stamp in stamps})],
                  'time': [f'{value:02d}:00' for value in sorted({stamp.hour for stamp in stamps})],
                  'area': [float(value) for value in area], 'data_format': 'netcdf', 'download_format': 'unarchived'}
        for kind, variables in VARIABLES.items():
            result.append({'dataset': 'reanalysis-era5-single-levels', 'purpose': purpose, 'kind': kind,
                           'status': 'prepared_not_submitted', 'request': {**common, 'variable': variables},
                           'required_times_utc': sorted(requested), 'native_grid_degrees': 0.25 if kind == 'wind' else 0.5,
                           'standardization': 'exact_coordinate_selection_to_0.5_degree_wave_grid_no_interpolation'})
    return result


def spatial_input_requirements(catalog, raw_records, baseline_records, *, buffer_degrees=2):
    if not np.isfinite(buffer_degrees) or buffer_degrees <= 0 or buffer_degrees % .5:
        raise ValueError('buffer_degrees must be a positive multiple of 0.5')
    area = [DOMAIN[0] + buffer_degrees, DOMAIN[1] - buffer_degrees,
            DOMAIN[2] - buffer_degrees, DOMAIN[3] + buffer_degrees]
    affected = [event for event in catalog['events'] if event['spatial_boundary_touched']]
    cases = {case['case_id']: case for case in catalog['cases']}
    requests = []
    for year in (2022, 2024):
        times = pd.date_range(f'{year}-09-01', periods=30*8, freq='3h')
        requests.extend(cds_requests(times, area, purpose=f'spatial_representative_case_{year}_09'))
    for year in range(2001, 2021):
        times = pd.date_range(f'{year}-09-01', periods=30*8, freq='3h')
        requests.extend(cds_requests(times, area, purpose='spatial_reference_2001_2020_calendar_september_P95'))
    raw_buffer = [record for record in raw_records if domain_contains(record['area_north_west_south_east'], area)]
    baseline_buffer = [record for record in baseline_records if 9 in record['months'] and
                       domain_contains(record['area_north_west_south_east'], area)]
    return {'status': 'blocked_missing_buffer_sources_and_P95' if not raw_buffer or not baseline_buffer else 'inputs_require_full_qc',
            'original_area_north_west_south_east': DOMAIN, 'required_area_north_west_south_east': area,
            'buffer_degrees': buffer_degrees, 'spatial_boundary_event_count': len(affected),
            'affected_event_ids': [event['catalog_id'] for event in affected],
            'first_batch_representatives': [{'case_id': case_id, 'role': cases[case_id]['role']} for case_id in SPATIAL_REPRESENTATIVES],
            'representative_scope': 'two_development_cases_only; cannot validate all boundary events',
            'available_buffer_raw': raw_buffer, 'available_buffer_baselines': baseline_buffer,
            'missing': ['buffer_case_wind_and_wave', 'buffer_2001_2020_September_wind_and_wave_then_frozen_P95'],
            'requests': requests, 'request_count': len(requests),
            'standard_grid_shape': [37, 37] if buffer_degrees == 2 else None,
            'reference_workload': {'years': 20, 'month': 9, 'three_hour_samples_per_year': 240,
                'wind_native_shape': [73, 73] if buffer_degrees == 2 else None,
                'estimated_uncompressed_float32_bytes_case_and_baseline': 22*240*(2*73*73+37*37)*4 if buffer_degrees == 2 else None,
                'estimate_scope': 'variable arrays only; NetCDF compression, metadata and service response sizes vary'},
            'P95_policy': '2001-2020 calendar-month marginal P95, original linear quantile and validity rules; no case quantile, interpolation or zero-fill',
            'spatial_impact_verified': False}


def verified_boundary_sources(root=ROOT):
    """只接入下载器已经核验的成品，.part、待核验文件和改动后的文件均排除。"""
    from src.member_a.download_p4_02_boundary import verify_file, request_hash
    root = Path(root).resolve()
    records, diagnostics = [], []
    derived_parent_cache = {}
    assigned_targets = set()
    batch_plan_path = root / 'data/raw/era5/p4_02_spatial_batch/plan.json'
    if batch_plan_path.exists():
        batch_plan = read_json(batch_plan_path)
        if batch_plan.get('run_id') != canonical_id(batch_plan.get('identity')):
            raise ValueError('batch plan identity mismatch')
        assigned_targets = {row['target'] for group in batch_plan['identity']['groups']
                            for row in group['logical_sources']}
    for path in sorted((root / 'data/raw/era5/p4_02_boundary').rglob('*.nc')):
        try:
            status_path, request_path = path.parent / 'download_status.json', path.parent / 'request.json'
            status, request = read_json(status_path), read_json(request_path)
            if (status.get('status') != 'verified' or status.get('sha256') != digest(path)
                    or request.get('target') != path.relative_to(root).as_posix()
                    or request.get('request_sha256') != request_hash(request['request'])):
                raise ValueError('download status, request identity or source hash mismatch')
            verification = verify_file(path, request)
            if verification['sha256'] != status['sha256']:
                raise ValueError('source changed during verification')
            derived = {}
            if (status.get('source_origin') == 'derived_exact_time_subset' or
                    path.relative_to(root).as_posix() in assigned_targets or status.get('batch_assignment_ref')):
                from src.member_a.download_p4_02_spatial_batch import verify_derived_source
                derived = verify_derived_source(root, path, request, status, cache=derived_parent_cache)
            record = inspect_netcdf(path, root)
            record.update(verified_boundary_source=True, request_ref=file_ref(request_path, root),
                          request_sha256=request['request_sha256'], verification_status='passed',
                          verification_metadata_path=status_path.relative_to(root).as_posix(),
                          verification_evidence={'download_status': 'verified', 'verified_sha256': status['sha256'],
                              'actual_times': verification['actual_times'], 'native_grid_degrees': verification['native_grid_degrees'],
                              'basis': 'snapshot_of_verified_facts; mutable_download_status_may_later_refresh_timestamps'})
            record.update(derived)
            records.append(record)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            diagnostics.append({'status': 'unknown', 'path': path.relative_to(root).as_posix(),
                                'reason': 'boundary_download_not_verified', 'detail': str(exc)})
    if derived_parent_cache:
        from src.member_a.download_p4_02_spatial_batch import verify_cached_parents
        try:
            verify_cached_parents(root, derived_parent_cache)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            records = [row for row in records if row.get('source_origin') != 'derived_exact_time_subset']
            diagnostics.append({'status': 'unknown', 'path': batch_plan_path.relative_to(root).as_posix(),
                                'reason': 'batch_parent_changed_during_verification', 'detail': str(exc)})
    return records, diagnostics


def inspect_boundary_inputs(root=ROOT, catalog_path=CATALOG, *, padding_hours=48, buffer_degrees=2,
                            include_verified_boundary=False, revision_policy=False):
    root = Path(root).resolve()
    if padding_hours <= 0 or padding_hours % 3:
        raise ValueError('padding_hours must be a positive multiple of three')
    catalog_file = safe_path(root, catalog_path)
    catalog = read_json(catalog_file)
    raw_paths = sorted({path for folder in ('cases', 'case_months', 'bavi_2026')
                        for path in (root / 'data/raw/era5' / folder).rglob('*.nc')})
    raw_records = [inspect_netcdf(path, root) for path in raw_paths]
    boundary_diagnostics = []
    if include_verified_boundary:
        additional, boundary_diagnostics = verified_boundary_sources(root)
        raw_records.extend(additional)
    baseline_records = [inspect_netcdf(path, root) for path in sorted(
        (root / 'data/processed/era5/climatology_2001_2020/baselines').glob('*/thresholds.nc'))]
    affected = [event for event in catalog['events'] if event['left_time_censored'] or event['right_time_censored']]
    cases = {case['case_id']: case for case in catalog['cases']}
    requirements = []
    for case_id in sorted({event['canonical_case_id'] for event in affected}):
        case = cases[case_id]
        events = [event for event in affected if event['canonical_case_id'] == case_id]
        old_start = pd.Timestamp(case['coverage']['analysis_start_utc'])
        old_end = pd.Timestamp(case['coverage']['analysis_end_utc'])
        needs_left = any(event['left_time_censored'] for event in events)
        needs_right = any(event['right_time_censored'] for event in events)
        start = old_start - pd.Timedelta(hours=padding_hours) if needs_left else old_start
        end = old_end + pd.Timedelta(hours=padding_hours) if needs_right else old_end
        coverage = assess_temporal_coverage(pd.date_range(start, end, freq='3h'), raw_records, baseline_records)
        # 就绪案例固定扩展两侧 48h；缺资料案例只请求截断方向必须补的时次。
        if coverage['status'] == 'ready_local_sources' and not revision_policy:
            start, end = old_start - pd.Timedelta(hours=padding_hours), old_end + pd.Timedelta(hours=padding_hours)
            coverage = assess_temporal_coverage(pd.date_range(start, end, freq='3h'), raw_records, baseline_records)
        missing = sorted(set(coverage['missing_times_utc']['wind']) | set(coverage['missing_times_utc']['wave']))
        requirements.append({'case_id': case_id, 'role': case['role'], 'source_run_directory': case['run_directory'],
            'source_run_manifest_sha256': case['run_manifest_sha256'], 'events': deepcopy(events),
            'old_start_utc': utc(old_start), 'old_end_utc': utc(old_end),
            'requested_start_utc': utc(start), 'requested_end_utc': utc(end), 'padding_hours': padding_hours,
            'window_policy': ('revision_directional_flag_based_fixed_48h; untriggered_side_keeps_original_window'
                             if revision_policy else 'both_sides_fixed_padding_when_locally_ready; blocked_cases_request_censored_side_minimum'),
            'availability': coverage, 'missing_raw_requests': cds_requests(missing, DOMAIN, purpose=f'temporal_boundary_{case_id}')})
    return {'schema_version': 'p4-02-boundary-input-inventory-v1', 'catalog_ref': file_ref(catalog_file, root),
            'source_code_ref': file_ref(Path(__file__), ROOT), 'raw_inventory': raw_records, 'baseline_inventory': baseline_records,
            'temporal_boundary_event_count': len(affected), 'temporal_case_count': len(requirements),
            'time_extensions': requirements,
            'boundary_download_diagnostics': boundary_diagnostics,
            'revision_policy': bool(revision_policy),
            'spatial': spatial_input_requirements(catalog, raw_records, baseline_records, buffer_degrees=buffer_degrees),
            'old_catalog_modified': False, 'downloads_submitted': False, 'threshold_substitution_allowed': False}


def build_extended_cube(requirement, *, root=ROOT, area=None):
    """原始风分量精确选到浪网格；缺时次直接报错，不填造有效帧。"""
    from .run_member_b import validate_cube
    root = Path(root)
    cfg = read_json(safe_path(root, requirement['source_run_directory']) / 'config.json')
    with xr.open_dataset(safe_path(root, cfg['input']), engine='h5netcdf') as opened:
        old = opened.load()
    target_times = pd.date_range(requirement['requested_start_utc'], requirement['requested_end_utc'], freq='3h').tz_localize(None)
    latitudes = old.latitude if area is None else np.arange(area[0], area[2] - .25, -.5)
    longitudes = old.longitude if area is None else np.arange(area[1], area[3] + .25, .5)
    arrays = {}
    for kind, names in (('wind', ['u10', 'v10']), ('wave', ['swh'])):
        pieces = []
        for ref in requirement['availability']['raw_sources']:
            if ref['kind'] != kind:
                continue
            path = safe_path(root, ref['path'])
            if digest(path) != ref['sha256']:
                raise ValueError('raw input changed: ' + ref['path'])
            with xr.open_dataset(path, engine='h5netcdf') as opened:
                source_times = (pd.DatetimeIndex(pd.to_datetime(ref['selected_times_utc'], utc=True)).tz_localize(None)
                                if 'selected_times_utc' in ref else target_times)
                available = pd.DatetimeIndex(opened.valid_time.values).intersection(source_times).intersection(target_times)
                pieces.append(opened[names].sel(valid_time=available, latitude=latitudes, longitude=longitudes).load())
        if not pieces:
            raise ValueError('no source segments: ' + kind)
        combined = xr.concat(pieces, dim='valid_time').sortby('valid_time')
        if not pd.DatetimeIndex(combined.valid_time.values).equals(target_times):
            raise ValueError('missing or duplicate exact source times: ' + kind)
        arrays.update({name: combined[name].values for name in names})
    u, v, hs = arrays['u10'], arrays['v10'], arrays['swh']
    wind_valid, wave_valid = np.isfinite(u) & np.isfinite(v), np.isfinite(hs)
    dims = ('valid_time', 'latitude', 'longitude')
    cube = xr.Dataset({'u10': (dims, u, {'units': 'm/s'}), 'v10': (dims, v, {'units': 'm/s'}),
        'u10_speed': (dims, np.where(wind_valid, np.hypot(u, v), np.nan), {'units': 'm/s'}),
        'hs': (dims, hs, {'units': 'm'}), 'wind_valid': (dims, wind_valid.astype('uint8')),
        'wave_valid': (dims, wave_valid.astype('uint8')), 'joint_valid': (dims, (wind_valid & wave_valid).astype('uint8'))},
        coords={'valid_time': target_times, 'latitude': latitudes, 'longitude': longitudes},
        attrs={'time_zone': 'UTC', 'sample_interval_hours': 3, 'purpose': 'frozen_rule_temporal_boundary_diagnostic',
               'spatial_method': 'exact_coordinate_selection_no_interpolation'})
    validate_cube(cube)
    overlap = cube.sel(valid_time=old.valid_time, latitude=old.latitude, longitude=old.longitude)
    for name in ('u10', 'v10', 'u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid'):
        np.testing.assert_allclose(overlap[name].values, old[name].values, rtol=0, atol=0, equal_nan=True,
                                   err_msg='original overlap values changed: ' + name)
    return cube, cfg


def compare_event_masks(original, extended, original_event_id):
    """以原事件实际时空格点映射新家族，允许一个旧事件对应多支或多个旧事件合并。"""
    if not np.array_equal(original.latitude, extended.latitude) or not np.array_equal(original.longitude, extended.longitude):
        raise ValueError('event footprint grids differ')
    mapping = json.loads(original.attrs['event_number_mapping'])
    number = next((int(number) for number, event_id in mapping.items() if event_id == original_event_id), None)
    if number is None:
        raise ValueError('original event absent from source mask')
    old = original.event_number.values == number
    new = extended.sel(valid_time=original.valid_time).event_number.values
    matched = sorted(int(value) for value in np.unique(new[old]) if value > 0)
    new_mapping = json.loads(extended.attrs['event_number_mapping'])
    count = int(old.sum())
    return {'matched_extended_event_ids': [new_mapping[str(value)] for value in matched],
            'original_footprint_cell_times': count, 'retained_original_cell_times': int((new[old] > 0).sum()),
            'original_footprint_retention_fraction': float((new[old] > 0).sum() / count) if count else None,
            'matching_method': 'shared_original_cell_times_not_mutable_event_sequence_number'}


def combine_monthly_baselines(refs, months, target, *, root=ROOT):
    """只按月份精确拼接已验证原 P95；不重新估计、不插值、不写原基准目录。"""
    root, target = Path(root), Path(target)
    datasets, pieces = [], []
    for ref in refs:
        path = safe_path(root, ref['path'])
        if digest(path) != ref['sha256']:
            raise ValueError('monthly baseline source changed')
        with xr.open_dataset(path, engine='h5netcdf') as opened:
            datasets.append(opened.load())
    for axis in ('latitude', 'longitude'):
        if any(not np.array_equal(ds[axis], datasets[0][axis]) for ds in datasets[1:]):
            raise ValueError('monthly baseline grids differ; interpolation forbidden')
    for month in sorted(set(months)):
        matching = [ds for ds in datasets if month in ds.month.values]
        if not matching:
            raise ValueError('missing source baseline month: ' + str(month))
        piece = matching[0].sel(month=[month])
        for duplicate in matching[1:]:
            for name in piece.data_vars:
                np.testing.assert_equal(piece[name].values, duplicate[name].sel(month=[month]).values)
        pieces.append(piece)
    combined = xr.concat(pieces, dim='month', combine_attrs='override')
    combined.attrs.update(baseline_id='p4-02-original-month-concat-' + canonical_id(refs)[:16],
                          covered_months=','.join(f'{month:02d}' for month in sorted(set(months))),
                          source_month_refs_json=json.dumps(refs, sort_keys=True))
    if target.exists():
        with xr.open_dataset(target, engine='h5netcdf') as opened:
            xr.testing.assert_equal(combined, opened.load())
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        combined.to_netcdf(target, engine='h5netcdf')
    return target


def execute_time_extensions(inventory, output_root=DEFAULT_OUTPUT, *, root=ROOT):
    """只运行已就绪案例的新诊断版本，阈值与检测规则沿用原冻结实现。"""
    from .run_member_b import execute, verify_run
    from src.member_a.track_evidence_v2 import load_historical_tracks
    root = Path(root).resolve()
    output = safe_path(root, output_root) if isinstance(output_root, str) else Path(output_root).resolve()
    if not output.is_relative_to(root / 'outputs'):
        raise ValueError('boundary diagnostics must write only to a new outputs subtree')
    results = []
    temporal_impacts = []
    registry = None
    for requirement in inventory['time_extensions']:
        if requirement['availability']['status'] != 'ready_local_sources':
            results.append({'case_id': requirement['case_id'], 'status': 'blocked_missing_inputs',
                            'event_ids': [event['catalog_id'] for event in requirement['events']],
                            'missing_times_utc': requirement['availability']['missing_times_utc'],
                            'missing_baseline_months': requirement['availability']['missing_baseline_months'],
                            'requests': requirement['missing_raw_requests'], 'boundary_influence_verified': False})
            for event in requirement['events']:
                temporal_impacts.append({'event_id': event['catalog_id'], 'case_id': requirement['case_id'],
                    'status': 'blocked_missing_inputs', 'old_source_event_ref': {
                        'run_directory': requirement['source_run_directory'],
                        'manifest_sha256': requirement['source_run_manifest_sha256'],
                        'event_id': event['canonical_source_event_id']}, 'new_source_event_refs': [],
                    'shared_mask_containment': None, 'metric_deltas': [], 'original_window_checks': None,
                    'remaining_flags': [key for key in ('left_time_censored', 'right_time_censored', 'spatial_boundary_touched') if event[key]],
                    'boundary_influence_verified': False, 'missing_times_utc': requirement['availability']['missing_times_utc']})
            continue
        old_run = safe_path(root, requirement['source_run_directory'])
        if digest(old_run / 'manifest.json') != requirement['source_run_manifest_sha256']:
            raise ValueError('old run manifest changed')
        verify_run(old_run)
        identity = {'requirement': requirement, 'builder_sha256': digest(Path(__file__))}
        folder = output / requirement['case_id'] / canonical_id(identity)[:16]
        folder.mkdir(parents=True, exist_ok=True)
        cube, config = build_extended_cube(requirement, root=root)
        cube_path = folder / 'case_cube.nc'
        if cube_path.exists():
            with xr.open_dataset(cube_path, engine='h5netcdf') as opened:
                xr.testing.assert_equal(cube, opened.load())
        else:
            cube.to_netcdf(cube_path, engine='h5netcdf')
        if registry is None:
            registry = load_historical_tracks(root=root)
        matching = [track for track in registry['tracks'] if track['storm_id'] == str(config['storm_id'])]
        if len(matching) != 1:
            raise ValueError('expected one original-agency source track for frozen numeric rerun')
        raw_points = matching[0]['points']
        frame = pd.DataFrame([{key: point[key] for key in ('valid_time_utc', 'latitude', 'longitude')} for point in raw_points])
        frame.index = pd.to_datetime(frame.valid_time_utc, utc=True).dt.tz_localize(None)
        aligned = frame.drop(columns='valid_time_utc').reindex(pd.DatetimeIndex(cube.valid_time.values))
        aligned.insert(0, 'valid_time_utc', [utc(value) for value in cube.valid_time.values])
        aligned['storm_id'] = str(config['storm_id'])
        track_path = folder / 'track_exact_source_times.csv'
        track_bytes = aligned.to_csv(index=False).encode('utf-8-sig')
        if track_path.exists() and track_path.read_bytes() != track_bytes:
            raise ValueError('immutable diagnostic track differs')
        track_path.write_bytes(track_bytes)
        config.pop('_run', None)
        config.update(input=cube_path.relative_to(root).as_posix(), track_input=track_path.relative_to(root).as_posix())
        config_path = folder / 'config.json'
        write_new_json(config_path, config)
        baseline_refs = requirement['availability']['baseline_sources']
        if len(baseline_refs) == 1:
            baseline = safe_path(root, baseline_refs[0]['path'])
            if digest(baseline) != baseline_refs[0]['sha256']:
                raise ValueError('baseline changed')
        else:
            baseline = combine_monthly_baselines(baseline_refs, requirement['availability']['required_months'],
                                                folder / 'original_monthly_thresholds.nc', root=root)
        new_run = execute(config_path, folder / 'runs', baseline_path=baseline, mode='climatology_p95')
        verify_run(new_run)
        with xr.open_dataset(old_run / 'thresholds.nc', engine='h5netcdf') as old_thresholds, \
                xr.open_dataset(new_run / 'thresholds.nc', engine='h5netcdf') as new_thresholds, \
                xr.open_dataset(safe_path(root, config['input']), engine='h5netcdf') as new_cube, \
                xr.open_dataset(safe_path(root, read_json(old_run / 'config.json')['input']), engine='h5netcdf') as old_cube:
            aligned_thresholds = new_thresholds.sel(valid_time=old_cube.valid_time)
            for key in ('wind_threshold_ms', 'hs_threshold_m'):
                np.testing.assert_allclose(old_thresholds[key], aligned_thresholds[key], rtol=0, atol=0, equal_nan=True)
            original_core = ((old_cube.joint_valid == 1) & (old_cube.u10_speed >= old_thresholds.wind_threshold_ms) &
                             (old_cube.hs >= old_thresholds.hs_threshold_m)).values
            new_common = new_cube.sel(valid_time=old_cube.valid_time)
            extended_core = ((new_common.joint_valid == 1) & (new_common.u10_speed >= aligned_thresholds.wind_threshold_ms) &
                             (new_common.hs >= aligned_thresholds.hs_threshold_m)).values
            np.testing.assert_array_equal(original_core, extended_core)
        overlap_checks = {'physical_values_identical': True, 'threshold_values_identical': True,
                          'core_mask_identical': True, 'comparison': 'exact_original_valid_times_and_grid_no_tolerance'}
        old_events = {event['event_id']: event for event in read_json(old_run / 'region/events.json')}
        new_events = {event['event_id']: event for event in read_json(new_run / 'region/events.json')}
        impacts = []
        with xr.open_dataset(old_run / 'region/event_masks.nc', engine='h5netcdf') as before, \
                xr.open_dataset(new_run / 'region/event_masks.nc', engine='h5netcdf') as after:
            for event in requirement['events']:
                old_id = event['canonical_source_event_id']
                match = compare_event_masks(before, after, old_id)
                matched = [new_events[event_id] for event_id in match['matched_extended_event_ids']]
                if match['original_footprint_retention_fraction'] != 1:
                    raise ValueError('original event footprint not fully retained in the extended graph')
                metrics = ('start_utc', 'end_utc', 'sampled_span_hours', 'wind_peak', 'wave_peak',
                           'maximum_instant_area_km2', 'union_area_km2', 'left_time_censored', 'right_time_censored')
                deltas = [{key: float(row[key]) - float(old_events[old_id][key]) for key in
                           ('sampled_span_hours', 'wind_peak', 'wave_peak', 'maximum_instant_area_km2', 'union_area_km2')}
                          for row in matched]
                for delta, row in zip(deltas, matched):
                    delta.update(start_change_hours=(pd.Timestamp(row['start_utc'])-pd.Timestamp(old_events[old_id]['start_utc'])).total_seconds()/3600,
                                 end_change_hours=(pd.Timestamp(row['end_utc'])-pd.Timestamp(old_events[old_id]['end_utc'])).total_seconds()/3600)
                impact = {'event_id': event['catalog_id'], 'case_id': requirement['case_id'], 'source_event_id': old_id, **match,
                    'before': {key: old_events[old_id][key] for key in metrics},
                    'after': [{key: row[key] for key in metrics} for row in matched],
                    'old_source_event_ref': {'run_directory': requirement['source_run_directory'],
                        'manifest_sha256': requirement['source_run_manifest_sha256'], 'event_id': old_id},
                    'new_source_event_refs': [{'run_directory': new_run.relative_to(root).as_posix(),
                        'manifest_sha256': digest(new_run / 'manifest.json'), 'event_id': row['event_id']} for row in matched],
                    'shared_mask_containment': {key: value for key, value in match.items() if key != 'matched_extended_event_ids'},
                    'metric_deltas': deltas, 'original_window_checks': overlap_checks,
                    'remaining_flags': sorted({key for row in matched for key in
                        ('left_time_censored', 'right_time_censored', 'spatial_boundary_touched') if row[key]}),
                    'still_time_censored': any(row['left_time_censored'] or row['right_time_censored'] for row in matched),
                    'boundary_influence_verified': True, 'scope': 'fixed_48h_temporal_extension_only_not_full_lifetime_or_spatial_validation'}
                impacts.append(impact)
                temporal_impacts.append(impact)
        refs = [file_ref(old_run / 'manifest.json', root), file_ref(new_run / 'manifest.json', root),
                file_ref(cube_path, root), file_ref(track_path, root), file_ref(config_path, root), file_ref(baseline, root), *baseline_refs]
        result = {'case_id': requirement['case_id'], 'role': requirement['role'], 'status': 'completed_fixed_rule_diagnostic',
                  'requested_start_utc': requirement['requested_start_utc'], 'requested_end_utc': requirement['requested_end_utc'],
                  'run_directory': new_run.relative_to(root).as_posix(), 'event_impacts': impacts,
                  'source_refs': refs, 'original_overlap_values_identical': True, 'original_window_checks': overlap_checks,
                  'rules_and_P95_unchanged': True,
                  'holdout_use': 'fixed_rule_boundary_diagnostic_only_no_parameter_fitting'}
        write_new_json(folder / 'comparison.json', result)
        results.append(result)
        if digest(old_run / 'manifest.json') != requirement['source_run_manifest_sha256']:
            raise ValueError('old run changed during extension')
    summary = {'schema_version': 'p4-02-time-boundary-diagnostics-v1', 'case_results': results,
               'input_inventory': inventory, 'temporal_event_impacts': temporal_impacts,
               'old_catalog_ref': inventory['catalog_ref'], 'old_catalog_modified': False,
               'spatial_impact_verified': False, 'downloads_submitted': False,
               'completed_case_count': sum(row['status'] == 'completed_fixed_rule_diagnostic' for row in results),
               'blocked_case_count': sum(row['status'] == 'blocked_missing_inputs' for row in results)}
    write_new_json(output / 'summary.json', summary)
    return summary


def execute_boundary_revision(*, root=ROOT, output_root=DEFAULT_OUTPUT + '/revisions', case_ids=('BAVI202609', 'DOKSURI202305')):
    """新资料齐备后另起修订；原 inventory、两案 summary 与已完成运行不改动。"""
    root = Path(root).resolve()
    inventory = inspect_boundary_inputs(root=root, include_verified_boundary=True, revision_policy=True)
    inventory['original_catalog_temporal_case_count'] = inventory.get(
        'temporal_case_count', len(inventory['time_extensions']))
    inventory['original_catalog_temporal_boundary_event_count'] = inventory.get(
        'temporal_boundary_event_count', sum(len(row.get('events', [])) for row in inventory['time_extensions']))
    inventory['time_extensions'] = [row for row in inventory['time_extensions'] if row['case_id'] in case_ids]
    inventory['temporal_case_count'] = len(inventory['time_extensions'])
    inventory['temporal_boundary_event_count'] = sum(len(row.get('events', [])) for row in inventory['time_extensions'])
    inventory['temporal_count_scope'] = 'selected_revision_requirements; original_catalog_counts_retained_separately'
    ready = [row['case_id'] for row in inventory['time_extensions'] if row['availability']['status'] == 'ready_local_sources']
    if not ready:
        return {'status': 'waiting_for_verified_inputs', 'ready_cases': [], 'input_inventory': inventory,
                'revision_written': False}
    revision_id = canonical_id(inventory)[:20]
    destination = safe_path(root, output_root) / revision_id
    if not destination.is_relative_to(root / 'outputs'):
        raise ValueError('revision must remain inside outputs')
    inventory['implementation_archive_ref'] = archive_implementation(destination, root=root)
    result = execute_time_extensions(inventory, destination, root=root)
    return {'status': 'revision_complete', 'revision_id': revision_id, 'summary_path':
            (destination / 'summary.json').relative_to(root).as_posix(), 'ready_cases': ready,
            'revision_written': True, 'summary': result}


def monthly_sample_statistics(year_arrays, *, times_per_year=240):
    """沿用原九月基准 stats：20年各月全部有效样本，nanquantile(method='linear')。"""
    if len(year_arrays) != 20 or any(array.shape != year_arrays[0].shape for array in year_arrays):
        raise ValueError('twenty complete same-grid reference years are required')
    if year_arrays[0].shape[0] != times_per_year:
        raise ValueError('incomplete reference month')
    if any(np.isinf(array).any() for array in year_arrays):
        raise ValueError('infinite reference values must be rejected before quantiles')
    yearly = np.stack(year_arrays)
    pooled = yearly.reshape(20 * times_per_year, *yearly.shape[2:])
    count = np.isfinite(pooled).sum(axis=0).astype('int32')
    years = np.isfinite(yearly).any(axis=1).sum(axis=0).astype('uint8')
    flat = pooled.reshape(pooled.shape[0], -1)
    has_value = count.ravel() > 0
    q95, q99 = np.full(flat.shape[1], np.nan), np.full(flat.shape[1], np.nan)
    q95[has_value] = np.nanquantile(flat[:, has_value], .95, axis=0, method='linear')
    q99[has_value] = np.nanquantile(flat[:, has_value], .99, axis=0, method='linear')
    return q95.reshape(count.shape), q99.reshape(count.shape), count, years


def baseline_overlap_report(original, expanded):
    """旧域任一原基准字段不同即阻断；报告差异，不采用新值覆盖旧值。"""
    selected = expanded.sel(month=original.month, latitude=original.latitude, longitude=original.longitude)
    fields = {}
    for name in original.data_vars:
        if name not in selected:
            fields[name] = {'identical': False, 'reason': 'field_missing'}
            continue
        old, new = original[name].values, selected[name].values
        equal = (old == new) | (np.isnan(old) & np.isnan(new))
        finite = np.isfinite(old) & np.isfinite(new)
        fields[name] = {'identical': bool(equal.all()), 'mismatched_cells': int((~equal).sum()),
                        'maximum_absolute_difference': float(np.abs(old[finite]-new[finite]).max()) if finite.any() else None}
    return {'status': 'passed_exact_old_domain' if all(row['identical'] for row in fields.values()) else
            'blocked_old_domain_P95_changed', 'fields': fields, 'comparison': 'exact_equal_including_missingness_no_tolerance',
            'old_baseline_overwritten': False}


def spatial_source_availability(root=ROOT):
    """所有40参考+4案例文件均须完整且verified；不能用部分年份或原域P95凑数。"""
    root = Path(root).resolve()
    records, diagnostics = verified_boundary_sources(root)
    by_path = {record['path']: record for record in records}
    selected, missing = [], []
    for year in [*range(2001, 2021), 2022, 2024]:
        family = 'reference' if year <= 2020 else 'cases'
        for kind in ('wind', 'wave'):
            relative = f'data/raw/era5/p4_02_boundary/spatial_buffer/{family}/{year}/09/{kind}/era5_{year}09_{kind}.nc'
            record = by_path.get(relative)
            expected = [utc(value) for value in pd.date_range(f'{year}-09-01', periods=240, freq='3h')]
            if (record is None or record['kind'] != kind or record['times_utc'] != expected or
                    not grid_contains(record, [36, 116, 18, 134])):
                missing.append({'path': relative, 'year': year, 'kind': kind,
                                'reason': 'missing_or_unverified_complete_buffer_month'})
            else:
                selected.append(record)
    return {'status': 'ready_complete_reference_and_cases' if not missing else 'waiting_for_verified_inputs',
            'records': selected, 'missing': missing, 'diagnostics': diagnostics, 'required_file_count': 44,
            'available_file_count': len(selected), 'P95_substitution_allowed': False}


def build_spatial_reference(records, output, old_baseline, *, root=ROOT):
    """全20年9月新域参考样本重新计算原算法P95；旧域不一致时不发布thresholds。"""
    root, output = Path(root).resolve(), Path(output).resolve()
    by_year = {}
    for record in records:
        if not record.get('verified_boundary_source') or record.get('verification_status') != 'passed':
            return {'status': 'waiting_for_verified_inputs', 'reason': 'unverified_reference_source',
                    'thresholds_published': False}
        year = pd.Timestamp(record['times_utc'][0]).year
        if 2001 <= year <= 2020:
            by_year.setdefault(year, {})[record['kind']] = record
    if set(by_year) != set(range(2001, 2021)) or any(set(row) != {'wind', 'wave'} for row in by_year.values()):
        return {'status': 'waiting_for_verified_inputs', 'reason': 'all_20_reference_year_pairs_required',
                'thresholds_published': False}
    lat, lon = np.arange(36, 17.75, -.5), np.arange(116, 134.25, .5)
    winds, waves, samples = [], [], []
    for year in range(2001, 2021):
        pair = by_year[year]
        for record in pair.values():
            if digest(safe_path(root, record['path'])) != record['sha256']:
                raise ValueError('reference source hash changed')
        with xr.open_dataset(safe_path(root, pair['wind']['path']), engine='h5netcdf') as wind, \
                xr.open_dataset(safe_path(root, pair['wave']['path']), engine='h5netcdf') as wave:
            expected = pd.date_range(f'{year}-09-01', periods=240, freq='3h')
            for source in (wind, wave):
                if not pd.DatetimeIndex(source.valid_time.values).equals(expected):
                    raise ValueError('incomplete reference month')
            selected = wind[['u10', 'v10']].sel(latitude=lat, longitude=lon)
            height = wave.swh.sel(latitude=lat, longitude=lon).values
            u, v = selected.u10.values, selected.v10.values
            valid = np.isfinite(u) & np.isfinite(v)
            if np.any(np.isfinite(height) & (height < 0)):
                raise ValueError('negative reference wave height')
            speed = np.where(valid, np.hypot(u, v), np.nan)
            sample = xr.Dataset({'u10_speed': (('valid_time', 'latitude', 'longitude'), speed, {'units': 'm/s'}),
                'hs': (('valid_time', 'latitude', 'longitude'), height, {'units': 'm'})},
                coords={'valid_time': expected, 'latitude': lat, 'longitude': lon},
                attrs={'wind_raw_sha256': pair['wind']['sha256'], 'wave_raw_sha256': pair['wave']['sha256'],
                       'spatial_method': 'exact_coordinate_selection_then_hypot_no_interpolation'})
        target = output / 'samples' / f'samples_{year}09.nc'
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            with xr.open_dataset(target, engine='h5netcdf') as opened:
                xr.testing.assert_equal(sample, opened.load())
        else:
            sample.to_netcdf(target, engine='h5netcdf')
        samples.append(file_ref(target, root))
        winds.append(speed)
        waves.append(height)
    wp95, wp99, wc, wy = monthly_sample_statistics(winds)
    hp95, hp99, hc, hy = monthly_sample_statistics(waves)
    joint = [np.where(np.isfinite(wind) & np.isfinite(wave), 1., np.nan) for wind, wave in zip(winds, waves)]
    _, _, jc, jy = monthly_sample_statistics(joint)
    expected = 20 * 240
    dims = ('month', 'latitude', 'longitude')
    quality = lambda count: np.where(count == 0, 0, np.where(count == expected, 2, 1)).astype('uint8')
    with xr.open_dataset(old_baseline, engine='h5netcdf') as opened:
        original = opened.load()
    expanded = xr.Dataset({
        'wind_threshold_ms': (dims, wp95[None], {'units': 'm/s'}), 'hs_threshold_m': (dims, hp95[None], {'units': 'm'}),
        'wind_p99_ms': (dims, wp99[None], {'units': 'm/s'}), 'hs_p99_m': (dims, hp99[None], {'units': 'm'}),
        'wind_sample_count': (dims, wc[None]), 'hs_sample_count': (dims, hc[None]), 'joint_sample_count': (dims, jc[None]),
        'wind_missing_fraction': (dims, (1-wc/expected)[None]), 'hs_missing_fraction': (dims, (1-hc/expected)[None]),
        'joint_missing_fraction': (dims, (1-jc/expected)[None]), 'wind_valid_year_count': (dims, wy[None]),
        'hs_valid_year_count': (dims, hy[None]), 'joint_valid_year_count': (dims, jy[None]),
        'wind_quality_status': (dims, quality(wc)[None]), 'hs_quality_status': (dims, quality(hc)[None])},
        coords={'month': [9], 'latitude': lat, 'longitude': lon}, attrs=dict(original.attrs))
    expanded.attrs.update(baseline_id='p4-02-buffer2-calendar-month-m09-' + canonical_id(samples)[:16],
                          spatial_method='exact coordinate selection then hypot; no interpolation',
                          boundary_extension_degrees=2, quantile_method='linear')
    overlap = baseline_overlap_report(original, expanded)
    if overlap['status'] != 'passed_exact_old_domain':
        report = {'status': 'blocked_old_domain_P95_changed', 'old_domain_comparison': overlap,
                  'thresholds_published': False, 'sample_refs': samples}
        write_new_json(output / 'blocked_old_domain_comparison.json', report)
        return report
    threshold = output / 'thresholds.nc'
    if threshold.exists():
        with xr.open_dataset(threshold, engine='h5netcdf') as opened:
            xr.testing.assert_equal(expanded, opened.load())
    else:
        expanded.to_netcdf(threshold, engine='h5netcdf')
    report = {'status': 'published_verified_buffer_P95', 'thresholds_published': True,
              'threshold_ref': file_ref(threshold, root), 'sample_refs': samples,
              'old_baseline_ref': file_ref(old_baseline, root), 'old_domain_comparison': overlap,
              'reference_period': '2001-2020 calendar September', 'quantile': .95, 'method': 'linear'}
    write_new_json(output / 'manifest.json', report)
    return report


def execute_spatial_revision(*, root=ROOT, output_root='outputs/member_B_p4_02_work/spatial_revisions'):
    """仅两开发代表，固定原时间窗+2°域；资料未齐不执行，也不宣称31件全核。"""
    from .run_member_b import execute, verify_run
    root = Path(root).resolve()
    availability = spatial_source_availability(root)
    if availability['status'] != 'ready_complete_reference_and_cases':
        return {**availability, 'revision_written': False, 'spatial_impact_verified': False}
    catalog = read_json(safe_path(root, CATALOG))
    baseline_path = root / 'data/processed/era5/climatology_2001_2020/baselines/era5clim-2001_2020-3h-0p5-calendar_month-m09-v1-r01/thresholds.nc'
    identity = {'records': availability['records'], 'old_baseline_ref': file_ref(baseline_path, root),
                'catalog_ref': file_ref(safe_path(root, CATALOG), root), 'builder_sha256': digest(Path(__file__)),
                'policy': 'fixed_original_time_window_and_two_degree_buffer_two_development_cases_only'}
    revision = safe_path(root, output_root) / canonical_id(identity)[:20]
    if not revision.is_relative_to(root / 'outputs'):
        raise ValueError('revision must remain inside outputs')
    implementation = archive_implementation(revision, root=root)
    baseline = build_spatial_reference(availability['records'], revision / 'reference', baseline_path, root=root)
    if not baseline['thresholds_published']:
        return {**baseline, 'revision_written': True, 'spatial_impact_verified': False}
    cases = {case['case_id']: case for case in catalog['cases']}
    reports = []
    for case_id in SPATIAL_REPRESENTATIVES:
        case = cases[case_id]
        old_run = safe_path(root, case['run_directory'])
        if digest(old_run / 'manifest.json') != case['run_manifest_sha256']:
            raise ValueError('original case run changed')
        verify_run(old_run)
        times = pd.date_range(case['coverage']['analysis_start_utc'], case['coverage']['analysis_end_utc'], freq='3h')
        coverage = assess_temporal_coverage(times, availability['records'], [], area=[36, 116, 18, 134])
        if any(coverage['missing_times_utc'].values()):
            raise ValueError('spatial case raw times missing')
        requirement = {'source_run_directory': case['run_directory'], 'availability': coverage,
                       'requested_start_utc': utc(times[0]), 'requested_end_utc': utc(times[-1])}
        folder = revision / case_id
        folder.mkdir(parents=True, exist_ok=True)
        try:
            cube, config = build_extended_cube(requirement, root=root, area=[36, 116, 18, 134])
        except AssertionError as exc:
            report = {'status': 'blocked_old_domain_case_values_changed', 'case_id': case_id,
                      'detail': str(exc)[:1000], 'spatial_impact_verified': False,
                      'old_data_overwritten': False, 'implementation_archive_ref': implementation}
            write_new_json(folder / 'blocked_case_comparison.json', report)
            return report
        cube_path = folder / 'case_cube.nc'
        if cube_path.exists():
            with xr.open_dataset(cube_path, engine='h5netcdf') as opened:
                xr.testing.assert_equal(cube, opened.load())
        else:
            cube.to_netcdf(cube_path, engine='h5netcdf')
        config.pop('_run', None)
        config['input'] = cube_path.relative_to(root).as_posix()
        config_path = folder / 'config.json'
        write_new_json(config_path, config)
        new_run = execute(config_path, folder / 'runs', baseline_path=safe_path(root, baseline['threshold_ref']['path']), mode='climatology_p95')
        verify_run(new_run)
        old_events = {row['event_id']: row for row in read_json(old_run / 'region/events.json')}
        new_events = {row['event_id']: row for row in read_json(new_run / 'region/events.json')}
        impacts = []
        with xr.open_dataset(old_run / 'region/event_masks.nc', engine='h5netcdf') as old_mask, \
                xr.open_dataset(new_run / 'region/event_masks.nc', engine='h5netcdf') as new_mask, \
                xr.open_dataset(old_run / 'thresholds.nc', engine='h5netcdf') as old_thresholds, \
                xr.open_dataset(new_run / 'thresholds.nc', engine='h5netcdf') as new_thresholds, \
                xr.open_dataset(safe_path(root, read_json(old_run / 'config.json')['input']), engine='h5netcdf') as old_cube:
            crop = new_mask.sel(latitude=old_mask.latitude, longitude=old_mask.longitude)
            for key in ('wind_threshold_ms', 'hs_threshold_m'):
                np.testing.assert_array_equal(old_thresholds[key].values,
                    new_thresholds[key].sel(latitude=old_mask.latitude, longitude=old_mask.longitude).values)
            new_threshold_crop = new_thresholds.sel(latitude=old_mask.latitude, longitude=old_mask.longitude)
            new_cube_crop = cube.sel(latitude=old_mask.latitude, longitude=old_mask.longitude)
            old_core = ((old_cube.joint_valid == 1) & (old_cube.u10_speed >= old_thresholds.wind_threshold_ms) &
                        (old_cube.hs >= old_thresholds.hs_threshold_m)).values
            new_core = ((new_cube_crop.joint_valid == 1) & (new_cube_crop.u10_speed >= new_threshold_crop.wind_threshold_ms) &
                        (new_cube_crop.hs >= new_threshold_crop.hs_threshold_m)).values
            np.testing.assert_array_equal(old_core, new_core)
            for source_id, old_event in old_events.items():
                if not old_event['spatial_boundary_touched']:
                    continue
                match = compare_event_masks(old_mask, crop, source_id)
                if match['original_footprint_retention_fraction'] != 1:
                    raise ValueError('spatial extension lost original event footprint')
                matched = [new_events[event_id] for event_id in match['matched_extended_event_ids']]
                metrics = ('start_utc', 'end_utc', 'sampled_span_hours', 'wind_peak', 'wave_peak',
                           'maximum_instant_area_km2', 'union_area_km2', 'spatial_boundary_touched',
                           'left_time_censored', 'right_time_censored')
                catalog_ids = [event['catalog_id'] for event in catalog['events'] if any(
                    member['case_id'] == case_id and member['source_event_id'] == source_id for member in event['source_members'])]
                impacts.append({'source_event_id': source_id, 'catalog_ids': catalog_ids, **match,
                    'before': {key: old_event[key] for key in metrics},
                    'after': [{key: row[key] for key in metrics} for row in matched],
                    'still_spatial_boundary_touched': any(row['spatial_boundary_touched'] for row in matched),
                    'still_time_censored': any(row['left_time_censored'] or row['right_time_censored'] for row in matched),
                    'remaining_flags': sorted({key for row in matched for key in
                        ('left_time_censored', 'right_time_censored', 'spatial_boundary_touched') if row[key]})})
        reports.append({'case_id': case_id, 'role': 'development', 'run_directory': new_run.relative_to(root).as_posix(),
                        'new_manifest_ref': file_ref(new_run / 'manifest.json', root),
                        'old_manifest_ref': file_ref(old_run / 'manifest.json', root), 'event_impacts': impacts,
                        'old_domain_physical_values_and_P95_identical': True, 'old_domain_core_mask_identical': True,
                        'original_time_censored_event_count': sum(bool(row['before']['left_time_censored'] or
                            row['before']['right_time_censored']) for row in impacts),
                        'still_time_censored_event_count': sum(row['still_time_censored'] for row in impacts),
                        'temporal_censoring_reported': True, 'full_lifetime_verified': False,
                        'temporal_scope': 'fixed_original_time_window; spatial_extension_does_not_resolve_time_censoring'})
    report = {'status': 'completed_two_development_spatial_representatives', 'revision_written': True,
              'revision_directory': revision.relative_to(root).as_posix(), 'baseline': baseline,
              'implementation_archive_ref': implementation,
              'case_results': reports, 'all_31_spatial_events_verified': False,
              'original_time_censored_event_count': sum(row['original_time_censored_event_count'] for row in reports),
              'still_time_censored_event_count': sum(row['still_time_censored_event_count'] for row in reports),
              'time_censor_count_scope': 'original_boundary_event_records_with_any_censored_matched_family; not_unique_new_families',
              'temporal_censoring_reported': True, 'full_lifetime_verified': False,
              'temporal_scope': 'fixed_original_time_windows; spatial_extension_does_not_resolve_time_censoring',
              'scope': 'two_development_cases_fixed_original_windows_and_two_degree_buffer; remaining boundary flags retained'}
    write_new_json(revision / 'summary.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path)
    parser.add_argument('--run-time-extensions', action='store_true')
    args = parser.parse_args()
    inventory = inspect_boundary_inputs()
    if args.inventory:
        write_new_json(args.inventory, inventory)
    result = execute_time_extensions(inventory) if args.run_time_extensions else inventory
    print(json.dumps({'temporal_boundary_event_count': inventory['temporal_boundary_event_count'],
                      'ready_cases': [row['case_id'] for row in inventory['time_extensions'] if row['availability']['status'] == 'ready_local_sources'],
                      'spatial_status': inventory['spatial']['status'],
                      'completed_case_count': result.get('completed_case_count')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
