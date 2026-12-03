"""成员B接口验收：人工基准均显式标为测试，不是历史气候结论。"""
from pathlib import Path
import copy
import json
import shutil
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
import pandas as pd
import xarray as xr
from shapely.geometry import shape, Point
from src.member_b.event_geojson import footprint
from src.member_b.threshold_modes import read_thresholds, sha256
from src.member_b.run_member_b import ROOT, execute, verify_run, validate_cube, validate_config


def toy_cube(times=None):
    times = pd.date_range('2026-07-01', periods=4, freq='3h') if times is None else times
    dims = ('valid_time','latitude','longitude')
    coords = dict(valid_time=times, latitude=[27.5,27.,26.5,26.], longitude=[124.5,125.,125.5,126.])
    size = (len(times),4,4)
    ds = xr.Dataset({k:(dims,np.full(size,v,dtype=float)) for k,v in [('u10_speed',20),('hs',5),('wind_valid',1),('wave_valid',1),('joint_valid',1)]},coords=coords)
    ds.u10_speed.attrs['units']='m/s';ds.hs.attrs['units']='m'
    return ds


def baseline(ds, monthly=False):
    dims = ('month','latitude','longitude') if monthly else ('latitude','longitude')
    coords = dict(latitude=ds.latitude,longitude=ds.longitude)
    if monthly:coords['month']=[6,7]
    size = (2,4,4) if monthly else (4,4)
    b = xr.Dataset({k:(dims,np.full(size,v,dtype=float)) for k,v in [('wind_threshold_ms',10),('hs_threshold_m',4)]},coords=coords)
    b.wind_threshold_ms.attrs['units']='m/s';b.hs_threshold_m.attrs['units']='m'
    b.attrs.update(baseline_id='SYNTHETIC-NOT-CLIMATE',source='hand-built test fixture, not observations',
                   reference_start='2000-01-01',reference_end='2020-12-31',quantile=.95,
                   seasonality='calendar_month' if monthly else 'year_round',sample_interval_hours=3,
                   variable_statistic='instantaneous',wind_variable='u10_speed',wave_variable='hs',is_demo=1)
    return b


class MemberBTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.cfg=json.loads((ROOT/'config/event_rules_v0.1.json').read_text(encoding='utf-8'))
        self.ds=toy_cube()

    def tearDown(self):self.tmp.cleanup()

    def save_baseline(self,b):
        path=self.root/'baseline.nc';b.to_netcdf(path,engine='h5netcdf');return path

    def p95(self,b=None,ds=None,allow=True):
        cfg=dict(self.cfg,threshold_mode='climatology_p95')
        return read_thresholds(self.ds if ds is None else ds,cfg,self.save_baseline(baseline(self.ds) if b is None else b),allow)

    def make_inputs(self,ds=None):
        ds=self.ds if ds is None else ds
        cube=self.root/'cube.nc';ds.to_netcdf(cube,engine='h5netcdf')
        track=self.root/'track.csv'
        pd.DataFrame(dict(valid_time_utc=pd.DatetimeIndex(ds.valid_time.values),latitude=27.,longitude=125.,storm_id='TEST')).to_csv(track,index=False)
        return dict(input=str(cube),track_input=str(track),case_id='TEST',storm_id='TEST',source_status='synthetic test fixture')

    def test_absolute_defaults_and_unknown_mode(self):
        fields,meta=read_thresholds(self.ds,self.cfg)
        self.assertTrue(np.all(fields.wind_threshold_ms.values==17.2))
        self.assertFalse(meta['is_demo'])
        with self.assertRaises(ValueError):read_thresholds(self.ds,dict(self.cfg,threshold_mode='typo'))

    def test_missing_baseline_no_fallback(self):
        for path in (None,self.root/'missing.nc'):
            with self.assertRaisesRegex(ValueError,'必须提供'):
                read_thresholds(self.ds,dict(self.cfg,threshold_mode='climatology_p95'),path)

    def test_demo_requires_explicit_permission(self):
        with self.assertRaisesRegex(ValueError,'人工基准'):self.p95(allow=False)

    def test_year_round_and_reordered_coordinates(self):
        b=baseline(self.ds).isel(latitude=slice(None,None,-1))
        fields,meta=self.p95(b)
        np.testing.assert_array_equal(fields.latitude,self.ds.latitude)
        self.assertEqual(fields.wind_threshold_ms.shape,self.ds.u10_speed.shape)
        self.assertEqual(meta['quantile'],.95)

    def test_month_boundary_selects_correct_threshold(self):
        ds=toy_cube(pd.date_range('2026-06-30T18:00',periods=4,freq='3h'))
        b=baseline(ds,True);b.wind_threshold_ms.loc[dict(month=7)]=30
        fields,_=self.p95(b,ds)
        np.testing.assert_array_equal(fields.wind_threshold_ms[:,0,0],[10,10,30,30])

    def test_metadata_units_calendar_grid_and_missing_rejected(self):
        changes=[lambda b:b.attrs.pop('source'),lambda b:b.attrs.update(quantile=.98),
                 lambda b:b.attrs.update(reference_end='2026-07-01'),lambda b:b.attrs.update(reference_start='2020-01-01'),
                 lambda b:b.attrs.update(variable_statistic='six_hour_max'),
                 lambda b:b.attrs.update(wind_variable='gust'),
                 lambda b:b.wind_threshold_ms.attrs.update(units='knots'),
                 lambda b:b.wind_threshold_ms.values.__setitem__((0,0),np.nan),
                 lambda b:b.hs_threshold_m.values.__setitem__((0,0),-1)]
        for change in changes:
            b=baseline(self.ds);change(b)
            with self.subTest(change=change):
                with self.assertRaises(ValueError):self.p95(b)
        b=baseline(self.ds).assign_coords(longitude=self.ds.longitude+.1)
        with self.assertRaisesRegex(ValueError,'格点'):self.p95(b)
        b=baseline(self.ds,True).sel(month=[6])
        with self.assertRaisesRegex(ValueError,'月份'):self.p95(b)

    def test_masked_land_threshold_nan_allowed(self):
        ds=self.ds.copy(deep=True)
        for key in ['wind_valid','wave_valid','joint_valid']:ds[key][:,0,0]=0
        b=baseline(ds);b.wind_threshold_ms[0,0]=np.nan;b.hs_threshold_m[0,0]=np.nan
        fields,_=self.p95(b,ds)
        self.assertTrue(np.isnan(fields.hs_threshold_m[:,0,0]).all())

    def test_geojson_hole_orientation_and_disconnected_cells(self):
        cells=np.argwhere(np.array([[1,1,1],[1,0,1],[1,1,1]],bool))
        geom=footprint(cells,np.array([1.,.5,0]),np.array([10.,10.5,11.]))
        self.assertTrue(geom.is_valid);self.assertEqual(len(geom.interiors),1)
        self.assertTrue(geom.exterior.is_ccw);self.assertFalse(geom.interiors[0].is_ccw)
        self.assertFalse(geom.covers(Point(10.5,.5)));self.assertEqual(geom.area,2.)
        diag=footprint(np.array([[0,0],[1,1]]),np.array([1.,.5]),np.array([10.,10.5]))
        self.assertEqual(diag.geom_type,'MultiPolygon');self.assertTrue(diag.is_valid)

    def test_frozen_rule_and_bad_time_axis_rejected(self):
        bad=copy.deepcopy(self.cfg);bad['comparison']='>'
        with self.assertRaises(ValueError):validate_config(bad)
        with self.assertRaises(ValueError):validate_cube(self.ds.isel(valid_time=[0,1,3]))

    def test_integrated_p95_uses_baseline_for_region_and_point(self):
        overrides=self.make_inputs();path=self.save_baseline(baseline(self.ds))
        run=execute(output_root=self.root/'runs',baseline_path=path,mode='climatology_p95',allow_demo=True,overrides=overrides)
        m=verify_run(run);self.assertTrue(m['is_demo'])
        for rel in ['region/events.json','point/point_events.json']:
            event=json.loads((run/rel).read_text(encoding='utf-8'))[0]
            self.assertEqual(event['run_id'],m['run_id']);self.assertEqual(event['sampled_span_hours'],9)
            self.assertEqual(event['threshold_mode'],'climatology_p95')
        self.assertEqual(pd.read_csv(run/'point/point_series.csv').wind_threshold_ms.unique().tolist(),[10.])

    def test_month_boundary_changes_detection_end_to_end(self):
        ds=toy_cube(pd.date_range('2026-06-30T18:00',periods=4,freq='3h'))
        overrides=self.make_inputs(ds);b=baseline(ds,True);b.wind_threshold_ms.loc[dict(month=7)]=30
        run=execute(output_root=self.root/'runs',baseline_path=self.save_baseline(b),mode='climatology_p95',allow_demo=True,overrides=overrides)
        for rel in ['region/events.json','point/point_events.json']:
            self.assertEqual(json.loads((run/rel).read_text()),[])
        self.assertEqual(pd.read_csv(run/'point/point_series.csv').state.tolist(),['compound','compound','wave_only','wave_only'])

    def test_empty_outputs_have_headers_and_valid_geometry_collection(self):
        overrides=self.make_inputs();overrides.update(wind_threshold_ms=1000,hs_threshold_m=1000)
        run=execute(output_root=self.root/'runs',overrides=overrides)
        self.assertEqual(json.loads((run/'region/objects.geojson').read_text())['features'],[])
        self.assertEqual(json.loads((run/'region/events.json').read_text()),[])
        for rel,key in [('region/nodes.csv','node_id'),('region/edges.csv','source'),
                        ('region/review_queue.csv','review_id'),('region/event_timeseries.csv','event_id')]:
            frame=pd.read_csv(run/rel);self.assertIn(key,frame.columns);self.assertIn('run_id',frame.columns);self.assertTrue(frame.empty)

    def test_all_missing_no_events_and_unknown_states(self):
        ds=self.ds.copy(deep=True)
        for key in ['u10_speed','hs']:ds[key][:]=np.nan
        for key in ['wind_valid','wave_valid','joint_valid']:ds[key][:]=0
        run=execute(output_root=self.root/'runs',overrides=self.make_inputs(ds))
        frame=pd.read_csv(run/'point/point_series.csv')
        self.assertTrue(frame.compound_exceed.isna().all());self.assertTrue(frame.state.eq('insufficient_data').all())

    def test_repeat_changes_tamper_and_failure_publication(self):
        overrides=self.make_inputs();out=self.root/'runs'
        first=execute(output_root=out,overrides=overrides);before=sha256(first/'manifest.json')
        again=execute(output_root=out,overrides=overrides)
        self.assertEqual(first,again);self.assertEqual(before,sha256(first/'manifest.json'))
        second=execute(output_root=out,overrides=dict(overrides,wind_threshold_ms=21))
        self.assertNotEqual(first,second);verify_run(first)
        pointer=(out/'latest.json').read_bytes()
        with patch('src.member_b.plot_point_events.plot_versioned',side_effect=RuntimeError('injected failure')):
            with self.assertRaises(RuntimeError):execute(output_root=out,overrides=dict(overrides,wind_threshold_ms=22))
        self.assertEqual(pointer,(out/'latest.json').read_bytes())
        (first/'point/point_events.json').write_text('[]')
        with self.assertRaisesRegex(ValueError,'校验失败'):execute(output_root=out,overrides=overrides)

    def test_real_case_regression_and_geojson_spherical_area(self):
        run=execute(output_root=self.root/'real')
        region=json.loads((run/'region/events.json').read_text());point=json.loads((run/'point/point_events.json').read_text())
        old_region=json.loads((ROOT/'outputs/event_identification/default/events.json').read_text())
        old_point=json.loads((ROOT/'outputs/point_detection/point_events.json').read_text())
        self.assertEqual(len(region),len(old_region));self.assertEqual(len(point),len(old_point))
        for old,new in zip(old_region,region):
            for k,v in old.items():self.assertEqual(v,new[k],k)
        for old,new in zip(old_point,point):
            for k,v in old.items():
                if k!='source_sha256':self.assertEqual(v,new[k],k)
        features=json.loads((run/'region/objects.geojson').read_text())['features']
        nodes=pd.read_csv(run/'region/nodes.csv')
        self.assertEqual(len(features),len(nodes))
        with xr.open_dataset(run/'region/event_masks.nc',engine='h5netcdf') as ds:
            for f in features:
                geom=shape(f['geometry']);p=f['properties'];node=nodes.set_index('node_id').loc[p['node_id']]
                mask=ds.component_id.isel(valid_time=int(node.t)).values==p['node_id']
                sampled=np.array([[geom.contains(Point(float(x),float(y))) for x in ds.longitude.values] for y in ds.latitude.values])
                np.testing.assert_array_equal(sampled,mask)
                # 直接对GeoJSON环积分球面面积，不调用生产面积函数。
                total=0.
                for poly in ([geom] if geom.geom_type=='Polygon' else geom.geoms):
                    for ring in [poly.exterior,*poly.interiors]:
                        xy=np.deg2rad(np.asarray(ring.coords))
                        total+=np.sum(np.diff(xy[:,0])*np.sin(xy[:-1,1]))
                self.assertAlmostEqual(abs(total)*6371.0088**2,float(node.area_km2),places=5)


if __name__=='__main__':unittest.main(verbosity=2)
