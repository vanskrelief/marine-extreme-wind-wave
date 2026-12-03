"""发布 P4-02 本地参考处置记录；程序解释不代替人工决定，不启用计分。"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.member_b.evaluation_reader_v1 import EvaluationData
from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path
from src.member_d.reference_labels_v1 import FIELDS, task_fingerprint, validate_human_labels
from src.member_d.reference_supplement_reader_v1 import SupplementData

SCHEMA = 'p4-reference-resolution-release-v1.0'
PARENT_ID = '2f04497b87cd5cd877c350b6d7fddf907c6d881532487f5047dba40bea69feab'
SUPPLEMENT_ID = '40f02b16a797dbad3ecdac4a2cac0329750b4cc674797140bb9830ccf5e9a645'
PARENT = f'outputs/member_B_p4_02/releases/{PARENT_ID}/manifest.json'
SUPPLEMENT = f'outputs/member_D_p4_02/supplements/releases/{SUPPLEMENT_ID}/manifest.json'
AUDIT = 'outputs/p4_02_audit/human_review_r02/independent_audit.json'
TIMING = 'outputs/p4_02_audit/human_review_r02/timing_control_audit.json'
TRACK = 'outputs/p4_02_audit/resolution_r03/track_coverage.json'
PRIORITY = 'outputs/p4_02_audit/boundary_progress/priority_status_1ba22147d4108bbf.json'
SPATIAL = 'outputs/p4_02_audit/boundary_progress/spatial_status_3baf5a0281669941.json'
GAEMI_FIGURE = 'outputs/p4_02_audit/resolution_r03/gaemi_absorption.png'
OUTPUT = 'outputs/member_D_p4_02/resolutions/releases'
POINTER = 'config/p4_reference_resolution_active.json'
NAN_C004 = 'REF-WWF-2022-2fab9a1f7c818338'
GAEMI_C002 = 'REF-WWF-2024-bd1b985a3d4c2cff'
POINT = 'CTRL-POINT-WIND-ONLY-27N125E'
WAVE = 'CTRL-WAVE-20220923-24-CANDIDATE'
IMPLEMENTATION = ('scripts/build_p4_02_resolution_r03.py',
                  'scripts/plot_p4_02_gaemi_connection.py',
                  'scripts/audit_p4_02_reference_gates.py',
                  'scripts/audit_p4_02_round_two.py',
                  'scripts/check_p4_02_supplement.py',
                  'src/member_d/p4_track_coverage_audit_v1.py',
                  'src/member_b/stage3_handoff_reader.py',
                  'src/member_b/typhoon_link_reader.py',
                  'src/member_b/evaluation_reader_v1.py',
                  'src/member_b/publish_evaluation_v1.py',
                  'src/member_d/reference_supplement_reader_v1.py',
                  'src/member_d/reference_labels_v1.py')


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n').encode('utf-8')


def _path(root, value):
    path = Path(value)
    if path.is_absolute():
        try:
            value = path.relative_to(root).as_posix()
        except ValueError as exc:
            raise ValueError('resolution input must remain within workspace') from exc
    else:
        value = path.as_posix()
    return safe_path(root, value)


def _source_ref(root, path):
    path = _path(root, path)
    if not path.is_file():
        raise ValueError('missing resolution input: ' + str(path))
    return {'path': path.relative_to(root).as_posix(), 'sha256': digest(path)}


def _check_ref(root, ref):
    path = _path(root, ref['path'])
    if not path.is_file() or digest(path) != ref['sha256']:
        raise ValueError('resolution source hash mismatch: ' + ref['path'])
    return path


def _validate_reference_source(tasks, labels, validation):
    if any(task.get('task_fingerprint') != task_fingerprint(task) for task in tasks):
        raise ValueError('source reference task fingerprint mismatch')
    actual = validate_human_labels(tasks, labels)
    if actual['rejected'] or actual != validation:
        raise ValueError('source human validation does not reproduce')


def _human_record_core(label):
    """审计首轮视图可能正规化时间/增加status；原始导出仍另外逐字保留。"""
    core = {key: deepcopy(label.get(key)) for key in ('actor_type', 'reviewer', 'decision',
        'reference_scope', 'notes', 'field_decisions')}
    core['corrections'] = deepcopy(label.get('corrections', {}))
    core['reviewed_at_utc'] = datetime.fromisoformat(label['reviewed_at_utc'].replace('Z', '+00:00'))
    return core


def make_reference_catalog(parent_tasks, parent_labels, supplement_tasks, supplement_labels,
                           groups, audit, timing, track, graph, *, label_refs):
    """合并真实最近意见；程序处置始终另列，不能写成新的人工 label。"""
    task_map = {task['task_id']: task for task in parent_tasks}
    if len(task_map) != len(parent_tasks):
        raise ValueError('duplicate parent reference task')
    supplemental = {task['task_id']: task for task in supplement_tasks}
    labels = {label['task_id']: (1, label) for label in parent_labels}
    if len(labels) != len(parent_labels) or set(labels) != set(task_map):
        raise ValueError('parent labels must cover each original reference task once')
    if len({label['task_id'] for label in supplement_labels}) != len(supplement_labels):
        raise ValueError('duplicate supplementary human record')
    for label in supplement_labels:
        key = label['task_id']
        if key not in supplemental or key not in task_map:
            raise ValueError('supplement references an unknown original task')
        if (supplemental[key].get('source_task_fingerprint') != task_map[key]['task_fingerprint'] or
                label.get('task_fingerprint') != supplemental[key]['task_fingerprint']):
            raise ValueError('supplement human record has mixed task fingerprints')
        labels[key] = (2, label)
    group_map = {member['catalog_id']: member for member in groups['members']
                 if member.get('chain') == 'historical' and member.get('catalog_id')}
    audit_map = {row['task_id']: row for row in audit.get('records', [])}
    timing_map = {row['task_id']: row for row in timing.get('records', [])}
    clarification = audit.get('spatial_proximity_user_clarification')
    rows = []
    for key, original in sorted(task_map.items()):
        round_number, raw = labels[key]
        task = supplemental[key] if round_number == 2 else original
        if raw.get('task_fingerprint') != task.get('task_fingerprint'):
            raise ValueError('latest human record does not match its frozen task')
        applicability = task.get('field_applicability', {field: True for field in FIELDS})
        if set(applicability) != set(FIELDS):
            raise ValueError('incomplete field applicability')
        fields = deepcopy(raw.get('field_decisions', {}))
        if set(fields) != set(FIELDS) or any(not applicability[f] and fields[f] != 'not_applicable' for f in FIELDS):
            raise ValueError('latest field decisions do not preserve source applicability')
        group = group_map.get(original.get('catalog_id'))
        if original.get('catalog_id') and (group is None or
                group['evaluation_group_id'] != original['evaluation_group_id'] or
                group['split_role'] != original['split_role']):
            raise ValueError('reference dependency group/split differs from original task')
        association = task.get('machine_proposal', {}).get('typhoon_association', {})
        row_audit = audit_map.get(key, {})
        disposition = row_audit.get('disposition', 'original_observed_window_reference_only')
        tags = []
        explanation = []
        if disposition == 'positive_object_matches_machine_but_human_revision_retained':
            tags.append('supported_object_matches_program_human_revision_retained')
            explanation.append('程序支持对象一致不等于人工已撤回修改意见；原 needs_revision 保留。')
        if disposition == 'missing_or_insufficient_track_evidence_human_revision_retained':
            tags.append('track_evidence_unknown_human_revision_retained')
            explanation.append('缺少或不足的同刻路径证据继续记未知，不能改写为距离过远或排除台风。')
        program = {'actor_type': 'program', 'human_adjudication_performed': False,
                   'disposition': disposition, 'tags': tags, 'explanation': explanation,
                   'continuous_support_confirmed': None,
                   'frozen_association_status': association.get('association_status'),
                   'frozen_supported_storm_ids': deepcopy(association.get('supported_storm_ids', [])),
                   'candidate_registry_complete': False, 'causal_attribution_established': False}
        machine_support = bool(association.get('supported_storm_ids'))
        support_field = fields['typhoon_support']
        if not applicability['typhoon_support']:
            support_state = 'not_applicable'
        elif support_field == 'accept':
            support_state = ('human_accept_with_program_supported_candidate' if machine_support
                             else 'human_accept_but_program_support_not_established')
            program['continuous_support_confirmed'] = True if machine_support else None
        elif support_field == 'needs_revision':
            support_state = ('human_revision_retained_with_program_support' if machine_support
                             else 'human_revision_retained_evidence_unknown')
        else:
            support_state = 'human_support_field_unresolved'
        program['continuous_support_review'] = {'status': support_state,
            'raw_human_field_decision': support_field, 'program_rule_supported_candidate_present': machine_support,
            'scope': 'frozen_directed_path_support_among_supplied_candidates_not_causal_or_independent_truth',
            'excludes_typhoon': False}
        if key == NAN_C004:
            if (not clarification or clarification.get('task_id') != key or
                clarification.get('interpretation') != 'spatial_proximity_only_not_confirmation_of_three_consecutive_supported_nodes' or
                clarification.get('maximum_supported_nodes', 3) >= clarification.get('frozen_rule_minimum_nodes', 3)):
                raise ValueError('NANMADOL C004 requires the actual typed spatial-proximity clarification')
            program.update(continuous_support_confirmed=False,
                           typed_user_clarification=deepcopy(clarification))
            program['continuous_support_review']['status'] = 'typed_spatial_proximity_only'
            tags.append('spatial_proximity_only_not_continuous_support')
            explanation.append('用户补充仅确认空间靠近；原导出 accept 保留，但不确认至少3个连续支持节点。')
        if key == GAEMI_C002:
            tags.append('identity_sensitive')
            program['identity_sensitive'] = True
            explanation.append('末端小斑块进入下一时次大斑块；冻结中心距离规则拒连。图连接敏感性诊断尚未晋升为原事件改动。')
        if key == POINT:
            tags.append('fixed_point_condition_changes_after_window')
            program['disposition'] = 'fixed_point_wind_only_condition_not_storm_lifetime'
            explanation.append('原固定点窗口为风达P95且浪未达P95；之后转双超阈，因此后续增强不能直接延长风单超阈控制。')
        if key == WAVE:
            tags.append('candidate_not_single_event')
            program['disposition'] = 'candidate_not_single_event'
            explanation.append('固定候选窗含无浪超阈时次及多处分离格点，不是已确认的单一事件；类型不足与范围修改意见继续保留。')
        case_id = association.get('case_id')
        case_graph = next((case for case in graph.get('cases', []) if case.get('case_id') == case_id), None)
        program['graph_diagnostic'] = ({'case_id': case_id,
            'baseline_exact_reproduction': case_graph.get('baseline_exact_reproduction'),
            'variants': [{'name': variant.get('name'), 'new_edge_count': variant.get('new_edge_count'),
                          'retained_family_count': variant.get('retained_family_count'),
                          'original_retained_event_merges': deepcopy(variant.get('original_retained_event_merges', []))}
                         for variant in case_graph.get('variants', [])],
            'promoted_to_production': False} if case_graph else None)
        program['track_coverage'] = [{name: deepcopy(candidate.get(name)) for name in
            ('storm_id', 'name', 'event_time_count', 'known_event_times', 'missing_event_times',
             'time_classification_counts', 'candidate_exclusion_or_causal_attribution_established')}
            for candidate in track.get('candidates', []) if candidate.get('catalog_id') == original.get('catalog_id') and original.get('catalog_id')]
        if key in timing_map:
            program['timing_or_control_audit'] = deepcopy(timing_map[key])
        rows.append({'task_id': key, 'catalog_id': original.get('catalog_id'), 'control_id': original.get('control_id'),
            'task_kind': original.get('task_kind'), 'evaluation_group_id': original.get('evaluation_group_id'),
            'split_role': original.get('split_role'), 'original_role': original.get('original_role'),
            'dependency_metadata': deepcopy(group), 'quarantine': bool(original.get('quarantine', False)),
            'observed_window': deepcopy(original.get('observed_window')), 'boundary_flags': deepcopy(original.get('boundary_flags', [])),
            'raw_latest_human': {'round': round_number, 'label': deepcopy(raw),
                'label_source_ref': deepcopy(label_refs[str(round_number)]),
                'source_task_fingerprint': task.get('source_task_fingerprint', task['task_fingerprint']),
                'reviewed_task_fingerprint': task['task_fingerprint']},
            'latest_human_field_decisions': fields, 'field_applicability': deepcopy(applicability),
            'applicability_reasons': deepcopy(task.get('applicability_reasons', {})),
            'window_reference_status': ('human_acceptance_recorded_observed_window_only'
                if raw['decision'] == 'accept_observed_window' else raw['decision']),
            'program_disposition': program, 'human_decision_overridden': False,
            'independent_scoring': False, 'eligible_independent_scoring': False,
            'full_event': False, 'full_event_reference_available': False,
            'reference_scope': 'observed_window', 'formal_case_closed': False})
    counts = dict(Counter(row['raw_latest_human']['label']['decision'] for row in rows))
    support_counts = dict(Counter(row['program_disposition']['continuous_support_review']['status'] for row in rows))
    split_counts = {}
    for split in sorted({row['split_role'] for row in rows}):
        selected = [row for row in rows if row['split_role'] == split]
        split_counts[split] = {'record_count': len(selected), 'raw_decisions': dict(Counter(
            row['raw_latest_human']['label']['decision'] for row in selected))}
    return {'schema_version': 'p4-reference-resolution-catalog-v1.0', 'records': rows,
            'summary': {'record_count': len(rows), 'raw_latest_human_decision_counts': counts,
                'continuous_support_review_counts': support_counts, 'split_bookkeeping': split_counts,
                'raw_counts_are_bookkeeping_only': True, 'independently_scorable_count': 0,
                'full_event_reference_count': 0, 'formal_case_closed': False,
                'human_adjudication_performed_by_program': False}}


def _crosscheck_gate(catalog, gate):
    if (gate.get('status') != 'complete' or gate.get('parent_run_id') != PARENT_ID or
            gate.get('round_two_run_id') != SUPPLEMENT_ID):
        raise ValueError('reference gate audit source version mismatch')
    rows = {row['task_id']: row for row in gate['rows']}
    if len(rows) != len(gate['rows']) or set(rows) != {row['task_id'] for row in catalog['records']}:
        raise ValueError('reference gate audit task coverage mismatch')
    for row in catalog['records']:
        observed = rows[row['task_id']]
        if (observed['evaluation_group_id'] != row['evaluation_group_id'] or
                observed['split_role'] != row['split_role'] or
                observed['latest_review_round'] != row['raw_latest_human']['round'] or
                _human_record_core(observed['raw_latest_human_label']) != _human_record_core(row['raw_latest_human']['label'])):
            raise ValueError('reference gate audit differs from frozen latest human/group records')
        scopes = observed['field_reference_scope']
        if any(scopes[field]['raw_human_option'] != row['latest_human_field_decisions'][field] or
               scopes[field].get('accepted_for_independent_scoring') or
               scopes[field].get('full_event_reference_available') for field in FIELDS):
            raise ValueError('reference gate field scope mismatch or premature scoring')
        row['program_disposition']['field_reference_scope'] = deepcopy(scopes)
    expected = {'human_accept_with_program_supported_candidate': 24,
                'human_accept_but_program_support_not_established': 2, 'typed_spatial_proximity_only': 1,
                'human_revision_retained_with_program_support': 7,
                'human_revision_retained_evidence_unknown': 2, 'not_applicable': 2}
    if (catalog['summary']['record_count'] != gate['summary']['record_count'] or
        catalog['summary']['raw_latest_human_decision_counts'] != gate['summary']['raw_latest_overall_options'] or
        catalog['summary']['continuous_support_review_counts'] != expected):
        raise ValueError('reference gate bookkeeping or continuous support crosscheck failed')
    return True


def verify_release(entry, *, root=ROOT):
    """只验证包内快照、实现和清单；不要求未来 live 源码永久维持旧哈希。"""
    root, entry = Path(root).resolve(), Path(entry)
    entry = entry if entry.is_absolute() else _path(root, entry)
    if entry.is_symlink():
        raise ValueError('symlink resolution entry')
    record = read_json(entry)
    if entry.name == 'manifest.json':
        manifest_path, pointer = entry, None
    else:
        pointer = record
        if pointer.get('schema_version') != SCHEMA or pointer.get('status') != 'complete':
            raise ValueError('invalid resolution pointer')
        manifest_path = _check_ref(root, {'path': pointer['manifest_path'], 'sha256': pointer['manifest_sha256']})
        record = read_json(manifest_path)
    if (record.get('schema_version') != SCHEMA or record.get('status') != 'complete' or
            record.get('run_id') != canonical_id(record.get('identity')) or
            record.get('identity', {}).get('schema_version') != SCHEMA or
            pointer is not None and pointer.get('run_id') != record['run_id']):
        raise ValueError('invalid resolution manifest identity')
    folder = manifest_path.parent
    required = {'reference_catalog.json', 'summary.json', 'inputs.json', 'README.md', 'sources/index.json'}
    files = record.get('files', {})
    if not required.issubset(files) or 'manifest.json' in files:
        raise ValueError('missing resolution payload')
    actual = set()
    for path in folder.rglob('*'):
        if path.is_symlink():
            raise ValueError('symlink in resolution payload')
        if path.is_file():
            actual.add(path.relative_to(folder).as_posix())
    if actual != set(files) | {'manifest.json'}:
        raise ValueError('unlisted or missing resolution payload')
    for name, checksum in files.items():
        if digest(safe_path(folder, name)) != checksum:
            raise ValueError('resolution payload hash mismatch: ' + name)
    for source in record['identity']['snapshots'] + record['identity']['implementation']:
        if files.get(source['path']) != source['sha256']:
            raise ValueError('resolution archived source identity mismatch')
    catalog = read_json(folder / 'reference_catalog.json')
    rows = catalog['records']
    if len({row['task_id'] for row in rows}) != len(rows):
        raise ValueError('duplicate resolution reference task')
    for row in rows:
        raw = row['raw_latest_human']
        labels = read_json(safe_path(folder, raw['label_source_ref']['path']))
        if (files.get(raw['label_source_ref']['path']) != raw['label_source_ref']['sha256'] or
                [label for label in labels if label['task_id'] == row['task_id']] != [raw['label']]):
            raise ValueError('resolution raw human record differs from source snapshot')
        if (row['latest_human_field_decisions'] != raw['label']['field_decisions'] or
                row['human_decision_overridden'] or row['independent_scoring'] or row['eligible_independent_scoring'] or
                row['full_event'] or row['full_event_reference_available'] or row['formal_case_closed']):
            raise ValueError('resolution altered human record or granted scoring/closure')
    counts = dict(Counter(row['raw_latest_human']['label']['decision'] for row in rows))
    if catalog['summary']['raw_latest_human_decision_counts'] != counts:
        raise ValueError('resolution raw bookkeeping does not reproduce')
    summary = read_json(folder / 'summary.json')
    if summary['reference_summary'] != catalog['summary'] or summary['formal_case_closed'] or summary['independent_scoring_enabled']:
        raise ValueError('resolution summary grants premature acceptance')
    return {'status': 'passed', 'run_id': record['run_id'], 'payload_file_count': len(files),
            'reference_count': len(rows), 'raw_latest_human_decisions': counts,
            'independent_scoring_enabled': False, 'formal_case_closed': False}


def _write_release(root, identity, payloads, *, update_pointer):
    run_id = canonical_id(identity)
    releases = safe_path(root, OUTPUT)
    releases.mkdir(parents=True, exist_ok=True)
    final = releases / run_id
    if final.exists():
        verify_release(final / 'manifest.json', root=root)
        old_manifest = read_json(final / 'manifest.json')
        if old_manifest['identity'] != identity or set(old_manifest['files']) != set(payloads) or any(
                (final / name).read_bytes() != content for name, content in payloads.items()):
            raise ValueError('immutable resolution release already differs')
    else:
        stage = Path(tempfile.mkdtemp(prefix='.building-', dir=releases))
        for name, content in payloads.items():
            path = safe_path(stage, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        manifest = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id, 'identity': identity,
                    'files': {name: digest(safe_path(stage, name)) for name in sorted(payloads)}}
        (stage / 'manifest.json').write_bytes(_json_bytes(manifest))
        verify_release(stage / 'manifest.json', root=root)
        stage.rename(final)
    if update_pointer:
        pointer = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id,
                   'manifest_path': (final / 'manifest.json').relative_to(root).as_posix(),
                   'manifest_sha256': digest(final / 'manifest.json')}
        target = safe_path(root, POINTER)
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(prefix='.p4-resolution-', suffix='.json', dir=target.parent)
        with os.fdopen(handle, 'wb') as stream:
            stream.write(_json_bytes(pointer))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
        verify_release(target, root=root)
    return final


def build_release(*, graph_report, root=ROOT, parent_manifest=PARENT, supplement_manifest=SUPPLEMENT,
                  independent_audit=AUDIT, timing_audit=TIMING, track_coverage=TRACK,
                  priority_snapshot=PRIORITY, spatial_snapshot=SPATIAL, gate_audit=None, update_pointer=True):
    root = Path(root).resolve()
    parent = EvaluationData(_path(root, parent_manifest)).assert_sources(root)
    supplement = SupplementData(_path(root, supplement_manifest)).assert_sources(root)
    if parent.manifest['run_id'] != PARENT_ID or supplement.manifest['run_id'] != SUPPLEMENT_ID:
        raise ValueError('resolution requires the explicitly fixed parent and second-round supplement')
    pt, pl = parent.json('reference/tasks.json'), parent.json('reference/human_labels.json')
    st, sl = supplement.json('reference/tasks.json'), supplement.json('reference/human_labels.json')
    _validate_reference_source(pt, pl, parent.json('reference/validation.json'))
    _validate_reference_source(st, sl, supplement.json('reference/validation.json'))
    diagnostics = {name: read_json(_path(root, path)) for name, path in
        [('independent_audit', independent_audit), ('timing_audit', timing_audit),
         ('track_coverage', track_coverage), ('graph_report', graph_report),
         ('priority_snapshot', priority_snapshot), ('spatial_snapshot', spatial_snapshot)]}
    audit, graph = diagnostics['independent_audit'], diagnostics['graph_report']
    if audit.get('run_id') != SUPPLEMENT_ID or audit.get('parent_run_id') != PARENT_ID:
        raise ValueError('independent audit has mixed human source versions')
    if graph.get('status') not in ('complete', 'complete_diagnostic_only') or graph.get('promoted_to_production') or graph.get('catalog_or_human_labels_changed'):
        raise ValueError('graph report is incomplete or has been promoted')
    if graph.get('run_id') != canonical_id(graph.get('identity')):
        raise ValueError('graph report canonical identity mismatch')
    graph_identity = graph['identity']
    if graph_identity['catalog_ref'] != parent.json('inputs.json')['snapshot']['catalog_ref']:
        raise ValueError('graph diagnostic uses a different historical catalog')
    _check_ref(root, graph_identity['catalog_ref'])
    _check_ref(root, graph_identity['protocol_ref'])
    if diagnostics['priority_snapshot'].get('request_count') != 4 or diagnostics['spatial_snapshot'].get('request_count') != 44:
        raise ValueError('incorrect immutable boundary request group snapshots')
    payloads, snapshots, provenance = {}, [], []
    def snapshot(name, path):
        source = _source_ref(root, path)
        target = 'sources/' + name
        content = _check_ref(root, source).read_bytes()
        if hashlib.sha256(content).hexdigest() != source['sha256']:
            raise ValueError('resolution source changed during snapshot read')
        payloads[target] = content
        archived = {'path': target, 'sha256': source['sha256']}
        snapshots.append(archived)
        provenance.append({'original_source_ref': source, 'snapshot_ref': archived})
        return archived
    for name, path in [('parent_manifest.json', parent_manifest), ('supplement_manifest.json', supplement_manifest),
                       ('independent_audit.json', independent_audit), ('timing_audit.json', timing_audit),
                       ('track_coverage.json', track_coverage), ('graph_report.json', graph_report),
                       ('priority_snapshot.json', priority_snapshot), ('spatial_snapshot.json', spatial_snapshot)]:
        snapshot(name, path)
    if gate_audit is not None:
        snapshot('reference_gate_audit.json', gate_audit)
    snapshot('gaemi_absorption.png', GAEMI_FIGURE)
    label_refs = {}
    for number, bundle in [(1, parent), (2, supplement)]:
        for name in ['reference/tasks.json', 'reference/human_labels.json', 'reference/validation.json']:
            archived = snapshot(f'round{number}_' + Path(name).name, bundle.path(name))
            if name.endswith('human_labels.json'):
                label_refs[str(number)] = archived
    snapshot('evaluation_groups.json', parent.path('evaluation/groups.json'))
    # 留下具名原导出及用户直接补充的原始 bytes，不能只保存程序解释。
    human_refs = [audit.get('export_ref'), audit.get('clarification_ref'),
                  parent.manifest['identity'].get('human_labels_input')]
    human_refs += [r.get('clarification_ref') for r in audit.get('positive_rule_disagreements', [])]
    for rr in {r['path']: r for r in human_refs if r}.values():
        path = _check_ref(root, rr)
        snapshot('human_source_' + rr['sha256'][:16] + '_' + path.name, path)
    # 物理/路径源在生成时核验；发布后仅作为重算出处，不永久绑定 live code。
    evidence_refs = diagnostics['track_coverage'].get('source_refs', []) + diagnostics['timing_audit'].get('source_refs', [])
    evidence_refs += graph.get('identity', {}).get('source_refs', [])
    gate = read_json(_path(root, gate_audit)) if gate_audit is not None else None
    if gate is not None:
        evidence_refs += gate.get('source_refs', [])
        if gate.get('typed_clarification_ref'):
            evidence_refs.append(gate['typed_clarification_ref'])
    for rr in {r['path']: r for r in evidence_refs}.values():
        _check_ref(root, rr)
    catalog = make_reference_catalog(pt, pl, st, sl, parent.json('evaluation/groups.json'), audit,
        diagnostics['timing_audit'], diagnostics['track_coverage'], graph, label_refs=label_refs)
    if len(catalog['records']) != 38 or catalog['summary']['raw_latest_human_decision_counts'] != {
            'accept_observed_window': 26, 'needs_revision': 12}:
        raise ValueError('fixed source human bookkeeping does not reproduce 38 records (26/12)')
    latest_bookkeeping = {row['task_id']: row['label'] for row in audit['latest_human_records_for_bookkeeping_only']}
    if any(row['task_id'] not in latest_bookkeeping or
            _human_record_core(latest_bookkeeping[row['task_id']]) != _human_record_core(row['raw_latest_human']['label'])
            for row in catalog['records']):
        raise ValueError('latest reference records differ from independently audited raw human records')
    gate_checked = _crosscheck_gate(catalog, gate) if gate is not None else False
    implementation = []
    for name in IMPLEMENTATION:
        source = _source_ref(root, name)
        archived = {'path': 'implementation/' + name, 'sha256': source['sha256']}
        payloads[archived['path']] = _check_ref(root, source).read_bytes()
        if hashlib.sha256(payloads[archived['path']]).hexdigest() != archived['sha256']:
            raise ValueError('resolution implementation changed during archive read')
        implementation.append(archived)
    # 图诊断的实现从其不可变归档复制；不依赖相同 live 路径仍是旧实现。
    graph_impl = _path(root, graph_report).parent / 'implementation'
    graph_impl_refs = graph.get('identity', {}).get('implementation_refs', []) + [graph['identity']['protocol_ref']]
    for rr in graph_impl_refs:
        _check_ref(graph_impl, rr)
    for path in sorted(graph_impl.rglob('*')):
        if path.is_symlink():
            raise ValueError('symlink graph diagnostic implementation')
        if path.is_file():
            name = 'implementation/graph_diagnostic/' + path.relative_to(graph_impl).as_posix()
            payloads[name] = path.read_bytes()
            implementation.append({'path': name, 'sha256': digest(path)})
    identity = {'schema_version': SCHEMA, 'parent_run_id': PARENT_ID, 'supplement_run_id': SUPPLEMENT_ID,
                'graph_diagnostic_run_id': graph['run_id'], 'snapshots': sorted(snapshots, key=lambda r: r['path']),
                'implementation': sorted(implementation, key=lambda r: r['path']),
                'policy': 'preserve_raw_human_and_observed_window_only_program_explanations_no_scoring_no_closure'}
    summary = {'schema_version': SCHEMA, 'reference_summary': catalog['summary'],
               'raw_counts_note': '26/12仅为最近人工意见记账，不是准确率或正式结案数。',
               'formal_case_closed': False, 'independent_scoring_enabled': False,
               'full_event_reference_available': False, 'human_adjudication_performed_by_program': False,
               'typhoon_revision_dispositions': deepcopy(audit.get('typhoon_revision_dispositions', {})),
               'boundary_progress_scope': 'existing_local_immutable_snapshots_not_current_official_service_queries',
               'network_or_download_status_checked_this_build': False,
               'independent_reference_gate_crosscheck_passed': gate_checked,
               'boundary_snapshot_summary': {name: {key: diagnostics[name].get(key) for key in
                    ('verified_count', 'request_count', 'submitted_this_step', 'status', 'finished_utc')}
                    for name in ('priority_snapshot', 'spatial_snapshot')},
               'track_coverage_summary': deepcopy(diagnostics['track_coverage'].get('summary', {})),
               'graph_diagnostic_summary': deepcopy(graph.get('summary', {})),
               'status': 'program_resolution_proposals_awaiting_required_evidence_and_human_adjudication'}
    inputs = {'schema_version': SCHEMA, 'source_snapshots': provenance,
              'reproduction_source_refs_checked_at_build': sorted({r['path']: r for r in evidence_refs}.values(), key=lambda r: r['path']),
              'external_refs_are_provenance_not_permanent_live_code_verification_requirements': True}
    payloads.update({'reference_catalog.json': _json_bytes(catalog), 'summary.json': _json_bytes(summary),
                     'inputs.json': _json_bytes(inputs), 'sources/index.json': _json_bytes(provenance),
                     'README.md': ('# P4-02 本地参考处置包 r03\n\nr03是程序处置版本，不是第三次人工填写；本轮无需填表。'
                        '本包保存38条最近人工意见及其出处，程序解释单独保存。'
                        '26条接受／12条需修改仅为原始意见记账，不代表正式结案、独立准确率或自动审核。\n\n'
                        '所有条目仅限原观测窗口；完整事件参考与独立计分均关闭。NANMADOL-C004仅确认空间靠近，'
                        '7条支持对象相符的修改意见仍保留；2条缺源继续未知。GAEMI-C002身份敏感、固定点控制条件变化、'
                        '波浪候选不是单一已确认事件，均需按包内证据解释处理。图连接敏感性诊断未晋升生产。\n\n'
                        'sources/ 保存本轮输入和人工原导出的只读快照；implementation/ 保存实现。'
                        'verify_release 核验包内全部文件、指针、身份和快照哈希，不要求未来开发源码永久保持旧值。'
                        '原始物理资料的重算出处列于 inputs.json，本脚本不访问网络。\n\n'
                        '资料获取进度均为已存本地不可变快照，不是本轮官网查询，不表示官网此刻状态。\n\n'
                        '![GAEMI连接争议示意](sources/gaemi_absorption.png)\n').encode('utf-8')})
    final = _write_release(root, identity, payloads, update_pointer=update_pointer)
    return {'manifest_path': (final / 'manifest.json').relative_to(root).as_posix(),
            'verification': verify_release(final / 'manifest.json', root=root),
            'pointer_updated': bool(update_pointer)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--graph-report', help='必须显式选择不可变图诊断report.json，不根据mtime猜选')
    parser.add_argument('--verify', help='仅核验已发布manifest或resolution专用pointer')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--priority-snapshot', default=PRIORITY)
    parser.add_argument('--spatial-snapshot', default=SPATIAL)
    parser.add_argument('--gate-audit', help='可选的独立参考准入审计快照')
    parser.add_argument('--no-pointer', action='store_true', help='发布不可变包但暂不更新resolution专用指针')
    args = parser.parse_args()
    if args.verify:
        if args.graph_report:
            parser.error('--verify and --graph-report are separate operations')
        result = verify_release(args.verify, root=args.root)
    else:
        if not args.graph_report:
            parser.error('build requires explicit --graph-report')
        result = build_release(root=args.root, graph_report=args.graph_report,
            priority_snapshot=args.priority_snapshot, spatial_snapshot=args.spatial_snapshot,
            gate_audit=args.gate_audit,
            update_pointer=not args.no_pointer)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
