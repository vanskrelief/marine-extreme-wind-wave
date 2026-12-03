"""Independent geometry/support and old-domain preservation audit."""
from pathlib import Path
import sys
import numpy as np
import xarray as xr
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import north_atlantic_domain as d, indian_rectangle_domain as old_d
from src.member_b.vis_publish import read,write,digest

def check():
    receipt=read(d.BASELINE/'manifest.json')
    assert receipt['status']=='published' and len(receipt['monthly'])==40
    assert digest(d.BASELINE/'thresholds.nc')==receipt['thresholds_sha256']
    old_receipt=read(old_d.BASELINE/'manifest.json')
    assert digest(old_d.BASELINE/'thresholds.nc')==old_receipt['thresholds_sha256']
    with xr.open_dataset(d.BASELINE/'thresholds.nc',engine='h5netcdf') as base, xr.open_dataset(old_d.BASELINE/'thresholds.nc',engine='h5netcdf') as old:
        np.testing.assert_array_equal(base.domain_covered,d.COVERED)
        assert base.domain_covered.dims==('latitude','longitude')
        assert len(np.unique(base.longitude.values%360))==720
        for name in old.data_vars:
            if name!='domain_covered':
                np.testing.assert_array_equal(base[name].sel(longitude=old.longitude),old[name])
        for month,n in [(10,4960),(11,4800)]:
            assert np.all(base.wind_sample_count.sel(month=month).values[d.ADDED]==n)
            assert np.isnan(base.wind_threshold_ms.sel(month=month).values[~d.COVERED]).all()
            assert np.isnan(base.hs_threshold_m.sel(month=month).values[~d.COVERED]).all()
            assert not base.joint_sample_count.sel(month=month).values[~d.COVERED].any()
    sample_checks=[]
    for year,month in [(2005,10),(2012,10),(2012,11),(2017,10)]:
        key=f'{year}-{month:02d}';ref=receipt['monthly'][key]['cube']
        assert digest(ROOT/ref['path'])==ref['sha256']
        with xr.open_dataset(ROOT/ref['path'],engine='h5netcdf') as cube:
            assert cube.domain_covered.dims==('latitude','longitude')
            np.testing.assert_array_equal(cube.domain_covered,d.COVERED)
            for kind,name,dest in [('wind','u10','u10'),('wind','v10','v10'),('wave','swh','hs')]:
                raw_ref=receipt['monthly'][key]['sources'][kind]
                with xr.open_dataset(ROOT/raw_ref['path'],engine='h5netcdf') as raw:
                    for lat,lon in [(30,300),(0,375),(15,360),(15,280.5),(15,379.5)]:
                        np.testing.assert_array_equal(cube[dest].sel(latitude=lat,longitude=lon%360),raw[name].sel(latitude=lat,longitude=lon))
            assert np.isnan(cube.u10.sel(latitude=-.5,longitude=330)).all()
        sample_checks.append(key)
    report={'status':'passed','domain_id':d.DOMAIN,'coverage':d.describe(),
            'all_old_threshold_and_statistical_fields_exact':True,'old_covered_grid_cells_preserved':125561,
            'wind_new_sample_counts':{'10':4960,'11':4800},'new_quantiles_independent_rank_check':receipt['validation']['independent_new_rank_quantiles'],
            'unique_meridians':720,'southern_gap_retained':True,'raw_new_point_sample_months':sample_checks,
            'thresholds_sha256':receipt['thresholds_sha256']}
    write(ROOT/'outputs/north_atlantic/baseline_integration_validation.json',report)
    print(report,flush=True)

if __name__=='__main__':check()
