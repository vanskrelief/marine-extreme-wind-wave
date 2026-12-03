"""扩窗事件的独立关联覆盖层；沿用冻结 P4-01，不改目录或人工意见。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from src.member_a.track_evidence_v2 import align_track, load_historical_tracks
from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path
from src.member_b.typhoon_association_v2 import associate_events

ROOT = Path(__file__).resolve().parents[2]
POLICY = 'config/member_b_typhoon_association_v2.json'
IMPLEMENTATION = ('src/member_d/p4_boundary_association_v1.py',
                  'src/member_a/track_evidence_v2.py',
                  'src/member_b/typhoon_association_v2.py',
                  'src/member_b/stage3_handoff_reader.py')


def ref(root, path):
    path = Path(path)
    path = path if path.is_absolute() else safe_path(root, path.as_posix())
    return {'path': path.resolve().relative_to(root).as_posix(), 'sha256': digest(path)}


def write_new(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() != content:
        raise ValueError('immutable boundary association differs: '+str(path))
    if not path.exists():
        path.write_bytes(content)


def event_identity(manifest_sha256, source_event_id):
    """序号相同也不是原窗口对象；新身份同时绑定运行清单。"""
    return 'BND-'+canonical_id({'manifest_sha256': manifest_sha256,
                                'source_event_id': source_event_id})[:24]


def build_diagnostic(root, summary_path, output_root='outputs/member_D_p4_02/boundary_association'):
    root = Path(root).resolve()
    summary_ref, policy_ref = ref(root, summary_path), ref(root, POLICY)
    summary = read_json(safe_path(root, summary_ref['path']))
    policy = read_json(safe_path(root, POLICY))
    if policy.get('status') != 'frozen' or policy.get('default_method') != 'bounded_interpolation':
        raise ValueError('requires frozen bounded-interpolation policy')
    implementation = {name: digest(safe_path(root, name)) for name in IMPLEMENTATION}
    identity = {'schema_version': 'p4-boundary-association-v1.0', 'summary_ref': summary_ref,
                'policy_ref': policy_ref, 'implementation_sha256': implementation}
    run_id = canonical_id(identity)
    folder = safe_path(root, output_root)/run_id
    sources = [summary_ref, policy_ref]
    for name in IMPLEMENTATION:
        target = folder/'implementation'/name
        write_new(target, safe_path(root, name).read_bytes())
        sources.append(ref(root, target))
    cases = []
    for case in summary['case_results']:
        if case['status'] != 'completed_fixed_rule_diagnostic':
            continue
        run = safe_path(root, case['run_directory'])
        manifest_ref = ref(root, run/'manifest.json')
        manifest = read_json(run/'manifest.json')
        if manifest.get('status') != 'complete':
            raise ValueError('incomplete boundary source run')
        for name, checksum in manifest['artifacts'].items():
            if digest(safe_path(run, name)) != checksum:
                raise ValueError('boundary run artifact changed: '+name)
        sources.append(manifest_ref)
        with xr.open_dataset(run/'region/event_masks.nc', engine='h5netcdf') as opened:
            ds = opened.load()
        times = [pd.Timestamp(t).tz_localize('UTC').isoformat().replace('+00:00', 'Z')
                 for t in ds.valid_time.values]
        registry = load_historical_tracks(root, start_utc=times[0], end_utc=times[-1],
                                           max_source_gap_hours=policy['max_source_gap_hours'])
        for source in registry['source_refs']:
            sources.append({'path': source.get('path', source.get('source_path')),
                            'sha256': source.get('sha256', source.get('source_sha256'))})
        tracks = [align_track(t, times, mode='bounded_interpolation',
                              max_source_gap_hours=policy['max_source_gap_hours']) for t in registry['tracks']]
        old_map = {}
        for impact in case['event_impacts']:
            for source_id in impact['matched_extended_event_ids']:
                old_map.setdefault(source_id, []).append(impact['event_id'])
        events = []
        event_map = {}
        for event in read_json(run/'region/events.json'):
            source_id = event['event_id']
            new_id = event_identity(manifest_ref['sha256'], source_id)
            event_map[source_id] = new_id
            events.append({'event_id': new_id, 'source_event_id': source_id,
                           'case_id': case['case_id'], 'source_run_id': manifest['run_id'],
                           'original_catalog_ids': sorted(old_map.get(source_id, []))})
        nodes = pd.read_csv(run/'region/nodes.csv').to_dict('records')
        selected = []
        for node in nodes:
            if node.get('event_id') not in event_map:
                continue
            node['node_id'], node['t'] = int(node['node_id']), int(node['t'])
            node['cells'] = np.flatnonzero(ds.component_id.values[node['t']].ravel() == node['node_id']).astype(int).tolist()
            node['event_id'] = event_map[node['event_id']]
            selected.append(node)
        edges = pd.read_csv(run/'region/edges.csv').to_dict('records')
        for edge in edges:
            edge['source'], edge['target'] = int(edge['source']), int(edge['target'])
        lat, lon = np.meshgrid(ds.latitude.values, ds.longitude.values, indexing='ij')
        area = 6371.0088**2*np.deg2rad(.5)*(np.sin(np.deg2rad(lat+.25))-np.sin(np.deg2rad(lat-.25)))
        result = associate_events(events, selected, edges, lat, lon, area, tracks,
            method='bounded_interpolation', version=policy['version'], radius_km=policy['radius_km'],
            minimum_area_fraction=policy['minimum_area_fraction'],
            minimum_consecutive_nodes=policy['minimum_consecutive_nodes'],
            max_source_gap_hours=policy['max_source_gap_hours'])
        cases.append({'case_id': case['case_id'], 'source_run_manifest_ref': manifest_ref,
                      'analysis_window': {'start_utc': times[0], 'end_utc': times[-1]},
                      'candidate_registry_complete': False,
                      'candidate_scope': 'all_temporally_overlapping_tracks_in_available_local_annual_sources',
                      'candidate_storm_ids': sorted({t['storm_id'] for t in tracks}),
                      'source_event_mapping': events, 'result': result})
    unique = {(r['path'], r['sha256']): r for r in sources}
    for source in unique.values():
        if digest(safe_path(root, source['path'])) != source['sha256']:
            raise ValueError('association external source changed: '+source['path'])
    document = {**identity, 'identity': identity, 'run_id': run_id, 'status': 'complete',
                'source_refs': sorted(unique.values(), key=lambda r: (r['path'], r['sha256'])),
                'cases': cases, 'actor_type': 'program', 'human_reference_transferred': False,
                'independent_scoring_enabled': False, 'physical_causal_attribution': False}
    target = folder/'diagnostic.json'
    write_new(target, (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode('utf-8'))
    return ref(root, target)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--summary', required=True)
    args = parser.parse_args()
    print(json.dumps(build_diagnostic(ROOT, args.summary), ensure_ascii=False))
