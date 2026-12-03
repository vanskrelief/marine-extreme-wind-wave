"""P4-02 精确覆盖、缺资料阻断和原事件时空掩膜匹配。"""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import xarray as xr

from src.member_b.boundary_diagnostics_v1 import (
    DOMAIN, ROOT, assess_temporal_coverage, build_extended_cube, cds_requests,
    compare_event_masks, file_ref, grid_contains, inspect_boundary_inputs, write_new_json,
    archive_implementation, baseline_overlap_report, combine_monthly_baselines,
    execute_boundary_revision, monthly_sample_statistics, spatial_source_availability, verified_boundary_sources,
)


def record(kind, times=(), months=(), path=None):
    return {'kind': kind, 'times_utc': list(times), 'months': list(months), 'path': path or kind,
            'sha256': 'fixture', 'area_north_west_south_east': DOMAIN,
            'latitude': np.arange(20, 34.25, .5).tolist(), 'longitude': np.arange(118, 132.25, .5).tolist()}


class BoundaryInputTests(unittest.TestCase):
    def test_min_max_range_does_not_hide_missing_source_times(self):
        times = ['2022-09-01T00:00:00Z', '2022-09-01T03:00:00Z', '2022-09-01T06:00:00Z']
        sources = [record('wind', [times[0], times[2]]), record('wave', times)]
        result = assess_temporal_coverage(times, sources, [record('baseline', months=[9])])
        self.assertEqual(result['status'], 'blocked_missing_inputs')
        self.assertEqual(result['missing_times_utc']['wind'], [times[1]])
        self.assertFalse(result['substitution_allowed'])

    def test_baseline_missing_month_is_not_case_quantile_or_zero_filled(self):
        times = ['2023-08-01T00:00:00Z']
        result = assess_temporal_coverage(times, [record('wind', times), record('wave', times)],
                                           [record('baseline', months=[7])])
        self.assertEqual(result['status'], 'blocked_missing_inputs')
        self.assertEqual(result['missing_baseline_months'], [8])
        self.assertEqual(result['baseline_sources'], [])

    def test_coordinate_hole_cannot_be_satisfied_by_same_bounding_box(self):
        baseline = record('baseline', months=[9])
        baseline['latitude'].remove(27.0)
        self.assertFalse(grid_contains(baseline, DOMAIN))
        sources = [record('wind', ['2022-09-01T00:00:00Z']), record('wave', ['2022-09-01T00:00:00Z'])]
        result = assess_temporal_coverage(['2022-09-01T00:00:00Z'], sources, [baseline])
        self.assertEqual(result['missing_baseline_months'], [9])

    def test_exact_CDS_request_separates_wind_wave_and_retains_native_grids(self):
        times = pd.date_range('2026-07-06', periods=16, freq='3h')
        requests = cds_requests(times, DOMAIN, purpose='BAVI_temporal_extension')
        self.assertEqual(len(requests), 2)
        self.assertEqual([row['kind'] for row in requests], ['wind', 'wave'])
        for row in requests:
            self.assertEqual(row['status'], 'prepared_not_submitted')
            self.assertEqual(row['request']['year'], ['2026'])
            self.assertEqual(row['request']['month'], ['07'])
            self.assertEqual(row['request']['day'], ['06', '07'])
            self.assertEqual(len(row['request']['time']), 8)
            self.assertEqual(row['request']['area'], DOMAIN)
            self.assertNotIn('grid', row['request'])
            self.assertEqual(len(row['required_times_utc']), 16)
        self.assertEqual(requests[0]['native_grid_degrees'], .25)
        self.assertEqual(requests[1]['native_grid_degrees'], .5)

    def test_new_json_outputs_are_immutable_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'new.json'
            write_new_json(path, {'value': 1})
            original = path.read_bytes()
            write_new_json(path, {'value': 1})
            self.assertEqual(path.read_bytes(), original)
            with self.assertRaisesRegex(ValueError, 'immutable'):
                write_new_json(path, {'value': 2})


