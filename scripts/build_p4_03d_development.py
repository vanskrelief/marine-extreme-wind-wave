"""Create common-support development objects and matching evidence, never scores."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
import importlib.metadata

import numpy as np
import xarray as xr

from src.member_b.forecast_events import identify
from src.member_b.verification_event_matching import VERSION,overlaps,match
from src.member_b.stage3_handoff_reader import canonical_id,digest,read_json,safe_path
from src.member_b.verification_ocean_support import strict_ice_free_diagnostic
from src.member_d.spatial_boundary_evidence_v1 import json_bytes

ROOT=Path(__file__).resolve().parents[1]
OUTPUT=ROOT/'outputs/p4_03d_development'
POLICY='config/p4_03d_development_matching_v1.json'
RULE='config/member_b_stage3_contract_v1.json'
CODE=('scripts/build_p4_03d_development.py','scripts/check_p4_03d_development.py',
      'src/member_b/verification_event_matching.py','src/member_b/forecast_events.py',
      'src/member_b/identify_events.py','src/member_b/event_geojson.py',
      'src/member_b/forecast_adapter.py','src/member_b/verify_forecast_events.py',
      'src/member_b/verification_ocean_support.py','scripts/audit_p4_03d_marine_candidates.py',
      'scripts/check_p4_03d_marine_candidates.py','scripts/download_p4_03_seaice.py')
LOADED={name:digest(ROOT/name) for name in CODE}


def guard():
    if any(digest(ROOT/name)!=checksum for name,checksum in LOADED.items()):
        raise ValueError('Development implementation changed; restart the process')


def ref(path):
    path=Path(path)
    return {'path':path.relative_to(ROOT).as_posix(),'sha256':digest(path)}


def checked(source):
    path=safe_path(ROOT,source['path'])
    if digest(path)!=source['sha256']:raise ValueError('Input checksum differs: '+source['path'])
    return path


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(json_bytes(value))


def source():
    pointer=read_json(ROOT/'outputs/p4_03c_audit/latest.json')
    if pointer['status']!='verified':raise ValueError('Formal validated continuous release required')
    path=checked({'path':pointer['manifest_path'],'sha256':pointer['manifest_sha256']})
    if not path.is_relative_to((ROOT/'outputs/p4_03c_audit/releases').resolve()):
        raise ValueError('Development pilots cannot seed reference event diagnostics')
    m=read_json(path)
    if m['status']!='complete' or canonical_id(m['identity'])!=m['run_id'] or m['identity']['mode']!='complete_cycle_reanalysis_verification':
        raise ValueError('Invalid complete-cycle source')
    for name,checksum in m['files'].items():
        if digest(safe_path(path.parent,name))!=checksum:raise ValueError('Formal payload changed')
    receipt=read_json(checked(pointer['validation']))
    if receipt['status']!='passed' or receipt['manifest_sha256']!=pointer['manifest_sha256']:
        raise ValueError('Formal independent validation differs')
    return path,m,pointer


def marine_inputs(profile, continuous_path):
    from scripts.audit_p4_03d_marine_candidates import ice_inputs

    pointer = read_json(ROOT/'outputs/p4_03d_marine_candidates/seaice_latest.json')
    path = checked(pointer['manifest'])
    manifest = read_json(path)
    validation = read_json(checked(pointer['validation']))
    if (pointer['status'] != 'seaice_candidate_profiles_only' or validation['status'] != 'passed'
            or validation['manifest_sha256'] != pointer['manifest']['sha256']
            or manifest['identity']['continuous_release'] != ref(continuous_path)):
        raise ValueError('Marine candidate audit must bind the selected continuous release')
    policy = read_json(checked({'path': (path.parent/'policy.json').relative_to(ROOT).as_posix(),
                               'sha256': manifest['files']['policy.json']}))
    if profile not in {item['id'] for item in policy['profiles']}:
        raise ValueError('Unknown marine candidate profile: '+profile)
    cube = checked({'path': (path.parent/'static_candidates.nc').relative_to(ROOT).as_posix(),
                    'sha256': manifest['files']['static_candidates.nc']})
    with xr.open_dataset(cube, engine='h5netcdf') as opened:
        codes = opened[profile].load()
    ice_source, frames = ice_inputs(codes.latitude.values, codes.longitude.values)
    if ice_source != manifest['identity']['seaice']:
        raise ValueError('Verified sea-ice inputs changed; refresh the marine audit')
    return {'profile': profile, 'manifest': pointer['manifest'], 'validation': pointer['validation']}, codes, frames


def diagnostic_input(pairs,side,cycle,marine_mask=None):
    dims=('valid_time','latitude','longitude')
    out=xr.Dataset(coords={name:pairs.coords[name] for name in (*dims,'init_time','lead_hours')})
    for name in ('u10','v10','hs'):
        out[name]=pairs[side+'_'+name]
    out['u10_speed']=pairs[side+'_wind_speed']
    out['wind_threshold_ms']=pairs.wind_threshold_ms
    out['hs_threshold_m']=pairs.hs_threshold_m
    common=pairs.compound_pair_support.astype('uint8')
    if marine_mask is not None:
        common=common.copy(data=(common.values & marine_mask).astype('uint8'))
    for name in ('wind_valid','wave_valid','joint_valid','wind_analysis_valid','wave_analysis_valid','analysis_valid'):
        out[name]=common
    out['source_side_wind_eligible']=pairs[side+'_wind_eligible']
    out['source_side_wave_eligible']=pairs[side+'_wave_eligible']
    status = 'development_marine_candidate_support' if marine_mask is not None else 'development_common_physical_support'
    out['analysis_status']=('valid_time',[status]*out.sizes['valid_time'])
    out.attrs.update(cycle_id=cycle,side=side,
        validity_scope='common_marine_candidate_support_development_only' if marine_mask is not None
        else 'common_physical_threshold_support_development_only_not_ocean_admission')
    return out


def plot_evidence(stage,cycles,marine_profile=None):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    from matplotlib.colors import ListedColormap,BoundaryNorm
    from matplotlib.patches import Patch
    figure,axes=plt.subplots(len(cycles),2,figsize=(13,4*len(cycles)),squeeze=False,constrained_layout=True)
    records=[]
    colors=['#bbbbbb','#ffffff','#2878b5','#ed8b23','#862c8a']
    for row,cycle in enumerate(cycles):
        with xr.open_dataset(stage/cycle/'forecast/event_masks.nc',engine='h5netcdf') as opened:f=opened.load()
        with xr.open_dataset(stage/cycle/'reference/event_masks.nc',engine='h5netcdf') as opened:r=opened.load()
        common=f.analysis_valid.values==1
        fm=(f.event_number.values>0)&common
        rm=(r.event_number.values>0)&common
        overlaps_at=np.flatnonzero((fm&rm).any(axis=(1,2)))
        index=int(overlaps_at[0]) if len(overlaps_at) else 0
        classified=np.where(common[index],1,0)
        classified[fm[index]&~rm[index]]=2
        classified[rm[index]&~fm[index]]=3
        classified[fm[index]&rm[index]]=4
        axes[row,0].pcolormesh(f.longitude,f.latitude,classified,cmap=ListedColormap(colors),
            norm=BoundaryNorm(np.arange(-.5,5.5),5),shading='nearest')
        stamp=np.datetime_as_string(f.valid_time.values[index],unit='s')+'Z'
        selection_label='first joint-object intersection' if len(overlaps_at) else 'first requested frame; no intersection'
        axes[row,0].set(title=cycle+' | '+selection_label+'\n'+stamp,xlabel='Longitude E',ylabel='Latitude N')
        lat=f.latitude.values
        areas=6371.0088**2*np.deg2rad(.5)*(np.sin(np.deg2rad(lat+.25))-np.sin(np.deg2rad(lat-.25)))
        weights=np.broadcast_to(areas[:,None],common.shape[1:])
        for mask,label,color in ((fm,'Forecast objects',colors[2]),(rm,'Reference objects',colors[3]),(fm&rm,'Intersection',colors[4])):
            values=(mask*weights).sum(axis=(1,2)).astype(float)
            values[~common.any(axis=(1,2))]=np.nan
            axes[row,1].plot(f.valid_time.values,values,'.-',label=label,color=color)
        axes[row,1].set(title=cycle+' | union of development objects',xlabel='Valid time UTC',ylabel='Instant area (km2)')
        axes[row,1].xaxis.set_major_formatter(mdates.DateFormatter('%m-%d\n%H:%M'))
        axes[row,1].legend()
        axes[row,1].grid(alpha=.2)
        records.append({'cycle_id':cycle,'map_valid_time_utc':stamp,'selection':'first_time_with_object_intersection_else_first_requested_time'})
    figure.legend(handles=[Patch(color=c,label=n) for c,n in zip(colors,['Unsupported','Supported, neither object','Forecast only','Reference only','Intersection'])],
                  loc='outside lower center',ncol=5)
    support_label = f' | marine candidate {marine_profile}' if marine_profile else ''
    figure.suptitle('DEVELOPMENT ONLY | common physical + threshold support'+support_label+'\nEvent scoring and independent evaluation pending')
    figure.savefig(stage/'development_matching.png',dpi=140)
    plt.close(figure)
    return records


def publish(marine_profile=None):
    guard()
    parent,manifest,pointer=source()
    policy=read_json(ROOT/POLICY)
    contract=read_json(ROOT/RULE)
    if policy['status']!='development_algorithm_frozen_not_scoring_admission' or policy['event_scores_generated'] is not False:
        raise ValueError('Only unscored development diagnostics supported')
    coverage=read_json(checked(manifest['identity']['forecast_coverage']))
    metadata={r['cycle_id']:r for r in coverage['cycles']}
    cycles=sorted(manifest['identity']['forecast_files'])
    identity={'schema_version':'p4-development-event-evidence-v1','algorithm':VERSION,
        'scope':'common_support_development_candidates_no_event_scores',
        'continuous_release':ref(parent),'continuous_validation':pointer['validation'],
        'policy':ref(ROOT/POLICY),'event_rule':ref(ROOT/RULE),
        'published_forecast_files':{cycle:metadata[cycle]['published_files']['event_masks.nc'] for cycle in cycles},
        'implementation':[ref(ROOT/name) for name in CODE],
        'runtime':{name:importlib.metadata.version(name) for name in ('numpy','scipy','xarray','shapely','h5netcdf','matplotlib','pandas')}}
    if marine_profile is not None:
        from scripts.audit_p4_03d_marine_candidates import ice_for_cycle

        identity['marine'], codes, frames = marine_inputs(marine_profile, parent)
    run=canonical_id(identity)
    destination=OUTPUT/'releases'/run
    destination.parent.mkdir(parents=True,exist_ok=True)
    if not destination.exists():
        with TemporaryDirectory(prefix='.building-',dir=destination.parent) as temporary:
            stage=Path(temporary)/'release'
            stage.mkdir()
            for item in identity['implementation']:
                target=safe_path(stage,'implementation/'+item['path'])
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(checked(item).read_bytes())
            (stage/'policy.json').write_bytes(checked(identity['policy']).read_bytes())
            (stage/'event_rule.json').write_bytes(checked(identity['event_rule']).read_bytes())
            summaries=[]
            for cycle in cycles:
                with xr.open_dataset(parent.parent/(cycle+'.nc'),engine='h5netcdf') as opened:pairs=opened.load()
                with xr.open_dataset(checked(identity['published_forecast_files'][cycle]),engine='h5netcdf') as opened:original=opened.load()
                marine_mask = None
                if marine_profile is not None:
                    for axis in ('latitude','longitude'):
                        np.testing.assert_array_equal(codes[axis], pairs[axis])
                    ice, frame_status = ice_for_cycle(pairs, frames)
                    if any(status != 'matched' for _, status, _ in frame_status):
                        raise ValueError('Incomplete same-version sea ice for '+cycle)
                    marine_mask = strict_ice_free_diagnostic(codes.values, ice) == 1
                objects={}
                for side in ('forecast','reference'):
                    directory=stage/cycle/side
                    directory.mkdir(parents=True)
                    data=diagnostic_input(pairs,side,cycle,marine_mask)
                    data.to_netcdf(directory/'input.nc',engine='h5netcdf')
                    cube_ref={'path':(destination/cycle/side/'input.nc').relative_to(ROOT).as_posix(),
                              'sha256':digest(directory/'input.nc')}
                    record={'cycle_id':cycle,'source_id':'development_'+side+'_common_support',
                        'cube_path':cube_ref['path'],'cube_sha256':cube_ref['sha256'],'storm_id':None}
                    write(directory/'input_context.json',{'scope':'unscored_common_support_development',
                        'input_record':record,'parent_continuous_release':identity['continuous_release'],
                        'source_pairs':{'path':(parent.parent/(cycle+'.nc')).relative_to(ROOT).as_posix(),
                                        'sha256':manifest['files'][cycle+'.nc']},
                        'ocean_eligibility_adopted':False})
                    side_run=canonical_id({'development_run':run,'cycle_id':cycle,'side':side})
                    result=identify(data,contract,record,[],side_run)
                    masks=result.pop('masks')
                    masks.to_netcdf(directory/'event_masks.nc',engine='h5netcdf')
                    write(directory/'objects.geojson',result['geojson'])
                    write(directory/'objects.json',result)
                    objects[side]=(result,masks)
                forecast,fmask=objects['forecast']
                reference,rmask=objects['reference']
                matrix=overlaps(forecast['events'],reference['events'],fmask.event_number.values,
                    rmask.event_number.values,fmask.analysis_valid.values==1,pairs.cell_area_km2.values)
                fs=[e['event_version_id'] for e in forecast['events']]
                rs=[e['event_version_id'] for e in reference['events']]
                sensitivity=[match(matrix,fs,rs,t,policy['ambiguity_total_iou_margin']) for t in policy['candidate_thresholds']]
                mapping=[]
                for e in forecast['events']:
                    mask=fmask.event_number.values==e['event_number']
                    labels=sorted(int(v) for v in np.unique(original.event_number.values[mask]) if v>0)
                    original_mapping=__import__('json').loads(original.attrs['event_number_mapping'])
                    mapping.append({'development_forecast_event_id':e['event_version_id'],
                        'published_forecast_event_ids':[original_mapping[str(label)] for label in labels],
                        'published_identity_adopted':False})
                report={'cycle_id':cycle,'sample_role':metadata[cycle]['sample_role'],
                    'support_scope':'common_marine_candidate_support' if marine_profile is not None
                    else 'joint_physical_threshold_support_before_ocean_admission',
                    'forecast_object_count':len(fs),'reference_object_count':len(rs),
                    'original_forecast_identity_mapping':mapping,'pair_candidates':matrix,
                    'primary_threshold':policy['primary_development_threshold'],'threshold_sensitivity':sensitivity,
                    'ocean_eligibility_adopted':False,'metric_admission_inherited':False,
                    'event_scores_generated':False,'independent_process_count':0}
                if marine_profile is not None:
                    report['marine_profile'] = marine_profile
                write(stage/cycle/'matching.json',report)
                summaries.append({'cycle_id':cycle,'forecast_object_count':len(fs),'reference_object_count':len(rs),
                    'candidate_pair_count':len(matrix),'threshold_assignments':[
                        {'threshold':r['threshold'],'selected_pair_count':len(r['selected_pairs'])} for r in sensitivity]})
            plot_selection=plot_evidence(stage,cycles,marine_profile)
            write(stage/'summary.json',{'status':'development_only','cycles':summaries,'plot_selection':plot_selection,
                'event_scores_generated':False,'independent_process_count':0,
                'formal_admission_required':['ocean_eligibility','reference_event_adoption','common_coverage_policy',
                    'evaluation_matching_protocol','per_metric_admission']})
            write(stage/'manifest.json',{'status':'complete','run_id':run,'identity':identity,
                'files':{p.relative_to(stage).as_posix():digest(p) for p in sorted(stage.rglob('*')) if p.is_file()}})
            from scripts.check_p4_03d_development import check
            receipt=check(stage/'manifest.json')
            guard()
            stage.rename(destination)
        write(OUTPUT/'validations'/run/'verification.json',receipt)
    else:
        from scripts.check_p4_03d_development import check
        receipt=check(destination/'manifest.json')
        write(OUTPUT/'validations'/run/'verification.json',receipt)
    guard()
    target=OUTPUT/(f'marine_{marine_profile}_latest.json' if marine_profile is not None else 'latest.json')
    pending=target.with_suffix('.pending.json')
    write(pending,{'status':'development_only','run_id':run,'manifest':ref(destination/'manifest.json'),
        'validation':ref(OUTPUT/'validations'/run/'verification.json'),'event_scores_generated':False})
    pending.replace(target)
    return {'status':'published','run_id':run,'cycles':cycles,'validation':receipt['status'],'event_scores_generated':False}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--marine-profile')
    print(__import__('json').dumps(publish(parser.parse_args().marine_profile),ensure_ascii=False,indent=2))
