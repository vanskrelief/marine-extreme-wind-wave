"""两轮共同有效窗口与候选评分；绝不分配跨轮家族或强制匹配。"""
import numpy as np
import pandas as pd
import xarray as xr

from .forecast_adapter import require
from .forecast_events import cell_areas

VERSION = 'forecast-candidates-1.0.0'


def iso(value):
    return pd.Timestamp(value).isoformat() + 'Z'


def validate_parameters(p):
    require(p['version'] == 'candidate-score-v1.0.0', '评分版本不支持')
    for key in ('minimum_common_samples', 'minimum_coactive_samples'):
        require(isinstance(p[key], int) and p[key] >= 1, '样本门槛必须为正整数')
    for key in ('minimum_global_support_fraction', 'minimum_each_event_support_fraction', 'minimum_temporal_iou'):
        require(0 <= p[key] <= 1, '比例门槛超界')
    weights = p['score_weights']
    require(set(weights) == {'spacetime_iou', 'centroid_similarity', 'temporal_iou'} and
            all(np.isfinite(w) and w >= 0 for w in weights.values()) and np.isclose(sum(weights.values()), 1), '权重非法')
    require(np.isfinite(p['centroid_distance_scale_km']) and p['centroid_distance_scale_km'] > 0, '距离尺度非法')
    gate = p['spatial_gate']
    require(gate['logic'] == 'OR' and 0 <= gate['minimum_spacetime_iou'] <= 1 and
            np.isfinite(gate['maximum_mean_centroid_distance_km']) and gate['maximum_mean_centroid_distance_km'] > 0, '空间门槛非法')
    require(p['final_matching_performed'] is False, '本模块不能执行最终匹配')


def distance_km(lat1, lon1, lat2, lon2):
    a, b, c, d = np.deg2rad([lat1, lon1, lat2, lon2])
    h = np.sin((c-a)/2)**2 + np.cos(a)*np.cos(c)*np.sin((d-b)/2)**2
    return float(12742.0176 * np.arctan2(np.sqrt(np.clip(h, 0, 1)), np.sqrt(np.clip(1-h, 0, 1))))


