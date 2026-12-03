"""核查恢复下载会复用任务、保留成功文件并处理配额/网络故障。"""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from requests.exceptions import ConnectionError, HTTPError

spec = importlib.util.spec_from_file_location(
    'october_recovery', Path(__file__).resolve().parents[1]/'scripts/resume_october_download.py')
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root/'2010'/'10'/'wind'
        self.folder.mkdir(parents=True)
        (self.folder/'download_status.json').write_text('{"status":"failed","error":"quota"}')
        self.request = {'year': ['2010'], 'month': ['10'], 'variable': ['u', 'v']}
        self.patches = [patch.object(recovery, 'ROOT', self.root),
                        patch.object(recovery, 'raw_folder', lambda y, m: self.root/str(y)/f'{m:02d}'),
                        patch.object(recovery, 'progress'), patch.object(recovery, 'pause'),
                        patch.object(recovery.time, 'sleep')]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.remote = Mock()
        self.remote.request = self.request
        self.remote.collection_id = recovery.DATASET
        self.remote.status = 'successful'
        self.remote.download.side_effect = lambda p: Path(p).write_bytes(b'test download bytes')
        self.client = Mock()
        self.client.get_remote.return_value = self.remote

    def run_receive(self):
        recovery.receive(self.client, 2010, 'wind', self.request, {'job_id': 'existing'})

    def test_existing_accepted_job_is_reused_without_submission(self):
        self.run_receive()
        self.client.submit.assert_not_called()
        d = json.loads((self.folder/'download_status.json').read_text())
        self.assertEqual(d['job_id'], 'existing')
        self.assertEqual(d['status'], 'downloaded_unverified')
        self.assertTrue((self.folder/'recovery_failure_history.json').exists())

    def test_received_file_is_not_overwritten_or_requested(self):
        final = self.folder/'era5_201010_wind.nc'
        final.write_bytes(b'preserved data')
        self.run_receive()
        self.assertEqual(final.read_bytes(), b'preserved data')
        self.client.get_remote.assert_not_called()
        self.client.submit.assert_not_called()

    def test_network_failure_keeps_job_id(self):
        self.client.get_remote.side_effect = [ConnectionError('connection lost'), self.remote]
        self.run_receive()
        self.assertEqual(self.client.get_remote.call_args_list[1].args, ('existing',))
        self.client.submit.assert_not_called()
        recovery.pause.assert_called_once()

    def test_quota_rejection_waits_then_reuses_new_matching_job(self):
        rejected = Mock(request=self.request, collection_id=recovery.DATASET, status='rejected')
        rejected.get_results.side_effect = HTTPError('Number queued requests for this dataset is temporarily limited')
        self.client.get_remote.side_effect = [rejected, self.remote]
        with patch.object(recovery, 'discover', return_value={(2010, 'wind'): {'job_id': 'recovered'}}):
            self.run_receive()
        self.assertEqual(self.client.get_remote.call_args_list[1].args, ('recovered',))
        recovery.pause.assert_called_once()
        self.client.submit.assert_not_called()

    def test_permanent_failure_stops_without_busy_retry(self):
        response = Mock(status_code=403)
        self.client.get_remote.side_effect = HTTPError('Forbidden', response=response)
        with self.assertRaises(HTTPError):
            self.run_receive()
        recovery.pause.assert_not_called()
        self.client.submit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
