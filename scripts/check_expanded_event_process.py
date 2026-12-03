"""Independently verify the fixed expanded event process and real browser ZIP."""
import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import sys
from zipfile import ZipFile

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.member_c.vis_reader import VisData

CASE = "expanded-forecast-2026102906"
BASELINE = ROOT / "outputs/expanded_map_step0/expanded-map-20261112-v1"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def checked(path, expected):
    assert sha256(path.read_bytes()).hexdigest() == expected, path
    return path


def close(actual, expected):
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)


def verify(report_path):
    browser = read(report_path)
    assert browser["status"] == "passed"
    release = f'outputs/member_C_expanded_vis_preview_v1/releases/{browser["run_id"]}/manifest.json'
    reader = VisData(release, browser["manifest_sha256"])
    assert reader.run_id == browser["run_id"]
    context = reader.context(CASE)
    summary = reader.summary(CASE)
    regional = reader.regional(CASE)
    baseline = read(BASELINE / "acceptance_cases.json")
    event_id = baseline["expanded"]["selected_event"]
    short_id = browser["step_two"]["absent"]["id"]
    assert event_id == browser["step_one"]["selectedEvent"]["id"]
    event = reader.event_process(CASE, event_id)
    short = reader.event_process(CASE, short_id)
    prior = read(BASELINE / "publication_pointers.json")["expanded"]
    frozen = VisData(prior["manifest_path"], prior["manifest_sha256"])
    fallback = frozen.event_process(CASE, event_id)
    assert fallback["source"] == "recomputed_from_same_release_membership_and_frames"
    analysis_ref = context["source_files"]["expanded_analysis"]
    manifest_path = checked(ROOT / analysis_ref["path"], analysis_ref["sha256"])
    cycle = next(row for row in read(manifest_path)["cycles"] if row["cycle_id"] == "2026102906")
    mask_ref = cycle["files"]["event_masks.nc"]
    source_ref = context["source_files"]["event_timeseries"]
    source = read(checked(ROOT / source_ref["path"], source_ref["sha256"]))
    with xr.open_dataset(checked(manifest_path.parent / mask_ref["path"], mask_ref["sha256"]),
                         engine="h5netcdf") as dataset:
        raw = dataset.load()
    numbers = {event: int(number) for number, event in json.loads(raw.attrs["event_number_mapping"]).items()}
    lat = np.deg2rad(raw.latitude.values)
    half_step = np.deg2rad(.25)
    strip = 6371.0088**2 * (2 * half_step) * (np.sin(lat + half_step) - np.sin(lat - half_step))
    areas = np.broadcast_to(strip[:, None], raw.event_number.values.shape[1:])
    upstream = {(row["event_version_id"], row["valid_time_utc"]): row for row in source}
    for i, region in enumerate(regional):
        frame = raw.isel(valid_time=i)
        stamp = np.datetime_as_string(frame.valid_time.values, unit="s") + "Z"
        assert region["valid_time_utc"] == stamp
        common = frame.analysis_valid.values == 1
        compound = (common & (frame.u10_speed.values >= frame.wind_threshold_ms.values)
                    & (frame.hs.values >= frame.hs_threshold_m.values))
        close(region["analysis_area_km2"], areas[common].sum())
        close(region["joint_exceedance_area_km2"], areas[compound].sum())
        close(region["joint_exceedance_fraction"], areas[compound].sum() / areas[common].sum())
        close(region["wind_peak"]["value"], frame.u10_speed.values[frame.wind_valid.values == 1].max())
        close(region["wave_peak"]["value"], frame.hs.values[frame.wave_valid.values == 1].max())
        for eid, series in ((event_id, event), (short_id, short)):
            row = series["rows"][i]
            assert row["valid_time_utc"] == stamp
            cells = frame.event_number.values == numbers[eid]
            assert row["member_cells"] == int(cells.sum())
            if cells.any():
                assert row["event_status"] == "active"
                expected = (areas[cells].sum(), frame.u10_speed.values[cells].max(), frame.hs.values[cells].max())
                for key, value in zip(("area_km2", "wind_peak_ms", "wave_peak_m"), expected, strict=True):
                    assert row[key] == upstream[eid, stamp][key]
                    close(row[key], value)
            else:
                assert row["event_status"] == "no_event"
                assert (row["area_km2"], row["wind_peak_ms"], row["wave_peak_m"]) == (0, None, None)
        for key in ("area_km2", "wind_peak_ms", "wave_peak_m"):
            close(fallback["rows"][i][key], event["rows"][i][key])
    zip_path = report_path.parent / browser["step_two"]["download"]
    with ZipFile(zip_path) as archive:
        assert archive.testzip() is None
        rows = list(csv.DictReader(archive.read("process_series.csv").decode("utf-8-sig").splitlines()))
        provenance = json.loads(archive.read("provenance.json"))
    assert len(rows) == len(regional) == 25
    assert provenance["context"] == context and provenance["event_id"] == event_id
    assert provenance["event_series_source"] == event["source"]
    assert provenance["window_peaks"] == {"region": summary["domain"], "selected_event": summary["events"][event_id]}
    for i, (row, published, region) in enumerate(zip(rows, event["rows"], regional, strict=True)):
        assert row["event_id"] == event_id and int(row["lead_hours"]) == context["lead_hours"][i]
        for key, value in published.items():
            assert row[key] == ("" if value is None else str(value)), (i, key)
        for key in ("analysis_area_km2", "joint_exceedance_area_km2", "joint_exceedance_fraction",
                    "formal_event_union_area_km2"):
            assert float(row["region_" + key]) == region[key]
        assert float(row["region_wind_peak_ms"]) == region["wind_peak"]["value"]
        assert float(row["region_wave_peak_m"]) == region["wave_peak"]["value"]
    return {"status": "passed", "cycle": "2026102906", "event_id": event_id, "second_event_id": short_id,
            "manifest_sha256": reader.manifest_sha256, "frames_per_event_checked": len(rows),
            "legacy_same_release_recompute": "passed", "zip_sha256": sha256(zip_path.read_bytes()).hexdigest(),
            "sample_frames": [{**event["rows"][i], "regional_joint_area_km2": regional[i]["joint_exceedance_area_km2"],
                               "regional_joint_fraction": regional[i]["joint_exceedance_fraction"]} for i in (0, 6, 22)]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("browser_receipt", type=Path)
    print(json.dumps(verify(parser.parse_args().browser_receipt), indent=2))
