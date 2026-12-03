"""Independent published-grid and raw-point audit of southern gap integration."""
from pathlib import Path
import sys
import numpy as np
import xarray as xr
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import south_atlantic_domain as d, north_atlantic_domain as old_d
from src.member_b.vis_publish import read, write, digest


def check():
    manifest = read(d.BASELINE / 'manifest.json')
    assert manifest['status'] == 'published' and len(manifest['monthly']) == 40
    assert digest(d.BASELINE / 'thresholds.nc') == manifest['thresholds_sha256']
    with xr.open_dataset(d.BASELINE / 'thresholds.nc', engine='h5netcdf') as base, xr.open_dataset(old_d.BASELINE / 'thresholds.nc', engine='h5netcdf') as old:
        assert base.domain_covered.dims == ('latitude', 'longitude')
        np.testing.assert_array_equal(base.domain_covered, np.ones((241, 720), 'uint8'))
        for name in old.data_vars:
            if name != 'domain_covered':
                np.testing.assert_array_equal(base[name].values[:, old_d.COVERED], old[name].values[:, old_d.COVERED])
        for month, n in [(10, 4960), (11, 4800)]:
            assert np.all(base.wind_sample_count.sel(month=month).values[d.ADDED] == n)
    samples = []
    for key in ('2005-10', '2012-10', '2012-11', '2017-10', '2019-11'):
        row = manifest['monthly'][key]
        path = ROOT / row['cube']['path']
        assert digest(path) == row['cube']['sha256']
        with xr.open_dataset(path, engine='h5netcdf') as cube:
            assert cube.domain_covered.dims == ('latitude', 'longitude')
            np.testing.assert_array_equal(cube.domain_covered, d.COVERED)
            with xr.open_dataset(ROOT / row['sources']['north']['path'], engine='h5netcdf') as old:
                for name in ('u10', 'v10', 'u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid'):
                    # Independent boundary checks include the full equator and both meridians.
                    np.testing.assert_array_equal(cube[name].sel(latitude=0).values, old[name].sel(latitude=0).values)
                    np.testing.assert_array_equal(cube[name].sel(longitude=[20, 280]).values, old[name].sel(longitude=[20, 280]).values)
            for kind, names in [('wind', ['u10', 'v10']), ('wave', ['swh'])]:
                raw_ref = row['sources'][kind]
                assert digest(ROOT / raw_ref['path']) == raw_ref['sha256']
                with xr.open_dataset(ROOT / raw_ref['path'], engine='h5netcdf') as raw:
                    for lat, lon in [(-.5, 330), (-30, 330), (-60, 330), (-30, 280.5), (-30, 379.5), (-30, 360)]:
                        for name in names:
                            dest = 'hs' if name == 'swh' else name
                            np.testing.assert_array_equal(cube[dest].sel(latitude=lat, longitude=lon % 360).values,
                                                          raw[name].sel(latitude=lat, longitude=lon).values)
        samples.append(key)
    report = {'status': 'passed', 'coverage': d.describe(), 'all_old_threshold_fields_exact': True,
              'wind_new_sample_counts': {'10': 4960, '11': 4800},
              'independent_rank_quantiles': manifest['validation']['independent_new_rank_quantiles'],
              'sample_months_checked': samples, 'sample_raw_points_and_all_three_boundaries_exact': True,
              'thresholds_sha256': manifest['thresholds_sha256']}
    write(ROOT / 'outputs/south_atlantic/baseline_integration_validation.json', report)
    print(report, flush=True)


if __name__ == '__main__':
    check()
