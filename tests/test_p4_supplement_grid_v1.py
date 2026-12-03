"""同格点核算与原标签边界语义；小型独立数据不依赖业务输出。"""
from copy import deepcopy
import json

import numpy as np
import unittest
import xarray as xr

from src.member_d.p4_supplement_grid_v1 import (
    _verify_extension, build_task_grid_packet, decode_field, encode_field,
)


def bundle(times=('2022-09-01T00', '2022-09-01T03', '2022-09-01T06')):
    coords = {'valid_time': np.array(times, dtype='datetime64[ns]'),
              'latitude': [27.0, 26.5], 'longitude': [125.0, 125.5]}
    dims = ('valid_time', 'latitude', 'longitude')
    shape = (len(times), 2, 2)
    cube = xr.Dataset({
        'u10_speed': (dims, np.full(shape, 15.0, dtype=np.float32)),
        'hs': (dims, np.full(shape, 5.0, dtype=np.float32)),
        **{name: (dims, np.ones(shape, dtype=np.uint8)) for name in ('wind_valid', 'wave_valid', 'joint_valid')},
    }, coords=coords)
    thresholds = xr.Dataset({'wind_threshold_ms': (dims, np.full(shape, 10.0, dtype=np.float64)),
                             'hs_threshold_m': (dims, np.full(shape, 4.0, dtype=np.float64))}, coords=coords)
    labels = np.zeros(shape, dtype=np.int32)
    labels[:, 0, 0] = 7
    masks = xr.Dataset({'event_number': (dims, labels),
                        'joint_valid': (dims, np.ones(shape, dtype=np.uint8))}, coords=coords,
                       attrs={'event_number_mapping': json.dumps({'7': 'ORIGINAL', '1': 'OTHER'})})
    return {'cube': cube, 'thresholds': thresholds, 'masks': masks, 'run_id': 'old', 'source_refs': []}


def task():
    return {'task_id': 'REF-CAT', 'catalog_id': 'CAT',
            'observed_window': {'start_utc': '2022-09-01T00:00:00Z', 'end_utc': '2022-09-01T06:00:00Z'}}


def event_frames(packet):
    return [f for f in packet['frames'] if f['in_original_window']]


