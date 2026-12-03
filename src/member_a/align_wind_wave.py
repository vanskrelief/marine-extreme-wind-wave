"""把风场精确采样到浪场坐标，生成只供共同分析的数据包。

不插值、不做面积平均；不把波浪有效范围声称为独立海陆掩膜。
运行：.venv-wind/Scripts/python.exe -m src.member_a.align_wind_wave
"""
from pathlib import Path
import hashlib
import json
import numpy as np
import xarray as xr

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = next((p for p in (SCRIPT_DIR, *SCRIPT_DIR.parents) if (p / 'data').is_dir()), SCRIPT_DIR)
FOLDER = ROOT / 'data/processed/era5/bavi_2026'


def read(p):
    with p.open('rb') as f, xr.open_dataset(f, engine='h5netcdf') as d:
        return d.load()


def sha(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def main():
    paths = [FOLDER/'era5_wind_20260708_20260714.nc', FOLDER/'era5_wave_20260708_20260714.nc']
    hashes = {p.name: sha(p) for p in paths}
    wind, wave = [read(p) for p in paths]
    np.testing.assert_array_equal(wind.valid_time, wave.valid_time)
    for coord in ('latitude', 'longitude'):
        if not np.isin(wave[coord], wind[coord]).all():
            raise ValueError(f'{coord}: 浪场坐标不是风场子集，需另定重网格方案')
    for v in ('u10', 'v10'):
        if wind[v].attrs.get('units') != 'm s**-1':
            raise ValueError(f'{v} 单位不是预期 m/s')
    if wave.swh.attrs.get('units') != 'm':
        raise ValueError('波高单位不是 m')
    np.testing.assert_array_equal(wind.expver, wave.expver)
    # 不指定 nearest 方法；任何坐标不精确匹配都停止。
    sampled = wind[['u10', 'v10']].sel(latitude=wave.latitude, longitude=wave.longitude)
    ds = xr.Dataset(coords={c:wave[c] for c in ('valid_time','latitude','longitude')})
    # 清理旧 GRIB 网格尺寸属性，避免输出仍声称是 57×57 原网格。
    for name in ('u10','v10'):
        ds[name] = (('valid_time','latitude','longitude'), sampled[name].values,
                    {'units':'m s**-1','long_name':wind[name].attrs.get('long_name',name),
                     'source_variable':name,'processing':'Exact coordinate sampling from 0.25 degree wind grid'})
    ds['hs'] = (('valid_time','latitude','longitude'), wave.swh.values,
                {'units':'m','long_name':'Significant height of combined wind waves and swell',
                 'source_variable':'swh'})
    ds['u10_speed'] = np.hypot(ds.u10, ds.v10)
    ds.u10_speed.attrs = {'units':'m s**-1','long_name':'10 metre wind speed','formula':'sqrt(u10**2 + v10**2)'}
    masks = {'wind_valid':np.isfinite(ds.u10)&np.isfinite(ds.v10), 'wave_valid':np.isfinite(ds.hs)}
    masks['joint_valid'] = masks['wind_valid'] & masks['wave_valid']
    for name, mask in masks.items():
        ds[name] = mask.astype('uint8')
        ds[name].attrs = {'long_name':name,'flag_values':np.array([0,1],dtype='uint8'),
                          'flag_meanings':'invalid valid','units':'1'}
    ds['expver'] = wave.expver
    ds.attrs = {'title':'Bavi case wind-wave common grid',
                'Conventions':'CF-1.7',
                'spatial_method':'Exact point sampling to wave grid; no interpolation or spatial averaging',
                'grid_spacing_degrees':0.5,'time_step_hours':3,
                'source_sha256':json.dumps(hashes),
                'mask_note':'joint_valid denotes paired finite data, not an independently verified land-sea mask. Wind values outside wave coverage are retained.',
                'usage':'Use joint_valid == 1 for combined event analysis. ERA5T expver 0005 retained.'}
    target = FOLDER/'case_cube.nc'
    temp = target.with_suffix('.tmp.nc')
    for v in ds.variables:
        ds[v].encoding = {}
    ds.to_netcdf(temp,engine='h5netcdf')
    reloaded = read(temp)
    xr.testing.assert_equal(ds,reloaded)
    # 用显式原数组索引复核所有采样值，与生产 sel 路径分开。
    iy = [int(np.flatnonzero(wind.latitude.values == x)[0]) for x in wave.latitude.values]
    ix = [int(np.flatnonzero(wind.longitude.values == x)[0]) for x in wave.longitude.values]
    for v in ('u10','v10'):
        expected = wind[v].values[:,iy,:][:,:,ix]
        np.testing.assert_array_equal(reloaded[v].values,expected)
    np.testing.assert_array_equal(reloaded.hs.values,wave.swh.values)
    np.testing.assert_allclose(reloaded.u10_speed,np.sqrt(reloaded.u10.values**2+reloaded.v10.values**2),rtol=1e-6)
    np.testing.assert_array_equal(reloaded.joint_valid.values,
        np.isfinite(reloaded.u10.values)&np.isfinite(reloaded.v10.values)&np.isfinite(reloaded.hs.values))
    for p in paths:
        assert sha(p)==hashes[p.name], '输入文件已改变'
    temp.replace(target)
    valid = ds.joint_valid.values.astype(bool)
    hs = np.where(valid,ds.hs.values,np.nan)
    peak_idx = np.unravel_index(np.nanargmax(hs),hs.shape)
    it, y, x = peak_idx
    report = {'output':str(target.relative_to(ROOT)), 'sizes':dict(ds.sizes),
        'method':'exact_coordinate_sampling', 'source_sha256':hashes,'output_sha256':sha(target),
        'joint_valid_points_per_time':np.unique(valid.sum(axis=(1,2))).tolist(),
        'wave_missing_points_per_time':np.unique((~np.isfinite(ds.hs.values)).sum(axis=(1,2))).tolist(),
        'wave_mask_constant':bool(np.all(valid==valid[0])),
        'peak_wave':{'hs_m':float(hs[peak_idx]),'time_utc':str(ds.valid_time.values[it]),
                     'latitude':float(ds.latitude[y]),'longitude':float(ds.longitude[x])},
        'checks':{'exact_sampling_all_values':True,'wave_unchanged':True,'speed_formula':True,
                  'mask_logic':True,'reload_equal':True,'inputs_unchanged':True}}
    (FOLDER/'alignment_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    text = '\n'.join(['# 风浪共同网格数据说明','',
        '文件：case_cube.nc；时间：2026-07-08 00:00 至 2026-07-14 21:00 UTC，共 56 个三小时时次。',
        '网格：29×29，0.5°；纬度 34→20°N（降序），经度 118→132°E。','',
        '## 处理方法','',
        '0.5°浪场坐标恰为0.25°风场坐标的子集，按精确坐标提取风分量，随后计算风速。不是保守重网格、面积平均或插值；粗网格可能遗漏原细网格的峰值。',
        '波高仅将变量名 swh 规范为 hs，数值及缺测保持不变。输入文件均未修改。','',
        '## 变量','',
        '- u10、v10：10米风分量，m/s；u10_speed：风速，m/s。',
        '- hs：风浪与涌浪合成有效波高，m。',
        '- wind_valid、wave_valid、joint_valid：uint8 标志，1有效、0无效；不使用0代替物理量缺测。',
        '- expver：原资料版本标记，0005（ERA5T）。','',
        '## 使用方法','',
        '联合分析先使用 cube.where(cube.joint_valid == 1)。波浪覆盖以外的有效风值仍保留，单独分析风场时可用。',
        '每时次841点中701点共同有效、140点波浪缺测。掩膜七天内不变；缺测点不自动全部认定为陆地，未接入独立海陆掩膜。','',
        '## 校验','',
        '所有56时次风分量逐值对照原数组；波高及缺测逐值对照；重读输出核对维度、坐标和数值；独立复算风速与掩膜。全部通过。',
        f"样本最大波高 {report['peak_wave']['hs_m']:.4f} m，时间 {report['peak_wave']['time_utc']} UTC，位置 {report['peak_wave']['latitude']}°N、{report['peak_wave']['longitude']}°E。",
        '本包尚不包含台风路径、历史基准、事件识别或业务危险等级。'])
    (FOLDER/'共同网格说明.md').write_text(text,encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
