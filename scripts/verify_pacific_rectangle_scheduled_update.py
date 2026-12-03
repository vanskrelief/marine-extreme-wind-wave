"""Bind the original scheduled task's actual download to its new-domain release."""
from pathlib import Path
import sys
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import pacific_rectangle_domain as d
from scripts.check_pacific_rectangle_integration import check
from src.member_a.prepare_expanded_forecast_pilot import inventory, CONTRACT
from src.member_b.vis_publish import read, write, digest


def verify(cycle):
    folder = ROOT / 'outputs/pacific_rectangle'
    trigger = read(folder / 'scheduled_update_trigger.json')
    archive_run = read(ROOT / 'data/forecast/ecmwf_ifs/scheduler_status.json')
    assert archive_run['status'] == 'ok'
    assert any(r['cycle'] == cycle and r['status'] == 'complete' for r in archive_run['attempted_cycles'])
    stamp = lambda s: datetime.fromisoformat(s.replace('Z', '+00:00'))
    assert stamp(archive_run['started_utc']) >= stamp(trigger['triggered_at_utc'])
    assert trigger['previous_latest_cycle'] < cycle
    source = inventory(cycle, read(CONTRACT), {})
    assert len(source['fields']) == 75
    entry = read(ROOT / 'outputs/member_B_expanded_forecasts/cycles.json')['cycles'][cycle]
    assert entry['domain_id'] == d.DOMAIN
    release = read(ROOT / entry['manifest_path'])
    assert release['identity']['archive']['sha256'] == source['manifest_sha256']
    assert release['identity']['baseline']['sha256'] == digest(d.BASELINE / 'manifest.json')
    assert stamp(release['created_utc']) >= stamp(trigger['triggered_at_utc'])
    consumer = check(cycle)
    report = {'status': 'passed', 'cycle': cycle, 'scheduled_task': trigger['scheduled_task'],
              'trigger': trigger, 'archive_run': archive_run, 'source_fields_checked': 75,
              'forecast_entry': entry, 'consumer': consumer,
              'domain': d.describe(), 'baseline_manifest_sha256': digest(d.BASELINE / 'manifest.json'),
              'scope': 'actual original-task global download and rectangle publication accepted; downstream small-domain flow is separate'}
    write(folder / 'scheduled_update_validation.json', report)
    print('Actual scheduled download and rectangle publication passed: ' + cycle, flush=True)


if __name__ == '__main__':
    verify(sys.argv[1])