class SupplementGridTests(unittest.TestCase):
    def test_binary_roundtrip_preserves_original_precision_nan_and_little_endian(self):
        for dtype in ('<f4', '<f8', '>f4', '>f8'):
            values = np.array([1.234567891, np.nan, -0.0, np.inf], dtype=dtype).reshape(1, 2, 2)
            encoded = encode_field(values)
            decoded = decode_field(encoded)
            assert decoded.dtype.itemsize == values.dtype.itemsize
            np.testing.assert_array_equal(values, decoded)
            assert encoded['byte_order'] == 'little'
            json.dumps(encoded, allow_nan=False)


    def test_binary_invalid_size_rejected(self):
        record = encode_field(np.ones((1, 2, 2), np.float32))
        record['shape'] = [2, 2, 2]
        with self.assertRaisesRegex(ValueError, 'byte count'):
            decode_field(record)


    def test_joint_uses_same_time_and_cell_not_separate_regional_maxima(self):
        source = bundle()
        source['cube'].hs.values[:] = 1
        source['cube'].hs.values[:, 0, 1] = 5
        source['cube'].u10_speed.values[:, 0, 1] = 1
        packet = build_task_grid_packet(task(), source, source_event_id='ORIGINAL')
        assert all(f['joint_exceed_cell_count'] == 0 for f in event_frames(packet))
        assert all(f['wind_exceed_cell_count'] > 0 and f['wave_exceed_cell_count'] > 0 for f in event_frames(packet))
        assert packet['original_event_joint_check']['cell_time_count'] == 3
        assert packet['original_event_joint_check']['non_joint_cell_time_count'] == 3
        assert packet['original_event_joint_check']['all_cells_satisfy_joint'] is False


    def test_joint_rechecks_all_validity_and_finite_threshold(self):
        source = bundle()
        source['cube'].wind_valid.values[:, 0, 1] = 0
        source['cube'].joint_valid.values[:, 1, 0] = 0
        source['thresholds'].hs_threshold_m.values[:, 1, 1] = np.nan
        packet = build_task_grid_packet(task(), source, source_event_id='ORIGINAL')
        assert all(f['joint_exceed_cell_count'] == 1 for f in event_frames(packet))
        assert all(f['all_original_event_cells_satisfy_joint'] is True for f in event_frames(packet))


    def test_missing_context_is_unknown_label_not_event_absence_or_zero_physics(self):
        packet = build_task_grid_packet(task(), bundle(), source_event_id='ORIGINAL')
        assert packet['context']['requested_window_utc'] == ['2022-08-31T00:00:00Z', '2022-09-02T06:00:00Z']
        assert len(packet['times_utc']) == 19
        assert len(packet['context']['missing_times_utc']) == 16
        mask = decode_field(packet['encoded_fields']['original_event_mask'])
        wind = decode_field(packet['encoded_fields']['wind_ms'])
        valid = decode_field(packet['encoded_fields']['joint_valid'])
        assert (mask[0] == 255).all()
        assert np.isnan(wind[0]).all()
        assert (valid[0] == 0).all()
        first = packet['frames'][0]
        assert first['physical_available'] is False
        assert first['original_label_available'] is False
        assert first['event_cell_count'] is None
        assert first['joint_exceed_cell_count'] is None
        json.dumps(packet, allow_nan=False)


    def test_available_context_does_not_borrow_extended_event_sequence_number(self):
        old = bundle()
        times = ('2022-08-31T21', '2022-09-01T00', '2022-09-01T03', '2022-09-01T06', '2022-09-01T09')
        extended = bundle(times)
        extended['masks'].event_number.values[:] = 1
        extended['masks'].attrs['event_number_mapping'] = json.dumps({'1': 'ORIGINAL'})
        checks = _verify_extension(old, extended)
        packet = build_task_grid_packet(task(), old, source=extended, source_event_id='ORIGINAL', extension_checks=checks)
        ix = packet['times_utc'].index('2022-08-31T21:00:00Z')
        assert packet['frames'][ix]['physical_available'] is True
        assert packet['frames'][ix]['original_label_available'] is False
        assert (decode_field(packet['encoded_fields']['original_event_mask'])[ix] == 255).all()
        assert all(f['event_cell_count'] == 1 for f in event_frames(packet))


    def test_extension_rejects_changed_original_physical_value_or_p95(self):
        old = bundle()
        extended = deepcopy(old)
        extended['cube'].hs.values[0, 0, 0] += 0.001
        with self.assertRaisesRegex(ValueError, 'physical'):
            _verify_extension(old, extended)
        extended = deepcopy(old)
        extended['thresholds'].hs_threshold_m.values[0, 0, 0] += 0.001
        with self.assertRaisesRegex(ValueError, 'P95'):
            _verify_extension(old, extended)


    def test_original_invalid_cell_has_unknown_label(self):
        old = bundle()
        old['masks'].joint_valid.values[:, 1, 1] = 0
        packet = build_task_grid_packet(task(), old, source_event_id='ORIGINAL')
        masks = decode_field(packet['encoded_fields']['original_event_mask'])
        ix = packet['times_utc'].index('2022-09-01T00:00:00Z')
        assert masks[ix, 1, 1] == 255
        assert masks[ix, 1, 0] == 0
        assert masks[ix, 0, 0] == 1


    def test_fixed_point_control_no_original_event_label_or_causal_claim(self):
        source = bundle()
        source['cube'].hs.values[:, 0, 0] = 1
        control = task()
        del control['catalog_id']
        control.update(control_id='POINT-WIND-ONLY-27N125E', task_id='CTRL-POINT-WIND-ONLY-27N125E',
                       machine_proposal={'control_definition': {'latitude': 27.0, 'longitude': 125.0}})
        packet = build_task_grid_packet(control, source)
        assert (decode_field(packet['encoded_fields']['original_event_mask']) == 255).all()
        assert packet['original_event_joint_check']['all_cells_satisfy_joint'] is None
        for frame in event_frames(packet):
            assert frame['event_cell_count'] is None
            assert frame['point_diagnostic']['wind_exceeds_P95'] is True
            assert frame['point_diagnostic']['wave_exceeds_P95'] is False
            assert frame['point_diagnostic']['joint_exceeds_P95'] is False
        assert packet['rule_summary']['causal_attribution_established'] is False
        assert packet['grid']['latitudes'] == [27.0, 26.5]


if __name__ == "__main__":
    unittest.main()
