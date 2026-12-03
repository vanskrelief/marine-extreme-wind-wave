"""边界诊断的选择范围与时间截断报告反例；不联网，不运行下载器。"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import xarray as xr

from src.member_b import boundary_diagnostics_v1 as boundary


class SelectedRevisionCountsTests(unittest.TestCase):
    def inventory(self):
        return {'temporal_case_count': 4, 'temporal_boundary_event_count': 5,
                'time_extensions': [
                    {'case_id': case, 'events': [{'catalog_id': str(i)} for i in range(count)],
                     'availability': {'status': status}}
                    for case, count, status in (
                        ('BAVI202609', 1, 'blocked_missing_inputs'),
                        ('DOKSURI202305', 1, 'ready_local_sources'),
                        ('MUIFA202212', 1, 'ready_local_sources'),
                        ('NANMADOL202214', 2, 'ready_local_sources'))]}

    def test_single_selected_case_excludes_other_ready_cases_from_counts_and_execution(self):
        original = self.inventory()
        captured = []

        def execute(inventory, output, *, root):
            captured.append(deepcopy(inventory))
            return {'completed_case_count': len(inventory['time_extensions']), 'blocked_case_count': 0}

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(boundary, 'inspect_boundary_inputs', return_value=deepcopy(original)), \
                patch.object(boundary, 'archive_implementation', return_value={'path': 'fixture', 'sha256': 'fixture'}), \
                patch.object(boundary, 'execute_time_extensions', side_effect=execute):
            result = boundary.execute_boundary_revision(root=Path(tmp), case_ids=('DOKSURI202305',))
        selected = captured[0]
        self.assertEqual(selected['original_catalog_temporal_case_count'], 4)
        self.assertEqual(selected['original_catalog_temporal_boundary_event_count'], 5)
        self.assertEqual(selected['temporal_case_count'], 1)
        self.assertEqual(selected['temporal_boundary_event_count'], 1)
        self.assertEqual([row['case_id'] for row in selected['time_extensions']], ['DOKSURI202305'])
        self.assertEqual(result['ready_cases'], ['DOKSURI202305'])
        self.assertEqual(result['summary']['completed_case_count'], 1)
        self.assertEqual(result['summary']['blocked_case_count'], 0)
        self.assertEqual(original['temporal_case_count'], 4)

    def test_selected_blocked_case_does_not_run_an_unselected_ready_case(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(boundary, 'inspect_boundary_inputs', return_value=self.inventory()), \
                patch.object(boundary, 'execute_time_extensions') as execute:
            result = boundary.execute_boundary_revision(root=Path(tmp), case_ids=('BAVI202609',))
            execute.assert_not_called()
            self.assertFalse(result['revision_written'])
            self.assertEqual(result['ready_cases'], [])
            self.assertEqual(result['input_inventory']['temporal_case_count'], 1)
            self.assertEqual(result['input_inventory']['temporal_boundary_event_count'], 1)
            self.assertEqual(list(Path(tmp).iterdir()), [])


class SpatialTimeCensorMetadataTests(unittest.TestCase):
    def test_larger_domain_resolves_spatial_touch_but_preserves_right_time_censor(self):
        """真实执行报告组装：原/新mask相同事件，扩域后远离空间边缘但仍在末时次。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_run, new_run = root/'old/run', root/'new/run'
            times = pd.date_range('2022-09-16T00:00:00', periods=4, freq='3h')
            old_coords = {'valid_time': times, 'latitude': [27., 26.5], 'longitude': [125., 125.5]}
            new_coords = {'valid_time': times, 'latitude': [27.5, 27., 26.5, 26.],
                          'longitude': [124.5, 125., 125.5, 126.]}
            dims = ('valid_time', 'latitude', 'longitude')

            def physical(coords):
                shape = tuple(len(coords[axis]) for axis in dims)
                values = np.full(shape, 2., dtype='float32')
                return xr.Dataset({
                    'u10': (dims, values), 'v10': (dims, values*0),
                    'u10_speed': (dims, values, {'units': 'm/s'}), 'hs': (dims, values, {'units': 'm'}),
                    **{name: (dims, np.ones(shape, dtype='uint8'))
                       for name in ('wind_valid', 'wave_valid', 'joint_valid')}}, coords=coords)

            old_cube, new_cube = physical(old_coords), physical(new_coords)
            old_id, new_id = 'MUIFA202212-C005', 'MUIFA202212-C001'
            old_number = np.zeros((4, 2, 2), dtype='int32')
            old_number[1:] = 1
            new_number = np.zeros((4, 4, 4), dtype='int32')
            new_number[1:, 1:3, 1:3] = 1
            old_mask = xr.Dataset({'event_number': (dims, old_number)}, coords=old_coords,
                                 attrs={'event_number_mapping': json.dumps({1: old_id})})
            new_mask = xr.Dataset({'event_number': (dims, new_number)}, coords=new_coords,
                                 attrs={'event_number_mapping': json.dumps({1: new_id})})

            def save_nc(path, data):
                path.parent.mkdir(parents=True, exist_ok=True)
                data.to_netcdf(path, engine='h5netcdf')

            def save_json(path, data):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(data), encoding='utf-8')

            save_nc(root/'old/cube.nc', old_cube)
            for folder, cube, mask in ((old_run, old_cube, old_mask), (new_run, new_cube, new_mask)):
                save_nc(folder/'region/event_masks.nc', mask)
                threshold = xr.Dataset({name: xr.ones_like(cube.u10_speed, dtype=float)
                                        for name in ('wind_threshold_ms', 'hs_threshold_m')})
                save_nc(folder/'thresholds.nc', threshold)
                save_json(folder/'manifest.json', {})
            save_json(old_run/'config.json', {'input': 'old/cube.nc'})
            event = {'event_id': old_id, 'start_utc': '2022-09-16T03:00:00Z',
                     'end_utc': '2022-09-16T09:00:00Z', 'sampled_span_hours': 6.,
                     'wind_peak': 2., 'wave_peak': 2., 'maximum_instant_area_km2': 11078.,
                     'union_area_km2': 11078., 'spatial_boundary_touched': True,
                     'left_time_censored': False, 'right_time_censored': True}
            save_json(old_run/'region/events.json', [event])
            save_json(new_run/'region/events.json', [{**event, 'event_id': new_id,
                                                      'spatial_boundary_touched': False}])
            save_json(root/'catalog.json', {'cases': [{
                'case_id': 'MUIFA202212', 'run_directory': 'old/run',
                'run_manifest_sha256': boundary.digest(old_run/'manifest.json'),
                'coverage': {'analysis_start_utc': '2022-09-16T00:00:00Z',
                             'analysis_end_utc': '2022-09-16T09:00:00Z'}}],
                'events': [{'catalog_id': 'WWF-fixture', 'source_members': [
                    {'case_id': 'MUIFA202212', 'source_event_id': old_id}]}]})
            baseline = root/('data/processed/era5/climatology_2001_2020/baselines/'
                             'era5clim-2001_2020-3h-0p5-calendar_month-m09-v1-r01/thresholds.nc')
            baseline.parent.mkdir(parents=True, exist_ok=True)
            baseline.write_bytes(b'fixture-only-baseline-not-read-by-mocked-runner')
            availability = {'status': 'ready_complete_reference_and_cases', 'records': []}
            coverage = {'missing_times_utc': {'wind': [], 'wave': []}}
            baseline_result = {'thresholds_published': True,
                               'threshold_ref': boundary.file_ref(baseline, root)}
            with patch.object(boundary, 'CATALOG', 'catalog.json'), \
                    patch.object(boundary, 'SPATIAL_REPRESENTATIVES', ('MUIFA202212',)), \
                    patch.object(boundary, 'spatial_source_availability', return_value=availability), \
                    patch.object(boundary, 'build_spatial_reference', return_value=baseline_result), \
                    patch.object(boundary, 'assess_temporal_coverage', return_value=coverage), \
                    patch.object(boundary, 'build_extended_cube', return_value=(new_cube, {'input': 'old/cube.nc'})), \
                    patch('src.member_b.run_member_b.execute', return_value=new_run), \
                    patch('src.member_b.run_member_b.verify_run', return_value={}):
                report = boundary.execute_spatial_revision(root=root)
            case = report['case_results'][0]
            impact = case['event_impacts'][0]
            self.assertEqual(impact['original_footprint_retention_fraction'], 1.)
            self.assertTrue(impact['before']['right_time_censored'])
            self.assertTrue(impact['after'][0]['right_time_censored'])
            self.assertFalse(impact['after'][0]['left_time_censored'])
            self.assertFalse(impact['still_spatial_boundary_touched'])
            self.assertTrue(impact['still_time_censored'])
            self.assertEqual(impact['remaining_flags'], ['right_time_censored'])
            self.assertEqual(case['original_time_censored_event_count'], 1)
            self.assertEqual(case['still_time_censored_event_count'], 1)
            self.assertEqual(report['still_time_censored_event_count'], 1)
            self.assertTrue(report['temporal_censoring_reported'])
            self.assertFalse(case['full_lifetime_verified'])
            self.assertFalse(report['full_lifetime_verified'])


if __name__ == '__main__':
    unittest.main()
