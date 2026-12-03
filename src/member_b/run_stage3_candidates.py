"""第5步：发布固定前两轮共同窗口、候选评分和参数敏感性记录。"""
import argparse
import copy
import hashlib
import importlib.metadata
import json
from pathlib import Path
import uuid

import numpy as np
import xarray as xr

from .forecast_adapter import ROOT, checked_path, read_json, require
from .forecast_candidates import compare, VERSION
from .forecast_events import cell_areas
from .prepare_stage3_forecasts import write_json
from .run_stage3_four_cycles import verify_release as verify_batch, content_id
from .threshold_modes import sha256

CONFIG = 'config/member_b_stage3_candidate_scoring_v1.json'
OUTPUT = ROOT / 'outputs/member_B_stage3/step5'
FILES = {'comparison.json', 'common_support.nc', 'sensitivity.json', 'validation.json', 'parameters.json'}


def load_inputs():
    params = read_json(ROOT / CONFIG)
    batch_path = checked_path(params['source_batch_ref'])
    verify_batch(batch_path.parent)
    datasets, events, refs = [], [], [params['source_batch_ref']]
    for cycle in (params['old_cycle_id'], params['new_cycle_id']):
        folder = batch_path.parent / 'cycles' / cycle
        manifest = read_json(folder / 'manifest.json')
        for name in ('event_masks.nc', 'events.json'):
            ref = {'path': (folder/name).relative_to(ROOT).as_posix(), 'sha256': manifest['files'][name]}
            checked_path(ref)
            refs.append(ref)
        with xr.open_dataset(folder / 'event_masks.nc', engine='h5netcdf') as ds:
            datasets.append(ds.load())
        events.append(read_json(folder / 'events.json'))
    identity = {'version': VERSION, 'parameter_ref': {'path': CONFIG, 'sha256': sha256(ROOT/CONFIG)},
                'source_refs': refs, 'code_refs': [{'path': 'src/member_b/'+n, 'sha256': sha256(ROOT/'src/member_b'/n)}
                    for n in ('forecast_candidates.py', 'run_stage3_candidates.py', 'forecast_events.py', 'forecast_adapter.py', 'threshold_modes.py', 'prepare_stage3_forecasts.py', 'run_stage3_four_cycles.py')],
                'environment': {n: importlib.metadata.version(n) for n in ('numpy', 'pandas', 'xarray', 'h5netcdf')}}
    return datasets[0], datasets[1], events[0], events[1], params, identity


def independent_check(old, new, old_events, new_events, report, masks, params):
    """从原标签按有效时刻逐帧复算面积交并、支持率和距离，检查分量可还原。"""
    common = sorted(set(old.valid_time.values) & set(new.valid_time.values))
    np.testing.assert_array_equal(masks.valid_time.values, common)
    latitude, longitude = np.meshgrid(old.latitude.values, old.longitude.values, indexing='ij')
    area = 6371.0088**2 * np.deg2rad(.5) * (np.cos(np.deg2rad(90-latitude-.25)) - np.cos(np.deg2rad(90-latitude+.25)))
    old_lookup = {e['event_version_id']: e for e in old_events}
    new_lookup = {e['event_version_id']: e for e in new_events}
    for pair in report['pairs']:
        inter_sum = union_sum = 0.
        active_both = active_either = 0
        distances = []
        for i, time in enumerate(common):
            a, b = old.sel(valid_time=time), new.sel(valid_time=time)
            valid = (a.analysis_valid.values == 1) & (b.analysis_valid.values == 1)
            np.testing.assert_array_equal(masks.common_analysis_valid.values[i], valid)
            left = (a.event_number.values == old_lookup[pair['old_event_version_id']]['event_number']) & valid
            right = (b.event_number.values == new_lookup[pair['new_event_version_id']]['event_number']) & valid
            intersection, union = float(area[left & right].sum()), float(area[left | right].sum())
            np.testing.assert_allclose([pair['traces'][i]['intersection_area_km2'],pair['traces'][i]['union_area_km2']], [intersection, union], rtol=1e-10)
            inter_sum += intersection
            union_sum += union
            active_either += bool(left.any() or right.any())
            if left.any() and right.any():
                active_both += 1
                y1, x1 = [float((v[left]*area[left]).sum()/area[left].sum()) for v in (latitude, longitude)]
                y2, x2 = [float((v[right]*area[right]).sum()/area[right].sum()) for v in (latitude, longitude)]
                y1,x1,y2,x2 = np.deg2rad([y1,x1,y2,x2])
                h = np.sin((y1-y2)/2)**2+np.cos(y1)*np.cos(y2)*np.sin((x1-x2)/2)**2
                distances.append(float(2*6371.0088*np.arcsin(np.sqrt(np.clip(h,0,1)))))
        components = pair['score_components']
        if union_sum:
            np.testing.assert_allclose(components['spacetime_iou'], inter_sum/union_sum, rtol=1e-10)
        else:
            require(components['spacetime_iou'] is None, '零并集应为null')
        if active_either:
            np.testing.assert_allclose(components['temporal_iou'], active_both/active_either)
        if distances:
            np.testing.assert_allclose(pair['mean_centroid_distance_km'], np.mean(distances), rtol=1e-9, atol=1e-8)
            np.testing.assert_allclose(components['centroid_similarity'], np.exp(-np.mean(distances)/params['centroid_distance_scale_km']))
        if pair['score'] is not None:
            np.testing.assert_allclose(pair['score'], sum(params['score_weights'][k]*components[k] for k in components))
        require(pair['forecast_family_id'] is None and pair['matching_status'] == 'not_performed', '候选不得赋予匹配身份')
    return {'status':'passed','method':'per-valid-time source-label intersection and independent spherical distance/area',
            'pairs_checked':len(report['pairs']),'common_samples':len(common),'final_matching_performed':False}


