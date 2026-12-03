"""Download and verify an EDH North Pacific extension for the wind-wave system."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from pathlib import Path
import sys
import time

import aiohttp
import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.download_expanded_era5_edh import STORES, access_key, native_subset, open_store
from src.member_a.download_expanded_climatology import DIMS, VARIABLES, require, run_lock
from src.member_a.download_p4_02_boundary import now, read, write
from src.member_a.trial_download_climatology import check_grid, check_times, sha256


ARCHIVE = ROOT / "data/raw/era5/expanded_climatology"
CACHE = ROOT / "outputs/member_A_north_pacific_era5_edh/zarr_cache"
DOMAINS = {
    "n00_n60_e180_e220": (180., 220., "n00_n60_e100_e180", ((2002, 10), (2002, 11))),
    "n00_n60_e220_e280": (220., 280., "n00_n60_e180_e220", ((2015, 10),)),
}


def month_path(root, year, month, kind):
    return root / str(year) / f"{month:02d}" / kind / "source.nc"


def verify(path, year, month, kind, *, west, east, west_path):
    spacing = 0.25 if kind == "wind" else 0.5
    lat = np.arange(60.0, -0.01, -spacing)
    lon = np.arange(west, east + spacing / 2, spacing)
    seam = {}
    with xr.open_dataset(path) as target, xr.open_dataset(west_path) as previous:
        times = check_times(target, year, month, kind)
        check_times(previous, year, month, f"west {kind}")
        check_grid(target, lat, lon, kind)
        previous = previous.assign_coords(longitude=previous.longitude.values % 360)
        for name, (param, units) in VARIABLES[kind].items():
            field = target[name]
            require(field.dims == DIMS and field.dtype == np.float32, f"{name}: unexpected dimensions or dtype")
            require(field.attrs.get("units") in units and field.attrs.get("GRIB_paramId") == param,
                    f"{name}: unexpected units or parameter")
            values = field.values
            require(np.isfinite(values).any() and not np.isinf(values).any(), f"{name}: invalid data")
            if kind == "wave":
                require(not (values < 0).any(), "Wave height contains a negative value")
            a = previous[name].sel(latitude=lat, longitude=west).transpose("valid_time", "latitude").values
            b = field.sel(longitude=west).values
            valid_a, valid_b = np.isfinite(a), np.isfinite(b)
            common = valid_a & valid_b
            delta = np.abs(a[common].astype(np.float64) - b[common])
            seam[name] = {"values_checked": int(a.size), "paired_finite": int(common.sum()),
                          "missing_mismatches": int((valid_a != valid_b).sum()),
                          "max_absolute_difference": float(delta.max()) if delta.size else None}
            require(delta.size > 0, f"{name}: no paired data on seam")
            if west == 220.:
                require(seam[name]["missing_mismatches"] == 0, f"{name}: missing mask differs on 220°E seam")
    return {"times": times, "grid_shape": [len(lat), len(lon)], "seam": seam,
            "west_overlap_source": west_path.relative_to(ROOT).as_posix(),
            "shared_column_owner": "west"}


def export(source, path, year, month, kind, *, west, east):
    for attempt in range(1, 4):
        try:
            subset = native_subset(source, year, month, kind, west=west, east=east)
            subset.attrs["edh_zarr_encoding"] = repr({
                name: {key: source[name].encoding[key] for key in ("compressor", "compressors", "filters", "chunks")
                       if key in source[name].encoding} for name in VARIABLES[kind]
            })
            encoding = {name: {"zlib": True, "complevel": 2} for name in VARIABLES[kind]}
            subset.to_netcdf(path, engine="h5netcdf", encoding=encoding)
            return
        except (aiohttp.ClientError, OSError, TimeoutError) as exc:
            status = getattr(exc, "status", None)
            if attempt == 3 or status in (401, 403, 404, 429):
                raise
            print(f"  transient {type(exc).__name__} (HTTP {status}); retry {attempt + 1}/3", flush=True)
            time.sleep(5 * attempt)


def run(pilot_only, domain="n00_n60_e180_e220"):
    west, east, previous_domain, pilot_months = DOMAINS[domain]
    target = ARCHIVE / domain / "v1"
    previous = ARCHIVE / previous_domain / "v1"
    months = list(pilot_months)
    if not pilot_only:
        months.extend((year, month) for year in range(2001, 2021) for month in (10, 11)
                      if (year, month) not in pilot_months)
    total = 2 * len(months)
    with run_lock(target), ExitStack() as scope:
        sources = {}
        rows = []
        for year, month in months:
            for kind in ("wind", "wave"):
                path = month_path(target, year, month, kind)
                receipt = path.with_name("receipt.json")
                print(f"[{len(rows) + 1}/{total}] {year}-{month:02d} {kind}", flush=True)
                if path.is_file() and receipt.is_file():
                    row = read(receipt)
                    require(row["sha256"] == sha256(path), f"Hash changed: {path}")
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if not path.is_file():
                        if kind not in sources:
                            sources[kind] = scope.enter_context(open_store(kind, access_key(), cache=CACHE / kind))
                        staged = path.with_suffix(".part")
                        export(sources[kind], staged, year, month, kind, west=west, east=east)
                    else:
                        staged = path
                    validation = verify(staged, year, month, kind, west=west, east=east,
                                        west_path=month_path(previous, year, month, kind))
                    row = {"year": year, "month": month, "kind": kind, "source_type": "EDH_export",
                           "source_url": STORES[kind], "bounds_nwse": [60, west, 0, east],
                           "path": path.relative_to(ROOT).as_posix(), "bytes": staged.stat().st_size,
                           "sha256": sha256(staged), "verified_at_utc": now(), "validation": validation}
                    if staged != path:
                        staged.replace(path)
                    write(receipt, row)
                rows.append(row)
                print(f"  verified {row['bytes']:,} bytes; seam {row['validation']['seam']}", flush=True)
            if (year, month) == pilot_months[-1]:
                write(target / "pilot_manifest.json", {"domain_id": domain, "files": rows.copy()})
                print("Pilot verified", flush=True)
        if not pilot_only:
            write(target / "download_manifest.json", {"domain_id": domain, "files": rows})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--domain", choices=DOMAINS, default="n00_n60_e180_e220")
    parser.add_argument("--pilot-only", action="store_true")
    args = parser.parse_args()
    try:
        run(args.pilot_only, args.domain)
    except ValueError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"EDH download stopped: {type(exc).__name__} (HTTP {getattr(exc, 'status', None)})")