class EventMaskMatchTests(unittest.TestCase):
    def masks(self):
        times = pd.date_range('2022-09-14', periods=2, freq='3h')
        old = np.zeros((2, 2, 2), dtype='int32')
        old[:, 0, 0] = 5
        before = xr.Dataset({'event_number': (('valid_time', 'latitude', 'longitude'), old)},
            coords={'valid_time': times, 'latitude': [27, 26.5], 'longitude': [125, 125.5]},
            attrs={'event_number_mapping': json.dumps({5: 'OLD-C005'})})
        new = old.copy()
        new[new == 5] = 2
        new[:, 1, 1] = 2
        after = xr.Dataset({'event_number': (before.event_number.dims, new)}, coords=before.coords,
            attrs={'event_number_mapping': json.dumps({2: 'EXTENDED-C002'})})
        return before, after

    def test_match_uses_cells_not_sequence_numbers(self):
        before, after = self.masks()
        result = compare_event_masks(before, after, 'OLD-C005')
        self.assertEqual(result['matched_extended_event_ids'], ['EXTENDED-C002'])
        self.assertEqual(result['original_footprint_cell_times'], 2)
        self.assertEqual(result['retained_original_cell_times'], 2)
        self.assertEqual(result['original_footprint_retention_fraction'], 1)

    def test_lost_cells_are_explicit_and_absent_source_event_is_rejected(self):
        before, after = self.masks()
        after.event_number.values[0, 0, 0] = 0
        result = compare_event_masks(before, after, 'OLD-C005')
        self.assertEqual(result['original_footprint_retention_fraction'], .5)
        with self.assertRaisesRegex(ValueError, 'absent'):
            compare_event_masks(before, after, 'MISSING')


class ExtendedCubeTests(unittest.TestCase):
    def test_missing_raw_frame_is_rejected_before_zero_fill_or_interpolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            coords = {'valid_time': pd.date_range('2022-09-14', periods=4, freq='3h'),
                      'latitude': [27, 26.5], 'longitude': [125, 125.5]}
            dims = ('valid_time', 'latitude', 'longitude')
            full = np.ones((4, 2, 2), dtype='float32')
            wind = xr.Dataset({'u10': (dims, full), 'v10': (dims, full)}, coords=coords).isel(valid_time=slice(0, 3))
            wave = xr.Dataset({'swh': (dims, full)}, coords=coords)
            old_coords = {**coords, 'valid_time': coords['valid_time'][1:3]}
            old = xr.Dataset({'u10': (dims, full[1:3]), 'v10': (dims, full[1:3]),
                'u10_speed': (dims, np.hypot(full[1:3], full[1:3]), {'units': 'm/s'}),
                'hs': (dims, full[1:3], {'units': 'm'}), 'wind_valid': (dims, full[1:3].astype('uint8')),
                'wave_valid': (dims, full[1:3].astype('uint8')), 'joint_valid': (dims, full[1:3].astype('uint8'))}, coords=old_coords)
            for path, ds in (('raw/wind.nc', wind), ('raw/wave.nc', wave), ('old/case.nc', old)):
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                ds.to_netcdf(target, engine='h5netcdf')
            write_new_json(root / 'run/config.json', {'input': 'old/case.nc'})
            requirement = {'source_run_directory': 'run', 'requested_start_utc': '2022-09-14T00:00:00Z',
                'requested_end_utc': '2022-09-14T09:00:00Z', 'availability': {'raw_sources': [
                    {**file_ref(root / 'raw/wind.nc', root), 'kind': 'wind'},
                    {**file_ref(root / 'raw/wave.nc', root), 'kind': 'wave'}]}}
            with self.assertRaisesRegex(ValueError, 'missing or duplicate exact source times'):
                build_extended_cube(requirement, root=root)


class LocalBoundaryRegressionTests(unittest.TestCase):
    def test_current_source_inventory_reports_ready_and_blocked_honestly(self):
        inventory = inspect_boundary_inputs()
        self.assertEqual(inventory['temporal_boundary_event_count'], 5)
        cases = {row['case_id']: row for row in inventory['time_extensions']}
        self.assertEqual({case_id for case_id, row in cases.items() if row['availability']['status'] == 'ready_local_sources'},
                         {'MUIFA202212', 'NANMADOL202214'})
        self.assertEqual(cases['BAVI202609']['missing_raw_requests'][0]['request']['day'], ['06', '07'])
        self.assertEqual(cases['DOKSURI202305']['missing_raw_requests'][0]['request']['day'], ['01', '02'])
        self.assertEqual(cases['DOKSURI202305']['availability']['missing_baseline_months'], [])
        self.assertTrue(any(8 in row['months'] for row in cases['DOKSURI202305']['availability']['baseline_sources']))
        spatial = inventory['spatial']
        self.assertEqual(spatial['required_area_north_west_south_east'], [36, 116, 18, 134])
        self.assertEqual(spatial['spatial_boundary_event_count'], 31)
        self.assertEqual(spatial['request_count'], 44)
        self.assertFalse(spatial['spatial_impact_verified'])
        self.assertEqual(len(inventory['baseline_inventory']), 6)
        self.assertTrue(all(row['sizes']['latitude'] == row['sizes']['longitude'] == 29 for row in inventory['baseline_inventory']))

    def test_actual_extension_snapshot_has_all_event_impacts_and_exact_overlap_checks(self):
        summary = ROOT / 'outputs/member_B_p4_02_work/time_extensions/summary.json'
        if not summary.is_file():
            self.skipTest('actual boundary diagnostic snapshot has not been produced')
        result = json.loads(summary.read_text(encoding='utf-8'))
        self.assertEqual(result['completed_case_count'], 2)
        self.assertEqual(result['blocked_case_count'], 2)
        self.assertEqual(len(result['temporal_event_impacts']), 5)
        verified = [row for row in result['temporal_event_impacts'] if row['boundary_influence_verified']]
        self.assertEqual(len(verified), 3)
        for event in verified:
            self.assertEqual(event['original_footprint_retention_fraction'], 1)
            self.assertTrue(all(event['original_window_checks'][key] for key in
                                ('physical_values_identical', 'threshold_values_identical', 'core_mask_identical')))
            self.assertFalse(event['still_time_censored'])
            self.assertIn('spatial_boundary_touched', event['remaining_flags'])


