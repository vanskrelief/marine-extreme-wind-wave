"""Verify and archive the EDH source for the October 2017 wave-data gap."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

import aiohttp
from numcodecs import blosc
import numpy as np
import xarray as xr
import zarr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.download_expanded_era5_edh import STORES, access_key, native_subset
from scripts.edh_cache_integrity import install_decode_guard
from scripts.polar_g1_g2_domain import BASELINE
from src.member_a.trial_download_climatology import sha256

TARGET = ROOT / "data/raw/era5/repairs/edh_swh_201710_s30_s60_e330_e359p5/v1"
SOUTH_ATLANTIC = ROOT / "data/raw/era5/expanded_climatology/s60_n00_w080_e020/v1/2017/10/wave"
G3 = ROOT / "data/ERA5_EDH_POLAR_2001-2020_ON_G3"
G3_WAVE = "files/era5_polar_G3_S_201710_wave.nc"
SOURCE_URL = STORES["wave"]
SELECTOR = {"latitude": slice(-30.0, -60.0), "longitude": slice(330.0, 359.5)}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def reference(path, expected=None):
    actual = sha256(path)
    require(expected is None or actual == expected, f"SHA-256 mismatch for {path}")
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": actual}


def reread_source():
    blosc.set_nthreads(1)
    zarr.config.set({"async.concurrency": 4, "threading.max_workers": 2})
    install_decode_guard()
    options = {"client_kwargs": {
        "trust_env": True,
        "auth": aiohttp.BasicAuth("edh", access_key()),
        "timeout": aiohttp.ClientTimeout(total=120, connect=25, sock_read=65),
    }}
    try:
        with xr.open_dataset(SOURCE_URL, engine="zarr", chunks={}, zarr_format=3,
                             storage_options=options) as remote:
            return native_subset(remote, 2017, 10, "wave", west=329.5, east=359.5,
                                 north=-29.5, south=-90.0, workers=1)
    except Exception as exc:
        raise RuntimeError(f"EDH source read failed ({type(exc).__name__})") from None


def recover():
    if TARGET.exists():
        receipt = read_json(TARGET / "receipt.json")
        require(receipt["status"] == "verified" and receipt["source_url"] == SOURCE_URL
                and receipt["finite_count"] == 866_396, "Existing patch receipt differs")
        reference(TARGET / "source.nc", receipt["sha256"])
        return receipt

    old_path = SOUTH_ATLANTIC / "source.nc"
    old_receipt = read_json(SOUTH_ATLANTIC / "receipt.json")
    g3_manifest = read_json(G3 / "manifest.json")
    g3_metadata = next(row for row in g3_manifest["files"] if row["path"] == G3_WAVE)
    baseline_manifest = read_json(BASELINE / "manifest.json")
    require(old_receipt["source_url"] == g3_metadata["source_url"] == SOURCE_URL,
            "Wave inputs do not identify the same EDH source")
    old_ref = reference(old_path, old_receipt["sha256"])
    g3_path = G3 / G3_WAVE
    g3_ref = reference(g3_path, g3_metadata["sha256"])
    active_record = baseline_manifest["monthly"]["2017-10"]["cube"]
    active_path = ROOT / active_record["path"]
    active_ref = reference(active_path, active_record["sha256"])

    source = reread_source()
    patch = source.sel(**SELECTOR).drop_encoding()
    values = patch.swh.values
    available = np.isfinite(values)
    require(values.shape == (248, 61, 60) and int(available.sum()) == 866_396,
            "EDH source support differs from the independent gap verification")
    with xr.open_dataset(old_path, engine="h5netcdf") as old:
        archived = old.swh.sel(**SELECTOR)
        np.testing.assert_array_equal(archived.valid_time, patch.valid_time)
        require(np.isnan(archived.values).all(), "Archived gap contains values")
        north_side = {"latitude": -29.5, "longitude": SELECTOR["longitude"]}
        west_side = {"latitude": SELECTOR["latitude"], "longitude": 329.5}
        for boundary in (north_side, west_side):
            np.testing.assert_array_equal(old.swh.sel(**boundary), source.swh.sel(**boundary))
    with xr.open_dataset(active_path, engine="h5netcdf") as active:
        archived = active.hs.sel(**SELECTOR)
        np.testing.assert_array_equal(archived.valid_time, patch.valid_time)
        require(np.isnan(archived.values).all() and not active.wave_valid.sel(**SELECTOR).values.any()
                and active.domain_covered.sel(**SELECTOR).values.all(),
                "The published G1/G2 baseline does not contain the expected wave gap")
    with xr.open_dataset(g3_path, engine="h5netcdf") as polar:
        verified = polar.swh.sel(longitude=SELECTOR["longitude"])
        fresh = source.swh.sel(longitude=SELECTOR["longitude"], latitude=slice(-60.0, -90.0))
        for coordinate in ("valid_time", "latitude", "longitude"):
            np.testing.assert_array_equal(verified[coordinate], fresh[coordinate])
        np.testing.assert_array_equal(verified.values, fresh.values)

    patch.attrs.update(repair_target="2017-10 South Atlantic wave gap", year=2017, month=10)
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    stage = TARGET.with_name(f".{TARGET.name}-{uuid4().hex}.part")
    stage.mkdir()
    candidate = stage / "source.nc"
    receipt_path = stage / "receipt.json"
    try:
        patch.to_netcdf(candidate, engine="h5netcdf", encoding={"swh": {"zlib": True, "complevel": 2}})
        with xr.open_dataset(candidate, engine="h5netcdf") as saved:
            xr.testing.assert_identical(saved.load(), patch)
        receipt = {
            "status": "verified",
            "verified_at_utc": datetime.now(timezone.utc).isoformat(),
            "source_url": SOURCE_URL,
            "path": (TARGET / "source.nc").relative_to(ROOT).as_posix(),
            "sha256": sha256(candidate),
            "shape": list(values.shape),
            "finite_count": int(available.sum()),
            "source_missing_count": int((~available).sum()),
            "cells_with_finite_values": int(available.any(axis=0).sum()),
            "legacy_input": old_ref,
            "active_g1_g2_input": active_ref,
            "g3_input": g3_ref,
            "validation": {
                "gap_originally_all_missing": True,
                "adjacent_north_and_west_values_and_missingness_equal": True,
                "g3_south_cap_overlap_values_and_missingness_equal": True,
                "netcdf_roundtrip_identical": True,
            },
        }
        receipt_path.write_text(json.dumps(receipt, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        stage.rename(TARGET)
    finally:
        if stage.is_dir():
            candidate.unlink(missing_ok=True)
            receipt_path.unlink(missing_ok=True)
            stage.rmdir()
    return receipt


if __name__ == "__main__":
    result = recover()
    print(json.dumps({key: result[key] for key in ("status", "path", "sha256", "finite_count")}), flush=True)
