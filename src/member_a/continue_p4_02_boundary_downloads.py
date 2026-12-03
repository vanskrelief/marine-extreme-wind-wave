"""单进程继续已有 P4-02 补数；每五分钟推进一次，最多两项官网活动任务。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time

from .download_p4_02_boundary import ROOT, STATE, lock, plans, read, safe_error, step, write


def now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def process_running(pid):
    """Windows 只读查询；不能用 os.kill(pid, 0) 模拟 POSIX 存活探测。"""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        api = ctypes.WinDLL('kernel32', use_last_error=True)
        api.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        api.OpenProcess.restype = wintypes.HANDLE
        api.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = api.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(api.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
        finally:
            api.CloseHandle(handle)
    return Path('/proc', str(int(pid))).exists()


def status():
    state_path = STATE/'worker_state.json'
    if not state_path.exists():
        return {'status': 'not_started', 'process_running': False, 'observed_utc': now()}
    saved = read(state_path)
    alive = process_running(saved['pid'])
    updated = datetime.fromisoformat(saved.get('updated_utc', saved['started_utc']).replace('Z', '+00:00'))
    age = (datetime.now(timezone.utc)-updated).total_seconds()
    return {'status': saved['status'] if alive else 'not_running', 'saved_status': saved['status'],
            'process_running': alive, 'pid': saved['pid'], 'heartbeat_age_seconds': round(age, 1),
            'observed_utc': now(), 'last_step_utc': saved.get('last_step_utc'),
            'verified_count': saved.get('verified_count'), 'total_count': saved.get('total_count')}


def audit_controlled_result(computed):
    """自动产物仍须独立复算；将审计及其实现另存不可变输出。"""
    from scripts.audit_p4_02_spatial_controls import audit_release, publish_audit
    source = computed['manifest_ref']
    path = (ROOT/source['path']).resolve()
    if not path.is_relative_to(ROOT.resolve()) or hashlib.sha256(path.read_bytes()).hexdigest() != source['sha256']:
        raise ValueError('computed spatial manifest changed before independent audit')
    result = audit_release(path, root=ROOT)
    if result.get('status') != 'passed':
        raise ValueError('independent spatial control audit did not pass')
    target = ROOT/'outputs/p4_02_audit/independent_spatial_controls/releases'/result['audit_run_id']/'audit.json'
    published = publish_audit(result, target, root=ROOT)
    return {'status': published['status'], 'audit_run_id': published['audit_run_id'],
            'audit_ref': {'path': target.relative_to(ROOT).as_posix(),
                          'sha256': hashlib.sha256(target.read_bytes()).hexdigest()},
            'active_pointer_modified': False, 'human_reference_or_scoring_granted': False}


def run(interval_seconds=300, strategy='auto', on_complete='none'):
    if interval_seconds < 120:
        raise ValueError('background polling interval must be at least two minutes')
    if strategy not in ('auto', 'annual', 'batch'):
        raise ValueError('unsupported download strategy')
    if on_complete not in ('none', 'spatial-control'):
        raise ValueError('unsupported post-download action')
    if strategy == 'auto':
        strategy = 'batch' if (ROOT/'data/raw/era5/p4_02_spatial_batch/plan.json').exists() else 'annual'
    STATE.mkdir(parents=True, exist_ok=True)
    worker_lock = STATE/'worker.lock'
    descriptor = os.open(worker_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(descriptor, str(os.getpid()).encode('ascii'))
    os.close(descriptor)
    state_path, stop_path = STATE/'worker_state.json', STATE/'worker_stop.request'
    state = {'schema_version': 'p4-boundary-download-worker-v1', 'pid': os.getpid(),
             'started_utc': now(), 'interval_seconds': interval_seconds,
             'max_active_jobs': 2, 'max_new_jobs_per_step': 2,
             'download_strategy': strategy,
             'download_only': on_complete == 'none', 'post_download_action': on_complete,
             'post_download_independent_audit_required': on_complete == 'spatial-control',
             'active_pointer_modified': False,
             'stop_file': stop_path.relative_to(ROOT).as_posix()}
    failures = 0
    try:
        while True:
            if stop_path.exists():
                state.update(status='stopped_by_request', updated_utc=now())
                write(state_path, state)
                return 0
            state.update(status='checking', updated_utc=now())
            write(state_path, state)
            try:
                if strategy == 'batch':
                    from .download_p4_02_spatial_batch import step as batch_step
                    result = batch_step(max_new_jobs=2, max_active_jobs=2, timeout=30)
                else:
                    with lock():
                        result = step(plans('all'), max_new_jobs=2, max_active_jobs=2, timeout=30)
                checked_records = [*result['records'], *result.get('batch_summary', {}).get('mothers', [])]
                errors = [r for r in checked_records if r['status'] in
                          ('existing_file_rejected', 'remote_terminal_state', 'needs_attention')]
                blocked = any(r['status'] == 'blocked' for r in checked_records)
                state.update(verified_count=result['verified_count'], total_count=result['request_count'],
                             last_step_utc=result['finished_utc'], last_step_status=result['status'])
                if errors:
                    state.update(status='needs_attention', affected_requests=[
                        {'purpose': r.get('purpose', 'spatial_batch'), 'kind': r['kind'], 'status': r['status']} for r in errors])
                    write(state_path, state)
                    return 2
                if result['verified_count'] == result['request_count'] and not blocked:
                    if on_complete == 'spatial-control':
                        state.update(status='computing_spatial_control', updated_utc=now())
                        write(state_path, state)
                        try:
                            from src.member_b.spatial_controlled_diagnostic_v1 import execute
                            computed = execute()
                            state['post_download_result'] = computed
                            if computed.get('status') != 'complete_controlled_diagnostic':
                                raise ValueError('post-download source gate did not permit controlled execution')
                        except Exception as error:
                            state.update(status='needs_attention', updated_utc=now(),
                                         reason='post_download_controlled_diagnostic_failed', last_error=safe_error(error))
                            write(state_path, state)
                            return 2
                        state.update(status='auditing_spatial_control', updated_utc=now())
                        write(state_path, state)
                        try:
                            audited = audit_controlled_result(computed)
                            if audited.get('status') != 'passed':
                                raise ValueError('independent spatial control audit did not pass')
                            state['post_download_independent_audit'] = audited
                        except Exception as error:
                            state.update(status='needs_attention', updated_utc=now(),
                                         reason='post_download_independent_audit_failed', last_error=safe_error(error))
                            write(state_path, state)
                            return 2
                    state.update(status='complete', updated_utc=now())
                    write(state_path, state)
                    return 0
                failures = failures+1 if result['status'] == 'blocked' or blocked else 0
            except Exception as error:
                failures += 1
                state.update(last_error=safe_error(error))
            if failures >= 6:
                state.update(status='needs_attention', updated_utc=now(),
                             reason='six_consecutive_blocked_steps')
                write(state_path, state)
                return 2
            state.update(status='waiting', updated_utc=now(), consecutive_blocked_steps=failures)
            write(state_path, state)
            print(json.dumps(state, ensure_ascii=False), flush=True)
            # 一秒检查停止文件；终端未阻塞 Codex，进程在后台独立继续下载。
            for _ in range(interval_seconds):
                if stop_path.exists():
                    break
                time.sleep(1)
    finally:
        if worker_lock.exists() and worker_lock.read_text(encoding='ascii') == str(os.getpid()):
            worker_lock.unlink()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--interval-seconds', type=int, default=300)
    parser.add_argument('--strategy', choices=('auto', 'annual', 'batch'), default='auto')
    parser.add_argument('--on-complete', choices=('none', 'spatial-control'), default='none',
                        help='资料全部核验后运行已批准三组对照及独立复算，不改活动目录或人工意见')
    parser.add_argument('--status', action='store_true', help='只读检查实际进程；不把旧心跳误当运行状态')
    args = parser.parse_args()
    if args.status:
        print(json.dumps(status(), ensure_ascii=False))
    else:
        raise SystemExit(run(args.interval_seconds, args.strategy, args.on_complete))
