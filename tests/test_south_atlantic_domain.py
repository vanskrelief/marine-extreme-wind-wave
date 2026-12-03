"""Regression checks for the final southern gap and full-band metadata."""
import unittest
from unittest.mock import Mock
import numpy as np
import xarray as xr
from scripts import south_atlantic_domain as d, north_atlantic_domain as old
from src.member_b.vis_publish import common_context
from src.member_b.identify_events import components
from src.member_c.vis_reader import VisData
from src.member_b.typhoon_association_v2 import associate_events


class SouthAtlanticTests(unittest.TestCase):
    def test_exact_coverage_and_three_shared_boundaries(self):
        self.assertEqual(int(d.ADDED.sum()), 23880)
        self.assertEqual(int(d.COVERED.sum()), 173520)
        np.testing.assert_array_equal(d.ADDED, ~old.COVERED)
        self.assertFalse(d.ADDED[d.LAT == 0].any())
        self.assertFalse(d.ADDED[:, np.isin(d.LON, [20, 280])].any())
        self.assertEqual(len(np.unique(d.LON % 360)), 720)

    def test_context_and_new_point_aliases(self):
        ds = xr.Dataset({'domain_covered': (('latitude', 'longitude'), d.COVERED)},
                        coords={'latitude': d.LAT, 'longitude': d.LON,
                                'valid_time': np.array(['2026-11-21'], dtype='datetime64[ns]')})
        ctx = common_context('t', 'forecast', None, '2026112100', 't', ds, {}, [])
        self.assertEqual(ctx['grid']['covered_grid_cells'], 173520)
        self.assertEqual(ctx['spatial_domain']['coverage']['shape'], 'complete_longitude_60s_60n')
        reader = object.__new__(VisData)
        reader._load = Mock(return_value={'frames': ds, 'json': {'context.json': ctx}})
        reader._identity = Mock(return_value={})
        for lat in (-.5, -30, -60, 0, 60):
            for lon in (-30, 330, 0, 360, 380, 20):
                self.assertEqual(reader.select_point('t', lon, lat)['status'], 'selected')
        for lat in (-60.5, 60.5):
            self.assertEqual(reader.select_point('t', -30, lat)['status'], 'out_of_domain')

    def test_southern_greenwich_and_both_seams_connect(self):
        for cols in ([0, 719], [39, 40, 41], [559, 560, 561]):
            mask = np.zeros((4, 720), bool)
            mask[1:3, cols] = True
            self.assertEqual(len(components(mask, periodic_longitude=True)), 1)

    def test_missing_tracks_produce_unknown_association(self):
        result = associate_events([{'event_id': 'e', 'node_ids': ['n']}],
                                  [{'node_id': 'n', 'event_id': 'e', 'time_utc': '2012-10-20T00:00:00Z', 'cells': [0]}],
                                  [], np.array([0.]), np.array([0.]), np.ones((1, 1)), [], method='source_times_only')
        self.assertEqual(result['events'][0]['association_status'], 'unknown')
        self.assertEqual(result['events'][0]['supported_storm_ids'], [])


if __name__ == '__main__':
    unittest.main()
