"""Query an arbitrary wind-speed or wave-height value against a real monthly sample archive.

The empirical percentile is 100 * count(valid historical samples <= value) / n.
Only the published July and September 2001–2020 baselines are supported.
"""

from __future__ import annotations

import json

import numpy as np
import xarray as xr

from .trial_download_climatology import ROOT, sha256


BASELINE_IDS = {
    7: "era5clim-2001_2020-3h-0p5-calendar_month-m07-v1-r01",
    9: "era5clim-2001_2020-3h-0p5-calendar_month-m09-v1-r01",
}
BASE = ROOT / "data/processed/era5/climatology_2001_2020/baselines"


def empirical_percentile(month: int, latitude: float, longitude: float,
                         value: float, variable: str = "u10_speed") -> dict:
    """Return the exact-grid empirical percentile for a finite peak value."""
    if month not in BASELINE_IDS:
        raise ValueError("Only published July (7) and September (9) baselines are available")
    if variable not in ("u10_speed", "hs") or not np.isfinite(value):
        raise ValueError("variable must be u10_speed/hs and value must be finite")
    published = BASE / BASELINE_IDS[month]
    manifest = json.loads((published / "manifest.json").read_text(encoding="utf-8"))
    if (manifest.get("status") != "published" or manifest.get("baseline_id") != BASELINE_IDS[month]
            or manifest.get("covered_months") != [month]):
        raise ValueError("Published baseline manifest does not match the requested month")
    threshold = published / "thresholds.nc"
    if sha256(threshold) != manifest["thresholds_sha256"]:
        raise ValueError("Published threshold hash differs from its manifest")
    with xr.open_dataset(threshold, engine="h5netcdf") as baseline:
        if not (latitude in baseline.latitude.values and longitude in baseline.longitude.values):
            raise ValueError("Requested point is not on the published 0.5 degree grid")
    entries = manifest["yearly_sources_and_samples"]
    if [entry["year"] for entry in entries] != list(range(2001, 2021)):
        raise ValueError("Historical archive does not contain exactly 2001–2020")
    arrays = []
    for entry in entries:
        path = ROOT / entry["standardized"]["path"]
        if sha256(path) != entry["standardized"]["sha256"]:
            raise ValueError(f"Historical sample hash mismatch: {path}")
        with xr.open_dataset(path, engine="h5netcdf") as samples:
            if int(samples.attrs["year"]) != entry["year"] or int(samples.attrs["month"]) != month:
                raise ValueError(f"Historical sample year/month mismatch: {path}")
            series = samples[variable].sel(latitude=latitude, longitude=longitude).values
            arrays.append(series[np.isfinite(series)])
    pooled = np.concatenate(arrays)
    if pooled.size == 0:
        raise ValueError("No valid historical samples at this grid cell")
    below = int(np.count_nonzero(pooled <= value))
    return {"baseline_id": BASELINE_IDS[month], "month": month, "latitude": latitude,
            "longitude": longitude, "variable": variable, "value": value,
            "sample_count": int(pooled.size), "count_less_or_equal": below,
            "empirical_percentile": 100.0 * below / pooled.size,
            "definition": "100 * count(sample <= value) / valid_sample_count"}
