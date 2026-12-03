"""预报更新对比：格式化 B 已发布结果，不重算匹配、修订或一致性。"""
from copy import deepcopy
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st
from src.member_c.forecast_labels import cycle_label, time_label, evidence_download
from src.member_c.forecast_map import build_forecast_payload, render_forecast_map
from src.member_c.forecast_reader import ForecastReadError
from src.member_c.map_style import PEAK_COLORS


def shown(value, unit='', signed=False):
    if value is None:
        return '暂无可比较结果'
    return (f'{value:+.2f}' if signed else f'{value:,.2f}') + (' '+unit if unit else '')


def peak_times(peak):
    return '、'.join(time_label(t) for t in peak.get('peak_times_utc', [])) or '暂无峰值时间'


def time_shift(change):
    """保留并列峰时范围，不能自行选一个时刻制造唯一偏移。"""
    value = change.get('peak_time_shift_hours')
    if value is not None:
        if value == 0:
            return '时间不变'
        return f"{'推迟' if value > 0 else '提前'} {abs(value):g} 小时"
    bounds = change.get('peak_time_shift_range_hours')
    if bounds and all(v is not None for v in bounds):
        return f'并列峰时偏移 {bounds[0]:+g} 至 {bounds[1]:+g} 小时'
    return '暂无可比较结果'


def revision_rows(record):
    """旧值、新值和变化量各自读取源字段；禁止在 C 端相减。"""
    delta = record['revision'].get('deltas') or {}
    rows = []
    for variable, label, unit in [('u10_speed', '风速峰值', 'm/s'), ('hs', '有效波高峰值', 'm')]:
        old = record['old']['peaks'].get(variable) or {}
        new = record['new']['peaks'].get(variable) or {}
        change = delta.get(variable) or {}
        rows.append({'指标': label, '上版预报': shown(old.get('value'), unit),
                     '新版预报': shown(new.get('value'), unit), '更新变化': shown(change.get('peak_change'), unit, True)})
        rows.append({'指标': label+'时间', '上版预报': peak_times(old),
                     '新版预报': peak_times(new), '更新变化': time_shift(change)})
    rows.append({'指标': '最大瞬时事件面积',
                 '上版预报': shown(record['old'].get('maximum_instantaneous_area_km2'), 'km²'),
                 '新版预报': shown(record['new'].get('maximum_instantaneous_area_km2'), 'km²'),
                 '更新变化': shown(delta.get('maximum_instantaneous_area_km2'), 'km²', True)})
    return rows


def trend_figure(record):
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=.09)
    cycles = record['cycles']
    x = [cycle_label(c['cycle_id']) for c in cycles]
    for row, var, label, unit, color in [(1, 'u10_speed', '风速峰值', 'm/s', PEAK_COLORS['wind_peak']),
                                        (2, 'hs', '有效波高峰值', 'm', PEAK_COLORS['wave_peak'])]:
        fig.add_trace(go.Scatter(x=x, y=[(c['peaks'].get(var) or {}).get('value') for c in cycles],
                                name=label, line={'color': color}, mode='lines+markers', connectgaps=False), row=row, col=1)
        fig.update_yaxes(title_text=unit, row=row, col=1)
    fig.add_trace(go.Scatter(x=x, y=[c.get('maximum_instantaneous_area_km2') for c in cycles],
                            name='最大瞬时事件面积', mode='lines+markers', connectgaps=False), row=3, col=1)
    fig.update_yaxes(title_text='km²', row=3, col=1)
    fig.update_xaxes(type='category')
    fig.update_xaxes(title_text='预报起报时间（UTC）', row=3, col=1)
    fig.update_layout(height=600, legend={'orientation': 'h'}, meta={'window': record['window'],
                      'forecast_family_id': record['forecast_family_id']}, margin={'t': 35})
    return fig


def comparison_payload(data, record, time):
    if time not in record['window']['valid_times_utc']:
        raise ForecastReadError('comparison_time_unavailable', time)
    old, new = record['old'], record['new']
    payload = build_forecast_payload(data, new['cycle_id'], time, new['event_version_id'], '有效波高')
    payload['comparison_footprint'] = data.geometry(old['cycle_id'], time, old['event_version_id'])
    payload['comparison_mode'] = True
    payload['comparison_window'] = deepcopy(record['window'])
    payload['old_cycle_id'], payload['new_cycle_id'] = old['cycle_id'], new['cycle_id']
    payload['case_label'] = '同一时刻的预报范围对比'
    payload['subtitle'] = f"上版 {cycle_label(old['cycle_id'])} → 新版 {cycle_label(new['cycle_id'])} | 预报时刻 {time_label(time)}"
    payload['legend_note'] = '底色使用新版有效波高。轮廓为两版发布范围叠加。'
    payload['peaks'] = {'type': 'FeatureCollection', 'features': []}
    payload['payload_identity'] = data.cache_key('revisions', cycle=new['cycle_id'], event_id=new['event_version_id'],
        valid_time=time, variable='hs', comparison_window={'old': old['event_version_id'], 'window': record['window']})
    return payload


