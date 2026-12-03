"""真实图与controls回读：人工标签不由这些程序验证或产生。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import warnings

import numpy as np
from PIL import Image
import xarray as xr

from src.member_b.evaluation_groups_v1 import ROOT, build_evaluation_groups, load_historical_member_evidence
from src.member_b.stage3_handoff_reader import read_json, safe_path
from src.member_b.typhoon_link_reader import load_association
from src.member_d.p4_reference_evidence_v1 import (
    CONTROL_WAVE, CONTROL_WIND, _bundle, _filename, _wind_control, _candidate_tracks, build_evidence,
)
from src.member_d.reference_labels_v1 import make_reference_tasks


class ScientificEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='test-p4-evidence-', dir=ROOT / 'outputs')
        cls.output = Path(cls.temp.name).resolve()
        assert cls.output.is_relative_to((ROOT / 'outputs').resolve())
        cls.addClassCleanup(cls.temp.cleanup)
        cls.catalog = read_json(ROOT / 'outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json')
        cls.association = load_association()
        cls.grouping = build_evaluation_groups(cls.catalog, load_historical_member_evidence(cls.catalog), cls.association.events())
        boundary = read_json(ROOT / 'outputs/member_B_p4_02_work/time_extensions/summary.json')
        with warnings.catch_warnings():
            warnings.filterwarnings('ignore', message='AutoDateLocator was unable')
            cls.result = build_evidence(ROOT, cls.catalog, cls.grouping, cls.association, cls.output, boundary_summary=boundary)

    def test_every_original_catalog_has_a_real_readable_scientific_png(self):
        self.assertEqual(set(self.result['figures']), {event['catalog_id'] for event in self.catalog['events']})
        self.assertEqual(len(self.result['figures']), 36)
        for name in [*self.result['figures'].values(), *self.result['control_figures'].values()]:
            with self.subTest(name=name):
                path = safe_path(self.output, name)
                self.assertGreater(path.stat().st_size, 10000)
                with Image.open(path) as image:
                    self.assertEqual(image.format, 'PNG')
                    self.assertGreater(image.width, 1000)
                    self.assertGreater(image.height, 600)
                    image.verify()

    def test_curves_roundtrip_to_original_mask_and_fixed_event_peak_values(self):
        by_catalog = {event['catalog_id']: event for event in self.catalog['events']}
        for key, record in self.result['figure_records'].items():
            event = by_catalog[key]
            self.assertEqual(record['source_event_id'], event['canonical_source_event_id'])
            self.assertEqual(record['curve_mask_roundtrip'], 'passed')
            self.assertEqual(record['observed_window_utc'], [event['start_utc'], event['end_utc']])
            self.assertAlmostEqual(max(row['wind_peak_ms'] for row in record['curves']), event['wind_peak'])
            self.assertAlmostEqual(max(row['wave_peak_m'] for row in record['curves']), event['wave_peak'])
            self.assertAlmostEqual(max(row['area_km2'] for row in record['curves']), event['maximum_instant_area_km2'], places=6)

    def test_wave_candidate_uses_completed_actual_extended_cube_and_no_causal_claim(self):
        control = next(row for row in self.result['controls'] if row['control_id'] == CONTROL_WAVE)
        self.assertEqual(control['window_utc'], ['2022-09-23T03:00:00Z', '2022-09-24T12:00:00Z'])
        self.assertEqual(len(control['series']), 12)
        self.assertEqual(control['wave_exceedance_cell_times'], 71)
        self.assertAlmostEqual(control['maximum_observed_wave_m'], 3.7436704635620117)
        self.assertEqual(control['status'], 'candidate_observed_not_causally_attributed')
        self.assertFalse(control['eligible_independent_scoring'])

    def test_fixed_point_control_uses_only_development_and_actual_threshold_comparisons(self):
        control = next(row for row in self.result['controls'] if row['control_id'] == CONTROL_WIND)
        self.assertEqual(control['source_case_id'], 'MUIFA202212')
        self.assertEqual(control['window_utc'], ['2022-09-12T21:00:00Z', '2022-09-13T06:00:00Z'])
        self.assertEqual(control['consecutive_samples'], 4)
        self.assertEqual(control['sampled_span_hours'], 9)
        self.assertEqual((control['latitude'], control['longitude']), (27, 125))
        self.assertTrue(all(row['wind_ms'] >= row['wind_P95_ms'] and row['wave_m'] < row['wave_P95_m'] for row in control['series']))
        self.assertFalse(control['eligible_independent_scoring'])

    def test_controls_adapt_directly_to_pending_reference_tasks_without_catalog_ids(self):
        tasks = make_reference_tasks(self.catalog, self.grouping, self.association.events(), controls=self.result['controls'])
        controls = [task for task in tasks if task['task_kind'] == 'development_diagnostic_control']
        self.assertEqual(len(tasks), 38)
        self.assertEqual(len(controls), 2)
        self.assertTrue(all('catalog_id' not in task and not task['eligible_independent_scoring'] for task in controls))
        self.assertTrue(all(task['human_label']['status'] == 'pending' for task in tasks))

    def test_all_source_refs_are_relative_existing_hash_bound_sources_and_no_stage_paths_leak(self):
        self.assertGreater(len(self.result['source_refs']), 60)
        serialized = json.dumps(self.result, ensure_ascii=False, allow_nan=False)
        self.assertNotIn(str(self.output), serialized)
        self.assertNotIn(str(ROOT), serialized)
        from src.member_b.stage3_handoff_reader import digest
        for ref in self.result['source_refs']:
            self.assertFalse(Path(ref['path']).is_absolute())
            self.assertEqual(digest(safe_path(ROOT, ref['path'])), ref['sha256'])
        self.assertFalse(self.result['human_labels_created'])
        self.assertFalse(self.result['independent_scoring_enabled'])

    def test_source_manifest_hash_mismatch_is_rejected_before_using_measurements(self):
        case = self.catalog['cases'][0]
        with self.assertRaisesRegex(ValueError, 'manifest changed'):
            _bundle(ROOT, safe_path(ROOT, case['run_directory']), '0' * 64)

    def test_figures_cannot_escape_output_or_write_to_project_root(self):
        for name in ('../outside', 'name/child', 'D:/outside', 'with space'):
            with self.assertRaises(ValueError):
                _filename(name)
        with self.assertRaisesRegex(ValueError, 'new outputs subtree'):
            build_evidence(ROOT, self.catalog, self.grouping, self.association, ROOT)


class WindControlBoundaryTests(unittest.TestCase):
    def bundle(self, times, joint=None, wind=None, wave=None):
        times = np.asarray(times, dtype='datetime64[h]')
        count = len(times)
        shape = (count, 1, 1)
        coords = {'valid_time': times, 'latitude': [27.0], 'longitude': [125.0]}
        dims = ('valid_time', 'latitude', 'longitude')
        cube = xr.Dataset({name: (dims, np.asarray(values).reshape(shape)) for name, values in {
            'joint_valid': joint or [1] * count, 'u10_speed': wind or [20] * count,
            'hs': wave or [2] * count}.items()}, coords=coords)
        th = xr.Dataset({'wind_threshold_ms': (dims, np.ones(shape) * 10),
                         'hs_threshold_m': (dims, np.ones(shape) * 4)}, coords=coords)
        return {'cube': cube, 'thresholds': th, 'source_refs': []}

    def test_missing_three_hour_step_cannot_be_called_three_consecutive_samples(self):
        bundle = self.bundle(['2020-01-01T00', '2020-01-01T03', '2020-01-01T09'])
        with self.assertRaisesRegex(ValueError, 'No >=3 consecutive'):
            _wind_control(Path('.'), {'CASE': bundle}, [{'case_id': 'CASE', 'role': 'development'}])

    def test_holdout_or_invalid_joint_data_cannot_be_selected_for_control(self):
        bundle = self.bundle(['2020-01-01T00', '2020-01-01T03', '2020-01-01T06'])
        with self.assertRaisesRegex(ValueError, 'No >=3 consecutive'):
            _wind_control(Path('.'), {'CASE': bundle}, [{'case_id': 'CASE', 'role': 'holdout'}])
        invalid = self.bundle(['2020-01-01T00', '2020-01-01T03', '2020-01-01T06'], joint=[1, 0, 1])
        with self.assertRaisesRegex(ValueError, 'No >=3 consecutive'):
            _wind_control(Path('.'), {'CASE': invalid}, [{'case_id': 'CASE', 'role': 'development'}])

    def test_equality_with_wave_p95_is_compound_and_not_wind_only(self):
        bundle = self.bundle(['2020-01-01T00', '2020-01-01T03', '2020-01-01T06'], wave=[4, 4, 4])
        with self.assertRaisesRegex(ValueError, 'No >=3 consecutive'):
            _wind_control(Path('.'), {'CASE': bundle}, [{'case_id': 'CASE', 'role': 'development'}])


class CandidateOverlayTests(unittest.TestCase):
    def test_known_centres_are_shown_but_missing_time_gap_is_not_joined(self):
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots()
        self.addCleanup(plt.close, fig)
        evidence = [{'track_known': True, 'time_utc': f'2020-01-01T{h:02}:00:00Z',
                     'point': {'latitude': 25., 'longitude': 125. + h / 10}} for h in (0, 3, 9)]
        evidence.append({'track_known': False, 'time_utc': '2020-01-01T06:00:00Z', 'point': None})
        records = _candidate_tracks(ax, [{'storm_id': '202001', 'method': 'bounded_interpolation',
                                         'association_status': 'supported', 'node_evidence': evidence}])
        self.assertEqual(records[0]['known_event_time_count'], 3)
        self.assertFalse(records[0]['missing_times_connected'])
        self.assertEqual(len(ax.lines), 1)
        self.assertEqual(list(ax.lines[0].get_xdata()), [125, 125.3])


if __name__ == '__main__':
    unittest.main()
