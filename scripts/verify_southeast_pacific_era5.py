"""Read-only checks for 0--60S, 220--280E, including both shared boundaries.

The west tile is downloaded but not yet published. Compare against its verified
raw source at 220E, and against the published northern equator at 220--280E.
"""
from pathlib import Path
import json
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
STANDARD_LON = np.arange(220., 280.01, .5)
RECOVERY = ROOT / 'outputs/member_A_southeast_pacific_era5_edh/north_reference_repair.json'


def reference(path):
    digest = sha256(path)
    for receipt_name, hash_key in (('receipt.json', 'sha256'), ('download_status.json', 'raw_sha256')):
        receipt = path.with_name(receipt_name)
        if receipt.is_file():
            recorded = json.loads(receipt.read_text(encoding='utf-8-sig')).get(hash_key)
            if recorded:
                require(digest == recorded, 'Seam reference differs from its recorded hash')
    return {'path': path.relative_to(ROOT).as_posix(), 'sha256': digest}


def standardize_seam(dataset, kind):
    if kind == 'wind':
        result = dataset[['u10', 'v10']].copy()
        result['u10_speed'] = np.hypot(result.u10, result.v10)
        result['wind_valid'] = (np.isfinite(result.u10) & np.isfinite(result.v10)).astype('uint8')
    else:
        result = dataset[['swh']].rename(swh='hs')
        result['wave_valid'] = np.isfinite(result.hs).astype('uint8')
    return result


