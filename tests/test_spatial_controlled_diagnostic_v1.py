"""A/B资料刷新与B/C域外变化不能混算；精确裁域、20年分位和多对多身份映射。"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import xarray as xr

from src.member_b.spatial_controlled_diagnostic_v1 import (
    CASES, CATALOG, BASELINE, DETECTION_CODE, SCHEMA,
    _assert_arm_identities, _validate_original_case_sources, canonical_id, digest, json_bytes,
    assert_current_source_identity, assert_exact_crop, baseline_from_year_arrays, execute,
    map_event_families, record_source_refs, reference, validate_ready_scope, verify_release)


def masks(values, mapping, longitudes=None):
    values = np.asarray(values, dtype=np.int32)
    import json
    return xr.Dataset({'event_number': (('valid_time', 'latitude', 'longitude'), values)},
        coords={'valid_time': np.arange(values.shape[0]).astype('timedelta64[h]')*3 + np.datetime64('2024-09-01'),
                'latitude': np.arange(values.shape[1]), 'longitude': np.arange(values.shape[2]) if longitudes is None else longitudes},
        attrs={'event_number_mapping': json.dumps(mapping)})


def scope_fixture(root):
    cases = [{'case_id': case_id, 'role': 'development', 'run_directory': 'A/'+case_id,
              'run_id': case_id+'-frozen', 'run_manifest_sha256': 'frozen',
              'coverage': {'expected_times': 64 if year == 2022 else 72}}
             for case_id, year in CASES.items()]
    catalog = root/CATALOG
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(json_bytes({'cases': cases}))
    records = []
    for year in (*range(2001, 2021), 2022, 2024):
        for kind in ('wind', 'wave'):
            family, step = ('reference' if year <= 2020 else 'cases'), (.25 if kind == 'wind' else .5)
            latitude, longitude = np.arange(36, 18-step/2, -step), np.arange(116, 134+step/2, step)
            records.append({'path': f'data/raw/era5/p4_02_boundary/spatial_buffer/{family}/{year}/09/{kind}/era5_{year}09_{kind}.nc',
                'kind': kind, 'latitude': latitude.tolist(), 'longitude': longitude.tolist(),
                'sizes': {'valid_time': 240, 'latitude': len(latitude), 'longitude': len(longitude)},
                'times_utc': [v.isoformat()+'Z' for v in pd.date_range(f'{year}-09-01', periods=240, freq='3h')],
                'variables': ['u10', 'v10'] if kind == 'wind' else ['swh'],
                'verified_boundary_source': True, 'verification_status': 'passed'})
    return {'status': 'ready_for_controlled_execution', 'available_file_count': 44, 'missing': [],
        'records': records, 'original_cases': [{'case_id': case['case_id'], 'case': case} for case in cases],
        'source_refs': [reference(root, catalog)], 'implementation': [],
        'protocol_ref': {}, 'user_choice_ref': {}, 'design': {'user_choice_ref': {}}}


class SpatialControlledTests(unittest.TestCase):
    def test_ready_scope_rejects_empty_missing_duplicate_or_forged_case_before_any_numeric_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            valid = scope_fixture(root)
            bad_cases = [[], valid['original_cases'][:1], [valid['original_cases'][0]]*2]
            forged = deepcopy(valid['original_cases'])
            forged[0]['case']['coverage']['expected_times'] = 999
            bad_cases.append(forged)
            holdout = deepcopy(valid['original_cases'])
            holdout[0]['case']['role'] = 'holdout'
            bad_cases.append(holdout)
            with patch('src.member_b.spatial_controlled_diagnostic_v1.CATALOG_SHA256', digest(root/CATALOG)), \
                 patch('src.member_b.spatial_controlled_diagnostic_v1._validate_original_case_sources'), \
                 patch('src.member_b.run_member_b.ROOT', root), \
                 patch('src.member_b.run_member_b.execute') as runner, \
                 patch('src.member_b.spatial_controlled_diagnostic_v1._case_cube') as cube, \
                 patch('src.member_b.spatial_controlled_diagnostic_v1.write_once') as writer, \
                 patch('src.member_b.spatial_controlled_diagnostic_v1.load_protocol', return_value=(valid['design'], {})):
                self.assertEqual(validate_ready_scope(valid, root)['record_count'], 44)
                for cases in bad_cases:
                    with self.subTest(cases=cases):
                        bad = deepcopy(valid)
                        bad['original_cases'] = cases
                        (root/'readiness.json').write_bytes(json_bytes(bad))
                        with self.assertRaisesRegex(ValueError, 'controlled scope|case metadata'):
                            execute(root, readiness_path='readiness.json')
                        self.assertFalse((root/'outputs/member_B_p4_02_work').exists())
                runner.assert_not_called()
                cube.assert_not_called()
                writer.assert_not_called()

    def test_ready_scope_rejects_missing_duplicate_extra_and_wrong_time_grid_records(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            valid = scope_fixture(root)
            variants = [valid['records'][:-1], valid['records'][:-1]+[valid['records'][0]],
                        valid['records']+[valid['records'][0]]]
            for field, value in [('kind', 'wave'), ('times_utc', valid['records'][0]['times_utc'][:-1]),
                                 ('latitude', valid['records'][0]['latitude'][::2]),
                                 ('sizes', {'valid_time': 240, 'latitude': 37, 'longitude': 73})]:
                rows = deepcopy(valid['records'])
                rows[0][field] = value
                variants.append(rows)
            with patch('src.member_b.spatial_controlled_diagnostic_v1.CATALOG_SHA256', digest(root/CATALOG)), \
                 patch('src.member_b.spatial_controlled_diagnostic_v1._validate_original_case_sources'), \
                 patch('src.member_b.run_member_b.ROOT', root), \
                 patch('src.member_b.run_member_b.execute') as runner, \
                 patch('src.member_b.spatial_controlled_diagnostic_v1.write_once') as writer, \
                 patch('src.member_b.spatial_controlled_diagnostic_v1.load_protocol', return_value=(valid['design'], {})):
                for records in variants:
                    bad = deepcopy(valid)
                    bad['records'] = records
                    (root/'readiness.json').write_bytes(json_bytes(bad))
                    with self.assertRaisesRegex(ValueError, 'controlled scope|controlled source time/grid'):
                        execute(root, readiness_path='readiness.json')
                runner.assert_not_called()
                writer.assert_not_called()

    def test_A_manifest_input_track_and_detection_code_are_unconditionally_anchored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('cube.nc', 'track.csv', BASELINE, *['src/member_b/'+code for code in DETECTION_CODE]):
                target = root/name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(('frozen '+name).encode())
            folder = root/'old_run'
            folder.mkdir()
            (folder/'config.json').write_bytes(json_bytes({'input': 'cube.nc', 'track_input': 'track.csv'}))
            manifest = {'status': 'complete', 'run_id': 'old',
                'artifacts': {'config.json': digest(folder/'config.json')},
                'sources': {name: {'sha256': digest(root/file)} for name, file in [('input', 'cube.nc'), ('track_input', 'track.csv')]},
                'identity': {'thresholds': {'baseline_sha256': digest(root/BASELINE)},
                    'code_sha256': {name: digest(root/'src/member_b'/name) for name in DETECTION_CODE}}}
            (folder/'manifest.json').write_bytes(json_bytes(manifest))
            case = {'run_id': 'old', 'run_directory': 'old_run', 'run_manifest_sha256': digest(folder/'manifest.json')}
            _validate_original_case_sources(root, case)
            for name in ('cube.nc', 'track.csv', 'src/member_b/identify_events.py', 'old_run/manifest.json'):
                target = root/name
                original = target.read_bytes()
                target.write_bytes(original+b'changed')
                with self.assertRaisesRegex(ValueError, 'source changed'):
                    _validate_original_case_sources(root, case)
                target.write_bytes(original)

    def test_release_verifier_rejects_incomplete_case_and_arm_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root/'release'
            folder.mkdir()
            readiness = {'source_refs': [], 'implementation': [],
                         'original_cases': [{'case_id': key, 'case': {}} for key in CASES]}
            (folder/'readiness.json').write_bytes(json_bytes(readiness))
            rows = [{'case_id': key, 'role': 'development', 'arms': {'A': {}, 'B': {}, 'C': {}}} for key in CASES]
            variants = [[], rows[:1], [rows[0], rows[0]],
                        [{**rows[0], 'arms': {'A': {}, 'B': {}}}, rows[1]]]
            identity = {'source_refs': [], 'implementation': [], 'readiness_identity': canonical_id(readiness)}
            with patch('src.member_b.spatial_controlled_diagnostic_v1.validate_ready_scope'), \
                 patch('src.member_b.spatial_controlled_diagnostic_v1.assert_current_source_identity'), \
                 patch('src.member_b.run_member_b.verify_run') as run_verifier:
                for cases in variants:
                    report = {'case_results': cases, 'all_31_spatial_events_verified': False,
                        'independent_scoring_enabled': False, 'human_reference_transferred': False}
                    (folder/'report.json').write_bytes(json_bytes(report))
                    files = {p.name: digest(p) for p in folder.iterdir() if p.name != 'manifest.json'}
                    (folder/'manifest.json').write_bytes(json_bytes({'schema_version': SCHEMA, 'status': 'complete',
                        'run_id': canonical_id(identity), 'identity': identity, 'files': files}))
                    with self.assertRaisesRegex(ValueError, 'requires exactly|requires all A/B/C'):
                        verify_release(folder/'manifest.json', root=root)
                run_verifier.assert_not_called()

    def test_actual_arm_case_configuration_and_code_are_anchored_to_A(self):
        case_id = 'MUIFA202212'
        config = {'case_id': case_id, 'input': 'original.nc', 'track_input': 'track.csv',
                  'minimum_component_cells': 4, '_run': {'id': 'original'}}
        identity_config = {**config, 'input': 'original-cube-hash', 'track_input': 'track-hash'}
        codes = {'identify_events.py': 'frozen-code'}
        arms = {name: {'config': deepcopy(config), 'manifest': {'identity': {
            'configuration': deepcopy(identity_config), 'code_sha256': deepcopy(codes)}}} for name in ('A', 'B', 'C')}
        for name in ('B', 'C'):
            arms[name]['config'].update(input=name+'.nc', _run={'id': name})
            arms[name]['manifest']['identity']['configuration']['input'] = name+'-cube-hash'
        _assert_arm_identities(case_id, arms)
        variants = []
        # A run copied into a legitimate other-case output directory must still fail.
        for name in ('A', 'B', 'C'):
            other_case = deepcopy(arms)
            other_case[name]['manifest']['identity']['configuration']['case_id'] = 'BEBINCA202413'
            variants.append((other_case, 'different case'))
        changed_config = deepcopy(arms)
        changed_config['B']['config']['case_id'] = 'BEBINCA202413'
        variants.append((changed_config, 'different case'))
        for location in ('config', 'identity'):
            changed = deepcopy(arms)
            target = changed['C']['config'] if location == 'config' else changed['C']['manifest']['identity']['configuration']
            target['minimum_component_cells'] = 99
            variants.append((changed, 'frozen configuration'))
        changed_code = deepcopy(arms)
        changed_code['B']['manifest']['identity']['code_sha256']['identify_events.py'] = 'different-legitimate-code'
        variants.append((changed_code, 'detection code'))
        for changed, message in variants:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    _assert_arm_identities(case_id, changed)

    def test_release_verifier_rejects_deleted_record_or_parent_source_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('year.nc', 'mother_manifest.json'):
                (root/name).write_bytes(b'fixed source')
            record = {**reference(root, root/'year.nc'),
                'parent_source_refs': [reference(root, root/'mother_manifest.json')]}
            folder = root/'release'
            folder.mkdir()
            for omitted in ('year.nc', 'mother_manifest.json'):
                readiness = {'records': [record], 'implementation': [], 'original_cases': [],
                    'source_refs': [ref for ref in record_source_refs([record]) if ref['path'] != omitted]}
                (folder/'readiness.json').write_bytes(json_bytes(readiness))
                identity = {'source_refs': readiness['source_refs'], 'implementation': [],
                            'readiness_identity': canonical_id(readiness)}
                files = {'readiness.json': digest(folder/'readiness.json')}
                (folder/'manifest.json').write_bytes(json_bytes({'schema_version': SCHEMA, 'status': 'complete',
                    'run_id': canonical_id(identity), 'identity': identity, 'files': files}))
                with patch('src.member_b.spatial_controlled_diagnostic_v1.validate_ready_scope'), \
                     patch('src.member_b.spatial_controlled_diagnostic_v1.verified_boundary_sources') as proof, \
                     patch('src.member_b.run_member_b.verify_run') as run_verifier:
                    with self.assertRaisesRegex(ValueError, 'omitted a derived parent source'):
                        verify_release(folder/'manifest.json', root=root)
                    proof.assert_not_called()
                    run_verifier.assert_not_called()

    def test_exact_crop_checks_dtype_and_nan_masks_without_tolerance(self):
        large = xr.Dataset({'v': (('latitude', 'longitude'), np.array([[1, np.nan], [3, 4]], dtype=np.float32)),
                            'valid': (('latitude', 'longitude'), np.array([[1, 0], [1, 1]], dtype=np.uint8))},
                           coords={'latitude': [1, 0], 'longitude': [0, 1]})
        small = large.sel(longitude=[0]).copy(deep=True)
        self.assertEqual(assert_exact_crop(small, large)['status'], 'passed_exact_values_dtype_missingness')
        changed = small.copy(deep=True)
        changed['v'] = changed.v.astype(np.float64)
        with self.assertRaisesRegex(ValueError, 'exact field'):
            assert_exact_crop(changed, large)
        changed = small.copy(deep=True)
        changed['valid'][0, 0] = 0
        with self.assertRaisesRegex(ValueError, 'exact field'):
            assert_exact_crop(changed, large)

    def test_twenty_year_linear_quantiles_and_validity_are_same_as_frozen_algorithm(self):
        winds = [np.array([[[year, np.nan]], [[year+1, np.nan]]], dtype=np.float32) for year in range(20)]
        waves = [array+1 for array in winds]
        baseline = baseline_from_year_arrays(winds, waves, latitude=[25], longitude=[120, 120.5], attrs={}, times_per_year=2)
        pooled = np.stack(winds).reshape(40, 1, 2)
        self.assertEqual(float(baseline.wind_threshold_ms.values[0, 0, 0]), float(np.quantile(pooled[:, 0, 0], .95, method='linear')))
        self.assertEqual(float(baseline.wind_p99_ms.values[0, 0, 0]), float(np.quantile(pooled[:, 0, 0], .99, method='linear')))
        self.assertEqual(int(baseline.wind_sample_count.values[0, 0, 0]), 40)
        self.assertEqual(int(baseline.wind_valid_year_count.values[0, 0, 0]), 20)
        self.assertEqual(int(baseline.wind_quality_status.values[0, 0, 1]), 0)
        self.assertTrue(np.isnan(baseline.wind_threshold_ms.values[0, 0, 1]))

    def test_partial_reference_year_set_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'twenty'):
            baseline_from_year_arrays([np.ones((2, 1, 1))]*19, [np.ones((2, 1, 1))]*19,
                latitude=[25], longitude=[120], attrs={}, times_per_year=2)

    def test_one_to_many_and_many_to_one_count_unique_new_family(self):
        before = masks([[[1, 1, 2, 3]]], {1: 'A1', 2: 'A2', 3: 'A3'})
        after = masks([[[7, 8, 8, 0, 9]]], {7: 'C7', 8: 'C8', 9: 'C9'})
        result = map_event_families(before, after)
        self.assertEqual(result['summary']['mapping_pair_count'], 3)
        self.assertEqual(result['summary']['matched_unique_after_family_count'], 2)
        self.assertEqual(result['summary']['after_unique_family_count'], 3)
        self.assertEqual(result['summary']['split_before_event_ids'], ['A1'])
        self.assertEqual(result['summary']['merged_after_event_ids'], ['C8'])
        self.assertEqual(result['summary']['unmatched_before_event_ids'], ['A3'])
        self.assertEqual(result['summary']['after_event_ids_without_before_overlap'], ['C9'])

    def test_event_number_suffix_does_not_establish_identity(self):
        before = masks([[[1, 0]]], {1: 'CASE-C001'})
        after = masks([[[0, 1]]], {1: 'CASE-C001'})
        result = map_event_families(before, after)
        self.assertEqual(result['summary']['unmatched_before_event_ids'], ['CASE-C001'])
        self.assertEqual(result['summary']['after_event_ids_without_before_overlap'], ['CASE-C001'])

    def test_not_ready_execution_only_prepares_readiness_and_does_not_run_events(self):
        readiness = {'status': 'waiting_for_verified_inputs', 'available_file_count': 4, 'missing': ['reference']}
        with patch('src.member_b.spatial_controlled_diagnostic_v1.prepare_inputs', return_value=readiness), \
             patch('src.member_b.spatial_controlled_diagnostic_v1.prepare', return_value={'status': 'waiting_for_verified_inputs'}), \
             patch('src.member_b.run_member_b.execute') as runner:
            result = execute()
        runner.assert_not_called()
        self.assertFalse(result['execution_performed'])

    def test_unchanged_child_cannot_hide_a_changed_mother_after_readiness(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, content in [('year.nc', b'child stays exactly the same'), ('request.json', b'{}'),
                                  ('derivation.json', b'{"from":"mother"}'), ('mother.nc', b'original mother'),
                                  ('mother_manifest.json', b'{"complete":true}')]:
                (root/name).write_bytes(content)
            record = {'path': 'year.nc', 'sha256': reference(root, root/'year.nc')['sha256'],
                'request_ref': reference(root, root/'request.json'), 'derivation_ref': reference(root, root/'derivation.json'),
                'parent_source_refs': [reference(root, root/'mother.nc'), reference(root, root/'mother_manifest.json')],
                'source_origin': 'derived_exact_time_subset', 'verified_boundary_source': True, 'verification_status': 'passed'}
            readiness = {'records': [record], 'source_refs': record_source_refs([record])}
            self.assertEqual({ref['path'] for ref in readiness['source_refs']},
                {'year.nc', 'request.json', 'derivation.json', 'mother.nc', 'mother_manifest.json'})
            with patch('src.member_b.spatial_controlled_diagnostic_v1.verified_boundary_sources', return_value=([record], [])):
                self.assertEqual(assert_current_source_identity(root, readiness)['verified_record_count'], 1)
                (root/'mother.nc').write_bytes(b'mother changed without changing child')
                self.assertEqual(reference(root, root/'year.nc')['sha256'], record['sha256'])
                with self.assertRaisesRegex(ValueError, 'source changed: mother.nc'):
                    assert_current_source_identity(root, readiness)

    def test_old_verified_flags_do_not_substitute_for_current_complete_proof(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'year.nc').write_bytes(b'stable child')
            record = {**reference(root, root/'year.nc'), 'verified_boundary_source': True, 'verification_status': 'passed'}
            readiness = {'records': [record], 'source_refs': record_source_refs([record])}
            with patch('src.member_b.spatial_controlled_diagnostic_v1.verified_boundary_sources', return_value=([], [])):
                with self.assertRaisesRegex(ValueError, 'current verified source proof differs'):
                    assert_current_source_identity(root, readiness)


if __name__ == '__main__':
    unittest.main()
