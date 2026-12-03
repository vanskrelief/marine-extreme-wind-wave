"""连边敏感性中的时次、短分支和面积包含反例，不改冻结原图。"""
from copy import deepcopy
import unittest
from unittest.mock import patch

import numpy as np

from src.member_b.graph_containment_diagnostic_v1 import containment_edge, diagnose_case, graph_groups, pair_metrics


class ContainmentGateTests(unittest.TestCase):
    def setUp(self):
        self.full = {'minimum_smaller_area_containment': 1., 'terminal_absorption_only': True,
                     'minimum_original_source_path_nodes': 3, 'require_source_cell_subset': True}
        self.metrics = {'overlap_fraction': 1., 'shared_cells': 9, 'source_area_km2': 9.,
                        'target_area_km2': 322., 'source_original_outdegree': 0,
                        'source_original_path_nodes': 3, 'source_cells_subset_of_target': True}

    def test_terminal_contained_branch_can_enter_larger_object_without_centroid_gate(self):
        before = deepcopy(self.metrics)
        self.assertTrue(containment_edge(self.metrics, 3, self.full))
        self.assertEqual(before, self.metrics)

    def test_long_time_gap_cannot_be_bridged_even_with_identical_cells(self):
        for hours in (0, -3, 6, 9):
            self.assertFalse(containment_edge(self.metrics, hours, self.full))

    def test_short_island_and_already_continuing_branch_do_not_get_absorption_exception(self):
        for updates in ({'source_original_path_nodes': 2}, {'source_original_outdegree': 1},
                        {'source_area_km2': 400.}):
            self.assertFalse(containment_edge({**self.metrics, **updates}, 3, self.full))

    def test_near_or_partially_overlapping_is_not_full_containment(self):
        self.assertFalse(containment_edge({**self.metrics, 'overlap_fraction': .99, 'source_cells_subset_of_target': False}, 3, self.full))
        self.assertFalse(containment_edge({**self.metrics, 'shared_cells': 0}, 3, self.full))
        self.assertFalse(containment_edge({**self.metrics, 'shared_cells': 3}, 3, self.full))
        self.assertTrue(containment_edge({**self.metrics, 'overlap_fraction': .95}, 3,
                                        {**self.full, 'minimum_smaller_area_containment': .95, 'require_source_cell_subset': False}))

    def test_exact_cell_subset_is_not_lost_to_area_roundoff(self):
        self.assertTrue(containment_edge({**self.metrics, 'overlap_fraction': .9999999999999999}, 3, self.full))

    def test_spherical_area_containment_not_cell_count_fraction(self):
        area = np.array([1., 1., 9., 1.])
        lat, lon = np.zeros(4), np.arange(4)*.5
        a = {'cells': np.array([0, 1, 2]), 'area_km2': 11., 'latitude': 0., 'longitude': 1.}
        b = {'cells': np.array([0, 1, 3]), 'area_km2': 3., 'latitude': 0., 'longitude': .5}
        result = pair_metrics(a, b, area, lat, lon)
        self.assertAlmostEqual(result['overlap_fraction'], 2/3)
        self.assertEqual(result['shared_cells'], 2)
        self.assertEqual(result['nearest_cell_distance_km'], 0.)


class BranchGraphTests(unittest.TestCase):
    def test_new_absorption_edge_cannot_promote_a_short_branch_into_another_exception(self):
        # A has an original 3-node path; D->B has only 2 original nodes.
        # A->B may be added, but its new path must not make B->C eligible.
        lat, lon, area = np.zeros(81), np.arange(81)*.5, np.ones(81)
        definitions = [(1, 0, range(4), 1, 1, 'A'), (2, 1, range(4), 2, 1, 'A'),
                       (3, 2, range(4), 3, 0, 'A'), (4, 2, range(14, 18), 1, 1, None),
                       (5, 3, range(33), 2, 0, None), (6, 4, range(81), 1, 0, None)]
        nodes = []
        for key, ti, indexes, path_length, outdegree, event in definitions:
            cells = np.array(list(indexes))
            nodes.append({'node_id': key, 't': ti, 'time_utc': f'2020-01-01T{ti*3:02d}:00:00Z',
                          'cells': cells, 'cell_count': len(cells), 'area_km2': float(len(cells)),
                          'latitude': 0., 'longitude': float(lon[cells].mean()),
                          'path_length': path_length, 'outdegree': outdegree, 'event_id': event})
        baseline_edges = []
        for left, right in ((1, 2), (2, 3), (4, 5)):
            baseline_edges.append({'source': left, 'target': right, 'method': 'overlap',
                                   **pair_metrics(nodes[left-1], nodes[right-1], area, lat, lon)})
        rule = {'tracking': {'minimum_overlap': .2, 'maximum_centroid_distance_km_when_overlapping': 200,
                             'fallback_centroid_distance_km': 150, 'fallback_minimum_cell_center_distance_km': 80,
                             'fallback_minimum_area_ratio': .25},
                'minimum_consecutive_nodes_on_directed_path': 3, 'minimum_sampled_span_hours': 6}
        policy = {'name': 'terminal_full', 'minimum_smaller_area_containment': 1.,
                  'require_source_cell_subset': True, 'terminal_absorption_only': True,
                  'minimum_original_source_path_nodes': 3}
        with patch('src.member_b.graph_containment_diagnostic_v1.load_case',
                   return_value=(nodes, baseline_edges, rule, area, lat, lon, [], [{'event_id': 'A'}])):
            result = diagnose_case(None, {'case_id': 'fixture', 'role': 'development', 'run_id': 'fixture'},
                                   {'variants': [policy], 'minimum_shared_cells': 4})
        added = {(e['source'], e['target']) for e in result['variants'][0]['added_edges']}
        self.assertEqual(added, {(3, 5)})
        self.assertNotIn((5, 6), added)

    def test_parallel_branches_cannot_be_summed_as_continuous_nodes(self):
        nodes = [{'node_id': 1, 't': 0}, {'node_id': 2, 't': 0}, {'node_id': 3, 't': 1}]
        groups = graph_groups(nodes, {(1, 3), (2, 3)})
        self.assertEqual(groups[0]['longest_path_nodes'], 2)
        self.assertFalse(groups[0]['retained'])

    def test_three_consecutive_nodes_span_six_hours(self):
        nodes = [{'node_id': i+1, 't': i} for i in range(3)]
        result = graph_groups(nodes, {(1, 2), (2, 3)})[0]
        self.assertTrue(result['retained'])
        self.assertEqual(result['sampled_span_hours'], 6)

    def test_nonadjacent_graph_edge_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'nonadjacent'):
            graph_groups([{'node_id': 1, 't': 0}, {'node_id': 2, 't': 2}], {(1, 2)})


if __name__ == '__main__':
    unittest.main()
