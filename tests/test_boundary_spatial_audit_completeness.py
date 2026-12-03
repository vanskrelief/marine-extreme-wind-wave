"""空间审计范围反例：漏案、漏事件、改变窗口/网格不能获得审计通过。"""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import xarray as xr

from scripts import audit_p4_02_boundary_revision as audit


def fixtures(root):
    times = pd.date_range('2022-09-10', periods=4, freq='3h')
    old_cube = xr.Dataset(coords={'valid_time': times, 'latitude': [34., 33.5], 'longitude': [118., 118.5]})
    new_cube = xr.Dataset(coords={'valid_time': times, 'latitude': np.arange(36., 17.75, -.5),
                                 'longitude': np.arange(116., 134.25, .5)})
    case_ids = audit.SPATIAL_CASE_IDS
    catalog = {'cases': [{'case_id': name, 'role': 'development', 'run_directory': 'old/'+name,
                          'run_manifest_sha256': 'fixture'} for name in case_ids]}
    cases = [{'case_id': name, 'role': 'development', 'run_directory': 'new/'+name,
              'event_impacts': [{'source_event_id': name+'-C001'}],
              'original_time_censored_event_count': 0, 'still_time_censored_event_count': 0,
              'full_lifetime_verified': False, 'temporal_censoring_reported': True} for name in case_ids]
    summary = {'status': 'completed_two_development_spatial_representatives',
               'case_results': cases, 'baseline': {'thresholds_published': True,
                   'sample_refs': [], 'threshold_ref': {'path': 'threshold.nc', 'sha256': 'fixture'},
                   'old_baseline_ref': {'path': 'old-threshold.nc', 'sha256': 'fixture'}},
               'original_time_censored_event_count': 0, 'still_time_censored_event_count': 0,
               'full_lifetime_verified': False, 'temporal_censoring_reported': True}
    runs = {}
    for name in case_ids:
        for kind, cube in (('old', old_cube), ('new', new_cube)):
            runs[kind+'/'+name] = {'cube': cube.copy(deep=True), 'folder': root/kind/name,
                                 'events': {name+'-C001': {'spatial_boundary_touched': True},
                                            name+'-C002': {'spatial_boundary_touched': False}}}
    return summary, catalog, runs


class SpatialAuditScopeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path.cwd()/'unused-synthetic-audit-root'
        self.summary, self.catalog, self.runs = fixtures(self.root)
        self.case = self.summary['case_results'][0]
        self.old = self.runs['old/'+self.case['case_id']]
        self.new = self.runs['new/'+self.case['case_id']]

    def test_empty_missing_and_duplicate_cases_are_rejected(self):
        for cases, reason in (([], 'both frozen'), (self.summary['case_results'][:1], 'both frozen'),
                              ([self.case, self.case], 'duplicate')):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                audit.validate_spatial_cases({**self.summary, 'case_results': cases}, self.catalog)

    def test_holdout_case_cannot_be_relabelled_development(self):
        altered = deepcopy(self.catalog)
        altered['cases'][0]['role'] = 'holdout'
        with self.assertRaisesRegex(ValueError, 'development'):
            audit.validate_spatial_cases(self.summary, altered)

    def test_blocked_case_cannot_be_skipped_inside_a_completed_spatial_report(self):
        summary = deepcopy(self.summary)
        summary['case_results'][0]['status'] = 'blocked_missing_inputs'
        with self.assertRaisesRegex(ValueError, 'not complete'):
            audit.validate_spatial_cases(summary, self.catalog)

    def test_missing_duplicate_and_extraneous_source_impacts_are_rejected(self):
        for rows, reason in (([], 'cover all'), ([*self.case['event_impacts']]*2, 'duplicate'),
                             ([{'source_event_id': self.case['case_id']+'-C002'}], 'cover all')):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                audit.validate_spatial_run_scope({**self.case, 'event_impacts': rows}, self.old, self.new)

    def test_expanding_or_shifting_time_window_is_rejected(self):
        times = self.new['cube'].valid_time.values
        for changed in (pd.date_range(times[0], periods=5, freq='3h'), times+np.timedelta64(3, 'h')):
            new = {**self.new, 'cube': xr.Dataset(coords={'valid_time': changed,
                   'latitude': self.new['cube'].latitude, 'longitude': self.new['cube'].longitude})}
            with self.subTest(times=list(changed)), self.assertRaisesRegex(ValueError, 'time window'):
                audit.validate_spatial_run_scope(self.case, self.old, new)

    def test_wrong_grid_size_and_same_size_shifted_coordinates_are_rejected(self):
        for changed in (self.new['cube'].isel(longitude=slice(None, -1)),
                        self.new['cube'].assign_coords(longitude=self.new['cube'].longitude+.5)):
            with self.subTest(shape=dict(changed.sizes)), self.assertRaisesRegex(ValueError, '37x37'):
                audit.validate_spatial_run_scope(self.case, self.old, {**self.new, 'cube': changed})

    def test_correct_scope_reports_complete_boundary_set_and_fixed_grid(self):
        audit.validate_spatial_cases(self.summary, self.catalog)
        result = audit.validate_spatial_run_scope(self.case, self.old, self.new)
        self.assertTrue(result['all_expected_impacts_present_once'])
        self.assertEqual(result['reported_source_boundary_event_count'], 1)
        self.assertTrue(result['original_time_window_exact'])
        self.assertEqual(result['target_grid_shape'], [37, 37])

    def test_audit_summary_really_calls_scope_checks_before_numeric_checks(self):
        """模拟文件边界，保留真实范围验证与其在审计入口中的调用。"""
        def read(path):
            return self.summary if Path(path).name == 'summary.json' else self.catalog

        def load(root, folder, expected_manifest_sha=None):
            return self.runs[folder]

        def impact(old, new, record, issues):
            return {'source_event_id': record['source_event_id'], 'still_time_censored': False,
                    'before_recomputed': {'left_time_censored': False, 'right_time_censored': False}}

        with patch.object(audit, 'read_json', side_effect=read), \
                patch.object(audit, 'ref', return_value={'path': 'fixture', 'sha256': 'fixture'}), \
                patch.object(audit, 'check_ref', return_value=self.root/'catalog.json'), \
                patch.object(audit, 'load_run', side_effect=load), \
                patch.object(audit, 'original_domain_audit', return_value={'exact': True}) as numeric, \
                patch.object(audit, 'monthly_threshold_audit', return_value={'exact': True}), \
                patch.object(audit, 'audit_impact', side_effect=impact), \
                patch.object(audit, 'validate_spatial_cases', wraps=audit.validate_spatial_cases) as whole, \
                patch.object(audit, 'validate_spatial_run_scope', wraps=audit.validate_spatial_run_scope) as scope:
            result = audit.audit_summary('summary.json', root=self.root)
            self.assertEqual(result['status'], 'passed')
            self.assertEqual(whole.call_count, 1)
            self.assertEqual(scope.call_count, 2)
            self.assertEqual(numeric.call_count, 2)
            self.assertTrue(all(c['spatial_scope_checks']['all_expected_impacts_present_once'] for c in result['cases']))
            self.runs['new/'+self.case['case_id']]['cube'] = self.new['cube'].isel(valid_time=slice(0, -1))
            numeric.reset_mock()
            with self.assertRaisesRegex(ValueError, 'time window'):
                audit.audit_summary('summary.json', root=self.root)
            numeric.assert_not_called()


if __name__ == '__main__':
    unittest.main()
