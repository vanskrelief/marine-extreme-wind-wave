"""Expanded catalog, source mapping and same-target comparison checks."""

from pathlib import Path
import json
import tempfile
import unittest

import numpy as np
from streamlit.testing.v1 import AppTest

from src.member_c.process_compare_v2 import aligned_point_series, comparison_figure, same_target_window_metrics
from src.member_c.stage2_v2_reader import load_stage2_v2
from src.member_c.v2_view import event_flags, filtered


ROOT = Path(__file__).resolve().parents[1]


class Stage2V2ReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = load_stage2_v2()

    def test_every_catalog_id_maps_to_one_verified_regional_source(self):
        data = self.data
        self.assertEqual(len(data.cases), 10)
        self.assertEqual(len(data.events), 36)
        self.assertEqual(len(data.rankings["results"]), 16)
        self.assertEqual(len(data.peak_percentiles["events"]), 36)
        self.assertEqual(len({e["catalog_id"] for e in data.events}), 36)
        for event in data.events:
            with self.subTest(event=event["catalog_id"]):
                catalog, source, original = data.load_event_source(event["catalog_id"])
                self.assertEqual(catalog["catalog_id"], event["catalog_id"])
                self.assertEqual(source.run_id, event["canonical_source_run_id"])
                self.assertEqual(original["event_id"], event["canonical_source_event_id"])
                self.assertTrue(source.event_timeseries.event_id.eq(original["event_id"]).any())
                self.assertEqual((data.ranking_for(event["catalog_id"]) is not None), event["role"] == "holdout")
                for kind, key in (("wind", "wind_peak"), ("wave", "wave_peak")):
                    peak = data.peak_percentiles["events"][event["catalog_id"]][kind]
                    self.assertEqual(peak["value"], event[key])
                    self.assertEqual(peak["query_status"], "ok")

    def test_quality_filters_and_cross_role_overlap(self):
        data = self.data
        cases = {c["case_id"]: c for c in data.cases}
        overlap = {r["query_catalog_id"] for r in data.rankings["results"] if not r["independent_holdout_evidence"]}
        self.assertEqual(len(overlap), 3)
        self.assertEqual(len(filtered(data.events, cases, overlap, role="holdout")), 16)
        self.assertEqual(len(filtered(data.events, cases, overlap, quality="holdout_development_overlap")), 3)
        for event in data.events:
            flags = event_flags(event, cases, overlap)
            self.assertEqual("holdout_development_overlap" in flags, event["catalog_id"] in overlap)

    def test_handoff_rejects_changed_hash(self):
        index = json.loads((ROOT / "outputs/member_C_stage2_v2/handoff_v2_r02/index.json").read_text(encoding="utf-8"))
        index["references"]["catalog"]["sha256"] = "0"*64
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "index.json"
            path.write_text(json.dumps(index), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "changed"):
                load_stage2_v2(path)

    def test_same_target_relative_time_uses_explicit_wave_peak_anchor(self):
        data = self.data
        first = data.events[0]
        second = next(e for e in data.events if e["canonical_case_id"] != first["canonical_case_id"])
        _, run1, event1 = data.load_event_source(first["catalog_id"])
        _, run2, event2 = data.load_event_source(second["catalog_id"])
        q = aligned_point_series(run1.point_series, event1["wave_peak_time_utc"])
        c = aligned_point_series(run2.point_series, event2["wave_peak_time_utc"])
        self.assertTrue(np.isclose(q.loc[q.time_utc.eq(event1["wave_peak_time_utc"]), "relative_hours"].iloc[0], 0))
        self.assertTrue(np.isclose(c.loc[c.time_utc.eq(event2["wave_peak_time_utc"]), "relative_hours"].iloc[0], 0))
        fig = comparison_figure(run1.point_series, run2.point_series,
                                event1["wave_peak_time_utc"], event2["wave_peak_time_utc"],
                                "当前", "候选", "区域事件浪峰时刻")
        self.assertEqual(len(fig.data), 8)
        self.assertIn("相对", fig.layout.xaxis2.title.text)
        metrics = same_target_window_metrics(run1.point_series, event1["wave_peak_time_utc"])
        self.assertEqual((metrics["target_latitude"], metrics["target_longitude"]), (27.0, 125.0))
        self.assertAlmostEqual(metrics["wave_minus_wind_peak_hours"],
                               (np.datetime64(metrics["wave_peak"]["time_utc"].replace("+00:00", ""))-
                                np.datetime64(metrics["wind_peak"]["time_utc"].replace("+00:00", "")))/np.timedelta64(1,"h"))


class Stage2V2PageTests(unittest.TestCase):
    def test_default_page_shows_v2_catalog_and_each_case(self):
        data = load_stage2_v2()
        app = AppTest.from_file(str(ROOT / "src/member_c/app.py"), default_timeout=60)
        app.session_state["analysis_section"] = "历史分析"
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe[0].value), 36)
        self.assertTrue(any("10 个选定案例窗口" in item.value for item in app.caption))
        by_case = {}
        for event in data.events:
            by_case.setdefault(event["canonical_case_id"], event["catalog_id"])
        self.assertEqual(len(by_case), 10)
        for case_id, catalog_id in by_case.items():
            with self.subTest(case_id=case_id):
                app.selectbox(key="v2_catalog_id").set_value(catalog_id).run()
                self.assertFalse(app.exception)
                self.assertTrue(any(f"目录事件 {catalog_id}" in item.value for item in app.caption))


if __name__ == "__main__":
    unittest.main()
