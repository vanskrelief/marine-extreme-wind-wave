"""三组空间对照的 P4-01 关联覆盖层；不识别新事件，不迁移人工标签。"""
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
SCHEMA = 'p4-spatial-association-v1.0'
POLICY = 'config/member_b_typhoon_association_v2.json'
POLICY_SHA256 = '693eaa43d7b592dfefda95746a44557e77415d02d97d5e97f339fa8c3d82a3a2'
CATALOG = 'outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json'
CASES = ('MUIFA202212', 'BEBINCA202413')
ARMS = ('A', 'B', 'C')
OUTPUT = 'outputs/member_D_p4_02/spatial_association/releases'
IMPLEMENTATION = ('src/member_d/p4_spatial_association_v1.py',
                  'src/member_a/track_evidence_v2.py', 'src/member_b/typhoon_association_v2.py',
                  'src/member_b/stage3_handoff_reader.py')


def require(value, message):
    if not value:
        raise ValueError(message)


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode('utf-8')


def ref(root, path):
    path = Path(path)
    path = path.resolve() if path.is_absolute() else safe_path(root, path.as_posix())
    require(path.is_relative_to(root), 'association source outside workspace')
    return {'path': path.relative_to(root).as_posix(), 'sha256': digest(path)}


def check(root, source):
    path = safe_path(root, source['path'])
    require(path.is_file() and digest(path) == source['sha256'], 'association source changed: '+source['path'])
    return path


