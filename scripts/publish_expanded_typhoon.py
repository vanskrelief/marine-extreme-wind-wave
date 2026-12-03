"""Publish a historical ERA5 demonstration window and a fixed-cycle association sidecar."""
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import sys
from uuid import uuid4

import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_expanded_vis_preview import Inputs, OUTPUT as PILOT
from src.member_a.track_evidence_v2 import _annual_tracks, align_track, load_operational_tracks, select_operational_tracks
from src.member_b.forecast_adapter import attach_monthly_thresholds
from src.member_b.forecast_events import cell_areas
from src.member_b.run_expanded_forecast_pilot import (
    ASSOCIATION_CONTRACT, BASELINE, BASELINE_ID, EVENT_CONTRACT, LEGACY, LEGACY_IDS, analyse, load_baseline,
)
from src.member_b.stage3_handoff_reader import canonical_id
from src.member_b.typhoon_association_v2 import associate_events
from src.member_b.vis_diagnostics import build_diagnostics
from src.member_b.vis_event_series import ARTIFACT, event_table, regional_rows
from src.member_b.vis_publish import (
    SCHEMA, common_context, digest, mask_mapping, netcdf, normalized_events, normalized_objects, utc, verify_release, write,
)

OUTPUT = ROOT / 'outputs/expanded_map_step7'
STANDARD = BASELINE.parent / 'standardized'
SMALL = LEGACY.parent / 'standardized'
CASE = 'GONI202019'
CONTEXT = 'expanded-history-' + CASE
WINDOW = ('2020-10-28T00:00:00', '2020-11-05T21:00:00')
TRACK = ROOT / 'data/raw/track/expanded_history/table2020.csv'
TRACK_SHA = 'aea5687ed19b94f1ed9801318518c9a5c2d9d852ea6138df9879c9a8f6944254'
CYCLE = '2026102906'
PHYSICAL = ('u10', 'v10', 'u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid')


def association(ds, events, nodes, edges, tracks, policy):
    times = [utc(value) for value in ds.valid_time.values]
    method = policy['default_method']
    aligned = [align_track(track, times, method, policy['max_source_gap_hours']) for track in tracks]
    area, lat, lon = cell_areas(ds)
    members = [{**node, 'event_id': node['event_version_id'],
                'cells': np.flatnonzero(ds.component_id.values[node['t']].ravel() == node['node_id']).tolist()}
               for node in nodes if node.get('event_version_id') is not None]
    evidence = associate_events(events, members, edges, lat, lon, area, aligned, method=method,
                                **{key: policy[key] for key in ('radius_km', 'minimum_area_fraction',
                                   'minimum_consecutive_nodes', 'max_source_gap_hours')})
    return {**evidence, 'track_alignments': aligned}


def historical_inputs(inputs, directory, verify):
    cubes = []
    for month in (10, 11):
        path = directory / f'2020/{month}/samples_2020{month}.nc'
        ref = inputs.add(path)
        ds = inputs.dataset(path, ref['sha256'])
        if verify:
            receipt = inputs.json(path.with_suffix('.verification.json'))
            if receipt['status'] != 'passed' or (receipt['year'], receipt['month']) != (2020, month):
                raise ValueError('Monthly ERA5 verification identity differs')
            for kind, raw in receipt['raw_sources'].items():
                inputs.add(raw['path'], raw['sha256'])
                if ds.attrs[f'{kind}_raw_sha256'] != raw['sha256']:
                    raise ValueError('Monthly ERA5 raw-source identity differs')
        cubes.append(ds.sel(valid_time=slice(*WINDOW)))
    ds = xr.concat(cubes, 'valid_time')
    np.testing.assert_array_equal(ds.valid_time.values, np.arange(np.datetime64(WINDOW[0]),
                                  np.datetime64(WINDOW[1])+np.timedelta64(3, 'h'), np.timedelta64(3, 'h')))
    return ds.assign_coords(lead_hours=('valid_time', np.arange(ds.sizes['valid_time'])*3)).assign_attrs(cycle_id=CASE)


