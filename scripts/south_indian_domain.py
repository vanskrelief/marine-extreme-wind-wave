"""Pacific rectangle plus the accepted South Indian extension."""
from pathlib import Path
import numpy as np
ROOT = Path(__file__).resolve().parents[1]
DOMAIN = 's60_n60_e020_e280_lshape'
LAT = np.arange(60., -60.1, -.5)
LON = np.arange(20., 280.1, .5)
COVERED = (LAT[:, None] <= 0) | (LON[None, :] >= 100)
OUTPUT = ROOT / 'data/processed/era5/expanded_climatology' / DOMAIN / 'v1'
BASELINE = OUTPUT / 'baseline'
BASELINE_ID = f'era5clim-2001_2020-3h-0p5-calendar_month-m10_m11-{DOMAIN}-v1-r01'
def describe():
    return {'shape':'L', 'covered_grid_cells':106361, 'bounding_grid_cells':125561,
            'tiles_nwse':[[60,100,-60,280],[0,20,-60,100]],
            'shared_100e_owner':'current Pacific rectangle including documented 201710 repair',
            'missing_northwest_policy':'not_covered; NaN physical and threshold fields; zero validity'}
