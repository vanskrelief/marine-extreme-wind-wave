"""P4-02 人工参考任务及具名记录的格式核验，不代替人工判读或计分准入。"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json


SCHEMA = 'human-reference-tasks-v1.0'
DECISIONS = ('accept_observed_window', 'needs_revision', 'insufficient_data')
FIELDS = ('timing', 'footprint', 'typhoon_support', 'event_type')
FIELD_DECISIONS = ('accept', 'needs_revision', 'insufficient_data', 'unchecked', 'not_applicable')


def _pending():
    return {'status': 'pending', 'actor_type': None, 'decision': None, 'reviewer': None,
            'reviewed_at_utc': None, 'reference_scope': None, 'notes': None,
            'field_decisions': {field: 'unchecked' for field in FIELDS}, 'corrections': {}}


def task_fingerprint(task):
    """冻结任务证据及机器建议；人类待填字段不参与任务身份，便于局部导出。"""
    frozen = {key: value for key, value in task.items() if key not in ('task_fingerprint', 'human_label')}
    raw = json.dumps(frozen, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _rows(value, name):
    if isinstance(value, dict):
        if name in value:
            return list(value[name])
        return list(value.values())
    return list(value)


def _time(value):
    if not isinstance(value, str) or 'T' not in value:
        raise ValueError('reviewed_at_utc_must_be_a_timezone_aware_ISO_datetime')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError('reviewed_at_utc_requires_timezone')
    return stamp.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


def make_reference_tasks(catalog, grouping, association_events, boundary_impacts=(), controls=()):
    """每个原 catalog 唯一任务，机器建议绝不写入 human_label。

    boundary_impacts 为按 event_id/catalog_id 引用的诊断记录列表，或对应字典。
    controls 是含 control_id/id 的额外开发诊断定义；它们没有 catalog_id，不计独立
    事件样本。现阶段只提供 observed_window 参考范围，full_event 补充证据未实现。
    """
    events = _rows(catalog, 'events')
    catalog_ids = [event['catalog_id'] for event in events]
    if len(set(catalog_ids)) != len(catalog_ids):
        raise ValueError('Duplicate catalog reference task')
    grouping_rows = _rows(grouping, 'members')
    historical = [row for row in grouping_rows if row.get('chain', 'historical') == 'historical']
    gmap = {row.get('catalog_id', row.get('event_id')): row for row in historical}
    if len(gmap) != len(historical):
        raise ValueError('Duplicate historical grouping member')
    association_rows = _rows(association_events, 'events')
    amap = {row.get('event_id', row.get('catalog_id')): row for row in association_rows}
    if len(amap) != len(association_rows):
        raise ValueError('Duplicate association event reference')
    impact_map = defaultdict(list)
    for impact in _rows(boundary_impacts, 'temporal_event_impacts'):
        key = impact.get('event_id', impact.get('catalog_id'))
        if key not in catalog_ids:
            raise ValueError('Boundary impact references an unknown catalog event')
        impact_map[key].append(deepcopy(impact))
    tasks = []
    for event in sorted(events, key=lambda row: row['catalog_id']):
        key = event['catalog_id']
        if key not in gmap:
            raise ValueError('Catalog reference task has no frozen dependency group: ' + key)
        group = gmap[key]
        association = deepcopy(amap.get(key, {'event_id': key, 'association_status': 'unknown',
                                            'supported_storm_ids': [], 'missing_reference': True}))
        flags = [name for name in ('left_time_censored', 'right_time_censored', 'spatial_boundary_touched') if event.get(name)]
        for name in ('invalid_boundary_touched', 'analysis_boundary_touched', 'threshold_gap_boundary_touched'):
            if event.get(name):
                flags.append(name)
        impacts = impact_map[key]
        graph_review = (bool(event.get('graph_review_needed')) or bool(group.get('graph_review_needed')) or
            any(event.get(name, 0) for name in ('graph_review_count', 'split_node_count', 'merge_node_count')) or
            any(impact.get('graph_review_needed') or impact.get('graph_review_count', 0) for impact in impacts))
        categories = ['compound']
        if association.get('association_status') in ('unknown', 'insufficient_evidence') or not association.get('supported_storm_ids'):
            categories.append('path_unknown')
        if (association.get('association_status') == 'multiple_candidate_support' or
                len(association.get('supported_storm_ids', [])) > 1 or len(association.get('candidate_storm_ids', [])) > 1):
            categories.append('multi_typhoon_candidates')
        if flags:
            categories.append('boundary')
        if graph_review:
            categories.append('graph_review')
        if group.get('quarantine'):
            categories.append('dependency_review')
        task = {
            'schema_version': SCHEMA, 'task_id': 'REF-' + key, 'catalog_id': key, 'task_kind': 'historical_catalog_reference',
            'evaluation_group_id': group['evaluation_group_id'], 'split_role': group['split_role'],
            'original_role': event.get('role'), 'quarantine': bool(group.get('quarantine', False)),
            'categories': categories,
            'observed_window': {'start_utc': event.get('start_utc'), 'end_utc': event.get('end_utc'),
                                'wind_peak': deepcopy(event.get('wind_peak')), 'wave_peak': deepcopy(event.get('wave_peak')),
                                'maximum_instant_area_km2': event.get('maximum_instant_area_km2')},
            'boundary_flags': sorted(set(flags)),
            'allowed_reference_scopes': ['observed_window'],
            'full_event_reference_available': False,
            'reference_scope_note': 'observed_window_only; window_external_lifetime_and_footprint_are_not_established',
            'machine_proposal': {
                'proposal_actor_type': 'program', 'proposal_status': 'requires_human_review',
                'event_type': 'regional_compound_wind_wave_family',
                'typhoon_association': association,
                'association_scope': 'spatiotemporal_support_not_causal_attribution',
                'boundary_diagnostics': impacts, 'graph_review_needed': bool(graph_review),
                'reference_review_reasons': deepcopy(group.get('reference_review_reasons', [])),
            },
            'human_label': _pending(), 'eligible_independent_scoring': False,
            'scoring_gate': 'separate_independence_boundary_and_manual_reference_acceptance_required',
        }
        task['task_fingerprint'] = task_fingerprint(task)
        tasks.append(task)
    for definition in sorted(controls, key=lambda row: str(row.get('control_id', row.get('id', '')))):
        control_id = definition.get('control_id', definition.get('id'))
        if not isinstance(control_id, str) or not control_id.strip():
            raise ValueError('Development control requires control_id or id')
        task = {
            'schema_version': SCHEMA, 'task_id': 'CTRL-' + control_id, 'control_id': control_id,
            'task_kind': 'development_diagnostic_control', 'evaluation_group_id': None,
            'split_role': 'development_diagnostic', 'quarantine': False,
            'categories': ['control', 'development_diagnostic'] + ([str(definition['type'])] if definition.get('type') else []),
            'observed_window': {'start_utc': (definition.get('window_utc') or [None, None])[0],
                                'end_utc': (definition.get('window_utc') or [None, None])[-1]},
            'boundary_flags': [], 'allowed_reference_scopes': ['observed_window'],
            'full_event_reference_available': False,
            'reference_scope_note': 'diagnostic_candidate_only_not_an_independent_event_reference',
            'machine_proposal': {'proposal_actor_type': 'program', 'proposal_status': 'requires_human_review',
                                 'control_definition': deepcopy(definition), 'causal_attribution_established': False},
            'human_label': _pending(), 'eligible_independent_scoring': False,
            'scoring_gate': 'development_diagnostics_never_count_as_independent_test_samples',
        }
        task['task_fingerprint'] = task_fingerprint(task)
        tasks.append(task)
    if len({task['task_id'] for task in tasks}) != len(tasks):
        raise ValueError('Duplicate reference/control task_id')
    return tasks


def validate_human_labels(tasks, labels):
    """验证显式输入的具名人工记录；不填签字、不把程序建议转换为人工认可。

    返回合格记录、逐行拒绝原因及完整pending/已判读任务视图。允许只提交部分任务，
    空白待填记录继续pending。重复任务记录全部拒绝，避免以最后一条静默覆盖分歧。
    此校验器不放行独立计分，也不认证actor身份；发布层仍须保存真实人工来源证据。
    """
    tasks = deepcopy(list(tasks))
    tmap = {task['task_id']: task for task in tasks}
    if len(tmap) != len(tasks):
        raise ValueError('Duplicate reference task_id')
    for task in tasks:
        if task.get('task_fingerprint') != task_fingerprint(task):
            raise ValueError('Frozen reference task fingerprint mismatch: ' + task['task_id'])
        task['human_label'] = _pending()
        # 仅格式合格的人工记录不是完整的独立评估准入证明。
        task['eligible_independent_scoring'] = False
        applicability = task.get('field_applicability', {})
        if not isinstance(applicability, dict) or any(name not in FIELDS or not isinstance(value, bool)
                                                      for name, value in applicability.items()):
            raise ValueError('Invalid frozen field applicability: ' + task['task_id'])
    rows = list(labels)
    counts = Counter(row.get('task_id') for row in rows if isinstance(row, dict) and isinstance(row.get('task_id'), str))
    validated, rejected, skipped_pending = [], [], 0
    for index, label in enumerate(rows):
        reasons = []
        if not isinstance(label, dict):
            rejected.append({'index': index, 'task_id': None, 'reasons': ['label_record_must_be_an_object']})
            continue
        key = label.get('task_id')
        task = tmap.get(key) if isinstance(key, str) else None
        if task is None:
            reasons.append('unknown_task_id')
        elif label.get('task_fingerprint') != task['task_fingerprint']:
            reasons.append('source_task_fingerprint_mismatch')
        if isinstance(key, str) and counts[key] > 1:
            reasons.append('duplicate_task_label_records')
        blank = (label.get('decision') in (None, '', 'pending') and not label.get('reviewer') and not label.get('reviewed_at_utc'))
        if not reasons and blank:
            skipped_pending += 1
            continue
        if label.get('actor_type') != 'human':
            reasons.append('actor_type_must_be_human')
        reviewer = label.get('reviewer')
        if not isinstance(reviewer, str) or not reviewer.strip():
            reasons.append('named_human_reviewer_required')
        if label.get('decision') not in DECISIONS:
            reasons.append('unsupported_or_missing_human_decision')
        try:
            reviewed_at = _time(label.get('reviewed_at_utc'))
        except (TypeError, ValueError):
            reasons.append('reviewed_at_utc_requires_valid_timezone_aware_datetime')
            reviewed_at = None
        scope = label.get('reference_scope')
        if scope == 'full_event':
            reasons.append('full_event_reference_requires_independent_supplementary_evidence_not_supported_in_v1')
        elif scope not in (None, '', 'observed_window'):
            reasons.append('unsupported_reference_scope')
        elif label.get('decision') == 'accept_observed_window' and scope != 'observed_window':
            reasons.append('acceptance_requires_explicit_observed_window_scope')
        if task is not None and label.get('decision') == 'accept_observed_window':
            try:
                observed = task.get('observed_window', {})
                start, end = _time(observed.get('start_utc')), _time(observed.get('end_utc'))
                if start > end:
                    raise ValueError('observed window is reversed')
            except (TypeError, ValueError):
                reasons.append('task_observed_window_missing_or_invalid')
        if label.get('notes') is not None and not isinstance(label['notes'], str):
            reasons.append('notes_must_be_text_or_null')
        field_decisions = {field: 'unchecked' for field in FIELDS}
        provided_fields = label.get('field_decisions', {})
        if not isinstance(provided_fields, dict) or any(field not in FIELDS for field in provided_fields):
            reasons.append('field_decisions_require_the_four_supported_fields')
        else:
            for field, decision in provided_fields.items():
                if decision not in FIELD_DECISIONS:
                    reasons.append('invalid_field_decision:' + field)
                else:
                    field_decisions[field] = decision
        applicable = {field: task.get('field_applicability', {}).get(field, True) if task is not None else True for field in FIELDS}
        for field, decision in field_decisions.items():
            if decision == 'not_applicable' and applicable[field]:
                reasons.append('not_applicable_not_declared_by_frozen_task:' + field)
        if label.get('decision') == 'accept_observed_window' and any(
                value != ('accept' if applicable[field] else 'not_applicable') for field, value in field_decisions.items()):
            reasons.append('overall_acceptance_requires_all_four_fields_accepted')
        corrections = label.get('corrections', {})
        if not isinstance(corrections, dict) or any(field not in FIELDS or not isinstance(value, str)
                                                    for field, value in corrections.items()):
            reasons.append('corrections_must_be_text_by_supported_field')
        if label.get('decision') in ('needs_revision', 'insufficient_data') and not (
                isinstance(label.get('notes'), str) and label['notes'].strip()):
            reasons.append('revision_or_insufficient_data_requires_explanatory_notes')
        if reasons:
            rejected.append({'index': index, 'task_id': key, 'reasons': reasons})
            continue
        decision = label['decision']
        status = 'accepted_observed_window' if decision == 'accept_observed_window' else decision
        human = {'status': status, 'actor_type': 'human', 'decision': decision, 'reviewer': reviewer.strip(),
                 'reviewed_at_utc': reviewed_at, 'reference_scope': 'observed_window' if scope == 'observed_window' else None,
                 'notes': label.get('notes'), 'field_decisions': field_decisions, 'corrections': deepcopy(corrections)}
        task['human_label'] = human
        validated.append({'task_id': key, 'task_fingerprint': task['task_fingerprint'], **deepcopy(human),
                          'accepted_reference_scope': 'observed_window' if decision == 'accept_observed_window' else None,
                          'eligible_independent_scoring': False})
    summary = {
        'task_count': len(tasks), 'input_label_count': len(rows), 'validated_label_count': len(validated),
        'rejected_label_count': len(rejected), 'skipped_pending_label_count': skipped_pending,
        'pending_task_count': sum(task['human_label']['status'] == 'pending' for task in tasks),
        'accepted_observed_window_count': sum(row['decision'] == 'accept_observed_window' for row in validated),
        'full_event_reference_count': 0, 'eligible_independent_scoring_count': 0,
        'human_identity_authentication': 'not_performed_format_and_frozen_source_binding_only',
    }
    return {'schema_version': SCHEMA, 'tasks': tasks, 'validated': validated, 'rejected': rejected, 'summary': summary}
