"""P4-01 人工图夹具：校验关联证据语义，不替代真实数据科学验收。"""
import copy
from datetime import datetime, timedelta, timezone
import json
import unittest

import numpy as np

from src.member_b.typhoon_association_v2 import (
    associate_events, compare_association_methods, _distance,
)


START = datetime(2020, 8, 22, tzinfo=timezone.utc)


def stamp(hour):
    return (START + timedelta(hours=hour)).isoformat().replace('+00:00', 'Z')


def make_node(key, hour, cells=(0,), event_id='E1'):
    return {'node_id': key, 'event_id': event_id, 'time_utc': stamp(hour), 'cells': np.array(cells)}


def make_track(storm_id, hours, latitude=0.0, longitude=0.0, statuses=None, **extra):
    rows = []
    for index, hour in enumerate(hours):
        status = statuses[index] if statuses else 'exact'
        row = {'valid_time_utc': stamp(hour), 'status': status,
               'latitude': latitude, 'longitude': longitude,
               'method_version': 'fixture-alignment-1',
               'source_point_refs': [{'source_path': 'fixture.txt', 'source_sha256': 'abc', 'source_row': index + 1}]}
        if status == 'interpolated':
            row.update(source_gap_hours=6, interpolation_fraction=0.5)
            row['source_point_refs'].append({'source_path': 'fixture.txt', 'source_sha256': 'abc', 'source_row': index + 2})
        if status == 'missing':
            row.update(latitude=None, longitude=None, missing_reason='source_gap')
        rows.append(row)
    return {'track_id': storm_id + '-track', 'storm_id': storm_id, 'track_type': 'best_track',
            'source_refs': [{'source_path': 'fixture.txt', 'source_sha256': 'abc'}], 'alignment': rows, **extra}


