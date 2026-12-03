"""从唯一开发根目录创建 P4 分享快照；不读取或改写旧分享目录。

运行位置为项目根目录，例如：
    python scripts/package_p4_share.py --version p4-00-20261021 --zip
每个版本只能创建一次。失败后保留现场，须使用新的版本名重试。
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import zipfile


ROOT = Path(__file__).resolve().parents[1]
HISTORY_INDEX = 'outputs/member_C_stage2_v2/handoff_v2_r02/index.json'
SOURCE_SUFFIXES = {'.py', '.html', '.js', '.css'}
CONFIG_SUFFIXES = {'.json', '.geojson', '.yaml', '.yml'}
ASSET_SUFFIXES = {'.html', '.js', '.css', '.json', '.geojson', '.svg', '.png',
                  '.jpg', '.jpeg', '.webp', '.woff', '.woff2', '.txt'}
REQUIRED_FILES = ('.streamlit/config.toml', 'requirements.txt',
                  'requirements-development.txt', 'run_project.bat',
                  'share_path_map.json', 'scripts/smoke_share.py')
MUTABLE_EXCLUSIONS = ['.venv', 'outputs/member_C_stage3/human_reviews']


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def safe_path(root: Path, name: str) -> Path:
    """所有复制目标和来源引用均限制在各自根目录内，拒绝链接。"""
    if not isinstance(name, str) or '\\' in name or ':' in name:
        raise ValueError(f'invalid relative path: {name}')
    relative = PurePosixPath(name)
    if relative.is_absolute() or '..' in relative.parts or not relative.parts:
        raise ValueError(f'path escapes root: {name}')
    root = root.resolve()
    result = root.joinpath(*relative.parts)
    if not result.resolve().is_relative_to(root):
        raise ValueError(f'path escapes root: {name}')
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f'symlink not allowed: {name}')
    return result


def read_json(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
                    + '\n', encoding='utf-8')


def validate_version(value: str) -> str:
    devices = {'CON', 'PRN', 'AUX', 'NUL',
               *(f'COM{i}' for i in range(1, 10)),
               *(f'LPT{i}' for i in range(1, 10))}
    if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', value)
            or value.endswith('.') or value.split('.')[0].upper() in devices):
        raise argparse.ArgumentTypeError('version must be a safe 1-64 character directory name')
    return value


def copy_file(destination: Path, relative: str, *, expected_hash=None) -> None:
    source = safe_path(ROOT, relative)
    if relative.split('/')[0] not in {'src', 'config', 'assets', '.streamlit',
                                     'data', 'outputs', 'scripts'} and relative not in REQUIRED_FILES:
        raise ValueError(f'unsupported source location: {relative}')
    if not source.is_file():
        raise ValueError(f'required source file missing: {relative}')
    source_hash = digest(source)
    if expected_hash and source_hash != expected_hash:
        raise ValueError(f'source hash mismatch: {relative}')
    target = safe_path(destination, relative)
    if target.exists():
        if not target.is_file() or digest(target) != source_hash:
            raise ValueError(f'conflicting copy target: {relative}')
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    if digest(target) != source_hash:
        raise ValueError(f'source changed during copy: {relative}')


def copy_tree(destination: Path, relative: str, suffixes=None, *, exclude=()) -> None:
    source = safe_path(ROOT, relative)
    if not source.is_dir():
        raise ValueError(f'required source directory missing: {relative}')
    for path in sorted(source.rglob('*')):
        if '__pycache__' in path.parts:
            continue
        if path.is_symlink():
            raise ValueError(f'symlink not allowed: {path.relative_to(ROOT)}')
        name = path.relative_to(ROOT).as_posix()
        if name not in exclude and path.is_file() and (suffixes is None or path.suffix.lower() in suffixes):
            copy_file(destination, name)


# 随新包生成的检查器只从所在目录读取，迁移后无需开发机绝对路径。
CHECK_SHARE = '''"""分享快照完整性检查；--runtime 额外验证历史与预报页面数据。"""
from pathlib import Path
import hashlib
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True


def digest(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def main():
    from src.member_b.stage3_handoff_reader import Handoff, safe_path
    manifest = read(ROOT/'share_manifest.json')
    for name, expected in manifest['files'].items():
        path = safe_path(ROOT, name)
        if not path.is_file() or digest(path) != expected:
            raise ValueError('File missing or changed: '+name)
    ignored = manifest['mutable_exclusions']
    actual = set()
    for path in ROOT.rglob('*'):
        if not path.is_file():
            continue
        name = path.relative_to(ROOT).as_posix()
        if ('__pycache__' in path.parts or name == 'share_manifest.json'
                or any(name == item or name.startswith(item+'/') for item in ignored)):
            continue
        safe_path(ROOT, name)
        actual.add(name)
    if actual != set(manifest['files']):
        raise ValueError('Share inventory mismatch: '+str(sorted(actual ^ set(manifest['files']))))
    active = read(ROOT/'config/forecast_active_source.json')
    contract_path = safe_path(ROOT, active['contract_path'])
    if active.get('status') != 'verified' or active.get('update_mode') != 'shared_snapshot':
        raise ValueError('Share must use a verified frozen forecast snapshot')
    if digest(contract_path) != active['contract_sha256']:
        raise ValueError('Snapshot display contract changed')
    contract = read(contract_path)
    if contract['scope'] != 'shared_verified_forecast_snapshot':
        raise ValueError('Unexpected forecast scope')
    bundle = Handoff(safe_path(ROOT, contract['source']['entry']))
    info = read(ROOT/'PACKAGE_INFO.json')
    if (bundle.manifest['run_id'] != info['forecast_run_id']
            or bundle.manifest['run_id'] != contract['source']['run_id']
            or digest(bundle.root/'manifest.json') != info['forecast_manifest_sha256']
            or info['forecast_manifest_sha256'] != contract['source']['manifest_sha256']):
        raise ValueError('Forecast release identity mismatch')
    print('Share integrity passed:', len(manifest['files']), 'files')
    if '--runtime' in sys.argv:
        from src.member_c.stage2_v2_reader import load_stage2_v2
        from src.member_c.forecast_reader import load_forecast
        from src.member_c.map_layers import grid_frame
        from src.member_c.forecast_map import build_forecast_payload
        history = load_stage2_v2()
        for case in history.cases:
            source = history.load_source_run(case['case_id'])
            if source.track_warning:
                raise ValueError(source.track_warning)
            grid_frame(source, case['case_id'], source.event_timeseries.time_utc.iloc[0], '风速')
        forecast = load_forecast()
        if forecast.run_id != info['forecast_run_id']:
            raise ValueError('Runtime selected another forecast release')
        for row in forecast.cycles():
            cycle = row['cycle_id']
            events = forecast.events(cycle)
            build_forecast_payload(forecast, cycle, forecast.valid_times(cycle)[0],
                                   events[0]['event_version_id'] if events else None, '有效波高')
            forecast.target_results('point', cycle)
            forecast.target_results('area', cycle)
        print('Runtime data passed:', len(history.cases), 'history cases,',
              len(history.events), 'history events,', len(forecast.cycles()), 'forecast cycles')


if __name__ == '__main__':
    main()
'''


def readme(version, history, forecast, summary) -> str:
    return f'''# 极端风浪项目分享快照 {version}

本包从唯一开发根目录生成，附带运行所需代码、地图资源、历史案例和一份冻结预报发布成果。
历史范围为 {len(history.cases)} 个选定案例窗口、{len(history.events)} 条区域事件；
预报共 {len(forecast.cycles())} 个起报版本，最新起报为 {summary['last_init_utc']}。
所有页面时间均为 UTC。事件条数与台风个数不同。

使用 Python 3.12，在本文件所在目录的 PowerShell 执行：

```powershell
py -3.12 -m venv .venv
.\\.venv\\Scripts\\python.exe -m pip install -r requirements.txt
.\\.venv\\Scripts\\python.exe scripts/check_share.py --runtime
.\\.venv\\Scripts\\python.exe scripts/smoke_share.py
.\\.venv\\Scripts\\python.exe -m streamlit run src/member_c/app.py
```

安装完成后可双击 run_project.bat。可用的扩域预报通过“风浪事件地图”的“资料窗”查看。
PACKAGE_INFO.json 记录数据范围，share_manifest.json 记录逐文件 SHA-256。
check_share.py 检查字节完整性；--runtime 额外读取历史格点与预报数据。
页面、报告自查由 smoke_share.py 执行；打包时的静态完整性通过不代表上述运行自查已经通过。

本包读取包内冻结结果，不随解压安装自动更新后台。开发和更新应在唯一开发目录进行。
包中不包含个人环境、密钥、人工审核数据库、全部原始资料或过时预报发布版本。
已被结果清单引用的源元数据按原字节保留；原路径由 reader/share_path_map.json 重定位。
运行时生成的人工记录独立保存；空复核队列不表示人工批准。
'''


def copy_vis_release(destination: Path) -> dict:
    """Copy the pinned replay release and its independent validation receipt."""
    pointer_path = 'outputs/member_B_vis_v1/latest.json'
    pointer = read_json(safe_path(ROOT, pointer_path))
    manifest_path = pointer['manifest_path']
    from src.member_c.vis_reader import VisData
    VisData(manifest_path, expected_manifest_sha256=pointer['manifest_sha256'])
    manifest = read_json(safe_path(ROOT, manifest_path))
    release = PurePosixPath(manifest_path).parent
    copy_file(destination, manifest_path, expected_hash=pointer['manifest_sha256'])
    for relative, checksum in manifest['files'].items():
        copy_file(destination, (release / relative).as_posix(), expected_hash=checksum)
    validation = pointer['validation']
    copy_file(destination, validation['path'], expected_hash=validation['sha256'])
    write_json(destination/pointer_path, pointer)
    copy_file(destination, 'scripts/check_vis_share.py')
    (destination/'VIS-08_演示.md').write_text(
        (ROOT/'docs/VIS-08_演示.md').read_text(encoding='utf-8'), encoding='utf-8')
    return {'vis_run_id': pointer['run_id'], 'vis_manifest_sha256': pointer['manifest_sha256'],
            'vis_context_count': len(manifest['contexts'])}


def copy_release(destination, reference):
    manifest_path = reference['path']
    copy_file(destination, manifest_path, expected_hash=reference['sha256'])
    manifest = read_json(destination/manifest_path)
    folder = PurePosixPath(manifest_path).parent
    for name, checksum in manifest['files'].items():
        copy_file(destination, (folder/name).as_posix(), expected_hash=checksum)
    return manifest


def copy_p4_v11_evidence(destination, forecast, association, *, allow_revised_cycles=False):
    from src.member_b.typhoon_link_reader import AssociationData
    from src.member_c.verification_reader import load_result
    from src.member_c.vis_reader import VisData

    active = AssociationData(safe_path(ROOT, association['manifest_path']))
    active.assert_sources(forecast_run_id=forecast.run_id,
                          forecast_manifest_sha256=forecast.contract['source']['manifest_sha256'],
                          historical_index_sha256=digest(destination/HISTORY_INDEX))
    refs = {association['manifest_path']: association['manifest_sha256']}
    replay = VisData(root=destination)
    verified_replays = []
    for context in replay.contexts():
        if context['mode'] != 'forecast':
            continue
        extension = replay.context(context['context_id']).get('p4_04b', {})
        ref = extension.get('association_release')
        if ref:
            refs[ref['manifest_path']] = ref['manifest_sha256']
        proof = extension.get('verification', {})
        if proof.get('status') == 'available_at_publication':
            for evidence in proof['evidence'].values():
                copy_file(destination, evidence['path'], expected_hash=evidence['sha256'])
            verified_replays.append(context['cycle_id'])
    for path, checksum in refs.items():
        copy_release(destination, {'path': path, 'sha256': checksum})

    pointer_path = 'outputs/p4_03c_audit/latest.json'
    pointer = read_json(ROOT/pointer_path)
    manifest = copy_release(destination, {'path': pointer['manifest_path'], 'sha256': pointer['manifest_sha256']})
    validation = pointer['validation']
    copy_file(destination, validation['path'], expected_hash=validation['sha256'])
    write_json(destination/pointer_path, pointer)
    identity = manifest['identity']
    revised_cycles = []
    for cycle in identity['forecast_files']:
        value = load_result(cycle, forecast.verification_source(cycle), root=destination)
        if value['status'] != 'available':
            if allow_revised_cycles and value.get('diagnostic') == 'Selected cycle forecast bytes differ from verified forecast':
                revised_cycles.append(cycle)
                continue
            raise ValueError(f'Packaged verification is not readable for {cycle}: {value}')
    copy_release(destination, identity['pair_release'])
    for ref in (identity['forecast_coverage'], *identity['forecast_files'].values()):
        copy_file(destination, ref['path'], expected_hash=ref['sha256'])
    raw_files = []
    for references in identity['reference_files'].values():
        for ref in references:
            copy_file(destination, ref['path'], expected_hash=ref['sha256'])
            raw_files.append(ref['path'])
    admission = ('outputs/member_D_p4_02/targeted_admission/releases/'
                 '8c2c948977846b1ee0b5e9780a765b6b656fcd50520bb2db3d34c63a1a400c1d/manifest.json')
    copy_release(destination, {'path': admission, 'sha256': digest(ROOT/admission)})
    checker = 'scripts/check_p4_03_continuous.py'
    archived = PurePosixPath(pointer['manifest_path']).parent/'implementation'/checker
    shutil.copy2(destination/archived, destination/checker)
    copy_file(destination, 'scripts/check_p4_v11_share.py')
    if not verified_replays or not set(verified_replays) <= set(identity['forecast_files']):
        raise ValueError('A replay example with published verification is required')
    return {'verification_run_id': pointer['run_id'], 'verification_manifest': pointer['manifest_path'],
            'verification_manifest_sha256': pointer['manifest_sha256'],
            'verified_cycles': list(identity['forecast_files']), 'verified_replay_cycles': verified_replays,
            'verification_unavailable_for_revised_cycles': revised_cycles,
            'reference_raw_files': raw_files,
            'association_run_id': association['run_id'], 'association_release_count': len(refs),
            'window_admission_manifest': admission, 'event_scoring_status': 'pending_admission',
            'delivery_status': 'acceptance_candidate'}


def copy_expanded_map(destination):
    pilot_path = 'outputs/member_C_expanded_vis_preview_v1/preview_entry.json'
    cycles_path = 'outputs/member_B_expanded_forecasts/cycles.json'
    typhoon_path = 'outputs/expanded_map_step7/latest.json'
    pilot, cycles, typhoon = (read_json(ROOT / path) for path in (pilot_path, cycles_path, typhoon_path))
    for ref in [pilot, *cycles['cycles'].values(), typhoon['history']]:
        copy_release(destination, {'path': ref['manifest_path'], 'sha256': ref['manifest_sha256']})
    ref = typhoon['forecast']
    copy_file(destination, ref['path'], expected_hash=ref['sha256'])
    for path, value in ((pilot_path, pilot), (cycles_path, cycles), (typhoon_path, typhoon)):
        write_json(destination / path, value)
    copy_file(destination, 'scripts/check_expanded_vis_browser.cjs')
    copy_file(destination, 'scripts/check_map_linkage_exports.py')
    for name in ('before-1.json','before-2.json','before-3.json','before-4.json','before-5.json',
                 'after-1.json','after-2.json','after-3.json','after-4.json','after-5.json'):
        copy_file(destination, 'outputs/expanded_map_step6/expanded-map-20261113-v1/' + name)
    return {'expanded_automatic_cycles': sorted(cycles['cycles']), 'expanded_fixed_cycles': pilot['context_count'],
            'expanded_history_run_id': typhoon['history']['run_id'], 'expanded_association_run_id': ref['run_id']}


def create_snapshot(version: str, *, include_vis: bool = False,
                    include_p4_v11: bool = False, include_expanded: bool = False) -> tuple[Path, Path, dict]:
    include_p4_v11 = include_p4_v11 or include_expanded
    work = safe_path(ROOT, 'deliverables/' + version)
    if work.exists():
        raise ValueError(f'version directory already exists; choose a new version: {work}')
    # 延迟导入，使 --help 和参数验证无需数值依赖，也不读取任何结果目录。
    sys.path.insert(0, str(ROOT))
    sys.dont_write_bytecode = True
    from src.member_c.forecast_reader import ForecastData, load_forecast
    from src.member_c.stage2_v2_reader import load_stage2_v2
    from src.member_c.page_reader import verify_bundle
    from src.member_b.stage3_handoff_reader import Handoff

    association = None
    if include_p4_v11:
        include_vis = True
        active = read_json(ROOT/'config/forecast_active_source.json')
        if active['status'] != 'verified':
            raise ValueError('Verified forecast required')
        association = active['typhoon_association_v2']
        forecast = ForecastData(contract_path=safe_path(ROOT, active['contract_path']),
                                contract_sha256=active['contract_sha256'])
    else:
        forecast = load_forecast()
    history = load_stage2_v2()
    release_relative = forecast._bundle.root.relative_to(ROOT).as_posix()
    if not release_relative.startswith('outputs/'):
        raise ValueError('active forecast release must belong to ROOT/outputs, outside deliverables')
    safe_path(ROOT, release_relative)
    update_config = read_json(ROOT/'config/forecast_auto_update_v1.json')
    if update_config.get('delivery_root') != '.':
        raise ValueError('development updater delivery_root must be . before P4 packaging')
    for relative in REQUIRED_FILES:
        if not safe_path(ROOT, relative).is_file():
            raise ValueError('development baseline is incomplete: ' + relative)
    summary = forecast._bundle.json('delivery_summary.json')
    destination = work/'wind_wave_project'
    work.mkdir(parents=True, exist_ok=False)
    destination.mkdir()

    copy_tree(destination, 'src', SOURCE_SUFFIXES)
    copy_tree(destination, 'config', CONFIG_SUFFIXES,
              exclude={'config/p4_03d_seaice_authorization.json'} if include_p4_v11 else ())
    copy_tree(destination, 'assets', ASSET_SUFFIXES)
    for relative in REQUIRED_FILES:
        copy_file(destination, relative)
    (destination/'scripts/check_share.py').write_text(CHECK_SHARE, encoding='utf-8')

    # 历史索引和源运行清单之间有哈希关系，不改写其中的绝对路径或 JSON 格式。
    copy_file(destination, HISTORY_INDEX)
    for reference in history.index['references'].values():
        copy_file(destination, reference['path'], expected_hash=reference['sha256'])
    for case in history.cases:
        source_run = safe_path(ROOT, case['run_directory'])
        verify_bundle(source_run)
        copy_tree(destination, case['run_directory'])
        verify_bundle(safe_path(destination, case['run_directory']))
    relocation = read_json(ROOT/'share_path_map.json')
    if not isinstance(relocation, dict):
        raise ValueError('share_path_map.json must be an original-path to relative-path mapping')
    for relative in relocation.values():
        copy_file(destination, relative)
    for case in history.delivery['cases']:
        for key, hash_key in (('case_cube', 'case_cube_sha256'),
                              ('track_at_era5_times', 'track_sha256'),
                              ('baseline_thresholds', 'baseline_sha256'),
                              ('case_manifest', 'case_manifest_sha256')):
            copy_file(destination, case[key], expected_hash=case.get(hash_key))
    for reference in read_json(ROOT/'config/member_b_recent_forecasts_v1.json')['baselines']:
        copy_file(destination, reference['path'], expected_hash=reference['sha256'])

    # 唯一当前 release 已含运行和证据映射，无需再带旧的四轮包或可变 latest 指针。
    copy_tree(destination, release_relative)
    Handoff(safe_path(destination, release_relative + '/manifest.json'))
    contract = deepcopy(forecast.contract)
    contract['scope'] = 'shared_verified_forecast_snapshot'
    contract['implementation_stage'] = 'verified_portable_share'
    contract['source']['entry'] = release_relative + '/manifest.json'
    contract['source']['on_version_change'] = 'verify_and_publish_a_new_share_snapshot'
    contract['display']['banner'] = (f"项目分享快照 · {len(forecast.cycles())} 个起报版本 · "
                                     f"最新起报 {summary['last_init_utc']}")
    contract['display']['latest_label'] = '分享快照中的最新预报'
    contract_relative = 'config/member_c_shared_snapshot_v1.json'
    write_json(destination/contract_relative, contract)
    write_json(destination/'config/forecast_active_source.json', {
        'contract_path': contract_relative,
        'contract_sha256': digest(destination/contract_relative),
        'status': 'verified', 'update_mode': 'shared_snapshot',
        'adoption': 'verified immutable published results',
        **({'typhoon_association_v2': association} if association else {})})
    vis_info = copy_vis_release(destination) if include_vis else {}
    p4_info = copy_p4_v11_evidence(destination, forecast, association,
                                   allow_revised_cycles=include_expanded) if include_p4_v11 else {}
    expanded_info = copy_expanded_map(destination) if include_expanded else {}
    guide = readme(version, history, forecast, summary)
    if include_vis:
        guide += (
            '\nVIS-v1.0 的回放、点位诊断、区域过程与导出请见 [演示说明](VIS-08_演示.md)。\n'
            'Windows 上建议解压到短路径，例如 `D:\\VIS08`。安装依赖后可使用本地底图离线回放。\n'
            '可运行 `python scripts/check_vis_share.py` 验证包内回放发布和页面入口。\n')
    baseline = 'VIS-v1.0/VIS-08' if include_vis else 'P4-v1.0/P4-00'
    if include_p4_v11:
        baseline = 'P4-v1.1/P4-05-candidate'
        cycles = '、'.join(p4_info['verified_cycles'])
        replay_cycles = '、'.join(p4_info['verified_replay_cycles'])
        guide += (
            '\nP4-05 联合验收候选包。同期再分析回验轮次为 ' + cycles + '。\n'
            '包含同期回验资料的原研究区回放轮次为 ' + replay_cycles + '。\n'
            '事件计分处于准入阶段。同期海冰与 10 月参考下载由开发目录接续。\n'
            '用 `python -B -m scripts.check_p4_v11_share` 核对包内关联、回验和报告。\n')
    if include_expanded:
        baseline = 'expanded-map-v1.0'
        guide += ('\n在「风浪事件地图」点击事件轮廓，选择「查看事件详情」，再点击「查看分析报告」。\n'
                  '扩域地图演示与试用任务见 [演示与试用](扩域地图_演示与试用.md)。\n')
        if p4_info['verification_unavailable_for_revised_cycles']:
            guide += ('已发布回验随其原预报证据保存。当前预报页因数据版本不同而显示回验不可用的轮次为 '
                      + '、'.join(p4_info['verification_unavailable_for_revised_cycles']) + '。\n')
        (destination/'扩域地图_演示与试用.md').write_text(
            (ROOT/'docs/扩域地图_演示与试用.md').read_text(encoding='utf-8'), encoding='utf-8')
    (destination/'README.md').write_text(guide, encoding='utf-8')
    write_json(destination/'PACKAGE_INFO.json', {
        'version': version, 'baseline': baseline, **vis_info, **p4_info, **expanded_info,
        **({'delivery_status': 'frozen_demo_snapshot'} if include_expanded else {}),
        'packaged_utc': datetime.now(timezone.utc).isoformat(),
        'mode': 'portable_verified_snapshot', 'source_root': 'unique development root',
        'history_case_count': len(history.cases), 'historical_event_count': len(history.events),
        'history_index': HISTORY_INDEX, 'history_index_sha256': digest(destination/HISTORY_INDEX),
        'forecast_cycle_count': len(forecast.cycles()), 'forecast_run_id': forecast.run_id,
        'forecast_manifest': release_relative + '/manifest.json',
        'forecast_manifest_sha256': digest(forecast._bundle.root/'manifest.json'),
        'first_init_utc': summary['first_init_utc'], 'last_init_utc': summary['last_init_utc'],
        'last_valid_time_utc': summary['last_valid_time_utc'],
        'frontend_entries': ['风浪事件地图', '全球事件目录', '预报版本对比', '历史案例列表'],
        'runtime_validation': 'not_run_by_packager; use check_share.py --runtime and smoke_share.py',
        'automatic_update': 'not installed; this package uses a frozen release',
        'excluded': ['virtual environments', 'credentials', 'human review database',
                     'raw long-term climate samples', 'obsolete forecast releases']})
    files = {}
    for path in sorted(destination.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(destination).as_posix()
        if ('__pycache__' in path.parts or path.suffix in {'.pyc', '.sqlite3', '.log'}
                or path.name in {'.env', '.cdsapirc'}
                or ('/raw/' in '/' + relative and relative not in p4_info.get('reference_raw_files', ()))):
            raise ValueError('unwanted package file: ' + relative)
        files[relative] = digest(path)
    write_json(destination/'share_manifest.json', {
        'schema_version': 'wind-wave-team-share-v1', 'revision': version,
        'baseline': baseline, 'mutable_exclusions': MUTABLE_EXCLUSIONS, 'files': files})
    # 子进程使用新包自身的 reader；避免当前进程已加载的 ROOT 模块掩盖迁移问题。
    subprocess.run([sys.executable, '-B', str(destination/'scripts/check_share.py')],
                   cwd=destination, check=True)
    receipt = {
        'version': version, 'project': str(destination), 'files': len(files) + 1, **vis_info, **p4_info, **expanded_info,
        **({'delivery_status': 'frozen_demo_snapshot'} if include_expanded else {}),
        'forecast_run_id': forecast.run_id, 'forecast_cycles': len(forecast.cycles()),
        'latest_init_utc': summary['last_init_utc'], 'integrity_validation': 'passed',
        'runtime_validation': 'not_run', 'longest_relative_path': max(files, key=len),
        'maximum_relative_path_length': max(map(len, files))}
    write_json(work/'package_receipt.json', receipt)
    return work, destination, receipt


def archive(work: Path, destination: Path, receipt: dict) -> None:
    manifest = read_json(destination/'share_manifest.json')
    names = sorted([*manifest['files'], 'share_manifest.json'])
    for name, expected in manifest['files'].items():
        if digest(safe_path(destination, name)) != expected:
            raise ValueError('changed before archiving: ' + name)
    target = work/'wind_wave_project.zip'
    # x 模式保证即使目标在检查后出现，也不会覆盖任何现有 ZIP。
    with zipfile.ZipFile(target, mode='x', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as output:
        for name in names:
            output.write(safe_path(destination, name), 'wind_wave_project/' + name)
    with zipfile.ZipFile(target) as result:
        broken = result.testzip()
        if broken:
            raise ValueError('ZIP corruption: ' + broken)
        if set(result.namelist()) != {'wind_wave_project/' + name for name in names}:
            raise ValueError('ZIP inventory mismatch')
    receipt.update({'zip': str(target), 'zip_bytes': target.stat().st_size,
                    'zip_sha256': digest(target), 'zip_crc': 'passed'})
    write_json(work/'package_receipt.json', receipt)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True, type=validate_version,
                        help='new deliverables/<version> directory; existing versions are refused')
    parser.add_argument('--zip', action='store_true',
                        help='also create deliverables/<version>/wind_wave_project.zip')
    parser.add_argument('--vis', action='store_true', help='include the verified VIS replay release')
    parser.add_argument('--p4-v11', action='store_true', help='include P4-v1.1 candidate evidence and replay')
    parser.add_argument('--expanded-map', action='store_true', help='freeze the expanded map and pinned demonstration releases')
    args = parser.parse_args()
    work, destination, receipt = create_snapshot(args.version, include_vis=args.vis, include_p4_v11=args.p4_v11,
                                                 include_expanded=args.expanded_map)
    if args.zip:
        archive(work, destination, receipt)
    print(json.dumps(receipt, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
