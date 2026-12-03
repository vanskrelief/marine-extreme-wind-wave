"""Validate and activate polar or global IFS forecast releases."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import polar_g1_g2_domain as domain
from src.member_b.automatic_forecasts import SETTINGS, STATE, atomic_json, now, update_lock
from src.member_b.expanded_forecasts import ARCHIVE, INDEX, publish_recent
from src.member_b.vis_publish import digest, read
from src.member_c.vis_reader import VisData

FIXED_CYCLES = ('2026102812', '2026102818', '2026102900', '2026102906')
THRESHOLDS = ('wind_threshold_ms', 'hs_threshold_m')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def check_cycle(cycle, entry, thresholds, geometry=domain):
    manifest_path = ROOT / entry['manifest_path']
    manifest = read(manifest_path)
    validation = read(manifest_path.parent / 'validation.json')
    identity = manifest['identity']
    require(entry['domain_id'] == identity['domain_id'] == geometry.DOMAIN,
            f'{cycle}: incorrect forecast domain')
    require(identity['baseline']['sha256'] == digest(geometry.BASELINE / 'manifest.json'),
            f'{cycle}: different monthly baseline')
    require(validation['legacy_overlap'] == 'exact' and validation['source_fields_checked'] == 75,
            f'{cycle}: incomplete IFS source validation')
    require(validation['domain_coverage'] == geometry.describe(), f'{cycle}: incorrect coverage report')
    reader = VisData(manifest_path, expected_manifest_sha256=entry['manifest_sha256'])
    cid = 'expanded-forecast-' + cycle
    context = reader.context_metadata(cid)
    require(context['grid']['shape'] == list(geometry.COVERED.shape) and
            context['grid']['covered_grid_cells'] == int(geometry.COVERED.sum()),
            f'{cycle}: incorrect forecast context grid')
    require(context['spatial_domain']['coverage']['shape'] == geometry.describe()['shape'],
            f'{cycle}: incorrect published geographic coverage')
    frames = manifest_path.parent / manifest['contexts'][cid]['path'] / 'frames.nc'
    with xr.open_dataset(frames, engine='h5netcdf') as ds:
        require(ds.sizes['valid_time'] == 25, f'{cycle}: incomplete forecast frames')
        init = np.datetime64(datetime.strptime(cycle, '%Y%m%d%H'), 'ns')
        np.testing.assert_array_equal(ds.valid_time, init + np.arange(0, 73, 3).astype('timedelta64[h]'))
        np.testing.assert_array_equal(ds.latitude, geometry.LAT)
        np.testing.assert_array_equal(ds.longitude, geometry.LON)
        np.testing.assert_array_equal(ds.domain_covered, geometry.COVERED)
        months = ds.valid_time.dt.month.values.tolist()
        selected = {}
        uncovered = ~geometry.COVERED
        has_uncovered = bool(uncovered.any())
        for t, month in enumerate(months):
            frame = ds.isel(valid_time=t)
            for name in THRESHOLDS:
                actual = frame[name].values
                if month in thresholds.month.values:
                    np.testing.assert_array_equal(actual, thresholds[name].sel(month=month))
                else:
                    require(np.isnan(actual).all(), f'{cycle}: borrowed an unavailable month')
            if has_uncovered:
                for name in ('u10', 'v10', 'hs'):
                    require(np.isnan(frame[name].values[uncovered]).all(),
                            f'{cycle}: physical values outside covered domain')
                require(not np.any(frame.analysis_valid.values[uncovered]),
                        f'{cycle}: event analysis outside covered domain')
        for cap, rows in domain.CAP_ROWS.items():
            for group, columns in (*domain.GROUP_COLUMNS.items(), ('G3', slice(480, 720))):
                if not geometry.COVERED[rows, columns].any():
                    continue
                label = f'{"north" if cap == "N" else "south"}_{group}'
                tile = ds.isel(latitude=rows, longitude=columns)
                supported = {name: int(np.isfinite(tile[name].values).sum()) for name in ('u10', 'v10', 'hs')}
                supported['analysis_valid'] = int(np.count_nonzero(tile.analysis_valid.values))
                require(supported['u10'] > 0 and supported['v10'] > 0, f'{cycle}: missing wind in {label}')
                selected[label] = supported
        require(np.all(ds.cell_area_km2.isel(latitude=[0, -1]).values > 0),
                f'{cycle}: invalid pole cell areas')
    if cycle == FIXED_CYCLES[-1]:
        require(set(months) == {10, 11}, 'Cross-month regression cycle lost an expected month')
    points = []
    locations = [(5, 67), (120, 65), (239.5, 65), (200, -65), (50, -64), (210, 90),
                 (210, -90), (300, 60), (300, -60), (359.9, 20), (240, 65), (300, -65),
                 (359.5, 70), (0, 70), (300, 90), (300, -90)]
    for lon, lat in locations:
        selection = reader.select_point(cid, lon, lat)
        y = int(np.abs(geometry.LAT - lat).argmin())
        x = int(np.floor(lon * 2 + .5)) % len(geometry.LON)
        covered = geometry.COVERED[y, x]
        expected = 'selected' if covered else 'out_of_domain'
        require(selection['status'] == expected, f'{cycle}: unexpected coverage at {(lon, lat)}')
        if not covered:
            continue
        require((selection['grid_latitude_index'], selection['grid_longitude_index']) == (y, x),
                f'{cycle}: snapped to the wrong grid cell at {(lon, lat)}')
        data = reader.point(cid, y, x)
        require(len(data['series']) == 25, f'{cycle}: incomplete point series')
        points.append(selection['sample_coordinates'])
    return {'cycle': cycle, 'entry': entry, 'created_utc': manifest['created_utc'],
            'archive': identity['archive'], 'frames': 25, 'UTC_months': sorted(set(months)),
            'finite_forecast_points_by_added_tile': selected, 'checked_points': points,
            'event_count': len(read(frames.with_name('events.json')))}


def open_baseline(geometry=domain):
    manifest = read(geometry.BASELINE / 'manifest.json')
    path = geometry.BASELINE / 'thresholds.nc'
    require(manifest['status'] == 'published' and manifest['validation']['status'] == 'passed' and
            manifest['baseline_id'] == geometry.BASELINE_ID and digest(path) == manifest['thresholds_sha256'],
            'The target baseline has not passed independent verification')
    with xr.open_dataset(path, engine='h5netcdf') as opened:
        data = opened.load()
    np.testing.assert_array_equal(data.domain_covered, geometry.COVERED)
    return data


def activate(geometry=domain):
    with update_lock():
        thresholds = open_baseline(geometry)
        original_settings, original_index = read(SETTINGS), read(INDEX)
        require(original_settings['expanded_forecast_domain'] in (geometry.OLD_DOMAIN, geometry.DOMAIN),
                'Unexpected active baseline before cutover')
        candidate_index = original_index

        def stage_index(path, value):
            nonlocal candidate_index
            require(path == INDEX, 'Unexpected index publication destination')
            changed = [cycle for cycle, entry in value['cycles'].items()
                       if candidate_index['cycles'].get(cycle) != entry]
            candidate_index = value
            print('Candidate releases staged: ' + ', '.join(changed), flush=True)

        result = publish_recent(stage_index, limit=0, domain=geometry.DOMAIN, fixed_cycles=FIXED_CYCLES)
        if result['status'] == 'partial_failure':
            atomic_json(geometry.AUDIT / 'forecast_prepublish_failed.json', result)
            raise ValueError('Fixed-cycle publication failed: ' + str(result['errors']))
        evidence = []
        for cycle in FIXED_CYCLES:
            evidence.append(check_cycle(cycle, candidate_index['cycles'][cycle], thresholds, geometry))
            print(f'{cycle}: new-domain source, 25 frames, P95 and map points passed', flush=True)
        backup = geometry.AUDIT / 'forecast_cutover_backup.json'
        if not backup.exists():
            atomic_json(backup, {'settings': original_settings, 'index': original_index})
        settings = {**original_settings, 'expanded_forecast_domain': geometry.DOMAIN,
                    'expanded_coverage_description': geometry.describe()}
        try:
            atomic_json(INDEX, candidate_index)
            atomic_json(SETTINGS, settings)
        except Exception:
            atomic_json(INDEX, original_index)
            atomic_json(SETTINGS, original_settings)
            raise
        report = {'status': 'activated', 'activated_utc': now(), 'domain': geometry.describe(),
                  'baseline_manifest_sha256': digest(geometry.BASELINE / 'manifest.json'),
                  'settings_sha256': digest(SETTINGS), 'fixed_cycles': evidence}
        atomic_json(geometry.AUDIT / 'forecast_activation.json', report)
        print('Fixed IFS cycles verified. Scheduled forecast domain activated.', flush=True)


def verify_scheduled(geometry=domain):
    trigger = read(geometry.AUDIT / 'scheduled_update_trigger.json')
    triggered = datetime.fromisoformat(trigger['triggered_at_utc'])
    # Bind the completed run to the trigger even if the next scheduled tick has started.
    with (STATE / 'runs.jsonl').open(encoding='utf-8') as stream:
        runs = (json.loads(line) for line in stream if line.endswith('\n') and line.strip())
        automatic = next((run for run in runs if datetime.fromisoformat(run['started_utc']) >= triggered), None)
    require(automatic is not None and automatic['status'] in ('published', 'unchanged'),
            'Original automatic task has not completed this run successfully')
    archive_status = automatic['archive']
    require(datetime.fromisoformat(archive_status['started_utc']) >= triggered,
            'Open Data archive status is from before this scheduled run')
    require(archive_status['status'] == 'ok', 'Scheduled IFS archive stage did not succeed')
    require(automatic['expanded']['status'] in ('published', 'unchanged') and not automatic['expanded']['errors'],
            'Automatic expanded publication has errors')
    cycle = archive_status['latest_complete_cycle']
    entry = read(INDEX)['cycles'][cycle]
    evidence = check_cycle(cycle, entry, open_baseline(geometry), geometry)
    require(datetime.fromisoformat(evidence['created_utc']) >= triggered,
            'Latest expanded release is from before this scheduled run')
    require(evidence['archive']['sha256'] == digest(ARCHIVE / cycle / 'manifest.json'),
            'Expanded release is not bound to the scheduled IFS archive')
    require(entry['origin'] == '自动核验发布' and read(SETTINGS)['expanded_forecast_domain'] == geometry.DOMAIN,
            'New domain is not enabled for routine automatic publication')
    downloaded = any(row['cycle'] == cycle and row['status'] == 'complete'
                     for row in archive_status['attempted_cycles'])
    report = {'status': 'passed', 'trigger': trigger, 'archive': archive_status,
              'new_archive_downloaded_this_run': downloaded, 'expanded': evidence,
              'automatic_status': automatic['status'], 'automatic_expanded': automatic['expanded'],
              'verified_utc': now()}
    atomic_json(geometry.AUDIT / 'scheduled_update_validation.json', report)
    print(f'{cycle}: original scheduled task published and validated {geometry.DOMAIN}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('activate', 'verify-scheduled'))
    parser.add_argument('--global', dest='global_domain', action='store_true', help='select the complete global domain')
    args = parser.parse_args()
    geometry = domain
    if args.global_domain:
        from scripts import polar_global_domain

        geometry = polar_global_domain
    if args.mode == 'activate':
        activate(geometry)
    else:
        verify_scheduled(geometry)
