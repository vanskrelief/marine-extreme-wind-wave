"""Offline inventory only: writes planning documents; never opens remote data."""
import calendar
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sys

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import north_atlantic_domain as old
from src.member_a.prepare_expanded_forecast_pilot import decode


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def main():
    settings_path = ROOT / 'config/forecast_auto_update_v1.json'
    settings_hash = digest(settings_path)
    settings = read(settings_path)
    assert settings['expanded_forecast_domain'] == old.DOMAIN
    manifest_path = old.BASELINE / 'manifest.json'
    manifest = read(manifest_path)
    threshold_path = old.BASELINE / 'thresholds.nc'
    assert manifest['status'] == 'published'
    assert digest(threshold_path) == manifest['thresholds_sha256']
    with xr.open_dataset(threshold_path, engine='h5netcdf') as base:
        np.testing.assert_array_equal(base.latitude, old.LAT)
        np.testing.assert_array_equal(base.longitude, old.LON)
        np.testing.assert_array_equal(base.domain_covered, old.COVERED)
        assert base.domain_covered.dims == ('latitude', 'longitude')
        assert list(base.month.values) == [10, 11]
    added = ~old.COVERED
    assert int(added.sum()) == 23880
    # Closed new block includes the entire equator and the two meridian seams.
    lat = np.arange(0., -60.01, -.5)
    lon = np.arange(280., 380.01, .5)
    overlap = len(lon) + (len(lat) - 1) * 2
    assert overlap == 441 and lat.size * lon.size - overlap == int(added.sum())
    cubes = [ROOT / item['cube']['path'] for item in manifest['monthly'].values()]
    assert len(cubes) == 40 and all(p.is_file() for p in cubes)
    cycles = ['2026102812', '2026102818', '2026102900', '2026102906']
    complete = []
    for p in sorted((ROOT / 'data/forecast/ecmwf_ifs').glob('??????????/manifest.json')):
        item = read(p)
        if item.get('status') == 'complete':
            complete.append(p.parent.name)
    sample_cycle = complete[-1]
    checks = []
    for cycle in dict.fromkeys(cycles + [sample_cycle]):
        item = read(ROOT / 'data/forecast/ecmwf_ifs' / cycle / 'manifest.json')
        expected = {(p, h) for p in ('10u', '10v', 'swh') for h in range(0, 73, 3)}
        assert item['status'] == 'complete' and len(item['files']) == 75
        assert {(r['param'], r['step']) for r in item['files']} == expected
        assert all((ROOT / r['path']).is_file() for r in item['files'])
        checks.append({'cycle': cycle, 'manifest_sha256': digest(ROOT / 'data/forecast/ecmwf_ifs' / cycle / 'manifest.json'), 'fields_present': 75})
    item = read(ROOT / 'data/forecast/ecmwf_ifs' / sample_cycle / 'manifest.json')
    decodes = []
    for row in item['files']:
        if row['step'] != 0:
            continue
        path = ROOT / row['path']
        assert digest(path) == row['sha256']
        values, _ = decode(path, sample_cycle, 0, row['param'], lat, lon)
        assert values.shape == (121, 201)
        decodes.append({'parameter': row['param'], 'sha256': row['sha256'], 'shape': list(values.shape),
                        'finite_values': int(np.isfinite(values).sum()),
                        'value_at_30s_30w': float(values[60, 100])})
    assert len(decodes) == 3
    previous_raw = read(ROOT / 'data/raw/era5/expanded_climatology/n00_n60_w080_e020/v1/download_manifest.json')
    previous_bytes = sum(r['bytes'] for r in previous_raw['files'])
    tasks = []
    pairs = [(2012, 10), (2012, 11)] + [(y, m) for y in range(2001, 2021) for m in (10, 11) if y != 2012]
    for y, m in pairs:
        days = calendar.monthrange(y, m)[1]
        for kind, names, shape in [('wind', ['u10', 'v10'], [241, 401]), ('wave', ['swh'], [121, 201])]:
            folder = f'data/raw/era5/expanded_climatology/s60_n00_w080_e020/v1/{y}/{m:02d}/{kind}'
            tasks.append({'task_id': f'{y}{m:02d}-{kind}', 'phase': 'pilot' if (y, m) == (2012, 10) else 'remaining',
                          'year': y, 'month': m, 'kind': kind, 'variables': names,
                          'expected_shape_time_lat_lon': [days * 8, *shape],
                          'first_time_utc': f'{y}-{m:02d}-01T00:00:00Z',
                          'last_time_utc': f'{y}-{m:02d}-{days}T21:00:00Z',
                          'target_path': folder + '/source.nc', 'receipt_path': folder + '/receipt.json',
                          'status': 'planned_not_started'})
    plan = {
        'schema_version': 'south-atlantic-edh-download-plan-v1', 'document_date_local': '2026-11-21',
        'timezone': 'Asia/Shanghai', 'status': 'planned_not_started', 'scope': 'inventory_only',
        'automatically_executed': False, 'download_execution_authorized_this_turn': False,
        'remote_array_data_accessed': False, 'remote_track_data_accessed': False,
        'public_catalogues_consulted': True,
        'companion_document': 'docs/南大西洋80W-20E扩域_EDH数据清单.md',
        'offline_audit_path': 'docs/南大西洋80W-20E扩域_离线规划核对.json',
        'proposed_domain_id': 's60_n00_w080_e020', 'area_north_west_south_east': [0, -80, -60, 20],
        'area_unwrapped_degrees_east_nwse': [0, 280, -60, 380],
        'reference_years_inclusive': [2001, 2020], 'calendar_months': [10, 11],
        'sample_hours_utc': list(range(0, 24, 3)), 'sample_statistic': 'instantaneous', 'output_format': 'NetCDF',
        'source_groups': {
            kind: {'catalogue_url': f'https://earthdatahub.destine.eu/collections/era5/datasets/era5-single-levels-{suffix}',
                   'source_zarr_url': f'https://data.earthdatahub.destine.eu/era5/era5-single-levels-{suffix}-v0.zarr',
                   'variables': names, 'parameter_ids': ids, 'units': units, 'native_spacing_degrees': spacing,
                   'native_spatial_shape_lat_lon': shape}
            for kind, suffix, names, ids, units, spacing, shape in [
                ('wind', 'atmosphere', ['u10', 'v10'], [165, 166], 'm/s', .25, [241, 401]),
                ('wave', 'ocean-waves', ['swh'], [140229], 'm', .5, [121, 201])]},
        'standard_grid': {'spacing_degrees': .5, 'spatial_shape_lat_lon': [121, 201],
                          'latitude_start_end': [0, -60], 'longitude_start_end_unwrapped': [280, 380],
                          'longitude_selection': 'exact modulo-360 indices; no interpolation; continuous block export',
                          'wind_transform': 'exact coordinate subsampling to 0.5 then hypot(u10,v10)', 'wave_name_mapping': {'swh': 'hs'}},
        'joint_domain': {'current_domain_id': old.DOMAIN, 'proposed_domain_id': 's60_n60_global_lon',
                         'latitude_start_end_step': [60, -60, -.5], 'longitude_start_end_step': [0, 359.5, .5],
                         'spatial_shape_lat_lon': [241, 720], 'old_covered_grid_cells': 149640,
                         'new_block_grid_cells': 24321, 'overlap_grid_cells': overlap, 'net_added_grid_cells': 23880,
                         'joint_covered_grid_cells': 173520, 'joint_uncovered_grid_cells': 0,
                         'overlap_owner': 'accepted north-complete union: entire equator plus 20E and 280E; count corners once',
                         'periodic_longitude': True, 'static_domain_covered_dimensions': ['latitude', 'longitude'],
                         'preserve_all_old_covered_values_and_documented_repairs': True,
                         'current_baseline_manifest_sha256': digest(manifest_path), 'current_thresholds_sha256': digest(threshold_path)},
        'file_counts': {'wind': 40, 'wave': 40, 'total': 80, 'pilot': 2, 'remaining': 78},
        'history': {'mode': 'regional wind-wave retrospective replay; cyclone association optional',
                    'candidate_window_utc': ['2012-10-20T00:00:00Z', '2012-11-02T21:00:00Z'],
                    'candidate_frames': 112, 'selection_basis': 'same source window as existing Sandy replay for regression; no asserted South Atlantic named cyclone',
                    'additional_era5_files': 0, 'track_files_required_for_physical_replay': 0,
                    'track_policy': 'defer until an actual supported cyclone case is selected; no SA track availability asserted',
                    'required_steps': ['inspect actual new-region events; choose and freeze replay window', 'register track-free regional replay if no track evidence', 'publish main-map entry, physics, events, curves, peaks and exports'],
                    'validation_scope': 'reference-period functional replay; not independent event truth or forecast accuracy'},
        'forecast': {'source': 'existing global ECMWF IFS archive; not EDH ERA5',
                     'fixed_cycles': cycles, 'recent_cycles': 'select complete cycles at implementation time',
                     'lead_hours': list(range(0, 73, 3)), 'frames_per_cycle': 25, 'fields_per_cycle': 75,
                     'raw_parameters': ['10u', '10v', 'swh'], 'update_config': 'config/forecast_auto_update_v1.json',
                     'existing_task_name': 'ExtremeWindWave-MemberA-IFS-Archive', 'target_update_interval': 'PT3H',
                     'scheduler_state_queried_this_turn': False, 'offline_sample_cycle': sample_cycle,
                     'offline_sample_scope': 'five manifest inventories and three first-lead hashes/decodes only; no full-cycle publication validation',
                     'required_steps': ['register complete latitude-band domain', 'publish fixed and recent cycles with new baseline', 'verify all 25 frames and UTC monthly thresholds', 'activate original updater under common lock with backups', 'actually trigger original task; distinguish archive reuse from new online downloads', 'report expanded publication separately from downstream small-domain process'],
                     'cyclone_association': 'requires operational issue-time evidence; historical tracks cannot substitute'},
        'quality_requirements': ['complete unique 3-hour UTC frames and native grids', 'per-file SHA-256 receipts; no credentials',
                                 'compare both meridian seams and whole equator, physical values and missing support',
                                 'preserve all 149640 accepted points by coordinates and documented source repairs',
                                 'independent finite-sample linear P95/P99 sorted-rank checks at all 23880 new points',
                                 'retain land/ice/source NaNs; no zero fill', 'cache integrity, atomic commit, quarantine and bounded retries',
                                 'periodic four-neighbor connectivity, circular centroids and split display geometry',
                                 'memory-bounded climatology, event membership and browser display'],
        'acceptance_points': {'new_lat_lon': [[-30, -30], [-45, -15], [-.5, -30], [-60, -30]],
                              'equator_lat_lon': [[.5, -30], [0, -30], [-.5, -30]],
                              'meridian_sides_degrees_east': [[279.5, 280, 280.5], [19.5, 20, 20.5], [359.5, 0, .5]],
                              'outside_lat_lon': [[-60.5, -30], [60.5, -30]], 'old_cases': ['SANDY2012', 'ANAIS2012', 'OLAF2015', 'PHAILIN2013']},
        'storage': {'compressed_raw_export_estimate_gb': [4, 7], 'previous_same_size_north_block_bytes': previous_bytes,
                    'existing_monthly_cube_bytes': sum(p.stat().st_size for p in cubes),
                    'uncompressed_float32_core_variables_bytes': 20 * (248 + 240) * (2 * 241 * 401 + 121 * 201) * 4,
                    'october_new_cells_two_float32_arrays_bytes': 4960 * 23880 * 2 * 4,
                    'october_full_band_two_float32_arrays_bytes': 4960 * 173520 * 2 * 4,
                    'disk_free_bytes_snapshot': shutil.disk_usage(ROOT).free,
                    'must_recheck_peak_budget_before_execution': True,
                    'extra_costs': ['remote chunk overfetch/cache', 'old plus new cubes', 'quantile temporaries', 'history and forecast releases']},
        'scope_limits': {'threshold_months': [10, 11], 'other_months': 'threshold insufficient; no adjacent-month substitution',
                         'additional_new_block_files_for_other_ten_months': 400,
                         'full_longitude_60s_to_60n_after_integration': True,
                         'polar_regions_included': False, 'global_annual_event_capability_achieved': False,
                         'new_domain_state': 'proposed only; no registration, baseline, replay or forecast publication executed'},
        'tasks': tasks}
    assert len(tasks) == len({(t['year'], t['month'], t['kind']) for t in tasks}) == 80
    assert all(not (ROOT / t['target_path']).exists() for t in tasks)
    path = ROOT / 'docs/南大西洋80W-20E扩域_EDH下载计划.json'
    write(path, plan)
    assert digest(settings_path) == settings_hash
    audit = {'status': 'passed_inventory_only', 'checked_at_local': datetime.now().astimezone().isoformat(),
             'plan_sha256': digest(path), 'baseline_manifest_sha256': digest(manifest_path),
             'thresholds_hash_verified': True, 'monthly_cubes_exist': 40, 'monthly_cube_hashes_rechecked': False,
             'current_coverage': int(old.COVERED.sum()), 'block_cells': int(lat.size * lon.size),
             'overlap': overlap, 'net_added': int(added.sum()), 'union_cells': int(old.COVERED.size),
             'forecast_inventories': checks, 'first_lead_cycle': sample_cycle, 'first_lead_decodes': decodes,
             'forecast_config_sha256': settings_hash, 'forecast_config_unchanged': True,
             'new_source_files_present': 0, 'remote_data_accessed': False, 'scheduler_queried_or_modified': False,
             'limitations': 'No remote Zarr metadata/arrays, no full archive hash audit, no new thresholds or events produced.'}
    write(ROOT / plan['offline_audit_path'], audit)
    print(json.dumps({'plan': str(path), 'file_count': len(tasks), 'storage': plan['storage'], 'audit': audit}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
