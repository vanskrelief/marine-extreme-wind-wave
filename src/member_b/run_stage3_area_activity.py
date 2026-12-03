"""第9步演示区域影响：版本化面积、覆盖率、区间和证据。"""
import argparse
import csv
import io
import importlib.metadata
import json
from pathlib import Path
import uuid

import numpy as np

from .forecast_adapter import ROOT,read_json,checked_path,require
from .run_stage3_point_activity import load_inputs as point_inputs,verify_release as verify_point
from .run_stage3_four_cycles import content_id
from .prepare_stage3_forecasts import write_json
from .threshold_modes import sha256
from .point_activity import STATES,time_windows,compare_windows,timestamp,utc
from .area_activity import VERSION,sample_area

CONFIG='config/member_b_stage3_area_activity_v1.json'
OUTPUT=ROOT/'outputs/member_B_stage3/step9'
NAMES=('area_samples','area_cells','area_windows','window_revisions','summary','parameters','target','representative_grid','validation')


def load_inputs():
    p=read_json(ROOT/CONFIG);cell=read_json(checked_path(p['cell_rule_ref']))
    require(p['confirmation_status']==cell['confirmation_status']=='demo_only_not_real_operation','仅支持演示规则')
    source=checked_path(p['upstream_ref']).parent
    upstream=point_inputs();verify_point(source,upstream)
    require(cell==upstream[0],'格点活动规则偏离第八步')
    geo=read_json(checked_path(cell['target_ref']))
    targets=[f for f in geo['features'] if f['properties']['target_id']==p['target_id']]
    require(len(targets)==1 and targets[0]['geometry']['type']=='Polygon' and targets[0]['properties']['real_operation'] is False,'冻结区域不符')
    require(targets[0]['properties']['sampling_method']=='full_0p5_degree_grid_cells_whose_centers_fall_inside_polygon','区域采样声明不兼容')
    identity={'version':VERSION,'schema_version':'member-b-stage3-area-v1.0.0','upstream_identity':upstream[-1],
              'environment':{n:importlib.metadata.version(n) for n in ('shapely','numpy','pandas','xarray')},
              'source_refs':[p['upstream_ref'],p['cell_rule_ref'],cell['target_ref'],{'path':CONFIG,'sha256':sha256(ROOT/CONFIG)}],
              'code_refs':[{'path':'src/member_b/'+n,'sha256':sha256(ROOT/'src/member_b'/n)} for n in ('area_activity.py','run_stage3_area_activity.py')]}
    return p,cell,targets[0],upstream,identity


def independent_check(ds,target,p,cell,rows,details,grid,groups):
    """冻结矩形专用独立校验：边界选点、球面公式、三态真值和区间交集。"""
    coords=target['geometry']['coordinates'][0]
    xs=[c[0] for c in coords];ys=[c[1] for c in coords]
    require(len(coords)==5 and set(map(tuple,coords[:-1]))=={(x,y) for x in (min(xs),max(xs)) for y in (min(ys),max(ys))},'独立发布核查仅适用冻结矩形')
    selected=[(y,x) for y,lat in enumerate(ds.latitude.values) for x,lon in enumerate(ds.longitude.values) if min(ys)<=lat<=max(ys) and min(xs)<=lon<=max(xs)]
    require(selected==[(c['latitude_index'],c['longitude_index']) for c in grid['cells']],'代表格点选择错误')
    # 与生产的球面积公式等价，用三角恒等式独立计算纬带面积。
    from .identify_events import R
    areas={yx:float(2*R**2*np.deg2rad(.5)*np.cos(np.deg2rad(ds.latitude.values[yx[0]]))*np.sin(np.deg2rad(.25))) for yx in selected}
    total=sum(areas.values());np.testing.assert_allclose(total,grid['represented_area_km2'],rtol=1e-12)
    for i,row in enumerate(rows):
        d=t=j=0.
        for n,(y,x) in enumerate(selected):
            w=float(ds.u10_speed.values[i,y,x]);h=float(ds.hs.values[i,y,x])
            wv=bool(ds.wind_valid.values[i,y,x]==1 and np.isfinite(w));hv=bool(ds.wave_valid.values[i,y,x]==1 and np.isfinite(h))
            state='triggered' if (wv and w>=cell['wind_limit_ms']) or (hv and h>=cell['hs_limit_m']) else ('not_triggered' if wv and hv else 'insufficient_information')
            if not(timestamp(cell['effective_period']['start_utc'])<=timestamp(ds.valid_time.values[i])<=timestamp(cell['effective_period']['end_utc'])):state='insufficient_information'
            require(details[i*len(selected)+n]['state']==state,'独立格点三态错误')
            a=areas[y,x];d+=a*(state!='insufficient_information');t+=a*(state=='triggered');j+=a*(wv and hv)
        np.testing.assert_allclose([row['rule_decidable_area_km2'],row['triggered_area_km2'],row['joint_valid_area_km2']],[d,t,j],rtol=1e-12,atol=1e-8)
        state='insufficient_information'
        if total and d/total+1e-12>=p['minimum_rule_decidable_coverage'] and grid['status']=='fully_within_grid':
            cutoff=p['minimum_triggered_fraction_of_represented_area']*total
            if t+1e-8>=cutoff:state='triggered'
            elif t+total-d<cutoff-1e-8:state='not_triggered'
        require(row['state']==state,'独立区域判断错误')
    for g in groups:
        totals={s:0. for s in STATES};covered=0.
        for a,b in zip(rows,rows[1:]):
            start=max(timestamp(a['valid_time_utc']),timestamp(g['window_start']));end=min(timestamp(b['valid_time_utc']),timestamp(g['window_end']))
            h=max(0.,(end-start).total_seconds()/3600);totals[a['state']]+=h;covered+=h
        totals['insufficient_information']+=g['estimated_duration_hours']-covered
        for s in STATES:np.testing.assert_allclose(totals[s],g['hours_by_state'][s],atol=1e-10)


