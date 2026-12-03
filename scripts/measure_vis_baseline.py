"""VIS-00: measure current read-only loaders and payload construction, not browser latency."""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / 'outputs/vis_00_baseline'


def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def timed(fn):
    begin = time.perf_counter()
    result = fn()
    return result, (time.perf_counter() - begin) * 1000


def summary(samples):
    return {'n': len(samples), 'samples_ms': samples,
            'mean_ms': statistics.mean(samples), 'median_ms': statistics.median(samples),
            'min_ms': min(samples), 'max_ms': max(samples)}


def environment():
    info = {'os': platform.platform(), 'python': platform.python_version(),
            'logical_cpu_count': __import__('os').cpu_count(),
            'cpu': platform.processor(),
            'packages': {name: importlib.metadata.version(name) for name in
                         ('streamlit', 'plotly', 'numpy', 'pandas', 'xarray', 'h5netcdf')}}
    if sys.platform == 'win32':
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r'HARDWARE\DESCRIPTION\System\CentralProcessor\0') as key:
            info['cpu'] = winreg.QueryValueEx(key, 'ProcessorNameString')[0].strip()

        class MemoryStatus(ctypes.Structure):
            _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong),
                        ('total_phys', ctypes.c_ulonglong), ('avail_phys', ctypes.c_ulonglong),
                        ('total_page', ctypes.c_ulonglong), ('avail_page', ctypes.c_ulonglong),
                        ('total_virtual', ctypes.c_ulonglong), ('avail_virtual', ctypes.c_ulonglong),
                        ('avail_extended', ctypes.c_ulonglong)]
        memory = MemoryStatus()
        memory.length = ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            info['ram_bytes'] = memory.total_phys
    return info


def worker(snapshot_path):
    started = time.perf_counter()
    from src.member_c.stage2_v2_reader import load_stage2_v2
    from src.member_c.forecast_reader import ForecastData
    from src.member_c.map_layers import grid_frame
    from src.member_c.forecast_map import build_forecast_payload
    import_ms = (time.perf_counter() - started) * 1000
    snapshot = json.loads(Path(snapshot_path).read_text(encoding='utf-8'))
    history, history_ms = timed(load_stage2_v2)
    case = next(c for c in history.cases if 'MUIFA' in c['case_id'].upper())
    source, source_ms = timed(lambda: history.load_source_run(case['case_id']))
    data, forecast_ms = timed(lambda: ForecastData(
        contract_path=ROOT / snapshot['contract_path'],
        contract_sha256=snapshot['contract_sha256']))
    cycle = data.cycles()[-1]['cycle_id']
    valid_time = data.valid_times(cycle)[0]
    history_time = source.event_timeseries.time_utc.iloc[0]
    h_frame, h_first = timed(lambda: grid_frame(source, case['case_id'], history_time, '风速'))
    payload, f_first = timed(lambda: build_forecast_payload(data, cycle, valid_time, None, '风速'))
    history_repeat, forecast_repeat = [], []
    for _ in range(5):
        _, elapsed = timed(lambda: grid_frame(source, case['case_id'], history_time, '风速'))
        history_repeat.append(elapsed)
        _, elapsed = timed(lambda: build_forecast_payload(data, cycle, valid_time, None, '风速'))
        forecast_repeat.append(elapsed)
    return {'import_ms': import_ms, 'history_index_load_ms': history_ms,
            'muifa_source_load_ms': source_ms, 'forecast_bind_ms': forecast_ms,
            'history_case_id': case['case_id'], 'history_time_utc': str(history_time),
            'forecast_run_id': data.run_id, 'forecast_cycle_id': cycle,
            'forecast_valid_time_utc': valid_time,
            'history_grid_frame_first_call_ms': h_first,
            'forecast_payload_first_call_ms': f_first,
            'history_grid_frame_repeated_ms': history_repeat,
            'forecast_payload_repeated_ms': forecast_repeat,
            'forecast_payload_json_bytes': len(json.dumps(payload, ensure_ascii=False,
                                                         allow_nan=False).encode('utf-8')),
            'history_grid_shape': list(h_frame[2].shape)}


