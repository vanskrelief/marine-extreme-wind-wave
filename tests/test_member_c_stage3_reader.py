"""真实冻结包与临时副本测试；不改发布目录、不重新运行算法。"""
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import numpy as np

from src.member_c.forecast_reader import ForecastData, ForecastReadError, ROOT


class ActualReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = ForecastData()
        cls.cycle = '2026092606'

    def test_all_sections(self):
        d = self.data
        self.assertEqual(len(d.cycles()), 4)
        self.assertEqual(len(d.matches()), 3)
        self.assertEqual(len(d.fixed_trends()), 1)
        self.assertEqual(len(d.read_json('area/representative_grid.json')['cells']), 12)

    def test_mapping_does_not_overwrite_source(self):
        e = self.data.events(self.cycle)[0]
        self.assertIsNone(e['forecast_family_id'])
        self.assertEqual(e['cross_cycle_matching_status'], 'not_performed')
        self.assertTrue(e['display_family_mapping']['forecast_family_id'].startswith('FF-'))
        self.assertEqual(e['association_status'], 'unknown')

    def test_copy_isolation(self):
        rows = self.data.cycles(); rows[0]['cycle_id'] = 'bad'
        self.assertEqual(self.data.cycles()[0]['cycle_id'], self.cycle)
        contract = self.data.contract; contract['source']['run_id'] = 'bad'
        self.assertNotEqual(self.data.run_id, 'bad')

    def test_null_is_preserved(self):
        self.assertIsNone(self.data.context(self.cycle)['input_record']['provider_published_at_utc'])

    def test_target_scopes(self):
        point = self.data.target_results('point')
        area = self.data.target_results('area')
        self.assertEqual([w['hours_by_state']['triggered'] for w in point['windows']], [0]*4)
        self.assertEqual([w['hours_by_state']['triggered'] for w in area['windows']], [54,51,54,54])
        self.assertTrue(all(w['estimated_duration_hours']==72 for w in self.data.target_results('point', scope='full_forecast_horizon')['windows']))
        self.assertEqual(len(self.data.target_results('point', self.cycle)['samples']),25)

    def test_time_selection_exact_and_timezone(self):
        a = self.data.field_slice(self.cycle, '2026-09-27T00:00:00Z')
        b = self.data.field_slice(self.cycle, '2026-09-27T08:00:00+08:00')
        np.testing.assert_array_equal(a['hs'], b['hs'])
        self.assertTrue(np.isnan(a['hs']).any())

    def test_time_not_available(self):
        for t in ['2026-09-27T01:00:00Z','2026-10-01T00:00:00Z','2026-09-27T00:00:00']:
            with self.assertRaises((ForecastReadError, ValueError)):
                self.data.field_slice(self.cycle,t)

    def test_unknown_cycle_event_variable(self):
        with self.assertRaises(ForecastReadError): self.data.context('../invalid')
        with self.assertRaises(ForecastReadError): self.data.event(self.cycle,'missing')
        with self.assertRaises(ForecastReadError): self.data.field_slice(self.cycle,'2026-09-27T00:00:00Z',['missing'])

    def test_geometry_and_series(self):
        eid=self.data.events(self.cycle)[0]['event_version_id']
        self.assertEqual(len(self.data.timeseries(self.cycle,eid)),15)
        self.assertTrue(self.data.geometry(self.cycle,'2026-09-27T00:00:00Z',eid)['features'])
        self.assertEqual(self.data.geometry(self.cycle,'2026-09-26T06:00:00Z',eid)['features'],[])

    def test_comparison_direction(self):
        self.assertEqual(len(self.data.adjacent_revisions('2026092618','2026092700')),1)
        with self.assertRaises(ForecastReadError): self.data.adjacent_revisions('2026092700','2026092618')

    def test_json_evidence(self):
        row = self.data.read_json('area/area_samples.json')[0]
        result = self.data.evidence('area/area_samples.json', row['evidence_refs'][0])
        self.assertEqual(result['status'],'bundled')
        self.assertEqual(result['value']['cycle_id'],self.cycle)

    def test_netcdf_evidence_matches_published_point(self):
        row = self.data.read_json('point/point_samples.json')[0]
        result = self.data.evidence('point/point_samples.json',row['evidence_refs'][0])
        self.assertEqual(result['value']['u10_speed'],row['wind_ms'])
        self.assertEqual(result['value']['hs'],row['hs_m'])

    def test_external_evidence_not_opened(self):
        result = self.data.evidence('point/point_samples.json',{'path':'data/not_here.grib','sha256':'0'*64})
        self.assertEqual(result['status'],'external_archive_required')
        self.assertNotIn('value', result)

    def test_bad_evidence_pointer_and_identity(self):
        for pointer in ['/-1','/*','/999999']:
            with self.assertRaises(ForecastReadError): self.data.value('area/area_samples.json',pointer)
        with self.assertRaises(ForecastReadError):
            self.data.evidence('area/area_samples.json',{'path':'area_cells.json','field_or_json_pointer':'/0','evidence_id':'wrong'})

    def test_value_provenance(self):
        result=self.data.value('point/point_samples.json','/0/hs_m','m')
        self.assertEqual(result['source']['handoff_run_id'],self.data.run_id)
        self.assertEqual(result['value'], self.data.read_json('point/point_samples.json')[0]['hs_m'])

    def test_unknown_states_and_empty_review(self):
        self.assertFalse(self.data.state_label('activity','new_state')['mapped'])
        self.assertFalse(self.data.review_queues()['empty_queue_means_approved'])
        self.assertEqual(self.data.review_queues()['matching'],[])

    def test_cache_identity(self):
        self.assertNotEqual(self.data.cache_key('events',cycle=self.cycle),self.data.cache_key('events',cycle='2026092612'))
        self.assertNotEqual(self.data.cache_key('point'),self.data.cache_key('area'))

    def test_selection_errors(self):
        for kind,scope in [('route','fixed_demo_task_window'),('area','bad')]:
            with self.assertRaises(ForecastReadError):self.data.target_results(kind,scope=scope)


class PortableAndCorruptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        base=ROOT/'outputs/member_B_stage3/handoff'
        pointer=json.loads((base/'latest.json').read_text(encoding='utf-8'))
        self.root=Path(self.tmp.name); self.release=self.root/Path(pointer['manifest_path']).parent
        shutil.copytree(base/Path(pointer['manifest_path']).parent,self.release)
        self.entry=self.root/'latest.json'
        self.entry.write_text(json.dumps(pointer),encoding='utf-8')

    def test_relocated_bundle(self):
        d=ForecastData(self.entry)
        self.assertEqual(len(d.target_results('point')['samples']),100)
        self.assertEqual(len(ForecastData(self.release/'manifest.json').cycles()),4)

    def test_cached_file_tamper_rejected(self):
        d=ForecastData(self.entry);d.target_results('point')
        (self.release/'artifacts/point/point_samples.json').write_text('[]')
        with self.assertRaises(ForecastReadError):d.target_results('point')

    def test_missing_file_rejected(self):
        (self.release/'artifacts/area/area_windows.json').unlink()
        with self.assertRaises(ForecastReadError):ForecastData(self.entry)

    def test_pointer_change_rejected_after_load(self):
        d=ForecastData(self.entry)
        self.entry.write_text('{}')
        with self.assertRaises(ForecastReadError):d.cycles()

    def test_manifest_change_rejected(self):
        d=ForecastData(self.entry)
        with (self.release/'manifest.json').open('a') as stream:stream.write(' ')
        with self.assertRaises(ForecastReadError):d.cycles()

    def test_wrong_version_rejected(self):
        pointer=json.loads(self.entry.read_text());pointer['run_id']='wrong'
        self.entry.write_text(json.dumps(pointer))
        with self.assertRaises(ForecastReadError):ForecastData(self.entry)


if __name__ == '__main__':
    unittest.main()
