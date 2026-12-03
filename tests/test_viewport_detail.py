"""Bounded raw replay windows preserve publication identity and values."""
import base64
import gzip
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
import xarray as xr

from src.member_c.vis_map import component_key, handle_viewport_detail, interaction, render_map
from src.member_c.vis_reader import VisData


class ViewportDetailTests(TestCase):
    def setUp(self):
        shape = (2, 3, 6)
        axes = ('valid_time', 'latitude', 'longitude')
        values = np.arange(np.prod(shape), dtype='float64').reshape(shape) / 7
        wind_valid = np.ones(shape, dtype='uint8')
        wave_valid = np.ones(shape, dtype='uint8')
        wind_valid[1, 1, 0] = 0
        wave_valid[0, 0, 4] = 0
        coverage = np.ones(shape[1:], dtype='uint8')
        coverage[1, 5] = 0
        self.fields = xr.Dataset(
            {'u10_speed': (axes, values), 'hs': (axes, values * 2),
             'wind_to_deg': (axes, (values + 30) * 10), 'wind_valid': (axes, wind_valid),
             'wave_valid': (axes, wave_valid), 'analysis_valid': (axes, wind_valid & wave_valid),
             'domain_covered': (axes[1:], coverage)},
            coords={'valid_time': np.array(['2026-11-23T00:00', '2026-11-23T03:00'], dtype='datetime64[ns]'),
                    'latitude': [0.5, 0.0, -0.5], 'longitude': np.arange(6) * 0.5},
        )
        self.cid = 'viewport-detail-fixture'
        self.reader = object.__new__(VisData)
        self.reader.root = Path.cwd()
        self.reader._manifest_path = self.reader.root / 'viewport-detail-fixture.json'
        self.reader._manifest_sha256 = 'fixture-manifest'
        self.reader._run_id = 'fixture-run'
        self.reader._load = Mock(return_value={
            'frames': self.fields,
            'json': {'context.json': {'case_id': self.cid, 'cycle_id': None,
                                     'spatial_domain': {'longitude_wrap_center': 180, 'periodic_longitude': True}}},
        })
        self.state = {'session_id': 'replay-fixture', 'sequence': 7, 'selection': {'marker': True}}
        self.current = interaction(self.reader, self.cid, 1, self.state)
        self.request = {**self.current, 'action': 'load_viewport_detail', 'detail_request_id': 'viewport-1',
                        'detail_window': {'rows': [0, 2], 'columns': [[4, 6], [0, 2]]}}

    def test_wire_preserves_values_flags_and_wrapped_column_order(self):
        with patch('src.member_c.vis_map._reader', return_value=self.reader):
            result = handle_viewport_detail(self.reader, self.cid, self.current, self.request)
        self.assertEqual(result['window'], self.request['detail_window'])
        self.assertEqual(result['context'], self.current)
        self.assertEqual(result['frame_count'], 2)
        raw = gzip.decompress(base64.b64decode(result['wire']))
        expected = self.fields.isel(latitude=slice(0, 2), longitude=[4, 5, 0, 1])
        count = expected.u10_speed.size
        for offset, (dtype, values) in zip(
            (0, count * 8, count * 16, count * 20, count * 21),
            (('<f8', expected.u10_speed.where(expected.wind_valid == 1)),
             ('<f8', expected.hs.where(expected.wave_valid == 1)),
             ('<f4', expected.wind_to_deg.where((expected.wind_valid == 1) & (expected.u10_speed > 0))),
             ('u1', expected.analysis_valid), ('u1', expected.domain_covered)),
            strict=True,
        ):
            decoded = np.frombuffer(raw, dtype=dtype, count=values.size, offset=offset).reshape(values.shape)
            np.testing.assert_array_equal(decoded, values.values.astype(dtype))
        self.assertEqual(len(raw), count * 21 + expected.domain_covered.size)

    def test_stale_context_and_invalid_windows_never_pack_data(self):
        with patch('src.member_c.vis_map.viewport_detail_wire') as wire:
            for key in ('dataset_version', 'manifest_sha256', 'valid_time', 'session_id', 'case_id', 'cycle_id', 'frame_index'):
                self.assertIsNone(handle_viewport_detail(self.reader, self.cid, self.current,
                                                        {**self.request, key: 'stale'}))
            for columns, error in (([[0, 2], [1, 3]], 'overlapping-columns'),
                                   ([[False, 2]], 'invalid-window'),
                                   ([[0, 7]], 'invalid-window'),
                                   ([[0, 1], [2, 3], [4, 5]], 'invalid-window')):
                request = {**self.request, 'detail_window': {'rows': [0, 2], 'columns': columns}}
                result = handle_viewport_detail(self.reader, self.cid, self.current, request)
                self.assertEqual(result['error'], error)
            for limits in ({'max_cells': 7, 'max_samples': 32}, {'max_cells': 8, 'max_samples': 15}):
                with patch('src.member_c.vis_map.VIEWPORT_DETAIL_LIMITS', limits):
                    result = handle_viewport_detail(self.reader, self.cid, self.current, self.request)
                    self.assertEqual(result['error'], 'window-too-large')
            wire.assert_not_called()

    def test_request_for_local_replay_frame_returns_ancillary_payload(self):
        key = component_key(self.reader, self.cid)
        session = {key: self.request, key + '_state': self.state}
        on_frame = Mock()
        with (patch('src.member_c.vis_map.st.session_state', session),
              patch('src.member_c.vis_map.viewport_detail_wire', return_value='wire'),
              patch('src.member_c.vis_map._component') as component,
              patch('src.member_c.vis_map.build_payload') as build):
            result = render_map.__wrapped__(self.reader, self.cid, 0, '风速', on_frame=on_frame)
        self.assertEqual(result['viewport_detail_only'], True)
        self.assertEqual(result['viewport_detail']['context'], self.current)
        self.assertNotIn('replay_fields_wire', result)
        self.assertEqual(self.state['selection'], {'marker': True})
        self.assertEqual(self.state['sequence'], 7)
        on_frame.assert_not_called()
        build.assert_not_called()
        component.assert_called_once_with(payload=result, key=key, default=None)
