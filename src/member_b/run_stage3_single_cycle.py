"""成员 B 第3步单轮入口：固定首轮、完整来源引用、独立核验后发布。"""
import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import uuid

import pandas as pd
import xarray as xr

from .forecast_adapter import ROOT, checked_path, load_forecast_cycle, read_json, require
from .forecast_events import identify, select_track, ALGORITHM_VERSION
from .verify_forecast_events import verify_result
from .threshold_modes import sha256
from .prepare_stage3_forecasts import write_json

CONFIG = 'config/member_b_stage3_single_cycle_v1.json'
OUTPUT = ROOT / 'outputs/member_B_stage3/step3'
JSON_TABLES = ('events', 'nodes', 'edges', 'timeseries', 'review_queue', 'track_alignment', 'summary')


def load_inputs():
    config = read_json(ROOT / CONFIG)
    require(config['version'] == '1.0.0' and config['cycle_id'] == '2026092606', '第3步只运行固定首轮')
    contract = read_json(checked_path(config['contract_ref']))
    adapter_path = checked_path(config['adapter_manifest_ref'])
    manifest = read_json(adapter_path)
    require(manifest['status'] == 'complete' and manifest['scope'] == 'step2_adapted_inputs_only', '第2步输入未完成')
    cycle = config['cycle_id']
    source_refs = [config['contract_ref'], config['adapter_manifest_ref']]
    for name in ('adapted_forecast.nc', 'metadata.json'):
        relative = f'{cycle}/{name}'
        ref = {'path': (adapter_path.parent / relative).relative_to(ROOT).as_posix(), 'sha256': manifest['files'][relative]}
        checked_path(ref)
        source_refs.append(ref)
    with xr.open_dataset(adapter_path.parent / cycle / 'adapted_forecast.nc', engine='h5netcdf') as opened:
        ds = opened.load()
    original, metadata = load_forecast_cycle(cycle)
    xr.testing.assert_equal(ds, original)
    saved = read_json(adapter_path.parent / cycle / 'metadata.json')
    require(saved == {**metadata, 'adapter_run_id': manifest['run_id']}, '适配元数据不一致')
    record = metadata['input_record']
    package_path = checked_path(contract['input_package'])
    package = read_json(package_path)
    point_name = 'operational_track_points.json'
    ref = {'path': (package_path.parent / point_name).relative_to(ROOT).as_posix(), 'sha256': package['files'][point_name]['sha256']}
    points = read_json(checked_path(ref))
    source_refs.append(ref)
    for p in points:
        if p['bulletin_id'] == record['track_bulletin_id']:
            ref = {'path': p['source_path'], 'sha256': p['source_sha256']}
            checked_path(ref)
            if ref not in source_refs:
                source_refs.append(ref)
    source_refs.extend(ref for ref in metadata['source_refs'] if ref not in source_refs)
    code = ['forecast_events.py', 'verify_forecast_events.py', 'run_stage3_single_cycle.py',
            'identify_events.py', 'event_geojson.py', 'forecast_adapter.py', 'threshold_modes.py', 'prepare_stage3_forecasts.py']
    identity = {'algorithm_version': ALGORITHM_VERSION, 'cycle_id': cycle,
                'configuration_ref': {'path': CONFIG, 'sha256': sha256(ROOT / CONFIG)},
                'source_refs': source_refs,
                'code_refs': [{'path': 'src/member_b/' + name, 'sha256': sha256(ROOT / 'src/member_b' / name)} for name in code],
                'environment': {'python': platform.python_version(), **{name: importlib.metadata.version(name) for name in ('numpy', 'pandas', 'xarray', 'h5netcdf', 'h5py', 'shapely', 'scipy')}}}
    return ds, metadata, contract, points, identity


