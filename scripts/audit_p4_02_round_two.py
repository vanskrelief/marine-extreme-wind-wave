"""整理二轮人工意见和冻结程序证据；不修改人工标签或关联规则。"""
from collections import Counter
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.check_p4_02_supplement import parse_evidence_script
from src.member_b.evaluation_reader_v1 import EvaluationData
from src.member_b.publish_evaluation_v1 import write_json
from src.member_b.stage3_handoff_reader import digest, read_json, safe_path
from src.member_d.reference_supplement_reader_v1 import load_supplement


def analyze():
    data = load_supplement(ROOT).assert_sources(ROOT)
    inputs = data.json('inputs.json')
    parent = EvaluationData(safe_path(ROOT, inputs['parent_manifest_ref']['path'])).assert_sources(ROOT)
    old = {t['task_id']: t for t in parent.json('reference/validation.json')['tasks']}
    tasks = {t['task_id']: t for t in data.json('reference/tasks.json')}
    labels = {r['task_id']: r for r in data.json('reference/human_labels.json')}
    if len(labels) != 25 or set(labels) != set(tasks):
        raise ValueError('round-two audit requires all 25 explicit human records')
    source = data.manifest['identity']['human_labels_input']
    incoming = read_json(safe_path(ROOT, source['path']))
    if incoming['labels'] != data.json('reference/human_labels.json'):
        raise ValueError('imported labels differ from original export')
    clarification_path = safe_path(ROOT, source['path']).with_name('user_clarification.json')
    clarification = read_json(clarification_path)
    proximity_path = clarification_path.with_name('spatial_proximity_clarification.json')
    proximity = read_json(proximity_path) if proximity_path.exists() else None
    latest, changes, records = [], Counter(), []
    for key, task in old.items():
        row = labels.get(key, task['human_label'])
        latest.append({'task_id': key, 'round': 2 if key in labels else 1,
                       'label': row, 'reference_scope': 'observed_window'})
    for key, row in labels.items():
        task = tasks[key]
        association = task['machine_proposal'].get('typhoon_association', {})
        changes[old[key]['human_label']['decision'] + ' -> ' + row['decision']] += 1
        packet = parse_evidence_script(data.path(data.json('evidence_index.json')[key]['script_path']).read_text(encoding='utf-8'), key)
        candidates = []
        note = row.get('notes', '')
        clauses = re.split('[，,；;。]', note)
        for candidate in packet['track']['candidates']:
            relevant = [part for part in clauses if candidate['name'] in part]
            claim = ('negative_distance_judgment' if any('不支持' in part for part in relevant) else
                     'positive_support_judgment' if any('支持' in part for part in relevant) else None)
            if claim is None and any('其他不支持' in part or '其它不支持' in part for part in clauses):
                claim = 'negative_distance_judgment_from_other_candidates_clause'
            known = [n for n in candidate['nodes'] if n['track_known']]
            distances = [n['minimum_center_distance_km'] for n in known]
            fractions = [n['area_fraction_within_radius'] for n in known]
            missing = candidate['missing_event_time_count']
            if not known:
                distance_status = 'unknown_no_synchronous_positions'
            elif all(v > 800 for v in distances):
                distance_status = ('known_positions_outside_800km_with_missing_times' if missing else
                                   'all_event_nodes_outside_800km')
            else:
                distance_status = 'some_event_grid_cells_within_800km_not_sufficient_for_support'
            candidates.append({'storm_id': candidate['storm_id'], 'name': candidate['name'],
                'human_note_claim': claim, 'machine_status': candidate['status'],
                'known_event_times': candidate['known_event_time_count'], 'missing_event_times': missing,
                'minimum_center_to_event_grid_distance_km': min(distances, default=None),
                'maximum_node_area_fraction_within_800km': max(fractions, default=None),
                'distance_check': distance_status, 'longest_supported_path_nodes': candidate['max_associated_path_nodes'],
                'support_witness': candidate['support_witness'],
                'positive_rule_disagreement': claim == 'positive_support_judgment' and candidate['status'] != 'supported',
                'negative_against_supported_disagreement': bool(claim and claim.startswith('negative') and candidate['status'] == 'supported')})
        positive = [c for c in candidates if c['human_note_claim'] == 'positive_support_judgment']
        typhoon_revision = row['field_decisions']['typhoon_support'] == 'needs_revision'
        disposition = ('positive_object_matches_machine_but_human_revision_retained' if typhoon_revision and positive and
                       all(c['machine_status'] == 'supported' for c in positive) else
                       'missing_or_insufficient_track_evidence_human_revision_retained' if typhoon_revision else
                       'see_field_specific_review')
        records.append({'task_id': key, 'source_event_or_control': association.get('source_event_id', task.get('control_id')),
            'decision': row['decision'], 'field_decisions': row['field_decisions'], 'notes': note,
            'boundary_flags': task.get('boundary_flags', []), 'candidates': candidates, 'disposition': disposition,
            'missing_physical_times': packet['grid']['context']['missing_times_utc'],
            'human_label_modified': False})
    negatives = [c for r in records for c in r['candidates'] if (c['human_note_claim'] or '').startswith('negative')]
    conflicts = [{'task_id': r['task_id'], 'source': r['source_event_or_control'], 'candidate': c}
                 for r in records for c in r['candidates'] if c['positive_rule_disagreement']]
    for conflict in conflicts:
        if (proximity and conflict['task_id'] == proximity['task_id'] and
            conflict['candidate']['storm_id'] == proximity['storm_id']):
            if (conflict['candidate']['longest_supported_path_nodes'] != proximity['maximum_supported_nodes'] or
                proximity['interpretation'] != 'spatial_proximity_only_not_confirmation_of_three_consecutive_supported_nodes'):
                raise ValueError('direct-user clarification does not match frozen evidence')
            conflict['resolution'] = 'user_clarified_spatial_proximity_only_not_continuous_support'
            conflict['clarification_ref'] = {'path': proximity_path.relative_to(ROOT).as_posix(), 'sha256': digest(proximity_path)}
            for collection in (latest, records):
                for record in collection:
                    if record['task_id'] == conflict['task_id']:
                        record['post_export_clarification_ref'] = conflict['clarification_ref']
                        record['continuous_typhoon_support_confirmed_by_user'] = False
                        record['interpretation'] = proximity['interpretation']
    report = {'schema_version': 'p4-human-review-round-two-audit-v1.0', 'run_id': data.manifest['run_id'],
        'origin_run_id': incoming['evaluation_run_id'], 'parent_run_id': parent.manifest['run_id'],
        'export_ref': source, 'clarification_ref': {'path': clarification_path.relative_to(ROOT).as_posix(), 'sha256': digest(clarification_path)},
        'user_clarification': clarification, 'new_decisions': dict(Counter(r['decision'] for r in labels.values())),
        'latest_38_human_decisions': dict(Counter(r['label']['decision'] for r in latest)),
        'round_one_to_two_transitions': dict(changes),
        'field_decisions_round_two': {f: dict(Counter(r['field_decisions'][f] for r in labels.values()))
                                     for f in ('timing', 'footprint', 'typhoon_support', 'event_type')},
        'typhoon_revision_dispositions': dict(Counter(r['disposition'] for r in records if r['field_decisions']['typhoon_support'] == 'needs_revision')),
        'negative_distance_claims': {'count': len(negatives), 'distance_checks': dict(Counter(c['distance_check'] for c in negatives)),
            'claims_against_machine_supported': sum(c['negative_against_supported_disagreement'] for c in negatives)},
        'positive_rule_disagreements': conflicts, 'records': records, 'latest_human_records_for_bookkeeping_only': latest,
        'open_positive_rule_disagreement_count': sum('resolution' not in c for c in conflicts),
        'spatial_proximity_user_clarification': proximity,
        'independent_scoring_enabled': False, 'full_event_reference_available': False,
        'human_decisions_overridden': False, 'candidate_registry_complete': False,
        'scope': 'observed_window_human_opinions_and_program_disagreement_audit_not_independent_truth'}
    return report


if __name__ == '__main__':
    report = analyze()
    destination = ROOT / 'outputs/p4_02_audit/human_review_r02/independent_audit.json'
    write_json(destination, report)
    print(json.dumps({key: value for key, value in report.items() if key not in ('records', 'latest_human_records_for_bookkeeping_only', 'positive_rule_disagreements')}, ensure_ascii=False, indent=2))
