"""Semantic tests use synthetic data and TEST reviewers, never real human approvals."""
from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from src.member_d import targeted_review_v1 as review
from src.member_d.p4_supplement_grid_v1 import encode_field


def fixture():
    fields = {name: encode_field(np.ones((2, 2, 2), dtype=np.uint8 if name.endswith('_valid') else np.float32))
              for name in ('wind_ms', 'wave_m', 'wind_P95_ms', 'wave_P95_m', 'wind_valid', 'wave_valid', 'joint_valid')}
    manifest_ref = {'path': 'source/manifest.json', 'sha256': 'a'*64}
    data = {'schema_version': 'p4-targeted-review-data-v1.0', 'groups': [], 'tasks': [], 'source_refs': [],
            'datasets': {'DS': {'times_utc': ['2026-01-01T00:00:00Z', '2026-01-01T03:00:00Z'],
                'latitudes': [20., 20.5], 'longitudes': [120., 120.5], 'encoded_fields': fields,
                'source_run_id': 'synthetic-run', 'manifest_ref': manifest_ref}}}
    data.update(human_labels=[], time_and_space_extensions_combined=False,
                independent_scoring_enabled=False, full_lifetime_verified=False, human_reference_transferred=False)
    data['datasets']['DS']['dataset_fingerprint'] = review.canonical_id(data['datasets']['DS'])
    for number in range(14):
        group = {'group_id': f'G{number}', 'kind': 'spatial' if number < 9 else 'temporal',
                 'evidence_fingerprint': f'group-fingerprint-{number}', 'views': [], 'review_task_ids': [],
                 'connection_review_required': number == 0}
        for child in range(2 if number == 0 else 1):
            view = {'view_id': f'V{number}-{child}', 'dataset_id': 'DS', 'source_run_id': 'synthetic-run',
                'source_event_id': f'E{number}-{child}', 'manifest_ref': deepcopy(manifest_ref),
                'mask': encode_field(np.ones((2, 2, 2), dtype=np.uint8)), 'is_review_target': True,
                'observed_window': {'start_utc': '2026-01-01T00:00:00Z', 'end_utc': '2026-01-01T03:00:00Z'},
                'track': {'candidates': [], 'source_run_id': 'synthetic-run', 'source_event_id': f'E{number}-{child}'},
                'boundary_flags': []}
            task = {key: deepcopy(view[key]) for key in ('view_id', 'source_run_id', 'source_event_id', 'manifest_ref', 'observed_window')}
            evidence_fingerprint = review.canonical_id({'group_evidence_fingerprint': group['evidence_fingerprint'],
                'view_id': view['view_id'], 'source_event_id': view['source_event_id'], 'source_run_id': view['source_run_id'],
                'manifest_ref': view['manifest_ref'], 'dataset_fingerprint': data['datasets']['DS']['dataset_fingerprint'],
                'mask': review.canonical_id(view['mask']), 'track': review.canonical_id(view['track']),
                'observed_window': view['observed_window']})
            task.update(task_id='TGT-'+evidence_fingerprint[:24], group_id=group['group_id'], human_label=None,
                group_evidence_fingerprint=group['evidence_fingerprint'], evidence_fingerprint=evidence_fingerprint, boundary_flags=[],
                independent_scoring_enabled=False)
            task['task_fingerprint'] = review.canonical_id(task)
            data['tasks'].append(task); group['review_task_ids'].append(task['task_id']); group['views'].append(view)
        data['groups'].append(group)
    return data


def explicit_export(data):
    task = data['tasks'][0]
    return {'schema_version': review.EXPORT_SCHEMA, 'workbench_run_id': 'TEST-RUN',
        'labels': [{'task_id': task['task_id'], 'task_fingerprint': task['task_fingerprint'],
            'actor_type': 'human', 'reviewer': 'TEST SYNTHETIC REVIEWER',
            'reviewed_at_utc': '2026-01-02T00:00:00Z', 'reference_scope': 'observed_window',
            'decision': 'insufficient_data', 'field_decisions': {name: 'insufficient_data' for name in review.FIELDS},
            'notes': 'TEST: synthetic evidence is deliberately insufficient.'}], 'group_opinions': []}


