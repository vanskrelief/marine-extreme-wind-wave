"""P4-02 多年份母请求及严格年度派生；两母job不冒充39个年度job。"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import uuid

import numpy as np
import pandas as pd
import xarray as xr

from . import download_p4_02_boundary as original
from ..member_b.stage3_handoff_reader import canonical_id, safe_path

ROOT = original.ROOT
SCHEMA = 'p4-spatial-batch-v1.0'
BASE = 'data/raw/era5/p4_02_spatial_batch'
PLAN = BASE + '/plan.json'
YEARS = {'wind': list(range(2002, 2021)), 'wave': list(range(2001, 2021))}


class _NeedsAttention(ValueError):
    pass


def _ref(root, path):
    return {'path': Path(path).relative_to(root).as_posix(), 'sha256': original.digest(path)}


def _checked(root, ref):
    path = safe_path(root, ref['path'])
    if not path.is_file() or original.digest(path) != ref['sha256']:
        raise ValueError('batch source hash mismatch: ' + ref['path'])
    return path


def _immutable(path, value):
    if path.exists():
        if original.read(path) != value:
            raise ValueError('immutable batch artifact differs: ' + str(path))
    else:
        original.write(path, value)


def _configuration(root):
    root = Path(root).resolve()
    if root != Path(original.ROOT).resolve():
        raise ValueError('batch root must match configured original downloader root')
    return root


def _logical_records():
    return original.plans('all')


def _prepare_unlocked(root):
    logical = _logical_records()
    selected = [r for r in logical if r['purpose'] == 'spatial_reference_2001_2020_calendar_september_P95'
                and int(r['request']['year'][0]) in YEARS[r['kind']]]
    expected = {(kind, year) for kind, years in YEARS.items() for year in years}
    actual = {(r['kind'], int(r['request']['year'][0])) for r in selected}
    if actual != expected or len(selected) != 39:
        raise ValueError('batch plan requires exactly wind2002-2020 and wave2001-2020 logical sources')
    code = Path(__file__).resolve()
    code_sha = original.digest(code)
    code_path = safe_path(root, BASE + '/implementation/' + code_sha + '/download_p4_02_spatial_batch.py')
    code_path.parent.mkdir(parents=True, exist_ok=True)
    if code_path.exists():
        if code_path.read_bytes() != code.read_bytes():
            raise ValueError('batch implementation archive changed')
    else:
        code_path.write_bytes(code.read_bytes())
    groups = []
    for kind, years in YEARS.items():
        records = sorted([r for r in selected if r['kind'] == kind], key=lambda r: r['request']['year'])
        prototype = records[0]['request']
        for row in records:
            if {k: v for k, v in row['request'].items() if k != 'year'} != {k: v for k, v in prototype.items() if k != 'year'}:
                raise ValueError('annual logical requests differ outside year')
        request = {**prototype, 'year': [str(y) for y in years]}
        request_sha = original.request_hash(request)
        folder = BASE + '/mothers/' + kind + '-' + request_sha[:16]
        groups.append({'dataset': original.DATASET, 'kind': kind, 'request': request,
            'request_sha256': request_sha, 'native_grid_degrees': records[0]['native_grid_degrees'],
            'target': folder + '/source.nc', 'request_path': folder + '/request.json',
            'status_path': folder + '/download_status.json', 'manifest_path': folder + '/manifest.json',
            'logical_sources': [{'year': int(row['request']['year'][0]), 'target': row['target'].relative_to(root).as_posix(),
                'request_sha256': row['request_sha256']} for row in records]})
    identity = {'schema_version': SCHEMA, 'inventory_ref': _ref(root, original.INVENTORY),
                'implementation_ref': _ref(root, code_path), 'groups': groups,
                'policy': 'exact_year_time_subset_no_interpolation_no_quantization_no_fabricated_annual_job'}
    plan = {'schema_version': SCHEMA, 'status': 'frozen', 'run_id': canonical_id(identity), 'identity': identity,
            'annual_targets': [dict(row) for group in groups for row in group['logical_sources']]}
    path = safe_path(root, PLAN)
    _immutable(path, plan)
    assignment = _ref(root, path)
    for record in selected:
        status_path = original.prepare(record)
        status = original.read(status_path)
        if not status.get('request_id') and status.get('status') != 'verified':
            if status.get('batch_assignment_ref') not in (None, assignment):
                raise ValueError('annual source already assigned to another batch')
            status.update(status='waiting_for_batch', batch_assignment_ref=assignment)
            original.write(status_path, status)
    for group in groups:
        _immutable(safe_path(root, group['request_path']), group)
        path = safe_path(root, group['status_path'])
        if not path.exists():
            original.write(path, {'status': 'prepared_not_submitted', 'request_sha256': group['request_sha256']})
    return plan


def prepare(root=ROOT):
    root = _configuration(root)
    with original.lock():
        return _prepare_unlocked(root)


def _read_plan(root):
    path = safe_path(root, PLAN)
    plan = original.read(path)
    if (plan.get('schema_version') != SCHEMA or plan.get('status') != 'frozen' or
            plan.get('run_id') != canonical_id(plan.get('identity'))):
        raise ValueError('invalid frozen batch plan identity')
    _checked(root, plan['identity']['inventory_ref'])
    _checked(root, plan['identity']['implementation_ref'])
    return plan


def _signature(path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def verify_cached_parents(root, cache):
    """在一次顶层扫描结束时重验全部父引用，包括大母文件的完整SHA。"""
    root = Path(root).resolve()
    refs = {}
    for key, entry in cache.items():
        if isinstance(key, tuple) and key and key[0] == 'p4-batch-mother':
            for ref in entry['parent_refs']:
                if ref['path'] in refs and refs[ref['path']] != ref:
                    raise ValueError('cached mother references mix different source versions')
                refs[ref['path']] = ref
    for ref in refs.values():
        _checked(root, ref)
    return list(refs.values())


def _verify_mother(root, manifest_ref, cache=None):
    key = ('p4-batch-mother', manifest_ref['path'], manifest_ref['sha256'])
    if cache is not None and key in cache:
        saved = cache[key]
        for ref in saved['parent_refs']:
            path = safe_path(root, ref['path'])
            if _signature(path) != saved['signatures'][ref['path']]:
                raise ValueError('cached mother source changed during source scan: ' + ref['path'])
            # Small manifests/requests/code remain cheap to hash. The caller rehashes
            # parent_source_refs at scan end, including the large immutable data file.
            if ref['path'] != saved['large_file_path']:
                _checked(root, ref)
        return saved['value']
    manifest = original.read(_checked(root, manifest_ref))
    identity = manifest.get('identity', {})
    if manifest.get('status') != 'complete' or manifest.get('schema_version') != SCHEMA or manifest.get('run_id') != canonical_id(identity):
        raise ValueError('invalid mother manifest')
    plan = original.read(_checked(root, identity['plan_ref']))
    if plan.get('run_id') != canonical_id(plan.get('identity')):
        raise ValueError('mother plan identity mismatch')
    _checked(root, plan['identity']['inventory_ref'])
    _checked(root, plan['identity']['implementation_ref'])
    group = original.read(_checked(root, identity['request_ref']))
    if (group not in plan['identity']['groups'] or group['dataset'] != original.DATASET or
            group['request_sha256'] != original.request_hash(group['request']) or
            identity['implementation_ref'] != plan['identity']['implementation_ref']):
        raise ValueError('mother request differs from frozen batch plan')
    if [int(y) for y in group['request']['year']] != YEARS[group['kind']]:
        raise ValueError('mother has unexpected year set')
    job = identity.get('request_id')
    try:
        uuid.UUID(job)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError('mother lacks actual request ID') from exc
    receipt = identity['remote_evidence']
    if (receipt.get('request_id') != job or receipt.get('processID') != original.DATASET or
            receipt.get('request_sha256') != group['request_sha256'] or receipt.get('status') != 'successful'):
        raise ValueError('mother job receipt does not match request')
    file_path = _checked(root, identity['file_ref'])
    if identity['file_ref']['path'] != group['target']:
        raise ValueError('mother file path differs from request target')
    qc = original.verify_file(file_path, group)
    if qc['sha256'] != identity['verification']['sha256']:
        raise ValueError('mother QC changed')
    with xr.open_dataset(file_path, engine='h5netcdf') as opened:
        dataset = opened.load()
    value = (manifest, group, dataset)
    if cache is not None:
        refs = [manifest_ref, identity['plan_ref'], identity['request_ref'], identity['file_ref'],
                identity['implementation_ref'], plan['identity']['inventory_ref']]
        cache[key] = {'value': value, 'parent_refs': refs, 'large_file_path': identity['file_ref']['path'],
                      'signatures': {ref['path']: _signature(safe_path(root, ref['path'])) for ref in refs}}
    return value


def _slice_equal(child, mother, year):
    time = 'valid_time' if 'valid_time' in mother.coords else 'time'
    expected = pd.date_range(f'{year}-09-01', periods=240, freq='3h')
    try:
        selected = mother.sel({time: expected.values})
    except KeyError as exc:
        raise ValueError('mother does not contain complete requested child year') from exc
    for name in (time, 'latitude', 'longitude'):
        if not np.array_equal(child[name].values, selected[name].values):
            raise ValueError('derived coordinate/time differs from exact mother slice')
    if set(child.data_vars) != set(selected.data_vars):
        raise ValueError('derived variables differ from mother slice')
    for name in selected.data_vars:
        a, b = child[name].values, selected[name].values
        if a.dtype != b.dtype or not np.array_equal(a, b, equal_nan=True):
            raise ValueError('derived values/dtype differ from exact mother slice: ' + name)
    return selected


def verify_derived_source(root, year_path, request, status, cache=None):
    """校验年度母链并返回可传入spatial identity的出处；cache仅限一次顶层扫描。"""
    root, year_path = Path(root).resolve(), Path(year_path)
    own_cache = cache is None
    cache = {} if cache is None else cache
    if not year_path.is_absolute():
        year_path = safe_path(root, year_path.as_posix())
    if status.get('source_origin') != 'derived_exact_time_subset' or status.get('request_id'):
        raise ValueError('derived year must not impersonate an annual CDS job')
    derivation_ref = status['derivation_ref']
    derivation = original.read(_checked(root, derivation_ref))
    if derivation.get('schema_version') != SCHEMA or derivation.get('source_origin') != 'derived_exact_time_subset':
        raise ValueError('invalid yearly derivation evidence')
    logical_ref = derivation['logical_request_ref']
    if original.read(_checked(root, logical_ref)) != request:
        raise ValueError('derived logical request differs from recorded original annual request')
    year = int(request['request']['year'][0])
    if len(request['request']['year']) != 1 or year != derivation['year']:
        raise ValueError('derived source assigned to wrong year')
    if request['request_sha256'] != original.request_hash(request['request']):
        raise ValueError('annual logical request hash mismatch')
    manifest, group, mother = _verify_mother(root, derivation['parent_manifest_ref'], cache)
    identity = manifest['identity']
    logical = {'year': year, 'target': year_path.relative_to(root).as_posix(), 'request_sha256': request['request_sha256']}
    if logical not in group['logical_sources']:
        raise ValueError('year target/request is not uniquely assigned to mother plan')
    expected = {**request['request'], 'year': group['request']['year']}
    if expected != group['request'] or request['kind'] != group['kind'] or request['native_grid_degrees'] != group['native_grid_degrees']:
        raise ValueError('mother variables/area/time/grid differ from child logical payload')
    if (status.get('parent_job_id') != identity['request_id'] or derivation['parent_job_id'] != identity['request_id'] or
            derivation['parent_request_ref'] != identity['request_ref'] or
            derivation['parent_file_ref'] != identity['file_ref'] or
            derivation['implementation_ref'] != manifest['identity']['implementation_ref'] or
            status.get('batch_assignment_ref') != identity['plan_ref'] or
            request.get('target') != logical['target']):
        raise ValueError('derived mother job/source references disagree')
    _checked(root, derivation['implementation_ref'])
    if (derivation['child_file_ref']['path'] != year_path.relative_to(root).as_posix() or
            _checked(root, derivation['child_file_ref']) != year_path or
            status['sha256'] != derivation['child_file_ref']['sha256']):
        raise ValueError('derived year file/status hash differs')
    qc = original.verify_file(year_path, request)
    with xr.open_dataset(year_path, engine='h5netcdf') as opened:
        _slice_equal(opened.load(), mother, year)
    if qc['sha256'] != derivation['verification']['sha256']:
        raise ValueError('derived QC mismatch')
    if own_cache:
        verify_cached_parents(root, cache)
    return {'source_origin': 'derived_exact_time_subset', 'derivation_ref': derivation_ref,
            'parent_source_refs': [derivation['parent_manifest_ref'], identity['request_ref'], identity['file_ref'],
                                   identity['plan_ref'], identity['implementation_ref'],
                                   original.read(_checked(root, identity['plan_ref']))['identity']['inventory_ref']],
            'parent_job_id': identity['request_id'], 'logical_request_submitted_as_annual_job': False,
            'exact_decoded_subset_verified': True}


def _receive_unlocked(root, group, remote, status):
    details = original.remote_record(remote, group)
    if details['status'] != 'successful' or status['request_id'] != remote.request_id:
        raise ValueError('mother response is not successful for its recorded job')
    target = safe_path(root, group['target'])
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        stage = target.with_name(target.name + '.' + uuid.uuid4().hex + '.part')
        remote.download(str(stage))
        original.verify_file(stage, group)
        import os
        os.link(stage, target)
        stage.unlink()
    qc = original.verify_file(target, group)
    identity = {'schema_version': SCHEMA, 'plan_ref': _ref(root, safe_path(root, PLAN)),
                'request_ref': _ref(root, safe_path(root, group['request_path'])),
                'file_ref': _ref(root, target), 'request_id': status['request_id'],
                'implementation_ref': _read_plan(root)['identity']['implementation_ref'],
                'verification': qc, 'remote_evidence': {'request_id': status['request_id'],
                    'processID': details['processID'], 'request_sha256': group['request_sha256'], 'status': 'successful'}}
    path = safe_path(root, group['manifest_path'])
    if path.exists():
        _verify_mother(root, _ref(root, path))
    else:
        _immutable(path, {'schema_version': SCHEMA, 'status': 'complete', 'identity': identity, 'run_id': canonical_id(identity)})
    status.update(status='verified', sha256=qc['sha256'], verification=qc, manifest_ref=_ref(root, path))
    original.write(safe_path(root, group['status_path']), status)


def _split_unlocked(root, group):
    manifest_ref = _ref(root, safe_path(root, group['manifest_path']))
    cache = {}
    manifest, _, mother = _verify_mother(root, manifest_ref, cache)
    by_target = {r['target'].relative_to(root).as_posix(): r for r in _logical_records()}
    count = 0
    for logical in group['logical_sources']:
        record = by_target[logical['target']]
        if record['request_sha256'] != logical['request_sha256']:
            raise ValueError('logical annual plan changed')
        path = safe_path(root, logical['target'])
        status_path = original.prepare(record)
        status = original.read(status_path)
        if path.exists():
            original.verify_file(path, record)
            if status.get('source_origin') == 'derived_exact_time_subset':
                verify_derived_source(root, path, original.read(path.parent / 'request.json'), status, cache=cache)
                continue
            elif status.get('status') == 'verified':
                try:
                    uuid.UUID(status.get('request_id'))
                except (ValueError, TypeError, AttributeError) as exc:
                    raise ValueError('batch-owned verified year requires actual annual job or complete derived mother chain') from exc
                if status.get('sha256') != original.digest(path) or status.get('parent_job_id') or status.get('derivation_ref'):
                    raise ValueError('direct annual source has mixed or changed provenance')
                continue
            elif status.get('request_id') or status.get('batch_assignment_ref') != manifest['identity']['plan_ref']:
                raise ValueError('existing annual file is not a verified preserved direct source')
        if status.get('request_id'):
            raise ValueError('refusing derived takeover of an already submitted annual job')
        time = 'valid_time' if 'valid_time' in mother.coords else 'time'
        selected = mother.sel({time: pd.date_range(f'{logical["year"]}-09-01', periods=240, freq='3h').values}).copy(deep=True)
        stage = path if path.exists() else path.with_name(path.name + '.' + uuid.uuid4().hex + '.part')
        if not path.exists():
            selected.to_netcdf(stage, engine='h5netcdf', encoding={name: {'dtype': selected[name].dtype,
                'zlib': True, 'complevel': 1} for name in selected.data_vars})
        qc = original.verify_file(stage, record)
        with xr.open_dataset(stage, engine='h5netcdf') as opened:
            _slice_equal(opened.load(), mother, logical['year'])
        if stage != path:
            import os
            os.link(stage, path)
            stage.unlink()
        request_path = path.parent / 'request.json'
        derivation = {'schema_version': SCHEMA, 'source_origin': 'derived_exact_time_subset',
            'year': logical['year'], 'logical_request_ref': _ref(root, request_path),
            'parent_manifest_ref': manifest_ref, 'parent_job_id': manifest['identity']['request_id'],
            'parent_request_ref': manifest['identity']['request_ref'], 'parent_file_ref': manifest['identity']['file_ref'],
            'implementation_ref': manifest['identity']['implementation_ref'], 'child_file_ref': _ref(root, path),
            'verification': qc, 'decoded_subset_comparison': 'exact_values_dtype_coordinates_and_nan_missingness_no_tolerance'}
        derivation_path = path.parent / 'derivation.json'
        if derivation_path.exists():
            previous = original.read(derivation_path)
            if {k:v for k,v in previous.items() if k!='verification'} != {k:v for k,v in derivation.items() if k!='verification'}:
                raise ValueError('existing annual derivation differs from frozen mother/slice')
        else:
            _immutable(derivation_path, derivation)
        status.update(status='verified', source_origin='derived_exact_time_subset', sha256=qc['sha256'],
            verification=qc, parent_job_id=manifest['identity']['request_id'], derivation_ref=_ref(root, derivation_path),
            batch_assignment_ref=_ref(root, safe_path(root, PLAN)))
        status.pop('request_id', None)
        original.write(status_path, status)
        count += 1
    verify_cached_parents(root, cache)
    return count


def receive(kind, remote, *, root=ROOT):
    root = _configuration(root)
    with original.lock():
        group = next(g for g in _read_plan(root)['identity']['groups'] if g['kind'] == kind)
        status = original.read(safe_path(root, group['status_path']))
        _receive_unlocked(root, group, remote, status)
        return _split_unlocked(root, group)


def split(kind, *, root=ROOT):
    root = _configuration(root)
    with original.lock():
        group = next(g for g in _read_plan(root)['identity']['groups'] if g['kind'] == kind)
        return _split_unlocked(root, group)


def step(root=ROOT, *, max_new_jobs=2, max_active_jobs=2, client=None, timeout=30):
    root = _configuration(root)
    if not 0 <= max_new_jobs <= 2 or not 1 <= max_active_jobs <= 2:
        raise ValueError('at most two newly submitted/active jobs')
    with original.lock():
        plan = _prepare_unlocked(root)
        client = client or original.client_for(timeout)
        # 原step不加锁；共享本次lock，仅收取既有job，不提交受管年度任务。
        original_result = original.step(_logical_records(), client=client, max_new_jobs=0,
            max_active_jobs=max_active_jobs, timeout=timeout)
        jobs = client.get_jobs(limit=100, sortby='-created', status=['accepted', 'running', 'successful']).json['jobs']
        active_jobs = client.get_jobs(limit=100, sortby='-created', status=['accepted', 'running']).json['jobs']
        active_ids = {job['jobID'] for job in active_jobs if job['status'] in original.ACTIVE}
        active = len(active_ids)
        recovered = {}
        for job in sorted(jobs, key=lambda j: (j['status'] not in original.ACTIVE, j.get('created', ''))):
            if job.get('processID') != original.DATASET:
                continue
            remote = client.get_remote(job['jobID'])
            details = remote.json
            key = original.request_hash(details['metadata']['request']['ids'])
            recovered.setdefault(key, job['jobID'])
        submitted, created, attempted = 0, 0, 0
        submission_uncertain = (original_result.get('status') == 'needs_attention' or any(
            row.get('submission_intent') and not row.get('request_id')
            for row in original_result.get('records', [])))
        # Inspect every mother before submitting any of them; an unresolved intent
        # on the second group also closes the first group's submission budget.
        for group in plan['identity']['groups']:
            prior = original.read(safe_path(root, group['status_path']))
            if prior.get('submission_intent') and not prior.get('request_id') and group['request_sha256'] not in recovered:
                submission_uncertain = True
        mothers = []
        for group in plan['identity']['groups']:
            path = safe_path(root, group['status_path'])
            status = original.read(path)
            try:
                if safe_path(root, group['manifest_path']).exists():
                    _verify_mother(root, _ref(root, safe_path(root, group['manifest_path'])))
                    status['status'] = 'verified'
                    created += _split_unlocked(root, group)
                else:
                    job = status.get('request_id') or recovered.get(group['request_sha256'])
                    if not job and status.get('submission_intent'):
                        raise _NeedsAttention('previous mother submission has intent but no recoverable ID; reconcile CDS request before retry')
                    submitted_now = False
                    if (not job and not submission_uncertain and attempted < max_new_jobs and active < max_active_jobs):
                        status['submission_intent'] = {'request_sha256': group['request_sha256'],
                            'recorded_utc': original.now(), 'state': 'before_submit_request_id_not_yet_known'}
                        original.write(path, status)
                        # The server may accept the request before the client times out.
                        # Reserve capacity and attempt budget before crossing that boundary.
                        attempted += 1
                        active += 1
                        submitted_now = True
                        remote = client.submit(original.DATASET, group['request'])
                        job = remote.request_id
                        submitted += 1
                    if job:
                        status['request_id'] = job
                        if status.get('submission_intent'):
                            status['submission_intent']['state'] = 'request_id_persisted'
                        original.write(path, status)  # 保存ID先于远程状态读取。
                        remote = client.get_remote(job)
                        details = original.remote_record(remote, group)
                        status['remote_status'] = details['status']
                        if details['status'] == 'successful':
                            _receive_unlocked(root, group, remote, status)
                            active -= int(submitted_now or job in active_ids)
                            created += _split_unlocked(root, group)
                        elif details['status'] in original.ACTIVE:
                            status['status'] = 'waiting_for_cds'
                        else:
                            status['status'] = 'remote_terminal_state'
                    else:
                        status['status'] = 'waiting_for_capacity'
            except Exception as error:
                uncertain = isinstance(error, _NeedsAttention) or bool(status.get('submission_intent') and not status.get('request_id'))
                submission_uncertain = submission_uncertain or uncertain
                status.update(status='needs_attention' if uncertain else 'blocked',
                              **original.safe_error(error))
            original.write(path, status)
            mothers.append({'kind': group['kind'], **status})
        records = []
        for record in _logical_records():
            status = original.read(record['target'].parent / 'download_status.json')
            records.append({'purpose': record['purpose'], 'kind': record['kind'],
                'target': record['target'].relative_to(root).as_posix(), **status})
        verified = sum(row['status'] == 'verified' for row in records)
        mother_states = {row['status'] for row in mothers}
        if submission_uncertain or 'needs_attention' in mother_states:
            aggregate_status = 'needs_attention'
        elif mother_states & {'blocked', 'remote_terminal_state'}:
            aggregate_status = 'blocked'
        elif verified == len(records) and len(mothers) == 2 and mother_states == {'verified'}:
            aggregate_status = 'complete'
        else:
            aggregate_status = 'pending'
        result = {'schema_version': SCHEMA, 'request_count': len(records), 'verified_count': verified,
            'submitted_this_step': submitted, 'finished_utc': original.now(), 'records': records,
            'status': aggregate_status,
            'batch_summary': {'physical_mother_request_count': 2, 'mothers': mothers,
                'submission_attempts_this_step': attempted, 'unresolved_submission_intent': submission_uncertain,
                'derived_annual_files_created_this_step': created, 'logical_files_not_physical_job_count': True},
            'original_step_status': original_result.get('status')}
        original.write(safe_path(root, BASE + '/status.json'), result)
        original.write(original.STATE / 'status.json', result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--prepare', action='store_true')
    action.add_argument('--step', action='store_true')
    action.add_argument('--split', choices=['wind', 'wave'])
    parser.add_argument('--max-new-jobs', type=int, default=2)
    parser.add_argument('--max-active-jobs', type=int, default=2)
    parser.add_argument('--timeout', type=int, default=30)
    args = parser.parse_args()
    if args.prepare:
        result = prepare()
    elif args.split:
        result = {'derived_files_created': split(args.split)}
    else:
        result = step(max_new_jobs=args.max_new_jobs, max_active_jobs=args.max_active_jobs, timeout=args.timeout)
    print(json.dumps({k: v for k, v in result.items() if k != 'records'}, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
