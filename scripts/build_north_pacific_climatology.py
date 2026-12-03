"""Merge the verified ERA5 tiles and publish the October/November baseline."""
import argparse
from pathlib import Path
import sys
from uuid import uuid4

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.member_a import build_expanded_climatology as climate
from src.member_a.download_expanded_climatology import run_lock
from src.member_b.vis_publish import digest, read, write

DOMAIN = 'n00_n60_e100_e220'
NORTHEAST_DOMAIN = 'n00_n60_e100_e280'
LON = np.arange(100., 220.1, .5)
OUTPUT = climate.VERSION_ROOT.parent.parent / DOMAIN / 'v1'
BASELINE = OUTPUT / 'baseline'
BASELINE_ID = climate.BASELINE_ID.replace(climate.DOMAIN_ID, DOMAIN)


def domain_paths(domain):
    if domain not in (DOMAIN, NORTHEAST_DOMAIN):
        raise ValueError(f'Unknown North Pacific domain: {domain}')
    output = OUTPUT.parent.parent / domain / 'v1'
    longitude = LON if domain == DOMAIN else np.arange(100., 280.1, .5)
    return output, climate.BASELINE_ID.replace(climate.DOMAIN_ID, domain), longitude


def reference(path):
    return {'path': path.relative_to(ROOT).as_posix(), 'sha256': digest(path)}


def samples(year, month, sources, west_path, longitude, new_longitude, domain, seam_attr):
    east = xr.Dataset()
    refs = {'west': reference(west_path)}
    for kind, names in [('wind', ['u10', 'v10']), ('wave', ['swh'])]:
        row = sources[year, month, kind]
        path = ROOT / row['path']
        refs[kind] = reference(path)
        climate.require(refs[kind]['sha256'] == row['sha256'], f'EDH archive changed: {path}')
        with xr.open_dataset(path, engine='h5netcdf') as raw:
            east = xr.merge([east, raw[names].sel(latitude=climate.LAT, longitude=new_longitude).load()], join='exact')
    east = east.rename(swh='hs')
    east['u10_speed'] = np.hypot(east.u10, east.v10)
    east['wind_valid'] = (np.isfinite(east.u10) & np.isfinite(east.v10)).astype('uint8')
    east['wave_valid'] = np.isfinite(east.hs).astype('uint8')
    east['joint_valid'] = east.wind_valid & east.wave_valid
    for name in ('u10', 'v10', 'u10_speed', 'hs'):
        east[name].attrs = {'units': 'm' if name == 'hs' else 'm/s'}
    with xr.open_dataset(west_path, engine='h5netcdf') as west:
        merged = xr.concat([west[list(climate.PHYSICAL_FIELDS + climate.MASK_FIELDS)], east],
                           dim='longitude', join='exact').load()
    merged.attrs = {'domain_id': domain, seam_attr: 'west', 'timezone': 'UTC'}
    climate.check_sample_schema(merged, year, month, climate.LAT, longitude)
    climate.validate_sample_values(merged, f'{year}-{month}')
    return merged, refs


