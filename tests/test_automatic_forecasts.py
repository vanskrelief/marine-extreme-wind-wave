"""自动发布关键边界：完整性、跨月、失败保留、锁和原子切换。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import xarray as xr

from src.member_b import automatic_forecasts as auto
from src.member_b.stage3_handoff_reader import digest


class AutomaticForecastTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch.object(auto, 'ROOT', self.root).start()
        patch.object(auto, 'STATE', self.root / 'state').start()
        baseline = self.root / 'thresholds.nc'
        xr.Dataset(coords={'month': [9, 10]}).to_netcdf(baseline, engine='h5netcdf')
        self.original = ['2026092606', '2026092612', '2026092618', '2026092700']
        self.base = {'baselines': [{'path': 'thresholds.nc', 'sha256': digest(baseline)}],
                     'cycles': self.original}
        self.archive = self.root / 'archive'

    def archive_record(self, cid, status='complete', **extra):
        stamp = f'{cid[:4]}-{cid[4:6]}-{cid[6:8]}T{cid[8:]}:00:00Z'
        auto.atomic_json(self.archive / cid / 'manifest.json',
                         {'status': status, 'cycle': cid, 'init_time': stamp, **extra})

    def test_complete_only_and_valid_time_month_boundary(self):
        self.archive_record('2026101200')
        self.archive_record('2026101206', status='partial')
        self.archive_record('2026102918')  # 起报在十月，但 +72h 已进入十一月。
        cycles, skipped = auto.discover_cycles(self.base, self.archive, self.original)
        self.assertEqual(cycles, self.original + ['2026101200'])
        self.assertEqual([r['reason'] for r in skipped],
                         ['incomplete_archive', 'uncovered_valid_time_month'])
        self.assertEqual(skipped[-1]['months'], [11])

    def test_missing_published_cycle_rejected(self):
        self.base['cycles'] = self.original + ['2026101200']
        self.archive_record('2026101200', status='partial')
        with self.assertRaisesRegex(ValueError, 'previously published'):
            auto.discover_cycles(self.base, self.archive, self.original)

    def test_bad_baseline_hash_rejected(self):
        self.base['baselines'][0]['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'baseline hash'):
            auto.discover_cycles(self.base, self.archive, self.original)

    def test_initial_time_mismatch_rejected(self):
        self.archive_record('2026101200', init_time='2026-10-11T00:00:00Z')
        with self.assertRaisesRegex(ValueError, 'initial time mismatch'):
            auto.discover_cycles(self.base, self.archive, self.original)

    def test_concurrent_update_rejected_and_lock_released(self):
        with auto.update_lock():
            with self.assertRaisesRegex(RuntimeError, 'another automatic'):
                with auto.update_lock():
                    self.fail('lock must not allow a second publisher')
        with auto.update_lock():
            pass

    def adoption_fixture(self):
        delivery = self.root / 'delivery'
        release = delivery / 'outputs/automatic/releases/test-release'
        auto.atomic_json(release / 'manifest.json', {'example': 'verified test fixture'})
        template = {'source': {}, 'display': {}}
        auto.atomic_json(delivery / 'config/template.json', template)
        previous = {'status': 'verified', 'contract_path': 'previous.json', 'contract_sha256': 'old'}
        auto.atomic_json(delivery / 'config/forecast_active_source.json', previous)
        bundle = Mock()
        bundle.manifest = {'run_id': 'test-release'}
        bundle.json.return_value = {'last_init_utc': '2026-10-12T00:00:00Z', 'cycle_count': 64}
        bundle.entry.return_value = [{'cycle_id': c} for c in self.original + ['2026101200']]
        patch.object(auto, 'copy_release', return_value=release).start()
        patch.object(auto, 'Handoff', return_value=bundle).start()
        settings = {'output_root': 'outputs/automatic', 'display_template': 'config/template.json'}
        return delivery, release, previous, settings

    def test_display_failure_never_changes_active_pointer(self):
        delivery, release, previous, settings = self.adoption_fixture()
        pointer = delivery / 'config/forecast_active_source.json'
        original_hash = digest(pointer)
        with patch.object(auto, 'validate_display', side_effect=ValueError('damaged numerical output')):
            with self.assertRaisesRegex(ValueError, 'damaged'):
                auto.adopt_release(release, delivery, settings, previous)
        self.assertEqual(digest(pointer), original_hash)
        self.assertEqual(json.loads(pointer.read_text(encoding='utf-8')), previous)

    def test_atomic_adoption_immutable_entry_and_idempotence(self):
        delivery, release, previous, settings = self.adoption_fixture()
        pointer = delivery / 'config/forecast_active_source.json'
        writes = []
        actual_atomic = auto.atomic_json
        def observed_atomic(path, value):
            if Path(path) == pointer:
                writes.append(value)
            actual_atomic(path, value)
        with patch.object(auto, 'validate_display', return_value={'status': 'passed'}), \
                patch.object(auto, 'atomic_json', side_effect=observed_atomic):
            result = auto.adopt_release(release, delivery, settings, previous)
            self.assertEqual(result['status'], 'published')
            self.assertEqual(len(writes), 1)
            selected = auto.read_json(pointer)
            contract = auto.read_json(delivery / selected['contract_path'])
            self.assertTrue(contract['source']['entry'].endswith('/test-release/manifest.json'))
            checksum = digest(pointer)
            again = auto.adopt_release(release, delivery, settings, selected)
            self.assertEqual(again['status'], 'unchanged')
            self.assertEqual(digest(pointer), checksum)
            self.assertEqual(len(writes), 1)

    def test_analysis_failure_leaves_active_pointer_and_logs_failure(self):
        delivery, release, previous, settings = self.adoption_fixture()
        settings.update({'delivery_root': 'delivery', 'analysis_config': 'config/base.json'})
        auto.atomic_json(self.root / 'settings.json', settings)
        auto.atomic_json(self.root / 'config/base.json', self.base)
        patch.object(auto, 'SETTINGS', self.root / 'settings.json').start()
        bundle = Mock()
        bundle.entry.return_value = [{'cycle_id': c} for c in self.original]
        patch.object(auto, 'Handoff', return_value=bundle).start()
        patch.object(auto, 'active_bundle', return_value=(previous, {'source': {'cycles': self.original}}, bundle)).start()
        patch.object(auto, 'discover_cycles', return_value=(self.original, [])).start()
        pointer_hash = digest(delivery / 'config/forecast_active_source.json')
        with patch.object(auto, 'publish', side_effect=ValueError('raw cube hash mismatch')), \
                patch.object(auto, 'adopt_release') as adoption:
            result = auto.run_once(archive=False)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('raw cube hash mismatch', result['error'])
        adoption.assert_not_called()
        self.assertEqual(digest(delivery / 'config/forecast_active_source.json'), pointer_hash)
        self.assertEqual(auto.read_json(auto.STATE / 'status.json')['status'], 'failed')


if __name__ == '__main__':
    unittest.main()
