"""Pointwise forecast-minus-reanalysis errors; no regional event scoring or I/O."""
from __future__ import annotations

import numpy as np
import xarray as xr

VERSION = 'p4-continuous-verification-1.0'
DIMS = ('valid_time', 'latitude', 'longitude')
FIELDS = {'wind_speed': ('wind', 'm/s'), 'hs': ('wave', 'm')}
VERSIONS = {'ERA5', 'ERA5T', 'unavailable'}
BANDS = (('0', 0, 0), ('(0,24]', 1, 24), ('(24,48]', 25, 48), ('(48,72]', 49, 72))


def grid_areas(latitude, longitude):
    """Original 0.5 degree spherical cells, IUGG mean radius 6371.0088 km."""
    lat, lon = np.asarray(latitude, float), np.asarray(longitude, float)
    for axis in (lat, lon):
        if (len(axis) < 2 or not np.isfinite(axis).all() or
                not (np.all(np.diff(axis) > 0) or np.all(np.diff(axis) < 0)) or
                not np.allclose(np.abs(np.diff(axis)), .5, rtol=0, atol=1e-10)):
            raise ValueError('Area weights require the original regular 0.5 degree grid')
    strip = 6371.0088**2 * np.deg2rad(.5) * (
        np.sin(np.deg2rad(np.clip(lat+.25, -90, 90))) -
        np.sin(np.deg2rad(np.clip(lat-.25, -90, 90))))
    return np.broadcast_to(strip[:, None], (len(lat), len(lon))).copy()


def validate_pairs(ds):
    times = np.asarray(ds.valid_time.values, dtype='datetime64[ns]')
    leads = np.asarray(ds.lead_hours.values)
    if (ds.lead_hours.dims != ('valid_time',) or not len(times) or np.isnat(times).any() or
            not np.isfinite(leads).all() or not np.all(leads == leads.astype(int)) or
            not np.all((leads >= 0) & (leads <= 72) & (leads % 3 == 0)) or
            len(np.unique(times)) != len(times) or not np.all(np.diff(times) > np.timedelta64(0, 'h'))):
        raise ValueError('Invalid unique UTC/lead time axis')
    init = np.asarray(ds.init_time.values, dtype='datetime64[ns]')
    if init.ndim or not np.array_equal(times, init+leads.astype('timedelta64[h]')):
        raise ValueError('init + lead differs from valid time')
    wanted_area = grid_areas(ds.latitude.values, ds.longitude.values)
    if (ds.cell_area_km2.dims != ('latitude', 'longitude') or
            not np.isfinite(ds.cell_area_km2.values).all() or (ds.cell_area_km2.values <= 0).any() or
            not np.allclose(ds.cell_area_km2.values, wanted_area, rtol=1e-10, atol=1e-8)):
        raise ValueError('Area weights differ from the declared original grid cells')
    for side in ('forecast', 'reference'):
        components = [ds[f'{side}_{axis}'] for axis in ('u10', 'v10')]
        if any(v.dims != DIMS or v.attrs.get('units') != 'm/s' for v in components):
            raise ValueError('Invalid wind component units or dimensions')
        expected = np.hypot(components[0].values.astype(float), components[1].values.astype(float))
        if not np.array_equal(ds[f'{side}_wind_speed'].values, expected, equal_nan=True):
            raise ValueError('Wind speed differs from the retained components')
    for field, (kind, unit) in FIELDS.items():
        for side in ('forecast', 'reference'):
            values = ds[f'{side}_{field}']
            if values.dims != DIMS or values.attrs.get('units') != unit:
                raise ValueError('Wrong field dimensions or units: '+side+'_'+field)
        versions = ds[f'{kind}_reference_version']
        if versions.dims != ('valid_time',) or not set(versions.values.astype(str)) <= VERSIONS:
            raise ValueError('Unknown reference version')
        for name in (f'{kind}_pair_valid', f'forecast_{kind}_eligible', f'reference_{kind}_eligible'):
            if ds[name].dims != DIMS or not np.isin(ds[name].values, [0, 1]).all():
                raise ValueError('Eligibility masks must contain only zero and one')
        f_ok = ds[f'forecast_{kind}_eligible'].values == 1
        r_ok = ds[f'reference_{kind}_eligible'].values == 1
        pair = ds[f'{kind}_pair_valid'].values == 1
        if not np.array_equal(pair, f_ok & r_ok):
            raise ValueError('Pair mask differs from the two independent eligibility masks')
        f, r = ds[f'forecast_{field}'].values, ds[f'reference_{field}'].values
        if (f_ok & (~np.isfinite(f) | (f < 0))).any() or (r_ok & (~np.isfinite(r) | (r < 0))).any():
            raise ValueError('Invalid physical value marked eligible')
        if not np.array_equal(r_ok, np.isfinite(r) & (r >= 0)):
            raise ValueError('Reference eligibility differs from the physical support policy')
        if np.any(pair & (versions.values.astype(str) == 'unavailable')[:, None, None]):
            raise ValueError('Valid pairs lack reference version evidence')


