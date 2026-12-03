"""Recover the 2002-10 v10 export from an independently re-read EDH source chunk."""

from pathlib import Path
import json
import sys

import numpy as np
from numcodecs import Blosc
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.download_southwest_pacific_era5_edh import ARCHIVE, AUDIT, PLAN, planned_tasks, quarantine, write
from scripts.verify_southwest_pacific_era5 import verify
from src.member_a.download_expanded_climatology import require, run_lock
from src.member_a.download_p4_02_boundary import now
from src.member_a.trial_download_climatology import sha256


def recover():
    task = next(t for t in planned_tasks() if t["task_id"] == "200210-wind")
    damaged = (ROOT / task["target_path"]).with_suffix(".part")
    candidate = damaged.with_name("source.recovered.part")
    evidence = AUDIT / "remote_chunk_recovery"
    binary = evidence / "v10_c_509_6_8.bin"
    metadata = json.loads((evidence / "v10_c_509_6_8.metadata.json").read_text(encoding="utf-8"))
    require(metadata["source_url"] ==
            "https://data.earthdatahub.destine.eu/era5/era5-single-levels-atmosphere-v0.zarr/v10/c/509/6/8",
            "Unexpected recovery source")
    require(metadata["http_status"] == 200 and sha256(binary) == metadata["sha256"],
            "Recovery chunk hash or source status differs")
    require(metadata["chunk_shape"] == [1080, 60, 60] and
            metadata["chunk_global_origin_indices"] == [549720, 360, 480] and
            metadata["global_time_index_equals_hours_since_epoch"], "Unexpected source chunk coordinates")
    values = np.frombuffer(Blosc().decode(binary.read_bytes()), dtype="<f4").reshape(1080, 60, 60)
    indices = np.asarray(metadata["selected_chunk_time_indices"])
    exact = values[indices]
    require(exact.shape == (248, 60, 60) and np.isfinite(exact).all(), "Incomplete re-read source chunk")
    latitude = 90. - .25 * np.arange(360, 420)
    longitude = .25 * np.arange(480, 540)
    source_times = np.datetime64("1940-01-01T00:00:00", "ns") + (
        indices + 549720).astype("timedelta64[h]")
    with run_lock(ARCHIVE):
        damaged_hash = sha256(damaged)
        with xr.open_dataset(damaged, engine="h5netcdf") as source:
            restored = source.load().drop_encoding()
        np.testing.assert_array_equal(restored.valid_time.values, source_times)
        selector = {"latitude": latitude, "longitude": longitude}
        affected = restored.v10.sel(**selector).values
        require(np.isnan(affected).all() and np.isnan(restored.v10.values).sum() == exact.size,
                "Damaged export does not have the expected single missing source block")
        original_u10 = restored.u10.values.copy()
        original_v10 = restored.v10.values.copy()
        restored.v10.loc[selector] = exact
        np.testing.assert_array_equal(restored.u10.values, original_u10)
        good = np.isfinite(original_v10)
        np.testing.assert_array_equal(restored.v10.values[good], original_v10[good])
        restored.attrs.update(
            exact_source_chunk_reread_url=metadata["source_url"],
            exact_source_chunk_reread_sha256=metadata["sha256"],
            exact_source_chunk_reread_at_utc=metadata["fetched_utc"],
            recovery_method="Exact time/latitude/longitude selection from the same EDH compressed source chunk; no interpolation",
        )
        restored.to_netcdf(candidate, engine="h5netcdf", encoding={
            name: {"zlib": True, "complevel": 2} for name in ("u10", "v10")})
        validation = verify(candidate, 2002, 10, "wind")
        with xr.open_dataset(candidate, engine="h5netcdf") as saved:
            xr.testing.assert_identical(restored, saved.load())
        record = quarantine(damaged, task,
                            ValueError("Original export had a missing v10 block; exact remote source chunk re-read is complete"),
                            sha256(PLAN))
        candidate.replace(damaged)
        report = {"status": "recovered_and_verified", "recovered_at_utc": now(),
                  "task_id": task["task_id"], "damaged_export_sha256": damaged_hash,
                  "original_quarantine": record, "recovered_partial_path": damaged.relative_to(ROOT).as_posix(),
                  "recovered_sha256": sha256(damaged), "source_chunk_metadata": metadata,
                  "changed_values": int(exact.size), "existing_finite_values_unchanged": True,
                  "interpolation_or_zero_fill": False, "validation": validation}
        write(AUDIT / "200210_wind_recovery.json", report)
        print(json.dumps({"status": report["status"], "path": report["recovered_partial_path"],
                          "changed_values": report["changed_values"],
                          "v10_missing_after": validation["variables"]["v10"]["missing_count"],
                          "equator_v10_max_difference": validation["seam"]["v10"]["max_absolute_difference"]}))


if __name__ == "__main__":
    recover()
