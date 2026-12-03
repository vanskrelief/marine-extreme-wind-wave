"""四轮批量/身份测试：真实计算复跑、已发布首轮保留、篡改与失败门槛。"""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import xarray as xr

from src.member_b import run_stage3_four_cycles as b
from src.member_b.forecast_events import identify
from src.member_b.forecast_adapter import read_json, ROOT
from src.member_b.threshold_modes import sha256


class FourCycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.output = Path(cls.tmp.name)
        cls.release, cls.report = b.publish(cls.output)
        cls.loaded = b.load_inputs()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_real_four_cycles_and_unique_registry(self):
        registry = read_json(self.release / 'identity_registry.json')
        self.assertEqual(len(registry['events']), 4)
        self.assertEqual(len({r['event_version_id'] for r in registry['events']}), 4)
        self.assertEqual({r['cycle_id'] for r in registry['events']}, set(self.loaded[0]['cycle_ids']))
        self.assertTrue(all(r['forecast_family_id'] is None and r['matching_status'] == 'not_performed' for r in registry['events']))
        self.assertEqual(self.report['cycle_count'], 4)

    def test_first_cycle_bytes_and_identity_preserved(self):
        original = ROOT / self.loaded[0]['preserved_first_cycle_ref']['path']
        for name in b.CYCLE_FILES | {'manifest.json'}:
            self.assertEqual(sha256(original.parent / name), sha256(self.release / 'cycles/2026092606' / name))

    def test_same_release_reuses_all_hashes(self):
        before = sha256(self.release / 'manifest.json')
        release, report = b.publish(self.output)
        self.assertEqual(release, self.release)
        self.assertEqual(sha256(release / 'manifest.json'), before)
        self.assertTrue(report['identity_links_verified'])

    def test_recompute_has_identical_event_ids_and_values(self):
        _, contract, _, cycles, _ = self.loaded
        for cycle in cycles:
            actual = identify(cycle['ds'], contract, cycle['metadata']['input_record'], cycle['track_points'], cycle['run_id'])
            saved = read_json(self.release / 'cycles' / cycle['cycle_id'] / 'events.json')
            self.assertEqual(actual['events'], saved)

    def test_reference_order_and_duplicates_do_not_change_identity(self):
        refs = [{'path': 'a', 'sha256': '1'}, {'path': 'b', 'sha256': '2'}]
        first = b.make_cycle_identity('2026092612', refs, refs, {'python': 'test'})
        second = b.make_cycle_identity('2026092612', refs[::-1] + refs, refs[::-1], {'python': 'test'})
        self.assertEqual(b.content_id(first), b.content_id(second))

    def test_source_code_environment_or_cycle_change_creates_new_identity(self):
        source = [{'path': 'input', 'sha256': '1'}]
        code = [{'path': 'code', 'sha256': '2'}]
        base = b.make_cycle_identity('2026092612', source, code, {'python': '3'})
        variations = [b.make_cycle_identity('2026092618', source, code, {'python': '3'}),
                      b.make_cycle_identity('2026092612', [{'path': 'input', 'sha256': '9'}], code, {'python': '3'}),
                      b.make_cycle_identity('2026092612', source, [{'path': 'code', 'sha256': '9'}], {'python': '3'}),
                      b.make_cycle_identity('2026092612', source, code, {'python': '4'})]
        self.assertTrue(all(b.content_id(v) != b.content_id(base) for v in variations))

    def test_conflicting_reference_hashes_rejected(self):
        with self.assertRaises(ValueError):
            b.make_cycle_identity('x', [{'path': 'a', 'sha256': '1'}, {'path': 'a', 'sha256': '2'}], [], {})

    def test_estimated_fix_is_audited_not_interpolated(self):
        cycle = self.loaded[3][-1]
        self.assertEqual(len(cycle['excluded_track_points']), 1)
        excluded = cycle['excluded_track_points'][0]
        self.assertEqual(excluded['point']['valid_time_utc'], '2026-09-27T01:00:00Z')
        shifted = {**excluded['point'], 'valid_time_utc': '2026-09-27T03:00:00Z'}
        with self.assertRaises(ValueError):
            b.usable_track_points([shifted], cycle['metadata']['input_record'], cycle['ds'].valid_time.values)

    def test_wrong_event_identity_rejected(self):
        cycle = self.loaded[3][1]
        sub = self.release / 'cycles' / cycle['cycle_id']
        result = {n: read_json(sub / (n + '.json')) for n in b.JSON_TABLES}
        result['geojson'] = read_json(sub / 'objects.geojson')
        result['events'][0]['event_version_id'] = 'wrong'
        with xr.open_dataset(sub / 'event_masks.nc', engine='h5netcdf') as masks:
            with self.assertRaises(ValueError):
                b.verify_identity_links(result, masks, cycle)

    def test_tampered_registry_rejected(self):
        path = self.release / 'identity_registry.json'
        original = path.read_bytes()
        try:
            path.write_bytes(original + b' ')
            with self.assertRaises(ValueError):
                b.verify_release(self.release, self.loaded)
        finally:
            path.write_bytes(original)

    def test_partial_batch_failure_does_not_publish_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            pointer = Path(tmp) / 'latest.json'
            pointer.write_text('old', encoding='utf-8')
            real = b.identify
            calls = []
            def fail_on_second(*args):
                calls.append(1)
                if len(calls) == 2:
                    raise ValueError('injected third-cycle failure')
                return real(*args)
            with patch.object(b, 'identify', side_effect=fail_on_second):
                with self.assertRaises(ValueError):
                    b.publish(tmp)
            self.assertEqual(pointer.read_text(), 'old')
            self.assertEqual(len(list(Path(tmp).glob('.pending-*/failure.json'))), 1)
            self.assertFalse((Path(tmp) / 'releases').exists())


if __name__ == '__main__':
    unittest.main()
