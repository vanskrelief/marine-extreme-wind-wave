"""Independently audit the frozen Stage 2 delivery from primary source files.

This module deliberately does not import Member A/B/C implementations.  It reads
raw ERA5, B run event tables/masks and published outputs as separate evidence.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
from itertools import combinations
from pathlib import Path

import numpy as np
import xarray as xr


ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "outputs/member_D_stage2/acceptance_v1"
CATALOG = Path("outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json")
IDENTITY = Path("outputs/member_B_stage2_v2/event_catalog/v2_r01/identity_review.json")
PEAKS = Path("outputs/member_B_stage2_v2/peak_percentiles_v1/events.json")
RANKINGS = Path("outputs/member_B_stage2_v2/similarity_v2/holdout_rankings.json")
CONFIG = Path("config/member_b_similarity_v2.json")
SPLIT = Path("config/member_stage2_candidate_split_v1.json")
HANDOFF = Path("outputs/member_C_stage2_v2/handoff_v2_r02/index.json")
DELIVERY = Path("data/processed/era5/candidate_cases/stage2_v2/delivery_catalog_v2.json")
SENSITIVITY = Path("outputs/member_B_stage2_v2/sensitivity_v1/results.json")
FEATURES = ("wind_peak_ms", "wave_peak_m", "sampled_span_hours", "maximum_instant_area_km2")


def read(path: Path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with (ROOT / path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def close(a, b, *, atol=1e-9):
    return math.isclose(float(a), float(b), rel_tol=1e-10, abs_tol=atol)


def issue(rows, domain, key, field, expected, published):
    rows.append({"domain": domain, "key": key, "field": field,
                 "expected": expected, "published": published})


def compare(rows, domain, key, field, expected, published, *, atol=1e-9):
    equal = close(expected, published, atol=atol) if isinstance(expected, (float, int)) and isinstance(published, (float, int)) else expected == published
    if not equal:
        issue(rows, domain, key, field, expected, published)


def source_events(catalog):
    cases = {c["case_id"]: c for c in catalog["cases"]}
    source = {}
    for case in catalog["cases"]:
        path = Path(case["run_directory"]) / "region/events.json"
        for row in read(path):
            key = f"{case['case_id']}:{case['run_id']}:{row['event_id']}"
            source[key] = row
    return cases, source


def percentile_audit(catalog, source, published, differences):
    """Recompute every wind/wave percentile from raw monthly ERA5 files."""
    queries = []
    for event in catalog["events"]:
        # Canonical can differ from first member after deduplication.
        source_key = next(m["source_key"] for m in event["source_members"]
                          if m["case_id"] == event["canonical_case_id"] and
                          m["source_event_id"] == event["canonical_source_event_id"])
        row = source[source_key]
        for kind in ("wind", "wave"):
            q = {"catalog_id": event["catalog_id"], "kind": kind,
                 "source_key": source_key, "value": float(row[f"{kind}_peak"]),
                 "latitude": float(row[f"{kind}_peak_lat"]),
                 "longitude": float(row[f"{kind}_peak_lon"]),
                 "time_utc": row[f"{kind}_peak_time_utc"],
                 "month": int(row[f"{kind}_peak_time_utc"][5:7]),
                 "sample_count": 0, "count_less_or_equal": 0,
                 "yearly_valid_counts": {}}
            queries.append(q)
    for month in sorted({q["month"] for q in queries}):
        month_queries = [q for q in queries if q["month"] == month]
        for year in range(2001, 2021):
            for kind in ("wind", "wave"):
                selected = [q for q in month_queries if q["kind"] == kind]
                path = ROOT / f"data/raw/era5/climatology_2001_2020/{year}/{month:02d}/{kind}/era5_{year}{month:02d}_{kind}.nc"
                with xr.open_dataset(path, engine="h5netcdf") as ds:
                    for q in selected:
                        lat, lon = q["latitude"], q["longitude"]
                        if kind == "wind":
                            u = ds["u10"].sel(latitude=lat, longitude=lon).values
                            v = ds["v10"].sel(latitude=lat, longitude=lon).values
                            values = np.hypot(u, v)
                        else:
                            values = ds["swh"].sel(latitude=lat, longitude=lon).values
                        values = values[np.isfinite(values)]
                        count = int(values.size)
                        q["yearly_valid_counts"][str(year)] = count
                        q["sample_count"] += count
                        q["count_less_or_equal"] += int(np.count_nonzero(values <= q["value"]))
    rows = []
    for q in queries:
        key = f"{q['catalog_id']}:{q['kind']}"
        actual = published["events"][q["catalog_id"]][q["kind"]]
        q["expected_percentile"] = 100 * q["count_less_or_equal"] / q["sample_count"] if q["sample_count"] else None
        for field in ("value", "latitude", "longitude", "time_utc", "month", "sample_count", "count_less_or_equal"):
            compare(differences, "percentile", key, field, q[field], actual[field])
        compare(differences, "percentile", key, "empirical_percentile", q["expected_percentile"], actual["empirical_percentile"])
        q["published_percentile"] = actual["empirical_percentile"]
        q["status"] = "pass" if all(d["key"] != key or d["domain"] != "percentile" for d in differences) else "fail"
        rows.append(q)
    return rows


def season(timestamp):
    month = int(timestamp[5:7])
    return "DJF" if month in (12, 1, 2) else "MAM" if month in (3, 4, 5) else "JJA" if month in (6, 7, 8) else "SON"


def similarity_audit(catalog, cases, source, config, published, differences):
    """Rebuild development scales and holdout rankings without B's ranking code."""
    views = {}
    for event in catalog["events"]:
        key = next(m["source_key"] for m in event["source_members"]
                   if m["case_id"] == event["canonical_case_id"] and
                   m["source_event_id"] == event["canonical_source_event_id"])
        row = source[key]
        features = {"wind_peak_ms": float(row["wind_peak"]),
                    "wave_peak_m": float(row["wave_peak"]),
                    "sampled_span_hours": float(row["sampled_span_hours"]),
                    "maximum_instant_area_km2": float(row["maximum_instant_area_km2"])}
        reasons = []
        if event["left_time_censored"] or event["right_time_censored"]:
            reasons.append("quality_time_window_truncated")
        if event["association_status"] != "associated":
            reasons.append("quality_typhoon_association_unconfirmed")
        if cases[event["canonical_case_id"]]["coverage"]["track_quality_status"] != "final":
            reasons.append("quality_track_not_final")
        views[event["catalog_id"]] = {"event": event, "features": features,
                                       "season": season(row["wave_peak_time_utc"]),
                                       "area": config["area_by_case"][event["canonical_case_id"]]["sea_area_id"],
                                       "quality": reasons}
    development = [v for v in views.values() if v["event"]["role"] == "development"]
    holdout = [v for v in views.values() if v["event"]["role"] == "holdout"]
    eligible = [v for v in development if not v["quality"]]
    compare(differences, "similarity", "calibration", "eligible_ids",
            sorted(v["event"]["catalog_id"] for v in eligible), config["development_catalog_ids"])
    scales = {}
    for name in FEATURES:
        values = np.array([v["features"][name] for v in eligible], dtype=float)
        scales[name] = float(np.sqrt(np.sum((values - np.mean(values)) ** 2) / (len(values) - 1)))
        compare(differences, "similarity", "calibration", name + "_scale", scales[name], config["features"][name]["scale"])
        compare(differences, "similarity", "calibration", name + "_mean", float(np.mean(values)), config["features"][name]["mean"])
    results = []
    published_by_id = {r["query_catalog_id"]: r for r in published["results"]}
    compare(differences, "similarity", "all", "query_ids", sorted(v["event"]["catalog_id"] for v in holdout), sorted(published_by_id))
    for query in holdout:
        qe = query["event"]
        qid = qe["catalog_id"]
        actual = published_by_id[qid]
        ranked, excluded = [], []
        for candidate in development:
            ce = candidate["event"]
            reasons = []
            if query["area"] != candidate["area"]:
                reasons.append("different_sea_area_grid")
            if query["season"] != candidate["season"]:
                reasons.append("different_meteorological_season")
            if qe["rule_version"] != ce["rule_version"]:
                reasons.append("different_rule_version")
            if qe["threshold_mode"] != ce["threshold_mode"]:
                reasons.append("different_threshold_mode")
            reasons.extend(candidate["quality"])
            qsources = {m["source_key"] for m in qe["source_members"]}
            csources = {m["source_key"] for m in ce["source_members"]}
            # Cross-role overlap is independently recomputed by identity_audit.
            overlap = any(p["holdout_source"] in qsources and p["development_source"] in csources and p["duplicate"]
                          for p in catalog["cross_role_overlap_review"])
            if overlap:
                reasons.append("cross_role_duplicate_of_query")
            cid = ce["catalog_id"]
            if reasons:
                excluded.append({"catalog_id": cid, "reasons": reasons})
                continue
            details = {}
            for name in FEATURES:
                qvalue, cvalue = query["features"][name], candidate["features"][name]
                delta = cvalue - qvalue
                norm = delta / scales[name]
                details[name] = {"query_value": qvalue, "candidate_value": cvalue,
                                 "candidate_minus_query": delta, "normalized_difference": norm,
                                 "weighted_squared_contribution": 0.25 * norm * norm}
            distance = math.sqrt(sum(details[name]["weighted_squared_contribution"] for name in FEATURES))
            ranked.append({"catalog_id": cid, "distance": distance, "feature_comparison": details})
        ranked.sort(key=lambda row: (row["distance"], row["catalog_id"]))
        compare(differences, "similarity", qid, "ranked_ids", [r["catalog_id"] for r in ranked],
                [r["catalog_id"] for r in actual["ranked_candidates"]])
        compare(differences, "similarity", qid, "excluded_reasons", {r["catalog_id"]: r["reasons"] for r in excluded},
                {r["catalog_id"]: r["reasons"] for r in actual["excluded_candidates"]})
        for index, expected in enumerate(ranked):
            if index >= len(actual["ranked_candidates"]):
                continue
            observed = actual["ranked_candidates"][index]
            if observed["catalog_id"] != expected["catalog_id"]:
                continue
            cid = expected["catalog_id"]
            compare(differences, "similarity", qid + ":" + cid, "distance", expected["distance"], observed["distance"])
            for name in FEATURES:
                for field, value in expected["feature_comparison"][name].items():
                    compare(differences, "similarity", qid + ":" + cid, name + "." + field,
                            value, observed["feature_comparison"][name][field])
        results.append({"query_catalog_id": qid, "query_case_ids": sorted({m["case_id"] for m in qe["source_members"]}),
                        "expected_ranked_ids": [r["catalog_id"] for r in ranked],
                        "expected_distances": [r["distance"] for r in ranked],
                        "expected_exclusions": excluded,
                        "status": "pass" if all(d["domain"] != "similarity" or not d["key"].startswith(qid) for d in differences) else "fail"})
    return {"eligible_development_event_count": len(eligible), "expected_scales": scales,
            "query_count": len(results), "ranked_pair_count": sum(len(r["expected_ranked_ids"]) for r in results),
            "queries": results}


