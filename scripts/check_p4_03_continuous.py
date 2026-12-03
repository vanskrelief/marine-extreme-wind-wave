"""Independent scalar/standard-library oracle for P4-03C source pairs and reductions."""
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter
import math

import numpy as np
import xarray as xr

from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path

ROOT = Path(__file__).resolve().parents[1]
METRICS = ('bias', 'mae', 'rmse', 'area_weighted_bias', 'area_weighted_mae', 'area_weighted_rmse')


def checked(root, source):
    path = safe_path(root, source['path'])
    assert digest(path) == source['sha256'], 'Source changed: '+source['path']
    return path


def stamp(value):
    return np.datetime_as_string(np.datetime64(value, 'ns'), unit='s')+'Z'


def number(actual, expected):
    if expected is None:
        assert actual is None, (actual, expected)
    else:
        assert actual is not None and math.isfinite(actual) and math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-10), (actual, expected)


def scalar_stats(rows):
    count = len(rows)
    pairs = [row for row in rows if row['f_ok'] and row['r_ok']]
    errors = [row['f']-row['r'] for row in pairs]
    weights = [row['area'] for row in pairs]
    total_area = math.fsum(row['area'] for row in rows)
    area = math.fsum(weights)
    n = len(pairs)
    out = {'n_expected_grid_times': count, 'n_forecast_eligible': sum(row['f_ok'] for row in rows),
           'n_reference_eligible': sum(row['r_ok'] for row in rows), 'n_pairs': n,
           'excluded_forecast': sum(not row['f_ok'] for row in rows),
           'excluded_reference_given_valid_forecast': sum(row['f_ok'] and not row['r_ok'] for row in rows),
           'coverage_fraction': n/count if count else None,
           'expected_area_sum_km2_samples': total_area, 'paired_area_sum_km2_samples': area,
           'area_coverage_fraction': area/total_area if total_area else None}
    out.update({name: None for name in METRICS})
    if n:
        out.update(bias=math.fsum(errors)/n, mae=math.fsum(abs(v) for v in errors)/n,
                   rmse=math.sqrt(math.fsum(v*v for v in errors)/n),
                   area_weighted_bias=math.fsum(v*w for v,w in zip(errors,weights))/area,
                   area_weighted_mae=math.fsum(abs(v)*w for v,w in zip(errors,weights))/area,
                   area_weighted_rmse=math.sqrt(math.fsum(v*v*w for v,w in zip(errors,weights))/area))
    return out


def reference_lookup(identity, lat, lon):
    result = {'wind': {}, 'wave': {}}
    for kind, files in identity['reference_files'].items():
        for source in files:
            path = checked(ROOT, source)
            assert source.get('cds_job_id') and source.get('retrieved_at_utc') and source.get('request_sha256')
            with xr.open_dataset(path, engine='h5netcdf') as opened:
                time_name = 'valid_time' if 'valid_time' in opened.coords else 'time'
                dataset = opened.sel(latitude=lat, longitude=lon).load()
                raw_versions = np.broadcast_to(dataset.expver.values, (dataset.sizes[time_name],))
                for i, value in enumerate(dataset[time_name].values):
                    when = stamp(value)
                    assert when not in result[kind], 'Duplicate reference UTC'
                    raw = raw_versions[i]
                    code = (raw.decode('ascii') if isinstance(raw, bytes) else str(raw)).strip().zfill(4)
                    version = {'0001': 'ERA5', '0005': 'ERA5T'}[code]
                    assert source['reference_versions_by_time'][when] == version
                    names = ('u10', 'v10') if kind == 'wind' else ('swh',)
                    for name in names:
                        assert dataset[name].attrs['units'] in ({'m/s', 'm s**-1', 'm s-1', 'm s^-1'} if kind=='wind' else {'m'})
                    result[kind][when] = {'version': version, **{
                        name: dataset[name].isel({time_name:i}).values.copy() for name in names}}
    return result


