"""二轮人工判读的同格点证据；只读原标签，缺时次和缺标签不补零。

所有数组以 little-endian 原精度二进制编码。255 只用于 original_event_mask
表示未知标签；物理缺值保持 IEEE NaN，外层 JSON 不包含 NaN 数字。
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from src.member_b.evaluation_reader_v1 import EvaluationData
from src.member_b.stage3_handoff_reader import digest, read_json, safe_path
from src.member_d.reference_labels_v1 import task_fingerprint

SCHEMA = 'p4-human-supplement-grid-v1.0'
PADDING_HOURS = 24
FIELD_MAP = {'wind_ms': 'u10_speed', 'wave_m': 'hs', 'wind_valid': 'wind_valid',
             'wave_valid': 'wave_valid', 'joint_valid': 'joint_valid'}
THRESHOLD_MAP = {'wind_P95_ms': 'wind_threshold_ms', 'wave_P95_m': 'hs_threshold_m'}


def _utc(value):
    value = pd.Timestamp(value)
    value = value.tz_localize('UTC') if value.tzinfo is None else value.tz_convert('UTC')
    return value.isoformat().replace('+00:00', 'Z')


def encode_field(value):
    """保持 float32/float64 原精度；uint8 用于有效性和三态原标签。"""
    value = np.asarray(value)
    if value.dtype.kind == 'f' and value.dtype.itemsize in (4, 8):
        dtype = np.dtype('<f' + str(value.dtype.itemsize))
        name = 'float' + str(value.dtype.itemsize * 8)
    elif value.dtype == np.dtype('uint8'):
        dtype, name = np.dtype('u1'), 'uint8'
    else:
        raise ValueError('unsupported grid field dtype: ' + str(value.dtype))
    return {'dtype': name, 'byte_order': 'little', 'shape': list(value.shape),
            'data_base64': base64.b64encode(np.ascontiguousarray(value, dtype=dtype).tobytes()).decode('ascii')}


def decode_field(record):
    dtype = {'float32': '<f4', 'float64': '<f8', 'uint8': 'u1'}[record['dtype']]
    raw = base64.b64decode(record['data_base64'], validate=True)
    expected = int(np.prod(record['shape'])) * np.dtype(dtype).itemsize
    if len(raw) != expected or record.get('byte_order', 'little') != 'little':
        raise ValueError('encoded grid field byte count/order mismatch')
    return np.frombuffer(raw, dtype=dtype).reshape(record['shape']).copy()


def _ref(root, path):
    return {'path': Path(path).resolve().relative_to(root).as_posix(), 'sha256': digest(path)}


def _check(root, ref):
    path = safe_path(root, ref['path'])
    if not path.is_file() or digest(path) != ref['sha256']:
        raise ValueError('supplement source missing or changed: ' + ref['path'])
    return path


def _open_run(root, directory, expected_sha256):
    folder = safe_path(root, directory)
    manifest_path = _check(root, {'path': directory + '/manifest.json', 'sha256': expected_sha256})
    manifest = read_json(manifest_path)
    if manifest.get('status') != 'complete':
        raise ValueError('supplement source run is incomplete')
    names = ('config.json', 'thresholds.nc', 'region/event_masks.nc')
    paths = {name: _check(folder, {'path': name, 'sha256': manifest['artifacts'][name]}) for name in names}
    config = read_json(paths['config.json'])
    cube_path = _check(root, {'path': config['input'], 'sha256': manifest['sources']['input']['sha256']})
    result = {'run_id': manifest['run_id'], 'directory': directory,
              'source_refs': [_ref(root, p) for p in [manifest_path, cube_path, *paths.values()]]}
    for name, path in (('cube', cube_path), ('thresholds', paths['thresholds.nc']), ('masks', paths['region/event_masks.nc'])):
        with xr.open_dataset(path, engine='h5netcdf') as opened:
            result[name] = opened.load()
    for name in ('thresholds', 'masks'):
        for coord in ('valid_time', 'latitude', 'longitude'):
            if not np.array_equal(result['cube'][coord].values, result[name][coord].values):
                raise ValueError('supplement source grid/time coordinates disagree: ' + name)
    return result


def _verify_extension(original, extended):
    """重算精确旧窗重合检查，不只信任 summary 里的 passed 标记。"""
    old = original['cube']
    try:
        selected = extended['cube'].sel(valid_time=old.valid_time, latitude=old.latitude, longitude=old.longitude)
        threshold = extended['thresholds'].sel(valid_time=old.valid_time, latitude=old.latitude, longitude=old.longitude)
    except (KeyError, ValueError) as exc:
        raise ValueError('extension does not contain the complete original grid/time') from exc
    for name in FIELD_MAP.values():
        a, b = old[name].values, selected[name].values
        if a.dtype != b.dtype or not np.array_equal(a, b, equal_nan=True):
            raise ValueError('extension changed original physical values/validity: ' + name)
    for name in THRESHOLD_MAP.values():
        a, b = original['thresholds'][name].values, threshold[name].values
        if a.dtype != b.dtype or not np.array_equal(a, b, equal_nan=True):
            raise ValueError('extension changed original P95: ' + name)
    return {'physical_values_identical': True, 'threshold_values_identical': True,
            'comparison': 'exact_values_and_dtype_all_original_grid_times_equal_nan_no_tolerance'}


def build_task_grid_packet(task, original, *, source=None, source_event_id=None, extension_checks=None):
    """从已验哈希 run 构造单任务 packet；公开用于小型独立语义测试。"""
    source = original if source is None else source
    cube, thresholds, masks = source['cube'], source['thresholds'], original['masks']
    start, end = (pd.Timestamp(task['observed_window'][key]) for key in ('start_utc', 'end_utc'))
    start, end = (stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC') for stamp in (start, end))
    requested = pd.date_range(start - pd.Timedelta(hours=PADDING_HOURS), end + pd.Timedelta(hours=PADDING_HOURS), freq='3h')
    times = [_utc(t) for t in requested]
    latitudes, longitudes = original['cube'].latitude.values, original['cube'].longitude.values
    cube = cube.sel(latitude=latitudes, longitude=longitudes)
    thresholds = thresholds.sel(latitude=latitudes, longitude=longitudes)
    available = {_utc(t): index for index, t in enumerate(cube.valid_time.values)}
    label_times = {_utc(t): index for index, t in enumerate(masks.valid_time.values)}
    shape = (len(times), len(latitudes), len(longitudes))
    arrays = {}
    for field, name in FIELD_MAP.items():
        array = cube[name].values
        if field.endswith('_valid'):
            if not np.isin(array, [0, 1]).all():
                raise ValueError('validity grid must contain only 0/1')
            dtype, fill = np.dtype('uint8'), 0
        else:
            dtype, fill = array.dtype, np.nan
        arrays[field] = np.full(shape, fill, dtype=dtype)
    for field, name in THRESHOLD_MAP.items():
        arrays[field] = np.full(shape, np.nan, dtype=thresholds[name].dtype)
    arrays['original_event_mask'] = np.full(shape, 255, dtype=np.uint8)
    label_number = None
    if source_event_id is not None:
        mapping = json.loads(masks.attrs['event_number_mapping'])
        numbers = [int(key) for key, value in mapping.items() if value == source_event_id]
        if len(numbers) != 1:
            raise ValueError('original event lacks a unique immutable mask label')
        label_number = numbers[0]
        original_positions = np.flatnonzero((masks.event_number.values == label_number).any(axis=(1, 2)))
        if not len(original_positions):
            raise ValueError('original event has no original cells')
        actual_window = [_utc(masks.valid_time.values[index]) for index in (original_positions[0], original_positions[-1])]
        if actual_window != [_utc(start), _utc(end)]:
            raise ValueError('task original window disagrees with immutable original event mask')
    frames = []
    for index, time in enumerate(times):
        physical = time in available
        label_available = time in label_times and label_number is not None
        if physical:
            source_index = available[time]
            for field, name in FIELD_MAP.items():
                arrays[field][index] = cube[name].values[source_index]
            for field, name in THRESHOLD_MAP.items():
                arrays[field][index] = thresholds[name].values[source_index]
        if label_available:
            label_index = label_times[time]
            labels = masks.event_number.values[label_index]
            valid = masks.joint_valid.values[label_index] == 1
            arrays['original_event_mask'][index][valid] = (labels[valid] == label_number).astype(np.uint8)
            if ((labels == label_number) & ~valid).any():
                raise ValueError('original event label exists on an invalid original cell')
        wind = arrays['wind_ms'][index]
        wave = arrays['wave_m'][index]
        wt = arrays['wind_P95_ms'][index]
        ht = arrays['wave_P95_m'][index]
        wvalid = (arrays['wind_valid'][index] == 1) & np.isfinite(wind) & np.isfinite(wt)
        hvalid = (arrays['wave_valid'][index] == 1) & np.isfinite(wave) & np.isfinite(ht)
        joint = (arrays['joint_valid'][index] == 1) & wvalid & hvalid & (wind >= wt) & (wave >= ht)
        event_mask = arrays['original_event_mask'][index] == 1
        event_count = int(event_mask.sum()) if label_available else None
        in_window = start <= pd.Timestamp(time) <= end
        frame = {'time_utc': time, 'in_original_window': bool(in_window), 'physical_available': bool(physical),
                 'original_label_available': bool(label_available), 'event_cell_count': event_count,
                 'original_label_unknown_cell_count': int((arrays['original_event_mask'][index] == 255).sum()),
                 'wind_exceed_cell_count': int((wvalid & (wind >= wt)).sum()) if physical else None,
                 'wave_exceed_cell_count': int((hvalid & (wave >= ht)).sum()) if physical else None,
                 'joint_exceed_cell_count': int(joint.sum()) if physical else None,
                 'event_joint_exceed_cell_count': int((event_mask & joint).sum()) if label_available and physical else None,
                 'event_non_joint_cell_count': int((event_mask & ~joint).sum()) if label_available and physical else None,
                 'all_original_event_cells_satisfy_joint': bool((~event_mask | joint).all()) if label_available and physical and event_count else None}
        control = task.get('machine_proposal', {}).get('control_definition', {})
        if task.get('control_id', '').startswith('POINT-WIND'):
            y = np.flatnonzero(latitudes == control['latitude'])
            x = np.flatnonzero(longitudes == control['longitude'])
            if len(x) != 1 or len(y) != 1:
                raise ValueError('diagnostic fixed point is not an exact original grid cell')
            y, x = int(y[0]), int(x[0])
            frame['point_diagnostic'] = {'latitude': float(latitudes[y]), 'longitude': float(longitudes[x]),
                'physical_available': bool(physical), 'joint_valid': bool(arrays['joint_valid'][index, y, x] == 1),
                'wind_exceeds_P95': bool(wvalid[y, x] and wind[y, x] >= wt[y, x]) if physical else None,
                'wave_exceeds_P95': bool(hvalid[y, x] and wave[y, x] >= ht[y, x]) if physical else None,
                'joint_exceeds_P95': bool(joint[y, x]) if physical else None}
        frames.append(frame)
    known_frames = [f for f in frames if f['in_original_window'] and f['original_label_available'] and f['event_cell_count']]
    counts = sum(f['event_cell_count'] for f in known_frames)
    failures = sum(f['event_non_joint_cell_count'] or 0 for f in known_frames)
    refs = {ref['path']: ref for bundle in (original, source) for ref in bundle.get('source_refs', [])}
    missing = [time for time in times if time not in available]
    original_window = [_utc(start), _utc(end)]
    return {'schema_version': SCHEMA, 'task_id': task['task_id'], 'catalog_id': task.get('catalog_id'),
            'control_id': task.get('control_id'), 'original_window_utc': original_window,
            'context': {'padding_hours_each_side': PADDING_HOURS, 'sample_interval_hours': 3,
                'requested_window_utc': [times[0], times[-1]], 'requested_times_utc': times,
                'available_times_utc': [t for t in times if t in available], 'missing_times_utc': missing,
                'complete': not missing, 'missing_values_policy': 'float_nan_validity_zero_explicit_physical_available_false',
                'original_source_run_id': original['run_id'], 'physical_source_run_id': source['run_id'],
                'original_overlap_verification': extension_checks or {'not_required': 'original_source_used'}},
            'grid': {'latitudes': [float(v) for v in latitudes], 'longitudes': [float(v) for v in longitudes],
                     'shape': [len(latitudes), len(longitudes)], 'crs': 'EPSG:4326', 'grid_degrees': 0.5,
                     'area_north_west_south_east': [float(max(latitudes)), float(min(longitudes)), float(min(latitudes)), float(max(longitudes))]},
            'times_utc': times, 'encoded_fields': {name: encode_field(value) for name, value in arrays.items()},
            'frames': frames, 'original_event_joint_check': {'cell_time_count': counts,
                'non_joint_cell_time_count': failures, 'all_cells_satisfy_joint': failures == 0 if counts else None,
                'scope': 'original_event_mask_cells_in_original_window_only_not_a_new_event_detection'},
            'rule_summary': {'comparison': '>=', 'joint_logic': 'same_time_same_cell_joint_valid_AND_wind_valid_AND_wave_valid_AND_finite_physical_and_P95_AND_wind_ge_local_P95_AND_wave_ge_local_P95',
                'domain_joint_layer': 'all_original_grid_joint_exceedances_including_other_events_and_unretained_components',
                'selected_event_layer': 'immutable_original_event_mask_only; extension_event_sequence_numbers_never_used',
                'original_event_mask_encoding': {'0': 'known_valid_cell_not_in_selected_original_event', '1': 'selected_original_event', '255': 'unknown_original_label_or_original_joint_invalid'},
                'threshold_meaning': 'local_calendar_month_2001_2020_P95_not_an_absolute_hazard_or_causal_standard',
                'causal_attribution_established': False, 'full_event_lifetime_established': False,
                'spatial_domain_expanded': False, 'control_is_independent_event': False},
            'source_refs': sorted(refs.values(), key=lambda ref: ref['path'])}


def _parent(parent_bundle, root):
    if isinstance(parent_bundle, EvaluationData):
        return parent_bundle
    if isinstance(parent_bundle, dict):
        ref = parent_bundle.get('manifest_ref', parent_bundle)
        path = ref.get('manifest_path', ref.get('path'))
        checksum = ref.get('manifest_sha256', ref.get('sha256'))
        entry = safe_path(root, path)
        if checksum and digest(entry) != checksum:
            raise ValueError('parent evaluation manifest changed')
    else:
        entry = Path(parent_bundle)
        entry = entry if entry.is_absolute() else safe_path(root, entry.as_posix())
    if entry.is_dir():
        entry = entry / 'manifest.json'
    return EvaluationData(entry)


def build_grid_evidence(root, parent_bundle, tasks, *, boundary_summaries=()):
    """只为父包中 needs_revision/insufficient_data 的原冻结任务生成补证。

    boundary_summaries 支持 root 相对路径或 {path,sha256} 引用；不接受未绑定文件
    的散装记录。所有实际读取的文件都验证并收入 packet.source_refs。
    """
    root = Path(root).resolve()
    parent = _parent(parent_bundle, root)
    inputs = parent.json('inputs.json')
    snapshot = inputs.get('snapshot', inputs)
    cref = snapshot['catalog_ref']
    catalog = read_json(_check(root, cref))
    original_tasks = {task['task_id']: task for task in parent.json('reference/tasks.json')}
    labels = {label['task_id']: label for label in parent.json('reference/human_labels.json')}
    cases = {case['case_id']: case for case in catalog['cases']}
    events = {event['catalog_id']: event for event in catalog['events']}
    summary_refs, extension_records = [], {}
    refs = list(parent.manifest['identity'].get('boundary_summaries', [])) + list(boundary_summaries)
    for value in refs:
        ref = _ref(root, safe_path(root, str(value))) if isinstance(value, (str, Path)) else value
        summary = read_json(_check(root, ref))
        summary_refs.append(ref)
        for row in summary.get('case_results', []):
            if row.get('status') == 'completed_fixed_rule_diagnostic':
                extension_records.setdefault(row['case_id'], []).append(row)
    cache = {}
    def open_original(case_id):
        case = cases[case_id]
        key = case['run_directory']
        if key not in cache:
            cache[key] = _open_run(root, key, case['run_manifest_sha256'])
        return cache[key]
    def open_extended(record):
        directory = record['run_directory']
        if directory not in cache:
            ref = next(r for r in record['source_refs'] if r['path'] == directory + '/manifest.json')
            cache[directory] = _open_run(root, directory, ref['sha256'])
        return cache[directory]
    packets = {}
    for task in tasks:
        task_id = task['task_id']
        if task_id in packets:
            raise ValueError('duplicate supplementary grid task')
        frozen = original_tasks.get(task_id)
        if (not frozen or task.get('task_fingerprint') != frozen.get('task_fingerprint') or
                task_fingerprint(task) != frozen.get('task_fingerprint')):
            raise ValueError('supplement task does not match frozen parent task')
        label = labels.get(task_id, {})
        if label.get('decision') not in ('needs_revision', 'insufficient_data'):
            continue
        if task.get('catalog_id'):
            event = events[task['catalog_id']]
            case_id, source_event_id = event['canonical_case_id'], event['canonical_source_event_id']
        else:
            definition = task['machine_proposal']['control_definition']
            case_id = definition['source_case_id'].removesuffix('_extended_diagnostic')
            source_event_id = None
        original = open_original(case_id)
        options = [(original, None)]
        for record in extension_records.get(case_id, []):
            extended = open_extended(record)
            checks = _verify_extension(original, extended)
            options.append((extended, checks))
        start = pd.Timestamp(task['observed_window']['start_utc']) - pd.Timedelta(hours=PADDING_HOURS)
        end = pd.Timestamp(task['observed_window']['end_utc']) + pd.Timedelta(hours=PADDING_HOURS)
        needed = set(_utc(t) for t in pd.date_range(start, end, freq='3h'))
        source, checks = max(options, key=lambda option: len(needed & {_utc(t) for t in option[0]['cube'].valid_time.values}))
        packet = build_task_grid_packet(task, original, source=source, source_event_id=source_event_id, extension_checks=checks)
        packet['source_refs'] += [cref, *summary_refs]
        packet['source_refs'] = sorted({r['path']: r for r in packet['source_refs']}.values(), key=lambda r: r['path'])
        packets[task_id] = packet
    return packets
