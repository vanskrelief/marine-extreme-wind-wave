"""空间扩域重下载的旧域来源预检；不把来源表示差异当作域外影响。

严格零容差检查保留；阈值翻转检查只使用冻结原窗、原格点P95和原事件标签。
缺来源显式partial，不填零，不运行事件识别，不更改任何参考或活动指针。
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import tempfile

import numpy as np
import pandas as pd
import xarray as xr

from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path


ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'p4-spatial-source-comparison-v1.0'
CATALOG = 'outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json'
OUTPUT = 'outputs/p4_02_audit/spatial_source_comparison/releases'
CASES = {'MUIFA202212': (2022, 9), 'BEBINCA202413': (2024, 9)}
PHYSICAL = ('u10', 'v10', 'u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid')


def _require(value, message):
    if not value:
        raise ValueError(message)


def _bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode('utf-8')


def _ref(root, path):
    path = Path(path).resolve()
    return {'path': path.relative_to(root).as_posix(), 'sha256': digest(path)}


def _checked(root, reference):
    path = safe_path(root, reference['path'])
    _require(path.is_file() and digest(path) == reference['sha256'], 'source hash mismatch: ' + reference['path'])
    return path


def _utc(value):
    value = pd.Timestamp(value)
    value = value.tz_localize('UTC') if value.tzinfo is None else value.tz_convert('UTC')
    return value.isoformat().replace('+00:00', 'Z')


def _different(left, right):
    return ~((left == right) | (np.isnan(left) & np.isnan(right)))


def _float32_ulp(left, right, selected):
    """IEEE float32有序整数距离；只统计两侧均有限且数值不同的位置。"""
    if left.dtype != np.dtype('float32') or right.dtype != np.dtype('float32'):
        return {'applicable': False, 'reason': 'both_source_dtypes_must_be_float32'}
    def ordered(values):
        bits = np.ascontiguousarray(values, dtype=np.float32).view(np.uint32).astype(np.int64)
        return np.where((bits & 0x80000000) != 0, 0xffffffff - bits, bits + 0x80000000)
    distances = np.abs(ordered(left[selected]) - ordered(right[selected]))
    return {'applicable': True, 'comparison_unit': 'adjacent_representable_IEEE_float32_values',
            'finite_changed_sample_count': int(len(distances)),
            'maximum_ulp_distance': int(distances.max()) if len(distances) else 0,
            'ulp_distance_counts': {str(key): int(value) for key, value in sorted(Counter(distances.tolist()).items())}}


def compare_field(left, right, *, published_mask=None, coordinates=None, sample_limit=64):
    """逐元素零容差比较；NaN位置、dtype和float32 ULP独立列示。"""
    left, right = np.asarray(left), np.asarray(right)
    _require(left.shape == right.shape, 'source field shapes differ')
    changed = _different(left, right)
    both_finite = np.isfinite(left) & np.isfinite(right)
    finite_changed = changed & both_finite
    published_mask = np.zeros(left.shape, dtype=bool) if published_mask is None else np.asarray(published_mask, dtype=bool)
    _require(published_mask.shape == left.shape, 'published mask shape differs')
    def sample(position):
        index = tuple(int(i) for i in position)
        a, b = left[index], right[index]
        row = {'array_index': list(index), 'old_value': float(a) if np.isfinite(a) else None,
               'new_value': float(b) if np.isfinite(b) else None,
               'old_is_nan': bool(np.isnan(a)), 'new_is_nan': bool(np.isnan(b)),
               'in_original_published_event_mask': bool(published_mask[index])}
        if coordinates is not None:
            row.update(time_utc=coordinates['times_utc'][index[0]],
                       latitude=coordinates['latitudes'][index[1]], longitude=coordinates['longitudes'][index[2]])
        return row
    samples = [sample(position) for position in np.argwhere(changed)[:sample_limit]]
    event_samples = [sample(position) for position in np.argwhere(changed & published_mask)[:sample_limit]]
    return {'old_dtype': str(left.dtype), 'new_dtype': str(right.dtype), 'dtype_identical': left.dtype == right.dtype,
            'shape': list(left.shape), 'sample_count': int(left.size),
            'values_exactly_identical_equal_nan': not bool(changed.any()),
            'exact_guard_passed': left.dtype == right.dtype and not bool(changed.any()),
            'different_value_count': int(changed.sum()), 'finite_different_value_count': int(finite_changed.sum()),
            'nan_position_difference_count': int((np.isnan(left) ^ np.isnan(right)).sum()),
            'finite_validity_difference_count': int((np.isfinite(left) ^ np.isfinite(right)).sum()),
            'maximum_absolute_finite_difference': float(np.max(np.abs(left[both_finite].astype(np.float64) - right[both_finite].astype(np.float64)))) if both_finite.any() else None,
            'float32_ulp': _float32_ulp(left, right, finite_changed),
            'different_values_inside_original_published_event_mask': int((changed & published_mask).sum()),
            'difference_samples': samples, 'difference_samples_truncated': int(changed.sum()) > sample_limit,
            'original_event_difference_samples': event_samples,
            'original_event_difference_samples_truncated': int((changed & published_mask).sum()) > sample_limit,
            'tolerance_relaxed': False}


def _boolean_comparison(old, new, published_mask):
    flips = old != new
    return {'old_true_count': int(old.sum()), 'new_true_count': int(new.sum()),
            'flip_count': int(flips.sum()), 'false_to_true_count': int((~old & new).sum()),
            'true_to_false_count': int((old & ~new).sum()),
            'flip_count_inside_original_published_event_mask': int((flips & published_mask).sum()),
            'identical': not bool(flips.any())}


def compare_threshold_effects(old_fields, new_fields, thresholds, *, published_mask):
    """仅同格同刻原P95源替换控制；单变量可partial，绝不补造另一变量。"""
    old, new = {}, {}
    result = {'threshold_scope': 'frozen_original_grid_and_times_only', 'thresholds_reestimated': False,
              'new_spatial_event_detection_run': False, 'published_event_mask_reidentified': False,
              'wind_exceedance': None, 'wave_exceedance': None, 'joint_core': None}
    for kind, value, validity, threshold in [('wind', 'u10_speed', 'wind_valid', 'wind_threshold_ms'),
                                             ('wave', 'hs', 'wave_valid', 'hs_threshold_m')]:
        if value not in new_fields or validity not in new_fields:
            continue
        for destination, fields in ((old, old_fields), (new, new_fields)):
            values, baseline = fields[value], thresholds[threshold]
            destination[kind] = (fields[validity] == 1) & np.isfinite(values) & np.isfinite(baseline) & (values >= baseline)
        result[kind + '_exceedance'] = _boolean_comparison(old[kind], new[kind], published_mask)
    if len(new) == 2 and 'joint_valid' in new_fields:
        old_core = (old_fields['joint_valid'] == 1) & old['wind'] & old['wave']
        new_core = (new_fields['joint_valid'] == 1) & new['wind'] & new['wave']
        result['joint_core'] = _boolean_comparison(old_core, new_core, published_mask)
        result['joint_core']['all_original_event_cells_still_joint_exceed'] = bool((~published_mask | new_core).all())
        result['joint_core']['original_event_cell_time_count'] = int(published_mask.sum())
    result['status'] = 'complete_source_replacement_control' if result['joint_core'] is not None else 'partial_source_replacement_control'
    return result


def fixed_mask_peak_comparison(old, new, mask, coordinates):
    """只在旧事件固定格点时次上取峰值；不重新识别、不增加范围或时次。"""
    def peak(values):
        usable = mask & np.isfinite(values)
        if not usable.any():
            return {'value': None, 'finite_masked_samples': 0, 'first_maximum_coordinate': None}
        maximum = float(values[usable].max())
        t, y, x = (int(v) for v in np.argwhere(usable & (values == maximum))[0])
        return {'value': maximum, 'finite_masked_samples': int(usable.sum()),
                'first_maximum_coordinate': {'time_utc': coordinates['times_utc'][t],
                    'latitude': coordinates['latitudes'][y], 'longitude': coordinates['longitudes'][x]}}
    before, after = peak(old), peak(new)
    comparable = before['value'] is not None and after['value'] is not None
    return {'scope': 'immutable_original_published_event_cell_times_only', 'original_mask_cell_time_count': int(mask.sum()),
            'old': before, 'new_source_on_old_mask': after,
            'peak_value_identical': before['value'] == after['value'] if comparable else None,
            'peak_value_delta': after['value'] - before['value'] if comparable else None,
            'new_event_identification_performed': False, 'spatial_impact_inferred': False}


def _load_original(root, case):
    folder = safe_path(root, case['run_directory'])
    manifest_path = _checked(root, {'path': (folder / 'manifest.json').relative_to(root).as_posix(), 'sha256': case['run_manifest_sha256']})
    manifest = read_json(manifest_path)
    _require(manifest.get('status') == 'complete' and manifest['run_id'] == case['run_id'], 'original case identity differs')
    paths = {name: folder / name for name in ('config.json', 'thresholds.nc', 'region/event_masks.nc')}
    for name, path in paths.items():
        _require(digest(path) == manifest['artifacts'][name], 'original artifact hash differs: ' + name)
    config = read_json(paths['config.json'])
    cube_path = _checked(root, {'path': config['input'], 'sha256': manifest['sources']['input']['sha256']})
    loaded = {}
    for key, path in (('cube', cube_path), ('thresholds', paths['thresholds.nc']), ('masks', paths['region/event_masks.nc'])):
        with xr.open_dataset(path, engine='h5netcdf') as opened:
            loaded[key] = opened.load()
    for key in ('thresholds', 'masks'):
        for coord in ('valid_time', 'latitude', 'longitude'):
            _require(np.array_equal(loaded[key][coord].values, loaded['cube'][coord].values), 'original source coordinate mismatch')
    loaded['source_refs'] = [_ref(root, path) for path in (manifest_path, cube_path, *paths.values())]
    loaded['references'] = {'original_cube': _ref(root, cube_path), 'original_thresholds': _ref(root, paths['thresholds.nc']),
                            'original_event_masks': _ref(root, paths['region/event_masks.nc'])}
    loaded['run_id'] = manifest['run_id']
    return loaded


def _verified_crop(root, case_id, kind, original):
    year, month = CASES[case_id]
    directory = safe_path(root, f'data/raw/era5/p4_02_boundary/spatial_buffer/cases/{year}/{month:02d}/{kind}')
    path = directory / f'era5_{year}{month:02d}_{kind}.nc'
    status_path, request_path = directory / 'download_status.json', directory / 'request.json'
    result = {'kind': kind, 'status': 'partial_missing_or_unverified_source', 'path': path.relative_to(root).as_posix()}
    if not all(p.is_file() for p in (path, status_path, request_path)):
        return None, result, [], {}
    try:
        status_bytes = status_path.read_bytes()
        status, request = json.loads(status_bytes), read_json(request_path)
        _require(isinstance(status, dict) and isinstance(request, dict) and isinstance(request.get('request'), dict), 'source verification metadata is malformed')
    except (OSError, ValueError, TypeError) as exc:
        result.update(reason='source_verification_metadata_unreadable', detail=str(exc))
        return None, result, [], {}
    checksum = digest(path)
    expected_request_sha = hashlib.sha256(json.dumps({'dataset': request.get('dataset'), 'request': request['request']},
        sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    if (status.get('status') != 'verified' or status.get('sha256') != checksum or
            request.get('target') != path.relative_to(root).as_posix() or
            request.get('request_sha256') != expected_request_sha or status.get('request_sha256') != expected_request_sha or
            request.get('kind') != kind or request.get('dataset') != 'reanalysis-era5-single-levels'):
        result['reason'] = 'verified_status_request_or_actual_hash_mismatch'
        return None, result, [], {}
    # 独立检查完整请求时次、原生网格和变量，再精确选旧域；不调用下载器或CDS。
    try:
        with xr.open_dataset(path, engine='h5netcdf') as opened:
            time_name = 'valid_time' if 'valid_time' in opened.coords else 'time'
            expected_times = pd.DatetimeIndex(sorted(pd.Timestamp(f'{y}-{m}-{d}T{t}:00') for y in request['request']['year']
                for m in request['request']['month'] for d in request['request']['day'] for t in request['request']['time']))
            _require(pd.DatetimeIndex(opened[time_name].values).equals(expected_times), 'source request time coverage mismatch')
            step = request['native_grid_degrees']
            north, west, south, east = request['request']['area']
            _require(np.array_equal(opened.latitude.values, np.arange(north, south-step/2, -step)) and
                     np.array_equal(opened.longitude.values, np.arange(west, east+step/2, step)), 'source native grid mismatch')
            names = ['u10', 'v10'] if kind == 'wind' else ['swh']
            _require(all(opened[name].dims == (time_name, 'latitude', 'longitude') for name in names), 'source variable dimension mismatch')
            cube = original['cube']
            crop = opened[names].sel({time_name: cube.valid_time.values, 'latitude': cube.latitude.values, 'longitude': cube.longitude.values}).load()
            arrays = {name: crop[name].values for name in names}
        _require(digest(path) == checksum, 'raw source changed while comparing')
    except (ValueError, KeyError, OSError) as exc:
        result['reason'] = 'exact_crop_or_source_validation_failed'
        result['detail'] = str(exc)
        return None, result, [], {}
    if kind == 'wind':
        valid = np.isfinite(arrays['u10']) & np.isfinite(arrays['v10'])
        fields = {'u10': arrays['u10'], 'v10': arrays['v10'], 'u10_speed': np.where(valid, np.hypot(arrays['u10'], arrays['v10']), np.nan),
                  'wind_valid': valid.astype('uint8')}
    else:
        fields = {'hs': arrays['swh'], 'wave_valid': np.isfinite(arrays['swh']).astype('uint8')}
    snapshot_name = f'verification_snapshots/{case_id}_{kind}_download_status.json'
    result.update(status='verified_exact_old_coordinate_crop_available', source_ref=_ref(root, path),
        request_ref=_ref(root, request_path), request_sha256=expected_request_sha,
        download_status_snapshot={'path': snapshot_name, 'sha256': hashlib.sha256(status_bytes).hexdigest()},
        native_grid_degrees=step, original_shape=list(original['cube'].u10.shape), interpolation_used=False)
    return fields, result, [_ref(root, path), _ref(root, request_path)], {snapshot_name: status_bytes}


def build_comparison(root=ROOT, *, case_ids=tuple(CASES)):
    root = Path(root).resolve()
    catalog_path = safe_path(root, CATALOG)
    catalog = read_json(catalog_path)
    cases = {case['case_id']: case for case in catalog['cases']}
    source_refs, snapshots, results = [_ref(root, catalog_path)], {}, []
    for case_id in case_ids:
        _require(case_id in CASES and case_id in cases, 'unsupported spatial representative: ' + case_id)
        original = _load_original(root, cases[case_id])
        source_refs.extend(original['source_refs'])
        old = {name: original['cube'][name].values for name in PHYSICAL}
        baseline = {name: original['thresholds'][name].values for name in ('wind_threshold_ms', 'hs_threshold_m')}
        labels = original['masks'].event_number.values
        published_mask = labels > 0
        coordinates = {'times_utc': [_utc(t) for t in original['cube'].valid_time.values],
                       'latitudes': original['cube'].latitude.values.tolist(), 'longitudes': original['cube'].longitude.values.tolist()}
        new, availability = {}, []
        for kind in ('wind', 'wave'):
            fields, record, refs, snap = _verified_crop(root, case_id, kind, original)
            availability.append(record)
            source_refs.extend(refs)
            snapshots.update(snap)
            if fields is not None:
                new.update(fields)
        if 'wind_valid' in new and 'wave_valid' in new:
            new['joint_valid'] = ((new['wind_valid'] == 1) & (new['wave_valid'] == 1)).astype('uint8')
        comparisons = {name: compare_field(old[name], value, published_mask=published_mask, coordinates=coordinates) for name, value in new.items()}
        effects = compare_threshold_effects(old, new, baseline, published_mask=published_mask)
        mapping = json.loads(original['masks'].attrs['event_number_mapping'])
        per_event = []
        for number, event_id in sorted(mapping.items(), key=lambda item: int(item[0])):
            selected = labels == int(number)
            per_event.append({'source_event_id': event_id, 'original_event_cell_times': int(selected.sum()),
                'different_source_values_in_original_event': {name: int((_different(old[name], value) & selected).sum()) for name, value in new.items()},
                'changed_source_coordinate_samples': {name: compare_field(old[name], value, published_mask=selected, coordinates=coordinates)['original_event_difference_samples']
                    for name, value in new.items() if (_different(old[name], value) & selected).any()},
                'fixed_original_mask_peaks': {kind: fixed_mask_peak_comparison(old[name], new[name], selected, coordinates)
                    if name in new else {'status': 'partial_source_not_available', 'scope': 'immutable_original_published_event_cell_times_only'}
                    for kind, name in [('wind_peak_ms', 'u10_speed'), ('wave_peak_m', 'hs')]},
                'threshold_effects': compare_threshold_effects(old, new, baseline, published_mask=selected)})
        full = set(new) == set(PHYSICAL)
        results.append({'case_id': case_id, 'original_source_run_id': original['run_id'],
            'status': 'complete_source_comparison' if full else 'partial_source_comparison',
            'original_window_utc': [coordinates['times_utc'][0], coordinates['times_utc'][-1]],
            'grid_shape': list(original['cube'].u10.shape), 'grid_selection': 'exact_original_time_latitude_longitude_no_interpolation',
            'available_fields': sorted(new), 'missing_fields_not_filled': sorted(set(PHYSICAL) - set(new)),
            'availability': availability, 'field_comparisons': comparisons,
            'original_source_refs': original['source_refs'], 'fixed_source_comparison_references': original['references'],
            'new_raw_source_refs': [record['source_ref'] for record in availability if record.get('source_ref')],
            'exact_guard_passed': bool(full and all(row['exact_guard_passed'] for row in comparisons.values())),
            'original_P95_source_replacement_control': effects, 'original_event_impacts': per_event,
            'spatial_impact_verified': False, 'new_event_identification_performed': False,
            'threshold_tolerance_changed': False, 'independent_scoring_enabled': False,
            'interpretation': 'source_representation_comparison_inside_original_domain_only; no_domain_expansion_effect_inferred'})
    unique_refs = {ref['path']: ref for ref in source_refs}
    for reference in unique_refs.values():
        _checked(root, reference)
    report = {'schema_version': SCHEMA, 'status': 'complete_source_comparison' if all(r['status'] == 'complete_source_comparison' for r in results) else 'partial_source_comparison',
        'case_results': results, 'summary': {'case_count': len(results),
            'complete_case_count': sum(r['status'] == 'complete_source_comparison' for r in results),
            'verified_case_source_files': sum(record['status'] == 'verified_exact_old_coordinate_crop_available' for r in results for record in r['availability']),
            'exact_guard_passed': all(r['exact_guard_passed'] for r in results),
            'case_exact_guard_failures': [r['case_id'] for r in results if not r['exact_guard_passed']],
            'joint_core_control_available_for_all_cases': all(r['original_P95_source_replacement_control']['joint_core'] is not None for r in results),
            'joint_core_flip_count': (sum((r['original_P95_source_replacement_control']['joint_core'] or {}).get('flip_count', 0) for r in results)
                if any(r['original_P95_source_replacement_control']['joint_core'] is not None for r in results) else None)},
        'scope': {'source_comparison_only': True, 'zero_tolerance_guard_retained': True,
            'float32_ulp_is_description_not_a_new_tolerance': True, 'spatial_impact_verified': False,
            'expanded_domain_P95_or_event_mask_validated': False, 'new_events_identified': False,
            'old_event_masks_or_human_labels_modified': False, 'human_reference_transferred': False,
            'independent_scoring_enabled': False, 'external_network_accessed': False,
            'no_core_flip_does_not_override_exact_guard_failure': True},
        'source_refs': sorted(unique_refs.values(), key=lambda value: value['path'])}
    return report, snapshots


def publish(root=ROOT, *, output_root=OUTPUT, case_ids=tuple(CASES)):
    root = Path(root).resolve()
    code_paths = ['src/member_d/p4_spatial_source_comparison_v1.py', 'src/member_b/stage3_handoff_reader.py']
    code = {name: safe_path(root, name).read_bytes() for name in code_paths}
    report, snapshots = build_comparison(root, case_ids=case_ids)
    identity = {'schema_version': SCHEMA, 'source_refs': report['source_refs'], 'case_ids': list(case_ids),
        'report_sha256': hashlib.sha256(_bytes(report)).hexdigest(),
        'implementation': [{'path': name, 'sha256': hashlib.sha256(payload).hexdigest()} for name, payload in sorted(code.items())],
        'verification_snapshot_hashes': {name: hashlib.sha256(payload).hexdigest() for name, payload in sorted(snapshots.items())},
        'numeric_runtime': {'numpy_version': np.__version__, 'xarray_version': xr.__version__},
        'policy': 'exact_value_dtype_nan_comparison_and_frozen_original_P95_source_replacement_control_no_tolerance_relaxation'}
    run_id = canonical_id(identity)
    destination = safe_path(root, output_root) / run_id
    payloads = {'report.json': _bytes(report), **snapshots,
                **{'implementation/' + name: payload for name, payload in code.items()}}
    files = {name: hashlib.sha256(payload).hexdigest() for name, payload in payloads.items()}
    manifest = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id, 'identity': identity, 'files': files}
    if destination.exists():
        _require(read_json(destination / 'manifest.json') == manifest, 'immutable spatial source comparison identity differs')
        _require({p.relative_to(destination).as_posix() for p in destination.rglob('*') if p.is_file()} == set(files) | {'manifest.json'}, 'immutable comparison inventory differs')
        for name, checksum in files.items():
            _require(digest(safe_path(destination, name)) == checksum, 'immutable spatial source comparison payload differs')
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='source-comparison-', dir=destination.parent) as working:
            folder = Path(working)
            for name, payload in payloads.items():
                path = safe_path(folder, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
            for source in identity['source_refs']:
                _checked(root, source)
            for source in identity['implementation']:
                _require(digest(safe_path(root, source['path'])) == source['sha256'], 'implementation changed during comparison')
            (folder / 'manifest.json').write_bytes(_bytes(manifest))
            folder.rename(destination)
    return {'status': report['status'], 'run_id': run_id, 'manifest_ref': _ref(root, destination / 'manifest.json'),
            'report_ref': _ref(root, destination / 'report.json'), 'summary': report['summary']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', default=OUTPUT)
    parser.add_argument('--case-id', action='append', choices=tuple(CASES))
    args = parser.parse_args()
    print(json.dumps(publish(output_root=args.output_root, case_ids=tuple(args.case_id or CASES)), ensure_ascii=False, indent=2))
