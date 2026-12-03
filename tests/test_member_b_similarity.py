"""Check filtering order, frozen development scale, and distance arithmetic."""

import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from src.member_b import similar_events as similarity


def event(event_id, case_id, *, month=9, association="associated", track="final",
          boundary="not_time_censored_in_selected_window", wind=20.0, wave=5.0,
          span=24.0, area=100.0, rule="0.1"):
    flags = ["right_time_censored"] if boundary == "truncated" else []
    return {"catalog_id": event_id, "canonical_source_event_id": event_id,
            "case_ids": [case_id], "storm_ids": ["storm"],
            "wave_peak": {"value": wave, "unit": "m", "time_utc": f"2024-{month:02d}-15T00:00:00Z", "query_status": "ok"},
            "wind_peak": {"value": wind, "unit": "m/s", "query_status": "ok"},
            "sampled_span_hours": span, "maximum_instant_area_km2": area,
            "rule_version": rule, "threshold_mode": "climatology_p95",
            "time_boundary_status": boundary, "needs_window_extension": boundary == "truncated",
            "association_status": association,
            "path_quality_by_case": [{"track_quality_status": track}],
            "quality": {"status": "review_flags_present" if flags else "no_recorded_flags", "flags": flags}}


class SimilarEventTests(unittest.TestCase):
    def test_exclusion_reports_self_sea_season_rule_and_quality(self):
        query = event("q", "sea_a")
        candidate = event("c", "sea_b", month=7, association="unknown", track="provisional",
                          boundary="truncated", rule="0.2")
        config = {"area_by_case": {"sea_a": {"sea_area_id": "A"}, "sea_b": {"sea_area_id": "B"}}}
        self.assertEqual(similarity.exclusion_reasons(query, query, config), ["self"])
        reasons = similarity.exclusion_reasons(query, candidate, config)
        self.assertIn("different_sea_area_grid", reasons)
        self.assertIn("different_meteorological_season", reasons)
        self.assertIn("different_rule_version", reasons)
        self.assertIn("quality_time_window_truncated", reasons)
        self.assertIn("quality_typhoon_association_unconfirmed", reasons)
        self.assertIn("quality_track_not_final", reasons)

    def test_weighted_distance_returns_each_raw_difference(self):
        query = event("q", "a", wind=20, wave=5, span=24, area=100)
        candidate = event("c", "a", wind=22, wave=9, span=30, area=120)
        config = {"features": {
            "wind_peak_ms": {"unit": "m/s", "scale": 2, "weight": .25},
            "wave_peak_m": {"unit": "m", "scale": 4, "weight": .25},
            "sampled_span_hours": {"unit": "h", "scale": 6, "weight": .25},
            "maximum_instant_area_km2": {"unit": "km2", "scale": 20, "weight": .25}}}
        distance, comparisons = similarity.distance_details(query, candidate, config)
        self.assertAlmostEqual(distance, 1.0)
        self.assertEqual(comparisons["wave_peak_m"]["candidate_minus_query"], 4)
        self.assertEqual(comparisons["maximum_instant_area_km2"]["candidate_value"], 120)

    def test_scale_uses_only_eligible_development_events(self):
        catalog = {"events": [event("a", "sea", wind=10, wave=3, span=10, area=100),
                              event("b", "sea", wind=20, wave=5, span=20, area=200),
                              event("c", "sea", wind=30, wave=7, span=30, area=300),
                              event("excluded", "sea", association="unknown", wind=1000, wave=1000,
                                    span=1000, area=1000)]}
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(similarity, "CALIBRATION", Path(directory) / "calibration.json"):
                config = similarity.calibrate(catalog, "catalog-hash", {"sea": {"sea_area_id": "A"}})
        self.assertEqual(config["development_catalog_ids"], ["a", "b", "c"])
        self.assertAlmostEqual(config["features"]["wind_peak_ms"]["scale"], 10.0)
        self.assertEqual(config["features"]["wave_peak_m"]["weight"], 0.25)

    def test_equal_distance_uses_stable_catalog_id_order_and_excludes_self(self):
        query = event("q", "sea")
        b = event("b", "sea")
        a = event("a", "sea")
        config = {"version": "similarity-v1.0", "development_catalog_ids": ["a", "b"],
                  "area_by_case": {"sea": {"sea_area_id": "A"}},
                  "features": {key: {"scale": 1, "weight": .25, "unit": unit}
                               for key, unit in (("wind_peak_ms", "m/s"), ("wave_peak_m", "m"),
                                                 ("sampled_span_hours", "h"), ("maximum_instant_area_km2", "km2"))}}
        result = similarity.rank_one(query, {"events": [query, b, a]}, config, {})
        self.assertEqual([r["catalog_id"] for r in result["ranked_candidates"]], ["a", "b"])
        self.assertEqual(result["excluded_candidates"][0]["reasons"], ["self"])


if __name__ == "__main__":
    unittest.main()
