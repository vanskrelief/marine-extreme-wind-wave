"""在冻结原节点上诊断包含率连边，报告短分支吸入风险，不替换生产事件图。"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .stage3_handoff_reader import canonical_id, digest, read_json, safe_path

ROOT = Path(__file__).resolve().parents[2]
CATALOG = 'outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json'
PROTOCOL = 'config/p4_graph_containment_diagnostic_v1.json'
RADIUS_KM = 6371.0088


def reference(root, path):
    path = Path(path).resolve()
    return {'path': path.relative_to(Path(root).resolve()).as_posix(), 'sha256': digest(path)}


def checked(root, source):
    path = safe_path(root, source['path'])
    if digest(path) != source['sha256']:
        raise ValueError('graph diagnostic source hash mismatch: ' + source['path'])
    return path


def distance(lat1, lon1, lat2, lon2):
    a, b, c, d = map(np.deg2rad, (lat1, lon1, lat2, lon2))
    value = np.sin((c-a)/2)**2 + np.cos(a)*np.cos(c)*np.sin((d-b)/2)**2
    return RADIUS_KM * 2 * np.arcsin(np.sqrt(np.clip(value, 0, 1)))


def pair_metrics(left, right, area, lat, lon):
    a, b = left['cells'], right['cells']
    shared = np.intersect1d(a, b)
    overlap = float(area[shared].sum() / min(left['area_km2'], right['area_km2']))
    center = float(distance(left['latitude'], left['longitude'], right['latitude'], right['longitude']))
    near = float(distance(lat[a][:, None], lon[a][:, None], lat[b][None, :], lon[b][None, :]).min())
    return {'overlap_fraction': overlap, 'centroid_distance_km': center,
            'nearest_cell_distance_km': near,
            'area_ratio': float(min(left['area_km2'], right['area_km2']) / max(left['area_km2'], right['area_km2'])),
            'shared_cells': len(shared), 'source_cell_count': len(a), 'target_cell_count': len(b),
            'source_cells_subset_of_target': len(shared) == len(a)}


def baseline_method(metrics, rule):
    if (metrics['overlap_fraction'] >= rule['minimum_overlap'] and
        metrics['centroid_distance_km'] <= rule['maximum_centroid_distance_km_when_overlapping']):
        return 'overlap'
    if (metrics['centroid_distance_km'] <= rule['fallback_centroid_distance_km'] and
        metrics['nearest_cell_distance_km'] <= rule['fallback_minimum_cell_center_distance_km'] and
        metrics['area_ratio'] >= rule['fallback_minimum_area_ratio']):
        return 'fallback'
    return None


def containment_edge(metrics, elapsed_hours, policy, minimum_shared_cells=4):
    """只诊断精确相邻时次；不跨空窗，不把近而无重合当包含。"""
    contained = (metrics['source_cells_subset_of_target'] if policy.get('require_source_cell_subset') else
                 metrics['overlap_fraction'] >= policy['minimum_smaller_area_containment'])
    selected = elapsed_hours == 3 and metrics['shared_cells'] >= minimum_shared_cells and contained
    if not selected or not policy.get('terminal_absorption_only'):
        return selected
    return (metrics['source_area_km2'] <= metrics['target_area_km2'] and
            metrics['source_original_outdegree'] == 0 and
            metrics['source_original_path_nodes'] >= policy['minimum_original_source_path_nodes'])


def graph_groups(nodes, edges, *, minimum_nodes=3, minimum_span_hours=6):
    by_id = {n['node_id']: n for n in nodes}
    if len(by_id) != len(nodes):
        raise ValueError('duplicate source node')
    parent = {key: set() for key in by_id}
    child = {key: set() for key in by_id}
    for a, b in edges:
        if by_id[b]['t'] - by_id[a]['t'] != 1:
            raise ValueError('nonadjacent diagnostic graph edge')
        parent[b].add(a); child[a].add(b)
    lengths = {}
    for node in sorted(nodes, key=lambda n: (n['t'], n['node_id'])):
        key = node['node_id']
        lengths[key] = 1 + max((lengths[p] for p in parent[key]), default=0)
    groups, seen = [], set()
    for start in by_id:
        if start in seen:
            continue
        stack, ids = [start], set()
        while stack:
            key = stack.pop()
            if key in seen:
                continue
            seen.add(key); ids.add(key)
            stack.extend(parent[key] | child[key])
        times = [by_id[key]['t'] for key in ids]
        path = max(lengths[key] for key in ids)
        span = 3 * (max(times)-min(times))
        groups.append({'node_ids': sorted(ids), 'longest_path_nodes': path, 'sampled_span_hours': span,
                       'retained': path >= minimum_nodes and span >= minimum_span_hours})
    return groups


def load_case(root, case):
    folder = safe_path(root, case['run_directory'])
    refs = [reference(root, checked(root, {'path': case['run_directory']+'/manifest.json',
                                         'sha256': case['run_manifest_sha256']}))]
    manifest = read_json(folder/'manifest.json')
    if manifest['status'] != 'complete' or manifest['run_id'] != case['run_id']:
        raise ValueError('incomplete or mixed source run')
    def artifact(name):
        path = checked(folder, {'path': name, 'sha256': manifest['artifacts'][name]})
        refs.append(reference(root, path))
        return path
    config = read_json(artifact('config.json'))
    rule = read_json(artifact('region/rules.json'))
    nodes_table = pd.read_csv(artifact('region/nodes.csv')).to_dict('records')
    edges_table = pd.read_csv(artifact('region/edges.csv')).to_dict('records')
    source_events = read_json(artifact('region/events.json'))
    with xr.open_dataset(artifact('region/event_masks.nc'), engine='h5netcdf') as opened:
        masks = opened.load()
    cube = checked(root, {'path': config['input'], 'sha256': manifest['sources']['input']['sha256']})
    refs.append(reference(root, cube))
    with xr.open_dataset(cube, engine='h5netcdf') as opened:
        physical = opened.load()
    with xr.open_dataset(artifact('thresholds.nc'), engine='h5netcdf') as opened:
        thresholds = opened.load()
    for data in (masks, thresholds):
        for coord in ('valid_time', 'latitude', 'longitude'):
            if not np.array_equal(data[coord], physical[coord]):
                raise ValueError('frozen coordinate alignment differs')
    if not np.all(np.diff(physical.valid_time.values) == np.timedelta64(3, 'h')):
        raise ValueError('source times not consecutive three-hour steps')
    if (not np.all(np.abs(np.diff(physical.latitude.values)) == .5) or
        not np.all(np.diff(physical.longitude.values) == .5)):
        raise ValueError('source grid is not the frozen half-degree grid')
    if not np.array_equal(masks.joint_valid.values, physical.joint_valid.values):
        raise ValueError('source masks and physical paired validity differ')
    lat, lon = np.meshgrid(physical.latitude.values, physical.longitude.values, indexing='ij')
    lat, lon = lat.ravel(), lon.ravel()
    area = RADIUS_KM**2 * np.deg2rad(.5) * (np.sin(np.deg2rad(lat+.25))-np.sin(np.deg2rad(lat-.25)))
    core = ((physical.joint_valid.values == 1) &
            (physical.u10_speed.values >= thresholds.wind_threshold_ms.values) &
            (physical.hs.values >= thresholds.hs_threshold_m.values))
    nodes = []
    for record in nodes_table:
        node = deepcopy(record)
        key, ti = int(record['node_id']), int(record['t'])
        if pd.Timestamp(record['time_utc']) != pd.Timestamp(physical.valid_time.values[ti]).tz_localize('UTC'):
            raise ValueError('source node UTC time does not match grid time index')
        cells = np.flatnonzero(masks.component_id.values[ti].ravel() == key)
        if len(cells) != int(record['cell_count']) or not core[ti].ravel()[cells].all():
            raise ValueError('source node cells differ from frozen core')
        values = [area[cells].sum(), np.average(lat[cells], weights=area[cells]), np.average(lon[cells], weights=area[cells])]
        np.testing.assert_allclose(values, [record['area_km2'], record['latitude'], record['longitude']], rtol=1e-12, atol=1e-10)
        node.update(node_id=key, t=ti, cells=cells, area_km2=float(values[0]), latitude=float(values[1]), longitude=float(values[2]))
        node['event_id'] = record['event_id'] if pd.notna(record.get('event_id')) else None
        nodes.append(node)
    return nodes, edges_table, rule, area, lat, lon, refs, source_events


def diagnose_case(root, case, protocol):
    nodes, original, rule, area, lat, lon, refs, source_events = load_case(root, case)
    by_time = defaultdict(list)
    for node in nodes:
        by_time[node['t']].append(node)
    original_edges = {(int(e['source']), int(e['target'])): e for e in original}
    if len(original_edges) != len(original):
        raise ValueError('duplicate source graph edges')
    parents, children = defaultdict(list), defaultdict(list)
    for a, b in original_edges:
        parents[b].append(a); children[a].append(b)
    original_paths = {}
    for node in sorted(nodes, key=lambda n: (n['t'], n['node_id'])):
        key = node['node_id']
        original_paths[key] = 1 + max((original_paths[a] for a in parents[key]), default=0)
        if original_paths[key] != int(node['path_length']) or len(children[key]) != int(node['outdegree']):
            raise ValueError('frozen source path length or outdegree differs')
    computed, pairs = {}, []
    for ti in sorted(by_time):
        for left in by_time[ti]:
            for right in by_time[ti+1]:
                metrics = pair_metrics(left, right, area, lat, lon)
                method = baseline_method(metrics, rule['tracking'])
                key = (left['node_id'], right['node_id'])
                if method:
                    computed[key] = method
                    if key in original_edges:
                        fields = ('overlap_fraction', 'centroid_distance_km', 'nearest_cell_distance_km', 'area_ratio')
                        np.testing.assert_allclose([metrics[f] for f in fields],
                                                   [original_edges[key][f] for f in fields], rtol=1e-12, atol=1e-9)
                pairs.append({'source': key[0], 'target': key[1], 'source_time_utc': left['time_utc'],
                    'target_time_utc': right['time_utc'], 'source_original_event_id': left['event_id'],
                    'target_original_event_id': right['event_id'],
                    'source_area_km2': left['area_km2'], 'target_area_km2': right['area_km2'],
                    'source_original_outdegree': len(children[key[0]]),
                    'source_original_path_nodes': original_paths[key[0]],
                    'target_original_indegree': len(parents[key[1]]), **metrics})
    if set(computed) != set(original_edges):
        raise ValueError('independent baseline graph differs from source edges')
    for key, method in computed.items():
        if original_edges[key]['method'] != method:
            raise ValueError('source baseline edge method differs')
    base = graph_groups(nodes, computed, minimum_nodes=rule['minimum_consecutive_nodes_on_directed_path'],
                        minimum_span_hours=rule['minimum_sampled_span_hours'])
    retained = [set(g['node_ids']) for g in base if g['retained']]
    source_members = [{n['node_id'] for n in nodes if n['event_id'] == e['event_id']} for e in source_events]
    if {frozenset(g) for g in retained} != {frozenset(g) for g in source_members}:
        raise ValueError('baseline event family partition differs')
    base_owner = {key: i for i, group in enumerate(base) for key in group['node_ids']}
    variants = []
    for policy in protocol['variants']:
        added = [deepcopy(pair) for pair in pairs if (pair['source'], pair['target']) not in computed and
                 containment_edge(pair, 3, policy, protocol['minimum_shared_cells'])]
        edges = set(computed) | {(p['source'], p['target']) for p in added}
        groups = graph_groups(nodes, edges, minimum_nodes=rule['minimum_consecutive_nodes_on_directed_path'],
                              minimum_span_hours=rule['minimum_sampled_span_hours'])
        absorbed = []
        merged = []
        for group in groups:
            if not group['retained']:
                continue
            original_group_ids = sorted({base_owner[key] for key in group['node_ids']})
            short = [i for i in original_group_ids if not base[i]['retained']]
            if short:
                absorbed.append({'diagnostic_node_ids': group['node_ids'],
                                 'absorbed_short_groups': [base[i] for i in short]})
            names = sorted({n['event_id'] for n in nodes if n['node_id'] in set(group['node_ids']) and n['event_id']})
            if len(names) > 1:
                merged.append(names)
        for pair in added:
            pair['connects_distinct_original_weak_groups'] = base_owner[pair['source']] != base_owner[pair['target']]
            pair['touches_discarded_short_group'] = any(not base[base_owner[key]]['retained'] for key in (pair['source'], pair['target']))
            pair['identity_requires_review'] = True
        incoming = defaultdict(list)
        for pair in added:
            incoming[pair['target']].append(pair['source'])
        variants.append({'name': policy['name'], 'policy': policy, 'new_edge_count': len(added), 'added_edges': added,
                         'weak_group_count': len(groups), 'retained_family_count': sum(g['retained'] for g in groups),
                         'original_retained_event_merges': merged, 'short_group_absorption': absorbed,
                         'multiple_absorption_targets': [{'target': key, 'sources': values, 'identity_requires_review': True}
                                                         for key, values in incoming.items() if len(values) > 1],
                         'groups': groups})
    return {'case_id': case['case_id'], 'original_role': case['role'], 'source_run_id': case['run_id'],
            'source_refs': refs, 'node_count': len(nodes), 'adjacent_pair_count': len(pairs),
            'baseline_edge_count': len(computed), 'baseline_weak_group_count': len(base),
            'baseline_retained_family_count': len(retained), 'baseline_exact_reproduction': True,
            'variants': variants}


def build(root=ROOT):
    root = Path(root).resolve()
    catalog_ref, protocol_ref = reference(root, root/CATALOG), reference(root, root/PROTOCOL)
    catalog, protocol = read_json(checked(root, catalog_ref)), read_json(checked(root, protocol_ref))
    if protocol['status'] != 'frozen_diagnostic_only' or protocol['promoted_to_production']:
        raise ValueError('graph diagnostic protocol must not authorize production promotion')
    cases = [diagnose_case(root, case, protocol) for case in catalog['cases']]
    refs = {r['path']: r for case in cases for r in case['source_refs']}
    implementation = [reference(root, Path(__file__)), reference(root, root/'src/member_b/stage3_handoff_reader.py')]
    identity = {'schema_version': 'p4-graph-containment-diagnostic-v1.0', 'catalog_ref': catalog_ref,
                'protocol_ref': protocol_ref, 'implementation_refs': implementation, 'source_refs': list(refs.values())}
    summary = {policy['name']: {'new_edges': sum(c['variants'][i]['new_edge_count'] for c in cases),
                'retained_families': sum(c['variants'][i]['retained_family_count'] for c in cases),
                'merged_event_groups': sum(len(c['variants'][i]['original_retained_event_merges']) for c in cases),
                'absorbed_short_groups': sum(len(a['absorbed_short_groups']) for c in cases for a in c['variants'][i]['short_group_absorption'])}
               for i, policy in enumerate(protocol['variants'])}
    report = {'schema_version': identity['schema_version'], 'status': 'complete_diagnostic_only',
              'run_id': canonical_id(identity), 'identity': identity, 'protocol': protocol,
              'case_count': len(cases), 'source_node_count': sum(c['node_count'] for c in cases),
              'baseline_retained_source_events': sum(c['baseline_retained_family_count'] for c in cases),
              'summary': summary, 'cases': cases, 'catalog_or_human_labels_changed': False,
              'promoted_to_production': False, 'independent_scoring_enabled': False}
    destination = root/'outputs/p4_02_audit/resolution_r03/graph_containment'/report['run_id']
    destination.mkdir(parents=True, exist_ok=True)
    def write_new(path, payload):
        if path.exists() and path.read_bytes() != payload:
            raise ValueError('immutable graph diagnostic differs')
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(payload)
    for source in [protocol_ref, *implementation]:
        write_new(destination/'implementation'/source['path'], checked(root, source).read_bytes())
    write_new(destination/'report.json', (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode('utf-8'))
    return report, destination/'report.json'


if __name__ == '__main__':
    result, output = build()
    print(json.dumps({'run_id': result['run_id'], 'report_path': str(output), 'source_node_count': result['source_node_count'],
                      'baseline_retained_source_events': result['baseline_retained_source_events'], 'summary': result['summary']}, ensure_ascii=False, indent=2))
