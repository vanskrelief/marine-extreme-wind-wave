"""Read-only validation of the EDH 0--60S, 180--220E extension and both seams."""
from pathlib import Path
import sys

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.verify_southwest_pacific_era5 import _schema, _value_summary, _compare
from src.member_a.download_expanded_climatology import VARIABLES, require
from src.member_a.trial_download_climatology import check_grid, check_times, sha256

RAW = ROOT / 'data/raw/era5/expanded_climatology'
PUBLISHED = ROOT / 'data/processed/era5/expanded_climatology/s60_n60_e100_e280_lshape/v1'
STANDARD_LAT = np.arange(0., -60.01, -.5)
STANDARD_LON = np.arange(180., 220.01, .5)


def verify(path, year, month, kind):
    require(kind in VARIABLES and 2001 <= year <= 2020 and month in (10, 11), 'Unexpected task')
    path = Path(path)
    relatives = {
        'west': RAW / 's60_n00_e100_e180/v1' / str(year) / f'{month:02d}' / kind / 'source.nc',
        'north': RAW / 'n00_n60_e180_e220/v1' / str(year) / f'{month:02d}' / kind / 'source.nc',
        'published': PUBLISHED / 'standardized' / str(year) / f'{month:02d}' / f'samples_{year}{month:02d}.nc',
    }
    require(path.is_file() and all(p.is_file() for p in relatives.values()), 'Missing export or seam reference')
    refs = {k: {'path': p.relative_to(ROOT).as_posix(), 'sha256': sha256(p)} for k, p in relatives.items()}
    spacing = .25 if kind == 'wind' else .5
    lat = np.arange(0., -60.01, -spacing)
    lon = np.arange(180., 220.01, spacing)
    summaries, native, standard = {}, {}, {}
    with xr.open_dataset(path, engine='h5netcdf') as target:
        times = check_times(target, year, month, kind)
        check_grid(target, lat, lon, kind)
        _schema(target, kind, 'new')
        for name in VARIABLES[kind]:
            summaries[name] = _value_summary(target[name].values, name, wave=kind == 'wave')
            if kind == 'wind':
                require(summaries[name]['missing_count'] == 0, f'{name}: incomplete atmospheric export')
        for edge in ('west', 'north'):
            native[edge] = {}
            with xr.open_dataset(relatives[edge], engine='h5netcdf') as previous:
                previous = previous.assign_coords(longitude=previous.longitude.values % 360)
                check_times(previous, year, month, f'{edge} reference')
                require(np.array_equal(target.valid_time, previous.valid_time), 'Seam UTC timestamps differ')
                _schema(previous, kind, edge)
                selection = {'longitude': 180., 'latitude': lat} if edge == 'west' else {'latitude': 0., 'longitude': lon}
                for name in VARIABLES[kind]:
                    native[edge][name] = _compare(previous[name].sel(**selection).values,
                                                  target[name].sel(**selection).values, f'{edge}/{name}')
        with xr.open_dataset(relatives['published'], engine='h5netcdf') as published:
            require(np.array_equal(target.valid_time, published.valid_time), 'Published UTC timestamps differ')
            for edge in ('west', 'north'):
                selection = ({'longitude': 180., 'latitude': STANDARD_LAT} if edge == 'west'
                             else {'latitude': 0., 'longitude': STANDARD_LON})
                new = target.sel(**selection).load()
                previous = published.sel(**selection).load()
                standard[edge] = {}
                for name in VARIABLES[kind]:
                    standardized_name = 'hs' if name == 'swh' else name
                    standard[edge][standardized_name] = _compare(previous[standardized_name].values,
                                                                new[name].values, f'published/{edge}/{name}')
                if kind == 'wind':
                    speed = np.hypot(new.u10.values, new.v10.values)
                    standard[edge]['u10_speed'] = _compare(previous.u10_speed.values, speed, f'{edge}/speed')
                    valid = np.isfinite(new.u10.values) & np.isfinite(new.v10.values)
                    require(np.array_equal(previous.wind_valid.values, valid), f'{edge}: wind validity differs')
                else:
                    require(np.array_equal(previous.wave_valid.values, np.isfinite(new.swh.values)),
                            f'{edge}: wave validity differs')
    return {'status': 'passed', 'times': times, 'grid_shape': [len(lat), len(lon)],
            'bounds_nwse': [0, 180, -60, 220], 'variables': summaries,
            'native_seams': native, 'published_standardized_seams': standard, 'source_refs': refs,
            'shared_unique_standard_grid_points': 201, 'shared_owner': 'existing_published_joint_domain',
            'numeric_policy': 'differences quantified, not assumed zero; passed means schema, values and finite support valid',
            'new_shared_values_used_in_publication': False}