def calculate(loaded):
    p,cell,target,point,identity=loaded;rid=content_id(identity);upstream=point[2]
    ids,datasets,events,families=upstream[1],upstream[2],upstream[3],upstream[5]
    members={m['event_version_id']:m['forecast_family_id'] for m in families['members']}
    refs=upstream[-1]['matching_identity']['source_refs']
    common={'run_id':rid,'schema_version':identity['schema_version'],'algorithm_version':VERSION,
            'rule_id':p['rule_id'],'rule_version':p['rule_version'],'target_id':p['target_id'],'target_version':p['target_version'],
            'confirmation_status':p['confirmation_status'],'rule_ref':identity['source_refs'][-1],'cell_rule_ref':p['cell_rule_ref']}
    samples=[];cells=[];windows=[];summaries=[];saved_grid=None
    for cid,ds,ev in zip(ids,datasets,events):
        source=next(r for r in refs if r['path'].endswith(f'cycles/{cid}/event_masks.nc'))
        rows,detail,grid=sample_area(ds,target,cell,p)
        if saved_grid is not None:require(grid==saved_grid,'四轮代表网格变化')
        saved_grid=grid;bynum={e['event_number']:e for e in ev}
        for r in detail:
            r.update(common);e=bynum.get(r['event_number']);r['event_version_id']=e['event_version_id'] if e else None
            r['forecast_family_id']=members[e['event_version_id']] if e else None
            r['evidence_refs']=[{**source,'field_or_json_pointer':['u10_speed','hs','wind_valid','wave_valid','event_number'],
                                'grid_indices':r['grid_indices'],'units':{'u10_speed':'m/s','hs':'m'}}]
        for i,r in enumerate(rows):
            r.update(common);r['source_id']=ds.attrs['source_id'];r['init_time_utc']=utc(ds.init_time.values)
            r['evidence_id']=content_id({'run':rid,'cycle':cid,'sample':i})
            r['evidence_refs']=[{'path':'area_cells.json','field_or_json_pointer':f'/{len(cells)+j}'} for j in r.pop('cell_result_indices')]
        full=time_windows(rows,ds.valid_time.values[0],ds.valid_time.values[-1]);task=time_windows(rows,cell['task_window']['start_utc'],cell['task_window']['end_utc'])
        for scope,g in [('full_forecast_horizon',full),('fixed_demo_task_window',task)]:
            g.update(common);g.update(cycle_id=cid,scope=scope)
            for w in g['windows']:
                w.update(common);w['cycle_id']=cid;w['triggered_rules']=[p['rule_id']] if w['state']=='triggered' else []
                w['evidence_refs']=[{'path':'area_samples.json','field_or_json_pointer':f'/{len(samples)+i}','evidence_id':rows[i]['evidence_id']} for i in w['sample_indices']]
            windows.append(g)
        independent_check(ds,target,p,cell,rows,detail,grid,[full,task])
        summaries.append({'cycle_id':cid,'represented_area_km2':grid['represented_area_km2'],'representative_cell_count':grid['cell_count'],
                          'full_horizon_hours_by_state':full['hours_by_state'],'task_hours_by_state':task['hours_by_state'],
                          'minimum_coverage_fraction':min((r['coverage_fraction'] for r in rows if r['coverage_fraction'] is not None),default=None),
                          'minimum_joint_valid_fraction':min((r['joint_valid_fraction'] for r in rows if r['joint_valid_fraction'] is not None),default=None),
                          'maximum_exceedance_fraction':max((r['exceedance_fraction'] for r in rows if r['exceedance_fraction'] is not None),default=None),
                          'terminal_sample_state':rows[-1]['state'],'terminal_sample_additional_hours':0})
        samples.extend(rows);cells.extend(detail)
    task=[g for g in windows if g['scope']=='fixed_demo_task_window']
    revisions=[{**common,'old_cycle_id':a['cycle_id'],'new_cycle_id':b['cycle_id'],'window_start':a['window_start'],'window_end':a['window_end'],
                'evidence_refs':[{'path':'area_windows.json','field_or_json_pointer':f'/{windows.index(g)}'} for g in (a,b)],**compare_windows(a,b)} for a,b in zip(task,task[1:])]
    return {'area_samples':samples,'area_cells':cells,'area_windows':windows,'window_revisions':revisions,
            'parameters':{'regional':p,'cell':cell},'target':target,'representative_grid':saved_grid,
            'summary':{**common,'cycle_count':len(ids),'sample_count':len(samples),'cell_result_count':len(cells),'cycles':summaries,
                       'interpretation':'demo regional restriction only; center-selected full cells; no real operation permission'},
            'validation':{'status':'passed','independent_rectangle_selection':True,'independent_spherical_area':True,
                          'independent_cell_and_region_states':True,'independent_interval_hours':True}}


