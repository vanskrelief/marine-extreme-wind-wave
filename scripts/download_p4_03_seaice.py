"""Retrieve only the five explicitly authorized P4-03D ice-cover requests."""
import argparse
from pathlib import Path
from time import monotonic,sleep

import numpy as np
import xarray as xr

from scripts import download_p4_03_reference as base
from src.member_b.stage3_handoff_reader import canonical_id,digest,read_json,safe_path

ROOT=base.ROOT
AUTH=ROOT/'config/p4_03d_seaice_authorization.json'
STATE=ROOT/'outputs/p4_03d_seaice_download'


def checked(ref):
    path=safe_path(ROOT,ref['path'])
    if digest(path)!=ref['sha256']:raise ValueError('Authorized scope checksum differs')
    return path


def authorized_records():
    auth=read_json(AUTH)
    if auth['authorized'] is not True or auth['variable']!=['sea_ice_cover']:
        raise ValueError('Explicit sea-ice scope authorization required')
    manifest_path=checked(auth['manifest'])
    m=read_json(manifest_path)
    if m['run_id']!=auth['run_id'] or canonical_id(m['identity'])!=m['run_id']:
        raise ValueError('Authorization belongs to another scope')
    payload=manifest_path.parent/'scope_plan.json'
    if digest(payload)!=m['files']['scope_plan.json']:raise ValueError('Scope payload changed')
    plan=read_json(payload)
    rows=[]
    for record in plan['requests']:
        request=record['request']
        if request['variable']!=['sea_ice_cover'] or request['area']!=[34,118,20,132] or 'grid' in request:
            raise ValueError('Unexpected auxiliary variable or grid request')
        rows.append({**record,'target':safe_path(ROOT,record['target']),
                     'kind':'seaice','native_grid_degrees':.25,
                     'request_sha256':base.request_hash(request)})
    if len(rows)!=5 or [r['request_sha256'] for r in rows]!=auth['authorized_request_sha256']:
        raise ValueError('Authorized exact request list differs')
    return rows,payload


def verify_ice(path,record):
    if not Path(path).is_file() or not Path(path).stat().st_size:
        raise ValueError('Missing sea-ice NetCDF')
    with xr.open_dataset(path,engine='h5netcdf') as ds:
        names=[name for name in ('ci','siconc') if name in ds.data_vars]
        if len(names)!=1:raise ValueError('Ambiguous ice-cover variable alias')
        field=ds[names[0]]
        if (field.attrs.get('GRIB_paramId')!=31 or field.attrs.get('GRIB_shortName')!='ci'
                or field.attrs.get('standard_name')!='sea_ice_area_fraction'
                or field.attrs.get('units') not in ('(0 - 1)','1')):
            raise ValueError('Sea-ice fraction metadata differs')
        time='valid_time' if 'valid_time' in ds.coords else 'time'
        actual=[np.datetime_as_string(t,unit='s')+'Z' for t in ds[time].values]
        if actual!=record['expected_times_utc']:raise ValueError('Sea-ice valid times differ from authorized request')
        if field.dims!=(time,'latitude','longitude'):raise ValueError('Sea-ice dimensions differ')
        lat=np.arange(34,19.875,-.25)
        lon=np.arange(118,132.125,.25)
        if not np.array_equal(ds.latitude.values,lat) or not np.array_equal(ds.longitude.values,lon):
            raise ValueError('Sea-ice original native grid differs')
        values=field.values
        finite=np.isfinite(values)
        if np.isinf(values).any() or not finite.any(axis=(1,2)).all() or ((values[finite]<0)|(values[finite]>1)).any():
            raise ValueError('Invalid ice fraction range or empty frame')
        versions=base.version_by_time(ds,time)
        sampled=field.sel(latitude=np.arange(34,19.5,-.5),longitude=np.arange(118,132.5,.5)).values
        return {'status':'passed','verified_utc':base.now(),'sha256':digest(path),'bytes':Path(path).stat().st_size,
            'source_variable':names[0],'normalized_variable':'ci','actual_times':len(actual),
            'native_grid':[len(lat),len(lon)],'target_grid':[29,29],
            'reference_versions_by_time':dict(zip(actual,versions,strict=True)),
            'finite_target_grid_times':int(np.isfinite(sampled).sum()),
            'missing_target_grid_times':int(np.isnan(sampled).sum()),
            'minimum_finite_fraction':float(values[finite].min()),'maximum_finite_fraction':float(values[finite].max()),
            'alignment':'exact_original_coordinate_subset_no_interpolation'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--submit',action='store_true')
    parser.add_argument('--follow-minutes',type=int,default=0)
    args=parser.parse_args()
    records,plan=authorized_records()
    hashes={str(p):digest(p) for p in (Path(__file__),Path(base.__file__),AUTH,plan)}
    end=monotonic()+args.follow_minutes*60
    with base.lock(STATE):
        client=base.client_for(25)
        while True:
            try:
                if any(digest(path)!=checksum for path,checksum in hashes.items()):
                    raise ValueError('Authorized scope or downloader changed; restart required')
                counts=base.step(client,records,args.submit,state=STATE,plan=plan,verifier=verify_ice)
            except Exception as error:
                base.write(STATE/'download_error.json',{'updated_at_utc':base.now(),**base.safe_error(error)})
                print(base.safe_error(error),flush=True)
                break
            if (counts.get('verified')==len(records) or monotonic()>=end
                    or any(k in counts for k in ('blocked','remote_terminal_state','existing_file_rejected'))):break
            sleep(30)


if __name__=='__main__':main()
