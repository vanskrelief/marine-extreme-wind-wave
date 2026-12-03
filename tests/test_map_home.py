"""Official map navigation, frame binding, and cross-grid point selection."""
import json
from datetime import datetime, timezone
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from src.member_c import expanded_forecast_view
from src.member_c.global_event_catalog import load_global_event_catalog
from src.member_c.map_home import STATE
from src.member_c.vis_reader import ROOT


class MapHomeTests(unittest.TestCase):
    def test_catalog_event_report_binds_to_selected_version_and_frame(self):
        cycle_start = datetime(2026, 11, 25, 6, tzinfo=timezone.utc)
        event = next(row for row in load_global_event_catalog().select(cycle_start, cycle_start)
                     if row.cycle_id == "2026112506")
        app = AppTest.from_file(str(ROOT / "src/member_c/app.py"), default_timeout=90)
        app.session_state["_catalog_event_selection"] = (
            event.cycle_id, event.run_id, event.event_id, event.valid_time,
        )
        app.run()
        self.assertFalse(app.exception)
        payload = json.loads(app.get("component_instance")[0].proto.json_args)["payload"]
        self.assertTrue(payload["toolbar"]["event_report"])
        self.assertTrue(payload["toolbar"]["open_event_details"])
        count = len(payload["toolbar"]["events"]) - 1
        self.assertEqual(payload["toolbar"]["status"], f"本轮全过程 {count} 个事件")
        self.assertIn("统计覆盖整个资料窗", payload["toolbar"]["coverage"]["details"])
        self.assertNotIn("分析报告与导出", app.radio(key="analysis_section").options)
        component = app.session_state[STATE]["component_state"].removesuffix("_state")
        request = {**payload["interaction"], "action": "map_control", "control": "event-report",
                   "field": payload["field"], "event": event.event_id}
        with patch("src.member_c.map_home.show_event_report") as report:
            app.session_state[component] = {**request, "sequence": 1, "value": "different-event"}
            app.run()
            report.assert_not_called()
            app.session_state[component] = {**request, "sequence": 2, "value": event.event_id}
            app.run()
            report.assert_called_once()
            window, report_event, valid_time, _, _, label = report.call_args.args
            self.assertEqual(window.reader.run_id, event.run_id)
            self.assertEqual(window.context["cycle_id"], event.cycle_id)
            self.assertEqual(report_event, event.event_id)
            self.assertEqual(valid_time, event.valid_time)
            self.assertEqual(label, f"风浪事件 {event.event_number}")
            app.run()
            report.assert_called_once()
        self.assertFalse(app.exception)

    def test_catalog_opens_exact_new_release_in_a_pinned_map_session(self):
        key = "2026112500@automatic"
        other = "2026112606@automatic"
        original = {key: Mock(run_id="old"), other: Mock(run_id="other-pinned")}
        new = Mock(run_id="global")
        live = {key: new, other: Mock(run_id="other-live")}
        state = {expanded_forecast_view.CATALOG_BINDING: original}
        with (
            patch.object(expanded_forecast_view.st, "session_state", state),
            patch.object(expanded_forecast_view, "entries", return_value=live),
            patch.object(expanded_forecast_view, "catalog_updates"),
            patch.object(expanded_forecast_view, "published_times") as validate,
        ):
            self.assertIs(expanded_forecast_view.session_entries(("2026112500", "missing")), original)
            validate.assert_not_called()
            adopted = expanded_forecast_view.session_entries(("2026112500", "global"))
            validate.assert_called_once_with(new.metadata.return_value)
            self.assertIs(adopted[key], new)
            self.assertIs(adopted[other], original[other])

    def test_map_home_switches_data_without_accepting_old_point_requests(self):
        app = AppTest.from_file(str(ROOT / "src/member_c/app.py"), default_timeout=60).run()

        def payload():
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            return json.loads(app.get("component_instance")[0].proto.json_args)["payload"]

        def request(current, **fields):
            key = app.session_state[STATE]["component_state"].removesuffix("_state")
            app.session_state[key] = {**current["interaction"], "field": current["field"],
                                      "event": current["event"], **fields}
            app.run()
            return payload()

        cold = payload()
        self.assertEqual(app.radio(key="analysis_section").value, "风浪事件地图")
        self.assertTrue(cold["toolbar"]["dataset"].endswith("@automatic"))
        self.assertEqual(cold["interaction"]["frame_index"], 0)
        self.assertEqual(cold["view_bounds"], cold["bounds"])
        self.assertIn("replay", cold)
        self.assertTrue(cold["event_navigation_enabled"])
        for number, row in enumerate(cold["toolbar"]["events"][1:], 1):
            self.assertEqual(row["number"], number)
            self.assertEqual(row["short_label"], f"风浪事件 {number}")
            self.assertEqual(cold["event_catalog"][row["id"]]["number"], number)
        history = request(cold, action="map_control", control="dataset", value="MUIFA202212", sequence=1)
        self.assertEqual(history["context_id"], "history-MUIFA202212")
        self.assertEqual(history["bounds"], [117.75, 19.75, 132.25, 34.25])
        self.assertEqual(history["view_bounds"], history["bounds"])
        y = history["grid"]["latitude"].index(27)
        x = history["grid"]["longitude"].index(125)
        point = {"action": "select_point", "click_longitude": 125.02, "click_latitude": 27.02,
                 "grid_latitude_index": y, "grid_longitude_index": x,
                 "request_id": history["interaction"]["session_id"] + ":1"}
        picked = request(history, **point)
        self.assertEqual(picked["point_diagnostic"]["grid"], [y, x])
        wave = request(picked, action="map_control", control="field", value="有效波高", sequence=2)
        self.assertEqual(wave["field"], "有效波高")
        self.assertEqual(wave["interaction"]["session_id"], picked["interaction"]["session_id"])
        self.assertEqual(wave["point_diagnostic"]["grid"], [y, x])
        selected_event = "WWF-2022-3f5471122408f673"
        event = request(wave, action="map_control", control="event", value=selected_event, sequence=3)
        replay = event["replay"]
        self.assertEqual(event["event"], selected_event)
        selected_frame = event["interaction"]["frame_index"]
        self.assertEqual(replay["process"]["event_series"]["rows"][selected_frame]["event_status"], "active")
        self.assertTrue(event["footprint"]["features"], "selecting an event must open a member frame with its outline")
        selected_label = next(row["label"] for row in event["toolbar"]["events"] if row["id"] == selected_event)
        self.assertIn("09-10 12:00 → 09-13 06:00 UTC · 跨度 66 h", selected_label)
        self.assertIn("全过程", event["toolbar"]["status"])
        self.assertEqual(history["event_catalog"], event["event_catalog"])
        self.assertEqual(replay["process"]["event_series"]["rows"][28]["event_status"], "active")
        self.assertEqual(replay["process"]["event_series"]["rows"][28]["valid_time_utc"], "2022-09-12T12:00:00Z")
        forecast = request(event, action="map_control", control="dataset", value="2026102906", sequence=4)
        self.assertEqual(forecast["context_id"], "expanded-forecast-2026102906")
        self.assertEqual(forecast["view_bounds"], [100, 0, 180, 60])
        self.assertNotEqual(forecast["interaction"]["session_id"], wave["interaction"]["session_id"])
        self.assertEqual(forecast["point_diagnostic"]["grid"], [forecast["grid"]["latitude"].index(27),
                                                               forecast["grid"]["longitude"].index(125)])
        stale = {**history["interaction"], **point, "request_id": history["interaction"]["session_id"] + ":99",
                 "click_longitude": 126.0}
        unchanged = request(forecast, **stale)
        self.assertEqual(unchanged["point_diagnostic"], forecast["point_diagnostic"])
        self.assertEqual(unchanged["event"], None)
        self.assertEqual(unchanged["interaction"]["frame_index"], 0)
