"""第三步：预报概览和双时间轴。数值全部来自冻结只读接口。"""
import streamlit as st

from src.member_c.forecast_reader import ForecastReadError
from src.member_c.forecast_session import session_forecast as load_forecast
from src.member_c.forecast_labels import time_label, evidence_download


def remember_time():
    # 独立保存时间意图，避免轮次变化导致控件选项刷新时自动跳时。
    st.session_state['forecast_selected_time'] = st.session_state['forecast_time_widget']


@st.dialog("事件分析报告", width="large")
def show_event_report(data, cycle, event, mode):
    from src.member_c.briefing_page import render_pinned_forecast_report

    render_pinned_forecast_report(data, cycle, event, mode)


def render():
    st.set_page_config(page_title="预报事件 · 台风风浪分析", page_icon="🌊", layout="wide")
    st.title("预报事件")
    st.caption("时间均为 UTC。起报轮次表示预报版本，有效时间表示这版预报所描述的时刻。")
    view = st.radio('预报视图', ['单轮预报', '单轮预报回放', '预报更新对比'],
                    horizontal=True, key='forecast_view')
    try:
        from src.member_c.expanded_forecast_view import available, render_expanded
        expanded_area = '扩域 0–60°N、100–180°E'
        if available() and st.radio('预报覆盖范围', [expanded_area, '原研究区'], horizontal=True,
                                    format_func=lambda area: '扩域' if area == expanded_area else area,
                                    key='forecast_area') == expanded_area:
            render_expanded(view)
            return
        if view == '单轮预报回放':
            _replay()
            return
        data = load_forecast()
        st.info(data.contract['display']['banner'].removesuffix(' · 演示目标与规则'))
        _content(data, view)
    except (ForecastReadError, OSError, KeyError, ValueError, TypeError) as exc:
        st.error('预报数据暂时无法读取，请检查本地文件是否完整。')
        with st.expander('读取诊断（维护用）'):
            st.code(str(exc), language=None)


def _replay():
    from src.member_c.analysis_catalog import ZERO_EVENTS, coverage_status
    from src.member_c.vis_map import (
        FIELDS, apply_pending_event_selection, component_key, queue_event_selection, render_map, session_data,
    )

    vis = session_data()
    contexts = {row['context_id']: row['cycle_id'] for row in vis.contexts() if row['mode'] == 'forecast'}
    if not contexts:
        st.info("当前诊断版本没有可回放的归档预报。")
        return
    cycles = sorted(contexts, key=contexts.get, reverse=True)
    cid = st.selectbox("归档起报轮次", cycles, format_func=contexts.get, key='vis_forecast_cycle')
    context = vis.context(cid)
    window = context['time_window']
    st.caption(f"ECMWF IFS 归档预报 · 起报 {time_label(context['init_time'])} · "
               f"有效时段 {time_label(window['start_utc'])} → {time_label(window['end_utc'])} · "
               f"诊断版本 {vis.run_id[:12]}")
    st.caption("回放锁定所选起报轮次。归档资料适用于过程分析。")
    from src.member_c.verification_reader import replay_result
    from src.member_c.verification_view import render_result
    render_result(replay_result(context), component_key(vis, cid))
    events = vis.summary(cid)['events']
    event_key = component_key(vis, cid) + '_event'
    frame_key = component_key(vis, cid) + '_frame'
    apply_pending_event_selection(vis, cid, event_key, frame_key)
    status = coverage_status(context["coverage_by_time"])
    st.caption(status)
    if events:
        names = {event: f'风浪事件 {i+1}' for i, event in enumerate(events)}
        event_id = st.selectbox("正式区域事件", [None, *events],
                                format_func=lambda e: names[e] if e else "全部当前轮廓",
                                key=event_key)
    else:
        event_id = None
        if any(row["analysis_valid_cells"] > 0 for row in context["coverage_by_time"]):
            st.info(f"{ZERO_EVENTS}。本轮归档资料无已发布正式区域事件，仍可回放风浪场和查看点位诊断。")
        else:
            st.info("本轮事件识别状态为资料不足")
    association = None
    if event_id is not None and 'p4_04b' in context:
        from src.member_c.association_view import MODES, replay_snapshot, render_evidence
        mode = st.radio('台风路径资料模式', list(MODES), format_func=MODES.get,
                        horizontal=True, key=component_key(vis, cid)+'_association_mode')
        members = [source for source, family in context['event_identity_mapping'].items() if family == event_id]
        source_event = members[0] if len(members) == 1 else st.selectbox(
            '关联判定事件', members, format_func=lambda value: f'本轮事件版本 {members.index(value)+1}',
            key=component_key(vis,cid)+'_association_event')
        association = replay_snapshot(context, source_event, mode)
        with st.expander('台风关联依据', expanded=True):
            render_evidence(association, component_key(vis,cid)+'_association_evidence')
    field = st.radio("地图变量", list(FIELDS), horizontal=True, key='vis_forecast_field')
    render_map(vis, cid, st.session_state.get(frame_key, 0), field, event_id=event_id,
               on_frame=lambda index: st.session_state.__setitem__(frame_key, index),
               association=association,
               on_event=lambda value, index: queue_event_selection(event_key, value, index))


