"""生成逐时、同格点、同刻台风支持的二轮补证；原38条人工意见保持冻结。"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import json
import hashlib
from pathlib import Path
import re
import shutil
import tempfile

from ..member_b.evaluation_reader_v1 import EvaluationData
from ..member_b.publish_evaluation_v1 import ref, checked, write_json
from ..member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path
from .reference_labels_v1 import FIELDS, task_fingerprint, validate_human_labels
from .reference_supplement_reader_v1 import SCHEMA, SupplementData

ROOT = Path(__file__).resolve().parents[2]
PARENT = 'outputs/member_B_p4_02/releases/2f04497b87cd5cd877c350b6d7fddf907c6d881532487f5047dba40bea69feab/manifest.json'
PROTOCOL = 'config/p4_reference_supplement_protocol_v1.json'
BOUNDARIES = ['outputs/member_B_p4_02_work/time_extensions/summary.json',
              'outputs/member_B_p4_02_work/time_extensions/revisions/5086cf5b4c3ae00744d4/summary.json']
IMPLEMENTATION = ['src/member_d/p4_supplement_grid_v1.py', 'src/member_d/p4_supplement_tracks_v1.py',
                  'src/member_d/p4_supplement_workbench.html', 'src/member_d/reference_labels_v1.py',
                  'src/member_d/publish_reference_supplement_v1.py', 'src/member_d/reference_supplement_reader_v1.py']


def make_supplement_tasks(parent_tasks, evidence_refs, protocol):
    tasks = []
    for old in parent_tasks:
        prior = old['human_label']
        if prior.get('decision') not in ('needs_revision', 'insufficient_data'):
            continue
        if old.get('task_fingerprint') != task_fingerprint(old):
            raise ValueError('prior task fingerprint mismatch')
        key = old['task_id']
        if key not in evidence_refs:
            raise ValueError('missing supplemental evidence for prior unresolved task')
        task = deepcopy(old)
        task['schema_version'] = 'human-reference-supplement-tasks-v1.0'
        task['source_task_fingerprint'] = old['task_fingerprint']
        task['prior_human_label'] = deepcopy(prior)
        task['review_round'] = 2
        task['eligible_independent_scoring'] = False
        task['scoring_gate'] = 'supplemental_review_does_not_grant_independent_or_full_event_scoring'
        applicability = {field: True for field in FIELDS}
        reasons = {}
        if task.get('control_id') in protocol['control_applicability']:
            definition = protocol['control_applicability'][task['control_id']]
            applicability = {field: definition[field] for field in FIELDS}
            reasons = {field: definition['reason'] for field, value in applicability.items() if not value}
            if task['control_id'] == 'WAVE-20220923-24-CANDIDATE':
                task['machine_proposal']['control_definition']['type'] = 'wave_threshold_candidate_cause_unresolved'
                task['categories'] = ['wave_threshold_candidate_cause_unresolved' if name == 'non_typhoon_large_wave_candidate'
                                      else name for name in task.get('categories', [])]
        task['field_applicability'] = applicability
        task['applicability_reasons'] = reasons
        task['machine_proposal']['supplemental_evidence'] = deepcopy(evidence_refs[key])
        task['machine_proposal']['supplement_scope'] = protocol['review_scope']
        task['human_label'] = {'status': 'pending', 'actor_type': None, 'reviewer': None,
            'reviewed_at_utc': None, 'decision': None, 'reference_scope': None, 'notes': None,
            'field_decisions': {field: 'unchecked' for field in FIELDS}, 'corrections': {}}
        task['task_fingerprint'] = task_fingerprint(task)
        tasks.append(task)
    return tasks


def _safe_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')


def publish(root=ROOT, *, parent_manifest=PARENT, boundary_summaries=BOUNDARIES, human_labels=None):
    root = Path(root).resolve()
    parent_ref, protocol_ref = ref(root, parent_manifest), ref(root, PROTOCOL)
    parent = EvaluationData(checked(root, parent_ref)).assert_sources(root)
    protocol = read_json(checked(root, protocol_ref))
    if protocol.get('status') != 'frozen':
        raise ValueError('supplement protocol must be frozen')
    parent_validation = parent.json('reference/validation.json')
    source_tasks = parent_validation['tasks']
    selected = [t for t in source_tasks if t['human_label'].get('decision') in ('needs_revision', 'insufficient_data')]
    if not selected:
        raise ValueError('no unresolved human review tasks to supplement')
    code_refs = [ref(root, name) for name in IMPLEMENTATION]
    boundary_refs = [ref(root, name) for name in boundary_summaries]
    labels_ref = ref(root, human_labels) if human_labels else None
    identity = {'schema_version': SCHEMA, 'parent_manifest_ref': parent_ref, 'protocol_ref': protocol_ref,
                'boundary_summaries': boundary_refs, 'implementation': code_refs, 'human_labels_input': labels_ref}
    run_id = canonical_id(identity)
    releases = root / 'outputs/member_D_p4_02/supplements/releases'
    releases.mkdir(parents=True, exist_ok=True)
    destination = releases / run_id
    if destination.exists():
        SupplementData(destination / 'manifest.json').assert_sources(root)
    else:
        from .p4_supplement_grid_v1 import build_grid_evidence
        from .p4_supplement_tracks_v1 import build_track_evidence
        for source in boundary_refs:
            checked(root, source)
        grids = build_grid_evidence(root, parent, selected, boundary_summaries=boundary_refs)
        tracks = build_track_evidence(root, parent, selected)
        if set(grids) != {t['task_id'] for t in selected} or set(tracks) != set(grids):
            raise ValueError('incomplete supplement task coverage')
        with tempfile.TemporaryDirectory(prefix='supplement-', dir=releases) as work:
            folder = Path(work)
            index, task_refs = {}, {}
            source_refs = [parent_ref, protocol_ref, *boundary_refs]
            for old in selected:
                key = old['task_id']
                if not re.fullmatch(r'[A-Za-z0-9_-]+', key):
                    raise ValueError('unsafe supplement task identifier')
                name = 'evidence_data/' + key + '.js'
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                packet = {'grid': grids[key], 'track': tracks[key]}
                payload = 'window.P4_SUPPLEMENT=window.P4_SUPPLEMENT||{};window.P4_SUPPLEMENT[' + json.dumps(key) + ']=' + _safe_json(packet) + ';\n'
                path.write_text(payload, encoding='utf-8')
                reference = {'script_path': name, 'sha256': digest(path)}
                task_refs[key] = reference
                index[key] = reference
                source_refs.extend(grids[key]['source_refs'])
                source_refs.extend(tracks[key]['source_refs'])
            tasks = make_supplement_tasks(source_tasks, task_refs, protocol)
            labels, origin_ref = [], None
            if labels_ref:
                incoming = read_json(checked(root, labels_ref))
                if not isinstance(incoming, dict) or not re.fullmatch('[0-9a-f]{64}', str(incoming.get('evaluation_run_id', ''))):
                    raise ValueError('supplement human export requires declared frozen origin')
                origin = SupplementData(releases / incoming['evaluation_run_id'] / 'manifest.json').assert_sources(root)
                if origin.json('inputs.json')['parent_manifest_ref'] != parent_ref:
                    raise ValueError('supplement human export belongs to another parent evidence set')
                origin_ref = ref(root, origin.root / 'manifest.json')
                if validate_human_labels(origin.json('reference/tasks.json'), incoming['labels'])['rejected']:
                    raise ValueError('human labels do not match their declared supplement source')
                labels = incoming['labels']
                source_refs.extend([labels_ref, origin_ref])
            validation = validate_human_labels(tasks, labels)
            if validation['rejected']:
                raise ValueError('supplement human labels rejected: ' + json.dumps(validation['rejected'], ensure_ascii=False))
            unique_refs = {}
            for source in source_refs:
                checked(root, source)
                if source['path'] in unique_refs and unique_refs[source['path']] != source:
                    raise ValueError('mixed source hash in supplement')
                unique_refs[source['path']] = source
            prior_summary = {**parent_validation['summary'], 'decisions': dict(Counter(row['decision'] for row in parent_validation['validated']))}
            receipt = {'schema_version': 'p4-reference-supplement-receipt-v1.0', 'run_id': run_id,
                'parent_run_id': parent.manifest['run_id'], 'selected_task_count': len(tasks),
                'prior_review_summary': prior_summary, 'new_review_summary': validation['summary'],
                'new_review_decisions': dict(Counter(row['decision'] for row in validation['validated'])),
                'prior_accepted_records_not_reinterpreted': True, 'old_human_labels_modified': False,
                'full_event_reference_available': False, 'independent_scoring_enabled': False,
                'status': ('human_review_imported_with_open_findings' if labels else
                           'supplementary_evidence_ready_for_targeted_second_review')}
            write_json(folder / 'inputs.json', {'parent_manifest_ref': parent_ref, 'source_refs': list(unique_refs.values()),
                'boundary_summaries': boundary_refs, 'human_export_origin_ref': origin_ref})
            write_json(folder / 'protocol.json', protocol)
            write_json(folder / 'reference/tasks.json', tasks)
            write_json(folder / 'reference/prior_human_labels.json', parent.json('reference/human_labels.json'))
            write_json(folder / 'reference/human_labels.json', labels)
            write_json(folder / 'reference/validation.json', validation)
            write_json(folder / 'evidence_index.json', index)
            write_json(folder / 'receipt.json', receipt)
            page_data = {'run_id': run_id, 'parent_run_id': parent.manifest['run_id'],
                'tasks': validation['tasks'], 'prior_summary': prior_summary, 'evidence_index': index}
            template = checked(root, next(r for r in code_refs if r['path'].endswith('p4_supplement_workbench.html'))).read_text(encoding='utf-8')
            (folder / 'review.html').write_text(template.replace('__SUPPLEMENT_DATA__', _safe_json(page_data)), encoding='utf-8')
            for source in code_refs:
                target = folder / 'implementation' / source['path']
                target.parent.mkdir(parents=True, exist_ok=True)
                payload = checked(root, source).read_bytes()
                if hashlib.sha256(payload).hexdigest() != source['sha256']:
                    raise ValueError('supplement implementation changed while copying')
                target.write_bytes(payload)
            (folder / 'README.md').write_text('# P4-02 二轮补证\n\n打开review.html，按时间选择同格点风浪与阈值，查看同刻台风覆盖和分支。'
                '本包仅处理第一轮25条争议记录。旧意见只读。'
                + ('本包已导入具名的本轮人工意见，查看reference/validation.json及receipt.json；争议仍待处理。' if labels else
                   '新意见默认为pending。导出新JSON后通过本发布器--human-labels显式导入。') +
                '域外未验证与缺少上下文保持信息不足；不因提供补证就自动批准或计分。\n', encoding='utf-8')
            files = {p.relative_to(folder).as_posix(): digest(p) for p in folder.rglob('*') if p.is_file()}
            write_json(folder / 'manifest.json', {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id,
                                               'identity': identity, 'files': files})
            SupplementData(folder / 'manifest.json').assert_sources(root)
            folder.rename(destination)
    pointer = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id,
        'manifest_path': (destination / 'manifest.json').relative_to(root).as_posix(),
        'manifest_sha256': digest(destination / 'manifest.json')}
    active = root / 'config/p4_reference_supplement_active.json'
    temp = active.with_suffix('.tmp')
    write_json(temp, pointer)
    temp.replace(active)
    return {'run_id': run_id, 'manifest_path': pointer['manifest_path'], 'review_path': str(destination / 'review.html'),
            'receipt': read_json(destination / 'receipt.json')}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--parent-manifest', default=PARENT)
    parser.add_argument('--boundary-summary', action='append')
    parser.add_argument('--human-labels')
    args = parser.parse_args()
    print(json.dumps(publish(parent_manifest=args.parent_manifest, boundary_summaries=args.boundary_summary or BOUNDARIES,
                             human_labels=args.human_labels), ensure_ascii=False, indent=2))
