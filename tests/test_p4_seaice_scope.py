"""Authorized auxiliary scope, provider identity and isolated download dispatch."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock,patch

import numpy as np
import xarray as xr

from scripts import download_p4_03_reference as base
from scripts import download_p4_03_seaice as ice
from scripts.prepare_p4_03d_seaice import requests_from_plan,SOURCE
from src.member_b.stage3_handoff_reader import read_json,digest


class SeaIceScopeTests(unittest.TestCase):
    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        self.record=ice.authorized_records()[0][0]

    def dataset(self,alias='siconc'):
        stamps=np.array([np.datetime64(t.removesuffix('Z')) for t in self.record['expected_times_utc']])
        values=np.zeros((len(stamps),57,57),dtype='float32')
        values[:,0,0]=np.nan
        ds=xr.Dataset({alias:(('valid_time','latitude','longitude'),values,
            {'GRIB_paramId':31,'GRIB_shortName':'ci','standard_name':'sea_ice_area_fraction','units':'1'}),
            'expver':('valid_time',['0005']*len(stamps))},
            coords={'valid_time':stamps,'latitude':np.arange(34,19.875,-.25),'longitude':np.arange(118,132.125,.25)})
        return ds

    def verify(self,ds):
        path=self.root/'ice.nc'
        ds.to_netcdf(path,engine='h5netcdf')
        return ice.verify_ice(path,self.record)

    def test_scope_is_only_five_ice_requests_with_56_exact_times(self):
        rows=requests_from_plan(read_json(SOURCE))
        self.assertEqual(len(rows),5)
        self.assertEqual(sum(r['expected_frame_count'] for r in rows),56)
        self.assertTrue(all(r['request']['variable']==['sea_ice_cover'] for r in rows))
        self.assertTrue(all(r['request']['area']==[34,118,20,132] for r in rows))
        self.assertTrue(all('grid' not in r['request'] for r in rows))

    def test_alias_normalization_requires_metadata_and_retains_missing_values(self):
        for alias in ('ci','siconc'):
            value=self.verify(self.dataset(alias))
            self.assertEqual(value['source_variable'],alias)
            self.assertEqual(value['normalized_variable'],'ci')
            self.assertEqual(value['missing_target_grid_times'],6)
            self.assertEqual(value['finite_target_grid_times'],6*840)
            self.assertEqual(set(value['reference_versions_by_time'].values()),{'ERA5T'})

    def test_wrong_variable_identity_or_units_rejected(self):
        for attributes in ({'GRIB_paramId':33},{'GRIB_shortName':'siconc'},{'units':'m/s'}):
            ds=self.dataset()
            ds.siconc.attrs.update(attributes)
            with self.assertRaises(ValueError):self.verify(ds)

    def test_missing_version_ambiguous_alias_or_invalid_fraction_rejected(self):
        ds=self.dataset().drop_vars('expver')
        with self.assertRaises(ValueError):self.verify(ds)
        ds=self.dataset()
        ds['ci']=ds.siconc
        with self.assertRaises(ValueError):self.verify(ds)
        for bad in (-.1,1.1,float('inf')):
            ds=self.dataset()
            ds.siconc.values[0,1,1]=bad
            with self.assertRaises(ValueError):self.verify(ds)

    def test_misaligned_times_and_native_grid_are_rejected(self):
        ds=self.dataset()
        ds=ds.assign_coords(valid_time=ds.valid_time.values+np.timedelta64(1,'h'))
        with self.assertRaises(ValueError):self.verify(ds)
        ds=self.dataset().assign_coords(longitude=np.arange(118,132.125,.25)+.01)
        with self.assertRaises(ValueError):self.verify(ds)

    def test_missing_authorization_stops_before_any_network_client(self):
        path=self.root/'authorization.json'
        path.write_text('{"authorized": false}',encoding='utf-8')
        with patch.object(ice,'AUTH',path),patch.object(base,'client_for') as client:
            with self.assertRaises(ValueError):ice.authorized_records()
            client.assert_not_called()

    def test_shared_dispatch_uses_injected_verifier_and_separate_state(self):
        record={**self.record,'target':self.root/'raw/reference.nc'}
        record['target'].parent.mkdir(parents=True)
        record['target'].write_bytes(b'custom verified test payload')
        path,status=base.prepare(record)
        checksum=digest(record['target'])
        base.write(path,{**status,'sha256':checksum,'retrieved_at_utc':'2026-11-08T00:00:00Z'})
        plan=self.root/'scope_plan.json'
        plan.write_text('{}',encoding='utf-8')
        verifier=Mock(return_value={'status':'passed','sha256':checksum})
        state=self.root/'ice-state'
        default_state=self.root/'wind-wave-state'
        default_state.mkdir()
        (default_state/'download_status.json').write_text('{"sentinel":"unchanged"}',encoding='utf-8')
        original=digest(default_state/'download_status.json')
        with (patch.object(base,'STATE',default_state),
              patch.object(base,'verify_reference',side_effect=AssertionError('wind/wave verifier used'))):
            counts=base.step(Mock(),[record],False,state=state,plan=plan,verifier=verifier)
        self.assertEqual(counts,{'verified':1})
        verifier.assert_called_once_with(record['target'],record)
        self.assertTrue((state/'download_status.json').exists())
        self.assertEqual(digest(default_state/'download_status.json'),original)


if __name__=='__main__':unittest.main()
