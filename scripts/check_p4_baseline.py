"""核查 P4 开发入口、历史输入和当前完整预报发布；不下载、不计算事件。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import importlib.metadata
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def check(runtime=False):
    from src.member_b.stage3_handoff_reader import digest, read_json, safe_path
    from src.member_c.forecast_reader import ForecastData
    from src.member_c.stage2_v2_reader import load_stage2_v2

    settings = read_json(ROOT / 'config/forecast_auto_update_v1.json')
    if settings['delivery_root'] != '.':
        raise ValueError('P4 backend must publish to the development root')
    for key in ('analysis_config', 'display_template', 'output_root'):
        path = safe_path(ROOT, settings[key])
        if not path.exists():
            raise ValueError('Missing backend entry: ' + settings[key])
    preference = read_json(ROOT / 'config/forecast_active_source.json')
    if preference.get('status') != 'verified' or preference.get('update_mode') != 'automatic':
        raise ValueError('Development pages must select a verified automatic release')
    contract_path = safe_path(ROOT, preference['contract_path'])
    if digest(contract_path) != preference['contract_sha256']:
        raise ValueError('Active contract changed while checking; rerun against the new release')
    data = ForecastData(contract_path=contract_path, contract_sha256=preference['contract_sha256'])
    history = load_stage2_v2()
    if data.contract['source']['manifest_sha256'] != digest(data._bundle.root / 'manifest.json'):
        raise ValueError('Forecast source manifest mismatch')
    checked_cases = checked_cycles = 0
    if runtime:
        from src.member_c.map_layers import grid_frame
        from src.member_c.forecast_map import build_forecast_payload
        for case in history.cases:
            source = history.load_source_run(case['case_id'])
            if source.track_warning:
                raise ValueError(source.track_warning)
            grid_frame(source, case['case_id'], source.event_timeseries.time_utc.iloc[0], '风速')
            checked_cases += 1
        for row in data.cycles():
            cycle = row['cycle_id']
            times = data.valid_times(cycle)
            if len(times) != 25:
                raise ValueError('Incomplete forecast horizon: ' + cycle)
            for time in (times[0], times[-1]):
                build_forecast_payload(data, cycle, time, None, '有效波高')
            data.target_results('point', cycle)
            data.target_results('area', cycle)
            checked_cycles += 1
    summary = data._bundle.json('delivery_summary.json')
    versions = {name: importlib.metadata.version(name) for name in
                ('streamlit', 'plotly', 'pandas', 'numpy', 'xarray', 'h5netcdf', 'h5py', 'shapely')}
    return dict(status='passed', checked_utc=datetime.now(timezone.utc).isoformat(),
                development_root=str(ROOT), history_cases=len(history.cases),
                history_events=len(history.events), forecast_cycles=len(data.cycles()),
                forecast_run_id=data.run_id, forecast_manifest_sha256=digest(data._bundle.root / 'manifest.json'),
                first_init_utc=summary['first_init_utc'], last_init_utc=summary['last_init_utc'],
                event_version_count=summary['event_version_count'], family_count=summary['family_count'],
                runtime_cases_checked=checked_cases, runtime_cycles_checked=checked_cycles,
                python=sys.version, package_versions=versions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', action='store_true')
    parser.add_argument('--receipt', type=Path)
    args = parser.parse_args()
    result = check(args.runtime)
    if args.receipt:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
