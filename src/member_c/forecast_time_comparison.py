"""指定时刻对比：精确读取已发布的格点值、逐时事件统计与轮廓。"""
from collections import Counter
import numpy as np
import streamlit as st

from src.member_c.forecast_labels import cycle_label, time_label
from src.member_c.forecast_map import build_forecast_payload, render_forecast_map, feature, collection, FIELDS
from src.member_c.forecast_reader import ForecastReadError


def available_times(data):
    counts = Counter(t for row in data.cycles() for t in set(data.valid_times(row['cycle_id'])))
    return sorted(t for t, count in counts.items() if count >= 2)


def covering_members(data, family, time):
    return sorted([m for m in data.families()['members']
                   if m['forecast_family_id'] == family and time in data.valid_times(m['cycle_id'])],
                  key=lambda m: m['cycle_id'])


def selected_box(label, options, key, default=0, **kwargs):
    # 时刻变化后只保留仍合法的版本/坐标；不让旧选项落到不覆盖的版本。
    if st.session_state.get(key) not in options:
        st.session_state[key] = options[default]
    return st.selectbox(label, options, key=key, **kwargs)


def physical_value(ds, variable, latitude, longitude):
    valid = 'wind_valid' if variable == 'u10_speed' else 'wave_valid'
    point = ds.sel(latitude=latitude, longitude=longitude)
    value = float(point[variable].item())
    return value if bool(point[valid].item()) and np.isfinite(value) else None


def snapshot(data, member, time, latitude, longitude, ds=None):
    cycle, event_id = member['cycle_id'], member['event_version_id']
    if time not in data.valid_times(cycle):
        raise ForecastReadError('comparison_time_unavailable', time)
    if ds is None:
        ds = data.field_slice(cycle, time, ['u10_speed', 'hs', 'wind_valid', 'wave_valid', 'analysis_valid'])
    rows = data.timeseries(cycle, event_id) if event_id is not None else data.aggregate_timeseries(cycle)
    row = next((r for r in rows if r['valid_time_utc'] == time), None)
    geometry = data.geometry(cycle, time, event_id)
    coverage = next(r for r in data.context(cycle)['coverage_by_time'] if r['valid_time_utc'] == time)
    # 没有轮廓不等于分析有效且没有事件，先核对共同分析是否可用。
    state = ('已识别事件范围' if geometry['features'] else
             ('此时未检出该过程的事件范围' if event_id is not None else '此时未检出极端事件范围') if coverage['analysis_valid_cells'] > 0 else
             '此时没有可用的事件分析')
    return dict(cycle_id=cycle, event_version_id=event_id, time=time, lead_hours=coverage['lead_hours'],
                wind=physical_value(ds, 'u10_speed', latitude, longitude),
                wave=physical_value(ds, 'hs', latitude, longitude),
                area=row['area_km2'] if row else None, state=state)


def format_value(value, unit):
    return '暂无有效数值' if value is None else f'{value:.2f} {unit}'


def point_rows(old, new):
    return [
        {'指标': '预报起报时间', '上版预报': cycle_label(old['cycle_id']), '新版预报': cycle_label(new['cycle_id'])},
        {'指标': '查看的预报时刻', '上版预报': time_label(old['time']), '新版预报': time_label(new['time'])},
        {'指标': '提前多久预测', '上版预报': f"{old['lead_hours']:g} 小时", '新版预报': f"{new['lead_hours']:g} 小时"},
        {'指标': '所选位置风速', '上版预报': format_value(old['wind'], 'm/s'), '新版预报': format_value(new['wind'], 'm/s')},
        {'指标': '所选位置有效波高', '上版预报': format_value(old['wave'], 'm'), '新版预报': format_value(new['wave'], 'm')},
    ]


def time_payload(data, old, new, time, field, latitude, longitude, base='new'):
    for member in (old, new):
        if time not in data.valid_times(member['cycle_id']):
            raise ForecastReadError('comparison_time_unavailable', time)
    member = new if base == 'new' else old
    payload = build_forecast_payload(data, member['cycle_id'], time, member['event_version_id'], field)
    payload.update(comparison_mode=True,
                   footprint=data.geometry(new['cycle_id'], time, new['event_version_id']),
                   comparison_footprint=data.geometry(old['cycle_id'], time, old['event_version_id']),
                   old_cycle_id=old['cycle_id'], new_cycle_id=new['cycle_id'],
                   case_label='指定时刻风浪与事件范围对比',
                   subtitle=f"预报时刻 {time_label(time)} | 上版 {cycle_label(old['cycle_id'])} → 新版 {cycle_label(new['cycle_id'])}",
                   peaks=collection(),
                   targets=collection([feature({'type': 'Point', 'coordinates': [longitude, latitude]}, label='风浪对比位置')]),
                   status_note='两版轮廓对应同一预报时刻；点击格点查看所选版本的风浪数值。')
    label = '新版' if base == 'new' else '上版'
    payload['legend_note'] = f'底色使用{label}{field}。'
    payload['payload_identity'] = data.cache_key('events', cycle=member['cycle_id'], event_id=member['event_version_id'],
        valid_time=time, variable=FIELDS[field][0], comparison_window={'mode': 'specified_time',
        'old': old['event_version_id'], 'new': new['event_version_id'], 'base': base, 'position': [latitude, longitude]})
    return payload