def overlap(expanded, old):
    small = expanded.sel(latitude=old.latitude, longitude=old.longitude)
    np.testing.assert_array_equal(small.valid_time, old.valid_time)
    fields = {}
    for key in PHYSICAL:
        a, b = small[key].values, old[key].values
        np.testing.assert_array_equal(np.isfinite(a), np.isfinite(b))
        if key.endswith('_valid'):
            np.testing.assert_array_equal(a, b)
        else:
            finite = np.isfinite(a)
            fields[key] = {'finite_samples': int(finite.sum()), 'max_abs_delta': float(np.max(abs(a[finite]-b[finite])))}
            if fields[key]['max_abs_delta'] > .02:
                raise ValueError(f'Overlap physical difference exceeds demonstration tolerance: {key}')
    common = (small.analysis_valid.values == 1) & (old.analysis_valid.values == 1)
    old_joint = (old.u10_speed.values >= old.wind_threshold_ms.values) & (old.hs.values >= old.hs_threshold_m.values)
    return {'fields': fields, 'validity_exact': True, 'common_analysis_cell_times': int(common.sum()),
            'joint_classification_differences': int(((small.joint_exceedance.values != old_joint) & common).sum()),
            'scope': 'same UTC and exact coordinates on old 29×29 grid; EDH versus CDS precision; tolerance 0.02 in native units'}


def track_geometry(aligned, label='天鹅 · JMA 最佳路径（事后资料）', *, continuous_longitude=False):
    features = []
    previous = None
    for row in aligned['alignment']:
        if row['status'] == 'missing':
            previous = None
            continue
        longitude = row['longitude'] % 360 if continuous_longitude else row['longitude']
        position = [longitude, row['latitude']]
        display = [longitude - 360 if longitude > 180 else longitude, row['latitude']]
        props = {'valid_time_utc': row['valid_time_utc'], 'point_status': row['status'],
                 'storm_id': aligned['storm_id'], 'label': label}
        features.append({'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': display}, 'properties': props})
        if previous is not None:
            start_east, end_east = previous[0] > 180, longitude > 180
            start = [previous[0] - 360 if start_east else previous[0], previous[1]]
            if continuous_longitude and start_east != end_east:
                fraction = (180 - previous[0]) / (longitude - previous[0])
                lat = previous[1] + fraction * (position[1] - previous[1])
                a, b = (-180, 180) if start_east else (180, -180)
                lines = [[start, [a, lat]], [[b, lat], display]]
                geom = {'type': 'MultiLineString', 'coordinates': [line for line in lines if line[0] != line[1]]}
            else:
                geom = {'type': 'LineString', 'coordinates': [start, display]}
            features.append({'type': 'Feature', 'geometry': geom, 'properties': {'label': props['label']}})
        previous = position
    return {'type': 'FeatureCollection', 'features': features}


def write_history_release(release, identity, context, result, track, evidence, validation):
    run_id, cid = context['dataset_version'], context['context_id']
    fields = result['masks']
    event_ids = {event['event_version_id']: event['event_version_id'] for event in result['events']}
    masks = mask_mapping(fields, event_ids)
    diagnostics = build_diagnostics(fields.drop_vars('lead_hours'), masks)
    stage = release.with_name('.pending-' + uuid4().hex)
    folder = stage / 'contexts' / cid
    folder.mkdir(parents=True)
    for name in ('frames', 'membership'):
        diagnostics[name].attrs.update(dataset_version=run_id, context_id=cid)
        netcdf(folder / (name + '.nc'), diagnostics[name])
    for name, value in {'context.json': context, 'point_statistics.json': diagnostics['points'],
                        'summary.json': diagnostics['summary'], 'regional_series.json': regional_rows(diagnostics['regional_series']),
                        'events.json': normalized_events(result['events'], event_ids, []),
                        'objects.geojson': normalized_objects(result['geojson'], event_ids, fields.valid_time.values),
                        'track.geojson': track, ARTIFACT: event_table(diagnostics['frames'], diagnostics['membership'], result['timeseries']),
                        'association.json': evidence, 'validation.json': validation}.items():
        write(folder / name, value)
    write(stage / 'manifest.json', {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id,
          'identity': identity, 'created_utc': datetime.now(timezone.utc).isoformat(),
          'contexts': {cid: {'path': f'contexts/{cid}', 'mode': 'history', 'case_id': context['case_id'], 'cycle_id': None,
                             'frame_count': fields.sizes['valid_time'], 'grid_shape': context['grid']['shape'],
                             'event_family_count': len(masks)}},
          'files': {p.relative_to(stage).as_posix(): digest(p) for p in stage.rglob('*') if p.is_file()}})
    verify_release(stage / 'manifest.json')
    inputs = Inputs()
    for ref in identity['sources']:
        inputs.add(ref['path'], ref['sha256'])
    stage.rename(release)


