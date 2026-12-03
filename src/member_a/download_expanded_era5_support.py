"""Download ERA5 supporting fields with durable CDS job IDs and serial retries.

The requests contain land/lake fractions, a wave-bathymetry reference and daily
October/November sea-ice cover. They contain no historical wind or wave heights.
"""

from __future__ import annotations

import calendar
from datetime import datetime, timezone
import json
from pathlib import Path
import time
import zipfile

import cdsapi
import numpy as np
import pandas as pd
from requests.exceptions import ConnectionError, Timeout
import xarray as xr

from .trial_download_climatology import ROOT, save_json, sha256


CONTRACT = ROOT / "config/member_a_expanded_ocean_support_v1.json"
ACTIVE = ("accepted", "running")


def now():
    return datetime.now(timezone.utc).isoformat()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def json_file(path):
    return json.loads(path.read_text(encoding="utf-8"))


def tasks_for(contract):
    common = {"product_type": ["reanalysis"],
              "area": contract["area_north_west_south_east"],
              "time": ["00:00"], "data_format": "netcdf", "download_format": "unarchived"}
    reference = {**common, "year": ["2001"], "month": ["10"], "day": ["01"]}
    tasks = [
        {"id": "static_atmos", "request": {**reference, "variable": ["land_sea_mask", "lake_cover"]},
         "variables": ["lsm", "cl"], "times": ["2001-10-01"]},
        {"id": "wave_reference", "request": {**reference, "variable": ["model_bathymetry"]},
         "variables": ["wmb"], "times": ["2001-10-01"]},
    ]
    for year in range(2001, 2021):
        for month in (10, 11):
            days = calendar.monthrange(year, month)[1]
            tasks.append({"id": f"seaice_{year}{month:02d}",
                          "request": {**common, "year": [str(year)], "month": [f"{month:02d}"],
                                      "day": [f"{d:02d}" for d in range(1, days + 1)],
                                      "variable": ["sea_ice_cover"]},
                          "variables": ["ci"],
                          "times": [f"{year}-{month:02d}-{d:02d}" for d in range(1, days + 1)]})
    return tasks


