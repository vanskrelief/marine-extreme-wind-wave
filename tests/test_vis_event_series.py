"""Regression checks for the three expanded event frame states."""
import unittest
import json

import numpy as np
import xarray as xr

from src.member_b.vis_event_series import event_rows, event_table, regional_rows
from src.member_c.vis_map import point_diagnostic
from src.member_c.vis_reader import ROOT, VisData


class VisEventSeriesTests(unittest.TestCase):
    def setUp(self):
        times = np.arange("2026-10-31T21", "2026-11-01T06", 3, dtype="datetime64[h]")
        dims = ("valid_time", "latitude", "longitude")
        self.frames = xr.Dataset({
            "analysis_valid": (dims, [[[1, 1]], [[1, 1]], [[0, 0]]]),
            "u10_speed": (dims, [[[8., 12.]], [[7., 15.]], [[16., 14.]]]),
            "hs": (dims, [[[4., 2.]], [[3., 2.]], [[3., 2.]]]),
            "cell_area_km2": (("latitude", "longitude"), [[7., 8.]]),
        }, coords={"valid_time": times, "latitude": [1.], "longitude": [100., 100.5]})
        mask = xr.DataArray([[[[1, 1]], [[0, 0]], [[0, 0]]]], dims=("event", *dims),
                            coords={"event": ["test-event"], **self.frames.coords})
        self.membership = xr.Dataset({"member": mask})
        self.source = {"event_version_id": "test-event", "valid_time_utc": "2026-10-31T21:00:00Z",
                       "area_km2": 15., "wind_peak_ms": 12., "wave_peak_m": 4.}

    def test_event_scope_and_gap_states(self):
        rows = event_table(self.frames, self.membership, [self.source])["test-event"]
        self.assertEqual(rows, event_rows(self.frames, self.membership.member.sel(event="test-event")))
        self.assertEqual([r["event_status"] for r in rows], ["active", "no_event", "insufficient_support"])
        self.assertEqual([r["area_km2"] for r in rows], [15., 0., None])
        self.assertEqual([r["wind_peak_ms"] for r in rows], [12., None, None])
        self.assertEqual([r["wave_peak_m"] for r in rows], [4., None, None])
        self.assertEqual([r["member_cells"] for r in rows], [2, 0, None])

    def test_bad_published_samples_rejected(self):
        cases = ([], [self.source, self.source], [{**self.source, "wave_peak_m": 5.}],
                 [self.source, {**self.source, "valid_time_utc": "2026-11-01T00:00:00Z"}])
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                event_table(self.frames, self.membership, rows)

    def test_region_zero_and_insufficient_support(self):
        row = {"n_analysis_valid": 2, "analysis_area_km2": 15., "joint_exceedance_area_km2": 0.,
               "joint_exceedance_fraction": 0., "formal_event_union_area_km2": 0.,
               "active_event_family_count": 0, "wind_peak": {"value": 16.}}
        supported, unknown = regional_rows([row, {**row, "n_analysis_valid": 0, "analysis_area_km2": 0.}])
        self.assertEqual(supported, row)
        self.assertEqual(unknown["analysis_area_km2"], 0.)
        self.assertEqual(unknown["wind_peak"], {"value": 16.})
        self.assertIsNone(unknown["joint_exceedance_area_km2"])
        self.assertIsNone(unknown["joint_exceedance_fraction"])
        self.assertIsNone(unknown["formal_event_union_area_km2"])
        self.assertIsNone(unknown["active_event_family_count"])

    def test_point_state_segment_and_formal_membership_are_independent(self):
        path = ROOT / "outputs/expanded_map_step0/expanded-map-20261112-v1/publication_pointers.json"
        ref = json.loads(path.read_text(encoding="utf-8"))["vis"]
        reader = VisData(ref["manifest_path"], ref["manifest_sha256"])
        cid = "forecast-2026110200"
        point = reader.select_point(cid, 120.5, 27)
        diagnostic = point_diagnostic(reader.manifest_path, reader.manifest_sha256, cid,
                                      point["grid_latitude_index"], point["grid_longitude_index"])
        self.assertEqual(diagnostic["rows"][0]["compound_state"], 4)
        self.assertEqual(diagnostic["rows"][0]["regional_event_ids"], [])
        self.assertEqual(diagnostic["statistics"]["segments"], [])
        point = reader.select_point(cid, 120.5, 33.5)
        diagnostic = point_diagnostic(reader.manifest_path, reader.manifest_sha256, cid,
                                      point["grid_latitude_index"], point["grid_longitude_index"])
        self.assertEqual(diagnostic["rows"][0]["compound_state"], 0)
        self.assertIsNone(diagnostic["rows"][0]["regional_event_ids"])
        self.assertGreater(diagnostic["rows"][0]["hs"], 0)
