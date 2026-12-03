"""Independent object graph verification and scalar overlap/DP assignment oracle."""
from datetime import datetime,timezone
from functools import lru_cache
import math
from pathlib import Path

import numpy as np
import xarray as xr

from scripts.check_p4_03d_marine_candidates import original_ice
from src.member_b.stage3_handoff_reader import canonical_id,digest,read_json,safe_path
from src.member_b.verify_forecast_events import verify_result

ROOT=Path(__file__).resolve().parents[1]


def checked(ref):
    path=safe_path(ROOT,ref['path'])
    assert digest(path)==ref['sha256'],ref['path']
    return path


def equal(a,b):
    if b is None:assert a is None
    else:assert a is not None and math.isfinite(a) and math.isclose(a,b,rel_tol=1e-10,abs_tol=1e-10),(a,b)


def optimal(fs,rs,scores,threshold,forbidden=None):
    """Subset DP independent from SciPy assignment; bounded small-domain oracle."""
    fs,rs=sorted(fs),sorted(rs)
    assert len(rs)<=16 and len(fs)<=16,'Development oracle supports at most 16 objects per side'
    @lru_cache(None)
    def visit(i,used):
        if i==len(fs):return (0,0.)
        best=visit(i+1,used)
        for j,b in enumerate(rs):
            pair=fs[i],b
            value=scores.get(pair)
            if used&(1<<j) or pair==forbidden or value is None or value<threshold:continue
            count,total=visit(i+1,used|(1<<j))
            best=max(best,(count+1,total+value))
        return best
    return visit(0,0)


