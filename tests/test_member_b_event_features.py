"""Check sampled periods and the fixed-point peak-lag definition."""

import unittest

import pandas as pd

from src.member_b.extract_event_features import periods_from_times, same_point_peak_lag


class EventFeatureTests(unittest.TestCase):
    def test_periods_split_at_missing_sampled_instants(self):
        periods = periods_from_times([
            "2024-09-15T00:00:00Z", "2024-09-15T03:00:00Z",
            "2024-09-15T09:00:00Z",
        ])
        self.assertEqual([p["sample_count"] for p in periods], [2, 1])
        self.assertEqual([p["first_to_last_span_hours"] for p in periods], [3.0, 0.0])

    def test_tied_peaks_choose_earliest_within_same_point_event(self):
        event = {"event_id": "case-P001", "event_type": "fixed_point_compound",
                 "latitude": 27.0, "longitude": 125.0, "sample_count": 3,
                 "start_utc": "2024-09-15T00:00:00Z", "end_utc": "2024-09-15T06:00:00Z"}
        series = pd.DataFrame({"point_event_id": ["case-P001"] * 3,
                               "time_utc": ["2024-09-15T00:00:00Z", "2024-09-15T03:00:00Z", "2024-09-15T06:00:00Z"],
                               "latitude": [27.0] * 3, "longitude": [125.0] * 3,
                               "wind_speed_ms": [20.0, 20.0, 18.0], "hs_m": [4.0, 5.0, 5.0]})
        peaks = {"wind_peak": {"value": 20.0, "latitude": 27.0, "longitude": 125.0,
                               "times_utc": ["2024-09-15T00:00:00Z", "2024-09-15T03:00:00Z"]},
                 "wave_peak": {"value": 5.0, "latitude": 27.0, "longitude": 125.0,
                               "times_utc": ["2024-09-15T03:00:00Z", "2024-09-15T06:00:00Z"]}}
        lag = same_point_peak_lag(event, peaks, series)
        self.assertEqual(lag["lag_hours"], 3.0)
        self.assertEqual(lag["wind_peak_time_utc"], "2024-09-15T00:00:00Z")
        self.assertEqual(lag["wave_peak_time_utc"], "2024-09-15T03:00:00Z")

    def test_regional_event_does_not_get_cross_location_peak_lag(self):
        event = {"event_id": "case-C001", "event_type": "regional_compound_family"}
        result = same_point_peak_lag(event, {}, pd.DataFrame())
        self.assertEqual(result["status"], "not_computed_no_single_target")
        self.assertIsNone(result["lag_hours"])


if __name__ == "__main__":
    unittest.main()
