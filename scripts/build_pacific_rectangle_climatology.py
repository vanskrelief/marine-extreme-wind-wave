"""Merge both southern tiles and recompute new/corrected monthly climatology.

Existing immutable products remain intact. Recompute exactly the new southern
cells and the documented October source-gap cells, with independent rank checks.
"""
from pathlib import Path
import sys
import gc
from tempfile import TemporaryDirectory
import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import pacific_rectangle_domain as d
from scripts.build_southwest_pacific_climatology import save, ref
from src.member_a import build_expanded_climatology as c
from src.member_a.download_expanded_climatology import run_lock
from src.member_b.vis_publish import read, write, digest

OLD = ROOT / 'data/processed/era5/expanded_climatology/s60_n60_e100_e280_lshape/v1'
RAW = ROOT / 'data/raw/era5/expanded_climatology'
AUDIT = ROOT / 'outputs/pacific_rectangle'
NEW = (d.LAT[:, None] < 0) & (d.LON[None, :] > 180)


def fields_from_components(ds):
    ds['u10_speed'] = np.hypot(ds.u10, ds.v10)
    ds.u10_speed.attrs = {'units': 'm/s'}
    ds['wind_valid'] = (np.isfinite(ds.u10) & np.isfinite(ds.v10)).astype('uint8')
    ds['wave_valid'] = np.isfinite(ds.hs).astype('uint8')
    ds['joint_valid'] = ds.wind_valid & ds.wave_valid


