"""P4-02 依赖组的真实源回归与合成边界，不把结构候选冒充已审核独立样本。"""
from copy import deepcopy
import csv
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
import xarray as xr

from src.member_b.evaluation_groups_v1 import (
    ROOT, build_evaluation_groups, load_historical_member_evidence, overlap_evidence,
)
from src.member_b.stage3_handoff_reader import digest, read_json
from src.member_b.typhoon_link_reader import load_association


def fixture(key, *, case=None, role='holdout', storm=None, supported=None, cells=None, status='single_candidate_support'):
    case = case or key + '-case'
    source_key = case + ':run:' + key
    event = {'catalog_id': key, 'role': role,
             'source_members': [{'source_key': source_key, 'case_id': case, 'source_run_id': 'run', 'source_event_id': key}]}
    member = {'catalog_id': key, 'source_key': source_key, 'case_id': case,
              'source_storm_id': storm or '', 'source_run_id': 'run', 'source_event_id': key,
              'source_role': role, 'cells': frozenset(cells or [(0, 0, 0), (3, 0, 0), (6, 0, 0)]),
              'rule_version': 'rule1', 'threshold_mode': 'p95', 'baseline_id': 'base1'}
    association = {'event_id': key, 'association_status': status,
                   'supported_storm_ids': [supported] if isinstance(supported, str) else supported or []}
    return event, member, association


