"""Availability must follow recorded evidence, never archive file mtimes."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.member_a import archive_forecast
from src.member_a.forecast_availability import inspect_availability, sha256, time_utc


class ForecastAvailabilityTest(unittest.TestCase):
    def test_new_index_fetch_records_first_seen_without_network(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = {"param": "swh", "levtype": "sfc", "type": "fc", "step": "0",
                      "date": "20260930", "time": "0000", "_offset": 0, "_length": 4}
            index = SimpleNamespace(content=(json.dumps(source) + "\n").encode())
            raw = SimpleNamespace(content=b"GRIB", status_code=206,
                                  headers={"Content-Range": "bytes 0-3/4"})
            with (patch.object(archive_forecast, "ROOT", root),
                  patch.object(archive_forecast, "BASE", root / "data/forecast/ecmwf_ifs"),
                  patch.object(archive_forecast, "fetch", side_effect=[index, raw]),
                  patch.object(archive_forecast, "decode", return_value=None)):
                records = archive_forecast.download("2026093000", 0, "wave")
            self.assertEqual(len(records), 1)
            sidecar = root / "data/forecast/ecmwf_ifs/2026093000/raw/000h-wave.seen.json"
            self.assertTrue(sidecar.is_file())
            seen = json.loads(sidecar.read_text())
            self.assertIsNotNone(time_utc(seen["first_seen_utc"]))

    def test_new_cycle_and_legacy_unknown_times(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "data/forecast/ecmwf_ifs/2026093000"
            raw = folder / "raw"
            raw.mkdir(parents=True)
            meta = raw / "000h-10u.json"
            meta.write_text(json.dumps({"sha256": "fieldhash", "acquired_utc": "2026-09-30T08:02:00Z"}))
            index = raw / "000h-oper.index"
            index.write_bytes(b"index")
            seen = raw / "000h-oper.seen.json"
            seen.write_text(json.dumps({"first_seen_utc": "2026-09-30T08:00:00Z", "index_sha256": sha256(index)}))
            manifest = folder / "manifest.json"
            manifest.write_text(json.dumps({"verification": {"verified_utc": "2026-09-30T08:04:00Z"}}))
            cycle = {"cycle_id": "2026093000", "manifest_path": manifest.relative_to(root).as_posix(),
                     "manifest_sha256": sha256(manifest), "cube_sha256": "cubehash", "status": "complete",
                     "field_count_required": 1,
                     "source_fields": [{"path": "data/forecast/ecmwf_ifs/2026093000/raw/000h-10u.grib2",
                                        "sha256": "fieldhash", "param": "10u", "lead_hours": 0}]}
            ready = folder / "ready.json"
            ready.write_text(json.dumps({"ready_utc": "2026-09-30T08:05:00Z",
                                         "manifest_sha256": cycle["manifest_sha256"], "cube_sha256": "cubehash"}))
            found = inspect_availability(root, cycle, [])
            self.assertIsNone(found["provider_published_at"])
            self.assertEqual(found["first_seen_at"], "2026-09-30T08:00:00.000000Z")
            self.assertEqual(found["download_completed_at"], "2026-09-30T08:02:00.000000Z")
            self.assertEqual(found["verified_at"], "2026-09-30T08:04:00.000000Z")
            self.assertEqual(found["ready_at"], "2026-09-30T08:05:00.000000Z")

            seen.unlink()
            ready.unlink()
            manifest.write_text("{}")
            cycle["manifest_sha256"] = sha256(manifest)
            legacy = inspect_availability(root, cycle, [])
            self.assertIsNone(legacy["first_seen_at"])
            self.assertIsNone(legacy["verified_at"])
            self.assertIsNone(legacy["ready_at"])
            self.assertEqual(legacy["download_completed_at"], "2026-09-30T08:02:00.000000Z")


if __name__ == "__main__":
    unittest.main()
