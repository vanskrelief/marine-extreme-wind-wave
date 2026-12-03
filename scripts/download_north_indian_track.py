"""Archive the NOAA IBTrACS North Indian file and verify Phailin's source record.

This acquires historical evidence only. It does not publish a track registry,
change forecasts, or treat merged/interpolated IBTrACS points as source fixes.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import numpy as np
import requests
import xarray as xr


ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "data/raw/track/expanded_history"
PATH = FOLDER / "IBTrACS.NI.v04r01.nc"
METADATA = FOLDER / "IBTrACS.NI.v04r01.source.json"
VALIDATION = FOLDER / "PHAILIN2013.ibtracs_source_validation.json"
URL = (
    "https://www.ncei.noaa.gov/data/"
    "international-best-track-archive-for-climate-stewardship-ibtracs/"
    "v04r01/access/netcdf/IBTrACS.NI.v04r01.nc"
)


def stamp():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def as_text(value):
    return (value.decode("utf-8") if isinstance(value, bytes) else str(value)).strip()


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, value):
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def check_dataset(path):
    with xr.open_dataset(path, engine="h5netcdf") as dataset:
        required = {"sid", "name", "iso_time", "time", "numobs", "lat", "lon", "iflag", "track_type"}
        if not required.issubset(dataset.variables) or dataset.sizes.get("storm", 0) == 0:
            raise ValueError("IBTrACS NetCDF schema is incomplete")
        return dict(dataset.sizes)


def acquire():
    FOLDER.mkdir(parents=True, exist_ok=True)
    if PATH.exists():
        sizes = check_dataset(PATH)
        digest = sha256(PATH)
        if METADATA.exists():
            metadata = json.loads(METADATA.read_text(encoding="utf-8"))
            if metadata["sha256"] != digest:
                raise ValueError("Archived IBTrACS file differs from its source receipt")
            return metadata
        accessed = None
    else:
        staged = PATH.with_suffix(PATH.suffix + ".part")
        for attempt in range(1, 4):
            try:
                with requests.get(URL, stream=True, timeout=(30, 90)) as response:
                    response.raise_for_status()
                    with staged.open("wb") as stream:
                        for block in response.iter_content(1024 * 1024):
                            if block:
                                stream.write(block)
                sizes = check_dataset(staged)
                digest = sha256(staged)
                accessed = stamp()
                staged.replace(PATH)
                break
            except requests.RequestException:
                if attempt == 3:
                    raise
                time.sleep(5 * attempt)
    metadata = {
        "source_url": URL,
        "accessed_utc": accessed,
        "verified_utc": stamp(),
        "sha256": digest,
        "bytes": PATH.stat().st_size,
        "dataset_version": "v04r01",
        "product": "NOAA IBTrACS North Indian basin NetCDF",
        "local_path": PATH.relative_to(ROOT).as_posix(),
        "verification": "NetCDF schema checked",
        "dimensions": sizes,
    }
    write(METADATA, metadata)
    return metadata


def validate_phailin(metadata):
    with xr.open_dataset(PATH, engine="h5netcdf") as dataset:
        candidates = []
        for index, name in enumerate(dataset["name"].values):
            if as_text(name).upper() != "PHAILIN":
                continue
            track = dataset.isel(storm=index)
            count = int(track.numobs.item())
            iso_times = [as_text(value) for value in track.iso_time.values[:count]]
            if any(value.startswith("2013-10-") for value in iso_times):
                candidates.append((index, track, iso_times))
        if len(candidates) != 1:
            raise ValueError("Phailin 2013-10 source record is not unique")
        index, track, iso_times = candidates[0]
        count = len(iso_times)
        times = [datetime.fromisoformat(value).replace(tzinfo=timezone.utc) for value in iso_times]
        latitudes, longitudes = track.lat.values[:count], track.lon.values[:count]
        if len(set(times)) != count or times != sorted(times):
            raise ValueError("Phailin source record times are duplicated or unordered")
        finite = np.isfinite(latitudes) & np.isfinite(longitudes)
        inside = finite & (latitudes >= 0) & (latitudes <= 60) & (longitudes >= 20) & (longitudes <= 100)
        if not inside.all():
            raise ValueError("Phailin source record includes a missing or out-of-domain position")
        start = datetime(2013, 10, 6, tzinfo=timezone.utc)
        end = datetime(2013, 10, 18, 21, tzinfo=timezone.utc)
        providers = {
            name: as_text(track[name].item())
            for name in ("source_nad", "source_wel", "source_usa") if name in track
        }
        points = [{
            "source_time_index_zero_based": i,
            "iso_time_raw": iso_times[i],
            "valid_time_utc": time_value.isoformat().replace("+00:00", "Z"),
            "latitude": float(latitudes[i]), "longitude": float(longitudes[i]),
            "iflag_raw": as_text(track.iflag.values[i]),
            "wmo_agency_raw": as_text(track.wmo_agency.values[i]),
        } for i, time_value in enumerate(times)]
        numeric_times = track.time.values[:count].astype("datetime64[ns]")
        iso_numeric_times = np.asarray([np.datetime64(value) for value in iso_times], dtype="datetime64[ns]")
        delta_ns = np.abs((numeric_times - iso_numeric_times).astype("timedelta64[ns]").astype(np.int64))
        gaps = [(b - a).total_seconds() / 3600 for a, b in zip(times, times[1:])]
        result = {
            "status": "verified", "verified_utc": stamp(),
            "source": metadata,
            "source_storm_index_zero_based": index,
            "sid": as_text(track.sid.item()), "name": as_text(track["name"].item()),
            "season": int(track.season.item()), "track_type": as_text(track.track_type.item()),
            "record_count": count,
            "first_time_utc": points[0]["valid_time_utc"], "last_time_utc": points[-1]["valid_time_utc"],
            "latitude_min_max": [float(latitudes.min()), float(latitudes.max())],
            "longitude_min_max": [float(longitudes.min()), float(longitudes.max())],
            "all_positions_inside_requested_domain": bool(inside.all()),
            "source_time_gap_hours_min_max": [min(gaps), max(gaps)],
            "source_provider_references": providers,
            "time_coordinate_policy": "Use ISO_TIME for exact UTC matching; retain numeric time decode difference diagnostically",
            "max_numeric_time_decode_difference_nanoseconds": int(delta_ns.max()),
            "proposed_window": {
                "start_utc": "2013-10-06T00:00:00Z", "end_utc": "2013-10-18T21:00:00Z",
                "frames": 104, "contains_all_source_records": all(start <= value <= end for value in times),
                "frames_with_ibtracs_merged_records": count,
                "frames_without_ibtracs_merged_records": 104 - count,
            },
            "source_flag_policy": "Preserve IFLAG per point; merged records include source interpolation and are not all independent original fixes",
            "scope": "source_record_validation_only; no_system_track_adapter_or_event_publication",
            "points": points,
        }
    write(VALIDATION, result)
    return result


def main():
    result = validate_phailin(acquire())
    print(json.dumps({key: result[key] for key in (
        "status", "sid", "season", "record_count", "first_time_utc", "last_time_utc",
        "latitude_min_max", "longitude_min_max", "all_positions_inside_requested_domain", "proposed_window",
    )}, ensure_ascii=False))


if __name__ == "__main__":
    main()