class RevisionInputTests(unittest.TestCase):
    def test_new_download_requires_verified_matching_metadata_and_file_bytes(self):
        from src.member_a.download_p4_02_boundary import request_hash
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'data/raw/era5/p4_02_boundary/time_extensions/FIXTURE/wind/raw.nc'
            request = {'year': ['2026'], 'month': ['07'], 'day': ['06'], 'time': ['00:00', '03:00'],
                       'area': [27, 125, 26.5, 125.5], 'variable': ['10m_u_component_of_wind', '10m_v_component_of_wind']}
            values = np.ones((2, 3, 3), dtype='float32')
            source = xr.Dataset({name: (('valid_time', 'latitude', 'longitude'), values, {'units': 'm s**-1'})
                                 for name in ('u10', 'v10')}, coords={'valid_time': pd.date_range('2026-07-06', periods=2, freq='3h'),
                                 'latitude': [27, 26.75, 26.5], 'longitude': [125, 125.25, 125.5]})
            path.parent.mkdir(parents=True)
            source.to_netcdf(path, engine='h5netcdf')
            write_new_json(path.parent / 'request.json', {'request': request, 'kind': 'wind', 'native_grid_degrees': .25,
                'target': path.relative_to(root).as_posix(), 'request_sha256': request_hash(request)})
            write_new_json(path.parent / 'download_status.json', {'status': 'verified', 'sha256': file_ref(path, root)['sha256']})
            records, diagnostics = verified_boundary_sources(root)
            self.assertEqual(len(records), 1)
            self.assertEqual(diagnostics, [])
            self.assertTrue(records[0]['verified_boundary_source'])
            path.write_bytes(path.read_bytes() + b'changed')
            records, diagnostics = verified_boundary_sources(root)
            self.assertEqual(records, [])
            self.assertEqual(diagnostics[0]['reason'], 'boundary_download_not_verified')

    def test_overlapping_raw_files_do_not_duplicate_exact_times(self):
        times = ['2022-09-01T00:00:00Z', '2022-09-01T03:00:00Z']
        sources = [record('wind', times, path='original'), record('wind', times, path='replica'), record('wave', times)]
        result = assess_temporal_coverage(times, sources, [record('baseline', months=[9])])
        wind_refs = [row for row in result['raw_sources'] if row['kind'] == 'wind']
        self.assertEqual(len(wind_refs), 1)
        self.assertEqual(wind_refs[0]['selected_times_utc'], times)

    def test_directional_revision_policy_keeps_untriggered_side_fixed(self):
        inventory = inspect_boundary_inputs(revision_policy=True)
        cases = {row['case_id']: row for row in inventory['time_extensions']}
        bavi, doksuri = cases['BAVI202609'], cases['DOKSURI202305']
        self.assertEqual(bavi['requested_end_utc'], bavi['old_end_utc'])
        self.assertEqual(doksuri['requested_start_utc'], doksuri['old_start_utc'])
        self.assertIn('revision_directional', bavi['window_policy'])

    def test_missing_new_sources_do_not_create_a_revision(self):
        inventory = {'time_extensions': [{'case_id': 'BAVI202609', 'availability': {'status': 'blocked_missing_inputs'}}]}
        with tempfile.TemporaryDirectory() as tmp, \
                patch('src.member_b.boundary_diagnostics_v1.inspect_boundary_inputs', return_value=inventory):
            result = execute_boundary_revision(root=Path(tmp))
            self.assertEqual(result['status'], 'waiting_for_verified_inputs')
            self.assertFalse(result['revision_written'])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_month_concat_preserves_each_original_threshold_and_rejects_grid_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            refs = []
            for month in (7, 8):
                ds = xr.Dataset({'wind_threshold_ms': (('month', 'latitude', 'longitude'), np.full((1, 2, 2), month, dtype=float)),
                                 'hs_threshold_m': (('month', 'latitude', 'longitude'), np.full((1, 2, 2), month/2))},
                                coords={'month': [month], 'latitude': [27, 26.5], 'longitude': [125, 125.5]},
                                attrs={'baseline_id': f'm{month}'})
                path = root / f'm{month}.nc'
                ds.to_netcdf(path, engine='h5netcdf')
                refs.append(file_ref(path, root))
            target = combine_monthly_baselines(refs, [7, 8], root / 'new/thresholds.nc', root=root)
            with xr.open_dataset(target, engine='h5netcdf') as ds:
                np.testing.assert_equal(ds.wind_threshold_ms.sel(month=7), np.full((2, 2), 7))
                np.testing.assert_equal(ds.wind_threshold_ms.sel(month=8), np.full((2, 2), 8))
            with xr.open_dataset(root / 'm8.nc', engine='h5netcdf') as opened:
                changed = opened.load().assign_coords(latitude=[27, 26])
            changed.to_netcdf(root / 'bad.nc', engine='h5netcdf')
            with self.assertRaisesRegex(ValueError, 'grids differ'):
                combine_monthly_baselines([refs[0], file_ref(root / 'bad.nc', root)], [7, 8], root / 'bad-output.nc', root=root)

    def test_initial_and_new_implementation_archives_preserve_exact_bytes(self):
        summary = json.loads((ROOT / 'outputs/member_B_p4_02_work/time_extensions/summary.json').read_text(encoding='utf8'))
        initial = ROOT / 'outputs/p4_02_audit/evidence/implementation/boundary_diagnostics_v1_initial.py'
        self.assertEqual(file_ref(initial, ROOT)['sha256'], summary['input_inventory']['source_code_ref']['sha256'])
        with tempfile.TemporaryDirectory() as tmp:
            ref = archive_implementation(Path(tmp) / 'revision', root=Path(tmp))
            self.assertEqual((Path(tmp) / ref['path']).read_bytes(), (ROOT / 'src/member_b/boundary_diagnostics_v1.py').read_bytes())


