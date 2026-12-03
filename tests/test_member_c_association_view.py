"""Association display must preserve missing times, mode and event identity."""
import copy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.member_c.association_view import (
    assert_forecast_snapshot, forecast_snapshot, map_layers, presentation, unavailable,
)


class AssociationViewTests(unittest.TestCase):
    def value(self):
        nodes = []
        for hour, status in ((0, 'exact'), (3, 'interpolated'), (6, 'missing'), (9, 'exact')):
            nodes.append({'time_utc': f'2026-09-27T{hour:02d}:00:00Z', 'track_known': status != 'missing',
                          'point': None if status == 'missing' else
                          {'status': status, 'longitude': 125+hour/10, 'latitude': 25}})
        return {'status': 'available', 'chain': 'forecast', 'availability_mode': 'retrospective_issued_as_of',
                'event': {'event_id': 'e', 'cycle_id': 'c', 'association_status': 'single_candidate_support',
                          'supported_storm_ids': ['202626']},
                'sources': {'forecast_run_id': 'r', 'forecast_manifest_sha256': 'h'},
                'parameters': {'radius_km': 800, 'minimum_area_fraction': .5,
                               'minimum_consecutive_nodes': 3, 'max_source_gap_hours': 6},
                'links': [{'storm_id': '202626', 'association_status': 'supported', 'node_evidence': nodes}]}

    def test_no_gap_bridge_or_current_point_substitution(self):
        layers = map_layers(self.value(), '2026-09-27T06:00:00Z')
        self.assertEqual(layers['current']['features'], [])
        lines = [f for f in layers['track']['features'] if f['geometry']['type'] == 'LineString']
        points = [f for f in layers['track']['features'] if f['geometry']['type'] == 'Point']
        self.assertEqual(len(lines), 1)
        self.assertEqual(len(points), 3)
        self.assertIn('有界插值定位', points[1]['properties']['label'])
        self.assertEqual(layers['association_tracks_by_time']['2026-09-27T09:00:00Z'], [points[-1]])

    def test_forecast_version_and_event_must_all_match(self):
        data = SimpleNamespace(run_id='r', contract={'source': {'manifest_sha256': 'h'}})
        value = self.value()
        assert_forecast_snapshot(value, data, 'c', 'e')
        for owner, key in ((value['event'], 'event_id'), (value['event'], 'cycle_id'),
                           (value['sources'], 'forecast_run_id'), (value['sources'], 'forecast_manifest_sha256')):
            old = owner[key]
            owner[key] = 'wrong'
            with self.assertRaises(ValueError):
                assert_forecast_snapshot(value, data, 'c', 'e')
            owner[key] = old

    def test_load_mismatch_is_unavailable_without_stale_evidence(self):
        with patch('src.member_c.association_view.load_association', side_effect=ValueError('source mismatch')):
            value = forecast_snapshot(SimpleNamespace(run_id='r'), 'e')
        self.assertEqual(value['status'], 'unavailable')
        self.assertEqual(map_layers(value)['track']['features'], [])
        self.assertIn('版本未匹配', presentation(value)['conclusion'])

    def test_historical_label_and_retrospective_limits(self):
        value = self.value()
        self.assertIn('不证明当时已在本地持有', ''.join(presentation(value)['notes']))
        value['chain'] = 'historical'
        self.assertIn('事后资料', presentation(value)['mode'])
        self.assertIn('未知不表示排除台风', ''.join(presentation(value)['notes']))


if __name__ == '__main__':
    unittest.main()