def history():
    inputs = Inputs()
    expanded = historical_inputs(inputs, STANDARD, True)
    small = historical_inputs(inputs, SMALL, False)
    baseline, baseline_manifest = load_baseline(BASELINE, BASELINE_ID, [10, 11], expanded=True)
    old_baselines = []
    for month, label in zip((10, 11), LEGACY_IDS, strict=True):
        old, manifest = load_baseline(LEGACY / label, label, [month])
        old_baselines.append(old)
        inputs.add(manifest['path'], manifest['sha256'])
        inputs.add(old[1]['path'], old[1]['sha256'])
    inputs.add(baseline_manifest['path'], baseline_manifest['sha256'])
    inputs.add(baseline[1]['path'], baseline[1]['sha256'])
    track_ref = inputs.add(TRACK, TRACK_SHA)
    contract = inputs.json(EVENT_CONTRACT)
    policy = inputs.json(ASSOCIATION_CONTRACT)
    for name in (__file__, 'src/member_b/forecast_events.py', 'src/member_b/verify_forecast_events.py',
                 'src/member_b/vis_diagnostics.py', 'src/member_b/vis_event_series.py',
                 'src/member_a/track_evidence_v2.py', 'src/member_b/typhoon_association_v2.py',
                 'src/member_b/vis_publish.py', 'src/member_b/run_expanded_forecast_pilot.py', 'src/member_b/forecast_adapter.py'):
        inputs.add(name)
    identity = {'builder': 'expanded-era5-goni-demonstration-v1', 'window': list(WINDOW),
                'sources': sorted(inputs.refs.values(), key=lambda row: row['path'])}
    run_id = canonical_id(identity)
    release = OUTPUT / 'releases' / run_id
    path = release / 'manifest.json'
    if not release.exists():
        monthly_sources = {month: inputs.refs[(STANDARD / f'2020/{month}/samples_2020{month}.nc')
                                             .relative_to(ROOT).as_posix()] for month in (10, 11)}
        record = {'cycle_id': CASE, 'source_id': 'ERA5_EDH_export_3h_0p5', 'cube_path': 'context.json',
                  'cube_sha256': canonical_id(monthly_sources)}
        result, coverage, validation = analyse(expanded, record, contract, [baseline], run_id, retrospective_history=True)
        for event in result['events']:
            event['source_reference'] = 'context.json#/source_files/era5_monthly_cubes'
            for kind in ('wind_peak', 'wave_peak'):
                peak = event[kind]
                stamp = datetime.fromisoformat(peak['time_utc'])
                ref = monthly_sources[stamp.month]
                locator = peak['evidence_refs'][0]
                grid = locator['grid_indices_or_target_id']
                grid.pop('lead_index')
                grid['valid_time_index'] = (stamp.day - 1)*8 + stamp.hour//3
                locator.update(ref)
                locator.pop('lead_hours')
        fields = result['masks']
        old, _ = attach_monthly_thresholds(small, old_baselines, retrospective_history=True)
        validation['legacy_overlap'] = overlap(fields, old)
        tracks = [row for row in _annual_tracks(TRACK, ROOT) if row['points'][-1]['valid_time_utc'] >= coverage[0]['valid_time_utc']
                  and row['points'][0]['valid_time_utc'] <= coverage[-1]['valid_time_utc']]
        evidence = association(fields, result['events'], result['nodes'], result['edges'], tracks, policy)
        declared = next(track for track in evidence['track_alignments'] if track['storm_id'] == '202019')
        if sum(declared['alignment_counts'][key] for key in ('exact', 'interpolated')) < 2 or not any(
                '202019' in event['supported_storm_ids'] for event in evidence['events']):
            raise ValueError('Historical demonstration lacks validated Goni support')
        validation.update(path_counts={t['storm_id']: t['alignment_counts'] for t in evidence['track_alignments']},
                          association_statuses=dict(Counter(e['association_status'] for e in evidence['events'])),
                          goni_supported_events=[e['event_id'] for e in evidence['events'] if '202019' in e['supported_storm_ids']])
        context = common_context(CONTEXT, 'history', CASE, None, run_id, fields, {'era5_inputs': identity['sources'],
                                 'era5_monthly_cubes': {str(month): ref for month, ref in monthly_sources.items()},
                                 'jma_annual_table': track_ref}, [baseline[1]])
        context['spatial_domain'].update(bounds=[100., 0., 180., 60.], longitude_wrap_center=140.)
        context['time_window']['scope'] = 'selected_cross_month_demonstration_window'
        context['censoring']['window_is_full_storm_lifecycle'] = False
        context.update(dataset_version=run_id, init_time=None, lead_hours=None, declared_storm_id='202019',
                       coverage_by_time=coverage, diagnostic_scope='expanded_p95_event_analysis',
                       event_series_source='ERA5_event_timeseries_checked_against_membership',
                       path_coverage=declared['alignment_counts'],
                       threshold_reference_note='2001–2020 月 P95，包含演示年份 2020，供回顾演示')
        write_history_release(release, identity, context, result, track_geometry(declared), evidence, validation)
    manifest = verify_release(path)
    return {'manifest_path': path.relative_to(ROOT).as_posix(), 'manifest_sha256': digest(path),
            'run_id': manifest['run_id'], 'context_id': CONTEXT}


