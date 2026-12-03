"""Publish checked fixed/live rectangle forecasts, then activate the existing updater."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import indian_rectangle_domain as d
from src.member_b.automatic_forecasts import update_lock, atomic_json, SETTINGS
from src.member_b.expanded_forecasts import publish_recent
from src.member_b.vis_publish import read, write, digest


def activate():
    folder = ROOT / 'outputs/indian_rectangle'
    folder.mkdir(parents=True, exist_ok=True)
    with update_lock():
        baseline = read(d.BASELINE / 'manifest.json')
        assert baseline['status'] == 'published' and baseline['validation']['status'] == 'passed'
        settings = read(SETTINGS)
        backup = folder / 'forecast_auto_update_before_indian_rectangle.json'
        if not backup.exists():
            write(backup, settings)
            write(folder / 'forecast_index_before_indian_rectangle.json', read(ROOT / 'outputs/member_B_expanded_forecasts/cycles.json'))
        result = publish_recent(atomic_json, domain=d.DOMAIN, limit=0,
                                fixed_cycles=('2026102812', '2026102818', '2026102900', '2026102906'))
        if result['status'] == 'partial_failure':
            write(folder / 'forecast_activation_failed.json', result)
            raise ValueError('Expanded publication failed; automatic domain configuration not changed')
        index = read(ROOT / 'outputs/member_B_expanded_forecasts/cycles.json')
        cycles = [k for k, v in index['cycles'].items() if v.get('domain_id') == d.DOMAIN]
        assert len(cycles) >= 4
        for cycle in cycles:
            release = ROOT / index['cycles'][cycle]['manifest_path']
            validation = read(release.parent / 'validation.json')
            assert validation['legacy_overlap'] == 'exact'
            assert validation['domain_coverage']['covered_grid_cells'] == 125561
        settings['expanded_forecast_domain'] = d.DOMAIN
        settings['expanded_coverage_description'] = d.describe()
        atomic_json(SETTINGS, settings)
        report = {'status': 'activated', 'domain_id': d.DOMAIN, 'published_cycles': sorted(cycles),
                  'baseline_manifest_sha256': digest(d.BASELINE / 'manifest.json'),
                  'configuration_sha256': digest(SETTINGS), 'publication': result, 'coverage': d.describe(), 'recent_publication': 'to be verified through original scheduled task'}
        atomic_json(folder / 'forecast_activation.json', report)
        print(report, flush=True)


if __name__ == '__main__':
    activate()
