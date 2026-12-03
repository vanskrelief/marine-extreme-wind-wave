"""VIS-02 server protocol and real published map-payload checks."""
import copy
import base64
import gzip
import json
from unittest.mock import patch
import unittest
import numpy as np
import xarray as xr
from src.member_c.vis_reader import VisData
from src.member_c.vis_map import (
    build_payload, component_key, handle_selection, interaction,
    native_color_samples, replay_fields_wire, wind_vectors,
)
from src.member_c.forecast_map import render_forecast_map

class VisMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.data=VisData()
    def setUp(self):
        self.cid="history-MUIFA202212";self.state={};self.current=interaction(self.data,self.cid,0,self.state)
    def request(self,sequence=1,lon=125.,lat=27.):
        selected=self.data.select_point(self.cid,lon,lat)
        return {**self.current,"action":"select_point","request_id":self.current["session_id"]+":"+str(sequence),
                "click_longitude":lon,"click_latitude":lat,
                **{k:selected[k] for k in ("grid_latitude_index","grid_longitude_index")}}
    def test_wind_display_filters_calm_and_missing_independently_of_waves(self):
        frame = self.data.frame(self.cid, 0)["fields"].copy(deep=True)
        axes = self.data.map_axes(self.cid)
        frame["u10"].values[0, 0] = float("nan")
        for name in ("u10", "v10", "u10_speed"):
            frame[name].values[0, 1] = 0
        frame["wave_valid"].values[0, 2] = 0
        vectors = {tuple(f["geometry"]["coordinates"]): f["properties"]
                   for f in wind_vectors(frame, axes)["features"]}
        for x in (0, 1):
            self.assertNotIn((axes["longitude"][x], axes["latitude"][0]), vectors)
        vector = vectors[(axes["longitude"][2], axes["latitude"][0])]
        self.assertEqual(vector["spacing"], 2)
        self.assertEqual(vector["to_deg"], frame.wind_to_deg.values[0, 2])
        self.assertEqual(vector["from_deg"], frame.wind_from_deg.values[0, 2])

    def test_archived_forecast_arrows_on_wave_base(self):
        payload = build_payload(self.data, "forecast-2026110200", 0, "有效波高")
        self.assertGreater(len(payload["wind_vectors"]["features"]), len(payload["cells"]["features"]))
        json.dumps(payload, allow_nan=False)

    def test_replay_wire_preserves_display_samples_and_analysis_flags(self):
        payload = replay_fields_wire(self.data.manifest_path, self.data.manifest_sha256, self.cid)
        raw = gzip.decompress(base64.b64decode(payload['wire']))
        fields = self.data.replay_fields(self.cid)
        shape = fields.u10_speed.shape
        count = fields.u10_speed.size
        for i, (field, valid) in enumerate((('u10_speed', 'wind_valid'), ('hs', 'wave_valid'))):
            values = np.frombuffer(raw, dtype='<f8', count=count, offset=i*count*8).reshape(shape)
            np.testing.assert_array_equal(values, fields[field].where(fields[valid] == 1).values)
        direction = np.frombuffer(raw, dtype='<f4', count=count, offset=count*20).reshape(shape)
        expected = fields.wind_to_deg.where((fields.wind_valid == 1) & (fields.u10_speed > 0))
        np.testing.assert_array_equal(direction, expected.values.astype('<f4'))
        np.testing.assert_array_equal(np.frombuffer(raw, dtype='u1', offset=count*24).reshape(shape),
                                      fields.analysis_valid.values)

    def test_native_colors_preserve_coverage_missing_and_overflow(self):
        dims = ("latitude", "longitude")
        frame = xr.Dataset({
            "u10_speed": (dims, [[15., 42., 20.], [np.nan, 0., 30.]]),
            "wind_valid": (dims, [[1, 1, 1], [0, 1, 1]]),
            "analysis_valid": (dims, [[1, 0, 0], [0, 1, 1]]),
            "domain_covered": (dims, [[1, 1, 0], [1, 1, 1]]),
        })
        np.testing.assert_array_equal(native_color_samples(frame, "风速"),
                                      [[2047, 0x8000 | 4094, 65534], [65535, 0, 4094]])

    def test_complete_window_and_stable_component_key(self):
        axes=self.data.map_axes(self.cid);self.assertEqual(len(axes["valid_time"]),64)
        self.assertEqual(component_key(self.data,self.cid),component_key(self.data,self.cid))
        self.assertNotEqual(component_key(self.data,self.cid),component_key(self.data,"history-HINNAMNOR202211"))
        a=build_payload(self.data,self.cid,0,"风速",state=self.state)
        b=build_payload(self.data,self.cid,1,"有效波高",state=self.state)
        self.assertEqual(a["interaction"]["session_id"],b["interaction"]["session_id"])
        self.assertNotEqual(a["payload_identity"],b["payload_identity"])
        self.assertEqual(a["targets"]["features"],[])
        self.assertFalse(a["event_navigation_enabled"])
        self.assertEqual(a["event_catalog"], b["event_catalog"])
        events = self.data.summary(self.cid)["events"]
        self.assertEqual(list(a["event_catalog"]), list(events))
        for number, (eid, summary) in enumerate(events.items(), 1):
            meta = a["event_catalog"][eid]
            self.assertEqual(meta["number"], number)
            self.assertEqual(meta["short_label"], f"风浪事件 {number}")
            self.assertEqual(meta["wind_peak_ms"], summary["wind_peak"]["value"])
            self.assertEqual(meta["wave_peak_m"], summary["wave_peak"]["value"])
        json.dumps(a,allow_nan=False)
    def test_server_reselects_original_grid_and_keeps_selection_across_frames(self):
        r=handle_selection(self.data,self.cid,self.current,self.request(lon=125.1,lat=27.1),self.state)
        self.assertEqual(r["sample_coordinates"],{"longitude":125.,"latitude":27.})
        payload=build_payload(self.data,self.cid,2,"风速",state=self.state)
        self.assertIsNone(payload["selection_response"]);self.assertEqual(len(payload["selected_grid"]["features"]),1)
    def test_wrong_context_and_frame_rejected(self):
        for key,value in (("session_id","wrong"),("dataset_version","wrong"),("manifest_sha256","wrong"),("case_id","wrong"),("cycle_id","wrong"),("frame_index",1),("valid_time","wrong")):
            request=self.request();request[key]=value
            self.assertIsNone(handle_selection(self.data,self.cid,self.current,request,self.state),key)
    def test_latest_sequence_replay_and_grid_forgery(self):
        handle_selection(self.data,self.cid,self.current,self.request(2),self.state)
        self.assertIsNone(handle_selection(self.data,self.cid,self.current,self.request(1),self.state))
        self.assertIsNone(handle_selection(self.data,self.cid,self.current,self.request(2),self.state))
        r=self.request(3);r["grid_latitude_index"]=0
        self.assertIsNone(handle_selection(self.data,self.cid,self.current,r,self.state))
        self.assertEqual(self.state["sequence"],2)
    def test_domain_keeps_previous_point_and_no_wave_no_snap(self):
        handle_selection(self.data,self.cid,self.current,self.request(),self.state)
        selected=copy.deepcopy(self.state["selection"])
        r=handle_selection(self.data,self.cid,self.current,self.request(2,0.,0.),self.state)
        self.assertEqual(r["status"],"out_of_domain");self.assertEqual(self.state["selection"],selected)
        r=handle_selection(self.data,self.cid,self.current,self.request(3,118.,34.),self.state)
        self.assertEqual(r["sample_coordinates"],{"longitude":118.,"latitude":34.})
    def test_malformed_coordinates_and_indices(self):
        for key,value in (("click_longitude",float("nan")),("click_latitude",True),("grid_latitude_index",True),("request_id","bad"),("frame_index",False)):
            r=self.request();r[key]=value
            self.assertIsNone(handle_selection(self.data,self.cid,self.current,r,self.state),key)
    def test_precomputed_event_peaks_and_current_geometry(self):
        event=self.data.map_evidence(self.cid)["objects"]["features"][0]["properties"]["event_id"]
        a=build_payload(self.data,self.cid,12,"风速",event_id=event,source_event_id="MUIFA202212-C001",state=self.state)
        self.assertTrue(a["peaks"]["features"])
        self.assertTrue(all(f["properties"]["event_id"]==event for f in a["footprint"]["features"]))
        self.assertEqual(a["event_catalog"], build_payload(self.data,self.cid,12,"风速")["event_catalog"])
    def test_forecast_legacy_keys_stable_and_comparison_preserved(self):
        base={"handoff_run_id":"r","cycle_id":"c","payload_identity":"time0"}
        with patch("src.member_c.forecast_map._component") as component:
            render_forecast_map(base);a=component.call_args.kwargs["key"]
            render_forecast_map({**base,"payload_identity":"time1wave"});self.assertEqual(a,component.call_args.kwargs["key"])
            render_forecast_map({**base,"comparison_mode":True,"old_cycle_id":"old","new_cycle_id":"new"});a=component.call_args.kwargs["key"]
            render_forecast_map({**base,"cycle_id":"old","comparison_mode":True,"old_cycle_id":"old","new_cycle_id":"new"})
            self.assertEqual(a,component.call_args.kwargs["key"])
if __name__=="__main__": unittest.main()
