"""Index month-specific baseline availability for every archived forecast valid time."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import xarray as xr


ROOT = Path(__file__).resolve().parents[2]
CATALOG_POINTER = ROOT / "outputs/member_A_stage3/forecast_catalog/latest.json"
BASELINE_ROOT = ROOT / "data/processed/era5/climatology_2001_2020/baselines"
OUTPUT_ROOT = ROOT / "outputs/member_A_stage3/threshold_availability"
PRIMARY = {"2026092606", "2026092612", "2026092618", "2026092700"}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verified_baselines() -> dict[int, dict]:
    found = {}
    for path in sorted(BASELINE_ROOT.glob("*/manifest.json")):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest.get("status") != "published":
            continue
        nc = path.parent / "thresholds.nc"
        if not nc.is_file() or sha256(nc) != manifest["thresholds_sha256"]:
            raise ValueError(f"Published baseline hash mismatch: {nc}")
        with xr.open_dataset(nc, engine="h5netcdf") as ds:
            months = [int(m) for m in ds.month.values]
            if months != manifest["covered_months"] or ds.attrs.get("baseline_id") != manifest["baseline_id"]:
                raise ValueError(f"Baseline identity/month mismatch: {nc}")
            for field, unit in (("wind_threshold_ms", "m/s"), ("hs_threshold_m", "m")):
                if field not in ds or ds[field].attrs.get("units") != unit:
                    raise ValueError(f"Baseline field/unit mismatch: {nc} {field}")
            for month in months:
                if month in found:
                    # The standalone monthly release takes priority over a multi-month release.
                    if len(months) > 1:
                        continue
                    if found[month]["month_count"] == 1:
                        raise ValueError(f"Ambiguous published baseline for month {month}")
                found[month] = {
                    "baseline_id": manifest["baseline_id"],
                    "manifest_path": path.relative_to(ROOT).as_posix(),
                    "manifest_sha256": sha256(path),
                    "thresholds_path": nc.relative_to(ROOT).as_posix(),
                    "thresholds_sha256": manifest["thresholds_sha256"],
                    "month_count": len(months),
                    "latitude": ds.latitude.values.copy(),
                    "longitude": ds.longitude.values.copy(),
                    "wind_finite": np.isfinite(ds.wind_threshold_ms.sel(month=month).values),
                    "wave_finite": np.isfinite(ds.hs_threshold_m.sel(month=month).values),
                }
    return found


def main() -> None:
    pointer = json.loads(CATALOG_POINTER.read_text(encoding="utf-8"))
    catalog_path = ROOT / pointer["index_path"]
    if sha256(catalog_path) != pointer["index_sha256"]:
        raise ValueError("Forecast catalog pointer hash mismatch")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    baselines = verified_baselines()
    rows = []
    for cycle in sorted(catalog["cycles"], key=lambda item: item["init_time"]):
        if cycle["status"] != "complete":
            continue
        cube_path = ROOT / cycle["cube_path"]
        if sha256(cube_path) != cycle["cube_sha256"]:
            raise ValueError(f"Forecast cube hash mismatch: {cycle['cycle_id']}")
        if sha256(ROOT / cycle["manifest_path"]) != cycle["manifest_sha256"]:
            raise ValueError(f"Forecast manifest hash mismatch: {cycle['cycle_id']}")
        with xr.open_dataset(cube_path, engine="h5netcdf") as cube:
            leads = [int(x) for x in cube.lead_hours.values]
            if leads != cycle["lead_hours_actual"]:
                raise ValueError(f"Lead mismatch: {cycle['cycle_id']}")
            focus = ((cube.latitude.values[:, None] >= 24.0) & (cube.latitude.values[:, None] <= 29.0)
                     & (cube.longitude.values[None, :] >= 127.0) & (cube.longitude.values[None, :] <= 132.0))
            for i, lead in enumerate(leads):
                valid = np.datetime_as_string(cube.valid_time.values[i], unit="s") + "Z"
                parsed = datetime.fromisoformat(valid.replace("Z", "+00:00"))
                init = datetime.fromisoformat(cycle["init_time"].replace("Z", "+00:00"))
                if round((parsed - init).total_seconds() / 3600) != lead:
                    raise ValueError(f"Valid time mismatch: {cycle['cycle_id']} +{lead}")
                month = parsed.month
                wind_valid = cube.wind_valid.values[i] == 1
                wave_valid = cube.wave_valid.values[i] == 1
                joint_valid = cube.joint_valid.values[i] == 1
                if not np.array_equal(joint_valid, wind_valid & wave_valid):
                    raise ValueError(f"Joint mask mismatch: {cycle['cycle_id']} +{lead}")
                baseline = baselines.get(month)
                common = {
                    "cycle_id": cycle["cycle_id"], "is_primary_candidate": str(cycle["cycle_id"] in PRIMARY).lower(),
                    "init_time_utc": cycle["init_time"], "lead_hours": lead,
                    "valid_time_utc": valid, "utc_month": month,
                    "cube_path": cycle["cube_path"], "cube_sha256": cycle["cube_sha256"],
                    "forecast_manifest_sha256": cycle["manifest_sha256"],
                    "wind_valid_cells": int(wind_valid.sum()), "wave_valid_cells": int(wave_valid.sum()),
                    "joint_valid_cells": int(joint_valid.sum()),
                    "focus_joint_valid_cells": int((joint_valid & focus).sum()),
                }
                if baseline is None:
                    rows.append({**common, "baseline_id": "", "baseline_manifest_sha256": "",
                        "baseline_thresholds_sha256": "", "baseline_status": "missing_month_baseline",
                        "wind_threshold_covered_valid_cells": 0, "wave_threshold_covered_valid_cells": 0,
                        "joint_threshold_usable_cells": 0, "joint_threshold_missing_cells": int(joint_valid.sum()),
                        "focus_joint_threshold_usable_cells": 0,
                        "wind_threshold_any_valid_cell_available": "false", "wind_threshold_all_valid_cells_available": "false",
                        "wave_threshold_any_valid_cell_available": "false", "wave_threshold_all_valid_cells_available": "false",
                        "joint_threshold_all_valid_cells_available": "false",
                        "focus_joint_threshold_all_valid_cells_available": "false"})
                    continue
                if not np.array_equal(cube.latitude.values, baseline["latitude"]) or not np.array_equal(cube.longitude.values, baseline["longitude"]):
                    raise ValueError(f"Baseline coordinate mismatch: {cycle['cycle_id']} {baseline['baseline_id']}")
                wind_covered = int((wind_valid & baseline["wind_finite"]).sum())
                wave_covered = int((wave_valid & baseline["wave_finite"]).sum())
                pair_usable = int((joint_valid & baseline["wind_finite"] & baseline["wave_finite"]).sum())
                focus_usable = int((joint_valid & focus & baseline["wind_finite"] & baseline["wave_finite"]).sum())
                rows.append({**common, "baseline_id": baseline["baseline_id"],
                    "baseline_manifest_sha256": baseline["manifest_sha256"],
                    "baseline_thresholds_sha256": baseline["thresholds_sha256"],
                    "baseline_status": "published_month_baseline",
                    "wind_threshold_covered_valid_cells": wind_covered,
                    "wave_threshold_covered_valid_cells": wave_covered,
                    "joint_threshold_usable_cells": pair_usable,
                    "joint_threshold_missing_cells": int(joint_valid.sum()) - pair_usable,
                    "focus_joint_threshold_usable_cells": focus_usable,
                    "wind_threshold_any_valid_cell_available": str(wind_covered > 0).lower(),
                    "wind_threshold_all_valid_cells_available": str(wind_covered == int(wind_valid.sum())).lower(),
                    "wave_threshold_any_valid_cell_available": str(wave_covered > 0).lower(),
                    "wave_threshold_all_valid_cells_available": str(wave_covered == int(wave_valid.sum())).lower(),
                    "joint_threshold_all_valid_cells_available": str(pair_usable == int(joint_valid.sum())).lower(),
                    "focus_joint_threshold_all_valid_cells_available": str(focus_usable == int((joint_valid & focus).sum())).lower()})
    if not rows:
        raise ValueError("No complete forecast valid times")
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    csv_bytes = output.getvalue().encode("utf-8-sig")
    release_hash = hashlib.sha256(csv_bytes).hexdigest()
    release = OUTPUT_ROOT / "releases" / release_hash[:16]
    release.mkdir(parents=True, exist_ok=True)
    csv_path = release / "valid_time_threshold_availability.csv"
    if csv_path.exists() and csv_path.read_bytes() != csv_bytes:
        raise ValueError(f"Release collision: {csv_path}")
    csv_path.write_bytes(csv_bytes)
    by_month = Counter(row["utc_month"] for row in rows)
    by_status = Counter(row["baseline_status"] for row in rows)
    summary = {
        "schema_version": "1.0", "status": "complete", "source_catalog_path": pointer["index_path"],
        "source_catalog_sha256": pointer["index_sha256"],
        "source_catalog_as_of_utc": catalog["as_of_utc"],
        "cycle_count": len({row["cycle_id"] for row in rows}), "valid_time_row_count": len(rows),
        "rows_by_utc_month": {str(k): v for k, v in sorted(by_month.items())},
        "rows_by_baseline_status": dict(by_status),
        "rows_with_full_joint_threshold_coverage": sum(row["joint_threshold_all_valid_cells_available"] == "true" for row in rows),
        "rows_with_partial_joint_threshold_coverage": sum(row["baseline_status"] == "published_month_baseline" and row["joint_threshold_all_valid_cells_available"] == "false" for row in rows),
        "rows_with_full_focus_joint_threshold_coverage": sum(row["focus_joint_threshold_all_valid_cells_available"] == "true" for row in rows),
        "missing_months": sorted({row["utc_month"] for row in rows if row["baseline_status"] == "missing_month_baseline"}),
        "primary_candidate_cycle_ids": sorted(PRIMARY),
        "selection_rule": "UTC valid-time calendar month; standalone published monthly baseline preferred; no adjacent-month substitution or climatology fallback",
        "coverage_rule": "All-available requires finite field threshold at every corresponding forecast-valid cell; full joint coverage requires both thresholds at every forecast joint-valid cell.",
        "csv_path": csv_path.relative_to(ROOT).as_posix(), "csv_sha256": release_hash,
    }
    summary_bytes = (json.dumps(summary, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    summary_path = release / "summary.json"
    if summary_path.exists() and summary_path.read_bytes() != summary_bytes:
        raise ValueError(f"Release collision: {summary_path}")
    summary_path.write_bytes(summary_bytes)
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    (OUTPUT_ROOT / "latest.json").write_text(json.dumps({
        "status": "complete", "schema_version": "1.0",
        "summary_path": summary_path.relative_to(ROOT).as_posix(),
        "summary_sha256": hashlib.sha256(summary_bytes).hexdigest(),
        "csv_path": summary["csv_path"], "csv_sha256": release_hash,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"release": release.name, "cycles": summary["cycle_count"],
        "rows": len(rows), "by_month": summary["rows_by_utc_month"],
        "full_joint": summary["rows_with_full_joint_threshold_coverage"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
