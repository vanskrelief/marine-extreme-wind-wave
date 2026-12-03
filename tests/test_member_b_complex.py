"""成员B复杂追踪回归样例；硬编码人工期望，不充当D成员独立验收。"""
from pathlib import Path
import json
import tempfile
import unittest

import numpy as np
import pandas as pd
import xarray as xr

from src.member_b.run_member_b import ROOT, execute


def masked_cube(masks):
    """将人工布尔图直接变成风浪共同超阈格点。"""
    masks = np.asarray(masks, dtype=bool)
    nt, ny, nx = masks.shape
    dims = ('valid_time', 'latitude', 'longitude')
    coords = dict(
        valid_time=pd.date_range('2026-07-01', periods=nt, freq='3h'),
        latitude=np.arange(ny - 1, -1, -1) * .5,
        longitude=np.arange(nx) * .5,
    )
    wind = np.where(masks, 20.0, 0.0)
    wave = np.where(masks, 5.0, 0.0)
    valid = np.ones_like(wind, dtype=np.int8)
    ds = xr.Dataset(dict(
        u10_speed=(dims, wind), hs=(dims, wave),
        wind_valid=(dims, valid), wave_valid=(dims, valid), joint_valid=(dims, valid),
    ), coords=coords)
    ds.u10_speed.attrs['units'] = 'm/s'
    ds.hs.attrs['units'] = 'm'
    return ds


class ComplexTrackingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_masks(self, masks, case_id):
        ds = masked_cube(masks)
        cube = self.root / f'{case_id}.nc'
        ds.to_netcdf(cube, engine='h5netcdf')
        track = self.root / f'{case_id}-track.csv'
        pd.DataFrame(dict(
            valid_time_utc=pd.DatetimeIndex(ds.valid_time.values),
            latitude=1.0, longitude=1.0, storm_id='TEST',
        )).to_csv(track, index=False)
        overrides = dict(
            input=str(cube), track_input=str(track), case_id=case_id,
            storm_id='TEST', source_status='hand-built complex tracking fixture',
            point_latitude=1.0, point_longitude=1.0,
        )
        return execute(output_root=self.root / 'runs', overrides=overrides)

    def test_nonoverlap_translation_uses_fallback_and_enters_review_queue(self):
        masks = np.zeros((3, 3, 6), dtype=bool)
        masks[0, 0:2, 0:2] = True
        masks[1, 0:2, 2:4] = True
        masks[2, 0:2, 4:6] = True
        run = self.run_masks(masks, 'MOVE')
        edges = pd.read_csv(run / 'region/edges.csv')
        queue = pd.read_csv(run / 'region/review_queue.csv')
        events = json.loads((run / 'region/events.json').read_text(encoding='utf-8'))
        self.assertEqual(edges.method.tolist(), ['fallback', 'fallback'])
        self.assertEqual(len(events), 1)
        self.assertEqual(len(queue), 2)
        self.assertTrue(queue.review_reasons.eq('fallback_connection').all())
        self.assertTrue(queue.review_status.eq('not_reviewed').all())

    def test_merge_then_split_keeps_all_four_ambiguous_edges(self):
        masks = np.zeros((3, 3, 7), dtype=bool)
        masks[0, 0:2, 0:2] = True
        masks[0, 0:2, 5:7] = True
        masks[1, 0:2, 0:7] = True
        masks[2, 0:2, 0:2] = True
        masks[2, 0:2, 5:7] = True
        run = self.run_masks(masks, 'CROSS')
        nodes = pd.read_csv(run / 'region/nodes.csv')
        edges = pd.read_csv(run / 'region/edges.csv')
        queue = pd.read_csv(run / 'region/review_queue.csv')
        events = json.loads((run / 'region/events.json').read_text(encoding='utf-8'))
        self.assertEqual(len(nodes), 5)
        self.assertEqual(len(edges), 4)
        self.assertEqual(len(events), 1)
        middle = nodes.loc[nodes.t.eq(1)].iloc[0]
        self.assertEqual((int(middle.indegree), int(middle.outdegree)), (2, 2))
        self.assertEqual(int(events[0]['merge_nodes']), 1)
        self.assertEqual(int(events[0]['split_nodes']), 1)
        self.assertEqual(len(queue), 4)
        self.assertEqual(queue.review_id.nunique(), 4)
        self.assertEqual(queue.review_reasons.str.contains('merge_branch').sum(), 2)
        self.assertEqual(queue.review_reasons.str.contains('split_branch').sum(), 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
