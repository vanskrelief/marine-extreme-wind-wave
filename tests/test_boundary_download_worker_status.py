"""旧下载心跳不能冒充实际仍在运行的后台进程。"""
import json
from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.member_a import continue_p4_02_boundary_downloads as worker


class WorkerStatusTests(unittest.TestCase):
    def test_dead_worker_with_saved_waiting_state_is_reported_not_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'worker_state.json'
            saved = {'pid': 28136, 'status': 'waiting', 'started_utc': '2026-10-22T17:00:00Z',
                     'updated_utc': '2026-10-22T17:12:00Z', 'verified_count': 5, 'total_count': 48}
            path.write_text(json.dumps(saved), encoding='utf-8')
            original = path.read_bytes()
            with patch.object(worker, 'STATE', Path(tmp)), patch.object(worker, 'process_running', return_value=False):
                result = worker.status()
            self.assertEqual(result['status'], 'not_running')
            self.assertEqual(result['saved_status'], 'waiting')
            self.assertFalse(result['process_running'])
            self.assertEqual(path.read_bytes(), original)

    def test_missing_worker_state_is_not_started(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(worker, 'STATE', Path(tmp)):
            self.assertEqual(worker.status()['status'], 'not_started')

    def test_actual_current_process_query_is_readonly(self):
        if os.name != 'nt':
            self.skipTest('Windows process API smoke check')
        self.assertTrue(worker.process_running(os.getpid()))
        self.assertFalse(worker.process_running(0))

    def run_worker(self, root, count, computation, *, audit_result=None, audit_error=None):
        state_dir = root/'state'
        result = {'status': 'complete' if count == 48 else 'pending', 'verified_count': count,
                  'request_count': 48, 'records': [], 'finished_utc': worker.now()}
        def sleep(_):
            (state_dir/'worker_stop.request').write_text('test stop', encoding='utf-8')
        with patch.object(worker, 'ROOT', root), patch.object(worker, 'STATE', state_dir), \
                patch.object(worker, 'lock', return_value=nullcontext()), patch.object(worker, 'plans', return_value=[]), \
                patch.object(worker, 'step', return_value=result), \
                patch('src.member_b.spatial_controlled_diagnostic_v1.execute', return_value=computation) as execute, \
                patch.object(worker, 'audit_controlled_result',
                    return_value=audit_result if audit_result is not None else {'status': 'passed', 'audit_ref': 'audit'},
                    side_effect=audit_error) as audit, \
                patch.object(worker.time, 'sleep', side_effect=sleep):
            code = worker.run(120, 'annual', 'spatial-control')
        return code, execute.call_count, audit.call_count, json.loads((state_dir/'worker_state.json').read_text(encoding='utf-8'))

    def test_controlled_computation_is_not_called_with_incomplete_downloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, calls, audits, state = self.run_worker(Path(tmp), 47, {'status': 'complete_controlled_diagnostic'})
            self.assertEqual((calls, audits), (0, 0))
            self.assertEqual(state['status'], 'stopped_by_request')

    def test_complete_downloads_run_only_the_explicit_approved_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, calls, audits, state = self.run_worker(Path(tmp), 48, {'status': 'complete_controlled_diagnostic', 'report_ref': 'result'})
            self.assertEqual((code, calls, audits), (0, 1, 1))
            self.assertEqual(state['status'], 'complete')
            self.assertEqual(state['post_download_result']['report_ref'], 'result')
            self.assertEqual(state['post_download_independent_audit']['status'], 'passed')
            self.assertTrue(state['post_download_independent_audit_required'])

    def test_failed_source_gate_cannot_be_reported_as_completed_computation(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, calls, audits, state = self.run_worker(Path(tmp), 48, {'status': 'waiting_for_verified_inputs'})
            self.assertEqual((code, calls, audits), (2, 1, 0))
            self.assertEqual(state['status'], 'needs_attention')
            self.assertEqual(state['reason'], 'post_download_controlled_diagnostic_failed')

    def test_independent_audit_exception_cannot_be_reported_as_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, calls, audits, state = self.run_worker(Path(tmp), 48,
                {'status': 'complete_controlled_diagnostic'}, audit_error=ValueError('B/C crop changed'))
            self.assertEqual((code, calls, audits), (2, 1, 1))
            self.assertEqual(state['status'], 'needs_attention')
            self.assertEqual(state['reason'], 'post_download_independent_audit_failed')

    def test_nonpassing_independent_audit_cannot_be_reported_as_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, calls, audits, state = self.run_worker(Path(tmp), 48,
                {'status': 'complete_controlled_diagnostic'}, audit_result={'status': 'failed'})
            self.assertEqual((code, calls, audits), (2, 1, 1))
            self.assertEqual(state['status'], 'needs_attention')
            self.assertEqual(state['reason'], 'post_download_independent_audit_failed')

    def test_automatic_audit_archives_result_and_records_a_verifiable_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root/'controlled/manifest.json'
            manifest.parent.mkdir()
            manifest.write_bytes(b'{"status":"complete"}\n')
            source = {'path': manifest.relative_to(root).as_posix(),
                      'sha256': hashlib.sha256(manifest.read_bytes()).hexdigest()}
            recalculated = {'status': 'passed', 'audit_run_id': 'a'*64}
            def publish(result, target, *, root):
                target.parent.mkdir(parents=True)
                target.write_bytes(b'{"status":"passed"}\n')
                return {**result, 'audit_run_id': 'b'*64}
            with patch.object(worker, 'ROOT', root), \
                    patch('scripts.audit_p4_02_spatial_controls.audit_release', return_value=recalculated) as recalc, \
                    patch('scripts.audit_p4_02_spatial_controls.publish_audit', side_effect=publish) as save:
                result = worker.audit_controlled_result({'manifest_ref': source})
            recalc.assert_called_once_with(manifest.resolve(), root=root)
            self.assertEqual(save.call_count, 1)
            self.assertEqual(result['audit_run_id'], 'b'*64)
            self.assertEqual(result['audit_ref']['sha256'],
                hashlib.sha256((root/result['audit_ref']['path']).read_bytes()).hexdigest())

    def test_changed_computed_manifest_stops_before_independent_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'manifest.json').write_bytes(b'changed after compute')
            with patch.object(worker, 'ROOT', root), \
                    patch('scripts.audit_p4_02_spatial_controls.audit_release') as recalc:
                with self.assertRaisesRegex(ValueError, 'changed before independent audit'):
                    worker.audit_controlled_result({'manifest_ref': {'path': 'manifest.json', 'sha256': '0'*64}})
            recalc.assert_not_called()


if __name__ == '__main__':
    unittest.main()
