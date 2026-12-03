"""Offline checks of South Atlantic exports and the three accepted boundaries."""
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

BASELINE = ROOT / 'data/processed/era5/expanded_climatology/s60_n60_global_lon_north_complete/v1/baseline/manifest.json'
PLAN = ROOT / 'docs/南大西洋80W-20E扩域_EDH下载计划.json'


def verify(path, year, month, kind):
    require(kind in VARIABLES and 2001 <= year <= 2020 and month in (10, 11), 'Unexpected task')
    manifest = json.loads(BASELINE.read_text(encoding='utf-8'))
    plan = json.loads(PLAN.read_text(encoding='utf-8'))
    require(sha256(BASELINE) == plan['joint_domain']['current_baseline_manifest_sha256'], 'Accepted baseline identity changed')
    cube_ref = manifest['monthly'][f'{year}-{month:02d}']['cube']
    cube_path = ROOT / cube_ref['path']
    require(sha256(cube_path) == cube_ref['sha256'], 'Accepted monthly cube hash changed')
    native_path = ROOT / f'data/raw/era5/expanded_climatology/n00_n60_w080_e020/v1/{year}/{month:02d}/{kind}/source.nc'
    native_receipt = json.loads(native_path.with_name('receipt.json').read_text(encoding='utf-8'))
    require(sha256(native_path) == native_receipt['sha256'], 'Accepted equator source hash changed')
    spacing = .25 if kind == 'wind' else .5
    latitude = np.arange(0., -60.01, -spacing)
    longitude = np.arange(280., 380.01, spacing)
    standard_lat = np.arange(0., -60.01, -.5)
    standard_lon = np.arange(280., 380.01, .5)
    summaries, native, standard = {}, {}, {}
    with xr.open_dataset(path, engine='h5netcdf') as new:
        times = check_times(new, year, month, kind)
        check_grid(new, latitude, longitude, kind)
        _schema(new, kind, 'south')
        require(new.attrs.get('domain_id') == 's60_n00_w080_e020', 'Wrong source domain')
        for name in VARIABLES[kind]:
            summaries[name] = _value_summary(new[name].values, name, wave=kind == 'wave')
            if kind == 'wind':
                require(summaries[name]['missing_count'] == 0, name + ': incomplete atmospheric export')
        with xr.open_dataset(native_path, engine='h5netcdf') as north:
            require(np.array_equal(north.valid_time, new.valid_time), 'Native equator time mismatch')
            for name in VARIABLES[kind]:
                native[name] = _compare(north[name].sel(latitude=0., longitude=longitude).values,
                                        new[name].sel(latitude=0.).values, 'native equator ' + name)
        with xr.open_dataset(cube_path, engine='h5netcdf') as old:
            require(np.array_equal(old.valid_time, new.valid_time), 'Accepted cube time mismatch')
            for label, a, b in [
                ('280E', old.sel(latitude=standard_lat, longitude=280.), new.sel(latitude=standard_lat, longitude=280.)),
                ('20E', old.sel(latitude=standard_lat, longitude=20.), new.sel(latitude=standard_lat, longitude=380.)),
                ('equator', old.sel(latitude=0., longitude=standard_lon % 360), new.sel(latitude=0., longitude=standard_lon)),
            ]:
                standard[label] = {}
                for name in VARIABLES[kind]:
                    dest = 'hs' if name == 'swh' else name
                    standard[label][dest] = _compare(a[dest].values, b[name].values, label + ' ' + dest)
                if kind == 'wind':
                    standard[label]['u10_speed'] = _compare(a.u10_speed.values, np.hypot(b.u10.values, b.v10.values), label + ' speed')
    return {'status': 'passed', 'times': times, 'grid_shape': [len(latitude), len(longitude)],
            'bounds_geographic_nwse': [0, -80, -60, 20], 'bounds_unwrapped_nwse': [0, 280, -60, 380],
            'variables': summaries, 'native_equator': native, 'standardized_seams': standard,
            'standard_overlap_grid_cells': 441, 'shared_boundary_owner': 'accepted north-complete union',
            'source_refs': {'published_cube': cube_ref, 'native_equator': {'path': native_path.relative_to(ROOT).as_posix(), 'sha256': native_receipt['sha256']}},
            'numerical_comparison_scope': 'all values/schema and finite support checked; numerical differences recorded for review before integration; native meridians not independently checked'}
