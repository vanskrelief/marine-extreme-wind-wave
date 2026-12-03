"""Exact EDH selection across Greenwich, with continuous 280..380E exports."""
import dask
import numpy as np
import pandas as pd
from scripts.download_expanded_era5_edh import VARIABLES, require, check_times, check_grid, STORES


def wrapped_indices(axis, target):
    source = np.asarray(axis) % 360
    requested = np.asarray(target) % 360
    require(len(np.unique(source)) == len(source), 'Duplicate source meridians')
    require(len(np.unique(requested)) == len(requested), 'Duplicate target meridians')
    indices = pd.Index(source).get_indexer(requested)
    require((indices >= 0).all(), 'EDH missing requested longitude')
    return indices


def native_subset(source, year, month, kind, *, west=280., east=380., north=0., south=-60., workers=3):
    require(kind in VARIABLES and (west, east, north, south) == (280., 380., 0., -60.),
            'Unexpected South Atlantic bounds')
    spacing = .25 if kind == 'wind' else .5
    latitude = np.arange(north, south - spacing / 2, -spacing)
    longitude = np.arange(west, east + spacing / 2, spacing)
    yi = pd.Index(source.latitude.values).get_indexer(latitude)
    xi = wrapped_indices(source.longitude.values, longitude)
    require((yi >= 0).all(), 'EDH missing requested latitude')
    subset = (source[list(VARIABLES[kind])].sel(valid_time=f'{year}-{month:02d}')
              .isel(valid_time=slice(None, None, 3), latitude=yi, longitude=xi)
              .assign_coords(longitude=longitude)
              .transpose('valid_time', 'latitude', 'longitude').drop_encoding())
    check_times(subset, year, month, kind)
    check_grid(subset, latitude, longitude, kind)
    for name, (param, _) in VARIABLES[kind].items():
        field = subset[name]
        units = field.attrs.get('units', '').replace(' ', '').replace('−', '-')
        allowed = {'m'} if kind == 'wave' else {'ms-1', 'ms**-1', 'ms^-1', 'm/s'}
        require(units in allowed and field.dtype == np.float32, name + ': invalid source units/dtype')
        require(int(field.attrs.get('GRIB_paramId', param)) == param, name + ': wrong source parameter')
        field.attrs.update(GRIB_paramId=param, units='m' if kind == 'wave' else 'm s**-1')
    require(workers >= 1, 'Invalid workers')
    with dask.config.set(scheduler='synchronous' if workers == 1 else 'threads', num_workers=workers):
        subset.load()
    for name in VARIABLES[kind]:
        values = subset[name].values
        require(np.isfinite(values).any() and not np.isinf(values).any(), name + ': invalid physical field')
        if kind == 'wave':
            require(not (values < 0).any(), 'Negative wave height')
    subset.attrs = {'source': 'Earth Data Hub ERA5 Zarr mirror', 'source_url': STORES[kind],
                    'subset_method': 'exact native coordinates with modulo-360 indexing; 3-hour UTC; no interpolation',
                    'longitude_convention': 'continuous unwrapped degrees east, 280..380; 360 is Greenwich'}
    return subset