def _content(data, view):
    if view == '预报更新对比':
        from src.member_c.forecast_evolution import render_evolution
        render_evolution(data)
        return
    cycles = [r['cycle_id'] for r in data.cycles()]
    contexts = {c: data.context(c) for c in cycles}
    left, right = st.columns(2)
    with left:
        cycle = st.selectbox("预报起报时间（版本）", cycles, index=len(cycles)-1, key="forecast_cycle",
                             format_func=lambda c: time_label(contexts[c]['input_record']['init_time_utc']))
    times = data.valid_times(cycle)
    selected = st.session_state.get('forecast_selected_time', times[0])
    # 只提供本轮合法时刻；切轮后原选择无效时保留一个明确标注的占位项。
    options = times if selected in times else [selected, *times]
    st.session_state['forecast_time_widget'] = selected
    with right:
        selected = st.selectbox("查看的预报时刻（有效时间）", options, key="forecast_time_widget", on_change=remember_time,
                                format_func=lambda t: time_label(t) + ("（本轮不可用，请另选）" if t not in times else ""))
    st.session_state['forecast_selected_time'] = selected
    context = contexts[cycle]
    source = context['input_record']
    if data.contract['scope'] == 'automatic_verified_forecasts':
        st.caption(f"系统已接入的最新预报：{time_label(contexts[cycles[-1]]['input_record']['init_time_utc'])}。后台每三小时检查更新，刷新页面可查看已完成分析的新版本。")
    elif data.contract['scope'] == 'shared_verified_forecast_snapshot':
        st.caption(f"分享快照中的最新起报：{time_label(contexts[cycles[-1]]['input_record']['init_time_utc'])}。本副本读取包内已验证成果；本机更新后台需另行部署。")
    else:
        st.caption(f"所选回放集的最新轮：{time_label(contexts[cycles[-1]]['input_record']['init_time_utc'])}；不代表当前实时最新预报。")
    st.markdown(f"**当前起报：{time_label(source['init_time_utc'])}**")
    st.write('产品来源：ECMWF IFS 风浪预报')
    st.write(f"预报覆盖：{time_label(source['valid_time_start_utc'])} → {time_label(source['valid_time_end_utc'])}")
    from src.member_c.verification_reader import forecast_result
    from src.member_c.verification_view import render_result
    render_result(forecast_result(data, cycle), 'forecast_'+cycle)
    with st.expander("数据与来源依据"):
        st.write(f"本地资料就绪：{time_label(source['ready_at_utc'])}")
        st.caption('本地资料就绪时间与模式起报时间不同；页面展示已下载完整并通过分析校验的预报。')
        evidence_download('下载原始来源记录', {'run_id': data.run_id, 'source': source,
            'input_package_ref': context['input_package_ref'], 'coverage_by_time': context['coverage_by_time']},
            'forecast_source_evidence.json', 'forecast_source_evidence')
    if selected not in times:
        st.warning(f"保留的有效时间 {time_label(selected)} 在本轮不可用。请选择本轮时刻；系统没有自动换时间。")
        return
    coverage = next(r for r in context['coverage_by_time'] if r['valid_time_utc'] == selected)
    a, b, c = st.columns(3)
    a.metric("起报时间", time_label(source['init_time_utc']))
    b.metric("有效时间", time_label(selected))
    c.metric("预报时效", f"{coverage['lead_hours']:g} h")
    if coverage['analysis_valid_cells'] < coverage['joint_valid_cells']:
        st.caption('部分格点缺少共同气候阈值，地图用虚线格框标记共同分析不足。')
    events = data.events(cycle)
    st.subheader("本轮事件概览")
    st.caption("事件卡展示本轮完整窗口的已发布统计；所选时刻状态另列。采样跨度不代表完整生命周期。")
    if not events:
        st.info("按当前月度基准和事件规则，本轮未检出极端风浪事件。仍可查看预报风浪场与目标影响。")
        from src.member_c.forecast_map import FIELDS, build_forecast_payload, render_forecast_map
        st.subheader('本轮预报风浪场')
        field = st.radio('地图变量', list(FIELDS), horizontal=True, key='forecast_map_field')
        payload = build_forecast_payload(data, cycle, selected, None, field)
        render_forecast_map(payload)
        st.caption(payload['legend_note'])
        return
    geometry = data.geometry(cycle, selected)
    active_ids = {f['properties']['event_version_id'] for f in geometry['features']}
    from src.member_c.forecast_map import FIELDS, build_forecast_payload, render_forecast_map, event_figure
    st.subheader("单轮预报地图与曲线")
    event_ids = [e['event_version_id'] for e in events]
    event_names = {e['event_version_id']: f'风浪事件 {i+1}' for i, e in enumerate(events)}
    # 不同起报版本的事件身份不同；切版后清除不属于本版的旧选择。
    if st.session_state.get('forecast_map_event') not in event_ids:
        st.session_state.pop('forecast_map_event', None)
    chosen = st.selectbox("地图与曲线事件", event_ids, format_func=lambda eid: event_names[eid], key='forecast_map_event')
    from src.member_c.association_view import MODES, forecast_snapshot, render_evidence
    mode = st.radio('台风路径资料模式', list(MODES), format_func=MODES.get,
                    horizontal=True, key='forecast_association_mode')
    association = forecast_snapshot(data, chosen, mode)
    with st.expander('台风关联依据', expanded=True):
        render_evidence(association, 'forecast_association_evidence')
    field = st.radio("地图变量", list(FIELDS), horizontal=True, key='forecast_map_field')
    payload = build_forecast_payload(data, cycle, selected, chosen, field, association=association)
    render_forecast_map(payload)
    if payload['clipped_cell_count']:
        st.warning(f"{payload['clipped_cell_count']} 个格点超过固定色标上限，按最高颜色显示；点击仍可查看原值。")
    st.caption(payload['legend_note'])
    st.plotly_chart(event_figure(data, cycle, selected, chosen), width='stretch', key='forecast_event_curve')
    st.caption("虚线为所选有效时刻。曲线读取已发布逐时事件统计；没有记录的时刻留空，不补零、不跨空段连线。")
    for event in events:
        with st.container(border=True):
            st.markdown(f"**{event_names[event['event_version_id']]}**")
            st.write(f"采样时段：{time_label(event['start_utc'])} → {time_label(event['end_utc'])}")
            st.write("所选时刻：" + ("有已发布事件轮廓" if event['event_version_id'] in active_ids else "无该事件轮廓（不表示天气过程消失）"))
            a, b, c, d = st.columns(4)
            a.metric("本轮事件风峰", f"{event['wind_peak']['value']:.2f} m/s")
            b.metric("本轮事件浪峰", f"{event['wave_peak']['value']:.2f} m")
            c.metric("最大瞬时面积", f"{event['maximum_instant_area_km2']:,.2f} km²")
            d.metric("采样跨度", f"{event['sampled_span_hours']:g} h")
            for name, label in [('wind_peak', '风峰'), ('wave_peak', '浪峰')]:
                peak = event[name]
                st.caption(f"{label}：{time_label(peak['time_utc'])} · {peak['latitude']:g}°N，{peak['longitude']:g}°E")
            st.caption('统计仅覆盖本版的事件采样时段；事件可能延续至预报时间或研究区域之外。')
            from src.member_c.association_view import presentation
            card = association if event['event_version_id'] == chosen else forecast_snapshot(data, event['event_version_id'], mode)
            st.caption('台风关联 · '+MODES[mode]+'：'+presentation(card)['conclusion'])
            if st.button('生成分析报告', key='forecast_report_'+event['event_version_id']):
                show_event_report(data, cycle, event['event_version_id'], mode)
            with st.expander("事件数据与依据"):
                st.write('风浪峰值可能出现在不同位置。跨版比较请使用“预报更新对比”查看同一有效时刻的风浪数值和事件范围。')
                evidence_download('下载原始事件记录', event, 'forecast_event_evidence.json',
                                  'forecast_event_evidence_'+event['event_version_id'])
