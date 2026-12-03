"""下载完整预报后自动分析、校验、发布；页面只在最后一步切换完整版本。

Windows 原有每三小时任务调用 --once。--publish-only 可接入已下载数据。
不生成后续月份基准，不完整或基准未覆盖的轮次留在后台，不替换现有阈值。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

import xarray as xr

from .stage3_handoff_reader import Handoff, canonical_id, digest, read_json, safe_path
from .publish_recent_forecasts import publish

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = ROOT / 'config/forecast_auto_update_v1.json'
STATE = ROOT / 'outputs/forecast_auto_update'


def now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def atomic_json(path, value):
    """同目录写临时文件，然后一次替换；读者始终获得完整 JSON。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    for attempt in range(10):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.1)


@contextmanager
def update_lock():
    """人工执行和定时执行共用锁，防止两个发布流程互相覆盖。"""
    import msvcrt
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / '.update.lock').open('a+b') as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError('another automatic forecast update is active') from exc
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def discover_cycles(base, archive_root, preserved):
    """只收录完整轮次；月份依据预报有效时间，不依据起报月份。"""
    months = set()
    for ref in base['baselines']:
        path = safe_path(ROOT, ref['path'])
        if digest(path) != ref['sha256']:
            raise ValueError('baseline hash mismatch: ' + ref['path'])
        with xr.open_dataset(path, engine='h5netcdf') as ds:
            months.update(int(m) for m in ds.month.values)
    cycles, skipped = set(preserved), []
    for path in sorted(Path(archive_root).glob('*/manifest.json')):
        cid = path.parent.name
        if len(cid) != 10 or not cid.isdigit() or cid <= preserved[-1]:
            continue
        record = read_json(path)
        if record.get('status') != 'complete':
            skipped.append({'cycle': cid, 'reason': 'incomplete_archive'})
            continue
        if record.get('cycle') != cid or cid[-2:] not in ('00', '06', '12', '18'):
            raise ValueError('invalid complete archive cycle: ' + cid)
        init = datetime.strptime(cid, '%Y%m%d%H').replace(tzinfo=timezone.utc)
        if datetime.fromisoformat(record['init_time'].replace('Z', '+00:00')) != init:
            raise ValueError('archive initial time mismatch: ' + cid)
        missing = sorted({(init + timedelta(hours=h)).month for h in range(0, 73, 3)} - months)
        if missing:
            skipped.append({'cycle': cid, 'reason': 'uncovered_valid_time_month', 'months': missing})
        else:
            cycles.add(cid)
    # 已在界面发布的轮次必须仍完整存在，避免下载损坏使历史版本悄悄消失。
    if not set(base['cycles']).issubset(cycles):
        raise ValueError('previously published cycle is unavailable')
    return sorted(cycles), skipped


def active_bundle(delivery):
    active = read_json(delivery / 'config/forecast_active_source.json')
    if active.get('status') != 'verified':
        raise ValueError('current display source is not verified')
    contract_path = safe_path(delivery, active['contract_path'])
    if digest(contract_path) != active['contract_sha256']:
        raise ValueError('current display contract hash mismatch')
    contract = read_json(contract_path)
    bundle = Handoff(safe_path(delivery, contract['source']['entry']))
    if (bundle.manifest['run_id'] != contract['source']['run_id'] or
            digest(bundle.root / 'manifest.json') != contract['source']['manifest_sha256']):
        raise ValueError('current display release mismatch')
    return active, contract, bundle


def copy_release(release, delivery, output_relative):
    """复制到临时目录，验证全部文件后重命名；复制期间页面继续读旧目录。"""
    target = safe_path(delivery, output_relative) / 'releases' / release.name
    if target.exists():
        Handoff(target / 'manifest.json')
        if digest(target / 'manifest.json') != digest(release / 'manifest.json'):
            raise ValueError('existing delivery release differs')
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = target.parent / ('.pending-' + release.name + '-' + uuid.uuid4().hex)
    shutil.copytree(release, stage)
    Handoff(stage / 'manifest.json')
    stage.rename(target)
    return target


