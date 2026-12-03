"""来源ULP差不等于空间影响；原P95边界、NaN、partial和dtype的独立反例。"""
from copy import deepcopy
import json
from pathlib import Path
import unittest

import numpy as np

from src.member_d.p4_spatial_source_comparison_v1 import build_comparison, compare_field, compare_threshold_effects, fixed_mask_peak_comparison


class SpatialSourceComparisonTests(unittest.TestCase):
    def fields(self, hs=np.float32(1)):
        shape = (1, 1, 1)
        return {'u10_speed': np.full(shape, 20, dtype=np.float32), 'hs': np.full(shape, hs, dtype=np.float32),
                'wind_valid': np.ones(shape, dtype=np.uint8), 'wave_valid': np.ones(shape, dtype=np.uint8),
                'joint_valid': np.ones(shape, dtype=np.uint8)}

    def thresholds(self, wave=0.5):
        return {'wind_threshold_ms': np.full((1, 1, 1), 10, dtype=np.float64),
                'hs_threshold_m': np.full((1, 1, 1), wave, dtype=np.float64)}

    def test_one_float32_ulp_without_P95_flip_still_fails_exact_guard(self):
        old = self.fields()
        new = deepcopy(old)
        new['hs'][0, 0, 0] = np.nextafter(np.float32(1), np.float32(2))
        mask = np.ones((1, 1, 1), dtype=bool)
        comparison = compare_field(old['hs'], new['hs'], published_mask=mask)
        effects = compare_threshold_effects(old, new, self.thresholds(), published_mask=mask)
        self.assertFalse(comparison['exact_guard_passed'])
        self.assertEqual(comparison['float32_ulp']['maximum_ulp_distance'], 1)
        self.assertEqual(comparison['different_values_inside_original_published_event_mask'], 1)
        self.assertEqual(effects['wave_exceedance']['flip_count'], 0)
        self.assertEqual(effects['joint_core']['flip_count'], 0)

    def test_one_float32_ulp_exactly_at_P95_can_flip_core(self):
        old = self.fields()
        new = deepcopy(old)
        new['hs'][0, 0, 0] = np.nextafter(np.float32(1), np.float32(0))
        mask = np.ones((1, 1, 1), dtype=bool)
        comparison = compare_field(old['hs'], new['hs'], published_mask=mask)
        effects = compare_threshold_effects(old, new, self.thresholds(wave=1), published_mask=mask)
        self.assertEqual(comparison['float32_ulp']['maximum_ulp_distance'], 1)
        self.assertEqual(effects['wave_exceedance']['true_to_false_count'], 1)
        self.assertEqual(effects['joint_core']['flip_count_inside_original_published_event_mask'], 1)
        self.assertFalse(effects['joint_core']['all_original_event_cells_still_joint_exceed'])

    def test_nan_position_difference_changes_validity_and_is_json_safe(self):
        old = self.fields()
        new = deepcopy(old)
        new['hs'][0, 0, 0] = np.nan
        new['wave_valid'][0, 0, 0] = 0
        new['joint_valid'][0, 0, 0] = 0
        mask = np.ones((1, 1, 1), dtype=bool)
        comparison = compare_field(old['hs'], new['hs'], published_mask=mask)
        self.assertEqual(comparison['nan_position_difference_count'], 1)
        self.assertEqual(comparison['finite_validity_difference_count'], 1)
        self.assertEqual(comparison['float32_ulp']['finite_changed_sample_count'], 0)
        effects = compare_threshold_effects(old, new, self.thresholds(), published_mask=mask)
        self.assertEqual(effects['joint_core']['flip_count'], 1)
        json.dumps({'comparison': comparison, 'effects': effects}, allow_nan=False)

    def test_same_values_with_different_dtype_are_not_exact_source_equivalence(self):
        old = np.ones((2,), dtype=np.float32)
        comparison = compare_field(old, old.astype(np.float64))
        self.assertTrue(comparison['values_exactly_identical_equal_nan'])
        self.assertFalse(comparison['dtype_identical'])
        self.assertFalse(comparison['exact_guard_passed'])
        self.assertFalse(comparison['float32_ulp']['applicable'])

    def test_wind_only_source_is_partial_and_never_makes_a_joint_result(self):
        old = self.fields()
        new = {name: value for name, value in old.items() if name in ('u10_speed', 'wind_valid')}
        effects = compare_threshold_effects(old, new, self.thresholds(), published_mask=np.zeros((1, 1, 1), dtype=bool))
        self.assertEqual(effects['status'], 'partial_source_replacement_control')
        self.assertIsNone(effects['wave_exceedance'])
        self.assertIsNone(effects['joint_core'])

    def test_equal_nan_positions_and_negative_float32_adjacent_values(self):
        left = np.array([np.nan, -1, 0], dtype=np.float32)
        right = np.array([np.nan, np.nextafter(np.float32(-1), np.float32(-2)), -0.0], dtype=np.float32)
        comparison = compare_field(left, right)
        self.assertEqual(comparison['nan_position_difference_count'], 0)
        self.assertEqual(comparison['finite_different_value_count'], 1)
        self.assertEqual(comparison['float32_ulp']['maximum_ulp_distance'], 1)

    def test_fixed_mask_peaks_ignore_higher_values_outside_original_event(self):
        old = np.array([[[1, 99]]], dtype=np.float32)
        new = np.array([[[np.nextafter(np.float32(1), np.float32(2)), 999]]], dtype=np.float32)
        mask = np.array([[[True, False]]])
        coordinates = {'times_utc': ['2024-09-01T00:00:00Z'], 'latitudes': [25.0], 'longitudes': [125.0, 125.5]}
        result = fixed_mask_peak_comparison(old, new, mask, coordinates)
        self.assertEqual(result['old']['value'], 1)
        self.assertEqual(result['new_source_on_old_mask']['value'], float(new[0, 0, 0]))
        self.assertNotEqual(result['new_source_on_old_mask']['value'], 999)
        self.assertEqual(result['old']['first_maximum_coordinate']['longitude'], 125)
        self.assertFalse(result['spatial_impact_inferred'])

    def test_real_two_cases_keep_exact_guard_failed_without_any_core_or_peak_flip(self):
        root = Path(__file__).resolve().parents[1]
        raw = root / 'data/raw/era5/p4_02_boundary/spatial_buffer/cases/2024/09/wave/era5_202409_wave.nc'
        if not raw.is_file():
            self.skipTest('verified spatial representative inputs are local large artifacts')
        report, _ = build_comparison(root)
        self.assertEqual(report['status'], 'complete_source_comparison')
        self.assertEqual(report['summary']['verified_case_source_files'], 4)
        self.assertFalse(report['summary']['exact_guard_passed'])
        self.assertEqual(report['summary']['joint_core_flip_count'], 0)
        cases = {case['case_id']: case for case in report['case_results']}
        self.assertEqual(cases['MUIFA202212']['field_comparisons']['hs']['different_value_count'], 24)
        self.assertEqual(cases['BEBINCA202413']['field_comparisons']['hs']['different_values_inside_original_published_event_mask'], 2)
        for case in cases.values():
            self.assertFalse(case['spatial_impact_verified'])
            self.assertFalse(case['exact_guard_passed'])
            self.assertEqual(case['field_comparisons']['hs']['nan_position_difference_count'], 0)
            for event in case['original_event_impacts']:
                for peak in event['fixed_original_mask_peaks'].values():
                    self.assertTrue(peak['peak_value_identical'])
        json.dumps(report, allow_nan=False)


if __name__ == '__main__':
    unittest.main()
