"""Read-only, run-qualified evidence for targeted P4-02 human review.

Spatial and temporal revisions remain separate review groups. Published masks,
thresholds and actual directed track witnesses are displayed without redetection,
new interpolation, human decisions, or changes to any active pointer.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from src.member_b.stage3_handoff_reader import canonical_id, digest
from src.member_d.p4_supplement_grid_v1 import encode_field
from src.member_d.p4_supplement_tracks_v1 import _candidate, _grid


SCHEMA = 'p4-targeted-review-data-v1.0'
SPATIAL_RUN = 'bb429c6b7f3ab3f64118971b856cd50d60707b329b8f48fe194260c09cafedfe'
TEMPORAL_RUN = 'fd1a33adea780ed3a9aa969dfb252ec659c19ee6061cd3f9315b4c52a105fd59'
FIELDS = {'wind_ms': 'u10_speed', 'wave_m': 'hs', 'wind_P95_ms': 'wind_threshold_ms',
          'wave_P95_m': 'hs_threshold_m', 'wind_valid': 'wind_valid',
          'wave_valid': 'wave_valid', 'joint_valid': 'joint_valid'}
FLAGS = ('left_time_censored', 'right_time_censored', 'spatial_boundary_touched')
METRIC_FIELDS = ('event_id', 'rule_version', 'start_utc', 'end_utc', 'sampled_span_hours',
                 'time_count', 'node_count', 'max_path_nodes', 'wind_peak', 'wave_peak',
                 'wind_peak_time_utc', 'wave_peak_time_utc', 'maximum_instant_area_km2',
                 'union_area_km2', *FLAGS)


def need(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'),
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError('nonfinite JSON: '+value)))


def utc(value):
    stamp = pd.Timestamp(value)
    stamp = stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')
    return stamp.isoformat().replace('+00:00', 'Z')


def inside(root, value):
    root = Path(root).resolve()
    path = Path(value)
    path = path if path.is_absolute() else root/path
    need(not path.is_symlink(), 'symlink evidence source')
    path = path.resolve()
    need(path.is_relative_to(root), 'source outside workspace')
    return path


def ref(root, path):
    path = inside(root, path)
    return {'path': path.relative_to(Path(root).resolve()).as_posix(), 'sha256': digest(path)}


def checked(root, source):
    path = inside(root, source['path'])
    need(path.is_file() and digest(path) == source['sha256'], 'targeted evidence source changed: '+source['path'])
    return path


def _refs_in(value):
    if isinstance(value, dict):
        if isinstance(value.get('path'), str) and isinstance(value.get('sha256'), str):
            yield {'path': value['path'], 'sha256': value['sha256']}
        elif isinstance(value.get('source_path'), str) and isinstance(value.get('source_sha256'), str):
            yield {'path': value['source_path'], 'sha256': value['source_sha256']}
        for child in value.values():
            yield from _refs_in(child)
    elif isinstance(value, list):
        for child in value:
            yield from _refs_in(child)


def _package(root, manifest_path, schema, expected_run):
    path = inside(root, manifest_path)
    manifest = read(path)
    need(manifest.get('schema_version') == schema and manifest.get('status') == 'complete' and
         manifest.get('run_id') == expected_run == canonical_id(manifest['identity']), 'unexpected targeted parent identity')
    need(manifest['files'] == manifest['identity']['payload_sha256'], 'targeted parent inventory identity differs')
    def payload(name):
        member = inside(path.parent, name)
        need(name in manifest['files'] and digest(member) == manifest['files'][name], 'targeted parent payload changed: '+name)
        return member
    return path, manifest, payload


def dataset_from_run(run):
    """Preserve original precision/NaN and validity; no scalar or spatial interpolation."""
    cube, thresholds, masks = run['cube'], run['thresholds'], run['masks']
    shape = tuple(cube.sizes[name] for name in ('valid_time', 'latitude', 'longitude'))
    for other in (thresholds, masks):
        for coord in ('valid_time', 'latitude', 'longitude'):
            need(np.array_equal(cube[coord].values, other[coord].values), 'run physical/threshold/mask coordinates differ')
    times = [utc(value) for value in cube.valid_time.values]
    need(len(times) > 1 and all(pd.Timestamp(b)-pd.Timestamp(a) == pd.Timedelta(hours=3)
                              for a, b in zip(times, times[1:])), 'non-contiguous three-hour source times')
    for name in ('latitude', 'longitude'):
        values = cube[name].values
        need(len(values) > 1 and np.isfinite(values).all() and
             (np.allclose(np.diff(values), .5, rtol=0, atol=1e-12) or
              np.allclose(np.diff(values), -.5, rtol=0, atol=1e-12)), 'source is not an exact half-degree grid')
    arrays = {}
    for field, source_name in FIELDS.items():
        owner = thresholds if field in ('wind_P95_ms', 'wave_P95_m') else cube
        array = owner[source_name].transpose('valid_time', 'latitude', 'longitude').values
        need(array.shape == shape, 'source field shape differs')
        if field.endswith('_valid'):
            need(np.isin(array, [0, 1]).all(), 'validity source is not binary')
            array = array.astype(np.uint8)
        else:
            need(array.dtype.kind == 'f' and array.dtype.itemsize in (4, 8), 'physical source precision unsupported')
        arrays[field] = encode_field(array)
    need(np.array_equal(cube.joint_valid.values, masks.joint_valid.values), 'physical and published mask validity differ')
    return {'latitudes': [float(value) for value in cube.latitude.values],
            'longitudes': [float(value) for value in cube.longitude.values], 'times_utc': times,
            'encoded_fields': arrays, 'source_run_id': run['run_id'], 'manifest_ref': deepcopy(run['manifest_ref']),
            'missing_values_policy': 'source_NaN_and_validity_preserved_no_interpolation_or_zero_filling'}


def event_mask(run, source_event_id):
    masks = run['masks']
    mapping = json.loads(masks.attrs['event_number_mapping'])
    numbers = [int(key) for key, value in mapping.items() if value == source_event_id]
    need(len(numbers) == 1, 'source event does not have exactly one published mask')
    valid = masks.joint_valid.values == 1
    selected = masks.event_number.values == numbers[0]
    need(not (selected & ~valid).any() and selected.any(), 'event mask is empty or includes invalid cells')
    result = np.full(selected.shape, 255, dtype=np.uint8)
    result[valid] = selected[valid].astype(np.uint8)
    return result


def _open_run(root, manifest_ref):
    path = checked(root, manifest_ref)
    manifest = read(path)
    need(manifest.get('status') == 'complete' and isinstance(manifest.get('artifacts'), dict), 'incomplete source event run')
    names = ('config.json', 'thresholds.nc', 'region/event_masks.nc', 'region/events.json',
             'region/nodes.csv', 'region/edges.csv')
    refs = [deepcopy(manifest_ref)]
    paths = {}
    for name in names:
        paths[name] = inside(path.parent, name)
        need(digest(paths[name]) == manifest['artifacts'][name], 'source event payload changed: '+name)
        refs.append(ref(root, paths[name]))
    config = read(paths['config.json'])
    cube_ref = {'path': config['input'], 'sha256': manifest['sources']['input']['sha256']}
    cube_path = checked(root, cube_ref); refs.append(cube_ref)
    result = {'run_id': manifest['run_id'], 'manifest_ref': deepcopy(manifest_ref), 'source_refs': refs,
              'events': read(paths['region/events.json'])}
    for key, file in (('cube', cube_path), ('thresholds', paths['thresholds.nc']), ('masks', paths['region/event_masks.nc'])):
        with xr.open_dataset(file, engine='h5netcdf') as opened:
            result[key] = opened.load()
    result['nodes'] = pd.read_csv(paths['region/nodes.csv']).to_dict('records')
    result['edges'] = pd.read_csv(paths['region/edges.csv']).to_dict('records')
    for node in result['nodes']:
        node['node_id'], node['t'] = int(node['node_id']), int(node['t'])
        need(utc(result['masks'].valid_time.values[node['t']]) == node['time_utc'], 'source node time differs from mask')
        node['cells'] = np.flatnonzero(result['masks'].component_id.values[node['t']].ravel() == node['node_id'])
        need(len(node['cells']) == int(node['cell_count']), 'source component cells differ from node inventory')
    for edge in result['edges']:
        edge['source'], edge['target'] = int(edge['source']), int(edge['target'])
    return result


def track_for(root, run, source_event_id, association_mapping, links):
    """Exact run/event binding before independent circle, area and DAG witness checks."""
    mapping = association_mapping
    need(mapping['source_event_id'] == source_event_id and mapping['source_run_id'] == run['run_id'],
         'association mapping belongs to another source run/event')
    if 'source_run_manifest_ref' in mapping:
        need(mapping['source_run_manifest_ref'] == run['manifest_ref'], 'association manifest belongs to another source run')
    association_id = mapping.get('association_event_id', mapping['event_id'])
    selected_links = [link for link in links if link['event_id'] == association_id and link['method'] == 'bounded_interpolation']
    need(bool(selected_links), 'selected source event lacks bounded candidate evidence')
    need(len({link['track_id'] for link in selected_links}) == len(selected_links), 'duplicate bounded candidate link')
    nodes = [node for node in run['nodes'] if node['event_id'] == source_event_id]
    node_ids = {node['node_id'] for node in nodes}
    need(bool(node_ids), 'selected event has no graph nodes')
    edges = [edge for edge in run['edges'] if edge['source'] in node_ids and edge['target'] in node_ids]
    refs, candidates = [], []
    for link in sorted(selected_links, key=lambda row: (row['storm_id'], row['track_id'])):
        if 'source_event_id' in link:
            need(link['source_event_id'] == source_event_id and link['source_run_id'] == run['run_id'], 'candidate belongs to another source run/event')
        candidate, candidate_refs = _candidate(root, link, nodes, edges, _grid(run['masks']))
        candidates.append(candidate); refs.extend(candidate_refs)
        for source in _refs_in(link):
            checked(root, source); refs.append(source)
    return {'candidates': candidates, 'candidate_registry_complete': False, 'causal_attribution': False,
            'excludes_typhoon': False, 'missing_positions_extrapolated': False,
            'parallel_branches_combined': False, 'source_run_id': run['run_id'],
            'source_event_id': source_event_id, 'source_refs': _unique_refs(refs)}, refs


def _unique_refs(refs):
    result = {}
    for source in refs:
        name = source['path']
        need(name not in result or result[name] == source, 'conflicting source hashes')
        result[name] = deepcopy(source)
    return sorted(result.values(), key=lambda row: row['path'])


def build_data(root, spatial_manifest, temporal_manifest):
    root = Path(root).resolve()
    sp_path, sp_manifest, sp_payload = _package(root, spatial_manifest, 'p4-spatial-boundary-evidence-release-v1.0', SPATIAL_RUN)
    tp_path, tp_manifest, tp_payload = _package(root, temporal_manifest, 'p4-boundary-evidence-release-v1.0', TEMPORAL_RUN)
    refs = [ref(root, sp_path), ref(root, tp_path)]
    def load(path):
        refs.append(ref(root, path)); return read(path)
    spatial, temporal = load(sp_payload('review_items.json')), load(tp_payload('review_items.json'))
    inputs = load(sp_payload('inputs.json'))
    catalog = load(checked(root, inputs['input_refs']['catalog']))
    cases = {row['case_id']: row for row in catalog['cases']}
    catalog_events = {row['catalog_id']: row for row in catalog['events']}
    original_context = load(sp_payload('reference_context.json'))
    original_by_catalog = {row['catalog_id']: row for row in original_context['records'] if row.get('catalog_id')}
    evaluation_ref = inputs['parent_manifest_refs']['evaluation']
    evaluation_path = checked(root, evaluation_ref); refs.append(evaluation_ref)
    evaluation = read(evaluation_path)
    old_links_path = evaluation_path.parent/'reference/association_evidence.json'
    need(digest(old_links_path) == evaluation['files']['reference/association_evidence.json'], 'original bounded association payload changed')
    old_links = load(old_links_path)
    time_association = load(tp_payload('association.json'))
    new_time_cases = {row['case_id']: row for row in time_association['cases']}
    cache, datasets, groups, tasks = {}, {}, [], []

    def open_run(source):
        key = source['path'], source['sha256']
        if key not in cache:
            run = _open_run(root, source)
            data_id = 'DATA-'+source['sha256'][:24]
            dataset = dataset_from_run(run)
            dataset['dataset_fingerprint'] = canonical_id(dataset)
            datasets[data_id] = dataset
            run['dataset_id'] = data_id
            cache[key] = run
            refs.extend(run['source_refs'])
        return cache[key]

    def add_view(group, qualified, label, mapping, links, target):
        manifest_ref = qualified.get('source_run_manifest_ref', qualified.get('manifest_ref'))
        run = open_run(manifest_ref)
        event_id = qualified['source_event_id']
        need(qualified.get('source_run_id', run['run_id']) == run['run_id'], 'qualified source run differs')
        events = [row for row in run['events'] if row['event_id'] == event_id]
        need(len(events) == 1, 'selected event is missing or duplicated in actual run')
        event = {key: deepcopy(events[0][key]) for key in METRIC_FIELDS if key in events[0]}
        mask = event_mask(run, event_id)
        positions = np.flatnonzero((mask == 1).any(axis=(1, 2)))
        observed = {'start_utc': utc(run['masks'].valid_time.values[positions[0]]),
                    'end_utc': utc(run['masks'].valid_time.values[positions[-1]])}
        need(observed == {key: event[key] for key in observed}, 'actual event bounds differ from published mask')
        track, track_refs = track_for(root, run, event_id, mapping, links)
        refs.extend(track_refs)
        view_id = 'VIEW-'+canonical_id({'group_id': group['group_id'], 'run': manifest_ref, 'event': event_id})[:24]
        view = {'view_id': view_id, 'label': label, 'dataset_id': run['dataset_id'], 'source_event_id': event_id,
                'source_run_id': run['run_id'], 'manifest_ref': deepcopy(manifest_ref), 'metrics': event,
                'mask': encode_field(mask), 'track': track, 'is_review_target': target,
                'observed_window': observed, 'boundary_flags': [flag for flag in FLAGS if event.get(flag)]}
        group['views'].append(view)
        if target:
            fingerprint = canonical_id({'group_evidence_fingerprint': group['evidence_fingerprint'],
                'view_id': view_id, 'source_event_id': event_id, 'source_run_id': run['run_id'],
                'manifest_ref': manifest_ref, 'dataset_fingerprint': datasets[run['dataset_id']]['dataset_fingerprint'],
                'mask': canonical_id(view['mask']), 'track': canonical_id(track), 'observed_window': observed})
            task_id = 'TGT-'+fingerprint[:24]
            task = {'task_id': task_id, 'group_id': group['group_id'],
                'view_id': view_id, 'source_event_id': event_id, 'source_run_id': run['run_id'],
                'manifest_ref': deepcopy(manifest_ref), 'observed_window': observed,
                'boundary_flags': deepcopy(view['boundary_flags']), 'human_label': None,
                'evidence_fingerprint': fingerprint, 'group_evidence_fingerprint': group['evidence_fingerprint'],
                'reference_scope': 'observed_window', 'independent_scoring_enabled': False}
            task['task_fingerprint'] = canonical_id(task)
            tasks.append(task)
            group['review_task_ids'].append(task_id)
        return view

    def group_for(row, kind, case_id, title, explanation):
        need(row.get('new_human_label') is None and not row.get('human_reference_transferred'), 'new reference already contains a human conclusion')
        return {'group_id': row['review_item_id'], 'kind': kind, 'title': title, 'case_id': case_id,
                'catalog_id': row['evidence'].get('catalog_id'),
                'evidence_fingerprint': row['evidence_fingerprint'],
                'old_human_context': deepcopy(row.get('original_raw_latest_human')),
                'original_observed_window': deepcopy(row.get('original_observed_window')),
                'explanation': explanation, 'views': [], 'review_task_ids': [], 'connection_review_required': False,
                'human_reference_transferred': False, 'full_lifetime_verified': False,
                'time_and_space_extensions_combined': False}

    for row in spatial['items']:
        evidence = row['evidence']; case_id = evidence['base_case_id']
        source_id = evidence['arms']['A'][0]['source_event_id']
        group = group_for(row, 'spatial', case_id, source_id+' · 空间外扩',
            'A→B对照原域资料刷新，B→C对照同资料空间外扩。仅判读所选新事件的已观测窗口；原意见不自动沿用。')
        group['connection_review_required'] = len(evidence['arms']['C']) > 1
        if group['connection_review_required']:
            group['explanation'] += ' 原事件在扩域后对应两个连接组；请分别核对，物理身份可保留不能确定，不因同一台风或编号相似就合并。'
        for arm in ('A', 'B', 'C'):
            section = evidence['association'][arm]
            for qualified in evidence['arms'][arm]:
                mapping = next(value for value in section['mapping'] if value['source_event_id'] == qualified['source_event_id'])
                label = {'A': 'A 旧资料原域', 'B': 'B 新资料原域', 'C': 'C 新资料扩域'}[arm]+' · '+qualified['source_event_id'].split('-')[-1]
                add_view(group, qualified, label, mapping, section['links'], arm == 'C')
        groups.append(group)
    for row in spatial['new_family_review_items']:
        evidence = row['evidence']; qualified = evidence['event']; section = evidence['association']
        group = group_for(row, 'spatial', evidence['base_case_id'], qualified['source_event_id']+' · 新纳入事件',
            '该扩域事件与原域已发布事件没有格点时次交集；没有对应A/B事件，不表示原域没有其它超阈格点。只作开发诊断，不赋予独立过程身份。')
        mapping = next(value for value in section['mapping'] if value['source_event_id'] == qualified['source_event_id'])
        add_view(group, qualified, 'C 新资料扩域 · 新纳入事件', mapping, section['links'], True)
        groups.append(group)
    for row in temporal['items']:
        evidence = row['evidence']; original = catalog_events[evidence['catalog_id']]
        case_id = original['canonical_case_id']; case = cases[case_id]; source_id = original['canonical_source_event_id']
        group = group_for(row, 'temporal', case_id, source_id+' · 时间外扩',
            '固定原研究域，对原触边侧延长时间窗。只判读本次新窗口，不与空间外扩拼成完整时空范围。仍触边时保留截断。')
        qualified = {'source_event_id': source_id, 'source_run_id': original['canonical_source_run_id'],
                     'source_run_manifest_ref': {'path': case['run_directory']+'/manifest.json', 'sha256': case['run_manifest_sha256']}}
        selected_old = [link for link in old_links if link['event_id'] == evidence['catalog_id'] and link['method'] == 'bounded_interpolation']
        mapping = {'event_id': evidence['catalog_id'], 'source_event_id': source_id,
                   'source_run_id': original['canonical_source_run_id'], 'source_run_manifest_ref': qualified['source_run_manifest_ref']}
        add_view(group, qualified, '原时间窗口 · '+source_id.split('-')[-1], mapping, selected_old, False)
        new_case = new_time_cases[case_id]
        for source in evidence['new_source_refs']:
            qualified = {'source_event_id': source['event_id'], 'source_run_manifest_ref': {
                'path': source['run_directory']+'/manifest.json', 'sha256': source['manifest_sha256']}}
            need(qualified['source_run_manifest_ref'] == new_case['source_run_manifest_ref'], 'time association refers to another revised run')
            mapping = next(value for value in new_case['source_event_mapping'] if value['source_event_id'] == source['event_id'])
            add_view(group, qualified, '时间外扩 · '+source['event_id'].split('-')[-1], mapping, new_case['result']['links'], True)
        groups.append(group)
    need(len(groups) == 14 and len(tasks) == 15 and sum(group['kind'] == 'spatial' for group in groups) == 9,
         'targeted scope differs: expected 9 spatial + 5 temporal groups and 15 actual target events')
    need(len({row['group_id'] for row in groups}) == 14 and len({row['task_id'] for row in tasks}) == 15, 'duplicate targeted group/task')
    need(len({(row['manifest_ref']['sha256'], row['source_event_id']) for row in tasks}) == 15, 'target event appears in more than one review task')
    for path in ('src/member_d/targeted_review_data_v1.py', 'src/member_d/p4_supplement_grid_v1.py',
                 'src/member_d/p4_supplement_tracks_v1.py', 'src/member_b/stage3_handoff_reader.py'):
        refs.append(ref(root, root/path))
    return {'schema_version': SCHEMA, 'groups': groups, 'datasets': datasets, 'tasks': tasks,
            'source_refs': _unique_refs(refs), 'human_labels': [], 'old_human_labels_are_readonly_context': True,
            'time_and_space_extensions_combined': False, 'independent_scoring_enabled': False,
            'full_lifetime_verified': False, 'human_reference_transferred': False,
            'parent_manifest_refs': {'spatial': ref(root, sp_path), 'temporal': ref(root, tp_path)},
            'scope_counts': {'spatial_review_groups': 9, 'temporal_review_groups': 5,
                             'actual_new_event_review_tasks': 15, 'independent_process_count_granted': 0}}
