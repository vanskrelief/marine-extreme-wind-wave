"""Recover only the two quarantined North Atlantic tasks, preserving evidence."""
from pathlib import Path
from contextlib import closing
from uuid import uuid4
import json
import os
import shutil
import sys
import numpy as np
import xarray as xr
import zarr
from numcodecs import blosc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.download_north_atlantic_era5_edh import ARCHIVE, AUDIT, PLAN, read, write, run, planned_tasks
from scripts.download_expanded_era5_edh import open_store, access_key, native_subset, STORES
from scripts.edh_cache_integrity import install_decode_guard
from scripts.verify_north_atlantic_era5 import verify
from src.member_a.download_expanded_climatology import require, run_lock
from src.member_a.trial_download_climatology import sha256
from src.member_a.download_p4_02_boundary import now

STATUS = AUDIT / 'recovery_status.json'


def update(stage, **fields):
    write(STATUS, {'status': 'running', 'stage': stage, 'pid': os.getpid(), 'updated_at_utc': now(), **fields})


def prepare():
    blosc.set_nthreads(1)
    zarr.config.set({'async.concurrency': 6, 'threading.max_workers': 4})
    install_decode_guard()
    tasks = {task['task_id']: task for task in planned_tasks()}
    launch = read(AUDIT / 'launch.json')
    require(sha256(PLAN) == launch['plan_sha256'], 'Static plan changed')
    require(shutil.disk_usage(ROOT).free >= 15 * 2**30, 'Less than 15 GiB free')
    with run_lock(ARCHIVE):
        for task_id in ('201710-wind', '200510-wind'):
            task = tasks[task_id]
            final = ROOT / task['target_path']
            candidate = final.with_suffix('.part')
            report_path = AUDIT / (task_id + '_recovery.json')
            if final.exists() or candidate.exists():
                existing = final if final.exists() else candidate
                verify(existing, task['year'], task['month'], 'wind')
                require(report_path.exists(), 'Existing recovery candidate lacks provenance report')
                require(sha256(existing) == read(report_path)['candidate_sha256'], 'Recovery candidate hash changed')
                continue
            marker = read(final.with_name('quarantine.json'))
            original = ROOT / marker['path']
            require(sha256(original) == marker['sha256'] and marker['plan_sha256'] == sha256(PLAN),
                    'Quarantined source or plan identity changed')
            if task_id == '201710-wind':
                update('revalidating_2017_against_documented_corrected_reference')
                validation = verify(original, 2017, 10, 'wind')
                shutil.copyfile(original, candidate)
                require(sha256(candidate) == marker['sha256'], 'Copy changed 2017 export')
                report = {'status': 'revalidated_original_export', 'verified_at_utc': now(),
                          'task_id': task_id, 'original_quarantine': marker,
                          'method': 'byte-identical original EDH export; strictly checked against hash-bound documented 2017 northern source correction and current published union',
                          'changed_values': 0, 'existing_finite_values_unchanged': True,
                          'interpolation_or_zero_fill': False, 'validation': validation}
            else:
                update('reading_fresh_EDH_slice_2005')
                with xr.open_dataset(original, engine='h5netcdf') as opened:
                    restored = opened.load().drop_encoding()
                old_u10, old_v10 = restored.u10.values.copy(), restored.v10.values.copy()
                missing = ~np.isfinite(old_u10)
                ti, yi, xi = np.where(missing)
                require(int(missing.sum()) == 2520 and np.isfinite(old_v10).all(), 'Unexpected 2005 source gap')
                # This source slice is geographic 15..20E, safely indexed by the
                # existing exact-coordinate function; block exports use 375..380.
                bounds = dict(west=float(restored.longitude.values[xi].min() % 360),
                              east=float(restored.longitude.values[xi].max() % 360),
                              north=float(restored.latitude.values[yi].max()),
                              south=float(restored.latitude.values[yi].min()))
                evidence = AUDIT / '200510_wind_recovery'
                cache = evidence / ('fresh_cache_' + uuid4().hex)
                print('Re-reading same EDH source through independent cache: ' + json.dumps(bounds), flush=True)
                with closing(open_store('wind', access_key(), cache=cache)) as remote:
                    fresh = native_subset(remote, 2005, 10, 'wind', **bounds, workers=3)
                fresh = fresh.assign_coords(longitude=fresh.longitude.values + 360)
                selector = {'latitude': fresh.latitude, 'longitude': fresh.longitude}
                old_slice, new_slice = restored.u10.sel(**selector).values, fresh.u10.values
                require(np.isfinite(new_slice).all() and np.isfinite(fresh.v10.values).all(),
                        'Independent EDH source read still incomplete')
                np.testing.assert_array_equal(restored.valid_time, fresh.valid_time)
                valid_slice = np.isfinite(old_slice)
                np.testing.assert_array_equal(old_slice[valid_slice], new_slice[valid_slice])
                np.testing.assert_array_equal(restored.v10.sel(**selector).values, fresh.v10.values)
                restored.u10.loc[selector] = np.where(valid_slice, old_slice, new_slice)
                np.testing.assert_array_equal(restored.u10.values[~missing], old_u10[~missing])
                np.testing.assert_array_equal(restored.v10.values, old_v10)
                require(np.isfinite(restored.u10.values).all(), 'Unrecovered u10 gap')
                evidence.mkdir(parents=True, exist_ok=True)
                source_slice = evidence / 'independent_source_slice.nc'
                fresh.to_netcdf(source_slice, engine='h5netcdf')
                restored.attrs.update(recovery_method='Same-source exact coordinates; fill only original missing u10 values; no interpolation',
                                      recovery_source_url=STORES['wind'], recovery_source_slice_sha256=sha256(source_slice),
                                      recovery_at_utc=now())
                restored.to_netcdf(candidate, engine='h5netcdf',
                                  encoding={n: {'zlib': True, 'complevel': 2} for n in ('u10', 'v10')})
                update('verifying_recovered_2005_export')
                validation = verify(candidate, 2005, 10, 'wind')
                with xr.open_dataset(candidate, engine='h5netcdf') as saved:
                    np.testing.assert_array_equal(saved.u10.values, restored.u10.values)
                    np.testing.assert_array_equal(saved.v10.values, old_v10)
                report = {'status': 'same_source_missing_values_recovered', 'verified_at_utc': now(),
                          'task_id': task_id, 'original_quarantine': marker,
                          'source_url': STORES['wind'], 'fresh_cache': cache.relative_to(ROOT).as_posix(),
                          'source_slice_path': source_slice.relative_to(ROOT).as_posix(),
                          'source_slice_sha256': sha256(source_slice), 'source_slice_geographic_bounds': bounds,
                          'changed_values': int(missing.sum()), 'existing_finite_values_unchanged': True,
                          'v10_unchanged': True, 'interpolation_or_zero_fill': False, 'validation': validation}
            report.update(candidate_path=candidate.relative_to(ROOT).as_posix(),
                          candidate_sha256=sha256(candidate), plan_sha256=sha256(PLAN))
            write(report_path, report)
            print(task_id + ' candidate verified; original quarantine retained', flush=True)


