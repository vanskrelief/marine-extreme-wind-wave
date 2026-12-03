"""Resume the gated expanded climatology, event pilot, and VIS candidate build."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.member_a.download_expanded_climatology import run_lock
from src.member_a.download_p4_02_boundary import now, read, write
from src.member_a.trial_download_climatology import sha256


AUDIT = ROOT / 'outputs/member_A_expanded_climatology_v1'
STATUS = AUDIT / 'pipeline_status.json'
ANALYSIS = ROOT / 'outputs/member_B_expanded_forecast_pilot_v1'


def execute(phase, *arguments):
    write(STATUS, dict(stage='running', phase=phase, updated_at_utc=now()))
    print(f'Expanded pilot: {phase}', flush=True)
    result = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-u', *arguments], cwd=ROOT)
    if result.returncode:
        write(STATUS, dict(stage='failed', phase=phase, exit_code=result.returncode, updated_at_utc=now()))
        raise SystemExit(result.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-verified-data', action='store_true',
                        help='Build from the complete local download manifest without running acquisition')
    args = parser.parse_args()
    with run_lock(AUDIT / 'pipeline'):
        if not args.from_verified_data:
            execute('download_and_validate', '-m', 'src.member_a.download_expanded_climatology')
        execute('monthly_climatology', '-m', 'src.member_a.build_expanded_climatology')
        execute('forecast_events', '-m', 'src.member_b.run_expanded_forecast_pilot')
        entry = read(ANALYSIS / 'latest.json')
        manifest = (ANALYSIS / entry['manifest_path']).resolve()
        if (entry['status'] != 'complete' or not manifest.is_relative_to(ANALYSIS)
                or sha256(manifest) != entry['manifest_sha256']):
            write(STATUS, dict(stage='failed', phase='forecast_events_handoff', updated_at_utc=now()))
            raise ValueError('Expanded forecast event manifest failed handoff verification')
        execute('vis_candidate', 'scripts/build_expanded_vis_preview.py', '--analysis-entry',
                manifest.relative_to(ROOT).as_posix())
        write(STATUS, dict(stage='candidate_ready', updated_at_utc=now(),
                           analysis_manifest=manifest.relative_to(ROOT).as_posix()))


if __name__ == '__main__':
    main()
