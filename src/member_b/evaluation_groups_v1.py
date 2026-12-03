"""P4-02 保守评估依赖组：重叠审计与物理事件去重严格分开。

既有 catalog/event ID、事件图和掩膜均只读。连通归组用于防止共同源窗口、同一
台风支持、跨窗重复或不确定桥跨越开发/评估划分；不宣称组内事件为同一物理过程。
结构上的 holdout_candidate 仍须人工参考与边界核验，本模块从不自动允许独立计分。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import csv
from datetime import datetime, timezone
import json
from pathlib import Path

import numpy as np
import xarray as xr

from .stage3_handoff_reader import canonical_id, digest, read_json, safe_path


ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'evaluation-dependency-groups-v1.0'
SCOPE = 'conservative_leakage_dependency_groups_not_physical_event_merges'


def _hour(value):
    if isinstance(value, (int, float, np.integer, np.floating)):
        return float(value)
    stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp() / 3600


def _utc(value):
    return datetime.fromtimestamp(float(value) * 3600, timezone.utc).isoformat().replace('+00:00', 'Z')


def _ref(project, path):
    return {'path': path.relative_to(project).as_posix(), 'sha256': digest(path)}


def _checked(root, name, checksum):
    path = safe_path(root, name)
    if not path.is_file() or digest(path) != checksum:
        raise ValueError('Historical grouping source missing or changed: ' + name)
    return path


def _catalog(catalog):
    events = list(catalog.get('events', [])) if isinstance(catalog, dict) else list(catalog)
    ids = [event['catalog_id'] for event in events]
    if len(set(ids)) != len(ids) or any(not isinstance(key, str) or not key for key in ids):
        raise ValueError('Catalog requires unique immutable catalog IDs')
    return events


def load_historical_member_evidence(catalog, *, root=None):
    """逐原 source_member 重建格点证据，核验被冻结的 run/masks/nodes/edges。

    members[].cells 为 (UTC epoch hour, latitude*2, wrapped_longitude*2) 整数三元组
    的 frozenset；坐标精确来自0.5度原网格。每个源成员附原节点/边，不能只拿
    canonical member 掩膜代替其他窗口。调用方应把 source_refs 纳入发布清单。
    """
    project = Path(ROOT if root is None else root).resolve()
    events = _catalog(catalog)
    cases = {case['case_id']: case for case in catalog['cases']}
    wanted = defaultdict(list)
    seen = set()
    for event in events:
        for member in event.get('source_members', []):
            key = member['source_key']
            if key in seen:
                raise ValueError('Source member is assigned to more than one catalog entry')
            seen.add(key)
            wanted[member['case_id']].append((event, member))
    records, refs = [], []
    for case_id in sorted(wanted):
        case = cases[case_id]
        folder = safe_path(project, case['run_directory'])
        manifest_path = _checked(project, case['run_directory'] + '/manifest.json', case['run_manifest_sha256'])
        manifest = read_json(manifest_path)
        if manifest.get('status') != 'complete' or manifest.get('run_id') != case['run_id']:
            raise ValueError('Historical run identity mismatch: ' + case_id)
        for name, checksum in manifest['artifacts'].items():
            _checked(folder, name, checksum)
        paths = [manifest_path]
        for name in ('region/event_masks.nc', 'region/nodes.csv', 'region/edges.csv'):
            if name not in manifest['artifacts']:
                raise ValueError('Original graph/mask not listed in historical run: ' + name)
            paths.append(_checked(folder, name, manifest['artifacts'][name]))
        with paths[2].open(encoding='utf-8-sig', newline='') as stream:
            nodes = list(csv.DictReader(stream))
        for node in nodes:
            node['node_id'], node['t'] = int(node['node_id']), int(node['t'])
        by_id = {node['node_id']: node for node in nodes}
        if len(by_id) != len(nodes):
            raise ValueError('Duplicate original node identity')
        with paths[3].open(encoding='utf-8-sig', newline='') as stream:
            edges = [{**row, 'source': int(row['source']), 'target': int(row['target'])} for row in csv.DictReader(stream)]
        with xr.open_dataset(paths[1], engine='h5netcdf') as opened:
            ds = opened.load()
        times = ds.valid_time.values.astype('datetime64[ns]').astype('int64')
        if np.any(times % 3_600_000_000_000):
            raise ValueError('Historical mask times must be exact UTC hours')
        hours = times // 3_600_000_000_000
        latitude = np.rint(ds.latitude.values * 2).astype(int)
        longitude = np.rint(ds.longitude.values * 2).astype(int)
        if not (np.allclose(latitude / 2, ds.latitude.values) and np.allclose(longitude / 2, ds.longitude.values)):
            raise ValueError('Grouping requires the original exact half-degree grid')
        longitude = (longitude + 360) % 720 - 360
        mapping = json.loads(ds.attrs['event_number_mapping'])
        for edge in edges:
            if edge['source'] not in by_id or edge['target'] not in by_id:
                raise ValueError('Original edge references an absent node')
            if int(hours[by_id[edge['target']]['t']] - hours[by_id[edge['source']]['t']]) != 3:
                raise ValueError('Original graph edge does not follow the 3-hour event graph')
        for event, member in wanted[case_id]:
            if member['source_run_id'] != manifest['run_id']:
                raise ValueError('Catalog member run identity mismatch')
            eid = member['source_event_id']
            labels = [int(label) for label, value in mapping.items() if value == eid]
            if len(labels) != 1:
                raise ValueError('Original mask does not uniquely map a source event')
            indexes = np.argwhere(ds.event_number.values == labels[0])
            if not len(indexes):
                raise ValueError('Original source event has no mask cells')
            cells = frozenset((int(hours[t]), int(latitude[y]), int(longitude[x])) for t, y, x in indexes)
            selected = [node for node in nodes if node.get('event_id') == eid]
            ids = {node['node_id'] for node in selected}
            graph_nodes, graph_cells = [], set()
            for node in selected:
                indexes2 = np.argwhere(ds.component_id.values[node['t']] == node['node_id'])
                node_cells = [(int(hours[node['t']]), int(latitude[y]), int(longitude[x])) for y, x in indexes2]
                if not node_cells or (node.get('cell_count') and len(node_cells) != int(node['cell_count'])):
                    raise ValueError('Original node and component mask disagree')
                graph_cells.update(node_cells)
                graph_nodes.append({'node_id': node['node_id'], 'time_utc': _utc(hours[node['t']]),
                                    'cells': sorted(node_cells)})
            if graph_cells != set(cells):
                raise ValueError('Original event graph and event mask disagree')
            graph_edges = [{'source': edge['source'], 'target': edge['target']} for edge in edges
                           if edge['source'] in ids and edge['target'] in ids]
            records.append({
                'catalog_id': event['catalog_id'], 'source_key': member['source_key'],
                'case_id': case_id, 'source_storm_id': str(case.get('coverage', {}).get('storm_id', '')),
                'source_run_id': member['source_run_id'], 'source_event_id': eid,
                'source_role': case['role'], 'cells': cells, 'cell_encoding': 'utc_epoch_hour_half_degree_lat_lon',
                'rule_version': event.get('rule_version'), 'threshold_mode': event.get('threshold_mode'),
                'baseline_id': event.get('baseline_id'),
                'left_time_censored': bool(member.get('left_time_censored', event.get('left_time_censored', False))),
                'right_time_censored': bool(member.get('right_time_censored', event.get('right_time_censored', False))),
                'nodes': graph_nodes, 'edges': graph_edges,
                'source_refs': [_ref(project, path) for path in paths],
            })
        refs.extend(_ref(project, path) for path in paths)
    return {'schema_version': SCHEMA, 'members': records,
            'source_refs': list({ref['path']: ref for ref in refs}.values()),
            'member_count': len(records), 'graph_mask_consistency': 'passed'}


def overlap_evidence(left, right, *, minimum_shared_times=3, minimum_containment=0.8):
    """确证重复必须同时满足共享UTC时次、较小事件格点时次包含率和规则一致。"""
    a, b = left['cells'], right['cells']
    shared = a & b
    if not shared:
        return None
    same_rule = all(left.get(key) == right.get(key) for key in ('rule_version', 'threshold_mode', 'baseline_id'))
    times = len({cell[0] for cell in shared})
    fraction = len(shared) / min(len(a), len(b))
    return {'shared_cell_times': len(shared), 'shared_utc_times': times,
            'smaller_event_containment': fraction, 'same_rule_threshold_baseline': same_rule,
            'duplicate': same_rule and times >= minimum_shared_times and fraction >= minimum_containment}


class _Union:
    def __init__(self, keys):
        self.parent = {key: key for key in keys}

    def find(self, key):
        if self.parent[key] != key:
            self.parent[key] = self.find(self.parent[key])
        return self.parent[key]

    def join(self, left, right):
        a, b = self.find(left), self.find(right)
        if a != b:
            self.parent[max(a, b)] = min(a, b)


def _normalize_cells(record):
    encoding = record.get('cell_encoding', 'utc_epoch_hour_half_degree_lat_lon')
    result = set()
    for value in record.get('cells', []):
        if len(value) != 3:
            raise ValueError('Each cell requires UTC time, latitude and longitude')
        time, latitude, longitude = value
        if encoding == 'utc_epoch_hour_half_degree_lat_lon':
            latitude, longitude = int(latitude), int(longitude)
            if latitude != value[1] or longitude != value[2]:
                raise ValueError('Half-degree cell coordinates must be integers')
        elif encoding == 'utc_latitude_longitude':
            latitude, longitude = float(latitude) * 2, float(longitude) * 2
            if not latitude.is_integer() or not longitude.is_integer():
                raise ValueError('Cell coordinates must be original half-degree grid centers')
            latitude, longitude = int(latitude), int(longitude)
        else:
            raise ValueError('Unknown cell encoding')
        if not -180 <= latitude <= 180:
            raise ValueError('Latitude outside valid range')
        result.add((_hour(time), latitude, (longitude + 360) % 720 - 360))
    return frozenset(result)


def _bridge(left, right, max_hours, max_km):
    """只报告时间相接的端点邻近，不据此确证同一物理过程。"""
    if not left or not right:
        return None
    la, lb = sorted({cell[0] for cell in left}), sorted({cell[0] for cell in right})
    if la[-1] < lb[0]:
        source_time, target_time, source, target = la[-1], lb[0], left, right
    elif lb[-1] < la[0]:
        source_time, target_time, source, target = lb[-1], la[0], right, left
    else:
        return None
    if target_time - source_time > max_hours:
        return None
    a = np.asarray([(cell[1] / 2, cell[2] / 2) for cell in source if cell[0] == source_time])
    b = np.asarray([(cell[1] / 2, cell[2] / 2) for cell in target if cell[0] == target_time])
    lat, lon = np.deg2rad(a[:, 0, None]), np.deg2rad(a[:, 1, None])
    clat, clon = np.deg2rad(b[:, 0]), np.deg2rad(b[:, 1])
    h = np.sin((lat - clat) / 2) ** 2 + np.cos(lat) * np.cos(clat) * np.sin((lon - clon) / 2) ** 2
    minimum = float((6371.0088 * 2 * np.arcsin(np.sqrt(np.clip(h, 0, 1)))).min())
    if minimum > max_km:
        return None
    return {'sampled_gap_hours': target_time - source_time, 'endpoint_minimum_distance_km': minimum,
            'source_time_utc': _utc(source_time), 'target_time_utc': _utc(target_time),
            'evidence_strength': 'possible_dependency_only_not_event_identity'}


def build_evaluation_groups(catalog, member_evidence, association_events, *, forecast_versions=(),
                            reviewed_links=(), duplicate_min_shared_times=3, duplicate_min_containment=0.8,
                            possible_min_containment=0.25, max_bridge_gap_hours=24, max_bridge_distance_km=250):
    """构造全局防泄漏图，保留全部 catalog ID，不改变旧 split 或识别结果。

    forecast_versions 可含 event_version_id/family/cycle/source_run_id、严格业务的
    supported_storm_ids、可选 catalog_id 和 cells。forecast cells 默认是
    (UTC,lat度,lon度)，也可显式 cell_encoding；缺参考时始终 forecast_unassigned。
    reviewed_links 接受 left_event_id/right_event_id 与 decision=
    same_dependency/uncertain_dependency/independent，保留 review_id/reviewer。
    unknown/multi 仅标 reference_review_needed；真正跨已知依赖组的不确定桥才隔离。
    """
    if not (duplicate_min_shared_times >= 1 and 0 < duplicate_min_containment <= 1 and
            0 < possible_min_containment <= 1 and max_bridge_gap_hours >= 0 and max_bridge_distance_km >= 0):
        raise ValueError('Invalid grouping policy')
    events = _catalog(catalog)
    hist = {event['catalog_id']: event for event in events}
    raw_members = member_evidence['members'] if isinstance(member_evidence, dict) else list(member_evidence)
    sources, by_catalog = [], defaultdict(list)
    seen = set()
    for original in raw_members:
        member = dict(original)
        if member['catalog_id'] not in hist or member['source_key'] in seen:
            raise ValueError('Unknown catalog member or duplicate source_key')
        seen.add(member['source_key'])
        member['cells'] = _normalize_cells(member)
        sources.append(member)
        by_catalog[member['catalog_id']].append(member)
    for event in events:
        expected = {member['source_key'] for member in event.get('source_members', [])}
        if expected != {member['source_key'] for member in by_catalog[event['catalog_id']]}:
            raise ValueError('Every original source member must have grouping evidence')
    sources.sort(key=lambda member: member['source_key'])
    associations = list(association_events.values()) if isinstance(association_events, dict) else list(association_events)
    amap = {row['event_id']: row for row in associations}
    if len(amap) != len(associations):
        raise ValueError('Duplicate association event identity')
    entities = {}
    for event in events:
        key = event['catalog_id']
        association = amap.get(key, {})
        status = association.get('association_status', 'unknown')
        supported = sorted({str(value) for value in association.get('supported_storm_ids', [])})
        members = by_catalog[key]
        case_ids = sorted({member['case_id'] for member in members})
        source_storms = sorted({str(member['source_storm_id']) for member in members if member.get('source_storm_id')})
        refs = []
        if status in ('unknown', 'insufficient_evidence') or not supported:
            refs.append('unknown_or_unresolved_process_reference')
        if status == 'multiple_candidate_support' or len(supported) > 1:
            refs.append('multiple_supported_storms_require_reference_review')
        if not members or any(not member['cells'] for member in members):
            refs.append('missing_original_mask_evidence')
        entities[key] = {
            'event_id': key, 'catalog_id': key, 'chain': 'historical', 'original_role': event['role'],
            'source_case_ids': case_ids, 'source_storm_ids': source_storms,
            'supported_storm_ids': supported, 'association_status': status,
            'case_name_is_physical_identity': False,
            'case_window_contains_other_supported_storm': bool(supported and source_storms and not set(supported).issubset(source_storms)),
            'reference_review_reasons': refs,
            '_cells': frozenset().union(*(member['cells'] for member in members)),
        }
    for original in forecast_versions:
        if original.get('availability_mode', 'strict_operational') != 'strict_operational':
            raise ValueError('Retrospective forecast support cannot define evaluation dependencies')
        key = original['event_version_id']
        if key in entities:
            raise ValueError('Duplicate forecast/event identity')
        record = {**original, 'cell_encoding': original.get('cell_encoding', 'utc_latitude_longitude')}
        entities[key] = {
            'event_id': key, 'event_version_id': key, 'chain': 'forecast', 'original_role': 'forecast_unassigned',
            'forecast_family_id': original.get('forecast_family_id'), 'cycle_id': original.get('cycle_id'),
            'source_run_id': original.get('source_run_id'), 'parent_catalog_id': original.get('catalog_id'),
            'source_case_ids': [], 'source_storm_ids': [],
            'supported_storm_ids': sorted({str(value) for value in original.get('supported_storm_ids', [])}),
            'association_status': original.get('association_status', 'unknown'),
            'availability_mode': 'strict_operational',
            'reference_review_reasons': ['forecast_reference_pairing_not_performed'],
            '_cells': _normalize_cells(record),
        }
    union = _Union(entities)
    edges, duplicate_pairs, pending = [], [], []

    def add(left, right, relation, evidence, uncertain=False):
        evidence = deepcopy(evidence)
        if left > right:
            left, right = right, left
            if 'left_source_key' in evidence and 'right_source_key' in evidence:
                evidence['left_source_key'], evidence['right_source_key'] = evidence['right_source_key'], evidence['left_source_key']
        core = {'left_event_id': left, 'right_event_id': right, 'relation': relation, 'evidence': evidence,
                'requires_dependency_review': bool(uncertain), 'physical_identity_claim': False}
        edge = {'edge_id': 'DEP-' + canonical_id(core)[:20], **core}
        if not any(row['edge_id'] == edge['edge_id'] for row in edges):
            edges.append(edge)
        union.join(left, right)

    ordered = sorted(entities)
    for index, left in enumerate(ordered):
        a = entities[left]
        for right in ordered[index + 1:]:
            b = entities[right]
            for name, relation in (('source_case_ids', 'same_source_case_window'),
                                   ('source_storm_ids', 'same_source_case_storm'),
                                   ('supported_storm_ids', 'shared_supported_storm_dependency')):
                shared = sorted(set(a[name]) & set(b[name]))
                if shared:
                    add(left, right, relation, {'shared_ids': shared, 'scope': 'dependency_only_not_causal_or_duplicate_evidence'})
            if a.get('forecast_family_id') and a.get('forecast_family_id') == b.get('forecast_family_id'):
                add(left, right, 'same_forecast_family', {'forecast_family_id': a['forecast_family_id']})
    for key, entity in entities.items():
        parent = entity.get('parent_catalog_id')
        if parent:
            if parent not in hist:
                raise ValueError('Forecast references an unknown catalog event')
            add(key, parent, 'explicit_catalog_dependency_reference', {'reference_is_independent_scoring_label': False})
    # 确证重复在全部39原源成员间比较，跨旧role也不跳过；原catalog编号保留。
    for index, a in enumerate(sources):
        for b in sources[index + 1:]:
            evidence = overlap_evidence(a, b, minimum_shared_times=duplicate_min_shared_times,
                                        minimum_containment=duplicate_min_containment)
            if evidence is None:
                continue
            detail = {'left_source_key': a['source_key'], 'right_source_key': b['source_key'], **evidence}
            if evidence['duplicate']:
                pair = {'left_catalog_id': a['catalog_id'], 'right_catalog_id': b['catalog_id'], **detail,
                        'cross_original_roles': hist[a['catalog_id']]['role'] != hist[b['catalog_id']]['role']}
                duplicate_pairs.append(pair)
                add(a['catalog_id'], b['catalog_id'], 'confirmed_source_mask_duplicate', detail)
            elif a['catalog_id'] != b['catalog_id']:
                detail['meets_possible_containment_threshold'] = evidence['smaller_event_containment'] >= possible_min_containment
                pending.append((a['catalog_id'], b['catalog_id'], 'possible_source_mask_overlap', detail))
    # 预报跨family不得仅因family号不同就声称独立；原mask重叠形成不确定依赖边。
    for index, left in enumerate(ordered):
        a = entities[left]
        for right in ordered[index + 1:]:
            b = entities[right]
            if a['chain'] == 'forecast' or b['chain'] == 'forecast':
                shared = a['_cells'] & b['_cells']
                if shared:
                    pending.append((left, right, 'possible_cross_chain_or_family_mask_overlap', {
                        'shared_cell_times': len(shared), 'shared_utc_times': len({cell[0] for cell in shared}),
                        'smaller_event_containment': len(shared) / min(len(a['_cells']), len(b['_cells']))}))
            if union.find(left) != union.find(right):
                evidence = _bridge(a['_cells'], b['_cells'], max_bridge_gap_hours, max_bridge_distance_km)
                if evidence:
                    pending.append((left, right, 'possible_temporal_spatial_bridge', evidence))
    manual_independent = set()
    for review in reviewed_links:
        left, right = review['left_event_id'], review['right_event_id']
        if left not in entities or right not in entities:
            raise ValueError('Dependency review references an unknown event')
        decision = review['decision']
        if decision == 'independent':
            manual_independent.add(tuple(sorted((left, right))))
            if union.find(left) == union.find(right):
                pending.append((left, right, 'review_conflicts_with_known_dependency', deepcopy(review)))
        elif decision in ('same_dependency', 'uncertain_dependency'):
            if decision == 'same_dependency':
                add(left, right, 'reviewed_dependency', deepcopy(review))
            else:
                pending.append((left, right, 'reviewed_uncertain_dependency', deepcopy(review)))
        else:
            raise ValueError('Unknown dependency review decision')
    # 在固定hard图上判断是否真正为跨组不确定桥，避免输入顺序改变隔离结果。
    hard_component = {key: union.find(key) for key in entities}
    for left, right, relation, evidence in sorted(pending, key=lambda row: (row[0], row[1], row[2], canonical_id(row[3]))):
        if tuple(sorted((left, right))) in manual_independent and relation != 'review_conflicts_with_known_dependency':
            continue
        uncertain = hard_component[left] != hard_component[right] or relation in (
            'review_conflicts_with_known_dependency', 'reviewed_uncertain_dependency')
        add(left, right, relation, evidence, uncertain=uncertain)
    components = defaultdict(list)
    for key in entities:
        components[union.find(key)].append(key)
    groups, members, review_queue = [], [], []
    for keys in sorted((sorted(values) for values in components.values()), key=lambda values: tuple(values)):
        rows = [entities[key] for key in keys]
        group_id = 'EDG-' + canonical_id({'schema_version': SCHEMA, 'member_ids': keys})[:20]
        group_edges = [edge for edge in edges if edge['left_event_id'] in keys and edge['right_event_id'] in keys]
        development = any(row['chain'] == 'historical' and row['original_role'] == 'development' for row in rows)
        has_history = any(row['chain'] == 'historical' for row in rows)
        split_role = 'development' if development else 'holdout_candidate' if has_history else 'forecast_unassigned'
        quarantine = any(edge['requires_dependency_review'] for edge in group_edges)
        reference_needed = any(row['reference_review_reasons'] for row in rows)
        groups.append({
            'evaluation_group_id': group_id, 'scope': SCOPE, 'member_event_ids': keys,
            'catalog_ids': sorted(row['event_id'] for row in rows if row['chain'] == 'historical'),
            'forecast_event_version_ids': sorted(row['event_id'] for row in rows if row['chain'] == 'forecast'),
            'source_case_ids': sorted({value for row in rows for value in row['source_case_ids']}),
            'source_storm_ids': sorted({value for row in rows for value in row['source_storm_ids']}),
            'supported_storm_ids': sorted({value for row in rows for value in row['supported_storm_ids']}),
            'original_role_counts': dict(Counter(row['original_role'] for row in rows)),
            'split_role': split_role, 'development_priority_propagated': development,
            'quarantine': quarantine, 'dependency_review_needed': quarantine,
            'reference_review_needed': reference_needed, 'eligible_independent_scoring': False,
            'independent_scoring_blockers': ['manual_reference_and_boundary_acceptance_not_performed'] +
                                             (['uncertain_dependency_bridge_or_review_conflict'] if quarantine else []),
            'edge_ids': sorted(edge['edge_id'] for edge in group_edges),
            'physical_event_identity_asserted': False,
        })
        for row in rows:
            public = {key: deepcopy(value) for key, value in row.items() if not key.startswith('_')}
            public.update(evaluation_group_id=group_id,
                split_role='forecast_unassigned' if row['chain'] == 'forecast' else split_role,
                group_split_role=split_role, quarantine=quarantine,
                original_holdout_development_contaminated=row['original_role'] == 'holdout' and development,
                reference_review_needed=bool(row['reference_review_reasons']), eligible_independent_scoring=False)
            members.append(public)
            for reason in row['reference_review_reasons']:
                review_queue.append({'review_kind': 'reference', 'evaluation_group_id': group_id,
                    'event_id': row['event_id'], 'reason': reason, 'status': 'not_reviewed',
                    'quarantine_by_this_reason': False})
        for edge in group_edges:
            if edge['requires_dependency_review']:
                review_queue.append({'review_kind': 'dependency', 'evaluation_group_id': group_id,
                    'edge_id': edge['edge_id'], 'left_event_id': edge['left_event_id'],
                    'right_event_id': edge['right_event_id'], 'reason': edge['relation'],
                    'status': 'not_reviewed', 'quarantine_by_this_reason': True})
    result = {
        'schema_version': SCHEMA, 'scope': SCOPE,
        'policy': {'duplicate_min_shared_times': duplicate_min_shared_times, 'duplicate_min_containment': duplicate_min_containment,
                   'possible_min_containment': possible_min_containment, 'max_bridge_gap_hours': max_bridge_gap_hours,
                   'max_bridge_distance_km': max_bridge_distance_km,
                   'bridge_thresholds_are_conservative_dependency_screens_not_validated_physical_tracking': True},
        'groups': groups, 'members': sorted(members, key=lambda row: row['event_id']),
        'edges': sorted(edges, key=lambda row: row['edge_id']),
        'duplicate_pairs': sorted(duplicate_pairs, key=lambda row: (row['left_source_key'], row['right_source_key'])),
        'review_queue': review_queue,
        'summary': {'catalog_event_count': len(events), 'historical_source_member_count': len(sources),
                    'forecast_event_version_count': len(entities) - len(events), 'dependency_group_count': len(groups),
                    'confirmed_duplicate_source_pair_count': len(duplicate_pairs),
                    'cross_role_duplicate_source_pair_count': sum(pair['cross_original_roles'] for pair in duplicate_pairs),
                    'original_holdout_development_contaminated_count': sum(row['original_holdout_development_contaminated'] for row in members),
                    'structural_holdout_candidate_count': sum(row['chain'] == 'historical' and row['split_role'] == 'holdout_candidate' and not row['quarantine'] for row in members),
                    'quarantined_group_count': sum(row['quarantine'] for row in groups),
                    'independently_scorable_count': 0},
    }
    return result
