"""单轮预报事件：复用冻结的连通/连接方法，独立处理分析支持域与路径证据。"""
import hashlib
import json

import numpy as np
import pandas as pd
import xarray as xr
from shapely.geometry import mapping

from .forecast_adapter import require
from .identify_events import R, components, link, distance
from .event_geojson import footprint

ALGORITHM_VERSION = 'forecast-events-1.0.0'
# Inclusive area-fraction limits must agree across equivalent spherical area formulas.
AREA_FRACTION_ATOL = 1e-12


def utc(value):
    return pd.Timestamp(value).isoformat() + 'Z'


def select_track(points, record, times):
    """只使用本轮指定报文的原始有效时刻；不插值或拼接后续报文。"""
    selected = [p for p in points if p['bulletin_id'] == record.get('track_bulletin_id')]
    lookup = {}
    for point in selected:
        require(point['storm_id'] == record['storm_id'], '报文台风编号不符')
        require(point['source_sha256'] == record['track_source_sha256'], '报文原文哈希与本轮引用不符')
        require(point['issue_time_utc'] == record['track_issue_time_utc'], '报文发布时间不符')
        require(point['point_kind'] in ('operational_analysis_fix', 'forecast_center'), '禁止混入事后最佳路径')
        require(np.isfinite(point['latitude_deg_n']) and -90 <= point['latitude_deg_n'] <= 90 and
                np.isfinite(point['longitude_deg_e']) and -180 <= point['longitude_deg_e'] <= 180, '路径坐标错误')
        key = pd.Timestamp(point['valid_time_utc']).tz_convert('UTC').tz_localize(None)
        require(key not in lookup, '同一报文存在重复路径有效时刻')
        lookup[key] = point
    rows = []
    for value in times:
        point = lookup.get(pd.Timestamp(value))
        rows.append({'valid_time_utc': utc(value), 'status': 'exact' if point else 'unknown_no_exact_track_point',
                     'point': point, 'historical_local_possession': 'unknown',
                     'evidence_mode': 'contemporaneous_bulletin_used_retrospectively'})
    return rows


def cell_areas(ds):
    lat, lon = np.meshgrid(ds.latitude.values, ds.longitude.values, indexing='ij')
    upper = np.minimum(lat + .25, 90.)
    lower = np.maximum(lat - .25, -90.)
    area = R ** 2 * np.deg2rad(.5) * (np.sin(np.deg2rad(upper)) - np.sin(np.deg2rad(lower)))
    return area, lat, lon


