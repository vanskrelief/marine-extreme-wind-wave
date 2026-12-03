"""Re-read an anomalous EDH boundary slice without changing valid archived values."""
from pathlib import Path
from uuid import uuid4
from contextlib import closing
import sys
import json
import numpy as np
import xarray as xr
from numcodecs import blosc
import zarr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.download_south_indian_era5_edh import ARCHIVE, AUDIT, PLAN, planned_tasks, write
from scripts.download_expanded_era5_edh import open_store, native_subset, access_key, STORES
from scripts.edh_cache_integrity import install_decode_guard
from scripts.verify_south_indian_era5 import verify
from src.member_a.download_expanded_climatology import run_lock, require
from src.member_a.trial_download_climatology import sha256
from src.member_a.download_p4_02_boundary import now


def recover():
    task = next(t for t in planned_tasks() if t['task_id'] == '201911-wind')
    final = ROOT / task['target_path']
    marker = json.loads(final.with_name('quarantine.json').read_text(encoding='utf-8'))
    damaged = ROOT / marker['path']
    evidence = AUDIT / '201911_wind_recovery'
    fresh_cache = evidence / ('fresh_cache_' + uuid4().hex)
    report_path = AUDIT / '201911_wind_recovery.json'
    blosc.set_nthreads(1)
    zarr.config.set({'async.concurrency': 6, 'threading.max_workers': 4})
    install_decode_guard()
    with run_lock(ARCHIVE):
        require(sha256(damaged) == marker['sha256'], 'Quarantine hash changed')
        candidate = final.with_suffix('.part')
        require(not final.exists() and not candidate.exists(), 'Candidate or final already exists')
        with xr.open_dataset(damaged, engine='h5netcdf') as opened:
            restored = opened.load().drop_encoding()
        original_u10 = restored.u10.values.copy()
        original_v10 = restored.v10.values.copy()
        missing = ~np.isfinite(original_v10)
        ti, yi, xi = np.where(missing)
        require(int(missing.sum()) == 13920 and np.isfinite(original_u10).all(), 'Unexpected anomaly extent')
        bounds = dict(west=float(restored.longitude.values[xi].min()), east=float(restored.longitude.values[xi].max()),
                      north=float(restored.latitude.values[yi].max()), south=float(restored.latitude.values[yi].min()))
        print('Re-reading the same EDH source through a new cache: ' + json.dumps(bounds), flush=True)
        with closing(open_store('wind', access_key(), cache=fresh_cache)) as remote:
            fresh = native_subset(remote, 2019, 11, 'wind', **bounds, workers=3)
        selector = {'latitude': fresh.latitude, 'longitude': fresh.longitude}
        old_slice = restored.v10.sel(**selector).values
        new_slice = fresh.v10.values
        require(np.isfinite(new_slice).all(), 'Independent source re-read still contains missing v10 values')
        np.testing.assert_array_equal(restored.valid_time, fresh.valid_time)
        valid_slice = np.isfinite(old_slice)
        np.testing.assert_array_equal(new_slice[valid_slice], old_slice[valid_slice])
        np.testing.assert_array_equal(restored.u10.sel(**selector).values, fresh.u10.values)
        restored.v10.loc[selector] = np.where(valid_slice, old_slice, new_slice)
        np.testing.assert_array_equal(restored.u10.values, original_u10)
        np.testing.assert_array_equal(restored.v10.values[~missing], original_v10[~missing])
        require(np.isfinite(restored.v10).all(), 'Missing values remain after exact source restoration')
        evidence.mkdir(parents=True, exist_ok=True)
        source_path = evidence / 'independent_source_slice.nc'
        fresh.to_netcdf(source_path, engine='h5netcdf')
        restored.attrs.update(recovery_method='Exact same EDH source coordinates; fill original missing values only; no interpolation',
                              recovery_source_url=STORES['wind'], recovery_source_slice_sha256=sha256(source_path),
                              recovery_at_utc=now())
        restored.to_netcdf(candidate, engine='h5netcdf', encoding={n: {'zlib': True, 'complevel': 2} for n in ('u10', 'v10')})
        validation = verify(candidate, 2019, 11, 'wind')
        with xr.open_dataset(candidate, engine='h5netcdf') as saved:
            xr.testing.assert_identical(restored, saved.load())
        result = {'status': 'recovered_and_verified', 'recovered_at_utc': now(), 'task_id': task['task_id'],
                  'original_quarantine': marker, 'source_url': STORES['wind'], 'fresh_cache': fresh_cache.relative_to(ROOT).as_posix(),
                  'source_slice_path': source_path.relative_to(ROOT).as_posix(), 'source_slice_sha256': sha256(source_path),
                  'source_slice_bounds': bounds, 'changed_values': int(missing.sum()), 'existing_finite_values_unchanged': True,
                  'u10_unchanged': True, 'interpolation_or_zero_fill': False, 'candidate_path': candidate.relative_to(ROOT).as_posix(),
                  'candidate_sha256': sha256(candidate), 'plan_sha256': sha256(PLAN), 'validation': validation}
        write(report_path, result)
        print(json.dumps({k: result[k] for k in ('status', 'changed_values', 'candidate_path', 'existing_finite_values_unchanged')}), flush=True)


if __name__ == '__main__':
    try:
        recover()
    except Exception as exc:
        sys.exit(f'Independent source recovery stopped: {type(exc).__name__}; no final file committed')
