"""建立P4-02独立划分、边界核查和待人工判读证据的不可变发布包。"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import csv
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

import numpy as np
import xarray as xr

from .evaluation_groups_v1 import load_historical_member_evidence, build_evaluation_groups
from .evaluation_reader_v1 import EvaluationData, SCHEMA
from .stage3_handoff_reader import Handoff, canonical_id, digest, read_json, safe_path
from .typhoon_link_reader import AssociationData
from ..member_d.reference_labels_v1 import make_reference_tasks, validate_human_labels

ROOT = Path(__file__).resolve().parents[2]
CATALOG = 'outputs/member_B_stage2_v2/event_catalog/v2_r01/catalog.json'
HISTORY = 'outputs/member_C_stage2_v2/handoff_v2_r02/index.json'
PROTOCOL = 'config/p4_evaluation_protocol_v1.json'
SNAPSHOT = 'outputs/p4_02_audit/input_snapshot_v1.json'
BOUNDARY = 'outputs/member_B_p4_02_work/time_extensions/summary.json'
INVENTORY = 'outputs/p4_02_audit/boundary_inventory.json'
IMPLEMENTATION = [
    'src/member_b/evaluation_groups_v1.py', 'src/member_b/evaluation_reader_v1.py',
    'src/member_b/publish_evaluation_v1.py', 'src/member_b/boundary_diagnostics_v1.py',
    'src/member_d/reference_labels_v1.py', 'src/member_d/p4_reference_evidence_v1.py',
    'src/member_d/p4_review_workbench.html',
]


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def ref(root, path):
    path = Path(path)
    if not path.is_absolute():
        path = safe_path(root, path.as_posix())
    return {'path': path.resolve().relative_to(root.resolve()).as_posix(), 'sha256': digest(path)}


def checked(root, source):
    path = safe_path(root, source['path'])
    if digest(path) != source['sha256']:
        raise ValueError('frozen source changed: ' + source['path'])
    return path


def capture_snapshot(root=ROOT, destination=SNAPSHOT):
    """仅首次读取活动入口；后续显式复用该快照，不混合后台新增轮次。"""
    root = Path(root).resolve()
    path = safe_path(root, destination)
    if path.exists():
        snapshot = read_json(path)
        for source in snapshot['source_refs']:
            checked(root, source)
        return snapshot
    active = read_json(root / 'config/forecast_active_source.json')
    contract_ref = {'path': active['contract_path'], 'sha256': active['contract_sha256']}
    contract = read_json(checked(root, contract_ref))
    forecast_ref = {'path': contract['source']['entry'], 'sha256': contract['source']['manifest_sha256']}
    association_ref = {'path': active['typhoon_association_v2']['manifest_path'],
                       'sha256': active['typhoon_association_v2']['manifest_sha256']}
    association = AssociationData(checked(root, association_ref))
    forecast_manifest = read_json(checked(root, forecast_ref))
    association.assert_sources(forecast_run_id=forecast_manifest['run_id'],
                               forecast_manifest_sha256=forecast_ref['sha256'],
                               historical_index_sha256=digest(root / HISTORY))
    snapshot = {'schema_version': 'p4-evaluation-input-snapshot-v1.0',
                'snapshot_policy': 'immutable_refs_captured_from_verified_active_pointer_once',
                'active_record_at_capture': active,
                'catalog_ref': ref(root, CATALOG), 'historical_index_ref': ref(root, HISTORY),
                'forecast_manifest_ref': forecast_ref, 'display_contract_ref': contract_ref,
                'association_manifest_ref': association_ref,
                'forecast_run_id': forecast_manifest['run_id'], 'association_run_id': association.run_id,
                'cycle_count': len(contract['source']['cycles']), 'last_cycle_id': contract['source']['cycles'][-1]}
    snapshot['source_refs'] = [snapshot[key] for key in ('catalog_ref', 'historical_index_ref',
        'forecast_manifest_ref', 'display_contract_ref', 'association_manifest_ref')]
    write_json(path, snapshot)
    return snapshot


def forecast_evidence(handoff, associations):
    """从冻结forecast family/masks/图重建39等实际版本；从不使用事后关联作真值。"""
    mapping = handoff.entry('matching/family_mapping.json')
    fmap = {m['event_version_id']: m for m in mapping['members']}
    if len(fmap) != len(mapping['members']):
        raise ValueError('duplicate forecast family assignment')
    amap = {event['event_id']: event for event in associations}
    records, sources, by_cycle = [], [], {}
    for key in ('events/cycle_catalog.json', 'matching/family_mapping.json', 'matching/review_queue.json'):
        name = handoff.index['entries'][key]['path']
        sources.append({'path': str(handoff.path(name)), 'sha256': handoff.files[name]})
    for cycle in handoff.entry('events/cycle_catalog.json'):
        cid = cycle['cycle_id']
        prefix = 'events/cycles/' + cid + '/'
        events = handoff.entry(prefix + 'events.json')
        by_cycle[cid] = len(events)
        if not events:
            continue
        paths = {name: handoff.index['entries'][prefix + name]['path']
                 for name in ('events.json', 'event_masks.nc', 'nodes.json', 'edges.json')}
        sources.extend({'path': str(handoff.path(name)), 'sha256': handoff.files[name]} for name in paths.values())
        nodes, edges = handoff.json(paths['nodes.json']), handoff.json(paths['edges.json'])
        node_map = {int(n['node_id']): n for n in nodes}
        if len(node_map) != len(nodes):
            raise ValueError('duplicate forecast node')
        with xr.open_dataset(handoff.path(paths['event_masks.nc']), engine='h5netcdf') as opened:
            ds = opened.load()
        if ds.attrs['run_id'] != cycle['run_id'] or ds.attrs['cycle_id'] != cid:
            raise ValueError('forecast mask source mismatch')
        times = ds.valid_time.values.astype('datetime64[ns]').astype('int64')
        if np.any(times % 3_600_000_000_000):
            raise ValueError('forecast mask UTC is not exact hour')
        hours = times // 3_600_000_000_000
        for edge in edges:
            source, target = node_map[edge['source']], node_map[edge['target']]
            if hours[target['t']] - hours[source['t']] != 3:
                raise ValueError('forecast graph edge is not 3-hour directed')
        for event in events:
            eid = event['event_version_id']
            if eid not in fmap or eid not in amap or fmap[eid]['cycle_id'] != cid:
                raise ValueError('forecast family/association join mismatch')
            if amap[eid].get('availability_mode') != 'strict_operational':
                raise ValueError('forecast support must be strict operational')
            indices = np.argwhere(ds.event_number.values == event['event_number'])
            cells = {(int(hours[t]), float(ds.latitude.values[y]), float(ds.longitude.values[x])) for t, y, x in indices}
            graph_cells = set()
            selected = [node_map[nid] for nid in event['node_ids']]
            for node in selected:
                xy = np.argwhere(ds.component_id.values[node['t']] == node['node_id'])
                if len(xy) != node['cell_count'] or node['event_version_id'] != eid:
                    raise ValueError('forecast node cells differ from original mask')
                graph_cells.update((int(hours[node['t']]), float(ds.latitude.values[y]), float(ds.longitude.values[x])) for y, x in xy)
            if not cells or cells != graph_cells:
                raise ValueError('forecast event graph/mask mismatch')
            records.append({'event_version_id': eid, 'forecast_family_id': fmap[eid]['forecast_family_id'],
                'cycle_id': cid, 'source_run_id': event['run_id'], 'start_utc': event['start_utc'],
                'end_utc': event['end_utc'], 'cells': cells, 'availability_mode': 'strict_operational',
                'association_status': amap[eid]['association_status'],
                'supported_storm_ids': amap[eid]['supported_storm_ids']})
    if {r['event_version_id'] for r in records} != set(fmap) or set(fmap) != set(amap):
        raise ValueError('forecast version universe differs between frozen sources')
    reviews = []
    for row in handoff.entry('matching/review_queue.json'):
        ids = row.get('subject_ids', [])
        if len(ids) != 2:
            raise ValueError('unsupported dependency review arity')
        reviews.append({'left_event_id': ids[0], 'right_event_id': ids[1],
                        'decision': 'uncertain_dependency', 'review_id': row['review_id'],
                        'source_status': row['status'], 'machine_screen': True,
                        'human_review_performed': False, 'reasons': row.get('reasons', [])})
    return {'members': records, 'source_refs': sources, 'reviewed_links': reviews,
            'cycle_event_counts': by_cycle, 'forecast_family_count': len({m['forecast_family_id'] for m in fmap.values()})}


def graph_review_catalog(root, catalog):
    result = deepcopy(catalog)
    cases = {case['case_id']: case for case in catalog['cases']}
    counts, source_refs = Counter(), []
    for case in cases.values():
        path = safe_path(root, case['run_directory'] + '/region/review_queue.csv')
        source_refs.append(ref(root, path))
        with path.open(encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                counts[(case['case_id'], row['event_id'])] += 1
    for event in result['events']:
        event['graph_review_count'] = sum(counts[(m['case_id'], m['source_event_id'])] for m in event['source_members'])
    return result, source_refs


def boundary_report(catalog, summaries, inventory):
    impacts, cases, spatial_reports = {}, {}, []
    for summary in summaries:
        if summary.get('status') == 'completed_two_development_spatial_representatives':
            spatial_reports.append(summary)
            continue
        if len({r['event_id'] for r in summary.get('temporal_event_impacts', [])}) != len(summary.get('temporal_event_impacts', [])):
            raise ValueError('duplicate temporal impact in one boundary summary')
        for row in summary.get('case_results', []):
            if row.get('boundary_influence_verified') or not cases.get(row['case_id'], {}).get('boundary_influence_verified'):
                cases[row['case_id']] = row
        for row in summary.get('temporal_event_impacts', []):
            # Newer revision overrides only its explicitly recomputed catalog rows.
            if row.get('boundary_influence_verified') or not impacts.get(row['event_id'], {}).get('boundary_influence_verified'):
                impacts[row['event_id']] = row
    spatial = inventory.get('spatial', {})
    spatial_flags = [e['catalog_id'] for e in catalog['events'] if e.get('spatial_boundary_touched')]
    expected = {e['catalog_id'] for e in catalog['events'] if e.get('left_time_censored') or e.get('right_time_censored')}
    if set(impacts) != expected:
        raise ValueError('boundary impacts must cover exactly the original time-censored catalog IDs')
    spatial_impacts = []
    for report in spatial_reports:
        for case in report['case_results']:
            for row in case['event_impacts']:
                for catalog_id in row['catalog_ids']:
                    spatial_impacts.append({'event_id': catalog_id, 'case_id': case['case_id'], 'diagnostic_kind': 'spatial_buffer',
                        'new_manifest_ref': case['new_manifest_ref'], 'old_manifest_ref': case['old_manifest_ref'],
                        'buffer_degrees': 2, 'spatial_impact_verified': True, **row})
    return {'schema_version': 'p4-boundary-impact-report-v1.0',
            'original_temporally_censored_count': sum(bool(e.get('left_time_censored') or e.get('right_time_censored')) for e in catalog['events']),
            'original_spatial_boundary_count': len(spatial_flags), 'spatial_event_ids': spatial_flags,
            'temporal_event_impacts': list(impacts.values()), 'case_results': list(cases.values()),
            'spatial_input_requirement': spatial,
            'scope': 'observed_domain_window_events_not_full_typhoon_footprints',
            'spatial_impact_verified': bool(spatial_reports), 'all_31_spatial_events_verified': False,
            'spatial_representative_reports': spatial_reports, 'spatial_event_impacts': spatial_impacts,
            'unresolved_spatial_events_keep_censoring': True,
            'full_event_reference_available': False, 'old_catalog_modified': False}


def boundary_source_refs(root, summaries, initial_builder):
    """收集新/旧诊断的真实外部引用；旧生成代码映射到逐字节归档副本。"""
    found = {}
    def visit(value):
        if isinstance(value, dict):
            source = None
            if isinstance(value.get('path'), str) and isinstance(value.get('sha256'), str):
                source = {'path': value['path'], 'sha256': value['sha256']}
            elif isinstance(value.get('run_directory'), str) and isinstance(value.get('manifest_sha256'), str):
                source = {'path': value['run_directory'] + '/manifest.json', 'sha256': value['manifest_sha256']}
            if source:
                if source['path'] == 'src/member_b/boundary_diagnostics_v1.py' and source['sha256'] == initial_builder['sha256']:
                    source = initial_builder
                checked(root, source)
                found[source['path']] = source
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(summaries)
    return list(found.values())


def metric_scopes(catalog, grouping, boundary):
    group_map = {row['event_id']: row for row in grouping['members']}
    impacts = {row['event_id']: row for row in boundary['temporal_event_impacts']}
    rows = []
    for event in catalog['events']:
        key = event['catalog_id']
        impact = impacts.get(key, {})
        full_blockers = []
        if event.get('left_time_censored') or event.get('right_time_censored'):
            full_blockers.append('original_window_time_censored')
        if event.get('spatial_boundary_touched'):
            full_blockers.append('spatial_boundary_unresolved_for_this_original_event')
        if impact.get('boundary_influence_verified'):
            full_blockers.append('time_extension_has_revised_event_separate_reference_required')
        scoring_blockers = ['manual_reference_and_predeclared_evaluation_acceptance_required']
        if group_map[key]['split_role'] != 'holdout_candidate':
            scoring_blockers.append('development_dependency')
        if group_map[key]['quarantine']:
            scoring_blockers.append('unresolved_dependency')
        rows.append({'catalog_id': key, 'evaluation_group_id': group_map[key]['evaluation_group_id'],
            'observed_window_comparison': {'scope_available': True, 'scope': 'original_study_domain_and_window_only',
                'eligible_independent_scoring': False, 'blockers': scoring_blockers},
            'full_lifetime_footprint_or_peaks': {'scope_verified': False, 'eligible_independent_scoring': False,
                'boundary_blockers': full_blockers, 'reference_blockers': ['full_event_reference_not_established'],
                'absence_of_boundary_flag_does_not_establish_global_typhoon_footprint': True}})
    return {'schema_version': 'p4-metric-scope-v1.0', 'rows': rows, 'independent_scoring_enabled': False}


def review_table(path, tasks):
    """UTF-8 BOM便于组内只读浏览；具名意见以工作台JSON显式导入。"""
    fields = ['task_id', 'task_fingerprint', 'catalog_id', 'control_id', 'evaluation_group_id', 'split_role',
              'start_utc', 'end_utc', 'boundary_flags', 'program_supported_storm_ids',
              'human_timing', 'human_footprint', 'human_typhoon_support', 'human_event_type',
              'human_decision', 'reviewer', 'reviewed_at_utc', 'notes']
    with Path(path).open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for task in tasks:
            human = task['human_label']
            row = {name: task.get(name, '') for name in fields[:6]}
            row.update(task['observed_window'])
            row = {key: value for key, value in row.items() if key in fields}
            row['boundary_flags'] = '|'.join(task['boundary_flags'])
            row['program_supported_storm_ids'] = '|'.join(task['machine_proposal'].get('typhoon_association', {}).get('supported_storm_ids', []))
            for name in ('timing', 'footprint', 'typhoon_support', 'event_type'):
                row['human_' + name] = human.get('field_decisions', {}).get(name, 'unchecked')
            row.update(human_decision=human.get('decision') or 'pending', reviewer=human.get('reviewer') or '',
                       reviewed_at_utc=human.get('reviewed_at_utc') or '', notes=human.get('notes') or '')
            # Human notes remain inert when opened in spreadsheet software.
            row = {key: "'" + value if isinstance(value, str) and value.startswith(('=', '+', '-', '@')) else value for key, value in row.items()}
            writer.writerow(row)


def progress_receipt(run_id, grouping, validation, *, origin_run_id=None):
    """人工提交完整与争议已解决分别记账；不把提交次数作为计分准入。"""
    summary = validation['summary']
    decisions = Counter(row['decision'] for row in validation['validated'])
    remaining = []
    if summary['pending_task_count']:
        remaining.append('pending_human_review_records')
    if decisions['needs_revision']:
        remaining.append('adjudicate_human_revision_requests')
    if decisions['insufficient_data']:
        remaining.append('supplement_evidence_or_finalize_unknown_scope')
    remaining.append('unresolved_boundary_impacts')
    return {'schema_version': 'p4-02-progress-receipt-v1.0', 'run_id': run_id,
        'status': 'human_review_imported_follow_up_required' if summary['validated_label_count'] else
                  'technical_evidence_ready_scientific_acceptance_pending',
        'group_summary': grouping['summary'], 'reference_summary': summary,
        'human_review_decision_counts': dict(decisions),
        'human_review_collection_complete': summary['pending_task_count'] == 0,
        'human_review_follow_up_count': decisions['needs_revision'] + decisions['insufficient_data'],
        'human_review_origin_run_id': origin_run_id,
        'human_review_evidence_scope': 'first_round_interpretation_of_supplied_overview_evidence_not_independent_ground_truth',
        'independently_scorable_count': 0, 'scientific_acceptance_complete': False,
        'forecast_accuracy_evaluated': False, 'remaining_gates': remaining,
        'future_evaluation_requirements': ['P4_03_forecast_truth_pairing'],
        'old_catalog_modified': False, 'program_output_is_human_reference': False}


def publish(root=ROOT, *, snapshot_path=SNAPSHOT, boundary_summaries=(BOUNDARY,), labels_path=None):
    root = Path(root).resolve()
    snapshot = capture_snapshot(root, snapshot_path)
    protocol_ref = ref(root, PROTOCOL)
    inventory_ref = ref(root, INVENTORY)
    labels_ref = ref(root, labels_path) if labels_path else None
    protocol = read_json(checked(root, protocol_ref))
    inventory = read_json(checked(root, inventory_ref))
    if protocol.get('status') != 'frozen':
        raise ValueError('evaluation protocol is not frozen')
    boundary_refs = [ref(root, name) for name in boundary_summaries]
    acquisition_ref = None
    status_path = root / 'outputs/p4_02_audit/download_status/status.json'
    if status_path.exists():
        status_bytes = status_path.read_bytes()
        status_hash = hashlib.sha256(status_bytes).hexdigest()
        frozen = root / 'outputs/p4_02_audit/acquisition_snapshots' / (status_hash + '.json')
        if not frozen.exists():
            frozen.parent.mkdir(parents=True, exist_ok=True)
            frozen.write_bytes(status_bytes)
        acquisition_ref = ref(root, frozen)
    implementation = [ref(root, name) for name in IMPLEMENTATION]
    initial_builder = ref(root, 'outputs/p4_02_audit/evidence/implementation/boundary_diagnostics_v1_initial.py')
    if initial_builder['sha256'] != inventory['source_code_ref']['sha256']:
        raise ValueError('initial boundary builder archive differs from at-generation hash')
    implementation.append(initial_builder)
    identity = {'schema_version': SCHEMA, 'input_snapshot': ref(root, snapshot_path),
        'protocol': protocol_ref, 'implementation': implementation,
        'boundary_inventory': inventory_ref, 'boundary_summaries': boundary_refs,
        'human_labels_input': labels_ref,
        'acquisition_status_at_publish': acquisition_ref}
    run_id = canonical_id(identity)
    release_root = root / 'outputs/member_B_p4_02/releases'
    release_root.mkdir(parents=True, exist_ok=True)
    destination = release_root / run_id
    if destination.exists():
        EvaluationData(destination / 'manifest.json').assert_sources(root)
    else:
        catalog = read_json(checked(root, snapshot['catalog_ref']))
        historical = load_historical_member_evidence(catalog, root=root)
        association = AssociationData(checked(root, snapshot['association_manifest_ref']))
        association.assert_sources(forecast_run_id=snapshot['forecast_run_id'],
                                   historical_index_sha256=snapshot['historical_index_ref']['sha256'],
                                   forecast_manifest_sha256=snapshot['forecast_manifest_ref']['sha256'])
        handoff = Handoff(checked(root, snapshot['forecast_manifest_ref']))
        forecast = forecast_evidence(handoff, association.events('forecast'))
        grouping = build_evaluation_groups(catalog, historical, association.events('historical'),
            forecast_versions=forecast['members'], reviewed_links=forecast['reviewed_links'], **protocol['grouping'])
        enhanced_catalog, graph_refs = graph_review_catalog(root, catalog)
        summaries = [read_json(checked(root, source)) for source in boundary_refs]
        boundary = boundary_report(catalog, summaries, inventory)
        from ..member_d.p4_reference_evidence_v1 import build_evidence
        with tempfile.TemporaryDirectory(prefix='evaluation-', dir=release_root) as work:
            folder = Path(work)
            evidence = build_evidence(root, catalog, grouping, association, folder, boundary_summary=boundary)
            tasks = make_reference_tasks(enhanced_catalog, grouping, association.events('historical'),
                boundary_impacts=boundary['temporal_event_impacts'] + boundary['spatial_event_impacts'], controls=evidence['controls'])
            labels = read_json(checked(root, labels_ref)) if labels_ref else []
            origin_run_id, origin_ref = None, None
            if isinstance(labels, dict):
                origin_run_id = labels.get('evaluation_run_id')
                if origin_run_id is not None:
                    if not isinstance(origin_run_id, str) or not re.fullmatch('[0-9a-f]{64}', origin_run_id):
                        raise ValueError('invalid human export origin run ID')
                    origin_path = root / 'outputs/member_B_p4_02/releases' / origin_run_id / 'manifest.json'
                    origin = EvaluationData(origin_path)
                    source_validation = validate_human_labels(origin.json('reference/tasks.json'), labels['labels'])
                    if source_validation['rejected']:
                        raise ValueError('human export does not match its declared original evidence')
                    origin_ref = ref(root, origin_path)
                labels = labels['labels']
            validation = validate_human_labels(tasks, labels)
            if validation['rejected']:
                raise ValueError('human labels rejected: ' + json.dumps(validation['rejected'], ensure_ascii=False))
            source_refs = snapshot['source_refs'] + historical['source_refs'] + graph_refs + boundary_refs
            source_refs += [protocol_ref, inventory_ref, initial_builder]
            if labels_ref:
                source_refs.append(labels_ref)
            if origin_ref:
                source_refs.append(origin_ref)
            if acquisition_ref:
                source_refs.append(acquisition_ref)
            source_refs += [ref(root, Path(s['path'])) for s in forecast['source_refs']]
            source_refs += evidence.get('source_refs', [])
            source_refs += boundary_source_refs(root, summaries, initial_builder)
            source_refs = list({r['path']: r for r in source_refs}.values())
            inputs = {'snapshot': snapshot, 'source_refs': source_refs,
                      'at_generation_code_aliases': [{'original_ref': inventory['source_code_ref'], 'archived_ref': initial_builder}],
                      'forecast_dependency_mapping_scope': 'all_versions_in_frozen_source_strict_association_only',
                      'forecast_family_count': forecast['forecast_family_count'],
                      'cycle_event_counts': forecast['cycle_event_counts']}
            receipt = progress_receipt(run_id, grouping, validation, origin_run_id=origin_run_id)
            write_json(folder / 'inputs.json', inputs)
            write_json(folder / 'protocol.json', protocol)
            write_json(folder / 'evaluation/groups.json', grouping)
            write_json(folder / 'evaluation/metric_scope.json', metric_scopes(catalog, grouping, boundary))
            write_json(folder / 'evaluation/split.json', {'schema_version': 'p4-evaluation-split-v1.0',
                'scope': protocol['split_policy']['holdout_scope'], 'members': grouping['members'],
                'same_group_has_one_group_split_role': True, 'independently_scorable_count': 0})
            write_json(folder / 'boundary/report.json', boundary)
            if acquisition_ref:
                write_json(folder / 'boundary/acquisition_status_at_publish.json', read_json(checked(root, acquisition_ref)))
            write_json(folder / 'reference/tasks.json', tasks)
            write_json(folder / 'reference/human_labels.json', labels)
            write_json(folder / 'reference/validation.json', validation)
            review_table(folder / 'reference/review_table.csv', validation['tasks'])
            write_json(folder / 'reference/evidence_index.json', evidence)
            links = association.json('historical/event_typhoon_links.json')
            write_json(folder / 'reference/association_evidence.json', links)
            write_json(folder / 'receipt.json', receipt)
            template = (root / 'src/member_d/p4_review_workbench.html').read_text(encoding='utf-8')
            data = {'run_id': run_id, 'tasks': validation['tasks'], 'evidence': evidence, 'receipt': receipt,
                    'association_links': links}
            embedded = json.dumps(data, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
            (folder / 'review.html').write_text(template.replace('__P4_REVIEW_DATA__', embedded), encoding='utf-8')
            (folder / 'README.md').write_text(
                '# P4-02 冻结证据包\n\n打开 `review.html` 查看图、程序建议和四项人工核对表。'
                '所有人工意见均需本人填写，默认 pending；导出 JSON 后用发布器显式导入。\n\n'
                '本包的依赖分组用于防止评估泄漏，不把组内事件合并成一个物理事件。'
                '旧 catalog ID 与掩膜不变。所有独立计分仍关闭。\n\n'
                '边界结果在 `boundary/report.json`；完整证据追溯在 `inputs.json`。'
                f'新业务预报不会自动改变本包固定的 {snapshot["cycle_count"]} 个轮次快照。\n', encoding='utf-8')
            for source in implementation:
                target = folder / 'implementation' / source['path']
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(checked(root, source), target)
            files = {p.relative_to(folder).as_posix(): digest(p) for p in folder.rglob('*') if p.is_file()}
            write_json(folder / 'manifest.json', {'schema_version': SCHEMA, 'status': 'complete',
                'run_id': run_id, 'identity': identity, 'files': files})
            EvaluationData(folder / 'manifest.json').assert_sources(root)
            # Same-volume rename publishes complete inventory atomically; no old version overwritten.
            folder.rename(destination)
    pointer = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id,
               'manifest_path': destination.relative_to(root).as_posix() + '/manifest.json',
               'manifest_sha256': digest(destination / 'manifest.json')}
    active = root / 'config/p4_evaluation_active.json'
    temp = active.with_suffix('.tmp')
    write_json(temp, pointer)
    temp.replace(active)
    return {'run_id': run_id, 'manifest_path': pointer['manifest_path'], 'review_path': str(destination / 'review.html'),
            'receipt': read_json(destination / 'receipt.json')}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', default=SNAPSHOT)
    parser.add_argument('--boundary-summary', action='append', help='append explicit immutable boundary summary; initial one always included')
    parser.add_argument('--human-labels', help='explicit human export JSON; empty by default, never auto-approved')
    args = parser.parse_args()
    result = publish(snapshot_path=args.snapshot, boundary_summaries=[BOUNDARY] + (args.boundary_summary or []), labels_path=args.human_labels)
    print(json.dumps(result, ensure_ascii=False, indent=2))