def identify(ds, contract, record, points, run_id):
    """纯计算入口；返回结果表、掩膜与逐时轮廓，允许零事件和未知路径。

    原 joint_valid 绝不替换；分析支撑来自 analysis_valid。未获得跨轮身份。
    """
    cfg = contract['event_rule']
    times = ds.valid_time.values
    require(len(times) > 0 and np.all(np.diff(times) == np.timedelta64(3, 'h')), '必须为连续3小时时间轴')
    dims = ('valid_time', 'latitude', 'longitude')
    for key in ('u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid', 'wind_threshold_ms',
                'hs_threshold_m', 'wind_analysis_valid', 'wave_analysis_valid', 'analysis_valid'):
        require(key in ds and ds[key].dims == dims, f'缺少正确维度的 {key}')
    U, H = ds.u10_speed.values, ds.hs.values
    w_ok = (ds.wind_valid.values == 1) & np.isfinite(ds.wind_threshold_ms.values) & (ds.wind_threshold_ms.values > 0)
    h_ok = (ds.wave_valid.values == 1) & np.isfinite(ds.hs_threshold_m.values) & (ds.hs_threshold_m.values > 0)
    valid = w_ok & h_ok
    require(np.array_equal(ds.wind_analysis_valid.values, w_ok.astype('uint8')) and
            np.array_equal(ds.wave_analysis_valid.values, h_ok.astype('uint8')) and
            np.array_equal(ds.analysis_valid.values, valid.astype('uint8')), '可分析掩膜不一致')
    wind = w_ok & (U >= ds.wind_threshold_ms.values)
    wave = h_ok & (H >= ds.hs_threshold_m.values)
    core = valid & wind & wave
    area, latitude, longitude = cell_areas(ds)
    af, lat, lon = area.ravel(), latitude.ravel(), longitude.ravel()
    nt, ny, nx = core.shape
    periodic = nx > 1 and np.isclose(nx * float(ds.longitude.values[1] - ds.longitude.values[0]), 360.)
    track = select_track(points, record, times)
    labels = np.zeros(core.shape, dtype='int32')
    eventmask = np.zeros_like(labels)
    nodes, by_time, discarded_components = [], [], 0
    for t in range(nt):
        frame = []
        for cells in components(core[t], periodic_longitude=periodic):
            if len(cells) < cfg['minimum_component_cells']:
                discarded_components += 1
                continue
            ix = np.ravel_multi_index(cells.T, (ny, nx))
            point = track[t]['point']
            fraction = None
            if point:
                within = distance(lat[ix], lon[ix], point['latitude_deg_n'], point['longitude_deg_e']) <= cfg['typhoon_association']['radius_km']
                fraction = float(af[ix][within].sum() / af[ix].sum())
            adjacent = {(yy, xx) for y, x in cells for yy, xx in ((y-1, x), (y+1, x), (y, x-1), (y, x+1))
                        if 0 <= yy < ny and 0 <= xx < nx}
            if periodic:
                adjacent = {(yy, xx % nx) for y, x in cells for yy, xx in ((y-1,x),(y+1,x),(y,x-1),(y,x+1)) if 0 <= yy < ny}
            support_touch = any(not valid[t, y, x] for y, x in adjacent)
            threshold_touch = any(ds.joint_valid.values[t, y, x] == 1 and not valid[t, y, x] for y, x in adjacent)
            # 相邻时次相同足迹上的未知不能解释为事件开始或消失。
            before_unknown = t > 0 and bool((~valid[t-1].ravel()[ix]).any())
            after_unknown = t < nt-1 and bool((~valid[t+1].ravel()[ix]).any())
            node = {'node_id': len(nodes) + 1, 't': t, 'time_utc': utc(times[t]), 'cells': ix,
                    'cell_count': len(ix), 'area_km2': float(af[ix].sum()),
                    'latitude': float(np.average(lat[ix], weights=af[ix])),
                    'longitude': float(np.rad2deg(np.arctan2(np.sum(af[ix]*np.sin(np.deg2rad(lon[ix]))), np.sum(af[ix]*np.cos(np.deg2rad(lon[ix]))))) % 360) if periodic else float(np.average(lon[ix], weights=af[ix])),
                    'spatial_boundary_touched': bool(((cells[:, 0] == 0) | (cells[:, 0] == ny-1) | ((cells[:, 1] == 0) & (not periodic)) | ((cells[:, 1] == nx-1) & (not periodic))).any()),
                    'analysis_boundary_touched': support_touch, 'threshold_gap_boundary_touched': threshold_touch,
                    'previous_support_unknown': before_unknown, 'next_support_unknown': after_unknown,
                    'track_known': point is not None, 'area_fraction_within_radius': fraction,
                    'associated_node': fraction is not None and fraction >= cfg['typhoon_association']['minimum_component_area_fraction_in_radius'],
                    'local_event_id': None}
            nodes.append(node)
            labels[t].ravel()[ix] = node['node_id']
            frame.append(node['node_id'])
        by_time.append(frame)
    parents = {n['node_id']: [] for n in nodes}
    children = {n['node_id']: [] for n in nodes}
    edges = []
    tracking = cfg['tracking']
    max_center = max(tracking['maximum_centroid_distance_km_when_overlapping'], tracking['fallback_centroid_distance_km'])
    for t in range(nt-1):
        right_nodes = [nodes[index-1] for index in by_time[t+1]]
        right_lat = np.array([node['latitude'] for node in right_nodes])
        right_lon = np.array([node['longitude'] for node in right_nodes])
        for left in by_time[t]:
            node = nodes[left-1]
            centers = distance(node['latitude'], node['longitude'], right_lat, right_lon)
            for i in np.flatnonzero(centers <= max_center + 1e-8):
                other = right_nodes[i]
                right = other['node_id']
                method, overlap, centroid, nearest, ratio = link(
                    node, other, af, lat, lon, tracking, area_fraction_atol=AREA_FRACTION_ATOL)
                if method:
                    edges.append({'source': left, 'target': right, 'method': method, 'overlap_fraction': overlap,
                                  'centroid_distance_km': centroid, 'nearest_cell_distance_km': nearest, 'area_ratio': ratio})
                    parents[right].append(left)
                    children[left].append(right)
    for node in nodes:
        ps, cs = parents[node['node_id']], children[node['node_id']]
        node['path_length'] = 1 + max((nodes[p-1]['path_length'] for p in ps), default=0)
        node['associated_path_length'] = (1 + max((nodes[p-1]['associated_path_length'] for p in ps), default=0)) if node['associated_node'] else 0
        node['indegree'], node['outdegree'] = len(ps), len(cs)
    seen, groups = set(), []
    for node in nodes:
        if node['node_id'] in seen:
            continue
        stack, group = [node['node_id']], []
        seen.add(node['node_id'])
        while stack:
            n = stack.pop()
            group.append(n)
            for neighbor in parents[n] + children[n]:
                if neighbor not in seen:
                    seen.add(neighbor)
                    stack.append(neighbor)
        groups.append(sorted(group))
    groups.sort(key=lambda group: min((nodes[i-1]['t'], nodes[i-1]['latitude'], nodes[i-1]['longitude']) for i in group))
    context = {'schema_version': contract['output_schema_version'], 'rule_version': contract['forecast_rule_version'],
               'algorithm_version': ALGORITHM_VERSION, 'run_id': run_id, 'cycle_id': record['cycle_id'],
               'source_id': record['source_id'], 'source_cube_sha256': record['cube_sha256'],
               'source_reference': 'input_context.json'}
    events, series = [], []

    def peak(values, mask, variable, unit):
        maximum = float(values[mask].max())
        indices = np.argwhere(mask & (values == maximum))
        t, y, x = map(int, indices[0])
        evidence = {'evidence_id': f'{run_id}:{variable}:{t}:{y}:{x}',
                    'path': record['cube_path'], 'sha256': record['cube_sha256'], 'field_or_json_pointer': variable,
                    'cycle_id': record['cycle_id'], 'valid_time': utc(times[t]),
                    'grid_indices_or_target_id': {'lead_index': t, 'latitude_index': y, 'longitude_index': x},
                    'lead_hours': int(ds.lead_hours.values[t]), 'unit': unit}
        return {'value': maximum, 'unit': unit, 'latitude': float(ds.latitude.values[y]), 'longitude': float(ds.longitude.values[x]),
                'time_utc': utc(times[t]), 'times_utc': [utc(times[t]) for t in sorted(set(indices[:, 0].tolist()))],
                'tied_grid_indices': indices.tolist(), 'evidence_refs': [evidence]}

    for group in groups:
        ns = [nodes[i-1] for i in group]
        ts = sorted(set(n['t'] for n in ns))
        span = float((times[ts[-1]] - times[ts[0]]) / np.timedelta64(1, 'h'))
        if max(n['path_length'] for n in ns) < cfg['minimum_consecutive_nodes_on_directed_path'] or span < cfg['minimum_sampled_span_hours']:
            continue
        number = len(events) + 1
        local_id = f"{record['cycle_id']}-C{number:03d}"
        version_id = hashlib.sha256(f'{run_id}:{local_id}'.encode()).hexdigest()
        for n in ns:
            n['local_event_id'] = local_id
            n['event_version_id'] = version_id
            eventmask[n['t']].ravel()[n['cells']] = number
        mask = eventmask == number
        associated = max(n['associated_path_length'] for n in ns) >= cfg['typhoon_association']['minimum_consecutive_associated_nodes_on_directed_path']
        status = 'associated' if associated else ('unknown' if any(not n['track_known'] for n in ns) else 'insufficient_evidence')
        flags = []
        for key in ('spatial_boundary_touched', 'analysis_boundary_touched', 'threshold_gap_boundary_touched', 'previous_support_unknown', 'next_support_unknown'):
            if any(n[key] for n in ns):
                flags.append(key)
        if ts[0] == 0:
            flags.append('left_time_censored')
        if ts[-1] == nt-1:
            flags.append('right_time_censored')
        if status == 'unknown':
            flags.append('incomplete_exact_track_coverage')
        for t in ts:
            frame = mask[t]
            series.append({**context, 'local_event_id': local_id, 'event_version_id': version_id, 'valid_time_utc': utc(times[t]),
                           'area_km2': float(area[frame].sum()), 'wind_peak_ms': float(U[t][frame].max()), 'wave_peak_m': float(H[t][frame].max())})
        known_ts = [t for t in ts if track[t]['point'] is not None]
        events.append({**context, 'local_event_id': local_id, 'event_version_id': version_id, 'event_number': number,
                       'forecast_family_id': None, 'cross_cycle_matching_status': 'not_performed',
                       'storm_id': record['storm_id'] if associated else None, 'candidate_storm_ids': [record['storm_id']] if record.get('storm_id') else [],
                       'start_utc': utc(times[ts[0]]), 'end_utc': utc(times[ts[-1]]), 'sampled_span_hours': span,
                       'node_ids': group, 'time_count': len(ts), 'max_path_nodes': max(n['path_length'] for n in ns),
                       'wind_peak': peak(U, mask, 'u10_speed', 'm/s'), 'wave_peak': peak(H, mask, 'hs', 'm'),
                       'maximum_instant_area_km2': float((mask * area).sum(axis=(1, 2)).max()),
                       'union_area_km2': float(area[mask.any(axis=0)].sum()),
                       'split_nodes': sum(n['outdegree'] > 1 for n in ns), 'merge_nodes': sum(n['indegree'] > 1 for n in ns),
                       'boundary_flags': flags, 'quality_flags': flags.copy(), 'association_status': status,
                       'association_evidence': {'candidate_storm_id': record.get('storm_id'), 'bulletin_id': record.get('track_bulletin_id'),
                                                'known_event_times': len(known_ts), 'event_time_count': len(ts),
                                                'known_time_fraction': len(known_ts) / len(ts),
                                                'max_associated_path_nodes': max(n['associated_path_length'] for n in ns),
                                                'required_consecutive_nodes': cfg['typhoon_association']['minimum_consecutive_associated_nodes_on_directed_path'],
                                                'evidence_mode': 'contemporaneous_bulletin_used_retrospectively',
                                                'points': [track[t]['point'] for t in known_ts]},
                       'footprint_ref': {'path': 'objects.geojson', 'filter': {'event_version_id': version_id}},
                       'mask_ref': {'path': 'event_masks.nc', 'field': 'event_number', 'label': number}})
    review = []
    for edge in edges:
        left, right = nodes[edge['source']-1], nodes[edge['target']-1]
        reasons = []
        if edge['method'] == 'fallback': reasons.append('fallback_connection')
        if left['outdegree'] > 1: reasons.append('split_branch')
        if right['indegree'] > 1: reasons.append('merge_branch')
        if reasons:
            review.append({**context, 'review_id': f"edge-{edge['source']}-{edge['target']}", 'subject_ids': [edge['source'], edge['target']],
                           'reason': reasons, 'evidence_refs': [edge], 'status': 'not_reviewed'})
    features = []
    for node in nodes:
        properties = {k: v for k, v in node.items() if k != 'cells'}
        features.append({'type': 'Feature', 'id': f"{run_id}:node-{node['node_id']}",
                         'properties': {**context, **properties},
                         'geometry': mapping(footprint(np.column_stack(np.unravel_index(node['cells'], (ny, nx))),
                                                       ds.latitude.values, ds.longitude.values))})
    masks = ds.copy(deep=True)
    for name, values in [('wind_exceedance', wind), ('wave_exceedance', wave), ('joint_exceedance', core)]:
        masks[name] = (dims, values.astype('uint8'), {'meaning': 'threshold exceedance only where matching analysis_valid is 1; 0 alone is not a non-exceedance claim'})
    masks['component_id'] = (dims, labels)
    masks['event_number'] = (dims, eventmask)
    masks.attrs.update(context, zero_label='no retained label; consult analysis_valid to distinguish unknown',
                       event_number_mapping=json.dumps({e['event_number']: e['event_version_id'] for e in events}))
    summary = {**context, 'event_count': len(events), 'node_count': len(nodes), 'edge_count': len(edges),
               'rejected_small_components': discarded_components, 'discarded_short_families': len(groups) - len(events),
               'review_items': len(review), 'track_exact_samples': sum(t['point'] is not None for t in track), 'total_samples': nt,
               'analysis_status_counts': {str(s): int((ds.analysis_status.values == s).sum()) for s in np.unique(ds.analysis_status.values)},
               'cross_cycle_matching_performed': False, 'operational_system_replay_demonstrated': False}
    return {'events': events, 'nodes': [{**context, **{k: v for k, v in n.items() if k != 'cells'}} for n in nodes],
            'edges': [{**context, **e} for e in edges], 'timeseries': series, 'review_queue': review,
            'track_alignment': {'context': context, 'rows': track}, 'summary': summary,
            'geojson': {'type': 'FeatureCollection', **context, 'features': features}, 'masks': masks}
