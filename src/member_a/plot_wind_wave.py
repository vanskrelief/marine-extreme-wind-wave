"""只读绘制共同有效范围的风浪地图和固定海点曲线；无事件阈值或路径推断。"""
from pathlib import Path
import hashlib
import json
import sys
import numpy as np
import xarray as xr
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = next((p for p in (SCRIPT_DIR, *SCRIPT_DIR.parents) if (p / 'data').is_dir()), SCRIPT_DIR)
sys.path.insert(0, str(ROOT))
from src.member_c.map_style import matplotlib_field_style

SOURCE = ROOT/'data/processed/era5/bavi_2026/case_cube.nc'
OUT = ROOT/'outputs/wind_wave_visual_check'


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    before = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    with SOURCE.open('rb') as f, xr.open_dataset(f,engine='h5netcdf') as opened:
        ds = opened.load()
    # 固定东海外海示例点，非按最大值搜索；不代表真实设施或作业位置。
    lat, lon = 27., 125.
    point = ds.sel(latitude=lat,longitude=lon)
    if not bool((point.joint_valid==1).all()):
        raise ValueError('指定点存在无效样本，需要显式处理，不能自动换点')
    view = ds.where(ds.joint_valid==1)
    dates = ['2026-07-09T12','2026-07-10T12','2026-07-11T12','2026-07-12T12']
    fig, axes = plt.subplots(2,4,figsize=(16,8),constrained_layout=True)
    for row,(name,field_label,label) in enumerate([
            ('u10_speed','风速','10 m wind speed (m/s)'),('hs','有效波高','Significant wave height (m)')]):
        mesh_style, colorbar_style = matplotlib_field_style(field_label)
        for col,date in enumerate(dates):
            field=view[name].sel(valid_time=np.datetime64(date))
            ax=axes[row,col]
            im=ax.pcolormesh(ds.longitude,ds.latitude,field,shading='auto',**mesh_style)
            ax.plot(lon,lat,'+',color='cyan',markersize=10,markeredgewidth=2)
            ax.set_title(date.replace('T',' ') + ':00 UTC',fontsize=10)
            ax.set_xlabel('Longitude (deg E)'); ax.set_ylabel('Latitude (deg N)')
            ax.set_aspect(1/np.cos(np.deg2rad(lat)))
        fig.colorbar(im,ax=axes[row,:].tolist(),label=label,shrink=.8,**colorbar_style)
    fig.suptitle('ERA5T wind-wave comparison | common 0.5 deg grid\nGrey: invalid paired data; cyan +: 27N, 125E; no coastline or cyclone track')
    fig.savefig(OUT/'wind_wave_maps.png',dpi=180)
    plt.close(fig)
    times=point.valid_time.values
    fig,axes=plt.subplots(2,1,figsize=(12,7),sharex=True,constrained_layout=True)
    peaks={}
    for ax,name,label,color in zip(axes,['u10_speed','hs'],['10 m wind speed (m/s)','Significant wave height (m)'],['#1769aa','#a34512']):
        a=point[name].values
        k=int(np.argmax(a))
        ax.plot(times,a,'o-',markersize=3,color=color)
        ax.scatter(times[k],a[k],s=65,color='crimson',zorder=3)
        ax.annotate(f'{a[k]:.2f}\n{str(times[k])[5:16]} UTC',(mdates.date2num(times[k]),a[k]),xytext=(12,-32),textcoords='offset points')
        ax.set_ylabel(label);ax.grid(alpha=.25);ax.set_ylim(bottom=0)
        peaks[name]={'value':float(a[k]),'time_utc':str(times[k])}
    axes[-1].xaxis.set_major_locator(mdates.DayLocator())
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter('%m-%d'))
    axes[-1].set_xlabel('Date (UTC), 2026; samples every 3 hours')
    fig.suptitle('Fixed-point series at 27N, 125E | ERA5T, 8-14 July 2026\nDemonstration location; no event or operational thresholds applied')
    fig.savefig(OUT/'point_series.png',dpi=180)
    plt.close(fig)
    frame=point[['u10','v10','u10_speed','hs','joint_valid']].to_dataframe().reset_index()
    frame.to_csv(OUT/'point_series_27N_125E.csv',index=False,encoding='utf-8-sig')
    import pandas as pd
    reload=pd.read_csv(OUT/'point_series_27N_125E.csv')
    for name in ('u10','v10','u10_speed','hs'):
        np.testing.assert_allclose(reload[name],point[name],rtol=1e-6)
    assert len(reload)==56
    assert hashlib.sha256(SOURCE.read_bytes()).hexdigest()==before
    lag=float((np.datetime64(peaks['hs']['time_utc'])-np.datetime64(peaks['u10_speed']['time_utc']))/np.timedelta64(1,'h'))
    report={'point':{'latitude':lat,'longitude':lon},'samples':56,'peaks':peaks,
            'wave_peak_minus_wind_peak_hours':lag,'source_sha256':before,'csv_reload_check':'passed'}
    (OUT/'summary.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    (OUT/'图件说明.md').write_text('\n'.join([
        '# 风浪可视化核查','',
        '地图展示7月9—12日每日12:00 UTC的风速与有效波高；同一变量各面板固定色标，便于比较。',
        '灰色表示共同无效区域，不是独立核实的海陆分类；没有叠加海岸线和台风路径。青色十字为固定示例点27°N、125°E。','',
        '该点位于原研究区域内，七天56个时次均有效，非最大值搜索选点，不对应真实设施。',
        f"该点风速峰值 {peaks['u10_speed']['value']:.3f} m/s，时间 {peaks['u10_speed']['time_utc']} UTC。",
        f"该点波高峰值 {peaks['hs']['value']:.3f} m，时间 {peaks['hs']['time_utc']} UTC。",
        f'样本浪峰时刻减风峰时刻为 {lag:g} 小时，仅描述该点离散样本的峰时差，不证明因果或局地响应机制。','',
        '数据保留ERA5T版本；图中未应用气候分位、事件阈值或业务危险阈值。',
        '曲线来自case_cube的同一固定点，CSV重新读取与原数组比较通过；输入校验和未改变。','',
        '下一步需取得带来源的台风路径，核对案例身份、路径及相关时段；随后交给事件识别模块。']),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
