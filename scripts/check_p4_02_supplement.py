"""独立核查P4-02二轮冻结补证，解析JS中的JSON而不执行脚本，不写人工标签。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.member_b.evaluation_reader_v1 import EvaluationData, load_evaluation
from src.member_b.stage3_handoff_reader import digest, read_json, safe_path
from src.member_d.p4_supplement_grid_v1 import decode_field
from src.member_d.reference_labels_v1 import task_fingerprint, validate_human_labels
from src.member_d.reference_supplement_reader_v1 import SupplementData, load_supplement


PARENT_RUN_ID = '2f04497b87cd5cd877c350b6d7fddf907c6d881532487f5047dba40bea69feab'
JS_PREFIX = 'window.P4_SUPPLEMENT=window.P4_SUPPLEMENT||{};window.P4_SUPPLEMENT['
FIELD_NAMES = {'wind_ms': 'u10_speed', 'wave_m': 'hs', 'wind_valid': 'wind_valid',
               'wave_valid': 'wave_valid', 'joint_valid': 'joint_valid'}
THRESHOLD_NAMES = {'wind_P95_ms': 'wind_threshold_ms', 'wave_P95_m': 'hs_threshold_m'}


def require(value, message):
    if not value:
        raise ValueError(message)


def utc(value):
    stamp = pd.Timestamp(value)
    stamp = stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')
    return stamp.isoformat().replace('+00:00', 'Z')


def hours(a, b):
    return (pd.Timestamp(b) - pd.Timestamp(a)).total_seconds() / 3600


def parse_evidence_script(text, task_id):
    """接受发布器的严格赋值外壳，只用JSON decoder，不使用eval/JavaScript。"""
    require(text.startswith(JS_PREFIX), 'unexpected evidence script envelope')
    decoder = json.JSONDecoder(parse_constant=lambda token: (_ for _ in ()).throw(ValueError('nonfinite JSON')))
    name, end = decoder.raw_decode(text[len(JS_PREFIX):])
    tail = text[len(JS_PREFIX) + end:]
    require(name == task_id and tail.startswith(']='), 'script task identity mismatch')
    packet, end = decoder.raw_decode(tail[2:])
    require(tail[2 + end:].strip() == ';' and isinstance(packet, dict) and set(packet) == {'grid', 'track'},
            'evidence script contains non-JSON content')
    return packet


def checked(root, ref):
    path = safe_path(root, ref['path'])
    require(path.is_file() and digest(path) == ref['sha256'], 'source hash mismatch: ' + ref['path'])
    return path


def open_run(root, run_id, refs, cache):
    if run_id in cache:
        return cache[run_id]
    choices = []
    for ref in refs:
        if ref['path'].endswith('/manifest.json'):
            path = checked(root, ref)
            record = read_json(path)
            if record.get('run_id') == run_id:
                choices.append((path, record))
    require(len(choices) == 1, 'physical source has no unique frozen run manifest: ' + run_id)
    manifest_path, manifest = choices[0]
    require(manifest.get('status') == 'complete', 'source run incomplete')
    folder = manifest_path.parent
    def artifact(name):
        path = safe_path(folder, name)
        require(digest(path) == manifest['artifacts'][name], 'original artifact hash mismatch: ' + name)
        return path
    config = read_json(artifact('config.json'))
    cube_path = checked(root, {'path': config['input'], 'sha256': manifest['sources']['input']['sha256']})
    result = {'folder': folder, 'manifest': manifest}
    for key, path in (('cube', cube_path), ('thresholds', artifact('thresholds.nc')),
                      ('masks', artifact('region/event_masks.nc'))):
        with xr.open_dataset(path, engine='h5netcdf') as opened:
            result[key] = opened.load()
    for ds in (result['thresholds'], result['masks']):
        for coord in ('valid_time', 'latitude', 'longitude'):
            require(np.array_equal(ds[coord].values, result['cube'][coord].values), 'source coordinate alignment mismatch')
    result['time_indexes'] = {utc(t): n for n, t in enumerate(result['cube'].valid_time.values)}
    result['nodes'] = pd.read_csv(artifact('region/nodes.csv')).to_dict('records')
    result['edges'] = pd.read_csv(artifact('region/edges.csv')).to_dict('records')
    cache[run_id] = result
    return result


def check_grid(grid, old_task, event, root, cache):
    require(grid['task_id'] == old_task['task_id'], 'grid task mismatch')
    times = grid['times_utc']
    require(times and len(times) == len(set(times)) and all(hours(a, b) == 3 for a, b in zip(times, times[1:])),
            'grid is not a complete ordered 3h requested sequence')
    window = [old_task['observed_window'][key] for key in ('start_utc', 'end_utc')]
    require(grid['original_window_utc'] == window and hours(times[0], window[0]) == 24 and hours(window[1], times[-1]) == 24,
            'grid context does not surround the frozen window by 24h')
    require(grid['context']['requested_times_utc'] == times, 'grid context requested times disagree')
    arrays = {name: decode_field(record) for name, record in grid['encoded_fields'].items()}
    require(set(arrays) == set(FIELD_NAMES) | set(THRESHOLD_NAMES) | {'original_event_mask'}, 'grid field inventory mismatch')
    shape = (len(times), len(grid['grid']['latitudes']), len(grid['grid']['longitudes']))
    require(all(array.shape == shape for array in arrays.values()), 'same-cell fields have unequal shapes')
    for name in ('wind_valid', 'wave_valid', 'joint_valid'):
        require(arrays[name].dtype == np.uint8 and np.isin(arrays[name], [0, 1]).all(), 'invalid grid validity flags')
    require(arrays['original_event_mask'].dtype == np.uint8 and np.isin(arrays['original_event_mask'], [0, 1, 255]).all(),
            'original label must be three-state uint8')
    original = open_run(root, grid['context']['original_source_run_id'], grid['source_refs'], cache)
    source = open_run(root, grid['context']['physical_source_run_id'], grid['source_refs'], cache)
    for run in (source, original):
        require(grid['grid']['latitudes'] == run['cube'].latitude.values.tolist() and
                grid['grid']['longitudes'] == run['cube'].longitude.values.tolist(), 'grid coordinates disagree with source')
    if event:
        require(original['manifest']['run_id'] == event['canonical_source_run_id'], 'event original run mismatch')
        mapping = json.loads(original['masks'].attrs['event_number_mapping'])
        labels = [int(n) for n, value in mapping.items() if value == event['canonical_source_event_id']]
        require(len(labels) == 1, 'source event has no unique mask number')
        label_number = labels[0]
    else:
        label_number = None
    require([frame['time_utc'] for frame in grid['frames']] == times, 'frame metadata time mismatch')
    missing, event_cells, failures = [], 0, 0
    for k, (time, frame) in enumerate(zip(times, grid['frames'])):
        available = time in source['time_indexes']
        require(frame['physical_available'] == available, 'physical availability flag mismatch')
        if available:
            source_index = source['time_indexes'][time]
            for name, variable in {**FIELD_NAMES, **THRESHOLD_NAMES}.items():
                dataset = source['thresholds'] if name in THRESHOLD_NAMES else source['cube']
                expected = dataset[variable].values[source_index]
                require(np.array_equal(arrays[name][k], expected, equal_nan=True), 'encoded physical/P95 values differ from source: ' + name)
                if name not in ('wind_valid', 'wave_valid', 'joint_valid'):
                    require(arrays[name].dtype == expected.dtype, 'encoded physical/P95 precision changed: ' + name)
        else:
            missing.append(time)
            for name in ('wind_ms', 'wave_m', *THRESHOLD_NAMES):
                require(np.isnan(arrays[name][k]).all(), 'missing physical frame was filled rather than NaN')
            for name in ('wind_valid', 'wave_valid', 'joint_valid'):
                require(not arrays[name][k].any(), 'missing physical frame is marked valid')
        expected_mask = np.full(shape[1:], 255, dtype=np.uint8)
        label_available = label_number is not None and time in original['time_indexes']
        if label_available:
            idx = original['time_indexes'][time]
            source_mask = original['masks'].event_number.values[idx]
            valid = original['masks'].joint_valid.values[idx] == 1
            expected_mask[valid] = (source_mask[valid] == label_number).astype(np.uint8)
        require(frame['original_label_available'] == label_available and np.array_equal(arrays['original_event_mask'][k], expected_mask),
                'original label packet differs from immutable source label')
        wind, wave, wt, ht = (arrays[name][k] for name in ('wind_ms', 'wave_m', 'wind_P95_ms', 'wave_P95_m'))
        wvalid = (arrays['wind_valid'][k] == 1) & np.isfinite(wind) & np.isfinite(wt)
        hvalid = (arrays['wave_valid'][k] == 1) & np.isfinite(wave) & np.isfinite(ht)
        joint = (arrays['joint_valid'][k] == 1) & wvalid & hvalid & (wind >= wt) & (wave >= ht)
        event_mask = arrays['original_event_mask'][k] == 1
        count, non_joint = int(event_mask.sum()), int((event_mask & ~joint).sum())
        require(not non_joint, 'original event cells fail same-time same-cell joint P95')
        require(frame['event_cell_count'] == (count if label_available else None), 'frame event cell count mismatch')
        require(frame['joint_exceed_cell_count'] == (int(joint.sum()) if available else None), 'joint exceedance count mismatch')
        inside = pd.Timestamp(window[0]) <= pd.Timestamp(time) <= pd.Timestamp(window[1])
        require(frame['in_original_window'] == inside, 'wrong original-window membership')
        if inside:
            event_cells += count
            failures += non_joint
    require(grid['context']['missing_times_utc'] == missing and grid['context']['complete'] == (not missing), 'missing context inventory mismatch')
    require(grid['original_event_joint_check']['cell_time_count'] == event_cells and
            grid['original_event_joint_check']['non_joint_cell_time_count'] == failures, 'aggregate joint check mismatch')
    return {'frame_count': len(times), 'missing_frame_count': len(missing), 'original_event_cell_times': event_cells,
            'original': original}


def check_track(track, old_task, event, original):
    require(track['task_id'] == old_task['task_id'] and track['task_fingerprint'] == old_task['task_fingerprint'],
            'track parent task identity mismatch')
    require(not track['causal_attribution'] and not track['excludes_typhoon'], 'track implies unsupported causal/exclusion claim')
    if not event:
        require(track['applicability'] == 'not_evaluated_for_diagnostic_control' and not track['candidates'],
                'control track absence is being interpreted as evaluated evidence')
        return {'candidates': 0, 'nodes': 0, 'missing_nodes': 0, 'supported': 0}
    source_nodes = {int(row['node_id']): row for row in original['nodes'] if row['event_id'] == event['canonical_source_event_id']}
    source_edges = {(int(row['source']), int(row['target'])) for row in original['edges']
                    if int(row['source']) in source_nodes and int(row['target']) in source_nodes}
    candidates = track['candidates']
    expected_storms = old_task['machine_proposal']['typhoon_association']['candidate_storm_ids']
    require(sorted({row['storm_id'] for row in candidates}) == sorted(expected_storms), 'track candidates differ from frozen task')
    total, missing, supported = 0, 0, 0
    latitude, longitude = np.meshgrid(original['cube'].latitude.values, original['cube'].longitude.values, indexing='ij')
    area = 6371.0088 ** 2 * np.deg2rad(.5) * (np.sin(np.deg2rad(latitude + .25)) - np.sin(np.deg2rad(latitude - .25)))
    for candidate in candidates:
        nodes = {node['node_id']: node for node in candidate['nodes']}
        require(set(nodes) == set(source_nodes) and len(nodes) == len(candidate['nodes']), 'track node inventory mismatch')
        total += len(nodes)
        rules = candidate['rules']
        require(rules['radius_km'] == 800 and rules['minimum_component_area_fraction_in_radius'] == .5 and
                rules['minimum_consecutive_associated_nodes_on_directed_path'] == 3 and rules['event_node_step_hours'] == 3,
                'track frozen association rule mismatch')
        for key, node in nodes.items():
            source = source_nodes[key]
            require(node['time_utc'] == source['time_utc'], 'track node time changed')
            cells = original['masks'].component_id.values[int(source['t'])] == key
            coordinates = np.column_stack((latitude[cells], longitude[cells])).tolist()
            require(node['geometry']['cells_lat_lon'] == coordinates, 'track node cells differ from original mask')
            if not node['track_known']:
                missing += 1
                require(node['point'] is None and node['area_fraction_within_radius'] is None and
                        node['minimum_center_distance_km'] is None and not node['associated_node'], 'missing track acquired a position or support')
                continue
            point = node['point']
            require(point and point['status'] in ('exact', 'interpolated'), 'track point lacks valid provenance mode')
            if point['status'] == 'interpolated':
                require(0 < point['source_gap_hours'] <= 6 and 0 < point['interpolation_fraction'] < 1,
                        'track interpolated outside frozen six-hour source bracket')
            a, b = np.deg2rad(latitude[cells]), np.deg2rad(longitude[cells])
            c, d = np.deg2rad([point['latitude'], point['longitude']])
            hav = np.sin((a-c)/2)**2 + np.cos(a)*np.cos(c)*np.sin((b-d)/2)**2
            distances = 2 * 6371.0088 * np.arcsin(np.sqrt(np.clip(hav, 0, 1)))
            fraction = float(area[cells][distances <= 800].sum() / area[cells].sum())
            np.testing.assert_allclose(fraction, node['area_fraction_within_radius'], rtol=1e-11, atol=1e-11)
            np.testing.assert_allclose(float(distances.min()), node['minimum_center_distance_km'], rtol=1e-11, atol=1e-8)
            require(node['associated_node'] == (fraction >= .5), 'track area rule mismatch')
        witness = candidate['support_witness']
        path = witness['node_ids']
        require(len(path) == len(set(path)) and all(key in nodes and nodes[key]['associated_node'] and nodes[key]['track_known'] for key in path),
                'support witness uses missing/nonassociated/duplicated nodes')
        expected_edges = [{'source': a, 'target': b} for a, b in zip(path, path[1:])]
        require(witness['edges'] == expected_edges and candidate['support_graph_edges'] == expected_edges and
                candidate['support_graph_node_ids'] == path, 'support graph differs from witness')
        for a, b in zip(path, path[1:]):
            require((a, b) in source_edges and hours(nodes[a]['time_utc'], nodes[b]['time_utc']) == 3,
                    'support witness crosses nonexistent edge or skipped time')
        lengths = {}
        for key in sorted(nodes, key=lambda k: (pd.Timestamp(nodes[k]['time_utc']), str(k))):
            node = nodes[key]
            if node['associated_node'] and node['track_known']:
                parents = [a for a, b in source_edges if b == key and a in lengths]
                lengths[key] = 1 + max([lengths[a] for a in parents] or [0])
        maximum = max(lengths.values(), default=0)
        require(len(path) == candidate['max_associated_path_nodes'] == maximum, 'support length combines branches or is not longest')
        require(witness['times_utc'] == [nodes[key]['time_utc'] for key in path] and
                witness['first_to_last_hours'] == (3 * (len(path)-1) if path else 0), 'support witness timing mismatch')
        require(witness['meets_support_rule'] == (len(path) >= 3), 'support witness minimum duration mismatch')
        require((candidate['status'] == 'supported') == (len(path) >= 3), 'candidate support status mismatch')
        supported += candidate['status'] == 'supported'
    return {'candidates': len(candidates), 'nodes': total, 'missing_nodes': missing, 'supported': supported}


def check(entry=None, *, expect_empty=False, root=ROOT):
    root = Path(root).resolve()
    data = SupplementData(entry) if entry else load_supplement(root)
    data.assert_sources(root)
    inputs = data.json('inputs.json')
    require(inputs['parent_manifest_ref'] == data.manifest['identity']['parent_manifest_ref'], 'parent ref is not bound to release identity')
    parent = EvaluationData(checked(root, inputs['parent_manifest_ref'])).assert_sources(root)
    require(parent.manifest['run_id'] == PARENT_RUN_ID, 'unexpected first-round frozen parent')
    require(load_evaluation(root).manifest['run_id'] == parent.manifest['run_id'], 'main evaluation pointer moved from the first-round parent')
    old_tasks = parent.json('reference/validation.json')['tasks']
    old_map = {task['task_id']: task for task in old_tasks}
    unresolved = {task['task_id'] for task in old_tasks if task['human_label']['decision'] in ('needs_revision', 'insufficient_data')}
    require(len(old_tasks) == 38 and len(unresolved) == 25, 'unexpected first-round review inventory')
    old_labels = parent.json('reference/human_labels.json')
    require(len(old_labels) == 38 and data.json('reference/prior_human_labels.json') == old_labels, 'old human labels modified or omitted')
    tasks = data.json('reference/tasks.json')
    require(len(tasks) == 25 and {task['task_id'] for task in tasks} == unresolved, 'supplement is not exactly the 25 unresolved tasks')
    index = data.json('evidence_index.json')
    require(set(index) == unresolved, 'evidence index task inventory mismatch')
    labels = data.json('reference/human_labels.json')
    validation = validate_human_labels(tasks, labels)
    require(not validation['rejected'] and validation == data.json('reference/validation.json'), 'human validation is not reproducible')
    if expect_empty:
        require(not labels and validation['summary']['pending_task_count'] == 25, 'expected 25 pending tasks without new human approval')
    if labels:
        origin_ref = inputs.get('human_export_origin_ref')
        require(origin_ref, 'new human labels have no frozen export origin')
        origin = SupplementData(checked(root, origin_ref)).assert_sources(root)
        require(origin.json('inputs.json')['parent_manifest_ref'] == inputs['parent_manifest_ref'], 'human origin belongs to another parent')
        require(not validate_human_labels(origin.json('reference/tasks.json'), labels)['rejected'], 'new labels fail declared origin validation')
    all_sources = {ref['path']: ref['sha256'] for ref in inputs['source_refs']}
    cache, statistics = {}, []
    catalog = read_json(checked(root, parent.json('inputs.json')['snapshot']['catalog_ref']))
    events = {event['catalog_id']: event for event in catalog['events']}
    protocol = data.json('protocol.json')
    for task in tasks:
        key, prior = task['task_id'], old_map[task['task_id']]
        require(task['task_fingerprint'] == task_fingerprint(task) and task['source_task_fingerprint'] == prior['task_fingerprint'],
                'supplement task fingerprint does not bind prior task')
        require(task['prior_human_label'] == prior['human_label'] and task['human_label']['status'] == 'pending',
                'prior opinion changed or is reused as new task approval')
        expected_applicability = {name: True for name in ('timing', 'footprint', 'typhoon_support', 'event_type')}
        if task.get('control_id') in protocol['control_applicability']:
            definition = protocol['control_applicability'][task['control_id']]
            expected_applicability = {name: definition[name] for name in expected_applicability}
        require(task['field_applicability'] == expected_applicability, 'task NA permissions disagree with frozen protocol')
        evidence_ref = index[key]
        require(task['machine_proposal']['supplemental_evidence'] == evidence_ref, 'task fingerprint does not bind evidence index')
        evidence_path = data.path(evidence_ref['script_path'])
        require(digest(evidence_path) == evidence_ref['sha256'], 'task evidence hash mismatch')
        packet = parse_evidence_script(evidence_path.read_text(encoding='utf-8'), key)
        for component in packet.values():
            for ref in component['source_refs']:
                require(all_sources.get(ref['path']) == ref['sha256'], 'packet uses an unbound source')
        event = events.get(task.get('catalog_id'))
        grid_result = check_grid(packet['grid'], prior, event, root, cache)
        track_result = check_track(packet['track'], prior, event, grid_result.pop('original'))
        statistics.append({'task_id': key, **grid_result, **track_result})
    receipt = data.json('receipt.json')
    require(not receipt['independent_scoring_enabled'] and not receipt['full_event_reference_available'] and
            receipt['old_human_labels_modified'] is False and validation['summary']['eligible_independent_scoring_count'] == 0,
            'supplement unexpectedly grants full-event or independent scoring')
    return {'status': 'passed', 'run_id': data.manifest['run_id'], 'parent_run_id': parent.manifest['run_id'],
            'original_human_labels_preserved': 38, 'selected_unresolved_tasks': len(tasks),
            'new_human_summary': validation['summary'], 'release_file_count': len(data.manifest['files']),
            'frame_count': sum(row['frame_count'] for row in statistics),
            'missing_physical_frames': sum(row['missing_frame_count'] for row in statistics),
            'original_event_cell_times_checked': sum(row['original_event_cell_times'] for row in statistics),
            'candidate_count': sum(row['candidates'] for row in statistics),
            'candidate_node_count': sum(row['nodes'] for row in statistics),
            'missing_track_node_count': sum(row['missing_nodes'] for row in statistics),
            'supported_candidates': sum(row['supported'] for row in statistics),
            'same_grid_source_physical_and_P95_roundtrip': 'exact_values_and_float_dtype',
            'original_event_same_cell_joint_P95': 'passed', 'real_directed_branch_witnesses': 'passed',
            'JS_executed': False, 'human_labels_written': False, 'independent_scoring_enabled': False,
            'tasks': statistics}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--entry', help='explicit supplement manifest; defaults to independent supplement pointer')
    parser.add_argument('--expect-empty', action='store_true', help='require zero new labels and all 25 pending')
    args = parser.parse_args()
    print(json.dumps(check(args.entry, expect_empty=args.expect_empty), ensure_ascii=False, indent=2, allow_nan=False))