def check(entry):
    path = Path(entry).resolve()
    manifest = read_json(path)
    identity = manifest['identity']
    assert manifest['status'] == 'complete' and canonical_id(identity) == manifest['run_id']
    assert {p.relative_to(path.parent).as_posix() for p in path.parent.rglob('*') if p.is_file()} == set(manifest['files']) | {'manifest.json'}
    for name, checksum in manifest['files'].items():
        assert digest(safe_path(path.parent, name)) == checksum
    drift = []
    for source in identity['implementation']:
        assert digest(safe_path(path.parent, 'implementation/'+source['path'])) == source['sha256']
        live = safe_path(ROOT, source['path'])
        if not live.is_file() or digest(live) != source['sha256']:
            drift.append(source['path'])
    for file, source in [('protocol.json', identity['protocol']), ('metric_policy.json', identity['metric_policy'])]:
        assert digest(path.parent/file) == source['sha256']
    coverage = read_json(checked(ROOT, identity['forecast_coverage']))
    assert coverage['frozen_forecast'] == identity['forecast_source']
    records = {r['cycle_id']: r for r in coverage['cycles']}
    metrics = read_json(path.parent/'metrics.json')
    assert metrics['mode'] == identity['mode'] and metrics['independent_process_count'] == 0
    assert metrics['independent_scoring_enabled'] is False and metrics['event_scores_generated'] is False
    assert {r['cycle_id'] for r in metrics['cycles']} == set(identity['forecast_files'])
    assert metrics['cycle_count'] == len(identity['forecast_files'])
    comparisons, probes = [], []
    for cycle in metrics['cycles']:
        cid = cycle['cycle_id']
        assert cycle['sample_role'] == records[cid]['sample_role']
        assert identity['forecast_files'][cid] == records[cid]['published_files']['event_masks.nc']
        source = checked(ROOT, identity['forecast_files'][cid])
        with xr.open_dataset(source, engine='h5netcdf') as opened:
            forecast = opened.load()
        with xr.open_dataset(path.parent/(cid+'.nc'), engine='h5netcdf') as opened:
            scored = opened.load()
        assert scored.attrs['cycle_id'] == cid
        assert scored.attrs['forecast_run_id'] == identity['forecast_source']['source']['run_id']
        assert scored.attrs['error_sign'] == 'forecast_minus_reference'
        for side in ('forecast','reference'):
            for field in ('u10','v10','wind_speed','hs'):
                assert scored[side+'_'+field].dims == ('valid_time','latitude','longitude')
                assert scored[side+'_'+field].attrs['units'] == ('m' if field=='hs' else 'm/s')
        assert scored.cell_area_km2.attrs['units'] == 'km2'
        for field in ('wind_speed','hs'):
            assert scored[field+'_error'].attrs['units'] == ('m' if field=='hs' else 'm/s')
            assert scored[field+'_error'].dtype == np.dtype('float64')
        for axis in ('valid_time', 'latitude', 'longitude', 'lead_hours', 'init_time'):
            np.testing.assert_array_equal(scored[axis], forecast[axis])
        assert scored.sizes['valid_time'] == 25 and scored.sizes['latitude'] == scored.sizes['longitude'] == 29
        refs = reference_lookup(identity, scored.latitude.values, scored.longitude.values)
        expected = {'wind_speed': [], 'hs': []}
        for t, value in enumerate(scored.valid_time.values):
            when = stamp(value)
            init = np.datetime64(cid[:4]+'-'+cid[4:6]+'-'+cid[6:8]+'T'+cid[8:]+':00:00', 'ns')
            assert np.datetime64(value, 'ns') == init+np.timedelta64(int(scored.lead_hours.values[t]), 'h')
            for kind in ('wind', 'wave'):
                assert str(scored[kind+'_reference_version'].values[t]) == refs[kind].get(when, {'version':'unavailable'})['version']
            if identity['mode'] == 'complete_cycle_reanalysis_verification':
                assert all(when in refs[kind] for kind in refs), 'Formal evaluation has incomplete temporal reference'
            for y, lat in enumerate(scored.latitude.values):
                cell_area = 6371.0088**2*math.radians(.5)*(math.sin(math.radians(float(lat)+.25))-math.sin(math.radians(float(lat)-.25)))
                for x in range(scored.sizes['longitude']):
                    number(float(scored.cell_area_km2.values[y,x]), cell_area)
                    fwind = math.hypot(float(forecast.u10.values[t,y,x]), float(forecast.v10.values[t,y,x]))
                    fwave = float(forecast.hs.values[t,y,x])
                    ref_wind = refs['wind'].get(when)
                    ref_wave = refs['wave'].get(when)
                    rwind = math.hypot(float(ref_wind['u10'][y,x]),float(ref_wind['v10'][y,x])) if ref_wind else float('nan')
                    rwave = float(ref_wave['swh'][y,x]) if ref_wave else float('nan')
                    for name in ('u10','v10','hs'):
                        np.testing.assert_equal(scored['forecast_'+name].values[t,y,x], forecast[name].values[t,y,x])
                    for name in ('u10','v10'):
                        wanted = float(ref_wind[name][y,x]) if ref_wind else float('nan')
                        np.testing.assert_equal(scored['reference_'+name].values[t,y,x], wanted)
                    np.testing.assert_equal(scored.reference_hs.values[t,y,x], rwave)
                    number(float(scored.forecast_wind_speed.values[t,y,x]), fwind) if math.isfinite(fwind) else np.testing.assert_equal(scored.forecast_wind_speed.values[t,y,x], np.nan)
                    number(float(scored.reference_wind_speed.values[t,y,x]), rwind) if math.isfinite(rwind) else np.testing.assert_equal(scored.reference_wind_speed.values[t,y,x], np.nan)
                    for field, kind, f, r, valid in [('wind_speed','wind',fwind,rwind,forecast.wind_valid.values[t,y,x]),
                                                     ('hs','wave',fwave,rwave,forecast.wave_valid.values[t,y,x])]:
                        f_ok, r_ok = bool(valid == 1 and math.isfinite(f) and f >= 0), bool(math.isfinite(r) and r >= 0)
                        pair = f_ok and r_ok
                        assert scored['forecast_'+kind+'_eligible'].values[t,y,x] == f_ok
                        assert scored['reference_'+kind+'_eligible'].values[t,y,x] == r_ok
                        assert scored[kind+'_pair_valid'].values[t,y,x] == pair
                        stored_error = float(scored[field+'_error'].values[t,y,x])
                        number(stored_error, f-r) if pair else np.testing.assert_equal(stored_error, np.nan)
                        expected[field].append({'lead': int(scored.lead_hours.values[t]), 'time': when, 'area': cell_area,
                                                'version': refs[kind].get(when, {'version':'unavailable'})['version'],
                                                'f': f, 'r': r, 'f_ok': f_ok, 'r_ok': r_ok})
        assert len(cycle['rows']) == 58
        seen = set()
        for row in cycle['rows']:
            field, scope, group = row['field'], row['scope'], row['lead_group']
            assert (field,scope,group) not in seen
            seen.add((field,scope,group))
            if scope == 'lead':
                leads = [int(group)]
            else:
                leads = {'0':[0], '(0,24]':list(range(3,25,3)), '(24,48]':list(range(27,49,3)), '(48,72]':list(range(51,73,3))}[group]
            assert row['lead_hours'] == leads
            assert row['units'] == ('m/s' if field == 'wind_speed' else 'm')
            assert row['denominator_scope'] == 'full_requested_lead_group'
            selected = [item for item in expected[field] if item['lead'] in leads]
            times = sorted({item['time']:item['version'] for item in selected}.items())
            assert row['valid_times_utc'] == [t for t,v in times]
            assert row['reference_time_counts'] == dict(Counter(v for t,v in times))
            number(row['reference_time_coverage_fraction'], sum(v != 'unavailable' for t,v in times)/len(times))
            assert row['reference_time_window_complete'] == all(v != 'unavailable' for t,v in times)
            expected_stats = scalar_stats(selected)
            versions = sorted({item['version'] for item in selected if item['f_ok'] and item['r_ok']})
            assert set(row['by_reference_version']) == set(versions)
            if len(versions) > 1:
                for name in METRICS:
                    expected_stats[name] = None
            status = ('no_pairs' if not expected_stats['n_pairs'] else
                      'mixed_reference_versions_use_separate_results' if len(versions)>1 else 'computed')
            assert row['status'] == status
            for key, value in expected_stats.items():
                number(row[key], value)
            for version in versions:
                assert row['by_reference_version'][version]['denominator_scope'] == 'times_of_this_reference_version_only'
                split = scalar_stats([item for item in selected if item['version'] == version])
                for key, value in split.items():
                    number(row['by_reference_version'][version][key], value)
        comparisons.append({'cycle_id': cid, 'grid_time_samples_per_variable': len(expected['hs']),
                            'metric_rows_verified': len(cycle['rows']),
                            'wind_pairs_all_leads': sum(item['f_ok'] and item['r_ok'] for item in expected['wind_speed']),
                            'wave_pairs_all_leads': sum(item['f_ok'] and item['r_ok'] for item in expected['hs'])})
        for lat,lon in [(27.,125.),(34.,118.)]:
            point = scored.sel(latitude=lat, longitude=lon).isel(valid_time=0)
            probes.append({'cycle_id':cid, 'latitude':lat, 'longitude':lon,
                           **{name:(float(point[name]) if np.isfinite(point[name]) else None) for name in
                              ('wind_speed_error','hs_error','wind_pair_valid','wave_pair_valid')}})
    return {'status':'passed', 'run_id':manifest['run_id'], 'manifest_sha256':digest(path),
            'checked_at_utc':datetime.now(timezone.utc).isoformat(), 'mode':identity['mode'],
            'oracle':'independent_scalar_math_hypot_fsum_original_files',
            'comparisons':comparisons, 'ordinary_and_missing_grid_probes':probes,
            'real_cross_month_reference_window_checked':False,
            'independent_scoring_enabled':False, 'live_implementation_drift':drift,
            'validation_code_sha256':digest(Path(__file__))}