def csv_mirrors(result):
    data={}
    for name,rows,keys in [('area_samples',result['area_samples'],['run_id','cycle_id','target_id','valid_time_utc','lead_hours','represented_area_km2','triggered_area_km2','rule_decidable_area_km2','joint_valid_area_km2','exceedance_fraction','coverage_fraction','joint_valid_fraction','state']),
                           ('area_windows',[{'scope':g['scope'],**w} for g in result['area_windows'] for w in g['windows']],['run_id','cycle_id','target_id','rule_id','scope','window_start','window_end','estimated_duration_hours','state','left_censored','right_censored'])]:
        out=io.StringIO(newline='');writer=csv.DictWriter(out,fieldnames=keys,extrasaction='ignore',lineterminator='\n');writer.writeheader();writer.writerows(rows);data[name+'.csv']=out.getvalue()
    return data


def verify_release(folder,loaded=None):
    folder=Path(folder);loaded=loaded or load_inputs();m=read_json(folder/'manifest.json')
    require(m['status']=='complete' and m['scope']=='step9_area_activity' and m['identity']==loaded[-1] and m['run_id']==content_id(loaded[-1]),'发布身份不符')
    require(set(m['files'])=={n+'.json' for n in NAMES}|{'area_samples.csv','area_windows.csv'},'发布文件集合不符')
    for name,h in m['files'].items():require(sha256(folder/name)==h,'产物哈希不符: '+name)
    result=calculate(loaded)
    # GeoJSON坐标序列经 JSON 序列化会将 tuple 转换为 list。
    for n in NAMES:require(read_json(folder/(n+'.json'))==json.loads(json.dumps(result[n],allow_nan=False)),'回算不符: '+n)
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
            write_json(pending/'manifest.json',{'status':'complete','scope':'step9_area_activity','run_id':rid,'identity':identity,
                       'schema_version':identity['schema_version'],'rule_version':loaded[0]['rule_version'],'algorithm_version':VERSION,
                       'files':{f.name:sha256(f) for f in sorted(pending.iterdir()) if f.is_file()}})
            summary=verify_release(pending,loaded)
            release.parent.mkdir(parents=True,exist_ok=True)
            require(pending.resolve().is_relative_to(output) and release.resolve().is_relative_to(output),'发布路径越界')
            pending.rename(release)
        except Exception as exc:
            write_json(pending/'failure.json',{'status':'failed','error':str(exc)});raise
    temp=output/f'.latest-{uuid.uuid4().hex}.json'
    write_json(temp,{'status':'complete','scope':'step9_area_activity','run_id':rid,'manifest_path':f'releases/{rid}/manifest.json','manifest_sha256':sha256(release/'manifest.json')})
    temp.replace(output/'latest.json');return release,summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--verify-only',type=Path);args=parser.parse_args()
    if args.verify_only:print(json.dumps(verify_release(args.verify_only)))
    else:
        folder,summary=publish();print(json.dumps({'release':str(folder),'summary':summary}))
