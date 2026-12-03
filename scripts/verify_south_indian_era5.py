"""Validate 0--60S, 20--100E exports and their shared 100E column, offline."""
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

REFERENCE = ROOT / 'data/raw/era5/expanded_climatology/s60_n00_e100_e180/v1'


def verify(path, year, month, kind):
    path = Path(path)
    require(kind in VARIABLES and 2001 <= year <= 2020 and month in (10, 11), 'Unexpected export identity')
    reference = REFERENCE / str(year) / f'{month:02d}' / kind / 'source.nc'
    receipt = reference.with_name('receipt.json')
    require(path.is_file() and reference.is_file() and receipt.is_file(), 'Export or reference receipt missing')
    reference_hash = sha256(reference)
    original = json.loads(receipt.read_text(encoding='utf-8-sig'))
    require(reference_hash == original['sha256'], 'Existing reference hash changed')
    spacing = .25 if kind == 'wind' else .5
    latitude = np.arange(0., -60.01, -spacing)
    longitude = np.arange(20., 100.01, spacing)
    standard_latitude = np.arange(0., -60.01, -.5)
    summaries, seam, standard = {}, {}, {}
    with xr.open_dataset(path, engine='h5netcdf') as new, xr.open_dataset(reference, engine='h5netcdf') as old:
        old = old.assign_coords(longitude=old.longitude.values % 360)
        times = check_times(new, year, month, kind)
        check_times(old, year, month, 'reference ' + kind)
        check_grid(new, latitude, longitude, kind)
        check_grid(old, latitude, np.arange(100., 180.01, spacing), 'reference ' + kind)
        _schema(new, kind, 'new')
        _schema(old, kind, 'reference')
        require(np.array_equal(new.valid_time.values, old.valid_time.values), 'Shared-column UTC times differ')
        for name in VARIABLES[kind]:
            summaries[name] = _value_summary(new[name].values, name, wave=kind == 'wave')
            if kind == 'wind':
                require(summaries[name]['missing_count'] == 0,
                        f'{name}: incomplete atmospheric export; {summaries[name]["missing_count"]} missing values')
            a = old[name].sel(longitude=100.).transpose('valid_time', 'latitude').values
            b = new[name].sel(longitude=100.).transpose('valid_time', 'latitude').values
            seam[name] = _compare(a, b, '100E native ' + name)
            a = old[name].sel(longitude=100., latitude=standard_latitude).transpose('valid_time', 'latitude').values
            b = new[name].sel(longitude=100., latitude=standard_latitude).transpose('valid_time', 'latitude').values
            standard['hs' if name == 'swh' else name] = _compare(a, b, '100E standard ' + name)
        if kind == 'wind':
            a = old[['u10', 'v10']].sel(longitude=100., latitude=standard_latitude).load()
            b = new[['u10', 'v10']].sel(longitude=100., latitude=standard_latitude).load()
            standard['u10_speed'] = _compare(np.hypot(a.u10.values, a.v10.values),
                                               np.hypot(b.u10.values, b.v10.values), '100E wind speed')
    return {'status': 'passed', 'times': times, 'grid_shape': [len(latitude), len(longitude)],
            'bounds_nwse': [0, 20, -60, 100], 'variables': summaries,
            'seam': seam, 'standardized_seam': standard,
            'standardized_seam_grid_points': len(standard_latitude),
            'shared_column_owner': 'current s60_n60_e100_e280 publication',
            'source_refs': {'existing_south': {'path': reference.relative_to(ROOT).as_posix(), 'sha256': reference_hash}},
            'new_equator_values_west_of_100e_must_be_retained': True,
            'numerical_comparison_scope': 'diagnostic; finite support must match; numeric differences require review before publication'}
