"""单轮预报真实回归和人工边界夹具；不以这些夹具替代科学验收。"""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from src.member_b.forecast_adapter import ROOT, read_json, load_forecast_cycle
from src.member_b.forecast_events import identify, select_track, utc
from src.member_b.verify_forecast_events import verify_result
from src.member_b import run_stage3_single_cycle as runner


class ForecastEventsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ds, cls.metadata = load_forecast_cycle('2026092606')
        cls.contract = read_json(ROOT / 'config/member_b_stage3_contract_v1.json')
        cls.record = cls.metadata['input_record']
        package_dir = (ROOT / cls.contract['input_package']['path']).parent
        cls.points = read_json(package_dir / 'operational_track_points.json')

    def fixture(self, core):
        ds = self.ds.copy(deep=True)
        for name in ('wind_valid', 'wave_valid', 'joint_valid', 'wind_threshold_valid', 'wave_threshold_valid',
                     'wind_analysis_valid', 'wave_analysis_valid', 'analysis_valid'):
            ds[name].values[:] = 1
        ds.wind_threshold_ms.values[:] = 10
        ds.hs_threshold_m.values[:] = 4
        ds.u10_speed.values[:] = np.where(core, 20., 1.)
        ds.u10.values[:] = ds.u10_speed.values
        ds.v10.values[:] = 0
        ds.hs.values[:] = np.where(core, 8., .1)
        # 该夹具为内存测试，未写入正式适配结果。
        ds['analysis_status'].values[:] = 'available'
        return ds

    def mask(self):
        return np.zeros(self.ds.u10_speed.shape, dtype=bool)

    def run_fixture(self, ds, points=None):
        result = identify(ds, self.contract, self.record, points or [], 'test-run')
        verify_result(ds, result['masks'], result, self.contract)
        return result

    def test_real_single_cycle_regression_and_independent_checks(self):
        r = identify(self.ds, self.contract, self.record, self.points, 'real-test')
        check = verify_result(self.ds, r['masks'], r, self.contract)
        self.assertEqual((check['event_count'], check['node_count'], check['edge_count']), (1, 15, 14))
        e = r['events'][0]
        self.assertEqual(e['sampled_span_hours'], 42)
        self.assertAlmostEqual(e['wind_peak']['value'], 38.60617926116653)
        self.assertAlmostEqual(e['wave_peak']['value'], 8.620376769453287)
        self.assertAlmostEqual(e['maximum_instant_area_km2'], 66301.83943962803, places=5)
        self.assertEqual(e['association_status'], 'unknown')
        self.assertIsNone(e['storm_id'])
        self.assertEqual(e['association_evidence']['known_event_times'], 3)
        self.assertEqual(e['association_evidence']['max_associated_path_nodes'], 1)

    def test_no_exceedance_returns_valid_empty_collections(self):
        r = self.run_fixture(self.fixture(self.mask()))
        self.assertEqual(r['events'], [])
        self.assertEqual(r['nodes'], [])
        self.assertEqual(r['geojson']['features'], [])

    def test_all_unknown_is_not_no_exceedance(self):
        ds = self.fixture(self.mask())
        for key in ('u10', 'v10', 'u10_speed', 'hs', 'wind_threshold_ms', 'hs_threshold_m'):
            ds[key].values[:] = np.nan
        for key in ('wind_valid', 'wave_valid', 'joint_valid', 'wind_analysis_valid', 'wave_analysis_valid', 'analysis_valid'):
            ds[key].values[:] = 0
        ds.analysis_status.values[:] = 'no_joint_valid_forecast'
        r = self.run_fixture(ds)
        self.assertEqual(r['events'], [])
        self.assertEqual(r['summary']['analysis_status_counts'], {'no_joint_valid_forecast': 25})

    def test_four_connectivity_and_small_components(self):
        mask = self.mask()
        mask[:3, 10:12, 10:12] = True
        mask[:3, 12, 12] = True  # 仅对角接触，不合并进4格点对象。
        r = self.run_fixture(self.fixture(mask))
        self.assertEqual(len(r['events']), 1)
        self.assertEqual(r['summary']['rejected_small_components'], 3)
        self.assertTrue(all(n['cell_count'] == 4 for n in r['nodes']))

    def test_two_frames_are_not_six_hour_event(self):
        mask = self.mask()
        mask[:2, 10:12, 10:12] = True
        r = self.run_fixture(self.fixture(mask))
        self.assertEqual(len(r['nodes']), 2)
        self.assertEqual(r['events'], [])

    def test_unknown_time_splits_events_and_marks_censoring(self):
        mask = self.mask()
        mask[:7, 10:12, 10:12] = True
        ds = self.fixture(mask)
        ds.hs_threshold_m.values[3] = np.nan
        for key in ('wave_analysis_valid', 'analysis_valid'):
            ds[key].values[3] = 0
        r = self.run_fixture(ds)
        self.assertEqual(len(r['events']), 2)
        self.assertEqual([e['sampled_span_hours'] for e in r['events']], [6, 6])
        self.assertIn('next_support_unknown', r['events'][0]['boundary_flags'])
        self.assertIn('previous_support_unknown', r['events'][1]['boundary_flags'])
        self.assertTrue(all(r['nodes'][e['target']-1]['t'] - r['nodes'][e['source']-1]['t'] == 1 for e in r['edges']))

    def test_threshold_gap_boundary_preserves_original_joint_mask(self):
        mask = self.mask()
        mask[:3, 10:12, 10:12] = True
        ds = self.fixture(mask)
        ds.hs_threshold_m.values[:3, 10, 12] = np.nan
        ds.wave_analysis_valid.values[:3, 10, 12] = 0
        ds.analysis_valid.values[:3, 10, 12] = 0
        r = self.run_fixture(ds)
        self.assertIn('threshold_gap_boundary_touched', r['events'][0]['boundary_flags'])
        self.assertTrue((r['masks'].joint_valid.values[:3, 10, 12] == 1).all())

    def test_single_wind_exceedance_is_retained_without_joint_event(self):
        ds = self.fixture(self.mask())
        ds.u10_speed.values[:3, 10:12, 10:12] = 20
        r = self.run_fixture(ds)
        self.assertEqual(int(r['masks'].wind_exceedance.sum()), 12)
        self.assertEqual(int(r['masks'].joint_exceedance.sum()), 0)
        self.assertEqual(r['events'], [])

    def test_split_merge_family_edges_and_review_queue(self):
        mask = self.mask()
        mask[0, 10:12, 10:12] = True
        mask[0, 10:12, 15:17] = True
        mask[1, 10:12, 10:17] = True
        mask[2, 10:12, 10:12] = True
        mask[2, 10:12, 15:17] = True
        r = self.run_fixture(self.fixture(mask))
        self.assertEqual((len(r['events']), len(r['nodes']), len(r['edges'])), (1, 5, 4))
        self.assertEqual((r['events'][0]['split_nodes'], r['events'][0]['merge_nodes']), (1, 1))
        self.assertEqual(len(r['review_queue']), 4)

    def test_fallback_translation_enters_review(self):
        mask = self.mask()
        for t in range(3): mask[t, 10:12, 10+2*t:12+2*t] = True
        r = self.run_fixture(self.fixture(mask))
        self.assertEqual([e['method'] for e in r['edges']], ['fallback', 'fallback'])
        self.assertEqual(len(r['review_queue']), 2)

    def test_tied_peaks_keep_all_times_and_choose_earliest(self):
        mask = self.mask()
        mask[:3, 10:12, 10:12] = True
        r = self.run_fixture(self.fixture(mask))
        peak = r['events'][0]['wind_peak']
        self.assertEqual(len(peak['tied_grid_indices']), 12)
        self.assertEqual(peak['times_utc'], [utc(t) for t in self.ds.valid_time.values[:3]])
        self.assertEqual(peak['time_utc'], utc(self.ds.valid_time.values[0]))

    def test_exact_track_association_requires_consecutive_points(self):
        mask = self.mask()
        mask[:3, 10:12, 10:12] = True
        ds = self.fixture(mask)
        template = next(p for p in self.points if p['bulletin_id'] == self.record['track_bulletin_id'])
        points = [{**template, 'valid_time_utc': utc(t), 'latitude_deg_n': 28.5, 'longitude_deg_e': 123.5} for t in ds.valid_time.values[:3]]
        r = self.run_fixture(ds, points)
        self.assertEqual(r['events'][0]['association_status'], 'associated')
        self.assertEqual(r['events'][0]['storm_id'], '202626')
        sparse = self.run_fixture(ds, [points[0], points[2]])
        self.assertEqual(sparse['events'][0]['association_status'], 'unknown')

    def test_other_bulletins_not_spliced_and_duplicate_points_rejected(self):
        selected = [p for p in self.points if p['bulletin_id'] == self.record['track_bulletin_id']]
        exact = select_track(self.points, self.record, self.ds.valid_time.values)
        self.assertEqual(sum(p['point'] is not None for p in exact), 5)
        with self.assertRaises(ValueError):
            select_track(selected + [selected[0]], self.record, self.ds.valid_time.values)
        with self.assertRaises(ValueError):
            select_track([{**selected[0], 'point_kind': 'best_track'}], self.record, self.ds.valid_time.values)

    def test_independent_verification_rejects_tampered_peak(self):
        r = identify(self.ds, self.contract, self.record, self.points, 'test')
        r['events'][0]['wave_peak']['value'] += 1
        with self.assertRaises(ValueError):
            verify_result(self.ds, r['masks'], r, self.contract)

    def test_failed_run_keeps_previous_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            pointer = Path(tmp) / 'latest.json'
            pointer.write_text('previous', encoding='utf-8')
            with patch.object(runner, 'identify', side_effect=ValueError('injected')):
                with self.assertRaises(ValueError): runner.publish(tmp)
            self.assertEqual(pointer.read_text(), 'previous')


if __name__ == '__main__':
    unittest.main()
