"""单次恢复 10 月资料：复用 CDS 任务，串行提交，限流后退避。

保留原始请求契约和核查规则；本程序不修改已发布月份的下载脚本。
凭据仅由 cdsapi 读取，状态和日志不包含密钥。
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from datetime import datetime, timezone
import json
import time
import zipfile

import cdsapi
from requests.exceptions import ConnectionError, HTTPError, Timeout
from src.member_a.trial_download_climatology import (
    DATASET, prepare, raw_folder, save_json, sha256, verify,
)
from src.member_a.download_climatology_month import write_coverage

OUTPUT = ROOT / 'outputs/member_A_october_baseline_20261011'
PROGRESS = OUTPUT / 'download_recovery_status.json'
YEARS = list(range(2001, 2021))
ACTIVE = ('accepted', 'running')


def now():
    return datetime.now(timezone.utc).isoformat()


def retryable(error):
    message = str(error).lower()
    if 'number queued requests' in message or 'temporarily limited' in message:
        return True
    if isinstance(error, (ConnectionError, Timeout)):
        return True
    response = getattr(error, 'response', None)
    return response is not None and (response.status_code in (408, 429) or response.status_code >= 500)


def verified_years():
    result = []
    for year in YEARS:
        p = raw_folder(year, 10) / 'trial_verification.json'
        if p.exists():
            d = json.loads(p.read_text(encoding='utf-8'))
            if d.get('status') == 'passed' and d.get('year') == year and d.get('month') == 10:
                result.append(year)
    return result


def progress(stage, **extra):
    files = sum((raw_folder(y, 10)/k/f'era5_{y}10_{k}.nc').exists()
                for y in YEARS for k in ('wind', 'wave'))
    save_json(PROGRESS, dict(stage=stage, updated_at_utc=now(), downloaded_files=files,
                             expected_files=40, verified_years=verified_years(), **extra))


def pause(seconds, stage='cooldown', **extra):
    progress(stage, wait_seconds=seconds, **extra)
    # 每次睡眠最多 30 秒；状态中记录总退避时长。
    for _ in range(int(seconds // 30)):
        time.sleep(30)
    if seconds % 30:
        time.sleep(seconds % 30)


def discover(client, requests, include_successful=True):
    """只复用数据集、全部请求参数均与本批次一致的任务。"""
    statuses = [*ACTIVE, 'successful'] if include_successful else list(ACTIVE)
    jobs = client.get_jobs(limit=100, sortby='-created', status=statuses).json['jobs']
    found = {}
    # 活跃任务优先；同类任务优先较早的排队位置。
    for job in sorted(jobs, key=lambda j: (j['status'] not in ACTIVE, j.get('created', ''))):
        if job.get('processID') != DATASET or job.get('created', '') < '2026-10-10T20:30':
            continue
        remote = client.get_remote(job['jobID'])
        request = remote.request
        for key, expected in requests.items():
            if key not in found and request == expected:
                found[key] = dict(job_id=job['jobID'], status=job['status'], created=job.get('created'))
    return found


def receive(client, year, kind, request, recovered=None):
    folder = raw_folder(year, 10) / kind
    final = folder / f'era5_{year}10_{kind}.nc'
    if final.exists():
        return
    staged = folder / f'era5_{year}10_{kind}.part'
    status_path = folder / 'download_status.json'
    previous = json.loads(status_path.read_text(encoding='utf-8'))
    # 保留被拒绝的本地记录，不用新状态抹去故障证据。
    if previous.get('status') == 'failed':
        history = folder / 'recovery_failure_history.json'
        entries = json.loads(history.read_text(encoding='utf-8')) if history.exists() else []
        if previous not in entries:
            save_json(history, [*entries, previous])
    job_id = recovered['job_id'] if recovered else previous.get('job_id')
    failures = 0
    while not final.exists():
        try:
            if not job_id:
                candidates = discover(client, {(year, kind): request})
                candidate = candidates.get((year, kind))
                if candidate:
                    job_id = candidate['job_id']
                else:
                    # 已有本批次排队任务时先排空，避免继续占用队列。
                    active = client.get_jobs(limit=100, status=list(ACTIVE)).json['jobs']
                    if any(j.get('processID') == DATASET for j in active):
                        pause(60, 'waiting_for_queue_capacity', year=year, kind=kind)
                        continue
                    remote = client.submit(DATASET, request)
                    job_id = remote.request_id
            remote = client.get_remote(job_id)
            if remote.request != request or remote.collection_id != DATASET:
                raise ValueError('已有任务参数与本批次契约不符，禁止复用')
            record = dict(status='submitted', dataset=DATASET, year=year, month=10, kind=kind,
                          job_id=job_id, updated_utc=now(),
                          request_path=(folder/'request.json').relative_to(ROOT).as_posix())
            save_json(status_path, record)
            print(f'{year}-10 {kind}: reuse/wait {job_id}', flush=True)
            while True:
                state = remote.status
                progress('waiting_for_cds' if state in ACTIVE else 'receiving',
                         year=year, kind=kind, job_id=job_id, cds_status=state)
                if state == 'successful':
                    break
                if state in ACTIVE:
                    time.sleep(30)
                    continue
                # 读取正式错误信息，区分配额限制和永久的请求错误。
                remote.get_results()
                raise RuntimeError(f'Unexpected CDS state: {state}')
            remote.download(str(staged))
            if not staged.exists() or not staged.stat().st_size or zipfile.is_zipfile(staged):
                raise ValueError('CDS 返回空文件或 ZIP，不能作为 NetCDF 发布')
            staged.replace(final)
            record.update(status='downloaded_unverified', completed_utc=now(),
                          path=final.relative_to(ROOT).as_posix(), bytes=final.stat().st_size,
                          sha256=sha256(final))
            save_json(status_path, record)
            progress('downloaded', year=year, kind=kind, job_id=job_id)
            print(f'{year}-10 {kind}: received', flush=True)
        except Exception as error:
            if not retryable(error):
                progress('failed', year=year, kind=kind, job_id=job_id,
                         error_type=type(error).__name__, error=str(error)[:1000])
                raise
            # 排队配额拒绝是终态，冷却后重新提交；网络失败保留任务号。
            if 'number queued requests' in str(error).lower() or 'temporarily limited' in str(error).lower():
                job_id = None
                previous = json.loads(status_path.read_text(encoding='utf-8'))
                previous.update(status='waiting_to_retry', job_id=None, error=str(error)[:1000])
                save_json(status_path, previous)
            failures += 1
            seconds = min(300 * 2 ** min(failures - 1, 4), 3600)
            print(f'{year}-10 {kind}: transient failure, wait {seconds}s: {error}', flush=True)
            pause(seconds, year=year, kind=kind, job_id=job_id, retry_count=failures,
                  error=str(error)[:1000])


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    requests = {}
    for year in YEARS:
        _, per_year = prepare(year, 10)
        requests.update({(year, kind): value for kind, value in per_year.items()})
    client = cdsapi.Client(quiet=True, progress=False, delete=False, sleep_max=60).client
    progress('discovering_existing_jobs')
    # 将所有已有排队请求先接收，不让旧请求占队列又重新发相同请求。
    while True:
        try:
            recovered = discover(client, requests)
            break
        except Exception as error:
            if not retryable(error):
                raise
            pause(300, error=str(error)[:1000])
    save_json(OUTPUT/'recovered_job_mapping.json', [dict(year=y, kind=k, **value)
                                                 for (y, k), value in recovered.items()])
    pending = [(key, value) for key, value in recovered.items()
               if not (raw_folder(key[0], 10)/key[1]/f'era5_{key[0]}10_{key[1]}.nc').exists()]
    for (year, kind), job in sorted(pending, key=lambda item: item[1].get('created', '')):
        receive(client, year, kind, requests[(year, kind)], job)
    for year in YEARS:
        for kind in ('wind', 'wave'):
            receive(client, year, kind, requests[(year, kind)])
        verify(year, 10)
        write_coverage(YEARS, 10, {})
        progress('year_verified', year=year)
        print(f'{year}-10: PASSED', flush=True)
    progress('complete')
    save_json(ROOT/'data/raw/era5/climatology_2001_2020/month_10_batch_summary.json',
              dict(updated_utc=now(), month=10, years=YEARS, passed_years=20, total_years=20,
                   failed_years=[], coverage_file='month_10_coverage_2001_2020.csv'))


if __name__ == '__main__':
    main()
