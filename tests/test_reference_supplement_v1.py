"""二轮任务范围、NA适用性与冻结包的完整性；测试意见均为合成样本。"""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from src.member_b.stage3_handoff_reader import canonical_id, digest
from src.member_b.publish_evaluation_v1 import write_json
from src.member_d.reference_labels_v1 import task_fingerprint, validate_human_labels
from src.member_d.publish_reference_supplement_v1 import make_supplement_tasks
from src.member_d.reference_supplement_reader_v1 import SCHEMA, REQUIRED, SupplementData


FIELDS = ('timing', 'footprint', 'typhoon_support', 'event_type')


def source_task(key, decision, control=False):
    task = {'schema_version': 'human-reference-tasks-v1.0', 'task_id': key,
            'observed_window': {'start_utc': '2020-01-01T00:00:00Z', 'end_utc': '2020-01-01T06:00:00Z'},
            'machine_proposal': {'control_definition': {'type': 'wave_candidate'}} if control else {},
            'human_label': {'actor_type': 'human', 'decision': decision, 'notes': 'synthetic prior record only'}}
    if control:
        task['control_id'] = 'POINT-WIND-ONLY-27N125E'
    else:
        task['catalog_id'] = key
    task['task_fingerprint'] = task_fingerprint(task)
    return task


class RoundTwoScopeTests(unittest.TestCase):
    def setUp(self):
        self.protocol = {'review_scope': 'original_observed_window', 'control_applicability': {
            'POINT-WIND-ONLY-27N125E': {'timing': True, 'footprint': False, 'typhoon_support': False,
                'event_type': True, 'reason': 'point diagnostic excludes geographic footprint and attribution'}}}

    def label(self, task, **updates):
        row = {'task_id': task['task_id'], 'task_fingerprint': task['task_fingerprint'],
            'actor_type': 'human', 'reviewer': 'Synthetic reviewer only', 'decision': 'accept_observed_window',
            'reference_scope': 'observed_window', 'reviewed_at_utc': '2026-10-22T00:00:00Z',
            'field_decisions': {f: 'accept' if task.get('field_applicability', {}).get(f, True) else 'not_applicable' for f in FIELDS}}
        row.update(updates)
        return row

    def test_only_unresolved_tasks_selected_and_prior_opinion_is_not_new_approval(self):
        old = [source_task('A', 'accept_observed_window'), source_task('B', 'needs_revision'),
               source_task('C', 'insufficient_data')]
        frozen = deepcopy(old)
        tasks = make_supplement_tasks(old, {'B': {'sha256': 'x'}, 'C': {'sha256': 'y'}}, self.protocol)
        self.assertEqual([t['task_id'] for t in tasks], ['B', 'C'])
        self.assertEqual(tasks[0]['prior_human_label'], old[1]['human_label'])
        self.assertEqual(tasks[0]['human_label']['status'], 'pending')
        self.assertIsNone(tasks[0]['human_label']['reviewer'])
        self.assertNotEqual(tasks[0]['task_fingerprint'], old[1]['task_fingerprint'])
        self.assertEqual(old, frozen)
        self.assertEqual(validate_human_labels(tasks, [])['summary']['pending_task_count'], 2)

    def test_changed_evidence_changes_fingerprint_and_missing_packet_is_rejected(self):
        old = [source_task('B', 'needs_revision')]
        a = make_supplement_tasks(old, {'B': {'sha256': 'one'}}, self.protocol)[0]
        b = make_supplement_tasks(old, {'B': {'sha256': 'two'}}, self.protocol)[0]
        self.assertNotEqual(a['task_fingerprint'], b['task_fingerprint'])
        with self.assertRaisesRegex(ValueError, 'missing supplemental'):
            make_supplement_tasks(old, {}, self.protocol)

    def test_declared_control_na_can_be_accepted_but_never_grants_scoring(self):
        old = [source_task('CTRL', 'insufficient_data', control=True)]
        task = make_supplement_tasks(old, {'CTRL': {'sha256': 'x'}}, self.protocol)[0]
        result = validate_human_labels([task], [self.label(task)])
        self.assertFalse(result['rejected'])
        self.assertEqual(result['validated'][0]['field_decisions']['typhoon_support'], 'not_applicable')
        self.assertFalse(result['validated'][0]['eligible_independent_scoring'])
        self.assertFalse(task['field_applicability']['footprint'])

    def test_label_cannot_declare_itself_exempt_from_historical_fields(self):
        old = [source_task('B', 'needs_revision')]
        task = make_supplement_tasks(old, {'B': {'sha256': 'x'}}, self.protocol)[0]
        row = self.label(task)
        row['field_decisions']['typhoon_support'] = 'not_applicable'
        row['field_applicability'] = {'typhoon_support': False}
        result = validate_human_labels([task], [row])
        self.assertTrue(result['rejected'])
        self.assertIn('not_applicable_not_declared_by_frozen_task:typhoon_support', result['rejected'][0]['reasons'])

    def test_full_event_and_old_task_fingerprint_are_rejected(self):
        old = [source_task('B', 'needs_revision')]
        task = make_supplement_tasks(old, {'B': {'sha256': 'x'}}, self.protocol)[0]
        for row in [self.label(task, reference_scope='full_event'), self.label(task, task_fingerprint=old[0]['task_fingerprint'])]:
            self.assertTrue(validate_human_labels([task], [row])['rejected'])


class SupplementIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / 'release'; self.folder.mkdir()
        for name in REQUIRED:
            if name.endswith('.json'):
                write_json(self.folder / name, {'source_refs': []} if name == 'inputs.json' else {})
            else:
                (self.folder / name).write_text('test', encoding='utf-8')
        identity = {'schema_version': SCHEMA, 'parent': 'fixture'}
        self.manifest = {'schema_version': SCHEMA, 'status': 'complete', 'identity': identity,
            'run_id': canonical_id(identity), 'files': {name: digest(self.folder / name) for name in REQUIRED}}
        write_json(self.folder / 'manifest.json', self.manifest)

    def test_payload_changed_after_load_is_rejected(self):
        data = SupplementData(self.folder / 'manifest.json')
        write_json(self.folder / 'reference/tasks.json', ['changed'])
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            data.json('reference/tasks.json')

    def test_unlisted_file_and_changed_identity_are_rejected(self):
        self.manifest['identity']['parent'] = 'changed'
        write_json(self.folder / 'manifest.json', self.manifest)
        with self.assertRaisesRegex(ValueError, 'identity'):
            SupplementData(self.folder / 'manifest.json')

    def test_reader_is_standard_library_only_and_explicit_source_check_passes(self):
        SupplementData(self.folder / 'manifest.json').assert_sources(Path(self.temp.name))


if __name__ == '__main__':
    unittest.main()