class SpatialReferenceTests(unittest.TestCase):
    def test_same_old_grid_threshold_change_stops_spatial_assessment(self):
        original = xr.Dataset({'wind_threshold_ms': (('month', 'latitude', 'longitude'), np.ones((1, 2, 2))),
                               'hs_threshold_m': (('month', 'latitude', 'longitude'), np.ones((1, 2, 2)))},
                              coords={'month': [9], 'latitude': [27, 26.5], 'longitude': [125, 125.5]})
        expanded = original.copy(deep=True)
        expanded.wind_threshold_ms.values[0, 0, 0] += .001
        result = baseline_overlap_report(original, expanded)
        self.assertEqual(result['status'], 'blocked_old_domain_P95_changed')
        self.assertEqual(result['fields']['wind_threshold_ms']['mismatched_cells'], 1)
        self.assertFalse(result['old_baseline_overwritten'])
        self.assertEqual(baseline_overlap_report(original, original)['status'], 'passed_exact_old_domain')

    def test_reference_stats_use_twenty_year_linear_quantile_and_retain_missingness(self):
        arrays = [np.array([[[year, np.nan]], [[year+.5, np.nan]]]) for year in range(20)]
        q95, q99, count, years = monthly_sample_statistics(arrays, times_per_year=2)
        expected = np.array([value for year in range(20) for value in (year, year+.5)])
        self.assertAlmostEqual(q95[0, 0], np.quantile(expected, .95, method='linear'))
        self.assertAlmostEqual(q99[0, 0], np.quantile(expected, .99, method='linear'))
        self.assertEqual(count.tolist(), [[40, 0]])
        self.assertEqual(years.tolist(), [[20, 0]])
        self.assertTrue(np.isnan(q95[0, 1]))
        with self.assertRaisesRegex(ValueError, 'twenty complete'):
            monthly_sample_statistics(arrays[:-1], times_per_year=2)

    def test_missing_full_spatial_reference_returns_blocked_without_P95_substitution(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = spatial_source_availability(Path(tmp))
            self.assertEqual(result['status'], 'waiting_for_verified_inputs')
            self.assertEqual(result['required_file_count'], 44)
            self.assertEqual(len(result['missing']), 44)
            self.assertFalse(result['P95_substitution_allowed'])
            self.assertEqual(list(Path(tmp).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
