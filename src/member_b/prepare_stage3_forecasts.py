"""发布第2步适配输入快照；仅更新 step2/latest，不发布事件或跨轮结果。"""
import argparse
import hashlib
import importlib.metadata
import json
import platform
from pathlib import Path
import uuid

import xarray as xr

from .forecast_adapter import (ROOT, CONTRACT_PATH, ADAPTER_VERSION, checked_path,
                               load_forecast_cycle, read_json, require)
from .threshold_modes import sha256

OUTPUT = ROOT / 'outputs/member_B_stage3/step2'


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def identity():
    c = read_json(ROOT / CONTRACT_PATH)
    code = ['src/member_b/forecast_adapter.py', 'src/member_b/prepare_stage3_forecasts.py',
            'src/member_b/threshold_modes.py']
    return {'adapter_version': ADAPTER_VERSION,
            'contract_ref': {'path': CONTRACT_PATH, 'sha256': sha256(ROOT / CONTRACT_PATH)},
            'input_package_ref': c['input_package'], 'baseline_refs': c['baseline_references'],
            'selected_cycle_ids': c['selected_cycle_ids'],
            'code_refs': [{'path': p, 'sha256': sha256(ROOT / p)} for p in code],
            'environment': {'python': platform.python_version(), **{
                name: importlib.metadata.version(name) for name in ('numpy', 'pandas', 'xarray', 'h5netcdf', 'h5py')}}}


def verify_release(folder, expected_identity=None):
    """核对产物哈希、身份、来源，并重读源数据逐变量核验序列化输出。"""
    folder = Path(folder)
    manifest = read_json(folder / 'manifest.json')
    require(manifest['status'] == 'complete' and manifest['scope'] == 'step2_adapted_inputs_only', '不是完整适配结果')
    if expected_identity is not None:
        require(manifest['identity'] == expected_identity, '版本身份不一致')
    expected_id = hashlib.sha256(json.dumps(manifest['identity'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    require(manifest['run_id'] == expected_id, 'run_id 不一致')
    expected_files = {f'{cycle}/{name}' for cycle in manifest['identity']['selected_cycle_ids']
                      for name in ('adapted_forecast.nc', 'metadata.json')}
    require(set(manifest['files']) == expected_files, '产物清单缺失或多出未知文件')
    for name, digest in manifest['files'].items():
        path = (folder / name).resolve()
        require(path.is_relative_to(folder.resolve()) and sha256(path) == digest, f'产物哈希不符: {name}')
    for ref in [manifest['identity']['contract_ref'], *manifest['identity']['code_refs']]:
        checked_path(ref)
    for cycle in manifest['identity']['selected_cycle_ids']:
        expected, metadata = load_forecast_cycle(cycle)
        with xr.open_dataset(folder / cycle / 'adapted_forecast.nc', engine='h5netcdf') as actual:
            xr.testing.assert_equal(actual.load(), expected)
        saved = read_json(folder / cycle / 'metadata.json')
        require(saved == {**metadata, 'adapter_run_id': manifest['run_id']}, '元数据不一致')
    return manifest


def publish(output=OUTPUT):
    output = Path(output)
    key = identity()
    run_id = hashlib.sha256(json.dumps(key, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    release = output / 'releases' / run_id
    if release.exists():
        manifest = verify_release(release, key)
    else:
        pending = output / f'.pending-{run_id}-{uuid.uuid4().hex}'
        pending.mkdir(parents=True)
        try:
            files = {}
            summary = []
            for cycle in key['selected_cycle_ids']:
                ds, metadata = load_forecast_cycle(cycle)
                folder = pending / cycle
                folder.mkdir()
                # 清除源文件压缩/分块编码，避免更换主维度后携带旧编码。
                for name in ds.variables:
                    ds[name].encoding = {}
                ds.to_netcdf(folder / 'adapted_forecast.nc', engine='h5netcdf')
                write_json(folder / 'metadata.json', {**metadata, 'adapter_run_id': run_id})
                for name in ('adapted_forecast.nc', 'metadata.json'):
                    files[f'{cycle}/{name}'] = sha256(folder / name)
                summary.append({'cycle_id': cycle, 'samples': len(metadata['coverage_by_time']),
                                'statuses': sorted(set(r['analysis_status'] for r in metadata['coverage_by_time'])),
                                'analysis_valid_cells': sorted(set(r['analysis_valid_cells'] for r in metadata['coverage_by_time']))})
            manifest = {'status': 'complete', 'scope': 'step2_adapted_inputs_only',
                        'run_id': run_id, 'identity': key, 'files': files, 'cycles': summary,
                        'event_identification_performed': False}
            write_json(pending / 'manifest.json', manifest)
            verify_release(pending, key)
            release.parent.mkdir(parents=True, exist_ok=True)
            pending.rename(release)
        except Exception as exc:
            if pending.exists():
                write_json(pending / 'failure.json', {'status': 'failed', 'error': str(exc)})
            raise
    # 完整验证和落盘以后才原子替换本步骤指针。
    temp = output / f'.latest-{uuid.uuid4().hex}.json'
    write_json(temp, {'status': 'complete', 'scope': 'step2_adapted_inputs_only', 'run_id': run_id,
                     'manifest_path': f'releases/{run_id}/manifest.json',
                     'manifest_sha256': sha256(release / 'manifest.json')})
    temp.replace(output / 'latest.json')
    return release, manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify-only', type=Path, help='核验指定适配发布目录，不写文件')
    args = parser.parse_args()
    if args.verify_only:
        manifest = verify_release(args.verify_only)
        print(json.dumps({'status': 'passed', 'run_id': manifest['run_id'], 'cycles': manifest['cycles']}, ensure_ascii=False))
    else:
        path, manifest = publish()
        print(json.dumps({'status': 'complete', 'release': str(path), 'cycles': manifest['cycles']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
