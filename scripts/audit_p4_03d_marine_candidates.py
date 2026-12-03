"""Compare marine candidate coverage without admitting event scores."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import xarray as xr

from scripts.build_p4_03d_development import source,checked,ref,write,ROOT
from src.member_b.verification_ocean_support import REASONS,classify_static,strict_ice_free_diagnostic
from src.member_b.stage3_handoff_reader import canonical_id,digest,read_json,safe_path

OUTPUT=ROOT/'outputs/p4_03d_marine_candidates'
POLICY='config/p4_03d_static_marine_candidates_v1.json'
STATIC='data/processed/ocean_support/n00_n60_e100_e180/era5/v1/manifest.json'
CODE=('src/member_b/verification_ocean_support.py','scripts/audit_p4_03d_marine_candidates.py',
      'scripts/check_p4_03d_marine_candidates.py','scripts/build_p4_03d_development.py',
      'scripts/download_p4_03_seaice.py','scripts/download_p4_03_reference.py')
LOADED={name:digest(ROOT/name) for name in CODE}


def guard():
    if any(digest(ROOT/name)!=value for name,value in LOADED.items()):
        raise ValueError('Marine candidate implementation changed; restart')


def ice_inputs(lat, lon, *, require_verified=True):
    from scripts.download_p4_03_seaice import STATE, authorized_records, verify_ice

    status_path = STATE/'download_status.json'
    if not require_verified and not status_path.exists():
        return None, {}
    records, plan = authorized_records()
    status = read_json(status_path)
    if status['plan_sha256'] != digest(plan):
        raise ValueError('Sea-ice status does not match the frozen plan')
    rows = {row['request_id']: row for row in status['requests'] if row['status'] == 'verified'}
    sources, frames = [], {}
    for record in records:
        row = rows.get(record['request_id'])
        if row is None:
            continue
        if row['request_sha256'] != record['request_sha256']:
            raise ValueError('Verified sea-ice request hash differs')
        raw = checked({'path': record['target'].relative_to(ROOT).as_posix(), 'sha256': row['sha256']})
        verified = verify_ice(raw, record)
        version = verified['reference_versions_by_time']
        if verified['sha256'] != row['sha256'] or version != row['verification']['reference_versions_by_time']:
            raise ValueError('Sea-ice file or recorded version changed')
        variable = verified['source_variable']
        with xr.open_dataset(raw, engine='h5netcdf') as ds:
            values = ds[variable].sel(latitude=lat, longitude=lon).values
        checked({'path': raw.relative_to(ROOT).as_posix(), 'sha256': row['sha256']})
        for time, grid in zip(record['expected_times_utc'], values, strict=True):
            if time in frames:
                raise ValueError('Overlapping verified sea-ice frames')
            frames[time] = (version[time], grid)
        sources.append({'request_id': record['request_id'], 'raw': ref(raw), 'variable': variable,
                        'versions_by_time': version})
    if require_verified and not frames:
        raise ValueError('No authorized sea-ice data has passed verification')
    return {'plan': ref(plan), 'sources': sources}, frames


def ice_for_cycle(pairs, frames):
    times = [np.datetime_as_string(time, unit='s')+'Z' for time in pairs.valid_time.values]
    ice = np.full(pairs.compound_pair_support.shape, np.nan)
    evidence = []
    for t, time in enumerate(times):
        sample = frames.get(time)
        if sample is None:
            evidence.append((time, 'missing_reference', None))
        elif sample[0] != pairs.wind_reference_version.values[t] or sample[0] != pairs.wave_reference_version.values[t]:
            evidence.append((time, 'reference_version_mismatch', sample[0]))
        else:
            ice[t] = sample[1]
            evidence.append((time, 'matched', sample[0]))
    return ice, evidence


def publish(with_seaice=False):
    guard()
    parent,m,pointer=source()
    policy=read_json(ROOT/POLICY)
    static_manifest=read_json(ROOT/STATIC)
    lat,lon=np.arange(34,19.5,-.5),np.arange(118,132.5,.5)
    variables={}
    files=[]
    for record in static_manifest['records']:
        if record['task_id'] not in ('static_atmos','wave_reference'):continue
        original=checked({'path':record['raw_path'],'sha256':record['raw_sha256']})
        processed=checked({'path':record['processed_path'],'sha256':record['processed_sha256']})
        files.extend([ref(original),ref(processed)])
        with xr.open_dataset(processed,engine='h5netcdf') as opened:
            ds=opened.sel(latitude=lat,longitude=lon).load()
        for name in record['variables']:variables[name]=np.asarray(ds[name]).reshape(29,29)
    if set(variables)!={'lsm','cl','wmb'}:raise ValueError('Incomplete static fields')
    ice_identity, frames = ice_inputs(lat, lon) if with_seaice else (None, {})
    identity={'schema_version':'p4-static-marine-candidate-audit-v1',
        'continuous_release':ref(parent),'continuous_validation':pointer['validation'],
        'static_manifest':ref(ROOT/STATIC),'static_sources':files,'policy':ref(ROOT/POLICY),
        'implementation':[ref(ROOT/name) for name in CODE],
        'scope':'static_profile_sensitivity_before_contemporaneous_ice_and_formal_admission'}
    if ice_identity:
        identity.update(seaice=ice_identity, scope='ice_free_candidate_sensitivity_without_formal_admission')
    status = 'seaice_candidate_profiles_only' if with_seaice else 'candidate_profiles_only'
    run=canonical_id(identity)
    destination=OUTPUT/'releases'/run
    destination.parent.mkdir(parents=True,exist_ok=True)
    if not destination.exists():
        with TemporaryDirectory(prefix='.building-',dir=destination.parent) as temporary:
            stage=Path(temporary)/'release'
            stage.mkdir()
            for item in identity['implementation']:
                archived=safe_path(stage,'implementation/'+item['path'])
                archived.parent.mkdir(parents=True,exist_ok=True)
                archived.write_bytes(checked(item).read_bytes())
            (stage/'policy.json').write_bytes(checked(identity['policy']).read_bytes())
            cube=xr.Dataset({name:(('latitude','longitude'),values) for name,values in variables.items()},coords={'latitude':lat,'longitude':lon})
            cycles = {}
            for cycle in sorted(m['identity']['forecast_files']):
                with xr.open_dataset(parent.parent/(cycle+'.nc'),engine='h5netcdf') as opened:
                    pairs = opened.load()
                cycles[cycle] = (pairs, *ice_for_cycle(pairs, frames))
            profiles=[]
            rows=[]
            for profile in policy['profiles']:
                codes=classify_static(variables['lsm'],variables['cl'],variables['wmb'],profile['maximum_land_fraction'],profile['maximum_lake_fraction'])
                cube[profile['id']]=(('latitude','longitude'),codes)
                profiles.append({**profile,'reason_counts':{name:int((codes==i).sum()) for i,name in enumerate(REASONS)}})
                for cycle, (pairs, ice, evidence) in cycles.items():
                    candidate=codes==5
                    common=pairs.compound_pair_support.values==1
                    weights=pairs.cell_area_km2.values
                    denominator=float(weights[candidate].sum())
                    final=strict_ice_free_diagnostic(codes,ice)
                    for t,(time,ice_status,version) in enumerate(evidence):
                        supported=common[t]&candidate
                        row = {'profile_id':profile['id'],'cycle_id':cycle,'valid_time_utc':time,
                            'static_candidate_cells':int(candidate.sum()),'joint_physical_candidate_cells':int(supported.sum()),
                            'static_candidate_area_km2':denominator,'joint_physical_candidate_area_km2':float(weights[supported].sum()),
                            'area_coverage_of_static_candidates':float(weights[supported].sum())/denominator if denominator else None,
                            'known_ice_eligible_cells':int((final[t]==1).sum()),
                            'unknown_ice_static_candidate_cells':int(((final[t]==-1)&candidate).sum()),
                            'contemporaneous_ice_applied':ice_status=='matched','event_scoring_eligible':False}
                        if with_seaice:
                            joint = common[t] & (final[t] == 1)
                            area = float(weights[joint].sum())
                            row.update(seaice_status=ice_status, seaice_reference_version=version,
                                       excluded_positive_ice_cells=int((candidate & (final[t] == 0)).sum()),
                                       joint_ice_free_candidate_cells=int(joint.sum()),
                                       joint_ice_free_candidate_area_km2=area,
                                       joint_ice_free_area_coverage=area/denominator if denominator else None)
                        rows.append(row)
            ice_applied = any(row['contemporaneous_ice_applied'] for row in rows)
            cube.attrs.update(scope=identity['scope'],contemporaneous_ice_applied=str(ice_applied).lower(),production_activation='false')
            cube.to_netcdf(stage/'static_candidates.nc',engine='h5netcdf')
            write(stage/'coverage.json',{'profiles':profiles,'reason_precedence':list(REASONS),'rows':rows,
                'status':status,'contemporaneous_ice_applied':ice_applied,'production_activation':False,'event_scores_generated':False})
            write(stage/'manifest.json',{'status':'complete','run_id':run,'identity':identity,
                'files':{p.relative_to(stage).as_posix():digest(p) for p in sorted(stage.rglob('*')) if p.is_file()}})
            from scripts.check_p4_03d_marine_candidates import check
            receipt=check(stage/'manifest.json')
            guard()
            stage.rename(destination)
        write(OUTPUT/'validations'/run/'verification.json',receipt)
    else:
        from scripts.check_p4_03d_marine_candidates import check
        write(OUTPUT/'validations'/run/'verification.json',check(destination/'manifest.json'))
    pointer = OUTPUT/('seaice_latest.json' if with_seaice else 'latest.json')
    pending = pointer.with_suffix('.pending.json')
    write(pending,{'status':status,'run_id':run,'manifest':ref(destination/'manifest.json'),
        'validation':ref(OUTPUT/'validations'/run/'verification.json'),'event_scores_generated':False})
    pending.replace(pointer)
    return {'status':'published','run_id':run,'event_scores_generated':False}


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--with-seaice', action='store_true')
    print(__import__('json').dumps(publish(parser.parse_args().with_seaice),ensure_ascii=False,indent=2))
