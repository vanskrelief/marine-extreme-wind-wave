"""发布截至 2026-10-10 的已归档预报；保留旧四轮字节，复用正式 B 算法。

所有新事件、匹配、共同窗口和目标结果在 B 端计算并验证。页面只读取发布包。
"""
from copy import deepcopy
from itertools import combinations
from pathlib import Path
import importlib.metadata
import json
import platform
import shutil
import uuid

import numpy as np
import pandas as pd
import xarray as xr

from .forecast_adapter import adapt_cube, attach_monthly_thresholds
from .forecast_events import identify, cell_areas
from .verify_forecast_events import verify_result
from .forecast_candidates import compare
from .forecast_matching import match_pair, build_families
from .forecast_revisions import align_window, snapshot, revision, stability
from .run_stage3_revisions import independent_check
from .run_stage3_four_cycles import write_cycle
from .run_stage3_point_activity import calculate as point_calculate
from .run_stage3_area_activity import calculate as area_calculate
from .stage3_handoff_reader import Handoff, digest, canonical_id, read_json, SCHEMA

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT/'outputs/member_B_stage3/recent_forecasts'
CONFIG = ROOT/'config/member_b_recent_forecasts_v1.json'


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')


def reference(path):
    return {'path': Path(path).relative_to(ROOT).as_posix(), 'sha256': digest(path)}


def section_manifest(stage, rid, section):
    folder=stage/'artifacts'/section
    identity={'parent_run_id':rid,'section':section}
    files={p.relative_to(folder).as_posix():digest(p) for p in sorted(folder.rglob('*'))
           if p.is_file() and p!=folder/'manifest.json'}
    write(folder/'manifest.json',{'status':'complete','run_id':canonical_id(identity),'identity':identity,'files':files})
    return folder/'manifest.json'


def load_inputs(config_path=CONFIG, *, automatic=False):
    config_path = Path(config_path)
    config = read_json(config_path)
    old = Handoff(ROOT/'outputs/member_B_stage3/handoff/latest.json')
    contract = read_json(ROOT/'config/member_b_stage3_contract_v1.json')
    cycles = config['cycles']
    assert cycles == sorted(set(cycles)) and len(cycles) >= 4
    original = [r['cycle_id'] for r in old.entry('events/cycle_catalog.json')]
    assert cycles[:4] == original
    if not automatic:
        expected_new = pd.date_range('2026-09-27T06:00Z', '2026-10-10T18:00Z', freq='6h').strftime('%Y%m%d%H').tolist()
        assert len(cycles) == 59 and cycles[4:] == expected_new
    else:
        assert all(len(c) == 10 and c.isdigit() and c > original[-1]
                   and c[-2:] in ('00', '06', '12', '18') for c in cycles[4:])
    baseline_report = read_json(ROOT/'outputs/member_A_october_baseline_20261011/baseline_verification.json')
    assert baseline_report['status'] == 'passed' and baseline_report['years'] == 20
    assert baseline_report['baseline_id'].endswith('m10-v1-r02')
    baselines, refs = [], [reference(config_path), *[reference(ROOT/'config'/name) for name in
        ('member_b_stage3_contract_v1.json','member_b_stage3_candidate_scoring_v1.json',
         'member_b_stage3_matching_v1.json','member_b_stage3_revisions_v1.json')]]
    for entry in config['baselines']:
        p = ROOT/entry['path']
        assert digest(p) == entry['sha256']
        with xr.open_dataset(p, engine='h5netcdf') as ds:
            baselines.append((ds.load(), entry))
        refs.append(entry)
    archives = {}
    for cid in cycles[4:]:
        folder = ROOT/'data/forecast/ecmwf_ifs'/cid
        manifest = read_json(folder/'manifest.json')
        assert manifest['status'] == 'complete' and manifest['cycle'] == cid
        assert len(manifest['files']) == 75
        assert {(r['param'],r['step']) for r in manifest['files']} == {(p,h) for p in ('10u','10v','swh') for h in range(0,73,3)}
        for r in manifest['files']:
            assert digest(ROOT/r['path']) == r['sha256'], r['path']
        assert digest(folder/'forecast_cube.nc') == manifest['nc_sha256']
        archives[cid] = manifest
        refs.extend([reference(folder/'manifest.json'), reference(folder/'forecast_cube.nc')])
    code_names = ['publish_recent_forecasts.py','forecast_adapter.py','forecast_events.py','verify_forecast_events.py',
                  'forecast_candidates.py','forecast_matching.py','forecast_revisions.py','identify_events.py','event_geojson.py',
                  'point_activity.py','area_activity.py','run_stage3_point_activity.py','run_stage3_area_activity.py',
                  'run_stage3_revisions.py','run_stage3_four_cycles.py']
    identity = {'schema_version': SCHEMA, 'scope':'automatic_verified_forecasts' if automatic else 'archived_forecasts_through_20261010',
                'cycles': cycles, 'source_refs': refs,
                'preserved_handoff': {'run_id':old.manifest['run_id'],'manifest_sha256':digest(old.root/'manifest.json')},
                'code_refs':[reference(ROOT/'src/member_b'/n) for n in code_names],
                'environment':{'python':platform.python_version(), **{n:importlib.metadata.version(n) for n in ('numpy','pandas','xarray','h5netcdf','shapely','scipy')}}}
    return config, old, contract, baselines, archives, identity