def build(domain=DOMAIN):
    output, baseline_id, longitude = domain_paths(domain)
    baseline = output / 'baseline'
    west_root = climate.VERSION_ROOT if domain == DOMAIN else OUTPUT
    east_id = 'n00_n60_e180_e220' if domain == DOMAIN else 'n00_n60_e220_e280'
    seam = 180 if domain == DOMAIN else 220
    seam_attr = f'shared_{seam}_degree_column'
    new_longitude = longitude[longitude > seam]
    nlat, nnew = len(climate.LAT), len(new_longitude)
    with run_lock(output):
        source_manifest = climate.RAW_ROOT.parent.parent / east_id / 'v1/download_manifest.json'
        rows = read(source_manifest)['files']
        sources = {(row['year'], row['month'], row['kind']): row for row in rows}
        expected = {(y, m, k) for y in climate.YEARS for m in climate.MONTHS for k in ('wind', 'wave')}
        climate.require(len(rows) == 80 and sources.keys() == expected, 'Incomplete EDH archive')
        west_path = west_root / 'baseline/thresholds.nc'
        west_manifest = read(west_path.with_name('manifest.json'))
        climate.require(digest(west_path) == west_manifest['thresholds_sha256'], 'West threshold archive changed')
        refs, monthly = {}, []
        for month in climate.MONTHS:
            wind, wave = [np.empty((len(climate.YEARS), climate.TIMES[month], nlat, nnew), dtype='float32')
                          for _ in range(2)]
            for i, year in enumerate(climate.YEARS):
                month_key = f'{year}-{month:02d}'
                old_cube = climate.expected_sample_path(west_root, year, month)
                merged, raw_refs = samples(year, month, sources, old_cube, longitude, new_longitude, domain, seam_attr)
                if domain == NORTHEAST_DOMAIN:
                    climate.require(raw_refs['west'] == west_manifest['monthly'][month_key]['cube'],
                                    f'Verified old-domain cube changed: {old_cube}')
                path = climate.expected_sample_path(output, year, month)
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_name(f'.{path.name}.{uuid4().hex}.part')
                encoding = {name: {'zlib': True, 'complevel': 2} for name in merged.data_vars}
                if path.exists():
                    with xr.open_dataset(path, engine='h5netcdf') as saved:
                        xr.testing.assert_identical(merged, saved.load())
                else:
                    merged.to_netcdf(temporary, engine='h5netcdf', encoding=encoding)
                    temporary.replace(path)
                refs[month_key] = {'cube': reference(path), 'sources': raw_refs}
                wind[i] = merged.u10_speed.values[:, :, -nnew:]
                wave[i] = merged.hs.values[:, :, -nnew:]
                print(f'{month_key} merged', flush=True)
            tiles = []
            for tile in climate.latitude_tiles(nlat, 8):
                actual = climate.tile_fields(wind[:, :, tile], wave[:, :, tile])
                independent = climate.independent_tile_fields(wind[:, :, tile], wave[:, :, tile])
                for name in actual:
                    if name in climate.QUANTILE_FIELDS:
                        climate.compare_quantile(actual[name], independent[name], name)
                    else:
                        climate.compare_other_field(actual[name], independent[name], name, name)
                tiles.append(xr.Dataset({name: (('latitude', 'longitude'), values) for name, values in actual.items()},
                                        coords={'latitude': climate.LAT[tile], 'longitude': new_longitude}))
            monthly.append(xr.concat(tiles, dim='latitude').expand_dims(month=[month]))
        east = xr.concat(monthly, dim='month')
        with xr.open_dataset(west_path, engine='h5netcdf') as west:
            merged = xr.concat([west, east], dim='longitude', join='exact').load()
            xr.testing.assert_equal(merged.sel(longitude=west.longitude), west.load())
        merged.attrs.update(baseline_id=baseline_id, domain_id=domain, **{seam_attr: 'west'})
        baseline.mkdir(exist_ok=True)
        target = baseline / 'thresholds.nc'
        if target.exists():
            with xr.open_dataset(target, engine='h5netcdf') as saved:
                xr.testing.assert_identical(merged, saved.load())
        else:
            staged = target.with_name(f'.{target.name}.{uuid4().hex}.part')
            merged.to_netcdf(staged, engine='h5netcdf')
            staged.replace(target)
        write(baseline / 'manifest.json', {'status': 'published', 'baseline_id': baseline_id,
              'covered_months': [10, 11], 'thresholds_sha256': digest(target), 'grid_shape': [nlat, len(longitude)],
              'west_baseline': reference(west_path), 'edh_manifest': reference(source_manifest),
              'monthly': refs, 'validation': {'status': 'passed', 'west_matches_published': True,
                             'independent_east_rank_quantiles': True, 'checked_new_grid_cells_per_month': nlat * nnew}})
        print(baseline, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--domain', choices=(DOMAIN, NORTHEAST_DOMAIN), default=DOMAIN)
    build(parser.parse_args().domain)
