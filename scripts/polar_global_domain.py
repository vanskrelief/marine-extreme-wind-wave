"""Complete 0.5° global domain assembled from the three polar deliveries."""

from pathlib import Path

import numpy as np

from scripts import polar_g1_g2_domain as previous

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = "s90_n90_global_lon"
OLD_DOMAIN = previous.DOMAIN
OUTPUT = previous.OUTPUT.parent.parent / DOMAIN / "v1"
BASELINE = OUTPUT / "baseline"
AUDIT = ROOT / "outputs/polar_global"
BASELINE_ID = f"era5clim-2001_2020-3h-0p5-calendar_month-m10_m11-{DOMAIN}-v1-r01"

LAT, LON = previous.LAT, previous.LON
COVERED = np.ones_like(previous.COVERED)
ADDED = ~previous.COVERED
CAP_ROWS = previous.CAP_ROWS
G3_COLUMNS = slice(480, 720)


def describe():
    return {
        "shape": "global_0p5_complete",
        "coverage_mask_variable": "domain_covered",
        "bounding_grid_shape": [len(LAT), len(LON)],
        "covered_grid_cells": int(COVERED.sum()),
        "bounding_grid_cells": int(COVERED.size),
        "new_grid_cells": int(ADDED.sum()),
        "uncovered_grid_cells": 0,
        "periodic_longitude": True,
        "longitude_convention": "unique 0..359.5 degrees east",
        "tiles_nwse": [[90, 0, -90, 359.5]],
        "polar_source_east_longitude_half_open": {"G1": [0, 120], "G2": [120, 240], "G3": [240, 360]},
        "coverage_note": "全球 0.5° 格点，覆盖南北两极及全部经度",
        "physical_missing_policy": "retain source NaN for missing wind or wave",
    }
