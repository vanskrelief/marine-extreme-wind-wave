"""Event navigation uses actual member frames, including gaps in a family."""
import unittest

from src.member_c.map_home import event_frame, event_time_label


class EventSelectionTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"frame_index": 0, "event_status": "no_event"},
            {"frame_index": 1, "event_status": "active"},
            {"frame_index": 2, "event_status": "no_event"},
            {"frame_index": 3, "event_status": "active"},
            {"frame_index": 4, "event_status": "insufficient_support"},
        ]
        self.peaks = {
            "wave_peak": {"occurrences": [{"frame_index": 3}]},
            "wind_peak": {"occurrences": [{"frame_index": 1}]},
        }

    def test_member_frame_is_preserved_instead_of_forcing_peak_time(self):
        self.assertEqual(event_frame(self.rows, self.peaks, 1), 1)

    def test_absent_and_unsupported_frames_jump_to_actual_wave_peak(self):
        for current in (0, 2, 4):
            with self.subTest(current=current):
                self.assertEqual(event_frame(self.rows, self.peaks, current), 3)

    def test_stale_peak_is_rejected_and_missing_peak_uses_member_frame(self):
        invalid = {"wave_peak": {"occurrences": [{"frame_index": 2}]},
                   "wind_peak": self.peaks["wind_peak"]}
        self.assertEqual(event_frame(self.rows, invalid, 0), 1)
        self.assertEqual(event_frame(self.rows, {}, 0), 1)
        self.assertEqual(event_frame([], self.peaks, 4), 4)

    def test_label_displays_first_and_last_published_samples(self):
        sources = [{"start_utc": "2026-11-20T18:00:00Z", "end_utc": "2026-11-23T12:00:00Z"}]
        self.assertEqual(event_time_label(sources), "11-20 18:00 → 11-23 12:00 UTC · 跨度 66 h")
        sources.append({"start_utc": "2026-11-20T15:00:00Z", "end_utc": "2026-11-23T15:00:00Z"})
        self.assertEqual(event_time_label(sources), "11-20 15:00 → 11-23 15:00 UTC · 跨度 72 h")
