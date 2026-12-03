"""单轮结果独立回算：SciPy 连通标记、图分量、源值峰值和球面面积。"""
import numpy as np
from scipy import ndimage
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from shapely import intersects_xy
from shapely.geometry import shape

from .forecast_adapter import require
from .forecast_events import AREA_FRACTION_ATOL


def verify_result(ds, masks, result, contract):
    cfg = contract['event_rule']
    for name in ds.variables:
        np.testing.assert_equal(masks[name].values, ds[name].values)
    require(masks.joint_valid.dims == ds.joint_valid.dims, '原掩膜维度变化')
    wind = (ds.wind_analysis_valid.values == 1) & (ds.u10_speed.values >= ds.wind_threshold_ms.values)
    wave = (ds.wave_analysis_valid.values == 1) & (ds.hs.values >= ds.hs_threshold_m.values)
    core = wind & wave & (ds.analysis_valid.values == 1)
    for name, expected in [('wind_exceedance', wind), ('wave_exceedance', wave), ('joint_exceedance', core)]:
        np.testing.assert_array_equal(masks[name], expected)
    labels, eventmask = masks.component_id.values, masks.event_number.values
    nt, ny, nx = labels.shape
    periodic = nx > 1 and np.isclose(nx * float(ds.longitude.values[1] - ds.longitude.values[0]), 360.)
    expected_nodes = {}
    small_count = 0
    for t in range(nt):
        independent, n = ndimage.label(core[t], structure=ndimage.generate_binary_structure(2, 1))
        if periodic:
            parent = list(range(n+1))
            def find(i):
                while parent[i] != i:
                    parent[i] = parent[parent[i]]
                    i = parent[i]
                return i
            for left, right in zip(independent[:, 0], independent[:, -1]):
                if left and right:
                    parent[find(int(right))] = find(int(left))
            lookup = np.array([find(i) for i in range(n+1)])
            independent = lookup[independent]
        for k in np.unique(independent[independent > 0]):
            cells = independent == k
            ids = np.unique(labels[t][cells])
            if cells.sum() < cfg['minimum_component_cells']:
                small_count += 1
                require(ids.tolist() == [0], '小对象未排除')
            else:
                require(len(ids) == 1 and ids[0] > 0, '连通对象被错误拆分或遗漏')
                node_id = int(ids[0])
                require(node_id not in expected_nodes, '逐时对象编号重复')
                np.testing.assert_array_equal(labels[t] == node_id, cells)
                # Store occupied indices, rather than one full spatial mask per object.
                expected_nodes[node_id] = (t, np.flatnonzero(cells))
        require(not np.any(labels[t][~core[t]]), '非超阈格点出现标签')
    require(sorted(expected_nodes) == list(range(1, len(expected_nodes)+1)), '对象编号不连续')
    nodes = {n['node_id']: n for n in result['nodes']}
    require(set(nodes) == set(expected_nodes), '节点表与掩膜不符')
    # 使用余弦差等价公式独立计算球面单元面积。
    latitude, longitude = np.meshgrid(ds.latitude.values, ds.longitude.values, indexing='ij')
    upper_colatitude = np.maximum(90 - latitude - .25, 0.)
    lower_colatitude = np.minimum(90 - latitude + .25, 180.)
    area = 6371.0088 ** 2 * np.deg2rad(.5) * (
        np.cos(np.deg2rad(upper_colatitude)) - np.cos(np.deg2rad(lower_colatitude)))
    flat_area = area.ravel()
    flat_lat, flat_lon = latitude.ravel(), longitude.ravel()
    centers = {}
    areas = {}
    for n, (_, cells) in expected_nodes.items():
        weights = flat_area[cells]
        areas[n] = weights.sum()
        np.testing.assert_allclose(nodes[n]['area_km2'], areas[n], rtol=1e-10)
        require(nodes[n]['cell_count'] == len(cells), '节点格点数错误')
        longitude_center = (np.rad2deg(np.angle(np.sum(weights * np.exp(1j * np.deg2rad(flat_lon[cells]))))) % 360
                            if periodic else np.average(flat_lon[cells], weights=weights))
        centers[n] = (np.average(flat_lat[cells], weights=weights), longitude_center)
    def km(lat1, lon1, lat2, lon2):
        y1, x1, y2, x2 = [np.deg2rad(v) for v in (lat1, lon1, lat2, lon2)]
        h = np.sin((y2-y1)/2)**2 + np.cos(y1)*np.cos(y2)*np.sin((x2-x1)/2)**2
        return 12742.0176 * np.arctan2(np.sqrt(np.clip(h, 0, 1)), np.sqrt(np.clip(1-h, 0, 1)))
    expected_edges = {}
    by_time = [[] for _ in range(nt)]
    for node, (t, cells) in expected_nodes.items():
        by_time[t].append((node, cells))
    tr = cfg['tracking']
    for left, (t, lm) in expected_nodes.items():
        if t == nt - 1:
            continue
        for right, rm in by_time[t+1]:
            center = float(km(*centers[left], *centers[right]))
            primary_center = center <= tr['maximum_centroid_distance_km_when_overlapping']
            fallback_center = center <= tr['fallback_centroid_distance_km']
            if not (primary_center or fallback_center):
                continue
            common = np.intersect1d(lm, rm, assume_unique=True)
            smaller_area, larger_area = sorted((areas[left], areas[right]))
            overlap = float(flat_area[common].sum() / smaller_area)
            ratio = float(smaller_area / larger_area)
            primary = overlap >= tr['minimum_overlap'] - AREA_FRACTION_ATOL and primary_center
            fallback_candidate = fallback_center and ratio >= tr['fallback_minimum_area_ratio'] - AREA_FRACTION_ATOL
            if not (primary or fallback_candidate):
                continue
            nearest = 0. if common.size else float(km(flat_lat[lm][:, None], flat_lon[lm][:, None],
                                                       flat_lat[rm][None, :], flat_lon[rm][None, :]).min())
            fallback = fallback_candidate and nearest <= tr['fallback_minimum_cell_center_distance_km']
            if primary or fallback:
                expected_edges[left, right] = ('overlap' if primary else 'fallback', overlap, center, nearest, ratio)
    edges = {(e['source'], e['target']): e for e in result['edges']}
    require(len(edges) == len(result['edges']) and edges.keys() == expected_edges.keys(), '连接边缺失或多余')
    for pair, values in expected_edges.items():
        edge = edges[pair]
        require(edge['method'] == values[0], '连接类型不符')
        np.testing.assert_allclose([edge[k] for k in ('overlap_fraction', 'centroid_distance_km', 'nearest_cell_distance_km', 'area_ratio')], values[1:], rtol=1e-9, atol=1e-8)
    parents = {n: [left for left, right in edges if right == n] for n in nodes}
    path = {}
    associated_path = {}
    for n in sorted(nodes):
        path[n] = 1 + max((path[p] for p in parents[n]), default=0)
        require(nodes[n]['path_length'] == path[n], '连续路径长度错误')
        t, cells = expected_nodes[n]
        point = result['track_alignment']['rows'][t]['point']
        associated = False
        require(nodes[n]['track_known'] == (point is not None), '路径已知状态错误')
        if point:
            within = km(flat_lat[cells], flat_lon[cells], point['latitude_deg_n'], point['longitude_deg_e']) <= cfg['typhoon_association']['radius_km']
            fraction = float(flat_area[cells][within].sum() / areas[n])
            np.testing.assert_allclose(nodes[n]['area_fraction_within_radius'], fraction)
            associated = fraction >= cfg['typhoon_association']['minimum_component_area_fraction_in_radius']
        else:
            require(nodes[n]['area_fraction_within_radius'] is None, '未知路径被当作确定值')
        associated_path[n] = (1 + max((associated_path[p] for p in parents[n]), default=0)) if associated else 0
        require(nodes[n]['associated_path_length'] == associated_path[n], '关联路径长度错误')
        # 用四邻域膨胀独立核查缺资料边界。
        footprint_mask = np.zeros((ny, nx), dtype=bool)
        footprint_mask.flat[cells] = True
        neighbors = ndimage.binary_dilation(footprint_mask, structure=ndimage.generate_binary_structure(2, 1)) & ~footprint_mask
        if periodic:
            neighbors = ndimage.binary_dilation(np.pad(footprint_mask, ((0,0),(1,1)), mode='wrap'),
                                                structure=ndimage.generate_binary_structure(2,1))[:,1:-1] & ~footprint_mask
        support = ds.analysis_valid.values[t] == 1
        require(nodes[n]['analysis_boundary_touched'] == bool((neighbors & ~support).any()), '未知边界标记错误')
        require(nodes[n]['threshold_gap_boundary_touched'] == bool((neighbors & ~support & (ds.joint_valid.values[t] == 1)).any()), '阈值缺口标记错误')
    expected_groups = []
    if nodes:
        row = [left-1 for left, right in edges]
        col = [right-1 for left, right in edges]
        graph = csr_matrix((np.ones(len(row)), (row, col)), shape=(len(nodes), len(nodes)))
        count, groups = connected_components(graph, directed=True, connection='weak')
        for group_id in range(count):
            group = np.flatnonzero(groups == group_id) + 1
            ts = [expected_nodes[int(n)][0] for n in group]
            if max(path[int(n)] for n in group) >= cfg['minimum_consecutive_nodes_on_directed_path'] and (max(ts)-min(ts))*3 >= cfg['minimum_sampled_span_hours']:
                expected_groups.append(frozenset(group.tolist()))
    require(set(expected_groups) == {frozenset(e['node_ids']) for e in result['events']} and len(expected_groups) == len(result['events']), '保留事件族错误')
    accounted = np.zeros_like(eventmask)
    for event in result['events']:
        number = event['event_number']
        mask = np.zeros_like(eventmask, dtype=bool)
        for n in event['node_ids']:
            t, cells = expected_nodes[n]
            mask[t].flat[cells] = True
        np.testing.assert_array_equal(eventmask == number, mask)
        accounted[mask] = number
        ts = np.flatnonzero(mask.any(axis=(1, 2)))
        associated = max(associated_path[n] for n in event['node_ids']) >= cfg['typhoon_association']['minimum_consecutive_associated_nodes_on_directed_path']
        status = 'associated' if associated else ('unknown' if any(not nodes[n]['track_known'] for n in event['node_ids']) else 'insufficient_evidence')
        require(event['association_status'] == status, '事件关联状态错误')
        if not associated:
            require(event['storm_id'] is None, '未满足关联条件却赋予确定台风身份')
        require(event['sampled_span_hours'] == (ts[-1]-ts[0])*3, '事件跨度错误')
        np.testing.assert_allclose(event['maximum_instant_area_km2'], (mask*area).sum(axis=(1, 2)).max(), rtol=1e-10)
        np.testing.assert_allclose(event['union_area_km2'], area[mask.any(axis=0)].sum(), rtol=1e-10)
        for name, variable in [('wind_peak', 'u10_speed'), ('wave_peak', 'hs')]:
            peak = event[name]
            values = ds[variable].values
            require(peak['value'] == float(values[mask].max()), '峰值与源数据不符')
            tied = np.argwhere(mask & (values == peak['value']))
            np.testing.assert_array_equal(peak['tied_grid_indices'], tied)
            ti, yi, xi = tied[0]
            require(peak['latitude'] == ds.latitude.values[yi] and peak['longitude'] == ds.longitude.values[xi], '峰值位置错误')
            require(peak['time_utc'] == str(ds.valid_time.values[ti].astype('datetime64[s]')) + 'Z', '峰值时刻错误')
    np.testing.assert_array_equal(accounted, eventmask)
    features = result['geojson']['features']
    require(len(features) == len(nodes), '轮廓个数不符')
    seen_features = set()
    for feature in features:
        n = feature['properties']['node_id']
        require(n not in seen_features, '重复轮廓')
        seen_features.add(n)
        _, cells = expected_nodes[n]
        geom = shape(feature['geometry'])
        require(geom.is_valid, '无效几何')
        actual = intersects_xy(geom, longitude, latitude)
        np.testing.assert_array_equal(np.flatnonzero(actual), cells)
    require(result['summary']['rejected_small_components'] == small_count, '排除小对象数错误')
    return {'status': 'passed', 'independent_connectivity': 'scipy.ndimage four-neighbor',
            'independent_family_graph': 'scipy.sparse weak components', 'event_count': len(result['events']),
            'node_count': len(nodes), 'edge_count': len(edges), 'geojson_grid_roundtrip': 'passed',
            'original_fields_and_validity': 'unchanged', 'source_peak_and_spherical_area_recalculation': 'passed'}
