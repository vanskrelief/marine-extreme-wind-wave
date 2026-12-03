"""Verify published northwest fill, retained thresholds and monthly inputs."""
from pathlib import Path
import sys
import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import indian_rectangle_domain as d, south_indian_domain as old_d
from src.member_b.vis_publish import read, write, digest


def check():
    manifest = read(d.BASELINE / 'manifest.json')
    old_manifest = read(old_d.BASELINE / 'manifest.json')
    assert manifest['status'] == 'published' and manifest['validation']['status'] == 'passed'
    assert manifest['thresholds_sha256'] == digest(d.BASELINE / 'thresholds.nc')
    assert manifest['north_baseline']['sha256'] == old_manifest['thresholds_sha256']
    with xr.open_dataset(d.BASELINE / 'thresholds.nc', engine='h5netcdf') as opened:
        base = opened.load()
    with xr.open_dataset(old_d.BASELINE / 'thresholds.nc', engine='h5netcdf') as opened:
        old = opened.load()
    assert base.sizes == old.sizes
    np.testing.assert_array_equal(base.domain_covered, d.COVERED)
    for name in old.data_vars:
        if name != 'domain_covered':
            np.testing.assert_array_equal(base[name].values[:, old_d.COVERED], old[name].values[:, old_d.COVERED])
    for month, count in ((10,4960),(11,4800)):
        current = base.sel(month=month)
        assert (current.wind_sample_count.values[d.ADDED] == count).all()
        assert (current.wind_valid_year_count.values[d.ADDED] == 20).all()
        assert (current.hs_sample_count.values[d.ADDED] <= count).all()
        assert np.isfinite(current.wind_threshold_ms.values[d.ADDED]).all()
        assert (current.hs_threshold_m.values[np.isfinite(current.hs_threshold_m.values)] >= 0).all()
        assert (current.wind_p99_ms.values[d.ADDED] >= current.wind_threshold_ms.values[d.ADDED]).all()
        unsupported = current.hs_sample_count.values == 0
        assert np.isnan(current.hs_threshold_m.values[unsupported]).all()
    assert len(manifest['monthly']) == 40
    for key, row in manifest['monthly'].items():
        assert (ROOT / row['cube']['path']).is_file()
        assert row['sources']['north'] == old_manifest['monthly'][key]['cube']
    report = {'status':'passed', 'domain_id':d.DOMAIN, 'coverage':d.describe(),
              'all_old_106361_cell_threshold_fields_exact':True,
              'shared_equator_and_100e_values_preserved':True,
              'new_cells_per_month':19200, 'monthly_cubes':40,
              'independent_new_monthly_quantiles':manifest['validation']['independent_new_rank_quantiles'],
              'new_wind_sample_counts':{'10':4960,'11':4800},
              'thresholds_sha256':manifest['thresholds_sha256'],
              'baseline_manifest_sha256':digest(d.BASELINE / 'manifest.json'),
              'source_cube_identity_links_verified':True,
              'physical_full_cube_exactness_scope':'all 40 merged cubes checked in builder before atomic save'}
    write(ROOT / 'outputs/indian_rectangle/baseline_integration_validation.json', report)
    print(report, flush=True)
    return report


if __name__ == '__main__':
    check()
