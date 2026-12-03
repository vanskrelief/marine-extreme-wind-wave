"""Regression checks for polar coverage and exact-pole spherical geometry."""
import unittest
from unittest.mock import patch

import numpy as np
import xarray as xr
from shapely.geometry import shape

from scripts import polar_g1_g2_domain as domain
from scripts import polar_global_domain as global_domain
from src.member_b import expanded_forecasts as forecast
from src.member_b.forecast_events import cell_areas
from src.member_b.identify_events import R
from src.member_b.run_expanded_forecast_pilot import EVENT_CONTRACT, analyse
from src.member_b.vis_publish import common_context, read
from src.member_c.vis_reader import VisData


class PolarForecastBackendTests(unittest.TestCase):
    def test_published_forecast_geometry_handles_partial_and_complete_polar_coverage(self):
        cycle = '2026111900'
        legacy = xr.Dataset(coords={
            'lead_hours': [0], 'latitude': [34.], 'longitude': [118.],
            'valid_time': ('lead_hours', np.array(['2026-11-19T00'], dtype='datetime64[ns]')),
        })
        dimensions = ('lead_hours', 'latitude', 'longitude')
        for name, value in (('u10', 3), ('v10', 4), ('u10_speed', 5), ('hs', 6)):
            legacy[name] = (dimensions, np.full((1, 1, 1), value, 'float32'))
        for name in ('wind_valid', 'wave_valid', 'joint_valid'):
            legacy[name] = (dimensions, np.ones((1, 1, 1), 'uint8'))

        source = {
            'cycle': cycle, 'manifest_sha256': 'test', 'legacy_cube_path': 'unused',
            'fields': [{'path': 'unused', 'param': param, 'step': 0}
                       for param in ('10u', '10v', 'swh')],
        }

        def decode(path, cycle, step, param, latitude, longitude):
            value = {'10u': 3, '10v': 4, 'swh': 6}[param]
            return np.full((len(latitude), len(longitude)), value, 'float32'), {}

        with (patch.object(forecast, 'LEADS', [0]), patch.object(forecast, 'decode', side_effect=decode),
              patch.object(forecast.xr, 'open_dataset', return_value=legacy)):
            cube = forecast.physical_cube(source, domain=domain.DOMAIN,
                                          latitude=domain.LAT, longitude=domain.LON)
            global_cube = forecast.physical_cube(source, domain=global_domain.DOMAIN,
                                                 latitude=global_domain.LAT, longitude=global_domain.LON)
        np.testing.assert_array_equal(cube.domain_covered, domain.COVERED)
        self.assertTrue(np.isfinite(cube.hs.sel(latitude=89.5, longitude=239.5)).all())
        self.assertTrue(np.isnan(cube.u10.sel(latitude=-89.5, longitude=240.)).all())
        self.assertEqual(cube.joint_valid.sel(latitude=-89.5, longitude=240.).item(), 0)
        self.assertTrue(np.isfinite(cube.hs.sel(latitude=-60., longitude=240.)).all())
        context = common_context('test', 'forecast', None, cycle, 'test',
                                 cube.swap_dims({'lead_hours': 'valid_time'}), {}, [])
        self.assertEqual(context['spatial_domain']['bounds'], [0., -90., 360., 90.])
        self.assertEqual(context['grid']['covered_grid_cells'], 231120)
        np.testing.assert_array_equal(global_cube.domain_covered, global_domain.COVERED)
        global_frames = global_cube.swap_dims({'lead_hours': 'valid_time'})
        global_context = common_context('test', 'forecast', None, cycle, 'test', global_frames, {}, [])
        spatial = global_context['spatial_domain']
        self.assertEqual(spatial['coverage'], global_domain.describe())
        self.assertEqual(spatial['bounds'], [0., -90., 360., 90.])
        self.assertTrue(spatial['periodic_longitude'])
        self.assertEqual(global_context['grid']['covered_grid_cells'], 259920)
        reader = VisData.__new__(VisData)
        bundle = {'frames': global_frames, 'json': {'context.json': global_context}}
        with (patch.object(reader, '_load', return_value=bundle),
              patch.object(reader, '_identity', return_value={})):
            for click, sampled in (((240., -90.), (240., -90.)), ((359.5, 90.), (359.5, 90.)),
                                   ((360., 90.), (0., 90.)), ((-.1, -89.5), (0., -89.5))):
                with self.subTest(click=click):
                    selection = reader.select_point('test', *click)
                    self.assertEqual(selection['status'], 'selected')
                    self.assertEqual(selection['sample_coordinates'], dict(zip(('longitude', 'latitude'), sampled)))
                    self.assertEqual(global_frames.hs.sel(longitude=sampled[0], latitude=sampled[1]).item(), 6.)

    def test_pole_area_and_footprints_pass_independent_event_verification(self):
        lead = np.array([0, 3, 6])
        init = np.datetime64('2026-11-25T00', 'ns')
        ds = xr.Dataset(coords={
            'valid_time': init + lead.astype('timedelta64[h]'),
            'lead_hours': ('valid_time', lead), 'latitude': domain.LAT, 'longitude': domain.LON,
        }, attrs={'cycle_id': '2026112500'})
        dims = ('valid_time', 'latitude', 'longitude')
        support = np.broadcast_to(domain.COVERED, (3, *domain.COVERED.shape))
        physical = np.where(support, 1., np.nan).astype('float32')
        for rows in (slice(0, 2), slice(-2, None)):
            physical[:, rows, 239:241] = 10.
        for name in ('u10', 'u10_speed', 'hs'):
            ds[name] = (dims, physical)
        ds['v10'] = (dims, np.where(support, 0., np.nan).astype('float32'))
        for name in ('wind_valid', 'wave_valid', 'joint_valid'):
            ds[name] = (dims, support.astype('uint8'))
        ds['domain_covered'] = (('latitude', 'longitude'), domain.COVERED.astype('uint8'))
        base = xr.Dataset(coords={'month': [11], 'latitude': domain.LAT, 'longitude': domain.LON}, attrs={
            'baseline_id': 'polar-test', 'source': 'fixture', 'reference_start': '2001-01-01',
            'reference_end': '2020-12-31', 'seasonality': 'calendar_month', 'quantile': .95,
            'sample_interval_hours': 3, 'variable_statistic': 'instantaneous',
            'wind_variable': 'u10_speed', 'wave_variable': 'hs', 'is_demo': 0,
        })
        threshold = np.where(domain.COVERED[None], 5., np.nan).astype('float32')
        for name, unit in (('wind_threshold_ms', 'm/s'), ('hs_threshold_m', 'm')):
            base[name] = (('month', 'latitude', 'longitude'), threshold, {'units': unit})
        record = {'source_id': 'test', 'cycle_id': '2026112500', 'cube_path': 'test.nc', 'cube_sha256': 'example'}
        result, coverage, validation = analyse(
            ds, record, read(EVENT_CONTRACT), [(base, {'path': 'base.nc', 'sha256': 'example'})], 'test',
        )
        area, _, _ = cell_areas(ds)
        self.assertTrue((area[[0, -1]] > 0).all())
        np.testing.assert_allclose(area.sum(), 4 * np.pi * R**2, rtol=1e-12)
        self.assertEqual(validation['event_count'], 2)
        self.assertEqual(coverage[0]['covered_domain_cells'], 231120)
        for feature in result['geojson']['features']:
            _, south, _, north = shape(feature['geometry']).bounds
            self.assertGreaterEqual(south, -90.)
            self.assertLessEqual(north, 90.)


if __name__ == '__main__':
    unittest.main()
