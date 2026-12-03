"""Northern longitude closure with the accepted southern coverage preserved."""
from pathlib import Path
import numpy as np
ROOT = Path(__file__).resolve().parents[1]
DOMAIN = 's60_n60_global_lon_north_complete'
LAT = np.arange(60., -60.01, -.5)
LON = np.arange(0., 360., .5)
COVERED = (LAT[:, None] >= 0) | ((LON[None, :] >= 20) & (LON[None, :] <= 280))
ADDED = (LAT[:, None] >= 0) & ((LON[None, :] < 20) | (LON[None, :] > 280))
OUTPUT = ROOT / 'data/processed/era5/expanded_climatology' / DOMAIN / 'v1'
BASELINE = OUTPUT / 'baseline'
BASELINE_ID = f'era5clim-2001_2020-3h-0p5-calendar_month-m10_m11-{DOMAIN}-v1-r01'

def describe():
    return {'shape': 'northern_global_southern_partial', 'covered_grid_cells': int(COVERED.sum()),
            'bounding_grid_cells': int(COVERED.size), 'new_grid_cells': int(ADDED.sum()),
            'periodic_longitude': True, 'longitude_convention': 'unique 0..359.5 degrees east',
            'tiles_nwse': [[60, 0, 0, 360], [0, 20, -60, 280]],
            'shared_boundary_owner': 'accepted Indian/Pacific rectangle at 20E and 280E',
            'physical_missing_policy': 'retain uncovered southern gap, land/ice/source wave missing values'}
