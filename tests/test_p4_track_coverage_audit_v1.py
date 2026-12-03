"""覆盖边界不等于气旋生灭；内部缺口、真实原CSV及分支计数独立验证。"""
from pathlib import Path
import unittest

from src.member_d.p4_track_coverage_audit_v1 import build_audit, classify_coverage


ROOT = Path(__file__).resolve().parents[1]


def point(hour):
    return {'valid_time_utc': f'2022-09-01T{hour:02d}:00:00Z', 'point_id': f'fixture-{hour}', 'source_ref': {}}


class CoverageAuditTests(unittest.TestCase):
    def test_before_and_after_are_source_range_only_without_inferred_position(self):
        for target, expected in [('2022-09-01T00:00:00Z', 'before_first_archived_fix'),
                                 ('2022-09-01T12:00:00Z', 'after_last_archived_fix')]:
            row = classify_coverage([point(3), point(9)], target)
            self.assertEqual(row['classification'], expected)
            self.assertFalse(row['target_position_inferred'])
            self.assertFalse(row['source_position_available_under_frozen_rule'])
            self.assertEqual(row['hours_outside_archived_source_range'], 3)

    def test_exact_and_six_hour_bracket_have_source_evidence(self):
        for target, expected in [('2022-09-01T03:00:00Z', 'exact_source_fix'),
                                 ('2022-09-01T06:00:00Z', 'bounded_source_interval')]:
            row = classify_coverage([point(3), point(9)], target)
            self.assertEqual(row['classification'], expected)
            self.assertTrue(row['source_position_available_under_frozen_rule'])
            self.assertFalse(row['target_position_inferred'])

    def test_internal_nine_hour_gap_is_not_interpolated_or_misclassified_as_outside(self):
        row = classify_coverage([point(0), point(9)], '2022-09-01T03:00:00Z')
        self.assertEqual(row['classification'], 'internal_source_gap_exceeds_frozen_limit')
        self.assertEqual(row['bracket_gap_hours'], 9)
        self.assertFalse(row['source_position_available_under_frozen_rule'])
        self.assertEqual(len(row['source_bracket']), 2)

    def test_absent_source_is_not_a_far_distance_claim(self):
        row = classify_coverage([], '2022-09-01T03:00:00Z')
        self.assertEqual(row['classification'], 'no_frozen_source_fixes')
        self.assertFalse(row['target_position_inferred'])
        self.assertNotIn('latitude', row)
        self.assertNotIn('distance_km', row)

    def test_duplicate_or_unzoned_source_times_rejected(self):
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            classify_coverage([point(0), point(0)], '2022-09-01T03:00:00Z')
        with self.assertRaisesRegex(ValueError, 'timezone'):
            classify_coverage([point(0)], '2022-09-01T03:00:00')

    def test_real_all_36_events_original_rows_verified_missing_times_separate_from_branches(self):
        report = build_audit(ROOT)
        summary = report['summary']
        self.assertEqual(summary['historical_event_count'], 36)
        self.assertEqual(summary['historical_candidate_link_count'], 102)
        self.assertEqual(summary['used_source_track_count'], 19)
        self.assertEqual(summary['candidate_links_with_missing_times'], 43)
        self.assertEqual(summary['missing_time_classification_counts'],
                         {'before_first_archived_fix': 290, 'after_last_archived_fix': 252})
        self.assertEqual(summary['missing_event_candidate_time_count'], 542)
        self.assertEqual(summary['missing_branch_node_count'], 552)
        self.assertEqual(summary['internal_source_gap_missing_time_count'], 0)
        self.assertEqual(summary['focus_candidate_link_count'], 10)
        self.assertTrue(all(row['raw_row_verification']['all_source_rows_of_this_storm_preserved'] for row in report['tracks']))
        self.assertTrue(all(not row['target_position_inferred'] for candidate in report['candidates'] for row in candidate['per_time']))
        self.assertTrue(report['scope']['outside_first_or_last_fix_does_not_establish_no_cyclone'])


if __name__ == '__main__':
    unittest.main()