def verify(path, year, month, kind):
    require(kind in VARIABLES and 2001 <= year <= 2020 and month in (10, 11), 'Unexpected task')
    path = Path(path)
    relatives = {
        'west': RAW / 's60_n00_e180_e220/v1' / str(year) / f'{month:02d}' / kind / 'source.nc',
        'north': RAW / 'n00_n60_e220_e280/v1' / str(year) / f'{month:02d}' / kind / 'source.nc',
        'published_north': PUBLISHED / 'standardized' / str(year) / f'{month:02d}' / f'samples_{year}{month:02d}.nc',
    }
    recovery = None
    if (year, month, kind) == (2017, 10, 'wind') and RECOVERY.is_file():
        recovery = json.loads(RECOVERY.read_text(encoding='utf-8-sig'))
        require(recovery['status'] == 'verified_complete_reference', 'Reference recovery not verified')
        require(recovery['original_path'] == relatives['north'].relative_to(ROOT).as_posix(), 'Wrong recovered reference')
        require(sha256(relatives['north']) == recovery['original_sha256'], 'Original recovery reference changed')
        relatives['north_original'] = relatives['north']
        corrected = (ROOT / recovery['corrected_path']).resolve()
        require(corrected.is_relative_to(relatives['north'].parent / 'corrections'), 'Recovered reference escaped correction directory')
        require(sha256(corrected) == recovery['corrected_sha256'], 'Corrected reference hash changed')
        relatives['north'] = corrected
    require(path.is_file() and all(p.is_file() for p in relatives.values()), 'Missing export or seam reference')
    refs = {k: reference(p) for k, p in relatives.items()}
    spacing = .25 if kind == 'wind' else .5
    lat = np.arange(0., -60.01, -spacing)
    lon = np.arange(220., 280.01, spacing)
    summaries, native, standard, published_discrepancy = {}, {}, {}, None
    with xr.open_dataset(path, engine='h5netcdf') as target:
        times = check_times(target, year, month, kind)
        check_grid(target, lat, lon, kind)
        _schema(target, kind, 'new')
        for name in VARIABLES[kind]:
            summaries[name] = _value_summary(target[name].values, name, wave=kind == 'wave')
            if kind == 'wind':
                require(summaries[name]['missing_count'] == 0, f'{name}: incomplete atmospheric export')
        for edge in ('west', 'north'):
            with xr.open_dataset(relatives[edge], engine='h5netcdf') as previous:
                previous = previous.assign_coords(longitude=previous.longitude.values % 360)
                check_times(previous, year, month, f'{edge} reference')
                require(np.array_equal(target.valid_time, previous.valid_time), 'Seam UTC timestamps differ')
                _schema(previous, kind, edge)
                selection = {'longitude': 220., 'latitude': lat} if edge == 'west' else {'latitude': 0., 'longitude': lon}
                native[edge] = {name: _compare(previous[name].sel(**selection).values,
                                              target[name].sel(**selection).values, f'{edge}/{name}')
                                for name in VARIABLES[kind]}
        for edge in ('west', 'north'):
            # The current published L-shape has no southern values at 220E.
            # The accepted raw west tile supplies the future shared meridian.
            reference_key = 'west' if edge == 'west' else 'published_north'
            selection = ({'longitude': 220., 'latitude': STANDARD_LAT} if edge == 'west'
                         else {'latitude': 0., 'longitude': STANDARD_LON})
            with xr.open_dataset(relatives[reference_key], engine='h5netcdf') as previous:
                previous = previous.assign_coords(longitude=previous.longitude.values % 360)
                require(np.array_equal(target.valid_time, previous.valid_time), 'Standard seam UTC timestamps differ')
                old = previous.sel(**selection).load()
                if edge == 'west':
                    old = standardize_seam(old, kind)
                elif recovery is not None:
                    # Prove the published discrepancy is exactly the archived
                    # missing source values. Do not modify or bless that release.
                    with xr.open_dataset(relatives['north_original'], engine='h5netcdf') as original:
                        original = original.assign_coords(longitude=original.longitude.values % 360)
                        archived = standardize_seam(original.sel(**selection).load(), kind)
                    for name in ('u10', 'v10', 'u10_speed', 'wind_valid'):
                        require(np.array_equal(old[name].values, archived[name].values, equal_nan=True),
                                f'Published {name} differs beyond the documented original-source gap')
                    with xr.open_dataset(relatives['north'], engine='h5netcdf') as repaired:
                        repaired = repaired.assign_coords(longitude=repaired.longitude.values % 360)
                        complete = standardize_seam(repaired.sel(**selection).load(), kind)
                    missing = {}
                    for name in ('u10', 'v10', 'u10_speed'):
                        good = np.isfinite(old[name].values)
                        require(np.isfinite(complete[name].values).all(), 'Corrected standard seam still missing')
                        require(np.array_equal(old[name].values[good], complete[name].values[good]),
                                'Reference recovery changed published finite seam values')
                        missing[name] = int((~good).sum())
                    published_discrepancy = {'status': 'documented_source_gap_pending_rebuild',
                                             'missing_values_in_original_published_seam': missing,
                                             'recovery_evidence': RECOVERY.relative_to(ROOT).as_posix(),
                                             'recovery_evidence_sha256': sha256(RECOVERY),
                                             'published_products_modified': False,
                                             'integration_requires_monthly_cube_and_threshold_rebuild': True}
                    old = complete
                new = standardize_seam(target.sel(**selection).load(), kind)
                names = ('u10', 'v10', 'u10_speed') if kind == 'wind' else ('hs',)
                standard[edge] = {name: _compare(old[name].values, new[name].values, f'standard/{edge}/{name}')
                                  for name in names}
                valid_name = 'wind_valid' if kind == 'wind' else 'wave_valid'
                require(np.array_equal(old[valid_name].values, new[valid_name].values), f'{edge}: validity differs')
    return {'status': 'passed', 'times': times, 'grid_shape': [len(lat), len(lon)],
            'bounds_nwse': [0, 220, -60, 280], 'variables': summaries,
            'native_seams': native, 'standardized_seams': standard, 'source_refs': refs,
            'shared_unique_standard_grid_points': 241,
            'shared_owners': {'west': 'verified_west_raw_tile_pending_integration', 'equator': 'existing_published_north'},
            'published_reference_discrepancy': published_discrepancy,
            'download_reference_correction_used': recovery is not None,
            'numeric_policy': 'differences quantified, not assumed zero; passed means schema, values and finite support valid',
            'system_publication_status': 'not_performed_by_download_verifier'}
