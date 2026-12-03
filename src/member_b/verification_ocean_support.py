"""Static marine candidates and strict ice-free diagnostic state; no gate adoption."""
import numpy as np

REASONS=('unknown_fractions','excluded_land_fraction','excluded_lake_fraction',
         'unknown_bathymetry','excluded_nonpositive_bathymetry','static_marine_candidate')


def classify_static(land,lake,depth,land_limit,lake_limit):
    land,lake,depth=(np.asarray(v) for v in (land,lake,depth))
    if land.ndim!=2 or land.shape!=lake.shape or land.shape!=depth.shape:
        raise ValueError('Static support grid differs')
    if not all(np.isfinite(v) and 0<=v<1 for v in (land_limit,lake_limit)):
        raise ValueError('Invalid fraction cutoff')
    for values in (land,lake):
        finite=values[np.isfinite(values)]
        if np.isinf(values).any() or ((finite<0)|(finite>1)).any():
            raise ValueError('Invalid land/lake fraction')
    if np.isinf(depth).any():raise ValueError('Infinite model bathymetry')
    known=np.isfinite(land)&np.isfinite(lake)
    codes=np.zeros(land.shape,dtype='int8')
    codes[known&(land>land_limit)]=1
    remaining=known&(land<=land_limit)
    codes[remaining&(lake>lake_limit)]=2
    remaining&=lake<=lake_limit
    codes[remaining&~np.isfinite(depth)]=3
    codes[remaining&np.isfinite(depth)&(depth<=0)]=4
    codes[remaining&np.isfinite(depth)&(depth>0)]=5
    return codes


def strict_ice_free_diagnostic(codes,ci):
    """-1 unknown, 0 excluded, 1 candidate; caller must verify CI time/grid/version."""
    codes=np.asarray(codes)
    ci=np.asarray(ci)
    if ci.ndim!=3 or ci.shape[1:]!=codes.shape or not np.isin(codes,np.arange(6)).all():
        raise ValueError('Ice/support grid or reason codes differ')
    finite=np.isfinite(ci)
    if np.isinf(ci).any() or ((ci[finite]<0)|(ci[finite]>1)).any():
        raise ValueError('Invalid contemporaneous ice fraction')
    out=np.full(ci.shape,-1,dtype='int8')
    excluded=np.isin(codes,[1,2,4])
    out[:,excluded]=0
    candidate=np.broadcast_to(codes==5,ci.shape)&finite
    out[candidate&(ci>0)]=0
    out[candidate&(ci==0)]=1
    return out