def validate_display(delivery, contract_path, expected_hash):
    """使用目标目录的 C 读取器核查；开发目录与独立分享副本共用此入口。"""
    code = '''import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from src.member_c.forecast_reader import ForecastData
from src.member_c.forecast_map import build_forecast_payload
data=ForecastData(contract_path=Path(sys.argv[2]),contract_sha256=sys.argv[3])
with data.verified_batch():
    cycles=data.cycles()
    for row in cycles:
        cid=row['cycle_id']
        times=data.valid_times(cid)
        if len(times)!=25: raise ValueError('incomplete forecast horizon')
        for t in (times[0],times[-1]):
            build_forecast_payload(data,cid,t,None,'有效波高')
    data.target_results('point')
    data.target_results('area')
print(json.dumps({'status':'passed','cycle_count':len(cycles),'run_id':data.run_id}))
'''
    result = subprocess.run([sys.executable, '-c', code, str(delivery), str(contract_path), expected_hash],
                            cwd=delivery, capture_output=True, text=True, encoding='utf-8', timeout=600)
    if result.returncode:
        raise ValueError('display validation failed: ' + result.stderr[-4000:])
    return json.loads(result.stdout.strip().splitlines()[-1])


def publish_association(config_path, *, forecast_entry):
    """可选旁路证据先完整生成；唯一活动指针仍由本模块在最后更新。"""
    from .publish_typhoon_association_v2 import publish as publish_links
    return publish_links(config_path, forecast_entry=forecast_entry, adopt=False)


def association_reference(release, delivery, bundle):
    """绑定相同主预报 run；独立分享副本尚未同步完整来源，不能自动接入。"""
    if Path(delivery).resolve() != ROOT.resolve():
        raise ValueError('automatic typhoon association requires the project root delivery')
    from .typhoon_link_reader import AssociationData
    manifest = Path(release).resolve() / 'manifest.json'
    relative = manifest.relative_to(ROOT.resolve()).as_posix()
    # safe_path 同时限制软链接和目录穿越；读取器校验旁路证据全部文件。
    manifest = safe_path(ROOT, relative)
    data = AssociationData(manifest)
    data.assert_sources(forecast_run_id=bundle.manifest['run_id'],
                        forecast_manifest_sha256=digest(bundle.root / 'manifest.json'))
    return {'manifest_path': relative, 'manifest_sha256': digest(manifest), 'run_id': data.run_id}


def adopt_release(release, delivery, settings, previous, *, association_release=None):
    """所有校验成功后，原子替换唯一可变入口；旧会话继续读旧不可变版本。"""
    target = copy_release(release, delivery, settings['output_root'])
    bundle = Handoff(target / 'manifest.json')
    association_ref = (association_reference(association_release, delivery, bundle)
                       if association_release is not None else None)
    summary = bundle.json('delivery_summary.json')
    contract = read_json(safe_path(delivery, settings['display_template']))
    contract['scope'] = 'automatic_verified_forecasts'
    contract['implementation_stage'] = 'verified_automatic_updates'
    contract['source'].update({
        'entry': (target / 'manifest.json').relative_to(delivery).as_posix(),
        'run_id': bundle.manifest['run_id'], 'manifest_sha256': digest(target / 'manifest.json'),
        'cycles': [r['cycle_id'] for r in bundle.entry('events/cycle_catalog.json')],
        'on_version_change': 'adopt_only_after_automatic_analysis_and_display_validation'})
    last = summary['last_init_utc'].replace('T', ' ')[:16]
    contract['display']['banner'] = f'自动更新预报 · {summary["cycle_count"]} 个起报版本 · 最新起报 {last} UTC · 演示目标与规则'
    contract['display']['latest_label'] = '系统已接入的最新预报'
    contract_relative = settings['output_root'] + '/display_contracts/' + release.name + '.json'
    contract_path = safe_path(delivery, contract_relative)
    if contract_path.exists():
        if read_json(contract_path) != contract:
            raise ValueError('immutable display contract differs')
    else:
        atomic_json(contract_path, contract)
    checksum = digest(contract_path)
    validation = validate_display(delivery, contract_path, checksum)
    selected = {'contract_path': contract_relative, 'contract_sha256': checksum, 'status': 'verified',
                'update_mode': 'automatic', 'adoption': 'complete analysis and display validation before atomic adoption'}
    if association_ref is not None:
        # 不更改不可变展示契约；主预报与关联版本在同一次原子指针替换中采用。
        selected['typhoon_association_v2'] = association_ref
    pointer = delivery / 'config/forecast_active_source.json'
    if previous == selected:
        return {'status': 'unchanged', 'validation': validation, 'summary': summary}
    backup = STATE / 'adoptions' / (now().replace(':', '').replace('.', '-') + '.json')
    atomic_json(backup, {'previous': previous, 'next': selected})
    atomic_json(pointer, selected)
    return {'status': 'published', 'validation': validation, 'summary': summary}