class TargetedReviewTests(unittest.TestCase):
    def test_targeted_scope_and_partial_export_remain_unscored(self):
        data = fixture()
        self.assertEqual(review.validate_data(data)['target_task_count'], 15)
        result = review.validate_export(data, explicit_export(data), 'TEST-RUN')
        self.assertEqual(result['pending_target_count'], 14)
        self.assertFalse(result['independent_scoring_enabled'])
        self.assertFalse(result['formal_reference_acceptance_granted'])
        self.assertFalse(result['event_graph_modified'])

    def test_task_cannot_bind_another_run_or_event(self):
        for key in ('source_run_id', 'source_event_id'):
            data = fixture(); task = data['tasks'][0]; task[key] = 'ANOTHER'
            fingerprint = deepcopy(task); fingerprint.pop('task_fingerprint')
            task['task_fingerprint'] = review.canonical_id(fingerprint)
            with self.assertRaises(ValueError): review.validate_data(data)

    def test_mask_dimensions_and_inherited_human_approval_are_rejected(self):
        data = fixture(); data['groups'][0]['views'][0]['mask']['shape'] = [2, 2, 3]
        with self.assertRaises(ValueError): review.validate_data(data)

    def test_readonly_comparison_view_cannot_use_another_same_shape_run(self):
        data = fixture()
        original = deepcopy(data['groups'][0]['views'][0]); original.update(view_id='READONLY-OLD', is_review_target=False)
        dataset = deepcopy(data['datasets']['DS']); dataset['source_run_id'] = 'ANOTHER-RUN'
        dataset.pop('dataset_fingerprint'); dataset['dataset_fingerprint'] = review.canonical_id(dataset)
        data['datasets']['WRONG'] = dataset; original['dataset_id'] = 'WRONG'
        data['groups'][0]['views'].append(original)
        with self.assertRaises(ValueError): review.validate_data(data)
        data = fixture(); task = data['tasks'][0]; task['human_label'] = {'decision': 'accept_observed_window'}
        fingerprint = deepcopy(task); fingerprint.pop('task_fingerprint')
        task['task_fingerprint'] = review.canonical_id(fingerprint)
        with self.assertRaises(ValueError): review.validate_data(data)

    def test_old_schema_wrong_run_wrong_task_and_stale_fingerprint_rejected(self):
        data = fixture(); valid = explicit_export(data)
        for key, value in [('schema_version', 'p4-human-reference-export-v1.0'), ('workbench_run_id', 'OLD-RUN')]:
            incoming = deepcopy(valid); incoming[key] = value
            with self.assertRaises(ValueError): review.validate_export(data, incoming, 'TEST-RUN')
        for key, value in [('task_id', 'OLD-TASK'), ('task_fingerprint', 'old-fingerprint')]:
            incoming = deepcopy(valid); incoming['labels'][0][key] = value
            with self.assertRaises(ValueError): review.validate_export(data, incoming, 'TEST-RUN')

    def test_named_human_and_explicit_utc_are_required(self):
        data = fixture(); valid = explicit_export(data)
        for key, value in [('actor_type', 'program'), ('reviewer', ''), ('reviewer', '  '),
                           ('reviewed_at_utc', '2026-01-02T00:00:00'),
                           ('reviewed_at_utc', '2026-01-02T08:00:00+08:00'), ('reviewed_at_utc', 'yesterday')]:
            incoming = deepcopy(valid); incoming['labels'][0][key] = value
            with self.assertRaises(ValueError): review.validate_export(data, incoming, 'TEST-RUN')

    def test_all_four_fields_and_observed_window_scope_are_required(self):
        data = fixture(); valid = explicit_export(data)
        for key in review.FIELDS:
            incoming = deepcopy(valid); incoming['labels'][0]['field_decisions'].pop(key)
            with self.assertRaises(ValueError): review.validate_export(data, incoming, 'TEST-RUN')
        for scope in (None, '', 'full_event'):
            incoming = deepcopy(valid); incoming['labels'][0]['reference_scope'] = scope
            with self.assertRaises(ValueError): review.validate_export(data, incoming, 'TEST-RUN')
        incoming = deepcopy(valid); incoming['labels'][0]['field_decisions']['event_type'] = 'not_applicable'
        with self.assertRaises(ValueError): review.validate_export(data, incoming, 'TEST-RUN')

    def test_overall_decision_cannot_contradict_fields_or_omit_reason(self):
        data = fixture(); valid = explicit_export(data)
        incoming = deepcopy(valid); incoming['labels'][0]['decision'] = 'accept_observed_window'
        with self.assertRaises(ValueError): review.validate_export(data, incoming, 'TEST-RUN')
        incoming = deepcopy(valid); incoming['labels'][0]['decision'] = 'needs_revision'
        with self.assertRaises(ValueError): review.validate_export(data, incoming, 'TEST-RUN')
        incoming = deepcopy(valid); incoming['labels'][0]['notes'] = ''
        with self.assertRaises(ValueError): review.validate_export(data, incoming, 'TEST-RUN')

    def test_duplicate_rows_are_rejected_without_mutating_input(self):
        data = fixture(); incoming = explicit_export(data)
        incoming['labels'].append(deepcopy(incoming['labels'][0])); before = deepcopy(incoming)
        with self.assertRaises(ValueError): review.validate_export(data, incoming, 'TEST-RUN')
        self.assertEqual(incoming, before)
        with self.assertRaises(ValueError): review.validate_export(data,
            {'schema_version': review.EXPORT_SCHEMA, 'workbench_run_id': 'TEST-RUN', 'labels': [], 'group_opinions': []}, 'TEST-RUN')

    def test_uncertain_connection_is_explicit_and_does_not_merge_event_graph(self):
        data = fixture(); group = data['groups'][0]; incoming = explicit_export(data); incoming['labels'] = []
        incoming['group_opinions'] = [{'group_id': group['group_id'], 'evidence_fingerprint': group['evidence_fingerprint'],
            'actor_type': 'human', 'reviewer': 'TEST SYNTHETIC REVIEWER', 'reviewed_at_utc': '2026-01-02T00:00:00Z',
            'connection_identity': 'uncertain', 'notes': 'TEST: no independent physical identity reference.'}]
        before = deepcopy(data); result = review.validate_export(data, incoming, 'TEST-RUN')
        self.assertEqual(result['saved_connection_opinion_count'], 1)
        self.assertEqual(data, before); self.assertFalse(result['event_graph_modified'])
        self.assertFalse(result['independent_scoring_enabled'])
        invalid = deepcopy(incoming); invalid['group_opinions'][0]['group_id'] = data['groups'][1]['group_id']
        invalid['group_opinions'][0]['evidence_fingerprint'] = data['groups'][1]['evidence_fingerprint']
        with self.assertRaises(ValueError): review.validate_export(data, invalid, 'TEST-RUN')

    def test_json_embedded_in_html_cannot_close_script(self):
        text = review.safe_json({'notes': '</script><script>alert(1)</script>\u2028'})
        self.assertNotIn('<', text); self.assertNotIn('\u2028', text)
        self.assertIn('\\u003c', text); self.assertIn('\\u2028', text)

    def test_publish_verify_and_import_archive_immutable_exact_source_bytes(self):
        from src.member_d import targeted_review_data_v1 as data_module
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); data = fixture()
            for name in ('spatial.json', 'temporal.json'):
                (root/name).write_bytes(b'{}\n')
            data['parent_manifest_refs'] = {'spatial': review.ref(root, root/'spatial.json'),
                                            'temporal': review.ref(root, root/'temporal.json')}
            for name in review.CODE:
                path = root/name; path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'<html>\r\n__TARGETED_META__\r\n</html>\r\n' if name.endswith('.html') else b'TEST SOURCE\n')
            data['source_refs'] = [review.ref(root, root/'src/member_d/targeted_review_data_v1.py')]
            with patch('src.member_d.spatial_boundary_evidence_v1.verify_release'), \
                 patch('src.member_d.boundary_evidence_v1.BoundaryEvidenceData', return_value=SimpleNamespace(assert_sources=lambda root: None)), \
                 patch.object(data_module, 'build_data', return_value=data):
                built = review.build_release(root=root, spatial_manifest='spatial.json', temporal_manifest='temporal.json', output_root='reviews')
            manifest_path = root/built['manifest_ref']['path']; manifest = review.read(manifest_path)
            self.assertEqual(review.verify_release(manifest_path, root=root)['target_task_count'], 15)
            # Later live development does not alter bytes used for this frozen page.
            (root/'src/member_d/targeted_review_data_v1.py').write_bytes(b'NEW DEVELOPMENT VERSION\n')
            self.assertEqual(review.verify_release(manifest_path, root=root)['target_task_count'], 15)
            incoming = explicit_export(data); incoming['workbench_run_id'] = manifest['run_id']
            raw = review.json_bytes(incoming); source = root/'TEST_EXPORT.json'; source.write_bytes(raw)
            saved = review.import_human_export(manifest_path, source, root=root, output_root='TEST_IMPORTS')
            archive = root/saved['manifest_ref']['path']
            self.assertEqual((archive.parent/'source_export.json').read_bytes(), raw)
            self.assertFalse(saved['active_pointer_modified']); self.assertFalse(saved['old_human_labels_modified'])
            again = review.import_human_export(manifest_path, source, root=root, output_root='TEST_IMPORTS')
            self.assertEqual(saved, again)
            # A changed page is rejected even when its inventory checksum is refreshed.
            page = manifest_path.parent/'review.html'; page.write_bytes(b'<html>changed renderer</html>')
            altered = review.read(manifest_path); altered['files']['review.html'] = review.digest(page)
            manifest_path.write_bytes(review.json_bytes(altered))
            with self.assertRaises(ValueError): review.verify_release(manifest_path, root=root)


if __name__ == '__main__':
    unittest.main()
