"""共同支持域内的事件修订；全轮统计与固定四轮趋势分开保存。"""
from itertools import combinations

import numpy as np

from .forecast_adapter import require
from .forecast_candidates import iso, distance_km
from .forecast_events import cell_areas

VERSION = 'forecast-revisions-1.0.0'


def align_window(datasets, policy):
    require(len(datasets) > 0, '缺少轮次')
    times = datasets[0].valid_time.values
    for ds in datasets:
        require(np.all(np.diff(ds.valid_time.values) == np.timedelta64(3, 'h')), '时间轴不连续')
        for axis in ('latitude', 'longitude'):
            require(np.array_equal(ds[axis], datasets[0][axis]), '网格不一致')
        times = np.intersect1d(times, ds.valid_time.values)
    aligned = [ds.sel(valid_time=times) for ds in datasets]
    support = np.logical_and.reduce([d.analysis_valid.values == 1 for d in aligned])
    union = np.logical_or.reduce([d.joint_valid.values == 1 for d in aligned])
    area, _, _ = cell_areas(datasets[0])
    denom = float((union * area).sum())
    fraction = float((support * area).sum() / denom) if denom else None
    reasons = []
    for d in aligned[1:]:
        for attr in ('source_id', 'rule_version', 'algorithm_version', 'threshold_mode', 'comparison'):
            if d.attrs[attr] != aligned[0].attrs[attr]: reasons.append('incompatible_' + attr)
        for name in ('baseline_id', 'baseline_sha256'):
            if not np.array_equal(d[name], aligned[0][name]): reasons.append('incompatible_' + name)
    if len(times) < policy['minimum_common_samples']: reasons.append('insufficient_common_samples')
    if fraction is None or fraction < policy['minimum_support_fraction']: reasons.append('insufficient_common_support')
    window = {'valid_times_utc': [iso(t) for t in times], 'sample_count': len(times),
              'sampled_span_hours': float((times[-1]-times[0])/np.timedelta64(1, 'h')) if len(times) else None,
              'support_area_fraction_of_forecast_union': fraction, 'reasons': sorted(set(reasons)),
              'status': 'not_comparable' if reasons else 'comparable',
              'excluded_times_by_cycle': {d.attrs['cycle_id']: [iso(t) for t in np.setdiff1d(d.valid_time.values, times)] for d in datasets}}
    return aligned, support, window


def snapshot(ds, event, support, policy):
    area, lat, lon = cell_areas(ds)
    raw = ds.event_number.values == event['event_number']
    mask = raw & support
    denominator = float((raw * area).sum())
    fraction = float((mask * area).sum()/denominator) if denominator else None
    reasons = []
    if not raw.any(): reasons.append('event_outside_window')
    if fraction is None or fraction < policy['minimum_support_fraction']: reasons.append('insufficient_event_support')
    if int(mask.any(axis=(1,2)).sum()) < policy['minimum_common_samples']: reasons.append('insufficient_event_samples')
    peaks = {}
    for var, unit in [('u10_speed', 'm/s'), ('hs', 'm')]:
        values = ds[var].values
        require(np.isfinite(values[mask]).all(), '支持域内存在非有限物理量')
        peak = float(values[mask].max()) if mask.any() else None
        indices = np.argwhere(mask & (values == peak)) if peak is not None else []
        evidence = [{'valid_time_utc': iso(ds.valid_time.values[t]),
                     'window_time_index': int(t),
                     'lead_hours': float((ds.valid_time.values[t]-ds.init_time.values)/np.timedelta64(1, 'h')),
                     'latitude_index': int(y), 'longitude_index': int(x),
                     'latitude': float(lat[y,x]), 'longitude': float(lon[y,x])} for t,y,x in indices]
        peaks[var] = {'value': peak, 'unit': unit, 'all_maxima': evidence,
                      'peak_times_utc': sorted({r['valid_time_utc'] for r in evidence})}
    areas = (mask * area).sum(axis=(1,2))
    active = np.flatnonzero(mask.any(axis=(1,2)))
    rows = []
    for t in range(len(ds.valid_time)):
        m = mask[t]
        rows.append({'valid_time_utc': iso(ds.valid_time.values[t]), 'area_km2': float(areas[t]),
                     'centroid': [float(np.average(v[m], weights=area[m])) for v in (lat,lon)] if m.any() else None})
    return {'event_version_id': event['event_version_id'], 'cycle_id': ds.attrs['cycle_id'],
            'status': 'not_comparable' if reasons else 'comparable', 'reasons': reasons,
            'event_support_fraction': fraction, 'quality_flags': event['quality_flags'],
            'peaks': peaks, 'maximum_instantaneous_area_km2': float(areas.max()) if len(active) else None,
            'active_start_utc': iso(ds.valid_time.values[active[0]]) if len(active) else None,
            'active_end_utc': iso(ds.valid_time.values[active[-1]]) if len(active) else None,
            'active_sample_count': len(active),
            'active_sampled_span_hours': float((ds.valid_time.values[active[-1]]-ds.valid_time.values[active[0]])/np.timedelta64(1,'h')) if len(active) else None,
            'touches_window_start': bool(len(active) and active[0] == 0),
            'touches_window_end': bool(len(active) and active[-1] == len(ds.valid_time)-1), 'timeseries': rows}, mask


