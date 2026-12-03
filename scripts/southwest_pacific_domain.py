"""Shared geometry for the northern Pacific plus Southwest Pacific union."""
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = 's60_n60_e100_e280_lshape'
NORTH_DOMAIN = 'n00_n60_e100_e280'
SOUTH_DOMAIN = 's60_n00_e100_e180'
LAT = np.arange(60., -60.1, -.5)
LON = np.arange(100., 280.1, .5)
SOUTH_LAT = LAT[LAT < 0]
SOUTH_LON = LON[LON <= 180]
COVERED = (LAT[:, None] >= 0) | (LON[None, :] <= 180)
OUTPUT = ROOT / 'data/processed/era5/expanded_climatology' / DOMAIN / 'v1'
BASELINE = OUTPUT / 'baseline'
BASELINE_ID = f'era5clim-2001_2020-3h-0p5-calendar_month-m10_m11-{DOMAIN}-v1-r01'


def describe():
    return {'shape': 'L', 'covered_grid_cells': int(COVERED.sum()),
            'bounding_grid_cells': int(COVERED.size), 'shared_equator_owner': NORTH_DOMAIN,
            'tiles_nwse': [[60, 100, 0, 280], [0, 100, -60, 180]],
            'missing_southeast_policy': 'not_covered; NaN physical fields and thresholds; zero validity'}
