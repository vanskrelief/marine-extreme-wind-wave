"""Resolve the final quarantined download using independently corrected evidence."""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.download_southeast_pacific_era5_edh import ARCHIVE, AUDIT, read, run
from scripts.verify_southeast_pacific_era5 import verify, RECOVERY
from src.member_a.download_expanded_climatology import require, run_lock
from src.member_a.trial_download_climatology import sha256


def complete():
    require(RECOVERY.is_file(), 'Independent source recovery is required first')
    folder = ARCHIVE / '2017/10/wind'
    with run_lock(ARCHIVE):
        if not (folder / 'source.nc').is_file():
            marker = read(folder / 'quarantine.json')
            source = (ROOT / marker['path']).resolve()
            require(source.is_relative_to(ARCHIVE / 'quarantine'), 'Unexpected quarantined source')
            require(sha256(source) == marker['sha256'], 'Quarantined source changed')
            result = verify(source, 2017, 10, 'wind')
            require(result['status'] == 'passed' and result['download_reference_correction_used'],
                    'Recovered reference did not resolve both boundaries')
            shutil.copyfile(source, folder / 'source.part')
            require(sha256(folder / 'source.part') == marker['sha256'], 'Staging copy differs')
            print('Last file verified against complete independent reference; original quarantine retained', flush=True)
    result = run()
    require(result['status'] == 'complete' and result['verified_files'] == 80 and result['failed_files'] == 0,
            'Download archive still incomplete')
    print('All 80 files revalidated and archive completion recorded', flush=True)


if __name__ == '__main__':
    try:
        complete()
    except Exception as error:
        sys.exit('Download completion stopped: ' + type(error).__name__)
