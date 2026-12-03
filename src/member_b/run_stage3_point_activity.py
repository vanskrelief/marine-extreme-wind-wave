"""第8步：四轮固定演示点超限判断与估计时间窗发布。"""
import argparse
import csv
import io
import json
from pathlib import Path
import uuid

import numpy as np

from .forecast_adapter import ROOT,read_json,checked_path,require
from .run_stage3_revisions import load_inputs as revision_inputs,verify_release as verify_revisions
from .run_stage3_four_cycles import content_id
from .prepare_stage3_forecasts import write_json
from .threshold_modes import sha256
from .point_activity import VERSION,STATES,sample_point,time_windows,compare_windows,timestamp,utc

CONFIG='config/member_b_stage3_point_activity_v1.json'
OUTPUT=ROOT/'outputs/member_B_stage3/step8'
NAMES=('point_samples','point_windows','window_revisions','summary','parameters','target','validation')


def load_inputs():
    p=read_json(ROOT/CONFIG)
    require(p['confirmation_status']=='demo_only_not_real_operation','仅发布演示活动规则')
    require(p['sampling_interval_hours']==3,'采样规则不兼容')
    require(timestamp(p['effective_period']['start_utc'])<=timestamp(p['task_window']['start_utc'])<timestamp(p['task_window']['end_utc'])<=timestamp(p['effective_period']['end_utc']),'任务超出规则有效期')
    source=checked_path(p['upstream_ref']).parent
    loaded=revision_inputs();verify_revisions(source,loaded)
    geo=read_json(checked_path(p['target_ref']))
    targets=[f for f in geo['features'] if f['properties']['target_id']==p['target_id']]
    require(len(targets)==1 and targets[0]['geometry']['type']=='Point','目标点不唯一')
    target=targets[0]
    require(target['properties']['sampling_method']=='exact_grid_coordinate' and target['properties']['real_operation'] is False,'目标属性不兼容')
    refs=[p['upstream_ref'],p['target_ref'],{'path':CONFIG,'sha256':sha256(ROOT/CONFIG)}]
    identity={'version':VERSION,'schema_version':'member-b-stage3-point-v1.0.0','source_refs':refs,'upstream_identity':loaded[-1],
              'code_refs':[{'path':'src/member_b/'+n,'sha256':sha256(ROOT/'src/member_b'/n)} for n in ('point_activity.py','run_stage3_point_activity.py')]}
    return p,target,loaded,identity


def independent_check(ds,target,rule,samples,windows):
    """用源格点单独求真值；逐段交集累加核验时间守恒，不复用时窗函数。"""
    lon,lat=target['geometry']['coordinates'];point=ds.sel(latitude=lat,longitude=lon)
    expected=[]
    for i in range(len(samples)):
        w=float(point.u10_speed.values[i]);h=float(point.hs.values[i])
        wv=bool(point.wind_valid.values[i]==1 and np.isfinite(w));hv=bool(point.wave_valid.values[i]==1 and np.isfinite(h))
        active=(wv and w>=rule['wind_limit_ms']) or (hv and h>=rule['hs_limit_m'])
        state='triggered' if active else ('not_triggered' if wv and hv else 'insufficient_information')
        effective=timestamp(rule['effective_period']['start_utc'])<=timestamp(ds.valid_time.values[i])<=timestamp(rule['effective_period']['end_utc'])
        if not effective:state='insufficient_information'
        expected.append(state)
        require(samples[i]['state']==state,'源值独立三态判断不符')
        require(samples[i]['wind_ms']==(w if wv else None) and samples[i]['hs_m']==(h if hv else None),'点物理量不符')
    for group in windows:
        start,end=timestamp(group['window_start']),timestamp(group['window_end'])
        totals={s:0. for s in STATES};covered=0.
        for i in range(len(samples)-1):
            a,b=timestamp(ds.valid_time.values[i]),timestamp(ds.valid_time.values[i+1])
            if (b-a).total_seconds()!=10800:continue
            length=max(0.,(min(end,b)-max(start,a)).total_seconds()/3600)
            totals[expected[i]]+=length;covered+=length
        totals['insufficient_information']+=(end-start).total_seconds()/3600-covered
        for state in STATES:np.testing.assert_allclose(group['hours_by_state'][state],totals[state],atol=1e-12)
        require(group['windows'][0]['window_start']==group['window_start'] and group['windows'][-1]['window_end']==group['window_end'],'窗口边界遗漏')
        require(all(a['window_end']==b['window_start'] for a,b in zip(group['windows'],group['windows'][1:])),'时窗不连续或重叠')
        np.testing.assert_allclose(sum(w['estimated_duration_hours'] for w in group['windows']),(end-start).total_seconds()/3600)


