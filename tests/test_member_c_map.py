"""Checks for the second-stage offline event map."""
import unittest

import numpy as np
import pandas as pd

from src.member_c.map_layers import build_event_map, grid_frame
from src.member_c.map_style import PALETTE
from src.member_c.page_reader import event_nodes
from src.member_c.stage2_reader import load_stage2


class MemberCMapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stage2 = load_stage2()
        cls.event = next(event for event in cls.stage2.events if event["canonical_case_id"] == "MUIFA202212")
        _, _, cls.source, cls.source_event = cls.stage2.load_event_source(cls.event["catalog_id"])
        cls.nodes = event_nodes(cls.source, cls.source_event["event_id"])

    def test_exact_grid_values_and_shared_color_limits(self):
        times = self.nodes["time_utc"].drop_duplicates().sort_values().tolist()
        wind_first = grid_frame(self.source, "MUIFA202212", times[0], "风速")
        wind_last = grid_frame(self.source, "MUIFA202212", times[-1], "风速")
        wave = grid_frame(self.source, "MUIFA202212", times[0], "有效波高")
        self.assertEqual(wind_first[2].shape, (29, 29))
        self.assertEqual(wind_first[4], "m/s")
        self.assertEqual(wave[4], "m")
        self.assertEqual((wind_first[3], wind_last[3], wave[3]), (30, 30, 7.5))
        self.assertFalse(np.array_equal(wind_first[2], wind_last[2], equal_nan=True))
        self.assertTrue(np.all(np.diff(wind_first[0]) > 0))
        self.assertTrue(np.all(np.diff(wind_first[1]) > 0))

    def test_map_contains_local_coast_event_outline_and_true_peaks(self):
        time = self.nodes.iloc[0]["time_utc"]
        current = self.nodes.loc[self.nodes["time_utc"].eq(time)]
        fig = build_event_map(self.source, self.event, self.source_event["event_id"],
                              time, "风速", current)
        names = {trace.name for trace in fig.data}
        self.assertEqual(fig.data[0].type, "heatmap")
        self.assertEqual(fig.data[0].zmin, 0)
        self.assertIn("m/s", fig.data[0].colorbar.title.text)
        self.assertIn("Natural Earth 陆地/海岸线", names)
        self.assertIn("当前时次事件轮廓", names)
        self.assertIn("事件风峰", names)
        self.assertIn("事件浪峰", names)
        self.assertIn("UTC", fig.layout.title.text)

    def test_missing_path_fix_has_no_current_position_marker(self):
        event_times = set(self.nodes["time_utc"])
        track_times = set(self.source.track["valid_time_utc"])
        missing = sorted(event_times - track_times)
        self.assertTrue(missing)
        chosen = pd.Timestamp(missing[0])
        current = self.nodes.loc[self.nodes["time_utc"].eq(chosen)]
        fig = build_event_map(self.source, self.event, self.source_event["event_id"],
                              chosen, "有效波高", current)
        names = [trace.name for trace in fig.data]
        self.assertNotIn("当前时次真实定位", names)
        self.assertIn("JMA 路径源定位", names)
        self.assertIn("m", fig.data[0].colorbar.title.text)

    def test_map_colorbar_and_heatmap_use_shared_continuous_scale(self):
        time = self.nodes.iloc[0]["time_utc"]
        current = self.nodes.loc[self.nodes["time_utc"].eq(time)]
        for field in ("风速", "有效波高"):
            with self.subTest(field=field):
                trace = build_event_map(self.source, self.event, self.source_event["event_id"],
                                        time, field, current).data[0]
                scale = PALETTE[field]
                self.assertEqual(trace.colorbar.tickvals, tuple(scale["ticks"]))
                self.assertEqual(trace.zmax, scale["ticks"][-1])
                self.assertEqual(trace.colorscale, tuple(
                    (value / trace.zmax, color) for value, color in scale["stops"]
                ))


if __name__ == "__main__":
    unittest.main()
