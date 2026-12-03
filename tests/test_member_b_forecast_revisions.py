"""解析夹具核查符号、并列峰、窗口裁切、缺资料及稳定性门槛。"""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from tests import test_member_b_forecast_candidates as fixtures
from src.member_b.forecast_adapter import ROOT, read_json
from src.member_b.forecast_events import cell_areas
from src.member_b.forecast_revisions import align_window,snapshot,revision,stability
from src.member_b import run_stage3_revisions as run


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.p=read_json(ROOT/run.CONFIG)
        self.a,self.b,ea,eb=fixtures.CandidateTests().fixtures();self.ea=ea[0];self.eb=eb[0]
        for ds in (self.a,self.b):
            for var,val in [('hs',5.),('u10_speed',20.)]:
                ds[var]=(ds.event_number.dims,np.full(ds.event_number.shape,val))

    def result(self):
        ds,s,w=align_window([self.a,self.b],self.p)
        a,ma=snapshot(ds[0],self.ea,s,self.p);b,mb=snapshot(ds[1],self.eb,s,self.p)
        area=cell_areas(ds[0])[0]
        return a,b,ma,mb,area,revision(a,b,ma,mb,area,w['status']=='comparable')

    def test_sign_and_ties(self):
        self.b.hs.values+=.2
        a,b,ma,mb,area,r=self.result()
        self.assertAlmostEqual(r['deltas']['hs']['peak_change'],.2)
        self.assertIsNone(r['deltas']['hs']['peak_time_shift_hours'])
        self.assertEqual(r['deltas']['hs']['peak_time_shift_range_hours'],[-9.,9.])
        self.assertEqual(len(a['peaks']['hs']['all_maxima']),16)

    def test_unique_peak_later(self):
        self.a.hs.values[2,1,1]=6;self.b.hs.values[1,1,1]=7
        r=self.result()[-1]
        self.assertEqual(r['deltas']['hs']['peak_time_shift_hours'],3)
        self.assertEqual(r['deltas']['hs']['peak_change'],1)

    def test_full_peak_leaving_horizon_not_weakening(self):
        self.a.hs.values[0,1,1]=100
        self.assertEqual(self.result()[-1]['deltas']['hs']['peak_change'],0)
        full,_=snapshot(self.a,self.ea,self.a.analysis_valid.values==1,self.p)
        self.assertEqual(full['peaks']['hs']['value'],100)

    def test_added_removed_area_conservation(self):
        self.b.event_number.values[:]=0;self.b.event_number.values[:,1:3,2:4]=1
        a,b,ma,mb,area,r=self.result()
        self.assertAlmostEqual(r['spacetime_iou'],1/3)
        self.assertAlmostEqual(r['added_area_sample_sum_km2'],r['removed_area_sample_sum_km2'])
        self.assertGreater(r['mean_coactive_centroid_distance_km'],0)

    def test_insufficient_support_nulls_delta(self):
        self.b.analysis_valid.values[:,1:3,1]=0
        self.assertIsNone(self.result()[-1]['deltas'])

    def test_incompatible_baseline(self):
        self.b['baseline_id']=('valid_time',['other']*6)
        self.assertIsNone(self.result()[-1]['deltas'])

    def test_event_outside_window(self):
        self.a.event_number.values[2:]=0
        self.assertEqual(self.result()[0]['reasons'][0],'event_outside_window')
        self.assertIsNone(self.result()[-1]['deltas'])

    def test_empty_common_window(self):
        self.b=self.b.assign_coords(valid_time=self.b.valid_time+np.timedelta64(10,'D'))
        self.assertIsNone(self.result()[-1]['deltas'])

    def stable_fixture(self):
        self.a.hs.values[2,1,1]=6;self.b.hs.values[0,1,1]=6.1
        a,b,ma,mb,area,_=self.result();c=copy.deepcopy(b);c['peaks']['hs']['value']=6.3
        return [a,b,c],[ma,mb,mb],area

    def test_stability_inclusive_boundary(self):
        s,m,a=self.stable_fixture()
        self.assertEqual(stability(s,m,a,self.p)['status'],'stable_on_observed_support')

    def test_stability_wave_range_failure(self):
        s,m,a=self.stable_fixture();s[-1]['peaks']['hs']['value']=6.31
        self.assertEqual(stability(s,m,a,self.p)['status'],'not_stable')

    def test_wide_peak_ties_not_arbitrarily_stable(self):
        a,b,ma,mb,area,_=self.result()
        r=stability([a,b,b],[ma,mb,mb],area,self.p)
        self.assertFalse(r['passed']['wave_peak_time_range'])

    def test_stability_missing_or_nonconsecutive(self):
        s,m,a=self.stable_fixture()
        self.assertEqual(stability(s[:2],m[:2],a,self.p)['status'],'information_insufficient')
        self.assertEqual(stability(s,m,a,self.p,consecutive=False)['status'],'information_insufficient')

    def test_stability_all_pairs_not_only_adjacent(self):
        s,m,a=self.stable_fixture();m[2]=np.roll(m[2],2,axis=2)
        self.assertFalse(stability(s,m,a,self.p)['passed']['footprint_overlap'])

    def test_bad_grid_rejected(self):
        self.b=self.b.assign_coords(longitude=self.b.longitude+1)
        with self.assertRaises(ValueError):self.result()

    def test_short_event_insufficient(self):
        self.a.event_number.values[3:]=0
        self.assertIn('insufficient_event_samples',self.result()[0]['reasons'])

    def test_real_four_cycles_and_review_suppression(self):
        loaded=run.load_inputs();r,m=run.calculate(loaded)
        self.assertEqual(len(r['adjacent_revisions']),3)
        self.assertEqual(len(m.valid_time),19)
        latest=r['summary']['latest_stability'][0]['assessment']
        self.assertEqual(latest['status'],'not_stable')
        self.assertAlmostEqual(latest['criteria']['wave_peak_range_m'],.5209896042943001)
        self.assertEqual(latest['criteria']['wave_peak_time_range_hours'],6)
        changed=list(copy.deepcopy(loaded));changed[4][1]['edges'][0]['needs_review']=True
        r,_=run.calculate(changed)
        self.assertEqual(len(r['adjacent_revisions']),2)
        self.assertIsNone(r['structural_records'][0]['scalar_revision'])
        self.assertEqual(r['summary']['latest_stability'][0]['assessment']['status'],'information_insufficient')

    def test_failed_publish_keeps_latest(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d);(out/'latest.json').write_text('previous')
            with patch.object(run,'load_inputs',return_value=(None,)*6+({'v':1},)),patch.object(run,'calculate',side_effect=ValueError('fail')):
                with self.assertRaises(ValueError):run.publish(out)
            self.assertEqual((out/'latest.json').read_text(),'previous')


if __name__=='__main__':unittest.main()
