"""VIS-01 independent scientific acceptance: frozen fixtures and array references."""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
import unittest

import numpy as np
import xarray as xr

from scripts.check_vis_diagnostics import STATE_NAMES, validate_diagnostics
from src.member_b.vis_diagnostics import build_diagnostics

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = json.loads((ROOT / 'outputs/vis_00_baseline/releases/vis-00-20261102-v2/evidence/acceptance_fixtures.json').read_text(encoding='utf-8'))
AXES = ('valid_time', 'latitude', 'longitude')


def cube(wind, wave, wind_threshold=10, wave_threshold=4, times=None, *, u=None, v=None):
    wind, wave = np.array(wind, float), np.array(wave, float)
    if wind.ndim == 1:
        wind, wave = wind[:, None, None], wave[:, None, None]
    nt, ny, nx = wind.shape
    if times is None:
        times = np.datetime64('2026-09-01T00', 'ns') + np.arange(nt) * np.timedelta64(3, 'h')
    else:
        times = np.array([np.datetime64(t.removesuffix('Z'), 'ns') for t in times])
    expand = lambda a: np.broadcast_to(np.asarray(a, float).reshape(-1, 1, 1), wind.shape).copy() if np.asarray(a).ndim == 1 else np.broadcast_to(np.asarray(a, float), wind.shape).copy()
    variables = {'u10': wind.copy() if u is None else expand(u),
                 'v10': np.zeros_like(wind) if v is None else expand(v),
                 'u10_speed': wind, 'hs': wave,
                 'wind_threshold_ms': expand(wind_threshold), 'hs_threshold_m': expand(wave_threshold),
                 'wind_valid': np.isfinite(wind).astype(np.uint8),
                 'wave_valid': np.isfinite(wave).astype(np.uint8)}
    ds = xr.Dataset({k: (AXES, a) for k, a in variables.items()},
                    coords={'valid_time': times, 'latitude': 27 - np.arange(ny) * .5,
                            'longitude': 125 + np.arange(nx) * .5})
    for name in ('u10', 'v10', 'u10_speed', 'wind_threshold_ms'):
        ds[name].attrs['units'] = 'm/s'
    for name in ('hs', 'hs_threshold_m'):
        ds[name].attrs['units'] = 'm'
    return ds


class FrozenPointFixtureTests(unittest.TestCase):
    def test_all_nine_frozen_point_cases(self):
        self.assertEqual(len(FIXTURES['point_cases']), 9)
        for fixture in FIXTURES['point_cases']:
            with self.subTest(case=fixture['id']):
                ds = cube(fixture['wind'], fixture['hs'], fixture['wind_threshold'],
                          fixture['hs_threshold'], fixture['times_utc'])
                before = ds.copy(deep=True)
                result = build_diagnostics(ds, {}, cell_area_km2=np.array([[1.0]]))
                validate_diagnostics(ds, {}, result, cell_area_km2=np.array([[1.0]]))
                xr.testing.assert_identical(ds, before)
                row, expected = result['points']['0:0'], fixture['expected']
                if 'states' in expected:
                    actual = [STATE_NAMES[int(v)] for v in result['frames'].compound_state.values[:, 0, 0]]
                    self.assertEqual(actual, expected['states'])
                if 'months' in expected:
                    self.assertEqual(result['frames'].utc_month.values.tolist(), expected['months'])
                for name in ('n_wind_valid', 'n_wave_valid', 'n_analysis_valid', 'n_unknown',
                             'compound_count', 'compound_fraction'):
                    if name in expected:
                        self.assertEqual(row[name], expected[name])
                for kind in ('wind', 'wave'):
                    for old, new in (('max', 'maximum'), ('mean', 'mean'), ('median', 'median'), ('std', 'std_ddof0')):
                        key = kind + '_' + old
                        if key in expected:
                            value = expected[key]
                            if value == 'sqrt(2/3)':
                                value = math.sqrt(2 / 3)
                            if value is None:
                                self.assertIsNone(row[kind][new])
                            else:
                                self.assertAlmostEqual(row[kind][new], value, places=12)
                    key = kind + '_peak_indices'
                    if key in expected:
                        self.assertEqual(row[kind]['peak_frame_indices'], expected[key])
                if 'segments' in expected:
                    actual = [{k: segment[k] for k in ('start_index', 'end_index', 'n', 'span_hours')}
                              for segment in row['segments']]
                    self.assertEqual(actual, expected['segments'])

    def test_cardinal_vectors_calm_and_missing_component(self):
        cases = FIXTURES['direction_cases']
        ds = cube([x['speed'] for x in cases], np.ones(len(cases)),
                  u=[x['u10'] for x in cases], v=[x['v10'] for x in cases])
        result = build_diagnostics(ds, {}, cell_area_km2=np.array([[1.0]]))
        validate_diagnostics(ds, {}, result)
        for i, case in enumerate(cases):
            for name, expected_name in (('wind_to_deg', 'to'), ('wind_from_deg', 'from')):
                value = result['frames'][name].values[i, 0, 0]
                if case[expected_name] is None:
                    self.assertTrue(np.isnan(value))
                else:
                    self.assertEqual(value, case[expected_name])


