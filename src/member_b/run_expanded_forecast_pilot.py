"""Identify events in the four expanded-domain forecast samples."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from importlib.metadata import version
from io import BytesIO
import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np
import pandas as pd
import xarray as xr
from shapely.affinity import translate
from shapely.geometry import box, mapping, shape

from src.member_a.track_evidence_v2 import align_track, load_operational_tracks, select_operational_tracks
from .forecast_adapter import ROOT, attach_monthly_thresholds, checked_path, require
from .forecast_events import cell_areas, identify
from .stage3_handoff_reader import canonical_id, digest, read_json, safe_path
from .typhoon_association_v2 import associate_events
from .verify_forecast_events import verify_result


SCHEMA = 'expanded-forecast-events-v1.0.0'
DOMAIN = 'n00_n60_e100_e180'
CYCLES = ['2026102812', '2026102818', '2026102900', '2026102906']
LEADS = list(range(0, 73, 3))
LAT = np.arange(60., -.1, -.5)
LON = np.arange(100., 180.1, .5)
DIMS = ('valid_time', 'latitude', 'longitude')
PHYSICAL = ('u10', 'v10', 'u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid')
THRESHOLDS = ('wind_threshold_ms', 'hs_threshold_m')
PILOT = ROOT / f'data/processed/forecast/expanded_domain_pilot/{DOMAIN}/v1/manifest.json'
PILOT_AUDIT = ROOT / 'outputs/member_A_expanded_forecast_pilot_20261030/verification.json'
BASELINE = ROOT / f'data/processed/era5/expanded_climatology/{DOMAIN}/v1/baseline'
BASELINE_ID = f'era5clim-2001_2020-3h-0p5-calendar_month-m10_m11-{DOMAIN}-v1-r01'
LEGACY = ROOT / 'data/processed/era5/climatology_2001_2020/baselines'
LEGACY_IDS = ['era5clim-2001_2020-3h-0p5-calendar_month-m10-v1-r02',
              'era5clim-2001_2020-3h-0p5-calendar_month-m11-v1-r01']
EVENT_CONTRACT = ROOT / 'config/member_b_stage3_contract_v1.json'
ASSOCIATION_CONTRACT = ROOT / 'config/member_b_typhoon_association_v2.json'
OUTPUT = ROOT / 'outputs/member_B_expanded_forecast_pilot_v1'
JSON_TABLES = ('events', 'nodes', 'edges', 'timeseries', 'review_queue', 'track_alignment', 'summary')
CYCLE_FILES = {f'{name}.json' for name in JSON_TABLES} | {
    'event_masks.nc', 'objects.geojson', 'association.json', 'threshold_coverage.json',
    'legacy_overlap.json', 'input_context.json', 'validation.json'}


def reference(path):
    return {'path': path.relative_to(ROOT).as_posix(), 'sha256': digest(path)}


def load_netcdf(ref):
    with xr.open_dataset(checked_path(ref), engine='h5netcdf') as opened:
        return opened.load()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def utc(time):
    return pd.Timestamp(time).isoformat() + 'Z'


def load_pilot():
    pilot = read_json(PILOT)
    audit = read_json(PILOT_AUDIT)
    require(audit['status'] == 'passed' and audit['pilot_manifest'] == reference(PILOT),
            'Expanded physical pilot has no matching passing independent verification')
    require(pilot['status'] == 'complete' and pilot['domain_id'] == DOMAIN and
            pilot['area_north_west_south_east'] == [60., 100., 0., 180.] and
            pilot['lead_hours'] == LEADS and [r['cycle'] for r in pilot['cycles']] == CYCLES,
            'Expanded physical pilot contract differs')
    require(audit['source_fields_checked'] == 300 and audit['target_shape_per_cycle'] == [25, 121, 161],
            'Expanded physical pilot verification is incomplete')
    return pilot


def load_baseline(folder, baseline_id, months, *, expanded=False):
    manifest_path = folder / 'manifest.json'
    manifest = read_json(manifest_path)
    require(manifest['status'] == 'published' and manifest['baseline_id'] == baseline_id and
            manifest['covered_months'] == months, 'Monthly baseline manifest identity differs')
    if expanded:
        require(manifest.get('validation', {}).get('status') == 'passed',
                'Expanded monthly baseline has no passing independent validation')
    ref = {'path': (folder / 'thresholds.nc').relative_to(ROOT).as_posix(),
           'sha256': manifest['thresholds_sha256']}
    base = load_netcdf(ref)
    require(base.attrs['baseline_id'] == baseline_id and base.month.values.tolist() == months,
            'Monthly NetCDF identity differs from manifest')
    require(base.attrs['reference_start'] == '2001-01-01' and base.attrs['reference_end'] == '2020-12-31',
            'Monthly baseline has an unexpected reference period')
    return (base, ref), reference(manifest_path)


def adapt_pilot(cube, source, *, domain=DOMAIN, longitude=LON, latitude=LAT):
    cycle = source['cycle']
    init = np.datetime64(datetime.strptime(cycle, '%Y%m%d%H'), 'ns')
    require(cube.attrs['cycle_id'] == cycle and cube.attrs['domain_id'] == domain and
            cube.attrs['timezone'] == 'UTC' and cube.attrs['source_manifest_sha256'] == source['manifest_sha256'],
            'Physical cube identity differs')
    np.testing.assert_array_equal(cube.latitude.values, latitude)
    np.testing.assert_array_equal(cube.longitude.values, longitude)
    np.testing.assert_array_equal(cube.lead_hours.values, LEADS)
    np.testing.assert_array_equal(cube.init_time.values, init)
    times = init + np.asarray(LEADS).astype('timedelta64[h]')
    np.testing.assert_array_equal(cube.valid_time.values, times)
    require(source['valid_time_start_utc'] == utc(times[0]) and source['valid_time_end_utc'] == utc(times[-1]),
            'Physical cube valid-time evidence differs')
    for name in PHYSICAL:
        require(cube[name].dims == ('lead_hours', 'latitude', 'longitude'), f'Physical field dimensions differ: {name}')
    for name in ('u10', 'v10', 'u10_speed'):
        require(cube[name].attrs['units'] == 'm/s' and not np.isinf(cube[name]).any(), f'Invalid wind field: {name}')
    require(cube.hs.attrs['units'] == 'm' and not np.isinf(cube.hs).any() and
            not bool((cube.hs < 0).any()), 'Invalid significant wave height')
    wind = np.isfinite(cube.u10.values) & np.isfinite(cube.v10.values)
    wave = np.isfinite(cube.hs.values)
    np.testing.assert_array_equal(cube.u10_speed.values, np.hypot(cube.u10.values, cube.v10.values))
    for field, values in [('wind_valid', wind), ('wave_valid', wave), ('joint_valid', wind & wave)]:
        require(cube[field].dtype == np.dtype('uint8'), f'Validity dtype differs: {field}')
        np.testing.assert_array_equal(cube[field].values, values.astype('uint8'))
    ds = cube[list(PHYSICAL) + (['domain_covered'] if 'domain_covered' in cube else [])].swap_dims({'lead_hours': 'valid_time'})
    record = {'cycle_id': cycle, 'source_id': 'ecmwf_ifs_open_data_fc_oper_wave_0p25_expanded_pilot',
              'init_time_utc': utc(init), 'cube_path': source['cube_path'], 'cube_sha256': source['cube_sha256']}
    ds.attrs.update(record)
    return ds, record


def old_domain_overlap(adapted, analysed, source, legacy_baselines):
    old_ref = {'path': source['legacy_cube_path'], 'sha256': source['legacy_cube_sha256']}
    old = load_netcdf(old_ref)
    require(old.sizes['latitude'] == old.sizes['longitude'] == 29, 'Original forecast is not on the 29×29 grid')
    small = adapted.sel(latitude=old.latitude, longitude=old.longitude)
    for name in (*PHYSICAL, 'valid_time', 'lead_hours', 'init_time'):
        np.testing.assert_array_equal(small[name].values, old[name].values)
    previous, _ = attach_monthly_thresholds(small, legacy_baselines)
    current = analysed.sel(latitude=old.latitude, longitude=old.longitude)
    rows = []
    for t, time in enumerate(small.valid_time.values):
        old_valid = previous.analysis_valid.values[t] == 1
        new_valid = current.analysis_valid.values[t] == 1
        common = old_valid & new_valid
        old_core = common & (small.u10_speed.values[t] >= previous.wind_threshold_ms.values[t]) & (small.hs.values[t] >= previous.hs_threshold_m.values[t])
        new_core = common & (small.u10_speed.values[t] >= current.wind_threshold_ms.values[t]) & (small.hs.values[t] >= current.hs_threshold_m.values[t])
        row = {'valid_time_utc': utc(time), 'common_analysis_cells': int(common.sum()),
               'legacy_only_analysis_cells': int((old_valid & ~new_valid).sum()),
               'expanded_only_analysis_cells': int((new_valid & ~old_valid).sum()),
               'legacy_joint_exceedance_on_common_cells': int(old_core.sum()),
               'expanded_joint_exceedance_on_common_cells': int(new_core.sum()),
               'differing_joint_exceedance_on_common_cells': int((old_core != new_core).sum())}
        for name in THRESHOLDS:
            delta = np.abs(current[name].values[t][common] - previous[name].values[t][common])
            row[f'{name}_max_abs_difference_on_common_cells'] = float(delta.max()) if delta.size else None
        rows.append(row)
    return {'legacy_cube': old_ref, 'legacy_baseline_refs': [ref for _, ref in legacy_baselines],
            'physical_fields_and_flags_exactly_equal': True, 'rows': rows,
            'scope': 'overlapping cells at identical valid times; no equivalence asserted for event identities'}


def associations(result, record, registry, policy):
    selection = select_operational_tracks(registry['tracks'], record['init_time_utc'], mode='strict_operational',
                                          max_bulletin_age_hours=policy['max_bulletin_age_hours'])
    masks = result['masks']
    method = policy['default_method']
    times = [utc(time) for time in masks.valid_time.values]
    aligned = [align_track(track, times, mode=method, max_source_gap_hours=policy['max_source_gap_hours'])
               for track in selection['tracks']]
    nodes = [{**node, 'event_id': node.get('event_version_id'),
              'cells': np.flatnonzero(masks.component_id.values[node['t']].ravel() == node['node_id']).tolist()}
             for node in result['nodes']]
    area, latitude, longitude = cell_areas(masks)
    evidence = associate_events([{**event, 'event_id': event['event_version_id']} for event in result['events']],
                                nodes, result['edges'], latitude, longitude, area, aligned, method=method,
                                radius_km=policy['radius_km'], minimum_area_fraction=policy['minimum_area_fraction'],
                                minimum_consecutive_nodes=policy['minimum_consecutive_nodes'],
                                max_source_gap_hours=policy['max_source_gap_hours'])
    return {**evidence, 'selection': {k: v for k, v in selection.items() if k != 'tracks'},
            'selected_track_ids': [track['track_id'] for track in selection['tracks']],
            'registry_diagnostics': registry['diagnostics'], 'candidate_universe_complete': False,
            'cutoff_basis': 'forecast_initialization', 'track_alignments': aligned}


def split_east_endpoint(geojson):
    """Wrap footprints east of 180° for display while preserving their area."""
    west = box(-180, -90, 180, 90)
    wrapped_count = 0
    for feature in geojson['features']:
        geom = shape(feature['geometry'])
        if geom.bounds[2] <= 180:
            continue
        left, right = geom.intersection(west), geom.difference(west)
        shifted = translate(right, xoff=-360)
        wrapped = left.union(shifted)
        require(wrapped.is_valid and wrapped.bounds[0] >= -180 and wrapped.bounds[2] <= 180 and
                left.union(translate(shifted, xoff=360)).equals(geom), '180°E footprint split changed geometry')
        feature['geometry'] = mapping(wrapped)
        wrapped_count += 1
    return wrapped_count


def analyse(adapted, record, contract, baselines, run_id, *, retrospective_history=False):
    ds, coverage = attach_monthly_thresholds(adapted, baselines, retrospective_history=retrospective_history)
    for name in PHYSICAL:
        np.testing.assert_array_equal(ds[name].values, adapted[name].values)
    for t, row in enumerate(coverage):
        month = int(pd.Timestamp(ds.valid_time.values[t]).month)
        require(row['utc_month'] == month, 'Threshold selection does not follow UTC valid time')
        selected = next((base for base, _ in baselines if month in base.month.values), None)
        for name in THRESHOLDS:
            values = ds[name].values[t]
            if selected is None:
                require(np.isnan(values).all() and not ds.analysis_valid.values[t].any(),
                        'Missing calendar month produced analysis support')
            else:
                np.testing.assert_array_equal(values, selected[name].sel(month=month).values)
    # Single-bulletin V1 selection is empty; the separate V2 layer uses strict as-of evidence.
    result = identify(ds, contract, record, [], run_id)
    validation = verify_result(ds, result['masks'], result, contract)
    validation['geojson_antimeridian_split_count'] = split_east_endpoint(result['geojson'])
    return result, coverage, validation


def verify_release(folder):
    manifest = read_json(folder / 'manifest.json')
    require(manifest['status'] == 'complete' and manifest['schema_version'] == SCHEMA and
            manifest['run_id'] == canonical_id(manifest['identity']), 'Invalid expanded event release identity')
    require([row['cycle_id'] for row in manifest['cycles']] == CYCLES, 'Expanded event cycle inventory differs')
    listed = manifest['files']
    actual = {path.relative_to(folder).as_posix() for path in folder.rglob('*') if path.is_file()}
    require(actual == set(listed) | {'manifest.json'}, 'Unlisted or missing expanded event artifacts')
    for name, expected in listed.items():
        require(digest(safe_path(folder, name)) == expected, f'Expanded event artifact hash differs: {name}')
    for row in manifest['cycles']:
        require(set(row['files']) == CYCLE_FILES, 'Expanded cycle artifact inventory differs')
        for name, ref in row['files'].items():
            require(ref['path'] == f"cycles/{row['cycle_id']}/{name}" and listed.get(ref['path']) == ref['sha256'],
                    'Expanded cycle artifact reference differs')
        require(read_json(safe_path(folder, row['files']['validation.json']['path']))['status'] == 'passed',
                'Expanded cycle validation is incomplete')
    for ref in manifest['identity']['source_refs']:
        checked_path(ref)
    return manifest


def mask_encoding(masks):
    return {name: {'zlib': True, 'complevel': 1, 'chunksizes': (1, 121, 161)}
            for name, value in masks.data_vars.items() if value.dims == DIMS}


def process_cycle(folder, source, pilot, contract, baselines, legacy_baselines, registry, policy, batch_id):
    cycle = source['cycle']
    physical = {'path': source['cube_path'], 'sha256': source['cube_sha256']}
    ds, record = adapt_pilot(load_netcdf(physical), source)
    run_id = canonical_id({'batch_run_id': batch_id, 'cycle_id': cycle})
    result, coverage, validation = analyse(ds, record, contract, baselines, run_id)
    masks = result['masks']
    overlap = old_domain_overlap(ds, masks, source, legacy_baselines)
    association = associations(result, record, registry, policy)
    legacy = ((masks.latitude.values[:, None] >= 20.) & (masks.latitude.values[:, None] <= 34.) &
              (masks.longitude.values[None, :] >= 118.) & (masks.longitude.values[None, :] <= 132.))
    for event in result['events']:
        mask = masks.event_number.values == event['event_number']
        event['legacy_domain_cell_times'] = int((mask & legacy).sum())
        event['expanded_only_cell_times'] = int((mask & ~legacy).sum())
    result['summary'].update(
        events_with_expanded_only_cells=sum(e['expanded_only_cell_times'] > 0 for e in result['events']),
        events_entirely_outside_legacy_grid=sum(e['legacy_domain_cell_times'] == 0 for e in result['events']),
        expanded_only_analysis_cell_times=int(((masks.analysis_valid.values == 1) & ~legacy).sum()),
        strict_operational_selected_track_count=len(association['selected_track_ids']),
    )
    masks.attrs.update(expanded_domain_id=DOMAIN, forecast_sea_ice_evidence='unknown_no_time_matched_concentration',
                       physical_pilot_manifest_sha256=pilot['sha256'])
    target = folder / 'cycles' / cycle
    target.mkdir(parents=True)
    masks.to_netcdf(target / 'event_masks.nc', engine='h5netcdf', encoding=mask_encoding(masks))
    with xr.open_dataset(target / 'event_masks.nc', engine='h5netcdf') as saved:
        xr.testing.assert_identical(saved.load(), masks)
    validation.update(netcdf_reread='passed', valid_time_month_selection='passed',
                      physical_legacy_grid_overlap='passed', raw_wave_validity_preserved=True)
    for table in JSON_TABLES:
        write_json(target / f'{table}.json', result[table])
    write_json(target / 'objects.geojson', result['geojson'])
    write_json(target / 'validation.json', validation)
    write_json(target / 'threshold_coverage.json', coverage)
    write_json(target / 'legacy_overlap.json', overlap)
    write_json(target / 'association.json', association)
    write_json(target / 'input_context.json', {
        'input_record': record, 'physical_pilot_manifest': pilot, 'physical_cube': physical,
        'baseline_refs': [ref for _, ref in baselines], 'legacy_cube': overlap['legacy_cube'],
        'utc_month_lookup': 'valid_time', 'forecast_sea_ice_evidence': 'unknown_no_time_matched_concentration',
    })
    files = {file.name: {'path': file.relative_to(folder).as_posix(), 'sha256': digest(file)}
             for file in sorted(target.iterdir())}
    print(f"{cycle}: {result['summary']['event_count']} events, {validation['node_count']} objects, verification passed", flush=True)
    return {'cycle_id': cycle, 'run_id': run_id, 'files': files,
            'event_count': result['summary']['event_count'],
            'events_with_expanded_only_cells': result['summary']['events_with_expanded_only_cells'],
            'valid_time_months': source['valid_time_months'], 'november_times': source['november_times']}


def publish():
    pilot = load_pilot()
    expanded, baseline_manifest = load_baseline(BASELINE, BASELINE_ID, [10, 11], expanded=True)
    legacy = [load_baseline(LEGACY / baseline_id, baseline_id, [month])
              for baseline_id, month in zip(LEGACY_IDS, (10, 11))]
    legacy_baselines = [baseline for baseline, _ in legacy]
    contract, policy = read_json(EVENT_CONTRACT), read_json(ASSOCIATION_CONTRACT)
    registry = load_operational_tracks(root=ROOT)
    pilot_ref = reference(PILOT)
    sources = [pilot_ref, reference(PILOT_AUDIT), expanded[1], baseline_manifest,
               reference(EVENT_CONTRACT), reference(ASSOCIATION_CONTRACT)]
    for baseline, manifest in legacy:
        sources.extend([baseline[1], manifest])
    for source in pilot['cycles']:
        sources.extend({'path': source[path_key], 'sha256': source[sha_key]}
                       for path_key, sha_key in [('cube_path', 'cube_sha256'), ('legacy_cube_path', 'legacy_cube_sha256')])
    track_refs = registry['source_refs'] + [ref for track in registry['tracks'] for ref in track['source_refs']]
    sources.extend({'path': ref.get('path', ref.get('source_path')),
                    'sha256': ref.get('sha256', ref.get('source_sha256'))} for ref in track_refs)
    sources.extend(reference(ROOT / name) for name in (
        'src/member_b/run_expanded_forecast_pilot.py', 'src/member_b/forecast_adapter.py',
        'src/member_b/forecast_events.py', 'src/member_b/identify_events.py',
        'src/member_b/verify_forecast_events.py', 'src/member_b/event_geojson.py',
        'src/member_b/typhoon_association_v2.py', 'src/member_a/track_evidence_v2.py'))
    by_path = {}
    for ref in sources:
        require(ref['path'] not in by_path or by_path[ref['path']] == ref['sha256'], 'Conflicting input hashes')
        checked_path(ref)
        by_path[ref['path']] = ref['sha256']
    identity = {'schema_version': SCHEMA, 'domain_id': DOMAIN, 'cycle_ids': CYCLES,
                'forecast_rule_version': contract['forecast_rule_version'],
                'source_refs': [{'path': path, 'sha256': sha} for path, sha in sorted(by_path.items())],
                'environment': {'python': platform.python_version(), **{name: version(name) for name in
                    ('numpy', 'pandas', 'xarray', 'scipy', 'shapely', 'h5netcdf')}}}
    run_id = canonical_id(identity)
    release = OUTPUT / 'releases' / run_id
    release.parent.mkdir(parents=True, exist_ok=True)
    if not release.exists():
        with TemporaryDirectory(prefix='.building-', dir=release.parent) as name:
            stage = Path(name)
            require(stage.resolve().is_relative_to(release.parent.resolve()), 'Stage escapes pilot releases')
            cycles = [process_cycle(stage, source, pilot_ref, contract, [expanded], legacy_baselines,
                                    registry, policy, run_id) for source in pilot['cycles']]
            manifest = {'status': 'complete', 'schema_version': SCHEMA, 'domain_id': DOMAIN,
                        'run_id': run_id, 'identity': identity, 'created_at_utc': datetime.now(timezone.utc).isoformat(),
                        'scope': 'isolated expanded forecast event pilot', 'production_activation': False,
                        'baseline_refs': [expanded[1]], 'baseline_manifest': baseline_manifest,
                        'cycles': cycles, 'files': {ref['path']: ref['sha256'] for c in cycles for ref in c['files'].values()}}
            write_json(stage / 'manifest.json', manifest)
            verify_release(stage)
            try:
                stage.rename(release)
            except FileExistsError:
                verify_release(release)
    manifest = verify_release(release)
    entry = release / 'manifest.json'
    pointer = {'status': 'complete', 'schema_version': SCHEMA, 'run_id': run_id,
               'manifest_path': entry.relative_to(OUTPUT).as_posix(), 'manifest_sha256': digest(entry)}
    staged_pointer = OUTPUT / f'.latest-{uuid4().hex}.tmp'
    write_json(staged_pointer, pointer)
    staged_pointer.replace(OUTPUT / 'latest.json')
    print(json.dumps({**pointer, 'manifest_path': entry.relative_to(ROOT).as_posix(),
                      'event_counts': {row['cycle_id']: row['event_count'] for row in manifest['cycles']}}, indent=2))
    return entry


def verify_latest():
    pointer = read_json(OUTPUT / 'latest.json')
    require(pointer['status'] == 'complete' and pointer['schema_version'] == SCHEMA, 'Expanded event pointer is incomplete')
    entry = safe_path(OUTPUT, pointer['manifest_path'])
    require(digest(entry) == pointer['manifest_sha256'], 'Expanded event pointer hash differs')
    manifest = verify_release(entry.parent)
    require(pointer['run_id'] == manifest['run_id'], 'Expanded event pointer run identity differs')
    print(json.dumps({'status': 'passed', 'manifest_path': entry.relative_to(ROOT).as_posix(),
                      'manifest_sha256': digest(entry)}, indent=2))


def check_interface():
    """Exercise the actual detector on a real physical cube with in-memory test thresholds."""
    pilot = load_pilot()
    for source in pilot['cycles']:
        adapted, record = adapt_pilot(load_netcdf({'path': source['cube_path'], 'sha256': source['cube_sha256']}), source)
    ds = adapted.isel(valid_time=slice(-6, None))  # Last 3 October and first 3 November samples.
    require(ds.valid_time.dt.month.values.tolist() == [10, 10, 10, 11, 11, 11], 'Test fixture does not cross month boundary')
    cells = None
    for y in range(1, len(LAT) - 1):
        if (ds.joint_valid.values[:, y:y+2, -3:] == 1).all() and (ds.hs.values[:, y:y+2, -2:] > 0).all() and (ds.u10_speed.values[:, y:y+2, -2:] > 0).all():
            cells = (slice(y, y+2), slice(len(LON)-2, len(LON)))
            break
    require(cells is not None, 'No physical east-edge test patch has complete values')
    y, x = cells
    arrays = {name: np.full((2, len(LAT), len(LON)), 1000., dtype='float64') for name in THRESHOLDS}
    for name, field in zip(THRESHOLDS, ('u10_speed', 'hs')):
        local_min = ds[field].values[:, y, x].min(axis=0)
        arrays[name][0, y, x] = local_min * .25
        arrays[name][1, y, x] = local_min * .50
    missing_cell = (y.start, x.start - 1)
    arrays['hs_threshold_m'][:, missing_cell[0], missing_cell[1]] = np.nan
    fixture = xr.Dataset({name: (('month', 'latitude', 'longitude'), values, {'units': unit})
                          for (name, values), unit in zip(arrays.items(), ('m/s', 'm'))},
                         coords={'month': [10, 11], 'latitude': LAT, 'longitude': LON},
                         attrs={'baseline_id': 'in-memory-fixture-only', 'source': 'test fixture in memory',
                                'reference_start': '2001-01-01', 'reference_end': '2020-12-31',
                                'seasonality': 'calendar_month', 'quantile': .95, 'sample_interval_hours': 3,
                                'variable_statistic': 'instantaneous', 'wind_variable': 'u10_speed', 'wave_variable': 'hs', 'is_demo': 0})
    test_ref = {'path': 'in-memory-fixture-only', 'sha256': '0' * 64}
    contract = read_json(EVENT_CONTRACT)
    result, coverage, validation = analyse(ds, record, contract, [(fixture, test_ref)], 'in-memory-fixture-only')
    masks = result['masks']
    require(len(result['events']) == 1 and result['events'][0]['time_count'] == 6 and
            set(result['events'][0]['boundary_flags']) >= {'spatial_boundary_touched', 'threshold_gap_boundary_touched'} and
            validation['geojson_antimeridian_split_count'] == 6, 'Expanded east-edge event or its flags differ')
    require((masks.event_number.values[:, y, x] == 1).all() and int((masks.event_number.values == 1).sum()) == 24,
            'Expanded event footprint differs')
    require((masks.wave_valid.values[:, *missing_cell] == 1).all() and
            (masks.analysis_valid.values[:, *missing_cell] == 0).all(), 'Missing threshold overwrote physical wave validity')
    missing_month, missing_coverage, _ = analyse(ds, record, contract, [(fixture.sel(month=[10]), test_ref)], 'in-memory-gap')
    require(all(row['analysis_status'] == 'missing_month_baseline' for row in missing_coverage[3:]) and
            not missing_month['masks'].event_number.values[3:].any(), 'Missing November threshold was used')
    require('next_support_unknown' in missing_month['events'][0]['boundary_flags'], 'Month gap was not reported at event boundary')
    association = associations(result, record, {'tracks': [], 'diagnostics': []}, read_json(ASSOCIATION_CONTRACT))
    require(len(association['events']) == 1 and association['events'][0]['association_status'] == 'unknown',
            'Missing strict operational track produced a definite association')
    payload = masks.to_netcdf(engine='h5netcdf', encoding=mask_encoding(masks))
    with xr.open_dataset(BytesIO(payload), engine='h5netcdf') as reopened:
        xr.testing.assert_identical(reopened.load(), masks)
    legacy = [load_baseline(LEGACY / baseline_id, baseline_id, [month])[0]
              for baseline_id, month in zip(LEGACY_IDS, (10, 11))]
    attached, _ = attach_monthly_thresholds(adapted, [(fixture, test_ref)])
    overlap = old_domain_overlap(adapted, attached, source, legacy)
    require(overlap['physical_fields_and_flags_exactly_equal'] and len(overlap['rows']) == 25,
            'Legacy grid comparison differs')
    for table in [*(result[name] for name in JSON_TABLES), result['geojson'], coverage, association, overlap]:
        json.dumps(table, allow_nan=False)
    print(json.dumps({'status': 'passed', 'scope': 'in-memory fixture only', 'physical_cycles_checked': 4,
                      'utc_months': [row['utc_month'] for row in coverage], 'expanded_east_edge_event_cells_per_time': 4,
                      'seam_split_features': validation['geojson_antimeridian_split_count'],
                      'missing_grid_and_month_thresholds_preserved_physical_fields': True,
                      'legacy_overlap_and_netcdf_roundtrip': 'passed',
                      'association_without_eligible_track': 'unknown', 'published_fixture_files': 0}, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-interface', action='store_true')
    mode.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    if args.check_interface:
        check_interface()
    elif args.verify_only:
        verify_latest()
    else:
        publish()


if __name__ == '__main__':
    main()