def mask_sets(catalog):
    result = {}
    for case in catalog["cases"]:
        folder = ROOT / case["run_directory"] / "region"
        with xr.open_dataset(folder / "event_masks.nc", engine="h5netcdf") as ds:
            labels = ds["event_number"].values
            times = ds["valid_time"].values.astype("datetime64[h]").astype("int64")
            lat = np.rint(ds["latitude"].values * 2).astype(int)
            lon = np.rint(ds["longitude"].values * 2).astype(int)
            mapping = json.loads(ds.attrs["event_number_mapping"])
            for number, event_id in mapping.items():
                indexes = np.argwhere(labels == int(number))
                key = f"{case['case_id']}:{case['run_id']}:{event_id}"
                result[key] = {(int(times[t]), int(lat[y]), int(lon[x])) for t, y, x in indexes}
    return result


def identity_audit(catalog, identity, cases, source, differences):
    masks = mask_sets(catalog)
    membership = {}
    for event in catalog["events"]:
        for member in event["source_members"]:
            membership[member["source_key"]] = event["catalog_id"]
    compare(differences, "identity", "all", "source_count", len(source), len(membership))
    same_role, cross_role = [], []
    case_role = {c["case_id"]: c["role"] for c in catalog["cases"]}
    case_by_source = {m["source_key"]: m["case_id"] for e in catalog["events"] for m in e["source_members"]}
    for a, b in combinations(sorted(masks), 2):
        if case_by_source[a] == case_by_source[b]:
            continue
        if source[a]["rule_version"] != source[b]["rule_version"] or source[a]["threshold_mode"] != source[b]["threshold_mode"]:
            continue
        if source[a].get("baseline_id") != source[b].get("baseline_id"):
            continue
        if source[a]["end_utc"] < source[b]["start_utc"] or source[b]["end_utc"] < source[a]["start_utc"]:
            continue
        shared = masks[a] & masks[b]
        if not shared:
            continue
        shared_times = len({p[0] for p in shared})
        containment = len(shared) / min(len(masks[a]), len(masks[b]))
        duplicate = shared_times >= 3 and containment >= 0.8
        if not duplicate:
            continue
        record = {"left_source": a, "right_source": b,
                  "shared_cell_times": len(shared), "shared_utc_times": shared_times,
                  "smaller_event_containment": containment}
        if case_role[case_by_source[a]] == case_role[case_by_source[b]]:
            same_role.append(record)
            compare(differences, "identity", a + "|" + b, "merged_catalog_id", membership[a], membership[b])
        else:
            cross_role.append(record)
            compare(differences, "identity", a + "|" + b, "distinct_holdout_id", membership[a] != membership[b], True)
    expected_same = {frozenset((r["left_source"], r["right_source"])) for r in same_role}
    published_same = {frozenset((r["left_source"], r["right_source"])) for r in identity["duplicate_pairs"]}
    compare(differences, "identity", "all", "duplicate_pairs", sorted(map(sorted, expected_same)), sorted(map(sorted, published_same)))
    expected_cross = {frozenset((r["left_source"], r["right_source"])) for r in cross_role}
    published_cross = {frozenset((r["development_source"], r["holdout_source"])) for r in identity["cross_role_overlap_pairs"]}
    compare(differences, "identity", "all", "cross_role_overlap_pairs", sorted(map(sorted, expected_cross)), sorted(map(sorted, published_cross)))
    boundaries, unknown = [], []
    for event in catalog["events"]:
        key = next(m["source_key"] for m in event["source_members"]
                   if m["case_id"] == event["canonical_case_id"] and
                   m["source_event_id"] == event["canonical_source_event_id"])
        row = source[key]
        case = cases[event["canonical_case_id"]]
        left = row["start_utc"] == case["coverage"]["analysis_start_utc"]
        right = row["end_utc"] == case["coverage"]["analysis_end_utc"]
        compare(differences, "boundary", event["catalog_id"], "left_time_censored", left, row["left_time_censored"])
        compare(differences, "boundary", event["catalog_id"], "right_time_censored", right, row["right_time_censored"])
        compare(differences, "boundary", event["catalog_id"], "catalog_left", row["left_time_censored"], event["left_time_censored"])
        compare(differences, "boundary", event["catalog_id"], "catalog_right", row["right_time_censored"], event["right_time_censored"])
        if left or right:
            boundaries.append({"catalog_id": event["catalog_id"], "case_id": case["case_id"], "left": left, "right": right})
        if row["association"] == "unknown":
            unknown.append(event["catalog_id"])
    compare(differences, "boundary", "all", "truncated_ids", sorted(r["catalog_id"] for r in boundaries),
            sorted(r["catalog_id"] for r in identity["truncated_regional_events"]))
    compare(differences, "negative", "all", "association_unknown_ids", sorted(unknown),
            sorted(r["catalog_id"] for r in identity["association_unknown_regional_events"]))
    point_source = {}
    for case in catalog["cases"]:
        for row in read(Path(case["run_directory"]) / "point/point_events.json"):
            point_source[(case["case_id"], row["event_id"])] = row
    compare(differences, "identity", "fixed_point", "source_count", len(point_source), len(catalog["fixed_point_events"]))
    for item in catalog["fixed_point_events"]:
        key = (item["case_id"], item["source_event_id"])
        if key not in point_source:
            issue(differences, "identity", str(key), "point_source", "present", "missing")
            continue
        row = point_source[key]
        for field in ("event_type", "latitude", "longitude", "start_utc", "end_utc", "left_time_censored", "right_time_censored"):
            compare(differences, "identity", str(key), field, row[field], item[field])
        compare(differences, "identity", str(key), "not_in_regional_catalog",
                all(e["canonical_source_event_id"] != item["source_event_id"] for e in catalog["events"]), True)
    return {"source_event_count": len(source), "independent_catalog_event_count": len(catalog["events"]),
            "same_role_duplicate_pairs": same_role, "cross_role_overlap_pairs": cross_role,
            "window_boundary_events": boundaries, "association_unknown_ids": sorted(unknown),
            "fixed_point_count": len(point_source)}


