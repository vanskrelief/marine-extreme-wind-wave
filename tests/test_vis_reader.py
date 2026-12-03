"""Small published fixtures exercise VIS read isolation, integrity and selection."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import xarray as xr

from src.member_c.vis_reader import VisData, VisReadError, DEFAULT_ENTRY


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture(root):
    """Use deliberately distinctive published statistics, not a second kernel."""
    release = root / "outputs/member_B_vis_v1/releases/fixture-v1"
    release.mkdir(parents=True)
    times = np.array(["2026-11-02T00", "2026-11-02T03", "2026-11-02T06"], dtype="datetime64[ns]")
    coords = {"valid_time": times, "latitude": [34., 33.5], "longitude": [118., 118.5]}
    contexts = {}
    for cid, with_event in (("history-synthetic", True), ("forecast-synthetic", False)):
        folder = release / "contexts" / cid
        folder.mkdir(parents=True)
        shape = (3, 2, 2)
        dims = ("valid_time", "latitude", "longitude")
        wind = np.arange(12, dtype=float).reshape(shape)
        wave = np.full(shape, 2.)
        wave[:, 0, 0] = np.nan
        frames = xr.Dataset({"u10": (dims, wind), "v10": (dims, np.zeros(shape)),
            "u10_speed": (dims, wind), "hs": (dims, wave),
            "wind_valid": (dims, np.ones(shape, dtype="uint8")),
            "wave_valid": (dims, np.isfinite(wave).astype("uint8")),
            "analysis_valid": (dims, np.isfinite(wave).astype("uint8")),
            "compound_state": (dims, np.where(np.isfinite(wave), 4, 0).astype("uint8")),
            "cell_area_km2": (("latitude", "longitude"), np.full((2, 2), 42.))}, coords=coords)
        for name in ("wind_threshold_ms", "hs_threshold_m"):
            frames[name] = (dims, np.full(shape, 1.))
        for name in ("joint_valid", "threshold_valid", "wind_threshold_valid", "wave_threshold_valid",
                     "wind_analysis_valid", "wave_analysis_valid"):
            frames[name] = (dims, np.isfinite(wave).astype("uint8"))
        frames["wind_to_deg"] = (dims, np.full(shape, 90.))
        frames["wind_from_deg"] = (dims, np.full(shape, 270.))
        if not with_event:
            frames = frames.assign_coords(init_time=np.datetime64("2026-11-02T00", "ns"),
                                          lead_hours=("valid_time", [0, 3, 6]))
        frames.to_netcdf(folder / "frames.nc", engine="h5netcdf")
        ids = ["formal-A", "formal-B"] if with_event else []
        member = np.zeros((len(ids), *shape), dtype="uint8")
        if with_event:
            member[:, 1, 1, 1] = 1
        membership = xr.Dataset({"member": (("event", *dims), member)},
                                coords={**coords, "event": np.array(ids, dtype=str)}, attrs={"status": "available"})
        membership.to_netcdf(folder / "membership.nc", engine="h5netcdf")
        mode = "history" if with_event else "forecast"
        cycle = None if with_event else "2026110200"
        context = {"context_id": cid, "dataset_version": "fixture-v1", "case_id": "synthetic",
                   "mode": mode, "cycle_id": cycle, "source_run_id": "artificial",
                   "spatial_domain": {"bounds": [117.75, 33.25, 118.75, 34.25]}}
        write_json(folder / "context.json", context)
        stats = {f"{y}:{x}": {"n_total": 3, "published_marker": "kept-verbatim", "wind": {"maximum": 987.}}
                 for y in range(2) for x in range(2)}
        write_json(folder / "point_statistics.json", stats)
        write_json(folder / "regional_series.json", [{"frame_index": i, "published_marker": 500+i} for i in range(3)])
        write_json(folder / "summary.json", {"domain": {"wind_peak": {"value": 321.}}})
        write_json(folder / "events.json", [{"event_id": eid, "source_event_id": "source-"+eid} for eid in ids])
        track = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [118., 34.]},
                  "properties": {"valid_time_utc": "2026-11-02T03:00:00Z", "storm_id": "synthetic"}}]}
        write_json(folder / "track.geojson", track)
        write_json(folder / "objects.geojson", deepcopy(track) if with_event else {"type": "FeatureCollection", "features": []})
        contexts[cid] = {"path": "contexts/"+cid, "mode": mode, "case_id": "synthetic", "cycle_id": cycle,
                         "frame_count": 3, "grid_shape": [2, 2]}
    files = {p.relative_to(release).as_posix(): digest(p) for p in release.rglob("*") if p.is_file()}
    manifest = {"schema_version": "vis-diagnostics-release-1.0.0", "status": "complete", "run_id": "fixture-v1",
                "files": files, "contexts": contexts}
    path = release / "manifest.json"
    write_json(path, manifest)
    pointer = {"schema_version": "vis-diagnostics-pointer-1.0.0", "status": "verified", "run_id": "fixture-v1",
               "manifest_path": path.relative_to(root).as_posix(), "manifest_sha256": digest(path)}
    write_json(root / DEFAULT_ENTRY, pointer)
    return path


class VisReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manifest = fixture(self.root)

    def reader(self, **kwargs):
        return VisData(root=self.root, **kwargs)

    def test_context_lazy_loading_and_unselected_corruption(self):
        unused = self.manifest.parent / "contexts/forecast-synthetic/frames.nc"
        unused.write_bytes(b"corrupt unselected context")
        from src.member_c import vis_reader
        with patch.object(vis_reader, "_bytes", wraps=vis_reader._bytes) as read:
            data = self.reader()
            self.assertEqual(len(data.contexts()), 2)
            self.assertEqual(data._loaded, {})
            self.assertEqual(data.context("history-synthetic")["context_id"], "history-synthetic")
            self.assertEqual(set(data._loaded), {"history-synthetic"})
            self.assertFalse(any("forecast-synthetic" in str(call.args[0]) for call in read.call_args_list))
        with self.assertRaises(VisReadError):
            data.context("forecast-synthetic")

    def test_point_reads_published_values_and_no_wave_without_resampling(self):
        p = self.reader().point("forecast-synthetic", 0, 0)
        self.assertEqual(p["sample_coordinates"], {"latitude": 34., "longitude": 118.})
        self.assertEqual([r["u10_speed"] for r in p["series"]], [0., 4., 8.])
        self.assertEqual([r["hs"] for r in p["series"]], [None]*3)
        self.assertEqual([r["compound_state"] for r in p["series"]], [0]*3)
        self.assertEqual(p["statistics"]["wind"]["maximum"], 987.)
        self.assertEqual(p["regional_event_ids_by_time"], [[], [], []])
        self.assertEqual([r["lead_hours"] for r in p["series"]], [0, 3, 6])
        self.assertEqual(p["series"][0]["init_time"], "2026-11-02T00:00:00Z")
        json.dumps(p, allow_nan=False)

    def test_membership_keeps_all_published_event_ids(self):
        point = self.reader().point("history-synthetic", 1, 1)
        self.assertEqual(point["regional_event_ids_by_time"], [[], ["formal-A", "formal-B"], []])

    def test_frame_geometry_uses_exact_time(self):
        data = self.reader()
        self.assertEqual(data.frame("history-synthetic", 0)["current_track"]["features"], [])
        frame = data.frame("history-synthetic", 1)
        self.assertEqual(frame["valid_time_utc"], "2026-11-02T03:00:00Z")
        self.assertEqual(len(frame["current_track"]["features"]), 1)
        self.assertEqual(len(frame["current_geometry"]["features"]), 1)

    def test_returned_copies_and_memory_snapshot_remain_isolated(self):
        data = self.reader()
        p = data.point("history-synthetic", 1, 1)
        p["statistics"]["wind"]["maximum"] = -1
        p["series"][0]["hs"] = -1
        frame = data.frame("history-synthetic", 0)
        frame["fields"].hs.values[:] = -1
        data.context("history-synthetic")["spatial_domain"]["bounds"][0] = -1
        data.regional("history-synthetic")[0]["published_marker"] = -1
        data.summary("history-synthetic")["domain"]["wind_peak"]["value"] = -1
        scientific = self.manifest.parent / "contexts/history-synthetic/frames.nc"
        scientific.write_bytes(b"changed disk copy after successful snapshot")
        p2 = data.point("history-synthetic", 1, 1)
        self.assertEqual(p2["statistics"]["wind"]["maximum"], 987.)
        self.assertEqual(p2["series"][0]["hs"], 2.)
        self.assertEqual(data.regional("history-synthetic")[0]["published_marker"], 500)
        self.assertEqual(data.summary("history-synthetic")["domain"]["wind_peak"]["value"], 321.)
        self.assertEqual(data.context("history-synthetic")["spatial_domain"]["bounds"][0], 117.75)
        with self.assertRaises(VisReadError):
            self.reader().context("history-synthetic")

    def test_nearest_original_grid_ties_boundaries_and_outside(self):
        data = self.reader()
        tie = data.select_point("history-synthetic", 118.25, 33.75)
        self.assertEqual((tie["grid_latitude_index"], tie["grid_longitude_index"]), (0, 0))
        self.assertGreater(tie["selection_distance_km"], 0)
        exact = data.select_point("history-synthetic", 118., 34.)
        self.assertEqual(exact["selection_distance_km"], 0)
        self.assertEqual(data.select_point("history-synthetic", 117.75, 34.25)["status"], "selected")
        outside = data.select_point("history-synthetic", 117.749, 34.)
        self.assertEqual(outside["status"], "out_of_domain")
        self.assertIsNone(outside["grid_latitude_index"])
        self.assertIsNone(outside["sample_coordinates"])

    def test_expected_hash_and_pointer_identity(self):
        with self.assertRaises(VisReadError):
            self.reader(expected_manifest_sha256="0"*64)
        pointer_path = self.root / DEFAULT_ENTRY
        pointer = json.loads(pointer_path.read_text())
        pointer["run_id"] = "other-release"
        write_json(pointer_path, pointer)
        with self.assertRaises(VisReadError):
            self.reader()
        direct = self.reader(entry=self.manifest, expected_manifest_sha256=digest(self.manifest))
        self.assertEqual(direct.run_id, "fixture-v1")

    def test_manifest_change_rejected_but_latest_change_does_not_retarget(self):
        data = self.reader()
        pointer = self.root / DEFAULT_ENTRY
        write_json(pointer, {"status": "changed future pointer"})
        self.assertEqual(data.contexts()[0]["case_id"], "synthetic")
        self.manifest.write_bytes(self.manifest.read_bytes()+b" ")
        with self.assertRaises(VisReadError):
            data.contexts()

    def test_missing_or_changed_selected_file_rejected(self):
        scientific = self.manifest.parent / "contexts/history-synthetic/summary.json"
        scientific.unlink()
        with self.assertRaises(VisReadError):
            self.reader().context("history-synthetic")

    def test_path_traversal_and_outside_entry_rejected(self):
        manifest = json.loads(self.manifest.read_text())
        manifest["files"]["../outside.json"] = "0"*64
        write_json(self.manifest, manifest)
        with self.assertRaises(VisReadError):
            self.reader(entry=self.manifest)
        with self.assertRaises(VisReadError):
            self.reader(entry=self.root.parent / "outside.json")

    def test_membership_remains_lazy_and_uses_verified_snapshot(self):
        data = self.reader()
        data.context('history-synthetic')
        member = data._loaded['history-synthetic']['membership'].member
        self.assertFalse(member.variable._in_memory)
        source = self.manifest.parent / 'contexts/history-synthetic/membership.nc'
        source.write_bytes(b'changed after verified snapshot')
        point = data.point('history-synthetic', 1, 1)
        self.assertTrue(point['series'][1]['regional_event_ids'])
        self.assertFalse(member.variable._in_memory)

    def test_invalid_selection_never_wraps_or_silently_clamps(self):
        data = self.reader()
        for y, x in [(-1, 0), (2, 0), (True, 0), (0, 1.2)]:
            with self.assertRaises(VisReadError):
                data.point("history-synthetic", y, x)
        for index in (-1, 3, True, 1.5):
            with self.assertRaises(VisReadError):
                data.frame("history-synthetic", index)
        for lon, lat in [(np.nan, 34), (118, np.inf), (True, 34)]:
            with self.assertRaises(VisReadError):
                data.select_point("history-synthetic", lon, lat)
        with self.assertRaises(VisReadError):
            data.context("../history-synthetic")


if __name__ == "__main__":
    unittest.main()