class EvaluationGroupTests(unittest.TestCase):
    def run_cases(self, records, **kwargs):
        return build_evaluation_groups({'events': [row[0] for row in records]},
                                       [row[1] for row in records], [row[2] for row in records], **kwargs)

    def test_exact_cross_role_duplicate_keeps_both_catalog_ids_and_propagates_development(self):
        result = self.run_cases([fixture('A', role='development', storm='S1'), fixture('B', storm='S2')])
        self.assertEqual(len(result['groups']), 1)
        self.assertEqual(result['groups'][0]['catalog_ids'], ['A', 'B'])
        self.assertEqual(result['groups'][0]['split_role'], 'development')
        self.assertFalse(result['groups'][0]['physical_event_identity_asserted'])
        self.assertEqual(result['summary']['cross_role_duplicate_source_pair_count'], 1)
        self.assertEqual(result['summary']['original_holdout_development_contaminated_count'], 1)

    def test_duplicate_requires_three_common_times_and_eighty_percent_containment(self):
        a = fixture('A')[1]
        b = fixture('B', cells=[(0, 0, 0), (3, 0, 0), (9, 0, 0)])[1]
        self.assertFalse(overlap_evidence(a, b)['duplicate'])
        b['cells'] = frozenset([(0, 0, 0), (3, 0, 0), (6, 0, 0), (9, 0, 0)])
        self.assertTrue(overlap_evidence(a, b)['duplicate'])
        a['baseline_id'] = 'different'
        self.assertFalse(overlap_evidence(a, b)['duplicate'])

    def test_case_window_dependency_is_not_a_same_physical_event_claim(self):
        result = self.run_cases([fixture('A', case='window', role='development', storm='old-name', supported='actual-1'),
                                 fixture('B', case='window', storm='old-name', supported='actual-2',
                                         cells=[(30, 40, 200), (33, 40, 200), (36, 40, 200)])])
        self.assertEqual(len(result['groups']), 1)
        group = result['groups'][0]
        self.assertEqual(group['supported_storm_ids'], ['actual-1', 'actual-2'])
        self.assertEqual(group['split_role'], 'development')
        self.assertTrue(all(row['case_window_contains_other_supported_storm'] for row in result['members']))
        self.assertTrue(all(not edge['physical_identity_claim'] for edge in result['edges']))

    def test_source_storm_across_windows_and_supported_storm_both_prevent_split(self):
        rows = [fixture('A', storm='legacy', role='development', supported='actual'),
                fixture('B', storm='legacy', cells=[(100, 40, 200)]),
                fixture('C', storm='other', supported='actual', cells=[(200, -40, -200)])]
        result = self.run_cases(rows)
        self.assertEqual(len(result['groups']), 1)
        self.assertEqual(result['groups'][0]['split_role'], 'development')
        self.assertEqual(len(result['groups'][0]['catalog_ids']), 3)

    def test_unknown_and_multi_support_require_reference_review_without_isolating_whole_group(self):
        for status, supported in [('unknown', []), ('multiple_candidate_support', ['S1', 'S2'])]:
            result = self.run_cases([fixture('A', status=status, supported=supported)])
            self.assertFalse(result['groups'][0]['quarantine'])
            self.assertEqual(result['groups'][0]['split_role'], 'holdout_candidate')
            self.assertTrue(result['members'][0]['reference_review_needed'])
            self.assertFalse(result['members'][0]['eligible_independent_scoring'])
            self.assertEqual(result['review_queue'][0]['review_kind'], 'reference')

    def test_possible_overlap_between_hard_groups_quarantines_and_does_not_claim_duplicate(self):
        a = fixture('A', cells=[(0, 0, 0), (3, 0, 0), (6, 0, 0)])
        b = fixture('B', cells=[(3, 0, 0), (9, 0, 0), (12, 0, 0)])
        result = self.run_cases([a, b])
        self.assertEqual(len(result['groups']), 1)
        self.assertTrue(result['groups'][0]['quarantine'])
        self.assertEqual(result['duplicate_pairs'], [])
        self.assertTrue(any(row['review_kind'] == 'dependency' for row in result['review_queue']))

    def test_weak_shared_cells_below_possible_threshold_still_block_independence(self):
        a = fixture('A', cells=[(hour, 0, 0) for hour in range(0, 30, 3)])
        b = fixture('B', cells=[(hour, 40, 40) for hour in range(0, 30, 3)] + [(0, 0, 0)])
        result = self.run_cases([a, b])
        edge = next(row for row in result['edges'] if row['relation'] == 'possible_source_mask_overlap')
        self.assertFalse(edge['evidence']['meets_possible_containment_threshold'])
        self.assertTrue(result['groups'][0]['quarantine'])

    def test_ambiguous_overlap_inside_known_case_dependency_does_not_quarantine(self):
        a = fixture('A', case='window', cells=[(0, 0, 0), (3, 0, 0), (6, 0, 0)])
        b = fixture('B', case='window', cells=[(3, 0, 0), (9, 0, 0), (12, 0, 0)])
        result = self.run_cases([a, b])
        self.assertFalse(result['groups'][0]['quarantine'])
        self.assertEqual(len(result['groups']), 1)

    def test_potential_temporal_bridge_has_distance_gap_evidence_and_quarantine(self):
        a = fixture('A', role='development')
        b = fixture('B', cells=[(9, 0, 2), (12, 0, 2), (15, 0, 2)])
        result = self.run_cases([a, b])
        edge = next(row for row in result['edges'] if row['relation'] == 'possible_temporal_spatial_bridge')
        self.assertEqual(edge['evidence']['sampled_gap_hours'], 3)
        self.assertLess(edge['evidence']['endpoint_minimum_distance_km'], 112)
        self.assertTrue(result['groups'][0]['quarantine'])
        self.assertEqual(result['groups'][0]['split_role'], 'development')

    def test_distant_or_long_gap_events_remain_separate_dependency_groups(self):
        a = fixture('A')
        for cells in ([(9, 60, 60)], [(40, 0, 0)]):
            result = self.run_cases([a, fixture('B', cells=cells)])
            self.assertEqual(len(result['groups']), 2)

    def test_dateline_bridge_uses_periodic_shortest_distance(self):
        result = self.run_cases([fixture('A', cells=[(0, 0, 358)]), fixture('B', cells=[(3, 0, -358)])])
        self.assertEqual(len(result['groups']), 1)
        self.assertTrue(result['groups'][0]['quarantine'])

    def test_transitive_dependency_group_does_not_merge_physical_event_ids(self):
        rows = [fixture('A', case='first', role='development', storm='S1'),
                fixture('B', case='first', storm='S2', cells=[(100, 0, 0)]),
                fixture('C', case='last', storm='S2', cells=[(200, 40, 40)])]
        result = self.run_cases(rows)
        self.assertEqual(result['groups'][0]['catalog_ids'], ['A', 'B', 'C'])
        self.assertEqual(result['summary']['confirmed_duplicate_source_pair_count'], 0)
        self.assertTrue(all(row['split_role'] == 'development' for row in result['members']))

    def test_forecast_versions_in_same_family_stay_together_and_unassigned(self):
        forecast = [{'event_version_id': 'F1', 'forecast_family_id': 'family', 'cycle_id': 'C1'},
                    {'event_version_id': 'F2', 'forecast_family_id': 'family', 'cycle_id': 'C2'}]
        result = self.run_cases([], forecast_versions=forecast)
        self.assertEqual(len(result['groups']), 1)
        self.assertEqual(result['groups'][0]['forecast_event_version_ids'], ['F1', 'F2'])
        self.assertTrue(all(row['split_role'] == 'forecast_unassigned' for row in result['members']))
        self.assertEqual(result['summary']['independently_scorable_count'], 0)

    def test_different_forecast_family_ids_with_mask_overlap_are_not_independent(self):
        forecast = [{'event_version_id': 'F1', 'forecast_family_id': 'family1', 'cells': [('2026-01-01T00:00:00Z', 20, 120)]},
                    {'event_version_id': 'F2', 'forecast_family_id': 'family2', 'cells': [('2026-01-01T00:00:00Z', 20, 120)]}]
        result = self.run_cases([], forecast_versions=forecast)
        self.assertEqual(len(result['groups']), 1)
        self.assertTrue(result['groups'][0]['quarantine'])

    def test_forecast_supported_storm_links_dependency_but_not_into_historical_test(self):
        result = self.run_cases([fixture('A', supported='S1')], forecast_versions=[{
            'event_version_id': 'F1', 'forecast_family_id': 'family', 'supported_storm_ids': ['S1']}])
        self.assertEqual(len(result['groups']), 1)
        f = next(row for row in result['members'] if row['chain'] == 'forecast')
        self.assertEqual(f['split_role'], 'forecast_unassigned')
        self.assertEqual(f['group_split_role'], 'holdout_candidate')
        self.assertFalse(f['eligible_independent_scoring'])

    def test_retrospective_forecast_support_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Retrospective'):
            self.run_cases([], forecast_versions=[{'event_version_id': 'F1', 'availability_mode': 'retrospective_issued_as_of'}])

    def test_forecast_explicit_catalog_reference_is_dependency_not_scoring_label(self):
        result = self.run_cases([fixture('A', role='development')], forecast_versions=[{
            'event_version_id': 'F1', 'catalog_id': 'A'}])
        self.assertEqual(len(result['groups']), 1)
        self.assertEqual(result['groups'][0]['split_role'], 'development')
        self.assertFalse(result['members'][1]['eligible_independent_scoring'])
        with self.assertRaisesRegex(ValueError, 'unknown catalog'):
            self.run_cases([], forecast_versions=[{'event_version_id': 'F1', 'catalog_id': 'absent'}])

    def test_reviewed_uncertain_cross_family_assignment_is_quarantined(self):
        result = self.run_cases([], forecast_versions=[{'event_version_id': 'F1'}, {'event_version_id': 'F2'}],
            reviewed_links=[{'left_event_id': 'F1', 'right_event_id': 'F2', 'decision': 'uncertain_dependency', 'review_id': 'R1'}])
        self.assertEqual(len(result['groups']), 1)
        self.assertTrue(result['groups'][0]['quarantine'])

    def test_manual_dependency_or_independence_review_has_explicit_effect(self):
        rows = [fixture('A'), fixture('B', cells=[(100, 40, 200)])]
        result = self.run_cases(rows, reviewed_links=[{'left_event_id': 'A', 'right_event_id': 'B', 'decision': 'same_dependency'}])
        self.assertEqual(len(result['groups']), 1)
        result = self.run_cases([fixture('A'), fixture('B', cells=[(3, 0, 0), (9, 0, 0)])],
            reviewed_links=[{'left_event_id': 'A', 'right_event_id': 'B', 'decision': 'independent'}])
        self.assertEqual(len(result['groups']), 2)
        conflict = self.run_cases([fixture('A', case='case'), fixture('B', case='case')],
            reviewed_links=[{'left_event_id': 'A', 'right_event_id': 'B', 'decision': 'independent'}])
        self.assertTrue(conflict['groups'][0]['quarantine'])

    def test_all_source_members_are_required_and_original_inputs_stay_unchanged(self):
        rows = [fixture('A'), fixture('B', cells=[(100, 40, 200)])]
        before = deepcopy(rows)
        result = self.run_cases(rows)
        self.assertEqual(rows, before)
        json.dumps(result, allow_nan=False)
        with self.assertRaisesRegex(ValueError, 'Every original source member'):
            build_evaluation_groups({'events': [rows[0][0]]}, [], [rows[0][2]])

    def test_order_invariance_of_groups_and_evidence(self):
        rows = [fixture('A', case='case', role='development'), fixture('B', case='case'),
                fixture('C', cells=[(100, 40, 200)])]
        self.assertEqual(self.run_cases(rows), self.run_cases(list(reversed(rows))))

    def test_zero_events_is_valid_and_unknown_association_is_preserved(self):
        result = self.run_cases([])
        self.assertEqual(result['groups'], [])
        self.assertEqual(result['summary']['catalog_event_count'], 0)
        event, member, _ = fixture('A')
        result = build_evaluation_groups({'events': [event]}, [member], [])
        self.assertEqual(result['members'][0]['association_status'], 'unknown')

    def test_real_frozen_36_catalogs_39_sources_form_eight_dependency_groups(self):
        catalog = read_json(ROOT / 'outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json')
        evidence = load_historical_member_evidence(catalog)
        self.assertEqual(evidence['graph_mask_consistency'], 'passed')
        self.assertEqual(len(evidence['members']), 39)
        result = build_evaluation_groups(catalog, evidence, load_association().events())
        summary = result['summary']
        self.assertEqual(summary['catalog_event_count'], 36)
        self.assertEqual(summary['dependency_group_count'], 8)
        self.assertEqual(summary['confirmed_duplicate_source_pair_count'], 6)
        self.assertEqual(summary['cross_role_duplicate_source_pair_count'], 3)
        self.assertEqual(summary['original_holdout_development_contaminated_count'], 5)
        self.assertEqual(summary['structural_holdout_candidate_count'], 11)
        self.assertEqual(summary['independently_scorable_count'], 0)
        self.assertEqual({row['catalog_id'] for row in catalog['events']},
                         {row['catalog_id'] for row in result['members']})
        nan = [row for row in result['members'] if 'NANMADOL202214' in row['source_case_ids']]
        self.assertEqual(len(nan), 5)
        self.assertTrue(all(row['split_role'] == 'development' for row in nan))


class HistoricalEvidenceLoaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root / 'outputs/case/run'
        (self.folder / 'region').mkdir(parents=True)
        times = np.array(['2020-01-01T00', '2020-01-01T03', '2020-01-01T06'], dtype='datetime64[h]')
        ds = xr.Dataset({'event_number': (('valid_time', 'latitude', 'longitude'), np.ones((3, 1, 1), dtype='int32')),
                         'component_id': (('valid_time', 'latitude', 'longitude'), np.arange(1, 4, dtype='int32').reshape(3, 1, 1))},
                        coords={'valid_time': times, 'latitude': [20.0], 'longitude': [120.0]},
                        attrs={'event_number_mapping': json.dumps({'1': 'SOURCE'})})
        ds.to_netcdf(self.folder / 'region/event_masks.nc', engine='h5netcdf')
        with (self.folder / 'region/nodes.csv').open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=['node_id', 't', 'event_id', 'cell_count'])
            writer.writeheader()
            writer.writerows({'node_id': index + 1, 't': index, 'event_id': 'SOURCE', 'cell_count': 1} for index in range(3))
        with (self.folder / 'region/edges.csv').open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=['source', 'target'])
            writer.writeheader()
            writer.writerows([{'source': 1, 'target': 2}, {'source': 2, 'target': 3}])
        event, _, _ = fixture('CAT', case='CASE')
        event['source_members'][0].update(source_event_id='SOURCE', source_key='CASE:run:SOURCE')
        self.catalog = {'events': [event], 'cases': [{'case_id': 'CASE', 'role': 'holdout', 'run_id': 'run',
                            'run_directory': 'outputs/case/run', 'coverage': {'storm_id': '202001'}}]}
        self.seal()

    def seal(self):
        artifacts = {path.relative_to(self.folder).as_posix(): digest(path)
                     for path in (self.folder / 'region').iterdir() if path.is_file()}
        path = self.folder / 'manifest.json'
        path.write_text(json.dumps({'status': 'complete', 'run_id': 'run', 'artifacts': artifacts}), encoding='utf-8')
        self.catalog['cases'][0]['run_manifest_sha256'] = digest(path)

    def test_original_graph_and_mask_evidence_is_read_and_referenced(self):
        result = load_historical_member_evidence(self.catalog, root=self.root)
        member = result['members'][0]
        self.assertEqual(member['source_storm_id'], '202001')
        self.assertEqual(len(member['cells']), 3)
        self.assertEqual(len(member['nodes']), 3)
        self.assertEqual(member['edges'], [{'source': 1, 'target': 2}, {'source': 2, 'target': 3}])
        self.assertEqual(len(member['source_refs']), 4)

    def test_changed_source_hash_is_rejected(self):
        (self.folder / 'region/nodes.csv').write_text('bad', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'missing or changed'):
            load_historical_member_evidence(self.catalog, root=self.root)

    def test_catalog_cannot_reference_another_run_or_unknown_mask_event(self):
        self.catalog['events'][0]['source_members'][0]['source_run_id'] = 'other'
        with self.assertRaisesRegex(ValueError, 'run identity'):
            load_historical_member_evidence(self.catalog, root=self.root)
        self.catalog['events'][0]['source_members'][0].update(source_run_id='run', source_event_id='UNKNOWN')
        with self.assertRaisesRegex(ValueError, 'uniquely map'):
            load_historical_member_evidence(self.catalog, root=self.root)

    def test_graph_event_must_match_mask_even_when_artifact_hashes_are_resealed(self):
        path = self.folder / 'region/nodes.csv'
        path.write_text(path.read_text(encoding='utf-8').replace('1,0,SOURCE,1', '1,0,OTHER,1'), encoding='utf-8')
        self.seal()
        with self.assertRaisesRegex(ValueError, 'graph and event mask disagree'):
            load_historical_member_evidence(self.catalog, root=self.root)

    def test_source_paths_cannot_escape_project_root(self):
        self.catalog['cases'][0]['run_directory'] = '../outside'
        with self.assertRaisesRegex(ValueError, 'escapes'):
            load_historical_member_evidence(self.catalog, root=self.root)


if __name__ == '__main__':
    unittest.main()
