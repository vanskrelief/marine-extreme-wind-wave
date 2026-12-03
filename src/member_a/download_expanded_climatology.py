"""Acquire the expanded ERA5 climatology, starting with the gated 2001-11 pair."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from pathlib import Path
import os
import time
import uuid
import zipfile

import numpy as np
import requests
import xarray as xr
from requests.exceptions import ChunkedEncodingError, ConnectionError, Timeout

from .download_p4_02_boundary import client_for, now, read, remote_record, safe_error, write
from .trial_download_climatology import ROOT, check_grid, check_times, open_raw, raw_folder, requests_for, sha256


CONTRACT = ROOT / 'config/member_a_expanded_climatology_v1.json'
LAT = np.arange(60., -.01, -.5)
LON = np.arange(100., 180.01, .5)
DIMS = ('valid_time', 'latitude', 'longitude')
ACTIVE = ('accepted', 'running', 'queued')
TRANSFER_BLOCK_BYTES = 4 * 1024 * 1024
# Independent CDS crops can decode the same wave field to slightly different float32 values.
WAVE_OVERLAP_ATOL_M = 1e-6
VARIABLES = {'wind': {'u10': (165, ('m s**-1', 'm/s')), 'v10': (166, ('m s**-1', 'm/s'))},
             'wave': {'swh': (140229, ('m',))}}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def relative(path):
    return path.relative_to(ROOT).as_posix()


def file_ref(path):
    return dict(path=relative(path), sha256=sha256(path))


@contextmanager
def run_lock(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / '.download.lock').open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def load_month_field(path, year, month, kind):
    source = open_raw(path)
    check_times(source, year, month, kind)
    longitude = source.longitude.values % 360
    require(len(np.unique(longitude)) == len(longitude), f'{kind}: duplicate longitude after normalization')
    source = source.assign_coords(longitude=longitude).sortby('longitude')
    spacing = .25 if kind == 'wind' else .5
    check_grid(source, np.arange(60., -.01, -spacing), np.arange(100., 180.01, spacing), kind)
    selected = source[list(VARIABLES[kind])].sel(latitude=LAT, longitude=LON)
    for name, (param, units) in VARIABLES[kind].items():
        field = selected[name]
        require(field.dims == DIMS and field.attrs.get('GRIB_paramId') == param
                and field.attrs.get('units') in units, f'{kind}: unexpected dimensions, parameter or units for {name}')
        require(np.isfinite(field.values).any() and not np.isinf(field.values).any(), f'{name}: invalid data')
        if name == 'swh':
            require(not (field.values < 0).any(), 'Wave height contains a negative value')
    return selected


def overlap_check(selected, kind, year, month):
    old_path = raw_folder(year, month) / kind / f'era5_{year}{month:02d}_{kind}.nc'
    old = open_raw(old_path)
    check_times(old, year, month, f'legacy {kind}')
    latitude, longitude = LAT[(LAT >= 20) & (LAT <= 34)], LON[(LON >= 118) & (LON <= 132)]
    old = old.sel(latitude=latitude, longitude=longitude)
    new = selected.sel(latitude=latitude, longitude=longitude)
    fields = {}
    for name in VARIABLES[kind]:
        a, b = old[name].values, new[name].values
        common = np.isfinite(a) & np.isfinite(b)
        tolerance = WAVE_OVERLAP_ATOL_M if name == 'swh' else 0.
        delta = np.abs(a[common].astype('float64') - b[common])
        fields[name] = dict(values_checked=int(a.size), dtype_matches=a.dtype == b.dtype,
                            missing_mismatches=int((np.isfinite(a) != np.isfinite(b)).sum()),
                            finite_value_mismatches=int(np.count_nonzero(delta)),
                            max_absolute_difference=float(delta.max()) if delta.size else None,
                            absolute_tolerance=tolerance, exceeds_tolerance=int((delta > tolerance).sum()))
    same_support = all(x['dtype_matches'] and not x['missing_mismatches'] for x in fields.values())
    return dict(source=file_ref(old_path), fields=fields,
                exact=same_support and all(not x['finite_value_mismatches'] for x in fields.values()),
                passed=same_support and all(not x['exceeds_tolerance'] for x in fields.values()))


def safe_retry(error):
    code = getattr(getattr(error, 'response', None), 'status_code', None)
    message = str(error).lower()
    return (isinstance(error, (ChunkedEncodingError, ConnectionError, Timeout)) or code in (408, 425, 429)
            or (code is not None and code >= 500) or 'number queued requests' in message
            or 'temporarily limited' in message)


def queue_limit(error):
    message = str(error).lower()
    return 'number queued requests' in message or 'temporarily limited' in message


class Download:
    def __init__(self, pilot_only):
        self.contract = read(CONTRACT)
        self.contract_hash = sha256(CONTRACT)
        self.raw = ROOT / self.contract['raw_root']
        self.processed = ROOT / self.contract['processed_root']
        self.audit = ROOT / self.contract['audit_root']
        self.dataset = self.contract['dataset']
        self.request_contract = {**read(ROOT / self.contract['old_climatology_contract_path']), **self.contract}
        require(self.contract['area_north_west_south_east'] == [60., 100., 0., 180.]
                and self.contract['sample_hours_utc'] == list(range(0, 24, 3))
                and self.contract['reference_years'] == [2001, 2020] and self.contract['months'] == [10, 11],
                'Unexpected expanded climatology contract')
        self.pilot = (self.contract['pilot']['year'], self.contract['pilot']['month'])
        require(self.pilot == (2001, 11) and self.contract['pilot']['expected_times'] == 240, 'Unexpected pilot')
        self.months = [self.pilot]
        if not pilot_only:
            self.months.extend((y, m) for y in range(2001, 2021) for m in (10, 11) if (y, m) != self.pilot)
        self.month_records = []
        self.active = {}

    def status(self, stage, **details):
        write(self.audit / 'download_status.json', dict(
            stage=stage, updated_at_utc=now(), expected_months=len(self.months), expected_requests=2 * len(self.months),
            verified_months=len(self.month_records), verified_requests=2 * len(self.month_records),
            pilot_passed=bool(self.month_records), active_requests=self.active, **details))

    def prepare(self, year, month, kind, request):
        task_id = f'{year}/{month:02d}/{kind}'
        folder = self.raw / task_id
        path = folder / 'request.json'
        state_path = folder / 'download_status.json'
        receipt = dict(dataset=self.dataset, request=request, contract_path=relative(CONTRACT), contract_sha256=self.contract_hash)
        if path.exists():
            require(read(path) == receipt, f'Existing request differs: {task_id}')
        else:
            write(path, receipt)
        if not state_path.exists():
            write(state_path, dict(task_id=task_id, status='prepared_not_submitted'))
        return state_path

    def recover_job(self, client, request):
        jobs = client.get_jobs(limit=30, sortby='-created', status=[*ACTIVE[:2], 'successful']).json['jobs']
        for job in jobs:
            if job.get('processID') == self.dataset:
                remote = client.get_remote(job['jobID'])
                if remote.request == request:
                    return job['jobID']
        return None

    def download_object(self, remote, job_id, task_id, staged):
        result = remote.get_results()
        size = result.content_length
        require(size > 0, f'Empty CDS object: {task_id}')
        receipt = staged.with_suffix('.part.json')
        identity = dict(job_id=job_id, total_bytes=size)
        saved = read(receipt) if receipt.exists() else {}
        if saved:
            require(all(saved.get(key) == value for key, value in identity.items()), f'Staged transfer differs: {task_id}')
        else:
            require(not staged.exists(), f'Staged transfer has no identity: {task_id}')
            write(receipt, identity)
        etag = saved.get('etag')
        offset = staged.stat().st_size if staged.exists() else 0
        require(0 <= offset <= size, f'Staged size differs: {task_id}')
        with requests.Session() as session:
            while offset < size:
                self.active[task_id].update(received_bytes=offset, expected_bytes=size)
                self.status('receiving')
                last = min(offset + TRANSFER_BLOCK_BYTES, size) - 1
                headers = {'Range': f'bytes={offset}-{last}', 'Accept-Encoding': 'identity'}
                if etag:
                    headers['If-Range'] = etag
                with session.get(result.location, headers=headers, timeout=(12, 30), stream=True) as response:
                    response.raise_for_status()
                    require(response.status_code == 206 and response.headers.get('Content-Range') == f'bytes {offset}-{last}/{size}',
                            f'Object store returned a different byte range: {task_id}')
                    actual_etag = response.headers.get('ETag')
                    require(etag is None or etag == actual_etag, f'Object ETag changed during transfer: {task_id}')
                    if actual_etag and etag is None:
                        etag = actual_etag
                        write(receipt, {**identity, 'etag': etag})
                    block = response.content
                if len(block) != last - offset + 1:
                    raise ConnectionError(f'Incomplete response body for {task_id} at byte {offset}')
                with staged.open('ab') as stream:
                    stream.write(block)
                offset = last + 1
        require(staged.stat().st_size == size, f'Incomplete staged file: {task_id}')

    def poll(self, client, request, state_path):
        state = read(state_path)
        task_id = state['task_id']
        final = state_path.parent / 'source.nc'
        if final.exists():
            digest = sha256(final)
            require(state.get('raw_sha256', digest) == digest, f'Raw hash differs: {task_id}')
            if not state.get('raw_sha256'):
                state.update(status='downloaded_unverified', raw_sha256=digest, raw_bytes=final.stat().st_size)
                write(state_path, state)
            self.active[task_id] = dict(status=state['status'], job_id=state.get('job_id'))
            return True

        job_id = state.get('job_id')
        if not job_id and state.get('submit_started_at_utc'):
            job_id = self.recover_job(client, request)
            require(job_id, f'Submission outcome uncertain; locate the original CDS job for {task_id}')
        if not job_id:
            jobs = client.get_jobs(limit=100, sortby='-created', status=['accepted', 'running']).json['jobs']
            queued = sum(job.get('processID') == self.dataset for job in jobs)
            if queued:
                state.update(status='waiting_for_capacity', last_checked_utc=now())
                write(state_path, state)
                self.active[task_id] = dict(status='waiting_for_capacity', dataset_jobs=queued)
                return False
            state.update(status='submitting', submit_started_at_utc=now())
            write(state_path, state)
            try:
                job_id = client.submit(self.dataset, request).request_id
            except Exception as error:
                response = getattr(error, 'response', None)
                # Explicit rate/capacity rejections never created a job.
                if getattr(response, 'status_code', None) == 429 or queue_limit(error):
                    state.pop('submit_started_at_utc')
                    write(state_path, state)
                raise
        if job_id != state.get('job_id'):
            state.update(status='submitted', job_id=job_id, submitted_at_utc=now())
            write(state_path, state)
            print(task_id, 'submitted/recovered', job_id, flush=True)
        remote = client.get_remote(job_id)
        details = remote_record(remote, {'request': request})
        status = details['status']
        self.active[task_id] = dict(job_id=job_id, cds_status=status)
        state.update(cds_status=status, last_checked_utc=now())
        if status in ACTIVE:
            state['status'] = 'waiting_for_cds'
            write(state_path, state)
            return False
        if status == 'rejected':
            try:
                remote.get_results()
            except Exception as error:
                if not queue_limit(error):
                    raise
                attempt = {key: value for key, value in state.items() if key != 'terminal_attempts'}
                attempts = [*state.get('terminal_attempts', []), {**attempt, **safe_error(error)}]
                write(state_path, dict(task_id=task_id, status='waiting_for_capacity',
                                       terminal_attempts=attempts, last_checked_utc=now()))
                self.active[task_id] = dict(status='waiting_for_capacity', rejected_job_id=job_id)
                return False
        require(status == 'successful', f'{task_id}: CDS job {job_id} ended as {status}')
        self.status('receiving')
        staged = final.with_suffix('.part')
        self.download_object(remote, job_id, task_id, staged)
        require(staged.is_file() and staged.stat().st_size > 0 and not zipfile.is_zipfile(staged),
                f'Expected unarchived NetCDF: {task_id}')
        digest = sha256(staged)
        staged.replace(final)
        state.update(status='downloaded_unverified', raw_sha256=digest, raw_bytes=final.stat().st_size, downloaded_at_utc=now())
        write(state_path, state)
        self.active[task_id]['status'] = 'downloaded_unverified'
        return True

    def sample_paths(self, year, month):
        target = self.processed / f'standardized/{year}/{month:02d}/samples_{year}{month:02d}.nc'
        return target, target.with_suffix('.verification.json')

    def standardize(self, year, month, states):
        target, verification = self.sample_paths(year, month)
        raw_paths = {kind: path.parent / 'source.nc' for kind, path in states.items()}
        raw_sources = {kind: file_ref(path) for kind, path in raw_paths.items()}
        receipts = {kind: read(path) for kind, path in states.items()}
        for kind, receipt in receipts.items():
            require(receipt['raw_sha256'] == raw_sources[kind]['sha256'], f'Raw receipt differs: {kind}')
        source_provenance = None
        if any('source_provenance' in receipt for receipt in receipts.values()):
            source_provenance = {kind: receipt['source_provenance'] for kind, receipt in receipts.items()}
        previous = read(verification) if verification.exists() else {}
        if previous.get('status') == 'passed':
            require(previous['raw_sources'] == raw_sources and previous['standardized_sha256'] == sha256(target)
                    and previous['contract_sha256'] == self.contract_hash
                    and previous.get('source_overlap_passed', previous.get('old_overlap_passed'))
                    and previous.get('source_provenance') == source_provenance,
                    f'Existing verified sample differs: {year}-{month:02d}')
        else:
            wind, wave = (load_month_field(raw_paths[kind], year, month, kind) for kind in ('wind', 'wave'))
            require(np.array_equal(wind.valid_time.values, wave.valid_time.values), 'Wind/wave timestamps differ')
            overlap = {kind: overlap_check(field, kind, year, month)
                       for kind, field in (('wind', wind), ('wave', wave))}
            times = check_times(wind, year, month, 'wind/wave')
            exact = all(result['exact'] for result in overlap.values())
            legacy_passed = all(result['passed'] for result in overlap.values())
            passed = all(
                all(field['dtype_matches'] and field['missing_mismatches'] == 0
                    for field in result['fields'].values())
                if source_provenance and source_provenance[kind]['source_type'] in (
                    'EDH_export', 'EDH_precision_compressed_export') else result['passed']
                for kind, result in overlap.items())
            record = dict(status='passed' if passed else 'overlap_mismatch', year=year, month=month,
                          contract_sha256=self.contract_hash, grid=[121, 161], raw_sources=raw_sources,
                          old_overlap=overlap, old_overlap_exact=exact, old_overlap_passed=legacy_passed, **times)
            if source_provenance:
                record.update(source_provenance=source_provenance, source_overlap_passed=passed)
            if not passed:
                write(verification, record)
                raise ValueError(f'Old-area overlap differs; inspect {relative(verification)}')
            u, v, hs = wind.u10.values, wind.v10.values, wave.swh.values
            wind_valid, wave_valid = np.isfinite(u) & np.isfinite(v), np.isfinite(hs)
            joint = wind_valid & wave_valid
            samples = xr.Dataset({
                'u10': (DIMS, u, {'units': 'm/s'}), 'v10': (DIMS, v, {'units': 'm/s'}),
                'u10_speed': (DIMS, np.where(wind_valid, np.hypot(u, v), np.nan), {'units': 'm/s'}),
                'hs': (DIMS, hs, {'units': 'm'}),
                'wind_valid': (DIMS, wind_valid.astype('uint8')),
                'wave_valid': (DIMS, wave_valid.astype('uint8')),
                'joint_valid': (DIMS, joint.astype('uint8')),
            }, coords=dict(valid_time=wind.valid_time.values, latitude=LAT, longitude=LON),
                attrs=dict(year=year, month=month, domain_id=self.contract['domain_id'],
                           contract_sha256=self.contract_hash, source=(
                               '; '.join(f'{kind}: {source_provenance[kind]["source_type"]}' for kind in ('wind', 'wave'))
                               if source_provenance else self.dataset),
                           wind_raw_sha256=raw_sources['wind']['sha256'], wave_raw_sha256=raw_sources['wave']['sha256']))
            target.parent.mkdir(parents=True, exist_ok=True)
            staged = target if target.exists() else target.with_name(f'{target.name}.{uuid.uuid4().hex}.tmp')
            if staged != target:
                encoding = {name: dict(zlib=True, complevel=2, chunksizes=(24, 11, 161)) for name in samples.data_vars}
                samples.to_netcdf(staged, engine='h5netcdf', encoding=encoding)
            with xr.open_dataset(staged, engine='h5netcdf') as check:
                xr.testing.assert_identical(samples, check.load())
            if staged != target:
                staged.replace(target)
            record.update(standardized_sha256=sha256(target), wind_valid_samples=int(wind_valid.sum()),
                          wave_valid_samples=int(wave_valid.sum()), joint_valid_samples=int(joint.sum()), verified_at_utc=now())
            write(verification, record)
        for path in states.values():
            state = read(path)
            if state.get('status') != 'verified':
                state.update(status='verified', verified_at_utc=now(), verification_path=relative(verification))
                write(path, state)
        entry = dict(year=year, month=month, **file_ref(target),
                     verification_path=relative(verification), verification_sha256=sha256(verification))
        if source_provenance:
            entry['source_provenance'] = source_provenance
        return entry

    def finalize(self):
        require(sha256(CONTRACT) == self.contract_hash, 'Contract changed during acquisition')
        manifest_path = self.processed / 'download_manifest.json'
        manifest = dict(status='complete', domain_id=self.contract['domain_id'], contract_path=relative(CONTRACT),
                        contract_sha256=self.contract_hash, verified_month_count=40, verified_request_count=80,
                        monthly_samples=sorted(self.month_records, key=lambda item: (item['year'], item['month'])))
        if manifest_path.exists():
            require(read(manifest_path) == manifest, 'Completed download manifest changed')
        else:
            write(manifest_path, manifest)
        self.status('complete', manifest_path=relative(manifest_path))

    def run(self):
        self.status('preparing')
        pilot = read(ROOT / self.contract['forecast_contract_path'])
        require(pilot['area_north_west_south_east'] == self.contract['area_north_west_south_east']
                and pilot['domain_id'] == self.contract['domain_id'], 'Forecast pilot domain differs')
        cube = ROOT / pilot['output_root'] / 'cycles' / pilot['sample_cycles'][0] / 'forecast_cube.nc'
        with xr.open_dataset(cube, engine='h5netcdf') as reference:
            check_grid(reference, LAT, LON, 'forecast pilot')
        client = None
        for year, month in self.months:
            requests = requests_for(year, month, self.request_contract)
            states = {kind: self.prepare(year, month, kind, request) for kind, request in requests.items()}
            self.active = {}
            pending = set(states)
            retry_count = 0
            while pending:
                retry = False
                for kind in tuple(sorted(pending, reverse=True)):
                    try:
                        if client is None and not (states[kind].parent / 'source.nc').is_file():
                            client = client_for(timeout=45)
                        if self.poll(client, requests[kind], states[kind]):
                            pending.remove(kind)
                        else:
                            break
                    except Exception as error:
                        if not safe_retry(error):
                            raise
                        retry = True
                        self.active[read(states[kind])['task_id']] = dict(status='retry_backoff', **safe_error(error))
                        break
                if pending:
                    retry_count = retry_count + 1 if retry else 0
                    delay = min(30 * (2 ** min(retry_count, 4)), 480)
                    waiting_for_capacity = any(item.get('status') == 'waiting_for_capacity' for item in self.active.values())
                    stage = 'retry_backoff' if retry else ('waiting_for_capacity' if waiting_for_capacity else 'waiting_for_cds')
                    self.status(stage, year=year, month=month, wait_seconds=delay)
                    time.sleep(delay)
            self.status('verifying_pair', year=year, month=month)
            record = self.standardize(year, month, states)
            self.month_records.append(record)
            print(f'{year}-{month:02d} verified on 121×161, including the legacy overlap', flush=True)
            if (year, month) == self.pilot:
                write(self.audit / 'pilot_verification.json', read(ROOT / record['verification_path']))
                self.status('pilot_passed')

        if len(self.month_records) == 40:
            self.finalize()
        else:
            self.status('pilot_complete')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pilot-only', action='store_true')
    args = parser.parse_args()
    downloader = Download(args.pilot_only)
    with run_lock(downloader.audit):
        try:
            downloader.run()
        except Exception as error:
            downloader.status('failed', **safe_error(error))
            print(safe_error(error)['error'], flush=True)
            raise SystemExit(1) from None


if __name__ == '__main__':
    main()