def identity_id(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def verify_release(folder):
    folder = Path(folder)
    manifest = read_json(folder / 'manifest.json')
    require(manifest['status'] == 'complete' and manifest['scope'] == 'step3_single_cycle_events', '非完整单轮结果')
    require(identity_id(manifest['identity']) == manifest['run_id'], '运行身份不符')
    expected = {name + '.json' for name in JSON_TABLES} | {'objects.geojson', 'event_masks.nc', 'validation.json', 'event_summary.csv', 'input_context.json'}
    require(set(manifest['files']) == expected, '产物清单不完整')
    for name, digest in manifest['files'].items():
        require(sha256(folder / name) == digest, f'产物哈希不符: {name}')
    ds, metadata, contract, points, identity = load_inputs()
    require(identity == manifest['identity'], '实现或输入版本已变化')
    result = {name: read_json(folder / (name + '.json')) for name in JSON_TABLES}
    result['geojson'] = read_json(folder / 'objects.geojson')
    expected_track = select_track(points, metadata['input_record'], ds.valid_time.values)
    require(expected_track == result['track_alignment']['rows'], '路径对齐证据错误')
    with xr.open_dataset(folder / 'event_masks.nc', engine='h5netcdf') as masks:
        verification = verify_result(ds, masks.load(), result, contract)
    require(verification == read_json(folder / 'validation.json'), '核查记录不一致')
    for ref in identity['source_refs'] + identity['code_refs'] + [identity['configuration_ref']]:
        checked_path(ref)
    return manifest, result, verification


def publish(output=OUTPUT):
    ds, metadata, contract, points, identity = load_inputs()
    run_id = identity_id(identity)
    output = Path(output)
    release = output / 'releases' / run_id
    if release.exists():
        result = verify_release(release)[1]
        update_pointer(output, release, identity, run_id)
        return release, result
    pending = output / f'.pending-{run_id}-{uuid.uuid4().hex}'
    pending.mkdir(parents=True)
    try:
        result = identify(ds, contract, metadata['input_record'], points, run_id)
        verification = verify_result(ds, result['masks'], result, contract)
        for name in JSON_TABLES:
            write_json(pending / (name + '.json'), result[name])
        write_json(pending / 'objects.geojson', result['geojson'])
        write_json(pending / 'validation.json', verification)
        write_json(pending / 'input_context.json', metadata)
        masks = result['masks']
        for name in masks.variables:
            masks[name].encoding = {}
        masks.to_netcdf(pending / 'event_masks.nc', engine='h5netcdf')
        columns = ['event_version_id', 'local_event_id', 'start_utc', 'end_utc', 'sampled_span_hours',
                   'wind_peak_ms', 'wave_peak_m', 'maximum_instant_area_km2', 'association_status',
                   'rule_version', 'algorithm_version', 'schema_version', 'run_id', 'cycle_id']
        pd.DataFrame([{**e, 'wind_peak_ms': e['wind_peak']['value'], 'wave_peak_m': e['wave_peak']['value']} for e in result['events']],
                     columns=columns).to_csv(pending / 'event_summary.csv', index=False, encoding='utf-8-sig')
        files = {p.name: sha256(p) for p in sorted(pending.iterdir()) if p.is_file()}
        write_json(pending / 'manifest.json', {'status': 'complete', 'scope': 'step3_single_cycle_events',
                                              'run_id': run_id, 'identity': identity, 'files': files,
                                              'summary': result['summary']})
        verify_release(pending)
        release.parent.mkdir(parents=True, exist_ok=True)
        pending.rename(release)
    except Exception as exc:
        if pending.exists():
            write_json(pending / 'failure.json', {'status': 'failed', 'error': str(exc)})
        raise
    update_pointer(output, release, identity, run_id)
    return release, result


def update_pointer(output, release, identity, run_id):
    temp = output / f'.latest-{uuid.uuid4().hex}.json'
    write_json(temp, {'status': 'complete', 'scope': 'step3_single_cycle_events', 'cycle_id': identity['cycle_id'],
                     'run_id': run_id, 'manifest_path': f'releases/{run_id}/manifest.json', 'manifest_sha256': sha256(release / 'manifest.json')})
    temp.replace(output / 'latest.json')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify-only', type=Path)
    args = parser.parse_args()
    if args.verify_only:
        _, result, checks = verify_release(args.verify_only)
        print(json.dumps({'status': 'passed', 'summary': result['summary'], 'checks': checks}, ensure_ascii=False))
    else:
        path, result = publish()
        print(json.dumps({'release': str(path), 'summary': result['summary'], 'events': result['events']}, ensure_ascii=True))


if __name__ == '__main__':
    main()
