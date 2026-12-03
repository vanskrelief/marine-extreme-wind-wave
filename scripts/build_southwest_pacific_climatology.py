"""Merge the L-shaped union and independently verify October/November P95/P99."""
from pathlib import Path
import sys
from uuid import uuid4
import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.southwest_pacific_domain import (
    DOMAIN, NORTH_DOMAIN, SOUTH_DOMAIN, LAT, LON, SOUTH_LAT, SOUTH_LON,
    COVERED, OUTPUT, BASELINE, BASELINE_ID, describe,
)
from src.member_a import build_expanded_climatology as c
from src.member_a.download_expanded_climatology import run_lock
from src.member_b.vis_publish import digest, read, write

NORTH = c.VERSION_ROOT.parent.parent / NORTH_DOMAIN / 'v1'
RAW = c.RAW_ROOT.parent.parent / SOUTH_DOMAIN / 'v1'
AUDIT = ROOT / 'outputs/southwest_pacific'


def ref(path):
    return {'path': path.relative_to(ROOT).as_posix(), 'sha256': digest(path)}


def save(ds, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        with xr.open_dataset(path, engine='h5netcdf') as old:
            xr.testing.assert_identical(ds, old.load())
        return
    part = path.with_name('.' + path.name + '.' + uuid4().hex + '.part')
    ds.to_netcdf(part, engine='h5netcdf', encoding={k: {'zlib': True, 'complevel': 2} for k in ds.data_vars})
    with xr.open_dataset(part, engine='h5netcdf') as reopened:
        xr.testing.assert_identical(ds, reopened.load())
    part.replace(path)


def build():
    AUDIT.mkdir(parents=True, exist_ok=True)
    with run_lock(OUTPUT):
        source_manifest = RAW / 'download_manifest.json'
        manifest = read(source_manifest)
        rows = manifest['files']
        expected = {(y, m, k) for y in c.YEARS for m in c.MONTHS for k in ('wind', 'wave')}
        sources = {(r['year'], r['month'], r['kind']): r for r in rows}
        c.require(manifest['status'] == 'complete' and len(rows) == 80 and sources.keys() == expected,
                  'Southwest Pacific input archive incomplete')
        north_manifest = read(NORTH / 'baseline/manifest.json')
        north_threshold = NORTH / 'baseline/thresholds.nc'
        c.require(digest(north_threshold) == north_manifest['thresholds_sha256'], 'Northern threshold hash changed')
        monthly, south_months = {}, []
        for month in c.MONTHS:
            shape = (20, c.TIMES[month], len(SOUTH_LAT), len(SOUTH_LON))
            wind, wave = np.empty(shape, 'float32'), np.empty(shape, 'float32')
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
                        south = xr.merge([south, raw[names].sel(latitude=SOUTH_LAT, longitude=SOUTH_LON).load()], join='exact')
                south = south.rename(swh='hs')
                south['u10_speed'] = np.hypot(south.u10, south.v10)
                south['wind_valid'] = (np.isfinite(south.u10) & np.isfinite(south.v10)).astype('uint8')
                south['wave_valid'] = np.isfinite(south.hs).astype('uint8')
                south['joint_valid'] = south.wind_valid & south.wave_valid
                for name in c.PHYSICAL_FIELDS:
                    south[name].attrs = {'units': 'm' if name == 'hs' else 'm/s'}
                with xr.open_dataset(old_path, engine='h5netcdf') as opened:
                    old = opened.load()
                merged = xr.Dataset(coords={'valid_time': old.valid_time, 'latitude': LAT, 'longitude': LON})
                for name in (*c.PHYSICAL_FIELDS, *c.MASK_FIELDS):
                    fill = 0 if name in c.MASK_FIELDS else np.nan
                    values = np.full((c.TIMES[month], len(LAT), len(LON)), fill, dtype=old[name].dtype)
                    values[:, :121] = old[name].values
                    values[:, 121:, :161] = south[name].values
                    merged[name] = (c.SAMPLE_DIMS, values, old[name].attrs)
                    np.testing.assert_array_equal(merged[name].values[:, :121], old[name].values)
                merged['domain_covered'] = (('latitude', 'longitude'), COVERED.astype('uint8'))
                merged.attrs = {'domain_id': DOMAIN, 'shared_equator_owner': NORTH_DOMAIN, 'timezone': 'UTC',
                                'coverage_geometry': 'L-shaped; southeast quadrant not covered'}
                c.check_sample_schema(merged, year, month, LAT, LON)
                c.validate_sample_values(merged, key)
                path = c.expected_sample_path(OUTPUT, year, month)
                save(merged, path)
                monthly[key] = {'cube': ref(path), 'sources': {'north': old_ref, **raw_refs}}
                wind[i], wave[i] = south.u10_speed.values, south.hs.values
                print(key + ' merged; northern values unchanged', flush=True)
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
            del wind, wave, merged, old, south
        southern = xr.concat(south_months, dim='month')
        with xr.open_dataset(north_threshold, engine='h5netcdf') as opened:
            north = opened.load()
        result = xr.Dataset(coords={'month': north.month, 'latitude': LAT, 'longitude': LON}, attrs=north.attrs.copy())
        for name, field in north.data_vars.items():
            fill = 1 if name in c.MISSING_FIELDS else np.nan if name in c.QUANTILE_FIELDS else 0
            values = np.full((2, len(LAT), len(LON)), fill, dtype=field.dtype)
            values[:, :121] = field.transpose('month', 'latitude', 'longitude').values
            values[:, 121:, :161] = southern[name].values
            result[name] = (('month', 'latitude', 'longitude'), values, field.attrs.copy())
            np.testing.assert_array_equal(result[name].values[:, :121], field.values)
        result['domain_covered'] = (('latitude', 'longitude'), COVERED.astype('uint8'))
        result.attrs.update(baseline_id=BASELINE_ID, domain_id=DOMAIN,
                            shared_equator_owner=NORTH_DOMAIN, coverage_geometry='L-shaped union')
        save(result, BASELINE / 'thresholds.nc')
        validation = {'status': 'passed', 'north_matches_published': True, 'shared_equator_preserved': True,
                      'independent_south_rank_quantiles': True, 'checked_new_grid_cells_per_month': 19320,
                      'bounding_grid_shape': [241, 361], **describe()}
        write(BASELINE / 'manifest.json', {'status': 'published', 'baseline_id': BASELINE_ID,
              'covered_months': [10, 11], 'thresholds_sha256': digest(BASELINE / 'thresholds.nc'),
              'grid_shape': [241, 361], 'north_baseline': ref(north_threshold),
              'edh_manifest': ref(source_manifest), 'monthly': monthly, 'validation': validation})
        write(AUDIT / 'climatology_validation.json', validation)
        print('Published ' + str(BASELINE), flush=True)


if __name__ == '__main__':
    build()