def collect_refs(value):
    found = {}
    def visit(item):
        if isinstance(item, dict):
            path, checksum = item.get('path', item.get('source_path')), item.get('sha256', item.get('source_sha256'))
            if isinstance(path, str) and isinstance(checksum, str):
                require(path not in found or found[path]['sha256'] == checksum, 'mixed association source versions')
                found[path] = {'path': path, 'sha256': checksum}
            for child in item.values():
                visit(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                visit(child)
    visit(value)
    return sorted(found.values(), key=lambda r: r['path'])


def event_identity(manifest_sha256, source_event_id):
    return 'SPA-'+canonical_id({'manifest_sha256': manifest_sha256, 'source_event_id': source_event_id})[:24]


def policy_source_refs(root, policy_ref, bound=None):
    """绑定原P4-01政策、开发决策及其两个冻结proof，不重选参数。

    source_audit是当时审计的历史快照；其旧活动指针不当作本轮当前指针。
    开发比较的直接输入另逐一校验，避免只保存一句frozen声明。
    """
    require(policy_ref == {'path': POLICY, 'sha256': POLICY_SHA256}, 'requires exact frozen P4-01 policy')
    policy = read_json(check(root, policy_ref))
    decision = read_json(check(root, policy['development_decision']))
    require(decision.get('schema_version') == 'p4-01-method-decision-v1' and
            decision.get('status') == 'frozen' and decision.get('frozen_utc') and
            decision.get('default_method') == policy['default_method'] == 'bounded_interpolation' and
            decision.get('maximum_source_gap_hours') == policy['max_source_gap_hours'] == 6,
            'P4-01 development decision does not prove the frozen method')
    development = read_json(check(root, decision['development_report']))
    audit = read_json(check(root, decision['independent_audit']))
    require(development.get('schema_version') == 'p4-01-development-method-comparison-v1' and
            audit.get('audit_schema_version') == 'p4-01-source-audit-v1', 'P4-01 decision proof schema differs')
    refs = collect_refs([policy_ref, policy, decision, development.get('source_refs', [])])
    for source in refs:
        if bound is not None:
            require(bound.get(source['path']) == source, 'spatial association omitted P4-01 decision/proof source: '+source['path'])
        check(root, source)
    return policy, refs


def validate_audited_input(manifest, report, audit, manifest_ref, report_ref):
    require(manifest.get('schema_version') == 'p4-spatial-controlled-diagnostic-v1.0' and
            manifest.get('status') == 'complete' and manifest['run_id'] == canonical_id(manifest['identity']),
            'requires complete controlled spatial release')
    require(audit.get('status') == 'passed' and audit.get('schema_version') == 'p4-independent-spatial-controls-audit-v1.0' and
            audit.get('audit_run_id') == canonical_id({k: v for k, v in audit.items() if k != 'audit_run_id'}) and
            audit.get('manifest_ref') == manifest_ref and audit.get('report_ref') == report_ref,
            'independent audit does not match controlled spatial release')
    rows = report.get('case_results', [])
    require(len(rows) == 2 and {r.get('case_id') for r in rows} == set(CASES), 'requires exactly two spatial cases')
    for row in rows:
        require(row.get('role') == 'development' and set(row.get('arms', {})) == set(ARMS), 'requires six development arms')
    require(report.get('human_reference_transferred') is False and report.get('independent_scoring_enabled') is False,
            'spatial release grants unsupported manual/scoring scope')


def validate_controlled_arms(document, report):
    """覆盖层必须恰好来自被审计controlled包的六个实际arm及全部事件。"""
    expected = {row['case_id']: row for row in report['case_results']}
    cases = document.get('case_results', [])
    require(len(cases) == 2 and {case.get('base_case_id') for case in cases} == set(CASES),
            'spatial association case scope differs')
    all_event_ids = []
    for case in cases:
        case_id = case['base_case_id']
        require(case.get('case_id') == case_id and set(case.get('arms', {})) == set(ARMS), 'spatial association arm missing')
        for name, arm in case['arms'].items():
            actual = expected[case_id]['arms'][name]
            require(arm.get('base_case_id') == case_id and arm.get('arm') == name and
                    arm.get('source_run_manifest_ref') == actual['manifest_ref'] and
                    arm.get('source_run_id') == actual['source_run_id'],
                    'spatial association arm is not the audited controlled arm: '+case_id+'/'+name)
            source_events = arm['source_event_mapping']
            expected_sources = {event['event_id'] for event in actual['events']}
            require(len(source_events) == actual['event_record_count'] == len(expected_sources) and
                    {event['source_event_id'] for event in source_events} == expected_sources,
                    'spatial association controlled event inventory differs')
            ids = [event['event_id'] for event in source_events]
            result_ids = [event['event_id'] for event in arm['result']['events']]
            require(len(set(ids)) == len(ids) and len(result_ids) == len(ids) and set(result_ids) == set(ids),
                    'spatial association result event scope differs')
            all_event_ids.extend(ids)
            for flag in ('candidate_registry_complete', 'human_reference_transferred', 'physical_causal_attribution'):
                require(arm.get(flag) is False, 'spatial association arm grants unsupported scope')
            require(all(event.get('human_reference_transferred') is False for event in source_events),
                    'spatial association source event inherited human reference')
    require(len(all_event_ids) == len(set(all_event_ids)), 'spatial association mixed identities across six arms')
    return len(all_event_ids)


def original_mapping(before, after):
    """直接 A→本组格点时次交集，不以编号或经 B 的传递关系猜身份。"""
    crop = after.sel(valid_time=before.valid_time, latitude=before.latitude, longitude=before.longitude)
    left = {int(k): v for k, v in json.loads(before.attrs['event_number_mapping']).items()}
    right = {int(k): v for k, v in json.loads(after.attrs['event_number_mapping']).items()}
    a, b = before.event_number.values, crop.event_number.values
    for values, mapping in ((a, left), (after.event_number.values, right)):
        require(set(np.unique(values[values > 0])) == set(mapping) and len(set(mapping.values())) == len(mapping),
                'invalid published event mask identity')
    rows, pairs = [], []
    for key, name in sorted(left.items()):
        mask = a == key
        matched = sorted(int(v) for v in np.unique(b[mask]) if v > 0)
        rows.append({'original_source_event_id': name, 'matched_source_event_ids': [right[v] for v in matched],
                     'original_cell_times': int(mask.sum()), 'retained_original_cell_times': int((mask & (b > 0)).sum())})
        pairs.extend({'original_source_event_id': name, 'source_event_id': right[v],
                      'shared_cell_times': int((mask & (b == v)).sum())} for v in matched)
    used = {p['source_event_id'] for p in pairs}
    return {'method': 'direct_same_UTC_grid_cell_time_intersection_from_A', 'rows': rows, 'pairs': pairs,
            'unmatched_original_source_event_ids': [r['original_source_event_id'] for r in rows if not r['matched_source_event_ids']],
            'source_event_ids_without_original_overlap': sorted(set(right.values())-used)}


def _run(root, arm):
    from src.member_b.run_member_b import verify_run
    manifest_path = check(root, arm['manifest_ref']); folder = manifest_path.parent
    manifest = verify_run(folder)
    require(manifest['run_id'] == arm['source_run_id'], 'association arm run differs')
    with xr.open_dataset(folder/'region/event_masks.nc', engine='h5netcdf') as opened:
        masks = opened.load()
    events = read_json(folder/'region/events.json')
    require(len(events) == len({e['event_id'] for e in events}), 'duplicate spatial source event')
    sources = [arm['manifest_ref'], ref(root, folder/'config.json')]
    sources.extend(ref(root, folder/name) for name in manifest['artifacts'])
    config = read_json(folder/'config.json')
    for name in ('input', 'track_input'):
        if config.get(name):
            sources.append(ref(root, config[name]))
    if manifest.get('baseline_path'):
        sources.append(ref(root, manifest['baseline_path']))
    return {'folder': folder, 'manifest': manifest, 'masks': masks, 'events': events}, sources


def _associate_arm(root, case_id, arm_name, run, manifest_ref, mapping, catalogs, policy, registry, tracks):
    masks, manifest = run['masks'], run['manifest']
    times = [pd.Timestamp(t).tz_localize('UTC').isoformat().replace('+00:00', 'Z') for t in masks.valid_time.values]
    source_map = []
    for event in run['events']:
        source_id = event['event_id']
        original = sorted({p['original_source_event_id'] for p in mapping['pairs'] if p['source_event_id'] == source_id})
        source_map.append({'event_id': event_identity(manifest_ref['sha256'], source_id),
            'association_event_id': event_identity(manifest_ref['sha256'], source_id),
            'source_event_id': source_id, 'source_run_id': manifest['run_id'], 'source_run_manifest_ref': manifest_ref,
            'base_case_id': case_id, 'case_id': case_id, 'arm': arm_name,
            'original_source_event_ids': original,
            'original_catalog_ids': sorted({value for key in original for value in catalogs.get(key, [])}),
            'human_reference_transferred': False})
    by_source = {e['source_event_id']: e['event_id'] for e in source_map}
    selected = []
    for node in pd.read_csv(run['folder']/'region/nodes.csv').to_dict('records'):
        if node.get('event_id') not in by_source:
            continue
        node['node_id'], node['t'] = int(node['node_id']), int(node['t'])
        node['cells'] = np.flatnonzero(masks.component_id.values[node['t']].ravel() == node['node_id']).astype(int).tolist()
        node['event_id'] = by_source[node['event_id']]
        selected.append(node)
    edges = pd.read_csv(run['folder']/'region/edges.csv').to_dict('records')
    for edge in edges:
        edge['source'], edge['target'] = int(edge['source']), int(edge['target'])
    lat, lon = np.meshgrid(masks.latitude.values, masks.longitude.values, indexing='ij')
    area = 6371.0088**2*np.deg2rad(.5)*(np.sin(np.deg2rad(lat+.25))-np.sin(np.deg2rad(lat-.25)))
    result = associate_events(source_map, selected, edges, lat, lon, area, tracks,
        method='bounded_interpolation', version=policy['version'], radius_km=policy['radius_km'],
        minimum_area_fraction=policy['minimum_area_fraction'], minimum_consecutive_nodes=policy['minimum_consecutive_nodes'],
        max_source_gap_hours=policy['max_source_gap_hours'])
    require({e['event_id'] for e in result['events']} == {e['event_id'] for e in source_map}, 'association lost a source event')
    return {'base_case_id': case_id, 'arm': arm_name, 'source_run_manifest_ref': manifest_ref,
        'source_run_id': manifest['run_id'], 'analysis_window': {'start_utc': times[0], 'end_utc': times[-1]},
        'candidate_registry_complete': False,
        'candidate_scope': 'all_temporally_overlapping_tracks_in_available_local_annual_sources',
        'candidate_storm_ids': sorted({t['storm_id'] for t in tracks}), 'registry_diagnostics': registry['diagnostics'],
        'original_A_cell_time_mapping': mapping, 'source_event_mapping': source_map, 'result': result,
        'human_reference_transferred': False, 'physical_causal_attribution': False}


def build_diagnostic(root=ROOT, *, controlled_manifest_path, independent_audit_path, output_root=OUTPUT):
    from src.member_b.spatial_controlled_diagnostic_v1 import verify_release as verify_controlled
    root = Path(root).resolve()
    manifest_ref, audit_ref = ref(root, controlled_manifest_path), ref(root, independent_audit_path)
    folder = check(root, manifest_ref).parent
    manifest, audit, report = read_json(folder/'manifest.json'), read_json(check(root, audit_ref)), read_json(folder/'report.json')
    report_ref = ref(root, folder/'report.json')
    validate_audited_input(manifest, report, audit, manifest_ref, report_ref)
    verify_controlled(folder/'manifest.json', root=root)
    policy_ref, catalog_ref = ref(root, POLICY), ref(root, CATALOG)
    policy, policy_sources = policy_source_refs(root, policy_ref)
    catalog = read_json(check(root, catalog_ref))
    require(policy.get('status') == 'frozen' and policy.get('default_method') == 'bounded_interpolation' and
        policy.get('radius_km') == 800 and policy.get('minimum_area_fraction') == .5 and
        policy.get('minimum_consecutive_nodes') == 3 and policy.get('max_source_gap_hours') == 6,
        'requires frozen P4-01 policy, not data-selected parameters')
    implementation = {name: digest(safe_path(root, name)) for name in IMPLEMENTATION}
    sources = [manifest_ref, audit_ref, report_ref, policy_ref, catalog_ref] + policy_sources
    sources += manifest['identity']['source_refs']
    sources += audit.get('archived_implementation_refs', [])
    cases = []
    for case in report['case_results']:
        case_id = case['case_id']; runs, arms = {}, {}
        for name in ARMS:
            runs[name], refs = _run(root, case['arms'][name]); sources += refs
        catalogs = {}
        for event in catalog['events']:
            for member in event['source_members']:
                if member['case_id'] == case_id and member['source_run_id'] == runs['A']['manifest']['run_id']:
                    catalogs.setdefault(member['source_event_id'], []).append(event['catalog_id'])
        times = [pd.Timestamp(t).tz_localize('UTC').isoformat().replace('+00:00', 'Z') for t in runs['A']['masks'].valid_time.values]
        registry = load_historical_tracks(root, start_utc=times[0], end_utc=times[-1], max_source_gap_hours=policy['max_source_gap_hours'])
        sources += collect_refs(registry)
        tracks = [align_track(t, times, mode='bounded_interpolation', max_source_gap_hours=policy['max_source_gap_hours']) for t in registry['tracks']]
        for name in ARMS:
            require(np.array_equal(runs[name]['masks'].valid_time.values, runs['A']['masks'].valid_time.values), 'arm changed fixed time window')
            mapping = original_mapping(runs['A']['masks'], runs[name]['masks'])
            arms[name] = _associate_arm(root, case_id, name, runs[name], case['arms'][name]['manifest_ref'], mapping, catalogs, policy, registry, tracks)
        cases.append({'base_case_id': case_id, 'case_id': case_id, 'arms': arms})
    sources = collect_refs(sources)
    for source in sources:
        check(root, source)
    require(implementation == {name: digest(safe_path(root, name)) for name in IMPLEMENTATION}, 'association implementation changed during calculation')
    identity = {'schema_version': SCHEMA, 'controlled_manifest_ref': manifest_ref, 'independent_audit_ref': audit_ref,
                'policy_ref': policy_ref, 'source_refs': sources, 'implementation_sha256': implementation}
    run_id = canonical_id(identity); output = safe_path(root, output_root)/run_id
    document = {**identity, 'identity': identity, 'run_id': run_id, 'status': 'complete', 'case_results': cases,
        'actor_type': 'program', 'P4_01_multi_candidate_association_recomputed': True,
        'candidate_registry_complete': False, 'human_reference_transferred': False,
        'independent_scoring_enabled': False, 'physical_causal_attribution': False,
        'full_lifetime_verified': False, 'all_31_spatial_events_verified': False, 'active_pointer_modified': False}
    payloads = {'diagnostic.json': encoded(document)}
    payloads.update({'implementation/'+name: safe_path(root, name).read_bytes() for name in IMPLEMENTATION})
    import hashlib
    files = {name: hashlib.sha256(data).hexdigest() for name, data in payloads.items()}
    payloads['manifest.json'] = encoded({'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id, 'identity': identity, 'files': files})
    for name, data in payloads.items():
        path = safe_path(output, name)
        require(not path.exists() or path.read_bytes() == data, 'immutable spatial association differs')
    for name, data in payloads.items():
        path = safe_path(output, name); path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open('xb') as stream: stream.write(data)
    verify_release(output/'manifest.json', root=root)
    return {'status': 'complete', 'manifest_ref': ref(root, output/'manifest.json'), 'diagnostic_ref': ref(root, output/'diagnostic.json'),
            'case_count': 2, 'arm_count': 6, 'active_pointer_modified': False}


def verify_release(manifest_path, *, root=ROOT):
    root = Path(root).resolve(); path = Path(manifest_path)
    path = path.resolve() if path.is_absolute() else safe_path(root, path.as_posix())
    m = read_json(path); folder = path.parent
    require(m.get('schema_version') == SCHEMA and m.get('status') == 'complete' and m['run_id'] == canonical_id(m['identity']), 'invalid spatial association identity')
    require({p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()} == set(m['files'])|{'manifest.json'}, 'spatial association file inventory differs')
    for name, checksum in m['files'].items():
        require(digest(safe_path(folder, name)) == checksum, 'spatial association payload changed')
    for name, checksum in m['identity']['implementation_sha256'].items():
        require(m['files'].get('implementation/'+name) == checksum, 'spatial association implementation archive differs')
    for source in m['identity']['source_refs']:
        check(root, source)
    bound = {r['path']: r for r in m['identity']['source_refs']}
    for name in ('controlled_manifest_ref', 'independent_audit_ref', 'policy_ref'):
        source = m['identity'][name]
        require(bound.get(source['path']) == source, 'spatial association omitted parent reference')
    policy_source_refs(root, m['identity']['policy_ref'], bound)
    controlled_ref = m['identity']['controlled_manifest_ref']
    controlled_path = check(root, controlled_ref)
    controlled, audit = read_json(controlled_path), read_json(check(root, m['identity']['independent_audit_ref']))
    report_path = controlled_path.parent/'report.json'
    report_ref = ref(root, report_path)
    require(bound.get(report_ref['path']) == report_ref, 'spatial association omitted controlled report')
    report = read_json(report_path)
    validate_audited_input(controlled, report, audit, controlled_ref, report_ref)
    for source in collect_refs([controlled['identity']['source_refs'], audit.get('archived_implementation_refs', [])]):
        require(bound.get(source['path']) == source, 'spatial association omitted audited parent source')
    d = read_json(folder/'diagnostic.json')
    require(d.get('schema_version') == SCHEMA and d.get('status') == 'complete' and
            d['identity'] == m['identity'] and d['run_id'] == m['run_id'] and
            d.get('actor_type') == 'program' and d.get('P4_01_multi_candidate_association_recomputed') is True,
            'spatial association diagnostic identity differs')
    event_count = validate_controlled_arms(d, report)
    for case in d['case_results']:
        require(set(case['arms']) == set(ARMS), 'spatial association arm missing')
        for name, arm in case['arms'].items():
            require(arm['base_case_id'] == case['base_case_id'] and arm['arm'] == name, 'spatial association mixed arm identity')
            source = arm['source_run_manifest_ref']
            require(bound.get(source['path']) == source, 'spatial association omitted arm reference')
            parent = check(root, source).parent; actual_manifest = read_json(parent/'manifest.json')
            require(actual_manifest.get('status') == 'complete' and actual_manifest['run_id'] == arm['source_run_id'] and
                actual_manifest['identity']['configuration']['case_id'] == case['base_case_id'], 'spatial association actual arm differs')
            actual_events = read_json(parent/'region/events.json')
            require(len(arm['source_event_mapping']) == len(actual_events) and
                {e['source_event_id'] for e in arm['source_event_mapping']} == {e['event_id'] for e in actual_events},
                'spatial association source event inventory differs')
            for artifact, checksum in actual_manifest['artifacts'].items():
                source_artifact = {'path': (parent/artifact).relative_to(root).as_posix(), 'sha256': checksum}
                require(bound.get(source_artifact['path']) == source_artifact, 'spatial association omitted run artifact')
            for event in arm['source_event_mapping']:
                require(event['event_id'] == event_identity(arm['source_run_manifest_ref']['sha256'], event['source_event_id']) and
                    event.get('association_event_id') == event['event_id'] and
                    event['source_run_manifest_ref'] == arm['source_run_manifest_ref'] and event['source_run_id'] == arm['source_run_id'] and
                    event['arm'] == name and event['base_case_id'] == case['base_case_id'], 'spatial association event identity differs')
            require({e['event_id'] for e in arm['result']['events']} == {e['event_id'] for e in arm['source_event_mapping']}, 'spatial association event inventory differs')
    for flag in ('candidate_registry_complete', 'human_reference_transferred', 'independent_scoring_enabled',
                 'physical_causal_attribution', 'full_lifetime_verified', 'all_31_spatial_events_verified', 'active_pointer_modified'):
        require(d.get(flag) is False, 'spatial association grants unsupported scope')
    return {'status': 'passed', 'run_id': m['run_id'], 'case_count': 2, 'arm_count': 6, 'event_count': event_count,
            'source_ref_count': len(bound)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--controlled-manifest', required=True)
    parser.add_argument('--independent-audit', required=True)
    args = parser.parse_args()
    print(json.dumps(build_diagnostic(controlled_manifest_path=args.controlled_manifest, independent_audit_path=args.independent_audit), ensure_ascii=False))
