"""第6步：三组相邻轮主匹配、分支复核和独立版本化家族映射。"""
import argparse
import copy
import importlib.metadata
from pathlib import Path
import uuid

import numpy as np
import xarray as xr

from .forecast_adapter import ROOT, read_json, checked_path, require
from .forecast_candidates import compare
from .forecast_matching import match_pair, build_families, reappearance_candidates, VERSION
from .run_stage3_candidates import verify_release as verify_candidates, independent_check
from .run_stage3_four_cycles import content_id
from .prepare_stage3_forecasts import write_json
from .threshold_modes import sha256

CONFIG='config/member_b_stage3_matching_v1.json'
OUTPUT=ROOT/'outputs/member_B_stage3/step6'


def exhaustive_objective(old_ids,new_ids,scores,threshold,forbidden=None):
    """小规模独立穷举所有部分单射，包括全部未匹配，不调用分配算法。"""
    require(len(old_ids)<=6 and len(new_ids)<=6,'穷举仅用于最多6×6的核查')
    def search(i,used):
        if i==len(old_ids):return 0.
        best=search(i+1,used)
        a=old_ids[i]
        for b in new_ids:
            value=scores.get((a,b))
            if b not in used and (a,b)!=forbidden and value is not None and value>threshold:
                best=max(best,value-threshold+search(i+1,used|{b}))
        return best
    return search(0,set())


def verify_assignment(report,matched,old_ids,new_ids,policy):
    candidates={(p['old_event_version_id'],p['new_event_version_id']):p['score'] for p in report['pairs'] if p['status']=='candidate' and p['score'] is not None}
    primary=[e for e in matched['edges'] if e['primary']]
    require(len({e['old_event_version_id'] for e in primary})==len(primary) and len({e['new_event_version_id'] for e in primary})==len(primary),'主匹配不是部分一对一')
    expected_relations={k for k,v in candidates.items() if v>=policy['minimum_relation_score']}
    actual={(e['old_event_version_id'],e['new_event_version_id']) for e in matched['edges']}
    require(actual==expected_relations and len(actual)==len(matched['edges']),'辅助关系边遗漏或重复')
    objective=0.
    for e in primary:
        pair=(e['old_event_version_id'],e['new_event_version_id'])
        require(pair in candidates and candidates[pair]>policy['minimum_primary_score'],'主边未达到门槛')
        objective+=candidates[pair]-policy['minimum_primary_score']
    np.testing.assert_allclose(objective,matched['objective'],atol=1e-12)
    exhaustive=len(old_ids)<=6 and len(new_ids)<=6
    if exhaustive:
        np.testing.assert_allclose(objective,exhaustive_objective(old_ids,new_ids,candidates,policy['minimum_primary_score']),atol=1e-12)
        for e in primary:
            alternative=exhaustive_objective(old_ids,new_ids,candidates,policy['minimum_primary_score'],(e['old_event_version_id'],e['new_event_version_id']))
            np.testing.assert_allclose(e['assignment_exclusion_margin'],objective-alternative,atol=1e-12)
    for side,ids,field in [('old',old_ids,'old_event_version_id'),('new',new_ids,'new_event_version_id')]:
        expected=set(ids)-{e[field] for e in primary}
        actual=[r['event_version_id'] for r in matched['unmatched'] if r['side']==side]
        require(set(actual)==expected and len(actual)==len(expected),'未匹配记录不完整')
    return {'status':'passed','primary_count':len(primary),'relation_count':len(matched['edges']),
            'partial_injection_verified':True,'objective_exhaustively_verified':exhaustive}