def negative_control(differences):
    """Check the designated September 2022 window against raw fields and JMA fixes.

    The result is an association diagnostic, not a causal proof of non-typhoon
    forcing.  All JMA storms in table2022.csv are considered, not just the
    named case storm.
    """
    import datetime as dt
    wind_path = ROOT / "data/raw/era5/cases/MUIFA202212/wind/era5_202209_wind.nc"
    wave_path = ROOT / "data/raw/era5/cases/MUIFA202212/wave/era5_202209_wave.nc"
    baseline_path = ROOT / "data/processed/era5/climatology_2001_2020/baselines/era5clim-2001_2020-3h-0p5-calendar_month-m09-v1-r01/thresholds.nc"
    with xr.open_dataset(wind_path, engine="h5netcdf") as wind, xr.open_dataset(wave_path, engine="h5netcdf") as wave, xr.open_dataset(baseline_path, engine="h5netcdf") as base:
        wave = wave.sel(valid_time=slice("2022-09-23T03:00:00", "2022-09-24T12:00:00"))
        wind = wind.sel(valid_time=wave.valid_time, latitude=wave.latitude, longitude=wave.longitude)
        speed = np.hypot(wind.u10.values, wind.v10.values)
        height = wave.swh.values
        wt = base.wind_threshold_ms.sel(month=9).values
        ht = base.hs_threshold_m.sel(month=9).values
        wave_only = (height >= ht) & ~(speed >= wt)
        joint = (height >= ht) & (speed >= wt)
        times = wave.valid_time.values.astype("datetime64[h]")
        latitudes, longitudes = wave.latitude.values, wave.longitude.values
        # cp932 is the encoding of the original JMA yearly position table.
        with (ROOT / "data/raw/track/jma/table2022.csv").open(encoding="cp932", newline="") as handle:
            track_rows = list(csv.reader(handle))[1:]
        centers = []
        for row in track_rows:
            try:
                year, month, day, hour = (int(row[index]) for index in (0, 1, 2, 3))
                center_time = np.datetime64(dt.datetime(year, month, day, hour), "h")
                centers.append((center_time, float(row[7]), float(row[8])))
            except (ValueError, IndexError):
                continue
        nearest = None
        for ti, yi, xi in np.argwhere(joint):
            t = times[ti]
            lat1, lon1 = math.radians(float(latitudes[yi])), math.radians(float(longitudes[xi]))
            for ct, clat, clon in centers:
                lag = int((t - ct) / np.timedelta64(1, "h"))
                if not 0 <= lag <= 24:
                    continue
                lat2, lon2 = math.radians(clat), math.radians(clon)
                a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
                km = 6371 * 2 * math.asin(min(1.0, math.sqrt(a)))
                nearest = km if nearest is None else min(nearest, km)
        result = {"diagnostic_id": "NTWAVE-20220923-24", "window_utc": ["2022-09-23T03:00:00Z", "2022-09-24T12:00:00Z"],
                  "three_hour_times": len(times), "wave_only_cell_times": int(wave_only.sum()),
                  "joint_p95_cell_times": int(joint.sum()), "minimum_jma_fix_distance_km_within_prior_24h": nearest,
                  "jma_fix_count_2022": len(centers), "no_jma_fix_within_800km_24h": nearest is None or nearest > 800,
                  "interpretation": "Negative association diagnostic only; absent nearby JMA fix does not establish non-typhoon meteorological causation."}
        compare(differences, "negative", result["diagnostic_id"], "has_wave_only_control_cells", result["wave_only_cell_times"] > 0, True)
        compare(differences, "negative", result["diagnostic_id"], "jma_fix_count_positive", len(centers) > 0, True)
        compare(differences, "negative", result["diagnostic_id"], "no_jma_fix_within_800km_24h", result["no_jma_fix_within_800km_24h"], True)
        return result


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main():
    catalog, identity, peaks, rankings, config, split = (read(p) for p in (CATALOG, IDENTITY, PEAKS, RANKINGS, CONFIG, SPLIT))
    differences = []
    cases, source = source_events(catalog)
    percentile = percentile_audit(catalog, source, peaks, differences)
    similarity = similarity_audit(catalog, cases, source, config, rankings, differences)
    identity_result = identity_audit(catalog, identity, cases, source, differences)
    identity_result["negative_control"] = negative_control(differences)
    OUT.mkdir(parents=True, exist_ok=True)
    write_json(OUT / "percentile_recalculation.json", {"method": "raw ERA5 u10/v10 and swh exact cell; 2001-2020 all weather, 3-hour UTC, finite <= peak", "rows": percentile})
    write_json(OUT / "similarity_recalculation.json", similarity)
    write_json(OUT / "identity_boundary_negative.json", identity_result)
    write_json(OUT / "differences.json", {"count": len(differences), "rows": differences})
    with (OUT / "percentile_recalculation.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        fields = ["catalog_id", "kind", "source_key", "value", "latitude", "longitude", "time_utc", "month", "sample_count", "count_less_or_equal", "expected_percentile", "published_percentile", "status"]
        writer = csv.DictWriter(handle, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(percentile)
    frozen = [SPLIT, DELIVERY, CATALOG, IDENTITY, PEAKS, CONFIG, RANKINGS, SENSITIVITY, HANDOFF,
              Path("outputs/member_B_stage2_v2/run_index.json"),
              Path("config/member_b_stage2_v2/run_plan.json"),
              Path("outputs/member_B_stage2_v2/similarity_v2/development_assessment.json"),
              Path("src/member_a/build_stage2_v2_cases.py"),
              Path("src/member_b/run_similarity_v2.py"),
              Path("src/member_b/calibrate_similarity_v2.py"),
              Path("src/member_b/enrich_v2_peak_percentiles.py"),
              Path("src/member_b/build_event_catalog.py"),
              Path("src/member_c/app.py"), Path("src/member_c/app_v2.py"),
              Path("src/member_c/stage2_v2_reader.py"),
              Path("src/member_d/verify_replay.py"),
              Path("outputs/member_D_stage2/acceptance_v1/STAGE_REPORT.md")]
    for case in catalog["cases"]:
        frozen.append(Path(case["run_directory"]) / "manifest.json")
    for member in ("member_a", "member_b", "member_c", "member_d"):
        frozen.extend(path.relative_to(ROOT) for path in sorted((ROOT / "src" / member).glob("*.py")))
    frozen.extend(path.relative_to(ROOT) for path in sorted((ROOT / "data/raw/track/jma").glob("table*.csv")))
    for month in (7, 8, 9):
        baseline = Path(f"data/processed/era5/climatology_2001_2020/baselines/era5clim-2001_2020-3h-0p5-calendar_month-m{month:02d}-v1-r01")
        frozen.extend((baseline / "manifest.json", baseline / "thresholds.nc"))
        for year in range(2001, 2021):
            for kind in ("wind", "wave"):
                frozen.append(Path(f"data/raw/era5/climatology_2001_2020/{year}/{month:02d}/{kind}/era5_{year}{month:02d}_{kind}.nc"))
    manifest = {p.as_posix(): digest(p) for p in frozen}
    result = {"status": "pass" if not differences else "differences_found", "version": "stage2-d-acceptance-v1",
              "percentile_check_count": len(percentile), "similarity_query_count": similarity["query_count"],
              "similarity_ranked_pair_count": similarity["ranked_pair_count"],
              "difference_count": len(differences), "identity": identity_result,
              "development_cases": [c["case_id"] for c in split["cases"] if c["role"] == "development"],
              "holdout_cases": [c["case_id"] for c in split["cases"] if c["role"] == "holdout"],
              "human_review": split["human_review"], "frozen_sha256": manifest,
              "audit_files": {p.name: digest(Path("outputs/member_D_stage2/acceptance_v1") / p.name) for p in
                              (OUT / "percentile_recalculation.json", OUT / "percentile_recalculation.csv",
                               OUT / "similarity_recalculation.json", OUT / "identity_boundary_negative.json", OUT / "differences.json")}}
    write_json(OUT / "index.json", result)
    print(json.dumps({k: result[k] for k in ("status", "percentile_check_count", "similarity_query_count", "similarity_ranked_pair_count", "difference_count")}, ensure_ascii=False))
    return 0 if not differences else 1


if __name__ == "__main__":
    raise SystemExit(main())
