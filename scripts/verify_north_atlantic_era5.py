"""Offline North Atlantic export checks against native and accepted union seams."""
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

BASELINE = ROOT / 'data/processed/era5/expanded_climatology/s60_n60_e020_e280/v1/baseline/manifest.json'


def verify(path, year, month, kind):
    require(kind in VARIABLES and 2001 <= year <= 2020 and month in (10, 11), 'Unexpected task')
    spacing = .25 if kind == 'wind' else .5
    latitude = np.arange(60., -.01, -spacing)
    longitude = np.arange(280., 380.01, spacing)
    standard_latitude = np.arange(60., -.01, -.5)
    manifest = json.loads(BASELINE.read_text(encoding='utf-8'))
    cube_ref = manifest['monthly'][f'{year}-{month:02d}']['cube']
    cube_path = ROOT / cube_ref['path']
    require(sha256(cube_path) == cube_ref['sha256'], 'Accepted reference cube hash changed')
    refs = {'published_cube': cube_ref}
    native, standard, summaries = {}, {}, {}
    with xr.open_dataset(path, engine='h5netcdf') as new:
        times = check_times(new, year, month, kind)
        check_grid(new, latitude, longitude, kind)
        _schema(new, kind, 'new')
        for name in VARIABLES[kind]:
            summaries[name] = _value_summary(new[name].values, name, wave=kind == 'wave')
            if kind == 'wind':
                require(summaries[name]['missing_count'] == 0, name + ': incomplete atmospheric export')
        for label, domain, old_lon, new_lon in (
            ('280E', 'n00_n60_e220_e280', 280., 280.),
            ('20E', 'n00_n60_e020_e100', 20., 380.),
        ):
            ref = ROOT / 'data/raw/era5/expanded_climatology' / domain / 'v1' / str(year) / f'{month:02d}' / kind / 'source.nc'
            receipt_path = ref.with_name('receipt.json')
            if not receipt_path.exists():
                receipt_path = ref.with_name('download_status.json')
            receipt = json.loads(receipt_path.read_text(encoding='utf-8-sig'))
            digest = sha256(ref)
            require(digest == receipt.get('sha256', receipt.get('raw_sha256')), 'Native reference hash changed')
            refs[label] = {'path': ref.relative_to(ROOT).as_posix(), 'sha256': digest}
            # The immutable original has a documented source gap. The accepted
            # current union already includes this exact, independently re-read
            # correction. Select it only for this evidenced month and seam;
            # retain strict support comparison against the corrected reference.
            if (year, month, kind, label) == (2017, 10, 'wind', '280E'):
                index_path = ref.parent / 'corrections/correction_manifest.json'
                index = json.loads(index_path.read_text(encoding='utf-8'))
                require(index['original_path'] == refs[label]['path'] and
                        index['original_sha256'] == digest and index['original_finite_values_unchanged'],
                        'Correction index does not bind original reference')
                evidence_path = ROOT / index['recovery_evidence']
                evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
                corrected = ROOT / index['preferred_source_for_future_rebuild']
                corrected_hash = sha256(corrected)
                require(corrected_hash == index['preferred_source_sha256'] == evidence['corrected_sha256'] ==
                        'de16ba062f96e86832c791927f88e09553532c63e86685db4ab2df52f77800dc',
                        'Verified northern source correction hash changed')
                require(evidence['status'] == 'verified_complete_reference' and
                        evidence['original_path'] == refs[label]['path'] and evidence['original_sha256'] == digest and
                        evidence['corrected_path'] == corrected.relative_to(ROOT).as_posix(),
                        'Correction recovery evidence identity mismatch')
                require(all(item['new_missing'] == 0 and item['existing_finite_values_unchanged']
                            for item in evidence['variables'].values()), 'Correction is not a verified exact-source recovery')
                refs[label] = {'path': corrected.relative_to(ROOT).as_posix(), 'sha256': corrected_hash,
                               'original_reference': refs[label],
                               'correction_index': {'path': index_path.relative_to(ROOT).as_posix(), 'sha256': sha256(index_path)},
                               'recovery_evidence': {'path': evidence_path.relative_to(ROOT).as_posix(), 'sha256': sha256(evidence_path)}}
                ref = corrected
            native[label] = {}
            with xr.open_dataset(ref, engine='h5netcdf') as raw:
                raw = raw.assign_coords(longitude=raw.longitude.values % 360)
                check_times(raw, year, month, label)
                require(np.array_equal(raw.valid_time, new.valid_time), 'Native reference time mismatch')
                for name in VARIABLES[kind]:
                    a = raw[name].sel(longitude=old_lon, latitude=latitude).values
                    b = new[name].sel(longitude=new_lon).values
                    native[label][name] = _compare(a, b, label + ' native ' + name)
        with xr.open_dataset(cube_path, engine='h5netcdf') as old:
            require(np.array_equal(old.valid_time, new.valid_time), 'Published reference time mismatch')
            for label, old_lon, new_lon in (('280E', 280., 280.), ('20E', 20., 380.)):
                standard[label] = {}
                a = old.sel(longitude=old_lon, latitude=standard_latitude)
                b = new.sel(longitude=new_lon, latitude=standard_latitude)
                for name in VARIABLES[kind]:
                    dest = 'hs' if name == 'swh' else name
                    standard[label][dest] = _compare(a[dest].values, b[name].values, label + ' standard ' + dest)
                if kind == 'wind':
                    standard[label]['u10_speed'] = _compare(a.u10_speed.values,
                        np.hypot(b.u10.values, b.v10.values), label + ' standard speed')
    return {'status': 'passed', 'times': times, 'grid_shape': [len(latitude), len(longitude)],
            'bounds_geographic_nwse': [60, -80, 0, 20], 'bounds_unwrapped_nwse': [60, 280, 0, 380],
            'longitude_convention': 'continuous unwrapped degrees east', 'variables': summaries,
            'native_seams': native, 'standardized_seams': standard, 'source_refs': refs,
            'standard_overlap_grid_cells': 242, 'shared_boundary_owner': 'accepted s60_n60_e020_e280 union',
            'numerical_comparison_scope': 'schema, all values, hash identity and finite support checked; nonzero numerical differences require review before publication'}
