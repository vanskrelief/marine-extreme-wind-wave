"""离线独立审计反例；不下载、不执行controlled builder、不发布真实审计通过。"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import xarray as xr

from scripts import audit_p4_02_spatial_controls as audit


def run_fixture(values, names, run_id):
    values = np.asarray(values, dtype='int32')
    shape = values.shape
    coords = {'valid_time': pd.date_range('2022-09-01', periods=shape[0], freq='3h'),
              'latitude': np.array([30., 29.5]), 'longitude': np.array([125., 125.5])}
    dims = ('valid_time', 'latitude', 'longitude')
    fields = {k: (dims, np.full(shape, 10 if k != 'hs' else 5, dtype='float32'))
              for k in ('u10', 'v10', 'u10_speed', 'hs')}
    fields.update({k: (dims, np.ones(shape, dtype='uint8')) for k in ('wind_valid', 'wave_valid', 'joint_valid')})
    cube = xr.Dataset(fields, coords=coords)
    mask = xr.Dataset({'event_number': (dims, values), 'joint_valid': (dims, np.ones(shape, dtype='uint8'))},
                      coords=coords, attrs={'event_number_mapping': json.dumps(names)})
    thresholds = xr.Dataset({k: (dims, np.full(shape, 2., dtype='float64'))
                             for k in ('wind_threshold_ms', 'hs_threshold_m')}, coords=coords)
    return {'cube': cube, 'mask': mask, 'threshold': thresholds, 'manifest': {'run_id': run_id},
            'events': {name: {} for name in names.values()}}


def pair_fixture():
    old = run_fixture([[[1, 1], [2, 2]], [[1, 1], [2, 2]], [[3, 0], [0, 0]]],
                      {'1': 'old-one', '2': 'old-two', '3': 'old-lost'}, 'before-run')
    new = run_fixture([[[7, 8], [7, 7]], [[7, 8], [7, 7]], [[0, 9], [0, 0]]],
                      {'7': 'merged', '8': 'split', '9': 'new-only'}, 'after-run')
    return old, new


def contrast_fixture(old, new):
    actual_old = {name: audit.event_metrics(old, name) for name in old['events']}
    actual_new = {name: audit.event_metrics(new, name) for name in new['events']}
    mapping = audit.mapping_recalculation(old['mask'], new['mask'])
    for row in mapping['rows']:
        name = row['before_event_id']
        row.update(before_metrics=actual_old[name],
            after_metrics=[{'source_event_id': key, **actual_new[key]} for key in row['matched_after_event_ids']],
            fixed_before_mask_peaks={key: audit.fixed_mask_peaks(old['cube'][field].values,
                new['cube'][field].values, audit.event_mask(old, name), old['cube'])
                for key, field in (('wind_peak_ms', 'u10_speed'), ('wave_peak_m', 'hs'))})
    mask = old['mask'].event_number.values > 0
    report = {'contrast': 'A_to_B', 'scope': 'source_refresh_only', 'before_run_id': 'before-run',
        'after_run_id': 'after-run', 'event_identities_are_run_qualified': True, 'event_mapping': mapping,
        'physical_comparison': {k: audit.field_summary(old['cube'][k], new['cube'][k], mask) for k in audit.PHYSICAL},
        'threshold_comparison': {k: audit.field_summary(old['threshold'][k], new['threshold'][k], mask)
                                 for k in ('wind_threshold_ms', 'hs_threshold_m')},
        'joint_core_comparison': {'flip_count': 0, 'flip_count_inside_before_published_event_mask': 0,
                                  'false_to_true_count': 0, 'true_to_false_count': 0},
        'new_events_without_before_overlap': [{'source_event_id': k, **actual_new[k]}
            for k in mapping['summary']['after_event_ids_without_before_overlap']]}
    report['event_mapping']['matching_method'] = 'same_UTC_grid_cell_time_intersection_not_event_number_suffix'
    return actual_old, actual_new, report


class IndependentControlsAuditTests(unittest.TestCase):
    def setUp(self):
        self.network = patch('socket.socket.connect', side_effect=AssertionError('network forbidden'))
        self.network.start()
        self.addCleanup(self.network.stop)

    def test_exact_numeric_nan_nat_and_string_expver(self):
        for values in (np.array(['0001', '0005']), np.array([1., np.nan], dtype='float32'),
                       np.array(['2022-01-01', 'NaT'], dtype='datetime64[ns]')):
            audit.exact(values, values.copy(), 'same')
        for left, right in ((np.array(['0001']), np.array(['0005'])),
                            (np.array(['1'], dtype='U1'), np.array(['1'], dtype='U2')),
                            (np.array([1.], dtype='float32'), np.array([1.], dtype='float64')),
                            (np.array([np.nan, 1.]), np.array([1., np.nan]))):
            with self.subTest(left=left), self.assertRaises(ValueError):
                audit.exact(left, right, 'changed')

    def test_fixed_scope_rejects_empty_missing_duplicate_case_arm_and_reference_transfer(self):
        rows = [{'case_id': name, 'role': 'development', 'arms': {'A': {}, 'B': {}, 'C': {}},
                 'full_lifetime_verified': False, 'human_reference_transferred': False,
                 'independently_scorable_process_count': 0, 'existing_human_reference_applies_only_to_A': True}
                for name in audit.CASES]
        catalog = {'cases': [{'case_id': name, 'role': 'development'} for name in audit.CASES]}
        audit.validate_scope({'case_results': rows}, catalog)
        bad = [[], rows[:1], rows+[rows[0]]]
        missing_arm = deepcopy(rows); missing_arm[0]['arms'].pop('C'); bad.append(missing_arm)
        transfer = deepcopy(rows); transfer[0]['human_reference_transferred'] = True; bad.append(transfer)
        for cases in bad:
            with self.subTest(cases=cases), self.assertRaises(ValueError):
                audit.validate_scope({'case_results': cases}, catalog)

    def test_many_to_many_mapping_includes_lost_new_split_merge_unique_families(self):
        old, new = pair_fixture()
        got = audit.mapping_recalculation(old['mask'], new['mask'])
        self.assertEqual(got['summary']['before_event_record_count'], 3)
        self.assertEqual(got['summary']['after_unique_family_count'], 3)
        self.assertEqual(got['summary']['matched_unique_after_family_count'], 2)
        self.assertEqual(got['summary']['mapping_pair_count'], 3)
        self.assertEqual(got['summary']['unmatched_before_event_ids'], ['old-lost'])
        self.assertEqual(got['summary']['after_event_ids_without_before_overlap'], ['new-only'])
        self.assertEqual(got['summary']['split_before_event_ids'], ['old-one'])
        self.assertEqual(got['summary']['merged_after_event_ids'], ['merged'])
        self.assertEqual(got['rows'][0]['before_cell_times'], 4)
        self.assertEqual(got['rows'][-1]['lost_before_cell_times'], 1)
        self.assertEqual([p['shared_cell_times'] for p in got['pairs']], [2, 2, 4])

    def test_mask_inventory_rejects_empty_unmapped_duplicate_families(self):
        old, new = pair_fixture()
        for mapping in ({'7': 'merged', '8': 'split'}, {'7': 'merged', '8': 'split', '9': 'new-only', '10': 'ghost'},
                        {'7': 'merged', '8': 'merged', '9': 'new-only'}):
            changed = new['mask'].copy(deep=True)
            changed.attrs['event_number_mapping'] = json.dumps(mapping)
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                audit.mapping_recalculation(old['mask'], changed)

    def test_contrast_recomputes_all_rows_and_rejects_mapping_metric_and_peak_tampering(self):
        old, new = pair_fixture(); a, b, report = contrast_fixture(old, new)
        self.assertTrue(audit.contrast_audit(old, new, a, b, report, 'A_to_B')['all_reported_arm_and_mapping_metrics_verified'])
        changes = []
        bad = deepcopy(report); bad['event_mapping']['rows'].pop(); changes.append(bad)
        bad = deepcopy(report); bad['event_mapping']['pairs'][0]['shared_cell_times'] += 1; changes.append(bad)
        bad = deepcopy(report); bad['event_mapping']['summary']['after_unique_family_count'] = 4; changes.append(bad)
        bad = deepcopy(report); bad['new_events_without_before_overlap'].clear(); changes.append(bad)
        bad = deepcopy(report); bad['event_mapping']['rows'][0]['before_metrics']['right_time_censored'] = True; changes.append(bad)
        bad = deepcopy(report); bad['event_mapping']['rows'][0]['fixed_before_mask_peaks']['wind_peak_ms']['old']['value'] = 100; changes.append(bad)
        bad = deepcopy(report); bad['scope'] = 'spatial_buffer_only_new_sources_held_fixed'; changes.append(bad)
        for bad in changes:
            with self.subTest(report=bad), self.assertRaises(ValueError):
                audit.contrast_audit(old, new, a, b, bad, 'A_to_B')

    def test_event_metrics_keep_time_censor_when_spatial_boundary_is_removed(self):
        # 实际mask接触首时次，扩域后范围可能不触边；首时次截断不能消失。
        values = np.zeros((3, 2, 2), dtype='int32'); values[:2, 0, 0] = 1
        run = run_fixture(values, {'1': 'one'}, 'r')
        actual = audit.event_metrics(run, 'one')
        self.assertTrue(actual['left_time_censored']); self.assertFalse(actual['right_time_censored'])
        self.assertEqual(actual['sampled_span_hours'], 3.)
        self.assertEqual(actual['start_utc'], '2022-09-01T00:00:00Z')
        self.assertEqual(actual['wind_peak'], 10.); self.assertEqual(actual['wave_peak'], 5.)
        self.assertEqual(actual['maximum_instant_area_km2'], actual['union_area_km2'])
        expanded = deepcopy(run)
        selection = {'latitude': [30.5, 30., 29.5, 29.], 'longitude': [124.5, 125., 125.5, 126.]}
        expanded['cube'] = run['cube'].reindex(**selection, fill_value={
            name: (1 if 'valid' in name else 5 if name == 'hs' else 10) for name in audit.PHYSICAL})
        expanded['threshold'] = run['threshold'].reindex(**selection, fill_value=2.)
        expanded['mask'] = run['mask'].reindex(**selection, fill_value=0)
        after = audit.event_metrics(expanded, 'one')
        self.assertTrue(after['left_time_censored']); self.assertFalse(after['spatial_boundary_touched'])
        self.assertEqual(after['start_utc'], actual['start_utc'])
        self.assertEqual(after['end_utc'], actual['end_utc'])

    def test_load_arm_rejects_missing_or_duplicate_event_records(self):
        run, _ = pair_fixture()
        run['events'] = {k: {'event_id': k, **audit.event_metrics(run, k)} for k in run['events']}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); folder = root/'outputs/release'; target = folder/audit.CASES[0]/'B/runs/b-test'
            (target/'region').mkdir(parents=True)
            (target/'manifest.json').write_text('{}', encoding='utf-8'); (target/'config.json').write_text('{}', encoding='utf-8')
            (target/'region/events.json').write_text(json.dumps(list(run['events'].values())), encoding='utf-8')
            row = {'source_run_id': run['manifest']['run_id'], 'manifest_ref': audit.ref(root, target/'manifest.json'),
                   'event_record_count': 3, 'unique_family_count': 3, 'events': list(run['events'].values())}
            with patch.object(audit, 'load_run', return_value=run):
                audit.load_arm(root, folder, audit.CASES[0], 'B', row, {})
                for replacement in (row['events'][:-1], row['events']+[row['events'][0]]):
                    bad = deepcopy(row); bad['events'] = replacement
                    with self.assertRaises(ValueError):
                        audit.load_arm(root, folder, audit.CASES[0], 'B', bad, {})

    def test_B_C_value_dtype_NaN_threshold_and_validity_changes_rejected(self):
        b, _ = pair_fixture(); c = deepcopy(b)
        controls = {'physical': {'status': 'passed_exact_values_dtype_missingness', 'fields': list(audit.PHYSICAL), 'tolerance': 0},
                    'monthly_reference': {'status': 'passed_exact_values_dtype_missingness', 'fields': ['P95', 'P99'], 'tolerance': 0},
                    'published_validity_masks': {'status': 'passed_exact_values_dtype_missingness', 'fields': ['joint_valid'], 'tolerance': 0},
                    'joint_core': {'status': 'passed_exact', 'flip_count': 0, 'event_number_identity_required': False}}
        audit.audit_bc_exact(b, c, controls, ['P95', 'P99'])
        changes = []
        bad = deepcopy(c); bad['cube'].hs.values[0, 0, 0] = np.nextafter(np.float32(5), np.float32(6)); changes.append(bad)
        bad = deepcopy(c); bad['cube']['hs'] = bad['cube'].hs.astype('float64'); changes.append(bad)
        bad = deepcopy(c); bad['cube'].hs.values[0, 0, 0] = np.nan; changes.append(bad)
        bad = deepcopy(c); bad['threshold'].hs_threshold_m.values[0, 0, 0] += 1e-12; changes.append(bad)
        bad = deepcopy(c); bad['mask'].joint_valid.values[0, 0, 0] = 0; changes.append(bad)
        for bad in changes:
            with self.assertRaises(ValueError):
                audit.audit_bc_exact(b, bad, controls, ['P95', 'P99'])

    def test_reference_recomputes_20_years_P95_P99_counts_and_all_NaN(self):
        lat, lon = np.array([30., 29.5]), np.array([125., 125.5])
        records, files, wind_arrays, wave_arrays = {}, {}, [], []
        for year in range(2001, 2021):
            coords = {'valid_time': audit.month_times(year), 'latitude': lat, 'longitude': lon}
            dims = ('valid_time', 'latitude', 'longitude')
            u = np.full((240, 2, 2), year-2000, dtype='float32'); v = np.zeros_like(u)
            hs = u.copy()*np.float32(.5); u[:, 1, 1] = np.nan; hs[:, 1, 1] = np.nan
            if year == 2001: hs[0, 0, 0] = np.nan
            wind, wave = xr.Dataset({'u10': (dims, u), 'v10': (dims, v)}, coords=coords), xr.Dataset({'swh': (dims, hs)}, coords=coords)
            wv, hv = np.isfinite(u) & np.isfinite(v), np.isfinite(hs)
            speed = np.where(wv, np.hypot(u, v), np.nan)
            sample = xr.Dataset({k: (dims, values) for k, values in {'u10': u, 'v10': v, 'u10_speed': speed,
                'hs': hs, 'wind_valid': wv.astype('uint8'), 'wave_valid': hv.astype('uint8'), 'joint_valid': (wv & hv).astype('uint8')}.items()}, coords=coords)
            for kind, data in (('wind', wind), ('wave', wave)):
                name = f'{year}-{kind}.nc'; records[year, kind] = {'path': name}; files[name] = data
            files[f'{year}09.nc'] = sample; wind_arrays.append(speed); wave_arrays.append(hs)
        expected = {}
        import warnings
        for prefix, arrays in (('wind', wind_arrays), ('hs', wave_arrays),
                               ('joint', [np.where(np.isfinite(w) & np.isfinite(h), 1., np.nan) for w, h in zip(wind_arrays, wave_arrays)])):
            pooled = np.concatenate(arrays); count = np.isfinite(pooled).sum(axis=0).astype('int32')
            expected[prefix+'_sample_count'] = count
            expected[prefix+'_valid_year_count'] = np.sum([np.isfinite(x).any(axis=0) for x in arrays], axis=0).astype('uint8')
            expected[prefix+'_missing_fraction'] = 1-count/4800
            if prefix != 'joint':
                with warnings.catch_warnings():
                    warnings.simplefilter('ignore', RuntimeWarning)
                    expected['wind_threshold_ms' if prefix == 'wind' else 'hs_threshold_m'] = np.nanquantile(pooled, .95, axis=0).astype('float64')
                    expected['wind_p99_ms' if prefix == 'wind' else 'hs_p99_m'] = np.nanquantile(pooled, .99, axis=0).astype('float64')
                expected[prefix+'_quality_status'] = np.where(count == 0, 0, np.where(count == 4800, 2, 1)).astype('uint8')
        baseline = xr.Dataset({k: (('month', 'latitude', 'longitude'), x[None]) for k, x in expected.items()},
            coords={'month': [9], 'latitude': lat, 'longitude': lon}, attrs={'expected_samples_per_grid': 4800,
            'reference_start': '2001-01-01', 'reference_end': '2020-12-31', 'quantile_method': 'linear'})
        with patch.object(audit, 'LAT', lat), patch.object(audit, 'LON', lon), \
             patch.object(audit, 'load_nc', side_effect=lambda path: files[Path(path).name]), \
             patch.object(audit, 'check_ref', side_effect=lambda root, row: Path(row['path'])):
            got = audit.recompute_reference(Path('.'), Path('.'), records, baseline)
            self.assertTrue(got['all_P95_P99_counts_missingness_quality_fields_exactly_recomputed'])
            self.assertEqual(baseline.hs_sample_count.values[0, 0, 0], 4799)
            self.assertEqual(baseline.wind_sample_count.values[0, 1, 1], 0)
            for field in ('wind_p99_ms', 'hs_threshold_m', 'joint_sample_count', 'wind_valid_year_count'):
                bad = baseline.copy(deep=True); bad[field].values[0, 0, 0] += 1
                with self.subTest(field=field), self.assertRaises(ValueError):
                    audit.recompute_reference(Path('.'), Path('.'), records, bad)

    def test_incomplete_44_proof_rejected(self):
        for records in ([], [{'path': 'one'}]*44):
            with self.assertRaises(ValueError):
                audit.audit_raw_sources(Path('.'), {'records': records}, {})

    def test_publish_archives_exact_sources_and_preserves_identity_and_immutability(self):
        result = {'schema_version': 'p4-independent-spatial-controls-audit-v1.0', 'status': 'passed',
                  'implementation_refs': [audit.ref(audit.ROOT, Path(audit.__file__)),
                      audit.ref(audit.ROOT, audit.ROOT/'scripts/audit_p4_02_boundary_revision.py')]}
        result['audit_run_id'] = audit.canonical_id(result)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); target = root/'outputs/audit/synthetic.json'
            published = audit.publish_audit(result, target, root=root)
            self.assertEqual(len(published['archived_implementation_refs']), 2)
            copy = dict(published); identity = copy.pop('audit_run_id')
            self.assertEqual(identity, audit.canonical_id(copy))
            for source in published['archived_implementation_refs']: audit.check_ref(root, source)
            self.assertEqual(audit.publish_audit(result, target, root=root), published)
            bad = deepcopy(result); bad['status'] = 'failed'
            with self.assertRaises(ValueError): audit.publish_audit(bad, target, root=root)
            with self.assertRaises(ValueError): audit.publish_audit(result, root/'elsewhere.json', root=root)
            bad = deepcopy(result); bad['audit_run_id'] = 'wrong'
            with self.assertRaises(ValueError): audit.publish_audit(bad, root/'outputs/invalid.json', root=root)
            self.assertFalse((root/'outputs/invalid.json').exists())


if __name__ == '__main__':
    unittest.main()
