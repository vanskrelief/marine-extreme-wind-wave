"""同刻路径补证的分支、缺失及真实冻结输入回算。"""
from copy import deepcopy
from pathlib import Path
import unittest

from src.member_b.evaluation_reader_v1 import load_evaluation
from src.member_d.p4_supplement_tracks_v1 import _witness, build_track_evidence


ROOT = Path(__file__).resolve().parents[1]


def node(key, hour, associated=True, known=True):
    return {'node_id': key, 'time_utc': f'2022-09-01T{hour:02d}:00:00Z',
            'track_known': known, 'associated_node': associated}


class SynchronousTrackTests(unittest.TestCase):
    def test_three_times_are_six_hours_not_nine(self):
        witness, counts = _witness([node(1, 0), node(2, 3), node(3, 6)],
                                  [{'source': 1, 'target': 2}, {'source': 2, 'target': 3}])
        self.assertEqual(witness['first_to_last_hours'], 6)
        self.assertTrue(witness['meets_support_rule'])
        self.assertEqual(witness['node_ids'], [1, 2, 3])
        self.assertEqual(counts[3], 3)

    def test_parallel_branches_are_never_added(self):
        nodes = [node(1, 0), node(2, 3), node(3, 3)]
        witness, _ = _witness(nodes, [{'source': 1, 'target': 2}, {'source': 1, 'target': 3}])
        self.assertEqual(len(witness['node_ids']), 2)
        self.assertFalse(witness['meets_support_rule'])

    def test_disconnected_times_do_not_form_a_support_path(self):
        witness, _ = _witness([node(1, 0), node(2, 3), node(3, 6)], [])
        self.assertEqual(len(witness['node_ids']), 1)
        self.assertFalse(witness['meets_support_rule'])

    def test_unknown_middle_point_breaks_path_and_is_not_extrapolated(self):
        nodes = [node(1, 0), node(2, 3, False, False), node(3, 6)]
        witness, _ = _witness(nodes, [{'source': 1, 'target': 2}, {'source': 2, 'target': 3}])
        self.assertEqual(len(witness['node_ids']), 1)
        self.assertFalse(witness['meets_support_rule'])

    def test_six_hour_edge_cannot_skip_an_unknown_three_hour_time(self):
        with self.assertRaisesRegex(ValueError, 'three-hour'):
            _witness([node(1, 0), node(2, 6)], [{'source': 1, 'target': 2}])

    def test_real_frozen_nodes_masks_areas_distances_and_paths_roundtrip(self):
        bundle = load_evaluation(ROOT)
        tasks = bundle.json('reference/tasks.json')
        records = build_track_evidence(ROOT, bundle, tasks)
        self.assertEqual(len(records), 38)
        self.assertEqual(sum(row['applicability'].startswith('historical_') for row in records.values()), 36)
        candidates = [c for packet in records.values() for c in packet['candidates']]
        self.assertGreater(len(candidates), 36)
        self.assertTrue(any(c['missing_times_utc'] for c in candidates))
        self.assertTrue(any(c['status'] == 'supported' for c in candidates))
        for packet in records.values():
            if packet['applicability'].startswith('not_evaluated'):
                self.assertFalse(packet['candidates'])
                continue
            self.assertEqual(packet['validation']['status'], 'passed')
            self.assertFalse(packet['validation']['same_time_branch_nodes_summed'])
            for candidate in packet['candidates']:
                self.assertEqual(candidate['max_associated_path_nodes'], len(candidate['support_witness']['node_ids']))
                if candidate['status'] == 'supported':
                    self.assertGreaterEqual(candidate['support_witness']['first_to_last_hours'], 6)
                for row in candidate['nodes']:
                    self.assertEqual(len(row['geometry']['cells_lat_lon']), row['cell_count'])
                    if not row['track_known']:
                        self.assertIsNone(row['point'])
                        self.assertIsNone(row['area_fraction_within_radius'])
                        self.assertIsNone(row['minimum_center_distance_km'])

    def test_changed_task_fingerprint_is_rejected(self):
        bundle = load_evaluation(ROOT)
        task = deepcopy(bundle.json('reference/tasks.json')[0])
        task['task_fingerprint'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'changed parent'):
            build_track_evidence(ROOT, bundle, [task])


if __name__ == '__main__':
    unittest.main()
