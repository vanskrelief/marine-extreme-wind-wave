"""验证P4-02冻结包、全局依赖划分和人工记录；不计算准确率。"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.member_b.evaluation_reader_v1 import EvaluationData, load_evaluation
from src.member_b.stage3_handoff_reader import read_json, safe_path
from src.member_d.reference_labels_v1 import validate_human_labels, task_fingerprint


def check(entry=None):
    data = EvaluationData(entry) if entry else load_evaluation(ROOT)
    data.assert_sources(ROOT)
    groups = data.json('evaluation/groups.json')
    split = data.json('evaluation/split.json')
    tasks = data.json('reference/tasks.json')
    validation = validate_human_labels(tasks, data.json('reference/human_labels.json'))
    if validation != data.json('reference/validation.json') or validation['rejected']:
        raise ValueError('human reference validation does not reproduce')
    catalog = read_json(safe_path(ROOT, data.json('inputs.json')['snapshot']['catalog_ref']['path']))
    ids = {e['catalog_id'] for e in catalog['events']}
    historical = [m for m in groups['members'] if m['chain'] == 'historical']
    if ({m['event_id'] for m in historical} != ids or len(historical) != len(ids) or
            {t['catalog_id'] for t in tasks if t.get('catalog_id')} != ids):
        raise ValueError('catalog coverage mismatch in groups/reference tasks')
    if groups['members'] != split['members'] or any(m['eligible_independent_scoring'] for m in split['members']):
        raise ValueError('mixed split or unexpected scoring permission')
    metric = data.json('evaluation/metric_scope.json')
    if {row['catalog_id'] for row in metric['rows']} != ids or metric['independent_scoring_enabled']:
        raise ValueError('metric scope inventory mismatch')
    by_id = {m['event_id']: m for m in groups['members']}
    if len(by_id) != len(groups['members']):
        raise ValueError('duplicate dependency group assignment')
    for group in groups['groups']:
        members = [by_id[key] for key in group['member_event_ids']]
        if (any(m['evaluation_group_id'] != group['evaluation_group_id'] or
                m['group_split_role'] != group['split_role'] for m in members) or
                any(m['original_role'] == 'development' for m in members) and group['split_role'] != 'development'):
            raise ValueError('group crosses split or development dependency lost')
        if group['physical_event_identity_asserted']:
            raise ValueError('dependency group falsely asserts physical event identity')
    families = defaultdict(set)
    for member in groups['members']:
        if member['chain'] == 'forecast':
            families[member['forecast_family_id']].add(member['evaluation_group_id'])
            if member['split_role'] != 'forecast_unassigned' or member['availability_mode'] != 'strict_operational':
                raise ValueError('forecast used as independent historical reference')
    if any(len(values) != 1 for values in families.values()):
        raise ValueError('same forecast family crosses dependency groups')
    evidence = data.json('reference/evidence_index.json')
    for path in [*evidence['figures'].values(), *evidence.get('control_figures', {}).values()]:
        data.path(path if isinstance(path, str) else path['path'])
    if any(task['task_fingerprint'] != task_fingerprint(task) for task in tasks):
        raise ValueError('task evidence fingerprint changed')
    receipt = data.json('receipt.json')
    boundary = data.json('boundary/report.json')
    expected = {e['catalog_id'] for e in catalog['events'] if e.get('left_time_censored') or e.get('right_time_censored')}
    impacts = boundary['temporal_event_impacts']
    if len({row['event_id'] for row in impacts}) != len(impacts) or {row['event_id'] for row in impacts} != expected:
        raise ValueError('missing or duplicate original temporal boundary event')
    if receipt['independently_scorable_count'] != 0 or receipt['scientific_acceptance_complete']:
        raise ValueError('premature scientific acceptance')
    return {'status': 'passed', 'run_id': data.manifest['run_id'], 'release_files': len(data.manifest['files']),
            'group_summary': groups['summary'], 'reference_summary': validation['summary'],
            'forecast_families': len(families), 'original_time_censored': boundary['original_temporally_censored_count'],
            'original_spatial_boundary': boundary['original_spatial_boundary_count'],
            'independent_scoring_enabled': False, 'review_path': str(data.path('review.html'))}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--entry', help='explicit old manifest; defaults to frozen P4-02 active pointer')
    args = parser.parse_args()
    print(json.dumps(check(args.entry), ensure_ascii=False, indent=2))