def main():
    prepare()
    update('resume_and_reverify_all_80_archived_files')
    result = run(retry_quarantined=True)
    require(result['status'] == 'complete' and result['verified_files'] == 80 and not result['failed_files'],
            'Archive did not reach complete quality-verified state')
    for task_id in ('200510-wind', '201710-wind'):
        task = next(task for task in planned_tasks() if task['task_id'] == task_id)
        final = ROOT / task['target_path']
        report_path = AUDIT / (task_id + '_recovery.json')
        report = read(report_path)
        receipt = read(final.with_name('receipt.json'))
        require(sha256(final) == report['candidate_sha256'] == receipt['sha256'], 'Committed recovery identity differs')
        receipt['recovery_evidence'] = {'path': report_path.relative_to(ROOT).as_posix(), 'sha256': sha256(report_path)}
        write(final.with_name('receipt.json'), receipt)
    # Bind the recovery evidence in the dynamic manifest as well.
    manifest_path = ARCHIVE / 'download_manifest.json'
    manifest = read(manifest_path)
    for row in manifest['files']:
        if (row['year'], row['month'], row['kind']) in ((2005, 10, 'wind'), (2017, 10, 'wind')):
            row['recovery_evidence'] = read((ROOT / row['path']).with_name('receipt.json'))['recovery_evidence']
    write(manifest_path, manifest)
    write(STATUS, {'status': 'complete', 'pid': os.getpid(), 'updated_at_utc': now(),
                   'verified_files': 80, 'failed_files': 0, 'scope': 'data recovery and quality verification only; no integration'})


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        write(STATUS, {'status': 'failed', 'updated_at_utc': now(), 'error_type': type(exc).__name__,
                       'http_status': getattr(exc, 'status', None),
                       'local_quality_error': str(exc) if isinstance(exc, (AssertionError, ValueError)) else None})
        sys.exit('North Atlantic source recovery stopped: ' + type(exc).__name__)
