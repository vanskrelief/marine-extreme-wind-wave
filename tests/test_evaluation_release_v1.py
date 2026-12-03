"""P4-02发布的证据绑定与失败拒读；不以程序建议伪造人工参考。"""
import json
from pathlib import Path
import tempfile
import unittest

from src.member_b.evaluation_reader_v1 import EvaluationData, REQUIRED, SCHEMA, load_evaluation
from src.member_b.publish_evaluation_v1 import boundary_report, boundary_source_refs, capture_snapshot, progress_receipt, write_json
from src.member_b.stage3_handoff_reader import canonical_id, digest


class ReleaseIntegrity(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root / 'outputs/releases/a'
        for name in REQUIRED:
            if name.endswith('.json'):
                write_json(self.folder / name, {'source_refs': []} if name == 'inputs.json' else {})
            else:
                (self.folder / name).write_text('review', encoding='utf-8')
        self.identity = {'schema_version': SCHEMA, 'input': 'frozen'}
        self.manifest = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': canonical_id(self.identity),
                         'identity': self.identity, 'files': {n: digest(self.folder / n) for n in REQUIRED}}
        self.save()

    def save(self):
        write_json(self.folder / 'manifest.json', self.manifest)
        write_json(self.root / 'config/p4_evaluation_active.json', {'schema_version': SCHEMA, 'status': 'complete',
            'run_id': self.manifest['run_id'], 'manifest_path': 'outputs/releases/a/manifest.json',
            'manifest_sha256': digest(self.folder / 'manifest.json')})

    def test_project_root_pointer_and_explicit_manifest(self):
        self.assertEqual(load_evaluation(self.root).manifest['run_id'], EvaluationData(self.folder / 'manifest.json').manifest['run_id'])
        load_evaluation(self.root).assert_sources(self.root)

    def test_payload_changed_after_load_is_rejected(self):
        data = load_evaluation(self.root)
        write_json(self.folder / 'reference/tasks.json', ['tampered'])
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            data.json('reference/tasks.json')

    def test_unlisted_file_is_rejected(self):
        (self.folder / 'unlisted.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'unlisted'):
            load_evaluation(self.root)

    def test_pointer_retargeting_does_not_silently_switch(self):
        data = load_evaluation(self.root)
        write_json(self.root / 'config/p4_evaluation_active.json', {'new': 'value'})
        with self.assertRaisesRegex(ValueError, 'changed'):
            data.json('receipt.json')
        self.assertEqual(EvaluationData(self.folder / 'manifest.json').json('receipt.json'), {})

    def test_manifest_identity_change_is_rejected(self):
        self.manifest['identity']['input'] = 'changed'
        self.save()
        with self.assertRaisesRegex(ValueError, 'identity'):
            load_evaluation(self.root)

    def test_manifest_hash_change_is_rejected(self):
        data = json.loads((self.root / 'config/p4_evaluation_active.json').read_text())
        data['manifest_sha256'] = '0' * 64
        write_json(self.root / 'config/p4_evaluation_active.json', data)
        with self.assertRaisesRegex(ValueError, 'manifest hash'):
            load_evaluation(self.root)

    def test_external_input_change_is_rejected(self):
        source = self.root / 'source.json'; source.write_text('{}')
        write_json(self.folder / 'inputs.json', {'source_refs': [{'path': 'source.json', 'sha256': digest(source)}]})
        self.manifest['files']['inputs.json'] = digest(self.folder / 'inputs.json'); self.save()
        source.write_text('[]')
        with self.assertRaisesRegex(ValueError, 'external source'):
            load_evaluation(self.root).assert_sources(self.root)

    def test_path_traversal_rejected(self):
        data = json.loads((self.root / 'config/p4_evaluation_active.json').read_text())
        data['manifest_path'] = '../escape/manifest.json'
        write_json(self.root / 'config/p4_evaluation_active.json', data)
        with self.assertRaisesRegex(ValueError, 'escapes'):
            load_evaluation(self.root)


class BoundaryRevision(unittest.TestCase):
    def test_missing_revision_cannot_erase_completed_evidence(self):
        catalog = {'events': [{'catalog_id': 'a', 'left_time_censored': True, 'spatial_boundary_touched': True}]}
        completed = {'event_id': 'a', 'boundary_influence_verified': True, 'new_source_event_refs': ['new']}
        missing = {'event_id': 'a', 'boundary_influence_verified': False, 'status': 'blocked_missing_inputs'}
        report = boundary_report(catalog, [{'temporal_event_impacts': [completed]}, {'temporal_event_impacts': [missing]}], {})
        self.assertEqual(report['temporal_event_impacts'], [completed])
        self.assertFalse(report['full_event_reference_available'])
        self.assertEqual(report['original_spatial_boundary_count'], 1)

    def test_new_verified_revision_replaces_only_matching_row(self):
        catalog = {'events': [{'catalog_id': 'a', 'left_time_censored': True}, {'catalog_id': 'b', 'right_time_censored': True}]}
        original = [{'event_id': key, 'boundary_influence_verified': False} for key in ('a', 'b')]
        updated = {'event_id': 'a', 'boundary_influence_verified': True}
        report = boundary_report(catalog, [{'temporal_event_impacts': original}, {'temporal_event_impacts': [updated]}], {})
        self.assertEqual(report['temporal_event_impacts'], [updated, original[1]])

    def test_missing_or_unknown_original_censored_event_is_rejected(self):
        catalog = {'events': [{'catalog_id': 'a', 'left_time_censored': True}]}
        for impacts in ([], [{'event_id': 'unknown'}]):
            with self.subTest(impacts=impacts), self.assertRaisesRegex(ValueError, 'exactly'):
                boundary_report(catalog, [{'temporal_event_impacts': impacts}], {})

    def test_representative_spatial_report_is_not_mixed_with_temporal_cases(self):
        catalog = {'events': [{'catalog_id': 'a', 'spatial_boundary_touched': True}]}
        spatial = {'status': 'completed_two_development_spatial_representatives', 'case_results': [
            {'case_id': 'dev', 'new_manifest_ref': {'path': 'new.json', 'sha256': 'n'},
             'old_manifest_ref': {'path': 'old.json', 'sha256': 'o'}, 'event_impacts': [
                 {'catalog_ids': ['a'], 'still_spatial_boundary_touched': False}]}]}
        report = boundary_report(catalog, [{'temporal_event_impacts': []}, spatial], {})
        self.assertTrue(report['spatial_impact_verified'])
        self.assertFalse(report['all_31_spatial_events_verified'])
        self.assertEqual(report['case_results'], [])
        self.assertEqual(report['spatial_event_impacts'][0]['event_id'], 'a')


class HumanReviewProgress(unittest.TestCase):
    def test_complete_submission_retains_unresolved_decisions_and_never_grants_scoring(self):
        labels = [{'decision': d} for d in ['accept_observed_window'] * 13 + ['needs_revision'] * 10 + ['insufficient_data'] * 15]
        validation = {'summary': {'pending_task_count': 0, 'validated_label_count': 38}, 'validated': labels}
        receipt = progress_receipt('new', {'summary': {}}, validation, origin_run_id='old')
        self.assertTrue(receipt['human_review_collection_complete'])
        self.assertEqual(receipt['human_review_follow_up_count'], 25)
        self.assertEqual(receipt['human_review_decision_counts']['accept_observed_window'], 13)
        self.assertEqual(receipt['human_review_origin_run_id'], 'old')
        self.assertNotIn('pending_human_review_records', receipt['remaining_gates'])
        self.assertIn('adjudicate_human_revision_requests', receipt['remaining_gates'])
        self.assertIn('supplement_evidence_or_finalize_unknown_scope', receipt['remaining_gates'])
        self.assertFalse(receipt['scientific_acceptance_complete'])
        self.assertEqual(receipt['independently_scorable_count'], 0)

    def test_empty_submission_keeps_named_human_record_gate(self):
        receipt = progress_receipt('new', {'summary': {}}, {'summary': {'pending_task_count': 38, 'validated_label_count': 0}, 'validated': []})
        self.assertFalse(receipt['human_review_collection_complete'])
        self.assertIn('pending_human_review_records', receipt['remaining_gates'])


if __name__ == '__main__':
    unittest.main()