def load_inputs():
    p=read_json(ROOT/CONFIG)
    scoring=read_json(checked_path(p['scoring_ref']))
    anchor_path=checked_path(p['step5_anchor_ref'])
    verify_candidates(anchor_path.parent)
    anchor=read_json(anchor_path.parent/'comparison.json')
    batch_path=checked_path(scoring['source_batch_ref']);batch=read_json(batch_path)
    ids=[x['cycle_id'] for x in batch['identity']['cycles']]
    require(len(ids)==4,'当前交付要求固定四轮')
    datasets=[];events=[];refs=[p['scoring_ref'],p['step5_anchor_ref'],scoring['source_batch_ref']]
    for cid in ids:
        sub=batch_path.parent/'cycles'/cid
        for name in ('events.json','event_masks.nc'):
            path=sub/name
            ref={'path':path.relative_to(ROOT).as_posix(),'sha256':batch['files'][f'cycles/{cid}/{name}']}
            checked_path(ref);refs.append(ref)
        with xr.open_dataset(sub/'event_masks.nc',engine='h5netcdf') as ds:datasets.append(ds.load())
        events.append(read_json(sub/'events.json'))
    for a,b in zip(datasets,datasets[1:]):
        require((b.init_time.values-a.init_time.values)==np.timedelta64(6,'h'),'不得把缺轮当连续6小时')
    files=['forecast_matching.py','run_stage3_matching.py','forecast_candidates.py','run_stage3_candidates.py',
           'forecast_adapter.py','forecast_events.py','prepare_stage3_forecasts.py','run_stage3_four_cycles.py','threshold_modes.py']
    identity={'version':VERSION,'policy_ref':{'path':CONFIG,'sha256':sha256(ROOT/CONFIG)},'source_refs':refs,
              'code_refs':[{'path':'src/member_b/'+n,'sha256':sha256(ROOT/'src/member_b'/n)} for n in files],
              'environment':{n:importlib.metadata.version(n) for n in ('numpy','scipy','xarray','pandas','h5netcdf')}}
    return p,scoring,ids,datasets,events,anchor,identity


def calculate(loaded):
    p,scoring,ids,datasets,events,anchor,identity=loaded
    run_id=content_id(identity);reports={};supports={};checks={};matched=[];skip=[]
    for gap in (1,2):
        for i in range(len(ids)-gap):
            j=i+gap;key=f'{ids[i]}_{ids[j]}'
            params=copy.deepcopy(scoring);params['old_cycle_id']=ids[i];params['new_cycle_id']=ids[j]
            report,support=compare(datasets[i],datasets[j],events[i],events[j],params)
            reports[key]=report;supports[key]=support
            checks[key]={'candidates':independent_check(datasets[i],datasets[j],events[i],events[j],report,support,params)}
            if i==0 and gap==1:require(report==anchor,'首对候选分数或证据偏离第5步')
            if gap==1:
                result=match_pair(report,[e['event_version_id'] for e in events[i]],[e['event_version_id'] for e in events[j]],p)
                result['comparison_ref']=f'comparisons/{key}.json'
                for edge in result['edges']:edge['candidate_evidence']['path']=result['comparison_ref']
                for row in result['review_queue']:row['evidence']['path']=result['comparison_ref']
                checks[key]['assignment']=verify_assignment(report,result,[e['event_version_id'] for e in events[i]],[e['event_version_id'] for e in events[j]],p)
                matched.append(result)
            else:skip.append(report)
    families=build_families(events,matched,run_id)
    reappear=reappearance_candidates(skip,matched,p)
    review=[r for pair in matched for r in pair['review_queue']]
    for row in reappear:
        ev=row['evidence'];ev['path']=f"comparisons/{ev['old_cycle_id']}_{ev['new_cycle_id']}.json"
        review.append({'review_id':content_id({'type':'reappearance','old':row['old_event_version_id'],'new':row['new_event_version_id']}),
                       'subject_ids':[row['old_event_version_id'],row['new_event_version_id']],
                       'reasons':['reappearance_candidate'],'status':'not_reviewed','evidence':ev})
    summaries={'adjacent_pairs':len(matched),'primary_matches':sum(e['primary'] for r in matched for e in r['edges']),
               'secondary_relations':sum(not e['primary'] for r in matched for e in r['edges']),
               'split_candidate_edges':sum('split' in e['relation_type'] for r in matched for e in r['edges']),
               'merge_candidate_edges':sum('merge' in e['relation_type'] for r in matched for e in r['edges']),
               'unmatched_records':sum(len(r['unmatched']) for r in matched),'review_items':len(review),
               'reappearance_candidates':len(reappear),'family_count':len(families['families']),
               'event_count':len(families['members']),'mapping_version':run_id,
               'scientific_validation':'not_performed','human_review':'not_performed'}
    return {'reports':reports,'supports':supports,'matches':matched,'family_mapping':families,'reappearance_candidates':reappear,
            'review_queue':review,'summary':summaries,'validation':{'status':'passed','pair_checks':checks,'step5_anchor_unchanged':True}}


