"""The newly covered southeast must reach decode, diagnostics and point selection."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, Mock
import numpy as np
import xarray as xr
from scripts import indian_rectangle_domain as d
from src.member_b import expanded_forecasts as f
from src.member_b.identify_events import components
from src.member_b.vis_publish import common_context


class IndianRectangleTests(unittest.TestCase):
    def test_unique_seams_and_connected_new_cells(self):
        self.assertEqual(int(d.COVERED.sum()), 125561)
        for longitude in (100,):
            self.assertEqual(int((d.LON == longitude).sum()), 1)
            x = int(np.where(d.LON == longitude)[0][0])
            mask = np.zeros(d.COVERED.shape, bool)
            mask[60, x-1:x+2] = True
            self.assertEqual(len(components(mask)), 1)
        mask = np.zeros(d.COVERED.shape, bool)
        mask[119:122, 60] = True
        self.assertEqual(len(components(mask)), 1)
        self.assertEqual(int(d.ADDED.sum()), 19200)

    def test_new_points_and_context_coverage(self):
        from src.member_c.vis_reader import VisData
        frames = xr.Dataset({'domain_covered': (('latitude', 'longitude'), d.COVERED)},
                            coords={'latitude': d.LAT, 'longitude': d.LON,
                                    'valid_time': np.array(['2026-11-19T00:00'], dtype='datetime64[ns]')})
        reader = object.__new__(VisData)
        reader._load = Mock(return_value={'frames': frames, 'json': {'context.json': {
            'spatial_domain': {'bounds': [20, -60, 280, 60], 'longitude_wrap_center': 190}}}})
        reader._identity = Mock(return_value={})
        for longitude in (20, 60, 99.5, 100, 280):
            self.assertEqual(reader.select_point('test', longitude, 15)['status'], 'selected')
        self.assertEqual(reader.select_point('test', 281, -30)['status'], 'out_of_domain')
        self.assertEqual(reader.select_point('test', 60, 30)['status'], 'selected')
        self.assertEqual(reader.select_point('test', 60, 0)['status'], 'selected')
        self.assertTrue(d.COVERED[120, 0])
        self.assertTrue(d.COVERED[119, 0])
        context = common_context('test', 'forecast', None, '2026111900', 'test', frames, {}, [])
        self.assertEqual(context['grid']['covered_grid_cells'], 125561)
        self.assertEqual(context['spatial_domain']['coverage']['shape'], 'rectangle')

    def test_forecast_retains_new_southeast_and_legacy_values(self):
        cycle = '2026111900'
        times = np.datetime64('2026-11-19T00', 'ns') + np.asarray(f.LEADS).astype('timedelta64[h]')
        with TemporaryDirectory() as tmp:
            old = xr.Dataset(coords={'lead_hours': f.LEADS, 'latitude': np.arange(34., 19.9, -.5),
                                    'longitude': np.arange(118., 132.1, .5), 'valid_time': ('lead_hours', times)})
            for name, value in (('u10', 3), ('v10', 4), ('u10_speed', 5), ('hs', 6)):
                old[name] = (('lead_hours', 'latitude', 'longitude'), np.full((25, 29, 29), value, 'float32'))
            for name in ('wind_valid', 'wave_valid', 'joint_valid'):
                old[name] = (('lead_hours', 'latitude', 'longitude'), np.ones((25, 29, 29), 'uint8'))
            path = Path(tmp) / 'legacy.nc'
            old.to_netcdf(path, engine='h5netcdf')
            source = {'cycle': cycle, 'manifest_sha256': 'test', 'legacy_cube_path': str(path),
                      'fields': [{'path': 'unused', 'param': param, 'step': lead}
                                 for lead in f.LEADS for param in ('10u', '10v', 'swh')]}
            def decode(path, cycle, step, param, latitude, longitude):
                return np.full((len(latitude), len(longitude)), {'10u': 3, '10v': 4, 'swh': 6}[param], 'float32'), {}
            with patch.object(f, 'decode', side_effect=decode):
                cube = f.physical_cube(source, domain=d.DOMAIN, latitude=d.LAT, longitude=d.LON)
            np.testing.assert_array_equal(cube.domain_covered, d.COVERED)
            self.assertTrue(np.isnan(cube.hs.values[:, ~d.COVERED]).all())
            self.assertFalse(cube.joint_valid.values[:, ~d.COVERED].any())
            self.assertTrue(np.isfinite(cube.hs.sel(latitude=15, longitude=65)).all())


if __name__ == '__main__':
    unittest.main()
