"""Accepted Indian/Pacific union with the northwest quadrant filled."""
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = 's60_n60_e020_e280'
LAT = np.arange(60., -60.01, -.5)
LON = np.arange(20., 280.01, .5)
COVERED = np.ones((len(LAT), len(LON)), dtype=bool)
ADDED = (LAT[:, None] > 0) & (LON[None, :] < 100)
OUTPUT = ROOT / 'data/processed/era5/expanded_climatology' / DOMAIN / 'v1'
BASELINE = OUTPUT / 'baseline'
BASELINE_ID = f'era5clim-2001_2020-3h-0p5-calendar_month-m10_m11-{DOMAIN}-v1-r01'


def describe():
    return {'shape': 'rectangle', 'covered_grid_cells': 125561,
            'bounding_grid_cells': 125561, 'tiles_nwse': [[60, 20, -60, 280]],
            'new_grid_cells': 19200,
            'shared_boundary_owner': 'accepted south Indian L-shape; preserve equator and 100E',
            'physical_missing_policy': 'covered geometry; retain land/ice/source wave missing values'}
