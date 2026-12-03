"""第7步发布与回算：冻结修订量、固定窗口趋势与稳定性。"""
import argparse
from itertools import combinations
from pathlib import Path
import uuid

import numpy as np
import xarray as xr

from .forecast_adapter import ROOT, read_json, checked_path, require
from .forecast_events import cell_areas
from .forecast_revisions import VERSION, align_window, snapshot, revision, stability
from .run_stage3_matching import load_inputs as matching_inputs, verify_release as verify_matching
from .run_stage3_four_cycles import content_id
from .prepare_stage3_forecasts import write_json
from .threshold_modes import sha256

CONFIG = 'config/member_b_stage3_revisions_v1.json'
OUTPUT = ROOT/'outputs/member_B_stage3/step7'
NAMES = ('adjacent_revisions', 'fixed_window_trends', 'full_cycle_statistics', 'structural_records', 'summary', 'validation', 'parameters')


def load_inputs():
    p = read_json(ROOT/CONFIG)
    require(p['version']=='forecast-revisions-v1.0.0' and p['stability_consecutive_cycles']==3, '规则版本不支持')
    require(0<=p['minimum_support_fraction']<=1 and 0<=p['minimum_all_pair_spacetime_iou']<=1, '比例非法')
    require(p['minimum_common_samples']>=3 and p['maximum_wave_peak_range_m']>=0 and p['maximum_wave_peak_time_range_hours']>=0, '门槛非法')
    source = checked_path(p['matching_ref']).parent
    loaded = matching_inputs()
    verify_matching(source, loaded)
    refs = [p['matching_ref'], {'path':CONFIG,'sha256':sha256(ROOT/CONFIG)}]
    for name in ('matches.json','family_mapping.json'):
        refs.append({'path':(source/name).relative_to(ROOT).as_posix(),'sha256':sha256(source/name)})
    identity = {'version':VERSION, 'source_refs':refs, 'matching_identity':loaded[-1],
                'code_refs':[{'path':'src/member_b/'+n,'sha256':sha256(ROOT/'src/member_b'/n)} for n in ('forecast_revisions.py','run_stage3_revisions.py')]}
    return p, loaded[2], loaded[3], loaded[4], read_json(source/'matches.json'), read_json(source/'family_mapping.json'), identity


def independent_check(ds, event, support, stats, mask):
    """独立逐格累加面积/极值；不调用 snapshot 或 revision。"""
    a,_,_ = cell_areas(ds)
    observed = {v:[] for v in ('u10_speed','hs')}; areas=[]
    labels=ds.event_number.values; values={v:ds[v].values for v in observed}
    for t in range(len(ds.valid_time)):
        total=0.
        for y,x in np.ndindex(a.shape):
            selected = labels[t,y,x]==event['event_number'] and bool(support[t,y,x])
            require(bool(mask[t,y,x])==selected, '事件修订掩膜错误')
            if selected:
                total+=float(a[y,x])
                for v in observed: observed[v].append(float(values[v][t,y,x]))
        areas.append(total)
    for v,values in observed.items():
        require(stats['peaks'][v]['value']==(max(values) if values else None), '独立峰值核查失败')
        actual={(r['window_time_index'],r['latitude_index'],r['longitude_index']) for r in stats['peaks'][v]['all_maxima']}
        expected={tuple(int(x) for x in row) for row in np.argwhere(mask & (ds[v].values==max(values)))} if values else set()
        require(actual==expected and len(actual)==len(stats['peaks'][v]['all_maxima']), '并列峰证据不完整')
    np.testing.assert_allclose(areas,[r['area_km2'] for r in stats['timeseries']],atol=1e-8)