class TyphoonAssociationV2Tests(unittest.TestCase):
    def setUp(self):
        self.nodes = [make_node(index + 1, index * 3) for index in range(5)]
        self.edges = [{'source': index, 'target': index + 1} for index in range(1, 5)]
        self.events = [{'event_id': 'E1', 'catalog_id': 'published-event', 'node_ids': list(range(1, 6))}]
        self.latitude = np.array([0.0, 0.0, 0.0])
        self.longitude = np.array([0.0, 20.0, -20.0])
        self.area = np.array([1.0, 1.0, 3.0])

    def run_case(self, tracks=None, method='bounded_interpolation', nodes=None, edges=None, events=None, **rules):
        return associate_events(self.events if events is None else events,
                                self.nodes if nodes is None else nodes, self.edges if edges is None else edges,
                                self.latitude, self.longitude, self.area,
                                [] if tracks is None else tracks, method=method, **rules)

    def test_known_source_times_can_follow_real_intermediate_three_hour_nodes(self):
        track = make_track('A', [0, 6, 12])
        result = self.run_case([track], method='source_times_only')
        link = result['links'][0]
        self.assertEqual(result['events'][0]['association_status'], 'single_candidate_support')
        self.assertEqual(link['support_node_ids'], [1, 3, 5])
        self.assertEqual(link['support_graph_node_ids'], [1, 2, 3, 4, 5])
        self.assertEqual(link['support_duration_hours'], 12)
        self.assertAlmostEqual(link['known_time_fraction'], 3 / 5)
        self.assertEqual(link['candidate_coverage'], 'partial')

    def test_source_times_cannot_cross_event_graph_break(self):
        result = self.run_case([make_track('A', [0, 6, 12])], method='source_times_only',
                               edges=[edge for edge in self.edges if edge['source'] != 2])
        self.assertEqual(result['links'][0]['max_associated_path_nodes'], 2)
        self.assertEqual(result['events'][0]['association_status'], 'unknown')

    def test_source_times_cannot_cross_more_than_six_hour_source_gap(self):
        nodes = [make_node(index + 1, index * 3) for index in range(9)]
        edges = [{'source': index, 'target': index + 1} for index in range(1, 9)]
        events = [{'event_id': 'E1', 'node_ids': list(range(1, 10))}]
        link = self.run_case([make_track('A', [0, 12, 24])], method='source_times_only',
                             nodes=nodes, edges=edges, events=events)['links'][0]
        self.assertEqual(link['max_associated_path_nodes'], 1)

    def test_source_time_with_known_failed_area_may_not_be_skipped(self):
        track = make_track('A', [0, 3, 6, 9, 12])
        track['alignment'][1]['longitude'] = 100
        track['alignment'][3]['longitude'] = 100
        link = self.run_case([track], method='source_times_only')['links'][0]
        self.assertEqual(link['max_associated_path_nodes'], 1)
        self.assertEqual(link['association_status'], 'insufficient_evidence')

    def test_branches_do_not_pool_supported_nodes_into_fake_path(self):
        nodes = [make_node(1, 0), make_node(2, 3), make_node(3, 3),
                 make_node(4, 6, (1,)), make_node(5, 6, (1,))]
        edges = [{'source': 1, 'target': 2}, {'source': 1, 'target': 3},
                 {'source': 2, 'target': 4}, {'source': 3, 'target': 5}]
        link = self.run_case([make_track('A', [0, 3, 6])], nodes=nodes, edges=edges)['links'][0]
        self.assertEqual(sum(row['associated_node'] for row in link['node_evidence']), 3)
        self.assertEqual(link['max_associated_path_nodes'], 2)
        self.assertEqual(link['association_status'], 'insufficient_evidence')

    def test_two_branches_at_each_time_cannot_switch_between_them(self):
        nodes = [make_node(1, 0), make_node(2, 0, (1,)), make_node(3, 3, (1,)),
                 make_node(4, 3), make_node(5, 6), make_node(6, 6, (1,))]
        edges = [{'source': 1, 'target': 3}, {'source': 3, 'target': 5},
                 {'source': 2, 'target': 4}, {'source': 4, 'target': 6}]
        events = [{'event_id': 'E1', 'node_ids': [1, 2, 3, 4, 5, 6]}]
        link = self.run_case([make_track('A', [0, 3, 6])], nodes=nodes, edges=edges, events=events)['links'][0]
        self.assertEqual(link['max_associated_path_nodes'], 1)
        self.assertEqual(link['known_event_times'], 3)
        self.assertEqual(link['event_time_count'], 3)

    def test_two_typhoons_keep_one_published_event(self):
        result = self.run_case([make_track('A', [0, 3, 6, 9, 12]), make_track('B', [0, 3, 6, 9, 12])])
        self.assertEqual(len(result['events']), 1)
        self.assertEqual(len(result['links']), 2)
        self.assertEqual(result['events'][0]['event_id'], 'E1')
        self.assertEqual(result['events'][0]['catalog_id'], 'published-event')
        self.assertEqual(result['events'][0]['association_status'], 'multiple_candidate_support')
        self.assertEqual(result['events'][0]['supported_storm_ids'], ['A', 'B'])

    def test_area_fraction_is_area_weighted_and_half_is_inclusive(self):
        nodes = [make_node(index + 1, index * 3, (0, 1)) for index in range(5)]
        result = self.run_case([make_track('A', [0, 3, 6, 9, 12])], nodes=nodes)
        self.assertEqual(result['links'][0]['node_evidence'][0]['area_fraction_within_radius'], 0.5)
        self.assertEqual(result['links'][0]['association_status'], 'supported')
        weighted = [make_node(index + 1, index * 3, (0, 2)) for index in range(5)]
        result = self.run_case([make_track('A', [0, 3, 6, 9, 12])], nodes=weighted)
        self.assertEqual(result['links'][0]['node_evidence'][0]['area_fraction_within_radius'], 0.25)
        self.assertEqual(result['links'][0]['association_status'], 'insufficient_evidence')

    def test_radius_boundary_is_inclusive(self):
        radius = float(_distance(np.array([0.0]), np.array([0.0]), 0, 1)[0])
        result = self.run_case([make_track('A', [0, 3, 6, 9, 12], longitude=1)], radius_km=radius)
        self.assertEqual(result['links'][0]['association_status'], 'supported')

    def test_dateline_wrap_uses_short_distance(self):
        self.longitude[0] = 179
        result = self.run_case([make_track('A', [0, 3, 6, 9, 12], longitude=-179)])
        link = result['links'][0]
        self.assertEqual(link['association_status'], 'supported')
        self.assertLess(link['node_evidence'][0]['minimum_center_distance_km'], 223)

    def test_no_candidates_and_all_missing_are_unknown(self):
        summary = self.run_case()['events'][0]
        self.assertEqual(summary['association_status'], 'unknown')
        self.assertEqual(summary['candidate_coverage'], 'no_candidates')
        self.assertEqual(summary['coverage_reason'], 'no_candidate_tracks_supplied')
        result = self.run_case([make_track('A', [0, 3, 6, 9, 12], statuses=['missing'] * 5)])
        self.assertEqual(result['events'][0]['association_status'], 'unknown')
        self.assertEqual(result['links'][0]['known_time_fraction'], 0)
        self.assertEqual(result['links'][0]['coverage_reason'], 'no_known_event_times')
        self.assertTrue(all(row['area_fraction_within_radius'] is None for row in result['links'][0]['node_evidence']))

    def test_full_non_support_is_insufficient_evidence_and_never_exclusion(self):
        result = self.run_case([make_track('A', [0, 3, 6, 9, 12], longitude=100)])
        self.assertEqual(result['events'][0]['association_status'], 'insufficient_evidence')
        self.assertEqual(result['events'][0]['candidate_coverage'], 'full')
        self.assertIs(result['events'][0]['excludes_typhoon'], False)
        self.assertIs(result['links'][0]['excludes_typhoon'], False)
        self.assertEqual(result['events'][0]['candidate_registry_completeness'], 'not_asserted')

    def test_unknown_candidate_coverage_is_preserved_despite_one_support(self):
        result = self.run_case([make_track('A', [0, 3, 6, 9, 12]), make_track('B', [], longitude=100)])
        summary = result['events'][0]
        self.assertEqual(summary['association_status'], 'single_candidate_support')
        self.assertEqual(summary['candidate_coverage'], 'partial')
        self.assertEqual(summary['candidate_count'], 2)
        self.assertFalse(summary['excludes_typhoon'])

    def test_interpolation_keeps_endpoint_provenance_and_differs_from_source_method(self):
        source = make_track('A', [0, 6])
        interpolated = make_track('A', [0, 3, 6], statuses=['exact', 'interpolated', 'exact'])
        nodes = self.nodes[:3]
        events = [{'event_id': 'E1', 'node_ids': [1, 2, 3]}]
        result = compare_association_methods(events, nodes, self.edges[:2], self.latitude, self.longitude, self.area,
                                             [source], [interpolated])
        self.assertIsNone(result['default_method'])
        self.assertTrue(result['comparisons'][0]['support_changed'])
        link = result['methods']['bounded_interpolation']['links'][0]
        evidence = link['node_evidence'][1]['point']
        self.assertEqual(len(evidence['source_point_refs']), 2)
        self.assertEqual(evidence['interpolation_version'], 'fixture-alignment-1')
        self.assertEqual(link['support_node_ids'], [1, 2, 3])
        self.assertEqual(link['support_duration_hours'], 6)

    def test_interpolated_points_are_unusable_for_source_only(self):
        track = make_track('A', [0, 3, 6, 9, 12], statuses=['exact', 'interpolated', 'exact', 'interpolated', 'exact'])
        link = self.run_case([track], method='source_times_only')['links'][0]
        self.assertEqual(link['support_node_ids'], [1, 3, 5])
        self.assertEqual(link['node_evidence'][1]['missing_reason'], 'source_time_not_exact')

    def test_oversized_interpolation_gap_and_extrapolation_are_unknown(self):
        track = make_track('A', [0, 3, 6, 9, 12], statuses=['interpolated'] * 5)
        for row in track['alignment']:
            row['source_gap_hours'] = 12
        result = self.run_case([track])
        self.assertEqual(result['links'][0]['known_event_times'], 0)
        for row in track['alignment']:
            row.update(source_gap_hours=6, interpolation_fraction=1.2)
        result = self.run_case([track])
        self.assertEqual(result['links'][0]['known_event_times'], 0)

    def test_points_outside_event_boundaries_do_not_extrapolate(self):
        result = self.run_case([make_track('A', [-3, 0, 12, 15])])
        link = result['links'][0]
        self.assertEqual(link['known_times_utc'], [stamp(0), stamp(12)])
        self.assertEqual(link['max_associated_path_nodes'], 1)
        self.assertEqual(link['association_status'], 'unknown')

    def test_inputs_remain_unchanged_and_result_is_json_serializable(self):
        tracks = [make_track('A', [0, 3, 6, 9, 12])]
        original_events, original_edges, original_tracks = copy.deepcopy((self.events, self.edges, tracks))
        original_cells = [node['cells'].copy() for node in self.nodes]
        result = self.run_case(tracks)
        self.assertEqual(self.events, original_events)
        self.assertEqual(self.edges, original_edges)
        self.assertEqual(tracks, original_tracks)
        for before, after in zip(original_cells, self.nodes):
            np.testing.assert_array_equal(before, after['cells'])
        json.dumps(result, allow_nan=False)

    def test_event_assignment_can_use_canonical_event_id(self):
        result = self.run_case([make_track('A', [0, 3, 6, 9, 12])], events=[{'event_id': 'E1'}])
        self.assertEqual(result['links'][0]['max_associated_path_nodes'], 5)

    def test_node_from_different_event_does_not_bridge(self):
        nodes = copy.deepcopy(self.nodes)
        nodes[1]['event_id'] = 'E2'
        link = self.run_case([make_track('A', [0, 6, 12])], method='source_times_only', nodes=nodes,
                             events=[{'event_id': 'E1'}])['links'][0]
        self.assertEqual(link['max_associated_path_nodes'], 2)
        self.assertNotIn(2, link['support_graph_node_ids'])

    def test_invalid_graph_time_step_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'one original event time step'):
            self.run_case([make_track('A', [0, 6, 12])], edges=[{'source': 1, 'target': 3}])

    def test_invalid_cells_duplicate_times_and_candidate_ids_are_rejected(self):
        nodes = copy.deepcopy(self.nodes)
        nodes[0]['cells'] = np.array([0, 0])
        with self.assertRaisesRegex(ValueError, 'unique'):
            self.run_case(nodes=nodes)
        track = make_track('A', [0, 0])
        with self.assertRaisesRegex(ValueError, 'Duplicate aligned track time'):
            self.run_case([track])
        with self.assertRaisesRegex(ValueError, 'Duplicate candidate track_id'):
            self.run_case([track, track])

    def test_empty_events_are_valid_and_no_nodes_remains_unknown(self):
        self.assertEqual(self.run_case(events=[])['links'], [])
        result = self.run_case([make_track('A', [0, 3, 6])], nodes=[], edges=[], events=[{'event_id': 'E1', 'node_ids': []}])
        self.assertEqual(result['events'][0]['association_status'], 'unknown')
        self.assertEqual(result['links'][0]['coverage_reason'], 'no_event_nodes')

    def test_duplicate_tracks_for_same_storm_do_not_duplicate_storm_identity(self):
        first = make_track('A', [0, 3, 6, 9, 12])
        second = copy.deepcopy(first)
        second['track_id'] = 'A-other-agency'
        result = self.run_case([first, second])
        summary = result['events'][0]
        self.assertEqual(summary['association_status'], 'single_candidate_support')
        self.assertEqual(summary['candidate_count'], 1)
        self.assertEqual(summary['candidate_track_count'], 2)

    def test_mapping_and_nested_point_inputs_are_supported(self):
        track = make_track('A', [0, 3, 6, 9, 12])
        for row in track['alignment']:
            row['point'] = {'latitude_deg_n': row.pop('latitude'), 'longitude_deg_e': row.pop('longitude'),
                            'point_kind': 'source_fix', 'source_point_refs': row['source_point_refs'],
                            'interpolation_version': row['method_version']}
        result = self.run_case({'A': track['alignment']})
        self.assertEqual(result['links'][0]['association_status'], 'supported')

    def test_operational_cutoff_and_possession_labels_survive_in_evidence(self):
        track = make_track('A', [0, 3, 6, 9, 12], track_type='operational_bulletin',
                           as_of_utc=stamp(0), issue_time_utc=stamp(-3), received_at_utc=None,
                           archived_at_utc=stamp(24), evidence_mode='retrospective_issued_as_of',
                           locally_held_at_as_of=None, availability_label='retrospective_issued_as_of_not_locally_held')
        link = self.run_case([track])['links'][0]
        self.assertEqual(link['as_of_utc'], stamp(0))
        self.assertEqual(link['evidence_mode'], 'retrospective_issued_as_of')
        self.assertIsNone(link['locally_held_at_as_of'])
        self.assertEqual(link['archived_at_utc'], stamp(24))


if __name__ == '__main__':
    unittest.main()