def verify_release(folder,loaded=None):
    folder=Path(folder);loaded=loaded or load_inputs();identity=loaded[-1];m=read_json(folder/'manifest.json')
    require(m['status']=='complete' and m['scope']=='step6_cross_cycle_matching' and m['identity']==identity and m['run_id']==content_id(identity),'发布身份不符')
    result=calculate(loaded)
    names={n+'.json' for n in ('matches','family_mapping','reappearance_candidates','review_queue','summary','validation','parameters')}
    names|={f'comparisons/{k}{ext}' for k in result['reports'] for ext in ('.json','.nc')}
    require(set(m['files'])==names,'发布文件不完整')
    for name,h in m['files'].items():require(sha256(folder/name)==h,f'产物哈希不符: {name}')
    for n in ('matches','family_mapping','reappearance_candidates','review_queue','summary','validation'):
        require(read_json(folder/(n+'.json'))==result[n],f'{n}回算不一致')
    require(read_json(folder/'parameters.json')=={'matching':loaded[0],'scoring':loaded[1]},'参数快照不一致')
    for key,report in result['reports'].items():
        require(read_json(folder/f'comparisons/{key}.json')==report,'比较记录不一致')
        with xr.open_dataset(folder/f'comparisons/{key}.nc',engine='h5netcdf') as saved:xr.testing.assert_equal(saved.load(),result['supports'][key])
    for ref in identity['source_refs']+identity['code_refs']+[identity['policy_ref']]:checked_path(ref)
    return result['summary']


def publish(output=OUTPUT):
    loaded=load_inputs();identity=loaded[-1];run_id=content_id(identity)
    output=Path(output).resolve();release=output/'releases'/run_id
    if release.exists():summary=verify_release(release,loaded)
    else:
        pending=output/f'.pending-{run_id}-{uuid.uuid4().hex}';(pending/'comparisons').mkdir(parents=True)
        try:
            result=calculate(loaded)
            for n in ('matches','family_mapping','reappearance_candidates','review_queue','summary','validation'):write_json(pending/(n+'.json'),result[n])
            write_json(pending/'parameters.json',{'matching':loaded[0],'scoring':loaded[1]})
            for key,report in result['reports'].items():
                write_json(pending/f'comparisons/{key}.json',report)
                result['supports'][key].to_netcdf(pending/f'comparisons/{key}.nc',engine='h5netcdf')
            files={f.relative_to(pending).as_posix():sha256(f) for f in sorted(pending.rglob('*')) if f.is_file()}
            write_json(pending/'manifest.json',{'status':'complete','scope':'step6_cross_cycle_matching','run_id':run_id,'identity':identity,'files':files})
            summary=verify_release(pending,loaded)
            release.parent.mkdir(parents=True,exist_ok=True)
            require(pending.resolve().is_relative_to(output) and release.resolve().is_relative_to(output),'发布路径越界')
            pending.rename(release)
        except Exception as exc:
            if pending.exists():write_json(pending/'failure.json',{'status':'failed','error':str(exc)})
            raise
    temp=output/f'.latest-{uuid.uuid4().hex}.json'
    write_json(temp,{'status':'complete','scope':'step6_cross_cycle_matching','run_id':run_id,
                    'manifest_path':f'releases/{run_id}/manifest.json','manifest_sha256':sha256(release/'manifest.json')})
    temp.replace(output/'latest.json')
    return release,summary


def main():
    import json
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--verify-only',type=Path);args=parser.parse_args()
    if args.verify_only:print(json.dumps(verify_release(args.verify_only)))
    else:
        path,summary=publish();print(json.dumps({'release':str(path),'summary':summary},ensure_ascii=True))


if __name__=='__main__':main()
