"""Verify the active rectangle baseline and all fixed/recent consumer snapshots."""
from pathlib import Path
import gc
import sys
import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import north_atlantic_domain as d, indian_rectangle_domain as old_d
from src.member_b.vis_publish import read, write, digest
from src.member_c.vis_reader import VisData


def check(only_cycle=None):
    report = {'status': 'passed', 'domain_id': d.DOMAIN, 'coverage': d.describe(), 'cycles': []}
    with xr.open_dataset(d.BASELINE / 'thresholds.nc', engine='h5netcdf') as opened:
        base = opened.load()
    with xr.open_dataset(old_d.BASELINE / 'thresholds.nc', engine='h5netcdf') as opened:
        old = opened.load()
    for name in old.data_vars:
        if name != 'domain_covered':
            np.testing.assert_array_equal(base[name].sel(longitude=old.longitude).values, old[name].values)
    np.testing.assert_array_equal(base.domain_covered, d.COVERED)
    report.update(all_old_thresholds_exact=True, threshold_sha256=digest(d.BASELINE / 'thresholds.nc'))
    index = read(ROOT / 'outputs/member_B_expanded_forecasts/cycles.json')
    cycles = sorted(k for k, v in index['cycles'].items() if v.get('domain_id') == d.DOMAIN)
    if only_cycle is not None:
        assert only_cycle in cycles
        cycles = [only_cycle]
    else:
        assert len(cycles) >= 5
    for cycle in cycles:
        entry = index['cycles'][cycle]
        path = ROOT / entry['manifest_path']
        manifest = read(path)
        cid = f'expanded-forecast-{cycle}'
        folder = path.parent / manifest['contexts'][cid]['path']
        data = VisData(path, expected_manifest_sha256=entry['manifest_sha256'])
        ctx = data.context(cid)
        assert ctx['grid']['shape'] == [241, 720] and ctx['grid']['covered_grid_cells'] == 149640
        assert ctx['spatial_domain']['coverage']['shape'] == 'northern_global_southern_partial'
        selections = []
        for latitude, longitude in ((30,-60),(25,-70),(45,-30),(0,-30),(15,19.5),(15,20),(15,20.5),(15,279.5),(15,280),(15,280.5),(15,359.5),(15,0),(15,.5),(-30,60),(-30,250)):
            selection = data.select_point(cid, longitude, latitude)
            assert selection['status'] == 'selected'
            point = data.point(cid, selection['grid_latitude_index'], selection['grid_longitude_index'])
            assert len(point['series']) == 25
            selections.append(selection['sample_coordinates'])
        assert data.select_point(cid, 330, -.5)['status'] == 'out_of_domain'
        assert data.select_point(cid, -30, 65)['status'] == 'out_of_domain'
        assert data.select_point(cid, 359.9, 15)['sample_coordinates']['longitude'] == 0
        assert data.select_point(cid, 60, 30)['status'] == 'selected'
        assert data.select_point(cid, 60, 0)['status'] == 'selected'
        with xr.open_dataset(folder / 'frames.nc', engine='h5netcdf') as frame:
            assert frame.sizes['valid_time'] == 25
            np.testing.assert_array_equal(frame.domain_covered, d.COVERED)
            for t in range(25):
                month = int(frame.valid_time.dt.month.values[t])
                for name in ('wind_threshold_ms', 'hs_threshold_m'):
                    np.testing.assert_array_equal(frame[name].values[t], base[name].sel(month=month).values)
            assert np.isfinite(frame.hs.sel(latitude=30, longitude=300)).all()
            assert np.isfinite(frame.hs.sel(latitude=45, longitude=330)).all()
        report['cycles'].append({'cycle': cycle, 'manifest_path': entry['manifest_path'], 'run_id': entry['run_id'],
                                 'frame_count': 25, 'event_count': len(read(folder / 'events.json')),
                                 'new_and_existing_points': selections, 'UTC_month_threshold_selection': 'all_frames_passed'})
        del data, point
        gc.collect()
        print(cycle + ' rectangle consumer/points/monthly thresholds passed', flush=True)
    settings = read(ROOT / 'config/forecast_auto_update_v1.json')
    assert settings['expanded_forecast_domain'] == d.DOMAIN
    report['configuration_domain'] = settings['expanded_forecast_domain']
    filename = 'integration_validation.json' if only_cycle is None else f'consumer_validation_{only_cycle}.json'
    write(ROOT / 'outputs/north_atlantic' / filename, report)
    print('Rectangle integration passed', flush=True)
    return report


if __name__ == '__main__':
    check()