def calculate(loaded):
    p,target,upstream,identity=loaded;rid=content_id(identity)
    ids,datasets,events,families=upstream[1],upstream[2],upstream[3],upstream[5]
    member_map={m['event_version_id']:m['forecast_family_id'] for m in families['members']}
    refs=upstream[-1]['matching_identity']['source_refs']
    samples=[];windows=[];summaries=[]
    common={'run_id':rid,'schema_version':identity['schema_version'],'algorithm_version':VERSION,
            'rule_id':p['rule_id'],'rule_version':p['rule_version'],'target_id':p['target_id'],'target_version':p['target_version'],
            'confirmation_status':p['confirmation_status'],'rule_ref':identity['source_refs'][-1],'target_ref':p['target_ref']}
    for cid,ds,ev in zip(ids,datasets,events):
        source=next(r for r in refs if r['path'].endswith(f'cycles/{cid}/event_masks.nc'))
        bynum={e['event_number']:e for e in ev}
        rows=sample_point(ds,target,p)
        for i,r in enumerate(rows):
            e=bynum.get(r['event_number']);r.update(common)
            r['source_id']=ds.attrs['source_id'];r['init_time_utc']=utc(ds.init_time.values)
            r['event_version_id']=e['event_version_id'] if e else None
            r['forecast_family_id']=member_map[e['event_version_id']] if e else None
            r['evidence_refs']=[{**source,'field_or_json_pointer':['u10_speed','hs','wind_valid','wave_valid','event_number'],
                                 'grid_indices':r['grid_indices'],'valid_time_utc':r['valid_time_utc'],'cycle_id':cid,
                                 'units':{'u10_speed':'m/s','hs':'m','wind_valid':'boolean','wave_valid':'boolean','event_number':'label'}}]
            r['evidence_id']=content_id({'run_id':rid,'cycle':cid,'sample_index':i,'target':p['target_id']})
        full=time_windows(rows,ds.valid_time.values[0],ds.valid_time.values[-1])
        task=time_windows(rows,p['task_window']['start_utc'],p['task_window']['end_utc'])
        for scope,group in [('full_forecast_horizon',full),('fixed_demo_task_window',task)]:
            group.update(common);group.update(cycle_id=cid,scope=scope)
            for window in group['windows']:
                window.update({k:common[k] for k in ('target_id','target_version','rule_id','rule_version','run_id')})
                window['cycle_id']=cid
                window['triggered_rules']=[p['rule_id']] if window['state']=='triggered' else []
                window['evidence_refs']=[{'path':'point_samples.json','field_or_json_pointer':f'/{len(samples)+i}', 'evidence_id':rows[i]['evidence_id']} for i in window['sample_indices']]
            windows.append(group)
        independent_check(ds,target,p,rows,[full,task])
        summaries.append({'cycle_id':cid,'full_horizon_hours_by_state':full['hours_by_state'],'task_hours_by_state':task['hours_by_state'],
                          'sample_state_counts':{s:sum(r['state']==s for r in rows) for s in STATES},
                          'climate_event_sample_count':sum(r['event_version_id'] is not None for r in rows),
                          'terminal_sample_state':rows[-1]['state'],'terminal_sample_additional_hours':0})
        samples.extend(rows)
    task=[r for r in windows if r['scope']=='fixed_demo_task_window']
    revisions=[{**common,'old_cycle_id':a['cycle_id'],'new_cycle_id':b['cycle_id'],
                'window_start':a['window_start'],'window_end':a['window_end'],
                'evidence_refs':[{'path':'point_windows.json','field_or_json_pointer':f'/{windows.index(g)}'} for g in (a,b)],
                **compare_windows(a,b)} for a,b in zip(task,task[1:])]
    return {'point_samples':samples,'point_windows':windows,'window_revisions':revisions,'parameters':p,'target':target,
            'summary':{**common,'cycle_count':len(ids),'sample_count':len(samples),'cycles':summaries,
                       'interpretation':'triggered demo restriction / not triggered configured restriction / insufficient information; no safe-operation claim'},
            'validation':{'status':'passed','source_point_truth_table_verified':True,'interval_overlap_independently_summed':True,'full_horizon_max_hours':72,'terminal_extension_hours':0}}


