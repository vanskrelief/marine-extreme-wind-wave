"""P4-02 边界证据独立发布；旧人工意见只适用于原窗口，不授予新参考。"""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile

from src.member_b.stage3_handoff_reader import canonical_id, digest, read_json, safe_path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'p4-boundary-evidence-release-v1.0'
OUTPUT = 'outputs/member_D_p4_02/boundary_revisions/releases'
POINTER = 'config/p4_boundary_evidence_active.json'
PARENTS = ('config/p4_evaluation_active.json', 'config/p4_reference_supplement_active.json',
           'config/p4_reference_resolution_active.json')


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)+'\n').encode('utf-8')


def reference(root, path):
    path = Path(path)
    if not path.is_absolute():
        path = safe_path(root, path.as_posix())
    return {'path': path.resolve().relative_to(root).as_posix(), 'sha256': digest(path)}


def check(root, source):
    path = safe_path(root, source['path'])
    if not path.is_file() or digest(path) != source['sha256']:
        raise ValueError('boundary evidence source changed: '+source['path'])
    return path


def nested_refs(value):
    if isinstance(value, dict):
        if isinstance(value.get('path'), str) and isinstance(value.get('sha256'), str):
            yield {'path': value['path'], 'sha256': value['sha256']}
        elif isinstance(value.get('source_path'), str) and isinstance(value.get('source_sha256'), str):
            yield {'path': value['source_path'], 'sha256': value['source_sha256']}
        elif isinstance(value.get('run_directory'), str) and isinstance(value.get('manifest_sha256'), str):
            yield {'path': value['run_directory']+'/manifest.json', 'sha256': value['manifest_sha256']}
        for child in value.values():
            yield from nested_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from nested_refs(child)


def collect_sources(root, values, direct):
    """运行清单展开实际载荷；生成代码绑定逐字节归档，后续编辑不使旧证据失效。"""
    refs = list(direct)+list(nested_refs(values))
    aliases = {r['sha256']: r for r in refs if '/implementation/' in r['path']}
    found = {}
    for source in refs:
        source = dict(source)
        if source['path'].startswith(('src/', 'scripts/')):
            candidate = source
            if not safe_path(root, source['path']).is_file() or digest(safe_path(root, source['path'])) != source['sha256']:
                candidate = aliases.get(source['sha256'])
                if candidate is None:
                    raise ValueError('missing exact implementation archive: '+source['path'])
            data = check(root, candidate).read_bytes()
            archived = safe_path(root, 'outputs/p4_02_audit/evidence/implementation/'+source['sha256']+'/'+Path(source['path']).name)
            archived.parent.mkdir(parents=True, exist_ok=True)
            if archived.exists() and archived.read_bytes() != data:
                raise ValueError('implementation archive differs')
            if not archived.exists():
                archived.write_bytes(data)
            source = reference(root, archived)
        path = check(root, source)
        previous = found.get(source['path'])
        if previous and previous != source:
            raise ValueError('mixed source versions: '+source['path'])
        found[source['path']] = source
        if path.name == 'manifest.json':
            manifest = read_json(path)
            for name, checksum in manifest.get('artifacts', manifest.get('files', {})).items():
                member = reference(root, safe_path(path.parent, name))
                if member['sha256'] != checksum:
                    raise ValueError('manifest member changed: '+member['path'])
                found[member['path']] = member
    return sorted(found.values(), key=lambda r: r['path'])