def build():
    AUDIT.mkdir(parents=True, exist_ok=True)
    observed = {}
    def checked(path, expected=None):
        key = path.relative_to(ROOT).as_posix()
        actual = digest(path)
        c.require(expected is None or actual == expected, 'Source hash changed: ' + key)
        observed[key] = actual
        return {'path': key, 'sha256': actual}
    with run_lock(d.OUTPUT):
        old_manifest = read(OLD / 'baseline/manifest.json')
        checked(OLD / 'baseline/manifest.json')
        checked(OLD / 'baseline/thresholds.nc', old_manifest['thresholds_sha256'])
        repair_path = ROOT / 'outputs/member_A_southeast_pacific_era5_edh/north_reference_repair.json'
        repair = read(repair_path)
        checked(repair_path)
        corrected_path = ROOT / repair['corrected_path']
        checked(corrected_path, repair['corrected_sha256'])
        original_path = ROOT / repair['original_path']
        checked(original_path, repair['original_sha256'])
        north_lat = d.LAT[d.LAT >= 0]
        north_lon = d.LON[d.LON >= 220]
        with xr.open_dataset(corrected_path, engine='h5netcdf') as opened:
            corrected = opened[['u10', 'v10']].sel(latitude=north_lat, longitude=north_lon).load()
        with xr.open_dataset(original_path, engine='h5netcdf') as opened:
            original = opened[['u10', 'v10']].sel(latitude=north_lat, longitude=north_lon).load()
        missing = ~np.isfinite(original.u10.values)
        c.require(np.isfinite(corrected.u10).all() and np.isfinite(corrected.v10).all(), 'Correction incomplete')
        np.testing.assert_array_equal(original.u10.values[~missing], corrected.u10.values[~missing])
        np.testing.assert_array_equal(original.v10, corrected.v10)
        repaired_cells = np.zeros(NEW.shape, bool)
        repaired_cells[:121, 240:] = missing.any(axis=0)
        del original
        old_base = xr.open_dataset(OLD / 'baseline/thresholds.nc', engine='h5netcdf').load()
        result = old_base.copy(deep=True)
        result.attrs.update(domain_id=d.DOMAIN, baseline_id=d.BASELINE_ID, coverage_geometry='rectangle',
                            source_correction='2017-10 northern u10 source gap filled from exact EDH re-read')
        result['domain_covered'] = (('latitude', 'longitude'), d.COVERED.astype('uint8'))
        sources = {}
        for tile in ('s60_n00_e180_e220', 's60_n00_e220_e280'):
            path = RAW / tile / 'v1/download_manifest.json'
            manifest = read(path)
            c.require(manifest['status'] == 'complete' and manifest['verified_files'] == 80 and not manifest['failed_files'],
                      'Southern source archive not complete')
            checked(path)
            sources[tile] = {(r['year'], r['month'], r['kind']): r for r in manifest['files']}
            c.require(set(sources[tile]) == {(y, m, k) for y in c.YEARS for m in c.MONTHS for k in ('wind', 'wave')},
                      'Southern source tasks differ')
        monthly, validation_months = {}, {}
        for mi, month in enumerate(c.MONTHS):
            changed = NEW | (repaired_cells if month == 10 else False)
            npoints = int(changed.sum())
            with TemporaryDirectory(prefix=f'.samples-m{month}-', dir=d.OUTPUT) as tmp:
                shape = (20, c.TIMES[month], npoints)
                wind = np.memmap(Path(tmp) / 'wind.dat', mode='w+', dtype='float32', shape=shape)
                wave = np.memmap(Path(tmp) / 'wave.dat', mode='w+', dtype='float32', shape=shape)
                for yi, year in enumerate(c.YEARS):
                    key = f'{year}-{month:02d}'
                    old_path = c.expected_sample_path(OLD, year, month)
                    old_ref = checked(old_path, old_manifest['monthly'][key]['cube']['sha256'])
                    with xr.open_dataset(old_path, engine='h5netcdf') as opened:
                        merged = opened.load()
                    refs = {'old_union': old_ref}
                    for tile, west, east in (('s60_n00_e180_e220', 180, 220), ('s60_n00_e220_e280', 220, 280)):
                        longitude = d.LON[(d.LON > west) & (d.LON <= east)]
                        for kind, names in (('wind', ('u10', 'v10')), ('wave', ('swh',))):
                            row = sources[tile][year, month, kind]
                            path = ROOT / row['path']
                            refs[tile + '/' + kind] = checked(path, row['sha256'])
                            with xr.open_dataset(path, engine='h5netcdf') as raw:
                                for name in names:
                                    dest = 'hs' if name == 'swh' else name
                                    merged[dest].loc[dict(latitude=d.LAT[d.LAT < 0], longitude=longitude)] = raw[name].sel(
                                        latitude=d.LAT[d.LAT < 0], longitude=longitude).values
                    if (year, month) == (2017, 10):
                        refs['northern_correction'] = ref(corrected_path)
                        for name in ('u10', 'v10'):
                            existing = merged[name].sel(latitude=north_lat, longitude=north_lon).values
                            good = np.isfinite(existing)
                            np.testing.assert_array_equal(existing[good], corrected[name].values[good])
                            merged[name].loc[dict(latitude=north_lat, longitude=north_lon)] = corrected[name].values
                    fields_from_components(merged)
                    merged['domain_covered'] = (('latitude', 'longitude'), d.COVERED.astype('uint8'))
                    merged.attrs.update(domain_id=d.DOMAIN, coverage_geometry='rectangle', timezone='UTC',
                                        source_correction_applied=int((year, month) == (2017, 10)))
                    c.check_sample_schema(merged, year, month, d.LAT, d.LON)
                    c.validate_sample_values(merged, key)
                    with xr.open_dataset(old_path, engine='h5netcdf') as old:
                        for name in (*c.PHYSICAL_FIELDS, *c.MASK_FIELDS):
                            allowed = NEW.copy()
                            if (year, month) == (2017, 10) and name in ('u10', 'u10_speed', 'wind_valid', 'joint_valid'):
                                allowed |= repaired_cells
                            np.testing.assert_array_equal(merged[name].values[:, ~allowed], old[name].values[:, ~allowed],
                                                          err_msg=f'Unexpected old-domain change: {key}/{name}')
                    path = c.expected_sample_path(d.OUTPUT, year, month)
                    save(merged, path)
                    monthly[key] = {'cube': ref(path), 'sources': refs}
                    wind[yi] = merged.u10_speed.values[:, changed]
                    wave[yi] = merged.hs.values[:, changed]
                    wind.flush(); wave.flush()
                    write(AUDIT / 'build_status.json', {'status': 'running', 'stage': 'monthly_merge', 'last_month': key,
                                                       'completed_cubes': len(monthly), 'target_cubes': 40})
                    print(key + ' merged; old values preserved outside documented repair', flush=True)
                    del merged
                    gc.collect()
                errors = {name: 0. for name in c.QUANTILE_FIELDS}
                for start in range(0, npoints, 512):
                    stop = min(start + 512, npoints)
                    w = np.asarray(wind[:, :, start:stop])[:, :, None, :]
                    h = np.asarray(wave[:, :, start:stop])[:, :, None, :]
                    actual, independent = c.tile_fields(w, h), c.independent_tile_fields(w, h)
                    for name in c.FIELD_DTYPES:
                        if name in c.QUANTILE_FIELDS:
                            errors[name] = max(errors[name], c.compare_quantile(actual[name], independent[name], name))
                        else:
                            c.compare_other_field(actual[name], independent[name], name, name)
                        flat_indices = np.flatnonzero(changed)[start:stop]
                        result[name].values[mi].flat[flat_indices] = actual[name].ravel()
                    print(f'month {month}: independent quantile check {stop}/{npoints}', flush=True)
                    write(AUDIT / 'build_status.json', {'status': 'running', 'stage': 'independent_quantiles',
                                                       'month': month, 'checked_points': stop, 'target_points': npoints})
                for name in c.FIELD_DTYPES:
                    np.testing.assert_array_equal(result[name].values[mi][~changed], old_base[name].values[mi][~changed])
                validation_months[str(month)] = {'independent_recomputed_cells': npoints, 'new_cells': int(NEW.sum()),
                                                 'corrected_old_cells': int(repaired_cells.sum()) if month == 10 else 0,
                                                 'quantile_max_absolute_errors': errors, 'other_old_cells_exact': True}
                del w, h
                wind._mmap.close(); wave._mmap.close()
                del wind, wave
                gc.collect()
        checked(Path(__file__))
        checked(ROOT / 'scripts/pacific_rectangle_domain.py')
        for path, expected in observed.items():
            c.require(digest(ROOT / path) == expected, 'Source changed during build: ' + path)
        save(result, d.BASELINE / 'thresholds.nc')
        validation = {'status': 'passed', 'months': validation_months, 'coverage': d.describe(),
                      'old_source_correction_applied': True, 'all_other_old_samples_and_thresholds_exact': True,
                      'correction_grid_cells': int(repaired_cells.sum()), 'independent_rank_verification': True}
        write(d.BASELINE / 'manifest.json', {'status': 'published', 'baseline_id': d.BASELINE_ID, 'covered_months': [10, 11],
              'thresholds_sha256': digest(d.BASELINE / 'thresholds.nc'), 'grid_shape': [241, 361], 'monthly': monthly,
              'input_sha256': observed, 'source_correction': ref(repair_path), 'validation': validation})
        write(AUDIT / 'climatology_validation.json', validation)
        write(AUDIT / 'build_status.json', {'status': 'complete', 'completed_cubes': 40, 'baseline_id': d.BASELINE_ID})
        print('Published rectangular baseline ' + d.BASELINE_ID, flush=True)


if __name__ == '__main__':
    build()