def hours(a, b):
    return float((np.datetime64(b.removesuffix('Z'))-np.datetime64(a.removesuffix('Z')))/np.timedelta64(1,'h'))


def revision(a, b, ma, mb, area, comparable=True):
    if not comparable or a['status'] != 'comparable' or b['status'] != 'comparable':
        return {'status': 'not_comparable', 'deltas': None}
    deltas = {}
    for var in ('u10_speed', 'hs'):
        pa,pb = a['peaks'][var], b['peaks'][var]
        shifts = [hours(x,y) for x in pa['peak_times_utc'] for y in pb['peak_times_utc']]
        deltas[var] = {'peak_change': pb['value']-pa['value'], 'unit': pa['unit'],
                       'peak_time_shift_hours': shifts[0] if len(shifts)==1 else None,
                       'peak_time_shift_range_hours': [min(shifts),max(shifts)]}
    deltas['maximum_instantaneous_area_km2'] = b['maximum_instantaneous_area_km2']-a['maximum_instantaneous_area_km2']
    deltas['active_start_shift_hours'] = hours(a['active_start_utc'],b['active_start_utc'])
    deltas['active_end_shift_hours'] = hours(a['active_end_utc'],b['active_end_utc'])
    deltas['active_sampled_span_hours'] = b['active_sampled_span_hours']-a['active_sampled_span_hours']
    union = float(((ma|mb)*area).sum())
    traces = []
    for i,(x,y) in enumerate(zip(a['timeseries'],b['timeseries'])):
        traces.append({'valid_time_utc': x['valid_time_utc'],
                       'added_area_km2': float(((mb[i]&~ma[i])*area).sum()),
                       'removed_area_km2': float(((ma[i]&~mb[i])*area).sum()),
                       'centroid_latitude_change_deg': y['centroid'][0]-x['centroid'][0] if x['centroid'] and y['centroid'] else None,
                       'centroid_longitude_change_deg': y['centroid'][1]-x['centroid'][1] if x['centroid'] and y['centroid'] else None,
                       'centroid_distance_km': distance_km(*x['centroid'],*y['centroid']) if x['centroid'] and y['centroid'] else None})
    distances = [r['centroid_distance_km'] for r in traces if r['centroid_distance_km'] is not None]
    return {'status': 'comparable_on_observed_support', 'deltas': deltas,
            'spacetime_iou': float(((ma&mb)*area).sum()/union) if union else None,
            'added_area_sample_sum_km2': float(((mb&~ma)*area).sum()),
            'removed_area_sample_sum_km2': float(((ma&~mb)*area).sum()),
            'mean_coactive_centroid_distance_km': float(np.mean(distances)) if distances else None,
            'traces': traces, 'time_boundary_censored': any(x['touches_window_start'] or x['touches_window_end'] for x in (a,b))}


def stability(snapshots, masks, area, policy, comparable=True, consecutive=True):
    """所有并列波高峰时间纳入最大跨度，避免任取峰值制造稳定。"""
    if len(snapshots) != policy['stability_consecutive_cycles'] or not consecutive or not comparable or any(s['status']!='comparable' for s in snapshots):
        return {'status': 'information_insufficient', 'criteria': None}
    values = [s['peaks']['hs']['value'] for s in snapshots]
    times = sorted({t for s in snapshots for t in s['peaks']['hs']['peak_times_utc']})
    ious = [float(((a&b)*area).sum()/((a|b)*area).sum()) for a,b in combinations(masks,2)]
    criteria = {'wave_peak_range_m': max(values)-min(values), 'wave_peak_time_range_hours': hours(times[0],times[-1]),
                'minimum_pair_spacetime_iou': min(ious)}
    passed = {'wave_peak_range': criteria['wave_peak_range_m'] <= policy['maximum_wave_peak_range_m']+1e-12,
              'wave_peak_time_range': criteria['wave_peak_time_range_hours'] <= policy['maximum_wave_peak_time_range_hours'],
              'footprint_overlap': min(ious) >= policy['minimum_all_pair_spacetime_iou']-1e-12}
    return {'status': 'stable_on_observed_support' if all(passed.values()) else 'not_stable',
            'criteria': criteria, 'passed': passed, 'cycle_ids': [s['cycle_id'] for s in snapshots],
            'quality_flags': sorted({q for s in snapshots for q in s['quality_flags']}),
            'accuracy_or_probability_claim': False}