def check(path):
    path=Path(path)
    m=read_json(path)
    assert m['status']=='complete' and canonical_id(m['identity'])==m['run_id']
    identity=m['identity']
    assert identity['scope']=='common_support_development_candidates_no_event_scores'
    actual={p.relative_to(path.parent).as_posix() for p in path.parent.rglob('*') if p.is_file()}
    assert actual==set(m['files'])|{'manifest.json'}
    for name,checksum in m['files'].items():assert digest(safe_path(path.parent,name))==checksum,name
    drift=[]
    for item in identity['implementation']:
        assert digest(safe_path(path.parent,'implementation/'+item['path']))==item['sha256']
        if digest(ROOT/item['path'])!=item['sha256']:drift.append(item['path'])
    policy=read_json(path.parent/'policy.json')
    contract=read_json(path.parent/'event_rule.json')
    assert digest(path.parent/'policy.json')==identity['policy']['sha256']
    assert digest(path.parent/'event_rule.json')==identity['event_rule']['sha256']
    assert policy['status']=='development_algorithm_frozen_not_scoring_admission'
    assert policy['event_scores_generated'] is False and policy['ocean_eligibility_adopted'] is False
    assert policy['human_metric_admission_inherited'] is False and policy['independent_process_count']==0
    parent=checked(identity['continuous_release'])
    pm=read_json(parent)
    assert pm['identity']['mode']=='complete_cycle_reanalysis_verification'
    receipt=read_json(checked(identity['continuous_validation']))
    assert receipt['status']=='passed' and receipt['manifest_sha256']==identity['continuous_release']['sha256']
    summary=read_json(path.parent/'summary.json')
    assert summary['event_scores_generated'] is False and summary['independent_process_count']==0
    cycles=sorted(identity['published_forecast_files'])
    assert [r['cycle_id'] for r in summary['cycles']]==cycles
    marine = identity.get('marine')
    if marine:
        marine_path = checked(marine['manifest'])
        marine_manifest = read_json(marine_path)
        marine_receipt = read_json(checked(marine['validation']))
        assert marine_receipt['status'] == 'passed'
        assert marine_receipt['manifest_sha256'] == marine['manifest']['sha256']
        assert marine_manifest['identity']['continuous_release'] == identity['continuous_release']
        for name in ('static_candidates.nc', 'coverage.json'):
            assert digest(marine_path.parent/name) == marine_manifest['files'][name]
        with xr.open_dataset(marine_path.parent/'static_candidates.nc',engine='h5netcdf') as opened:
            codes = opened[marine['profile']].load()
        ice_frames = original_ice(marine_manifest['identity'], codes.latitude.values, codes.longitude.values)
        coverage = {(row['cycle_id'],row['valid_time_utc']): row
                    for row in read_json(marine_path.parent/'coverage.json')['rows']
                    if row['profile_id'] == marine['profile']}
    findings=[]
    for cycle in cycles:
        source=parent.parent/(cycle+'.nc')
        assert digest(source)==pm['files'][cycle+'.nc']
        with xr.open_dataset(source,engine='h5netcdf') as opened:pairs=opened.load()
        common=(pairs.forecast_wind_eligible.values==1)&(pairs.forecast_wave_eligible.values==1)
        common&=(pairs.reference_wind_eligible.values==1)&(pairs.reference_wave_eligible.values==1)
        common&=np.isfinite(pairs.wind_threshold_ms.values)&(pairs.wind_threshold_ms.values>0)
        common&=np.isfinite(pairs.hs_threshold_m.values)&(pairs.hs_threshold_m.values>0)
        common&=(pairs.wind_reference_version.values==pairs.wave_reference_version.values)[:,None,None]
        np.testing.assert_array_equal(common,pairs.compound_pair_support.values==1)
        if marine:
            for axis in ('latitude','longitude'):
                np.testing.assert_array_equal(codes[axis],pairs[axis])
            for t, value in enumerate(pairs.valid_time.values):
                stamp = np.datetime_as_string(value,unit='s')+'Z'
                version, ice = ice_frames[stamp]
                assert version == pairs.wind_reference_version.values[t] == pairs.wave_reference_version.values[t]
                common[t] &= (codes.values == 5) & np.isfinite(ice) & (ice == 0)
                expected = coverage[(cycle,stamp)]
                assert expected['seaice_status'] == 'matched'
                assert int(common[t].sum()) == expected['joint_ice_free_candidate_cells']
        objects={}
        for side in ('forecast','reference'):
            folder=path.parent/cycle/side
            with xr.open_dataset(folder/'input.nc',engine='h5netcdf') as opened:data=opened.load()
            with xr.open_dataset(folder/'event_masks.nc',engine='h5netcdf') as opened:masks=opened.load()
            result=read_json(folder/'objects.json')
            context=read_json(folder/'input_context.json')
            assert context['scope']=='unscored_common_support_development'
            assert context['parent_continuous_release']==identity['continuous_release']
            assert checked(context['source_pairs'])==source
            assert context['input_record']['cube_sha256']==digest(folder/'input.nc')
            assert context['input_record']['cube_path']==f"outputs/p4_03d_development/releases/{m['run_id']}/{cycle}/{side}/input.nc"
            assert context['input_record']['cycle_id']==cycle
            assert read_json(folder/'objects.geojson')==result['geojson']
            for coord in ('valid_time','latitude','longitude','init_time','lead_hours'):
                np.testing.assert_array_equal(data[coord].values,pairs[coord].values)
            for name in ('u10','v10','hs'):
                np.testing.assert_equal(data[name].values,pairs[side+'_'+name].values)
            np.testing.assert_equal(data.u10_speed.values,pairs[side+'_wind_speed'].values)
            for name in ('wind_threshold_ms','hs_threshold_m'):np.testing.assert_equal(data[name].values,pairs[name].values)
            for name in ('wind_valid','wave_valid','joint_valid','wind_analysis_valid','wave_analysis_valid','analysis_valid'):
                np.testing.assert_array_equal(data[name],common)
            verification=verify_result(data,masks,result,contract)
            assert verification['event_count']==len(result['events'])
            for e in result['events']:
                assert e['source_id']=='development_'+side+'_common_support'
                assert e['source_reference']=='input_context.json'
                assert e['footprint_ref']['path']=='objects.geojson' and e['mask_ref']['path']=='event_masks.nc'
                for peak in ('wind_peak','wave_peak'):
                    evidence=e[peak]['evidence_refs'][0]
                    assert evidence['path']==f"outputs/p4_03d_development/releases/{m['run_id']}/{cycle}/{side}/input.nc"
                    assert evidence['sha256']==digest(folder/'input.nc')
            objects[side]=(result,masks)
        forecast,fmask=objects['forecast']
        reference,rmask=objects['reference']
        report=read_json(path.parent/cycle/'matching.json')
        if marine:
            assert report['marine_profile'] == marine['profile']
            assert report['support_scope'] == 'common_marine_candidate_support'
        fs=[e['event_version_id'] for e in forecast['events']]
        rs=[e['event_version_id'] for e in reference['events']]
        assert report['forecast_object_count']==len(fs) and report['reference_object_count']==len(rs)
        lat=pairs.latitude.values
        areas=np.array([6371.0088**2*math.radians(.5)*(math.sin(math.radians(float(y)+.25))-math.sin(math.radians(float(y)-.25))) for y in lat])
        scores={}
        candidates={(r['forecast_event_id'],r['reference_event_id']):r for r in report['pair_candidates']}
        assert len(candidates)==len(report['pair_candidates'])==len(fs)*len(rs)
        for fe in forecast['events']:
            for re in reference['events']:
                f=(fmask.event_number.values==fe['event_number'])&common
                r=(rmask.event_number.values==re['event_number'])&common
                ia=math.fsum(float(areas[y]) for t,y,x in np.argwhere(f&r))
                ua=math.fsum(float(areas[y]) for t,y,x in np.argwhere(f|r))
                row=candidates[(fe['event_version_id'],re['event_version_id'])]
                assert row['intersection_grid_times']==int((f&r).sum()) and row['union_grid_times']==int((f|r).sum())
                assert row['common_event_time_count']==int((f.any(axis=(1,2))&r.any(axis=(1,2))).sum())
                equal(row['intersection_area_km2_samples'],ia)
                equal(row['union_area_km2_samples'],ua)
                equal(row['forecast_area_km2_samples'],math.fsum(float(areas[y]) for t,y,x in np.argwhere(f)))
                equal(row['reference_area_km2_samples'],math.fsum(float(areas[y]) for t,y,x in np.argwhere(r)))
                value=ia/ua if ua else None
                equal(row['spacetime_iou'],value)
                scores[(fe['event_version_id'],re['event_version_id'])]=value
        with xr.open_dataset(checked(identity['published_forecast_files'][cycle]),engine='h5netcdf') as opened:
            original=opened.load()
        original_ids=__import__('json').loads(original.attrs['event_number_mapping'])
        mappings=report['original_forecast_identity_mapping']
        assert len(mappings)==len(fs)
        for event,item in zip(forecast['events'],mappings,strict=True):
            labels=np.unique(original.event_number.values[fmask.event_number.values==event['event_number']])
            expected=[original_ids[str(int(n))] for n in sorted(labels) if n>0]
            assert item['development_forecast_event_id']==event['event_version_id']
            assert item['published_forecast_event_ids']==expected and item['published_identity_adopted'] is False
        for result,threshold in zip(report['threshold_sensitivity'],policy['candidate_thresholds'],strict=True):
            assert result['threshold']==threshold
            selected=[tuple(p) for p in result['selected_pairs']]
            assert len({a for a,b in selected})==len(selected)==len({b for a,b in selected})
            assert all(scores[p]>=threshold for p in selected)
            expected=optimal(fs,rs,scores,threshold)
            assert len(selected)==expected[0]==result['objective']['eligible_pair_count']
            equal(result['objective']['total_spacetime_iou'],expected[1])
            equal(sum(scores[p] for p in selected),expected[1])
            eligible={p for p,v in scores.items() if v is not None and v>=threshold}
            assert {(e['forecast_event_id'],e['reference_event_id']) for e in result['eligible_edges']}==eligible
            for edge in result['eligible_edges']:
                a,b=edge['forecast_event_id'],edge['reference_event_id']
                assert edge['selected_development_pair']==((a,b) in selected)
                reasons=[]
                if sum(x==a for x,y in eligible)>1:reasons.append('one_forecast_to_multiple_reference_candidates')
                if sum(y==b for x,y in eligible)>1:reasons.append('multiple_forecast_to_one_reference_candidate')
                if (a,b) in selected:
                    alternative=optimal(fs,rs,scores,threshold,forbidden=(a,b))
                    assert edge['alternative_objective'][0]==alternative[0]
                    equal(edge['alternative_objective'][1],alternative[1])
                    gap=max(0.,expected[1]-alternative[1]) if expected[0]==alternative[0] else None
                    equal(edge['same_cardinality_exclusion_iou_gap'],gap)
                    if gap is not None and gap<=policy['ambiguity_total_iou_margin']:
                        reasons.append('alternative_assignment_within_margin')
                assert edge['review_reasons']==reasons
            assert result['event_scores_generated'] is False
            assert all(result[k] is None for k in ('hits','misses','false_alarms','pod','far','csi'))
        assert report['event_scores_generated'] is False and report['independent_process_count']==0
        assert report['ocean_eligibility_adopted'] is False and report['metric_admission_inherited'] is False
        selections=[r for r in summary['plot_selection'] if r['cycle_id']==cycle]
        assert len(selections)==1
        intersection=(fmask.event_number.values>0)&(rmask.event_number.values>0)&common
        positions=np.flatnonzero(intersection.any(axis=(1,2)))
        frame=int(positions[0]) if len(positions) else 0
        assert selections[0]['map_valid_time_utc']==np.datetime_as_string(pairs.valid_time.values[frame],unit='s')+'Z'
        findings.append({'cycle_id':cycle,'forecast_object_count':len(fs),'reference_object_count':len(rs),
                         'candidate_pairs_checked':len(candidates),'assignments_checked':len(report['threshold_sensitivity'])})
    return {'status':'passed','checked_at_utc':datetime.now(timezone.utc).isoformat(),'run_id':m['run_id'],
        'manifest_sha256':digest(path),'object_oracle':'independent_scipy_labels_and_sparse_graph_verifier',
        'matching_oracle':'scalar_fsum_spacetime_overlap_and_subset_dynamic_programming',
        'cycles':findings,'live_implementation_drift':drift,'event_scores_generated':False,'independent_process_count':0}


if __name__=='__main__':
    import argparse,json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest',type=Path)
    print(json.dumps(check(parser.parse_args().manifest),ensure_ascii=False,indent=2))
