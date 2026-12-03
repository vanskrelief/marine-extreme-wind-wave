"""P4-02 同刻台风距离、面积覆盖与真实分支见证；不产生人工标签。

仅重读父评估包冻结的 bounded_interpolation 证据。原节点格点、球面面积及
距离独立回算，缺路径点维持未知，候选清单不宣称穷尽，支持不作因果解释。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from src.member_b.evaluation_reader_v1 import EvaluationData
from src.member_b.stage3_handoff_reader import digest, read_json, safe_path


SCHEMA = 'p4-supplement-synchronous-track-evidence-v1.0'
EARTH_RADIUS_KM = 6371.0088


def _time(value):
    stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('Track evidence time must explicitly specify UTC')
    return stamp.astimezone(timezone.utc)


def _utc(value):
    stamp = pd.Timestamp(value)
    stamp = stamp.tz_localize('UTC') if stamp.tzinfo is None else stamp.tz_convert('UTC')
    return stamp.isoformat().replace('+00:00', 'Z')


def _hours(left, right):
    return (_time(right) - _time(left)).total_seconds() / 3600


def _checked(root, ref):
    path = safe_path(root, ref['path'])
    if not path.is_file() or digest(path) != ref['sha256']:
        raise ValueError('Synchronous track evidence source missing or changed: ' + ref['path'])
    return path


def _ref(root, path):
    path = Path(path).resolve()
    return {'path': path.relative_to(root).as_posix(), 'sha256': digest(path)}


def _unique_refs(refs):
    result = {}
    for ref in refs:
        if ref['path'] in result and result[ref['path']] != ref['sha256']:
            raise ValueError('Conflicting track source hashes')
        result[ref['path']] = ref['sha256']
    return [{'path': path, 'sha256': sha} for path, sha in sorted(result.items())]


def _grid(ds):
    latitude, longitude = ds.latitude.values, ds.longitude.values
    if (len(latitude) < 2 or len(longitude) < 2 or
            not np.allclose(np.abs(np.diff(latitude)), .5, rtol=0, atol=1e-12) or
            not np.allclose(np.abs(np.diff(longitude)), .5, rtol=0, atol=1e-12)):
        raise ValueError('Frozen historical grid must be the original half-degree grid')
    lat, lon = np.meshgrid(latitude, longitude, indexing='ij')
    area = EARTH_RADIUS_KM ** 2 * np.deg2rad(.5) * (
        np.sin(np.deg2rad(lat + .25)) - np.sin(np.deg2rad(lat - .25)))
    return lat, lon, area


def _distances(lat, lon, point):
    a, b = np.deg2rad(lat), np.deg2rad(lon)
    c, d = np.deg2rad([point['latitude'], point['longitude']])
    hav = np.sin((a - c) / 2) ** 2 + np.cos(a) * np.cos(c) * np.sin((b - d) / 2) ** 2
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(np.clip(hav, 0, 1)))


def _witness(nodes, edges, *, required_nodes=3, node_step_hours=3):
    """独立 DAG 动态规划：每个状态只有一条路径，不累计平行分支。"""
    by_id = {node['node_id']: node for node in nodes}
    if len(by_id) != len(nodes):
        raise ValueError('Duplicate witness node')
    predecessors = {key: [] for key in by_id}
    for edge in edges:
        source, target = edge['source'], edge['target']
        if source not in by_id or target not in by_id:
            raise ValueError('Witness edge has an unknown node')
        if _hours(by_id[source]['time_utc'], by_id[target]['time_utc']) != node_step_hours:
            raise ValueError('Witness edges must be exactly one original three-hour step')
        predecessors[target].append(source)
    paths = {}
    ordered = sorted(by_id, key=lambda key: (_time(by_id[key]['time_utc']), str(key)))

    def rank(path):
        return (len(path), _hours(by_id[path[0]]['time_utc'], by_id[path[-1]]['time_utc']),
                tuple(str(key) for key in path))

    for key in ordered:
        node = by_id[key]
        if not (node['track_known'] and node['associated_node']):
            continue
        options = [[key]] + [paths[parent] + [key] for parent in predecessors[key] if parent in paths]
        paths[key] = max(options, key=rank)
    best = max(paths.values(), key=rank) if paths else []
    times = [by_id[key]['time_utc'] for key in best]
    return {'node_ids': best, 'times_utc': times,
            'edges': [{'source': source, 'target': target} for source, target in zip(best, best[1:])],
            'first_to_last_hours': _hours(times[0], times[-1]) if times else 0.0,
            'required_nodes': required_nodes, 'node_step_hours': node_step_hours,
            'meets_support_rule': len(best) >= required_nodes}, {key: len(path) for key, path in paths.items()}


def _load_case(root, case):
    folder = safe_path(root, case['run_directory'])
    manifest_path = _checked(root, {'path': (folder / 'manifest.json').relative_to(root).as_posix(),
                                    'sha256': case['run_manifest_sha256']})
    manifest = read_json(manifest_path)
    if manifest.get('status') != 'complete' or manifest['run_id'] != case['run_id']:
        raise ValueError('Historical source run identity mismatch')
    paths = {}
    for name in ('region/event_masks.nc', 'region/nodes.csv', 'region/edges.csv'):
        path = safe_path(folder, name)
        _checked(root, {'path': path.relative_to(root).as_posix(), 'sha256': manifest['artifacts'][name]})
        paths[name] = path
    with xr.open_dataset(paths['region/event_masks.nc'], engine='h5netcdf') as opened:
        ds = opened.load()
    nodes = pd.read_csv(paths['region/nodes.csv']).to_dict('records')
    edges = pd.read_csv(paths['region/edges.csv']).to_dict('records')
    for node in nodes:
        node['node_id'], node['t'] = int(node['node_id']), int(node['t'])
        if _utc(ds.valid_time.values[node['t']]) != node['time_utc']:
            raise ValueError('Original node time and mask time disagree')
        node['cells'] = np.flatnonzero(ds.component_id.values[node['t']].ravel() == node['node_id'])
        if not len(node['cells']):
            raise ValueError('Original node has no component mask')
    for edge in edges:
        edge['source'], edge['target'] = int(edge['source']), int(edge['target'])
    return ds, nodes, edges, [_ref(root, manifest_path), *[_ref(root, p) for p in paths.values()]]


def _candidate(root, link, source_nodes, source_edges, grid):
    rules = link['rules']
    radius = rules['radius_km']
    minimum = rules['minimum_component_area_fraction_in_radius']
    required = rules['minimum_consecutive_associated_nodes_on_directed_path']
    step = rules['event_node_step_hours']
    if radius != 800 or minimum != .5 or required != 3 or step != 3:
        raise ValueError('This supplement requires the frozen P4-01 800km/50%/3-node rules')
    lat, lon, area = (value.ravel() for value in grid)
    by_id = {row['node_id']: row for row in source_nodes}
    if {row['node_id'] for row in link['node_evidence']} != set(by_id):
        raise ValueError('Association nodes and original event nodes disagree')
    nodes, refs = [], []
    for evidence in link['node_evidence']:
        node = by_id[evidence['node_id']]
        if node['time_utc'] != evidence['time_utc']:
            raise ValueError('Association time does not match original node')
        cells = node['cells']
        point = deepcopy(evidence['point'])
        known = bool(evidence['track_known'])
        if known:
            if point is None or point['status'] not in ('exact', 'interpolated'):
                raise ValueError('Known track requires an exact or bounded interpolated point')
            if point['status'] == 'interpolated' and not (
                    0 < point['source_gap_hours'] <= rules['maximum_source_gap_hours'] and
                    0 < point['interpolation_fraction'] < 1):
                raise ValueError('Track interpolation is outside its permitted source bracket')
            if not (-90 <= point['latitude'] <= 90 and -180 <= point['longitude'] <= 360):
                raise ValueError('Track coordinate is outside valid range')
            distance = _distances(lat[cells], lon[cells], point)
            fraction = float(area[cells][distance <= radius].sum() / area[cells].sum())
            minimum_distance = float(distance.min())
            associated = fraction >= minimum
            np.testing.assert_allclose(fraction, evidence['area_fraction_within_radius'], rtol=1e-11, atol=1e-11)
            np.testing.assert_allclose(minimum_distance, evidence['minimum_center_distance_km'], rtol=1e-11, atol=1e-8)
            for source in point.get('source_point_refs', []):
                ref = {'path': source['source_path'], 'sha256': source['source_sha256']}
                _checked(root, ref)
                refs.append(ref)
        else:
            if point is not None or evidence['area_fraction_within_radius'] is not None or evidence['minimum_center_distance_km'] is not None:
                raise ValueError('Missing track cannot retain a position or numeric distance/coverage')
            fraction, minimum_distance, associated = None, None, False
        if bool(evidence['associated_node']) != associated:
            raise ValueError('Recomputed node support differs from frozen evidence')
        np.testing.assert_allclose(float(area[cells].sum()), evidence['object_area_km2'], rtol=1e-11, atol=1e-8)
        if len(cells) != evidence['cell_count']:
            raise ValueError('Reconstructed original node cell count differs')
        nodes.append({'node_id': node['node_id'], 'time_utc': node['time_utc'], 'point': point,
                      'track_known': known, 'missing_reason': evidence['missing_reason'],
                      'track_status': evidence['track_status'], 'cell_count': len(cells),
                      'object_area_km2': float(area[cells].sum()), 'area_fraction_within_radius': fraction,
                      'associated_node': bool(associated), 'minimum_center_distance_km': minimum_distance,
                      'geometry': {'cells_lat_lon': [[float(lat[k]), float(lon[k])] for k in cells]}})
    nodes.sort(key=lambda row: (_time(row['time_utc']), str(row['node_id'])))
    witness, lengths = _witness(nodes, source_edges, required_nodes=required, node_step_hours=step)
    if (witness['node_ids'] != link['support_graph_node_ids'] or witness['edges'] != link['support_graph_edges'] or
            witness['node_ids'] != link['support_node_ids'] or len(witness['node_ids']) != link['max_associated_path_nodes']):
        raise ValueError('Recomputed directed support witness differs from frozen bounded evidence')
    np.testing.assert_allclose(witness['first_to_last_hours'], link['support_duration_hours'])
    for row in nodes:
        row['associated_path_nodes_to_this_node'] = lengths.get(row['node_id'], 0)
    per_time = []
    for stamp in sorted({row['time_utc'] for row in nodes}, key=_time):
        rows = [row for row in nodes if row['time_utc'] == stamp]
        if any(row['point'] != rows[0]['point'] or row['track_known'] != rows[0]['track_known'] for row in rows):
            raise ValueError('Branches at the same time disagree on the candidate position')
        per_time.append({'time_utc': stamp, 'point': deepcopy(rows[0]['point']), 'track_known': rows[0]['track_known'],
                         'node_ids': [row['node_id'] for row in rows],
                         'associated_node_ids': [row['node_id'] for row in rows if row['associated_node']]})
    known = [row['time_utc'] for row in per_time if row['track_known']]
    missing = [row['time_utc'] for row in per_time if not row['track_known']]
    status = 'supported' if witness['meets_support_rule'] else 'unknown' if missing else 'insufficient_evidence'
    if status != link['association_status'] or known != link['known_times_utc']:
        raise ValueError('Recomputed candidate status or temporal coverage differs')
    return {'storm_id': link['storm_id'], 'name': link.get('storm_name_en') or link.get('storm_name') or link['storm_id'],
            'status': status, 'method': 'bounded_interpolation', 'known_times_utc': known, 'missing_times_utc': missing,
            'known_event_time_count': len(known), 'missing_event_time_count': len(missing), 'event_time_count': len(per_time),
            'nodes': nodes, 'per_time': per_time, 'support_graph_node_ids': witness['node_ids'],
            'support_graph_edges': witness['edges'], 'max_associated_path_nodes': len(witness['node_ids']),
            'support_witness': witness, 'rules': deepcopy(rules), 'candidate_registry_completeness': 'not_asserted',
            'causal_attribution': False, 'excludes_typhoon': False,
            'recalculation': {'node_area_and_distance': 'passed', 'directed_support_path': 'passed',
                              'area_weighting': 'spherical_half_degree_cell_area_not_cell_count'}}, refs


def build_track_evidence(root, parent_bundle, tasks):
    """返回 task_id→packet；输入任务可为25个待补证任务，不改写父包或人工意见。"""
    root = Path(root).resolve()
    bundle = parent_bundle if isinstance(parent_bundle, EvaluationData) else EvaluationData(parent_bundle)
    parent_tasks = {row['task_id']: row for row in bundle.json('reference/tasks.json')}
    links = bundle.json('reference/association_evidence.json')
    association_path = bundle.path('reference/association_evidence.json')
    snapshot = bundle.json('inputs.json')['snapshot']
    catalog_path = _checked(root, snapshot['catalog_ref'])
    catalog = read_json(catalog_path)
    events = {event['catalog_id']: event for event in catalog['events']}
    cases = {case['case_id']: case for case in catalog['cases']}
    base_refs = [_ref(root, bundle.root / 'manifest.json'), _ref(root, association_path), _ref(root, catalog_path)]
    loaded, result = {}, {}
    for task in tasks:
        tid = task['task_id']
        if tid in result or tid not in parent_tasks or task['task_fingerprint'] != parent_tasks[tid]['task_fingerprint']:
            raise ValueError('Unknown, duplicated or changed parent reference task')
        packet = {'schema_version': SCHEMA, 'task_id': tid, 'task_fingerprint': task['task_fingerprint'],
                  'catalog_id': task.get('catalog_id'), 'candidate_registry_completeness': 'not_asserted',
                  'causal_attribution': False, 'excludes_typhoon': False,
                  'scope': 'synchronous_original_node_support_among_supplied_candidates_only',
                  'candidates': [], 'source_refs': deepcopy(base_refs)}
        if task['task_kind'] != 'historical_catalog_reference':
            packet.update(applicability='not_evaluated_for_diagnostic_control',
                          explanation='No track evaluation supplied for this control; this is not evidence of no typhoon.',
                          validation={'status': 'not_applicable'})
            result[tid] = packet
            continue
        packet['applicability'] = 'historical_event_synchronous_track_evidence'
        event = events[task['catalog_id']]
        case_id = event['canonical_case_id']
        if case_id not in loaded:
            loaded[case_id] = _load_case(root, cases[case_id])
        ds, all_nodes, all_edges, refs = loaded[case_id]
        nodes = [node for node in all_nodes if node['event_id'] == event['canonical_source_event_id']]
        node_ids = {node['node_id'] for node in nodes}
        edges = [edge for edge in all_edges if edge['source'] in node_ids and edge['target'] in node_ids]
        candidates = sorted([row for row in links if row['event_id'] == event['catalog_id'] and
                             row['method'] == 'bounded_interpolation'], key=lambda row: (row['storm_id'], row['track_id']))
        packet['source_refs'].extend(refs)
        if len({row['track_id'] for row in candidates}) != len(candidates):
            raise ValueError('Duplicated bounded candidate evidence')
        for link in candidates:
            if (link['source_event_id'] != event['canonical_source_event_id'] or
                    link['source_run_id'] != event['canonical_source_run_id']):
                raise ValueError('Frozen association event source does not match catalog')
            candidate, candidate_refs = _candidate(root, link, nodes, edges, _grid(ds))
            packet['candidates'].append(candidate)
            packet['source_refs'].extend(candidate_refs)
        expected = task['machine_proposal']['typhoon_association'].get('candidate_storm_ids', [])
        if sorted({row['storm_id'] for row in candidates}) != sorted(expected):
            raise ValueError('Candidate list disagrees with frozen reference task')
        packet['source_refs'] = _unique_refs(packet['source_refs'])
        packet['validation'] = {'status': 'passed', 'candidate_count': len(candidates),
                                'node_evidence_count': sum(len(row['nodes']) for row in packet['candidates']),
                                'original_mask_reconstruction': 'passed', 'frozen_area_distance_roundtrip': 'passed',
                                'original_directed_edges_and_continuous_three_hour_witness': 'passed',
                                'same_time_branch_nodes_summed': False, 'missing_positions_extrapolated': False}
        result[tid] = packet
    return result
