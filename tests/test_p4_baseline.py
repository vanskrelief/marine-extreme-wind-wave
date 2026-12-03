"""P4-00 迁移边界：来源路径、根目录自动接入、同目录发布幂等。"""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.member_b import automatic_forecasts as auto
from src.member_b.stage3_handoff_reader import digest
from src.member_c import share_paths
from src.member_c import forecast_reader


class SourcePathMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'data' / 'case.nc'
        self.source.parent.mkdir()
        self.source.write_bytes(b'published source fixture')
        self.old_path = r'D:\old_project\data\case.nc'
        (self.root / 'share_path_map.json').write_text(
            json.dumps({self.old_path: 'data/case.nc'}), encoding='utf-8')
        self.addCleanup(patch.stopall)
        patch.object(share_paths, 'ROOT', self.root).start()

    def test_registered_legacy_absolute_path_is_relocated(self):
        self.assertEqual(share_paths.resolve_source_path(self.old_path), self.source)

    def test_new_project_relative_source_is_readable(self):
        self.assertEqual(share_paths.resolve_source_path('data/case.nc'), self.source)

    def test_outside_root_is_rejected_even_when_it_exists(self):
        with tempfile.TemporaryDirectory() as external:
            outside = Path(external) / 'external.nc'
            outside.write_bytes(b'not a project source')
            with self.assertRaises(ValueError):
                share_paths.resolve_source_path(str(outside))
        with self.assertRaises(ValueError):
            share_paths.resolve_source_path('../external.nc')

    def test_mapping_cannot_escape_root(self):
        (self.root / 'share_path_map.json').write_text(
            json.dumps({self.old_path: '../external.nc'}), encoding='utf-8')
        with self.assertRaises(ValueError):
            share_paths.resolve_source_path(self.old_path)

    def test_missing_project_source_is_rejected(self):
        with self.assertRaises(ValueError):
            share_paths.resolve_source_path('data/missing.nc')


class InitialBindingIntegrityTests(unittest.TestCase):
    def test_index_change_during_initial_binding_is_rejected_before_return(self):
        base = forecast_reader.ROOT / 'outputs/member_B_stage3/handoff'
        record = json.loads((base / 'latest.json').read_text(encoding='utf-8'))
        with tempfile.TemporaryDirectory() as temp:
            release = Path(temp) / 'release'
            shutil.copytree((base / record['manifest_path']).parent, release)
            actual_select = forecast_reader.select
            changed = False

            def change_after_handoff_verification(value, pointer):
                nonlocal changed
                if not changed:
                    with (release / 'index.json').open('ab') as stream:
                        stream.write(b' ')
                    changed = True
                return actual_select(value, pointer)

            with patch.object(forecast_reader, 'select', side_effect=change_after_handoff_verification):
                with self.assertRaisesRegex(forecast_reader.ForecastReadError, 'integrity_error'):
                    forecast_reader.ForecastData(release / 'manifest.json')
            self.assertTrue(changed)


class RootAutomaticPublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch.object(auto, 'ROOT', self.root).start()
        patch.object(auto, 'STATE', self.root / 'state').start()
        patch.object(auto, 'SETTINGS', self.root / 'settings.json').start()

    def test_dot_delivery_root_reaches_real_active_bundle(self):
        cycles = ['2026092606', '2026092612', '2026092618', '2026092700']
        release = self.root / 'outputs/automatic/releases/example'
        auto.atomic_json(release / 'manifest.json', {'run_id': 'example'})
        contract_path = self.root / 'config/active-contract.json'
        auto.atomic_json(contract_path, {'source': {
            'entry': 'outputs/automatic/releases/example/manifest.json',
            'run_id': 'example', 'manifest_sha256': digest(release / 'manifest.json'),
            'cycles': cycles}})
        active = {'status': 'verified', 'contract_path': 'config/active-contract.json',
                  'contract_sha256': digest(contract_path)}
        pointer = self.root / 'config/forecast_active_source.json'
        auto.atomic_json(pointer, active)
        pointer_before = pointer.read_bytes()
        auto.atomic_json(auto.SETTINGS, {'delivery_root': '.',
            'analysis_config': 'config/base.json', 'output_root': 'outputs/automatic'})
        auto.atomic_json(self.root / 'config/base.json', {'cycles': cycles})
        bundle = Mock()
        bundle.root = release
        bundle.manifest = {'run_id': 'example'}
        bundle.entry.return_value = [{'cycle_id': c} for c in cycles]
        summary = {'last_init_utc': '2026-09-27T00:00:00Z',
                   'last_valid_time_utc': '2026-09-30T00:00:00Z'}
        with patch.object(auto, 'Handoff', return_value=bundle), \
                patch.object(auto, 'active_bundle', wraps=auto.active_bundle) as active_reader, \
                patch.object(auto, 'discover_cycles', return_value=(cycles, [])), \
                patch.object(auto, 'publish', return_value=release) as publish, \
                patch.object(auto, 'adopt_release', return_value={
                    'status': 'unchanged', 'summary': summary}) as adopt:
            result = auto.run_once(archive=False)
        self.assertEqual(result['status'], 'unchanged', result)
        active_reader.assert_called_once_with(self.root)
        self.assertEqual(publish.call_args.kwargs['output_path'], self.root / 'outputs/automatic')
        self.assertIs(publish.call_args.kwargs['reuse_bundle'], bundle)
        self.assertEqual(adopt.call_args.args[1], self.root)
        self.assertEqual(adopt.call_args.args[3], active)
        self.assertEqual(pointer.read_bytes(), pointer_before)

    def test_same_directory_release_is_verified_without_copy_or_rewrite(self):
        release = self.root / 'outputs/automatic/releases/example'
        auto.atomic_json(release / 'manifest.json', {'example': 'immutable release'})
        (release / 'payload.json').write_text('{"value": 1}\n', encoding='utf-8')
        before = {p.relative_to(release).as_posix(): p.read_bytes()
                  for p in release.rglob('*') if p.is_file()}
        with patch.object(auto, 'Handoff') as handoff, \
                patch.object(auto.shutil, 'copytree') as copytree:
            target = auto.copy_release(release, self.root, 'outputs/automatic')
        self.assertEqual(target, release)
        handoff.assert_called_once_with(release / 'manifest.json')
        copytree.assert_not_called()
        after = {p.relative_to(release).as_posix(): p.read_bytes()
                 for p in release.rglob('*') if p.is_file()}
        self.assertEqual(after, before)
        self.assertEqual(list(release.parent.glob('.pending-*')), [])


if __name__ == '__main__':
    unittest.main()
