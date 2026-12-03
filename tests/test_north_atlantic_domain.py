"""Physical coverage and independent event checks at global longitude closure."""
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import numpy as np
import xarray as xr
from scripts import north_atlantic_domain as d
from src.member_b.identify_events import components
from src.member_b.forecast_events import identify
from src.member_b.verify_forecast_events import verify_result
from src.member_b.run_expanded_forecast_pilot import split_east_endpoint
from src.member_b.vis_publish import common_context
from src.member_c.vis_reader import VisData


class NorthAtlanticTests(unittest.TestCase):
    def test_geometry_and_periodic_point_selection(self):
        self.assertEqual(int(d.ADDED.sum()), 24079)
        self.assertEqual(int(d.COVERED.sum()), 149640)
        self.assertEqual(len(np.unique(d.LON % 360)), 720)
        frames = xr.Dataset({'domain_covered': (('latitude','longitude'), d.COVERED)},
                            coords={'latitude':d.LAT,'longitude':d.LON,
                                    'valid_time':np.array(['2026-11-21'],dtype='datetime64[ns]')})
        ctx = common_context('t','forecast',None,'2026112100','t',frames,{},[])
        reader = object.__new__(VisData)
        reader._load = Mock(return_value={'frames':frames,'json':{'context.json':ctx}})
        reader._identity = Mock(return_value={})
        for longitude in (-80,280,20,380,0,360,359.9,-.1,-30,330):
            self.assertEqual(reader.select_point('t',longitude,15)['status'],'selected')
        self.assertEqual(reader.select_point('t',359.9,15)['sample_coordinates']['longitude'],0.)
        self.assertEqual(reader.select_point('t',-30,-.5)['status'],'out_of_domain')
        self.assertEqual(reader.select_point('t',-30,0)['status'],'selected')
        self.assertEqual(reader.select_point('t',-30,65)['status'],'out_of_domain')

    def fixture(self, columns):
        lat = np.array([1.,.5,0.,-.5]);lon=d.LON
        times=np.datetime64('2026-10-31T21','ns')+np.arange(3)*np.timedelta64(3,'h')
        core=np.zeros((3,4,720),bool)
        core[:,1:3,columns]=True
        ds=xr.Dataset(coords={'valid_time':times,'latitude':lat,'longitude':lon,
                             'lead_hours':('valid_time',np.arange(3)*3)})
        dims=('valid_time','latitude','longitude')
        for name,value in [('u10',np.where(core,20.,1.)),('v10',np.zeros(core.shape)),
                           ('u10_speed',np.where(core,20.,1.)),('hs',np.where(core,8.,.1)),
                           ('wind_threshold_ms',np.full(core.shape,10.)),('hs_threshold_m',np.full(core.shape,4.))]:
            ds[name]=(dims,value)
        for name in ('wind_valid','wave_valid','joint_valid','wind_analysis_valid','wave_analysis_valid','analysis_valid'):
            ds[name]=(dims,np.ones(core.shape,'uint8'))
        ds['analysis_status']=('valid_time',['available']*3)
        return ds

    def run_event(self, ds):
        contract=json.loads((d.ROOT/'config/member_b_stage3_contract_v1.json').read_text(encoding='utf-8'))
        record={'cycle_id':'2026103121','source_id':'fixture','cube_sha256':'fixture','cube_path':'fixture.nc'}
        result=identify(ds,contract,record,[],'periodic-test')
        verify_result(ds,result['masks'],result,contract)
        self.assertEqual(len(result['events']),1)
        self.assertEqual(len(result['nodes']),3)
        return result

    def test_greenwich_component_is_one_event_and_has_local_centroid(self):
        result=self.run_event(self.fixture([0,719]))
        self.assertTrue(all(n['cell_count']==4 for n in result['nodes']))
        self.assertTrue(all(abs(n['longitude']-359.75)<1e-8 for n in result['nodes']))
        self.assertTrue(all(not n['spatial_boundary_touched'] for n in result['nodes']))
        self.assertEqual(split_east_endpoint(result['geojson']),3)

    def test_both_old_new_seams_remain_connected(self):
        for seam in (20,280):
            x=int(np.where(d.LON==seam)[0][0])
            self.run_event(self.fixture([x-1,x,x+1]))

    def test_regional_components_do_not_gain_wraparound(self):
        mask=np.zeros((4,8),bool);mask[1:3,[0,7]]=True
        self.assertEqual(len(components(mask)),2)
        self.assertEqual(len(components(mask,periodic_longitude=True)),1)

    def test_lazy_global_membership_matches_eager_diagnostics(self):
        import dask.array as da
        from src.member_b.vis_publish import mask_mapping
        from src.member_b.vis_diagnostics import build_diagnostics
        ds=self.fixture([0,719])
        for name in ('u10','v10','u10_speed','wind_threshold_ms'): ds[name].attrs['units']='m/s'
        for name in ('hs','hs_threshold_m'): ds[name].attrs['units']='m'
        result=self.run_event(ds)
        identity={e['event_version_id']:e['event_version_id'] for e in result['events']}
        masks=mask_mapping(result['masks'],identity)
        self.assertTrue(all(isinstance(mask,da.Array) for mask in masks.values()))
        lazy=build_diagnostics(ds,masks)
        eager=build_diagnostics(ds,{key:np.asarray(mask) for key,mask in masks.items()})
        self.assertIsInstance(lazy['membership'].member.data,da.Array)
        xr.testing.assert_identical(lazy['membership'].compute(),eager['membership'])
        xr.testing.assert_identical(lazy['frames'],eager['frames'])
        self.assertEqual(lazy['summary'],eager['summary'])
        self.assertEqual(lazy['regional_series'],eager['regional_series'])
        from tempfile import TemporaryDirectory
        from src.member_b.vis_publish import netcdf
        with TemporaryDirectory(dir=d.ROOT/'outputs/north_atlantic') as folder:
            path=Path(folder)/'membership.nc'
            netcdf(path,lazy['membership'])
            with xr.open_dataset(path,engine='h5netcdf') as saved:
                xr.testing.assert_identical(saved.load(),eager['membership'])

    def test_global_replay_wire_contains_exact_display_samples(self):
        import base64,gzip
        from src.member_c.vis_map import replay_fields_wire
        fields=self.fixture([0,719])
        fields['wind_to_deg']=(fields.u10_speed.dims,np.full(fields.u10_speed.shape,90.))
        data=Mock()
        data.replay_fields.return_value=fields
        data.context.return_value={'spatial_domain':{'longitude_wrap_center':180.,'periodic_longitude':True}}
        with patch('src.member_c.vis_map._reader',return_value=data):
            packed=replay_fields_wire('global-wire-fixture','global-wire-fixture','t')
        raw=gzip.decompress(base64.b64decode(packed['wire']))
        sampled=fields.isel(latitude=slice(None,None,4),longitude=slice(None,None,4))
        n=sampled.u10_speed.size
        self.assertEqual(len(raw),n*25)
        np.testing.assert_array_equal(np.frombuffer(raw,dtype='<f8',count=n).reshape(sampled.u10_speed.shape),sampled.u10_speed)
        np.testing.assert_array_equal(np.frombuffer(raw,dtype='<f4',count=n,offset=n*16).reshape(sampled.u10_speed.shape),sampled.u10_speed.values.astype('<f4'))
        np.testing.assert_array_equal(np.frombuffer(raw,dtype='u1',offset=n*24).reshape(sampled.u10_speed.shape),sampled.analysis_valid)

if __name__=='__main__': unittest.main()
