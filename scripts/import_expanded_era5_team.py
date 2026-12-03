"""Import the verified November 11 handoff and standardize all 40 months offline."""
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
import json

from src.member_a.download_expanded_climatology import (
    Download, ROOT, file_ref, read, require, requests_for, run_lock, sha256, write,
)

TEAM = ROOT / 'outputs/era5_expanded_team_20261111'
MANIFESTS = [TEAM / f'ERA5_EXPANDED_20261111_{group}_MIXED/manifest.json' for group in 'ABD']
MANIFESTS.append(ROOT / 'data/ERA5_EXPANDED_20261111_C/manifest.json')
SOURCE_TYPES = {'CDS_original', 'CDS_spatial_subset', 'EDH_export', 'EDH_precision_compressed_export'}


def collect(downloader):
    deliveries = {}
    for path in MANIFESTS:
        manifest = json.loads(path.read_text(encoding='utf-8-sig'))
        require(manifest['batch'] == '20261111' and manifest['dataset'] == downloader.dataset
                and manifest['domain_id'] == downloader.contract['domain_id'], f'Unexpected delivery: {path}')
        manifest_ref = file_ref(path)
        for row in manifest['files']:
            year, month, kind = key = (row['year'], row['month'], row['kind'])
            source = (path.parent / row['file']).resolve()
            require(key not in deliveries and (year, month) in downloader.months
                    and source.is_relative_to(path.parent) and row['source_type'] in SOURCE_TYPES,
                    f'Duplicate or unexpected delivery row: {key}')
            require(row['request'] == requests_for(year, month, downloader.request_contract)[kind],
                    f'Delivered request differs: {key}')
            require(source.stat().st_size == row['bytes'] and sha256(source) == row['sha256'],
                    f'Delivered payload differs: {key}')
            deliveries[key] = (source, row, manifest_ref)
    require(len(deliveries) == 34, 'Expected all 34 team deliveries')
    return deliveries


def install(delivery, state_path):
    source, row, manifest = delivery
    target = state_path.with_name('source.nc')
    if target.exists():
        require(sha256(target) == row['sha256'], f'Existing raw file differs: {target}')
    else:
        with TemporaryDirectory(prefix='.import-', dir=target.parent) as folder:
            staged = Path(folder) / 'source.nc'
            copyfile(source, staged)
            require(sha256(staged) == row['sha256'], f'Import copy differs: {target}')
            staged.rename(target)
    provenance = {key: row[key] for key in ('source_type', 'original_cds_bytes_preserved',
                  'cds_job_id', 'source_url', 'source_request', 'processing') if key in row}
    provenance.update(delivery_manifest=manifest, delivery_file=row['file'])
    state = read(state_path)
    if state['status'] == 'verified':
        require(state['raw_sha256'] == row['sha256'] and state.get('source_provenance') == provenance,
                f'Existing verified receipt differs: {target}')
    else:
        state.update(status='downloaded_unverified', raw_sha256=row['sha256'], raw_bytes=row['bytes'],
                     source_provenance=provenance)
        write(state_path, state)


def main():
    downloader = Download(False)
    with run_lock(downloader.audit / 'pipeline'), run_lock(downloader.audit):
        deliveries = collect(downloader)
        for year, month in downloader.months:
            states = {kind: downloader.prepare(year, month, kind, request)
                      for kind, request in requests_for(year, month, downloader.request_contract).items()}
            for kind, state_path in states.items():
                delivery = deliveries.get((year, month, kind))
                if delivery:
                    install(delivery, state_path)
            entry = downloader.standardize(year, month, states)
            downloader.month_records.append(entry)
            downloader.status('importing_team_delivery', year=year, month=month)
            print(f'{year}-{month:02d} paired and verified ({len(downloader.month_records)}/40)', flush=True)
        downloader.finalize()


if __name__ == '__main__':
    main()
