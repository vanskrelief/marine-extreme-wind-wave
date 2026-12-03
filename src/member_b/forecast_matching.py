"""跨轮主匹配与分支证据；不将歧义/分裂合并强制折叠为一个家族。"""
import hashlib
import numpy as np
from scipy.optimize import linear_sum_assignment

from .forecast_adapter import require

VERSION = 'forecast-matching-1.0.0'


def validate_policy(p):
    require(p['version'] == 'forecast-matching-v1.0.0', '不支持的匹配规则版本')
    require(0 <= p['minimum_relation_score'] <= p['minimum_primary_score'] < 1, '门槛错误')
    require(0 <= p['ambiguity_margin'] < 1, '歧义门槛错误')
    require(p['reappearance_max_skipped_cycles'] == 1, '当前仅支持跨一个循环的重现候选')


def assignment(old_ids, new_ids, scores, threshold, forbidden=None):
    """每个旧事件配一个零收益虚拟列，新事件可无人选择；未匹配不是罚项。

    优化净收益而非强制最大匹配数。固定ID排序保证输入顺序不影响结果。
    """
    old_ids, new_ids = sorted(old_ids), sorted(new_ids)
    require(len(old_ids) == len(set(old_ids)) and len(new_ids) == len(set(new_ids)), '事件ID重复')
    require(set(a for a,b in scores).issubset(old_ids) and set(b for a,b in scores).issubset(new_ids), '评分端点不存在')
    require(all(np.isfinite(v) and 0 <= v <= 1 for v in scores.values()), '分数必须是有限0—1值')
    if not old_ids:
        return [], 0.
    matrix = np.zeros((len(old_ids), len(new_ids)+len(old_ids)))
    matrix[:, :len(new_ids)] = -1e6
    for i,a in enumerate(old_ids):
        for j,b in enumerate(new_ids):
            score = scores.get((a,b))
            if score is not None and score > threshold and (a,b) != forbidden:
                matrix[i,j] = score-threshold
    rows,cols = linear_sum_assignment(matrix, maximize=True)
    pairs = sorted((old_ids[i],new_ids[j]) for i,j in zip(rows,cols) if j < len(new_ids) and matrix[i,j] > 0)
    return pairs, float(sum(scores[p]-threshold for p in pairs))


def match_pair(report, old_ids, new_ids, policy):
    validate_policy(policy)
    require(len(old_ids)==len(set(old_ids)) and len(new_ids)==len(set(new_ids)), '事件ID重复')
    pairs = {(r['old_event_version_id'],r['new_event_version_id']): r for r in report['pairs']}
    require(len(pairs)==len(report['pairs']), '重复候选事件对')
    require(set(pairs)=={(a,b) for a in old_ids for b in new_ids}, '候选矩阵不完整')
    scores = {key:r['score'] for key,r in pairs.items() if r['status']=='candidate' and r['score'] is not None}
    require(all(np.isfinite(v) and 0 <= v <= 1 for v in scores.values()), '候选分数非法')
    selected, objective = assignment(old_ids,new_ids,scores,policy['minimum_primary_score'])
    selected = set(selected)
    relation = {key:value for key,value in scores.items() if value >= policy['minimum_relation_score']}
    outdegree = {a:sum(x==a for x,y in relation) for a in old_ids}
    indegree = {b:sum(y==b for x,y in relation) for b in new_ids}
    near_old, near_new = set(), set()
    for ids, side, near in [(old_ids,0,near_old),(new_ids,1,near_new)]:
        for identity in ids:
            values=sorted([v for pair,v in scores.items() if pair[side]==identity and v>policy['minimum_primary_score']],reverse=True)
            if len(values)>1 and values[0]-values[1] <= policy['ambiguity_margin']:
                near.add(identity)
    edges=[];review=[]
    for key,value in sorted(relation.items()):
        a,b=key;reasons=[]
        split,merge=outdegree[a]>1,indegree[b]>1
        if split:reasons.append('split_candidate')
        if merge:reasons.append('merge_candidate')
        if a in near_old or b in near_new:reasons.append('close_local_candidate_scores')
        gap=None
        if key in selected:
            _, alternative=assignment(old_ids,new_ids,scores,policy['minimum_primary_score'],forbidden=key)
            gap=max(0.,objective-alternative)
            if gap <= policy['ambiguity_margin']:reasons.append('small_global_assignment_margin')
        relation_type='split_merge_candidate' if split and merge else ('split_candidate' if split else ('merge_candidate' if merge else 'continuation_candidate'))
        row={'old_event_version_id':a,'new_event_version_id':b,'score':value,
             'primary':key in selected,'match_status':'primary_proposed' if key in selected else 'secondary_relation',
             'relation_type':relation_type,'needs_review':bool(reasons),'review_reasons':reasons,
             'assignment_exclusion_margin':gap,'score_components':pairs[key]['score_components'],
             'candidate_evidence':{'old_cycle_id':report['window']['old_cycle_id'],'new_cycle_id':report['window']['new_cycle_id'],
                                   'pair_index':report['pairs'].index(pairs[key])},
             'quality_flags':pairs[key].get('inherited_quality_flags',{})}
        row['family_continuation_accepted']=row['primary'] and not row['needs_review']
        edges.append(row)
        if reasons:
            review.append({'review_id':hashlib.sha256(f'{a}:{b}:relation'.encode()).hexdigest(),
                           'subject_ids':[a,b],'reasons':reasons,'status':'not_reviewed','evidence':row['candidate_evidence']})
    unmatched=[]
    for side,ids,idx in [('old',old_ids,0),('new',new_ids,1)]:
        for identity in sorted(ids):
            if any(p[idx]==identity for p in selected):continue
            visibility=next((v for v in report['event_visibility'] if v['side']==side and v['event_version_id']==identity),None)
            if report['window']['status']!='comparable':reason='data_or_comparison_unavailable'
            elif visibility and visibility['status']=='outside_common_window':reason='outside_common_window'
            elif visibility and visibility['status']=='unknown_common_support':reason='insufficient_event_support'
            elif any(p[idx]==identity and s>policy['minimum_primary_score'] for p,s in scores.items()):reason='assignment_competition'
            elif any(p[idx]==identity for p in scores):reason='below_primary_threshold'
            else:reason='no_reliable_candidate'
            unmatched.append({'side':side,'event_version_id':identity,'reason':reason,'weather_disappearance_claim':False})
    return {'old_cycle_id':report['window']['old_cycle_id'],'new_cycle_id':report['window']['new_cycle_id'],
            'objective':objective,'edges':edges,'unmatched':unmatched,'review_queue':review,
            'assignment_method':'linear_sum_assignment_with_zero_utility_dummy_columns'}


