"""Audit the 2026112018 forecast and compare tracking distances without republishing it."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.member_b.identify_events import components, distance, link
from src.member_b.vis_publish import digest, read, write


def families(nodes, edges, cfg):
    parents = {n['node_id']: [] for n in nodes}
    children = {n['node_id']: [] for n in nodes}
    longest = {}
    for a, b in edges:
        parents[b].append(a)
        children[a].append(b)
    for n in nodes:
        i = n['node_id']
        longest[i] = 1 + max((longest[a] for a in parents[i]), default=0)
    seen, accepted = set(), []
    for n in nodes:
        i = n['node_id']
        if i in seen:
            continue
        seen.add(i)
        stack, group = [i], []
        while stack:
            i = stack.pop()
            group.append(i)
            for other in parents[i] + children[i]:
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
        ts = sorted({nodes[i-1]['t'] for i in group})
        span = 3 * (ts[-1] - ts[0])
        if (max(longest[i] for i in group) >= cfg['minimum_consecutive_nodes_on_directed_path']
                and span >= cfg['minimum_sampled_span_hours']):
            accepted.append({'node_ids': sorted(group), 'time_count': len(ts), 'span_hours': span})
    return accepted


def audit(cycle, output):
    entry = read(ROOT / 'outputs/member_B_expanded_forecasts/cycles.json')['cycles'][cycle]
    manifest_path = ROOT / entry['manifest_path']
    assert digest(manifest_path) == entry['manifest_sha256']
    manifest = read(manifest_path)
    assert manifest['run_id'] == entry['run_id']
    context_id = 'expanded-forecast-' + cycle
    folder = manifest_path.parent / manifest['contexts'][context_id]['path']
    rule_ref = manifest['identity']['event_rule']
    assert digest(ROOT / rule_ref['path']) == rule_ref['sha256'], 'Frozen rule changed'
    cfg = read(ROOT / rule_ref['path'])['event_rule']
    for name in ('events.json', 'event_series.json', 'objects.geojson', 'frames.nc'):
        rel = (folder / name).relative_to(manifest_path.parent).as_posix()
        assert digest(folder / name) == manifest['files'][rel], f'Publication changed: {name}'
    events = [e['source_events'][0] for e in read(folder / 'events.json')]
    series = read(folder / 'event_series.json')
    properties = {f['properties']['node_id']: f['properties']
                  for f in read(folder / 'objects.geojson')['features']}
    variables = ['component_id', 'event_number', 'cell_area_km2', 'analysis_valid',
                 'wind_exceedance', 'wave_exceedance', 'joint_exceedance']
    with xr.open_dataset(folder / 'frames.nc', engine='h5netcdf') as source:
        ds = source[variables].load()
    labels = ds.component_id.values
    area = ds.cell_area_km2.values.ravel()
    lat, lon = [a.ravel() for a in np.meshgrid(ds.latitude.values, ds.longitude.values, indexing='ij')]
    nt, ny, nx = labels.shape
    periodic = bool(np.isclose(nx * float(ds.longitude.values[1]-ds.longitude.values[0]), 360.))
    nodes, by_time = [], []
    for t in range(nt):
        frame = []
        for i in np.unique(labels[t]):
            if i == 0:
                continue
            cells = np.flatnonzero(labels[t].ravel() == i)
            weights = area[cells]
            clat = float(np.average(lat[cells], weights=weights))
            clon = (float(np.rad2deg(np.arctan2(np.sum(weights*np.sin(np.deg2rad(lon[cells]))),
                                              np.sum(weights*np.cos(np.deg2rad(lon[cells])))))) % 360
                    if periodic else float(np.average(lon[cells], weights=weights)))
            n = {'node_id': int(i), 't': t, 'cells': cells, 'area_km2': float(weights.sum()),
                 'latitude': clat, 'longitude': clon}
            assert len(cells) >= cfg['minimum_component_cells']
            assert i == len(nodes) + 1, 'Candidate IDs are not in chronological order'
            if i in properties:
                np.testing.assert_allclose([clat, clon], [properties[i]['latitude'], properties[i]['longitude']],
                                           rtol=0, atol=1e-10)
            nodes.append(n)
            frame.append(n)
        by_time.append(frame)
    # Rebuild ALL candidate-component graphs, including components that never entered a published event.
    # Compute expensive footprint metrics once at the largest tested distance.
    trial_limits = [200, 300, 400]
    graphs = {limit: [] for limit in trial_limits}
    tracking = {**cfg['tracking'], 'maximum_centroid_distance_km_when_overlapping': max(trial_limits)}
    cross_adjacent, cross_qualified = [], []
    for t in range(nt-1):
        for a in by_time[t]:
            for b in by_time[t+1]:
                pa, pb = properties.get(a['node_id']), properties.get(b['node_id'])
                distinct = bool(pa and pb and pa['event_id'] != pb['event_id'])
                center = float(distance(a['latitude'], a['longitude'], b['latitude'], b['longitude']))
                common = np.intersect1d(a['cells'], b['cells']) if distinct else None
                overlap = float(area[common].sum()/min(a['area_km2'], b['area_km2'])) if distinct else None
                if distinct and overlap >= cfg['tracking']['minimum_overlap'] - 1e-12:
                    ratio = min(a['area_km2'], b['area_km2']) / max(a['area_km2'], b['area_km2'])
                    cross_adjacent.append({'source': pa['local_event_id'], 'target': pb['local_event_id'],
                        'source_node_id': a['node_id'], 'target_node_id': b['node_id'],
                        'source_time_utc': pa['time_utc'], 'target_time_utc': pb['time_utc'],
                        'overlap_fraction': overlap, 'centroid_distance_km': center, 'area_ratio': ratio,
                        'source_outdegree': pa['outdegree'], 'target_indegree': pb['indegree'],
                        'unlinked_reason': 'overlap_centroid_distance_above_200km_and_fallback_centroid_above_150km'})
                if center > max(trial_limits) + 1e-8:
                    continue
                method, ov, cd, near, ratio = link(a, b, area, lat, lon, tracking, area_fraction_atol=1e-12)
                fallback = (cd <= cfg['tracking']['fallback_centroid_distance_km']
                    and near <= cfg['tracking']['fallback_minimum_cell_center_distance_km']
                    and ratio >= cfg['tracking']['fallback_minimum_area_ratio'] - 1e-12)
                for limit in trial_limits:
                    qualifying = ((ov >= tracking['minimum_overlap'] - 1e-12 and cd <= limit) or fallback)
                    if qualifying:
                        graphs[limit].append((a['node_id'], b['node_id']))
                        if distinct and limit == 200:
                            cross_qualified.append([a['node_id'], b['node_id']])
    baseline_groups = {tuple(e['node_ids']) for e in events}
    experiments = []
    for limit in trial_limits:
        accepted = families(nodes, graphs[limit], cfg)
        if limit == 200:
            assert {tuple(f['node_ids']) for f in accepted} == baseline_groups, 'Baseline graph differs'
        lookup = {i: j for j, group in enumerate(accepted) for i in group['node_ids']}
        original_group_counts = Counter(lookup[e['node_ids'][0]] for e in events)
        samples = {}
        for suffixes in [('C040', 'C051'), ('C009', 'C039'), ('C038', 'C068')]:
            members = [[e['node_ids'][0] for e in events if e['local_event_id'].endswith(s)][0] for s in suffixes]
            samples[' → '.join(suffixes)] = bool(lookup[members[0]] == lookup[members[1]])
        experiments.append({'overlap_centroid_limit_km': limit, 'event_count': len(accepted),
            'six_hour_family_count': sum(f['span_hours'] == 6 for f in accepted),
            'longest_span_hours': max(f['span_hours'] for f in accepted), 'edge_count': len(graphs[limit]),
            'trial_families_containing_original_published_events': len(original_group_counts),
            'newly_qualifying_families_from_previously_discarded_nodes': len(accepted)-len(original_group_counts),
            'trial_families_merging_multiple_original_events': sum(n > 1 for n in original_group_counts.values()),
            'example_pairs_in_same_family': samples, 'families': accepted})
    assert not cross_qualified, 'Qualifying adjacent edge split across published events'
    active = [sum(rows[t]['event_status'] == 'active' for rows in series.values()) for t in range(nt)]
    spans = np.asarray([e['sampled_span_hours'] for e in events])
    source = next(n for n in properties.values() if n['local_event_id'].endswith('C009') and n['outdegree'] == 0)
    target = next(n for n in properties.values() if n['local_event_id'].endswith('C039') and n['indegree'] == 0)
    a, b = nodes[source['node_id']-1], nodes[target['node_id']-1]
    common = np.intersect1d(a['cells'], b['cells'])
    gap = []
    for t in range(a['t']+1, b['t']):
        common_set = set(common.tolist())
        small = []
        for comp in components(ds.joint_exceedance.values[t].astype(bool), periodic_longitude=periodic):
            cells = np.ravel_multi_index(comp.T, (ny, nx))
            hits = len(common_set.intersection(cells.tolist()))
            if hits:
                small.append({'component_cell_count': len(cells), 'common_cells': hits})
        gap.append({'frame_index': t, 'valid_time_utc': str(ds.valid_time.values[t]),
                    'common_footprint_cell_count': len(common),
                    'common_cells_analysis_valid': int(ds.analysis_valid.values[t].ravel()[common].sum()),
                    'common_cells_joint_exceedance': int(ds.joint_exceedance.values[t].ravel()[common].sum()),
                    'intersecting_four_neighbor_components': small})
    endpoints = [c for c in cross_adjacent if c['source_outdegree'] == 0 and c['target_indegree'] == 0]
    endpoints.sort(key=lambda c: -c['overlap_fraction']*c['area_ratio'])
    report = {'status': 'passed', 'cycle': cycle, 'publication': entry,
        'rule_reference': rule_ref, 'domain_id': entry['domain_id'],
        'grid_shape': [ny, nx], 'latitude_extent': [float(ds.latitude.min()), float(ds.latitude.max())],
        'longitude_extent': [float(ds.longitude.min()), float(ds.longitude.max())],
        'periodic_longitude': periodic, 'frame_count': nt, 'forecast_span_hours': 3*(nt-1),
        'represented_area_km2': float(area.sum()), 'event_count': len(events), 'candidate_node_count': len(nodes),
        'single_frame_event_count': int(sum(e['time_count'] == 1 for e in events)),
        'duration_hours': {'minimum': float(spans.min()), 'median': float(np.median(spans)), 'maximum': float(spans.max())},
        'duration_histogram': dict(sorted(Counter(map(float, spans)).items())),
        'active_event_counts_by_frame': active, 'maximum_simultaneous_events': max(active),
        'families_with_split_nodes': sum(e['split_nodes'] > 0 for e in events),
        'families_with_merge_nodes': sum(e['merge_nodes'] > 0 for e in events),
        'wind_peak_hemisphere_event_counts': {'north_including_equator': sum(e['wind_peak']['latitude'] >= 0 for e in events),
                                             'south': sum(e['wind_peak']['latitude'] < 0 for e in events)},
        'adjacent_cross_family_overlap_pairs': len(cross_adjacent),
        'adjacent_cross_family_unique_event_pairs': len({(c['source'],c['target']) for c in cross_adjacent}),
        'missed_qualifying_adjacent_cross_family_edges': cross_qualified,
        'strong_endpoint_break_examples': endpoints[:8],
        'small_component_gap_example': {'source': source['local_event_id'], 'target': target['local_event_id'],
            'source_time_utc': source['time_utc'], 'target_time_utc': target['time_utc'],
            'overlap_fraction': float(area[common].sum()/min(a['area_km2'], b['area_km2'])),
            'centroid_distance_km': float(distance(a['latitude'],a['longitude'],b['latitude'],b['longitude'])),
            'intermediate_frames': gap, 'reason': 'intermediate_joint_core_splits_into_components_smaller_than_four_cells; no_gap_bridging_in_frozen_rule'},
        'sensitivity_experiment': {'status': 'experimental_not_published',
            'candidate_scope': 'all original candidate components, including discarded short families',
            'baseline_node_groups_exactly_match_publication': True,
            'changed_parameter_only': 'tracking.maximum_centroid_distance_km_when_overlapping',
            'unchanged': ['P95 thresholds', 'minimum component 4 cells', '4-neighbor components',
                          'minimum overlap 0.2', 'fallback conditions', 'adjacent time frames only',
                          'minimum directed path 3 nodes', 'minimum sampled span 6 hours'],
            'trials': experiments},
        'conclusion': 'No adjacent-time linking implementation defect found. Global catalog scope and conservative tracking thresholds explain large count and fragmentation; lower count does not establish greater physical accuracy.',
        'formal_rules_or_publication_modified': False}
    output.mkdir(parents=True, exist_ok=True)
    write(output / 'event_diagnosis.json', report)
    print(json.dumps({k: report[k] for k in ['status', 'event_count', 'duration_hours', 'maximum_simultaneous_events']}, ensure_ascii=False))
    print(json.dumps([{k: v for k,v in trial.items() if k != 'families'} for trial in experiments], ensure_ascii=False))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cycle', choices=['2026112018'])
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    audit(args.cycle, args.output)
