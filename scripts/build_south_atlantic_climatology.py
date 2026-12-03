"""Close northern longitudes of the accepted union and independently verify October/November P95/P99."""
from pathlib import Path
import sys
from uuid import uuid4
import numpy as np
import xarray as xr
import h5netcdf
import shutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.south_atlantic_domain import DOMAIN, LAT, LON, COVERED, ADDED, OUTPUT, BASELINE, BASELINE_ID, describe
NORTH_DOMAIN = 's60_n60_global_lon_north_complete'
SOUTH_DOMAIN = 's60_n00_w080_e020'
SOUTH_LAT = LAT[LAT < 0]
SOUTH_LON = LON[(LON < 20) | (LON > 280)]
NEW_X = np.flatnonzero((LON < 20) | (LON > 280))
OLD_X = np.flatnonzero((LON >= 20) & (LON <= 280))
RAW_LON = np.where(SOUTH_LON < 20, SOUTH_LON + 360, SOUTH_LON)
from src.member_a import build_expanded_climatology as c
from src.member_a.download_expanded_climatology import run_lock
from src.member_b.vis_publish import digest, read, write

NORTH = c.VERSION_ROOT.parent.parent / NORTH_DOMAIN / 'v1'
RAW = c.RAW_ROOT.parent.parent / SOUTH_DOMAIN / 'v1'
AUDIT = ROOT / 'outputs/south_atlantic'


def ref(path):
    return {'path': path.relative_to(ROOT).as_posix(), 'sha256': digest(path)}


