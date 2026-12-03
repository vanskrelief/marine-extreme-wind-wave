"""Reopen the published union baseline and forecast UI snapshots for acceptance."""
from pathlib import Path
import gc
import sys
import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import southwest_pacific_domain as d
from src.member_b.vis_publish import read, write, digest
from src.member_c.vis_reader import VisData


def check():
    report = {'status': 'passed', 'domain_id': d.DOMAIN, 'coverage': d.describe(), 'cycles': []}
    northern = ROOT / f'data/processed/era5/expanded_climatology/{d.NORTH_DOMAIN}/v1/baseline/thresholds.nc'
    with xr.open_dataset(d.BASELINE / 'thresholds.nc', engine='h5netcdf') as opened:
        base = opened.load()
    with xr.open_dataset(northern, engine='h5netcdf') as north:
        for name in north.data_vars:
            xr.testing.assert_identical(base[name].sel(latitude=north.latitude), north[name].load())
    for name in ('wind_threshold_ms', 'hs_threshold_m', 'wind_p99_ms', 'hs_p99_m'):
        assert np.isnan(base[name].values[:, ~d.COVERED]).all()
    for name in ('wind_sample_count', 'hs_sample_count', 'joint_sample_count'):
        assert not base[name].values[:, ~d.COVERED].any()
    np.testing.assert_array_equal(base.domain_covered, d.COVERED)
    report.update(northern_thresholds_unchanged=True, uncovered_thresholds_missing=True,
                  threshold_sha256=digest(d.BASELINE / 'thresholds.nc'))
    index = read(ROOT / 'outputs/member_B_expanded_forecasts/cycles.json')
    cycles = sorted(k for k, v in index['cycles'].items() if v.get('domain_id') == d.DOMAIN)
    assert len(cycles) >= 5
    for cycle in cycles:
        entry = index['cycles'][cycle]
        path = ROOT / entry['manifest_path']
        manifest = read(path)
        context = f'expanded-forecast-{cycle}'
        metadata_path = path.parent / manifest['contexts'][context]['path']
        data = VisData(path, expected_manifest_sha256=entry['manifest_sha256'])
        ctx = data.context(context)
        assert ctx['grid']['shape'] == [241, 361]
        assert ctx['grid']['covered_grid_cells'] == 63001
        selection = data.select_point(context, 170, -15)
        assert selection['status'] == 'selected'
        assert data.select_point(context, 220, -15)['status'] == 'out_of_domain'
        point = data.point(context, selection['grid_latitude_index'], selection['grid_longitude_index'])
        with xr.open_dataset(metadata_path / 'frames.nc', engine='h5netcdf') as frame:
            assert frame.sizes['valid_time'] == 25
            assert not frame.analysis_valid.values[:, ~d.COVERED].any()
            np.testing.assert_array_equal(frame.domain_covered, d.COVERED)
            for t in (0, 24):
                month = int(frame.valid_time.dt.month.values[t])
                for name in ('wind_threshold_ms', 'hs_threshold_m'):
                    np.testing.assert_array_equal(frame[name].values[t], base[name].sel(month=month).values)
            assert np.isfinite(frame.hs.sel(latitude=-15, longitude=170)).all()
        events = read(metadata_path / 'events.json')
        report['cycles'].append({'cycle': cycle, 'manifest_path': entry['manifest_path'],
                                 'run_id': entry['run_id'], 'frame_count': 25, 'event_count': len(events),
                                 'southern_selection': selection['sample_coordinates'],
                                 'uncovered_selection': 'out_of_domain',
                                 'southern_point_rows': len(point['rows']) if 'rows' in point else len(point['series'])})
        del data, point
        gc.collect()
        print(cycle + ' consumer snapshot and UTC-month thresholds verified', flush=True)
    report['configuration'] = read(ROOT / 'config/forecast_auto_update_v1.json')
    write(ROOT / 'outputs/southwest_pacific/integration_validation.json', report)
    print('Integration passed', flush=True)


if __name__ == '__main__':
    check()
