"""扩窗证据不能继承旧窗口签认；归档必须拒绝载荷篡改。"""
from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest

from src.member_b.stage3_handoff_reader import canonical_id
from src.member_d.boundary_evidence_v1 import BoundaryEvidenceData, SCHEMA, json_bytes, make_review_items
from src.member_d.p4_boundary_association_v1 import event_identity


class WindowReferenceTests(unittest.TestCase):
    def evidence(self):
        summary = {'temporal_event_impacts': [{'event_id': 'old-catalog',
            'new_source_event_refs': [{'run_directory': 'new/run', 'manifest_sha256': 'new-sha', 'event_id': 'C004'}],
            'matched_extended_event_ids': ['C004'], 'after': [{'start_utc': '2022-09-01T00:00:00Z'}],
            'remaining_flags': ['spatial_boundary_touched']}]}
        association = {'cases': [{'source_run_manifest_ref': {'path': 'new/run/manifest.json', 'sha256': 'new-sha'},
            'source_event_mapping': [{'event_id': 'new-boundary-event', 'source_event_id': 'C004',
                                      'original_catalog_ids': ['old-catalog']}],
            'result': {'events': [{'event_id': 'new-boundary-event', 'supported_storm_ids': ['202212']}]}}]}
        reference = {'records': [{'catalog_id': 'old-catalog', 'task_id': 'REF-old',
            'observed_window': {'start_utc': '2022-09-02T00:00:00Z'},
            'raw_latest_human': {'reviewed_task_fingerprint': 'old-fingerprint',
                                 'label': {'decision': 'needs_revision', 'notes': '中心远'}},
            'dependency_metadata': {'evaluation_group_id': 'same-process'}}]}
        return summary, association, reference

    def test_raw_disagreement_retained_and_new_window_unlabelled(self):
        summary, association, reference = self.evidence()
        original = deepcopy(reference)
        row = make_review_items(summary, association, reference)['items'][0]
        self.assertEqual(reference, original)
        self.assertEqual(row['original_raw_latest_human'], original['records'][0]['raw_latest_human'])
        self.assertIsNone(row['new_human_label'])
        self.assertFalse(row['human_reference_transferred'])
        self.assertFalse(row['independent_scoring_enabled'])
        self.assertEqual(row['dependency_metadata']['evaluation_group_id'], 'same-process')

    def test_same_event_sequence_new_run_or_window_requires_new_identity(self):
        self.assertNotEqual(event_identity('old-sha', 'C004'), event_identity('new-sha', 'C004'))
        args = self.evidence()
        before = make_review_items(*args)['items'][0]['evidence_fingerprint']
        args[0]['temporal_event_impacts'][0]['after'][0]['start_utc'] = '2022-08-31T00:00:00Z'
        after = make_review_items(*args)['items'][0]['evidence_fingerprint']
        self.assertNotEqual(before, after)

    def test_mismatched_new_event_mapping_is_rejected(self):
        summary, association, reference = self.evidence()
        association['cases'][0]['source_event_mapping'][0]['source_event_id'] = 'C005'
        with self.assertRaisesRegex(ValueError, 'mapping'):
            make_review_items(summary, association, reference)


class ReaderTamperTests(unittest.TestCase):
    def make_release(self, folder):
        names = ('sources.json', 'boundary_report.json', 'review_items.json', 'temporal_summary.json',
                 'association.json', 'numeric_audit.json', 'download_status.json', 'README.md')
        payloads = {name: b'{}\n' for name in names}
        for name, content in payloads.items():
            (folder/name).write_bytes(content)
        files = {name: hashlib.sha256(content).hexdigest() for name, content in payloads.items()}
        identity = {'schema_version': SCHEMA, 'payload_sha256': files}
        (folder/'manifest.json').write_bytes(json_bytes({'schema_version': SCHEMA, 'status': 'complete',
            'run_id': canonical_id(identity), 'identity': identity, 'files': files}))
        return folder/'manifest.json'

    def test_edited_payload_rejected_even_with_intact_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            entry = self.make_release(folder)
            BoundaryEvidenceData(entry)
            (folder/'review_items.json').write_text('{"new_human_label":"accept"}', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'payload changed'):
                BoundaryEvidenceData(entry)

    def test_unlisted_file_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            entry = self.make_release(folder)
            (folder/'forged-label.json').write_bytes(b'{}')
            with self.assertRaisesRegex(ValueError, 'unlisted'):
                BoundaryEvidenceData(entry)


if __name__ == '__main__':
    unittest.main()
