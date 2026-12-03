"""Map migration checks against verified source arrays and scientific boundaries."""
import json
import unittest
import numpy as np
import pandas as pd
from src.member_c.satellite_map import build_map_payload
from src.member_c.map_layers import grid_frame
from src.member_c.map_style import FIELDS
from src.member_c.page_reader import event_nodes, event_features
from src.member_c.stage2_reader import load_stage2


class SatelliteMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = load_stage2()
        cls.event = next(e for e in data.events if e['canonical_case_id'] == 'MUIFA202212')
        _, _, cls.source, cls.original = data.load_event_source(cls.event['catalog_id'])
        cls.nodes = event_nodes(cls.source, cls.original['event_id'])

    def payload(self, t, field='有效波高'):
        return build_map_payload(self.source, self.event, self.original['event_id'], t, field,
                                 self.nodes.loc[self.nodes.time_utc.eq(t)])

    def test_cells_preserve_exact_values_missingness_coordinates_and_footprint(self):
        t = self.nodes.time_utc.iloc[0]
        for field in ['风速', '有效波高']:
            lat, lon, values, _, unit = grid_frame(self.source, 'MUIFA202212', t, field)
            p = self.payload(t, field)
            self.assertEqual(len(p['cells']['features']), int(np.isfinite(values).sum()))
            for f in p['cells']['features']:
                v = f['properties']
                i, j = list(lat).index(v['lat']), list(lon).index(v['lon'])
                self.assertEqual(v['value'], float(values[i, j]))
                self.assertEqual(f['geometry']['coordinates'][0][0], [v['lon']-.25,v['lat']-.25])
            self.assertEqual(p['footprint'],event_features(self.source,self.original['event_id'],t))
            self.assertEqual((p['zmax'],p['unit']), (FIELDS[field][3],unit))
            json.dumps(p,allow_nan=False)

    def test_time_updates_keep_scale_and_do_not_invent_missing_track_fixes(self):
        times = sorted(set(self.nodes.time_utc))
        first,last=self.payload(times[0]),self.payload(times[-1])
        self.assertEqual(first['zmax'],last['zmax'])
        self.assertNotEqual(first['cells'],last['cells'])
        missing=sorted(set(times)-set(self.source.track.valid_time_utc))
        self.assertTrue(missing)
        self.assertEqual(self.payload(missing[0])['current']['features'],[])
        p=self.payload(times[0])
        expected=[]
        track=self.source.track.sort_values('valid_time_utc')
        for _, segment in track.groupby(track.valid_time_utc.diff().ne(pd.Timedelta(hours=3)).cumsum()):
            if len(segment)>1:expected.append(segment[['longitude','latitude']].values.tolist())
        self.assertEqual([f['geometry']['coordinates'] for f in p['track']['features']
                          if f['geometry']['type']=='LineString'],expected)

    def test_peak_identity_and_serializable_payload(self):
        p=self.payload(self.nodes.time_utc.iloc[0])
        self.assertEqual(p['peaks']['features'][0]['geometry']['coordinates'],
                         [self.event['wind_peak']['longitude'],self.event['wind_peak']['latitude']])
        self.assertEqual(json.loads(json.dumps(p,allow_nan=False)),p)


if __name__=='__main__':unittest.main()
