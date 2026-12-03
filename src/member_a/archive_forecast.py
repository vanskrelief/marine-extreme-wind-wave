"""ECMWF IFS公开预报归档：索引选字段，HTTP Range下载，GRIB核验，区域NetCDF。

python -m src.member_a.archive_forecast --cycles 2026091600 2026091612 2026091700 2026091712
python -m src.member_a.archive_forecast --verify-only
"""
from pathlib import Path
from datetime import datetime,timezone,timedelta
from concurrent.futures import ThreadPoolExecutor,as_completed
import argparse
import hashlib
import json
import time
import csv
import threading
import sys
import numpy as np
import xarray as xr
import requests
import eccodes as ec

SCRIPT_DIR=Path(__file__).resolve().parent
ROOT=next((p for p in (SCRIPT_DIR, *SCRIPT_DIR.parents) if (p/'data').is_dir()), SCRIPT_DIR)
BASE=ROOT/'data/forecast/ecmwf_ifs'
STEPS=list(range(0,73,3))
PARAMS={'oper':['10u','10v'],'wave':['swh']}
DECODE_LOCK=threading.Lock()

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def now():return datetime.now(timezone.utc).isoformat()
def save(path,obj):
    temp=path.with_suffix(path.suffix+'.tmp');temp.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(path)

def fetch(url,headers=None):
    for attempt in range(3):
        try:
            r=requests.get(url,headers=headers,timeout=(15,60));r.raise_for_status();return r
        except requests.RequestException:
            if attempt==2:raise
            time.sleep(attempt+1)

def decode(path,cycle,step,param):
    # Windows ecCodes定义解析不是并发安全的；仅下载并发，解码串行。
    with DECODE_LOCK:return decode_serial(path,cycle,step,param)

def decode_serial(path,cycle,step,param):
    # 逐消息核对起报、时效、有效时刻和单位，不信任文件名。
    with path.open('rb') as f:
        gid=ec.codes_grib_new_from_file(f)
        if gid is None:raise ValueError('No GRIB message')
        try:
            assert ec.codes_get(gid,'shortName')==param
            assert int(ec.codes_get(gid,'dataDate'))==int(cycle[:8])
            assert int(ec.codes_get(gid,'dataTime'))==int(cycle[8:])*100
            assert int(ec.codes_get(gid,'endStep'))==step
            assert ec.codes_get(gid,'stepType')=='instant'
            assert int(ec.codes_get(gid,'stepUnits'))==1
            assert ec.codes_get(gid,'gridType')=='regular_ll'
            units=ec.codes_get(gid,'units');assert units==('m' if param=='swh' else 'm s**-1')
            init=datetime.strptime(cycle,'%Y%m%d%H');valid=init+timedelta(hours=step)
            assert int(ec.codes_get(gid,'validityDate'))==int(valid.strftime('%Y%m%d'))
            assert int(ec.codes_get(gid,'validityTime'))==int(valid.strftime('%H%M'))
            ni=int(ec.codes_get(gid,'Ni'));nj=int(ec.codes_get(gid,'Nj'))
            lats=ec.codes_get_array(gid,'latitudes').reshape(nj,ni)
            lons=ec.codes_get_array(gid,'longitudes').reshape(nj,ni)
            a=ec.codes_get_values(gid).reshape(nj,ni)
            if ec.codes_get(gid,'bitmapPresent'):
                bitmap=ec.codes_get_array(gid,'bitmap').reshape(nj,ni);a=np.where(bitmap,a,np.nan)
            # 精确抽到原历史包的0.5度格点，不插值。
            target_lat=np.arange(34,19.9,-.5);target_lon=np.arange(118,132.1,.5)
            yi=[int(np.where(np.isclose(lats[:,0],v,atol=1e-8,rtol=0))[0][0]) for v in target_lat]
            xi=[int(np.where(np.isclose(lons[0,:],v,atol=1e-8,rtol=0))[0][0]) for v in target_lon]
            np.testing.assert_allclose(lats[np.ix_(yi,xi)],np.broadcast_to(target_lat[:,None],(29,29)))
            np.testing.assert_allclose(lons[np.ix_(yi,xi)],np.broadcast_to(target_lon[None,:],(29,29)))
            result=a[np.ix_(yi,xi)].copy()
            assert not np.isinf(result).any() and np.isfinite(result).any()
            if param=='swh':assert np.nanmin(result)>=0
        finally:ec.codes_release(gid)
        extra=ec.codes_grib_new_from_file(f)
        if extra is not None:ec.codes_release(extra);raise ValueError('Unexpected extra message')
    return result

