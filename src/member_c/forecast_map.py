"""预报展示适配：只渲染已发布格点、轮廓和曲线，不重算事件指标。"""
import hashlib
import json
from pathlib import Path

import numpy as np
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit.components.v1 as components
from src.member_c.forecast_labels import time_label
from src.member_c.map_style import FIELDS, PALETTE, PEAK_COLORS

ROOT = Path(__file__).resolve().parents[2]
# 固定展示范围跨轮不变；不是业务阈值。超出上限保留原值并明确提示。
_component = components.declare_component('forecast_satellite', path=str(ROOT / 'assets/map'))


def collection(features=()):
    return {'type': 'FeatureCollection', 'features': list(features)}


def feature(geometry, **properties):
    return {'type': 'Feature', 'geometry': geometry, 'properties': properties}


def rectangle(x0,y0,x1,y1):
    return {'type':'Polygon','coordinates':[[[x0,y0],[x1,y0],[x1,y1],[x0,y1],[x0,y0]]]}


def build_forecast_payload(data, cycle, time, event_id, field_name, *, association=None):
    variable, valid, unit, zmax = FIELDS[field_name]
    event = data.event(cycle, event_id) if event_id is not None else None
    ds = data.field_slice(cycle, time, [variable, valid, 'analysis_valid'])
    if ds[variable].attrs.get('units') != unit:
        raise ValueError('预报场单位与展示契约不一致')
    lat, lon = ds.latitude.values, ds.longitude.values
    if not (np.allclose(np.abs(np.diff(lat)), .5) and np.allclose(np.abs(np.diff(lon)), .5)):
        raise ValueError('预报网格不是已冻结的 0.5 度网格')
    cells, missing, unavailable = [], [], []
    clipped = 0
    values = ds[variable].values
    physical_valid = ds[valid].values
    analysis_valid = ds.analysis_valid.values
    for i,y in enumerate(lat):
        for j,x in enumerate(lon):
            geom = rectangle(float(x-.25),float(y-.25),float(x+.25),float(y+.25))
            value = float(values[i,j])
            if bool(physical_valid[i,j]) and np.isfinite(value):
                cells.append(feature(geom,value=value,lon=float(x),lat=float(y)))
                clipped += value > zmax
                if not bool(analysis_valid[i,j]):
                    unavailable.append(feature(geom,label='物理量有效，气候共同分析不可用'))
            else:
                missing.append(feature(geom,label='所选物理量无有效资料；不表示未超阈'))
    bounds = [float(lon.min()-.25),float(lat.min()-.25),float(lon.max()+.25),float(lat.max()+.25)]
    peaks = []
    for name,label in ([('wind_peak','本轮事件风峰'),('wave_peak','本轮事件浪峰')] if event else []):
        p=event[name]
        peaks.append(feature({'type':'Point','coordinates':[p['longitude'],p['latitude']]},
                             label=label,peak_key=name,color=PEAK_COLORS[name],
                             detail=f"{p['value']:.2f} {p['unit']} · {time_label(p['time_utc'])}（非当前时刻峰值）"))
    record=data.context(cycle)['input_record']
    coverage=next(r for r in data.context(cycle)['coverage_by_time'] if r['valid_time_utc']==time)
    identity=data.cache_key('events',cycle=cycle,event_id=event_id,valid_time=time,variable=variable,comparison_window='full_forecast_horizon')
    result=dict(mode='forecast',handoff_run_id=data.run_id,source_id=record['source_id'],cycle_id=cycle,
                event_version_id=event_id,valid_time=time,init_time=record['init_time_utc'],lead_hours=coverage['lead_hours'],
                case=cycle,case_label='风浪预报回放',event=event_id,time=time,field=field_name,unit=unit,zmax=zmax,
                subtitle=f"起报 {time_label(record['init_time_utc'])} | 预报时刻 {time_label(time)} | +{coverage['lead_hours']:g} h",
                palette=PALETTE, legend_note='ECMWF 0.5°共同网格。',
                bounds=bounds,cells=collection(cells),missing=collection(missing),unavailable=collection(unavailable),
                targets=collection(),footprint=data.geometry(cycle,time,event_id),study=collection([feature(rectangle(*bounds))]),
                track=collection(),current=collection(),peaks=collection(peaks),centers=collection(),
                status_note='事后真实预报；本视图未接入台风路径层；底图需联网。',
                clipped_cell_count=int(clipped),payload_identity=identity)
    if association is not None:
        from src.member_c.association_view import map_layers, presentation, assert_forecast_snapshot
        assert_forecast_snapshot(association, data, cycle, event_id)
        result.update(map_layers(association, time))
        shown = presentation(association)
        result['status_note'] = shown['mode']+'：'+shown['conclusion']+' 路径仅绘制已发布事件节点证据。'
        result['payload_identity'] += ':'+association.get('association_run_id', 'unavailable')+':'+association['availability_mode']
    json.dumps(result,allow_nan=False)
    return result


