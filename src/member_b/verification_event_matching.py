"""Development object matching on declared common support; produces no event scores."""
import numpy as np
from scipy.optimize import linear_sum_assignment

VERSION='p4-development-event-matching-1.0'


def overlaps(forecast_events,reference_events,forecast_labels,reference_labels,common,areas):
    if forecast_labels.shape!=reference_labels.shape or common.shape!=forecast_labels.shape:
        raise ValueError('Event time/grid shapes differ')
    if common.dtype!=bool or areas.shape!=common.shape[1:] or not np.isfinite(areas).all() or (areas<=0).any():
        raise ValueError('Invalid common support or cell areas')
    rows=[]
    weights=np.broadcast_to(areas,common.shape)
    for forecast in sorted(forecast_events,key=lambda e:e['event_version_id']):
        fm=(forecast_labels==forecast['event_number'])&common
        for reference in sorted(reference_events,key=lambda e:e['event_version_id']):
            rm=(reference_labels==reference['event_number'])&common
            intersection=fm&rm
            union=fm|rm
            ia=float(weights[intersection].sum())
            ua=float(weights[union].sum())
            rows.append({'forecast_event_id':forecast['event_version_id'],
                'reference_event_id':reference['event_version_id'],
                'intersection_grid_times':int(intersection.sum()),'union_grid_times':int(union.sum()),
                'intersection_area_km2_samples':ia,'union_area_km2_samples':ua,
                'forecast_area_km2_samples':float(weights[fm].sum()),
                'reference_area_km2_samples':float(weights[rm].sum()),
                'common_event_time_count':int((fm.any(axis=(1,2))&rm.any(axis=(1,2))).sum()),
                'spacetime_iou':ia/ua if ua else None})
    return rows


def assign(forecast_ids,reference_ids,scores,threshold,forbidden=None):
    fs,rs=sorted(forecast_ids),sorted(reference_ids)
    if len(fs)!=len(set(fs)) or len(rs)!=len(set(rs)):
        raise ValueError('Duplicate event identity')
    if not np.isfinite(threshold) or not 0<threshold<=1:
        raise ValueError('Threshold must be finite and positive')
    if any(a not in fs or b not in rs or not np.isfinite(v) or not 0<=v<=1 for (a,b),v in scores.items()):
        raise ValueError('Invalid score matrix')
    if not fs:return [],(0,0.)
    bonus=min(len(fs),len(rs))+1
    utility=np.zeros((len(fs),len(rs)+len(fs)))
    utility[:,:len(rs)]=-1e9
    for i,a in enumerate(fs):
        for j,b in enumerate(rs):
            score=scores.get((a,b))
            if score is not None and score>=threshold and (a,b)!=forbidden:
                utility[i,j]=bonus+score
    ii,jj=linear_sum_assignment(utility,maximize=True)
    selected=sorted((fs[i],rs[j]) for i,j in zip(ii,jj) if j<len(rs) and utility[i,j]>0)
    return selected,(len(selected),float(sum(scores[p] for p in selected)))


def match(rows,forecast_ids,reference_ids,threshold,margin):
    if not np.isfinite(margin) or margin<0:
        raise ValueError('Invalid ambiguity margin')
    pairs={(r['forecast_event_id'],r['reference_event_id']):r for r in rows}
    if len(pairs)!=len(rows) or set(pairs)!={(a,b) for a in forecast_ids for b in reference_ids}:
        raise ValueError('Incomplete candidate cross product')
    scores={pair:r['spacetime_iou'] for pair,r in pairs.items() if r['spacetime_iou'] is not None}
    selected,objective=assign(forecast_ids,reference_ids,scores,threshold)
    eligible={pair for pair,v in scores.items() if v>=threshold}
    edges=[]
    for a,b in sorted(eligible):
        reasons=[]
        if sum(x==a for x,y in eligible)>1:reasons.append('one_forecast_to_multiple_reference_candidates')
        if sum(y==b for x,y in eligible)>1:reasons.append('multiple_forecast_to_one_reference_candidate')
        alternative=None
        gap=None
        if (a,b) in selected:
            _,alternative=assign(forecast_ids,reference_ids,scores,threshold,forbidden=(a,b))
            if alternative[0]==objective[0]:
                gap=max(0.,objective[1]-alternative[1])
                if gap<=margin:reasons.append('alternative_assignment_within_margin')
        edges.append({'forecast_event_id':a,'reference_event_id':b,'spacetime_iou':scores[a,b],
            'selected_development_pair':(a,b) in selected,'review_reasons':reasons,
            'alternative_objective':list(alternative) if alternative is not None else None,
            'same_cardinality_exclusion_iou_gap':gap})
    return {'threshold':threshold,'selected_pairs':[list(pair) for pair in selected],
            'objective':{'eligible_pair_count':objective[0],'total_spacetime_iou':objective[1]},
            'eligible_edges':edges,
            'unassigned_forecast_ids':[a for a in sorted(forecast_ids) if not any(x==a for x,y in selected)],
            'unassigned_reference_ids':[b for b in sorted(reference_ids) if not any(y==b for x,y in selected)],
            'event_scores_generated':False,'hits':None,'misses':None,'false_alarms':None,'pod':None,'far':None,'csi':None}