def download(cycle,step,stream):
    folder=BASE/cycle;raw=folder/'raw';raw.mkdir(parents=True,exist_ok=True)
    url=f'https://data.ecmwf.int/forecasts/{cycle[:8]}/{cycle[8:]}z/ifs/0p25/{stream}/{cycle[:8]}{cycle[8:]}0000-{step}h-{stream}-fc'
    index=raw/f'{step:03d}h-{stream}.index';records=[]
    if not index.exists():
        response=fetch(url+'.index');seen_at=now();tmp=index.with_suffix('.tmp');tmp.write_bytes(response.content);tmp.replace(index)
        # Future cycles only: record when this system first received this index.
        # Old cached indexes have no reliable fetch timestamp and remain unknown.
        save(index.with_suffix('.seen.json'),dict(first_seen_utc=seen_at,index_url=url+'.index',index_sha256=sha(index)))
    rows=[json.loads(s) for s in index.read_text().splitlines() if s.strip()]
    for param in PARAMS[stream]:
        found=[r for r in rows if r.get('param')==param and r.get('levtype')=='sfc' and r.get('type')=='fc']
        assert len(found)==1,(url,param,len(found))
        row=found[0];assert int(row['step'])==step and row['date']==cycle[:8] and int(row['time'])==int(cycle[8:])*100
        file=raw/f'{step:03d}h-{param}.grib2';meta=file.with_suffix('.json')
        if file.exists():
            old=json.loads(meta.read_text());assert sha(file)==old['sha256'],'Cached file checksum mismatch'
        else:
            offset=int(row['_offset']);length=int(row['_length'])
            response=fetch(url+'.grib2',{'Range':f'bytes={offset}-{offset+length-1}'})
            assert response.status_code==206 and len(response.content)==length
            assert response.headers.get('Content-Range','').startswith(f'bytes {offset}-{offset+length-1}/')
            tmp=file.with_suffix('.part');tmp.write_bytes(response.content)
            decode(tmp,cycle,step,param);tmp.replace(file)
            save(meta,dict(url=url+'.grib2',index_url=url+'.index',index_sha256=sha(index),request=row,acquired_utc=now(),sha256=sha(file),bytes=file.stat().st_size))
        records.append(dict(param=param,step=step,path=file.relative_to(ROOT).as_posix(),sha256=sha(file)))
    return records

def normalize(cycle):
    folder=BASE/cycle;arrays={p:[] for ps in PARAMS.values() for p in ps}
    for step in STEPS:
        for param in arrays:arrays[param].append(decode(folder/'raw'/f'{step:03d}h-{param}.grib2',cycle,step,param))
    init=np.datetime64(datetime.strptime(cycle,'%Y%m%d%H'),'ns')
    dims=('lead_hours','latitude','longitude')
    ds=xr.Dataset(coords={'lead_hours':STEPS,'latitude':np.arange(34,19.9,-.5),'longitude':np.arange(118,132.1,.5),'init_time':init,'valid_time':('lead_hours',init+np.array(STEPS).astype('timedelta64[h]'))})
    for p,name in [('10u','u10'),('10v','v10'),('swh','hs')]:
        ds[name]=(dims,np.stack(arrays[p]));ds[name].attrs['units']='m' if p=='swh' else 'm s**-1'
    ds['u10_speed']=np.hypot(ds.u10,ds.v10);ds.u10_speed.attrs['units']='m s**-1'
    ds['wind_valid']=(np.isfinite(ds.u10)&np.isfinite(ds.v10)).astype('uint8')
    ds['wave_valid']=np.isfinite(ds.hs).astype('uint8');ds['joint_valid']=(ds.wind_valid&ds.wave_valid)
    ds.attrs.update(source='ECMWF Open Data IFS deterministic fc, oper + wave',source_url='https://www.ecmwf.int/en/forecasts/datasets/open-data',
        processing='Exact coordinate selection from GRIB to 0.5 degree common grid; no interpolation.',purpose='Contemporary forecast archive demonstration; not July Bavi forecast reconstruction',timezone='UTC')
    temp=folder/'forecast_cube.tmp.nc';ds.to_netcdf(temp,engine='h5netcdf')
    with temp.open('rb') as f,xr.open_dataset(f,engine='h5netcdf') as read:xr.testing.assert_equal(ds,read.load())
    temp.replace(folder/'forecast_cube.nc')
    return dict(shape=list(ds.hs.shape),joint_valid_min=int(ds.joint_valid.sum(('latitude','longitude')).min()),joint_valid_max=int(ds.joint_valid.sum(('latitude','longitude')).max()),nc_sha256=sha(folder/'forecast_cube.nc'))

