"""第一步只读接收核验：核对冻结包和展示定位，不执行 B 算法或 C 页面。"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path

from src.member_b.stage3_handoff_reader import Handoff, digest

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / 'config/member_c_stage3_display_contract_v1.json'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def select(value, pointer):
    """契约定位语法：JSON Pointer 加 * 数组通配符；不是证据中的标准 Pointer。"""
    nodes = [value]
    if not pointer:
        return nodes
    require(pointer.startswith('/'), '定位必须为空或以 / 开头')
    for token in pointer[1:].split('/'):
        token = token.replace('~1', '/').replace('~0', '~')
        following = []
        for node in nodes:
            if token == '*':
                require(isinstance(node, list), '通配符仅用于数组')
                following.extend(node)
            else:
                following.append(node[int(token)] if isinstance(node, list) else node[token])
        nodes = following
    return nodes


def verify(contract_path=CONTRACT):
    import xarray as xr

    contract = json.loads(Path(contract_path).read_text(encoding='utf-8'))
    source = contract['source']
    pointer_path = ROOT / source['entry']
    pointer = json.loads(pointer_path.read_text(encoding='utf-8'))
    require(pointer['run_id'] == source['run_id'], '发布版本已变化，须重新评审契约')
    require(pointer['manifest_sha256'] == source['manifest_sha256'], '冻结 manifest 哈希不符')
    bundle = Handoff(pointer_path)  # B 读取器核验全部文件和索引身份。
    require(bundle.manifest['schema_version'] == source['schema_version'], '上游 schema 不符')
    cycles = [r['cycle_id'] for r in bundle.entry('events/cycle_catalog.json')]
    require(cycles == source['cycles'], '循环顺序或成员变化')
    require(set(bundle.index['sections']) == {'events', 'matching', 'revisions', 'point', 'area'}, '交付分区变化')
    cache = {}

    def document(key):
        if key not in cache:
            cache[key] = bundle.entry(key)
        return cache[key]

    def expand(entry):
        return [entry.format(cycle=c) for c in cycles] if '{cycle}' in entry else [entry]

    fields = []
    for binding in contract['bindings']:
        count = 0
        types = Counter()
        for key in expand(binding['entry']):
            values = select(document(key), binding['pointer'])
            require(values, '当前冻结包定位无记录: ' + binding['id'])
            require(binding.get('nullable', False) or all(v is not None for v in values), '未约定空值: ' + binding['id'])
            count += len(values)
            types.update(type(v).__name__ for v in values)
        fields.append({'id': binding['id'], 'entry': binding['entry'], 'pointer': binding['pointer'],
                       'matched_values': count, 'observed_types': dict(types)})

    netcdf = []
    for binding in contract['netcdf_bindings']:
        for key in expand(binding['entry']):
            with xr.open_dataset(bundle.path(bundle.index['entries'][key]['path']), engine='h5netcdf') as ds:
                require(dict(ds.sizes) == binding['dimensions'], 'NetCDF 维度变化: ' + key)
                require(set(binding['variables']) <= set(ds.variables), 'NetCDF 缺变量: ' + key)
                netcdf.append({'entry': key, 'dimensions': dict(ds.sizes), 'variables': list(ds.variables)})
    geometry_count = 0
    for binding in contract['geometry_bindings']:
        for key in expand(binding['entry']):
            geo = document(key)
            require(geo['type'] == 'FeatureCollection', '事件几何类型错误')
            for feature in geo['features']:
                require(set(binding['required_properties']) <= set(feature['properties']), '几何身份字段缺失')
                geometry_count += 1

    # 每个 JSON 证据指针都重新解析；外部原始档案仅记录，不越过包边界读取。
    evidence_counts = Counter()
    def walk(value, owner):
        if isinstance(value, dict):
            locator = value.get('field_or_json_pointer')
            if isinstance(value.get('path'), str) and isinstance(locator, str) and locator.startswith('/'):
                result = bundle.evidence(value, owner)
                evidence_counts[result['status']] += 1
            for child in value.values():
                walk(child, owner)
        elif isinstance(value, list):
            for child in value:
                walk(child, owner)
    for key, ref in bundle.index['entries'].items():
        if key.endswith('.json'):
            walk(document(key), ref['path'])

    events = [e for c in cycles for e in document(f'events/cycles/{c}/events.json')]
    mapping = document('matching/family_mapping.json')
    require({e['event_version_id'] for e in events} == {m['event_version_id'] for m in mapping['members']}, '事件映射身份不一致')
    associations = [e['association_status'] for e in events]
    require(associations == ['unknown', 'unknown', 'unknown', 'associated'], '冻结案例关联状态变化')
    fixed = document('revisions/fixed_window_trends.json')[0]
    require(fixed['window']['sample_count'] == 19 and fixed['window']['sampled_span_hours'] == 54, '固定窗口变化')
    require(fixed['rolling_three_cycle_stability'][-1]['assessment']['status'] == 'not_stable', '稳定性案例变化')
    snapshots = {}
    for section in ('point', 'area'):
        rows = document(f'{section}/{section}_windows.json')
        shared = [r for r in rows if r['scope'] != 'full_forecast_horizon']
        require(len(shared) == 4 and [r['cycle_id'] for r in shared] == cycles, '共同任务窗口行不完整')
        hours = [r['hours_by_state']['triggered'] for r in shared]
        require(hours == ([0, 0, 0, 0] if section == 'point' else [54, 51, 54, 54]), '影响时窗快照变化')
        require(all(r['estimated_duration_hours'] == 54 for r in shared), '共同任务时长变化')
        require(all(r['estimated_duration_hours'] == 72 for r in rows if r['scope'] == 'full_forecast_horizon'), '全轮任务时长变化')
        snapshots[section] = {'common_scope': shared[0]['scope'], 'triggered_hours': hours}

    # 只记录当前页面源文件的哈希；后续步骤可以有意升级页面。
    history = {str(p.relative_to(ROOT)).replace('\\', '/'): digest(p)
               for p in sorted((ROOT / 'src/member_c').glob('*.py')) if p.name != Path(__file__).name}
    return {
        'status': 'passed', 'verified_at_utc': datetime.now(timezone.utc).isoformat(),
        'scope': 'C_step1_read_only_receipt_and_display_contract; no_numerical_recalculation',
        'contract_sha256': digest(contract_path), 'handoff_run_id': bundle.manifest['run_id'],
        'manifest_sha256': source['manifest_sha256'], 'bundle_files_verified': len(bundle.files),
        'indexed_entries': len(bundle.index['entries']), 'binding_count': len(fields),
        'bindings': fields, 'netcdf': netcdf, 'geometry_features': geometry_count,
        'json_pointer_evidence': dict(evidence_counts), 'cycle_ids': cycles,
        'event_versions': len(events), 'families': len(mapping['families']), 'associations': associations,
        'task_windows': snapshots, 'historical_source_hashes': history,
        'capability_gaps': contract['capability_gaps'],
        'not_verified': ['B_scientific_correctness', 'external_raw_archives', 'browser_UI', 'future_C_reader_or_review_store']
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='显式指定才写核验报告；默认只读打印')
    args = parser.parse_args()
    report = verify()
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: report[k] for k in ['status', 'bundle_files_verified', 'binding_count', 'geometry_features', 'json_pointer_evidence', 'task_windows']}, ensure_ascii=False))
