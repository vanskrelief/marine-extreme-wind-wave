"""提取 JMA 速報路径，并与 ERA5T 共同网格作时空核查（不是因果归因）。

提取：bundled Python -m src.member_a.check_bavi_track --extract（需要 pdfplumber）
分析：.venv-wind/Scripts/python.exe -m src.member_a.check_bavi_track
"""
from pathlib import Path
import json
import hashlib
import sys
from datetime import datetime, timedelta, timezone

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = next((p for p in (SCRIPT_DIR, *SCRIPT_DIR.parents) if (p / 'data').is_dir()), SCRIPT_DIR)
sys.path.insert(0, str(ROOT))
from src.member_c.map_style import matplotlib_field_style

RAW = ROOT / 'data/raw/track/bavi_2026'
TRACK = ROOT / 'data/processed/track/bavi_2026'
OUT = ROOT / 'outputs/track_wind_wave_check'
PDF = RAW / 'JMA_T2609_provisional.pdf'
URL = 'https://www.data.jma.go.jp/typhoon/data/T2609.pdf'
CUBE = ROOT / 'data/processed/era5/bavi_2026/case_cube.nc'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def extract():
    import re
    import csv
    import pdfplumber
    TRACK.mkdir(parents=True, exist_ok=True)
    rows, texts = [], []
    month = day = None
    with pdfplumber.open(PDF) as doc:
        for page_no, page in enumerate(doc.pages, 1):
            text = page.extract_text()
            texts.append(text)
            for line in text.splitlines():
                # 月/日为空时沿用上一行；页首重列月日。只读前七列，不解析风圈。
                match = re.match(r'^(.*?)\s+(\d+\.\d+)\s+(?:N\s+)?(\d+\.\d+)\s+(?:E\s+)?(\d{3,4})\s+(\d+|--)\s+', line)
                if not match:
                    continue
                prefix, lat, lon, pressure, wind = match.groups()
                nums = prefix.split()
                if not all(x.isdigit() for x in nums):
                    continue
                if len(nums) == 3:
                    month, day, hour = map(int, nums)
                elif len(nums) == 2:
                    day, hour = map(int, nums)
                elif len(nums) == 1:
                    hour = int(nums[0])
                else:
                    raise ValueError(line)
                jst = datetime(2026, month, day, hour, tzinfo=timezone(timedelta(hours=9)))
                rows.append(dict(storm_id='202609', name='BAVI', time_jst=jst.isoformat(),
                    time_utc=jst.astimezone(timezone.utc).isoformat(), latitude=float(lat), longitude=float(lon),
                    central_pressure_hpa=int(pressure), jma_max_wind_ms='' if wind == '--' else int(wind),
                    status='provisional', source_page=page_no, source_line=line))
    assert 'BAVI' in texts[0] and '速報' in texts[0] and '日本時' in texts[0]
    times = [datetime.fromisoformat(r['time_utc']) for r in rows]
    assert len(set(times)) == len(times) and times == sorted(times)
    assert times[0].isoformat() == '2026-07-02T00:00:00+00:00'
    assert times[-1].isoformat() == '2026-07-15T00:00:00+00:00'
    assert max((b-a).total_seconds() for a,b in zip(times,times[1:])) <= 10800
    with (TRACK/'track_jma_provisional.csv').open('w',newline='',encoding='utf-8-sig') as f:
        writer=csv.DictWriter(f, fieldnames=rows[0].keys()); writer.writeheader(); writer.writerows(rows)
    (RAW/'JMA_T2609_extracted.txt').write_text('\n\n'.join(texts),encoding='utf-8')
    meta=dict(source_url=URL,source_index='https://www.data.jma.go.jp/typhoon/position_table/table2026.html',
        accessed_utc=datetime.now(timezone.utc).isoformat(),source_sha256=sha(PDF),
        storm_id='202609',name='BAVI',status='JMA provisional analysis, not finalized best track',
        original_timezone='JST UTC+09:00',output_timezone='UTC',points=len(rows),
        first_utc=times[0].isoformat(),last_utc=times[-1].isoformat(),
        note='JMA annual best-track text retrieved alongside PDF contains only storms 2601-2605; not used for Bavi.')
    (TRACK/'source_metadata.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(meta,ensure_ascii=False,indent=2))


def analyze():
    import numpy as np
    import pandas as pd
    import xarray as xr
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    OUT.mkdir(parents=True,exist_ok=True)
    initial=sha(CUBE)
    track=pd.read_csv(TRACK/'track_jma_provisional.csv')
    track['time']=pd.to_datetime(track.time_utc,utc=True).dt.tz_localize(None)
    # 独立对照原表的关键行，覆盖午夜跨日及风浪峰值时刻。
    anchors={'2026-07-09 18:00':(20.0,128.2),'2026-07-10 03:00':(20.8,127.1),
             '2026-07-11 03:00':(25.8,124.0),'2026-07-11 06:00':(26.7,123.2),
             '2026-07-14 21:00':(40.3,129.5)}
    for t,xy in anchors.items():
        r=track.set_index('time').loc[pd.Timestamp(t)]
        np.testing.assert_allclose([r.latitude,r.longitude],xy)
    with CUBE.open('rb') as f, xr.open_dataset(f,engine='h5netcdf') as opened:
        ds=opened.load()
    times=pd.DatetimeIndex(ds.valid_time.values)
    aligned=track.set_index('time').reindex(times)
    assert aligned.latitude.notna().all() and len(aligned)==56
    # 全部时次原表均有实值，禁止外推；这一步无需插值。
    def distance(lat1,lon1,lat2,lon2):
        a,b,c,d=map(np.deg2rad,[lat1,lon1,lat2,lon2])
        h=np.sin((c-a)/2)**2+np.cos(a)*np.cos(c)*np.sin((d-b)/2)**2
        return 6371.0088*2*np.arcsin(np.sqrt(np.clip(h,0,1)))
    np.testing.assert_allclose(distance(0,0,0,1),111.1950802335,rtol=1e-9)
    point=ds.sel(latitude=27.,longitude=125.)
    records=[]
    for i,t in enumerate(times):
        r=aligned.iloc[i]
        row=dict(time_utc=t.isoformat()+'Z',center_latitude=r.latitude,center_longitude=r.longitude,
            center_inside_domain=bool(20<=r.latitude<=34 and 118<=r.longitude<=132),
            point_distance_km=float(distance(r.latitude,r.longitude,27,125)),
            point_wind_ms=float(point.u10_speed[i]),point_hs_m=float(point.hs[i]),track_match='exact_source_time')
        for name in ['u10_speed','hs']:
            field=ds[name].isel(valid_time=i).where(ds.joint_valid.isel(valid_time=i)==1)
            iy,ix=np.unravel_index(np.nanargmax(field.values),field.shape)
            lat,lon=float(ds.latitude[iy]),float(ds.longitude[ix])
            row.update({name+'_max':float(field[iy,ix]),name+'_max_lat':lat,name+'_max_lon':lon,
                name+'_max_distance_km':float(distance(r.latitude,r.longitude,lat,lon))})
        records.append(row)
    metrics=pd.DataFrame(records)
    metrics.to_csv(OUT/'track_wind_wave_metrics.csv',index=False,encoding='utf-8-sig')
    aligned.to_csv(TRACK/'track_at_era5_times.csv',index_label='valid_time_utc',encoding='utf-8-sig')
    nearest=metrics.loc[metrics.point_distance_km.idxmin()]
    wind=metrics.loc[metrics.point_wind_ms.idxmax()]
    wave=metrics.loc[metrics.point_hs_m.idxmax()]
    summary=dict(source=URL,status='JMA provisional + ERA5T',exact_time_matches=56,
        interpolation_used=False,point={'latitude':27,'longitude':125},
        point_nearest=nearest.to_dict(),point_wind_peak=wind.to_dict(),point_wave_peak=wave.to_dict(),
        cube_sha256=initial,checks='unique time; exact 56 matches; five PDF anchors; distance benchmark; CSV reload; unchanged cube')
    # 地图只画已覆盖研究时段的路径；背景为共同有效格点。
    dates=['2026-07-10T03','2026-07-11T03','2026-07-11T06','2026-07-12T00']
    fig,axes=plt.subplots(2,4,figsize=(16,8),constrained_layout=True)
    for row,(name,field_label,label) in enumerate([
            ('u10_speed','风速','10 m wind (m/s)'),('hs','有效波高','Significant wave height (m)')]):
        view=ds[name].where(ds.joint_valid==1)
        mesh_style, colorbar_style = matplotlib_field_style(field_label)
        for col,date in enumerate(dates):
            ax=axes[row,col];t=pd.Timestamp(date);r=aligned.loc[t];m=metrics.iloc[times.get_loc(t)]
            im=ax.pcolormesh(ds.longitude,ds.latitude,view.sel(valid_time=t),shading='auto',**mesh_style)
            ax.plot(aligned.longitude,aligned.latitude,'w--',lw=1.4)
            ax.plot(r.longitude,r.latitude,'o',color='cyan',markeredgecolor='black',ms=8)
            ax.plot(125,27,'+',color='lime',ms=12,mew=2)
            ax.plot(m[name+'_max_lon'],m[name+'_max_lat'],'*',color='red',markeredgecolor='white',ms=10)
            ax.set(xlim=(118,132),ylim=(20,34),xlabel='Longitude (E)',ylabel='Latitude (N)',title=t.strftime('%m-%d %H:%M UTC'))
            ax.set_aspect(1/np.cos(np.deg2rad(27)))
        fig.colorbar(im,ax=axes[row,:].tolist(),label=label,shrink=.8,**colorbar_style)
    fig.suptitle('BAVI 202609 | JMA provisional track + ERA5T\nDashed: track; cyan dot: current center; green +: fixed point; red star: domain maximum\nGrey: invalid paired data (not a coastline); common 0.5 degree grid')
    fig.savefig(OUT/'track_wind_wave_maps.png',dpi=170);plt.close(fig)
    fig,axes=plt.subplots(3,1,figsize=(12,9),sharex=True,constrained_layout=True)
    for ax,key,label,color in zip(axes,['point_distance_km','point_wind_ms','point_hs_m'],['Center distance (km)','10 m wind (m/s)','Significant wave height (m)'],['#444444','#1769aa','#a34512']):
        ax.plot(times,metrics[key],'o-',ms=3,color=color);ax.set_ylabel(label);ax.grid(alpha=.25);ax.set_ylim(bottom=0)
        for r,c,ls in [(nearest,'black','--'),(wind,'#1769aa',':'),(wave,'#a34512','-.')]:
            ax.axvline(pd.Timestamp(r.time_utc).tz_localize(None),color=c,ls=ls,alpha=.7)
    axes[0].set_title('Dashed: nearest at sampled times; dotted: wind peak; dash-dot: wave peak')
    axes[-1].xaxis.set_major_locator(mdates.DayLocator());axes[-1].xaxis.set_major_formatter(mdates.DateFormatter('%m-%d'))
    axes[-1].set_xlabel('Date (UTC), July 2026; 3-hour ERA5T samples')
    fig.suptitle('Fixed point 27N, 125E | Distance to Bavi and wind-wave evolution')
    fig.savefig(OUT/'point_distance_wind_wave.png',dpi=170);plt.close(fig)
    # 将提取后的1/3小时原始路径也检查，避免把3小时采样最近时刻当连续最近时刻。
    d=distance(track.latitude,track.longitude,27,125);j=int(np.argmin(d))
    summary['nearest_in_source_rows']={'time_utc':track.iloc[j].time_utc,'distance_km':float(d.iloc[j])}
    reread=pd.read_csv(OUT/'track_wind_wave_metrics.csv')
    np.testing.assert_allclose(reread.select_dtypes('number'),metrics.select_dtypes('number'))
    assert sha(CUBE)==initial
    (OUT/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    report=f'''# 巴威路径与风浪过程核查

## 来源与方法
- 案例：BAVI，202609。JMA 原始位置表：{URL}
- 来源状态：速報值（provisional），不是事后最终最佳路径；官方索引 https://www.data.jma.go.jp/typhoon/position_table/table2026.html 明确标注。
- PDF 日本时 JST 减9小时得到 UTC；北京时间为 UTC 加8小时。
- 提取全部 {len(track)} 个路径点，保留原文行、页码及来源校验和。读取PDF原表并独立核对5个关键时次。
- 与 ERA5T 7月8日00时至14日21时的56个时次精确匹配，无插值、无外推。
- 风浪使用0.5度共同格点与共同有效掩膜；距离使用半径6371.0088 km的球面大圆距离。

## 固定点 27°N、125°E 的结果
| 项目 | UTC时间 | 数值 | 同时刻中心距离 |
|---|---|---|---|
| 3小时采样中最近 | {nearest.time_utc} | — | {nearest.point_distance_km:.1f} km |
| 风速峰值 | {wind.time_utc} | {wind.point_wind_ms:.2f} m/s | {wind.point_distance_km:.1f} km |
| 有效波高峰值 | {wave.time_utc} | {wave.point_hs_m:.2f} m | {wave.point_distance_km:.1f} km |

更密集的原始路径记录中，最近时刻为 {track.iloc[j].time_utc}，距离 {float(d.iloc[j]):.1f} km；仍不代表连续轨迹的精确最近时刻。

该示例点的强风、高浪与台风接近时段相对应，浪峰比风峰晚3小时。但03时波高已达 {wind.point_hs_m:.3f} m，与06时峰值仅差 {wave.point_hs_m-wind.point_hs_m:.3f} m，属于近峰平台，不能夸大3小时峰时差。这个结论是离散样本的时空对应，不是风浪成因或响应时滞的证明。

## 空间核查与使用边界
地图展示区域波高峰值时刻、固定点风峰、浪峰及后续阶段，并叠加同一时刻的官方中心和区域最大值位置。
具体来看，7月10日03 UTC区域波高最大值位于22.5°N、128.5°E，7月11日03 UTC移至26.5°N、125°E，7月12日00 UTC移至29.5°N、123.5°E；整体向西北、随后偏北移动，与官方路径的总体移动方向相对应。这些是各时次区域最大值的位置，不等于已经完成同一个风浪事件的追踪。
逐时表同时记录中心位置、是否位于下载域内、风浪最大值位置及其距中心距离。强风高浪可偏离中心，不能要求最大值位于台风中心。
台风在早期和后期位于下载域外，已有区域样本不覆盖其完整生命周期；不能把域内最大值当作整个台风最大值。
灰色为风浪共同无效格点，不是独立海岸线；原0.25度风场经抽点后的峰值可能变化。
JMA 中心最大风速与ERA5格点10米风速不直接作强度误差评估。速報路径与ERA5T后续都可能修订。
未建立长期气候分位、风浪因果归因或海上作业危险阈值，不把本核查直接称为“极端事件识别已完成”。

## 文件及复现
- data/raw/track/bavi_2026/JMA_T2609_provisional.pdf：官方原表。
- data/processed/track/bavi_2026/track_jma_provisional.csv：全部路径及原文依据。
- data/processed/track/bavi_2026/track_at_era5_times.csv：56个精确对齐时次。
- outputs/track_wind_wave_check/track_wind_wave_metrics.csv：逐时核查指标。
- outputs/track_wind_wave_check/track_wind_wave_maps.png：路径与风浪地图。
- outputs/track_wind_wave_check/point_distance_wind_wave.png：中心距离、风速、波高曲线。
- 复跑分析：`.venv-wind/Scripts/python.exe check_bavi_track.py`，不重新联网下载。

唯一时刻、时间转换锚点、56时次匹配、距离算例、CSV回读核验通过，原风浪数据校验和未改变。
下一步：定义可解释的试验风浪阈值，开展连通区域识别与跨时次连接；先形成事件原型，再接入长期历史异常程度。
'''
    (OUT/'核查说明.md').write_text(report,encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':
    extract() if '--extract' in sys.argv else analyze()
