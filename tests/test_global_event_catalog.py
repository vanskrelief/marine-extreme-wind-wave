"""Regressions for bounded global forecast selection and incremental publication."""

from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

from src.member_c.global_event_catalog import (
    CatalogCycle, DOMAIN_ID, FIRST_CYCLE_ID, INDEX, LAST_CYCLE_ID,
    _load_cycle, _load_event_frames, load_global_event_catalog,
)
from src.member_c.global_event_catalog_view import _catalog_payload, _lead_color, _utc_key
from src.member_c.vis_reader import ROOT, VisData


_ORIGINAL_CYCLES = ("2026112506", "2026112512", "2026112518", "2026112600", "2026112606")
_PILOT_CYCLE = "2026112500"


class GlobalEventCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index_bytes = (ROOT / INDEX).read_bytes()
        no_cubes = patch.object(VisData, "_load", side_effect=AssertionError("Unexpected field cube load"))
        no_cubes.start()
        cls.addClassCleanup(no_cubes.stop)
        cls.catalog = load_global_event_catalog(index_bytes=cls.index_bytes)

    def test_full_window_contains_one_marker_per_published_event(self):
        catalog = self.catalog
        index = json.loads(self.index_bytes)["cycles"]
        expected_cycles = tuple(cycle for cycle, entry in sorted(index.items())
                                if FIRST_CYCLE_ID <= cycle <= LAST_CYCLE_ID
                                and entry.get("domain_id") == DOMAIN_ID)
        self.assertEqual(tuple(cycle.cycle_id for cycle in catalog.cycles), expected_cycles)
        markers = catalog.select(catalog.valid_times[0], catalog.valid_times[-1])
        self.assertEqual(sum(row.cycle_id in _ORIGINAL_CYCLES for row in markers), 727)
        self.assertEqual(len({(row.cycle_id, row.event_id) for row in markers}), len(markers))
        self.assertTrue(all(-180 <= row.longitude < 180 and -90 <= row.latitude <= 90 for row in markers))
        for cycle in catalog.cycles:
            rows = [row for row in markers if row.cycle_id == cycle.cycle_id]
            self.assertEqual(len(rows), cycle.event_count)
            self.assertEqual({row.run_id for row in rows}, {cycle.run_id})
            self.assertEqual([row.event_number for row in rows], list(range(1, cycle.event_count + 1)))
        first = catalog.valid_times[0]
        self.assertEqual({row.cycle_id for row in catalog.select(first, first)}, {expected_cycles[0]})
        self.assertEqual(catalog.cycles[0].run_id, index[expected_cycles[0]]["run_id"])

    def test_new_version_joins_only_after_global_publish_and_reuses_cached_releases(self):
        actual = json.loads(self.index_bytes)["cycles"]
        pending = {"domain_id": "s90_n90_global_lon_polar_g1_g2"}
        index = {"cycles": {cycle: actual[cycle] for cycle in _ORIGINAL_CYCLES} | {_PILOT_CYCLE: pending}}
        _load_cycle.cache_clear()
        catalog = load_global_event_catalog(index_bytes=json.dumps(index).encode("utf-8"))
        self.assertEqual(tuple(cycle.cycle_id for cycle in catalog.cycles), _ORIGINAL_CYCLES)
        self.assertEqual(_load_cycle.cache_info().misses, 5)

        index["cycles"][_PILOT_CYCLE] = actual[_PILOT_CYCLE]
        upgraded = load_global_event_catalog(index_bytes=json.dumps(index).encode("utf-8"))
        self.assertEqual(tuple(cycle.cycle_id for cycle in upgraded.cycles), (_PILOT_CYCLE, *_ORIGINAL_CYCLES))
        self.assertEqual(_load_cycle.cache_info().misses, 6)
        self.assertEqual(_load_cycle.cache_info().hits, 5)

        pending.update(domain_id=DOMAIN_ID, manifest_sha256="")
        index["cycles"][_PILOT_CYCLE] = pending
        with self.assertRaisesRegex(ValueError, _PILOT_CYCLE):
            load_global_event_catalog(index_bytes=json.dumps(index).encode("utf-8"))

    def test_only_one_release_is_read_for_first_frame(self):
        _load_event_frames.cache_clear()
        first = self.catalog.valid_times[0]
        self.assertTrue(self.catalog.select(first, first))
        self.assertEqual(_load_event_frames.cache_info().misses, 1)
        self.catalog.select(first, first)
        self.assertEqual(_load_event_frames.cache_info().hits, 1)

    def test_all_63_cycle_slots_are_eligible_but_outside_cycles_are_ignored(self):
        actual = json.loads(self.index_bytes)["cycles"]
        cycle_ids = tuple(cycle for cycle in sorted(actual) if FIRST_CYCLE_ID <= cycle <= LAST_CYCLE_ID)
        self.assertEqual(len(cycle_ids), 63)
        self.assertNotIn("2026111212", cycle_ids)
        index = {"cycles": {
            cycle: {**entry, "domain_id": DOMAIN_ID} for cycle, entry in actual.items()
        }}

        def metadata_only(root, cycle_id, run_id, path, checksum):
            start = datetime.strptime(cycle_id, "%Y%m%d%H").replace(tzinfo=timezone.utc)
            times = tuple(start + timedelta(hours=step) for step in range(0, 73, 3))
            return CatalogCycle(cycle_id, run_id, times, 0, path, checksum)

        with patch("src.member_c.global_event_catalog._load_cycle", side_effect=metadata_only) as load:
            catalog = load_global_event_catalog(index_bytes=json.dumps(index).encode("utf-8"))
        self.assertEqual(tuple(cycle.cycle_id for cycle in catalog.cycles), cycle_ids)
        self.assertEqual(load.call_count, 63)
        self.assertEqual(catalog.overlapping_cycles(catalog.valid_times[0], catalog.valid_times[0]),
                         catalog.cycles[:1])

    def test_narrowing_window_reselects_peak_from_inside_both_endpoints(self):
        catalog = self.catalog
        cycle_start = datetime(2026, 11, 25, 6, tzinfo=timezone.utc)
        cycle_end = cycle_start + timedelta(hours=72)
        full = next(row for row in catalog.select(cycle_start, cycle_end)
                    if row.local_event_id == "2026112506-C001")
        single_frame = catalog.select(cycle_start, cycle_start)
        reduced = next(row for row in single_frame if row.local_event_id == full.local_event_id)
        self.assertIn("2026112506", {row.cycle_id for row in single_frame})
        self.assertEqual(reduced.event_id, full.event_id)
        self.assertEqual(full.valid_time, "2026-11-25T09:00:00Z")
        self.assertEqual(reduced.valid_time, "2026-11-25T06:00:00Z")
        self.assertGreater(full.wave_peak_m, reduced.wave_peak_m)
        self.assertGreater(reduced.wind_peak_ms, full.wind_peak_ms)
        self.assertNotEqual((full.longitude, full.latitude), (reduced.longitude, reduced.latitude))
        self.assertEqual(catalog.select(cycle_start + timedelta(hours=1), cycle_start + timedelta(hours=2)), ())

    def test_reverse_window_is_rejected(self):
        with self.assertRaises(ValueError):
            self.catalog.select(self.catalog.valid_times[-1], self.catalog.valid_times[0])

    def test_catalog_controls_only_list_versions_covering_the_window(self):
        first = self.catalog.valid_times[0]
        cycle = self.catalog.cycles[0].cycle_id
        none_in_window = self.catalog.cycles[-1].cycle_id
        request = {"start": _utc_key(first), "end": _utc_key(first),
                   "highlighted": [none_in_window, cycle], "hidden": [none_in_window, cycle]}
        payload, by_key = _catalog_payload(self.catalog, {}, request)
        self.assertEqual([version["id"] for version in payload["versions"]], [cycle])
        self.assertEqual(payload["filters"]["hidden"], [cycle])
        self.assertEqual(payload["filters"]["highlighted"], [cycle])
        self.assertTrue(payload["versions"][0]["hidden"])
        self.assertFalse(by_key)

    def test_single_time_uses_published_frames_and_fixed_lead_color(self):
        start = datetime(2026, 11, 26, 6, tzinfo=timezone.utc)
        at = start + timedelta(hours=24)
        request = {"start": _utc_key(start), "end": _utc_key(at), "at": _utc_key(at)}
        payload, by_key = _catalog_payload(self.catalog, {}, request)
        self.assertTrue(by_key)
        self.assertEqual({marker.valid_time for marker in by_key.values()}, {_utc_key(at)})
        cycle = next(version for version in payload["versions"] if version["id"] == "2026112606")
        self.assertEqual(cycle["lead_hours"], 24)
        self.assertEqual(payload["lead_stops"],
                         ((0, "#FF9476"), (24, "#F9D56E"), (48, "#79D7B6"), (72, "#72ACF5")))
        self.assertEqual(cycle["color"], "#F9D56E")
        self.assertEqual(_lead_color(90), "#72ACF5")
        self.assertNotEqual(_lead_color(25), _lead_color(24))