def sensitivity(old,new,oe,ne,params):
    variants = [('base', {}) , ('distance_scale_100km', {'centroid_distance_scale_km':100.}),
                ('distance_scale_300km', {'centroid_distance_scale_km':300.}),
                ('support_90pct', {'minimum_global_support_fraction':.9,'minimum_each_event_support_fraction':.9}),
                ('equal_weights', {'score_weights':{'spacetime_iou':1/3,'centroid_similarity':1/3,'temporal_iou':1/3}})]
    rows=[]
    for name,updates in variants:
        p=copy.deepcopy(params);p.update(updates)
        report,_=compare(old,new,oe,ne,p)
        rows.append({'variant':name,'parameter_overrides':updates,'pairs':[{k:r[k] for k in ('old_event_version_id','new_event_version_id','status','score','reasons')} for r in report['pairs']]})
    return {'purpose':'sensitivity illustration only; no parameter optimization or accuracy validation','variants':rows}


def verify_release(folder, loaded=None):
    folder=Path(folder)
    old,new,oe,ne,p,identity=loaded or load_inputs()
    manifest=read_json(folder/'manifest.json')
    require(manifest['status']=='complete' and manifest['scope']=='step5_candidate_scores_only' and manifest['identity']==identity, '发布身份不符')
    require(manifest['run_id']==content_id(identity) and set(manifest['files'])==FILES, '发布清单不符')
    for name,h in manifest['files'].items():
        require(sha256(folder/name)==h, '产物哈希不符')
    report=read_json(folder/'comparison.json')
    require(read_json(folder/'parameters.json')==p, '冻结参数不符')
    expected,support=compare(old,new,oe,ne,p)
    require(report==expected,'候选内容与源输入重算不一致')
    with xr.open_dataset(folder/'common_support.nc',engine='h5netcdf') as saved:
        xr.testing.assert_equal(saved.load(),support)
        checks=independent_check(old,new,oe,ne,report,saved,p)
    require(read_json(folder/'validation.json')==checks,'核验记录不符')
    require(read_json(folder/'sensitivity.json')==sensitivity(old,new,oe,ne,p),'敏感性记录不符')
    for ref in identity['source_refs']+identity['code_refs']+[identity['parameter_ref']]:
        checked_path(ref)
    return checks


def publish(output=OUTPUT):
    loaded=load_inputs()
    old,new,oe,ne,p,identity=loaded
    run_id=content_id(identity)
    output=Path(output).resolve();release=output/'releases'/run_id
    if release.exists():
        checks=verify_release(release,loaded)
    else:
        pending=output/f'.pending-{run_id}-{uuid.uuid4().hex}';pending.mkdir(parents=True)
        try:
            report,support=compare(old,new,oe,ne,p)
            checks=independent_check(old,new,oe,ne,report,support,p)
            write_json(pending/'comparison.json',report);write_json(pending/'parameters.json',p)
            write_json(pending/'validation.json',checks);write_json(pending/'sensitivity.json',sensitivity(old,new,oe,ne,p))
            support.to_netcdf(pending/'common_support.nc',engine='h5netcdf')
            write_json(pending/'manifest.json',{'status':'complete','scope':'step5_candidate_scores_only','run_id':run_id,
                       'identity':identity,'files':{name:sha256(pending/name) for name in sorted(FILES)}})
            verify_release(pending,loaded)
            release.parent.mkdir(parents=True,exist_ok=True)
            require(pending.resolve().is_relative_to(output) and release.resolve().is_relative_to(output),'发布路径越界')
            pending.rename(release)
        except Exception as exc:
            if pending.exists():write_json(pending/'failure.json',{'status':'failed','error':str(exc)})
            raise
    temporary=output/f'.latest-{uuid.uuid4().hex}.json'
    write_json(temporary,{'status':'complete','scope':'step5_candidate_scores_only','run_id':run_id,
               'manifest_path':f'releases/{run_id}/manifest.json','manifest_sha256':sha256(release/'manifest.json')})
    temporary.replace(output/'latest.json')
    return release,checks


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--verify-only',type=Path);args=parser.parse_args()
    if args.verify_only:print(json.dumps(verify_release(args.verify_only)))
    else:
        folder,checks=publish();r=read_json(folder/'comparison.json')
        print(json.dumps({'release':str(folder),'checks':checks,'window':r['window'],'pairs':[{k:v for k,v in x.items() if k!='traces'} for x in r['pairs']]},ensure_ascii=True))


if __name__=='__main__':main()
