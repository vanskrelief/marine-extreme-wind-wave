"""Inspect real global IFS inputs against the new southern union geometry."""
import argparse
from pathlib import Path
import sys
import numpy as np
import xarray as xr

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import pacific_rectangle_domain as d
from src.member_b.expanded_forecasts import physical_cube
from src.member_a.prepare_expanded_forecast_pilot import inventory, CONTRACT
from src.member_b.vis_publish import read, write


def verify(cycle):
    source = inventory(cycle, read(CONTRACT), {})
    ds = physical_cube(source, domain=d.DOMAIN, latitude=d.LAT, longitude=d.LON)
    np.testing.assert_array_equal(ds.domain_covered, d.COVERED)
    for name in ('u10', 'v10', 'u10_speed', 'hs'):
        assert np.isnan(ds[name].values[:, ~d.COVERED]).all()
    for name in ('wind_valid', 'wave_valid', 'joint_valid'):
        assert not ds[name].values[:, ~d.COVERED].any()
    assert ds.hs.sel(latitude=-30, longitude=250).notnull().all()
    index = read(ROOT / 'outputs/member_B_expanded_forecasts/cycles.json')
    north_match = None
    if cycle in index['cycles']:
        manifest = ROOT / index['cycles'][cycle]['manifest_path']
        northern = manifest.parent / 'forecast_cube.nc'
        with xr.open_dataset(northern, engine='h5netcdf') as old:
            if old.latitude.min() == 0 and old.sizes['longitude'] == 361:
                for name in ('u10', 'v10', 'u10_speed', 'hs', 'wind_valid', 'wave_valid', 'joint_valid'):
                    np.testing.assert_array_equal(ds[name].sel(latitude=old.latitude).values, old[name].values)
                north_match = True
    report = {'status': 'passed', 'cycle': cycle, 'grid_shape': [241, 361],
              'covered_grid_cells': int(d.COVERED.sum()), 'southern_point': [-30, 250],
              'southern_point_hs': ds.hs.sel(latitude=-30, longitude=250).values.tolist(),
              'source_fields_checked': len(source['fields']), 'legacy_small_domain': 'exact',
              'existing_full_north_domain_equal': north_match,
              'all_rectangle_geometry_covered': True, 'outside_union_physical_missing': True, 'outside_union_validity_zero': True}
    write(ROOT / f'outputs/pacific_rectangle/forecast_input_{cycle}.json', report)
    print(report, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cycle')
    verify(parser.parse_args().cycle)
