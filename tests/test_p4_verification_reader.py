"""Synthetic reader contracts; fixtures are never installed in project outputs."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from streamlit.testing.v1 import AppTest
from src.member_b.stage3_handoff_reader import canonical_id, digest
from src.member_c.verification_reader import AUDIT, MODE, SCHEMA, load_result
from src.member_c.verification_view import table_rows


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


class VerificationReaderTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cycle = '2026092606'
        self.source = {'run_id': 'forecast-fixture', 'manifest_sha256': 'source-manifest',
                       'event_masks_sha256': 'cycle-bytes'}
        identity = {'mode': MODE, 'pair_release': {'path': 'synthetic-only'},
                    'forecast_source': {'source': {k:v for k,v in self.source.items() if k!='event_masks_sha256'}},
                    'forecast_files': {self.cycle: {'path': 'synthetic-only.nc', 'sha256': 'cycle-bytes'}},
                    'reference_files': []}
        self.run = canonical_id(identity)
        self.folder = self.root/AUDIT/'releases'/self.run
        rows = []
        for field in ('wind_speed', 'hs'):
            for scope, groups in [('lead', [str(i) for i in range(0,73,3)]),
                                  ('band', ['0','(0,24]','(24,48]','(48,72]'])]:
                for group in groups:
                    rows.append({'field': field, 'scope': scope, 'lead_group': group,
                        'units': 'm/s' if field=='wind_speed' else 'm',
                        'reference_time_window_complete': True, 'reference_time_counts': {'ERA5T': 1},
                        'status': 'computed', 'bias': 1., 'mae': 1., 'rmse': 1.,
                        'area_weighted_bias': 1., 'area_weighted_mae': 1., 'area_weighted_rmse': 1.,
                        'n_pairs': 691, 'n_expected_grid_times': 841,
                        'coverage_fraction': 691/841, 'area_coverage_fraction': .8})
        self.rows = rows
        write(self.folder/'metrics.json', {'schema_version':'p4-03c-metrics-v1', 'mode':MODE,
              'scope':'pointwise_physical_errors_against_reanalysis_not_observation_truth',
              'independent_scoring_enabled':False, 'independent_process_count':0, 'event_scores_generated':False,
              'cycle_count':1, 'cycles':[{'cycle_id':self.cycle,'sample_role':'same_process_integration','rows':rows}]})
        checker = self.folder/'implementation/scripts/check_p4_03_continuous.py'
        checker.parent.mkdir(parents=True)
        checker.write_text('# SYNTHETIC TEST FIXTURE ONLY', encoding='utf-8')
        self.manifest = {'schema_version':SCHEMA,'status':'complete','run_id':self.run,'identity':identity,
                         'files':{p.relative_to(self.folder).as_posix():digest(p) for p in self.folder.rglob('*') if p.is_file()}}
        self.pointer = {'status':'verified','run_id':self.run,'independent_scoring_enabled':False,
                        'manifest_path':f'{AUDIT}/releases/{self.run}/manifest.json',
                        'validation':{'path':f'{AUDIT}/validations/{self.run}/verification.json'}}
        self.receipt = {'status':'passed','run_id':self.run,'mode':MODE,
                        'oracle':'independent_scalar_math_hypot_fsum_original_files',
                        'validation_code_sha256':digest(checker), 'independent_scoring_enabled':False,
                        'comparisons':[{'cycle_id':self.cycle,'metric_rows_verified':58,'grid_time_samples_per_variable':21025}]}
        self.commit()

    def commit(self):
        write(self.folder/'manifest.json',self.manifest)
        self.pointer['manifest_sha256'] = digest(self.folder/'manifest.json')
        self.receipt['manifest_sha256'] = self.pointer['manifest_sha256']
        receipt = self.root/self.pointer['validation']['path']
        write(receipt,self.receipt)
        self.pointer['validation']['sha256'] = digest(receipt)
        write(self.root/AUDIT/'latest.json',self.pointer)

    def read(self, source=None, cycle=None):
        return load_result(cycle or self.cycle, source or self.source, root=self.root)

    def test_exact_source_and_identical_cycle_across_releases(self):
        result = self.read()
        self.assertEqual(result['status'],'available')
        self.assertEqual(result['binding']['method'],'same_forecast_release')
        self.assertEqual(len(result['rows']),58)
        self.assertEqual(result['evidence']['metrics']['json_pointer'],'/cycles/0')
        result['rows'][0]['bias'] = 999
        self.assertEqual(self.read()['rows'][0]['bias'],1.)
        other = {**self.source,'run_id':'new-publication','manifest_sha256':'new-manifest'}
        self.assertEqual(self.read(other)['binding']['method'],'identical_cycle_file')

    def test_other_cycle_missing_pointer_and_no_stale_results(self):
        self.assertEqual(self.read(cycle='2026110600')['status'],'not_published')
        self.assertEqual(self.read()['status'],'available')
        (self.root/AUDIT/'latest.json').unlink()
        self.assertEqual(self.read()['status'],'not_published')

    def test_source_mismatch_and_same_run_manifest_mismatch(self):
        for source in [{**self.source,'event_masks_sha256':'changed'},
                       {**self.source,'manifest_sha256':'changed'}]:
            self.assertEqual(self.read(source)['status'],'unavailable')

    def test_pilots_and_external_paths_rejected(self):
        for changes in [{'status':'development_pilot'},
                        {'manifest_path':f'{AUDIT}/pilots/{self.run}/manifest.json'},
                        {'manifest_path':'../outside/manifest.json'}]:
            write(self.root/AUDIT/'latest.json',{**self.pointer,**changes})
            self.assertEqual(self.read()['status'],'unavailable')

    def test_payload_or_receipt_corruption_rejected_after_success(self):
        self.assertEqual(self.read()['status'],'available')
        (self.folder/'metrics.json').write_text('{}',encoding='utf-8')
        self.assertEqual(self.read()['status'],'unavailable')

    def test_receipt_wrong_mode_or_incomplete_selected_cycle(self):
        for mode in ['partial_reference_development_pilot',MODE]:
            self.receipt['mode']=mode
            if mode==MODE:
                self.receipt['comparisons'][0]['grid_time_samples_per_variable']=6*841
            self.commit()
            self.assertEqual(self.read()['status'],'unavailable')

    def test_incomplete_time_axis_or_duplicate_lead_rows_rejected(self):
        path=self.folder/'metrics.json'
        original=json.loads(path.read_text(encoding='utf-8'))
        for failure in ('time','duplicate'):
            value=json.loads(json.dumps(original))
            if failure=='time':
                value['cycles'][0]['rows'][0]['reference_time_window_complete']=False
            else:
                value['cycles'][0]['rows'][1]=value['cycles'][0]['rows'][0]
            write(path,value)
            self.manifest['files']['metrics.json']=digest(path)
            self.commit()
            self.assertEqual(self.read()['status'],'unavailable')

    def test_full_denominators_retained_when_versions_split(self):
        row = dict(self.rows[0],scope='band',status='mixed_reference_versions_use_separate_results',bias=None,mae=None,rmse=None)
        row['reference_time_counts']={'ERA5':1,'ERA5T':1}
        row['by_reference_version']={'ERA5':dict(self.rows[0],n_expected_grid_times=420),
                                     'ERA5T':dict(self.rows[0],n_expected_grid_times=421)}
        rows=table_rows([row],'band')
        self.assertEqual([r['预期格点时次数'] for r in rows],[841,420,421])
        self.assertIsNone(rows[0]['Bias'])
        self.assertIn('仅该版本时段',rows[1]['参考版本'])

    def test_ui_reads_validated_fixture_and_removes_table_on_failure(self):
        script = ("from pathlib import Path\nfrom src.member_c.verification_reader import load_result\n"
                  "from src.member_c.verification_view import render_result\n"
                  f"value=load_result({self.cycle!r},{self.source!r},root=Path({str(self.root)!r}))\n"
                  "render_result(value,'fixture')\n")
        app=AppTest.from_string(script).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe),2)
        self.assertEqual(app.dataframe[0].value.shape[0],8)
        self.assertEqual(app.dataframe[1].value.shape[0],50)
        self.assertEqual(len(app.get('download_button')),1)
        (self.folder/'metrics.json').write_text('{}',encoding='utf-8')
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe),0)
        self.assertEqual(len(app.get('download_button')),0)
        self.assertTrue(app.warning)


if __name__=='__main__':
    unittest.main()