class SupportDownload:
    def __init__(self):
        self.contract = json_file(CONTRACT)
        self.contract_hash = sha256(CONTRACT)
        self.settings = self.contract["era5"]
        self.dataset = self.settings["dataset"]
        self.raw = ROOT / self.settings["raw_root"]
        self.processed = ROOT / self.settings["processed_root"]
        self.output = ROOT / self.contract["audit_root"]
        self.progress_path = self.output / "era5_download_status.json"
        self.tasks = tasks_for(self.contract)
        require(len(self.tasks) == self.settings["expected_request_count"] == 42, "Support request count differs")
        require(self.contract["area_north_west_south_east"] == [60., 100., 0., 180.], "Unexpected support region")
        require(self.settings["historical_years"] == [2001, 2020]
                and self.settings["historical_months"] == [10, 11], "Unexpected historical ice period")

    def progress(self, stage, **extra):
        states = []
        for task in self.tasks:
            p = self.raw / task["id"] / "download_status.json"
            states.append(json_file(p).get("status") if p.exists() else "not_prepared")
        save_json(self.progress_path, dict(stage=stage, updated_at_utc=now(),
                  expected_requests=42, downloaded_files=sum((self.raw/t["id"]/"source.nc").is_file() for t in self.tasks),
                  verified_requests=states.count("verified"), historical_ice_days_expected=1220,
                  variables=["land_sea_mask", "lake_cover", "model_bathymetry", "sea_ice_cover"],
                  forecast_valid_time_ice_available=False, **extra))

    def prepare(self):
        self.output.mkdir(parents=True, exist_ok=True)
        for task in self.tasks:
            folder = self.raw / task["id"]
            folder.mkdir(parents=True, exist_ok=True)
            record = dict(dataset=self.dataset, request=task["request"],
                          contract_path=CONTRACT.relative_to(ROOT).as_posix(), contract_sha256=self.contract_hash)
            path = folder / "request.json"
            if path.exists():
                require(json_file(path) == record, f"Existing request differs: {path}")
            else:
                save_json(path, record)
            if not (folder/"download_status.json").exists():
                save_json(folder/"download_status.json", dict(status="prepared_not_submitted", task_id=task["id"]))
        self.progress("prepared")

    def pause(self, seconds, **extra):
        self.progress("retry_backoff", wait_seconds=seconds, **extra)
        for _ in range(seconds // 30):
            time.sleep(30)
        if seconds % 30:
            time.sleep(seconds % 30)

    def retryable(self, error):
        if isinstance(error, (ConnectionError, Timeout)):
            return True
        message = str(error).lower()
        if "number queued requests" in message or "temporarily limited" in message:
            return True
        response = getattr(error, "response", None)
        return response is not None and (response.status_code in (404, 408, 410, 429) or response.status_code >= 500)

    def discover_active(self, client, request):
        jobs = client.get_jobs(limit=100, status=list(ACTIVE), sortby="-created").json["jobs"]
        for job in jobs:
            if job.get("processID") == self.dataset:
                remote = client.get_remote(job["jobID"])
                if remote.request == request:
                    return job["jobID"]
        return None

    def verify(self, task):
        folder = self.raw / task["id"]
        path = folder / "source.nc"
        require(path.is_file() and path.stat().st_size > 0 and not zipfile.is_zipfile(path), "Expected unarchived nonempty NetCDF")
        digest = sha256(path)
        with xr.open_dataset(path, engine="h5netcdf") as opened:
            source = opened.load()
        require("valid_time" in source.coords, "Source lacks valid_time")
        require(pd.DatetimeIndex(source.valid_time.values).equals(pd.DatetimeIndex(task["times"])), "Daily/reference timestamps differ")
        ice_source_name = None
        if task["variables"] == ["ci"]:
            candidates = [name for name in ("ci", "siconc") if name in source.data_vars]
            require(len(candidates) == 1, "Expected exactly one sea-ice concentration variable (ci or siconc)")
            ice_source_name = candidates[0]
            ice = source[ice_source_name]
            require(ice.attrs.get("GRIB_paramId") == 31
                    and ice.attrs.get("GRIB_shortName") == "ci"
                    and ice.attrs.get("standard_name") == "sea_ice_area_fraction"
                    and ice.attrs.get("units") in ("(0 - 1)", "1"),
                    "Sea-ice variable identity or fraction units differ")
            if ice_source_name != "ci":
                source = source.rename({ice_source_name: "ci"})
        source = source.assign_coords(longitude=source.longitude.values % 360)
        require(len(np.unique(source.longitude.values)) == len(source.longitude), "Duplicate source longitudes")
        latitude, longitude = np.arange(60., -.01, -.5), np.arange(100., 180.01, .5)
        sampled = source[task["variables"]].sel(latitude=latitude, longitude=longitude).copy(deep=True)
        require(dict(sampled.sizes) == {"valid_time": len(task["times"]), "latitude": 121, "longitude": 161}, "Support grid differs")
        for name in task["variables"]:
            require(sampled[name].dims == ("valid_time", "latitude", "longitude"), f"Unexpected dimensions: {name}")
            values = sampled[name].values
            require(not np.isinf(values).any() and np.isfinite(values).any(), f"Invalid support field: {name}")
            if name != "wmb":
                require(np.nanmin(values) >= -1e-6 and np.nanmax(values) <= 1.000001, f"Fraction outside 0-1: {name}")
            else:
                require(sampled[name].attrs.get("units") == "m", "Model bathymetry units must be metres")
        sampled.attrs.update(contract_sha256=self.contract_hash, source_raw_sha256=digest,
                             source_dataset=self.dataset, grid_spacing_degrees=.5,
                             spatial_method="exact coordinate selection; no interpolation",
                             support_role=task["id"], forecast_valid_time_substitution="forbidden",
                             missing_policy="retain NaN; no filling")
        if ice_source_name is not None:
            sampled.attrs.update(source_variable_name=ice_source_name,
                                 standardized_variable_name="ci")
        self.processed.mkdir(parents=True, exist_ok=True)
        target = self.processed / f"{task['id']}.nc"
        if target.exists():
            with xr.open_dataset(target, engine="h5netcdf") as old:
                xr.testing.assert_identical(sampled, old.load())
        else:
            staged = target.with_suffix(".nc.tmp")
            sampled.to_netcdf(staged, engine="h5netcdf")
            with xr.open_dataset(staged, engine="h5netcdf") as check:
                xr.testing.assert_identical(sampled, check.load())
            staged.replace(target)
        require(sha256(path) == digest, "Raw support changed during validation")
        status_path = folder / "download_status.json"
        record = json_file(status_path)
        record.update(status="verified", verified_at_utc=now(), raw_path=path.relative_to(ROOT).as_posix(),
                      raw_sha256=digest, raw_bytes=path.stat().st_size,
                      processed_path=target.relative_to(ROOT).as_posix(), processed_sha256=sha256(target),
                      variables=task["variables"], actual_times=len(task["times"]), grid=[121, 161])
        if ice_source_name is not None:
            record["source_variable_name"] = ice_source_name
            record["standardized_variable_name"] = "ci"
        save_json(status_path, record)

    def receive(self, client, task):
        folder = self.raw / task["id"]
        final, staged = folder/"source.nc", folder/"source.part"
        status_path = folder/"download_status.json"
        record = json_file(status_path)
        if final.exists():
            if record.get("raw_sha256"):
                require(sha256(final) == record["raw_sha256"], "Existing raw support hash differs")
            self.verify(task)
            return
        job_id = record.get("job_id")
        failures = 0
        while not final.exists():
            try:
                if not job_id:
                    job_id = self.discover_active(client, task["request"])
                    if not job_id:
                        job_id = client.submit(self.dataset, task["request"]).request_id
                    record.update(status="submitted", task_id=task["id"], job_id=job_id, submitted_at_utc=now())
                    save_json(status_path, record)
                remote = client.get_remote(job_id)
                require(remote.collection_id == self.dataset and remote.request == task["request"], "Remote request differs from saved contract")
                print(f"{task['id']}: wait/reuse CDS job {job_id}", flush=True)
                while True:
                    state = remote.status
                    self.progress("waiting_for_cds" if state in ACTIVE else "receiving", task_id=task["id"], job_id=job_id, cds_status=state)
                    if state == "successful":
                        break
                    if state in ACTIVE:
                        time.sleep(30)
                        continue
                    try:
                        remote.get_results()
                    except Exception:
                        job_id = None
                        raise
                    raise RuntimeError(f"Unexpected terminal CDS state: {state}")
                remote.download(str(staged))
                require(staged.exists() and staged.stat().st_size > 0 and not zipfile.is_zipfile(staged), "Received empty file or ZIP")
                staged.replace(final)
                record.update(status="downloaded_unverified", job_id=job_id, downloaded_at_utc=now(), raw_sha256=sha256(final))
                save_json(status_path, record)
            except Exception as error:
                if not self.retryable(error):
                    record.update(status="failed", failed_at_utc=now(), error_type=type(error).__name__, error=str(error)[:1000])
                    save_json(status_path, record)
                    raise
                response = getattr(error, "response", None)
                if ((response is not None and response.status_code in (404, 410))
                        or "number queued requests" in str(error).lower() or "temporarily limited" in str(error).lower()):
                    job_id = None
                failures += 1
                record.update(status="retry_backoff", job_id=job_id, retry_count=failures,
                              last_error=str(error)[:1000], updated_at_utc=now())
                save_json(status_path, record)
                self.pause(min(60 * 2 ** min(failures - 1, 4), 900), task_id=task["id"], job_id=job_id)
        self.verify(task)

    def run(self):
        self.prepare()
        try:
            self.progress("connecting_to_cds")
            client = cdsapi.Client(quiet=True, progress=False, delete=False, timeout=60, sleep_max=30).client
            for task in self.tasks:
                self.receive(client, task)
                self.progress("task_verified", task_id=task["id"])
                print(f"{task['id']}: VERIFIED", flush=True)
            require(sha256(CONTRACT) == self.contract_hash, "Support contract changed during download")
            records = [json_file(self.raw/t["id"]/"download_status.json") for t in self.tasks]
            save_json(self.processed/"manifest.json", dict(status="complete", completed_at_utc=now(),
                      contract_path=CONTRACT.relative_to(ROOT).as_posix(), contract_sha256=self.contract_hash,
                      processing_script_path=Path(__file__).relative_to(ROOT).as_posix(), processing_script_sha256=sha256(Path(__file__)),
                      request_count=42, historical_ice_days=1220, forecast_valid_time_ice_available=False, records=records))
            self.progress("complete")
        except Exception as error:
            self.progress("failed", error_type=type(error).__name__, error=str(error)[:1000])
            raise


if __name__ == "__main__":
    SupportDownload().run()
