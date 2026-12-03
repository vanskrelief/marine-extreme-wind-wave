"""人工参考与程序建议隔离；全部具名记录均为合成测试，不能作项目人工验收。"""
from copy import deepcopy
import json
import unittest

from src.member_b.evaluation_groups_v1 import ROOT, build_evaluation_groups, load_historical_member_evidence
from src.member_b.stage3_handoff_reader import read_json
from src.member_b.typhoon_link_reader import load_association
from src.member_d.reference_labels_v1 import make_reference_tasks, task_fingerprint, validate_human_labels


START = '2024-09-13T00:00:00Z'
END = '2024-09-15T00:00:00Z'


class ReferenceLabelTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {'events': [{'catalog_id': 'CAT-A', 'role': 'holdout', 'start_utc': START, 'end_utc': END,
                                   'left_time_censored': True, 'right_time_censored': False,
                                   'spatial_boundary_touched': True, 'wind_peak': 35.5, 'wave_peak': 9.1,
                                   'maximum_instant_area_km2': 1234.5, 'graph_review_count': 1}]}
        self.grouping = {'members': [{'event_id': 'CAT-A', 'catalog_id': 'CAT-A', 'chain': 'historical',
                                     'evaluation_group_id': 'G1', 'split_role': 'holdout_candidate',
                                     'quarantine': False, 'reference_review_reasons': ['path_gap']} ]}
        self.association = [{'event_id': 'CAT-A', 'association_status': 'unknown', 'supported_storm_ids': [],
                             'candidate_storm_ids': ['202413', '202414'], 'candidate_coverage': 'partial'}]
        self.tasks = make_reference_tasks(self.catalog, self.grouping, self.association)

    def label(self, task=None, **updates):
        task = task or self.tasks[0]
        value = {'task_id': task['task_id'], 'task_fingerprint': task['task_fingerprint'], 'actor_type': 'human',
                 'decision': 'accept_observed_window', 'reviewer': 'Fixture Human Reviewer',
                 'reviewed_at_utc': '2026-10-22T12:00:00+08:00', 'reference_scope': 'observed_window',
                 'field_decisions': {field: 'accept' for field in ('timing', 'footprint', 'typhoon_support', 'event_type')},
                 'notes': 'Synthetic test record only; not project acceptance.'}
        value.update(updates)
        return value

    def test_one_immutable_task_per_original_catalog_and_categories_are_explicit(self):
        task = self.tasks[0]
        self.assertEqual(task['task_id'], 'REF-CAT-A')
        self.assertEqual(task['evaluation_group_id'], 'G1')
        self.assertEqual(task['split_role'], 'holdout_candidate')
        self.assertEqual(set(task['categories']), {'compound', 'path_unknown', 'multi_typhoon_candidates', 'boundary', 'graph_review'})
        self.assertEqual(task['observed_window']['wind_peak'], 35.5)
        self.assertEqual(task['boundary_flags'], ['left_time_censored', 'spatial_boundary_touched'])
        self.assertEqual(task['task_fingerprint'], task_fingerprint(task))

    def test_machine_suggestion_does_not_fill_any_human_signature(self):
        task = self.tasks[0]
        self.assertEqual(task['machine_proposal']['proposal_actor_type'], 'program')
        self.assertEqual(task['human_label']['status'], 'pending')
        for key in ('actor_type', 'reviewer', 'reviewed_at_utc', 'decision'):
            self.assertIsNone(task['human_label'][key])
        self.assertFalse(task['eligible_independent_scoring'])

    def test_no_human_labels_means_everything_remains_pending_and_unscorable(self):
        result = validate_human_labels(self.tasks, [])
        self.assertEqual(result['summary']['pending_task_count'], 1)
        self.assertEqual(result['summary']['validated_label_count'], 0)
        self.assertEqual(result['summary']['eligible_independent_scoring_count'], 0)

    def test_explicit_attributed_label_is_normalized_but_does_not_grant_scoring(self):
        result = validate_human_labels(self.tasks, [self.label()])
        row = result['validated'][0]
        self.assertEqual(row['status'], 'accepted_observed_window')
        self.assertEqual(row['reviewed_at_utc'], '2026-10-22T04:00:00Z')
        self.assertEqual(row['accepted_reference_scope'], 'observed_window')
        self.assertFalse(row['eligible_independent_scoring'])
        self.assertFalse(result['tasks'][0]['eligible_independent_scoring'])
        self.assertEqual(result['summary']['full_event_reference_count'], 0)

    def test_full_event_reference_is_rejected_for_flagged_and_unflagged_tasks(self):
        for flagged in (True, False):
            catalog = deepcopy(self.catalog)
            catalog['events'][0].update(left_time_censored=flagged, spatial_boundary_touched=flagged)
            tasks = make_reference_tasks(catalog, self.grouping, self.association)
            result = validate_human_labels(tasks, [self.label(tasks[0], reference_scope='full_event')])
            self.assertEqual(len(result['validated']), 0)
            self.assertIn('full_event_reference_requires_independent_supplementary_evidence_not_supported_in_v1', result['rejected'][0]['reasons'])
            self.assertEqual(result['tasks'][0]['human_label']['status'], 'pending')

    def test_boundary_diagnostic_does_not_silently_clear_original_flags_or_complete_lifetime(self):
        impact = {'event_id': 'CAT-A', 'boundary_influence_verified': True, 'remaining_flags': [],
                  'scope': 'fixed_48h_temporal_extension_only_not_full_lifetime_or_spatial_validation'}
        task = make_reference_tasks(self.catalog, self.grouping, self.association, [impact])[0]
        self.assertIn('left_time_censored', task['boundary_flags'])
        self.assertIn('spatial_boundary_touched', task['boundary_flags'])
        self.assertFalse(task['full_event_reference_available'])
        self.assertEqual(task['allowed_reference_scopes'], ['observed_window'])
        self.assertEqual(task['machine_proposal']['boundary_diagnostics'][0], impact)

    def test_partial_submission_keeps_unsubmitted_task_pending(self):
        catalog, grouping, association = deepcopy((self.catalog, self.grouping, self.association))
        catalog['events'].append({**catalog['events'][0], 'catalog_id': 'CAT-B'})
        grouping['members'].append({**grouping['members'][0], 'catalog_id': 'CAT-B', 'event_id': 'CAT-B'})
        association.append({**association[0], 'event_id': 'CAT-B'})
        tasks = make_reference_tasks(catalog, grouping, association)
        result = validate_human_labels(tasks, [self.label(tasks[0])])
        self.assertEqual(result['summary']['pending_task_count'], 1)
        self.assertEqual(result['tasks'][1]['human_label']['status'], 'pending')

    def test_blank_export_rows_remain_pending_without_being_fabricated_as_approval(self):
        row = {'task_id': self.tasks[0]['task_id'], 'task_fingerprint': self.tasks[0]['task_fingerprint'],
               'decision': None, 'reviewer': None, 'reviewed_at_utc': None, 'actor_type': 'human'}
        result = validate_human_labels(self.tasks, [row])
        self.assertEqual(result['summary']['skipped_pending_label_count'], 1)
        self.assertEqual(result['summary']['validated_label_count'], 0)
        self.assertEqual(result['tasks'][0]['human_label']['status'], 'pending')

    def test_missing_named_reviewer_actor_or_timezone_is_rejected(self):
        for update in ({'reviewer': ''}, {'reviewer': '   '}, {'reviewer': None},
                       {'actor_type': 'program'}, {'actor_type': None},
                       {'reviewed_at_utc': '2026-10-22T12:00:00'}, {'reviewed_at_utc': '2026-10-22'},
                       {'reviewed_at_utc': 'not-a-date'}):
            with self.subTest(update=update):
                result = validate_human_labels(self.tasks, [self.label(**update)])
                self.assertEqual(len(result['validated']), 0)
                self.assertEqual(result['tasks'][0]['human_label']['status'], 'pending')

    def test_acceptance_requires_explicit_observed_window_scope(self):
        result = validate_human_labels(self.tasks, [self.label(reference_scope=None)])
        self.assertIn('acceptance_requires_explicit_observed_window_scope', result['rejected'][0]['reasons'])

    def test_only_explicit_supported_decisions_are_accepted(self):
        for decision in ('needs_revision', 'insufficient_data'):
            result = validate_human_labels(self.tasks, [self.label(decision=decision, reference_scope=None)])
            self.assertEqual(result['validated'][0]['status'], decision)
            self.assertIsNone(result['validated'][0]['accepted_reference_scope'])
        for decision in ('approve', 'accepted', 'auto_accept'):
            result = validate_human_labels(self.tasks, [self.label(decision=decision)])
            self.assertEqual(result['summary']['validated_label_count'], 0)

    def test_overall_acceptance_requires_all_four_fields_to_be_explicitly_accepted(self):
        for fields in ({}, {'timing': 'accept'}, {'timing': 'accept', 'footprint': 'needs_revision',
                        'typhoon_support': 'accept', 'event_type': 'accept'}):
            result = validate_human_labels(self.tasks, [self.label(field_decisions=fields)])
            self.assertIn('overall_acceptance_requires_all_four_fields_accepted', result['rejected'][0]['reasons'])
        result = validate_human_labels(self.tasks, [self.label()])
        self.assertTrue(all(value == 'accept' for value in result['validated'][0]['field_decisions'].values()))

    def test_partial_field_reviews_and_corrections_remain_explicit_for_revision(self):
        label = self.label(decision='needs_revision', field_decisions={'timing': 'needs_revision'},
                           corrections={'timing': 'Candidate onset needs source verification.'})
        result = validate_human_labels(self.tasks, [label])
        row = result['validated'][0]
        self.assertEqual(row['field_decisions']['footprint'], 'unchecked')
        self.assertEqual(row['corrections']['timing'], label['corrections']['timing'])
        self.assertEqual(result['tasks'][0]['observed_window']['start_utc'], START)
        self.assertFalse(row['eligible_independent_scoring'])
        result = validate_human_labels(self.tasks, [self.label(decision='insufficient_data', notes='')])
        self.assertIn('revision_or_insufficient_data_requires_explanatory_notes', result['rejected'][0]['reasons'])

    def test_stale_or_unknown_task_and_duplicate_records_are_rejected(self):
        for row in (self.label(task_id='REF-missing'), self.label(task_fingerprint='0' * 64)):
            result = validate_human_labels(self.tasks, [row])
            self.assertEqual(result['summary']['rejected_label_count'], 1)
        result = validate_human_labels(self.tasks, [self.label(), self.label(decision='needs_revision')])
        self.assertEqual(result['summary']['rejected_label_count'], 2)
        self.assertEqual(result['summary']['pending_task_count'], 1)

    def test_task_fingerprint_binds_observed_evidence_and_machine_proposal(self):
        for mutate in ('window', 'machine'):
            tasks = deepcopy(self.tasks)
            if mutate == 'window':
                tasks[0]['observed_window']['wind_peak'] = 999
            else:
                tasks[0]['machine_proposal']['typhoon_association']['supported_storm_ids'] = ['invented']
            with self.assertRaisesRegex(ValueError, 'fingerprint mismatch'):
                validate_human_labels(tasks, [self.label()])

    def test_human_fields_do_not_change_frozen_task_identity_and_are_not_implicitly_retained(self):
        tasks = deepcopy(self.tasks)
        tasks[0]['human_label'].update(status='accepted', reviewer='untrusted prefilled actor')
        self.assertEqual(task_fingerprint(tasks[0]), self.tasks[0]['task_fingerprint'])
        result = validate_human_labels(tasks, [])
        self.assertEqual(result['tasks'][0]['human_label']['status'], 'pending')
        self.assertIsNone(result['tasks'][0]['human_label']['reviewer'])

    def test_development_controls_have_no_catalog_id_and_never_become_test_samples(self):
        controls = [{'id': 'CTRL1', 'type': 'non_typhoon_large_wave_candidate', 'window_utc': [START, END],
                     'status': 'candidate_only', 'reviewer': 'must not become a signature'}]
        tasks = make_reference_tasks(self.catalog, self.grouping, self.association, controls=controls)
        control = tasks[-1]
        self.assertNotIn('catalog_id', control)
        self.assertEqual(control['task_id'], 'CTRL-CTRL1')
        self.assertEqual(control['split_role'], 'development_diagnostic')
        self.assertEqual(control['human_label']['status'], 'pending')
        result = validate_human_labels(tasks, [self.label(control)])
        self.assertFalse(result['validated'][0]['eligible_independent_scoring'])
        self.assertFalse(result['tasks'][-1]['eligible_independent_scoring'])

    def test_control_without_observed_window_cannot_be_accepted_as_reference(self):
        task = make_reference_tasks([], {'members': []}, [], controls=[{'id': 'NO-DATA'}])[0]
        result = validate_human_labels([task], [self.label(task)])
        self.assertIn('task_observed_window_missing_or_invalid', result['rejected'][0]['reasons'])

    def test_unknown_graph_or_group_reference_is_never_silently_filled(self):
        with self.assertRaisesRegex(ValueError, 'no frozen dependency group'):
            make_reference_tasks(self.catalog, {'members': []}, self.association)
        with self.assertRaisesRegex(ValueError, 'unknown catalog'):
            make_reference_tasks(self.catalog, self.grouping, self.association, [{'event_id': 'missing'}])
        result = make_reference_tasks(self.catalog, self.grouping, [])
        self.assertEqual(result[0]['machine_proposal']['typhoon_association']['association_status'], 'unknown')

    def test_return_values_are_json_serializable_and_inputs_remain_unchanged(self):
        before = deepcopy((self.catalog, self.grouping, self.association, self.tasks))
        labels = [self.label()]
        labels_before = deepcopy(labels)
        result = validate_human_labels(self.tasks, labels)
        json.dumps(result, ensure_ascii=False, allow_nan=False)
        self.assertEqual(labels, labels_before)
        self.assertEqual((self.catalog, self.grouping, self.association, self.tasks), before)

    def test_extra_claims_in_export_cannot_override_scoring_gate_or_window(self):
        result = validate_human_labels(self.tasks, [self.label(eligible_independent_scoring=True,
                    reference_start_utc='1999-01-01T00:00:00Z', full_lifetime_confirmed=True)])
        row = result['validated'][0]
        self.assertNotIn('full_lifetime_confirmed', row)
        self.assertFalse(row['eligible_independent_scoring'])
        self.assertEqual(result['tasks'][0]['observed_window']['start_utc'], START)

    def test_graph_review_flag_from_boundary_impact_is_supported(self):
        catalog = deepcopy(self.catalog)
        catalog['events'][0]['graph_review_count'] = 0
        task = make_reference_tasks(catalog, self.grouping, self.association,
                                     [{'event_id': 'CAT-A', 'graph_review_count': 2}])[0]
        self.assertIn('graph_review', task['categories'])

    def test_real_catalog_generates_36_pending_reference_tasks(self):
        catalog = read_json(ROOT / 'outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json')
        association = load_association().events()
        grouping = build_evaluation_groups(catalog, load_historical_member_evidence(catalog), association)
        tasks = make_reference_tasks(catalog, grouping, association)
        self.assertEqual(len(tasks), 36)
        self.assertEqual(len({task['task_id'] for task in tasks}), 36)
        self.assertEqual(sum('boundary' in task['categories'] for task in tasks), 31)
        self.assertTrue(all(task['human_label']['status'] == 'pending' for task in tasks))
        self.assertTrue(all(not task['eligible_independent_scoring'] for task in tasks))
        self.assertEqual(sum('path_unknown' in task['categories'] for task in tasks), 5)


if __name__ == '__main__':
    unittest.main()
