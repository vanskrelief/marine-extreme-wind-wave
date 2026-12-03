"""Scalar independent support/gate audit against original forecast and reference files."""
from datetime import datetime, timezone, timedelta
import math
from pathlib import Path

import numpy as np
import xarray as xr

from scripts.check_p4_03d_marine_candidates import original_ice
from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path

ROOT = Path(__file__).resolve().parents[1]
REASONS = ('forecast_physical_invalid','reference_physical_invalid','threshold_unavailable',
           'reference_version_mismatch','joint_physical_threshold_support')


def verified(ref, root=ROOT):
    path=safe_path(root,ref['path'])
    assert digest(path)==ref['sha256'], 'Source checksum differs: '+ref['path']
    return path


def check(manifest_path):
    path=Path(manifest_path)
    m=read_json(path)
    identity=m['identity']
    assert m['status']=='complete' and m['run_id']==canonical_id(identity)
    assert identity['scope']=='prerequisite_diagnostics_not_event_scores'
    actual={p.relative_to(path.parent).as_posix() for p in path.parent.rglob('*') if p.is_file()}
    assert actual==set(m['files'])|{'manifest.json'}
    for name,checksum in m['files'].items():
        verified({'path':name,'sha256':checksum},path.parent)
    drift=[]
    for source in identity['implementation']:
        verified({'path':'implementation/'+source['path'],'sha256':source['sha256']},path.parent)
        if digest(ROOT/source['path'])!=source['sha256']:
            drift.append(source['path'])
    coverage=read_json(verified(identity['coverage']))
    protocol=read_json(verified(identity['protocol']))
    assert protocol['validity']['comparison']=='>='
    for source in identity['forecast_sources']:
        verified(source)
    rule=read_json(verified(identity['forecast_rule']))
    assert rule['forecast_rule_version']=='forecast-compound-p95-v1.0.0'
    refs={kind:{} for kind in ('wind','wave')}
    raw_versions={kind:{} for kind in refs}
    for kind,files in identity['reference_files'].items():
        for source in files:
            with xr.open_dataset(verified(source),engine='h5netcdf') as opened:
                ds=opened.sel(latitude=np.arange(34,19.5,-.5),longitude=np.arange(118,132.5,.5)).load()
            tname='valid_time' if 'valid_time' in ds.coords else 'time'
            exp=np.broadcast_to(ds.expver.values,(ds.sizes[tname],))
            for i,t in enumerate(ds[tname].values):
                stamp=np.datetime_as_string(t,unit='s')+'Z'
                assert stamp not in refs[kind]
                value=exp[i].decode('ascii') if isinstance(exp[i],bytes) else str(exp[i])
                version={'0001':'ERA5','0005':'ERA5T'}[value.strip().zfill(4)]
                assert version==source['reference_versions_by_time'][stamp]
                refs[kind][stamp]={name:ds[name].isel({tname:i}).values for name in
                                  (('u10','v10') if kind=='wind' else ('swh',))}
                raw_versions[kind][stamp]=version
    data=read_json(path.parent/'support_by_time.json')
    assert data['reason_precedence']==list(REASONS)
    index={(r['cycle_id'],r['valid_time_utc']):r for r in data['rows']}
    assert len(index)==len(data['rows'])==125
    gates=read_json(path.parent/'gates.json')
    assert gates['status']=='prerequisite_audit_only' and gates['event_scores_generated'] is False
    assert gates['independent_process_count']==0
    gate_index={r['cycle_id']:r for r in gates['cycles']}
    assert len(gate_index)==len(gates['cycles'])==5
    checks_seaice = 'seaice' in identity
    ice_frames = original_ice(identity, np.arange(34,19.5,-.5), np.arange(118,132.5,.5)) if identity.get('seaice') else {}
    checked_samples=0
    summaries=[]
    for candidate in coverage['cycles']:
        if candidate['sample_role']=='vis_display_regression':
            continue
        cycle=candidate['cycle_id']
        with xr.open_dataset(verified(candidate['published_files']['event_masks.nc']),engine='h5netcdf') as opened:
            ds=opened.load()
        init=datetime.strptime(cycle,'%Y%m%d%H').replace(tzinfo=timezone.utc)
        totals={name:0 for name in REASONS}
        wind_times=wave_times=joint_times=0
        missing_times = {'wind': [], 'wave': [], 'seaice': []}
        same_version_frames = 0
        for i,time in enumerate(ds.valid_time.values):
            stamp=np.datetime_as_string(time,unit='s')+'Z'
            assert stamp==(init+timedelta(hours=3*i)).strftime('%Y-%m-%dT%H:%M:%SZ')
            row=index[(cycle,stamp)]
            assert row['lead_hours']==3*i and row['grid_cells']==841
            versions={kind:raw_versions[kind].get(stamp,'unavailable') for kind in refs}
            assert row['wind_reference_version']==versions['wind'] and row['wave_reference_version']==versions['wave']
            wind_times+=stamp in refs['wind']
            wave_times+=stamp in refs['wave']
            if checks_seaice:
                ice_version = ice_frames[stamp][0] if stamp in ice_frames else 'unavailable'
                assert row['seaice_reference_version'] == ice_version
                all_versions = {**versions, 'seaice': ice_version}
                missing = [kind for kind in missing_times if all_versions[kind] == 'unavailable']
                for kind in missing:
                    missing_times[kind].append(stamp)
                if missing:
                    expected_status = 'missing'
                elif versions['wind'] == versions['wave'] == ice_version:
                    expected_status = 'matched'
                    same_version_frames += 1
                else:
                    expected_status = 'version_mismatch'
                assert row['missing_reference_fields'] == missing
                assert row['three_field_reference_status'] == expected_status
            counts={name:0 for name in REASONS}
            areas={name:[] for name in REASONS}
            event_cells=supported_event_cells=0
            for y,lat in enumerate(ds.latitude.values):
                area=6371.0088**2*math.radians(.5)*(math.sin(math.radians(float(lat)+.25))-math.sin(math.radians(float(lat)-.25)))
                for x,lon in enumerate(ds.longitude.values):
                    fw=ds.wind_valid.values[i,y,x]==1 and math.isfinite(float(ds.u10.values[i,y,x])) and math.isfinite(float(ds.v10.values[i,y,x]))
                    fh=float(ds.hs.values[i,y,x])
                    fh=ds.wave_valid.values[i,y,x]==1 and math.isfinite(fh) and fh>=0
                    rw=refs['wind'].get(stamp)
                    rh=refs['wave'].get(stamp)
                    rv=(rw is not None and rh is not None and
                        math.isfinite(float(rw['u10'][y,x])) and math.isfinite(float(rw['v10'][y,x])) and
                        math.isfinite(float(rh['swh'][y,x])) and float(rh['swh'][y,x])>=0)
                    wt,ht=float(ds.wind_threshold_ms.values[i,y,x]),float(ds.hs_threshold_m.values[i,y,x])
                    if not (fw and fh): reason=REASONS[0]
                    elif not rv: reason=REASONS[1]
                    elif not (math.isfinite(wt) and wt>0 and math.isfinite(ht) and ht>0): reason=REASONS[2]
                    elif versions['wind'] not in ('ERA5','ERA5T') or versions['wind']!=versions['wave']: reason=REASONS[3]
                    else: reason=REASONS[4]
                    counts[reason]+=1
                    areas[reason].append(area)
                    event_cells+=ds.event_number.values[i,y,x]>0
                    supported_event_cells+=(ds.event_number.values[i,y,x]>0 and reason==REASONS[4])
            assert row['counts']==counts
            for name in REASONS:
                assert math.isclose(row['area_km2'][name],math.fsum(areas[name]),rel_tol=1e-12,abs_tol=1e-7)
                totals[name]+=counts[name]
            assert sum(counts.values())==841
            assert math.isclose(row['full_grid_area_km2'],math.fsum(row['area_km2'].values()),rel_tol=1e-12)
            assert row['forecast_event_cells']==int(event_cells)
            assert row['forecast_event_cells_with_joint_physical_support']==int(supported_event_cells)
            assert row['event_scoring_support_admitted'] is False
            joint_times+=counts[REASONS[4]]>0
            checked_samples+=841
        gate=gate_index[cycle]
        complete=wind_times==25 and wave_times==25
        assert gate['complete_wind_and_wave_reference']==complete
        assert gate['sample_role']==candidate['sample_role']
        assert gate['forecast_event_ids']==candidate['event_version_ids']
        assert gate['forecast_event_count']==len(candidate['event_version_ids'])
        assert gate['human_task_ids_matching_exact_forecast_identity']==[]
        if checks_seaice:
            time_coverage = {'expected_frames': 25, 'wind_frames': wind_times, 'wave_frames': wave_times,
                'seaice_frames': 25-len(missing_times['seaice']), 'same_version_frames': same_version_frames,
                'missing_utc_by_field': missing_times, 'complete_same_version_reference': same_version_frames == 25}
            assert gate['reference_time_coverage'] == time_coverage
        base=['ocean_policy','reference_rules','coverage_policy','matching_protocol','reference_events']
        if not complete: base.insert(0,'complete_reference')
        requirements={'development_matching':base,'window_event_scores':base+['window_admission'],
            'full_event_metrics':base+['window_admission','full_event_admission'],
            'independent_event_scores':base+['window_admission','independent_process_admission']}
        assert set(gate['gates'])==set(requirements)
        for metric,record in gate['gates'].items():
            assert record['eligible'] is False
            assert record['missing_prerequisites']==requirements[metric]
        assert all(gate[k] is None for k in ('reference_event_count','hits','misses','false_alarms','both_no_event','pod','far','csi'))
        summary = {'cycle_id':cycle,'wind_reference_times':wind_times,'wave_reference_times':wave_times,
                   'times_with_any_joint_physical_support':joint_times,'support_counts':totals}
        if checks_seaice:
            summary.update(seaice_reference_times=time_coverage['seaice_frames'], same_version_frames=same_version_frames)
        summaries.append(summary)
    human_manifest=verified(identity['human_admission'])
    hm=read_json(human_manifest)
    admission=read_json(verified({'path':'metric_admission.json','sha256':hm['files']['metric_admission.json']},human_manifest.parent))
    assert len(admission['rows'])==gates['human_scope']['reviewed_event_count']==15
    for record in admission['rows']:
        assert all(record['source_event_id'] not in r['event_version_ids'] for r in coverage['cycles'])
    verified(identity['ocean_inventory_manifest'])
    for source in identity['ocean_static_files']:
        verified(source)
    assert gates['ocean_inventory']['ocean_policy_adopted'] is False
    assert gates['ocean_inventory']['new_downloads_submitted'] is False
    auxiliary_cells_checked=0
    for item in gates['ocean_inventory']['records']:
        with xr.open_dataset(verified(item['source']),engine='h5netcdf') as opened:
            processed=opened.sel(latitude=np.arange(34,19.5,-.5),longitude=np.arange(118,132.5,.5)).load()
        with xr.open_dataset(verified(item['original_raw_source']),engine='h5netcdf') as opened:
            raw=opened.sel(latitude=np.arange(34,19.5,-.5),longitude=np.arange(118,132.5,.5)).load()
        for name,statistics in item['variables'].items():
            values=processed[name].values
            original=raw[name].values
            assert np.array_equal(values,original,equal_nan=True)
            finite=values[np.isfinite(values)]
            assert len(finite)==statistics['finite_cells']
            assert float(min(finite))==statistics['minimum'] and float(max(finite))==statistics['maximum']
            assert statistics['units']==processed[name].attrs.get('units')
            auxiliary_cells_checked+=values.size
    return {'status':'passed','checked_at_utc':datetime.now(timezone.utc).isoformat(),
            'run_id':m['run_id'],'manifest_sha256':digest(path),
            'oracle':'scalar_original_forecast_reference_support_partition_and_gate_checks',
            'grid_times_checked':checked_samples,'time_rows_checked':len(index),'cycles':summaries,
            'auxiliary_raw_processed_cells_checked':auxiliary_cells_checked,
            'live_implementation_drift':drift,'event_scores_generated':False,'independent_process_count':0}


if __name__=='__main__':
    import argparse,json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest',type=Path)
    print(json.dumps(check(parser.parse_args().manifest),ensure_ascii=False,indent=2))
