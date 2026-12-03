"""Map event navigation synchronizes native forecast selectors on a full rerun."""
import json
import unittest

from streamlit.testing.v1 import AppTest


class MapEventNavigationTests(unittest.TestCase):
    def check_native_selector(self, source, selector_label):
        app = AppTest.from_string(source, default_timeout=60).run()

        def payload():
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            return json.loads(app.get("component_instance")[0].proto.json_args)["payload"]

        cold = payload()
        self.assertTrue(cold["event_navigation_enabled"])
        self.assertIsNone(cold["event"])
        stamp, features = next((stamp, features) for stamp, features in cold["replay"]["objects"].items() if features)
        event_id = features[0]["properties"]["event_id"]
        index = cold["replay"]["times"].index(stamp)
        selector = next(box for box in app.selectbox if box.label == selector_label)
        key = selector.key.removesuffix("_event")
        app.session_state[key] = {
            **cold["interaction"], "frame_index": index, "valid_time": stamp,
            "field": cold["field"], "event": cold["event"], "action": "map_control",
            "control": "event", "value": event_id, "sequence": 1,
        }
        app.run()
        selected = payload()
        self.assertEqual(selected["event"], event_id)
        self.assertEqual(next(box for box in app.selectbox if box.label == selector_label).value, event_id)
        self.assertEqual(selected["interaction"]["frame_index"], index)
        self.assertEqual(selected["time"], stamp)
        self.assertTrue(selected["footprint"]["features"])
        self.assertEqual(cold["event_catalog"], selected["event_catalog"])
        self.assertEqual(selected["replay"]["process"]["event_series"]["rows"][index]["event_status"], "active")

    def test_original_forecast_replay_selector(self):
        self.check_native_selector(
            "from src.member_c.forecast_page import _replay\n_replay()",
            "正式区域事件",
        )

    def test_expanded_forecast_selector(self):
        self.check_native_selector(
            "from unittest.mock import patch\n"
            "from src.member_c.expanded_forecast_view import entries, render_expanded\n"
            "catalog = entries()\n"
            "choice = next(key for key in catalog if not key.endswith('@automatic'))\n"
            "with patch('src.member_c.expanded_forecast_view.session_entries', return_value={choice: catalog[choice]}):\n"
            "    render_expanded('单轮预报回放')\n",
            "区域事件",
        )


if __name__ == "__main__":
    unittest.main()
