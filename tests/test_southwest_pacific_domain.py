"""Southern geometry must preserve old values, mask gaps and connect the equator."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock
import numpy as np
import xarray as xr

from scripts import southwest_pacific_domain as d
from src.member_b import expanded_forecasts as f
from src.member_b.identify_events import components
from src.member_b.run_expanded_forecast_pilot import adapt_pilot


class SouthernDomainTests(unittest.TestCase):
    def test_map_selection_rejects_uncovered_southeast(self):
        from src.member_c.vis_reader import VisData
        reader = object.__new__(VisData)
        frames = xr.Dataset({'domain_covered': (('latitude', 'longitude'), d.COVERED)},
                            coords={'latitude': d.LAT, 'longitude': d.LON})
        reader._load = Mock(return_value={'frames': frames, 'json': {'context.json': {
            'spatial_domain': {'bounds': [100, -60, 280, 60], 'longitude_wrap_center': 190}}}})
        reader._identity = Mock(return_value={})
        self.assertEqual(reader.select_point('test', 170, -15)['status'], 'selected')
        self.assertEqual(reader.select_point('test', 220, -15)['status'], 'out_of_domain')

    def test_equator_unique_connected_and_uncovered_quadrant_excluded(self):
        self.assertEqual(int((d.LAT == 0).sum()), 1)
        self.assertEqual(int(d.COVERED.sum()), 63001)
        mask = np.zeros(d.COVERED.shape, bool)
        mask[119:122, 100] = True
        self.assertEqual(len(components(mask & d.COVERED)), 1)
        mask[121:, 200] = True
        self.assertEqual(sum(len(x) for x in components(mask & d.COVERED)), 3)

    def test_full_forecast_preserves_north_masks_gap_and_adapts_southern_latitudes(self):
        cycle = '2026102906'
        init = np.datetime64('2026-10-29T06:00:00', 'ns')
        times = init + np.asarray(f.LEADS).astype('timedelta64[h]')
        with TemporaryDirectory() as tmp:
            old = xr.Dataset(coords={'lead_hours': f.LEADS, 'latitude': np.arange(34., 19.9, -.5),
                                    'longitude': np.arange(118., 132.1, .5),
                                    'valid_time': ('lead_hours', times)})
            shape = (25, 29, 29)
            for name, value in (('u10', 3), ('v10', 4), ('hs', 6), ('u10_speed', 5)):
                old[name] = (('lead_hours', 'latitude', 'longitude'), np.full(shape, value, 'float32'))
            for name in ('wind_valid', 'wave_valid', 'joint_valid'):
                old[name] = (('lead_hours', 'latitude', 'longitude'), np.ones(shape, 'uint8'))
            path = Path(tmp) / 'legacy.nc'
            old.to_netcdf(path, engine='h5netcdf')
            source = {'cycle': cycle, 'manifest_sha256': 'test', 'legacy_cube_path': str(path),
                      'fields': [{'path': 'unused', 'param': param, 'step': lead}
                                 for lead in f.LEADS for param in ('10u', '10v', 'swh')]}
            def decoded(path, cycle, step, param, latitude, longitude):
                return np.full((len(latitude), len(longitude)), {'10u': 3, '10v': 4, 'swh': 6}[param], 'float32'), {}
            with patch.object(f, 'decode', side_effect=decoded):
                cube = f.physical_cube(source, domain=d.DOMAIN, latitude=d.LAT, longitude=d.LON)
            self.assertEqual(cube.sizes['latitude'], 241)
            self.assertTrue(np.isnan(cube.hs.values[:, ~d.COVERED]).all())
            self.assertEqual(int(cube.joint_valid.values[:, ~d.COVERED].sum()), 0)
            self.assertTrue(np.isfinite(cube.hs.sel(latitude=-15, longitude=170)).all())
            record = {**source, 'valid_time_start_utc': '2026-10-29T06:00:00Z',
                      'valid_time_end_utc': '2026-11-01T06:00:00Z', 'cube_path': 'test', 'cube_sha256': 'test'}
            adapted, _ = adapt_pilot(cube, record, domain=d.DOMAIN, latitude=d.LAT, longitude=d.LON)
            self.assertIn('domain_covered', adapted)
            np.testing.assert_array_equal(adapted.latitude, d.LAT)


if __name__ == '__main__':
    unittest.main()
