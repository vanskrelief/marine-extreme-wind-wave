"""候选评分：解析几何夹具与真实首对预报，避免把候选分数当匹配概率。"""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import xarray as xr

from src.member_b.forecast_adapter import ROOT, read_json
from src.member_b.forecast_candidates import compare
from src.member_b import run_stage3_candidates as run


class CandidateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.params=read_json(ROOT/run.CONFIG)

    def fixtures(self):
        coords={'valid_time': np.datetime64('2026-09-26T00','ns')+np.arange(6)*np.timedelta64(3,'h'),
                'latitude':np.array([30.,29.5,29.,28.5]),'longitude':np.array([120.,120.5,121.,121.5])}
        dims=('valid_time','latitude','longitude')
        mask=np.zeros((6,4,4),dtype='int32');mask[:,1:3,1:3]=1
        old=xr.Dataset({'event_number':(dims,mask),'analysis_valid':(dims,np.ones_like(mask)),
                        'joint_valid':(dims,np.ones_like(mask)),
                        'baseline_id':('valid_time',['baseline']*6),'baseline_sha256':('valid_time',['sha']*6)},
                       coords={**coords,'init_time':np.datetime64('2026-09-26T00','ns')},
                       attrs={'cycle_id':'old','source_id':'same','rule_version':'same','algorithm_version':'same',
                              'threshold_mode':'climatology_p95','comparison':'>='})
        new=old.copy(deep=True).assign_coords(valid_time=old.valid_time+np.timedelta64(6,'h'),init_time=np.datetime64('2026-09-26T06','ns'))
        new.attrs['cycle_id']='new'
        oe=[{'event_version_id':'old-1','event_number':1,'storm_id':None,'quality_flags':[]}]
        ne=[{'event_version_id':'new-1','event_number':1,'storm_id':None,'quality_flags':[]}]
        return old,new,oe,ne

    def calculate(self, args, params=None):
        return compare(*args, params or self.params)[0]

    def test_absolute_time_intersection_and_extensions(self):
        r=self.calculate(self.fixtures());w=r['window']
        self.assertEqual(w['common_sample_count'],4)
        self.assertEqual(w['common_sampled_span_hours'],9)
        self.assertEqual(w['common_start_utc'],'2026-09-26T06:00:00Z')
        self.assertEqual(len(w['old_only_valid_times_utc']),2)
        self.assertEqual(len(w['new_only_valid_times_utc']),2)

    def test_identical_support_has_unit_score(self):
        r=self.calculate(self.fixtures())['pairs'][0]
        self.assertEqual(r['status'],'candidate')
        self.assertAlmostEqual(r['score'],1)
        self.assertEqual(r['mean_centroid_distance_km'],0)
        self.assertIsNone(r['forecast_family_id'])

    def test_partial_spatial_overlap_known_iou(self):
        old,new,oe,ne=self.fixtures()
        new.event_number.values[:]=0;new.event_number.values[:,1:3,2:4]=1
        r=self.calculate((old,new,oe,ne))['pairs'][0]
        self.assertAlmostEqual(r['score_components']['spacetime_iou'],1/3)
        self.assertGreater(r['mean_centroid_distance_km'],0)

    def test_missing_support_is_not_false_high_similarity(self):
        old,new,oe,ne=self.fixtures()
        new.event_number.values[:]=0;new.event_number.values[:,1:3,2:4]=1
        new.analysis_valid.values[:,1:3,1]=0
        r=self.calculate((old,new,oe,ne))['pairs'][0]
        self.assertAlmostEqual(r['old_event_support_fraction'],.5)
        self.assertEqual(r['status'],'not_comparable')
        self.assertIsNone(r['score'])
        self.assertIn('insufficient_old_event_support',r['reasons'])

    def test_low_global_coverage_with_event_intact(self):
        old,new,oe,ne=self.fixtures()
        new.analysis_valid.values[:]=0;new.analysis_valid.values[:,1:3,1:3]=1
        r=self.calculate((old,new,oe,ne))
        self.assertEqual(r['window']['status'],'not_comparable')
        self.assertIsNone(r['pairs'][0]['score'])

    def test_no_common_times_keeps_window_loss_distinct(self):
        old,new,oe,ne=self.fixtures()
        new=new.assign_coords(valid_time=new.valid_time+np.timedelta64(10,'D'),init_time=new.init_time+np.timedelta64(10,'D'))
        r=self.calculate((old,new,oe,ne))
        self.assertEqual(r['window']['common_sample_count'],0)
        self.assertIsNone(r['pairs'][0]['score_components']['spacetime_iou'])
        self.assertIsNone(r['pairs'][0]['score'])
        self.assertTrue(all(v['status']=='outside_common_window' for v in r['event_visibility']))

    def test_old_event_moves_out_not_disappeared(self):
        old,new,oe,ne=self.fixtures()
        old.event_number.values[2:]=0
        r=self.calculate((old,new,oe,ne))
        self.assertEqual(r['event_visibility'][0]['status'],'outside_common_window')
        self.assertIn('old_event_outside_common_window',r['pairs'][0]['reasons'])
        self.assertIsNone(r['pairs'][0]['score'])

    def test_zero_union_and_empty_events(self):
        old,new,oe,ne=self.fixtures()
        old.event_number.values[2:]=0;new.event_number.values[:4]=0
        r=self.calculate((old,new,oe,ne))['pairs'][0]
        self.assertIsNone(r['score_components']['spacetime_iou'])
        self.assertEqual(r['union_area_sample_sum_km2'],0)
        old.event_number.values[:]=0;new.event_number.values[:]=0
        self.assertEqual(self.calculate((old,new,[],[]))['pairs'],[])

    def test_temporal_overlap_and_insufficient_coactive(self):
        old,new,oe,ne=self.fixtures()
        new.event_number.values[:2]=0
        r=self.calculate((old,new,oe,ne))['pairs'][0]
        self.assertEqual(r['score_components']['temporal_iou'],.5)
        self.assertEqual(r['coactive_samples'],2)
        self.assertEqual(r['status'],'rejected')

    def test_known_storm_conflict_but_unknown_allowed(self):
        args=self.fixtures();args[2][0]['storm_id']='A';args[3][0]['storm_id']='B'
        r=self.calculate(args)['pairs'][0]
        self.assertIn('known_storm_conflict',r['reasons'])
        self.assertEqual(r['status'],'rejected')
        args[3][0]['storm_id']=None
        self.assertEqual(self.calculate(args)['pairs'][0]['status'],'candidate')

    def test_metadata_and_baseline_mismatch_unscored(self):
        for field in ('source_id','rule_version','algorithm_version'):
            args=self.fixtures();args[1].attrs[field]='different'
            self.assertIsNone(self.calculate(args)['pairs'][0]['score'])
        args=self.fixtures();args[1].baseline_sha256.values[:]='bad'
        self.assertIsNone(self.calculate(args)['pairs'][0]['score'])

    def test_grid_mismatch_and_duplicate_time_rejected(self):
        args=self.fixtures();args=list(args);args[1]=args[1].assign_coords(longitude=args[1].longitude+.01)
        with self.assertRaises(ValueError):self.calculate(args)
        args=list(self.fixtures());args[1]=args[1].isel(valid_time=[0,0,2,3,4,5])
        with self.assertRaises(ValueError):self.calculate(args)

    def test_invalid_weights_rejected(self):
        p=copy.deepcopy(self.params);p['score_weights']['spacetime_iou']=1
        with self.assertRaises(ValueError):self.calculate(self.fixtures(),p)

    def test_multiple_candidates_not_forced_to_one(self):
        old,new,oe,ne=self.fixtures()
        new.event_number.values[:,1:3,2]=2
        ne.append({**ne[0],'event_version_id':'new-2','event_number':2})
        r=self.calculate((old,new,oe,ne))
        self.assertEqual(len(r['pairs']),2)
        self.assertTrue(all(p['status']=='candidate' and p['matching_status']=='not_performed' for p in r['pairs']))

    def test_real_pair_and_independent_recalculation(self):
        old,new,oe,ne,p,_=run.load_inputs()
        report,masks=compare(old,new,oe,ne,p)
        self.assertEqual(report['window']['common_sample_count'],23)
        self.assertEqual(report['window']['common_sampled_span_hours'],66)
        r=report['pairs'][0]
        self.assertAlmostEqual(r['score_components']['spacetime_iou'],.810655102610831)
        self.assertAlmostEqual(r['score'],.8623416236285959)
        self.assertEqual(run.independent_check(old,new,oe,ne,report,masks,p)['status'],'passed')

    def test_failed_write_does_not_replace_latest(self):
        with tempfile.TemporaryDirectory() as tmp:
            pointer=Path(tmp)/'latest.json';pointer.write_text('old')
            with patch.object(run,'compare',side_effect=ValueError('injected')):
                with self.assertRaises(ValueError):run.publish(tmp)
            self.assertEqual(pointer.read_text(),'old')


if __name__=='__main__':unittest.main()
