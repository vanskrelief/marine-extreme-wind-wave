import json
import unittest
import numpy as np
from src.member_c.forecast_reader import load_forecast
from src.member_c.forecast_map import build_forecast_payload,event_figure


class ForecastMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.data=load_forecast(legacy=True)

    def test_four_cycles_exact_values_and_identity(self):
        keys=[]
        for cycle in self.data.contract['source']['cycles']:
            e=self.data.events(cycle)[0];t='2026-09-27T00:00:00Z'
            for field,var,valid,count in [('风速','u10_speed','wind_valid',841),('有效波高','hs','wave_valid',694)]:
                p=build_forecast_payload(self.data,cycle,t,e['event_version_id'],field)
                ds=self.data.field_slice(cycle,t,[var,valid])
                self.assertEqual(len(p['cells']['features']),count)
                self.assertEqual(len(p['missing']['features']),841-count)
                for f in p['cells']['features']:
                    props=f['properties']
                    self.assertEqual(props['value'],ds[var].sel(latitude=props['lat'],longitude=props['lon']).item())
                self.assertEqual(p['footprint'],self.data.geometry(cycle,t,e['event_version_id']))
                self.assertEqual(p['cycle_id'],cycle);keys.append(p['payload_identity'])
                json.dumps(p,allow_nan=False)
        self.assertEqual(len(keys),len(set(keys)))

    def test_no_demo_targets_missing_analysis_and_no_invented_track(self):
        c='2026092700';e=self.data.events(c)[0]['event_version_id']
        p=build_forecast_payload(self.data,c,'2026-09-27T00:00:00Z',e,'有效波高')
        self.assertEqual(len(p['unavailable']['features']),3)
        self.assertEqual(p['targets']['features'],[])
        self.assertEqual(p['track']['features'],[])
        self.assertEqual(p['current']['features'],[])
        self.assertIn('ECMWF',p['legend_note'])

    def test_time_update_keeps_scale_and_peak_identity(self):
        c='2026092700';e=self.data.events(c)[0];eid=e['event_version_id']
        a=build_forecast_payload(self.data,c,'2026-09-27T00:00:00Z',eid,'有效波高')
        b=build_forecast_payload(self.data,c,'2026-09-30T00:00:00Z',eid,'有效波高')
        self.assertEqual(a['zmax'],b['zmax']);self.assertEqual(a['peaks'],b['peaks'])
        self.assertNotEqual(a['payload_identity'],b['payload_identity'])
        self.assertEqual(b['footprint']['features'],[])
        self.assertEqual(a['peaks']['features'][0]['geometry']['coordinates'],[e['wind_peak']['longitude'],e['wind_peak']['latitude']])

    def test_curves_use_published_statistics_and_gaps(self):
        c='2026092700';e=self.data.events(c)[0];t='2026-09-27T00:00:00Z'
        fig=event_figure(self.data,c,t,e['event_version_id'])
        rows={r['valid_time_utc']:r for r in self.data.timeseries(c,e['event_version_id'])}
        for time,value in zip(fig.data[0].x,fig.data[0].y):
            self.assertEqual(value,rows[time]['wind_peak_ms'] if time in rows else None)
        self.assertFalse(fig.data[0].connectgaps)
        self.assertTrue(any(v is None for v in fig.data[0].y))
        self.assertEqual(fig.layout.meta['event_version_id'],e['event_version_id'])
        self.assertEqual(fig.layout.shapes[0].x0,t)


if __name__=='__main__':unittest.main()
