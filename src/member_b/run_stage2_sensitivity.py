"""Isolated development-set sensitivity experiments; never publish into frozen B runs."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile

import numpy as np
import pandas as pd
import xarray as xr

from .build_event_catalog import event_cells, group_candidates, canonical_candidate
from .identify_events import distance, run as identify
from .run_member_b import ROOT, verify_run
from .threshold_modes import sha256


DELIVERY = ROOT / "data/processed/era5/candidate_cases/stage2_v2/delivery_catalog_v2.json"
INDEX = ROOT / "outputs/member_B_stage2_v2/run_index.json"
P90_ROOT = ROOT / "outputs/member_B_stage2_v2/sensitivity_v1/p90_baseline"
OUT = ROOT / "outputs/member_B_stage2_v2/sensitivity_v1"
STD = ROOT / "data/processed/era5/climatology_2001_2020/standardized"


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def publish(path: Path, obj):
    if path.exists():
        if read(path) != obj:
            raise ValueError(f"Sensitivity result changed; publish a new version: {path}")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def p90_month(month: int) -> Path:
    target = P90_ROOT / f"m{month:02d}_p90.nc"
    meta = P90_ROOT / f"m{month:02d}_p90_manifest.json"
    if target.exists():
        if not meta.exists() or read(meta)["thresholds_sha256"] != sha256(target):
            raise ValueError(f"P90 sensitivity baseline changed: {month}")
        return target
    wind, wave, sources = [], [], []
    for year in range(2001, 2021):
        path = STD / f"{year}/{month:02d}/samples_{year}{month:02d}.nc"
        if not path.is_file():
            raise FileNotFoundError(path)
        with xr.open_dataset(path, engine="h5netcdf") as ds:
            if ds.attrs["year"] != year or ds.attrs["month"] != month:
                raise ValueError("Standardized month identity mismatch")
            wind.append(ds.u10_speed.values)
            wave.append(ds.hs.values)
            lat, lon = ds.latitude.values.copy(), ds.longitude.values.copy()
        sources.append({"path": path.relative_to(ROOT).as_posix(), "sha256": sha256(path)})
    wind = np.concatenate(wind, axis=0)
    wave = np.concatenate(wave, axis=0)
    with np.errstate(all="ignore"):
        wp90 = np.nanquantile(wind, .90, axis=0, method="linear")
        hp90 = np.nanquantile(wave, .90, axis=0, method="linear")
    base_id = f"era5clim-2001_2020-3h-0p5-calendar_month-m{month:02d}-v1-r01"
    base = ROOT / f"data/processed/era5/climatology_2001_2020/baselines/{base_id}/thresholds.nc"
    with xr.open_dataset(base, engine="h5netcdf") as ds:
        if not np.array_equal(ds.latitude.values, lat) or not np.array_equal(ds.longitude.values, lon):
            raise ValueError("P90 grid differs from published baseline")
        if not np.array_equal(np.isfinite(wind).sum(axis=0), ds.wind_sample_count.sel(month=month).values):
            raise ValueError("P90 wind sample count differs from published baseline")
        if not np.array_equal(np.isfinite(wave).sum(axis=0), ds.hs_sample_count.sel(month=month).values):
            raise ValueError("P90 wave sample count differs from published baseline")
        for low, high in ((wp90, ds.wind_threshold_ms.sel(month=month).values),
                          (hp90, ds.hs_threshold_m.sel(month=month).values)):
            if np.any(np.isfinite(low) & (low > high + 1e-6)):
                raise ValueError("P90 exceeds published P95")
    out = xr.Dataset({"wind_p90_ms": (("latitude", "longitude"), wp90, {"units": "m/s"}),
                      "hs_p90_m": (("latitude", "longitude"), hp90, {"units": "m"})},
                     coords={"latitude": lat, "longitude": lon},
                     attrs={"quantile": .90, "method": "linear", "month": month,
                            "period": "2001-2020 all-weather same-month 3-hour samples",
                            "source_baseline_sha256": sha256(base), "status": "sensitivity_only"})
    target.parent.mkdir(parents=True, exist_ok=True)
    out.to_netcdf(target, engine="h5netcdf")
    with xr.open_dataset(target, engine="h5netcdf") as reread:
        xr.testing.assert_equal(out, reread.load())
    publish(meta, {"status": "sensitivity_only", "month": month, "quantile": .90,
                   "thresholds_sha256": sha256(target), "published_p95_baseline_sha256": sha256(base),
                   "standardized_sources": sources})
    return target


def fields(case: dict, ds: xr.Dataset, quantile: int) -> xr.Dataset:
    with xr.open_dataset(ROOT / case["baseline_thresholds"], engine="h5netcdf") as opened:
        base = opened.load()
    if sha256(ROOT / case["baseline_thresholds"]) != case["baseline_sha256"]:
        raise ValueError("Published baseline hash mismatch")
    if not np.array_equal(base.latitude.values, ds.latitude.values) or not np.array_equal(base.longitude.values, ds.longitude.values):
        raise ValueError("Case/baseline grid mismatch")
    arr = {}
    for month in sorted(set(pd.DatetimeIndex(ds.valid_time.values).month)):
        if quantile == 90:
            with xr.open_dataset(p90_month(month), engine="h5netcdf") as opened:
                q = opened.load()
            w, h = q.wind_p90_ms.values, q.hs_p90_m.values
        else:
            keys = ("wind_threshold_ms", "hs_threshold_m") if quantile == 95 else ("wind_p99_ms", "hs_p99_m")
            w, h = (base[key].sel(month=month).values for key in keys)
        arr[month] = (w, h)
    times = pd.DatetimeIndex(ds.valid_time.values)
    ws = np.stack([arr[t.month][0] for t in times])
    hs = np.stack([arr[t.month][1] for t in times])
    if np.any((ds.joint_valid.values == 1) & (~np.isfinite(ws) | ~np.isfinite(hs))):
        raise ValueError("Sensitivity threshold missing at valid case cells")
    return xr.Dataset({"wind_threshold_ms": (ds.u10_speed.dims, ws),
                       "hs_threshold_m": (ds.hs.dims, hs)}, coords=ds.u10_speed.coords)


def event_candidates(case: dict, events: list[dict], mask: xr.Dataset, quantile: int, span: int):
    out = []
    for event in events:
        cells = event_cells(mask, event["event_id"])
        out.append({"case_id": case["case_id"], "source_event_id": event["event_id"],
                    "source_key": f"{case['case_id']}:{event['event_id']}",
                    "rule_version": event["rule_version"], "threshold_mode": f"sensitivity_p{quantile}_span{span}",
                    "baseline_id": f"{case['baseline_id']}:p{quantile}",
                    "start_utc": event["start_utc"], "sampled_span_hours": event["sampled_span_hours"],
                    "left_time_censored": event["left_time_censored"],
                    "right_time_censored": event["right_time_censored"],
                    "cells": cells, "event": event})
    return out


def summarize(events: list[dict]):
    peaks_w = [e["wind_peak"] for e in events]
    peaks_h = [e["wave_peak"] for e in events]
    areas = [e["maximum_instant_area_km2"] for e in events]
    return {"event_count": len(events),
            "wind_peak_max_ms": max(peaks_w, default=None),
            "wave_peak_max_m": max(peaks_h, default=None),
            "maximum_instant_area_max_km2": max(areas, default=None),
            "wind_peak_median_ms": float(np.median(peaks_w)) if peaks_w else None,
            "wave_peak_median_m": float(np.median(peaks_h)) if peaks_h else None,
            "maximum_instant_area_median_km2": float(np.median(areas)) if areas else None,
            "association_counts": {key: sum(e["association"] == key for e in events)
                                   for key in ("associated", "unknown", "insufficient_evidence")}}


def observed_fixes(track: pd.DataFrame, time: pd.Timestamp, lag_hours: int):
    low = time - pd.Timedelta(hours=lag_hours)
    return track.loc[(track.index >= low) & (track.index <= time) &
                     track.latitude.notna() & track.longitude.notna()]


def association_grid(case: dict, folder: Path, events: list[dict], track: pd.DataFrame) -> list[dict]:
    nodes = pd.read_csv(folder / "region/nodes.csv", encoding="utf-8-sig")
    edges = pd.read_csv(folder / "region/edges.csv", encoding="utf-8-sig")
    nodes = nodes.loc[nodes.event_id.notna()].copy()
    with xr.open_dataset(folder / "region/event_masks.nc", engine="h5netcdf") as opened:
        mask = opened.load()
    lat2, lon2 = np.meshgrid(mask.latitude.values, mask.longitude.values, indexing="ij")
    area = 6371.0088**2 * np.deg2rad(.5) * (np.sin(np.deg2rad(lat2+.25))-np.sin(np.deg2rad(lat2-.25)))
    parents = {int(n): [] for n in nodes.node_id}
    for _, edge in edges.iterrows():
        a, b = int(edge.source), int(edge.target)
        if a in parents and b in parents:
            parents[b].append(a)
    event_by_id = {e["event_id"]: e for e in events}
    output = []
    for radius in (500, 800, 1000):
        for lag in (0, 24, 48):
            status_by_node, lengths = {}, {}
            for _, node in nodes.sort_values("node_id").iterrows():
                number, t = int(node.node_id), int(node.t)
                time = pd.Timestamp(node.time_utc).tz_localize(None)
                fixes = observed_fixes(track, time, lag)
                cell_mask = mask.component_id.values[t] == number
                if not cell_mask.any():
                    raise ValueError("Retained node has no component cells")
                weights = area[cell_mask]
                fraction = None
                for _, fix in fixes.iterrows():
                    dist = distance(lat2[cell_mask], lon2[cell_mask], fix.latitude, fix.longitude)
                    current = float(weights[dist <= radius].sum() / weights.sum())
                    fraction = current if fraction is None else max(fraction, current)
                associated = fraction is not None and fraction >= .5
                status_by_node[number] = (fraction is not None, associated)
                lengths[number] = (1 + max((lengths[p] for p in parents[number]), default=0)) if associated else 0
                if radius == 800 and lag == 0:
                    if bool(node.track_known) != (fraction is not None) or bool(node.associated_node) != associated:
                        raise ValueError(f"Frozen node association not reproduced: {case['case_id']}:{number}")
            result_events = []
            for event_id, event in event_by_id.items():
                ids = nodes.loc[nodes.event_id == event_id, "node_id"].astype(int).tolist()
                if not ids:
                    raise ValueError("Event has no retained nodes")
                associated = max(lengths[n] for n in ids) >= 3
                status = "associated" if associated else ("unknown" if any(not status_by_node[n][0] for n in ids) else "insufficient_evidence")
                if radius == 800 and lag == 0 and status != event["association"]:
                    raise ValueError(f"Frozen event association not reproduced: {event_id}")
                result_events.append({"event_id": event_id, "association": status})
            output.append({"case_id": case["case_id"], "radius_km": radius,
                           "lag_hours": lag, "events": result_events})
    return output


def main():
    delivery, index = read(DELIVERY), read(INDEX)
    by_case = {c["case_id"]: c for c in delivery["cases"]}
    development = [c for c in index["cases"] if c["role"] == "development"]
    if len(development) != 6 or len(index["cases"]) != 10:
        raise ValueError("Frozen case split changed")
    for month in (7, 8, 9):
        p90_month(month)
    threshold_results = []
    base_association = []
    for quantile in (90, 95, 99):
        for span in (6, 12):
            all_candidates = []
            by_case_results = []
            for entry in development:
                case = by_case[entry["case_id"]]
                folder = ROOT / entry["run_directory"]
                manifest = verify_run(folder)
                cfg_path = (ROOT / "config/member_b_stage2" / f"{case['case_id']}_p95.json") if entry["source_version"] == "v1_reused" else ROOT / entry["config"]
                cfg = copy.deepcopy(read(cfg_path))
                cfg["minimum_sampled_span_hours"] = span
                with xr.open_dataset(ROOT / case["case_cube"], engine="h5netcdf") as opened:
                    ds = opened.load()
                field = fields(case, ds, quantile)
                track = pd.read_csv(ROOT / case["track_at_era5_times"], dtype={"storm_id": str})
                track.index = pd.to_datetime(track.valid_time_utc, utc=True).dt.tz_localize(None)
                if quantile == 95 and span == 6:
                    events = read(folder / "region/events.json")
                    with xr.open_dataset(folder / "region/event_masks.nc", engine="h5netcdf") as opened:
                        masks = opened.load()
                    if not base_association:
                        pass
                    base_association.extend(association_grid(case, folder, events, track))
                else:
                    context = {"run_id": f"sensitivity-p{quantile}-span{span}", "schema_version": "0.3",
                               "algorithm_version": "0.3.0", "rule_version": "0.1",
                               "threshold_mode": "climatology_p95", "is_demo": False}
                    with tempfile.TemporaryDirectory(prefix="stage2-sensitivity-") as tmp:
                        region = Path(tmp) / "region"
                        events, validation, _ = identify(ds, track, cfg, region, field, context)
                        if validation["checks"] != "passed":
                            raise ValueError("Original detector validation failed")
                        with xr.open_dataset(region / "event_masks.nc", engine="h5netcdf") as opened:
                            masks = opened.load()
                all_candidates.extend(event_candidates(case, events, masks, quantile, span))
                by_case_results.append({"case_id": case["case_id"], **summarize(events)})
                print(f"P{quantile}/{span}h {case['case_id']}: {len(events)}", flush=True)
            groups, possible = group_candidates(all_candidates)
            canonical = [canonical_candidate(g)["event"] for g in groups]
            threshold_results.append({"quantile": quantile, "minimum_sampled_span_hours": span,
                                      "case_results": by_case_results,
                                      "source_event_count": len(all_candidates),
                                      "independent_event_count": len(groups),
                                      "duplicate_source_count": len(all_candidates)-len(groups),
                                      "possible_duplicate_pairs": possible,
                                      "independent_summary": summarize(canonical)})
    if len(base_association) != 54:
        raise ValueError("Association grid missing development cases")
    assoc_results = []
    for radius in (500, 800, 1000):
        for lag in (0, 24, 48):
            selected = [r for r in base_association if r["radius_km"] == radius and r["lag_hours"] == lag]
            statuses = [e["association"] for r in selected for e in r["events"]]
            assoc_results.append({"radius_km": radius, "lag_hours": lag,
                                  "source_event_count": len(statuses),
                                  "associated_count": statuses.count("associated"),
                                  "unknown_count": statuses.count("unknown"),
                                  "insufficient_evidence_count": statuses.count("insufficient_evidence"),
                                  "case_results": [{"case_id": r["case_id"], "associated_count": sum(e["association"] == "associated" for e in r["events"]),
                                                    "unknown_count": sum(e["association"] == "unknown" for e in r["events"]),
                                                    "insufficient_evidence_count": sum(e["association"] == "insufficient_evidence" for e in r["events"]),
                                                    "event_statuses": r["events"]} for r in selected]})
    result = {"status": "complete", "version": "sensitivity-v1", "scope": "six frozen development cases only; holdout excluded",
              "source_delivery_sha256": sha256(DELIVERY), "source_run_index_sha256": sha256(INDEX),
              "detector_sha256": sha256(ROOT / "src/member_b/identify_events.py"),
              "builder_sha256": sha256(Path(__file__)),
              "design": {"threshold_duration": "3x2 factorial P90/P95/P99 by last-minus-first sampled span 6/12 h, radius 800 km and lag 0 h",
                         "association": "3x3 factorial radius 500/800/1000 km by observed-fix lookback 0/24/48 h on frozen P95/6h event geometry",
                         "lag_definition": "At event time t, use actual source fixes within [t-lag,t]; take maximum component area fraction within radius over those fixes. No position interpolation or extrapolation; missing evidence stays unknown.",
                         "overlap_dedup": "same quantile, span, rule and baseline; >=3 shared UTC times and >=0.8 smaller cell-time containment; complete link"},
              "p90_baselines": [{"month": m, "path": p90_month(m).relative_to(ROOT).as_posix(), "sha256": sha256(p90_month(m))} for m in (7,8,9)],
              "threshold_duration_results": threshold_results,
              "association_results": assoc_results}
    publish(OUT / "results.json", result)
    return result


if __name__ == "__main__":
    result = main()
    print(f"Completed {len(result['threshold_duration_results'])} threshold-duration and {len(result['association_results'])} association settings")
