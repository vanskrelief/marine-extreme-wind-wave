"""冻结 P4-00 代码、检查记录与数据版本索引；原始资料和发布数据保留在根目录。"""
from datetime import datetime, timezone
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def files():
    for folder in ('src', 'scripts', 'tests', 'config', 'assets/map', 'docs'):
        for path in sorted((ROOT / folder).rglob('*')):
            if (path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc'
                    and 'automatic_forecasts_inputs' not in path.parts):
                if (path.name.lower() in {'.env', '.cdsapirc', 'secrets.toml', 'id_rsa', 'id_ed25519'}
                        or path.name.lower().startswith('.env.') or path.suffix.lower() in {'.pem', '.key', '.p12', '.pfx'}):
                    raise ValueError('Credential-like file must not enter baseline: ' + str(path))
                if path == ROOT / 'config/forecast_active_source.json':
                    continue
                yield path
    requirements = [*ROOT.glob('requirements*.txt'), *(ROOT/'requirements/legacy').glob('*.txt')]
    for path in sorted(requirements):
        yield path
    for name in ('README.md', 'run_project.bat', 'share_path_map.json', '.streamlit/config.toml', '.python-version'):
        yield ROOT / name
    for name in ('merge_record.json', 'migration_receipt.json', 'data_trace_agent.json',
                 'runtime_check.json', 'validation_receipt.json'):
        path = ROOT / 'outputs/p4_00_audit' / name
        if not path.is_file():
            raise ValueError('Required P4-00 evidence missing: ' + name)
        yield path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    dest = ROOT / 'deliverables/p4_00_baseline_20261021_v1'
    if args.verify:
        manifest = json.loads((dest / 'baseline_manifest.json').read_text(encoding='utf-8'))
        for name, expected in manifest['files'].items():
            if digest(dest / 'project' / name) != expected:
                raise ValueError('Frozen file differs: ' + name)
        print(json.dumps({'status': 'passed', 'frozen_files': len(manifest['files'])}))
        return
    if dest.exists():
        raise ValueError('Frozen baseline already exists; do not overwrite')
    from src.member_c.forecast_reader import load_forecast
    data = load_forecast()
    paths = list(files())
    dest.mkdir(parents=True)
    checksums = {}
    for source in paths:
        name = source.relative_to(ROOT).as_posix()
        target = dest / 'project' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        checksums[name] = digest(target)
    # 数据版本必须指向不可变 manifest，不依赖随后会变化的 active/latest 入口。
    contract_name = data._contract_path.relative_to(ROOT).as_posix()
    target = dest / 'project' / contract_name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(data._contract_path, target)
    checksums[contract_name] = digest(target)
    # 后台可能切换 active；冻结入口只能指向本次已绑定的同一个契约。
    frozen_pointer = dest / 'project/config/forecast_active_source.json'
    frozen_pointer.write_text(json.dumps(dict(status='verified', update_mode='frozen_baseline',
        contract_path=contract_name, contract_sha256=data._contract_hash,
        adoption='pinned P4-00 baseline; use the recorded root data archive'), indent=2) + '\n', encoding='utf-8')
    checksums['config/forecast_active_source.json'] = digest(frozen_pointer)
    history_entry = 'outputs/member_C_stage2_v2/handoff_v2_r02/index.json'
    manifest = dict(schema_version='p4-00-baseline-v1', version='p4-00-20261021-v1',
                    created_utc=datetime.now(timezone.utc).isoformat(), files=checksums,
                    history=dict(entry=history_entry, sha256=digest(ROOT / history_entry)),
                    forecast=dict(run_id=data.run_id,
                                  manifest=data._manifest_path.relative_to(ROOT).as_posix(),
                                  manifest_sha256=digest(data._manifest_path),
                                  display_contract=contract_name, display_contract_sha256=data._contract_hash),
                    excluded=['raw input data', 'published data payloads', 'credentials',
                              'virtual environments', 'human review database', 'runtime logs'],
                    replay='Use frozen project files with the root data archive, and select the recorded immutable forecast contract explicitly. A standalone portable share is packaged separately.')
    (dest / 'baseline_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'status': 'frozen', 'files': len(checksums), 'directory': str(dest), 'run_id': data.run_id}))


if __name__ == '__main__':
    main()
