"""Prerequisite support is not event scoring or an independently verified ocean mask."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import shutil

import numpy as np
import xarray as xr

from src.member_b.event_verification_support import REASONS, metric_gates, support_partition
from src.member_b.stage3_handoff_reader import digest, read_json


def pairs():
    dims=('valid_time','latitude','longitude')
    shape=(2,1,5)
    ds=xr.Dataset(coords={'valid_time':np.array(['2026-09-26T06','2026-09-26T09'],dtype='datetime64[h]'),
                          'latitude':[27.], 'longitude':[123.,123.5,124.,124.5,125.]})
    for name in ('forecast_wind_eligible','forecast_wave_eligible','reference_wind_eligible','reference_wave_eligible'):
        ds[name]=(dims,np.ones(shape,dtype='int8'))
    for name in ('forecast_hs','wind_threshold_ms','hs_threshold_m'):
        ds[name]=(dims,np.ones(shape))
    ds['wind_reference_version']=('valid_time',['ERA5T','ERA5'])
    ds['wave_reference_version']=('valid_time',['ERA5T','ERA5T'])
    return ds


def facts(**changes):
    return {**dict.fromkeys(('complete_reference','ocean_policy','reference_rules','coverage_policy',
                'matching_protocol','reference_events','window_admission','full_event_admission',
                'independent_process_admission'),True),**changes}


class EventSupportTests(unittest.TestCase):
    def test_mutually_exclusive_reasons_and_priority(self):
        ds=pairs()
        ds.forecast_wave_eligible.values[0,0,0]=0
        ds.reference_wave_eligible.values[0,0,0:2]=0
        ds.wind_threshold_ms.values[0,0,0:3]=np.nan
        result=support_partition(ds)
        self.assertEqual(result[0,0].tolist(),[0,1,2,4,4])
        self.assertEqual(result[1,0].tolist(),[3]*5)
        self.assertEqual(sum(int((result==i).sum()) for i in range(len(REASONS))),result.size)

    def test_unknown_versions_never_joint_support_and_do_not_become_no_event(self):
        ds=pairs()
        ds['wind_reference_version']=('valid_time',['unavailable','unavailable'])
        ds['wave_reference_version']=('valid_time',['unavailable','unavailable'])
        self.assertTrue((support_partition(ds)==3).all())
        self.assertFalse(metric_gates(**facts(complete_reference=False))['window_event_scores']['eligible'])

    def test_ocean_and_window_and_independence_are_separate_gates(self):
        result=metric_gates(**facts(ocean_policy=False))
        self.assertTrue(all(not item['eligible'] for item in result.values()))
        result=metric_gates(**facts(window_admission=False))
        self.assertTrue(result['development_matching']['eligible'])
        self.assertFalse(result['window_event_scores']['eligible'])
        result=metric_gates(**facts(full_event_admission=False,independent_process_admission=False))
        self.assertTrue(result['window_event_scores']['eligible'])
        self.assertFalse(result['full_event_metrics']['eligible'])
        self.assertFalse(result['independent_event_scores']['eligible'])

    def test_each_required_prerequisite_blocks_even_when_others_pass(self):
        for key in ('complete_reference','ocean_policy','reference_rules','coverage_policy','matching_protocol','reference_events'):
            result=metric_gates(**facts(**{key:False}))
            self.assertTrue(all(not row['eligible'] and key in row['missing_prerequisites'] for row in result.values()))
        self.assertTrue(all(row['eligible'] for row in metric_gates(**facts()).values()))

    def test_truthy_strings_or_unknown_are_not_admission(self):
        for value in ('accepted',None,1,[]):
            with self.assertRaises(ValueError):
                metric_gates(**facts(ocean_policy=value))

    def test_publication_rejects_implementation_drift(self):
        from scripts import audit_p4_03d_support as audit
        with patch.object(audit,'LOADED_HASHES',{name:'changed' for name in audit.CODE}):
            with self.assertRaisesRegex(ValueError,'changed; restart'):
                audit.publish()


class EventSupportArtifactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project=Path(__file__).resolve().parents[1]
        pointer=cls.project/'outputs/p4_03d_audit/latest.json'
        if not pointer.exists():
            raise unittest.SkipTest('No actual support audit published yet')
        cls.source=(cls.project/read_json(pointer)['manifest']['path']).parent

    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)/'audit-copy'
        shutil.copytree(self.source,self.root)

    def test_corrupt_payload_rejected(self):
        from scripts.check_p4_03d_support import check
        (self.root/'gates.json').write_text('{}',encoding='utf-8')
        with self.assertRaises(AssertionError):
            check(self.root/'manifest.json')

    def test_forged_counts_with_matching_hash_rejected_by_original_data(self):
        from scripts.check_p4_03d_support import check
        path=self.root/'support_by_time.json'
        value=read_json(path)
        value['rows'][0]['counts']['joint_physical_threshold_support']+=1
        path.write_text(json.dumps(value),encoding='utf-8')
        manifest=read_json(self.root/'manifest.json')
        manifest['files'][path.name]=digest(path)
        (self.root/'manifest.json').write_text(json.dumps(manifest),encoding='utf-8')
        with self.assertRaises(AssertionError):
            check(self.root/'manifest.json')


if __name__=='__main__':
    unittest.main()