def verify_cycle(cycle, manifest=None):
    """Recheck every GRIB field, source hash and normalized cube before publication."""
    folder=BASE/cycle
    if manifest is None:manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('cycle')!=cycle or manifest.get('required_lead_hours')!=STEPS:
        raise ValueError(f'{cycle}: cycle or required leads differ from contract')
    if manifest.get('required_fields')!=['10u','10v','swh']:
        raise ValueError(f'{cycle}: required fields differ from contract')
    records=manifest.get('files',[])
    expected={(param,step) for param in ('10u','10v','swh') for step in STEPS}
    if len(records)!=len(expected) or {(r['param'],r['step']) for r in records}!=expected:
        raise ValueError(f'{cycle}: incomplete or repeated GRIB fields')
    init=np.datetime64(datetime.strptime(cycle,'%Y%m%d%H'),'ns')
    nc=folder/'forecast_cube.nc'
    if not nc.is_file() or sha(nc)!=manifest.get('nc_sha256'):
        raise ValueError(f'{cycle}: forecast cube missing or hash mismatch')
    with xr.open_dataset(nc,engine='h5netcdf') as opened:ds=opened.load()
    if (ds.sizes.get('lead_hours')!=len(STEPS) or ds.sizes.get('latitude')!=29
            or ds.sizes.get('longitude')!=29 or not np.array_equal(ds.lead_hours.values,STEPS)):
        raise ValueError(f'{cycle}: cube lead or grid shape invalid')
    if not np.array_equal(ds.latitude.values,np.arange(34,19.9,-.5)) or not np.array_equal(ds.longitude.values,np.arange(118,132.1,.5)):
        raise ValueError(f'{cycle}: cube coordinates differ from common grid')
    if np.datetime64(ds.init_time.values,'ns')!=init:
        raise ValueError(f'{cycle}: cube init_time mismatch')
    if not np.array_equal(ds.valid_time.values,init+np.asarray(STEPS).astype('timedelta64[h]')):
        raise ValueError(f'{cycle}: valid_time does not equal init_time + lead_hours')
    dims=('lead_hours','latitude','longitude')
    for name,unit in (('u10','m s**-1'),('v10','m s**-1'),('hs','m'),('u10_speed','m s**-1')):
        if name not in ds or ds[name].dims!=dims or ds[name].attrs.get('units')!=unit:
            raise ValueError(f'{cycle}: {name} missing or units/dimensions invalid')
    if np.isinf(ds[['u10','v10','hs']].to_array().values).any() or np.any(np.isfinite(ds.hs.values)&(ds.hs.values<0)):
        raise ValueError(f'{cycle}: nonfinite infinity or negative finite wave height')
    np.testing.assert_allclose(ds.u10_speed.values,np.hypot(ds.u10.values,ds.v10.values),equal_nan=True,rtol=0,atol=0)
    for name,expected_mask in (('wind_valid',np.isfinite(ds.u10.values)&np.isfinite(ds.v10.values)),
                               ('wave_valid',np.isfinite(ds.hs.values)),
                               ('joint_valid',np.isfinite(ds.u10.values)&np.isfinite(ds.v10.values)&np.isfinite(ds.hs.values))):
        if name not in ds or ds[name].dims!=dims or not np.array_equal(ds[name].values,expected_mask.astype('uint8')):
            raise ValueError(f'{cycle}: {name} flag mismatch')
    for record in records:
        param,step=record['param'],record['step']
        raw=folder/'raw'/f'{step:03d}h-{param}.grib2'
        meta=raw.with_suffix('.json')
        if record.get('path')!=raw.relative_to(ROOT).as_posix() or not raw.is_file() or not meta.is_file():
            raise ValueError(f'{cycle}: missing source field or metadata {param}/{step}')
        info=json.loads(meta.read_text(encoding='utf-8'))
        stream='wave' if param=='swh' else 'oper'
        index=folder/'raw'/f'{step:03d}h-{stream}.index'
        if (sha(raw)!=record.get('sha256') or info.get('sha256')!=record['sha256']
                or info.get('bytes')!=raw.stat().st_size or not index.is_file()
                or info.get('index_sha256')!=sha(index)):
            raise ValueError(f'{cycle}: source or index hash mismatch {param}/{step}')
        request=info.get('request',{})
        if (request.get('param')!=param or int(request.get('step',-1))!=step
                or request.get('date')!=cycle[:8] or int(request.get('time',-1))!=int(cycle[8:])*100
                or request.get('type')!='fc' or request.get('levtype')!='sfc'):
            raise ValueError(f'{cycle}: indexed field metadata mismatch {param}/{step}')
        var={'10u':'u10','10v':'v10','swh':'hs'}[param]
        np.testing.assert_array_equal(ds[var].sel(lead_hours=step).values,decode(raw,cycle,step,param))
    return {'verified_utc':now(),'field_count':len(records),'lead_count':len(STEPS),
            'checks':['field_inventory','index_and_raw_hashes','grib_decode','init_time','lead_hours',
                      'valid_time','grid','units','netcdf_hash','derived_values_and_masks']}

