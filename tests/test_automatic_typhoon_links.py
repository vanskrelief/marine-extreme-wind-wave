"""自动预报与 P4 旁路关联在同一次活动指针更新中采用。"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.member_b import automatic_forecasts as auto
from src.member_b.stage3_handoff_reader import canonical_id, digest
from src.member_b.typhoon_link_reader import SCHEMA, AssociationData


class AutomaticTyphoonLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.addCleanup(patch.stopall)
        patch.object(auto, 'ROOT', self.root).start()
        patch.object(auto, 'STATE', self.root / 'state').start()
        patch.object(auto, 'SETTINGS', self.root / 'settings.json').start()
        self.main = self.root / 'outputs/automatic/releases/main-run'
        auto.atomic_json(self.main / 'manifest.json', {'fixture': 'main'})
        self.pointer = self.root / 'config/forecast_active_source.json'
        self.previous = {'status': 'verified', 'contract_path': 'old.json', 'contract_sha256': 'old'}
        auto.atomic_json(self.pointer, self.previous)
        auto.atomic_json(self.root / 'config/template.json', {'source': {}, 'display': {}})
        self.cycles = ['2026092606', '2026092612']
        self.settings = {'delivery_root': '.', 'output_root': 'outputs/automatic',
                         'display_template': 'config/template.json', 'analysis_config': 'config/base.json'}
        self.bundle = Mock()
        self.bundle.root = self.main
        self.bundle.manifest = {'run_id': 'main-run'}
        self.bundle.entry.return_value = [{'cycle_id': cid} for cid in self.cycles]
        self.bundle.json.return_value = {'last_init_utc': '2026-09-26T12:00:00Z', 'cycle_count': 2,
                                        'last_valid_time_utc': '2026-09-29T12:00:00Z'}
        patch.object(auto, 'copy_release', return_value=self.main).start()
        patch.object(auto, 'Handoff', return_value=self.bundle).start()
        patch.object(auto, 'validate_display', return_value={'status': 'passed'}).start()

    def association(self, forecast_run_id='main-run', forecast_manifest_sha256=None):
        identity = {'schema_version': SCHEMA, 'forecast_run_id': forecast_run_id,
                    'forecast_manifest_sha256': forecast_manifest_sha256 or digest(self.main / 'manifest.json'),
                    'historical_index_sha256': 'fixture'}
        run_id = canonical_id(identity)
        release = self.root / 'outputs/associations/releases' / run_id
        files = {}
        for name in ('historical/events.json', 'historical/event_typhoon_links.json',
                     'forecast/events.json', 'forecast/event_typhoon_links.json'):
            auto.atomic_json(release / name, [])
            files[name] = digest(release / name)
        auto.atomic_json(release / 'manifest.json', {'schema_version': SCHEMA, 'status': 'complete',
                         'run_id': run_id, 'identity': identity, 'files': files})
        # 校验用真实 reader，防止 mock 掩盖来源绑定或旁路哈希问题。
        AssociationData(release / 'manifest.json')
        return release

    def configure_run(self, association=False):
        settings = dict(self.settings)
        if association:
            settings['typhoon_association_v2_config'] = 'config/links.json'
            auto.atomic_json(self.root / 'config/links.json', {'fixture': True})
        auto.atomic_json(auto.SETTINGS, settings)
        auto.atomic_json(self.root / 'config/base.json', {'cycles': self.cycles})
        patch.object(auto, 'active_bundle', return_value=(self.previous,
                     {'source': {'cycles': self.cycles}}, self.bundle)).start()
        patch.object(auto, 'discover_cycles', return_value=(self.cycles, [])).start()
        return settings

    def test_same_main_run_with_different_manifest_never_adopts(self):
        association = self.association(forecast_manifest_sha256='f' * 64)
        old_hash = digest(self.pointer)
        with self.assertRaises(ValueError):
            auto.adopt_release(self.main, self.root, self.settings, self.previous,
                               association_release=association)
        self.assertEqual(digest(self.pointer), old_hash)

    def test_unconfigured_keeps_legacy_publication_and_pointer_shape(self):
        self.configure_run()
        with patch.object(auto, 'publish', return_value=self.main), \
                patch.object(auto, 'publish_association') as association:
            result = auto.run_once(archive=False)
        self.assertEqual(result['status'], 'published')
        association.assert_not_called()
        selected = auto.read_json(self.pointer)
        self.assertNotIn('typhoon_association_v2', selected)
        contract = auto.read_json(self.root / selected['contract_path'])
        self.assertEqual(contract['source']['run_id'], 'main-run')

    def test_association_publication_failure_never_adopts_main_pointer(self):
        self.configure_run(association=True)
        old_hash = digest(self.pointer)
        calls = []
        def main_publish(*args, **kwargs):
            calls.append('main')
            return self.main
        def failed_sidecar(*args, **kwargs):
            calls.append('association')
            raise ValueError('association evidence validation failed')
        with patch.object(auto, 'publish', side_effect=main_publish), \
                patch.object(auto, 'publish_association', side_effect=failed_sidecar) as sidecar, \
                patch.object(auto, 'adopt_release') as adoption:
            result = auto.run_once(archive=False)
        self.assertEqual(calls, ['main', 'association'])
        self.assertEqual(result['status'], 'failed')
        self.assertIn('association evidence validation failed', result['error'])
        adoption.assert_not_called()
        self.assertEqual(digest(self.pointer), old_hash)
        sidecar.assert_called_once_with(self.root / 'config/links.json', forecast_entry=self.main / 'manifest.json')

    def test_association_source_mismatch_keeps_old_pointer(self):
        association = self.association(forecast_run_id='another-main-run')
        old_hash = digest(self.pointer)
        with self.assertRaisesRegex(ValueError, 'forecast source version mismatch'):
            auto.adopt_release(self.main, self.root, self.settings, self.previous, association_release=association)
        self.assertEqual(digest(self.pointer), old_hash)

    def test_damaged_association_payload_keeps_old_pointer(self):
        association = self.association()
        (association / 'forecast/events.json').write_text('[{"changed":true}]', encoding='utf-8')
        old_hash = digest(self.pointer)
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            auto.adopt_release(self.main, self.root, self.settings, self.previous, association_release=association)
        self.assertEqual(digest(self.pointer), old_hash)

    def test_success_binds_main_and_sidecar_in_one_atomic_pointer_without_contract_rewrite(self):
        auto.adopt_release(self.main, self.root, self.settings, self.previous)
        previous = auto.read_json(self.pointer)
        contract_path = self.root / previous['contract_path']
        original_contract = contract_path.read_bytes()
        association = self.association()
        writes = []
        actual_atomic = auto.atomic_json
        def observed_atomic(path, value):
            if Path(path) == self.pointer:
                writes.append(value)
            actual_atomic(path, value)
        with patch.object(auto, 'atomic_json', side_effect=observed_atomic):
            result = auto.adopt_release(self.main, self.root, self.settings, previous, association_release=association)
        self.assertEqual(result['status'], 'published')
        self.assertEqual(len(writes), 1)
        selected = auto.read_json(self.pointer)
        self.assertEqual(contract_path.read_bytes(), original_contract)
        self.assertEqual(selected['contract_sha256'], previous['contract_sha256'])
        reference = selected['typhoon_association_v2']
        self.assertEqual(reference['manifest_path'], (association / 'manifest.json').relative_to(self.root).as_posix())
        self.assertEqual(reference['manifest_sha256'], digest(association / 'manifest.json'))
        reader = AssociationData(self.root / reference['manifest_path'])
        self.assertEqual(reference['run_id'], reader.run_id)
        main_run_id = auto.read_json(contract_path)['source']['run_id']
        reader.assert_sources(forecast_run_id=main_run_id)
        pointer_hash = digest(self.pointer)
        again = auto.adopt_release(self.main, self.root, self.settings, selected, association_release=association)
        self.assertEqual(again['status'], 'unchanged')
        self.assertEqual(digest(self.pointer), pointer_hash)

    def test_configured_run_binds_verified_sidecar_after_main_publication(self):
        self.configure_run(association=True)
        association = self.association()
        with patch.object(auto, 'publish', return_value=self.main), \
                patch.object(auto, 'publish_association', return_value=association):
            result = auto.run_once(archive=False)
        self.assertEqual(result['status'], 'published')
        selected = auto.read_json(self.pointer)
        reader = AssociationData(self.root / selected['typhoon_association_v2']['manifest_path'])
        reader.assert_sources(forecast_run_id='main-run')

    def test_publish_helper_uses_non_adopting_sidecar_publisher(self):
        association = self.association()
        with patch('src.member_b.publish_typhoon_association_v2.publish', return_value=association) as publisher:
            result = auto.publish_association(self.root / 'config/links.json', forecast_entry=self.main / 'manifest.json')
        self.assertEqual(result, association)
        publisher.assert_called_once_with(self.root / 'config/links.json',
                                          forecast_entry=self.main / 'manifest.json', adopt=False)

    def test_independent_share_cannot_bind_unsynchronised_root_sidecar(self):
        association = self.association()
        delivery = self.root / 'share'
        pointer = delivery / 'config/forecast_active_source.json'
        auto.atomic_json(pointer, self.previous)
        old_hash = digest(pointer)
        with self.assertRaisesRegex(ValueError, 'project root delivery'):
            auto.adopt_release(self.main, delivery, self.settings, self.previous, association_release=association)
        self.assertEqual(digest(pointer), old_hash)


if __name__ == '__main__':
    unittest.main()