def save(ds, path, template=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        with xr.open_dataset(path, engine='h5netcdf') as old:
            xr.testing.assert_identical(ds, old.load())
        return
    part = path.with_name('.' + path.name + '.' + uuid4().hex + '.part')
    if template is None:
        ds.to_netcdf(part, engine='h5netcdf', encoding={k: {'zlib': True, 'complevel': 2} for k in ds.data_vars})
    else:
        # The accepted union already has the final axes and compressed chunks.
        # Copy to a new version, then update only the formerly uncovered cells.
        shutil.copyfile(template, part)
        with h5netcdf.File(part, 'a') as target:
            for key in list(target.attrs):
                del target.attrs[key]
            target.attrs.update(ds.attrs)
            for name in (*c.PHYSICAL_FIELDS, *c.MASK_FIELDS):
                target.variables[name][:, 121:, NEW_X] = ds[name].values[:, 121:, NEW_X]
            target.variables['domain_covered'][:] = ds.domain_covered.values
    with xr.open_dataset(part, engine='h5netcdf') as reopened:
        xr.testing.assert_identical(ds, reopened.load())
    part.replace(path)


def save_month(south, path, template, year, month):
    """Write only new cells, then verify every old/new value in bounded slabs."""
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path if path.exists() else path.with_name('.' + path.name + '.' + uuid4().hex + '.part')
    attrs = {'shared_equator_owner': NORTH_DOMAIN, 'domain_id': DOMAIN,
             'shared_20e_280e_column_owner': NORTH_DOMAIN, 'timezone': 'UTC',
             'coverage_geometry': 'complete longitude 60S to 60N', 'periodic_longitude': 1}
    if staged != path:
        shutil.copyfile(template, staged)
        with h5netcdf.File(staged, 'a') as target:
            for key in list(target.attrs):
                del target.attrs[key]
            target.attrs.update(attrs)
            for name in (*c.PHYSICAL_FIELDS, *c.MASK_FIELDS):
                target.variables[name][:, 121:, NEW_X] = south[name].values
            target.variables['domain_covered'][:] = COVERED.astype('uint8')
    with xr.open_dataset(staged, engine='h5netcdf') as new, xr.open_dataset(template, engine='h5netcdf') as old:
        c.check_sample_schema(new, year, month, LAT, LON)
        c.require(dict(new.attrs) == attrs, 'Monthly metadata differs')
        np.testing.assert_array_equal(new.domain_covered, COVERED)
        for name in (*c.PHYSICAL_FIELDS, *c.MASK_FIELDS):
            for start in range(0, c.TIMES[month], 64):
                tile = slice(start, start + 64)
                actual = new[name].isel(valid_time=tile).values
                previous = old[name].isel(valid_time=tile).values
                np.testing.assert_array_equal(actual[:, ~ADDED], previous[:, ~ADDED])
                np.testing.assert_array_equal(actual[:, 121:, NEW_X], south[name].values[tile])
    if staged != path:
        staged.replace(path)


def build():
    AUDIT.mkdir(parents=True, exist_ok=True)
    with run_lock(OUTPUT):
        source_manifest = RAW / 'download_manifest.json'
        manifest = read(source_manifest)
        rows = manifest['files']
        expected = {(y, m, k) for y in c.YEARS for m in c.MONTHS for k in ('wind', 'wave')}
        sources = {(r['year'], r['month'], r['kind']): r for r in rows}
        c.require(manifest['status'] == 'complete' and len(rows) == 80 and sources.keys() == expected,
                  'South Atlantic input archive incomplete')
        north_manifest = read(NORTH / 'baseline/manifest.json')
        north_threshold = NORTH / 'baseline/thresholds.nc'
        c.require(digest(north_threshold) == north_manifest['thresholds_sha256'], 'Northern threshold hash changed')
        monthly, south_months = {}, []
        for month in c.MONTHS:
            shape = (20, c.TIMES[month], len(SOUTH_LAT), len(SOUTH_LON))
            wind = np.memmap(OUTPUT / f'.wind-{month}.dat', mode='w+', dtype='float32', shape=shape)
            wave = np.memmap(OUTPUT / f'.wave-{month}.dat', mode='w+', dtype='float32', shape=shape)
            for i, year in enumerate(c.YEARS):
                key = f'{year}-{month:02d}'
                old_path = c.expected_sample_path(NORTH, year, month)
                old_ref = ref(old_path)
                c.require(old_ref == north_manifest['monthly'][key]['cube'], 'Northern sample hash changed: ' + key)
                raw_refs = {}
                south = xr.Dataset()
                for kind, names in (('wind', ['u10', 'v10']), ('wave', ['swh'])):
                    row = sources[year, month, kind]
                    path = ROOT / row['path']
                    raw_refs[kind] = ref(path)
                    c.require(raw_refs[kind]['sha256'] == row['sha256'], 'Raw EDH file changed')
                    with xr.open_dataset(path, engine='h5netcdf') as raw:
                        south = xr.merge([south, raw[names].sel(latitude=SOUTH_LAT, longitude=RAW_LON).assign_coords(longitude=SOUTH_LON).load()], join='exact')
                south = south.rename(swh='hs')
                south['u10_speed'] = np.hypot(south.u10, south.v10)
                south['wind_valid'] = (np.isfinite(south.u10) & np.isfinite(south.v10)).astype('uint8')
                south['wave_valid'] = np.isfinite(south.hs).astype('uint8')
                south['joint_valid'] = south.wind_valid & south.wave_valid
                for name in c.PHYSICAL_FIELDS:
                    south[name].attrs = {'units': 'm' if name == 'hs' else 'm/s'}
                path = c.expected_sample_path(OUTPUT, year, month)
                save_month(south, path, old_path, year, month)
                monthly[key] = {'cube': ref(path), 'sources': {'north': old_ref, **raw_refs}}
                wind[i], wave[i] = south.u10_speed.values, south.hs.values
                write(AUDIT / 'build_status.json', {'status':'running','stage':'monthly_merge','last_month':key,'completed_cubes':len(monthly)})
                print(key + ' merged; all accepted covered values unchanged', flush=True)
            tiles = []
            for tile in c.latitude_tiles(len(SOUTH_LAT), 8):
                actual = c.tile_fields(wind[:, :, tile], wave[:, :, tile])
                independent = c.independent_tile_fields(wind[:, :, tile], wave[:, :, tile])
                for name in actual:
                    if name in c.QUANTILE_FIELDS:
                        c.compare_quantile(actual[name], independent[name], name)
                    else:
                        c.compare_other_field(actual[name], independent[name], name, name)
                tiles.append(xr.Dataset({k: (('latitude', 'longitude'), v) for k, v in actual.items()},
                                       coords={'latitude': SOUTH_LAT[tile], 'longitude': SOUTH_LON}))
                print(f'month {month} independent rank check latitude rows {tile.start}:{tile.stop}', flush=True)
            south_months.append(xr.concat(tiles, dim='latitude').expand_dims(month=[month]))
            wind._mmap.close(); wave._mmap.close()
            del wind, wave, south
            (OUTPUT / f'.wind-{month}.dat').unlink()
            (OUTPUT / f'.wave-{month}.dat').unlink()
        southern = xr.concat(south_months, dim='month')
        with xr.open_dataset(north_threshold, engine='h5netcdf') as opened:
            north = opened.load()
        result = xr.Dataset(coords={'month': north.month, 'latitude': LAT, 'longitude': LON}, attrs=north.attrs.copy())
        for name, field in north.data_vars.items():
            if name == 'domain_covered':
                continue
            fill = 1 if name in c.MISSING_FIELDS else np.nan if name in c.QUANTILE_FIELDS else 0
            values = np.full((2, len(LAT), len(LON)), fill, dtype=field.dtype)
            values = field.transpose('month', 'latitude', 'longitude').values.copy()
            values[:, 121:, NEW_X] = southern[name].values
            result[name] = (('month', 'latitude', 'longitude'), values, field.attrs.copy())
            np.testing.assert_array_equal(result[name].values[:, ~ADDED], field.values[:, ~ADDED])
        result['domain_covered'] = (('latitude', 'longitude'), COVERED.astype('uint8'))
        result.attrs.update(shared_equator_owner=NORTH_DOMAIN, baseline_id=BASELINE_ID, domain_id=DOMAIN,
                            shared_20e_280e_column_owner=NORTH_DOMAIN, coverage_geometry='complete longitude 60S to 60N', periodic_longitude=1)
        save(result, BASELINE / 'thresholds.nc')
        validation = {'status': 'passed', 'north_matches_published': True, 'shared_20e_280e_columns_preserved': True, 'entire_equator_preserved': True,
                      'independent_new_rank_quantiles': True, 'checked_new_grid_cells_per_month': 23880,
                      'bounding_grid_shape': [241, 720], **describe()}
        write(BASELINE / 'manifest.json', {'status': 'published', 'baseline_id': BASELINE_ID,
              'covered_months': [10, 11], 'thresholds_sha256': digest(BASELINE / 'thresholds.nc'),
              'grid_shape': [241, 720], 'north_baseline': ref(north_threshold),
              'edh_manifest': ref(source_manifest), 'monthly': monthly, 'validation': validation})
        write(AUDIT / 'climatology_validation.json', validation)
        write(AUDIT / 'build_status.json', {'status':'complete','completed_cubes':40,'baseline_id':BASELINE_ID})
        print('Published ' + str(BASELINE), flush=True)


if __name__ == '__main__':
    build()
