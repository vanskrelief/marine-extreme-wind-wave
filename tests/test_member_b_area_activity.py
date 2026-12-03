"""区域三态面积边界、真实四轮及不可变发布核查。"""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import xarray as xr
from shapely.geometry import box,mapping

from src.member_b.forecast_adapter import ROOT,read_json
from src.member_b.area_activity import representative_grid,regional_state,sample_area
from src.member_b.point_activity import time_windows
from src.member_b import run_stage3_area_activity as run


class AreaActivityTests(unittest.TestCase):
    def setUp(self):
        self.p=read_json(ROOT/run.CONFIG);self.cell=read_json(ROOT/self.p['cell_rule_ref']['path'])
        dims=('valid_time','latitude','longitude');shape=(3,2,2)
        t=np.datetime64('2026-09-27T00','ns')+np.arange(3)*np.timedelta64(3,'h')
        self.ds=xr.Dataset({k:(dims,np.full(shape,v)) for k,v in [('u10_speed',5.),('hs',1.),('wind_valid',1),('wave_valid',1),('analysis_valid',0),('event_number',0)]},
                           coords={'valid_time':t,'latitude':[30.,29.5],'longitude':[130.,130.5],'init_time':t[0]},attrs={'cycle_id':'test'})
        self.target={'geometry':mapping(box(129.75,29.25,130.75,30.25))}

    def result(self):return sample_area(self.ds,self.target,self.cell,self.p)

    def test_full_valid_below_limits(self):
        rows,cells,g=self.result()
        self.assertEqual(g['cell_count'],4);self.assertEqual(rows[0]['state'],'not_triggered')
        self.assertEqual(rows[0]['coverage_fraction'],1);self.assertEqual(rows[0]['exceedance_fraction'],0)

    def test_area_weight_not_cell_count(self):
        self.ds.hs.values[:,1,:]=3
        rows,_,_=self.result()
        self.assertGreater(rows[0]['exceedance_fraction'],.5)
        self.assertEqual(rows[0]['state'],'triggered')

    def test_or_known_trigger_with_other_missing(self):
        self.ds.wind_valid.values[:]=0;self.ds.hs.values[:]=3
        rows,details,_=self.result()
        self.assertEqual(rows[0]['coverage_fraction'],1);self.assertEqual(rows[0]['joint_valid_fraction'],0)
        self.assertEqual(rows[0]['state'],'triggered');self.assertIsNone(details[0]['wind_ms'])

    def test_all_missing_fraction_null(self):
        self.ds.wind_valid.values[:]=0;self.ds.wave_valid.values[:]=0
        rows,_,_=self.result()
        self.assertIsNone(rows[0]['exceedance_fraction']);self.assertEqual(rows[0]['coverage_fraction'],0)
        self.assertEqual(rows[0]['triggered_fraction_bounds'],[0.,1.])
        self.assertEqual(rows[0]['state'],'insufficient_information')

    def test_coverage_gate_before_high_ratio(self):
        r=regional_state(100,50,50,self.p)
        self.assertEqual(r['exceedance_fraction'],1)
        self.assertEqual(r['state'],'insufficient_information')

    def test_unknown_can_change_region(self):
        r=regional_state(100,90,20,self.p)
        self.assertEqual(r['state'],'insufficient_information')
        self.assertEqual(r['triggered_fraction_bounds'],[.2,.3])

    def test_unknown_cannot_change_nontrigger(self):
        self.assertEqual(regional_state(100,90,10,self.p)['state'],'not_triggered')

    def test_known_trigger_is_sufficient_with_coverage(self):
        self.assertEqual(regional_state(100,80,25,self.p)['state'],'triggered')

    def test_upper_equal_threshold_stays_unknown(self):
        self.assertEqual(regional_state(100,90,15,self.p)['state'],'insufficient_information')

    def test_zero_area_unknown(self):
        r=regional_state(0,0,0,self.p)
        self.assertIsNone(r['coverage_fraction']);self.assertIsNone(r['exceedance_fraction'])

    def test_invalid_areas_or_policy_rejected(self):
        with self.assertRaises(ValueError):regional_state(100,50,60,self.p)
        p=copy.deepcopy(self.p);p['minimum_rule_decidable_coverage']=1.1
        with self.assertRaises(ValueError):regional_state(100,100,50,p)

    def test_polygon_hole_excludes_center(self):
        outer=box(129.75,29.25,130.75,30.25);hole=box(129.9,29.9,130.1,30.1)
        self.target['geometry']=mapping(outer.difference(hole))
        self.assertEqual(self.result()[2]['cell_count'],3)

    def test_boundary_centers_included(self):
        self.target['geometry']=mapping(box(130.,29.5,130.5,30.))
        self.assertEqual(self.result()[2]['cell_count'],4)

    def test_tiny_no_center_is_resolution_insufficient(self):
        self.target['geometry']=mapping(box(130.1,29.6,130.2,29.7))
        rows,_,g=self.result()
        self.assertEqual(g['cell_count'],0);self.assertEqual(rows[0]['state'],'insufficient_information')

    def test_partial_outside_is_not_full_coverage_claim(self):
        self.target['geometry']=mapping(box(129.,29.,131.,31.));self.ds.hs.values[:]=3
        rows,_,_=self.result()
        self.assertEqual(rows[0]['exceedance_fraction'],1)
        self.assertEqual(rows[0]['state'],'insufficient_information')

    def test_grid_spacing_rejected(self):
        self.ds=self.ds.assign_coords(latitude=[30.,29.])
        with self.assertRaises(ValueError):self.result()

    def test_climate_mask_not_activity_gate(self):
        self.ds.hs.values[:]=3
        rows,details,_=self.result()
        self.assertEqual(rows[0]['state'],'triggered');self.assertFalse(details[0]['climate_analysis_available'])

    def test_unknown_breaks_regional_window(self):
        self.ds.hs.values[:]=3;self.ds.wave_valid.values[1]=0;self.ds.wind_valid.values[1]=0
        rows,_,_=self.result();r=time_windows(rows,rows[0]['valid_time_utc'],rows[-1]['valid_time_utc'])
        self.assertEqual(r['hours_by_state']['triggered'],3);self.assertEqual(r['hours_by_state']['insufficient_information'],3)
        self.assertTrue(r['windows'][0]['right_censored'])

    def test_outside_effective_period_unknown(self):
        self.cell['effective_period']['end_utc']='2026-09-26T00:00:00Z';self.ds.hs.values[:]=3
        self.assertEqual(self.result()[0][0]['state'],'insufficient_information')

    def test_real_four_cycle_results_and_evidence(self):
        r=run.calculate(run.load_inputs())
        self.assertEqual(len(r['area_samples']),100);self.assertEqual(len(r['area_cells']),1200)
        self.assertEqual(r['representative_grid']['cell_count'],12)
        self.assertAlmostEqual(r['representative_grid']['represented_area_km2'],33194.88593377335)
        self.assertEqual([c['task_hours_by_state']['triggered'] for c in r['summary']['cycles']],[54,51,54,54])
        for row in r['area_samples']:
            refs=[r['area_cells'][int(e['field_or_json_pointer'][1:])] for e in row['evidence_refs']]
            self.assertEqual(len(refs),12)
            self.assertTrue(all(c['cycle_id']==row['cycle_id'] and c['valid_time_utc']==row['valid_time_utc'] for c in refs))

    def test_failed_publish_preserves_latest(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d);(out/'latest.json').write_text('previous')
            with patch.object(run,'load_inputs',return_value=(None,)*4+({'v':1},)),patch.object(run,'calculate',side_effect=ValueError('failed')):
                with self.assertRaises(ValueError):run.publish(out)
            self.assertEqual((out/'latest.json').read_text(),'previous')


if __name__=='__main__':unittest.main()
