"""Assemble acceptance only after all independent checks have passed."""
from datetime import datetime
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import south_atlantic_domain as d
from src.member_b.vis_publish import read, write, digest


def main():
    folder = ROOT / 'outputs/south_atlantic'
    names = ['climatology_validation.json', 'baseline_integration_validation.json',
             'forecast_activation.json', 'integration_validation.json', 'scheduled_update_validation.json',
             'history_export_validation.json', 'browser_validation.json', 'tests.json']
    records = {name: read(folder / name) for name in names}
    for name, row in records.items():
        assert row['status'] in ('passed', 'activated'), (name, row['status'])
    integration = records['integration_validation.json']
    assert len(integration['cycles']) >= 8
    scheduled = records['scheduled_update_validation.json']
    baseline = read(d.BASELINE / 'manifest.json')
    assert digest(d.BASELINE / 'thresholds.nc') == baseline['thresholds_sha256']
    assert read(ROOT / 'config/forecast_auto_update_v1.json')['expanded_forecast_domain'] == d.DOMAIN
    history = read(folder / 'history.json')
    history_manifest = read(ROOT / history['manifest_path'])
    context_folder = (ROOT / history['manifest_path']).parent / history_manifest['contexts'][history['context_id']]['path']
    validation = read(context_folder / 'validation.json')
    association = read(context_folder / 'association.json')
    assert validation['status'] == 'passed'
    assert all(row['association_status'] == 'unknown' for row in association['events'])
    download = read(ROOT / 'outputs/member_A_south_atlantic_era5_edh/completed_download_audit_20261121.json')
    assert download['status'] == 'passed' and download['files'] == 80
    doc = ROOT / 'docs/南大西洋80W-20E扩域_联合基准与自动预报接入验收.md'
    report = {'schema_version': 'south-atlantic-integration-acceptance-v1', 'status': 'accepted',
              'accepted_at_local': datetime.now().astimezone().isoformat(), 'domain_id': d.DOMAIN,
              'baseline_id': d.BASELINE_ID, 'coverage': d.describe(), 'covered_months': [10, 11],
              'monthly_cubes': 40, 'raw_files': 80, 'raw_bytes': download['bytes'],
              'old_covered_cells_preserved': 149640, 'net_added_grid_cells': 23880,
              'baseline_manifest_sha256': digest(d.BASELINE / 'manifest.json'),
              'thresholds_sha256': baseline['thresholds_sha256'],
              'forecasts': {'cycles': [r['cycle'] for r in integration['cycles']],
                            'frames_per_cycle': 25, 'source_fields_per_cycle': 75,
                            'scheduled_cycle': scheduled['cycle'],
                            'new_online_cycle_downloaded': scheduled['new_online_cycle_downloaded'],
                            'raw_input_mode': scheduled['raw_input_mode'], 'interval': 'PT3H'},
              'history': {'case': history['case_id'], 'frames': 112, 'event_count': len(association['events']),
                          'new_region_event_count': validation['new_region_event_count'],
                          'tracks_supplied': 0, 'association_status': 'unknown',
                          'scope': 'full union replay; new-region intersections counted separately; 2012 reference-period functional demonstration'},
              'tests': records['tests.json']['total_tests'],
              'scheduled_task_snapshot': read(folder / 'scheduled_task_after_activation.json'),
              'evidence': {name: {'path': (folder / name).relative_to(ROOT).as_posix(), 'sha256': digest(folder / name)} for name in names},
              'documentation': {'path': doc.relative_to(ROOT).as_posix(), 'sha256': digest(doc)},
              'scope': 'development integration; 10/11 thresholds only; poles excluded; no independent accuracy or causal attribution claim; frozen snapshots unchanged'}
    write(folder / 'acceptance.json', report)
    print(report, flush=True)


if __name__ == '__main__':
    main()
