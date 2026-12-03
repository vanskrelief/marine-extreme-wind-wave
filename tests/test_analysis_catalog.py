"""Step 1 regression against the pinned samples and an isolated index update."""
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

import numpy as np
from streamlit.testing.v1 import AppTest
import xarray as xr

from src.member_c.analysis_catalog import (
    AVAILABLE, PARTIAL, PHYSICAL_ONLY, NO_SUPPORT, coverage_status, history_event, history_window, published_times,
    resolve_window,
)
from src.member_c.expanded_forecast_view import (
    _clicked_comparison_point, _default_comparison_point, cycle_entry, entries,
)
from src.member_c.forecast_map import forecast_map_key
from src.member_c.forecast_time_comparison import format_value, physical_value
from src.member_c.stage2_v2_reader import load_stage2_v2
from src.member_c.vis_map import component_key
from src.member_c.vis_reader import ROOT, VisData

BASELINE = ROOT / "outputs/expanded_map_step0/expanded-map-20261112-v1"
SHARED = "WWF-2024-b9cb510de45ae0ca"
MUIFA = "WWF-2022-3f5471122408f673"


class AnalysisCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pointers = json.loads((BASELINE / "publication_pointers.json").read_text(encoding="utf-8"))
        ref = pointers["vis"]
        cls.vis = VisData(ref["manifest_path"], ref["manifest_sha256"])
        cls.fixed = cycle_entry("2026102906", "固定演示归档", pointers["expanded"])
        cls.automatic = entries()["2026111200@automatic"]
        cls.previous = cycle_entry("2026102818", "固定演示归档", pointers["expanded"])

    def test_all_case_windows_resolve_every_case_local_event(self):
        data = load_stage2_v2()
        for case in data.cases:
            with self.subTest(case=case["case_id"]):
                window = history_window(self.vis, case)
                members = {event["catalog_id"]: member["source_event_id"]
                           for event in data.events for member in event["source_members"]
                           if member["case_id"] == case["case_id"]}
                self.assertEqual(set(window.events), set(members))
                for catalog_id, source_id in members.items():
                    self.assertEqual(history_event(window, catalog_id, source_id)["event_id"], catalog_id)
        with self.assertRaises(ValueError):
            data.load_event_source(MUIFA, "PULASAN202414")
        event, source, original = data.load_event_source(SHARED, "PULASAN202414")
        self.assertEqual(event["canonical_case_id"], "BEBINCA202413")
        self.assertEqual(original["event_id"], "PULASAN202414-C001")
        self.assertTrue(source.event_timeseries.event_id.eq(original["event_id"]).any())

    def test_pilot_axis_and_event_match_step_zero(self):
        entry = self.fixed
        window = resolve_window(entry.reader(), entry.context_id)
        sample = json.loads((BASELINE / "acceptance_cases.json").read_text(encoding="utf-8"))["expanded"]
        self.assertEqual(list(window.events), sample["event_ids"])
        self.assertEqual(window.times[21:23], ("2026-10-31T21:00:00Z", "2026-11-01T00:00:00Z"))
        self.assertEqual(window.status, AVAILABLE)
        self.assertIn("固定演示归档", entries()[entry.cycle_id].label)
        self.assertIn("发布", self.automatic.label)

    def test_window_status_does_not_treat_missing_support_as_zero_events(self):
        complete = {"analysis_valid_cells": 5, "joint_valid_cells": 6}
        missing = {"analysis_valid_cells": 0, "joint_valid_cells": 6}
        no_physics = {"analysis_valid_cells": 0, "joint_valid_cells": 0}
        self.assertEqual(coverage_status([complete]), AVAILABLE)
        self.assertEqual(coverage_status([complete, missing]), PARTIAL)
        self.assertEqual(coverage_status([missing]), PHYSICAL_ONLY)
        self.assertEqual(coverage_status([no_physics]), NO_SUPPORT)
        zero = resolve_window(self.vis, "forecast-2026110200")
        self.assertEqual(zero.status, AVAILABLE)
        self.assertEqual(len(zero.events), 0)

    def test_new_index_keeps_existing_replay_event_and_frame_until_explicit_adoption(self):
        entry = self.fixed
        pinned = {entry.cycle_id: entry}
        candidate = dict(pinned)
        app = AppTest.from_function(render_test_replay, default_timeout=50)
        with patch("src.member_c.expanded_forecast_view.entries", side_effect=lambda: dict(candidate)):
            app.run()
            self.assertFalse(app.exception)
            key = component_key(entry.reader(), entry.context_id)
            event_id = next(iter(entry.reader().summary(entry.context_id)["events"]))
            app.selectbox(key=key + "_event").set_value(event_id).run()
            app.session_state[key + "_frame"] = 22
            selection = entry.reader().select_point(entry.context_id, 179.94, 30)
            app.session_state[key + "_state"]["selection"] = selection
            automatic_key = self.automatic.cycle_id + "@automatic"
            candidate[automatic_key] = replace(self.automatic, manifest_sha256="0" * 64)
            app.run()
            self.assertTrue(any("发现新的扩域发布" in row.value for row in app.info))
            app.button(key="adopt_expanded_catalog").click().run()
            self.assertTrue(any("校验失败" in row.value for row in app.warning))
            self.assertEqual(app.session_state["_expanded_catalog_binding"], pinned)
            self.assertEqual(app.selectbox(key=key + "_event").value, event_id)
            self.assertEqual(app.session_state[key + "_frame"], 22)
            self.assertEqual(app.session_state[key + "_state"]["selection"], selection)
            payload = json.loads(app.get("component_instance")[0].proto.json_args)["payload"]
            self.assertEqual(payload["point_download"]["label"], "下载所选点资料包")
            self.assertTrue(payload["point_download"]["url"].startswith("data:application/zip;base64,"))
            candidate[automatic_key] = self.automatic
            app.button(key="adopt_expanded_catalog").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state["_expanded_catalog_binding"], candidate)
            self.assertEqual(app.selectbox(key="expanded_cycle").value, entry.cycle_id)
            self.assertEqual(app.selectbox(key=key + "_event").value, event_id)
            self.assertEqual(app.session_state[key + "_frame"], 22)
            self.assertEqual(app.session_state[key + "_state"]["selection"], selection)

    def test_comparison_uses_shared_published_times(self):
        pinned = {entry.cycle_id: entry for entry in (self.previous, self.fixed)}
        app = AppTest.from_function(render_test_comparison, default_timeout=50)
        with patch("src.member_c.expanded_forecast_view.entries", return_value=pinned):
            app.run()
        self.assertFalse(app.exception)
        shared = set(self.previous.reader().map_axes(self.previous.context_id)["valid_time"])
        shared &= set(self.fixed.reader().map_axes(self.fixed.context_id)["valid_time"])
        self.assertIn(app.selectbox(key="expanded_comparison_time").value, shared)
        self.assertEqual(len(app.selectbox(key="expanded_comparison_time").options), len(shared))
        values = app.dataframe[0].value.iloc[1]
        self.assertEqual(values["上版预报"], values["新版预报"])

    def test_comparison_selects_same_raw_grid_and_keeps_point_when_time_changes(self):
        pinned = {entry.cycle_id: entry for entry in (self.previous, self.fixed)}
        app = AppTest.from_function(render_test_comparison, default_timeout=50)

        def payload():
            self.assertFalse(app.exception)
            return json.loads(app.get("component_instance")[0].proto.json_args)["payload"]

        def click(current, request_id, latitude, longitude):
            app.session_state[forecast_map_key(current)] = {
                "action": "select_comparison_point", "view_id": current["comparison_selection"]["view_id"],
                "request_id": request_id, "latitude": latitude, "longitude": longitude,
            }
            app.run()
            return payload()

        with patch("src.member_c.expanded_forecast_view.entries", return_value=pinned):
            app.run()
            opened = payload()
            self.assertEqual(opened["targets"]["features"][0]["geometry"]["coordinates"], [125, 27])
            self.assertFalse(any(box.label in ("对比位置纬度", "对比位置经度") for box in app.selectbox))

            picked = click(opened, "pick-1", 26.12, 128.12)
            self.assertEqual(picked["comparison_selection"]["request_id"], "pick-1")
            self.assertEqual(picked["targets"]["features"][0]["geometry"]["coordinates"], [128, 26])
            rejected = click(picked, "outside", -75, 0)
            self.assertEqual(rejected["targets"], picked["targets"])
            self.assertIn("共同格点覆盖", rejected["comparison_selection"]["message"])

            shared = set(published_times(self.previous.metadata())) & set(published_times(self.fixed.metadata()))
            earlier_time = sorted(shared)[-2]
            app.selectbox(key="expanded_comparison_time").set_value(earlier_time).run()
            earlier = payload()
            self.assertNotEqual(earlier["comparison_selection"]["view_id"],
                                picked["comparison_selection"]["view_id"])
            self.assertEqual(earlier["targets"], picked["targets"])
            stale = click(picked, "stale", 27.0, 125.0)
            self.assertEqual(stale["targets"], picked["targets"])
            self.assertIsNone(stale["comparison_selection"]["request_id"])

        table = app.dataframe[0].value.set_index("指标")
        for entry, column in ((self.previous, "上版预报"), (self.fixed, "新版预报")):
            data = entry.reader()
            index = data.map_axes(entry.context_id)["valid_time"].index(earlier_time)
            fields = data.frame(entry.context_id, index)["fields"]
            self.assertEqual(table.loc["所选位置风速", column],
                             format_value(physical_value(fields, "u10_speed", 26, 128), "m/s"))
            self.assertEqual(table.loc["所选位置有效波高", column],
                             format_value(physical_value(fields, "hs", 26, 128), "m"))

    def test_default_and_click_respect_joint_coverage_and_wrapped_longitudes(self):
        fields = xr.Dataset(
            {
                name: (("latitude", "longitude"), data)
                for name, data in {
                    "wind_valid": [[1, 1, 1]],
                    "wave_valid": [[1, 1, 1]],
                    "u10_speed": [[10, 12, 13]],
                    "hs": [[2, 3, 4]],
                }.items()
            },
            coords={"latitude": [27.0], "longitude": [125.0, 125.5, 359.5]},
        )
        covered = np.array([[False, True, True]])
        self.assertEqual(_default_comparison_point(fields, fields, covered), (27, 125.5))
        self.assertIsNone(_default_comparison_point(fields, fields, np.zeros_like(covered)))
        self.assertEqual(_clicked_comparison_point(fields, covered, 27.1, -.55), (27, 359.5))
        self.assertIsNone(_clicked_comparison_point(fields, covered, 27.1, 125.0))
        self.assertIsNone(_clicked_comparison_point(fields, covered, float("nan"), 125.5))


def render_test_replay():
    from src.member_c.expanded_forecast_view import render_expanded
    render_expanded("单轮预报回放")


def render_test_comparison():
    from src.member_c.expanded_forecast_view import render_expanded
    render_expanded("预报更新对比")