def forecast():
    inputs = Inputs()
    vis = inputs.json(PILOT / 'preview_entry.json')
    vis_manifest = inputs.json(vis['manifest_path'], vis['manifest_sha256'])
    pointer = ROOT / 'outputs/member_B_expanded_forecast_pilot_v1/latest.json'
    entry = inputs.json(pointer)
    path = pointer.parent / entry['manifest_path']
    manifest = inputs.json(path, entry['manifest_sha256'])
    context_id = 'expanded-forecast-' + CYCLE
    name = vis_manifest['contexts'][context_id]['path'] + '/context.json'
    context = inputs.json((ROOT / vis['manifest_path']).parent / name, vis_manifest['files'][name])
    if context['source_files']['expanded_analysis']['sha256'] != entry['manifest_sha256']:
        raise ValueError('Expanded forecast graph and VIS release differ')
    files = next(row['files'] for row in manifest['cycles'] if row['cycle_id'] == CYCLE)
    def artifact(name, reader):
        ref = files[name]
        return reader(path.parent / ref['path'], ref['sha256'])
    fields = artifact('event_masks.nc', inputs.dataset)
    events = artifact('events.json', inputs.json)
    nodes = artifact('nodes.json', inputs.json)
    edges = artifact('edges.json', inputs.json)
    policy = inputs.json(ASSOCIATION_CONTRACT)
    registry = load_operational_tracks()
    for ref in registry['source_refs']:
        inputs.add(ref['source_path'], ref['source_sha256'])
    for track in registry['tracks']:
        for ref in track['source_refs']:
            inputs.add(ref['source_path'], ref['source_sha256'])
    modes = {}
    for mode in ('strict_operational', 'retrospective_issued_as_of'):
        selection = select_operational_tracks(registry['tracks'], context['init_time'], mode,
                                             policy['max_bulletin_age_hours'])
        evidence = association(fields, events, nodes, edges, selection.pop('tracks'), policy)
        modes[mode] = {**evidence, 'selection': selection, 'registry_diagnostics': registry['diagnostics']}
    identity = {'builder': 'expanded-fixed-cycle-association-v1', 'source_vis': {k: vis[k] for k in ('run_id', 'manifest_sha256', 'manifest_path')},
                'context_id': context_id, 'init_time': context['init_time'],
                'sources': sorted(inputs.refs.values(), key=lambda row: row['path'])}
    release = OUTPUT / 'association' / canonical_id(identity)
    release.mkdir(parents=True, exist_ok=True)
    path = release / 'evidence.json'
    value = {'identity': identity, 'run_id': release.name, 'modes': modes, 'policy': policy}
    if path.exists():
        if inputs.json(path) != value:
            raise ValueError('Fixed-cycle evidence differs for immutable identity')
    else:
        temp = release / (uuid4().hex + '.json')
        write(temp, value)
        temp.replace(path)
    return {'path': path.relative_to(ROOT).as_posix(), 'sha256': digest(path), 'run_id': release.name,
            'context_id': context_id}


if __name__ == '__main__':
    OUTPUT.mkdir(parents=True, exist_ok=True)
    index = {'status': 'verified', 'history': history(), 'forecast': forecast()}
    temp = OUTPUT / (uuid4().hex + '.json')
    write(temp, index)
    temp.replace(OUTPUT / 'latest.json')
    print(index)