def make_review_items(summary, association, reference_catalog):
    prior = {r['catalog_id']: r for r in reference_catalog['records'] if r.get('catalog_id')}
    mappings = {}
    for case in association['cases']:
        result = {r['event_id']: r for r in case['result']['events']}
        for mapping in case['source_event_mapping']:
            for catalog_id in mapping['original_catalog_ids']:
                mappings.setdefault(catalog_id, []).append({
                    'new_event_id': mapping['event_id'], 'source_event_id': mapping['source_event_id'],
                    'source_run_manifest_ref': case['source_run_manifest_ref'],
                    'association': result[mapping['event_id']]})
    rows = []
    for impact in summary['temporal_event_impacts']:
        catalog_id = impact['event_id']
        old = prior[catalog_id]
        matched = mappings.get(catalog_id, [])
        if {r['source_event_id'] for r in matched} != set(impact['matched_extended_event_ids']):
            raise ValueError('new association mapping does not cover temporal impact')
        old_sha = old['raw_latest_human']['reviewed_task_fingerprint']
        evidence = {'catalog_id': catalog_id, 'new_source_refs': impact['new_source_event_refs'],
                    'metrics': impact['after'], 'association': matched,
                    'remaining_flags': impact['remaining_flags']}
        fingerprint = canonical_id(evidence)
        if fingerprint == old_sha:
            raise ValueError('extended evidence must have a new fingerprint')
        rows.append({'review_item_id': 'BND-REF-'+fingerprint[:24],
                     'evidence_fingerprint': fingerprint, 'evidence': evidence,
                     'original_task_id': old['task_id'], 'original_reviewed_fingerprint': old_sha,
                     'original_observed_window': deepcopy(old['observed_window']),
                     'original_raw_latest_human': deepcopy(old['raw_latest_human']),
                     'review_status': 'pending_new_window_reference', 'new_human_label': None,
                     'human_reference_transferred': False, 'independent_scoring_enabled': False,
                     'dependency_metadata': deepcopy(old['dependency_metadata'])})
    if len({r['evidence']['catalog_id'] for r in rows}) != len(rows):
        raise ValueError('duplicate original catalog item')
    return {'schema_version': 'p4-boundary-pending-review-v1.0', 'items': rows,
            'old_human_labels_are_readonly_context': True, 'fillable_workbench_published': False}


def report_for(summary, association, numeric, downloads, catalog):
    expected = {e['catalog_id'] for e in catalog['events'] if e['left_time_censored'] or e['right_time_censored']}
    impacts = summary['temporal_event_impacts']
    if {r['event_id'] for r in impacts} != expected or len(impacts) != len(expected):
        raise ValueError('must cover exactly original time-censored catalog events')
    if any(not r['boundary_influence_verified'] or r['original_footprint_retention_fraction'] != 1 for r in impacts):
        raise ValueError('unverified temporal impact')
    if numeric['status'] != 'passed' or numeric['issues']:
        raise ValueError('independent numeric audit did not pass')
    if len(association['cases']) != summary['completed_case_count']:
        raise ValueError('association does not cover completed boundary cases')
    records = downloads['records']
    priority = [r for r in records if r['purpose'].startswith('temporal_boundary_')]
    spatial = [r for r in records if not r['purpose'].startswith('temporal_boundary_')]
    stats = lambda rows: {'total': len(rows), 'verified': sum(r['status'] == 'verified' for r in rows),
                         'submitted_unverified': sum(bool(r.get('request_id')) and r['status'] != 'verified' for r in rows),
                         'not_submitted': sum(not r.get('request_id') for r in rows)}
    return {'schema_version': SCHEMA, 'temporal_event_impacts': impacts,
            'original_temporally_censored_count': len(expected),
            'temporal_boundary_diagnosed_count': len(impacts),
            'still_time_censored_count': sum(r['still_time_censored'] for r in impacts),
            'still_spatial_boundary_touched_count': sum('spatial_boundary_touched' in r['remaining_flags'] for r in impacts),
            'diagnostic_count_scope': 'original_catalog_event_records_not_independent_processes',
            'download_snapshot_utc': downloads['finished_utc'],
            'priority_downloads': stats(priority), 'spatial_downloads': stats(spatial),
            'spatial_impact_verified': False, 'full_event_reference_available': False,
            'independent_scoring_enabled': False, 'old_catalog_modified': False,
            'human_reference_transferred': False,
            'scope': 'fixed_48h_flagged_side_extension_in_original_domain_with_frozen_rules_and_monthly_P95'}


