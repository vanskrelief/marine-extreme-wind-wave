"""Add immutable same-cell, same-month empirical peak percentiles for v2 events."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .run_member_b import ROOT
from .threshold_modes import sha256


CATALOG = ROOT / "outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json"
OUTPUT = ROOT / "outputs/member_B_stage2_v2/peak_percentiles_v1/events.json"
BASE = ROOT / "data/processed/era5/climatology_2001_2020/baselines"


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    catalog = read(CATALOG)
    cases = {c["case_id"]: c for c in catalog["cases"]}
    queries = []
    for event in catalog["events"]:
        case = cases[event["canonical_case_id"]]
        folder = ROOT / case["run_directory"]
        if sha256(folder / "manifest.json") != case["run_manifest_sha256"]:
            raise ValueError("Canonical B run changed")
        matches = [e for e in read(folder / "region/events.json") if e["event_id"] == event["canonical_source_event_id"]]
        if len(matches) != 1:
            raise ValueError("Catalog event source not unique")
        source = matches[0]
        for kind, variable in (("wind", "u10_speed"), ("wave", "hs")):
            value = float(source[f"{kind}_peak"])
            if value != event[f"{kind}_peak"]:
                raise ValueError("Catalog peak differs from source")
            queries.append({"catalog_id": event["catalog_id"], "kind": kind, "variable": variable,
                            "value": value, "latitude": float(source[f"{kind}_peak_lat"]),
                            "longitude": float(source[f"{kind}_peak_lon"]),
                            "time_utc": source[f"{kind}_peak_time_utc"],
                            "month": pd.Timestamp(source[f"{kind}_peak_time_utc"]).month,
                            "count": 0, "less_equal": 0})
    baseline_refs = []
    for month in sorted({q["month"] for q in queries}):
        baseline_id = f"era5clim-2001_2020-3h-0p5-calendar_month-m{month:02d}-v1-r01"
        folder = BASE / baseline_id
        manifest_path, threshold_path = folder / "manifest.json", folder / "thresholds.nc"
        manifest = read(manifest_path)
        if (manifest["status"] != "published" or manifest["baseline_id"] != baseline_id or
                manifest["covered_months"] != [month] or sha256(threshold_path) != manifest["thresholds_sha256"]):
            raise ValueError(f"Published month baseline invalid: {month}")
        entries = manifest["yearly_sources_and_samples"]
        if [e["year"] for e in entries] != list(range(2001, 2021)):
            raise ValueError("Published month baseline lacks a year")
        month_queries = [q for q in queries if q["month"] == month]
        with xr.open_dataset(threshold_path, engine="h5netcdf") as opened:
            baseline = opened.load()
        for q in month_queries:
            if q["latitude"] not in baseline.latitude.values or q["longitude"] not in baseline.longitude.values:
                raise ValueError("Peak cell outside baseline grid")
        for entry in entries:
            path = ROOT / entry["standardized"]["path"]
            if sha256(path) != entry["standardized"]["sha256"]:
                raise ValueError(f"Historical sample changed: {path}")
            with xr.open_dataset(path, engine="h5netcdf") as opened:
                if opened.attrs["year"] != entry["year"] or opened.attrs["month"] != month:
                    raise ValueError("Historical sample year/month mismatch")
                for q in month_queries:
                    samples = opened[q["variable"]].sel(latitude=q["latitude"], longitude=q["longitude"]).values
                    valid = samples[np.isfinite(samples)]
                    q["count"] += int(valid.size)
                    q["less_equal"] += int(np.count_nonzero(valid <= q["value"]))
        for q in month_queries:
            key = "wind_sample_count" if q["kind"] == "wind" else "hs_sample_count"
            expected = int(baseline[key].sel(month=month, latitude=q["latitude"], longitude=q["longitude"]).item())
            if q["count"] != expected:
                raise ValueError("Peak sample count differs from baseline")
        baseline_refs.append({"month": month, "baseline_id": baseline_id,
                              "manifest": manifest_path.relative_to(ROOT).as_posix(),
                              "manifest_sha256": sha256(manifest_path),
                              "threshold_sha256": sha256(threshold_path)})
    by_event = {}
    for q in queries:
        payload = {key: q[key] for key in ("variable", "value", "latitude", "longitude", "time_utc", "month")}
        payload.update({"baseline_id": next(r["baseline_id"] for r in baseline_refs if r["month"] == q["month"]),
                        "sample_count": q["count"], "count_less_or_equal": q["less_equal"],
                        "empirical_percentile": 100*q["less_equal"]/q["count"] if q["count"] else None,
                        "query_status": "ok" if q["count"] else "no_valid_historical_samples"})
        by_event.setdefault(q["catalog_id"], {})[q["kind"]] = payload
    result = {"status": "complete", "version": "peak-percentile-v2.0",
              "definition": "100 * count(valid same-cell same-month samples <= event peak) / valid sample count",
              "period": "2001-2020 all weather 3-hour UTC", "catalog_sha256": sha256(CATALOG),
              "builder_sha256": sha256(Path(__file__)), "baseline_references": baseline_refs,
              "event_count": len(by_event), "events": by_event}
    if len(by_event) != len(catalog["events"]) or any(set(p) != {"wind", "wave"} for p in by_event.values()):
        raise ValueError("Peak percentile event coverage incomplete")
    if OUTPUT.exists():
        if read(OUTPUT) != result:
            raise ValueError("Published peak percentile sidecar differs; use a new version")
    else:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return result


if __name__ == "__main__":
    print(f"Enriched {main()['event_count']} v2 events")
