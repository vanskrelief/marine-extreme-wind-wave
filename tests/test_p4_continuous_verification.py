import math
import unittest

import numpy as np
import xarray as xr

from scripts.pair_p4_03_reference import build_pairs
from src.member_b.continuous_verification import summarize, error_cube


def fixture():
    leads = np.arange(0, 73, 3)
    start = np.datetime64('2026-10-31T12:00:00', 'ns')
    coords = {'valid_time': start+leads.astype('timedelta64[h]'), 'latitude': [30., 29.5],
              'longitude': [125., 125.5], 'lead_hours': ('valid_time', leads), 'init_time': start}
    dims = ('valid_time', 'latitude', 'longitude')
    forecast = xr.Dataset(coords=coords)
    for name, value in [('u10', 5.), ('v10', 0.), ('hs', 2.), ('wind_valid', 1), ('wave_valid', 1),
                        ('wind_threshold_ms', 3.), ('hs_threshold_m', 1.)]:
        forecast[name] = (dims, np.full((25, 2, 2), value))
    wind = xr.Dataset(coords={k: v for k, v in coords.items() if k not in ('lead_hours', 'init_time')})
    wave = wind.copy()
    wind['u10'] = (dims, np.full((25, 2, 2), 4.))
    wind['v10'] = (dims, np.zeros((25, 2, 2)))
    wave['swh'] = (dims, np.ones((25, 2, 2)))
    wind['wind_version'] = ('valid_time', ['ERA5T']*25)
    wave['wave_version'] = ('valid_time', ['ERA5T']*25)
    return forecast, wind, wave


class ContinuousVerificationTests(unittest.TestCase):
    def test_error_sign_and_independent_area_weighted_oracle(self):
        f, w, h = fixture()
        f.wind_valid[:] = 0
        f.wind_valid.values[:, 0, 0] = f.wind_valid.values[:, 1, 1] = 1
        f.u10.values[:, 1, 1] = 1
        pairs = build_pairs(f, w, h)
        row = next(r for r in summarize(pairs) if r['field']=='wind_speed' and r['scope']=='lead')
        self.assertEqual((row['n_pairs'], row['excluded_forecast']), (2, 2))
        self.assertEqual(row['bias'], -1)
        self.assertEqual(row['mae'], 2)
        self.assertAlmostEqual(row['rmse'], math.sqrt(5))
        a = math.sin(math.radians(30.25))-math.sin(math.radians(29.75))
        b = math.sin(math.radians(29.75))-math.sin(math.radians(29.25))
        self.assertAlmostEqual(row['area_weighted_bias'], (a-3*b)/(a+b))
        self.assertAlmostEqual(row['area_weighted_mae'], (a+3*b)/(a+b))
        self.assertAlmostEqual(row['area_weighted_rmse'], math.sqrt((a+9*b)/(a+b)))

    def test_missing_waves_do_not_filter_wind_and_empty_metrics_stay_null(self):
        f, w, h = fixture()
        h.swh[:] = np.nan
        pairs = build_pairs(f, w, h)
        rows = summarize(pairs)
        wind = next(r for r in rows if r['field']=='wind_speed')
        wave = next(r for r in rows if r['field']=='hs')
        self.assertEqual(wind['n_pairs'], 4)
        self.assertEqual(wind['bias'], 1)
        self.assertEqual(wave['n_pairs'], 0)
        self.assertIsNone(wave['rmse'])
        self.assertEqual(wave['excluded_reference_given_valid_forecast'], 4)
        self.assertTrue(np.isnan(error_cube(pairs).hs_error).all())

    def test_plus_zero_lead_bands_and_cross_month_threshold_independence(self):
        f, w, h = fixture()
        f.wind_threshold_ms[:] = np.nan
        f.hs_threshold_m[:] = np.nan
        rows = summarize(build_pairs(f, w, h))
        bands = {r['lead_group']: r for r in rows if r['field']=='wind_speed' and r['scope']=='band'}
        self.assertEqual(bands['0']['lead_hours'], [0])
        for label, hours in [('(0,24]', list(range(3,25,3))), ('(24,48]', list(range(27,49,3))),
                             ('(48,72]', list(range(51,73,3)))]:
            self.assertEqual(bands[label]['lead_hours'], hours)
            self.assertEqual(bands[label]['n_pairs'], 32)
        self.assertEqual(bands['(0,24]']['valid_times_utc'][3], '2026-11-01T00:00:00Z')
        self.assertTrue(all(r['bias']==1 for r in bands.values()))

    def test_mixed_versions_are_separated_and_no_unlabelled_average(self):
        f, w, h = fixture()
        w.wind_version.values[1] = 'ERA5'
        rows = summarize(build_pairs(f, w, h))
        row = next(r for r in rows if r['field']=='wind_speed' and r['lead_group']=='(0,24]')
        self.assertEqual(set(row['by_reference_version']), {'ERA5', 'ERA5T'})
        self.assertIsNone(row['bias'])
        self.assertTrue(row['status'].startswith('mixed_reference_versions'))
        self.assertEqual(row['by_reference_version']['ERA5']['bias'], 1)

    def test_corrupted_keys_masks_units_weights_and_speed_are_rejected(self):
        pairs = build_pairs(*fixture())
        mutations = [lambda d: d.lead_hours.values.__setitem__(1, 0),
                     lambda d: d.wind_pair_valid.values.__setitem__((0,0,0), 0),
                     lambda d: d.forecast_hs.attrs.update(units='cm'),
                     lambda d: d.cell_area_km2.values.__setitem__((0,0), -1),
                     lambda d: d.forecast_wind_speed.values.__setitem__((0,0,0), 999),
                     lambda d: d.wind_reference_version.values.__setitem__(0, 'BAD')]
        for mutation in mutations:
            bad = pairs.copy(deep=True)
            mutation(bad)
            with self.assertRaises(ValueError):
                summarize(bad)


if __name__ == '__main__':
    unittest.main()