class ArrayScopeAndValidityTests(unittest.TestCase):
    def test_three_peak_scopes_ties_overlap_and_area_denominators(self):
        ds = cube([[[20, 15], [8, 20]], [[9, 10], [20, 4]], [[20, 6], [2, 20]]],
                  [[[1, 9], [7, 3]], [[4, 2], [7, 5]], [[3, 9], [4, 2]]], 8, 3)
        ds['analysis_valid'] = (AXES, np.ones((3, 2, 2), dtype=np.uint8))
        ds.analysis_valid.values[2] = 0
        ds.hs.values[0, 0, 1] = np.nan
        area = np.array([[1., 2.], [3., 4.]])
        a = np.zeros((3, 2, 2), bool)
        a[:, 0, 0] = True
        b = a.copy()
        b[:, 1, 0] = True
        masks = {'family-A': a, 'family-B': b}
        source_before, masks_before = ds.copy(deep=True), copy.deepcopy(masks)
        result = build_diagnostics(ds, masks, cell_area_km2=area)
        validate_diagnostics(ds, masks, result, cell_area_km2=area)
        xr.testing.assert_identical(ds, source_before)
        for key in masks:
            np.testing.assert_array_equal(masks[key], masks_before[key])
        self.assertEqual(result['regional_series'][0]['formal_event_union_area_km2'], 4)
        self.assertEqual(result['regional_series'][0]['active_event_family_count'], 2)
        self.assertEqual(result['regional_series'][2]['analysis_area_km2'], 0)
        self.assertIsNone(result['regional_series'][2]['joint_exceedance_fraction'])
        self.assertGreater(result['regional_series'][2]['formal_event_union_area_km2'], 0)
        self.assertEqual(result['summary']['domain']['wave_peak']['value'], 9)
        self.assertEqual(result['summary']['events']['family-A']['wave_peak']['value'], 4)
        self.assertEqual(result['points']['0:0']['wave']['maximum'], 4)

    def test_all_missing_zero_denominator_and_single_variable_validity(self):
        ds = cube([np.nan, np.nan, np.nan], [np.nan, np.nan, np.nan])
        result = build_diagnostics(ds, {}, cell_area_km2=np.array([[2.]]))
        validate_diagnostics(ds, {}, result)
        point = result['points']['0:0']
        for kind in ('wind', 'wave'):
            self.assertIsNone(point[kind]['maximum'])
            self.assertEqual(point[kind]['peak_frame_indices'], [])
        self.assertIsNone(point['compound_fraction'])
        self.assertEqual(point['n_unknown'], 3)
        self.assertEqual(result['membership'].sizes['event'], 0)

    def test_provider_flags_invalid_thresholds_and_published_support(self):
        ds = cube([10.] * 6, [4.] * 6)
        ds.wind_valid.values[0, 0, 0] = 0
        ds.wave_valid.values[1, 0, 0] = 2  # only the canonical value 1 means valid
        ds.hs.values[2, 0, 0] = -1
        ds.wind_threshold_ms.values[3, 0, 0] = 0
        ds.hs_threshold_m.values[4, 0, 0] = -1
        ds['analysis_valid'] = (AXES, np.ones((6, 1, 1), np.uint8))
        ds.analysis_valid.values[5, 0, 0] = 0
        result = build_diagnostics(ds, {}, cell_area_km2=np.array([[1.]]))
        validate_diagnostics(ds, {}, result)
        self.assertEqual(result['points']['0:0']['n_analysis_valid'], 0)
        self.assertIsNone(result['points']['0:0']['compound_fraction'])
        self.assertEqual(result['points']['0:0']['wind']['n_valid'], 5)
        self.assertEqual(result['points']['0:0']['wave']['n_valid'], 4)

    def test_individual_threshold_and_analysis_support_never_expand(self):
        ds = cube([10.] * 5, [4.] * 5)
        for name in ('wind_threshold_valid', 'wave_threshold_valid', 'wind_analysis_valid', 'wave_analysis_valid'):
            ds[name] = (AXES, np.ones((5, 1, 1), np.uint8))
        for i, name in enumerate(('wind_threshold_valid', 'wave_threshold_valid', 'wind_analysis_valid', 'wave_analysis_valid')):
            ds[name].values[i, 0, 0] = 0
        result = build_diagnostics(ds, {}, cell_area_km2=np.array([[1.]]))
        validate_diagnostics(ds, {}, result)
        self.assertEqual(result['points']['0:0']['n_analysis_valid'], 1)
        self.assertEqual(result['points']['0:0']['compound_count'], 1)

    def test_exact_storage_precision_ties_and_noncompound_segment_break(self):
        ds = cube([10, 10.00000001, 10, 9, 10, 10, 10], [4] * 7)
        result = build_diagnostics(ds, {}, cell_area_km2=np.array([[1.]]))
        validate_diagnostics(ds, {}, result)
        point = result['points']['0:0']
        self.assertEqual(point['wind']['peak_frame_indices'], [1])
        self.assertEqual([(r['start_index'], r['end_index']) for r in point['segments']], [(0, 2), (4, 6)])

    def test_three_nodes_with_gap_do_not_form_one_segment(self):
        ds = cube([10] * 4, [4] * 4,
                  times=['2026-09-01T00:00:00Z', '2026-09-01T03:00:00Z',
                         '2026-09-01T09:00:00Z', '2026-09-01T12:00:00Z'])
        result = build_diagnostics(ds, {}, cell_area_km2=np.array([[1.]]))
        validate_diagnostics(ds, {}, result)
        self.assertEqual(result['points']['0:0']['segments'], [])
        self.assertEqual([r['n'] for r in result['points']['0:0']['rejected_short_runs']], [2, 2])

    def test_inconsistent_wind_components_are_rejected(self):
        ds = cube([10, 10], [4, 4])
        ds.u10.values[0, 0, 0] = 8
        with self.assertRaises(ValueError):
            build_diagnostics(ds, {}, cell_area_km2=np.array([[1.]]))

    def test_independent_validator_rejects_wrong_scientific_output(self):
        ds = cube([10, 11, 12], [4, 5, 6])
        result = build_diagnostics(ds, {}, cell_area_km2=np.array([[1.]]))
        result['points']['0:0']['wind']['mean'] = 99
        with self.assertRaises(AssertionError):
            validate_diagnostics(ds, {}, result)

    def test_duplicate_times_and_invalid_area_are_rejected(self):
        ds = cube([10, 10], [4, 4])
        duplicate = ds.assign_coords(valid_time=[ds.valid_time.values[0]] * 2)
        with self.assertRaises(ValueError):
            build_diagnostics(duplicate, {}, cell_area_km2=np.array([[1.]]))
        for area in (np.array([[0.]]), np.array([[np.nan]]), np.array([[1., 2.]])):
            with self.subTest(area=area):
                with self.assertRaises(ValueError):
                    build_diagnostics(ds, {}, cell_area_km2=area)


if __name__ == '__main__':
    unittest.main()
