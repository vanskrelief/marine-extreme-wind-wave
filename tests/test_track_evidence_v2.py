"""P4-01 路径来源、时间泄漏和球面内插边界；夹具不替代科学验收。"""

import copy
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from src.member_a.track_evidence_v2 import (
    ROOT, align_track, jma_id_mapping, load_historical_tracks,
    load_operational_tracks, select_operational_tracks, spherical_interpolate, utc,
)


def point(hour, latitude=0.0, longitude=0.0, kind="source_fix"):
    return {"point_id": f"p{hour}", "valid_time_utc": f"2024-09-01T{hour:02d}:00:00Z",
            "latitude": latitude, "longitude": longitude, "point_kind": kind,
            "source_ref": {"source_path": "fixture.csv", "source_sha256": "fixture", "source_row": hour + 2}}


def track(points):
    return {"track_id": "fixture", "storm_id": "202413", "agency": "JMA", "track_type": "best_track", "points": points}


def operational(issue="2024-09-01T00:00:00Z", received="2024-09-01T00:01:00Z", suffix="a"):
    return {"track_id": suffix, "storm_id": "202413", "agency": "JMA", "track_type": "operational_bulletin",
            "issue_time_utc": issue, "received_at_utc": received, "archived_at_utc": None,
            "source_refs": [{"source_path": suffix, "source_sha256": "fixture"}],
            "points": [point(0, kind="operational_analysis_fix"), point(6, kind="forecast_center")]}


class AlignmentTests(unittest.TestCase):
    def test_bounded_interpolation_preserves_endpoints_and_provenance(self):
        source = track([point(0, longitude=179), point(6, longitude=-179)])
        before = copy.deepcopy(source)
        aligned = align_track(source, ["2024-09-01T00:00Z", "2024-09-01T03:00Z", "2024-09-01T06:00Z"])
        self.assertEqual(source, before)
        self.assertEqual(aligned["alignment_counts"], {"exact": 2, "interpolated": 1, "missing": 0})
        midpoint = aligned["alignment"][1]
        self.assertAlmostEqual(abs(midpoint["longitude"]), 180)
        self.assertAlmostEqual(midpoint["latitude"], 0)
        self.assertEqual([ref["point_id"] for ref in midpoint["source_point_refs"]], ["p0", "p6"])
        self.assertEqual(midpoint["interpolation_fraction"], 0.5)
        self.assertEqual(midpoint["source_gap_hours"], 6)
        self.assertEqual(midpoint["point"]["point_kind"], "interpolated")

    def test_spherical_arc_is_not_flat_latitude_interpolation(self):
        lat, lon = spherical_interpolate(60, -45, 60, 45, 0.5)
        self.assertAlmostEqual(lon, 0)
        self.assertAlmostEqual(lat, 67.7923457014035)

    def test_no_extrapolation_gap_limit_and_source_times_only(self):
        source = track([point(0), point(9, longitude=9)])
        targets = ["2024-08-31T21:00Z", "2024-09-01T03:00Z", "2024-09-01T12:00Z"]
        rows = align_track(source, targets)["alignment"]
        self.assertEqual([row["status"] for row in rows], ["missing"] * 3)
        self.assertEqual(rows[1]["missing_reason"], "source_gap_exceeds_maximum")
        self.assertEqual(rows[0]["missing_reason"], "outside_source_range_no_extrapolation")
        self.assertEqual(rows[2]["missing_reason"], "outside_source_range_no_extrapolation")
        self.assertIsNone(rows[1]["point"])
        self.assertEqual(len(rows[1]["source_point_refs"]), 2)
        source_only = align_track(track([point(0), point(6)]),
                                  ["2024-09-01T00:00Z", "2024-09-01T03:00Z"], mode="source_times_only")
        self.assertEqual([row["status"] for row in source_only["alignment"]], ["exact", "missing"])
        self.assertEqual(source_only["alignment"][1]["missing_reason"], "no_exact_source_time")

    def test_empty_duplicate_and_antipodal_sources(self):
        row = align_track(track([]), ["2024-09-01T03:00Z"])["alignment"][0]
        self.assertEqual(row["missing_reason"], "no_source_points")
        with self.assertRaises(ValueError):
            align_track(track([point(0), point(0)]), ["2024-09-01T03:00Z"])
        row = align_track(track([point(0), point(6, longitude=180)]), ["2024-09-01T03:00Z"])["alignment"][0]
        self.assertEqual(row["status"], "missing")
        self.assertIn("antipodal", row["missing_reason"])

    def test_utc_datetime_and_project_naive_timestamp(self):
        self.assertEqual(utc("2024-09-01T09:00:00+09:00"), "2024-09-01T00:00:00Z")
        self.assertEqual(utc(datetime(2024, 9, 1)), "2024-09-01T00:00:00Z")
        self.assertEqual(utc(datetime(2024, 9, 1, tzinfo=timezone.utc)), "2024-09-01T00:00:00Z")


class HistoricalRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "data/raw/track/jma/table2024.csv"
        self.source.parent.mkdir(parents=True)

    def write_annual(self, rows):
        with self.source.open("w", encoding="cp932", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["年", "月", "日", "時", "台風番号", "台風名", "階級", "緯度", "経度", "気圧", "風速"])
            writer.writerows(rows)

    def test_annual_reads_every_storm_and_preserves_cp932_row_and_hash(self):
        self.write_annual([[2024, 9, 1, 0, "2413", "BEBINCA", 3, 23, 125, 990, 40],
                           [2024, 9, 1, 6, "2413", "BEBINCA", 3, 24, 126, 980, 50],
                           [2024, 9, 1, 0, "2414", "PULASAN", 3, 20, 130, 995, 35]])
        result = load_historical_tracks(self.root, "2024-09-01T03:00Z", "2024-09-01T06:00Z")
        self.assertEqual({item["storm_id"] for item in result["tracks"]}, {"202413", "202414"})
        first = next(item for item in result["tracks"] if item["storm_id"] == "202413")
        self.assertEqual(first["id_mapping"]["agency_storm_id"], "2413")
        self.assertIsNone(first["id_mapping"]["ibtracs_sid"])
        self.assertEqual(first["points"][0]["source_ref"]["source_row"], 2)
        self.assertEqual(first["points"][0]["source_ref"]["source_columns"][5], "BEBINCA")
        self.assertEqual(first["source_refs"][0]["source_sha256"], hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.assertFalse(result["candidate_universe_complete"])

    def test_invalid_annual_and_missing_material_are_unknown(self):
        self.write_annual([[2024, 9, 1, 0, "2313", "BAD", 3, 23, 125, 990, 40]])
        result = load_historical_tracks(self.root, "2024-09-01T00:00Z", "2024-09-01T06:00Z")
        self.assertEqual(result["tracks"], [])
        self.assertIn("source_parse_failed", {item["reason"] for item in result["diagnostics"]})
        self.assertTrue(all(item["status"] == "unknown" for item in result["diagnostics"]))
        self.assertEqual(result["missing_track_association_status"], "unknown")

    def test_verifiable_jma_mapping_only(self):
        self.assertEqual(jma_id_mapping("2401", 2024)["storm_id"], "202401")
        with self.assertRaises(ValueError):
            jma_id_mapping("2401", 2023)


class OperationalAsOfTests(unittest.TestCase):
    def test_issue_after_cutoff_is_forbidden_in_both_modes(self):
        future = operational(issue="2024-09-01T06:45Z", received="2024-09-01T06:45Z")
        for mode in ("strict_operational", "retrospective_issued_as_of"):
            selected = select_operational_tracks([future], "2024-09-01T06:00Z", mode=mode)
            self.assertEqual(selected["tracks"], [])
            self.assertIn("issue_after_as_of", selected["excluded"][0]["reasons"])
            self.assertEqual(selected["association_status_if_empty"], "unknown")

    def test_late_archive_does_not_prove_historical_local_reception(self):
        candidate = operational(received=None)
        candidate["archived_at_utc"] = "2024-09-03T00:00Z"
        strict = select_operational_tracks([candidate], "2024-09-01T06:00Z")
        self.assertEqual(strict["tracks"], [])
        retro = select_operational_tracks([candidate], "2024-09-01T06:00Z", mode="retrospective_issued_as_of")["tracks"][0]
        self.assertIsNone(retro["received_at_utc"])
        self.assertIsNone(retro["locally_held_at_as_of"])
        self.assertEqual(retro["availability_label"], "retrospective_issued_as_of_not_locally_held")
        self.assertIn("archived_at", retro["availability_basis"])

    def test_unknown_reception_rejected_strict_and_best_track_always_rejected(self):
        missing = operational(received=None)
        selected = select_operational_tracks([missing], "2024-09-01T06:00Z")
        self.assertIn("local_reception_time_unknown", selected["excluded"][0]["reasons"])
        best = {**operational(), "track_type": "best_track"}
        for mode in ("strict_operational", "retrospective_issued_as_of"):
            self.assertEqual(select_operational_tracks([best], "2024-09-01T06:00Z", mode=mode)["tracks"], [])
        contaminated = operational()
        contaminated["points"][0]["point_kind"] = "best_track"
        self.assertEqual(select_operational_tracks([contaminated], "2024-09-01T06:00Z")["tracks"], [])

    def test_latest_eligible_bulletin_and_maximum_age(self):
        old = operational(suffix="old")
        newer = operational(issue="2024-09-01T03:00Z", received="2024-09-01T03:01Z", suffix="new")
        future = operational(issue="2024-09-01T06:45Z", received="2024-09-01T06:46Z", suffix="future")
        result = select_operational_tracks([newer, future, old], "2024-09-01T06:00Z")
        self.assertEqual([item["track_id"] for item in result["tracks"]], ["new"])
        self.assertEqual(len(result["excluded"]), 2)
        expired = select_operational_tracks([old], "2024-09-02T00:01Z")
        self.assertIn("bulletin_older_than_max_age", expired["excluded"][0]["reasons"])
        # 归档本身可以证明归档时已持有，但不能伪造精确的历史接收时间。
        archived = operational(received=None)
        archived["archived_at_utc"] = "2024-09-01T00:05Z"
        held = select_operational_tracks([archived], "2024-09-01T06:00Z")["tracks"][0]
        self.assertTrue(held["locally_held_at_as_of"])
        self.assertIsNone(held["received_at_utc"])


class LocalSourceRegressionTests(unittest.TestCase):
    """只读当前本地资料，确认适配器没有默默退回单案例/未来公报。"""

    def test_all_local_annual_sources_and_provisional_are_independent(self):
        result = load_historical_tracks()
        years = {Path(item["source_path"]).stem for item in result["source_refs"] if "table20" in item["source_path"]}
        self.assertEqual(years, {"table2021", "table2022", "table2023", "table2024"})
        self.assertEqual(len(result["tracks"]), 91)
        bavi = next(item for item in result["tracks"] if item["storm_id"] == "202609")
        self.assertEqual(bavi["track_type"], "provisional")
        self.assertEqual(len(bavi["points"]), 129)
        self.assertTrue(all("source_line" in point["source_ref"] for point in bavi["points"]))
        july = load_historical_tracks(start_utc="2026-07-08T00:00Z", end_utc="2026-07-14T21:00Z")
        self.assertIn("annual_candidate_universe_unavailable", {item["reason"] for item in july["diagnostics"]})

    def test_real_operational_archive_modes_keep_original_issue_and_archive(self):
        registry = load_operational_tracks()
        self.assertEqual(sum(track['storm_id'] == '202626' for track in registry['tracks']), 4)
        self.assertEqual(sum(track['storm_id'] == '202631' for track in registry['tracks']), 4)
        self.assertEqual(registry["diagnostics"], [])
        early = select_operational_tracks(registry["tracks"], "2026-09-26T06:00Z", mode="retrospective_issued_as_of")
        self.assertEqual(early["tracks"], [])
        strict = select_operational_tracks(registry["tracks"], "2026-09-26T12:00Z")
        self.assertEqual(strict["tracks"], [])
        retro = select_operational_tracks(registry["tracks"], "2026-09-26T12:00Z", mode="retrospective_issued_as_of")
        self.assertEqual(len(retro["tracks"]), 1)
        selected = retro["tracks"][0]
        self.assertEqual(selected["issue_time_utc"], "2026-09-26T06:45:00Z")
        self.assertIsNone(selected["received_at_utc"])
        self.assertTrue(selected["archived_at_utc"].startswith("2026-09-29"))
        self.assertEqual(len(selected["points"]), 7)


if __name__ == "__main__":
    unittest.main()
