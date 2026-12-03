"""本地只读审计P4-02逐字段参考范围；不把人工选项记账当独立科学验收。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.member_b.evaluation_reader_v1 import EvaluationData, load_evaluation
from src.member_b.stage3_handoff_reader import digest, read_json, safe_path
from src.member_d.reference_labels_v1 import FIELDS, validate_human_labels
from src.member_d.reference_supplement_reader_v1 import SupplementData, load_supplement


PARENT_ID = '2f04497b87cd5cd877c350b6d7fddf907c6d881532487f5047dba40bea69feab'
ROUND2_ID = '40f02b16a797dbad3ecdac4a2cac0329750b4cc674797140bb9830ccf5e9a645'
CLARIFICATION = 'data/reference/p4_02/imports/9f4ce8cde408d50472a165824e3be44cafdd0de8004f576524c4cb97ec783539/spatial_proximity_clarification.json'
OUTPUT = 'outputs/p4_02_audit/resolution_r03/reference_gate_audit.json'


def require(value, message):
    if not value:
        raise ValueError(message)


def ref(root, path):
    path = Path(path).resolve()
    return {'path': path.relative_to(root).as_posix(), 'sha256': digest(path)}


def checked(root, source):
    path = safe_path(root, source['path'])
    require(path.is_file() and digest(path) == source['sha256'], 'frozen source changed: ' + source['path'])
    return path


def tally(rows):
    return {'record_count': len(rows), 'raw_latest_overall_options': dict(Counter(row['raw_latest_human_label']['decision'] for row in rows)),
        'raw_latest_field_options': {field: dict(Counter(row['raw_latest_human_label']['field_decisions'][field] for row in rows)) for field in FIELDS},
        'field_reference_scope_status_counts': {field: dict(Counter(row['field_reference_scope'][field]['status'] for row in rows)) for field in FIELDS},
        'independently_scorable_count': 0}


def build_audit(root=ROOT):
    root = Path(root).resolve()
    parent = load_evaluation(root).assert_sources(root)
    supplement = load_supplement(root).assert_sources(root)
    require(parent.manifest['run_id'] == PARENT_ID and supplement.manifest['run_id'] == ROUND2_ID, 'expected reviewed frozen versions are not active')
    parent_ref = supplement.json('inputs.json')['parent_manifest_ref']
    require(digest(parent.root / 'manifest.json') == parent_ref['sha256'] and
            checked(root, parent_ref) == parent.root / 'manifest.json', 'round two supplement belongs to another parent')
    p_tasks, p_labels = parent.json('reference/tasks.json'), parent.json('reference/human_labels.json')
    s_tasks, s_labels = supplement.json('reference/tasks.json'), supplement.json('reference/human_labels.json')
    p_validation, s_validation = validate_human_labels(p_tasks, p_labels), validate_human_labels(s_tasks, s_labels)
    require(not p_validation['rejected'] and p_validation == parent.json('reference/validation.json'), 'round one validation mismatch')
    require(not s_validation['rejected'] and s_validation == supplement.json('reference/validation.json'), 'round two validation mismatch')
    require(supplement.json('reference/prior_human_labels.json') == p_labels, 'round two changed prior opinions')
    p_map = {task['task_id']: task for task in p_validation['tasks']}
    s_map = {task['task_id']: task for task in s_validation['tasks']}
    require(len(p_map) == 38 and len(s_map) == 25 and set(s_map) == {key for key, task in p_map.items()
            if task['human_label']['decision'] in ('needs_revision', 'insufficient_data')}, 'review task inventory mismatch')
    origin_ref = supplement.json('inputs.json')['human_export_origin_ref']
    origin = SupplementData(checked(root, origin_ref)).assert_sources(root)
    require(not validate_human_labels(origin.json('reference/tasks.json'), s_labels)['rejected'], 'round two export origin validation failed')
    clarification_path = safe_path(root, CLARIFICATION)
    clarification = read_json(clarification_path)
    require(clarification['task_id'] == 'REF-WWF-2022-2fab9a1f7c818338' and clarification['storm_id'] == '202214' and
            clarification['interpretation'] == 'spatial_proximity_only_not_confirmation_of_three_consecutive_supported_nodes' and
            clarification['maximum_supported_nodes'] == 2 and clarification['first_to_last_hours'] == 3,
            'unexpected typed clarification scope')
    catalog_ref = parent.json('inputs.json')['snapshot']['catalog_ref']
    catalog = read_json(checked(root, catalog_ref))
    events = {event['catalog_id']: event for event in catalog['events']}
    historical_members = [row for row in parent.json('evaluation/groups.json')['members'] if row['chain'] == 'historical']
    members = {row['event_id']: row for row in historical_members}
    require(len(members) == 36 and set(members) == set(events) and all(not row['eligible_independent_scoring'] for row in historical_members),
            'historical dependency split/scoring inventory mismatch')
    links = [row for row in parent.json('reference/association_evidence.json') if row['method'] == 'bounded_interpolation']
    link_map = defaultdict(list)
    for link in links:
        link_map[link['event_id']].append(link)
    rows = []
    for key, old in p_map.items():
        latest = s_map.get(key, old)
        label = deepcopy(latest['human_label'])
        event = events.get(latest.get('catalog_id'))
        member = members.get(latest.get('catalog_id'))
        split = member['split_role'] if member else 'development_diagnostic'
        machine = latest['machine_proposal'].get('typhoon_association', {})
        source_manifest = supplement.root / 'manifest.json' if key in s_map else parent.root / 'manifest.json'
        opinion_scope = {}
        for field in FIELDS:
            decision = label['field_decisions'][field]
            item = {'raw_human_option': decision, 'reference_scope': 'observed_window_only',
                    'accepted_for_independent_scoring': False, 'full_event_reference_available': False}
            if decision == 'not_applicable':
                require(latest.get('field_applicability', {}).get(field) is False, 'undeclared NA in frozen task')
                item.update(status='not_applicable_to_diagnostic_control', usable_as_window_human_opinion=False)
            elif decision != 'accept':
                item.update(status='human_' + decision + '_retained_unresolved', usable_as_window_human_opinion=False)
            elif field == 'typhoon_support' and key == clarification['task_id']:
                item.update(status='typed_clarification_spatial_proximity_only_continuous_support_not_confirmed',
                    usable_as_window_human_opinion=False, spatial_proximity_observation_usable=True,
                    continuous_typhoon_support_confirmed_by_user=False, clarification_ref=ref(root, clarification_path))
            elif field == 'typhoon_support' and not machine.get('supported_storm_ids'):
                item.update(status='accepted_incomplete_evidence_description_not_positive_or_negative_typhoon_truth',
                    usable_as_window_human_opinion=True, usable_as_binary_typhoon_reference=False,
                    no_typhoon_confirmed=False, candidate_coverage=machine.get('candidate_coverage'))
            else:
                item.update(status='accepted_window_human_opinion', usable_as_window_human_opinion=True)
                if field == 'typhoon_support':
                    item.update(supplied_candidate_ids_accepted=list(machine['supported_storm_ids']),
                                candidate_universe_complete=False, causal_attribution_established=False)
            opinion_scope[field] = item
        matched_but_unaccepted = False
        if event and label['field_decisions']['typhoon_support'] == 'needs_revision' and machine.get('supported_storm_ids'):
            note = (label.get('notes') or '').upper()
            supported_names = [link.get('storm_name_en') or link.get('storm_name') for link in link_map[event['catalog_id']]
                               if link['storm_id'] in machine['supported_storm_ids']]
            matched_but_unaccepted = any(name and (name.upper() + '支持' in note or name.upper() + '台风支持' in note) for name in supported_names)
        rows.append({'task_id': key, 'catalog_id': latest.get('catalog_id'), 'control_id': latest.get('control_id'),
            'source_event_or_control': event['canonical_source_event_id'] if event else latest['control_id'],
            'canonical_case_id': event['canonical_case_id'] if event else None,
            'original_role': event['role'] if event else 'development_diagnostic', 'split_role': split,
            'evaluation_group_id': member['evaluation_group_id'] if member else None,
            'latest_review_round': 2 if key in s_map else 1, 'human_opinion_source_manifest_ref': ref(root, source_manifest),
            'task_fingerprint': latest['task_fingerprint'], 'raw_latest_human_label': label,
            'raw_overall_option_is_scientific_acceptance': False, 'field_reference_scope': opinion_scope,
            'machine_association_status': machine.get('association_status'),
            'machine_supported_storm_ids': machine.get('supported_storm_ids', []),
            'positive_candidate_mention_matches_program_but_revision_retained': matched_but_unaccepted,
            'original_boundary_flags': list(old['boundary_flags']),
            'independent_scoring_enabled': False, 'full_event_reference_available': False,
            'reference_limits': ['regional_original_observed_window_only', 'human_review_of_program_evidence_not_independent_instrument_truth',
                'dependency_split_candidate_does_not_itself_grant_independent_scoring']})
    require(len(rows) == 38 and sum(row['positive_candidate_mention_matches_program_but_revision_retained'] for row in rows) == 7,
            'candidate comment audit inventory changed')
    split_rows = {split: [row for row in rows if row['split_role'] == split]
                  for split in ('development', 'holdout_candidate', 'development_diagnostic')}
    holdout = split_rows['holdout_candidate']
    require(len(holdout) == 11 and len({row['evaluation_group_id'] for row in holdout}) == 3, 'unexpected structural holdout inventory')
    holdout_case_rows = defaultdict(list)
    for row in holdout:
        holdout_case_rows[row['canonical_case_id']].append(row)
    case_summary = {case: {**tally(group), 'task_ids': [row['task_id'] for row in group],
                           'dependency_group_count': len({row['evaluation_group_id'] for row in group})}
                    for case, group in sorted(holdout_case_rows.items())}
    source_paths = [parent.root / 'manifest.json', supplement.root / 'manifest.json', origin.root / 'manifest.json',
                    parent.path('reference/tasks.json'), parent.path('reference/human_labels.json'), parent.path('reference/validation.json'),
                    parent.path('evaluation/groups.json'), parent.path('reference/association_evidence.json'),
                    supplement.path('reference/tasks.json'), supplement.path('reference/human_labels.json'), supplement.path('reference/validation.json'),
                    clarification_path, root / 'scripts/audit_p4_02_reference_gates.py']
    return {'schema_version': 'p4-reference-gate-local-audit-v1.0', 'status': 'complete',
        'parent_run_id': parent.manifest['run_id'], 'round_two_run_id': supplement.manifest['run_id'],
        'typed_clarification_ref': ref(root, clarification_path),
        'summary': tally(rows), 'by_split': {split: tally(group) for split, group in split_rows.items()},
        'historical_only': tally([row for row in rows if row['catalog_id']]),
        'structural_holdout_case_summary': case_summary, 'structural_holdout_rows': holdout,
        'structural_holdout_scope': {'record_count': 11, 'dependency_group_count': 3, 'independently_scorable_count': 0,
            'cases': ['INFA202106', 'DOKSURI202305', 'SHANSHAN202410'],
            'raw_overall_options': {'accept_observed_window': 9, 'needs_revision': 2},
            'not_11_independent_typhoon_processes': True,
            'unflagged_original_window_records': [row['task_id'] for row in holdout if not row['original_boundary_flags']]},
        'open_items': {'raw_overall_needs_revision': [row['task_id'] for row in rows if row['raw_latest_human_label']['decision'] == 'needs_revision'],
            'typhoon_field_needs_revision_not_overridden': [row['task_id'] for row in rows if row['raw_latest_human_label']['field_decisions']['typhoon_support'] == 'needs_revision'],
            'seven_candidate_mentions_match_program_but_not_accepted': [row['task_id'] for row in rows if row['positive_candidate_mention_matches_program_but_revision_retained']],
            'typed_spatial_proximity_not_continuous_support': clarification['task_id'],
            'accepted_unknown_not_typhoon_absence_reference': [row['task_id'] for row in rows
                if row['field_reference_scope']['typhoon_support']['status'] == 'accepted_incomplete_evidence_description_not_positive_or_negative_typhoon_truth']},
        'minimum_local_acceptance_checklist': [
            {'item': 'frozen_source_lineage_and_latest_38_fields', 'status': 'verified_in_this_audit',
             'criterion': 'parent38 + explicitly_reviewed_round2_25 + separately_typed_clarification; no label rewriting'},
            {'item': 'regional_observed_window_field_reference_inventory', 'status': 'available_for_documentation_only',
             'criterion': 'keep accepted fields individually; do not extrapolate full lifetime/footprint or independent truth'},
            {'item': 'nine_typhoon_field_revision_dispositions', 'status': 'still_unresolved_as_human_reference',
             'criterion': 'retain nine needs_revision; seven matching positive objects are evidence for targeted explanation, not automatic approval'},
            {'item': 'three_timing_and_control_footprint_type_disputes', 'status': 'can_prepare_local_diagnostics_but_reference_not_closed',
             'criterion': 'GAEMI C002, fixed-point wind control, wave control; inspect graph identity and same-cell joint conditions rather than peak height alone'},
            {'item': 'ten_entirely_missing_candidate_positions', 'status': 'cannot_fill_from_existing_frozen_source_rows',
             'criterion': 'retain unknown and archived-source-range limitation; offline work must not invent distances or extrapolate'},
            {'item': 'structural_holdout11_per_metric_gates', 'status': 'independent_scoring_stays_disabled',
             'criterion': 'INFA2/DOKSURI8/SHANSHAN1 in three dependency groups; DOK C002/C006 typhoon fields still revision; truncation scope remains'},
            {'item': 'full_event_spatial_or_external_validation', 'status': 'not_achievable_from_current_local_reference_set',
             'criterion': 'full-domain/full-lifetime/independent-observation claims need additional evidence; no web queries or downloads in this audit'}],
        'scope': {'raw_26_accept_options_are_not_26_scientifically_validated_events': True,
            'seven_program_matches_automatically_accepted': False, 'original_human_labels_modified': False,
            'old_frozen_sources_or_pointers_modified': False, 'external_network_accessed': False,
            'full_event_reference_available': False, 'independent_scoring_enabled': False,
            'human_reference_gate_status': 'fieldwise_observed_window_opinions_with_explicit_unresolved_items_not_independent_scientific_acceptance'},
        'rows': rows, 'source_refs': sorted([ref(root, path) for path in source_paths] + [catalog_ref], key=lambda value: value['path'])}


def publish(root=ROOT, output=OUTPUT):
    root = Path(root).resolve()
    report = build_audit(root)
    path = safe_path(root, output)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + '\n'
    if path.exists():
        require(path.read_text(encoding='utf-8') == payload, 'existing immutable reference gate report differs; use another output path')
    else:
        path.write_text(payload, encoding='utf-8')
    return {'status': 'passed', 'report_ref': ref(root, path), 'summary': report['summary'],
            'by_split': report['by_split'], 'structural_holdout_case_summary': report['structural_holdout_case_summary']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default=OUTPUT)
    args = parser.parse_args()
    print(json.dumps(publish(output=args.output), ensure_ascii=False, indent=2))
