"""第4步：四轮事件目录、稳定轮内身份；不进行跨轮匹配。

首轮复用已发布字节和身份。其他轮的身份不包含批次顺序或运行时间。
"""
import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import shutil
import uuid

import pandas as pd
import xarray as xr

from .forecast_adapter import ROOT, checked_path, load_forecast_cycle, read_json, require
from .forecast_events import identify, select_track, ALGORITHM_VERSION
from .verify_forecast_events import verify_result
from .threshold_modes import sha256
from .prepare_stage3_forecasts import write_json
from .run_stage3_single_cycle import JSON_TABLES, verify_release as verify_first

CONFIG = 'config/member_b_stage3_four_cycles_v1.json'
OUTPUT = ROOT / 'outputs/member_B_stage3/step4'
CYCLE_FILES = {n + '.json' for n in JSON_TABLES} | {'objects.geojson', 'event_masks.nc', 'validation.json', 'event_summary.csv', 'input_context.json'}


def usable_track_points(points, record, times):
    """非采样时刻的业务估计定位不进入精确对齐，保留排除审计；绝不转换成实况。"""
    valid = {pd.Timestamp(t).tz_localize('UTC') for t in times}
    kept, excluded = [], []
    for point in points:
        if point['bulletin_id'] != record['track_bulletin_id']:
            continue
        if point['point_kind'] == 'operational_estimated_fix':
            require(pd.Timestamp(point['valid_time_utc']) not in valid, '采样时刻存在未定义的估计定位类型，需明确新规则')
            excluded.append({'point': point, 'reason': 'estimated_fix_outside_exact_forecast_valid_times'})
        else:
            require(point['point_kind'] in ('operational_analysis_fix', 'forecast_center'), '不支持的路径类型')
            kept.append(point)
    return kept, excluded


