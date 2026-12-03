"""Independently re-read the incomplete 2017-10 northern EDH wind export.

Keep the original raw file and published products immutable; write a versioned
corrected source and exact-value evidence for subsequent integration.
"""
from pathlib import Path
import sys
import numpy as np
import xarray as xr
import zarr
from numcodecs import blosc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.download_expanded_era5_edh import native_subset, open_store, access_key, STORES
from scripts.edh_cache_integrity import install_decode_guard, quarantine_truncated_cache
from scripts.download_southeast_pacific_era5_edh import write, read, AUDIT
from scripts.verify_southwest_pacific_era5 import _schema
from src.member_a.trial_download_climatology import sha256, check_times, check_grid
from src.member_a.download_expanded_climatology import require, run_lock
from src.member_a.download_p4_02_boundary import now

OLD = ROOT / 'data/raw/era5/expanded_climatology/n00_n60_e220_e280/v1/2017/10/wind/source.nc'
NEW = OLD.parent / 'corrections/edh-reread-20261119/source.nc'
REPORT = AUDIT / 'north_reference_repair.json'
STATUS = AUDIT / 'reference_recovery_status.json'
CACHE = AUDIT / 'independent_north_recovery_cache'


def run():
    blosc.set_nthreads(1)
    zarr.config.set({'async.concurrency': 6, 'threading.max_workers': 4})
    install_decode_guard()
    quarantine_truncated_cache(CACHE, AUDIT / 'reference_recovery_truncated_cache')
    with run_lock(NEW.parent):
        old_hash = sha256(OLD)
        require(old_hash == read(OLD.with_name('receipt.json'))['sha256'], 'Original reference hash changed')
        write(STATUS, {'status': 'running', 'stage': 'independent_EDH_north_reread', 'updated_at_utc': now()})
        if NEW.is_file():
            with xr.open_dataset(NEW, engine='h5netcdf') as ds:
                corrected = ds.load()
        else:
            print('Reading fresh EDH north 2017-10 wind; original data retained', flush=True)
            with open_store('wind', access_key(), cache=CACHE) as source:
                corrected = native_subset(source, 2017, 10, 'wind', west=220., east=280., north=60., south=0., workers=3)
            require(all(np.isfinite(corrected[n]).all() for n in ('u10', 'v10')), 'Independent export still incomplete')
            stage = NEW.with_suffix('.part')
            corrected.to_netcdf(stage, engine='h5netcdf', encoding={n: {'zlib': True, 'complevel': 2} for n in ('u10', 'v10')})
            stage.replace(NEW)
        check_times(corrected, 2017, 10, 'north recovery')
        check_grid(corrected, np.arange(60., -.01, -.25), np.arange(220., 280.01, .25), 'north recovery')
        _schema(corrected, 'wind', 'north recovery')
        stats = {}
        with xr.open_dataset(OLD, engine='h5netcdf') as old:
            for name in ('u10', 'v10'):
                a, b = old[name].values, corrected[name].values
                require(np.array_equal(old.valid_time, corrected.valid_time), 'UTC coordinates changed')
                good = np.isfinite(a)
                require(np.isfinite(b).all(), 'Recovered wind remains incomplete')
                require(np.array_equal(a[good], b[good]), 'Independent re-read changed existing finite values')
                stats[name] = {'old_missing': int((~good).sum()), 'new_missing': 0,
                               'existing_finite_values_unchanged': True}
        report = {'status': 'verified_complete_reference', 'verified_at_utc': now(),
                  'year': 2017, 'month': 10, 'kind': 'wind',
                  'source_url': STORES['wind'], 'original_path': OLD.relative_to(ROOT).as_posix(),
                  'original_sha256': old_hash, 'corrected_path': NEW.relative_to(ROOT).as_posix(),
                  'corrected_sha256': sha256(NEW), 'corrected_bytes': NEW.stat().st_size,
                  'method': 'independent fresh-cache EDH exact-coordinate full-month re-read; no interpolation or zero fill',
                  'variables': stats, 'original_raw_and_published_products_modified': False,
                  'downstream_monthly_cube_and_threshold_rebuild_required': True}
        write(REPORT, report)
        write(NEW.with_name('receipt.json'), {'sha256': report['corrected_sha256'], 'source_url': STORES['wind'],
                                             'bytes': report['corrected_bytes'], 'recovery_evidence': REPORT.relative_to(ROOT).as_posix()})
        write(STATUS, {'status': 'complete', 'updated_at_utc': now(), 'evidence': REPORT.relative_to(ROOT).as_posix()})
        print('Verified fresh source: ' + str(stats), flush=True)


if __name__ == '__main__':
    try:
        run()
    except Exception as error:
        write(STATUS, {'status': 'failed', 'updated_at_utc': now(), 'error_type': type(error).__name__})
        sys.exit('Reference re-read stopped: ' + type(error).__name__)
