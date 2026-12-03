"""Freeze similarity scales from development events only, before holdout ranking."""

from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .run_member_b import ROOT, verify_run
from .threshold_modes import sha256


CATALOG = ROOT / "outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json"
DELIVERY = ROOT / "data/processed/era5/candidate_cases/stage2_v2/delivery_catalog_v2.json"
CONFIG = ROOT / "config/member_b_similarity_v2.json"
ASSESSMENT = ROOT / "outputs/member_B_stage2_v2/similarity_v2/development_assessment.json"
FEATURES = (("wind_peak_ms", "m/s"), ("wave_peak_m", "m"),
            ("sampled_span_hours", "h"), ("maximum_instant_area_km2", "km2"))


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def canonical(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def publish(path: Path, value):
    if path.exists():
        if read(path) != value:
            raise ValueError(f"Frozen similarity artifact differs; use a new version: {path}")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def area_by_case(delivery: dict) -> dict:
    areas = {}
    for case in delivery["cases"]:
        cube = ROOT / case["case_cube"]
        if sha256(cube) != case["case_cube_sha256"]:
            raise ValueError(f"Case cube changed: {case['case_id']}")
        with xr.open_dataset(cube, engine="h5netcdf") as opened:
            lat = opened.latitude.values.astype(float).tolist()
            lon = opened.longitude.values.astype(float).tolist()
        grid = {"latitude": lat, "longitude": lon}
        areas[case["case_id"]] = {"sea_area_id": "sea-grid-" + hashlib.sha256(canonical(grid)).hexdigest()[:16],
                                  "latitude_min": min(lat), "latitude_max": max(lat),
                                  "longitude_min": min(lon), "longitude_max": max(lon),
                                  "grid_shape": [len(lat), len(lon)], "grid_degrees": abs(lat[1]-lat[0])}
    return areas


def source_event(event: dict, cases: dict) -> dict:
    case = cases[event["canonical_case_id"]]
    folder = ROOT / case["run_directory"]
    regional = read(folder / "region/events.json")
    matches = [row for row in regional if row["event_id"] == event["canonical_source_event_id"]]
    if len(matches) != 1 or sha256(folder / "manifest.json") != case["run_manifest_sha256"]:
        raise ValueError(f"Canonical event source mismatch: {event['catalog_id']}")
    row = matches[0]
    for key in ("wind_peak", "wave_peak", "maximum_instant_area_km2"):
        if row[key] != event[key]:
            raise ValueError(f"Catalog/source feature differs: {event['catalog_id']} {key}")
    return row


def event_view(event: dict, source: dict, areas: dict, cases: dict) -> dict:
    case_id = event["canonical_case_id"]
    area_ids = {areas[m["case_id"]]["sea_area_id"] for m in event["source_members"]}
    if len(area_ids) != 1:
        raise ValueError("Catalog event mixes distinct sea grids")
    values = {"wind_peak_ms": float(event["wind_peak"]), "wave_peak_m": float(event["wave_peak"]),
              "sampled_span_hours": float(source["sampled_span_hours"]),
              "maximum_instant_area_km2": float(event["maximum_instant_area_km2"])}
    if not all(np.isfinite(x) and x > 0 for x in values.values()):
        raise ValueError(f"Nonpositive or invalid similarity feature: {event['catalog_id']}")
    month = pd.Timestamp(source["wave_peak_time_utc"]).month
    season = next(name for name, months in {"DJF": (12,1,2), "MAM": (3,4,5),
                                              "JJA": (6,7,8), "SON": (9,10,11)}.items() if month in months)
    return {"catalog_id": event["catalog_id"], "role": event["role"],
            "canonical_case_id": case_id, "case_ids": sorted({m["case_id"] for m in event["source_members"]}),
            "storm_ids": event["storm_ids"], "sea_area_id": next(iter(area_ids)), "season": season,
            "rule_version": event["rule_version"], "threshold_mode": event["threshold_mode"],
            "association_status": event["association_status"],
            "left_time_censored": event["left_time_censored"],
            "right_time_censored": event["right_time_censored"],
            "track_quality_status": cases[case_id]["coverage"]["track_quality_status"],
            "spatial_boundary_touched": event["spatial_boundary_touched"],
            "invalid_boundary_touched": source["invalid_boundary_touched"],
            "wave_peak_time_utc": source["wave_peak_time_utc"],
            "features": values}


def quality_reasons(view: dict) -> list[str]:
    reasons = []
    if view["left_time_censored"] or view["right_time_censored"]:
        reasons.append("quality_time_window_truncated")
    if view["association_status"] != "associated":
        reasons.append("quality_typhoon_association_unconfirmed")
    if view["track_quality_status"] != "final":
        reasons.append("quality_track_not_final")
    return reasons


def distance(a: dict, b: dict, features: dict, weights: dict | None = None) -> float:
    weights = weights or {name: features[name]["weight"] for name, _ in FEATURES}
    return float(np.sqrt(sum(weights[name] * ((b["features"][name]-a["features"][name]) / features[name]["scale"])**2
                             for name, _ in FEATURES)))


def main():
    catalog, delivery = read(CATALOG), read(DELIVERY)
    if catalog["status"] != "complete" or catalog["source_delivery_sha256"] != sha256(DELIVERY):
        raise ValueError("v2 catalog/delivery mismatch")
    if len(catalog["events"]) != 36 or len(delivery["cases"]) != 10:
        raise ValueError("v2 input case/event set changed")
    cases = {c["case_id"]: c for c in catalog["cases"]}
    areas = area_by_case(delivery)
    views = [event_view(e, source_event(e, cases), areas, cases) for e in catalog["events"] if e["role"] == "development"]
    if len(views) != 20:
        raise ValueError("Development catalog count changed")
    eligible = [v for v in views if not quality_reasons(v)]
    if len(eligible) < 3:
        raise ValueError("Too few eligible development events for sample scales")
    stats = {}
    for name, unit in FEATURES:
        values = np.array([v["features"][name] for v in eligible], dtype=float)
        scale = float(np.std(values, ddof=1))
        if not np.isfinite(scale) or scale <= 0:
            raise ValueError(f"Invalid development scale: {name}")
        stats[name] = {"unit": unit, "mean": float(np.mean(values)), "scale": scale,
                       "scale_method": "sample_standard_deviation_ddof_1", "weight": .25}
    ids = sorted(v["catalog_id"] for v in eligible)
    case_ids = sorted({v["canonical_case_id"] for v in eligible})
    config = {"version": "similarity-v2.0", "catalog_json_sha256": sha256(CATALOG),
              "development_catalog_ids": ids, "development_case_ids": case_ids,
              "development_event_count": len(ids), "development_case_count": len(case_ids),
              "selection": "development only; associated regional P95 family, final track, uncensored time window, finite positive four features",
              "candidate_pool": "eligible development catalog events only; holdout events never serve as candidates",
              "quality_filter_version": "quality-v2.0", "season_definition": "wave peak UTC meteorological season",
              "sea_area_definition": "exact ordered latitude/longitude grid signature",
              "distance_definition": "sqrt(sum(weight * ((candidate - query)/development_scale)^2))",
              "features": stats, "area_by_case": areas,
              "weight_policy": "equal weights fixed a priori; no validated relevance labels to learn unequal weights",
              "scale_source": "eligible development events only; no per-query or holdout refit",
              "similarity_cutoff": None, "cutoff_status": "not_established_insufficient_labeled_development_pairs",
              "result_label": "nearest archived cases", "not_probability": True}
    # Diagnostics use development events only. They do not choose weights or a cutoff.
    scale_loo = []
    for case_id in case_ids:
        kept = [v for v in eligible if v["canonical_case_id"] != case_id]
        scale_loo.append({"omitted_case_id": case_id, "remaining_event_count": len(kept),
                          "scales": {name: (float(np.std([v["features"][name] for v in kept], ddof=1)) if len(kept) >= 2 else None)
                                     for name, _ in FEATURES}})
    weight_scenarios = {"equal": {name: .25 for name, _ in FEATURES},
                        "wind_focused": {"wind_peak_ms": .4, "wave_peak_m": .2, "sampled_span_hours": .2, "maximum_instant_area_km2": .2},
                        "wave_focused": {"wind_peak_ms": .2, "wave_peak_m": .4, "sampled_span_hours": .2, "maximum_instant_area_km2": .2},
                        "time_area_focused": {"wind_peak_ms": .2, "wave_peak_m": .2, "sampled_span_hours": .3, "maximum_instant_area_km2": .3}}
    neighbor_checks = []
    for query in eligible:
        pool = [v for v in eligible if v["catalog_id"] != query["catalog_id"] and
                v["season"] == query["season"] and v["sea_area_id"] == query["sea_area_id"] and
                not set(v["storm_ids"]) & set(query["storm_ids"])]
        nearest = {}
        for label, weights in weight_scenarios.items():
            ranked = sorted(((distance(query, c, stats, weights), c["catalog_id"]) for c in pool))
            nearest[label] = {"catalog_id": ranked[0][1], "distance": ranked[0][0]} if ranked else None
        neighbor_checks.append({"query_catalog_id": query["catalog_id"], "season": query["season"],
                                "cross_storm_candidate_count": len(pool), "nearest_by_weight": nearest})
    assessment = {"status": "development_only_assessed", "catalog_sha256": sha256(CATALOG),
                  "development_event_count": len(views), "eligible_scale_event_count": len(eligible),
                  "eligible_scale_case_count": len(case_ids),
                  "eligible_by_season": dict(Counter(v["season"] for v in eligible)),
                  "excluded_development_events": [{"catalog_id": v["catalog_id"], "case_id": v["canonical_case_id"],
                                                    "reasons": quality_reasons(v)} for v in views if quality_reasons(v)],
                  "leave_one_case_out_scales": scale_loo,
                  "weight_scenarios_diagnostic_only": weight_scenarios,
                  "cross_storm_nearest_by_weight": neighbor_checks,
                  "decision": {"scales": "sample standard deviation ddof=1 on 6 eligible development events",
                               "weights": "equal 0.25 each because no relevance labels or stable ranking target",
                               "distance_cutoff": "none; no labeled similar/dissimilar development pairs and only 6 eligible events",
                               "wording": "nearest archived cases; never sufficient similarity or probability"}}
    publish(CONFIG, config)
    publish(ASSESSMENT, assessment)
    return config, assessment


if __name__ == "__main__":
    config, assessment = main()
    print(f"Frozen {config['version']} from {config['development_event_count']} events in {config['development_case_count']} cases; cutoff={config['similarity_cutoff']}")