def markdown_report(report, review):
    lines = ['# P4-02 时间边界核查', '',
        '以下均为原研究域内、冻结识别规则下的时间外扩结果。时刻为 UTC；跨度按末时刻减首时刻计算。', '',
        '| 原源事件 | 原跨度h | 外扩后跨度h | 风峰 m/s（原→新） | 浪峰 m（原→新） | 仍触边 |',
        '|---|---:|---:|---:|---:|---|']
    for row in report['temporal_event_impacts']:
        before = row['before']
        after = row['after']
        spans = ','.join(f"{x['sampled_span_hours']:g}" for x in after)
        wind = ','.join(f"{x['wind_peak']:.3f}" for x in after)
        wave = ','.join(f"{x['wave_peak']:.3f}" for x in after)
        flags = '时间右端、空间' if row['still_time_censored'] else '空间'
        lines.append(f"| {row['source_event_id']} | {before['sampled_span_hours']:g} | {spans} | {before['wind_peak']:.3f} → {wind} | {before['wave_peak']:.3f} → {wave} | {flags} |")
    lines += ['', '全部原事件格点时次保留；原窗物理值、有效性、P95 和核心掩膜精确一致。独立审计另从 cube/mask 复算了峰值、面积和触边标记。', '',
        'DOKSURI 原 C008 的可见末端由 2023-07-31 21Z 延至 2023-08-02 21Z，仍触新窗右端；其完整终点尚未确定。新增八月时段使用冻结的八月 P95。', '',
        '扩窗关联使用新运行的节点与有向边，以及本地年度表中全部时间重叠候选；仍不宣称候选来源完整或建立物理归因。', '']
    for item in review['items']:
        ev = item['evidence']
        supported = sorted({s for r in ev['association'] for s in r['association']['supported_storm_ids']})
        old_id = next(r['source_event_id'] for r in report['temporal_event_impacts'] if r['event_id'] == ev['catalog_id'])
        new_ids = ', '.join(r['source_event_id'] for r in ev['association'])
        lines.append(f"- 原 {old_id} → 新运行 {new_ids}：支持候选 {', '.join(supported) or '未知'}。")
    p, s = report['priority_downloads'], report['spatial_downloads']
    lines += ['', '事件序号只在所属运行内有效。例如新 NANMADOL-C004 映射原 C002，与此前澄清空间靠近的原 C004 是不同对象。', '',
        f"下载快照：{report['download_snapshot_utc']}；时间资料 {p['verified']}/{p['total']} 已验证；空间资料 {s['verified']}/{s['total']} 已验证，{s['submitted_unverified']} 项已提交未验证，{s['not_submitted']} 项尚待提交。", '',
        '5 条扩窗证据均单独保留待复核状态；原 38 条人工记录继续只适用于各自原窗口，没有自动转成扩窗确认。无需重填整轮表；代表性空间补数齐备后，再整理需要判读的新增证据。', '',
        'P4-02 尚未全部验收：空间外扩待资料；DOKSURI 仍时间触边；连接定义候选仍需裁决；独立计分仍关闭。', '',
        '包内 JSON、生成代码、审计和来源清单均受 manifest 哈希约束。三个既有人工参考入口保持不变。', '']
    return '\n'.join(lines).encode('utf-8')


class BoundaryEvidenceData:
    def __init__(self, entry, *, root=ROOT):
        entry = Path(entry).resolve()
        record = read_json(entry)
        if entry.name == 'manifest.json':
            manifest_path = entry
        else:
            if record.get('schema_version') != SCHEMA or record.get('status') != 'complete':
                raise ValueError('invalid boundary pointer')
            manifest_path = check(root, {'path': record['manifest_path'], 'sha256': record['manifest_sha256']})
        self.folder = manifest_path.parent
        self.manifest = read_json(manifest_path)
        m = self.manifest
        if m.get('schema_version') != SCHEMA or m.get('status') != 'complete' or m['run_id'] != canonical_id(m['identity']):
            raise ValueError('invalid boundary identity')
        if entry.name != 'manifest.json' and record['run_id'] != m['run_id']:
            raise ValueError('mixed boundary pointer identity')
        if m['files'] != m['identity']['payload_sha256']:
            raise ValueError('mixed boundary payload identity')
        required = {'sources.json', 'boundary_report.json', 'review_items.json', 'temporal_summary.json',
                    'association.json', 'numeric_audit.json', 'download_status.json', 'README.md'}
        if not required.issubset(m['files']) or 'manifest.json' in m['files']:
            raise ValueError('missing boundary payload')
        actual = {p.relative_to(self.folder).as_posix() for p in self.folder.rglob('*') if p.is_file()}
        if actual != set(m['files'])|{'manifest.json'}:
            raise ValueError('unlisted or missing boundary payload')
        for name, checksum in m['files'].items():
            if digest(safe_path(self.folder, name)) != checksum:
                raise ValueError('boundary payload changed: '+name)

    def json(self, name):
        if name not in self.manifest['files']:
            raise ValueError('unlisted boundary payload')
        path = safe_path(self.folder, name)
        if digest(path) != self.manifest['files'][name]:
            raise ValueError('boundary payload changed')
        return read_json(path)

    def assert_sources(self, root=ROOT):
        for source in self.json('sources.json')['source_refs']:
            check(root, source)
        return self


