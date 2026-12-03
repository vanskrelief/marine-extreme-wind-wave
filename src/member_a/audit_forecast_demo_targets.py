"""Audit physical forecast values and grid support for declared demo targets."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np
import xarray as xr


ROOT = Path(__file__).resolve().parents[2]
CATALOG_POINTER = ROOT / "outputs/member_A_stage3/forecast_catalog/latest.json"
TARGET_PATH = ROOT / "config/member_a_stage3_demo_targets_v1.geojson"
OUTPUT_ROOT = ROOT / "outputs/member_A_stage3/demo_target_audit"
PRIMARY = {"2026092606", "2026092612", "2026092618", "2026092700"}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def encode_csv(rows: list[dict]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8-sig")


def scalar(value: float, valid: bool) -> float | None:
    return float(value) if valid and np.isfinite(value) else None


def stats(values: np.ndarray, valid: np.ndarray, weights: np.ndarray) -> tuple[int, float | None, float | None, float | None, float | None]:
    values = values[valid]
    weights = weights[valid]
    if len(values) == 0:
        return 0, None, None, None, None
    return len(values), float(np.min(values)), float(np.max(values)), float(np.average(values, weights=weights)), float(np.max(values) - np.min(values))


def target_geometry(targets: dict, latitude: np.ndarray, longitude: np.ndarray) -> tuple[dict, dict]:
    features = {f["properties"]["target_type"]: f for f in targets["features"]}
    point = features["point"]
    area = features["area"]
    lon, lat = point["geometry"]["coordinates"]
    pi = np.flatnonzero(np.isclose(latitude, lat, rtol=0, atol=1e-10))
    pj = np.flatnonzero(np.isclose(longitude, lon, rtol=0, atol=1e-10))
    point_inside_domain = bool(latitude.min() <= lat <= latitude.max() and longitude.min() <= lon <= longitude.max())
    point_info = {"id": point["properties"]["target_id"], "latitude": lat, "longitude": lon,
                  "inside_domain": point_inside_domain, "exact_grid": bool(len(pi) == 1 and len(pj) == 1),
                  "i": int(pi[0]) if len(pi) == 1 else None, "j": int(pj[0]) if len(pj) == 1 else None}
    ring = area["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1]
    west, east = min(p[0] for p in ring), max(p[0] for p in ring)
    south, north = min(p[1] for p in ring), max(p[1] for p in ring)
    if len(ring) != 5 or set(tuple(p) for p in ring[:-1]) != {(west, south), (west, north), (east, south), (east, north)}:
        raise ValueError("Demo area must be an axis-aligned rectangle")
    inside = (latitude[:, None] > south) & (latitude[:, None] < north) & (longitude[None, :] > west) & (longitude[None, :] < east)
    step_lat = float(np.min(np.abs(np.diff(latitude))))
    step_lon = float(np.min(np.abs(np.diff(longitude))))
    domain_west, domain_east = float(longitude.min() - step_lon / 2), float(longitude.max() + step_lon / 2)
    domain_south, domain_north = float(latitude.min() - step_lat / 2), float(latitude.max() + step_lat / 2)
    if east <= domain_west or west >= domain_east or north <= domain_south or south >= domain_north:
        domain_status = "outside_domain"
    elif west < domain_west or east > domain_east or south < domain_south or north > domain_north:
        domain_status = "partially_outside_domain"
    else:
        domain_status = "inside_domain"
    selected_i, selected_j = np.where(inside)
    aligned = (len(selected_i) > 0 and
               np.isclose(west, longitude[selected_j].min() - step_lon / 2) and
               np.isclose(east, longitude[selected_j].max() + step_lon / 2) and
               np.isclose(south, latitude[selected_i].min() - step_lat / 2) and
               np.isclose(north, latitude[selected_i].max() + step_lat / 2) and
               len(selected_i) == (len(np.unique(selected_i)) * len(np.unique(selected_j))))
    area_info = {"id": area["properties"]["target_id"], "bounds": [west, south, east, north],
                 "domain_status": domain_status, "grid_aligned_full_cells": bool(aligned),
                 "indices": list(zip(selected_i.tolist(), selected_j.tolist())),
                 "grid_cell_count": len(selected_i), "grid_spacing_degrees": [step_lat, step_lon]}
    return point_info, area_info


def main() -> None:
    pointer = json.loads(CATALOG_POINTER.read_text(encoding="utf-8"))
    catalog_path = ROOT / pointer["index_path"]
    if sha256(catalog_path) != pointer["index_sha256"]:
        raise ValueError("Forecast catalog hash mismatch")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    targets = json.loads(TARGET_PATH.read_text(encoding="utf-8"))
    if targets["status"] != "demo_only_not_real_operation" or len(targets["features"]) != 2:
        raise ValueError("Unexpected demo target configuration")
    point_rows, area_rows, cell_rows = [], [], []
    reference_grid = None
    point_info = area_info = None
    for cycle in sorted(catalog["cycles"], key=lambda x: x["init_time"]):
        if cycle["status"] != "complete":
            continue
        cube_path = ROOT / cycle["cube_path"]
        if sha256(cube_path) != cycle["cube_sha256"] or sha256(ROOT / cycle["manifest_path"]) != cycle["manifest_sha256"]:
            raise ValueError(f"Forecast source hash mismatch: {cycle['cycle_id']}")
        with xr.open_dataset(cube_path, engine="h5netcdf") as cube:
            latitudes, longitudes = cube.latitude.values, cube.longitude.values
            if reference_grid is None:
                reference_grid = (latitudes.copy(), longitudes.copy())
                point_info, area_info = target_geometry(targets, latitudes, longitudes)
            elif not np.array_equal(latitudes, reference_grid[0]) or not np.array_equal(longitudes, reference_grid[1]):
                raise ValueError(f"Grid changed: {cycle['cycle_id']}")
            assert point_info is not None and area_info is not None
            for k, lead in enumerate(cube.lead_hours.values):
                valid_time = np.datetime_as_string(cube.valid_time.values[k], unit="s") + "Z"
                init = datetime.fromisoformat(cycle["init_time"].replace("Z", "+00:00"))
                valid = datetime.fromisoformat(valid_time.replace("Z", "+00:00"))
                if int((valid - init).total_seconds() / 3600) != int(lead):
                    raise ValueError(f"Valid time mismatch: {cycle['cycle_id']} +{lead}")
                wind = cube.u10_speed.values[k]
                hs = cube.hs.values[k]
                wind_valid = cube.wind_valid.values[k] == 1
                wave_valid = cube.wave_valid.values[k] == 1
                joint_valid = cube.joint_valid.values[k] == 1
                if not np.array_equal(joint_valid, wind_valid & wave_valid):
                    raise ValueError(f"Joint mask mismatch: {cycle['cycle_id']} +{lead}")
                if not np.array_equal(wind_valid, np.isfinite(wind)) or not np.array_equal(wave_valid, np.isfinite(hs)):
                    raise ValueError(f"Field validity mismatch: {cycle['cycle_id']} +{lead}")
                if np.any(hs[wave_valid] < 0):
                    raise ValueError(f"Negative significant wave height: {cycle['cycle_id']} +{lead}")
                common = {"cycle_id": cycle["cycle_id"], "is_primary_candidate": str(cycle["cycle_id"] in PRIMARY).lower(),
                          "init_time_utc": cycle["init_time"], "lead_hours": int(lead),
                          "valid_time_utc": valid_time, "utc_month": valid.month,
                          "cube_path": cycle["cube_path"], "cube_sha256": cycle["cube_sha256"]}
                if point_info["inside_domain"] and point_info["exact_grid"]:
                    i, j = point_info["i"], point_info["j"]
                    assert i is not None and j is not None
                    w_ok, h_ok = bool(wind_valid[i, j]), bool(wave_valid[i, j])
                    ns = (slice(max(0, i - 1), min(len(latitudes), i + 2)), slice(max(0, j - 1), min(len(longitudes), j + 2)))
                    nw, nh, nj = np.where(wind_valid[ns], wind[ns], np.nan), np.where(wave_valid[ns], hs[ns], np.nan), joint_valid[ns]
                    point_rows.append({**common, "target_id": point_info["id"], "target_latitude": point_info["latitude"],
                        "target_longitude": point_info["longitude"], "sampled_latitude": float(latitudes[i]),
                        "sampled_longitude": float(longitudes[j]), "grid_offset_km": 0.0,
                        "domain_status": "inside_domain", "sampling_status": "exact_grid_coordinate",
                        "wind_valid": str(w_ok).lower(), "wave_valid": str(h_ok).lower(), "joint_valid": str(w_ok and h_ok).lower(),
                        "wind_speed_ms": scalar(wind[i, j], w_ok), "hs_m": scalar(hs[i, j], h_ok),
                        "neighbor_3x3_joint_valid_cells": int(nj.sum()),
                        "neighbor_3x3_wind_range_ms": float(np.nanmax(nw) - np.nanmin(nw)) if np.isfinite(nw).any() else None,
                        "neighbor_3x3_hs_range_m": float(np.nanmax(nh) - np.nanmin(nh)) if np.isfinite(nh).any() else None})
                else:
                    point_rows.append({**common, "target_id": point_info["id"], "target_latitude": point_info["latitude"],
                        "target_longitude": point_info["longitude"], "sampled_latitude": None,
                        "sampled_longitude": None, "grid_offset_km": None,
                        "domain_status": "outside_domain" if not point_info["inside_domain"] else "inside_domain",
                        "sampling_status": "outside_domain" if not point_info["inside_domain"] else "off_grid_no_interpolation",
                        "wind_valid": "false", "wave_valid": "false", "joint_valid": "false",
                        "wind_speed_ms": None, "hs_m": None, "neighbor_3x3_joint_valid_cells": None,
                        "neighbor_3x3_wind_range_ms": None, "neighbor_3x3_hs_range_m": None})
                selected = area_info["indices"]
                aw, ah, wmask, hmask, jmask, weights = [], [], [], [], [], []
                for i, j in selected:
                    w_ok, h_ok = bool(wind_valid[i, j]), bool(wave_valid[i, j])
                    aw.append(wind[i, j]); ah.append(hs[i, j]); wmask.append(w_ok); hmask.append(h_ok); jmask.append(w_ok and h_ok)
                    weights.append(np.cos(np.deg2rad(latitudes[i])))
                    cell_rows.append({**common, "target_id": area_info["id"], "cell_latitude": float(latitudes[i]),
                        "cell_longitude": float(longitudes[j]), "wind_valid": str(w_ok).lower(),
                        "wave_valid": str(h_ok).lower(), "joint_valid": str(w_ok and h_ok).lower(),
                        "wind_speed_ms": scalar(wind[i, j], w_ok), "hs_m": scalar(hs[i, j], h_ok)})
                aw, ah, wmask, hmask, jmask, weights = map(np.asarray, (aw, ah, wmask, hmask, jmask, weights))
                wcount, wmin, wmax, wmean, wrange = stats(aw, wmask, weights)
                hcount, hmin, hmax, hmean, hrange = stats(ah, hmask, weights)
                count = area_info["grid_cell_count"]
                area_rows.append({**common, "target_id": area_info["id"], "domain_status": area_info["domain_status"],
                    "grid_representation": "grid_aligned_full_cells" if area_info["grid_aligned_full_cells"] else "partial_or_unaligned_cells",
                    "selected_grid_cells": count, "wind_valid_cells": wcount, "wave_valid_cells": hcount,
                    "joint_valid_cells": int(jmask.sum()), "wind_missing_cells": count - wcount,
                    "wave_missing_cells": count - hcount, "joint_missing_cells": count - int(jmask.sum()),
                    "joint_valid_fraction_of_selected_cells": float(jmask.sum() / count) if count else None,
                    "wind_min_ms": wmin, "wind_max_ms": wmax, "wind_area_weighted_mean_ms": wmean, "wind_range_ms": wrange,
                    "hs_min_m": hmin, "hs_max_m": hmax, "hs_area_weighted_mean_m": hmean, "hs_range_m": hrange})
    if not point_rows or not area_rows or not cell_rows:
        raise ValueError("No target audit rows")
    files = {"point_series.csv": encode_csv(point_rows), "area_series.csv": encode_csv(area_rows),
             "area_cells.csv": encode_csv(cell_rows)}
    release_key = hashlib.sha256((pointer["index_sha256"] + sha256(TARGET_PATH) +
                                  "".join(hashlib.sha256(data).hexdigest() for data in files.values())).encode()).hexdigest()
    release = OUTPUT_ROOT / "releases" / release_key[:16]
    release.mkdir(parents=True, exist_ok=True)
    file_refs = {}
    for name, data in files.items():
        path = release / name
        if path.exists() and path.read_bytes() != data:
            raise ValueError(f"Release collision: {path}")
        path.write_bytes(data)
        file_refs[name] = {"path": path.relative_to(ROOT).as_posix(), "sha256": hashlib.sha256(data).hexdigest()}
    summary = {"schema_version": "1.0", "status": "complete", "catalog_path": pointer["index_path"],
        "catalog_sha256": pointer["index_sha256"], "catalog_as_of_utc": catalog["as_of_utc"],
        "target_config_path": TARGET_PATH.relative_to(ROOT).as_posix(), "target_config_sha256": sha256(TARGET_PATH),
        "point_target": {k: v for k, v in point_info.items() if k not in ("i", "j")},
        "area_target": {k: v for k, v in area_info.items() if k != "indices"},
        "cycle_count": len({r["cycle_id"] for r in point_rows}), "valid_time_count": len(point_rows),
        "point_joint_valid_rows": sum(r["joint_valid"] == "true" for r in point_rows),
        "point_missing_rows": sum(r["joint_valid"] != "true" for r in point_rows),
        "point_outside_domain_rows": sum(r["domain_status"] == "outside_domain" for r in point_rows),
        "area_full_joint_coverage_rows": sum(r["joint_valid_cells"] == r["selected_grid_cells"] for r in area_rows),
        "area_missing_cell_times": sum(r["joint_missing_cells"] for r in area_rows),
        "area_outside_domain_rows": sum(r["domain_status"] == "outside_domain" for r in area_rows),
        "primary_candidate_cycles": sorted(PRIMARY),
        "files": file_refs,
        "representativeness_limit": "A 0.5-degree grid cell is a spatial model value, not a point instrument or site-specific operation observation. Neighborhood ranges diagnose sub-grid sensitivity only. Area means use cosine-latitude weights and full grid-aligned cells; the area is a demo geometry, not a real operating boundary.",
    }
    summary_bytes = (json.dumps(summary, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    summary_path = release / "summary.json"
    if summary_path.exists() and summary_path.read_bytes() != summary_bytes:
        raise ValueError(f"Release collision: {summary_path}")
    summary_path.write_bytes(summary_bytes)
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    (OUTPUT_ROOT / "latest.json").write_text(json.dumps({"status": "complete", "schema_version": "1.0",
        "summary_path": summary_path.relative_to(ROOT).as_posix(),
        "summary_sha256": hashlib.sha256(summary_bytes).hexdigest(), "release_key": release_key},
        ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"cycles": summary["cycle_count"], "times": len(point_rows),
        "point_valid": summary["point_joint_valid_rows"], "area_full": summary["area_full_joint_coverage_rows"],
        "area_cells_per_time": area_info["grid_cell_count"], "release": release.name}, ensure_ascii=False))


if __name__ == "__main__":
    main()
