"""Publish a local targeted review page and archive explicit human exports separately."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile

from src.member_b.stage3_handoff_reader import canonical_id, digest
from src.member_d.spatial_boundary_evidence_v1 import inside, need, read, ref, json_bytes, check
from src.public_snapshot_checksums import matches_frozen_manifest_sha256

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'p4-targeted-review-release-v1.0'
EXPORT_SCHEMA = 'p4-targeted-human-reference-export-v1.0'
OUTPUT = 'outputs/member_D_p4_02/targeted_review/releases'
IMPORT_OUTPUT = 'outputs/member_D_p4_02/targeted_human_imports/releases'
SPATIAL = ('outputs/member_D_p4_02/spatial_boundary/releases/'
           'bb429c6b7f3ab3f64118971b856cd50d60707b329b8f48fe194260c09cafedfe/manifest.json')
TEMPORAL = ('outputs/member_D_p4_02/boundary_revisions/releases/'
            'fd1a33adea780ed3a9aa969dfb252ec659c19ee6061cd3f9315b4c52a105fd59/manifest.json')
FIELDS = ('timing', 'footprint', 'typhoon_support', 'event_type')
CHOICES = ('accept', 'needs_revision', 'insufficient_data')
DECISIONS = ('accept_observed_window', 'needs_revision', 'insufficient_data')
CONNECTIONS = ('same_process', 'separate_processes', 'uncertain')
CODE = ('src/member_d/targeted_review_v1.py', 'src/member_d/targeted_review_data_v1.py',
        'src/member_d/p4_targeted_review.html', 'src/member_d/p4_targeted_review.js',
        'src/member_d/p4_supplement_grid_v1.py', 'src/member_d/p4_supplement_tracks_v1.py',
        'src/member_b/stage3_handoff_reader.py')


def safe_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).replace(
        '<', '\\u003c').replace('>', '\\u003e').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029')


def index(rows, key, label):
    need(isinstance(rows, list), label+' must be a list')
    need(all(isinstance(row, dict) and isinstance(row.get(key), str) and row[key] for row in rows),
         label+' requires nonempty identifiers')
    result = {row[key]: row for row in rows}
    need(len(result) == len(rows), 'duplicate '+label)
    return result


def validate_data(data):
    """Bind every human task to one actual run/event; no inherited human approvals."""
    groups = index(data['groups'], 'group_id', 'groups')
    tasks = index(data['tasks'], 'task_id', 'tasks')
    need(len(groups) == 14 and len(tasks) == 15 and
         sum(g['kind'] == 'spatial' for g in groups.values()) == 9 and
         sum(g['kind'] == 'temporal' for g in groups.values()) == 5, 'targeted scope must be 14 groups / 15 tasks')
    need(data.get('human_labels') == [] and all(data.get(key) is False for key in
         ('time_and_space_extensions_combined', 'independent_scoring_enabled',
          'full_lifetime_verified', 'human_reference_transferred')), 'new evidence cannot grant human approval or full scope')
    for ds in data['datasets'].values():
        fingerprint = deepcopy(ds); fingerprint.pop('dataset_fingerprint', None)
        need(ds.get('dataset_fingerprint') == canonical_id(fingerprint), 'dataset fingerprint differs')
        shape = [len(ds['times_utc']), len(ds['latitudes']), len(ds['longitudes'])]
        need(set(ds['encoded_fields']) == {'wind_ms', 'wave_m', 'wind_P95_ms', 'wave_P95_m',
             'wind_valid', 'wave_valid', 'joint_valid'} and
             all(field['shape'] == shape for field in ds['encoded_fields'].values()), 'dataset field inventory/shape differs')
    expected_targets, kind_counts = set(), {'spatial': 0, 'temporal': 0}
    for group in groups.values():
        need(group['kind'] in kind_counts, 'unknown review kind')
        views = index(group['views'], 'view_id', 'views')
        selected = index([tasks[key] for key in group['review_task_ids']], 'task_id', 'group tasks')
        need(len(selected) == len(group['review_task_ids']), 'duplicate group task ids')
        targets = {v['view_id']: v for v in views.values() if v['is_review_target']}
        need(len(selected) == len(targets) and {t['view_id'] for t in selected.values()} == set(targets),
             'review targets must be individual actual events')
        for task in selected.values():
            target = targets[task['view_id']]
            fingerprint = deepcopy(task); fingerprint.pop('task_fingerprint', None)
            need(task['task_fingerprint'] == canonical_id(fingerprint), 'target task fingerprint differs')
            need(task['group_id'] == group['group_id'] and all(task[key] == target[key] for key in
                 ('source_event_id', 'source_run_id', 'manifest_ref')), 'cross-run or cross-event human task')
            need(task['observed_window'] == target['observed_window'] and
                 task['boundary_flags'] == target['boundary_flags'] and
                 task['group_evidence_fingerprint'] == group['evidence_fingerprint'], 'task window or group evidence differs')
            target_dataset = data['datasets'][target['dataset_id']]
            expected_fingerprint = canonical_id({'group_evidence_fingerprint': group['evidence_fingerprint'],
                'view_id': target['view_id'], 'source_event_id': target['source_event_id'],
                'source_run_id': target['source_run_id'], 'manifest_ref': target['manifest_ref'],
                'dataset_fingerprint': target_dataset['dataset_fingerprint'], 'mask': canonical_id(target['mask']),
                'track': canonical_id(target['track']), 'observed_window': target['observed_window']})
            need(task['evidence_fingerprint'] == expected_fingerprint and task['task_id'] == 'TGT-'+expected_fingerprint[:24],
                 'task must bind actual dataset, mask and continuous track evidence')
            need(task.get('human_label') in (None, {}) and not task.get('independent_scoring_enabled', False),
                 'new target cannot inherit a human approval or scoring')
            need(task['task_id'] not in expected_targets, 'task appears in multiple groups')
            expected_targets.add(task['task_id']); kind_counts[group['kind']] += 1
        for view in views.values():
            need(view['dataset_id'] in data['datasets'], 'view dataset is missing')
            ds = data['datasets'][view['dataset_id']]
            need(view['source_run_id'] == ds['source_run_id'] and view['manifest_ref'] == ds['manifest_ref'],
                 'view dataset belongs to another run')
            need(view['track']['source_run_id'] == view['source_run_id'] and
                 view['track']['source_event_id'] == view['source_event_id'], 'track evidence belongs to another event')
            shape = [len(ds['times_utc']), len(ds['latitudes']), len(ds['longitudes'])]
            need(all(shape) and view['mask']['shape'] == shape and view['mask']['dtype'] == 'uint8',
                 'event mask must use its actual dataset grid')
    need(expected_targets == set(tasks) and kind_counts == {'spatial': 10, 'temporal': 5}, 'missing actual target tasks')
    need(len({(task['manifest_ref']['sha256'], task['source_event_id']) for task in tasks.values()}) == len(tasks),
         'one actual target cannot appear as multiple human samples')
    need(sum(bool(g['connection_review_required']) for g in groups.values()) == 1,
         'connection identity question must be limited to the actual split group')
    index(data['source_refs'], 'path', 'source refs')
    return {'group_count': 14, 'spatial_group_count': 9, 'temporal_group_count': 5,
            'target_task_count': 15, 'spatial_target_count': 10, 'temporal_target_count': 5}


def _time(value):
    need(isinstance(value, str), 'human review time must be UTC text')
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as exc:
        raise ValueError('invalid human UTC time') from exc
    need(stamp.tzinfo is not None and stamp.utcoffset().total_seconds() == 0,
         'human review time must explicitly specify UTC')
    return stamp


def _human(row):
    need(row.get('actor_type') == 'human' and isinstance(row.get('reviewer'), str) and row['reviewer'].strip(),
         'named human reviewer required')
    _time(row.get('reviewed_at_utc'))
    need(isinstance(row.get('notes', ''), str), 'human notes must be text')


def validate_export(data, incoming, run_id):
    need(isinstance(incoming, dict) and incoming.get('schema_version') == EXPORT_SCHEMA and
         incoming.get('workbench_run_id') == run_id, 'export belongs to another review version')
    tasks = index(data['tasks'], 'task_id', 'tasks')
    groups = index(data['groups'], 'group_id', 'groups')
    labels = index(incoming.get('labels'), 'task_id', 'human labels')
    opinions = index(incoming.get('group_opinions'), 'group_id', 'group opinions')
    need(labels or opinions, 'no explicitly saved human records')
    for key, row in labels.items():
        need(key in tasks and row.get('task_fingerprint') == tasks[key]['task_fingerprint'],
             'human task or fingerprint differs')
        _human(row)
        need(row.get('reference_scope') == 'observed_window', 'human scope must be observed_window')
        values = row.get('field_decisions')
        need(isinstance(values, dict) and set(values) == set(FIELDS) and all(v in CHOICES for v in values.values()),
             'all four human fields require explicit choices')
        decision = row.get('decision')
        need(decision in DECISIONS, 'human overall decision is missing or unsupported')
        if decision == 'accept_observed_window':
            need(all(v == 'accept' for v in values.values()), 'acceptance requires all four explicit confirmations')
        else:
            need(decision in values.values() and row.get('notes', '').strip(),
                 'revision or insufficient data requires matching field and explanation')
    for key, row in opinions.items():
        need(key in groups and groups[key]['connection_review_required'] and
             row.get('evidence_fingerprint') == groups[key]['evidence_fingerprint'],
             'connection opinion belongs to another group or evidence version')
        _human(row)
        need(row.get('connection_identity') in CONNECTIONS and row.get('notes', '').strip(),
             'connection identity requires explicit choice and reason; uncertainty is allowed')
    return {'status': 'valid_human_format_not_independent_scoring', 'saved_label_count': len(labels),
            'saved_connection_opinion_count': len(opinions), 'pending_target_count': len(tasks)-len(labels),
            'independent_scoring_enabled': False, 'full_lifetime_verified': False,
            'formal_reference_acceptance_granted': False, 'event_graph_modified': False}


def _readme(run_id, counts):
    return ('# P4-02 新窗口定向判读\n\n双击本目录 review.html 即可离线使用；保留整个目录及 data.js。\n\n'
            f'空间9组、时间5组，共{counts["group_count"]}组、{counts["target_task_count"]}条实际新事件意见。'
            '原38条人工意见只读；空间与时间修订分开展示，不拼成完整生命周期。\n\n'
            '先选组，拖动同一UTC时间查看各面板；点击格点查看同一坐标曲线。'
            '域外和缺时次留空，不把附近格点或最近时刻代入。选择目标事件及候选台风，'
            '查看同刻覆盖比例和连续有向分支见证。MUIFA分裂的两个子事件分别填写；'
            '物理身份另选“同一过程/不同过程/不能确定”，不要求凭规则阈值猜测。\n\n'
            '四项意见均由实际核对人填写；修改或资料不足时注明时次/格点/分支及理由。'
            '填写姓名后明确保存，再导出 p4-targeted-human-reference-*.json，将文件路径发给助手。'
            '旧两轮JSON不能导入本页。格式通过不等于独立真值、完整事件参考或独立得分。\n\n'
            f'本页版本：{run_id}\n').encode('utf-8')


def build_release(*, root=ROOT, spatial_manifest=SPATIAL, temporal_manifest=TEMPORAL, output_root=OUTPUT):
    root = Path(root).resolve()
    from src.member_d.spatial_boundary_evidence_v1 import verify_release as verify_spatial
    from src.member_d.boundary_evidence_v1 import BoundaryEvidenceData
    from src.member_d.targeted_review_data_v1 import build_data
    spatial = ref(root, spatial_manifest); temporal = ref(root, temporal_manifest)
    verify_spatial(check(root, spatial), root=root)
    BoundaryEvidenceData(check(root, temporal)).assert_sources(root)
    data = build_data(root, check(root, spatial), check(root, temporal))
    counts = validate_data(data)
    for source in data['source_refs']:
        check(root, source)
    codes = {name: inside(root, name).read_bytes() for name in CODE}
    serialized = json_bytes(data)
    identity = {'schema_version': SCHEMA, 'spatial_manifest_ref': spatial, 'temporal_manifest_ref': temporal,
                'data_sha256': hashlib.sha256(serialized).hexdigest(),
                'code_sha256': {name: hashlib.sha256(value).hexdigest() for name, value in sorted(codes.items())},
                'policy': 'new_observed_windows_only_old38_readonly_no_scoring_no_active_pointer'}
    run_id = canonical_id(identity)
    template = codes['src/member_d/p4_targeted_review.html'].decode('utf-8')
    need(template.count('__TARGETED_META__') == 1, 'review template requires one metadata slot')
    meta = {'run_id': run_id, 'schema_version': SCHEMA, **counts}
    payloads = {'data.json': serialized, 'data.js': ('window.P4_TARGETED_DATA='+safe_json(data)+';\n').encode('utf-8'),
        'review.html': template.replace('__TARGETED_META__', safe_json(meta)).encode('utf-8'),
        'p4_targeted_review.js': codes['src/member_d/p4_targeted_review.js'], 'README.md': _readme(run_id, counts),
        'receipt.json': json_bytes({'schema_version': SCHEMA, 'run_id': run_id, **counts,
            'all_new_human_labels_blank': True, 'old_human_labels_transferred': False,
            'time_and_space_extensions_combined': False, 'independent_scoring_enabled': False,
            'full_lifetime_verified': False, 'active_pointer_modified': False})}
    payloads.update({'implementation/'+name: value for name, value in codes.items()})
    manifest = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id, 'identity': identity,
                'files': {name: hashlib.sha256(value).hexdigest() for name, value in sorted(payloads.items())}}
    releases = inside(root, output_root); releases.mkdir(parents=True, exist_ok=True)
    final = releases/run_id
    if not final.exists():
        with tempfile.TemporaryDirectory(prefix='.building-', dir=releases) as temporary:
            folder = Path(temporary)/'release'; folder.mkdir()
            for name, value in payloads.items():
                target = inside(folder, name); target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(value)
            (folder/'manifest.json').write_bytes(json_bytes(manifest))
            verify_release(folder/'manifest.json', root=root)
            folder.rename(final)
    verification = verify_release(final/'manifest.json', root=root)
    return {'manifest_ref': ref(root, final/'manifest.json'), 'review_path': str(final/'review.html'), 'verification': verification}


def verify_release(entry, *, root=ROOT):
    root = Path(root).resolve(); manifest_path = inside(root, entry); folder = manifest_path.parent
    manifest = read(manifest_path); identity = manifest['identity']
    need(manifest.get('schema_version') == SCHEMA and manifest.get('status') == 'complete' and
         manifest['run_id'] == canonical_id(identity), 'targeted review identity differs')
    required = {'review.html', 'data.js', 'data.json', 'p4_targeted_review.js', 'receipt.json', 'README.md'}
    need(required.issubset(manifest['files']) and
         {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()} == set(manifest['files'])|{'manifest.json'},
         'missing or unlisted targeted review payload')
    for name, checksum in manifest['files'].items():
        payload_path = inside(folder, name)
        need(matches_frozen_manifest_sha256(payload_path, checksum, digest(payload_path), root=root),
             'targeted review payload changed: '+name)
    for name, checksum in identity['code_sha256'].items():
        need(manifest['files'].get('implementation/'+name) == checksum, 'archived review implementation differs')
    need(manifest['files']['data.json'] == identity['data_sha256'], 'targeted evidence data identity differs')
    data = read(folder/'data.json'); counts = validate_data(data)
    need(data['parent_manifest_refs'] == {'spatial': identity['spatial_manifest_ref'],
         'temporal': identity['temporal_manifest_ref']}, 'review data belongs to different frozen parents')
    for source in [*data['source_refs'], identity['spatial_manifest_ref'], identity['temporal_manifest_ref']]:
        if source['path'].startswith(('src/', 'scripts/')):
            need(identity['code_sha256'].get(source['path']) == source['sha256'], 'source implementation is not archived')
        else:
            check(root, source)
    meta = {'run_id': manifest['run_id'], 'schema_version': SCHEMA, **counts}
    template = (folder/'implementation/src/member_d/p4_targeted_review.html').read_bytes().decode('utf-8')
    need((folder/'review.html').read_bytes() == template.replace('__TARGETED_META__', safe_json(meta)).encode('utf-8') and
         (folder/'data.js').read_bytes() == ('window.P4_TARGETED_DATA='+safe_json(data)+';\n').encode('utf-8') and
         manifest['files']['p4_targeted_review.js'] == identity['code_sha256']['src/member_d/p4_targeted_review.js'],
         'rendered review page or script differs from archived inputs')
    receipt = read(folder/'receipt.json')
    need(all(receipt.get(k) is False for k in ('old_human_labels_transferred', 'time_and_space_extensions_combined',
         'independent_scoring_enabled', 'full_lifetime_verified', 'active_pointer_modified')) and
         receipt.get('all_new_human_labels_blank') is True and all(receipt.get(k) == v for k, v in counts.items()),
         'review receipt grants unsupported scope')
    return {'status': 'passed', 'run_id': manifest['run_id'], **counts,
            'independent_scoring_enabled': False, 'active_pointer_modified': False}


def import_human_export(entry, export_path, *, root=ROOT, output_root=IMPORT_OUTPUT):
    root = Path(root).resolve(); verify_release(entry, root=root)
    parent = inside(root, entry); manifest = read(parent)
    raw = Path(export_path).read_bytes()
    incoming = json.loads(raw.decode('utf-8'))
    validation = validate_export(read(parent.parent/'data.json'), incoming, manifest['run_id'])
    identity = {'schema_version': 'p4-targeted-human-import-v1.0', 'workbench_manifest_ref': ref(root, parent),
                'human_export_sha256': hashlib.sha256(raw).hexdigest()}
    run_id = canonical_id(identity); folder = inside(root, output_root)/run_id
    payloads = {'source_export.json': raw, 'validation.json': json_bytes(validation),
                'workbench_manifest.json': parent.read_bytes()}
    result = {'schema_version': identity['schema_version'], 'run_id': run_id, 'status': 'complete',
              'identity': identity, 'files': {name: hashlib.sha256(value).hexdigest() for name, value in payloads.items()}}
    payloads['manifest.json'] = json_bytes(result)
    if folder.exists():
        need({p.name for p in folder.iterdir()} == set(payloads) and
             all((folder/name).read_bytes() == value for name, value in payloads.items()),
             'immutable human import already differs')
    else:
        folder.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.building-', dir=folder.parent) as temporary:
            stage = Path(temporary)/'release'; stage.mkdir()
            for name, value in payloads.items(): (stage/name).write_bytes(value)
            stage.rename(folder)
    return {'manifest_ref': ref(root, folder/'manifest.json'), 'validation': validation,
            'active_pointer_modified': False, 'old_human_labels_modified': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', action='store_true')
    parser.add_argument('--verify')
    parser.add_argument('--human-export')
    args = parser.parse_args()
    if args.human_export:
        if not args.verify: parser.error('--human-export requires explicit --verify workbench manifest')
        result = import_human_export(args.verify, args.human_export)
    elif args.verify:
        result = verify_release(args.verify)
    elif args.build:
        result = build_release()
    else:
        parser.error('choose --build or --verify; human imports also require --human-export')
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