def window_notice(window, title):
    times = window.get('valid_times_utc') or []
    st.markdown(f'**{title}**')
    if not times or window.get('status') != 'comparable':
        st.info('共同时间或可分析范围不足，暂不展示变化结论。可在“数据与比较依据”下载详细记录。')
        return False
    st.write(f"{time_label(times[0])} → {time_label(times[-1])} · 每 3 小时一个样本 · 共 {window['sample_count']} 个样本")
    st.caption('以下数值只比较相同的未来时间和共同可分析范围，避免把预报覆盖时间不同误当作风浪增强或减弱。')
    return True


def consistency_rows(assessment, parameters):
    criteria, passed = assessment['criteria'], assessment.get('passed') or {}
    return [
        {'比较项目': '三版浪峰数值差距', '本次结果': shown(criteria.get('wave_peak_range_m'), 'm'),
         '试行标准': '≤ '+shown(parameters['maximum_wave_peak_range_m'], 'm'),
         '是否满足': '满足' if passed.get('wave_peak_range') else '未满足'},
        {'比较项目': '三版浪峰时间差距', '本次结果': shown(criteria.get('wave_peak_time_range_hours'), '小时'),
         '试行标准': '≤ '+shown(parameters['maximum_wave_peak_time_range_hours'], '小时'),
         '是否满足': '满足' if passed.get('wave_peak_time_range') else '未满足'},
        {'比较项目': '三版事件范围最低时空重合度', '本次结果': shown(criteria.get('minimum_pair_spacetime_iou')),
         '试行标准': '≥ '+shown(parameters['minimum_all_pair_spacetime_iou']),
         '是否满足': '满足' if passed.get('footprint_overlap') else '未满足'},
    ]


def render_consistency(data, records):
    st.markdown('**最近三版预报是否趋于一致**')
    assessments = [item for record in records for item in record['rolling_three_cycle_stability']]
    if not assessments:
        st.info('当前没有已发布的三版对比结果。')
        return
    latest = max(assessments, key=lambda item: item['as_of_cycle_id'])
    assessment = latest['assessment']
    if assessment['status'] == 'information_insufficient' and all(
            (c['peaks'].get('hs') or {}).get('value') is None for r in records for c in r['cycles']):
        st.write('共同时间段内未检出可比较的极端事件，暂不展示一致性结论。')
        return
    label = {'stable': '满足试行一致性标准', 'not_stable': '预报仍有调整',
             'stable_on_observed_support': '满足试行一致性标准',
             'information_insufficient': '尚无足够的三版对比结果'}[assessment['status']]
    st.write(f"截至 {cycle_label(latest['as_of_cycle_id'])}：{label}")
    if assessment.get('criteria') is not None:
        st.dataframe(consistency_rows(assessment, data.read_json('revisions/parameters.json')),
                     hide_index=True, width='stretch')
    st.caption('使用三版在页面所示共同窗口内的已发布结果及试行标准。一致性表示预报结论是否仍在变化，不表示预报准确率。')


def render_evolution(data):
    st.subheader('预报更新对比')
    st.caption('选择同一个预报时刻，比较较早版与较新版的风浪数值和事件范围。时间均为 UTC。')
    from src.member_c.forecast_time_comparison import render_comparison_selection, render_time_comparison
    selection = render_comparison_selection(data)
    if selection is None:
        return
    render_time_comparison(data, selection)


