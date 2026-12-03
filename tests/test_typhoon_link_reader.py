"""P4-01 只读入口的最小合成发布包，不重算或修改真实发布。"""
import ast
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from src.member_b.stage3_handoff_reader import SCHEMA as FORECAST_SCHEMA, canonical_id, digest
from src.member_b.typhoon_link_reader import AssociationData, HISTORY_INDEX, SCHEMA, load_association


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2), encoding='utf-8')


class AssociationReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name) / 'association'
        self.release = self.output / 'releases' / 'fixture'
        self.manifest_path = self.release / 'manifest.json'
        self.latest = self.output / 'latest.json'
        self.historical = [{'event_id': 'H1', 'association_status': 'unknown',
                            'method': 'bounded_interpolation', 'candidate_coverage': 'no_candidates',
                            'supported_storm_ids': [], 'excludes_typhoon': False}]
        self.forecast = [{'event_id': 'F1', 'association_status': 'unknown', 'method': 'bounded_interpolation',
                          'availability_mode': 'strict_operational', 'supported_storm_ids': []}]
        self.retrospective = [{**self.forecast[0], 'association_status': 'single_candidate_support',
                               'availability_mode': 'retrospective_issued_as_of', 'supported_storm_ids': ['A']}]
        self.hlinks = [{'event_id': 'H1', 'storm_id': 'A', 'method': method,
                        'association_status': 'unknown'} for method in ('source_times_only', 'bounded_interpolation')]
        self.flinks = [{'event_id': 'F1', 'storm_id': 'A', 'method': method,
                        'availability_mode': mode, 'association_status': 'unknown' if mode == 'strict_operational' else 'supported'}
                       for mode in ('strict_operational', 'retrospective_issued_as_of')
                       for method in ('source_times_only', 'bounded_interpolation')]
        for name, value in {
            'historical/events.json': self.historical,
            'historical/event_typhoon_links.json': self.hlinks,
            'forecast/events.json': self.forecast,
            'forecast/retrospective_events.json': self.retrospective,
            'forecast/event_typhoon_links.json': self.flinks,
        }.items():
            write(self.release / name, value)
        self.identity = {'schema_version': SCHEMA, 'forecast_run_id': 'forecast-v1',
                         'forecast_manifest_sha256': 'b' * 64,
                         'historical_index_sha256': 'a' * 64, 'parameters': {'default_method': 'bounded_interpolation'}}
        self.seal()

    def seal(self, *, manifest_update=None, pointer_update=None):
        manifest = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': canonical_id(self.identity),
                    'identity': deepcopy(self.identity),
                    'files': {path.relative_to(self.release).as_posix(): digest(path)
                              for path in self.release.rglob('*') if path.is_file() and path != self.manifest_path}}
        manifest.update(manifest_update or {})
        write(self.manifest_path, manifest)
        pointer = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': manifest['run_id'],
                   'manifest_path': 'releases/fixture/manifest.json', 'manifest_sha256': digest(self.manifest_path)}
        pointer.update(pointer_update or {})
        write(self.latest, pointer)
        return manifest, pointer

    def active_fixture(self, *, main_latest=False):
        project = Path(self.temp.name)
        main = project / 'outputs/main_forecast/releases/main/manifest.json'
        identity = {'schema_version': FORECAST_SCHEMA, 'fixture_version': 1}
        write(main, {'schema_version': FORECAST_SCHEMA, 'status': 'complete', 'identity': identity,
                     'run_id': canonical_id(identity), 'files': {}})
        history = project / HISTORY_INDEX
        write(history, {'status': 'complete', 'fixture': 'current historical index'})
        self.identity.update(forecast_run_id=canonical_id(identity), forecast_manifest_sha256=digest(main),
                             historical_index_sha256=digest(history))
        self.seal()
        entry = main
        if main_latest:
            entry = project / 'outputs/main_forecast/latest.json'
            write(entry, {'status': 'complete', 'run_id': canonical_id(identity),
                          'manifest_path': 'releases/main/manifest.json', 'manifest_sha256': digest(main)})
        contract = project / 'outputs/contracts/display.json'
        write(contract, {'source': {'entry': entry.relative_to(project).as_posix(),
                                    'run_id': canonical_id(identity), 'manifest_sha256': digest(main)}})
        active = project / 'config/forecast_active_source.json'
        write(active, {'status': 'verified', 'contract_path': contract.relative_to(project).as_posix(),
                       'contract_sha256': digest(contract), 'typhoon_association_v2': {
                           'manifest_path': self.manifest_path.relative_to(project).as_posix(),
                           'manifest_sha256': digest(self.manifest_path), 'run_id': canonical_id(self.identity)}})
        return {'root': project, 'main': main, 'entry': entry, 'history': history, 'contract': contract, 'active': active}

    def refresh_contract_binding(self, paths):
        active = json.loads(paths['active'].read_text(encoding='utf-8'))
        active['contract_sha256'] = digest(paths['contract'])
        write(paths['active'], active)

    def test_manifest_and_latest_bind_the_same_release(self):
        direct, pointer = AssociationData(self.manifest_path), AssociationData(self.latest)
        self.assertEqual(direct.root, self.release)
        self.assertEqual(direct.run_id, pointer.run_id)
        self.assertEqual(direct.manifest['schema_version'], SCHEMA)
        self.assertEqual(len(direct.manifest['files']), 5)

    def test_minimum_four_payload_files_are_valid(self):
        (self.release / 'forecast/retrospective_events.json').unlink()
        self.seal()
        data = AssociationData(self.latest)
        self.assertEqual(len(data.manifest['files']), 4)
        with self.assertRaisesRegex(ValueError, 'not listed'):
            data.events('forecast', 'retrospective_issued_as_of')

    def test_missing_required_file_is_rejected(self):
        (self.release / 'historical/events.json').unlink()
        self.seal()
        with self.assertRaisesRegex(ValueError, 'missing required'):
            AssociationData(self.manifest_path)

    def test_pointer_status_and_schema_are_checked(self):
        self.seal(pointer_update={'status': 'pending'})
        with self.assertRaisesRegex(ValueError, 'pointer'):
            AssociationData(self.latest)
        self.seal(pointer_update={'schema_version': 'wrong'})
        with self.assertRaisesRegex(ValueError, 'pointer'):
            AssociationData(self.latest)

    def test_pointer_hash_and_run_id_are_checked(self):
        self.seal(pointer_update={'manifest_sha256': 'b' * 64})
        with self.assertRaisesRegex(ValueError, 'manifest hash'):
            AssociationData(self.latest)
        self.seal(pointer_update={'run_id': 'different'})
        with self.assertRaisesRegex(ValueError, 'run_id'):
            AssociationData(self.latest)

    def test_manifest_status_schema_and_canonical_identity_are_checked(self):
        for update in ({'status': 'pending'}, {'schema_version': 'wrong'}, {'run_id': 'wrong'}):
            self.seal(manifest_update=update)
            with self.assertRaisesRegex(ValueError, 'identity or schema'):
                AssociationData(self.manifest_path)
        self.identity['schema_version'] = 'wrong'
        self.seal()
        with self.assertRaisesRegex(ValueError, 'identity or schema'):
            AssociationData(self.manifest_path)

    def test_all_payload_hashes_are_checked_at_initialization(self):
        (self.release / 'forecast/retrospective_events.json').write_text('[]', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            AssociationData(self.latest)

    def test_unlisted_and_missing_inventory_members_are_rejected(self):
        extra = self.release / 'extra.json'
        extra.write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'unlisted or missing'):
            AssociationData(self.latest)
        extra.unlink()
        (self.release / 'forecast/events.json').unlink()
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            AssociationData(self.latest)

    def test_manifest_cannot_inventory_itself_or_invalid_checksums(self):
        manifest, _ = self.seal()
        bad_files = dict(manifest['files'], **{'manifest.json': 'a' * 64})
        self.seal(manifest_update={'files': bad_files})
        with self.assertRaisesRegex(ValueError, 'list itself'):
            AssociationData(self.manifest_path)
        bad_files = deepcopy(manifest['files'])
        bad_files['historical/events.json'] = 'no'
        self.seal(manifest_update={'files': bad_files})
        with self.assertRaisesRegex(ValueError, 'checksum'):
            AssociationData(self.manifest_path)

    def test_pointer_cannot_escape_output_directory(self):
        for path in ('../manifest.json', '/manifest.json', 'C:/manifest.json', 'releases\\fixture\\manifest.json'):
            self.seal(pointer_update={'manifest_path': path})
            with self.assertRaises(ValueError):
                AssociationData(self.latest)

    def test_manifest_files_cannot_escape_release_directory(self):
        manifest, _ = self.seal()
        for path in ('../external.json', '/external.json', 'C:/external.json', 'historical\\events.json'):
            bad_files = {**manifest['files'], path: 'a' * 64}
            self.seal(manifest_update={'files': bad_files})
            with self.assertRaises(ValueError):
                AssociationData(self.manifest_path)

    def test_json_cannot_read_unlisted_or_escaping_files(self):
        data = AssociationData(self.latest)
        for name in ('../latest.json', '/etc/passwd', 'C:/data.json', 'forecast\\events.json', 'absent.json'):
            with self.assertRaises(ValueError):
                data.json(name)

    def test_json_and_manifest_return_independent_copies(self):
        data = AssociationData(self.latest)
        value = data.json('historical/events.json')
        value[0]['supported_storm_ids'].append('invented')
        value[0]['association_status'] = 'supported'
        manifest = data.manifest
        manifest['identity']['parameters']['default_method'] = 'invented'
        manifest['files'].clear()
        self.assertEqual(data.events()[0]['association_status'], 'unknown')
        self.assertEqual(data.events()[0]['supported_storm_ids'], [])
        self.assertEqual(data.manifest['identity']['parameters']['default_method'], 'bounded_interpolation')
        self.assertEqual(len(data.manifest['files']), 5)

    def test_mutated_payload_is_detected_on_every_read(self):
        data = AssociationData(self.latest)
        data.events()
        write(self.release / 'historical/events.json', [])
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            data.events()

    def test_changed_latest_does_not_silently_switch_instance(self):
        data = AssociationData(self.latest)
        pointer = json.loads(self.latest.read_text(encoding='utf-8'))
        pointer['comment'] = 'changed even though target is the same'
        write(self.latest, pointer)
        with self.assertRaisesRegex(ValueError, 'entry or manifest changed'):
            data.json('historical/events.json')

    def test_changed_manifest_and_inventory_are_detected_after_initialization(self):
        data = AssociationData(self.manifest_path)
        manifest = data.manifest
        manifest['comment'] = 'changed'
        write(self.manifest_path, manifest)
        with self.assertRaisesRegex(ValueError, 'entry or manifest changed'):
            data.assert_sources()
        self.seal()
        data = AssociationData(self.latest)
        (self.release / 'unlisted.txt').write_text('extra', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'unlisted or missing'):
            data.events()

    def test_source_versions_must_match_explicit_request(self):
        data = AssociationData(self.latest)
        self.assertIs(data.assert_sources(forecast_run_id='forecast-v1', historical_index_sha256='a' * 64,
                                         forecast_manifest_sha256='b' * 64), data)
        with self.assertRaisesRegex(ValueError, 'forecast source version'):
            data.assert_sources(forecast_run_id='forecast-v2')
        with self.assertRaisesRegex(ValueError, 'historical source version'):
            data.assert_sources(historical_index_sha256='b' * 64)
        with self.assertRaisesRegex(ValueError, 'forecast manifest hash'):
            data.assert_sources(forecast_run_id='forecast-v1', forecast_manifest_sha256='c' * 64)

    def test_load_association_binds_current_main_and_historical_sources(self):
        paths = self.active_fixture()
        data = load_association(paths['root'], forecast_run_id=self.identity['forecast_run_id'])
        self.assertEqual(data.run_id, canonical_id(self.identity))
        self.assertEqual(data.event('F1', 'forecast')['association_status'], 'unknown')
        self.assertEqual(data.manifest['identity']['forecast_manifest_sha256'], digest(paths['main']))

    def test_load_association_resolves_main_latest_to_its_manifest(self):
        paths = self.active_fixture(main_latest=True)
        self.assertNotEqual(digest(paths['entry']), digest(paths['main']))
        data = load_association(paths['root'])
        self.assertEqual(data.manifest['identity']['forecast_manifest_sha256'], digest(paths['main']))

    def test_load_association_never_falls_back_to_unbound_sidecar_latest(self):
        paths = self.active_fixture()
        active = json.loads(paths['active'].read_text(encoding='utf-8'))
        del active['typhoon_association_v2']
        write(paths['active'], active)
        # self.latest 指向有效的侧包，但没有 active ref 时不得自动使用它。
        self.assertTrue(self.latest.is_file())
        with self.assertRaisesRegex(ValueError, 'no typhoon_association_v2 reference'):
            load_association(paths['root'])

    def test_load_association_rejects_requested_old_forecast_run(self):
        paths = self.active_fixture()
        with self.assertRaisesRegex(ValueError, 'requested forecast run'):
            load_association(paths['root'], forecast_run_id='old-forecast-run')

    def test_load_association_requires_verified_active_pointer_and_contract_hash(self):
        paths = self.active_fixture()
        active = json.loads(paths['active'].read_text(encoding='utf-8'))
        active['status'] = 'pending'
        write(paths['active'], active)
        with self.assertRaisesRegex(ValueError, 'not verified'):
            load_association(paths['root'])
        active.update(status='verified', contract_sha256='0' * 64)
        write(paths['active'], active)
        with self.assertRaisesRegex(ValueError, 'contract hash'):
            load_association(paths['root'])

    def test_load_association_rejects_sidecar_reference_hash_and_run_id(self):
        paths = self.active_fixture()
        active = json.loads(paths['active'].read_text(encoding='utf-8'))
        active['typhoon_association_v2']['manifest_sha256'] = '0' * 64
        write(paths['active'], active)
        with self.assertRaisesRegex(ValueError, 'active association manifest hash'):
            load_association(paths['root'])
        active['typhoon_association_v2'].update(manifest_sha256=digest(self.manifest_path), run_id='wrong')
        write(paths['active'], active)
        with self.assertRaisesRegex(ValueError, 'active association run_id'):
            load_association(paths['root'])

    def test_load_association_rejects_same_run_with_other_main_manifest_bytes(self):
        paths = self.active_fixture()
        main = json.loads(paths['main'].read_text(encoding='utf-8'))
        main['comment'] = 'run_id is the same but actual manifest bytes changed'
        write(paths['main'], main)
        contract = json.loads(paths['contract'].read_text(encoding='utf-8'))
        contract['source']['manifest_sha256'] = digest(paths['main'])
        write(paths['contract'], contract)
        self.refresh_contract_binding(paths)
        with self.assertRaisesRegex(ValueError, 'association forecast manifest hash'):
            load_association(paths['root'])

    def test_load_association_rejects_changed_historical_index(self):
        paths = self.active_fixture()
        write(paths['history'], {'status': 'complete', 'fixture': 'different index'})
        with self.assertRaisesRegex(ValueError, 'historical source version'):
            load_association(paths['root'])

    def test_load_association_checks_actual_main_manifest_against_contract(self):
        paths = self.active_fixture()
        contract = json.loads(paths['contract'].read_text(encoding='utf-8'))
        contract['source']['manifest_sha256'] = '0' * 64
        write(paths['contract'], contract)
        self.refresh_contract_binding(paths)
        with self.assertRaisesRegex(ValueError, 'active main forecast release'):
            load_association(paths['root'])

    def test_load_association_does_not_allow_mutable_sidecar_latest_ref(self):
        paths = self.active_fixture()
        active = json.loads(paths['active'].read_text(encoding='utf-8'))
        active['typhoon_association_v2']['manifest_path'] = self.latest.relative_to(paths['root']).as_posix()
        active['typhoon_association_v2']['manifest_sha256'] = digest(self.latest)
        write(paths['active'], active)
        with self.assertRaisesRegex(ValueError, 'immutable manifest'):
            load_association(paths['root'])

    def test_load_association_rejects_escaping_active_references(self):
        paths = self.active_fixture()
        active = json.loads(paths['active'].read_text(encoding='utf-8'))
        active['typhoon_association_v2']['manifest_path'] = '../external/manifest.json'
        write(paths['active'], active)
        with self.assertRaisesRegex(ValueError, 'escapes'):
            load_association(paths['root'])

    def test_unknown_status_is_preserved_and_missing_event_is_an_error(self):
        data = AssociationData(self.latest)
        event = data.event('H1')
        self.assertEqual(event['association_status'], 'unknown')
        self.assertEqual(event['candidate_coverage'], 'no_candidates')
        self.assertFalse(event['excludes_typhoon'])
        with self.assertRaisesRegex(ValueError, 'unknown association event'):
            data.event('missing')
        with self.assertRaisesRegex(ValueError, 'unknown association event'):
            data.links('missing')

    def test_forecast_defaults_to_strict_and_retrospective_requires_explicit_mode(self):
        data = AssociationData(self.latest)
        strict = data.events('forecast')
        self.assertEqual(strict[0]['association_status'], 'unknown')
        self.assertEqual(strict[0]['supported_storm_ids'], [])
        retrospective = data.events('forecast', 'retrospective_issued_as_of')
        self.assertEqual(retrospective[0]['association_status'], 'single_candidate_support')
        self.assertEqual(retrospective[0]['supported_storm_ids'], ['A'])
        self.assertEqual(data.links('F1', 'forecast')[0]['availability_mode'], 'strict_operational')
        self.assertEqual(data.links('F1', 'forecast', 'retrospective_issued_as_of')[0]['availability_mode'], 'retrospective_issued_as_of')

    def test_links_default_to_event_method_and_other_method_is_explicit(self):
        data = AssociationData(self.latest)
        links = data.links('H1')
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]['method'], 'bounded_interpolation')
        source = data.links('H1', method='source_times_only')
        self.assertEqual(len(source), 1)
        self.assertEqual(source[0]['method'], 'source_times_only')
        with self.assertRaisesRegex(ValueError, 'unknown association method'):
            data.links('H1', method='invented')

    def test_empty_links_for_known_unknown_event_are_valid(self):
        write(self.release / 'historical/event_typhoon_links.json', [])
        self.seal()
        self.assertEqual(AssociationData(self.latest).links('H1'), [])

    def test_empty_event_collection_is_valid_but_unknown_id_still_errors(self):
        write(self.release / 'historical/events.json', [])
        write(self.release / 'historical/event_typhoon_links.json', [])
        self.seal()
        data = AssociationData(self.latest)
        self.assertEqual(data.events(), [])
        with self.assertRaisesRegex(ValueError, 'unknown association event'):
            data.event('H1')

    def test_bad_chain_or_mode_is_never_silently_redirected(self):
        data = AssociationData(self.latest)
        for chain, mode in (('other', 'strict_operational'), ('historical', 'retrospective_issued_as_of'), ('forecast', 'retrospective')):
            with self.assertRaises(ValueError):
                data.events(chain, mode)

    def test_mixed_forecast_rows_are_rejected(self):
        write(self.release / 'forecast/events.json', self.retrospective)
        self.seal()
        data = AssociationData(self.latest)
        with self.assertRaisesRegex(ValueError, 'mixed forecast'):
            data.events('forecast')

    def test_duplicate_event_identity_is_rejected(self):
        write(self.release / 'historical/events.json', self.historical * 2)
        self.seal()
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            AssociationData(self.latest).events()

    def test_malformed_or_nonfinite_json_is_rejected(self):
        (self.release / 'historical/events.json').write_text('[NaN]', encoding='utf-8')
        self.seal()
        with self.assertRaisesRegex(ValueError, 'non-finite'):
            AssociationData(self.latest).events()

    def test_reader_imports_no_publisher_or_numerical_algorithm(self):
        import src.member_b.typhoon_link_reader as module
        source = Path(module.__file__).read_text(encoding='utf-8')
        tree = ast.parse(source)
        imported = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
        imported += [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
        self.assertFalse(any(name and ('publish' in name or 'typhoon_association_v2' in name or
                                      name.startswith(('numpy', 'pandas', 'xarray'))) for name in imported))

    def test_symlink_payload_is_rejected(self):
        target = Path(self.temp.name) / 'external.json'
        target.write_text('[]', encoding='utf-8')
        path = self.release / 'historical/events.json'
        path.unlink()
        try:
            path.symlink_to(target)
        except OSError:
            self.skipTest('symlink creation unavailable on this Windows account')
        self.seal()
        with self.assertRaisesRegex(ValueError, 'path escapes|symlink'):
            AssociationData(self.latest)


if __name__ == '__main__':
    unittest.main()