def error_cube(pairs):
    validate_pairs(pairs)
    result = pairs.copy(deep=True)
    for field, (kind, unit) in FIELDS.items():
        error = result[f'forecast_{field}'].astype('float64') - result[f'reference_{field}'].astype('float64')
        result[field+'_error'] = error.where(result[kind+'_pair_valid'] == 1)
        result[field+'_error'].attrs.update(units=unit, sign='forecast_minus_reference')
    result.attrs.update(metric_algorithm=VERSION, error_sign='forecast_minus_reference',
                        area_policy='spherical_original_cells_R6371.0088km',
                        event_scores_generated='false')
    return result


def _stats(error, pair, f_ok, r_ok, area):
    weights = np.broadcast_to(area, pair.shape)
    values, chosen_weights = error[pair], weights[pair]
    count, expected = len(values), pair.size
    paired_area, full_area = float(chosen_weights.sum()), float(weights.sum())
    result = {'n_expected_grid_times': expected, 'n_forecast_eligible': int(f_ok.sum()),
              'n_reference_eligible': int(r_ok.sum()), 'n_pairs': count,
              'excluded_forecast': int((~f_ok).sum()),
              'excluded_reference_given_valid_forecast': int((f_ok & ~r_ok).sum()),
              'coverage_fraction': count/expected if expected else None,
              'expected_area_sum_km2_samples': full_area,
              'paired_area_sum_km2_samples': paired_area,
              'area_coverage_fraction': paired_area/full_area if full_area else None,
              'bias': None, 'mae': None, 'rmse': None,
              'area_weighted_bias': None, 'area_weighted_mae': None, 'area_weighted_rmse': None}
    if count:
        result.update(bias=float(values.mean()), mae=float(np.abs(values).mean()),
                      rmse=float(np.sqrt(np.mean(values**2))),
                      area_weighted_bias=float(np.sum(values*chosen_weights)/paired_area),
                      area_weighted_mae=float(np.sum(np.abs(values)*chosen_weights)/paired_area),
                      area_weighted_rmse=float(np.sqrt(np.sum(values**2*chosen_weights)/paired_area)))
    assert expected == count+result['excluded_forecast']+result['excluded_reference_given_valid_forecast']
    return result


def summarize(pairs):
    ds = error_cube(pairs)
    leads = ds.lead_hours.values.astype(int)
    area = ds.cell_area_km2.values
    groups = [('lead', str(lead), leads == lead) for lead in leads]
    groups += [('band', label, (leads >= lo) & (leads <= hi)) for label, lo, hi in BANDS]
    rows = []
    for field, (kind, unit) in FIELDS.items():
        all_versions = ds[f'{kind}_reference_version'].values.astype(str)
        for scope, label, chosen in groups:
            error = ds[field+'_error'].values[chosen]
            pair = ds[kind+'_pair_valid'].values[chosen] == 1
            f_ok = ds['forecast_'+kind+'_eligible'].values[chosen] == 1
            r_ok = ds['reference_'+kind+'_eligible'].values[chosen] == 1
            versions = all_versions[chosen]
            row = {'field': field, 'units': unit, 'scope': scope, 'lead_group': label,
                   'denominator_scope': 'full_requested_lead_group',
                   'lead_hours': leads[chosen].tolist(),
                   'valid_times_utc': [np.datetime_as_string(t, unit='s')+'Z' for t in ds.valid_time.values[chosen]],
                   'reference_time_counts': {v: int(np.count_nonzero(versions == v)) for v in sorted(set(versions))},
                   **_stats(error, pair, f_ok, r_ok, area)}
            row['reference_time_coverage_fraction'] = float(np.mean(versions != 'unavailable')) if len(versions) else None
            row['reference_time_window_complete'] = bool(len(versions) and np.all(versions != 'unavailable'))
            used = sorted(set(versions[np.any(pair, axis=(1, 2))]))
            row['status'] = 'no_pairs' if not row['n_pairs'] else 'computed'
            row['by_reference_version'] = {}
            for version in used:
                select = versions == version
                row['by_reference_version'][version] = _stats(error[select], pair[select], f_ok[select], r_ok[select], area)
                row['by_reference_version'][version]['denominator_scope'] = 'times_of_this_reference_version_only'
            if len(used) > 1:
                row['status'] = 'mixed_reference_versions_use_separate_results'
                for metric in ('bias', 'mae', 'rmse', 'area_weighted_bias', 'area_weighted_mae', 'area_weighted_rmse'):
                    row[metric] = None
            rows.append(row)
    return rows
