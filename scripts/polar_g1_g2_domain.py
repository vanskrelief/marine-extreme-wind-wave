"""Global 60°S–60°N belt plus the accepted G1/G2 polar sectors."""

from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DOMAIN = "s90_n90_global_lon_polar_g1_g2"
OLD_DOMAIN = "s60_n60_global_lon"
OUTPUT = ROOT / "data/processed/era5/expanded_climatology" / DOMAIN / "v1"
OLD_OUTPUT = OUTPUT.parent.parent / OLD_DOMAIN / "v1"
BASELINE = OUTPUT / "baseline"
AUDIT = ROOT / "outputs/polar_g1_g2"
BASELINE_ID = f"era5clim-2001_2020-3h-0p5-calendar_month-m10_m11-{DOMAIN}-v1-r01"

LAT = np.arange(90.0, -90.25, -0.5)
LON = np.arange(0.0, 360.0, 0.5)
OLD_ROWS = slice(60, 301)
CAP_ROWS = {"N": slice(0, 60), "S": slice(301, 361)}
GROUP_COLUMNS = {"G1": slice(0, 240), "G2": slice(240, 480)}
POLAR_COLUMNS = slice(0, 480)
ADDED = (np.abs(LAT[:, None]) > 60) & (LON[None, :] < 240)
COVERED = (np.abs(LAT[:, None]) <= 60) | ADDED


def describe():
    return {
        "shape": "global_longitude_60s_60n_plus_polar_g1_g2_0_to_240e",
        "coverage_mask_variable": "domain_covered",
        "bounding_grid_shape": [len(LAT), len(LON)],
        "covered_grid_cells": int(COVERED.sum()),
        "bounding_grid_cells": int(COVERED.size),
        "new_grid_cells": int(ADDED.sum()),
        "uncovered_grid_cells": int((~COVERED).sum()),
        "periodic_longitude": True,
        "longitude_convention": "unique 0..359.5 degrees east",
        "tiles_nwse": [[60, 0, -60, 360], [90, 0, 60.5, 239.5], [-60.5, 0, -90, 239.5]],
        "polar_source_east_longitude_half_open": {"G1": [0, 120], "G2": [120, 240]},
        "coverage_note": "60°S–60°N 全部经度，南北极区已接入 0–239.5°E 格点（G1、G2），240–359.5°E 极区待接入",
        "shared_boundary_owner": "accepted s60_n60_global_lon; whole 60N and 60S rows",
        "physical_missing_policy": "retain NaN for missing wind or wave; uncovered polar G3 cells have zero coverage",
    }