def content_id(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()


def make_cycle_identity(cycle_id, references, code_refs, environment):
    """引用排序规范化，重复/冲突引用拒绝；时间戳和批次顺序不参与身份。"""
    def normalized(refs):
        by_path = {}
        for ref in refs:
            require(ref['path'] not in by_path or by_path[ref['path']] == ref['sha256'], '同路径引用哈希冲突')
            by_path[ref['path']] = ref['sha256']
        return [{'path': p, 'sha256': h} for p, h in sorted(by_path.items())]
    return {'identity_schema': 'forecast-cycle-identity-v1', 'cycle_id': cycle_id,
            'algorithm_version': ALGORITHM_VERSION, 'source_refs': normalized(references),
            'code_refs': normalized(code_refs), 'environment': environment}


def load_inputs():
    config = read_json(ROOT / CONFIG)
    contract = read_json(checked_path(config['contract_ref']))
    require(config['version'] == '1.0.0' and config['scope'] == 'step4_four_cycle_events', '批次配置版本错误')
    require(config['cycle_ids'] == contract['selected_cycle_ids'], '批次必须包含冻结四轮且按起报排序')
    adapter_path = checked_path(config['adapter_manifest_ref'])
    adapter = read_json(adapter_path)
    require(adapter['status'] == 'complete', '适配输入未完成')
    first_path = checked_path(config['preserved_first_cycle_ref'])
    first_manifest, _, _ = verify_first(first_path.parent)
    require(first_manifest['identity']['cycle_id'] == config['cycle_ids'][0], '首轮锚点错误')
    package_path = checked_path(contract['input_package'])
    package = read_json(package_path)
    name = 'operational_track_points.json'
    track_ref = {'path': (package_path.parent / name).relative_to(ROOT).as_posix(), 'sha256': package['files'][name]['sha256']}
    points = read_json(checked_path(track_ref))
    code_files = ['run_stage3_four_cycles.py', 'forecast_events.py', 'verify_forecast_events.py',
                  'identify_events.py', 'event_geojson.py', 'forecast_adapter.py', 'threshold_modes.py',
                  'prepare_stage3_forecasts.py', 'run_stage3_single_cycle.py']
    code = [{'path': 'src/member_b/' + n, 'sha256': sha256(ROOT / 'src/member_b' / n)} for n in code_files]
    environment = {'python': platform.python_version(), **{n: importlib.metadata.version(n) for n in ('numpy', 'pandas', 'xarray', 'h5netcdf', 'h5py', 'shapely', 'scipy')}}
    cycles = []
    for cycle_id in config['cycle_ids']:
        ds, metadata = load_forecast_cycle(cycle_id)
        refs = [config['contract_ref'], config['adapter_manifest_ref'], track_ref, *metadata['source_refs']]
        for filename in ('adapted_forecast.nc', 'metadata.json'):
            relative = f'{cycle_id}/{filename}'
            ref = {'path': (adapter_path.parent / relative).relative_to(ROOT).as_posix(), 'sha256': adapter['files'][relative]}
            checked_path(ref)
            refs.append(ref)
        with xr.open_dataset(adapter_path.parent / cycle_id / 'adapted_forecast.nc', engine='h5netcdf') as saved:
            xr.testing.assert_equal(ds, saved.load())
        require(read_json(adapter_path.parent / cycle_id / 'metadata.json') == {**metadata, 'adapter_run_id': adapter['run_id']}, '适配元数据错误')
        for p in points:
            if p['bulletin_id'] == metadata['input_record']['track_bulletin_id']:
                ref = {'path': p['source_path'], 'sha256': p['source_sha256']}
                checked_path(ref)
                refs.append(ref)
        identity = make_cycle_identity(cycle_id, refs, code, environment)
        preserved = cycle_id == config['cycle_ids'][0]
        if preserved:
            identity, run_id = first_manifest['identity'], first_manifest['run_id']
        else:
            run_id = content_id(identity)
        usable, excluded = usable_track_points(points, metadata['input_record'], ds.valid_time.values)
        cycles.append({'cycle_id': cycle_id, 'run_id': run_id, 'identity': identity,
                       'track_points': usable, 'excluded_track_points': excluded,
                       'preserved': preserved, 'ds': ds, 'metadata': metadata})
    batch_identity = {'version': 'four-cycle-batch-v1',
                      'config_ref': {'path': CONFIG, 'sha256': sha256(ROOT / CONFIG)},
                      'code_refs': code, 'environment': environment,
                      'cycles': [{'cycle_id': c['cycle_id'], 'run_id': c['run_id']} for c in cycles],
                      'first_cycle_ref': config['preserved_first_cycle_ref']}
    return config, contract, points, cycles, batch_identity


def write_cycle(folder, result, cycle):
    folder.mkdir(parents=True)
    for name in JSON_TABLES:
        write_json(folder / (name + '.json'), result[name])
    write_json(folder / 'objects.geojson', result['geojson'])
    write_json(folder / 'input_context.json', cycle['metadata'])
    write_json(folder / 'validation.json', result['validation'])
    for name in result['masks'].variables:
        result['masks'][name].encoding = {}
    result['masks'].to_netcdf(folder / 'event_masks.nc', engine='h5netcdf')
    columns = ['event_version_id', 'local_event_id', 'start_utc', 'end_utc', 'sampled_span_hours', 'wind_peak_ms',
               'wave_peak_m', 'maximum_instant_area_km2', 'association_status', 'rule_version', 'algorithm_version',
               'schema_version', 'run_id', 'cycle_id']
    pd.DataFrame([{**e, 'wind_peak_ms': e['wind_peak']['value'], 'wave_peak_m': e['wave_peak']['value']} for e in result['events']], columns=columns).to_csv(folder / 'event_summary.csv', index=False, encoding='utf-8-sig')
    write_json(folder / 'manifest.json', {'status': 'complete', 'scope': 'step4_cycle_events', 'run_id': cycle['run_id'],
                                          'identity': cycle['identity'], 'files': {n: sha256(folder / n) for n in sorted(CYCLE_FILES)},
                                          'summary': result['summary']})


def registry_rows(folder, cycles):
    """目录只登记已有事件版本，不借台风编号建立跨轮关系。"""
    rows = []
    for cycle in cycles:
        sub = folder / 'cycles' / cycle['cycle_id']
        for i, event in enumerate(read_json(sub / 'events.json')):
            rows.append({'event_version_id': event['event_version_id'], 'cycle_run_id': cycle['run_id'],
                         'cycle_id': cycle['cycle_id'], 'local_event_id': event['local_event_id'],
                         'event_number': event['event_number'], 'storm_id': event['storm_id'],
                         'candidate_storm_ids': event['candidate_storm_ids'], 'forecast_family_id': None,
                         'family_mapping_version': None, 'matching_status': 'not_performed',
                         'event_ref': {'path': f"cycles/{cycle['cycle_id']}/events.json", 'sha256': sha256(sub / 'events.json'), 'json_pointer': f'/{i}'},
                         'cycle_manifest_ref': {'path': f"cycles/{cycle['cycle_id']}/manifest.json", 'sha256': sha256(sub / 'manifest.json')},
                         'preserved_from_step3': cycle['preserved']})
    return rows


def verify_identity_links(result, masks, cycle):
    events = result['events']
    expected = {}
    for i, event in enumerate(events, 1):
        local_id = f"{cycle['cycle_id']}-C{i:03d}"
        version_id = hashlib.sha256(f"{cycle['run_id']}:{local_id}".encode()).hexdigest()
        require(event['local_event_id'] == local_id and event['event_number'] == i and event['event_version_id'] == version_id, '事件身份生成错误')
        require(event['run_id'] == cycle['run_id'] and event['cycle_id'] == cycle['cycle_id'], '事件混入其他运行')
        require(event['forecast_family_id'] is None and event['cross_cycle_matching_status'] == 'not_performed', '未匹配却赋予跨轮家族')
        expected[local_id] = version_id
    require(len(set(expected.values())) == len(events), '事件版本身份重复')
    for collection in ('nodes', 'timeseries'):
        for row in result[collection]:
            local = row.get('local_event_id')
            require(row['run_id'] == cycle['run_id'] and row['cycle_id'] == cycle['cycle_id'], '表行运行上下文错误')
            if local is not None:
                require(row.get('event_version_id') == expected[local], '对象/时序身份引用错误')
    for feature in result['geojson']['features']:
        row = feature['properties']
        require(feature['id'] == f"{cycle['run_id']}:node-{row['node_id']}", '轮廓ID错误')
        if row.get('local_event_id'):
            require(row.get('event_version_id') == expected[row['local_event_id']], '轮廓事件身份错误')
    require(json.loads(masks.attrs['event_number_mapping']) == {str(e['event_number']): e['event_version_id'] for e in events}, '掩膜映射错误')


def verify_release(folder, loaded=None):
    folder = Path(folder)
    config, contract, points, cycles, batch_identity = loaded or load_inputs()
    manifest = read_json(folder / 'manifest.json')
    require(manifest['status'] == 'complete' and manifest['identity'] == batch_identity, '批次身份不一致')
    require(manifest['scope'] == 'step4_four_cycle_events', '批次用途错误')
    require(manifest['run_id'] == content_id(batch_identity), '批次run_id错误')
    expected_files = {'identity_registry.json', 'cycle_catalog.json', 'track_selection.json'} | {
        f"cycles/{c['cycle_id']}/{n}" for c in cycles for n in CYCLE_FILES | {'manifest.json'}}
    require(set(manifest['files']) == expected_files, '批次文件缺失或混入其他轮')
    for name, digest in manifest['files'].items():
        require(sha256(folder / name) == digest, f'产物被修改: {name}')
    summaries = []
    for cycle in cycles:
        sub = folder / 'cycles' / cycle['cycle_id']
        cm = read_json(sub / 'manifest.json')
        require(cm['status'] == 'complete' and cm['identity'] == cycle['identity'] and cm['run_id'] == cycle['run_id'], '单轮清单身份错误')
        require(set(cm['files']) == CYCLE_FILES, '单轮产物不完整')
        for name, digest in cm['files'].items():
            require(sha256(sub / name) == digest, '单轮文件哈希不符')
        if cycle['preserved']:
            original = checked_path(config['preserved_first_cycle_ref']).parent
            for name in CYCLE_FILES | {'manifest.json'}:
                require(sha256(sub / name) == sha256(original / name), '首轮已发布字节被改写')
        result = {n: read_json(sub / (n + '.json')) for n in JSON_TABLES}
        result['geojson'] = read_json(sub / 'objects.geojson')
        require(result['track_alignment']['rows'] == select_track(cycle['track_points'], cycle['metadata']['input_record'], cycle['ds'].valid_time.values), '本轮路径证据错配')
        require(read_json(sub / 'input_context.json') == cycle['metadata'], '单轮来源上下文错误')
        with xr.open_dataset(sub / 'event_masks.nc', engine='h5netcdf') as masks:
            verification = verify_result(cycle['ds'], masks.load(), result, contract)
            verify_identity_links(result, masks, cycle)
        require(verification == read_json(sub / 'validation.json'), '独立核查结果不一致')
        require(result['summary']['event_count'] == len(result['events']), '事件计数错误')
        summaries.append(result['summary'])
    registry = read_json(folder / 'identity_registry.json')
    require(registry['batch_run_id'] == manifest['run_id'] and registry['schema_version'] == 'forecast-identity-registry-v1', '身份登记版本错误')
    require(registry['events'] == registry_rows(folder, cycles), '身份登记表与源事件不一致')
    ids = [r['event_version_id'] for r in registry['events']]
    require(len(ids) == len(set(ids)), '跨轮事件版本ID冲突')
    require(registry['status'] == 'version_identities_only' and registry['family_mapping_status'] == 'not_performed', '身份登记状态错误')
    require(read_json(folder / 'cycle_catalog.json') == summaries, '循环目录与单轮摘要不一致')
    require(read_json(folder / 'track_selection.json') == {c['cycle_id']: c['excluded_track_points'] for c in cycles}, '路径排除记录不一致')
    # 检验过程中输入或实现发生变化也应拒绝发布。
    checked_path(batch_identity['config_ref'])
    for ref in batch_identity['code_refs']:
        checked_path(ref)
    for cycle in cycles:
        for ref in cycle['identity']['source_refs']:
            checked_path(ref)
    return {'status': 'passed', 'cycle_count': len(cycles), 'event_count': len(ids),
            'event_ids_unique': True, 'first_cycle_bytes_and_ids_preserved': True,
            'identity_links_verified': True, 'independent_cycle_checks': True, 'family_matching_performed': False}


def publish(output=OUTPUT):
    loaded = load_inputs()
    config, contract, points, cycles, batch_identity = loaded
    run_id = content_id(batch_identity)
    output = Path(output).resolve()
    release = output / 'releases' / run_id
    if release.exists():
        verification = verify_release(release, loaded)
    else:
        pending = output / f'.pending-{run_id}-{uuid.uuid4().hex}'
        pending.mkdir(parents=True)
        try:
            summaries = []
            for cycle in cycles:
                sub = pending / 'cycles' / cycle['cycle_id']
                if cycle['preserved']:
                    original = checked_path(config['preserved_first_cycle_ref']).parent
                    sub.mkdir(parents=True)
                    for name in CYCLE_FILES | {'manifest.json'}:
                        shutil.copy2(original / name, sub / name)
                else:
                    result = identify(cycle['ds'], contract, cycle['metadata']['input_record'], cycle['track_points'], cycle['run_id'])
                    result['validation'] = verify_result(cycle['ds'], result['masks'], result, contract)
                    write_cycle(sub, result, cycle)
                summaries.append(read_json(sub / 'summary.json'))
            write_json(pending / 'cycle_catalog.json', summaries)
            write_json(pending / 'track_selection.json', {c['cycle_id']: c['excluded_track_points'] for c in cycles})
            write_json(pending / 'identity_registry.json', {'schema_version': 'forecast-identity-registry-v1',
                       'batch_run_id': run_id, 'status': 'version_identities_only', 'family_mapping_status': 'not_performed',
                       'events': registry_rows(pending, cycles)})
            files = {p.relative_to(pending).as_posix(): sha256(p) for p in sorted(pending.rglob('*')) if p.is_file()}
            write_json(pending / 'manifest.json', {'status': 'complete', 'scope': 'step4_four_cycle_events',
                       'run_id': run_id, 'identity': batch_identity, 'files': files})
            verification = verify_release(pending, loaded)
            release.parent.mkdir(parents=True, exist_ok=True)
            require(pending.resolve().is_relative_to(output) and release.resolve().is_relative_to(output), '发布路径越界')
            pending.rename(release)
        except Exception as exc:
            if pending.exists():
                write_json(pending / 'failure.json', {'status': 'failed', 'error': str(exc)})
            raise
    temp = output / f'.latest-{uuid.uuid4().hex}.json'
    write_json(temp, {'status': 'complete', 'scope': 'step4_four_cycle_events', 'run_id': run_id,
                     'manifest_path': f'releases/{run_id}/manifest.json', 'manifest_sha256': sha256(release / 'manifest.json')})
    temp.replace(output / 'latest.json')
    return release, verification


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify-only', type=Path)
    args = parser.parse_args()
    if args.verify_only:
        print(json.dumps(verify_release(args.verify_only), ensure_ascii=True))
    else:
        release, report = publish()
        print(json.dumps({'release': str(release), **report}, ensure_ascii=True))


if __name__ == '__main__':
    main()
