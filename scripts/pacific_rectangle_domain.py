"""Accepted rectangular Pacific coverage after both southern extensions."""
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = 's60_n60_e100_e280'
LAT = np.arange(60., -60.1, -.5)
LON = np.arange(100., 280.1, .5)
COVERED = np.ones((len(LAT), len(LON)), dtype=bool)
OUTPUT = ROOT / 'data/processed/era5/expanded_climatology' / DOMAIN / 'v1'
BASELINE = OUTPUT / 'baseline'
BASELINE_ID = f'era5clim-2001_2020-3h-0p5-calendar_month-m10_m11-{DOMAIN}-v1-r01'


def describe():
    return {'shape': 'rectangle', 'covered_grid_cells': 87001, 'bounding_grid_cells': 87001,
            'tiles_nwse': [[60, 100, -60, 280]],
            'shared_equator_owner': 'northern_domain_with_documented_201710_source_correction',
            'missing_southeast_policy': 'all geometric cells covered; preserve physical missingness'}
