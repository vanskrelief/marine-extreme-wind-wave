"""P4-01 只读关联层：在已冻结的事件有向图上逐候选累积路径证据。

本模块不识别事件，不修改节点、边或掩膜，也不把一个事件复制成多个台风事件。
两种方法必须由调用方分别用 track_evidence_v2.align_track 对齐后再比较；默认
方法由 development 数据的外部决策冻结，本模块不根据 holdout 结果选参数。
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from typing import Mapping

import numpy as np


ASSOCIATION_VERSION = 'typhoon-association-v2.0'
METHODS = ('source_times_only', 'bounded_interpolation')
EARTH_RADIUS_KM = 6371.0088


def _time(value):
    stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def _utc(stamp):
    return stamp.isoformat().replace('+00:00', 'Z')


def _hours(left, right):
    return (right - left).total_seconds() / 3600


def _distance(latitude, longitude, center_latitude, center_longitude):
    """大圆距离；周期性正弦自然支持 +/-180 度的经线跨越。"""
    lat, lon, clat, clon = map(np.deg2rad, (latitude, longitude, center_latitude, center_longitude))
    h = np.sin((lat - clat) / 2) ** 2 + np.cos(lat) * np.cos(clat) * np.sin((lon - clon) / 2) ** 2
    return EARTH_RADIUS_KM * 2 * np.arcsin(np.sqrt(np.clip(h, 0, 1)))


def _candidates(candidates):
    if isinstance(candidates, Mapping):
        tracks = []
        for storm_id, value in candidates.items():
            track = dict(value) if isinstance(value, Mapping) else {'alignment': value}
            track.setdefault('storm_id', storm_id)
            track.setdefault('track_id', str(storm_id))
            tracks.append(track)
    else:
        tracks = list(candidates)
    result, seen = [], set()
    for original in tracks:
        track = deepcopy(original)
        if not track.get('storm_id'):
            raise ValueError('Each candidate requires storm_id')
        track.setdefault('track_id', str(track['storm_id']))
        if track['track_id'] in seen:
            raise ValueError('Duplicate candidate track_id')
        seen.add(track['track_id'])
        track.setdefault('alignment', [])
        result.append(track)
    return sorted(result, key=lambda row: (str(row['storm_id']), str(row['track_id'])))


def _point(row, method, max_source_gap_hours):
    """未知、外推或超长缺口不能因坐标碰巧存在而成为有效证据。"""
    status = row.get('status', 'missing')
    reason = row.get('missing_reason')
    if status not in ('exact', 'interpolated'):
        return None, reason or 'missing_track_point'
    if method == 'source_times_only' and status != 'exact':
        return None, 'source_time_not_exact'
    point = row.get('point') or row
    latitude = point.get('latitude_deg_n', point.get('latitude'))
    longitude = point.get('longitude_deg_e', point.get('longitude'))
    try:
        latitude, longitude = float(latitude), float(longitude)
    except (ValueError, TypeError):
        return None, 'invalid_track_coordinates'
    if not (np.isfinite(latitude) and -90 <= latitude <= 90 and np.isfinite(longitude) and -180 <= longitude <= 360):
        return None, 'invalid_track_coordinates'
    gap = row.get('source_gap_hours', point.get('source_gap_hours'))
    if status == 'interpolated':
        if gap is None or not np.isfinite(float(gap)) or not 0 < float(gap) <= max_source_gap_hours:
            return None, 'interpolation_gap_exceeds_limit_or_unknown'
        fraction = row.get('interpolation_fraction', point.get('interpolation_fraction'))
        if fraction is None or not 0 < float(fraction) < 1:
            return None, 'interpolation_outside_source_bracket'
    refs = point.get('source_point_refs', row.get('source_point_refs', []))
    return {
        'latitude': latitude, 'longitude': longitude, 'status': status,
        'point_kind': point.get('point_kind', 'source_fix' if status == 'exact' else 'interpolated'),
        'source_point_refs': deepcopy(refs),
        'method_version': row.get('method_version', point.get('interpolation_version')),
        'interpolation_version': point.get('interpolation_version', row.get('method_version')),
        'source_gap_hours': gap,
        'interpolation_fraction': row.get('interpolation_fraction', point.get('interpolation_fraction')),
    }, None


def _identity(event):
    event_id = event.get('event_id', event.get('event_version_id', event.get('local_event_id', event.get('catalog_id'))))
    if event_id is None:
        raise ValueError('Published event requires a stable event identity')
    result = {'event_id': event_id}
    for name in ('catalog_id', 'event_version_id', 'local_event_id', 'run_id', 'cycle_id'):
        if name in event:
            result[name] = event[name]
    return result


def _choose_path(paths, by_id, node_times):
    # 优先最多支持节点，再最长跨度，最后确定性节点顺序，便于独立回查。
    return max(paths, key=lambda path: (len(path), _hours(node_times[path[0]], node_times[path[-1]]),
                                       tuple(str(by_id[node]['node_id']) for node in path)))


def _support_path(nodes, children, evidence, *, method, max_source_gap_hours, node_step_hours):
    """DAG 动态规划；每个状态只来自一条真实路径，不把分支节点计数相加。"""
    by_id = {node['node_id']: node for node in nodes}
    node_times = {key: _time(node['time_utc']) for key, node in by_id.items()}
    ordered = sorted(by_id, key=lambda key: (node_times[key], str(key)))
    supported = {key for key, row in evidence.items() if row['associated_node']}
    if not supported:
        return [], [], []
    # 这里的时间层包括所有已知源fix，即使此层对象没有通过面积比例也不能跳过。
    known_layers = sorted({node_times[key] for key, row in evidence.items() if row['track_known']})
    layer_next = {left: right for left, right in zip(known_layers, known_layers[1:])}
    predecessors = defaultdict(list)
    witnesses = {}
    for source in ordered:
        if source not in supported:
            continue
        if method == 'bounded_interpolation':
            for target in children[source]:
                if target in supported and _hours(node_times[source], node_times[target]) == node_step_hours:
                    predecessors[target].append(source)
                    witnesses[source, target] = [source, target]
            continue
        target_time = layer_next.get(node_times[source])
        if target_time is None or _hours(node_times[source], target_time) > max_source_gap_hours:
            continue
        # source-only 可越过一个无精确路径点的3h时次，但必须逐条走原事件边。
        frontier = {source: [source]}
        for current in ordered:
            if current not in frontier or node_times[current] >= target_time:
                continue
            for target in children[current]:
                if node_times[target] > target_time:
                    continue
                path = frontier[current] + [target]
                if target not in frontier:
                    frontier[target] = path
        for target, graph_path in frontier.items():
            if target in supported and node_times[target] == target_time:
                predecessors[target].append(source)
                witnesses[source, target] = graph_path
    best = {}
    for key in ordered:
        if key in supported:
            best[key] = _choose_path([best[parent] + [key] for parent in predecessors[key]] + [[key]], by_id, node_times)
    support = _choose_path(list(best.values()), by_id, node_times)
    graph_path = [support[0]]
    for source, target in zip(support, support[1:]):
        graph_path.extend(witnesses[source, target][1:])
    supporting_edges = [{'source': left, 'target': right} for left, right in zip(graph_path, graph_path[1:])]
    return support, graph_path, supporting_edges


def associate_events(events, nodes, edges, grid_latitude, grid_longitude, cell_area_km2,
                     aligned_candidates, *, method, version=ASSOCIATION_VERSION,
                     radius_km=800, minimum_area_fraction=0.5, minimum_consecutive_nodes=3,
                     max_source_gap_hours=6, node_step_hours=3):
    """返回独立的 events/link 证据表，输入的已发布事件及其图绝不原地修改。

    ``aligned_candidates`` 是 align_track 返回的 track 字典列表，或
    ``{storm_id: alignment_rows}``。每个节点需有 node_id、time_utc、cells（格点
    展平索引），以及 event_id；也可在 event.node_ids 指定节点。坐标和面积为同一
    网格的展平数组/同形网格。known_time_fraction 以不同的事件时次为分母，不把分支
    数目误算成时间覆盖。coverage 只描述传入候选的时间覆盖，不宣称候选清单完整。
    """
    if method not in METHODS:
        raise ValueError(f'Unsupported association method: {method}')
    if not (radius_km > 0 and 0 < minimum_area_fraction <= 1 and minimum_consecutive_nodes >= 1
            and max_source_gap_hours > 0 and node_step_hours > 0):
        raise ValueError('Invalid association rules')
    lat, lon, area = (np.asarray(value, dtype=float).ravel() for value in (grid_latitude, grid_longitude, cell_area_km2))
    if not (len(lat) == len(lon) == len(area)) or not (np.isfinite(lat).all() and np.isfinite(lon).all()
                                                          and np.isfinite(area).all() and (area > 0).all()):
        raise ValueError('Grid coordinates and positive cell areas must be finite and equal length')
    node_list, edge_list, event_list = list(nodes), list(edges), list(events)
    by_id = {node['node_id']: node for node in node_list}
    if len(by_id) != len(node_list):
        raise ValueError('Duplicate node_id')
    event_ids = [_identity(event)['event_id'] for event in event_list]
    if len(set(event_ids)) != len(event_ids):
        raise ValueError('Duplicate published event_id')
    tracks = _candidates(aligned_candidates)
    links, summaries = [], []
    rules = {'radius_km': float(radius_km), 'minimum_component_area_fraction_in_radius': float(minimum_area_fraction),
             'minimum_consecutive_associated_nodes_on_directed_path': int(minimum_consecutive_nodes),
             'maximum_source_gap_hours': float(max_source_gap_hours), 'event_node_step_hours': float(node_step_hours)}
    for event in event_list:
        identity = _identity(event)
        if event.get('node_ids') is not None:
            try:
                selected = [by_id[key] for key in event['node_ids']]
            except KeyError as error:
                raise ValueError('Event references an unknown node') from error
        else:
            selected = [node for node in node_list if node.get('event_id') == identity['event_id'] or
                        (event.get('local_event_id') is not None and node.get('local_event_id') == event['local_event_id'])]
        selected = sorted(selected, key=lambda node: (_time(node['time_utc']), str(node['node_id'])))
        selected_ids = {node['node_id'] for node in selected}
        node_times = {node['node_id']: _time(node['time_utc']) for node in selected}
        times = sorted(set(node_times.values()))
        children = {key: [] for key in selected_ids}
        for edge in edge_list:
            source, target = edge['source'], edge['target']
            if source in selected_ids and target in selected_ids:
                if _hours(node_times[source], node_times[target]) != node_step_hours:
                    raise ValueError('Event edges must move forward by one original event time step')
                children[source].append(target)
        for node in selected:
            cells = np.asarray(node['cells'])
            if cells.ndim != 1 or not np.issubdtype(cells.dtype, np.integer) or len(cells) == 0:
                raise ValueError('Each published node needs nonempty integer flat cell indexes')
            if cells.min() < 0 or cells.max() >= len(area) or len(np.unique(cells)) != len(cells):
                raise ValueError('Node cell indexes must be unique and inside the grid')
        event_links = []
        for track in tracks:
            lookup = {}
            for row in track['alignment']:
                stamp = _time(row['valid_time_utc'])
                if stamp in lookup:
                    raise ValueError('Duplicate aligned track time')
                lookup[stamp] = row
            evidence = {}
            for node in selected:
                key = node['node_id']
                aligned = lookup.get(node_times[key], {})
                point, missing_reason = _point(aligned, method, max_source_gap_hours)
                cells = np.asarray(node['cells'], dtype=int)
                distances = _distance(lat[cells], lon[cells], point['latitude'], point['longitude']) if point else None
                fraction = float(area[cells][distances <= radius_km].sum() / area[cells].sum()) if point else None
                evidence[key] = {
                    'node_id': key, 'time_utc': _utc(node_times[key]), 'track_known': point is not None,
                    'track_status': point['status'] if point else 'missing', 'missing_reason': missing_reason,
                    'object_area_km2': float(area[cells].sum()), 'cell_count': int(len(cells)),
                    'area_fraction_within_radius': fraction,
                    'associated_node': point is not None and fraction >= minimum_area_fraction,
                    'minimum_center_distance_km': float(distances.min()) if point else None,
                    'point': point,
                }
            support, graph_path, supporting_edges = _support_path(selected, children, evidence, method=method,
                max_source_gap_hours=max_source_gap_hours, node_step_hours=node_step_hours)
            known_times = {node_times[key] for key, row in evidence.items() if row['track_known']}
            known_fraction = len(known_times) / len(times) if times else 0.0
            supported = len(support) >= minimum_consecutive_nodes
            coverage = 'full' if times and len(known_times) == len(times) else 'partial'
            status = 'supported' if supported else ('insufficient_evidence' if coverage == 'full' else 'unknown')
            link = {
                **identity, 'storm_id': track['storm_id'], 'track_id': track['track_id'],
                'association_version': version, 'method': method, 'association_status': status,
                'rules': deepcopy(rules), 'candidate_coverage': coverage,
                'coverage_reason': 'all_event_times_known' if coverage == 'full' else ('no_event_nodes' if not times else
                                   'no_known_event_times' if not known_times else 'some_event_times_unknown'),
                'known_event_times': len(known_times), 'event_time_count': len(times),
                'known_time_fraction': known_fraction,
                'known_times_utc': [_utc(value) for value in sorted(known_times)],
                'node_evidence': list(evidence.values()),
                'max_associated_path_nodes': len(support), 'support_node_ids': support,
                'support_graph_node_ids': graph_path, 'support_graph_edges': supporting_edges,
                'support_duration_hours': _hours(node_times[support[0]], node_times[support[-1]]) if support else 0.0,
                'support_times_utc': [_utc(node_times[key]) for key in support],
                'scope': 'at_least_one_directed_path_within_the_published_event',
                'excludes_typhoon': False,
            }
            for key in ('track_type', 'agency', 'source_refs', 'issue_time_utc', 'received_at_utc',
                        'archived_at_utc', 'bulletin_id', 'as_of_utc', 'evidence_mode',
                        'locally_held_at_as_of', 'availability_basis', 'availability_label',
                        'selection_evidence', 'registry_version', 'alignment_mode', 'alignment_method_version',
                        'interpolation_version', 'storm_name', 'storm_name_en', 'identity_mapping'):
                if key in track:
                    link[key] = deepcopy(track[key])
            links.append(link)
            event_links.append(link)
        supported_ids = sorted({row['storm_id'] for row in event_links if row['association_status'] == 'supported'}, key=str)
        candidate_ids = sorted({row['storm_id'] for row in event_links}, key=str)
        if not event_links:
            coverage, coverage_reason, status = 'no_candidates', 'no_candidate_tracks_supplied', 'unknown'
        else:
            coverage = 'full' if all(row['candidate_coverage'] == 'full' for row in event_links) else 'partial'
            coverage_reason = 'all_supplied_candidates_cover_all_event_times' if coverage == 'full' else 'one_or_more_candidates_have_unknown_event_times'
            status = ('multiple_candidate_support' if len(supported_ids) > 1 else 'single_candidate_support' if supported_ids
                      else 'insufficient_evidence' if coverage == 'full' else 'unknown')
        summaries.append({
            **identity, 'association_version': version, 'method': method, 'association_status': status,
            'candidate_storm_ids': candidate_ids, 'supported_storm_ids': supported_ids,
            'candidate_count': len(candidate_ids), 'candidate_track_count': len(event_links),
            'supported_candidate_count': len(supported_ids), 'candidate_coverage': coverage,
            'coverage_reason': coverage_reason, 'candidate_registry_completeness': 'not_asserted',
            'association_scope': 'support_among_supplied_candidates_without_event_duplication',
            'excludes_typhoon': False,
        })
    return {'association_version': version, 'method': method, 'rules': rules, 'events': summaries, 'links': links}


def compare_association_methods(events, nodes, edges, grid_latitude, grid_longitude, cell_area_km2,
                                source_candidates, interpolated_candidates, *, default_method=None, **rules):
    """同一已发布事件/图运行两种方法，只报告差异；不自动用评估结果选默认。"""
    if default_method is not None and default_method not in METHODS:
        raise ValueError('Unknown default method')
    events, nodes, edges = list(events), list(nodes), list(edges)
    results = {}
    for method, candidates in zip(METHODS, (source_candidates, interpolated_candidates)):
        results[method] = associate_events(events, nodes, edges, grid_latitude, grid_longitude, cell_area_km2,
                                          candidates, method=method, **rules)
    comparisons = []
    for source, interpolated in zip(results[METHODS[0]]['events'], results[METHODS[1]]['events']):
        comparisons.append({
            'event_id': source['event_id'],
            'source_times_only_status': source['association_status'],
            'bounded_interpolation_status': interpolated['association_status'],
            'source_times_only_supported_storm_ids': source['supported_storm_ids'],
            'bounded_interpolation_supported_storm_ids': interpolated['supported_storm_ids'],
            'support_changed': source['supported_storm_ids'] != interpolated['supported_storm_ids'],
            'status_changed': source['association_status'] != interpolated['association_status'],
        })
    return {'association_version': rules.get('version', ASSOCIATION_VERSION), 'default_method': default_method,
            'default_selection': 'caller_frozen_from_development_evidence' if default_method else 'not_selected',
            'methods': results, 'comparisons': comparisons}