def csv_mirrors(result):
    data={}
    for name,rows,keys in [('point_samples',result['point_samples'],['run_id','cycle_id','target_id','rule_id','rule_version','valid_time_utc','lead_hours','wind_ms','hs_m','state']),
                           ('point_windows',[{'scope':g['scope'],**w} for g in result['point_windows'] for w in g['windows']],['run_id','cycle_id','target_id','rule_id','scope','window_start','window_end','estimated_duration_hours','state','left_censored','right_censored'])]:
        out=io.StringIO(newline='');writer=csv.DictWriter(out,fieldnames=keys,extrasaction='ignore',lineterminator='\n');writer.writeheader();writer.writerows(rows)
        data[name+'.csv']=out.getvalue()
    return data


def verify_release(folder,loaded=None):
    folder=Path(folder);loaded=loaded or load_inputs();m=read_json(folder/'manifest.json')
    require(m['status']=='complete' and m['scope']=='step8_point_activity' and m['identity']==loaded[-1] and m['run_id']==content_id(loaded[-1]),'发布身份不符')
    require(set(m['files'])=={n+'.json' for n in NAMES}|{'point_samples.csv','point_windows.csv'},'发布文件集合不符')
    for name,h in m['files'].items():require(sha256(folder/name)==h,'产物哈希不符: '+name)
    result=calculate(loaded)
    for name in NAMES:require(read_json(folder/(name+'.json'))==result[name],'JSON回算不符: '+name)
    for name,value in csv_mirrors(result).items():require((folder/name).read_text(encoding='utf-8')==value,'CSV镜像不符')
    for ref in loaded[-1]['source_refs']+loaded[-1]['code_refs']:checked_path(ref)
    return result['summary']


def publish(output=OUTPUT):
    loaded=load_inputs();identity=loaded[-1];rid=content_id(identity);output=Path(output).resolve();release=output/'releases'/rid
    if release.exists():summary=verify_release(release,loaded)
    else:
        pending=output/f'.pending-{rid}-{uuid.uuid4().hex}';pending.mkdir(parents=True)
        try:
            result=calculate(loaded)
            for n in NAMES:write_json(pending/(n+'.json'),result[n])
            for name,value in csv_mirrors(result).items():(pending/name).write_text(value,encoding='utf-8',newline='')
            write_json(pending/'manifest.json',{'status':'complete','scope':'step8_point_activity','run_id':rid,'identity':identity,
                       'schema_version':identity['schema_version'],'rule_version':loaded[0]['rule_version'],'algorithm_version':VERSION,
                       'files':{f.name:sha256(f) for f in sorted(pending.iterdir()) if f.is_file()}})
            summary=verify_release(pending,loaded)
            release.parent.mkdir(parents=True,exist_ok=True)
            require(pending.resolve().is_relative_to(output) and release.resolve().is_relative_to(output),'发布路径越界')
            pending.rename(release)
        except Exception as exc:
            write_json(pending/'failure.json',{'status':'failed','error':str(exc)});raise
    temp=output/f'.latest-{uuid.uuid4().hex}.json'
    write_json(temp,{'status':'complete','scope':'step8_point_activity','run_id':rid,'manifest_path':f'releases/{rid}/manifest.json','manifest_sha256':sha256(release/'manifest.json')})
    temp.replace(output/'latest.json')
    return release,summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--verify-only',type=Path);args=parser.parse_args()
    if args.verify_only:print(json.dumps(verify_release(args.verify_only)))
    else:
        folder,summary=publish();print(json.dumps({'release':str(folder),'summary':summary}))
