"""Complete longitude coverage between 60S and 60N, filling the accepted gap."""
from pathlib import Path
import numpy as np
from scripts.north_atlantic_domain import COVERED as OLD_COVERED

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = 's60_n60_global_lon'
LAT = np.arange(60., -60.01, -.5)
LON = np.arange(0., 360., .5)
COVERED = np.ones((len(LAT), len(LON)), dtype=bool)
ADDED = ~OLD_COVERED
OUTPUT = ROOT / 'data/processed/era5/expanded_climatology' / DOMAIN / 'v1'
BASELINE = OUTPUT / 'baseline'
BASELINE_ID = f'era5clim-2001_2020-3h-0p5-calendar_month-m10_m11-{DOMAIN}-v1-r01'


def describe():
    return {'shape': 'complete_longitude_60s_60n', 'covered_grid_cells': int(COVERED.sum()),
            'bounding_grid_cells': int(COVERED.size), 'new_grid_cells': int(ADDED.sum()),
            'periodic_longitude': True, 'longitude_convention': 'unique 0..359.5 degrees east',
            'tiles_nwse': [[60, 0, -60, 360]],
            'shared_boundary_owner': 'accepted north-complete union; entire equator and 20E/280E',
            'physical_missing_policy': 'geometric coverage complete within latitude band; retain land/ice/source missing values'}
