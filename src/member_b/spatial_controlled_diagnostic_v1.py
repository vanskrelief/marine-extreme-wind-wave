"""P4-02 A旧资料原域/B新资料原域/C新资料扩域独立对照。

不修改strict空间builder。B的物理与新20年P95/P99、有效性均是C精确裁域；
A→B只解释资料刷新，B→C才解释空间外扩。资料未齐仅发布readiness。
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .stage3_handoff_reader import canonical_id, digest, read_json, safe_path
from .boundary_diagnostics_v1 import verified_boundary_sources, monthly_sample_statistics, grid_contains
from src.member_d.p4_spatial_source_comparison_v1 import compare_field, fixed_mask_peak_comparison


ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'p4-spatial-controlled-diagnostic-v1.0'
CATALOG = 'outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json'
CATALOG_SHA256 = '22e747d8cd8b7554236636d237e7ac195a7f41866a8c470cfedf9d7f1e8a5faa'
BASELINE = 'data/processed/era5/climatology_2001_2020/baselines/era5clim-2001_2020-3h-0p5-calendar_month-m09-v1-r01/thresholds.nc'
PROTOCOL = 'config/p4_spatial_control_protocol_v1.json'
PROTOCOL_SHA256 = '5754f0a889ac18a5f61150274412e151028ae7b7ea0ee78442433afd11b820a3'
OUTPUT = 'outputs/member_B_p4_02_work/spatial_controlled'
CASES = {'MUIFA202212': 2022, 'BEBINCA202413': 2024}
LATITUDE = np.arange(36, 17.75, -.5)
LONGITUDE = np.arange(116, 134.25, .5)
FIELDS = ('u10', 'v10', 'u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid')
METRICS = ('start_utc', 'end_utc', 'sampled_span_hours', 'wind_peak', 'wave_peak',
           'maximum_instant_area_km2', 'union_area_km2', 'left_time_censored',
           'right_time_censored', 'spatial_boundary_touched')
DETECTION_CODE = ('run_member_b.py', 'threshold_modes.py', 'event_geojson.py',
    'identify_events.py', 'prepare_point_series.py', 'detect_point_events.py', 'plot_point_events.py')
IMPLEMENTATION = ('src/member_b/spatial_controlled_diagnostic_v1.py',
    'src/member_b/boundary_diagnostics_v1.py', 'src/member_a/download_p4_02_boundary.py',
    'src/member_a/download_p4_02_spatial_batch.py',
    'src/member_d/p4_spatial_source_comparison_v1.py', 'src/member_b/stage3_handoff_reader.py',
    'src/member_b/run_member_b.py', 'src/member_b/threshold_modes.py', 'src/member_b/identify_events.py',
    'src/member_b/event_geojson.py', 'src/member_b/prepare_point_series.py',
    'src/member_b/detect_point_events.py', 'src/member_b/plot_point_events.py')


def require(value, message):
    if not value:
        raise ValueError(message)


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode('utf-8')


def reference(root, path):
    path = Path(path).resolve()
    return {'path': path.relative_to(root).as_posix(), 'sha256': digest(path)}


def check(root, source):
    path = safe_path(root, source['path'])
    require(path.is_file() and digest(path) == source['sha256'], 'controlled source changed: '+source['path'])
    return path


def record_source_refs(records):
    """绑定逻辑年度文件、请求、派生说明及完整母file/manifest/plan/code链。"""
    found = {}
    def visit(value):
        if isinstance(value, dict):
            if isinstance(value.get('path'), str) and isinstance(value.get('sha256'), str):
                source = {'path': value['path'], 'sha256': value['sha256']}
                require(source['path'] not in found or found[source['path']] == source,
                        'mixed controlled record source versions: '+source['path'])
                found[source['path']] = source
            for child in value.values():
                visit(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                visit(child)
    visit(records)
    return sorted(found.values(), key=lambda value: value['path'])


def _record_identity(record):
    """不绑定可刷新的QC时间；实际数据/请求/派生母链和网格时次身份均须相符。"""
    names = ('path', 'sha256', 'kind', 'variables', 'sizes', 'times_utc', 'latitude', 'longitude',
             'request_ref', 'request_sha256', 'verified_boundary_source', 'verification_status',
             'source_origin', 'derivation_ref', 'parent_source_refs', 'parent_job_id',
             'logical_request_submitted_as_annual_job', 'exact_decoded_subset_verified')
    result = {name: deepcopy(record[name]) for name in names if name in record}
    if 'parent_source_refs' in result:
        result['parent_source_refs'] = sorted(result['parent_source_refs'], key=lambda source: (source['path'], source['sha256']))
    return result


def assert_current_source_identity(root, readiness):
    """不能仅信冻结verified旗标：先核母链，再重新独立核验当前完整来源证据。"""
    frozen_refs = {source['path']: source for source in readiness['source_refs']}
    for source in record_source_refs(readiness['records']):
        require(frozen_refs.get(source['path']) == source, 'readiness omitted a derived parent source: '+source['path'])
    for source in readiness['source_refs']:
        check(root, source)
    current, _ = verified_boundary_sources(root)
    current = {record['path']: record for record in current}
    for frozen in readiness['records']:
        actual = current.get(frozen['path'])
        require(actual is not None and _record_identity(actual) == _record_identity(frozen),
                'current verified source proof differs from frozen readiness: '+frozen['path'])
    return {'status': 'passed_current_verified_source_and_full_parent_chain',
            'verified_record_count': len(readiness['records']),
            'bound_record_and_parent_source_ref_count': len(record_source_refs(readiness['records']))}


def utc(value):
    stamp = pd.Timestamp(value)
    stamp = stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')
    return stamp.isoformat().replace('+00:00', 'Z')


def write_once(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        require(path.read_bytes() == payload, 'immutable controlled file differs: '+str(path))
    else:
        path.write_bytes(payload)


def write_nc_once(path, dataset):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        with xr.open_dataset(path, engine='h5netcdf') as previous:
            xr.testing.assert_identical(previous.load(), dataset)
    else:
        dataset.to_netcdf(path, engine='h5netcdf')


def assert_exact_crop(smaller, larger, fields=None):
    """值、dtype、NaN及坐标精确；不应用于识别后随空间而变的family编号。"""
    selection = {coord: smaller[coord] for coord in ('valid_time', 'month', 'latitude', 'longitude') if coord in smaller.coords}
    crop = larger.sel(**selection)
    fields = tuple(smaller.data_vars) if fields is None else tuple(fields)
    for coord in selection:
        require(np.array_equal(smaller[coord].values, crop[coord].values), 'B/C coordinate differs: '+coord)
    for name in fields:
        left, right = smaller[name].values, crop[name].values
        require(left.dtype == right.dtype and np.array_equal(left, right, equal_nan=True), 'B/C exact field differs: '+name)
    return {'status': 'passed_exact_values_dtype_missingness', 'fields': list(fields), 'tolerance': 0}


def load_protocol(root):
    protocol_ref = {'path': PROTOCOL, 'sha256': PROTOCOL_SHA256}
    protocol = read_json(check(root, protocol_ref))
    require(protocol.get('schema_version') == 'p4-spatial-controlled-protocol-v1.0' and
        protocol.get('status') == 'frozen_before_new_reference_baseline_examination' and
        protocol.get('case_ids') == list(CASES) and protocol.get('reference_years') == [2001, 2020] and
        protocol.get('reference_calendar_month') == 9 and protocol.get('reference_samples_per_year') == 240 and
        protocol.get('buffer_domain_north_west_south_east') == [36, 116, 18, 134] and
        protocol.get('analysis_grid_degrees') == .5 and protocol.get('sample_interval_hours') == 3 and
        protocol.get('quantiles') == {'method': 'linear_pooled_all_20_complete_years_ignore_NaN_without_filling', 'primary': .95, 'sensitivity': .99} and
        protocol.get('original_strict_spatial_guard_retained') is True and
        protocol.get('independent_scoring_enabled') is False and protocol.get('old_human_reference_transferred') is False,
        'unsupported or unfrozen controlled protocol')
    choice = read_json(check(root, protocol['user_choice_ref']))
    require(choice.get('actor_type') == 'human' and choice.get('source') == 'explicit_user_reply_in_current_chat' and
        choice.get('scope') == 'approve_three_arm_source_refresh_and_spatial_buffer_diagnostic; not_acceptance_of_any_new_result' and
        choice.get('original_catalog_and_human_reference_preserved') is True and choice.get('recorded_at_utc'),
        'controlled diagnostic lacks the frozen explicit user choice')
    check(root, protocol['source_preflight_ref'])
    return protocol, protocol_ref


def _validate_original_case_sources(root, case):
    """A的实际manifest、配置输入、旧基准和识别实现不能靠外部readiness删减绕过。"""
    folder = safe_path(root, case['run_directory'])
    manifest_path = check(root, {'path': case['run_directory']+'/manifest.json',
                                 'sha256': case['run_manifest_sha256']})
    manifest = read_json(manifest_path)
    require(manifest.get('status') == 'complete' and manifest.get('run_id') == case['run_id'],
            'A original run identity differs')
    config_path = check(folder, {'path': 'config.json', 'sha256': manifest['artifacts']['config.json']})
    config = read_json(config_path)
    for name in ('input', 'track_input'):
        check(root, {'path': config[name], 'sha256': manifest['sources'][name]['sha256']})
    require(manifest['identity']['thresholds']['baseline_sha256'] == digest(safe_path(root, BASELINE)),
            'A original baseline differs from frozen reference')
    codes = manifest['identity']['code_sha256']
    require(set(codes) == set(DETECTION_CODE), 'A original detection code inventory differs')
    for name, checksum in codes.items():
        check(root, {'path': 'src/member_b/'+name, 'sha256': checksum})
    return manifest


def validate_ready_scope(readiness, root=ROOT):
    """只接受冻结两案与44个完整原生月文件；任何新数值输出前执行。"""
    root = Path(root).resolve()
    catalog_refs = [source for source in readiness.get('source_refs', []) if source.get('path') == CATALOG]
    require(len(catalog_refs) == 1 and catalog_refs[0].get('sha256') == CATALOG_SHA256,
            'controlled scope lacks the frozen catalog source')
    catalog = read_json(check(root, catalog_refs[0]))
    selected = [case for case in catalog['cases'] if case['case_id'] in CASES]
    require(len(selected) == 2 and {case['case_id'] for case in selected} == set(CASES),
            'frozen catalog does not contain exactly two controlled cases')
    originals = readiness.get('original_cases', [])
    require(len(originals) == 2 and {row.get('case_id') for row in originals} == set(CASES),
            'controlled scope requires exactly MUIFA and BEBINCA once each')
    frozen_cases = {case['case_id']: case for case in selected}
    for row in originals:
        case = frozen_cases[row['case_id']]
        require(case.get('role') == 'development' and row.get('case') == case,
                'controlled original case metadata differs from frozen development catalog: '+row['case_id'])
        _validate_original_case_sources(root, case)
    expected = {}
    for year in (*range(2001, 2021), 2022, 2024):
        for kind in ('wind', 'wave'):
            family = 'reference' if year <= 2020 else 'cases'
            path = f'data/raw/era5/p4_02_boundary/spatial_buffer/{family}/{year}/09/{kind}/era5_{year}09_{kind}.nc'
            expected[path] = (year, kind)
    records = readiness.get('records', [])
    require(len(records) == 44 and len({row.get('path') for row in records}) == 44 and
            {row.get('path') for row in records} == set(expected),
            'controlled scope requires the exact 44 distinct annual/case source paths')
    for row in records:
        year, kind = expected[row['path']]
        step = .25 if kind == 'wind' else .5
        latitudes, longitudes = np.arange(36, 18-step/2, -step), np.arange(116, 134+step/2, step)
        require(row.get('kind') == kind and row.get('times_utc') ==
                [utc(value) for value in pd.date_range(f'{year}-09-01', periods=240, freq='3h')] and
                row.get('sizes') == {'valid_time': 240, 'latitude': len(latitudes), 'longitude': len(longitudes)} and
                np.array_equal(row.get('latitude'), latitudes) and np.array_equal(row.get('longitude'), longitudes) and
                row.get('variables') == (['u10', 'v10'] if kind == 'wind' else ['swh']) and
                row.get('verified_boundary_source') is True and row.get('verification_status') == 'passed',
                'controlled source time/grid/kind/verification scope differs: '+row['path'])
    return {'status': 'passed_exact_two_development_cases_and_44_native_months',
            'case_ids': list(CASES), 'record_count': 44}


def prepare_inputs(root=ROOT):
    root = Path(root).resolve()
    protocol, protocol_ref = load_protocol(root)
    records, diagnostics = verified_boundary_sources(root)
    found = {row['path']: row for row in records}
    selected, missing = [], []
    for year in (*range(2001, 2021), 2022, 2024):
        family = 'reference' if year <= 2020 else 'cases'
        for kind in ('wind', 'wave'):
            name = f'data/raw/era5/p4_02_boundary/spatial_buffer/{family}/{year}/09/{kind}/era5_{year}09_{kind}.nc'
            row = found.get(name)
            times = [utc(value) for value in pd.date_range(f'{year}-09-01', periods=240, freq='3h')]
            if not row or row['kind'] != kind or row['times_utc'] != times or not grid_contains(row, [36, 116, 18, 134]):
                missing.append({'path': name, 'year': year, 'kind': kind, 'reason': 'missing_or_unverified_complete_native_buffer_month'})
            else:
                selected.append(row)
    catalog_path = check(root, {'path': CATALOG, 'sha256': CATALOG_SHA256})
    catalog = read_json(catalog_path)
    cases = {row['case_id']: row for row in catalog['cases']}
    original = []
    for case_id in CASES:
        case = cases[case_id]
        _validate_original_case_sources(root, case)
        manifest_path = check(root, {'path': case['run_directory']+'/manifest.json', 'sha256': case['run_manifest_sha256']})
        manifest = read_json(manifest_path)
        require(manifest.get('status') == 'complete' and manifest['run_id'] == case['run_id'], 'A original run identity differs')
        paths = [manifest_path]
        for name in ('config.json', 'thresholds.nc', 'region/event_masks.nc', 'region/events.json'):
            path = safe_path(manifest_path.parent, name)
            require(digest(path) == manifest['artifacts'][name], 'A original artifact changed: '+name)
            paths.append(path)
        config = read_json(manifest_path.parent/'config.json')
        for name in ('input', 'track_input'):
            paths.append(check(root, {'path': config[name], 'sha256': manifest['sources'][name]['sha256']}))
        original.append({'case_id': case_id, 'case': case, 'source_refs': [reference(root, path) for path in paths]})
    implementation = [reference(root, safe_path(root, name)) for name in IMPLEMENTATION]
    refs = [reference(root, catalog_path), reference(root, safe_path(root, BASELINE)), protocol_ref,
            protocol['user_choice_ref'], protocol['source_preflight_ref']]
    refs += [ref for case in original for ref in case['source_refs']]
    refs += record_source_refs(selected)
    refs = record_source_refs(refs)
    for source in refs:
        check(root, source)
    return {'schema_version': SCHEMA, 'status': 'ready_for_controlled_execution' if not missing else 'waiting_for_verified_inputs',
        'required_file_count': 44, 'available_file_count': len(selected), 'missing': missing, 'records': selected,
        'source_diagnostics': diagnostics, 'original_cases': original,
        'protocol_ref': protocol_ref, 'user_choice_ref': protocol['user_choice_ref'],
        'source_refs': sorted(refs, key=lambda value: value['path']), 'implementation': implementation,
        'design': protocol, 'association_overlay_recomputed': False,
        'new_event_identification_performed': False, 'external_downloads_submitted': False}


def _archive_code(root, folder, implementation):
    for source in implementation:
        write_once(folder/'implementation'/source['path'], check(root, source).read_bytes())


def prepare(root=ROOT, *, output_root=OUTPUT):
    root = Path(root).resolve()
    readiness = prepare_inputs(root)
    folder = safe_path(root, output_root)/'readiness'/canonical_id(readiness)
    _archive_code(root, folder, readiness['implementation'])
    path = folder/'readiness.json'
    write_once(path, json_bytes(readiness))
    return {'status': readiness['status'], 'readiness_ref': reference(root, path),
            'available_file_count': readiness['available_file_count'], 'required_file_count': 44,
            'missing_count': len(readiness['missing']), 'new_events_identified': False,
            'independent_scoring_enabled': False}


def baseline_from_year_arrays(winds, waves, *, latitude, longitude, attrs, times_per_year=240):
    """冻结20年linear统计，无旧域相等门槛；这是单独controlled版本。"""
    wp95, wp99, wc, wy = monthly_sample_statistics(winds, times_per_year=times_per_year)
    hp95, hp99, hc, hy = monthly_sample_statistics(waves, times_per_year=times_per_year)
    joint = [np.where(np.isfinite(w) & np.isfinite(h), 1., np.nan) for w, h in zip(winds, waves)]
    _, _, jc, jy = monthly_sample_statistics(joint, times_per_year=times_per_year)
    expected = 20*times_per_year
    quality = lambda count: np.where(count == 0, 0, np.where(count == expected, 2, 1)).astype('uint8')
    dims = ('month', 'latitude', 'longitude')
    dataset = xr.Dataset({
        'wind_threshold_ms': (dims, wp95[None], {'units': 'm/s'}), 'hs_threshold_m': (dims, hp95[None], {'units': 'm'}),
        'wind_p99_ms': (dims, wp99[None], {'units': 'm/s'}), 'hs_p99_m': (dims, hp99[None], {'units': 'm'}),
        'wind_sample_count': (dims, wc[None]), 'hs_sample_count': (dims, hc[None]), 'joint_sample_count': (dims, jc[None]),
        'wind_missing_fraction': (dims, (1-wc/expected)[None]), 'hs_missing_fraction': (dims, (1-hc/expected)[None]),
        'joint_missing_fraction': (dims, (1-jc/expected)[None]), 'wind_valid_year_count': (dims, wy[None]),
        'hs_valid_year_count': (dims, hy[None]), 'joint_valid_year_count': (dims, jy[None]),
        'wind_quality_status': (dims, quality(wc)[None]), 'hs_quality_status': (dims, quality(hc)[None])},
        coords={'month': [9], 'latitude': latitude, 'longitude': longitude}, attrs=dict(attrs))
    dataset.attrs.update(quantile_method='linear', covered_months='09', expected_samples_per_grid=expected,
        controlled_diagnostic=1, old_strict_builder_pass_claimed=0, missing_policy='retain NaN; no filling')
    return dataset


def _case_cube(root, wind_ref, wave_ref, times):
    with xr.open_dataset(check(root, wind_ref), engine='h5netcdf') as wind, xr.open_dataset(check(root, wave_ref), engine='h5netcdf') as wave:
        w = wind[['u10', 'v10']].sel(valid_time=times, latitude=LATITUDE, longitude=LONGITUDE).load()
        hs = wave.swh.sel(valid_time=times, latitude=LATITUDE, longitude=LONGITUDE).values
    u, v = w.u10.values, w.v10.values
    wvalid, hvalid = np.isfinite(u) & np.isfinite(v), np.isfinite(hs)
    dims = ('valid_time', 'latitude', 'longitude')
    return xr.Dataset({'u10': (dims, u, {'units': 'm/s'}), 'v10': (dims, v, {'units': 'm/s'}),
        'u10_speed': (dims, np.where(wvalid, np.hypot(u, v), np.nan), {'units': 'm/s'}),
        'hs': (dims, hs, {'units': 'm'}), 'wind_valid': (dims, wvalid.astype('uint8')),
        'wave_valid': (dims, hvalid.astype('uint8')), 'joint_valid': (dims, (wvalid & hvalid).astype('uint8'))},
        coords={'valid_time': times, 'latitude': LATITUDE, 'longitude': LONGITUDE},
        attrs={'purpose': 'controlled_new_source_fixed_original_window', 'time_zone': 'UTC',
               'sample_interval_hours': 3, 'spatial_method': 'exact_coordinate_selection_then_hypot_no_interpolation'})


def _core(cube, thresholds):
    return ((cube.joint_valid.values == 1) & (cube.u10_speed.values >= thresholds.wind_threshold_ms.values)
            & (cube.hs.values >= thresholds.hs_threshold_m.values))


def map_event_families(before, after):
    """按同一格点时次交集映射，允许1→多、多→1；计数按唯一新family去重。"""
    crop = after.sel(valid_time=before.valid_time, latitude=before.latitude, longitude=before.longitude)
    old, new = before.event_number.values, crop.event_number.values
    left = {int(n): value for n, value in json.loads(before.attrs['event_number_mapping']).items()}
    right = {int(n): value for n, value in json.loads(after.attrs['event_number_mapping']).items()}
    require(set(np.unique(old[old > 0])).issubset(left) and set(np.unique(after.event_number.values[after.event_number.values > 0])).issubset(right), 'event mask mapping incomplete')
    rows, pairs, used = [], [], set()
    for number, event_id in sorted(left.items()):
        selected = old == number
        count = int(selected.sum())
        require(count > 0, 'published event has no actual mask cells')
        matches = sorted(int(n) for n in np.unique(new[selected]) if n > 0)
        for target in matches:
            shared = int((selected & (new == target)).sum())
            pairs.append({'before_event_id': event_id, 'after_event_id': right[target], 'shared_cell_times': shared})
            used.add(right[target])
        rows.append({'before_event_id': event_id, 'before_cell_times': count,
            'matched_after_event_ids': [right[n] for n in matches],
            'retained_before_cell_times': int((selected & (new > 0)).sum()),
            'lost_before_cell_times': int((selected & (new == 0)).sum()),
            'retained_fraction': float((selected & (new > 0)).sum()/count)})
    merged = sorted(event_id for event_id in used if len({p['before_event_id'] for p in pairs if p['after_event_id'] == event_id}) > 1)
    return {'matching_method': 'same_UTC_grid_cell_time_intersection_not_event_number_suffix', 'rows': rows, 'pairs': pairs,
        'summary': {'before_event_record_count': len(left), 'after_unique_family_count': len(right),
            'matched_unique_after_family_count': len(used), 'mapping_pair_count': len(pairs),
            'unmatched_before_event_ids': [row['before_event_id'] for row in rows if not row['matched_after_event_ids']],
            'after_event_ids_without_before_overlap': sorted(set(right.values())-used),
            'split_before_event_ids': [row['before_event_id'] for row in rows if len(row['matched_after_event_ids']) > 1],
            'merged_after_event_ids': merged, 'source_record_count_is_not_unique_new_family_count': True}}


def _load_run(root, directory):
    from .run_member_b import verify_run
    folder = safe_path(root, directory) if not Path(directory).is_absolute() else Path(directory)
    manifest = verify_run(folder)
    config = read_json(folder/'config.json')
    result = {'manifest': manifest, 'folder': folder, 'config': config,
              'events': read_json(folder/'region/events.json')}
    for key, path in [('cube', safe_path(root, config['input'])), ('thresholds', folder/'thresholds.nc'), ('masks', folder/'region/event_masks.nc')]:
        with xr.open_dataset(path, engine='h5netcdf') as opened:
            result[key] = opened.load()
    return result


def _contrast(before, after, *, label):
    a, b = before['cube'], after['cube']
    b = b.sel(valid_time=a.valid_time, latitude=a.latitude, longitude=a.longitude)
    at = before['thresholds']
    bt = after['thresholds'].sel(valid_time=a.valid_time, latitude=a.latitude, longitude=a.longitude)
    selected = before['masks'].event_number.values > 0
    coordinates = {'times_utc': [utc(v) for v in a.valid_time.values], 'latitudes': a.latitude.values.tolist(), 'longitudes': a.longitude.values.tolist()}
    old_core, new_core = _core(a, at), _core(b, bt)
    mapping = map_event_families(before['masks'], after['masks'])
    by_old = {event['event_id']: event for event in before['events']}
    by_new = {event['event_id']: event for event in after['events']}
    event_number = {value: int(key) for key, value in json.loads(before['masks'].attrs['event_number_mapping']).items()}
    for row in mapping['rows']:
        mask = before['masks'].event_number.values == event_number[row['before_event_id']]
        row.update(before_metrics={k: by_old[row['before_event_id']][k] for k in METRICS},
            after_metrics=[{'source_event_id': key, **{k: by_new[key][k] for k in METRICS}} for key in row['matched_after_event_ids']],
            fixed_before_mask_peaks={kind: fixed_mask_peak_comparison(a[field].values, b[field].values, mask, coordinates)
                                    for kind, field in [('wind_peak_ms', 'u10_speed'), ('wave_peak_m', 'hs')]})
    return {'contrast': label, 'scope': 'source_refresh_only' if label == 'A_to_B' else 'spatial_buffer_only_new_sources_held_fixed',
        'before_run_id': before['manifest']['run_id'], 'after_run_id': after['manifest']['run_id'],
        'physical_comparison': {name: compare_field(a[name].values, b[name].values, published_mask=selected, coordinates=coordinates) for name in FIELDS},
        'threshold_comparison': {name: compare_field(at[name].values, bt[name].values, published_mask=selected, coordinates=coordinates)
                                for name in ('wind_threshold_ms', 'hs_threshold_m')},
        'joint_core_comparison': {'flip_count': int((old_core != new_core).sum()),
            'flip_count_inside_before_published_event_mask': int(((old_core != new_core) & selected).sum()),
            'false_to_true_count': int((~old_core & new_core).sum()), 'true_to_false_count': int((old_core & ~new_core).sum())},
        'event_mapping': mapping, 'event_identities_are_run_qualified': True,
        'new_events_without_before_overlap': [{'source_event_id': key, **{k: by_new[key][k] for k in METRICS}}
            for key in mapping['summary']['after_event_ids_without_before_overlap']]}


def _assert_arm_identities(case_id, arms):
    """目录名/run_id之外，实际三组配置和识别代码须属于本案并锚定A。"""
    for name, arm in arms.items():
        require(arm['config'].get('case_id') == case_id and
                arm['manifest']['identity']['configuration'].get('case_id') == case_id,
                'controlled actual arm belongs to a different case: '+case_id+'/'+name)
    configuration = lambda value: {key: item for key, item in value.items() if key not in ('input', '_run')}
    anchor = arms['A']
    for name in ('B', 'C'):
        arm = arms[name]
        require(configuration(arm['config']) == configuration(anchor['config']) and
                configuration(arm['manifest']['identity']['configuration']) ==
                configuration(anchor['manifest']['identity']['configuration']),
                'controlled arm frozen configuration differs from A: '+case_id+'/'+name)
        require(arm['manifest']['identity']['code_sha256'] == anchor['manifest']['identity']['code_sha256'],
                'controlled arm detection code differs from A: '+case_id+'/'+name)


def verify_release(entry, *, root=ROOT):
    root = Path(root).resolve()
    path = Path(entry)
    if not path.is_absolute():
        path = safe_path(root, path.as_posix())
    manifest = read_json(path)
    require(manifest['schema_version'] == SCHEMA and manifest['status'] == 'complete' and manifest['run_id'] == canonical_id(manifest['identity']), 'controlled identity invalid')
    actual = {p.relative_to(path.parent).as_posix() for p in path.parent.rglob('*') if p.is_file()}
    require(actual == set(manifest['files']) | {'manifest.json'}, 'controlled file inventory changed')
    for name, checksum in manifest['files'].items():
        member = safe_path(path.parent, name)
        require(not member.is_symlink() and digest(member) == checksum, 'controlled payload changed: '+name)
    for source in manifest['identity']['source_refs']:
        check(root, source)
    for source in manifest['identity']['implementation']:
        require(manifest['files'].get('implementation/'+source['path']) == source['sha256'], 'controlled implementation archive mismatch')
    readiness = read_json(path.parent/'readiness.json')
    require(canonical_id(readiness) == manifest['identity']['readiness_identity'] and
            readiness['source_refs'] == manifest['identity']['source_refs'] and
            readiness['implementation'] == manifest['identity']['implementation'],
            'controlled archived readiness differs from identity')
    validate_ready_scope(readiness, root)
    assert_current_source_identity(root, readiness)
    report = read_json(path.parent/'report.json')
    require(not report['all_31_spatial_events_verified'] and not report['independent_scoring_enabled'] and not report['human_reference_transferred'], 'controlled report grants forbidden scope')
    results = report.get('case_results', [])
    require(len(results) == 2 and {row.get('case_id') for row in results} == set(CASES),
            'controlled release requires exactly the two complete development cases')
    originals = {row['case_id']: row['case'] for row in readiness['original_cases']}
    from .run_member_b import verify_run
    for row in results:
        require(row.get('role') == 'development' and set(row.get('arms', {})) == {'A', 'B', 'C'},
                'controlled release requires all A/B/C development arms: '+row['case_id'])
        actual_arms = {}
        for name in ('A', 'B', 'C'):
            arm = row['arms'][name]
            arm_path = check(root, arm['manifest_ref'])
            if name == 'A':
                original = originals[row['case_id']]
                require(arm['manifest_ref'] == {'path': original['run_directory']+'/manifest.json',
                    'sha256': original['run_manifest_sha256']}, 'controlled release A does not match frozen catalog')
            else:
                arm_root = path.parent/row['case_id']/name/'runs'
                require(arm_path.is_relative_to(arm_root), 'controlled new arm is outside its owned case directory')
            arm_manifest = verify_run(arm_path.parent)
            require(arm_manifest.get('status') == 'complete' and arm_manifest['run_id'] == arm['source_run_id'],
                    'controlled release arm is incomplete or has a different identity')
            actual_arms[name] = {'manifest': arm_manifest, 'config': read_json(arm_path.parent/'config.json')}
        _assert_arm_identities(row['case_id'], actual_arms)
    return {'status': 'passed', 'run_id': manifest['run_id'], 'case_count': len(report['case_results']), 'independent_scoring_enabled': False}


def execute(root=ROOT, *, readiness_path=None, output_root=OUTPUT):
    """44份齐才运行B/C；准备阶段只保存不可变readiness，不运行新事件。"""
    from .run_member_b import ROOT as RUN_ROOT, execute as run, verify_run
    root = Path(root).resolve()
    readiness = read_json(safe_path(root, readiness_path)) if readiness_path else prepare_inputs(root)
    if readiness['status'] != 'ready_for_controlled_execution' or readiness['available_file_count'] != 44 or readiness['missing']:
        result = prepare(root, output_root=output_root)
        result.update(execution_performed=False, reason='all_40_reference_and_four_case_sources_required')
        return result
    require(root == RUN_ROOT.resolve(), 'full event runner must use this workspace root')
    protocol, protocol_ref = load_protocol(root)
    require(readiness.get('protocol_ref') == protocol_ref and readiness.get('user_choice_ref') == protocol['user_choice_ref'] and
            readiness.get('design') == protocol, 'readiness protocol differs from explicit frozen choice')
    validate_ready_scope(readiness, root)
    for source in readiness['source_refs'] + readiness['implementation']:
        check(root, source)
    current_source_proof = assert_current_source_identity(root, readiness)
    identity = {'schema_version': SCHEMA, 'source_refs': readiness['source_refs'], 'implementation': readiness['implementation'],
        'protocol_ref': protocol_ref, 'user_choice_ref': protocol['user_choice_ref'],
        'readiness_identity': canonical_id(readiness), 'policy': readiness['design'],
        'purpose': 'controlled_source_refresh_A_B_and_spatial_buffer_B_C_separate_two_development_cases'}
    run_id = canonical_id(identity)
    folder = safe_path(root, output_root)/'executions'/run_id
    if (folder/'manifest.json').exists():
        return {'status': 'complete_controlled_diagnostic', 'manifest_ref': reference(root, folder/'manifest.json'), 'verification': verify_release(folder/'manifest.json', root=root)}
    folder.mkdir(parents=True, exist_ok=True)
    _archive_code(root, folder, readiness['implementation'])
    write_once(folder/'readiness.json', json_bytes(readiness))
    records = {(pd.Timestamp(row['times_utc'][0]).year, row['kind']): row for row in readiness['records']}
    winds, waves, sample_refs = [], [], []
    for year in range(2001, 2021):
        cube = _case_cube(root, records[year, 'wind'], records[year, 'wave'], pd.date_range(f'{year}-09-01', periods=240, freq='3h'))
        winds.append(cube.u10_speed.values)
        waves.append(cube.hs.values)
        sample_path = folder/'reference'/'samples'/f'{year}09.nc'
        write_nc_once(sample_path, cube)
        sample_refs.append(reference(root, sample_path))
    with xr.open_dataset(safe_path(root, BASELINE), engine='h5netcdf') as old_baseline:
        baseline_a = old_baseline.load()
        attrs = dict(baseline_a.attrs)
    attrs.update(baseline_id='p4-controlled-C-m09-'+run_id[:20], spatial_method='exact coordinate selection then hypot; no interpolation', boundary_extension_degrees=2)
    annual_refs = [{'year': year, 'kind': kind, 'path': records[year, kind]['path'], 'sha256': records[year, kind]['sha256'],
                   **({'derivation_ref': records[year, kind]['derivation_ref']} if records[year, kind].get('derivation_ref') else {})}
                  for year in range(2001, 2021) for kind in ('wind', 'wave')]
    attrs.update(source_annual_raw_refs_json=json.dumps(annual_refs, ensure_ascii=False, sort_keys=True, separators=(',', ':')),
                 source_standardized_sample_refs_json=json.dumps(sample_refs, ensure_ascii=False, sort_keys=True, separators=(',', ':')))
    baseline_c = baseline_from_year_arrays(winds, waves, latitude=LATITUDE, longitude=LONGITUDE, attrs=attrs)
    path_c = folder/'reference'/'C_thresholds.nc'
    write_nc_once(path_c, baseline_c)
    cases, strict_physical_equal = [], []
    for original in readiness['original_cases']:
        case_id, case = original['case_id'], original['case']
        a = _load_run(root, case['run_directory'])
        times = pd.DatetimeIndex(a['cube'].valid_time.values)
        cube_c = _case_cube(root, records[CASES[case_id], 'wind'], records[CASES[case_id], 'wave'], times)
        cube_b = cube_c.sel(latitude=a['cube'].latitude, longitude=a['cube'].longitude).copy(deep=True)
        baseline_b = baseline_c.sel(latitude=cube_b.latitude, longitude=cube_b.longitude).copy(deep=True)
        old_monthly = baseline_a.sel(month=baseline_b.month, latitude=cube_b.latitude, longitude=cube_b.longitude)
        monthly_refresh = {name: compare_field(old_monthly[name].values, baseline_b[name].values)
                           for name in old_monthly.data_vars}
        control = {'physical': assert_exact_crop(cube_b, cube_c, FIELDS), 'monthly_reference': assert_exact_crop(baseline_b, baseline_c)}
        arms = {'A': a}
        for name, cube, baseline in [('B', cube_b, baseline_b), ('C', cube_c, baseline_c)]:
            arm = folder/case_id/name
            cube_path, baseline_path, config_path = arm/'case_cube.nc', arm/'thresholds_monthly.nc', arm/'config.json'
            write_nc_once(cube_path, cube)
            write_nc_once(baseline_path, baseline)
            config = deepcopy(a['config'])
            config.pop('_run', None)
            config['input'] = cube_path.relative_to(root).as_posix()
            # 只复用原同一时窗track_input；单候选识别列不当作P4-01新关联真值。
            write_once(config_path, json_bytes(config))
            directory = run(config_path, arm/'runs', baseline_path=baseline_path, mode='climatology_p95')
            verify_run(directory)
            arms[name] = _load_run(root, directory)
        assert_exact_crop(arms['B']['thresholds'], arms['C']['thresholds'])
        control['published_validity_masks'] = assert_exact_crop(arms['B']['masks'], arms['C']['masks'], ['joint_valid'])
        for name in ('B', 'C'):
            require(np.array_equal(arms[name]['cube'].joint_valid.values, arms[name]['masks'].joint_valid.values),
                    name+' published validity mask differs from physical input')
        bcore, ccore = _core(arms['B']['cube'], arms['B']['thresholds']), _core(
            arms['C']['cube'].sel(latitude=cube_b.latitude, longitude=cube_b.longitude),
            arms['C']['thresholds'].sel(latitude=cube_b.latitude, longitude=cube_b.longitude))
        require(np.array_equal(bcore, ccore), 'B/C old-domain joint core changed')
        control['joint_core'] = {'status': 'passed_exact', 'flip_count': 0, 'event_number_identity_required': False}
        ab, bc = _contrast(a, arms['B'], label='A_to_B'), _contrast(arms['B'], arms['C'], label='B_to_C')
        strict_physical_equal.append(all(value['exact_guard_passed'] for value in ab['physical_comparison'].values()))
        cases.append({'case_id': case_id, 'role': 'development', 'fixed_original_time_window_utc': [utc(times[0]), utc(times[-1])],
            'arms': {name: {'source_run_id': arm['manifest']['run_id'], 'manifest_ref': reference(root, arm['folder']/'manifest.json'),
                'event_record_count': len(arm['events']), 'unique_family_count': len({event['event_id'] for event in arm['events']}),
                'events': [{key: event[key] for key in ('event_id', *METRICS)} for event in arm['events']]}
                for name, arm in arms.items()},
            'B_C_old_domain_controls': control, 'A_to_B': ab, 'B_to_C': bc,
            'A_to_B_monthly_reference_refresh_comparison': monthly_refresh,
            'old_strict_old_domain_guard_passed': (all(value['exact_guard_passed'] for value in ab['physical_comparison'].values()) and
                                                  all(value['exact_guard_passed'] for value in monthly_refresh.values())),
            'P4_01_multi_candidate_association_recomputed': False,
            'association_overlay_recomputed': False,
            'new_family_counts_are_not_independent_process_counts': True,
            'independently_scorable_process_count': 0,
            'existing_human_reference_applies_only_to_A': True, 'human_reference_transferred': False,
            'full_lifetime_verified': False, 'temporal_censor_flags_preserved_on_each_new_run': True})
    report = {'schema_version': SCHEMA, 'status': 'complete_controlled_diagnostic', 'run_id': run_id,
        'case_results': cases, 'comparison_design': readiness['design'],
        'old_strict_builder_replaced': False, 'old_strict_guard_success_claimed': False,
        'A_B_original_physical_exact_guard_results': strict_physical_equal,
        'controlled_spatial_contrast_available': True, 'all_31_spatial_events_verified': False,
        'full_lifetime_verified': False, 'independent_scoring_enabled': False,
        'human_reference_transferred': False, 'old_catalog_or_masks_modified': False,
        'association_overlay_recomputed': False, 'legacy_single_candidate_columns_are_not_P4_01_or_new_human_association_truth': True,
        'protocol_ref': protocol_ref, 'user_choice_ref': protocol['user_choice_ref'],
        'current_verified_source_proof_at_execute': current_source_proof,
        'baseline_C_ref': reference(root, path_c), 'raw_reference_year_count': 20,
        'scope': 'two_development_representatives_only; source_refresh_and_buffer_effects_separate; not_old_strict_guard_pass_or_full_typhoon_footprint'}
    write_once(folder/'report.json', json_bytes(report))
    for source in readiness['source_refs'] + readiness['implementation']:
        check(root, source)
    files = {p.relative_to(folder).as_posix(): digest(p) for p in folder.rglob('*') if p.is_file()}
    write_once(folder/'manifest.json', json_bytes({'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id, 'identity': identity, 'files': files}))
    return {'status': report['status'], 'manifest_ref': reference(root, folder/'manifest.json'), 'report_ref': reference(root, folder/'report.json'),
            'verification': verify_release(folder/'manifest.json', root=root)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true', help='run B/C only when all 44 verified files are ready')
    parser.add_argument('--readiness', help='explicit frozen readiness.json used by --execute')
    parser.add_argument('--output-root', default=OUTPUT)
    args = parser.parse_args()
    result = execute(readiness_path=args.readiness, output_root=args.output_root) if args.execute else prepare(output_root=args.output_root)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
