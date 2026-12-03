"""边界下载的无网络测试：恢复不重排队、容量、原始网格及无覆盖发布。"""
from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
import xarray as xr

from src.member_a import download_p4_02_boundary as download


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.addCleanup(patch.stopall)
        patch.object(download, 'ROOT', self.root).start()
        patch.object(download, 'RAW', self.root / 'raw').start()
        patch.object(download, 'STATE', self.root / 'state').start()

    def record(self, kind='wave', year='2026'):
        request = {'product_type': ['reanalysis'], 'year': [year], 'month': ['07'],
                   'day': ['06'], 'time': [f'{h:02d}:00' for h in range(0, 24, 3)],
                   'area': [1, 0, 0, 1], 'data_format': 'netcdf',
                   'download_format': 'unarchived', 'variable': download.VARIABLES[kind]}
        return {'dataset': download.DATASET, 'kind': kind, 'purpose': 'test_' + year,
                'native_grid_degrees': .25 if kind == 'wind' else .5, 'request': request,
                'request_sha256': download.request_hash(request),
                'target': self.root / 'raw' / year / kind / 'example.nc'}

    def dataset(self, record):
        step = record['native_grid_degrees']
        lat = np.arange(1, -step / 2, -step)
        lon = np.arange(0, 1 + step / 2, step)
        times = pd.date_range(f'{record["request"]["year"][0]}-07-06', periods=8, freq='3h')
        names = ['u10', 'v10'] if record['kind'] == 'wind' else ['swh']
        values = {name: (('valid_time', 'latitude', 'longitude'),
                        np.ones((8, len(lat), len(lon))),
                        {'units': 'm/s' if record['kind'] == 'wind' else 'm'}) for name in names}
        return xr.Dataset(values, coords={'valid_time': times, 'latitude': lat, 'longitude': lon})

    def client(self, records, state='accepted'):
        client = Mock()
        client.get_jobs.return_value = SimpleNamespace(json={'jobs': []})
        remotes = {}
        for record in records:
            jid = record['request_sha256'][:12]
            remote = Mock(request_id=jid)
            remote.json = {'processID': download.DATASET, 'status': state,
                           'metadata': {'request': {'ids': record['request']}}}
            remotes[jid] = remote
        client.get_remote.side_effect = lambda jid: remotes[jid]
        client.submit.side_effect = lambda dataset, request: remotes[download.request_hash(request)[:12]]
        return client, remotes

    def test_recorded_job_resumes_without_submission(self):
        record = self.record()
        status_path = download.prepare(record)
        status = download.read(status_path)
        jid = record['request_sha256'][:12]
        status.update(request_id=jid, status='waiting_for_cds')
        download.write(status_path, status)
        client, _ = self.client([record])
        result = download.step([record], client)
        client.submit.assert_not_called()
        self.assertEqual(result['records'][0]['request_id'], jid)
        self.assertEqual(result['records'][0]['status'], 'waiting_for_cds')

    def test_annual_request_assigned_to_batch_cannot_be_submitted_again(self):
        record = self.record()
        status_path = download.prepare(record)
        plan = self.root/'batch_plan.json'
        download.write(plan, {'annual_targets': [{'target': record['target'].relative_to(self.root).as_posix(),
                                                'request_sha256': record['request_sha256']}]})
        status = download.read(status_path)
        status['batch_assignment_ref'] = {'path': 'batch_plan.json', 'sha256': download.digest(plan)}
        download.write(status_path, status)
        client, _ = self.client([record])
        result = download.step([record], client)
        client.submit.assert_not_called()
        self.assertEqual(result['records'][0]['status'], 'waiting_for_batch')

    def test_changed_batch_assignment_is_blocked_instead_of_annual_resubmission(self):
        record = self.record()
        status_path = download.prepare(record)
        plan = self.root/'batch_plan.json'
        download.write(plan, {'annual_targets': []})
        status = download.read(status_path)
        status['batch_assignment_ref'] = {'path': 'batch_plan.json', 'sha256': download.digest(plan)}
        download.write(status_path, status)
        client, _ = self.client([record])
        result = download.step([record], client)
        client.submit.assert_not_called()
        self.assertEqual(result['records'][0]['status'], 'blocked')

    def test_interrupted_batch_child_is_not_prematurely_adopted_as_direct_verified_source(self):
        record = self.record()
        status_path = download.prepare(record)
        self.dataset(record).to_netcdf(record['target'], engine='h5netcdf')
        status = download.read(status_path)
        status['batch_assignment_ref'] = {'path': 'plan.json', 'sha256': 'batch-plan-sha'}
        download.write(status_path, status)
        client = Mock()
        result = download.step([record], client)
        client.get_jobs.assert_not_called()
        self.assertEqual(result['verified_count'], 0)
        self.assertEqual(result['records'][0]['status'], 'waiting_for_batch_verification')

    def test_job_discovered_after_crash_is_reused(self):
        record = self.record()
        client, _ = self.client([record])
        jid = record['request_sha256'][:12]
        client.get_jobs.return_value.json['jobs'] = [{
            'jobID': jid, 'processID': download.DATASET, 'status': 'accepted', 'created': '2026-07-06'}]
        result = download.step([record], client)
        client.submit.assert_not_called()
        self.assertEqual(result['records'][0]['request_id'], jid)

    def test_four_requests_submit_only_two_active_jobs(self):
        records = [self.record(k, y) for y in ('2025', '2026') for k in ('wind', 'wave')]
        client, _ = self.client(records)
        result = download.step(records, client)
        self.assertEqual(client.submit.call_count, 2)
        self.assertEqual(result['submitted_this_step'], 2)
        self.assertEqual([r['status'] for r in result['records']],
                         ['waiting_for_cds', 'waiting_for_cds', 'waiting_for_capacity', 'waiting_for_capacity'])

    def test_old_active_jobs_cannot_be_hidden_by_latest_successful_job_page(self):
        record = self.record()
        client, _ = self.client([record])
        active = [{'jobID': 'foreign-'+str(i), 'processID': 'other-dataset', 'status': 'accepted'} for i in range(2)]
        def jobs(**kwargs):
            return SimpleNamespace(json={'jobs': active if kwargs['status'] == ['accepted', 'running'] else []})
        client.get_jobs.side_effect = jobs
        result = download.step([record], client)
        client.submit.assert_not_called()
        self.assertEqual(result['records'][0]['status'], 'waiting_for_capacity')

    def test_uncertain_submission_outcome_does_not_submit_the_same_request_again(self):
        record = self.record()
        client, _ = self.client([record])
        client.submit.side_effect = RuntimeError('connection closed before request ID was saved')
        first = download.step([record], client)
        second = download.step([record], client)
        self.assertEqual(client.submit.call_count, 1)
        self.assertEqual(first['records'][0]['status'], 'blocked')
        self.assertEqual(second['records'][0]['status'], 'blocked')
        self.assertIn('uncertain outcome', second['records'][0]['error'])

    def test_server_accept_then_timeout_reserves_capacity_before_next_request(self):
        records = [self.record('wind', '2025'), self.record('wave', '2026')]
        client, _ = self.client(records)
        foreign = [{'jobID': 'foreign-active', 'processID': 'other-dataset', 'status': 'accepted'}]
        client.get_jobs.side_effect = lambda **kwargs: SimpleNamespace(json={'jobs': foreign})
        client.submit.side_effect = RuntimeError('server accepted request then connection closed')
        result = download.step(records, client)
        self.assertEqual(client.submit.call_count, 1)
        self.assertEqual(result['submission_attempts_this_step'], 1)
        self.assertEqual(result['records'][1]['status'], 'waiting_for_capacity')

    def test_unknown_old_submission_blocks_earlier_new_requests_in_same_step(self):
        records = [self.record('wind', '2025'), self.record('wave', '2026')]
        status_path = download.prepare(records[1])
        saved = download.read(status_path)
        saved['submission_intent'] = '2026-07-06T00:00:00Z'
        download.write(status_path, saved)
        client, _ = self.client(records)
        download.step(records, client)
        client.submit.assert_not_called()

    def test_receiving_old_success_not_counted_active_cannot_free_another_jobs_slot(self):
        records = [self.record('wind', '2025'), self.record('wave', '2026')]
        status_path = download.prepare(records[0])
        saved = download.read(status_path)
        saved['request_id'] = records[0]['request_sha256'][:12]
        download.write(status_path, saved)
        client, remotes = self.client(records, state='successful')
        foreign = [{'jobID': 'foreign-'+str(i), 'processID': 'other-dataset', 'status': 'accepted'} for i in range(2)]
        client.get_jobs.side_effect = lambda **kwargs: SimpleNamespace(json={'jobs': foreign})
        remotes[saved['request_id']].download.side_effect = lambda target: self.dataset(records[0]).to_netcdf(target, engine='h5netcdf')
        result = download.step(records, client)
        client.submit.assert_not_called()
        self.assertEqual(result['records'][0]['status'], 'verified')
        self.assertEqual(result['records'][1]['status'], 'waiting_for_capacity')

    def test_remote_payload_mismatch_is_not_adopted_or_resubmitted(self):
        record = self.record()
        client, remotes = self.client([record])
        remote = next(iter(remotes.values()))
        remote.json['metadata']['request']['ids'] = {'year': ['1999']}
        result = download.step([record], client)
        self.assertEqual(result['records'][0]['status'], 'blocked')
        self.assertIn('differs', result['records'][0]['error'])
        self.assertEqual(client.submit.call_count, 1)
        again = download.step([record], client)
        self.assertEqual(client.submit.call_count, 1)
        self.assertEqual(again['records'][0]['status'], 'blocked')

    def test_invalid_netcdf_stays_partial_and_never_becomes_final(self):
        record = self.record()
        status_path = download.prepare(record)
        remote = Mock()
        bad = self.dataset(record).isel(valid_time=slice(1, None))
        remote.download.side_effect = lambda target: bad.to_netcdf(target, engine='h5netcdf')
        with self.assertRaisesRegex(ValueError, 'time coverage'):
            download.receive(remote, record, download.read(status_path))
        self.assertFalse(record['target'].exists())
        self.assertEqual(len(list(record['target'].parent.glob('*.part'))), 1)

    def test_valid_netcdf_is_verified_then_existing_final_is_immutable(self):
        record = self.record()
        status_path = download.prepare(record)
        remote = Mock()
        remote.download.side_effect = lambda target: self.dataset(record).to_netcdf(target, engine='h5netcdf')
        result = download.receive(remote, record, download.read(status_path))
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(result['verification']['actual_times'], 8)
        before = record['target'].read_bytes()
        with self.assertRaises(FileExistsError):
            download.receive(remote, record, download.read(status_path))
        self.assertEqual(record['target'].read_bytes(), before)

    def test_valid_existing_file_avoids_all_network_calls(self):
        record = self.record('wind')
        status_path = download.prepare(record)
        self.dataset(record).to_netcdf(record['target'], engine='h5netcdf')
        status = download.read(status_path)
        status['sha256'] = download.digest(record['target'])
        download.write(status_path, status)
        client = Mock()
        result = download.step([record], client)
        client.get_jobs.assert_not_called()
        client.submit.assert_not_called()
        self.assertEqual(result['verified_count'], 1)
        self.assertEqual(result['status'], 'complete')

    def test_changed_existing_final_is_rejected_without_network(self):
        record = self.record()
        status_path = download.prepare(record)
        self.dataset(record).to_netcdf(record['target'], engine='h5netcdf')
        status = download.read(status_path)
        status['sha256'] = '0' * 64
        download.write(status_path, status)
        client = Mock()
        result = download.step([record], client)
        self.assertEqual(result['records'][0]['status'], 'existing_file_rejected')
        self.assertEqual(result['status'], 'blocked')
        client.get_jobs.assert_not_called()

    def test_request_change_at_existing_target_is_rejected(self):
        record = self.record()
        download.prepare(record)
        different = deepcopy(record)
        different['request']['day'] = ['07']
        different['request_sha256'] = download.request_hash(different['request'])
        with self.assertRaisesRegex(ValueError, 'another request'):
            download.prepare(different)

    def test_wrong_grid_and_negative_wave_are_rejected(self):
        record = self.record()
        download.prepare(record)
        path = record['target'].with_suffix('.part')
        wrong = self.dataset(record).assign_coords(longitude=[0, .5, 2])
        wrong.to_netcdf(path, engine='h5netcdf')
        with self.assertRaisesRegex(ValueError, 'grid'):
            download.verify_file(path, record)
        path.unlink()
        negative = self.dataset(record)
        negative['swh'][0, 0, 0] = -1
        negative.to_netcdf(path, engine='h5netcdf')
        with self.assertRaisesRegex(ValueError, 'Negative'):
            download.verify_file(path, record)

    def test_service_error_redacts_signed_url(self):
        error = RuntimeError('token=very-secret download https://example.test/data?key=secret')
        result = download.safe_error(error)
        self.assertNotIn('very-secret', result['error'])
        self.assertNotIn('key=secret', result['error'])


if __name__ == '__main__':
    unittest.main()