def app_check(snapshot):
    from unittest.mock import patch
    from streamlit.testing.v1 import AppTest
    from src.member_c.forecast_reader import ForecastData
    data = ForecastData(contract_path=ROOT / snapshot['contract_path'],
                        contract_sha256=snapshot['contract_sha256'])
    rows = []
    # Pin every forecast read to this immutable contract for the whole AppTest session.
    with patch('src.member_c.forecast_reader.load_forecast', return_value=data):
        app = AppTest.from_file(str(ROOT / 'src/member_c/app.py'), default_timeout=180)
        for section in ('历史分析', '预报事件', '分析报告与导出'):
            if rows:
                app.radio(key='analysis_section').set_value(section)
            _, elapsed = timed(app.run)
            errors = [str(x.value) for x in app.exception] + [str(x.value) for x in app.error]
            if errors:
                raise RuntimeError(section + ': ' + '; '.join(errors))
            if app.radio(key='analysis_section').value != section:
                raise RuntimeError('Wrong section selected: ' + section)
            rows.append({'section': section, 'status': 'passed', 'script_run_ms': elapsed,
                         'map_browser_executed': False})
    return {'status': 'passed', 'runs': rows,
            'scope': 'Read-only three-entry AppTest; JavaScript, WebGL, tiles and user interaction latency are not measured.',
            'forecast_run_id': data.run_id}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', type=Path)
    parser.add_argument('--skip-app-test', action='store_true')
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(args.worker), ensure_ascii=False, allow_nan=False))
        return
    OUT.mkdir(parents=True, exist_ok=True)
    pointer_path = ROOT / 'config/forecast_active_source.json'
    pointer_bytes = pointer_path.read_bytes()
    snapshot = json.loads(pointer_bytes)
    snapshot_path = OUT / 'performance_forecast_snapshot.json'
    snapshot_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    trials = []
    for i in range(3):
        before = time.perf_counter()
        process = subprocess.run([sys.executable, '-X', 'utf8', str(Path(__file__).resolve()),
                                  '--worker', str(snapshot_path)], cwd=ROOT,
                                 capture_output=True, text=True, encoding='utf-8', timeout=300)
        (OUT / f'performance_worker_{i + 1}.stderr.log').write_text(process.stderr, encoding='utf-8')
        if process.returncode:
            raise RuntimeError(f'Worker {i + 1} failed; see stderr log: {process.stdout[-1000:]}')
        row = json.loads(process.stdout)
        row['trial'] = i + 1
        row['independent_process_wall_ms'] = (time.perf_counter() - before) * 1000
        trials.append(row)
    stages = ('import_ms', 'history_index_load_ms', 'muifa_source_load_ms', 'forecast_bind_ms',
              'history_grid_frame_first_call_ms', 'forecast_payload_first_call_ms',
              'independent_process_wall_ms')
    result = {'schema_version': 'vis-baseline-performance/1', 'status': 'passed',
              'measured_utc': datetime.now(timezone.utc).isoformat(), 'environment': environment(),
              'source_snapshot': {'path': snapshot_path.relative_to(ROOT).as_posix(),
                                  'sha256': digest(snapshot_path),
                                  'active_pointer_sha256': hashlib.sha256(pointer_bytes).hexdigest(),
                                  'contract_path': snapshot['contract_path'],
                                  'contract_sha256': snapshot['contract_sha256']},
              'method': {'independent_process_trials': 3, 'repeated_calls_per_trial': 5,
                         'cache_note': 'Fresh Python process per trial; OS filesystem cache is not purged. Repeated calls reuse reader instances but retain existing hash checks and file reads. No new frame cache has been added.',
                         'concurrent_load_note': 'Measured during VIS-00 audit on the same machine; other audit processes may contend for CPU/disk.',
                         'not_end_to_end': 'Python loader and payload construction only; no browser transport, WebGL, tile network, pause, animation or arbitrary-point query latency.'},
              'independent_trials': trials,
              'stage_summaries': {key: summary([r[key] for r in trials]) for key in stages},
              'repeated_call_summaries': {
                  'history_grid_frame': summary([x for r in trials for x in r['history_grid_frame_repeated_ms']]),
                  'forecast_payload': summary([x for r in trials for x in r['forecast_payload_repeated_ms']])},
              'acceptance_budgets': {
                  'pause_ms': 200, 'cached_frame_commit_ms': 300,
                  'cached_point_query_and_chart_ms': 1000, 'local_case_load_ms': 10000,
                  'status': 'frozen_design_budgets_not_yet_browser_validated',
                  'method': 'Use this machine and a pinned release; browser performance.now with explicit interaction and completed-frame markers; separate first validation/load from cached runs and exclude/report tile network separately; record all samples and percentile/range.',
                  'pause_frame_query_status': 'not_measurable_before_VIS-02_05'},
              'app_test': {'status': 'skipped_by_option'} if args.skip_app_test else app_check(snapshot),
              'active_pointer_unchanged_during_measurement': pointer_path.read_bytes() == pointer_bytes}
    (OUT / 'performance_audit.json').write_text(json.dumps(result, ensure_ascii=False, indent=2,
                                                         allow_nan=False) + '\n', encoding='utf-8')
    print(json.dumps({'status': result['status'], 'receipt': 'outputs/vis_00_baseline/performance_audit.json',
                      'stage_medians_ms': {k: v['median_ms'] for k, v in result['stage_summaries'].items()},
                      'repeated_medians_ms': {k: v['median_ms'] for k, v in result['repeated_call_summaries'].items()},
                      'app_test': result['app_test']}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
