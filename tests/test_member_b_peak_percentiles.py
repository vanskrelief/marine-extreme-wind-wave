"""Focused checks for the stage-two peak-to-baseline mapping."""

import unittest
from unittest.mock import patch

from src.member_b.enrich_peak_percentiles import peak_details, query_peak


class PeakPercentileMappingTests(unittest.TestCase):
    def test_regional_wind_and_wave_keep_their_own_grid_cells_and_times(self):
        event = {
            "event_id": "case-C001", "event_type": "regional_compound_family",
            "start_utc": "2024-09-15T00:00:00Z", "end_utc": "2024-09-15T12:00:00Z",
            "wind_peak": 25.0, "wind_peak_lat": 30.5, "wind_peak_lon": 127.0,
            "wind_peak_time_utc": "2024-09-15T03:00:00Z",
            "wave_peak": 8.0, "wave_peak_lat": 31.0, "wave_peak_lon": 126.0,
            "wave_peak_time_utc": "2024-09-15T09:00:00Z",
        }
        wind = peak_details(event, "u10_speed")
        wave = peak_details(event, "hs")
        self.assertEqual((wind["latitude"], wind["longitude"], wind["month"]), (30.5, 127.0, 9))
        self.assertEqual((wave["latitude"], wave["longitude"], wave["month"]), (31.0, 126.0, 9))
        self.assertEqual(wind["time_utc"], "2024-09-15T03:00:00Z")
        self.assertEqual(wave["time_utc"], "2024-09-15T09:00:00Z")

    def test_query_passes_exact_peak_to_member_a_and_preserves_count(self):
        peak = {"variable": "hs", "value": 8.0, "latitude": 31.0,
                "longitude": 126.0, "time_utc": "2024-09-15T09:00:00Z", "month": 9,
                "unit": "m", "times_utc": ["2024-09-15T09:00:00Z"]}
        response = {"baseline_id": "baseline-09", "month": 9, "latitude": 31.0,
                    "longitude": 126.0, "variable": "hs", "value": 8.0,
                    "sample_count": 4800, "count_less_or_equal": 4790,
                    "empirical_percentile": 100.0 * 4790 / 4800,
                    "definition": "100 * count(sample <= value) / valid_sample_count"}
        with patch("src.member_b.enrich_peak_percentiles.empirical_percentile", return_value=response) as query:
            result = query_peak(peak, "baseline-09")
        query.assert_called_once_with(9, 31.0, 126.0, 8.0, "hs")
        self.assertEqual(result["query_status"], "ok")
        self.assertEqual(result["sample_count"], 4800)
        self.assertEqual(result["count_less_or_equal"], 4790)

    def test_missing_historical_samples_is_explicit_and_has_no_rank(self):
        peak = {"variable": "hs", "value": 8.0, "latitude": 31.0,
                "longitude": 126.0, "time_utc": "2024-09-15T09:00:00Z", "month": 9,
                "unit": "m", "times_utc": ["2024-09-15T09:00:00Z"]}
        with patch("src.member_b.enrich_peak_percentiles.empirical_percentile",
                   side_effect=ValueError("No valid historical samples at this grid cell")):
            result = query_peak(peak, "baseline-09")
        self.assertEqual(result["query_status"], "no_valid_historical_samples")
        self.assertIsNone(result["sample_count"])
        self.assertIsNone(result["empirical_percentile"])

    def test_baseline_mismatch_is_rejected(self):
        peak = {"variable": "hs", "value": 8.0, "latitude": 31.0,
                "longitude": 126.0, "time_utc": "2024-09-15T09:00:00Z", "month": 9,
                "unit": "m", "times_utc": ["2024-09-15T09:00:00Z"]}
        response = {"baseline_id": "wrong", "month": 9, "latitude": 31.0,
                    "longitude": 126.0, "variable": "hs", "value": 8.0,
                    "sample_count": 4800, "count_less_or_equal": 4790,
                    "empirical_percentile": 99.0, "definition": "test"}
        with patch("src.member_b.enrich_peak_percentiles.empirical_percentile", return_value=response):
            with self.assertRaisesRegex(ValueError, "基准不一致"):
                query_peak(peak, "baseline-09")


if __name__ == "__main__":
    unittest.main()
