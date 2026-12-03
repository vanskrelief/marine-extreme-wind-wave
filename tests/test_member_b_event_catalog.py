"""Exercise spatial-temporal dedup and boundary-aware canonical selection."""

import unittest

from src.member_b.build_event_catalog import canonical_candidate, group_candidates, overlap_evidence


def candidate(name, times, cells_per_time, *, baseline="baseline-09", left=False, right=False):
    cells = frozenset((t, y, x) for t in times for y, x in cells_per_time)
    return {"source_key": name, "case_id": name, "source_event_id": name,
            "start_utc": f"2024-09-15T{min(times):02d}:00:00Z",
            "sampled_span_hours": max(times)-min(times),
            "rule_version": "0.1", "threshold_mode": "climatology_p95", "baseline_id": baseline,
            "left_time_censored": left, "right_time_censored": right, "cells": cells}


class EventCatalogTests(unittest.TestCase):
    def test_overlapping_clipped_window_counts_one_family_and_prefers_complete(self):
        footprint = [(50, 250), (50, 251), (51, 250), (51, 251)]
        complete = candidate("complete", [0, 3, 6, 9, 12], footprint)
        clipped = candidate("clipped", [3, 6, 9], footprint, left=True, right=True)
        groups, possible = group_candidates([clipped, complete])
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 2)
        self.assertEqual(possible, [])
        self.assertEqual(canonical_candidate(groups[0])["source_key"], "complete")

    def test_same_cyclone_time_without_shared_grid_cells_is_not_duplicate(self):
        a = candidate("a", [0, 3, 6], [(50, 250), (50, 251)])
        b = candidate("b", [0, 3, 6], [(60, 260), (60, 261)])
        groups, possible = group_candidates([a, b])
        self.assertEqual(len(groups), 2)
        self.assertEqual(possible, [])

    def test_different_baseline_cannot_merge_even_with_identical_cells(self):
        cells = [(50, 250), (50, 251)]
        a = candidate("a", [0, 3, 6], cells)
        b = candidate("b", [0, 3, 6], cells, baseline="another-baseline")
        self.assertIsNone(overlap_evidence(a, b))
        self.assertEqual(len(group_candidates([a, b])[0]), 2)

    def test_small_overlap_is_reviewed_not_automatically_merged(self):
        a = candidate("a", [0, 3, 6], [(50, 250), (50, 251), (51, 250), (51, 251)])
        b = candidate("b", [0, 3, 6], [(50, 250), (50, 251), (52, 250), (52, 251)])
        groups, possible = group_candidates([a, b])
        self.assertEqual(len(groups), 2)
        self.assertEqual(len(possible), 1)
        self.assertEqual(possible[0]["smaller_event_containment"], 0.5)

    def test_bridge_overlap_does_not_transitively_merge_distinct_families(self):
        cell = [(50, 250)]
        a = candidate("a", [0, 3, 6], cell)
        bridge = candidate("bridge", [0, 3, 6, 9, 12], cell)
        c = candidate("c", [6, 9, 12], cell)
        groups, _ = group_candidates([a, bridge, c])
        self.assertEqual(len(groups), 2)
        self.assertEqual(sorted(len(group) for group in groups), [1, 2])


if __name__ == "__main__":
    unittest.main()
