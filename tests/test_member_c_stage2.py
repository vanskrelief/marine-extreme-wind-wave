"""Read-only handoff contract and integrity checks for C."""
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from src.member_c.catalog_view import catalog_row, filter_events
from src.member_c.stage2_reader import Stage2Data, load_stage2
from src.member_c.similarity_view import excluded_rows, feature_rows, rank_rows
from src.member_c.evidence_view import case_rows, handoff_file_rows, quality_rows, source_file_rows
from src.member_c.stage2_reader import source_file_check
from src.member_b.publish_stage2_handoff import digest


class Stage2ReaderTests(unittest.TestCase):
    def test_three_cases_and_every_catalog_event_have_read_only_entries(self):
        data = load_stage2()
        self.assertEqual(set(data.cases_by_id), {"BAVI202609", "MUIFA202212", "BEBINCA202413"})
        self.assertEqual(len(data.events), 8)
        self.assertEqual({e["catalog_id"] for e in data.events}, set(data.rankings_by_catalog_id))
        self.assertEqual(len(data.coverage), 3)

    def test_every_catalog_id_resolves_to_its_verified_source_event(self):
        data = load_stage2()
        for catalog_event in data.events:
            catalog_id = catalog_event["catalog_id"]
            with self.subTest(catalog_id=catalog_id):
                event, ranking, source, source_event = data.load_event_source(catalog_id)
                self.assertEqual(event["canonical_case_id"] in data.cases_by_id, True)
                self.assertEqual(source.run_id, event["canonical_source_run_id"])
                self.assertEqual(source_event["event_id"], event["canonical_source_event_id"])
                self.assertEqual(ranking["query_catalog_id"], catalog_id)
                self.assertFalse(source.event_timeseries.loc[
                    source.event_timeseries["event_id"].eq(source_event["event_id"])
                ].empty)

    def test_index_rejects_wrong_version_and_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "index.json"
            path.write_text(json.dumps({"status": "complete", "handoff_schema_version": "2.0",
                                        "manifest": {"path": "bad", "sha256": "bad"}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "版本"):
                load_stage2(path)
            path.write_text(json.dumps({"status": "complete", "handoff_schema_version": "1.0",
                                        "manifest": {"path": "outputs/member_B_stage2/handoff_v1/manifest.json",
                                                     "sha256": "0" * 64}}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "哈希"):
                load_stage2(path)

    def test_catalog_filters_and_display_fields(self):
        events = load_stage2().events
        self.assertEqual(len(filter_events(events, case_id="MUIFA202212")), 5)
        self.assertEqual(len(filter_events(events, year=2024, storm_id="202413")), 2)
        self.assertEqual(len(filter_events(events, quality_flag="left_time_censored")), 1)
        self.assertEqual(filter_events(events, quality_flag="__none__"), [])
        row = catalog_row(filter_events(events, quality_flag="left_time_censored")[0])
        for field in ("案例", "开始 UTC", "结束 UTC", "风峰 m/s", "风峰当地同月分位 %",
                      "浪峰 m", "浪峰当地同月分位 %", "最大瞬时面积 万km²", "质量状态", "质量标记"):
            self.assertIn(field, row)
        self.assertIn("左侧时间截断", row["质量标记"])

    def test_evidence_covers_three_baselines_paths_versions_and_file_hashes(self):
        data = load_stage2()
        evidence = {case_id: data.inspect_case(case_id) for case_id in data.cases_by_id}
        cases = case_rows(data, evidence)
        self.assertEqual({row["基准月份"] for row in cases}, {"7 月", "9 月"})
        self.assertTrue(all(row["基准期"] == "2001-01-01—2020-12-31" for row in cases))
        self.assertEqual({row["路径状态"] for row in cases}, {"暂定", "最终版"})
        self.assertEqual([row["固定点事件"] for row in cases], [1, 1, 0])
        self.assertEqual(len(quality_rows(data.events)), 8)
        self.assertEqual(len(source_file_rows(evidence)), 9)
        self.assertTrue(all(row["校验"] == "通过" for row in source_file_rows(evidence)))
        self.assertTrue(all(row["校验"] == "通过" for row in handoff_file_rows(data.manifest)))

    def test_source_file_hash_mismatch_is_reported(self):
        index = Path(__file__).resolve().parents[1] / "outputs/member_B_stage2/handoff_v1/index.json"
        good = source_file_check("交付入口", {"path": str(index), "sha256": digest(index)})
        bad = source_file_check("交付入口", {"path": str(index), "sha256": "0" * 64})
        self.assertEqual(good["status"], "通过")
        self.assertEqual(bad["status"], "哈希不一致")
        data = load_stage2()
        with patch.object(Stage2Data, "inspect_case", return_value={
            "source_file_checks": [{"file": "案例格点输入", "status": "哈希不一致"}],
        }):
            with self.assertRaisesRegex(ValueError, "来源输入文件校验失败"):
                data.load_source_run("BAVI202609")


class Stage2PageTests(unittest.TestCase):
    @staticmethod
    def _page():
        root = Path(__file__).resolve().parents[1]
        return AppTest.from_file(str(root / "src" / "member_c" / "app_v1.py"), default_timeout=30).run()

    def test_page_switches_source_cases_by_catalog_id(self):
        app = self._page()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.selectbox), 5)
        catalog_ids = [event["catalog_id"] for event in load_stage2().events]
        self.assertEqual(len(app.selectbox[4].options), len(catalog_ids))
        self.assertTrue(all(any(label.endswith(catalog_id) for label in app.selectbox[4].options)
                            for catalog_id in catalog_ids))
        self.assertEqual(len(app.dataframe[0].value), 8)
        cases = {}
        data = load_stage2()
        for event in data.events:
            cases.setdefault(event["canonical_case_id"], event["catalog_id"])
        for case_id, catalog_id in cases.items():
            with self.subTest(case_id=case_id):
                app.selectbox[4].set_value(catalog_id).run()
                self.assertFalse(app.exception)
                self.assertTrue(any(catalog_id in item.value for item in app.code))

    def test_page_filters_directory_and_handles_empty_result(self):
        app = self._page()
        app.selectbox[0].set_value("MUIFA202212").run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe[0].value), 5)
        self.assertEqual(len(app.selectbox[4].options), 5)
        app.selectbox[1].set_value(2024).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe), 0)
        self.assertTrue(any("当前筛选没有区域事件" in item.value for item in app.info))
        app.selectbox[0].set_value("全部").run()
        app.selectbox[1].set_value("全部").run()
        app.selectbox[2].set_value("202413").run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe[0].value), 2)
        app.selectbox[2].set_value("全部").run()
        app.selectbox[3].set_value("left_time_censored").run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe[0].value), 1)
        self.assertEqual(len(app.selectbox[4].options), 1)

    def test_detail_uses_each_peaks_own_location_time_and_sample(self):
        event = next(item for item in load_stage2().events if item["canonical_case_id"] == "BAVI202609")
        app = self._page()
        app.selectbox[4].set_value(event["catalog_id"]).run()
        self.assertFalse(app.exception)
        captions = "\n".join(item.value for item in app.caption)
        for peak in (event["wind_peak"], event["wave_peak"]):
            self.assertIn(f"{peak['latitude']:g}°N，{peak['longitude']:g}°E", captions)
            self.assertIn(f"历史有效样本 {peak['sample_count']:,} 个", captions)
            self.assertIn(peak["time_utc"].replace("T", " ").replace(":00Z", " UTC"), captions)
            self.assertIn(f"{peak['empirical_percentile']:.2f}%", {item.value for item in app.metric})
        self.assertIn("2001-01-01—2020-12-31", captions)
        self.assertIn("ERA5", captions)
        warnings = "\n".join(item.value for item in app.warning)
        self.assertIn("左侧时间截断", warnings)
        self.assertIn("触及空间边界", warnings)
        self.assertIn("暂定资料", warnings)

    def test_unknown_association_and_missing_track_are_not_hidden(self):
        event = next(item for item in load_stage2().events if item["association_status"] == "unknown")
        app = self._page()
        app.selectbox[4].set_value(event["catalog_id"]).run()
        self.assertFalse(app.exception)
        self.assertIn("关联未知", {item.value for item in app.metric})
        warnings = "\n".join(item.value for item in app.warning)
        self.assertIn("缺路径源定位", warnings)
        self.assertIn("未知不等于无关联", warnings)

    def test_similarity_values_and_exclusions_preserve_b_result(self):
        data = load_stage2()
        ranking = next(result for result in data.rankings_by_catalog_id.values()
                       if result["eligible_candidate_count"] > 0)
        candidate = ranking["ranked_candidates"][0]
        self.assertEqual(rank_rows(ranking)[0]["排序距离"], candidate["distance"])
        for row, (key, _, _) in zip(feature_rows(candidate), (
            ("wind_peak_ms", "", ""), ("wave_peak_m", "", ""),
            ("sampled_span_hours", "", ""), ("maximum_instant_area_km2", "", ""),
        )):
            source = candidate["feature_comparison"][key]
            self.assertEqual(row["当前事件原值"], source["query_value"])
            self.assertEqual(row["候选事件原值"], source["candidate_value"])
            self.assertEqual(row["候选－当前"], source["candidate_minus_query"])
        bavi = next(result for result in data.rankings_by_catalog_id.values()
                    if data.event_by_catalog_id(result["query_catalog_id"])["canonical_case_id"] == "BAVI202609")
        self.assertEqual(bavi["eligible_candidate_count"], 0)
        self.assertTrue(any("different_meteorological_season" in row["原始原因码"]
                            for row in excluded_rows(bavi)))

    def test_candidate_selection_opens_full_detail_and_clears_filters(self):
        data = load_stage2()
        query = next(result for result in data.rankings_by_catalog_id.values()
                     if result["eligible_candidate_count"] > 0)
        first_candidate = query["ranked_candidates"][0]["catalog_id"]
        app = self._page()
        app.selectbox[0].set_value("MUIFA202212").run()
        app.selectbox[4].set_value(query["query_catalog_id"]).run()
        self.assertFalse(app.exception)
        self.assertNotIn(first_candidate, [event["catalog_id"] for event in data.events
                                            if event["canonical_case_id"] == "MUIFA202212"])
        comparison = next(frame.value for frame in app.dataframe
                          if "排序距离" in frame.value.columns)
        self.assertEqual(comparison.iloc[0]["排序距离"], query["ranked_candidates"][0]["distance"])
        features = next(frame.value for frame in app.dataframe
                        if "候选－当前" in frame.value.columns)
        self.assertEqual(len(features), 4)
        self.assertEqual(features.iloc[0]["候选－当前"],
                         query["ranked_candidates"][0]["feature_comparison"]["wind_peak_ms"]["candidate_minus_query"])
        app.button(key="open_comparison_candidate").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox[4].value, first_candidate)
        self.assertTrue(all(app.selectbox[index].value == "全部" for index in range(4)))

    def test_bavi_empty_candidate_reason_and_coverage_are_visible(self):
        data = load_stage2()
        bavi = next(event for event in data.events if event["canonical_case_id"] == "BAVI202609")
        app = self._page()
        app.selectbox[4].set_value(bavi["catalog_id"]).run()
        self.assertFalse(app.exception)
        self.assertTrue(any("无合格同季候选" in item.value for item in app.info))
        self.assertTrue(any("不是完整历史普查" in item.value for item in app.warning))
        self.assertFalse(any("排序距离" in frame.value.columns for frame in app.dataframe))
        exclusions = next(frame.value for frame in app.dataframe
                          if "原始原因码" in frame.value.columns)
        self.assertEqual(len(exclusions), data.rankings_by_catalog_id[bavi["catalog_id"]]["excluded_candidate_count"])
        windows = next(frame.value for frame in app.dataframe
                       if "路径缺定位时次" in frame.value.columns)
        self.assertEqual(len(windows), 3)

    def test_all_eight_directory_to_detail_mappings_and_boundary_cases(self):
        data = load_stage2()
        app = self._page()
        seen_cases = set()
        truncated = []
        unknown = []
        for event in data.events:
            catalog_id = event["catalog_id"]
            with self.subTest(catalog_id=catalog_id):
                app.selectbox[4].set_value(catalog_id).run()
                self.assertFalse(app.exception)
                self.assertEqual(app.selectbox[4].value, catalog_id)
                details = "\n".join(item.value for item in app.caption)
                self.assertIn(f"目录主键：{catalog_id} · 来源事件：{event['canonical_source_event_id']}",
                              details)
                self.assertIn(f"来源事件 {event['canonical_source_event_id']}", details)
                quality = next(frame.value for frame in app.dataframe
                               if "来源事件 ID" in frame.value.columns)
                row = quality.loc[quality["目录 ID"].eq(catalog_id)].iloc[0]
                self.assertEqual(row["来源事件 ID"], event["canonical_source_event_id"])
                self.assertTrue(any(catalog_id in item.value for item in app.code))
                flags = event["quality"]["flags"]
                if "left_time_censored" in flags or "right_time_censored" in flags:
                    truncated.append(catalog_id)
                    warnings = "\n".join(item.value for item in app.warning)
                    self.assertIn("时间截断", warnings)
                if event["association_status"] == "unknown":
                    unknown.append(catalog_id)
                    self.assertIn("关联未知", {item.value for item in app.metric})
                case_id = event["canonical_case_id"]
                if case_id not in seen_cases:
                    seen_cases.add(case_id)
                    source = data.load_source_run(case_id)
                    point_ids = {point["event_id"] for point in source.point_events}
                    self.assertTrue(point_ids.isdisjoint({item["catalog_id"] for item in data.events}))
                    if point_ids:
                        self.assertTrue(point_ids & {item.value for item in app.metric})
                    else:
                        self.assertTrue(any("没有满足连续样本" in item.value for item in app.info))
        self.assertEqual(len(truncated), 2)
        self.assertEqual(len(unknown), 4)
        self.assertEqual(len(seen_cases), 3)


if __name__ == "__main__":
    unittest.main()
