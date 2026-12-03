"""Offline verification of northern 20--100E exports and both owned seams."""
from pathlib import Path
import json
import sys
import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.verify_southwest_pacific_era5 import _schema, _value_summary, _compare
from src.member_a.download_expanded_climatology import VARIABLES, require
from src.member_a.trial_download_climatology import check_grid, check_times, sha256

BASELINE = ROOT / 'data/processed/era5/expanded_climatology/s60_n60_e020_e280_lshape/v1/baseline/manifest.json'


def verify(path, year, month, kind):
    require(kind in VARIABLES and 2001 <= year <= 2020 and month in (10, 11), 'Unexpected task identity')
    spacing = .25 if kind == 'wind' else .5
    lat = np.arange(60., -.01, -spacing)
    lon = np.arange(20., 100.01, spacing)
    standard_lat = np.arange(60., -.01, -.5)
    standard_lon = np.arange(20., 100.01, .5)
    manifest = json.loads(BASELINE.read_text(encoding='utf-8'))
    cube_ref = manifest['monthly'][f'{year}-{month:02d}']['cube']
    cube_path = ROOT / cube_ref['path']
    require(sha256(cube_path) == cube_ref['sha256'], 'Published reference cube hash changed')
    refs = {'published_cube': cube_ref}
    native, standard, summaries = {}, {}, {}
    with xr.open_dataset(path, engine='h5netcdf') as new:
        times = check_times(new, year, month, kind)
        check_grid(new, lat, lon, kind)
        _schema(new, kind, 'new')
        for name in VARIABLES[kind]:
            summaries[name] = _value_summary(new[name].values, name, wave=kind == 'wave')
            if kind == 'wind':
                require(summaries[name]['missing_count'] == 0, name + ': incomplete atmospheric export')
        for seam, domain, selector in (
            ('100E', 'n00_n60_e100_e180', {'longitude':100.}),
            ('equator', 's60_n00_e020_e100', {'latitude':0.}),
        ):
            ref = ROOT / 'data/raw/era5/expanded_climatology' / domain / 'v1' / str(year) / f'{month:02d}' / kind / 'source.nc'
            receipt_path = ref.with_name('receipt.json')
            if not receipt_path.exists():
                receipt_path = ref.with_name('download_status.json')
            receipt = json.loads(receipt_path.read_text(encoding='utf-8-sig'))
            digest = sha256(ref)
            require(digest == receipt.get('sha256', receipt.get('raw_sha256')), 'Native reference hash changed')
            refs[seam] = {'path':ref.relative_to(ROOT).as_posix(), 'sha256':digest}
            native[seam] = {}
            with xr.open_dataset(ref, engine='h5netcdf') as raw:
                raw = raw.assign_coords(longitude=raw.longitude.values % 360)
                check_times(raw, year, month, 'reference ' + seam)
                require(np.array_equal(raw.valid_time, new.valid_time), 'Reference time mismatch')
                for name in VARIABLES[kind]:
                    # Restrict to the new tile's coordinates along the shared edge.
                    axis = {'latitude':lat} if seam == '100E' else {'longitude':lon}
                    a = raw[name].sel(**selector).sel(**axis).values
                    b = new[name].sel(**selector).values
                    native[seam][name] = _compare(a, b, seam + ' native ' + name)
        with xr.open_dataset(cube_path, engine='h5netcdf') as old:
            require(np.array_equal(old.valid_time, new.valid_time), 'Published cube time mismatch')
            for seam, selector in (
                ('100E', {'longitude':100., 'latitude':standard_lat}),
                ('equator', {'latitude':0., 'longitude':standard_lon}),
            ):
                standard[seam] = {}
                for name in VARIABLES[kind]:
                    dest = 'hs' if name == 'swh' else name
                    standard[seam][dest] = _compare(old[dest].sel(**selector).values,
                                                   new[name].sel(**selector).values,
                                                   seam + ' published ' + dest)
                if kind == 'wind':
                    speed = np.hypot(new.u10.sel(**selector).values, new.v10.sel(**selector).values)
                    standard[seam]['u10_speed'] = _compare(old.u10_speed.sel(**selector).values,
                                                         speed, seam + ' published wind speed')
    return {'status':'passed', 'times':times, 'grid_shape':[len(lat),len(lon)],
            'bounds_nwse':[60,20,0,100], 'variables':summaries,
            'native_seams':native, 'standardized_seams':standard,
            'source_refs':refs, 'standard_overlap_grid_cells':281,
            'shared_boundary_owner':'current accepted south Indian L-shaped publication',
            'numerical_comparison_scope':'schema, values, hash identity and finite support checked; nonzero numeric seam differences recorded for review before publication'}
