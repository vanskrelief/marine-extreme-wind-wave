"""P4-01：为冻结的历史事件和真实预报发布独立关联证据，不改写事件识别结果。"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import uuid

import numpy as np
import pandas as pd
import xarray as xr

from .stage3_handoff_reader import Handoff, canonical_id, digest, read_json, safe_path
from .typhoon_association_v2 import METHODS, associate_events, compare_association_methods
from src.public_snapshot_checksums import matches_frozen_manifest_sha256
from src.member_a.track_evidence_v2 import (align_track, load_historical_tracks,
    load_operational_tracks, select_operational_tracks)

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'typhoon-association-release-v2.0'
DEFAULT_CONFIG = ROOT / 'config/member_b_typhoon_association_v2.json'
DEFAULT_OUTPUT = ROOT / 'outputs/member_B_p4_01'
HISTORY_INDEX = 'outputs/member_C_stage2_v2/handoff_v2_r02/index.json'


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                               allow_nan=False) + '\n', encoding='utf-8')


def reference(path):
    path = Path(path).resolve()
    return {'path': path.relative_to(ROOT).as_posix(), 'sha256': digest(path)}


def checked(ref):
    path = safe_path(ROOT, ref['path'])
    if not path.is_file() or digest(path) != ref['sha256']:
        raise ValueError('Source missing or changed: ' + ref['path'])
    return path


def source_reference(ref):
    return {'path': ref.get('path', ref.get('source_path')),
            'sha256': ref.get('sha256', ref.get('source_sha256'))}


def utc(value):
    return pd.Timestamp(value).tz_localize('UTC').isoformat().replace('+00:00', 'Z') if pd.Timestamp(value).tzinfo is None else pd.Timestamp(value).tz_convert('UTC').isoformat().replace('+00:00', 'Z')


def area_for(ds):
    lat, lon = np.meshgrid(ds.latitude.values, ds.longitude.values, indexing='ij')
    area = 6371.0088 ** 2 * np.deg2rad(.5) * (np.sin(np.deg2rad(lat + .25)) - np.sin(np.deg2rad(lat - .25)))
    return lat, lon, area


def current_forecast_entry():
    pointer = read_json(ROOT / 'config/forecast_active_source.json')
    if pointer.get('status') != 'verified':
        raise ValueError('No verified active forecast source')
    contract = read_json(checked({'path': pointer['contract_path'], 'sha256': pointer['contract_sha256']}))
    entry = safe_path(ROOT, contract['source']['entry'])
    bundle = Handoff(entry)
    if (bundle.manifest['run_id'] != contract['source']['run_id'] or
            digest(bundle.root / 'manifest.json') != contract['source']['manifest_sha256']):
        raise ValueError('Active forecast contract/release mismatch')
    return entry


def load_history():
    entry = ROOT / HISTORY_INDEX
    index = read_json(entry)
    if index.get('status') != 'complete':
        raise ValueError('Historical index is incomplete')
    refs = [reference(entry), *index['references'].values()]
    for ref in refs:
        checked(ref)
    catalog = read_json(checked(index['references']['catalog']))
    return catalog, refs


def load_case(case):
    folder = safe_path(ROOT, case['run_directory'])
    manifest_path = folder / 'manifest.json'
    if not matches_frozen_manifest_sha256(
        manifest_path, case['run_manifest_sha256'], digest(manifest_path), root=ROOT
    ):
        raise ValueError('Historical run manifest changed: ' + case['case_id'])
    manifest = read_json(manifest_path)
    if manifest['run_id'] != case['run_id'] or manifest.get('status') != 'complete':
        raise ValueError('Invalid historical source identity')
    for name, checksum in manifest['artifacts'].items():
        if digest(safe_path(folder, name)) != checksum:
            raise ValueError('Historical artifact changed: ' + name)
    with xr.open_dataset(folder / 'region/event_masks.nc', engine='h5netcdf') as opened:
        ds = opened.load()
    nodes = pd.read_csv(folder / 'region/nodes.csv').to_dict('records')
    edges = pd.read_csv(folder / 'region/edges.csv').to_dict('records')
    for node in nodes:
        node['node_id'], node['t'] = int(node['node_id']), int(node['t'])
        node['cells'] = np.flatnonzero(ds.component_id.values[node['t']].ravel() == node['node_id']).astype(int).tolist()
    for edge in edges:
        edge['source'], edge['target'] = int(edge['source']), int(edge['target'])
    return ds, nodes, edges, [reference(manifest_path)]


def candidates_for_window(registry, times, max_gap):
    first, last = pd.Timestamp(times[0]), pd.Timestamp(times[-1])
    margin = pd.Timedelta(hours=max_gap)
    return [track for track in registry['tracks'] if track['points'] and
            pd.Timestamp(track['points'][0]['valid_time_utc']) <= last + margin and
            pd.Timestamp(track['points'][-1]['valid_time_utc']) >= first - margin]


def align_candidates(tracks, times, policy):
    return {method: [align_track(track, times, mode=method,
             max_source_gap_hours=policy['max_source_gap_hours']) for track in tracks] for method in METHODS}


def association_rules(policy):
    return dict(radius_km=policy['radius_km'], minimum_area_fraction=policy['minimum_area_fraction'],
                minimum_consecutive_nodes=policy['minimum_consecutive_nodes'],
                max_source_gap_hours=policy['max_source_gap_hours'])


def reconstruction_diagnostic(registry, development_storm_ids, max_gap, windows=None):
    """只在开发台风原路径中留出可由不超过六小时两端包围的实测定位。"""
    errors, examples = [], []
    for track in registry['tracks']:
        if track['storm_id'] not in development_storm_ids:
            continue
        points = track['points']
        for i in range(1, len(points) - 1):
            left, point, right = points[i-1:i+2]
            target_time = pd.Timestamp(point['valid_time_utc'])
            if target_time.hour % 3 or target_time.minute or target_time.second:
                continue
            if windows is not None and not any(start <= target_time <= end for start,end in windows.get(track['storm_id'], [])):
                continue
            if (pd.Timestamp(right['valid_time_utc']) - pd.Timestamp(left['valid_time_utc'])).total_seconds() / 3600 > max_gap:
                continue
            held = deepcopy(track)
            held['points'] = [left, right]
            row = align_track(held, [point['valid_time_utc']], mode='bounded_interpolation',
                              max_source_gap_hours=max_gap)['alignment'][0]
            if row['status'] != 'interpolated':
                continue
            a, b, c, d = np.deg2rad([row['latitude'], row['longitude'], point['latitude'], point['longitude']])
            h = np.sin((a-c)/2)**2 + np.cos(a)*np.cos(c)*np.sin((b-d)/2)**2
            error = float(6371.0088 * 2 * np.arcsin(np.sqrt(np.clip(h, 0, 1))))
            errors.append(error)
            examples.append(dict(storm_id=track['storm_id'], track_id=track['track_id'],
                point_id=point['point_id'], valid_time_utc=point['valid_time_utc'],
                interpolation_error_km=error, source_point_refs=row['source_point_refs']))
    return dict(scope='development_track_reconstruction_only_not_forecast_accuracy',
                development_storm_ids=sorted(development_storm_ids), sample_count=len(errors),
                median_error_km=float(np.median(errors)) if errors else None,
                p95_error_km=float(np.percentile(errors, 95)) if errors else None,
                maximum_error_km=max(errors) if errors else None, samples=examples)


def historical_results(catalog, registry, policy, *, development_only=False):
    summaries, links, comparisons, alignments, refs = [], [], [], {}, []
    source_cases = {case['case_id']: case for case in catalog['cases']}
    grouped = {}
    for event in catalog['events']:
        if development_only and event['role'] != 'development':
            continue
        grouped.setdefault(event['canonical_case_id'], []).append(event)
    for case_id, events in grouped.items():
        ds, nodes, edges, source_refs = load_case(source_cases[case_id])
        refs.extend(source_refs)
        times = [utc(t) for t in ds.valid_time.values]
        tracks = candidates_for_window(registry, times, policy['max_source_gap_hours'])
        aligned = align_candidates(tracks, times, policy)
        alignments[case_id] = aligned
        lat, lon, area = area_for(ds)
        inputs, selected_nodes = [], []
        for event in events:
            inputs.append({'event_id': event['catalog_id'], 'catalog_id': event['catalog_id'],
                           'role': event['role'], 'case_id': case_id,
                           'source_event_id': event['canonical_source_event_id']})
            selected_nodes.extend({**node, 'event_id': event['catalog_id']} for node in nodes
                                  if node.get('event_id') == event['canonical_source_event_id'])
        result = compare_association_methods(inputs, selected_nodes, edges, lat, lon, area,
            aligned['source_times_only'], aligned['bounded_interpolation'],
            default_method=policy.get('default_method'), **association_rules(policy))
        old_events = {e['catalog_id']: e for e in events}
        for method, output in result['methods'].items():
            links.extend({**link, 'case_id': case_id, 'role': old_events[link['event_id']]['role'],
                'source_event_id':old_events[link['event_id']]['canonical_source_event_id'],
                'source_run_id':old_events[link['event_id']]['canonical_source_run_id']} for link in output['links'])
        default = policy.get('default_method', 'bounded_interpolation')
        summaries.extend({**row, 'case_id': case_id, 'role': old_events[row['event_id']]['role'],
                          'source_event_id':old_events[row['event_id']]['canonical_source_event_id'],
                          'source_run_id':old_events[row['event_id']]['canonical_source_run_id'],
                          'previous_association_status': old_events[row['event_id']]['association_status']}
                         for row in result['methods'][default]['events'])
        comparisons.extend({**row, 'case_id': case_id, 'role': old_events[row['event_id']]['role'],
                            'previous_association_status': old_events[row['event_id']]['association_status']}
                           for row in result['comparisons'])
    return dict(events=summaries, links=links, comparisons=comparisons,
                alignments=alignments, source_refs=refs)


def forecast_results(bundle, registry, policy):
    summaries, retrospective, links, cycles, alignments = [], [], [], [], {}
    for cycle_record in bundle.entry('events/cycle_catalog.json'):
        cycle = cycle_record['cycle_id']
        prefix = f'events/cycles/{cycle}/'
        events = bundle.entry(prefix + 'events.json')
        context = bundle.entry(prefix + 'input_context.json')
        cutoff = context['input_record']['init_time_utc']
        cycle_row = dict(cycle_id=cycle, as_of_utc=cutoff, cutoff_basis='forecast_initialization',
                         event_count=len(events), selections={})
        selected = {}
        for mode in ('strict_operational', 'retrospective_issued_as_of'):
            selected[mode] = select_operational_tracks(registry['tracks'], cutoff, mode=mode,
                                 max_bulletin_age_hours=policy['max_bulletin_age_hours'])
            cycle_row['selections'][mode] = {k:v for k,v in selected[mode].items() if k != 'tracks'}
            cycle_row['selections'][mode]['selected_track_ids'] = [t['track_id'] for t in selected[mode]['tracks']]
        cycles.append(cycle_row)
        if not events:
            continue
        with xr.open_dataset(bundle.path(bundle.index['entries'][prefix + 'event_masks.nc']['path']), engine='h5netcdf') as opened:
            ds = opened.load()
        nodes = bundle.entry(prefix + 'nodes.json')
        for node in nodes:
            node['cells'] = np.flatnonzero(ds.component_id.values[node['t']].ravel() == node['node_id']).astype(int).tolist()
            node['event_id'] = node.get('event_version_id')
        edges = bundle.entry(prefix + 'edges.json')
        inputs = [{**event, 'event_id':event['event_version_id']} for event in events]
        times = [utc(t) for t in ds.valid_time.values]
        lat, lon, area = area_for(ds)
        alignments[cycle] = {}
        for mode, selection in selected.items():
            aligned = align_candidates(selection['tracks'], times, policy)
            alignments[cycle][mode] = aligned
            # 业务与回顾均保留方法对照；默认结果不从回顾证据冒充当时已持有。
            result = compare_association_methods(inputs, nodes, edges, lat, lon, area,
                aligned['source_times_only'], aligned['bounded_interpolation'],
                default_method=policy['default_method'], **association_rules(policy))
            for method, output in result['methods'].items():
                links.extend({**link, 'cycle_id':cycle, 'availability_mode':mode, 'as_of_utc':cutoff} for link in output['links'])
            destination = summaries if mode == 'strict_operational' else retrospective
            destination.extend({**row, 'cycle_id':cycle, 'availability_mode':mode, 'as_of_utc':cutoff,
                'cutoff_basis':'forecast_initialization',
                'track_selection_reference':{'path':'forecast/cycles.json','cycle_id':cycle,'availability_mode':mode},
                'selection_reason_codes':sorted({reason for exclusion in selection['excluded'] for reason in exclusion['reasons']}),
                'previous_association_status':events[i]['association_status']}
                for i,row in enumerate(result['methods'][policy['default_method']]['events']))
    return dict(events=summaries, retrospective_events=retrospective, links=links,
                cycles=cycles, alignments=alignments)


def development_report(config_path=DEFAULT_CONFIG):
    policy = read_json(config_path)
    catalog, refs = load_history()
    registry = load_historical_tracks(root=ROOT)
    result = historical_results(catalog, registry, policy, development_only=True)
    development_cases = {c['case_id'] for c in catalog['cases'] if c['role'] == 'development'}
    # 编号取开发事件目录的源成员，不能拿留出事件的关联结果作方法选择依据。
    storm_ids = {str(member['storm_id']) for event in catalog['events'] if event['role'] == 'development'
                 for member in event['source_members'] if member.get('case_id') in development_cases and member.get('storm_id')}
    if not storm_ids:
        split = read_json(ROOT / 'config/member_stage2_candidate_split_v1.json')
        storm_ids = {str(c['storm_id']) for c in split['cases'] if c['role']=='development'}
    split = read_json(ROOT / 'config/member_stage2_candidate_split_v1.json')
    case_storm = {c['case_id']: str(c['storm_id']) for c in split['cases']}
    windows = {}
    for case in catalog['cases']:
        if case['role'] == 'development':
            coverage = case['coverage']
            windows.setdefault(case_storm[case['case_id']], []).append((
                pd.Timestamp(coverage['analysis_start_utc']), pd.Timestamp(coverage['analysis_end_utc'])))
    report = dict(schema_version='p4-01-development-method-comparison-v1',
        scope='20 development catalogue events; no independent skill claim; old split has known family overlap',
        source_refs=refs + [source_reference(r) for r in registry['source_refs']], event_count=len(result['events']),
        comparisons=result['comparisons'],
        reconstruction=reconstruction_diagnostic(registry, storm_ids, policy['max_source_gap_hours'], windows),
        selection_criteria=['preserve the 3-hour event graph and original 3-node/6-hour support semantics',
                            'source endpoints must bracket the time and be at most six hours apart',
                            'do not extrapolate, cross long source gaps or mix later bulletins',
                            'report interpolation provenance and development reconstruction errors',
                            'do not choose by higher association rate or holdout outcomes'])
    return report


def publish(config_path=DEFAULT_CONFIG, *, forecast_entry=None, output_path=DEFAULT_OUTPUT, adopt=True):
    config_path, output_path = Path(config_path).resolve(), Path(output_path).resolve()
    policy = read_json(config_path)
    if policy.get('status') != 'frozen' or policy.get('default_method') not in METHODS:
        raise ValueError('Freeze the development method decision before publishing all events')
    decision_path = checked(policy['development_decision'])
    decision = read_json(decision_path)
    decision_refs = [decision['development_report'], decision['independent_audit']]
    for ref in decision_refs:
        checked(ref)
    catalog, refs = load_history()
    history_registry = load_historical_tracks(root=ROOT)
    operational_registry = load_operational_tracks(root=ROOT)
    bundle = Handoff(forecast_entry or current_forecast_entry())
    historical = historical_results(catalog, history_registry, policy)
    forecast = forecast_results(bundle, operational_registry, policy)
    track_sources = [source_reference(ref) for ref in history_registry['source_refs'] + operational_registry['source_refs']]
    track_sources += [source_reference(ref) for track in operational_registry['tracks'] for ref in track['source_refs']]
    source_refs = refs + historical['source_refs'] + track_sources
    source_refs += [reference(bundle.root / 'manifest.json'), reference(config_path), reference(decision_path), *decision_refs]
    source_refs = list({r['path']:r for r in source_refs}.values())
    for ref in source_refs:
        checked(ref)
    code_refs = [reference(ROOT / name) for name in (
        'src/member_a/track_evidence_v2.py','src/member_b/typhoon_association_v2.py',
        'src/member_b/publish_typhoon_association_v2.py','src/member_b/typhoon_link_reader.py')]
    identity = dict(schema_version=SCHEMA, source_refs=source_refs, code_refs=code_refs,
                    forecast_run_id=bundle.manifest['run_id'], forecast_manifest_sha256=digest(bundle.root / 'manifest.json'),
                    historical_index_sha256=digest(ROOT / HISTORY_INDEX), parameters=policy)
    run_id = canonical_id(identity)
    release = output_path / 'releases' / run_id
    if release.exists():
        from .typhoon_link_reader import AssociationData
        if AssociationData(release / 'manifest.json').run_id != run_id:
            raise ValueError('Existing association release differs from expected identity')
    else:
        stage = output_path / ('.pending-' + uuid.uuid4().hex)
        stage.mkdir(parents=True)
        write_json(stage / 'parameters.json', policy)
        # 冻结本次实现和选法依据；后续改源码仍能核查此版本的实际字节。
        for ref in code_refs:
            target = stage / 'implementation' / ref['path']
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(checked(ref), target)
            if digest(target) != ref['sha256']:
                raise ValueError('Implementation changed during publication')
        for ref in [policy['development_decision'], *decision_refs]:
            target = stage / 'development_evidence' / Path(ref['path']).name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(checked(ref), target)
        write_json(stage / 'historical/events.json', historical['events'])
        write_json(stage / 'historical/event_typhoon_links.json', historical['links'])
        write_json(stage / 'historical/method_comparison.json', historical['comparisons'])
        write_json(stage / 'forecast/events.json', forecast['events'])
        write_json(stage / 'forecast/retrospective_events.json', forecast['retrospective_events'])
        write_json(stage / 'forecast/event_typhoon_links.json', forecast['links'])
        write_json(stage / 'forecast/cycles.json', forecast['cycles'])
        used_history = {track['track_id']: track for methods in historical['alignments'].values()
                        for tracks in methods.values() for track in tracks}
        write_json(stage / 'track_evidence.json', dict(historical_tracks=list(used_history.values()),
            operational_tracks=operational_registry['tracks'], historical_alignments=historical['alignments'],
            forecast_alignments=forecast['alignments'],
            historical_registry={k:v for k,v in history_registry.items() if k!='tracks'},
            operational_registry={k:v for k,v in operational_registry.items() if k!='tracks'}))
        historical_ids = [e['catalog_id'] for e in catalog['events']]
        forecast_ids = [e['event_version_id'] for cycle in forecast['cycles'] for e in bundle.entry(f'events/cycles/{cycle["cycle_id"]}/events.json')]
        if (sorted(historical_ids) != sorted(e['event_id'] for e in historical['events']) or
                sorted(forecast_ids) != sorted(e['event_id'] for e in forecast['events']) or
                len(set(historical_ids)) != len(historical_ids) or len(set(forecast_ids)) != len(forecast_ids)):
            raise ValueError('Event IDs changed or duplicated')
        summary = dict(status='complete', run_id=run_id, historical_event_count=len(historical_ids),
            forecast_event_version_count=len(forecast_ids), forecast_cycle_count=len(forecast['cycles']),
            historical_status_counts=dict(Counter(e['association_status'] for e in historical['events'])),
            forecast_strict_status_counts=dict(Counter(e['association_status'] for e in forecast['events'])),
            forecast_retrospective_status_counts=dict(Counter(e['association_status'] for e in forecast['retrospective_events'])),
            forecast_cycles_with_strict_tracks=sum(bool(c['selections']['strict_operational']['selected_track_ids']) for c in forecast['cycles']),
            forecast_cycles_with_retrospective_tracks=sum(bool(c['selections']['retrospective_issued_as_of']['selected_track_ids']) for c in forecast['cycles']),
            scientific_scope='spatiotemporal support, not causal attribution or forecast verification',
            candidate_universe_complete=False)
        write_json(stage / 'summary.json', summary)
        write_json(stage / 'validation.json', dict(status='passed', historical_ids_preserved=True,
            forecast_ids_preserved=True, no_event_duplication=True, wind_wave_detection_rerun=False,
            source_artifact_hashes_verified=True, selected_method_frozen_before_holdout=True))
        with (stage / 'association_before_after.csv').open('w',encoding='utf-8-sig',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=['chain','event_id','case_or_cycle','availability_mode','previous_association_status','v2_status','supported_storm_ids','candidate_coverage'])
            writer.writeheader()
            for chain, rows in [('historical',historical['events']),('forecast',forecast['events']),('forecast',forecast['retrospective_events'])]:
                for row in rows:
                    writer.writerow(dict(chain=chain,event_id=row['event_id'],case_or_cycle=row.get('case_id',row.get('cycle_id')),
                        availability_mode=row.get('availability_mode','historical_best_track_retrospective'),
                        previous_association_status=row['previous_association_status'],v2_status=row['association_status'],
                        supported_storm_ids=json.dumps(row['supported_storm_ids']),candidate_coverage=row['candidate_coverage']))
        (stage / 'README.md').write_text('# P4-01 association v2\n\nImmutable evidence overlay for existing events.\n'
            'Read with AssociationData; validate the requested historical index or forecast run ID.\n'
            'Strict availability and retrospective issued-as-of evidence are distinct datasets.\n'
            'Unknown does not exclude typhoon association. No wind-wave events were recomputed.\n',encoding='utf-8')
        checksums={p.relative_to(stage).as_posix():digest(p) for p in stage.rglob('*') if p.is_file()}
        write_json(stage / 'manifest.json',dict(schema_version=SCHEMA,status='complete',run_id=run_id,identity=identity,files=checksums))
        from .typhoon_link_reader import AssociationData
        AssociationData(stage / 'manifest.json')
        release.parent.mkdir(parents=True,exist_ok=True)
        stage.rename(release)
    if adopt:
        adopt_release(release, output_path)
    return release


def adopt_release(release, output_path=DEFAULT_OUTPUT):
    from .typhoon_link_reader import AssociationData
    data = AssociationData(Path(release) / 'manifest.json')
    from .automatic_forecasts import atomic_json
    atomic_json(Path(output_path) / 'latest.json',dict(status='complete',schema_version=SCHEMA,
        run_id=data.run_id,manifest_path=Path(release).relative_to(output_path).as_posix()+'/manifest.json',
        manifest_sha256=digest(Path(release)/'manifest.json')))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,default=DEFAULT_CONFIG)
    parser.add_argument('--forecast-entry',type=Path)
    parser.add_argument('--development-report',type=Path)
    parser.add_argument('--no-adopt',action='store_true')
    args=parser.parse_args()
    if args.development_report:
        report=development_report(args.config)
        write_json(args.development_report,report)
        print(json.dumps({'development_events':report['event_count'],'reconstruction':{k:v for k,v in report['reconstruction'].items() if k!='samples'}}))
    else:
        release=publish(args.config,forecast_entry=args.forecast_entry,adopt=not args.no_adopt)
        print(str(release))


if __name__=='__main__':
    main()