def record_status(result):
    atomic_json(STATE / 'status.json', result)
    with (STATE / 'runs.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(result, ensure_ascii=False, allow_nan=False) + '\n')


def run_once(*, archive=True):
    with update_lock():
        result = {'status': 'running', 'started_utc': now()}
        atomic_json(STATE / 'status.json', result)
        try:
            settings = read_json(SETTINGS)
            # P4 的唯一开发目录直接使用 ROOT；独立交付目录仍按相对路径校验。
            delivery = ROOT if settings['delivery_root'] == '.' else safe_path(ROOT, settings['delivery_root'])
            if archive:
                from src.member_a.schedule_forecast import run_once as archive_once
                # 下载失败仍可分析此前已下载的完整轮次；失败信息只记录后台日志。
                try:
                    result['archive'] = archive_once(**settings['archive'])
                except Exception as exc:
                    result['archive'] = {'status': 'failed', 'error': f'{type(exc).__name__}: {exc}'}
            if settings.get('publish_expanded_forecasts'):
                try:
                    from .expanded_forecasts import publish_recent
                    expanded_options = {'domain': settings['expanded_forecast_domain']} if 'expanded_forecast_domain' in settings else {}
                    result['expanded'] = publish_recent(atomic_json, **expanded_options)
                except Exception as exc:
                    result['expanded'] = {'status': 'failed', 'error': f'{type(exc).__name__}: {exc}'}
            previous, previous_contract, reuse = active_bundle(delivery)
            base = read_json(safe_path(ROOT, settings['analysis_config']))
            base['cycles'] = previous_contract['source']['cycles']
            preserved = [r['cycle_id'] for r in Handoff(ROOT / 'outputs/member_B_stage3/handoff/latest.json').entry('events/cycle_catalog.json')]
            cycles, skipped = discover_cycles(base, ROOT / 'data/forecast/ecmwf_ifs', preserved)
            base.update({'version': 'automatic-verified-forecasts-v1', 'cycles': cycles,
                         'requested_new_init_through': datetime.strptime(cycles[-1], '%Y%m%d%H').replace(tzinfo=timezone.utc).isoformat().replace('+00:00','Z')})
            config_path = ROOT / 'config/automatic_forecasts_inputs' / (canonical_id(base) + '.json')
            if config_path.exists():
                if read_json(config_path) != base:
                    raise ValueError('immutable analysis input differs')
            else:
                atomic_json(config_path, base)
            output = safe_path(ROOT, settings['output_root'])
            release = publish(config_path, output_path=output, automatic=True, reuse_bundle=reuse)
            if 'typhoon_association_v2_config' in settings:
                association_config = safe_path(ROOT, settings['typhoon_association_v2_config'])
                association_release = publish_association(association_config, forecast_entry=release / 'manifest.json')
                result.update(adopt_release(release, delivery, settings, previous,
                                            association_release=association_release))
            else:
                result.update(adopt_release(release, delivery, settings, previous))
            result['skipped_archives'] = skipped
            result['latest_init_utc'] = result['summary']['last_init_utc']
            result['last_valid_time_utc'] = result['summary']['last_valid_time_utc']
            if (result.get('archive', {}).get('status') == 'failed'
                    or result.get('expanded', {}).get('status') in ('failed', 'partial_failure')):
                result['publication_status'] = result['status']
                result['status'] = 'partial_failure'
        except Exception as exc:
            result.update({'status': 'failed', 'error': f'{type(exc).__name__}: {exc}',
                           'display_policy': 'previous verified display source retained'})
        result['finished_utc'] = now()
        record_status(result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--publish-only', action='store_true')
    parser.add_argument('--status', action='store_true')
    args = parser.parse_args()
    if args.status:
        print(json.dumps(read_json(STATE / 'status.json') if (STATE / 'status.json').exists() else None,
                         ensure_ascii=False, indent=2))
        return
    if not args.once:
        parser.error('use --once or --status')
    result = run_once(archive=not args.publish_only)
    print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
    if result['status'] in ('failed', 'partial_failure'):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
