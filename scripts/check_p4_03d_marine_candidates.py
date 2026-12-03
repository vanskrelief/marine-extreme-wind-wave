"""Scalar classification and coverage oracle, including original static field values."""
from datetime import datetime,timezone
import math
from pathlib import Path

import numpy as np
import xarray as xr

from src.member_b.stage3_handoff_reader import canonical_id,digest,read_json,safe_path

ROOT=Path(__file__).resolve().parents[1]


def checked(ref):
    path=safe_path(ROOT,ref['path'])
    assert digest(path)==ref['sha256']
    return path


def original_ice(identity, lat, lon):
    if 'seaice' not in identity:
        return {}
    ice = identity['seaice']
    plan = {row['request_id']: row for row in read_json(checked(ice['plan']))['requests']}
    frames = {}
    for source in ice['sources']:
        planned = plan[source['request_id']]
        assert planned['target'] == source['raw']['path']
        with xr.open_dataset(checked(source['raw']), engine='h5netcdf') as ds:
            assert ds.sizes['latitude'] == ds.sizes['longitude'] == 57
            np.testing.assert_array_equal(ds.latitude.values[::2], lat)
            np.testing.assert_array_equal(ds.longitude.values[::2], lon)
            field = ds[source['variable']]
            time_name = field.dims[0]
            assert field.dims[1:] == ('latitude', 'longitude') and field.attrs['GRIB_paramId'] == 31
            times = [np.datetime_as_string(value, unit='s')+'Z' for value in ds[time_name].values]
            assert times == planned['expected_times_utc']
            codes = np.broadcast_to(ds.expver.values, (len(times),))
            for index, (stamp, code) in enumerate(zip(times, codes, strict=True)):
                if isinstance(code, bytes):
                    code = code.decode('ascii')
                version = {1: 'ERA5', 5: 'ERA5T'}[int(code)]
                assert version == source['versions_by_time'][stamp] and stamp not in frames
                frames[stamp] = (version, field.values[index, ::2, ::2])
    return frames