def render_comparison_selection(data):
    times = available_times(data)
    if not times:
        st.info('当前没有两版预报共同覆盖的时刻。')
        return
    common_start = max(data.valid_times(r['cycle_id'])[0] for r in data.cycles())
    time = selected_box('先选择想查看的预报时刻', times, 'evolution_snapshot_time',
                        times.index(common_start) if common_start in times else 0, format_func=time_label)
    st.caption('时间均为 UTC（北京时间需加 8 小时）。下方只提供覆盖所选时刻的预报版本。')
    families = data.families()['families']
    eligible = [f['forecast_family_id'] for f in families
                if len(covering_members(data, f['forecast_family_id'], time)) >= 2]
    regional = data.supports_regional_comparison
    if not eligible and not regional:
        st.info('这个时刻没有已收录的两版同一风浪过程。请选择其他时刻。')
        return
    names = {f['forecast_family_id']: f'风浪过程 {i+1}' for i, f in enumerate(families)}
    if regional:
        eligible = [None, *eligible]
        names[None] = '全部已识别极端事件'
    family = selected_box('选择要对比的风浪过程', eligible, 'evolution_snapshot_family', format_func=names.get)
    members = (covering_members(data, family, time) if family is not None else
               [dict(cycle_id=r['cycle_id'],event_version_id=None) for r in data.cycles() if time in data.valid_times(r['cycle_id'])])
    cycles = [m['cycle_id'] for m in members]
    if len(set(cycles)) != len(cycles):
        st.info('该过程在同一版本中有多条记录，暂不能直接选择两版。')
        return
    mapping = {m['cycle_id']: m for m in members}

    def version_label(cycle):
        lead = next(r['lead_hours'] for r in data.context(cycle)['coverage_by_time'] if r['valid_time_utc'] == time)
        return f'{cycle_label(cycle)}（提前 {lead:g} 小时预测）'

    a, b = st.columns(2)
    with a:
        old_cycle = selected_box('选择上版预报的起报时间', cycles[:-1], 'evolution_snapshot_old', -1, format_func=version_label)
    with b:
        new_cycle = selected_box('选择新版预报的起报时间', cycles[cycles.index(old_cycle)+1:], 'evolution_snapshot_new', -1,
                                 format_func=version_label)
    st.caption(f'该时刻共有 {len(cycles)} 版可选，可对比任意较早版与较新版。切换版本后，查看的预报时刻保持不变。')
    old, new = mapping[old_cycle], mapping[new_cycle]
    if family is None:
        st.caption('当前比较两版的全部已识别事件范围；没有极端事件的版本仍可对比风浪值，单个过程可在上方另选。')
    return dict(time=time, family=family, old=old, new=new)


def render_time_comparison(data, selection):
    time, old, new = selection['time'], selection['old'], selection['new']
    old_cycle, new_cycle = old['cycle_id'], new['cycle_id']
    variables = ['u10_speed', 'hs', 'wind_valid', 'wave_valid', 'analysis_valid']
    fields = [data.field_slice(c, time, variables) for c in (old_cycle, new_cycle)]
    for coordinate in ('latitude', 'longitude'):
        if not np.array_equal(fields[0][coordinate].values, fields[1][coordinate].values):
            raise ForecastReadError('comparison_grid_mismatch', coordinate)
    st.markdown('**同一位置的风浪预测**')
    st.caption('选择同一个格点比较两版数值。默认位置为 27°N、125°E，可自行调整；这里的数值不是整段时间的峰值。')
    a, b = st.columns(2)
    latitudes = sorted(float(v) for v in fields[0].latitude.values)
    longitudes = sorted(float(v) for v in fields[0].longitude.values)
    with a:
        latitude = selected_box('对比位置纬度', latitudes, 'evolution_snapshot_lat', latitudes.index(27.) if 27. in latitudes else 0,
                                format_func=lambda v: f'{v:g}°N')
    with b:
        longitude = selected_box('对比位置经度', longitudes, 'evolution_snapshot_lon', longitudes.index(125.) if 125. in longitudes else 0,
                                 format_func=lambda v: f'{v:g}°E')
    snapshots = [snapshot(data, m, time, latitude, longitude, ds) for m, ds in zip((old, new), fields)]
    st.dataframe(point_rows(*snapshots), hide_index=True, width='stretch')
    st.markdown('**同一时刻的事件范围**')
    st.dataframe([{'预报版本': label, '范围状态': s['state'],
                   '此时事件面积': format_value(s['area'], 'km²') if s['area'] is not None else '—'}
                  for label, s in zip(('上版预报', '新版预报'), snapshots)], hide_index=True, width='stretch')
    st.caption('面积读取所选时刻的已发布事件统计。没有该过程的轮廓时不填成 0；位置风浪值与事件范围是不同的比较对象。')
    a, b = st.columns(2)
    with a:
        field = st.radio('地图风浪变量', list(FIELDS), horizontal=True, key='evolution_snapshot_field')
    with b:
        base_label = st.radio('地图底色使用的预报版本', ['新版预报', '上版预报'], horizontal=True, key='evolution_snapshot_base')
    payload = time_payload(data, old, new, time, field, latitude, longitude, 'new' if base_label == '新版预报' else 'old')
    render_forecast_map(payload)
    st.caption(payload['legend_note'])
    if payload['clipped_cell_count']:
        st.caption('部分格点数值超过固定色标上限，点击格点可查看原值。')
    with st.expander('数据与比较依据'):
        st.write('两版风浪值来自相同有效时间和相同网格坐标，未插值；事件对应关系、逐时面积与轮廓直接读取已发布结果。')