def publish(root, *, summary_path, association_path, numeric_audit_path, download_snapshot_path):
    import hashlib
    root = Path(root).resolve()
    guard = {name: digest(safe_path(root, name)) for name in PARENTS}
    parent_refs = []
    for name in PARENTS:
        pointer = read_json(safe_path(root, name))
        source = {'path': pointer['manifest_path'], 'sha256': pointer['manifest_sha256']}
        check(root, source)
        parent_refs.append(source)
    resolution = safe_path(root, parent_refs[-1]['path']).parent
    reference_path = resolution/'reference_catalog.json'
    paths = [summary_path, association_path, numeric_audit_path, download_snapshot_path]
    direct = [reference(root, p) for p in paths]+parent_refs+[reference(root, reference_path)]
    summary, association, numeric, downloads = [read_json(check(root, r)) for r in direct[:4]]
    if association['summary_ref'] != direct[0] or numeric['summary_ref'] != direct[0]:
        raise ValueError('mixed boundary summary in numeric/association evidence')
    catalog = read_json(check(root, summary['old_catalog_ref']))
    report = report_for(summary, association, numeric, downloads, catalog)
    review = make_review_items(summary, association, read_json(reference_path))
    sources = collect_sources(root, [summary, association, numeric, downloads], direct)
    payloads = {name: json_bytes(value) for name, value in (
        ('temporal_summary.json', summary), ('association.json', association),
        ('numeric_audit.json', numeric), ('download_status.json', downloads),
        ('boundary_report.json', report), ('review_items.json', review),
        ('sources.json', {'source_refs': sources, 'parent_release_refs': parent_refs}))}
    payloads['README.md'] = markdown_report(report, review)
    for name in ('src/member_d/boundary_evidence_v1.py', 'src/member_b/stage3_handoff_reader.py'):
        payloads['implementation/'+name] = safe_path(root, name).read_bytes()
    identity = {'schema_version': SCHEMA, 'payload_sha256': {
        name: hashlib.sha256(content).hexdigest() for name, content in sorted(payloads.items())}}
    run_id = canonical_id(identity)
    manifest = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id,
                'identity': identity, 'files': identity['payload_sha256']}
    output = safe_path(root, OUTPUT)
    output.mkdir(parents=True, exist_ok=True)
    folder = output/run_id
    if folder.exists():
        BoundaryEvidenceData(folder/'manifest.json', root=root).assert_sources(root)
    else:
        staging = Path(tempfile.mkdtemp(prefix='.building-', dir=output))
        for name, content in payloads.items():
            target = safe_path(staging, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        (staging/'manifest.json').write_bytes(json_bytes(manifest))
        BoundaryEvidenceData(staging/'manifest.json', root=root).assert_sources(root)
        staging.rename(folder)
    if any(digest(safe_path(root, name)) != checksum for name, checksum in guard.items()):
        raise ValueError('existing reference pointers changed during boundary publishing')
    pointer = {'schema_version': SCHEMA, 'status': 'complete', 'run_id': run_id,
               'manifest_path': (folder/'manifest.json').relative_to(root).as_posix(),
               'manifest_sha256': digest(folder/'manifest.json')}
    target = safe_path(root, POINTER)
    temporary = target.with_suffix('.json.tmp')
    temporary.write_bytes(json_bytes(pointer))
    os.replace(temporary, target)
    return pointer


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--summary')
    parser.add_argument('--association')
    parser.add_argument('--numeric-audit')
    parser.add_argument('--download-snapshot')
    parser.add_argument('--verify')
    args = parser.parse_args()
    if args.verify:
        data = BoundaryEvidenceData(args.verify).assert_sources()
        print(json.dumps({'status': 'passed', 'run_id': data.manifest['run_id'],
                          'files': len(data.manifest['files'])}))
    else:
        if not all((args.summary, args.association, args.numeric_audit, args.download_snapshot)):
            parser.error('all four evidence inputs are required')
        print(json.dumps(publish(ROOT, summary_path=args.summary, association_path=args.association,
            numeric_audit_path=args.numeric_audit, download_snapshot_path=args.download_snapshot), ensure_ascii=False))