def compare(old, new, old_events, new_events, params):
    """输入为两轮已验证的 event_masks.nc 和 events.json。

    不按相同时效比较，不在缺资料格点计入交并，不为缺分量补零或重新分配权重。
    """
    validate_parameters(params)
    for ds, events in ((old, old_events), (new, new_events)):
        t = ds.valid_time.values
        require(len(t) > 0 and not np.isnat(t).any() and np.all(np.diff(t) == np.timedelta64(3, 'h')), '时轴必须唯一递增且3小时连续')
        for name in ('event_number', 'analysis_valid', 'joint_valid'):
            require(ds[name].dims == ('valid_time', 'latitude', 'longitude'), '掩膜维度错误')
        ids = [e['event_version_id'] for e in events]
        nums = [e['event_number'] for e in events]
        require(len(ids) == len(set(ids)) and len(nums) == len(set(nums)), '事件编号重复')
        require(set(np.unique(ds.event_number.values)) - {0} == set(nums), '事件目录与标签不一致')
        require(np.isin(ds.analysis_valid.values, [0, 1]).all() and np.isin(ds.joint_valid.values, [0, 1]).all(), '有效掩膜非二值')
        require(not np.any((ds.event_number.values > 0) & (ds.analysis_valid.values != 1)), '事件落在未知支持域')
    for axis in ('latitude', 'longitude'):
        require(np.array_equal(old[axis].values, new[axis].values), '两轮网格不同，禁止静默插值')
    require(pd.Timestamp(new.init_time.values) > pd.Timestamp(old.init_time.values), '新轮起报必须晚于旧轮')
    common = np.intersect1d(old.valid_time.values, new.valid_time.values)
    old_only = np.setdiff1d(old.valid_time.values, common)
    new_only = np.setdiff1d(new.valid_time.values, common)
    a, b = old.sel(valid_time=common), new.sel(valid_time=common)
    support = (a.analysis_valid.values == 1) & (b.analysis_valid.values == 1)
    forecast_union = (a.joint_valid.values == 1) | (b.joint_valid.values == 1)
    area, lat, lon = cell_areas(old)
    denominator = float((forecast_union * area).sum())
    global_coverage = float((support * area).sum() / denominator) if denominator else None
    compatibility = []
    for attr in ('source_id', 'rule_version', 'algorithm_version', 'threshold_mode', 'comparison'):
        require(attr in old.attrs and attr in new.attrs, f'缺少可比性元数据 {attr}')
        if old.attrs[attr] != new.attrs[attr]:
            compatibility.append(f'incompatible_{attr}')
    for key in ('baseline_id', 'baseline_sha256'):
        require(key in a and key in b, '缺少基准身份')
        if not np.array_equal(a[key].values, b[key].values):
            compatibility.append(f'incompatible_{key}')
    if len(common) < params['minimum_common_samples']:
        compatibility.append('insufficient_common_samples')
    if global_coverage is None or global_coverage < params['minimum_global_support_fraction']:
        compatibility.append('insufficient_common_support')
    window = {'old_cycle_id': old.attrs['cycle_id'], 'new_cycle_id': new.attrs['cycle_id'],
              'common_valid_times_utc': [iso(t) for t in common], 'common_sample_count': len(common),
              'common_start_utc': iso(common[0]) if len(common) else None,
              'common_end_utc': iso(common[-1]) if len(common) else None,
              'common_sampled_span_hours': float((common[-1]-common[0])/np.timedelta64(1, 'h')) if len(common) else None,
              'old_only_valid_times_utc': [iso(t) for t in old_only], 'new_only_valid_times_utc': [iso(t) for t in new_only],
              'support_area_fraction_of_forecast_union': global_coverage,
              'support_denominator_definition': 'sum of spherical cell areas over union of both forecast joint-valid masks at common sampled instants',
              'compatibility_reasons': compatibility, 'status': 'comparable' if not compatibility else 'not_comparable',
              'time_weighting': params['time_weighting']}
    coverage_by_time = []
    for i, t in enumerate(common):
        denom = float(area[forecast_union[i]].sum())
        coverage_by_time.append({'valid_time_utc': iso(t), 'common_analysis_cells': int(support[i].sum()),
                                 'forecast_union_cells': int(forecast_union[i].sum()),
                                 'support_area_fraction': float(area[support[i]].sum()/denom) if denom else None})
    visibility = []
    for side, full, aligned, events in [('old', old, a, old_events), ('new', new, b, new_events)]:
        for event in events:
            raw = aligned.event_number.values == event['event_number']
            usable = raw & support
            total = float((raw*area).sum())
            visibility.append({'side': side, 'event_version_id': event['event_version_id'],
                               'full_active_samples': int((full.event_number.values == event['event_number']).any(axis=(1, 2)).sum()),
                               'common_active_samples_before_support': int(raw.any(axis=(1, 2)).sum()),
                               'common_active_samples_after_support': int(usable.any(axis=(1, 2)).sum()),
                               'event_support_fraction': float((usable*area).sum()/total) if total else None,
                               'status': 'outside_common_window' if not raw.any() else ('unknown_common_support' if not usable.any() else 'visible'),
                               'outside_window_is_not_disappearance': True})
    candidates = []
    for left in old_events:
        for right in new_events:
            raw_a = a.event_number.values == left['event_number']
            raw_b = b.event_number.values == right['event_number']
            ma, mb = raw_a & support, raw_b & support
            inter = (ma & mb) * area
            union = (ma | mb) * area
            numerator, denom = float(inter.sum()), float(union.sum())
            iou = numerator/denom if denom else None
            ta, tb = ma.any(axis=(1, 2)), mb.any(axis=(1, 2))
            coactive = ta & tb
            temporal = float(coactive.sum()/(ta | tb).sum()) if (ta | tb).any() else None
            da, db = float((raw_a*area).sum()), float((raw_b*area).sum())
            ca = float((ma*area).sum()/da) if da else None
            cb = float((mb*area).sum()/db) if db else None
            traces, distances = [], []
            for i, t in enumerate(common):
                d = None
                if coactive[i]:
                    ac = [float(np.average(v[ma[i]], weights=area[ma[i]])) for v in (lat, lon)]
                    bc = [float(np.average(v[mb[i]], weights=area[mb[i]])) for v in (lat, lon)]
                    d = distance_km(*ac, *bc)
                    distances.append(d)
                traces.append({'valid_time_utc': iso(t), 'intersection_area_km2': float(inter[i].sum()),
                               'union_area_km2': float(union[i].sum()), 'old_active': bool(ta[i]),
                               'new_active': bool(tb[i]), 'centroid_distance_km': d})
            mean_distance = float(np.mean(distances)) if distances else None
            similarity = float(np.exp(-mean_distance/params['centroid_distance_scale_km'])) if mean_distance is not None else None
            reasons = list(compatibility)
            if not raw_a.any(): reasons.append('old_event_outside_common_window')
            if not raw_b.any(): reasons.append('new_event_outside_common_window')
            if ca is None or ca < params['minimum_each_event_support_fraction']: reasons.append('insufficient_old_event_support')
            if cb is None or cb < params['minimum_each_event_support_fraction']: reasons.append('insufficient_new_event_support')
            if int(coactive.sum()) < params['minimum_coactive_samples']: reasons.append('insufficient_coactive_samples')
            if temporal is None or temporal < params['minimum_temporal_iou']: reasons.append('insufficient_temporal_overlap')
            gate = params['spatial_gate']
            spatial_ok = (iou is not None and iou >= gate['minimum_spacetime_iou']) or (mean_distance is not None and mean_distance <= gate['maximum_mean_centroid_distance_km'])
            if not spatial_ok: reasons.append('insufficient_spatial_proximity')
            if left.get('storm_id') and right.get('storm_id') and left['storm_id'] != right['storm_id']:
                reasons.append('known_storm_conflict')
            components = {'spacetime_iou': iou, 'centroid_similarity': similarity, 'temporal_iou': temporal}
            # 兼容性或支持率不足时，保留观察到的几何量，但不发布可能虚高的分数。
            unavailable = bool(compatibility) or ca is None or cb is None or ca < params['minimum_each_event_support_fraction'] or cb < params['minimum_each_event_support_fraction']
            unavailable |= iou is None or similarity is None or temporal is None
            terms = {k: params['score_weights'][k]*v if v is not None else None for k, v in components.items()}
            score = None if unavailable else float(sum(terms.values()))
            candidates.append({'old_event_version_id': left['event_version_id'], 'new_event_version_id': right['event_version_id'],
                               'status': 'not_comparable' if unavailable else ('candidate' if not reasons else 'rejected'),
                               'reasons': reasons, 'score': score, 'score_components': components, 'weighted_terms': terms,
                               'mean_centroid_distance_km': mean_distance, 'coactive_samples': int(coactive.sum()),
                               'old_event_support_fraction': ca, 'new_event_support_fraction': cb,
                               'intersection_area_sample_sum_km2': numerator, 'union_area_sample_sum_km2': denom,
                               'traces': traces, 'inherited_quality_flags': {'old': left['quality_flags'], 'new': right['quality_flags']},
                               'matching_status': 'not_performed', 'forecast_family_id': None})
    candidates.sort(key=lambda r: (r['old_event_version_id'], r['new_event_version_id']))
    masks = xr.Dataset({'common_analysis_valid': (('valid_time', 'latitude', 'longitude'), support.astype('uint8')),
                        'forecast_union_valid': (('valid_time', 'latitude', 'longitude'), forecast_union.astype('uint8'))},
                       coords={'valid_time': common, 'latitude': old.latitude, 'longitude': old.longitude},
                       attrs={'old_cycle_id': old.attrs['cycle_id'], 'new_cycle_id': new.attrs['cycle_id'], 'comparison_version': VERSION})
    return {'version': VERSION, 'parameter_version': params['version'], 'window': window, 'coverage_by_time': coverage_by_time,
            'event_visibility': visibility, 'pairs': candidates, 'final_matching_performed': False}, masks
