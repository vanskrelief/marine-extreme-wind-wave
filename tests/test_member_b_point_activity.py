"""第8步：三态真值表与解析时间窗，真实数据不调阈值制造超限。"""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import xarray as xr

from src.member_b.forecast_adapter import ROOT,read_json
from src.member_b.point_activity import judge,sample_point,time_windows,compare_windows,utc
from src.member_b import run_stage3_point_activity as run


class PointActivityTests(unittest.TestCase):
    def setUp(self):
        self.p=read_json(ROOT/run.CONFIG)
        self.target=read_json(ROOT/self.p['target_ref']['path'])['features'][0]

    def rows(self,states):
        return [{'valid_time_utc':utc(np.datetime64('2026-09-27T00')+np.timedelta64(3*i,'h')),
                 'state':s,'triggered_variables':['hs_m'] if s=='triggered' else []} for i,s in enumerate(states)]

    def cube(self):
        t=np.datetime64('2026-09-27T00','ns')+np.arange(25)*np.timedelta64(3,'h')
        dims=('valid_time','latitude','longitude');shape=(25,1,1)
        ds=xr.Dataset({v:(dims,np.full(shape,val)) for v,val in [('u10_speed',9.),('hs',1.),('wind_valid',1),('wave_valid',1),('analysis_valid',0),('event_number',0)]},
                      coords={'valid_time':t,'latitude':[27.],'longitude':[125.],'init_time':t[0]},attrs={'cycle_id':'test'})
        return ds

    def test_all_nine_or_states(self):
        values=[(np.nan,False),(1.,True),(20.,True)]
        for i,(w,wv) in enumerate(values):
            for j,(h,hv) in enumerate(values):
                expected='triggered' if 2 in (i,j) else ('not_triggered' if i==j==1 else 'insufficient_information')
                self.assertEqual(judge(w,h,wv,hv,self.p)['state'],expected)

    def test_threshold_equality_triggers(self):
        self.assertEqual(judge(10,1,True,True,self.p)['triggered_variables'],['wind_ms'])
        self.assertEqual(judge(9,2,True,True,self.p)['triggered_variables'],['hs_m'])

    def test_missing_other_variable_keeps_trigger_and_missingness(self):
        r=judge(np.nan,3,False,True,self.p)
        self.assertEqual(r['state'],'triggered');self.assertFalse(r['data_coverage']['joint_valid'])
        self.assertTrue(r['data_coverage']['rule_decidable']);self.assertIsNone(r['wind_ms'])

    def test_invalid_flag_overrides_large_value(self):
        self.assertEqual(judge(100,1,False,True,self.p)['state'],'insufficient_information')

    def test_nonfinite_is_unknown(self):
        self.assertEqual(judge(np.inf,1,True,True,self.p)['state'],'insufficient_information')

    def test_negative_known_value_rejected(self):
        with self.assertRaises(ValueError):judge(-1,1,True,True,self.p)

    def test_missing_climate_and_zero_event_does_not_block_activity(self):
        ds=self.cube();ds.hs.values[:]=3
        r=sample_point(ds,self.target,self.p)
        self.assertEqual(r[0]['state'],'triggered');self.assertFalse(r[0]['climate_analysis_available'])
        self.assertEqual(r[0]['event_number'],0)

    def test_climate_event_does_not_force_task_trigger(self):
        ds=self.cube();ds.event_number.values[:]=1;ds.analysis_valid.values[:]=1
        self.assertEqual(sample_point(ds,self.target,self.p)[0]['state'],'not_triggered')

    def test_off_grid_does_not_choose_nearest(self):
        target=copy.deepcopy(self.target);target['geometry']['coordinates'][0]=125.1
        r=sample_point(self.cube(),target,self.p)[0]
        self.assertEqual(r['state'],'insufficient_information');self.assertIsNone(r['grid_indices'])

    def test_rule_effective_period(self):
        p=copy.deepcopy(self.p);p['effective_period']['end_utc']='2026-09-27T00:00:00Z'
        r=sample_point(self.cube(),self.target,p)
        self.assertEqual(r[1]['state'],'insufficient_information')

    def test_25_samples_only_72_hours_terminal_trigger_zero_duration(self):
        rows=self.rows(['not_triggered']*24+['triggered'])
        r=time_windows(rows,rows[0]['valid_time_utc'],rows[-1]['valid_time_utc'])
        self.assertEqual(r['hours_by_state']['not_triggered'],72)
        self.assertEqual(r['hours_by_state']['triggered'],0)

    def test_all_triggered_72_not_75(self):
        rows=self.rows(['triggered']*25)
        r=time_windows(rows,rows[0]['valid_time_utc'],rows[-1]['valid_time_utc'])
        self.assertEqual(r['hours_by_state']['triggered'],72);self.assertEqual(len(r['windows']),1)

    def test_unknown_breaks_continuity(self):
        rows=self.rows(['triggered','insufficient_information','triggered','not_triggered'])
        r=time_windows(rows,rows[0]['valid_time_utc'],rows[-1]['valid_time_utc'])
        self.assertEqual([w['state'] for w in r['windows']],['triggered','insufficient_information','triggered'])
        self.assertTrue(r['windows'][0]['right_censored']);self.assertTrue(r['windows'][2]['left_censored'])

    def test_fractional_task_clipping(self):
        rows=self.rows(['triggered','not_triggered','triggered'])
        r=time_windows(rows,'2026-09-27T01:00:00Z','2026-09-27T05:00:00Z')
        self.assertEqual(r['hours_by_state']['triggered'],2)
        self.assertEqual(r['hours_by_state']['not_triggered'],2)

    def test_outside_horizon_is_unknown(self):
        rows=self.rows(['triggered']*3)
        r=time_windows(rows,'2026-09-26T21:00:00Z','2026-09-27T09:00:00Z')
        self.assertEqual(r['hours_by_state']['triggered'],6)
        self.assertEqual(r['hours_by_state']['insufficient_information'],6)

    def test_gap_not_bridged(self):
        rows=self.rows(['triggered']*4);del rows[1]
        r=time_windows(rows,rows[0]['valid_time_utc'],rows[-1]['valid_time_utc'])
        self.assertEqual(r['hours_by_state']['insufficient_information'],6)
        self.assertEqual(r['hours_by_state']['triggered'],3)

    def test_empty_samples_all_unknown(self):
        r=time_windows([],'2026-09-27T00:00:00Z','2026-09-27T06:00:00Z')
        self.assertEqual(r['hours_by_state']['insufficient_information'],6)

    def test_duplicate_time_rejected(self):
        rows=self.rows(['triggered']*2);rows[1]['valid_time_utc']=rows[0]['valid_time_utc']
        with self.assertRaises(ValueError):time_windows(rows,'2026-09-27T00:00:00Z','2026-09-27T06:00:00Z')

    def test_known_transition_and_unknown_not_disappearance(self):
        a=self.rows(['triggered','not_triggered','not_triggered']);b=self.rows(['insufficient_information','triggered','not_triggered'])
        old=time_windows(a,a[0]['valid_time_utc'],a[-1]['valid_time_utc']);new=time_windows(b,b[0]['valid_time_utc'],b[-1]['valid_time_utc'])
        r=compare_windows(old,new)
        self.assertEqual(r['newly_triggered_hours'],3);self.assertEqual(r['no_longer_triggered_hours'],0)
        self.assertIsNone(r['triggered_duration_change_hours'])

    def test_different_windows_rejected(self):
        r=time_windows([],'2026-09-27T00:00:00Z','2026-09-27T06:00:00Z');s=copy.deepcopy(r);s['window_end']='2026-09-27T09:00:00Z'
        with self.assertRaises(ValueError):compare_windows(r,s)

    def test_real_four_cycles(self):
        result=run.calculate(run.load_inputs())
        self.assertEqual(len(result['point_samples']),100)
        self.assertEqual(len(result['point_windows']),8)
        for r in result['summary']['cycles']:
            self.assertEqual(r['full_horizon_hours_by_state']['not_triggered'],72)
            self.assertEqual(r['task_hours_by_state']['not_triggered'],54)
        for group in result['point_windows']:
            for w in group['windows']:
                for ref in w['evidence_refs']:
                    i=int(ref['field_or_json_pointer'][1:]);self.assertEqual(result['point_samples'][i]['evidence_id'],ref['evidence_id'])

    def test_failed_publication_keeps_pointer(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d);(out/'latest.json').write_text('old')
            with patch.object(run,'load_inputs',return_value=(None,None,None,{'x':1})),patch.object(run,'calculate',side_effect=ValueError('failed')):
                with self.assertRaises(ValueError):run.publish(out)
            self.assertEqual((out/'latest.json').read_text(),'old')


if __name__=='__main__':unittest.main()
