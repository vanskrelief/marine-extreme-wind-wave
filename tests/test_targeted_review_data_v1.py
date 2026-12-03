"""Targeted review preserves actual data, unknowns, run identity and graph branches."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

import numpy as np
import xarray as xr

from src.member_d import targeted_review_data_v1 as target
from src.member_d.p4_supplement_grid_v1 import decode_field
from src.member_d.p4_supplement_tracks_v1 import _distances, _grid


ROOT = Path(__file__).resolve().parents[1]
SPATIAL = ROOT/'outputs/member_D_p4_02/spatial_boundary/releases'/target.SPATIAL_RUN/'manifest.json'
TEMPORAL = ROOT/'outputs/member_D_p4_02/boundary_revisions/releases'/target.TEMPORAL_RUN/'manifest.json'


def small_run():
    coords = {'valid_time': np.array(['2022-09-01T00', '2022-09-01T03', '2022-09-01T06'], dtype='datetime64[ns]'),
              'latitude': np.array([25., 25.5]), 'longitude': np.array([120., 120.5])}
    dims = ('valid_time', 'latitude', 'longitude')
    shape = (3, 2, 2)
    wind = np.full(shape, 10., dtype=np.float32); wind[2, 1, 1] = np.nan
    valid = np.ones(shape, dtype=np.uint8); valid[2, 1, 1] = 0
    cube = xr.Dataset({'u10_speed': (dims, wind), 'hs': (dims, np.full(shape, 3., dtype=np.float64)),
        'wind_valid': (dims, valid), 'wave_valid': (dims, np.ones(shape, dtype=np.uint8)),
        'joint_valid': (dims, valid)}, coords=coords)
    thresholds = xr.Dataset({'wind_threshold_ms': (dims, np.full(shape, 8., dtype=np.float32)),
                            'hs_threshold_m': (dims, np.full(shape, 2., dtype=np.float64))}, coords=coords)
    numbers = np.zeros(shape, dtype=np.int32); numbers[0, 0, 0] = 1; numbers[1, 0, 0] = 1; numbers[1, 0, 1] = 1
    components = np.zeros(shape, dtype=np.int32); components[0, 0, 0] = 1; components[1, 0, 0] = 2; components[1, 0, 1] = 3
    masks = xr.Dataset({'event_number': (dims, numbers), 'joint_valid': (dims, valid),
                        'component_id': (dims, components)}, coords=coords,
                       attrs={'event_number_mapping': json.dumps({'1': 'CASE-C001'})})
    nodes = [{'node_id': key, 'event_id': 'CASE-C001', 't': ti, 'time_utc': target.utc(coords['valid_time'][ti]),
              'cells': np.array([cell])} for key, ti, cell in [(1, 0, 0), (2, 1, 0), (3, 1, 1)]]
    return {'cube': cube, 'thresholds': thresholds, 'masks': masks, 'run_id': 'frozen-run',
            'manifest_ref': {'path': 'outputs/run/manifest.json', 'sha256': 'a'*64},
            'nodes': nodes, 'edges': [{'source': 1, 'target': 2}, {'source': 1, 'target': 3}]}


def candidate_link(run):
    lat, lon, area = [value.ravel() for value in _grid(run['masks'])]
    point = {'status': 'exact', 'latitude': 25., 'longitude': 120., 'source_point_refs': []}
    nodes = []
    for node in run['nodes']:
        cells = node['cells']; distance = _distances(lat[cells], lon[cells], point)
        nodes.append({'node_id': node['node_id'], 'time_utc': node['time_utc'], 'track_known': True,
            'associated_node': True, 'point': deepcopy(point), 'area_fraction_within_radius': 1.,
            'minimum_center_distance_km': float(distance.min()), 'object_area_km2': float(area[cells].sum()),
            'cell_count': len(cells), 'missing_reason': None, 'track_status': 'exact'})
    times = [target.utc(value) for value in run['masks'].valid_time.values[:2]]
    return {'event_id': 'ASSOC-1', 'method': 'bounded_interpolation', 'track_id': 'TRACK-1', 'storm_id': '202212',
        'rules': {'radius_km': 800, 'minimum_component_area_fraction_in_radius': .5,
                  'minimum_consecutive_associated_nodes_on_directed_path': 3, 'event_node_step_hours': 3,
                  'maximum_source_gap_hours': 6}, 'node_evidence': nodes,
        'support_graph_node_ids': [1, 3], 'support_node_ids': [1, 3], 'max_associated_path_nodes': 2,
        'support_graph_edges': [{'source': 1, 'target': 3}], 'support_duration_hours': 3.,
        'association_status': 'insufficient_evidence', 'known_times_utc': times}


class TargetedSmallDataTests(unittest.TestCase):
    def test_dataset_preserves_original_precision_nan_and_shared_coordinates(self):
        run = small_run(); data = target.dataset_from_run(run)
        wind = decode_field(data['encoded_fields']['wind_ms'])
        wave = decode_field(data['encoded_fields']['wave_m'])
        self.assertEqual(wind.dtype, np.dtype('<f4')); self.assertEqual(wave.dtype, np.dtype('<f8'))
        np.testing.assert_array_equal(wind, run['cube'].u10_speed.values)
        self.assertTrue(np.isnan(wind[2, 1, 1]))
        self.assertEqual(decode_field(data['encoded_fields']['wind_valid'])[2, 1, 1], 0)
        self.assertEqual(data['times_utc'], ['2022-09-01T00:00:00Z', '2022-09-01T03:00:00Z', '2022-09-01T06:00:00Z'])

    def test_mask_distinguishes_unknown_nonmember_and_selected_cells(self):
        run = small_run(); mask = target.event_mask(run, 'CASE-C001')
        self.assertEqual(mask[2, 1, 1], 255); self.assertEqual(mask[0, 1, 1], 0)
        self.assertEqual(mask[0, 0, 0], 1); self.assertEqual(int((mask == 1).sum()), 3)
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            target.event_mask(run, 'CASE-C999')
        run['masks'].event_number.values[2, 1, 1] = 1
        with self.assertRaisesRegex(ValueError, 'invalid'):
            target.event_mask(run, 'CASE-C001')

    def test_coordinate_or_validity_mismatch_fails_before_encoding(self):
        run = small_run(); run['thresholds'] = run['thresholds'].assign_coords(latitude=[25.1, 25.6])
        with self.assertRaisesRegex(ValueError, 'coordinates differ'):
            target.dataset_from_run(run)
        run = small_run(); run['cube'].wind_valid.values[0, 0, 0] = 2
        with self.assertRaisesRegex(ValueError, 'not binary'):
            target.dataset_from_run(run)

    def test_track_mapping_rejects_cross_run_event_or_manifest(self):
        run = small_run(); mapping = {'event_id': 'ASSOC-1', 'source_event_id': 'CASE-C001',
                                     'source_run_id': run['run_id'], 'source_run_manifest_ref': run['manifest_ref']}
        for key, value in [('source_run_id', 'another-run'), ('source_event_id', 'CASE-C002'),
                           ('source_run_manifest_ref', {'path': 'other', 'sha256': 'b'*64})]:
            changed = deepcopy(mapping); changed[key] = value
            with self.assertRaisesRegex(ValueError, 'another source run'):
                target.track_for(ROOT, run, 'CASE-C001', changed, [candidate_link(run)])

    def test_parallel_branches_do_not_become_three_continuous_support_nodes(self):
        run = small_run(); mapping = {'event_id': 'ASSOC-1', 'source_event_id': 'CASE-C001', 'source_run_id': run['run_id']}
        link = candidate_link(run)
        track, refs = target.track_for(ROOT, run, 'CASE-C001', mapping, [link])
        witness = track['candidates'][0]['support_witness']
        self.assertEqual(witness['node_ids'], [1, 3]); self.assertFalse(witness['meets_support_rule'])
        self.assertFalse(track['parallel_branches_combined'])
        fabricated = deepcopy(link); fabricated.update(support_graph_node_ids=[1, 2, 3], support_node_ids=[1, 2, 3], max_associated_path_nodes=3)
        with self.assertRaisesRegex(ValueError, 'directed support witness differs'):
            target.track_for(ROOT, run, 'CASE-C001', mapping, [fabricated])
        with self.assertRaisesRegex(ValueError, 'lacks bounded candidate evidence'):
            target.track_for(ROOT, run, 'CASE-C001', mapping, [])


@unittest.skipUnless(SPATIAL.is_file() and TEMPORAL.is_file(), 'frozen actual review sources not present')
class TargetedActualSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = target.build_data(ROOT, SPATIAL, TEMPORAL)

    def test_actual_scope_uses_fourteen_groups_and_fifteen_run_qualified_targets(self):
        data = self.data
        self.assertEqual(len(data['groups']), 14); self.assertEqual(len(data['tasks']), 15)
        self.assertEqual(len(data['datasets']), 13)
        self.assertEqual(sum(group['kind'] == 'spatial' for group in data['groups']), 9)
        self.assertEqual(sum(group['kind'] == 'temporal' for group in data['groups']), 5)
        self.assertFalse(data['time_and_space_extensions_combined']); self.assertEqual(data['human_labels'], [])
        for task in data['tasks']:
            plain = deepcopy(task); checksum = plain.pop('task_fingerprint')
            self.assertEqual(target.canonical_id(plain), checksum)
            self.assertIsNone(task['human_label']); self.assertFalse(task['independent_scoring_enabled'])
        for source in data['source_refs']:
            target.checked(ROOT, source)

    def test_split_children_are_separate_targets_and_new_family_has_no_fabricated_old_event(self):
        groups = self.data['groups']
        split = next(group for group in groups if group['kind'] == 'spatial' and group['title'].startswith('MUIFA202212-C003'))
        self.assertTrue(split['connection_review_required'])
        self.assertEqual(len(split['review_task_ids']), 2)
        self.assertEqual({v['source_event_id'] for v in split['views'] if v['is_review_target']},
                         {'MUIFA202212-C003', 'MUIFA202212-C005'})
        new = next(group for group in groups if group['group_id'].startswith('SPB-NEW-'))
        self.assertEqual(len(new['views']), 1); self.assertIsNone(new['old_human_context'])
        self.assertTrue(new['views'][0]['is_review_target'])
        self.assertEqual(new['views'][0]['source_event_id'], 'BEBINCA202413-C004')

    def test_actual_masks_remain_on_their_grid_and_observed_window_with_no_legacy_association_columns(self):
        for group in self.data['groups']:
            for view in group['views']:
                dataset = self.data['datasets'][view['dataset_id']]
                mask = decode_field(view['mask'])
                self.assertEqual(mask.shape, (len(dataset['times_utc']), len(dataset['latitudes']), len(dataset['longitudes'])))
                positions = np.flatnonzero((mask == 1).any(axis=(1, 2)))
                self.assertEqual(view['observed_window']['start_utc'], dataset['times_utc'][positions[0]])
                self.assertEqual(view['observed_window']['end_utc'], dataset['times_utc'][positions[-1]])
                valid = decode_field(dataset['encoded_fields']['joint_valid']) == 1
                np.testing.assert_array_equal(mask == 255, ~valid)
                self.assertNotIn('association', view['metrics'])
                self.assertEqual(view['source_run_id'], dataset['source_run_id'])
                self.assertEqual(view['manifest_ref'], dataset['manifest_ref'])

    def test_actual_witnesses_preserve_unknowns_and_three_hour_directed_edges(self):
        for group in self.data['groups']:
            for view in group['views']:
                track = view['track']; self.assertFalse(track['missing_positions_extrapolated'])
                for candidate in track['candidates']:
                    nodes = {row['node_id']: row for row in candidate['nodes']}
                    witness = candidate['support_witness']
                    for edge in witness['edges']:
                        first, last = nodes[edge['source']], nodes[edge['target']]
                        self.assertEqual((target.pd.Timestamp(last['time_utc'])-target.pd.Timestamp(first['time_utc'])).total_seconds(), 10800)
                    if candidate['status'] == 'supported':
                        self.assertGreaterEqual(len(witness['node_ids']), 3); self.assertGreaterEqual(witness['first_to_last_hours'], 6)
                    for node in nodes.values():
                        if not node['track_known']:
                            self.assertIsNone(node['point']); self.assertIsNone(node['area_fraction_within_radius'])
                            self.assertIsNone(node['minimum_center_distance_km'])


if __name__ == '__main__':
    unittest.main()