def forecast_map_key(payload):
    identity = str((payload['handoff_run_id'], (payload.get('old_cycle_id'),payload.get('new_cycle_id')) if payload.get('comparison_mode') else payload['cycle_id'], bool(payload.get('comparison_mode'))))
    return 'forecast_map_' + hashlib.sha256(identity.encode()).hexdigest()[:24]


def render_forecast_map(payload):
    return _component(payload=payload, key=forecast_map_key(payload), default=None)


def event_figure(data, cycle, time, event_id):
    event=data.event(cycle,event_id)
    rows={r['valid_time_utc']:r for r in data.timeseries(cycle,event_id)}
    times=data.valid_times(cycle)
    fig=make_subplots(rows=2,cols=1,shared_xaxes=True,specs=[[{'secondary_y':True}],[{}]],vertical_spacing=.12)
    for field,label,color,secondary in [('wind_peak_ms','逐时事件风峰',PEAK_COLORS['wind_peak'],False),
                                        ('wave_peak_m','逐时事件浪峰',PEAK_COLORS['wave_peak'],True)]:
        fig.add_trace(go.Scatter(x=times,y=[rows[t][field] if t in rows else None for t in times],name=label,
                                 connectgaps=False,line={'color':color},mode='lines+markers'),row=1,col=1,secondary_y=secondary)
    fig.add_trace(go.Scatter(x=times,y=[rows[t]['area_km2'] if t in rows else None for t in times],name='已发布逐时事件面积',
                             connectgaps=False,mode='lines+markers'),row=2,col=1)
    for name,label,secondary in [('wind_peak','本轮风峰',False),('wave_peak','本轮浪峰',True)]:
        p=event[name]
        fig.add_trace(go.Scatter(x=[p['time_utc']],y=[p['value']],name=label,mode='markers',
            marker={'symbol':'triangle-up' if name=='wind_peak' else 'square','size':11,'color':PEAK_COLORS[name]}),row=1,col=1,secondary_y=secondary)
    for row in [1,2]:
        fig.add_shape(type='line',x0=time,x1=time,y0=0,y1=1,xref='x' if row==1 else 'x2',yref='y domain' if row==1 else 'y3 domain',line={'dash':'dot','color':'#666'})
    fig.update_yaxes(title_text='风速 m/s',row=1,col=1,secondary_y=False)
    fig.update_yaxes(title_text='有效波高 m',row=1,col=1,secondary_y=True)
    fig.update_yaxes(title_text='事件面积 km²',row=2,col=1)
    fig.update_xaxes(title_text='有效时间 UTC',row=2,col=1)
    event_name = f"风浪事件 {[e['event_version_id'] for e in data.events(cycle)].index(event_id)+1}"
    init_time = data.context(cycle)['input_record']['init_time_utc']
    fig.update_layout(height=510,hovermode='x unified',title=f"{event_name} · {time_label(init_time)} 起报 · 本版完整窗口",
                      legend={'orientation':'h','y':1.17},margin={'t':110},meta={'cycle_id':cycle,'event_version_id':event_id,'valid_time':time,'handoff_run_id':data.run_id})
    return fig