def check(path):
    path=Path(path)
    m=read_json(path)
    assert m['status']=='complete' and canonical_id(m['identity'])==m['run_id']
    actual={p.relative_to(path.parent).as_posix() for p in path.parent.rglob('*') if p.is_file()}
    assert actual==set(m['files'])|{'manifest.json'}
    for name,checksum in m['files'].items():assert digest(safe_path(path.parent,name))==checksum
    identity=m['identity']
    for item in identity['implementation']:
        assert digest(safe_path(path.parent,'implementation/'+item['path']))==item['sha256']
    parent=checked(identity['continuous_release'])
    pm=read_json(parent)
    policy=read_json(path.parent/'policy.json')
    assert digest(path.parent/'policy.json')==identity['policy']['sha256']
    static=read_json(checked(identity['static_manifest']))
    lat,lon=np.arange(34,19.5,-.5),np.arange(118,132.5,.5)
    with xr.open_dataset(path.parent/'static_candidates.nc',engine='h5netcdf') as opened:cube=opened.load()
    for item in static['records']:
        if item['task_id'] not in ('static_atmos','wave_reference'):continue
        with xr.open_dataset(checked({'path':item['raw_path'],'sha256':item['raw_sha256']}),engine='h5netcdf') as opened:
            raw=opened.sel(latitude=lat,longitude=lon).load()
        for name in item['variables']:
            np.testing.assert_equal(cube[name].values,np.asarray(raw[name]).reshape(29,29))
    coverage=read_json(path.parent/'coverage.json')
    ice_frames = original_ice(identity, lat, lon)
    assert coverage['event_scores_generated'] is False and coverage['production_activation'] is False
    index={(r['profile_id'],r['cycle_id'],r['valid_time_utc']):r for r in coverage['rows']}
    assert len(index)==len(coverage['rows'])
    checks=0
    for profile in policy['profiles']:
        codes=np.zeros((29,29),dtype='int8')
        for y in range(29):
            for x in range(29):
                land,lake,depth=(float(cube[name].values[y,x]) for name in ('lsm','cl','wmb'))
                if not (math.isfinite(land) and math.isfinite(lake)):reason=0
                elif land>profile['maximum_land_fraction']:reason=1
                elif lake>profile['maximum_lake_fraction']:reason=2
                elif not math.isfinite(depth):reason=3
                elif depth<=0:reason=4
                else:reason=5
                codes[y,x]=reason
        np.testing.assert_array_equal(cube[profile['id']].values,codes)
        candidate=codes==5
        counts=next(r['reason_counts'] for r in coverage['profiles'] if r['id']==profile['id'])
        expected_names=['unknown_fractions','excluded_land_fraction','excluded_lake_fraction','unknown_bathymetry','excluded_nonpositive_bathymetry','static_marine_candidate']
        assert counts=={name:int((codes==i).sum()) for i,name in enumerate(expected_names)}
        weights=np.broadcast_to((6371.0088**2*math.radians(.5)*(
            np.sin(np.deg2rad(lat+.25))-np.sin(np.deg2rad(lat-.25))))[:,None],(29,29))
        denominator=math.fsum(float(v) for v in weights[candidate])
        for cycle in pm['identity']['forecast_files']:
            source=parent.parent/(cycle+'.nc')
            assert digest(source)==pm['files'][cycle+'.nc']
            with xr.open_dataset(source,engine='h5netcdf') as opened:pairs=opened.load()
            for t,time in enumerate(pairs.valid_time.values):
                stamp=np.datetime_as_string(time,unit='s')+'Z'
                row=index[profile['id'],cycle,stamp]
                supported=(pairs.compound_pair_support.values[t]==1)&candidate
                area=math.fsum(float(v) for v in weights[supported])
                assert row['static_candidate_cells']==int(candidate.sum())
                assert row['joint_physical_candidate_cells']==int(supported.sum())
                assert math.isclose(row['static_candidate_area_km2'],denominator,rel_tol=1e-12)
                assert math.isclose(row['joint_physical_candidate_area_km2'],area,rel_tol=1e-12)
                assert math.isclose(row['area_coverage_of_static_candidates'],area/denominator,rel_tol=1e-12)
                version, ice = ice_frames.get(stamp, (None, None))
                matching = (ice is not None and version == str(pairs.wind_reference_version.values[t])
                            and version == str(pairs.wave_reference_version.values[t]))
                if matching:
                    ice_free = candidate & (ice == 0)
                    positive = candidate & (ice > 0)
                    unknown = candidate & np.isnan(ice)
                else:
                    ice_free = positive = np.zeros_like(candidate)
                    unknown = candidate
                assert row['known_ice_eligible_cells'] == int(ice_free.sum())
                assert row['unknown_ice_static_candidate_cells'] == int(unknown.sum())
                assert row['contemporaneous_ice_applied'] is matching and row['event_scoring_eligible'] is False
                if 'seaice' in identity:
                    expected_status = 'matched' if matching else ('missing_reference' if ice is None else 'reference_version_mismatch')
                    assert row['seaice_status'] == expected_status and row['seaice_reference_version'] == version
                    assert row['excluded_positive_ice_cells'] == int(positive.sum())
                    assert int(unknown.sum() + positive.sum() + ice_free.sum()) == int(candidate.sum())
                    joint = supported & ice_free
                    joint_area = math.fsum(float(v) for v in weights[joint])
                    assert row['joint_ice_free_candidate_cells'] == int(joint.sum())
                    assert math.isclose(row['joint_ice_free_candidate_area_km2'], joint_area, rel_tol=1e-12)
                    assert math.isclose(row['joint_ice_free_area_coverage'], joint_area/denominator, rel_tol=1e-12)
                checks+=1
    assert checks==25*len(pm['identity']['forecast_files'])*len(policy['profiles'])
    return {'status':'passed','checked_at_utc':datetime.now(timezone.utc).isoformat(),'run_id':m['run_id'],
        'manifest_sha256':digest(path),'oracle':'scalar_static_reason_codes_original_raw_fields_and_fsum_coverage',
        'profiles_checked':len(policy['profiles']),'coverage_rows_checked':checks,
        'seaice_frames_from_original_files':len(ice_frames),
        'seaice_matched_rows':sum(row['contemporaneous_ice_applied'] for row in coverage['rows']),
        'event_scores_generated':False,'production_activation':False}


if __name__=='__main__':
    import argparse,json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest',type=Path)
    print(json.dumps(check(parser.parse_args().manifest),ensure_ascii=False,indent=2))
