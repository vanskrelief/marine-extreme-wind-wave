"""Seal or recheck the Step 0 snapshots and the pinned regression data."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.member_c.stage2_v2_reader import load_stage2_v2
from src.member_c.vis_reader import VisData

POINTERS = {
    "history": "outputs/member_C_stage2_v2/handoff_v2_r02/index.json",
    "vis": "outputs/member_B_vis_v1/latest.json",
    "expanded": "outputs/member_C_expanded_vis_preview_v1/preview_entry.json",
    "live_expanded": "outputs/member_B_expanded_forecasts/cycles.json",
    "live_small_domain": "config/forecast_active_source.json",
}
MUIFA = "WWF-2022-3f5471122408f673"
SHARED = "WWF-2024-b9cb510de45ae0ca"
EXPANDED = "expanded-forecast-2026102906"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check(condition, message):
    if not condition:
        raise ValueError(message)


def checked(path, expected):
    check(digest(path) == expected, f"SHA-256 mismatch: {path}")
    return path


def peak(field, selection):
    filtered = field.where(selection)
    value = float(filtered.max())
    occurrences = []
    for frame, y, x in np.argwhere(filtered.values == value):
        occurrences.append({
            "frame_index": int(frame),
            "valid_time_utc": np.datetime_as_string(field.valid_time.values[frame], unit="s") + "Z",
            "latitude_index": int(y), "longitude_index": int(x),
            "latitude": float(field.latitude.values[y]), "longitude": float(field.longitude.values[x]),
        })
    return {"value": value, "unit": field.attrs["units"], "occurrences": occurrences}


def history_results(catalog, vis):
    data = load_stage2_v2(ROOT / POINTERS["history"])
    event, _, original = data.load_event_source(MUIFA)
    check(event["canonical_case_id"] == "MUIFA202212", "Muifa case changed")
    check(original["event_id"] == "MUIFA202212-C001", "Muifa source changed")
    check(catalog["references"]["catalog"]["sha256"] == digest(ROOT / catalog["references"]["catalog"]["path"]),
          "History catalog changed")
    shared, _, shared_source = data.load_event_source(SHARED)
    check({r["case_id"] for r in shared["source_members"]} == {"BEBINCA202413", "PULASAN202414"},
          "Shared history membership changed")
    check(shared_source["event_id"] == "BEBINCA202413-C001", "Canonical history route changed")
    cid = "history-MUIFA202212"
    ctx = vis.context(cid)
    check(ctx["source_run_id"] == event["canonical_source_run_id"], "Muifa data source changed")
    axes = vis.map_axes(cid)
    check(len(axes["valid_time"]) == 64 and ctx["spatial_domain"]["center_bounds"] == [118, 20, 132, 34],
          "Muifa axes or coverage changed")
    check(vis.select_point(cid, 134, 27)["status"] == "out_of_domain", "History coverage accepted an outside click")
    point = vis.select_point(cid, 125, 27)
    point = vis.point(cid, point["grid_latitude_index"], point["grid_longitude_index"])
    path = ROOT / vis.manifest_path
    folder = path.parent / "contexts" / cid
    with xr.open_dataset(folder / "frames.nc", engine="h5netcdf") as frames, \
            xr.open_dataset(folder / "membership.nc", engine="h5netcdf") as membership:
        peaks = {"domain": {}, "event": {}, "point": {}}
        for name, field in (("wind", "u10_speed"), ("wave", "hs")):
            valid = frames[f"{name}_valid"] == 1
            at_point = (frames.latitude == 27) & (frames.longitude == 125)
            member = membership.member.sel(event=MUIFA) == 1
            for scope, mask in (("domain", valid), ("event", valid & member), ("point", valid & at_point)):
                peaks[scope][name] = peak(frames[field], mask)
        summary = vis.summary(cid)
        for name in ("wind", "wave"):
            check(peaks["domain"][name] == summary["domain"][f"{name}_peak"], "Muifa domain peak changed")
            check(peaks["event"][name] == summary["events"][MUIFA][f"{name}_peak"], "Muifa event peak changed")
            point_stats = point["statistics"][name]
            check(peaks["point"][name]["value"] == point_stats["maximum"], "Muifa point peak changed")
    check(round(peaks["domain"]["wind"]["value"], 2) == 25.32 and
          round(peaks["event"]["wave"]["value"], 2) == 7.53, "Muifa reference peaks changed")
    return {
        "muifa": {"case_id": ctx["case_id"], "catalog_id": MUIFA, "source_event_id": original["event_id"],
                  "source_run_id": ctx["source_run_id"], "window": ctx["time_window"],
                  "bounds": ctx["spatial_domain"], "point": point["sample_coordinates"], "peaks": peaks},
        "history_multiple_sources": {
            "catalog_id": SHARED, "canonical_case_id": shared["canonical_case_id"],
            "members": shared["source_members"],
            "windows": {r["case_id"]: vis.context("history-" + r["case_id"])["time_window"]
                        for r in shared["source_members"]},
        },
    }


def point_at(vis, cid, lon, lat, frame):
    sample = vis.select_point(cid, lon, lat)
    point = vis.point(cid, sample["grid_latitude_index"], sample["grid_longitude_index"])
    return {"sample": point["sample_coordinates"], "row": point["series"][frame]}


def verify_zip(bundle, vis, ctx):
    evidence = bundle / "evidence"
    browser = read(evidence / "integrated_browser_event_validation.json")
    check(browser["status"] == "passed" and browser["manifest_sha256"] == vis.manifest_sha256 and
          browser["step_zero"]["history"]["catalog_id"] == MUIFA and
          browser["step_zero"]["history"]["shared_event"]["catalog_id"] == SHARED and
          browser["step_zero"]["zeroEvent"]["cycle"] == "2026110200", "Browser evidence is incomplete or belongs to a different run")
    with ZipFile(evidence / browser["point_export"]) as archive:
        check(archive.testzip() is None, "ZIP CRC check failed")
        check(set(archive.namelist()) == {"point_series.csv", "point_statistics.csv", "point_series.svg", "provenance.json"},
              "Point ZIP members changed")
        rows = list(csv.DictReader(archive.read("point_series.csv").decode("utf-8-sig").splitlines()))
        provenance = json.loads(archive.read("provenance.json"))
    expected_times = vis.map_axes(EXPANDED)["valid_time"]
    check(len(rows) == 25 and [r["valid_time_utc"] for r in rows] == expected_times, "ZIP timestamps changed")
    check(provenance["context"]["units"] == ctx["units"], "ZIP units changed")
    cell = vis.select_point(EXPANDED, 100, 0)
    point_rows = vis.point(EXPANDED, cell["grid_latitude_index"], cell["grid_longitude_index"])["series"]
    for i, (row, expected) in enumerate(zip(rows, point_rows, strict=True)):
        check((float(row["longitude"]), float(row["latitude"])) == (100, 0) and row["cycle_id"] == "2026102906" and
              row["context_id"] == EXPANDED and row["manifest_sha256"] == vis.manifest_sha256 and
              row["dataset_version"] == vis.run_id and int(row["lead_hours"]) == i * 3, "ZIP provenance changed")
        for field in ("u10_speed", "hs", "wind_threshold_ms", "hs_threshold_m"):
            value = row[field]
            check((value == "" and expected[field] is None) or
                  (value != "" and float(value) == expected[field]), f"ZIP {field} changed at frame {i}")
    return {"filename": browser["point_export"], "rows": len(rows), "units": ctx["units"],
            "first_row": rows[0], "last_row": rows[-1]}


def forecast_results(vis, expanded, bundle):
    zero = "forecast-2026110200"
    context = vis.context(zero)
    regional = vis.regional(zero)
    check(len(regional) == 25 and not vis.summary(zero)["events"] and
          all(r["n_analysis_valid"] > 0 and r["active_event_family_count"] == 0 for r in regional) and
          any(r["joint_exceedance_area_km2"] > 0 for r in regional), "Zero-event fixture changed")
    cid = EXPANDED
    ctx = expanded.context(cid)
    events = expanded.summary(cid)["events"]
    times = expanded.map_axes(cid)["valid_time"]
    check(len(events) == 15 and len(times) == 25 and ctx["grid"]["shape"] == [121, 161] and
          ctx["spatial_domain"]["bounds"] == [100, 0, 180, 60], "Expanded window, grid or event count changed")
    coverage = ctx["coverage_by_time"]
    check([coverage[i]["utc_month"] for i in (21, 22)] == [10, 11] and
          times[21:23] == ["2026-10-31T21:00:00Z", "2026-11-01T00:00:00Z"], "Cross-month boundary changed")
    east = point_at(expanded, cid, 179.94, 30, 22)
    check(east == point_at(expanded, cid, -180, 30, 22), "Wrapped east boundary changed")
    check(east["sample"] == {"longitude": 180, "latitude": 30}, "East edge snapped to another cell")
    check(expanded.select_point(cid, 180.4, 30)["status"] == "out_of_domain", "Outside east edge was accepted")
    southwest = point_at(expanded, cid, 100.09, .09, 22)
    check(southwest["sample"] == {"longitude": 100, "latitude": 0}, "Southwest edge snapped to another cell")
    first = next(iter(events))
    folder = (ROOT / expanded.manifest_path).parent / "contexts" / cid
    with xr.open_dataset(folder / "membership.nc", engine="h5netcdf") as members:
        active = np.flatnonzero(members.member.sel(event=first).any(("latitude", "longitude")).values)
    no_wave = point_at(vis, zero, 118, 34, 0)
    no_p95 = point_at(vis, zero, 120.5, 33.5, 0)
    check(no_wave["row"]["wind_valid"] == 1 and no_wave["row"]["wave_valid"] == 0 and
          no_wave["row"]["hs"] is None and no_wave["row"]["compound_state"] == 0, "Wind-only case changed")
    check(no_p95["row"]["joint_valid"] == 1 and no_p95["row"]["analysis_valid"] == 0 and
          no_p95["row"]["hs_threshold_m"] is None, "Missing-cell threshold case changed")
    return {
        "expanded": {"context": ctx, "event_ids": list(events), "selected_event": first,
                     "selected_event_peaks": events[first], "selected_event_active_frames": active.tolist(),
                     "east": east, "southwest": southwest, "point_zip": verify_zip(bundle, expanded, ctx)},
        "valid_zero_event": {"context": context, "event_count": 0, "regional": regional},
        "valid_wind_missing_wave": no_wave, "valid_physics_missing_wave_p95": no_p95,
        "missing_month_p95": {
            "cycle": "2026092800", "providers": [9], "first_missing_valid_utc": "2026-10-01T00:00:00Z",
            "expected_status": "missing_month_baseline", "joint_physical_cells": 694, "analysis_cells": 0,
            "check": "tests.test_member_b_forecast_adapter.ForecastAdapterTests.test_real_cross_month_missing_october",
        },
    }


def capture_references(bundle):
    pointers = {name: read(ROOT / path) for name, path in POINTERS.items()}
    write(bundle / "publication_pointers.json", pointers)
    references = {POINTERS["history"]}
    refs = dict(pointers["live_expanded"]["cycles"], vis=pointers["vis"], expanded=pointers["expanded"],
                association=pointers["live_small_domain"]["typhoon_association_v2"])
    for ref in refs.values():
        checked(ROOT / ref["manifest_path"], ref["manifest_sha256"])
        references.add(ref["manifest_path"])
    live = pointers["live_small_domain"]
    checked(ROOT / live["contract_path"], live["contract_sha256"])
    references.add(live["contract_path"])
    small_domain = read(ROOT / live["contract_path"])["source"]
    checked(ROOT / small_domain["entry"], small_domain["manifest_sha256"])
    references.add(small_domain["entry"])
    for name in (
        "data/processed/era5/expanded_climatology/n00_n60_e100_e180/v1/baseline/manifest.json",
        "data/forecast/ecmwf_ifs/2026092800/manifest.json", "data/forecast/ecmwf_ifs/2026092800/forecast_cube.nc",
        "中期备份/config/forecast_active_source.json", "deliverables/vis-08-20261106-v5/package_receipt.json",
        "deliverables/p4-v11-20261109-rc2/package_receipt.json",
    ):
        references.add(name)
    for ref in pointers["history"]["references"].values():
        references.add(ref["path"])
    contract = read(ROOT / "config/member_b_stage3_contract_v1.json")
    references.add(contract["baseline_references"][0]["path"])
    for name, cids in (("vis", ["history-MUIFA202212", "forecast-2026110200",
                               "history-BEBINCA202413", "history-PULASAN202414"]), ("expanded", [EXPANDED])):
        ref = pointers[name]
        data = VisData(ref["manifest_path"], ref["manifest_sha256"])
        for cid in cids:
            for source in data.context(cid)["source_files"].values():
                checked(ROOT / source["path"], source["sha256"])
                references.add(source["path"])
    return {p: digest(ROOT / p) for p in sorted(references)}


def source_snapshot(bundle):
    names = list(ROOT.glob("requirements*.txt"))
    names.extend((ROOT / "requirements/legacy").glob("*.txt"))
    names += [ROOT / p for p in ("run_project.bat", ".python-version", ".streamlit/config.toml")]
    for directory in ("src", "assets", "config", "scripts", "tests"):
        names += [p for p in (ROOT / directory).rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    with ZipFile(bundle / "development_source.zip", "x", compression=ZIP_DEFLATED) as archive:
        for path in sorted(names):
            archive.write(path, path.relative_to(ROOT).as_posix())


def run(bundle, seal):
    manifest_path = bundle / "manifest.json"
    if seal:
        check(not manifest_path.exists(), "Use a new directory to seal another baseline")
        refs = capture_references(bundle)
    else:
        manifest = read(manifest_path)
        refs = manifest["workspace_references"]
        artifacts = {p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file() and p != manifest_path}
        check(artifacts == set(manifest["artifacts"]), "Frozen artifact inventory differs")
        for name, sha in manifest["artifacts"].items():
            checked(bundle / name, sha)
        for name, sha in refs.items():
            checked(ROOT / name, sha)
    pointers = read(bundle / "publication_pointers.json")
    vis, expanded = (VisData(pointers[name]["manifest_path"], pointers[name]["manifest_sha256"])
                     for name in ("vis", "expanded"))
    result = {**history_results(pointers["history"], vis), **forecast_results(vis, expanded, bundle)}
    if seal:
        source_snapshot(bundle)
        write(bundle / "acceptance_cases.json", result)
        write(manifest_path, {
            "id": bundle.name, "entry": "run_project.bat -> src/member_c/app.py",
            "workspace_references": refs,
            "artifacts": {p.relative_to(bundle).as_posix(): digest(p)
                          for p in sorted(bundle.rglob("*")) if p.is_file()},
        })
    else:
        check(result == read(bundle / "acceptance_cases.json"), "Recomputed acceptance values differ from snapshot")
    print(f"{bundle.name}: pinned data and browser ZIP passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--seal", action="store_true")
    args = parser.parse_args()
    run(args.directory.resolve(), args.seal)