def build_families(cycle_events, pair_results, mapping_version):
    """稳定家族种子来自最早已接受链上的事件ID；分支/歧义不自动合并。"""
    accepted=[e for r in pair_results for e in r['edges'] if e['family_continuation_accepted']]
    incoming={e['new_event_version_id']:e for e in accepted}
    require(len(incoming)==len(accepted),'同一事件存在多个已接受前驱')
    ids=[e['event_version_id'] for cycle in cycle_events for e in cycle]
    require(len(ids)==len(set(ids)), '事件版本ID跨轮重复')
    mapped={};members=[];family_storms={}
    for cycle in cycle_events:
        for event in sorted(cycle,key=lambda e:e['event_version_id']):
            eid=event['event_version_id'];edge=incoming.get(eid)
            if edge:
                require(edge['old_event_version_id'] in mapped, '家族继承必须由较早轮指向较晚轮')
                seed,family=mapped[edge['old_event_version_id']]
                storm=event.get('storm_id')
                if storm and family_storms.get(family) and storm not in family_storms[family]:
                    # 防止 A台风→未知→B台风经由未知节点被自动并为一个家族。
                    edge['family_continuation_accepted']=False
                    edge['needs_review']=True
                    edge['review_reasons'].append('family_storm_conflict')
                    for pair_result in pair_results:
                        if edge in pair_result['edges']:
                            pair_result['review_queue'].append({'review_id':hashlib.sha256(f"{edge['old_event_version_id']}:{eid}:family_conflict".encode()).hexdigest(),
                                'subject_ids':[edge['old_event_version_id'],eid],'reasons':['family_storm_conflict'],
                                'status':'not_reviewed','evidence':edge['candidate_evidence']})
                            break
                    edge=None
            if not edge:
                seed=eid;family='FF-'+hashlib.sha256(('forecast-family-v1:'+seed).encode()).hexdigest()
            family_storms.setdefault(family,set())
            if event.get('storm_id'):family_storms[family].add(event['storm_id'])
            mapped[eid]=(seed,family)
            members.append({'event_version_id':eid,'cycle_id':event['cycle_id'],'forecast_family_id':family,
                            'seed_event_version_id':seed,'mapping_version':mapping_version,
                            'assignment_status':'unambiguous_primary_continuation' if edge else 'seeded_without_accepted_predecessor'})
    families=[]
    for family in sorted({r['forecast_family_id'] for r in members}):
        rows=[r for r in members if r['forecast_family_id']==family]
        families.append({'forecast_family_id':family,'seed_event_version_id':rows[0]['seed_event_version_id'],
                         'event_version_ids':[r['event_version_id'] for r in rows],'mapping_version':mapping_version})
    return {'mapping_version':mapping_version,'members':members,'families':families,
            'policy':'unambiguous primary chain only; secondary edges never automatically union families'}


def reappearance_candidates(skip_reports, pair_results, policy):
    """跨一个循环只输出需复核候选，不恢复或合并家族。"""
    primary_out={e['old_event_version_id'] for r in pair_results for e in r['edges'] if e['primary']}
    primary_in={e['new_event_version_id'] for r in pair_results for e in r['edges'] if e['primary']}
    rows=[]
    for report in skip_reports:
        for i,p in enumerate(report['pairs']):
            a,b=p['old_event_version_id'],p['new_event_version_id']
            if p['status']=='candidate' and p['score'] is not None and p['score']>policy['minimum_primary_score'] and a not in primary_out and b not in primary_in:
                rows.append({'old_event_version_id':a,'new_event_version_id':b,'relation_type':'reappearance_candidate',
                             'score':p['score'],'needs_review':True,'status':'not_reviewed','family_restored':False,
                             'reason':'one_intervening_cycle_without_endpoint_primary_links',
                             'evidence':{'old_cycle_id':report['window']['old_cycle_id'],'new_cycle_id':report['window']['new_cycle_id'],'pair_index':i}})
    return rows