def publish(config_path=CONFIG, *, output_path=OUTPUT, automatic=False, reuse_bundle=None):
    """先完成独立数值核查和包校验，再发布；自动模式保留已验证的逐轮结果。"""
    config_path, output_path = Path(config_path), Path(output_path)
    config, old, contract, baselines, archives, identity = load_inputs(config_path, automatic=automatic)
    rid = canonical_id(identity)
    release = output_path/'releases'/rid
    if release.exists():
        Handoff(release/'manifest.json')
        return release
    stage = output_path/('.pending-'+rid+'-'+uuid.uuid4().hex)
    stage.mkdir(parents=True)
    cycles = config['cycles']
    datasets, events, contexts, summaries = {}, {}, {}, []
    preserved = []
    for cid in cycles:
        folder = stage/'artifacts/events/cycles'/cid
        reusable = None
        if cid in cycles[:4]:
            reusable = old
        elif reuse_bundle is not None and f'events/cycles/{cid}/events.json' in reuse_bundle.index['entries']:
            previous_codes = {r['path']: r['sha256'] for r in reuse_bundle.manifest['identity']['code_refs']}
            numerical_codes = [r for r in identity['code_refs'] if not r['path'].endswith('/publish_recent_forecasts.py')]
            previous_context = reuse_bundle.entry(f'events/cycles/{cid}/input_context.json')
            expected_sources = [reference(ROOT/'data/forecast/ecmwf_ifs'/cid/'manifest.json'),
                                reference(ROOT/'data/forecast/ecmwf_ifs'/cid/'forecast_cube.nc'), *config['baselines']]
            if (all(previous_codes.get(r['path']) == r['sha256'] for r in numerical_codes)
                    and previous_context['source_refs'] == expected_sources
                    and reuse_bundle.manifest['identity']['source_refs'][1:5] == identity['source_refs'][1:5]):
                reusable = reuse_bundle
        if reusable is not None:
            prefix = f'events/cycles/{cid}/'
            for key, ref in reusable.index['entries'].items():
                if key.startswith(prefix):
                    target = folder/key.removeprefix(prefix)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(reusable.path(ref['path']), target)
                    assert digest(target) == ref['sha256']
                    preserved.append(key)
            with xr.open_dataset(folder/'event_masks.nc', engine='h5netcdf') as ds:
                datasets[cid] = ds.load()
            events[cid] = read_json(folder/'events.json')
            contexts[cid] = read_json(folder/'input_context.json')
        else:
            source = ROOT/'data/forecast/ecmwf_ifs'/cid
            manifest = archives[cid]
            with xr.open_dataset(source/'forecast_cube.nc', engine='h5netcdf') as opened:
                cube = opened.load()
            record = {'cycle_id':cid,'source_id':'ecmwf_ifs_open_data_fc_oper_wave_0p25',
                      'status':'complete','lead_count':25,'init_time_utc':manifest['init_time'],
                      'valid_time_start_utc':str(cube.valid_time.values[0].astype('datetime64[s]'))+'Z',
                      'valid_time_end_utc':str(cube.valid_time.values[-1].astype('datetime64[s]'))+'Z',
                      'ready_at_utc':manifest['updated_utc'],'manifest_sha256':digest(source/'manifest.json'),
                      'cube_sha256':manifest['nc_sha256'],'cube_path':(source/'forecast_cube.nc').relative_to(ROOT).as_posix(),
                      'manifest_path':(source/'manifest.json').relative_to(ROOT).as_posix(),
                      'raw_field_count':75,'provider_published_at_utc':None,
                      'provider_published_status':'unknown_not_available_in_archived_metadata',
                      'verified_at_utc':manifest.get('verification',{}).get('verified_utc'),
                      'ready_status':'complete_archive_verified',
                      'storm_id':None,'track_bulletin_id':None,'track_source_sha256':None,'track_issue_time_utc':None}
            adapted, coverage = attach_monthly_thresholds(adapt_cube(cube,record,contract),baselines)
            assert all(r['analysis_status']!='missing_month_baseline' for r in coverage)
            context = {'input_record':record,'coverage_by_time':coverage,'input_package_ref':reference(config_path),
                       'source_refs':[reference(source/'manifest.json'),reference(source/'forecast_cube.nc'),*config['baselines']]}
            cycle_identity = {'cycle_id':cid,'source_refs':context['source_refs'],'code_refs':identity['code_refs'],
                              'event_rule':contract['event_rule']}
            crid = canonical_id(cycle_identity)
            result = identify(adapted,contract,record,[],crid)
            result['validation'] = verify_result(adapted,result['masks'],result,contract)
            write_cycle(folder,result,{'run_id':crid,'identity':cycle_identity,'metadata':context})
            datasets[cid], events[cid], contexts[cid] = result['masks'], result['events'], context
        summaries.append(read_json(folder/'summary.json'))
        print(f"{cid}: {len(events[cid])} events; exact source and event checks passed", flush=True)
    write(stage/'artifacts/events/cycle_catalog.json',summaries)
    # 已检出事件的区域并集统计也在 B 端发布；零事件不阻止展示真实风浪场。
    regional = {}
    area,_,_ = cell_areas(datasets[cycles[0]])
    for cid in cycles:
        original = datasets[cid]
        union = original.event_number.values > 0
        aggregate = original.copy(deep=True)
        aggregate['event_number'] = (original.event_number.dims,union.astype('int32'))
        regional[cid] = aggregate
        rows = [{'valid_time_utc':str(t.astype('datetime64[s]'))+'Z',
                 'area_km2':float((union[i]*area).sum()),
                 'event_count':len(set(original.event_number.values[i].ravel())-{0}),
                 'analysis_valid_cells':int(original.analysis_valid.values[i].sum())}
                for i,t in enumerate(original.valid_time.values)]
        for i,row in enumerate(rows):
            expected=sum(float(area[y,x]) for y,x in np.argwhere(original.event_number.values[i]>0))
            np.testing.assert_allclose(row['area_km2'],expected,atol=1e-8)
        write(stage/f'artifacts/events/cycles/{cid}/all_events_timeseries.json',rows)

    scoring = deepcopy(old.entry('matching/scoring_parameters.json')) if 'matching/scoring_parameters.json' in old.index['entries'] else read_json(ROOT/'config/member_b_stage3_candidate_scoring_v1.json')
    matching = read_json(ROOT/'config/member_b_stage3_matching_v1.json')
    policy = read_json(ROOT/'config/member_b_stage3_revisions_v1.json')
    policy['stability_window'] = 'latest up to four members of each family, common absolute valid time and common analysis support'
    matches, candidates = [], []
    for a,b in zip(cycles,cycles[1:]):
        report,_ = compare(datasets[a],datasets[b],events[a],events[b],scoring)
        candidates.append(report)
        matches.append(match_pair(report,[e['event_version_id'] for e in events[a]],[e['event_version_id'] for e in events[b]],matching))
    families = build_families([events[c] for c in cycles],matches,rid)
    write(stage/'artifacts/matching/matches.json',matches)
    write(stage/'artifacts/matching/candidates.json',candidates)
    write(stage/'artifacts/matching/family_mapping.json',families)
    write(stage/'artifacts/matching/review_queue.json',[r for m in matches for r in m['review_queue']])
    write(stage/'artifacts/matching/reappearance_candidates.json',[])
    write(stage/'artifacts/matching/parameters.json',matching)
    write(stage/'artifacts/matching/scoring_parameters.json',scoring)

    event_lookup = {e['event_version_id']:e for cid in cycles for e in events[cid]}
    pairs, trends, full = [], [], []
    def measure(ds,event,support):
        stats, mask = snapshot(ds,event,support,policy)
        independent_check(ds,event,support,stats,mask)
        return stats,mask
    for cid in cycles:
        for e in events[cid]:
            stat,_ = measure(datasets[cid],e,datasets[cid].analysis_valid.values==1)
            full.append(stat)
    for family in families['families']:
        members = sorted([m for m in families['members'] if m['forecast_family_id']==family['forecast_family_id']],key=lambda m:m['cycle_id'])
        for old_m,new_m in combinations(members,2):
            ds,support,window = align_window([datasets[m['cycle_id']] for m in (old_m,new_m)],policy)
            if not window['valid_times_utc']:continue
            a,ma = measure(ds[0],event_lookup[old_m['event_version_id']],support)
            b,mb = measure(ds[1],event_lookup[new_m['event_version_id']],support)
            area,_,_ = cell_areas(ds[0])
            change = revision(a,b,ma,mb,area,window['status']=='comparable')
            if change['deltas']:
                union=sum(float(area[y,x]) for t,y,x in np.argwhere(ma|mb))
                intersection=sum(float(area[y,x]) for t,y,x in np.argwhere(ma&mb))
                np.testing.assert_allclose(change['spacetime_iou'],intersection/union,rtol=1e-12)
            pairs.append({'forecast_family_id':family['forecast_family_id'],'window':window,'old':a,'new':b,'revision':change})
        latest = members[-4:]
        ds,support,window = align_window([datasets[m['cycle_id']] for m in latest],policy)
        if not window['valid_times_utc']:continue
        stats,masks = [],[]
        for d,m in zip(ds,latest):
            s,mask = measure(d,event_lookup[m['event_version_id']],support)
            stats.append(s);masks.append(mask)
        area,_,_ = cell_areas(ds[0])
        assessments=[]
        for end in range(len(stats)):
            start=max(0,end-2)
            consecutive=all(pd.to_datetime(stats[k+1]['cycle_id'],format='%Y%m%d%H')-pd.to_datetime(stats[k]['cycle_id'],format='%Y%m%d%H')==pd.Timedelta(hours=6) for k in range(start,end))
            assessments.append({'as_of_cycle_id':stats[end]['cycle_id'],'assessment':stability(stats[start:end+1],masks[start:end+1],area,policy,window['status']=='comparable',consecutive)})
        trends.append({'forecast_family_id':family['forecast_family_id'],'window':window,'cycles':stats,
                       'pair_revisions':[],'rolling_three_cycle_stability':assessments,'retrospective_fixed_four_cycle_window':False})
    # 任意共同覆盖的两版也可比较区域并集；不需要先出现可匹配的同一家族。
    regional_event = {'event_version_id':None,'event_number':1,'quality_flags':['retained_event_union']}
    regional_pairs=[]
    for a,b in combinations(cycles,2):
        if pd.to_datetime(b,format='%Y%m%d%H')-pd.to_datetime(a,format='%Y%m%d%H')>pd.Timedelta(hours=72):continue
        ds,support,window=align_window([regional[a],regional[b]],policy)
        if not window['valid_times_utc']:continue
        sa,ma=measure(ds[0],regional_event,support);sb,mb=measure(ds[1],regional_event,support)
        change=revision(sa,sb,ma,mb,area,window['status']=='comparable')
        if change['deltas']:
            denominator=sum(float(area[y,x]) for t,y,x in np.argwhere(ma|mb))
            numerator=sum(float(area[y,x]) for t,y,x in np.argwhere(ma&mb))
            np.testing.assert_allclose(change['spacetime_iou'],numerator/denominator,rtol=1e-12)
        regional_pairs.append({'forecast_family_id':None,'comparison_scope':'all_retained_events_union',
                               'window':window,'old':sa,'new':sb,'revision':change})
    cohort=cycles[-4:]
    aligned,support,window=align_window([regional[c] for c in cohort],policy)
    region_stats,region_masks=[],[]
    for ds in aligned:
        stat,mask=measure(ds,regional_event,support);region_stats.append(stat);region_masks.append(mask)
    assessments=[{'as_of_cycle_id':region_stats[i]['cycle_id'],
                  'assessment':stability(region_stats[max(0,i-2):i+1],region_masks[max(0,i-2):i+1],area,policy,window['status']=='comparable',
                      all(pd.to_datetime(cohort[k+1],format='%Y%m%d%H')-pd.to_datetime(cohort[k],format='%Y%m%d%H')==pd.Timedelta(hours=6)
                          for k in range(max(0,i-2),i)))}
                 for i in range(len(region_stats))]
    trends.append({'forecast_family_id':None,'comparison_scope':'all_retained_events_union','window':window,
                   'cycles':region_stats,'pair_revisions':[],'rolling_three_cycle_stability':assessments,
                   'retrospective_fixed_four_cycle_window':False})
    adjacent = [p for p in pairs if cycles.index(p['new']['cycle_id'])-cycles.index(p['old']['cycle_id'])==1]
    structural = [{'status':'structure_or_review_required','relation':e,'scalar_revision':None} for m in matches for e in m['edges'] if not e['family_continuation_accepted']]
    for name,value in {'pair_comparisons':pairs,'regional_pair_comparisons':regional_pairs,'adjacent_revisions':adjacent,'fixed_window_trends':trends,
                       'full_cycle_statistics':full,'structural_records':structural,'parameters':policy}.items():
        write(stage/f'artifacts/revisions/{name}.json',value)
    print(f'Matching and common-window checks passed: {len(families["families"])} families, {len(pairs)} pairs',flush=True)

    # 目标仍为原演示点区，数值阈值不变。任务时段改为最新版本的 72 小时覆盖。
    targets = read_json(ROOT/'config/member_a_stage3_demo_targets_v1.geojson')
    point_policy = deepcopy(old.entry('point/parameters.json'))
    point_policy['rule_version']='recent-demo-1.0.0'
    point_policy['effective_period']={'start_utc':contexts[cycles[0]]['input_record']['valid_time_start_utc'],
                                      'end_utc':contexts[cycles[-1]]['input_record']['valid_time_end_utc'],'end_inclusive_for_sample':True}
    point_policy['task_window']={'start_utc':contexts[cycles[-1]]['input_record']['valid_time_start_utc'],
                                'end_utc':contexts[cycles[-1]]['input_record']['valid_time_end_utc'],'selection_basis':'latest archived forecast horizon; demo task only'}
    revision_manifest=section_manifest(stage,rid,'revisions')
    point_policy['upstream_ref']={'path':(release/'artifacts/revisions/manifest.json').relative_to(ROOT).as_posix(),
                                  'sha256':digest(revision_manifest)}
    write(stage/'artifacts/point/parameters.json',point_policy)
    point_rule_ref={'path':(release/'artifacts/point/parameters.json').relative_to(ROOT).as_posix(),
                    'sha256':digest(stage/'artifacts/point/parameters.json')}
    area_policy = deepcopy(old.entry('area/parameters.json')['regional'])
    area_policy['rule_version']='recent-demo-1.0.0'
    area_policy['cell_rule_ref']=point_rule_ref
    mask_refs=[{'path':(release/f'artifacts/events/cycles/{cid}/event_masks.nc').relative_to(ROOT).as_posix(),
                'sha256':digest(stage/f'artifacts/events/cycles/{cid}/event_masks.nc')} for cid in cycles]
    upstream=(None,cycles,[datasets[c] for c in cycles],[events[c] for c in cycles],None,families,{'matching_identity':{'source_refs':mask_refs}})
    common_refs=[reference(config_path),point_policy['target_ref']]
    point_identity={'schema_version':'member-b-stage3-point-v1.0.0','source_refs':[*common_refs,point_rule_ref],'parent_run_id':rid}
    point_target=next(f for f in targets['features'] if f['properties']['target_id']==point_policy['target_id'])
    point_loaded=(point_policy,point_target,upstream,point_identity)
    point_result=point_calculate(point_loaded)
    for name,value in point_result.items():write(stage/f'artifacts/point/{name}.json',value)
    point_manifest=section_manifest(stage,rid,'point')
    area_policy['upstream_ref']={'path':(release/'artifacts/point/manifest.json').relative_to(ROOT).as_posix(),
                                 'sha256':digest(point_manifest)}
    write(stage/'artifacts/area/parameters.json',{'regional':area_policy,'cell':point_policy})
    area_rule_ref={'path':(release/'artifacts/area/parameters.json').relative_to(ROOT).as_posix(),
                   'sha256':digest(stage/'artifacts/area/parameters.json')}
    area_identity={'schema_version':'member-b-stage3-area-v1.0.0','source_refs':[*common_refs,area_rule_ref],'parent_run_id':rid}
    area_target=next(f for f in targets['features'] if f['properties']['target_id']==area_policy['target_id'])
    area_result=area_calculate((area_policy,point_policy,area_target,point_loaded,area_identity))
    for section,result in [('point',point_result),('area',area_result)]:
        for name,value in result.items():write(stage/f'artifacts/{section}/{name}.json',value)

    # 发布包及索引均自包含；原始 GRIB/cube 明确留在外部档案。
    source_map={}
    if reuse_bundle is not None:
        # 复用的逐轮来源记录仍指向原配置，将其原字节一并带入新包。
        for name in reuse_bundle.files:
            if name.startswith('contracts/'):
                (stage/name).parent.mkdir(parents=True,exist_ok=True)
                shutil.copy2(reuse_bundle.path(name),stage/name)
        source_map.update({name:ref for name,ref in reuse_bundle.index['source_map'].items()
                           if ref['path'].startswith('contracts/')})
    for ref in identity['source_refs']:
        if ref['path'].startswith('config/'):
            dest='contracts/'+ref['path'];(stage/dest).parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(ROOT/ref['path'],stage/dest);source_map[ref['path']]={'path':dest,'sha256':ref['sha256']}
    for name in ('member_a_stage3_demo_targets_v1.geojson',):
        dest='contracts/config/'+name;shutil.copy2(ROOT/'config'/name,stage/dest)
        source_map['config/'+name]={'path':dest,'sha256':digest(stage/dest)}
    for cid,ref in zip(cycles,mask_refs):
        source_map[ref['path']]={'path':f'artifacts/events/cycles/{cid}/event_masks.nc','sha256':ref['sha256']}
    for bundle in (old, reuse_bundle):
        if bundle is not None:
            for original,ref in bundle.index['source_map'].items():
                if any(ref['path'].startswith(f'artifacts/events/cycles/{c}/') for c in cycles) and (stage/ref['path']).is_file():
                    if digest(stage/ref['path']) == ref['sha256']:source_map[original]=ref
    sections={}
    for section in ('events','matching','revisions','point','area'):
        folder=stage/'artifacts'/section
        section_manifest(stage,rid,section)
        sections[section]={'root':'artifacts/'+section,'manifest':{'path':f'artifacts/{section}/manifest.json','sha256':digest(folder/'manifest.json')}}
    entries={p.relative_to(stage/'artifacts').as_posix():{'path':p.relative_to(stage).as_posix(),'sha256':digest(p)}
             for p in sorted((stage/'artifacts').rglob('*')) if p.is_file()}
    for ref in entries.values():
        source_map[(release/ref['path']).relative_to(ROOT).as_posix()]=ref
    write(stage/'index.json',{'schema_version':SCHEMA,'run_id':rid,'sections':sections,'entries':entries,'source_map':source_map,
                            'consumer_policy':'read verified results only','raw_archive_policy':'external_archive_required'})
    write(stage/'provenance.json',identity['source_refs'])
    summary={'status':'passed','cycle_count':len(cycles),'new_cycle_count':len(cycles)-4,'preserved_cycle_count':4,
             'reused_cycle_file_count':len(preserved),
             'event_version_count':sum(len(events[c]) for c in cycles),'family_count':len(families['families']),
             'pair_comparison_count':len(pairs),'regional_pair_comparison_count':len(regional_pairs),'zero_event_cycles':[c for c in cycles if not events[c]],
             'first_init_utc':contexts[cycles[0]]['input_record']['init_time_utc'],
             'last_init_utc':contexts[cycles[-1]]['input_record']['init_time_utc'],
             'last_valid_time_utc':contexts[cycles[-1]]['input_record']['valid_time_end_utc'],
             'checks':['all raw and cube hashes','exact time and grid adapter','monthly P95 selection','independent event checks',
                       'original four-cycle files preserved','independent common-window peaks, area, ties and IoU',
                       'independent point/area states and interval duration'],
             'operational_replay_demonstrated':False,'forecast_accuracy_validated':False}
    write(stage/'delivery_summary.json',summary)
    (stage/'README.md').write_text(f'已验证预报分析：共 {len(cycles)} 版，最新起报 {summary["last_init_utc"]}，保留原四版。月份按有效时间选择；页面只读。\n',encoding='utf-8')
    shutil.copy2(ROOT/'src/member_b/stage3_handoff_reader.py',stage/'reader.py')
    files={p.relative_to(stage).as_posix():digest(p) for p in sorted(stage.rglob('*')) if p.is_file()}
    write(stage/'manifest.json',{'status':'complete','schema_version':SCHEMA,'run_id':rid,'identity':identity,'files':files})
    Handoff(stage/'manifest.json')
    release.parent.mkdir(parents=True,exist_ok=True)
    stage.rename(release)
    write(output_path/'.latest.json.tmp',{'status':'complete','schema_version':SCHEMA,'run_id':rid,
          'manifest_path':f'releases/{rid}/manifest.json','manifest_sha256':digest(release/'manifest.json')})
    (output_path/'.latest.json.tmp').replace(output_path/'latest.json')
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    return release


if __name__=='__main__':
    publish()
