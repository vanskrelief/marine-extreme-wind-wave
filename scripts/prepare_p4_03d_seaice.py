"""Freeze the minimum contemporaneous ice scope for review; never submit CDS jobs."""
from datetime import datetime,timezone
from itertools import product
from pathlib import Path

from src.member_b.stage3_handoff_reader import canonical_id,digest,read_json
from src.member_d.spatial_boundary_evidence_v1 import json_bytes

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'outputs/p4_03a_audit/p4-03a-20261106-v1/reference_requests.json'
OUTPUT=ROOT/'outputs/p4_03d_seaice_plan'


def requests_from_plan(plan):
    rows=[]
    seen=set()
    for source in plan['requests']:
        if source['scope']!='first_batch' or not source['request_id'].endswith('-wind'):continue
        request={**source['request'],'variable':['sea_ice_cover']}
        times=[]
        for year,month,day,hour in product(request['year'],request['month'],request['day'],request['time']):
            stamp=datetime.fromisoformat(f'{year}-{month}-{day}T{hour}:00+00:00').isoformat().replace('+00:00','Z')
            if stamp in seen:raise ValueError('Overlapping ice requests')
            seen.add(stamp)
            times.append(stamp)
        identifier=source['request_id'].removesuffix('-wind')+'-seaice'
        rows.append({'request_id':identifier,'dataset':plan['dataset'],'request':request,
            'expected_times_utc':times,'expected_frame_count':len(times),
            'target':f'data/raw/era5/p4_03_event_ice/{identifier}/reference.nc',
            'status':'awaiting_scope_confirmation_not_submitted'})
    if len(rows)!=5 or len(seen)!=56:raise ValueError('Unexpected minimal first-batch ice scope')
    return rows


def publish():
    frozen=read_json(SOURCE.with_name('manifest.json'))
    if digest(SOURCE)!=frozen['files'][SOURCE.name]:raise ValueError('Frozen reference plan changed')
    rows=requests_from_plan(read_json(SOURCE))
    identity={'schema_version':'p4-03d-seaice-scope-plan-v1',
        'source_plan':{'path':SOURCE.relative_to(ROOT).as_posix(),'sha256':digest(SOURCE)},
        'implementation':{'path':Path(__file__).relative_to(ROOT).as_posix(),'sha256':digest(__file__)},
        'requests':rows,'new_variable':['sea_ice_cover'],'existing_static_fields_reused':['lsm','cl','wmb'],
        'area_north_west_south_east':[34,118,20,132],
        'native_grid_expected_degrees':.25,'target_grid_degrees':.5,
        'alignment':'exact_original_coordinate_subset_only_no_interpolation',
        'expected_unique_times':56,'expected_request_count':5,
        'additional_wind_wave_requests':0,'november_display_case_requests':0,
        'submission_authorized':False,'network_requests_submitted':False,
        'validation':{'aliases':['ci','siconc'],'GRIB_paramId':31,'GRIB_shortName':'ci',
            'standard_name':'sea_ice_area_fraction','fraction_units':['(0 - 1)','1'],
            'range_inclusive':[0,1],'version':'require explicit ERA5/ERA5T per-time evidence; preserve mismatches as unknown',
            'missing':'retain NaN; never substitute historical ice or fill with zero'}}
    run=canonical_id(identity)
    folder=OUTPUT/'releases'/run
    folder.mkdir(parents=True,exist_ok=True)
    value={'status':'awaiting_scope_confirmation_not_submitted','identity':identity,'run_id':run,
           'requests':rows,'request_count':5,'unique_times':56,
           'native_float32_payload_bytes_without_headers_or_compression':56*57*57*4}
    payload=folder/'scope_plan.json'
    encoded=json_bytes(value)
    if payload.exists() and payload.read_bytes()!=encoded:raise ValueError('Existing immutable scope plan differs')
    payload.write_bytes(encoded)
    manifest={'status':'complete_scope_plan_only','run_id':run,'identity':identity,
              'files':{'scope_plan.json':digest(payload)}}
    path=folder/'manifest.json'
    if path.exists() and read_json(path)!=manifest:raise ValueError('Existing scope manifest differs')
    path.write_bytes(json_bytes(manifest))
    OUTPUT.mkdir(parents=True,exist_ok=True)
    (OUTPUT/'latest.json').write_bytes(json_bytes({'status':'awaiting_scope_confirmation_not_submitted',
        'manifest_path':path.relative_to(ROOT).as_posix(),'manifest_sha256':digest(path),'run_id':run,
        'submission_authorized':False,'network_requests_submitted':False}))
    return {'status':value['status'],'run_id':run,'request_count':5,'unique_times':56,'network_requests_submitted':False}


if __name__=='__main__':
    print(__import__('json').dumps(publish(),ensure_ascii=False,indent=2))
