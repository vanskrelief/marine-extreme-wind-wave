r"""P4-02 独立边界资料下载：一次推进、复用 CDS 任务、核验后才发布文件。

项目根目录 PowerShell：
  .\.venv-wind\Scripts\python.exe -m src.member_a.download_p4_02_boundary --prepare
  .\.venv-wind\Scripts\python.exe -m src.member_a.download_p4_02_boundary --step
每次 --step 最多提交两个任务，不等待服务器排队；再次运行即可恢复。
仅写 data/raw/era5/p4_02_boundary 和 outputs/p4_02_audit/download_status。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import uuid
import zipfile

import numpy as np
import pandas as pd
import xarray as xr

ROOT = Path(__file__).resolve().parents[2]
INVENTORY = ROOT / 'outputs/p4_02_audit/boundary_inventory.json'
RAW = ROOT / 'data/raw/era5/p4_02_boundary'
STATE = ROOT / 'outputs/p4_02_audit/download_status'
DATASET = 'reanalysis-era5-single-levels'
ACTIVE = {'accepted', 'running', 'queued'}
VARIABLES = {'wind': ['10m_u_component_of_wind', '10m_v_component_of_wind'],
             'wave': ['significant_height_of_combined_wind_waves_and_swell']}


def now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def digest(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def request_hash(request):
    value = {'dataset': DATASET, 'request': request}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    os.replace(temp, path)


def safe_error(error):
    """只保留服务诊断；不保存签名下载 URL 或身份令牌。"""
    message = re.sub(r'https?://\S+', '[service endpoint]', str(error))
    message = re.sub(r'(?i)(token|api[_ -]?key|authorization)\s*[:=]\s*\S+', r'\1=[redacted]', message)
    code = getattr(getattr(error, 'response', None), 'status_code', None)
    category = ('authentication_or_terms_required' if code in (401, 403) else
                'service_rate_limited' if code == 429 else 'network_or_service_error')
    return {'error_type': type(error).__name__, 'http_status': code,
            'error_category': category, 'error': message[:1000]}


@contextmanager
def lock():
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / '.download.lock').open('a+b') as stream:
        stream.seek(0, os.SEEK_END)
        if not stream.tell():
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def plans(group='priority'):
    """直接沿用正式清单 payload；目录由用途、年月、变量确定。"""
    inventory = read(INVENTORY)
    result = []
    if group in ('priority', 'all'):
        for case in inventory['time_extensions']:
            for record in case['missing_raw_requests']:
                request = record['request']
                prefix = request['year'][0] + request['month'][0]
                days = sorted(request['day'])
                target = (RAW / 'time_extensions' / case['case_id'] / record['kind'] /
                          f'era5_{prefix}{days[0]}_{prefix}{days[-1]}_{record["kind"]}.nc')
                result.append({**record, 'target': target})
    if group in ('spatial', 'all'):
        for record in inventory['spatial']['requests']:
            request = record['request']
            year, month = request['year'][0], request['month'][0]
            family = 'reference' if 2001 <= int(year) <= 2020 else 'cases'
            target = (RAW / 'spatial_buffer' / family / year / month / record['kind'] /
                      f'era5_{year}{month}_{record["kind"]}.nc')
            result.append({**record, 'target': target})
    identities = set()
    for record in result:
        request = record['request']
        if (record['dataset'] != DATASET or record['kind'] not in VARIABLES
                or request['variable'] != VARIABLES[record['kind']] or 'grid' in request
                or request['data_format'] != 'netcdf' or request['download_format'] != 'unarchived'
                or request['time'] != [f'{h:02d}:00' for h in range(0, 24, 3)]):
            raise ValueError('Unsupported boundary request; formal inventory must be reviewed')
        record['request_sha256'] = request_hash(request)
        if record['request_sha256'] in identities:
            raise ValueError('Duplicate request payload in inventory')
        identities.add(record['request_sha256'])
    return result


def prepare(record):
    target = record['target']
    folder = target.parent
    folder.mkdir(parents=True, exist_ok=True)
    request_path = folder / 'request.json'
    evidence = {k: v for k, v in record.items() if k != 'target'}
    evidence.update({'schema_version': 'p4-02-boundary-request-v1',
                     'target': target.relative_to(ROOT).as_posix()})
    if request_path.exists():
        if read(request_path) != evidence:
            raise ValueError('Existing target has another request; refusing to overwrite')
    else:
        write(request_path, evidence)
    status_path = folder / 'download_status.json'
    if not status_path.exists():
        write(status_path, {'status': 'prepared_not_submitted', 'updated_utc': now(),
                           'request_sha256': record['request_sha256']})
    return status_path


def verify_file(path, record):
    if not path.is_file() or not path.stat().st_size or zipfile.is_zipfile(path):
        raise ValueError('Not a nonempty unarchived NetCDF file')
    with xr.open_dataset(path, engine='h5netcdf') as source:
        ds = source.load()
    time_name = 'valid_time' if 'valid_time' in ds.coords else 'time'
    request = record['request']
    expected = pd.DatetimeIndex(sorted(pd.Timestamp(f'{y}-{m}-{d}T{t}:00')
        for y in request['year'] for m in request['month'] for d in request['day'] for t in request['time']))
    actual = pd.DatetimeIndex(ds[time_name].values)
    if not actual.equals(expected):
        raise ValueError('Actual UTC time coverage differs from original request')
    step = record['native_grid_degrees']
    north, west, south, east = request['area']
    latitude = np.arange(north, south - step / 2, -step)
    longitude = np.arange(west, east + step / 2, step)
    for coord, values in [('latitude', latitude), ('longitude', longitude)]:
        if not np.array_equal(ds[coord].values, values):
            raise ValueError('Actual native grid differs: ' + coord)
    names = ['u10', 'v10'] if record['kind'] == 'wind' else ['swh']
    for name in names:
        if name not in ds or ds[name].dims != (time_name, 'latitude', 'longitude'):
            raise ValueError('Missing variable or unexpected dimensions: ' + name)
        units = ds[name].attrs.get('units')
        if units not in (('m s**-1', 'm/s', 'm s-1') if record['kind'] == 'wind' else ('m',)):
            raise ValueError('Unexpected units: ' + name)
    if record['kind'] == 'wave' and np.any(np.isfinite(ds.swh.values) & (ds.swh.values < 0)):
        raise ValueError('Negative wave height')
    return {'status': 'passed', 'verified_utc': now(), 'bytes': path.stat().st_size,
            'sha256': digest(path), 'actual_times': len(actual),
            'first_utc': actual[0].isoformat() + 'Z', 'last_utc': actual[-1].isoformat() + 'Z',
            'latitude': latitude.tolist(), 'longitude': longitude.tolist(),
            'native_grid_degrees': step, 'grid_policy': 'no_interpolation',
            'variables': {n: {'units': ds[n].attrs['units'], 'shape': list(ds[n].shape),
                             'finite_count': int(np.isfinite(ds[n].values).sum())} for n in names}}


def receive(remote, record, status):
    """下载到独立 .part；验证原始时间、网格和单位后无覆盖地发布。"""
    final = record['target']
    stage = final.with_name(final.name + '.' + uuid.uuid4().hex + '.part')
    status.update(status='downloading', partial_path=stage.relative_to(ROOT).as_posix(), updated_utc=now())
    write(final.parent / 'download_status.json', status)
    remote.download(str(stage))
    verification = verify_file(stage, record)
    # hard link 失败即保留 .part；已有 final 绝不会被替换。
    os.link(stage, final)
    stage.unlink()
    status.update(status='verified', updated_utc=now(), path=final.relative_to(ROOT).as_posix(),
                  sha256=verification['sha256'], verification=verification)
    status.pop('partial_path', None)
    write(final.parent / 'download_status.json', status)
    return status


def client_for(timeout=30):
    import cdsapi
    if not 1 <= timeout <= 60:
        raise ValueError('Network timeout must be between 1 and 60 seconds')
    return cdsapi.Client(quiet=True, progress=False, delete=False, timeout=timeout,
                         retry_max=1, sleep_max=1).client


def remote_record(remote, record):
    details = remote.json
    if (details.get('processID') != DATASET or
            details['metadata']['request']['ids'] != record['request']):
        raise ValueError('Remote request differs from recorded original payload')
    return details


def step(records, client=None, max_new_jobs=2, max_active_jobs=2, timeout=30):
    if not 0 <= max_new_jobs <= 2 or not 1 <= max_active_jobs <= 2:
        raise ValueError('At most two newly submitted/active server jobs are allowed')
    status_paths = {r['request_sha256']: prepare(r) for r in records}
    outcome = {'schema_version': 'p4-02-boundary-download-v1', 'started_utc': now(),
               'request_count': len(records), 'submitted_this_step': 0,
               'submission_attempts_this_step': 0, 'records': []}
    pending = []
    for record in records:
        path = status_paths[record['request_sha256']]
        status = read(path)
        if record['target'].exists():
            try:
                verification = verify_file(record['target'], record)
                if status.get('sha256') and status['sha256'] != verification['sha256']:
                    raise ValueError('Existing final file changed; refusing overwrite or adoption')
                status.update(status='verified', updated_utc=now(), verification=verification,
                              sha256=verification['sha256'], path=record['target'].relative_to(ROOT).as_posix())
                if (status.get('batch_assignment_ref') and not status.get('request_id') and
                        status.get('source_origin') != 'derived_exact_time_subset'):
                    # 母切片可能已写文件但尚未落盘派生链；QC不替代来源核验。
                    status['status'] = 'waiting_for_batch_verification'
            except Exception as error:
                status.update(status='existing_file_rejected', updated_utc=now(), **safe_error(error))
            write(path, status)
        else:
            pending.append(record)
    if pending:
        try:
            client = client or client_for(timeout)
            active_jobs = client.get_jobs(limit=100, sortby='-created', status=['accepted', 'running']).json['jobs']
            jobs = client.get_jobs(limit=100, sortby='-created', status=['accepted', 'running', 'successful']).json['jobs']
            jobs = list({j['jobID']: j for j in [*jobs, *active_jobs]}.values())
            active_ids = {j['jobID'] for j in active_jobs if j.get('status') in ACTIVE}
            active_count = len(active_ids)
            newly_reserved_ids = set()
            # 崩溃可能发生在提交后、保存任务号前；扫描原请求以避免重排队。
            cache_path = STATE / 'remote_request_cache.json'
            cache = read(cache_path) if cache_path.exists() else {}
            wanted = {r['request_sha256'] for r in records}
            recovered = {}
            for job in sorted(jobs, key=lambda j: (j['status'] not in ACTIVE, j.get('created', ''))):
                if job.get('processID') != DATASET:
                    continue
                jid = job['jobID']
                if jid not in cache:
                    remote = client.get_remote(jid)
                    details = remote.json
                    cache[jid] = {'request_sha256': request_hash(details['metadata']['request']['ids'])}
                    write(cache_path, cache)
                key = cache[jid]['request_sha256']
                if key in wanted and key not in recovered:
                    recovered[key] = jid
            new_submission_blocked = any(
                read(status_paths[r['request_sha256']]).get('submission_intent') and
                not (read(status_paths[r['request_sha256']]).get('request_id') or recovered.get(r['request_sha256']))
                for r in pending)
            for record in pending:
                path = status_paths[record['request_sha256']]
                status = read(path)
                try:
                    jid = status.get('request_id') or recovered.get(record['request_sha256'])
                    if not jid:
                        if status.get('submission_intent'):
                            raise ValueError('Previous submission has uncertain outcome; locate original task before any resubmission')
                        assignment = status.get('batch_assignment_ref')
                        if assignment:
                            from src.member_b.stage3_handoff_reader import safe_path
                            plan_path = safe_path(ROOT, assignment['path'])
                            if digest(plan_path) != assignment['sha256']:
                                raise ValueError('Assigned batch plan changed; refusing annual submission')
                            plan = read(plan_path)
                            targets = {(row['target'], row['request_sha256']) for row in plan['annual_targets']}
                            if (record['target'].relative_to(ROOT).as_posix(), record['request_sha256']) not in targets:
                                raise ValueError('Annual request is absent from assigned batch plan')
                            status.update(status='waiting_for_batch', updated_utc=now())
                            write(path, status)
                            continue
                        if (new_submission_blocked or outcome['submission_attempts_this_step'] >= max_new_jobs
                                or active_count >= max_active_jobs):
                            status.update(status='waiting_for_capacity', updated_utc=now())
                            write(path, status)
                            continue
                        status.update(status='submitting', submission_intent=now(),
                                      request_sha256=record['request_sha256'])
                        write(path, status)
                        outcome['submission_attempts_this_step'] += 1
                        active_count += 1  # 即使服务已接受后连接中断，也占用本步名额。
                        remote = client.submit(DATASET, record['request'])
                        jid = remote.request_id
                        newly_reserved_ids.add(jid)
                        status.update(status='submitted', request_id=jid, submitted_utc=now(),
                                      updated_utc=now(), request_sha256=record['request_sha256'])
                        write(path, status)
                        outcome['submitted_this_step'] += 1
                        print(record['purpose'], record['kind'], 'submitted', jid, flush=True)
                    remote = client.get_remote(jid)
                    details = remote_record(remote, record)
                    state = details['status']
                    status.update(request_id=jid, remote_status=state, updated_utc=now())
                    if state == 'successful':
                        receive(remote, record, status)
                        active_count = max(0, active_count - int(jid in active_ids or jid in newly_reserved_ids))
                        active_ids.discard(jid)
                        newly_reserved_ids.discard(jid)
                        print(record['purpose'], record['kind'], 'verified', flush=True)
                    elif state in ACTIVE:
                        status['status'] = 'waiting_for_cds'
                        write(path, status)
                        print(record['purpose'], record['kind'], state, jid, flush=True)
                    else:
                        diagnostic = safe_error(RuntimeError(str(details.get('message', 'Remote job terminated'))))
                        status.update(status='remote_terminal_state', **diagnostic)
                        write(path, status)
                except Exception as error:
                    if status.get('submission_intent') and not status.get('request_id'):
                        new_submission_blocked = True
                    status.update(status='blocked', updated_utc=now(), **safe_error(error))
                    write(path, status)
                    print(record['purpose'], record['kind'], 'blocked', status['error_category'], flush=True)
        except Exception as error:
            outcome.update(status='blocked', **safe_error(error))
    for record in records:
        status = read(status_paths[record['request_sha256']])
        outcome['records'].append({'purpose': record['purpose'], 'kind': record['kind'],
                                  'target': record['target'].relative_to(ROOT).as_posix(), **status})
    count = sum(r['status'] == 'verified' for r in outcome['records'])
    blocked = sum(r['status'] in {'blocked', 'existing_file_rejected', 'remote_terminal_state'}
                  for r in outcome['records'])
    active = any(r['status'] in {'submitted', 'downloading', 'waiting_for_cds'} for r in outcome['records'])
    outcome.update(verified_count=count, blocked_count=blocked, finished_utc=now())
    outcome.setdefault('status', 'complete' if count == len(records) else 'blocked' if blocked and not active else 'pending')
    outcome['resume_command'] = '.\\.venv-wind\\Scripts\\python.exe -m src.member_a.download_p4_02_boundary --step'
    write(STATE / 'status.json', outcome)
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--group', choices=['priority', 'spatial', 'all'], default='priority')
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--step', action='store_true')
    parser.add_argument('--max-new-jobs', type=int, default=2)
    parser.add_argument('--max-active-jobs', type=int, default=2)
    parser.add_argument('--timeout', type=int, default=30)
    args = parser.parse_args()
    if not (args.prepare or args.step):
        parser.error('select --prepare or --step; no scheduler or background task is installed')
    records = plans(args.group)
    with lock():
        if args.step:
            result = step(records, max_new_jobs=args.max_new_jobs,
                          max_active_jobs=args.max_active_jobs, timeout=args.timeout)
            result['resume_command'] += ' --group ' + args.group
            write(STATE / 'status.json', result)
            print(json.dumps({k: v for k, v in result.items() if k != 'records'}, ensure_ascii=False), flush=True)
        else:
            for record in records:
                prepare(record)
            print(json.dumps({'status': 'prepared_not_submitted', 'requests': len(records)}))


if __name__ == '__main__':
    main()