def archive(cycle):
    datetime.strptime(cycle,'%Y%m%d%H');folder=BASE/cycle;folder.mkdir(parents=True,exist_ok=True)
    existing=folder/'manifest.json'
    if existing.is_file():
        previous=json.loads(existing.read_text(encoding='utf-8'))
        if previous.get('status')=='complete':
            verify_cycle(cycle,previous)
            return previous
    records=[];errors=[]
    with ThreadPoolExecutor(max_workers=3) as pool:
        tasks={pool.submit(download,cycle,s,stream):(s,stream) for s in STEPS for stream in PARAMS}
        for future in as_completed(tasks):
            try:records.extend(future.result())
            except Exception as e:errors.append({'task':tasks[future],'error':repr(e)})
            if len(records)%15==0:print(cycle,'fields',len(records),'errors',len(errors),flush=True)
    result=dict(cycle=cycle,init_time=datetime.strptime(cycle,'%Y%m%d%H').isoformat()+'Z',required_lead_hours=STEPS,required_fields=['10u','10v','swh'],files=sorted(records,key=lambda r:(r['step'],r['param'])),errors=errors,updated_utc=now(),status='partial' if records else 'failed')
    if len(records)==75 and not errors:
        try:
            result.update(normalize(cycle))
            result['status']='pending_verification'
            save(folder/'manifest.json',result)
            result['verification']=verify_cycle(cycle,result)
            result['status']='complete'
        except Exception as e:
            result['status']='partial'
            result['errors'].append({'normalization_or_verification':repr(e)})
    save(folder/'manifest.json',result)
    if result['status']=='complete':
        # Future cycles: record a time after the complete manifest was atomically
        # published. Do not infer this time for historical cycles from file mtimes.
        save(folder/'ready.json',dict(ready_utc=now(),manifest_sha256=sha(folder/'manifest.json'),
                                      cube_sha256=result['nc_sha256']))
    return result

def verify():
    manifests=[];cubes=[]
    for p in sorted(BASE.glob('*/manifest.json')):
        m=json.loads(p.read_text());manifests.append(m)
        if m['status']!='complete':continue
        assert len(m['files'])==75
        assert {(r['param'],r['step']) for r in m['files']}=={(p,s) for p in ['10u','10v','swh'] for s in STEPS}
        for r in m['files']:assert sha(ROOT/r['path'])==r['sha256']
        nc=p.parent/'forecast_cube.nc';assert sha(nc)==m['nc_sha256']
        with nc.open('rb') as f,xr.open_dataset(f,engine='h5netcdf') as opened:ds=opened.load()
        np.testing.assert_array_equal(ds.valid_time,ds.init_time.values+ds.lead_hours.values.astype('timedelta64[h]'))
        for param,var in [('10u','u10'),('10v','v10'),('swh','hs')]:
            for step in STEPS:np.testing.assert_array_equal(ds[var].sel(lead_hours=step),decode(p.parent/'raw'/f'{step:03d}h-{param}.grib2',m['cycle'],step,param))
        cubes.append((m,ds))
    rows=[{k:m.get(k) for k in ['cycle','init_time','status','nc_sha256']}|
          {'field_count':len(m['files']),'lead_count':len(m['required_lead_hours']),
           'verified_utc':m.get('verification',{}).get('verified_utc')} for m in manifests]
    with (BASE/'forecast_manifest.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=['cycle','init_time','status','field_count','lead_count','verified_utc','nc_sha256']);w.writeheader();w.writerows(rows)
    examples=[]
    if len(cubes)>=2:
        a,da=cubes[0];b,db=cubes[1];common=np.intersect1d(da.valid_time,db.valid_time)
        if len(common):
            t=common[len(common)//2]
            for m,d in [(a,da),(b,db)]:
                i=int(np.where(d.valid_time.values==t)[0][0]);v=d.isel(lead_hours=i).sel(latitude=27,longitude=125)
                examples.append(dict(cycle=m['cycle'],init_time=m['init_time'],valid_time=str(t)+'Z',lead_hours=int(v.lead_hours),wind_ms=float(v.u10_speed),hs_m=float(v.hs)))
    result=dict(verified_at=now(),complete_cycles=len(cubes),status='passed' if len(cubes)>=4 else 'incomplete',same_valid_time_examples=examples,checks='all GRIB fields redecoded and compared to NetCDF; all hashes; 25 leads; exact init+lead=valid time')
    save(BASE/'verification.json',result);print(json.dumps(result,ensure_ascii=False,indent=2));return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--cycles',nargs='+');p.add_argument('--verify-only',action='store_true');a=p.parse_args()
    BASE.mkdir(parents=True,exist_ok=True)
    if not a.verify_only:
        if not a.cycles:p.error('Provide --cycles YYYYMMDDHH ...')
        for cycle in a.cycles:print(json.dumps(archive(cycle),ensure_ascii=False)[:500],flush=True)
    result=verify()
    if result['status']!='passed':sys.exit(2)