def render_process_update(data, selection):
    st.caption('这里比较共同时间段内的峰值、峰值时间和影响范围变化；这些统计代表整段时间，不是某一个预报时刻。')
    families = data.families()
    family = selection['family']
    fixed = [r for r in data.fixed_trends() if r['forecast_family_id'] == family]
    modes = ['所选两版过程对比', '多轮更新趋势']
    if st.session_state.get('evolution_mode') not in modes:
        st.session_state['evolution_mode'] = modes[0]
    mode = st.radio('过程查看方式', modes, horizontal=True, key='evolution_mode')
    if mode == '所选两版过程对比':
        record = data.process_revision(selection['old']['cycle_id'], selection['new']['cycle_id'], family)
        st.markdown(f"**沿用所选两版：{cycle_label(record['old']['cycle_id'])} → {cycle_label(record['new']['cycle_id'])}**")
        st.caption(f"关注时刻：{time_label(selection['time'])}。它用于筛选预报版本，整段过程的统计时段见下方。")
        comparable = window_notice(record['window'], '本次过程统计的比较时段（两版共同覆盖）')
        if comparable and record['revision']['status'] == 'comparable_on_observed_support':
            delta = record['revision']['deltas']
            a, b, c = st.columns(3)
            a.metric('新版风速峰值', shown(record['new']['peaks']['u10_speed']['value'], 'm/s'),
                     shown(delta['u10_speed']['peak_change'], 'm/s', True), delta_color='off')
            b.metric('新版有效波高峰值', shown(record['new']['peaks']['hs']['value'], 'm'),
                     shown(delta['hs']['peak_change'], 'm', True), delta_color='off')
            c.metric('新版最大瞬时面积', shown(record['new']['maximum_instantaneous_area_km2'], 'km²'),
                     shown(delta['maximum_instantaneous_area_km2'], 'km²', True), delta_color='off')
            st.caption('指标下方为新版相对上版的变化量；正值增加、负值减少。峰值时间保留全部并列时刻。')
            st.dataframe(revision_rows(record), hide_index=True, width='stretch')
            a, b = st.columns(2)
            a.metric('事件范围时空重合度', shown(record['revision'].get('spacetime_iou')),
                     help='共同窗口内两版事件范围的交集与并集之比，越接近 1 表示范围越相似。')
            b.metric('事件中心平均移动距离', shown(record['revision'].get('mean_coactive_centroid_distance_km'), 'km'),
                     help='两版都存在事件的时刻，事件面积中心之间的平均距离。')
            if record['revision'].get('time_boundary_censored'):
                st.caption('事件延续到比较时段边缘，当前结果只说明该时段内的变化，不能确定完整过程的开始或结束。')
        elif comparable:
            st.info('共同时间段内没有满足比较条件的极端事件峰值。仍可在下方查看关注时刻的风浪与事件范围。')
        if comparable or (data.supports_regional_comparison and selection['time'] in record['window']['valid_times_utc']):
            st.markdown(f"**关注时刻的两版事件范围：{time_label(selection['time'])}**")
            payload = comparison_payload(data, record, selection['time'])
            render_forecast_map(payload)
            st.caption(payload['legend_note'])
            if payload['clipped_cell_count']:
                st.caption('部分波高超过固定色标上限，点击格点可查看原值。')
    else:
        st.caption('多轮趋势读取各版在固定共同时间段内的结果；下面会单独标明该时间段。上方的时刻和两版选择仍保留。')
        if not fixed:
            st.info('当前过程没有已发布的多轮共同窗口趋势。')
        for record in fixed:
            if window_notice(record['window'], '各版预报统一比较的未来时段'):
                if any((c['peaks'].get('hs') or {}).get('value') is not None for c in record['cycles']):
                    st.plotly_chart(trend_figure(record), width='stretch', key='evolution_trends_'+str(family))
                else:
                    st.info('这几版在共同时间段内均未检出可比较的极端事件，因此没有峰值趋势曲线。')
                st.dataframe([{'预报起报时间': cycle_label(c['cycle_id']),
                               '风速峰值': shown((c['peaks'].get('u10_speed') or {}).get('value'), 'm/s'),
                               '有效波高峰值': shown((c['peaks'].get('hs') or {}).get('value'), 'm'),
                               '最大瞬时事件面积': shown(c.get('maximum_instantaneous_area_km2'), 'km²')}
                              for c in record['cycles']], hide_index=True, width='stretch')
            st.caption('横轴为预报起报时间，每个点表示该版对所示共同未来时段的判断。近期资料使用该对象最近最多四版的共同时间段。')
    render_consistency(data, fixed)
    with st.expander('数据与比较依据'):
        st.write('同一风浪过程按共同时间内的事件范围重合、中心距离及时间重合进行匹配。匹配评分不是准确率，也不是台风归因。')
        st.write('数值直接读取已发布分析结果。两版对比使用各自共同窗口；多轮趋势和三版一致性使用图上标明的共同窗口，两个窗口的数值可能不同。')
        members = [m for m in families['members'] if m['forecast_family_id'] == family]
        st.dataframe([{'预报起报时间': cycle_label(m['cycle_id']),
                       '事件采样开始': time_label(data.event(m['cycle_id'], m['event_version_id'])['start_utc']),
                       '事件采样结束': time_label(data.event(m['cycle_id'], m['event_version_id'])['end_utc'])}
                      for m in members], hide_index=True, width='stretch')
        evidence_download('下载原始比较与匹配依据', {
            'run_id': data.run_id, 'selected_forecast_family_id': family,
            'selection': selection,
            'selected_pair_process_comparison': data.process_revision(selection['old']['cycle_id'], selection['new']['cycle_id'], family),
            'family_mapping': families, 'adjacent_revisions': data.adjacent_revisions(),
            'fixed_window_trends': data.fixed_trends(), 'parameters': data.read_json('revisions/parameters.json'),
            'events': [data.event(m['cycle_id'], m['event_version_id']) for m in members],
            'matches': data.matches(), 'structural_records': data.read_json('revisions/structural_records.json'),
            'reappearance_candidates': data.read_json('matching/reappearance_candidates.json'),
            'review_queues': data.review_queues()}, 'forecast_update_evidence.json', 'forecast_update_evidence')
