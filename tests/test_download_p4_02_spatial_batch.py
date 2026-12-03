from copy import deepcopy
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

import numpy as np
import pandas as pd
import xarray as xr

from src.member_a import download_p4_02_boundary as old
from src.member_a import download_p4_02_spatial_batch as batch


class FakeRemote:
    def __init__(self, request, source=None):
        self.request_id = str(uuid.uuid4())
        self.source = source
        self.json = {'processID': old.DATASET, 'status': 'successful' if source else 'accepted',
                     'metadata': {'request': {'ids': request}}}

    def download(self, target):
        shutil.copyfile(self.source, target)


class FakeClient:
    def __init__(self):
        self.remotes = {}
        self.submitted = []

    def get_jobs(self, **kwargs):
        rows = [{'jobID': key, 'processID': old.DATASET, 'status': value.json['status'], 'created': str(i)}
                for i, (key, value) in enumerate(self.remotes.items()) if value.json['status'] in kwargs['status']]
        return SimpleNamespace(json={'jobs': rows[:kwargs.get('limit', 100)]})

    def get_remote(self, request_id):
        return self.remotes[request_id]

    def submit(self, dataset, request):
        if dataset != old.DATASET:
            raise AssertionError('wrong dataset')
        remote = FakeRemote(request)
        self.remotes[remote.request_id] = remote
        self.submitted.append(request)
        return remote


class SpatialBatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        inventory = json.loads(old.INVENTORY.read_text(encoding='utf-8'))
        destination = self.root / 'outputs/p4_02_audit/boundary_inventory.json'
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(inventory), encoding='utf-8')
        self.patches = [patch.object(old, 'ROOT', self.root), patch.object(old, 'INVENTORY', destination),
            patch.object(old, 'RAW', self.root / 'data/raw/era5/p4_02_boundary'),
            patch.object(old, 'STATE', self.root / 'outputs/p4_02_audit/download_status')]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def make_wave_mother(self):
        plan = batch.prepare(self.root)
        group = next(g for g in plan['identity']['groups'] if g['kind'] == 'wave')
        times = np.concatenate([pd.date_range(f'{y}-09-01', periods=240, freq='3h').values for y in range(2001, 2021)])
        latitude, longitude = np.arange(36, 17.75, -.5), np.arange(116, 134.25, .5)
        data = np.broadcast_to(np.arange(len(times), dtype=np.float32)[:, None, None] / 1000,
                               (len(times), len(latitude), len(longitude))).copy()
        data[:, 0, 0] = np.nan
        ds = xr.Dataset({'swh': (('valid_time', 'latitude', 'longitude'), data, {'units': 'm'})},
            coords={'valid_time': times, 'latitude': latitude, 'longitude': longitude})
        source = self.root / 'fake_official_wave.nc'
        ds.to_netcdf(source, engine='h5netcdf', encoding={'swh': {'zlib': True, 'complevel': 1}})
        remote = FakeRemote(group['request'], source)
        status_path = self.root / group['status_path']
        status = old.read(status_path)
        status['request_id'] = remote.request_id
        old.write(status_path, status)
        # Actual receive/split APIs hold the same real local lock; fake download is only file copy.
        count = batch.receive('wave', remote, root=self.root)
        self.assertEqual(count, 20)
        first = self.root / group['logical_sources'][0]['target']
        return plan, group, first, remote

    def test_frozen_plan_binds_39_unique_logical_targets_without_2001_wind_takeover(self):
        existing = next(r for r in old.plans('all') if r['kind'] == 'wind' and r['request']['year'] == ['2001'])
        status_path = old.prepare(existing)
        old.write(status_path, {'status': 'waiting_for_cds', 'request_id': str(uuid.uuid4()),
                                'request_sha256': existing['request_sha256']})
        before = status_path.read_bytes()
        first = batch.prepare(self.root)
        self.assertEqual(first, batch.prepare(self.root))
        self.assertEqual(len(first['annual_targets']), 39)
        self.assertEqual(len({r['target'] for r in first['annual_targets']}), 39)
        self.assertEqual(status_path.read_bytes(), before)
        for group in first['identity']['groups']:
            self.assertEqual([int(y) for y in group['request']['year']], batch.YEARS[group['kind']])
            for logical in group['logical_sources']:
                state = old.read((self.root / logical['target']).parent / 'download_status.json')
                self.assertEqual(state['status'], 'waiting_for_batch')
                self.assertNotIn('request_id', state)
                self.assertEqual(state['batch_assignment_ref']['path'], batch.PLAN)

    def test_receive_exact_year_slices_and_per_scan_cache_preserve_nans_precision_provenance(self):
        _, group, first, remote = self.make_wave_mother()
        cache = {}
        real_verify = old.verify_file
        with patch.object(old, 'verify_file', wraps=real_verify) as verify:
            for logical in group['logical_sources'][:2]:
                path = self.root / logical['target']
                request = old.read(path.parent / 'request.json')
                status = old.read(path.parent / 'download_status.json')
                proof = batch.verify_derived_source(self.root, path, request, status, cache=cache)
                self.assertTrue(proof['exact_decoded_subset_verified'])
                self.assertEqual(proof['parent_job_id'], remote.request_id)
                self.assertNotIn('request_id', status)
                self.assertEqual(proof['source_origin'], 'derived_exact_time_subset')
            mother_calls = [call for call in verify.call_args_list if Path(call.args[0]).name == 'source.nc']
            self.assertEqual(len(mother_calls), 1)
        with xr.open_dataset(first, engine='h5netcdf') as child:
            self.assertEqual(child.swh.dtype, np.dtype('float32'))
            self.assertTrue(np.isnan(child.swh.values[:, 0, 0]).all())
        # A shared per-scan cache must notice replacement of the already-read parent.
        mother_path = self.root / group['target']
        with mother_path.open('r+b') as stream:
            stream.seek(-1, 2)
            value = stream.read(1)
            stream.seek(-1, 2)
            stream.write(bytes([value[0] ^ 1]))
        state = old.read(first.parent / 'download_status.json')
        with self.assertRaisesRegex(ValueError, 'cached mother source changed'):
            batch.verify_derived_source(self.root, first, old.read(first.parent / 'request.json'), state, cache=cache)
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            batch.verify_cached_parents(self.root, cache)

    def test_fake_job_wrong_year_and_value_tamper_are_rejected_even_with_updated_local_hashes(self):
        _, group, path, _ = self.make_wave_mother()
        request = old.read(path.parent / 'request.json')
        status = old.read(path.parent / 'download_status.json')
        wrong = deepcopy(status)
        wrong['parent_job_id'] = str(uuid.uuid4())
        with self.assertRaisesRegex(ValueError, 'job/source'):
            batch.verify_derived_source(self.root, path, request, wrong)
        next_path = self.root / group['logical_sources'][1]['target']
        with self.assertRaises(ValueError):
            batch.verify_derived_source(self.root, path, old.read(next_path.parent / 'request.json'), status)
        with xr.open_dataset(path, engine='h5netcdf') as opened:
            changed = opened.load()
        changed.swh.values[0, 1, 1] += np.float32(.01)
        changed.to_netcdf(path, engine='h5netcdf')
        dpath = self.root / status['derivation_ref']['path']
        derivation = old.read(dpath)
        checksum = old.digest(path)
        derivation['child_file_ref']['sha256'] = checksum
        derivation['verification']['sha256'] = checksum
        old.write(dpath, derivation)
        status['sha256'] = checksum
        status['derivation_ref']['sha256'] = old.digest(dpath)
        with self.assertRaisesRegex(ValueError, 'values/dtype'):
            batch.verify_derived_source(self.root, path, request, status)

    def test_resume_annual_file_published_before_status_does_not_overwrite_it(self):
        _, _, path, _ = self.make_wave_mother()
        before = path.read_bytes()
        status_path = path.parent / 'download_status.json'
        status = old.read(status_path)
        waiting = {'status': 'waiting_for_batch', 'batch_assignment_ref': status['batch_assignment_ref'],
                   'request_sha256': status['request_sha256']}
        old.write(status_path, waiting)
        batch.split('wave', root=self.root)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(old.read(status_path)['status'], 'verified')
        # Removing origin/derivation fields must not make a derived year a direct source.
        stripped = old.read(status_path)
        stripped.pop('source_origin')
        stripped.pop('derivation_ref')
        old.write(status_path, stripped)
        with self.assertRaisesRegex(ValueError, 'actual annual job or complete derived'):
            batch.split('wave', root=self.root)

    def test_step_reuses_mother_ids_and_never_exceeds_two_submissions_or_active_jobs(self):
        crowded = FakeClient()
        for i in range(101):
            remote = FakeRemote({'dummy': i})
            remote.json['status'] = 'successful'
            crowded.remotes[remote.request_id] = remote
        for i in range(2):
            remote = FakeRemote({'old_active': i})
            crowded.remotes[remote.request_id] = remote
        result = batch.step(self.root, client=crowded)
        self.assertEqual(result['submitted_this_step'], 0)
        self.assertEqual(len(crowded.submitted), 0)
        client = FakeClient()
        result = batch.step(self.root, client=client)
        self.assertEqual(result['submitted_this_step'], 2)
        self.assertEqual(result['request_count'], 48)
        self.assertEqual(len(result['records']), 48)
        self.assertEqual(len(client.submitted), 2)
        for request in client.submitted:
            self.assertGreater(len(request['year']), 1)
        result = batch.step(self.root, client=client)
        self.assertEqual(result['submitted_this_step'], 0)
        self.assertEqual(len(client.submitted), 2)
        self.assertEqual([r['status'] for r in result['batch_summary']['mothers']], ['waiting_for_cds', 'waiting_for_cds'])
        for row in result['records']:
            self.assertNotIn(row.get('request_id'), client.remotes)
        plan = old.read(self.root / batch.PLAN)
        status_path = self.root / plan['identity']['groups'][0]['status_path']
        state = old.read(status_path)
        state.pop('request_id')
        old.write(status_path, state)
        # If submit may have reached CDS but recovery cannot find it, do not resubmit.
        empty = FakeClient()
        result = batch.step(self.root, client=empty)
        self.assertEqual(len(empty.submitted), 0)
        self.assertEqual(result['batch_summary']['mothers'][0]['status'], 'needs_attention')

    def test_all_48_logical_statuses_verified_cannot_hide_invalid_mother_or_stale_global_status(self):
        plan = batch.prepare(self.root)
        for record in old.plans('all'):
            status_path = old.prepare(record)
            # Isolate aggregation from the original local-QC step in this counterexample.
            old.write(status_path, {'status': 'verified', 'request_sha256': record['request_sha256']})
        invalid = self.root / plan['identity']['groups'][0]['manifest_path']
        old.write(invalid, {'status': 'complete', 'identity': {'tampered': True}, 'run_id': 'invalid'})
        with patch.object(old, 'step', return_value={'status': 'complete'}):
            result = batch.step(self.root, client=FakeClient(), max_new_jobs=0)
        self.assertEqual(result['verified_count'], 48)
        self.assertEqual(result['status'], 'blocked')
        self.assertNotEqual(result['status'], 'complete')
        self.assertEqual(old.read(old.STATE / 'status.json'), result)
        self.assertEqual(old.read(self.root / batch.BASE / 'status.json'), result)

    def test_server_accept_then_client_timeout_reserves_capacity_and_blocks_further_submissions(self):
        class AcceptedThenTimeout(FakeClient):
            def submit(self, dataset, request):
                super().submit(dataset, request)
                raise TimeoutError('accepted by fake server before response reached client')
        client = AcceptedThenTimeout()
        existing = FakeRemote({'unrelated_existing_active': True})
        client.remotes[existing.request_id] = existing
        result = batch.step(self.root, client=client)
        self.assertEqual(len(client.submitted), 1)
        self.assertEqual(len(client.remotes), 2)  # Old active + unknown newly accepted mother, never three.
        self.assertEqual(result['status'], 'needs_attention')
        self.assertEqual(result['batch_summary']['submission_attempts_this_step'], 1)
        self.assertEqual(result['batch_summary']['mothers'][0]['status'], 'needs_attention')
        self.assertNotIn('request_id', result['batch_summary']['mothers'][0])
        # An incomplete recovery view must keep the intent closed, including the other mother.
        hidden = FakeClient()
        result = batch.step(self.root, client=hidden)
        self.assertEqual(len(hidden.submitted), 0)
        self.assertEqual(result['status'], 'needs_attention')
        plan = old.read(self.root / batch.PLAN)
        for group in plan['identity']['groups']:
            old.write(self.root / group['status_path'], {'status': 'prepared_not_submitted',
                'request_sha256': group['request_sha256']})
        hidden = FakeClient()
        legacy_uncertain = {'status': 'blocked', 'records': [{'status': 'blocked',
            'submission_intent': {'request_sha256': 'legacy-submit-may-have-reached-server'}}]}
        with patch.object(old, 'step', return_value=legacy_uncertain):
            result = batch.step(self.root, client=hidden)
        self.assertEqual(len(hidden.submitted), 0)
        self.assertEqual(result['status'], 'needs_attention')
        # The same protection applies before processing an earlier fresh group.
        plan = old.read(self.root / batch.PLAN)
        wind_status = self.root / plan['identity']['groups'][0]['status_path']
        old.write(wind_status, {'status': 'prepared_not_submitted',
            'request_sha256': plan['identity']['groups'][0]['request_sha256']})
        wave_status = self.root / plan['identity']['groups'][1]['status_path']
        old.write(wave_status, {'status': 'needs_attention',
            'request_sha256': plan['identity']['groups'][1]['request_sha256'],
            'submission_intent': {'request_sha256': plan['identity']['groups'][1]['request_sha256']}})
        hidden = FakeClient()
        result = batch.step(self.root, client=hidden)
        self.assertEqual(len(hidden.submitted), 0)
        self.assertEqual(result['status'], 'needs_attention')


if __name__ == '__main__':
    unittest.main()