def calculate(loaded):
    p,ids,datasets,events,matches,families,identity = loaded
    lookup={e['event_version_id']:(i,e) for i,rows in enumerate(events) for e in rows}
    members={m['event_version_id']:m for m in families['members']}
    source_refs={r['path']:r for r in identity['matching_identity']['source_refs']}
    def measure(ds,event,support):
        s,m=snapshot(ds,event,support,p)
        independent_check(ds,event,support,s,m)
        cycle=ds.attrs['cycle_id']
        s['evidence']={'event_masks_ref':next(r for path,r in source_refs.items() if path.endswith(f'cycles/{cycle}/event_masks.nc')),
                       'events_ref':next(r for path,r in source_refs.items() if path.endswith(f'cycles/{cycle}/events.json')),
                       'event_number':event['event_number'], 'variables':['u10_speed','hs','event_number'],
                       'coordinates':'valid_time plus latitude_index/longitude_index; lead_hours identifies original cube sample'}
        return s,m
    full=[]
    for i,rows in enumerate(events):
        for e in rows:
            s,_=measure(datasets[i],e,datasets[i].analysis_valid.values==1)
            full.append(s)
    adjacent=[]; structural=[]; accepted=set()
    for pair in matches:
        for e in pair['edges']:
            if not e['family_continuation_accepted'] or e['needs_review']:
                structural.append({'status':'structure_or_review_required','relation':e,'scalar_revision':None});continue
            old,new=e['old_event_version_id'],e['new_event_version_id']
            accepted.add((old,new))
            i,ea=lookup[old];j,eb=lookup[new]
            ds,support,window=align_window([datasets[i],datasets[j]],p)
            a,ma=measure(ds[0],ea,support);b,mb=measure(ds[1],eb,support)
            area,_,_=cell_areas(ds[0])
            delta=revision(a,b,ma,mb,area,window['status']=='comparable')
            # 与上一步独立保存的几何评分一致，防止修订采用另一种支持域。
            if delta['deltas'] is not None:
                np.testing.assert_allclose(delta['spacetime_iou'],e['score_components']['spacetime_iou'],atol=1e-12)
            adjacent.append({'forecast_family_id':members[old]['forecast_family_id'],'window':window,
                             'old':a,'new':b,'revision':delta,'match_evidence':e['candidate_evidence']})
        structural.extend({'status':'unmatched','record':r,'scalar_revision':None} for r in pair['unmatched'])
    aligned,support,window=align_window(datasets,p)
    area,_,_=cell_areas(aligned[0]);trends=[];saved_masks={}
    for f in families['families']:
        sequence=sorted([lookup[eid] for eid in f['event_version_ids']],key=lambda x:x[0])
        stats=[];masks=[];indices=[]
        for i,e in sequence:
            s,m=measure(aligned[i],e,support);stats.append(s);masks.append(m);indices.append(i)
            saved_masks[e['event_version_id']]=m
        comparisons=[]
        for a,b in combinations(range(len(stats)),2):
            comparisons.append({'old_cycle_id':stats[a]['cycle_id'],'new_cycle_id':stats[b]['cycle_id'],
                                'revision':revision(stats[a],stats[b],masks[a],masks[b],area,window['status']=='comparable')})
        assessments=[]
        for end in range(len(stats)):
            start=max(0,end-2);sub=stats[start:end+1]
            consecutive=all(indices[k+1]-indices[k]==1 and (stats[k]['event_version_id'],stats[k+1]['event_version_id']) in accepted for k in range(start,end))
            result=stability(sub,masks[start:end+1],area,p,window['status']=='comparable',consecutive)
            assessments.append({'as_of_cycle_id':stats[end]['cycle_id'], 'assessment':result})
        trends.append({'forecast_family_id':f['forecast_family_id'],'window':window,'cycles':stats,
                       'pair_revisions':comparisons,'rolling_three_cycle_stability':assessments,
                       'retrospective_fixed_four_cycle_window':True})
    masks_ds=xr.Dataset({'common_analysis_valid':(('valid_time','latitude','longitude'),support.astype('uint8'))},
                        coords={k:aligned[0][k] for k in ('valid_time','latitude','longitude')})
    for eid,m in saved_masks.items():
        masks_ds['event_'+eid]=(('valid_time','latitude','longitude'),m.astype('uint8'))
    summary={'adjacent_revision_count':len(adjacent),'family_count':len(trends),'structural_record_count':len(structural),
             'fixed_common_window':window,'latest_stability':[{'forecast_family_id':t['forecast_family_id'],**t['rolling_three_cycle_stability'][-1]} for t in trends],
             'scientific_calibration':'not_performed','forecast_accuracy_validation':'not_performed'}
    return {'adjacent_revisions':adjacent,'fixed_window_trends':trends,'full_cycle_statistics':full,
            'structural_records':structural,'summary':summary,'validation':{'status':'passed','independent_grid_peak_area_checks':True,
            'adjacent_iou_matches_step6':True},'parameters':p},masks_ds


def verify_release(folder,loaded=None):
    folder=Path(folder);loaded=loaded or load_inputs();m=read_json(folder/'manifest.json')
    require(m['status']=='complete' and m['scope']=='step7_revisions_stability' and m['identity']==loaded[-1] and m['run_id']==content_id(loaded[-1]),'发布身份不一致')
    require(set(m['files'])=={n+'.json' for n in NAMES}|{'fixed_window_masks.nc'},'文件集合不完整')
    for name,h in m['files'].items():require(sha256(folder/name)==h,'产物哈希错误: '+name)
    result,masks=calculate(loaded)
    for n in NAMES:require(read_json(folder/(n+'.json'))==result[n],'回算错误: '+n)
    with xr.open_dataset(folder/'fixed_window_masks.nc',engine='h5netcdf') as ds:xr.testing.assert_equal(ds.load(),masks)
    for ref in loaded[-1]['source_refs']+loaded[-1]['code_refs']:checked_path(ref)
    return result['summary']


def publish(output=OUTPUT):
    loaded=load_inputs();identity=loaded[-1];rid=content_id(identity);output=Path(output).resolve();release=output/'releases'/rid
    if release.exists():summary=verify_release(release,loaded)
    else:
        pending=output/f'.pending-{rid}-{uuid.uuid4().hex}';pending.mkdir(parents=True)
        try:
            result,masks=calculate(loaded)
            for n in NAMES:write_json(pending/(n+'.json'),result[n])
            masks.to_netcdf(pending/'fixed_window_masks.nc',engine='h5netcdf')
            write_json(pending/'manifest.json',{'status':'complete','scope':'step7_revisions_stability','run_id':rid,'identity':identity,
                       'files':{f.name:sha256(f) for f in sorted(pending.iterdir()) if f.is_file()}})
            summary=verify_release(pending,loaded)
            release.parent.mkdir(parents=True,exist_ok=True)
            require(pending.resolve().is_relative_to(output) and release.resolve().is_relative_to(output),'发布路径越界')
            pending.rename(release)
        except Exception as exc:
            write_json(pending/'failure.json',{'status':'failed','error':str(exc)});raise
    temp=output/f'.latest-{uuid.uuid4().hex}.json'
    write_json(temp,{'status':'complete','scope':'step7_revisions_stability','run_id':rid,'manifest_path':f'releases/{rid}/manifest.json','manifest_sha256':sha256(release/'manifest.json')})
    temp.replace(output/'latest.json')
    return release,summary


if __name__=='__main__':
    import json
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--verify-only',type=Path);args=parser.parse_args()
    if args.verify_only:print(json.dumps(verify_release(args.verify_only)))
    else:
        folder,summary=publish();print(json.dumps({'release':str(folder),'summary':summary}))
