"""成员A历史包离线入口：默认校验，--rebuild 在临时目录重建并比较，不改冻结数据。"""
from pathlib import Path
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
import numpy as np
import pandas as pd
import xarray as xr

SCRIPT_DIR=Path(__file__).resolve().parent
ROOT=next((p for p in (SCRIPT_DIR, *SCRIPT_DIR.parents) if (p/'data').is_dir()), SCRIPT_DIR)
def read(path):
    with path.open('rb') as f,xr.open_dataset(f,engine='h5netcdf') as d:return d.load()
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--rebuild',action='store_true');args=parser.parse_args()
    start=time.perf_counter()
    manifest=json.loads((ROOT/'manifest.json').read_text(encoding='utf-8'))
    for item in manifest['files']:
        assert digest(ROOT/item['path'])==item['sha256'],f"文件改变：{item['path']}"
    c=json.loads((ROOT/'case.json').read_text(encoding='utf-8'))
    ds=read(ROOT/c['cube']); track=pd.read_csv(ROOT/c['track'])
    times=pd.DatetimeIndex(ds.valid_time.values)
    assert len(times)==56 and times.is_unique and times.is_monotonic_increasing
    assert np.all(np.diff(times.values)==np.timedelta64(3,'h'))
    assert ds.u10.dims==('valid_time','latitude','longitude')
    for v in ['u10','v10','u10_speed']:assert ds[v].attrs['units'] in ['m/s','m s**-1']
    assert ds.hs.attrs['units']=='m'
    assert not np.isinf(ds.hs.values).any() and not (ds.hs.values<0).any()
    np.testing.assert_allclose(ds.u10_speed,np.hypot(ds.u10,ds.v10),rtol=1e-6)
    np.testing.assert_array_equal(ds.joint_valid.values.astype(bool),np.isfinite(ds.u10)&np.isfinite(ds.v10)&np.isfinite(ds.hs))
    tt=pd.to_datetime(track.time_utc,utc=True)
    assert tt.is_unique and tt.is_monotonic_increasing
    assert set(times.tz_localize('UTC')).issubset(set(tt))
    # 3时次×3格点：直接从分批原文件取值，不调用规范化代码生成期望值。
    checks=[]
    for t in [times[0],pd.Timestamp('2026-07-11T03'),times[-1]]:
        prefix='0711' if t.day==11 else '0708-0710_0712-0714'
        wind=read(ROOT/f'data/raw/era5/bavi_2026/wind/{prefix}wind.nc')
        wave=read(ROOT/f'data/raw/era5/bavi_2026/wave/{prefix}wave.nc')
        for lat,lon in [(27.,125.),(24.,128.),(30.,127.)]:
            sel=dict(valid_time=t,latitude=lat,longitude=lon)
            a=wind.sel(**sel);b=wave.sel(**sel);out=ds.sel(**sel)
            np.testing.assert_allclose([out.u10.item(),out.v10.item(),out.hs.item(),out.u10_speed.item()],
                [a.u10.item(),a.v10.item(),b.swh.item(),np.hypot(a.u10.item(),a.v10.item())],rtol=1e-6,equal_nan=True)
            checks.append(dict(time_utc=t.isoformat()+'Z',latitude=lat,longitude=lon,u10=a.u10.item(),v10=a.v10.item(),hs=b.swh.item(),wind_speed=out.u10_speed.item()))
    if args.rebuild:
        with tempfile.TemporaryDirectory(prefix='member_a_rebuild_') as tmp:
            work=Path(tmp)
            shutil.copytree(ROOT/'data/raw/era5',work/'data/raw/era5')
            for script in ['merge_era5.py','align_wind_wave.py']:
                source = SCRIPT_DIR/script if (SCRIPT_DIR/script).exists() else ROOT/script
                shutil.copy2(source,work/script)
                result=subprocess.run([sys.executable,str(work/script)],capture_output=True,text=True,encoding='utf-8',errors='replace')
                if result.returncode:raise RuntimeError(result.stdout+result.stderr)
            rebuilt=read(work/c['cube']);xr.testing.assert_equal(ds,rebuilt)
    report=dict(status='passed',manifest_files=len(manifest['files']),cube_shape=list(ds.u10.shape),track_rows=len(track),
        rebuilt_cube_equal=args.rebuild,spot_checks=checks,elapsed_seconds=time.perf_counter()-start,
        limitation='Automated checks by author; independent teammate and second computer acceptance pending. Track uses frozen PDF-derived rows; PDF extraction is not rerun.')
    (ROOT/'verification_result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
